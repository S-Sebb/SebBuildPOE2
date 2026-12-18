"""Regression checks for PoE2 1.0.0 addendum, 1.0.0b, and 1.0.0c data refresh."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

from sebbuild_poe2.core import paths as P

EXPECTED_ECONOMY_CATEGORIES = {
    "Currency",
    "Runes",
    "SoulCores",
    "Delirium",
    "UncutGems",
    "LineageSupportGems",
}


def _load_tree_nodes(path: Path) -> dict[str, dict]:
    return json.loads(path.read_text(encoding="utf-8"))["nodes"]


def test_patch_notes_100_addendum_and_100bc_present() -> None:
    notes_dir = P.DATA_DIR / "reference" / "patch_notes"
    v100 = (notes_dir / "Version_1.0.0.txt").read_text(encoding="utf-8")
    assert "11/12/26" in v100
    assert (notes_dir / "Version_1.0.0b.txt").is_file()
    assert (notes_dir / "Version_1.0.0c.txt").is_file()


def test_passive_trees_removed_greatsword_edge_and_normalized_ascendancy_id() -> None:
    for filename in ("tree-1.0.0.json", "poe2db_tree_1.0_us.json"):
        path = P.DATA_DIR / "reference" / filename
        raw = json.loads(path.read_text(encoding="utf-8"))
        nodes = raw["nodes"]
        assert "58815" not in nodes["37084"].get("out", []), filename
        assert "37084" not in nodes["58815"].get("in", []), filename
        asc_by_name = [nid for nid, node in nodes.items() if "ascendancyName" in node]
        asc_by_id = [nid for nid, node in nodes.items() if node.get("ascendancyId")]
        assert asc_by_name == [], filename
        assert len(asc_by_id) == 678, filename

    slim = json.loads((P.DATA_DIR / "reference" / "tree-1.0.0.json").read_text(encoding="utf-8"))
    assert "sprites" not in slim
    assert "assets" not in slim


def test_poe2db_refreshed_item_dumps() -> None:
    hinekora = (P.POE2DB_DIR / "Hinekoras_Sight.txt").read_text(encoding="utf-8")
    assert "Level 24" in hinekora

    cradle = (P.POE2DB_DIR / "Cradle_of_Blood.txt").read_text(encoding="utf-8")
    makoto = (P.POE2DB_DIR / "Makoto.txt").read_text(encoding="utf-8")
    assert len(cradle) > 1500 and "Anemic Flask" in cradle
    assert len(makoto) > 2000 and "Perfect Draw" in makoto


def test_economy_snapshot_2026_12_18_schema() -> None:
    snap_path = P.REPO_ROOT / "src" / "sebbuild_poe2" / "invoker" / "economy_snapshot_2026_12_18.json"
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap["league"] == "Conquerors of Wraeclast"
    assert snap["snapshot_date"] == "2026-12-18"
    assert snap["primary_currency"] == "divine"
    cats = snap["categories"]
    assert set(cats.keys()) == EXPECTED_ECONOMY_CATEGORIES
    for cat in EXPECTED_ECONOMY_CATEGORIES:
        assert len(cats[cat]) > 0, cat


def test_all_shipped_invoker_and_maa_specs_connected_on_100c_tree() -> None:
    nodes = _load_tree_nodes(P.DATA_DIR / "reference" / "tree-1.0.0.json")
    adj: dict[str, set[str]] = {nid: set() for nid in nodes}
    for nid, node in nodes.items():
        for out_id in node.get("out", []):
            if out_id in adj:
                adj[nid].add(out_id)
                adj[out_id].add(nid)
    start_by_class_id: dict[int, str] = {}
    for nid, node in nodes.items():
        idxs = node.get("classStartIndex")
        if isinstance(idxs, list):
            for idx in idxs:
                start_by_class_id[int(idx)] = nid
        elif idxs is not None:
            start_by_class_id[int(idxs)] = nid

    xml_paths = [
        P.REPO_ROOT / "builds" / "invoker_dagger_en" / "pob2" / "invoker.xml",
        P.REPO_ROOT / "builds" / "maa_sword_zh_tw" / "pob2" / "master_at_arms_sword_10stage.xml",
    ]
    for xml_path in xml_paths:
        root = ET.parse(xml_path).getroot()
        specs = root.findall("./Tree/Spec")
        assert len(specs) == 10, xml_path.name
        for spec in specs:
            title = spec.attrib.get("title", "")
            class_id = int(spec.attrib["classId"])
            start_nid = start_by_class_id[class_id]
            raw_ids = [tok for tok in spec.attrib.get("nodes", "").replace(",", " ").split() if tok]
            non_asc = {nid for nid in raw_ids if nid in nodes and not nodes[nid].get("ascendancyId")}
            assert adj[start_nid] & non_asc, (
                f"{xml_path.name}: {title} not attached to classId {class_id} start {start_nid}"
            )
            seen = {start_nid}
            queue = deque([start_nid])
            while queue:
                cur = queue.popleft()
                for nxt in adj[cur]:
                    if nxt in non_asc and nxt not in seen:
                        seen.add(nxt)
                        queue.append(nxt)
            orphans = sorted(non_asc - seen)
            assert not orphans, f"{xml_path.name}: {title} disconnected nodes: {orphans}"
