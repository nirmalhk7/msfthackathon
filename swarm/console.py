"""The owner's page: what the swarm is doing, reports in English and Chinese, and approve / reject / comment."""
import hmac
import html
import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from . import settings
from .blackboard import Blackboard

log = logging.getLogger("console")
esc = lambda v: html.escape(str(v))  # noqa: E731
CSS = """:root{color-scheme:light dark;--bg:light-dark(#f4f5f7,#10141d);--card:light-dark(#fff,#1a2130);
--ink:light-dark(#161b26,#e9edf5);--mute:light-dark(#545d6e,#a3adc0);--line:light-dark(#d9dde5,#2d374a);
--go:light-dark(#0f7355,#4fd1a5);--no:light-dark(#b3261e,#ff8a80)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1100px;margin:auto;padding:20px}h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:28px 0 10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:12px 0}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:18px}.mute{color:var(--mute)}
.two p{white-space:pre-wrap;margin:6px 0}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:7px 8px;
border-bottom:1px solid var(--line);vertical-align:top}.wrap{overflow-x:auto}.ok{color:var(--go)}.bad{color:var(--no)}
input,textarea,button{font:inherit;padding:8px 10px;border-radius:7px;border:1px solid var(--line);background:var(--bg);
color:var(--ink)}textarea{width:100%}button{cursor:pointer;font-weight:600}pre{overflow-x:auto;font-size:13px}"""


def record(bb, form):
    """Apply one owner action. The caller has already checked the owner key."""
    act, note = form.get("act"), form.get("note", "").strip()[:2000]
    if act == "comment" and note:
        bb.add("owner_notes", text=note)
        return "Comment saved. 留言已保存。"
    if act in ("approve", "reject"):
        plan = bb.one("SELECT * FROM sw_plans WHERE id=? AND status='waiting'", int(form.get("plan", 0)))
        if not plan or form.get("digest") != plan["digest"]:
            return "That plan is no longer waiting. 该方案已不在等待状态。"
        bb.add("decisions", plan_id=plan["id"], digest=plan["digest"], decision=act, note=note)
        bb.run("UPDATE sw_plans SET status=? WHERE id=?", "approved" if act == "approve" else "rejected", plan["id"])
        if note:
            bb.add("owner_notes", text=f"About plan {plan['id']} ({act}): {note}")
        return f"Plan {plan['id']}: {act}. 已记录。"
    return "Nothing to do. 没有可执行的操作。"


def form(inner, act, en, zh, extra=""):
    return (f'<form method="post" style="margin-top:10px">{extra}{inner}<input type="password" name="key" required '
            f'placeholder="Owner key 密钥" aria-label="Owner key"> <button name="act" value="{act}">{en} {zh}</button></form>')


def page(bb, notice=""):
    out = [f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><title>BnL swarm</title>"
           f"<style>{CSS}</style><main><h1>BnL Corp. agent swarm</h1>"
           f"<p class=mute>Live execution 实际执行: <b>{'ON 已打开' if settings.LIVE else 'OFF 已关闭'}</b> · Claude cost, 24 h "
           f"Claude 费用: ${bb.claude_cost_24h():.2f} · {time.strftime('%H:%M:%S')}</p>"]
    if notice:
        out.append(f"<div class=card role=status><b>{esc(notice)}</b></div>")
    if not settings.OWNER_KEY:
        out.append("<div class=card>Set SWARM_OWNER_KEY to enable approvals. 请先设置 SWARM_OWNER_KEY 才能审批。</div>")
    out.append("<h2>Waiting for you 等待你决定</h2>")
    plans = bb.rows("SELECT p.*, d.name, d.node FROM sw_plans p JOIN sw_designs d ON d.id=p.design_id "
                    "WHERE p.status='waiting' ORDER BY p.id DESC")
    for p in plans:
        steps = json.loads(p["mission"])["steps"]
        listing = "\n".join(f"{s['name']} (up to ${s['spend']:,.0f})\n  " + "\n  ".join(
            json.dumps({k: v for k, v in a.items() if k != "source"}) for a in s["actions"]) for s in steps)
        hidden = (f'<input type=hidden name=plan value="{p["id"]}"><input type=hidden name=digest value="{esc(p["digest"])}">'
                  '<input name="note" placeholder="Note 备注" aria-label="Note"> ')
        out.append(f"<div class=card><b>Plan 方案 {p['id']}: {esc(p['name'])} → {esc(p['node'])}</b><br>Spend cap 花费上限 "
                   f"<b>${p['cap_usd']:,.0f}</b> · digest {esc(p['digest'])}<details><summary>Exact actions 具体操作</summary>"
                   f"<pre>{esc(listing)}</pre></details>{form('', 'approve', 'Approve', '批准', hidden)}"
                   f"{form('', 'reject', 'Reject', '拒绝', hidden)}</div>")
    if not plans:
        out.append("<p class=mute>Nothing needs a decision. 目前没有需要决定的事项。</p>")
    out.append("<h2>Reports 报告</h2>")
    for m in bb.rows("SELECT * FROM sw_messages ORDER BY id DESC LIMIT 8"):
        out.append(f"<div class='card two'><div lang=en><b>{esc(m['title_en'])}</b><p>{esc(m['body_en'])}</p></div>"
                   f"<div lang=zh><b>{esc(m['title_zh'])}</b><p>{esc(m['body_zh'])}</p></div></div>")
    out.append("<div class=card><b>Tell the Strategist 给策略师留言</b>" + form(
        '<textarea name="note" rows="2" aria-label="Message"></textarea> ', "comment", "Send", "发送") + "</div>")
    out.append("<h2>Designs and tests 设计与测试</h2><div class='card wrap'><table><tr><th>Design 设计<th>Orbit 轨道<th>Parts 零件"
               "<th>Cost 成本<th>Result 结果<th>Profit today 当前利润<th>With more debris 碎片增加后</tr>")
    for d in bb.rows("SELECT d.*, t.result FROM sw_designs d LEFT JOIN sw_tests t ON t.design_id=d.id ORDER BY d.id DESC LIMIT 12"):
        r = json.loads(d["result"] or "null")
        verdict = "waiting 等待" if not r else ("<b class=ok>pass 通过</b>" if r["passed"] else "<b class=bad>fail 未通过</b><br>"
                                              + "<br>".join(esc(k) for k, v in r["checks"].items() if not v))
        money = lambda k: f"${r[k]:,.0f}" if r else ""  # noqa: E731
        out.append(f"<tr><td>{d['id']}. {esc(d['name'])}<td>{esc(d['node'])}<td>{esc(', '.join(json.loads(d['modules'])))}"
                   f"<td>${d['cost_usd']:,.0f}<td>{verdict}<td>{money('profit_today_usd')}<td>{money('profit_worse_debris_usd')}</tr>")
    out.append("</table></div><h2>Findings 侦察发现</h2><div class=card>")
    out += [f"<p><b>{esc(f['topic'])}</b> (tick {f['tick']}): {esc(f['summary'])}<br><span class=mute>{esc(f['evidence'])}</span></p>"
            for f in bb.rows("SELECT * FROM sw_findings ORDER BY id DESC LIMIT 8")]
    out.append("</div><h2>Agent log 代理日志</h2><div class='card wrap'><table>")
    out += [f"<tr><td>{time.strftime('%H:%M:%S', time.localtime(r['at']))}<td>{esc(r['role'])}<td>{'ok' if r['ok'] else 'failed'}"
            f"<td>${r['cost_usd']:.2f}<td>{esc(r['summary'])}</tr>" for r in bb.rows("SELECT * FROM sw_runs ORDER BY id DESC LIMIT 12")]
    return "".join(out) + "</table></div></main>"


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, status=200):
        data = body.encode()
        self.send_response(status)
        for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(data))),
                     ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"),
                     ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send("ok")
        self._send(page(Blackboard()) if self.path == "/" else "not found", 200 if self.path == "/" else 404)

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > 20_000:
            return self._send("too large", 413)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode(errors="replace")).items()}
        bb, key = Blackboard(), form.pop("key", "")
        if not settings.OWNER_KEY or not hmac.compare_digest(key.encode(), settings.OWNER_KEY.encode()):
            time.sleep(1)
            return self._send(page(bb, "Wrong owner key; nothing was changed. 密钥不正确，没有任何更改。"), 403)
        self._send(page(bb, record(bb, form)))

    def log_message(self, fmt, *args):
        log.info(fmt, *args)


def serve():
    log.info("owner page on http://%s:%s", settings.CONSOLE_HOST, settings.CONSOLE_PORT)
    ThreadingHTTPServer((settings.CONSOLE_HOST, settings.CONSOLE_PORT), Handler).serve_forever()
