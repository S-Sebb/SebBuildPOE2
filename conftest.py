"""Pytest configuration, xdist worker-count capping, and load-balanced scheduling."""

from __future__ import annotations

import os

import pytest

_BUCKET_ORDER = (0, 4, 2, 6, 1, 5, 3, 7)
_SNAKE_BUCKETS = _BUCKET_ORDER + _BUCKET_ORDER[::-1]

_HEAVY_NODEID_PATTERNS: tuple[tuple[str, int], ...] = (
    ("test_zero_socket_jewel_opt_and_individual_campaign_stages", 120),
    ("test_campaign_real_gear_export_parity_skill_guards_and_separate_boss_clear", 118),
    ("test_r2_campaign_lunaris_overabundance_and_all_fail_guard", 110),
    ("test_campaign_export_replay_all_6_acts_zero_flips_and_zh_tw", 108),
    ("test_campaign_hard_rejections_spirit_attrs_self_equip_and_mana_timeline", 106),
    ("test_campaign_acts_1_to_6_individual_optimizer_invariants", 104),
    ("test_optimize_maa_jewels_tier_monotonicity_and_gates[chase", 100),
    ("test_finality_and_dispatch_foes", 95),
    ("test_prior_disconnected_nodes_preserved", 94),
    ("test_sequential_nesting_and_builder_main", 93),
    ("test_builder_main_preserves_saved_explicit_amulet_anoint", 92),
    ("test_megalomaniac_dedup_barbaric_strength", 91),
    ("test_optimize_maa_jewels_tier_monotonicity_and_gates[late", 90),
    ("test_optimize_maa_jewels_tier_monotonicity_and_gates[mid", 89),
    ("test_offline_rebuilds_are_deterministic", 88),
    ("test_empowered_sandblast_tireless_rage", 87),
    ("test_bloodletting_gives_zero", 86),
    ("test_maa_results_json_matches_fresh", 85),
    ("test_optimize_maa_jewels_tier_monotonicity_and_gates[early", 84),
    ("test_flesh_crucible_blood_magic", 83),
    ("test_adrenaline_rush_applies", 82),
    ("test_optimize_invoker_jewels_respects_tier_caps", 80),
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
