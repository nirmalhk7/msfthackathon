"""Self-check: each policy rule blocks the bad call it exists for.  python3 control/test_policy.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import policy as P

def blocked(fn, *a):
    try:
        fn(*a)
    except P.PolicyBlock as e:
        return str(e)
    raise AssertionError("not blocked: %s %s" % (fn.__name__, a))

ok_launch = {"kind": "launch_transit", "assembly_id": "a", "destination_node": "sso_polar", "launch_azimuth_deg": -15.7}
assert P.check_actions([ok_launch])
assert P.check_actions([{"kind": "launch_transit", "assembly_id": "a", "destination_node": "geo_ring", "tof_hours": 5.29}])  # orbital: no azimuth
print(blocked(P.check_actions, [{"kind": "launch_transit", "assembly_id": "a", "destination_node": "leo_equatorial"}]))  # Earth launch, no azimuth
print(blocked(P.check_actions, [dict(ok_launch, typo_field=1)]))
print(blocked(P.check_actions, [dict(ok_launch, launch_azimuth_deg=120.0)]))
print(blocked(P.check_actions, [dict(ok_launch, weather_override=True)]))
print(blocked(P.check_actions, [{"kind": "build_assembly", "blueprint_id": "bp", "node_id": "earth_saxavord"}]))
print(blocked(P.check_actions, [{"kind": "no_such_action"}]))
print(blocked(P.check_spend, 600000.0, "build", 3.9e6))   # cap 520k: heavy GEO rocket $494k insured
print(blocked(P.check_spend, 700000.0, "fuel", 3.05e6))   # cap 650k (heavy GEO fuel ~$420k)
print(blocked(P.check_flight_program, open(os.path.join(P.ROOT, "flight", "ascent.py")).read().replace(
    'telem.get("body_mu_m3_s2", None) == None', 'False'), 9.8))

# Rule 6: drift between the approved decision and now (pure, no network)
dec = {"tick": 4300, "dest": "leo_return", "debris_t": 0.0, "risk_pct": 75.0, "price": 166.0, "ev": 750000}
assert P.check_drift(dec, dict(dec, tick=4400, debris_t=0.4, price=150.0, ev=600000, ticks_left=5000)) == []
for change, expect in [({"tick": 4600}, "ticks old"), ({"debris_t": 1.5}, "debris rose"),
                       ({"debris_t": 2.5, "tick": 4301}, "debris 2.5 t >"), ({"ticks_left": 500}, "before the scoring tick"), ({"risk_pct": 100.0, "debris_t": 0.0, "tick": 4301}, None),
                       ({"price": 120.0}, "price fell"), ({"ev": 300000}, "EV fell"), ({"ev": -5000}, "EV is now"),
                       ({"dest": "sso_polar"}, "destination changed"), ({"debris_t": None}, "no debris reading")]:
    why = P.check_drift(dec, dict(dec, **change))
    if expect is None:
        assert why == [], why           # +25 points of risk is inside the 30-point limit
        continue
    assert any(expect in w for w in why), (change, why)
    print("drift:", why[0])
assert P.check_drift(None, dec) and "no approved decision" in P.check_drift(None, dec)[0]
assert P.is_commit({"kind": "launch_transit"}) and P.is_commit({"kind": "spot_trade", "delta_tonnes": 5})
assert not P.is_commit({"kind": "spot_trade", "delta_tonnes": -5})
assert not any(P.is_commit({"kind": k}) for k in ("deploy_kit", "bind_site_autonomy", "upload_flight_software",
                                                   "set_policy", "repack_assembly"))
print("all policy checks block as expected")
