"""Shared PoB2 v0.26.0 TotalEHP export-gate, XML gameplay hashing, and atomic persistence helpers.

Authoritative PoB2 v0.26.0 raw headless requirements (default Average luck,
``EHPUnluckyWorstOf=1``, Pinnacle boss, default enemy damage/config, actual
exported main skill and active weapon set):
- Late (stage 9):  unrounded ``TotalEHP >= 12000.0``
- Chase (stage 10): unrounded ``TotalEHP > 15000.0`` (strictly greater)

Used by both ``invoker`` and ``maa_sword`` builders so EHP floor checks,
gameplay-bound XML hashes, PoB2 version detection, and atomic results JSON
updates follow one canonical implementation.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

POB_EHP_FLOOR_LATE: float = 12000.0
POB_EHP_FLOOR_CHASE: float = 15000.0

# Simulator-side search floors include a modest safety margin so sim-qualified
# finalists reliably clear the authoritative unrounded raw PoB2 gate.
# NEVER treat simulator EHP estimates as proof; actual raw headless PoB2
# measurement is the authoritative gate.
SIM_EHP_FLOORS: dict[str, float] = {
    "early": 0.0,
    "mid": 0.0,
    "late": 12600.0,
    "chase": 15750.0,
}

# Soft defense targets used for capped defense scoring: below target the score
# rewards climbing cleanly to qualification; above target defense reward stops
# growing (leaving at most a tiny bounded tie-breaker for efficient near-ties).
DEF_EHP_TARGETS: dict[str, float] = {
    "early": 10000.0,
    "mid": 11000.0,
    "late": 12600.0,
    "chase": 15750.0,
}

try:
    from sebbuild_poe2.core import pob_ehp as _core_pob_ehp
except ImportError:
    _core_pob_ehp = None


def meets_ehp_floor(tier: str, total_ehp: float) -> bool:
    """Return True iff unrounded raw PoB2 ``total_ehp`` satisfies the tier floor."""
    t = str(tier).strip().lower()
    try:
        val = float(total_ehp)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(val) or val < 0.0:
        return False
    if _core_pob_ehp is not None and hasattr(_core_pob_ehp, "meets_ehp_floor"):
        return bool(_core_pob_ehp.meets_ehp_floor(t, val))
    if t == "late":
        return val >= POB_EHP_FLOOR_LATE
    if t == "chase":
        return val > POB_EHP_FLOOR_CHASE
    if t in ("early", "mid"):
        return True
    raise ValueError(f"Unknown endgame tier for PoB EHP floor: {tier!r}")


def assert_pob_ehp_values(ehp_by_tier: Mapping[str, float]) -> dict[str, float]:
    """Validate unrounded PoB2 TotalEHP mapping for required ``late`` and ``chase`` tiers."""
    missing = [t for t in ("late", "chase") if t not in ehp_by_tier or ehp_by_tier[t] is None]
    if missing:
        raise ValueError(f"Missing required PoB2 TotalEHP measurements for tiers: {missing}")
    out: dict[str, float] = {}
    failures: list[str] = []
    for t in ("early", "mid", "late", "chase"):
        if t in ehp_by_tier and ehp_by_tier[t] is not None:
            v = float(ehp_by_tier[t])
            out[t] = v
            if t in ("late", "chase") and not meets_ehp_floor(t, v):
                op = ">=" if t == "late" else ">"
                floor = POB_EHP_FLOOR_LATE if t == "late" else POB_EHP_FLOOR_CHASE
                failures.append(f"{t}: unrounded TotalEHP={v!r} fails hard floor ({op} {floor})")
    if failures:
        raise ValueError("PoB2 raw TotalEHP gate failed: " + "; ".join(failures))
    return out


def has_live_pob_ehp_env() -> bool:
    """Return True when shared ``core.pob_ehp`` and required PoB2 env vars are configured."""
    return (
        _core_pob_ehp is not None
        and bool(os.environ.get("SEBBUILD_POB2_SRC"))
        and bool(os.environ.get("SEBBUILD_LUAJIT"))
    )


def detect_pob2_version(default: str = "unknown") -> str:
    """Read PoB2 version from ``SEBBUILD_POB2_SRC/../manifest.xml`` when available."""
    pob_src = os.environ.get("SEBBUILD_POB2_SRC", "").strip()
    if not pob_src:
        return default
    manifest = Path(pob_src).parent / "manifest.xml"
    if not manifest.is_file():
        return default
    try:
        version = ET.parse(manifest).find("Version")
    except ET.ParseError:
        return default
    return str(version.get("number", default)) if version is not None else default


def measure_pob_ehp(xml_text: str) -> dict[str, float]:
    """Measure unrounded raw headless PoB2 TotalEHP via ``sebbuild_poe2.core.pob_ehp``."""
    if _core_pob_ehp is None or not hasattr(_core_pob_ehp, "measure_pob_ehp"):
        raise RuntimeError(
            "Live PoB2 TotalEHP measurement requires sebbuild_poe2.core.pob_ehp "
            "and SEBBUILD_POB2_SRC / SEBBUILD_LUAJIT / LUA_PATH / LUA_CPATH."
        )
    return dict(_core_pob_ehp.measure_pob_ehp(xml_text))


def assert_pob_ehp(xml_text: str) -> dict[str, float]:
    """Measure and assert raw headless PoB2 TotalEHP via ``sebbuild_poe2.core.pob_ehp``."""
    if _core_pob_ehp is not None and hasattr(_core_pob_ehp, "assert_pob_ehp"):
        res = dict(_core_pob_ehp.assert_pob_ehp(xml_text))
        assert_pob_ehp_values(res)
        return res
    raise RuntimeError(
        "Live PoB2 TotalEHP assertion requires sebbuild_poe2.core.pob_ehp "
        "and SEBBUILD_POB2_SRC / SEBBUILD_LUAJIT / LUA_PATH / LUA_CPATH."
    )


def _canonicalize_element(elem: ET.Element) -> str:
    """Deterministic canonical XML serialization stripping whitespace-only text noise."""
    parts: list[str] = [f"<{elem.tag}"]
    for k in sorted(elem.attrib.keys()):
        parts.append(f' {k}="{elem.attrib[k]}"')
    parts.append(">")
    txt = (elem.text or "").strip()
    if txt:
        parts.append(txt)
    for child in elem:
        parts.append(_canonicalize_element(child))
    parts.append(f"</{elem.tag}>")
    return "".join(parts)


_RAW_CONFIG_RE = re.compile(r"<Config\b[^>]*>.*?</Config>", flags=re.DOTALL)


def compute_xml_gameplay_hash(xml_text: str) -> str:
    """Compute SHA-256 over canonicalized gameplay-defining sections of a PoB2 XML export.

    Includes ``<Build>`` structural attributes (excluding cached ``<PlayerStat>``
    display rows), ``<Tree>``, ``<Skills>``, ``<Items>``, and ``<Config>`` (including
    the raw verbatim ``<Config>`` block so XML 1.0 attribute-whitespace normalization
    cannot conflate literal ``\\n\\t`` with ``&#10;&#09;`` or spaces in PoB2 quest
    inputs); excludes ``<Notes>`` so cosmetic notes or share-link updates do not
    invalidate a gameplay-identical PoB2 proof.
    """
    root = ET.fromstring(xml_text)
    h = hashlib.sha256()
    for tag in ("Build", "Tree", "Skills", "Items", "Config"):
        sec = root.find(tag)
        if sec is None:
            continue
        if tag == "Build":
            build_copy = ET.Element("Build", dict(sec.attrib))
            h.update(_canonicalize_element(build_copy).encode("utf-8"))
        else:
            h.update(_canonicalize_element(sec).encode("utf-8"))
    raw_cfg = _RAW_CONFIG_RE.search(xml_text)
    if raw_cfg is not None:
        h.update(b"\x00RAW_CONFIG\x00")
        h.update(raw_cfg.group(0).encode("utf-8"))
    return h.hexdigest()


def compute_raw_section_gameplay_hash(xml_text: str) -> str:
    """Compute SHA-256 over verbatim raw ``<Build ...>`` attributes and ``<Tree>``, ``<Skills>``, ``<Items>``, ``<Config>`` slices.

    Ignores ``<PlayerStat>`` and ``<Notes>`` without ``ET.fromstring`` attribute whitespace
    normalization, matching ``maa_sword.builder.canonical_pob_gameplay_sha256``.
    """
    parts: list[str] = []
    m_build = re.search(r"<Build\b[^>]*>", xml_text)
    if m_build is not None:
        parts.append(m_build.group(0))
    for tag in ("Tree", "Skills", "Items", "Config"):
        m = re.search(rf"<{tag}\b[^>]*>.*?</{tag}>", xml_text, flags=re.DOTALL)
        if m is not None:
            parts.append(m.group(0))
        else:
            m_empty = re.search(rf"<{tag}\b[^>]*/>", xml_text)
            if m_empty is not None:
                parts.append(m_empty.group(0))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def atomic_write_json(path: Path | str, data: object, *, trailing_newline: bool = False) -> None:
    """Atomically persist formatted JSON to ``path`` using temp-file + ``os.replace``."""
    rp = Path(path)
    payload = json.dumps(data, indent=2) + ("\n" if trailing_newline else "")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{rp.name}.", suffix=".tmp", dir=str(rp.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, rp)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def make_pob_ehp_verification_record(
    xml_text: str,
    unrounded_total_ehp: Mapping[str, float],
    *,
    pob2_version: str = "0.26.0",
    ehp_unlucky_worst_of: int = 1,
    enemy_profile: str = "Pinnacle",
) -> dict[str, Any]:
    """Build a verified raw headless PoB2 EHP record bound to exact XML gameplay content."""
    validated = assert_pob_ehp_values(unrounded_total_ehp)
    if int(ehp_unlucky_worst_of) != 1:
        raise ValueError(f"PoB2 EHP verification requires EHPUnluckyWorstOf=1, got {ehp_unlucky_worst_of!r}")
    return {
        "gameplay_sha256": compute_xml_gameplay_hash(xml_text),
        "pob2_version": str(pob2_version),
        "ehp_unlucky_worst_of": 1,
        "enemy_profile": str(enemy_profile),
        "thresholds": {
            "late_min_inclusive": POB_EHP_FLOOR_LATE,
            "chase_min_strict": POB_EHP_FLOOR_CHASE,
        },
        "unrounded_total_ehp": validated,
    }


def verify_export_pob_ehp_gate(
    xml_text: str,
    *,
    results_doc: Mapping[str, Any] | None = None,
    upload: bool = False,
    assert_fn: Callable[[str], Mapping[str, float]] | None = None,
) -> dict[str, float]:
    """Enforce hard raw PoB2 TotalEHP gate before live publish and offline export."""
    if assert_fn is not None:
        return assert_pob_ehp_values(assert_fn(xml_text))

    if has_live_pob_ehp_env():
        return assert_pob_ehp(xml_text)

    verif = (results_doc or {}).get("pob_ehp_verification") if isinstance(results_doc, Mapping) else None
    actual_hash = compute_xml_gameplay_hash(xml_text)

    if upload:
        if _core_pob_ehp is not None:
            return assert_pob_ehp(xml_text)
        if verif is None:
            raise ValueError(
                "Refusing live publish without raw headless PoB2 TotalEHP verification: "
                "neither sebbuild_poe2.core.pob_ehp nor a bound pob_ehp_verification record is present."
            )
    if verif is None:
        raise ValueError(
            "Export PoB2 TotalEHP gate failed: missing gameplay-bound 'pob_ehp_verification' "
            "record in results JSON and live PoB2 environment is not configured."
        )
    if not isinstance(verif, Mapping):
        raise TypeError("Export PoB2 TotalEHP gate failed: 'pob_ehp_verification' must be a mapping.")
    if int(verif.get("ehp_unlucky_worst_of", 0)) != 1:
        raise ValueError(
            f"Export PoB2 TotalEHP gate failed: verification used EHPUnluckyWorstOf="
            f"{verif.get('ehp_unlucky_worst_of')!r}, required 1 (Average luck)."
        )
    expected_hash = str(verif.get("gameplay_sha256", ""))
    if expected_hash != actual_hash:
        raise ValueError(
            "Export PoB2 TotalEHP gate failed: XML gameplay content hash "
            f"{actual_hash[:16]}... does not match verified raw PoB2 hash {expected_hash[:16]}... "
            "(re-run raw headless PoB2 EHP verification after any tree/skill/gear/config change)."
        )
    raw_ehp = verif.get("unrounded_total_ehp")
    if raw_ehp is None:
        raise ValueError("Export PoB2 TotalEHP gate failed: missing 'unrounded_total_ehp' map.")
    if not isinstance(raw_ehp, Mapping):
        raise TypeError("Export PoB2 TotalEHP gate failed: 'unrounded_total_ehp' must be a mapping.")
    return assert_pob_ehp_values(raw_ehp)
