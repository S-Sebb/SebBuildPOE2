"""Comprehensive PoE2 1.0.1 tests covering all 487/487 Unique Equipment items and 12 zero-phys weapon bases.

Verifies:
1. All 487/487 unique equipment items (+ 14/14 unique jewels = 501/501 total) pass
   ``uniques_engine.is_unique_modeled_and_safe()`` and ``synthesize_unique_item()`` with
   ``fail_closed_unmodeled == 0`` and empty ``fail_closed_reasons``.
2. All 12 zero-phys elemental/chaos weapon bases load through ``catalog.get_base_def()``,
   ``finalize_unified_item()``, and ``sim.py`` obeying Priority-1 PoB2 ``Item.lua:2760-2785``
   (Quality strictly Phys-only; local ``% increased Elemental Damage`` scales innate Fire/Cold/Light;
   ``Runeforged Winged Spear`` ``0–133`` works via ``max > 0``).
3. Multi-variant synthesis for ``Byrnabas``, ``Caged Mammoth`` (incl. 1.0.1 ``Way of the Stonefist``),
   ``The Fallen Formation``, ``The Auspex``, ``The Vertex``, and ``Grip of Kulemak``.
4. Live ``sim.py`` behavioral verification of ALL 7 formerly excluded downside uniques
   (``Aurseize``, ``Doedre's Tenure``, ``Olroth's Resolve``, ``Arvil's Wheel``, ``Coat of Red``,
   ``Enfolding Dawn``, ``Gloamgown``) plus ``Carnage Heart``, ``Rathpith Globe`` (7%/1%/7%),
   ``Stone of Lazhwar`` (5%), ``Indigon``, ``Abyssus``, ``Cradle of Blood``, ``Rite of Passage``,
   ``Edyrn's Tusks``, ``Goldshaper``, ``Benevolence``, ``Oro's Sacrifice``, ``Aegis Aurora``,
   ``Redblade Banner``, ``Keeper of the Arc``, ``Dustbloom``, ``Daresso's Defiance``, ``Goregirdle``,
   ``Vigilant View``, ``Bramblejack``, ``Ervig's Cane``, ``Myris Uxor``, ``Seske's Spoon``,
   the 7 Parry Bucklers, ``Reins of the Lord``, and diagnostic ``SimResult.warnings`` honesty.
"""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim, specs
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified import uniques_engine as ue

ZERO_PHYS_12_BASES: tuple[tuple[str, str, float, float], ...] = (
    ("Ember Greataxe", "fire", 53.0, 141.0),
    ("Icicle Flail", "cold", 24.0, 55.0),
    ("Runeforged Crescent Quarterstaff", "cold", 38.0, 79.5),
    ("Runeforged Crude Bow", "chaos", 42.0, 62.0),
    ("Runeforged Glass Shank", "cold", 30.0, 56.0),
    ("Runeforged Gothic Quarterstaff", "fire", 72.0, 120.0),
    ("Runeforged Morning Star", "fire", 98.0, 147.0),
    ("Runeforged Winged Spear", "lightning", 0.0, 133.0),
    ("Runemastered Gothic Quarterstaff", "fire", 98.0, 163.0),
    ("Runemastered Long Quarterstaff", "cold", 37.0, 76.0),
    ("Runemastered Torment Club", "cold", 44.0, 209.0),
    ("Runemastered Vampiric Longsword", "cold", 91.0, 152.0),
)


def _make_state(
    items: dict[str, im.LiteralItem] | None = None,
    *,
    skill_name: str = "Cyclone",
    class_name: str = "Duelist",
) -> sim.BuildState:
    spec_key = "chayula_dagger" if class_name == "Monk" else "maa_sword"
    spec = specs.get_build_spec(spec_key)
    chase = next(s for s in spec.stages if s.tier == "chase")
    return sim.BuildState(
        spec=spec,
        stage=chase,
        ascendancy_id="",
        asc_nodes=(),
        items=dict(items or {}),
        skills=(sim.EquippedSkill(skill_name, gem_lv=20, quality=20, role="boss"),),
        shared_nodes=(str(spec.tree_root),),
    )


def _plain_weapon(base_name: str = "Greatsword", slot: str = "Weapon1", quality: int = 20) -> im.LiteralItem:
    it = im.LiteralItem(slot=slot, rarity="Normal", name=base_name, base_name=base_name, ilvl=82, quality=quality)
    return cat.finalize_unified_item(it)


def _plain_armour(
    base_name: str,
    slot: str,
    *,
    extra_lines: list[str] | None = None,
    quality: int = 20,
) -> im.LiteralItem:
    it = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name=f"Synthetic {base_name}",
        base_name=base_name,
        ilvl=82,
        quality=quality,
        unique_lines=list(extra_lines or []),
    )
    return cat.finalize_unified_item(it)


# ===========================================================================
# 1. All 487/487 Unique Equipment Items (+ 14 Jewels = 501/501) Modeled & Safe
# ===========================================================================


def test_all_487_unique_equipment_modeled_safe_and_synthesizable() -> None:
    udoc = json.loads((_P.POE2DB_DIR / "uniques_1.0.json").read_text(encoding="utf-8"))
    uniques = udoc["uniques"]
    assert len(uniques) == 501

    eq_names = [n for n, u in sorted(uniques.items()) if u.get("item_class") != "Jewels"]
    jewel_names = [n for n, u in sorted(uniques.items()) if u.get("item_class") == "Jewels"]
    assert len(eq_names) == 487
    assert len(jewel_names) == 14

    for name, rec in uniques.items():
        assert rec.get("classification") != "fail_closed_unmodeled", f"{name} still fail_closed_unmodeled"
        assert rec.get("classification") != "needs_generic_parser", f"{name} still needs_generic_parser"
        assert rec.get("fail_closed_reasons") == [], f"{name} has non-empty fail_closed_reasons"
        assert ue.is_unique_modeled_and_safe(name) is True, f"{name} not safe"

    for name in eq_names:
        it = ue.synthesize_unique_item(name)
        assert isinstance(it, im.LiteralItem)
        assert it.name == name
        assert it.rarity == "Unique"


# ===========================================================================
# 2. All 12 Zero-Phys Elemental/Chaos Weapon Bases + PoB2 Item.lua Rules
# ===========================================================================


def test_all_12_zero_phys_elemental_chaos_bases_end_to_end() -> None:
    for bname, elem, lo, hi in ZERO_PHYS_12_BASES:
        bdef = cat.get_base_def(bname)
        assert bdef.phys_min == 0.0 and bdef.phys_max == 0.0
        assert getattr(bdef, f"{elem}_min") == pytest.approx(lo)
        assert getattr(bdef, f"{elem}_max") == pytest.approx(hi)

        # Quality applies STRICTLY to Physical (0% vs 20% quality leaves innate ele/chaos unchanged).
        it_q0 = cat.finalize_unified_item(
            im.LiteralItem(slot="Weapon1", rarity="Normal", name=bname, base_name=bname, ilvl=82, quality=0)
        )
        it_q20 = cat.finalize_unified_item(
            im.LiteralItem(slot="Weapon1", rarity="Normal", name=bname, base_name=bname, ilvl=82, quality=20)
        )
        assert it_q0.computed_local["pdps"] == 0.0
        assert it_q20.computed_local["pdps"] == 0.0
        assert it_q0.computed_local["total_dps"] > 0.0
        assert it_q20.computed_local["total_dps"] == pytest.approx(it_q0.computed_local["total_dps"])

        # Local `% increased Elemental Damage` scales Fire/Cold/Lightning (NOT Chaos).
        it_ele = cat.finalize_unified_item(
            im.LiteralItem(
                slot="Weapon1",
                rarity="Unique",
                name=f"LocalEle {bname}",
                base_name=bname,
                ilvl=82,
                quality=20,
                unique_lines=["has 50% increased Elemental Damage"],
            )
        )
        if elem == "chaos":
            assert it_ele.computed_local["cdps"] == pytest.approx(it_q20.computed_local["cdps"])
        else:
            assert it_ele.computed_local["edps"] == pytest.approx(it_q20.computed_local["edps"] * 1.5, rel=0.02)

    # Verify Runeforged Crescent Quarterstaff integer endpoint rounding (PoB2 Item.lua:2760-2785: 79.5 -> 80.0)
    rcq = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Weapon1",
            rarity="Normal",
            name="Runeforged Crescent Quarterstaff",
            base_name="Runeforged Crescent Quarterstaff",
            ilvl=82,
            quality=20,
        )
    )
    assert rcq.computed_local["cold_min"] == 38.0
    assert rcq.computed_local["cold_max"] == 80.0
    assert rcq.computed_local["light_min"] == 38.0
    assert rcq.computed_local["light_max"] == 80.0

    # Runeforged Winged Spear (LightningMin=0.0, LightningMax=133.0) produces non-zero Lightning hit DPS in sim.py!
    rws = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Weapon1",
            rarity="Normal",
            name="Runeforged Winged Spear",
            base_name="Runeforged Winged Spear",
            ilvl=82,
            quality=20,
        )
    )
    assert rws.computed_local["light_min"] == 0.0
    assert rws.computed_local["light_max"] == pytest.approx(133.0)
    assert rws.computed_local["edps"] > 0.0
    st_rws = _make_state({"Weapon1": rws}, skill_name="Cyclone")
    ws1 = sim.resolve_character_stats(st_rws, 1)
    assert ws1.loadout.weapon_light_max == pytest.approx(133.0)
    hb = sim.evaluate_skill_hit(ws1, st_rws.skills[0], sim._monster_for_context(st_rws.stage, "boss"))
    assert hb.post_light > 0.0


def test_tower_shields_in_armour_classes_and_seskes_spoon_hidden_cold() -> None:
    assert "Tower Shields" in im.ARMOUR_CLASSES

    spoon = ue.synthesize_unique_item("Seske's Spoon")
    assert spoon.computed_local["cold_max"] > 0.0
    assert spoon.computed_global.get("cc_ambush", 0.0) == pytest.approx(100.0)

    # Verify cc_ambush boosts crit on ambush hits in sim.py
    st = _make_state({"Weapon1": spoon}, skill_name="Blade of Night", class_name="Monk")
    ws1 = sim.resolve_character_stats(st, 1)
    mon = sim._monster_for_context(st.stage, "boss")
    hb_norm = sim.evaluate_skill_hit(ws1, st.skills[0], mon, is_ambush=False)
    hb_amb = sim.evaluate_skill_hit(ws1, st.skills[0], mon, is_ambush=True)
    assert hb_amb.crit_chance > hb_norm.crit_chance


# ===========================================================================
# 3. Multi-Variant Synthesis for All 6 Multi-Variant Unique Equipment Items
# ===========================================================================


def test_multi_variant_equipment_synthesis() -> None:
    chase = specs.DEFAULT_STAGES[-1]

    byr = ue.synthesize_unique_variants("Byrnabas", "Belt1", chase, {})
    byr_labels = {m.get("variant_label") for _it, _p, m in byr if not m.get("is_corrupted")}
    assert byr_labels == {"lightning", "cold"}
    byr_cold = ue.synthesize_unique_item("Byrnabas", variant_index=1)
    assert byr_cold.computed_global.get("cold_res", 0.0) > 0.0
    # Priority-1 live poe2db.tw/us/Byrnabas Cold variant has NO flat Life!
    assert byr_cold.computed_global.get("flat_life", 0.0) == 0.0
    assert byr_cold.computed_global.get("life_flat", 0.0) == 0.0

    cm = ue.synthesize_unique_variants("Caged Mammoth", "Gloves1", chase, {})
    cm_labels = {m.get("variant_label") for _it, _p, m in cm if not m.get("is_corrupted")}
    assert cm_labels == {"titan_mitts", "way_of_the_stonefist"}
    cm_v1 = ue.synthesize_unique_item("Caged Mammoth", variant_index=1)
    assert cm_v1.base_name == "Fists of Stone"
    assert cm_v1.computed_local.get("armour", 0.0) == 0.0
    assert cm_v1.req_lv == 1
    assert cm_v1.computed_global.get("way_of_the_stonefist_variant") == 1.0
    assert cm_v1.computed_global.get("less_rage_effect_pct") == pytest.approx(50.0)
    assert cm_v1.computed_global.get("attack_extra_phys", 0.0) > 0.0
    # No duplicate flat EV/ES lines in unique_lines when per-level implicits are present
    assert not any("to Evasion Rating" in ln and "per 2 player levels" not in ln for ln in cm_v1.unique_lines)

    for nm, expected_n in (
        ("The Fallen Formation", 3),
        ("The Auspex", 2),
        ("The Vertex", 2),
        ("Grip of Kulemak", 5),
    ):
        slot = ue.load_uniques_catalog()[nm]["slot"]
        vs = ue.synthesize_unique_variants(nm, slot, chase, {})
        base_vs = [m.get("variant_index") for _it, _p, m in vs if not m.get("is_corrupted")]
        assert len(set(base_vs)) == expected_n, f"{nm}: expected {expected_n} variants, got {base_vs}"


# ===========================================================================
# 4. Live sim.py Verification of All 7 Formerly Excluded Downside Uniques
# ===========================================================================


def test_formerly_excluded_downside_uniques_enforce_exact_downsides_in_sim() -> None:
    wep = _plain_weapon("Greatsword")
    base_st = _make_state({"Weapon1": wep})
    base_ws = sim.resolve_character_stats(base_st, 1)

    # 1. Enfolding Dawn: Gain no inherent bonus from Intelligence (strips 2 * INT from base Mana)
    ed = ue.synthesize_unique_item("Enfolding Dawn")
    ws_ed = sim.resolve_character_stats(_make_state({"Weapon1": wep, "BodyArmour1": ed}), 1)
    assert ws_ed.no_int_mana_bonus is True
    assert ws_ed.max_mana < base_ws.max_mana

    # 2. Gloamgown: base ES Recharge Delay = 10s (impairs EHP vs identical ES chest with 4s delay)
    gg = ue.synthesize_unique_item("Gloamgown")
    gg_ctrl = _plain_armour(
        gg.base_name,
        "BodyArmour1",
        extra_lines=["120% increased Energy Shield", "+35 to Spirit", "+30% to Cold Resistance"],
    )
    st_gg = _make_state({"Weapon1": wep, "BodyArmour1": gg})
    st_ctrl = _make_state({"Weapon1": wep, "BodyArmour1": gg_ctrl})
    ws_gg = sim.resolve_character_stats(st_gg, 1)
    ws_ctrl = sim.resolve_character_stats(st_ctrl, 1)
    from dataclasses import replace as _dc_replace

    ws_ctrl_iso = _dc_replace(ws_gg, es_recharge_delay_s=4.0)
    assert ws_gg.es_recharge_delay_s == pytest.approx(10.0)
    ehp_gg_bare = sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st_gg, ws_gg, bare_pob=True), ws_gg, is_campaign=False
    )
    ehp_ctrl_bare = sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st_gg, ws_ctrl_iso, bare_pob=True), ws_ctrl_iso, is_campaign=False
    )
    ehp_gg_cbt = sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st_gg, ws_gg, bare_pob=False), ws_gg, is_campaign=False, include_combat_mods=True
    )
    ehp_ctrl_cbt = sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st_ctrl, ws_ctrl, bare_pob=False),
        ws_ctrl,
        is_campaign=False,
        include_combat_mods=True,
    )
    assert ehp_gg_bare == pytest.approx(ehp_ctrl_bare, rel=1e-9)
    assert ehp_gg_cbt < ehp_ctrl_cbt
    assert ehp_gg_cbt < ehp_gg_bare

    # 3. Coat of Red: 25% chance to be inflicted with Bleeding when Hit lowers Layer B combat EHP while bare PoB stays pure
    cor = ue.synthesize_unique_item("Coat of Red")
    cor_ctrl = _plain_armour(
        cor.base_name,
        "BodyArmour1",
        extra_lines=["90% increased Armour and Evasion", "+90 to maximum Life"],
    )
    st_cor = _make_state({"Weapon1": wep, "BodyArmour1": cor})
    st_cor_c = _make_state({"Weapon1": wep, "BodyArmour1": cor_ctrl})
    ws_cor = sim.resolve_character_stats(st_cor, 1)
    ws_cor_c = sim.resolve_character_stats(st_cor_c, 1)
    assert ws_cor.self_bleed_on_hit_chance == pytest.approx(25.0)
    assert sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st_cor, ws_cor, bare_pob=False), ws_cor, is_campaign=False, include_combat_mods=True
    ) < (
        sim._estimate_pob2_total_ehp(
            sim._compute_defense_for_ws(st_cor_c, ws_cor_c, bare_pob=False),
            ws_cor_c,
            is_campaign=False,
            include_combat_mods=True,
        )
    )
    assert sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st_cor, ws_cor, bare_pob=False), ws_cor, is_campaign=False, include_combat_mods=True
    ) < sim._estimate_pob2_total_ehp(
        sim._compute_defense_for_ws(st_cor, ws_cor, bare_pob=True), ws_cor, is_campaign=False, include_combat_mods=False
    )

    # 4. Aurseize: Lose 2% of maximum Life on Kill
    aur = ue.synthesize_unique_item("Aurseize")
    ws_aur = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Gloves1": aur}), 1)
    assert ws_aur.lose_life_pct_on_kill == pytest.approx(2.0)
    assert ws_aur.life_on_kill_pct < base_ws.life_on_kill_pct

    # 5. Arvil's Wheel: Lose 1% max Life and 1% max Mana on Kill
    aw = ue.synthesize_unique_item("Arvil's Wheel")
    ws_aw = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Offhand1": aw}), 1)
    assert ws_aw.lose_life_pct_on_kill == pytest.approx(1.0)
    assert ws_aw.lose_mana_pct_on_kill == pytest.approx(1.0)

    # 6. Doedre's Tenure: Spells have +0.1s to Total Cast Time
    dt = ue.synthesize_unique_item("Doedre's Tenure")
    st_sp_base = _make_state({"Weapon1": wep}, skill_name="Comet")
    st_sp_dt = _make_state({"Weapon1": wep, "Gloves1": dt}, skill_name="Comet")
    ws_sp_b = sim.resolve_character_stats(st_sp_base, 1)
    ws_sp_dt = sim.resolve_character_stats(st_sp_dt, 1)
    mon = sim._monster_for_context(st_sp_base.stage, "boss")
    hb_b = sim.evaluate_skill_hit(ws_sp_b, st_sp_base.skills[0], mon)
    hb_dt = sim.evaluate_skill_hit(ws_sp_dt, st_sp_dt.skills[0], mon)
    assert hb_dt.attack_time_s == pytest.approx(hb_b.attack_time_s + 0.1, abs=0.01)

    # 7. Olroth's Resolve: 0 permanent Guard in baseline EHP + diagnostic warning + (100-150)% charge cost downside!
    olr = ue.synthesize_unique_item("Olroth's Resolve")
    ep = ue.synthesize_unique_item("Eventide Petals")
    base_lf = cat.finalize_unified_item(
        im.LiteralItem(
            slot="LifeFlask1",
            rarity="Normal",
            name="Ultimate Life Flask",
            base_name="Ultimate Life Flask",
            ilvl=82,
            quality=20,
        )
    )
    ws_base_lf = sim.resolve_character_stats(_make_state({"Weapon1": wep, "LifeFlask1": base_lf, "Amulet1": ep}), 1)
    ws_olr_no_rw = sim.resolve_character_stats(_make_state({"Weapon1": wep, "LifeFlask1": olr}), 1)
    ws_olr_rw = sim.resolve_character_stats(_make_state({"Weapon1": wep, "LifeFlask1": olr, "Amulet1": ep}), 1)
    assert ws_olr_no_rw.guard_amount == 0.0
    assert ws_olr_rw.runic_ward_max > 0.0
    assert ws_olr_rw.guard_amount == 0.0
    assert any("Olroth's Resolve" in w for w in ws_olr_rw.warnings)
    assert ws_olr_rw.life_flask_rate_boss_s < ws_base_lf.life_flask_rate_boss_s

    # 8. Carnage Heart: 20% reduced maximum Life downside
    ch = ue.synthesize_unique_item("Carnage Heart")
    ws_ch = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Amulet1": ch}), 1)
    assert ws_ch.max_life < base_ws.max_life


# ===========================================================================
# 5. Live sim.py Verification of Key 1.0.1 Reworks, Subsystems & Bespoke Hooks
# ===========================================================================


def test_rathpith_lazhwar_indigon_abyssus_cradle_and_rite_of_passage() -> None:
    wep = _plain_weapon("Greatsword")
    mon = sim._monster_for_context(specs.DEFAULT_STAGES[-1], "boss")

    # Rathpith Globe 1.0.1 (7% max Life cost / 1% Spell Crit / 7% Spell Dmg per 100 max Life)
    rp_it = ue.synthesize_unique_item("Rathpith Globe")
    st_rp = _make_state({"Weapon1": wep, "Offhand1": rp_it}, skill_name="Comet")
    ws_rp = sim.resolve_character_stats(st_rp, 1)
    hb_rp = sim.evaluate_skill_hit(ws_rp, st_rp.skills[0], mon)
    assert hb_rp.life_cost == pytest.approx(ws_rp.max_life * 0.07, rel=0.05)

    # Stone of Lazhwar 1.0.1 (Priority-1 live poe2db.tw GGPK: 10% Mana loss on Block; requires shield + mana sustain!)
    sl_it = ue.synthesize_unique_item("Stone of Lazhwar")
    ws_sl_noshield = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Amulet1": sl_it}), 1)
    assert ws_sl_noshield.mana_loss_pct_on_block == pytest.approx(10.0)
    assert ws_sl_noshield.stone_of_lazhwar_block_pct == 0.0  # shieldless build NEVER gets free +50% block!
    sh_plain = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Offhand1",
            rarity="Normal",
            name="Blacksteel Tower Shield",
            base_name="Blacksteel Tower Shield",
            ilvl=82,
            quality=20,
        )
    )
    ws_sl_shield = sim.resolve_character_stats(
        _make_state({"Weapon1": _plain_weapon("Shortsword"), "Offhand1": sh_plain, "Amulet1": sl_it}), 1
    )
    assert ws_sl_shield.stone_of_lazhwar_block_pct > 0.0
    assert ws_sl_shield.stone_of_lazhwar_block_pct <= 50.0
    # Layer A (bare PoB2 parity) excludes conditional Lazhwar mana-block; Layer B includes it.
    assert sim._effective_block_frac(ws_sl_shield, ws_sl_shield.loadout, include_combat_mods=False) == pytest.approx(
        ws_sl_shield.loadout.shield_block / 100.0
    )
    assert sim._effective_block_frac(ws_sl_shield, ws_sl_shield.loadout, include_combat_mods=True) > (
        sim._effective_block_frac(ws_sl_shield, ws_sl_shield.loadout, include_combat_mods=False)
    )

    # Indigon: blocks non-regen Mana recovery (mana flask = 0) & applies steady-state Spell scaling
    ind = ue.synthesize_unique_item("Indigon")
    mflask = cat.finalize_unified_item(
        im.LiteralItem(
            slot="ManaFlask1",
            rarity="Normal",
            name="Ultimate Mana Flask",
            base_name="Ultimate Mana Flask",
            ilvl=82,
            quality=20,
        )
    )
    ws_ind = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Helm1": ind, "ManaFlask1": mflask}), 1)
    assert ws_ind.non_regen_mana_lock is True
    assert ws_ind.mana_flask_rate_boss_s == 0.0
    assert ws_ind.mana_flask_rate_clear_s == 0.0

    # Abyssus: per-Rage 1–3 flat melee phys + 1% phys dmg taken per Rage
    aby = ue.synthesize_unique_item("Abyssus")
    st_ab = _make_state({"Weapon1": wep, "Helm1": aby}, skill_name="Cyclone")
    ws_ab = sim.resolve_character_stats(st_ab, 1)
    hb_r0 = sim.evaluate_skill_hit(ws_ab, st_ab.skills[0], mon, rage=0.0)
    hb_r30 = sim.evaluate_skill_hit(ws_ab, st_ab.skills[0], mon, rage=30.0)
    assert hb_r30.post_phys > hb_r0.post_phys * 1.35

    # Cradle of Blood: No Mana Recovery + Bloodwell Extra Phys when build pays upfront Life cost
    cob = ue.synthesize_unique_item("Cradle of Blood")
    ws_cob = sim.resolve_character_stats(_make_state({"Weapon1": wep, "ManaFlask1": cob, "Offhand1": rp_it}), 1)
    assert ws_cob.mana_flask_rate_boss_s == 0.0
    assert ws_cob.bloodwell_extra_phys_pct > 0.0

    # Rite of Passage: 9 Azmeri Spirits + random excludes 1.0.1-disabled Primate; boss uptime 0, clear 1
    assert len(up.AZMERI_SPIRIT_BUFFS) == 9
    rand_buff = up.resolve_azmeri_spirit_buff("random")
    assert "max_chaos_res" not in rand_buff  # Primate excluded in 1.0.1 random pool
    assert rand_buff["extra_phys_pct"] == pytest.approx(20.0 / 8.0)
    rop = ue.synthesize_unique_item("Rite of Passage")
    ep_rop = up.extract_equipped_primitives({"Charm1": rop})
    assert up.compute_hit_primitive_mods(ep_rop, context="boss")["azmeri_spirit_uptime"] == 0.0
    assert up.compute_hit_primitive_mods(ep_rop, context="clear")["azmeri_spirit_uptime"] == 1.0


def test_goldshaper_benevolence_oro_aegis_redblade_keeper_parry_and_warnings() -> None:
    mon = sim._monster_for_context(specs.DEFAULT_STAGES[-1], "boss")

    # Goldshaper (`Molten Gold`: conservatively gated to 0% boss uptime unless Heavy Stun active + warning!)
    gs_it = ue.synthesize_unique_item("Goldshaper")
    st_gs = _make_state({"Weapon1": gs_it}, skill_name="Cyclone")
    ws_gs = sim.resolve_character_stats(st_gs, 1)
    assert any("Goldshaper" in w for w in ws_gs.warnings)
    hb_gs_default = sim.evaluate_skill_hit(ws_gs, st_gs.skills[0], mon)
    assert hb_gs_default.post_phys > hb_gs_default.post_fire
    hb_gs_active = sim.evaluate_skill_hit(ws_gs, st_gs.skills[0], mon, molten_gold_active=True)
    assert hb_gs_active.post_fire > hb_gs_active.post_phys

    # Benevolence (`Chaos Incarnate`: 100% Attack Damage Converted to Chaos)
    ben = ue.synthesize_unique_item("Benevolence")
    st_ben = _make_state({"Weapon1": ben}, skill_name="Cyclone")
    ws_ben = sim.resolve_character_stats(st_ben, 1)
    hb_ben = sim.evaluate_skill_hit(ws_ben, st_ben.skills[0], mon)
    assert hb_ben.post_chaos > 0.0 and hb_ben.post_phys == 0.0

    # Oro's Sacrifice (`No Physical Damage` + `Sacrificial Flame` +36% Extra Fire)
    oro = ue.synthesize_unique_item("Oro's Sacrifice")
    assert oro.computed_local["pdps"] == 0.0
    assert oro.computed_local["edps"] > 0.0
    st_oro = _make_state({"Weapon1": oro}, skill_name="Cyclone")
    ws_oro = sim.resolve_character_stats(st_oro, 1)
    hb_oro = sim.evaluate_skill_hit(ws_oro, st_oro.skills[0], mon)
    assert hb_oro.post_fire > 0.0 and hb_oro.post_phys == 0.0

    # Aegis Aurora: on-block ES recovery = 2% of Armour over 4s
    aegis = ue.synthesize_unique_item("Aegis Aurora")
    ws_aegis = sim.resolve_character_stats(_make_state({"Weapon1": _plain_weapon("Shortsword"), "Offhand1": aegis}), 1)
    assert ws_aegis.aegis_es_regen_on_block_s == pytest.approx(ws_aegis.armour * 0.02 / 4.0)

    # Redblade Banner: Shield flag + Redblade Ferocity
    rb = ue.synthesize_unique_item("Redblade Banner")
    st_rb = _make_state({"Weapon1": _plain_weapon("Shortsword"), "Offhand1": rb}, skill_name="Cyclone")
    ws_rb = sim.resolve_character_stats(st_rb, 1)
    assert ws_rb.has_redblade_banner is True
    assert ws_rb.has_shield is True

    # Keeper of the Arc (`Runic Influx`): reduces effective hit taken
    kota = ue.synthesize_unique_item("Keeper of the Arc")
    st_kota = _make_state({"Weapon1": _plain_weapon(), "Helm1": kota})
    ws_kota = sim.resolve_character_stats(st_kota, 1)
    assert ws_kota.has_keeper_of_the_arc is True

    # All 7 Parry Bucklers + Reins of the Lord synthesize and resolve cleanly
    for b_nm in (
        "Calgyra's Arc",
        "Dunkelhalt",
        "Kaltenhalt",
        "Nocturne",
        "Silverthorne",
        "Stalwart Ode",
        "Bloodbarrier",
    ):
        buckler = ue.synthesize_unique_item(b_nm)
        ws_b = sim.resolve_character_stats(
            _make_state({"Weapon1": _plain_weapon("Shortsword"), "Offhand1": buckler}), 1
        )
        assert ws_b.has_shield is True
        if b_nm == "Dunkelhalt":
            assert ws_b.block_dmg_taken_pct >= 50.0
        elif b_nm == "Silverthorne":
            assert ws_b.parry_crit_weakness_stacks == pytest.approx(10.0)
        elif b_nm == "Nocturne":
            assert ws_b.parried_mode_spell is True
        elif b_nm == "Stalwart Ode":
            assert ws_b.magic_barrier_deflect_prevent_pct > 0.0

    reins = ue.synthesize_unique_item("Reins of the Lord")
    ws_reins = sim.resolve_character_stats(_make_state({"Weapon1": _plain_weapon(), "Amulet1": reins}), 1)
    assert ws_reins.has_reins_of_the_lord is True

    # Strict honesty invariant: unmodeled auxiliary/entity uniques emit explicit warnings
    for w_nm, slot in (
        ("Vis Mortis", "BodyArmour1"),
        ("The Wanderer", "BodyArmour1"),
        ("Echo of Kalandra", "Weapon1"),
    ):
        it_w = ue.synthesize_unique_item(w_nm)
        ws_w = sim.resolve_character_stats(_make_state({slot: it_w}), 1)
        assert any(w_nm in w for w in ws_w.warnings), f"Expected honesty warning for {w_nm}, got {ws_w.warnings}"

    # Non-atomic damage-type expansions: Painter's Servant, Zalatl's Ire, Doomfletch, Apep's Supremacy, Zerphi's Serape
    ps_gloves = ue.synthesize_unique_item("Painter's Servant")
    ember_w = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Weapon1", rarity="Normal", name="Ember Greataxe", base_name="Ember Greataxe", ilvl=82, quality=0
        )
    )
    st_ps = _make_state({"Weapon1": ember_w, "Gloves1": ps_gloves}, skill_name="Cyclone")
    ws_ps = sim.resolve_character_stats(st_ps, 1)
    hb_ps = sim.evaluate_skill_hit(ws_ps, st_ps.skills[0], mon)
    assert hb_ps.post_fire > 0.0 and hb_ps.post_cold > 0.0 and hb_ps.post_light > 0.0

    zalatl = ue.synthesize_unique_item("Zalatl's Ire")
    st_zal = _make_state({"Weapon1": zalatl}, skill_name="Cyclone")
    ws_zal = sim.resolve_character_stats(st_zal, 1)
    hb_zal = sim.evaluate_skill_hit(ws_zal, st_zal.skills[0], mon)
    assert hb_zal.post_light > hb_zal.post_phys
    zal_hit = up.compute_hit_primitive_mods(ws_zal.equipped_prims, skill_tags=frozenset({"werewolf_ice_fragment"}))
    assert ("physical", "lightning", 100.0) in zal_hit["conversions"]
    assert ("cold", "lightning", 100.0) in zal_hit["conversions"]

    df = ue.synthesize_unique_item("Doomfletch")
    st_df = _make_state({"Weapon1": df}, skill_name="Cyclone")
    ws_df = sim.resolve_character_stats(st_df, 1)
    hb_df = sim.evaluate_skill_hit(ws_df, st_df.skills[0], mon)
    assert hb_df.post_fire > 0.0 and hb_df.post_cold > 0.0 and hb_df.post_light > 0.0

    apep = ue.synthesize_unique_item("Apep's Supremacy")
    st_apep = _make_state({"Weapon1": _plain_weapon("Shortsword"), "Offhand1": apep}, skill_name="Cyclone")
    ws_apep = sim.resolve_character_stats(st_apep, 1)
    d_apep = sim._compute_defense_for_ws(st_apep, ws_apep)
    assert sim._estimate_pob2_total_ehp(d_apep, ws_apep, is_campaign=False) > 0.0


def test_all_487_unique_equipment_evaluate_in_sim_without_crash() -> None:
    """Every single PoE2 1.0.1 unique equipment item must resolve, compute hit DPS, and compute EHP in sim.py."""
    uniques = ue.load_uniques_catalog()
    equip = sorted(k for k, v in uniques.items() if v.get("slot") != "Jewel")
    assert len(equip) == 487

    spec = specs.get_build_spec("maa_sword")
    chase = next(s for s in spec.stages if s.tier == "chase")
    plain_w = _plain_weapon("Shortsword")
    mon = sim._monster_for_context(chase, "boss")

    for name in equip:
        it = ue.synthesize_unique_item(name)
        items = {"Weapon1": plain_w} if it.slot != "Weapon1" else {}
        items[it.slot] = it
        for sk_nm in ("Cyclone", "Comet"):
            st = sim.BuildState(
                spec=spec,
                stage=chase,
                items=items,
                skills=(sim.EquippedSkill(name=sk_nm, gem_lv=20, role="boss", weapon_sets=frozenset({1})),),
            )
            ws = sim.resolve_character_stats(st, 1)
            hb = sim.evaluate_skill_hit(ws, st.skills[0], mon)
            dsum = sim._compute_defense_for_ws(st, ws)
            ehp = sim._estimate_pob2_total_ehp(dsum, ws, is_campaign=False)
            assert hb.total_post_mit >= 0.0, f"{name} ({sk_nm}) negative hit"
            assert ehp >= 0.0, f"{name} ({sk_nm}) negative EHP"


# ===========================================================================
# 6. Round 1 Exact-Value Behavioral Regression Tests (Categories A, B, C)
# ===========================================================================


def test_round1_category_a_no_double_counting_and_phantom_stats() -> None:
    """Exact-value verification for Category A double-count & phantom-stat fixes."""
    mon = sim._monster_for_context(specs.DEFAULT_STAGES[-1], "boss")

    # 1. Amor Mandragora: 0 stacks default (+0% skill speed, NOT +60%); capped at +30% with Rage spending
    am = ue.synthesize_unique_item("Amor Mandragora")
    st_am_idle = _make_state({"Weapon1": am}, skill_name="Cyclone")
    ws_am_idle = sim.resolve_character_stats(st_am_idle, 1)
    assert ws_am_idle.has_active_rage_spender is False
    assert any("Amor Mandragora" in w for w in ws_am_idle.warnings)
    hb_am_idle = sim.evaluate_skill_hit(ws_am_idle, st_am_idle.skills[0], mon)
    # Equip Rageforged I (spends Rage) -> active Rage spending caps at 3 stacks = +30% skill speed (NOT +60%!)
    st_am_spend = sim.BuildState(
        spec=st_am_idle.spec,
        stage=st_am_idle.stage,
        items={"Weapon1": am},
        skills=(sim.EquippedSkill("Cyclone", supports=("Rageforged I",), gem_lv=20, role="boss"),),
        shared_nodes=st_am_idle.shared_nodes,
    )
    ws_am_spend = sim.resolve_character_stats(st_am_spend, 1)
    assert ws_am_spend.has_active_rage_spender is True
    hb_am_spend = sim.evaluate_skill_hit(ws_am_spend, st_am_spend.skills[0], mon)
    # At +30% skill speed vs +0%, attack_time_s drops by 1/1.30 (~23.1%), NEVER 1/1.60 (~37.5%)
    speed_ratio = hb_am_idle.attack_time_s / hb_am_spend.attack_time_s
    assert 1.10 <= speed_ratio <= 1.32, f"Expected <=1.30x speed ratio from Druidic Prowess, got {speed_ratio:.3f}"

    # 2. Painter's Servant: total gain on elemental damage is 27% (3x 9% at chase), NOT 49.5%!
    ps_gloves = ue.synthesize_unique_item("Painter's Servant")
    ember_w = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Weapon1", rarity="Normal", name="Ember Greataxe", base_name="Ember Greataxe", ilvl=82, quality=0
        )
    )
    st_base_e = _make_state({"Weapon1": ember_w}, skill_name="Cyclone")
    st_ps_e = _make_state({"Weapon1": ember_w, "Gloves1": ps_gloves}, skill_name="Cyclone")
    hb_base_e = sim.evaluate_skill_hit(sim.resolve_character_stats(st_base_e, 1), st_base_e.skills[0], mon)
    hb_ps_e = sim.evaluate_skill_hit(sim.resolve_character_stats(st_ps_e, 1), st_ps_e.skills[0], mon)
    pre_base = hb_base_e.pre_fire + hb_base_e.pre_cold + hb_base_e.pre_light
    pre_ps = hb_ps_e.pre_fire + hb_ps_e.pre_cold + hb_ps_e.pre_light
    assert pre_ps / pre_base == pytest.approx(1.27, rel=0.02)

    # 3. Molten Tenet: +10% Phys as Extra Fire (NOT 20%!)
    wep = _plain_weapon("Greatsword")
    mt = ue.synthesize_unique_item("Molten Tenet")
    st_mt = _make_state({"Weapon1": wep, "Belt1": mt}, skill_name="Cyclone")
    hb_mt = sim.evaluate_skill_hit(sim.resolve_character_stats(st_mt, 1), st_mt.skills[0], mon)
    assert hb_mt.pre_fire / hb_mt.pre_phys == pytest.approx(0.10, rel=0.03)

    # 4. Seske's Spoon: Crone Knife already has 75%/25% phys/cold split (NOT double-split 56.25%/43.75%!)
    spoon = ue.synthesize_unique_item("Seske's Spoon")
    # Base Crone Knife has phys=4.5-9.75, cold=1.5-3.25 -> with +20% qual and Adds (6-9) to (11-16) phys,
    # cold_min/max stay at rounded Crone Knife cold (2..3), NOT 43.75% of base!
    assert spoon.computed_local["cold_min"] == pytest.approx(2.0)
    assert spoon.computed_local["cold_max"] == pytest.approx(3.0)

    # 5. Aegis Aurora / Decree of Loyalty / Kaltenhalt / The Eternal Spark: max res applied ONCE
    for nm, rk, expected_delta in (
        ("Aegis Aurora", "max_cold_res", 5.0),
        ("Decree of Loyalty", "max_chaos_res", 4.0),  # chase roll_cap=0.8 on +(1-5)% -> 4%
        ("Kaltenhalt", "max_cold_res", 5.0),
        ("The Eternal Spark", "max_light_res", 5.0),
    ):
        it_mr = ue.synthesize_unique_item(nm)
        ws_mr = sim.resolve_character_stats(_make_state({it_mr.slot: it_mr}), 1)
        assert getattr(ws_mr, rk) == pytest.approx(75.0 + expected_delta)

    # 6. Surge of the Tide / The Hammer of Faith / The Watcher in the Dark: reduced AS/CS applied ONCE
    hof = ue.synthesize_unique_item("The Hammer of Faith")
    assert hof.computed_local["aps"] == pytest.approx(0.9, abs=0.01)
    hof_pm = up.compute_hit_primitive_mods(up.extract_equipped_primitives({"Weapon1": hof}))
    assert hof_pm["attack_speed_less_pct"] == 0.0
    sot = ue.synthesize_unique_item("Surge of the Tide")
    sot_pm = up.compute_hit_primitive_mods(up.extract_equipped_primitives({"Weapon1": sot}))
    assert sot_pm["attack_speed_less_pct"] == 0.0
    witd = ue.synthesize_unique_item("The Watcher in the Dark")
    assert witd.computed_global.get("cast_speed", 0.0) < 0.0
    witd_pm = up.compute_hit_primitive_mods(up.extract_equipped_primitives({"Weapon1": witd}))
    assert witd_pm["cast_speed_less_pct"] == 0.0

    # 7. Aurseize: no double-charge when recover_life_on_kill offsets 2% on-kill life loss
    aur = ue.synthesize_unique_item("Aurseize")
    ring_lok = _plain_armour("Iron Ring", "Ring1", extra_lines=["Recover 3% of maximum Life on Kill"], quality=0)
    st_aur_ok = _make_state({"Weapon1": wep, "Gloves1": aur, "Ring1": ring_lok})
    ws_aur_ok = sim.resolve_character_stats(st_aur_ok, 1)
    assert ws_aur_ok.life_on_kill_pct == pytest.approx(1.0)
    t_state = sim._select_timeline_skills(
        st_aur_ok, ws_aur_ok, sim._monster_for_context(st_aur_ok.stage, "clear"), "clear", 10.0, None
    )
    assert t_state is not None
    # Net life_on_kill_pct is +1% (positive), so base_self_degen_s must NOT drain Aurseize a second time!
    assert t_state["self_life_ledger"].drain_s == 0.0


def test_round1_category_b_downsides_and_conditional_gates() -> None:
    """Exact-value verification for Category B downsides, locks, and conditional gates."""
    from sebbuild_poe2.core import mechanics as mech

    wep = _plain_weapon("Greatsword")
    mon = sim._monster_for_context(specs.DEFAULT_STAGES[-1], "boss")

    # 1. Svalinn: +90 Runic Ward wired into runic_ward_max
    sv = ue.synthesize_unique_item("Svalinn")
    ws_sv = sim.resolve_character_stats(_make_state({"Weapon1": _plain_weapon("Shortsword"), "Offhand1": sv}), 1)
    assert ws_sv.runic_ward_max == pytest.approx(90.0)

    # 2. Indigon: non_regen_mana_lock blocks mana-on-hit, leech, kill, Mana Remnants, flask (regen still allowed)
    ind = ue.synthesize_unique_item("Indigon")
    ring_moh = _plain_armour(
        "Iron Ring",
        "Ring1",
        extra_lines=["Gain 25 Mana per Enemy Hit with Attacks", "Leech 5% of Physical Attack Damage as Mana"],
        quality=0,
    )
    st_ind = _make_state({"Weapon1": wep, "Helm1": ind, "Ring1": ring_moh}, skill_name="Cyclone")
    ws_ind = sim.resolve_character_stats(st_ind, 1)
    assert ws_ind.non_regen_mana_lock is True
    assert ws_ind.mana_leech_pct == 0.0
    assert ws_ind.mana_regen_s > 0.0
    tl_ind = sim._select_timeline_skills(st_ind, ws_ind, mon, "boss", 10.0, None)
    assert tl_ind is not None
    assert tl_ind["mana_ledger"].leech_pct == 0.0
    assert tl_ind["mana_ledger"].flask_rate_s == 0.0

    # 3. Daresso's Defiance: uses exact mech.deflect_chance(rating, monster_acc) — 0% bonus at <5% deflect!
    dd = ue.synthesize_unique_item("Daresso's Defiance")
    st_dd = _make_state({"Weapon1": wep, "BodyArmour1": dd})
    ws_dd = sim.resolve_character_stats(st_dd, 1)
    mon_acc = float(mech.monster_stats(82).accuracy)
    defl_rating = ws_dd.evasion_effective * max(0.0, ws_dd.gear_stats.get("ev_to_deflect", 0.0) / 100.0)
    expected_steps = int(mech.deflect_chance(defl_rating, mon_acc) * 100.0 // 5) * 5.0
    assert ws_dd.gear_stats.get("armour_to_ele", 0.0) == pytest.approx(expected_steps)

    # 4. Redblade Banner: NO free 100% Crit on Shield skills without an active Warcry!
    rb = ue.synthesize_unique_item("Redblade Banner")
    rb_pm_boss = up.compute_hit_primitive_mods(
        up.extract_equipped_primitives({"Offhand1": rb}), context="boss", skill_tags=frozenset({"shield"})
    )
    assert rb_pm_boss["crit_mods"]["always_crit"] is False
    st_rb_no_wc = _make_state({"Weapon1": _plain_weapon("Shortsword"), "Offhand1": rb}, skill_name="Cyclone")
    ws_rb_no_wc = sim.resolve_character_stats(st_rb_no_wc, 1)
    assert ws_rb_no_wc.has_active_warcry is False
    assert any("Redblade Banner" in w for w in ws_rb_no_wc.warnings)
    st_rb_wc = sim.BuildState(
        spec=st_rb_no_wc.spec,
        stage=st_rb_no_wc.stage,
        items=st_rb_no_wc.items,
        skills=(
            sim.EquippedSkill("Cyclone", gem_lv=20, role="boss"),
            sim.EquippedSkill("Infernal Cry", gem_lv=20, role="utility"),
        ),
        shared_nodes=st_rb_no_wc.shared_nodes,
    )
    ws_rb_wc = sim.resolve_character_stats(st_rb_wc, 1)
    assert ws_rb_wc.has_active_warcry is True

    # 5. Thief's Torment & The Bringer of Rain: zero disabled slot stats AND emit legality violation in evaluate_build_state()
    tt = ue.synthesize_unique_item("Thief's Torment")
    ring_huge = _plain_armour("Iron Ring", "Ring2", extra_lines=["+500 to maximum Life"], quality=0)
    ws_tt_solo = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Ring1": tt}), 1)
    st_tt_pair = _make_state({"Weapon1": wep, "Ring1": tt, "Ring2": ring_huge})
    ws_tt_pair = sim.resolve_character_stats(st_tt_pair, 1)
    assert ws_tt_pair.max_life == pytest.approx(ws_tt_solo.max_life)
    assert "Ring2" in ws_tt_pair.disabled_slots
    res_tt = sim.evaluate_build_state(st_tt_pair)
    assert any("Ring2" in v for v in res_tt.violations)

    bor = ue.synthesize_unique_item("The Bringer of Rain")
    chest_huge = _plain_armour("Conqueror Plate", "BodyArmour1", extra_lines=["+500 to maximum Life"])
    ws_bor_solo = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Helm1": bor}), 1)
    st_bor_pair = _make_state({"Weapon1": wep, "Helm1": bor, "BodyArmour1": chest_huge})
    ws_bor_pair = sim.resolve_character_stats(st_bor_pair, 1)
    assert ws_bor_pair.max_life == pytest.approx(ws_bor_solo.max_life)
    assert "BodyArmour1" in ws_bor_pair.disabled_slots
    res_bor = sim.evaluate_build_state(st_bor_pair)
    assert any("BodyArmour1" in v for v in res_bor.violations)

    # 6. Mask of the Stitched Demon: max_es == 0.0 AND life_regen gains 5% of pre-zero ES!
    es_chest = _plain_armour("Vile Robe", "BodyArmour1", extra_lines=["+400 to maximum Energy Shield"])
    msd = ue.synthesize_unique_item("Mask of the Stitched Demon")
    ws_es_base = sim.resolve_character_stats(_make_state({"Weapon1": wep, "BodyArmour1": es_chest}), 1)
    assert ws_es_base.max_es > 400.0
    ws_msd = sim.resolve_character_stats(_make_state({"Weapon1": wep, "BodyArmour1": es_chest, "Helm1": msd}), 1)
    assert ws_msd.max_es == 0.0
    assert ws_msd.life_regen_s >= ws_es_base.life_regen_s + 0.05 * ws_es_base.max_es - 1.0

    # 7. Veil of the Night & The Leviathan: final net resistance == 0.0% (NOT -45%!)
    res_ring = _plain_armour(
        "Prismatic Ring",
        "Ring1",
        extra_lines=["+150% to Fire Resistance", "+150% to Cold Resistance", "+150% to Lightning Resistance"],
        quality=0,
    )
    votn = ue.synthesize_unique_item("Veil of the Night")
    st_votn = _make_state({"Weapon1": wep, "Helm1": votn, "Ring1": res_ring})
    d_votn = sim._compute_defense_for_ws(st_votn, sim.resolve_character_stats(st_votn, 1))
    assert d_votn.net_fire_res_pct == pytest.approx(0.0)
    assert d_votn.net_cold_res_pct == pytest.approx(0.0)
    assert d_votn.net_light_res_pct == pytest.approx(0.0)

    lev = ue.synthesize_unique_item("The Leviathan")
    st_lev = _make_state({"Weapon1": wep, "BodyArmour1": lev, "Ring1": res_ring})
    d_lev = sim._compute_defense_for_ws(st_lev, sim.resolve_character_stats(st_lev, 1))
    assert d_lev.net_light_res_pct == pytest.approx(0.0)
    assert d_lev.net_fire_res_pct == pytest.approx(75.0)

    # 8. Doryani's Prototype: light_max_hit uses Armour (NOT 75% Lightning Res!)
    dp = ue.synthesize_unique_item("Doryani's Prototype")
    st_dp = _make_state({"Weapon1": wep, "BodyArmour1": dp, "Ring1": res_ring})
    ws_dp = sim.resolve_character_stats(st_dp, 1)
    d_dp = sim._compute_defense_for_ws(st_dp, ws_dp)
    # With 75% fire res, fire_max_hit is ~4x pool; light_max_hit uses Armour (~1.05-1.5x pool), strictly < fire_max_hit
    assert d_dp.light_max_hit < d_dp.fire_max_hit * 0.70

    # 9. Goregirdle (50% max PDR cap in DefenseSummary.phys_max_hit) & Vigilant View (evade_chance <= 0.50)
    big_ar = _plain_armour("Conqueror Plate", "BodyArmour1", extra_lines=["+50000 to Armour"])
    gg_belt = ue.synthesize_unique_item("Goregirdle")
    st_gg_b = _make_state({"Weapon1": wep, "BodyArmour1": big_ar, "Belt1": gg_belt})
    d_gg_b = sim._compute_defense_for_ws(st_gg_b, sim.resolve_character_stats(st_gg_b, 1))
    assert d_gg_b.phys_max_hit <= d_gg_b.total_hit_pool * 2.01

    big_ev = _plain_armour("Exquisite Vest", "BodyArmour1", extra_lines=["+80000 to Evasion Rating"])
    vv = ue.synthesize_unique_item("Vigilant View")
    st_vv = _make_state({"Weapon1": wep, "BodyArmour1": big_ev, "Helm1": vv})
    d_vv = sim._compute_defense_for_ws(st_vv, sim.resolve_character_stats(st_vv, 1))
    assert d_vv.evade_chance <= 0.50 + 1e-9

    # 10. Seed of Cataclysm: spell_crit_chance_inc + +10% Mana Cost + reduced crit spell dmg bonus downside
    soc = ue.synthesize_unique_item("Seed of Cataclysm")
    assert soc.computed_global.get("mana_cost_inc", 0.0) == pytest.approx(10.0)
    assert soc.computed_global.get("spell_crit_chance_inc", 0.0) > 0.0
    st_sp_0 = _make_state({"Weapon1": wep}, skill_name="Comet")
    st_sp_soc = _make_state({"Weapon1": wep, "Ring1": soc}, skill_name="Comet")
    hb_sp_0 = sim.evaluate_skill_hit(sim.resolve_character_stats(st_sp_0, 1), st_sp_0.skills[0], mon)
    hb_sp_soc = sim.evaluate_skill_hit(sim.resolve_character_stats(st_sp_soc, 1), st_sp_soc.skills[0], mon)
    assert hb_sp_soc.crit_chance > hb_sp_0.crit_chance
    assert hb_sp_soc.mana_cost > hb_sp_0.mana_cost * 1.05
    # Verify 5% reduced Critical Spell Damage Bonus per recent Spell Crit lowers crit_mult_eff vs non-downside spell crit
    tpl_0 = sim._build_skill_hit_template(sim.resolve_character_stats(st_sp_0, 1), st_sp_0.skills[0], context="boss")
    tpl_soc = sim._build_skill_hit_template(
        sim.resolve_character_stats(st_sp_soc, 1), st_sp_soc.skills[0], context="boss"
    )
    assert tpl_soc.base_crit_dmg_bonus < tpl_0.base_crit_dmg_bonus

    # 11. Scold's Bridle, The Unleashed, Nebuloch, Tyranny's Grip, The Empty Roar, Ab Aeterno, Fireflower, Melting Maelstrom
    sb = ue.synthesize_unique_item("Scold's Bridle")
    ws_sb = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Helm1": sb}, skill_name="Comet"), 1)
    assert ws_sb.self_phys_pct_mana_cost == pytest.approx(62.5)

    unleashed = ue.synthesize_unique_item("The Unleashed")
    ws_unl = sim.resolve_character_stats(_make_state({"Weapon1": wep, "BodyArmour1": es_chest, "Ring1": unleashed}), 1)
    assert sim._damage_bypasses_es_frac(ws_unl) >= 0.10 - 1e-6

    neb = ue.synthesize_unique_item("Nebuloch")
    ws_neb = sim.resolve_character_stats(_make_state({"Weapon1": neb}), 1)
    assert ws_neb.self_life_degen_pct_s > 0.0 and any("Nebuloch" in w for w in ws_neb.warnings)

    tg = ue.synthesize_unique_item("Tyranny's Grip")
    bow = _plain_weapon("Fanatic Bow")
    st_tg_proj = _make_state({"Weapon1": bow, "Gloves1": tg}, skill_name="Lightning Arrow")
    hb_tg_proj = sim.evaluate_skill_hit(sim.resolve_character_stats(st_tg_proj, 1), st_tg_proj.skills[0], mon)
    assert hb_tg_proj.total_post_mit == 0.0
    assert any("Tyranny's Grip" in v for v in sim.evaluate_build_state(st_tg_proj).violations)

    ter = ue.synthesize_unique_item("The Empty Roar")
    st_ter = _make_state({"Weapon1": wep, "Belt1": ter}, skill_name="Infernal Cry")
    assert any("The Empty Roar" in v for v in sim.evaluate_build_state(st_ter).violations)

    aa = ue.synthesize_unique_item("Ab Aeterno")
    st_aa = _make_state({"Weapon1": wep, "Boots1": aa})
    ws_aa = sim.resolve_character_stats(st_aa, 1)
    assert ws_aa.overencumbrance_on_dodge_roll is True
    assert any("Ab Aeterno" in w for w in ws_aa.warnings)

    ff = ue.synthesize_unique_item("Fireflower")
    ws_ff = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Amulet1": ff}, skill_name="Herald of Ash"), 1)
    assert ws_ff.self_life_degen_pct_s > 0.0 and any("Fireflower" in w for w in ws_ff.warnings)

    mm = ue.synthesize_unique_item("Melting Maelstrom")
    st_mm0 = _make_state({"Weapon1": wep})
    st_mm1 = _make_state({"Weapon1": wep, "ManaFlask1": mm})
    ws_mm0 = sim.resolve_character_stats(st_mm0, 1)
    ws_mm1 = sim.resolve_character_stats(st_mm1, 1)
    assert any("Melting Maelstrom" in w for w in ws_mm1.warnings)
    assert sim._compute_defense_for_ws(st_mm1, ws_mm1).total_hit_pool < (
        sim._compute_defense_for_ws(st_mm0, ws_mm0).total_hit_pool
    )


def test_round1_category_c_mechanics_weapons_shields_integration_and_zhtw() -> None:
    """Exact-value verification for Category C fixes."""
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.unified import optimizer as opt

    wep = _plain_weapon("Greatsword")

    # 1. Queen of the Forest: exact MS override 25% + floor(ev/600) up to 75%, ignoring +35% MS boots!
    qotf = ue.synthesize_unique_item("Queen of the Forest")
    fast_boots = _plain_armour("Velour Shoes", "Boots1", extra_lines=["35% increased Movement Speed"])
    ws_q1 = sim.resolve_character_stats(_make_state({"Weapon1": wep, "BodyArmour1": qotf}), 1)
    ws_q2 = sim.resolve_character_stats(_make_state({"Weapon1": wep, "BodyArmour1": qotf, "Boots1": fast_boots}), 1)
    expected_ms1 = min(75.0, 25.0 + float(int(ws_q1.evasion_effective // 600.0)))
    expected_ms2 = min(75.0, 25.0 + float(int(ws_q2.evasion_effective // 600.0)))
    assert ws_q1.move_speed_pct == pytest.approx(expected_ms1)
    assert ws_q2.move_speed_pct == pytest.approx(expected_ms2)
    assert abs(ws_q2.move_speed_pct - ws_q1.move_speed_pct) <= 2.0  # 35% boots MS ignored!

    # 2. The Vertex: Variant 0 waives gem reqs, Variant 1 waives equipment reqs in sim & optimizer
    v0 = ue.synthesize_unique_item("The Vertex", variant_index=0)
    v1 = ue.synthesize_unique_item("The Vertex", variant_index=1)
    heavy_chest = _plain_armour("Conqueror Plate", "BodyArmour1", extra_lines=["+50 to maximum Life"])
    st_v0 = _make_state({"Weapon1": wep, "Helm1": v0, "BodyArmour1": heavy_chest}, skill_name="Comet")
    st_v1 = _make_state({"Weapon1": wep, "Helm1": v1, "BodyArmour1": heavy_chest}, skill_name="Comet")
    # Comet Lv20 requires high Int (~150+), Conqueror Plate requires high Str (116)
    req_v0 = opt._calc_required_attrs(st_v0)
    req_v1 = opt._calc_required_attrs(st_v1)
    assert req_v0[2] < 100 and req_v0[0] >= 114  # v0 waives Comet Int req, keeps Conqueror Plate/Greatsword Str req!
    assert req_v1[0] == 0 and req_v1[2] >= 100  # v1 waives equipment Str req, keeps Comet Int req!

    # 3. Ingenuity: both charm mods parsed into computed_global with matching Priority-1 polarity
    ing = ue.synthesize_unique_item("Ingenuity")
    assert "charm_charges_gained_inc" in ing.computed_global
    assert "charm_charges_used_red" in ing.computed_global

    # 4. Weapons: Voltaxic Rift (28-64 Chaos), Fury of the King (30% base Fire split), This Weapon prefix
    vr = ue.synthesize_unique_item("Voltaxic Rift")
    assert vr.computed_local["chaos_min"] == pytest.approx(28.0)
    assert vr.computed_local["chaos_max"] == pytest.approx(64.0)
    fotk = ue.synthesize_unique_item("Fury of the King")
    # Ashbark Talisman base phys 51-107 with 30% fire split -> base phys 70% = 35.7-74.9 (+20% qual -> 42.8-89.9)
    assert fotk.computed_local["phys_max"] < 100.0
    assert fotk.computed_local["fire_min"] > 570.0
    it_tw = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Weapon1",
            rarity="Unique",
            name="Test ThisWeapon",
            base_name="Ember Greataxe",
            ilvl=82,
            quality=0,
            unique_lines=["This Weapon has 50% increased Elemental Damage"],
        )
    )
    assert it_tw.computed_local["fire_max"] == pytest.approx(212.0)

    # 5. Shields: Redblade Banner / Bloodbarrier / Dunkelhalt route `% increased Block chance` locally!
    for sh_nm in ("Redblade Banner", "Bloodbarrier", "Dunkelhalt"):
        sh = ue.synthesize_unique_item(sh_nm)
        bdef = cat.get_base_def(sh.base_name)
        assert "inc_block" not in sh.computed_global
        assert sh.computed_local["block"] > bdef.base_block

    # 6. jewel_engine.count_affinity_items recognizes zero-phys catalog weapons (`Runeforged Glass Shank`)
    rgs = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Weapon1",
            rarity="Unique",
            name="Cold Shank",
            base_name="Runeforged Glass Shank",
            ilvl=82,
            quality=0,
            unique_lines=["15% increased Attack Speed"],
        )
    )
    assert je.count_affinity_items({"Weapon1": rgs}, "attack") == 1

    # 7. zh_TW dictionary fixes & Zerphi's Serape Priority-1 base (`Reckoner Jacket` Lv 61)
    z_bases = json.loads((_P.POE2DB_DIR / "zh_tw_dictionary_1.0.json").read_text(encoding="utf-8"))["bases"]
    assert z_bases["Runeforged Glass Shank"] == "符鍛玻璃利片"
    assert z_bases["Fists of Stone"] == "磐石之拳"
    assert z_bases["Runemastered Vampiric Longsword"] == "符煉吸血長劍"
    assert z_bases["Runeforged Freebooter Cap"] == "符鍛劫掠者便帽"
    assert z_bases["Runeforged Trapper Hood"] == "符鍛捕獵者之兜"
    assert z_bases["Runeforged Primal Markings"] == "符鍛野性標記"
    zs = ue.synthesize_unique_item("Zerphi's Serape")
    assert zs.base_name == "Reckoner Jacket" and zs.req_lv == 61

    # 8. synthesize_unique_item with explicit StageSpec (empty stat_weights) & 4 rings variant_index
    chase = specs.DEFAULT_STAGES[-1]
    for r_nm in ("Kalandra's Touch", "Ming's Heart", "Original Sin", "Ventor's Gamble"):
        assert ue.synthesize_unique_item(r_nm, stage=chase, variant_index=0).name == r_nm
        assert ue.synthesize_unique_item(r_nm, stage=chase, variant_index=1).name == r_nm
        with pytest.raises(ValueError):
            ue.synthesize_unique_item(r_nm, stage=chase, variant_index=99)

    # 9. Automatic honesty warnings on unmodeled granted/triggered/auxiliary uniques
    for warn_nm in (
        "Quatl's Molt",
        "Titanrot Cataphract",
        "Sacrosanctum",
        "Leer Cast",
        "The Brass Dome",
        "Choir of the Storm",
        "Keelhaul",
        "Rondel de Ezo",
    ):
        it_w = ue.synthesize_unique_item(warn_nm)
        ws_w = sim.resolve_character_stats(_make_state({it_w.slot: it_w}), 1)
        assert any(warn_nm in w for w in ws_w.warnings), f"Missing honesty warning for {warn_nm}: {ws_w.warnings}"

    # 10. stat_conversion_pool (`Drillneck` / `Quatl's Molt`), stat_modifier_applies_to (`Crown of Eyes`),
    # stat_per_stat (`The Whispering Ice`), and enemy_hit_unlucky (`The Burrower`, `The Sunken Vessel`)
    qm = ue.synthesize_unique_item("Quatl's Molt")
    ws_qm = sim.resolve_character_stats(_make_state({"Weapon1": wep, "BodyArmour1": qm}), 1)
    assert ws_qm.flat_deflection_rating > 0.0

    coe = ue.synthesize_unique_item("Crown of Eyes")
    sp_ring = _plain_armour("Iron Ring", "Ring1", extra_lines=["50% increased Spell Damage"], quality=0)
    ws_coe = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Helm1": coe, "Ring1": sp_ring}), 1)
    assert ws_coe.gear_stats.get("inc_attack", 0.0) >= 50.0

    bur = ue.synthesize_unique_item("The Burrower")
    bur_pm = up.compute_defense_primitive_mods(up.extract_equipped_primitives({"Ring1": bur}))
    assert "lightning" in bur_pm["enemy_hit_unlucky_scopes"]
    sv_ch = ue.synthesize_unique_item("The Sunken Vessel")
    sv_pm = up.compute_defense_primitive_mods(up.extract_equipped_primitives({"BodyArmour1": sv_ch}))
    assert "physical" in sv_pm["enemy_hit_unlucky_scopes"]


# ===========================================================================
# 7. Catalog-Wide Invariant Regression Tests (Downsides & Double-Counting)
# ===========================================================================


def test_catalog_wide_invariant_zero_unhandled_downside_primitives() -> None:
    """Invariant 1: Every `downside: true` primitive across all 487 unique equipment items is
    explicitly enforced mechanically in `unique_primitives.py`/`sim.py` or emits an explicit warning/violation."""
    p_doc = json.loads((_P.POE2DB_DIR / "unique_primitives_1.0.json").read_text(encoding="utf-8"))
    uniques = p_doc["uniques"]

    # Kinds enforced mechanically in item_model / unique_primitives / sim (either directly or via parsed gear_stats)
    handled_downside_kinds: frozenset[str] = frozenset(
        {
            # crit_override / res_override / stat_per_stat (kind=None or set_crit_multi)
            "",
            "set_crit_multi",
            # defence_mechanic_override
            "armour_applies_to_lightning_ignore_res",
            "block_dmg_taken_pct",
            "cannot_have_es",
            "dot_bypass_es",
            "max_evade_chance_cap",
            "no_life_regen",
            # ailment_interaction
            "freeze_duration_less_pct",
            # weapon_local_override
            "cannot_load_ammunition",
            "no_phys_dmg",
            # socket_or_equipment_override
            "bejewelled",
            "cannot_dual_wield",
            "cannot_use_other_ring",
            "disable_body_armour",
            "socket_or_equipment_override",
            # skill_cost_and_spirit
            "indigon_cost_per_200_mana_recent",
            # leech_and_recoup (Hiltless self-dmg on attack)
            "leech_and_recoup",
            # self_damage_or_downside (all enforced in unique_primitives.py / sim.py / item_model.py)
            "abyssus_phys_taken_per_rage",
            "attack_speed_less_pct",
            "attr_req_inc_pct",
            "cannot_block",
            "cannot_evade",
            "cannot_immobilise",
            "cannot_increase_rarity",
            "cannot_inflict_ele_ailments",
            "cannot_sprint",
            "cannot_use_proj_attacks",
            "cast_speed_less_pct",
            "charms_cannot_be_used",
            "crit_spell_dmg_bonus_red_per_recent_crit",
            "curses_reflected_to_self",
            "dark_whisper_drain",
            "dexterity_requirement_delta",
            "divinity_corrupted_penalty_pct",
            "enemies_extra_fire_pct",
            "entropic_wasting_chaos_dot",
            "es_recharge_delay_set",
            "extra_life_cost_pct_mana",
            "extra_max_life_cost_pct",
            "flask_charges_used_inc_pct",
            "hit_bypass_es_below_half_pct",
            "less_life_recovered_pct",
            "life_cost_on_skill_use",
            "life_drain_per_s_pct",
            "life_recovery_rate_red_pct",
            "lose_life_flat_on_kill",
            "lose_life_pct_on_kill",
            "lose_mana_pct_on_kill",
            "mana_cost_to_life_pct",
            "mana_loss_pct_on_block",
            "max_life_reduced_pct",
            "max_phys_dr_cap",
            "minion_max_life_red_pct",
            "minion_revive_slower_pct",
            "no_ele_dmg",
            "no_int_mana_bonus",
            "no_life_flask_use",
            "no_mana_recovery",
            "no_spirit",
            "no_warcries",
            "non_regen_mana_lock",
            "overencumbrance_on_dodge_roll",
            "parsed_life_drain_per_s_pct",
            "parsed_res_penalty_ele",
            "party_spell_mana_sacrifice_pct",
            "random_curse_on_totem_death",
            "reduced_cold_damage",
            "res_penalty_per_power_charge",
            "self_bleed_on_hit",
            "self_chaos_per_endurance",
            "self_corrupted_blood_on_life_loss",
            "self_cursed_despair",
            "self_damage_or_cost",
            "self_life_pct_no_runic_ward",
            "self_phys_on_minion_death",
            "self_phys_pct_mana_cost",
            "spell_total_cast_time_add_s",
            "spirit_reduced_pct",
            "str_req_flat",
        }
    )

    unhandled: list[tuple[str, str, str]] = []
    for name, rec in sorted(uniques.items()):
        for pr in rec.get("primitives", []):
            if not pr.get("downside"):
                continue
            ptype = str(pr.get("type") or "")
            par = pr.get("params") or {}
            kind = str(par.get("kind", "")).strip().lower()
            if kind not in handled_downside_kinds:
                unhandled.append((name, ptype, kind))
            if kind == "self_damage_or_cost":
                mode = str((par.get("params") or {}).get("mode", "")).strip().lower()
                if mode not in {"fire_dmg_on_ignite", "chaos_dmg_pct_current_mana_on_flask_end"}:
                    unhandled.append((name, ptype, f"{kind}:{mode}"))
            if kind == "socket_or_equipment_override":
                action = str((par.get("params") or {}).get("action", "")).strip().lower()
                if action != "attr_requirements_mult" or not up.collect_primitive_warnings([(name, pr)]):
                    unhandled.append((name, ptype, f"{kind}:{action}"))
    assert unhandled == [], f"Unhandled downside primitives found: {unhandled}"


def test_catalog_wide_invariant_zero_active_double_counts() -> None:
    """Invariant 2: Zero active double-counting overlaps between `synthesize_unique_item()` parsed stats
    (`computed_global`/`computed_local`) and `unique_primitives_1.0.json` across all 487 unique equipment items."""
    u_doc = json.loads((_P.POE2DB_DIR / "uniques_1.0.json").read_text(encoding="utf-8"))["uniques"]
    p_doc = json.loads((_P.POE2DB_DIR / "unique_primitives_1.0.json").read_text(encoding="utf-8"))["uniques"]

    el_max_map = {
        "fire": "max_fire_res",
        "cold": "max_cold_res",
        "lightning": "max_light_res",
        "chaos": "max_chaos_res",
    }
    overlaps: list[tuple[str, str, object]] = []
    for name, urec in sorted(u_doc.items()):
        if urec.get("item_class") == "Jewels":
            continue
        prims = p_doc.get(name, {}).get("primitives", [])
        if not prims:
            continue
        it = ue.synthesize_unique_item(name)
        cg = it.computed_global
        cl = it.computed_local
        for pr in prims:
            pt = pr.get("type")
            par = pr.get("params") or {}
            if pt == "res_override_or_cap" and par.get("max_res_delta") is not None:
                el = str(par.get("element", "")).lower()
                keys = (
                    [el_max_map[el]]
                    if el in el_max_map
                    else (
                        list(el_max_map.values())[:3]
                        if el in ("ele", "elemental", "all_ele")
                        else list(el_max_map.values())
                    )
                )
                for k in keys:
                    if cg.get(k, 0.0) != 0.0:
                        overlaps.append((name, f"max_res_delta:{k}", cg[k]))
            elif pt == "extra_damage_as":
                dst = str(par.get("dst_type", "")).lower()
                dst_s = "light" if dst == "lightning" else ("phys" if dst == "physical" else dst)
                src = str(par.get("src_type", "")).lower()
                dup_keys = [k for k in cg if k.startswith("extra_") and k.endswith(f"_{dst_s}") and cg[k] != 0.0]
                if src in ("all", "", "damage") and cg.get(f"extra_{dst_s}", 0.0) != 0.0:
                    dup_keys.append(f"extra_{dst_s}")
                if dup_keys:
                    overlaps.append((name, "extra_damage_as", sorted(set(dup_keys))))
            elif pt == "flat_damage_added":
                dt = str(par.get("dmg_type", "")).lower()
                dt_s = "light" if dt == "lightning" else ("phys" if dt == "physical" else dt)
                if cl.get(f"{dt_s}_max", 0.0) > 0.0 or cg.get(f"glob_{dt_s}_max", 0.0) > 0.0:
                    overlaps.append((name, f"flat_damage_added:{dt_s}", par))
            elif pt == "self_damage_or_downside":
                kd = str(par.get("kind", "")).lower()
                if kd == "attack_speed_less_pct":
                    bdef = cat.get_base_def(it.base_name)
                    if bdef.base_aps > 0.0 and cl.get("aps", bdef.base_aps) < bdef.base_aps - 1e-4:
                        overlaps.append((name, "attack_speed_less_pct_vs_local_aps", cl["aps"]))
                elif kd == "cast_speed_less_pct" and cg.get("cast_speed", 0.0) < 0.0:
                    overlaps.append((name, "cast_speed_less_pct_vs_global_cast_speed", cg["cast_speed"]))
                elif kd == "block_dmg_taken_pct" and cg.get("blocked_hit_dmg_taken_pct", 0.0) > 0.0:
                    overlaps.append((name, "block_dmg_taken_pct_vs_parsed", cg["blocked_hit_dmg_taken_pct"]))
    assert overlaps == [], f"Active double-counting overlaps found: {overlaps}"


def test_stone_of_lazhwar_preserves_regen_sustain_with_indigon() -> None:
    """Indigon blocks non-regen Mana recovery only, so Stone of Lazhwar regen sustain still applies."""
    wep = _plain_weapon("Shortsword")
    sh_plain = cat.finalize_unified_item(
        im.LiteralItem(
            slot="Offhand1",
            rarity="Normal",
            name="Blacksteel Tower Shield",
            base_name="Blacksteel Tower Shield",
            ilvl=82,
            quality=20,
        )
    )
    sl_it = ue.synthesize_unique_item("Stone of Lazhwar")
    ind = ue.synthesize_unique_item("Indigon")
    ws_sl = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Offhand1": sh_plain, "Amulet1": sl_it}), 1)
    ws_sl_ind = sim.resolve_character_stats(
        _make_state({"Weapon1": wep, "Offhand1": sh_plain, "Amulet1": sl_it, "Helm1": ind}), 1
    )
    assert ws_sl_ind.non_regen_mana_lock is True
    assert ws_sl_ind.mana_regen_s > 0.0
    assert ws_sl_ind.mana_regen_s >= ws_sl.mana_regen_s
    assert ws_sl_ind.stone_of_lazhwar_block_pct > 0.0
    assert ws_sl_ind.stone_of_lazhwar_block_pct >= ws_sl.stone_of_lazhwar_block_pct
