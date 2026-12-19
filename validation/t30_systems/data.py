"""Synthetic pressure packets for automated tests only. Never use them for H10 design."""


def hydro_ledger():
    return dict(
        schema=1,
        project="TEST",
        floor="F1",
        revision="QA",
        status="prototype",
        origin_mm=[0, 0, 0],
        source_sha256="82b57ec60d02e44a9ebb475e2999b049e8dfb4fea7e0417bfd60cf2d962161ee",
        zones=[
            dict(
                id="Z",
                equipment_mm=[1267.5, 7000.0, 2897],
                design_m3h=1800,
                water_dn=20,
                allowance_m3h=1.2,
                main_ms=5,
                branch_ms=3,
                widths_mm=[160, 200, 250, 320, 400, 500, 630, 800],
                throat_mm=[1300, 120],
                rooms=[
                    dict(id=f"R{n}", flow_m3h=q, terminals=[dict(point_mm=[x, 4200, 2800], flow_m3h=q)])
                    for n, (x, q) in enumerate([(8000, 600), (12000, 700), (16000, 500)], 1)
                ],
            )
        ],
    )


def water_input():
    return dict(
        basis_id="SIM-ONLY",
        temperature_c=10,
        pressure_pa=200000,
        roughness_mm=0.05,
        limit_ms=2.2,
        limit_pa_m=1600,
        inner_mm={f"DN{n}": n + 1 for n in (20, 25, 32, 40, 50, 65)},
    )


def packet(ctx, base):
    cfg = dict(water=water_input(), loss_case_id="SIM", fan={}, air_extra={}, water_extra={})
    for t, v in ctx["outlets"].items():
        cfg["air_extra"][t] = dict(
            basis_id="SIM",
            operating_m3h=v["flow_m3h"],
            parts_pa={h: 1.25 for h in v["parts"]},
            outlet_pa=12,
            return_path_pa=9,
            misc_external_pa=3,
        )
    for z, v in ctx["zones"].items():
        cfg["water_extra"][z] = dict(
            basis_id="SIM",
            operating_m3h=v["allowance_m3h"],
            fittings_pa={h: 105 for h in base["water"]["circuits"][z]["fittings"]},
            coil_pa=12500,
            valves_pa=8200,
            misc_external_pa=750,
        )
        cfg["fan"][z] = dict(basis_id="SIM", operating_m3h=v["flow_m3h"], available_pa=100)
    cfg["water_budget"] = dict(
        basis_id="SIM", operating_m3h=base["water"]["totals"]["2"]["allowance_m3h"], available_pa=150000
    )
    return cfg


def machines(ctx):
    limits = dict(
        condition="SIM",
        total_kw=7.296,
        sensible_kw=7,
        max_noise_db=42,
        space_mm=[2500, 1500, 900],
        load_source="SYNTHETIC",
        cooling_boundary="room_no_credit",
    )
    machine = dict(
        model="FAKE1",
        speed="M",
        condition="SIM",
        source_id="SIM-ONLY",
        air_m3h=1350,
        water_m3h=ctx["zones"]["C2"]["allowance_m3h"],
        static_pa=95,
        total_kw=7.296,
        sensible_kw=7.1,
        noise_db=40,
        water_pa=15000,
        envelope_mm=[1500, 800, 500],
        power_w=150,
    )
    return limits, [
        machine,
        dict(machine, model="FAKE2", air_m3h=1400),
        dict(machine, model="FAKE3", static_pa=8),
        dict(machine, model="FAKE4", condition="OTHER"),
    ]


def returns(ctx):
    spaces = {}
    transfers = []
    for z in ctx["master"]["zones"]:
        for r in z["rooms"]:
            rid = r["id"]
            spaces[rid] = dict(
                return_m3h=r["flow_m3h"],
                return_zone=z["id"],
                route_id="R-" + rid,
                makeup_m3h=0,
                exhaust_m3h=0,
                relief_m3h=0,
                net_area_m2=1,
                max_ms=1,
            )
            transfers.append(
                {
                    "from": rid,
                    "to": "HALL",
                    "flow_m3h": r["fresh_m3h"],
                    "route_id": "T-" + rid,
                    "net_area_m2": 0.5,
                    "max_ms": 1,
                }
            )
    spaces["HALL"] = dict(makeup_m3h=0, exhaust_m3h=0, relief_m3h=890, return_m3h=0)
    spaces["WC"] = dict(makeup_m3h=0, exhaust_m3h=2200, relief_m3h=0, return_m3h=0)
    transfers.append(
        {"from": "HALL", "to": "WC", "flow_m3h": 2200, "route_id": "T-WC", "net_area_m2": 1, "max_ms": 1}
    )
    return dict(basis_id="SIM-FLOW-ONLY", spaces=spaces, transfers=transfers)


def plant_day():
    source = "SIM-THERMAL"
    fake = dict(basis_id=source, delta_k=5, specific_heat_kj_kgk=4.18, density_kg_m3=1000)

    def day(first, second):
        return [first, second] + [0] * 22

    return dict(
        basis_id=source,
        day_id="SIM-DAY",
        expected_groups=["OFFICE", "DINING"],
        groups=[
            dict(
                id="OFFICE",
                room_system="central",
                rooms=["3F-01"],
                room_kw=day(12, 8),
                day_id="SIM-DAY",
                fresh_mode="central_coil",
                oa_coil_kw=day(4, 4),
                room_credit_kw=day(2, 1),
            ),
            dict(
                id="DINING",
                room_system="split",
                rooms=["1F-02"],
                room_kw=day(30, 55),
                day_id="SIM-DAY",
                fresh_mode="central_net",
                net_oa_kw=day(1, 7),
            ),
        ],
        additional_cooling_kw=day(1, 2),
        rejection_add_kw=day(10, 3),
        chilled_water=fake,
        condenser_water={**fake, "delta_k": 4},
    )
