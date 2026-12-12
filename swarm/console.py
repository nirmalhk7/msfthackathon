"""The owner's page: what the Strategist sees in each industry, a place to answer it, and approve / reject buttons."""
import hashlib
import hmac
import html
import json
import logging
import secrets
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from . import agents, industries, settings
from .blackboard import Blackboard

log = logging.getLogger("console")
esc = lambda v: html.escape(str(v))  # noqa: E731
clock = lambda t: time.strftime("%H:%M", time.localtime(t))  # noqa: E731
FONT = "https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400;500;700&display=swap"
CSS = """:root{color-scheme:light dark;--bg:light-dark(#fff,#1a1a19);--ink:light-dark(#111,#f3f3ef);--soft:light-dark(#595955,#b5b5ae);
--slab:light-dark(#ecece8,#272725);--rule:light-dark(#c9c9c4,#454541);--hi:#ffe600;--bad:light-dark(#a3200d,#ff9a88)}
*{box-sizing:border-box;min-width:0}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 "Hanken Grotesk",system-ui,sans-serif}
.band{padding:clamp(24px,4vw,52px) max(5vw,16px,calc(50vw - 620px))}.slab{background:var(--slab)}
h1{font-size:clamp(32px,5vw,50px);line-height:1.05;font-weight:500;margin:0;letter-spacing:-.02em}
h2{font-size:26px;line-height:1.15;font-weight:500;margin:0 0 18px}h3{font-size:20px;font-weight:500;margin:0}
p{margin:0;max-width:68ch}.soft{color:var(--soft)}.small{font-size:14px}
header{display:flex;flex-wrap:wrap;gap:12px 32px;justify-content:space-between;align-items:end}
.two{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:clamp(24px,5vw,64px)}
.lead{font-size:18px;white-space:pre-wrap;margin-top:12px}.thread{display:grid;gap:10px;margin:20px 0 0;padding:0;list-style:none}
.thread li{padding:12px 14px;background:var(--bg);white-space:pre-wrap}.thread .you{background:var(--ink);color:var(--bg);margin-left:12%}
.thread .you b{display:block}.thread details{font-size:15px}textarea,input[type=password],input[type=text]{width:100%;font:inherit;color:var(--ink);background:var(--bg);
border:1px solid var(--soft);border-radius:0;padding:11px 12px}label{display:block;font-weight:500;margin-bottom:6px}
button{font:inherit;font-weight:700;min-height:44px;padding:0 20px;border:1px solid var(--ink);background:var(--ink);color:var(--bg);cursor:pointer;margin-top:10px}
button.alt{background:transparent;color:var(--ink)}button.go{background:var(--hi);border-color:var(--hi);color:#111}
:focus-visible{outline:3px solid var(--ink);outline-offset:2px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:clamp(24px,5vw,64px)}
.ind{border-top:1px solid var(--ink);padding:16px 0 26px;display:grid;gap:8px;align-content:start}.ind .top{display:flex;justify-content:space-between;gap:12px;align-items:start}
.fig{font-size:clamp(22px,2.6vw,30px);line-height:1.1;font-weight:500}.tag{flex:none;padding:3px 10px;font-size:14px;font-weight:700;border:1px solid var(--rule)}
.pursue{background:var(--hi);border-color:var(--hi);color:#111}.avoid{color:var(--soft)}
details{font-size:14px}summary{cursor:pointer;min-height:28px}dl{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:4px 14px;margin:8px 0}dt{color:var(--soft)}dd{margin:0}
.scroll{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:15px}td,th{text-align:left;vertical-align:top;padding:9px 14px 9px 0;border-top:1px solid var(--rule)}
th{font-weight:500;color:var(--soft);border:0}.bad{color:var(--bad)}pre{font-size:13px;overflow-x:auto;background:var(--slab);padding:12px}
.plan{border:2px solid var(--ink);padding:20px;margin-bottom:16px}.row{display:flex;flex-wrap:wrap;gap:10px}.note{background:var(--hi);color:#111;padding:12px max(5vw,16px,calc(50vw - 620px));font-weight:500}
@media(max-width:760px){.two,.grid{grid-template-columns:minmax(0,1fr)}}"""
JS = """const mark=document.body.dataset.mark,box=document.getElementById('note');setInterval(async()=>{try{
const now=await(await fetch('/version')).text();if(now!==mark&&!(box&&box.value)&&!document.querySelector('details[open]')
&&!/INPUT|TEXTAREA/.test(document.activeElement.tagName))location.replace('/')}catch(e){}},8000);"""


def session():
    """Cookie value that proves the owner key was entered. Changing the key signs everyone out."""
    return hmac.new(settings.OWNER_KEY.encode(), b"owner-page", hashlib.sha256).hexdigest()


def same(a, b):
    return bool(b) and hmac.compare_digest(a.encode(), b.encode())


def version(bb):
    return "-".join(str(bb.one(f"SELECT COALESCE(MAX(id),0) m FROM sw_{t}")["m"])
                    for t in ("messages", "briefs", "findings", "plans", "owner_notes", "tests", "decisions"))


def record(bb, form):
    """Apply one owner action. The caller has already checked that this is the owner."""
    act, note = form.get("act"), form.get("note", "").strip()[:2000]
    if act == "comment" and note:
        bb.add("owner_notes", text=note)
        return "Sent. The Strategist usually answers within a minute."
    if act in ("pause", "resume"):
        bb.store.put("swarm:paused", act == "pause")
        return ("Paused. No new plan will start; a flight already under way continues." if act == "pause"
                else "Resumed. New plans can start again.")
    if act == "stop":
        pid = int(form.get("plan", 0))
        if not bb.run("UPDATE sw_plans SET status='halted' WHERE id=? AND status IN ('approved','executing')", pid):
            return "That plan is not running."
        bb.add("decisions", plan_id=pid, digest="", decision="stop", note=note)
        bb.add("messages", kind="execution", plan_id=pid, title_en="You stopped a plan",
               body_en=f"Plan {pid} was stopped by you. No further steps will be sent.")
        return f"Plan {pid} stopped. No further steps will be sent."
    if act in ("approve", "reject"):
        plan = bb.one("SELECT * FROM sw_plans WHERE id=? AND status='waiting'", int(form.get("plan", 0)))
        if not plan or form.get("digest") != plan["digest"]:
            return "That plan is no longer waiting for a decision."
        bb.add("decisions", plan_id=plan["id"], digest=plan["digest"], decision=act, note=note)
        bb.run("UPDATE sw_plans SET status=? WHERE id=?", "approved" if act == "approve" else "rejected", plan["id"])
        if note:
            bb.add("owner_notes", text=f"About plan {plan['id']} ({act}): {note}")
        return f"Plan {plan['id']} {'approved' if act == 'approve' else 'rejected'}."
    return "Nothing was sent: the message was empty."


def plan_card(p, owner):
    steps = json.loads(p["mission"])["steps"]
    listing = "\n".join(f"{s['name']} (up to ${s['spend']:,.0f})\n  " + "\n  ".join(
        json.dumps({k: v for k, v in a.items() if k != "source"}) for a in s["actions"]) for s in steps)
    buttons = (f'<form method="post"><input type="hidden" name="plan" value="{p["id"]}">'
               f'<input type="hidden" name="digest" value="{esc(p["digest"])}"><label for="pn{p["id"]}">Note (optional)</label>'
               f'<input type="text" id="pn{p["id"]}" name="note"><div class="row"><button class="go" name="act" value="approve">'
               f'Approve up to ${p["cap_usd"]:,.0f}</button><button class="alt" name="act" value="reject">Reject</button></div></form>'
               ) if owner else "<p class=soft>Sign in below to approve or reject.</p>"
    return (f"<div class=plan><h3>Launch {esc(p['name'])} to {esc(p['node'])}</h3><p class=soft>Plan {p['id']}. Approval covers "
            f"exactly these actions and expires after {settings.PLAN_TTL_S / 60:.0f} minutes.</p><details><summary>See every action"
            f"</summary><pre>{esc(listing)}</pre></details>{buttons}</div>")


def running_card(p, owner):
    button = (f'<form method="post"><input type="hidden" name="plan" value="{p["id"]}"><button class="alt" name="act" value="stop">'
              "Stop this plan</button></form>") if owner else ""
    return (f"<div class=plan><h3>Running: {esc(p['name'])} to {esc(p['node'])}</h3><p>Plan {p['id']} may spend up to "
            f"${p['cap_usd']:,.0f}. Stopping sends no further steps; money already spent does not come back, and a rocket in "
            f"flight will not be looked after.</p>{button}</div>")


def industry_cards(bb):
    try:
        data = industries.metrics(bb)
    except (TypeError, KeyError):       # no public snapshot yet
        data = {"industries": {}}
    briefs = {b["industry"]: b for b in agents.latest_briefs(bb)}
    seen = {f["topic"]: f for f in bb.rows("SELECT * FROM sw_findings WHERE id IN "
                                           "(SELECT MAX(id) FROM sw_findings GROUP BY topic)")}
    rank = {"pursue": 0, "watch": 1, "avoid": 2}
    out = []
    for key in sorted(industries.INDUSTRIES, key=lambda k: rank.get(briefs.get(k, {}).get("stance"), 3)):
        name, what = industries.INDUSTRIES[key]
        b, f, m = briefs.get(key), seen.get(key), data["industries"].get(key, {})
        label, figure = next(iter(m.items()), ("No data yet", "–"))
        facts = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in m.items())
        out.append(
            f"<article class=ind><div class=top><div><h3>{esc(name)}</h3><span class='soft small'>{esc(what)}</span></div>"
            + (f"<span class='tag {esc(b['stance'])}'>{esc(b['stance'].title())}</span>" if b else "<span class=tag>Waiting</span>")
            + f"</div><div><div class=fig>{esc(figure)}</div><span class='soft small'>{esc(label)}</span></div>"
            + (f"<p>{esc(b['view'])}</p><p><b>Next:</b> {esc(b['next_step'])}</p>" if b else "")
            + f"<details><summary>Scout's report and figures</summary>"
            + (f"<p>{esc(f['summary'])}</p><p class=soft>{esc(f['evidence'])}</p>" if f else "") + f"<dl>{facts}</dl></details></article>")
    return "".join(out), data.get("tick")


def page(bb, owner=False, notice="", nonce=""):
    cards, tick = industry_cards(bb)
    paused, auto = bb.store.get("swarm:paused"), settings.LIVE and settings.AUTO_APPROVE
    state = "off" if not settings.LIVE else "paused" if paused else "on, approved automatically" if auto else "on"
    switch = (f"<form method=post><button class=alt name=act value={'resume' if paused else 'pause'}>"
              f"{'Allow new plans again' if paused else 'Pause new plans'}</button></form>") if owner and settings.LIVE else ""
    first = bb.one("SELECT * FROM sw_messages ORDER BY id DESC LIMIT 1")
    talk = ([(m["at"], "them", m["title_en"], m["body_en"]) for m in
             bb.rows("SELECT * FROM sw_messages ORDER BY id DESC LIMIT 6")[1:]]
            + [(n["at"], "you", "You" + ("" if n["used"] else ", waiting for an answer"), n["text"]) for n in
               bb.rows("SELECT * FROM sw_owner_notes ORDER BY id DESC LIMIT 5")])
    thread = "".join(
        f"<li class=you><b>{esc(title)}, {clock(at)}</b>{esc(body)}</li>" if who == "you" else
        f"<li><details><summary><b>{esc(title)}</b> <span class='soft small'>{clock(at)}</span></summary>{esc(body)}</details></li>"
        for at, who, title, body in sorted(talk, reverse=True)[:6])
    if owner:
        talk_form = ("<form method=post><label for=note>Your suggestion or question</label><textarea id=note name=note rows=3 "
                     "required placeholder='For example: look harder at Pharma and tell me what we need first'></textarea>"
                     "<button class=go name=act value=comment>Send to the Strategist</button></form>")
    elif settings.OWNER_KEY:
        talk_form = ("<form method=post><label for=key>Owner key</label><input type=password id=key name=key required "
                     "autocomplete=current-password><button name=act value=signin>Sign in to reply and approve</button></form>")
    else:
        talk_form = "<p>Set SWARM_OWNER_KEY to turn on replies and approvals.</p>"
    plans = bb.rows("SELECT p.*, d.name, d.node FROM sw_plans p JOIN sw_designs d ON d.id=p.design_id "
                    "WHERE p.status='waiting' ORDER BY p.id DESC")
    running = "".join(running_card(p, owner) for p in bb.rows(
        "SELECT p.*, d.name, d.node FROM sw_plans p JOIN sw_designs d ON d.id=p.design_id WHERE p.status IN ('approved','executing')"))
    tests = ""
    for d in bb.rows("SELECT d.*, t.result FROM sw_designs d LEFT JOIN sw_tests t ON t.design_id=d.id ORDER BY d.id DESC LIMIT 10"):
        r = json.loads(d["result"] or "null")
        verdict = "Waiting" if not r else "<b>Passed</b>" if r["passed"] else "<span class=bad>Failed: " + esc(
            ", ".join(k.replace("_", " ") for k, v in r["checks"].items() if not v)) + "</span>"
        tests += (f"<tr><td>{esc(d['name'])}<td>{esc(d['node'])}<td>{len(json.loads(d['modules']))}<td>${d['cost_usd']:,.0f}<td>{verdict}"
                  f"<td>{industries.usd(r['profit_today_usd']) if r else ''}</tr>")
    runs = "".join(f"<tr><td>{clock(r['at'])}<td>{esc(r['role'].title())}<td>{'Done' if r['ok'] else '<span class=bad>Failed</span>'}"
                   f"<td>${r['cost_usd']:.2f}<td>{esc(r['summary'])}</tr>" for r in
                   bb.rows("SELECT * FROM sw_runs ORDER BY id DESC LIMIT 8"))
    return (
        f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>BnL Strategist</title><link rel=stylesheet href='{FONT}'><style>{CSS}</style></head><body data-mark='{version(bb)}'>"
        + (f"<div class=note role=status>{esc(notice)}</div>" if notice else "")
        + f"<div class=band><header><h1>BnL Strategist</h1><p class=soft>{'Game tick ' + str(tick) + '. ' if tick else ''}Live actions are "
          f"<b>{state}</b>. Claude cost in 24 hours: ${bb.claude_cost_24h():.2f}.</p></header></div>"
        + "<section class='band slab'><div class=two><div>"
        + (f"<h2>{esc(first['title_en'])}</h2><p class=lead>{esc(first['body_en'])}</p><p class='soft small' style='margin-top:12px'>"
           f"Strategist, {clock(first['at'])}</p>" if first else "<h2>The Strategist has not reported yet</h2><p>The Scout reads the "
           "market first. The first report takes about two minutes.</p>")
        + f"</div><div><h2>Talk to the Strategist</h2>{talk_form}<ul class=thread>{thread}</ul></div></div></section>"
        + "<section class=band><h2>" + ("Waiting for your decision" if plans else "Nothing is waiting for your approval") + "</h2>"
        + (f"<p>Automatic approval is on. A plan starts {settings.VETO_S / 60:.0f} minutes after it appears unless you reject it "
           "or pause.</p>" if plans and auto else "") + running
        + ("".join(plan_card(p, owner) for p in plans) or "<p class=soft>A launch plan appears here only after a design passes every test. "
           + ("You turned on automatic approval, so the Executor then runs it by itself, up to "
              f"${settings.TOTAL_CAP_USD:,.0f} in total.</p>" if auto else "Nothing is sent to the game without your approval.</p>"))
        + switch + "</section>"
        + f"<section class=band style='padding-top:0'><h2>Ten industries</h2><div class=grid>{cards}</div></section>"
        + "<section class='band slab'><h2>Satellite designs tested</h2>" + (
            "<div class=scroll><table><tr><th>Design<th>Orbit<th>Parts<th>Cost<th>Result<th>Profit today</tr>" + tests + "</table></div>"
            if tests else "<p class=soft>No designs yet. The Strategist has not asked for one.</p>") + "</section>"
        + f"<section class=band><details><summary>Agent activity</summary><div class=scroll><table>{runs}</table></div></details></section>"
        + f"<script nonce='{nonce}'>{JS}</script></body></html>")


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, status=200, nonce="", cookie=None, kind="text/html"):
        data = body.encode()
        self.send_response(status)
        for k, v in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(data))),
                     ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"), ("Referrer-Policy", "same-origin"),
                     ("X-Content-Type-Options", "nosniff"),
                     ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline' https://fonts.googleapis.com; "
                      "font-src https://fonts.gstatic.com; connect-src 'self'; form-action 'self'; base-uri 'none'"
                      + (f"; script-src 'nonce-{nonce}'" if nonce else ""))):
            self.send_header(k, v)
        if cookie:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            self.send_header("Set-Cookie", f"owner={cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200{secure}")
        self.end_headers()
        self.wfile.write(data)

    def _owner(self):
        sent = SimpleCookie(self.headers.get("Cookie", "")).get("owner")
        return bool(settings.OWNER_KEY and sent and same(session(), sent.value))

    def _page(self, notice="", status=200, owner=None, cookie=None):
        nonce = secrets.token_urlsafe(12)
        self._send(page(Blackboard(), self._owner() if owner is None else owner, notice, nonce), status, nonce, cookie)

    def do_GET(self):
        if self.path == "/":
            return self._page()
        if self.path == "/healthz":
            return self._send("ok", kind="text/plain")
        if self.path == "/version":
            return self._send(version(Blackboard()), kind="text/plain")
        self._send("not found", 404, kind="text/plain")

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > 20_000:
            return self._send("too large", 413, kind="text/plain")
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode(errors="replace")).items()}
        if form.get("act") == "signin":
            if same(form.get("key", ""), settings.OWNER_KEY):
                return self._page("Signed in. You can now reply and approve.", owner=True, cookie=session())
            time.sleep(1)
            return self._page("Wrong owner key. Nothing was changed.", 403, owner=False)
        if not self._owner():
            return self._page("Please sign in first. Nothing was changed.", 403, owner=False)
        self._page(record(Blackboard(), form), owner=True)

    def log_message(self, fmt, *args):
        log.info(fmt, *args)


def serve():
    log.info("owner page on http://%s:%s", settings.CONSOLE_HOST, settings.CONSOLE_PORT)
    ThreadingHTTPServer((settings.CONSOLE_HOST, settings.CONSOLE_PORT), Handler).serve_forever()
