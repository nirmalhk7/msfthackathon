"""Deterministic control daemon.

  python -m ground.daemon plan     <mission>                 show steps and the digest to approve
  python -m ground.daemon approve  <mission> <digest> <usd>  a person authorises this exact plan
  python -m ground.daemon run      <mission> [--live]        dry run unless --live

Only approved digests run live. A step whose outcome is unknown halts the mission; it is never resubmitted.
"""
import argparse
import hashlib
import json
import logging
import time

from .client import ApiError, Client
from .missions import MISSIONS
from .store import Store

log = logging.getLogger("daemon")
MAX_WIND_MS = 20.0
MAX_STREAM_AGE_S = 20.0
RECEIPT_TIMEOUT_TICKS = 12


class Halt(Exception):
    """Stop and leave the decision to a person."""


def digest(mission):
    return hashlib.sha256(json.dumps(mission, sort_keys=True).encode()).hexdigest()[:16]


class Daemon:
    def __init__(self, store, client, mission, live=False, clock=time.time):
        self.store, self.client, self.mission, self.live, self.clock = store, client, mission, live, clock
        self.key = f"{mission['id']}:{digest(mission)}"
        self.state = store.get(self.key) or {"step": 0, "start_cash": None}

    def save(self):
        self.store.put(self.key, self.state)

    def pulse(self):
        latest = self.store.latest("telemetry_pulse")
        if not latest or self.clock() - latest["received"] > MAX_STREAM_AGE_S:
            return None
        return latest

    def check_approval(self):
        grant = self.store.get(f"approval:{self.mission['id']}")
        if not grant or grant["digest"] != digest(self.mission):
            raise Halt("this exact plan has no approval")
        return min(grant["max_spend_usd"], self.mission["max_spend_usd"])

    def resolve(self, value):
        """Fill "$ref:<step>:<n>" with the id from that step's n-th receipt; ids do not exist before then."""
        if isinstance(value, dict):
            return {k: self.resolve(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.resolve(v) for v in value]
        if not (isinstance(value, str) and value.startswith("$ref:")):
            return value
        _, name, index = value.split(":")
        row = self.store.db.execute("SELECT receipts FROM actions WHERE key=? AND status='done'",
                                    (f"{self.key}:{name}",)).fetchone()
        created = json.loads(row["receipts"])[int(index)]["data"].get("created_id") if row else None
        if not created:
            raise Halt(f"{value} has no id in the receipts")
        return created

    def ready(self, step, pulse):
        """None when every precondition holds, otherwise the reason to wait."""
        data = pulse["data"]
        fleet = {a["assembly_id"]: a for a in data["assemblies"]}
        if step.get("weather"):
            w = data["home_weather"]
            if w["clearance"] != "clear" or w["wind_shear_ms"] >= MAX_WIND_MS:
                return f"weather {w['clearance']} {w['wind_shear_ms']:.1f} m/s"
        if "min_fuel_t" in step:
            name, need = step["min_fuel_t"]
            if fleet.get(name, {}).get("fuel_t", 0) < need:
                return f"{name} fuel below {need} t"
        if "arrived" in step:
            name, node = step["arrived"]
            ship = fleet.get(name)
            if ship is None:
                raise Halt(f"{name} is gone from telemetry; check flight_playback")
            if ship["in_transit"] or ship.get("node_id") != node:
                return f"{name} not at {node} yet"
        return None

    def submit(self, step, pulse, cap):
        cash = pulse["data"]["cash"]
        if self.state["start_cash"] is None:
            self.state["start_cash"] = cash
        spent = self.state["start_cash"] - cash
        if spent + step["spend"] > cap:
            raise Halt(f"step needs up to ${step['spend']:,} after ${spent:,.0f} spent; cap is ${cap:,}")
        key = f"{self.key}:{step['name']}"
        epoch, seq = self.store.cursor()
        # Journal before sending, so a crash leaves evidence rather than a silent double submit.
        with self.store.db:
            self.store.db.execute("INSERT INTO actions VALUES(?,?,?,?,?,?,?,?,?,?)", (
                key, self.mission["id"], step["name"], json.dumps(step["actions"]), "submitting",
                pulse["tick"], epoch, seq, None, None))
        self.save()
        self._send(key, step)

    def _send(self, key, step):
        """Safe to repeat: the same idempotency key cannot execute twice."""
        try:
            response = self.client.submit(step["actions"], key)
        except ApiError as err:
            self._mark(key, "rejected", str(err))
            raise Halt(f"{step['name']} rejected: {err}") from None
        self._mark(key, "queued", json.dumps(response))
        log.info("queued %s", step["name"])

    def _mark(self, key, status, response=None, receipts=None):
        with self.store.db:
            self.store.db.execute(
                "UPDATE actions SET status=?, response=COALESCE(?,response), receipts=COALESCE(?,receipts) "
                "WHERE key=?", (status, response, receipts, key))

    def settle(self, row, step, pulse):
        """True once every action has a successful receipt. HTTP 200 alone proves nothing."""
        if self.store.cursor()[0] != row["after_epoch"]:
            self._mark(row["key"], "unknown")
            raise Halt(f"{step['name']}: stream epoch changed before receipts arrived")
        receipts = self.store.packets("action_receipt", row["after_epoch"], row["after_seq"])
        if any(not r["data"]["ok"] for r in receipts):
            self._mark(row["key"], "failed", receipts=json.dumps(receipts))
            bad = next(r for r in receipts if not r["data"]["ok"])
            raise Halt(f"{step['name']} failed: {bad['data']['summary']}")
        if len(receipts) > len(step["actions"]):
            self._mark(row["key"], "unknown", receipts=json.dumps(receipts))
            raise Halt(f"{step['name']}: extra receipts; someone else is sending actions")
        if len(receipts) == len(step["actions"]):
            self._mark(row["key"], "done", receipts=json.dumps(receipts))
            log.info("confirmed %s: %s", step["name"], [r["data"]["summary"] for r in receipts])
            return True
        if pulse["tick"] - row["submitted_tick"] > RECEIPT_TIMEOUT_TICKS:
            self._mark(row["key"], "unknown", receipts=json.dumps(receipts))
            raise Halt(f"{step['name']}: {len(receipts)}/{len(step['actions'])} receipts after timeout")
        return False

    def tick(self):
        """Advance at most one transition. Returns a status string, or None when finished."""
        steps = self.mission["steps"]
        if self.state["step"] >= len(steps):
            return None
        cap = self.check_approval() if self.live else self.mission["max_spend_usd"]
        pulse = self.pulse()
        if pulse is None:
            return "waiting for fresh telemetry"
        step = steps[self.state["step"]]
        row = self.store.db.execute("SELECT * FROM actions WHERE key=?", (f"{self.key}:{step['name']}",)).fetchone()
        if row:
            if row["status"] == "submitting":
                self._send(row["key"], step)
            elif row["status"] == "queued":
                if self.settle(row, step, pulse):
                    self.state["step"] += 1
                    self.save()
            else:
                raise Halt(f"{step['name']} is {row['status']}; resolve it by hand")
            return f"{step['name']}: {row['status']}"
        if self.state["step"] or self.live:
            step = self.resolve(step)
        reason = self.ready(step, pulse)
        if reason:
            return f"{step['name']}: {reason}"
        if not self.live:
            return f"{step['name']}: would submit {[a['kind'] for a in step['actions']]}"
        self.submit(step, pulse, cap)
        return f"{step['name']}: submitted"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["plan", "approve", "run"])
    parser.add_argument("mission", choices=MISSIONS)
    parser.add_argument("digest", nargs="?")
    parser.add_argument("max_spend", nargs="?", type=float)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    mission, store = MISSIONS[args.mission](), Store()
    if args.command == "plan":
        for step in mission["steps"]:
            print(step["name"], f"(up to ${step['spend']:,})")
            for action in step["actions"]:
                print("   ", json.dumps({k: v for k, v in action.items() if k != "source"}))
        print("digest", digest(mission), "cap", mission["max_spend_usd"])
    elif args.command == "approve":
        if args.digest != digest(mission) or not args.max_spend:
            raise SystemExit("digest does not match the current plan, or no spend cap given")
        store.put(f"approval:{mission['id']}", {"digest": args.digest, "max_spend_usd": args.max_spend})
    else:
        daemon, last = Daemon(store, Client(), mission, args.live), None
        while True:
            try:
                status = daemon.tick()
            except Halt as err:
                log.error("HALT %s", err)
                raise SystemExit(2) from None
            if status != last:
                log.info(status or "mission complete")
                last = status
            if status is None or not args.live:
                return
            time.sleep(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    main()
