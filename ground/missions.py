"""Missions are plain data so a person can review exactly what would be submitted."""
from pathlib import Path

from .astro import azimuth_for

SW = Path(__file__).parent / "flightsw"
STATION = ["compute_cluster"] * 2 + ["solar_array"] * 4 + ["radiator"] * 2


def compute_station(tag="1", lifter="asm_starter_lifter_1", port="earth_saxavord", node="sso_polar",
                    lat=60.819, corridor=(-20.0, 95.0), inc=97.6):
    """First mission: starter lifter puts a 9 PFLOP compute station into dawn-dusk orbit."""
    azimuth, _ = azimuth_for(lat, inc, *corridor)
    kit = f"compute-{tag}"

    def program(name, phase, file):
        return {"kind": "upload_flight_software", "name": name, "phase": phase, "source": (SW / file).read_text()}

    return {
        "id": f"compute-station-{tag}",
        "max_spend_usd": 390000,
        "steps": [
            {"name": "software", "spend": 0, "actions": [
                program("ascent-v1", "ascent", "ascent.py"),
                program("booster-v1", "booster_landing", "booster.py"),
                {"kind": "upload_site_autonomy", "name": "compute-site-v1",
                 "source": (SW / "site_compute.py").read_text()},
                {"kind": "register_blueprint", "name": "Compute Station A", "frame": "frame_orbital",
                 "modules": STATION}]},
            {"name": "bind", "spend": 0, "actions": [
                {"kind": "bind_flight_software", "assembly_id": lifter, "phase": "ascent", "program_id": "ascent-v1"},
                {"kind": "bind_flight_software", "assembly_id": lifter, "phase": "booster_landing",
                 "program_id": "booster-v1"}]},
            {"name": "buy-and-build", "spend": 350000, "actions": [
                {"kind": "build_assembly", "blueprint_id": "Compute Station A", "node_id": port, "packed": True,
                 "label": kit},
                {"kind": "spot_trade", "node_id": port, "commodity": "lox", "delta_tonnes": 414.1},
                {"kind": "spot_trade", "node_id": port, "commodity": "lch4", "delta_tonnes": 90.3},
                {"kind": "spot_trade", "node_id": port, "commodity": "lh2", "delta_tonnes": 15.8}]},
            {"name": "fuel", "spend": 0, "actions": [
                {"kind": "refuel_assembly", "assembly_id": lifter, "lox_tonnes": 414.07, "lch4_tonnes": 90.2,
                 "lh2_tonnes": 15.73}]},
            {"name": "launch", "spend": 0, "weather": True, "min_fuel_t": [lifter, 515.0], "actions": [
                {"kind": "launch_transit", "assembly_id": lifter, "destination_node": node, "kits": [kit],
                 "launch_azimuth_deg": round(azimuth, 2)}]},
            {"name": "deploy", "spend": 0, "arrived": [lifter, node], "actions": [
                {"kind": "deploy_kit", "kit_id": kit, "label": kit}]},
            {"name": "activate", "spend": 0, "actions": [
                {"kind": "bind_site_autonomy", "assembly_id": kit, "program_id": "compute-site-v1"}]},
        ],
    }


MISSIONS = {"compute-station-1": compute_station}
