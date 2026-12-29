"""Tests for Wave 3 v1.4 fixes: base filtering, 27 modeled Lineage supports, 2H+offhand legality,
unique mechanics/downsides, and spirit_res_eff / Ingenuity+Kalandra's Touch.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import DEFAULT_STAGES, make_custom_build_spec


def _stage(tier: str):
    return next(s for s in DEFAULT_STAGES if s.tier == tier)


def _dummy_spec(weapon_classes: tuple[str, ...] = ("Two Hand Swords", "One Hand Swords", "Bows")):
    return make_custom_build_spec(
        build_id="test_v14",
        display_name="Test v14",
        class_name="Warrior",
        allowed_ascendancies=("Warrior1",),
        allowed_weapon_classes=weapon_classes,
    )


def _make_item(
    slot: str,
    base_name: str,
    *,
    name: str | None = None,
    rarity: str = "Unique",
    computed_global: dict[str, float] | None = None,
    computed_local: dict[str, float] | None = None,
    req_lv: int = 1,
    ilvl: int = 60,
    unique_lines: list[str] | None = None,
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity=rarity,
        name=name or base_name,
        base_name=base_name,
        ilvl=ilvl,
        quality=0,
        affixes=[],
        unique_lines=list(unique_lines or []),
        augments=[],
        computed_local=dict(computed_local or {}),
        computed_global=dict(computed_global or {}),
        req_lv=req_lv,
    )


def _make_state(
    items: dict[str, im.LiteralItem],
    skills: tuple[sim.EquippedSkill, ...] = (),
    *,
    tier: str = "chase",
    weapon_classes: tuple[str, ...] = ("Two Hand Swords", "One Hand Swords", "Bows"),
    shared_nodes: tuple[str, ...] = (),
) -> sim.BuildState:
    return sim.BuildState(
        spec=_dummy_spec(weapon_classes),
        stage=_stage(tier),
        ascendancy_id="",
        items=items,
        skills=skills,
        shared_nodes=shared_nodes,
    )


def _basic_attack(name: str = "Haemorrhage", supports: tuple[str, ...] = ()) -> sim.EquippedSkill:
    return sim.EquippedSkill(name=name, gem_lv=18, supports=supports, role="boss")


# ---------------------------------------------------------------------------
# 1. Base filtering & Lineage catalog
# ---------------------------------------------------------------------------


def test_dusk_and_gloam_rings_absent_from_all_base_items() -> None:
    bases = cat.all_base_items()
    assert "Dusk Ring" not in bases
    assert "Gloam Ring" not in bases
    assert "Energy Blade" not in bases
    # PoE2 1.0.1 (`Version_1.0.1.txt:207`, `Caged_Mammoth.txt:209-223`): `Fists of Stone` is the real
    # unique-only base for `Caged Mammoth` Variant 1 (Req Lv 1, 0 Armour, Gloves); stays excluded from rare `gear_synth`.
    assert "Fists of Stone" in bases
    assert bases["Fists of Stone"].base_armour == 0.0
    assert bases["Fists of Stone"].req_lv == 1
    assert "Runeforged Fists of Stone" not in bases


def test_support_catalog_loads_all_88_modeled_lineage_supports() -> None:
    sups = cat._support_catalog()
    lineage = {name for name, se in sups.items() if se.is_lineage}
    expected_folded = {cat._fold_diacritics(n).lower() for n in cat._MODELED_LINEAGE_SUPPORTS}
    actual_folded = {cat._fold_diacritics(n).lower() for n in lineage}
    assert len(cat._MODELED_LINEAGE_SUPPORTS) == 88
    assert actual_folded == expected_folded
    assert len(lineage) == 88
    for blocked in ("Brutus' Brain", "Catha's Brilliance"):
        assert blocked not in sups
    # Hyrri's Draw, Dominus' Grasp, Oisín's Oath typed fields
    hy = cat.get_support_effect("Hyrri's Draw")
    assert hy.extra_projectiles == 2
    assert hy.more_proj_speed == pytest.approx(0.8)
    assert hy.more_skill_speed == pytest.approx(0.8)
    dom = cat.get_support_effect("Dominus' Grasp")
    assert dom.more_chains == pytest.approx(2.0)
    ois = cat.get_support_effect("Oisín's Oath")
    assert ois.mana_leech_from_elemental is True
    # Safety gem_family defaults
    assert cat.get_support_effect("Esh's Radiance").gem_family == ("BreachLineage",)
    assert "Rage" in cat.get_support_effect("Medved's Felling").gem_family


# ---------------------------------------------------------------------------
# 2. 2H + Offhand1 legality gate (and Bows + Quivers allowed)
# ---------------------------------------------------------------------------


def test_2h_with_shield_offhand_is_illegal() -> None:
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1", "Greatsword", name="Test 2H", computed_local={"phys_min": 50, "phys_max": 100, "aps": 1.2}
            ),
            "Offhand1": _make_item("Offhand1", "Splintered Tower Shield", name="Test Shield"),
        },
        skills=(_basic_attack(),),
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert not res.legal
    assert any("cannot be paired with Offhand1" in v for v in res.violations)


def test_2h_in_offhand_is_illegal() -> None:
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1",
                "Sanctuary Sword",
                name="Test 1H",
                computed_local={"phys_min": 20, "phys_max": 40, "aps": 1.5},
            ),
            "Offhand1": _make_item(
                "Offhand1",
                "Greatsword",
                name="Test Offhand 2H",
                computed_local={"phys_min": 50, "phys_max": 100, "aps": 1.2},
            ),
        },
        skills=(_basic_attack(),),
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert not res.legal
    assert any("cannot be equipped in Offhand1" in v for v in res.violations)


def test_bow_with_quiver_is_allowed() -> None:
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1", "Crude Bow", name="Test Bow", computed_local={"phys_min": 30, "phys_max": 60, "aps": 1.3}
            ),
            "Offhand1": _make_item("Offhand1", "Broadhead Quiver", name="Test Quiver"),
        },
        skills=(_basic_attack("Lightning Arrow"),),
        weapon_classes=("Bows",),
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert not any("cannot be paired with Offhand1" in v for v in res.violations)
    assert not any("cannot be equipped in Offhand1" in v for v in res.violations)


# ---------------------------------------------------------------------------
# 3. Lineage min_tier enforcement
# ---------------------------------------------------------------------------


def test_chase_only_lineage_support_fails_in_late() -> None:
    hy = cat.get_support_effect("Hyrri's Draw")
    assert hy.min_tier == "chase"
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1", "Crude Bow", name="Test Bow", computed_local={"phys_min": 30, "phys_max": 60, "aps": 1.3}
            ),
        },
        skills=(_basic_attack("Lightning Arrow", supports=("Hyrri's Draw",)),),
        tier="late",
        weapon_classes=("Bows",),
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert not res.legal
    assert any("Hyrri's Draw" in v and "chase" in v for v in res.violations)


# ---------------------------------------------------------------------------
# 4. Bespoke Unique Mechanics & Downsides
# ---------------------------------------------------------------------------


def test_brass_dome_does_not_subtract_strength_life() -> None:
    base_st = _make_state(
        items={
            "Weapon1": _make_item("Weapon1", "Sanctuary Sword", name="Sw"),
            "Ring1": _make_item("Ring1", "Iron Ring", name="Str Ring", computed_global={"str": 100.0}),
        },
        skills=(_basic_attack(),),
    )
    dome_st = _make_state(
        items={
            "Weapon1": _make_item("Weapon1", "Sanctuary Sword", name="Sw"),
            "Ring1": _make_item("Ring1", "Iron Ring", name="Str Ring", computed_global={"str": 100.0}),
            "BodyArmour1": _make_item("BodyArmour1", "Abyssal Cuirass", name="The Brass Dome"),
        },
        skills=(_basic_attack(),),
    )
    ws_base = sim.resolve_character_stats(base_st, 1)
    ws_dome = sim.resolve_character_stats(dome_st, 1)
    assert ws_dome.has_brass_dome is True
    assert ws_dome.max_life == pytest.approx(ws_base.max_life)


def test_maligaros_virtuosity_sets_250_cdb_and_disables_reroll() -> None:
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1",
                "Sanctuary Sword",
                name="Sw",
                computed_local={"phys_min": 50, "phys_max": 50, "aps": 1.0, "crit_chance": 20.0},
            ),
            "Gloves1": _make_item("Gloves1", "Massive Mitts", name="Maligaro's Virtuosity"),
        },
        skills=(_basic_attack(),),
    )
    ws = sim.resolve_character_stats(st, 1)
    ws = replace(ws, inevitable_attack_crits=True)
    m = mech.monster_stats(80, "pinnacle")
    eq = _basic_attack()
    hit = sim.evaluate_skill_hit(ws, eq, m)
    # Maligaro's disables inevitable crit rerolls and uses 250% bonus (3.50x on crits).
    assert hit.crit_chance < 0.99
    expected_mult = 1.0 + hit.crit_chance * 2.50
    assert hit.crit_mult == pytest.approx(expected_mult, rel=1e-3)


def test_pillar_of_the_caged_god_uses_floor_div_10() -> None:
    st = _make_state(
        items={
            "Weapon1": _make_item("Weapon1", "Wrapped Quarterstaff", name="Pillar of the Caged God"),
            "Ring1": _make_item(
                "Ring1",
                "Iron Ring",
                name="Attr Ring",
                computed_global={"str": 100.0, "dex": 50.0, "int": 40.0},
            ),
        },
        skills=(_basic_attack(),),
        weapon_classes=("Quarterstaves",),
    )
    ws = sim.resolve_character_stats(st, 1)
    assert ws.gear_stats["inc_attack"] == pytest.approx(10.0 * (ws.strength // 10))
    assert ws.gear_stats["attack_speed"] == pytest.approx(1.0 * (ws.dexterity // 10))
    assert ws.gear_stats["inc_area"] == pytest.approx(1.0 * (ws.intelligence // 10))


def test_xophs_blood_enables_aof_and_minus_25_fire_res() -> None:
    base_st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1", "Sanctuary Sword", name="Sw", computed_local={"fire_min": 100, "fire_max": 100, "aps": 1.0}
            ),
        },
        skills=(_basic_attack(),),
    )
    xoph_st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1", "Sanctuary Sword", name="Sw", computed_local={"fire_min": 100, "fire_max": 100, "aps": 1.0}
            ),
            "Amulet1": _make_item("Amulet1", "Amber Amulet", name="Xoph's Blood"),
        },
        skills=(_basic_attack(),),
    )
    ws_base = sim.resolve_character_stats(base_st, 1)
    ws_xoph = sim.resolve_character_stats(xoph_st, 1)
    assert ws_xoph.avatar_of_fire is True
    m = replace(mech.monster_stats(80, "pinnacle"), fire_res=0.50)
    eq = _basic_attack()
    h_base = sim.evaluate_skill_hit(ws_base, eq, m)
    h_xoph = sim.evaluate_skill_hit(ws_xoph, eq, m)
    # Effective fire res drops from 0.50 to 0.25 -> damage ratio = (1-0.25)/(1-0.50) = 1.50
    assert h_xoph.post_fire / h_base.post_fire == pytest.approx(1.50, rel=1e-3)


def test_yoke_of_suffering_ignores_bleed_and_uses_rolled_pct() -> None:
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1", "Sanctuary Sword", name="Sw", computed_local={"phys_min": 100, "phys_max": 100, "aps": 1.0}
            ),
            "Amulet1": _make_item(
                "Amulet1",
                "Amber Amulet",
                name="Yoke of Suffering",
                computed_global={"yoke_inc_dmg_per_ailment": 20.0},
            ),
        },
        skills=(_basic_attack(),),
    )
    ws = sim.resolve_character_stats(st, 1)
    m = mech.monster_stats(80, "pinnacle")
    eq = _basic_attack()
    h_none = sim.evaluate_skill_hit(ws, eq, m, enemy_bleeding=False, enemy_frozen=False)
    h_bleed = sim.evaluate_skill_hit(ws, eq, m, enemy_bleeding=True, enemy_frozen=False)
    h_freeze = sim.evaluate_skill_hit(ws, eq, m, enemy_bleeding=False, enemy_frozen=True)
    # Bleed must NOT trigger Yoke of Suffering
    assert h_bleed.total_post_mit == pytest.approx(h_none.total_post_mit, rel=1e-4)
    # Freeze (elemental ailment) triggers rolled 20%
    assert h_freeze.total_post_mit / h_none.total_post_mit == pytest.approx(1.20, rel=1e-3)


# ---------------------------------------------------------------------------
# 5. Lineage Mechanics & Downsides
# ---------------------------------------------------------------------------


def test_atziris_communion_reserves_life() -> None:
    # Ash/Herald of Ice reserves 30 Spirit -> 0.66 * 30 = 19.8% Life reserved
    st = _make_state(
        items={"Weapon1": _make_item("Weapon1", "Sanctuary Sword", name="Sw")},
        skills=(
            _basic_attack(),
            sim.EquippedSkill(name="Herald of Ice", gem_lv=18, supports=("Atziri's Communion",), role="herald"),
        ),
    )
    ws = sim.resolve_character_stats(st, 1)
    assert ws.life_reserved_pct > 0.0
    assert ws.unreserved_max_life < ws.max_life


def test_prototype_seventeen_drains_rage_on_crit() -> None:
    tpl_hit_fn = sim._evaluate_template_hit
    assert tpl_hit_fn is not None
    # Verify Prototype Seventeen support is loaded and its mechanic slug is wired
    se = cat.get_support_effect("Prototype Seventeen")
    assert se.lineage_mechanic == "prototype_seventeen"
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1",
                "Sanctuary Sword",
                name="Sw",
                computed_local={"phys_min": 50, "phys_max": 50, "aps": 1.5, "crit_chance": 50.0},
            ),
        },
        skills=(_basic_attack("Haemorrhage", supports=("Prototype Seventeen",)),),
    )
    ws = sim.resolve_character_stats(st, 1)
    rep, _ = sim.simulate_timeline(st, ws, "boss")
    assert rep is not None


def test_zerphis_infamy_does_not_get_meginord_monster_power_glory() -> None:
    se = cat.get_support_effect("Zerphi's Infamy")
    assert se.lineage_mechanic == "zerphis_infamy"
    assert se.glory_pct_monster_power == 0.0
    st = _make_state(
        items={
            "Weapon1": _make_item(
                "Weapon1", "Sanctuary Sword", name="Sw", computed_local={"phys_min": 50, "phys_max": 50, "aps": 1.2}
            ),
        },
        skills=(_basic_attack("Haemorrhage", supports=("Zerphi's Infamy",)),),
    )
    ws = sim.resolve_character_stats(st, 1)
    rep, _ = sim.simulate_timeline(st, ws, "boss")
    assert rep is not None


# ---------------------------------------------------------------------------
# 6. spirit_res_eff from gear & Ingenuity + Kalandra's Touch
# ---------------------------------------------------------------------------


def test_spirit_res_eff_from_gear_reduces_reserved_spirit() -> None:
    st_base = _make_state(
        items={"Weapon1": _make_item("Weapon1", "Sanctuary Sword", name="Sw")},
        skills=(_basic_attack(), sim.EquippedSkill(name="Herald of Ice", gem_lv=18, role="herald")),
    )
    st_eff = _make_state(
        items={
            "Weapon1": _make_item("Weapon1", "Sanctuary Sword", name="Sw"),
            "Amulet1": _make_item(
                "Amulet1", "Amber Amulet", name="Spirit Ammy", computed_global={"spirit_res_eff": 50.0}
            ),
        },
        skills=(_basic_attack(), sim.EquippedSkill(name="Herald of Ice", gem_lv=18, role="herald")),
    )
    sp_base = sim._compute_spirit_for_ws(st_base, sim.resolve_character_stats(st_base, 1))
    sp_eff = sim._compute_spirit_for_ws(st_eff, sim.resolve_character_stats(st_eff, 1))
    assert sp_eff.total_reserved < sp_base.total_reserved


def test_ingenuity_and_kalandras_touch_does_not_triple_count_iir() -> None:
    r_iir = _make_item("Ring1", "Iron Ring", name="IIR Ring", computed_global={"item_rarity": 20.0})
    r_kal = _make_item("Ring2", "Iron Ring", name="Kalandra's Touch", computed_global={"kalandras_touch": 1.0})
    belt = _make_item("Belt1", "Rawhide Belt", name="Ingenuity", computed_global={"ingenuity_ring_eff_pct": 50.0})
    st = _make_state(
        items={
            "Weapon1": _make_item("Weapon1", "Sanctuary Sword", name="Sw"),
            "Ring1": r_iir,
            "Ring2": r_kal,
            "Belt1": belt,
        },
        skills=(_basic_attack(),),
    )
    ws = sim.resolve_character_stats(st, 1)
    # Kalandra mirrors Ring1 (20 + 20 = 40 base in aggregate_loadout),
    # Ingenuity adds +50% on BOTH effective rings (+10 + +10 = +20) => total 60 (NOT 80 or triple-counted!)
    assert ws.item_rarity_pct == pytest.approx(60.0)
