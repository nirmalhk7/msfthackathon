"""Rebuild shared/space-race-data.sqlite: token-free copy of everything we recorded, for the team.

Usage (repo root): python3 tools/export_shared.py
Tables: packets, snapshots, control_frames, cursor (recorder) + teststand_runs, autonomy_runs,
launch_log, notes (catalog_json, exported_at). Fails if the API token appears anywhere in the file.
"""
import glob
import json
import os
import re
import sqlite3
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "shared", "space-race-data.sqlite")
DATA = os.path.join(ROOT, "data")


def token():
    for line in open(os.path.join(ROOT, ".env")):
        if line.startswith("SPACERACE_TOKEN="):
            return line.split("=", 1)[1].strip()
    return None


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if os.path.exists(OUT):
        os.remove(OUT)
    src = sqlite3.connect(os.path.join(DATA, "recorder.sqlite"))
    con = sqlite3.connect(OUT)
    src.backup(con)
    src.close()
    con.execute("pragma journal_mode=delete")
    con.executescript("""
    create table teststand_runs(name text primary key, request_json text, response_json text);
    create table launch_log(id integer primary key autoincrement, file text, ts text, event text, line_json text);
    create table notes(key text primary key, value text);
    """)
    for req in sorted(glob.glob(os.path.join(DATA, "teststand", "*_request.json"))):
        name = os.path.basename(req)[:-len("_request.json")]
        resp = req.replace("_request.json", "_response.json")
        con.execute("insert into teststand_runs values(?,?,?)",
                    (name, open(req).read(), open(resp).read() if os.path.exists(resp) else None))
    for path in sorted(glob.glob(os.path.join(DATA, "*.log"))):
        for line in open(path):
            line = line.strip()
            if not line.startswith("{"):
                continue
            d = json.loads(line)
            con.execute("insert into launch_log(file, ts, event, line_json) values(?,?,?,?)",
                        (os.path.basename(path), d.get("ts"), d.get("event"), line))
    with urllib.request.urlopen(os.environ.get("SPACERACE_API_URL", "https://space-race.durableintel.com")
                                + "/v1/catalog", timeout=30) as r:
        con.execute("insert into notes values('catalog_json', ?)", (r.read().decode(),))
    con.execute("insert into notes values('exported_at', datetime('now'))")
    # Other teams have put token-shaped strings in public data (leaderboard names): never
    # republish them. Redact every token-shaped string in every text column.
    pat = re.compile(r"sr-[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}")
    for (t,) in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'").fetchall():
        for c in [r[1] for r in con.execute("pragma table_info(%s)" % t)]:
            q = "select rowid, %s from %s where %s like '%%sr-%%'" % (c, t, c)
            for rowid, v in con.execute(q).fetchall():
                if isinstance(v, str) and pat.search(v):
                    con.execute("update %s set %s=? where rowid=?" % (t, c), (pat.sub("sr-REDACTED", v), rowid))
    con.commit()
    con.execute("vacuum")
    con.close()
    tok = token()
    blob = open(OUT, "rb").read()
    assert not tok or tok.encode() not in blob, "token found in export"
    assert not re.search(rb"sr-[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}", blob), "token-shaped string in export"
    print("wrote %s (%.1f MB)" % (OUT, len(blob) / 1e6))


if __name__ == "__main__":
    main()
