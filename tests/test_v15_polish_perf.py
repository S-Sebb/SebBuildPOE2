"""Parity tests for Wave 15 lossless performance optimizations in exact_polish & progression."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from typing import Any

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.core.tree_audit import audit_attribute_node_hygiene, is_attribute_node


class _FakeTreeGraph:
    """Minimal TreeGraph-compatible fixture for parity tests."""

    def __init__(
        self,
        adj: dict[str, list[str]],
        eff_nodes: dict[str, dict[str, Any]],
        unlock_prereqs: dict[str, frozenset[str]] | None = None,
    ) -> None:
        self.adj = {k: list(v) for k, v in adj.items()}
        self.eff_nodes = dict(eff_nodes)
        self.unlock_prereqs = dict(unlock_prereqs or {})

    def satisfies_unlock_constraints(self, allocated: Any) -> bool:
        alloc_set = {str(x) for x in allocated}
        for nid in alloc_set:
            reqs = self.unlock_prereqs.get(nid)
            if reqs and not reqs.issubset(alloc_set):
                return False
        return True

    def all_shortest_paths_from(
        self,
        sources: set[str],
        max_hops: int,
        node_tie_bonus: dict[str, float] | None = None,
    ) -> tuple[dict[str, int], dict[str, str | None]]:
        dist_h: dict[str, int] = {s: 0 for s in sources}
        parent: dict[str, str | None] = {s: None for s in sources}
        q = deque(sorted(sources, key=ep._nid_key))
        while q:
            u = q.popleft()
            nh = dist_h[u] + 1
            if nh > max_hops:
                continue
            for v in self.adj.get(u, ()):
                if v not in dist_h:
                    dist_h[v] = nh
                    parent[v] = u
                    q.append(v)
        return dist_h, parent

    def extract_new_nodes(self, parent: Mapping[str, str | None], sources: set[str], target: str) -> list[str]:
        out: list[str] = []
        cur: str | None = target
        while cur is not None and cur not in sources:
            out.append(cur)
            cur = parent.get(cur)
        out.reverse()
        return out


def _ref_label_cc(nodes: set[str], adj: Mapping[str, list[str]]) -> tuple[dict[str, int], int]:
    comp: dict[str, int] = {}
    nc = 0
    for s in nodes:
        if s in comp:
            continue
        comp[s] = nc
        dq = deque([s])
        while dq:
            cur = dq.popleft()
            for nb in adj.get(cur, ()):
                if nb in nodes and nb not in comp:
                    comp[nb] = nc
                    dq.append(nb)
        nc += 1
    return comp, nc


def _build_fixture_graph() -> tuple[_FakeTreeGraph, str, list[str], list[str], list[str]]:
    """Graph with articulation points, alternate bridge node, sockets, attr node, and unlockConstraint."""
    adj: dict[str, list[str]] = {
        "1": ["2", "3", "10", "20"],
        "2": ["1", "4", "5"],
        "3": ["1", "4", "6"],
        "4": ["2", "3", "5", "6", "7"],
        "5": ["2", "4", "7"],
        "6": ["3", "4", "8"],
        "7": ["4", "5", "8", "9"],
        "8": ["6", "7", "9"],
        "9": ["7", "8"],
        "10": ["1", "11", "12", "13"],
        "11": ["10", "12", "14"],
        "12": ["10", "11", "15"],
        "13": ["10", "14"],
        "14": ["11", "13", "15"],
        "15": ["12", "14"],
        "20": ["1", "21", "22", "23"],
        "21": ["20", "22", "24"],
        "22": ["20", "21", "25"],
        "23": ["20", "24"],
        "24": ["21", "23", "25"],
        "25": ["22", "24"],
    }
    eff_nodes: dict[str, dict[str, Any]] = {}
    for nid in adj:
        eff_nodes[nid] = {"name": f"N{nid}", "stats": ["+10% increased Damage"]}
    # Make node 4 a generic attribute node, node 6 a jewel socket, node 9 a keystone, node 15 unlock-gated on 11
    eff_nodes["4"] = {"name": "Attr4", "isGenericAttribute": True, "stats": ["+5 to any Attribute"]}
    eff_nodes["6"] = {"name": "Sock6", "isJewelSocket": True, "stats": []}
    eff_nodes["9"] = {"name": "Key9", "isKeystone": True, "stats": ["Keystone"]}
    eff_nodes["15"] = {"name": "Locked15", "stats": ["+20% increased Damage"]}
    unlock_prereqs = {"15": frozenset({"11"})}
    tg = _FakeTreeGraph(adj, eff_nodes, unlock_prereqs)
    shared = ["2", "4", "5"]
    ws1 = ["10", "11", "12"]
    ws2 = ["20", "21", "22"]
    return tg, "1", shared, ws1, ws2


def test_articulation_points_and_shared_ws_1for1_parity() -> None:
    tg, root, shared, ws1, ws2 = _build_fixture_graph()
    # Check Tarjan articulation points directly against brute-force component counts
    full = set(shared) | set(ws1) | {root}
    ap, n_comps = ep._articulation_points(full, tg.adj)
    assert n_comps == 1
    expected_ap = {u for u in full if _ref_label_cc(full - {u}, tg.adj)[1] > 1}
    assert ap == expected_ap

    # Reference brute-force shared 1-for-1 enumeration
    def ref_shared(max_sockets: int | None = None, min_sockets: int | None = None) -> list[tuple[str, str]]:
        w1s, w2s = set(ws1), set(ws2)
        shs = set(shared)
        full1, full2 = shs | w1s | {root}, shs | w2s | {root}
        occ = shs | w1s | w2s | {root}
        cur_s = sum(1 for n in shs if tg.eff_nodes[n].get("isJewelSocket"))
        adj1 = {v for u in full1 for v in tg.adj[u]}
        adj2 = {v for u in full2 for v in tg.adj[u]}
        fr_all = sorted((v for v in (adj1 & adj2) if v not in occ), key=ep._nid_key)
        fr_na = [v for v in fr_all if not is_attribute_node(v, tg.eff_nodes)]
        res: list[tuple[str, str]] = []
        for u in sorted(shs, key=ep._nid_key):
            c1, n1 = _ref_label_cc(full1 - {u}, tg.adj)
            c2, n2 = _ref_label_cc(full2 - {u}, tg.adj)
            cands = fr_all if (n1 > 1 or n2 > 1) else fr_na
            for v in cands:
                ns = (
                    cur_s
                    - int(bool(tg.eff_nodes[u].get("isJewelSocket")))
                    + int(bool(tg.eff_nodes[v].get("isJewelSocket")))
                )
                if (max_sockets is not None and ns > max_sockets) or (min_sockets is not None and ns < min_sockets):
                    continue
                if len({c1[nb] for nb in tg.adj[v] if nb in c1}) != n1:
                    continue
                if len({c2[nb] for nb in tg.adj[v] if nb in c2}) != n2:
                    continue
                e1, e2 = (shs - {u}) | {v} | w1s, (shs - {u}) | {v} | w2s
                if not tg.satisfies_unlock_constraints(e1) or not tg.satisfies_unlock_constraints(e2):
                    continue
                if not audit_attribute_node_hygiene(e1, tg.adj, tg.eff_nodes, root=root).is_clean:
                    continue
                if not audit_attribute_node_hygiene(e2, tg.adj, tg.eff_nodes, root=root).is_clean:
                    continue
                res.append((u, v))
        return res

    for max_s, min_s in [(None, None), (0, 0), (1, 1)]:
        got = ep._enumerate_legal_shared_ws_1for1_swaps(
            shared, ws1, ws2, root, tg, max_sockets=max_s, min_sockets=min_s
        )
        assert got == ref_shared(max_s, min_s)


def test_ws_branch_and_cross_swaps_parity() -> None:
    tg, root, shared, ws1, ws2 = _build_fixture_graph()
    # Reference branch swaps (WS1)
    shs, owns, oths = set(shared), set(ws1), set(ws2)
    blocked = shs | owns | oths | {root}
    ref_branch: list[tuple[str, str]] = []
    for u in sorted(owns, key=ep._nid_key):
        rem = (shs | (owns - {u})) | {root}
        comp, nc = _ref_label_cc(rem, tg.adj)
        cands = {
            nb
            for n in rem
            for nb in tg.adj[n]
            if nb not in blocked
            and not tg.eff_nodes[nb].get("isKeystone")
            and not tg.eff_nodes[nb].get("isJewelSocket")
        }
        for v in sorted(cands, key=ep._nid_key):
            if nc > 1 and len({comp[nb] for nb in tg.adj[v] if nb in comp}) != nc:
                continue
            nt = shs | (owns - {u}) | {v}
            if not tg.satisfies_unlock_constraints(nt):
                continue
            if not audit_attribute_node_hygiene(nt, tg.adj, tg.eff_nodes, root=root).is_clean:
                continue
            ref_branch.append((u, v))
    got_branch = ep._enumerate_legal_ws_branch_1for1_swaps(shared, ws1, ws2, root, tg)
    assert got_branch == ref_branch

    # Reference cross swaps
    ref_cross: list[tuple[str, str]] = []
    for u in sorted(ws1, key=ep._nid_key):
        for v in sorted(ws2, key=ep._nid_key):
            t1 = shs | (owns - {u}) | {v}
            t2 = shs | (oths - {v}) | {u}
            if _ref_label_cc(t1 | {root}, tg.adj)[1] != 1 or _ref_label_cc(t2 | {root}, tg.adj)[1] != 1:
                continue
            if not (tg.satisfies_unlock_constraints(t1) and tg.satisfies_unlock_constraints(t2)):
                continue
            if not (
                audit_attribute_node_hygiene(t1, tg.adj, tg.eff_nodes, root=root).is_clean
                and audit_attribute_node_hygiene(t2, tg.adj, tg.eff_nodes, root=root).is_clean
            ):
                continue
            ref_cross.append((u, v))
    got_cross = ep._enumerate_legal_ws_cross_swaps(shared, ws1, ws2, root, tg)
    assert got_cross == ref_cross


def test_polish_shared_split_tree_phase_b_lazy_ordering() -> None:
    tg, root, shared, ws1, ws2 = _build_fixture_graph()
    weights = {str(i): float(i) for i in range(1, 26)}
    seen_batches: list[list[list[str]]] = []

    def eval_batch(cands: list[list[str]]) -> list[tuple[float, dict[str, Any]]]:
        seen_batches.append([list(c) for c in cands])
        return [(sum(weights[n] for n in c), {}) for c in cands]

    best_sh, best_sc, _, n_evals = ep._polish_shared_split_tree(
        shared,
        ws1,
        ws2,
        root,
        tg,
        eval_batch,
        cur_score=sum(weights[n] for n in shared),
        cur_meta={},
        node_weights=weights,
        max_rounds=2,
        max_branch_size=2,
    )
    assert best_sc >= sum(weights[n] for n in shared)
    assert len(best_sh) == len(shared)
    assert n_evals == sum(len(b) for b in seen_batches)
    # Every candidate evaluated in every batch must be legally connected, disjoint, and sorted
    for batch in seen_batches:
        assert len(batch) <= 80
        for cand in batch:
            assert cand == sorted(cand, key=ep._nid_key)
            assert not (set(cand) & set(ws1))
            assert not (set(cand) & set(ws2))


def test_state_cache_key_canonical_identity() -> None:
    nodes = ["2", "4", "5"]
    ws1 = ["10", "11"]
    ws2 = ["20", "21"]
    bars = {"SkillA": ("Sup1", "Sup2"), "SkillB": ("Sup3",)}
    disc = {"anoint": "NodeX", "nested": {"k": [1, 2]}}

    full_k = ep._state_cache_key(nodes, ws1, ws2, {**bars, "SkillA": ("Sup4", "Sup5")}, disc)
    n_k = tuple(str(n) for n in nodes)
    w1_k = tuple(str(n) for n in ws1)
    w2_k = tuple(str(n) for n in ws2)
    base_bk = ep._bars_key(bars)
    base_dk = ep._disc_key(disc)
    fast_bar_k = (n_k, w1_k, w2_k, (("SkillA", ("Sup4", "Sup5")), *base_bk[1:]), base_dk)
    assert fast_bar_k == full_k

    full_dk = ep._state_cache_key(nodes, ws1, ws2, bars, {**disc, "anoint": "NodeY"})
    fast_disc_k = (n_k, w1_k, w2_k, base_bk, (("anoint", ("str", "NodeY")), *base_dk[1:]))
    assert fast_disc_k == full_dk


def test_audit_stage_optimality_pooled_batch_parity(monkeypatch: Any) -> None:
    tg, root, shared, ws1, ws2 = _build_fixture_graph()
    fake_pool = ["A", "B", "C", "D"]
    monkeypatch.setattr(sks, "datamined_legal_supports", lambda sk, **kw: list(fake_pool))
    monkeypatch.setattr(ss, "_lineage_key", lambda g: "LinX" if g == "C" else None)
    monkeypatch.setattr(ss, "_support_families", lambda g: ("famAB",) if g in ("A", "B") else (g.lower(),))
    monkeypatch.setattr(
        ss,
        "_is_combo_legal",
        lambda sk, sups, **kw: (
            len(set(sups)) == len(sups)
            and not ({"A", "B"}.issubset(set(sups)))
            and not any(s == "C" and "LinX" in kw.get("used_lineage_elsewhere", ()) for s in sups)
        ),
    )

    bars = {"S1": ("X", "Y"), "S2": ("Z", "W")}
    disc = {"d1": 0, "d2": 10}
    disc_doms = {"d1": [0, 1, 2], "d2": [10, 20]}

    def eval_fn(
        sh: list[str], w1: list[str], w2: list[str], b: dict[str, tuple[str, ...]], d: dict[str, Any]
    ) -> tuple[float, dict[str, Any]]:
        sc = float(sum(ord(ch) for sup in b.values() for g in sup for ch in g))
        sc += float(d["d1"]) * 0.5 + float(d["d2"]) * 0.1
        return (sc, {})

    batch_calls = 0

    def eval_batch(items: list[Any]) -> list[tuple[float, dict[str, Any]]]:
        nonlocal batch_calls
        batch_calls += 1
        return [eval_fn(*it) for it in items]

    seq_audit = ep.audit_stage_optimality(
        "test",
        shared,
        bars,
        tg,
        root,
        eval_fn,
        ws1_nodes=ws1,
        ws2_nodes=ws2,
        discrete_choices=disc,
        discrete_domains=disc_doms,
        audit_passives=False,
        audit_2swap_supports=True,
        top_m_2swap=None,
    )
    pooled_audit = ep.audit_stage_optimality(
        "test",
        shared,
        bars,
        tg,
        root,
        eval_fn,
        eval_batch_fn=eval_batch,
        ws1_nodes=ws1,
        ws2_nodes=ws2,
        discrete_choices=disc,
        discrete_domains=disc_doms,
        audit_passives=False,
        audit_2swap_supports=True,
        top_m_2swap=None,
    )
    # Pooled mode batches all uncached support (1+2-swap) and discrete checks into a single eval_batch call
    assert batch_calls == 1
    assert pooled_audit == seq_audit


def test_plan_stage_travel_attributes_fractional_rounding_parity() -> None:
    # Include fractional multipliers near integer rounding boundaries (e.g. 1.15 * 10 = 11.5, 1.2 * 5 = 6.0)
    stages = {
        "Act 1": ["1", "2", "3", "4", "5", "6"],
        "Act 6": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"],
        "Early": ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"],
    }
    reqs = {
        "Act 1": (10, 10, 5),
        "Act 6": (18, 12, 10),
        "Early": (25, 15, 15),
    }
    res = prog.plan_stage_travel_attributes(
        stages,
        reqs,
        travel_node_ids=["2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"],
        base_attrs=(5, 5, 5),
        stage_attr_mults={
            "Act 1": (1.2, 1.0, 1.1),
            "Act 6": (1.15, 1.2, 1.0),
            "Early": (1.2, 1.15, 1.1),
        },
        default_attr="int",
        attr_safety_buffer=(2, 2, 2),
        surplus_attr_weights=(0.3, 0.2, 0.5),
        respec_limits={"Act 1 → Act 6": 0, "Act 6 → Early": 10},
    )
    assert res.errors == []
    # Recompute each stage's attrs directly via _eval_stage_pool and verify exact equality
    for s in stages:
        mul = {
            "Act 1": (1.2, 1.0, 1.1),
            "Act 6": (1.15, 1.2, 1.0),
            "Early": (1.2, 1.15, 1.1),
        }[s]
        expected = prog._eval_stage_pool(
            (5.0, 5.0, 5.0),
            (0.0, 0.0, 0.0),
            mul,
            sorted(res.travel_by_stage[s].keys(), key=prog._nid_key),
            res.travel_by_stage[s],
            {},
        )
        assert res.attrs_by_stage[s] == expected


def test_progression_graph_helpers_parity_and_memoization() -> None:
    adj = {
        "1": ["5", "2"],
        "2": ["1", "3", "4"],
        "3": ["2"],
        "4": ["2", "6"],
        "5": ["1", "7"],
        "6": ["4"],
        "7": ["5", "8"],
        "8": ["7"],
    }
    assert prog.connected_component(["2", "3", "4", "6"], "1", adj) == {"1", "2", "3", "4", "6"}
    assert prog.exclusive_branch(["2", "3", "4", "5", "6", "7", "8"], "4", "1", adj) == {"4", "6"}
    assert prog.exclusive_branch(["2", "3", "4", "5", "6", "7", "8"], "4", "1", adj, protected=["6"]) == set()

    grown = prog.grow_campaign_progression(
        ["2", "3", "4", "5", "6", "7", "8"],
        {"Act 1": 2, "Act 2": 4, "Act 3": 7},
        "1",
        adj,
        priority_order=["6"],
        score_fn=lambda nid, st: float(int(nid)),
    )
    assert set(grown["Act 1"]).issubset(grown["Act 2"])
    assert set(grown["Act 2"]).issubset(grown["Act 3"])
    assert len(grown["Act 1"]) == 2
    assert len(grown["Act 2"]) == 4
    assert len(grown["Act 3"]) == 7

    calls: dict[str, int] = {}

    def score_leaf(u: str) -> float:
        calls[u] = calls.get(u, 0) + 1
        return float(int(u)) * 1.5

    picked = prog.pick_ws_leaves(["2", "3", "4", "5", "6", "7", "8"], 3, "1", adj, score_fn=score_leaf)
    assert picked == ["6", "7", "8"]
    # Each leaf's score_fn should be evaluated at most once per pick_ws_leaves call
    assert all(cnt == 1 for cnt in calls.values())

    errs = prog.validate_weapon_set_split(["2", "4"], ["6"], ["5", "7"], "1", adj, max_ws_points=2)
    assert errs == []
