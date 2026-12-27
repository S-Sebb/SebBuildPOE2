"""Pytest configuration, xdist worker-count capping, and load-balanced scheduling."""

from __future__ import annotations

import fcntl
import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from sebbuild_poe2.unified import BuildSpec, UnifiedBuildResults

_BUCKET_ORDER = (0, 4, 2, 6, 1, 5, 3, 7)
_SNAKE_BUCKETS = _BUCKET_ORDER + _BUCKET_ORDER[::-1]

_HEAVY_NODEID_PATTERNS: tuple[tuple[str, int], ...] = (
    ("test_sequential_nesting_and_builder_main", 120),
    ("test_maa_consumer_presence_as_while_herald_channelling_and_ele_tag_gating", 110),
    ("test_builder_main_preserves_existing_outputs_on_validation_error", 102),
    ("test_r1_special_variant_hard_gate_distinction_and_post_jewel_benchmark_dominance", 96),
    ("test_campaign_acts_1_to_6_individual_optimizer_invariants", 92),
    ("test_r3_all_31_ascendancies_compete_across_all_four_tiers", 88),
    ("test_optimize_maa_jewels_tier_monotonicity_and_gates[late", 84),
    ("test_concentrated_area_embitter_and_ladder_support_benchmarks", 82),
    ("test_special_variants_evidence_strictly_separates_verified_whatif_and_unsupported", 80),
    ("test_blade_of_night_clear_mechanics_conc_area_gate_and_export_parity", 78),
    ("test_round2_p1_split_mana_life_cost_and_early_karui_artefacts", 76),
    ("test_zero_socket_jewel_opt_and_individual_campaign_stages", 74),
    ("test_campaign_path_builders_reverse_traced_and_dp_invariants", 72),
    ("test_hale_heart_scales_blood_magic_life_regen_and_leech_by_1_15x_not_mana", 68),
    ("test_builder_main_preserves_saved_explicit_amulet_anoint", 64),
    ("test_builder_main_defers_pob_sync_until_all_stages_render", 62),
    ("test_campaign_export_replay_all_6_acts_zero_flips_and_zh_tw", 60),
    ("test_maa_offline_rebuild_is_deterministic", 58),
    ("test_empowered_sandblast_tireless_rage", 56),
    ("test_builder_main_generates_valid_v9_pack_atomically", 54),
    ("test_tier_levels_zero_expedition_boons_and_karui_lessons", 52),
    ("test_r2_dynamic_enumeration_of_all_31_invoker_ascendancies", 50),
    ("test_finality_and_dispatch_foes", 48),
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
    # Pre-compile cached C++ accelerators on the controller before xdist workers start.
    try:
        from sebbuild_poe2.maa_sword._impale_stream import _load_impale_accel

        _load_impale_accel()
    except (OSError, ImportError):
        pass
    try:
        from sebbuild_poe2.invoker._combat_accel import _load_combat_accel

        _load_combat_accel()
    except (OSError, ImportError):
        pass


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


def _load_or_build_unified_fast(
    cache_name: str,
    spec: BuildSpec,
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> UnifiedBuildResults:
    """Compute unified fast optimizer results once per pytest session across xdist workers."""
    from sebbuild_poe2.unified import OptimizerConfig, UnifiedBuildResults, optimize_build

    is_xdist_worker = hasattr(request.config, "workerinput") or "PYTEST_XDIST_WORKER" in os.environ
    if not is_xdist_worker:
        return optimize_build(spec, config=OptimizerConfig.fast())

    shared_dir = tmp_path_factory.getbasetemp().parent / "sebbuild_unified_fast_cache"
    shared_dir.mkdir(parents=True, exist_ok=True)
    cache_file = shared_dir / f"{cache_name}.json"
    lock_file = shared_dir / f"{cache_name}.lock"

    with open(lock_file, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            if cache_file.exists():
                return UnifiedBuildResults.load_json(cache_file, spec=spec)
            results = optimize_build(spec, config=OptimizerConfig.fast())
            tmp_file = shared_dir / f"{cache_name}.{os.getpid()}.tmp"
            try:
                results.save_json(tmp_file)
                os.replace(tmp_file, cache_file)
            except BaseException:
                tmp_file.unlink(missing_ok=True)
                raise
            return results
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


@pytest.fixture(scope="session")
def unified_monk_fast_results(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> UnifiedBuildResults:
    from sebbuild_poe2.unified import MONK_DAGGER_SPEC

    return _load_or_build_unified_fast("unified_monk_fast_results", MONK_DAGGER_SPEC, request, tmp_path_factory)


@pytest.fixture(scope="session")
def unified_maa_fast_results(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> UnifiedBuildResults:
    from sebbuild_poe2.unified import MAA_SWORD_SPEC

    return _load_or_build_unified_fast("unified_maa_fast_results", MAA_SWORD_SPEC, request, tmp_path_factory)
