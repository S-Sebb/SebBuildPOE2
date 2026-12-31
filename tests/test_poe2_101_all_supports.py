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
    short = opt._shortlist_supports(sup_cat, ls, stage=stage, skill_name="Cyclone", max_regular=28, max_lineage=16)
    n_reg = sum(1 for s in short if not opt._is_lineage_support(sup_cat, s))
    n_lin = sum(1 for s in short if opt._is_lineage_support(sup_cat, s))
    assert n_reg <= 34  # 28 regular + up to 4 mana/sustain + up to 2 Defy
    assert n_lin <= 16
    assert len(short) <= 50


def test_round1_cooldowns_sevira_zarokh_charges_and_cdr() -> None:
    # 1. Sevira's Devotion MUST NOT grant 4.0s cooldown to supported attacks (4s belongs to triggered Blood Nova).
    assert cat.get_support_effect("Sevira's Devotion").cooldown_s == pytest.approx(0.0)
    assert cat.get_support_effect("Burst Nova").cooldown_s == pytest.approx(4.0)
    assert cat.get_support_effect("Breachlord's Amalgam").cooldown_s == pytest.approx(6.0)
    assert cat.get_support_effect("Hayoxi's Fulmination").cooldown_s == pytest.approx(2.0)

    eq_cyc = sim.EquippedSkill("Cyclone", ("Sevira's Devotion",), 20, 0, frozenset({1, 2}), "boss", True)
    ws = sim.resolve_character_stats(_make_state((eq_cyc,)), weapon_set=1)
    assert sim._effective_skill_cooldown_s(
        eq_cyc, cat.load_skill_spec("Cyclone"), ws, [cat.get_support_effect("Sevira's Devotion")]
    ) == pytest.approx(0.0)

    # 2. Zarokh's Refrain / Revolt cooldowns are strictly gated behind `sp.is_spell`.
    for z_nm, exp_cd in (("Zarokh's Refrain", 5.0), ("Zarokh's Revolt", 10.0)):
        z_se = cat.get_support_effect(z_nm)
        assert sim._effective_skill_cooldown_s(eq_cyc, cat.load_skill_spec("Cyclone"), ws, [z_se]) == pytest.approx(0.0)
        eq_comet = sim.EquippedSkill("Comet", (z_nm,), 20, 0, frozenset({1, 2}), "boss", True)
        assert sim._effective_skill_cooldown_s(eq_comet, cat.load_skill_spec("Comet"), ws, [z_se]) == pytest.approx(
            exp_cd
        )

    # 3. Cooldown charges: Second Wind I (2x), Breachlord's Amalgam (3), Uhtred's Constellation (+2).
    cyc_sp = cat.load_skill_spec("Cyclone")
    assert sim._effective_skill_cooldown_uses(cyc_sp, [cat.get_support_effect("Hourglass")]) == 1
    assert (
        sim._effective_skill_cooldown_uses(
            cyc_sp, [cat.get_support_effect("Hourglass"), cat.get_support_effect("Second Wind I")]
        )
        == 2
    )
    assert sim._effective_skill_cooldown_uses(cyc_sp, [cat.get_support_effect("Breachlord's Amalgam")]) == 3
    assert sim._effective_skill_cooldown_uses(cyc_sp, [cat.get_support_effect("Uhtred's Constellation")]) == 3

    # Live timeline check: Hourglass + Second Wind I starts with 2 charges (2 casts in first 12s vs 1 cast with 20s 1-charge CD).
    eq_hg_sw = sim.EquippedSkill("Cyclone", ("Hourglass", "Second Wind I"), 20, 0, frozenset({1, 2}), "boss", True)
    eq_hg = sim.EquippedSkill("Cyclone", ("Hourglass",), 20, 0, frozenset({1, 2}), "boss", True)
    st_sw = _make_state((eq_hg_sw,))
    st_hg = _make_state((eq_hg,))
    rep_sw, _ = sim.simulate_timeline(st_sw, sim.resolve_character_stats(st_sw, weapon_set=1), "boss")
    rep_hg, _ = sim.simulate_timeline(st_hg, sim.resolve_character_stats(st_hg, weapon_set=1), "boss")
    assert rep_sw.direct_dps > 0.0 and rep_hg.direct_dps > 0.0
    # In a 48s boss window: Hourglass (10s CD, 1 charge) fires 5 times (0,10,20,30,40s);
    # Hourglass + Second Wind I (20s CD, 2 starting charges) fires 4 times (0,0.2,20,40s) -> exact 4/5 ratio
    # (vs 3/5 = 0.60 if cooldown charges were ignored!).
    assert rep_sw.direct_dps == pytest.approx(rep_hg.direct_dps * (4.0 / 5.0), rel=0.05)

    # 4. Blink CD respects `more_cdr` (Second Wind I 50% less CDR -> 8.0s instead of 4.0s).
    eq_blink_0 = sim.EquippedSkill("Blink", (), 20, 0, frozenset({1, 2}), "travel", True)
    eq_blink_sw = sim.EquippedSkill("Blink", ("Second Wind I",), 20, 0, frozenset({1, 2}), "travel", True)
    ws_b0 = sim.resolve_character_stats(_make_state((eq_cyc, eq_blink_0)), weapon_set=1)
    blink_sp = cat.load_skill_spec("Blink")
    cd_b0 = sim._effective_skill_cooldown_s(eq_blink_0, blink_sp, ws_b0, [])
    cd_bsw = sim._effective_skill_cooldown_s(eq_blink_sw, blink_sp, ws_b0, [cat.get_support_effect("Second Wind I")])
    assert cd_bsw == pytest.approx(cd_b0 * 2.0, rel=1e-4)
    # Also verify `evaluate_build_state` blink_cd path runs cleanly with `Second Wind I`.
    r_b0 = sim.evaluate_build_state(_make_state((eq_cyc, eq_blink_0)))
    r_bsw = sim.evaluate_build_state(_make_state((eq_cyc, eq_blink_sw)))
    assert r_bsw.fun_score <= r_b0.fun_score + 1e-6

    # 5. Dead `cdr_inc` alias removed from SupportEffect.
    assert not hasattr(cat.SupportEffect, "cdr_inc")


def test_round1_spell_echo_exact_2x_post_armour_and_non_doubled_ignite() -> None:
    monster = mech.monster_stats(82, "standard_boss")
    eq0 = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1, 2}), "boss", True)
    eq_se = sim.EquippedSkill("Comet", ("Spell Echo",), 20, 0, frozenset({1, 2}), "boss", True)
    eq_zr = sim.EquippedSkill("Comet", ("Zarokh's Refrain",), 20, 0, frozenset({1, 2}), "boss", True)
    ws = sim.resolve_character_stats(_make_state((eq0,)), weapon_set=1)

    h0 = sim.evaluate_skill_hit(ws, eq0, monster)
    h_se = sim.evaluate_skill_hit(ws, eq_se, monster)
    h_zr = sim.evaluate_skill_hit(ws, eq_zr, monster)

    # Single-hit pre-mitigation phys MUST NOT double; post-armour phys MUST scale by exact 2.0x / 4.0x!
    assert h_se.pre_phys == pytest.approx(h0.pre_phys, rel=1e-6)
    assert h_se.post_phys == pytest.approx(h0.post_phys * 2.0, rel=1e-6)
    assert h_se.total_post_mit == pytest.approx(h0.total_post_mit * 2.0, rel=1e-6)
    assert h_zr.pre_phys == pytest.approx(h0.pre_phys, rel=1e-6)
    assert h_zr.post_phys == pytest.approx(h0.post_phys * 4.0, rel=1e-6)

    # Single-instance Ignite base (`ignite_dps / ignite_uptime`) MUST NOT be doubled by Spell Echo!
    ws_fire = sim.resolve_character_stats(_make_state((eq0,)), weapon_set=1)
    ws_fire = sim.replace(
        ws_fire,
        loadout=sim.replace(ws_fire.loadout, glob_fire=(50000.0, 50000.0)),
    )
    rep_f0, _ = sim.simulate_timeline(_make_state((eq0,)), ws_fire, "boss")
    rep_fse, _ = sim.simulate_timeline(_make_state((eq_se,)), ws_fire, "boss")
    assert rep_f0.ignite_dps > 0.0 and rep_f0.ignite_uptime > 0.0
    assert rep_fse.ignite_dps > 0.0 and rep_fse.ignite_uptime > 0.0
    ign_base_0 = rep_f0.ignite_dps / rep_f0.ignite_uptime
    ign_base_se = rep_fse.ignite_dps / rep_fse.ignite_uptime
    assert ign_base_se <= ign_base_0 * 1.05


def test_round1_ailments_dot_poison_shock_and_derange_es_cost() -> None:
    monster = mech.monster_stats(82, "standard_boss")

    # 1. Deadly Poison I (0.75*1.75=1.3125x) and II (0.70*2.00=1.40x) produce real Poison DPS gain in timeline.
    eq_base = sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1, 2}), "boss", True)
    st_p0 = _make_state((eq_base,))
    ws_p = sim.replace(sim.resolve_character_stats(st_p0, weapon_set=1), poison_chance_pct=100.0)
    rep_p0, _ = sim.simulate_timeline(st_p0, ws_p, "boss")
    assert rep_p0.poison_dps > 0.0
    for nm, expected_mult in (("Deadly Poison I", 0.75 * 1.75), ("Deadly Poison II", 0.70 * 2.00)):
        st_dp = _make_state((sim.EquippedSkill("Cyclone", (nm,), 20, 0, frozenset({1, 2}), "boss", True),))
        rep_dp, _ = sim.simulate_timeline(st_dp, ws_p, "boss")
        assert rep_dp.poison_dps == pytest.approx(rep_p0.poison_dps * expected_mult, rel=1e-2)

    # 2. Searing Flame I/II/III verified PoE2 hit*mag formula (0.90*1.50, 0.80*1.75, 0.60*2.50) vs non-ailment DoT isolation!
    for nm, hit_m, ign_m in (
        ("Searing Flame I", 0.90, 1.50),
        ("Searing Flame II", 0.80, 1.75),
        ("Searing Flame III", 0.60, 2.50),
    ):
        se = cat.get_support_effect(nm)
        assert se.more_hit_dmg == pytest.approx(hit_m)
        assert se.more_ignite_mag == pytest.approx(ign_m)
        assert se.more_hit_dmg * se.more_ignite_mag == pytest.approx(hit_m * ign_m)
        # Non-ailment DoT MUST NOT be reduced by `more_hit_dmg`!
        eq_sf = sim.EquippedSkill("Comet", (nm,), 20, 0, frozenset({1, 2}), "boss", True)
        dot_0 = sim.evaluate_skill_non_ailment_dot_dps(ws_p, eq_base, monster, base_dot_dps=1000.0)
        dot_sf = sim.evaluate_skill_non_ailment_dot_dps(ws_p, eq_sf, monster, base_dot_dps=1000.0)
        assert dot_sf == pytest.approx(dot_0, rel=1e-5)

    # 3. `more_dot_dmg` (`Derange` 1.30x, `Acrimony` 1.20x, `Swift Affliction I/II` 1.30x) boosts non-ailment DoT!
    eq_c0 = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1, 2}), "boss", True)
    dot_c0 = sim.evaluate_skill_non_ailment_dot_dps(ws_p, eq_c0, monster, base_dot_dps=1000.0)
    for nm, mult in (
        ("Derange", 1.30),
        ("Acrimony", 1.20),
        ("Swift Affliction I", 1.30),
        ("Swift Affliction II", 1.30),
    ):
        eq_d = sim.EquippedSkill("Comet", (nm,), 20, 0, frozenset({1, 2}), "boss", True)
        assert sim.evaluate_skill_non_ailment_dot_dps(ws_p, eq_d, monster, base_dot_dps=1000.0) == pytest.approx(
            dot_c0 * mult, rel=1e-5
        )

    # 4. `inc_shock_mag` (`Amplification` +30%, `Overamplification` +50%) boosts Shock magnitude in timeline!
    st_sh0 = _make_state((eq_base,))
    st_amp = _make_state((sim.EquippedSkill("Cyclone", ("Amplification",), 20, 0, frozenset({1, 2}), "boss", True),))
    ws_sh = sim.resolve_character_stats(st_sh0, weapon_set=1)
    rep_sh0, _ = sim.simulate_timeline(st_sh0, ws_sh, "boss")
    rep_amp, _ = sim.simulate_timeline(st_amp, ws_sh, "boss")
    assert rep_sh0.shock_uptime > 0.0
    assert rep_amp.direct_dps > rep_sh0.direct_dps

    # 5. Derange ES cost: exact 100% of mana cost on `es_cost`, NO invented mana surcharge, NO fake life_cost, fails on 0 ES!
    eq_der = sim.EquippedSkill("Comet", ("Derange",), 20, 0, frozenset({1, 2}), "boss", True)
    h_c0 = sim.evaluate_skill_hit(ws_sh, eq_c0, monster)
    h_der = sim.evaluate_skill_hit(ws_sh, eq_der, monster)
    assert h_der.mana_cost == pytest.approx(h_c0.mana_cost)
    assert h_der.life_cost == pytest.approx(0.0)
    assert h_der.es_cost == pytest.approx(h_c0.mana_cost)
    # With ES > mana_cost, still NO invented 0.50 mana surcharge!
    ws_es = sim.replace(ws_sh, max_es=500.0)
    h_der_es = sim.evaluate_skill_hit(ws_es, eq_der, monster)
    assert h_der_es.mana_cost == pytest.approx(h_c0.mana_cost)
    assert h_der_es.es_cost == pytest.approx(h_c0.mana_cost)
    # With 0 ES in timeline, `es_cost_ok` and `self_drain_ok` MUST fail!
    rep_der0, _ = sim.simulate_timeline(_make_state((eq_der,)), ws_sh, "boss")
    assert rep_der0.es_cost_ok is False
    assert rep_der0.self_drain_ok is False


def test_round1_wired_supports_breachlord_fluke_ward_pursuit_and_sim_modeled() -> None:
    monster = mech.monster_stats(82, "standard_boss")

    # 1. Breachlord's Rift breaks Armour on Freeze/Electrocute in live timeline and boosts Cold+Lightning DPS!
    eq_c0 = sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1, 2}), "boss", True)
    eq_br = sim.EquippedSkill("Cyclone", ("Breachlord's Rift",), 20, 0, frozenset({1, 2}), "boss", True)
    ws_cold = sim.replace(
        sim.resolve_character_stats(_make_state((eq_c0,)), weapon_set=1),
        loadout=sim.replace(
            sim.resolve_character_stats(_make_state((eq_c0,)), weapon_set=1).loadout,
            glob_cold=(300000.0, 300000.0),
            glob_light=(300000.0, 300000.0),
        ),
    )
    rep_br0, _ = sim.simulate_timeline(_make_state((eq_c0,)), ws_cold, "boss")
    rep_br1, _ = sim.simulate_timeline(_make_state((eq_br,)), ws_cold, "boss")
    assert rep_br1.freeze_uptime > 0.0
    assert rep_br1.direct_dps > rep_br0.direct_dps * 1.05

    # 2. Fluke & Ixchel's Torment on Cast on Critical apply 1.10x dmg & 0.90x cost to triggered child skill!
    for meta_sup in ("Fluke", "Ixchel's Torment"):
        eq_coc_0 = sim.EquippedSkill("Cast on Critical", (), 20, 0, frozenset({1, 2}), "utility", True)
        eq_coc_s = sim.EquippedSkill("Cast on Critical", (meta_sup,), 20, 0, frozenset({1, 2}), "utility", True)
        eq_child = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1, 2}), "triggered", True)
        ws_0 = sim.resolve_character_stats(_make_state((eq_coc_0, eq_child)), weapon_set=1)
        ws_s = sim.resolve_character_stats(_make_state((eq_coc_s, eq_child)), weapon_set=1)
        h_0 = sim.evaluate_skill_hit(ws_0, eq_child, monster, triggered_by_meta=True)
        h_s = sim.evaluate_skill_hit(ws_s, eq_child, monster, triggered_by_meta=True)
        assert h_s.post_cold == pytest.approx(h_0.post_cold * 1.10, rel=1e-5)
        assert h_s.mana_cost == pytest.approx(h_0.mana_cost * 0.90, rel=1e-5)

    # 3. Elemental Confluence counts ALL 5 Elemental Ailments (Ignite, Chill, Freeze, Shock, Electrocute)!
    eq_ec = sim.EquippedSkill("Cyclone", ("Elemental Confluence",), 20, 0, frozenset({1, 2}), "boss", True)
    ws_b = sim.resolve_character_stats(_make_state((eq_c0,)), weapon_set=1)
    h_ec0 = sim.evaluate_skill_hit(ws_b, eq_ec, monster)
    h_ec5 = sim.evaluate_skill_hit(
        ws_b,
        eq_ec,
        monster,
        enemy_ignited=True,
        enemy_chilled=True,
        enemy_frozen=True,
        enemy_shocked_mult=1.20,
        enemy_electrocuted=True,
    )
    # 5 ailments * 5% = 1.25x more attack damage * 1.20x shock = 1.50x on cold/light!
    assert h_ec5.post_cold == pytest.approx(h_ec0.post_cold * 1.25 * 1.20, rel=1e-5)

    # 4. Pursuit III & Retreat III require explicit qualifying hit context (clear-only skill on bar does NOT buff!).
    eq_la = sim.EquippedSkill("Lightning Arrow", (), 20, 0, frozenset({1, 2}), "clear", True)
    eq_pur = sim.EquippedSkill("Cyclone", ("Pursuit III",), 20, 0, frozenset({1, 2}), "boss", True)
    eq_ret = sim.EquippedSkill("Lightning Arrow", ("Retreat III",), 20, 0, frozenset({1, 2}), "boss", True)
    ws_solo_m = sim.resolve_character_stats(_make_state((eq_pur,)), weapon_set=1)
    ws_both = sim.resolve_character_stats(_make_state((eq_pur, eq_la)), weapon_set=1)
    assert sim.evaluate_skill_hit(ws_both, eq_pur, monster).post_cold == pytest.approx(
        sim.evaluate_skill_hit(ws_solo_m, eq_pur, monster).post_cold, rel=1e-5
    )
    assert sim.evaluate_skill_hit(ws_both, eq_pur, monster, recent_proj_attack_hit=True).post_cold == pytest.approx(
        sim.evaluate_skill_hit(ws_solo_m, eq_pur, monster).post_cold * 1.35, rel=1e-5
    )
    ws_solo_p = sim.resolve_character_stats(_make_state((eq_ret,)), weapon_set=1)
    ws_both_p = sim.resolve_character_stats(_make_state((eq_c0, eq_ret)), weapon_set=1)
    assert sim.evaluate_skill_hit(ws_both_p, eq_ret, monster).post_cold == pytest.approx(
        sim.evaluate_skill_hit(ws_solo_p, eq_ret, monster).post_cold, rel=1e-5
    )
    assert sim.evaluate_skill_hit(ws_both_p, eq_ret, monster, recent_melee_attack_hit=True).post_cold == pytest.approx(
        sim.evaluate_skill_hit(ws_solo_p, eq_ret, monster).post_cold * 1.35, rel=1e-5
    )

    # 5. Scouring Flame & Olroth's Hubris require Runic Ward!
    eq_sf = sim.EquippedSkill("Cyclone", ("Scouring Flame",), 20, 0, frozenset({1, 2}), "boss", True)
    h_sf_0w = sim.evaluate_skill_hit(ws_b, eq_sf, monster)
    assert h_sf_0w.ward_cost > 0.0
    rep_sf_0w, _ = sim.simulate_timeline(_make_state((eq_sf,)), ws_b, "boss")
    assert rep_sf_0w.ward_cost_ok is False
    assert rep_sf_0w.self_drain_ok is False
    ws_w = sim.replace(ws_b, max_ward=500.0)
    rep_sf_w, _ = sim.simulate_timeline(_make_state((eq_sf,)), ws_w, "boss")
    assert rep_sf_w.ward_cost_ok is True
    eq_oh = sim.EquippedSkill("Cyclone", ("Olroth's Hubris",), 20, 0, frozenset({1, 2}), "boss", True)
    h_oh_0w = sim.evaluate_skill_hit(ws_b, eq_oh, monster)
    h_oh_w = sim.evaluate_skill_hit(ws_w, eq_oh, monster)
    assert h_oh_w.pre_phys > h_oh_0w.pre_phys
    assert h_oh_w.pre_cold > h_oh_0w.pre_cold

    # 6. Direct-damage supports: Stoicism II, Dauntless, Clash, Exploit Weakness, Zenith I, Unleash, Overextend, Charged Shots II.
    h_0 = sim.evaluate_skill_hit(ws_b, eq_c0, monster)
    assert sim.evaluate_skill_hit(
        ws_b,
        sim.EquippedSkill("Cyclone", ("Stoicism II",), 20, 0, frozenset({1, 2}), "boss", True),
        monster,
        stoicism_s=4.0,
    ).post_cold == pytest.approx(h_0.post_cold * 1.20, rel=1e-5)
    assert (
        sim.evaluate_skill_hit(
            ws_b,
            sim.EquippedSkill("Cyclone", ("Dauntless",), 20, 0, frozenset({1, 2}), "boss", True),
            monster,
            moving=True,
        ).total_post_mit
        == 0.0
    )
    assert sim.evaluate_skill_hit(
        ws_b,
        sim.EquippedSkill("Cyclone", ("Clash",), 20, 0, frozenset({1, 2}), "boss", True),
        monster,
        enemy_higher_life_pct=True,
    ).post_cold == pytest.approx(h_0.post_cold * 1.40, rel=1e-5)
    assert sim.evaluate_skill_hit(
        ws_b,
        sim.EquippedSkill("Cyclone", ("Exploit Weakness",), 20, 0, frozenset({1, 2}), "boss", True),
        monster,
        enemy_armour_broken=True,
    ).post_cold == pytest.approx(h_0.post_cold * 1.40, rel=1e-5)
    eq_cm0 = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1, 2}), "boss", True)
    h_cm0 = sim.evaluate_skill_hit(ws_b, eq_cm0, monster)
    assert sim.evaluate_skill_hit(
        ws_b,
        sim.EquippedSkill("Comet", ("Zenith I",), 20, 0, frozenset({1, 2}), "boss", True),
        monster,
        above_90pct_mana=True,
    ).post_cold == pytest.approx(h_cm0.post_cold * 1.30, rel=1e-5)
    assert sim.evaluate_skill_hit(
        ws_b, sim.EquippedSkill("Comet", ("Unleash",), 20, 0, frozenset({1, 2}), "boss", True), monster
    ).post_phys == pytest.approx(h_cm0.post_phys * 1.25, rel=1e-5)
    assert (
        sim.evaluate_skill_hit(
            ws_b, sim.EquippedSkill("Cyclone", ("Overextend",), 20, 0, frozenset({1, 2}), "boss", True), monster
        ).total_post_mit
        > h_0.total_post_mit
    )
    # Pin check MUST NOT false-positive on Pinpoint Critical!
    ws_pin_false = sim.resolve_character_stats(
        _make_state((sim.EquippedSkill("Cyclone", ("Pinpoint Critical",), 20, 0, frozenset({1, 2}), "boss", True),)),
        weapon_set=1,
    )
    ws_pin_true = sim.resolve_character_stats(
        _make_state((sim.EquippedSkill("Cyclone", ("Pin",), 20, 0, frozenset({1, 2}), "boss", True),)),
        weapon_set=1,
    )
    assert ws_pin_false.has_external_pin_source is False
    assert ws_pin_true.has_external_pin_source is True

    # 7. Honest `sim_modeled` audit: modeled supports True, unsimulated entity supports False & ranked < 0!
    sup_cat = cat._support_catalog()
    assert sup_cat["Concentrated Area"].sim_modeled is True
    assert sup_cat["Spell Echo"].sim_modeled is True
    assert sup_cat["Breachlord's Rift"].sim_modeled is True
    assert sup_cat["Ahn's Citadel"].sim_modeled is False
    assert opt._sup_static_rank(sup_cat, "Ahn's Citadel") < 0.0
    n_unmodeled = sum(1 for se in sup_cat.values() if not se.sim_modeled)
    assert n_unmodeled > 100  # Honest separation of unsimulated utility/entity supports


def test_round1_normalizer_skill_search_zh_tw_and_shortlist_recall() -> None:
    from dataclasses import replace

    from sebbuild_poe2.unified import support_effects_101 as se101

    sup_cat = cat._support_catalog()

    # 1. Compiler normalizer `_ms_`, `_per_minute_`, Double Barrel sign, and 7 unobtainable evidence entries.
    assert sup_cat["Echoing Cry"].mechanic_params["warcry_echo_delay_ms_from_support_s"] == pytest.approx(1.3)
    assert sup_cat["Deadly Resolve"].mechanic_params[
        "gain_dangerous_resolve_stack_per_X_ms_channeling_s"
    ] == pytest.approx(1.0)
    assert sup_cat["Fire Exposure"].mechanic_params["inflict_exposure_for_x_ms_on_ignite_s"] == pytest.approx(8.0)
    assert sup_cat["Vitality I"].mechanic_params[
        "support_vitality_life_regeneration_rate_per_minute_%_per_s"
    ] == pytest.approx(1.0)
    assert sup_cat["Vitality II"].mechanic_params[
        "support_vitality_life_regeneration_rate_per_minute_%_per_s"
    ] == pytest.approx(2.0)
    assert sup_cat["Double Barrel I"].mechanic_params["reload_speed_more"] == pytest.approx(0.70)
    assert sup_cat["Double Barrel II"].mechanic_params["reload_speed_more"] == pytest.approx(0.80)
    assert sup_cat["Double Barrel I"].mechanic_params[
        "support_double_barrel_crossbow_reload_speed_+%_final"
    ] == pytest.approx(-30.0)
    assert len(se101.UNOBTAINABLE_101_EVIDENCE) == 7

    # 2. `skill_search` case-insensitive dedup, deterministic order, and unknown `tier` ValueError.
    dedup = sks.datamined_legal_supports(
        "Cyclone",
        char_lv=90,
        max_support_tier=5,
        allow_lineage=True,
        candidate_pool=("Concentrated Area", "concentrated area"),
    )
    assert len(dedup) == 1
    assert dedup[0] == "Concentrated Area"
    with pytest.raises(ValueError, match="Unknown progression tier"):
        sks.datamined_legal_supports("Cyclone", tier="not_a_real_tier")

    # 3. `zh_TW` Roman numeral spacing fixes.
    zh = json.loads((POE2DB_DIR / "zh_tw_dictionary_1.0.json").read_text(encoding="utf-8"))["supports"]
    assert zh["Fan The Flames II"] == "灼炎扇舞 II"
    assert zh["Minion Splash I"] == "召喚物擴散 I"
    assert zh["Minion Splash II"] == "召喚物擴散 II"
    assert zh["Shock Conduction II"] == "感電傳導 II"
    assert zh["Thrill of the Kill II"] == "殺戮渴望 II"

    # 4. `_shortlist_supports` 100% top-5 real-sim recall across chayula_dagger, maa_sword, Cyclone, Lightning Arrow, Comet!
    all_sups = tuple(sup_cat.keys())
    stg_rich = replace(_stage("chase"), budget_cap_div=5000.0)
    monster = mech.monster_stats(82, "standard_boss")
    for sk in ("Shadow Assault", "Blade of Night", "Worldcutter", "Cyclone", "Lightning Arrow", "Comet"):
        ls = sks.datamined_legal_supports(
            sk, char_lv=90, max_support_tier=5, allow_lineage=True, candidate_pool=all_sups
        )
        eq0 = sim.EquippedSkill(sk, (), 20, 0, frozenset({1, 2}), "boss", True)
        ws = sim.resolve_character_stats(_make_state((eq0,)), weapon_set=1)
        sh = set(
            opt._shortlist_supports(
                sup_cat, ls, stage=stg_rich, skill_name=sk, ws_stats=ws, base_eq=eq0, monster=monster
            )
        )
        b = sim.evaluate_skill_hit(ws, eq0, monster)
        bd = b.total_post_mit / max(b.attack_time_s, 0.01)
        ranked = []
        for s in ls:
            if not sup_cat[s].sim_modeled:
                continue
            h = sim.evaluate_skill_hit(ws, sim.EquippedSkill(sk, (s,), 20, 0, frozenset({1, 2}), "boss", True), monster)
            ranked.append(
                (
                    (h.total_post_mit / max(h.attack_time_s, float(sup_cat[s].cooldown_s or 0.0), 0.01)) / bd
                    if bd
                    else 0.0,
                    s,
                )
            )
        ranked.sort(reverse=True)
        top5 = [s for _, s in ranked[:5]]
        missed = [s for s in top5 if s not in sh]
        assert missed == [], f"{sk} dropped top-5 real-sim supports: {missed} (top5={ranked[:5]})"
    # Verify specific named top supports are retained on their matching skills!
    for sk, must_have in (
        (
            "Shadow Assault",
            (
                "Impaling Blade III",
                "Volatile Shades",
                "Concentrated Area",
                "Rageforged II",
                "Vorana's Siege",
                "Uul-Netol's Embrace",
            ),
        ),
        ("Worldcutter", ("Concentrated Area", "Rageforged II", "Vorana's Siege", "Uul-Netol's Embrace")),
        ("Comet", ("Spell Echo", "Zarokh's Refrain", "Zarokh's Revolt", "Rageforged II", "Chaos Attunement")),
    ):
        ls = sks.datamined_legal_supports(
            sk, char_lv=90, max_support_tier=5, allow_lineage=True, candidate_pool=all_sups
        )
        sh = set(opt._shortlist_supports(sup_cat, ls, stage=stg_rich, skill_name=sk))
        for nm in must_have:
            if nm in ls:
                assert nm in sh, f"{nm!r} dropped from {sk} shortlist!"


def test_round2_pursuit_retreat_qualifying_hit_gating_and_expiry() -> None:
    monster = mech.monster_stats(82, "standard_boss")

    # 1. Clear-only Lightning Arrow on bar does NOT buff boss Cyclone with Pursuit III in hit eval OR timeline.
    eq_c0 = sim.EquippedSkill("Cyclone", (), 20, 0, frozenset({1, 2}), "boss", True)
    eq_pur3 = sim.EquippedSkill("Cyclone", ("Pursuit III",), 20, 0, frozenset({1, 2}), "boss", True)
    eq_la_clear = sim.EquippedSkill("Lightning Arrow", (), 20, 0, frozenset({1, 2}), "clear", True)
    st_base = _make_state((eq_c0, eq_la_clear))
    st_pur_clear = _make_state((eq_pur3, eq_la_clear))
    ws_base = sim.resolve_character_stats(st_base, weapon_set=1)
    ws_pur_clear = sim.resolve_character_stats(st_pur_clear, weapon_set=1)
    assert sim.evaluate_skill_hit(ws_pur_clear, eq_pur3, monster).post_cold == pytest.approx(
        sim.evaluate_skill_hit(ws_base, eq_c0, monster).post_cold, rel=1e-5
    )
    rep_base, _ = sim.simulate_timeline(st_base, ws_base, "boss")
    rep_pur_clear, _ = sim.simulate_timeline(st_pur_clear, ws_pur_clear, "boss")
    assert rep_pur_clear.direct_dps == pytest.approx(rep_base.direct_dps, rel=1e-5)

    # 2. Live timeline: Cyclone (Hourglass CD, Pursuit III) + Lightning Arrow (boss feeder) DOES activate Pursuit III
    #    after Lightning Arrow lands projectile attack hits during Cyclone's cooldown!
    eq_la_boss = sim.EquippedSkill("Lightning Arrow", (), 20, 0, frozenset({1, 2}), "boss", True)
    eq_hg_0 = sim.EquippedSkill("Cyclone", ("Hourglass",), 20, 0, frozenset({1, 2}), "boss", True)
    eq_hg_pur = sim.EquippedSkill("Cyclone", ("Hourglass", "Pursuit III"), 20, 0, frozenset({1, 2}), "boss", True)
    st_hg_0 = _make_state((eq_hg_0, eq_la_boss))
    st_hg_pur = _make_state((eq_hg_pur, eq_la_boss))
    rep_hg_0, _ = sim.simulate_timeline(st_hg_0, sim.resolve_character_stats(st_hg_0, weapon_set=1), "boss")
    rep_hg_pur, _ = sim.simulate_timeline(st_hg_pur, sim.resolve_character_stats(st_hg_pur, weapon_set=1), "boss")
    assert rep_hg_pur.direct_dps > rep_hg_0.direct_dps

    # 3. Exact window expiry check matching supports_1.0.1.json (8.0s for I/II, 4.0s for III).
    for sup_nm, window_s, mult in (
        ("Pursuit I", 8.0, 1.20),
        ("Pursuit II", 8.0, 1.25),
        ("Pursuit III", 4.0, 1.35),
    ):
        eq_p = sim.EquippedSkill("Cyclone", (sup_nm,), 20, 0, frozenset({1, 2}), "boss", True)
        ws_p = sim.resolve_character_stats(_make_state((eq_p,)), weapon_set=1)
        tpl = sim._build_skill_hit_template(ws_p, eq_p, context="boss")
        assert tpl.pursuit_window_s == pytest.approx(window_s)
        s_mock: dict[str, object] = {
            "t": 10.0,
            "rage": 0.0,
            "stats": ws_p,
            "monster": monster,
            "context": "boss",
            "bz_eff": 1.0,
            "jagged_flat": (3.0, 4.0),
            "purple_per_stack": 0.07,
            "frenzy": 0,
            "charge_reg_speed_inc": 0.0,
            "curse_entries": [],
            "am_cw_stacks": 0.0,
            "am_cw_mag_mult": 1.0,
            "am_cw_until": -1.0,
            "p_anc_cd": 0.0,
            "last_anc_boost_t": -1e9,
            "recent_ele_skill_ts": {},
            "armour_broken_until": -1.0,
            "tracker": type(
                "_T",
                (),
                {
                    "chill_until_t": -1.0,
                    "freeze_until_t": -1.0,
                    "ignite_events": (),
                    "_queue_prob": staticmethod(lambda *_a: 0.0),
                },
            )(),
            "mana_ledger": type("_M", (), {"cur": 100.0, "pool_max": 100.0})(),
            "static_hit_flags": False,
            "primary": eq_p,
            "primary_fast_hits": {},
            "hit_memo": {},
            "wither_mag_inc": 0.0,
            "wither_chaos_hit_taken": False,
            "last_proj_attack_hit_t": 10.0 - (window_s - 0.1),
            "last_melee_attack_hit_t": -1e9,
        }
        sp_cyc = cat.load_skill_spec("Cyclone")
        meta = (
            sp_cyc,
            (),
            False,
            (0.0, 0.0),
            False,
            False,
            False,
            False,
            False,
            False,
            False,
            None,
            None,
            None,
            1.0,
            1.0,
            1.0,
            0.0,
            tpl,
        )
        cond = (
            False,
            0.0,
            False,
            0.0,
            0.0,
            0.0,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
            True,
            False,
            1.0,
            0.0,
            1.0,
            0,
            0.0,
            1.0,
            0.0,
            False,
            False,
            False,
            0.0,
        )
        bh_in = sim._evaluate_step_hit(s_mock, eq_p, meta, cond)[0]
        s_mock["last_proj_attack_hit_t"] = 10.0 - (window_s + 0.1)
        bh_out = sim._evaluate_step_hit(s_mock, eq_p, meta, cond)[0]
        assert bh_in.post_cold == pytest.approx(bh_out.post_cold * mult, rel=1e-5)

    # 4. Retreat III matches exact 4.0s window (8.0s for I/II) and requires qualifying melee hit.
    for sup_nm, window_s, mult in (
        ("Retreat I", 8.0, 1.20),
        ("Retreat II", 8.0, 1.25),
        ("Retreat III", 4.0, 1.35),
    ):
        eq_r = sim.EquippedSkill("Lightning Arrow", (sup_nm,), 20, 0, frozenset({1, 2}), "boss", True)
        ws_r = sim.resolve_character_stats(_make_state((eq_r, eq_c0)), weapon_set=1)
        tpl_r = sim._build_skill_hit_template(ws_r, eq_r, context="boss")
        assert tpl_r.retreat_window_s == pytest.approx(window_s)
        h_off = sim.evaluate_skill_hit(ws_r, eq_r, monster, recent_melee_attack_hit=False)
        h_on = sim.evaluate_skill_hit(ws_r, eq_r, monster, recent_melee_attack_hit=True)
        assert h_on.post_cold == pytest.approx(h_off.post_cold * mult, rel=1e-5)


def test_round2_fluke_and_ixchel_per_meta_scoping_no_cross_meta_leak() -> None:
    monster = mech.monster_stats(82, "standard_boss")
    for meta_sup in ("Fluke", "Ixchel's Torment"):
        eq_coc_0 = sim.EquippedSkill("Cast on Critical", (), 20, 0, frozenset({1, 2}), "utility", True)
        eq_coc_s = sim.EquippedSkill("Cast on Critical", (meta_sup,), 20, 0, frozenset({1, 2}), "utility", True)
        eq_coea_s = sim.EquippedSkill(
            "Cast on Elemental Ailment", (meta_sup,), 20, 0, frozenset({1, 2}), "utility", True
        )
        eq_coea_0 = sim.EquippedSkill("Cast on Elemental Ailment", (), 20, 0, frozenset({1, 2}), "utility", True)
        eq_child_linked = sim.EquippedSkill(
            "Comet", (), 20, 0, frozenset({1, 2}), "triggered", True, trigger_parent="Cast on Critical"
        )
        eq_child_unlinked = sim.EquippedSkill("Comet", (), 20, 0, frozenset({1, 2}), "triggered", True)
        eq_child_other = sim.EquippedSkill(
            "Comet", (), 20, 0, frozenset({1, 2}), "triggered", True, trigger_parent="Cast on Elemental Ailment"
        )

        ws_0 = sim.resolve_character_stats(_make_state((eq_coc_0, eq_coea_0, eq_child_linked)), weapon_set=1)
        ws_both = sim.resolve_character_stats(_make_state((eq_coc_s, eq_coea_s, eq_child_linked)), weapon_set=1)
        h_0 = sim.evaluate_skill_hit(ws_0, eq_child_linked, monster, triggered_by_meta=True)
        h_both_linked = sim.evaluate_skill_hit(ws_both, eq_child_linked, monster, triggered_by_meta=True)
        h_both_unlinked = sim.evaluate_skill_hit(ws_both, eq_child_unlinked, monster, triggered_by_meta=True)

        # Two meta skills both with Fluke / Ixchel's Torment MUST stay at 1.10x dmg & 0.90x cost when linked;
        # an unlinked child with ambiguous multiple meta hosts fails closed to 1.00x (R19 fix).
        assert h_both_linked.post_cold == pytest.approx(h_0.post_cold * 1.10, rel=1e-5)
        assert h_both_linked.mana_cost == pytest.approx(h_0.mana_cost * 0.90, rel=1e-5)
        assert h_both_unlinked.post_cold == pytest.approx(h_0.post_cold, rel=1e-5)
        assert h_both_unlinked.mana_cost == pytest.approx(h_0.mana_cost, rel=1e-5)

        # Child explicitly hosted by an UNSUPPORTED 2nd meta skill MUST get 1.00x (zero leak from Cast on Critical!).
        ws_only_coc = sim.resolve_character_stats(_make_state((eq_coc_s, eq_coea_0, eq_child_other)), weapon_set=1)
        h_other = sim.evaluate_skill_hit(ws_only_coc, eq_child_other, monster, triggered_by_meta=True)
        assert h_other.post_cold == pytest.approx(h_0.post_cold, rel=1e-5)
        assert h_other.mana_cost == pytest.approx(h_0.mana_cost, rel=1e-5)


def test_round2_shortlist_excludes_unmodeled_from_static_and_mana_fallbacks() -> None:
    from dataclasses import replace

    sup_cat = cat._support_catalog()
    all_sups = tuple(sup_cat.keys())
    stg_rich = replace(_stage("chase"), budget_cap_div=5000.0)
    monster = mech.monster_stats(82, "standard_boss")

    for sk in ("Comet", "Lightning Arrow", "Cyclone"):
        ls = sks.datamined_legal_supports(
            sk, char_lv=90, max_support_tier=5, allow_lineage=True, candidate_pool=all_sups
        )
        eq0 = sim.EquippedSkill(sk, (), 20, 0, frozenset({1, 2}), "boss", True)
        ws = sim.resolve_character_stats(_make_state((eq0,)), weapon_set=1)
        for inc_div in (False, True):
            sh = opt._shortlist_supports(
                sup_cat,
                ls,
                stage=stg_rich,
                skill_name=sk,
                ws_stats=ws,
                base_eq=eq0,
                monster=monster,
                include_attr_diversity=inc_div,
            )
            unmodeled = [s for s in sh if not sup_cat[s].sim_modeled]
            assert unmodeled == [], f"{sk} (diversity={inc_div}) included unmodeled supports: {unmodeled}"
            if sk == "Comet":
                assert "Mana Bounty" not in sh
                assert "Mana Flare" not in sh


def test_round3_deserialize_build_state_preserves_trigger_parent() -> None:
    monster = mech.monster_stats(82, "standard_boss")
    eq_coc_0 = sim.EquippedSkill("Cast on Critical", (), 20, 0, frozenset({1, 2}), "utility", True)
    eq_coc_fluke = sim.EquippedSkill("Cast on Critical", ("Fluke",), 20, 0, frozenset({1, 2}), "utility", True)
    eq_coea_0 = sim.EquippedSkill("Cast on Elemental Ailment", (), 20, 0, frozenset({1, 2}), "utility", True)
    eq_child_other = sim.EquippedSkill(
        "Comet", (), 20, 0, frozenset({1, 2}), "triggered", True, trigger_parent="Cast on Elemental Ailment"
    )

    state_0 = _make_state((eq_coc_0, eq_coea_0, eq_child_other))
    state = _make_state((eq_coc_fluke, eq_coea_0, eq_child_other))
    raw = opt.serialize_build_state(state)
    assert raw["skills"][2]["trigger_parent"] == "Cast on Elemental Ailment"

    restored = opt.deserialize_build_state(raw, state.spec)
    assert restored.skills[2].trigger_parent == "Cast on Elemental Ailment"

    ws_0 = sim.resolve_character_stats(state_0, weapon_set=1)
    ws_restored = sim.resolve_character_stats(restored, weapon_set=1)
    h_0 = sim.evaluate_skill_hit(ws_0, eq_child_other, monster, triggered_by_meta=True)
    h_restored = sim.evaluate_skill_hit(ws_restored, restored.skills[2], monster, triggered_by_meta=True)
    assert h_restored.post_cold == pytest.approx(h_0.post_cold, rel=1e-5)
    assert h_restored.mana_cost == pytest.approx(h_0.mana_cost, rel=1e-5)

    # Legacy serialized skill dicts without the "trigger_parent" key deserialize cleanly to None.
    legacy_raw = {
        **raw,
        "skills": [{k: v for k, v in sk.items() if k != "trigger_parent"} for sk in raw["skills"]],
    }
    restored_legacy = opt.deserialize_build_state(legacy_raw, state.spec)
    assert all(sk.trigger_parent is None for sk in restored_legacy.skills)
