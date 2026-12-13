import argparse
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import httpx
from websockets.exceptions import WebSocketException

from .station import API, COMPANY, Station


def market_worker(path, company, api):
    market = Station(path, company, api)
    while True:
        try:
            market.markets()
            market.snapshot("/v1/leaderboard")
        except (httpx.HTTPError, ValueError) as exc:
            print("Market refresh failed", type(exc).__name__, flush=True)
        time.sleep(10)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["observe", "status", "execute", "smoke"])
    parser.add_argument("--db", type=Path, default=Path(".cache/ground.db"))
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--allow-paid-recovery", action="store_true")
    args = parser.parse_args()
    if args.mode == "status":
        if not args.db.is_file():
            parser.error("database missing")
        db = sqlite3.connect(args.db)
        company = db.execute("select company from owner").fetchone()[0]
        print(json.dumps(Station(args.db, company, None).status(), indent=2))
        return
    if args.mode == "execute" and not args.plan:
        parser.error("--plan required")
    token = os.environ.get("SPACERACE_API_TOKEN")
    if not token:
        parser.error("set SPACERACE_API_TOKEN")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    api = API(token)
    company = api.get(COMPANY + "whoami")["company_id"]
    s = Station(args.db, company, api)
    s.snapshot("/v1/catalog")
    s.recover = args.allow_paid_recovery
    if args.mode == "execute":
        s.plan = json.loads(args.plan.read_text())
    if args.mode == "smoke":
        s.markets()
        s.snapshot("/v1/leaderboard")
        s.session(smoke=True)
        print(json.dumps(s.status(), indent=2))
        return
    threading.Thread(
        target=market_worker, args=(args.db, company, api), daemon=True
    ).start()
    delay = 0.5
    while True:
        start = time.monotonic()
        try:
            s.session()
        except (httpx.HTTPError, WebSocketException, OSError, ValueError) as exc:
            print("Stream interrupted", type(exc).__name__, flush=True)
        if time.monotonic() - start > 10:
            delay = 0.5
        time.sleep(delay)
        delay = min(5, delay * 2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
