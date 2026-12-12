"""Human-operated, synthetic tabletop exercises. Python 3.11+, standard library."""
import argparse
import json
import shutil
import sys
from pathlib import Path


def replay(variant="baseline"):
    case = json.loads(Path(__file__).with_name("scenario.json").read_text(encoding="utf-8"))
    if case["label"] != "synthetic":
        raise ValueError("This drill accepts only its bundled synthetic scenario.")
    # Exercise cards use sequence numbers starting at one in each epoch.
    state = {"epochs": {}, "orders": {}, "duplicates": 0, "restarts": 0, "timeline": []}
    cards = list(case["events"])
    if variant == "conflict":
        cards.insert(5, ["packet", 3, "telemetry"])
    if variant == "rollback":
        cards.insert(5, ["reconnect", 1, 2])
    state["status"] = "complete"
    epoch = None
    for kind, *args in cards:
        if kind == "epoch":
            epoch, = args
            if epoch in state["epochs"]:
                raise ValueError("Exercise epoch already used")
            state["epochs"][epoch] = {"packets": {}, "floor": 1}
            continue
        if kind == "restart":
            # Round-trip the paper exercise state through a serialized checkpoint.
            state = json.loads(json.dumps(state))
            state["restarts"] += 1
            epoch = None
            continue
        if kind == "reconnect":
            floor, head = args
            epoch = next(reversed(state["epochs"]))
            current = state["epochs"][epoch]
            if head < max(map(int, current["packets"]), default=0):
                state["status"] = "paused: same-epoch head rollback"
                break
            current["floor"] = floor
        elif kind == "queued":
            order, = args
            state["orders"][(epoch + "/" + order)] = "queued"
        elif kind == "packet":
            seq, observation = args
            packets = state["epochs"][epoch]["packets"]
            key = str(seq)
            if key in packets:
                if packets[key] != observation:
                    state["status"] = f"paused: conflicting duplicate {epoch}/{seq}"
                    break
                state["duplicates"] += 1
            else:
                packets[key] = observation
                if observation.startswith("receipt:"):
                    order = epoch + "/" + observation.removeprefix("receipt:")
                    if order not in state["orders"]:
                        raise ValueError("Receipt has no corresponding exercise order")
                    state["orders"][order] = "receipt observed"
        else:
            raise ValueError("Unknown exercise card")
        current = state["epochs"][epoch]
        seen = {int(seq) for seq in current["packets"]}
        missing = sorted(set(range(1, max(seen, default=0) + 1)) - seen)
        state["timeline"].append({"card": [kind, *args], "epoch": epoch,
                                  "recoverable": [n for n in missing if n >= current["floor"]],
                                  "expired": [n for n in missing if n < current["floor"]]})
    return state


def investment(args):
    working_ticks = max(0, args.ticks - args.setup)
    available = args.cash - args.pending
    cash_after_purchase = available - args.cost
    scenarios = {}
    for name, margin in [("base", args.margin), ("downside", args.downside)]:
        gain = working_ticks * margin - args.cost
        scenarios[name] = {"gain_over_hold": gain, "ending_cash": available + gain,
                           "payback_productive_ticks": (args.cost + margin - 1) // margin if margin > 0 else None}
    reserve_intact = min(cash_after_purchase, scenarios["downside"]["ending_cash"]) >= args.reserve
    return {"hold_ending_cash": available, "max_new_spend": max(0, available - args.reserve), "productive_ticks": working_ticks,
            "one_retry_reserve": args.reserve, "cash_after_purchase": cash_after_purchase,
            "reserve_intact": reserve_intact, **scenarios,
            "decision": "consider candidate" if reserve_intact and scenarios["downside"]["gain_over_hold"] > 0 else "hold"}


def claim(args):
    evidence = replay()
    packets = evidence["epochs"][args.epoch]["packets"]
    if args.observation == "orbit":
        ids = [seq for seq, value in packets.items() if value == "orbit"]
    else:
        ids = [seq for seq, value in packets.items() if value == "receipt:" + args.observation]
    verdict = "supported in exercise" if ids else "missing evidence"
    if args.scope == "live":
        verdict = "unsupported live claim"
    return {"claim": args.observation, "scope": args.scope, "verdict": verdict,
            "synthetic_evidence_ids": [f"{args.epoch}/{seq}" for seq in ids]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    walk = commands.add_parser("replay", help="Walk the bundled exercise cards")
    walk.add_argument("--case", choices=["baseline", "conflict", "rollback"], default="baseline")
    commands.add_parser("doctor", help="Check local executable paths without launching them")
    calc = commands.add_parser("investment", help="Compare constant net cash margins against hold")
    for name, default, help_text in [
        ("cash", 2200, "starting cash"), ("pending", 0, "already committed cash"), ("cost", 1000, "upfront purchase cost"),
        ("reserve", 900, "cash needed for one repeat attempt"), ("ticks", 120, "ticks left"),
        ("setup", 20, "ticks before earnings"), ("margin", 12, "base net cash per productive tick"),
        ("downside", 8, "downside net cash per productive tick"),
    ]:
        calc.add_argument("--" + name, type=int, default=default, help=help_text)
    check = commands.add_parser("claim", help="Test a claim against bundled observations")
    check.add_argument("observation", choices=["order-1", "order-2", "orbit"])
    check.add_argument("--scope", choices=["synthetic", "live"], default="synthetic")
    check.add_argument("--epoch", choices=["A", "B"], default="A")
    args = parser.parse_args()
    if args.command == "investment":
        if min(args.pending, args.cash, args.cost, args.reserve, args.ticks, args.setup) < 0:
            parser.error("Cash, cost, reserve and tick counts must be nonnegative.")
        if args.pending > args.cash:
            parser.error("Committed cash exceeds the starting balance.")
        if args.downside > args.margin:
            parser.error("Downside net margin must be at most base margin.")
        result = investment(args)
    elif args.command == "doctor":
        result = {"python": sys.version.split()[0], "practice_ready": sys.version_info >= (3, 11),
                  "optional_tools_found": {name: shutil.which(name) is not None
                                           for name in ("curl", "jq", "claude", "codex", "az")}}
        print(json.dumps(result, indent=2))
        return
    elif args.command == "claim":
        result = claim(args)
    else:
        result = replay(args.case)
    print(json.dumps({"source": "synthetic", **result}, indent=2))


if __name__ == "__main__":
    main()
