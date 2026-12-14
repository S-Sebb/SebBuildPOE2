"""Focused regression tests for Batch 1A MAA Sword audit fixes."""

from __future__ import annotations

import dataclasses
import json
import re
import xml.etree.ElementTree as ET

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.maa_sword import builder, items_v4
from sebbuild_poe2.maa_sword import engine as v4
from sebbuild_poe2.maa_sword import items as v3items

STAGE_FILES: list[tuple[int, str, str | None]] = [
    (1, "Master_at_Arms_Sword_Act_1.build", None),
    (2, "Master_at_Arms_Sword_Act_2.build", None),
    (3, "Master_at_Arms_Sword_Act_3.build", None),
    (4, "Master_at_Arms_Sword_Act_4.build", None),
    (5, "Master_at_Arms_Sword_Act_5.build", None),
    (6, "Master_at_Arms_Sword_Act_6.build", None),
    (7, "Master_at_Arms_Sword_Early_Endgame.build", "early"),
    (8, "Master_at_Arms_Sword_Mid_Endgame.build", "mid"),
    (9, "Master_at_Arms_Sword_Late_Endgame.build", "late"),
    (10, "Master_at_Arms_Sword_Chase.build", "chase"),
]

STAGE_CHAR_LV = {1: 16, 2: 28, 3: 44, 4: 54, 5: 60, 6: 65, 7: 75, 8: 85, 9: 92, 10: 96}


def _make_maa_blueprints():
    bps = v4.get_v3_blueprints()
    maa_v6 = next(b for b in bps if b.key == "master_at_arms_blood_sand_sword")
    maa_v7 = dataclasses.replace(
        maa_v6,
        asc_nodes=["34463", "50042", "8478", "32805", "45394", "30726", "1276", "57008", "27144", "34566", "49874"],
        lucky_phys=False,
        use_malice_impale=True,
        use_her_decl=False,
        v7_maa_supports=True,
        boss_all_ws2=True,
        cc2_dist_m=1.25,
        chase_use_atalui=False,
        karui_lesson="kaom",
    )
    maa_em = dataclasses.replace(maa_v7, v7_maa_supports=False)
    return maa_em, maa_v7


def _reconstruct_stage_passives(doc: dict) -> tuple[list[str], list[str], dict[str, str]]:
    id2nid = {v["id"]: str(k) for k, v in builder.RAW_NODES.items() if str(k).isdigit() and "id" in v}
    asc_set = set(builder.ASC_STAGES[8])
    shared: list[str] = []
    ws1: list[str] = []
    ws2: list[str] = []
    tplan: dict[str, str] = {}
    for p in doc["passives"]:
        nid = id2nid[p["id"]]
        if nid in asc_set:
            continue
        ws = p.get("weapon_set")
        if ws == 1:
            ws1.append(nid)
        elif ws == 2:
            ws2.append(nid)
        else:
            shared.append(nid)
        at = p.get("additional_text", "")
        if "力量" in at:
            tplan[nid] = "str"
        elif "敏捷" in at:
            tplan[nid] = "dex"
        elif "智慧" in at:
            tplan[nid] = "int"
    return sorted(shared + ws1, key=int), sorted(shared + ws2, key=int), tplan


def test_hinekoras_sight_single_all_attributes():
    for tier in ("late", "chase"):
        hs = v3items.make_hinekoras_sight(tier, "Burning Strikes")
        assert "+6 to all Attributes" not in hs.unique_lines
        assert "+6 to all Attributes" not in hs.all_explicit_lines()
        assert hs.computed_global["str"] == 6.0
        assert hs.computed_global["dex"] == 6.0
        assert hs.computed_global["int"] == 6.0

    # Check exported Mid/Late/Chase .build files and PoB2 XML have no duplicate +6 all Attributes on Hinekora's Sight
    for fn in (
        "Master_at_Arms_Sword_Mid_Endgame.build",
        "Master_at_Arms_Sword_Late_Endgame.build",
        "Master_at_Arms_Sword_Chase.build",
    ):
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text())
        amulet = next(s for s in doc["inventory_slots"] if s["inventory_id"] == "Amulet1")
        assert amulet.get("unique_name") == "Hinekora's Sight"
        assert amulet["additional_text"].count("+6 點全部能力值") == 1, f"Duplicate +6 all attr in {fn}"

    root = ET.fromstring((P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml").read_text())
    hinekora_items = [el.text or "" for el in root.findall("./Items/Item") if "Hinekora's Sight" in (el.text or "")]
    assert len(hinekora_items) == 3  # Mid, Late, Chase
    for txt in hinekora_items:
        assert txt.count("+6 to all Attributes") == 1, f"Duplicate +6 to all Attributes in PoB2 XML:\n{txt}"


def test_all_10_maa_stages_attribute_budgets_and_no_self_equipping():
    for snum, fn, tier in STAGE_FILES:
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text())
        set1, set2, tplan = _reconstruct_stage_passives(doc)
        clv = STAGE_CHAR_LV[snum]
        sbar = builder.stage_skill_bar(snum)
        gs, gd, gi = builder.calc_global_support_reqs(sbar)
        ps, pd, pi = builder.calc_per_skill_support_reqs(sbar, clv, snum)

        if tier is not None:
            its = items_v4.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)
            agg = v3items.aggregate_v3_loadout(its, weapon_attr_red_pct=20.0)
            g = agg["global"]
            g_s, g_d, g_i = float(g.get("str", 0.0)), float(g.get("dex", 0.0)), float(g.get("int", 0.0))
            req_s = max(agg["req_str"], gs, ps)
            req_d = max(agg["req_dex"], gd, pd)
            req_i = max(agg["req_int"], gi, pi)
            # Cloak of Flame requires 37 Int across Early/Mid/Late/Chase
            assert agg["req_int"] >= 37
            builder.assert_gear_attrs_legal(snum, its, set1, tplan, 20.0, f"{fn} Set I")
            builder.assert_gear_attrs_legal(snum, its, set2, tplan, 20.0, f"{fn} Set II")
        else:
            g_s = g_d = g_i = 0.0
            req_s, req_d, req_i = max(gs, ps), max(gd, pd), max(gi, pi)

        _, s1, d1, i1 = builder.eval_stage_attrs(set1, tplan, g_s, g_d, g_i)
        _, s2, d2, i2 = builder.eval_stage_attrs(set2, tplan, g_s, g_d, g_i)
        assert s1 >= req_s and d1 >= req_d and i1 >= req_i, (
            f"{fn} Set I attr shortfall: {s1}/{d1}/{i1} < {req_s}/{req_d}/{req_i}"
        )
        assert s2 >= req_s and d2 >= req_d and i2 >= req_i, (
            f"{fn} Set II attr shortfall: {s2}/{d2}/{i2} < {req_s}/{req_d}/{req_i}"
        )


def test_empowered_sandblast_tireless_rage_and_ruin_metadata():
    v4_all = json.loads(P.MAA_RESULTS_JSON.read_text())
    maa_em, maa_v7 = _make_maa_blueprints()

    results = {}
    for tier, bp in (("early", maa_em), ("mid", maa_em), ("late", maa_v7), ("chase", maa_v7)):
        raw = v4_all[tier]
        its = items_v4.build_maa_tier_items(tier, use_cloak=True, use_soul_tether=False)
        results[tier] = v4.simulate_v3_build_tier(
            bp,
            tier,
            fixed_alloc_nodes=raw["alloc_nodes"],
            travel_allocs_override=None,
            ws2_nodes_override=raw["weapon_set_2_nodes"],
            ws1_nodes_override=raw["weapon_set_1_nodes"],
            items_override=its,
        )

    # 1. Empowered Sandblast consistency (empowered hit damage AND phys > unempowered; used when empowered)
    for tier in ("early", "mid", "late", "chase"):
        ed = results[tier]["offense"]["exp"]["emp_diag"]
        assert ed["sb_one_emp_tot"] > ed["sb_one_unemp_tot"] * 1.20
        assert ed["sb_one_emp_phys"] > ed["sb_one_unemp_phys"] * 1.05
    assert results["late"]["offense"]["exp"]["emp_diag"]["sb_emp_avg"] > 0.40
    assert results["chase"]["offense"]["exp"]["emp_diag"]["sb_emp_avg"] > 0.40

    # 2. Tireless 25% charge retention (off in Early w/ Efficiency II; 25% in Mid/Late/Chase)
    ed_early = results["early"]["offense"]["exp"]["emp_diag"]
    assert ed_early["has_tireless"] is False
    assert ed_early["tireless_p_keep"] == 0.0
    assert ed_early["ss_emp_avg"] == 0.0

    for tier in ("mid", "late", "chase"):
        ed = results[tier]["offense"]["exp"]["emp_diag"]
        assert ed["has_tireless"] is True
        assert ed["tireless_p_keep"] == 0.25
        # With 2 base charges and 25% retention, spillover into 3rd (Cyclone) & 4th (Sand Scour) attacks is strictly positive
        assert ed["cyc_emp_avg"] > 0.35
        assert ed["ss_emp_avg"] > 0.10

    # 3. Rage generation parses node 60068 (+1) + Ruby jewel (+1) = 2/hit (and 7/hit on Cyclone w/ Rage III)
    for tier, exp_max_rage in (("early", 32), ("mid", 37), ("late", 37), ("chase", 39)):
        off = results[tier]["offense"]
        assert off["max_rage"] == exp_max_rage
        assert off["rage_on_melee_hit"] == 2.0
        assert off["cyc_rage_on_hit"] == 7.0

    # Verify removing node 60068 drops rage_on_melee_hit from 2.0 to 1.0 (not hardcoded!)
    raw_late = v4_all["late"]
    assert "60068" in raw_late["alloc_nodes"]
    nodes_no_60068 = [n for n in raw_late["alloc_nodes"] if n != "60068"]
    its_late = items_v4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    res_no_60068 = v4.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=nodes_no_60068,
        travel_allocs_override=None,
        ws2_nodes_override=raw_late["weapon_set_2_nodes"],
        ws1_nodes_override=raw_late["weapon_set_1_nodes"],
        items_override=its_late,
    )
    assert res_no_60068["offense"]["rage_on_melee_hit"] == 1.0
    assert res_no_60068["offense"]["cyc_rage_on_hit"] == 6.0

    # 4. Rending Dash Set I Ruin metadata does NOT claim Melee Splash
    for tier in ("early", "mid", "late", "chase"):
        mm_txt = results[tier]["asc_choices"]["Manifold Master (50042)"]
        assert "Melee Splash" not in mm_txt
        assert "32805" in mm_txt and "Glory" in mm_txt


def test_zh_tw_tooltips_and_berserk_max_rage():
    # Act 1 Bloodied Blade uses 按住 (hold), ZERO 短按 anywhere in any stage
    act1 = json.loads((P.MAA_STAGES_DIR / "Master_at_Arms_Sword_Act_1.build").read_text())
    assert "按住浴血之刃" in act1["description"]
    bb = next(sk for sk in act1["skills"] if "BloodiedBlade" in sk["id"])
    assert "按住" in bb["additional_text"]

    for _, fn, _ in STAGE_FILES:
        raw = (P.MAA_STAGES_DIR / fn).read_text()
        doc = json.loads(raw)
        assert "短按" not in raw, f"Stale 短按 wording in {fn}"
        assert "擴散" not in raw, f"False Ruin splash claim in {fn}"

        # War Banner calls attack speed 提高 (increased), never 更多 (more)
        for sk in doc["skills"]:
            if "WarBanner" in sk["id"]:
                txt = sk["additional_text"]
                assert "更多攻擊傷害" in txt, f"War Banner missing 更多攻擊傷害 in {fn}: {txt}"
                assert "提高 25% 攻擊速度" in txt, f"War Banner attack speed must be 提高 in {fn}: {txt}"
                assert "更多攻擊傷害與攻擊速度" not in txt, f"War Banner conflates more AS in {fn}: {txt}"

        # Zero English leakage across ALL visible tooltips (description, skills, passives, gear)
        for field in (
            [doc["description"]]
            + [s["additional_text"] for s in doc["skills"]]
            + [p["additional_text"] for p in doc["passives"] if "additional_text" in p]
            + [g["additional_text"] for g in doc["inventory_slots"]]
        ):
            plain = re.sub(r"<[^>]+>", "", field)
            leaked = [w for w in re.findall(r"[A-Za-z]+", plain) if w not in ("I", "II", "III")]
            assert not leaked, f"English leakage in {fn}: {leaked}"

    # Berserk tooltips reflect real max Rage: 37 in Mid/Late, 39 in Chase (never stale 35)
    for fn, expected_rage in (
        ("Master_at_Arms_Sword_Mid_Endgame.build", 37),
        ("Master_at_Arms_Sword_Late_Endgame.build", 37),
        ("Master_at_Arms_Sword_Chase.build", 39),
    ):
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text())
        berserk = next(sk for sk in doc["skills"] if "Berserk" in sk["id"])
        assert f"{expected_rage} 層盛怒" in berserk["additional_text"], (
            f"{fn} Berserk tooltip should report {expected_rage} max Rage: {berserk['additional_text']}"
        )
        assert "35 層盛怒" not in berserk["additional_text"]
