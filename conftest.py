"""Pytest configuration, xdist worker-count capping, and load-balanced scheduling."""

from __future__ import annotations

import os

import pytest

_BUCKET_ORDER = (0, 4, 2, 6, 1, 5, 3, 7)
_SNAKE_BUCKETS = _BUCKET_ORDER + _BUCKET_ORDER[::-1]

_HEAVY_NODEID_PATTERNS: tuple[tuple[str, int], ...] = (
    ("test_r1_special_variant_hard_gate_distinction_and_post_jewel_benchmark_dominance", 120),
    ("test_blade_of_night_clear_mechanics_conc_area_gate_and_export_parity", 115),
    ("test_maa_consumer_presence_as_while_herald_channelling_and_ele_tag_gating", 112),
    ("test_sequential_nesting_and_builder_main", 110),
    ("test_campaign_acts_1_to_6_individual_optimizer_invariants", 105),
    ("test_builder_main_preserves_existing_outputs_on_validation_error", 100),
    ("test_price_of_freedom_combo_finisher_sand_in_eyes_and_timed_notables", 95),
    ("test_r3_all_31_ascendancies_compete_across_all_four_tiers", 90),
    ("test_zero_socket_jewel_opt_and_individual_campaign_stages", 88),
    ("test_finality_and_dispatch_foes", 85),
    ("test_special_variants_evidence_strictly_separates_verified_whatif_and_unsupported", 82),
    ("test_builder_main_preserves_saved_explicit_amulet_anoint", 80),
    ("test_concentrated_area_embitter_and_ladder_support_benchmarks", 78),
    ("test_optimize_maa_jewels_tier_monotonicity_and_gates[late", 75),
    ("test_campaign_export_replay_all_6_acts_zero_flips_and_zh_tw", 72),
    ("test_round2_p1_split_mana_life_cost_and_early_karui_artefacts", 70),
    ("test_maa_offline_rebuild_is_deterministic", 68),
    ("test_empowered_sandblast_tireless_rage", 65),
    ("test_builder_main_generates_valid_v9_pack_atomically", 62),
    ("test_builder_main_defers_pob_sync_until_all_stages_render", 60),
    ("test_megalomaniac_dedup_barbaric_strength", 55),
    ("test_optimize_maa_jewels_tier_monotonicity_and_gates[early", 52),
)

_MODULE_WEIGHTS: dict[str, int] = {
    "test_maa_batch3_jewels.py": 50,
    "test_maa_batch2_conditionals.py": 45,
    "test_invoker_batch3_jewels.py": 40,
    "test_maa_batch1_fixes.py": 30,
    "test_builds_integrity.py": 25,
}


def _item_weight(nodeid: str) -> int:
    for pattern, weight in _HEAVY_NODEID_PATTERNS:
        if pattern in nodeid:
            return weight
    filename = nodeid.split("::", 1)[0].rsplit("/", 1)[-1]
    return _MODULE_WEIGHTS.get(filename, 10)


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> None:
    """Default to `-n auto --dist worksteal` only on controller when pytest-xdist is active and not overridden."""
    if (
        hasattr(config, "workerinput")
        or "PYTEST_XDIST_WORKER" in os.environ
        or config.getoption("usepdb", False)
        or not config.pluginmanager.hasplugin("xdist")
    ):
        return
    if getattr(config.option, "numprocesses", None) is None and not getattr(config.option, "tx", None):
        config.option.numprocesses = "auto"
    if (
        getattr(config.option, "numprocesses", None) not in (None, 0)
        and getattr(config.option, "dist", "no") == "no"
        and not getattr(config.option, "distload", False)
    ):
        config.option.dist = "worksteal"
    # Pre-compile the cached C++ impale tracker on the controller before xdist workers start.
    try:
        from sebbuild_poe2.maa_sword._impale_stream import _load_impale_accel

        _load_impale_accel()
    except (OSError, ImportError):
        return


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """Cap `-n auto` at 8 workers unless PYTEST_XDIST_AUTO_NUM_WORKERS overrides it."""
    del config
    env_val = os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS", "").strip()
    if env_val.isdigit() and int(env_val) > 0:
        return int(env_val)
    return min(os.cpu_count() or 1, 8)


def pytest_collection_modifyitems(items: list) -> None:
    """Distribute heavy tests evenly across xdist worksteal slices (for both 4-core CI and 8-core local)."""
    if len(items) < len(_BUCKET_ORDER):
        return
    ranked = sorted(enumerate(items), key=lambda pair: (-_item_weight(pair[1].nodeid), pair[0]))
    buckets: list[list] = [[] for _ in _BUCKET_ORDER]
    for rank, (_, item) in enumerate(ranked):
        buckets[_SNAKE_BUCKETS[rank % len(_SNAKE_BUCKETS)]].append(item)
    items[:] = [item for bucket in buckets for item in bucket]
