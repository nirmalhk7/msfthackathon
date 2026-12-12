"""Space Race recorder: stores everything the game sends us, raw, in SQLite.

    python3 -m ingestor.recorder run      # long-running; JSON-line logs to stdout
    python3 -m ingestor.recorder tail     # last N packets, one line each
    python3 -m ingestor.recorder stats    # counts, ticks, gaps, cursor

Read-only by design: it never POSTs actions, never calls test-stand, and refuses to
call the metered /v1/company/telemetry and /v1/company/state endpoints.
`kill -USR1 <pid>` forces a reconnect; `kill <pid>` (SIGTERM) stops it cleanly.
"""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import logging
import os
import re
import signal
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

from .store import DEFAULT_DATA_DIR, REPO_ROOT, Store, now_iso, open_readonly

DEFAULT_BASE = "https://space-race.durableintel.com"
WS_BACKOFF = [0.5, 1.0, 2.0, 5.0]
HTTP_BACKOFF = [0.35, 0.8, 1.6]
# Hard block: metered, paid or state-changing routes. The recorder must never touch these.
FORBIDDEN = ("/v1/company/telemetry", "/v1/company/state", "/test-stand", "/v1/company/actions", "/v1/register")

SNAPSHOT_ENDPOINTS = [  # (path, interval_s). 1 tick = 2.5 s.
    ("/v1/health", 50), ("/v1/company/whoami", 50), ("/v1/leaderboard", 50),
    ("/v1/market/macro", 50), ("/v1/market/orderbook", 50), ("/v1/rfps", 50),
    ("/v1/p2p/listings", 50), ("/v1/p2p/contracts", 50),
    ("/v1/comms", 30),  # public comms feed only keeps 16 ticks (40 s): poll faster than that
]


# ----------------------------------------------------------------------------- secrets / logging
def load_env() -> dict:
    env = {}
    p = REPO_ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith(("SPACERACE_", "RECORDER_"))})
    return env


ENV = load_env()
TOKEN = ENV.get("SPACERACE_TOKEN") or ENV.get("SPACERACE_API_TOKEN") or ""
BASE = (ENV.get("SPACERACE_API_URL") or DEFAULT_BASE).rstrip("/")
_SECRET_RE = re.compile(r"\b(sr|wst)-[A-Za-z0-9._~\-]{4,}")


def redact(s: str) -> str:
    if TOKEN:
        s = s.replace(TOKEN, "<redacted>")
    return _SECRET_RE.sub(lambda m: m.group(1) + "-<redacted>", s)


def log(event: str, level: str = "info", **fields) -> None:
    rec = {"ts": now_iso(), "level": level, "event": event, **fields}
    sys.stdout.write(redact(json.dumps(rec, default=str)) + "\n")
    sys.stdout.flush()


# ----------------------------------------------------------------------------- one-line summaries
def summarize(kind: str, data) -> str:
    if not isinstance(data, dict):
        return str(data)[:120]
    if kind == "telemetry_pulse":
        w = data.get("home_weather") or {}
        asm = []
        for a in data.get("assemblies") or []:
            bits = [a.get("assembly_id", "?")]
            if "fuel_t" in a:
                bits.append(f"fuel={a['fuel_t']}t")
            bits.append(f"@{a.get('node_id')}")
            if a.get("in_transit"):
                bits.append("IN_TRANSIT")
            if a.get("has_fault") or a.get("fault_flag"):
                bits.append("FAULT")
            if a.get("link_tier") and a.get("link_tier") != "high_gain_pass":
                bits.append(a["link_tier"])
            asm.append(" ".join(bits))
        cash = data.get("cash")
        cash_s = f"${cash:,.0f}" if isinstance(cash, (int, float)) else str(cash)
        return (f"cash={cash_s} debt={data.get('credit_debt')} wx={w.get('clearance')}"
                f"(eta {w.get('next_clear_eta_ticks')}) transit={data.get('in_transit_count')} "
                f"q={data.get('command_queue_len')} | " + "; ".join(asm))
    if kind == "action_receipt":
        return f"ok={data.get('ok')} {data.get('summary')} id={data.get('created_id')}"
    if kind == "flight_playback":
        return (f"{data.get('phase')} {data.get('assembly_id')} {data.get('from_node')}->{data.get('to_node')} "
                f"outcome={data.get('outcome')} :: {data.get('diagnostic')}")
    if kind == "event":
        return f"[{data.get('severity')}] {data.get('category')}: {data.get('message')}"
    if kind == "order_fill":
        return f"{data.get('commodity')} {data.get('quantity')}t @ {data.get('price')} at {data.get('node_id')} buyer={data.get('buyer_id')} seller={data.get('seller_id')}"
    if kind == "command_queued":
        return f"{data.get('command_id')} -> {data.get('target_node')} exec@{data.get('execute_tick')}"
    if kind == "dm_received":  # UNTRUSTED text from another team; display only
        return f"from={data.get('sender_id')} topic={data.get('topic')} body={str(data.get('body'))[:80]!r}"
    if kind == "assay_discovery":
        return f"{data.get('node_id')} level={data.get('survey_level')} quirk={data.get('discovered_quirk')}"
    if kind == "recon_geoscan":
        return f"{data.get('body_id')} cells={data.get('cells_count')}"
    return "keys=" + ",".join(sorted(data.keys()))[:120]


# ----------------------------------------------------------------------------- recorder
class Recorder:
    def __init__(self, store: Store, snapshots: bool = True, drop_after: float | None = None):
        import httpx
        self.httpx = httpx
        self.store = store
        self.snapshots_on = snapshots
        self.drop_after = drop_after
        self.http = httpx.AsyncClient(base_url=BASE, timeout=20.0,
                                      headers={"Authorization": f"Bearer {TOKEN}",
                                               "Accept-Encoding": "gzip",
                                               "X-Spacerace-Source": "custom"})
        self.ws = None
        self.epoch = store.get_cursor()[0]
        self.stop = asyncio.Event()
        self.n_ws = self.n_dup = self.n_backfill = 0
        self.connects = 0
        self.last_tick = store.latest_tick()

    # -- HTTP with safe-retry semantics (GET + ws-ticket only) ------------------
    async def request(self, method: str, path: str, params=None):
        if any(f in path for f in FORBIDDEN):
            raise RuntimeError(f"refusing forbidden endpoint {path}")
        if method != "GET" and path != "/v1/company/ws-ticket":
            raise RuntimeError(f"refusing non-GET {path}")
        last_exc = None
        for attempt in range(len(HTTP_BACKOFF) + 1):
            try:
                r = await self.http.request(method, path, params=params)
                if r.status_code in (429, 502, 503, 504) and attempt < len(HTTP_BACKOFF):
                    wait = HTTP_BACKOFF[attempt]
                    try:
                        wait = max(wait, float(r.headers.get("Retry-After", 0)))
                    except ValueError:
                        pass
                    log("http_retry", "warn", path=path, status=r.status_code, wait_s=wait)
                    await asyncio.sleep(wait)
                    continue
                return r
            except (self.httpx.TransportError,) as e:
                last_exc = e
                if attempt < len(HTTP_BACKOFF):
                    await asyncio.sleep(HTTP_BACKOFF[attempt])
                    continue
                raise
        raise last_exc or RuntimeError("unreachable")

    # -- gap backfill ----------------------------------------------------------
    async def backfill(self, after_seq: int, reason: str) -> int:
        total_new = 0
        pages = 0
        first = True
        while True:
            r = await self.request("GET", "/v1/company/stream", {"after_seq": after_seq, "limit": 1000})
            if r.status_code != 200:
                log("backfill_failed", "error", status=r.status_code, body=r.text[:200], reason=reason)
                self.store.control("backfill_failed", self.epoch, {"after_seq": after_seq, "status": r.status_code, "reason": reason}, r.text)
                return total_new
            body = r.json()
            self.store.jsonl("backfill", r.text, body.get("stream_epoch"))
            epoch = body.get("stream_epoch", self.epoch)
            min_avail = body.get("min_available_seq") or body.get("buffer_evicted_before_seq")
            if first and after_seq > 0 and min_avail and after_seq + 1 < min_avail:  # after_seq=0: start-of-history gap already logged by hello
                self.record_gap(epoch, after_seq + 1, min_avail - 1, f"backfill:{reason}", r.text[:2000])
            first = False
            pkts = body.get("packets") or []
            if pkts:
                rows = [(p, json.dumps(p, separators=(",", ":"))) for p in pkts if "seq" in p]
                total_new += self.store.insert_packets(epoch, rows, "backfill")
                after_seq = max(p["seq"] for p in pkts if "seq" in p)
            pages += 1
            if not body.get("has_more") or not pkts:
                break
        self.n_backfill += total_new
        log("backfill", reason=reason, pages=pages, new_packets=total_new, cursor=self.store.get_cursor())
        return total_new

    def record_gap(self, epoch, from_seq, to_seq, reason, raw=None):
        info = {"from_seq": from_seq, "to_seq": to_seq, "missing": to_seq - from_seq + 1, "reason": reason}
        self.store.control("gap", epoch, info, raw)
        log("gap", "warn", epoch=epoch, **info)

    # -- hello / control frames ------------------------------------------------
    async def on_hello(self, hello: dict, raw: str) -> None:
        epoch = hello.get("stream_epoch")
        latest = hello.get("latest_seq") or 0
        min_avail = hello.get("min_available_seq") or hello.get("buffer_evicted_before_seq")
        stored_epoch, stored_seq = self.store.get_cursor()
        self.store.control("hello", epoch, None, raw)
        log("hello", epoch=epoch, current_tick=hello.get("current_tick"), latest_seq=latest,
            min_available_seq=min_avail, evicted_before_seq=hello.get("buffer_evicted_before_seq"),
            stored=(stored_epoch, stored_seq))
        if stored_epoch is None and stored_seq == 0:
            self.store.control("first_boot", epoch, {"latest_seq": latest, "min_available_seq": min_avail})
            self.store.set_cursor(epoch, 0)
            self.epoch = epoch
            if min_avail and min_avail > 1:
                self.record_gap(epoch, 1, min_avail - 1, "before_first_boot")
            return
        if epoch != stored_epoch or latest < stored_seq:
            info = {"from_epoch": stored_epoch, "from_seq": stored_seq, "to_epoch": epoch, "latest_seq": latest}
            self.store.control("epoch_change", epoch, info, raw)
            log("epoch_change", "warn", **info)
            self.store.set_cursor(epoch, 0)
            self.epoch = epoch
            if min_avail and min_avail > 1:
                self.record_gap(epoch, 1, min_avail - 1, "before_epoch_seen")
            # WS replay started from the old cursor; pull the new epoch from seq 0 over HTTP.
            await self.backfill(0, "epoch_change")
            return
        self.epoch = epoch
        if min_avail and stored_seq + 1 < min_avail:
            self.record_gap(epoch, stored_seq + 1, min_avail - 1, "evicted_while_disconnected", raw)

    async def on_frame(self, raw: str) -> None:
        self.store.jsonl("ws", raw, self.epoch)
        try:
            frame = json.loads(raw)
        except ValueError:
            self.store.control("unparseable", self.epoch, None, raw)
            log("unparseable_frame", "warn", size=len(raw))
            return
        if not isinstance(frame, dict):
            self.store.control("unknown_frame", self.epoch, None, raw)
            return
        kind = frame.get("kind")
        if "seq" not in frame:
            if kind == "hello":
                await self.on_hello(frame, raw)
            elif kind == "stream_lagged":
                self.store.control("stream_lagged", self.epoch, None, raw)
                log("stream_lagged", "warn", skipped=frame.get("skipped"), latest_seq=frame.get("latest_seq"))
                await self.backfill(self.store.get_cursor()[1], "stream_lagged")
            else:
                self.store.control(kind or "unknown_frame", self.epoch, None, raw)
                log("control_frame", kind=kind, keys=sorted(frame.keys()))
            return
        seq = int(frame["seq"])
        _, last = self.store.get_cursor()
        if seq > last + 1 and last > 0:
            log("seq_jump", "warn", last_seq=last, got_seq=seq)
            await self.backfill(last, "seq_jump")
            _, last2 = self.store.get_cursor()
            if seq > last2 + 1:
                self.record_gap(self.epoch, last2 + 1, seq - 1, "seq_jump_unrecoverable")
        new = self.store.insert_packets(self.epoch, [(frame, raw)], "ws")
        if new:
            self.n_ws += 1
        else:
            self.n_dup += 1
        self.last_tick = frame.get("tick", self.last_tick)
        log("packet", seq=seq, tick=frame.get("tick"), kind=kind, dup=not new,
            summary=summarize(kind, frame.get("data"))[:300])

    # -- WebSocket loop --------------------------------------------------------
    async def ws_loop(self) -> None:
        from websockets.asyncio.client import connect
        attempt = 0
        while not self.stop.is_set():
            try:
                r = await self.request("POST", "/v1/company/ws-ticket")
                if r.status_code != 200:
                    raise RuntimeError(f"ws-ticket HTTP {r.status_code}: {r.text[:200]}")
                ticket = r.json()["ticket"]
                _, last = self.store.get_cursor()
                ws_base = BASE.replace("https://", "wss://").replace("http://", "ws://")
                url = f"{ws_base}/ws/company/stream?" + urlencode({"ticket": ticket, "after_seq": last})
                async with connect(url, max_size=None, ping_interval=20, ping_timeout=20,
                                   open_timeout=15, close_timeout=1) as ws:
                    self.ws = ws
                    self.connects += 1
                    attempt = 0
                    log("ws_connected", after_seq=last, connects=self.connects)
                    if self.drop_after:
                        asyncio.get_running_loop().call_later(self.drop_after, self.force_reconnect, "test_drop")
                        self.drop_after = None
                    async for msg in ws:
                        if isinstance(msg, bytes):
                            msg = msg.decode("utf-8", "replace")
                        await self.on_frame(msg)
                    log("ws_closed", "warn", code=ws.close_code, reason=ws.close_reason)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # network, auth, protocol: always reconnect
                log("ws_error", "warn", error=f"{type(e).__name__}: {e}"[:300])
            finally:
                self.ws = None
            if self.stop.is_set():
                break
            wait = WS_BACKOFF[min(attempt, len(WS_BACKOFF) - 1)]
            attempt += 1
            log("ws_reconnect_wait", wait_s=wait)
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass

    def force_reconnect(self, why: str = "sigusr1") -> None:
        if self.ws is not None:
            log("ws_force_close", "warn", reason=why)
            asyncio.ensure_future(self.ws.close())

    # -- snapshots -------------------------------------------------------------
    async def snapshot_one(self, path: str) -> None:
        t0 = time.monotonic()
        try:
            r = await self.request("GET", path)
        except Exception as e:
            log("snapshot_error", "warn", endpoint=path, error=f"{type(e).__name__}: {e}"[:200])
            return
        tick = self.last_tick
        try:
            body = r.json()
            if isinstance(body, dict):
                tick = body.get("tick", body.get("current_tick", tick))
        except ValueError:
            pass
        self.store.snapshot(path, tick if isinstance(tick, int) else None, r.status_code, r.text)
        log("snapshot", endpoint=path, status=r.status_code, bytes=len(r.content), tick=tick,
            ms=round((time.monotonic() - t0) * 1000))

    async def snapshot_loop(self) -> None:
        # Stagger: endpoint i first fires at i * 5 s, then every interval_s.
        next_due = {p: time.monotonic() + i * 5.0 for i, (p, _) in enumerate(SNAPSHOT_ENDPOINTS)}
        intervals = dict(SNAPSHOT_ENDPOINTS)
        while not self.stop.is_set():
            now = time.monotonic()
            path = min(next_due, key=next_due.get)
            if next_due[path] > now:
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=next_due[path] - now)
                except asyncio.TimeoutError:
                    pass
                continue
            next_due[path] = now + intervals[path]
            await self.snapshot_one(path)

    async def heartbeat(self) -> None:
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass
            log("heartbeat", cursor=self.store.get_cursor(), tick=self.last_tick, ws_new=self.n_ws,
                ws_dup=self.n_dup, backfilled=self.n_backfill, connects=self.connects,
                connected=self.ws is not None)

    async def run(self, exit_after: float | None = None) -> None:
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, self.stop.set)
        loop.add_signal_handler(signal.SIGINT, self.stop.set)
        loop.add_signal_handler(signal.SIGUSR1, self.force_reconnect)
        if exit_after:
            loop.call_later(exit_after, self.stop.set)
        log("recorder_start", base=BASE, db=str(self.store.db_path), pid=os.getpid(),
            cursor=self.store.get_cursor(), snapshots=self.snapshots_on)
        tasks = [asyncio.create_task(self.ws_loop()), asyncio.create_task(self.heartbeat())]
        if self.snapshots_on:
            tasks.append(asyncio.create_task(self.snapshot_loop()))
        await self.stop.wait()
        log("recorder_stopping")
        if self.ws is not None:
            await self.ws.close()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.http.aclose()
        log("recorder_stopped", cursor=self.store.get_cursor(), ws_new=self.n_ws, ws_dup=self.n_dup,
            backfilled=self.n_backfill, connects=self.connects)


# ----------------------------------------------------------------------------- CLI
def cmd_run(args) -> None:
    if not TOKEN:
        raise SystemExit("SPACERACE_TOKEN / SPACERACE_API_TOKEN not set (env or .env)")
    for name in ("websockets", "httpx"):
        logging.getLogger(name).setLevel(logging.ERROR)
    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    lock = open(data_dir / "recorder.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("another recorder is already running on this data dir")
    (data_dir / "recorder.pid").write_text(str(os.getpid()))
    store = Store(data_dir, scrub=TOKEN)
    try:
        asyncio.run(Recorder(store, snapshots=not args.no_snapshots, drop_after=args.drop_after)
                    .run(exit_after=args.exit_after))
    finally:
        store.close()
        try:
            (data_dir / "recorder.pid").unlink()
        except FileNotFoundError:
            pass


def cmd_tail(args) -> None:
    db = open_readonly(Path(args.data_dir))
    q = "SELECT stream_epoch, seq, tick, kind, data_json FROM packets"
    params: list = []
    if args.kind:
        q += " WHERE kind = ?"
        params.append(args.kind)
    q += " ORDER BY stream_epoch DESC, seq DESC LIMIT ?"
    params.append(args.n)
    rows = db.execute(q, params).fetchall()[::-1]
    for ep, seq, tick, kind, data_json in rows:
        data = json.loads(data_json) if data_json else None
        print(f"e{ep} seq={seq:<6} tick={tick:<6} {kind:<16} {summarize(kind, data)}")


def cmd_stats(args) -> None:
    db = open_readonly(Path(args.data_dir))
    print("cursor:", db.execute("SELECT stream_epoch, last_seq, updated_at FROM cursor").fetchone())
    print("\npackets by epoch:")
    for ep, n, s0, s1, t0, t1, r0, r1 in db.execute(
            "SELECT stream_epoch, COUNT(*), MIN(seq), MAX(seq), MIN(tick), MAX(tick), MIN(received_at), MAX(received_at) "
            "FROM packets GROUP BY stream_epoch ORDER BY stream_epoch"):
        holes = (s1 - s0 + 1) - n
        print(f"  epoch {ep}: {n} packets, seq {s0}..{s1} ({holes} missing seqs inside range), "
              f"tick {t0}..{t1}, received {r0} .. {r1}")
    print("\npackets by kind:")
    for kind, n, t0, t1 in db.execute(
            "SELECT kind, COUNT(*), MIN(tick), MAX(tick) FROM packets GROUP BY kind ORDER BY COUNT(*) DESC"):
        print(f"  {kind:<18} {n:>7}  tick {t0}..{t1}")
    print("\npackets by source:", dict(db.execute("SELECT source, COUNT(*) FROM packets GROUP BY source").fetchall()))
    print("\ncontrol frames:", dict(db.execute("SELECT kind, COUNT(*) FROM control_frames GROUP BY kind").fetchall()))
    gaps = db.execute("SELECT received_at, stream_epoch, info_json FROM control_frames WHERE kind='gap' "
                      "ORDER BY id DESC LIMIT 10").fetchall()
    print(f"\ngaps (last {len(gaps)}):")
    for ts, ep, info in gaps:
        print(f"  {ts} epoch={ep} {info}")
    holes = db.execute(
        "SELECT stream_epoch, seq + 1 AS from_seq, nxt - 1 AS to_seq FROM ("
        " SELECT stream_epoch, seq, LEAD(seq) OVER (PARTITION BY stream_epoch ORDER BY seq) AS nxt FROM packets)"
        " WHERE nxt > seq + 1 ORDER BY stream_epoch, seq LIMIT 20").fetchall()
    print("holes in stored seqs:", holes or "none")
    print("\nsnapshots:")
    for ep, n, last, st in db.execute(
            "SELECT endpoint, COUNT(*), MAX(fetched_at), "
            "GROUP_CONCAT(DISTINCT status) FROM snapshots GROUP BY endpoint ORDER BY endpoint"):
        print(f"  {ep:<22} {n:>5}  last {last}  status {st}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python3 -m ingestor.recorder", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="record forever (JSON logs on stdout)")
    r.add_argument("--no-snapshots", action="store_true", help="stream only, no public REST snapshots")
    r.add_argument("--exit-after", type=float, help="(testing) stop after N seconds")
    r.add_argument("--drop-after", type=float, help="(testing) force-close the socket once after N seconds")
    t = sub.add_parser("tail", help="print last N packets")
    t.add_argument("-n", type=int, default=20)
    t.add_argument("--kind")
    sub.add_parser("stats", help="counts by kind, ticks, gaps, cursor")
    args = ap.parse_args(argv)
    {"run": cmd_run, "tail": cmd_tail, "stats": cmd_stats}[args.cmd](args)


if __name__ == "__main__":
    main()
