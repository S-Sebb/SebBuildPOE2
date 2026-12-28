"""Parity, cache-behavior, pickling, and AST tests for Wave 15 parser & bridge optimizations."""

from __future__ import annotations

import ast
import dataclasses
import pickle
from pathlib import Path

from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import tree_parser as tp


def _four_profiles() -> tuple[tp.BuildArchetypeProfile, ...]:
    return (
        tp.INVOKER_DAGGER_PROFILE,
        tp.MAA_2H_SWORD_PROFILE,
        tp.BuildArchetypeProfile(
            name="v15_spell_cold",
            weapon_types=frozenset({"staff", "wand"}),
            damage_types=frozenset({"cold"}),
            uses_attacks=False,
            uses_spells=True,
            uses_freeze_chill=True,
            uses_es=True,
            uses_mana=True,
        ),
        tp.BuildArchetypeProfile(
            name="v15_minion_fire",
            weapon_types=frozenset({"sceptre"}),
            damage_types=frozenset({"fire"}),
            uses_attacks=False,
            uses_spells=True,
            uses_minions=True,
            uses_ignite=True,
            uses_es=True,
            uses_spirit=True,
        ),
    )


def test_four_profiles_no_lru_thrashing_and_clause_cache_hits() -> None:
    profiles = _four_profiles()
    raw = tp.load_tree_data()
    nodes = raw["nodes"]
    n_nodes = len(nodes)
    assert n_nodes > 5000

    tp.parse_tree_nodes.cache_clear()
    tp._parse_single_node_cached.cache_clear()
    tp._parse_single_clause_cached.cache_clear()

    parsed_maps = [tp.parse_tree_nodes(p) for p in profiles]
    for pmap in parsed_maps:
        assert len(pmap) == n_nodes

    cold_node_info = tp._parse_single_node_cached.cache_info()
    assert cold_node_info.maxsize >= 65536
    assert cold_node_info.currsize == n_nodes * len(profiles)
    assert cold_node_info.misses == n_nodes * len(profiles)

    clause_info = tp._parse_single_clause_cached.cache_info()
    assert clause_info.hits > 0, "Expected duplicate stat clauses across 5,631 nodes to hit clause cache"

    # Second pass via parse_single_node across all 4 profiles must have 100% hits and zero new misses.
    for p, pmap in zip(profiles, parsed_maps, strict=True):
        for nid, nd in nodes.items():
            pn = tp.parse_single_node(str(nid), nd, p)
            assert pn == pmap[str(nid)]

    warm_node_info = tp._parse_single_node_cached.cache_info()
    assert warm_node_info.hits == n_nodes * len(profiles)
    assert warm_node_info.misses == cold_node_info.misses


def test_project_parsed_node_buckets_matches_get_projected_tree_deltas() -> None:
    key_renames = {"inc_attack": "atk_inc", "attack_speed": "as_inc", "fire_res": "f_res"}
    bucket_overrides = {"offence": {"inc_phys": "phys_inc_custom"}}
    downside_overrides = {"minus_chaos_res": (("chaos_res_custom", -1.0),)}
    skip_downsides = frozenset({"mana_cost_inc"})

    for prof in _four_profiles():
        pmap = tp.parse_tree_nodes(prof)
        # Default options
        proj_direct: dict[str, float] = {}
        proj_flat: dict[str, float] = {}
        flat_map = psb.get_projected_tree_deltas(prof)
        for nid in sorted(pmap):
            psb.project_parsed_node_buckets(pmap[nid], proj_direct)
            for k, v in flat_map[nid]:
                proj_flat[k] = proj_flat.get(k, 0.0) + v
        assert proj_direct == proj_flat
        assert (
            "mana_cost_inc" in proj_direct
            or "less_spirit" in proj_direct
            or "inc_attack" in proj_direct
            or len(proj_direct) > 50
        )

        # Custom renames / overrides / skip_downsides
        proj_direct_opt: dict[str, float] = {}
        proj_flat_opt: dict[str, float] = {}
        flat_map_opt = psb.get_projected_tree_deltas(
            prof,
            key_renames=key_renames,
            bucket_overrides=bucket_overrides,
            downside_rule_overrides=downside_overrides,
            skip_downsides=skip_downsides,
        )
        for nid in sorted(pmap):
            psb.project_parsed_node_buckets(
                pmap[nid],
                proj_direct_opt,
                key_renames=key_renames,
                bucket_overrides=bucket_overrides,
                downside_rule_overrides=downside_overrides,
                skip_downsides=skip_downsides,
            )
            for k, v in flat_map_opt[nid]:
                proj_flat_opt[k] = proj_flat_opt.get(k, 0.0) + v
        assert proj_direct_opt == proj_flat_opt
        assert "mana_cost_inc" not in proj_direct_opt

    # Mutability safety: mutating returned aggregation dicts must not affect cached entries.
    inv_flat = psb.get_projected_tree_deltas(tp.INVOKER_DAGGER_PROFILE)
    agg_a: dict[str, float] = {}
    for deltas in inv_flat.values():
        for k, v in deltas:
            agg_a[k] = agg_a.get(k, 0.0) + v
    snapshot_val = agg_a.get("inc_attack", 0.0)
    agg_a["inc_attack"] = -999999.0
    agg_a["injected_key"] = 12345.0

    agg_b: dict[str, float] = {}
    for deltas in psb.get_projected_tree_deltas(tp.INVOKER_DAGGER_PROFILE).values():
        for k, v in deltas:
            agg_b[k] = agg_b.get(k, 0.0) + v
    assert agg_b.get("inc_attack", 0.0) == snapshot_val
    assert "injected_key" not in agg_b


def test_build_archetype_profile_hash_and_pickle_round_trip() -> None:
    prof = tp.BuildArchetypeProfile(
        name="pickle_test",
        weapon_types=frozenset({"sword", "two_handed"}),
        damage_types=frozenset({"phys", "fire"}),
        uses_rage=True,
    )
    # Round-trip before hash is cached
    unpickled_pre = pickle.loads(pickle.dumps(prof))
    assert unpickled_pre == prof
    assert hash(unpickled_pre) == hash(prof)

    # Round-trip after hash is cached
    h1 = hash(prof)
    h2 = hash(prof)
    assert h1 == h2
    unpickled_post = pickle.loads(pickle.dumps(prof))
    assert unpickled_post == prof
    assert hash(unpickled_post) == h1

    # Dataclass semantics preserved
    assert "_cached_hash" not in dataclasses.asdict(prof)
    assert all(f.name != "_cached_hash" for f in dataclasses.fields(prof))
    replaced = dataclasses.replace(prof, uses_rage=False)
    assert replaced != prof
    assert hash(replaced) != hash(prof)


def test_tree_parser_has_zero_inline_regex_calls() -> None:
    src = Path(tp.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    inline = [
        (node.lineno, ast.unparse(node))
        for node in ast.walk(tree)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "re"
            and node.func.attr != "compile"
        )
    ]
    assert not inline, f"Found uncompiled inline regex calls: {inline[:5]}"
