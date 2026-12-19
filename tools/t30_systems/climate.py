"""Thermal and moisture screening at a single declared point. No assumed 24 h outdoor conditions."""

from eng import require
from hvac_stage.store import case, closed, short_id, number
from t30_local.model import fingerprint
from .bind import H10, H10_SHA


def conditions(cfg):
    import psychrolib as psy

    psy.SetUnitSystem(psy.SI)
    closed(
        cfg,
        [
            "basis_id",
            "pressure_pa",
            "room_c",
            "room_rh_pct",
            "outdoor_c",
            "outdoor_wb_c",
            "treated_c",
            "treated_rh_pct",
            "fcu_supply_c",
            "return_face_ms",
            "sensible_kw",
            "latent_kw",
        ],
    )
    short_id(cfg["basis_id"], "工况来源")
    p = number(cfg["pressure_pa"], "绝对气压", 50000, 120000)
    for k in ("room_c", "outdoor_c", "outdoor_wb_c", "treated_c", "fcu_supply_c"):
        number(cfg[k], k, 0, 55)
    for k in ("room_rh_pct", "treated_rh_pct"):
        number(cfg[k], k, 0, 100)
    number(cfg["return_face_ms"], "回流面风速", 0, 15)
    require(
        cfg["outdoor_wb_c"] <= cfg["outdoor_c"]
        and cfg["fcu_supply_c"] < cfg["room_c"]
        and cfg["treated_c"] <= cfg["room_c"],
        "送风温差或室外干湿球错误",
    )

    def state(t, w):
        return dict(
            t=t,
            w=w,
            enthalpy=psy.GetMoistAirEnthalpy(t, w) / 1000,
            volume=psy.GetMoistAirVolume(t, w, p),
            dp=psy.GetTDewPointFromHumRatio(t, w, p),
            rh_pct=psy.GetRelHumFromHumRatio(t, w, p) * 100,
        )

    def rh(t, percent):
        return state(t, psy.GetHumRatioFromRelHum(t, percent / 100, p))

    r = rh(cfg["room_c"], cfg["room_rh_pct"])
    f = rh(cfg["treated_c"], cfg["treated_rh_pct"])
    a = state(cfg["outdoor_c"], psy.GetHumRatioFromTWetBulb(cfg["outdoor_c"], cfg["outdoor_wb_c"], p))
    require(
        a["enthalpy"] >= r["enthalpy"] >= f["enthalpy"] and r["w"] >= f["w"],
        "仅处理独立新风降焓除湿工况",
    )
    return r, f, a


def h10_settings(ctx):
    require(
        ctx["source"] == H10
        and ctx["sha256"] == H10_SHA
        and ctx.get("crosscheck")
        and ctx["master_sha256"] == fingerprint(case("master.json")),
        "只在示例项目登记版复用历史条件",
    )
    c = case("H09/核验/房间逐时与分区试算.json")
    room = c["states"]["室内"]
    oa = c["states"]["室外"]
    fa = c["states"]["新风送入"]
    byid = {v["id"]: v for v in c["rooms"].values() if v.get("zone")}
    ids = set()
    for z in ctx["master"]["zones"]:
        for r in z["rooms"]:
            rec = byid[r["id"]]
            ids.add(r["id"])
            require(
                rec["zone"] == z["id"]
                and rec["profile"] == r["hourly_kw"]
                and rec["flow"] == r["flow_m3h"]
                and rec["outdoor"] == r["fresh_m3h"],
                "历史房间条件不同版",
            )
    require(ids == set(byid), "房间集合不同版")
    records = case("H09/核验/直管路径与分支校核.json")["ducts"]
    inputs = {(x["temperature_c"], x["pressure_pa"], x["rh_pct"], x["roughness_mm"]) for x in records}
    require(len(inputs) == 1, "历史直管条件不唯一")
    t, p, pct, rough = next(iter(inputs))
    require(p == c["coefficients"]["pressure"] and oa["t"] == 34.2, "工况不匹配")
    climate = dict(
        basis_id="H09-室内外与试验点",
        pressure_pa=p,
        room_c=room["t"],
        room_rh_pct=100 * room["rh"],
        outdoor_c=oa["t"],
        outdoor_wb_c=27.8,
        treated_c=fa["t"],
        treated_rh_pct=fa["rh"] * 100,
        fcu_supply_c=t,
        return_face_ms=1.5,
        sensible_kw={k: v["sensible"] for k, v in byid.items()},
        latent_kw={k: v["latent"] for k, v in byid.items()},
    )
    return dict(
        water_velocity_screen_ms=1.0,
        air=dict(
            basis_id="H09-沿用直管工况", temperature_c=t, pressure_pa=p, rh_pct=pct, roughness_mm=rough
        ),
        coolant=dict(
            basis_id="H10-试算水温差", density_kg_m3=1000, specific_heat_kj_kgk=4.186, delta_k=5
        ),
        climate=climate,
    )


def scenario(ctx, cfg):
    from psychrolib import GetSatHumRatio

    r, f, a = conditions(cfg)
    p = cfg["pressure_pa"]
    mass = 1 / (3600 * r["volume"])
    cs = mass * (1.006 + 1.86 * r["w"])
    scredit = mass * (1.006 + 1.86 * f["w"]) * (r["t"] - f["t"])
    latent_unit = 2501 + 1.86 * r["t"]
    lcredit = mass * (r["w"] - f["w"]) * latent_unit
    require(abs(scredit + lcredit - mass * (r["enthalpy"] - f["enthalpy"])) < 1e-8, "显潜热拆分不守恒")
    rooms = [v for z in ctx["master"]["zones"] for v in z["rooms"]]
    ids = {v["id"] for v in rooms}
    for k in ("sensible_kw", "latent_kw"):
        require(type(cfg[k]) is dict and cfg[k].keys() == ids, "显热、潜热必须按同一组稳定房号齐全给出")
        for v in cfg[k].values():
            number(v, k, 0, 1e6, True)
    ts = cfg["fcu_supply_c"]
    ws = GetSatHumRatio(ts, p)
    items = {}
    zones = {}
    for z in ctx["master"]["zones"]:
        zone = z["id"]
        room_ids = []
        for room in z["rooms"]:
            i = room["id"]
            room_ids.append(i)
            require("fresh_m3h" in room, "缺独立新风，不能计算工况")
            fa = room["fresh_m3h"]
            flow = room["flow_m3h"]
            sens = cfg["sensible_kw"][i]
            lat = cfg["latent_kw"][i]
            qs = sens - fa * scredit
            ql = lat - fa * lcredit
            need = qs / (cs * (r["t"] - ts))
            supply = r["t"] - qs / (cs * flow)
            humidity = r["w"] - ql / (mass * flow * latent_unit)
            margin = flow * cs * (r["t"] - ts) - qs
            items[i] = dict(
                room=i,
                zone=zone,
                circulation_m3h=flow,
                fresh_m3h=fa,
                sensible_kw=sens,
                latent_kw=lat,
                net_sensible_kw=round(qs, 6),
                net_latent_kw=round(ql, 6),
                sensible_target_m3h=round(max(0, need), 3),
                supply_temp_candidate_c=round(supply, 4),
                sensible_margin_kw=round(margin, 6),
                target_max_w_gkg=round(humidity * 1000, 5),
                supply_saturation_w_gkg=round(ws * 1000, 5),
                humidity_review=humidity < ws,
                negative_residual=qs < 0 or ql < 0,
                trial_return_net_m2=round(flow / 3600 / cfg["return_face_ms"], 5),
                return_unconfirmed=True,
            )
        spread = [items[i]["supply_temp_candidate_c"] for i in room_ids]
        zones[zone] = dict(
            min_required_supply_c=min(spread),
            max_required_supply_c=max(spread),
            spread_k=round(max(spread) - min(spread), 4),
            sensible_short=[i for i in room_ids if items[i]["sensible_margin_kw"] < 0],
            moisture_review=[i for i in room_ids if items[i]["humidity_review"]],
            common_control_review=len(room_ids) > 1,
        )
    q = ctx["summary"]["fresh_m3h"]
    room_peak = ctx["summary"]["peak_room_kw"]
    coil = q * mass * (a["enthalpy"] - f["enthalpy"])
    credit = q * mass * (r["enthalpy"] - f["enthalpy"])
    outdoor = q * mass * (a["enthalpy"] - r["enthalpy"])
    require(abs(coil - credit - outdoor) < 1e-8, "新风负荷重复")
    total = room_peak + outdoor if room_peak is not None else None
    net = room_peak - credit if room_peak is not None else None
    result = dict(
        basis_id=cfg["basis_id"],
        conditions=dict(
            room=r,
            treated=f,
            outdoor=a,
            pressure_pa=p,
            fcu_supply_c=ts,
            return_face_ms=cfg["return_face_ms"],
        ),
        rooms=items,
        zones=zones,
        room_peak_kw=room_peak,
        fresh_m3h=q,
        outdoor_to_room_kw=outdoor,
        oa_coil_kw=coil,
        room_credit_kw=credit,
        fcu_at_room_peak_kw=net,
        combined_at_room_peak_kw=total,
        room_dewpoint_c=r["dp"],
        room_peak_boundary_only=True,
        warning="室内体积口径；定点独立新风同时全开比较，非逐时天气。显潜热峰值不相加替代同刻总冷量。送风温湿度需按厂家状态核实；净回流面积不代表已有流路。",
    )
    return result
