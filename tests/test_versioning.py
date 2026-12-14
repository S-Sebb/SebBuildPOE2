"""Tests for project versioning, per-build manifests, docs sync, and CLI version output."""

from __future__ import annotations

import json
import tomllib

import pytest

import sebbuild_poe2
from sebbuild_poe2.cli import main as cli_main
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core.versions import (
    REQUIRED_MANIFEST_FIELDS,
    BuildManifest,
    get_build_manifest,
    get_project_version,
    is_valid_semver,
    list_build_manifests,
)


def test_project_version_single_source_of_truth():
    assert P.PROJECT_VERSION_FILE.is_file(), "Missing root VERSION file"
    root_version = P.PROJECT_VERSION_FILE.read_text(encoding="utf-8").strip()
    assert is_valid_semver(root_version), f"Root VERSION is not valid SemVer: {root_version!r}"

    pyproject = tomllib.loads((P.REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pyproject_version = pyproject["project"]["version"]

    assert pyproject_version == root_version
    assert sebbuild_poe2.__version__ == root_version
    assert get_project_version() == root_version


def test_docs_reference_current_project_version():
    project_version = get_project_version()
    doc_files = [P.REPO_ROOT / "README.md", *sorted((P.REPO_ROOT / "docs").glob("*.md"))]
    assert len(doc_files) >= 3

    for doc_path in doc_files:
        text = doc_path.read_text(encoding="utf-8")
        assert project_version in text, (
            f"{doc_path.relative_to(P.REPO_ROOT)} does not reference current project version {project_version}"
        )


def test_build_subfolders_and_manifests():
    project_version = get_project_version()
    build_dirs = sorted(p for p in P.BUILDS_DIR.iterdir() if p.is_dir() and not p.name.startswith("."))
    assert {d.name for d in build_dirs} >= {"invoker_dagger_en", "maa_sword_zh_tw"}

    manifests = list_build_manifests()
    assert [m.id for m in manifests] == [d.name for d in build_dirs]

    for build_dir in build_dirs:
        version_file = build_dir / "VERSION"
        manifest_file = build_dir / "manifest.json"
        stages_dir = build_dir / "stages"
        pob2_dir = build_dir / "pob2"

        assert version_file.is_file(), f"Missing {version_file}"
        assert manifest_file.is_file(), f"Missing {manifest_file}"
        assert stages_dir.is_dir(), f"Missing {stages_dir}"
        assert pob2_dir.is_dir(), f"Missing {pob2_dir}"

        sibling_version = version_file.read_text(encoding="utf-8").strip()
        assert is_valid_semver(sibling_version), f"Invalid build SemVer in {version_file}: {sibling_version!r}"

        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
        for field in REQUIRED_MANIFEST_FIELDS:
            assert field in raw, f"{manifest_file} missing required field {field!r}"

        assert raw["id"] == build_dir.name
        assert raw["version"] == sibling_version
        assert is_valid_semver(raw["version"])
        assert raw["built_with_project_version"] == project_version
        assert is_valid_semver(raw["built_with_project_version"])
        assert raw["stages_dir"] == "stages"
        assert raw["pob2_dir"] == "pob2"

        actual_stage_count = len(list(stages_dir.glob("*.build")))
        assert raw["stage_count"] == actual_stage_count, (
            f"{manifest_file} stage_count={raw['stage_count']} != actual {actual_stage_count}"
        )

        pob_links = json.loads((pob2_dir / "pob_links.json").read_text(encoding="utf-8"))
        assert raw["pob_url"] in pob_links.values(), (
            f"{manifest_file} pob_url={raw['pob_url']!r} not found in {pob2_dir / 'pob_links.json'}"
        )

        loaded = get_build_manifest(build_dir.name)
        assert isinstance(loaded, BuildManifest)
        assert loaded.version == sibling_version
        assert loaded.stage_count == actual_stage_count
        assert loaded.rel_path == f"builds/{build_dir.name}"

    assert P.INVOKER_VERSION_FILE.read_text(encoding="utf-8").strip() == "8.2.0"
    assert P.INVOKER_MANIFEST_JSON.is_file()
    assert P.MAA_VERSION_FILE.read_text(encoding="utf-8").strip() == "7.3.0"
    assert P.MAA_MANIFEST_JSON.is_file()

    with pytest.raises(KeyError):
        get_build_manifest("nonexistent_build")


def test_cli_version_subcommand_and_flag(capsys: pytest.CaptureFixture[str]):
    project_version = get_project_version()
    invoker = get_build_manifest("invoker_dagger_en")
    maa = get_build_manifest("maa_sword_zh_tw")

    rc = cli_main(["version"])
    assert rc == 0
    out = capsys.readouterr().out
    assert project_version in out
    for manifest in (invoker, maa):
        assert manifest.id in out
        assert manifest.version in out
        assert manifest.game_version in out
        assert manifest.language in out
        assert manifest.rel_path in out

    rc_json = cli_main(["version", "--json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project_version"] == project_version
    by_id = {b["id"]: b for b in payload["builds"]}
    assert by_id["invoker_dagger_en"]["version"] == invoker.version
    assert by_id["maa_sword_zh_tw"]["version"] == maa.version

    with pytest.raises(SystemExit) as exc_info:
        cli_main(["--version"])
    assert exc_info.value.code == 0
    flag_out = capsys.readouterr().out
    assert project_version in flag_out
