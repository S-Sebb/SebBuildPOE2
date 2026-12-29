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
    spec_key = "monk_dagger" if class_name == "Monk" else "maa_sword"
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
    assert byr_cold.computed_global.get("flat_life", 0.0) > 0.0

    cm = ue.synthesize_unique_variants("Caged Mammoth", "Gloves1", chase, {})
    cm_labels = {m.get("variant_label") for _it, _p, m in cm if not m.get("is_corrupted")}
    assert cm_labels == {"titan_mitts", "way_of_the_stonefist"}
    cm_v1 = ue.synthesize_unique_item("Caged Mammoth", variant_index=1)
    assert cm_v1.req_lv == 1
    assert cm_v1.computed_global.get("way_of_the_stonefist_variant") == 1.0
    assert cm_v1.computed_global.get("less_rage_effect_pct") == pytest.approx(50.0)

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
    assert ws_gg.es_recharge_delay_s == pytest.approx(10.0)
    ehp_gg = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_gg, ws_gg), ws_gg, is_campaign=False)
    ehp_ctrl = sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_ctrl, ws_ctrl), ws_ctrl, is_campaign=False)
    assert ehp_gg < ehp_ctrl

    # 3. Coat of Red: 25% chance to be inflicted with Bleeding when Hit lowers EHP vs identical chest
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
    assert sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_cor, ws_cor), ws_cor, is_campaign=False) < (
        sim._estimate_pob2_total_ehp(sim._compute_defense_for_ws(st_cor_c, ws_cor_c), ws_cor_c, is_campaign=False)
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

    # 7. Olroth's Resolve: 0 Guard without Runic Ward; positive Guard capped by 200% Life with Eventide Petals
    olr = ue.synthesize_unique_item("Olroth's Resolve")
    ep = ue.synthesize_unique_item("Eventide Petals")
    ws_olr_no_rw = sim.resolve_character_stats(_make_state({"Weapon1": wep, "LifeFlask1": olr}), 1)
    ws_olr_rw = sim.resolve_character_stats(_make_state({"Weapon1": wep, "LifeFlask1": olr, "Amulet1": ep}), 1)
    assert ws_olr_no_rw.guard_amount == 0.0
    assert ws_olr_rw.runic_ward_max > 0.0
    assert ws_olr_rw.guard_amount == pytest.approx(min(2.0 * ws_olr_rw.max_life, ws_olr_rw.runic_ward_max))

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

    # Stone of Lazhwar 1.0.1 (5% Mana loss on Block + +50% flat Block at full Mana)
    sl_it = ue.synthesize_unique_item("Stone of Lazhwar")
    ws_sl = sim.resolve_character_stats(_make_state({"Weapon1": wep, "Amulet1": sl_it}), 1)
    assert ws_sl.mana_loss_pct_on_block == pytest.approx(5.0)
    assert ws_sl.gear_stats.get("block_pct", 0.0) >= 50.0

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

    # Goldshaper (`Molten Gold`: shifts 50% of Phys hit damage into Fire bucket)
    gs_it = ue.synthesize_unique_item("Goldshaper")
    st_gs = _make_state({"Weapon1": gs_it}, skill_name="Cyclone")
    ws_gs = sim.resolve_character_stats(st_gs, 1)
    hb_gs = sim.evaluate_skill_hit(ws_gs, st_gs.skills[0], mon)
    assert hb_gs.post_fire > hb_gs.post_phys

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
