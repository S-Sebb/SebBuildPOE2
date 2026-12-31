"""Regression checks for PoE2 1.0.0 addendum, 1.0.0b, and 1.0.0c data refresh."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

from sebbuild_poe2.core import paths as P


def _load_tree_nodes(path: Path) -> dict[str, dict]:
    return json.loads(path.read_text(encoding="utf-8"))["nodes"]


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
        P.CHAYULA_POB_DIR / "chayula_dagger_1.0.xml",
        P.MAA_POB_DIR / "maa_sword_1.0.xml",
    ]
    for xml_path in xml_paths:
        root = ET.parse(xml_path).getroot()
        specs = root.findall("./Tree/Spec")
        assert len(specs) == 10, xml_path.name
        import re as _re

        from sebbuild_poe2.core import jewel_engine as je

        geom = je.get_default_geometry()
        item_by_id = {el.attrib.get("id", ""): (el.text or "") for el in root.findall("./Items/Item")}
        isets_by_id = {el.attrib.get("id", ""): el for el in root.findall("./Items/ItemSet")}
        for idx, spec in enumerate(specs, start=1):
            title = spec.attrib.get("title", "")
            class_id = int(spec.attrib["classId"])
            start_nid = start_by_class_id[class_id]
            raw_ids = [tok for tok in spec.attrib.get("nodes", "").replace(",", " ").split() if tok]
            fn_allowed: set[str] = set()
            iset = isets_by_id.get(str(idx))
            if iset is not None:
                for sl in iset.findall("Slot"):
                    if sl.attrib.get("name", "").startswith("Jewel "):
                        it_txt = item_by_id.get(sl.attrib.get("itemId", ""), "")
                        m = _re.search(
                            r"Passives in Radius of (.+?) can be Allocated without being connected to your tree",
                            it_txt,
                        )
                        if m:
                            fn_allowed.update(geom.from_nothing_allocatable(m.group(1).strip()))
            _quest_nids = frozenset(
                {
                    "14354",
                    "17386",
                    "34570",
                    "49308",
                    "46213",
                    "49123",
                    "9654",
                    "48343",
                    "55625",
                    "22820",
                    "52660",
                    "7855",
                    "30762",
                    "61559",
                    "61963",
                    "64768",
                }
            )
            non_asc = {
                nid for nid in raw_ids if nid in nodes and not nodes[nid].get("ascendancyId") and nid not in _quest_nids
            }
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
            orphans = sorted(non_asc - seen - fn_allowed)
            assert not orphans, f"{xml_path.name}: {title} disconnected nodes: {orphans}"
