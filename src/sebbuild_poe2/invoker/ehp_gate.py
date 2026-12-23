"""Compatibility shim re-exporting shared ``sebbuild_poe2.core.ehp_gate``."""

from __future__ import annotations

from sebbuild_poe2.core.ehp_gate import (
    DEF_EHP_TARGETS,
    POB_EHP_FLOOR_CHASE,
    POB_EHP_FLOOR_LATE,
    SIM_EHP_FLOORS,
    _canonicalize_element,
    _core_pob_ehp,
    assert_pob_ehp,
    assert_pob_ehp_values,
    atomic_write_json,
    compute_raw_section_gameplay_hash,
    compute_xml_gameplay_hash,
    detect_pob2_version,
    has_live_pob_ehp_env,
    make_pob_ehp_verification_record,
    measure_pob_ehp,
    meets_ehp_floor,
    verify_export_pob_ehp_gate,
)

__all__ = [
    "DEF_EHP_TARGETS",
    "POB_EHP_FLOOR_CHASE",
    "POB_EHP_FLOOR_LATE",
    "SIM_EHP_FLOORS",
    "_canonicalize_element",
    "_core_pob_ehp",
    "assert_pob_ehp",
    "assert_pob_ehp_values",
    "atomic_write_json",
    "compute_raw_section_gameplay_hash",
    "compute_xml_gameplay_hash",
    "detect_pob2_version",
    "has_live_pob_ehp_env",
    "make_pob_ehp_verification_record",
    "measure_pob_ehp",
    "meets_ehp_floor",
    "verify_export_pob_ehp_gate",
]
