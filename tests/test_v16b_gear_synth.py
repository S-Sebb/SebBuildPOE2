"""Wave 16b regression tests for special_mods_1.0.json synthesis in gear_synth.py."""

from __future__ import annotations

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import StageSpec


def _stage(
    *,
    stage_num: int = 9,
    name: str = "Late Endgame",
    tier: str = "late",
    char_lv: int = 95,
    ilvl_cap: int = 82,
) -> StageSpec:
    return StageSpec(
        stage_num=stage_num,
        name=name,
        tier=tier,  # type: ignore[arg-type]
        char_lv=char_lv,
        passive_budget=110,
        asc_pts=8,
        ilvl_cap=ilvl_cap,
        max_support_tier=5,
        allow_lineage=False,
        max_links=6,
        budget_cap_div=100.0,
        require_ele_res_cap=True,
        min_pob_ehp=10000.0,
        max_respec_from_prev=None,
    )


def _sample_rare_body(stage: StageSpec) -> im.LiteralItem:
    bases = gs.all_legal_bases_for_slot("BodyArmour", stage, archetype="ar")
    assert bases
    return gs.synthesize_optimal_rare(
        "BodyArmour",
        bases[0],
        stage,
        {"life": 1.0, "armour": 1.0, "fire_res": 1.0, "cold_res": 1.0, "light_res": 1.0},
    )


def test_load_special_mods_1_0_cached() -> None:
    data = gs.load_special_mods_1_0()
    assert isinstance(data, dict)
    for key in ("desecrated_mods", "corrupted_implicits", "essences", "flask_mods", "charm_mods"):
        assert key in data
        assert len(data[key]) > 0


def test_integer_range_midroll_avoids_fractional_half() -> None:
    rendered = gs._render_implicit_midroll("+(5-8) to Strength")
    assert "." not in rendered
    assert rendered == f"+{round((5 + 8) / 2.0)} to Strength"
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    im.parse_mod_line(rendered, False, False, loc, glob)
    assert glob.get("str", 0.0) == float(round((5 + 8) / 2.0))


def test_synthesize_desecrated_upgrade_policy_and_caps() -> None:
    campaign = _stage(stage_num=3, name="Campaign", tier="campaign", char_lv=40, ilvl_cap=40)
    early = _stage(stage_num=6, name="Early Endgame", tier="early", char_lv=70, ilvl_cap=70)
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82)
    chase = _stage(stage_num=10, name="Chase", tier="chase", char_lv=100, ilvl_cap=85)
    weights = {
        "life": 2.0,
        "es": 2.0,
        "fire_res": 1.5,
        "cold_res": 1.5,
        "light_res": 1.5,
        "armour": 1.0,
        "str": 1.5,
        "dex": 1.0,
        "int": 1.0,
        "spirit_res_eff": 2.0,
        "recoup_mana_pct": 1.5,
        "mom_pct": 1.5,
        "crit_chance_taken_red_pct": 1.5,
    }

    body_late = _sample_rare_body(late)
    assert gs.synthesize_desecrated_upgrade("BodyArmour", body_late, campaign, weights) == []
    assert gs.synthesize_desecrated_upgrade("BodyArmour", body_late, early, weights) == []

    for st in (late, chase):
        upgrades = gs.synthesize_desecrated_upgrade("BodyArmour", body_late, st, weights, top_k=3)
        assert upgrades, f"Expected desecrated upgrades for {st.tier}"
        seen_des_texts: set[str] = set()
        for up in upgrades:
            des = [a for a in up.affixes if a.is_desecrated]
            assert len(des) == 1
            p_cnt = sum(1 for a in up.affixes if a.gen == "P")
            s_cnt = sum(1 for a in up.affixes if a.gen == "S")
            assert p_cnt <= 3 and s_cnt <= 3
            assert rp.validate_desecrated_affix_policy(st.tier, up.affixes) == []
            assert des[0].text not in seen_des_texts
            seen_des_texts.add(des[0].text)

        # Applying desecrated upgrade to an already-desecrated item still keeps <= 1 desecrated affix
        re_upgrades = gs.synthesize_desecrated_upgrade("BodyArmour", upgrades[0], st, weights, top_k=3)
        for up in re_upgrades:
            assert sum(1 for a in up.affixes if a.is_desecrated) == 1
            assert rp.validate_desecrated_affix_policy(st.tier, up.affixes) == []


def test_synthesize_essence_upgrade_tier_gating() -> None:
    campaign = _stage(stage_num=3, name="Campaign", tier="campaign", char_lv=40, ilvl_cap=40)
    early = _stage(stage_num=6, name="Early Endgame", tier="early", char_lv=70, ilvl_cap=70)
    chase = _stage(stage_num=10, name="Chase", tier="chase", char_lv=100, ilvl_cap=85)
    weights = {"life": 2.0, "armour": 1.0, "fire_res": 1.5, "cold_res": 1.5, "light_res": 1.5}

    body_early = _sample_rare_body(early)
    body_chase = _sample_rare_body(chase)
    assert gs.synthesize_essence_upgrade("BodyArmour", body_early, campaign, weights) == []

    early_upgrades = gs.synthesize_essence_upgrade("BodyArmour", body_early, early, weights, top_k=3)
    assert early_upgrades
    for up in early_upgrades:
        assert any(a.is_essence for a in up.affixes)
        assert sum(1 for a in up.affixes if a.gen == "P") <= 3
        assert sum(1 for a in up.affixes if a.gen == "S") <= 3

    chase_upgrades = gs.synthesize_essence_upgrade("BodyArmour", body_chase, chase, weights, top_k=3)
    assert chase_upgrades
    for up in chase_upgrades:
        assert any(a.is_essence for a in up.affixes)
        assert sum(1 for a in up.affixes if a.gen == "P") <= 3
        assert sum(1 for a in up.affixes if a.gen == "S") <= 3

    # Non-rare items are skipped
    magic_body = im.LiteralItem(
        slot="BodyArmour",
        rarity="Magic",
        name="Magic Plate",
        base_name=body_chase.base_name,
        ilvl=80,
        quality=20,
    )
    assert gs.synthesize_essence_upgrade("BodyArmour", magic_body, chase, weights) == []


def test_synthesize_corrupted_implicit_upgrade_guards() -> None:
    campaign = _stage(stage_num=3, name="Campaign", tier="campaign", char_lv=40, ilvl_cap=40)
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82)
    weights = {"life": 2.0, "armour": 1.5, "fire_res": 1.5, "cold_res": 1.5, "light_res": 1.5}

    body = _sample_rare_body(late)
    # Campaign is disallowed
    assert gs.synthesize_corrupted_implicit_upgrade("BodyArmour", body, campaign, weights) == []

    # Sanctified items must never be corrupted
    sanctified = gs._clone_item(body)
    sanctified.is_sanctified = True
    assert gs.synthesize_corrupted_implicit_upgrade("BodyArmour", sanctified, late, weights) == []

    # Flasks and Charms must never be corrupted
    life_flasks = gs.synthesize_optimal_flask_or_charm("LifeFlask1", late, {"flask_recovery_rate_inc": 1.0}, top_k=1)
    assert life_flasks
    assert gs.synthesize_corrupted_implicit_upgrade("LifeFlask1", life_flasks[0], late, weights) == []

    charms = gs.synthesize_optimal_flask_or_charm("Charm1", late, {"flask_duration_inc": 1.0}, top_k=1)
    assert charms
    assert gs.synthesize_corrupted_implicit_upgrade("Charm1", charms[0], late, weights) == []

    # Legal late-tier rare body armour gets corrupted implicits
    upgrades = gs.synthesize_corrupted_implicit_upgrade("BodyArmour", body, late, weights, top_k=3)
    assert upgrades
    seen: set[tuple[str, ...]] = set()
    for up in upgrades:
        assert up.is_corrupted is True
        assert up.corrupted is True
        assert len(up.corrupted_implicit_lines) == 1
        assert up.corrupted_implicit_lines not in seen
        seen.add(up.corrupted_implicit_lines)
        assert (
            rp.validate_corruption_policy(
                late.tier,
                gs._lookup_base_def(up.base_name).item_class,  # type: ignore[union-attr]
                up.is_corrupted,
                up.is_sanctified,
                up.corrupted_implicit_lines,
            )
            == []
        )


def test_synthesize_optimal_flask_or_charm() -> None:
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82)
    flask_weights = {"flask_recovery_rate_inc": 2.0, "flask_max_charges_inc": 1.5, "flask_duration_inc": 1.5}

    for slot, expected_cls in (
        ("LifeFlask1", "Life Flasks"),
        ("ManaFlask1", "Mana Flasks"),
        ("Charm1", "Charms"),
    ):
        items = gs.synthesize_optimal_flask_or_charm(slot, late, flask_weights, top_k=4)
        assert items, f"Expected synthesized items for {slot}"
        for it in items:
            assert it.rarity == "Magic"
            assert it.slot == slot
            base_def = gs._lookup_base_def(it.base_name)
            assert base_def is not None and base_def.item_class == expected_cls
            p_cnt = sum(1 for a in it.affixes if a.gen == "P")
            s_cnt = sum(1 for a in it.affixes if a.gen == "S")
            assert p_cnt <= 1 and s_cnt <= 1
            if expected_cls == "Charms":
                assert it.quality == 0
            else:
                assert 0 <= it.quality <= 20
            assert rp.validate_flask_charm_policy(late.tier, expected_cls, it.affixes, quality=it.quality) == []
