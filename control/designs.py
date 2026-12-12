"""Satellite designs the mission can build, and the checks each must pass before any spend.

A design with "bp": None has no blueprint yet; control/mission.py registers it (a free
register_blueprint action) and journals the returned bp-* id. bp-38947 'bnl-powersat-2tx'
exists from 12:56 but its module list was never logged, so it is not reused.

Mass, cost, heat and power are recomputed from the live /v1/catalog: a design whose numbers
no longer match is blocked.
"""
CARGO_T = 13.5          # Starter Lifter cargo limit
LEO_SUNLIT = 0.66       # average sunlit fraction in LEO (physics/orbit_sim.py)
REPAIR_KW = 15.0        # auto_repair draw (incident m1)

DESIGNS = {
    "single": {"bp": "bp-38959", "name": "bnl-powersat-1tx", "frame": "frame_orbital",
               "modules": ["solar_power_transmitter", "battery_bank", "radiator"],
               "mass_t": 9.8, "parts_usd": 127000.0, "note": "flown in m1"},
    "geo": {"bp": "bp-43979", "name": "bnl-powersat-geo-1tx", "frame": "frame_orbital",
            "modules": ["solar_power_transmitter", "thruster", "radiator"],
            "mass_t": 9.2, "parts_usd": 132000.0,
            "note": "self-propelled GEO bus: thruster Isp 450 (frame 18 t + thruster 14 t tanks); "
                    "leo_equatorial -> geo_ring ~4.0 km/s = ~13.8 t hydrolox carried as launch cargo. "
                    "Same 1-transmitter BOM as 'single' (Earth-buildable); needs Alcantara + transfer; never flown",
            "earth_buildable": True, "autopilot": False},
    "twin": {"bp": None, "name": "bnl-powersat-2tx-rad", "frame": "frame_orbital",
             "modules": ["solar_power_transmitter", "solar_power_transmitter", "radiator"],
             "mass_t": 11.6, "parts_usd": 179000.0,
             "note": "swarm plan #2: 2 x 420 kW transmitters; passed exact_sim + orbit_sim, never flown", "earth_buildable": False,
        # server, tick 4607: "requires Vacuum Orbital Shipyard assembly" (needs zero_g_semiconductors)
        },
}


def build_usd(design):
    """Cap check for the insured kit build (manufacturing discount ignored: conservative)."""
    return design["parts_usd"] * 1.08


def check(design, catalog):
    """Raise ValueError if the design no longer fits the live catalog or our limits."""
    mods = {m["kind"]: m for m in catalog.get("modules", [])}
    kinds = [design["frame"]] + design["modules"]
    missing = [k for k in kinds if k not in mods]
    if missing:
        raise ValueError("parts not in the catalog: %s" % missing)
    frame = mods[design["frame"]]
    if len(design["modules"]) > (frame.get("slot_capacity") or 8):
        raise ValueError("%d modules > %s frame slots" % (len(design["modules"]), frame.get("slot_capacity")))
    tot = lambda f: sum(mods[k].get(f) or 0.0 for k in kinds)   # noqa: E731
    mass, cost = tot("mass_t"), tot("import_cost")
    if abs(mass - design["mass_t"]) > 0.05 or abs(cost - design["parts_usd"]) > 1.0:
        raise ValueError("catalog says %.2f t / $%.0f, design says %.2f t / $%.0f"
                         % (mass, cost, design["mass_t"], design["parts_usd"]))
    if mass > CARGO_T:
        raise ValueError("mass %.1f t > %.1f t cargo" % (mass, CARGO_T))
    if tot("heat_gen_kw") > tot("heat_reject_kw"):
        raise ValueError("heat %.0f kW > rejection %.0f kW" % (tot("heat_gen_kw"), tot("heat_reject_kw")))
    if tot("power_draw_kw") + REPAIR_KW > tot("power_gen_kw") * LEO_SUNLIT:
        raise ValueError("power draw + repair > average generation")
    return mass
