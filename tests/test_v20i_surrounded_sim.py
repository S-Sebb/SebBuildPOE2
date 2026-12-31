"""Tests for Wave v20i-2: Defy I/II, Constricting Command (-4), and Surrounded mechanics."""

from __future__ import annotations

import dataclasses

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified import uniques_engine as ue
from sebbuild_poe2.unified.specs import MAA_SWORD_SPEC, StageSpec


def _stage(tier: str) -> StageSpec:
    for st in MAA_SWORD_SPEC.stages:
        if st.tier == tier:
            return st
    raise KeyError(tier)


def _constricting_command(fewer: int, *, slot: str = "Helm1", extra_lines: tuple[str, ...] = ()) -> im.LiteralItem:
    bdef = cat.all_base_items()["Viper Cap"]
    it = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Constricting Command",
        base_name="Viper Cap",
        ilvl=80,
        quality=20,
        unique_lines=[
            "+100 to maximum Life",
            "+12 to all Attributes",
            "10 Life Regeneration per second",
            f"Require {fewer} fewer enemies to be Surrounded",
            *extra_lines,
        ],
    )
    cat.finalize_unified_item(it, base_def=bdef, req_lv_override=38)
    return it


def _base_weapon_and_items(
    helm: im.LiteralItem | None = None, *, extra_sword_lines: tuple[str, ...] = ()
) -> dict[str, im.LiteralItem]:
    bases = cat.all_base_items()
    sword_bdef = bases["Sanctuary Sword"]
    sword = im.LiteralItem(
        slot="Weapon1",
        rarity="Rare",
        name="Test Blade",
        base_name="Sanctuary Sword",
        ilvl=80,
        quality=20,
        unique_lines=[
            "Adds 40 to 160 Physical Damage",
            "Adds 20 to 100 Fire Damage",
            "Adds 10 to 90 Cold Damage",
            "Adds 5 to 140 Lightning Damage",
            "Adds 15 to 75 Chaos Damage",
            *extra_sword_lines,
        ],
    )
    cat.finalize_unified_item(sword, base_def=sword_bdef, req_lv_override=65)
    body_bdef = bases["Abyssal Cuirass"]
    body = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Rare",
        name="Test Plate",
        base_name="Abyssal Cuirass",
        ilvl=80,
        quality=20,
        unique_lines=["+100 to Armour", "+100 to maximum Life"],
    )
    cat.finalize_unified_item(body, base_def=body_bdef, req_lv_override=65)
    boots_bdef = bases["Cinched Boots"]
    boots = im.LiteralItem(
        slot="Boots1",
        rarity="Rare",
        name="Test Boots",
        base_name="Cinched Boots",
        ilvl=80,
        quality=20,
        unique_lines=["+100 to Evasion Rating", "30% increased Movement Speed"],
    )
    cat.finalize_unified_item(boots, base_def=boots_bdef, req_lv_override=65)
    items: dict[str, im.LiteralItem] = {
        "Weapon1": sword,
        "BodyArmour1": body,
        "Boots1": boots,
    }
    if helm is not None:
        items["Helm1"] = helm
    return items


def _build_state(
    *,
    tier: str = "chase",
    helm: im.LiteralItem | None = None,
    shared_nodes: tuple[str, ...] = (),
    skills: tuple[sim.EquippedSkill, ...] | None = None,
    asc_choices: dict[str, object] | None = None,
    items: dict[str, im.LiteralItem] | None = None,
) -> sim.BuildState:
    return sim.BuildState(
        spec=MAA_SWORD_SPEC,
        stage=_stage(tier),
        shared_nodes=shared_nodes,
        asc_choices=dict(asc_choices or {}),
        items=items if items is not None else _base_weapon_and_items(helm),
        skills=skills if skills is not None else (sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, role="boss"),),
    )


def test_defy_supports_catalog_metadata() -> None:
    d1 = cat.get_support_effect("Defy I")
    d2 = cat.get_support_effect("Defy II")

    assert d1.tier == 2
    assert d1.req_lv == 16
    assert d1.cost_mult == pytest.approx(1.0)
    assert d1.gem_family == ("Defy",)
    assert d1.lucky_hits_while_surrounded is True
    assert d1.usable_without_mana_while_surrounded is False

    assert d2.tier == 5
    assert d2.req_lv == 55
    assert d2.cost_mult == pytest.approx(1.0)
    assert d2.gem_family == ("Defy",)
    assert d2.lucky_hits_while_surrounded is True
    assert d2.usable_without_mana_while_surrounded is True


def test_constricting_command_synthesis_and_policy() -> None:
    assert "Constricting Command" in ue.MODELED_BESPOKE_UNIQUES
    assert "Constricting Command" in ue._FLAGSHIP_COMBO_UNIQUES
    assert "Constricting Command" in sim._LEGACY_SIM_HANDLED_UNIQUES

    late_stage = _stage("late")
    late_vars = ue.synthesize_unique_variants(
        "Constricting Command", "Helm1", late_stage, {"life": 1.0, "surrounded_fewer_enemies": 10.0}
    )
    late_by_id = {m["variant_id"]: (it, p, m) for it, p, m in late_vars}
    assert "constricting_command_base" in late_by_id
    assert "constricting_command_4fewer" in late_by_id
    assert "constricting_command_cult_4fewer" not in late_by_id

    base_it, base_p, _base_m = late_by_id["constricting_command_base"]
    f4_it, f4_p, f4_m = late_by_id["constricting_command_4fewer"]
    assert base_it.computed_global["surrounded_fewer_enemies"] == pytest.approx(3.0)
    assert f4_it.computed_global["surrounded_fewer_enemies"] == pytest.approx(4.0)
    assert f4_p == pytest.approx(max(base_p * 5.0, 2.5))
    assert f4_p <= 20.0
    assert (
        rp.validate_unique_variant_policy(
            "late",
            name="Constricting Command",
            price_div=f4_p,
            sensitivity=f4_m["sensitivity"],
            roll_positions=(f4_m["roll_pos"],),
        )
        == []
    )

    # Budget filter drops -4 breakpoint when remaining_budget_div < price_4fewer
    tight = ue.synthesize_unique_variants(
        "Constricting Command",
        "Helm1",
        late_stage,
        {"life": 1.0},
        remaining_budget_div=1.0,
    )
    tight_ids = {m["variant_id"] for _it, _p, m in tight}
    assert "constricting_command_base" in tight_ids
    assert "constricting_command_4fewer" not in tight_ids

    chase_stage = _stage("chase")
    chase_vars = ue.synthesize_unique_variants(
        "Constricting Command", "Helm1", chase_stage, {"life": 1.0, "inc_atk_while_surrounded": 1.0}
    )
    chase_by_id = {m["variant_id"]: (it, p, m) for it, p, m in chase_vars}
    assert {
        "constricting_command_base",
        "constricting_command_4fewer",
        "constricting_command_cult_4fewer",
        "constricting_command_4fewer_corrupt_spirit",
        "constricting_command_4fewer_corrupt_max_cold",
    }.issubset(chase_by_id)

    cult_it, cult_p, cult_m = chase_by_id["constricting_command_cult_4fewer"]
    assert cult_m["is_cultivated"] is True
    assert cult_it.computed_global["surrounded_fewer_enemies"] == pytest.approx(4.0)
    assert cult_it.computed_global["inc_attack_dmg_surrounded"] == pytest.approx(24.0)
    assert cult_p == pytest.approx(12.0)

    sp_it, sp_p, _sp_m = chase_by_id["constricting_command_4fewer_corrupt_spirit"]
    mc_it, mc_p, _mc_m = chase_by_id["constricting_command_4fewer_corrupt_max_cold"]
    assert sp_it.computed_global["surrounded_fewer_enemies"] == pytest.approx(4.0)
    assert sp_it.computed_global["spirit"] == pytest.approx(24.0)
    assert mc_it.computed_global["surrounded_fewer_enemies"] == pytest.approx(4.0)
    assert mc_it.computed_global["max_cold_res"] == pytest.approx(2.0)
    assert sp_p == pytest.approx(chase_by_id["constricting_command_4fewer"][1] + 2.0)
    assert mc_p == pytest.approx(chase_by_id["constricting_command_4fewer"][1] + 1.5)

    for _it, p, m in chase_by_id.values():
        assert (
            rp.validate_unique_variant_policy(
                "chase",
                name="Constricting Command",
                price_div=p,
                sensitivity=m["sensitivity"],
                is_cultivated=m["is_cultivated"],
                roll_positions=(m["roll_pos"],),
            )
            == []
        )
        if m.get("corrupted_implicit_lines"):
            assert rp.validate_corruption_policy("chase", "Helmets", True, False, m["corrupted_implicit_lines"]) == []


def test_surrounded_threshold_floor_and_boss_activation() -> None:
    st_none = _build_state(helm=None)
    st_3 = _build_state(helm=_constricting_command(3))
    st_4 = _build_state(helm=_constricting_command(4))
    st_6 = _build_state(helm=_constricting_command(6))

    ws_none = sim.resolve_character_stats(st_none, 2)
    ws_3 = sim.resolve_character_stats(st_3, 2)
    ws_4 = sim.resolve_character_stats(st_4, 2)
    ws_6 = sim.resolve_character_stats(st_6, 2)

    assert ws_none.surrounded_min_enemies == 5
    assert ws_none.surrounded_boss_active is False
    assert ws_3.surrounded_min_enemies == 2
    assert ws_3.surrounded_boss_active is False
    assert ws_4.surrounded_min_enemies == 1
    assert ws_4.surrounded_boss_active is True
    assert ws_6.surrounded_min_enemies == 1
    assert ws_6.surrounded_boss_active is True


def test_defy_i_lucky_hits_all_types_and_no_double_lucky_phys() -> None:
    st = _build_state(helm=_constricting_command(4))
    ws = sim.resolve_character_stats(st, 2)
    monster = mech.monster_stats(82, "pinnacle")
    eq_plain = sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, supports=())
    eq_defy1 = sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, supports=("Defy I",))

    # Compare plain hit vs Defy I while NOT surrounded -> identical
    h_plain_ns = sim.evaluate_skill_hit(ws, eq_plain, monster, context="boss", surrounded=False)
    h_defy_ns = sim.evaluate_skill_hit(ws, eq_defy1, monster, context="boss", surrounded=False)
    assert h_defy_ns.total_post_mit == pytest.approx(h_plain_ns.total_post_mit, rel=1e-9)
    assert h_defy_ns.lucky_phys_applied is False

    # While surrounded, ALL 5 hit damage types strictly increase (min != max on test blade)
    h_defy_s = sim.evaluate_skill_hit(ws, eq_defy1, monster, context="boss", surrounded=True)
    assert h_defy_s.lucky_phys_applied is True
    assert h_defy_s.pre_phys > h_plain_ns.pre_phys
    assert h_defy_s.pre_fire > h_plain_ns.pre_fire
    assert h_defy_s.pre_cold > h_plain_ns.pre_cold
    assert h_defy_s.pre_light > h_plain_ns.pre_light
    assert h_defy_s.pre_chaos > h_plain_ns.pre_chaos

    # No double-Lucky on Phys when stats.phys_hits_lucky is already True!
    ws_pl = dataclasses.replace(ws, phys_hits_lucky=True)
    h_pl_only = sim.evaluate_skill_hit(ws_pl, eq_plain, monster, context="boss", surrounded=True)
    h_pl_defy = sim.evaluate_skill_hit(ws_pl, eq_defy1, monster, context="boss", surrounded=True)
    assert h_pl_defy.pre_phys == pytest.approx(h_pl_only.pre_phys, rel=1e-9)
    # Ele/Chaos still get Lucky from Defy I
    assert h_pl_defy.pre_fire > h_pl_only.pre_fire
    assert h_pl_defy.pre_cold > h_pl_only.pre_cold
    assert h_pl_defy.pre_light > h_pl_only.pre_light
    assert h_pl_defy.pre_chaos > h_pl_only.pre_chaos


def test_defy_ii_zero_mana_stall_on_boss_only_with_4fewer() -> None:
    # Use a high-mana-cost attack + Rapid Attacks II so mana drains completely without Defy II / -4
    skills = (
        sim.EquippedSkill(
            "Cyclone",
            gem_lv=20,
            quality=20,
            supports=("Defy II", "Rapid Attacks II", "Heft", "Elemental Armament II"),
            role="boss",
        ),
    )
    st_3 = _build_state(helm=_constricting_command(3), skills=skills)
    st_4 = _build_state(helm=_constricting_command(4), skills=skills)
    ws_3 = sim.resolve_character_stats(st_3, 2)
    ws_4 = sim.resolve_character_stats(st_4, 2)
    # Force tiny mana pool & regen so without waiver it undeniably goes OOM
    ws_3_low = dataclasses.replace(ws_3, max_mana=40.0, mana_regen_s=1.0, mana_leech_pct=0.0)
    ws_4_low = dataclasses.replace(ws_4, max_mana=40.0, mana_regen_s=1.0, mana_leech_pct=0.0)

    rep_3, _ = sim.simulate_timeline(st_3, ws_3_low, "boss")
    rep_4, _ = sim.simulate_timeline(st_4, ws_4_low, "boss")

    assert rep_3.mana_waived_while_surrounded is False
    assert rep_3.mana_ok is False
    assert rep_3.mana_report is not None
    assert rep_3.mana_report.oom_events > 0
    assert rep_3.mana_report.total_drain_deficit > 0.0

    assert rep_4.mana_waived_while_surrounded is True
    assert rep_4.mana_ok is True
    assert rep_4.mana_report is not None
    assert rep_4.mana_report.oom_events == 0
    assert rep_4.mana_report.total_drain_deficit == pytest.approx(0.0)
    assert rep_4.mana_report.min_pct_exact >= 0.0

    # Blood Magic / Lifetap life cost must NOT be waived by Defy II
    skills_lt = (sim.EquippedSkill("Cyclone", gem_lv=20, quality=20, supports=("Defy II", "Lifetap"), role="boss"),)
    st_lt = _build_state(helm=_constricting_command(4), skills=skills_lt)
    ws_lt = sim.resolve_character_stats(st_lt, 2)
    rep_lt, hit_lt = sim.simulate_timeline(st_lt, ws_lt, "boss")
    assert hit_lt is not None and hit_lt.life_cost > 0.0 and hit_lt.mana_cost == pytest.approx(0.0)
    assert rep_lt.self_life_report is not None and rep_lt.self_life_report.total_spent > 0.0


def test_surrounded_passive_nodes_and_lead_the_crusade_double_dip() -> None:
    # Frantic Fighter (59208), Thrill of Battle (25711), Tactical Retreat (17825),
    # In the Thick of It (35028), Armour/Evasion (7049, 22556, 45585), Favourable Odds (19546)
    surr_nodes = ("59208", "25711", "17825", "35028", "7049", "22556", "45585", "19546")
    st_3 = _build_state(helm=_constricting_command(3), shared_nodes=surr_nodes)
    st_4 = _build_state(helm=_constricting_command(4), shared_nodes=surr_nodes)
    ws_3 = sim.resolve_character_stats(st_3, 2)
    ws_4 = sim.resolve_character_stats(st_4, 2)

    # Stats gated on surrounded_boss_active
    assert ws_4.armour > ws_3.armour
    assert ws_4.evasion_base > ws_3.evasion_base
    # Tactical Retreat: +10% MS inside ms_inc bucket (Boots give 30% inc -> 1.30 -> 1.40)
    assert ws_4.move_speed_pct > ws_3.move_speed_pct
    assert (1.0 + ws_4.move_speed_pct / 100.0) - (1.0 + ws_3.move_speed_pct / 100.0) == pytest.approx(
        0.10 * (1.0 + ws_3.loadout.gear_ms_pen / 100.0), rel=1e-5
    )
    # In the Thick of It: +2.5% max Life regen/s
    assert ws_4.life_regen_pct_s == pytest.approx(ws_3.life_regen_pct_s + 2.5, rel=1e-6)
    assert ws_4.life_regen_s > ws_3.life_regen_s

    # Favourable Odds: +10% Deflection Rating while Surrounded (when ev_to_deflect > 0)
    ws_3_d = dataclasses.replace(ws_3, tree_stats={**ws_3.tree_stats, "ev_to_deflect": 100.0})
    ws_4_d = dataclasses.replace(ws_4, tree_stats={**ws_4.tree_stats, "ev_to_deflect": 100.0})
    d_3 = sim._compute_defense_for_ws(st_3, ws_3_d)
    d_4 = sim._compute_defense_for_ws(st_4, ws_4_d)
    assert d_4.deflection_rating > d_3.deflection_rating * 1.10

    # Frantic Fighter (+100% atk dmg, -30% acc) & Thrill of Battle (+20% AS) on boss hit
    monster = mech.monster_stats(82, "pinnacle")
    eq = sim.EquippedSkill("Cyclone", gem_lv=20, quality=20)
    h_3 = sim.evaluate_skill_hit(ws_3, eq, monster, context="boss", surrounded=False)
    h_4 = sim.evaluate_skill_hit(ws_4, eq, monster, context="boss", surrounded=True)
    assert h_4.attack_time_s < h_3.attack_time_s
    assert h_4.pre_phys > h_3.pre_phys
    assert h_4.hit_chance < h_3.hit_chance

    # Lead the Crusade (52121) double-dip with -4
    # Variant 48839 ("boss"): 15% more boss dmg always; 15% less dmg taken (1/0.85 EHP) iff -4
    st_ltc_b3 = _build_state(helm=_constricting_command(3), shared_nodes=("52121",), asc_choices={"52121": 48839})
    st_ltc_b4 = _build_state(helm=_constricting_command(4), shared_nodes=("52121",), asc_choices={"52121": 48839})
    ws_b3 = sim.resolve_character_stats(st_ltc_b3, 2)
    ws_b4 = sim.resolve_character_stats(st_ltc_b4, 2)
    assert ws_b3.lead_the_crusade_mode == "boss"
    ehp_b3 = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_ltc_b3, ws_b3), ws_b3, is_campaign=False)
    ehp_b4 = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_ltc_b4, ws_b4), ws_b4, is_campaign=False)
    assert ehp_b4 == pytest.approx(ehp_b3 / 0.85, rel=1e-6)
    hb_3 = sim.evaluate_skill_hit(ws_b3, eq, monster, context="boss", surrounded=False)
    hb_4 = sim.evaluate_skill_hit(ws_b4, eq, monster, context="boss", surrounded=True)
    assert hb_4.pre_phys == pytest.approx(hb_3.pre_phys, rel=1e-6)

    # Variant 996 ("surrounded"): bare PoB2 v0.26.0 does NOT activate single-enemy Presence DR
    # under bare config; 15% more boss dmg applies iff -4.
    st_ltc_s3 = _build_state(helm=_constricting_command(3), shared_nodes=("52121",), asc_choices={"52121": 996})
    st_ltc_s4 = _build_state(helm=_constricting_command(4), shared_nodes=("52121",), asc_choices={"52121": 996})
    ws_s3 = sim.resolve_character_stats(st_ltc_s3, 2)
    ws_s4 = sim.resolve_character_stats(st_ltc_s4, 2)
    assert ws_s3.lead_the_crusade_mode == "surrounded"
    ehp_s3 = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_ltc_s3, ws_s3), ws_s3, is_campaign=False)
    ehp_s4 = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_ltc_s4, ws_s4), ws_s4, is_campaign=False)
    assert ehp_s3 == pytest.approx(ehp_b3, rel=1e-6)
    assert ehp_s4 == pytest.approx(ehp_b3, rel=1e-6)
    hs_3 = sim.evaluate_skill_hit(ws_s3, eq, monster, context="boss", surrounded=False)
    hs_4 = sim.evaluate_skill_hit(ws_s4, eq, monster, context="boss", surrounded=True)
    assert hs_4.pre_phys == pytest.approx(hs_3.pre_phys * 1.15, rel=1e-6)
