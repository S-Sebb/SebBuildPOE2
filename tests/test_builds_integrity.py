"""End-to-end build integrity, PoE2DB legality, topology, and offline reproducibility tests."""

from __future__ import annotations

import functools
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from pathlib import Path

import jsonschema
import pytest

from sebbuild_poe2.core import paths as P

SCHEMA = json.loads(P.BUILD_SCHEMA_JSON.read_text())
TREE = json.loads(P.TREE_JSON.read_text())
NODES = {str(k): v for k, v in TREE["nodes"].items() if str(k).isdigit()}
ID2NID = {v["id"]: k for k, v in NODES.items() if "id" in v}

ADJ: dict[str, set[str]] = defaultdict(set)
for _nid, _nd in NODES.items():
    for _o in (_nd.get("in") or []) + (_nd.get("out") or []):
        _o = str(_o)
        if _o in NODES:
            ADJ[_nid].add(_o)
            ADJ[_o].add(_nid)


@functools.lru_cache(maxsize=1)
def _load_poe2db_maps() -> tuple[dict[str, str], dict[str, Path]]:
    id_to_sup_name: dict[str, str] = {}
    id_to_skill_file: dict[str, Path] = {}
    for fp in sorted(P.POE2DB_DIR.glob("*.txt")):
        if fp.stem.endswith("_tw"):
            continue
        txt = fp.read_text(errors="ignore")
        for mid in sorted(set(re.findall(r"Metadata/Items/Gems?/(?:Skill|Support)[A-Za-z0-9_]+", txt))):
            if "Unique" in mid:
                continue
            if "Support" in mid.split("/")[-1]:
                nm = (
                    fp.stem.replace("_", " ")
                    .replace("Voranas", "Vorana's")
                    .replace("Rigwalds", "Rigwald's")
                    .replace("Diallas", "Dialla's")
                    .replace("Ataluis", "Atalui's")
                    .replace("Rakitas", "Rakiata's")
                    .replace("Rakiatas", "Rakiata's")
                )
                id_to_sup_name[mid] = nm
            else:
                id_to_skill_file[mid] = fp
    from sebbuild_poe2.core import gem_meta as _gm

    for _meta in _gm._GGPK_SUPPLEMENTAL_GEMS:
        if _meta.is_support:
            for _mid in _meta.all_metadata_ids:
                id_to_sup_name.setdefault(_mid, _meta.name)
    return id_to_sup_name, id_to_skill_file


@pytest.mark.parametrize(
    ("stem", "guides", "xml"),
    [
        ("Chayula_Dagger", P.CHAYULA_STAGES_DIR, P.CHAYULA_POB_DIR / "chayula_dagger_1.0.xml"),
        ("Master_at_Arms_Sword", P.MAA_STAGES_DIR, P.MAA_POB_DIR / "maa_sword_1.0.xml"),
    ],
)
def test_gemcutting_recommendations_match_enabled_pob_links(stem: str, guides: Path, xml: Path):
    """Check the actual game IDs and the host of every link, including tier transitions."""
    stages = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]
    for suffix, skills in zip(stages, ET.parse(xml).findall("Skills/SkillSet"), strict=True):
        path = guides / f"{stem}_{suffix}.build"
        guide = json.loads(path.read_text())
        groups = [g for g in skills if len(g) and g.get("enabled") != "false"]
        expected = {
            g[0].attrib["gemId"]: [s.attrib["gemId"] for s in g[1:] if s.get("enabled") != "false"] for g in groups
        }
        actual = {g["id"]: [s["id"] for s in g["support_skills"]] for g in guide["skills"]}
        assert len(actual) == len(guide["skills"]) == len(groups), path
        assert actual == expected, path
        for group in guide["skills"]:
            for gem in [group, *group["support_skills"]]:
                assert gem["level_interval"] == [1, 100], (path, gem["id"])


def test_maa_pack_schema_zh_clean_and_legality():
    from sebbuild_poe2.core import gem_meta as GM
    from sebbuild_poe2.core import validators as val

    stages = [
        "Master_at_Arms_Sword_Act_1.build",
        "Master_at_Arms_Sword_Act_2.build",
        "Master_at_Arms_Sword_Act_3.build",
        "Master_at_Arms_Sword_Act_4.build",
        "Master_at_Arms_Sword_Act_5.build",
        "Master_at_Arms_Sword_Act_6.build",
        "Master_at_Arms_Sword_Early_Endgame.build",
        "Master_at_Arms_Sword_Mid_Endgame.build",
        "Master_at_Arms_Sword_Late_Endgame.build",
        "Master_at_Arms_Sword_Chase.build",
    ]
    id_to_sup_name, id_to_skill_file = _load_poe2db_maps()
    id_to_sup_name = {
        **id_to_sup_name,
        # Priority-1 `data/poe2db_1.0/Ancestral_Boost_sup.txt:38` (`Ancestral Call II SupportGemAncestralCallTwo`)
        "Metadata/Items/Gem/SupportGemAncestralCall": "Ancestral Call I",
        "Metadata/Items/Gem/SupportGemAncestralCallTwo": "Ancestral Call II",
    }

    # Hard PoE2 1.0 <= 9 (+ equipped Unset Ring) Skill Gem Slots gate across ALL 10 exported PoB2 SkillSets!
    maa_xml_path = P.MAA_POB_DIR / "maa_sword_1.0.xml"
    assert maa_xml_path.is_file(), f"Missing {maa_xml_path}"
    import xml.etree.ElementTree as _ET

    _maa_root = _ET.fromstring(maa_xml_path.read_text(encoding="utf-8"))
    _item_by_id = {str(it.attrib.get("id", "")): (it.text or "") for it in _maa_root.findall("./Items/Item")}
    _slot_caps: dict[str, int] = {}
    for _iset in _maa_root.findall("./Items/ItemSet"):
        _sid = str(_iset.attrib.get("id", ""))
        _unset_n = sum(
            1
            for _sl in _iset.findall("Slot")
            if _sl.attrib.get("name", "").startswith("Ring ")
            and "Unset Ring" in _item_by_id.get(str(_sl.attrib.get("itemId", "")), "")
        )
        # Campaign Acts 1-6 + Early/Mid keep 0 Unset Rings (strict <= 9); Late/Chase allow <= 9 + equipped Unset Rings
        if _sid.isdigit() and int(_sid) <= 8:
            assert _unset_n == 0, f"Stage {_sid} unexpectedly equips Unset Ring"
        _slot_caps[_sid] = GM.BASE_SKILL_GEM_SLOTS + _unset_n
    xml_slot_errs = val.validate_pob_xml_export(maa_xml_path, max_skill_slots=_slot_caps)
    assert not xml_slot_errs, f"Duelist PoB2 XML failed <=9 (+Unset Ring) Skill Gem Slots validation: {xml_slot_errs}"

    for fn in stages:
        fp = P.MAA_STAGES_DIR / fn
        assert fp.exists(), f"Missing {fp}"
        raw = fp.read_text()
        doc = json.loads(raw)
        jsonschema.validate(doc, SCHEMA)
        assert doc["description"].count("{") == doc["description"].count("}")
        assert "擴散" not in raw, f"False Ruin splash claim in {fn}"
        assert "沙盤與血池" not in raw, f"Inaccurate Slumborn Blood Pool claim in {fn}"
        assert not re.search(r"核心天賦節點\s*#\d+", raw), f"Raw notable placeholder leaked in {fn}"
        assert "獲得：；" not in raw, f"Double punctuation '獲得：；' in {fn}"
        assert "符文：無" not in raw, f"Empty rune filler '符文：無' in {fn}"
        for filler in ("通用建議", "不限基底", "優先順序", "數值不強求滿頂", "最佳化輔助組合", "依傳承唯一規則"):
            assert filler not in raw, f"Repetitive filler/jargon {filler!r} leaked in {fn}"

        desc = doc["description"]
        desc_lines = [ln for ln in desc.splitlines() if ln.strip()]
        assert 3 <= len(desc_lines) <= 9, f"{fn} description has {len(desc_lines)} lines: {desc_lines}"
        assert "{清怪：}" in desc and "{打王：}" in desc and "{注意：}" in desc, (
            f"{fn} missing required 清怪/打王/注意 row:\n{desc}"
        )
        assert "{精魂" not in desc, f"Redundant 精魂 row leaked in {fn}:\n{desc}"
        # Quest row ONLY on Acts 2, 3, 4 (pickable permanent choices only!)
        expect_q_zh = any(tag in fn for tag in ("Act_2", "Act_3", "Act_4"))
        assert ("{任務：}" in desc) == expect_q_zh, f"{fn}: 任務 row mismatch (expect={expect_q_zh}):\n{desc}"
        # Weapon Set rows ONLY on multi-set stages (omitted on Act 1 single-set!)
        expect_ws_zh = "Act_1" not in fn
        assert ("{套裝 I" in desc) == expect_ws_zh, f"{fn}: 套裝 row mismatch (expect={expect_ws_zh}):\n{desc}"
        # Consistent PoE2 Weapon Set color palette: Red Clear / Green Boss
        assert "<rgb(255, 105, 105)>" in desc, f"Missing Red Set I color tag in {fn} description"
        assert "<rgb(105, 220, 135)>" in desc, f"Missing Green Set II color tag in {fn} description"

        skill_ids = {sk["id"] for sk in doc["skills"]}
        wc_sups = {
            sup["id"]
            for sk in doc["skills"]
            if sk["id"] == "Metadata/Items/Gems/SkillGemWorldcutter"
            for sup in sk["support_skills"]
        }
        wc_has_cf2 = "Metadata/Items/Gems/SupportGemComboFinisherTwo" in wc_sups
        if fn.split("_")[-2] == "Act" and int(fn.split("_")[-1][0]) >= 3:
            assert not wc_has_cf2, f"Campaign Worldcutter links Combo Finisher II in {fn}"
        if "Metadata/Items/Gems/SkillGemEviscerate" in skill_ids:
            assert "風切突刺＋旋風斬" not in raw, f"Stale Cyclone Weapon1 hint when Eviscerate clears in {fn}"
            wep1_txt = next(
                (s["additional_text"] for s in doc["inventory_slots"] if s["inventory_id"] == "Weapon1"), ""
            )
            assert "旋風斬" not in wep1_txt, f"Stale Cyclone mention in Weapon1 when Eviscerate clears in {fn}"
        if wc_has_cf2:
            # Combo Finisher II (`Combo_Finisher_II.txt:45-47`) requires 8 Combo (built by Cyclone/strikes), not Frenzy.
            # When Sniper's Mark or Engage is on the bar, enforce its weapon-set binding.
            sm_sk = next((sk for sk in doc["skills"] if sk["id"] == "Metadata/Items/Gems/SkillGemSnipersMark"), None)
            eng_sk = next((sk for sk in doc["skills"] if sk["id"] == "Metadata/Items/Gems/SkillGemEngage"), None)
            if sm_sk is not None:
                assert "【套裝 II】" in sm_sk["additional_text"], (
                    f"Sniper's Mark must bind Set II before Cyclone builds Combo in {fn}"
                )
            elif eng_sk is not None:
                assert "【套裝 III】" in eng_sk["additional_text"], (
                    f"Engage must bind Set III when present before Combo in {fn}"
                )

        is_general_stage = fn not in ("Master_at_Arms_Sword_Late_Endgame.build", "Master_at_Arms_Sword_Chase.build")
        if is_general_stage:
            for slot in doc["inventory_slots"]:
                if slot["inventory_id"] in ("Flask1", "Charm1"):
                    continue
                atxt = slot["additional_text"]
                for bad_base in ("護盾頭盔", "瓦爾長手套", "巨型長手套", "鋸齒巨劍", "塔薩里奧脛甲", "波紋長劍"):
                    assert bad_base not in atxt, f"Hyper-specific rare base {bad_base!r} in general stage {fn}: {atxt}"
                assert not re.search(r"物理傷害提高\s*\d+%", atxt), (
                    f"Hyper-specific rolled number in general stage {fn}: {atxt}"
                )
        else:
            wep2 = next(s["additional_text"] for s in doc["inventory_slots"] if s["inventory_id"] == "Weapon2")
            assert "符文：" in wep2 and "物理傷害提高" in wep2, f"Missing specific endgame weapon details in {fn}"

        plain = re.sub(r"<[^>]+>", "", doc["description"])
        leaked = [w for w in re.findall(r"[A-Za-z]+", plain) if w not in ("I", "II", "III")]
        assert not leaked, f"English leakage in {fn} description: {leaked}"

        _ggpk_persistent_util_sups = {
            "Precision I",
            "Precision II",
            "Clarity I",
            "Vitality I",
            "Vitality II",
            "Cannibalism I",
            "Herbalism I",
        }
        for sk in doc["skills"]:
            sid = sk["id"]
            if sid in ("Metadata/Items/Gem/SkillGemAttrition", "Metadata/Items/Gems/SkillGemAttrition"):
                for sup in sk["support_skills"]:
                    sup_nm = id_to_sup_name[sup["id"]]
                    assert sup_nm in _ggpk_persistent_util_sups, f"Illegal support {sup['id']} on {sid} in {fn}"
                continue
            if sid in ("Metadata/Items/Gems/SkillGemBloodRage", "Metadata/Items/Gem/SkillGemBloodRage"):
                assert not sk["support_skills"] or all(
                    id_to_sup_name[s["id"]]
                    in {"Prolonged Duration I", "Prolonged Duration II", "Efficiency I", "Efficiency II"}
                    for s in sk["support_skills"]
                ), f"Illegal support on {sid} in {fn}"
                continue
            if sid == "Metadata/Items/Gem/SkillGemPlayerDefault2HSword":
                sfile = P.POE2DB_DIR / "Sword_Slash.txt"
            else:
                sfile = id_to_skill_file[sid]
            stxt = sfile.read_text(errors="ignore")
            for sup in sk["support_skills"]:
                uid = sup["id"]
                if "Dialla" in uid:
                    continue
                sup_nm = id_to_sup_name[uid]
                stxt_norm = stxt.replace("'", "").replace("\u2019", "")
                assert sup_nm in stxt or sup_nm.replace("'", "") in stxt_norm, f"Illegal support {uid} on {sid} in {fn}"


def test_every_exported_attribute_connects_a_target_on_each_active_weapon_set():
    """Removing any travel point must disconnect a notable, keystone or socket in this stage."""
    nodes = NODES
    labels = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]
    for folder, prefix, root in (
        (P.CHAYULA_STAGES_DIR, "Chayula_Dagger", "44683"),
        (P.MAA_STAGES_DIR, "Master_at_Arms_Sword", "50986"),
    ):
        specs = ET.parse(next((folder.parent / "pob2").glob("*.xml"))).findall("Tree/Spec")
        for label, spec in zip(labels, specs, strict=True):
            guide = json.loads((folder / f"{prefix}_{label}.build").read_text())
            allocated = set(spec.get("nodes").split(","))
            assert {p["id"] for p in guide["passives"]} == {nodes[i]["id"] for i in allocated}
            for weapon in (1, 2):
                other = spec.find(f"WeaponSet{3 - weapon}")
                inactive = set(other.get("nodes").split(",")) if other is not None else set()
                assert {p["id"] for p in guide["passives"] if p.get("weapon_set") == 3 - weapon} == {
                    nodes[i]["id"] for i in inactive if i
                }
                active = (allocated - inactive) | {root}
                adj = {i: active & ADJ[i] for i in active}

                def reachable(excluded=None, adj=adj, root=root):
                    seen = {root}
                    queue = [root]
                    for u in queue:
                        for v in adj[u]:
                            if v != excluded and v not in seen:
                                seen.add(v)
                                queue.append(v)
                    return seen

                connected = reachable()
                targets = {
                    i for i in connected if any(nodes[i].get(k) for k in ("isNotable", "isKeystone", "isJewelSocket"))
                }
                for i in active:
                    if nodes[i].get("isGenericAttribute") or nodes[i].get("name") == "Attribute":
                        assert i in connected and targets - reachable(i), (prefix, label, weapon, i)


def test_all_20_xml_stages_ascendancy_graph_connected():
    """Global invariant: EVERY ascendancy node across ALL 20 XML stages (Monk & Duelist) must form a single
    connected subgraph rooted at its class's `isAscendancyStart` node strictly within ascendancy nodes."""
    asc_set = {
        nid
        for nid, nd in NODES.items()
        if str(nd.get("id") or "").startswith("Ascendancy") or bool(nd.get("isAscendancyStart"))
    }
    labels = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]
    total_checked = 0
    for xml_path in (
        P.CHAYULA_POB_DIR / "chayula_dagger_1.0.xml",
        P.MAA_POB_DIR / "maa_sword_1.0.xml",
    ):
        specs = ET.parse(xml_path).findall("Tree/Spec")
        assert len(specs) == 10, f"Expected 10 Tree/Spec stages in {xml_path}, got {len(specs)}"
        for label, spec in zip(labels, specs, strict=True):
            total_checked += 1
            allocated = {n for n in (spec.get("nodes") or "").split(",") if n}
            asc_alloc = allocated & asc_set
            if not asc_alloc:
                continue
            starts = [n for n in asc_alloc if NODES[n].get("isAscendancyStart")]
            assert len(starts) == 1, f"{xml_path.name} {label}: expected 1 isAscendancyStart, got {starts}"
            start = starts[0]
            vis: set[str] = {start}
            q: deque[str] = deque([start])
            while q:
                u = q.popleft()
                for v in ADJ[u]:
                    if v in asc_alloc and v not in vis:
                        vis.add(v)
                        q.append(v)
            disconnected = sorted(asc_alloc - vis, key=int)
            assert not disconnected, (
                f"{xml_path.name} {label}: disconnected ascendancy node(s) {disconnected} "
                f"from start {start} ({NODES[start].get('name')})"
            )
    assert total_checked == 20


def _audit_open_attribute_bridges(
    nodes,
    start_nid,
    adj,
    attribute_nodes,
    *,
    max_k: int = 4,
    dual_sets=None,
) -> list[tuple[tuple[str, ...], tuple[str, ...], int]]:
    """Return every strictly-shorter open Attribute bridge ``(drop, add, points_saved)`` on ``nodes``."""
    import heapq

    from sebbuild_poe2.core import progression as prog
    from sebbuild_poe2.core.progression import _neighbors, _norm_roots, _sort_nids

    roots = _norm_roots(start_nid)
    attr_set = {str(a) for a in attribute_nodes}
    alloc = {str(n) for n in nodes} - roots
    conn = prog.connected_component(alloc, roots, adj) - roots
    V = conn | roots
    attr_in = _sort_nids(n for n in conn if n in attr_set and n not in roots)
    if not attr_in:
        return []
    attr_in_set = set(attr_in)
    clusters: set[frozenset[str]] = {frozenset((a,)) for a in attr_in}
    frontier: list[frozenset[str]] = list(clusters)
    for _ in range(2, max(1, int(max_k)) + 1):
        nxt: set[frozenset[str]] = set()
        for cl in frontier:
            for u in cl:
                for nb in _neighbors(adj, u):
                    if nb in attr_in_set and nb not in cl:
                        c2 = cl | {nb}
                        if c2 not in clusters:
                            clusters.add(c2)
                            nxt.add(c2)
        if not nxt:
            break
        frontier = list(nxt)
    dual_pair = (
        (({str(x) for x in dual_sets[0]} - roots), ({str(x) for x in dual_sets[1]} - roots)) if dual_sets else None
    )
    out: list[tuple[tuple[str, ...], tuple[str, ...], int]] = []
    seen_moves: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    for cl in sorted(clusters, key=lambda c: (len(c), _sort_nids(c))):
        V_no = V - cl
        vis: set[str] = set()
        comps: list[set[str]] = []
        for u in _sort_nids(V_no):
            if u in vis:
                continue
            comp = {u}
            vis.add(u)
            q: deque[str] = deque([u])
            while q:
                x = q.popleft()
                for y in _neighbors(adj, x):
                    if y in V_no and y not in vis:
                        vis.add(y)
                        comp.add(y)
                        q.append(y)
            comps.append(comp)
        drop_t = tuple(_sort_nids(cl))
        if len(comps) == 1:
            if dual_pair and not (
                prog.verify_connected(dual_pair[0] - cl, roots, adj)
                and prog.verify_connected(dual_pair[1] - cl, roots, adj)
            ):
                continue
            mv = (drop_t, ())
            if mv not in seen_moves:
                seen_moves.add(mv)
                out.append((drop_t, (), len(cl)))
            continue
        if len(comps) != 2:
            continue
        c0, c1 = comps[0], comps[1]
        max_cost = len(cl) - 1
        if max_cost < 0:
            continue
        pq: list[tuple[int, int, str]] = [(0, 0, u) for u in _sort_nids(c0)]
        heapq.heapify(pq)
        best_d: dict[str, tuple[int, int]] = {u: (0, 0) for u in c0}
        par: dict[str, str | None] = {u: None for u in c0}
        hit: tuple[int, int, str] | None = None
        while pq:
            cost, ac, u = heapq.heappop(pq)
            if cost > max_cost:
                break
            if (cost, ac) > best_d[u]:
                continue
            if u in c1:
                hit = (cost, ac, u)
                break
            for v in _neighbors(adj, u):
                if v in cl or v in c0:
                    continue
                nc = cost + (0 if v in c1 else 1)
                na = ac + (1 if (v not in c1 and v in attr_set) else 0)
                if nc <= max_cost:
                    prev = best_d.get(v)
                    if prev is None or (nc, na) < prev:
                        best_d[v] = (nc, na)
                        par[v] = u
                        heapq.heappush(pq, (nc, na, v))
        if hit is None:
            continue
        nc, _na, u_end = hit
        if nc >= len(cl):
            continue
        alt_nodes: list[str] = []
        cur_p = par[u_end]
        while cur_p is not None and cur_p not in c0:
            alt_nodes.append(cur_p)
            cur_p = par[cur_p]
        alt_t = tuple(_sort_nids(alt_nodes))
        if dual_pair:
            add_s = set(alt_t)
            if not (
                prog.verify_connected((dual_pair[0] - cl) | add_s, roots, adj)
                and prog.verify_connected((dual_pair[1] - cl) | add_s, roots, adj)
            ):
                continue
        mv = (drop_t, alt_t)
        if mv not in seen_moves:
            seen_moves.add(mv)
            out.append((drop_t, alt_t, len(cl) - nc))
    return out


def test_all_20_stages_zero_shorter_open_attribute_bridges():
    """No shipped stage may contain a strictly-shorter open 1..4-node Attribute bridge (dual-WS safe)."""
    from sebbuild_poe2.core import export_helpers as EH

    id_to_hash = {v: str(k) for k, v in EH.HASH_TO_ID.items()}
    attr_nodes = {
        nid
        for nid, nd in NODES.items()
        if nd.get("isAttribute")
        or nd.get("name") == "Attribute"
        or any("+5 to any" in s for s in (nd.get("stats") or ()))
    }
    asc_set = {
        nid
        for nid, nd in NODES.items()
        if str(nd.get("id") or "").startswith("Ascendancy") or bool(nd.get("isAscendancyStart"))
    }
    non_asc_adj = {nid: [nb for nb in nbs if nb not in asc_set] for nid, nbs in ADJ.items() if nid not in asc_set}
    labels = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]

    for stage_dir, prefix, root in (
        (P.CHAYULA_STAGES_DIR, "Chayula_Dagger", "44683"),
        (P.MAA_STAGES_DIR, "Master_at_Arms_Sword", "50986"),
    ):
        for label in labels:
            doc = json.loads((stage_dir / f"{prefix}_{label}.build").read_text())
            ws: dict[str, int] = {}
            for entry in doc["passives"]:
                h = id_to_hash.get(entry["id"])
                if h and h not in asc_set and h != root:
                    ws[h] = int(entry.get("weapon_set", 0))
            shared = {h for h, w in ws.items() if w == 0}
            w1_only = {h for h, w in ws.items() if w == 1}
            w2_only = {h for h, w in ws.items() if w == 2}
            if w1_only or w2_only:
                violations = _audit_open_attribute_bridges(
                    shared, root, non_asc_adj, attr_nodes, max_k=4, dual_sets=(shared | w1_only, shared | w2_only)
                )
            else:
                violations = _audit_open_attribute_bridges(shared, root, non_asc_adj, attr_nodes, max_k=4)
            assert not violations, f"{prefix}_{label}: strictly shorter open Attribute bridge(s): {violations[:3]}"


def test_audit_regression_invariants_across_all_20_stages():
    """Targeted regression tests for the multi-model audit findings across both 10-stage packs."""
    from sebbuild_poe2.unified import optimizer as opt

    # 1. Zero dead Parry cluster nodes (41770, 9441, 5077, 33400) on MAA stages without Parry/Greentusk
    parry_dead = {"41770", "9441", "5077", "33400"}
    maa_ubr = opt.UnifiedBuildResults.load_json(P.MAA_RESULTS_JSON)
    for sr in maa_ubr.ordered_stages():
        st = sr.state
        an = {str(n) for n in (*st.shared_nodes, *st.ws1_nodes, *st.ws2_nodes, *st.ws3_nodes, *st.disconnected_nodes)}
        has_gt = any(it.name == "Greentusk" for it in st.items.values())
        if not has_gt:
            assert not (an & parry_dead), f"MAA {sr.stage_name} allocated dead Parry nodes: {sorted(an & parry_dead)}"

    # 2. Chayula XML: tree-granted ascendancy skills emit source="Tree:...", Despair campaign level matches cap,
    #    and every exported Ornate Knife has Item Level >= 77 (base req_lv).
    chayula_root = ET.parse(P.CHAYULA_POB_DIR / "chayula_dagger_1.0.xml").getroot()
    despair_caps = {3: 9, 4: 11, 5: 12, 6: 13}
    skill_sets = chayula_root.findall("./Skills/SkillSet")
    assert len(skill_sets) == 10
    for idx, sks in enumerate(skill_sets, start=1):
        for sk in sks.findall("Skill"):
            for g in sk.findall("Gem"):
                nm = g.attrib.get("nameSpec", "")
                if nm == "Herald of Chayula":
                    assert sk.attrib.get("source") == "Tree:34817", (
                        f"Stage {idx} Herald of Chayula missing source=Tree:34817"
                    )
                elif nm == "Archon of Chayula":
                    assert sk.attrib.get("source") == "Tree:34567", (
                        f"Stage {idx} Archon of Chayula missing source=Tree:34567"
                    )
                elif nm == "Despair" and idx in despair_caps:
                    assert int(g.attrib["level"]) <= despair_caps[idx], (
                        f"Stage {idx} Despair Lv{g.attrib['level']} exceeds cap {despair_caps[idx]}"
                    )
    for it in chayula_root.findall("./Items/Item"):
        txt = it.text or ""
        if "Ornate Knife" in txt:
            ilvl_lines = [ln.strip() for ln in txt.splitlines() if ln.strip().startswith("Item Level:")]
            assert ilvl_lines, "Ornate Knife missing Item Level line"
            ilvl = int(ilvl_lines[0].split(":")[1].strip())
            assert ilvl >= 77, f"Ornate Knife illegal ilvl {ilvl} < req_lv 77"


def test_unified_rare_policy_and_campaign_act_area_level_gating():
    """Enforce realistic rare-gear caps, PoE2 1.0 Act max area-level gating & `mods_json` ilvl/<=0.50 roll legality across BOTH Monk and MAA."""
    from sebbuild_poe2.core import item_model as im
    from sebbuild_poe2.core import roll_policy as rp
    from sebbuild_poe2.unified import catalog as ucat
    from sebbuild_poe2.unified import specs as uspecs

    def _clean_mod_html(raw: str) -> str:
        s = re.sub(r"<br\s*/?>", " ", str(raw or ""), flags=re.IGNORECASE)
        s = re.sub(r"<[^>]+>", "", s)
        return re.sub(r"\s+", " ", s).strip()

    def _line_matches_mod_legal(
        tables: tuple[str, ...], line: str, *, max_ilvl: int, max_roll_frac: float = 0.50
    ) -> tuple[bool, list[tuple[str, int, str, float]]]:
        """Return `(ok, candidate_matches)` verifying `line` exists in `mods_json` at `Level <= max_ilvl` and `roll <= max_roll_frac`."""
        s = re.sub(r"\s+", " ", line).strip()
        seen_matches: list[tuple[str, int, str, float]] = []
        for tbl_name in tables:
            tbl = im.load_mod_table(tbl_name)
            for mod_name, entry in tbl.items():
                tmpl = re.sub(r"\s+", " ", _clean_mod_html(entry.get("str", ""))).strip()
                parts = re.split(r"\((\d+(?:\.\d+)?)[—–-](\d+(?:\.\d+)?)\)", tmpl)
                rx = "^"
                ranges: list[tuple[float, float]] = []
                for i, p in enumerate(parts):
                    if i % 3 == 0:
                        rx += re.escape(p)
                    elif i % 3 == 1:
                        ranges.append((float(p), float(parts[i + 1])))
                        rx += r"(\d+(?:\.\d+)?)"
                rx += "$"
                m = re.fullmatch(rx, s)
                if not m:
                    continue
                vals = [float(g) for g in m.groups()]
                if not all(lo - 1e-9 <= v <= hi + 1e-9 for (lo, hi), v in zip(ranges, vals, strict=True)):
                    continue
                positions: list[float] = []
                for (lo, hi), v in zip(ranges, vals, strict=True):
                    if hi > lo + 1e-9:
                        step = rp._infer_roll_step(lo, hi, v)
                        if round((hi - lo) / step) + 1 > 2:
                            positions.append((v - lo) / (hi - lo))
                max_pos = max(positions) if positions else 0.0
                req_lv = int(entry.get("Level", 999))
                seen_matches.append((tbl_name, req_lv, mod_name, round(max_pos, 4)))
                if req_lv <= max_ilvl and max_pos <= max_roll_frac + 1e-6:
                    return True, seen_matches
        return False, seen_matches

    _SLOT_MOD_TABLES: dict[str, tuple[str, ...]] = {
        "Weapon1": ("Daggers",),
        "Offhand1": ("Daggers",),
        "Weapon2": ("Two_Hand_Swords", "One_Hand_Swords"),
        "BodyArmour1": ("Body_Armours_dex_int", "Body_Armours_str", "Body_Armours_str_dex", "Body_Armours_dex"),
        "Body Armour": ("Body_Armours_dex_int", "Body_Armours_str", "Body_Armours_str_dex", "Body_Armours_dex"),
        "Helm1": ("Body_Armours_dex_int", "Helmets_int", "Helmets_str", "Helmets_str_dex"),
        "Helmet": ("Body_Armours_dex_int", "Helmets_int", "Helmets_str", "Helmets_str_dex"),
        "Gloves1": ("Gloves_dex_int", "Gloves_str", "Gloves_str_dex", "Gloves_dex"),
        "Gloves": ("Gloves_dex_int", "Gloves_str", "Gloves_str_dex", "Gloves_dex"),
        "Boots1": ("Boots_dex_int", "Boots_str", "Boots_str_dex", "Boots_dex"),
        "Boots": ("Boots_dex_int", "Boots_str", "Boots_str_dex", "Boots_dex"),
        "Amulet1": ("Amulets",),
        "Amulet": ("Amulets",),
        "Ring1": ("Rings",),
        "Ring2": ("Rings",),
        "Ring 1": ("Rings",),
        "Ring 2": ("Rings",),
        "Belt1": ("Belts",),
        "Belt": ("Belts",),
    }
    _XML_WEAPON_TABLES: dict[str, tuple[str, ...]] = {
        "Monk XML": ("Daggers",),
        "MAA XML": ("Two_Hand_Swords",),
    }

    def _check_rare(it, tier_name: str, label: str, *, act_cap: int | None = None) -> None:
        if it.rarity != "Rare" or str(it.slot).startswith("Jewel"):
            return
        # Inspect BOTH `it.affixes` AND `it.unique_lines` (`all_explicit_lines()`) so synthetic lines never bypass checks!
        expl = list(it.all_explicit_lines())
        tiers = [int(af.affix_tier) for af in it.affixes if af.affix_tier is not None]
        aff_count = len(it.affixes) + len(it.unique_lines)
        errs = rp.validate_rare_item_policy(
            tier_name,
            slot=it.slot,
            item_name=it.name,
            explicit_lines=expl,
            affix_tiers=tiers,
            affix_mod_count=aff_count,
        )
        assert not errs, f"{label} {it.slot} ({it.name}) rare policy errors: {errs}"
        if tier_name == "campaign":
            assert act_cap is not None
            assert int(it.ilvl) <= act_cap, f"{label} {it.slot} ({it.name}) ilvl={it.ilvl} > Act cap {act_cap}"
            eff_max_ilvl = min(int(it.ilvl), int(act_cap))
            tables = _SLOT_MOD_TABLES[it.slot]
            mod_texts = [*(af.text for af in it.affixes), *it.unique_lines]
            for ln in mod_texts:
                ok_m, cands_m = _line_matches_mod_legal(tables, ln, max_ilvl=eff_max_ilvl, max_roll_frac=0.50)
                assert ok_m, (
                    f"{label} {it.slot} ({it.name}, ilvl={it.ilvl}, cap={act_cap}) illegal campaign affix line "
                    f"{ln!r} (must satisfy mods_json Level <= {eff_max_ilvl} and roll <= 0.50; matches={cands_m})"
                )

    # 1. Campaign Acts 1-6: every modeled weapon, armour, jewelry, and flask base from unified.catalog
    #    MUST satisfy req_lv <= CAMPAIGN_ACT_MAX_AREA_LEVEL[act], ilvl <= act_cap, and mods_json Level/<=0.50 roll legality!
    for spec, arch in ((uspecs.CHAYULA_DAGGER_SPEC, "ev_es"), (uspecs.MAA_SWORD_SPEC, "ar")):
        for act in range(1, 7):
            cap = rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act]
            stage = spec.stage(act)
            flasks = ucat.build_stage_flasks_and_charms(stage)
            for fl_slot, fl_it in flasks.items():
                assert fl_it.req_lv <= cap, (
                    f"{spec.build_id} Act {act} {fl_slot} ({fl_it.base_name}) req_lv={fl_it.req_lv} > Act cap {cap}"
                )
            weap_slot = "Weapon1" if spec.build_id == "chayula_dagger" else "Weapon2"
            weap_bases = ucat.legal_weapon_bases(spec.allowed_weapon_classes, cap)
            assert weap_bases, f"{spec.build_id} Act {act}: no legal weapon bases for cap {cap}"
            for wb in weap_bases[:2]:
                it = ucat.build_stage_rare_item(weap_slot, wb.base_name, stage, archetype=arch)
                assert it.req_lv <= cap, (
                    f"{spec.build_id} Act {act} {it.slot} ({it.base_name}) req_lv={it.req_lv} > Act cap {cap}"
                )
                _check_rare(it, "campaign", f"{spec.build_id} Act {act} ({wb.base_name})", act_cap=cap)
            for arm_slot in ("BodyArmour1", "Helm1", "Gloves1", "Boots1"):
                arm_bases = ucat.legal_armour_bases(arm_slot, arch, cap)
                if not arm_bases:
                    continue
                it = ucat.build_stage_rare_item(arm_slot, arm_bases[-1].base_name, stage, archetype=arch)
                assert it.req_lv <= cap, (
                    f"{spec.build_id} Act {act} {it.slot} ({it.base_name}) req_lv={it.req_lv} > Act cap {cap}"
                )
                _check_rare(it, "campaign", f"{spec.build_id} Act {act} ({arm_bases[-1].base_name})", act_cap=cap)

    # 1b. Exported PoB2 XML campaign items (Acts 1-6 ItemSets — including ALL jewels, flasks, charms, and rares!)
    #     MUST satisfy ilvl <= act_cap, and every exported campaign rare MUST satisfy mods_json Level & roll <= 0.50!
    for build_lbl, xml_path in (
        ("Monk XML", P.CHAYULA_POB_DIR / "chayula_dagger_1.0.xml"),
        ("MAA XML", P.MAA_POB_DIR / "maa_sword_1.0.xml"),
    ):
        root_xml = ET.parse(xml_path).getroot()
        item_map = {el.attrib["id"]: (el.text or "") for el in root_xml.findall("./Items/Item")}
        isets = root_xml.findall("./Items/ItemSet")
        for act in range(1, 7):
            cap = rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act]
            iset = isets[act - 1]
            for sl in iset.findall("Slot"):
                sl_name = sl.attrib["name"]
                raw_txt = item_map.get(sl.attrib["itemId"], "")
                lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
                if not lines:
                    continue
                ilvl_line = next((ln for ln in lines if ln.startswith("Item Level:")), None)
                if ilvl_line is not None:
                    item_ilvl = int(ilvl_line.split(":", 1)[1].strip())
                    assert item_ilvl <= cap, f"{build_lbl} Act {act} {sl_name} ilvl={item_ilvl} > Act cap {cap}"
                if sl_name in ("Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap"):
                    slot_tables = _XML_WEAPON_TABLES[build_lbl]
                elif sl_name in _SLOT_MOD_TABLES:
                    slot_tables = _SLOT_MOD_TABLES[sl_name]
                else:
                    continue
                if lines[0] != "Rarity: RARE":
                    continue
                assert ilvl_line is not None, f"{build_lbl} Act {act} {sl_name} missing Item Level line"
                item_ilvl = int(ilvl_line.split(":", 1)[1].strip())
                imp_idx = next((idx for idx, ln in enumerate(lines) if ln.startswith("Implicits:")), None)
                assert imp_idx is not None, f"{build_lbl} Act {act} {sl_name} missing Implicits line"
                n_imps = int(lines[imp_idx].split(":", 1)[1].strip())
                expl_lines = [
                    ln
                    for ln in lines[imp_idx + 1 + n_imps :]
                    if not ln.startswith("{crafted}") and ln not in ("Corrupted", "Sanctified")
                ]
                eff_max_ilvl = min(item_ilvl, cap)
                for ln in expl_lines:
                    ok_m, cands_m = _line_matches_mod_legal(slot_tables, ln, max_ilvl=eff_max_ilvl, max_roll_frac=0.50)
                    assert ok_m, (
                        f"{build_lbl} Act {act} {sl_name} (ilvl={item_ilvl}, cap={cap}) illegal exported campaign mod "
                        f"{ln!r} (requires mods_json Level <= {eff_max_ilvl} and roll <= 0.50; matches={cands_m})"
                    )

    # 2. Early, Mid & Late Endgame rares from unified.catalog obey core.roll_policy identically for Monk and MAA
    for spec, arch in ((uspecs.CHAYULA_DAGGER_SPEC, "ev_es"), (uspecs.MAA_SWORD_SPEC, "ar")):
        weap_slot = "Weapon1" if spec.build_id == "chayula_dagger" else "Weapon2"
        for tier in ("early", "mid", "late"):
            stage = spec.stage(tier)
            wb = ucat.legal_weapon_bases(spec.allowed_weapon_classes, stage.ilvl_cap)[-1]
            _check_rare(
                ucat.build_stage_rare_item(weap_slot, wb.base_name, stage, archetype=arch),
                tier,
                f"{spec.build_id} {tier} ({wb.base_name})",
            )
            for arm_slot in ("BodyArmour1", "Helm1", "Gloves1", "Boots1"):
                arm_bases = ucat.legal_armour_bases(arm_slot, arch, stage.ilvl_cap)
                if arm_bases:
                    _check_rare(
                        ucat.build_stage_rare_item(arm_slot, arm_bases[-1].base_name, stage, archetype=arch),
                        tier,
                        f"{spec.build_id} {tier} ({arm_bases[-1].base_name})",
                    )
