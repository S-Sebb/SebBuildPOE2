"""Wave 21 Batch 2.5 regression tests for the 5 critical bug fixes."""

from __future__ import annotations

import copy
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export, sim, specs
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt

_WT_ROOT = Path(__file__).resolve().parent.parent
_MAA_RESULTS = _WT_ROOT / "builds" / "maa_sword_zh_tw" / "maa_sword_unified_results.json"


@lru_cache(maxsize=1)
def _load_maa_results() -> opt.UnifiedBuildResults:
    return opt.UnifiedBuildResults.load_json(_MAA_RESULTS)


def _load_maa_s10() -> sim.BuildState:
    return copy.deepcopy(_load_maa_results().stages[10].state)


def test_ws3_only_skill_omitted_from_pob2_xml_and_noted() -> None:
    ubr = _load_maa_results()
    sr10 = ubr.stages[10]
    st = copy.copy(sr10.state)
    # Ensure Engage is strictly WS3-only (and verify XML validation passes with num_weapon_sets=2).
    has_eng_ws3 = any(e.enabled and e.name == "Engage" and set(e.weapon_sets) == {3} for e in st.skills)
    if not has_eng_ws3:
        st.skills = (
            *st.skills,
            sim.EquippedSkill("Engage", (), 20, 20, frozenset({3}), "utility", True),
        )
    sub_ubr = copy.copy(ubr)
    sub_sr = copy.copy(sr10)
    sub_sr.state = st
    sub_ubr.stages = {10: sub_sr}

    xml_out = export.build_unified_pob2_xml(sub_ubr, validate=True)
    assert "WS3 Skills:" in xml_out
    assert "Engage" in xml_out.split("<Notes>")[1].split("</Notes>")[0]
    skills_block = xml_out.split("<Skills")[1].split("</Skills>")[0]
    assert 'nameSpec="Engage"' not in skills_block
    assert 'label="Engage"' not in skills_block


def test_desecrated_and_essence_affixes_validated_and_unknown_still_fail_closed() -> None:
    st10 = _load_maa_s10()
    spec = specs.get_build_spec("maa_sword")
    stage = next(s for s in spec.stages if s.tier == "chase")
    r0 = sim.evaluate_build_state(st10)
    sw, sh = opt._compute_gear_stat_weights_and_shadows(st10, r0, stage, attr_safety_margin=10)

    for slot in ("Weapon2" if "Weapon2" in st10.items else "Weapon1", "Amulet1", "Gloves1"):
        it = st10.items[slot]
        bdef = cat.get_base_def("Secured Wraps" if (slot == "Gloves1" and it.rarity != "Rare") else it.base_name)
        src = (
            gs.synthesize_optimal_rare(slot, bdef, stage, sw, constraint_shadows=sh, quality=20)
            if (it.rarity != "Rare" or it.is_corrupted)
            else it
        )
        des_cands = gs.synthesize_desecrated_upgrade(slot, src, stage, sw, constraint_shadows=sh, top_k=2)
        ess_cands = gs.synthesize_essence_upgrade(slot, src, stage, sw, constraint_shadows=sh, top_k=2)
        assert des_cands or ess_cands, f"Expected special craft candidates for {slot}"
        for cand in [*des_cands, *ess_cands]:
            for aff in cand.affixes:
                if aff.is_desecrated or aff.is_essence:
                    sp_cands = sim._lookup_special_affix_candidates(aff)
                    assert sp_cands is not None
                    assert any(
                        sim._validate_special_affix_text(aff.text, lines_t, rngs, tuple(aff.values))
                        for _, rngs, lines_t in sp_cands
                    ), f"Special affix {aff.mod_name!r} failed strict validation: {aff.text!r} / {aff.values!r}"
                    if any(rngs for _, rngs, _ in sp_cands):
                        assert len(aff.values) >= 1, f"Ranged special affix {aff.mod_name!r} had empty values"
            assert sim.validate_rare_affix_integrity(cand, slot) == []
            rv = sim.rare_item_affix_ranges_and_values(cand)
            special_idxs = [i for i, a in enumerate(cand.affixes) if a.is_desecrated or a.is_essence]
            assert (
                rp.validate_rare_item_policy(
                    stage.tier,
                    slot=slot,
                    item_name=cand.name,
                    explicit_lines=cand.all_explicit_lines(),
                    affix_tiers=[a.affix_tier for a in cand.affixes],
                    affix_ranges_and_values=rv,
                    stage_num=stage.stage_num,
                    special_affix_indices=special_idxs,
                )
                == []
            )
            st_t = copy.copy(st10)
            st_t.items = {**st10.items, slot: cand}
            rt = sim.evaluate_build_state(st_t)
            assert not any("unknown/missing mod table or affix" in v for v in rt.violations)

    # Forged / unknown desecrated and essence mod IDs must STILL fail closed.
    base_it = st10.items["Amulet1"]
    forged_des = copy.copy(base_it)
    forged_des.affixes = [
        *base_it.affixes[: max(0, len(base_it.affixes) - 1)],
        im.ValidatedAffix(
            table="Amulets",
            mod_name="NonExistentDesecratedModId",
            gen="P",
            level=65,
            families=("FakeDes",),
            values=(10.0,),
            text="+10 to Fake",
            affix_tier=1,
            is_desecrated=True,
        ),
    ]
    assert any(
        "unknown/missing mod table or affix" in e for e in sim.validate_rare_affix_integrity(forged_des, "Amulet1")
    )

    forged_ess = copy.copy(base_it)
    forged_ess.affixes = [
        *base_it.affixes[: max(0, len(base_it.affixes) - 1)],
        im.ValidatedAffix(
            table="Amulets",
            mod_name="NonExistentEssenceModId",
            gen="S",
            level=65,
            families=("FakeEss",),
            values=(10.0,),
            text="+10 to Fake",
            affix_tier=1,
            is_essence=True,
        ),
    ]
    assert any(
        "unknown/missing mod table or affix" in e for e in sim.validate_rare_affix_integrity(forged_ess, "Amulet1")
    )


def test_weapon2_chase_corrupted_extra_socket_fills_third_augment_and_outscores_empty() -> None:
    spec = specs.get_build_spec("maa_sword")
    stage = next(s for s in spec.stages if s.tier == "chase")
    bdef = cat.get_base_def("Greatsword")
    sw = {"weapon_dps": 1.0, "pdps": 1.0, "local_phys_pct": 0.05}
    src = gs.synthesize_optimal_rare(
        "Weapon2",
        bdef,
        stage,
        sw,
        augments=["Farrul's Rune of the Hunt (Weapon)", "Perfect Iron Rune (Weapon)"],
        quality=20,
    )
    cands = gs.synthesize_corrupted_implicit_upgrade("Weapon2", src, stage, sw, top_k=5)
    extra = [c for c in cands if float(c.computed_global.get("corrupted_extra_socket", 0.0) or 0.0) > 0.0]
    assert extra, "Expected +1 corrupted socket candidate for Chase Weapon2 Greatsword"
    ex = extra[0]
    assert ex.is_corrupted is True
    assert len(ex.augments) == 3
    caps = val.get_augment_socket_caps(bdef.item_class, "Weapon2")
    assert caps is not None and caps[1] == 3
    assert (
        val.validate_limited_augments(
            [
                val.ItemAugmentSpec(
                    slot="Weapon2",
                    augments=tuple(ex.augments),
                    item_class=bdef.item_class,
                    max_sockets=int(caps[1]),
                )
            ]
        )
        == []
    )
    is_weapon = bdef.item_class in im.WEAPON_CLASSES
    is_armour = bdef.item_class in im.ARMOUR_CLASSES or bdef.item_class == "Bucklers"
    empty_sock = copy.copy(ex)
    empty_sock.augments = list(src.augments)
    empty_sock = cat.finalize_unified_item(empty_sock, base_def=bdef)
    assert gs._score_finalized_item(ex, bdef, sw, is_weapon, is_armour) > gs._score_finalized_item(
        empty_sock, bdef, sw, is_weapon, is_armour
    )


def test_banned_clear_skill_excluded_from_clear_and_expedition_feeders() -> None:
    st10 = _load_maa_s10()
    r0 = sim.evaluate_build_state(st10)
    monster_clr = sim._monster_for_context(st10.stage, "clear")
    s_clr = sim._select_timeline_skills(st10, r0.ws1_stats, monster_clr, "clear", 16.0, r0.ws3_stats)
    s_exp = sim._select_timeline_skills(st10, r0.ws1_stats, monster_clr, "expedition", 24.0, r0.ws3_stats)
    assert s_clr is not None and s_exp is not None
    assert st10.stage.allowed_clear_skills == ("Eviscerate", "Infernal Step")
    assert all(eq.name != "Cyclone" for eq in s_clr["feeders_pool"])
    assert all(eq.name != "Cyclone" for eq in s_exp["feeders_pool"])
    if any(eq.enabled and eq.name == "Rending Dash" and 1 in eq.weapon_sets for eq in st10.skills):
        assert any(eq.name == "Rending Dash" for eq in s_clr["feeders_pool"])
        assert any(eq.name == "Rending Dash" for eq in s_exp["feeders_pool"])

    # Also verify Monk banned_clear_skills=("Shadow Assault",) excludes Shadow Assault in Clear/Expedition.
    monk_spec = specs.get_build_spec("chayula_dagger")
    monk_stage = next(s for s in monk_spec.stages if s.tier == "chase")
    assert "Shadow Assault" in monk_stage.banned_clear_skills
    monk_st = sim.BuildState(
        spec=monk_spec,
        stage=monk_stage,
        ascendancy_id=monk_spec.allowed_ascendancies[0],
        items={"Weapon1": copy.copy(st10.items["Weapon1"])},
        skills=(
            sim.EquippedSkill("Blade of Night", (), 20, 20, frozenset({1}), "clear", True),
            sim.EquippedSkill("Shadow Assault", (), 20, 20, frozenset({1, 2}), "boss", True),
        ),
    )
    monk_r = sim.evaluate_build_state(monk_st)
    monk_monster = sim._monster_for_context(monk_stage, "clear")
    m_clr = sim._select_timeline_skills(monk_st, monk_r.ws1_stats, monk_monster, "clear", 16.0, None)
    m_exp = sim._select_timeline_skills(monk_st, monk_r.ws1_stats, monk_monster, "expedition", 24.0, None)
    assert m_clr is not None and m_exp is not None
    assert all(eq.name != "Shadow Assault" for eq in m_clr["feeders_pool"])
    assert all(eq.name != "Shadow Assault" for eq in m_exp["feeders_pool"])


def test_steady_life_ok_accepts_periodic_recovery_and_rejects_monotonic_drain() -> None:
    spec = specs.get_build_spec("maa_sword")
    stage = next(s for s in spec.stages if s.tier == "chase")
    st10 = _load_maa_s10()
    r0 = sim.evaluate_build_state(st10)

    def _run_report(*, min_pool: float, end_pool: float, max_lq_pct: float, total_spent: float, total_in: float):
        ledger = sc.LeechSustainLedger(pool_max=2000.0, monster_level=82)
        ledger.start_pool = 2000.0
        ledger.cur = end_pool
        ledger.min_pool = min_pool
        ledger.total_spent = total_spent
        ledger.total_regen_effective = total_in
        s = defaultdict(
            float,
            {
                "context": "boss",
                "dur_s": 48.0,
                "tracker": sc.AilmentTracker.for_monster(sim._monster_for_context(stage, "boss")),
                "stats": r0.ws2_stats,
                "mana_ledger": sc.LeechSustainLedger(pool_max=1000.0, monster_level=82),
                "life_ledger": ledger,
                "self_life_ledger": ledger,
                "has_life_drain": True,
                "is_campaign": stage.is_campaign,
                "ignite_instances": [],
                "total_bleed_dmg": 0.0,
                "total_direct_dmg": 1000.0,
                "total_herald_dmg": 0.0,
                "es_self_dmg_total": 0.0,
                "es_pool_rem": 0.0,
                "es_drain_ok": True,
                "max_self_life_last_q_pct": max_lq_pct,
            },
        )
        return sim._build_timeline_report(s)

    # Periodic recovery returning to 100% in last quarter with end=94%, min=71% passes.
    rep_periodic = _run_report(min_pool=1420.0, end_pool=1880.0, max_lq_pct=100.0, total_spent=3250.0, total_in=3120.0)
    assert rep_periodic.self_drain_ok is True

    # Slow monotonic drain ending at 60% (never returning to >=99% in last quarter) still fails.
    rep_mono = _run_report(min_pool=1200.0, end_pool=1200.0, max_lq_pct=75.0, total_spent=3250.0, total_in=2450.0)
    assert rep_mono.self_drain_ok is False


def test_zh_tw_desecrated_tag_and_maraketh_standard_localized() -> None:
    st10 = _load_maa_s10()
    # Build a Rare with a desecrated affix and format in zh_TW vs en.
    des_it = copy.copy(st10.items["Amulet1"])
    des_it.affixes = [
        *des_it.affixes[: max(0, len(des_it.affixes) - 1)],
        im.ValidatedAffix(
            table="Amulets",
            mod_name="AbyssModAmuletUlamanSuffixGlobalLevelOfSkillGems",
            gen="S",
            level=65,
            families=("GlobalLevelOfSkillGems",),
            values=(1.0,),
            text="+1 to Level of all Skills",
            affix_tier=1,
            is_desecrated=True,
        ),
    ]
    zh_txt = export._item_slot_tooltip(des_it, "zh_TW")
    assert "{褻瀆}" in zh_txt
    assert "desecrated" not in zh_txt.lower()
    pob_txt = export.format_unified_pob_item(des_it)
    assert "{desecrated}" in pob_txt
    assert export._loc_skill("Maraketh Standard", "zh_TW") == "馬拉克斯之律"
