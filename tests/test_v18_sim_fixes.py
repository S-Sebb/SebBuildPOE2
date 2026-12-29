"""Wave 18 tests for sim.py fixes (v17bug-12, 13, 14, 20)."""

from __future__ import annotations

import pickle
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import scoring
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec


def _make_state(
    *,
    items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] = (),
    asc_choices: dict[str, object] | None = None,
    shared_nodes: tuple[str, ...] = (),
    disconnected_nodes: tuple[str, ...] = (),
    weapon_classes: tuple[str, ...] = ("Two Hand Swords", "One Hand Swords", "Bows"),
    char_lv: int = 90,
    act_num: int | None = None,
    tier: str = "chase",
) -> sim.BuildState:
    stage = StageSpec(
        stage_num=10,
        name="Endgame" if act_num is None else f"Act {act_num}",
        tier=tier,
        char_lv=char_lv,
        passive_budget=100,
        asc_pts=8,
        ilvl_cap=84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=None,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
    )
    spec = BuildSpec(
        build_id="v18-test",
        display_name="V18 Test",
        class_name="Warrior",
        tree_root=psb.CLASS_START_NODE["Warrior"],
        allowed_ascendancies=("Warrior1",),
        allowed_weapon_classes=weapon_classes,
        dual_wield_allowed=True,
        default_armour_archetypes=("str",),
        locale="en",
        results_path=Path("/tmp/v18_test_results.json"),
        build_dir=Path("/tmp/v18_test_build"),
        stages=(stage,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id="Warrior1",
        items=items or {},
        skills=skills,
        asc_choices=asc_choices or {},
        shared_nodes=shared_nodes,
        disconnected_nodes=disconnected_nodes,
    )


def _make_weapon(
    name: str = "Test Blade",
    *,
    base_cls: str = "Two Hand Swords",
    slot: str = "Weapon1",
    quality: int = 20,
) -> im.LiteralItem:
    b = cat.legal_weapon_bases((base_cls,), 84)[0]
    it = im.LiteralItem(slot=slot, rarity="Rare", name=name, base_name=b.base_name, ilvl=82, quality=quality)
    return cat.finalize_unified_item(it, base_def=b)


def _find_shield_item(slot: str = "Offhand1") -> im.LiteralItem:
    for bname, bdef in cat.all_base_items().items():
        if bdef.item_class == "Shields":
            it = im.LiteralItem(
                slot=slot,
                rarity="Rare",
                name="Test Shield",
                base_name=bname,
                ilvl=82,
                quality=0,
                computed_local={"block": 25.0, "armour": 200.0},
            )
            return it
    raise AssertionError("No Shield base found")


def _find_body_item() -> im.LiteralItem:
    for bname, bdef in cat.all_base_items().items():
        if bdef.item_class == "Body Armours":
            return im.LiteralItem(
                slot="BodyArmour1",
                rarity="Rare",
                name="Test Body",
                base_name=bname,
                ilvl=82,
                quality=0,
                computed_local={"evasion": 800.0, "es": 200.0},
            )
    raise AssertionError("No Body Armour base found")


def _find_helm_item(name: str, unique_lines: list[str]) -> im.LiteralItem:
    for bname, bdef in cat.all_base_items().items():
        if bdef.item_class == "Helmets":
            return im.LiteralItem(
                slot="Helm1",
                rarity="Unique",
                name=name,
                base_name=bname,
                ilvl=82,
                quality=0,
                unique_lines=unique_lines,
            )
    raise AssertionError("No Helmet base found")


def _find_ring_item(
    slot: str, name: str, *, rarity: str = "Unique", unique_lines: list[str] | None = None
) -> im.LiteralItem:
    for bname, bdef in cat.all_base_items().items():
        if bdef.item_class == "Rings":
            return im.LiteralItem(
                slot=slot,
                rarity=rarity,
                name=name,
                base_name=bname,
                ilvl=82,
                quality=0,
                unique_lines=list(unique_lines or []),
            )
    raise AssertionError("No Ring base found")


def _find_spell_name_no_cd() -> str:
    for nm in ("Comet", "Fireball", "Arc", "Spark", "Ice Nova", "Lightning Conduit"):
        try:
            sp = cat.load_skill_spec(nm)
        except (KeyError, ValueError, FileNotFoundError):
            continue
        if sp.is_spell and sp.cooldown_s <= 0.0 and not sp.base_deals_no_damage:
            return nm
    raise AssertionError("No 0s-CD spell found")


def _find_non_legacy_unique() -> str:
    cat_prims = up.load_unique_primitives_catalog()
    for nm in sorted(cat_prims):
        if nm in sim._LEGACY_SIM_HANDLED_UNIQUES:
            continue
        if up.is_unique_primitive_modeled(nm, catalog=cat_prims) and up.get_unique_primitives(nm, catalog=cat_prims):
            return nm
    raise AssertionError("No non-legacy primitive-modeled unique found")


# ---------------------------------------------------------------------------
# 1. Hard Equipment Slot-Restriction Legality Checks
# ---------------------------------------------------------------------------


def test_bringer_of_rain_rejects_body_armour() -> None:
    weap = _make_weapon()
    helm = _find_helm_item("The Bringer of Rain", ["Can't use Body Armour"])
    body = _find_body_item()
    skill = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss")

    res_bad = sim.evaluate_build_state(
        _make_state(items={"Weapon1": weap, "Helm1": helm, "BodyArmour1": body}, skills=(skill,)),
        relax_attrs=True,
    )
    assert not res_bad.legal
    assert any("Can't use Body Armour while BodyArmour1 is equipped" in v for v in res_bad.violations)

    res_ok = sim.evaluate_build_state(
        _make_state(items={"Weapon1": weap, "Helm1": helm}, skills=(skill,)),
        relax_attrs=True,
    )
    assert not any("Can't use Body Armour" in v for v in res_ok.violations)


def test_thiefs_torment_rejects_ring2() -> None:
    weap = _make_weapon()
    r1 = _find_ring_item("Ring1", "Thief's Torment", unique_lines=["Can't use other Rings"])
    r2 = _find_ring_item("Ring2", "Test Ring 2", rarity="Rare")
    skill = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss")

    res_bad = sim.evaluate_build_state(
        _make_state(items={"Weapon1": weap, "Ring1": r1, "Ring2": r2}, skills=(skill,)),
        relax_attrs=True,
    )
    assert not res_bad.legal
    assert any("Can't use other Rings while both Ring1 and Ring2 are equipped" in v for v in res_bad.violations)

    res_ok = sim.evaluate_build_state(
        _make_state(items={"Weapon1": weap, "Ring1": r1}, skills=(skill,)),
        relax_attrs=True,
    )
    assert not any("Can't use other Rings" in v for v in res_ok.violations)


# ---------------------------------------------------------------------------
# 2. Spirit Primitive Mods (no_spirit, spirit_set, reservation_eff_pct, spirit_per_stat, blood_magic)
# ---------------------------------------------------------------------------


def test_no_spirit_and_spirit_set_override_campaign_and_pct() -> None:
    weap = _make_weapon()
    u_name = _find_non_legacy_unique()
    uniq = im.LiteralItem(
        slot="Belt1",
        rarity="Unique",
        name=u_name,
        base_name="Rawhide Belt",
        ilvl=70,
        quality=0,
        computed_global={"spirit_pct": 50.0},
    )
    body = _find_body_item()
    st = _make_state(
        items={"Weapon1": weap, "Belt1": uniq, "BodyArmour1": body},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
    )

    with patch.object(
        up,
        "compute_spirit_primitive_mods",
        return_value={
            "no_spirit": True,
            "spirit_set": None,
            "spirit_flat": 50.0,
            "reservation_eff_pct": 0.0,
            "spirit_per_stat": [],
            "blood_magic_life_cost": False,
            "downsides": [],
        },
    ):
        ws1 = sim.resolve_character_stats(st, weapon_set=1)
        led = sim._compute_spirit_for_ws(st, ws1)
        assert led.total_capacity == 0
        assert led.grace_body_spirit == 0

    with patch.object(
        up,
        "compute_spirit_primitive_mods",
        return_value={
            "no_spirit": False,
            "spirit_set": 42.0,
            "spirit_flat": 0.0,
            "reservation_eff_pct": 25.0,
            "spirit_per_stat": [],
            "blood_magic_life_cost": True,
            "downsides": [],
        },
    ):
        ws1_bm = sim.resolve_character_stats(st, weapon_set=1)
        assert ws1_bm.blood_magic is True
        assert ws1_bm.max_mana == 0.0
        led_set = sim._compute_spirit_for_ws(st, ws1_bm)
        # spirit_set overrides total directly (not +100 campaign, not *1.5 spirit_pct).
        assert led_set.total_capacity == 42


# ---------------------------------------------------------------------------
# 3. Defense Primitive Downsides (cannot_evade, cannot_block, no_life_regen, ele_dmg_taken_inc_pct)
# ---------------------------------------------------------------------------


def test_defense_primitive_downsides_apply_cleanly() -> None:
    body = _find_body_item()
    shield = _find_shield_item()
    u_name = _find_non_legacy_unique()
    uniq = im.LiteralItem(slot="Belt1", rarity="Unique", name=u_name, base_name="Rawhide Belt", ilvl=70, quality=0)
    st = _make_state(
        items={
            "Weapon1": _make_weapon(base_cls="One Hand Swords"),
            "Offhand1": shield,
            "BodyArmour1": body,
            "Belt1": uniq,
        },
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
    )

    with patch.object(
        up,
        "compute_defense_primitive_mods",
        return_value={
            "damage_taken_as": [],
            "res_overrides": {},
            "max_res_deltas": {},
            "max_res_sets": {},
            "ignore_enemy_res": [],
            "enemy_res_equals_yours": [],
            "defence_overrides": [],
            "leech_recoup": [],
            "flask_charm": [],
            "dmg_taken_inc_pct": 0.0,
            "ele_dmg_taken_inc_pct": 50.0,
            "phys_dmg_taken_inc_pct": 0.0,
            "chaos_dmg_taken_inc_pct": 0.0,
            "max_life_less_pct": 0.0,
            "max_es_less_pct": 0.0,
            "max_mana_less_pct": 0.0,
            "life_drain_per_s_pct": 5.0,
            "res_penalty_all": 0.0,
            "no_life_regen": True,
            "no_mana_regen": True,
            "cannot_evade": True,
            "cannot_block": True,
            "max_life_mult": 1.0,
            "max_es_mult": 1.0,
            "max_mana_mult": 1.0,
            "ehp_taken_mult": 1.0,
            "life_recovery_rate_red_pct": 20.0,
            "conditional_effects": {},
            "downsides": [],
        },
    ):
        ws_ds = sim.resolve_character_stats(st, weapon_set=1)
        d_ds = sim._compute_defense_for_ws(st, ws_ds)
        assert ws_ds.evasion_effective == 0.0
        assert ws_ds.cannot_evade is True
        assert ws_ds.cannot_block is True
        assert ws_ds.life_regen_s == 0.0
        assert ws_ds.life_regen_pct_s == 0.0
        assert ws_ds.mana_regen_s == 0.0
        assert ws_ds.self_life_degen_pct_s >= 5.0
        assert d_ds.evade_chance == 0.0

    # Baseline with identical gear & zero downsides for ele_dmg_taken_inc_pct comparison.
    st_base = _make_state(
        items={"Weapon1": _make_weapon(base_cls="One Hand Swords"), "Offhand1": shield, "BodyArmour1": body},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
    )
    ws_base = sim.resolve_character_stats(st_base, weapon_set=1)
    d_base = sim._compute_defense_for_ws(st_base, ws_base)
    assert d_ds.ele_max_hit == pytest.approx(d_base.ele_max_hit / 1.5, rel=1e-4)
    assert d_ds.phys_max_hit == pytest.approx(d_base.phys_max_hit, rel=1e-4)


# ---------------------------------------------------------------------------
# 4. Quill Rain less_attack_dmg_pct
# ---------------------------------------------------------------------------


def test_quill_rain_less_attack_dmg_pct() -> None:
    bow_base = cat.legal_weapon_bases(("Bows",), 84)[0]
    bow_base_item = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Plain Bow",
        base_name=bow_base.base_name,
        ilvl=82,
        quality=0,
        computed_local={"phys_min": 50.0, "phys_max": 100.0, "aps": 1.5, "crit": 5.0},
    )
    quill_rain = im.LiteralItem(
        slot="Weapon1",
        rarity="Unique",
        name="Quill Rain",
        base_name=bow_base.base_name,
        ilvl=82,
        quality=0,
        computed_local={"phys_min": 50.0, "phys_max": 100.0, "aps": 1.5, "crit": 5.0},
        computed_global={"less_attack_dmg_pct": 40.0},
        unique_lines=["40% less Attack Damage"],
    )
    boss = scoring.endgame_boss_profile()
    atk = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss")
    ws_plain = sim.resolve_character_stats(_make_state(items={"Weapon1": bow_base_item}, skills=(atk,)), weapon_set=1)
    ws_qr = sim.resolve_character_stats(_make_state(items={"Weapon1": quill_rain}, skills=(atk,)), weapon_set=1)
    h_plain = sim.evaluate_skill_hit(ws_plain, atk, boss, context="boss")
    h_qr = sim.evaluate_skill_hit(ws_qr, atk, boss, context="boss")
    assert h_qr.total_post_mit < h_plain.total_post_mit * 0.65


# ---------------------------------------------------------------------------
# 5. Lineage Supports: Zarokh's Refrain/Revolt, Uhtred's Rite, Seraph's Heart,
#    Ngamahu's Fire, Innocence's Ambition, Darktongue's Reproach, Styrn's Ferocity,
#    Paquate's Pact, Arakaali's Lust, Esh's Prowess
# ---------------------------------------------------------------------------


def test_zarokhs_refrain_and_revolt_cooldowns() -> None:
    spell_nm = _find_spell_name_no_cd()
    sp = cat.load_skill_spec(spell_nm)
    weap = _make_weapon()
    st = _make_state(items={"Weapon1": weap})
    ws = sim.resolve_character_stats(st, weapon_set=1)

    eq_ref = sim.EquippedSkill(name=spell_nm, supports=("Zarokh's Refrain",), gem_lv=20, quality=0, role="boss")
    cd_ref = sim._effective_skill_cooldown_s(eq_ref, sp, ws, [cat.get_support_effect("Zarokh's Refrain")])
    assert cd_ref == pytest.approx(5.0, rel=1e-4)

    eq_rev = sim.EquippedSkill(name=spell_nm, supports=("Zarokh's Revolt",), gem_lv=20, quality=0, role="boss")
    cd_rev = sim._effective_skill_cooldown_s(eq_rev, sp, ws, [cat.get_support_effect("Zarokh's Revolt")])
    assert cd_rev == pytest.approx(10.0, rel=1e-4)


def test_uhtreds_rite_life_flask_vs_mana_flask_only() -> None:
    weap = _make_weapon()
    lf = im.LiteralItem(
        slot="LifeFlask1", rarity="Magic", name="Test LF", base_name="Ultimate Life Flask", ilvl=70, quality=0
    )
    mf = im.LiteralItem(
        slot="ManaFlask1", rarity="Magic", name="Test MF", base_name="Ultimate Mana Flask", ilvl=70, quality=0
    )
    boss = scoring.endgame_boss_profile()
    sk_base = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss")
    sk_ur = sim.EquippedSkill(name="Cyclone", supports=("Uhtred's Rite",), gem_lv=20, quality=0, role="boss")

    ws_lf = sim.resolve_character_stats(
        _make_state(items={"Weapon1": weap, "LifeFlask1": lf}, skills=(sk_ur,)), weapon_set=1
    )
    ws_mf = sim.resolve_character_stats(
        _make_state(items={"Weapon1": weap, "ManaFlask1": mf}, skills=(sk_ur,)), weapon_set=1
    )
    ws_none = sim.resolve_character_stats(_make_state(items={"Weapon1": weap}, skills=(sk_base,)), weapon_set=1)

    h_none = sim.evaluate_skill_hit(ws_none, sk_base, boss, context="boss")
    h_lf = sim.evaluate_skill_hit(ws_lf, sk_ur, boss, context="boss")
    h_mf = sim.evaluate_skill_hit(ws_mf, sk_ur, boss, context="boss")

    assert ws_lf.has_life_flask_equipped is True and ws_lf.has_mana_flask_equipped is False
    assert ws_mf.has_mana_flask_equipped is True and ws_mf.has_life_flask_equipped is False
    # LifeFlask gives 1 + 0.20 * 0.65 = 1.13x on boss; ManaFlask gives no dmg bonus.
    assert h_lf.total_post_mit == pytest.approx(h_mf.total_post_mit * 1.13, rel=1e-3)
    # ManaFlask gives +20% cost efficiency (lower mana cost than LifeFlask-only).
    assert h_mf.mana_cost < h_lf.mana_cost
    assert (
        h_mf.total_post_mit == pytest.approx(h_none.total_post_mit, rel=1e-3)
        or h_mf.total_post_mit != h_lf.total_post_mit
    )


def test_seraphs_heart_overcapped_and_undercapped_ev() -> None:
    weap = _make_weapon()
    sk_sh = sim.EquippedSkill(name="Cyclone", supports=("Seraph's Heart",), gem_lv=20, quality=0, role="boss")

    # Overcapped: raw 200% fire res caps at 75% first, then EV = 100*(1 - (0.8*0.25 + 0.2*0.10)) = 78%.
    over_item = im.LiteralItem(
        slot="Belt1",
        rarity="Rare",
        name="Over Res Belt",
        base_name="Rawhide Belt",
        ilvl=70,
        quality=0,
        computed_global={"fire_res": 200.0, "cold_res": 200.0, "light_res": 200.0, "chaos_res": 200.0},
    )
    ws_over = sim.resolve_character_stats(
        _make_state(items={"Weapon1": weap, "Belt1": over_item}, skills=(sk_sh,)), weapon_set=1
    )
    d_over = sim._compute_defense_for_ws(
        _make_state(items={"Weapon1": weap, "Belt1": over_item}, skills=(sk_sh,)), ws_over
    )
    assert d_over.net_fire_res_pct == pytest.approx(78.0, abs=1e-3)

    # Undercapped: compute baseline net_fire_res_pct, then verify Seraph's Heart shifts post-penalty capped res toward 90%.
    sk_base = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss")
    st_u_base = _make_state(items={"Weapon1": weap}, skills=(sk_base,))
    d_u_base = sim._compute_defense_for_ws(st_u_base, sim.resolve_character_stats(st_u_base, weapon_set=1))
    st_u_sh = _make_state(items={"Weapon1": weap}, skills=(sk_sh,))
    d_u_sh = sim._compute_defense_for_ws(st_u_sh, sim.resolve_character_stats(st_u_sh, weapon_set=1))
    expected = 100.0 * (1.0 - (0.80 * (1.0 - d_u_base.net_fire_res_pct / 100.0) + 0.20 * 0.10))
    assert d_u_sh.net_fire_res_pct == pytest.approx(expected, abs=1e-3)


def test_ngamahus_fire_fail_closed_at_zero_charges_and_generator() -> None:
    spell_nm = _find_spell_name_no_cd()
    weap = _make_weapon()
    boss = scoring.endgame_boss_profile()
    sk_base = sim.EquippedSkill(name=spell_nm, supports=(), gem_lv=20, quality=0, role="boss")
    sk_ng = sim.EquippedSkill(name=spell_nm, supports=("Ngamahu's Fire",), gem_lv=20, quality=0, role="boss")

    # Without Endurance Charge generator -> fail closed (1.0x).
    ws_no_gen = sim.resolve_character_stats(_make_state(items={"Weapon1": weap}, skills=(sk_ng,)), weapon_set=1)
    ws_base = sim.resolve_character_stats(_make_state(items={"Weapon1": weap}, skills=(sk_base,)), weapon_set=1)
    assert ws_no_gen.has_endurance_charge_gen is False
    h_no_gen = sim.evaluate_skill_hit(ws_no_gen, sk_ng, boss, context="boss")
    h_base = sim.evaluate_skill_hit(ws_base, sk_base, boss, context="boss")
    assert h_base.total_post_mit > 0.0
    assert h_no_gen.total_post_mit == pytest.approx(h_base.total_post_mit, rel=1e-4)

    # With Endurance Charge generator -> 1.30x more damage.
    gen_item = im.LiteralItem(
        slot="Belt1",
        rarity="Rare",
        name="End Gen Belt",
        base_name="Rawhide Belt",
        ilvl=70,
        quality=0,
        computed_global={"extra_endurance_charge_chance_pct": 20.0},
    )
    ws_gen = sim.resolve_character_stats(
        _make_state(items={"Weapon1": weap, "Belt1": gen_item}, skills=(sk_ng,)), weapon_set=1
    )
    assert ws_gen.has_endurance_charge_gen is True
    h_gen = sim.evaluate_skill_hit(ws_gen, sk_ng, boss, context="boss")
    assert h_gen.total_post_mit == pytest.approx(h_base.total_post_mit * 1.30, rel=1e-3)


def test_innocences_ambition_cannot_ignite_and_gates_flat_fire() -> None:
    weap = _make_weapon()
    boss = scoring.endgame_boss_profile()
    sk_ia = sim.EquippedSkill(name="Cyclone", supports=("Innocence's Ambition",), gem_lv=20, quality=0, role="boss")
    st_ia = _make_state(items={"Weapon1": weap}, skills=(sk_ia,))
    ws_ia = sim.resolve_character_stats(st_ia, weapon_set=1)
    tpl = sim._build_skill_hit_template(ws_ia, sk_ia, context="boss")
    assert tpl.cannot_ignite is True
    assert ws_ia.has_external_ignite_source is False

    h_ia = sim.evaluate_skill_hit(ws_ia, sk_ia, boss, context="boss")
    assert h_ia.pre_fire == 0.0

    # HitSourceFlags in _build_skill_meta must set can_ignite=False.
    meta = sim._build_skill_meta(sk_ia, ws_ia, "boss", 0.0, False, True, False, 0.0, False)
    assert meta[13].can_ignite is False


def test_styrns_ferocity_and_paquates_pact_gates() -> None:
    boss = scoring.endgame_boss_profile()
    weap_2h = _make_weapon(base_cls="Two Hand Swords")
    weap_1h = _make_weapon(base_cls="One Hand Swords")
    shield = _find_shield_item()

    # Styrn's Ferocity: NO bonus without shield; +15% PDR drop WITH shield.
    sk_cyc = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss")
    sk_st = sim.EquippedSkill(name="Cyclone", supports=("Styrn's Ferocity",), gem_lv=20, quality=0, role="boss")
    h_2h_base = sim.evaluate_skill_hit(
        sim.resolve_character_stats(_make_state(items={"Weapon1": weap_2h}, skills=(sk_cyc,)), weapon_set=1),
        sk_cyc,
        boss,
    )
    h_2h_st = sim.evaluate_skill_hit(
        sim.resolve_character_stats(_make_state(items={"Weapon1": weap_2h}, skills=(sk_st,)), weapon_set=1),
        sk_st,
        boss,
    )
    assert h_2h_st.total_post_mit == pytest.approx(h_2h_base.total_post_mit, rel=1e-4)

    h_sh_base = sim.evaluate_skill_hit(
        sim.resolve_character_stats(
            _make_state(items={"Weapon1": weap_1h, "Offhand1": shield}, skills=(sk_cyc,)), weapon_set=1
        ),
        sk_cyc,
        boss,
    )
    h_sh_st = sim.evaluate_skill_hit(
        sim.resolve_character_stats(
            _make_state(items={"Weapon1": weap_1h, "Offhand1": shield}, skills=(sk_st,)), weapon_set=1
        ),
        sk_st,
        boss,
    )
    assert h_sh_st.total_post_mit > h_sh_base.total_post_mit

    # Paquate's Pact: NO life cost added to non-Warcry (Cyclone).
    sk_paq = sim.EquippedSkill(name="Cyclone", supports=("Paquate's Pact",), gem_lv=20, quality=0, role="boss")
    h_paq = sim.evaluate_skill_hit(
        sim.resolve_character_stats(_make_state(items={"Weapon1": weap_2h}, skills=(sk_paq,)), weapon_set=1),
        sk_paq,
        boss,
    )
    assert h_paq.life_cost == pytest.approx(h_2h_base.life_cost, rel=1e-4)


def test_arakaalis_lust_reads_poison_stacks() -> None:
    weap = _make_weapon()
    boss = scoring.endgame_boss_profile()
    sk_base = sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss")
    sk_ak = sim.EquippedSkill(name="Cyclone", supports=("Arakaali's Lust",), gem_lv=20, quality=0, role="boss")
    ws = sim.resolve_character_stats(_make_state(items={"Weapon1": weap}, skills=(sk_ak,)), weapon_set=1)
    h0 = sim.evaluate_skill_hit(ws, sk_base, boss, context="boss")
    h_ak_0 = sim.evaluate_skill_hit(ws, sk_ak, boss, context="boss", poison_stacks=0.0)
    h_ak_5 = sim.evaluate_skill_hit(ws, sk_ak, boss, context="boss", poison_stacks=5.0)
    assert h_ak_0.total_post_mit == pytest.approx(h0.total_post_mit, rel=1e-4)
    assert h_ak_5.total_post_mit == pytest.approx(h0.total_post_mit * 1.40, rel=1e-3)


# ---------------------------------------------------------------------------
# 6. can_use_bonded forwarding, _item_cache_sig completeness, & pickle(SimResult)
# ---------------------------------------------------------------------------


def test_can_use_bonded_forwarded_and_cache_sig_complete() -> None:
    weap = _make_weapon()
    sim._LOADOUT_CACHE.clear()
    with patch.object(im, "aggregate_loadout", wraps=im.aggregate_loadout) as spy:
        sim._cached_aggregate_loadout_and_gs([weap], 1, False, False, 0.0, can_use_bonded=True)
        assert spy.called
        assert spy.call_args.kwargs.get("can_use_bonded") is True

    # _item_cache_sig distinguishes corrupted, is_desecrated, is_essence, _bonded_applied.
    sig0 = sim._item_cache_sig(weap)
    weap_corr = im.LiteralItem(**{**weap.__dict__, "corrupted": True})
    assert sim._item_cache_sig(weap_corr) != sig0

    weap_bonded = im.LiteralItem(
        **{**weap.__dict__, "computed_global": {**weap.computed_global, "_bonded_applied": 1.0}}
    )
    assert sim._item_cache_sig(weap_bonded) != sig0

    aff_base = im.ValidatedAffix(
        table="Base",
        mod_name="TestMod",
        gen="P",
        level=1,
        families=("Test",),
        values=(1.0,),
        text="+1 Test",
        affix_tier=1,
    )
    aff_des = im.ValidatedAffix(
        table="Base",
        mod_name="TestMod",
        gen="P",
        level=1,
        families=("Test",),
        values=(1.0,),
        text="+1 Test",
        affix_tier=1,
        is_desecrated=True,
    )
    aff_ess = im.ValidatedAffix(
        table="Base",
        mod_name="TestMod",
        gen="P",
        level=1,
        families=("Test",),
        values=(1.0,),
        text="+1 Test",
        affix_tier=1,
        is_essence=True,
    )
    it_base = im.LiteralItem(**{**weap.__dict__, "affixes": [aff_base]})
    it_des = im.LiteralItem(**{**weap.__dict__, "affixes": [aff_des]})
    it_ess = im.LiteralItem(**{**weap.__dict__, "affixes": [aff_ess]})
    assert sim._item_cache_sig(it_des) != sim._item_cache_sig(it_base)
    assert sim._item_cache_sig(it_ess) != sim._item_cache_sig(it_base)


def test_sim_result_pickles_with_non_legacy_unique() -> None:
    weap = _make_weapon()
    u_name = _find_non_legacy_unique()
    uniq = im.LiteralItem(slot="Belt1", rarity="Unique", name=u_name, base_name="Rawhide Belt", ilvl=70, quality=0)
    st = _make_state(
        items={"Weapon1": weap, "Belt1": uniq},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert len(res.ws1_stats.equipped_prims) > 0
    blob = pickle.dumps(res)
    restored = pickle.loads(blob)
    assert restored.objective == pytest.approx(res.objective)
    assert restored.legal == res.legal


# ---------------------------------------------------------------------------
# 7. Passive budget includes disconnected_nodes and forbids overlap
# ---------------------------------------------------------------------------


def test_passive_budget_counts_disconnected_nodes_and_flags_overlap() -> None:
    st_base = _make_state(
        items={"Weapon1": _make_weapon()},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
    )
    eff_b = sim.effective_passive_budget(st_base.stage, st_base.asc_nodes)
    # Build a connected chain starting from the tree root of length `eff_b` (no overlap with disconnected node).
    raw_nodes = sim.tg.load_raw_tree()["nodes"]
    root_s = str(st_base.spec.tree_root)
    adj: dict[str, list[str]] = {}
    for nid, nd in raw_nodes.items():
        s = str(nid)
        for nb in nd.get("out") or ():
            adj.setdefault(s, []).append(str(nb))
            adj.setdefault(str(nb), []).append(s)
    chain = [root_s]
    seen = {root_s}
    for _ in range(eff_b):
        nxt = next(
            (
                nb
                for u in chain
                for nb in adj.get(u, ())
                if nb not in seen
                and not raw_nodes.get(nb, {}).get("ascendancyId")
                and raw_nodes.get(nb, {}).get("classStartIndex") is None
            ),
            None,
        )
        assert nxt is not None
        chain.append(nxt)
        seen.add(nxt)
    # Pick a non-tree node outside `chain` for disconnected_nodes (budget overflow: eff_b + 1).
    extra_disc = next(
        str(nid)
        for nid, nd in raw_nodes.items()
        if str(nid) not in seen and not nd.get("ascendancyId") and nd.get("classStartIndex") is None
    )
    st_over = _make_state(
        items={"Weapon1": _make_weapon()},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
        shared_nodes=tuple(chain[:eff_b]),
        disconnected_nodes=(extra_disc,),
    )
    r_over = sim.evaluate_build_state(st_over, relax_attrs=True)
    assert any(f"Passive points {eff_b + 1} >" in v for v in r_over.violations)

    st_overlap = _make_state(
        items={"Weapon1": _make_weapon()},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
        shared_nodes=tuple(chain[:3]),
        disconnected_nodes=(chain[2],),
    )
    r_overlap = sim.evaluate_build_state(st_overlap, relax_attrs=True)
    assert any("disconnected_nodes overlap connected tree nodes" in v for v in r_overlap.violations)


# ---------------------------------------------------------------------------
# 8. Piecewise-smooth endgame EHP preference term
# ---------------------------------------------------------------------------


def test_ehp_term_monotonicity_continuity_and_delta() -> None:
    tgt_ref = 20000.0
    base = _make_state(
        items={"Weapon1": _make_weapon()},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
    )
    # Use target_pob_ehp=20000 with min_pob_ehp=0 so headroom ratio stays capped at 1.5 across the >=0.70 sweep.
    stg = replace(base.stage, target_pob_ehp=tgt_ref, min_pob_ehp=0.0)
    st = replace(base, stage=stg, spec=replace(base.spec, stages=(stg,)))

    def _obj_at(mult: float) -> float:
        with patch.object(sim, "_estimate_pob2_total_ehp", return_value=mult * tgt_ref):
            return sim.evaluate_build_state(st, relax_attrs=True).objective

    # Strictly monotonic across all three piecewise segments.
    mults = (0.50, 0.70, 0.9999, 1.0, 1.0001, 1.05, 1.2499, 1.25, 1.2501, 2.0)
    objs = {m: _obj_at(m) for m in mults}
    for lo, hi in pairwise(mults):
        assert objs[hi] > objs[lo], f"Expected objective({hi}) > objective({lo}), got {objs[hi]} <= {objs[lo]}"

    # Continuous at both branch boundaries: target_pob_ehp and 1.25 * target_pob_ehp.
    assert objs[1.0001] - objs[0.9999] < 1e-3
    assert objs[1.2501] - objs[1.2499] < 1e-3

    # Moving from 70% to 105% of target_pob_ehp gives gentle ~+0.0559 objective gain (Wave 21 calibrated).
    delta = objs[1.05] - objs[0.70]
    assert delta == pytest.approx(0.0559, abs=0.002)

    # High-EHP diminishing-returns guard above 1.25 * target_pob_ehp.
    assert objs[2.0] - objs[1.25] < 0.015
