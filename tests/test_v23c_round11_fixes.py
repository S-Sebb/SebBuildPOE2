"""Round 11 regression tests covering Priority-1 mechanics, Blood parity, cache safety, and optimizer invariants."""

from __future__ import annotations

import copy

import jsonschema
import pytest

from sebbuild_poe2.core import _blood_bridge as bb
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import audit as ua
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import mmkp, sim, specs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue


def _base_state(build_id: str = "maa_sword", stage_name: str = "Late") -> sim.BuildState:
    spec = specs.MAA_SWORD_SPEC if build_id == "maa_sword" else specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage(stage_name)
    return sim.BuildState(spec=spec, stage=stage, shared_nodes=(spec.tree_root,), items={})


def _make_unique(name: str, slot: str, stage_name: str = "Chase") -> im.LiteralItem:
    stage = specs.MAA_SWORD_SPEC.stage(stage_name)
    vars_ = ue.synthesize_unique_variants(name, slot, stage, {})
    assert vars_, f"Failed to synthesize unique {name!r} for slot {slot!r}"
    return vars_[0][0]


def test_flask_recovery_rate_keeps_boss_total_constant() -> None:
    crw = mech.resolve_campaign_rewards()
    mf0 = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name="Mana Flask",
        base_name="Ultimate Mana Flask",
        ilvl=82,
        quality=0,
        computed_global={},
    )
    lf0 = im.LiteralItem(
        slot="LifeFlask1",
        rarity="Magic",
        name="Life Flask",
        base_name="Ultimate Life Flask",
        ilvl=82,
        quality=0,
        computed_global={},
    )
    loc_m, glob_m = {}, {}
    im.parse_mod_line("50% increased Flask Mana Recovery rate", False, False, loc_m, glob_m)
    assert glob_m == {"flask_mana_rec_rate_inc": 50.0}
    loc_l, glob_l = {}, {}
    im.parse_mod_line("50% increased Flask Life Recovery rate", False, False, loc_l, glob_l)
    assert glob_l == {"flask_life_rec_rate_inc": 50.0}
    mf_r = copy.copy(mf0)
    mf_r.computed_global = {"flask_mana_rec_rate_inc": 50.0}
    lf_r = copy.copy(lf0)
    lf_r.computed_global = {"flask_life_rec_rate_inc": 50.0}
    mb0, mc0, lb0, lc0 = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf0, "LifeFlask1": lf0},
        {},
        crw,
        {},
        gs={},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    mbr, mcr, lbr, lcr = sim._compute_flask_recovery_rates(
        {"ManaFlask1": mf_r, "LifeFlask1": lf_r},
        {},
        crw,
        {},
        gs={"flask_mana_rec_rate_inc": 50.0, "flask_life_rec_rate_inc": 50.0},
        mana_rec_mult=1.0,
        life_rec_mult=1.0,
        boss_dur_s=60.0,
    )
    assert mbr == pytest.approx(mb0, rel=1e-9)
    assert lbr == pytest.approx(lb0, rel=1e-9)
    assert mcr == pytest.approx(mc0 * 1.5, rel=1e-9)
    assert lcr == pytest.approx(lc0 * 1.5, rel=1e-9)


def test_saffells_frame_max_chaos_res_and_dustbloom_vaal_pact() -> None:
    st_sf = _base_state("maa_sword", "Late")
    sf = _make_unique("Saffell's Frame", "Offhand1", "Chase")
    helm = im.LiteralItem(
        slot="Helmet1",
        rarity="Rare",
        name="Max Block Helm",
        base_name="Ancestral Tiara",
        ilvl=82,
        quality=0,
        computed_global={"max_block_pct": 8.0},
    )
    st_base = copy.copy(st_sf)
    st_base.items = {"Offhand1": sf}
    st_with = copy.copy(st_sf)
    st_with.items = {"Offhand1": sf, "Helmet1": helm}
    ws0 = sim.resolve_character_stats(st_base, 1)
    ws1 = sim.resolve_character_stats(st_with, 1)
    assert ws1.max_chaos_res - ws0.max_chaos_res == pytest.approx(8.0, abs=1e-6)

    st_vp = _base_state("maa_sword", "Late")
    db_it = _make_unique("Dustbloom", "Belt1", "Chase")
    acuity = _make_unique("Atziri's Acuity", "Gloves1", "Chase")
    st_vp.items = {"Belt1": db_it, "Gloves1": acuity}
    ws_vp = sim.resolve_character_stats(st_vp, 1)
    assert ws_vp.leech_only_life_recovery is True
    assert ws_vp.life_regen_s == pytest.approx(0.0, abs=1e-9)


def test_flat_alias_normalization_and_widowhail_quiver() -> None:
    norm = sim._normalize_gear_global_stats({"flat_phys": 10.0, "flat_phys_min": 5.0, "flat_phys_max": 20.0})
    assert norm == {}
    jnorm: dict[str, float] = {}
    sim._normalize_jewel_stats({"flat_phys": 10.0, "flat_phys_min": 5.0, "flat_phys_max": 20.0}, jnorm)
    assert "glob_phys_min" not in jnorm and "glob_phys_max" not in jnorm

    st = _base_state("maa_sword", "Chase")
    bow = _make_unique("Widowhail", "Weapon1", "Chase")
    quiv = im.LiteralItem(
        slot="Offhand1",
        rarity="Rare",
        name="Alias Quiver",
        base_name="Broadhead Quiver",
        ilvl=82,
        quality=0,
        computed_global={"flat_phys_min": 10.0, "flat_phys_max": 20.0},
    )
    st.items = {"Weapon1": bow, "Offhand1": quiv}
    ws = sim.resolve_character_stats(st, 1)
    wh_scale = float(bow.computed_global.get("widowhail_quiver_eff_pct", 200.0) or 200.0) / 100.0
    assert ws.loadout.glob_phys[0] == pytest.approx(10.0 * (1.0 + wh_scale), rel=1e-6)
    assert ws.loadout.glob_phys[1] == pytest.approx(20.0 * (1.0 + wh_scale), rel=1e-6)
    assert "glob_phys_min" not in ws.gear_stats


def test_per_instance_eff_gem_lv_cache_and_prims_sig_invalidation() -> None:
    st = _base_state("maa_sword", "Late")
    ws = sim.resolve_character_stats(st, 1)
    eq = sim.EquippedSkill(name="Comet", gem_lv=18, quality=0, role="boss")
    sp = cat.load_skill_spec("Comet")
    lv0 = sim._effective_gem_lv(eq, sp, ws)
    ws.tree_stats["all_gem_lv"] = ws.tree_stats.get("all_gem_lv", 0.0) + 5.0
    ws.gear_stats["all_gem_lv"] = ws.gear_stats.get("all_gem_lv", 0.0) + 2.0
    assert sim._effective_gem_lv(eq, sp, ws) == lv0 + 7
    ws_copy = copy.copy(ws)
    assert ws_copy._eff_gem_lv_cache is not ws._eff_gem_lv_cache

    ws_p = sim.resolve_character_stats(st, 1)
    ws_p.equipped_prims = (
        (
            "Mock",
            {
                "type": "stat_per_stat",
                "params": {
                    "src_stat": "max_life",
                    "per_amount": 100.0,
                    "dst_stat": "spell_dmg_inc",
                    "dst_amount": 5.0,
                },
            },
        ),
    )
    t1 = sim._build_skill_hit_template(ws_p, eq)
    ws_p.equipped_prims = (
        (
            "Mock",
            {
                "type": "stat_per_stat",
                "params": {
                    "src_stat": "max_life",
                    "per_amount": 100.0,
                    "dst_stat": "spell_dmg_inc",
                    "dst_amount": 10.0,
                },
            },
        ),
    )
    t2 = sim._build_skill_hit_template(ws_p, eq)
    assert t2.base_g_inc > t1.base_g_inc


def test_blood_hit_pipeline_aof_trinity_and_lucky_unlucky_idempotence() -> None:
    eng = bb.load_blood_engine()
    if eng is None:
        pytest.skip("Blood engine unavailable")
    inp = bb.HitCoreInputC()
    for i in range(5):
        inp.b_min[i] = 0.0
        inp.b_max[i] = 100.0
    inp.b_min[4] = 0.0
    inp.b_max[4] = 0.0
    inp.inc_t[0] = inp.inc_t[1] = inp.inc_t[2] = inp.inc_t[3] = inp.inc_t[4] = 0.0
    inp.more_t[0] = inp.more_t[1] = inp.more_t[2] = inp.more_t[3] = inp.more_t[4] = 1.0
    inp.g_inc_tot = 0.0
    inp.global_more = 1.0
    inp.max_m_phys = 1.0
    inp.atk_time = 1.0
    inp.crit_dmg_mult = 1.0
    inp.hit_chance = 1.0
    inp.enemy_taken_mult = 1.0
    inp.eff_echo_mult = 1.0
    inp.extracted_impale_phys = 80.0
    inp.avatar_of_fire = 1
    inp.allow_trinity = 1
    inp.trinity_more_per_30 = 0.06
    out_aof = bb.eval_hit_core_blood(inp)
    assert out_aof is not None
    assert out_aof.pre[0] == 0.0 and out_aof.post[0] == 0.0
    assert out_aof.pre[1] == pytest.approx(50.0 * 1.20, rel=1e-9)

    inp_lk = bb.HitCoreInputC()
    for i in range(4):
        inp_lk.b_min[i] = 0.0
        inp_lk.b_max[i] = 100.0
        inp_lk.inc_t[i] = 0.0
        inp_lk.more_t[i] = 1.0
    inp_lk.inc_t[4] = 0.0
    inp_lk.more_t[4] = 1.0
    inp_lk.g_inc_tot = 0.0
    inp_lk.global_more = 1.0
    inp_lk.max_m_phys = 1.0
    inp_lk.atk_time = 1.0
    inp_lk.crit_dmg_mult = 1.0
    inp_lk.hit_chance = 1.0
    inp_lk.enemy_taken_mult = 1.0
    inp_lk.eff_echo_mult = 1.0
    inp_lk.phys_hits_lucky = 1
    inp_lk.lk_idxs_mask = 1
    inp_lk.uk_idxs_mask = 1 | 2
    inp_lk.lucky_crit_spell_w = 1.0
    out_lk = bb.eval_hit_core_blood(inp_lk)
    assert out_lk is not None
    # Multiple Lucky sources must not overpower Unlucky (max(1, 1) - 1 == 0 -> avg 50.0)
    assert out_lk.pre[0] == pytest.approx(50.0, rel=1e-9)
    assert out_lk.pre[1] == pytest.approx(50.0, rel=1e-9)
    assert out_lk.pre[2] == pytest.approx(200.0 / 3.0, rel=1e-9)


def test_curse_duration_by_level_and_flat_deflection_cannot_evade() -> None:
    st_c = _base_state("maa_sword", "Late")
    mon_c = sim._monster_for_context(st_c.stage, "boss")
    for glv, exp_dur in ((7, 8.2), (20, 9.0), (30, 9.8), (40, 10.4)):
        st_c.skills = (
            sim.EquippedSkill(name="Comet", role="boss"),
            sim.EquippedSkill(name="Vulnerability", gem_lv=glv, quality=0, role="curse"),
        )
        ws_c = sim.resolve_character_stats(st_c, 1)
        sel = sim._select_timeline_skills(st_c, ws_c, mon_c, "boss", 20.0, None)
        assert sel is not None and sel["curse_entries"], f"Missing curse_entries at lv={glv}"
        assert sel["curse_entries"][0]["dur_s"] == pytest.approx(exp_dur, abs=1e-6)

    st = _base_state("maa_sword", "Late")
    ws = sim.resolve_character_stats(st, 1)
    ws.flat_deflection_rating = 500.0
    ws.cannot_evade = True
    ws.tree_stats["deflect_rating_inc"] = 100.0
    dsum = sim._compute_defense_for_ws(st, ws)
    assert dsum.deflect_chance > 0.0

    ws_ev = sim.resolve_character_stats(st, 1)
    ws_ev.flat_deflection_rating = 500.0
    ws_ev.evasion_effective = 1000.0
    ws_ev.tree_stats["ev_to_deflect"] = 0.0
    ws_ev.tree_stats["deflect_rating_inc"] = 0.0
    d0 = sim._compute_defense_for_ws(st, ws_ev)
    ws_ev.tree_stats["deflect_rating_inc"] = 100.0
    d1 = sim._compute_defense_for_ws(st, ws_ev)
    assert d1.deflect_chance == pytest.approx(d0.deflect_chance, abs=1e-9)


def test_core_tree_graph_gem_meta_jewels_sustain_trade_economy() -> None:
    # Identity cache preserved & REF_TREE_PATH override honored
    r0 = tg.load_raw_tree()
    assert r0 is tg.load_raw_tree(tg.REF_TREE_PATH)

    # gem_meta checks obtainable_in_101 before TRIGGER_SPELL_META_HOSTS early return
    meta = gm.load_all_gem_meta()
    ok_adm, _ = gm.is_support_compatible_with_host(
        meta["Cast on Critical"],
        meta["Admixture"],
        meta_socketed_spells=(meta["Comet"],),
        check_poe2db_compatibility=True,
    )
    assert ok_adm is False

    # sustain_combat rolling 4.0s recent windows and monotonic reset after clear()
    tr = sc.AilmentTracker(
        ailment_threshold=100.0,
        poise_threshold=5000.0,
        boss_poise_mult=1.0,
        freeze_buildup_mult=1.0,
        freeze_dur_mult=1.0,
        chill_dur_mult=1.0,
        chill_mag_mult=1.0,
        shock_chance_mult=1.0,
        shock_val=0.2,
        ignite_chance_mult=1.0,
        bleed_chance=0.0,
        bleed_mag_mult=1.0,
        bleed_dur_mult=1.0,
        bleed_faster_mult=1.0,
        blind_chance_on_hit=0.0,
        blind_effect_mult=1.0,
        blind_dur=4.0,
        ignite_dur=5.0,
        shock_dur=8.0,
        track_echoing=True,
    )
    tr.on_hit_group(0.0, n_hits=1, total_dmg=1000.0, cold_dmg=1000.0, flags=sc.HitSourceFlags(is_player=True))
    tr.on_hit_group(5.0, n_hits=1, total_dmg=1000.0, cold_dmg=1000.0, flags=sc.HitSourceFlags(is_player=True))
    up_r = tr.integrate_uptimes(0.0, 10.0)
    assert up_r["agile_rec"] == pytest.approx(8.0, abs=1e-9)
    assert up_r["echoing_frost"] == pytest.approx(8.0, abs=1e-9)
    tr.on_hit_group(5.0, n_hits=1, total_dmg=1000.0, fire_dmg=1000.0, light_dmg=1000.0)
    tr.on_hit_group(1.0, n_hits=1, total_dmg=1000.0, fire_dmg=1000.0, light_dmg=1000.0)
    tr.shock_events.clear()
    tr.flam_events.clear()
    tr._prune(20.0)
    assert tr._shock_monotonic is True
    assert tr._flam_monotonic is True

    # Zealot's Oath upside projected
    assert "zealots_oath_es_regen" in psb.COMMON_SUSTAIN_KEYS
    assert "zealots_oath_es_regen" not in psb.EXPLICITLY_UNMODELED_PASSIVE_KEYS

    # progression WS3 support
    root = specs.MAA_SWORD_SPEC.tree_root
    raw_adj = tg.TreeGraph("Duelist", roots=(root,)).adj
    nb = next(iter(raw_adj[root]))
    errs = prog.validate_weapon_set_split([root, nb], [], [], root, raw_adj, max_ws_points=0, ws3_nodes=[nb])
    assert errs


def test_mmkp_topk_unique_primitives_gear_synth_export_audit_and_intel() -> None:
    # MMKP top_k > 1 keeps dominated candidate
    res = mmkp.solve_mmkp_topk(
        groups=[
            [
                mmkp.MMKPCandidate(cand_id="a", group_idx=0, value=10.0, cost=0.0, resources=(1.0,)),
                mmkp.MMKPCandidate(cand_id="b", group_idx=0, value=9.0, cost=0.0, resources=(1.0,)),
            ]
        ],
        resource_caps=(10.0,),
        top_k=2,
    )
    assert [int(r.indices[0]) for r in res] == [0, 1]

    # Unique primitives cultivated drops removed lines
    for nm, dead_sub in (
        ("Rathpith Globe", "spell_crit_inc"),
        ("Atziri's Acuity", "magnitude_inc"),
        ("The Covenant", "extra_life_cost_pct_mana"),
        ("Doryani's Prototype", "enemy_res_equals_yours"),
        ("The Vertex", "gem_or_equipment_no_attr_req"),
        ("Demon Stitcher", "extra_max_life_cost_pct"),
    ):
        st_c = _base_state("maa_sword", "Chase")
        vars_ = ue.synthesize_unique_variants(
            nm,
            "BodyArmour1"
            if nm in ("The Covenant", "Doryani's Prototype")
            else (
                "Helmet1"
                if nm == "The Vertex"
                else ("Gloves1" if nm in ("Atziri's Acuity", "Demon Stitcher") else "Offhand1")
            ),
            st_c.stage,
            {},
        )
        cult = [it for it, *_ in vars_ if it.computed_global.get("_unique_is_cultivated")]
        if not cult:
            continue
        slot_k = (
            "BodyArmour1"
            if nm in ("The Covenant", "Doryani's Prototype")
            else (
                "Helmet1"
                if nm == "The Vertex"
                else ("Gloves1" if nm in ("Atziri's Acuity", "Demon Stitcher") else "Offhand1")
            )
        )
        prims = up.extract_equipped_primitives({slot_k: cult[0]})
        assert not any(dead_sub in (str(p.get("type", "")), str(p.get("params", {}))) for _, p in prims), (
            f"{nm} kept removed primitive {dead_sub}: {prims}"
        )

    # Boots MS floor applies in balanced mode
    stage_c = specs.MAA_SWORD_SPEC.stage("Chase")
    boots_b = next(b for b in gs.all_legal_bases_for_slot("Boots1", stage_c) if b.base_name == "Blacksteel Sabatons")
    boots = gs.synthesize_optimal_rare(
        "Boots1",
        boots_b,
        stage_c,
        {"armour": 1.0, "evasion": 1.0, "life_flat": 1.0, "fire_res": 1.0, "inc_ms": 0.01},
        focus_mode="balanced",
    )
    assert boots.computed_global.get("inc_ms", 0.0) >= stage_c.min_boots_ms

    # export Maximum Spirit zh_TW spacing
    assert exp._loc_jewel_line("15% less Maximum Spirit", "zh_TW") == "15% 更少 最大精魂"

    # audit homonym context guard
    st_h = _base_state("maa_sword", "Late")
    st_h.skills = (sim.EquippedSkill(name="Comet", supports=("Elemental Confluence",), role="boss"),)
    res_h = sim.evaluate_build_state(st_h)
    sr_h = opt.UnifiedStageResult(
        stage_num=st_h.stage.stage_num,
        stage_name=st_h.stage.name,
        state=st_h,
        sim=res_h,
        search_metadata={},
    )
    findings_ctx: list[ua.AuditFinding] = []
    ua._audit_stage_doc_consistency(
        sr_h,
        {"description": "開啟元素匯流精魂技", "skills": []},
        findings_ctx,
        schema_validator=jsonschema.Draft202012Validator({}),
        skill_aliases=ua._known_skill_aliases(),
        unique_aliases={},
    )
    assert any(f.code == "STALE_PROSE_SKILL" for f in findings_ctx), (
        "Expected STALE_PROSE_SKILL for explicit skill usage phrase"
    )


def test_optimizer_round11_invariants() -> None:
    # dead_archetype_node_ids honors Crown of Eyes
    st_coe = _base_state("maa_sword", "Late")
    st_coe.items = {"Helmet1": _make_unique("Crown of Eyes", "Helmet1", "Chase")}
    dead_plain = opt.dead_archetype_node_ids(st_coe.spec, st_coe.skills)
    dead_coe = opt.dead_archetype_node_ids(st_coe.spec, st_coe.skills, items=st_coe.items)
    assert "4739" in dead_plain
    assert "4739" not in dead_coe

    # _build_mmkp_resource_caps does not double-count Weapon1 + Weapon2 or disable cap when 1 WS has res_override
    st_m = _base_state("maa_sword", "Late")
    w1 = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="W1",
        base_name="Bastard Sword",
        ilvl=82,
        quality=0,
        computed_global={"fire_res": 40.0},
    )
    w2 = im.LiteralItem(
        slot="Weapon2",
        rarity="Rare",
        name="W2",
        base_name="Bastard Sword",
        ilvl=82,
        quality=0,
        computed_global={"fire_res": 40.0},
    )
    st_m.items = {"Weapon1": w1, "Weapon2": w2}
    rm = sim.evaluate_build_state(st_m)
    caps_1, _ = opt._build_mmkp_resource_caps(st_m, rm, ["Weapon1"], st_m.stage)
    caps_12, _ = opt._build_mmkp_resource_caps(st_m, rm, ["Weapon1", "Weapon2"], st_m.stage)
    assert caps_12[0] == pytest.approx(caps_1[0], abs=1e-6)
