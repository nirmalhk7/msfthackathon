"""Read-only local dashboard for cached Space Race deals."""

import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from .station import API, HOST


def live_ticks(client, dial=connect):
    """Use only the clock. Discard packet bodies, including replayed messages."""
    ticket = client.post("/v1/company/ws-ticket").raise_for_status().json()["ticket"]
    query = urlencode({"ticket": ticket, "after_seq": 0})
    with dial(f"wss://{HOST}/ws/company/stream?{query}", proxy=None) as socket:
        hello = json.loads(socket.recv(timeout=30))
        tick = hello["current_tick"]
        yield tick
        while True:
            packet = json.loads(socket.recv(timeout=30))
            if packet.get("tick", 0) > tick:
                tick = packet["tick"]
                yield tick


def follow_clock(server, ticks):
    try:
        for tick in ticks:
            server.tick = tick
    except (httpx.HTTPError, WebSocketException, OSError, ValueError, KeyError):
        print("Stream interrupted. Reconnecting.", flush=True)
    finally:
        server.tick = None


def watch(server):
    with API(os.environ["SPACERACE_API_TOKEN"]).client as client:
        while True:
            follow_clock(server, live_ticks(client))
            time.sleep(5)


def cached_deals(cache):
    sources = {
        "listings": ("/v1/p2p/listings", "ground-market.*/listings.json", "listings"),
        "rfps": ("/v1/rfps", "ground-market.*/rfps.json", "rfps"),
        "contracts": (
            "/v1/company/telemetry",
            "company-telemetry.json",
            "p2p_contracts",
        ),
    }
    ticks = dict.fromkeys(sources)
    result = {view: [] for view in sources}

    def consider(view, raw):
        try:
            data = json.loads(raw)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        tick = data.get("tick")
        rows = data.get(sources[view][2])
        if (
            type(tick) is int
            and (ticks[view] is None or tick > ticks[view])
            and isinstance(rows, list)
            and all(isinstance(row, dict) for row in rows)
        ):
            ticks[view] = tick
            result[view] = rows

    database = cache / "ground.db"
    if database.is_file():
        with closing(
            sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            for view, (path, _, _) in sources.items():
                row = db.execute(
                    "select raw from snapshots where path=? order by rowid desc limit 1",
                    (path,),
                ).fetchone()
                if row:
                    consider(view, row[0])
    for view, (_, pattern, _) in sources.items():
        for file in cache.glob(pattern):
            try:
                consider(view, file.read_bytes())
            except OSError:
                continue
    return {**result, "ticks": ticks}


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            return self.send_error(403)
        if self.path == "/":
            body = Path(__file__).with_name("deals.html").read_bytes()
            mime = "text/html"
        elif self.path == "/api/clock":
            body = json.dumps({"tick": self.server.tick}).encode()
            mime = "application/json"
        elif self.path == "/api/deals":
            try:
                body = json.dumps(cached_deals(Path(".cache"))).encode()
            except sqlite3.Error:
                return self.send_error(503, "Local cache unavailable")
            mime = "application/json"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    if not os.getenv("SPACERACE_API_TOKEN"):
        raise SystemExit("Export SPACERACE_API_TOKEN before starting.")
    with ThreadingHTTPServer(("127.0.0.1", 8765), Dashboard) as server:
        print("http://127.0.0.1:8765/", flush=True)
        server.tick = None
        threading.Thread(target=watch, args=(server,), daemon=True).start()
        server.serve_forever()
