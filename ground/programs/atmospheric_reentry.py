def step(telem, mem):
    aoa = 12.0
    if telem["heat_flux_wm2"] > 140000 or telem["g_load"] > 8:
        aoa = 30.0
    return {"aoa_cmd_deg": aoa, "bank_deg": 0.0}
