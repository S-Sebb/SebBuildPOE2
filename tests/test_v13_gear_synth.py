"""Tests for the universal PoE2 1.0+ rare gear, base, affix, and socketable synthesizer."""

from __future__ import annotations

import copy
from types import SimpleNamespace

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import DEFAULT_STAGES


def _stage(name: str):
    for st in DEFAULT_STAGES:
        if st.name.lower() == name.lower() or st.tier.lower() == name.lower():
            return st
    raise KeyError(name)


def test_load_bases_1_0_and_implicits() -> None:
    bases = gs.load_bases_1_0()
    assert len(bases) >= 1500
    assert "Gold Ring" in bases
    assert "Gold Amulet" in bases
    assert "Prismatic Ring" in bases
    assert "Unset Ring" in bases
    assert bases["Gold Ring"].implicit_effects.get("item_rarity", 0.0) > 0.0
    assert bases["Gold Amulet"].implicit_effects.get("item_rarity", 0.0) > 0.0
    assert bases["Prismatic Ring"].implicit_effects.get("fire_res", 0.0) > 0.0
    assert bases["Prismatic Ring"].implicit_effects.get("cold_res", 0.0) > 0.0
    assert bases["Prismatic Ring"].implicit_effects.get("light_res", 0.0) > 0.0
    assert bases["Unset Ring"].implicit_effects.get("extra_skill_slots", 0.0) >= 1.0


def test_all_legal_bases_for_slot_covers_all_defence_combos_and_weapons() -> None:
    chase = _stage("Chase")

    rings = {b.base_name for b in gs.all_legal_bases_for_slot("Ring1", chase)}
    assert "Gold Ring" in rings
    assert "Prismatic Ring" in rings
    assert "Unset Ring" in rings

    amulets = {b.base_name for b in gs.all_legal_bases_for_slot("Amulet", chase)}
    assert "Gold Amulet" in amulets

    bodies = gs.all_legal_bases_for_slot("BodyArmour1", chase)
    def_combos = set()
    for b in bodies:
        tags = []
        if b.base_armour > 0:
            tags.append("str")
        if b.base_evasion > 0:
            tags.append("dex")
        if b.base_es > 0:
            tags.append("int")
        if tags:
            def_combos.add("_".join(tags))
    assert {"str", "dex", "int", "str_dex", "str_int", "dex_int"}.issubset(def_combos)

    weapons = gs.all_legal_bases_for_slot("Weapon1", chase, allowed_weapon_classes=("Daggers",))
    assert weapons
    assert all(b.item_class == "Daggers" for b in weapons)

    all_weapons = gs.all_legal_bases_for_slot("Weapon1", chase)
    weapon_classes = {b.item_class for b in all_weapons}
    assert {"Two Hand Swords", "One Hand Swords", "Daggers", "Bows", "Quarterstaves"}.issubset(weapon_classes)


def test_mod_table_for_base_maps_all_armour_combos_and_offhands() -> None:
    bases = gs.load_bases_1_0()
    bodies = gs.all_legal_bases_for_slot("BodyArmour1", _stage("Chase"))
    tables = {gs.mod_table_for_base("BodyArmour1", b) for b in bodies}
    assert {
        "Body_Armours_str",
        "Body_Armours_dex",
        "Body_Armours_int",
        "Body_Armours_str_dex",
        "Body_Armours_str_int",
        "Body_Armours_dex_int",
    }.issubset(tables)

    assert gs.mod_table_for_base("Ring1", bases["Gold Ring"]) == "Rings"
    assert gs.mod_table_for_base("Amulet", bases["Gold Amulet"]) == "Amulets"
    assert gs.mod_table_for_base("Belt", bases["Heavy Belt"]) == "Belts"


def test_all_legal_affixes_for_base_item_rarity_and_generic_only() -> None:
    bases = gs.load_bases_1_0()
    gold_ring = bases["Gold Ring"]
    gold_amulet = bases["Gold Amulet"]
    helm = gs.all_legal_bases_for_slot("Helm1", _stage("Chase"), archetype="ar")[0]

    for stage_name in ("Late", "Chase"):
        st = _stage(stage_name)
        for slot, bdef in (("Ring1", gold_ring), ("Amulet", gold_amulet), ("Helm1", helm)):
            prefs, suffs = gs.all_legal_affixes_for_base(slot, bdef, st)
            p_rarity = [a for a in prefs if "item_rarity" in a["parsed_stats"]]
            s_rarity = [a for a in suffs if "item_rarity" in a["parsed_stats"]]
            assert p_rarity, f"Missing Item Rarity prefix on {slot} in {stage_name}"
            assert s_rarity, f"Missing Item Rarity suffix on {slot} in {stage_name}"
            for a in p_rarity + s_rarity:
                assert a["affix_tier"] in (1, 2, 3), f"Unexpected tier {a['affix_tier']} for {a['mod_name']}"
                assert a["parsed_stats"]["item_rarity"] <= 19.0

    # Campaign / Early / Mid must enforce generic-only (zero Item Rarity affixes).
    for stage_name in ("Act 3", "Early", "Mid"):
        st = _stage(stage_name)
        prefs, suffs = gs.all_legal_affixes_for_base("Ring1", gold_ring, st)
        assert not any("item_rarity" in a["parsed_stats"] for a in prefs + suffs)


def test_synthesize_optimal_rare_rarity_dps_and_policy_across_tiers() -> None:
    bases = gs.load_bases_1_0()
    gold_ring = bases["Gold Ring"]

    # Rarity shadow weight cleanly selects both Item Rarity prefix and suffix in Chase.
    chase_ring = gs.synthesize_optimal_rare(
        "Ring1",
        gold_ring,
        _stage("Chase"),
        stat_weights={"flat_life": 0.1},
        constraint_shadows={"item_rarity": 10.0},
        focus_mode="rarity",
    )
    assert chase_ring.computed_global.get("item_rarity", 0.0) >= 35.0
    assert len(chase_ring.affixes) <= 6

    # DPS weights synthesize a high-DPS weapon.
    daggers = gs.all_legal_bases_for_slot("Weapon1", _stage("Chase"), allowed_weapon_classes=("Daggers",))
    dps_wep = gs.synthesize_optimal_rare(
        "Weapon1",
        daggers[0],
        _stage("Chase"),
        stat_weights={"weapon_dps": 1.0, "inc_crit": 0.5, "crit_mult_flat": 0.5},
        focus_mode="dps",
    )
    assert dps_wep.computed_local.get("pdps", 0.0) + dps_wep.computed_local.get("edps", 0.0) > 0.0

    # Policy legality holds across all 5 tier families.
    for stage_name in ("Act 2", "Early", "Mid", "Late", "Chase"):
        st = _stage(stage_name)
        bdef = next(b for b in gs.all_legal_bases_for_slot("Ring1", st))
        max_attr = rp.stage_generic_rare_attr_budget(st.stage_num, st.tier)
        it = gs.synthesize_optimal_rare(
            "Ring1",
            bdef,
            st,
            stat_weights={"flat_life": 1.0, "flat_mana": 0.5, "item_rarity": 1.0},
            max_attr_suffix_points=max_attr,
        )
        assert it.rarity == "Rare"
        assert it.affixes


def test_all_legal_augments_for_item_idols_limit1_and_soulcore_only() -> None:
    chase = _stage("Chase")
    body = gs.all_legal_bases_for_slot("BodyArmour1", chase)[0]
    body_item = im.LiteralItem(
        slot="BodyArmour1", rarity="Rare", name="Test Body", base_name=body.base_name, ilvl=82, quality=20
    )
    body_augs = gs.all_legal_augments_for_item("BodyArmour1", body_item, chase)
    assert any(a["name"] == "Rabbit Idol" and a["limit"] == 1 for a in body_augs)

    # Enforcing Limit: 1 removes Rabbit Idol when already used.
    body_augs_used = gs.all_legal_augments_for_item("BodyArmour1", body_item, chase, used_limit_ids={"Rabbit Idol"})
    assert not any(a["name"] == "Rabbit Idol" for a in body_augs_used)

    helm = gs.all_legal_bases_for_slot("Helm1", chase)[0]
    helm_item = im.LiteralItem(
        slot="Helm1", rarity="Rare", name="Test Helm", base_name=helm.base_name, ilvl=82, quality=20
    )
    helm_augs = gs.all_legal_augments_for_item("Helm1", helm_item, chase)
    assert any(a["name"] == "Legacy of Erian's Cobble" and a["limit"] == 1 for a in helm_augs)

    # Enforcing limit_id removes Legacy of Erian's Cobble when already used.
    helm_augs_used = gs.all_legal_augments_for_item("Helm1", helm_item, chase, used_limit_ids={"AldursLegacyLimit1"})
    assert not any(a["name"] == "Legacy of Erian's Cobble" for a in helm_augs_used)

    # Atziri's Splendour allows SoulCore only.
    atziri = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Atziri's Splendour",
        base_name=body.base_name,
        ilvl=82,
        quality=20,
        unique_lines=["Can only be socketed with Soul Cores"],
    )
    atziri_augs = gs.all_legal_augments_for_item("BodyArmour1", atziri, chase)
    assert atziri_augs
    assert all(a["type"] == "SoulCore" for a in atziri_augs)


def test_optimize_socketables_global_improves_score_and_respects_limit1() -> None:
    chase = _stage("Chase")
    body = gs.all_legal_bases_for_slot("BodyArmour1", chase)[0]
    helm = gs.all_legal_bases_for_slot("Helm1", chase)[0]
    state = SimpleNamespace(
        items={
            "BodyArmour1": im.LiteralItem(
                slot="BodyArmour1",
                rarity="Rare",
                name="Body",
                base_name=body.base_name,
                ilvl=82,
                quality=20,
                augments=["", ""],
            ),
            "Helm1": im.LiteralItem(
                slot="Helm1",
                rarity="Rare",
                name="Helm",
                base_name=helm.base_name,
                ilvl=82,
                quality=20,
                augments=[""],
            ),
        }
    )
    orig_body_augs = copy.deepcopy(state.items["BodyArmour1"].augments)

    def _eval(st):
        score = 0.0
        for it in st.items.values():
            for a in it.augments:
                if a == "Rabbit Idol (Body Armour)":
                    score += 12.0
                elif a == "Legacy of Erian's Cobble (Helmet)":
                    score += 10.0
                elif a:
                    score += 1.0
        return SimpleNamespace(legal=True, violations=(), objective=score)

    new_state, new_res = gs.optimize_socketables_global(
        state,
        chase,
        _eval,
        stat_weights={"item_rarity": 1.0},
        max_rounds=2,
    )
    # Input state must not be mutated.
    assert state.items["BodyArmour1"].augments == orig_body_augs
    # Rabbit Idol placed at most once globally.
    all_augs = [a for it in new_state.items.values() for a in it.augments]
    assert sum(1 for a in all_augs if a.startswith("Rabbit Idol")) == 1
    assert "Rabbit Idol (Body Armour)" in new_state.items["BodyArmour1"].augments
    assert "Legacy of Erian's Cobble (Helmet)" in new_state.items["Helm1"].augments
    assert new_res.objective >= 23.0


def test_polish_rare_affixes_exact_improves_score_without_mutation() -> None:
    chase = _stage("Chase")
    ring_base = gs.load_bases_1_0()["Ring"]
    initial_ring = gs.synthesize_optimal_rare(
        "Ring1",
        ring_base,
        chase,
        stat_weights={"flat_mana": 1.0},
    )
    state = SimpleNamespace(items={"Ring1": initial_ring})
    orig_base = state.items["Ring1"].base_name
    orig_rarity = state.items["Ring1"].computed_global.get("item_rarity", 0.0)

    def _eval(st):
        r = st.items["Ring1"].computed_global.get("item_rarity", 0.0)
        return SimpleNamespace(legal=True, violations=(), objective=float(r))

    new_state, new_res = gs.polish_rare_affixes_exact(
        state,
        chase,
        _eval,
        stat_weights={"item_rarity": 5.0},
        slots=("Ring1",),
        max_cands_per_slot=15,
        max_rounds=2,
    )
    assert state.items["Ring1"].base_name == orig_base
    assert new_res.objective > orig_rarity
    assert new_state.items["Ring1"].base_name == "Gold Ring"
