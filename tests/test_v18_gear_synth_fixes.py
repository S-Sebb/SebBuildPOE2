"""Wave 18 regression tests for gear_synth.py fixes (v17bug-15 & v17bug-20)."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import StageSpec


def _stage(
    *,
    stage_num: int = 9,
    name: str = "Late Endgame",
    tier: str = "late",
    char_lv: int = 95,
    ilvl_cap: int = 82,
    budget_cap_div: float | None = 40.0,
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
        allow_lineage=(tier == "chase"),
        max_links=6,
        budget_cap_div=budget_cap_div if budget_cap_div is not None else 1000.0,
        require_ele_res_cap=True,
        min_pob_ehp=10000.0,
        max_respec_from_prev=None,
    )


def _finalize_with_lines(
    slot: str,
    base_def: im.BaseItemDef,
    affix_lines: list[tuple[str, str, str]],
    *,
    table: str,
    quality: int = 20,
) -> im.LiteralItem:
    affs = [
        im.ValidatedAffix(
            table=table,
            mod_name=f"mod_{i}",
            gen=gen,
            level=60,
            families=(fam,),
            values=(),
            text=txt,
            affix_tier=2,
        )
        for i, (gen, fam, txt) in enumerate(affix_lines)
    ]
    item = im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=f"Test {base_def.base_name}",
        base_name=base_def.base_name,
        ilvl=80,
        quality=quality,
        affixes=affs,
    )
    return cat.finalize_unified_item(item, base_def=base_def)


def test_score_finalized_item_drops_when_armour_ev_affixes_removed() -> None:
    chest = im.BaseItemDef(
        base_name="Test EV Chest",
        item_class="Body Armours",
        req_lv=70,
        base_evasion=400.0,
    )
    eff_w = gs._effective_weights({"evasion": 1.0}, {}, "balanced")
    lines = [
        ("P", "LocalEVFlat", "+120 to Evasion Rating"),
        ("P", "LocalEVPct", "80% increased Evasion Rating"),
    ]
    full = _finalize_with_lines("BodyArmour", chest, lines, table="Body_Armours_dex")
    no_flat = _finalize_with_lines("BodyArmour", chest, [lines[1]], table="Body_Armours_dex")
    no_pct = _finalize_with_lines("BodyArmour", chest, [lines[0]], table="Body_Armours_dex")
    bare = _finalize_with_lines("BodyArmour", chest, [], table="Body_Armours_dex")

    s_full = gs._score_finalized_item(full, chest, eff_w, False, True)
    s_no_flat = gs._score_finalized_item(no_flat, chest, eff_w, False, True)
    s_no_pct = gs._score_finalized_item(no_pct, chest, eff_w, False, True)
    s_bare = gs._score_finalized_item(bare, chest, eff_w, False, True)

    assert s_full > s_no_flat > s_bare
    assert s_full > s_no_pct > s_bare
    # Exact match with core/item_model.py:3042-3044 multiplicative quality:
    # (400 + 120) * 1.8 * 1.2 - 400 * 1.2 = 1123.2 - 480.0 = 643.2
    assert s_full == pytest.approx(643.2, abs=0.2)
    assert s_bare == pytest.approx(0.0, abs=1e-6)


def test_score_finalized_item_drops_when_weapon_dps_affixes_removed() -> None:
    sword = im.BaseItemDef(
        base_name="Test Phys Sword",
        item_class="One Hand Swords",
        req_lv=70,
        phys_min=40.0,
        phys_max=70.0,
        base_crit=5.0,
        base_aps=1.5,
    )
    eff_w = gs._effective_weights({"weapon_dps": 1.0, "pdps": 1.0}, {}, "balanced")
    lines = [
        ("P", "LocalPhysPct", "100% increased Physical Damage"),
        ("P", "LocalPhysFlat", "Adds 20 to 30 Physical Damage"),
        ("S", "LocalAS", "20% increased Attack Speed"),
        ("S", "LocalCrit", "+2% to Critical Hit Chance"),
    ]
    full = _finalize_with_lines("Weapon1", sword, lines, table="One_Hand_Swords")
    s_full = gs._score_finalized_item(full, sword, eff_w, True, False)
    for drop_idx in range(len(lines)):
        sub_lines = [ln for i, ln in enumerate(lines) if i != drop_idx]
        sub_item = _finalize_with_lines("Weapon1", sword, sub_lines, table="One_Hand_Swords")
        s_sub = gs._score_finalized_item(sub_item, sword, eff_w, True, False)
        assert s_sub < s_full, f"Dropping {lines[drop_idx]} did not reduce weapon score ({s_sub} >= {s_full})"
    bare = _finalize_with_lines("Weapon1", sword, [], table="One_Hand_Swords")
    assert gs._score_finalized_item(bare, sword, eff_w, True, False) == pytest.approx(0.0, abs=1e-3)


def test_pob2_unsupported_bases_excluded_from_all_legal_bases_for_slot() -> None:
    chase = _stage(stage_num=10, name="Chase", tier="chase", char_lv=100, ilvl_cap=85, budget_cap_div=None)
    unsupported = set(getattr(cat, "POB2_UNSUPPORTED_BASES", frozenset())) | gs._EXTRA_POB2_UNSUPPORTED_BASES
    assert len(unsupported) >= 12
    for slot in ("BodyArmour", "Amulet", "Weapon1", "OffHand"):
        names = {b.base_name for b in gs.all_legal_bases_for_slot(slot, chase)}
        leaked = names & unsupported
        assert not leaked, f"Unsupported PoB2 bases leaked into {slot}: {sorted(leaked)}"


def test_score_affix_combo_multiplicative_quality_and_no_double_count() -> None:
    # Armour multiplicative quality matches core/item_model.py:3042-3044
    robe = im.BaseItemDef(base_name="Test Robe", item_class="Body Armours", req_lv=60, base_es=150.0)
    eff_w_arm = {"flat_es": 1.0}
    sctx_arm = gs._build_scorer_ctx(eff_w_arm, robe, 20)
    flat_es = {"local_stats": {"es_flat": 80.0}, "parsed_stats": {}}
    pct_es = {"local_stats": {"es_pct": 60.0}, "parsed_stats": {}}
    sc_arm = gs._score_affix_combo([flat_es, pct_es], robe, 20, eff_w_arm, sctx_arm, is_weapon=False, is_armour=True)
    # (150 + 80) * 1.6 * 1.2 - 150 * 1.2 = 441.6 - 180.0 = 261.6
    assert sc_arm == pytest.approx(261.6, abs=1e-6)

    # Weapon multiplicative quality matches core/item_model.py:3008-3009
    # AND direct local_* weights are not double-counted when nonlinear delta_pdps is active.
    sword = im.BaseItemDef(
        base_name="Test Sword",
        item_class="One Hand Swords",
        req_lv=60,
        phys_min=40.0,
        phys_max=60.0,
        base_crit=5.0,
        base_aps=1.5,
    )
    base_w = {"weapon_dps": 1.0, "pdps": 1.0}
    noisy_w = {"weapon_dps": 1.0, "pdps": 1.0, "local_phys_pct": 999.0, "local_aps_pct": 999.0}
    aff_flat = {"local_stats": {"phys_min": 20.0, "phys_max": 30.0}, "parsed_stats": {}}
    aff_pct = {"local_stats": {"phys_pct": 100.0}, "parsed_stats": {}}
    aff_as = {"local_stats": {"aps_pct": 20.0}, "parsed_stats": {}}
    chosen = [aff_flat, aff_pct, aff_as]
    sc_base = gs._score_affix_combo(
        chosen,
        sword,
        20,
        base_w,
        gs._build_scorer_ctx(base_w, sword, 20),
        is_weapon=True,
        is_armour=False,
    )
    sc_noisy = gs._score_affix_combo(
        chosen,
        sword,
        20,
        noisy_w,
        gs._build_scorer_ctx(noisy_w, sword, 20),
        is_weapon=True,
        is_armour=False,
    )
    assert sc_noisy == pytest.approx(sc_base, abs=1e-6)

    # Exact formula check (Wave 21 default crit_mult_eff = 1.5):
    # base_phys_q = 50 * 1.2 = 60, new_phys_q = (50 + 25) * 2.0 * 1.2 = 180
    # aps_crit_base = 1.5 * (1 + 0.05 * 1.5) = 1.6125, aps_crit_new = 1.5 * 1.2 * 1.075 = 1.935
    # delta_pdps = 180 * 1.935 - 60 * 1.6125 = 348.3 - 96.75 = 251.55; w_pdps_eff = 2.0 -> 503.1
    assert sc_base == pytest.approx(251.55 * 2.0, abs=1e-6)
    sc_cm1 = gs._score_affix_combo(
        chosen,
        sword,
        20,
        base_w,
        gs._build_scorer_ctx(base_w, sword, 20, crit_mult_eff=1.0),
        is_weapon=True,
        is_armour=False,
    )
    assert sc_cm1 == pytest.approx(245.7 * 2.0, abs=1e-6)


def test_used_limit_ids_excluding_handles_leading_empty_placeholder() -> None:
    lim_idx = {"UniqueRune": frozenset({"UniqueRune", "limit_group_u"})}
    working_slots = {"BodyArmour": ["", "UniqueRune"]}

    # Excluding index 1 (where UniqueRune actually lives) must NOT report it as used.
    used_excl_1 = gs._used_limit_ids_excluding(working_slots, "BodyArmour", 1, lim_idx)
    assert "limit_group_u" not in used_excl_1
    assert "UniqueRune" not in used_excl_1

    # Excluding index 0 (empty placeholder) MUST still report index 1's UniqueRune as used.
    used_excl_0 = gs._used_limit_ids_excluding(working_slots, "BodyArmour", 0, lim_idx)
    assert "limit_group_u" in used_excl_0
    assert "UniqueRune" in used_excl_0


def test_optimize_socketables_global_enforces_max_aug_cost_on_cheap_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82, budget_cap_div=40.0)
    late_slot_cap = rp.TIER_PER_SLOT_DIV_CAP["late"]
    assert late_slot_cap == 20.0

    bases = gs.all_legal_bases_for_slot("BodyArmour", late, archetype="ar")
    assert bases
    body = gs.synthesize_optimal_rare("BodyArmour", bases[0], late, {"life": 1.0, "armour": 1.0})
    state = SimpleNamespace(items={"BodyArmour": body})

    # Make every augment cost 25.0 Div (> late TIER_PER_SLOT_DIV_CAP=20.0, < stage.budget_cap_div=40.0)
    # so top_cands is empty and cheap_added must NOT smuggle an over-cap augment without budget_ok_fn approval.
    monkeypatch.setattr(gs, "_augment_unit_cost_div", lambda _name, _tier: 25.0)
    seen_augs: list[tuple[str, ...]] = []

    def _eval(st: Any) -> float:
        augs = tuple(st.items["BodyArmour"].augments)
        seen_augs.append(augs)
        return float(len(augs)) * 100.0

    out_state, _ = gs.optimize_socketables_global(
        state,
        late,
        _eval,
        stat_weights={"life": 1.0, "armour": 1.0},
        budget_ok_fn=None,
    )
    assert out_state.items["BodyArmour"].augments == []
    assert all(not augs for augs in seen_augs)

    # With budget_ok_fn explicitly approving, fallback may fill when zero cheaper legal augments exist.
    out_state_approved, _ = gs.optimize_socketables_global(
        state,
        late,
        _eval,
        stat_weights={"life": 1.0, "armour": 1.0},
        budget_ok_fn=lambda _st: True,
    )
    assert out_state_approved.items["BodyArmour"].augments


def test_render_implicit_midroll_is_conservative_floor() -> None:
    assert gs._render_implicit_midroll("+(1-2) to all Attributes") == "+1 to all Attributes"
    assert gs._render_implicit_midroll("+(2-5) to Strength") == "+3 to Strength"
    assert gs._render_implicit_midroll("+(5-8) to Strength") == "+6 to Strength"


def test_corrupted_implicit_upgrade_skips_already_corrupted() -> None:
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82, budget_cap_div=40.0)
    bases = gs.all_legal_bases_for_slot("BodyArmour", late, archetype="ar")
    body = gs.synthesize_optimal_rare("BodyArmour", bases[0], late, {"life": 1.0, "armour": 1.0})
    weights = {"life": 2.0, "armour": 1.5, "fire_res": 1.5, "cold_res": 1.5, "light_res": 1.5}

    for kwargs in (
        {"is_corrupted": True},
        {"corrupted": True},
        {"corrupted_implicit_lines": ("+10 to Strength",)},
    ):
        already = dataclasses.replace(body, **kwargs)
        assert gs.synthesize_corrupted_implicit_upgrade("BodyArmour", already, late, weights) == []


def test_finalize_socketed_item_returns_none_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82, budget_cap_div=40.0)
    bases = gs.all_legal_bases_for_slot("BodyArmour", late, archetype="ar")
    body = gs.synthesize_optimal_rare("BodyArmour", bases[0], late, {"life": 1.0, "armour": 1.0})

    def _boom(_item: im.LiteralItem) -> im.LiteralItem:
        raise ValueError("socket incompatibility")

    monkeypatch.setattr(cat, "finalize_unified_item", _boom)
    assert gs._finalize_socketed_item(body, ["Iron Rune"]) is None


def test_load_special_mods_defensive_copy_and_spawnable_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    d1 = gs.load_special_mods_1_0()
    orig_len = len(d1["desecrated_mods"])
    d1["desecrated_mods"].clear()
    d2 = gs.load_special_mods_1_0()
    assert len(d2["desecrated_mods"]) == orig_len

    late = _stage(stage_num=9, name="Late Endgame", tier="late", char_lv=95, ilvl_cap=82, budget_cap_div=40.0)
    bases = gs.all_legal_bases_for_slot("BodyArmour", late, archetype="ar")
    body = gs.synthesize_optimal_rare("BodyArmour", bases[0], late, {"life": 1.0, "armour": 1.0})
    fake_mods = {
        "desecrated_mods": [
            {
                "id": "FakeUnspawnable",
                "group": "FakeUnspawnable",
                "affix": "Prefix",
                "level": 1,
                "spawnable": False,
                "weight_key": ["str_armour", "body_armour"],
                "weight_val": [100],
                "lines": ["+999 to maximum Life"],
            }
        ],
        "corrupted_implicits": [
            {
                "id": "FakeCorruptUnspawnable",
                "level": 1,
                "spawnable": False,
                "weight_key": ["str_armour", "body_armour"],
                "weight_val": [100],
                "lines": ["+999 to maximum Life"],
            }
        ],
        "flask_mods": [
            {
                "id": "FakeFlaskUnspawnable",
                "group": "FakeFlaskUnspawnable",
                "type": "Prefix",
                "level": 1,
                "spawnable": False,
                "weight_key": ["life_flask"],
                "weight_val": [100],
                "lines": ["999% increased Recovery rate"],
            }
        ],
        "charm_mods": [],
        "essences": [],
    }
    monkeypatch.setattr(gs, "load_special_mods_1_0", lambda: fake_mods)
    assert gs.synthesize_desecrated_upgrade("BodyArmour", body, late, {"life": 1.0}) == []
    assert gs.synthesize_corrupted_implicit_upgrade("BodyArmour", body, late, {"life": 1.0}) == []
    flasks = gs.synthesize_optimal_flask_or_charm("LifeFlask1", late, {"flask_recovery_rate_inc": 1.0})
    assert all(not any(a.mod_name == "FakeFlaskUnspawnable" for a in fl.affixes) for fl in flasks)


def test_beam_dedup_key_preserves_distinct_prefix_suffix_counts() -> None:
    # Two candidates sharing the same family set ("SharedFam") with opposite sides (P vs S)
    # and the same score: with (np_, ns_) in dkey, the beam keeps BOTH (1P, 0S) and (0P, 1S)
    # so a subsequent suffix-only / prefix-only mod can fill the remaining side cap cleanly.
    p_shared = {
        "mod_name": "PShared",
        "family": ("SharedFam",),
        "generation": "P",
        "affix_tier": 3,
        "attr_cost": 0,
        "local_stats": {},
        "parsed_stats": {},
    }
    s_shared = {
        "mod_name": "SShared",
        "family": ("SharedFam",),
        "generation": "S",
        "affix_tier": 3,
        "attr_cost": 0,
        "local_stats": {},
        "parsed_stats": {},
    }
    p_extra = {
        "mod_name": "PExtra",
        "family": ("ExtraFam",),
        "generation": "P",
        "affix_tier": 3,
        "attr_cost": 0,
        "local_stats": {},
        "parsed_stats": {},
    }
    chosen = gs._select_optimal_affixes(
        [(10.0, p_shared), (5.0, p_extra)],
        [(10.0, s_shared)],
        max_p=1,
        max_s=1,
        max_mods=2,
        max_t1=0,
        max_t2=0,
        max_attr_cost=None,
    )
    names = {a["mod_name"] for a in chosen}
    assert names == {"PExtra", "SShared"}


def test_atziris_splendour_soul_core_no_double_dip_and_all_42_limits() -> None:
    import json
    from pathlib import Path

    from sebbuild_poe2.unified import export as exp

    # 1. Generic armour Soul Cores apply ONCE per socket (never double-dipping on Atziri's Splendour).
    atz = cat.finalize_unified_item(
        im.LiteralItem(
            slot="BodyArmour1",
            rarity="Unique",
            name="Atziri's Splendour",
            base_name="Sacrificial Regalia",
            ilvl=82,
            quality=20,
            unique_lines=(
                "Only Soul Cores can be Socketed in this item",
                "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet",
            ),
            augments=["Soul Core of Citaqualotl (Armour)", "Soul Core of Tacati (Armour)"],
        )
    )
    assert atz.computed_global["fire_res"] == pytest.approx(6.0)
    assert atz.computed_global["cold_res"] == pytest.approx(6.0)
    assert atz.computed_global["light_res"] == pytest.approx(6.0)
    assert atz.computed_global["chaos_res"] == pytest.approx(13.0)

    # 2. All 42 Limit: 1 Soul Cores from augments_1.0.json exist in gear_synth's limit index.
    raw_augs = json.loads(Path("data/poe2db_1.0/augments_1.0.json").read_text(encoding="utf-8"))["augments"]
    sc_lim_names = sorted(
        nm
        for nm, info in raw_augs.items()
        if "soul core" in nm.lower()
        and any(isinstance(si, dict) and si.get("limit") == 1 for si in info.get("slots", {}).values())
    )
    assert len(sc_lim_names) == 42
    lim_idx = gs._augment_limit_ids_by_name()
    for nm in sc_lim_names:
        assert nm in lim_idx, f"Missing Limit:1 Soul Core in gear_synth limit index: {nm}"
    assert "Atziri's Soul Core of Devotion" in lim_idx

    # 3. Duplicate Limit: 1 Soul Cores are rejected globally by aggregate_loadout.
    atz_dup = cat.finalize_unified_item(
        im.LiteralItem(
            slot="BodyArmour1",
            rarity="Unique",
            name="Atziri's Splendour",
            base_name="Sacrificial Regalia",
            ilvl=82,
            quality=20,
            unique_lines=(
                "Only Soul Cores can be Socketed in this item",
                "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet",
            ),
            augments=[
                "Atziri's Soul Core of Devotion (Helmet)",
                "Atziri's Soul Core of Devotion (Helmet)",
            ],
        )
    )
    with pytest.raises(ValueError, match="Limited to 1"):
        im.aggregate_loadout([atz_dup], enforce_limited_augments=True)

    # 4. Cross-slot Limit: 1 (BodyArmour1 + Helm1) is rejected globally.
    atz_tz = cat.finalize_unified_item(
        im.LiteralItem(
            slot="BodyArmour1",
            rarity="Unique",
            name="Atziri's Splendour",
            base_name="Sacrificial Regalia",
            ilvl=82,
            quality=20,
            unique_lines=(
                "Only Soul Cores can be Socketed in this item",
                "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet",
            ),
            augments=["Soul Core of Tzamoto (Helmet)"],
        )
    )
    helm_tz = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Helm1",
            rarity="Rare",
            name="Test Helm",
            base_name="Viper Cap",
            ilvl=82,
            quality=20,
            augments=["Soul Core of Tzamoto (Helmet)"],
        )
    )
    with pytest.raises(ValueError, match="Limited to 1"):
        im.aggregate_loadout([atz_tz, helm_tz], enforce_limited_augments=True)

    # 5. export.format_unified_pob_item scales {crafted} Soul Core numbers when soul_core_effect_pct > 0,
    #    and leaves eff_mult == 1.0 verbatim.
    txt_unscaled = exp.format_unified_pob_item(atz)
    assert "{crafted}+13% to Chaos Resistance" in txt_unscaled
    assert "{crafted}+6% to all Elemental Resistances" in txt_unscaled

    atz_cult = cat.finalize_unified_item(
        im.LiteralItem(
            slot="BodyArmour1",
            rarity="Unique",
            name="Atziri's Splendour",
            base_name="Sacrificial Regalia",
            ilvl=82,
            quality=20,
            unique_lines=(
                "Only Soul Cores can be Socketed in this item",
                "16% increased effect of Socketed Soul Cores",
                "This item gains bonuses from Socketed Soul Cores as though it was also a Helmet",
            ),
            augments=["Soul Core of Citaqualotl (Armour)", "Soul Core of Tacati (Armour)"],
        )
    )
    txt_scaled = exp.format_unified_pob_item(atz_cult)
    assert "{crafted}+15% to Chaos Resistance" in txt_scaled
    assert "{crafted}+6% to all Elemental Resistances" in txt_scaled
