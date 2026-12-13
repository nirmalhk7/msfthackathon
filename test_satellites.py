import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ground import satellites


class SatelliteTests(unittest.TestCase):
    s = satellites

    def test_dual_cost_payload_and_heat(self):
        catalog = {
            "earth_spaceports": [
                {"id": "earth_saxavord", "manufacturing_cost_mult": 0.93}
            ],
            "modules": [
                {
                    "kind": k,
                    "mass_t": m,
                    "import_cost": c,
                    "slot_capacity": 8,
                    "heat_gen_kw": h,
                    "heat_reject_kw": r,
                    "power_draw_kw": 1,
                    "power_gen_kw": p,
                }
                for k, m, c, h, r, p in [
                    ("frame_orbital", 3, 34000, 3, 6, 0),
                    ("solar_power_transmitter", 3.8, 68000, 68, 36, 420),
                    ("radiator", 1, 9000, 0, 180, 0),
                ]
            ],
        }
        design = self.s.build(catalog, "Dual")
        self.assertEqual((design["cost"], design["tonnes"]), (166470, 11.6))
        catalog["modules"][2]["heat_reject_kw"] = 0
        with self.assertRaises(ValueError):
            self.s.build(catalog, "Dual")

    def test_quote_includes_all_costs_rounds_up_and_respects_total_limit(self):
        self.assertEqual(self.s.quote(162890, 0, 0), 203613)
        self.assertEqual(self.s.quote(162890, 100000, 337110), 328613)
        self.assertIsNone(self.s.quote(162890, 100000, 337111))
        self.assertIsNone(self.s.quote(162890, 520000, 0))

    def test_no_pad_rental_or_underweight_launch(self):
        row = {
            "service_kind": "launch_rideshare",
            "node_id": "earth_vandenberg",
            "destination_node": "leo_freeflyer",
            "capacity": 29,
            "unit_price": 26000,
            "description": "Heavy-A $26,000/t, 20t minimum",
            "id": "lst-1",
            "company_id": "co-9",
        }
        self.assertEqual(
            self.s.carriers([row, dict(row, destination_node=None)], 11.6), []
        )
        self.assertEqual(self.s.carriers([row], 21)[0]["freight"], 546000)

    def test_only_accept_owned_profitable_inbound_live_license(self):
        offer = {
            "id": "p2p-1",
            "counterparty_id": "co-36910",
            "proposer_id": "co-8",
            "status": "proposed",
            "payment": 6000,
            "deadline_tick": 99,
            "terms": {"kind": "blueprint_license", "blueprint_id": "bp-1"},
        }
        self.assertEqual(self.s.sales([offer], {"bp-1": 6000}, 95), ["p2p-1"])
        for change in [
            {"payment": 5999},
            {"deadline_tick": 96},
            {"status": "accepted"},
            {"proposer_id": "co-36910"},
            {"counterparty_id": "co-2"},
            {"terms": {"kind": "power_sla"}},
            {"terms": {"kind": "blueprint_license", "blueprint_id": "bp-2"}},
        ]:
            self.assertEqual(
                self.s.sales([dict(offer, **change)], {"bp-1": 6000}, 95), []
            )

    def test_restart_never_repeats_uncertain_submission(self):
        with TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "sales"

            def lost():
                raise TimeoutError

            with self.assertRaises(TimeoutError):
                self.s.once(ledger, "offer", lost)
            with self.assertRaises(RuntimeError):
                self.s.once(ledger, "offer", lambda: self.fail("duplicate"))

    def test_bad_identity_and_end_match_stop_actions(self):
        health = {
            "world_id": "cislunar_nea",
            "tick": 40,
            "default_match_ticks": 50,
            "paused": False,
        }
        self.assertTrue(self.s.active(health, "co-36910"))
        self.assertFalse(self.s.active(health, "co-40217"))
        self.assertFalse(self.s.active(dict(health, tick=50), "co-36910"))
        self.assertFalse(self.s.active(dict(health, world_id="new"), "co-36910"))

    def test_public_licensing_does_not_buy_hardware_or_pay_buyer(self):
        design = {
            "cost": 162890,
            "tonnes": 11.6,
            "modules": ["solar_power_transmitter"] * 2 + ["radiator"],
        }
        listing = self.s.products("Dual", design, "bp-4")
        self.assertEqual(listing["kind"], "publish_service_listing")
        self.assertIn("bp-4", listing["description"])
        self.assertIn("shipyard", listing["description"])
        self.assertEqual(listing["unit_price"], 6000)

    def test_payback_excludes_unproductive_ticks_and_requires_launch_cost(self):
        sector = {"base_price_usd": 165, "demand_capacity": 10, "tick_world_supply": 9}
        result = self.s.outlook(sector, 1, 1000, 20)
        self.assertEqual(result["hardware_payback_ticks"], 10)
        self.assertEqual(result["half_uptime_freight_headroom"], 0)
        self.assertEqual(result["full_uptime_freight_headroom"], 1000)

    def test_queued_does_not_mean_paid(self):
        self.assertIsNone(self.s.receipt_for([], "bp-"))
        packet = {"kind": "action_receipt", "data": {"ok": True, "created_id": "bp-2"}}
        self.assertIsNone(self.s.receipt_for([packet], "lst-"))
        self.assertIsNone(self.s.receipt_for([packet, packet], "bp-"))
        self.assertEqual(self.s.receipt_for([packet], "bp-")["created_id"], "bp-2")

    def test_two_cycles_reuse_offers_and_earn_only_on_matching_sale(self):
        offers = []
        contracts = []

        def exchange(key, action, prefix):
            kind = action["kind"]
            if kind == "register_blueprint":
                created = "bp-" + action["name"]
            elif kind == "publish_service_listing":
                offers.append(action)
                created = "lst-" + str(len(offers))
            elif kind == "set_earth_pad_tariff":
                self.fail("Satellite desk must preserve BnL ground rates")
            elif kind == "accept_p2p_contract":
                created = action["contract_id"]
            else:
                self.fail(kind)
            return {"ok": True, "created_id": created}

        with TemporaryDirectory() as tmp:

            def cycle():
                return self.s.operate(
                    {
                        "Dual": {
                            "cost": 162890,
                            "tonnes": 11.6,
                            "modules": ["solar_power_transmitter"] * 2 + ["radiator"],
                        }
                    },
                    contracts,
                    40,
                    lambda k, a, p: self.s.once(
                        Path(tmp) / "ledger", k, lambda: exchange(k, a, p)
                    ),
                )

            prices = cycle()["licenses"]
            contracts.extend(
                [
                    {
                        "id": "p2p-1",
                        "proposer_id": "co-2",
                        "counterparty_id": "co-36910",
                        "terms": {
                            "kind": "blueprint_license",
                            "blueprint_id": next(iter(prices)),
                        },
                        "payment": 6000,
                        "status": "proposed",
                        "deadline_tick": 50,
                    }
                ]
            )
            result = cycle()
            self.assertEqual(result["accepted"], ["p2p-1"])
            self.assertEqual(
                len([o for o in offers if o["service_kind"] == "software_license"]), 1
            )

    def test_live_vm_uses_surface_gravity_when_mu_missing(self):
        from ground.programs.ascent import step

        try:
            command = step(
                {
                    "r_m": 6571000,
                    "body_radius_m": 6371000,
                    "body_g_ms2": 9.80665,
                    "v_radial_ms": 0,
                    "v_tangential_ms": 7783,
                    "target_alt_m": 560000,
                },
                {},
            )
        except KeyError as missing:
            self.fail(f"Requires missing live field {missing}")
        self.assertEqual(command["throttle"], 0)

    def test_live_cutoff_allows_for_gravity_rounding(self):
        from ground.programs.ascent import step

        command = step(
            {
                "r_m": 6517000,
                "body_radius_m": 6371000,
                "body_g_ms2": 9.80665,
                "v_radial_ms": 0,
                "v_tangential_ms": 7950,
                "target_alt_m": 560000,
                "alt_m": 146000,
                "dyn_pressure_pa": 0,
                "max_q_limit_pa": 52000,
                "stage_fuel_t": 18,
            },
            {},
        )
        self.assertGreater(command["throttle"], 0)

    def test_closed_rfp_with_future_delivery_is_not_open(self):
        r = {
            "release_tick": 10,
            "bid_deadline_tick": 20,
            "deadline_tick": 6000,
            "winners": [],
            "my_bid": None,
        }
        self.assertEqual(self.s.open_rfps([r], 21), [])
        self.assertEqual(self.s.open_rfps([r], 15), [r])
        self.assertEqual(self.s.open_rfps([r], 9), [])

    def test_do_not_offer_orbital_only_kit_on_earth(self):
        listing = self.s.products("Dual", {"cost": 162890, "tonnes": 11.6}, "bp-40540")
        self.assertNotIn("Uchinoura", listing["description"])
        self.assertIn("shipyard", listing["description"])

    def test_single_earth_kit_markup(self):
        self.assertIn("Solar", self.s.DESIGNS)
        self.assertIn(
            "144463",
            self.s.products("Solar", {"cost": 115570, "tonnes": 9.8}, "bp-5")[
                "description"
            ],
        )

    def test_measured_payback_counts_dark_ticks_and_excludes_lifter_fault(self):
        packets = [
            {
                "kind": "telemetry_pulse",
                "tick": t,
                "data": {
                    "beamed_power_revenue_usd": revenue,
                    "assemblies": [
                        {"assembly_id": "asm_starter_lifter_1", "has_fault": True},
                        {"assembly_id": "asm-40930", "has_fault": False},
                    ],
                },
            }
            for t, revenue in [(3833, 300), (3834, 300), (3835, 900)]
        ]
        report = self.s.performance(packets, 1200, "asm-40930", 3833)
        self.assertEqual(report["gross_per_tick"], 300)
        self.assertEqual(report["remaining_payback_ticks"], 1)
        self.assertFalse(report["satellite"]["has_fault"])

    def test_customer_inquiry_not_competitor_ad(self):
        rows = [
            {"topic": "Selling compute", "body": "$7000 per design"},
            {"topic": "WTB solar satellite", "body": "need power at LEO"},
        ]
        self.assertEqual(self.s.leads(rows), rows[1:])

    def test_fleet_requires_earned_revenue_and_current_orbit(self):
        self.assertTrue(hasattr(self.s, "fleet"))
        rows = [
            {
                "assembly_id": a,
                "in_transit": False,
                "health": 1,
                "node_id": "leo_freeflyer",
            }
            for a in ["asm-1", "asm-2", "rocket"]
        ]
        rows.append(dict(rows[0], assembly_id="asm-3", in_transit=True))
        report = self.s.fleet(
            rows,
            {"asm-1": 200, "asm-2": 0, "asm-3": 90, "lost": 900},
            {"leo_freeflyer"},
            1,
        )
        self.assertEqual(report["verified"], 1)
        self.assertEqual(report["launch_slots"], 396)

    def test_other_desk_geo_satellites_use_slots_without_claiming_revenue(self):
        rows = [
            {
                "assembly_id": key,
                "label": label,
                "health": 0.9,
                "node_id": "geo_ring",
                "in_transit": False,
            }
            for key, label in [
                ("asm-1", "bnl-geo-power-1"),
                ("asm-2", "bnl-geo-power-geo5"),
                ("asm-3", "bnl-heavy-geo5"),
            ]
        ]
        result = self.s.fleet(rows, {"asm-1": 100}, {"geo_ring"}, 1)
        self.assertEqual(result["launch_slots"], 397)
        self.assertEqual(result["verified"], 1)
        self.assertEqual(result["retained"], 2)
        self.assertEqual(result["orbits"], ["geo_ring"])

    def test_stop_at_400_even_before_pending_kits_earn(self):
        self.assertTrue(hasattr(self.s, "fleet"))
        rows = [
            {
                "assembly_id": str(i),
                "health": 1,
                "node_id": "leo_return",
                "in_transit": False,
            }
            for i in range(399)
        ]
        self.assertEqual(
            self.s.fleet(rows, {str(i): 1 for i in range(399)}, {"leo_return"}, 1)[
                "launch_slots"
            ],
            0,
        )

    def test_ledger_separates_pending_kit_and_revenue(self):
        self.assertTrue(hasattr(self.s, "deployment_status"))
        receipts = {
            "solar-deploy": {"ok": True, "created_id": "asm-40930"},
            "compute-pack": {"ok": True, "created_id": "kit-41522"},
            "pack": {"ok": False},
        }
        paid, pending = self.s.deployment_status(receipts, 0)
        self.assertEqual((set(paid), pending), ({"asm-40930"}, 1))
        receipts["compute-deploy"] = {"ok": True, "created_id": "asm-2"}
        paid, pending = self.s.deployment_status(receipts, 0)
        self.assertEqual((paid["asm-2"], pending), (0, 0))
        self.assertGreater(self.s.deployment_status(receipts, 30)[0]["asm-2"], 0)

    def test_raised_budget_can_use_cash_without_borrowing(self):
        self.assertTrue(hasattr(self.s, "cash_quote"))
        self.assertEqual(self.s.cash_quote(168350, 357719, 1000000), 657587)
        self.assertIsNone(self.s.cash_quote(168350, 357719, 500000))

    def test_spending_includes_autonomy_tests_and_excludes_failed_build(self):
        self.assertTrue(hasattr(self.s, "spending"))
        receipts = {
            "failed": {"ok": False, "summary": "requires parts for $300"},
            "kit": {"ok": True, "summary": "packed kit for $115570"},
        }
        self.assertEqual(self.s.spending(receipts, [2000, 750, 750, 750]), 119820)

    def test_wreck_does_not_count_as_retained(self):
        rows = [
            {
                "assembly_id": "asm-40930",
                "node_id": "leo_freeflyer",
                "health": 0.04,
                "in_transit": False,
            }
        ]
        self.assertEqual(
            self.s.fleet(rows, {"asm-40930": 86942}, {"leo_freeflyer"}, 1)["verified"],
            0,
        )

    def test_parent_offers_and_ledger_are_separate(self):
        listing = self.s.products("Solar", {"cost": 118110, "tonnes": 9.8}, "bp-5")
        self.assertIn("BnL Corp.", listing["description"])
        self.assertIn("SaxaVord", listing["description"])
        self.assertIn("147638", listing["description"])
        self.assertEqual(self.s.LEDGER, Path(".cache/co-36910-satellites.sqlite"))
        self.assertEqual(self.s.deployment_status({}, 0), ({}, 0))

    def test_exchange_ad_and_own_requests_are_not_buyers(self):
        ad = {
            "topic": "Exchange",
            "body": "The comms board forgets posts. Looking for a buyer? Powered by Starbound.",
        }
        own = {
            "sender_id": "co-36910",
            "topic": "Seeking a buyer",
            "body": "Solar satellite",
        }
        customer = {
            "sender_id": "co-12",
            "topic": "Need power",
            "body": "at leo_return",
        }
        self.assertEqual(self.s.leads([ad, own, customer]), [customer])

    def test_inbox_bridges_replay_window_and_deduplicates(self):
        self.assertTrue(hasattr(self.s, "inbox"))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "inbox.db"
            dm = {
                "id": "msg-1",
                "sender_id": "co-27",
                "recipient_id": "co-36910",
                "tick": 80,
                "topic": "Need solar",
                "body": "Availability?",
            }
            stream = {
                "company_id": "co-36910",
                "stream_epoch": 9,
                "packets": [{"kind": "dm_received", "data": dm}],
            }
            first = self.s.inbox(path, stream, [], 90, 2500)
            self.assertTrue(first["review"])
            self.assertEqual(first["direct"], [dm])
            again = self.s.inbox(path, stream, [], 114, 2500)
            self.assertFalse(again["review"])
            self.assertEqual(again["direct"], [])
            later = self.s.inbox(path, dict(stream, packets=[]), [], 138, 2500)
            self.assertTrue(later["review"])
            self.assertEqual(later["direct"], [dm])
            self.assertEqual(
                self.s.inbox(
                    path, dict(stream, stream_epoch=10, packets=[]), [], 139, 2500
                )["direct"],
                [],
            )
            with self.assertRaises(ValueError):
                self.s.inbox(path, dict(stream, company_id="co-40217"), [], 140, 2500)

    def test_repacked_geo_kit_reserves_one_slot_until_redeployed(self):
        def receipt(summary, ok=True):
            return {"kind": "action_receipt", "data": {"ok": ok, "summary": summary}}

        pack = receipt(
            "repacked 'bnl-geo-power-3' (asm-56759) into kit kit-57371 (7.8t) at geo_ring"
        )
        deploy = receipt(
            "deployed kit kit-57371 as 'bnl-geo-power-3' (asm-57372) at geo_ring"
        )
        with TemporaryDirectory() as tmp:

            def pending(tick, packets, epoch=9):
                stream = {
                    "company_id": "co-36910",
                    "stream_epoch": epoch,
                    "packets": packets,
                }
                return self.s.inbox(Path(tmp) / "desk", stream, [], tick, 2500)[
                    "pending_geo_kits"
                ]

            self.assertEqual(
                pending(
                    6362,
                    [pack, pack, receipt("repacked 'rocket' (asm-7) into kit kit-7")],
                ),
                1,
            )
            self.assertEqual(pending(6400, []), 1)
            self.assertEqual(pending(6401, [], 10), 0)
            self.assertEqual(
                pending(6402, [receipt(deploy["data"]["summary"], False)]), 1
            )
            self.assertEqual(pending(6403, [deploy]), 0)
            self.assertEqual(pending(6404, [pack]), 0)

    def test_live_stream_without_epoch_resets_on_tick_rollback(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "inbox.db"
            stream = {"company_id": "co-36910", "packets": []}
            try:
                first = self.s.inbox(path, stream, [], 4200, 2500)
            except KeyError as missing:
                self.fail(f"Missing live field {missing}")
            self.assertTrue(first["review"])
            self.assertFalse(self.s.inbox(path, stream, [], 4224, 2500)["review"])
            self.assertTrue(self.s.inbox(path, stream, [], 5, 2500)["review"])

    def test_delivery_quote_includes_surface_transfer_and_launch(self):
        self.assertTrue(hasattr(self.s, "delivery_quotes"))
        ports = [
            {"id": "earth_saxavord", "lat_deg": 0, "lon_deg": 0},
            {"id": "earth_remote", "lat_deg": 0, "lon_deg": 90},
        ]
        listing = {
            "id": "lst-7",
            "company_id": "co-7",
            "service_kind": "launch_rideshare",
            "capacity": 25,
            "unit_price": 14300,
            "description": "$14,300/t",
            "node_id": "earth_remote",
            "destination_node": "leo_return",
        }
        design = {"tonnes": 10, "cost": 118110}
        quote = self.s.delivery_quotes([listing], ports, design, 500000)[0]
        self.assertEqual(quote["surface"], 8007)
        self.assertEqual(quote["estimated_cost"], 269117)
        self.assertEqual(quote["minimum_sale"], 336397)
        self.assertEqual(quote["capacity_units"], 2)
        self.assertIsNone(
            self.s.delivery_quotes([listing], ports, design, 269116)[0]["minimum_sale"]
        )
        self.assertEqual(
            self.s.delivery_quotes([listing], ports[:1], design, 500000), []
        )

    def test_wrong_registration_fails_instead_of_reporting_a_normal_stop(self):
        from contextlib import closing

        import httpx

        def server(request):
            if request.url.path == "/v1/health":
                return httpx.Response(
                    200,
                    json={
                        "world_id": "cislunar_nea",
                        "tick": 4428,
                        "default_match_ticks": 10080,
                        "paused": False,
                    },
                )
            if request.url.path == "/v1/company/whoami":
                return httpx.Response(
                    200,
                    json={
                        "company_id": "co-40217",
                        "name": "BnLSatellites",
                        "home_spaceport_id": "earth_uchinoura",
                    },
                )
            self.fail("Accessed game operations under wrong company")

        with closing(self.s.API("unused", httpx.MockTransport(server))) as api:
            for live, watch in [(False, False), (True, False), (False, True)]:
                with (
                    self.subTest(live=live, watch=watch),
                    self.assertRaisesRegex(RuntimeError, "co-36910"),
                ):
                    self.s.cycle(api, live, watch)

    def test_sale_needs_external_buyer_and_positive_margin_after_cost(self):
        self.assertTrue(hasattr(self.s, "evaluate_deal"))
        offer = {
            "id": "p2p-22",
            "counterparty_id": "co-36910",
            "proposer_id": "co-8",
            "status": "proposed",
            "payment": 100,
            "deadline_tick": 110,
            "terms": {"kind": "software_license", "program_id": "edge-9"},
        }
        inventory = {("software_license", "edge-9"): (50, 80)}
        result = self.s.evaluate_deal(offer, inventory, 100)
        self.assertTrue(result["sign"])
        self.assertEqual(result["profit"], 20)
        self.assertEqual(result["minimum"], 100)
        for change in [
            {"payment": 99.99},
            {"payment": float("nan")},
            {"proposer_id": "co-40217"},
            {"counterparty_id": "co-other"},
            {"status": "completed"},
            {"deadline_tick": 101},
            {"terms": {"kind": "software_license", "program_id": "edge-1"}},
            {"terms": {"kind": "power_sla", "min_kw": 1, "sustain_ticks": 10}},
        ]:
            self.assertFalse(
                self.s.evaluate_deal(offer | change, inventory, 100)["sign"]
            )

    def test_requires_receipted_blueprint_and_current_parent_listing(self):
        self.assertTrue(hasattr(self.s, "portfolio"))
        rows = [
            {
                "company_id": "co-36910",
                "id": "lst-1",
                "unit_price": 6000,
                "service_kind": "software_license",
                "description": "BnL Corp. satellites Solar bp-55, 9.8t.",
            }
        ]
        receipts = {
            "design-Solar": {"ok": True, "created_id": "bp-55"},
            "license-v2-Solar": {"ok": True, "created_id": "lst-1"},
        }
        self.assertEqual(
            self.s.portfolio(rows, receipts),
            {("blueprint_license", "bp-55"): (6000, 0)},
        )
        self.assertEqual(self.s.portfolio(rows, {}), {})
        self.assertEqual(
            self.s.portfolio([rows[0] | {"company_id": "co-40217"}], receipts), {}
        )
        self.assertEqual(self.s.portfolio([], receipts), {})

    def test_discounted_sales_require_current_receipt_and_price_floor(self):
        receipts = {"design-Solar": {"ok": True, "created_id": "bp-55"}}
        for name, asset, kind, field, floor in [
            ("Solar", "bp-55", "blueprint_license", "blueprint_id", 999),
            ("Avoid", "edge-39541", "software_license", "program_id", 5625),
        ]:
            row = {
                "company_id": "co-36910",
                "service_kind": "software_license",
                "description": f"License {asset}.",
                "id": "lst-9",
                "unit_price": floor,
            }
            deal = {
                "id": "p2p-7",
                "proposer_id": "co-7",
                "counterparty_id": "co-36910",
                "deadline_tick": 150,
                "status": "proposed",
                "payment": floor,
                "terms": {"kind": kind, field: asset},
            }
            self.assertFalse(self.s.portfolio([row], receipts))
            proof = receipts | {
                "license-v3-" + name: {"ok": True, "created_id": "lst-9"}
            }
            for price, payment, sign in [
                (floor, floor, True),
                (floor, floor - 1, False),
                (floor + 1, floor, False),
                (1, floor - 1, False),
            ]:
                inv = self.s.portfolio([row | {"unit_price": price}], proof)
                self.assertEqual(
                    self.s.evaluate_deal(deal | {"payment": payment}, inv, 100)["sign"],
                    sign,
                )
            self.assertFalse(
                self.s.portfolio([row | {"description": asset + "0"}], proof)
            )

    def test_orbital_defense_reprice_requires_verified_listing_and_full_ask(self):
        row = {
            "company_id": "co-36910",
            "service_kind": "software_license",
            "description": "Orbital Defense edge-39541",
            "id": "lst-20",
            "unit_price": 4000,
        }
        proof = {"license-v4-Avoid": {"ok": True, "created_id": "lst-20"}}
        offer = {
            "id": "p2p-20",
            "proposer_id": "co-7",
            "counterparty_id": "co-36910",
            "deadline_tick": 150,
            "status": "proposed",
            "payment": 4000,
            "terms": {"kind": "software_license", "program_id": "edge-39541"},
        }
        self.assertFalse(self.s.portfolio([row], {}))
        for change in (
            {"id": "lst-21"},
            {"company_id": "co-7"},
            {"description": "edge-395410"},
        ):
            self.assertFalse(self.s.portfolio([row | change], proof))
        for ask, payment, eligible in [
            (4000, 4000, True),
            (3900, 3999, False),
            (4100, 4000, False),
        ]:
            inventory = self.s.portfolio([row | {"unit_price": ask}], proof)
            result = self.s.evaluate_deal(offer | {"payment": payment}, inventory, 100)
            self.assertEqual(result["sign"], eligible)

    def test_sign_once_and_count_only_completed_sale(self):
        self.assertTrue(hasattr(self.s, "sign_deals"))
        offer = {
            "id": "p2p-44",
            "proposer_id": "co-7",
            "counterparty_id": "co-36910",
            "payment": 8900,
            "status": "proposed",
            "deadline_tick": 140,
            "terms": {"kind": "software_license", "program_id": "edge-39541"},
        }
        inventory = {("software_license", "edge-39541"): (8900, 4500)}
        sent = []

        def accept(key, action, prefix):
            sent.append(action)
            return {"ok": True, "summary": "accepted p2p-44"}

        with TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "deals.sqlite"

            def process(row):
                return self.s.sign_deals([row], inventory, 100, ledger, accept)

            first = process(offer)
            self.assertEqual(first[0]["revenue"], 0)
            self.assertEqual(first[0]["profit"], 4400)
            process(offer)
            self.assertEqual(
                sent, [{"kind": "accept_p2p_contract", "contract_id": "p2p-44"}]
            )
            self.assertEqual(
                process(offer | {"status": "completed"})[0]["revenue"], 8900
            )
            self.assertEqual(process(offer | {"status": "expired"})[0]["revenue"], 0)

    def test_first_avoid_sale_must_cover_qualification_before_discount(self):
        from unittest.mock import patch

        row = {
            "company_id": "co-36910",
            "service_kind": "software_license",
            "description": "License edge-39541",
            "id": "lst-20",
            "unit_price": 4000,
        }
        offer = {
            "id": "p2p-20",
            "proposer_id": "co-7",
            "counterparty_id": "co-36910",
            "payment": 4000,
            "status": "proposed",
            "deadline_tick": 150,
            "terms": {"kind": "software_license", "program_id": "edge-39541"},
        }

        class Market:
            def get(self, path):
                return {
                    "/v1/p2p/listings": {"listings": [row]},
                    "/v1/p2p/contracts": {"tick": 100, "contracts": [offer]},
                }[path]

        with (
            TemporaryDirectory() as tmp,
            patch.object(self.s, "LEDGER", Path(tmp) / "sales.db"),
        ):
            self.s.once(
                self.s.LEDGER,
                "license-v4-Avoid",
                lambda: {"created_id": "lst-20", "ok": True},
            )
            with patch.object(
                self.s,
                "send",
                side_effect=AssertionError("Unprofitable sale attempted"),
            ):
                decision = self.s.trade_cycle(Market(), {"default_match_ticks": 10080})[
                    0
                ]
            self.assertFalse(decision["sign"])
            self.assertEqual(decision["minimum"], 5625)

    def test_inbox_only_cycle_signs_and_verifies_settlement(self):
        import json
        from contextlib import closing, redirect_stdout
        from io import StringIO
        from unittest.mock import patch

        import httpx

        offer = {
            "id": "p2p-66",
            "proposer_id": "co-7",
            "counterparty_id": "co-36910",
            "payment": 8900,
            "status": "proposed",
            "deadline_tick": 140,
            "terms": {"kind": "software_license", "program_id": "edge-39541"},
        }
        listing = {
            "company_id": "co-36910",
            "id": "lst-39544",
            "service_kind": "software_license",
            "description": "License edge-39541",
            "unit_price": 8900,
        }
        stream = {"company_id": "co-36910", "stream_epoch": 9, "packets": []}

        def server(req):
            if req.method == "POST":
                self.assertEqual(req.url.path, "/v1/company/actions")
                self.assertEqual(
                    json.loads(req.content)["actions"],
                    [{"kind": "accept_p2p_contract", "contract_id": "p2p-66"}],
                )
                self.assertEqual(offer["status"], "proposed")
                offer["status"] = "completed"
                stream["packets"].append(
                    {
                        "kind": "action_receipt",
                        "data": {"ok": True, "summary": "accepted p2p-66"},
                    }
                )
                return httpx.Response(200, json={"queued": 1, "company_id": "co-36910"})
            return httpx.Response(
                200,
                json={
                    "/v1/health": {
                        "world_id": "cislunar_nea",
                        "tick": 100,
                        "tick_ms": 2500,
                        "default_match_ticks": 10080,
                        "paused": False,
                    },
                    "/v1/company/whoami": {
                        "company_id": "co-36910",
                        "name": "BnL Corp.",
                        "home_spaceport_id": "earth_saxavord",
                        "tick": 100,
                        "stream_latest_seq": 101,
                    },
                    "/v1/comms": {"messages": []},
                    "/v1/company/stream": stream,
                    "/v1/p2p/listings": {"listings": [listing]},
                    "/v1/p2p/contracts": {"tick": 100, "contracts": [offer]},
                }[req.url.path],
            )

        self.assertTrue(hasattr(self.s, "trade_cycle"))
        with (
            TemporaryDirectory() as tmp,
            closing(self.s.API("unused", httpx.MockTransport(server))) as api,
            patch.object(self.s, "LEDGER", Path(tmp) / "test.db"),
        ):
            self.s.inbox(
                Path(tmp) / "co-36910-satellite-inbox.sqlite", stream, [], 98, 2500
            )
            output = StringIO()
            with redirect_stdout(output):
                self.s.cycle(api, False, watch=True, sign=True)
            report = json.loads(output.getvalue().splitlines()[-1])
            self.assertEqual(report["deals"][0]["revenue"], 8900)
            self.assertEqual(report["deals"][0]["status"], "completed")
