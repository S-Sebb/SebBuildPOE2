"""Regression tests for wave-3 gear_synth.py fixes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import StageSpec


def _stage(
    *,
    stage_num: int = 8,
    name: str = "Mid Endgame",
    tier: str = "mid",
    char_lv: int = 85,
    ilvl_cap: int = 82,
) -> StageSpec:
    return StageSpec(
        stage_num=stage_num,
        name=name,
        tier=tier,  # type: ignore[arg-type]
        char_lv=char_lv,
        passive_budget=100,
        asc_pts=6,
        ilvl_cap=ilvl_cap,
        max_support_tier=5,
        allow_lineage=False,
        max_links=5,
        budget_cap_div=50.0,
        require_ele_res_cap=True,
        min_pob_ehp=10000.0,
        max_respec_from_prev=None,
    )


def test_probe_keys_synthesize_full_weapon_armour_jewellery_rares() -> None:
    st = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82)
    probe_weights = {
        "life": 1.0,
        "es": 1.0,
        "evasion": 0.5,
        "armour": 0.5,
        "attack_speed": 1.2,
        "crit_chance_inc": 1.0,
        "crit_multi": 1.2,
        "inc_phys": 1.5,
        "inc_ele": 1.0,
        "inc_attack": 1.0,
        "move_speed": 1.0,
    }
    bases = gs.load_bases_1_0()

    # Weapon: must have both prefixes and suffixes (not 0-affix or suffix-only)
    sword_bases = gs.all_legal_bases_for_slot("Weapon1", st, allowed_weapon_classes=("One Hand Swords",))
    assert sword_bases
    weapon = gs.synthesize_optimal_rare("Weapon1", sword_bases[0], st, probe_weights)
    assert len(weapon.affixes) >= 4
    assert any(a.gen == "P" for a in weapon.affixes)
    assert any(a.gen == "S" for a in weapon.affixes)

    # Body Armour: must have prefixes (flat life / local def) and not be empty
    body_bases = gs.all_legal_bases_for_slot("BodyArmour", st, archetype="ar_es")
    assert body_bases
    body = gs.synthesize_optimal_rare("BodyArmour", body_bases[0], st, probe_weights)
    assert len(body.affixes) >= 3
    assert any(a.gen == "P" for a in body.affixes)

    # Ring (jewellery): must be non-empty and include flat damage/life prefixes
    ring_base = bases["Ruby Ring"]
    ring = gs.synthesize_optimal_rare("Ring1", ring_base, st, probe_weights)
    assert len(ring.affixes) >= 3
    assert any(a.gen == "P" for a in ring.affixes)

    # Boots: move_speed probe key should select inc_ms
    boot_bases = gs.all_legal_bases_for_slot("Boots", st, archetype="ev")
    assert boot_bases
    boots = gs.synthesize_optimal_rare("Boots", boot_bases[0], st, {"move_speed": 5.0, "life": 1.0})
    assert len(boots.affixes) >= 2
    assert any("Movement Speed" in a.text for a in boots.affixes)


def test_effective_weights_no_double_sum_and_all_res_attr_scoring() -> None:
    eff_both = gs._effective_weights({"life": 2.0, "flat_life": 1.5}, {}, "balanced")
    assert eff_both["flat_life"] == pytest.approx(2.0)
    assert eff_both["inc_life"] == pytest.approx(2.0)

    eff_res = gs._effective_weights({"fire_res": 1.0, "cold_res": 2.0, "light_res": 3.0}, {}, "res_attr")
    assert eff_res["fire_res"] == pytest.approx(2.5)
    assert eff_res["cold_res"] == pytest.approx(5.0)
    assert eff_res["light_res"] == pytest.approx(7.5)

    assert gs._score_local_and_global_stats(
        {}, {"all_ele_res": 10.0}, {"fire_res": 1.0, "cold_res": 2.0, "light_res": 3.0}
    ) == pytest.approx(60.0)
    assert gs._score_local_and_global_stats(
        {}, {"all_attrs": 10.0}, {"str": 1.0, "dex": 2.0, "int": 3.0}
    ) == pytest.approx(60.0)
    assert gs._score_local_and_global_stats(
        {}, {"all_attributes": 10.0}, {"str": 1.0, "dex": 2.0, "int": 3.0}
    ) == pytest.approx(60.0)


def test_offhand_bans_2h_and_respects_mainhand_class() -> None:
    st = _stage()
    two_hand = {
        "Two Hand Swords",
        "Two Hand Axes",
        "Two Hand Maces",
        "Quarterstaves",
        "Bows",
        "Crossbows",
        "Staves",
        "Talismans",
    }
    offhands = gs.all_legal_bases_for_slot("Offhand1", st)
    assert offhands
    assert all(b.item_class not in two_hand for b in offhands)

    assert gs.all_legal_bases_for_slot("Offhand1", st, mainhand_class="Two Hand Swords") == []
    assert gs.all_legal_bases_for_slot("Offhand2", st, mainhand_class="Quarterstaves") == []

    bow_offhands = gs.all_legal_bases_for_slot("Offhand1", st, mainhand_class="Bows")
    assert bow_offhands
    assert all(b.item_class == "Quivers" for b in bow_offhands)


def test_act3_respects_char_lv_and_excludes_special_and_ephemeral_bases() -> None:
    act3 = _stage(stage_num=3, name="Act 3", tier="campaign", char_lv=44, ilvl_cap=45)
    for slot in ("Weapon1", "BodyArmour", "Helmets", "Gloves", "Boots", "Rings", "Amulets"):
        bases = gs.all_legal_bases_for_slot(slot, act3)
        assert all(b.req_lv <= 44 for b in bases), f"{slot} returned req_lv > 44"

    ring_names = {b.base_name for b in gs.all_legal_bases_for_slot("Ring1", _stage())}
    for banned in ("Tenebrous Ring", "Penumbra Ring", "Dusk Ring", "Gloam Ring"):
        assert banned not in ring_names

    glove_names = {b.base_name for b in gs.all_legal_bases_for_slot("Gloves", _stage())}
    for banned in ("Fists of Stone", "Runeforged Fists of Stone"):
        assert banned not in glove_names

    weapon_names = {b.base_name for b in gs.all_legal_bases_for_slot("Weapon1", _stage())}
    for banned in ("Energy Blade", "Energy Blade One Handed", "Energy Blade Two Handed"):
        assert banned not in weapon_names


@pytest.mark.parametrize("tier,stage_num", [("early", 7), ("mid", 8), ("late", 9)])
@pytest.mark.parametrize("jewel_name", ["Ruby", "Emerald", "Sapphire"])
def test_jewel_affix_pool_non_empty_in_early_mid_late(tier: str, stage_num: int, jewel_name: str) -> None:
    st = _stage(stage_num=stage_num, name=tier.title(), tier=tier, char_lv=90, ilvl_cap=82)
    bdef = gs.load_bases_1_0()[jewel_name]
    prefs, suffs = gs.all_legal_affixes_for_base("Jewel1", bdef, st)
    assert prefs, f"{jewel_name} prefixes empty in {tier}"
    assert suffs, f"{jewel_name} suffixes empty in {tier}"


def test_foci_never_receive_caster_weapon_augments() -> None:
    st = _stage(stage_num=10, name="Chase", tier="chase", char_lv=98, ilvl_cap=82)
    bases = gs.load_bases_1_0()
    focus_bdef = next(b for b in bases.values() if b.item_class == "Foci")
    focus_item = im.LiteralItem(
        slot="Offhand1",
        rarity="Rare",
        name=f"Test {focus_bdef.base_name}",
        base_name=focus_bdef.base_name,
        ilvl=82,
        quality=20,
    )
    augs = gs.all_legal_augments_for_item("Offhand1", focus_item, st)
    assert augs
    assert all(a["slot_key"] != "caster" for a in augs)
    assert all(a["slot_key"] != "trap" for a in augs)
    assert all("(Caster)" not in a["key"] for a in augs)


def test_shield_subslot_augments_and_zero_def_shield_guard() -> None:
    bases = gs.load_bases_1_0()

    zero_def_shield = im.BaseItemDef(
        base_name="Golden Shield",
        item_class="Shields",
        req_lv=0,
        base_armour=0.0,
        base_evasion=0.0,
        base_es=0.0,
    )
    assert gs.mod_table_for_base("Offhand1", zero_def_shield) is None

    tower = next(
        b
        for b in bases.values()
        if b.item_class == "Shields" and b.base_armour > 0 and b.base_evasion == 0 and b.base_es == 0
    )
    tower_item = im.LiteralItem(
        slot="Offhand1",
        rarity="Rare",
        name=f"Test {tower.base_name}",
        base_name=tower.base_name,
        ilvl=82,
        quality=20,
    )
    allowed = gs._allowed_augment_slot_keys(tower_item)
    assert "tower shield" in allowed
    assert "targe" not in allowed
    assert "crest shield" not in allowed
    assert "trap" not in allowed


def test_base_ms_pen_loaded_from_bases_json() -> None:
    bases_raw = json.loads(Path("data/poe2db_1.0/bases_1.0.json").read_text(encoding="utf-8")).get("bases", {})
    loaded = gs.load_bases_1_0()
    abyssal_raw = bases_raw.get("Abyssal Cuirass")
    if isinstance(abyssal_raw, dict) and abyssal_raw.get("base_ms_pen") is not None:
        assert loaded["Abyssal Cuirass"].base_ms_pen < 0.0
    else:
        assert loaded["Abyssal Cuirass"].base_ms_pen == 0.0
