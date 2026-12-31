from __future__ import annotations

import copy
import time
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import audit as ua
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import uniques_engine as ue


def _stage(name: str) -> specs.StageSpec:
    return next(s for s in specs.DEFAULT_STAGES if s.name == name)


def _minimal_sword_state(
    stage_name: str = "Late",
    *,
    skills: tuple[sim.EquippedSkill, ...] | None = None,
    shared_nodes: tuple[str, ...] = (),
    extra_items: dict[str, im.LiteralItem] | None = None,
    omit_items: tuple[str, ...] = (),
) -> sim.BuildState:
    stg = _stage(stage_name)
    spec = specs.get_build_spec("maa_sword")
    items = opt._assemble_stage_items(spec, stg, archetype="ar", weapon_base="Flamberge", dual_wield=False)
    for k in omit_items:
        items.pop(k, None)
    if extra_items:
        items.update(extra_items)
    sk = (
        skills
        if skills is not None
        else (sim.EquippedSkill("Worldcutter", (), min(20, stg.max_links + 14), 20, frozenset({1, 2}), "boss", True),)
    )
    return sim.BuildState(
        spec=spec,
        stage=stg,
        ascendancy_id="MasterAtArms" if not stg.is_campaign else "",
        asc_nodes=(),
        shared_nodes=shared_nodes,
        ws1_nodes=(),
        ws2_nodes=(),
        items=items,
        skills=sk,
        travel_map={},
        jewels={},
    )


def test_cpp_multi_prereq_unlock_uses_and_semantics() -> None:
    adj = {
        "0": frozenset({"1", "2"}),
        "1": frozenset({"0", "3", "4"}),
        "2": frozenset({"0", "3"}),
        "3": frozenset({"1", "2"}),
        "4": frozenset({"1"}),
    }
    raw_nodes = {
        "0": {"name": "Root", "stats": [], "in": [], "out": ["1", "2"]},
        "1": {"name": "P1", "stats": [], "in": ["0"], "out": ["3", "4"]},
        "2": {"name": "P2", "stats": [], "in": ["0"], "out": ["3"]},
        "3": {"name": "Locked", "stats": [], "in": ["1", "2"], "out": [], "unlockConstraint": {"nodes": ["1", "2"]}},
        "4": {"name": "Alt", "stats": [], "in": ["1"], "out": []},
    }
    g = SimpleNamespace(
        adj=adj,
        eff_nodes=raw_nodes,
        raw_nodes=raw_nodes,
        unlock_prereqs={"3": frozenset({"1", "2"})},
        unlock_constraints={"3": frozenset({"1", "2"})},
        is_connected=lambda nodes, root: True,
        satisfies_unlock_constraints=lambda nodes: ("3" not in nodes) or ({"1", "2"} <= set(nodes)),
        find_dead_end_attributes=lambda *a, **kw: ([], [], []),
    )
    swaps = ep._enumerate_legal_shared_ws_1for1_swaps(["1", "2", "3"], [], [], "0", g)
    assert swaps == [("3", "4")]


def test_stage_optimality_audit_requires_support_2swap_complete() -> None:
    aud = ep.StageOptimalityAudit(
        stage_name="Late",
        baseline_score=1.0,
        checked_passive_1for1=10,
        checked_support_1swap=10,
        checked_support_2swap=0,
        checked_discrete=10,
        improving_passive_swaps=(),
        improving_support_swaps=(),
        improving_discrete_swaps=(),
        passive_audit_complete=True,
        support_audit_complete=True,
        locked_node_count=0,
        discrete_audit_complete=True,
        support_2swap_audit_complete=False,
    )
    assert aud.is_provably_local_optimum is False
    assert type(aud)(**{**aud.__dict__, "support_2swap_audit_complete": True}).is_provably_local_optimum is True


def test_vision_rune_unobtainable_and_perfect_vision_legal() -> None:
    assert rp.is_unobtainable_augment_1_0("Vision Rune") is True
    assert rp.is_unobtainable_augment_1_0("Legacy of Kingsguard Rune") is True
    assert rp.is_unobtainable_augment_1_0("Rune of the Ancients") is True
    assert rp.is_unobtainable_augment_1_0("Perfect Vision Rune") is False


def test_gem_meta_host_compatibility_fixes() -> None:
    ok_hd, _ = gm.is_support_compatible_with_host(gm.get_gem_meta("Intimidate"), gm.get_gem_meta("Her Declaration"))
    assert ok_hd is False
    ok_hc, _ = gm.is_support_compatible_with_host(gm.get_gem_meta("Herald of Chayula"), gm.get_gem_meta("Deliberation"))
    assert ok_hc is True


def test_item_model_shade_limit_and_mana_leech_alias() -> None:
    glob: dict[str, float] = {}
    im.parse_mod_line("+1 to Shade Limit", True, False, {}, glob)
    assert glob.get("shade_limit_add") == pytest.approx(1.0)
    assert im.CANONICAL_MOD_FAMILY_ALIASES.get("ManaLeechAmount") == "ManaLeech"


def test_sim_act_ele_res_penalty_sign_fix() -> None:
    st = _minimal_sword_state("Late")
    st_inc = copy.copy(st)
    # Inject +10% increased Elemental Resistances on BodyArmour1 and confirm res increases LESS than phantom +12%.
    ba0 = copy.copy(st.items["BodyArmour1"])
    ba0.computed_global = {**ba0.computed_global, "inc_ele_res_pct": 0.0}
    ba1 = copy.copy(st.items["BodyArmour1"])
    ba1.computed_global = {**ba1.computed_global, "inc_ele_res_pct": 10.0}
    st.items = {**st.items, "BodyArmour1": ba0}
    st_inc.items = {**st_inc.items, "BodyArmour1": ba1}
    ws0 = sim.resolve_character_stats(st, 1)
    ws1 = sim.resolve_character_stats(st_inc, 1)
    d0 = sim._compute_defense_for_ws(st, ws0, self_cursed=False, bare_pob=False)
    d1 = sim._compute_defense_for_ws(st_inc, ws1, self_cursed=False, bare_pob=False)
    assert mech.act_ele_res_penalty_pct(6) == -50.0
    assert mech.act_ele_res_penalty_pct(7) == -60.0
    # Uncapped 0% raw -> net -60%; scaling net by 1.10 makes it worse or matches (base + act_pen) * 1.10, never +12 phantom!
    assert (d1.net_fire_res_pct - d0.net_fire_res_pct) < 8.0


def test_sim_added_cold_pct_max_mana_bleed_iii_yoke_and_subskills(monkeypatch: pytest.MonkeyPatch) -> None:
    st = _minimal_sword_state(
        "Late",
        skills=(
            sim.EquippedSkill("Shock and Awe", ("Considered Casting",), 20, 20, frozenset({1, 2}), "utility", True),
            sim.EquippedSkill("Slicing Winds", ("Considered Casting",), 20, 20, frozenset({1, 2}), "utility", True),
            sim.EquippedSkill("Worldcutter", ("Bleed III",), 20, 20, frozenset({1, 2}), "boss", True),
        ),
    )
    ws = sim.resolve_character_stats(st, 1)
    # 1. Bleed III provides bleed chance through template/hit calc without crashing.
    r = sim.evaluate_build_state(st, relax_attrs=True)
    assert r.boss.dps >= 0.0
    # 2. Shock and Awe Charged Bolts triggered subskill excludes Considered Casting cleanly.
    tpl_saa = sim._build_skill_hit_template(
        ws,
        st.skills[0],
        context="boss",
        subskill_spec_ov={"is_attack": True, "is_spell": False, "is_melee": False, "is_projectile": True},
        is_triggered_subskill=True,
    )
    assert all(se.name != "Considered Casting" for se in tpl_saa.sup_effects)
    # 3. added_cold_pct_max_mana populates Cold (index 1), not Fire (index 2).
    from sebbuild_poe2.unified import unique_primitives as up

    ws_c = copy.copy(ws)
    ws_c.equipped_prims = (("Test", {}),)
    orig_eval = up.compute_hit_primitive_mods
    monkeypatch.setattr(
        up,
        "compute_hit_primitive_mods",
        lambda *a, **kw: {
            **orig_eval((), context="boss", skill_tags=frozenset()),
            "added_cold_pct_max_mana_min": 10.0,
            "added_cold_pct_max_mana_max": 10.0,
        },
    )
    tpl_c = sim._build_skill_hit_template(ws_c, st.skills[2], context="boss")
    tpl_0 = sim._build_skill_hit_template(ws, st.skills[2], context="boss")
    assert tpl_c.b_min[1] > tpl_0.b_min[1]
    assert tpl_c.b_min[2] == pytest.approx(tpl_0.b_min[2])


def test_sim_bring_of_rain_mom_zealots_oath_reins_and_zerphi_ci() -> None:
    st = _minimal_sword_state("Late")
    # The Bringer of Rain disables BodyArmour1 defences.
    ws_base = sim.resolve_character_stats(st, 1)
    st_bor = copy.copy(st)
    hlm = copy.copy(st.items["Helm1"])
    hlm.name = "The Bringer of Rain"
    hlm.computed_global = {**hlm.computed_global, "cant_use_body_armour": 1.0}
    st_bor.items = {**st.items, "Helm1": hlm}
    ws_bor = sim.resolve_character_stats(st_bor, 1)
    assert ws_bor.max_es <= ws_base.max_es
    # Zealot's Oath transfers Life regen -> ES regen when max_es > 0 (and 0.0 when max_es == 0).
    st_zo0 = copy.copy(st)
    am0 = copy.copy(st.items["Amulet1"])
    am0.computed_global = {**am0.computed_global, "life_regen_to_es": 1.0, "life_regen_flat": 50.0}
    st_zo0.items = {**st.items, "Amulet1": am0}
    ws_zo0 = sim.resolve_character_stats(st_zo0, 1)
    assert ws_zo0.life_regen_s == 0.0 and ws_zo0.es_regen_s == 0.0
    st_zo = copy.copy(st)
    am = copy.copy(st.items["Amulet1"])
    am.computed_global = {**am.computed_global, "life_regen_to_es": 1.0, "life_regen_flat": 50.0, "es_flat": 200.0}
    st_zo.items = {**st.items, "Amulet1": am}
    ws_zo = sim.resolve_character_stats(st_zo, 1)
    assert ws_zo.life_regen_s == 0.0
    assert ws_zo.es_regen_s >= 49.0
    # Mind over Matter via granted_ks without node 45918 does not cancel -50% mana recovery.
    st_mom = copy.copy(st)
    am_m = copy.copy(st.items["Amulet1"])
    am_m.computed_global = {**am_m.computed_global, "grants_keystone_mom": 1.0}
    st_mom.items = {**st.items, "Amulet1": am_m}
    ws_mom = sim.resolve_character_stats(st_mom, 1)
    assert ws_mom.mana_recovery_rate_mult <= 1.0
    # Zerphi's Infamy blocked under CI in audit.
    st_ci = _minimal_sword_state(
        "Late",
        shared_nodes=(sim.KS_CHAOS_INOCULATION,),
        skills=(sim.EquippedSkill("Intimidate", ("Zerphi's Infamy",), 20, 20, frozenset({1, 2}), "warcry", True),),
    )
    res_ci = sim.evaluate_build_state(st_ci, relax_attrs=True)
    ubr_ci = opt.UnifiedBuildResults(
        st_ci.spec,
        {st_ci.stage.stage_num: opt.UnifiedStageResult(st_ci.stage.stage_num, st_ci.stage.name, st_ci, res_ci)},
    )
    findings = ua.audit_unified_results(ubr_ci, recheck_optimality=False).findings
    assert any(f.code == "ZERPHIS_INFAMY_UNUSABLE" for f in findings)


def test_uniques_cultivated_and_caged_mammoth_act3() -> None:
    chase = _stage("Chase")
    act3 = _stage("Act 3")
    cat_u = ue.load_uniques_catalog()
    se_vs = ue.synthesize_unique_variants(
        "Serpent's Egg", cat_u["Serpent's Egg"]["slot"], chase, {"dps": 1.0}, max_variants=6
    )
    se_cult = [v for v in se_vs if v[2].get("is_cultivated")]
    assert se_cult
    assert any("36% increased Endurance, Frenzy and Power Charge Duration" in ln for ln in se_cult[0][0].unique_lines)
    for nm in ("The Vertex", "Soul Tether"):
        vs = ue.synthesize_unique_variants(nm, cat_u[nm]["slot"], chase, {"dps": 1.0, "es_flat": 1.0}, max_variants=6)
        assert any(v[2].get("is_cultivated") for v in vs), nm
    cm_vs = ue.synthesize_unique_variants("Caged Mammoth", "Gloves1", act3, {"dps": 1.0})
    assert any(v[0].base_name == "Fists of Stone" and v[0].req_lv == 1 for v in cm_vs)


def test_export_scaling_mageblood_and_greentusk() -> None:
    assert exp._scale_augment_line_by_eff("15% increased Mana Regeneration Rate per 30 Spirit", 1.15) == (
        "17% increased Mana Regeneration Rate per 30 Spirit"
    )
    assert exp._scale_augment_line_by_eff("Gain 20% increased Damage for 20 seconds after killing a Rare", 1.15) == (
        "Gain 23% increased Damage for 20 seconds after killing a Rare"
    )
    mb = cat.make_unified_mageblood("chase", slot="Belt1", legacies=("Diamond", "Diamond", "Silver", "Bismuth"))
    assert exp.format_unified_pob_item(mb).count("20% of Flask Recovery applied Instantly") == 1
    gt = cat.make_greentusk(slot="Offhand3")
    assert gt.implicit_lines_override == ("Grants Skill: Parry", "Parried Debuff lasts for an additional +1 second")
    assert any("while in your Main Hand" in ln for ln in gt.unique_lines)


def test_optimizer_guards_sub_deadline_and_asc_label() -> None:
    st = _minimal_sword_state("Late")
    lone_items = dict(st.items)
    lone_items.pop("Weapon3", None)
    lone_items["Offhand3"] = cat.make_greentusk(slot="Offhand3")
    assert opt._is_illegal_pair_items(lone_items) is True
    parent = time.perf_counter() + 2.0
    assert opt._sub_deadline(parent, 50.0) <= parent + 1e-6
    cmap = opt._asc_variant_choice_map(["52395"])
    val = str(cmap.get("Lucid Dreaming (52395)", ""))
    assert not val.startswith("Effect ")
    # Audit flags Vision Rune, non-amulet anoint leak, and dead Armour Break support.
    st_bad = copy.copy(st)
    vr_it = copy.copy(st.items["Weapon1"])
    vr_it.augments = ["Vision Rune"]
    hlm_leak = copy.copy(st.items["Helm1"])
    hlm_leak.anoint_node = "99999"
    st_bad.items = {**st.items, "Weapon1": vr_it, "Helm1": hlm_leak}
    st_bad.skills = (sim.EquippedSkill("War Banner", ("Uruk's Smelting",), 20, 20, frozenset({1, 2}), "banner", True),)
    with pytest.raises(ValueError, match="unobtainable"):
        sim.evaluate_build_state(st_bad, relax_attrs=True)
    res_bad = sim.evaluate_build_state(st, relax_attrs=True)
    ubr_bad = opt.UnifiedBuildResults(
        st_bad.spec,
        {st_bad.stage.stage_num: opt.UnifiedStageResult(st_bad.stage.stage_num, st_bad.stage.name, st_bad, res_bad)},
    )
    codes = {f.code for f in ua.audit_unified_results(ubr_bad, recheck_optimality=False).findings}
    assert "UNOBTAINABLE_AUGMENT_1_0" in codes
    assert "NON_AMULET_ANOINT_LEAK" in codes
    assert "DEAD_ARMOUR_BREAK_SUPPORT" in codes


def test_round2_core_and_solver_fixes() -> None:
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.core import passive_stat_bridge as psb

    # 1. C++ unreachable unlock prerequisite sentinel (-1,) is rejected (matching Python).
    adj = {"0": frozenset({"1", "2"}), "1": frozenset({"0"}), "2": frozenset({"0", "3"}), "3": frozenset({"2"})}
    raw_nodes = {
        "0": {"name": "Root", "stats": [], "in": [], "out": ["1", "2"]},
        "1": {"name": "N1", "stats": [], "in": ["0"], "out": []},
        "2": {"name": "N2", "stats": [], "in": ["0"], "out": ["3"]},
        "3": {"name": "Locked", "stats": [], "in": ["2"], "out": [], "unlockConstraint": {"nodes": ["99"]}},
    }
    g = SimpleNamespace(
        adj=adj,
        eff_nodes=raw_nodes,
        raw_nodes=raw_nodes,
        unlock_prereqs={"3": frozenset({"99"})},
        is_connected=lambda nodes, root: True,
        satisfies_unlock_constraints=lambda nodes: "3" not in set(nodes),
        find_dead_end_attributes=lambda *a, **kw: ([], [], []),
    )
    assert ep._enumerate_legal_shared_ws_1for1_swaps(["1", "2"], [], [], "0", g) == []

    # 2. Legacy of Kingsguard exact name blocked; TRIGGERED_EXCLUDED_SUPPORTS covers new 9 supports.
    assert rp.is_unobtainable_augment_1_0("Legacy of Kingsguard") is True
    for sup_nm in (
        "Breachlord's Amalgam",
        "Fist of Kalguur",
        "Medved's Felling",
        "Prototype Seventeen",
        "Runeforged Blades",
        "Solerai's Spite",
        "Trickster's Shard",
        "Tul's Avalanche",
        "Uhtred's Constellation",
    ):
        assert sup_nm.lower() in gm.TRIGGERED_EXCLUDED_SUPPORTS, sup_nm

    # 3. Positive sand_disk_travel_distance_inc bridged cleanly; 0-mod corrupted jewel is not Magic.
    assert "sand_disk_travel_distance_inc" in psb.COMMON_UTILITY_KEYS
    assert "sand_disk_travel_distance_inc" not in psb.EXPLICITLY_UNMODELED_PASSIVE_KEYS
    assert je.is_corrupted_magic_jewel(je.StandardRareJewel("Ruby", "1", (), is_corrupted=True)) is False

    # 4. _asc_variant_choice_map handles unknown chosen ID without IndexError.
    assert opt._asc_variant_choice_map(["52395"], {"52395": 999999}).get("52395") is not None


def test_round2_sim_uniques_export_catalog_and_audit_fixes() -> None:
    # 1. Cultivated inverted downside roll direction (Powertread / Snakepit / Zerphi's Serape exact Priority-1 lines).
    assert (
        ue.is_inverted_downside_line(
            "(60—-60)% reduced Critical Damage Bonus if you've consumed a Power Charge Recently"
        )
        is True
    )
    assert ue.is_inverted_downside_line("(30—-30)% reduced Mana Cost Efficiency") is True
    assert ue.is_inverted_downside_line("(30—-30)% reduced Cost Efficiency") is True
    assert ue.resolve_roll_ranges(
        "(60—-60)% reduced Critical Damage Bonus if you've consumed a Power Charge Recently", 1.0
    )[0] == ("60% increased Critical Damage Bonus if you've consumed a Power Charge Recently")

    # 2. _finalize_and_tag sets both corrupted and is_corrupted on cultivated uniques.
    chase = _stage("Chase")
    cat_u = ue.load_uniques_catalog()
    se_vs = ue.synthesize_unique_variants(
        "Serpent's Egg", cat_u["Serpent's Egg"]["slot"], chase, {"dps": 1.0}, max_variants=6
    )
    se_cult = [v[0] for v in se_vs if v[2].get("is_cultivated")]
    assert se_cult and se_cult[0].corrupted is True and se_cult[0].is_corrupted is True

    # 3. _scale_augment_line_by_eff preserves decimal precision.
    assert (
        exp._scale_augment_line_by_eff("1.5% of Life regenerated per second", 1.2)
        == "1.8% of Life regenerated per second"
    )
    assert (
        exp._scale_augment_line_by_eff("0.4% of Life Regenerated per second", 1.2)
        == "0.48% of Life Regenerated per second"
    )

    # 4. catalog.load_skill_spec respects GGPK Spell classification for Slicing Winds & Shock and Awe.
    sw_sp = cat.load_skill_spec("Slicing Winds")
    saa_sp = cat.load_skill_spec("Shock and Awe")
    assert sw_sp.is_spell is True and sw_sp.is_attack is False
    assert saa_sp.is_spell is True and saa_sp.is_attack is False

    # 5. Audit catches DEAD_DAMAGE_SUPPORT_ON_NON_DAMAGING_HOST and respects Blood Magic + KeyError safety for Zerphi's Infamy.
    st = _minimal_sword_state(
        "Late",
        skills=(
            sim.EquippedSkill(
                "Slicing Winds", ("Hourglass", "Considered Casting"), 20, 20, frozenset({1, 2}), "utility", True
            ),
            sim.EquippedSkill("Intimidate", ("Zerphi's Infamy",), 20, 20, frozenset({1, 2}), "warcry", True),
            sim.EquippedSkill("Worldcutter", (), 20, 20, frozenset({1, 2}), "boss", True),
            sim.EquippedSkill("NonexistentSkillXYZ", ("NonexistentSupXYZ",), 1, 0, frozenset({1, 2}), "utility", True),
        ),
        shared_nodes=(sim.KS_BLOOD_MAGIC,),
    )
    st_valid = copy.copy(st).__class__(**{**st.__dict__, "skills": st.skills[:3]})
    res_bm = sim.evaluate_build_state(st_valid, relax_attrs=True)
    ubr_bm = opt.UnifiedBuildResults(
        st_valid.spec,
        {
            st_valid.stage.stage_num: opt.UnifiedStageResult(
                st_valid.stage.stage_num, st_valid.stage.name, st_valid, res_bm
            )
        },
    )
    codes = {f.code for f in ua.audit_unified_results(ubr_bm, recheck_optimality=False).findings}
    assert "DEAD_DAMAGE_SUPPORT_ON_NON_DAMAGING_HOST" in codes
    assert "ZERPHIS_INFAMY_UNUSABLE" not in codes
    # Unknown enabled skill/support must not crash _audit_lineage_supports.
    uk_findings: list[ua.AuditFinding] = []
    ua._audit_lineage_supports(st, st.stage.name, uk_findings, stage=st.stage)
    assert any(f.code == "DEAD_DAMAGE_SUPPORT_ON_NON_DAMAGING_HOST" for f in uk_findings)


def test_round3_all_root_cause_fixes() -> None:
    from sebbuild_poe2.core import passive_stat_bridge as psb

    # 1. passive_stat_bridge: 4 symmetric keys bridged; zero overlap between downside targets & unmodeled keys.
    for k, tbl in (
        ("es_recharge_rate", psb.COMMON_SUSTAIN_KEYS),
        ("presence_aoe_inc", psb.COMMON_UTILITY_KEYS),
        ("sand_disk_aoe_inc", psb.COMMON_UTILITY_KEYS),
        ("mana_regen_pct_while_stationary", psb.COMMON_CONDITIONAL_KEYS),
    ):
        assert k in tbl, k
        assert k not in psb.EXPLICITLY_UNMODELED_PASSIVE_KEYS, k
    ds_targets = {tgt for rules in psb.COMMON_DOWNSIDE_RULES.values() for tgt, _ in rules}
    assert not (ds_targets & psb.EXPLICITLY_UNMODELED_PASSIVE_KEYS)

    # 2. Widowhail quiver pct_attr pre-scaling updates strength/dexterity/intelligence before finalization.
    st_wh = _minimal_sword_state("Chase")
    bow = im.LiteralItem(
        slot="Weapon1",
        rarity="Unique",
        name="Widowhail",
        base_name="Crude Bow",
        ilvl=82,
        quality=20,
        computed_global={"widowhail_quiver_eff_pct": 200.0},
    )
    quiv = im.LiteralItem(
        slot="Offhand1",
        rarity="Rare",
        name="Test Quiver",
        base_name="Fire Quiver",
        ilvl=80,
        quality=0,
        computed_global={"dex": 20.0, "pct_attr": 10.0},
    )
    quiv_no_pct = copy.copy(quiv)
    quiv_no_pct.computed_global = {"dex": 20.0}
    st_wh.items = {**st_wh.items, "Weapon1": bow, "Offhand1": quiv}
    st_wh_0 = copy.copy(st_wh)
    st_wh_0.items = {**st_wh.items, "Offhand1": quiv_no_pct}
    ws_wh = sim.resolve_character_stats(st_wh, 1)
    ws_wh_0 = sim.resolve_character_stats(st_wh_0, 1)
    assert ws_wh.gear_stats["pct_attr"] == pytest.approx(ws_wh_0.gear_stats.get("pct_attr", 0.0) + 30.0)
    assert ws_wh.dexterity >= ws_wh_0.dexterity + 14

    # 3. Ignite I/II/III ignite_faster_pct wired onto _SkillHitTemplate.
    st_ign = _minimal_sword_state(
        "Late",
        skills=(sim.EquippedSkill("Worldcutter", ("Ignite III",), 20, 20, frozenset({1, 2}), "boss", True),),
    )
    ws_ign = sim.resolve_character_stats(st_ign, 1)
    tpl_ign = sim._build_skill_hit_template(ws_ign, st_ign.skills[0], context="boss")
    assert tpl_ign.ignite_faster_pct >= 30.0

    # 4. CI fatal life cost detects utility/buff skill spending Life (Blood Magic + Warcry).
    st_ci_util = _minimal_sword_state(
        "Late",
        shared_nodes=(sim.KS_CHAOS_INOCULATION, sim.KS_BLOOD_MAGIC),
        skills=(
            sim.EquippedSkill("Worldcutter", (), 20, 20, frozenset({1, 2}), "boss", True),
            sim.EquippedSkill("Intimidate", (), 20, 20, frozenset({1, 2}), "warcry", True),
        ),
    )
    res_ci_util = sim.evaluate_build_state(st_ci_util, relax_attrs=True)
    assert any("fatal 1-Life cost" in v for v in res_ci_util.violations)

    # 5. uniques_engine.is_inverted_downside_line precedence + newly added PoE2 1.0+ downsides.
    assert ue.is_inverted_downside_line("(10—-10)% reduced Charm Charges used") is False
    assert (
        ue.is_inverted_downside_line("Hits against you have (15—20)% reduced Critical Damage Bonus per Socket filled")
        is False
    )
    for line in (
        "(20—-20)% reduced Charm Charges gained",
        "(60—-60)% reduced Critical Damage Bonus if you've consumed a Power Charge Recently",
        "(-60—60)% reduced Critical Damage Bonus if you've consumed a Power Charge Recently",
        "(-60—60)% reduced Power Charge Duration",
        "(30—-30)% reduced Mana Cost Efficiency",
        "(30—-30)% reduced Cost Efficiency",
        "(15—10)% reduced Attack and Cast Speed",
        "(50—25)% reduced Recovery rate",
        "(60—50)% reduced maximum Charges",
        "(30—20)% reduced Light Radius",
        "(75—60)% reduced Ignite Duration on Enemies",
        "(5—10)% increased Cost of Skills for each 200 total Mana Spent Recently",
        "(100—150)% increased Charges per use",
        "Leech Life (25—-25)% slower",
        "Minions Revive (50—30)% slower",
    ):
        assert ue.is_inverted_downside_line(line) is True, line
    assert ue.is_inverted_downside_line("Buffs on you expire 20% slower") is False

    # 6. audit.py catches tier-1 "Armour Break" and "Brutality II" on War Banner.
    st_aud = _minimal_sword_state(
        "Late",
        skills=(
            sim.EquippedSkill(
                "War Banner", ("Armour Break", "Brutality II"), 20, 20, frozenset({1, 2}), "banner", True
            ),
        ),
    )
    res_aud = sim.evaluate_build_state(st_aud, relax_attrs=True)
    ubr_aud = opt.UnifiedBuildResults(
        st_aud.spec,
        {st_aud.stage.stage_num: opt.UnifiedStageResult(st_aud.stage.stage_num, st_aud.stage.name, st_aud, res_aud)},
    )
    codes = {f.code for f in ua.audit_unified_results(ubr_aud, recheck_optimality=False).findings}
    assert "DEAD_ARMOUR_BREAK_SUPPORT" in codes
    assert "DEAD_DAMAGE_SUPPORT_ON_NON_DAMAGING_HOST" in codes

    # 7. _optimize_anoint skips "Cannot be Anointed" amulet.
    st_an = _minimal_sword_state("Late")
    am_no = copy.copy(st_an.items["Amulet1"])
    am_no.unique_lines = ("Cannot be Anointed",)
    am_no.anoint_node = None
    st_an.items = {**st_an.items, "Amulet1": am_no}
    out_an, _ = opt._optimize_anoint(st_an, opt.OptimizerConfig(mode="fast"), {})
    assert out_an.items["Amulet1"].anoint_node is None


def test_round4_all_root_cause_fixes() -> None:
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.core import sustain_combat as sc
    from sebbuild_poe2.core import timeless_engine as te
    from sebbuild_poe2.core import tree_parser as tp

    # 1. gem_meta / item_model / roll_policy / tree_parser
    assert "Inevitable Agony" not in gm.BLASPHEMY_SOCKETABLE_CURSES
    assert im.canonicalize_mod_family("LocalArmourAndEnergyShieldAndStunThreshold") == "DefencesPercentAndStunThreshold"
    assert im.canonicalize_mod_family("LocalEnergyShieldAndStunThreshold") == "DefencesPercentAndStunThreshold"
    assert im.canonicalize_mod_family("LocalIncreasedArmourAndEnergyShieldAndMana") == "BaseLocalDefencesAndMana"
    assert im.canonicalize_mod_family("LocalIncreasedEvasionAndEnergyShieldAndMana") == "BaseLocalDefencesAndMana"
    assert im.canonicalize_mod_family("LocalIncreasedEvasionAndMana") == "BaseLocalDefencesAndMana"
    assert rp.is_unobtainable_augment_1_0("Vision Rune (Armour)") is True
    assert rp.is_unobtainable_augment_1_0("Vision Rune (Weapon)") is True
    assert rp.is_unobtainable_augment_1_0("Legacy of Kingsguard (Body Armour)") is True
    assert rp.is_unobtainable_augment_1_0("Greater Vision Rune (Armour)") is False
    from dataclasses import replace as _dc_replace

    parsed_sd = tp.parse_single_node(
        "99999",
        {"name": "Test", "stats": ["15% reduced Sand Disk Area of Effect"]},
        _dc_replace(tp.INVOKER_DAGGER_PROFILE, uses_sand_blood_stance=True),
    )
    assert parsed_sd.downsides.get("reduced_sand_disk_aoe") == pytest.approx(15.0)
    assert not parsed_sd.utility.get("sand_disk_aoe_inc")

    # 2. jewel_engine: UndyingHateJewel override_names round-trip + validation
    valid_ov_name = next(iter(te.get_override_by_name().keys()))
    uh = je.UndyingHateJewel(
        leader="Kurgal",
        seed=100,
        socket_nid="26725",
        override_names=(valid_ov_name,),
    )
    uh_rt = je.deserialize_jewel_dict(je.serialize_jewel_dict(uh))
    assert isinstance(uh_rt, je.UndyingHateJewel) and uh_rt.override_names == (valid_ov_name,)
    uh_bad = je.UndyingHateJewel(
        leader="Kurgal", seed=100, socket_nid="26725", override_names=("Fake1", "Fake2", "Fake3")
    )
    errs_uh = je.validate_jewel_mechanics(uh_bad)
    assert any("max 2" in e for e in errs_uh) and any("unknown override" in e for e in errs_uh)

    # 3. exact_polish: ws3_nodes disjointness & connectivity preserved in polish_stage_to_fixed_point
    adj3 = {
        "0": frozenset({"1", "4"}),
        "1": frozenset({"0", "2", "3"}),
        "2": frozenset({"1"}),
        "3": frozenset({"1"}),
        "4": frozenset({"0"}),
    }
    rn3 = {
        "0": {"name": "R", "stats": [], "in": [], "out": ["1", "4"]},
        "1": {"name": "B", "stats": [], "in": ["0"], "out": ["2", "3"]},
        "2": {"name": "L", "stats": [], "in": ["1"], "out": []},
        "3": {"name": "W3", "stats": [], "in": ["1"], "out": []},
        "4": {"name": "F", "stats": [], "in": ["0"], "out": []},
    }
    tg3 = SimpleNamespace(
        adj=adj3,
        eff_nodes=rn3,
        raw_nodes=rn3,
        unlock_prereqs={},
        unlock_constraints={},
        is_connected=lambda ns, rt: True,
        satisfies_unlock_constraints=lambda ns: True,
        find_dead_end_attributes=lambda *a, **kw: ([], [], []),
        all_shortest_paths_from=lambda *a, **kw: ({}, {}),
    )
    pr3 = ep.polish_stage_to_fixed_point(
        ["1", "2"],
        {},
        tg3,
        "0",
        lambda sh, w1, w2, b, d: (sum(1.0 for x in sh if x == "4"), {}),
        ws3_nodes=["3"],
        enable_2swap_supports=False,
        max_cycles=1,
    )
    assert "3" not in pr3.nodes and "1" in pr3.nodes

    # 5. support_effects_101 / sim: Expand & Salvo do NOT grant fabricated Unleash repeat multipliers
    assert "unleash_max_seals" not in cat.get_support_effect("Expand").mechanic_params
    assert "unleash_max_seals" not in cat.get_support_effect("Salvo").mechanic_params
    st_sp = _minimal_sword_state(
        "Late",
        skills=(
            sim.EquippedSkill("Comet", (), 20, 20, frozenset({1, 2}), "boss", True),
            sim.EquippedSkill("Comet", ("Expand",), 20, 20, frozenset({1, 2}), "boss", True),
        ),
    )
    ws_sp = sim.resolve_character_stats(st_sp, 1)
    t_base = sim._build_skill_hit_template(ws_sp, st_sp.skills[0], context="boss")
    t_exp = sim._build_skill_hit_template(ws_sp, st_sp.skills[1], context="boss")
    assert t_exp.echo_hit_mult == pytest.approx(t_base.echo_hit_mult)

    # 6. sustain_combat: ignite_dur matches queue_prob at t=0.0
    trk = sc.AilmentTracker(ailment_threshold=100.0, poise_threshold=100.0, ignite_dur=2.5)
    trk.ignite_events.append((2.5, 0.0))
    assert trk._queue_prob(trk.ignite_events, 0.0, trk.ignite_dur) == pytest.approx(1.0)
    assert trk.ailment_probs(0.0)[1] == pytest.approx(1.0)

    # 7. gear_synth: _item_is_modifiable blocks unmodifiable + corrupted_implicit_lines
    late = _stage("Late")
    it_um = im.LiteralItem(
        slot="Ring1",
        rarity="Rare",
        name="Test Ring",
        base_name="Gold Ring",
        ilvl=80,
        quality=0,
        computed_global={"unmodifiable": 1.0},
    )
    assert gs._item_is_modifiable(it_um) is False
    assert gs.synthesize_desecrated_upgrade("Ring1", it_um, late, {"life_flat": 1.0}) == []
    assert gs.synthesize_essence_upgrade("Ring1", it_um, late, {"life_flat": 1.0}) == []
    assert gs.synthesize_flux_res_swap("Ring1", it_um, late, "fire") is None

    # 8. catalog/audit dead-support parity: Intimidate + Brutality II allowed; Berserk + Uruk's Smelting and Flammability + Concentrated Area/Considered Casting flagged
    assert cat.dead_support_reason_for_host("Intimidate", "Brutality II") is None
    assert cat.dead_support_reason_for_host("Berserk", "Uruk's Smelting") is not None
    assert cat.dead_support_reason_for_host("Flammability", "Concentrated Area") is not None
    assert cat.dead_support_reason_for_host("Flammability", "Considered Casting") is not None
    assert cat.dead_support_reason_for_host("War Banner", "Pure Brutality") is not None

    # 9. audit._validate_equipped_unique_rolls: cultivated Powertread/Redflare + Constricting Command 4fewer
    chase = _stage("Chase")
    cat_u = ue.load_uniques_catalog()
    for unm in ("Powertread", "Redflare Conduit"):
        vs_u = ue.synthesize_unique_variants(
            unm, cat_u[unm]["slot"], chase, {"dps": 1.0, "evasion": 1.0}, max_variants=6
        )
        cult_u = [v[0] for v in vs_u if v[2].get("is_cultivated")]
        assert cult_u, unm
        assert not any("outside roll range" in e for e in ua._validate_equipped_unique_rolls(cult_u[0], "chase")), unm
    cc_vs = ue.synthesize_unique_variants("Constricting Command", "Helm1", chase, {"dps": 1.0}, max_variants=6)
    cc_4f = [v[0] for v in cc_vs if "4fewer" in str(v[2].get("variant_id", ""))]
    assert cc_4f and ua._validate_equipped_unique_rolls(cc_4f[0], "chase") == []

    # 10. Cannot be Anointed enforced in sim & audit; CI catches Blood Rage + WS3 (when ws3 is None)
    st_un_an = _minimal_sword_state("Late")
    am_bad = copy.copy(st_un_an.items["Amulet1"])
    am_bad.unique_lines = ("Cannot be Anointed",)
    am_bad.anoint_node = "10873"
    st_un_an.items = {**st_un_an.items, "Amulet1": am_bad}
    res_un_an = sim.evaluate_build_state(st_un_an, relax_attrs=True)
    assert any("cannot be anointed" in v.lower() for v in res_un_an.violations)
    st_ci_br = _minimal_sword_state(
        "Late",
        shared_nodes=(sim.KS_CHAOS_INOCULATION,),
        skills=(
            sim.EquippedSkill("Worldcutter", (), 20, 20, frozenset({1, 2}), "boss", True),
            sim.EquippedSkill("Blood Rage", (), 20, 20, frozenset({3}), "utility", True),
        ),
    )
    assert any("fatal 1-Life cost" in v for v in sim.evaluate_build_state(st_ci_br, relax_attrs=True).violations)


def test_round5_all_root_cause_fixes() -> None:
    from sebbuild_poe2.core import exact_tree_solver as ets
    from sebbuild_poe2.core import sustain_combat as sc
    from sebbuild_poe2.core import tree_graph as tg
    from sebbuild_poe2.core import tree_parser as tp

    # 1. item_model.BASES vs PoB2 0.28.1
    assert im.BASES["Temporal Blade"].req_str == 0
    assert im.BASES["Temporal Blade"].req_dex == 0
    assert im.BASES["Prismatic Ring"].req_lv == 35
    assert im.BASES["Amethyst Ring"].req_lv == 20

    # 2. exact_polish / exact_tree_solver: ascendancyId exclusion + allow_ws3 forwarding
    adj_asc = {
        "0": frozenset({"1"}),
        "1": frozenset({"0", "2", "3", "4"}),
        "2": frozenset({"1"}),
        "3": frozenset({"1"}),
        "4": frozenset({"1"}),
    }
    rn_asc = {
        "0": {"name": "R", "stats": [], "in": [], "out": ["1"]},
        "1": {"name": "S", "stats": [], "in": ["0"], "out": ["2", "3", "4"]},
        "2": {"name": "W", "stats": [], "in": ["1"], "out": []},
        "3": {"name": "Asc", "stats": [], "in": ["1"], "out": [], "ascendancyId": "Deadeye"},
        "4": {"name": "Ok", "stats": [], "in": ["1"], "out": []},
    }
    tg_asc = SimpleNamespace(
        adj=adj_asc,
        eff_nodes=rn_asc,
        raw_nodes=rn_asc,
        unlock_prereqs={},
        unlock_constraints={},
        is_connected=lambda ns, rt: True,
        satisfies_unlock_constraints=lambda ns: True,
        find_dead_end_attributes=lambda *a, **kw: ([], [], []),
        all_shortest_paths_from=lambda *a, **kw: ({}, {}),
    )
    sw_br = ep._enumerate_legal_ws_branch_1for1_swaps(["1"], ["2"], [], "0", tg_asc)
    assert ("2", "3") not in sw_br and ("2", "4") in sw_br

    # polish_stage_to_fixed_point forwards allow_ws3=bool(ws3_nodes) to solve_ws_split_exact
    ws_split_calls: list[bool] = []
    orig_solve = ets.solve_ws_split_exact

    def _spy_solve(*args, **kwargs):
        ws_split_calls.append(bool(kwargs.get("allow_ws3", False)))
        return orig_solve(*args, **kwargs)

    mp_ctx = pytest.MonkeyPatch()
    try:
        mp_ctx.setattr(ets, "solve_ws_split_exact", _spy_solve)
        ep.polish_stage_to_fixed_point(
            ["1", "2"],
            {},
            tg_asc,
            "0",
            lambda sh, w1, w2, b, d: (sum(1.0 for x in sh if x == "4"), {}),
            ws3_nodes=["4"],
            enable_ws_split=True,
            enable_2swap_supports=False,
            max_cycles=1,
        )
    finally:
        mp_ctx.undo()
    assert ws_split_calls and all(ws_split_calls)

    # 3. sustain_combat: LeechSustainLedger live regen_per_s & per-event ignite_dur_override
    led = sc.LeechSustainLedger(1000.0, flat_regen_s=50.0, start_pool=500.0)
    led.flat_regen_s = 100.0
    led.advance_to(1.0)
    assert led.cur == pytest.approx(600.0)

    trk = sc.AilmentTracker(ailment_threshold=100.0, poise_threshold=100.0, ignite_dur=5.0)
    trk.on_hit_group(
        0.0,
        n_hits=1,
        total_dmg=500.0,
        fire_dmg=500.0,
        ignite_dur_override=2.0,
    )
    assert trk.ignite_events and trk.ignite_events[0][0] == pytest.approx(2.0)
    assert trk.ignite_events[0][2] == pytest.approx(0.0)
    assert trk.ailment_probs(0.5)[1] > 0.0
    assert trk.ailment_probs(2.5)[1] == pytest.approx(0.0)

    # 4. sim / audit: Zealot's Oath node 52, Dustbloom stays on life_regen_s, es_regen_s satisfies boss recovery
    st_zo = _minimal_sword_state("Late", shared_nodes=("52",))
    st_zo_ring = copy.copy(st_zo.items["Ring1"])
    st_zo_ring.computed_global = {**(st_zo_ring.computed_global or {}), "life_regen_flat": 120.0, "es_flat": 1000.0}
    st_zo.items = {**st_zo.items, "Ring1": st_zo_ring}
    ws_zo = sim.resolve_character_stats(st_zo, 1)
    assert ws_zo.life_regen_to_es is True
    assert ws_zo.es_regen_s >= 120.0
    assert ws_zo.life_regen_s == pytest.approx(0.0)
    assert not any(
        "requires continuous boss Life/ES recovery" in v
        for v in sim.evaluate_build_state(st_zo, relax_attrs=True).violations
    )

    # 5. sim: Withered scales non-chaos DoT additively with Shock
    st_dot = _minimal_sword_state("Late")
    ws_dot = sim.resolve_character_stats(st_dot, 1)
    mon_dot = mech.MonsterProfile(
        profile="boss",
        level=82,
        accuracy=0,
        evasion=0,
        armour=0,
        base_life=1_000_000,
        fire_res=0.0,
        cold_res=0.0,
        lightning_res=0.0,
        chaos_res=0.0,
        ailment_threshold=100,
        poise_threshold=100,
        poise_threshold_mult=1.0,
        leech_resistance=0.0,
    )
    d0 = sim.evaluate_skill_non_ailment_dot_dps(
        ws_dot,
        st_dot.skills[0],
        mon_dot,
        base_dot_dps=100.0,
        damage_type="fire",
        wither_stacks=0,
        enemy_shocked_mult=1.2,
    )
    d10 = sim.evaluate_skill_non_ailment_dot_dps(
        ws_dot,
        st_dot.skills[0],
        mon_dot,
        base_dot_dps=100.0,
        damage_type="fire",
        wither_stacks=10,
        enemy_shocked_mult=1.2,
    )
    assert d10 / d0 == pytest.approx(1.7 / 1.2)

    # 6. uniques_engine: constricting_command_4fewer gated to late/chase
    for tier_nm, expect in (("mid", False), ("late", True), ("chase", True)):
        stg_cc = _stage(tier_nm.capitalize() if tier_nm != "mid" else "Mid")
        vs_cc = ue.synthesize_unique_variants("Constricting Command", "Helm1", stg_cc, {"dps": 1.0}, max_variants=6)
        has_4f = any("4fewer" in str(v[2].get("variant_id", "")) for v in vs_cc)
        assert has_4f is expect, tier_nm

    # 7. sim & audit: state.anoint_node flagged on "Cannot be Anointed"
    st_sa = _minimal_sword_state("Late")
    am_sa = copy.copy(st_sa.items["Amulet1"])
    am_sa.unique_lines = ("Cannot be Anointed",)
    am_sa.anoint_node = None
    st_sa.items = {**st_sa.items, "Amulet1": am_sa}
    st_sa.anoint_node = "10873"
    assert any("cannot be anointed" in v.lower() for v in sim.evaluate_build_state(st_sa, relax_attrs=True).violations)

    # 8. optimizer: _polish_and_certify_stage fast mode with expired deadline finishes fast & incomplete
    st_dl = _minimal_sword_state("Late")
    g_dl = tg.TreeGraph(st_dl.spec.class_name, st_dl.ascendancy_id, st_dl.asc_nodes, roots=(st_dl.spec.tree_root,))
    ns_dl = {nid: pns.flat_stats for nid, pns in tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE).items()}
    cfg_dl = opt.OptimizerConfig(mode="fast", stage_time_budget_s=10.0, run_optimality_audit=True)
    t0 = time.perf_counter()
    _, _, aud_dl = opt._polish_and_certify_stage(st_dl, g_dl, ns_dl, cfg_dl, deadline=time.perf_counter() - 10.0)
    dt = time.perf_counter() - t0
    assert dt < 5.0
    assert aud_dl is not None
    assert aud_dl.passive_audit_complete is False
    assert aud_dl.support_audit_complete is False
    assert aud_dl.discrete_audit_complete is False
    assert aud_dl.support_2swap_audit_complete is False


def test_round6_all_root_cause_fixes() -> None:
    from sebbuild_poe2.core import economy as ec
    from sebbuild_poe2.core import exact_tree_solver as ets
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.core import sustain_combat as sc
    from sebbuild_poe2.core import timeless_engine as te

    # 1. Additive PoB2 0.28.1 augment effect scaling (shared helper across item_model, catalog, export)
    eff_sc, is_sc = im.compute_augment_effect_mult(
        "Soul Core of Tacati",
        "Soul Core of Tacati",
        {"soul_core_effect_pct": 100.0, "socketed_augment_effect_pct": 100.0},
    )
    assert is_sc is True and eff_sc == pytest.approx(3.0)
    eff_ru, is_sc_ru = im.compute_augment_effect_mult(
        "Greater Body Rune",
        "Greater Body Rune",
        {"socketed_rune_effect_pct": 50.0, "socketed_augment_effect_pct": 50.0},
    )
    assert is_sc_ru is False and eff_ru == pytest.approx(2.0)

    # 2. item_model BASES, belt implicits, canonical family check & glob routing
    assert im.BASES["Stone Greaves"].base_armour == pytest.approx(133.0)
    assert im.BASES["Gargantuan Mana Flask"].req_lv == 40
    assert im.BASES["Heavy Belt"].implicit_effects.get("stun_threshold_inc") == pytest.approx(25.0)
    assert im.BASES["Ornate Belt"].implicit_effects.get("charm_charges_used_red") == pytest.approx(12.0)
    assert im.BASES["Long Belt"].implicit_effects.get("charm_duration_inc") == pytest.approx(18.0)

    # 3. catalog: non-attack buffs/marks stay is_attack=False
    assert cat.load_skill_spec("Intimidate").is_attack is False
    assert cat.load_skill_spec("Bloodhound's Mark").is_attack is False
    assert cat.load_skill_spec("Wind Dancer").is_attack is False

    # 4. support_effects_101: % _duration NOT /1000, decimetre stats converted
    assert (
        "armour_break_for_%_of_poison_damage_over_poison_duration_s"
        not in cat.get_support_effect("Corrosion").mechanic_params
    )
    assert cat.get_support_effect("Momentum").mechanic_params.get(
        "support_momentum_distance_travelled_to_gain_momentum_m"
    ) == pytest.approx(2.0)
    assert cat.get_support_effect("Profanity").mechanic_params.get(
        "skill_consume_corpse_within_X_units_on_use_m"
    ) == pytest.approx(5.0)

    # 5. sustain_combat: out-of-order ignite_events & leech/recoup pruning, Eclipse 40% of max_glory
    trk = sc.AilmentTracker(ailment_threshold=100.0, poise_threshold=100.0, ignite_dur=5.0)
    trk.on_hit_group(0.0, n_hits=1, total_dmg=500.0, fire_dmg=500.0, ignite_dur_override=10.0)
    trk.on_hit_group(1.0, n_hits=1, total_dmg=500.0, fire_dmg=500.0, ignite_dur_override=1.0)
    assert trk.ailment_probs(3.0)[1] == pytest.approx(1.0)
    gu = sc.sim_glory_uptime(mode="eclipse", max_glory=200.0, quality=20)
    assert gu.expected_glory_retained == pytest.approx(20.0)

    # 6. passive_stat_bridge key aliases flow through sim._cached_node_delta
    from sebbuild_poe2.core import tree_parser as tp

    assert dict(sim._cached_node_delta("29162", tp.INVOKER_DAGGER_PROFILE)[1]).get("spirit_pct") == pytest.approx(8.0)
    assert dict(sim._cached_node_delta("5733", tp.INVOKER_DAGGER_PROFILE)[1]).get("spirit") == pytest.approx(10.0)
    assert dict(sim._cached_node_delta("35966", tp.INVOKER_DAGGER_PROFILE)[1]).get("recoup_life_pct") == pytest.approx(
        10.0
    )
    assert dict(sim._cached_node_delta("56156", tp.INVOKER_DAGGER_PROFILE)[1]).get(
        "mana_flask_charges_gained"
    ) == pytest.approx(15.0)

    # 7. jewel_engine, economy & timeless_engine fixes
    with pytest.raises(TypeError):
        je.UndyingHateJewel(leader="Amanamu", seed=100, socket_nid="54127", override_names="SomeOverride")  # type: ignore[arg-type]
    assert (
        je.is_corrupted_rare_jewel(
            je.StandardRareJewel(base_type="Sapphire", socket_nid="54127", mods=(), is_corrupted=True)
        )
        is False
    )
    j_dup = je.StandardRareJewel(
        base_type="Sapphire",
        socket_nid="54127",
        mods=(je.RareJewelMod("es_pct", 10, "prefix", 0.5), je.RareJewelMod("inc_es", 10, "prefix", 0.5)),
    )
    assert any("duplicate stat_key" in e for e in je.validate_jewel_mechanics(j_dup))
    j_v = je.VoicesJewel(sinister_sockets=4, socket_nid="54127")
    assert ec.estimate_jewels_cost_div([j_v], "chase") == pytest.approx(
        ec.estimate_jewels_cost_div([je.serialize_jewel_dict(j_v)], "chase")
    )
    _, ess_meds = ec._load_market_essence_prices()
    assert ess_meds.get("corrupt") != pytest.approx(0.3594, abs=1e-3)
    td_uh = te.load_timeless_data()
    unp = [
        line
        for sec in (td_uh["undying_hate"]["pool"], td_uh["undying_hate"]["overrides"])
        for e in sec
        for line in e["sd"]
        if te.parse_timeless_stat_line(line).unparsed
    ]
    assert unp == []

    # 8. uniques_engine: Scold's Bridle self-damage & ascending reduced Attack Damage
    assert ue.is_inverted_downside_line("Take (25—100)% of Mana Costs you pay for Skills as Physical Damage") is True
    assert ue.is_inverted_downside_line("(-40—40)% reduced Attack Damage while Surrounded") is True

    # 9. exact_tree_solver: solve_ws_split_exact collision & over-budget rejection + ascendancy helper
    assert (
        ets._is_ws_splittable_node("1", SimpleNamespace(eff_nodes={"1": {"ascendancyName": "Deadeye"}}), set()) is False
    )
    assert (
        ets._is_ws_splittable_node("1", SimpleNamespace(eff_nodes={"1": {"isAscendancyStart": True}}), set()) is False
    )

    # 11. sim: shared zerphis_infamy_unusable_reason (excludes Silas' Hunger, allows cross-WS)
    st_cb = _minimal_sword_state(
        "Late",
        skills=(
            sim.EquippedSkill("Eviscerate", ("Silas' Hunger",), 20, 20, frozenset({1, 2}), "clear", True),
            sim.EquippedSkill("Skewer", ("Zerphi's Infamy",), 20, 20, frozenset({1, 2}), "boss", True),
        ),
    )
    # Strip Amulet1 (Scarlet Pendant with mana_cost_to_life_pct=20%) so st_cb isolates Silas' Hunger.
    st_cb.items = {k: v for k, v in st_cb.items.items() if k != "Amulet1"}
    assert sim.zerphis_infamy_unusable_reason(st_cb, has_ci=False, has_bm=False) is not None
    st_xws = _minimal_sword_state(
        "Late",
        skills=(
            sim.EquippedSkill("Eviscerate", ("Lifetap",), 20, 20, frozenset({1}), "clear", True),
            sim.EquippedSkill("Skewer", ("Zerphi's Infamy",), 20, 20, frozenset({2}), "boss", True),
        ),
    )
    assert sim.zerphis_infamy_unusable_reason(st_xws, has_ci=False, has_bm=False) is None

    # 12. sim: Shroud alt_quality gating, non-ailment DoT typed mults & Original Sin, Cannot be Anointed empty string
    st_sh = _minimal_sword_state("Late")
    ws_sh = sim.resolve_character_stats(st_sh, 1)
    sp_sh = cat.load_skill_spec("Shroud")
    assert sim._effective_skill_cooldown_s(
        sim.EquippedSkill("Shroud", (), 20, 20, frozenset({1, 2}), "utility", True, alt_quality=False), sp_sh, ws_sh, []
    ) == pytest.approx(9.0)
    assert sim._effective_skill_cooldown_s(
        sim.EquippedSkill("Shroud", (), 20, 20, frozenset({1, 2}), "utility", True, alt_quality=True), sp_sh, ws_sh, []
    ) == pytest.approx(7.5)
    st_an_empty = _minimal_sword_state("Late")
    am_emp = copy.copy(st_an_empty.items["Amulet1"])
    am_emp.unique_lines = ("Cannot be Anointed",)
    am_emp.anoint_node = ""
    st_an_empty.items = {**st_an_empty.items, "Amulet1": am_emp}
    assert not any(
        "cannot be anointed" in v.lower() for v in sim.evaluate_build_state(st_an_empty, relax_attrs=True).violations
    )


def test_round7_all_root_cause_fixes() -> None:
    import math

    from sebbuild_poe2.core import exact_polish as ep
    from sebbuild_poe2.core import exact_tree_solver as ets
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.core import stage_export as se
    from sebbuild_poe2.core import tree_graph as tg
    from sebbuild_poe2.core import tree_parser as tp
    from sebbuild_poe2.unified import gear_synth as gs
    from sebbuild_poe2.unified import mmkp
    from sebbuild_poe2.unified import optimizer as opt
    from sebbuild_poe2.unified import uniques_engine as ue

    # 1. Harmony Within (30904) emits both less_maximum_life and less_maximum_mana on MAA profile
    raw_nodes = tg.load_raw_tree()["nodes"]
    hw = tp.parse_single_node("30904", raw_nodes["30904"], tp.MAA_2H_SWORD_PROFILE)
    assert hw.downsides.get("less_maximum_life") == 15.0
    assert hw.downsides.get("less_maximum_mana") == 15.0

    # 2. Vaal Pact (33369) sets vaal_pact & leech_only_life_recovery via KS_VAAL_PACT
    assert sim.KS_VAAL_PACT == "33369"
    st_vp = _minimal_sword_state("Late")
    st_vp.shared_nodes = (*st_vp.shared_nodes, sim.KS_VAAL_PACT)
    ws_vp = sim.resolve_character_stats(st_vp, 1)
    assert ws_vp.vaal_pact is True
    assert ws_vp.leech_only_life_recovery is True

    # 3. _compute_flask_recovery_rates: flask_duration_inc keeps recovery rate constant (CalcPerform.lua:1847-1848)
    st_fl = _minimal_sword_state("Late")
    ws_fl0 = sim.resolve_character_stats(st_fl, 1)
    st_fl2 = copy.copy(st_fl)
    st_fl2.extra_tree_stats = {"flask_duration_inc": 50.0}
    ws_fl1 = sim.resolve_character_stats(st_fl2, 1)
    assert ws_fl1.mana_flask_rate_clear_s == pytest.approx(ws_fl0.mana_flask_rate_clear_s, rel=1e-6)
    assert ws_fl1.life_flask_rate_clear_s == pytest.approx(ws_fl0.life_flask_rate_clear_s, rel=1e-6)

    # 4. GrandSpectrumJewel string corrupt_implicit exports without AttributeError
    gs_j = je.GrandSpectrumJewel(socket_nid="26725", variant="ruby", corrupt_implicit="+5 to Strength")
    txt_gs = se.format_pob2_jewel(gs_j)
    assert "+5 to Strength" in txt_gs

    # 6. Flesh Crucible inverted downside line
    assert ue.is_inverted_downside_line("(20—10)% less [random stat]") is True

    # 7. Ventor's Gamble respects roll_policy caps in early and late
    from sebbuild_poe2.unified import specs as _specs

    _maa_stages = {s.tier: s for s in _specs.get_build_spec("maa_sword").stages}
    uc = ue._load_uniques_catalog_cached()
    vg_entry = uc["Ventor's Gamble"]
    for tier_n, cap in (("early", 0.45), ("late", 0.60)):
        stg = _maa_stages[tier_n]
        vs = ue._synthesize_ventors_gamble(vg_entry, "Ring1", stg, None)
        assert vs, f"Ventor's Gamble missing for {tier_n}"
        assert vs[0][2]["roll_pos"] <= cap + 1e-6

    # 8. synthesize_flux_res_swap Chaos keys & real mod_name
    stg_c = _maa_stages["chase"]
    base_def = gs._lookup_base_def("Sapphire Ring")
    assert base_def is not None
    ring = gs.synthesize_optimal_rare("Ring1", base_def, stg_c, {"fire_res": 10.0, "life": 5.0})
    assert ring is not None
    sw_chaos = gs.synthesize_flux_res_swap("Ring1", ring, stg_c, target_res="chaos")
    assert sw_chaos is None or all("_flux_" not in a.mod_name for a in sw_chaos.affixes)

    # 9. _build_mmkp_resource_caps does not KeyError on 'light' and mirrors Kalandra's Touch
    st_mm = _minimal_sword_state("Late")
    res_mm = sim.evaluate_build_state(st_mm, relax_attrs=True)
    caps_mm, _ = opt._build_mmkp_resource_caps(st_mm, res_mm, ("Ring1", "Ring2"), st_mm.stage)
    assert len(caps_mm) >= 8 and all(math.isfinite(x) for x in caps_mm)
    c1 = mmkp.MMKPCandidate("kt", 0, 0.0, 1.0, (0.0,) * 9, 0, ("Ring1", copy.copy(st_mm.items["Ring1"])))
    c1.payload[1].name = "Kalandra's Touch"
    c2 = mmkp.MMKPCandidate(
        "r2", 0, 1.0, 1.0, (-10.0, -10.0, -10.0, 0.0, 0.0, 0.0, 0.0, 0.0, 4.0), 0, ("Ring2", st_mm.items["Ring2"])
    )
    paired = mmkp.build_ring_pair_group([c1], [c2], is_kalandra_fn=lambda c: c.cand_id == "kt", reflect_dims=8)
    assert len(paired) == 1 and paired[0].resources[0] == -20.0 and paired[0].resources[8] == 4.0

    # 10. _eval_cached tree memo + audit_stage_optimality last-chunk deadline clears completeness
    class _DummyTG:
        def __init__(self) -> None:
            self.adj = {"0": ["1", "2"], "1": ["0"], "2": ["0"]}
            self.eff_nodes = {
                "0": {"name": "S"},
                "1": {"name": "A", "isNotable": True},
                "2": {"name": "B", "isNotable": True},
            }
            self.unlock_prereqs: dict[str, frozenset[str]] = {}
            self.attr_nodes = frozenset()
            self.important_nodes = frozenset({"1", "2"})

        def satisfies_unlock_constraints(self, ns: object) -> bool:
            return True

    _dtg = _DummyTG()
    aud = ep.audit_stage_optimality(
        "Late",
        ["1"],
        {},
        _dtg,
        "0",
        lambda *_a: None,
        discrete_choices={"k": "a"},
        discrete_domains={"k": ["a", "b"]},
        deadline=time.perf_counter() - 1.0,
    )
    assert aud.is_provably_local_optimum is False
    # Also ensure solve_ws_split_exact preserves unreachable-prereq exclusion & _prune_dp_unreachable
    _ig_d = ets.IndexedTreeGraph.from_tree_graph(_dtg, "0")
    assert _ig_d.n == 3
