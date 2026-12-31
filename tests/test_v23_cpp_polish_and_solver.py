"""Wave 23 regression tests: C++17 polish legality parity, graph cache, and solver optimality helpers."""

from __future__ import annotations

from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified.specs import get_build_spec


def _grow_connected_tree(graph: tg.TreeGraph, root: str, count: int) -> list[str]:
    chosen: list[str] = []
    seen = {root}
    frontier = list(graph.adj.get(root, ()))
    while frontier and len(chosen) < count:
        u = frontier.pop(0)
        if u in seen or u in ets.BANNED_PLAYFEEL_KEYSTONES:
            continue
        seen.add(u)
        chosen.append(u)
        for nb in graph.adj.get(u, ()):
            if nb not in seen:
                frontier.append(nb)
    return chosen


def test_indexed_tree_graph_cache_hit() -> None:
    ets._INDEXED_GRAPH_CACHE.clear()
    spec = get_build_spec("maa_sword")
    root = spec.tree_root
    graph = tg.TreeGraph(class_name=spec.class_name, ascendancy_id=spec.allowed_ascendancies[0], roots=[root])
    ig1 = ets.IndexedTreeGraph.from_tree_graph(graph, root)
    ig2 = ets.IndexedTreeGraph.from_tree_graph(graph, root)
    assert ig1 is ig2
    assert 1 <= len(ets._INDEXED_GRAPH_CACHE) <= 32


def test_repair_ws_split_hygiene_lock_ws_fixes_shared_cycle_without_moving_ws() -> None:
    """_repair_ws_split_hygiene(lock_ws=True) repairs a redundant WS2 attribute node via unlocked shared swap."""
    from types import SimpleNamespace

    from sebbuild_poe2.core import tree_audit as ta
    from sebbuild_poe2.unified import optimizer as opt

    # Synthetic graph mirroring Monk Act 6:
    #   root(0) -> N1(1) -> N2(2) -> XBad(3, shared unlocked) -> N3(5, pinned WS2) <- Attr(4, pinned WS2) <- root(0)
    #   root(0) -> NAlt(6, clean frontier replacement)
    #   N1(1)   -> W1Leaf(7, pinned WS1)
    # In shared | WS2 = {1,2,3} | {4,5}, 2-hop node 3 closes cycle 0-1-2-3-5-4 making pinned WS2 attr node 4 redundant.
    # Removing 3 and adding 6 resolves the cycle without mutating pinned WS1/WS2!
    eff = {
        "0": {"name": "Root"},
        "1": {"name": "N1", "isNotable": True},
        "2": {"name": "N2", "isNotable": True},
        "3": {"name": "XBad", "isNotable": True},
        "4": {"name": "Attribute", "isGenericAttribute": True},
        "5": {"name": "N3", "isNotable": True},
        "6": {"name": "NAlt", "isNotable": True},
        "7": {"name": "W1Leaf", "isNotable": True},
    }
    adj = {
        "0": ["1", "4", "6"],
        "1": ["0", "2", "7"],
        "2": ["1", "3"],
        "3": ["2", "5"],
        "4": ["0", "5"],
        "5": ["3", "4"],
        "6": ["0"],
        "7": ["1"],
    }
    fake_g = SimpleNamespace(eff_nodes=eff, adj=adj)
    sh = ["1", "2", "3"]
    w1 = ["7"]
    w2 = ["4", "5"]
    h_init = ta.audit_attribute_node_hygiene(set(sh) | set(w2), adj, eff, root="0")
    assert "4" in h_init.redundant_attrs

    res = opt._repair_ws_split_hygiene(
        sh,
        w1,
        w2,
        fake_g,  # type: ignore[arg-type]
        "0",
        eff_budget=6,
        ws_cap=2,
        weights={k: 1.0 for k in eff},
        required_sh={"1", "2"},
        forbidden_base=set(),
        lock_ws=True,
    )
    assert res is not None
    new_sh, new_w1, new_w2 = res
    assert sorted(new_w1) == ["7"]
    assert sorted(new_w2) == ["4", "5"]
    assert "3" not in new_sh and "6" in new_sh
    h_after = ta.audit_attribute_node_hygiene(set(new_sh) | set(new_w2), adj, eff, root="0")
    assert not (h_after.dead_end_attrs or h_after.redundant_attrs or h_after.zero_notable_sub_attrs)
