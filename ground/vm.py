"""Local stand-in for the onboard Python-subset VM.

Rejects unsupported grammar, then runs the source with a counted op budget. The op count
is an estimate (AST nodes evaluated), so keep a wide margin below the published limits.
"""
import ast
import math

FORBIDDEN = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal, ast.Delete,
             ast.Assert, ast.Yield, ast.YieldFrom, ast.ListComp, ast.DictComp, ast.SetComp,
             ast.GeneratorExp, ast.ImportFrom, ast.JoinedStr, ast.Starred, ast.AsyncFunctionDef)
BUILTINS = {
    **{n: getattr(math, n) for n in ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot",
                                      "exp", "log", "log10", "pow", "floor", "ceil", "radians", "degrees",
                                      "fabs", "isnan", "isinf")},
    **{f.__name__: f for f in (abs, round, min, max, sum, len, int, float, bool, range)},
    "clamp": lambda x, lo, hi: max(lo, min(hi, x)),
}


class CompileError(Exception):
    pass


class OpLimit(Exception):
    pass


class _Meter(ast.NodeTransformer):
    """Prefix each statement with a tick worth the number of nodes it evaluates."""

    def _wrap(self, body):
        out = []
        for stmt in body:
            own = [n for n in ast.iter_child_nodes(stmt) if isinstance(n, ast.expr)]
            cost = 1 + sum(sum(1 for _ in ast.walk(n)) for n in own)
            out.append(ast.parse(f"__tick__({cost})").body[0])
            out.append(self.visit(stmt))
        return out

    def generic_visit(self, node):
        for field in ("body", "orelse"):
            if isinstance(getattr(node, field, None), list):
                setattr(node, field, self._wrap(getattr(node, field)))
        return node


class Program:
    def __init__(self, source, entry="step"):
        if len(source.encode()) > 24576:
            raise CompileError("source exceeds 24,576 bytes")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            bad = isinstance(node, FORBIDDEN)
            bad |= isinstance(node, ast.Compare) and any(isinstance(o, (ast.Is, ast.IsNot)) for o in node.ops)
            bad |= isinstance(node, ast.AugAssign) and isinstance(node.op, (ast.FloorDiv, ast.Mod, ast.Pow))
            bad |= isinstance(node, ast.Import) and any(a.name != "math" for a in node.names)
            if bad:
                raise CompileError(f"line {getattr(node, 'lineno', '?')}: {type(node).__name__} is not supported")
        tree = ast.fix_missing_locations(_Meter().visit(tree))
        self.budget, self.ops, self.peak_ops = (4000 if entry == "step" else 2400), 0, 0
        scope = {"__builtins__": {"__import__": lambda *a, **k: math}, "__tick__": self._tick, "math": math,
                 **BUILTINS}
        exec(compile(tree, "<onboard>", "exec"), scope)
        if entry not in scope:
            raise CompileError(f"missing def {entry}(telem, mem)")
        self._fn, self.mem = scope[entry], {}

    def _tick(self, cost):
        self.ops += cost
        if self.ops > self.budget:
            raise OpLimit(f"{self.ops} ops in one step")

    def __call__(self, telem):
        self.ops = 0
        out = self._fn(dict(telem), self.mem)
        self.peak_ops = max(self.peak_ops, self.ops)
        return out
