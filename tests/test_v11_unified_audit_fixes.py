"""Focused regression tests for v11 unified engine 10-worker audit fixes.

Covers:
  1. Gear/jewel lookups (`inc_cold`, `inc_ele`, `inc_dagger`, `pen_cold`, etc.) change hit damage
     in `_build_skill_hit_template` / `evaluate_skill_hit`.
  2. `shock_m` has a smooth, non-quantized gradient for tiny changes in lightning hit damage.
  3. `zero_margin` penalty is `0.15` (not `0.40`), and magnitude-proportional violation penalty
     strictly prefers a 1-attr shortfall over a 50-attr shortfall while keeping legal > illegal.
  4. `_enforce_clean_hygiene` checks actual socket count of `cur - comp` (never hardcoded `999`).
  5. `_optimize_secondary_skill_supports` passes `other_skills_supports` to `datamined_legal_supports`
     to prevent cross-skill Limit-1 Lineage duplicates.
  6. `inc_dmg_recent_crit_8s` uses expected crit-in-8s uptime instead of unconditional 100%.
  7. `life_rec_mult` propagates `inc_life_recovery_rate` into flask recovery rates.
  8. Shield base block * `(1 + inc_block / 100)` + flat `block_pct` propagates into `_estimate_pob2_total_ehp`.
  9. `audit.py` exempts `Kalandra's Touch` (`base_name="Ring"`) even if `bdef is None`, and enforces
     `rp.validate_named_unique` / `rp.validate_unique_rolls` on equipped Unique items.
"""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt


def _make_monk_late_state() -> sim.BuildState:
    spec = specs.MONK_DAGGER_SPEC
    stage = spec.stage("Late")
    st, graph, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    root = spec.tree_root
    nbs = list(graph.adj[root])
    st = copy.copy(st)
    st.shared_nodes = (nbs[0],)
    st.items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=True,
        weapon_style="tri_ele_crit",
        ci_es_mode=False,
    )
    st.skills = (
        sim.EquippedSkill(
            "Shadow Assault", ("Close Combat II", "Rapid Attacks II"), 16, 20, frozenset({1, 2}), "boss", True
        ),
        sim.EquippedSkill("Blade of Night", ("Elemental Armament II",), 16, 20, frozenset({1, 2}), "clear", True),
        sim.EquippedSkill("Herald of Ice", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Wind Dancer", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    return st


def test_gear_inc_cold_ele_dagger_pen_cold_affect_hit_template() -> None:
    st = _make_monk_late_state()
    base_stats = sim.resolve_character_stats(st, 1)
    eq = st.skills[0]
    monster = mech.monster_stats(82, "pinnacle")

    base_hit = sim.evaluate_skill_hit(base_stats, eq, monster, context="boss")
    assert base_hit.post_cold > 0.0
    assert base_hit.total_post_mit > 0.0

    for stat_key, val in (("inc_cold", 60.0), ("inc_ele", 60.0), ("inc_dagger", 60.0), ("pen_cold", 25.0)):
        mod_gs = {**base_stats.gear_stats, stat_key: base_stats.gear_stats.get(stat_key, 0.0) + val}
        mod_stats = replace(base_stats, gear_stats=mod_gs)
        mod_hit = sim.evaluate_skill_hit(mod_stats, eq, monster, context="boss")
        assert mod_hit.total_post_mit > base_hit.total_post_mit, f"gear {stat_key} had no effect on hit damage"
        if stat_key in ("inc_cold", "pen_cold"):
            assert mod_hit.post_cold > base_hit.post_cold, f"gear {stat_key} had no effect on cold hit damage"


def test_shock_m_smooth_non_quantized_gradient() -> None:
    st = _make_monk_late_state()
    base_stats = sim.resolve_character_stats(st, 1)
    # Use equal fire+lightning total so non-shock direct DPS is identical; tiny lightning shift keeps
    # 0.20 * shk_p < 0.0005 (where `round(1.0 + 0.20 * shk_p, 3)` used to collapse everything to 1.000!).
    clean_ts = {
        k: v
        for k, v in base_stats.tree_stats.items()
        if k not in ("inc_fire", "inc_light", "pen_fire", "pen_light", "extra_fire", "extra_light")
    }
    clean_gs = {
        k: v
        for k, v in base_stats.gear_stats.items()
        if k not in ("inc_fire", "inc_light", "pen_fire", "pen_light", "extra_fire", "extra_light")
    }

    def _run_with_split(fire_v: float, light_v: float) -> sim.TimelineReport:
        ld_v = replace(
            base_stats.loadout,
            weapon_phys_min=0.0,
            weapon_phys_max=0.0,
            weapon_cold_min=0.0,
            weapon_cold_max=0.0,
            weapon_fire_min=fire_v,
            weapon_fire_max=fire_v,
            weapon_light_min=light_v,
            weapon_light_max=light_v,
            weapon_chaos_min=0.0,
            weapon_chaos_max=0.0,
            glob_phys=(0.0, 0.0),
            glob_cold=(0.0, 0.0),
            glob_fire=(0.0, 0.0),
            glob_light=(0.0, 0.0),
            glob_chaos=(0.0, 0.0),
        )
        st_clean = copy.copy(st)
        st_clean.skills = (replace(st.skills[0], supports=()),)
        s_v = replace(base_stats, loadout=ld_v, tree_stats=clean_ts, gear_stats=clean_gs)
        rep, _ = sim.simulate_timeline(st_clean, s_v, context="boss")
        return rep

    r_a = _run_with_split(70.0, 30.0)
    r_b = _run_with_split(69.0, 31.0)
    assert 0.0 < r_a.shock_uptime < r_b.shock_uptime < 0.0025
    # Both have 0.20 * shk_p < 0.0005 (would both round to 1.000 under `round(..., 3)`),
    # yet smooth shock_m gives strictly higher direct DPS on r_b!
    assert r_b.direct_dps > r_a.direct_dps


def test_zero_margin_weight_and_smooth_attr_deficit_gradient() -> None:
    # Act 1 has zero EHP nudge (`act_num < 2`), and INT does not affect non-ES DPS once mana is sustainable,
    # so varying INT around a real INT requirement isolates the exact zero_margin & deficit penalties!
    spec = specs.MONK_DAGGER_SPEC
    stg = spec.stage("Act 1")
    st_c, graph, _, _ = opt._make_seed_state(spec, stg, None, opt.OptimizerConfig.fast())
    st_c = copy.copy(st_c)
    st_c.shared_nodes = (next(iter(graph.adj[spec.tree_root])),)
    st_c.skills = (sim.EquippedSkill("Blade of Night", (), 3, 0, frozenset({1, 2}), "boss", True),)

    r_base = sim.evaluate_build_state(st_c, extra_tree_stats={"str": 100.0, "dex": 100.0, "int": 100.0})
    assert r_base.legal
    req_int = max(r_base.ws1_stats.loadout.req_int, r_base.ws2_stats.loadout.req_int)
    # Ensure a real non-zero INT requirement (pick an Act 1 ES body armour if needed)
    if req_int <= 0:
        es_base = cat.legal_armour_bases("BodyArmour1", "es", 15)[0]
        st_c.items = {
            **st_c.items,
            "BodyArmour1": opt._build_stage_rare_item("BodyArmour1", es_base.base_name, stg, "es"),
        }
        r_base = sim.evaluate_build_state(st_c, extra_tree_stats={"str": 100.0, "dex": 100.0, "int": 100.0})
        req_int = max(r_base.ws1_stats.loadout.req_int, r_base.ws2_stats.loadout.req_int)
    assert req_int >= 5
    base_int = sim.resolve_character_stats(st_c, 1).intelligence

    def _eval_at_int(target_int: int) -> sim.SimResult:
        return sim.evaluate_build_state(
            st_c,
            extra_tree_stats={"str": 100.0, "dex": 100.0, "int": float(target_int - base_int)},
        )

    # Clear margin (+5), zero margin (== req_int), 1-attr shortfall, 15-attr shortfall
    r_margin = _eval_at_int(req_int + 5)
    r_zero = _eval_at_int(req_int)
    r_def1 = _eval_at_int(req_int - 1)
    r_def15 = _eval_at_int(max(1, req_int - 15))

    # Zero-margin penalty is 0.15 per zero-margin attr across WS1 & WS2 (= 0.30 when both WS1/WS2 have 0 INT margin)
    assert r_margin.legal and r_zero.legal
    diff_zm = r_margin.objective - r_zero.objective
    assert diff_zm == pytest.approx(0.30, abs=1e-4)

    # Legal strictly beats illegal, and 1-attr shortfall strictly beats larger shortfall!
    assert not r_def1.legal and not r_def15.legal
    assert r_zero.objective > r_def1.objective + 1.5
    assert r_def1.objective > r_def15.objective + 0.02


def test_enforce_clean_hygiene_uses_real_socket_count_not_999(monkeypatch: pytest.MonkeyPatch) -> None:
    """Attribute bridge contraction must allow a shorter path through a Jewel Socket when max_sockets=1."""

    class _FakeGraph:
        def __init__(self) -> None:
            # root("0") -> "1"(notable) -> "2"(attr) -> "3"(attr) -> "4"(notable) -> "6"(dead-end attr leaf)
            # Shorter path between "1" and "4": "1" -> "5"(JewelSocket) -> "4" (length 1 < 2!)
            self.adj = {
                "0": ["1"],
                "1": ["0", "2", "5"],
                "2": ["1", "3"],
                "3": ["2", "4"],
                "4": ["3", "5", "6"],
                "5": ["1", "4"],
                "6": ["4"],
            }
            self.eff_nodes = {
                "0": {"name": "Start"},
                "1": {"name": "Notable A", "isNotable": True, "stats": ["+10 to Maximum Life"]},
                "2": {"name": "Attribute", "isAttribute": True, "stats": ["+5 to Dexterity"]},
                "3": {"name": "Attribute", "isAttribute": True, "stats": ["+5 to Dexterity"]},
                "4": {"name": "Notable B", "isNotable": True, "stats": ["+10 to Maximum Life"]},
                "5": {"name": "Jewel Socket", "isJewelSocket": True, "stats": []},
                "6": {"name": "Attribute", "isAttribute": True, "stats": ["+5 to Dexterity"]},
            }

    g = _FakeGraph()
    weights = {"1": 1.0, "2": 0.0, "3": 0.0, "4": 1.0, "5": 0.5, "6": 0.0}
    # Bypass `ets.repair_tree_hygiene` so `_enforce_clean_hygiene` peels dead-end "6" and enters the contraction loop.
    monkeypatch.setattr(opt.ets, "repair_tree_hygiene", lambda *a, **kw: None)

    # With max_sockets=1 and 0 sockets in (cur - comp), contraction through "5" MUST be allowed!
    # Previously `_sock_ok(nb, 999)` evaluated `999 < 1` -> False and refused to contract.
    res_allow = opt._enforce_clean_hygiene(
        ["1", "2", "3", "4", "6"],
        g,  # type: ignore[arg-type]
        "0",
        budget=4,
        weights=weights,
        required_nodes=("1", "4"),
        max_sockets=1,
    )
    assert set(res_allow) == {"1", "4", "5"}

    # With max_sockets=0 (e.g. Act 1), jewel socket "5" MUST stay forbidden!
    res_block = opt._enforce_clean_hygiene(
        ["1", "2", "3", "4", "6"],
        g,  # type: ignore[arg-type]
        "0",
        budget=4,
        weights=weights,
        required_nodes=("1", "4"),
        max_sockets=0,
    )
    assert "5" not in res_block


def test_optimize_secondary_skill_supports_passes_other_skills_supports(monkeypatch: pytest.MonkeyPatch) -> None:
    st = _make_monk_late_state()
    # Equip a Limit-1 Lineage support on primary skill 0 and ensure secondary skill optimization
    # passes `other_skills_supports` containing primary skill 0's supports.
    st = copy.copy(st)
    st.skills = (
        replace(st.skills[0], supports=("Close Combat II", "Atalui's Bloodletting")),
        *st.skills[1:],
    )

    seen_other_sups: list[tuple[str, list[tuple[str, ...]]]] = []
    orig_fn = sks.datamined_legal_supports

    def _spy_legal_supports(skill_name: str, *args, **kwargs):
        seen_other_sups.append((skill_name, list(kwargs.get("other_skills_supports") or ())))
        return orig_fn(skill_name, *args, **kwargs)

    monkeypatch.setattr(sks, "datamined_legal_supports", _spy_legal_supports)
    out_st, _ = opt._optimize_secondary_skill_supports(st, opt.OptimizerConfig.fast())

    assert seen_other_sups, "Expected datamined_legal_supports to be called for secondary skills"
    for sk_name, others in seen_other_sups:
        assert any("Atalui's Bloodletting" in sups for sups in others), (
            f"Secondary skill {sk_name!r} did not receive primary skill's supports in other_skills_supports"
        )
    for eq in out_st.skills[1:]:
        assert "Atalui's Bloodletting" not in eq.supports


def test_inc_dmg_recent_crit_8s_uses_expected_uptime() -> None:
    st = _make_monk_late_state()
    base_stats = sim.resolve_character_stats(st, 1)
    eq = st.skills[0]
    monster = mech.monster_stats(82, "pinnacle")

    # Slow weapon with low 5% base crit: expected crit-in-8s uptime must be strictly between 0 and 1!
    slow_ld = replace(base_stats.loadout, weapon_aps=0.5, weapon_crit=5.0, is_dual_wield=False)
    s_no_node = replace(
        base_stats,
        loadout=slow_ld,
        tree_stats={**base_stats.tree_stats, "crit_chance_inc": 0.0, "inc_dmg_recent_crit_8s": 0.0},
        gear_stats={**base_stats.gear_stats, "crit_chance_inc": 0.0},
    )
    s_with_node = replace(
        s_no_node,
        tree_stats={**s_no_node.tree_stats, "inc_dmg_recent_crit_8s": 100.0},
    )
    s_full_inc = replace(
        s_no_node,
        tree_stats={
            **s_no_node.tree_stats,
            "inc_generic_dmg": s_no_node.tree_stats.get("inc_generic_dmg", 0.0) + 100.0,
        },
    )
    s_rt = replace(s_with_node, resolute_technique=True)

    h0 = sim.evaluate_skill_hit(s_no_node, eq, monster, context="boss")
    h_node = sim.evaluate_skill_hit(s_with_node, eq, monster, context="boss")
    h_full = sim.evaluate_skill_hit(s_full_inc, eq, monster, context="boss")
    h_rt = sim.evaluate_skill_hit(s_rt, eq, monster, context="boss")

    assert h0.total_post_mit < h_node.total_post_mit < h_full.total_post_mit
    assert h_rt.total_post_mit < h_node.total_post_mit


def test_life_rec_mult_and_shield_block_propagation() -> None:
    st = _make_monk_late_state()
    base_stats = sim.resolve_character_stats(st, 1)
    assert base_stats.life_flask_rate_clear_s > 0.0

    boosted_stats = sim.resolve_character_stats(st, 1, extra_tree_stats={"inc_life_recovery_rate": 50.0})
    assert boosted_stats.life_flask_rate_clear_s == pytest.approx(base_stats.life_flask_rate_clear_s * 1.5, rel=1e-4)

    # Shield base block * (1 + inc_block / 100) + flat block_pct must raise PoB2 TotalEHP estimate!
    dsum = sim._compute_defense_for_ws(st, base_stats)
    no_blk_stats = replace(
        base_stats,
        loadout=replace(base_stats.loadout, shield_block=0.0),
        tree_stats={**base_stats.tree_stats, "inc_block": 0.0, "block_pct": 0.0},
        gear_stats={**base_stats.gear_stats, "inc_block": 0.0, "block_pct": 0.0},
    )
    shield_stats = replace(
        no_blk_stats,
        loadout=replace(no_blk_stats.loadout, shield_block=26.0),
        tree_stats={**no_blk_stats.tree_stats, "inc_block": 50.0},
    )
    ehp_no_blk = sim._estimate_pob2_total_ehp(dsum, no_blk_stats, is_campaign=False)
    ehp_shield = sim._estimate_pob2_total_ehp(dsum, shield_stats, is_campaign=False)
    # 26% * 1.5 = 39% block -> 1 / (1 - 0.39) = ~1.639x EHP boost
    assert ehp_shield == pytest.approx(ehp_no_blk / (1.0 - 0.39), rel=1e-3)


def test_audit_kalandras_touch_exempt_when_bdef_none_and_unique_roll_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    st = _make_monk_late_state()
    kt = im.make_kalandras_touch(slot="Ring2")
    # Build an illegally maxed Cloak of Flame (50/50/50 all-max on Late, exceeding 0.70 cap)
    bad_cof = im.LiteralItem(
        slot="BodyArmour1",
        rarity="Unique",
        name="Cloak of Flame",
        base_name="Silk Robe",
        ilvl=22,
        quality=20,
        unique_lines=[
            "+50 to maximum Energy Shield",
            "+50% to Fire Resistance",
            "50% reduced Ignite Duration on you",
            "50% of Physical Damage taken as Fire Damage",
        ],
        req_lv=22,
    )
    cat.finalize_unified_item(bad_cof, req_lv_override=22)

    st_test = copy.copy(st)
    st_test.items = {**st.items, "Ring2": kt, "BodyArmour1": bad_cof}
    fresh_sim = sim.evaluate_build_state(st_test)
    sr = opt.UnifiedStageResult(st_test.stage.stage_num, st_test.stage.name, st_test, fresh_sim)

    orig_get_base = cat.get_base_def

    def _missing_ring_base(name: str):
        if name == "Ring":
            raise KeyError("Ring")
        return orig_get_base(name)

    monkeypatch.setattr(cat, "get_base_def", _missing_ring_base)

    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(sr, fresh_sim, findings)

    assert not any(f.code == "BASE_ITEM_CORRUPTION" and "Kalandra's Touch" in f.message for f in findings)
    assert any(f.code == "ROLL_POLICY_UNIQUE" and "Cloak of Flame" in f.message for f in findings)
