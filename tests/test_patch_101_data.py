"""Regression invariants for PoE2 1.0.1 Priority-1 datamine refresh, mechanics, and manual-audit fixes."""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import tree_parser as tp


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

    pn_fw = tp.parse_single_node("48699", nodes["48699"], tp.INVOKER_DAGGER_PROFILE)
    assert pn_fw.utility.get("ms_penalty_red", 0.0) == 0.0
    assert pn_fw.utility.get("cold_ms_penalty_red", 0.0) > 0.0

    pn_sw = tp.parse_single_node("13515", nodes["13515"], tp.INVOKER_DAGGER_PROFILE)
    assert pn_sw.utility.get("ms_penalty_red", 0.0) == 0.0
    assert pn_sw.utility.get("light_ms_penalty_red", 0.0) > 0.0


def test_patch_101_enriched_amulets() -> None:
    """PoE2 1.0.1 Enriched Bloodstone/Crimson Amulet bases."""
    eb = im.BASES["Enriched Bloodstone Amulet"]
    ec = im.BASES["Enriched Crimson Amulet"]
    assert eb.implicit_lines == ("6% increased maximum Life",)
    assert ec.implicit_lines == ("Regenerate 2.5% of maximum Life per second",)


def test_unified_three_axis_expedition_criteria() -> None:
    """Shared 3-axis criteria (Clearing, Expedition Clearing @ 75% Ele / 50% Chaos, Bossing)."""
    from sebbuild_poe2.core import fun_comfort as fc

    assert fc.EXPEDITION_CLEAR_HP_MULT == pytest.approx(4.0)
    assert fc.EXPEDITION_CLEAR_ARMOUR_MULT == pytest.approx(1.75)
    assert fc.EXPEDITION_CLEAR_ELE_RES == pytest.approx(0.75)
    assert fc.EXPEDITION_CLEAR_CHAOS_RES == pytest.approx(0.50)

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
