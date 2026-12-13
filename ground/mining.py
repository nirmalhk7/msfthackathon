"""BnL Mining. Read-only by default. --quote allows nonbinding research quotes only."""

import argparse
import fcntl
import json
import math
import re
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path

from .freight import division_records
from .mining_screen import (
    engineer,
    exit_screen,
    exports,
    historical,
    licenses,
    negotiate,
    process,
    rank,
    sourcing,
    transport_review,
)
from .rareearths import positive, token
from .semiconductors import HOME, INTERNAL, US, WORLD, Reader

ROOT = Path(".cache/mining")
TARGET = 50_000_000
END = 10080
EPOCH = 13
GOODS = {
    "water_ice",
    "regolith",
    "pgms",
    "rare_earths",
    "refined_rare",
    "silicon",
    "metals",
    "structural_parts",
    "thorium_isotopes",
    "avionics",
    "lox",
}
TOPIC = re.compile(
    r"ore\b|survey|mine\b|mining|asteroid|silicon|ice\b|rare|metal|pgm|platinum|regolith|parts|haul|freight|cargo|refin|extract|blueprint|autonomy|mass.driver",
    re.IGNORECASE,
)


@contextmanager
def lock(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    with (root / "lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def initialize(db):
    db.executescript("""
    create table if not exists receipts(id text primary key,kind text,amount real,item text,qty real,node text,party text);
    create table if not exists evidence(seq integer primary key,tick integer,kind text,data text);
    create table if not exists cycles(id integer primary key,observed text default current_timestamp,tick integer,seq integer,report text);
    create table if not exists history(source text,tick integer,data text,unique(source,tick,data));
    create table if not exists stopped(reason text);
    create table if not exists outreach(tick integer primary key,key text unique,state text,payload text);
    create table if not exists lot_estimates(bid text,node text,commodity text,qty real,eta integer,
        observed integer,expires integer,costs text,alternative real,primary key(bid,observed));
    """)


def record(db, key, kind, amount, item=None, qty=0, node=None, party=None):
    """Only reconciled Mining receipts. Never infer sales from company cash deltas."""
    if not key or not all(math.isfinite(x) and x >= 0 for x in (amount, qty)):
        raise ValueError("invalid amount")
    if kind not in {
        "production",
        "purchase",
        "used",
        "sale",
        "expense",
        "capex",
        "savings",
    }:
        raise ValueError("unknown receipt")
    if kind == "sale" and (not party or party in INTERNAL or not amount):
        raise ValueError("external sale required")
    if (
        qty
        and (not item or not node)
        or not qty
        and (kind in {"production", "purchase", "used"} or item in GOODS)
    ):
        raise ValueError("missing stock details")
    row = (key, kind, amount, item, qty, node, party)
    prior = db.execute("select * from receipts where id=?", (key,)).fetchone()
    if prior:
        if prior != row:
            raise ValueError("conflicting receipt")
        return
    if kind in {"sale", "used"} and qty > accounts(db)["inventory"].get(node, {}).get(
        item, 0
    ):
        raise ValueError("unallocated inventory")
    db.execute("insert into receipts values(?,?,?,?,?,?,?)", row)


def accounts(db):
    cash = defaultdict(float)
    stock = defaultdict(dict)
    customers = set()
    produced = defaultdict(float)
    for _, kind, value, item, qty, node, party in db.execute("select * from receipts"):
        cash[kind] += value
        if kind == "sale":
            customers.add(party)
        if kind == "production":
            produced[item] += qty
        if qty and kind in {"production", "purchase", "sale", "used"}:
            stock[node][item] = stock[node].get(item, 0) + (
                qty if kind in {"production", "purchase"} else -qty
            )
    spent = cash["capex"] + cash["expense"] + cash["purchase"] + cash["production"]
    profit = cash["sale"] - spent
    return {
        "revenue": cash["sale"],
        "expenses": spent,
        "profit": profit,
        "savings": cash["savings"],
        "inventory": dict(stock),
        "produced": dict(produced),
        "customers": sorted(customers),
        "capex": cash["capex"],
        "roi": profit / spent if spent else None,
        "progress": profit / TARGET,
    }


def cost_lot(db, bid, node, commodity, qty, eta, observed, expires, costs, alternative):
    """Private verified lot estimate. Exclude the selling fee derived from the live book."""
    db.execute(
        "insert into lot_estimates values(?,?,?,?,?,?,?,?,?)",
        (
            bid,
            node,
            commodity,
            qty,
            eta,
            observed,
            expires,
            json.dumps(costs, allow_nan=False),
            alternative,
        ),
    )


def opportunities(db, market, tick):
    """Require allocated Mining stock, current quote evidence and sufficient bid depth."""
    inventory = accounts(db)["inventory"]
    lots = []
    for b in market["bids"]:
        row = db.execute(
            """select node,commodity,qty,eta,expires,costs,alternative
                          from lot_estimates where bid=? and observed<=? order by observed desc limit 1""",
            (b["id"], tick),
        ).fetchone()
        if not row:
            continue
        node, k, qty, eta, expires, costs, alternative = row
        if (
            node != b["node_id"]
            or k != b["commodity"]
            or not positive(qty)
            or qty > min(b["remaining_qty"], inventory.get(node, {}).get(k, 0))
        ):
            continue
        gross = qty * b["limit_price"]
        parts = json.loads(costs)
        fees = parts.get("fees", 0)
        if fees is None or fees < 0:
            continue
        parts["fees"] = fees + gross * market["fee"]
        lots.append(
            {
                "order": b["id"],
                "node": node,
                "commodity": k,
                "qty": qty,
                "gross": gross,
                "eta": eta,
                "ticks": min(expires, b["expires_tick"]) - tick,
                "alternative": alternative,
                "costs": parts,
            }
        )
    return rank(lots, END - tick)


def trade(book, tick):
    fee = book["clearing_fee_bps"] / 10000
    if not 0 <= fee < 1:
        raise ValueError("invalid fee")
    orders = [
        o
        for o in book["orders"]
        if o["company_id"] not in INTERNAL
        and o["commodity"] in GOODS
        and o["expires_tick"] > tick
        and positive(o["remaining_qty"])
        and positive(o["limit_price"])
    ]
    bids = [
        o
        for o in orders
        if o["side"] == "buy"
        and o["escrowed_cash"] >= o["limit_price"] * o["remaining_qty"]
    ]
    asks = [o for o in orders if o["side"] == "sell"]
    return {
        "bids": bids,
        "asks": asks,
        "fee": fee,
        "shortages": [
            b["id"]
            for b in bids
            if not any(
                a["node_id"] == b["node_id"] and a["commodity"] == b["commodity"]
                for a in asks
            )
        ],
    }


def logistics(market, listings):
    routes = []
    fee = market["fee"]
    for b in market["bids"]:
        for a in market["asks"]:
            if b["commodity"] != a["commodity"] or a["company_id"] == b["company_id"]:
                continue
            qty = min(b["remaining_qty"], a["remaining_qty"])
            carriers = [
                l
                for l in listings
                if l["company_id"] not in INTERNAL
                and l["service_kind"] == "haulage"
                and l["node_id"] == a["node_id"]
                and l["destination_node"] == b["node_id"]
                and positive(l["capacity"])
                and positive(l["unit_price"])
            ]
            if a["node_id"] == b["node_id"]:
                carriers = [{"company_id": None, "unit_price": 0, "capacity": qty}]
            for l in carriers:
                q = min(qty, l["capacity"])
                spend = q * (a["limit_price"] * (1 + fee) + l["unit_price"])
                gross = q * b["limit_price"]
                spend += gross * fee
                routes.append(
                    {
                        "ask": a["id"],
                        "bid": b["id"],
                        "carrier": l["company_id"],
                        "tonnes": q,
                        "freight_per_t": l["unit_price"],
                        "spread_before_risk": round(gross - spend, 6),
                        "extra_cost_room": gross / 1.25 - spend,
                        "expires": min(a["expires_tick"], b["expires_tick"], END),
                    }
                )
    return sorted(routes, key=lambda r: -r["spread_before_risk"])


def explore(db, packets, nodes):
    for p in packets:
        if p["kind"] in (
            "assay_discovery",
            "recon_geoscan",
            "dm_received",
            "action_receipt",
            "event",
        ):
            db.execute(
                "insert or ignore into evidence values(?,?,?,?)",
                (p["seq"], p["tick"], p["kind"], json.dumps(p["data"])),
            )
    surveys = {}
    for tick, data in db.execute(
        "select tick,data from evidence where kind='assay_discovery' order by seq"
    ):
        s = json.loads(data)
        surveys[s["node_id"]] = dict(s, tick=tick)
    deposits = {
        k: s["revealed_deposits"] for k, s in surveys.items() if s["revealed_deposits"]
    }
    sites = [
        {
            k: n.get(k)
            for k in (
                "id",
                "body_id",
                "kind",
                "solar_flux",
                "lighting_mode",
                "collision_risk_pct",
                "ambient_temp_k",
                "gravity_ms2",
                "has_atmosphere",
            )
        }
        for n in nodes
        if n["kind"] == "asteroid"
        or (n["kind"] == "surface" and n["body_id"] != "earth")
    ]
    return {
        "surveys": len(surveys),
        "levels": {k: s["survey_level"] for k, s in surveys.items()},
        "deposits": deposits,
        "sites": sites,
        "licensing_candidates": [
            k
            for k, s in surveys.items()
            if s["direct_survey"] and (k in deposits or s["discovered_quirk"])
        ],
    }


def guard(h, e, me, hello, tick, seq, profit):
    if (
        me["company_id"] != US
        or me["name"] != "BnL Corp."
        or me["home_spaceport_id"] != HOME
        or e["date"] != "December 12, 2026"
        or e["title"] != "SPACE RACE"
        or h["world_id"] != WORLD
        or h["default_match_ticks"] != END
        or e["default_match_ticks"] != END
        or hello["kind"] != "hello"
        or hello["company_id"] != US
        or hello["stream_epoch"] != EPOCH
        or h["tick"] < tick
        or me["stream_latest_seq"] < seq
        or hello["latest_seq"] < me["stream_latest_seq"]
        or max(h["tick"], e.get("tick", 0), me["tick"], hello["current_tick"]) >= END
        or h["status"] in ("ended", "finished")
        or profit >= TARGET
    ):
        return "stop"
    return (
        "paused"
        if h["paused"] or e.get("paused") or h["status"] != "ok"
        else "read-only"
    )


def declined(m):
    return bool(
        re.search(
            r"\b(?:not buying (?:a |the )?price report|no thanks|do not contact|stop messaging|not interested in (?:a |the )?price report)\b",
            str(m.get("body", "")),
            re.IGNORECASE,
        )
    )


def interest(r, after=None):
    return bool(
        r["revenue"]
        or r["proposals"]
        or any(
            m.get("sender_id") not in INTERNAL
            and m.get("recipient_id") == US
            and (
                (
                    after is not None
                    and m.get("sender_id") == "co-37003"
                    and m.get("tick", after + 1) > after
                )
                or not declined(m)
                and re.search(
                    r"mining|market read|price report|trade history|commodity report|market report|BnL intel",
                    str(m.get("topic")) + " " + str(m.get("body")),
                    re.IGNORECASE,
                )
            )
            for m in r["messages"]
        )
    )


def quote_threads(db):
    """Track verified Mining outreach. Company DMs alone cannot prove agreement."""
    sent = {}
    for tick, payload in db.execute("select tick,payload from outreach order by tick"):
        for action in json.loads(payload)["actions"]:
            if action.get("kind") == "send_comms" and action.get("recipient_id"):
                sent[action["recipient_id"], action["topic"], action["body"]] = tick
    threads = {}
    for tick, data in db.execute(
        "select tick,data from evidence where kind='dm_received' order by seq"
    ):
        m = json.loads(data)
        sender, recipient = m.get("sender_id"), m.get("recipient_id")
        if sender == US and recipient and recipient not in INTERNAL:
            key = recipient, m.get("topic"), m.get("body")
            if key in sent and tick >= sent[key]:
                threads[recipient] = {
                    "party": recipient,
                    "topic": m["topic"],
                    "sent": tick,
                    "reply": None,
                    "shared": None,
                }
            elif recipient in threads:
                threads[recipient]["shared"] = tick
        elif recipient == US and sender in threads:
            threads[sender]["reply"] = tick
    return sorted(threads.values(), key=lambda row: row["sent"], reverse=True)


def rig_offers(db, listings, contracts, tick):
    """Shortlist paid licenses for review. No settlement inferred."""
    from .satellites import sales

    result = {}
    for (raw,) in db.execute(
        "select data from evidence where kind='action_receipt' and data like '%BnL-Mine11%'"
    ):
        receipt = json.loads(raw)
        bp = receipt.get("created_id") or ""
        if not (
            receipt.get("ok")
            and re.fullmatch(r"bp-\d+", bp)
            and receipt.get("summary") == f"registered blueprint 'BnL-Mine11' ({bp})"
        ):
            continue
        for row in listings:
            if (
                row["company_id"] != US
                or row["service_kind"] != "software_license"
                or row["capacity"] < 1
                or not positive(row["unit_price"])
                or f"blueprint_license {bp} " not in row["description"]
            ):
                continue
            candidates = [
                c
                for c in contracts
                if c["terms"].get("blueprint_id") == bp
                and positive(c["payment"])
                and c["payment"] <= 60000
            ]
            result[bp] = {
                "price": row["unit_price"],
                "eligible": sales(candidates, {bp: row["unit_price"]}, tick)
                if tick + 2 < END
                else [],
            }
    return result


def report_price(listings):
    for offer in listings:
        if (
            offer.get("company_id") == US
            and offer.get("service_kind") == "survey_intel"
            and offer.get("unit_price") == 2
            and offer.get("capacity", 0) >= 1
            and offer.get("description", "").startswith(
                "BnL Mining $2 price check by DM."
            )
        ):
            return 2
    return 10


def repeat_buyers(db, market, tick, price=10):
    """Find recent repeat buyers with a cheaper local alternative at full batch size."""
    previous = {
        a.get("recipient_id")
        for row in db.execute("select payload from outreach")
        for a in json.loads(row[0])["actions"]
    }
    for row in db.execute("select data from evidence where kind='dm_received'"):
        message = json.loads(row[0])
        if message.get("recipient_id") == US and declined(message):
            previous.add(message["sender_id"])
    seen = set()
    batches = defaultdict(lambda: defaultdict(list))
    for row in db.execute(
        "select data from history where source='market/orderbook' and tick>=?",
        (tick - 192,),
    ):
        for f in json.loads(row[0]).get("recent_trades", []):
            buyer = f["buyer_id"]
            if (
                f["id"] in seen
                or buyer in INTERNAL
                or buyer in previous
                or f["commodity"] not in GOODS
                or not tick - 192 <= f["tick"] <= tick
                or not re.fullmatch(r"co-[0-9]+", buyer)
                or not re.fullmatch(r"[a-z0-9_]+", f["node_id"])
                or not positive(f["quantity"])
                or not positive(f["price"])
            ):
                continue
            seen.add(f["id"])
            batches[buyer, f["commodity"], f["node_id"]][f["tick"]].append(f)
    leads = []
    for (buyer, item, node), clears in batches.items():
        latest = max(clears)
        if len(clears) < 2 or tick - latest > 96:
            continue
        fills = clears[latest]
        qty = math.fsum(f["quantity"] for f in fills)
        benchmark = math.fsum(f["quantity"] * f["price"] for f in fills) * (
            1 + market["fee"]
        )
        local = sourcing(market, item, node, qty, buyer)["local"]
        cost = local["buy_limit_total"]
        if cost is None or benchmark - cost <= price or local["expires"] <= tick + 1:
            continue
        leads.append(
            {
                "buyer": buyer,
                "item": item,
                "node": node,
                "tonnes": qty,
                "last_tick": latest,
                "potential_savings": round(benchmark - cost, 4),
                "expiry": min(local["expires"], END),
            }
        )
    return sorted(leads, key=lambda x: -x["potential_savings"])


def offers(db, r, cost):
    """Only nonbinding research quotes. Zero incremental simulator cost required."""
    if (
        r["status"] != "read-only"
        or r["company"] != US
        or r["epoch"] != EPOCH
        or r["profit"] >= TARGET
        or r["tick"] + 4 >= END
        or cost != 0
        or interest(r)
        or db.execute("select 1 from stopped").fetchone()
    ):
        return []
    prior = []
    for tick, state, payload in db.execute(
        "select tick,state,payload from outreach order by tick"
    ):
        if state != "queued" or tick >= r["tick"]:
            return []
        if any(
            a.get("topic") == "BnL Mining price report"
            for a in json.loads(payload)["actions"]
        ):
            prior.append(tick)
    private_reply = False
    if prior:
        if r["tick"] - prior[-1] < 96:
            return []
        private_reply = interest(r, prior[0])
        for row in db.execute("select report from cycles where tick>?", (prior[0],)):
            previous = json.loads(row[0])
            if interest(previous):
                return []
            private_reply = private_reply or interest(previous, prior[0])
    if len(prior) >= 3:
        price = report_price(r.get("shared_listings", []))
        leads = repeat_buyers(db, r.get("market", {}), r["tick"], price)
        if not leads:
            return []
        lead = leads[0]
        return [
            {
                "kind": "send_comms",
                "recipient_id": lead["buyer"],
                "topic": "BnL Mining price report",
                "body": f"Buying more {lead['item']} at {lead['node']}? At tick {r['tick']}, posted asks covered {lead['tonnes']:.6g} t below the tick {lead['last_tick']} clearing price. BnL Mining quotes ${price} for a fresh depth and fee check at your next size. DM tonnes if interested. Nonbinding, no supply guaranteed.",
            }
        ]
    messages = []
    if (
        not private_reply
        and len(prior) in (0, 2)
        and any(
            l["id"] == "lst-43677"
            and l["company_id"] == "co-37003"
            and l["service_kind"] == "survey_intel"
            for l in r["listings"]
        )
    ):
        messages.append(
            {
                "kind": "send_comms",
                "recipient_id": "co-37003",
                "topic": "BnL Mining market research",
                "body": "Joabin, for your Knowledge Exchange, BnL Mining quotes $350 for a historical leo_return trade report covering metals, silicon and structural parts. Includes observed fill prices, volumes and ticks from 5190 to 5285, plus a fresh book check. Nonbinding. Interested?",
            }
        )
        if prior:
            first = json.loads(
                db.execute(
                    "select payload from outreach where tick=?", (prior[0],)
                ).fetchone()[0]
            )
            if any(a["recipient_id"] == "co-37003" for a in first["actions"]):
                messages[0]["body"] = (
                    "Joabin, we can lower our historical leo_return report to $250 for a single delivery in our standard table format. Includes the same three commodities, observed prices and volumes, source ticks and current book check. Nonbinding."
                )
            else:
                messages.clear()
    price = (20, 15, 10)[len(prior)]
    if len(prior) == 1:
        # One private follow-up per known buyer, only with current market evidence.
        if any(
            l["id"] == "lst-43169"
            and l["company_id"] == "co-42476"
            and l["service_kind"] == "refining"
            and "buy refined_rare" in l.get("description", "").lower()
            for l in r["listings"]
        ):
            messages.append(
                {
                    "kind": "send_comms",
                    "recipient_id": "co-42476",
                    "topic": "BnL Mining price report",
                    "body": f"Is your leo_return yard still buying refined rare earths or ice? BnL Mining quotes ${price} for a one-time cross-hub sourcing check on either. Includes available asks, quantities and fees. No stock or freight promised. Nonbinding.",
                }
            )
        # PlanetaryHuman bought oxygen at leo_return in trd-44499.
        oxygen = {}
        for a in r.get("market", {}).get("asks", []):
            if a["commodity"] == "lox" and a["company_id"] != "co-38318":
                node = a["node_id"]
                oxygen[node] = min(oxygen.get(node, math.inf), a["limit_price"])
        if (
            "leo_return" in oxygen
            and oxygen.get("leo_freeflyer", math.inf) < oxygen["leo_return"]
        ):
            messages.append(
                {
                    "kind": "send_comms",
                    "recipient_id": "co-38318",
                    "topic": "BnL Mining oxygen price report",
                    "body": f"Still sourcing oxygen? At tick {r['tick']}, leo_freeflyer asks were below leo_return. BnL Mining quotes ${price} for a volume-specific comparison with fees and break-even freight. DM tonnes needed. Nonbinding analysis only, no transport or stock included.",
                }
            )
    messages.append(
        {
            "kind": "send_comms",
            "recipient_id": None,
            "topic": "BnL Mining price report",
            "body": f"BnL Mining quotes ${price} for one commodity price report by DM. Pick a hub and mineral or oxygen. Get current bids, asks, available tonnes and a sourcing ceiling after fees. We flag thin markets and missing quotes. DM co-36910 with hub and item. Nonbinding.",
        }
    )
    return messages


def publish(db, r, cost, post):
    messages = offers(db, r, cost)
    if not messages:
        return 0
    key = f"bnl-mining-{US}-{EPOCH}-{r['tick']}"
    payload = {"actions": messages, "idempotency_key": key}
    # Persist before sending. A timeout blocks further prices pending reconciliation.
    with db:
        db.execute(
            "insert into outreach values(?,?,?,?)",
            (r["tick"], key, "pending", json.dumps(payload)),
        )
    reply = post("/v1/company/actions", payload)
    if (
        reply.get("company_id") != US
        or not reply.get("ok")
        or reply.get("queued") != len(messages)
    ):
        raise RuntimeError("Unconfirmed Mining quote batch")
    with db:
        db.execute("update outreach set state='queued' where key=?", (key,))
    return len(messages)


def run(root, api, stop=False, quote=False):
    try:
        with lock(root):
            path = root / "ledger.sqlite"
            path.touch(mode=0o600, exist_ok=True)
            with closing(sqlite3.connect(path)) as db:
                initialize(db)
                with db:
                    r = cycle(db, root, api, stop)
                if quote and r["status"] == "read-only":
                    r["quotes_queued"] = publish(
                        db, r, r["communication_cost"], api.post
                    )
                    r["outreach"] = [
                        (tick, state, len(json.loads(payload)["actions"]))
                        for tick, state, payload in db.execute(
                            "select tick,state,payload from outreach order by tick"
                        )
                    ]
                tmp = root / "dashboard.tmp"
                tmp.write_text(dashboard(r))
                tmp.chmod(0o600)
                tmp.replace(root / "dashboard.md")
                return r
    except BlockingIOError:
        return {"status": "busy"}


def cycle(db, root, api, stop):
    a = accounts(db)

    def halt(reason):
        db.execute("insert into stopped values(?)", (reason,))
        return dict(status="stop", reason=reason, **a)

    stopped = db.execute("select reason from stopped").fetchone()
    if stopped:
        return dict(status="stop", reason=stopped[0], **a)
    if stop or a["profit"] >= TARGET:
        return halt("user stop" if stop else "target achieved")
    tick, seq = db.execute(
        "select tick,seq from cycles order by id desc limit 1"
    ).fetchone() or (4524, 0)
    h = api.get("/v1/health")
    e = api.get("/v1/event")
    me = api.get("/v1/company/whoami")
    if me["company_id"] != US or h["world_id"] != WORLD or h["tick"] >= END:
        return halt("identity, world or cutoff")
    hello = api.hello()
    status = guard(h, e, me, hello, tick, seq, a["profit"])
    if status == "stop":
        return halt("identity, epoch, clock or match changed")
    if status == "paused":
        return dict(status=status, tick=h["tick"], **a)
    return observe(db, root, api, me, h, hello, tick, seq, a, halt)


def dashboard(r):
    header = f"# BnL Mining · {US} · {r['status']} · tick {r.get('tick', '—')}\n\n**Realized profit ${r['profit']:,.2f} / $50,000,000 ({r['progress']:.4%})**\n"
    if r["status"] != "read-only":
        return header + r.get("reason", "")
    if "outreach" in r:
        header = header.replace("read-only", "quotes only")
        header += f"\nNonbinding quote batches (tick, state, count) `{r['outreach']}`\n"
    return header + "\n" + details(r)


def archive(cache, after, latest):
    """Recover missing free packets only from verified BnL runs of this epoch."""
    path = cache / "bnlrareearths.sqlite"
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("select company from owner").fetchone() != (US,):
            return []
        return [
            json.loads(row[0])
            for row in db.execute(
                "select raw from packets join runs on packets.run=runs.id where epoch=? and seq>? and seq<=? order by seq",
                (EPOCH, after, latest),
            )
        ]


def observe(db, root, api, me, h, hello, prior, seq, a, halt):
    stream = api.get("/v1/company/stream?after_seq=0&limit=1000")
    latest = stream["latest_seq"]
    if (
        stream["company_id"] != US
        or stream.get("stream_epoch", EPOCH) != EPOCH
        or latest < hello["latest_seq"]
        or stream["current_tick"] >= END
    ):
        return halt("stream changed or ended")
    cache = root.parent
    indexed = {
        p["seq"]: p
        for p in archive(cache, seq, latest) + stream["packets"]
        if seq < p["seq"] <= latest
    }
    packets = [indexed[i] for i in sorted(indexed)]
    data = {}
    for source in (
        "catalog",
        "market/macro",
        "market/orderbook",
        "comms",
        "p2p/listings",
        "p2p/contracts",
        "rfps",
        "leaderboard",
    ):
        value = api.get("/v1/" + source)
        data[source] = value
        if value["tick"] >= END or value["tick"] < prior:
            return halt("clock reset or match ended")
        db.execute(
            "insert or ignore into history values(?,?,?)",
            (source, value["tick"], json.dumps(value, sort_keys=True)),
        )
    cat = data["catalog"]
    if cat["meta"]["id"] != WORLD or cat["meta"]["default_match_ticks"] != END:
        return halt("catalog changed")
    sources = {k: v["tick"] for k, v in data.items()}
    tick = max(stream["current_tick"], *sources.values())
    remaining = END - tick
    surveys = explore(db, packets, cat["nodes"])
    mult = next(
        p["manufacturing_cost_mult"] for p in cat["earth_spaceports"] if p["id"] == HOME
    )
    engineering = engineer(cat["modules"], mult, surveys["sites"])
    book = data["market/orderbook"]
    market = trade(book, tick)
    listings = data["p2p/listings"]["listings"]
    offers = [l for l in listings if l["company_id"] not in INTERNAL]
    routes = logistics(market, offers)
    messages = [p["data"] for p in packets if p["kind"] == "dm_received"]
    messages.extend(
        m
        for m in data["comms"]["messages"]
        if m["sender_id"] not in INTERNAL
        and (
            m.get("recipient_id") == US
            or TOPIC.search(str(m["topic"]) + " " + m["body"])
        )
    )
    contracts = [
        c
        for c in data["p2p/contracts"]["contracts"]
        if c["counterparty_id"] == US
        and c["proposer_id"] not in INTERNAL
        and c["status"] == "proposed"
        and tick < c["deadline_tick"]
        and c["terms"]["kind"]
        in {
            "blueprint_license",
            "software_license",
            "survey_data_transfer",
            "commodity_delivery",
            "haulage",
            "power_sla",
        }
    ]
    pulses = [p["data"] for p in stream["packets"] if p["kind"] == "telemetry_pulse"]
    score = next(
        x["score"]
        for x in data["leaderboard"]["leaderboard"]
        if x["score"]["company_id"] == US
    )
    siblings = division_records(cache)
    freight = cache / "freight/dashboard.json"
    if freight.is_file():
        f = json.loads(freight.read_text())
        siblings["Freight"] = {
            k: f.get(k) for k in ("status", "tick", "company", "metrics", "epoch")
        }
    recipes = cat["recipes"]
    sector = data["market/macro"]["sectors"]["rare_metals"]
    # Compute reservation bounds only. Missing costs and ETA disqualify every unverified lot.
    quotes = []
    for b in market["bids"]:
        k = b["commodity"]
        q = b["remaining_qty"]
        gross = q * b["limit_price"]
        costs = {
            "extraction": None,
            "processing": None,
            "freight": None,
            "infrastructure": None,
            "maintenance": None,
            "fees": gross * market["fee"],
            "losses": None,
            "holding": None,
            "purchase": None,
        }
        window = min(remaining, b["expires_tick"] - tick)
        quotes.append(
            {
                "order": b["id"],
                "buyer": b["company_id"],
                "node": b["node_id"],
                "commodity": k,
                "tonnes": q,
                "ticks": window,
                "ceiling_before_fee": gross / 1.25 - costs["fees"],
                "target_before_fee": gross / 1.4 - costs["fees"],
                "alternatives": [
                    o["id"]
                    for o in market["bids"] + market["asks"]
                    if o["commodity"] == k and o["id"] != b["id"]
                ],
                "costs": costs,
                "gross": gross,
                "qty": q,
                "eta": None,
                "alternative": 0,
                "decision": negotiate(costs, gross, q, None, window, 0),
            }
        )
    report = dict(
        status="read-only",
        company=US,
        tick=tick,
        seq=latest,
        epoch=EPOCH,
        sources=sources,
        remaining=remaining,
        seconds=remaining * h["tick_ms"] / 1000,
        cash=me["cash_usd"],
        nev=me["net_economic_value"],
        debt=score["credit_debt"],
        escrow=score["escrowed_cash"],
        shared_appraisal=score["inventory_value"],
        missing_packets=latest - seq - len(indexed),
        public_gap=data["comms"]["buffer_evicted_before_tick"] > prior,
        equipment=pulses[-1]["assemblies"] if pulses else None,
        surveys=surveys,
        engineering=engineering,
        market=market,
        processing=process(recipes, market),
        earth=exports(sector, cat["spot_prices_earth"]),
        routes=routes,
        siblings=siblings,
        batch_inputs={r["id"]: r["inputs"] for r in recipes},
        messages=messages,
        quote_threads=quote_threads(db),
        proposals=contracts,
        listings=[
            l
            for l in offers
            if l["service_kind"] != "software_license" or TOPIC.search(l["description"])
        ],
        shared_listings=[l for l in listings if l["company_id"] == US],
        shared_orders=[o for o in book["orders"] if o["company_id"] == US],
        tenders=[
            r
            for r in data["rfps"]["rfps"]
            if r["release_tick"] <= tick < r["bid_deadline_tick"]
        ],
        communication_cost=cat["economy"]["company"].get("inference_usd_to_sim_cost"),
        sourcing_checks=[
            sourcing(market, item, "leo_return", qty, buyer)
            for item, qty, buyer in (
                ("lox", 6.4, "co-38318"),
                ("water_ice", 2, "co-42476"),
                ("refined_rare", 0.6, "co-42476"),
            )
        ],
        repeat_buyers=repeat_buyers(db, market, tick, report_price(listings)),
        private_quotes=quotes,
        exits={
            b["id"]: exit_screen(b, book["recent_trades"], market["fee"], tick, END)
            for b in market["bids"]
        },
        ranked=opportunities(db, market, tick),
        licensing=licenses(surveys["levels"], contracts),
        rigs=rig_offers(db, listings, contracts, tick),
        historical=historical(cache),
        **a,
    )
    for check in report["sourcing_checks"]:
        check["transport"] = transport_review(
            check, cat["nodes"], siblings.get("Freight"), offers, EPOCH
        )
    db.execute(
        "insert into cycles(tick,seq,report) values(?,?,?)",
        (tick, latest, json.dumps(report, allow_nan=False)),
    )
    return report


def details(r):
    s = r["surveys"]
    e = r["engineering"]
    lines = [
        f"External revenue ${r['revenue']:,.2f} · Expenses ${r['expenses']:,.2f} · Capex ${r['capex']:,.2f} · Internal savings ${r['savings']:,.2f}",
        f"ROI {r['roi'] if r['roi'] is not None else 'undefined at zero spend'} · Cash payback unknown · Extraction cost/t unknown",
        f"{r['remaining']:,} ticks left (~{r['seconds'] / 3600:.2f} hours at current speed). Hold cash. No Mining allocation.",
        f"Shared cash ${r['cash']:,.2f} · NEV ${r['nev']:,.2f} · Debt ${r['debt']:,.2f} · Escrow ${r['escrow']:,.2f}. Shared inventory appraisal ${r['shared_appraisal']:,.2f} excluded.",
        "## Operations",
        f"Mining inventory (t) `{r['inventory']}` · Produced (t) `{r['produced']}` · 0 t/tick deployed · No Mining equipment deployed. Shared equipment health `{r['equipment']}`",
        f"{s['surveys']} surveyed nodes · Revealed deposits `{s['deposits']}` · Remaining reserves unknown. {len(s['sites'])} candidate sites lack verified delivered economics.",
        f"Solar survey rig ${e['hardware']:,.0f} at SaxaVord · {e['mass_t']:.2f} t · {e['draw_kw']} kW · up to {max(e['nominal_t_per_tick'].values(), default=0):.2f} t/tick nameplate. Local shutdown checks only. Transport, recovery, wear and hosted qualification outstanding.",
        f"Mass driver adds ${e['driver_extra']:,.0f} before transport. Requires low gravity, stored power and orbital pickup.",
        "## Commercial review",
        f"Confirmed customers `{r['customers']}` · {len(r['messages'])} new messages · {len(r['proposals'])} incoming BnL proposals · {len(r['tenders'])} open tenders",
        f"{len(r['market']['bids'])} funded bids · {len(r['routes'])} matched routes before losses. Prices below are conditional on custody.",
    ]
    if r.get("quote_threads"):
        lines.append("### Mining negotiations by counterparty")
        lines.append(
            "Ticks show the latest verified Mining quote and subsequent company messages. Check replies for scope and funding."
        )
        lines.append(
            "| Party | Mining topic | Sent | Incoming DM | Other BnL outreach |\n|---|---|---:|---:|---:|\n"
            + "\n".join(
                f"| {row['party']} | {row['topic']} | {row['sent']} | {row['reply'] or '—'} | {row['shared'] or '—'} |"
                for row in r["quote_threads"]
            )
        )
    for b in sorted(r["market"]["bids"], key=lambda b: -r["exits"][b["id"]]["gross"]):
        x = r["exits"][b["id"]]
        fill = (
            f" Last observed buyer fill ${x['last_fill']:,.2f}/t."
            if x["last_fill"]
            else ""
        )
        lines.append(
            f"- {b['company_id']} bids ${b['limit_price']:,.2f}/t for {b['remaining_qty']} t {b['commodity']} at {b['node_id']} until tick {b['expires_tick']}.{fill} Maximum local purchase price before other costs ${x['ask_cap']:,.2f}/t at 25% markup or ${x['target_cap']:,.2f}/t at 40%."
        )
    lines.append(
        f"{len(r['ranked'])} fully costed lots qualify. {len(r['licensing']['matched'])} survey proposals match known coverage."
    )
    for bp, rig in r.get("rigs", {}).items():
        lines.append(
            f"BnL-Mine11 blueprint `{bp}` listed at ${rig['price']:,.2f}. Proposals meeting price and terms for review `{rig['eligible']}`. Settlement requires separate verification."
        )
    lines.append("## Sourcing comparisons at leo_return")
    lines.append(
        "Illustrative lots only. Uniform limit prices include buyer fees. Freight, losses and delay must fit within the difference. No guaranteed fills."
    )
    for check in r["sourcing_checks"]:
        local = check["local"]
        lines.append(
            f"- {check['tonnes']} t {check['item']}. Local asks cover {local['available']:g} t. Funded bids cover {local['bid_t']:g} t."
        )
        for node, row in check["other"].items():
            if row["freight_ceiling"] is not None and row["freight_ceiling"] > 0:
                lines.append(
                    f"  - {node} costs up to ${row['buy_limit_total']:,.2f} against ${local['buy_limit_total']:,.2f} locally. Maximum additional cost ${row['freight_per_t']:,.2f}/t before savings disappear."
                )
                assessment = check["transport"][node]
                risk = " / ".join(
                    f"{x:g}%" if x is not None else "unknown"
                    for x in assessment["collision_pct"]
                )
                capacity = assessment["freight_t"]
                fleet = (
                    f"{capacity:g} t at tick {assessment['freight_tick']}"
                    if capacity is not None
                    else "unknown"
                )
                fee = assessment["advertised_cost"]
                quote = f"${fee:,.2f}" if fee is not None else "none for full lot"
                lines.append(
                    f"  - Hold for {', '.join(assessment['hold'])}. Origin / destination collision risk {risk} at catalog tick {r['sources']['catalog']}. BnL Freight capacity {fleet}. Carrier quote {quote}. First ask expiry tick {assessment['expiry']}."
                )
    best = next((x for x in r["processing"] if x["net_output_bids"] > 0), None)
    if best:
        lines.append(
            f"Best one-batch improvement over selling inputs at observed bids is ${best['net_output_bids'] - best['raw_exit']:,.2f} for {best['recipe']} at {best['node']}, before procurement and operations. Missing inputs (t) `{best['missing']}`. Unsold outputs (t) `{best['unsold']}`."
        )
    lines.append(
        "## Earth return scenarios\n\nOne tonne with provenance, after modeled demand impact. No confirmed return freight."
    )
    for k, v in r["earth"].items():
        lines.append(
            f"- {k} gross ${v['gross']:,.2f}. All-in ceiling ${v['limit']:,.2f} at 25% and ${v['target_cost']:,.2f} at 40%."
        )
    lines += [
        "## Shared requirements",
        "Recipe quantities per batch only. No confirmed transfer, capacity or stock release.",
    ]
    for k in (
        "refine_rare_earths",
        "fabricate_zero_g_semiconductors",
        "zero_g_biopharma",
        "fabricate_parts",
    ):
        lines.append(f"- {k} (t) `{r['batch_inputs'][k]}`")
    lines.append(
        f"Unobserved company sequences since previous sample or epoch start {r['missing_packets']}. Public message gap {r['public_gap']}. See private ledger for source ticks, sibling records and quote details."
    )
    return "\n\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--quote", action="store_true")
    args = parser.parse_args()
    if args.stop:
        result = run(ROOT, None, True)
    else:
        with closing(Reader(token())) as api:
            result = run(ROOT, api, quote=args.quote)
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "status",
                    "reason",
                    "tick",
                    "profit",
                    "quotes_queued",
                    "missing_packets",
                    "public_gap",
                )
                if k in result
            }
        )
    )
