import json
import time

import pytest

from ground import vm
from ground.daemon import Daemon, Halt, digest
from ground.ingest import Ingestor
from ground.missions import SW, compute_station
from ground.site_twin import design, simulate
from ground.store import Store
from ground.twin import Env, fly_ascent, fly_booster


def pkt(seq, kind="event", **data):
    return {"seq": seq, "tick": seq, "kind": kind, "data": data}


class FakeApi:
    def __init__(self):
        self.sent, self.pages = [], []

    def stream(self, after_seq):
        return self.pages.pop(0)

    def submit(self, actions, key):
        self.sent.append((key, actions))
        return {"ok": True, "queued": len(actions), "deduplicated": False}


def page(epoch, packets, first=1):
    return {"stream_epoch": epoch, "packets": packets, "min_available_seq": first, "has_more": False}


def test_stream_rehearsal_duplicates_backfill_and_epoch_change():
    store, api = Store(":memory:"), FakeApi()
    ing = Ingestor(store, api)
    store.add_packets(1, [pkt(10)])
    api.pages = [page(1, [pkt(12), pkt(13)])]
    for seq in (11, 11, 13):
        ing.on_packet(pkt(seq))
    assert store.cursor() == (1, 13)
    assert store.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0] == 4
    assert not store.db.execute("SELECT * FROM gaps").fetchall()
    ing.on_hello({"stream_epoch": 2, "latest_seq": 1})
    assert store.cursor() == (2, 0)
    ing.on_packet(pkt(1))
    assert store.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0] == 5


def test_evicted_packets_become_a_permanent_gap():
    store, api = Store(":memory:"), FakeApi()
    store.add_packets(1, [pkt(41)])
    api.pages = [page(1, [pkt(s) for s in range(55, 61)], first=55)]
    Ingestor(store, api).backfill()
    gap = store.db.execute("SELECT from_seq, to_seq FROM gaps").fetchone()
    assert tuple(gap) == (42, 54) and store.cursor() == (1, 60)


@pytest.mark.parametrize("bad", ["x = lambda: 1", "try:\n  pass\nexcept:\n  pass", "a = 1 is None", "import os"])
def test_vm_rejects_unsupported_grammar(bad):
    with pytest.raises(vm.CompileError):
        vm.Program(bad + "\ndef step(telem, mem):\n  return {}")


@pytest.mark.parametrize("seed,wind", [(0, 0), (3, 10), (7, 19)])
def test_ascent_and_recovery(seed, wind):
    env = Env.dispersed(seed, wind_ms=wind)
    up = fly_ascent((SW / "ascent.py").read_text(), payload_t=13.2, env=env)
    assert up.ok and up.detail["peak_ops"] < 2000
    assert fly_booster((SW / "booster.py").read_text(), env=env, start=up.separation).ok


def test_no_seco_is_not_success():
    src = "def step(telem, mem):\n  return {'throttle': 1.0, 'pitch_deg': 90.0}"
    assert not fly_ascent(src, payload_t=13.2).ok


def setup_daemon(live=True, approve=True):
    store, api, mission = Store(":memory:"), FakeApi(), compute_station()
    if approve:
        store.put(f"approval:{mission['id']}", {"digest": digest(mission), "max_spend_usd": 390000})
    daemon = Daemon(store, api, mission, live)
    send_pulse(store, 1)
    return store, api, daemon


def send_pulse(store, seq, cash=3.9e6, **asm):
    ship = {"assembly_id": "asm_starter_lifter_1", "node_id": "earth_saxavord", "in_transit": False,
            "fuel_t": 520.0, **asm}
    store.add_packets(1, [pkt(seq, "telemetry_pulse", cash=cash, assemblies=[ship],
                              home_weather={"clearance": "clear", "wind_shear_ms": 5.0})])


def receipts(store, seq, count, ok=True):
    store.add_packets(1, [pkt(seq + k, "action_receipt", ok=ok, summary="s") for k in range(count)])


def test_dry_run_and_unapproved_plans_never_submit():
    _, api, daemon = setup_daemon(live=False)
    daemon.tick()
    assert not api.sent
    _, api, daemon = setup_daemon(approve=False)
    with pytest.raises(Halt):
        daemon.tick()
    assert not api.sent


def test_http_200_does_not_advance_but_receipts_do():
    store, api, daemon = setup_daemon()
    daemon.tick()
    daemon.tick()
    assert len(api.sent) == 1 and daemon.state["step"] == 0
    receipts(store, 2, 4)
    daemon.tick()
    assert daemon.state["step"] == 1


def test_restart_resumes_with_the_same_key():
    store, api, daemon = setup_daemon()
    daemon.tick()
    store.db.execute("UPDATE actions SET status='submitting'")
    again = Daemon(store, api, compute_station(), True)
    again.tick()
    assert api.sent[0][0] == api.sent[1][0]


def test_failed_receipt_and_overspend_halt():
    store, _, daemon = setup_daemon()
    daemon.tick()
    receipts(store, 2, 1, ok=False)
    with pytest.raises(Halt):
        daemon.tick()
    store, api, daemon = setup_daemon()
    daemon.state.update(step=2, start_cash=3.9e6)
    send_pulse(store, 2, cash=3.8e6)
    with pytest.raises(Halt):
        daemon.tick()
    assert not api.sent


def test_stale_telemetry_blocks():
    store, api, daemon = setup_daemon()
    daemon.clock = lambda: time.time() + 60
    assert daemon.tick() == "waiting for fresh telemetry" and not api.sent


def test_station_fits_lifter_and_stays_cool():
    catalog = json.loads((SW.parent.parent / "tests/fixtures/modules.json").read_text())
    d = design(["frame_orbital"] + compute_station()["steps"][0]["actions"][3]["modules"], catalog)
    assert d["mass_t"] <= 13.5 and d["slots_used"] <= d["slots"]
    rows = simulate((SW / "site_compute.py").read_text(), d)
    assert max(r["temp_k"] for r in rows) < 335 and rows[-1]["pflops"] == 9.0


def test_backfill_without_stream_epoch_field():
    store, api = Store(":memory:"), FakeApi()
    store.reset_epoch(8)
    body = page(8, [pkt(5), pkt(6)], first=5)
    del body["stream_epoch"]
    api.pages = [body]
    Ingestor(store, api).backfill()
    assert store.cursor() == (8, 6)
    assert tuple(store.db.execute("SELECT from_seq, to_seq FROM gaps").fetchone()) == (1, 4)
