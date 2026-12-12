"""Conditions a decision depends on, read the same way at approval and right before a commit.

Plain code (no model): recorder SQLite + a fresh free /v1/catalog + the deterministic scorer in
agents/strategist.py. policy.check_drift compares two of these snapshots.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "agents"))
import strategist as S   # noqa: E402


def snapshot(dest, design, mission_usd, max_catalog_age_s=5, debris_for_ev=None):
    """debris_for_ev: tonnes to score the plan's life at (e.g. the recent average); default = now."""
    obs = S.observe(max_catalog_age_s)
    node = obs["nodes"].get(dest) or {}
    n_tx = design["modules"].count("solar_power_transmitter")
    p = S.ROUTES.get(dest, {}).get("p", 0.5)
    ev = None
    if node and obs["beamed"]:
        ev = S.simulate_asset(obs, S.BEAM_MWH.get(dest, 0.0) * n_tx,
                              max(node["debris_t"], debris_for_ev or 0.0), mission_usd, p,
                              60, design["parts_usd"] * 0.93)["ev"]
    return {"tick": obs["tick"], "ticks_left": obs["ticks_left"], "dest": dest, "debris_t": node.get("debris_t"), "risk_pct": node.get("risk_pct"),
            "price": round(obs["beamed"].get("clearing_price_usd") or 0.0, 2), "cash": round(obs["cash"]),
            "ev": round(ev) if ev is not None else None}
