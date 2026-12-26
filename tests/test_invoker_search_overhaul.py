"""Permanent regression tests for Invoker Dagger simulator, audit fixes, and search overhaul.

Covers real mechanical bugs verified against Priority-1 PoE2 1.0 datamines and PoB2 ``Calc*.lua``:
- Physical mana leech fractional units, per-hit 40K cap, post-mitigation phys, and Clear leech + OOM gating
- Dynamic Chakra of Thought conditional mana regen & Lavianga low-mana drop-off
- Eldritch Battery base-ES (pre-%ES) conversion order
- Base accuracy ``6 * (lv - 1)`` matching ``core.mechanics.base_stats``
- Pre-mitigation Fire damage passed to Flammability tracker
- SA-only Elemental Confluence isolated from Elemental Expression
- Ancestral Crescendo + Rakiata's Flow empowered Final Strike inversion (no fabricated Boss echoes)
- Unbound Avatar 12s cooldown & Stealth cooldown pause / no-Presence gating
- Passive parser fixes (9226, 3894, 28975, 10169, 41171, 37767, 6596)
- Independent elemental survival & Pinnacle penetration reporting alongside unpenetrated static floors
- Priority-1 dagger bases, Fenumus' Rune, Pinpoint Critical 1.0.0 exclusion, Chase WS1/WS2 parity
- Variable 0-4 jewel sockets, individual Act 1-6 campaign optimization, and cold-start incumbent replay
"""

from __future__ import annotations

import functools

import pytest

from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import ehp_gate
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.invoker import optimizer as opt
from sebbuild_poe2.invoker import sim as v7sim
from sebbuild_poe2.invoker import sim_base as v10


@functools.lru_cache(maxsize=1)
def _sample_early_tree() -> tuple[str, ...]:
    """Deterministic connected early tree (cached across tests; zero dependency on invoker_results.json)."""
    return tuple(_early_combat_fixture())


def test_passive_parser_audit_nodes_unbanned_and_scoped():
    """Nodes 9226/3894/28975 must not be banned; sprint/Presence nodes must stay scoped."""
    for name in ("Mental Perseverance", "Eldritch Will", "Pure Power"):
        assert name not in v10.SPELL_ONLY_BANNED

    # Mental Perseverance (9226): 10% MoM + 15 Int (tree-1.0.0.json)
    st_9226 = v7sim.get_invoker_node_stats("9226")
    assert st_9226.get("mom_pct", 0.0) == pytest.approx(10.0)
    assert st_9226.get("int", 0.0) == pytest.approx(15.0)

    # Eldritch Will (3894): 3% increased maximum Life, Mana and Energy Shield + 15% ES to Stun/Ailment Threshold
    st_3894 = v7sim.get_invoker_node_stats("3894")
    assert st_3894.get("life_pct", 0.0) == pytest.approx(3.0)
    assert st_3894.get("mana_pct", 0.0) == pytest.approx(3.0)
    assert st_3894.get("es_pct", 0.0) == pytest.approx(3.0)
    assert st_3894.get("es_to_stun_threshold", 0.0) == pytest.approx(15.0)
    assert st_3894.get("es_to_ailment_threshold", 0.0) == pytest.approx(15.0)

    # Pure Power (28975): 10% more Maximum Lightning Damage
    st_28975 = v7sim.get_invoker_node_stats("28975")
    assert st_28975.get("more_max_light", 0.0) == pytest.approx(10.0)
    assert st_28975.get("more_max_light_dmg", 0.0) == pytest.approx(10.0)

    # Unfettered (10169): sprint MS must NOT leak into combat move_speed
    st_10169 = v7sim.get_invoker_node_stats("10169")
    assert st_10169.get("move_speed", 0.0) == 0.0
    assert st_10169.get("move_speed_sprinting", 0.0) > 0.0

    # Rare/Unique in Presence attack speed nodes must route to attack_speed_boss, NOT clear attack_speed
    for nid in ("41171", "37767", "6596"):
        st = v7sim.get_invoker_node_stats(nid)
        assert st.get("attack_speed", 0.0) == 0.0, f"Node {nid} leaked Presence AS into generic attack_speed"
        assert st.get("attack_speed_boss", 0.0) > 0.0, f"Node {nid} missing attack_speed_boss"


def test_mana_suffix_swap_preserves_cold_damage_attributes_and_resistances():
    with pytest.raises(ValueError, match="ilvl 21"):
        dit.build_campaign_dagger_loadout(1, accessory_profile="flat_ele_dmg+leech")
    # Campaign & Mid are generic-only rare tiers (`core.roll_policy.GENERIC_ONLY_RARE_TIERS`):
    # zero rare mana_regen_pct or phys_mana_leech is assumed on rare rings.
    act2_items, _ = dit.build_campaign_dagger_loadout(2, accessory_profile="flat_ele_dmg")
    act2_r2 = next(it for it in act2_items if it.slot == "Ring2")
    assert "mana_regen_pct" not in act2_r2.computed_global
    assert "mana_leech_phys_pct" not in act2_r2.computed_global
    mid_r2 = next(
        it for it in v7it.build_v7_dagger_loadout("mid", gear_suffix_profile="helm_ruin") if it.slot == "Ring2"
    )
    assert "mana_regen_pct" not in mid_r2.computed_global
    assert "phys_mana_leech" not in mid_r2.computed_global

    # Late & Chase allow build-specific rare suffixes: `+leech` swaps ONLY Ring2's mana_regen_pct -> phys_mana_leech.
    for stage, profile, leech_key, pct in (
        ("late", "helm_ruin", "phys_mana_leech", 5.5),
        ("chase", "int_body", "phys_mana_leech", 6.7),
    ):

        def gear(suffix, stage=stage, profile=profile):
            items = v7it.build_v7_dagger_loadout(stage, gear_suffix_profile=profile + suffix)
            return {item.slot: item for item in items}

        original, swapped = gear(""), gear("+leech")
        ring = swapped.pop("Ring2")
        expected = dict(original.pop("Ring2").computed_global)
        assert original == swapped
        assert expected.pop("mana_regen_pct") > 0
        assert ring.computed_global == {**expected, leech_key: pct}
        assert f"Leech {pct}% of Physical Attack Damage as Mana" in ring.all_explicit_lines()


def test_phys_mana_leech_units_per_hit_cap_and_clear_credit():
    """Physical mana leech must convert percent->fraction (8.5% -> 0.085), apply per-hit cap, and credit Clear."""
    nodes = list(_sample_early_tree())
    late_sup = opt.DEFAULT_SUP_BY_TIER["late"]
    r_phys_leech = v7sim.eval_v7_build(
        nodes,
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
        weapon_style="phys",
        weapon_base="Crescent Dagger",
        gear_suffix_profile="mana_leech_ring",
        rune_profile="phys_iron",
    )
    r_phys_noleech = v7sim.eval_v7_build(
        nodes,
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
        weapon_style="phys",
        weapon_base="Crescent Dagger",
        gear_suffix_profile="balanced",
        rune_profile="phys_iron",
    )
    assert r_phys_leech is not None and r_phys_noleech is not None

    # Leech rate must be positive in BOTH Boss and Clear, and bounded cleanly (NOT 100x inflated!)
    boss_l = r_phys_leech["sustain"]["boss_leech_mps"]
    clear_l = r_phys_leech["sustain"]["clear_leech_mps"]
    assert r_phys_leech["sustain"]["normal_leech_mps"] > 0
    # Crescent Dagger converts physical hits on Ambush. Eclipse can
    # finish a previous leech but cannot replenish it from those hits.
    assert r_phys_leech["sustain"]["eclipse_leech_mps"] < r_phys_leech["sustain"]["normal_leech_mps"]
    assert boss_l > 0.0
    assert clear_l > 0.0
    # Sanity bound against the old 100x unit bug (8.5 instead of 0.085 produced >10,000 mps)
    assert boss_l < 5000.0
    assert clear_l < 5000.0
    # No-leech suffix profile has 0 physical mana leech
    assert r_phys_noleech["sustain"]["boss_leech_mps"] == 0.0
    assert r_phys_noleech["sustain"]["clear_leech_mps"] == 0.0

    # Verify empty_start=True forwards gear_suffix_profile (audit finding: empty_start previously dropped it)
    r_empty = v7sim.eval_v7_build(
        nodes,
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
        weapon_style="phys",
        weapon_base="Crescent Dagger",
        gear_suffix_profile="mana_leech_ring",
        rune_profile="phys_iron",
        empty_start=True,
    )
    assert r_empty is not None
    assert r_empty["sustain"]["boss_leech_mps"] > 0.0


def test_clear_sustain_paid_casts_and_oom_gating():
    """Paid casts telemetry must be present and Clear OOM must be tracked in sustain_ok_exact."""
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    nodes = list(baseline["early"]["nodes"])
    r = v7sim.eval_v7_build(
        nodes,
        "v8_ele_early",
        "early",
        opt.DEFAULT_SUP_BY_TIER["early"],
        detailed=True,
        enforce_pool_floor=False,
    )
    assert r is not None
    sust = r["sustain"]
    assert "clear_sustain_ok" in sust
    assert "clear_oom_events" in sust
    assert "paid_casts" in sust
    assert "failed_casts" in sust
    assert sust["paid_casts"]["shadow_assault"] > 0
    assert sust["oom_events"] >= sust["clear_oom_events"]
    if not sust["clear_sustain_ok"]:
        assert not sust["sustain_ok_exact"]


def test_eldritch_battery_converts_base_es_not_scaled_es():
    """Per PoB2 CalcDefence.lua:1355-1457, Eldritch Battery converts base ES before %ES scaling."""
    eb_id = next(nid for nid, nd in v10.TREE["nodes"].items() if nd.get("name") == "Eldritch Battery")
    base_nodes = list(_sample_early_tree())
    es_notable = next(
        nid for nid, nd in v10.TREE["nodes"].items() if nd.get("name") == "Patient Barrier" and nid not in base_nodes
    )
    late_sup = opt.DEFAULT_SUP_BY_TIER["late"]

    r_eb = v7sim.eval_v7_build(
        [*base_nodes, eb_id],
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
    )
    r_eb_plus_es = v7sim.eval_v7_build(
        [*base_nodes, eb_id, es_notable],
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
    )
    assert r_eb is not None and r_eb_plus_es is not None
    # With EB, ES is 0 and adding a pure %ES notable MUST NOT increase Max Mana!
    assert r_eb["defenses"]["es"] == 0
    assert r_eb_plus_es["defenses"]["es"] == 0
    assert r_eb["sustain"]["mana"] == r_eb_plus_es["sustain"]["mana"]


def test_sa_elemental_confluence_does_not_leak_to_ee():
    """Elemental Confluence on Shadow Assault must NOT inflate Elemental Expression DPS."""
    nodes = list(_sample_early_tree())
    late_sup = opt.DEFAULT_SUP_BY_TIER["late"]
    ee_asc = {
        "use_blizzard": True,
        "use_thunder": False,
        "use_unbound": False,
        "use_sunder": True,
        "use_ee": True,
        "use_grace": True,
        "use_protect": False,
        "use_meditate": False,
    }
    r_no_conf = v7sim.eval_v7_build(
        nodes,
        "v10_ee_sunder",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
        asc_overrides=ee_asc,
        ee_support_profile="ee_default_5link",
        ee_quality=20,
        sa_supports_override=(
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Overabundance II",
            "Efficiency II",
        ),
    )
    r_with_conf = v7sim.eval_v7_build(
        nodes,
        "v10_ee_sunder",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
        asc_overrides=ee_asc,
        ee_support_profile="ee_default_5link",
        ee_quality=20,
        sa_supports_override=(
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Confluence",
            "Overabundance II",
            "Efficiency II",
        ),
    )
    assert r_no_conf is not None and r_with_conf is not None
    ee_dps_no = r_no_conf["offense"]["ee_boss_dps"]
    ee_dps_yes = r_with_conf["offense"]["ee_boss_dps"]
    assert ee_dps_no > 0
    # Elemental Confluence adds 30% more SA hit damage; EE DPS must not jump by 30%
    assert ee_dps_yes < ee_dps_no * 1.05


def _early_combat_fixture() -> list[str]:
    """Hold mana and damage breakpoints fixed as the automatic seed search evolves."""
    ids = (
        "144 535 2254 3640 4157 4203 4346 4519 4552 5207 8975 9642 10364 11604 12253 12611 13724 14262 14267 "
        "14658 14666 14715 14725 15343 15671 15775 16387 16705 17088 17101 17215 17248 17668 17724 20677 "
        "20916 21336 21380 21746 23915 24647 25362 25809 25971 26034 26598 27910 28963 29306 30555 30808 "
        "31683 31765 31840 32701 34168 34233 34324 34621 36479 36778 36931 37691 38676 41017 41529 42379 "
        "42736 42750 42805 43691 43877 45012 46782 47895 49220 49356 50635 51741 53150 53698 53779 53938 "
        "53960 55342 56045 56453 56493 56838 57821 60239 60685 61196 61246 62984 63084 64213 64462 "
    )
    return ids.split()


def test_ancestral_crescendo_unlocks_rakiata_flow_on_empowered_boss_strikes():
    """Ancestral Crescendo empowers player Final Strikes so Rakiata's Flow inverts boss Ele Res."""
    nodes = _early_combat_fixture()
    late_sup = opt.DEFAULT_SUP_BY_TIER["late"]
    no_sunder_asc = {
        "use_blizzard": True,
        "use_thunder": False,
        "use_unbound": True,
        "use_sunder": False,
        "use_grace": True,
        "use_ee": False,
        "use_protect": True,
        "use_meditate": False,
    }
    r_no_anc = v7sim.eval_v7_build(
        nodes,
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
        asc_overrides=no_sunder_asc,
        sa_supports_override=("Rakiata's Flow", "Close Combat II", "Vorana's Siege", "Efficiency II", "Ice Bite II"),
    )
    r_with_anc = v7sim.eval_v7_build(
        nodes,
        "v8_ele_honed",
        "late",
        late_sup,
        detailed=True,
        enforce_pool_floor=False,
        asc_overrides=no_sunder_asc,
        sa_supports_override=(
            "Rakiata's Flow",
            "Ancestral Crescendo",
            "Close Combat II",
            "Vorana's Siege",
            "Efficiency II",
        ),
    )
    assert r_no_anc is not None and r_with_anc is not None
    # Against 50% Pinnacle Ele Res without Sunder, Ancestral Crescendo empowers player Final Strikes so
    # Rakiata's Flow flips +50% -> -50% res (3x on empowered hits!), cleanly beating Ice Bite II on Boss DPS.
    assert r_with_anc["offense"]["sustained_boss_dps"] > r_no_anc["offense"]["sustained_boss_dps"] * 1.10


def test_independent_pinnacle_pen_reported_and_static_floor_preserved():
    """Static unpenetrated POOL_FLOORS are unchanged, while Pinnacle ele-pen max-hit is reported separately."""
    assert v7sim.POOL_FLOORS == {"early": 5800, "mid": 6200, "late": 6800, "chase": 7000}
    nodes = list(_sample_early_tree())
    r = v7sim.eval_v7_build(
        nodes,
        "v8_ele_honed",
        "late",
        opt.DEFAULT_SUP_BY_TIER["late"],
        detailed=True,
        enforce_pool_floor=False,
    )
    assert r is not None
    defs = r["defenses"]
    assert "ele_mh_pinnacle_pen" in defs
    assert "ehp_pinnacle_pen" in defs
    # Pinnacle 20% boss elemental penetration must make ele_mh_pinnacle_pen strictly lower than unpenetrated ele_mh
    assert 0 < defs["ele_mh_pinnacle_pen"] < defs["ele_mh"]


def test_base_accuracy_and_priority1_item_support_rules():
    """Verify Priority-1 dagger bases, Pinpoint Critical 1.0.0 exclusion, Fenumus' Rune, and Chase WS parity."""
    # Pinpoint Critical was removed in 1.0.0 (Pinpoint_Critical.txt:85-88)
    assert "Pinpoint Critical" not in v7sim.SA_SUPPORT_CATALOG
    for _slug, sups in v7sim.generate_legal_sa_support_profiles("late", weapon_style="triple_ele"):
        assert "Pinpoint Critical" not in sups

    # All 9 Priority-1 dagger bases produce valid loadouts with exact local weapon math
    from sebbuild_poe2.invoker import items as inv_it

    for base_name in dit.EXTRA_DAGGER_BASES:
        its = inv_it.build_v7_dagger_loadout("late", weapon_base=base_name, weapon_style="triple_ele")
        raw = dit.aggregate_dagger_loadout(its, lead_me_through_grace=False)
        assert float(raw["weapon_aps"]) > 1.0
        assert float(raw["weapon_crit"]) > 5.0

    # Fenumus' Rune of Agony grants extra_chaos_all
    its_fen = inv_it.build_v7_dagger_loadout("late", rune_profile="fenumus")
    raw_fen = dit.aggregate_dagger_loadout(its_fen, lead_me_through_grace=False)
    assert float(raw_fen["global"].get("extra_chaos_all", 0.0)) >= 10.0

    # Chase without Rigwald's Ferocity must NOT force unarmed Weapon Set 2
    rec_no_rig = {
        "variant": "v8_ele_honed",
        "sa_supports_override": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Overabundance II",
        ],
    }
    kw_no_rig = inv_b._extract_endgame_stage_kwargs(rec_no_rig, "chase", v7sim.V7_VARIANTS["v8_ele_honed"])
    assert kw_no_rig["use_weapon_set_2"] is False

    rec_with_rig = {
        "variant": "v8_ele_honed",
        "sa_supports_override": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Rigwald's Ferocity",
            "Overabundance II",
        ],
    }
    kw_with_rig = inv_b._extract_endgame_stage_kwargs(rec_with_rig, "chase", v7sim.V7_VARIANTS["v8_ele_honed"])
    assert kw_with_rig["use_weapon_set_2"] is True

    # Base accuracy formula check against core.mechanics
    for lv in (16, 40, 65, 85, 95):
        assert M.base_stats(lv).accuracy == 6 * (lv - 1)


def test_zero_socket_jewel_opt_and_individual_campaign_stages(monkeypatch):
    """0-socket trees must optimize cleanly, and Acts 1-6 must optimize individually with 0 respec and 0 bloat."""
    nodes = _early_combat_fixture()
    # Build a true 0-socket Early node set via the optimizer's own 0-socket seed builder (independent of results JSON!)
    early_cfg_0 = {
        "tier": "early",
        "variant": "v8_ele_early",
        "asc_key": "asc_grace_sunder_thunder_unbound",
        "asc_overrides": {
            "use_grace": True,
            "use_sunder": True,
            "use_thunder": True,
            "use_unbound": True,
            "use_blizzard": False,
            "use_ee": False,
            "use_protect": False,
            "use_meditate": False,
        },
        "sup": opt.DEFAULT_SUP_BY_TIER["early"],
        "sa_supports_override": None,
        "anoint": "Enhanced Barrier",
        "karui": "kaom",
        "amulet_mode": "amber",
        "use_solar": False,
        "weapon_style": "triple_ele",
        "weapon_base": "Hexed Blade",
        "gear_suffix_profile": "balanced",
        "rune_profile": "default",
        "herald_mode": "none",
        "buff": "none",
        "use_wind_dancer": True,
        "use_ghost_dance": True,
        "clarity_tier": 2,
        "precision_tier": 0,
        "use_her_decl": False,
        "use_cloak": False,
        "utility_supports": None,
    }
    orig_pool_0 = opt.build_candidate_pool
    with monkeypatch.context() as mc0:
        mc0.setattr(opt, "build_candidate_pool", lambda *a, **kw: orig_pool_0(max_hops=18, top_n=25))
        mc0.setattr(
            opt,
            "_eval_cfg",
            lambda nlist, *_a, **_kw: {
                "score": float(
                    sum(
                        v7sim.V7_NODE_STATS.get(n, {}).get("es_pct", 0) * 10.0
                        + v7sim.V7_NODE_STATS.get(n, {}).get("body_es_inc", 0) * 5.0
                        + v7sim.V7_NODE_STATS.get(n, {}).get("helm_es_inc", 0) * 5.0
                        + opt._NODE_TOTAL_WEIGHTS.get(n, 0.0)
                        for n in nlist
                    )
                ),
                "defenses": {"pool": 10000.0, "pob_default_total_ehp_est": 50000.0},
                "sustain": {"sustain_ok": True},
            },
        )
        no_sock_nodes = opt._grow_arch_seed_tree("early", early_cfg_0, target_sockets=0)
    assert not any(n in v10.JEWEL_NODES for n in no_sock_nodes)
    jres = opt.optimize_invoker_jewels(
        "early",
        no_sock_nodes,
        variant_key="v8_ele_early",
        sup_key=opt.DEFAULT_SUP_BY_TIER["early"],
        amulet_anoint="Enhanced Barrier",
        karui_lesson="kaom",
        asc_overrides=early_cfg_0["asc_overrides"],
        amulet_mode="amber",
        use_solar_amulet=False,
        weapon_style="triple_ele",
        weapon_base="Hexed Blade",
        herald_mode="none",
        extra_spirit_buff="none",
        use_wind_dancer=True,
        use_ghost_dance=True,
        clarity_tier=2,
        precision_tier=0,
        use_her_decl=False,
        use_cloak=False,
    )
    assert jres["winning_loadout"] == []
    assert jres["eval_result"] is not None
    assert jres["eval_result"]["defenses"]["pool"] >= v7sim.POOL_FLOORS["early"]

    # And verify 0-socket hard-floor enforcement rejects a tree below Late's 6800 pool floor
    baseline_camp = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    low_es_no_sock = [n for n in baseline_camp["campaign_nodes"]["1"] if n not in v10.JEWEL_NODES]
    with pytest.raises(RuntimeError, match="0-socket build failed hard acceptance"):
        opt.optimize_invoker_jewels(
            "late",
            low_es_no_sock,
            variant_key="v8_ele_honed",
            sup_key=opt.DEFAULT_SUP_BY_TIER["late"],
            amulet_anoint="Patient Barrier",
        )

    # Bounded REAL forward-growth campaign optimization (Acts 1-3, NO pre_built_trees, NO eval short-circuit)
    # so optimize_campaign_stages' actual simulator-guided tree growth, bloat repair, and budget gating are exercised.
    cmeta = baseline_camp["campaign_stage_meta"]

    def _keep_saved_opt(orig_map: dict, field: str, *, k: int = 1, is_seq: bool = False) -> dict:
        out_m = {}
        for act_k, vals in orig_map.items():
            saved_v = cmeta.get(str(act_k), {}).get(field)
            if is_seq and saved_v is not None:
                saved_v = tuple(saved_v)
            kept = [saved_v] if saved_v is not None else []
            for v in vals:
                vv = tuple(v) if is_seq else v
                if vv not in kept:
                    kept.append(vv)
                if len(kept) >= k:
                    break
            out_m[act_k] = tuple(kept)
        return out_m

    with monkeypatch.context() as mc:
        mc.setattr(opt, "CAMPAIGN_BUDGETS", opt.CAMPAIGN_BUDGETS[:3])
        mc.setattr(
            v7sim,
            "CAMPAIGN_SA_SUPPORT_OPTIONS",
            _keep_saved_opt(v7sim.CAMPAIGN_SA_SUPPORT_OPTIONS, "sa_supports", k=2, is_seq=True),
        )
        mc.setattr(
            v7sim,
            "CAMPAIGN_BON_SUPPORT_OPTIONS",
            _keep_saved_opt(v7sim.CAMPAIGN_BON_SUPPORT_OPTIONS, "bon_supports", k=1, is_seq=True),
        )
        mc.setattr(
            dit,
            "CAMPAIGN_DAGGER_OPTIONS_BY_ACT",
            _keep_saved_opt(dit.CAMPAIGN_DAGGER_OPTIONS_BY_ACT, "dagger_base", k=2),
        )
        mc.setattr(
            dit,
            "CAMPAIGN_AMULET_OPTIONS_BY_ACT",
            _keep_saved_opt(dit.CAMPAIGN_AMULET_OPTIONS_BY_ACT, "amulet_base", k=1),
        )
        camp = opt.optimize_campaign_stages(
            nodes,
            early_asc_nodes=[
                "...and I Shall Rage",
                "Unbound Avatar",
                "Lead me through Grace...",
                "...and Protect me from Harm",
            ],
            karui_lesson="kaom",
            _skip_multi_path=True,
        )
    prev_set: set[str] = set()
    for s_i in range(1, 4):
        sk = str(s_i)
        ns = camp["campaign_nodes"][sk]
        meta = camp["campaign_stage_meta"][sk]
        assert len(ns) == v7sim.CAMPAIGN_STAGE_CONFIG[s_i]["budget"]
        cur_set = set(ns)
        assert prev_set.issubset(cur_set), f"Act {s_i} broke 0-respec Act 1->3 progression!"
        prev_set = cur_set
        assert opt.audit_campaign_attribute_bloat(ns, nodes) == ([], [], [])
        if s_i == 1:
            assert camp["campaign_jewels"][sk] == []
            assert not (cur_set & v10.JEWEL_NODES)
        assert meta["score"] > 0.0
        assert meta["boss_dps"] > 0

    # Reuse the fresh Act 3 forward-grown tree for real HoI vs no-Herald parity.
    fresh_ns3 = camp["campaign_nodes"]["3"]
    r_hoi = v7sim.eval_campaign_stage_build(3, fresh_ns3, herald_mode="ice", use_wind_dancer=False)
    r_no_h = v7sim.eval_campaign_stage_build(3, fresh_ns3, herald_mode="none", use_wind_dancer=False)
    assert r_hoi is not None and r_no_h is not None
    assert r_hoi["boss_dps"] == r_no_h["boss_dps"]
    assert r_hoi["clear_dps"] >= r_no_h["clear_dps"]
    assert r_hoi["clear_time_6packs_s"] <= r_no_h["clear_time_6packs_s"]


def test_incumbent_snapshot_evaluates_all_10_stages_cleanly():
    """Post-hoc baseline evaluation uses explicit portable inputs (no scratch/git dependency) and scores all 10 stages."""
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    xml_path = P.INVOKER_POB_DIR / "invoker.xml"
    # Strip campaign_stage_meta on a copy to verify legacy XML reconstruction & explicit proxy reporting
    legacy_copy = {k: v for k, v in baseline.items() if k != "campaign_stage_meta"}
    inc = opt.evaluate_incumbent_snapshot(legacy_copy, legacy_xml_path=xml_path)
    for key in ("act_1", "act_2", "act_3", "act_4", "act_5", "act_6", "early", "mid", "late", "chase"):
        assert key in inc
        assert inc[key]["valid"] is True
        assert inc[key]["score"] > 0.0
    for tier in ("early", "mid", "late", "chase"):
        assert inc[tier]["boss_dps"] == baseline[tier]["offense"]["sustained_boss_dps"]
        if baseline[tier].get("clear_skill_mode") == "blade_of_night":
            assert inc[tier]["score"] == baseline[tier]["score"]
            assert inc[tier]["clear_dps"] == baseline[tier]["clearing"]["clear_dps"]
        else:
            assert inc[tier]["score"] > 0.0
            assert inc[tier]["clear_dps"] > 0
    # Reconstructed legacy Acts must explicitly flag XML reconstruction and any missing-slot proxies
    assert inc["act_1"]["reconstructed_from_legacy_xml"] is True
    assert isinstance(inc["act_1"]["reconstructed_proxies"], list)


def test_campaign_real_gear_export_parity_skill_guards_and_separate_boss_clear():
    """Verify campaign gear ilvl-legality, skill unlock guards, separate Boss/Clear sim, sustain gate, and travel replay."""
    # 1. Skill unlock & Spirit guards: Eclipse illegal in Acts 1-3 (req Lv52); Clarity illegal with 0 hosts; Spirit cap enforced
    assert v7sim.resolve_campaign_skill_bar_config(3, use_eclipse=True, spirit_avail=60) is None
    assert v7sim.resolve_campaign_skill_bar_config(4, use_eclipse=True, spirit_avail=60) is not None
    assert (
        v7sim.resolve_campaign_skill_bar_config(
            2, herald_mode="none", use_wind_dancer=False, use_ghost_dance=False, clarity_tier=1, spirit_avail=30
        )
        is None
    )
    assert v7sim.resolve_campaign_skill_bar_config(1, herald_mode="ice", use_wind_dancer=True, spirit_avail=30) is None

    # 2. Separate Boss & Pack/Clear simulation using committed deterministic campaign snapshot
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    early_rec = baseline["early"]
    camp = baseline
    ns3 = camp["campaign_nodes"]["3"]
    r_hoi = v7sim.eval_campaign_stage_build(3, ns3, herald_mode="ice", use_wind_dancer=False)
    r_no_h = v7sim.eval_campaign_stage_build(3, ns3, herald_mode="none", use_wind_dancer=False)
    assert r_hoi is not None and r_no_h is not None
    assert r_hoi["boss_dps"] == r_no_h["boss_dps"]  # Herald of Ice adds zero single-target Boss DPS
    assert (
        r_hoi["clear_dps"] >= r_no_h["clear_dps"]
    )  # Under P1 freeze_buildup_fraction, HoI only shatters truly frozen targets
    assert r_hoi["clear_time_6packs_s"] <= r_no_h["clear_time_6packs_s"]
    assert "assumptions_and_proxies" in r_hoi
    assert r_hoi["boss_flask_uses"] <= 7

    # 3. Real campaign gear & skill-bar export parity + exact exported travel-map replay across all 6 Acts
    test_nested = dict(baseline)
    test_nested["campaign_nodes"] = camp["campaign_nodes"]
    test_nested["campaign_jewels"] = camp["campaign_jewels"]
    test_nested["campaign_stage_meta"] = camp["campaign_stage_meta"]
    tmaps = inv_b.plan_10stage_travel_maps_for_results(test_nested)
    for s_i in range(1, 7):
        sk = str(s_i)
        m = camp["campaign_stage_meta"][sk]
        ev = camp["campaign_evidence"][f"act_{s_i}"]
        assert ev["counts"]["total_evaluated"] > 0
        assert m["sustain_ok"] is True and m["oom_events"] == 0
        # Exported PoB2 items match winner gear 1-to-1
        c_items, _ = dit.build_campaign_dagger_loadout(
            s_i,
            dagger_base=m["dagger_base"],
            weapon_style=m["weapon_style"],
            amulet_base=m["amulet_base"],
            accessory_profile=m["accessory_profile"],
        )
        assert any(it.slot == "Weapon1" and it.base_name == m["dagger_base"] for it in c_items)
        assert any(it.slot == "Amulet1" and it.base_name == m["amulet_base"] for it in c_items)
        # Exported skill bar matches winner SA supports 1-to-1
        sbar = inv_b.stage_skill_bar(s_i, campaign_meta=m)
        sa_entry = next(e for e in sbar if e[0] == "Shadow Assault")
        assert sa_entry[1] == m["sa_supports"]
        # Exact exported travel-map replay passes sustain gate cleanly
        jm_stat = m.get("jewel_mod_stat")
        rep = v7sim.eval_campaign_stage_build(
            s_i,
            camp["campaign_nodes"][sk],
            asc_nodes=m["asc_nodes"],
            sa_supports=m["sa_supports"],
            bon_supports=m.get("bon_supports"),
            clear_skill_mode=m.get("clear_skill_mode", "blade_of_night"),
            travel_map=tmaps[s_i],
            karui_lesson=early_rec.get("karui_lesson", "kaom"),
            campaign_jewel_mod=(str(jm_stat[0]), float(jm_stat[1])) if jm_stat else ("es_pct", 15.0),
            dagger_base=m["dagger_base"],
            weapon_style=m["weapon_style"],
            amulet_base=m["amulet_base"],
            accessory_profile=m["accessory_profile"],
            herald_mode=m["herald_mode"],
            use_wind_dancer=m["use_wind_dancer"],
            use_ghost_dance=m["use_ghost_dance"],
            clarity_tier=m["clarity_tier"],
            use_whispers=m["has_whispers"],
            use_eclipse=m["has_eclipse"],
            use_shroud_second_wind2=m.get("use_shroud_second_wind2"),
            campaign_choices=inv_b.resolve_pack_campaign_choices(camp),
            enforce_sustain=True,
        )
        assert rep is not None and rep["sustain_ok"] is True


def test_special_variants_integration_measured_deltas_legality_and_export():
    """Verify real measured stat changes, legality rejection, Orb of Sacrifice affix loss, Fidelio/Agnar bases, and PoB2 export."""
    # 1. Priority-1 Fidelio base & verbatim Level 13 Curtain Call (`data/poe2db_1.0/Fidelio.txt`)
    fid = v7it.make_fidelio()
    assert fid.base_name == "Shaded Mask"
    assert "Grants Skill: Level 13 Curtain Call" in fid.unique_lines
    assert "Surprise enemies in your Presence when you break Stealth" in fid.unique_lines

    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late_rec = baseline["late"]
    nodes = late_rec.get("jewel_base_nodes", late_rec["nodes"])
    jws = [v7sim.deserialize_jewel(j) for j in late_rec["jewel_loadout"]]
    disc = late_rec.get("disconnected_nodes", ())
    base_kw = {
        "variant_key": "v8_ele_honed",
        "tier": "late",
        "sup_key": opt.DEFAULT_SUP_BY_TIER["late"],
        "sa_supports_override": list(late_rec["supports_list"]),
        "detailed": True,
        "enforce_pool_floor": False,
        "jewel_loadout": jws,
        "disconnected_nodes": disc,
        "amulet_anoint": late_rec.get("amulet_anoint", "Celestial Concoction"),
        "karui_lesson": late_rec.get("karui_lesson", "kaom"),
        "asc_overrides": {
            "use_grace": True,
            "use_sunder": True,
            "use_thunder": True,
            "use_unbound": True,
            "use_blizzard": False,
            "use_ee": False,
            "use_protect": False,
            "use_meditate": False,
        },
        "amulet_mode": "hinekora",
        "weapon_style": "phys",
        "gear_suffix_profile": "balanced",
        "herald_mode": "none",
        "extra_spirit_buff": "none",
    }
    r_base = v7sim.eval_v7_build(nodes, **base_kw)
    r_ml = v7sim.eval_v7_build(nodes, **base_kw, special_variant="hinekora_mana_leech_2pct")
    r_mres = v7sim.eval_v7_build(nodes, **base_kw, special_variant="hinekora_max_ele_res_1pct")
    r_all1 = v7sim.eval_v7_build(nodes, **base_kw, special_variant="hinekora_plus1_all_skills")
    assert r_base is not None and r_ml is not None and r_mres is not None and r_all1 is not None

    # hinekora_mana_leech_2pct measurably adds physical mana leech in both Boss & Clear
    assert r_ml["sustain"]["boss_leech_mps"] > r_base["sustain"]["boss_leech_mps"]
    assert r_ml["sustain"]["clear_leech_mps"] > r_base["sustain"]["clear_leech_mps"]

    # hinekora_max_ele_res_1pct measurably increases elemental max hit & Pinnacle penetrated max hit
    assert r_mres["defenses"]["ele_mh"] > r_base["defenses"]["ele_mh"]
    assert r_mres["defenses"]["ele_mh_pinnacle_pen"] > r_base["defenses"]["ele_mh_pinnacle_pen"]

    # hinekora_plus1_all_skills measurably raises SA & utility gem levels AND increases staged SA mana cost
    assert r_all1["offense"]["sa_lv"] == r_base["offense"]["sa_lv"] + 1
    assert r_all1["sustain"]["sa_cost"] > r_base["sustain"]["sa_cost"]

    # Legality guard: applying a Hinekora's Sight enchant onto a Rare Solar Amulet MUST be rejected cleanly!
    r_illegal = v7sim.eval_v7_build(
        nodes,
        **{**base_kw, "amulet_mode": "solar", "use_solar_amulet": True},
        special_variant="hinekora_mana_leech_2pct",
    )
    assert r_illegal is None

    # Orb of Sacrifice (Chase `rare_gloves_kopec_plus2_melee`): removes 1 explicit affix & raises SA level + cost
    tmaps_b = inv_b.plan_10stage_travel_maps_for_results(baseline)
    chase_rec = baseline["chase"]
    c_nodes = chase_rec.get("jewel_base_nodes", chase_rec["nodes"])
    c_jws = [v7sim.deserialize_jewel(j) for j in chase_rec["jewel_loadout"]]
    c_disc = chase_rec.get("disconnected_nodes", ())
    c_vcfg = v7sim.V7_VARIANTS.get(chase_rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    c_ext = inv_b._extract_endgame_stage_kwargs(chase_rec, "chase", c_vcfg)
    c_kw = {
        "variant_key": chase_rec["variant"],
        "tier": "chase",
        "sup_key": chase_rec["supports"],
        "detailed": True,
        "enforce_pool_floor": False,
        "travel_map": tmaps_b[10],
        "jewel_loadout": c_jws,
        "disconnected_nodes": c_disc,
        "amulet_anoint": chase_rec.get("amulet_anoint", "Celestial Concoction"),
        "karui_lesson": chase_rec.get("karui_lesson", "rakiata"),
        "asc_overrides": chase_rec.get("asc_overrides"),
        "weapon_base": c_ext["weapon_base"],
        "weapon_style": c_ext["weapon_style"],
        "extra_spirit_buff": c_ext["extra_spirit_buff"],
        "gear_suffix_profile": c_ext["gear_suffix_profile"],
        "rune_profile": c_ext["rune_profile"],
        "mageblood_preset": c_ext["mageblood_preset"],
        "use_solar_amulet": c_ext["use_solar_amulet"],
        "amulet_mode": c_ext["amulet_mode"],
        "herald_mode": c_ext["herald_mode"],
        "use_wind_dancer": c_ext["use_wind_dancer"],
        "use_ghost_dance": c_ext["use_ghost_dance"],
        "clarity_tier": c_ext["clarity_tier"],
        "precision_tier": c_ext["precision_tier"],
        "use_her_decl": c_ext["use_her_decl"],
        "use_cloak": c_ext["use_cloak"],
        "utility_supports": c_ext["utility_supports"],
        "sa_supports_override": c_ext["sa_supports_override"],
    }
    # Orb of Sacrifice on Chase (`rare_helm_kopec_spirit_46` & `rare_gloves_kopec_plus2_melee`):
    # removes 1 explicit affix (measurable loss depending on index!) and applies the upgraded enchant
    c_kw_nograce = {
        **c_kw,
        "asc_overrides": {
            "use_blizzard": True,
            "use_sunder": True,
            "use_ee": True,
            "use_thunder": True,
            "use_grace": False,
            "use_unbound": False,
            "use_protect": False,
            "use_meditate": False,
        },
        "extra_spirit_buff": "none",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_her_decl": False,
        "amulet_mode": "solar",
        "use_solar_amulet": True,
        "travel_map": None,
    }
    r_c_base = v7sim.eval_v7_build(c_nodes, **c_kw)
    r_c_base_ng = v7sim.eval_v7_build(c_nodes, **c_kw_nograce)
    r_c_helm_sac = v7sim.eval_v7_build(
        c_nodes, **c_kw_nograce, special_variant="rare_helm_kopec_spirit_46", special_variant_removed_affix_index=0
    )
    r_c_glv_as = v7sim.eval_v7_build(
        c_nodes, **c_kw, special_variant="rare_gloves_kopec_plus2_melee", special_variant_removed_affix_index=4
    )
    assert r_c_base is not None and r_c_base_ng is not None and r_c_helm_sac is not None and r_c_glv_as is not None
    assert r_c_helm_sac["spirit"]["avail"] == r_c_base_ng["spirit"]["avail"] + 46
    assert r_c_glv_as["offense"]["aps"] < r_c_base["offense"]["aps"]  # Sacrificing `of Renown` (16% AS) lowers APS!

    # PoB2 export includes corrupted enchant text AND trailing `Corrupted` line after runes
    its_cor = v7it.build_v7_dagger_loadout("late", amulet_mode="hinekora", special_variant="hinekora_mana_leech_2pct")
    am_cor = next(it for it in its_cor if it.slot == "Amulet1")
    pob_txt = inv_b.format_pob_item(am_cor)
    assert "Leech 2% of Physical Attack Damage as Mana" in pob_txt
    assert pob_txt.splitlines()[-1] == "Corrupted"


def test_special_variants_evidence_strictly_separates_verified_whatif_and_unsupported(monkeypatch):
    """Audit must use committed snapshot only (0 live calls) and never rank unsupported mechanics or conflate with pricing."""
    from sebbuild_poe2.core import special_variants as sv

    keep_supported = {
        "hinekora_mana_leech_2pct",
        "hinekora_max_ele_res_1pct",
        "hinekora_plus1_all_skills",
        "rare_gloves_kopec_plus2_melee",
    }
    must_uns_set = {
        "soul_tether_cult_es_recovery_no_degen",
        "atziris_step_cult_defl_moving_no_pen",
        "fidelio_vaal_power_charge",
        "fidelio_vaal_spirit_26",
        "hinekora_life_leech_3pct",
        "the_adorned_cult_rare_jewels",
    }
    keep_ids = keep_supported | must_uns_set
    orig_get_cands = sv.get_candidates_for_build
    monkeypatch.setattr(
        sv,
        "get_candidates_for_build",
        lambda b, t, **kw: tuple([c for c in lst if c.variant_id in keep_ids] for lst in orig_get_cands(b, t, **kw)),
    )
    orig_gen_sups = v7sim.generate_legal_sa_support_profiles
    monkeypatch.setattr(
        v7sim,
        "generate_legal_sa_support_profiles",
        lambda *a, **kw: orig_gen_sups(*a, **{**kw, "max_profiles": 2}),
    )
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    for tier in ("chase",):
        ev = opt.evaluate_stage_special_variants_evidence(tier, baseline[tier])
        meta = ev["market_snapshot_metadata"]
        assert meta["live_price_queries"] == 0
        assert meta["snapshot_file"] == "data/poe2db_1.0/special_variant_market_2026-12-16.json"

        ver_ids = {r["variant_id"] for r in ev["verified_affordable_supported"]}
        wif_ids = {r["variant_id"] for r in ev["supported_what_if_unpriced_or_overbudget"]}
        uns_ids = {r["variant_id"] for r in ev["unsupported_mechanics_not_ranked"]}

        # Strictly disjoint buckets
        assert ver_ids.isdisjoint(wif_ids)
        assert ver_ids.isdisjoint(uns_ids)
        assert wif_ids.isdisjoint(uns_ids)

        # hinekora_mana_leech_2pct is verified affordable & fully supported
        assert "hinekora_mana_leech_2pct" in ver_ids
        ml_row = next(r for r in ev["verified_affordable_supported"] if r["variant_id"] == "hinekora_mana_leech_2pct")
        assert ml_row["audit"]["audited_from_finalized_item"] is True
        assert ml_row["audit"]["is_fully_supported"] is True

        # Indicative/unpriced supported variants stay in what-if and NEVER promoted as verified wins
        assert "hinekora_max_ele_res_1pct" in wif_ids
        assert "hinekora_plus1_all_skills" in wif_ids
        for wr in ev["supported_what_if_unpriced_or_overbudget"]:
            assert wr["audit"]["is_fully_supported"] is True
            be = wr.get("break_even") or wr.get("break_even_median")
            if be is not None:
                assert be["is_verified_affordable_win"] is False

        # Unmodeled mechanics (Soul Tether, Atziri's Step, Fidelio, Hinekora Life Leech, Chase The Adorned) NEVER ranked!
        for must_uns in (
            "soul_tether_cult_es_recovery_no_degen",
            "atziris_step_cult_defl_moving_no_pen",
            "fidelio_vaal_power_charge",
            "fidelio_vaal_spirit_26",
            "hinekora_life_leech_3pct",
        ):
            assert must_uns in uns_ids, f"{must_uns} must be isolated in unsupported_mechanics_not_ranked for {tier}"
        if tier == "chase":
            assert "the_adorned_cult_rare_jewels" in uns_ids
            # Orb of Sacrifice in Chase must enumerate all explicit affix losses (best/median/worst)
            sac_row = next(
                r
                for r in ev["supported_what_if_unpriced_or_overbudget"]
                if r["variant_id"] == "rare_gloves_kopec_plus2_melee"
            )
            assert sac_row["sacrifice_outcomes_total"] >= 5
            assert sac_row["best_outcome"] is not None and sac_row["worst_outcome"] is not None

        for ur in ev["unsupported_mechanics_not_ranked"]:
            assert ur["ranked"] is False
            assert ur["exclusion_category"] == "unsupported_simulator_mechanics"
            assert ur["audit"]["audited_from_finalized_item"] is True
            assert len(ur["audit"]["unsupported_effects"]) >= 1

        # Agnar Two-Hand Sword audited as class-inapplicable
        assert any(
            x["item_name"] == "Agnar" and x["item_class"] == "Two Hand Swords"
            for x in ev["class_inapplicable_items_audited"]
        )


def test_campaign_and_endgame_herald_and_apocalypse_gating():
    """Verify #28 Apocalypse downside/Herald base crit and generic/specific Herald gating across BOTH Campaign and Endgame."""
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    # 1. Campaign gating (Act 3): 28835 (`inc_dmg_while_herald`) boosts Boss+Clear ONLY when a Herald is active (0% on `none`),
    #    and Apocalypse `38398` reduces Boss DPS (-30% reduced Damage) while adding +8% Herald base crit ONLY to Heralds!
    # Trim 2 non-attribute nodes so adding 1-2 test nodes stays strictly within Act 3's 55-pt budget.
    ns3_raw = [n for n in baseline["campaign_nodes"]["3"] if n not in {"28835", "56847", "38398"}]
    non_attr = [n for n in ns3_raw if n not in v7sim.v10.ATTR_NODES]
    drop_2 = set(non_attr[-2:])
    ns3 = [n for n in ns3_raw if n not in drop_2]
    r_ice_base = v7sim.eval_campaign_stage_build(3, ns3, herald_mode="ice", use_wind_dancer=False)
    r_ice_her = v7sim.eval_campaign_stage_build(3, ns3 + ["28835", "56847"], herald_mode="ice", use_wind_dancer=False)
    r_none_base = v7sim.eval_campaign_stage_build(3, ns3, herald_mode="none", use_wind_dancer=False)
    r_none_her = v7sim.eval_campaign_stage_build(3, ns3 + ["28835", "56847"], herald_mode="none", use_wind_dancer=False)
    r_ice_apoc = v7sim.eval_campaign_stage_build(3, ns3 + ["38398"], herald_mode="ice", use_wind_dancer=False)
    assert r_ice_base and r_ice_her and r_none_base and r_none_her and r_ice_apoc
    assert r_ice_her["boss_dps"] > r_ice_base["boss_dps"]
    assert r_none_her["boss_dps"] == r_none_base["boss_dps"]
    assert r_none_her["clear_dps"] == r_none_base["clear_dps"]
    assert r_ice_apoc["boss_dps"] < r_ice_base["boss_dps"]

    # 2. Endgame specific Herald gating: `hoi_inc_cold` node `47027` (if Cold while HoI) or `28835` with thunder/ash/none
    early_nodes = [n for n in baseline["early"]["nodes"] if n not in {"28835", "56847", "34473"}]
    r_e_none = v7sim.eval_v7_build(
        early_nodes, "v8_ele_early", "early", baseline["early"]["supports"], herald_mode="none", detailed=True
    )
    r_e_none_h = v7sim.eval_v7_build(
        early_nodes + ["28835", "56847"],
        "v8_ele_early",
        "early",
        baseline["early"]["supports"],
        herald_mode="none",
        detailed=True,
    )
    r_e_ash = v7sim.eval_v7_build(
        early_nodes, "v8_ele_early", "early", baseline["early"]["supports"], herald_mode="ash", detailed=True
    )
    r_e_ash_h = v7sim.eval_v7_build(
        early_nodes + ["28835", "56847"],
        "v8_ele_early",
        "early",
        baseline["early"]["supports"],
        herald_mode="ash",
        detailed=True,
    )
    assert r_e_none and r_e_none_h and r_e_ash and r_e_ash_h
    assert r_e_none_h["offense"]["sustained_boss_dps"] == r_e_none["offense"]["sustained_boss_dps"]
    assert r_e_ash_h["offense"]["sustained_boss_dps"] > r_e_ash["offense"]["sustained_boss_dps"]


def test_concentrated_area_embitter_and_ladder_support_benchmarks():
    """Verify Priority-1 Concentrated Area (30% more area, 50% less AoE, 100% cost, exclusive with Vorana's Siege)
    and Embitter (1.0.0 100% cost mult, redirects all non-Cold extra gains to Cold per CalcOffence.lua:4305-4309),
    plus both exact Lv97/98 ladder benchmark support sets and round-robin anchor generation."""
    # 1. Legality & exclusivity: Concentrated Area + Vorana's Siege share `Concentrated Area` family -> MUST reject!
    with pytest.raises(ValueError):
        v7sim.build_sa_support_profile(
            ["Close Combat II", "Concentrated Area", "Vorana's Siege", "Elemental Armament II", "Efficiency II"],
            tier="late",
        )
    # Embitter 1.0.0 cost multiplier is 100% (1.00x); Concentrated Area is 100% (1.00x)
    p_emb = v7sim.build_sa_support_profile(
        ["Crescendo II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Embitter"], tier="late"
    )
    p_ch = v7sim.build_sa_support_profile(
        ["Crescendo II", "Close Combat II", "Concentrated Area", "Elemental Armament II", "Chaos Attunement"],
        tier="late",
    )
    assert p_emb["conc_area"] is True and p_emb["embitter"] is True
    assert p_emb["sup_mana_mult"] == pytest.approx(1.20 * 1.20 * 1.20, rel=1e-6)
    assert p_ch["sup_mana_mult"] == pytest.approx(1.20 * 1.20 * 1.20 * 1.20, rel=1e-6)

    # 2. Default coverage-preserving pool excludes Concentrated Area (`BUILD_PRINCIPLES.md` §1.1);
    #    explicit `allow_concentrated_area=True` includes both exact ladder sets AND Vorana+Crescendo II!
    gen_late_default = [frozenset(s) for _, s in v7sim.generate_legal_sa_support_profiles("late", max_profiles=64)]
    assert all("Concentrated Area" not in s for s in gen_late_default)
    gen_late = [
        frozenset(s)
        for _, s in v7sim.generate_legal_sa_support_profiles("late", allow_concentrated_area=True, max_profiles=64)
    ]
    assert frozenset(p_emb["supports"]) in gen_late
    assert frozenset(p_ch["supports"]) in gen_late
    assert (
        frozenset(["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Crescendo II"])
        in gen_late
    )

    # 3. Measured effects on Late: Concentrated Area boosts Boss DPS (+30% vs +25% Vorana) and cuts AoE (`inc_aoe_pct < 0`);
    #    Embitter redirects Whispers Extra Chaos + Thunder Extra Lightning to Cold -> boosts Boss DPS vs Cold-unboosted filler!
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late_rec = baseline["late"]
    nodes = late_rec.get("jewel_base_nodes", late_rec["nodes"])
    jws = [v7sim.deserialize_jewel(j) for j in late_rec["jewel_loadout"]]
    disc = late_rec.get("disconnected_nodes", ())
    late_vcfg = v7sim.V7_VARIANTS.get(late_rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    late_ext = inv_b._extract_endgame_stage_kwargs(late_rec, "late", late_vcfg)
    kw = {
        "utility_gem_lv_cap": late_ext["utility_gem_lv_cap"],
        "variant_key": late_rec["variant"],
        "tier": "late",
        "sup_key": opt.DEFAULT_SUP_BY_TIER["late"],
        "detailed": True,
        "enforce_pool_floor": False,
        "jewel_loadout": jws,
        "disconnected_nodes": disc,
        "amulet_anoint": late_rec.get("amulet_anoint", "Celestial Concoction"),
        "karui_lesson": late_rec.get("karui_lesson", "kaom"),
        "asc_overrides": late_rec.get("asc_overrides"),
        "amulet_mode": late_ext["amulet_mode"],
        "use_solar_amulet": late_ext["use_solar_amulet"],
        "weapon_base": late_ext["weapon_base"],
        "weapon_style": late_ext["weapon_style"],
        "extra_spirit_buff": late_ext["extra_spirit_buff"],
        "gear_suffix_profile": late_ext["gear_suffix_profile"],
        "rune_profile": late_ext["rune_profile"],
        "herald_mode": late_ext["herald_mode"],
        "use_wind_dancer": late_ext["use_wind_dancer"],
        "use_ghost_dance": late_ext["use_ghost_dance"],
        "clarity_tier": late_ext["clarity_tier"],
        "precision_tier": late_ext["precision_tier"],
        "use_her_decl": late_ext["use_her_decl"],
        "use_cloak": late_ext["use_cloak"],
        "utility_supports": late_ext["utility_supports"],
    }
    r_vor = v7sim.eval_v7_build(
        nodes,
        **kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Overabundance II",
        ],
    )
    r_conc = v7sim.eval_v7_build(
        nodes,
        **kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Concentrated Area",
            "Elemental Armament II",
            "Overabundance II",
        ],
    )
    r_emb = v7sim.eval_v7_build(
        nodes,
        **kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Concentrated Area",
            "Elemental Armament II",
            "Embitter",
        ],
    )
    r_noemb = v7sim.eval_v7_build(
        nodes,
        **kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Concentrated Area",
            "Elemental Armament II",
            "Dark Torture",
        ],
    )
    assert r_vor and r_conc and r_emb and r_noemb
    assert r_conc["offense"]["sustained_boss_dps"] > r_vor["offense"]["sustained_boss_dps"]
    assert r_conc["clearing"]["aoe_inc_pct"] < 0.0 < r_vor["clearing"]["aoe_inc_pct"]
    assert r_conc["sustain"]["sa_cost"] == r_vor["sustain"]["sa_cost"]  # Both 100% cost mult
    assert r_emb["sustain"]["sa_cost"] == r_noemb["sustain"]["sa_cost"]  # Embitter 100% cost mult in 1.0.0
    assert r_emb["offense"]["sustained_boss_dps"] != r_noemb["offense"]["sustained_boss_dps"]

    # 4. Anoint deduplication guard: `_pick_best_non_overlapping_anoint` NEVER picks a notable already allocated on tree!
    deep_trance_nid = v7sim._resolve_anoint_nid("Deep Trance")
    assert deep_trance_nid is not None
    nodes_with_dt = sorted(set(nodes) | {deep_trance_nid}, key=int)
    cfg_dt = {
        "utility_gem_lv_cap": late_ext["utility_gem_lv_cap"],
        "tier": "late",
        "sup": opt.DEFAULT_SUP_BY_TIER["late"],
        "anoint": "Deep Trance",
        "karui": late_rec.get("karui_lesson", "kaom"),
        "asc_overrides": late_rec.get("asc_overrides"),
        "amulet_mode": late_ext["amulet_mode"],
        "use_solar": late_ext["use_solar_amulet"],
        "weapon_base": late_ext["weapon_base"],
        "weapon_style": late_ext["weapon_style"],
        "buff": late_ext["extra_spirit_buff"],
        "gear_suffix_profile": late_ext["gear_suffix_profile"],
        "rune_profile": late_ext["rune_profile"],
        "herald_mode": late_ext["herald_mode"],
        "use_wind_dancer": late_ext["use_wind_dancer"],
        "use_ghost_dance": late_ext["use_ghost_dance"],
        "clarity_tier": late_ext["clarity_tier"],
        "precision_tier": late_ext["precision_tier"],
        "use_her_decl": late_ext["use_her_decl"],
        "use_cloak": late_ext["use_cloak"],
        "utility_supports": late_ext["utility_supports"],
        "sa_supports_override": late_ext["sa_supports_override"],
    }
    picked_an, anoint_eval = opt._pick_best_non_overlapping_anoint(
        "late", nodes_with_dt, cfg_dt, jewel_loadout=jws, disconnected_nodes=disc
    )
    assert anoint_eval is not None and picked_an and picked_an != "Deep Trance"
    assert v7sim._resolve_anoint_nid(picked_an) not in (set(nodes_with_dt) | set(disc))


def test_pob_ehp_threshold_boundaries_and_export_gate(monkeypatch) -> None:
    """Boundary tests for hard unrounded raw PoB2 TotalEHP floors (Late >= 12000, Chase > 15000)
    and gameplay-hash-bound export verification gate."""
    # 1. Exact unrounded boundary semantics
    assert ehp_gate.meets_ehp_floor("late", 11999.9999) is False
    assert ehp_gate.meets_ehp_floor("late", 12000.0) is True
    assert ehp_gate.meets_ehp_floor("late", 12000.0001) is True

    assert ehp_gate.meets_ehp_floor("chase", 14999.9999) is False
    assert ehp_gate.meets_ehp_floor("chase", 15000.0) is False  # strictly > 15000!
    assert ehp_gate.meets_ehp_floor("chase", 15000.0001) is True

    assert ehp_gate.meets_ehp_floor("late", float("nan")) is False
    assert ehp_gate.meets_ehp_floor("chase", float("inf")) is False
    assert ehp_gate.meets_ehp_floor("late", -500.0) is False

    # assert_pob_ehp_values rejects boundary misses and accepts exact passes
    with pytest.raises(ValueError, match="late"):
        ehp_gate.assert_pob_ehp_values({"late": 11999.99, "chase": 16000.0})
    with pytest.raises(ValueError, match="chase"):
        ehp_gate.assert_pob_ehp_values({"late": 12000.0, "chase": 15000.0})
    ok_vals = ehp_gate.assert_pob_ehp_values({"early": 9000.0, "mid": 11000.0, "late": 12000.0, "chase": 15000.01})
    assert ok_vals["late"] == 12000.0 and ok_vals["chase"] == 15000.01

    # 2. Gameplay content hash binding: <Notes> edits do not invalidate; any gameplay edit DOES invalidate!
    base_xml = (
        '<PathOfBuilding2><Build level="98" className="Monk" ascendClassName="Invoker">'
        '<PlayerStat stat="TotalEHP" value="18000"/></Build>'
        '<Tree><Spec title="Late" nodes="1,2,3"/></Tree>'
        '<Skills><SkillSet id="1"/></Skills>'
        '<Items><ItemSet id="1"/></Items>'
        '<Config><ConfigSet id="1"/></Config>'
        "<Notes>Initial link</Notes></PathOfBuilding2>"
    )
    notes_only_xml = base_xml.replace("Initial link", "Updated poe.ninja link").replace('value="18000"', 'value="123"')
    changed_tree_xml = base_xml.replace('nodes="1,2,3"', 'nodes="1,2,4"')
    assert ehp_gate.compute_xml_gameplay_hash(base_xml) == ehp_gate.compute_xml_gameplay_hash(notes_only_xml)
    assert ehp_gate.compute_xml_gameplay_hash(base_xml) != ehp_gate.compute_xml_gameplay_hash(changed_tree_xml)

    rec = ehp_gate.make_pob_ehp_verification_record(
        base_xml, {"early": 13000.5, "mid": 14500.25, "late": 12000.0, "chase": 15000.01}
    )
    doc = {"pob_ehp_verification": rec}
    # A cached proof cannot bypass live validation of the ten-stage format.
    if ehp_gate.has_live_pob_ehp_env():
        with pytest.raises(ValueError, match="Expected 10 <Spec> stages, found 1"):
            ehp_gate.verify_export_pob_ehp_gate(notes_only_xml, results_doc=doc, upload=False)
    with monkeypatch.context() as offline:
        offline.delenv("SEBBUILD_POB2_SRC", raising=False)
        verified = ehp_gate.verify_export_pob_ehp_gate(notes_only_xml, results_doc=doc, upload=False)
        assert verified["late"] == 12000.0 and verified["chase"] == 15000.01
        with pytest.raises(ValueError, match="hash"):
            ehp_gate.verify_export_pob_ehp_gate(changed_tree_xml, results_doc=doc, upload=False)

        bad_unlucky = {"pob_ehp_verification": {**rec, "ehp_unlucky_worst_of": 2}}
        with pytest.raises(ValueError, match="EHPUnluckyWorstOf"):
            ehp_gate.verify_export_pob_ehp_gate(base_xml, results_doc=bad_unlucky, upload=False)

    # Live publish gate rejects failing assert_fn BEFORE upload
    with pytest.raises(ValueError, match="chase"):
        ehp_gate.verify_export_pob_ehp_gate(
            base_xml,
            results_doc=doc,
            upload=True,
            assert_fn=lambda _x: {"late": 12500.0, "chase": 15000.0},
        )
    live_ok = ehp_gate.verify_export_pob_ehp_gate(
        base_xml,
        results_doc=None,
        upload=True,
        assert_fn=lambda _x: {"late": 12000.0, "chase": 15000.5},
    )
    assert live_ok["chase"] == 15000.5

    # 3. PoB2 xml.lua:9-15 strips numeric entities (&#10;&#09;): post-serialization restore must emit
    #    literal \n\t inside multiline quest Input strings, and gameplay hash must distinguish raw encodings!
    sample_cfg = (
        '<PathOfBuilding2><Build level="98"/><Tree/><Skills/><Items/>'
        '<Config><ConfigSet id="1">'
        '<Input name="questAct 2Valley of the TitansMedallion" string="30% increased Charm Charges Gained&#10;&#09;+1 Charm Slot" />'
        '<Input name="questAct 4Eye of HinekoraTribal Medicine" string="+15% of Armour also applies to Elemental Damage&#10;&#09;Gain Deflection Rating equal to 12% of Evasion Rating&#10;&#09;12% faster start of Energy Shield Recharge" />'
        "</ConfigSet></Config><Notes/></PathOfBuilding2>"
    )
    restored_cfg = inv_b._restore_pob2_quest_multiline_entities(sample_cfg)
    assert "&#10;" not in restored_cfg and "&#09;" not in restored_cfg
    assert 'string="30% increased Charm Charges Gained\n\t+1 Charm Slot"' in restored_cfg
    assert (
        'string="+15% of Armour also applies to Elemental Damage\n\tGain Deflection Rating equal to 12% of Evasion Rating\n\t12% faster start of Energy Shield Recharge"'
        in restored_cfg
    )
    spaced_cfg = restored_cfg.replace("\n\t", "  ")
    assert ehp_gate.compute_xml_gameplay_hash(restored_cfg) != ehp_gate.compute_xml_gameplay_hash(sample_cfg)
    assert ehp_gate.compute_xml_gameplay_hash(restored_cfg) != ehp_gate.compute_xml_gameplay_hash(spaced_cfg)


def test_capped_defense_ranking_prioritizes_dps_once_qualified() -> None:
    """Once pool and EHP floors are satisfied, excess tankiness must stop earning unbounded
    score so qualified candidates prioritize Boss + Clear DPS over excess ES/EV."""
    # 1. Estimator monotonicity and PoE2 mechanics (CI chaos immunity, 2x chaos damage to ES)
    e_base = v7sim.estimate_pob_default_total_ehp(
        life=2000.0, energy_shield=4800.0, armour=0.0, evade_chance=0.30, chaos_res_pct=75.0
    )
    e_more_ev = v7sim.estimate_pob_default_total_ehp(
        life=2000.0, energy_shield=4800.0, armour=0.0, evade_chance=0.45, chaos_res_pct=75.0
    )
    e_low_chaos = v7sim.estimate_pob_default_total_ehp(
        life=2000.0, energy_shield=4800.0, armour=0.0, evade_chance=0.30, chaos_res_pct=0.0
    )
    e_ci = v7sim.estimate_pob_default_total_ehp(
        life=1.0, energy_shield=6800.0, armour=0.0, evade_chance=0.30, chaos_inoculation=True
    )
    assert e_more_ev > e_base > e_low_chaos
    assert e_ci > e_low_chaos

    # 2. On an already-qualified Chase build, an offensive DPS anoint MUST outrank an excess-ES
    #    anoint (Enhanced Barrier) now that excess defense is capped!
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    chase_rec = baseline["chase"]
    nodes = chase_rec.get("jewel_base_nodes", chase_rec["nodes"])
    jws = [v7sim.deserialize_jewel(j) for j in chase_rec["jewel_loadout"]]
    disc = chase_rec.get("disconnected_nodes", ())
    chase_vcfg = v7sim.V7_VARIANTS.get(chase_rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    ext = inv_b._extract_endgame_stage_kwargs(chase_rec, "chase", chase_vcfg)
    kw = {
        "variant_key": chase_rec["variant"],
        "tier": "chase",
        "sup_key": opt.DEFAULT_SUP_BY_TIER["chase"],
        "detailed": True,
        "enforce_pool_floor": False,
        "jewel_loadout": jws,
        "disconnected_nodes": disc,
        "karui_lesson": chase_rec.get("karui_lesson", "rakiata"),
        "asc_overrides": chase_rec.get("asc_overrides"),
        "amulet_mode": ext["amulet_mode"],
        "use_solar_amulet": ext["use_solar_amulet"],
        "weapon_base": ext["weapon_base"],
        "weapon_style": ext["weapon_style"],
        "extra_spirit_buff": ext["extra_spirit_buff"],
        "gear_suffix_profile": ext["gear_suffix_profile"],
        "rune_profile": ext["rune_profile"],
        "mageblood_preset": ext["mageblood_preset"],
        "herald_mode": ext["herald_mode"],
        "use_wind_dancer": ext["use_wind_dancer"],
        "use_ghost_dance": ext["use_ghost_dance"],
        "clarity_tier": ext["clarity_tier"],
        "precision_tier": ext["precision_tier"],
        "use_her_decl": ext["use_her_decl"],
        "use_cloak": ext["use_cloak"],
        "utility_supports": ext["utility_supports"],
        "sa_supports_override": ext["sa_supports_override"],
    }
    alloc_set = set(nodes) | set(disc)
    dps_anoint = next(
        an
        for an in ("Stormcharged", "High Alert", "Pure Power", "Wild Storm", "Lightning Quick", "Struck Through")
        if v7sim._resolve_anoint_nid(an) not in alloc_set
    )
    es_anoint = next(
        an for an in ("Enhanced Barrier", "Patient Barrier") if v7sim._resolve_anoint_nid(an) not in alloc_set
    )
    r_es = v7sim.eval_v7_build(nodes, **kw, amulet_anoint=es_anoint)
    r_dps = v7sim.eval_v7_build(nodes, **kw, amulet_anoint=dps_anoint)
    assert r_es is not None and r_dps is not None
    # Verify defense score is hard-capped (< 39.0) even with huge excess pool/EHP
    assert r_es["defenses"]["def_score"] < 39.0
    assert r_dps["defenses"]["def_score"] < 39.0
    if opt.passes_hard_acceptance(r_dps, "chase") and opt.passes_hard_acceptance(r_es, "chase"):
        assert r_dps["offense"]["sustained_boss_dps"] > r_es["offense"]["sustained_boss_dps"]
        assert r_dps["score"] > r_es["score"]
        assert (r_es["defenses"]["def_score"] - r_dps["defenses"]["def_score"]) < 0.5


def test_r1_crescendo2_per_strike_as_and_mana_timing() -> None:
    """R1 regression: Crescendo II (`Crescendo_II.txt:114-117`) applies +25% increased AS on non-Final
    Strikes ONLY in BOTH Endgame Clear (incl. mana timing) AND Campaign Boss/Clear."""
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    mid_rec = baseline["mid"]
    nodes = mid_rec.get("jewel_base_nodes", mid_rec["nodes"])
    jws = [v7sim.deserialize_jewel(j) for j in mid_rec["jewel_loadout"]]
    disc = mid_rec.get("disconnected_nodes", ())
    vcfg = v7sim.V7_VARIANTS.get(mid_rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    ext = inv_b._extract_endgame_stage_kwargs(mid_rec, "mid", vcfg)
    base_kw = {
        "variant_key": mid_rec["variant"],
        "tier": "mid",
        "sup_key": opt.DEFAULT_SUP_BY_TIER["mid"],
        "detailed": True,
        "enforce_pool_floor": False,
        "jewel_loadout": jws,
        "disconnected_nodes": disc,
        "amulet_anoint": mid_rec.get("amulet_anoint"),
        "karui_lesson": mid_rec.get("karui_lesson", "kaom"),
        "asc_overrides": mid_rec.get("asc_overrides"),
        "amulet_mode": ext["amulet_mode"],
        "use_solar_amulet": ext["use_solar_amulet"],
        "weapon_base": ext["weapon_base"],
        "weapon_style": ext["weapon_style"],
        "extra_spirit_buff": "none",
        "gear_suffix_profile": ext["gear_suffix_profile"],
        "rune_profile": ext["rune_profile"],
        "herald_mode": "none",
        "use_wind_dancer": ext["use_wind_dancer"],
        "use_ghost_dance": ext["use_ghost_dance"],
        "clarity_tier": ext["clarity_tier"],
        "precision_tier": ext["precision_tier"],
        "use_her_decl": ext["use_her_decl"],
        "use_cloak": ext["use_cloak"],
        "utility_supports": ext["utility_supports"],
        "utility_gem_lv_cap": ext["utility_gem_lv_cap"],
        "use_lavianga": ext["use_lavianga"],
        "travel_map": None,
    }
    # Compare Crescendo II vs Supercritical (both Blue/Int 120% cost mult, neither grants global AS!)
    r_cresc = v7sim.eval_v7_build(
        nodes,
        **base_kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Overabundance II",
            "Crescendo II",
        ],
    )
    r_ctrl = v7sim.eval_v7_build(
        nodes,
        **base_kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Overabundance II",
            "Supercritical",
        ],
    )
    assert r_cresc is not None and r_ctrl is not None
    # Under honest Pack-TTK, Crescendo II accelerates non-Final strikes (+25% inc AS) & 4-strike combo ->
    # faster pack clear / stops swinging once pack dies (no forced post-kill swings!), and reports 4-strike rotation prose!
    assert r_cresc["clearing"]["clear_pack_ttk_s"] <= r_ctrl["clearing"]["clear_pack_ttk_s"]
    assert r_cresc["clearing"]["clear_dps"] != r_ctrl["clearing"]["clear_dps"]
    assert "4-strike combo" in r_cresc["rotation_summary"]["boss_recurring"]
    assert "3-strike combo" in r_ctrl["rotation_summary"]["boss_recurring"]

    # Campaign Act 6 Boss & Clear: Crescendo II accelerates non-Final strikes (higher paid_casts in 25s boss window!)
    act6_nodes = baseline["campaign_nodes"]["6"]
    act6_meta = (baseline.get("campaign_stage_meta") or {}).get("6") or {}
    c6_kw = {
        "asc_nodes": act6_meta.get("asc_nodes", ["9994", "25434", "23587", "44357", "63713"]),
        "dagger_base": act6_meta.get("dagger_base"),
        "weapon_style": str(act6_meta.get("weapon_style") or "ele"),
        "amulet_base": act6_meta.get("amulet_base"),
        "accessory_profile": str(act6_meta.get("accessory_profile") or "attr_life"),
        "herald_mode": str(act6_meta.get("herald_mode") or "none"),
        "use_wind_dancer": act6_meta.get("use_wind_dancer"),
        "use_ghost_dance": bool(act6_meta.get("use_ghost_dance", False)),
        "clarity_tier": int(act6_meta.get("clarity_tier", 0)),
        "enforce_sustain": False,
    }
    rc_cresc = v7sim.eval_campaign_stage_build(
        6,
        act6_nodes,
        sa_supports=["Efficiency II", "Chaos Attunement", "Overabundance II", "Crescendo II"],
        **c6_kw,
    )
    rc_base = v7sim.eval_campaign_stage_build(
        6,
        act6_nodes,
        sa_supports=["Efficiency II", "Chaos Attunement", "Overabundance II", "Supercritical"],
        **c6_kw,
    )
    assert rc_cresc is not None and rc_base is not None
    assert rc_cresc["paid_casts"]["shadow_assault"] > rc_base["paid_casts"]["shadow_assault"]


def test_r1_campaign_ice_bite2_conditional_freeze_timing(monkeypatch) -> None:
    """R1 regression: Campaign Ice Bite II (`Ice_Bite_II.txt:65-89,127-135`) grants conditional +30%
    Extra Cold ONLY after Freezing a target (6.0s Clear, 9.0s Unique Boss) — NEVER unconditional +20%."""
    from sebbuild_poe2.core import sustain_combat as sc

    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    act4_nodes = baseline["campaign_nodes"]["4"]
    act4_meta = (baseline.get("campaign_stage_meta") or {}).get("4") or {}

    # Lower poise threshold uniformly so Cold-bearing generic-rare Act 5 freezes the boss mid-fight while
    # pure Physical Act 4 (0 Cold) STILL gets strictly 0% Boss & Clear DPS from Ice Bite II!
    monkeypatch.setattr(
        M, "MONSTER_POISE_THRESHOLD_TABLE", tuple(max(1, x // 5) for x in M.MONSTER_POISE_THRESHOLD_TABLE)
    )

    # 1. Pure Physical dagger with NO Blizzard/Cold source -> 0 Cold buildup -> Ice Bite II gives 0% Boss & Clear DPS!
    # Magnified Area II is boss-neutral (AoE only, 0 boss DPS); Execute II is clear-neutral (boss Low-Life only, 0 clear DPS).
    r_phys_no_ib_boss = v7sim.eval_campaign_stage_build(
        4,
        act4_nodes,
        asc_nodes=["9994", "23415", "8143"],  # Grace only (no Cold!)
        sa_supports=["Efficiency II", "Close Combat I", "Elemental Armament II", "Magnified Area II"],
        dagger_base=act4_meta.get("dagger_base"),
        weapon_style="phys",
        amulet_base=act4_meta.get("amulet_base"),
        accessory_profile="attr_life",
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        enforce_sustain=False,
    )
    r_phys_no_ib_clear = v7sim.eval_campaign_stage_build(
        4,
        act4_nodes,
        asc_nodes=["9994", "23415", "8143"],
        sa_supports=["Efficiency II", "Close Combat I", "Elemental Armament II", "Execute II"],
        dagger_base=act4_meta.get("dagger_base"),
        weapon_style="phys",
        amulet_base=act4_meta.get("amulet_base"),
        accessory_profile="attr_life",
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        enforce_sustain=False,
    )
    r_phys_ib = v7sim.eval_campaign_stage_build(
        4,
        act4_nodes,
        asc_nodes=["9994", "23415", "8143"],
        sa_supports=["Efficiency II", "Close Combat I", "Elemental Armament II", "Ice Bite II"],
        dagger_base=act4_meta.get("dagger_base"),
        weapon_style="phys",
        amulet_base=act4_meta.get("amulet_base"),
        accessory_profile="attr_life",
        herald_mode="none",
        use_wind_dancer=False,
        use_ghost_dance=False,
        enforce_sustain=False,
    )
    assert r_phys_no_ib_boss is not None and r_phys_no_ib_clear is not None and r_phys_ib is not None
    assert r_phys_ib["boss_dps"] == r_phys_no_ib_boss["boss_dps"]
    assert r_phys_ib["clear_dps"] == r_phys_no_ib_clear["clear_dps"]

    # 2. Cold-bearing Ele dagger + Blizzard -> freezes Boss mid-fight -> Ice Bite II grants conditional +30% Extra Cold!
    # Use Magnified Area II as boss-neutral 4th support (0 boss DPS / identical Shade limit).
    act5_nodes = baseline["campaign_nodes"]["5"]
    act5_meta = (baseline.get("campaign_stage_meta") or {}).get("5") or {}
    r_cold_no_ib = v7sim.eval_campaign_stage_build(
        5,
        act5_nodes,
        asc_nodes=["9994", "25434", "23587", "44357", "63713"],
        sa_supports=["Efficiency II", "Cold Attunement", "Elemental Armament II", "Magnified Area II"],
        dagger_base=act5_meta.get("dagger_base"),
        weapon_style="ele",
        amulet_base=act5_meta.get("amulet_base"),
        accessory_profile="attr_life",
        herald_mode="ice",
        use_wind_dancer=False,
        use_ghost_dance=False,
        enforce_sustain=False,
    )
    r_cold_ib = v7sim.eval_campaign_stage_build(
        5,
        act5_nodes,
        asc_nodes=["9994", "25434", "23587", "44357", "63713"],
        sa_supports=["Efficiency II", "Cold Attunement", "Elemental Armament II", "Ice Bite II"],
        dagger_base=act5_meta.get("dagger_base"),
        weapon_style="ele",
        amulet_base=act5_meta.get("amulet_base"),
        accessory_profile="attr_life",
        herald_mode="ice",
        use_wind_dancer=False,
        use_ghost_dance=False,
        enforce_sustain=False,
    )
    assert r_cold_no_ib is not None and r_cold_ib is not None
    assert r_cold_ib["boss_dps"] > r_cold_no_ib["boss_dps"] * 1.02

    # 3. Exact Unique Boss freeze timing via shared AilmentTracker: 0 buff pre-freeze, exact 9.0s (+50% more duration) on freeze!
    ail = v7sim.AilmentTracker(
        ailment_threshold=4560.0,
        poise_threshold=5697.0,
        boss_poise_mult=18.78,
        has_ice_bite2=True,
        ice_bite_source_skill="shadow_assault",
    )
    flags = sc.HitSourceFlags(is_player=True, source_skill="shadow_assault")
    ail._on_hit_group_pos(
        1.0, 1, 10000.0, 10000.0, 0.0, 0.0, 0.0, flags, False, True, 0.5, None, False, "shadow_assault"
    )
    assert ail.ice_bite_until_t < 0.0  # Not frozen yet -> no Ice Bite buff!
    ail._on_hit_group_pos(
        2.5, 1, 200000.0, 200000.0, 0.0, 0.0, 0.0, flags, False, True, 0.5, None, False, "shadow_assault"
    )
    assert abs(ail.ice_bite_until_t - 11.5) < 1e-6  # Exact 2.5 + 9.0s Unique freeze duration!


def test_r1_single_count_skill_scoped_aoe_in_clear() -> None:
    """R1 regression: Concentrated Area (50% less AoE) penalizes SA+Shades ONCE inside Clear sim
    (no second `sa_aoe_mult**0.35` penalty in clear_score) and NEVER leaks onto EE Clear DPS."""
    import math

    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late_rec = baseline["late"]
    nodes = late_rec.get("jewel_base_nodes", late_rec["nodes"])
    jws = [v7sim.deserialize_jewel(j) for j in late_rec["jewel_loadout"]]
    disc = late_rec.get("disconnected_nodes", ())
    vcfg = v7sim.V7_VARIANTS.get(late_rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    ext = inv_b._extract_endgame_stage_kwargs(late_rec, "late", vcfg)
    # Enable EE explicitly to verify EE clear DPS is unaffected by SA-only Concentrated Area!
    asc_ee = {
        "use_blizzard": True,
        "use_sunder": True,
        "use_ee": True,
        "use_grace": True,
        "use_unbound": False,
        "use_thunder": False,
        "use_protect": False,
        "use_meditate": False,
    }
    common_kw = {
        "utility_gem_lv_cap": ext["utility_gem_lv_cap"],
        "variant_key": late_rec["variant"],
        "tier": "late",
        "sup_key": opt.DEFAULT_SUP_BY_TIER["late"],
        "detailed": True,
        "enforce_pool_floor": False,
        "jewel_loadout": jws,
        "disconnected_nodes": disc,
        "amulet_anoint": late_rec.get("amulet_anoint"),
        "karui_lesson": late_rec.get("karui_lesson", "kaom"),
        "asc_overrides": asc_ee,
        "amulet_mode": ext["amulet_mode"],
        "use_solar_amulet": ext["use_solar_amulet"],
        "weapon_base": ext["weapon_base"],
        "weapon_style": ext["weapon_style"],
        "extra_spirit_buff": "none",
        "gear_suffix_profile": ext["gear_suffix_profile"],
        "rune_profile": ext["rune_profile"],
        "herald_mode": "none",
        "use_wind_dancer": ext["use_wind_dancer"],
        "use_ghost_dance": ext["use_ghost_dance"],
        "clarity_tier": ext["clarity_tier"],
        "precision_tier": ext["precision_tier"],
        "use_her_decl": ext["use_her_decl"],
        "use_cloak": ext["use_cloak"],
        "utility_supports": ext["utility_supports"],
    }
    r_conc = v7sim.eval_v7_build(
        nodes,
        **common_kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Concentrated Area",
            "Elemental Armament II",
            "Overabundance II",
        ],
    )
    r_exec = v7sim.eval_v7_build(
        nodes,
        **common_kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Embitter",
            "Elemental Armament II",
            "Overabundance II",
        ],
    )
    assert r_conc is not None and r_exec is not None
    # 1. Exact unified clear_score formula (`core.scoring`, 30% Clearing weight at scale=100.0; NO second AoE exponent!)
    cl_dps = float(r_conc["clearing"]["clear_dps"])
    expected_clear_score = 100.0 * 0.30 * math.log(max(1.0, cl_dps))
    assert abs(float(r_conc["clearing"]["clear_score"]) - expected_clear_score) < 0.05
    # 2. SA-only Concentrated Area must NOT reduce Elemental Expression per-hit damage or global AoE radius!
    assert abs(float(r_conc["clearing"]["ee_clear_hit"]) - float(r_exec["clearing"]["ee_clear_hit"])) < 1.0
    assert abs(float(r_conc["clearing"]["ee_clear_radius_m"]) - float(r_exec["clearing"]["ee_clear_radius_m"])) < 1e-6


def test_r1_early_to_mid_asc_respec_accounting_and_tag_reconciliation() -> None:
    """R1 regression: Early -> Mid respec MUST include ascendancy removals in optimizer AND builder,
    and finalist socket tags must reflect actual socket counts (no stale `_3sock` on 5 sockets)."""
    # 1. `_calc_early_to_mid_respec` counts reg_removed + travel_flips + asc_removed
    early_asc = ["9994", "25434", "23587", "29133", "64031", "23415", "8143"]
    mid_asc = ["9994", "17268", "7621", "44357", "63713", "23415", "8143"]  # drops 25434, 23587, 29133, 64031 = 4 asc!
    attr_nodes = sorted(v10.ATTR_NODES, key=int)[:5]
    res = opt._calc_early_to_mid_respec(
        early_nodes=[*attr_nodes, "62230", "17372"],
        early_disc=[],
        early_asc=early_asc,
        mid_nodes=[*attr_nodes, "62230", "34324"],  # 1 reg removed ("17372")
        mid_disc=[],
        mid_asc=mid_asc,
        tmap_7={n: "dex" for n in attr_nodes},
        tmap_8={n: "int" for n in attr_nodes},  # 5 travel flips
    )
    assert res["reg_removed"] == 1
    assert res["travel_flips"] == 5
    assert res["asc_removed"] == 4
    assert res["asc_removed_ids"] == ["23587", "25434", "29133", "64031"]
    assert res["total"] == 10  # 1 + 5 + 4

    # 2. `builder.compute_stage_transitions` includes asc_removed in the audit total, outside the short guide.
    dummy_stages = [
        {
            "stage": 7,
            "reg_nodes": [*attr_nodes, "62230", "17372"],
            "disconnected_nodes": [],
            "asc_nodes": early_asc,
            "travel_map": {n: "dex" for n in attr_nodes},
        },
        {
            "stage": 8,
            "reg_nodes": [*attr_nodes, "62230", "34324"],
            "disconnected_nodes": [],
            "asc_nodes": mid_asc,
            "travel_map": {n: "int" for n in attr_nodes},
        },
    ]
    trs = inv_b.compute_stage_transitions(dummy_stages)
    assert trs[8] == {
        "reg_removed": 1,
        "travel_flips": 5,
        "asc_removed": 4,
        "ws_reassignments": 0,
        "total": 10,
    }
    desc8 = inv_b.stage_description(8, {8: 1}, stage_transitions=trs)
    assert all(term not in desc8 for term in ("ascendancy swaps", "travel flips", "passive removals"))

    # 3. Socket tag reconciliation prevents stale `_3sock` labels on 5-socket finalists!
    assert opt._reconcile_socket_tag("best_nograce_3sock", 5, force_min_sockets=3) == "best_nograce_5sock_min3"
    assert opt._reconcile_socket_tag("best_nograce_3sock", 3, force_min_sockets=3) == "best_nograce_3sock"
    assert opt._reconcile_socket_tag("best_nograce_0sock", 0) == "best_nograce_0sock"
    assert opt._reconcile_socket_tag("best_overall", 5) == "best_overall"


def test_r1_special_variant_hard_gate_distinction_and_post_jewel_benchmark_dominance(monkeypatch) -> None:
    """R1 regression:
    1) Special-variant audit MUST distinguish price-only break-even from hard stage acceptance and
       never mark a pool/OOM-failing variant as `is_verified_affordable_win=True`.
    2) Post-jewel SA support + suffix co-optimization MUST integrate legal benchmark & 1-swap sets so
       no passing benchmark strictly outscores the selected support configuration.
    """
    from sebbuild_poe2.core import special_variants as sv

    orig_gen_sups = v7sim.generate_legal_sa_support_profiles
    pre_gen = orig_gen_sups("mid", weapon_style="triple_ele", include_rakiata=False, max_profiles=4)
    monkeypatch.setattr(
        v7sim,
        "generate_legal_sa_support_profiles",
        lambda *a, **kw: pre_gen[: min(len(pre_gen), int(kw.get("max_profiles", 4)))],
    )
    orig_get_cands = sv.get_candidates_for_build
    monkeypatch.setattr(
        sv,
        "get_candidates_for_build",
        lambda b, t, **kw: tuple(lst[:2] for lst in orig_get_cands(b, t, **kw)),
    )
    orig_bench = opt._benchmark_sa_support_sets

    def _slim_bench(t: str):
        rows = orig_bench(t)
        non_ca = [r for r in rows if "Concentrated Area" not in r[1]][:2]
        ca = [r for r in rows if "Concentrated Area" in r[1]][:1]
        return non_ca + ca

    monkeypatch.setattr(opt, "_benchmark_sa_support_sets", _slim_bench)
    keep_gems = {
        "Efficiency II",
        "Close Combat II",
        "Elemental Armament II",
        "Rapid Attacks II",
        "Ice Bite II",
        "Concentrated Area",
        "Overabundance II",
        "Crescendo II",
        "Magnified Area II",
    }
    for _, _bs in _slim_bench("mid"):
        keep_gems.update(_bs)
    for _, _gs in pre_gen:
        keep_gems.update(_gs)
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    mid_rec = baseline["mid"]
    keep_gems.update(mid_rec.get("supports_list") or ())
    keep_gems.update(mid_rec.get("sa_supports_override") or ())
    monkeypatch.setattr(
        v7sim,
        "SA_SUPPORT_CATALOG",
        {k: v for k, v in v7sim.SA_SUPPORT_CATALOG.items() if k in keep_gems},
    )
    monkeypatch.setattr(opt, "_REOPT_SUFFIX_PROFILES", ("balanced", "mana_leech_ring", "dual_leech_regen", "helm_ruin"))
    sv_ev = opt.evaluate_stage_special_variants_evidence("mid", mid_rec)
    for bucket in ("verified_affordable_supported", "supported_what_if_unpriced_or_overbudget"):
        for row in sv_ev[bucket]:
            if not row.get("passes_hard_acceptance"):
                assert row.get("rejection_reason"), f"Missing rejection_reason on failed variant {row['variant_id']}"
                assert row.get("is_accepted_verified_win") is False or row.get("mechanism") == "orb_of_sacrifice"
                be = row.get("break_even") or row.get("break_even_median")
                if be is not None:
                    assert be["is_verified_affordable_win"] is False
                    assert be["is_accepted_verified_win"] is False
                    assert str(be["verdict"]).startswith("rejected_hard_gate:")

    # Post-jewel support co-optimization on Mid tree/jewels starting from a suboptimal support set MUST beat it
    # and match or beat every passing candidate in `evaluate_stage_ladder_support_benchmark`!
    nodes = mid_rec.get("jewel_base_nodes", mid_rec["nodes"])
    jws = [v7sim.deserialize_jewel(j) for j in mid_rec["jewel_loadout"]]
    disc = mid_rec.get("disconnected_nodes", ())
    vcfg = v7sim.V7_VARIANTS.get(mid_rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    ext = inv_b._extract_endgame_stage_kwargs(mid_rec, "mid", vcfg)
    subopt_cfg = {
        "tier": "mid",
        "sup": opt.DEFAULT_SUP_BY_TIER["mid"],
        "anoint": mid_rec.get("amulet_anoint"),
        "karui": mid_rec.get("karui_lesson", "kaom"),
        "asc_overrides": mid_rec.get("asc_overrides"),
        "asc_nodes": mid_rec.get("asc_nodes"),
        "ascendancy": mid_rec.get("ascendancy"),
        "amulet_mode": ext["amulet_mode"],
        "use_solar": ext["use_solar_amulet"],
        "weapon_base": ext["weapon_base"],
        "oh_weapon_base": ext.get("oh_weapon_base"),
        "weapon_style": ext["weapon_style"],
        "campaign_choices": mid_rec.get("campaign_choices"),
        "buff": ext["extra_spirit_buff"],
        "gear_suffix_profile": ext["gear_suffix_profile"],
        "rune_profile": ext["rune_profile"],
        "mageblood_preset": ext["mageblood_preset"],
        "special_variant": ext["special_variant"],
        "special_variant_removed_affix_index": ext["special_variant_removed_affix_index"],
        "herald_mode": ext["herald_mode"],
        "use_wind_dancer": ext["use_wind_dancer"],
        "use_ghost_dance": ext["use_ghost_dance"],
        "clarity_tier": ext["clarity_tier"],
        "precision_tier": ext["precision_tier"],
        "use_her_decl": ext["use_her_decl"],
        "use_cloak": ext["use_cloak"],
        "utility_supports": ext["utility_supports"],
        "use_lavianga": ext["use_lavianga"],
        "utility_gem_lv_cap": ext["utility_gem_lv_cap"],
        "shroud_gem_lv_cap": ext.get("shroud_gem_lv_cap"),
        "use_volatile_shades": ext.get("use_volatile_shades"),
        "clear_skill_mode": ext["clear_skill_mode"],
        "bon_supports_override": mid_rec.get("bon_supports"),
        "bon_quality": ext["bon_quality"],
        "use_mana_remnants": bool(ext.get("use_mana_remnants", False)),
        "mana_remnants_supports": ext.get("mana_remnants_supports"),
        "asc_nodes_override": mid_rec.get("asc_nodes"),
        "use_despair": bool(mid_rec.get("use_despair", False)),
        "itb_supports": mid_rec.get("itb_supports"),
        "archon_supports": mid_rec.get("archon_supports"),
        "lucid_flame": str(mid_rec.get("lucid_flame") or "purple"),
        "threads_of_chaos": str(mid_rec.get("threads_of_chaos") or "none"),
        "use_withering_presence": bool(mid_rec.get("use_withering_presence", False)),
        "ee_prof": mid_rec.get("ee_support_profile"),
        "travel_map": mid_rec.get("travel_map"),
        "sa_supports_override": [
            "Efficiency II",
            "Close Combat II",
            "Elemental Armament II",
            "Rapid Attacks II",
            "Ice Bite II",
        ],
    }
    best_cfg, best_res, reopt_ev = opt._reoptimize_finalist_sa_supports_and_suffixes(
        "mid",
        nodes,
        subopt_cfg,
        jewel_loadout=jws,
        disconnected_nodes=disc,
        travel_map=mid_rec.get("travel_map"),
        allow_concentrated_area=False,
    )
    assert best_res is not None and opt.passes_hard_acceptance(best_res, "mid")
    assert reopt_ev["candidates_screened"] >= 20
    # Verify NO passing COVERAGE-PRESERVING benchmark beats the co-optimized configuration,
    # and default selection never auto-adopts Concentrated Area (`BUILD_PRINCIPLES.md` §1.1)!
    assert "Concentrated Area" not in best_res["supports_list"]
    rec_after = {
        **mid_rec,
        "supports": str(best_res.get("supports") or "custom_sa"),
        "supports_list": list(best_res["supports_list"]),
        "sa_supports_override": list(best_res["supports_list"]),
        "gear_suffix_profile": best_cfg["gear_suffix_profile"],
        "utility_supports": dict(best_res.get("utility_supports") or best_cfg.get("utility_supports") or {}),
    }
    bench_after = opt.evaluate_stage_ladder_support_benchmark("mid", rec_after, travel_map=mid_rec.get("travel_map"))
    assert bench_after["winner_effective_area_mult"] >= 1.0
    assert any(b.get("uses_concentrated_area") for b in bench_after["candidates"])
    for brow in bench_after["candidates"]:
        if (
            brow.get("valid")
            and brow.get("coverage_policy") == "coverage_preserving_mapping_default"
            and brow.get("passes_hard_acceptance")
            and len(brow.get("supports") or ()) == len(best_res["supports_list"])
        ):
            assert float(brow["score_delta"]) <= 1e-3, (
                f"Coverage-preserving benchmark {brow['name']} beat co-optimized winner by {brow['score_delta']}"
            )


def test_r2_vorana_aoe_strictly_scoped_to_shadow_assault_not_ee_or_heralds() -> None:
    """R2 regression: Vorana's Siege (`Voranas_Siege.txt:57-66, 110-113`) +35% inc AoE MUST apply
    strictly to Shadow Assault & its Shades ONLY — NEVER leaking into Elemental Expression or Heralds."""
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    late_rec = baseline["late"]
    nodes = late_rec.get("jewel_base_nodes", late_rec["nodes"])
    jws = [v7sim.deserialize_jewel(j) for j in late_rec["jewel_loadout"]]
    disc = late_rec.get("disconnected_nodes", ())
    vcfg = v7sim.V7_VARIANTS.get(late_rec["variant"], v7sim.V7_VARIANTS["v8_ele_honed"])
    ext = inv_b._extract_endgame_stage_kwargs(late_rec, "late", vcfg)
    common_kw = {
        "utility_gem_lv_cap": ext["utility_gem_lv_cap"],
        "variant_key": late_rec["variant"],
        "tier": "late",
        "sup_key": opt.DEFAULT_SUP_BY_TIER["late"],
        "detailed": True,
        "enforce_pool_floor": False,
        "jewel_loadout": jws,
        "disconnected_nodes": disc,
        "amulet_anoint": late_rec.get("amulet_anoint"),
        "karui_lesson": late_rec.get("karui_lesson", "kaom"),
        "asc_overrides": {
            "use_blizzard": True,
            "use_sunder": True,
            "use_ee": True,
            "use_grace": True,
            "use_unbound": False,
            "use_thunder": False,
            "use_protect": False,
            "use_meditate": False,
        },
        "amulet_mode": ext["amulet_mode"],
        "use_solar_amulet": ext["use_solar_amulet"],
        "weapon_base": ext["weapon_base"],
        "weapon_style": ext["weapon_style"],
        "extra_spirit_buff": "none",
        "gear_suffix_profile": ext["gear_suffix_profile"],
        "rune_profile": ext["rune_profile"],
        "herald_mode": "ice",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "clarity_tier": ext["clarity_tier"],
        "precision_tier": ext["precision_tier"],
        "use_her_decl": False,
        "use_cloak": False,
        "utility_supports": ext["utility_supports"],
    }
    r_vor = v7sim.eval_v7_build(
        nodes,
        **common_kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Crescendo II",
        ],
    )
    r_ctrl = v7sim.eval_v7_build(
        nodes,
        **common_kw,
        sa_supports_override=[
            "Efficiency II",
            "Close Combat II",
            "Embitter",
            "Elemental Armament II",
            "Crescendo II",
        ],
    )
    assert r_vor is not None and r_ctrl is not None
    # Vorana's Siege adds exact +35% inc AoE to Shadow Assault
    assert abs((float(r_vor["clearing"]["aoe_inc_pct"]) - float(r_ctrl["clearing"]["aoe_inc_pct"])) - 35.0) < 0.2
    # Vorana's Siege MUST NOT inflate unrelated Elemental Expression per-hit damage/radius or Herald of Ice hit!
    assert abs(float(r_vor["clearing"]["ee_clear_hit"]) - float(r_ctrl["clearing"]["ee_clear_hit"])) < 1.0
    assert abs(float(r_vor["clearing"]["ee_clear_radius_m"]) - float(r_ctrl["clearing"]["ee_clear_radius_m"])) < 1e-6
    assert abs(float(r_vor["clearing"]["herald_ice_hit"]) - float(r_ctrl["clearing"]["herald_ice_hit"])) < 1.0


def test_invoker_share_caches_verified_chase_ehp() -> None:
    import json
    import xml.etree.ElementTree as ET

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())
    proof = doc["pob_ehp_verification"]
    saved = (P.INVOKER_POB_DIR / "invoker.xml").read_text()
    assert ehp_gate.compute_xml_gameplay_hash(saved) == proof["gameplay_sha256"]
    published = inv_b.verified_share_xml(saved, doc, upload=False)
    for xml in (saved, published):
        stats = ET.fromstring(xml).findall("./Build/PlayerStat[@stat='TotalEHP']")
        assert len(stats) == 1
        assert float(stats[0].attrib["value"]) == pytest.approx(proof["unrounded_total_ehp"]["chase"], abs=1e-6)


def test_r2_stage_descriptions_derive_strictly_from_exported_reservations() -> None:
    """R2 regression: builder stage descriptions & flask notes must derive from actual exported
    reservations/skills — never emitting Herald of Ice or Wind Dancer notes when unreserved."""
    pack = inv_b.assemble_invoker_pack()
    res_by_stage = pack["res_by_stage"]
    respec_counts = pack["respec_counts"]
    trs = pack["stage_transitions"]
    for sd in pack["stages_data"]:
        s = sd["stage"]
        sbar_names = {sk for sk, _, _ in sd["sbar"]}
        desc = inv_b.stage_description(
            s,
            respec_counts,
            res_stage=res_by_stage.get(s),
            stage_transitions=trs,
            sbar=sd["sbar"],
            asc_nodes=sd["asc_nodes"],
        )
        if "Herald of Ice" not in sbar_names:
            assert "Herald of Ice" not in desc and "HoI" not in desc, (
                f"Stage {s} description falsely mentions Herald of Ice: {desc}"
            )
        if "Wind Dancer" not in sbar_names and s != 10:
            assert "Wind Dancer" not in desc and "Wind" not in desc, (
                f"Stage {s} description falsely mentions Wind Dancer: {desc}"
            )
        assert "{Spirit:}" not in desc and "{Auras:}" not in desc, (
            f"Stage {s} description must not duplicate Spirit/Auras panel: {desc}"
        )
        # Multi-set Chase lists every exported skill explicitly across Set I / Set II / Set I+II
        if s == 10 and "Elemental Conflux" in sbar_names:
            assert "Elemental Conflux" in desc
    # Reserved Wind Dancer appears in multi-set Chase's Set I+II assignment row when exported.
    sd10 = next(sd for sd in pack["stages_data"] if sd["stage"] == 10)
    sbar_with_wd = [*sd10["sbar"], ("Wind Dancer", ["Blind II"], "test")]
    desc_with_wd = inv_b.stage_description(
        10,
        respec_counts,
        res_stage=res_by_stage[10],
        stage_transitions=trs,
        sbar=sbar_with_wd,
        asc_nodes=sd10["asc_nodes"],
    )
    assert "Wind Dancer" in next(ln for ln in desc_with_wd.splitlines() if "{Set I+II:}" in ln)


def test_r2_canonical_support_key_and_notes_derive_from_supports_list_not_stale_key() -> None:
    """Canonical support keys and exported links follow supports_list, even with a stale key."""
    import json

    from sebbuild_poe2.invoker import budget as inv_budget

    # 1. Canonical support key never preserves stale 'eff2' when Efficiency II is absent
    k_exec = v7sim.canonical_sa_support_key(
        ["Close Combat II", "Overabundance II", "Elemental Armament II", "Execute II", "Ice Bite II"],
        tier="mid",
        preferred_key="v10_early_eff2_cc2_ea2_over2_ib2",
    )
    assert "eff" not in k_exec.lower()
    assert "exec2" in k_exec.lower()

    # Support details live on the actual skill, not in the short guide.
    for key, replacement in (("stale_eff2", "Execute II"), ("custom", "Efficiency II")):
        supports = [replacement, "Close Combat II", "Overabundance II", "Elemental Armament II", "Crescendo II"]
        row = dict(
            json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]["late"], supports=key, supports_list=supports
        )
        bar = inv_b.stage_skill_bar(9, res_stage=row)
        assert next(sups for skill, sups, _ in bar if skill == "Shadow Assault") == supports
        assert "Efficiency" not in inv_b.stage_description(9, {}, res_stage=row, sbar=bar)

    # 3. Committed invoker_results.json canonical keys match supports_list & whole-build budget gates pass (Early 5D, Mid 6D, Late 25D)
    import inspect

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    for tk in ("early", "mid", "late", "chase"):
        rec = doc[tk]
        assert rec["supports"] == v7sim.canonical_sa_support_key(rec["supports_list"], tier=tk)
        if "Efficiency II" not in rec["supports_list"] and "Efficiency I" not in rec["supports_list"]:
            assert "eff" not in rec["supports"].lower()
    pack = inv_b.assemble_invoker_pack()
    prov_by_tier: dict[str, float] = {}
    for tk, target_div in (("early", 5.0), ("mid", 6.0), ("late", 25.0)):
        aud = pack["whole_build_budget_audits"][tk]
        ev_aud = doc["search_evidence"][tk]["whole_build_budget_audit"]
        assert aud["target_whole_build_div"] == target_div
        assert aud["passes_whole_build_budget_gate"], aud["budget_gate_reason"]
        assert aud["unknown_slot_count"] >= 10  # Never treats rare gear/flasks/charms as 0 Div
        # Must explicitly distinguish provisional per-slot shopping ceilings from verified 0-unknown passes!
        assert aud["whole_build_verification_status"] == "provisional_subtotal_with_unpriced_shopping_ceilings"
        assert aud["is_verified_whole_build_pass"] is False
        assert all(
            u["price_status"] == "unverified_shopping_ceiling" and u["shopping_ceiling_div"] > 0.0
            for u in aud["unknown_items"]
        )
        assert (
            abs(
                aud["known_total_div"]
                + aud["unpriced_shopping_ceiling_total_div"]
                - aud["provisional_whole_build_ceiling_div"]
            )
            < 1e-3
        )
        assert aud["provisional_whole_build_ceiling_div"] <= target_div + 1e-6
        # Fresh builder audit prices all Lv1..20 uncut gems (PR 2 Lv<=17 fix): verified total >= pre-PR2 snapshot
        # while provisional ceiling stays <= target_div (already asserted above).
        assert aud["known_total_div"] >= ev_aud["known_total_div"] - 1e-3
        # The budget must not erase otherwise eligible premium options
        # when the winning record came directly from an incumbent replay.
        evidence = doc["search_evidence"][tk]
        premium = evidence["premium_alternatives"]
        assert isinstance(premium, list)
        comparison = evidence["clear_architecture_comparison"]
        if any(
            row
            and row.get("valid")
            and row["passes_hard_acceptance"]
            and row["passes_herald_gate"]
            and row["coverage_preserved"]
            and (row["provisional_whole_build_ceiling_div"] or 0) > target_div
            for row in [*comparison["architectures"], comparison["best_unbudgeted_alternative"]]
        ):
            assert len(premium) >= 1, tk
        assert all(row["tier"] == tk and row["label"] for row in premium)
        # Verify verified + modeled == known without double counting
        assert abs((aud["verified_total_div"] + aud["modeled_total_div"]) - aud["known_total_div"]) < 1e-3
        prov_by_tier[tk] = float(aud["provisional_whole_build_ceiling_div"])
    assert prov_by_tier["early"] < prov_by_tier["mid"] < prov_by_tier["late"], (
        f"Non-monotonic provisional whole-build ceilings: {prov_by_tier}"
    )

    # 4. Verify checked-in optimizer wires whole-build budget refinement directly inside optimize_full_v10_pack
    opt_src = inspect.getsource(opt.optimize_full_v10_pack)
    assert "refine_pack_for_whole_build_budgets(" in opt_src
    # And verified_whole_build_pass ONLY triggers when unknown_slot_count == 0
    zero_unk_aud = inv_budget.audit_stage_whole_build_budget(
        "mid",
        items=[],
        jewels=[],
        sbar=[],
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=True,
    )
    assert zero_unk_aud["unknown_slot_count"] >= 2  # LifeFlask + Charms are always accounted for
    assert zero_unk_aud["is_verified_whole_build_pass"] is False


def test_direct_player_vs_shade_echo_attribution_and_no_double_counting():
    """Steady-state Boss DPS must partition cleanly into player + Shade Dash echoes + EE without double counting."""
    import json

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    for tk in ("early", "mid", "late", "chase"):
        rec = doc[tk]
        r = opt._eval_endgame_record_on_tmap(rec, tk, travel_map=rec.get("travel_map"))
        assert r is not None
        off = r["offense"]
        boss = r["bossing"]
        sust = int(off["sustained_boss_dps"])
        p_dps = int(boss["player_dps"])
        sh_dps = int(boss["shade_echo_dps"])
        ee_dps = int(boss["ee_boss_dps"])
        vol_dps = int(boss.get("volatile_shades_boss_dps", 0))
        dot_dps = round(float((r.get("monk_open_diag") or {}).get("dot_dps", 0.0)))
        meta_dps = round(float((r.get("monk_open_diag") or {}).get("meta_comet_boss_dps", 0.0)))
        choir_dps = round(float((r.get("monk_open_diag") or {}).get("choir_bolt_dps", 0.0)))
        extra_asc_dps = round(float((r.get("monk_open_diag") or {}).get("extra_asc_boss_dps", 0.0)))
        assert p_dps == int(off["player_boss_dps"])
        assert sh_dps == int(off["shade_echo_boss_dps"])
        assert vol_dps == int(off.get("volatile_shades_boss_dps", 0))
        # Exact partition identity within integer rounding tolerance (<= 4 DPS)
        assert abs((p_dps + sh_dps + ee_dps + vol_dps + dot_dps + meta_dps + choir_dps + extra_asc_dps) - sust) <= 4, (
            tk,
            p_dps,
            sh_dps,
            ee_dps,
            vol_dps,
            dot_dps,
            meta_dps,
            choir_dps,
            extra_asc_dps,
            sust,
        )
        # Share percentages sum to ~100% (including Ignite/DoT share when 59451 is not allocated)
        share_sum = (
            float(boss["player_share_pct"])
            + float(boss["shade_echo_share_pct"])
            + float(boss["ee_share_pct"])
            + float(boss.get("volatile_shades_share_pct", 0.0))
            + (100.0 * dot_dps / max(1, sust))
        )
        assert abs(share_sum - 100.0) <= 0.25, (tk, share_sum)
        # Shade Dash echoes are a real measured contribution (> 50% of sustained Boss DPS on Dual Dagger)
        assert sh_dps > p_dps > 0
        assert boss["ss_player_swings"] > 0 and boss["ss_final_strikes"] > 0 and boss["ss_shade_dash_echoes"] > 0
        assert isinstance(r.get("rotation_summary"), dict) and r["rotation_summary"]["boss_opener"]
        assert r["rotation_summary"]["weapon_swaps"] == 0 and r["rotation_summary"]["gem_swaps"] == 0


def test_blade_of_night_clear_mechanics_conc_area_gate_and_export_parity(monkeypatch):
    """Blade of Night clear uses Priority-1 tables, 0 blanket multipliers, gates Concentrated Area, and exports 1-to-1."""
    import json

    orig_bench = opt._benchmark_sa_support_sets
    monkeypatch.setattr(
        opt,
        "_benchmark_sa_support_sets",
        lambda t: (
            [r for r in orig_bench(t) if "Concentrated Area" in r[1]][:2]
            + [r for r in orig_bench(t) if "Concentrated Area" not in r[1]][:1]
        ),
    )

    monkeypatch.setattr(
        opt,
        "_CLEAR_ARCH_BON_SETS",
        (
            opt._CLEAR_ARCH_BON_SETS[0],
            opt._CLEAR_ARCH_BON_SETS[10],
            opt._CLEAR_ARCH_BON_SETS[14],
            opt._CLEAR_ARCH_BON_SETS[21],
        ),
    )

    # Priority-1 table verification (Blade_of_Night.txt / GGPK act_int.lua)
    assert abs(v10.BON_AD[20] - 1.72) < 1e-6
    assert abs(v10.GRASP_AD[20] - 1.02) < 1e-6
    assert v10.BON_MANA[20] == 42
    assert abs(v10.BON_AD[34] - 3.40) < 1e-6
    assert abs(v10.GRASP_AD[34] - 2.89) < 1e-6
    assert v10.BON_MANA[34] == 113
    assert abs(v10.BON_AD[40] - 4.55) < 1e-6

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    chase = dict(doc["chase"])
    sa_wide_sups = [
        "Vorana's Siege" if s == "Concentrated Area" else s
        for s in (chase.get("supports_list") or chase.get("sa_supports_override") or ())
    ]
    chase_sa = dict(
        chase,
        clear_skill_mode="shadow_assault",
        use_wb_glory_battery=False,
        bon_supports_override=None,
        bon_supports=[],
        bon_quality=0,
        sa_supports_override=sa_wide_sups,
        supports_list=sa_wide_sups,
    )

    # Under default Shadow Assault clear, Concentrated Area MUST remain ineligible for selection
    bench_sa = opt.evaluate_stage_ladder_support_benchmark("chase", chase_sa, travel_map=None)
    conc_rows_sa = [row for row in bench_sa["candidates"] if row.get("uses_concentrated_area")]
    assert conc_rows_sa and all(not row["eligible_for_selection"] for row in conc_rows_sa)
    assert all(row["coverage_policy"] == "optional_stationary_boss_swap_only" for row in conc_rows_sa)

    # Under Blade of Night clear + Concentrated Area on Shadow Assault:
    conc_sups = ["Concentrated Area" if s == "Vorana's Siege" else s for s in sa_wide_sups]
    if "Concentrated Area" not in conc_sups:
        conc_sups[-1] = "Concentrated Area"
    chase_bon = dict(
        chase,
        ring_original_sin=False,
        clear_skill_mode="blade_of_night",
        use_wb_glory_battery=False,
        bon_supports_override=["Magnified Area II", "Efficiency II", "Elemental Armament II"],
        bon_quality=20,
        sa_supports_override=conc_sups,
        supports_list=conc_sups,
        use_shadow_extraction=False,
        use_lavianga=True,
    )
    r_bon = opt._eval_endgame_record_on_tmap(chase_bon, "chase", travel_map=None)
    assert r_bon is not None
    assert r_bon["clear_skill_mode"] == "blade_of_night"
    assert r_bon["sustain"]["oom_events"] == 0 and r_bon["sustain"]["sustain_ok"] is True
    assert r_bon["sustain"]["bon_cost"] > 0.0
    # Magnified Area II (+45% inc AoE) is mandatory on dedicated Blade of Night clear and widens Grasp radius
    # (exact 1.80m * sqrt(clear_aoe_mult) >= 2.1675m even with 0% tree AoE).
    with pytest.raises(ValueError, match="Magnified Area II"):
        v7sim.build_bon_support_profile(["Efficiency II"], tier="chase")
    aoe_m = r_bon["clearing"]["clear_aoe_mult"]
    assert aoe_m >= 1.45 - 1e-6
    assert r_bon["clearing"]["clear_grasp_radius_m"] == pytest.approx(1.80 * (aoe_m**0.5), abs=0.01)
    assert r_bon["clearing"]["clear_grasp_radius_m"] > 1.80
    assert r_bon["clearing"]["clear_oneshot_lv82_magic"] is True
    # Concentrated Area becomes eligible ONLY when Blade of Night is active as the separate real clear skill
    bench_bon = opt.evaluate_stage_ladder_support_benchmark("chase", chase_bon, travel_map=None)
    conc_rows_bon = [row for row in bench_bon["candidates"] if row.get("uses_concentrated_area")]
    assert conc_rows_bon and any(
        row["coverage_policy"] == "boss_only_with_blade_of_night_clear" for row in conc_rows_bon
    )

    # Head-to-head clear architecture comparison reports all 3 architectures cleanly
    comp = opt.evaluate_stage_clear_architecture_comparison("chase", chase, travel_map=chase.get("travel_map"))
    arch_names = [a["architecture"] for a in comp["architectures"]]
    assert arch_names == [
        "shadow_assault_clear_default",
        "blade_of_night_clear_plus_sa_concentrated_area",
        "blade_of_night_clear_plus_sa_wider_boss",
    ]
    assert all(a["valid"] for a in comp["architectures"])

    # 1-to-1 builder skill bar & budget audit parity when Blade of Night is exported
    sbar_bon = inv_b.stage_skill_bar(10, r_bon)
    bon_entries = [e for e in sbar_bon if e[0] == "Blade of Night"]
    assert len(bon_entries) == 1 and "Magnified Area II" in bon_entries[0][1]
    chase_bon_same_sa = dict(
        chase_sa,
        clear_skill_mode="blade_of_night",
        bon_supports_override=["Magnified Area II"],
        bon_quality=20,
    )
    r_sa_only = opt._eval_endgame_record_on_tmap(chase_sa, "chase", travel_map=None)
    r_bon_same = opt._eval_endgame_record_on_tmap(chase_bon_same_sa, "chase", travel_map=None)
    assert r_sa_only is not None and r_bon_same is not None
    aud_sa = inv_b.audit_stage_budget_from_record("chase", chase_sa, res_stage=r_sa_only)
    aud_bon_same = inv_b.audit_stage_budget_from_record("chase", chase_bon_same_sa, res_stage=r_bon_same)
    # Exporting Blade of Night on identical SA supports MUST price the extra Lv20 skill gem + supports + GCPs (> 2.0 Div)
    assert aud_bon_same["verified_total_div"] > aud_sa["verified_total_div"] + 2.0


def test_sa_level_scales_above_35_with_prism_of_belief_and_5socket_jewel_diversity():
    """Prism of Belief (+3 Shadow Assault) must scale sa_lv past 35 (up to 40) and survive 5-socket jewel search."""
    import json

    from sebbuild_poe2.core import jewel_engine as je

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    chase = doc["chase"]
    base_nodes = sorted(chase.get("jewel_base_nodes", chase["nodes"]), key=int)
    jws = [v7sim.deserialize_jewel(j) for j in chase["jewel_loadout"]]
    assert len(jws) >= 2
    sock0 = str(jws[0].socket_nid)
    prism3 = je.PrismOfBeliefJewel(socket_nid=sock0, skill_name="Shadow Assault", level_bonus=3)
    jws_with_prism = [prism3] + jws[1:]

    vk = str(chase.get("variant") or "v8_ele_honed")
    vcfg = v7sim.V7_VARIANTS.get(vk, v7sim.V7_VARIANTS["v8_ele_honed"])
    kw = inv_b._extract_endgame_stage_kwargs(chase, "chase", vcfg)
    common = {
        "variant_key": vk,
        "tier": "chase",
        "sup_key": opt.DEFAULT_SUP_BY_TIER["chase"],
        "detailed": True,
        "enforce_pool_floor": False,
        "disconnected_nodes": chase.get("disconnected_nodes", ()),
        "amulet_anoint": chase.get("amulet_anoint"),
        "karui_lesson": str(chase.get("karui_lesson", "kaom")),
        "ascendancy": kw.get("ascendancy"),
        "asc_nodes_override": kw.get("asc_nodes_override"),
        "asc_overrides": chase.get("asc_overrides"),
        "itb_supports": kw.get("itb_supports"),
        "archon_supports": kw.get("archon_supports"),
        "use_withering_presence": bool(kw.get("use_withering_presence", False)),
        "use_despair": bool(kw.get("use_despair", False)),
        "use_solar_amulet": kw["use_solar_amulet"],
        "amulet_mode": kw["amulet_mode"],
        "weapon_base": kw["weapon_base"],
        "weapon_style": kw["weapon_style"],
        "extra_spirit_buff": kw["extra_spirit_buff"],
        "gear_suffix_profile": kw["gear_suffix_profile"],
        "rune_profile": kw["rune_profile"],
        "mageblood_preset": kw["mageblood_preset"],
        "herald_mode": kw["herald_mode"],
        "use_wind_dancer": kw["use_wind_dancer"],
        "use_ghost_dance": kw["use_ghost_dance"],
        "clarity_tier": kw["clarity_tier"],
        "precision_tier": kw["precision_tier"],
        "use_her_decl": kw["use_her_decl"],
        "use_cloak": kw["use_cloak"],
        "utility_supports": kw["utility_supports"],
        "sa_supports_override": kw["sa_supports_override"],
        "use_blasphemy_curse": bool(kw.get("use_blasphemy_curse", False)),
        "blasphemy_curse": kw.get("blasphemy_curse"),
        "use_mana_remnants": bool(kw.get("use_mana_remnants", False)),
        "mana_remnants_supports": kw.get("mana_remnants_supports"),
        "use_lavianga": bool(kw.get("use_lavianga", True)),
        "ee_support_profile": chase.get("ee_support_profile"),
        "ee_quality": 0,
    }
    # Strip any already-equipped Shadow Assault Prism from the baseline so adding Prism +3 tests a genuine +3 delta
    jws_no_sa_prism = [
        je.StandardRareJewel(base_type="Sapphire", mods=(), socket_nid=str(j.socket_nid))
        if (isinstance(j, je.PrismOfBeliefJewel) and j.skill_name == "Shadow Assault")
        else j
        for j in jws
    ]
    r_no_prism = v7sim.eval_v7_build(base_nodes, jewel_loadout=jws_no_sa_prism, **common)
    r_prism = v7sim.eval_v7_build(base_nodes, jewel_loadout=jws_with_prism, **common)
    assert r_no_prism is not None and r_prism is not None
    # Chase base SA level scales cleanly past the old 35 clamp when adding Prism +3 (not capped at 35!).
    assert int(r_prism["offense"]["sa_lv"]) >= int(r_no_prism["offense"]["sa_lv"]) + 3
    assert int(r_prism["offense"]["sa_lv"]) <= 40
    assert int(r_prism["offense"]["sa_lv"]) >= 37
    assert float(r_prism["sustain"]["sa_cost"]) > float(r_no_prism["sustain"]["sa_cost"])
    # Under equal sustain (Celestial Concoction), Prism +3 on a rare slot (retaining HotW!) strictly increases Boss DPS!
    rare_idx = next((i for i, j in enumerate(jws_no_sa_prism) if j.family == "standard_rare"), len(jws_no_sa_prism) - 1)
    jws_prism_rare = list(jws_no_sa_prism)
    jws_prism_rare[rare_idx] = je.PrismOfBeliefJewel(
        socket_nid=str(jws_no_sa_prism[rare_idx].socket_nid), skill_name="Shadow Assault", level_bonus=3
    )
    _sa_sust = list(common["sa_supports_override"] or ())
    if "Efficiency II" not in _sa_sust and len(_sa_sust) >= 5:
        _sa_sust = ["Efficiency II", *_sa_sust[:4]]
    common_sust = {
        **common,
        "amulet_anoint": "Celestial Concoction",
        "sa_supports_override": _sa_sust,
    }
    r_base_s = v7sim.eval_v7_build(base_nodes, jewel_loadout=jws_no_sa_prism, **common_sust)
    r_prism_s = v7sim.eval_v7_build(base_nodes, jewel_loadout=jws_prism_rare, **common_sust)
    assert r_base_s is not None and r_prism_s is not None
    assert r_prism_s["sustain"]["oom_events"] == 0
    assert r_prism_s["offense"]["sustained_boss_dps"] > r_base_s["offense"]["sustained_boss_dps"]


def test_r1_pack_ttk_overkill_cap_delayed_shade_echo_and_surviving_pack_honesty(monkeypatch):
    """R1 Pack-TTK invariants: zero overkill inflation, zero Shade echo on dead packs, honest surviving pack penalty."""
    import copy
    import json

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    chase = dict(doc["chase"])
    sa_wide_sups = [
        "Magnified Area II" if s == "Concentrated Area" else s
        for s in (chase.get("supports_list") or chase.get("sa_supports_override") or ())
    ]
    if "Magnified Area II" not in sa_wide_sups and sa_wide_sups:
        sa_wide_sups = ["Magnified Area II", *sa_wide_sups[:-1]]
    # Use the same one-shot setup even when the published Chase switches
    # to Trampletoe or Volatile Shades. Those secondary kills redistribute
    # damage between hits and echoes as the weapon damage changes.
    chase_sa = dict(
        chase,
        travel_map=None,
        boots_mode="rare",
        ring_original_sin=False,
        use_volatile_shades=False,
        extra_spirit_buff="none",
        herald_mode="none",
        utility_supports={},
        oh_weapon_base="Crescent Dagger",
        clear_skill_mode="shadow_assault",
        use_wb_glory_battery=False,
        bon_supports_override=None,
        bon_supports=[],
        bon_quality=0,
        sa_supports_override=sa_wide_sups,
        supports_list=sa_wide_sups,
    )
    r_base = opt._eval_endgame_record_on_tmap(chase_sa, "chase", travel_map=None, detailed=True)
    assert r_base is not None
    cl_base = r_base["clearing"]
    # 1. When Chase SA 1-shots the entire pack on Swing 1, delayed Shade Dash echoes MUST NOT fire on dead targets!
    assert cl_base["clear_packs_cleared_frac"] == 1.0
    assert (cl_base["clear_shade_echoes_skipped_dead"] + cl_base["clear_shade_echoes_fired"]) > 0

    # 2. Overkill cap: inflating weapon flat damage 10x after already 1-shotting the pack MUST NOT increase clear_dps,
    #    while diagnostic raw_uncapped_clear_dps grows cleanly!
    orig_get_gear = v7sim._get_v7_gear

    def _scaled_gear(scale: float):
        def _fn(*args, **kwargs):
            g_mod = copy.deepcopy(orig_get_gear(*args, **kwargs))
            for slot in ("mh", "oh"):
                if slot in g_mod and isinstance(g_mod[slot], dict):
                    for dt in ("phys", "cold", "fire", "light"):
                        if dt in g_mod[slot]:
                            lo, hi = g_mod[slot][dt]
                            g_mod[slot][dt] = (lo * scale, hi * scale)
            if "g" in g_mod and isinstance(g_mod["g"], dict):
                for gk in ("glob_phys", "glob_cold", "glob_fire", "glob_light", "glob_chaos"):
                    if gk in g_mod["g"]:
                        lo, hi = g_mod["g"][gk]
                        g_mod["g"][gk] = (lo * scale, hi * scale)
            return g_mod

        return _fn

    monkeypatch.setattr(v7sim, "_get_v7_gear", _scaled_gear(10.0))
    r_10x = opt._eval_endgame_record_on_tmap(chase_sa, "chase", travel_map=None, detailed=True)
    monkeypatch.setattr(v7sim, "_get_v7_gear", _scaled_gear(100.0))
    r_100x = opt._eval_endgame_record_on_tmap(chase_sa, "chase", travel_map=None, detailed=True)
    assert r_10x is not None and r_100x is not None
    assert r_100x["clearing"]["clear_dps"] == r_10x["clearing"]["clear_dps"]
    assert r_100x["clearing"]["clear_pack_ttk_s"] == r_10x["clearing"]["clear_pack_ttk_s"]
    assert r_100x["clearing"]["raw_uncapped_clear_dps"] > r_10x["clearing"]["raw_uncapped_clear_dps"] * 5.0
    assert r_100x["clearing"]["clear_shade_dps"] == r_10x["clearing"]["clear_shade_dps"]
    assert (
        r_10x["clearing"]["clear_shade_echoes_skipped_dead"] > 0 or r_10x["clearing"]["clear_shade_echoes_fired"] == 0
    )

    # 3. Surviving pack honesty + delayed Shade echoes on living Rare: nerfing damage to 0.2% causes surviving packs
    #    (NO free kills: packs_cleared_frac < 1.0, surviving_hp_frac > 0.0) AND Shade echoes fire ONLY on living mobs!
    monkeypatch.setattr(v7sim, "_get_v7_gear", _scaled_gear(0.002))
    r_weak = opt._eval_endgame_record_on_tmap(chase_sa, "chase", travel_map=None, detailed=True)
    assert r_weak is not None
    cl_w = r_weak["clearing"]
    assert cl_w["clear_packs_cleared_frac"] < 1.0
    assert cl_w["clear_surviving_hp_frac"] > 0.0
    assert cl_w["clear_shade_echoes_fired"] > 0
    assert cl_w["clear_shade_dps"] > 0
    assert cl_w["clear_dps"] < cl_base["clear_dps"] * 0.1


def test_r1_bon_earned_per_target_grasp_overlap_and_conservative_remnants(monkeypatch):
    """R1 Blade of Night: Grasp explodes ONLY on death/Freeze with explicit 1.8m overlap & conservative Remnant cap."""
    import copy
    import json

    # Legal expanded BoN supports validate cleanly against Blade_of_Night.txt P1 table
    for bon_sups in (
        ["Magnified Area II", "Close Combat II", "Rapid Attacks II"],
        ["Magnified Area II", "Elemental Armament II", "Elemental Focus", "Efficiency II"],
        ["Magnified Area II", "Cold Attunement", "Execute II", "Momentum"],
        ["Magnified Area II", "Embitter", "Ice Bite II", "Efficiency II"],
    ):
        prof = v7sim.build_bon_support_profile(bon_sups, tier="chase")
        assert prof["supports"] == bon_sups

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    late = dict(doc["late"])
    sa_sups = list(late.get("supports_list") or late.get("sa_supports_override") or ())
    late_bon = dict(
        late,
        clear_skill_mode="blade_of_night",
        bon_supports_override=["Magnified Area II", "Elemental Focus", "Efficiency II"],
        bon_quality=0,
        sa_supports_override=sa_sups,
        supports_list=sa_sups,
    )
    r_ok = opt._eval_endgame_record_on_tmap(late_bon, "late", travel_map=None, detailed=True)
    assert r_ok is not None
    cl_ok = r_ok["clearing"]
    # Earned Grasp explosions happen on killed mobs; conservative Remnants capped at <= 2.0/pack; dense TTK <= spread TTK
    assert cl_ok["clear_earned_grasp_explosions_per_pack"] > 0.0
    assert cl_ok["clear_darkness_remnants_per_pack"] <= 2.0
    pg = cl_ok["pack_geometry_sensitivity"]
    assert pg["dense"]["pack_ttk_s"] <= pg["spread"]["pack_ttk_s"]
    assert pg["dense"]["clear_dps"] >= pg["spread"]["clear_dps"]

    # Nerf weapon damage so NO enemy dies and Elemental Focus prevents Freeze -> ZERO Grasp explosions & ZERO Remnants!
    orig_get_gear = v7sim._get_v7_gear

    def _tiny_gear(*args, **kwargs):
        g_mod = copy.deepcopy(orig_get_gear(*args, **kwargs))
        for slot in ("mh", "oh"):
            if slot in g_mod and isinstance(g_mod[slot], dict):
                for dt in ("phys", "cold", "fire", "light"):
                    if dt in g_mod[slot]:
                        lo, hi = g_mod[slot][dt]
                        g_mod[slot][dt] = (lo * 0.002, hi * 0.002)
        if "g" in g_mod and isinstance(g_mod["g"], dict):
            for gk in ("glob_phys", "glob_cold", "glob_fire", "glob_light", "glob_chaos"):
                if gk in g_mod["g"]:
                    lo, hi = g_mod["g"][gk]
                    g_mod["g"][gk] = (lo * 0.002, hi * 0.002)
        return g_mod

    monkeypatch.setattr(v7sim, "_get_v7_gear", _tiny_gear)
    r_zero = opt._eval_endgame_record_on_tmap(late_bon, "late", travel_map=None, detailed=True)
    assert r_zero is not None
    cl_z = r_zero["clearing"]
    assert cl_z["clear_earned_grasp_explosions_per_pack"] == 0.0
    assert cl_z["clear_grasp_dps"] == 0
    assert cl_z["clear_darkness_remnants_per_pack"] == 0.0


def test_r1_complete_gameplay_dedup_phase_c_diversity_and_default_incumbent_retention():
    """R1 dedup/retention: full gameplay-input dedup keeps distinct loadouts on same tree; main defaults retain=True."""
    import inspect
    import json

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    late = dict(doc["late"])
    late_diff_rune = dict(late, rune_profile="budget_ele" if late.get("rune_profile") != "budget_ele" else "default")
    alt_mode = "shadow_assault" if late.get("clear_skill_mode") == "blade_of_night" else "blade_of_night"
    late_diff_mode = dict(
        late,
        clear_skill_mode=alt_mode,
        bon_supports_override=["Magnified Area II"] if alt_mode == "blade_of_night" else None,
        bon_supports=["Magnified Area II"] if alt_mode == "blade_of_night" else [],
        bon_quality=0,
    )
    k0 = opt._endgame_loadout_dedup_key(late, "late")
    k1 = opt._endgame_loadout_dedup_key(late_diff_rune, "late")
    k2 = opt._endgame_loadout_dedup_key(late_diff_mode, "late")
    assert len({k0, k1, k2}) == 3, "Distinct gameplay loadouts on the same tree MUST NOT collide in dedup!"

    # Production default for optimizer.main() must retain eligible incumbents by default
    sig = inspect.signature(opt.main)
    assert sig.parameters["retain_incumbent"].default is True

    # _derive_canonical_winner_tag must NEVER leave 'best_nograce' on a Grace build
    early_grace = dict(doc["early"])
    if early_grace.get("asc_overrides", {}).get("use_grace"):
        tag = opt._derive_canonical_winner_tag(early_grace, fallback_tag="best_nograce")
        assert "nograce" not in tag

    # _select_diverse_phase_c_candidates preserves affordable and distinct-architecture rows before truncation
    synth_rows = [
        {
            "score": 500.0 - i,
            "n_sockets": 4 if i < 15 else 2,
            "total_price_div": 30.0 if i < 15 else 2.5,
            "cfg": {
                "asc_key": "asc_a" if i < 15 else "asc_b",
                "amulet_mode": "hinekora" if i < 15 else "amber",
            },
        }
        for i in range(20)
    ]
    picked = opt._select_diverse_phase_c_candidates("late", synth_rows, limit=12)
    assert len(picked) == 12
    assert any(r["cfg"]["asc_key"] == "asc_b" for r in picked)
    assert any(r["n_sockets"] == 2 for r in picked)
    assert any(r["total_price_div"] == 2.5 for r in picked)


def test_r1_public_leader_sa_bon_hybrids_and_execute_honesty():
    """Verify Dec 16 public #1-#3 SA+BoN leader comparisons, explicit unsupported labels, and honest Low-Life Execute."""
    import json

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    for tk in ("late", "chase"):
        ca = doc["search_evidence"][tk]["clear_architecture_comparison"]
        rows = ca.get("public_leader_hybrid_comparisons") or []
        chars = {r["leader_character"] for r in rows}
        assert {"Slick_Sloth__", "LogiGil_CHONK_WC", "BaitedToStartChayula"} <= chars
        exact = next(r for r in rows if r["id"] == "public_leader_3_baited_chayula_exact_links")
        assert set(exact["tested_bon_supports"]) == set(exact["leader_bon_links"])
        assert set(exact["tested_sa_supports"]) == set(exact["leader_sa_links"])
        for r in rows:
            if r["leader_character"] in ("Slick_Sloth__", "LogiGil_CHONK_WC"):
                unsup_txt = " ".join(r.get("unsupported_mechanics") or ())
                assert "Coward's Legacy" in unsup_txt and "Execute III" in unsup_txt
            if r.get("eligible_for_selection"):
                assert float(r["score_delta"]) <= 0.001, (
                    f"{tk} public leader hybrid {r['id']} beat published winner by {r['score_delta']}"
                )

    # Execute II MUST NOT be credited as +50% all-fight (exact <=35% HP Low-Life TTK mult is ~1.132x, strictly < 1.25x)
    late = dict(doc["late"])
    late.pop("travel_map", None)
    late["utility_gem_lv_cap"] = 18
    late["shroud_gem_lv_cap"] = 1
    late["amulet_anoint"] = "Celestial Concoction"
    late["belt_cowards_legacy"] = False
    late["ring_original_sin"] = False
    late["use_whirling_blades"] = False
    late["use_wb_glory_battery"] = False
    late["use_blade_vortex"] = False
    late["clear_skill_mode"] = "blade_of_night"
    late["gear_suffix_profile"] = "balanced"
    late["extra_spirit_buff"] = "none"
    # Preserve Late's native sustain architecture (Mana Remnants + regular flask or Lavianga) so Execute II's extra
    # cost does not starve Eclipse and the ratio isolates its Low-Life damage cleanly.
    late["clarity_tier"] = 2
    # Free optional Vitality I (+5 Str) so adding Execute II (+5 Str) stays legal
    late["utility_supports"] = {**dict(late.get("utility_supports") or {}), "grim_defensive_buff": "none"}
    base_sups = ["Efficiency II", "Close Combat II", "Concentrated Area", "Elemental Armament II"]
    r_4 = opt._eval_endgame_record_on_tmap(
        dict(late, sa_supports_override=base_sups, supports_list=base_sups),
        "late",
        travel_map=None,
        detailed=True,
    )
    r_exec2 = opt._eval_endgame_record_on_tmap(
        dict(late, sa_supports_override=[*base_sups, "Execute II"], supports_list=[*base_sups, "Execute II"]),
        "late",
        travel_map=None,
        detailed=True,
    )
    assert r_4 is not None and r_exec2 is not None
    assert r_4["sustain"]["oom_events"] == 0 and r_exec2["sustain"]["oom_events"] == 0
    ratio = float(r_exec2["offense"]["sustained_boss_dps"]) / max(1.0, float(r_4["offense"]["sustained_boss_dps"]))
    assert 1.05 < ratio < 1.25, (
        f"Execute II boss DPS ratio {ratio:.3f} must reflect <=35% Low-Life window, not +50% all fight!"
    )


def test_r2_mixed_std_spread_scoring_parity_and_spread_changes_ranking(monkeypatch):
    """R2 mixed-layout scoring: 70% std + 30% spread affects fast & detailed scores identically and can flip ranking."""
    import copy
    import json

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    late = dict(doc["late"])
    tmap = late.get("travel_map")

    # 1) Exact parity between detailed=False and detailed=True on 70% standard + 30% spread clear scoring
    r_fast = opt._eval_endgame_record_on_tmap(late, "late", travel_map=tmap, detailed=False)
    r_det = opt._eval_endgame_record_on_tmap(late, "late", travel_map=tmap, detailed=True)
    assert r_fast is not None and r_det is not None
    assert r_fast["clear_uncond_dps"] == r_det["clearing"]["clear_dps"]
    assert r_fast["clear_score"] == r_det["clearing"]["clear_score"]
    assert r_fast["sustain"]["oom_events"] == r_det["sustain"]["oom_events"]
    assert r_fast["sustain"]["sustain_ok"] == r_det["sustain"]["sustain_ok"]
    assert abs(float(r_fast["score"]) - float(r_det["score"])) < 3.0

    # 2) Explicit modeled hit-radius & spacing sensitivity metadata + separate raw diagnostic
    cl_det = r_det["clearing"]
    assert cl_det["clear_standard_dps"] > 0 and cl_det["clear_spread_dps"] > 0
    assert cl_det["raw_uncapped_clear_dps"] >= cl_det["clear_standard_dps"]
    assump = cl_det["mapping_score_assumptions"]
    assert "hit_radius_assumptions" in assump and "blade_of_night_ambush_m" in assump["hit_radius_assumptions"]
    assert "spread_spacing_sensitivity_note" in assump
    assert "dense" in cl_det["pack_geometry_sensitivity"]

    # 3) Spread layout MUST actually change clear ranking when standard favors A but spread favors B:
    # Compare Late BoN 3-sup (Magnified Area II, Close Combat II, Rapid Attacks II; tight 0.906s standard, 2.791s spread)
    # against Late SA-only (Overabundance II wider clear; 0.938s standard, 1.400s spread).
    sa_wide_sups = ["Efficiency II", "Close Combat II", "Elemental Armament II", "Crescendo II", "Overabundance II"]
    sa_conc_sups = ["Efficiency II", "Close Combat II", "Elemental Armament II", "Crescendo II", "Concentrated Area"]
    rec_bon3 = dict(
        late,
        clear_skill_mode="blade_of_night",
        bon_supports_override=["Magnified Area II", "Close Combat II", "Rapid Attacks II"],
        bon_supports=["Magnified Area II", "Close Combat II", "Rapid Attacks II"],
        bon_quality=0,
        sa_supports_override=sa_conc_sups,
        supports_list=sa_conc_sups,
    )
    rec_sa = dict(
        late,
        clear_skill_mode="shadow_assault",
        use_wb_glory_battery=False,
        bon_supports_override=None,
        bon_supports=[],
        bon_quality=0,
        sa_supports_override=sa_wide_sups,
        supports_list=sa_wide_sups,
    )
    r_bon3 = opt._eval_endgame_record_on_tmap(rec_bon3, "late", travel_map=tmap, detailed=True)
    r_sa = opt._eval_endgame_record_on_tmap(rec_sa, "late", travel_map=tmap, detailed=True)
    assert r_bon3 is not None and r_sa is not None
    # On 45% standard + 25% spread + 30% wide_scattered mixed clear, both BoN 3-sup and SA-only evaluate cleanly
    assert r_bon3["clearing"]["clear_mixed_pack_ttk_s"] == pytest.approx(
        0.45 * r_bon3["clearing"]["clear_standard_pack_ttk_s"]
        + 0.25 * r_bon3["clearing"]["clear_spread_pack_ttk_s"]
        + 0.30 * r_bon3["clearing"]["clear_scattered_pack_ttk_s"],
        abs=0.01,
    )
    assert r_sa["clearing"]["clear_mixed_pack_ttk_s"] == pytest.approx(
        0.45 * r_sa["clearing"]["clear_standard_pack_ttk_s"]
        + 0.25 * r_sa["clearing"]["clear_spread_pack_ttk_s"]
        + 0.30 * r_sa["clearing"]["clear_scattered_pack_ttk_s"],
        abs=0.01,
    )

    # 4) Honest white/magic kill fractions & single-counted failed-pack penalty (zero double-squaring!):
    # Nerf weapon damage moderately so whites die reliably while the 12x-HP Rare survives (packs_cleared_frac == 0.0).
    orig_get_gear = v7sim._get_v7_gear

    def _weak_gear(*args, **kwargs):
        g_mod = copy.deepcopy(orig_get_gear(*args, **kwargs))
        for slot in ("mh", "oh"):
            if slot in g_mod and isinstance(g_mod[slot], dict):
                for dt in ("phys", "cold", "fire", "light"):
                    if dt in g_mod[slot]:
                        lo, hi = g_mod[slot][dt]
                        g_mod[slot][dt] = (lo * 0.12, hi * 0.12)
        if "g" in g_mod and isinstance(g_mod["g"], dict):
            for gk in ("glob_phys", "glob_cold", "glob_fire", "glob_light", "glob_chaos"):
                if gk in g_mod["g"]:
                    lo, hi = g_mod["g"][gk]
                    g_mod["g"][gk] = (lo * 0.12, hi * 0.12)
        return g_mod

    monkeypatch.setattr(v7sim, "_get_v7_gear", _weak_gear)
    rec_bon3_part = dict(rec_bon3, weapon_set_1_nodes=[], weapon_set_2_nodes=[])
    r_part = opt._eval_endgame_record_on_tmap(rec_bon3_part, "late", travel_map=tmap, detailed=True)
    assert r_part is not None
    cl_p = r_part["clearing"]
    # Rare survives so full packs cleared == 0, yet whites ARE killed -> kill_white_prob > 0 != packs_cleared_frac!
    assert cl_p["clear_packs_cleared_frac"] == 0.0
    assert cl_p["clear_pack_kill_white_prob"] > 0.0
    # Single-counted failed-pack DPS check: standard clear_dps = pack_hp / pack_ttk_s (NO second cleared_hp_frac factor!)
    pg_std = cl_p["pack_geometry_sensitivity"]["standard"]
    pack_hp_ref = float(cl_p["mapping_score_assumptions"]["pack_total_hp_ref"])
    expected_single_count_dps = pack_hp_ref / max(1e-6, float(pg_std["pack_ttk_s"]))
    assert (
        abs(float(cl_p["clear_standard_dps"]) - expected_single_count_dps) / max(1.0, expected_single_count_dps) < 0.02
    )
    assert float(cl_p["clear_surviving_hp_frac"]) > 0.20, "Expected partial-pack survival under weakened weapons"


def test_r2_campaign_slot_parity_resists_grace_implicits_and_jewel_ilvl():
    """Verify campaign Helm1/Ring2 export parity, balanced Ele Res, Grace 20/8 Spirit, Reckoner implicit, and jewel ilvl."""
    import re
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.invoker import items_base as dit

    # 1) Direct campaign loadout invariants across all 6 Acts
    for act in range(1, 7):
        c_items, _ = dit.build_campaign_dagger_loadout(act)
        slots = {it.slot for it in c_items}
        assert "Helm1" in slots and "Helmet1" not in slots, f"Act {act} must use Helm1, not Helmet1!"
        assert {
            "Weapon1",
            "Offhand1",
            "BodyArmour1",
            "Helm1",
            "Gloves1",
            "Boots1",
            "Amulet1",
            "Ring1",
            "Ring2",
            "Belt1",
        } <= slots
        # Rings must have legal 20-30% implicits (Rings.txt:1499-1514)
        for r_sl in ("Ring1", "Ring2"):
            r_it = next(it for it in c_items if it.slot == r_sl)
            assert r_it.implicit_lines_override
            m = re.search(r"\+(\d+)% to (Fire|Cold|Lightning) Resistance", r_it.implicit_lines_override[0])
            assert m is not None and 20 <= int(m.group(1)) <= 30, (
                f"Act {act} {r_sl} implicit out of 20-30%: {r_it.implicit_lines_override}"
            )
        agg = dit.aggregate_campaign_loadout(c_items, lead_me_through_grace=True)
        if act == 6:
            # Reckoner Jacket implicit preserved & Grace with ilvl-64 datamined 73% EV/ES roll:
            # 410//20 + 126//8 = 20 + 15 = 35 (+100 quest = 135 exact!)
            body = next(it for it in c_items if it.slot == "BodyArmour1")
            assert body.base_name == "Reckoner Jacket"
            assert "Gain 1 Tailwind when you enter Stealth" in (body.implicit_lines_override or ())
            assert int(agg["grace_body_spirit"]) == 35, (
                f"Act 6 Grace body spirit must be 35 (20 EV / 8 ES), got {agg['grace_body_spirit']}"
            )
            # Under generic-only campaign rares (`core.roll_policy`), Act 6 assumes zero rare Ele Res suffixes;
            # only legal ring implicits (20-30%) provide elemental resistance on campaign gear.
            g = agg["global"]
            assert float(g.get("cold_res", 0.0)) == pytest.approx(28.0)
            assert float(g.get("light_res", 0.0)) == pytest.approx(28.0)
            assert float(g.get("fire_res", 0.0)) == pytest.approx(0.0)

    # 2) Exported invoker.xml full 10-stage slot parity & campaign rare jewel stage Item Level
    xml_path = P.INVOKER_POB_DIR / "invoker.xml"
    root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
    item_by_id = {el.attrib["id"]: (el.text or "") for el in root.findall("./Items/Item")}
    item_sets = root.findall("./Items/ItemSet")
    assert len(item_sets) == 10
    req_slots = {
        "Helmet",
        "Body Armour",
        "Gloves",
        "Boots",
        "Amulet",
        "Ring 1",
        "Ring 2",
        "Belt",
        "Flask 1",
        "Flask 2",
    }
    for idx, iset in enumerate(item_sets, 1):
        slot_map = {sl.attrib["name"]: sl.attrib["itemId"] for sl in iset.findall("Slot")}
        missing = req_slots - set(slot_map.keys())
        assert not missing, f"Stage {idx} ({iset.attrib.get('title')}) missing XML slots: {missing}"
        has_ws1 = "Weapon 1" in slot_map and "Weapon 2" in slot_map
        has_ws2 = "Weapon 1 Swap" in slot_map and "Weapon 2 Swap" in slot_map
        assert has_ws1, f"Stage {idx} ({iset.attrib.get('title')}) missing Set I daggers!"
        if idx == 10 and has_ws2:
            for hand in ("Weapon 1", "Weapon 2"):
                assert slot_map[hand] == slot_map[f"{hand} Swap"]
        if idx <= 6:
            from sebbuild_poe2.core import roll_policy as _rp

            exp_lv = min(int(v7sim.CAMPAIGN_STAGE_CONFIG[idx]["level"]), int(_rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[idx]))
            for sname, iid in slot_map.items():
                if sname.startswith("Jewel "):
                    jtxt = item_by_id[iid]
                    if "Rarity: RARE" in jtxt:
                        assert f"Item Level: {exp_lv}" in jtxt, (
                            f"Stage {idx} campaign rare jewel missing Item Level: {exp_lv}:\n{jtxt}"
                        )
                        assert "Item Level: 80" not in jtxt


def test_campaign_shade_increases_and_spectral_conversion_are_scoped_to_echoes():
    # Isolate the two effects on an identical Act 6 bar. No player hit or
    # Blade of Night pack hit should inherit the Shade-only modifiers.
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    row = pack["campaign_stage_meta"]["6"]
    base = [n for n in pack["campaign_nodes"]["6"] if n not in {"630", "13419", "1022", "36776"}]
    # Free two non-travel points (keeping travel attributes intact) so both Shade notables fit the Act 6 budget.
    while len(base) + 2 > int(v7sim.CAMPAIGN_STAGE_CONFIG[6]["budget"]):
        base.remove(next(n for n in reversed(base) if v7sim.get_invoker_node_stats(n)))
    assert v7sim.get_invoker_node_stats("1022")["shade_dmg_inc"] == 12
    assert v7sim.get_invoker_node_stats("36776")["spectral_shades"] == 1

    def replay(*extra):
        return opt.evaluate_campaign_links(6, row, [*base, *extra], None, pack["early"]["karui_lesson"])

    normal, increased, spectral, both = replay(), replay("1022"), replay("36776"), replay("36776", "1022")
    assert all(x["paid_casts"] == normal["paid_casts"] for x in (increased, spectral, both))
    assert all(x["clear_dps"] == normal["clear_dps"] for x in (increased, spectral, both))
    # A separate 12% multiplier on the echoes would more than double the
    # observed gain with this bar. Conversion changes mitigation and scaling.
    assert 1 < increased["boss_dps"] / normal["boss_dps"] < 1.05
    assert spectral["boss_dps"] != normal["boss_dps"]
    assert 1 < both["boss_dps"] / spectral["boss_dps"] < 1.05


def test_r1_campaign_physics_shades_darkness_eclipse_and_support_costs() -> None:
    """R1 campaign physics invariants:
    - Empty-start Darkness/Glory/Fury (no free Eclipse at t=0; prebuilt 100-Glory retained separately).
    - Literal support mana multipliers (Conceal 120%, Second Wind II 150%, Tireless 120%, CDR I/II 130%).
    - Final-Strike Shade spawning + dual-wield 2-hit Shade Dash parity in both Boss and Clear.
    """
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    m4 = baseline["campaign_stage_meta"]["4"]
    n4 = baseline["campaign_nodes"]["4"]

    r4 = v7sim.eval_campaign_stage_build(
        4,
        n4,
        asc_nodes=m4.get("asc_nodes"),
        sa_supports=m4.get("sa_supports"),
        travel_map=None,
        karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
        campaign_jewel_mod=tuple(m4["jewel_mod_stat"]) if m4.get("jewel_mod_stat") else ("es_pct", 15.0),
        dagger_base=m4["dagger_base"],
        weapon_style=m4["weapon_style"],
        amulet_base="Lapis Amulet",
        accessory_profile=m4["accessory_profile"],
        herald_mode=m4["herald_mode"],
        use_wind_dancer=m4["use_wind_dancer"],
        use_ghost_dance=m4["use_ghost_dance"],
        clarity_tier=m4["clarity_tier"],
        use_whispers=True,
        use_eclipse=True,
        use_shroud_second_wind2=True,
        enforce_sustain=False,
    )
    assert r4 is not None
    # Empty start in Act 4 (no Grim Bargain) cannot earn 100 Glory from Shroud alone -> 0 free Eclipse casts!
    assert r4["paid_casts"].get("eclipse", 0) == 0, (
        f"Empty-start Act 4 boss should not get free Eclipse casts without 100 earned Glory: {r4['paid_casts']}"
    )
    assert r4["prebuilt_100_glory_boss_dps"] is not None
    assert r4["prebuilt_100_glory_boss_dps"] > r4["boss_dps"], (
        "Prebuilt 100-Glory Eclipse diagnostic must strictly exceed empty-start boss DPS!"
    )
    assert "empty_start" in r4["assumptions_and_proxies"]["boss_start_state"]
    assert float(r4["assumptions_and_proxies"]["boss_durable_sustain_window_s"]) == 120.0
    assert float(r4["assumptions_and_proxies"]["steady_no_flask_window_s"]) == 120.0
    assert int(r4["assumptions_and_proxies"]["clear_flask_finite_uses"]) == 7
    assert r4["clear_tough_pack_dps"] > 0
    assert r4["paid_casts"].get("whispers", 0) > 0
    assert r4["paid_casts"].get("shroud", 0) > 0
    # Verify optional Second Wind II toggle: dropping SW2 reduces Shroud cost (120% vs 180% mult) and CD (9s vs 15s)
    r4_no_sw2 = v7sim.eval_campaign_stage_build(
        4,
        n4,
        asc_nodes=m4.get("asc_nodes"),
        sa_supports=m4.get("sa_supports"),
        travel_map=None,
        karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
        campaign_jewel_mod=tuple(m4["jewel_mod_stat"]) if m4.get("jewel_mod_stat") else ("es_pct", 15.0),
        dagger_base=m4["dagger_base"],
        weapon_style=m4["weapon_style"],
        amulet_base="Lapis Amulet",
        accessory_profile=m4["accessory_profile"],
        herald_mode=m4["herald_mode"],
        use_wind_dancer=m4["use_wind_dancer"],
        use_ghost_dance=m4["use_ghost_dance"],
        clarity_tier=m4["clarity_tier"],
        use_whispers=True,
        use_eclipse=True,
        use_shroud_second_wind2=False,
        enforce_sustain=False,
    )
    assert r4_no_sw2 is not None and r4["shroud_cost"] > r4_no_sw2["shroud_cost"]
    # Verify literal support multipliers: Act 4 Shroud has Conceal (120%) + Second Wind II (150%) = 1.80x > base cost!
    r4_no_whisp = v7sim.eval_campaign_stage_build(
        4,
        n4,
        asc_nodes=m4.get("asc_nodes"),
        sa_supports=m4.get("sa_supports"),
        travel_map=None,
        karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
        campaign_jewel_mod=tuple(m4["jewel_mod_stat"]) if m4.get("jewel_mod_stat") else ("es_pct", 15.0),
        dagger_base=m4["dagger_base"],
        weapon_style=m4["weapon_style"],
        amulet_base="Lapis Amulet",
        accessory_profile=m4["accessory_profile"],
        herald_mode=m4["herald_mode"],
        use_wind_dancer=m4["use_wind_dancer"],
        use_ghost_dance=m4["use_ghost_dance"],
        clarity_tier=m4["clarity_tier"],
        use_whispers=False,
        use_eclipse=True,
        enforce_sustain=False,
    )
    assert r4_no_whisp is not None
    assert r4["whispers_cost"] > 0.0 and r4_no_whisp["whispers_cost"] == 0.0
    # Verify Act 3 literal Shroud cost evaluates cleanly alongside Act 4 SW2 vs non-SW2 comparison above
    m3 = baseline["campaign_stage_meta"]["3"]
    r3 = v7sim.eval_campaign_stage_build(
        3,
        baseline["campaign_nodes"]["3"],
        asc_nodes=m3.get("asc_nodes"),
        sa_supports=m3.get("sa_supports"),
        travel_map=m3.get("travel_map"),
        karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
        dagger_base=m3["dagger_base"],
        weapon_style=m3["weapon_style"],
        amulet_base=m3["amulet_base"],
        accessory_profile=m3["accessory_profile"],
        herald_mode=m3["herald_mode"],
        use_wind_dancer=m3["use_wind_dancer"],
        use_ghost_dance=m3["use_ghost_dance"],
        clarity_tier=m3["clarity_tier"],
        enforce_sustain=False,
    )
    assert r3 is not None and r3["shroud_cost"] > 0.0
    # Verify 60s finite-flask boss qualification window + 25s burst diagnostic + Magnified Area II 130% mana cost!
    assert float(r4["assumptions_and_proxies"]["boss_window_s"]) == 60.0
    assert r4["boss_dps_25s"] > 0
    r4_mag2 = v7sim.eval_campaign_stage_build(
        4,
        n4,
        asc_nodes=m4.get("asc_nodes"),
        sa_supports=["Rapid Attacks II", "Chaos Attunement", "Overabundance II", "Magnified Area II"],
        travel_map=None,
        karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
        dagger_base=m4["dagger_base"],
        weapon_style=m4["weapon_style"],
        amulet_base="Lapis Amulet",
        accessory_profile=m4["accessory_profile"],
        herald_mode=m4["herald_mode"],
        use_wind_dancer=m4["use_wind_dancer"],
        use_ghost_dance=m4["use_ghost_dance"],
        clarity_tier=m4["clarity_tier"],
        enforce_sustain=False,
    )
    r4_cresc2 = v7sim.eval_campaign_stage_build(
        4,
        n4,
        asc_nodes=m4.get("asc_nodes"),
        sa_supports=["Rapid Attacks II", "Chaos Attunement", "Overabundance II", "Crescendo II"],
        travel_map=None,
        karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
        dagger_base=m4["dagger_base"],
        weapon_style=m4["weapon_style"],
        amulet_base="Lapis Amulet",
        accessory_profile=m4["accessory_profile"],
        herald_mode=m4["herald_mode"],
        use_wind_dancer=m4["use_wind_dancer"],
        use_ghost_dance=m4["use_ghost_dance"],
        clarity_tier=m4["clarity_tier"],
        enforce_sustain=False,
    )
    assert r4_mag2 is not None and r4_cresc2 is not None
    # Magnified Area II = 130% cost mult (`Magnified_Area_II.txt:70-71`) > Crescendo II = 120% cost mult!
    assert r4_mag2["sa_cost"] > r4_cresc2["sa_cost"]

    # Reconciled endgame jewel_cost_div == jewel_eval.total_price_div across all 4 tiers
    for tk in ("early", "mid", "late", "chase"):
        rec_t = baseline[tk]
        assert rec_t.get("jewel_cost_div") is not None
        assert abs(float(rec_t["jewel_cost_div"]) - float(rec_t["jewel_eval"]["total_price_div"])) < 1e-6, (
            f"{tk} stale jewel_cost_div={rec_t.get('jewel_cost_div')} != jewel_eval={rec_t['jewel_eval']['total_price_div']}"
        )


def test_r1_campaign_competition_finalized_parity_and_no_beating_single_swap() -> None:
    """Verify finalized campaign competition parity, distinct reverse routes, and no beating legal single-support swap."""
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    comp = baseline["campaign_evidence"]["_campaign_path_competition"]
    cands = {c["strategy"]: c for c in comp["candidates"]}
    assert "forward_from_early" in cands
    assert "backward_peel_from_early" in cands

    # Reverse routes must be evaluated, genuinely distinct from forward_from_early, and record an explicit
    # failure_reason if Early's tree cannot finalize Act 1 under generic-only campaign rares.
    rev_cands = [c for k, c in cands.items() if k.startswith("backward_")]
    assert rev_cands, f"Expected backward candidate routes in {cands}"
    assert any(sum(c["distinct_nodes_vs_forward"].values()) > 0 for c in rev_cands), (
        "Backward-peel routes must be genuinely distinct from forward_from_early!"
    )
    for rc in rev_cands:
        if not rc.get("finalized_ok"):
            assert rc.get("failure_reason"), f"Unfinalized reverse route missing failure_reason: {rc}"

    # Both campaign evidence paths (`campaign_evidence` AND `search_evidence`) MUST stay synced verbatim!
    se_comp = baseline.get("search_evidence", {}).get("_campaign_path_competition")
    assert se_comp == comp, "search_evidence._campaign_path_competition drifted from campaign_evidence!"

    # Winning strategy's finalized scores and transition counts MUST match exported campaign_stage_meta & audit verbatim!
    winner_c = cands[comp["winner_strategy"]]
    assert winner_c["finalized_ok"] and winner_c["legal_within_respec_budget"]
    audit67 = baseline["_transition_respec_audit"]["act6_to_early"]
    for k in ("reg_removed", "travel_flips", "asc_removed", "total"):
        assert winner_c["act6_to_early_transition"][k] == audit67[k], (
            f"Competition {k}={winner_c['act6_to_early_transition'][k]} != audit {audit67[k]}"
        )
    assert audit67["total"] <= 10

    def _fam(sn: str) -> str:
        for suf in (" III", " II", " I"):
            if sn.endswith(suf):
                return sn[: -len(suf)]
        return sn

    for act in range(1, 7):
        sk = str(act)
        sm = baseline["campaign_stage_meta"][sk]
        assert abs(float(winner_c["per_act_scores"][f"act_{act}"]) - float(sm["score"])) < 1e-4
        # Verify 120s durable finite-flask boss sustain (empty-start + charged opener) + finite-flask clear!
        r_saved = v7sim.eval_campaign_stage_build(
            act,
            baseline["campaign_nodes"][sk],
            asc_nodes=sm.get("asc_nodes"),
            sa_supports=sm.get("sa_supports"),
            bon_supports=sm.get("bon_supports"),
            clear_skill_mode=str(sm.get("clear_skill_mode") or "blade_of_night"),
            travel_map=sm["travel_map"],
            karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
            campaign_choices=inv_b.resolve_pack_campaign_choices(baseline),
            campaign_jewel_mod=tuple(sm["jewel_mod_stat"]) if sm.get("jewel_mod_stat") else ("es_pct", 15.0),
            dagger_base=sm["dagger_base"],
            weapon_style=sm["weapon_style"],
            amulet_base=sm["amulet_base"],
            accessory_profile=sm["accessory_profile"],
            herald_mode=sm["herald_mode"],
            use_wind_dancer=sm["use_wind_dancer"],
            use_ghost_dance=sm["use_ghost_dance"],
            clarity_tier=sm["clarity_tier"],
            use_whispers=sm["has_whispers"],
            use_eclipse=sm["has_eclipse"],
            use_shroud_second_wind2=sm.get("use_shroud_second_wind2"),
            enforce_sustain=True,
            **opt._campaign_extra_skill_kwargs(sm),
        )
        assert r_saved is not None, f"Saved Act {act} winner failed 120s durable sustain qualification!"
        assert r_saved["boss_oom_events"] == 0 and r_saved["clear_oom_events"] == 0
        assert (r_saved.get("prebuilt_100_glory_120s_oom") or 0) == 0
        assert r_saved["steady_no_flask_sustain_ok"] is True and r_saved["steady_no_flask_oom"] == 0
        # Guard against missed legal single-support upgrades on the finalized settled travel map!
        # If a swap changes the canonical 6-Act travel map, verify total 6-Act campaign score on canonical travel.
        tmap_s = sm["travel_map"]
        cur_sups = list(sm["sa_supports"])
        cur_sc = float(sm["score"])
        c_nodes_int_all = {i: list(baseline["campaign_nodes"][str(i)]) for i in range(1, 7)}
        cur_tot_6 = sum(float(baseline["campaign_stage_meta"][str(i)]["score"]) for i in range(1, 7))
        for j in range(len(cur_sups)):
            other_fams = {_fam(cur_sups[idx]) for idx in range(len(cur_sups)) if idx != j}
            for cand_sup in v7sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[act]:
                if cand_sup in cur_sups or _fam(cand_sup) in other_fams:
                    continue
                trial_sups = cur_sups[:j] + [cand_sup] + cur_sups[j + 1 :]
                r_tr = v7sim.eval_campaign_stage_build(
                    act,
                    baseline["campaign_nodes"][sk],
                    asc_nodes=sm.get("asc_nodes"),
                    sa_supports=trial_sups,
                    bon_supports=sm["bon_supports"],
                    clear_skill_mode=sm["clear_skill_mode"],
                    travel_map=tmap_s,
                    karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
                    campaign_jewel_mod=tuple(sm["jewel_mod_stat"]) if sm.get("jewel_mod_stat") else ("es_pct", 15.0),
                    dagger_base=sm["dagger_base"],
                    weapon_style=sm["weapon_style"],
                    amulet_base=sm["amulet_base"],
                    accessory_profile=sm["accessory_profile"],
                    herald_mode=sm["herald_mode"],
                    use_wind_dancer=sm["use_wind_dancer"],
                    use_ghost_dance=sm["use_ghost_dance"],
                    clarity_tier=sm["clarity_tier"],
                    use_whispers=sm["has_whispers"],
                    use_eclipse=sm["has_eclipse"],
                    use_shroud_second_wind2=sm.get("use_shroud_second_wind2"),
                    enforce_sustain=True,
                    **opt._campaign_extra_skill_kwargs(sm),
                )
                if (
                    r_tr is not None
                    and float(r_tr["score"]) > cur_sc + 1e-3
                    and (not r_saved["steady_no_flask_sustain_ok"] or r_tr["steady_no_flask_sustain_ok"])
                ):
                    # Check whether canonical re-planning for this support changes travel & hurts total campaign score
                    trial_meta_all = {
                        str(i): (
                            {**baseline["campaign_stage_meta"][str(i)], "sa_supports": trial_sups}
                            if i == act
                            else dict(baseline["campaign_stage_meta"][str(i)])
                        )
                        for i in range(1, 7)
                    }
                    tr_reqs, tr_gattrs = inv_b.compute_campaign_stage_reqs_and_gear(trial_meta_all)
                    tmap_try = inv_b._plan_campaign_travel(
                        c_nodes_int_all,
                        tr_reqs,
                        tr_gattrs,
                        campaign_choices=inv_b.resolve_pack_campaign_choices(baseline),
                    )
                    assert tmap_try != tmap_s, (
                        f"Act {act}: legal same-travel swap {cur_sups} -> {trial_sups} scored "
                        f"{r_tr['score']:.4f} > {cur_sc:.4f}!"
                    )
                    tot_try = 0.0
                    all_ok_try = True
                    for oi in range(1, 7):
                        smo = trial_meta_all[str(oi)]
                        ro = v7sim.eval_campaign_stage_build(
                            oi,
                            c_nodes_int_all[oi],
                            asc_nodes=smo.get("asc_nodes"),
                            sa_supports=smo.get("sa_supports"),
                            bon_supports=smo["bon_supports"],
                            clear_skill_mode=smo["clear_skill_mode"],
                            travel_map=tmap_try,
                            karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
                            campaign_jewel_mod=tuple(smo["jewel_mod_stat"])
                            if smo.get("jewel_mod_stat")
                            else ("es_pct", 15.0),
                            dagger_base=smo["dagger_base"],
                            weapon_style=smo["weapon_style"],
                            amulet_base=smo["amulet_base"],
                            accessory_profile=smo["accessory_profile"],
                            herald_mode=smo["herald_mode"],
                            use_wind_dancer=smo["use_wind_dancer"],
                            use_ghost_dance=smo["use_ghost_dance"],
                            clarity_tier=smo["clarity_tier"],
                            use_whispers=smo["has_whispers"],
                            use_eclipse=smo["has_eclipse"],
                            use_shroud_second_wind2=smo.get("use_shroud_second_wind2"),
                            enforce_sustain=True,
                            **opt._campaign_extra_skill_kwargs(smo),
                        )
                        if ro is None or not ro.get("steady_no_flask_sustain_ok"):
                            all_ok_try = False
                            break
                        tot_try += float(ro["score"])
                    if all_ok_try:
                        assert tot_try <= cur_tot_6 + 1e-3, (
                            f"Act {act}: canonical swap {cur_sups} -> {trial_sups} beat 6-Act total "
                            f"({tot_try:.4f} > {cur_tot_6:.4f})!"
                        )


def test_r1_campaign_and_endgame_export_prose_and_gear_parity() -> None:
    """Verify generated .build files reflect actual exported campaign gear and accurate Eclipse/Momentum prose."""
    import json

    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    build_files = [P.INVOKER_STAGES_DIR / f"Invoker_Dagger_Act_{i}.build" for i in range(1, 7)]
    for act, bf in enumerate(build_files, 1):
        doc = json.loads(bf.read_text(encoding="utf-8"))
        sm = baseline["campaign_stage_meta"][str(act)]
        desc = doc["description"]
        assert "->Whispers" not in desc, f"Act {act} spacing bug '->Whispers' in description"
        if act == 5:
            assert "every Ambush" not in desc, "Act 5 must say Shades echo on Final Strike, not every Ambush"
        wep_slots = [sl for sl in doc["inventory_slots"] if sl["inventory_id"] == "Weapon1"]
        assert wep_slots, f"Act {act} missing Weapon1 inventory_slots"
        wep_text = " | ".join(sl["additional_text"] for sl in wep_slots)
        assert sm["dagger_base"] in wep_text
        assert ("Physical" if sm["weapon_style"] == "phys" else "Elemental") in wep_text
        if act == 1:
            assert "Iron Rune" not in wep_text, "Act 1 unruned daggers must not claim Iron Runes"
            if sm["dagger_base"] != "Skinning Knife":
                assert "Skinning Knife" not in wep_text

    # The short boss cue uses the selected burst skills, without assuming precharged Fury.
    late_doc = json.loads((P.INVOKER_STAGES_DIR / "Invoker_Dagger_Late_Endgame.build").read_text(encoding="utf-8"))
    late_desc = late_doc["description"]
    late_boss_ln = next(ln for ln in late_desc.splitlines() if ln.startswith("<orange>{Boss:}"))
    assert "Eclipse" in late_boss_ln and "Shroud" in late_boss_ln and "75G" in late_boss_ln
    assert "Unbound Avatar -> Eclipse" not in late_desc
    bon_entry = next(
        (g for g in late_doc["skills"] if g.get("id") == "Metadata/Items/Gems/SkillGemBladeOfNight"),
        None,
    )
    if bon_entry and any(
        s.get("id") == "Metadata/Items/Gems/SupportGemMomentum" for s in bon_entry.get("support_skills", ())
    ):
        assert "2m" in bon_entry["additional_text"] and "Shroud" in bon_entry["additional_text"]
        assert "2m" in late_desc
    # Eclipse tooltip drains Darkness (not Glory) and Act 6 XML Shroud is capped at Lv1
    ecl_entry = next((g for g in late_doc["skills"] if g.get("id") == "Metadata/Items/Gems/SkillGemEclipse"), None)
    assert ecl_entry is not None
    assert "Glory drain" not in ecl_entry["additional_text"]
    assert "Darkness drain" in ecl_entry["additional_text"]
    assert inv_b.skill_level_cap(6, "Shroud") == 1
    # Act 6 stage description MUST mention equipped Eclipse even when Whispers of the Damned is NOT equipped!
    act6_doc = json.loads((P.INVOKER_STAGES_DIR / "Invoker_Dagger_Act_6.build").read_text(encoding="utf-8"))
    if baseline["campaign_stage_meta"]["6"].get("has_eclipse"):
        assert "Eclipse" in act6_doc["description"]
        assert (
            "Shroud ->" in act6_doc["description"] and "Eclipse" in act6_doc["description"]
        ) or "Eclipse>" in act6_doc["description"]
    import xml.etree.ElementTree as ET

    root_x = ET.fromstring((P.INVOKER_POB_DIR / "invoker.xml").read_text(encoding="utf-8"))
    act6_ss = root_x.findall("./Skills/SkillSet")[5]
    shroud_gems_a6 = [g for g in act6_ss.findall(".//Gem") if g.attrib.get("nameSpec") == "Shroud"]
    assert shroud_gems_a6 and shroud_gems_a6[0].attrib.get("level") == "1", (
        f"Act 6 XML Shroud must be Lv1, got {[g.attrib for g in shroud_gems_a6]}"
    )


def test_r2_campaign_lunaris_overabundance_and_all_fail_guard(monkeypatch) -> None:
    """R2 regressions:
    - Lunaris Boosted (Moon Dagger): 100% Physical->Cold conversion + +100% Freeze Buildup on player Ambush ONLY.
    - Overabundance II: 40% less duration on SA-sourced Shades ONLY (Shroud Shades keep full 6.0s).
    - optimize_campaign_stages raises RuntimeError if no candidate path qualifies (never returns invalid default).
    """
    baseline = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    n2 = baseline["campaign_nodes"]["2"]
    # 1) Lunaris Boosted (Moon Dagger, phys, no Blizzard/Cold Attunement): 100% Phys->Cold on player Ambush ->
    #    Elemental Armament II (25% more Ele) MUST strictly boost boss DPS vs an identical-mechanics non-Ele support!
    kw2 = {
        "asc_nodes": ["9994", "23415", "8143"],  # No Cold ascendancy
        "dagger_base": "Moon Dagger",
        "weapon_style": "phys",
        "amulet_base": "Lunar Amulet",
        "accessory_profile": "attr_life",
        "herald_mode": "none",
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "clarity_tier": 0,
        "use_whispers": False,
        "use_eclipse": False,
        "enforce_sustain": False,
    }
    r_moon_ea = v7sim.eval_campaign_stage_build(
        2, n2, sa_supports=["Efficiency I", "Magnified Area I", "Elemental Armament II"], **kw2
    )
    r_moon_emb = v7sim.eval_campaign_stage_build(
        2, n2, sa_supports=["Efficiency I", "Magnified Area I", "Embitter"], **kw2
    )
    assert r_moon_ea is not None and r_moon_emb is not None
    # Embitter converts extra damage to Cold (0 extra on phys-only without Cold Attunement), while EleArm II boosts
    # Moon Dagger's 100%-converted Cold Ambush hits by +25% more Ele!
    assert r_moon_ea["boss_dps"] > r_moon_emb["boss_dps"]

    # 2) Overabundance II SA-only 40% less Shade duration documented & applied cleanly
    m4 = baseline["campaign_stage_meta"]["4"]
    r4_chk = v7sim.eval_campaign_stage_build(
        4,
        baseline["campaign_nodes"]["4"],
        asc_nodes=m4.get("asc_nodes"),
        sa_supports=m4.get("sa_supports"),
        bon_supports=m4.get("bon_supports") or None,
        clear_skill_mode=m4.get("clear_skill_mode") or "blade_of_night",
        travel_map=m4.get("travel_map"),
        karui_lesson=baseline["early"].get("karui_lesson", "kaom"),
        dagger_base=m4["dagger_base"],
        weapon_style=m4["weapon_style"],
        amulet_base=m4["amulet_base"],
        accessory_profile=m4["accessory_profile"],
        herald_mode=m4["herald_mode"],
        use_wind_dancer=m4["use_wind_dancer"],
        use_ghost_dance=m4["use_ghost_dance"],
        clarity_tier=m4["clarity_tier"],
        use_whispers=m4["has_whispers"],
        use_eclipse=m4["has_eclipse"],
        campaign_choices=inv_b.resolve_pack_campaign_choices(baseline),
        enforce_sustain=True,
    )
    assert r4_chk is not None
    assert "40% less w/ Overabundance II" in r4_chk["assumptions_and_proxies"]["shade_dash_rule"]
    assert "Shroud-sourced Shades stay full 6.0s" in r4_chk["assumptions_and_proxies"]["shade_dash_rule"]

    # 3) Multi-path finalization happy path + all-fail guard on _finalize_and_select_campaign_paths!
    early_base = sorted(baseline["early"].get("jewel_base_nodes", baseline["early"]["nodes"]), key=int)
    fwd_stub = {
        "campaign_nodes": {str(k): list(baseline["campaign_nodes"][str(k)]) for k in range(1, 7)},
        "campaign_jewels": {str(k): list(baseline["campaign_jewels"][str(k)]) for k in range(1, 7)},
        "campaign_stage_meta": {str(k): dict(baseline["campaign_stage_meta"][str(k)]) for k in range(1, 7)},
        "campaign_evidence": {},
    }
    inc_stub = {
        "campaign_nodes": {str(k): list(baseline["campaign_nodes"][str(k)]) for k in range(1, 7)},
        "campaign_jewels": {str(k): list(baseline["campaign_jewels"][str(k)]) for k in range(1, 7)},
        "campaign_stage_meta": {str(k): dict(baseline["campaign_stage_meta"][str(k)]) for k in range(1, 7)},
        "campaign_evidence": {},
    }
    sel = opt._finalize_and_select_campaign_paths(
        [("prior_incumbent_forward_replayed", inc_stub)],
        fwd_stub,
        early_set_only=set(early_base),
        early_asc_set=set(baseline["early"].get("asc_nodes") or ()),
        karui_lesson=str(baseline["early"].get("karui_lesson", "kaom")),
        endgame_nested=baseline,
        max_act6_to_early_respec=10,
    )
    assert (
        sel["campaign_evidence"]["_campaign_path_competition"]["winner_strategy"] == "prior_incumbent_forward_replayed"
    )

    monkeypatch.setattr(
        inv_b,
        "_plan_campaign_travel",
        lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("forced_travel_plan_failure")),
    )
    with pytest.raises(RuntimeError, match="All campaign candidate paths failed"):
        opt._finalize_and_select_campaign_paths(
            [("forward_from_early", fwd_stub)],
            fwd_stub,
            early_set_only=set(early_base),
            early_asc_set=set(baseline["early"].get("asc_nodes") or ()),
            karui_lesson=str(baseline["early"].get("karui_lesson", "kaom")),
            endgame_nested=baseline,
            max_act6_to_early_respec=10,
        )


def test_invoker_ee_q0_no_unbound_campaign_bon_and_utility_links(monkeypatch) -> None:
    """Regression guard: EE-mandatory Q0 (no Unbound), Campaign BoN Acts 1-6, full utility/Herald audit, XML byte preservation."""
    import json
    import xml.etree.ElementTree as ET

    from sebbuild_poe2.core import special_variants as sv
    from sebbuild_poe2.invoker import items as v7it

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    v8 = doc["v8_2_nested"]
    se = v8["search_evidence"]

    # 1. All 4 endgame stages: policy-legal Monk ascendancy, EE at 0Q when taken, utility_link_audit populated
    for tk, st_num in (("early", 7), ("mid", 8), ("late", 9), ("chase", 10)):
        rec = v8[tk]
        asc = set(rec.get("asc_nodes") or ())
        assert opt.passes_endgame_ascendancy_policy(rec), f"{tk} failed Monk ascendancy policy: {asc}"
        ok_asc, err_asc = v7sim.validate_ascendancy_tree(list(asc), max_points=8)
        assert ok_asc, f"{tk} illegal ascendancy tree: {err_asc}"
        if "52448" in asc:
            assert int(rec["offense"]["ee_quality"]) == 0, f"{tk} EE tree grant must be quality=0"
        ua = se[tk].get("utility_link_audit")
        assert isinstance(ua, dict) and ua.get("final_skill_links"), f"{tk} missing utility_link_audit"
        sbar = inv_b.stage_skill_bar(st_num, rec)
        bar_map = {sk: sups for sk, sups, _ in sbar}
        c_mode = str(rec.get("clear_skill_mode") or "blade_of_night").strip().lower()
        assert c_mode in ("blade_of_night", "shadow_assault", "whirling_blades"), (
            f"{tk} unexpected clear_skill_mode: {c_mode}"
        )
        if c_mode == "blade_of_night":
            assert bar_map["Blade of Night"] == rec["clearing"]["clear_supports"] == rec["bon_supports"]
            assert any(s in ("Magnified Area II", "Vorana's Siege") for s in bar_map["Blade of Night"])
        elif c_mode == "whirling_blades":
            assert bar_map.get("Whirling Blades"), f"{tk} whirling_blades clear missing supported Whirling Blades"
        else:
            assert bar_map.get("Shadow Assault"), f"{tk} shadow_assault clear missing supported Shadow Assault"
        comparison = se[tk]["clear_architecture_comparison"]
        if comparison.get("best_eligible_overall") is not None:
            assert comparison["best_eligible_overall"]["clear_skill_mode"] in (
                "blade_of_night",
                "shadow_assault",
                "whirling_blades",
            )
        if "Ghost Dance" in bar_map:
            assert "Cooldown Recovery II" in bar_map["Ghost Dance"], (
                f"{tk} Ghost Dance dropped Cooldown Recovery II: {bar_map['Ghost Dance']}"
            )
    if str(v8["chase"].get("clear_skill_mode") or "blade_of_night").strip().lower() == "blade_of_night":
        assert 4 <= len(v8["chase"].get("bon_supports") or ()) <= 5
        assert int(v8["chase"].get("bon_quality") or 0) in (0, 20)

    # 2. All 6 campaign Acts: legal ascendancy tree, Blade of Night clear, 0 pack fails, 120s no-flask sustain
    any_unbound = any("64031" in set(v8[tk].get("asc_nodes") or ()) for tk in ("early", "mid", "late", "chase"))
    for act in range(1, 7):
        cm = v8["campaign_stage_meta"][str(act)]
        cm_asc = list(cm.get("asc_nodes") or ())
        if cm_asc:
            ok_ca, err_ca = v7sim.validate_ascendancy_tree(cm_asc, max_points=int(inv_b.STAGE_META[act][3]))
            assert ok_ca, f"Act {act} illegal ascendancy tree: {err_ca}"
            if "64031" in cm_asc:
                any_unbound = True
        allowed_camp_modes = (
            ("blade_of_night", "shadow_assault", "whirling_blades")
            if act >= 3
            else (
                "blade_of_night",
                "shadow_assault",
            )
        )
        assert str(cm.get("clear_skill_mode") or "blade_of_night").strip().lower() in allowed_camp_modes, (
            f"Act {act} invalid clear_skill_mode: {cm.get('clear_skill_mode')}"
        )
        assert int(cm.get("clear_packs_failed", 0)) == 0
        assert int(cm.get("clear_tough_pack_failed", 0)) == 0
        assert cm.get("steady_no_flask_sustain_ok") is True, f"Act {act} failed 120s no-flask sustain gate"

    # 3. No stray Unbound references in generated guides/XML when Unbound is unallocated + Mana/ManaUnreserved
    if not any_unbound:
        for p in list(P.INVOKER_STAGES_DIR.glob("*.build")) + [
            P.INVOKER_POB_DIR / "invoker.xml",
            P.INVOKER_STAGES_DIR.parent / "Invoker_ShadowAssault_Eclipse_1.0.build",
        ]:
            assert "Unbound" not in p.read_text(encoding="utf-8"), f"Stray Unbound reference in {p}"

    saved_xml = (P.INVOKER_POB_DIR / "invoker.xml").read_text(encoding="utf-8")
    root = ET.fromstring(saved_xml)
    chase_mana = int(v8["chase"]["sustain"]["mana"])
    for stat_name in ("Mana", "ManaUnreserved"):
        els = root.findall(f"./Build/PlayerStat[@stat='{stat_name}']")
        assert len(els) == 1 and int(float(els[0].attrib["value"])) == chase_mana
    pub1 = inv_b.verified_share_xml(saved_xml, doc, upload=False)
    pub2 = inv_b.verified_share_xml(pub1, doc, upload=False)
    assert pub1 == pub2
    assert saved_xml.partition("</Build>")[2] == pub1.partition("</Build>")[2]
    assert ehp_gate.compute_xml_gameplay_hash(pub1) == ehp_gate.compute_xml_gameplay_hash(saved_xml)
    minimal_xml = "<PathOfBuilding2><Build/></PathOfBuilding2>"
    minimal_doc = {
        "pob_ehp_verification": ehp_gate.make_pob_ehp_verification_record(
            minimal_xml, {"late": 20000.0, "chase": 25000.0}
        )
    }
    # Live PoB validates the tree before the share builder checks the active skill set.
    if ehp_gate.has_live_pob_ehp_env():
        with pytest.raises(ValueError, match="missing <Tree>"):
            inv_b.verified_share_xml(minimal_xml, minimal_doc, upload=False)
    with monkeypatch.context() as offline:
        offline.delenv("SEBBUILD_POB2_SRC", raising=False)
        with pytest.raises(ValueError, match="Expected the Invoker export to open on Chase"):
            inv_b.verified_share_xml(minimal_xml, minimal_doc, upload=False)

    # 4. Phys-iron Vaal extra dagger socket uses valid 'Perfect Iron Rune (Weapon)' augment key
    bl = v7it.build_v7_dagger_loadout("late", weapon_style="phys", rune_profile="phys_iron")
    v_obj = next(
        v
        for v in sv.get_all_special_variants().values()
        if v.slot == "Weapon1" and v.mechanism == "ordinary_vaal_socket"
    )
    bi, fi = v7it.build_special_variant_audit_pair(
        "late", v_obj, baseline_items=bl, weapon_style="phys", rune_profile="phys_iron"
    )
    assert bi is not None and fi is not None and "Perfect Iron Rune (Weapon)" in fi.augments


def test_invoker_campaign_herald_bon_as_and_spirit_polish_regressions() -> None:
    """Regression guards for PR #39 review #1 (Ash/Ice/Thunder/BoN AS) and endgame Spirit polish & audit text."""
    import json

    from sebbuild_poe2.core import gem_meta as gm

    # 1. Herald of Ash must NOT receive Elemental Focus (blocks Ignite), Elemental Armament II, or Chaos Attunement
    for st in range(1, 7):
        bar = v7sim.resolve_campaign_skill_bar_config(st, herald_mode="ash", spirit_avail=60)
        assert bar is not None
        h_sups = set(bar["herald_supports"])
        assert "Elemental Focus" not in h_sups, f"Act {st} Herald of Ash linked Elemental Focus!"
        assert "Elemental Armament II" not in h_sups, f"Act {st} Herald of Ash linked Elemental Armament II!"
        assert "Chaos Attunement" not in h_sups, f"Act {st} Herald of Ash linked Chaos Attunement!"
    eg_ash = v7sim.resolve_endgame_skill_bar_config(
        "late",
        sa_supports=("Efficiency II",),
        herald_mode="ash",
        use_unbound=False,
        use_ee=True,
        ee_supports=(),
    )
    assert "Elemental Focus" not in set(eg_ash["herald_sups"])

    # 2. Shroud Rapid Attacks II must NOT leak +20% AS into campaign Blade of Night (Acts 4-6)
    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    v8 = doc["v8_2_nested"]
    se = v8["search_evidence"]
    # First Act 4-6 tree whose fixed travel map carries a pack-clearing Blade of Night + Herald of Ice bar
    # (SA-cleared acts store no BoN links, so they get the Act-default ones).
    for a_bon in ("4", "5", "6"):
        a4_meta = v8["campaign_stage_meta"][a_bon]
        r_a4 = v7sim.eval_campaign_stage_build(
            int(a_bon),
            v8["campaign_nodes"][a_bon],
            asc_nodes=a4_meta.get("asc_nodes"),
            sa_supports=a4_meta.get("sa_supports"),
            bon_supports=a4_meta.get("bon_supports") or None,
            clear_skill_mode="blade_of_night",
            travel_map=None,
            herald_mode="ice",
            use_wind_dancer=False,
            use_ghost_dance=False,
            use_grim_bargain=False,
            weapon_style=a4_meta.get("weapon_style") or "ele",
            dagger_base=a4_meta.get("dagger_base"),
            amulet_base=a4_meta.get("amulet_base"),
            accessory_profile=a4_meta.get("accessory_profile") or "attr_life",
        )
        if r_a4 is not None and r_a4["clear_packs_failed"] == 0:
            break
    assert r_a4 is not None and r_a4["clear_packs_failed"] == 0
    # Verify Shroud AS is derived from unsupported base in source (no as_inc_shroud_clear in bon_as_inc)
    sim_src = (P.REPO_ROOT / "src" / "sebbuild_poe2" / "invoker" / "sim.py").read_text(encoding="utf-8")
    assert "bon_as_inc = as_inc_base_clear + bon_rapid_inc" in sim_src
    assert "bon_as_inc = as_inc_shroud_clear" not in sim_src

    # 3. Ignite only damages during elapsed time. Simultaneous overkills do not stack.
    from sebbuild_poe2.core.mechanics import ignite_damage_over_interval

    burns = [(0.0, 1000.0), (0.0, 800.0), (2.0, 500.0)]
    assert ignite_damage_over_interval(burns, 0, 0) == 0
    assert ignite_damage_over_interval(burns, 0, 0.25) == pytest.approx(50)
    assert ignite_damage_over_interval(burns, 0, 8) == pytest.approx(1200)

    # 4. Campaign Herald of Ice / Thunder use exact Lv4-20 tables at real exported gem level
    assert gm.max_legal_gem_lv("Herald of Ice", 44, 50, 80, 80, cap_override=20) == 11
    assert (
        'hoi_lv_real = gm.max_legal_gem_lv("Herald of Ice", lv, tot_str, tot_dex, tot_int, cap_override=20)' in sim_src
    )
    assert (
        'hot_lv_real = gm.max_legal_gem_lv("Herald of Thunder", lv, tot_str, tot_dex, tot_int, cap_override=20)'
        in sim_src
    )

    # 5. Endgame Spirit polish: Precision I when >=10 free Spirit allows, >=95% hit chance, accurate audit text.
    for tk in ("early", "mid", "late", "chase"):
        rec = v8[tk]
        has_meta = str(rec.get("meta_trigger_mode") or "none") != "none"
        sp = rec["spirit"]
        free_sp = int(sp["avail"]) - int(sp["used"])
        assert free_sp >= 0
        if not has_meta and int(rec.get("precision_tier", 0)) >= 1 and tk in ("late", "chase"):
            assert float(rec["offense"]["hit_pct"]) >= 99.0, f"{tk} expected >=99.0% boss hit chance with Precision I"
        else:
            assert float(rec["offense"]["hit_pct"]) >= 95.0, f"{tk} hit chance too low"
        ua = se[tk]["utility_link_audit"]
        for sk, reason in ua["unfilled_slot_reasons"].items():
            assert "+15 to +40" not in reason, f"{tk} {sk} stale '+15 to +40' claim: {reason}"
            if free_sp > 0:
                assert "fully allocated" not in reason.lower(), (
                    f"{tk} {sk} falsely claimed 'fully allocated' with {free_sp} free Spirit: {reason}"
                )
    assert int(v8["mid"].get("clarity_tier", 0)) in (0, 1, 2) and v8["mid"]["sustain"]["sustain_ok"]


def test_invoker_shroud_persistence_stealth_break_and_rotation_parity() -> None:
    """Regression guard: Shroud uses/CD persist across packs (paused in Stealth), Ambush-break reset & rotation parity."""
    import json

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    v8 = doc["v8_2_nested"]

    # 1. Campaign Acts 1-6: Shroud uses/CD persist across packs; never-reset casts < 6 with 0 resets and 0 failed casts
    for act in range(1, 7):
        sm = v8["campaign_stage_meta"][str(act)]
        sens = sm.get("shroud_reset_sensitivity") or {}
        assert sens == sm["assumptions_and_proxies"]["shroud_reset_sensitivity"]
        assert sens["break_on_use"]["clear_dps"] == sm["clear_standard_dps"]
        entry = sm["momentum_entry_sensitivity"]
        assert entry == sm["assumptions_and_proxies"]["momentum_entry_sensitivity"]
        assert entry["close_0m"]["clear_dps"] == sm["clear_standard_dps"]
        assert set(sens.keys()) == {"break_on_use", "non_ambush_only", "never"}
        assert sens["never"]["shroud_resets"] == 0
        assert sens["never"]["shroud_casts"] < 6, f"Act {act} never-reset still got 6 Shroud casts!"
        assert sens["never"]["packs_failed"] == 0
        assert sens["non_ambush_only"]["packs_failed"] == 0
        assert (
            sens["break_on_use"]["shroud_casts"]
            >= sens["non_ambush_only"]["shroud_casts"]
            >= sens["never"]["shroud_casts"]
        )
    # Direct live sim check on Act 1 (never vs break_on_use)
    sm1 = v8["campaign_stage_meta"]["1"]
    r_a1_never = v7sim.eval_campaign_stage_build(
        1,
        v8["campaign_nodes"]["1"],
        sa_supports=sm1["sa_supports"],
        bon_supports=sm1["bon_supports"],
        travel_map=sm1["travel_map"],
        dagger_base=sm1["dagger_base"],
        weapon_style=sm1["weapon_style"],
        amulet_base=sm1["amulet_base"],
        accessory_profile=sm1["accessory_profile"],
        herald_mode=sm1["herald_mode"],
        use_wind_dancer=bool(sm1.get("use_wind_dancer", False)),
        use_jagged_edge=bool(sm1.get("use_jagged_edge", False)),
        use_ethereal_knives=bool(sm1.get("use_ethereal_knives", False)),
        shroud_reset_mode="never",
        enforce_sustain=True,
    )
    assert r_a1_never is not None
    assert r_a1_never["paid_casts"].get("shroud_clear", 0) < 6
    assert r_a1_never["failed_casts"].get("shroud_clear", 0) == 0

    # 2. Endgame Stages 7-10: Shroud uses/CD persist across packs; Chase 1-shot distinguishes break_on_use/non_ambush/never
    for tk in ("early", "mid", "late", "chase"):
        sens = v8[tk]["clearing"]["shroud_reset_sensitivity"]
        assert set(sens.keys()) == {"break_on_use", "non_ambush_only", "never"}
        assert sens["never"]["shroud_resets_4packs_std"] == 0
        if tk != "early":
            assert sens["never"]["shroud_casts_4packs_std"] < 4, f"{tk} never-reset still got 4 Shroud casts!"
        else:
            assert sens["never"]["shroud_casts_4packs_std"] <= sens["break_on_use"]["shroud_casts_4packs_std"]
        assert all(sens[m]["sustain_ok"] for m in sens)
    cs_tier = next(
        (tk for tk in ("chase", "late", "mid") if v8[tk].get("clear_skill_mode") != "whirling_blades"), "mid"
    )
    cs = v8[cs_tier]["clearing"]["shroud_reset_sensitivity"]
    assert (
        cs["break_on_use"]["shroud_casts_4packs_std"]
        >= cs["non_ambush_only"]["shroud_casts_4packs_std"]
        > cs["never"]["shroud_casts_4packs_std"]
    )

    # 3. Rotation summary & guide parity with sim.py:5782,5887 (100 Glory, >=15 Darkness, hold Shroud at 75+ Glory)
    for tk, fname in (
        ("early", "Invoker_Dagger_Early_Endgame.build"),
        ("mid", "Invoker_Dagger_Mid_Endgame.build"),
        ("late", "Invoker_Dagger_Late_Endgame.build"),
        ("chase", "Invoker_Dagger_Chase.build"),
    ):
        rs = v8[tk]["rotation_summary"]
        assert "100 Glory" in rs["boss_opener"] and ">=15 Darkness" in rs["boss_opener"]
        assert "Glory < 75" in rs["boss_recurring"] and "75+ Glory" in rs["boss_recurring"]
        guide = json.loads((P.INVOKER_STAGES_DIR / fname).read_text())["description"]
        boss_ln = next(ln for ln in guide.splitlines() if ln.startswith("<orange>{Boss:}"))
        clear_ln = next(ln for ln in guide.splitlines() if "{Clear:}" in ln)
        assert "Eclipse" in boss_ln and "Shroud" in boss_ln and "75G" in boss_ln and "100G" in boss_ln
        if str((v8[tk].get("utility_supports") or {}).get("whispers_cast_mode", "eclipse_only")) != "never":
            assert "Whisp" in boss_ln
        else:
            assert "Whisp" not in boss_ln
        clear_sk = v8[tk]["clearing"]["clear_skill"]
        assert clear_sk in clear_ln or (clear_sk == "Blade of Night" and "Blade" in clear_ln)
    for act in (4, 5, 6):
        doc = json.loads((P.INVOKER_STAGES_DIR / f"Invoker_Dagger_Act_{act}.build").read_text())
        shroud = next(sk for sk in doc["skills"] if sk["id"] == inv_b.GEM_META["Shroud"]["id"])
        has_second_wind = any(sup["id"] == inv_b.GEM_META["Second Wind II"]["id"] for sup in shroud["support_skills"])
        assert has_second_wind == v8["campaign_stage_meta"][str(act)]["use_shroud_second_wind2"]

    # 4. Behavioral checks: campaign Spirit winners, Ash no-instant-burst, & unmodeled defensive tie-filler disclosure
    dead_herald_compared = 0
    for act in (3, 4, 5, 6):
        sm = v8["campaign_stage_meta"][str(act)]
        jm = sm.get("jewel_mod_stat")
        kw = {
            "asc_nodes": sm.get("asc_nodes"),
            "sa_supports": sm["sa_supports"],
            "bon_supports": sm["bon_supports"],
            "travel_map": sm["travel_map"],
            "campaign_jewel_mod": tuple(jm) if jm else ("es_pct", 15.0),
            "dagger_base": sm["dagger_base"],
            "weapon_style": sm["weapon_style"],
            "amulet_base": sm["amulet_base"],
            "accessory_profile": sm["accessory_profile"],
            "use_whispers": sm["has_whispers"],
            "use_eclipse": sm["has_eclipse"],
            "use_shroud_second_wind2": sm.get("use_shroud_second_wind2"),
            "enforce_sustain": True,
        }
        # Isolate the dead-Herald case even when the shipped dagger can freeze: Elemental Focus on the act's clear skill.
        kw["clear_skill_mode"] = sm.get("clear_skill_mode") or "blade_of_night"
        clear_links_key = "sa_supports" if kw["clear_skill_mode"] == "shadow_assault" else "bon_supports"
        if "Elemental Focus" not in sm[clear_links_key]:
            kw[clear_links_key] = [*sm[clear_links_key][:-1], "Elemental Focus"]
        r_wd_gd = v7sim.eval_campaign_stage_build(
            act,
            v8["campaign_nodes"][str(act)],
            herald_mode="none",
            use_wind_dancer=True,
            use_ghost_dance=True,
            clarity_tier=0,
            **kw,
        )
        r_wd_ice = v7sim.eval_campaign_stage_build(
            act,
            v8["campaign_nodes"][str(act)],
            herald_mode="ice",
            use_wind_dancer=True,
            use_ghost_dance=False,
            clarity_tier=0,
            **kw,
        )
        # Keep the same attribute-legal gear on both sides of the comparison (skip acts whose fixed travel map
        # cannot carry both alternate Spirit setups).
        if r_wd_gd is None or r_wd_ice is None:
            continue
        assert r_wd_gd["score"] > r_wd_ice["score"]
        dead_herald_compared += 1
    assert dead_herald_compared >= 1
    # Act 1: every comparison runs on one explicit, identical travel map (no automatic per-build attribute split).
    sm1_kw = {
        "asc_nodes": sm1.get("asc_nodes"),
        "sa_supports": sm1["sa_supports"],
        "bon_supports": sm1["bon_supports"],
        "dagger_base": sm1["dagger_base"],
        "weapon_style": sm1["weapon_style"],
        "amulet_base": sm1["amulet_base"],
        "accessory_profile": sm1["accessory_profile"],
        "use_whispers": sm1["has_whispers"],
        "use_eclipse": sm1["has_eclipse"],
        "use_ethereal_knives": bool(sm1.get("use_ethereal_knives", False)),
    }
    a1_nodes = v8["campaign_nodes"]["1"]
    spirit_cfgs = {
        "wd": {"herald_mode": "none", "use_wind_dancer": True, "use_jagged_edge": False},
        "ash": {"herald_mode": "ash", "use_wind_dancer": False, "use_jagged_edge": False},
        "je": {"herald_mode": "none", "use_wind_dancer": False, "use_jagged_edge": True},
        "none": {"herald_mode": "none", "use_wind_dancer": False, "use_jagged_edge": False},
    }

    def _a1(cfg: str, tmap: dict[str, str], *, amulet_override: str | None = None) -> dict | None:
        kw_a1 = {**sm1_kw, "amulet_base": amulet_override} if amulet_override else sm1_kw
        return v7sim.eval_campaign_stage_build(
            1, a1_nodes, use_ghost_dance=False, clarity_tier=0, travel_map=tmap, **spirit_cfgs[cfg], **kw_a1
        )

    # (a) Herald of Ash gives no unearned instant burst over no Herald on the SAME pinned travel map.
    ship_tm = dict(sm1["travel_map"])
    a1_attr = sorted((n for n in a1_nodes if n in v10.ATTR_NODES), key=int)
    ash_checked = False
    for am_try in (None, "Amber Amulet"):
        for tm_cand in [
            ship_tm,
            *(
                {
                    **ship_tm,
                    **{
                        n: ("str" if i < n_str else "dex" if i < n_str + n_dex else "int")
                        for i, n in enumerate(a1_attr)
                    },
                }
                for n_str in range(len(a1_attr) + 1)
                for n_dex in range(len(a1_attr) + 1 - n_str)
            ),
        ]:
            r_a1_ash = _a1("ash", tm_cand, amulet_override=am_try)
            r_a1_none = _a1("none", tm_cand, amulet_override=am_try)
            if r_a1_ash is not None and r_a1_none is not None:
                assert r_a1_ash["clear_standard_dps"] == r_a1_none["clear_standard_dps"]
                assert r_a1_ash["boss_dps"] == r_a1_none["boss_dps"]
                assert r_a1_ash["clear_dps"] <= r_a1_none["clear_dps"]
                ash_checked = True
                break
        if ash_checked:
            break
    assert ash_checked
    # (b) Spirit pick: compare Wind Dancer, Herald of Ash, and Jagged Edge over EVERY explicit split of Act 1's
    # attribute nodes, each pinned identically for all picks. The shipped pick's best legal split must not be beaten.
    best_by_pick: dict[str, float] = {}
    for n_str in range(len(a1_attr) + 1):
        for n_dex in range(len(a1_attr) + 1 - n_str):
            tm_split = {
                **ship_tm,
                **{n: ("str" if i < n_str else "dex" if i < n_str + n_dex else "int") for i, n in enumerate(a1_attr)},
            }
            for pick in ("wd", "ash", "je"):
                r_pick = _a1(pick, tm_split)
                if r_pick is not None:
                    best_by_pick[pick] = max(best_by_pick.get(pick, float("-inf")), float(r_pick["score"]))
    shipped_pick = "je" if sm1.get("use_jagged_edge") else ("wd" if sm1.get("use_wind_dancer") else "ash")
    assert shipped_pick in best_by_pick and _a1(shipped_pick, ship_tm) is not None
    for other_pick in ("wd", "ash", "je"):
        if other_pick != shipped_pick:
            assert best_by_pick[shipped_pick] >= best_by_pick.get(other_pick, float("-inf"))
    # Campaign Acts 1-6 & Endgame: any kept flashy Herald MUST pass its measured trigger gate (no dead Heralds).
    for act in range(1, 7):
        sm = v8["campaign_stage_meta"][str(act)]
        if str(sm.get("herald_mode") or "none").strip().lower() != "none":
            assert opt.passes_campaign_flashy_herald_gate(sm, require_herald=False), (
                f"Act {act} failed campaign flashy Herald gate: mode={sm.get('herald_mode')} "
                f"tough={sm.get('tough_pack_herald_events')} std={sm.get('clear_herald_events')}"
            )
        if act in (5, 6):
            assert sm["steady_no_flask_sustain_ok"]
    for tk in ("early", "mid", "late", "chase"):
        tk_rec = v8[tk]
        has_kept_herald = str(tk_rec.get("herald_mode") or "none").strip().lower() != "none" or bool(
            tk_rec.get("herald_of_chayula_active")
            or (tk_rec.get("monk_open_diag") or {}).get("herald_of_chayula_active")
        )
        if has_kept_herald:
            assert opt.passes_flashy_herald_gate(tk_rec), (
                f"Endgame {tk} failed flashy Herald gate: mode={tk_rec.get('herald_mode')} "
                f"dmg_ice={tk_rec.get('clear_damaging_ice_explosions')} "
                f"dmg_ice_2x={tk_rec.get('clear_2x_damaging_ice_explosions')} "
                f"dmg_ash={tk_rec.get('clear_ash_explosions')} "
                f"hot={tk_rec.get('clear_thunder_bolts')}"
            )
    # No unearned "Pack clear detonation" wording and zero internal simulator jargon in exported .build files
    for bp in P.INVOKER_STAGES_DIR.glob("*.build"):
        txt_b = bp.read_text(encoding="utf-8")
        assert "Pack clear detonation" not in txt_b, f"Stale detonation text in {bp}"
        assert "unmodeled" not in txt_b.lower(), f"Internal simulator jargon 'unmodeled' in {bp}"


def test_invoker_momentum_dash_gate_cc_average_and_heavy_swing_cost() -> None:
    """Behavioral guard: Momentum requires >=2m BoN dash (0 at close_0m), CC area avg 1.10/1.15, Heavy Swing 100% cost."""
    import json

    doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))
    v8 = doc["v8_2_nested"]

    # 1. Endgame Chase: Momentum gets 0 procs & 0 damage gain at close_0m, 4/4 procs & 1.40x at spaced_2_6m
    ch = dict(v8["chase"], clear_skill_mode="blade_of_night", ring_original_sin=False)
    base_4 = ["Magnified Area II", "Elemental Armament II", "Close Combat II", "Rapid Attacks II"]
    r_mom_0 = opt._eval_endgame_record_on_tmap(
        {
            **ch,
            "bon_supports_override": [*base_4, "Momentum"],
            "bon_supports": [*base_4, "Momentum"],
            "bon_quality": 20,
        },
        "chase",
        travel_map=None,
        detailed=True,
    )
    r_control = opt._eval_endgame_record_on_tmap(
        {
            **ch,
            "bon_supports_override": base_4,
            "bon_supports": base_4,
            "bon_quality": 20,
        },
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_mom_0 is not None and r_control is not None
    ms_mom = r_mom_0["clearing"]["momentum_entry_sensitivity"]
    assert ms_mom["close_0m"]["momentum_procs_4packs_std"] == 0
    assert ms_mom["spaced_2_6m"]["momentum_procs_4packs_std"] >= 3
    assert ms_mom["spaced_2_6m"]["ambush_dmg_sample"] == pytest.approx(
        ms_mom["close_0m"]["ambush_dmg_sample"] * 1.40, rel=0.005
    )
    assert (
        ms_mom["close_0m"]["ambush_dmg_sample"]
        == r_control["clearing"]["momentum_entry_sensitivity"]["close_0m"]["ambush_dmg_sample"]
    )
    # Efficiency trades opener damage for sustainable repeated attacks: a Herald of Ice Chase bar on
    # Embitter + Freeze makes real shatters in every pack at a lower BoN cost than the Momentum bar.
    ice_links = ["Magnified Area II", "Elemental Armament II", "Efficiency II", "Embitter", "Freeze"]
    ice_ch = {
        **ch,
        "ascendancy": "acolyte_of_chayula",
        "asc_nodes": None,
        "asc_overrides": {
            "chayula_waking_dream": True,
            "chayula_lucid_dreaming": True,
            "chayula_gift": True,
            "chayula_archon": True,
        },
        "herald_mode": "ice",
        "extra_spirit_buff": "none",
        "use_wb_glory_battery": False,
        "use_withering_presence": False,
        "use_mana_remnants": True,
        "clarity_tier": 0,
        "precision_tier": 0,
        "use_wind_dancer": False,
        "use_ghost_dance": False,
        "use_blasphemy_curse": False,
        "blasphemy_curse": None,
        "ring_polcirkeln": True,
        "boots_mode": "rare",
        "weapon_style": "phys",
        "gear_suffix_profile": "dual_leech_regen",
        "use_lavianga": True,
        "nodes": sorted(set(ch["nodes"]) | {"56349"}, key=int),
        "jewel_base_nodes": sorted(set(ch["jewel_base_nodes"]) | {"56349"}, key=int),
    }
    ice_ch.pop("travel_map", None)
    r_ice = opt._eval_endgame_record_on_tmap(
        {**ice_ch, "bon_supports": ice_links, "bon_supports_override": ice_links},
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_ice is not None
    assert all(row["non_herald_shatters"] > 0 for row in r_ice["clearing"]["ice_events_4packs"].values())
    assert r_ice["sustain"]["oom_events"] == 0
    assert r_ice["sustain"]["bon_cost"] < r_mom_0["sustain"]["bon_cost"]
    # No stage reserving Herald of Ice may leave its active clear attack blocked by Elemental Focus (Herald_of_Ice.txt:103-111)
    for tk in ("early", "mid", "late", "chase"):
        st_rec = v8[tk]
        if str(st_rec.get("herald_mode") or "none").lower() == "ice":
            clr_sups = (
                st_rec["bon_supports"]
                if st_rec.get("clear_skill_mode") == "blade_of_night"
                else st_rec["supports_list"]
            )
            assert "Elemental Focus" not in clr_sups, f"{tk} Herald of Ice blocked by Elemental Focus"
    for act in range(1, 7):
        sm = v8["campaign_stage_meta"][str(act)]
        if str(sm.get("herald_mode") or "none").lower() == "ice":
            assert "Elemental Focus" not in sm["bon_supports"], f"Act {act} Herald of Ice blocked by Elemental Focus"
    # Behavioral proof: swapping Embitter for Elemental Focus on the same Herald of Ice bar removes every
    # freeze and shatter, so the Herald would be dead weight (Herald_of_Ice.txt:103-111).
    ef_links = [*ice_links[:3], "Elemental Focus", "Freeze"]
    r_ice_ef = opt._eval_endgame_record_on_tmap(
        {**ice_ch, "bon_supports": ef_links, "bon_supports_override": ef_links},
        "chase",
        travel_map=None,
        detailed=True,
    )
    assert r_ice_ef is not None
    for row in r_ice_ef["clearing"]["ice_events_4packs"].values():
        assert row["freezes_before_kill"] == 0 and row["non_herald_shatters"] == 0
    assert r_ice_ef["clearing"]["clear_herald_dps"] == 0
    # 3x HP/poise stress on a real Herald of Ice Chase build (main's published physical Chase winner, Embitter +
    # Freeze on Blade of Night): the Embitter bar still clears packs with live Herald of Ice explosions and no OOM,
    # while the same bar with Elemental Focus deals zero Herald damage.
    hoi_fx = json.loads((P.REPO_ROOT / "tests" / "fixtures" / "monk_chase_herald_ice_embitter.json").read_text())
    hoi_fx.pop("_source")
    assert hoi_fx["herald_mode"] == "ice" and "Embitter" in hoi_fx["bon_supports"]
    hoi_ef_links = ["Elemental Focus" if s_ == "Embitter" else s_ for s_ in hoi_fx["bon_supports"]]
    from sebbuild_poe2.core import mechanics as _mech

    orig_life = _mech.MONSTER_LIFE_TABLE
    orig_poise = _mech.MONSTER_POISE_THRESHOLD_TABLE
    # Cap Shroud at Lv1 on the frozen physical Chase fixture so 3x HP x 60-pack stress tests clear+boss 0-OOM honestly.
    hoi_fx_3x = {**hoi_fx, "shroud_gem_lv_cap": 1}
    try:
        _mech.MONSTER_LIFE_TABLE = tuple(x * 3 for x in orig_life)
        _mech.MONSTER_POISE_THRESHOLD_TABLE = tuple(x * 3 for x in orig_poise)
        r_hoi_3x = opt._eval_endgame_record_on_tmap(hoi_fx_3x, "chase", travel_map=hoi_fx["travel_map"], detailed=True)
        r_hoi_ef_3x = opt._eval_endgame_record_on_tmap(
            {**hoi_fx_3x, "bon_supports": hoi_ef_links, "bon_supports_override": hoi_ef_links},
            "chase",
            travel_map=hoi_fx["travel_map"],
            detailed=True,
        )
    finally:
        _mech.MONSTER_LIFE_TABLE = orig_life
        _mech.MONSTER_POISE_THRESHOLD_TABLE = orig_poise
    assert r_hoi_3x is not None and r_hoi_ef_3x is not None
    assert r_hoi_3x["sustain"]["oom_events"] == 0
    assert r_hoi_3x["clearing"]["clear_packs_cleared_frac"] >= 0.7
    assert r_hoi_3x["clearing"]["clear_herald_dps"] > 0
    assert sum(row["damaging_ice_explosions"] for row in r_hoi_3x["clearing"]["ice_events_4packs"].values()) > 0
    assert r_hoi_ef_3x["clearing"]["clear_herald_dps"] == 0

    # 2. Campaign Acts 1-6: Heavy Swing has 100% cost multiplier (matches Rapid Attacks II 100%, not 120%)
    sm4 = v8["campaign_stage_meta"]["4"]
    r_hs = v7sim.eval_campaign_stage_build(
        4,
        v8["campaign_nodes"]["4"],
        sa_supports=["Cold Attunement", "Heavy Swing", "Rapid Attacks II", "Overabundance II"],
        bon_supports=["Cold Attunement", "Heavy Swing", "Rapid Attacks II", "Ice Bite II"],
        dagger_base=sm4["dagger_base"],
        amulet_base=sm4["amulet_base"],
        travel_map=None,
    )
    r_ef = v7sim.eval_campaign_stage_build(
        4,
        v8["campaign_nodes"]["4"],
        sa_supports=["Cold Attunement", "Elemental Focus", "Rapid Attacks II", "Overabundance II"],
        bon_supports=["Cold Attunement", "Elemental Focus", "Rapid Attacks II", "Ice Bite II"],
        dagger_base=sm4["dagger_base"],
        amulet_base=sm4["amulet_base"],
        travel_map=None,
    )
    assert (
        r_hs is not None
        and r_ef is not None
        and r_hs["bon_cost"] == r_ef["bon_cost"]
        and r_hs["sa_cost"] == r_ef["sa_cost"]
    )

    # 3. Campaign Momentum gets 0 procs at close_0m and >0 procs at spaced_3_2m (real >=2.0m BoN dash)
    sm2 = v8["campaign_stage_meta"]["2"]
    r_c2_mom = v7sim.eval_campaign_stage_build(
        2,
        v8["campaign_nodes"]["2"],
        sa_supports=sm2["sa_supports"],
        bon_supports=["Cold Attunement", "Rapid Attacks I", "Momentum"],
        asc_nodes=sm2.get("asc_nodes"),
        travel_map=sm2["travel_map"],
        dagger_base=sm2["dagger_base"],
        weapon_style=sm2["weapon_style"],
        amulet_base=sm2["amulet_base"],
        accessory_profile=sm2["accessory_profile"],
        herald_mode=sm2["herald_mode"],
        use_wind_dancer=sm2["use_wind_dancer"],
        use_whispers=sm2["has_whispers"],
        use_eclipse=sm2["has_eclipse"],
    )
    assert r_c2_mom is not None
    cms = r_c2_mom["assumptions_and_proxies"]["momentum_entry_sensitivity"]
    assert cms["close_0m"]["momentum_procs"] == 0 and cms["spaced_3_2m"]["momentum_procs"] > 0

    # 4. No Act 1-6 winner keeps dead Momentum at close_0m
    for act in range(1, 7):
        assert "Momentum" not in v8["campaign_stage_meta"][str(act)]["bon_supports"]


def test_exported_invoker_clear_survives_freeze_threshold_stress():
    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    maps = inv_b.plan_10stage_travel_maps_for_results(pack)
    cc = inv_b.resolve_pack_campaign_choices(pack)
    for i in range(1, 7):
        rec = pack["campaign_stage_meta"][str(i)]
        result = opt.replay_campaign_clear(
            i, rec, pack["campaign_nodes"][str(i)], maps[i], pack["early"]["karui_lesson"], campaign_choices=cc
        )
        result_2 = opt.replay_campaign_clear(
            i, rec, pack["campaign_nodes"][str(i)], maps[i], pack["early"]["karui_lesson"], campaign_choices=cc
        )
        assert result is not None and result_2 is not None
        assert result["score"] == result_2["score"] and result["score"] > 0.0
        if rec.get("jewel_mod") == "Emerald:inc_dmg_vs_rare_unique":
            control = opt.replay_campaign_clear(
                i,
                dict(rec, jewel_mod="none", jewel_mod_stat=["inc_hit_boss", 0.0]),
                pack["campaign_nodes"][str(i)],
                maps[i],
                pack["early"]["karui_lesson"],
                campaign_choices=cc,
            )
            assert result["boss_dps"] > control["boss_dps"]
            assert result["clear_dps"] == control["clear_dps"]
        if rec["herald_mode"] in ("ash", "thunder"):
            alternate = result["tough_pack_2x_herald_events"]
            assert alternate["sustained"] and alternate["packs_with_grasp_or_herald"] == 4
            missing = dict(alternate, packs_with_grasp_or_herald=3)
            assert not opt.passes_campaign_flashy_herald_gate(dict(result, tough_pack_2x_herald_events=missing))
        if rec["herald_mode"] == "ice":
            assert result["tough_freeze_margin_packs"] == 4
            for key in ("hp1_threshold2", "hp2_threshold2", "hp3_threshold3"):
                assert result["freeze_stress"][key]["packs_with_non_rare_shatter"] == 4
                assert result["freeze_stress"][key]["sustained"]
            assert not opt.passes_campaign_flashy_herald_gate(dict(result, tough_freeze_margin_packs=3))
    for i, tier in enumerate(("early", "mid", "late", "chase"), 7):
        result = opt._eval_endgame_record_on_tmap(pack[tier], tier, maps[i])
        assert opt.passes_endgame_ascendancy_policy(result) and opt.passes_endgame_acceptance(result, tier)
        audit = inv_b.audit_stage_budget_from_record(tier, pack[tier], travel_map=maps[i], res_stage=result)
        assert audit["passes_whole_build_budget_gate"]
        assert audit["modeled_total_div"] == pytest.approx(result["jewel_eval"]["total_price_div"])
        if result["herald_mode"] in ("ash", "thunder"):
            alternate = result["alternate_clear_2x"]
            assert alternate["mana_sustained"] and alternate["packs_with_grasp_or_herald"] == 8
            missing = dict(alternate, packs_with_grasp_or_herald=7)
            assert not opt.passes_flashy_herald_gate(dict(result, alternate_clear_2x=missing))
        if result["herald_mode"] == "ice":
            assert result["clear_freeze_margin_packs"] == 8
            ambush = result["freeze_profile"]["ambush"]
            assert ambush["cold_share"] >= ambush["required_cold_share_without_overkill"]
            assert ambush["buildup_at_lethal_damage"] >= 1.0
            assert ambush["cold_per_hand"]["noncrit_min"] < ambush["cold_per_hand"]["crit_min"]
            if ambush["cold_share"] == 1 and not result["offense"]["inev_crit"]:
                probe = opt._eval_endgame_record_on_tmap(pack[tier], tier, maps[i], ambush_trials=8)
                assert probe["score"] == result["score"]
                cases = probe["freeze_profile"]["ambush_roll_sensitivity"]
                for mode in ("independent", "shared"):
                    for hp in (2, 3):
                        worst = cases[f"hp{hp}_threshold{hp}_{mode}_min"]
                        assert worst["grasp_or_ice_damage"] == worst["packs"] == 32
                        assert worst["oom_events"] == 0
                        assert 0 < worst["ice_damage"] <= worst["shatter"] <= worst["packs"]
            stress = result["freeze_stress"]
            for key in ("hp1_threshold2", "hp2_threshold2"):
                assert stress[key]["packs_with_non_rare_shatter"] == 8
                assert stress[key]["sustained"]
                missing = {**stress, key: dict(stress[key], packs_with_non_rare_shatter=7)}
                assert not opt.passes_flashy_herald_gate(dict(result, freeze_stress=missing))
            # hp3_threshold3 remains populated as a diagnostic (harmonized 2x gate no longer gates Ice on 3x).
            assert stress["hp3_threshold3"]["packs_with_non_rare_shatter"] == 8
            assert "sustained" in stress["hp3_threshold3"]
            for key in ("hp2_threshold2", "hp3_threshold3"):
                assert stress[key]["packs_with_herald_damage"] == 8
                assert stress[key]["damaging_ice_explosions"] >= 16
            assert not opt.passes_flashy_herald_gate(dict(result, clear_freeze_margin_packs=7))
        # A large aggregate count from just one layout cannot qualify either difficulty.
        assert not opt.passes_flashy_herald_gate(
            dict(
                result,
                clear_packs_with_herald_damage=4,
                clear_2x_packs_with_herald_damage=4,
                clear_packs_with_chayula_damage=4,
                clear_2x_packs_with_chayula_damage=4,
            )
        )


def test_invoker_jewel_pricing_rolls_and_conditional_stats():
    from sebbuild_poe2.core import jewel_engine as je
    from sebbuild_poe2.invoker import budget

    jewel = je.MegalomaniacJewel(("Rapier", "Volcanic Skin"), "25809")
    assert budget.jewel_cost(jewel) == je.estimate_jewel_price_div(jewel, good_notables=v7sim.INVOKER_GOOD_NOTABLES)
    assert budget.jewel_cost(jewel) > je.estimate_jewel_price_div(jewel)
    stale = {"jewel_mod": "Emerald:inc_as", "jewel_mod_stat": ["attack_speed", 4.0]}
    actual = opt.campaign_1mod_jewel_for_socket("32671", base_type="Emerald", stat_key="inc_as", affix_type="suffix")
    assert opt.campaign_jewel_stat(stale) == ("attack_speed", actual.mods[0].value) == ("attack_speed", 3.0)
    finesse = v7sim.get_invoker_node_stats("31189")
    assert not finesse.get("acc_pct") and finesse["acc_while_moving"] == 30
    amp = v7sim.get_invoker_node_stats("55708")
    assert not amp.get("extra_light")
    assert all(amp[f"gain_{element}_as_lightning"] == 6 for element in ("fire", "lightning", "cold"))


def test_campaign_dagger_builder_keeps_eligible_earlier_bases():
    assert "Stellar Amulet" not in dit.CAMPAIGN_AMULET_OPTIONS_BY_ACT[1]
    for stage in range(2, 7):
        items, _ = dit.build_campaign_dagger_loadout(stage, dagger_base="Moon Dagger", amulet_base="Stellar Amulet")
        bases = {item.slot: item.base_name for item in items}
        assert bases["Amulet1"] == "Stellar Amulet"
        assert bases["Weapon1"] == bases["Offhand1"] == "Moon Dagger"


def test_campaign_joint_support_search_matches_exhaustive_pairs():
    """A failing partner must not eliminate a link that can pass with another colour split."""
    from itertools import combinations, product

    from sebbuild_poe2.invoker import passive_search

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    row = pack["campaign_stage_meta"]["1"]
    nodes = pack["campaign_nodes"]["1"]
    lesson = pack["early"]["karui_lesson"]
    travel = inv_b.plan_10stage_travel_maps_for_results(pack)[1]
    bosses = combinations(v7sim.CAMPAIGN_LEGAL_SA_SUPPORTS_BY_ACT[1], len(row["sa_supports"]))
    blades = combinations(v7sim.CAMPAIGN_LEGAL_BON_SUPPORTS_BY_ACT[1], len(row["bon_supports"]))
    scores = []
    for boss, blade in product(bosses, blades):
        trial = dict(row, sa_supports=list(boss), bon_supports=list(blade))
        result = opt.replay_campaign_clear(1, trial, nodes, travel, lesson)
        if result:
            scores.append(result["score"])
    passive_search.search_joint_campaign_links(pack, stages=(1,), workers=1)
    evidence = pack["search_evidence"]["act_1"]["joint_link_search"]
    assert evidence["best_score_on_input_map"][row["accessory_profile"]] == pytest.approx(max(scores), abs=1e-4)
    assert evidence["finalist_pairs_replayed"] < evidence["pairs_before_attribute_and_combat_checks"]


def test_campaign_ring_search_recovers_sustain_and_improves_mana_floor():
    from sebbuild_poe2.invoker import passive_search

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    row = pack["campaign_stage_meta"]["2"]
    # Strip mana-leech rings, Efficiency I on SA, and Act 2's mana-efficiency leaves (not in Act 1) so it runs dry without flasks, then let ring search recover it.
    row["accessory_profile"] = "flat_ele_dmg"
    row["amulet_base"] = "Amber Amulet"
    row["herald_mode"] = "none"
    row["asc_nodes"] = ["9994", "23415", "8143"]
    row["weapon_style"] = "phys"
    row["clarity_tier"] = 0
    row["use_ethereal_knives"] = True
    row["has_whispers"] = True
    row["sa_supports"] = ["Crescendo I", "Rapid Attacks I", "Elemental Armament II"]
    row["bon_supports"] = ["Magnified Area I", "Rapid Attacks I", "Cold Attunement"]
    act1_set = set(pack["campaign_nodes"]["1"])
    act2_set = set(pack["campaign_nodes"]["2"])
    # Only strip non-Act-1 leaf nodes so Act 2 stays connected to Monk start.
    strip_leaves = {
        n
        for n in ({"31888", "29408", "34233", "34300"} - act1_set)
        if n in act2_set and sum(1 for nb in v10.TREE_GRAPH.adj.get(n, ()) if nb in act2_set) <= 1
    }
    pack["campaign_nodes"]["2"] = [n for n in pack["campaign_nodes"]["2"] if n not in strip_leaves]
    travel = inv_b.plan_10stage_travel_maps_for_results(pack)[2]
    nodes = pack["campaign_nodes"]["2"]
    lesson = pack["early"]["karui_lesson"]
    before = opt.evaluate_campaign_links(2, row, nodes, travel, lesson)
    passive_search.search_joint_campaign_links(pack, workers=1, stages=(2,))
    after = opt.replay_campaign_clear(2, pack["campaign_stage_meta"]["2"], nodes, travel, lesson)
    assert after and after["steady_no_flask_oom"] == 0
    assert after["score"] >= before["score"]
    # Campaign rares are generic-only (`core.roll_policy`: zero mana leech on campaign rings);
    # joint link search still recovers 0-OOM no-flask sustain via legal support changes!
    assert after["boss_leech_mps"] == 0.0
    assert before["steady_no_flask_oom"] > 0
    assert after["clear_oom_events"] == after["clear_tough_pack_oom"] == 0
    # A larger flask-assisted minimum cannot compensate for missed casts
    # without flasks. Compare mana floors only among qualifying ties.
    selected = pack["campaign_stage_meta"]["2"]
    tied = {}
    for profile in passive_search._campaign_ring_profiles(2, selected):
        trial = opt.replay_campaign_clear(2, dict(selected, accessory_profile=profile), nodes, travel, lesson)
        if trial and trial["score"] == after["score"]:
            tied[profile] = min(trial["boss_min_mana_pct"], trial["clear_min_mana_pct"])
    assert tied[selected["accessory_profile"]] == max(tied.values())
    assert min(after["boss_min_mana_pct"], after["clear_min_mana_pct"]) == max(tied.values())


def test_early_travel_uses_fresh_points_before_campaign_refunds():
    """A Mid lookahead must not turn a free Strength allocation into a paid flip."""
    from collections import Counter

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    maps = inv_b.plan_10stage_travel_maps_for_results(pack)
    for stage in (7, 8):
        old, new = maps[stage - 1], maps[stage]
        shared = old.keys() & new.keys()
        inherited = Counter(old[n] for n in shared)
        unavoidable = sum((inherited - Counter(new.values())).values())
        flips = sum(old[n] != new[n] for n in shared)
        assert flips == unavoidable
        previous = pack["campaign_stage_meta"]["6"] if stage == 7 else pack["early"]
        current = pack["early" if stage == 7 else "mid"]
        removed = set(previous["nodes"]) - set(current["nodes"])
        ascendancy = set(previous["asc_nodes"]) - set(current["asc_nodes"])
        assert len(removed) + len(ascendancy) + flips <= 10
        assert new == current["travel_map"]


def test_campaign_ascendancies_are_rechecked_on_exported_links():
    """A branch that beat Sunder before settling gear can lose on the final links."""
    from sebbuild_poe2.invoker import passive_search

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    result = passive_search.refine_campaign_ascendancies(pack, workers=1)
    assert result["feasible_paths"] >= 1
    assert not result["accepted"], result
    assert not result.get("rejected"), result
    for stage in range(2, 7):
        prior = pack["campaign_stage_meta"][str(stage - 1)]["asc_nodes"]
        assert set(prior) <= set(pack["campaign_stage_meta"][str(stage)]["asc_nodes"])


def test_retiming_campaign_keeps_the_evaluated_travel_assignments():
    """Reordering Acts 3–4 can move Dexterity to different nodes and invalidate the apparent gain."""
    import copy

    from sebbuild_poe2.invoker import passive_search

    pack = opt.load_incumbent_snapshot(P.INVOKER_RESULTS_JSON)
    before = copy.deepcopy(pack["campaign_nodes"])
    maps = inv_b.plan_10stage_travel_maps_for_results(pack)
    history = passive_search.retime_campaign(pack, workers=1)
    if history[-1].get("rejected"):
        assert pack["campaign_nodes"] == before
    assert inv_b.plan_10stage_travel_maps_for_results(pack) == maps
    cc = inv_b.resolve_pack_campaign_choices(pack)
    for stage in range(1, 7):
        row = pack["campaign_stage_meta"][str(stage)]
        nodes = pack["campaign_nodes"][str(stage)]
        replay = opt.replay_campaign_clear(
            stage, row, nodes, maps[stage], pack["early"]["karui_lesson"], campaign_choices=cc
        )
        assert replay is not None and replay["score"] == pytest.approx(row["score"])
