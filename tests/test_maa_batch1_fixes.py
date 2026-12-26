"""Focused regression tests for Batch 1A MAA Sword audit fixes."""

from __future__ import annotations

import dataclasses
import json
import math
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

    # Check exported .build files that equip Hinekora's Sight and PoB2 XML have no duplicate +6 all Attributes
    hinekora_stages = 0
    for fn in (
        "Master_at_Arms_Sword_Early_Endgame.build",
        "Master_at_Arms_Sword_Mid_Endgame.build",
        "Master_at_Arms_Sword_Late_Endgame.build",
        "Master_at_Arms_Sword_Chase.build",
    ):
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text())
        amulet = next(s for s in doc["inventory_slots"] if s["inventory_id"] == "Amulet1")
        if amulet.get("unique_name") == "Hinekora's Sight":
            hinekora_stages += 1
            if fn in ("Master_at_Arms_Sword_Late_Endgame.build", "Master_at_Arms_Sword_Chase.build"):
                assert amulet["additional_text"].count("+6 點全部能力值") == 1, f"Duplicate +6 all attr in {fn}"
            else:
                assert amulet["additional_text"].count("+6 點全部能力值") <= 1, f"Duplicate +6 all attr in {fn}"
    assert hinekora_stages >= 1, f"Expected Hinekora's Sight on at least Late, got {hinekora_stages}"

    root = ET.fromstring((P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml").read_text())
    hinekora_items = [el.text or "" for el in root.findall("./Items/Item") if "Hinekora's Sight" in (el.text or "")]
    assert len(hinekora_items) == hinekora_stages
    for txt in hinekora_items:
        assert txt.count("+6 to all Attributes") == 1, f"Duplicate +6 to all Attributes in PoB2 XML:\n{txt}"


def test_all_10_maa_stages_attribute_budgets_and_no_self_equipping():
    v4_all = json.loads(P.MAA_RESULTS_JSON.read_text())
    for snum, fn, tier in STAGE_FILES:
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text())
        set1, set2, tplan = _reconstruct_stage_passives(doc)
        clv = STAGE_CHAR_LV[snum]
        end_r = v4_all[tier] if tier is not None else None
        sbar = builder.stage_skill_bar(snum, end_r)
        gs, gd, gi = builder.calc_global_support_reqs(sbar)
        ps, pd, pi = builder.calc_per_skill_support_reqs(sbar, clv, snum)

        if tier is not None and end_r is not None:
            j_load, j_disc = builder._deserialize_stage_jewels(end_r)
            j_anoint = builder._saved_stage_anoint(end_r, j_load)
            its = builder._rebuild_tier_items_from_raw(tier, end_r, anoint_name=j_anoint)
            equip_its = [it for it in its if not it.slot.startswith("Jewel")] if j_load is not None else its
            agg = v3items.aggregate_v3_loadout(equip_its, weapon_attr_red_pct=20.0)
            g = agg["global"]
            g_s, g_d, g_i = float(g.get("str", 0.0)), float(g.get("dex", 0.0)), float(g.get("int", 0.0))
            req_s = max(agg["req_str"], gs, ps)
            req_d = max(agg["req_dex"], gd, pd)
            req_i = max(agg["req_int"], gi, pi)
            # Cloak of Flame requires 37 Int; non-Cloak-of-Flame body armour (e.g. Lightning Coil) still requires >= 20 Int for gems
            if (end_r.get("gear_spec") or {}).get("body_mode") == "cloak_of_flame":
                assert agg["req_int"] >= 37
            else:
                assert req_i >= 20
            builder.assert_gear_attrs_legal(
                snum,
                its,
                set1,
                tplan,
                20.0,
                f"{fn} Set I",
                jewel_loadout=j_load,
                disconnected_nodes=j_disc or None,
                amulet_anoint=j_anoint,
            )
            builder.assert_gear_attrs_legal(
                snum,
                its,
                set2,
                tplan,
                20.0,
                f"{fn} Set II",
                jewel_loadout=j_load,
                disconnected_nodes=j_disc or None,
                amulet_anoint=j_anoint,
            )
            _, s1, d1, i1 = builder.eval_stage_attrs(
                set1,
                tplan,
                g_s,
                g_d,
                g_i,
                jewel_loadout=j_load,
                disconnected_nodes=j_disc or None,
                amulet_anoint=j_anoint,
            )
            _, s2, d2, i2 = builder.eval_stage_attrs(
                set2,
                tplan,
                g_s,
                g_d,
                g_i,
                jewel_loadout=j_load,
                disconnected_nodes=j_disc or None,
                amulet_anoint=j_anoint,
            )
        else:
            from sebbuild_poe2.maa_sword import campaign_opt as CO

            act_meta = (v4_all.get("campaign_stages") or {}).get("acts", {}).get(f"act_{snum}")
            if act_meta and act_meta.get("weapon_base") and act_meta.get("gear_profile"):
                c_its = CO.build_campaign_gear_set(snum, str(act_meta["weapon_base"]), str(act_meta["gear_profile"]))
                c_agg = v3items.aggregate_v3_loadout(c_its, weapon_attr_red_pct=20.0 if snum >= 2 else 0.0)
                cg = c_agg["global"]
                g_s, g_d, g_i = float(cg.get("str", 0.0)), float(cg.get("dex", 0.0)), float(cg.get("int", 0.0))
                req_s = max(int(c_agg["req_str"]), gs, ps)
                req_d = max(int(c_agg["req_dex"]), gd, pd)
                req_i = max(int(c_agg["req_int"]), gi, pi)
                builder.assert_gear_attrs_legal(snum, c_its, set1, tplan, 20.0 if snum >= 2 else 0.0, f"{fn} Set I")
                builder.assert_gear_attrs_legal(snum, c_its, set2, tplan, 20.0 if snum >= 2 else 0.0, f"{fn} Set II")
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
            relax_attributes=True,
        )

    # 1. Empowered Sandblast consistency (empowered hit damage AND phys > unempowered; used when empowered)
    for tier in ("early", "mid", "late", "chase"):
        ed = results[tier]["offense"]["exp"]["emp_diag"]
        assert ed["sb_one_emp_tot"] > ed["sb_one_unemp_tot"] * 1.12
        assert ed["sb_one_emp_phys"] > ed["sb_one_unemp_phys"] * 1.02
    # PoE2 1.0 exact attack/cast timings (incl. Skill Speed scaling on ICry/Mark/WB/Sandblast, P1-7)
    # shift Sandblast phase alignment vs Infernal Cry CD (~0.10+ on Late; strictly > 0 on Chase when WC consumes most ICry charges)
    assert results["late"]["offense"]["exp"]["emp_diag"]["sb_emp_avg"] > 0.10
    assert results["chase"]["offense"]["exp"]["emp_diag"]["sb_emp_avg"] > 0.0

    # 2. Tireless 25% charge retention (off in Early w/ Efficiency II; 25% in Mid/Late/Chase)
    ed_early = results["early"]["offense"]["exp"]["emp_diag"]
    assert ed_early["has_tireless"] is False
    assert ed_early["tireless_p_keep"] == 0.0
    # Strict Weapon-Set Mastery Isolation (`Master_at_Arms.txt:49`):
    # `_make_maa_blueprints()` has Malice (`8478`) on Set II and Ruin (`32805`) on Set I.
    # Set I Ruin MUST NOT leak +1 Warcry empowerment to Set II Infernal Cry (`ss_emp_avg == 0.0`)!
    assert ed_early["ss_emp_avg"] == 0.0
    assert results["early"]["duelist_mechanics"]["ruin_extra_empowered_attacks"] == 0
    raw_early = v4_all["early"]
    # Moving Ruin (`32805`) onto Set II (removing Malice `8478`) DOES grant +1 Empowered Attack -> Sand Scour spillover > 0.
    bp_early_ws2_ruin = dataclasses.replace(
        maa_em,
        asc_nodes=[n for n in maa_em.asc_nodes if n != "8478"],
        use_malice_impale=False,
    )
    res_early_ws2_ruin = v4.simulate_v3_build_tier(
        bp_early_ws2_ruin,
        "early",
        fixed_alloc_nodes=raw_early["alloc_nodes"],
        travel_allocs_override=None,
        ws2_nodes_override=raw_early["weapon_set_2_nodes"],
        ws1_nodes_override=raw_early["weapon_set_1_nodes"],
        items_override=items_v4.build_maa_tier_items("early", use_cloak=True, use_soul_tether=False),
        relax_attributes=True,
    )
    assert res_early_ws2_ruin["duelist_mechanics"]["ruin_extra_empowered_attacks"] == 1
    assert res_early_ws2_ruin["offense"]["exp"]["emp_diag"]["ss_emp_avg"] > 0.0

    for tier in ("mid", "late", "chase"):
        ed = results[tier]["offense"]["exp"]["emp_diag"]
        assert ed["has_tireless"] is True
        assert ed["tireless_p_keep"] == 0.25
        # With 2 base charges and 25% retention, spillover into 3rd (Cyclone) & 4th (Sand Scour) attacks is strictly positive
        assert ed["cyc_emp_avg"] > 0.20
        assert ed["ss_emp_avg"] > 0.05

    # 3. Rage generation parses legacy Ruby jewel (+1) + passive tree Rage-on-hit (e.g. Invigorating Hate 28408),
    # and adding node 60068 (+1 Rage on Melee Hit) strictly increases it by +1/hit (and +1/hit on Cyclone w/ Rage III).
    # Ordinary 20Q Berserk gives +10% Rage effect ONLY (NO +5 max Rage — that is Gemling alt quality!).
    for tier in ("early", "mid", "late", "chase"):
        off = results[tier]["offense"]
        alloc_t = list(v4_all[tier]["alloc_nodes"])
        st_t, _ = v4.parse_v3_passive_stats(alloc_t, v4.RAW_NODES)
        exp_on_hit = 1.0 + float(st_t.get("rage_on_melee_hit", 0.0))
        assert off["max_rage"] >= 30
        assert off["rage_on_melee_hit"] == exp_on_hit
        assert off["cyc_rage_on_hit"] == exp_on_hit + 5.0

    # Verify allocating node 60068 (+1 Rage on Melee Hit) raises rage_on_melee_hit and cyc_rage_on_hit by +1.0
    raw_late = v4_all["late"]
    assert "60068" not in raw_late["alloc_nodes"]
    base_late_rage = results["late"]["offense"]["rage_on_melee_hit"]
    base_late_cyc_rage = results["late"]["offense"]["cyc_rage_on_hit"]
    nodes_with_60068 = list(raw_late["alloc_nodes"]) + ["60068"]
    its_late = items_v4.build_maa_tier_items("late", use_cloak=True, use_soul_tether=False)
    res_with_60068 = v4.simulate_v3_build_tier(
        maa_v7,
        "late",
        fixed_alloc_nodes=nodes_with_60068,
        travel_allocs_override=None,
        ws2_nodes_override=raw_late["weapon_set_2_nodes"],
        ws1_nodes_override=raw_late["weapon_set_1_nodes"],
        items_override=its_late,
        _allow_disconnected_probe=True,
        relax_attributes=True,
    )
    assert res_with_60068["offense"]["rage_on_melee_hit"] == base_late_rage + 1.0
    assert res_with_60068["offense"]["cyc_rage_on_hit"] == base_late_cyc_rage + 1.0

    # 4. Rending Dash Set I Ruin metadata does NOT claim Melee Splash
    for tier in ("early", "mid", "late", "chase"):
        mm_txt = results[tier]["asc_choices"]["Manifold Master (50042)"]
        assert "Melee Splash" not in mm_txt
        assert "32805" in mm_txt and "Glory" in mm_txt


def test_zh_tw_tooltips_and_berserk_max_rage():
    # Every stage that equips Bloodied Blade uses 按住 (hold) in its skill tooltip, ZERO 短按 anywhere in any stage
    bb_checked = 0
    for _, fn, _ in STAGE_FILES:
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text())
        for sk in doc["skills"]:
            if "BloodiedBlade" in sk["id"]:
                assert "按住" in sk["additional_text"], f"{fn} BloodiedBlade missing 按住"
                bb_checked += 1
    assert bb_checked >= 2, f"Expected BloodiedBlade across campaign+endgame stages, checked {bb_checked}"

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

    # Berserk tooltips reflect exact real per-stage max Rage from maa_sword_results.json on every stage equipping Berserk!
    v4_all = json.loads(P.MAA_RESULTS_JSON.read_text())
    berserk_checked = 0
    for fn, tier_k in (
        ("Master_at_Arms_Sword_Early_Endgame.build", "early"),
        ("Master_at_Arms_Sword_Mid_Endgame.build", "mid"),
        ("Master_at_Arms_Sword_Late_Endgame.build", "late"),
        ("Master_at_Arms_Sword_Chase.build", "chase"),
    ):
        expected_rage = int(v4_all[tier_k]["offense"]["max_rage"])
        doc = json.loads((P.MAA_STAGES_DIR / fn).read_text())
        berserk = next((sk for sk in doc["skills"] if "Berserk" in sk["id"]), None)
        if berserk is not None:
            berserk_checked += 1
            assert f"{expected_rage} 層盛怒" in berserk["additional_text"], (
                f"{fn} Berserk tooltip should report {expected_rage} max Rage: {berserk['additional_text']}"
            )
    assert berserk_checked >= 1


def test_correlated_impale_queue_preserves_cast_level_empowerment():
    # Scenario 1: 1 existing Impale stack (300) + a 2-hit Cyclone cast at p_emp = 0.4375 (q_unemp = 0.5625)
    # produced via 2 prior Tireless (p_keep=0.25) casts from 2 Infernal Cry charges (1 - 0.75^2 = 0.4375).
    # In the empowered branch (0.4375), neither hit extracts and both push 60; in the unempowered branch (0.5625),
    # Hit 1 consumes the entire 300 stack and Hit 2 finds an empty queue -> expected total extracted = 0.5625.
    jt = v4.JointTirelessImpaleTracker(p_mit_imp=1.0, max_emp_charges=2, p_tireless_keep=0.25, max_stacks=20.0)
    jt.reset_charges(2)
    jt.start_cast(jt.SLOT_WC, 1.0)
    assert jt.process_hit(jt.SLOT_WC, 1.0, 1000.0, can_push_emp=True) == 0.0  # strength = 300.0, weight = 1.0
    jt.finish_cast(jt.SLOT_WC)
    # Second empowered cast (no Impale push) leaves P(charges > 0) = 0.4375
    jt.start_cast(jt.SLOT_BB, 1.0)
    jt.finish_cast(jt.SLOT_BB)

    p_cyc = jt.start_cast(jt.SLOT_CYC, 1.0)
    assert math.isclose(p_cyc, 0.4375, rel_tol=1e-12)
    dmg_hit1 = jt.process_hit(jt.SLOT_CYC, 1.0, 200.0, can_push_emp=True)
    dmg_hit2 = jt.process_hit(jt.SLOT_CYC, 1.0, 200.0, can_push_emp=True)
    jt.finish_cast(jt.SLOT_CYC)

    assert math.isclose(dmg_hit1, 0.5625 * 300.0, rel_tol=1e-12)
    assert math.isclose(dmg_hit2, 0.0, abs_tol=1e-12)
    assert math.isclose(jt.extracted_total, 0.5625, rel_tol=1e-12)

    # A subsequent deterministic unempowered cast only finds stack 1 (300) in the empowered cast-2 branch
    # (prob 0.4375) and an empty queue in the unempowered cast-2 branch (prob 0.5625), yielding exact joint
    # damage 0.4375 * 300.0 = 131.25 and leaving 0.4375 * 2 = 0.875 remaining weight.
    jt.reset_charges(0)
    jt.start_cast(jt.SLOT_SS, 1.0)
    dmg_next = jt.process_hit(jt.SLOT_SS, 1.0, 0.0, can_push_emp=False)
    jt.finish_cast(jt.SLOT_SS)
    assert math.isclose(dmg_next, 131.25, rel_tol=1e-12)
    assert math.isclose(jt.total_weight(), 0.875, rel_tol=1e-12)

    # Scenario 2: 2 existing stacks (300 and 200) + a 2-hit cast at p_emp = 0.4375 extracts 0.5625 of each (1.125 total).
    jt2 = v4.JointTirelessImpaleTracker(p_mit_imp=1.0, max_emp_charges=2, p_tireless_keep=0.25, max_stacks=20.0)
    jt2.reset_charges(2)
    jt2.start_cast(jt2.SLOT_WC, 1.0)
    jt2.process_hit(jt2.SLOT_WC, 1.0, 1000.0, can_push_emp=True)  # 300
    jt2.process_hit(jt2.SLOT_WC, 1.0, 2000.0 / 3.0, can_push_emp=True)  # 200
    jt2.finish_cast(jt2.SLOT_WC)
    jt2.start_cast(jt2.SLOT_BB, 1.0)
    jt2.finish_cast(jt2.SLOT_BB)
    assert math.isclose(jt2.start_cast(jt2.SLOT_CYC, 1.0), 0.4375, rel_tol=1e-12)
    d1 = jt2.process_hit(jt2.SLOT_CYC, 1.0, 0.0, can_push_emp=False)
    d2 = jt2.process_hit(jt2.SLOT_CYC, 1.0, 0.0, can_push_emp=False)
    jt2.finish_cast(jt2.SLOT_CYC)
    assert math.isclose(d1, 0.5625 * 300.0, rel_tol=1e-12)
    assert math.isclose(d2, 0.5625 * 200.0, rel_tol=1e-12)
    assert math.isclose(jt2.extracted_total, 1.125, rel_tol=1e-12)
    assert math.isclose(jt2.total_weight(), 0.875, rel_tol=1e-12)


def test_sustain_leech_replay_uses_empowered_damage_and_probabilities():
    # 1. 40,000-capped PoE2 1.0 Leech (Lv82 93.16% leech resistance -> 1 - 0.9316 = 0.0684 factor)
    # must be evaluated separately for empowered vs unempowered BEFORE weighting.
    # Unempowered: (30000 tot, 30000 phys) -> uncapped phys = 30000.
    # Empowered:   (60000 tot, 36000 phys) -> capped at 40000 preserving 60% phys ratio -> capped phys = 24000.
    # True weighted rate at p_emp=0.5: (0.5*24000 + 0.5*30000) * 0.10 * 0.0684 = 184.68/s
    # (vs wrong pre-averaged hit (45000, 33000) -> 200.64/s!).
    rate = v4.eval_empowered_leech_rate(
        un_pair=(30000.0, 30000.0),
        emp_pair=(60000.0, 36000.0),
        scale=1.0,
        p_emp=0.5,
        leech_pct_val=10.0,
        leech_inc_mult=1.0,
    )
    assert math.isclose(rate, 270.0 * 0.684, rel_tol=1e-12)

    # 2. Verify run_wc_resource_sim propagates empowered damage pairs and Tireless/per-cast p_emp into realized leech.
    all_ev = [
        (0.0, "cost_icry", 100.0, False, 0),
        (0.2, "cost_wc", 100.0, False, 0),
        (0.5, "cost_bb", 100.0, False, 0),
        (0.6, "cyc_hit", 50.0, False, 0),
        (0.8, "ss_hit", 50.0, False, 0),
        (1.0, "cost_sb", 100.0, False, 0),
        (1.2, "sb_hit", 0.0, False, 0),
    ]
    cyc_recs = [{"t_cyc_start": 0.6, "wt": 0.2, "wc_burgeon_m": 1.0, "p_blood": 1.0, "icry_win": None}]
    base_prof = {
        "_all_events": all_ev,
        "_ev_buff_mults": [1.0] * len(all_ev),
        "_cycle_records": cyc_recs,
        "_tot_sched_t": 2.5,
        "_max_emp_charges": 2,
        "_p_tireless_keep": 0.25,
        "_wc_st_un": (1000.0, 1000.0),
        "_wc_st_emp": (2000.0, 1800.0),
        "_wc_sn_un": (1000.0, 1000.0),
        "_wc_sn_emp": (2000.0, 1800.0),
        "_cyc_one": (5000.0, 5000.0),
        "_cyc_one_emp": (15000.0, 12000.0),
        "_bw_one": (0.0, 0.0),
        "_bw_one_emp": (0.0, 0.0),
        "_ss_one": (5000.0, 5000.0),
        "_ss_one_emp": (15000.0, 12000.0),
        "_ss_disk_one": (0.0, 0.0),
        "_ss_disk_one_emp": (0.0, 0.0),
        "_bb_strike_one": (0.0, 0.0),
        "_bb_strike_one_emp": (0.0, 0.0),
        "_bb_expl_one": (0.0, 0.0),
        "_bb_expl_one_emp": (0.0, 0.0),
        "_sb_one": (5000.0, 5000.0),
        "_sb_one_emp": (20000.0, 16000.0),
        "_sb_casts": 1,
        "_first_sb_t": 1.0,
        "_icry_casts": 1,
        "_smark_casts": 0,
        "_p_blood_avg": 1.0,
        "_p_sand_avg": 1.0,
        "_zero_entry_p_blood_avg": 1.0,
        "_zero_entry_p_sand_avg": 1.0,
        "_sb_mark_stolen": 0.0,
        "_wc_mark_landed": 0.0,
    }
    rs_emp = v4.run_wc_resource_sim(
        base_prof,
        pool_max=3000.0,
        reg_ws1_s=0.0,
        reg_ws2_s=0.0,
        drain_s=200.0,
        leech_pct_val=10.0,
        leech_inc_mult=1.0,
        use_ws1_ruin=False,
        is_maa_early_real=False,
        cyc_spin_mps=4.0,
    )
    prof_unemp = dict(base_prof, _ev_emp_probs=[0.0] * len(all_ev))
    rs_unemp = v4.run_wc_resource_sim(
        prof_unemp,
        pool_max=3000.0,
        reg_ws1_s=0.0,
        reg_ws2_s=0.0,
        drain_s=200.0,
        leech_pct_val=10.0,
        leech_inc_mult=1.0,
        use_ws1_ruin=False,
        is_maa_early_real=False,
        cyc_spin_mps=4.0,
    )
    assert rs_emp["peak_inst_leech_s"] > rs_unemp["peak_inst_leech_s"]
    assert rs_emp["avg_eff_leech_s"] > rs_unemp["avg_eff_leech_s"]
