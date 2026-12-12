"""Drift guard end to end, with the network send replaced by a tripwire (nothing can be sent).

Reads live conditions from the recorder + free catalog, then shows: no decision -> blocked;
fresh decision -> passes; decision made in a better world -> STOP; deploy is never blocked.
  python3 control/test_drift_guard.py
"""
import json
import os
import sys
import tempfile

sys.argv = sys.argv[:1]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import first_launch as F   # noqa: E402
import mission as M        # noqa: E402
import policy              # noqa: E402

tmp = tempfile.mkdtemp()
F.STATE, F.LOG = os.path.join(tmp, "mission.json"), os.path.join(tmp, "drift.log")
sent = []


def tripwire(*a, **k):
    sent.append(a)
    raise RuntimeError("tripwire: a send would have happened here")


F.http = tripwire
launch = {"kind": "launch_transit", "assembly_id": "asm-demo", "destination_node": "leo_return",
          "launch_azimuth_deg": 90.0}
deploy = {"kind": "deploy_kit", "kit_id": "bnl-powersat-demo"}


def attempt(label, actions):
    n = len(sent)
    try:
        F.post_actions(actions, "demo-" + label)
    except policy.PolicyBlock as e:
        print("%-28s STOPPED  %s" % (label, str(e)[:200]))
    except RuntimeError:
        print("%-28s allowed  (reached the send)" % label)
    return len(sent) - n


st = {"design": "twin", "dest": "leo_return", "azimuth": 90.0}
M.configure("demo", st)
assert attempt("1 launch, no decision", [launch]) == 0
st["decision"] = M.snapshot_now(st)
print("   decision now: %s" % st["decision"])
M.configure("demo", st)
attempt("2 launch, fresh decision", [launch])          # allowed unless live conditions fail the gates
st["decision"] = dict(st["decision"], debris_t=0.0, price=st["decision"]["price"] * 1.4,
                      ev=abs(st["decision"]["ev"] or 1) * 3)
M.configure("demo", st)
assert attempt("3 launch, world got worse", [launch]) == 0
assert attempt("4 deploy, world got worse", [deploy]) == 1
print("drift checks journaled:", len(json.load(open(F.STATE))["drift_checks"]))
