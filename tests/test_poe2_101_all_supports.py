"""End-to-end verification for ALL 660 modeled PoE2 1.0.1 Support Gems (572 regular/runic + 88 Lineage)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

REPO_ROOT = Path(__file__).resolve().parents[1]
POE2DB_DIR = REPO_ROOT / "data" / "poe2db_1.0"


def _stage(tier: str = "late") -> StageSpec:
    return StageSpec(
        stage_num=10,
        name=f"test_{tier}",
        tier=tier,
        char_lv=90,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=100.0,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )


def _spec(stage: StageSpec) -> BuildSpec:
    return BuildSpec(
        build_id="test_all_supports_101",
        display_name="Test All Supports 1.0.1",
        class_name="Warrior",
        tree_root=psb.CLASS_START_NODE["Warrior"],
        allowed_ascendancies=("Warrior1",),
        allowed_weapon_classes=("Two Hand Swords",),
        dual_wield_allowed=False,
        default_armour_archetypes=("str",),
        locale="en",
        results_path=Path("test_results.json"),
        build_dir=Path("test_build"),
        stages=(stage,),
    )


def _sword_item() -> im.LiteralItem:
    b = cat.legal_weapon_bases(("Two Hand Swords",), 84)[0]
    it = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Test Blade",
        base_name=b.base_name,
        ilvl=82,
        quality=20,
        computed_local={
            "phys_min": 200.0,
            "phys_max": 400.0,
            "cold_min": 100.0,
            "cold_max": 200.0,
            "light_min": 100.0,
            "light_max": 200.0,
            "aps": 1.5,
            "crit": 8.0,
        },
    )
    return it


def _make_state(skills: tuple[sim.EquippedSkill, ...], *, tier: str = "late") -> sim.BuildState:
    st = _stage(tier)
    return sim.BuildState(
        spec=_spec(st),
        stage=st,
        ascendancy_id="Warrior1",
        items={"Weapon1": _sword_item()},
        skills=skills,
    )


def test_all_660_supports_modeled_and_unobtainable_gated() -> None:
    s101 = json.loads((POE2DB_DIR / "supports_1.0.1.json").read_text(encoding="utf-8"))["supports"]
    assert len(s101) == 662

    sup_cat = cat._support_catalog()
    assert len(sup_cat) == 660
    assert sum(1 for se in sup_cat.values() if se.is_lineage) == 88
    assert sum(1 for se in sup_cat.values() if not se.is_lineage) == 572

    for excl in ("Brutus' Brain", "Catha's Brilliance"):
        assert excl not in sup_cat
        with pytest.raises(ValueError):
            cat.get_support_effect(excl)

    # Every single non-excluded support loads cleanly via get_support_effect()
    for rec in s101:
        nm = rec["name"]
        if nm in ("Brutus' Brain", "Catha's Brilliance"):
            continue
        se = cat.get_support_effect(nm)
        assert se.name == nm
        assert se.obtainable_in_101 is bool(rec.get("obtainable_in_101", True))

    # All 7 newly flagged unobtainable supports are False in JSON, GemMeta, SupportEffect, and rejected by support_search
    extra_unob = (
        "Avowed Inexorable Critical",
        "Frantic Rapid Attacks",
        "Ballistics",
        "Branching Fissures I",
        "Branching Fissures II",
        "Shock Siphon",
        "Daze",
    )
    meta = gm.load_all_gem_meta()
    for nm in extra_unob:
        assert meta[nm].obtainable_in_101 is False
        assert cat.get_support_effect(nm).obtainable_in_101 is False
        assert ss.legal_support_pool_for_skill("Cyclone", [nm]) == []
        assert ss._is_combo_legal("Cyclone", (nm,)) is False

    total_unob = sum(1 for rec in s101 if not rec.get("obtainable_in_101", True))
    assert total_unob == 52


def test_priority_1_traps_units_caps_and_scoped_multipliers() -> None:
    # Toxic Residue & Scattered Fragments (1.0.1 new supports)
    tr = cat.get_support_effect("Toxic Residue")
    assert tr.cost_mult == pytest.approx(1.20)
    assert tr.mechanic_params["gas_cloud_applies_poison_residue"] is True
    assert tr.mechanic_params["gas_cloud_poison_mag_mult"] == pytest.approx(1.15)
    assert ss.legal_support_pool_for_skill("Pestilent Volley", ["Toxic Residue"]) == ["Toxic Residue"]
    v_tr = gm.validate_skill_bar_legality([gm.SkillBarEntry("Pestilent Volley", ("Toxic Residue",))], char_lv=90)
    assert v_tr == []

    sf = cat.get_support_effect("Scattered Fragments")
    assert sf.more_proj_speed == pytest.approx(1.30)
    assert sf.mechanic_params["fragment_random_spread"] is True
    assert sf.mechanic_params["fragment_min_dist_override"] == 1
    assert sf.mechanic_params["fragment_max_dist_override"] == 90

    # Hulking Minions: 130% reservation + Gigantic (20% more Life, 20% more Damage, 20% inc size)
    hm = cat.get_support_effect("Hulking Minions")
    assert hm.reservation_mult == pytest.approx(1.30)
    assert hm.more_minion_dmg == pytest.approx(1.20)
    assert hm.more_minion_life == pytest.approx(1.20)
    assert hm.mechanic_params["minions_are_gigantic"] is True

    # Adhesive Grenades II: 10% per SECOND up to 40% (NOT per 500ms)
    ag2 = cat.get_support_effect("Adhesive Grenades II")
    assert ag2.more_damage == pytest.approx(1.0)
    assert ag2.mechanic_params["grenade_more_dmg_per_s_stationary"] == pytest.approx(0.10)
    assert ag2.mechanic_params["grenade_more_dmg_stationary_cap"] == pytest.approx(0.40)

    # Infernal Legion I: 600%/min -> 10%/s, radius 15dm -> 1.5m
    il1 = cat.get_support_effect("Infernal Legion I")
    assert il1.mechanic_params["minion_self_burn_life_pct_per_s"] == pytest.approx(10.0)
    assert il1.mechanic_params["infernal_legion_minion_burning_effect_radius_m"] == pytest.approx(1.5)

    # Stoicism I/II: explicit cap 20% (not legacy stat key 30%)
    for nm, rate in (("Stoicism I", 0.04), ("Stoicism II", 0.05)):
        st_se = cat.get_support_effect(nm)
        assert st_se.more_damage == pytest.approx(1.0)
        assert st_se.mechanic_params["stoicism_more_dmg_per_s"] == pytest.approx(rate)
        assert st_se.mechanic_params["stoicism_more_dmg_cap"] == pytest.approx(0.20)

    # Scoped multipliers NEVER leak into global `more_damage`
    for scoped_nm in (
        "Searing Flame I",
        "Searing Flame II",
        "Deadly Poison I",
        "Deadly Poison II",
        "Long Fuse I",
        "Long Fuse II",
        "Planned Fuse",
        "Tectonic Slams",
        "Meat Shield I",
        "Meat Shield II",
        "Branching Fissures I",
        "Branching Fissures II",
        "Chain I",
        "Fork",
        "Pursuit I",
        "Retreat I",
    ):
        assert cat.get_support_effect(scoped_nm).more_damage == pytest.approx(1.0), scoped_nm

    # Refraction I/II & Subjugation: +10 Spirit, Banner-placed-only, Subjugation 50% Exposure cap
    for nm, arm_pct, defl_pct in (("Refraction I", 20.0, 15.0), ("Refraction II", 30.0, 20.0)):
        ref = cat.get_support_effect(nm)
        assert ref.spirit_add == pytest.approx(10.0)
        assert ref.mechanic_params["banner_placed_only"] is True
        assert ref.mechanic_params["banner_armour_applies_to_ele_pct"] == pytest.approx(arm_pct)
        assert ref.mechanic_params["banner_deflection_pct_evasion"] == pytest.approx(defl_pct)

    subj = cat.get_support_effect("Subjugation")
    assert subj.spirit_add == pytest.approx(10.0)
    assert subj.mechanic_params["banner_placed_only"] is True
    assert subj.mechanic_params["banner_exposure_per_1000_armour_pct"] == pytest.approx(2.0)
    assert subj.mechanic_params["banner_exposure_cap_pct"] == pytest.approx(50.0)

    # Ailment blockers on Lineage supports
    assert cat.get_support_effect("Sin's Lament").cannot_freeze is True
    assert cat.get_support_effect("Solerai's Spite").cannot_ignite is True
    assert cat.get_support_effect("Eonyr's Thunder").cannot_shock is True


def test_sim_wiring_for_new_supports_and_downsides() -> None:
    monster = mech.monster_stats(82, "standard_boss")

    # 1. Breachlord's Rift: extends Fully Broken Armour (+25% taken) to Cold & Lightning hits
    eq_base = sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1, 2}), "boss", True)
    eq_rift = sim.EquippedSkill("Cyclone", ("Breachlord's Rift",), 20, 0, frozenset({1, 2}), "boss", True)
    st_base = _make_state((eq_base,))
    ws_stats = sim.resolve_character_stats(st_base, weapon_set=1)
    h_base = sim.evaluate_skill_hit(ws_stats, eq_base, monster, enemy_armour_broken=True)
    h_rift = sim.evaluate_skill_hit(ws_stats, eq_rift, monster, enemy_armour_broken=True)
    assert h_rift.post_cold == pytest.approx(h_base.post_cold * 1.25, rel=1e-5)
    assert h_rift.post_light == pytest.approx(h_base.post_light * 1.25, rel=1e-5)
    assert h_rift.post_phys == pytest.approx(h_base.post_phys, rel=1e-5)

    # 2. Deadly Poison I/II: -25%/-30% hit damage, Poison scales by 0.75*1.75 / 0.70*2.00
    for nm, hit_m, pois_m in (("Deadly Poison I", 0.75, 1.75), ("Deadly Poison II", 0.70, 2.00)):
        se = cat.get_support_effect(nm)
        assert se.more_hit_dmg == pytest.approx(hit_m)
        assert se.more_poison_mag == pytest.approx(pois_m)
        assert se.more_hit_dmg * se.more_poison_mag == pytest.approx(hit_m * pois_m)
        eq_dp = sim.EquippedSkill("Cyclone", (nm,), 20, 0, frozenset({1, 2}), "boss", True)
        h_dp = sim.evaluate_skill_hit(ws_stats, eq_dp, monster)
        h_0 = sim.evaluate_skill_hit(ws_stats, eq_base, monster)
        assert h_dp.pre_phys == pytest.approx(h_0.pre_phys * hit_m, rel=1e-5)
        assert h_dp.post_cold == pytest.approx(h_0.post_cold * hit_m, rel=1e-5)
        assert h_dp.post_light == pytest.approx(h_0.post_light * hit_m, rel=1e-5)

    # 3. Einhar's Beastrite: 0.0 damage on full-life enemy, full damage on Low Life
    eq_einhar = sim.EquippedSkill("Cyclone", ("Einhar's Beastrite",), 20, 0, frozenset({1, 2}), "boss", True)
    h_e_full = sim.evaluate_skill_hit(ws_stats, eq_einhar, monster, enemy_low_life=False)
    h_e_ll = sim.evaluate_skill_hit(ws_stats, eq_einhar, monster, enemy_low_life=True)
    assert h_e_full.total_post_mit == 0.0
    assert h_e_ll.total_post_mit > 0.0

    # 4. Kaom's Madness: -20% dmg, -20% speed, -30% AoE ALWAYS applied
    eq_kaom = sim.EquippedSkill("Cyclone", ("Kaom's Madness",), 20, 0, frozenset({1, 2}), "boss", True)
    h_0 = sim.evaluate_skill_hit(ws_stats, eq_base, monster)
    h_kaom = sim.evaluate_skill_hit(ws_stats, eq_kaom, monster)
    assert h_kaom.pre_phys == pytest.approx(h_0.pre_phys * 0.80, rel=1e-5)
    assert h_kaom.post_cold == pytest.approx(h_0.post_cold * 0.80, rel=1e-5)
    assert h_kaom.attack_time_s == pytest.approx(h_0.attack_time_s / 0.80, rel=1e-5)

    # 5. Controlled Destruction & Spell Echo on a real Spell (`Eye of Winter` / `Vulnerability`)
    spell_eq_0 = sim.EquippedSkill("Vulnerability", (), 20, 0, frozenset({1, 2}), "utility", True)
    spell_eq_cd = sim.EquippedSkill(
        "Vulnerability", ("Controlled Destruction",), 20, 0, frozenset({1, 2}), "utility", True
    )
    spell_eq_se = sim.EquippedSkill("Vulnerability", ("Spell Echo",), 20, 0, frozenset({1, 2}), "utility", True)
    h_sp0 = sim.evaluate_skill_hit(ws_stats, spell_eq_0, monster, ad_pct_override=100.0)
    h_sp_cd = sim.evaluate_skill_hit(ws_stats, spell_eq_cd, monster, ad_pct_override=100.0)
    h_sp_se = sim.evaluate_skill_hit(ws_stats, spell_eq_se, monster, ad_pct_override=100.0)
    assert h_sp_cd.crit_chance == 0.0
    assert h_sp_se.attack_time_s == pytest.approx(h_sp0.attack_time_s / 0.70, rel=1e-5)
    assert h_sp_se.mana_cost == pytest.approx(h_sp0.mana_cost * 1.50, rel=1e-5)

    # 6. Heightened Curse: Blasphemy reservation scales by 1.40x (60 -> 84 Spirit)
    eq_blasp = sim.EquippedSkill("Blasphemy", (), 20, 0, frozenset({1, 2}), "spirit", True)
    eq_vuln = sim.EquippedSkill("Vulnerability", ("Heightened Curse",), 20, 0, frozenset({1, 2}), "utility", True)
    st_hc = _make_state((eq_base, eq_blasp, eq_vuln))
    ws_hc = sim.resolve_character_stats(st_hc, weapon_set=1)
    sp_ledger = sim._compute_spirit_for_ws(st_hc, ws_hc)
    assert sp_ledger.total_reserved == 84

    # 7. Refraction I on War Banner adds +10 Spirit (30 -> 40 Spirit)
    eq_wb = sim.EquippedSkill("War Banner", ("Refraction I",), 20, 0, frozenset({1, 2}), "banner", True)
    st_wb = _make_state((eq_base, eq_wb))
    ws_wb = sim.resolve_character_stats(st_wb, weapon_set=1)
    assert sim._compute_spirit_for_ws(st_wb, ws_wb).total_reserved == 40

    # 8. Hourglass grants 10.0s cooldown & Second Wind I applies 50% less CDR in `_effective_skill_cooldown_s`
    cyc_sp = cat.load_skill_spec("Cyclone")
    cd_hg = sim._effective_skill_cooldown_s(eq_base, cyc_sp, ws_stats, [cat.get_support_effect("Hourglass")])
    assert cd_hg == pytest.approx(10.0)
    cd_sw = sim._effective_skill_cooldown_s(
        eq_base, cyc_sp, ws_stats, [cat.get_support_effect("Hourglass"), cat.get_support_effect("Second Wind I")]
    )
    assert cd_sw == pytest.approx(20.0)

    # 9. Hard downsides: Cadence lockout slows sustained attack time; Extraction adds 10% max Life cost
    eq_cad = sim.EquippedSkill("Cyclone", ("Cadence",), 20, 0, frozenset({1, 2}), "boss", True)
    h_cad = sim.evaluate_skill_hit(ws_stats, eq_cad, monster)
    assert h_cad.attack_time_s > h_0.attack_time_s

    eq_ext = sim.EquippedSkill("Cyclone", ("Extraction",), 20, 0, frozenset({1, 2}), "boss", True)
    h_ext = sim.evaluate_skill_hit(ws_stats, eq_ext, monster)
    assert h_ext.life_cost >= ws_stats.max_life * 0.10 - 1e-6


def test_optimizer_shortlist_and_skill_search_cache_performance() -> None:
    sup_cat = cat._support_catalog()
    all_sups = tuple(sup_cat.keys())
    stage = _stage("chase")

    # Warm cache once
    ls = sks.datamined_legal_supports(
        "Cyclone", char_lv=90, max_support_tier=5, allow_lineage=True, candidate_pool=all_sups
    )
    assert len(ls) > 40

    # Repeated full-catalog calls hit the cached pool index and finish in well under 0.1s for 50 calls
    t0 = time.perf_counter()
    for _ in range(50):
        res = sks.datamined_legal_supports(
            "Cyclone", char_lv=90, max_support_tier=5, allow_lineage=True, candidate_pool=all_sups
        )
        assert res == ls
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.25, f"Cached datamined_legal_supports took {elapsed:.3f}s for 50 calls!"

    # Shortlist caps regular + lineage counts cleanly
    short = opt._shortlist_supports(sup_cat, ls, stage=stage, max_regular=28, max_lineage=16)
    n_reg = sum(1 for s in short if not opt._is_lineage_support(sup_cat, s))
    n_lin = sum(1 for s in short if opt._is_lineage_support(sup_cat, s))
    assert n_reg <= 34  # 28 regular + up to 4 mana/sustain + up to 2 Defy
    assert n_lin <= 16
    assert len(short) <= 50
