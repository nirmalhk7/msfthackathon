def step_site(telem, mem):
    # Bind only to an isolated chip kit with its own allocated feedstock.
    orbit = telem["node_id"] in [
        "venus_orbit",
        "llo_depot",
        "lunar_gateway",
        "geo_ring",
        "leo_return",
        "leo_freeflyer",
        "leo_equatorial",
        "sso_polar",
        "meo_ring",
        "eml2_halo",
        "eml4_shipyard",
        "sel1_sentinel",
        "low_mars_orbit",
        "mars_phobos",
        "mars_deimos",
        "jupiter_orbit",
    ]
    evade = (
        telem["in_conjunction"]
        or telem["orbital_debris_t"] > 0
        or telem["collision_risk_pct"] > 0
    )
    spare = telem["solar_gen_kw"] + telem["nuclear_gen_kw"] - telem["base_draw_kw"]
    duty = min(1, max(0, spare / max(0.01, telem["full_duty_draw_kw"])))
    temp = telem["bus_temp_k"]
    if (
        not orbit
        or evade
        or telem["in_transit"]
        or telem["sel_latched"]
        or telem["has_active_fault"]
        or temp < 238
        or temp > 345
        or telem["heat_gen_kw"] > telem["heat_reject_kw"]
        or telem["inv_refined_rare"] < 0.35
        or telem["inv_silicon"] < 0.9
    ):
        duty = 0
    return {
        "recipe": "fabricate_zero_g_semiconductors",
        "enabled": duty > 0,
        "duty_cycle": duty,
        "evade_conjunction": evade,
        "edac_scrub": True,
        "avionics_power_cycle": telem["sel_latched"],
        "coolant_loop": 3 if temp > 320 else 1,
        "heater_kw": min(150, max(0, spare)) if temp < 238 else 0,
    }
