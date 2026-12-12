"""Turns a tested design into the exact action list the owner approves. Plain code, no AI."""
import json

from ground.daemon import digest

from . import engineering, settings

PORT = "earth_saxavord"


def build(plan_tag, design, orbit):
    """Same order our first satellite flew in, with the caretaker bound right after the satellite unpacks.

    "$ref:<step>:<n>" is filled in by the daemon with the id from that step's n-th receipt.
    """
    modules = json.loads(design["modules"]) if isinstance(design["modules"], str) else design["modules"]
    sat, kit, lifter = f"swarm-sat-{plan_tag}", "$ref:build:0", "$ref:build:1"
    care = f"swarm-care-{plan_tag}"
    return {
        "id": f"swarm-plan-{plan_tag}",
        "max_spend_usd": design["cost_usd"],
        "steps": [
            {"name": "software", "spend": 0, "actions": [
                {"kind": "upload_flight_software", "name": f"swarm-ascent-{plan_tag}", "phase": "ascent",
                 "source": engineering.ASCENT.read_text()},
                {"kind": "upload_site_autonomy", "name": care, "source": engineering.CARETAKER.read_text()},
                {"kind": "register_blueprint", "name": sat, "frame": "frame_orbital", "modules": modules}]},
            {"name": "build", "spend": design["cost_usd"] - engineering.LAUNCHER["fuel"], "actions": [
                {"kind": "build_assembly", "blueprint_id": sat, "node_id": PORT, "packed": True, "label": sat},
                {"kind": "build_assembly", "blueprint_id": engineering.LAUNCHER["blueprint"], "node_id": PORT,
                 "label": f"swarm-lifter-{plan_tag}"}]},
            {"name": "prepare", "spend": engineering.LAUNCHER["fuel"], "actions": [
                {"kind": "bind_flight_software", "assembly_id": lifter, "phase": "ascent",
                 "program_id": f"swarm-ascent-{plan_tag}"},
                {"kind": "spot_trade", "node_id": PORT, "commodity": "lox", "delta_tonnes": 414.1},
                {"kind": "spot_trade", "node_id": PORT, "commodity": "lch4", "delta_tonnes": 90.2},
                {"kind": "spot_trade", "node_id": PORT, "commodity": "lh2", "delta_tonnes": 16.7}]},
            {"name": "fuel", "spend": 0, "actions": [{"kind": "refuel_assembly", "assembly_id": lifter}]},
            {"name": "launch", "spend": 0, "weather": True, "min_fuel_t": [lifter, 515.0], "actions": [
                {"kind": "launch_transit", "assembly_id": lifter, "destination_node": design["node"], "kits": [kit],
                 "launch_azimuth_deg": orbit["launch_azimuth_deg"]}]},
            {"name": "protect-stage", "spend": 0, "arrived": [lifter, design["node"]], "actions": [
                {"kind": "bind_site_autonomy", "assembly_id": lifter, "program_id": care}]},
            {"name": "deploy", "spend": 0, "actions": [{"kind": "deploy_kit", "kit_id": kit, "label": sat}]},
            {"name": "activate", "spend": 0, "actions": [
                {"kind": "bind_site_autonomy", "assembly_id": "$ref:deploy:0", "program_id": care}]},
        ]}


def create_plan(bb, design):
    if design["cost_usd"] > settings.MAX_PLAN_USD:
        raise ValueError("over the plan spend cap")
    orbit = engineering.find_orbit(bb.snapshot("catalog")["data"], design["node"])
    pid = bb.add("plans", goal_id=design["goal_id"], design_id=design["id"], mission={}, digest="",
                 cap_usd=design["cost_usd"], status="draft")
    mission = build(str(pid), design, orbit)
    bb.run("UPDATE sw_plans SET mission=?, digest=?, status='waiting' WHERE id=?",
           json.dumps(mission), digest(mission), pid)
    return pid
