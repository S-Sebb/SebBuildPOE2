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
SPECIAL_VARIANT_MARKET_SNAPSHOT_JSON: Path = POE2DB_DIR / "special_variant_market_2026-12-16.json"

TREE_JSON: Path = REF_DIR / "tree-1.0.0.json"
BUILD_SCHEMA_JSON: Path = REF_DIR / "poe2-build.schema.json"

BUILDS_DIR: Path = REPO_ROOT / "builds"

CHAYULA_BUILD_ROOT: Path = BUILDS_DIR / "chayula_dagger_en"
CHAYULA_MANIFEST_JSON: Path = CHAYULA_BUILD_ROOT / "manifest.json"
CHAYULA_STAGES_DIR: Path = CHAYULA_BUILD_ROOT / "stages"
CHAYULA_POB_DIR: Path = CHAYULA_BUILD_ROOT / "pob2"
CHAYULA_RESULTS_JSON: Path = CHAYULA_BUILD_ROOT / "chayula_dagger_unified_results.json"

MAA_BUILD_ROOT: Path = BUILDS_DIR / "maa_sword_zh_tw"
MAA_MANIFEST_JSON: Path = MAA_BUILD_ROOT / "manifest.json"
MAA_STAGES_DIR: Path = MAA_BUILD_ROOT / "stages"
MAA_POB_DIR: Path = MAA_BUILD_ROOT / "pob2"
MAA_RESULTS_JSON: Path = MAA_BUILD_ROOT / "maa_sword_unified_results.json"
