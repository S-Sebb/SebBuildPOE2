"""Wave v19 regression tests for simulator and catalog fixes (opt-fix-1)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec


def _make_state(
    *,
    items: dict[str, im.LiteralItem] | None = None,
    skills: tuple[sim.EquippedSkill, ...] = (),
    jewels: dict[str, je.Jewel] | None = None,
    class_name: str = "Warrior",
    ascendancy_id: str = "Warrior1",
    asc_nodes: tuple[str, ...] = (),
    shared_nodes: tuple[str, ...] = (),
    ws1_nodes: tuple[str, ...] = (),
    ws2_nodes: tuple[str, ...] = (),
    ws3_nodes: tuple[str, ...] = (),
    disconnected_nodes: tuple[str, ...] = (),
    weapon_classes: tuple[str, ...] = ("Two Hand Swords", "One Hand Swords", "Bows"),
    char_lv: int = 90,
    act_num: int | None = None,
    stage_num: int = 9,
    tier: str = "late",
    require_ele_res_cap: bool = False,
    min_item_rarity: float = 0.0,
    min_pob_ehp: float = 0.0,
    target_pob_ehp: float = 0.0,
    passive_budget: int = 120,
) -> sim.BuildState:
    stage = StageSpec(
        stage_num=stage_num,
        name="Endgame" if act_num is None else f"Act {act_num}",
        tier=tier,
        char_lv=char_lv,
        passive_budget=passive_budget,
        asc_pts=8,
        ilvl_cap=84,
        max_support_tier=5,
        allow_lineage=True,
        max_links=6,
        budget_cap_div=None,
        require_ele_res_cap=require_ele_res_cap,
        min_pob_ehp=min_pob_ehp,
        target_pob_ehp=target_pob_ehp,
        min_item_rarity=min_item_rarity,
        max_respec_from_prev=None,
    )
    spec = BuildSpec(
        build_id="v19-test",
        display_name="V19 Test",
        class_name=class_name,
        tree_root=psb.CLASS_START_NODE[class_name],
        allowed_ascendancies=(ascendancy_id,),
        allowed_weapon_classes=weapon_classes,
        dual_wield_allowed=True,
        default_armour_archetypes=("str",),
        locale="en",
        results_path=Path("/tmp/v19_test_results.json"),
        build_dir=Path("/tmp/v19_test_build"),
        stages=(stage,),
    )
    return sim.BuildState(
        spec=spec,
        stage=stage,
        ascendancy_id=ascendancy_id,
        asc_nodes=asc_nodes,
        shared_nodes=shared_nodes,
        ws1_nodes=ws1_nodes,
        ws2_nodes=ws2_nodes,
        ws3_nodes=ws3_nodes,
        disconnected_nodes=disconnected_nodes,
        jewels=jewels or {},
        items=items or {},
        skills=skills,
    )


def _make_weapon(
    name: str = "Test Blade",
    *,
    base_cls: str = "Two Hand Swords",
    slot: str = "Weapon1",
    quality: int = 20,
    computed_global: dict[str, float] | None = None,
) -> im.LiteralItem:
    b = next(v for v in cat.all_base_items().values() if v.item_class == base_cls)
    it = im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=name,
        base_name=b.base_name,
        ilvl=82,
        quality=quality,
    )
    cat.finalize_unified_item(it)
    if computed_global:
        it.computed_global = {**it.computed_global, **computed_global}
    return it


def _sample_body_affix(
    mod_name: str, *, gen: str = "S", is_desecrated: bool = False, affix_tier: int = 1
) -> im.ValidatedAffix:
    tbl = im.load_mod_table("Body_Armours_dex_int")
    row = tbl[mod_name]
    raw_str = str(row["str"])
    rngs = rp.parse_rare_mod_ranges(raw_str)
    vals = tuple(float(lo) for lo, _ in rngs)
    text = f"+{int(vals[0])} to Dexterity"
    return im.ValidatedAffix(
        table="Body_Armours_dex_int",
        mod_name=mod_name,
        gen=gen,
        level=int(row["Level"]),
        families=tuple(row.get("ModFamilyList", ())),
        values=vals,
        text=text,
        affix_tier=affix_tier,
        is_desecrated=is_desecrated,
    )


# ---------------------------------------------------------------------------
# 1. catalog.finalize_unified_item local augment routing
# ---------------------------------------------------------------------------


def test_finalize_unified_item_routes_local_augment_flats_and_weapon_stats() -> None:
    base = im.BASES["Assassin Garb"]
    it_cat = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Foundations Garb",
        base_name=base.base_name,
        ilvl=82,
        quality=20,
        augments=("Rune of Foundations",),
    )
    it_im = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Foundations Garb",
        base_name=base.base_name,
        ilvl=82,
        quality=20,
        augments=("Rune of Foundations",),
    )
    cat.finalize_unified_item(it_cat)
    im.finalize_item(it_im)

    for k in ("armour", "evasion", "es"):
        assert it_cat.computed_local[k] == pytest.approx(it_im.computed_local[k])
    for leaked in ("local_ar_flat", "local_ev_flat", "local_es_flat"):
        assert leaked not in it_cat.computed_global
    assert it_cat.computed_local["armour"] == pytest.approx(30.0 * 1.2)
    assert it_cat.computed_local["evasion"] == pytest.approx((base.base_evasion + 30.0) * 1.2)
    assert it_cat.computed_local["es"] == pytest.approx((base.base_es + 10.0) * 1.2)

    # Synthetic weapon augment verifying local_aps_pct, local_crit_flat, local_crit_pct routing.
    w_base = next(v for v in cat.all_base_items().values() if v.item_class == "One Hand Swords")
    fake_aug = im.AugmentDef(
        name="Synthetic Weapon Rune",
        slot_type="weapon",
        text="",
        effects={"local_aps_pct": 10.0, "local_crit_flat": 1.0, "local_crit_pct": 20.0},
        aug_type="Rune",
    )
    w_cat = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Synth Sword",
        base_name=w_base.base_name,
        ilvl=82,
        quality=20,
        augments=("Synthetic Weapon Rune",),
    )
    with patch.object(im, "_resolve_augment", return_value=fake_aug):
        cat.finalize_unified_item(w_cat)
    assert w_cat.computed_local["aps"] == pytest.approx(round(w_base.base_aps * 1.10, 3))
    assert w_cat.computed_local["crit_chance"] == pytest.approx(round((w_base.base_crit + 1.0) * 1.20, 2))
    for leaked in ("local_aps_pct", "local_crit_flat", "local_crit_pct"):
        assert leaked not in w_cat.computed_global


# ---------------------------------------------------------------------------
# 2. _cached_rare_policy_errors special_affix_indices & stage_num parity
# ---------------------------------------------------------------------------


def test_cached_rare_policy_errors_handles_desecrated_and_stage_num() -> None:
    sim._cached_rare_policy_errors.cache_clear()
    lines = ("+60 to maximum Life", "+30% to Fire Resistance", "+5 to Dexterity")
    tiers = (2, 2, 1)

    errs_natural = sim._cached_rare_policy_errors("late", "BodyArmour1", "Test", lines, tiers, 3, ())
    assert any("T1" in e for e in errs_natural)

    errs_desecrated = sim._cached_rare_policy_errors("late", "BodyArmour1", "Test", lines, tiers, 3, (), (2,), 9)
    assert errs_desecrated == ()

    # Same base args with stage_num=1 (Act 1: generic attrs disallowed) vs stage_num=9 (Late: allowed).
    attr_line = ("+5 to Dexterity",)
    errs_act1 = sim._cached_rare_policy_errors("campaign", "BodyArmour1", "Test", attr_line, (8,), 1, (), (), 1)
    errs_late = sim._cached_rare_policy_errors("late", "BodyArmour1", "Test", attr_line, (8,), 1, (), (), 9)
    assert len(errs_act1) > 0
    assert errs_late == ()


def test_evaluate_build_state_late_desecrated_rare_not_penalized_as_t1() -> None:
    sim._cached_rare_policy_errors.cache_clear()
    aff1 = _sample_body_affix("of the Lynx", gen="S", is_desecrated=True, affix_tier=1)
    body = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Late Desecrated Garb",
        base_name="Assassin Garb",
        ilvl=82,
        quality=20,
        affixes=[aff1],
    )
    cat.finalize_unified_item(body)
    st = _make_state(
        items={"Weapon1": _make_weapon(), "BodyArmour1": body},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
        tier="late",
        stage_num=9,
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert not any("T1 affixes exceeds" in v for v in res.violations), res.violations


# ---------------------------------------------------------------------------
# 3. Desecrated & corruption policy checks in evaluate_build_state (Rare)
# ---------------------------------------------------------------------------


def test_evaluate_build_state_enforces_desecrated_and_corruption_policy_on_rares() -> None:
    aff_d1 = _sample_body_affix("of the Lynx", gen="S", is_desecrated=True, affix_tier=1)
    aff_d2 = _sample_body_affix("of the Fox", gen="S", is_desecrated=True, affix_tier=1)
    body_mid_des = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Mid Desecrated",
        base_name="Assassin Garb",
        ilvl=70,
        quality=20,
        affixes=[aff_d1],
    )
    st_mid = _make_state(
        items={"Weapon1": _make_weapon(), "BodyArmour1": body_mid_des},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
        tier="mid",
        stage_num=8,
    )
    r_mid = sim.evaluate_build_state(st_mid, relax_attrs=True)
    assert any("Desecrated affixes are disallowed in mid" in v for v in r_mid.violations)

    body_two_des = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Double Desecrated",
        base_name="Assassin Garb",
        ilvl=82,
        quality=20,
        affixes=[aff_d1, aff_d2],
    )
    st_two = _make_state(
        items={"Weapon1": _make_weapon(), "BodyArmour1": body_two_des},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
        tier="late",
        stage_num=9,
    )
    r_two = sim.evaluate_build_state(st_two, relax_attrs=True)
    assert any("maximum is 1 per rare item" in v for v in r_two.violations)

    body_bad_corr = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Implicit No Corrupt",
        base_name="Assassin Garb",
        ilvl=82,
        quality=20,
        corrupted_implicit_lines=["+10% to Fire Resistance"],
        is_corrupted=False,
    )
    st_corr = _make_state(
        items={"Weapon1": _make_weapon(), "BodyArmour1": body_bad_corr},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
        tier="late",
        stage_num=9,
    )
    r_corr = sim.evaluate_build_state(st_corr, relax_attrs=True)
    assert any("is_corrupted=False" in v for v in r_corr.violations)


# ---------------------------------------------------------------------------
# 4. _item_cache_sig includes affix text/level/gen/families & anoint_name
# ---------------------------------------------------------------------------


def test_item_cache_sig_includes_affix_metadata_and_anoint_name() -> None:
    weap = _make_weapon()
    base_aff = im.ValidatedAffix(
        table="Base",
        mod_name="TestMod",
        gen="P",
        level=10,
        families=("FamA",),
        values=(5.0,),
        text="+5 Test",
        affix_tier=2,
    )
    it0 = im.LiteralItem(**{**weap.__dict__, "affixes": [base_aff], "anoint_name": "Alpha"})
    sig0 = sim._item_cache_sig(it0)

    for diff in (
        {"text": "+6 Test"},
        {"level": 20},
        {"gen": "S"},
        {"families": ("FamB",)},
    ):
        aff_x = replace(base_aff, **diff)
        it_x = im.LiteralItem(**{**weap.__dict__, "affixes": [aff_x], "anoint_name": "Alpha"})
        assert sim._item_cache_sig(it_x) != sig0, f"sig collided on {diff}"

    it_anoint = im.LiteralItem(**{**weap.__dict__, "affixes": [base_aff], "anoint_name": "Beta"})
    assert sim._item_cache_sig(it_anoint) != sig0


# ---------------------------------------------------------------------------
# 5. mag_pen gradient raised from 0.02 to 0.12 (ehp_term untouched)
# ---------------------------------------------------------------------------


def test_mag_pen_res_deficit_gradient_raised() -> None:
    import math

    def _eval_with_res(extra_res: float) -> float:
        w = _make_weapon(computed_global={"fire_res": extra_res, "cold_res": 200.0, "light_res": 200.0})
        st = _make_state(
            items={"Weapon1": w},
            skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
            require_ele_res_cap=True,
            tier="late",
        )
        return sim.evaluate_build_state(st, relax_attrs=True).objective

    # Both below 75% net res so violation count is unchanged; delta isolates mag_pen + tiny res effects.
    # Old coeff 0.02 gave 0.02 * (log1p(60) - log1p(10)) ~= 0.034; new coeff 0.12 gives ~= 0.205.
    r_low = _eval_with_res(60.0)
    r_hi = _eval_with_res(110.0)
    expected_min = 0.10 * (math.log1p(60.0) - math.log1p(10.0))
    assert (r_hi - r_low) > expected_min


# ---------------------------------------------------------------------------
# 6. equip_iir WS3 scope matches active skill presence
# ---------------------------------------------------------------------------


def test_equip_iir_includes_ws3_only_with_enabled_active_skill() -> None:
    w1 = _make_weapon("W1", slot="Weapon1", computed_global={"item_rarity": 50.0})
    w2 = _make_weapon("W2", slot="Weapon2", computed_global={"item_rarity": 50.0})
    w3 = _make_weapon("W3", slot="Weapon3", computed_global={"item_rarity": 0.0})

    st_inactive_ws3 = _make_state(
        items={"Weapon1": w1, "Weapon2": w2, "Weapon3": w3},
        skills=(
            sim.EquippedSkill(
                name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss", weapon_sets=frozenset({1, 2})
            ),
        ),
        min_item_rarity=30.0,
        tier="late",
    )
    r_inactive = sim.evaluate_build_state(st_inactive_ws3, relax_attrs=True)
    assert not any("Item Rarity" in v for v in r_inactive.violations)

    st_active_ws3 = _make_state(
        items={"Weapon1": w1, "Weapon2": w2, "Weapon3": w3},
        skills=(
            sim.EquippedSkill(
                name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss", weapon_sets=frozenset({1, 2, 3})
            ),
        ),
        min_item_rarity=30.0,
        tier="late",
    )
    r_active = sim.evaluate_build_state(st_active_ws3, relax_attrs=True)
    assert any("Item Rarity" in v for v in r_active.violations)


# ---------------------------------------------------------------------------
# 7. TimeLost/AtD passes unlocked_nodes
# ---------------------------------------------------------------------------


def test_time_lost_and_atd_pass_unlocked_nodes() -> None:
    # Tree socket 344 has unlockConstraint node 40511 (requires ascendancy='Druid1' and asc_node '5571').
    tl = je.TimeLostJewel(
        base_type="Sapphire",
        radius_tier="large",
        socket_nid="344",
        small_grants=(),
        notable_grants=(),
    )
    atd = je.AgainstTheDarknessJewel(socket_nid="344", mods=())
    st = _make_state(
        class_name="Druid",
        ascendancy_id="Druid1",
        asc_nodes=("5571",),
        shared_nodes=("344", "40511"),
        jewels={"344": tl},
    )
    profile = sim._build_archetype_profile(st.spec, st.skills)
    with patch.object(je, "evaluate_time_lost_effects", wraps=je.evaluate_time_lost_effects) as spy_tl:
        sim._aggregate_ws_tree_stats(st, ["344", "40511"], profile)
        assert spy_tl.called
        unlocked = set(spy_tl.call_args.kwargs["unlocked_nodes"])
        assert "5571" in unlocked

    st_atd = replace(st, jewels={"344": atd})
    with patch.object(je, "evaluate_against_the_darkness", wraps=je.evaluate_against_the_darkness) as spy_atd:
        sim._aggregate_ws_tree_stats(st_atd, ["344", "40511"], profile)
        assert spy_atd.called
        unlocked = set(spy_atd.call_args.kwargs["unlocked_nodes"])
        assert "5571" in unlocked


# ---------------------------------------------------------------------------
# 8. disconnected_nodes geometry validation via jewel_engine
# ---------------------------------------------------------------------------


def test_disconnected_nodes_geometry_validated() -> None:
    fn = je.FromNothingJewel(keystone_name="Avatar of Fire", socket_nid="344")
    # Valid: socket 344 allocated, node 526 inside Avatar of Fire small radius.
    st_ok = _make_state(shared_nodes=("344",), disconnected_nodes=("526",), jewels={"344": fn})
    v_ok: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_ok, v_ok)
    assert not any("not unlocked" in v or "socket" in v.lower() or "chaining" in v for v in v_ok), v_ok

    # Invalid: node 4 outside Avatar of Fire small radius.
    st_bad = _make_state(shared_nodes=("344",), disconnected_nodes=("4",), jewels={"344": fn})
    v_bad: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_bad, v_bad)
    assert any("not unlocked" in v for v in v_bad), v_bad

    # Invalid: socket 344 not allocated.
    st_unalloc = _make_state(shared_nodes=(), disconnected_nodes=("526",), jewels={"344": fn})
    v_unalloc: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_unalloc, v_unalloc)
    assert any("not allocated" in v for v in v_unalloc), v_unalloc

    # Invalid: Megalomaniac alone does NOT unlock disconnected_nodes.
    mega = je.MegalomaniacJewel(notables=("Pure Power",), socket_nid="344")
    st_mega = _make_state(shared_nodes=("344",), disconnected_nodes=("526",), jewels={"344": mega})
    v_mega: list[str] = []
    sim._validate_tree_ascendancy_and_disconnected(st_mega, v_mega)
    assert any("not unlocked" in v for v in v_mega), v_mega


# ---------------------------------------------------------------------------
# 9. _estimate_pob2_total_ehp uses un-buffed ev_base (Wind Dancer parity)
# ---------------------------------------------------------------------------


def test_estimate_pob2_total_ehp_excludes_wind_dancer_mult() -> None:
    body = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="EV Garb",
        base_name="Assassin Garb",
        ilvl=82,
        quality=20,
        computed_local={"evasion": 1500.0, "es": 200.0},
    )
    st_no_wd = _make_state(
        items={"Weapon1": _make_weapon(), "BodyArmour1": body},
        skills=(sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),),
    )
    st_wd = replace(
        st_no_wd,
        skills=(
            sim.EquippedSkill(name="Cyclone", supports=(), gem_lv=20, quality=0, role="boss"),
            sim.EquippedSkill(name="Wind Dancer", supports=(), gem_lv=20, quality=0, role="spirit"),
        ),
    )
    r_no = sim.evaluate_build_state(st_no_wd, relax_attrs=True)
    r_wd = sim.evaluate_build_state(st_wd, relax_attrs=True)

    assert r_wd.wind_dancer_ev_mult > 1.0
    assert r_wd.defense_ws1.evade_chance > r_no.defense_ws1.evade_chance
    assert r_wd.pob_ehp_est == pytest.approx(r_no.pob_ehp_est, rel=1e-6)


def test_armour_base_implicits_no_unstatted_header_leak_and_backup_plan_zhtw() -> None:
    for leaked_base in ("Embroidered Boots", "Grand Visage", "Grand Manchettes", "Grand Cuisses"):
        b = cat.get_base_def(leaked_base)
        assert b.implicit_lines == (), f"{leaked_base} leaked {b.implicit_lines!r}"
    # Real armour implicits must remain intact.
    assert "Intimidate" in " ".join(cat.get_base_def("Conqueror Plate").implicit_lines)
    assert "Can roll Ring Modifiers" in cat.get_base_def("Grasping Mail").implicit_lines
    assert "Ignore all" in " ".join(cat.get_base_def("Exquisite Vest").implicit_lines)

    import json
    from pathlib import Path

    d = json.loads(Path("data/poe2db_1.0/zh_tw_dictionary_1.0.json").read_text(encoding="utf-8"))
    assert d["notables"]["Backup Plan"] == "備案"
