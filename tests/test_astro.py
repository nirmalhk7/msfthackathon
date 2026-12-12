import json
import math
from pathlib import Path

from ground import astro

NODES = json.loads((Path(__file__).parent / "fixtures" / "earth_nodes.json").read_text())


def test_propagator_matches_server_state_vectors():
    """Differences between Earth-orbit nodes cancel Earth's own position."""
    t, nodes = NODES["sim_hours"], NODES["nodes"]
    ref = nodes["geo_ring"]
    r0 = astro.to_catalog(astro.state(ref["elements"], t)[0])
    for name, n in nodes.items():
        ours = astro.sub(astro.to_catalog(astro.state(n["elements"], t)[0]), r0)
        theirs = astro.sub(n["pos_km"], ref["pos_km"])
        assert astro.norm(astro.sub(ours, theirs)) < 0.002 * n["elements"]["a"], name


def test_lambert_recovers_a_known_orbit():
    el = NODES["nodes"]["meo_ring"]["elements"]
    r1, v1 = astro.state(el, 0)
    r2, v2 = astro.state(el, 3)
    s1, s2 = astro.lambert(r1, r2, 3 * 3600, astro.MU["earth"])
    assert astro.norm(astro.sub(s1, v1)) < 0.005 and astro.norm(astro.sub(s2, v2)) < 0.005


def test_saxavord_azimuth_reaches_sso():
    az, err = astro.azimuth_for(60.819, 97.6, -20, 95)
    assert -20 <= az <= 95 and err < 0.05
    assert math.isclose(az, -15.7, abs_tol=0.2)
