"""Focused unit tests for Batch 1B GPT 6.3 Astra audit fixes on Invoker Dagger."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import builder as bld
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10


def _clean_html(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).replace("&mdash;", "-").replace("—", "-").strip()


def _mod_matches_line(mod_str: str, line: str) -> bool:
    tmpl = _clean_html(mod_str)
    parts = re.split(r"\((\d+)-(\d+)\)", tmpl)
    regex = "^"
    ranges: list[tuple[int, int]] = []
    for i, p in enumerate(parts):
        if i % 3 == 0:
            regex += re.escape(p)
        elif i % 3 == 1:
            ranges.append((int(p), int(parts[i + 1])))
            regex += r"(\d+)"
    regex += "$"
    m = re.fullmatch(regex, line.strip())
    if not m:
        return False
    return all(lo <= int(val) <= hi for (lo, hi), val in zip(ranges, m.groups()))


def _load_invoker_xml():
    return ET.fromstring((P.INVOKER_POB_DIR / "invoker.xml").read_text())


def _v8_nested():
    return json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]


# ---------------------------------------------------------------------------
# 1. Attribute Budgets: Hinekora's Sight, Mid Str, Early Kamasan Tiara, All 10 Stages
# ---------------------------------------------------------------------------


def test_hinekora_never_double_counts_stellar_implicit_and_mid_str_is_legal():
    for tier in ("mid", "late", "chase"):
        its = v7it.build_v7_dagger_loadout(
            tier, body_mode="rare_garb", helm_mode="rare_tiara", use_hinekora=True, weapon_style="triple_ele"
        )
        hin = next(it for it in its if it.name == "Hinekora's Sight")
        # Stellar Amulet implicit is +6 to all Attributes ONCE (never double-counted to +12!)
        assert hin.computed_global.get("str", 0.0) == 6.0
        assert hin.computed_global.get("dex", 0.0) == 6.0
        assert hin.computed_global.get("int", 0.0) == 6.0

    # Invoker Mid must meet 40 Str even before Stellar Amulet's +6 implicit (7 base + 33 belt = 40 >= 40)
    mid_its = v7it.build_v7_dagger_loadout(
        "mid", body_mode="rare_garb", helm_mode="rare_tiara", use_hinekora=True, weapon_style="triple_ele"
    )
    mid_agg = dit.aggregate_dagger_loadout(mid_its)
    hin_mid = next(it for it in mid_its if it.name == "Hinekora's Sight")
    mid_str_with_hin = v10.BASE_STR + int(mid_agg["global"].get("str", 0.0))
    mid_str_no_hin = mid_str_with_hin - int(hin_mid.computed_global.get("str", 0.0))
    assert mid_str_no_hin >= 40, f"Mid pre-amulet Str shortfall: {mid_str_no_hin} < 40"
    assert mid_str_with_hin >= 46


def test_early_kamasan_tiara_and_all_10_stages_zero_self_equip_gaps():
    root = _load_invoker_xml()
    specs = root.find("Tree").findall("Spec")
    skillsets = root.find("Skills").findall("SkillSet")
    inv_te = {str(v): k for k, v in exp3.TRAVEL_EFFECT_ID.items()}

    v8 = _v8_nested()
    endgame_items = {}
    for st_i, tk in ((7, "early"), (8, "mid"), (9, "late"), (10, "chase")):
        cfg = v8[tk]
        vcfg = v7sim.V7_VARIANTS.get(cfg.get("variant", "v8_ele_honed"), v7sim.V7_VARIANTS["v8_ele_honed"])
        kw = bld._extract_endgame_stage_kwargs(cfg, tk, vcfg)
        endgame_items[st_i] = v7it.build_v7_dagger_loadout(
            tk,
            body_mode="rare_garb" if tk == "early" else vcfg["body_mode"],
            helm_mode="rare_tiara" if tk == "early" else vcfg["helm_mode"],
            use_hinekora=(kw["amulet_mode"] == "hinekora"),
            use_solar_amulet=kw["use_solar_amulet"],
            amulet_mode=kw["amulet_mode"],
            anoint_name=cfg.get("amulet_anoint", "Celestial Concoction"),
            weapon_style=kw["weapon_style"],
            weapon_base=kw["weapon_base"],
            oh_weapon_base=kw.get("oh_weapon_base"),
            gear_suffix_profile=kw["gear_suffix_profile"],
            rune_profile=kw["rune_profile"],
            mageblood_preset=kw["mageblood_preset"],
            use_weapon_set_2=kw["use_weapon_set_2"],
            special_variant=kw["special_variant"],
            special_variant_removed_affix_index=kw["special_variant_removed_affix_index"],
        )

    pack_cc = bld.resolve_pack_campaign_choices(v8["chase"])
    for stage in range(1, 11):
        sp = specs[stage - 1]
        sks = skillsets[stage - 1]
        char_lv = bld.STAGE_META[stage][2]

        # Reconstruct exact Str/Dex/Int from exported XML tree + Act 4 Tattoos + items
        ts = td = ti = 0
        for _, eff in re.findall(r"\{(\d+),(\d+)\}", sp.attrib.get("masteryEffects", "")):
            k = inv_te[eff]
            if k == "str":
                ts += 5
            elif k == "dex":
                td += 5
            else:
                ti += 5
        if stage >= 4:
            if pack_cc.tattoo_ngamahu == "str":
                ts += 5
            if pack_cc.tattoo_tawhoa == "dex":
                td += 5
            if pack_cc.tattoo_tasalio == "int":
                ti += 5
        nodes = [n for n in sp.attrib["nodes"].split(",") if n in v10.NODE_STATS]
        tot_s = v10.BASE_STR + ts + sum(int(v10.NODE_STATS[n].get("str", 0)) for n in nodes)
        tot_d = v10.BASE_DEX + td + sum(int(v10.NODE_STATS[n].get("dex", 0)) for n in nodes)
        tot_i = v10.BASE_INT + ti + sum(int(v10.NODE_STATS[n].get("int", 0)) for n in nodes)

        ilist = endgame_items.get(stage)
        if ilist is not None:
            agg = dit.aggregate_dagger_loadout(ilist)
            tot_s += int(agg["global"].get("str", 0.0))
            tot_d += int(agg["global"].get("dex", 0.0))
            tot_i += int(agg["global"].get("int", 0.0))

            # Explicit Early Kamasan Tiara pre-helm Int >= 107 check
            if stage == 7:
                helm = next(it for it in ilist if it.slot == "Helm1")
                assert helm.base_name == "Kamasan Tiara"
                pre_helm_int = tot_i - int(helm.computed_global.get("int", 0.0))
                assert pre_helm_int >= 107, f"Early Kamasan Tiara self-equipping gap: pre-helm Int {pre_helm_int} < 107"
        else:
            # Stages 1-6 equip stage-winning vendor/craft gear & accessories (verified 1-to-1 with builder)
            cmeta_all = v8.get("campaign_stage_meta") or {}
            _, camp_gear_map = bld.compute_campaign_stage_reqs_and_gear(cmeta_all)
            gs, gd, gi = camp_gear_map[stage]
            tot_s += gs
            tot_d += gd
            tot_i += gi
            cmeta_s = cmeta_all.get(str(stage)) or cmeta_all.get(stage)
            if cmeta_s and cmeta_s.get("dagger_base"):
                ilist, _ = dit.build_campaign_dagger_loadout(
                    stage,
                    dagger_base=cmeta_s["dagger_base"],
                    weapon_style=str(cmeta_s.get("weapon_style") or "ele"),
                    amulet_base=cmeta_s.get("amulet_base"),
                    accessory_profile=str(cmeta_s.get("accessory_profile") or "attr_life"),
                )

        # Zero self-equipping gaps across every equipped item on all 10 stages
        bld.assert_no_self_equip_gaps(stage, char_lv, (tot_s, tot_d, tot_i), items_list=ilist)

        # Verify every enabled active skill gem's level & attribute reqs AND global support pool
        sup_s = sup_d = sup_i = 0
        for sk in sks.findall("Skill"):
            if sk.attrib.get("enabled") != "true":
                continue
            gems = sk.findall("Gem")
            act = gems[0]
            aname = act.attrib["nameSpec"]
            alv = int(act.attrib["level"])
            assert bld.GEM_REQ_LV[alv] <= char_lv, f"Stage {stage} {aname} Lv{alv} exceeds char Lv{char_lv}"
            if aname in bld.GEM_ATTR_PROFILE:
                _, ms, md, mi = bld.GEM_ATTR_PROFILE[aname]
                rs = bld.GEM_SINGLE_ATTR[alv] if ms == "single" else (bld.GEM_DUAL_ATTR[alv] if ms == "dual" else 0)
                rd = bld.GEM_SINGLE_ATTR[alv] if md == "single" else (bld.GEM_DUAL_ATTR[alv] if md == "dual" else 0)
                ri = bld.GEM_SINGLE_ATTR[alv] if mi == "single" else (bld.GEM_DUAL_ATTR[alv] if mi == "dual" else 0)
                assert tot_s >= rs and tot_d >= rd and tot_i >= ri, (
                    f"Stage {stage} {aname} Lv{alv} req {rs}/{rd}/{ri} > {tot_s}/{tot_d}/{tot_i}"
                )
            for sg in gems[1:]:
                m = bld.GEM_META[sg.attrib["nameSpec"]]
                sup_s += m["req_s"]
                sup_d += m["req_d"]
                sup_i += m["req_i"]
        assert tot_s >= sup_s and tot_d >= sup_d and tot_i >= sup_i, (
            f"Stage {stage} global support pool {sup_s}/{sup_d}/{sup_i} > {tot_s}/{tot_d}/{tot_i}"
        )


# ---------------------------------------------------------------------------
# 2. MAJ-1: Freeze Buildup & Shock Chance Parsing + Minor: First Principle Res
# ---------------------------------------------------------------------------


def test_freeze_buildup_shock_chance_and_first_principle_parsing():
    # Small Freeze Buildup (53149: +15%) + Essence of the Mountain (32683: +20%) = +35%
    assert v7sim.V7_NODE_STATS["53149"].get("freeze_buildup_inc") == 15.0
    assert v7sim.V7_NODE_STATS["32683"].get("freeze_buildup_inc") == 20.0
    assert (
        v7sim.V7_NODE_STATS["53149"]["freeze_buildup_inc"] + v7sim.V7_NODE_STATS["32683"]["freeze_buildup_inc"] == 35.0
    )
    # 3x Elemental Damage and Freeze Buildup smalls (+10% each)
    for nid in ("144", "61246", "64213"):
        assert v7sim.V7_NODE_STATS[nid].get("freeze_buildup_inc") == 10.0

    # Small Shock Chance (36778: +15%) + Essence of the Storm (36479: +30%) = +45%
    assert v7sim.V7_NODE_STATS["36778"].get("shock_chance_inc") == 15.0
    assert v7sim.V7_NODE_STATS["36479"].get("shock_chance_inc") == 30.0
    assert v7sim.V7_NODE_STATS["36778"]["shock_chance_inc"] + v7sim.V7_NODE_STATS["36479"]["shock_chance_inc"] == 45.0

    # First Principle of the Hollow (49356): +5% Cold Res, +5% Lightning Res
    assert v7sim.V7_NODE_STATS["49356"].get("cold_res") == 5.0
    assert v7sim.V7_NODE_STATS["49356"].get("light_res") == 5.0

    # Verify sim exposes and applies the parsed modifiers on Chase (add Essence of the Storm 36479 if Chase omits shock chance)
    v8 = _v8_nested()
    cn = list(v8["chase"]["nodes"])
    if sum(v7sim.get_invoker_node_stats(n).get("shock_chance_inc", 0.0) for n in cn) == 0.0:
        cn.append("36479")
    if sum(v7sim.get_invoker_node_stats(n).get("freeze_buildup_inc", 0.0) for n in cn) == 0.0:
        cn.append("53149")
    exp_frz = sum(v7sim.get_invoker_node_stats(n).get("freeze_buildup_inc", 0.0) for n in cn)
    exp_shk = sum(v7sim.get_invoker_node_stats(n).get("shock_chance_inc", 0.0) for n in cn)
    assert exp_frz > 0.0 and exp_shk > 0.0
    r = v7sim.eval_v7_build(cn, "v8_ele_honed", "chase", "v8_chase_eff2_cc2_vorana_ea2_rig2", detailed=True)
    assert r is not None
    assert r["offense"]["freeze_buildup_inc"] == pytest.approx(exp_frz)
    assert r["offense"]["shock_chance_inc"] == pytest.approx(exp_shk)

    # Confirm Freeze Buildup actually increases boss freezes when enabled vs zeroed out (scale poise so Mid isn't freeze-capped)
    from sebbuild_poe2.core import mechanics as _mech_frz

    mn = [n for n in v8["mid"]["nodes"] if n != "34473"]
    for fnid in ("53149", "32683"):
        if fnid not in mn:
            mn.append(fnid)
    orig_poise = _mech_frz.MONSTER_POISE_THRESHOLD_TABLE
    saved = {k: dict(v7sim.V7_NODE_STATS[k]) for k in ("144", "61246", "64213", "53149", "32683")}
    try:
        _mech_frz.MONSTER_POISE_THRESHOLD_TABLE = tuple(x * 10 for x in orig_poise)
        r_mid_frz = v7sim.eval_v7_build(mn, "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
        for k in saved:
            v7sim.V7_NODE_STATS[k]["freeze_buildup_inc"] = 0.0
        r_no_frz = v7sim.eval_v7_build(mn, "v8_ele_honed", "mid", "v8_eff2_cc2_ea2_rapid2_ib2", detailed=True)
        assert r_mid_frz is not None and r_no_frz is not None
        assert r_mid_frz["offense"]["freezes_ss"] > r_no_frz["offense"]["freezes_ss"]
    finally:
        _mech_frz.MONSTER_POISE_THRESHOLD_TABLE = orig_poise
        for k, orig in saved.items():
            v7sim.V7_NODE_STATS[k] = orig


# ---------------------------------------------------------------------------
# 3. MAJ-2: Hard Defense Pool Floor Gates (5800 / 6200 / 6800 / 7000)
# ---------------------------------------------------------------------------


def test_hard_defense_pool_floor_gates():
    assert v7sim.POOL_FLOORS == {"early": 5800, "mid": 6200, "late": 6800, "chase": 7000}
    assert not hasattr(opt, "POOL_FLOORS")

    # Rejects below-floor candidates even when sustain_ok is True
    for tier, floor in v7sim.POOL_FLOORS.items():
        ehp_ok = max(20000.0, v7sim.SIM_EHP_FLOORS[tier] + 100.0)
        fake_bad = {
            "defenses": {"pool": floor - 1, "pob_default_total_ehp_est": ehp_ok},
            "sustain": {"sustain_ok": True, "oom_events": 0},
        }
        fake_ok = {
            "defenses": {"pool": floor, "pob_default_total_ehp_est": ehp_ok},
            "sustain": {"sustain_ok": True, "oom_events": 0},
        }
        assert not v7sim.meets_defense_pool_floor(fake_bad, tier)
        assert v7sim.meets_defense_pool_floor(fake_ok, tier)
        assert not opt.passes_hard_acceptance(fake_bad, tier)
        assert opt.passes_hard_acceptance(fake_ok, tier)
        with pytest.raises(AssertionError):
            bld.assert_endgame_defense_floor(tier, fake_bad)
        bld.assert_endgame_defense_floor(tier, fake_ok)

    # eval_v7_build(enforce_pool_floor=True) accepts the shipped Chase build and rejects an ES-stripped tree below floor
    v8 = _v8_nested()
    ch = v8["chase"]
    ch_jws = [v7sim.deserialize_jewel(d) for d in ch.get("jewel_loadout", ())]
    ch_vcfg = v7sim.V7_VARIANTS.get(ch["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    ch_ext = bld._extract_endgame_stage_kwargs(ch, "chase", ch_vcfg)
    r_chase_ok = v7sim.eval_v7_build(
        ch.get("jewel_base_nodes", ch["nodes"]),
        ch["variant"],
        "chase",
        ch["supports"],
        detailed=True,
        enforce_pool_floor=True,
        amulet_anoint=ch.get("amulet_anoint", "Celestial Concoction"),
        karui_lesson=ch.get("karui_lesson", "kaom"),
        asc_overrides=ch.get("asc_overrides"),
        use_solar_amulet=ch_ext["use_solar_amulet"],
        amulet_mode=ch_ext["amulet_mode"],
        ee_support_profile=ch.get("ee_support_profile"),
        ee_quality=int(ch.get("ee_quality", 20)),
        weapon_base=ch_ext["weapon_base"],
        weapon_style=ch_ext["weapon_style"],
        extra_spirit_buff=ch_ext["extra_spirit_buff"],
        gear_suffix_profile=ch_ext["gear_suffix_profile"],
        rune_profile=ch_ext["rune_profile"],
        mageblood_preset=ch_ext["mageblood_preset"],
        herald_mode=ch_ext["herald_mode"],
        use_wind_dancer=ch_ext["use_wind_dancer"],
        use_ghost_dance=ch_ext["use_ghost_dance"],
        clarity_tier=ch_ext["clarity_tier"],
        precision_tier=ch_ext["precision_tier"],
        use_her_decl=ch_ext["use_her_decl"],
        use_cloak=ch_ext["use_cloak"],
        sa_supports_override=ch_ext["sa_supports_override"],
        utility_supports=ch_ext["utility_supports"],
        special_variant=ch_ext["special_variant"],
        special_variant_removed_affix_index=ch_ext["special_variant_removed_affix_index"],
        travel_map_override=ch.get("travel_map"),
        jewel_loadout=ch_jws,
        disconnected_nodes=ch.get("disconnected_nodes", ()),
    )
    assert r_chase_ok is not None and r_chase_ok["defenses"]["pool"] >= 7000

    # Minimal tree with no ES notables drops below Early 5800 floor -> must return None when enforce_pool_floor=True
    r_low = v7sim.eval_v7_build(
        v8["campaign_nodes"]["1"],
        "v8_ele_early",
        "early",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
        enforce_pool_floor=True,
    )
    assert r_low is None


# ---------------------------------------------------------------------------
# 4. MAJ-3: Campaign XML Daggers (Acts 1-6) ilvl Legality & Engraved Knife Implicit
# ---------------------------------------------------------------------------


def test_campaign_xml_daggers_ilvl_legality_and_engraved_knife_implicit():
    d_mods = json.loads((P.POE2DB_DIR / "mods_json" / "Daggers.json").read_text())
    daggers_txt = (P.POE2DB_DIR / "Daggers.txt").read_text(errors="ignore")

    # Verify Engraved Knife verbatim implicit in Daggers.txt & CAMPAIGN_XML_DAGGERS & invoker.xml
    assert "Damage of Ambushing Hits with this weapon is Lucky" in daggers_txt
    assert bld.CAMPAIGN_XML_DAGGERS[2][1] == "Engraved Knife"
    assert bld.CAMPAIGN_XML_DAGGERS[2][3] == ["Damage of Ambushing Hits with this weapon is Lucky"]

    # Every campaign dagger mod (Acts 1-6) must exist in Daggers.json at <= ilvl with in-range rolls
    for stage, (_, d_base, d_ilvl, _, d_lines) in bld.CAMPAIGN_XML_DAGGERS.items():
        for ln in d_lines:
            matches = [m for m in d_mods if int(m["Level"]) <= d_ilvl and _mod_matches_line(m["str"], ln)]
            assert matches, f"Act {stage} {d_base} (ilvl {d_ilvl}) has illegal mod line: {ln}"

    # Verify exported invoker.xml actually contains each stage's winning legal campaign dagger
    root = _load_invoker_xml()
    items_by_id = {el.attrib["id"]: el.text for el in root.find("Items").findall("Item")}
    itemsets = root.find("Items").findall("ItemSet")
    cmeta_all = _v8_nested().get("campaign_stage_meta") or {}
    for stage in range(1, 7):
        iset = itemsets[stage - 1]
        w1_id = next(sl.attrib["itemId"] for sl in iset.findall("Slot") if sl.attrib["name"] == "Weapon 1")
        w_txt = items_by_id[w1_id]
        cmeta_s = cmeta_all.get(str(stage)) or cmeta_all.get(stage)
        if cmeta_s and cmeta_s.get("dagger_base"):
            exp_items, _ = dit.build_campaign_dagger_loadout(
                stage,
                dagger_base=cmeta_s["dagger_base"],
                weapon_style=str(cmeta_s.get("weapon_style") or "ele"),
                amulet_base=cmeta_s.get("amulet_base"),
                accessory_profile=str(cmeta_s.get("accessory_profile") or "attr_life"),
            )
            w_exp = next(it for it in exp_items if it.slot == "Weapon1")
            assert w_exp.base_name in w_txt and f"Item Level: {w_exp.ilvl}" in w_txt
            for imp in w_exp.implicit_lines_override or ():
                assert imp in w_txt
            for aff in w_exp.affixes:
                assert aff.line in w_txt
                matches = [m for m in d_mods if int(m["Level"]) <= w_exp.ilvl and _mod_matches_line(m["str"], aff.line)]
                assert matches, f"Act {stage} {w_exp.base_name} (ilvl {w_exp.ilvl}) has illegal mod line: {aff.line}"
        else:
            _, d_base, d_ilvl, d_imps, d_lines = bld.CAMPAIGN_XML_DAGGERS[stage]
            assert d_base in w_txt and f"Item Level: {d_ilvl}" in w_txt
            for imp in d_imps:
                assert imp in w_txt
            for ln in d_lines:
                assert ln in w_txt


# ---------------------------------------------------------------------------
# 5. MAJ-4: Honest Ailment Probabilities & Unbound Fury Trigger Rules
# ---------------------------------------------------------------------------


def test_honest_ailment_and_unbound_fury_math():
    v8 = _v8_nested()
    r_mid = v7sim.eval_v7_build(
        [n for n in v8["mid"]["nodes"] if n not in {"34473", "59451"}],
        "v8_ele_honed",
        "mid",
        "v8_eff2_cc2_ea2_rapid2_ib2",
        detailed=True,
    )
    r_late = v7sim.eval_v7_build(
        v8["late"]["nodes"], "v8_ele_honed", "late", "v8_late_eff2_cc2_vorana_ea2_rapid2", detailed=True
    )
    r_chase = v7sim.eval_v7_build(
        v8["late"]["nodes"],
        "v8_ele_honed",
        "chase",
        "v8_late_eff2_cc2_vorana_ea2_rapid2",
        detailed=True,
    )
    assert r_mid and r_late and r_chase

    # Under real Lv82 Pinnacle ailment thresholds (71,303 ailment / 13,333,013 poise per Misc.lua:13-14),
    # Unbound uptime scales honestly with hit damage across Mid -> Late -> Chase (strictly below 100%).
    assert (
        0.0
        < r_mid["offense"]["unb_uptime_pct"]
        <= r_late["offense"]["unb_uptime_pct"]
        <= r_chase["offense"]["unb_uptime_pct"]
        < 75.0
    )
    assert r_mid["offense"]["unb_uptime_pct"] < 50.0
    assert r_chase["offense"]["unb_uptime_pct"] < 75.0

    # Behavioral check 1: Small Cold hit below 30% Chill cutoff fails to Chill and awards 0 Fury
    tr_chill = v7sim.AilmentTracker(boss_ail_thresh=5_000_000.0, use_unbound=True, has_harness=True)
    tr_chill.on_hits(0.0, (2, 200_000.0, 200_000.0, 0.0, 0.0))  # 100k/hit -> chill_mag ~ 10.5% < 30%
    assert tr_chill.chill_until_t < 0.0
    assert tr_chill.unb_fury == 0.0
    _, h_add_small, _ = tr_chill.taken_and_harness(0.5)
    assert h_add_small == 0.0

    # Behavioral check 2: Rolling-duration Shock (8s) expires strictly without wholesale extension by a tiny hit
    # and without double-counting Shock chance via an independent Shocked Ground roll!
    tr_sh = v7sim.AilmentTracker(boss_ail_thresh=5_000_000.0, shock_chance_mult=1.45, use_unbound=True)
    tr_sh.on_hits(0.0, (1, 4_000_000.0, 0.0, 0.0, 4_000_000.0))  # p_sh_1 = min(1, 0.25*0.8*1.45) = 0.29
    p_sh_t1, _ = tr_sh.ailment_probs(1.0)
    assert p_sh_t1 == pytest.approx(0.29, abs=1e-6)
    # Tiny hit at t=7.5s adds only p=0.000725 and must NOT extend the 0.29 shock past t=8.0s!
    tr_sh.on_hits(7.5, (1, 10_000.0, 0.0, 0.0, 10_000.0))
    p_sh_t8_5, _ = tr_sh.ailment_probs(8.5)
    assert p_sh_t8_5 == pytest.approx(0.25 * (10_000.0 / 5_000_000.0) * 1.45, abs=1e-6)
    assert p_sh_t8_5 < 0.01


def test_shade_triggered_freeze_does_not_award_unbound_fury():
    # Setup: buildup is just below threshold; player hit alone does NOT cross, Shade hit DOES cross!
    tr = v7sim.AilmentTracker(
        boss_ail_thresh=5_000_000.0,
        freeze_buildup_mult=1.0,
        use_unbound=True,
        has_ice_bite2=True,
        has_harness=True,
        create_chilled_ground_on_freeze=True,
    )
    tr.freeze_buildup = 0.94  # 4.7M / 5.0M normalized freeze buildup fraction
    # Player adds 100k Cold (0.96 < 1.0, below Chill cutoff); Shades add 400k Cold (1.04 >= 1.0 -> Shade Freezes!)
    tr.on_hits(
        1.0,
        player_group=(2, 100_000.0, 100_000.0, 0.0, 0.0),
        shade_group=(4, 400_000.0, 400_000.0, 0.0, 0.0),
        unb_on=False,
        in_steady=True,
    )
    # Boss is Frozen, Chilled Ground & Ice Bite II trigger, ss_freezes incremented, but player gains 0 Unbound Fury!
    assert tr.freeze_until_t == pytest.approx(5.0)
    assert tr.chilled_ground_until_t == pytest.approx(7.0)
    assert tr.ice_bite_until_t == pytest.approx(10.0)
    assert tr.ss_freezes == 1
    assert tr.unb_fury == 0.0

    # Contrast: when the PLAYER hit itself crosses the Freeze threshold, player DOES gain +6 Unbound Fury!
    tr_pl = v7sim.AilmentTracker(boss_ail_thresh=5_000_000.0, use_unbound=True)
    tr_pl.freeze_buildup = 0.98  # 4.9M / 5.0M normalized freeze buildup fraction
    tr_pl.on_hits(
        1.0,
        player_group=(2, 200_000.0, 200_000.0, 0.0, 0.0),
        shade_group=(4, 400_000.0, 400_000.0, 0.0, 0.0),
        unb_on=False,
    )
    assert tr_pl.freeze_until_t == pytest.approx(5.0)
    assert tr_pl.unb_fury == pytest.approx(6.0)


def test_zero_fire_hit_with_existing_flammability_does_not_roll_ignite_or_award_fury():
    tr = v7sim.AilmentTracker(boss_ail_thresh=5_000_000.0, use_unbound=True)
    # Seed active Flammability on the target (e.g. 50% Flammability expiring at t=8.0) with no active Ignite yet
    tr.flam_events.append((8.0, 0.50))
    # Player lands a pure Physical/Cold hit with ZERO Fire damage (below 30% Chill cutoff, 0 Light)
    tr.on_hits(1.0, player_group=(2, 100_000.0, 100_000.0, 0.0, 0.0), unb_on=False)
    _, p_ig = tr.ailment_probs(1.0)
    assert p_ig == 0.0
    assert tr.ignite_events == []
    assert tr.unb_fury == 0.0

    # Contrast: a Fire-dealing hit DOES roll against total Flammability (0.50 + flam_1) and records Ignite + Fury
    tr.on_hits(2.0, player_group=(1, 250_000.0, 0.0, 250_000.0, 0.0), unb_on=False)
    _, p_ig_after = tr.ailment_probs(2.0)
    expected_p = 0.50 + 0.20 * (250_000.0 / 5_000_000.0)
    assert p_ig_after == pytest.approx(expected_p, abs=1e-6)
    assert tr.unb_fury == pytest.approx(expected_p, abs=1e-6)
    # Ignite expires strictly after 5.0s (at t=7.0s)
    _, p_ig_expired = tr.ailment_probs(7.1)
    assert p_ig_expired == 0.0


# ---------------------------------------------------------------------------
# 6. MAJ-5: Chase Unbound Avatar XML vs Sim vs Tooltip Alignment
# ---------------------------------------------------------------------------


def test_chase_unbound_avatar_xml_sim_and_tooltip_aligned():
    v8 = _v8_nested()
    r_chase = v7sim.eval_v7_build(
        v8["chase"]["nodes"], "v8_ele_honed", "chase", "v8_chase_cc2_vorana_ea2_rig2_ib2", detailed=True
    )
    assert r_chase is not None
    # Ascendancy-granted Unbound Avatar is Lv20 / 0Q (9.9s * 1.35 = 13.365s) in both XML and sim
    assert r_chase["offense"]["unb_lv"] == 20
    assert r_chase["offense"]["unb_dur_s"] == pytest.approx(13.365, abs=1e-3)

    root = _load_invoker_xml()
    chase_ss = root.find("Skills").findall("SkillSet")[9]
    chase_asc = set(v8["chase"].get("asc_nodes") or ())
    chase_build = json.loads((P.INVOKER_STAGES_DIR / "Invoker_Dagger_Chase.build").read_text())
    if "64031" in chase_asc:
        unb_gem = next(
            g for sk in chase_ss.findall("Skill") for g in sk.findall("Gem") if g.attrib["nameSpec"] == "Unbound Avatar"
        )
        assert unb_gem.attrib["level"] == "20"
        assert unb_gem.attrib["quality"] == "0"
        assert any("UnboundAvatar" in s["id"] for s in chase_build["skills"])
    elif "52448" in chase_asc:
        assert not any(
            g.attrib.get("nameSpec") == "Unbound Avatar" for sk in chase_ss.findall("Skill") for g in sk.findall("Gem")
        )
        ee_gem = next(
            g
            for sk in chase_ss.findall("Skill")
            for g in sk.findall("Gem")
            if g.attrib["nameSpec"] == "Elemental Expression"
        )
        assert ee_gem.attrib["level"] == "20"
        assert ee_gem.attrib["quality"] == "0"
        assert not any("UnboundAvatar" in s["id"] for s in chase_build["skills"])
        ee_skill = next(s for s in chase_build["skills"] if "ElementalExpression" in s["id"])
        assert "0% Quality" in ee_skill["additional_text"]
    elif "50098" in chase_asc:
        assert not any(
            g.attrib.get("nameSpec") == "Unbound Avatar" for sk in chase_ss.findall("Skill") for g in sk.findall("Gem")
        )
        itb_gem = next(
            g
            for sk in chase_ss.findall("Skill")
            for g in sk.findall("Gem")
            if g.attrib["nameSpec"] == "Into the Breach"
        )
        assert itb_gem.attrib["level"] == "20"
        assert itb_gem.attrib["quality"] == "0"
        assert any("IntoTheBreach" in s["id"] for s in chase_build["skills"])


# ---------------------------------------------------------------------------
# 7. MAJ-6: Standalone sim.py __main__ Safety
# ---------------------------------------------------------------------------


def test_standalone_sim_main_uses_current_budgets_and_never_clobbers_v8_2_nested(tmp_path: Path):
    assert v7sim.STAGE_BUDGETS == {"early": 98, "mid": 108, "late": 118, "chase": 121}
    assert Path(v7sim.STANDALONE_OUT_JSON) != Path(v7sim.OUT_JSON)

    # Even if targeting a file with v8_2_nested, _save_results_non_destructive preserves it atomically!
    target = tmp_path / "results.json"
    sentinel = {"v8_2_nested": {"early": {"points": 98}}, "other_key": 123}
    target.write_text(json.dumps(sentinel))
    v7sim._save_results_non_destructive({"v8_ele_honed": {"chase": {"score": 1.0}}}, str(target))
    merged = json.loads(target.read_text())
    assert merged["v8_2_nested"] == sentinel["v8_2_nested"]
    assert merged["other_key"] == 123
    assert merged["v8_ele_honed"] == {"chase": {"score": 1.0}}

    # Must fail loudly on malformed JSON instead of silently overwriting it!
    bad_json = tmp_path / "corrupt.json"
    bad_json.write_text("{not valid json")
    with pytest.raises(json.JSONDecodeError):
        v7sim._save_results_non_destructive({"v8_ele_honed": {}}, str(bad_json))
    assert bad_json.read_text() == "{not valid json"

    # Must fail loudly on non-object JSON root!
    list_json = tmp_path / "list.json"
    list_json.write_text("[1, 2, 3]")
    with pytest.raises(ValueError, match="Expected JSON object"):
        v7sim._save_results_non_destructive({"v8_ele_honed": {}}, str(list_json))
    assert list_json.read_text() == "[1, 2, 3]"


# ---------------------------------------------------------------------------
# 8. Minors: Lavianga 75%, Act 6 Boot MS, Shroud Tooltips, No lav72, Lunaris
# ---------------------------------------------------------------------------


def test_minors_lavianga_75_act6_boots_shroud_tooltips_no_lav72_and_lunaris():
    # Lavianga's Spirits exports 75% reduced Amount Recovered in XML (never 70%) on every stage using Lavianga
    v8_lav = _v8_nested()
    expected_lav_stages = sum(
        1 for tk in ("early", "mid", "late", "chase") if bool(v8_lav[tk].get("use_lavianga", tk != "early"))
    )
    xml_text = (P.INVOKER_POB_DIR / "invoker.xml").read_text()
    assert "70% reduced Amount Recovered" not in xml_text
    assert xml_text.count("75% reduced Amount Recovered") == expected_lav_stages

    # Act 6 Boot MS is ilvl-legal (<= 30%; 35% Hellion's requires ilvl 82)
    b_mods = json.loads((P.POE2DB_DIR / "mods_json" / "Boots_dex_int.json").read_text())
    ms_tiers = [
        (int(m["Level"]), int(re.search(r"(\d+)% increased Movement Speed", _clean_html(m["str"])).group(1)))
        for m in b_mods
        if any("movement" in f.lower() for f in m.get("ModFamilyList", []))
    ]
    root = _load_invoker_xml()
    item_text = {item.attrib["id"]: item.text for item in root.findall("./Items/Item")}
    for stage in range(1, 7):
        char_lv = bld.STAGE_META[stage][2]
        max_legal_ms = max(v for req_ilvl, v in ms_tiers if req_ilvl <= char_lv)
        doc = json.loads((P.INVOKER_STAGES_DIR / f"Invoker_Dagger_Act_{stage}.build").read_text())
        boot_txt = next(s["additional_text"] for s in doc["inventory_slots"] if s["inventory_id"] == "Boots1")
        assert "Movement Speed" in boot_txt and "%" not in boot_txt
        boots = root.find(f"./Items/ItemSet[@id='{stage}']/Slot[@name='Boots']")
        shown_pcts = [int(x) for x in re.findall(r"(\d+)% increased Movement Speed", item_text[boots.attrib["itemId"]])]
        assert shown_pcts and max(shown_pcts) <= max_legal_ms, (
            f"Act {stage} (Lv{char_lv}) boot MS {shown_pcts} exceeds max legal {max_legal_ms}%"
        )
    act6_raw = (P.INVOKER_STAGES_DIR / "Invoker_Dagger_Act_6.build").read_text()
    assert "34-39%" not in act6_raw
    assert "35% increased Movement Speed" not in act6_raw
    assert shown_pcts[0] in (25, 30)

    # Shroud tooltips match exported XML gem levels on Early/Mid/Late/Chase (honoring utility_gem_lv_cap!)
    skillsets = root.find("Skills").findall("SkillSet")
    stage_files = [
        (7, "early", "Invoker_Dagger_Early_Endgame.build", 17),
        (8, "mid", "Invoker_Dagger_Mid_Endgame.build", 19),
        (9, "late", "Invoker_Dagger_Late_Endgame.build", 20),
        (10, "chase", "Invoker_Dagger_Chase.build", 20),
    ]
    for stage, tk, fn, base_lv in stage_files:
        u_cap = v8_lav[tk].get("utility_gem_lv_cap")
        sh_cap = v8_lav[tk].get("shroud_gem_lv_cap")
        expected_lv = min(base_lv, int(u_cap)) if u_cap is not None else base_lv
        if sh_cap is not None:
            expected_lv = min(expected_lv, int(sh_cap))
        xml_shroud = next(
            g
            for sk in skillsets[stage - 1].findall("Skill")
            for g in sk.findall("Gem")
            if g.attrib["nameSpec"] == "Shroud"
        )
        assert int(xml_shroud.attrib["level"]) == expected_lv
        doc = json.loads((P.INVOKER_STAGES_DIR / fn).read_text())
        shroud_sk = next(s for s in doc["skills"] if "Shroud" in s["id"])
        assert f"lv{expected_lv} + 20q" in shroud_sk["additional_text"].lower()

    # Legacy lav72_stress_ok duplicate alias removed from sim output across all endgame tiers
    v8 = _v8_nested()
    for tier, vk, spk in [
        ("early", "v8_ele_early", "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("mid", "v8_ele_honed", "v8_eff2_cc2_ea2_rapid2_ib2"),
        ("late", "v8_ele_honed", "v8_late_cc2_vorana_ea2_rapid2_ib2"),
        ("chase", "v8_ele_honed", "v8_chase_cc2_vorana_ea2_rig2_ib2"),
    ]:
        r = v7sim.eval_v7_build([n for n in v8[tier]["nodes"] if n != "34473"], vk, tier, spk, detailed=True)
        assert r is not None
        assert "lav75_stress_ok" in r["sustain"]
        assert "lav72_stress_ok" not in r["sustain"]

    # Behavioral check (`Keywords.txt:7322-7407, 7820-7826`): Lunaris Boosted converts 100% Phys->Cold on Ambushing
    # Strikes, including Shade attacks performed while Ambushing (never on non-Ambush attacks).
    p_pl, c_pl, emp_pl = v7sim.apply_lunaris_conversion(100.0, 25.0, amb=True, lunaris_boost=True, is_shade=False)
    assert (p_pl, c_pl, emp_pl) == (0.0, 125.0, True)
    p_sh, c_sh, emp_sh = v7sim.apply_lunaris_conversion(100.0, 25.0, amb=True, lunaris_boost=True, is_shade=True)
    assert (p_sh, c_sh, emp_sh) == (0.0, 125.0, True)
    p_na, c_na, emp_na = v7sim.apply_lunaris_conversion(100.0, 25.0, amb=False, lunaris_boost=True, is_shade=False)
    assert (p_na, c_na, emp_na) == (100.0, 25.0, False)
    p_sh_na, c_sh_na, emp_sh_na = v7sim.apply_lunaris_conversion(
        100.0, 25.0, amb=False, lunaris_boost=True, is_shade=True
    )
    assert (p_sh_na, c_sh_na, emp_sh_na) == (100.0, 25.0, False)
