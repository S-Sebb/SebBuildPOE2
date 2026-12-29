"""Wave 3 tests: full PoE2 1.0+ base catalog, Lineage supports, bespoke uniques, and Equipment Item Rarity."""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec


def _minimal_spec() -> BuildSpec:
    return BuildSpec(
        build_id="test_v13_spec",
        display_name="Test V13",
        class_name="Mercenary",
        tree_root=psb.CLASS_START_NODE["Mercenary"],
        allowed_ascendancies=(),
        allowed_weapon_classes=("Two Hand Swords", "One Hand Swords", "Quarterstaves"),
        dual_wield_allowed=True,
        default_armour_archetypes=("ar",),
        locale="en",
        results_path=_P.REPO_ROOT / "scratch" / "test_v13.json",
        build_dir=_P.REPO_ROOT / "scratch",
    )


def _stage(tier: str, *, min_item_rarity: float | None = None, allow_lineage: bool = True) -> StageSpec:
    if min_item_rarity is None:
        min_item_rarity = 30.0 if tier == "late" else (100.0 if tier == "chase" else 0.0)
    return StageSpec(
        stage_num=9 if tier == "late" else (10 if tier == "chase" else 7),
        name=tier.capitalize(),
        tier=tier,  # type: ignore[arg-type]
        char_lv=90 if tier in ("late", "chase") else 70,
        passive_budget=115,
        asc_pts=8,
        ilvl_cap=82 if tier in ("late", "chase") else 75,
        max_support_tier=5,
        allow_lineage=allow_lineage,
        max_links=6,
        budget_cap_div=None,
        require_ele_res_cap=False,
        min_pob_ehp=0.0,
        max_respec_from_prev=None,
        min_item_rarity=min_item_rarity,
    )


def _custom_item(
    slot: str,
    base_name: str,
    name: str,
    *,
    rarity: str = "Rare",
    computed_global: dict[str, float] | None = None,
    computed_local: dict[str, float] | None = None,
    unique_lines: tuple[str, ...] = (),
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity=rarity,
        name=name,
        base_name=base_name,
        ilvl=80,
        req_lv=65,
        quality=0,
        unique_lines=unique_lines,
        computed_local=dict(computed_local or {}),
        computed_global=dict(computed_global or {}),
    )


def _base_weapon(slot: str = "Weapon1") -> im.LiteralItem:
    return _custom_item(
        slot,
        "Greatsword",
        "Test Blade",
        computed_local={"phys_min": 80.0, "phys_max": 120.0, "aps": 1.4, "crit": 6.0},
    )


def _make_state(
    stage: StageSpec,
    *,
    items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] | None = None,
) -> sim.BuildState:
    gear = dict(items or {"Weapon1": _base_weapon("Weapon1"), "Weapon2": _base_weapon("Weapon2")})
    if "Weapon1" not in gear:
        gear["Weapon1"] = _base_weapon("Weapon1")
    if "Weapon2" not in gear:
        gear["Weapon2"] = _base_weapon("Weapon2")
    sk = skills if skills is not None else (sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, role="boss"),)
    return sim.BuildState(spec=_minimal_spec(), stage=stage, items=gear, skills=sk)


def test_all_base_items_loads_gold_bases_and_never_mutates_im_bases() -> None:
    im_keys_before = set(im.BASES.keys())
    bases = cat.all_base_items()
    assert len(bases) >= 1790
    assert "Gold Ring" in bases
    assert "Gold Amulet" in bases
    assert bases["Gold Ring"].implicit_effects.get("item_rarity", 0.0) == pytest.approx(10.5)
    assert bases["Gold Amulet"].implicit_effects.get("item_rarity", 0.0) == pytest.approx(16.0)
    # Explicit local overrides preserved
    assert bases["Prismatic Ring"].req_lv == 35
    assert bases["Amethyst Ring"].req_lv == 20
    assert bases["Unset Ring"].implicit_effects.get("extra_skill_slots") == pytest.approx(1.0)
    # Global `im.BASES` is NEVER mutated
    assert set(im.BASES.keys()) == im_keys_before
    assert "Gold Ring" not in im.BASES or im.BASES["Gold Ring"] is not bases["Gold Ring"]


def test_support_catalog_loads_modeled_lineage_and_excludes_unmodeled() -> None:
    raw = json.loads((_P.POE2DB_DIR / "lineage_supports_1.0.json").read_text(encoding="utf-8"))
    sups = raw["lineage_supports"]
    catalog = cat._support_catalog()

    for expected in (
        "Dialla's Desire",
        "Rigwald's Ferocity",
        "Medved's Felling",
        "Uul-Netol's Embrace",
        "Vorana's Siege",
        "Uruk's Smelting",
        "Atziri's Communion",
    ):
        assert expected in catalog
        assert catalog[expected].is_lineage is True
        assert catalog[expected].limit_global is True
    # PR 2: all 88 obtainable Lineage supports are now modeled (only the 2 unobtainable stay excluded).
    assert "Uhtred's Rite" in catalog
    assert "Ahn's Citadel" in catalog
    assert "Breachlord's Rift" in catalog

    # Excluded / unmodeled must NOT be registered
    assert "Brutus' Brain" not in catalog
    assert "Catha's Brilliance" not in catalog
    for name, entry in sups.items():
        if entry.get("classification") == "fail_closed_unmodeled":
            assert name not in catalog, f"fail_closed_unmodeled support leaked: {name}"

    # Diacritic-normalized lookups work
    assert cat.get_support_effect("Morrigan's Insight").name == "Mórrigan's Insight"
    assert cat.get_support_effect("Oisin's Oath").name == "Oisín's Oath"
    assert cat.get_support_effect("Uruk's Smelting").more_armour_break == pytest.approx(1.70)


def test_equipment_item_rarity_floor_late_and_chase() -> None:
    late = _stage("late")
    st_fail = _make_state(
        late,
        items={
            "Ring1": _custom_item("Ring1", "Gold Ring", "Test Gold Ring", computed_global={"item_rarity": 20.0}),
        },
    )
    res_fail = sim.evaluate_build_state(st_fail)
    assert res_fail.equip_item_rarity_pct == pytest.approx(20.0)
    assert any("Equipment Item Rarity 20% < Late floor 30%" in v for v in res_fail.violations)

    st_pass = _make_state(
        late,
        items={
            "Ring1": _custom_item("Ring1", "Gold Ring", "Test Gold Ring", computed_global={"item_rarity": 20.0}),
            "Amulet1": _custom_item("Amulet1", "Gold Amulet", "Rabbit Idol", computed_global={"item_rarity": 12.0}),
        },
    )
    res_pass = sim.evaluate_build_state(st_pass)
    assert res_pass.equip_item_rarity_pct == pytest.approx(32.0)
    assert not any("Equipment Item Rarity" in v for v in res_pass.violations)

    chase = _stage("chase")
    st_c_fail = _make_state(
        chase,
        items={
            "BodyArmour1": _custom_item(
                "BodyArmour1", "Full Plate", "Morior Invictus", rarity="Unique", computed_global={"item_rarity": 90.0}
            ),
        },
    )
    res_c_fail = sim.evaluate_build_state(st_c_fail)
    assert res_c_fail.equip_item_rarity_pct == pytest.approx(90.0)
    assert any("Equipment Item Rarity 90% < Chase floor 100%" in v for v in res_c_fail.violations)

    st_c_pass = _make_state(
        chase,
        items={
            "BodyArmour1": _custom_item(
                "BodyArmour1",
                "Full Plate",
                "Morior Invictus Chase",
                rarity="Unique",
                computed_global={"item_rarity": 100.0},
            ),
        },
    )
    res_c_pass = sim.evaluate_build_state(st_c_pass)
    assert res_c_pass.equip_item_rarity_pct == pytest.approx(100.0)
    assert not any("Equipment Item Rarity" in v for v in res_c_pass.violations)


def test_bespoke_unique_mechanics() -> None:
    chase = _stage("chase")
    # 1. Morior Invictus 5-socket rarity + Ingenuity ring scaling
    st_ing = _make_state(
        chase,
        items={
            "Ring1": _custom_item("Ring1", "Gold Ring", "Gold Ring 1", computed_global={"item_rarity": 20.0}),
            "Belt1": _custom_item(
                "Belt1", "Rawhide Belt", "Ingenuity", rarity="Unique", computed_global={"ingenuity_ring_eff_pct": 50.0}
            ),
            "BodyArmour1": _custom_item(
                "BodyArmour1", "Full Plate", "Morior Invictus", rarity="Unique", computed_global={"item_rarity": 60.0}
            ),
        },
    )
    ws1_ing = sim.resolve_character_stats(st_ing, 1)
    assert ws1_ing.item_rarity_pct == pytest.approx(90.0)

    # 2. Loreweave max res override
    st_lw = _make_state(
        chase,
        items={
            "BodyArmour1": _custom_item(
                "BodyArmour1", "Full Plate", "Loreweave", rarity="Unique", computed_global={"loreweave_max_res": 78.0}
            ),
        },
    )
    ws1_lw = sim.resolve_character_stats(st_lw, 1)
    assert ws1_lw.max_fire_res == pytest.approx(78.0)
    assert ws1_lw.max_cold_res == pytest.approx(78.0)
    assert ws1_lw.max_light_res == pytest.approx(78.0)

    # 3. Kaom's Heart forces 0 Spirit
    st_kh = _make_state(
        chase,
        items={
            "BodyArmour1": _custom_item(
                "BodyArmour1", "Full Plate", "Kaom's Heart", rarity="Unique", computed_global={"no_spirit": 1.0}
            ),
        },
    )
    ws1_kh = sim.resolve_character_stats(st_kh, 1)
    sp_kh = sim._compute_spirit_for_ws(st_kh, ws1_kh)
    assert sp_kh.total_capacity == pytest.approx(0.0)

    # 4. Ghostwrithe converts 35% Life -> ES
    st_base = _make_state(chase)
    ws1_base = sim.resolve_character_stats(st_base, 1)
    st_gw = _make_state(
        chase,
        items={
            "BodyArmour1": _custom_item(
                "BodyArmour1",
                "Full Plate",
                "Ghostwrithe",
                rarity="Unique",
                computed_global={"life_to_es_conv_pct": 35.0},
            ),
        },
    )
    ws1_gw = sim.resolve_character_stats(st_gw, 1)
    assert ws1_gw.max_es > ws1_base.max_es
    assert ws1_gw.max_life < ws1_base.max_life

    # 5. HOWA Int/Dex scaling
    st_howa = _make_state(
        chase,
        items={
            "Gloves1": _custom_item(
                "Gloves1",
                "Suede Bracers",
                "Hand of Wisdom and Action",
                rarity="Unique",
                computed_global={"int": 200.0, "dex": 100.0},
            ),
        },
    )
    ws1_howa = sim.resolve_character_stats(st_howa, 1)
    assert ws1_howa.has_howa is True
    assert ws1_howa.gear_stats.get("attack_speed", 0.0) >= 5.0
    hit_howa = sim.evaluate_skill_hit(ws1_howa, st_howa.skills[0], mech.monster_stats(82, "standard_boss"))
    assert hit_howa.pre_light > 0.0

    # 6. Atziri's Splendour splits 50% Mana Cost into Life Cost for Corrupted Gems only
    st_atz = _make_state(
        chase,
        items={
            "BodyArmour1": _custom_item("BodyArmour1", "Full Plate", "Atziri's Splendour", rarity="Unique"),
        },
        skills=(sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, role="boss", corrupted=True),),
    )
    ws1_atz = sim.resolve_character_stats(st_atz, 1)
    assert ws1_atz.corrupted_mana_to_life_pct == pytest.approx(50.0)
    hit_atz = sim.evaluate_skill_hit(ws1_atz, st_atz.skills[0], mech.monster_stats(82, "standard_boss"))
    assert hit_atz.life_cost > 0.0
    assert hit_atz.mana_cost == pytest.approx(hit_atz.life_cost)
    hit_atz_uncorr = sim.evaluate_skill_hit(
        ws1_atz,
        sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, role="boss"),
        mech.monster_stats(82, "standard_boss"),
    )
    assert hit_atz_uncorr.life_cost == 0.0


def test_lineage_support_mechanics() -> None:
    chase = _stage("chase")
    mon = mech.monster_stats(82, "standard_boss")

    eq_plain = sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, role="boss")
    st_plain = _make_state(chase, skills=(eq_plain,))
    ws1 = sim.resolve_character_stats(st_plain, 1)
    ws2 = sim.resolve_character_stats(st_plain, 2)
    h_plain = sim.evaluate_skill_hit(ws2, eq_plain, mon, context="boss")

    # Dialla's Desire: +1 gem lv, 0.90 cost & reservation mult
    eq_dialla = sim.EquippedSkill("Cyclone", supports=("Dialla's Desire",), gem_lv=20, quality=20, role="boss")
    assert sim._effective_gem_lv(eq_dialla, cat.load_skill_spec("Cyclone"), ws2) == 21
    h_dialla = sim.evaluate_skill_hit(ws2, eq_dialla, mon, context="boss")
    assert h_dialla.mana_cost < h_plain.mana_cost

    # Rigwald's Ferocity: WS1 faster/lower dmg vs WS2 slower/higher dmg
    eq_rig = sim.EquippedSkill("Cyclone", supports=("Rigwald's Ferocity",), gem_lv=20, quality=20, role="boss")
    h_rig1 = sim.evaluate_skill_hit(ws1, eq_rig, mon, context="boss")
    h_rig2 = sim.evaluate_skill_hit(ws2, eq_rig, mon, context="boss")
    assert h_rig2.total_post_mit > h_rig1.total_post_mit
    assert h_rig1.attack_time_s < h_rig2.attack_time_s

    # Vorana's Siege: 1.25x isolated boss dmg
    eq_vor = sim.EquippedSkill("Cyclone", supports=("Vorana's Siege",), gem_lv=20, quality=20, role="boss")
    h_vor_boss = sim.evaluate_skill_hit(ws2, eq_vor, mon, context="boss")
    assert h_vor_boss.total_post_mit == pytest.approx(h_plain.total_post_mit * 1.25, rel=1e-3)

    # Uul-Netol's Embrace: 40% Phys -> Extra Chaos
    eq_uul = sim.EquippedSkill("Cyclone", supports=("Uul-Netol's Embrace",), gem_lv=20, quality=20, role="boss")
    h_uul = sim.evaluate_skill_hit(ws2, eq_uul, mon, context="boss")
    assert h_uul.pre_chaos > h_plain.pre_chaos

    # Uruk's Smelting: progressive +5% phys taken per armour break (up to +20%) when enemy armour is broken
    eq_uruk = sim.EquippedSkill("Cyclone", supports=("Uruk's Smelting",), gem_lv=20, quality=20, role="boss")
    h_plain_ab = sim.evaluate_skill_hit(ws2, eq_plain, mon, context="boss", enemy_armour_broken=True)
    h_uruk_ab = sim.evaluate_skill_hit(ws2, eq_uruk, mon, context="boss", enemy_armour_broken=True, uruk_breaks=4)
    assert h_uruk_ab.post_phys > h_plain_ab.post_phys

    # Atziri's Communion: converts persistent Spirit reservation to 0 Spirit reserved
    eq_hb = sim.EquippedSkill("Herald of Ice", supports=("Atziri's Communion",), gem_lv=20, quality=20, role="herald")
    st_ac = _make_state(chase, skills=(eq_plain, eq_hb))
    sp_ac = sim._compute_spirit_for_ws(st_ac, ws1)
    assert sp_ac.total_reserved == pytest.approx(0.0)
