"""Regression invariants for PoE2 1.0.1 Priority-1 datamine refresh, mechanics, and manual-audit fixes."""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.invoker import sim as inv_sim
from sebbuild_poe2.invoker import sim_base as inv_base
from sebbuild_poe2.maa_sword import engine as maa_eng


def test_patch_101_reference_files_and_tree_truth() -> None:
    """Priority-1 Version 1.0.1 patch notes and 5,631-node GGPK passive tree are present and parsed cleanly."""
    pn = P.DATA_DIR / "reference" / "patch_notes" / "Version_1.0.1.txt"
    assert pn.exists(), "Missing data/reference/patch_notes/Version_1.0.1.txt"
    txt = pn.read_text(encoding="utf-8")
    for tok in ("Cyclone", "Worldcutter", "Blade Vortex", "Shadow Extraction", "Enriched Bloodstone Amulet"):
        assert tok in txt

    tree = json.loads((P.DATA_DIR / "reference" / "tree-1.0.0.json").read_text(encoding="utf-8"))
    nodes = tree["nodes"]
    assert len(nodes) == 5631
    assert "18849" not in nodes  # Shaper of Winter merged into 39640 Shaper of Storms in 1.0.1
    for new_nid in ("16395", "64037", "9609"):
        assert new_nid in nodes

    # 1.0.1 passive tree buffs & conditional/element-scoped parser isolation
    pn_pi = tp.parse_single_node("19125", nodes["19125"], tp.INVOKER_DAGGER_PROFILE)
    assert pn_pi.sustain.get("mana_cost_eff", 0.0) == 0.0
    assert pn_pi.conditionals.get("mana_cost_eff_low_mana", 0.0) == pytest.approx(25.0)
    assert inv_base.parse_node_stats(nodes["19125"], nid="19125").get("mana_cost_eff", 0.0) == 0.0

    pn_fw = tp.parse_single_node("48699", nodes["48699"], tp.INVOKER_DAGGER_PROFILE)
    assert pn_fw.utility.get("ms_penalty_red", 0.0) == 0.0
    assert pn_fw.utility.get("cold_ms_penalty_red", 0.0) > 0.0

    pn_sw = tp.parse_single_node("13515", nodes["13515"], tp.INVOKER_DAGGER_PROFILE)
    assert pn_sw.utility.get("ms_penalty_red", 0.0) == 0.0
    assert pn_sw.utility.get("light_ms_penalty_red", 0.0) > 0.0


def test_patch_101_maa_sword_skill_tables_and_enriched_amulets() -> None:
    """PoE2 1.0.1 Cyclone (+28.6%), Worldcutter (+15%), and Enriched Bloodstone/Crimson Amulet bases."""
    wc20 = maa_eng.parse_worldcutter_full()[20]
    cyc20 = maa_eng.parse_cyclone_full()[20]
    assert wc20["strike_pct"] == pytest.approx(333.0)
    assert cyc20["cyc_pct"] == pytest.approx(72.0)
    assert cyc20["blood_pct"] == pytest.approx(218.0)

    eb = im.BASES["Enriched Bloodstone Amulet"]
    ec = im.BASES["Enriched Crimson Amulet"]
    assert eb.implicit_lines == ("6% increased maximum Life",)
    assert ec.implicit_lines == ("Regenerate 2.5% of maximum Life per second",)


def test_patch_101_monk_tables_and_original_sin_wb_supports() -> None:
    """PoE2 1.0.1 Blade Vortex (+1 hit), Shadow Extraction Backstab scaling, and Original Sin Whirling Blades supports."""
    assert inv_sim.BLADE_VORTEX_MAX_HITS_TABLE[20] == pytest.approx(9.0)
    assert inv_sim.SHADOW_EXTRACTION_BACKSTAB_AD_TABLE[20] == pytest.approx(3.74)

    cfg_osin = inv_sim.resolve_endgame_skill_bar_config(
        "late",
        ("Close Combat II", "Concentrated Area", "Overabundance II", "Chaos Attunement", "Execute III"),
        use_unbound=False,
        use_ee=False,
        ee_supports=(),
        herald_mode="chayula",
        use_wind_dancer=False,
        use_ghost_dance=False,
        extra_spirit_buff="none",
        clear_skill_mode="whirling_blades",
        use_wb_glory_battery=True,
        use_blade_vortex=True,
        ring_original_sin=True,
        chayula_skills=("Into the Breach", "Archon of Chayula"),
    )
    assert cfg_osin is not None
    wb_sups = next(sups for sk, sups in cfg_osin["skill_entries"] if sk == "Whirling Blades")
    assert "Elemental Armament II" not in wb_sups
    assert "Ice Bite II" not in wb_sups
    assert "Chaos Attunement" in wb_sups
    assert "Fork" in wb_sups


def test_unified_three_axis_expedition_criteria_and_no_legacy_pruner() -> None:
    """Both Monk and MAA enforce shared 3-axis criteria (Clearing, Expedition Clearing @ 75% Ele / 50% Chaos, Bossing)
    and rely on the exact DP tree solver instead of legacy prune_dead_passive_nodes."""
    from sebbuild_poe2.core import fun_comfort as fc
    from sebbuild_poe2.invoker import passive_search as inv_ps

    assert fc.EXPEDITION_CLEAR_HP_MULT == pytest.approx(4.0)
    assert fc.EXPEDITION_CLEAR_ARMOUR_MULT == pytest.approx(1.75)
    assert fc.EXPEDITION_CLEAR_ELE_RES == pytest.approx(0.75)
    assert fc.EXPEDITION_CLEAR_CHAOS_RES == pytest.approx(0.50)
    assert not hasattr(inv_ps, "prune_dead_passive_nodes")

    # Shared 3-axis floor rejects candidates failing Expedition Clearing even when Boss & ordinary Clear pass.
    ref = fc.DamageOptimumRef(
        stage="late",
        boss_dps=10_000_000.0,
        clear_dps=1_000_000.0,
        boss_metric="boss_dps",
        clear_metric="clear_dps",
        expedition_clear_dps=2_000_000.0,
    )
    assert fc.passes_damage_floor(8_000_000.0, 800_000.0, ref, expedition_clear_dps=1_600_000.0) is True
    assert fc.passes_damage_floor(8_000_000.0, 800_000.0, ref, expedition_clear_dps=1_400_000.0) is False

    inv_res = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
    for st in ("early", "mid", "late", "chase"):
        assert inv_res[st]["clearing"]["expedition_clear_dps"] > 0
        assert inv_res[st].get("ascendancy") == "acolyte_of_chayula"
