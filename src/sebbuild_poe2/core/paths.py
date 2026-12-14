"""Single source of truth for all repository-relative paths in SebBuildPOE2."""

from __future__ import annotations

from pathlib import Path

# src/sebbuild_poe2/core/paths.py -> parents[3] == repo root
REPO_ROOT: Path = Path(__file__).resolve().parents[3]
PROJECT_VERSION_FILE: Path = REPO_ROOT / "VERSION"

DATA_DIR: Path = REPO_ROOT / "data"
REF_DIR: Path = DATA_DIR / "reference"
POE2DB_DIR: Path = DATA_DIR / "poe2db_1.0"
MODS_DIR: Path = POE2DB_DIR / "mods_json"
RESULTS_DIR: Path = DATA_DIR / "results"

TREE_JSON: Path = REF_DIR / "tree-1.0.0.json"
BUILD_SCHEMA_JSON: Path = REF_DIR / "poe2-build.schema.json"

INVOKER_RESULTS_JSON: Path = RESULTS_DIR / "invoker_results.json"
MAA_RESULTS_JSON: Path = RESULTS_DIR / "maa_sword_results.json"
MAA_V3_BASELINE_JSON: Path = RESULTS_DIR / "maa_sword_v3_baseline.json"

BUILDS_DIR: Path = REPO_ROOT / "builds"

INVOKER_BUILD_ROOT: Path = BUILDS_DIR / "invoker_dagger_en"
INVOKER_VERSION_FILE: Path = INVOKER_BUILD_ROOT / "VERSION"
INVOKER_MANIFEST_JSON: Path = INVOKER_BUILD_ROOT / "manifest.json"
INVOKER_STAGES_DIR: Path = INVOKER_BUILD_ROOT / "stages"
INVOKER_POB_DIR: Path = INVOKER_BUILD_ROOT / "pob2"

MAA_BUILD_ROOT: Path = BUILDS_DIR / "maa_sword_zh_tw"
MAA_VERSION_FILE: Path = MAA_BUILD_ROOT / "VERSION"
MAA_MANIFEST_JSON: Path = MAA_BUILD_ROOT / "manifest.json"
MAA_STAGES_DIR: Path = MAA_BUILD_ROOT / "stages"
MAA_POB_DIR: Path = MAA_BUILD_ROOT / "pob2"
