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
print(blocked(P.check_actions, [dict(ok_launch, typo_field=1)]))
print(blocked(P.check_actions, [dict(ok_launch, launch_azimuth_deg=120.0)]))
print(blocked(P.check_actions, [dict(ok_launch, weather_override=True)]))
print(blocked(P.check_actions, [{"kind": "build_assembly", "blueprint_id": "bp", "node_id": "earth_saxavord"}]))
print(blocked(P.check_actions, [{"kind": "no_such_action"}]))
print(blocked(P.check_spend, 500000.0, "build", 3.9e6))
print(blocked(P.check_spend, 100000.0, "fuel", 3.05e6))
print(blocked(P.check_flight_program, open(os.path.join(P.ROOT, "flight", "ascent.py")).read().replace(
    'telem.get("body_mu_m3_s2", None) == None', 'False'), 9.8))
print("all policy checks block as expected")
