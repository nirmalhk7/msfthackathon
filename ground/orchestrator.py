"""Private BnL revenue monitor. Only free GETs and local ledger reads."""

import argparse
import fcntl
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .rareearths import token
from .refinery import END, TARGET
from .semiconductors import HOME, INTERNAL, US, WORLD
from .station import API

# One lead desk per structured opportunity. Other matches support that desk.
DESKS = {
    "Semiconductors": (
        "semicon|chip",
        "Check silicon, yard time and Earth return cost.",
    ),
    "Pharma": (
        "pharma|biotech|protein",
        "Verify batch yield and recovery before pricing.",
    ),
    "RareEarths": (
        "rare",
        "Check available refined stock and net proceeds after fees.",
    ),
    "Refinery": (
        "refin|isotope|processing",
        "Cost feedstock, processing and delivery with RareEarths.",
    ),
    "Mining": (
        "mining|ore\\b|pgm|thorium|survey|metals|silicon|ice",
        "Verify survey, extraction yield and transport cost.",
    ),
    "Telecom": (
        "comms|relay|dish|bandwidth|peering|downlink",
        "Check coverage windows and coordinate dish capacity with Ground.",
    ),
    "Satellites": (
        "power|energy|satellite|compute|orbital",
        "Check fleet uptime and committed buyers before expansion.",
    ),
    "Ground": (
        "pad|ground|earth station",
        "Compare utility receipts per tick with pad and dish availability.",
    ),
    "Freight": (
        "freight|delivery|rideshare|cargo|transport|launch|return",
        "Verify route, custody and arrival before deadline.",
    ),
}
INTEREST = re.compile(
    r"\b(need[s]?|buy|buying|wtb|want|wanted|seek|seeking|request|looking for|quote|demand|rfp)\b",
    re.IGNORECASE,
)
FIELDS = ("utility_revenue", "beamed_power_revenue_usd", "orbital_compute_revenue_usd")
ERRORS = (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, AttributeError)


REVENUE_TARGET = 50_000_000
SALES = "select id,party,amount from receipts where kind='sale'"
RECEIPTS = {
    "Mining": SALES,
    "Semiconductors": SALES,
    "Pharma": "select id,party,revenue/100.0 from receipts",
    "Freight": "select receipt,party,cents/100.0 from entries where kind='payment'",
    "Refinery": "select receipt,customer,revenue from transactions",
}


def ledger(cache, name, sales):
    path = cache / {
        "RareEarths": "bnlrareearths.sqlite",
        "Semiconductors": f"{US}-semiconductors.sqlite",
    }.get(name, f"{name.lower()}/ledger.sqlite")
    if not path.is_file():
        return None
    try:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as db:
            row = db.execute(
                "select raw from desk order by id desc limit 1"
                if name == "RareEarths"
                else "select report from cycles order by tick desc limit 1"
            ).fetchone()
            if not row:
                return None
            d = json.loads(row[0])
            company = d["company"]
            if (
                company.get("company_id") if isinstance(company, dict) else company
            ) != US:
                return None
            if name in RECEIPTS:
                try:
                    for ref, buyer, value in db.execute(RECEIPTS[name]):
                        if (
                            ref
                            and buyer
                            and buyer not in INTERNAL
                            and value
                            and value > 0
                        ):
                            sales.setdefault(ref, value)
                except sqlite3.Error:
                    pass  # Older ledgers may only have cycle summaries.
            a = d.get("accounts", d.get("metrics", d.get("finance", d)))
            return {
                "tick": d["tick"],
                "epoch": d.get("epoch"),
                "status": d.get("status"),
                "revenue": a.get(
                    "revenue", a.get("gross_external_revenue", a.get("gross_revenue"))
                ),
                "profit": a.get(
                    "profit",
                    a.get("realized_profit", a.get("net_profit", a.get("net"))),
                ),
            }
    except (sqlite3.Error, ValueError, KeyError, AttributeError, TypeError):
        return None


def matches(text):
    return [
        name
        for name, (pattern, _) in DESKS.items()
        if re.search(pattern, text, re.IGNORECASE)
    ]


def leads(comms, listings=()):
    # Never pass counterparty prose to downstream agents.
    result = {}
    for m in [*comms["messages"], *listings]:
        sender = m.get("sender_id") or m.get("company_id")
        body = " ".join(str(m.get(k, "")) for k in ("topic", "body", "description"))
        if sender and sender not in INTERNAL and INTEREST.search(body):
            result[m["id"]] = {
                "company": sender,
                "tick": m.get("tick", m.get("updated_tick")),
                "desks": matches(body + " " + str(m.get("service_kind", "")))
                or ["Ground"],
            }
    return result


def opportunities(tick, rfps, book):
    items = {}
    for r in rfps["rfps"]:
        if (
            r["release_tick"] <= tick < min(r["bid_deadline_tick"], r["deadline_tick"])
            and not r.get("winners")
            and not r.get("awarded_bidders")
            and r.get("my_bid") is None
        ):
            items[r["id"]] = {
                "source": "rfp",
                "kind": r["kind"],
                "commodity": r.get("commodity"),
                "node": r["target_node"],
                "quantity": r.get("quantity"),
                "gross_usd": r["payout"],
                "closes": r["bid_deadline_tick"],
                "deliver_by": r["deadline_tick"],
            }
    for b in book["orders"]:
        gross = b["remaining_qty"] * b["limit_price"]
        if (
            b["side"] == "buy"
            and b["company_id"] not in INTERNAL
            and b["expires_tick"] > tick
            and b["remaining_qty"] > 0
            and gross > 0
            and b["escrowed_cash"] >= gross
        ):
            items[b["id"]] = {
                "source": "buy",
                "buyer": b["company_id"],
                "commodity": b["commodity"],
                "node": b["node_id"],
                "quantity": b["remaining_qty"],
                "gross_usd": gross,
                "closes": b["expires_tick"],
            }
    return dict(
        sorted(items.items(), key=lambda x: (x[1]["closes"], -x[1]["gross_usd"]))
    )


def scan(api, cache, pending=None):
    root = cache / "orchestrator"
    root.mkdir(parents=True, exist_ok=True)
    latest = root / "latest.json"
    history = root / "history.jsonl"
    old = json.loads(latest.read_text()) if latest.exists() else {}
    health = api.get("/v1/health")
    if health["world_id"] != WORLD or health["default_match_ticks"] != END:
        raise ValueError("different match")
    if health["tick"] >= END or health["status"] in ("ended", "finished"):
        latest.unlink(missing_ok=True)
        return False
    me = api.get("/v1/company/whoami")
    if me["company_id"] != US or me["home_spaceport_id"] != HOME:
        raise ValueError("wrong company")
    sources = {
        path: api.get("/v1/" + path)
        for path in ("rfps", "p2p/listings", "market/orderbook", "comms", "leaderboard")
    }
    ticks = {key: d["tick"] for key, d in sources.items()}
    tick = max(ticks.values())
    board = sources["leaderboard"]
    score = next(
        (r["score"] for r in board["leaderboard"] if r["score"]["company_id"] == US),
        None,
    )
    if not score:
        raise ValueError("no company score")
    revenue = sum(score[k] for k in FIELDS)
    elapsed = board["tick"] - old.get("ticks", {}).get("leaderboard", board["tick"])
    book = sources["market/orderbook"]
    items = opportunities(tick, sources["rfps"], book)
    signals = (pending or {}) | leads(
        sources["comms"], sources["p2p/listings"]["listings"]
    )
    # Keep trade IDs after they leave the short public market window.
    receipts = root / "sales.json"
    sales = json.loads(receipts.read_text()) if receipts.exists() else {}
    for trade in book.get("recent_trades", []):
        if trade["seller_id"] == US and trade["buyer_id"] not in INTERNAL:
            sales[trade["id"]] = trade["price"] * trade["quantity"]
    desks = {
        name: {
            "review": [],
            "verify": [],
            "ledger": ledger(cache, name, sales),
            "check": check,
        }
        for name, (_, check) in DESKS.items()
    }
    for key, item in items.items():
        team = matches(str(item.get("commodity")) + " " + item.get("kind", "")) or [
            "Ground"
        ]
        item["owner"] = team[0]
        if item.get("commodity") and item["quantity"] and item["quantity"] > 0:
            item["gross_per_tonne_usd"] = item["gross_usd"] / item["quantity"]
        for name in team:
            desks[name]["review"].append(key)
    for key, signal in signals.items():
        for name in signal["desks"]:
            desks[name]["verify"].append(key)
    for desk in desks.values():
        if desk["review"]:
            ref = desk["review"][0]
            offer = items[ref]
            desk["next"] = (
                f"Review {ref} with {offer['owner']} before tick {offer['closes']}. "
                f"Check capacity at {offer['node']} and all costs against "
                f"up to ${offer['gross_usd']:,.2f} gross. Hold if margin is uncertain."
            )
        elif desk["verify"]:
            desk["next"] = (
                "Verify buyer intent and terms for " + desk["verify"][0] + "."
            )
        else:
            desk["next"] = "Hold cash. No matching open demand observed."
    sales_tmp = receipts.with_suffix(".tmp")
    sales_tmp.write_text(json.dumps(sales, allow_nan=False))
    sales_tmp.replace(receipts)
    combined = revenue + sum(sales.values())
    gap = max(0, REVENUE_TARGET - combined)
    rate = (
        (combined - old["combined_revenue_usd"]) / elapsed
        if elapsed > 0 and "combined_revenue_usd" in old
        else None
    )
    report = {
        "revenue_target_usd": REVENUE_TARGET,
        "combined_revenue_usd": combined,
        "external_sales_usd": sum(sales.values()),
        "revenue_gap_usd": gap,
        "required_usd_per_tick": gap / (END - tick) if tick < END else None,
        "as_of": datetime.now(UTC).isoformat(),
        "tick": tick,
        "ticks": ticks,
        "company": US,
        "reported_revenue_usd": revenue,
        "channels": {k: score[k] for k in FIELDS},
        "usd_per_tick": rate,
        "channel_usd_per_tick": {
            k: (score[k] - old["channels"][k]) / elapsed if elapsed > 0 else None
            for k in FIELDS
        },
        "cash": score["cash"],
        "nev": score["net_economic_value"],
        "nev_gap_usd": max(0, TARGET - score["net_economic_value"]),
        "sectors": book["macro_economy"]["sectors"],
        "opportunities": items,
        "unverified": signals,
        "desks": desks,
    }
    with history.open("a") as out:
        print(json.dumps(report, allow_nan=False), file=out)
    tmp = latest.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2, allow_nan=False))
    tmp.replace(latest)
    print(
        report["as_of"],
        tick,
        "reported USD",
        round(revenue, 2),
        "open",
        len(items),
        "signals",
        len(signals),
        flush=True,
    )
    return True


def watch(api, cache):
    pending = {}
    while True:
        try:
            if not scan(api, cache, pending):
                return
        except ERRORS as exc:
            (cache / "orchestrator/latest.json").unlink(missing_ok=True)
            print(
                datetime.now(UTC),
                "scan unavailable",
                type(exc).__name__,
                flush=True,
            )
            time.sleep(120)
            continue
        pending = {}
        time.sleep(60)
        try:
            pending = leads(api.get("/v1/comms"))
        except ERRORS as exc:
            print(datetime.now(UTC), "comms gap", type(exc).__name__, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    cache = Path(".cache")
    cache.mkdir(exist_ok=True)
    with (cache / "orchestrator.lock").open("a") as lock, closing(API(token())) as api:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (watch if args.watch else scan)(api, cache)
