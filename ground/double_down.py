"""Read private ten-minute revenue evidence for the Codex dispatcher."""

import argparse
import json
import math
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .orchestrator import DESKS, END, INTERNAL, US

WINDOW = timedelta(minutes=10)


def rare_sales(cache, start, end):
    path = cache / "bnlrareearths.sqlite"
    if not path.is_file():
        return 0
    try:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            row = db.execute("select raw from desk order by id desc limit 1").fetchone()
            if not row:
                return 0
            desk = json.loads(row[0])
            if desk["company"] != US:
                return 0
            fills = set(desk["fills"])
            sales = {}
            for (raw,) in db.execute(
                "select raw from packets where run=? and kind='order_fill' and tick>? and tick<=?",
                (desk["run"], start, end),
            ):
                trade = json.loads(raw)["data"]
                if (
                    trade["id"] in fills
                    and trade["seller_id"] == US
                    and trade["buyer_id"] not in INTERNAL
                ):
                    sales[trade["id"]] = trade["price"] * trade["quantity"]
            return sum(sales.values())
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return 0


def evidence(cache, samples):
    start, end = samples[0]["tick"], samples[-1]["tick"]
    amounts = {"RareEarths": rare_sales(cache, start, end)}
    for name in DESKS.keys() - {"Satellites", "RareEarths"}:
        points = []
        for sample in samples:
            ledger = sample["desks"][name]["ledger"]
            if (
                ledger
                and ledger.get("revenue") is not None
                and start <= ledger["tick"] <= sample["tick"]
            ):
                points.append(ledger)
        if len(points) >= 2 and points[-1]["tick"] > points[0]["tick"]:
            amounts[name] = points[-1]["revenue"] - points[0]["revenue"]

    def change(key):
        return samples[-1]["channels"][key] - samples[0]["channels"][key]

    amounts["Satellites"] = change("beamed_power_revenue_usd") + change(
        "orbital_compute_revenue_usd"
    )
    # Shared utilities may include Telecom. The Ground agent must verify attribution.
    return amounts, max(0, change("utility_revenue"))


def profit_goals(samples):
    """Replay complete windows so restarts and later gains never move the goal."""
    goals = {
        name: {
            "baseline_usd": None,
            "target_usd": None,
            "current_usd": None,
            "multiple": None,
            "reached": False,
        }
        for name in DESKS
    }
    times = [datetime.fromisoformat(row["as_of"]) for row in samples]
    start = -1
    for end, row in enumerate(samples):
        cutoff = times[end] - WINDOW
        while start + 1 < end and times[start + 1] <= cutoff:
            start += 1
        # Use the last observation available at the ten-minute boundary.
        if start < 0 or cutoff - times[start] > timedelta(minutes=2):
            continue
        first = samples[start]
        for name, goal in goals.items():
            before = first["desks"][name]["ledger"]
            after = row["desks"][name]["ledger"]
            # One scan of lag is 48 ticks at 2.5 seconds per tick.
            if (
                not before
                or not after
                or before.get("profit") is None
                or after.get("profit") is None
                or not 0 <= first["tick"] - before["tick"] <= 48
                or not 0 <= row["tick"] - after["tick"] <= 48
                or before["tick"] >= after["tick"]
                or before.get("epoch") != after.get("epoch")
            ):
                continue
            delta = round(after["profit"] - before["profit"], 2)
            if delta > 0 and goal["baseline_usd"] is None:
                goal.update(
                    baseline_usd=delta,
                    target_usd=round(delta * 100, 2),
                    baseline_ticks=[before["tick"], after["tick"]],
                )
            if end == len(samples) - 1:
                goal["current_usd"] = delta
                if goal["baseline_usd"]:
                    goal["multiple"] = round(delta / goal["baseline_usd"], 4)
                    goal["reached"] = delta >= goal["target_usd"]
    return goals


def attach_accounts(root, samples, record):
    """Use desk-confirmed cumulative amounts only at matching report ticks."""
    if record:
        name, raw_tick, gross, costs = record
        tick = int(raw_tick)
        gross, costs = float(gross), float(costs)
        if (
            name not in {"Ground", "Satellites"}
            or not any(row["tick"] == tick for row in samples)
            or not all(math.isfinite(v) and v >= 0 for v in (gross, costs))
        ):
            raise ValueError(
                "Require a Ground or Satellites report tick and nonnegative finite amounts"
            )
        path = root / f"{name}-{tick}.json"
        entry = {
            "tick": tick,
            "revenue": gross,
            "costs": costs,
            "profit": round(gross - costs, 2),
        }
        if path.exists() and json.loads(path.read_text()) != entry:
            raise ValueError("Conflicting desk amounts for this tick")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry))
        tmp.replace(path)
    for row in samples:
        for name in ("Ground", "Satellites"):
            path = root / f"{name}-{row['tick']}.json"
            if path.exists():
                row["desks"][name]["ledger"] = json.loads(path.read_text())


def dispatch(cache, ack=None, record=None):
    root = cache / "orchestrator"
    latest = root / "latest.json"
    if not latest.exists():
        return {"status": "unavailable", "double_down": {}}
    current = json.loads(latest.read_text())
    now = datetime.now(UTC)
    cutoff = now - WINDOW
    if current["company"] != US or current["tick"] >= END:
        return {"status": "stopped", "double_down": {}}
    if not cutoff < datetime.fromisoformat(current["as_of"]) <= now:
        return {"status": "stale", "double_down": {}}
    file = root / "acknowledged.json"
    sent = json.loads(file.read_text()) if file.exists() else {}
    if ack:
        sent[ack] = now.isoformat()
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps(sent))
        tmp.replace(file)
    samples = []
    with (root / "history.jsonl").open() as history:
        for line in history:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row["company"] == US and datetime.fromisoformat(
                row["as_of"]
            ) < datetime.fromisoformat(current["as_of"]):
                if samples and row["tick"] < samples[-1]["tick"]:
                    samples.clear()
                samples.append(row)
    if samples and current["tick"] < samples[-1]["tick"]:
        samples.clear()
    samples.append(current)
    attach_accounts(root, samples, record)
    goals = profit_goals(samples)
    samples = [row for row in samples if datetime.fromisoformat(row["as_of"]) >= cutoff]
    amounts, utility = evidence(cache, samples)
    if "Ground" in amounts:
        utility = 0
    ready = {
        name
        for name in DESKS
        if name not in sent or datetime.fromisoformat(sent[name]) <= cutoff
    }
    return {
        "status": "ok",
        "profit_10m": goals,
        "tick": current["tick"],
        "since_tick": samples[0]["tick"],
        "verify_ground_usd": round(utility, 2) if "Ground" in ready else 0,
        "double_down": {
            name: {
                "usd": round(value, 2),
                "instruction": f"Double down on {name}. Target 100× the first positive ten-minute net profit. Verify costs and repeat demand before scaling.",
            }
            for name, value in amounts.items()
            if value > 0 and name in ready
        },
    }


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".cache"))
    parser.add_argument("--ack", choices=DESKS)
    parser.add_argument(
        "--record",
        nargs=4,
        metavar=("DESK", "TICK", "CUMULATIVE_REVENUE", "CUMULATIVE_COSTS"),
    )
    args = parser.parse_args()
    print(json.dumps(dispatch(args.cache, args.ack, args.record), indent=2))
