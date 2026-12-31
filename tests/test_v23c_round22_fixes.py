from __future__ import annotations

import ast
import copy
import json
import math
from dataclasses import fields, replace
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import uniques_engine as ue


def _minimal_state(
    spec: specs.BuildSpec = specs.CHAYULA_DAGGER_SPEC,
    stage_name: str = "late",
    **kw: object,
) -> sim.BuildState:
    base = {
        "spec": spec,
        "stage": spec.stage(stage_name),
        "ascendancy_id": "Monk3" if spec is specs.CHAYULA_DAGGER_SPEC else "Duelist1",
        "shared_nodes": (spec.tree_root,),
        "ws1_nodes": (),
        "ws2_nodes": (),
        "ws3_nodes": (),
        "disconnected_nodes": (),
        "asc_nodes": (),
        "items": {},
        "skills": (),
        "jewels": {},
    }
    base.update(kw)
    return sim.BuildState(**base)  # type: ignore[arg-type]


def test_r22_flask_global_instant_life_and_no_dur_scaling() -> None:
    crw = replace(mech.resolve_campaign_rewards(act_num=4), inc_life_flask_recovery_pct=30.0)
    lf = im.LiteralItem(
        slot="LifeFlask1",
        name="Ultimate Life Flask",
        rarity="Magic",
        base_name="Ultimate Life Flask",
        ilvl=60,
        req_lv=60,
        quality=0,
        computed_global={},
    )
    lf_inst = copy.copy(lf)
    lf_inst.computed_global = {"instant_life_flask": 1.0}
    mf_inst = im.LiteralItem(
        slot="ManaFlask1",
        name="Ultimate Mana Flask",
        rarity="Magic",
        base_name="Ultimate Mana Flask",
        ilvl=60,
        req_lv=60,
        quality=0,
        computed_global={"instant_mana_flask": 1.0},
    )

    _, _, lb_glob, lc_glob = sim._compute_flask_recovery_rates(
        {"LifeFlask1": lf},
        {},
        crw,
        {},
        gs={"instant_life_flask": 1.0},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    _, _, lb_loc, lc_loc = sim._compute_flask_recovery_rates(
        {"LifeFlask1": lf_inst},
        {},
        crw,
        {},
        gs={},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    assert lb_glob == pytest.approx(lb_loc)
    assert lc_glob == pytest.approx(lc_loc)

    _, _, lb_d0, lc_d0 = sim._compute_flask_recovery_rates(
        {"LifeFlask1": lf_inst},
        {},
        crw,
        {},
        gs={"flask_duration_inc": 0.0},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    _, _, lb_d50, lc_d50 = sim._compute_flask_recovery_rates(
        {"LifeFlask1": lf_inst},
        {},
        crw,
        {},
        gs={"flask_duration_inc": 50.0},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    assert lb_d50 == pytest.approx(lb_d0)
    assert lc_d50 == pytest.approx(lc_d0)

    mb_d0, mc_d0, _, _ = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_inst},
        {},
        crw,
        {},
        gs={"flask_duration_inc": 0.0},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    mb_d50, mc_d50, _, _ = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_inst},
        {},
        crw,
        {},
        gs={"flask_duration_inc": 50.0},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    assert mb_d50 == pytest.approx(mb_d0)
    assert mc_d50 == pytest.approx(mc_d0)


def test_r22_lundara_gale_table_and_spell_crit() -> None:
    expected = {1: 8.5, 10: 61.0, 20: 225.5, 25: 406.0, 30: 725.0, 40: 2363.5}
    st = _minimal_state()
    ws = sim.resolve_character_stats(st, 1)
    ws.gear_stats = dict(ws.gear_stats)
    ws.tree_stats = dict(ws.tree_stats)
    for lv, exp_avg in expected.items():
        eq = sim.EquippedSkill("Batwing Brume", ("Lundara's Gale",), lv, 0, frozenset({1}), "clear", True)
        ws._tpl_sig_box = [None]
        tpl = sim._build_skill_hit_template(ws, eq, context="boss")
        assert tpl.lundara_avg_phys == pytest.approx(exp_avg)
        assert tpl.lundara_crit_chance == pytest.approx(0.07, abs=1e-6)


def test_r22_bone_spire_full_hit_armour_dr_before_025() -> None:
    st = _minimal_state(stage_name="chase")
    eq = sim.EquippedSkill("Comet", ("Darktongue's Reproach",), 20, 0, frozenset({1}), "boss", True)
    st.skills = (eq,)
    ws = sim.resolve_character_stats(st, 1)
    ws.has_external_pin_source = True
    ws.gear_stats = dict(ws.gear_stats)
    ws.tree_stats = dict(ws.tree_stats)
    tpl = sim._build_skill_hit_template(ws, eq, context="boss")
    # Lv20 Bone Spire is 473-709 (avg 591), NOT 0.25 * 591.
    assert tpl.bone_spire_phys_avg > 500.0


def test_r22_defense_chaos_pool_runic_ward_and_melting_maelstrom() -> None:
    st = _minimal_state()
    ws = sim.resolve_character_stats(st, 1)
    ws_rw = replace(
        ws,
        max_life=1000.0,
        max_es=8000.0,
        armour=0.0,
        evasion_effective=0.0,
        chaos_res_raw=0.0,
        fire_res_raw=0.0,
        cold_res_raw=0.0,
        light_res_raw=0.0,
        chaos_inoculation=False,
        runic_ward_max=1000.0,
        guard_amount=0.0,
        life_reserved_pct=0.0,
    )
    d_rw = sim._compute_defense_for_ws(st, ws_rw)
    assert d_rw.chaos_max_hit == pytest.approx(6000.0, abs=0.05)

    ws_mm = replace(
        ws_rw,
        runic_ward_max=0.0,
        max_mana=4000.0,
        chaos_dmg_pct_current_mana_on_flask_end=50.0,
    )
    d_mm = sim._compute_defense_for_ws(st, ws_mm)
    assert d_mm.total_hit_pool == pytest.approx(5000.0, abs=0.05)
    assert d_mm.chaos_max_hit == pytest.approx(3000.0, abs=0.05)


def test_r22_ws_same_includes_curse_for_blasphemy() -> None:
    st = _minimal_state(
        skills=(
            sim.EquippedSkill("Blasphemy", (), 20, 0, frozenset({1, 2}), "spirit", True),
            sim.EquippedSkill("Despair", (), 20, 0, frozenset({2}), "utility", True),
            sim.EquippedSkill("Elemental Weakness", (), 20, 0, frozenset({2}), "utility", True),
        )
    )
    res = sim.evaluate_build_state(st)
    assert res.spirit_ws2.total_reserved > res.spirit_ledger.total_reserved
    assert any("Spirit" in v for v in res.violations)


def test_r22_optimizer_ehp_pin_jewel_rank_and_guards() -> None:
    # Compile and verify real _rare_jewel_key_rank on chayula_dagger and maa_sword Stage 10 results.
    src_txt = Path("src/sebbuild_poe2/unified/optimizer.py").read_text(encoding="utf-8")
    tree = ast.parse(src_txt)
    opt_jw = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_optimize_jewels")
    lines = src_txt.splitlines()
    start_ln = next(
        i for i in range(opt_jw.lineno - 1, opt_jw.end_lineno) if lines[i].strip() == "has_attack_j = False"
    )
    end_ln = next(i for i in range(start_ln, opt_jw.end_lineno) if lines[i].strip() == "return (-sc_k, mk)")
    block = "\n".join(ln[12:] for ln in lines[start_ln : end_ln + 1])
    pool = je.load_standard_rare_jewel_pool()

    for bname, jpath, expect_in, expect_out in (
        (
            "chayula_dagger",
            "builds/chayula_dagger_en/chayula_dagger_unified_results.json",
            {
                "Ruby": {"inc_crit_dmg", "inc_phys", "inc_attack"},
                "Emerald": {"inc_crit_dmg", "inc_attack", "inc_evasion"},
                "Sapphire": {"inc_crit_dmg", "inc_dagger", "inc_es"},
            },
            {
                "Ruby": {"mace_stun_buildup", "inc_warcry_dmg"},
                "Emerald": {"crossbow_reload_speed"},
                "Sapphire": {"quarterstaff_freeze_buildup"},
            },
        ),
        (
            "maa_sword",
            "builds/maa_sword_zh_tw/maa_sword_unified_results.json",
            {
                "Ruby": {"inc_armour", "inc_attack", "inc_crit_dmg", "inc_phys", "inc_sword", "inc_warcry_dmg"},
                "Emerald": {"inc_attack", "inc_crit_dmg", "inc_evasion"},
                "Sapphire": {"inc_crit_dmg", "inc_es"},
            },
            {
                "Ruby": {"mace_stun_buildup", "inc_banner_aoe", "inc_banner_duration", "inc_banner_glory"},
                "Emerald": {"crossbow_reload_speed"},
                "Sapphire": {"quarterstaff_freeze_buildup"},
            },
        ),
    ):
        ubr = opt.UnifiedBuildResults.load_json(jpath)
        sr10 = ubr.ordered_stages()[-1]
        base_st_s = sr10.state
        cur_res = sim.evaluate_build_state(base_st_s)
        ns = {
            "base_st_s": base_st_s,
            "cur_res": cur_res,
            "cat": cat,
            "mana_tight_j": False,
            "has_minions_j": False,
            "has_mom_j": False,
            "has_ci_j": opt._state_has_ci(base_st_s),
            "has_mana_flask_j": base_st_s.items.get("ManaFlask1") is not None,
        }
        exec(block, ns)  # noqa: S102
        rank_fn = ns["_rare_jewel_key_rank"]
        for bt in ("Ruby", "Emerald", "Sapphire"):
            keys = sorted(pool[bt].keys(), key=rank_fn)[:20]
            kset = set(keys)
            exp_in = set(expect_in[bt])
            exp_out = set(expect_out[bt])
            if bname == "maa_sword" and bt == "Ruby":
                has_warcry = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in base_st_s.skills)
                has_banner = any(eq.enabled and cat.load_skill_spec(eq.name).is_banner for eq in base_st_s.skills)
                banner_keys = {"inc_banner_aoe", "inc_banner_duration", "inc_banner_glory"}
                if has_warcry:
                    exp_in.add("inc_warcry_dmg")
                    exp_out.discard("inc_warcry_dmg")
                else:
                    exp_in.discard("inc_warcry_dmg")
                    exp_out.add("inc_warcry_dmg")
                if has_banner:
                    exp_in.update(banner_keys)
                    exp_out -= banner_keys
                else:
                    exp_in -= banner_keys
                    exp_out.update(banner_keys)
            for k in exp_in:
                assert k in kset, f"{bname} {bt} missing {k}: {keys}"
            for k in exp_out:
                assert k not in kset, f"{bname} {bt} should exclude {k}: {keys}"


def test_r22_tree_parser_all_15_fixes_and_audit() -> None:
    raw = json.loads(Path("data/reference/tree-1.0.0.json").read_text(encoding="utf-8"))["nodes"]
    broad = tp.BuildArchetypeProfile(
        **{f.name: True for f in fields(tp.BuildArchetypeProfile) if f.default in (True, False)}
    )

    def _flat(nid: str) -> dict[str, float]:
        out: dict[str, float] = {}
        psb.project_parsed_node_flat_stats(tp.parse_single_node(nid, raw[nid], broad), out)
        return out

    assert "attack_speed" not in _flat("39857")
    for nid in ("20195", "3188", "40117", "31848", "21089"):
        assert "armour_pct" not in _flat(nid), nid
    for nid in ("27687", "36808"):
        f = _flat(nid)
        assert "armour_pct" not in f and "evasion_pct" not in f, nid
    for nid in ("11838", "36450"):
        assert "es_pct" not in _flat(nid), nid
    for nid in ("50908", "35745", "12601", "483"):
        assert "max_endurance_charges" not in _flat(nid), nid
    assert _flat("5663").get("max_endurance_charges") == 1.0
    assert "acc_pct" not in _flat("37872")
    assert "crit_multi" not in _flat("5544") and "crit_multi" not in _flat("14459")
    assert "crit_chance_inc" not in _flat("43711")
    for nid in ("61104", "17330", "1718", "36630", "49473"):
        assert "bleed_chance" not in _flat(nid), nid
    assert "inc_life_regen_rate" not in _flat("63282")
    assert "mana_regen_pct" not in _flat("33570")
    assert "mana_pct" not in _flat("19044") and "mana_pct" not in _flat("2877")
    assert "inc_life_leeched" not in _flat("17762")
    assert "mana_regen_pct" not in _flat("55375")
    assert "inc_life_recovery_rate" not in _flat("62804")
    assert "stun_buildup_inc" not in _flat("31366") and "stun_buildup_inc" not in _flat("3843")
    assert "attack_speed" not in _flat("37302")
    for nid in ("3282", "37302", "45494", "28199", "60273", "32654", "47994"):
        assert "immob_buildup_inc" not in _flat(nid), nid

    for prof in (tp.INVOKER_DAGGER_PROFILE, tp.MAA_2H_SWORD_PROFILE):
        rep = ta.audit_tree_zero_value(prof)
        assert rep.passed and not rep.unexplained_zero_nodes and not rep.unparsed_line_nodes


def test_r22_catalog_synth_audit_export_fixes() -> None:
    assert cat.load_skill_spec("Infernal Cry").base_deals_no_damage is True
    assert gs._PRESERVE_SOCKET_META_KEYS == ue._BESPOKE_PRESERVED_GLOBAL_KEYS
    stage = specs.DEFAULT_STAGES[9]
    oro = ue.synthesize_unique_variants("Oro's Sacrifice", "Weapon1", stage, {})[0][0]
    for k in (
        "always_ignite_full_life",
        "extra_fire_per_sacrificial_flame_pct",
        "frenzy_per_sec_at_max_sacrificial_flame",
        "bejewelled",
    ):
        assert k in oro.computed_global
        fs = gs._finalize_socketed_item(oro, list(oro.augments))
        assert fs is not None and k in fs.computed_global
        for c in gs.synthesize_corrupted_implicit_upgrade("Weapon1", oro, stage, {})[:1]:
            assert k in c.computed_global


def test_r22_optimizer_cm_and_flesh_crucible_integer_rolls() -> None:
    ele_lo, ele_hi = je.CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
    plo, phi = je.FLESH_CRUCIBLE_PENALTIES["less_mana"]
    non_sinister_sock = min(je.get_default_geometry().regular_jewel_sockets - je.ALL_SINISTER_JEWEL_SOCKET_IDS, key=int)
    for tier in ("early", "mid", "late", "chase"):
        rq = rp.UNIQUE_ROLL_POSITION_CAP[tier]
        cm_pen = float(
            max(
                int(ele_lo),
                min(int(ele_hi), math.floor(float(ele_lo) + (float(ele_hi) - float(ele_lo)) * float(rq) + 1e-9)),
            )
        )
        fc_pen = float(
            max(
                int(plo),
                min(int(phi), math.ceil(float(phi) - (float(phi) - float(plo)) * min(1.0, max(0.0, float(rq))) - 1e-9)),
            )
        )
        cmj = je.ControlledMetamorphosisJewel("small", non_sinister_sock, cm_pen, 0.0)
        fcj = je.FleshCrucibleJewel("Blood Magic", "less_mana", fc_pen, non_sinister_sock)
        assert cm_pen.is_integer() and fc_pen.is_integer()
        assert je.validate_jewel_mechanics(cmj) == []
        assert rp.validate_jewel_roll_realism(cmj, tier) == []
        assert je.validate_jewel_mechanics(fcj) == []
        assert rp.validate_jewel_roll_realism(fcj, tier) == []

    opt_src = Path("src/sebbuild_poe2/unified/optimizer.py").read_text(encoding="utf-8")
    assert "math.floor((float(ele_lo) + (float(ele_hi) - float(ele_lo)) * float(rq)) * 10.0) / 10.0" not in opt_src
    assert "_pval = round(float(_phi) - (float(_phi) - float(_plo)) * min(1.0, max(0.0, float(rq))), 1)" not in opt_src
