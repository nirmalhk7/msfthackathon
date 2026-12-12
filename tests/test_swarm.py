"""Safety rules of the swarm. No network, no Claude calls, no token."""
import asyncio
import json
import time

import pytest

from ground.daemon import Daemon, Halt
from swarm import agents, console, engineering, executor, industries, missions, settings
from swarm.blackboard import Blackboard

NODE = {"id": "leo_return", "name": "LEO", "body_id": "earth", "kind": "orbital", "orbital_debris_t": 0.0,
        "collision_risk_pct": 10.0, "orbital_elements": {"a": 6778.0, "inc_deg": 51.64, "parent": "earth"}}
FAR = NODE | {"id": "leo_equatorial", "orbital_elements": {"a": 6778.0, "inc_deg": 2.5, "parent": "earth"}}
CATALOG = {"tick": 100, "nodes": [NODE, FAR], "modules": [], "recent_impacts": [], "active_shocks": []}
TWIN = ["radiator", "solar_power_transmitter", "solar_power_transmitter"]


@pytest.fixture
def bb():
    board = Blackboard(":memory:")
    board.add_snapshot("catalog", 100, CATALOG)
    board.add_snapshot("macro", 100, {"sectors": {"beamed_energy": {
        "clearing_price_usd": 430.0, "tick_world_supply": 20, "demand_capacity": 126}}})
    return board


def call(tools, name, args):
    found = next(t for t in tools if t.name == name)
    return asyncio.run(found.handler(args))


def make_design(bb, passed=True):
    mass, cost = engineering.price(TWIN)
    gid = bb.add("goals", objective="x", node="leo_return", budget_usd=5e5, horizon_ticks=500, reason="", status="tested")
    did = bb.add("designs", goal_id=gid, round=1, name="Twin", node="leo_return", modules=TWIN, mass_t=mass,
                 cost_usd=cost, rationale="", status="passed" if passed else "failed")
    bb.add("tests", design_id=did, passed=int(passed), result={}, feedback="")
    return did


NOTE = {"title": "Launch", "body": "Launch one."}


def propose(bb, passed=True):
    did = make_design(bb, passed)
    reply = call(agents.strategist_tools(bb), "propose_plan", {"design_id": did, **NOTE})
    return reply, bb.one("SELECT * FROM sw_plans ORDER BY id DESC LIMIT 1")


def approve(bb, plan, **change):
    return console.record(bb, {"act": "approve", "plan": str(plan["id"]), "digest": plan["digest"]} | change)


def test_design_limits():
    assert engineering.check_design("leo_return", TWIN, 5e5, CATALOG) == []
    assert "over the goal budget" in engineering.check_design("leo_return", TWIN, 1e5, CATALOG)[0]
    assert "payload limit" in engineering.check_design("leo_return", TWIN + ["solar_power_transmitter"], 1e6, CATALOG)[0]
    assert "plane change" in engineering.check_design("leo_equatorial", TWIN, 5e5, CATALOG)[0]
    assert "unknown" in engineering.check_design("leo_return", ["warp_drive"], 5e5, CATALOG)[0]


def test_only_passed_designs_can_be_proposed(bb):
    reply, plan = propose(bb, passed=False)
    assert reply["is_error"] and plan is None


def ten(**fields):
    return {"reports": [{"industry": k, **fields} for k in industries.INDUSTRIES]}


def test_scout_and_strategist_must_cover_all_ten_industries(bb):
    assert len(industries.INDUSTRIES) == 10
    scout = ten(observation="x", evidence="y", importance=3)
    brief = ten(stance="watch", view="x", next_step="y")
    short = {"reports": scout["reports"][:9]}
    assert call(agents.scout_tools(bb), "post_industry_reports", short)["is_error"]
    assert not bb.rows("SELECT * FROM sw_findings")
    assert not call(agents.scout_tools(bb), "post_industry_reports", scout)["is_error"]
    assert not call(agents.strategist_tools(bb), "brief_industries", brief)["is_error"]
    assert len(bb.rows("SELECT * FROM sw_findings WHERE used=0")) == len(agents.latest_briefs(bb)) == 10


def test_no_agent_tool_can_approve_or_send(bb):
    goal = {"id": 1, "node": "leo_return", "budget_usd": 1, "horizon_ticks": 1, "round": 1}
    names = {t.name for tools in (agents.scout_tools(bb), agents.strategist_tools(bb), agents.designer_tools(bb, goal),
                                  agents.tester_tools(bb, goal)) for t in tools}
    assert names == {"read_market", "read_orbits", "read_competitors", "read_listings", "read_company",
                     "read_industries", "post_industry_reports", "brief_industries",
                     "read_situation", "read_results", "set_goal", "report_to_owner", "propose_plan", "read_brief",
                     "submit_design", "list_designs", "run_tests", "give_feedback"}


def test_unapproved_plan_never_runs(bb):
    propose(bb)
    assert executor.step(bb, lambda: pytest.fail("client created")) is False


def test_approval_previews_when_live_is_off(bb, monkeypatch):
    monkeypatch.setattr(settings, "LIVE", False)
    _, plan = propose(bb)
    approve(bb, plan)
    executor.step(bb, lambda: pytest.fail("client created"))
    assert bb.one("SELECT status FROM sw_plans")["status"] == "previewed"


def test_wrong_digest_is_not_an_approval(bb):
    _, plan = propose(bb)
    approve(bb, plan, digest="0" * 16)
    assert bb.one("SELECT status FROM sw_plans")["status"] == "waiting"


@pytest.mark.parametrize("change", ["tamper", "old", "cap", "total"])
def test_executor_rechecks_everything(bb, monkeypatch, change):
    monkeypatch.setattr(settings, "LIVE", True)
    _, plan = propose(bb)
    approve(bb, plan)
    if change == "tamper":
        bb.run("UPDATE sw_plans SET mission=replace(mission,'414.1','499.1')")
    elif change == "old":
        bb.run("UPDATE sw_plans SET at=?", time.time() - settings.PLAN_TTL_S - 1)
    elif change == "cap":
        monkeypatch.setattr(settings, "MAX_PLAN_USD", 1000)
    else:
        monkeypatch.setattr(settings, "TOTAL_CAP_USD", plan["cap_usd"] - 1)
    executor.step(bb, lambda: pytest.fail("client created"))
    assert bb.one("SELECT status FROM sw_plans")["status"] == "refused"


@pytest.mark.parametrize("cash,paused,status", [(3e6, False, "executing"), (1e5, False, "refused"), (3e6, True, "waiting")])
def test_standing_approval_keeps_the_other_checks(bb, monkeypatch, cash, paused, status):
    monkeypatch.setattr(settings, "LIVE", True)
    monkeypatch.setattr(settings, "AUTO_APPROVE", True)
    propose(bb)
    assert executor.step(bb, FakeClient) is False        # still inside the owner's veto window
    monkeypatch.setattr(settings, "VETO_S", 0)
    bb.store.put("swarm:paused", paused)
    bb.store.reset_epoch(1)
    bb.store.add_packets(1, [{"seq": 1, "tick": 100, "kind": "telemetry_pulse", "data": {
        "cash": cash, "assemblies": [], "home_weather": {"clearance": "clear", "wind_shear_ms": 5.0}}}])
    executor.step(bb, FakeClient)
    assert bb.one("SELECT status FROM sw_plans")["status"] == status


class FakeClient:
    def __init__(self):
        self.sent = []

    def submit(self, actions, key):
        self.sent.append(actions)
        return {"queued": len(actions)}


def test_approved_live_plan_flies_in_order_with_real_ids(bb, monkeypatch):
    """The whole sequence against a fake game: ids from receipts feed later steps, caretaker binds after unpacking."""
    monkeypatch.setattr(settings, "LIVE", True)
    monkeypatch.setattr(settings, "MAX_PLAN_USD", 5e5)
    monkeypatch.setattr(settings, "TOTAL_CAP_USD", 5e5)
    _, plan = propose(bb)
    approve(bb, plan)
    bb.store.reset_epoch(1)
    client, seq, tick, ids = FakeClient(), 0, 100, {"build": ["kit-7", "asm-8"], "deploy": ["asm-9"]}
    steps = json.loads(plan["mission"])["steps"]
    bb.store.add_packets(1, [{"seq": 0, "tick": 100, "kind": "telemetry_pulse", "data": {"cash": 3e6, "assemblies": []}}])
    seen = 0
    for _ in range(60):
        tick += 1
        seq += 1
        flown = len(client.sent) >= 5
        bb.store.add_packets(1, [{"seq": seq, "tick": tick, "kind": "telemetry_pulse", "data": {
            "cash": 3e6, "home_weather": {"clearance": "clear", "wind_shear_ms": 5.0},
            "assemblies": [{"assembly_id": "asm-8", "fuel_t": 520.0, "in_transit": False,
                            "node_id": "leo_return" if flown else "earth_saxavord"}]}}])
        executor.step(bb, lambda: client)
        if len(client.sent) > seen:
            made = ids.get(steps[seen]["name"], [])
            for i, _a in enumerate(client.sent[seen]):
                seq += 1
                bb.store.add_packets(1, [{"seq": seq, "tick": tick, "kind": "action_receipt", "data": {
                    "ok": True, "summary": "done", "created_id": made[i] if i < len(made) else None, "tick": tick}}])
            seen += 1
        if bb.one("SELECT status FROM sw_plans")["status"] not in ("approved", "executing"):
            break
    assert bb.one("SELECT status FROM sw_plans")["status"] == "done"
    kinds = [[a["kind"] for a in batch] for batch in client.sent]
    assert kinds[4:] == [["launch_transit"], ["bind_site_autonomy"], ["deploy_kit"], ["bind_site_autonomy"]]
    assert client.sent[4][0]["kits"] == ["kit-7"] and client.sent[4][0]["assembly_id"] == "asm-8"
    assert client.sent[7][0]["assembly_id"] == "asm-9"


def test_missing_receipt_id_halts(bb):
    mission = {"id": "m", "max_spend_usd": 1, "steps": []}
    with pytest.raises(Halt):
        Daemon(bb.store, None, mission).resolve("$ref:build:0")


def test_page_shows_approval_controls_only_to_the_owner(bb, monkeypatch):
    monkeypatch.setattr(settings, "OWNER_KEY", "k")
    _, plan = propose(bb)
    bb.add("messages", kind="report", title_en="<script>x</script>", body_en="y")
    assert 'value="approve"' in console.page(bb, owner=True)
    public = console.page(bb, owner=False)
    assert 'value="approve"' not in public and "<script>x" not in public
    assert not console.same("", "") and not console.same("wrong", "k")


def test_owner_can_reject_and_stop(bb, monkeypatch):
    monkeypatch.setattr(settings, "LIVE", True)
    monkeypatch.setattr(settings, "AUTO_APPROVE", True)
    monkeypatch.setattr(settings, "VETO_S", 0)
    _, plan = propose(bb)
    console.record(bb, {"act": "reject", "plan": str(plan["id"]), "digest": plan["digest"]})
    assert executor.step(bb, lambda: pytest.fail("client created")) is False
    bb.run("UPDATE sw_plans SET status='executing'")
    console.record(bb, {"act": "stop", "plan": str(plan["id"])})
    assert executor.step(bb, lambda: pytest.fail("client created")) is False


def test_trends_start_from_saved_history_and_keep_the_newest_point(bb, monkeypatch):
    monkeypatch.setattr(industries, "trend_values", lambda _: {"power_price": 123.0})
    bb.add_snapshot("macro", 999_999, {"sectors": {}})
    industries.record_trends(bb)
    industries.record_trends(bb)
    points = industries.trend(bb, "power_price")
    assert points[-1] == (999_999, 123.0) and 100 < len(points) <= 161
    assert {t[0] for t in industries.TRENDS.values()} - {None} == set(industries.INDUSTRIES)
    assert "polyline" in console.chart(bb, "power_price")


def test_live_charts_include_our_newest_telemetry(bb):
    bb.store.reset_epoch(1)
    for seq, (tick, cash) in enumerate([(5, 100.0), (6, 250.0)], 1):
        bb.store.add_packets(1, [{"seq": seq, "tick": tick, "kind": "telemetry_pulse", "data": {"cash": cash}}])
    bb.run("INSERT INTO sw_trends VALUES('cash', 5, 100.0)")
    assert industries.trend(bb, "cash")[-1] == (6, 250.0)
    data = json.loads(console.live(bb))
    assert data["tick"] == 100 and "$250" in data["charts"]["cash"]
