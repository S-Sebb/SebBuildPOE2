"""Tests for project versioning, per-build manifests, docs sync, and CLI version output."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

import sebbuild_poe2
from sebbuild_poe2.cli import main as cli_main
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core.versions import (
    REQUIRED_MANIFEST_FIELDS,
    BuildManifest,
    get_build_manifest,
    get_project_version,
    list_build_manifests,
    parse_semver,
)


def _contains_version_token(text: str, version: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z0-9_.])v?{re.escape(version)}(?![A-Za-z0-9_.])", text))


def test_project_version_single_source_of_truth():
    assert P.PROJECT_VERSION_FILE.is_file(), "Missing root VERSION file"
    root_version = P.PROJECT_VERSION_FILE.read_text(encoding="utf-8").strip()
    parse_semver(root_version)

    pyproject = tomllib.loads((P.REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" in pyproject["project"].get("dynamic", [])
    assert "version" not in pyproject["project"]
    assert pyproject["tool"]["setuptools"]["dynamic"]["version"] == {"file": "VERSION"}

    assert sebbuild_poe2.__version__ == root_version
    assert get_project_version() == root_version


def test_docs_reference_current_project_and_build_versions():
    project_version = get_project_version()
    readme_path = P.REPO_ROOT / "README.md"
    doc_files = [readme_path, *sorted((P.REPO_ROOT / "docs").glob("*.md"))]
    assert len(doc_files) >= 3

    for doc_path in doc_files:
        text = doc_path.read_text(encoding="utf-8")
        assert _contains_version_token(text, project_version), (
            f"{doc_path.relative_to(P.REPO_ROOT)} does not reference current project version {project_version}"
        )

    readme_text = readme_path.read_text(encoding="utf-8")
    for manifest in list_build_manifests():
        assert _contains_version_token(readme_text, manifest.version), (
            f"README.md does not reference build {manifest.id} version {manifest.version}"
        )


def test_global_and_build_principles_and_assumptions_docs():
    project_version = get_project_version()

    for rel_doc in ("docs/BUILD_PRINCIPLES.md", "docs/ASSUMPTIONS.md"):
        doc_path = P.REPO_ROOT / rel_doc
        assert doc_path.is_file(), f"Missing required global doc {rel_doc}"
        text = doc_path.read_text(encoding="utf-8")
        assert _contains_version_token(text, project_version), (
            f"{rel_doc} does not reference current project version {project_version}"
        )

    manifest_dirs = sorted(
        p
        for p in P.BUILDS_DIR.iterdir()
        if p.is_dir() and not p.name.startswith(".") and (p / "manifest.json").is_file()
    )
    assert manifest_dirs, "Expected at least one build subfolder with manifest.json"

    for build_dir in manifest_dirs:
        principles_path = build_dir / "PRINCIPLES.md"
        assert principles_path.is_file(), f"Missing build-specific {principles_path.relative_to(P.REPO_ROOT)}"
        text = principles_path.read_text(encoding="utf-8")
        assert text.strip(), f"{principles_path.relative_to(P.REPO_ROOT)} is empty"
        assert _contains_version_token(text, project_version), (
            f"{principles_path.relative_to(P.REPO_ROOT)} does not reference current project version {project_version}"
        )
        manifest = get_build_manifest(build_dir.name)
        assert _contains_version_token(text, manifest.version), (
            f"{principles_path.relative_to(P.REPO_ROOT)} does not reference build version {manifest.version}"
        )


def test_build_subfolders_and_manifests():
    project_semver = parse_semver(get_project_version())
    manifest_dirs = sorted(
        p
        for p in P.BUILDS_DIR.iterdir()
        if p.is_dir() and not p.name.startswith(".") and (p / "manifest.json").is_file()
    )
    assert {d.name for d in manifest_dirs} >= {"invoker_dagger_en", "maa_sword_zh_tw"}

    manifests = list_build_manifests()
    assert [m.id for m in manifests] == [d.name for d in manifest_dirs]

    for build_dir in manifest_dirs:
        manifest_file = build_dir / "manifest.json"
        stages_dir = build_dir / "stages"
        pob2_dir = build_dir / "pob2"

        assert stages_dir.is_dir(), f"Missing {stages_dir}"
        assert pob2_dir.is_dir(), f"Missing {pob2_dir}"
        assert not (build_dir / "VERSION").exists(), f"Redundant per-build VERSION file in {build_dir}"

        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
        for field in REQUIRED_MANIFEST_FIELDS:
            assert field in raw, f"{manifest_file} missing required field {field!r}"
        assert "pob_url" not in raw, f"{manifest_file} should store pob_link_key instead of hardcoded pob_url"

        assert raw["id"] == build_dir.name
        parse_semver(raw["version"])
        assert parse_semver(raw["built_with_project_version"]) <= project_semver
        assert raw["stages_dir"] == "stages"
        assert raw["pob2_dir"] == "pob2"

        actual_stage_count = len(list(stages_dir.glob("*.build")))
        assert raw["stage_count"] == actual_stage_count, (
            f"{manifest_file} stage_count={raw['stage_count']} != actual {actual_stage_count}"
        )

        pob_links = json.loads((pob2_dir / "pob_links.json").read_text(encoding="utf-8"))
        assert raw["pob_link_key"] in pob_links, (
            f"{manifest_file} pob_link_key={raw['pob_link_key']!r} not found in {pob2_dir / 'pob_links.json'}"
        )

        loaded = get_build_manifest(build_dir.name)
        assert isinstance(loaded, BuildManifest)
        assert loaded.version == raw["version"]
        assert loaded.stage_count == actual_stage_count
        assert loaded.rel_path == f"builds/{build_dir.name}"
        assert loaded.pob_url == pob_links[raw["pob_link_key"]]
        assert loaded.pob_url is not None and loaded.pob_url.startswith("https://")

    assert P.INVOKER_MANIFEST_JSON.is_file()
    assert P.MAA_MANIFEST_JSON.is_file()

    with pytest.raises(KeyError):
        get_build_manifest("nonexistent_build")


def test_list_build_manifests_skips_stray_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "stray_dir").mkdir()
    valid_dir = tmp_path / "sample_build"
    valid_dir.mkdir()
    (valid_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "sample_build",
                "name": "Sample Build",
                "version": "1.0.0",
                "game_version": "1.0",
                "built_with_project_version": get_project_version(),
                "language": "en",
                "class": "Monk",
                "ascendancy": "Invoker",
                "stages_dir": "stages",
                "pob2_dir": "pob2",
                "stage_count": 0,
                "pob_link_key": "sample",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(P, "BUILDS_DIR", tmp_path)
    manifests = list_build_manifests()
    assert [m.id for m in manifests] == ["sample_build"]
    assert manifests[0].pob_url is None


def test_manifest_rejects_future_built_with_project_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    major, minor, patch = parse_semver(get_project_version())
    future_version = f"{major}.{minor}.{patch + 1}"

    future_dir = tmp_path / "future_build"
    future_dir.mkdir()
    (future_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "future_build",
                "name": "Future Build",
                "version": "1.0.0",
                "game_version": "1.0",
                "built_with_project_version": future_version,
                "language": "en",
                "class": "Monk",
                "ascendancy": "Invoker",
                "stages_dir": "stages",
                "pob2_dir": "pob2",
                "stage_count": 0,
                "pob_link_key": "future",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(P, "BUILDS_DIR", tmp_path)
    with pytest.raises(ValueError, match="newer than current project version"):
        get_build_manifest("future_build")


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
    assert by_id["invoker_dagger_en"]["pob_url"] == invoker.pob_url
    assert by_id["maa_sword_zh_tw"]["version"] == maa.version
    assert by_id["maa_sword_zh_tw"]["pob_url"] == maa.pob_url

    with pytest.raises(SystemExit) as exc_info:
        cli_main(["--version"])
    assert exc_info.value.code == 0
    flag_out = capsys.readouterr().out
    assert project_version in flag_out
