"""Regression tests for shared core build-pack orchestration (`core.ehp_gate`, `core.stage_pack`, `core.tree_opt_helpers`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sebbuild_poe2.core import ehp_gate as core_ehp_gate
from sebbuild_poe2.core import stage_pack
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.invoker import ehp_gate as inv_ehp_gate
from sebbuild_poe2.maa_sword import builder as maa_builder


def test_core_ehp_gate_shared_by_invoker_and_maa(tmp_path: Path) -> None:
    """Both Invoker compatibility shim and MAA builder delegate cleanly to `core.ehp_gate`."""
    assert inv_ehp_gate.compute_xml_gameplay_hash is core_ehp_gate.compute_xml_gameplay_hash
    assert inv_ehp_gate.verify_export_pob_ehp_gate is core_ehp_gate.verify_export_pob_ehp_gate
    assert inv_ehp_gate.meets_ehp_floor is core_ehp_gate.meets_ehp_floor

    xml_sample = (
        '<PathOfBuilding2><Build level="95"><PlayerStat stat="TotalEHP" value="1"/></Build>'
        '<Tree><Spec nodes="1,2"/></Tree><Skills/><Items/><Config><Input name="a" string="b"/></Config>'
        "<Notes>first</Notes></PathOfBuilding2>"
    )
    xml_notes_changed = xml_sample.replace("first", "second").replace('value="1"', 'value="99999"')
    assert core_ehp_gate.compute_xml_gameplay_hash(xml_sample) == core_ehp_gate.compute_xml_gameplay_hash(
        xml_notes_changed
    )
    assert maa_builder.canonical_pob_gameplay_sha256(xml_sample) == core_ehp_gate.compute_raw_section_gameplay_hash(
        xml_notes_changed
    )

    out_json = tmp_path / "atomic_test.json"
    core_ehp_gate.atomic_write_json(out_json, {"ok": True, "n": 42}, trailing_newline=True)
    assert out_json.read_text(encoding="utf-8").endswith("\n")


@pytest.mark.parametrize("pack_name", ["invoker", "maa"])
def test_unified_stage_pack_audits_all_10_stages(pack_name: stage_pack.PackName) -> None:
    """Unified `core.stage_pack` loads and validates all 10 stages for both Invoker and Master at Arms."""
    pv = stage_pack.load_stage_pack(pack_name)
    assert len(pv.stages) == 10
    report = stage_pack.audit_stage_pack(pv)
    assert report.ok, f"{pack_name} audit errors: {report.errors}"
    assert all(v == 0 for v in report.campaign_respecs.values()), report.campaign_respecs
    assert all(v == 0 for v in report.open_attr_bridges.values()), report.open_attr_bridges


def test_propagate_nested_stage_swap_preserves_monotonicity_and_budgets() -> None:
    """Shared `propagate_nested_stage_swap` pulls already-later nodes forward with 0 respec."""
    adj = {
        "0": ["1", "2"],
        "1": ["0", "3", "4"],
        "2": ["0", "5"],
        "3": ["1"],
        "4": ["1"],
        "5": ["2"],
    }
    cur = {
        1: {"1", "3"},
        2: {"1", "3", "4"},
        3: {"1", "2", "3", "4"},
    }
    nxt = toh.propagate_nested_stage_swap(
        cur,
        1,
        drop_nodes={"3"},
        add_nodes={"4"},
        root="0",
        adj=adj,
        stage_range=(1, 2, 3),
    )
    assert nxt is not None
    assert nxt[1] == {"1", "4"}
    assert nxt[2] == {"1", "3", "4"}
    assert nxt[3] == {"1", "2", "3", "4"}
    assert nxt[1] <= nxt[2] <= nxt[3]
