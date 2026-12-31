"""Pytest configuration, xdist worker-count capping, and load-balanced scheduling."""

from __future__ import annotations

import fcntl
import hashlib
import multiprocessing
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from sebbuild_poe2.unified import BuildSpec, OptimizerConfig, UnifiedBuildResults

_BUCKET_ORDER = (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15)
_SNAKE_BUCKETS = _BUCKET_ORDER + _BUCKET_ORDER[::-1]

_PERSISTENT_CACHE_ROOT = Path("/media/ssd2/tony/scratch/SebBuildPOE2/cache/pytest_fast")
_DIGEST_RE = re.compile(r"^[0-9a-f]{16}$")
_CACHE_DIGEST_PATTERNS = (
    "src/sebbuild_poe2/**/*.py",
    "native/blood/**/*.blood",
    "data/poe2db_1.0/*.json",
    "conftest.py",
)
_CACHE_DIGEST: str | None = None
_MAX_PERSISTENT_CACHE_DIRS = 5

_HEAVY_FIXTURE_GROUPS = (
    "unified_monk_fast_results",
    "unified_maa_fast_results",
    "v20_monk_late_bundle",
)

_HEAVY_NODEID_PATTERNS: tuple[tuple[str, int], ...] = (
    ("test_unified_optimizer_chayula_dagger_and_roundtrip", 200),
    ("test_unified_optimizer_maa_sword", 195),
    ("test_exporter_en_monk_dual_ehp_and_zero_global_mutation", 190),
    ("test_exporter_zh_tw_maa", 185),
    ("test_auditor_adversarial_all_seven_injected_bugs", 180),
    ("test_auditor_adversarial_wave2_review_regressions", 175),
    ("test_dual_set_ehp_per_stage_primary_skill_validation_and_cli_safety", 170),
    ("test_wave2_round2_blockers_regressions", 165),
    ("test_wave3_post_audit_optimizer_and_auditor_regressions", 160),
    ("test_map_elites_niche_key_classification_and_diversity_retention", 75),
    ("test_cli_unified_smoke_and_audit_only", 55),
    ("test_permanent_campaign_quest_locking_and_drift_audit", 45),
    ("test_mmkp_budget_repair_stays_under_cap_with_better_objective", 42),
    ("test_joint_multisocket_jewel_assignment_respects_limit1_and_budget", 40),
    ("test_seed_ws_split_from_peel_and_dp_expands_and_preserves_invariants", 38),
    ("test_real_jacobian_ranks_from_nothing_and_controlled_metamorphosis", 35),
    ("test_mmkp_phase_c3_coupled_reallocation_and_kalandra_ring_pair", 33),
    ("test_optimize_passive_tree_threads_wave20a_flags_and_socket_bonuses", 32),
    ("test_fi2pop_infeasible_bridge_rescues_near_legal_candidate", 31),
    ("test_campaign_act1_full_mode_certifies_audit_complete", 29),
    ("test_campaign_target_spine_incorporates_act6_and_early", 28),
    ("test_unified_optimizer_custom_ranger_bow_and_spec_roundtrip", 20),
)

_MODULE_WEIGHTS: dict[str, int] = {
    "test_unified_optimizer_and_export.py": 150,
    "test_v20_optimizer_upgrades.py": 50,
    "test_v22k_antipattern_fixes.py": 40,
    "test_v22_chayula_guides.py": 35,
    "test_v18_optimizer_export_audit.py": 30,
    "test_builds_integrity.py": 20,
    "test_v20e_optimizer_clear_skills.py": 15,
    "test_v20i_surrounded_opt.py": 10,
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


def _compute_fast_cache_digest() -> str:
    """Compute a deterministic content hash over code, blood sources, datamine JSONs, and conftest.py."""
    global _CACHE_DIGEST
    if _CACHE_DIGEST is not None:
        return _CACHE_DIGEST
    root = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for pat in _CACHE_DIGEST_PATTERNS:
        for path in sorted(root.glob(pat)):
            if path.is_file():
                h.update(path.relative_to(root).as_posix().encode("utf-8"))
                h.update(b"\0")
                h.update(path.read_bytes())
                h.update(b"\0")
    _CACHE_DIGEST = h.hexdigest()[:16]
    return _CACHE_DIGEST


def _prune_old_cache_dirs(base: Path, *, keep_name: str, max_dirs: int = _MAX_PERSISTENT_CACHE_DIRS) -> None:
    """Keep at most ``max_dirs`` digest cache directories (never deleting ``keep_name``)."""
    try:
        dirs = [p for p in base.iterdir() if p.is_dir() and _DIGEST_RE.match(p.name)]
    except OSError:
        return
    if len(dirs) <= max_dirs:
        return
    dirs.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
    others_budget = max(0, max_dirs - (1 if any(d.name == keep_name for d in dirs) else 0))
    kept_others = 0
    for d in dirs:
        if d.name == keep_name:
            continue
        if kept_others < others_budget:
            kept_others += 1
            continue
        shutil.rmtree(d, ignore_errors=True)


def _persistent_cache_opted_out() -> bool:
    return os.environ.get("SEBBUILD_PYTEST_NO_PERSISTENT_CACHE", "").strip().lower() in ("1", "true", "yes")


def _get_fast_cache_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return the content-hashed persistent cache dir, or fall back to tmp_path_factory if opted out or unwritable."""
    if not _persistent_cache_opted_out():
        digest = _compute_fast_cache_digest()
        target = _PERSISTENT_CACHE_ROOT / digest
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.utime(target, None)
            _prune_old_cache_dirs(_PERSISTENT_CACHE_ROOT, keep_name=digest)
            return target
        except OSError:
            pass
    fallback = tmp_path_factory.getbasetemp().parent / "sebbuild_unified_fast_cache"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _fast_fixture_workers() -> int:
    """Use up to 4 cores for cold session-fixture computation when not inside a daemon process."""
    if multiprocessing.current_process().daemon:
        return 1
    return min(4, max(1, (os.cpu_count() or 1) // 4))


def _fast_fixture_config() -> OptimizerConfig:
    from dataclasses import replace

    from sebbuild_poe2.unified import OptimizerConfig

    return replace(OptimizerConfig.fast(), max_workers=_fast_fixture_workers())


def pytest_collection_modifyitems(config: pytest.Config, items: list) -> None:
    """Distribute heavy tests evenly across 16 xdist worksteal slices (and group heavy fixtures on loadgroup)."""
    if getattr(config.option, "dist", "") == "loadgroup":
        for item in items:
            fnames = set(getattr(item, "fixturenames", ()))
            for group_name in _HEAVY_FIXTURE_GROUPS:
                if group_name in fnames:
                    item.add_marker(pytest.mark.xdist_group(group_name))
                    break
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
    """Compute unified fast optimizer results once per pytest session (and reuse across runs via content-hashed cache)."""
    from sebbuild_poe2.unified import UnifiedBuildResults, optimize_build

    cfg = _fast_fixture_config()
    is_xdist_worker = hasattr(request.config, "workerinput") or "PYTEST_XDIST_WORKER" in os.environ
    if not is_xdist_worker and _persistent_cache_opted_out():
        return optimize_build(spec, config=cfg)

    shared_dir = _get_fast_cache_dir(tmp_path_factory)
    cache_file = shared_dir / f"{cache_name}.json"
    lock_file = shared_dir / f"{cache_name}.lock"

    with open(lock_file, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            if cache_file.exists():
                return UnifiedBuildResults.load_json(cache_file, spec=spec)
            results = optimize_build(spec, config=cfg)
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
    from sebbuild_poe2.unified import CHAYULA_DAGGER_SPEC

    return _load_or_build_unified_fast("unified_monk_fast_results", CHAYULA_DAGGER_SPEC, request, tmp_path_factory)


@pytest.fixture(scope="session")
def unified_maa_fast_results(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> UnifiedBuildResults:
    from sebbuild_poe2.unified import MAA_SWORD_SPEC

    return _load_or_build_unified_fast("unified_maa_fast_results", MAA_SWORD_SPEC, request, tmp_path_factory)


@pytest.fixture(scope="session")
def v20_monk_late_bundle(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[object, object, object, str]:
    """Build and cross-worker-cache the baseline Monk Late state used by test_v20_optimizer_upgrades.py."""
    from dataclasses import replace

    from sebbuild_poe2.unified import CHAYULA_DAGGER_SPEC, UnifiedBuildResults, sim
    from sebbuild_poe2.unified import catalog as cat
    from sebbuild_poe2.unified import optimizer as opt

    def _compute() -> tuple[sim.BuildState, str]:
        spec = CHAYULA_DAGGER_SPEC
        stage = spec.stage("late")
        cfg = replace(
            opt.OptimizerConfig.fast(),
            max_workers=_fast_fixture_workers(),
            run_optimality_audit=False,
            enable_ws_split=False,
            beam_rounds=1,
            dp_iters=1,
            dp_max_real_evals=8,
        )
        st, _g, _ns, arch = opt._make_seed_state(spec, stage, None, cfg)
        st, _ = opt._optimize_active_skills(st, cfg, prev_skills=())
        st, _ = opt._optimize_spirit_and_persistent_supports(st, cfg)
        if stage.asc_pts > 0 and spec.allowed_ascendancies:
            st, _ = opt._optimize_ascendancy(st, cfg)
        st, _, _g, _ns = opt._optimize_passive_tree(st, cfg, do_local_polish=False)
        if stage.require_ele_res_cap:
            st = opt._repair_late_resistances(st, arch)
        st, res_m = opt._repair_stage_attributes(st, arch, cfg, None)
        min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
        if min_iir > 0.0 and opt._equip_item_rarity_pct(res_m) < min_iir:
            sw_m, sh_m = opt._compute_gear_stat_weights_and_shadows(st, res_m, stage)
            st, _ = opt._ensure_stage_item_rarity(st, res_m, cfg, stat_weights=sw_m, constraint_shadows=sh_m)
        res_m = sim.evaluate_build_state(st)
        if stage.min_pob_ehp > 0.0 and res_m.pob_ehp_est < stage.min_pob_ehp:
            st, res_m, arch = opt._repair_ehp_floor(st, res_m, arch, cfg)
        if stage.min_pob_ehp > 0.0 and res_m.pob_ehp_est < stage.min_pob_ehp:
            st, res_m, arch = opt._optimize_gear_beam(st, cfg, ehp_bonus_weight=0.5)
        return st, arch

    def _with_graph(st: sim.BuildState, arch: str) -> tuple[sim.BuildState, object, object, str]:
        g, ns = opt._preparsed_tree_node_stats(
            st.spec.class_name,
            st.ascendancy_id,
            st.spec.tree_root,
            st.spec.build_id,
            st.spec.allowed_weapon_classes,
            is_dual_wield=opt._is_dw_equipped(st.items),
            uses_warcry=any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in st.skills),
        )
        return st, g, ns, arch

    is_xdist_worker = hasattr(request.config, "workerinput") or "PYTEST_XDIST_WORKER" in os.environ
    if not is_xdist_worker and _persistent_cache_opted_out():
        return _with_graph(*_compute())

    cache_name = "v20_monk_late_bundle"
    shared_dir = _get_fast_cache_dir(tmp_path_factory)
    cache_file = shared_dir / f"{cache_name}.json"
    lock_file = shared_dir / f"{cache_name}.lock"

    with open(lock_file, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            if cache_file.exists():
                loaded = UnifiedBuildResults.load_json(cache_file, spec=CHAYULA_DAGGER_SPEC)
                sr = loaded.stage("late")
                arch = str(
                    sr.search_metadata.get("selected_armour_archetype")
                    or CHAYULA_DAGGER_SPEC.default_armour_archetypes[0]
                )
                return _with_graph(sr.state, arch)
            st, arch = _compute()
            sr = opt.UnifiedStageResult(
                st.stage.stage_num,
                st.stage.name,
                st,
                sim.evaluate_build_state(st),
                search_metadata={"selected_armour_archetype": arch},
            )
            ubr = UnifiedBuildResults(spec=CHAYULA_DAGGER_SPEC, stages={st.stage.stage_num: sr})
            tmp_file = shared_dir / f"{cache_name}.{os.getpid()}.tmp"
            try:
                ubr.save_json(tmp_file)
                os.replace(tmp_file, cache_file)
            except BaseException:
                tmp_file.unlink(missing_ok=True)
                raise
            return _with_graph(st, arch)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
