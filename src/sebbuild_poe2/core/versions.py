"""Project and per-build versioning and manifest helpers for SebBuildPOE2."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import paths as P

_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")

REQUIRED_MANIFEST_FIELDS: tuple[str, ...] = (
    "id",
    "name",
    "version",
    "game_version",
    "built_with_project_version",
    "language",
    "class",
    "ascendancy",
    "stages_dir",
    "pob2_dir",
    "stage_count",
    "pob_link_key",
)


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a strict ``X.Y.Z`` SemVer string into a ``(major, minor, patch)`` tuple."""
    match = _SEMVER_RE.fullmatch(version)
    if match is None:
        raise ValueError(f"Invalid SemVer version: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


@dataclass(frozen=True)
class BuildManifest:
    """Structured metadata for a single build pack under ``builds/<build_id>/``."""

    id: str
    name: str
    version: str
    game_version: str
    built_with_project_version: str
    language: str
    class_name: str
    ascendancy: str
    stages_dir: str
    pob2_dir: str
    stage_count: int
    pob_link_key: str
    build_dir: Path

    @property
    def rel_path(self) -> str:
        """Repository-relative POSIX path to the build folder."""
        try:
            return self.build_dir.relative_to(P.REPO_ROOT).as_posix()
        except ValueError:
            return self.build_dir.as_posix()

    @property
    def pob_url(self) -> str | None:
        """Resolve the current PoB2 share URL dynamically from ``pob2/pob_links.json``."""
        links_path = self.build_dir / self.pob2_dir / "pob_links.json"
        if not links_path.is_file():
            return None
        links = json.loads(links_path.read_text(encoding="utf-8"))
        if not isinstance(links, dict):
            return None
        value = links.get(self.pob_link_key)
        return str(value) if isinstance(value, str) and value else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "game_version": self.game_version,
            "built_with_project_version": self.built_with_project_version,
            "language": self.language,
            "class": self.class_name,
            "ascendancy": self.ascendancy,
            "stages_dir": self.stages_dir,
            "pob2_dir": self.pob2_dir,
            "stage_count": self.stage_count,
            "pob_link_key": self.pob_link_key,
            "pob_url": self.pob_url,
            "path": self.rel_path,
        }


def get_project_version() -> str:
    """Return the repository project version from root ``VERSION`` (or installed metadata)."""
    if P.PROJECT_VERSION_FILE.is_file():
        version = P.PROJECT_VERSION_FILE.read_text(encoding="utf-8").strip()
    else:
        version = metadata.version("sebbuild-poe2").strip()
    parse_semver(version)
    return version


def _load_manifest(build_dir: Path) -> BuildManifest:
    manifest_path = build_dir / "manifest.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise TypeError(f"Manifest must be a JSON object: {manifest_path}")

    missing = [field for field in REQUIRED_MANIFEST_FIELDS if field not in raw]
    if missing:
        raise ValueError(f"Manifest {manifest_path} missing required fields: {', '.join(missing)}")

    stage_count = raw["stage_count"]
    if isinstance(stage_count, bool) or not isinstance(stage_count, int):
        raise TypeError(f"Manifest {manifest_path} has non-integer stage_count: {stage_count!r}")

    version = str(raw["version"])
    built_with_project_version = str(raw["built_with_project_version"])
    parse_semver(version)
    project_version = get_project_version()
    if parse_semver(built_with_project_version) > parse_semver(project_version):
        raise ValueError(
            f"Manifest {manifest_path} built_with_project_version={built_with_project_version!r} "
            f"is newer than current project version {project_version!r}"
        )

    return BuildManifest(
        id=str(raw["id"]),
        name=str(raw["name"]),
        version=version,
        game_version=str(raw["game_version"]),
        built_with_project_version=built_with_project_version,
        language=str(raw["language"]),
        class_name=str(raw["class"]),
        ascendancy=str(raw["ascendancy"]),
        stages_dir=str(raw["stages_dir"]),
        pob2_dir=str(raw["pob2_dir"]),
        stage_count=stage_count,
        pob_link_key=str(raw["pob_link_key"]),
        build_dir=build_dir,
    )


def list_build_manifests() -> list[BuildManifest]:
    """Return sorted ``BuildManifest`` records for every build subfolder containing ``manifest.json``."""
    if not P.BUILDS_DIR.is_dir():
        return []
    manifests: list[BuildManifest] = []
    for entry in sorted(P.BUILDS_DIR.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not (entry / "manifest.json").is_file():
            continue
        manifests.append(_load_manifest(entry))
    return manifests


def get_build_manifest(build_id: str) -> BuildManifest:
    """Return the ``BuildManifest`` for ``build_id``, raising ``KeyError`` if unknown."""
    if not build_id or Path(build_id).name != build_id or build_id in (".", ".."):
        raise KeyError(f"Unknown build id: {build_id!r}")
    build_dir = P.BUILDS_DIR / build_id
    if not build_dir.is_dir() or not (build_dir / "manifest.json").is_file():
        raise KeyError(f"Unknown build id: {build_id!r}")
    return _load_manifest(build_dir)
