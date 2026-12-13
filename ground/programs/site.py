def step_site(telem, mem):
    spare = telem["solar_gen_kw"] + telem["nuclear_gen_kw"] - telem["base_draw_kw"]
    temp = telem["bus_temp_k"]
    duty = min(1, max(0, spare / max(0.01, telem["full_duty_draw_kw"])))
    if (
        temp > 345
        or temp < 238
        or telem["sel_latched"]
        or telem.get("has_active_fault", False)
    ):
        duty = 0.0
    heater = min(150, max(0, spare)) if temp < 238 else 0.0
    return {
        "duty_cycle": duty,
        "enabled": duty > 0,
        "heater_kw": heater,
        "coolant_loop": 3 if temp > 320 else 1,
        "edac_scrub": True,
        "avionics_power_cycle": telem["sel_latched"],
    }
