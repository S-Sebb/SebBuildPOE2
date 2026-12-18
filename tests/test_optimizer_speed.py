"""Fast regression tests for optimizer parallelism, BFS parity, checkpoints, and fail-fast checks."""

from __future__ import annotations

import copy
import dataclasses
import json
import logging
import os
import random
from pathlib import Path
from typing import Any

import pytest

from sebbuild_poe2.core import parallel as par
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core.parallel import DEFAULT_WORKER_CAP, default_max_workers
from sebbuild_poe2.core.sustain_combat import FixedStepLeech


class _InlinePool:
    """Minimal synchronous stand-in for ProcessPoolExecutor in unit tests."""

    def __init__(self) -> None:
        self.map_calls = 0

    def map(self, fn: Any, iterable: Any) -> list[Any]:
        self.map_calls += 1
        return [fn(item) for item in iterable]


def test_default_max_workers_respects_affinity_memory_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(par, "available_cpu_count", lambda: 96)
    monkeypatch.setattr(par, "available_memory_gb", lambda: 256.0)
    assert default_max_workers(None) == DEFAULT_WORKER_CAP
    assert default_max_workers(64) == 64
    assert default_max_workers(200) == 96
    assert default_max_workers(0) == 1
    assert default_max_workers(None, ram_per_worker_gb=4.0, max_ram_gb=20.0) == 5

    # Low available RAM restricts auto-default (10 GiB * 0.8 / 0.5 = 16; 0.25 GiB -> 1).
    monkeypatch.setattr(par, "available_memory_gb", lambda: 10.0)
    assert default_max_workers(None) == 16
    monkeypatch.setattr(par, "available_memory_gb", lambda: 0.25)
    assert default_max_workers(None) == 1

    # Explicit affinity mask limits both auto-default and explicit request.
    monkeypatch.undo()
    if hasattr(os, "sched_getaffinity"):
        monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: {0, 1, 2, 3, 4, 5})
        monkeypatch.setattr(par, "available_memory_gb", lambda: 256.0)
        assert par.available_cpu_count() == 6
        assert default_max_workers(None) == 6
        assert default_max_workers(32) == 6


def test_maa_lane_workers_never_exceed_requested_total() -> None:
    from sebbuild_poe2.maa_sword import optimizer as maa_opt

    assert maa_opt._resolve_maa_lane_workers(1, cpu_cnt=96, parallel_lanes=True) == (False, 1)
    assert maa_opt._resolve_maa_lane_workers(2, cpu_cnt=96, parallel_lanes=True) == (False, 2)
    assert maa_opt._resolve_maa_lane_workers(3, cpu_cnt=24, parallel_lanes=True) == (True, 1)
    assert maa_opt._resolve_maa_lane_workers(10, cpu_cnt=96, parallel_lanes=True) == (True, 3)
    assert maa_opt._resolve_maa_lane_workers(24, cpu_cnt=16, parallel_lanes=True) == (False, 24)
    assert maa_opt._resolve_maa_lane_workers(24, cpu_cnt=96, parallel_lanes=False) == (False, 24)


def test_multi_source_bfs_matches_path_within_allowed() -> None:
    adj = {
        "0": {"2", "10", "1"},
        "1": {"0", "3", "4"},
        "2": {"0", "4", "5"},
        "3": {"1", "6"},
        "4": {"1", "2", "6"},
        "5": {"2", "7"},
        "6": {"3", "4", "8"},
        "7": {"5", "8"},
        "8": {"6", "7"},
        "10": {"0", "11"},
        "11": {"10"},
    }
    s_adj = prog.as_sorted_adj(adj)
    allowed = set(adj.keys()) - {"5"}
    src = {"0", "10"}
    prev, dist = prog.multi_source_shortest_paths_within(src, allowed, s_adj, max_hops=3)
    for tgt in sorted(adj.keys(), key=int):
        if tgt in src:
            continue
        ref = prog.path_within_allowed(src, tgt, allowed, adj, include_src=False)
        if ref is not None and len(ref) > 3:
            ref = None
        got = prog.extract_bfs_path(prev, tgt) if tgt in prev else None
        assert got == ref, f"Mismatch for {tgt}: got={got}, ref={ref}"
        if ref is not None:
            assert dist[tgt] == len(ref)
        # Also verify SortedAdj fast path inside path_within_allowed
        assert prog.path_within_allowed(src, tgt, allowed, s_adj, include_src=False) == prog.path_within_allowed(
            src, tgt, allowed, adj, include_src=False
        )


def test_path_within_allowed_sorted_adj_normalizes_int_allowed() -> None:
    adj = {"1": {"2"}, "2": {"1", "3"}, "3": {"2"}}
    s_adj = prog.as_sorted_adj(adj)
    assert prog.path_within_allowed(1, 2, {2}, adj) == ["2"]
    assert prog.path_within_allowed(1, 2, {2}, s_adj) == ["2"]
    assert prog.path_within_allowed(1, 3, {2, "3"}, s_adj) == ["2", "3"]
    assert prog.path_within_allowed(1, 3, frozenset({2, 3}), s_adj) == ["2", "3"]
    assert prog.path_within_allowed(1, 3, {2}, s_adj) is None
    assert prog.path_within_allowed(1, 3, s_adj.keys(), s_adj) == ["2", "3"]
    assert prog.path_within_allowed(1, 3, frozenset(s_adj.keys()), s_adj) == ["2", "3"]


def test_edge_only_tree_check_matches_full_edge_count() -> None:
    """Verify the incremental edge-only tree check matches counting all edges in ``src | p``."""
    rng = random.Random(20261218)
    for _ in range(150):
        n = rng.randint(6, 28)
        adj: dict[str, set[str]] = {str(i): set() for i in range(n)}
        for i in range(1, n):
            parent = rng.randrange(i)
            adj[str(i)].add(str(parent))
            adj[str(parent)].add(str(i))
        # Add random extra edges so candidate paths can introduce cycles/chords.
        for _ in range(rng.randint(0, n)):
            u = str(rng.randrange(n))
            v = str(rng.randrange(n))
            if u != v:
                adj[u].add(v)
                adj[v].add(u)
        s_adj = prog.as_sorted_adj(adj)
        # Grow a guaranteed-tree `src_set` from node "0".
        src_set = {"0"}
        for _ in range(rng.randint(0, n // 2)):
            frontier = [
                nb
                for u in sorted(src_set, key=int)
                for nb in s_adj[u]
                if nb not in src_set and sum(1 for x in s_adj[nb] if x in src_set) == 1
            ]
            if not frontier:
                break
            src_set.add(rng.choice(frontier))
        prev, _ = prog.multi_source_shortest_paths_within(src_set, set(adj.keys()), s_adj, max_hops=6)
        for tgt in prev:
            if tgt in src_set:
                continue
            p = prog.extract_bfs_path(prev, tgt)
            p_set = set(p)
            edge_cnt = 0
            for u in p_set:
                for v in s_adj.get(u, ()):
                    if v in src_set or (v in p_set and u < v):
                        edge_cnt += 1
            full = src_set | p_set
            full_edges = sum(1 for u in full for v in adj.get(u, ()) if v in full and int(u) < int(v))
            assert (edge_cnt == len(p)) == (full_edges == len(full) - 1)


def test_fixed_step_leech_deque_monotonic_expiry() -> None:
    fl = FixedStepLeech(ticks_per_second=10)
    assert fl.rate(0) == 0.0
    fl.hit(0, 50.0)
    fl.hit(2, 30.0)
    assert fl.rate(5) == 50.0
    assert fl.rate(10) == 30.0  # first instance expired at tick 10
    fl.hit(11, 80.0)  # stronger newer hit subsumes 30.0
    assert len(fl.active) == 1
    assert fl.rate(20) == 80.0
    assert fl.rate(21) == 0.0
    fl.hit(22, 40.0)
    fl.clear()
    assert fl.rate(22) == 0.0


def test_step_ee_cooldown_prob_non_monotonic_and_builtin_sum() -> None:
    from sebbuild_poe2.invoker.sim import step_ee_cooldown_prob

    # Tail expired while head is still active (would be wrongly cleared by a [-1] <= cutoff shortcut).
    ev1 = [(5.0, 0.2), (1.0, 0.3), (0.5, 0.1)]
    trig1 = step_ee_cooldown_prob(ev1, now_t=2.0, cd_s=1.0, p_swing_crit=0.5)
    assert trig1 == pytest.approx(0.4)
    assert ev1 == [(5.0, 0.2), (3.0, pytest.approx(0.4))]

    # Middle active flanked by expired head and tail.
    ev2 = [(1.0, 0.3), (5.0, 0.25), (1.5, 0.4)]
    trig2 = step_ee_cooldown_prob(ev2, now_t=2.0, cd_s=1.0, p_swing_crit=1.0)
    assert trig2 == pytest.approx(0.75)
    assert [t for t, _ in ev2] == [5.0, 3.0]

    # Built-in sum() is compensated on Python 3.12+: sum([0.1] * 10) == 1.0 exactly (naive loop is 0.9999999999999999).
    ev3 = [(10.0, 0.1) for _ in range(10)]
    trig3 = step_ee_cooldown_prob(ev3, now_t=0.0, cd_s=1.0, p_swing_crit=1.0)
    assert trig3 == max(0.0, 1.0 - sum([0.1] * 10))


def test_checkpoint_io_unique_temp_and_corrupt_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from sebbuild_poe2.search.metrics import load_checkpoint, save_checkpoint

    ck = tmp_path / "phase.json"
    replaced_srcs: list[str] = []
    real_replace = os.replace

    def _spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replaced_srcs.append(str(src))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _spy_replace)
    save_checkpoint(ck, {"val": 1}, run_config_digest="abc")
    save_checkpoint(ck, {"val": 2}, run_config_digest="abc")
    assert len(replaced_srcs) == 2
    assert replaced_srcs[0] != replaced_srcs[1]
    assert all(Path(s).parent == tmp_path for s in replaced_srcs)
    assert list(tmp_path.glob("*.tmp")) == []
    assert load_checkpoint(ck, expected_run_config_digest="abc")["val"] == 2  # type: ignore[index]

    # Failed replace cleans up temp file and preserves prior checkpoint.
    monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        save_checkpoint(ck, {"val": 3}, run_config_digest="abc")
    assert list(tmp_path.glob("*.tmp")) == []
    assert load_checkpoint(ck, expected_run_config_digest="abc")["val"] == 2  # type: ignore[index]

    # Malformed JSON -> cache miss with warning.
    ck.write_text("{truncated", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="sebbuild_poe2.search.metrics"):
        assert load_checkpoint(ck) is None
    assert any("malformed" in rec.message.lower() for rec in caplog.records)

    # Non-object JSON -> cache miss with warning.
    caplog.clear()
    ck.write_text("[1, 2, 3]", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="sebbuild_poe2.search.metrics"):
        assert load_checkpoint(ck) is None
    assert any("non-object" in rec.message.lower() for rec in caplog.records)


def test_maa_campaign_checkpoint_digest_covers_all_inputs(tmp_path: Path) -> None:
    from sebbuild_poe2.maa_sword import optimizer as maa_opt
    from sebbuild_poe2.search.metrics import load_checkpoint, save_checkpoint

    base_early: dict[str, Any] = {
        "alloc_nodes": ["10", "2", "1"],
        "weapon_set_1_nodes": ["20", "15"],
        "weapon_set_2_nodes": ["30"],
        "asc_nodes": ["62386", "34463"],
        "travel_allocs": {"1": "str", "2": "dex"},
        "anoint_name": "Titanic",
        "karui_lesson": "kaom",
        "gear_spec": {"weapon_base": "Broad Greatsword", "sustain_mode": "blood_magic"},
        "literal_items_override": None,
        "searched_supports": {"Worldcutter": ["Brutality I"]},
        "jewel_loadout": [{"socket_nid": "99", "family": "standard_rare"}],
        "disconnected_nodes": [],
        "attributes": {"req_str": 100, "req_dex": 50, "req_int": 20},
    }
    base_prior = {"1": {"nodes": ["1", "2"]}}
    d0 = maa_opt._maa_campaign_checkpoint_digest(
        base_early, joint_karui="kaom", prior_camp_acts=base_prior, baseline_sha256="deadbeef"
    )

    # Order-only node list permutations and cache_fingerprint must keep the same digest.
    reordered = copy.deepcopy(base_early)
    reordered["alloc_nodes"] = ["1", "10", "2"]
    reordered["weapon_set_1_nodes"] = ["15", "20"]
    reordered["cache_fingerprint"] = "ignore_me"
    assert (
        maa_opt._maa_campaign_checkpoint_digest(
            reordered, joint_karui="kaom", prior_camp_acts=base_prior, baseline_sha256="deadbeef"
        )
        == d0
    )

    mutations: list[tuple[str, dict[str, Any]]] = [
        ("alloc", {**base_early, "alloc_nodes": ["1", "2", "99"]}),
        ("ws1", {**base_early, "weapon_set_1_nodes": ["15", "21"]}),
        ("ws2", {**base_early, "weapon_set_2_nodes": []}),
        ("asc", {**base_early, "asc_nodes": ["62386", "50042"]}),
        ("asc_order", {**base_early, "asc_nodes": ["34463", "62386"]}),
        ("int_ids", {**base_early, "alloc_nodes": [10, 2, 1]}),
        ("travel", {**base_early, "travel_allocs": {"1": "int", "2": "dex"}}),
        ("gear", {**base_early, "gear_spec": {"weapon_base": "Bastard Sword", "sustain_mode": "blood_magic"}}),
        ("items", {**base_early, "literal_items_override": [{"slot": "Weapon 1"}]}),
        ("supports", {**base_early, "searched_supports": {"Worldcutter": ["Heft"]}}),
        ("jewels", {**base_early, "jewel_loadout": [{"socket_nid": "99", "family": "diamond"}]}),
        ("disc", {**base_early, "disconnected_nodes": ["77"]}),
        ("anoint", {**base_early, "anoint_name": "Beef"}),
        ("attrs", {**base_early, "attributes": {"req_str": 120, "req_dex": 50, "req_int": 20}}),
    ]
    for label, mutated in mutations:
        dm = maa_opt._maa_campaign_checkpoint_digest(
            mutated, joint_karui="kaom", prior_camp_acts=base_prior, baseline_sha256="deadbeef"
        )
        assert dm != d0, f"MAA campaign digest ignored change to {label}"

    assert (
        maa_opt._maa_campaign_checkpoint_digest(
            base_early, joint_karui="rakiata", prior_camp_acts=base_prior, baseline_sha256="deadbeef"
        )
        != d0
    )
    assert (
        maa_opt._maa_campaign_checkpoint_digest(
            base_early, joint_karui="kaom", prior_camp_acts={"1": {"nodes": ["1", "3"]}}, baseline_sha256="deadbeef"
        )
        != d0
    )
    assert (
        maa_opt._maa_campaign_checkpoint_digest(
            base_early, joint_karui="kaom", prior_camp_acts=base_prior, baseline_sha256="cafebabe"
        )
        != d0
    )

    ck = tmp_path / "campaign_stages_ckpt.json"
    save_checkpoint(ck, {"camp_res": {"ok": True}}, run_config_digest=d0)
    assert load_checkpoint(ck, expected_run_config_digest=d0) is not None
    assert load_checkpoint(ck, expected_run_config_digest="other") is None


def test_maa_final_tiers_dir_fail_fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sebbuild_poe2.maa_sword import engine as v4
    from sebbuild_poe2.maa_sword import optimizer as maa_opt

    # Missing directory raises immediately in main() before building TreeGraph.
    missing = tmp_path / "does_not_exist"
    monkeypatch.setenv("MAA_FINAL_TIERS_DIR", str(missing))
    monkeypatch.delenv("MAA_ONLY_TIERS", raising=False)
    monkeypatch.setattr(v4, "TreeGraph", lambda *_a, **_kw: pytest.fail("TreeGraph should not be built"))
    with pytest.raises(FileNotFoundError, match="MAA_FINAL_TIERS_DIR does not exist"):
        maa_opt.main()

    # File path instead of directory raises NotADirectoryError.
    a_file = tmp_path / "not_a_dir.json"
    a_file.write_text("{}", encoding="utf-8")
    with pytest.raises(NotADirectoryError, match="not a directory"):
        maa_opt._load_and_validate_final_tiers_dir(a_file)

    # Real saved results pass validation.
    saved = json.loads((P.REPO_ROOT / "data" / "results" / "maa_sword_results.json").read_text(encoding="utf-8"))
    tdir = tmp_path / "tiers"
    tdir.mkdir()
    for tk in ("early", "mid", "late", "chase"):
        (tdir / f"{tk}.json").write_text(json.dumps(saved[tk]), encoding="utf-8")
    loaded = maa_opt._load_and_validate_final_tiers_dir(tdir)
    assert set(loaded.keys()) == {"early", "mid", "late", "chase"}

    # Missing tier file.
    (tdir / "chase.json").unlink()
    with pytest.raises(FileNotFoundError, match="chase.json"):
        maa_opt._load_and_validate_final_tiers_dir(tdir)

    # Corrupt JSON.
    (tdir / "chase.json").write_text("{bad", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        maa_opt._load_and_validate_final_tiers_dir(tdir)

    # Non-object JSON.
    (tdir / "chase.json").write_text("[]", encoding="utf-8")
    with pytest.raises(TypeError, match="JSON object"):
        maa_opt._load_and_validate_final_tiers_dir(tdir)

    # Missing required key / empty alloc_nodes / mismatched tier.
    bad_rec = copy.deepcopy(saved["chase"])
    del bad_rec["offense"]["std"]
    (tdir / "chase.json").write_text(json.dumps(bad_rec), encoding="utf-8")
    with pytest.raises(ValueError, match="offense"):
        maa_opt._load_and_validate_final_tiers_dir(tdir)

    bad_rec2 = copy.deepcopy(saved["chase"])
    bad_rec2["alloc_nodes"] = []
    (tdir / "chase.json").write_text(json.dumps(bad_rec2), encoding="utf-8")
    with pytest.raises(ValueError, match="empty 'alloc_nodes'"):
        maa_opt._load_and_validate_final_tiers_dir(tdir)

    bad_rec3 = copy.deepcopy(saved["chase"])
    bad_rec3["tier"] = "early"
    (tdir / "chase.json").write_text(json.dumps(bad_rec3), encoding="utf-8")
    with pytest.raises(ValueError, match="mismatched tier"):
        maa_opt._load_and_validate_final_tiers_dir(tdir)


def test_search_maa_supports_scalar_and_pooled_agree_on_over_cap_jewels(monkeypatch: pytest.MonkeyPatch) -> None:
    from sebbuild_poe2.maa_sword import engine as v4
    from sebbuild_poe2.maa_sword import optimizer as maa_opt

    bp = dataclasses.replace(
        next(b for b in v4.get_v3_blueprints() if b.key == "master_at_arms_blood_sand_sword"),
        spirit_preset="",
        use_blade_conduit=False,
        use_smark=False,
        use_icry=False,
        use_sandblast=False,
        use_bloodied_blade=False,
        use_sand_scour=False,
    )
    cap_flags: list[bool] = []

    def _fake_sim(bp_try: Any, _tier: str, **kwargs: Any) -> dict[str, Any]:
        flag = bool(kwargs.get("enforce_price_cap", False))
        cap_flags.append(flag)
        if flag and kwargs.get("jewel_loadout"):
            raise ValueError("jewel loadout exceeds tier price cap")
        wc_len = len(bp_try.wc_supports or ())
        cyc_len = len(bp_try.cyc_supports or ())
        score = 10.0 + 0.1 * wc_len + 0.05 * cyc_len + (0.01 if "Heft" in (bp_try.wc_supports or ()) else 0.0)
        return {
            "offense": {"sustain_detail": {"sustain_ok": True}},
            "spirit": {"used": 30, "total": 100},
            "_score": score,
        }

    monkeypatch.setattr(v4, "simulate_v3_build_tier", _fake_sim)
    monkeypatch.setattr(maa_opt, "_maa_loadout_objective", lambda r: float(r["_score"]))
    monkeypatch.setattr(maa_opt, "_eval_rank_key", lambda r, _t: (1, 1, float(r["_score"])) if r else (0, 0, -1e18))

    dummy_jewels: Any = ({"socket_nid": "999", "price_div": 9999.0},)
    # Direct worker check: 10-tuple defaults to bool(jewels)=True; explicit 11th False disables cap.
    _, rk_default, r_default = maa_opt._eval_sim_worker((0, bp, "early", ["1"], [], [], [], dummy_jewels, [], ""))
    assert r_default is None and rk_default[0] == 0
    _, rk_nocap, r_nocap = maa_opt._eval_sim_worker((0, bp, "early", ["1"], [], [], [], dummy_jewels, [], "", False))
    assert r_nocap is not None and rk_nocap[0] == 1

    cap_flags.clear()
    sup_scalar, res_scalar = maa_opt.search_maa_supports("early", bp, ["1"], jewel_loadout=dummy_jewels, pool=None)
    assert cap_flags and all(f is False for f in cap_flags)

    cap_flags.clear()
    sup_pooled, res_pooled = maa_opt.search_maa_supports(
        "early",
        bp,
        ["1"],
        jewel_loadout=dummy_jewels,
        pool=_InlinePool(),  # type: ignore[arg-type]
    )
    assert cap_flags and all(f is False for f in cap_flags)
    assert sup_scalar == sup_pooled
    assert res_scalar == res_pooled


def test_map_lpt_dedup_restores_tags_and_stats() -> None:
    from sebbuild_poe2.invoker import optimizer as inv_opt

    calls: list[str] = []

    def _worker(task: dict[str, Any]) -> dict[str, Any]:
        calls.append(task["tag"])
        return {
            "tag": inv_opt._reconcile_socket_tag(task["tag"], 3, force_min_sockets=task.get("force_min_sockets")),
            "n_sockets": 3,
            "cfg": {"key": task["k"]},
        }

    tasks = [
        {"k": "A", "tag": "alpha_2sock"},
        {"k": "A", "tag": "beta_2sock"},
        {"k": "B", "tag": "gamma"},
    ]
    stats: dict[str, dict[str, int]] = {}
    out = inv_opt._map_lpt_dedup(
        _worker,
        tasks,
        workers=1,
        cost_fn=lambda x: (1,),
        dedup_key_fn=lambda x: x["k"],
        phase_name="phaseB_tree",
        stats_out=stats,
    )
    assert calls == ["alpha_2sock", "gamma"]
    assert [r["tag"] for r in out] == ["alpha_3sock", "beta_3sock", "gamma"]
    assert stats["phaseB_tree"] == {"total": 3, "unique_evaluated": 2, "pruned_exact_dedup": 1}

    # Duplicate output must not alias nested dicts with the first output.
    out[1]["cfg"]["key"] = "MUTATED"
    assert out[0]["cfg"]["key"] == "A"

    # Empty tasks still record zero counts.
    assert (
        inv_opt._map_lpt_dedup(
            _worker,
            [],
            workers=1,
            cost_fn=lambda x: (1,),
            dedup_key_fn=lambda x: x["k"],
            phase_name="empty",
            stats_out=stats,
        )
        == []
    )
    assert stats["empty"] == {"total": 0, "unique_evaluated": 0, "pruned_exact_dedup": 0}


def test_invoker_optimize_fails_fast_on_corrupt_incumbent(tmp_path: Path) -> None:
    from sebbuild_poe2.invoker import optimizer as inv_opt

    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json")
    with pytest.raises(ValueError, match="Invalid JSON in retain_incumbent_path"):
        inv_opt.optimize_full_v10_pack(max_workers=1, retain_incumbent_path=bad)


def test_invoker_phase_d_checkpoint_resume_matches_uninterrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Interrupted-then-resumed runs from phaseD_pre_recovery and phaseD_post_recovery equal uninterrupted output."""
    from types import SimpleNamespace

    from sebbuild_poe2.core import special_variants as sv
    from sebbuild_poe2.core import tree_audit as ta
    from sebbuild_poe2.core import validators as val
    from sebbuild_poe2.invoker import builder as inv_b
    from sebbuild_poe2.invoker import optimizer as inv_opt
    from sebbuild_poe2.invoker import passive_search as inv_ps
    from sebbuild_poe2.invoker import sim as v7sim
    from sebbuild_poe2.invoker import sim_base as v10

    tiers = ("early", "mid", "late", "chase")
    asc_stub = {
        "ascendancy": "Invoker",
        "key": "inv_base",
        "notable_ids": [],
        "notable_names": [],
        "asc_nodes": ["100"],
        "asc_overrides": {"use_ee": False, "use_grace": True, "use_unbound": True},
        "use_ee": False,
        "use_grace": True,
    }
    counts = {"seeds": 0, "camp": 0, "links": 0, "recover": 0, "refine": 0}
    fail_at = {"recover": False, "refine": False}

    def _make_cfg(tk: str) -> dict[str, Any]:
        return {
            "tier": tk,
            "asc_key": "inv_base",
            "ascendancy": "Invoker",
            "asc_nodes": ["100"],
            "asc_overrides": {"use_ee": False, "use_grace": True, "use_unbound": True},
            "use_grace": True,
            "use_ee": False,
            "use_unbound": True,
            "use_protect": False,
            "use_meditate": False,
            "use_sunder": False,
            "amulet_mode": "amber" if tk == "early" else "hinekora",
            "use_solar": False,
            "anoint": "Test Anoint",
            "karui": "kaom",
            "weapon_base": "Glass Shank",
            "weapon_style": "triple_ele",
            "buff": "none",
            "gear_suffix_profile": "balanced",
            "rune_profile": "default",
            "sup": "default",
            "herald_mode": "ice",
            "ee_prof": "ee_default_5link",
        }

    def _make_res(tk: str, nodes: list[str], score: float = 100.0) -> dict[str, Any]:
        return {
            "tier": tk,
            "nodes": list(nodes),
            "asc_nodes": ["100"],
            "ascendancy": "Invoker",
            "ascendancy_key": "inv_base",
            "asc_overrides": {"use_ee": False, "use_grace": True, "use_unbound": True},
            "score": score,
            "supports": "default",
            "supports_list": ["Efficiency II"],
            "utility_supports": {},
            "offense": {"sustained_boss_dps": 1000.0},
            "clearing": {"clear_dps": 2000.0},
            "defenses": {"pool": 5000.0, "phys_mh_static": 6000.0, "ele_mh_pinnacle_pen": 12000.0, "chaos_mh": 4000.0},
            "sustain": {"sustain_ok": True},
            "jewels": 0,
            "karui_lesson": "kaom",
        }

    monkeypatch.setattr(v7sim, "validate_support_profile_gems", list)
    monkeypatch.setattr(ta, "audit_tree_zero_value", lambda _p: SimpleNamespace(passed=True, unexplained_zero_nodes=[]))
    monkeypatch.setattr(inv_opt, "get_monk_ascendancies", lambda include_all_monk=True: [asc_stub])
    monkeypatch.setattr(sv, "get_all_special_variants", dict)
    monkeypatch.setattr(v7sim, "deserialize_jewel", lambda j: j)
    monkeypatch.setattr(val, "validate_campaign_jewel_socket_legality", lambda *_a, **_kw: [])
    monkeypatch.setattr(val, "validate_jewel_loadout_publication", lambda *_a, **_kw: [])
    monkeypatch.setattr(inv_opt, "passes_hard_acceptance", lambda *_a, **_kw: True)
    monkeypatch.setattr(inv_opt, "passes_endgame_acceptance", lambda *_a, **_kw: True)
    monkeypatch.setattr(inv_opt, "evaluate_stage_special_variants_evidence", lambda *_a, **_kw: {})
    monkeypatch.setattr(inv_opt, "evaluate_stage_ladder_support_benchmark", lambda *_a, **_kw: {"candidates": []})
    monkeypatch.setattr(inv_opt, "_reoptimize_finalist_sa_supports_and_suffixes", lambda *_a, **_kw: (None, None, {}))
    monkeypatch.setattr(inv_opt, "_grow_arch_seed_tree", lambda *_a, **_kw: [v10.START_ID])
    monkeypatch.setattr(inv_opt, "replay_campaign_clear", lambda s_i, *_a, **_kw: {"replayed_act": s_i})
    monkeypatch.setattr(
        inv_b, "plan_10stage_travel_maps_for_results", lambda _n: {i: {"1": "int"} for i in range(1, 11)}
    )
    monkeypatch.setattr(
        inv_opt,
        "_eval_endgame_record_on_tmap",
        lambda rec, tk, travel_map=None, detailed=True: _make_res(
            tk, list(rec["nodes"]), score=100.0 + tiers.index(tk)
        ),
    )

    def _fake_seeds(max_workers: int = 1) -> dict[str, dict[str, list[str]]]:
        counts["seeds"] += 1
        seed_keys = (
            "seed_0sock_or_ci",
            "seed_2sock_ele",
            "seed_3sock_ele",
            "seed_ee_dyn",
            "seed_phys_leech",
        )
        return {tk: {k: [v10.START_ID] for k in seed_keys} for tk in tiers}

    def _fake_pa(task: dict[str, Any]) -> list[dict[str, Any]]:
        cfg = _make_cfg(task["tier"])
        return [{**cfg, "ok": True, "score": 10.0, "seed_key": "seed_2sock_ele"}]

    def _fake_ref(task: dict[str, Any]) -> dict[str, Any]:
        return {
            "tier": task["tier"],
            "tag": task["tag"],
            "is_ci": bool(task.get("is_ci")),
            "cfg": dict(task["cfg"]),
            "seed_nodes": list(task["nodes"]),
            "nodes": list(task["nodes"]),
            "ok": True,
            "score": 20.0,
        }

    def _fake_pb(task: dict[str, Any]) -> dict[str, Any]:
        return {
            "tier": task["tier"],
            "tag": task["tag"],
            "is_ci": bool(task.get("is_ci")),
            "cfg": dict(task["cfg"]),
            "nodes": [v10.START_ID],
            "untrimmed_nodes": [v10.START_ID],
            "n_sockets": 0,
            "ok": True,
            "score": 50.0,
            "res": _make_res(task["tier"], [v10.START_ID], 50.0),
        }

    def _fake_pc(task: dict[str, Any]) -> dict[str, Any]:
        return {
            "tier": task["tier"],
            "tag": task["tag"],
            "is_ci": bool(task.get("is_ci")),
            "cfg": dict(task["cfg"]),
            "nodes": list(task["nodes"]),
            "untrimmed_nodes": list(task["nodes"]),
            "disconnected_nodes": [],
            "jewel_loadout": [],
            "n_sockets": 0,
            "total_price_div": 0.0,
            "score": 100.0 + tiers.index(task["tier"]),
            "res": _make_res(task["tier"], list(task["nodes"]), 100.0 + tiers.index(task["tier"])),
        }

    def _fake_camp(*_a: Any, **_kw: Any) -> dict[str, Any]:
        counts["camp"] += 1
        return {
            "campaign_nodes": {str(i): [v10.START_ID] for i in range(1, 7)},
            "campaign_jewels": {str(i): [] for i in range(1, 7)},
            "campaign_stage_meta": {str(i): {"asc_nodes": ["100"]} for i in range(1, 7)},
            "campaign_evidence": {f"act_{i}": {"winner": {}} for i in range(1, 7)},
        }

    def _fake_links(nested: dict[str, Any], workers: int = 1) -> None:
        counts["links"] += 1
        # Mutate search_evidence in place to verify resumed checkpoint keeps camp_evidence identity.
        nested["search_evidence"]["links_checked"] = True

    def _fake_recover(nested: dict[str, Any], tier: str, workers: int = 1) -> None:
        counts["recover"] += 1
        if fail_at["recover"]:
            raise ValueError("injected recovery failure")
        nested[tier]["recovered"] = True

    def _fake_refine(nested: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        counts["refine"] += 1
        if fail_at["refine"]:
            raise RuntimeError("injected refine failure")
        out = copy.deepcopy(nested)
        out["refined_marker"] = True
        out["campaign_nodes"] = {str(i): [v10.START_ID, f"ref_{i}"] for i in range(1, 7)}
        out["campaign_jewels"] = {str(i): [{"socket": f"sock_{i}", "refined": True}] for i in range(1, 7)}
        return out

    monkeypatch.setattr(inv_opt, "_build_diverse_arch_seeds", _fake_seeds)
    monkeypatch.setattr(inv_opt, "_worker_phase_a_pack", _fake_pa)
    monkeypatch.setattr(inv_opt, "_worker_refine_config_pack", _fake_ref)
    monkeypatch.setattr(inv_opt, "_worker_opt_tree_pack", _fake_pb)
    monkeypatch.setattr(inv_opt, "_worker_jewels_pack", _fake_pc)
    monkeypatch.setattr(inv_opt, "optimize_campaign_stages", _fake_camp)
    monkeypatch.setattr(inv_ps, "search_campaign_links", _fake_links)
    monkeypatch.setattr(inv_ps, "recover_clear", _fake_recover)
    monkeypatch.setattr(inv_opt, "refine_pack_for_whole_build_budgets", _fake_refine)

    # 1. Uninterrupted run.
    expected = inv_opt.optimize_full_v10_pack(max_workers=1)
    assert expected["nested"]["search_evidence"]["links_checked"] is True
    assert expected["nested"]["refined_marker"] is True
    assert expected["campaign_nodes"] == expected["nested"]["campaign_nodes"]
    assert expected["campaign_jewels"] == expected["nested"]["campaign_jewels"]
    assert expected["campaign_nodes"]["1"] == [v10.START_ID, "ref_1"]
    assert expected["campaign_jewels"]["1"] == [{"socket": "sock_1", "refined": True}]
    assert "phaseB_tree" in expected["search_stats"]
    assert "phaseC_jewels" in expected["search_stats"]
    assert expected["search_stats"]["phaseC_jewels"]["pruned_exact_dedup"] >= 1

    # 2. Interrupt during recover_clear -> resume from phaseD_pre_recovery.
    ck_pre_dir = tmp_path / "ck_pre"
    for k in counts:
        counts[k] = 0
    fail_at["recover"] = True
    with pytest.raises(ValueError, match="pre-recovery checkpoint saved"):
        inv_opt.optimize_full_v10_pack(max_workers=1, checkpoint_dir=ck_pre_dir)
    assert (ck_pre_dir / "phaseD_pre_recovery.json").is_file()
    assert counts["seeds"] == 1 and counts["camp"] == 1

    for k in counts:
        counts[k] = 0
    fail_at["recover"] = False
    res_pre = inv_opt.optimize_full_v10_pack(max_workers=1, checkpoint_dir=ck_pre_dir)
    assert counts["seeds"] == 0 and counts["camp"] == 0
    assert counts["links"] == 1 and counts["recover"] == 4 and counts["refine"] == 1
    assert res_pre == expected

    # 3. Interrupt during refine_pack_for_whole_build_budgets -> resume from phaseD_post_recovery.
    ck_post_dir = tmp_path / "ck_post"
    for k in counts:
        counts[k] = 0
    fail_at["refine"] = True
    with pytest.raises(RuntimeError, match="injected refine failure"):
        inv_opt.optimize_full_v10_pack(max_workers=1, checkpoint_dir=ck_post_dir)
    assert (ck_post_dir / "phaseD_post_recovery.json").is_file()

    for k in counts:
        counts[k] = 0
    fail_at["refine"] = False
    res_post = inv_opt.optimize_full_v10_pack(max_workers=1, checkpoint_dir=ck_post_dir)
    assert counts["seeds"] == 0 and counts["camp"] == 0 and counts["links"] == 0 and counts["recover"] == 0
    assert counts["refine"] == 1
    assert res_post == expected

    # 4. Corrupt phaseD_post_recovery -> falls back to phaseD_pre_recovery with warning.
    (ck_post_dir / "phaseD_post_recovery.json").write_text("{corrupt", encoding="utf-8")
    for k in counts:
        counts[k] = 0
    with caplog.at_level(logging.WARNING, logger="sebbuild_poe2.search.metrics"):
        res_fb = inv_opt.optimize_full_v10_pack(max_workers=1, checkpoint_dir=ck_post_dir)
    assert counts["seeds"] == 0 and counts["camp"] == 0 and counts["links"] == 1 and counts["refine"] == 1
    assert res_fb == expected
    assert any("malformed" in rec.message.lower() for rec in caplog.records)

    # 5. Remove Phase D checkpoints and verify Phase B/C checkpoint resume still restores search_stats.
    (ck_post_dir / "phaseD_post_recovery.json").unlink()
    (ck_post_dir / "phaseD_pre_recovery.json").unlink()
    for k in counts:
        counts[k] = 0
    res_bc = inv_opt.optimize_full_v10_pack(max_workers=1, checkpoint_dir=ck_post_dir)
    assert counts["seeds"] == 0 and counts["camp"] == 1
    assert res_bc["search_stats"] == expected["search_stats"]
    assert res_bc == expected


def test_finalize_campaign_paths_memoization_prefetch_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    """_finalize_and_select_campaign_paths yields identical results with pool=None vs pooled prefetch and deduplicates calls."""
    from sebbuild_poe2.invoker import optimizer as inv_opt
    from sebbuild_poe2.invoker import sim as v7sim

    saved = json.loads((P.REPO_ROOT / "data" / "results" / "invoker_results.json").read_text(encoding="utf-8"))
    nested = saved["v8_2_nested"]
    base_res = {
        "campaign_nodes": copy.deepcopy(nested["campaign_nodes"]),
        "campaign_jewels": copy.deepcopy(nested["campaign_jewels"]),
        "campaign_stage_meta": copy.deepcopy(nested["campaign_stage_meta"]),
        "campaign_evidence": {},
    }
    early_set = set(nested["early"]["jewel_base_nodes"])
    early_asc = set(nested["early"].get("asc_nodes") or ())

    call_log: list[tuple[int, tuple[str, ...]]] = []

    def _fake_eval(st_i: int, nodes_i: list[str], **kw: Any) -> dict[str, Any]:
        call_log.append((st_i, tuple(nodes_i)))
        sa_s = list(kw.get("sa_supports") or ())
        bon_s = list(kw.get("bon_supports") or ())
        sc = 50.0 + st_i * 10.0 + 0.01 * len(sa_s) + 0.005 * len(bon_s) + (len(nodes_i) % 7) * 0.001
        row = copy.deepcopy(nested["campaign_stage_meta"][str(st_i)])
        row.update(
            {
                "score": sc,
                "boss_dps": sc * 10.0,
                "clear_dps": sc * 12.0,
                "sustain_ok": True,
                "clear_sustain_ok": True,
                "sa_supports": sa_s,
                "bon_supports": bon_s,
            }
        )
        return row

    monkeypatch.setattr(v7sim, "eval_campaign_stage_build", _fake_eval)
    monkeypatch.setattr(inv_opt, "_worker_eval_camp_stage_kw", lambda t: _fake_eval(t[0], t[1], **t[2]))

    # Duplicate the candidate path so memoization/prefetch cache hits are exercised across identical paths.
    cands = [("cand_a", copy.deepcopy(base_res)), ("cand_b", copy.deepcopy(base_res))]
    call_log.clear()
    out_seq = inv_opt._finalize_and_select_campaign_paths(
        copy.deepcopy(cands),
        copy.deepcopy(base_res),
        early_set_only=early_set,
        early_asc_set=early_asc,
        endgame_nested=nested,
        pool=None,
    )
    seq_calls = len(call_log)

    call_log.clear()
    ipool = _InlinePool()
    out_pool = inv_opt._finalize_and_select_campaign_paths(
        copy.deepcopy(cands),
        copy.deepcopy(base_res),
        early_set_only=early_set,
        early_asc_set=early_asc,
        endgame_nested=nested,
        pool=ipool,  # type: ignore[arg-type]
    )
    assert out_pool["campaign_nodes"] == out_seq["campaign_nodes"]
    assert out_pool["campaign_stage_meta"] == out_seq["campaign_stage_meta"]
    assert out_pool["campaign_evidence"] == out_seq["campaign_evidence"]
    assert seq_calls > 0
    assert ipool.map_calls > 0
