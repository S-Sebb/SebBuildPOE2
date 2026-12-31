"""Wave 23 regression tests: Exact PoE2 1.0 Timeless Jewel Engine, Trade2 URL builder & BFS labels."""

from __future__ import annotations

from pathlib import Path

import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import timeless_engine as te


def test_timeless_optional_lut_oracle_match() -> None:
    import ast

    from sebbuild_poe2.core import tree_graph as tg

    lut_path = Path.home() / "scratch" / "SebBuildPOE2" / "cache" / "timeless" / "timeless_luts.py"
    if not lut_path.is_file():
        pytest.skip("Offline PR #3194 LUT cache not present")
    mod = ast.parse(lut_path.read_text(encoding="utf-8"))
    constants: dict[str, object] = {}
    for stmt in mod.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id in ("BREAK_RECORDS", "OVERRIDE_RECORDS"):
                    constants[tgt.id] = ast.literal_eval(stmt.value)
    break_records = constants["BREAK_RECORDS"]
    override_records = constants["OVERRIDE_RECORDS"]
    assert isinstance(break_records, list) and isinstance(override_records, list)
    data = te.load_timeless_data()
    slots = data["jewel_slots"]
    raw_nodes = tg.load_raw_tree()["nodes"]
    # Verify golden break records & override records against upstream PR #3194 fixtures.
    for socket_id, expected_brk in break_records:
        got = te.compute_break_value(5998, te.HEROIC_TRAGEDY_VERSION, int(slots[str(socket_id)]))
        assert got == expected_brk, f"Mismatch for Heroic Tragedy socket={socket_id} seed=5998: {got} != {expected_brk}"
    for socket_id, expected_brk, seed, placements in override_records:
        got_brk = te.compute_break_value(seed, te.UNDYING_HATE_VERSION, int(slots[str(socket_id)]))
        assert got_brk == expected_brk, (
            f"Mismatch for Undying Hate socket={socket_id} seed={seed}: {got_brk} != {expected_brk}"
        )
        ov_names = [ov for ov, _ in placements]
        got = te.place_undying_hate_overrides(socket_id, expected_brk, ov_names)
        got_names = [str(raw_nodes[k].get("name", "")) for k in got]
        expected_names = [notable for _, notable in placements]
        assert got_names == expected_names, (
            f"Override mismatch socket={socket_id} seed={seed}: {got_names} != {expected_names}"
        )
    assert "heroic_tragedy" in data and "undying_hate" in data


def test_undying_hate_replaces_small_passives_heroic_tragedy_keeps_them() -> None:
    from sebbuild_poe2.unified import sim
    from sebbuild_poe2.unified.specs import get_build_spec

    spec = get_build_spec("maa_sword")
    chase = next(s for s in spec.stages if s.tier == "chase")
    geom = je.get_default_geometry()
    sock = "60735"
    in_rad = geom.conquered_nodes_in_very_large_radius(
        sock, include_small=True, include_attribute=False, include_notable=False, include_keystone=False
    )
    sample_small = sorted(nid for nid in in_rad if geom.is_small_passive(nid))[:3]
    assert sample_small
    shared = (sock, *sample_small)

    st_uh = sim.BuildState(
        spec=spec,
        stage=chase,
        ascendancy_id=spec.allowed_ascendancies[0],
        shared_nodes=shared,
        jewels={sock: je.UndyingHateJewel(leader="Tecrod", seed=500, socket_nid=sock)},
    )
    st_ht = sim.BuildState(
        spec=spec,
        stage=chase,
        ascendancy_id=spec.allowed_ascendancies[0],
        shared_nodes=shared,
        jewels={sock: je.HeroicTragedyJewel(leader="Vorana", seed=500, socket_nid=sock)},
    )
    ts_uh = sim.resolve_character_stats(st_uh, 1).tree_stats
    ts_ht = sim.resolve_character_stats(st_ht, 1).tree_stats
    for snid in sample_small:
        assert ts_uh.get(f"conquered_small_nid:{snid}") == 1.0
        assert f"conquered_small_nid:{snid}" not in ts_ht


def test_timeless_tribute_scaling_and_thresholds() -> None:
    data = te.load_timeless_data()
    sock = next(iter(data["undying_hate"]["sockets"]))
    nids = [str(n) for n in data["undying_hate"]["sockets"][sock][:4]]
    r_low = te.evaluate_timeless_seed(
        "undying_hate", sock, int(data["undying_hate"]["seed_min"]), nids, num_small=2, num_attr=1
    )
    r_high = te.evaluate_timeless_seed(
        "undying_hate", sock, int(data["undying_hate"]["seed_min"]), nids, num_small=30, num_attr=20
    )
    assert r_low.total_tribute >= 13
    assert r_high.total_tribute >= 210
    assert r_high.total_tribute > r_low.total_tribute
