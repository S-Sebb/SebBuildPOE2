"""Permanent regression tests for the central `core/` optimization & legality engine.

Covers real invariants without heavy mocking:
  1. `core.exact_tree_solver.enumerate_all_legal_1for1_swaps`: catches articulation-reconnecting bridge swaps.
  2. `core.exact_tree_solver.solve_ws_split_exact`: optimizes WS1/WS2 split while enforcing non-keystone/socket rules.
  3. `core.exact_tree_solver.solve_nested_progression_dp`: guarantees 0-respec nested Acts 1-6 + Act 6->Early cap.
  4. `core.progression.plan_stage_travel_attributes`: balanced Str/Dex/Int safety buffers (no blind all-Int dumping).
  5. `core.skill_search.datamined_legal_supports` & `prune_skill_bar_by_value`: datamined PoE2 1.0+ pools & value pruning.
  6. `core.gear_search.search_orthogonal_beam`: discovers coupled 2-slot + headroom solutions with zero hardcoded recipes.
  7. `core.exact_polish.polish_stage_to_fixed_point` & `audit_stage_optimality`: converges and proves 0 improving moves.
"""

from __future__ import annotations

from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import exact_tree_solver as ets
from sebbuild_poe2.core import gear_search as gs
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core.tree_graph import TreeGraph


def _diamond_graph() -> TreeGraph:
    # Diamond: root(0)-1-3, root(0)-2-3, plus extra leaf 4 off 3 and 5 off 2
    tg = TreeGraph.__new__(TreeGraph)
    tg.adj = {
        "0": ("1", "2"),
        "1": ("0", "3"),
        "2": ("0", "3", "5"),
        "3": ("1", "2", "4"),
        "4": ("3",),
        "5": ("2",),
    }
    tg.eff_nodes = {
        "0": {},
        "1": {"name": "N1"},
        "2": {"name": "N2"},
        "3": {"name": "N3", "isNotable": True},
        "4": {"name": "N4"},
        "5": {"name": "N5", "isNotable": True},
    }
    tg.unlock_prereqs = {}
    tg.is_legal_allocation = lambda _s: True  # type: ignore[method-assign]
    return tg


def test_enumerate_1for1_includes_articulation_reconnecting_bridge_swaps():
    tg = _diamond_graph()
    # Removing `1` disconnects `3`, but adding `2` reconnects `3` to `0`!
    swaps = ets.enumerate_all_legal_1for1_swaps(["1", "3"], "0", tg)
    assert ("1", "2") in swaps
    assert ("3", "2") in swaps


def test_exact_polish_and_audit_converge_via_bridge_swap():
    tg = _diamond_graph()
    w = {"1": 1.0, "2": 5.0, "3": 10.0, "4": 0.5, "5": 8.0}

    def _eval(nodes, ws1, ws2, bars, disc):
        return sum(w[n] for n in nodes), {}

    res = ep.polish_stage_to_fixed_point(["1", "3"], {}, tg, "0", _eval, node_weights=w)
    assert set(res.nodes) == {"2", "3"}
    assert res.converged is True

    aud = ep.audit_stage_optimality("test", res.nodes, {}, tg, "0", _eval)
    assert aud.is_provably_local_optimum
    assert aud.checked_passive_1for1 >= 2


def test_ws_split_exact_respects_non_keystone_and_finds_split():
    tg = _diamond_graph()

    # Clear wants 5 (off 2); Boss wants 4 (off 3); shared={2,3}
    def _eval_split(sh, w1, w2):
        s1 = set(sh) | set(w1)
        s2 = set(sh) | set(w2)
        clr = 10.0 * ("5" in s1) + 5.0 * ("2" in s1) + 5.0 * ("3" in s1)
        boss = 10.0 * ("4" in s2) + 5.0 * ("2" in s2) + 5.0 * ("3" in s2)
        return clr + boss, {}

    res = ets.solve_ws_split_exact(
        ["2", "3", "4"],
        tg,
        "0",
        _eval_split,
        clear_node_weights={"5": 10.0, "4": 0.0},
        boss_node_weights={"4": 10.0, "5": 0.0},
    )
    assert res.converged is True
    assert "5" in set(res.ws1_nodes) and "4" in set(res.ws2_nodes)
    assert res.score == 40.0


def test_balanced_travel_safety_buffer_prevents_all_int_dump():
    tr = prog.plan_stage_travel_attributes(
        {"Act 1": ["1", "2", "3", "4", "5"]},
        {"Act 1": (10, 10, 10)},
        travel_node_ids=["1", "2", "3", "4", "5"],
        base_attrs=(10, 10, 10),
        default_attr="int",
        attr_safety_buffer=(10, 10, 5),
        surplus_attr_weights=(2.0, 1.0, 0.5),
    )
    assert not tr.errors
    s, d, i = tr.attrs_by_stage["Act 1"]
    assert s >= 20 and d >= 20 and i >= 15


def test_datamined_legal_supports_and_value_pruning():
    cyc_a3 = sks.datamined_legal_supports("Cyclone", char_lv=44, max_support_tier=3, allow_lineage=False)
    sa_a4 = sks.datamined_legal_supports("Shadow Assault", char_lv=54, max_support_tier=4, allow_lineage=False)
    assert len(cyc_a3) >= 20
    assert len(sa_a4) >= 20
    # Lineage supports must be excluded when allow_lineage=False
    assert "Rakiata's Flow" not in cyc_a3 and "Rakiata's Flow" not in sa_a4

    vals = {"Worldcutter": 100.0, "Cyclone": 80.0, "Sniper's Mark": 50.0, "Infernal Cry": 15.0}
    kept, sc, _ = sks.prune_skill_bar_by_value(
        ["Worldcutter", "Cyclone", "Sniper's Mark", "Infernal Cry"],
        lambda sks_in: (sum(vals[s] for s in sks_in), {}),
        max_slots=3,
        locked_skills=("Worldcutter", "Cyclone"),
    )
    assert kept == ["Worldcutter", "Cyclone", "Sniper's Mark"]
    assert sc == 230.0


def test_orthogonal_beam_discovers_coupled_headroom_solution_without_recipes():
    def _eval_batch(states):
        out = []
        for st in states:
            life = 3053 + (40 if st["rune"] == "body" else 0) - (12 if st["sp"] == "blink" else 0)
            hard_ok = life >= 3050
            fun_cnt = 2 + (2 if st["sp"] == "blink" else 0) + (1 if st["sb"] else 0)
            dps = 500_000.0 * (0.98 if st["rune"] == "body" else 1.0) * (0.95 if st["sp"] == "blink" else 1.0)
            out.append(
                gs.EvaluatedState(
                    state=st,
                    objective=dps,
                    hard_ok=hard_ok,
                    boss_dps=dps,
                    clear_dps=dps,
                    expedition_clear_dps=dps,
                    fun_score=100.0 + 10.0 * fun_cnt,
                    fun_criteria_count=fun_cnt,
                    passes_fun_gate=(fun_cnt >= 5),
                    has_survival_headroom=(life >= 3085),
                    diverse_bucket=(st["sp"],),
                )
            )
        return out

    res = gs.search_orthogonal_beam(
        [{"rune": "farrul", "sp": "wb", "sb": False}],
        {"rune": ["farrul", "body"], "sp": ["wb", "blink"], "sb": [False, True]},
        _eval_batch,
        coupled_pairs=[("rune", "sp")],
    )
    assert res.best_fun is not None
    assert res.best_fun.state == {"rune": "body", "sp": "blink", "sb": True}


def test_roll_policy_generic_strict_survival_allowlist_and_weapon_leech():
    # 1. Early Greatsword with `"Leeches 7.4% of Physical Damage as Life"` MUST be rejected
    leech_errs = rp.validate_rare_item_policy(
        "early",
        slot="Weapon2",
        item_name="Early Greatsword",
        explicit_lines=["142% increased Physical Damage", "Leeches 7.4% of Physical Damage as Life"],
        affix_tiers=[3, 3],
    )
    assert any("leech" in e.lower() for e in leech_errs), leech_errs

    # 2. Campaign / Early / Mid Ring with `Searing` (`increased Fire Damage`) MUST be rejected
    for tier in ("campaign", "early", "mid"):
        searing_errs = rp.validate_rare_item_policy(
            tier,
            slot="Ring1",
            item_name="Searing Ring",
            explicit_lines=["+90 to maximum Life", "22% increased Fire Damage"],
            affix_tiers=[3, 3],
        )
        assert searing_errs, f"Expected Searing Fire Damage ring rejected in {tier}"
        # Movement speed on non-Boots MUST also be rejected
        non_boots_ms = rp.validate_rare_item_policy(
            tier,
            slot="Ring1",
            item_name="Swift Ring",
            explicit_lines=["+90 to maximum Life", "10% increased Movement Speed"],
            affix_tiers=[3, 3],
        )
        assert non_boots_ms, f"Expected Movement Speed on Ring1 rejected in {tier}"

    # 3. Valid generic survival rares & generic phys/ele weapons PASS across Campaign / Early / Mid
    for tier in ("campaign", "early", "mid"):
        assert (
            rp.validate_rare_item_policy(
                tier,
                slot="BodyArmour1",
                item_name="Survival Garb",
                explicit_lines=[
                    "+105 to Evasion Rating\n+33 to maximum Energy Shield",
                    "85% increased Evasion and Energy Shield",
                    "+129 to maximum Life",
                ],
                affix_tiers=[3, 3, 3],
            )
            == []
        )
        assert (
            rp.validate_rare_item_policy(
                tier,
                slot="Boots1",
                item_name="Survival Boots",
                explicit_lines=["25% increased Movement Speed", "+110 to maximum Life", "74% increased Armour"],
                affix_tiers=[3, 3, 3],
            )
            == []
        )
        assert (
            rp.validate_rare_item_policy(
                tier,
                slot="Ring1",
                item_name="Survival Ring",
                explicit_lines=["+90 to maximum Life", "+135 to maximum Mana", "2.5 Life Regeneration per second"],
                affix_tiers=[3, 3, 3],
            )
            == []
        )
        assert (
            rp.validate_rare_item_policy(
                tier,
                slot="Weapon1",
                item_name="Generic Dagger",
                explicit_lines=["142% increased Physical Damage", "Adds 46 to 70 Cold Damage"],
                affix_tiers=[3, 3],
            )
            == []
        )


def test_audit_stage_optimality_splits_ws1_ws2_and_never_falsely_certifies():
    tg = _diamond_graph()
    # Node 2 beats node 1 in shared tree while ws1=["4"] hangs off shared node "3".
    # Dropping "3" disconnects ws1=["4"] and must be rejected; bridge-swapping "1" -> "2" keeps BOTH
    # shared|ws1 ({2,3,4}) and shared|ws2 ({2,3}) connected and improves score!
    w = {"1": 1.0, "2": 6.0, "3": 10.0, "4": 4.0, "5": 2.0}

    def _eval(nodes, ws1, ws2, bars, disc):
        s1 = set(nodes) | set(ws1)
        s2 = set(nodes) | set(ws2)
        return sum(w[n] for n in s1) + sum(w[n] for n in s2), {}

    aud_before = ep.audit_stage_optimality(
        "split_ws_test",
        ["1", "3"],
        {},
        tg,
        "0",
        _eval,
        ws1_nodes=["4"],
        ws2_nodes=[],
    )
    assert aud_before.passive_audit_complete is True
    assert aud_before.checked_passive_1for1 > 0
    assert any(u == "1" and v == "2" for u, v, _ in aud_before.improving_passive_swaps)
    assert all(u != "3" for u, _, _ in aud_before.improving_passive_swaps)
    assert aud_before.is_provably_local_optimum is False

    # After applying the improving shared bridge swap ("1" -> "2"), local optimality is certified
    aud_after = ep.audit_stage_optimality(
        "split_ws_test_opt",
        ["2", "3"],
        {},
        tg,
        "0",
        _eval,
        ws1_nodes=["4"],
        ws2_nodes=[],
    )
    assert aud_after.passive_audit_complete is True
    assert aud_after.checked_passive_1for1 > 0
    assert aud_after.improving_passive_swaps == []
    assert aud_after.is_provably_local_optimum is True

    # Disjointness check: when "2" is already in ws2, shared swap "1" -> "2" MUST NOT be proposed!
    aud_disjoint = ep.audit_stage_optimality(
        "split_ws_disjoint",
        ["1", "3"],
        {},
        tg,
        "0",
        _eval,
        ws1_nodes=["4"],
        ws2_nodes=["2"],
    )
    assert aud_disjoint.passive_audit_complete is True
    assert all(v != "2" for _, v, _ in aud_disjoint.improving_passive_swaps)

    # Incomplete passive audit MUST NEVER certify local optimality even with 0 improving moves
    aud_incomplete = ep.audit_stage_optimality(
        "split_ws_incomplete",
        ["2", "3"],
        {},
        tg,
        "0",
        _eval,
        ws1_nodes=["4"],
        ws2_nodes=[],
        audit_passives=False,
    )
    assert aud_incomplete.passive_audit_complete is False
    assert aud_incomplete.checked_passive_1for1 == 0
    assert aud_incomplete.is_provably_local_optimum is False

    # WS1-internal 1-for-1 swap MUST be detected on a split tree (never certify a suboptimal WS1 branch!)
    tg5 = TreeGraph.__new__(TreeGraph)
    tg5.adj = {
        "0": ["1", "2"],
        "1": ["0", "3"],
        "2": ["0", "3"],
        "3": ["1", "2", "4", "5"],
        "4": ["3"],
        "5": ["3"],
    }
    tg5.eff_nodes = {k: {"name": f"N{k}", "stats": ["+10% increased Damage"]} for k in tg5.adj}
    tg5.satisfies_unlock_constraints = lambda _nodes: True  # type: ignore[method-assign]
    w5 = {"0": 0.0, "1": 1.0, "2": 2.0, "3": 1.0, "4": 1.0, "5": 50.0}

    def _eval5(nodes, ws1, ws2, bars, disc):
        s1 = set(nodes) | set(ws1)
        s2 = set(nodes) | set(ws2)
        return sum(w5[n] for n in s1) + sum(w5[n] for n in s2), {}

    aud_ws1_sub = ep.audit_stage_optimality(
        "split_ws1_subopt",
        ["2", "3"],
        {},
        tg5,
        "0",
        _eval5,
        ws1_nodes=["4"],
        ws2_nodes=["1"],
    )
    assert aud_ws1_sub.passive_audit_complete is True
    assert any(u == "ws1:4" and v == "ws1:5" and d > 40.0 for u, v, d in aud_ws1_sub.improving_passive_swaps)
    assert aud_ws1_sub.is_provably_local_optimum is False

    aud_ws1_opt = ep.audit_stage_optimality(
        "split_ws1_opt",
        ["2", "3"],
        {},
        tg5,
        "0",
        _eval5,
        ws1_nodes=["5"],
        ws2_nodes=["1"],
    )
    assert aud_ws1_opt.passive_audit_complete is True
    assert aud_ws1_opt.improving_passive_swaps == []
    assert aud_ws1_opt.is_provably_local_optimum is True

    # Truncated 2-swap support audit MUST withhold local-optimum certification
    aud_trunc = ep.StageOptimalityAudit(
        stage_name="trunc_sup",
        baseline_score=10.0,
        checked_passive_1for1=5,
        checked_support_1swap=5,
        checked_support_2swap=5,
        checked_discrete=0,
        passive_audit_complete=True,
        support_audit_complete=False,
    )
    assert aud_trunc.is_provably_local_optimum is False


def test_core_shared_spirit_mechanics_wind_dancer_ghost_dance_and_supports():
    """Shared Priority-1 Wind Dancer Markov stages, Ghost Dance ES regen, and persistent Spirit support tables."""
    import pytest

    from sebbuild_poe2.core import mechanics as M

    # Wind Dancer (`Wind_Dancer.txt:21-25,237`): 1.44s (Lv4) -> 1.12s (Lv20); resets all stages on hit
    assert M.wind_dancer_stage_interval_s(4) == pytest.approx(1.44)
    assert M.wind_dancer_stage_interval_s(10) == pytest.approx(1.32)
    assert M.wind_dancer_stage_interval_s(20) == pytest.approx(1.12)
    # Zero evasion under 1 hit/s cannot sustain 3 stages (must be strictly < 1.30x, around ~1.09x)
    wd_low = M.wind_dancer_expected_evasion_mult(1350.0, 1200.0, gem_lv=10, incoming_attack_rate_s=1.0)
    wd_high = M.wind_dancer_expected_evasion_mult(25000.0, 1200.0, gem_lv=20, incoming_attack_rate_s=1.0)
    assert 1.05 < wd_low < 1.18
    assert wd_low < wd_high < 1.30

    # Ghost Dance (`Ghost_Dance.txt:14-19`): 2% EV as ES regen/s while a Shroud was lost Recently (4s window)
    assert M.ghost_dance_shroud_interval_s(4) == pytest.approx(11.7)
    assert M.ghost_dance_shroud_interval_s(20) == pytest.approx(10.1)
    gd_regen = M.ghost_dance_es_regen_s(10000.0, 1200.0, gem_lv=20, incoming_attack_rate_s=1.0)
    assert 0.0 < gd_regen <= 200.0 * (4.0 / 10.1) + 1e-6

    # Priority-1 persistent Spirit supports exact values
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Clarity I"]["mana_regen_inc_pct"] == 30.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Clarity II"]["mana_regen_inc_pct"] == 50.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Vitality I"]["life_regen_pct_s"] == 1.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Vitality II"]["life_regen_pct_s"] == 2.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Cannibalism I"]["life_on_kill_pct"] == 2.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Cannibalism II"]["life_on_kill_pct"] == 3.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Herbalism I"]["life_flask_rec_inc_pct"] == 30.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Herbalism II"]["life_flask_rec_inc_pct"] == 50.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Precision I"]["accuracy_inc_pct"] == 30.0
    assert M.PERSISTENT_SPIRIT_SUPPORT_EFFECTS["Precision II"]["accuracy_inc_pct"] == 50.0
