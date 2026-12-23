"""Unified 10-stage build-pack reader & invariant auditor across Invoker and Master at Arms.

Normalizes the different saved-results JSON layouts (``invoker_results.json``
under ``v8_2_nested`` vs ``maa_sword_results.json`` top-level + ``campaign_stages``)
into a single ``StageView`` / ``PackView`` model so audits, CLI tooling, and
cross-pack integrity tests share one canonical interface without changing
committed results schemas.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core.tree_audit import audit_attribute_node_hygiene
from sebbuild_poe2.core.tree_graph import TreeGraph

PackName = Literal["invoker", "maa"]

_ENDGAME_TIERS: tuple[tuple[int, str], ...] = (
    (7, "early"),
    (8, "mid"),
    (9, "late"),
    (10, "chase"),
)

_INVOKER_STAGE_FILENAMES: dict[int, str] = {
    1: "Invoker_Dagger_Act_1.build",
    2: "Invoker_Dagger_Act_2.build",
    3: "Invoker_Dagger_Act_3.build",
    4: "Invoker_Dagger_Act_4.build",
    5: "Invoker_Dagger_Act_5.build",
    6: "Invoker_Dagger_Act_6.build",
    7: "Invoker_Dagger_Early_Endgame.build",
    8: "Invoker_Dagger_Mid_Endgame.build",
    9: "Invoker_Dagger_Late_Endgame.build",
    10: "Invoker_Dagger_Chase.build",
}

_MAA_STAGE_FILENAMES: dict[int, str] = {
    1: "Master_at_Arms_Sword_Act_1.build",
    2: "Master_at_Arms_Sword_Act_2.build",
    3: "Master_at_Arms_Sword_Act_3.build",
    4: "Master_at_Arms_Sword_Act_4.build",
    5: "Master_at_Arms_Sword_Act_5.build",
    6: "Master_at_Arms_Sword_Act_6.build",
    7: "Master_at_Arms_Sword_Early_Endgame.build",
    8: "Master_at_Arms_Sword_Mid_Endgame.build",
    9: "Master_at_Arms_Sword_Late_Endgame.build",
    10: "Master_at_Arms_Sword_Chase.build",
}


@dataclass(frozen=True)
class StageView:
    """Normalized representation of a single stage (1..10) in any 10-stage build pack."""

    stage: int
    label: str
    alloc_nodes: tuple[str, ...]
    ws1_nodes: tuple[str, ...]
    ws2_nodes: tuple[str, ...]
    asc_nodes: tuple[str, ...]
    disconnected_nodes: tuple[str, ...]
    travel_map: dict[str, str]
    build_path: Path


@dataclass(frozen=True)
class PackView:
    """Normalized 10-stage build pack view for either Invoker Dagger or Master at Arms Sword."""

    pack: PackName
    class_name: str
    root_node: str
    results_path: Path
    pob_xml_path: Path
    pob_links_path: Path
    pob_url: str
    stages: dict[int, StageView]


@dataclass(frozen=True)
class PackAuditReport:
    """Result of running shared 10-stage invariants across a ``PackView``."""

    pack: PackName
    ok: bool
    errors: tuple[str, ...]
    campaign_respecs: dict[str, int]
    open_attr_bridges: dict[int, int]
    guide_line_counts: dict[int, int]


def load_stage_pack(pack: PackName) -> PackView:
    """Load and normalize all 10 stages for ``pack`` (``'invoker'`` or ``'maa'``)."""
    if pack == "invoker":
        raw = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
        v82 = raw["v8_2_nested"]
        links = json.loads((P.INVOKER_POB_DIR / "pob_links.json").read_text(encoding="utf-8"))
        pob_url = str(links.get("invoker") or links.get("invoker_dagger_v10_10stage") or "")
        root = "44683"
        tmaps_end = v82.get("settled_endgame_travel_maps") or {}
        stages: dict[int, StageView] = {}
        for act in range(1, 7):
            meta = v82["campaign_stage_meta"][str(act)]
            tmap_raw = meta.get("travel_map") or {}
            stages[act] = StageView(
                stage=act,
                label=f"Act {act}",
                alloc_nodes=tuple(sorted((str(n) for n in v82["campaign_nodes"][str(act)]), key=int)),
                ws1_nodes=(),
                ws2_nodes=(),
                asc_nodes=tuple(sorted((str(n) for n in (meta.get("asc_nodes") or ())), key=int)),
                disconnected_nodes=(),
                travel_map={str(k): str(v) for k, v in tmap_raw.items()},
                build_path=P.INVOKER_STAGES_DIR / _INVOKER_STAGE_FILENAMES[act],
            )
        for st_num, tier in _ENDGAME_TIERS:
            rec = v82[tier]
            tmap_raw = tmaps_end.get(tier) or rec.get("travel_map") or {}
            stages[st_num] = StageView(
                stage=st_num,
                label=tier.title(),
                alloc_nodes=tuple(sorted((str(n) for n in rec["nodes"]), key=int)),
                ws1_nodes=(),
                ws2_nodes=(),
                asc_nodes=tuple(sorted((str(n) for n in (rec.get("asc_nodes") or ())), key=int)),
                disconnected_nodes=tuple(sorted((str(n) for n in (rec.get("disconnected_nodes") or ())), key=int)),
                travel_map={str(k): str(v) for k, v in tmap_raw.items()},
                build_path=P.INVOKER_STAGES_DIR / _INVOKER_STAGE_FILENAMES[st_num],
            )
        return PackView(
            pack="invoker",
            class_name="Monk",
            root_node=root,
            results_path=P.INVOKER_RESULTS_JSON,
            pob_xml_path=P.INVOKER_POB_DIR / "invoker.xml",
            pob_links_path=P.INVOKER_POB_DIR / "pob_links.json",
            pob_url=pob_url,
            stages=stages,
        )

    if pack == "maa":
        raw = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
        links = json.loads((P.MAA_POB_DIR / "pob_links.json").read_text(encoding="utf-8"))
        pob_url = str(links.get("master_at_arms_sword_10stage") or "")
        root = "50986"
        acts = raw["campaign_stages"]["acts"]
        stages = {}
        for act in range(1, 7):
            ad = acts[f"act_{act}"]
            tmap_raw = ad.get("travel_allocs") or {}
            stages[act] = StageView(
                stage=act,
                label=f"Act {act}",
                alloc_nodes=tuple(sorted((str(n) for n in ad["alloc_nodes"] if str(n) != root), key=int)),
                ws1_nodes=tuple(sorted((str(n) for n in (ad.get("weapon_set_1_nodes") or ())), key=int)),
                ws2_nodes=tuple(sorted((str(n) for n in (ad.get("weapon_set_2_nodes") or ())), key=int)),
                asc_nodes=tuple(sorted((str(n) for n in (ad.get("asc_nodes") or ())), key=int)),
                disconnected_nodes=(),
                travel_map={str(k): str(v) for k, v in tmap_raw.items()},
                build_path=P.MAA_STAGES_DIR / _MAA_STAGE_FILENAMES[act],
            )
        for st_num, tier in _ENDGAME_TIERS:
            rec = raw[tier]
            tmap_raw = rec.get("travel_allocs") or {}
            stages[st_num] = StageView(
                stage=st_num,
                label=tier.title(),
                alloc_nodes=tuple(sorted((str(n) for n in rec["alloc_nodes"] if str(n) != root), key=int)),
                ws1_nodes=tuple(sorted((str(n) for n in (rec.get("weapon_set_1_nodes") or ())), key=int)),
                ws2_nodes=tuple(sorted((str(n) for n in (rec.get("weapon_set_2_nodes") or ())), key=int)),
                asc_nodes=tuple(sorted((str(n) for n in (rec.get("asc_nodes") or ())), key=int)),
                disconnected_nodes=tuple(sorted((str(n) for n in (rec.get("disconnected_nodes") or ())), key=int)),
                travel_map={str(k): str(v) for k, v in tmap_raw.items()},
                build_path=P.MAA_STAGES_DIR / _MAA_STAGE_FILENAMES[st_num],
            )
        return PackView(
            pack="maa",
            class_name="Duelist",
            root_node=root,
            results_path=P.MAA_RESULTS_JSON,
            pob_xml_path=P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml",
            pob_links_path=P.MAA_POB_DIR / "pob_links.json",
            pob_url=pob_url,
            stages=stages,
        )

    raise ValueError(f"Unknown build pack: {pack!r}")


def audit_stage_pack(pack: PackView) -> PackAuditReport:
    """Run shared 10-stage tree, transition, bridge, guide, and URL invariants on ``pack``."""
    errors: list[str] = []
    campaign_respecs: dict[str, int] = {}
    open_attr_bridges: dict[int, int] = {}
    guide_line_counts: dict[int, int] = {}

    tg = TreeGraph(pack.class_name, roots=[pack.root_node])
    if not pack.pob_url.startswith("https://poe.ninja/poe2/pob/"):
        errors.append(f"{pack.pack}: invalid pob_url={pack.pob_url!r}")
    if not pack.pob_xml_path.is_file():
        errors.append(f"{pack.pack}: missing PoB2 XML {pack.pob_xml_path}")

    for s in range(1, 11):
        sv = pack.stages[s]
        disc = set(sv.disconnected_nodes)
        conn_nodes = set(sv.alloc_nodes) - disc
        if not prog.verify_connected(conn_nodes, pack.root_node, tg.adj):
            errors.append(f"{pack.pack} stage {s}: passive tree disconnected from root {pack.root_node}")
        hyg = audit_attribute_node_hygiene(conn_nodes, tg.adj, tg.eff_nodes, root=pack.root_node)
        open_attr_bridges[s] = len(hyg.redundant_attrs) + len(hyg.dead_end_attrs) + len(hyg.zero_notable_sub_attrs)
        if not hyg.is_clean:
            errors.append(
                f"{pack.pack} stage {s}: attribute hygiene violation "
                f"(dead={len(hyg.dead_end_attrs)}, redundant={len(hyg.redundant_attrs)}, "
                f"zero_notable={len(hyg.zero_notable_sub_attrs)})"
            )

        if not sv.build_path.is_file():
            errors.append(f"{pack.pack} stage {s}: missing .build file {sv.build_path}")
            continue
        doc = json.loads(sv.build_path.read_text(encoding="utf-8"))
        if str(doc.get("link") or "") != pack.pob_url:
            errors.append(f"{pack.pack} stage {s}: .build link {doc.get('link')!r} != {pack.pob_url!r}")
        desc = str(doc.get("description") or "")
        lines = [ln for ln in desc.splitlines() if ln.strip()]
        guide_line_counts[s] = len(lines)
        if not (2 <= len(lines) <= 9):
            errors.append(f"{pack.pack} stage {s}: guide line count {len(lines)} outside [2, 9]")
        try:
            se.check_balanced_braces(desc, label=f"{pack.pack}_stage_{s}_description")
        except ValueError as exc:
            errors.append(str(exc))

    # Acts 1->6 strictly 0 passive respecs (and 0 travel flips where travel maps are persisted)
    for a in range(1, 6):
        sa, sb = pack.stages[a], pack.stages[a + 1]
        rep = M.measure_stage_respec(
            sa.alloc_nodes,
            sb.alloc_nodes,
            prev_travel=sa.travel_map or None,
            next_travel=sb.travel_map or None,
        )
        key = f"act_{a}_to_{a + 1}"
        campaign_respecs[key] = int(rep.respec_points)
        if rep.respec_points != 0:
            errors.append(f"{pack.pack} {key}: expected 0 respec, got {rep.respec_points}")

    return PackAuditReport(
        pack=pack.pack,
        ok=(len(errors) == 0),
        errors=tuple(errors),
        campaign_respecs=campaign_respecs,
        open_attr_bridges=open_attr_bridges,
        guide_line_counts=guide_line_counts,
    )
