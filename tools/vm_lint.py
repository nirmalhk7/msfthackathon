"""Check a flight/site program against the game's Python-subset rules before upload.

Usage: python3 tools/vm_lint.py flight/ascent.py
Rules from /docs/flight-vm: <= 24,576 bytes; defines step() or step_site();
no try/lambda/class/with/is/global/nonlocal/del/assert/yield; no //=, %=, **=;
only `import math`.
Learned from the real compiler: no tuples (`return a, b` or `x, y = ...`).
"""
import ast
import sys

MAX_BYTES = 24576
BANNED = {
    ast.Try: "try/except", ast.Lambda: "lambda", ast.ClassDef: "class", ast.With: "with",
    ast.Global: "global", ast.Nonlocal: "nonlocal", ast.Delete: "del", ast.Assert: "assert",
    ast.Yield: "yield", ast.YieldFrom: "yield", ast.AsyncFunctionDef: "async",
    ast.ListComp: "list comprehension", ast.DictComp: "dict comprehension",
    ast.SetComp: "set comprehension", ast.GeneratorExp: "generator", ast.Set: "set literal",
    ast.Tuple: "tuple (use a list; the VM rejects `a, b`)", ast.Starred: "starred expression",
}
if hasattr(ast, "TryStar"):
    BANNED[ast.TryStar] = "try/except*"


def lint(src: str) -> list[str]:
    errs = []
    if len(src.encode()) > MAX_BYTES:
        errs.append(f"source is {len(src.encode())} bytes > {MAX_BYTES}")
    tree = ast.parse(src)
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if not names & {"step", "step_site"}:
        errs.append("must define step(telem, mem) or step_site(telem, mem)")
    for node in ast.walk(tree):
        for kind, label in BANNED.items():
            if isinstance(node, kind):
                errs.append(f"line {node.lineno}: {label} not allowed")
        if isinstance(node, ast.Compare) and any(isinstance(o, (ast.Is, ast.IsNot)) for o in node.ops):
            errs.append(f"line {node.lineno}: `is` not allowed, use == None")
        if isinstance(node, ast.AugAssign) and isinstance(node.op, (ast.FloorDiv, ast.Mod, ast.Pow)):
            errs.append(f"line {node.lineno}: //=, %=, **= not allowed")
        if isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
            errs.append(f"line {node.lineno}: only `import math` allowed")
        if isinstance(node, ast.ImportFrom):
            errs.append(f"line {node.lineno}: from-imports not allowed")
    return errs


if __name__ == "__main__":
    path = sys.argv[1]
    problems = lint(open(path).read())
    for p in problems:
        print(f"{path}: {p}")
    print("OK" if not problems else f"{len(problems)} problem(s)")
    sys.exit(1 if problems else 0)
