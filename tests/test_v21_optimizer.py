"""Unit tests for Wave 21 Batch 2 Worker 2 optimizer upgrades."""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import Any, Self

import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim, specs


def _make_seed(spec: specs.BuildSpec, stage_name: str) -> tuple[sim.BuildState, Any, Any, str]:
    stage = spec.stage(stage_name)
    cfg = opt.OptimizerConfig.fast()
    return opt._make_seed_state(spec, stage, None, cfg)


def test_weight_bugs_fixed_inc_chaos_mana_on_kill_probes_and_ele_to_chaos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Wave 21 fixes: no fake inc_chaos, normalized flat mana_on_kill, extra_*_all probes, ele_to_chaos_100."""
    probe_keys = {k for k, _ in opt._STAT_PROBE_DELTAS}
    required_probes = {
        "extra_phys_all",
        "extra_fire_all",
        "extra_cold_all",
        "extra_light_all",
        "extra_chaos_all",
        "ele_pen_all",
        "inc_attack_dmg_vs_rare_unique",
    }
    assert required_probes.issubset(probe_keys)

    spec = specs.MAA_SWORD_SPEC
    st, _g, _ns, _arch = _make_seed(spec, "Chase")
    base_res = sim.evaluate_build_state(st)
    # Strip Original Sin if present so we test pure Phys MAA cleanly.
    st = copy.copy(st)
    st.items = {k: v for k, v in st.items.items() if v.name != "Original Sin"}
    r_base = replace(
        base_res,
        ws1_stats=replace(base_res.ws1_stats, max_mana=1000.0, ele_to_chaos_100=False),
        ws2_stats=replace(base_res.ws2_stats, max_mana=1000.0, ele_to_chaos_100=False),
    )

    def _fake_eval(
        _s: sim.BuildState,
        extra_tree_stats: dict[str, float] | None = None,
        relax_attrs: bool = False,
    ) -> sim.SimResult:
        if extra_tree_stats:
            if "inc_phys" in extra_tree_stats:
                return replace(r_base, objective=r_base.objective + 0.50)
            if "extra_phys_all" in extra_tree_stats:
                return replace(r_base, objective=r_base.objective + 0.30)
            if "extra_chaos_all" in extra_tree_stats:
                return replace(r_base, objective=r_base.objective + 0.15)
            if "ele_pen_all" in extra_tree_stats:
                return replace(r_base, objective=r_base.objective + 0.15)
            if "inc_attack_dmg_vs_rare_unique" in extra_tree_stats:
                return replace(r_base, objective=r_base.objective + 0.25)
            if "mana_on_kill_pct" in extra_tree_stats:
                return replace(r_base, objective=r_base.objective + 0.20)
            if "inc_chaos" in extra_tree_stats:
                return r_base
        return r_base

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    sw, _sh = opt._compute_gear_stat_weights_and_shadows(st, r_base, st.stage)

    # Pure Phys MAA must NOT invent fake chaos damage weight from w_dmg * 0.5.
    assert sw["inc_chaos"] == 0.0
    assert sw["inc_phys"] > 0.0
    # Flat mana_on_kill must be normalized by max_mana (100 / 1000 = 0.10x of pct weight).
    assert sw["mana_on_kill_pct"] > 0.0
    assert sw["mana_on_kill"] == pytest.approx(sw["mana_on_kill_pct"] * 0.10, rel=1e-6)
    # New extra_*_all, ele_pen_all, rare/unique weights must project.
    assert sw["extra_phys_all"] == pytest.approx(0.02, rel=1e-6)
    assert sw["extra_phys"] == pytest.approx(0.02, rel=1e-6)
    assert sw["extra_chaos_all"] == pytest.approx(0.01, rel=1e-6)
    assert sw["ele_pen_all"] == pytest.approx(0.01, rel=1e-6)
    assert sw["inc_attack_dmg_vs_rare_unique"] == pytest.approx(0.01, rel=1e-6)
    # crit_mult_eff populated inside [1.0, 5.0].
    assert 1.0 <= sw["crit_mult_eff"] <= 5.0
    # Without ele_to_chaos_100, flag is not forced on.
    assert sw.get("ele_to_chaos_100", 0.0) == 0.0

    # With ele_to_chaos_100 on WS2, optimizer must pass ele_to_chaos_100=1.0 into stat_weights.
    r_e2c = replace(r_base, ws2_stats=replace(r_base.ws2_stats, ele_to_chaos_100=True))
    sw_e2c, _sh_e2c = opt._compute_gear_stat_weights_and_shadows(st, r_e2c, st.stage)
    assert sw_e2c["ele_to_chaos_100"] == 1.0


def test_jewel_budget_chase_4_mods_and_unique_jewel_candidates() -> None:
    """Chase unlocks 4-mod rare jewels, Grand Spectrum, The Adorned, Flesh Crucible, and expanded ATD pairs."""
    spec = specs.CHAYULA_DAGGER_SPEC
    assert opt._jewel_budget_for_stage(spec.stage("Mid"))[0] == 3
    assert opt._jewel_budget_for_stage(spec.stage("Late"))[0] == 3
    assert opt._jewel_budget_for_stage(spec.stage("Chase"))[0] == 4
    assert opt._jewel_budget_for_stage(spec.stage("Chase"), placeholder=True)[0] == 3

    st, _g, _ns, _arch = _make_seed(spec, "Chase")
    geom = je.get_default_geometry()
    alloc = {str(n) for n in (*st.shared_nodes, *st.ws1_nodes, *st.ws2_nodes, *st.ws3_nodes)}
    normal_sockets = geom.regular_jewel_sockets - je.ALL_SINISTER_JEWEL_SOCKET_IDS
    sockets = sorted(alloc & normal_sockets)
    if sockets:
        sid = sockets[0]
    else:
        sid = min(normal_sockets)
        st = copy.copy(st)
        st.shared_nodes = (*st.shared_nodes, sid)
        alloc.add(sid)

    cfg = opt.OptimizerConfig.full(max_workers=1)
    cands = opt._build_unique_jewel_candidates(st, sid, "chase", 0.75, set(), cfg)
    fams = {j.family for j in cands}

    assert "grand_spectrum" in fams
    gs_variants = {j.variant for j in cands if isinstance(j, je.GrandSpectrumJewel)}
    assert gs_variants == {"ruby", "emerald", "sapphire"}
    assert "the_adorned" in fams
    assert "flesh_crucible" in fams
    assert "megalomaniac" not in fams

    atd_pairs = {tuple(m.mod_key for m in j.mods) for j in cands if isinstance(j, je.AgainstTheDarknessJewel)}
    assert ("notable_extra_cold", "notable_extra_chaos") in atd_pairs
    assert ("notable_spirit", "notable_extra_cold") in atd_pairs

    dens = opt._socket_allocated_notable_density(sid, alloc, geom, radius_name="small")
    assert isinstance(dens, int) and dens >= 0


def test_herald_ws1_only_spirit_split_frees_ws2_for_berserk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full-mode Step B4 moves Herald to WS1-only to free WS2 Spirit for Berserk."""
    spec = specs.MAA_SWORD_SPEC
    st, _g, _ns, _arch = _make_seed(spec, "Chase")
    boss_eq = sim.EquippedSkill("Worldcutter", (), 20, 20, frozenset({2}), "boss", True)
    clear_eq = sim.EquippedSkill("Eviscerate", (), 20, 20, frozenset({1}), "clear", True)
    herald_eq = sim.EquippedSkill("Herald of Ash", (), 20, 20, frozenset({1, 2}), "herald", True)
    st = copy.copy(st)
    st.skills = (boss_eq, clear_eq, herald_eq)
    base_res = sim.evaluate_build_state(st)

    def _fake_eval(cand: sim.BuildState) -> sim.SimResult:
        sk_map = {e.name: e for e in cand.skills}
        h = sk_map.get("Herald of Ash")
        b = sk_map.get("Berserk")
        sp_ws1 = replace(
            base_res.spirit_ledger, is_legal=True, total_capacity=100.0, total_reserved=60.0, unreserved_spirit=40.0
        )
        sp_ws2 = replace(
            base_res.spirit_ws2, is_legal=True, total_capacity=100.0, total_reserved=60.0, unreserved_spirit=40.0
        )
        obj = 10.0
        if h is not None and 1 in h.weapon_sets:
            obj += 0.5
        if h is not None and 2 in h.weapon_sets:
            # 0% Boss DPS waste on WS2!
            sp_ws2 = replace(sp_ws2, total_reserved=60.0, unreserved_spirit=40.0)
        else:
            sp_ws2 = replace(sp_ws2, total_reserved=0.0, unreserved_spirit=100.0)
        if b is not None and 2 in b.weapon_sets:
            need = 60.0 if 2 not in (h.weapon_sets if h else set()) else 120.0
            sp_ws2 = replace(sp_ws2, total_reserved=need, unreserved_spirit=100.0 - need, is_legal=need <= 100.0)
            if need <= 100.0:
                obj += 2.0
        return replace(
            base_res,
            legal=(sp_ws1.is_legal and sp_ws2.is_legal),
            violations=([] if (sp_ws1.is_legal and sp_ws2.is_legal) else ["Spirit over-reserved"]),
            spirit_ledger=sp_ws1,
            spirit_ws2=sp_ws2,
            skill_slots_used=len(cand.skills),
            skill_slots_max=10,
            objective=obj,
        )

    monkeypatch.setattr(sim, "evaluate_build_state", _fake_eval)
    monkeypatch.setattr(opt, "_ForkBatch", _SyncForkBatch)
    monkeypatch.setattr(opt, "_whole_build_cost_within_budget", lambda *_a, **_kw: (True, 0.0, None))
    # Limit eligible skills to just Herald of Ash + Berserk so test runs instantaneously.
    eligible_small = [cat.load_skill_spec("Herald of Ash"), cat.load_skill_spec("Berserk")]
    monkeypatch.setattr(opt, "_eligible_stage_skills", lambda *_a, **_kw: eligible_small)

    out_st, out_res = opt._optimize_spirit_and_persistent_supports(st, opt.OptimizerConfig.full(max_workers=1))
    out_map = {e.name: e for e in out_st.skills}
    assert "Herald of Ash" in out_map
    assert "Berserk" in out_map
    assert out_map["Herald of Ash"].weapon_sets == frozenset({1})
    assert 2 in out_map["Berserk"].weapon_sets
    assert out_res.objective == pytest.approx(12.5)


class _SyncForkBatch:
    def __init__(self, fn: Any, max_workers: int = 1, **_kw: Any) -> None:
        self._fn = fn

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def close(self) -> None:
        return None

    def map(self, args_list: list[tuple[Any, ...]], **_kw: Any) -> list[Any]:
        return [self._fn(*a) for a in args_list]
