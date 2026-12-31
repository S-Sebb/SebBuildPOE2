"""
Whole-Tree Zero-Value Auditor & Deterministic Bossing/Clearing Node Scorer.

Enforces the strict SebBuildPOE2 rule:
  **NO relevant passive node (small passive, `+5` attribute travel node, notable, or keystone) in
  `data/reference/tree-1.0.0.json` may have ANY unparsed relevant stat line OR evaluate to `0.0` across all scenarios
  (Bossing + Clearing + Defence/Sustain/Utility + Downside); ONLY verified architectural misses for the given
  `BuildArchetypeProfile` may evaluate to `0.0`.**

Strict anti-inflation guarantees:
  * ZERO generic catch-all fallback keys (`*_stat`)
  * ZERO artificial `±1e-4` non-zero clamping
  * ZERO flat `+12.0 * count` conditional flag padding
  * Every score derives strictly from concrete parsed semantic stats; `audit_tree_zero_value` fails if ANY relevant
    line is unparsed OR if ANY relevant node produces `0.0` across all components.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.tree_parser import (
    BuildArchetypeProfile,
    NodeKind,
    ParsedNodeStats,
    load_tree_data,
    parse_single_node,
    parse_tree_nodes,
)

RelevanceStatus = Literal["RELEVANT", "ARCHITECTURAL_MISS", "EMPTY_OR_SOCKET"]


# ===========================================================================
# 1. Node Relevance Classification
# ===========================================================================


@dataclass(frozen=True)
class NodeRelevance:
    """Explicit relevance classification for a single passive node under a `BuildArchetypeProfile`."""

    node_id: str
    name: str
    kind: NodeKind
    status: RelevanceStatus
    reason: str
    relevant_lines: tuple[str, ...] = ()
    missed_lines: tuple[tuple[str, str], ...] = ()
    unparsed_lines: tuple[str, ...] = ()


def classify_node_relevance(
    node: Mapping[str, object] | ParsedNodeStats,
    profile: BuildArchetypeProfile,
    *,
    node_id: str = "",
) -> NodeRelevance:
    """Classify a raw tree node (or `ParsedNodeStats`) as `RELEVANT`, `ARCHITECTURAL_MISS`, or `EMPTY_OR_SOCKET`."""
    if isinstance(node, ParsedNodeStats):
        pn = node
    else:
        nid = str(node_id or node.get("skill", node.get("id", "")))
        pn = parse_single_node(nid, node, profile)

    if pn.kind in ("empty", "jewel_socket"):
        reason = "jewel_socket" if pn.kind == "jewel_socket" else "mastery_or_empty_node"
        return NodeRelevance(
            node_id=pn.node_id,
            name=pn.name,
            kind=pn.kind,
            status="EMPTY_OR_SOCKET",
            reason=reason,
        )

    rel_lines = tuple(pl.raw_line for pl in pn.parsed_lines if pl.bucket is not None)
    if pn.has_relevant_stats or pn.unparsed_lines:
        if pn.unparsed_lines:
            reason = f"unparsed_relevant_lines:{len(pn.unparsed_lines)}"
        elif pn.is_travel:
            reason = "travel_attribute_node"
        else:
            active_buckets = [
                b
                for b in (
                    "boss",
                    "clear",
                    "offence",
                    "defence",
                    "sustain",
                    "utility",
                    "attributes",
                    "conditionals",
                    "downsides",
                )
                if getattr(pn, b)
            ]
            reason = "relevant:" + ",".join(active_buckets)
        return NodeRelevance(
            node_id=pn.node_id,
            name=pn.name,
            kind=pn.kind,
            status="RELEVANT",
            reason=reason,
            relevant_lines=rel_lines,
            missed_lines=pn.missed_lines,
            unparsed_lines=pn.unparsed_lines,
        )

    miss_reasons = sorted({r for _, r in pn.missed_lines})
    reason = "architectural_miss:" + (",".join(miss_reasons) if miss_reasons else "no_applicable_stats")
    return NodeRelevance(
        node_id=pn.node_id,
        name=pn.name,
        kind=pn.kind,
        status="ARCHITECTURAL_MISS",
        reason=reason,
        relevant_lines=(),
        missed_lines=pn.missed_lines,
        unparsed_lines=(),
    )


# ===========================================================================
# 2. Deterministic Bossing vs. Clearing + Defence/Sustain/Utility Scorer
# ===========================================================================


@dataclass(frozen=True)
class ScoreWeights:
    """Scenario & domain weights for `score_node_boss_clear` (customizable per build optimizer)."""

    boss_weight: float = 1.0
    clear_weight: float = 0.65
    defence_weight: float = 0.75
    sustain_weight: float = 0.65
    utility_weight: float = 0.45
    attribute_weight: float = 0.50
    downside_weight: float = 0.45
    lavianga_active: bool = False
    has_armour_break: bool | None = None
    active_ailments: frozenset[str] | None = None


DEFAULT_SCORE_WEIGHTS: ScoreWeights = ScoreWeights()
CAMPAIGN_SCORE_WEIGHTS: ScoreWeights = ScoreWeights(
    boss_weight=1.0,
    clear_weight=0.85,
    defence_weight=0.08,
    sustain_weight=0.15,
)
ENDGAME_ABOVE_FLOOR_WEIGHTS: ScoreWeights = ScoreWeights(defence_weight=0.05)
ENDGAME_BELOW_FLOOR_WEIGHTS: ScoreWeights = ScoreWeights(defence_weight=1.2)

_OFFENCE_KEY_WEIGHT: dict[str, float] = {
    "attack_speed": 2.2,
    "skill_speed": 2.4,
    "lightning_skill_speed": 1.1,
    "cold_skill_speed": 1.1,
    "fire_skill_speed": 1.1,
    "chaos_skill_speed": 1.1,
    "ele_skill_speed": 1.4,
    "channelling_skill_speed": 1.2,
    "herald_crit_chance": 0.60,
    "warcry_speed": 0.9,
    "crit_chance_inc": 0.9,
    "crit_multi": 1.1,
    "extra_cold": 2.5,
    "extra_fire": 2.5,
    "extra_light": 2.5,
    "extra_chaos": 2.5,
    "extra_phys": 2.5,
    "extra_phys_cold": 2.2,
    "extra_phys_fire": 2.2,
    "extra_phys_light": 2.2,
    "extra_phys_chaos": 2.2,
    "gain_cold_as_lightning": 1.6,
    "gain_cold_as_fire": 1.6,
    "gain_cold_as_fire_frozen": 1.2,
    "gain_lightning_as_cold": 1.6,
    "gain_lightning_as_fire": 1.6,
    "gain_fire_as_cold": 1.6,
    "gain_fire_as_lightning": 1.6,
    "gain_ele_as_cold": 2.0,
    "gain_ele_as_fire": 2.0,
    "gain_ele_as_lightning": 2.0,
    "gain_ele_as_chaos": 2.2,
    "extra_phys_cold_vs_shocked": 1.4,
    "extra_phys_fire_vs_heavy_stun": 1.4,
    "extra_phys_light_vs_chilled": 1.4,
    "added_phys_pct_of_life_cost": 1.5,
    "added_fire_equal_to_ratio": 1.2,
    "added_cold_equal_to_ratio": 1.2,
    "added_light_equal_to_ratio": 1.2,
    "added_dmg_equal_to_ratio": 1.2,
    "ailment_mag_vs_marked": 0.70,
    "archon_crit_multi": 0.90,
    "archon_effect_inc": 0.90,
    "ele_archon_trigger": 12.0,
    "blighted_blade_wither": 12.0,
    "wither_mag_inc": 0.80,
    "wither_on_hit_chance": 0.65,
    "wither_presence": 12.0,
    "chaos_dot_per_capped_chaos_res": 1.2,
    "enemy_blood_fever_cb_pct": 0.75,
    "enemy_concentration_break_pct": 0.35,
    "inc_decay": 0.80,
    "proj_ailment_chance_inc": 0.55,
    "proj_stun_buildup_inc": 0.45,
    "rage_fill_chance_on_hit": 0.90,
    "sand_disk_wind_blade": 0.80,
    "trap_skill_level_bonus": 16.0,
    "flat_atk_phys_min": 0.40,
    "flat_atk_phys_max": 0.40,
    "flat_atk_fire_min": 0.40,
    "flat_atk_fire_max": 0.40,
    "flat_atk_cold_min": 0.40,
    "flat_atk_cold_max": 0.40,
    "flat_atk_light_min": 0.40,
    "flat_atk_light_max": 0.40,
    "flat_atk_chaos_min": 0.40,
    "flat_atk_chaos_max": 0.40,
    "acc_range_penalty_red": 0.20,
    "cold_skill_level_bonus": 16.0,
    "fire_skill_level_bonus": 16.0,
    "lightning_skill_level_bonus": 16.0,
    "chaos_skill_level_bonus": 16.0,
    "physical_skill_level_bonus": 16.0,
    "melee_skill_level_bonus": 18.0,
    "attack_skill_level_bonus": 18.0,
    "fully_broken_armour_effect_inc": 0.85,
    "inc_dmg_vs_broken_armour": 0.65,
    "inc_phys_per_10_rage": 3.0,
    "fire_dmg_pct_per_rage": 8.0,
    "more_bleed_mag_pct": 1.1,
    "max_impales_add": 4.0,
    "impale_extra_extract_chance": 0.80,
    "inc_phys_per_blinded_in_presence": 1.2,
    "ignite_mag_inc": 0.70,
    "marked_enemy_dmg_taken_inc": 1.4,
    "inc_ele_attack": 0.80,
    "inc_generic_dmg": 0.85,
    "pen_fire": 1.6,
    "pen_cold": 1.6,
    "pen_light": 1.6,
    "pen_chaos": 1.6,
    "pen_ele": 1.8,
    "exposure_effect": 1.1,
    "ignore_enemy_res": 20.0,
    "invert_ele_res_chance": 1.4,
    "skill_level_bonus": 18.0,
    "skill_quality_bonus": 2.0,
    "ready_stance_echo_chance": 1.2,
    "culling_strike": 15.0,
    "culling_threshold_inc": 0.55,
    "hits_cannot_be_evaded": 14.0,
    "resolute_technique_acc": 0.25,
    "giants_blood_wield": 22.0,
    "avatar_of_fire_conv": 0.20,
    "crimson_assault_aggravate": 18.0,
    "max_rage": 3.0,
    "rage_on_melee_hit": 5.0,
    "rage_effect_or_gain": 1.0,
    "acc_pct": 0.45,
    "acc_flat": 0.08,
    "frenzy_dmg_8s": 0.85,
    "frenzy_speed_8s": 2.0,
    "dmg_per_recent_warcry": 1.5,
    "inc_atk_full_life": 0.65,
    "inc_atk_low_life": 0.35,
    "frozen_cold_taken": 1.4,
    "armour_break_inc": 0.65,
    "stun_buildup_inc": 0.45,
    "immob_buildup_inc": 0.55,
    "bleed_chance": 0.60,
    "bleed_mag_inc": 0.70,
    "bleed_faster_pct": 1.0,
    "inc_bleed_dur": 0.40,
    "impale_effect_inc": 0.75,
    "buried_blade_limit": 8.0,
    "blind_effect_inc": 0.50,
    "blind_chance_on_hit": 0.60,
    "inc_hit_vs_blinded": 0.75,
    "freeze_buildup_inc": 0.65,
    "shock_chance_inc": 0.55,
    "flammability_mag_inc": 0.55,
    "ignite_faster_pct": 0.90,
    "poison_faster_pct": 0.90,
    "ailment_dur_inc": 0.45,
    "ailment_mag_inc": 0.75,
    "ailment_chance_inc": 0.55,
    "inc_dmg_with_ailment_cond": 0.80,
    "herald_dmg_inc": 0.65,
    "inc_empowered": 0.80,
    "inc_ambush": 0.85,
    "inc_dagger": 0.85,
    "inc_sword": 0.85,
    "inc_2h": 0.85,
    "inc_area": 0.80,
    "inc_phys": 0.80,
    "inc_ele": 0.80,
    "inc_cold": 0.80,
    "inc_fire": 0.80,
    "inc_light": 0.80,
    "inc_chaos": 0.80,
    "inc_melee": 0.80,
    "exposure_no_expire": 12.0,
    "exposure_extra_res_red": 2.4,
    "ailment_dur_vs_exposed": 0.45,
    "ailment_chance_vs_exposed": 0.55,
    "lucky_hit_dmg_chance": 0.90,
    "lucky_light_hit_dmg_chance": 0.85,
    "enemy_dmg_taken_inc": 1.4,
    "inc_dmg_per_red_support": 1.2,
    "warcry_power_inc": 0.70,
    "warcry_min_power": 1.6,
    "warcry_empower_chance": 0.85,
    "warcry_dmg_inc": 0.75,
    "banner_aura_mag_inc": 1.1,
    "mark_effect_inc": 0.95,
    "mark_crit_weakness_stacks": 1.8,
    "inc_dmg_per_combo_consumed": 1.6,
    "combo_extra_gain_chance": 0.75,
    "satiated_per_s_blood_ground": 10.0,
    "champion_of_sarn_dur_s": 1.5,
    "champion_of_theopolis_dur_s": 1.5,
    "master_of_arena_dur_s": 1.2,
    "more_dmg_heavy_stun": 1.3,
    "more_dmg_low_life": 1.1,
    "more_dmg_open_weakness": 1.4,
    "more_dmg_blood_boils": 1.2,
    "more_dmg_missing_concentration": 1.1,
    "more_max_light_dmg": 1.2,
    "more_dmg_conditional": 1.2,
    "shade_dmg_inc": 0.75,
    "inc_dmg_per_curse_on_you": 0.45,
    "inc_dmg_vs_demons_undead": 0.25,
    "inc_dmg_per_15_str": 6.0,
    "as_per_20_dex_cap12": 14.0,
    "inc_dmg_per_5_lowest_attr": 5.0,
    "inc_atk_per_glory_consumed": 4.0,
    "inc_dmg_recent_crit_8s": 0.75,
    "inc_dmg_recent_trigger": 0.70,
    "inc_dmg_vs_immobilised": 0.55,
    "inc_dmg_vs_maimed": 0.55,
    "inc_dmg_vs_hindered": 0.45,
    "inc_dmg_vs_high_alert": 0.50,
    "inc_atk_while_surrounded": 0.40,
    "inc_atk_while_moving": 0.65,
    "inc_atk_if_heavy_stunned": 0.25,
    "inc_atk_no_life_flask": 0.30,
    "inc_dmg_recent_life_flask": 0.55,
    "inc_dmg_active_charm": 0.55,
    "inc_dmg_ready_stance": 0.65,
    "inc_dmg_boosted": 0.75,
    "inc_dmg_channelling": 0.75,
    "acc_equal_to_str": 10.0,
    "acc_equal_to_int": 10.0,
    "maim_on_full_armour_break": 8.0,
    "broken_armour_no_enemy_regen": 8.0,
    "broken_armour_ele_taken": 14.0,
    "blood_ground_bleed_scaling": 12.0,
    "aggravate_old_bleed": 14.0,
    "lucky_hit_vs_heavy_stun": 14.0,
    "culling_on_heavy_stun": 12.0,
    "enemy_fire_res_red_on_ailment": 1.6,
    "enemy_cold_res_red_on_ailment": 1.6,
    "enemy_lightning_res_red_on_ailment": 1.6,
    "ignited_enemy_fire_taken_per_s": 8.0,
    "enemy_ele_dmg_taken_ground": 0.90,
    "dmg_per_ele_ailment": 1.1,
    "shock_reapply_chance": 0.65,
    "freeze_consumable_chance": 1.4,
    "wither_chaos_hit_taken": 12.0,
    "maim_chance_on_hit": 0.45,
    "maim_on_unpin_dur": 1.8,
    "intimidate_chance": 0.55,
    "intimidate_effect_inc": 0.50,
    "intimidate_on_immobilise_dur": 2.0,
    "warcry_extra_empower": 14.0,
    "onslaught_on_flask": 10.0,
    "onslaught_at_max_satiated": 12.0,
    "vampiric_boost_on_life_flask": 10.0,
    "inc_attack": 0.80,
}

_BOSS_KEY_WEIGHT: dict[str, float] = {
    "cm_boss": 1.2,
    "inc_hit_boss": 1.0,
    "attack_speed_rare_unique_presence": 2.2,
    "ailment_chance_vs_rare_unique": 0.8,
    "glory_per_s_rare_unique": 24.0,
    "culling_vs_marked": 14.0,
    "culling_threshold_boss": 0.55,
    "low_life_enemy_hit_dmg": 0.55,
    "low_life_enemy_crit_dmg": 0.65,
    "high_alert_enemy_crit_dmg": 0.70,
    "valour_vs_rare_unique": 2.5,
    "more_dmg_rare_unique": 1.8,
    "reveal_weakness_rare_unique": 10.0,
    "ancestral_boost_on_boss_stun": 10.0,
    "dmg_vs_rare_unique": 0.85,
}

_CLEAR_KEY_WEIGHT: dict[str, float] = {
    "killed_recently_as": 1.8,
    "killed_recently_as_per_kill": 2.5,
    "killed_recently_as_cap": 0.15,
    "killed_recently_ms": 2.0,
    "killed_recently_dmg": 0.85,
    "killed_recently_aoe": 1.0,
    "killed_recently_aoe_per_kill": 1.4,
    "killed_recently_aoe_cap": 0.10,
    "life_on_kill": 2.5,
    "flat_life_on_kill": 0.35,
    "chance_recover_all_life_on_kill": 2.0,
    "flask_charges_on_kill": 0.30,
    "flask_charges_on_kill_high_alert": 0.25,
    "mana_on_kill": 2.5,
    "mana_on_kill_pct": 8.0,
    "es_on_kill": 2.5,
    "rage_on_kill": 2.0,
    "charge_on_kill": 1.8,
    "on_kill_explode_chance": 2.2,
    "on_cull_bonus": 1.5,
    "on_kill_utility": 1.0,
    "opening_blow_dmg": 0.65,
    "strike_splash": 18.0,
    "shock_prolif_chance": 0.45,
    "dagger_proj_double_chance": 0.85,
    "inc_proj": 0.80,
    "inc_proj_melee_rec": 0.75,
    "necrolyte_decay_spread": 10.0,
    "proj_add_chance": 0.85,
    "proj_add_moving_chance": 0.65,
    "proj_cdb_close_2m": 0.85,
    "proj_cdb_far_6m": 0.85,
    "proj_chain_terrain_chance": 0.65,
    "proj_dmg_close_2m": 0.70,
    "proj_dmg_far_6m": 0.70,
    "proj_dmg_per_pierce": 0.75,
    "proj_dmg_vs_heavy_stunned": 0.55,
    "proj_fork_chance": 0.75,
    "proj_fork_extra_chance": 0.75,
    "proj_pierce_broken_armour": 10.0,
    "proj_pierce_chance": 0.65,
    "proj_pierce_close_3m": 0.55,
}

_DEFENCE_KEY_WEIGHT: dict[str, float] = {
    "life_flat": 0.30,
    "life_pct": 3.0,
    "evasion_pct": 0.75,
    "evasion_flat": 0.06,
    "es_pct": 0.90,
    "es_flat": 0.35,
    "armour_pct": 0.75,
    "armour_flat": 0.06,
    "body_armour_pct": 0.45,
    "body_armour_more_pct": 0.70,
    "body_ev_pct": 0.45,
    "body_ev_more_pct": 0.70,
    "body_es_pct": 0.55,
    "body_es_more_pct": 0.85,
    "helm_armour_pct": 0.30,
    "helm_ev_pct": 0.30,
    "helm_es_pct": 0.40,
    "gloves_armour_pct": 0.25,
    "gloves_ev_pct": 0.25,
    "gloves_es_pct": 0.30,
    "boots_armour_pct": 0.25,
    "boots_armour_more_pct": 0.40,
    "boots_ev_pct": 0.25,
    "boots_es_pct": 0.30,
    "shield_armour_pct": 0.40,
    "shield_ev_pct": 0.40,
    "shield_es_pct": 0.45,
    "focus_es_pct": 0.45,
    "armour_pct_per_rage": 6.0,
    "evasion_pct_per_rage": 6.0,
    "evasion_pct_per_10_int": 3.5,
    "life_to_es_conv_pct": 1.4,
    "ev_to_deflect": 1.1,
    "armour_to_deflect": 1.1,
    "deflect_dr_inc": 1.5,
    "deflect_prevent_pct": 1.5,
    "deflect_crit_prevent_pct": 1.2,
    "deflect_rating_inc": 0.70,
    "ev_as_extra_armour": 0.90,
    "evasion_to_ele_dr_pct": 0.90,
    "es_added_to_armour_pdr_pct": 0.75,
    "armour_per_boots_es": 12.0,
    "es_per_helm_armour": 12.0,
    "es_per_max_life": 12.0,
    "body_es_to_max_life_pct": 0.85,
    "armour_per_connected_notable": 1.5,
    "armour_if_hit_recently": 0.35,
    "armour_if_not_hit_recently": 0.35,
    "armour_break_taken_red": 0.35,
    "freeze_on_you_red": 0.35,
    "runic_ward_per_body_ar_ev": 10.0,
    "runic_ward_per_body_es": 10.0,
    "wither_enemy_dmg_red": 1.2,
    "archon_ailment_immune": 10.0,
    "archon_all_res": 1.0,
    "archon_es_start": 0.50,
    "mana_flask_guard_pct": 0.45,
    "armour_to_ele": 0.95,
    "armour_to_fire": 0.60,
    "armour_to_cold": 0.60,
    "armour_to_light": 0.60,
    "armour_to_chaos": 0.75,
    "heavy_armour_str_req_pct": 0.14,  # 150% -> ~21.0 (not inflated by raw percentage!)
    "ev_per_glove_armour": 14.0,
    "life_per_str": 20.0,
    "life_per_dex": 20.0,
    "life_per_int": 20.0,
    "fire_res": 1.2,
    "cold_res": 1.2,
    "light_res": 1.2,
    "chaos_res": 1.8,
    "max_fire_res": 12.0,
    "max_cold_res": 12.0,
    "max_light_res": 12.0,
    "max_chaos_res": 12.0,
    "mom_pct": 0.85,
    "fortified_flask_mom_pct": 0.45,
    "spectral_ward": 25.0,
    "subterfuge_mask": 25.0,
    "iron_reflexes": 18.0,
    "lucky_deflect": 18.0,
    "chaos_and_bleed_immune": 35.0,
    "poison_immune": 16.0,
    "bleed_immune": 16.0,
    "hinder_immune": 10.0,
    "maim_immune": 10.0,
    "exposure_immune": 12.0,
    "conditional_ignite_immune": 10.0,
    "conditional_shock_immune": 10.0,
    "conditional_chill_immune": 10.0,
    "conditional_ele_ailment_immune": 10.0,
    "damaging_ailment_cap_immunity": 14.0,
    "chill_immune_while_rolling": 8.0,
    "ailment_or_curse_cleanse": 8.0,
    "enemy_hit_damage_unlucky_chance": 0.70,
    "marked_enemies_no_crit": 14.0,
    "mark_nearby_blind": 10.0,
    "warcry_debilitate": 12.0,
    "defend_with_armour_pct": 0.15,
    "defend_with_armour_chance_pct": 0.0,
    "defend_with_armour_chance_mult_pct": 0.0,
    "flat_phys_dmg_taken_red": 0.12,
    "sprint_stun_buildup_red": 0.15,
    "helmet_stun_thresh_conversion": 12.0,
    "boots_ailment_thresh_conversion": 12.0,
    "ailment_or_debuff_immunity": 12.0,
    "enemy_effect_prevention": 10.0,
    "enemy_offence_debuff": 0.60,
    "reduced_crit_dmg_taken": 0.65,
    "ignite_on_you_red": 0.35,
    "chill_on_you_red": 0.35,
    "shock_on_you_red": 0.40,
    "curse_on_you_red": 0.35,
    "corrupted_blood_red": 0.40,
    "slow_potency_red": 0.45,
    "debuff_expire_faster": 0.45,
    "ailment_on_you_red": 0.40,
    "phys_dr_pct": 3.0,
    "damage_taken_shift_pct": 1.8,
    "phys_taken_as_fire": 1.8,
    "phys_taken_as_cold": 1.8,
    "phys_taken_as_light": 1.8,
    "phys_taken_as_chaos": 1.8,
    "phys_taken_as_random_ele_pct": 1.8,
    "damage_taken_red_pct": 1.4,
    "life_flask_guard_pct": 0.65,
    "player_heavy_stun_decay_inc": 0.30,
    "blinded_enemy_crit_chance_red": 0.55,
    "marked_enemy_acc_red": 0.50,
    "stun_threshold_pct": 0.40,
    "flat_stun_threshold": 0.15,
    "stun_threshold_per_str": 6.0,
    "stun_threshold_per_dex": 6.0,
    "ailment_threshold_per_str": 6.0,
    "ailment_threshold_per_dex": 6.0,
    "stun_threshold_pct_item_armour": 0.40,
    "stun_threshold_pct_per_rage": 4.0,
    "stun_thresh_full_life": 0.35,
    "es_to_stun_threshold": 0.45,
    "es_to_freeze_threshold": 0.45,
    "freeze_threshold_pct": 0.40,
    "ele_ailment_threshold_pct": 0.45,
    "es_to_ailment_threshold": 0.45,
    "stun_recovery_pct": 0.35,
    "evasion_full_life": 0.50,
    "evasion_while_has_es": 0.65,
    "dodge_or_avoid_bonus": 0.55,
    "defence_vs_rare_unique": 0.70,
    "nightguard_mechanic": 0.18,
    "indomitable_will_mana_thresh": 12.0,
}

_SUSTAIN_KEY_WEIGHT: dict[str, float] = {
    "celestial_concoction": 28.0,
    "blood_magic_life_costs": 16.0,
    "eldritch_battery_es_to_mana": 0.18,
    "eternal_youth_life_recharge": 14.0,
    "zealots_oath_es_regen": 14.0,
    "vaal_pact_overleech": 20.0,
    "mana_cost_eff": 1.3,
    "mana_cost_eff_low_mana": 0.40,
    "mark_mana_cost_eff": 0.25,
    "cost_efficiency": 1.4,
    "attack_cost_efficiency": 1.4,
    "attack_cost_eff_used_mflask_8s": 0.45,
    "mana_cost_converted_to_life": 0.65,
    "mana_regen_pct": 0.65,
    "mreg_used_mflask_8s": 0.30,
    "stealth_mana_regen": 0.60,
    "mreg_on_full_life": 0.45,
    "mreg_not_low_mana": 0.55,
    "life_regen_pct": 8.0,
    "es_regen_pct": 7.0,
    "rage_regen_s": 6.0,
    "inc_life_regen_rate": 0.70,
    "inc_life_recovery_rate": 1.2,
    "mana_recovery_inc": 0.75,
    "mana_recover_pct_on_power_charge_consume": 1.5,
    "es_recovery_inc": 0.75,
    "inc_life_leeched": 0.85,
    "more_life_leeched_pct": 1.1,
    "inc_mana_leeched": 0.75,
    "instant_leech_pct": 1.4,
    "life_recoup_pct": 0.85,
    "phys_life_recoup_pct": 0.70,
    "phys_prevented_life_recoup_pct": 0.60,
    "ele_life_recoup_pct": 0.70,
    "ele_es_recoup_pct": 0.65,
    "mana_recoup_pct": 0.65,
    "es_recoup_pct": 0.75,
    "recoup_speed_pct": 0.50,
    "deflected_recoup_life": 0.65,
    "faster_es_recharge_start": 0.65,
    "faster_es_recharge_not_full_life": 0.55,
    "es_recharge_rate": 0.60,
    "es_recharge_delay_flat_red": 12.0,
    "mana_flask_persists_at_full": 12.0,
    "flask_mana_rec_inc": 0.65,
    "flask_life_rec_inc": 0.65,
    "flask_life_rec_rate_inc": 0.65,
    "flask_mana_rec_rate_inc": 0.65,
    "flask_recovery_rate_inc": 0.65,
    "flask_rec_inc": 0.65,
    "more_flask_recovery_pct": 0.90,
    "flask_mana_rec_to_life_pct": 0.45,
    "life_flask_rec_to_mana_pct": 0.45,
    "flask_charges_gained": 0.55,
    "flask_charges_gained_inc": 0.55,
    "mana_flask_charges_gained_inc": 0.50,
    "life_flask_charges_gained_inc": 0.45,
    "mana_flask_charges_per_s": 24.0,
    "life_flask_charges_per_s": 20.0,
    "flask_charges_used_red": 0.65,
    "flask_duration_inc": 0.50,
    "flask_no_consume_chance": 0.90,
    "flask_vs_rare_unique": 0.65,
    "arcane_surge_on_crit_chance": 1.2,
    "spirit_flat": 1.2,
    "inc_spirit": 2.5,
    "spirit_pct": 2.5,
    "spirit_per_body_es": 14.0,
    "spirit_per_body_ev": 14.0,
    "spirit_per_empty_charm": 0.90,
    "spirit_per_max_life": 14.0,
    "spirit_res_eff": 1.4,
    "herald_res_eff": 0.90,
    "mana_flat": 0.15,
    "mana_pct": 0.70,
    "mana_per_max_life": 10.0,
    "life_leech_speed_pct": 0.55,
    "mana_leech_speed_pct": 0.45,
    "shade_dmg_recoup_life": 0.50,
    "life_regen_pct_while_surrounded": 4.5,
    "life_regen_pct_while_low_life": 4.0,
    "life_regen_pct_if_hit_recently": 5.0,
}

_UTILITY_KEY_WEIGHT: dict[str, float] = {
    "move_speed": 3.0,
    "ms_penalty_red": 1.2,
    "fire_ms_penalty_red": 0.60,
    "cold_ms_penalty_red": 0.60,
    "light_ms_penalty_red": 0.60,
    "ignore_armour_ms_penalty": 10.0,
    "collect_remnants_on_stealth_break": 12.0,
    "grants_life_remnants": 12.0,
    "remnant_reappear_once": 14.0,
    "remnant_effect_inc": 0.65,
    "extra_remnant_chance": 0.75,
    "remnant_pickup_range_inc": 0.25,
    "remnant_double_chance": 0.85,
    "glory_no_consume_chance": 0.95,
    "charge_duration_inc": 0.35,
    "charge_retain_chance_pct": 1.1,
    "frenzy_extra_gain_chance": 0.85,
    "enemy_life_regen_red_per_impale": 0.25,
    "inc_aoe_per_ignited": 1.2,
    "hinder_dur_inc": 0.40,
    "warcry_cdr": 0.95,
    "warcry_aoe_inc": 0.35,
    "warcry_duration_inc": 0.55,
    "herald_aoe_inc": 0.45,
    "surrounded_aoe_inc": 0.30,
    "boosted_aoe_inc": 0.40,
    "banner_aoe_inc": 0.65,
    "banner_duration_inc": 0.60,
    "banner_glory_gen_inc": 0.80,
    "banner_glory_refund_pct": 0.65,
    "banner_linger_s": 5.0,
    "mark_use_speed_inc": 0.65,
    "mark_duration_inc": 0.35,
    "combo_slower_loss_pct": 0.50,
    "travel_node_alt_damage_pct": 2.5,
    "travel_node_alt_defences_pct": 2.5,
    "travel_node_alt_cost_eff_pct": 2.5,
    "cdr_inc": 1.1,
    "inc_aoe": 0.95,
    "presence_aoe_inc": 0.55,
    "melee_range_inc": 0.85,
    "skill_dur_inc": 0.50,
    "buff_slower_expiry": 1.1,
    "shade_dur_inc": 0.80,
    "shade_limit": 18.0,
    "shade_utility": 12.0,
    "charm_dur_inc": 0.45,
    "charm_utility": 0.45,
    "glory_gen_inc": 0.75,
    "max_darkness": 1.2,
    "stealth_or_darkness_utility": 0.75,
    "aura_magnitude_inc": 1.1,
    "slow_magnitude_inc": 0.50,
    "weapon_swap_speed": 0.45,
    "knockback_utility": 0.30,
    "attr_req_red_pct": 0.50,
    "loot_or_light_utility": 0.30,
    "extra_skill_slots": 12.0,
    "thaumaturgical_dynamism": 14.0,
    "resonance_charge_swap": 12.0,
    "charge_utility": 0.55,
    "presence_utility": 0.50,
}

_ATTR_KEY_WEIGHT: dict[str, float] = {
    "travel_attr_choice": 1.0,
    "str": 0.85,
    "dex": 0.85,
    "int": 0.85,
    "pct_attr": 3.5,
    "pct_str": 2.2,
    "pct_dex": 2.2,
    "pct_int": 2.2,
}

_CONDITIONAL_KEY_WEIGHT: dict[str, float] = {
    "fortified_flask_mom_pct": 0.45,
    "evasion_if_es_recharge_2s": 0.25,
    "evasion_if_hit_recently": 0.30,
    "evasion_if_not_hit_recently": 0.30,
    "ev_not_been_hit_rec": 0.30,
    "armour_not_been_hit_rec": 0.30,
    "evasion_if_dodge_rolled_recently": 0.25,
    "evasion_while_sprinting": 0.10,
    "evasion_while_surrounded": 0.25,
    "evasion_while_moving": 0.30,
    "evasion_if_hit_enemy_recently": 0.35,
    "evasion_if_flask_recent": 0.25,
    "armour_while_stationary": 0.25,
    "armour_while_surrounded": 0.25,
    "ar_ev_while_surrounded": 0.25,
    "ar_ev_while_leeching": 0.30,
    "armour_while_leeching": 0.30,
    "evasion_while_leeching": 0.30,
    "armour_while_ignited": 0.15,
    "armour_while_bleeding": 0.15,
    "armour_while_shocked": 0.15,
    "armour_while_chilled": 0.15,
    "armour_while_frozen": 0.15,
    "armour_while_poisoned": 0.15,
    "armour_flat_while_frozen": 0.02,
    "max_fire_res_while_ignited": 2.5,
    "max_cold_res_while_chilled": 2.5,
    "max_light_res_while_shocked": 2.5,
    "max_ele_res_if_hit_recently": 4.0,
    "banner_all_ele_res": 0.45,
    "banner_res": 0.25,
    "max_fire_res_if_supports": 6.0,
    "max_cold_res_if_supports": 6.0,
    "max_light_res_if_supports": 6.0,
    "max_chaos_res_if_supports": 6.0,
    "max_fire_res_per_supports": 6.0,
    "max_cold_res_per_supports": 6.0,
    "max_light_res_per_supports": 6.0,
    "max_chaos_res_per_supports": 6.0,
    "ar_ev_low_life_pct": 0.20,
    "evasion_low_life_pct": 0.20,
    "armour_low_life_pct": 0.20,
    "es_low_life_pct": 0.20,
    "deflect_rating_while_surrounded": 0.25,
    "deflect_rating_while_moving": 0.30,
    "deflect_rating_if_flask_recent": 0.25,
    "life_pct_if_red_supports": 0.80,
    "defend_with_armour_not_low_es_pct": 0.15,
    "defend_with_armour_vs_crit_pct": 0.15,
    "defend_with_armour_vs_far_pct": 0.10,
    "es_recharge_delay_red_per_combo": 6.0,
    "es_recharge_delay_flat_red_on_stealth": 8.0,
    "helmet_armour_bleed_immune": 6.0,
    "helmet_ev_poison_immune": 6.0,
    "bleed_immune_while_archon": 8.0,
    "dot_taken_red_pct_recent": 0.40,
    "dot_taken_red_pct": 0.60,
    "hit_dmg_taken_less_while_dodge_rolling": 0.35,
    "cannot_be_light_stunned_if_stunned_recently": 8.0,
    "cannot_be_light_stunned_if_not_hit_recently": 8.0,
    "player_heavy_stun_decay_inc_parry": 0.20,
    "armour_if_melee_hit_recently": 0.35,
    "stun_and_ailment_threshold_surrounded": 0.25,
    "stun_thresh_channelling_pct": 0.30,
    "stun_thresh_empowered_pct": 0.25,
    "stun_threshold_per_recent_hit": 0.35,
    "stun_thresh_per_recent_stun": 0.20,
    "stun_threshold_if_stunned_recently": 0.25,
    "stun_threshold_if_not_stunned_recently": 0.30,
    "phys_prevented_es_recoup_per_power": 0.45,
    "global_defences_channelling_pct": 0.45,
    "phased_form_initial_less_dmg_pct": 0.45,
}

_CONDITIONAL_OFFENCE_KEY_WEIGHT: dict[str, float] = {
    "acc_pct_if_life_flask_recent": 0.25,
    "acc_while_moving": 0.30,
    "as_if_flask_recent": 0.85,
    "as_per_enemy_within_2m": 1.4,
    "inc_as_while_surrounded": 0.80,
    "hits_cannot_be_evaded_vs_heavy_stunned": 6.0,
    "crit_multi_while_readied": 0.55,
    "crit_multi_no_recent_crit": 0.45,
    "crit_multi_ambushing": 0.50,
    "as_while_not_low_mana": 1.1,
    "buried_blade_presence_dmg": 0.45,
    "buried_blade_presence_light_dmg": 0.45,
    "buried_blade_presence_shock_mag": 0.55,
    "inc_melee_if_proj_hit_8s": 0.45,
    "crit_multi_enemy_exited_presence_recently": 0.40,
    "crit_multi_vs_bleeding": 0.45,
    "as_if_hit_recently": 0.65,
    "stun_buildup_close_range_inc": 0.30,
    "crit_dmg_vs_broken_armour": 0.65,
    "opening_blow_crit_multi": 0.55,
    "inc_crit_dmg_power_charge_recent": 0.55,
    "inc_ele_atk_flask_recent": 0.35,
    "inc_melee_vs_heavy_stunned": 0.35,
    "pen_ele_per_glory_skill_6s": 0.65,
    "max_rage_if_glory_skill_20s": 1.2,
    "extra_phys_while_readied": 1.2,
    "extra_fire_consumed_frenzy": 1.0,
    "extra_cold_consumed_frenzy": 1.0,
    "extra_light_consumed_frenzy": 1.0,
    "extra_fire_consumed_endurance": 0.80,
    "emp_extra_phys_fire": 1.1,
    "emp_extra_cold": 1.1,
    "extra_light_on_shocked_ground": 0.80,
    "extra_cold_on_chilled_ground": 0.80,
    "extra_fire_on_ignited_ground": 0.80,
    "extra_fire_consuming_heat": 0.80,
    "rage_on_life_flask": 0.80,
    "rage_on_melee_hit_frenzy_recent": 2.0,
    "impale_mag_per_extracted_8s": 1.5,
    "blind_eff_per_dark_spent_8s": 2.0,
    "inc_chaos_per_dark_spent_8s": 3.5,
    "immob_buildup_vs_constructs": 0.15,
    "ailment_dur_on_beasts": 0.15,
    "boosted_intimidate_chance": 0.30,
    "boosted_intimidate_effect_inc": 0.30,
    "more_dmg_hit_on_low_life_8s": 0.50,
    "inc_cold_while_herald_of_ice": 0.25,
    "inc_fire_while_herald_of_ash": 0.25,
    "inc_light_while_herald_of_thunder": 0.25,
    "inc_chaos_while_herald_of_plague": 0.25,
    "inc_phys_while_herald_of_blood": 0.25,
    "inc_dmg_while_herald": 0.35,
    "inc_fire_dmg_while_ignited": 0.15,
    "inc_cold_dmg_while_chilled": 0.15,
    "inc_light_dmg_while_shocked": 0.15,
    "inc_phys_dmg_while_bleeding": 0.15,
    "inc_chaos_dmg_while_poisoned": 0.15,
    "inc_generic_dmg_while_ignited": 0.15,
    "attack_speed_while_leeching": 0.80,
    "inc_dmg_while_leeching": 0.35,
    "crit_multi_vs_stunned": 0.35,
    "crit_chance_per_blue_support": 0.25,
    "skill_speed_per_green_support": 0.85,
    "skill_speed_open_weakness_presence": 0.55,
    "minion_as_per_rage": 0.10,
    "minion_attack_speed": 0.10,
    "attack_dmg_vs_bleeding": 0.30,
    "extra_phys_cold_vs_dazed": 0.40,
    "extra_phys_light_vs_dazed": 0.40,
    "immob_buildup_scoped_cond": 0.15,
    "stun_buildup_scoped_cond": 0.15,
    "maim_vs_bleeding_chance": 0.15,
    "aggravate_bleed_chance": 0.25,
    "parry_stun_buildup_inc": 0.15,
    "ballista_attack_speed": 0.10,
}

_CONDITIONAL_SUSTAIN_KEY_WEIGHT: dict[str, float] = {
    "celestial_concoction": 28.0,
    "mreg_shocked_recently": 0.45,
    "mana_regen_while_shocked": 0.15,
    "life_recover_pct_on_warcry": 1.2,
    "mana_recover_pct_on_warcry": 1.0,
    "faster_es_recharge_if_stunned_recently": 0.35,
    "mana_regen_pct_while_stationary": 0.25,
    "mana_regen_pct_while_moving": 0.35,
    "mana_regen_pct_max_if_remnant_recent": 4.0,
    "life_regen_pct_recent_remnant": 4.0,
    "life_regen_on_stun_pct": 1.2,
    "inc_life_regen_rate_if_life_flask_recent": 0.35,
    "life_regen_while_ignited": 0.15,
    "life_regen_pct_if_life_flask_recent": 2.5,
    "life_regen_pct_while_stationary": 3.0,
    "life_regen_pct_while_ailment": 2.0,
    "inc_life_regen_rate_while_stationary": 0.30,
    "inc_life_regen_rate_while_moving": 0.35,
    "inc_life_regen_rate_low_life": 0.25,
    "life_recover_pct_on_mana_flask": 1.2,
    "life_recover_pct_on_heavy_stun": 0.35,
    "life_recover_pct_on_banner": 0.35,
    "mana_recover_pct_on_banner": 0.30,
    "life_on_kill_recent_lflask_8s": 1.2,
    "mana_recover_pct_on_charm": 1.2,
    "mana_pct_if_blue_supports": 0.60,
    "inc_life_leeched_if_life_flask_recent": 0.35,
    "inc_leech_while_readied": 0.45,
    "life_recoup_while_channelling_pct": 0.50,
    "life_flask_instant_low_life_pct": 0.40,
    "flask_life_rec_low_life_inc": 0.35,
    "flask_life_rec_active_charm": 0.30,
    "flask_mana_rec_active_charm": 0.30,
    "mana_flask_low_charges_per_s": 10.0,
    "mana_cost_converted_to_life_if_life_flask_recent": 0.20,
    "mana_cost_eff_low_mana": 0.40,
    "spirit_res_eff_per_idol": 0.40,
    "minion_res_eff": 0.10,
    "companion_res_eff": 0.10,
    "companion_res_eff_more": 0.15,
    "totem_cost_eff": 0.10,
    "totem_mana_cost_eff": 0.10,
}

_CONDITIONAL_UTILITY_KEY_WEIGHT: dict[str, float] = {
    "move_speed_while_sprinting": 0.45,
    "move_speed_if_mark_recent": 1.0,
    "move_speed_while_surrounded": 0.65,
    "move_speed_in_stealth": 0.65,
    "move_speed_active_charm": 0.80,
    "move_speed_if_green_supports": 1.2,
    "aoe_while_readied": 0.35,
    "aoe_if_stunned_recently": 0.35,
    "ms_penalty_red_while_readied": 0.50,
    "ms_penalty_red_if_green_supports": 0.50,
    "glory_on_boosted_skill_use": 4.0,
}

_DOWNSIDE_KEY_WEIGHT: dict[str, float] = {
    "amulet_disabled_for_player": 35.0,
    "never_crit": 25.0,
    "no_spirit": 30.0,
    "no_non_fire_dmg": 18.0,
    "no_rage_effect": 18.0,
    "evade_unlucky": 14.0,
    "es_no_recharge": 12.0,
    "cannot_use_charms": 10.0,
    "leech_only_life_recovery": 12.0,
    "es_recovery_restricted": 10.0,
    "dodge_roll_no_avoid": 10.0,
    "self_blind_on_blind_hit": 6.0,
    "short_base_bleed_dur": 8.0,
    "triple_weapon_attr_req": 0.08,
    "mana_cost_doubled": 0.25,
    "str_life_halved": 0.30,
    "less_spirit_res_eff": 0.85,
    "reduced_minion_res_eff": 0.65,
    "totem_spirit_reservation_cost": 0.45,
    "deflect_dr_penalty": 1.5,
    "no_damage_over_time": 16.0,
    "self_ignite_reflect": 14.0,
    "sprint_ms_halved": 8.0,
    "ms_penalty_inc": 1.2,
    "less_spirit": 0.85,
    "mana_cost_inc": 0.65,
    "life_cost_inc": 0.65,
    "reduced_armour_evasion_and_energy_shield": 2.2,
    "lose_defiler_on_phys_hit": 10.0,
    "less_armour_evasion_and_energy_shield": 2.6,
    "less_armour_and_evasion_rating": 1.8,
    "less_maximum_life": 2.2,
    "less_maximum_mana": 1.2,
    "less_maximum_energy_shield": 2.0,
    "less_attributes": 1.6,
    "less_armour": 1.2,
    "less_evasion_rating": 1.2,
    "less_mana_recovery_rate": 1.5,
    "less_life_recovery_from_flasks": 1.2,
    "less_life_leech_speed_pct": 1.0,
    "less_magnitude_of_shock_you_inflict": 0.8,
    "less_magnitude_of_chill_you_inflict": 0.6,
    "minus_all_elemental_res_per_non_idol_augment": 0.90,
    "delayed_hit_damage_taken_pct": 0.60,
}


@dataclass(frozen=True)
class NodeScoreBreakdown:
    """Deterministic multi-scenario valuation for one passive node."""

    boss_score: float
    clear_score: float
    defence_score: float
    sustain_score: float
    utility_score: float
    total_score: float
    penalty_score: float = 0.0

    @property
    def max_abs_component(self) -> float:
        return max(
            abs(self.boss_score),
            abs(self.clear_score),
            abs(self.defence_score),
            abs(self.sustain_score),
            abs(self.utility_score),
            abs(self.penalty_score),
            abs(self.total_score),
        )


def _sum_weighted(bucket: Mapping[str, float], table: Mapping[str, float], default_w: float = 0.60) -> float:
    return sum(abs(float(val)) * table.get(k, default_w) for k, val in bucket.items())


_ARMOUR_BREAK_OFFENCE_KEYS: frozenset[str] = frozenset(
    {
        "armour_break_inc",
        "fully_broken_armour_effect_inc",
        "inc_dmg_vs_broken_armour",
        "maim_on_full_armour_break",
        "broken_armour_no_enemy_regen",
        "broken_armour_ele_taken",
    }
)
_ARMOUR_BREAK_UTILITY_KEYS: frozenset[str] = frozenset({"armour_break_dur_inc"})


def _ailment_cond_line_active(
    raw_line: str,
    profile: BuildArchetypeProfile,
    active_ailments: frozenset[str] | None,
) -> bool:
    """Return True iff the ailment required by an `inc_dmg_with_ailment_cond` stat line is inflicted by the build."""
    sl = raw_line.lower()
    if active_ailments is not None:
        ails = {a.lower() for a in active_ailments}
        has_ignite = bool(ails & {"ignite", "ignited", "burning", "burn"})
        has_bleed = bool(ails & {"bleed", "bleeding"})
        has_shock = bool(ails & {"shock", "shocked"})
        has_cold = bool(ails & {"chill", "chilled", "freeze", "frozen"})
        has_poison = bool(ails & {"poison", "poisoned"})
    else:
        has_ignite = bool(profile.uses_ignite)
        has_bleed = bool(profile.uses_bleed)
        has_shock = bool(profile.uses_shock)
        has_cold = bool(profile.uses_freeze_chill)
        has_poison = bool(profile.uses_poison)

    matched: list[bool] = []
    if "burning" in sl or "ignited" in sl or "ignite" in sl:
        matched.append(has_ignite)
    if "bleeding" in sl or "bleed" in sl:
        matched.append(has_bleed)
    if "shocked" in sl or "shock" in sl:
        matched.append(has_shock)
    if "frozen" in sl or "freeze" in sl or "chilled" in sl or "chill" in sl:
        matched.append(has_cold)
    if "poisoned" in sl or "poison" in sl:
        matched.append(has_poison)
    if matched:
        return any(matched)
    if "elemental ailment" in sl:
        return has_ignite or has_shock or has_cold
    if "ailment" in sl:
        return has_ignite or has_bleed or has_shock or has_cold or has_poison
    return True


def score_node_boss_clear(
    parsed_node: ParsedNodeStats,
    profile: BuildArchetypeProfile,
    weights: ScoreWeights | None = None,
    *,
    lavianga_active: bool | None = None,
    has_armour_break: bool | None = None,
    active_ailments: frozenset[str] | None = None,
) -> NodeScoreBreakdown:
    """Compute a clean deterministic Bossing vs. Clearing + Defence/Sustain/Utility score strictly from parsed stats.

    * Pure Bossing stats (`parsed_node.boss`) contribute ONLY to `boss_score`.
    * Pure Clearing stats (`parsed_node.clear`) contribute ONLY to `clear_score`.
    * Shared offence (`parsed_node.offence`) contributes to BOTH `boss_score` and `clear_score`.
    * AoE (`utility["inc_aoe"]`) is stored ONCE in `utility` (never doubled in aggregation) and derives clearing
      scenario value cleanly during scoring.
    * `armour_break_inc` (and related Armour Break keys) score `0.0` when `has_armour_break=False` (or
      `not profile.uses_armour_break`).
    * `inc_dmg_with_ailment_cond` (e.g. Burning enemies `51369`/`56061`) scores `0.0` when the build does not
      inflict that ailment (`active_ailments` or `profile`).
    * NO artificial `±1e-4` clamp and NO flat `+12.0 * count` conditional flag padding!
    """
    w = weights if weights is not None else DEFAULT_SCORE_WEIGHTS
    if not parsed_node.has_relevant_stats:
        return NodeScoreBreakdown(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    eff_ab_raw = w.has_armour_break if has_armour_break is None else bool(has_armour_break)
    eff_armour_break = bool(profile.uses_armour_break) if eff_ab_raw is None else bool(eff_ab_raw)
    eff_ailments = w.active_ailments if active_ailments is None else active_ailments

    off_bucket: dict[str, float] = dict(parsed_node.offence)
    if not eff_armour_break:
        for _abk in _ARMOUR_BREAK_OFFENCE_KEYS:
            off_bucket.pop(_abk, None)
    if "inc_dmg_with_ailment_cond" in off_bucket:
        ail_lines = [pl for pl in parsed_node.parsed_lines if pl.key == "inc_dmg_with_ailment_cond"]
        if ail_lines:
            active_val = sum(
                abs(float(pl.value))
                for pl in ail_lines
                if _ailment_cond_line_active(pl.raw_line, profile, eff_ailments)
            )
            if active_val > 0.0:
                off_bucket["inc_dmg_with_ailment_cond"] = active_val
            else:
                off_bucket.pop("inc_dmg_with_ailment_cond", None)

    shared_off = _sum_weighted(off_bucket, _OFFENCE_KEY_WEIGHT)
    shared_off += _sum_weighted(parsed_node.conditionals, _CONDITIONAL_OFFENCE_KEY_WEIGHT, default_w=0.0)
    boss_only = _sum_weighted(parsed_node.boss, _BOSS_KEY_WEIGHT)
    clear_only = _sum_weighted(parsed_node.clear, _CLEAR_KEY_WEIGHT)
    # Derive clear-speed valuation from AoE without storing inc_aoe in two buckets
    aoe_clear = abs(parsed_node.utility.get("inc_aoe", 0.0)) * 0.65

    boss_score = boss_only + shared_off
    clear_score = clear_only + shared_off + aoe_clear
    defence_score = _sum_weighted(parsed_node.defence, _DEFENCE_KEY_WEIGHT)
    if "defend_with_armour_chance_pct" in parsed_node.defence:
        chance_frac = max(0.0, float(parsed_node.defence.get("defend_with_armour_chance_pct", 0.0))) / 100.0
        extra_mult_pct = max(0.0, float(parsed_node.defence.get("defend_with_armour_chance_mult_pct", 100.0)) - 100.0)
        defence_score += chance_frac * extra_mult_pct * _DEFENCE_KEY_WEIGHT["defend_with_armour_pct"]
    defence_score += _sum_weighted(parsed_node.conditionals, _CONDITIONAL_KEY_WEIGHT, default_w=0.0)
    sustain_table = _SUSTAIN_KEY_WEIGHT
    eff_lavianga = w.lavianga_active if lavianga_active is None else bool(lavianga_active)
    if eff_lavianga and (
        "attack_cost_eff_used_mflask_8s" in parsed_node.sustain or "mreg_used_mflask_8s" in parsed_node.sustain
    ):
        sustain_table = {
            **_SUSTAIN_KEY_WEIGHT,
            "attack_cost_eff_used_mflask_8s": 1.25,
            "mreg_used_mflask_8s": 0.85,
        }
    sustain_score = _sum_weighted(parsed_node.sustain, sustain_table)
    sustain_score += _sum_weighted(parsed_node.conditionals, _CONDITIONAL_SUSTAIN_KEY_WEIGHT, default_w=0.0)
    util_bucket: dict[str, float] = dict(parsed_node.utility)
    if not eff_armour_break:
        for _abuk in _ARMOUR_BREAK_UTILITY_KEYS:
            util_bucket.pop(_abuk, None)
    utility_score = _sum_weighted(util_bucket, _UTILITY_KEY_WEIGHT)
    utility_score += _sum_weighted(parsed_node.conditionals, _CONDITIONAL_UTILITY_KEY_WEIGHT, default_w=0.0)
    attr_score = _sum_weighted(parsed_node.attributes, _ATTR_KEY_WEIGHT)
    utility_score += attr_score * w.attribute_weight

    penalty_score = _sum_weighted(parsed_node.downsides, _DOWNSIDE_KEY_WEIGHT, default_w=0.65)

    total_score = (
        boss_score * w.boss_weight
        + clear_score * w.clear_weight
        + defence_score * w.defence_weight
        + sustain_score * w.sustain_weight
        + utility_score * w.utility_weight
        - penalty_score * w.downside_weight
    )

    return NodeScoreBreakdown(
        boss_score=round(boss_score, 4),
        clear_score=round(clear_score, 4),
        defence_score=round(defence_score, 4),
        sustain_score=round(sustain_score, 4),
        utility_score=round(utility_score, 4),
        total_score=round(total_score, 4),
        penalty_score=round(penalty_score, 4),
    )


# ===========================================================================
# 3. Whole-Tree Zero-Value & Unparsed-Line Auditor
# ===========================================================================


@dataclass(frozen=True)
class ZeroNodeRecord:
    """One unexplained zero-value or unparsed relevant node caught by `audit_tree_zero_value`."""

    node_id: str
    name: str
    kind: NodeKind
    stats: tuple[str, ...]
    unparsed_lines: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class KindAuditStats:
    """Per-kind counts (`small`, `travel`, `notable`, `keystone`) from a whole-tree audit."""

    total: int
    relevant_nonzero: int
    architectural_miss: int
    unexplained_zero: int


@dataclass(frozen=True)
class TreeAuditReport:
    """Complete whole-tree audit result over all non-ascendancy nodes in `tree-1.0.0.json`."""

    profile_name: str
    total_non_ascendancy_nodes: int
    empty_or_socket_nodes: int
    by_kind: dict[str, KindAuditStats]
    unexplained_zero_nodes: tuple[ZeroNodeRecord, ...] = ()
    unparsed_line_nodes: tuple[ZeroNodeRecord, ...] = ()
    architectural_miss_reasons: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return len(self.unexplained_zero_nodes) == 0 and len(self.unparsed_line_nodes) == 0

    def summary_markdown(self) -> str:
        """Render a concise Markdown audit summary table suitable for PR descriptions or logs."""
        lines = [
            f"### Whole-Tree Zero-Value Audit — `{self.profile_name}`",
            "| Node Kind | Total | Relevant (Non-Zero) | Architectural Miss | Unexplained Zero |",
            "|---|---:|---:|---:|---:|",
        ]
        for k in ("small", "travel", "notable", "keystone"):
            st = self.by_kind[k]
            lines.append(
                f"| `{k}` | {st.total} | {st.relevant_nonzero} | {st.architectural_miss} | {st.unexplained_zero} |"
            )
        tot_n = sum(st.total for st in self.by_kind.values())
        tot_r = sum(st.relevant_nonzero for st in self.by_kind.values())
        tot_m = sum(st.architectural_miss for st in self.by_kind.values())
        tot_z = sum(st.unexplained_zero for st in self.by_kind.values())
        lines.append(f"| **Total active** | **{tot_n}** | **{tot_r}** | **{tot_m}** | **{tot_z}** |")
        lines.append(f"\nUnparsed relevant line nodes: **{len(self.unparsed_line_nodes)}**")
        return "\n".join(lines)


def audit_tree_zero_value(
    profile: BuildArchetypeProfile,
    score_fn: Callable[[ParsedNodeStats, BuildArchetypeProfile], NodeScoreBreakdown | float] | None = None,
    *,
    tree_path: Path = _P.TREE_JSON,
) -> TreeAuditReport:
    """Audit EVERY non-ascendancy node in `data/reference/tree-1.0.0.json` against `profile`.

    Passes ONLY when:
      1. ZERO relevant stat lines anywhere in the tree are unparsed (`len(unparsed_line_nodes) == 0`), AND
      2. ZERO relevant nodes evaluate to `0.0` across all scenarios/components (`len(unexplained_zero_nodes) == 0`).
    """
    raw = load_tree_data(tree_path)
    parsed_map = parse_tree_nodes(profile, tree_path)
    scorer = score_fn if score_fn is not None else score_node_boss_clear

    counts: dict[str, list[int]] = {
        "small": [0, 0, 0, 0],
        "travel": [0, 0, 0, 0],
        "notable": [0, 0, 0, 0],
        "keystone": [0, 0, 0, 0],
    }
    miss_reasons: Counter[str] = Counter()
    unexplained: list[ZeroNodeRecord] = []
    unparsed_recs: list[ZeroNodeRecord] = []
    empty_or_socket = 0
    total_non_asc = 0

    for nid, ndata in raw["nodes"].items():
        if ndata.get("ascendancyId"):
            continue
        total_non_asc += 1
        pn = parsed_map[str(nid)]
        rel = classify_node_relevance(pn, profile)
        if rel.status == "EMPTY_OR_SOCKET":
            empty_or_socket += 1
            continue
        kind_key = pn.kind if pn.kind in counts else "small"
        counts[kind_key][0] += 1

        if pn.unparsed_lines:
            unparsed_recs.append(
                ZeroNodeRecord(
                    node_id=pn.node_id,
                    name=pn.name,
                    kind=pn.kind,
                    stats=tuple(str(x) for x in (ndata.get("stats") or ())),
                    unparsed_lines=pn.unparsed_lines,
                    reason=f"unparsed_lines:{len(pn.unparsed_lines)}",
                )
            )

        if rel.status == "ARCHITECTURAL_MISS":
            counts[kind_key][2] += 1
            for _, r in rel.missed_lines:
                miss_reasons[r] += 1
            continue

        sc = scorer(pn, profile)
        is_nonzero = sc.max_abs_component > 0.0 if isinstance(sc, NodeScoreBreakdown) else abs(float(sc)) > 0.0

        if is_nonzero:
            counts[kind_key][1] += 1
        else:
            counts[kind_key][3] += 1
            unexplained.append(
                ZeroNodeRecord(
                    node_id=pn.node_id,
                    name=pn.name,
                    kind=pn.kind,
                    stats=tuple(str(x) for x in (ndata.get("stats") or ())),
                    unparsed_lines=pn.unparsed_lines,
                    reason=rel.reason,
                )
            )

    by_kind = {
        k: KindAuditStats(total=v[0], relevant_nonzero=v[1], architectural_miss=v[2], unexplained_zero=v[3])
        for k, v in counts.items()
    }
    return TreeAuditReport(
        profile_name=profile.name,
        total_non_ascendancy_nodes=total_non_asc,
        empty_or_socket_nodes=empty_or_socket,
        by_kind=by_kind,
        unexplained_zero_nodes=tuple(unexplained),
        unparsed_line_nodes=tuple(unparsed_recs),
        architectural_miss_reasons=dict(miss_reasons.most_common()),
    )


@dataclass(frozen=True)
class AttributeHygieneReport:
    """Strict non-travel Attribute node hygiene report for one allocated passive set."""

    attr_nodes: tuple[str, ...]
    dead_end_attrs: tuple[str, ...]
    redundant_attrs: tuple[str, ...]
    zero_notable_sub_attrs: tuple[str, ...]

    @property
    def is_clean(self) -> bool:
        return not (self.dead_end_attrs or self.redundant_attrs or self.zero_notable_sub_attrs)


def is_attribute_node(nid: str, raw_nodes: Mapping[str, Mapping[str, object]]) -> bool:
    """Return True when ``nid`` is a generic Attribute travel node."""
    nd = raw_nodes.get(str(nid), {})
    return nd.get("name") == "Attribute" or bool(nd.get("isGenericAttribute"))


from sebbuild_poe2.core.tree_graph import nid_sort_key


def _node_sort_key(nid: str) -> tuple[int, int, str]:
    return nid_sort_key(nid)


def _get_or_build_hygiene_csr(tg: object, *, allow_build: bool = True) -> tuple | None:
    """Return cached CSR arrays for Blood `tree_engine` ops on ``tg`` (O(1) hit when ``_graph_token`` is present)."""
    import ctypes

    adj = getattr(tg, "adj", None)
    eff_nodes = getattr(tg, "eff_nodes", None)
    if adj is None or eff_nodes is None:
        return None
    unl_prereqs = getattr(tg, "unlock_prereqs", None)
    if unl_prereqs is None:
        unl_prereqs = {}

    tok = getattr(tg, "_graph_token", None)
    raw_attr_ov = getattr(tg, "attr_nodes", None)
    raw_imp_ov = getattr(tg, "important_nodes", None)
    cache = getattr(tg, "_hygiene_csr_cache", None)

    if tok is not None:
        if cache is not None and len(cache) == 25:
            (
                n_c,
                _nids_c,
                _nid_to_idx_c,
                _c_aoff,
                _c_adst,
                _c_nid_key,
                _c_sock,
                _c_attr,
                _c_imp,
                _c_unodes,
                _c_uoff,
                _c_ureq,
                _n_unl_c,
                adj_ref_c,
                eff_ref_c,
                unl_ref_c,
                _adj_sig_c,
                _eff_sig_c,
                _unl_sig_c,
                attr_raw_c,
                attr_ov_c,
                imp_raw_c,
                imp_ov_c,
                tok_c,
                _branch_forb_c,
            ) = cache
            if (
                tok_c is not None
                and tok == tok_c
                and adj is adj_ref_c
                and eff_nodes is eff_ref_c
                and unl_prereqs is unl_ref_c
                and len(eff_nodes) == n_c
            ):
                attr_ok = raw_attr_ov is attr_raw_c or (
                    (frozenset(str(x) for x in raw_attr_ov) if raw_attr_ov is not None else None) == attr_ov_c
                )
                imp_ok = attr_ok and (
                    raw_imp_ov is imp_raw_c
                    or (frozenset(str(x) for x in raw_imp_ov) if raw_imp_ov is not None else None) == imp_ov_c
                )
                if imp_ok:
                    return cache
        if not allow_build:
            return None
        cur_adj_sig = None
        cur_eff_sig = None
        cur_unl_sig = None
        cur_attr_ov = frozenset(str(x) for x in raw_attr_ov) if raw_attr_ov is not None else None
        cur_imp_ov = frozenset(str(x) for x in raw_imp_ov) if raw_imp_ov is not None else None
    else:
        if not allow_build and cache is None:
            return None
        cur_attr_ov = frozenset(str(x) for x in raw_attr_ov) if raw_attr_ov is not None else None
        cur_imp_ov = frozenset(str(x) for x in raw_imp_ov) if raw_imp_ov is not None else None
        cur_adj_sig = tuple(
            (u, v if isinstance(v, tuple) else (tuple(v) if isinstance(v, list) else frozenset(v)))
            for u, v in adj.items()
        )
        cur_eff_sig = tuple(
            (
                k,
                nd.get("name"),
                bool(nd.get("isGenericAttribute")),
                bool(nd.get("isJewelSocket")),
                bool(nd.get("isNotable")),
                bool(nd.get("isKeystone")),
                bool(nd.get("ascendancyId") or nd.get("ascendancyName") or nd.get("isAscendancyStart")),
                tuple(nd.get("stats") or ()),
            )
            for k, nd in eff_nodes.items()
        )
        cur_unl_sig = tuple((str(k), frozenset(str(r) for r in v)) for k, v in unl_prereqs.items())
        if cache is not None and len(cache) == 25:
            (
                n_c,
                _nids_c,
                _nid_to_idx_c,
                _c_aoff,
                _c_adst,
                _c_nid_key,
                _c_sock,
                _c_attr,
                _c_imp,
                _c_unodes,
                _c_uoff,
                _c_ureq,
                _n_unl_c,
                adj_ref_c,
                eff_ref_c,
                unl_ref_c,
                adj_sig_c,
                eff_sig_c,
                unl_sig_c,
                _attr_raw_c,
                attr_ov_c,
                _imp_raw_c,
                imp_ov_c,
                tok_c,
                _branch_forb_c,
            ) = cache
            if (
                tok_c is None
                and adj is adj_ref_c
                and eff_nodes is eff_ref_c
                and unl_prereqs is unl_ref_c
                and len(eff_nodes) == n_c
                and cur_adj_sig == adj_sig_c
                and cur_eff_sig == eff_sig_c
                and cur_unl_sig == unl_sig_c
                and cur_attr_ov == attr_ov_c
                and cur_imp_ov == imp_ov_c
            ):
                return cache
        if not allow_build:
            return None

    nids = list(eff_nodes.keys())
    n = len(nids)
    if n <= 0:
        return None
    nid_to_idx = {nid: i for i, nid in enumerate(nids)}
    a_off = [0]
    a_dst: list[int] = []
    for nid in nids:
        for nb in adj.get(nid, ()):
            nb_i = nid_to_idx.get(nb)
            if nb_i is not None:
                a_dst.append(nb_i)
        a_off.append(len(a_dst))
    c_aoff = (ctypes.c_int32 * len(a_off))(*a_off)
    c_adst = (ctypes.c_int32 * max(1, len(a_dst)))(*(a_dst or [0]))
    if all(isinstance(x, str) and x.isascii() and x.isdigit() and int(x) <= 0x7FFF_FFFF for x in nids):
        c_nid_key: object = (ctypes.c_int32 * n)(*(int(x) for x in nids))
    else:
        c_nid_key = None
    c_sock = (ctypes.c_uint8 * n)(*(1 if eff_nodes.get(x, {}).get("isJewelSocket") else 0 for x in nids))
    attr_set = cur_attr_ov
    if attr_set is None:
        attr_set = frozenset(x for x in nids if is_attribute_node(x, eff_nodes))
    imp_set = cur_imp_ov
    if imp_set is None:
        imp_set = frozenset(
            x for x, nd in eff_nodes.items() if nd.get("isNotable") or nd.get("isKeystone") or nd.get("isJewelSocket")
        )
    c_attr = (ctypes.c_uint8 * n)(*(1 if x in attr_set else 0 for x in nids))
    c_imp = (ctypes.c_uint8 * n)(*(1 if x in imp_set else 0 for x in nids))
    branch_forb_idx = tuple(
        i
        for i, x in enumerate(nids)
        if (nd := eff_nodes.get(x, {}))
        and (nd.get("isKeystone") or nd.get("ascendancyId") or nd.get("ascendancyName") or nd.get("isAscendancyStart"))
    )
    u_nodes: list[int] = []
    u_off: list[int] = [0]
    u_req: list[int] = []
    for un_s, reqs in unl_prereqs.items():
        un_i = nid_to_idx.get(str(un_s))
        if un_i is None or not reqs:
            continue
        u_nodes.append(un_i)
        for r in reqs:
            ri = nid_to_idx.get(str(r))
            u_req.append(-1 if ri is None else ri)
        u_off.append(len(u_req))
    n_unl = len(u_nodes)
    c_unodes = (ctypes.c_int32 * max(1, n_unl))(*(u_nodes or [0]))
    c_uoff = (ctypes.c_int32 * len(u_off))(*u_off)
    c_ureq = (ctypes.c_int32 * max(1, len(u_req)))(*(u_req or [0]))
    cache = (
        n,
        nids,
        nid_to_idx,
        c_aoff,
        c_adst,
        c_nid_key,
        c_sock,
        c_attr,
        c_imp,
        c_unodes,
        c_uoff,
        c_ureq,
        n_unl,
        adj,
        eff_nodes,
        unl_prereqs,
        cur_adj_sig,
        cur_eff_sig,
        cur_unl_sig,
        raw_attr_ov,
        cur_attr_ov,
        raw_imp_ov,
        cur_imp_ov,
        tok,
        branch_forb_idx,
    )
    try:
        object.__setattr__(tg, "_hygiene_csr_cache", cache)
    except (AttributeError, TypeError):
        pass
    return cache


def is_attribute_node_hygiene_clean_with_tg(
    alloc_nodes: Iterable[str],
    tg: object,
    *,
    root: str = "50986",
    attr_nodes: frozenset[str] | set[str] | None = None,
    important_nodes: frozenset[str] | set[str] | None = None,
) -> bool:
    """CSR-accelerated Blood equivalent of ``is_attribute_node_hygiene_clean`` using ``tg._hygiene_csr_cache``."""
    from sebbuild_poe2.core import _blood_bridge as _bb

    adj = tg.adj  # type: ignore[attr-defined]
    eff_nodes = tg.eff_nodes  # type: ignore[attr-defined]
    tg_attr = getattr(tg, "attr_nodes", None)
    tg_imp = getattr(tg, "important_nodes", None)
    use_attr = attr_nodes if attr_nodes is not None else tg_attr
    use_imp = important_nodes if important_nodes is not None else tg_imp

    if not eff_nodes:
        return True
    cache = _get_or_build_hygiene_csr(tg, allow_build=True)
    if cache is None:
        raise RuntimeError("Failed to build CSR cache for tree_audit.is_attribute_node_hygiene_clean_with_tg")
    (
        n,
        _nids,
        nid_to_idx,
        c_aoff,
        c_adst,
        _c_nid_key,
        _c_sock,
        c_attr,
        c_imp,
        _c_unodes,
        _c_uoff,
        _c_ureq,
        _n_unl,
        _adj_ref,
        _eff_ref,
        _unl_ref,
        _adj_sig,
        _eff_sig,
        _unl_sig,
        attr_raw_c,
        attr_ov_c,
        imp_raw_c,
        imp_ov_c,
        _tok_c,
        _branch_forb_c,
    ) = cache
    root_s = str(root)
    root_i = nid_to_idx.get(root_s)
    attr_match = (
        (attr_nodes is None) or (attr_nodes is attr_raw_c) or (frozenset(str(x) for x in attr_nodes) == attr_ov_c)
    )
    imp_match = (
        (important_nodes is None)
        or (important_nodes is imp_raw_c)
        or (frozenset(str(x) for x in important_nodes) == imp_ov_c)
    )
    if root_i is not None and attr_match and imp_match:
        alloc_idx: list[int] = []
        all_mapped = True
        for x in alloc_nodes:
            xs = x if isinstance(x, str) else str(x)
            if xs == root_s:
                continue
            xi = nid_to_idx.get(xs)
            if xi is None:
                all_mapped = False
                break
            alloc_idx.append(xi)
        if all_mapped:
            res = _bb.is_attr_hygiene_clean_csr_blood(
                n,
                c_aoff,
                len(c_aoff),
                c_adst,
                len(c_adst),
                c_attr,
                c_imp,
                alloc_idx,
                root_i,
            )
            if res is None:
                raise RuntimeError("Blood is_attr_hygiene_clean_csr returned None")
            return res
    return is_attribute_node_hygiene_clean(
        alloc_nodes,
        adj,
        eff_nodes,
        root=root,
        attr_nodes=use_attr,
        important_nodes=use_imp,
    )


def is_attribute_node_hygiene_clean(
    alloc_nodes: Iterable[str],
    adj: Mapping[str, Iterable[str]],
    raw_nodes: Mapping[str, Mapping[str, object]],
    *,
    root: str = "50986",
    attr_nodes: frozenset[str] | set[str] | None = None,
    important_nodes: frozenset[str] | set[str] | None = None,
) -> bool:
    """Fast exact boolean equivalent of ``audit_attribute_node_hygiene(...).is_clean``.

    Skips ``is_attribute_node`` dict lookups when ``attr_nodes`` is supplied, exits immediately on
    any attribute node with induced degree ``<= 1`` before running Tarjan DFS, and avoids sorting.
    """
    root = str(root)
    alloc_set = (
        set(alloc_nodes)
        if (isinstance(alloc_nodes, (set, frozenset)) and all(isinstance(n, str) for n in alloc_nodes))
        else {str(n) for n in alloc_nodes}
    )
    alloc_set.discard(root)
    if attr_nodes is not None:
        attr_set = alloc_set & attr_nodes
    else:
        attr_set = {n for n in alloc_set if is_attribute_node(n, raw_nodes)}
    if not attr_set:
        return True

    s = alloc_set | {root}
    # Fast degree <= 1 check before building the full induced subgraph or running Tarjan DFS
    for a in attr_set:
        deg_a = 0
        for nb in adj.get(a, ()):
            if nb in s:
                deg_a += 1
                if deg_a >= 2:
                    break
        if deg_a <= 1:
            return False

    sub_adj: dict[str, list[str]] = {u: [nb for nb in adj.get(u, ()) if nb in s] for u in s}
    non_attrs = alloc_set - attr_set
    if important_nodes is not None:
        important_set = alloc_set & important_nodes
    else:
        important_set = {
            n
            for n in alloc_set
            if raw_nodes.get(n, {}).get("isNotable")
            or raw_nodes.get(n, {}).get("isKeystone")
            or raw_nodes.get(n, {}).get("isJewelSocket")
        }

    # Iterative Tarjan articulation-point DFS from `root` on `sub_adj` (no sorting).
    tin: dict[str, int] = {root: 0}
    low: dict[str, int] = {root: 0}
    parent: dict[str, str | None] = {root: None}
    sub_has_non_attr: dict[str, bool] = {root: False}
    sub_has_imp: dict[str, bool] = {root: False}
    disc_non_attr: dict[str, bool] = {root: False}
    disc_imp: dict[str, bool] = {root: False}

    timer = 0
    stack: list[tuple[str, int]] = [(root, 0)]
    while stack:
        u, idx = stack[-1]
        nbs = sub_adj[u]
        if idx < len(nbs):
            stack[-1] = (u, idx + 1)
            v = nbs[idx]
            if v == parent[u]:
                continue
            if v in tin:
                low[u] = min(low[u], tin[v])
            else:
                timer += 1
                tin[v] = low[v] = timer
                parent[v] = u
                sub_has_non_attr[v] = v in non_attrs
                sub_has_imp[v] = v in important_set
                disc_non_attr[v] = False
                disc_imp[v] = False
                stack.append((v, 0))
        else:
            stack.pop()
            p = parent[u]
            if p is not None:
                low[p] = min(low[p], low[u])
                if sub_has_non_attr[u]:
                    sub_has_non_attr[p] = True
                if sub_has_imp[u]:
                    sub_has_imp[p] = True
                if low[u] >= tin[p]:
                    if sub_has_non_attr[u]:
                        disc_non_attr[p] = True
                    if sub_has_imp[u]:
                        disc_imp[p] = True

    if len(tin) == len(s):
        for a in attr_set:
            if not disc_non_attr.get(a, False) or not disc_imp.get(a, False):
                return False
        return True

    # Degenerate disconnected `s`: check each unreachable attribute node against its OWN connected component.
    unreach = s - tin.keys()
    for a in attr_set:
        if a not in tin:
            comp_a = {a}
            q_a = [a]
            while q_a:
                cur_a = q_a.pop()
                for nb_a in adj.get(cur_a, ()):
                    if nb_a in unreach and nb_a not in comp_a:
                        comp_a.add(nb_a)
                        q_a.append(nb_a)
            others = comp_a - {a}
            if not (others & non_attrs) or not (others & important_set):
                return False
        elif not disc_non_attr.get(a, False) or not disc_imp.get(a, False):
            return False
    return True


def audit_attribute_node_hygiene(
    alloc_nodes: Iterable[str],
    adj: Mapping[str, Iterable[str]],
    raw_nodes: Mapping[str, Mapping[str, object]],
    *,
    root: str = "50986",
    attr_nodes: frozenset[str] | set[str] | None = None,
    important_nodes: frozenset[str] | set[str] | None = None,
) -> AttributeHygieneReport:
    """Audit an allocated passive set for non-travel Attribute nodes in ``O(|S| + |E_S|)``.

    Checks all three strict build-craft invariants (bit-exact identical to per-node BFS):
    1. ``dead_end_attrs``: 0 Attribute leaves (``deg <= 1``) after iterative leaf peeling.
    2. ``redundant_attrs``: 0 cycle/redundant Attribute nodes (removable without disconnecting any non-Attribute node).
    3. ``zero_notable_sub_attrs``: 0 Attribute nodes whose subtree away from ``root`` has 0 notables/keystones/sockets.
    """
    root = str(root)
    alloc_set = {str(n) for n in alloc_nodes} - {root}
    s = alloc_set | {root}
    if attr_nodes is not None:
        attr_set = alloc_set & attr_nodes
    else:
        attr_set = {n for n in alloc_set if is_attribute_node(n, raw_nodes)}
    if not attr_set:
        return AttributeHygieneReport(
            attr_nodes=(),
            dead_end_attrs=(),
            redundant_attrs=(),
            zero_notable_sub_attrs=(),
        )
    attrs = tuple(sorted(attr_set, key=_node_sort_key))

    # Build induced subgraph ONCE over `s` (never scan the 1,500-node global `adj` repeatedly!)
    sub_adj: dict[str, list[str]] = {u: [nb for nb in adj.get(u, ()) if nb in s] for u in s}

    # 1. Iterative leaf peeling in O(|S| + |E_S|) using live degree counts
    deg: dict[str, int] = {u: len(nbs) for u, nbs in sub_adj.items()}
    alive: set[str] = set(s)
    dead_ends: list[str] = []
    dead_set: set[str] = set()
    q_leaf: deque[str] = deque(n for n in attrs if deg[n] <= 1)
    while q_leaf:
        lf = q_leaf.popleft()
        if lf not in alive or deg[lf] > 1:
            continue
        alive.remove(lf)
        dead_set.add(lf)
        dead_ends.append(lf)
        for nb in sub_adj[lf]:
            if nb in alive:
                deg[nb] -= 1
                if nb in attr_set and deg[nb] <= 1:
                    q_leaf.append(nb)

    non_attrs = alloc_set - attr_set
    if important_nodes is not None:
        important_set = alloc_set & important_nodes
    else:
        important_set = {
            n
            for n in alloc_set
            if raw_nodes.get(n, {}).get("isNotable")
            or raw_nodes.get(n, {}).get("isKeystone")
            or raw_nodes.get(n, {}).get("isJewelSocket")
        }

    # 2. Single iterative Tarjan articulation-point DFS from `root` on `sub_adj` (O(|S| + |E_S|)!)
    # When `s` is connected from `root`, removing `a != root` disconnects EXACTLY the union of DFS subtrees
    # of DFS children `c` of `a` with `low[c] >= tin[a]`. Non-articulation points disconnect 0 nodes!
    tin: dict[str, int] = {}
    low: dict[str, int] = {}
    parent: dict[str, str | None] = {root: None}
    sub_has_non_attr: dict[str, bool] = {}
    sub_has_imp: dict[str, bool] = {}
    disc_non_attr: dict[str, bool] = {}
    disc_imp: dict[str, bool] = {}

    timer = 0
    tin[root] = low[root] = 0
    sub_has_non_attr[root] = False
    sub_has_imp[root] = False
    disc_non_attr[root] = False
    disc_imp[root] = False
    stack: list[tuple[str, int]] = [(root, 0)]
    while stack:
        u, idx = stack[-1]
        nbs = sub_adj[u]
        if idx < len(nbs):
            stack[-1] = (u, idx + 1)
            v = nbs[idx]
            if v == parent[u]:
                continue
            if v in tin:
                low[u] = min(low[u], tin[v])
            else:
                timer += 1
                tin[v] = low[v] = timer
                parent[v] = u
                sub_has_non_attr[v] = v in non_attrs
                sub_has_imp[v] = v in important_set
                disc_non_attr[v] = False
                disc_imp[v] = False
                stack.append((v, 0))
        else:
            stack.pop()
            p = parent[u]
            if p is not None:
                low[p] = min(low[p], low[u])
                if sub_has_non_attr[u]:
                    sub_has_non_attr[p] = True
                if sub_has_imp[u]:
                    sub_has_imp[p] = True
                if low[u] >= tin[p]:
                    if sub_has_non_attr[u]:
                        disc_non_attr[p] = True
                    if sub_has_imp[u]:
                        disc_imp[p] = True

    redundant: list[str] = []
    zero_notable_sub: list[str] = []
    if len(tin) == len(s):
        # Fast exact O(1) lookup per attribute node — ZERO per-node BFS needed!
        for a in attrs:
            if a in dead_set:
                continue
            if not disc_non_attr.get(a, False):
                redundant.append(a)
            elif not disc_imp.get(a, False):
                zero_notable_sub.append(a)
    else:
        # Degenerate disconnected `s`: check each unreachable attribute node against its OWN connected component.
        unreach = s - tin.keys()
        for a in attrs:
            if a in dead_set:
                continue
            if a not in tin:
                comp_a = {a}
                q_a = [a]
                while q_a:
                    cur_a = q_a.pop()
                    for nb_a in adj.get(cur_a, ()):
                        if nb_a in unreach and nb_a not in comp_a:
                            comp_a.add(nb_a)
                            q_a.append(nb_a)
                others = comp_a - {a}
                has_na = bool(others & non_attrs)
                has_im = bool(others & important_set)
            else:
                has_na = disc_non_attr.get(a, False)
                has_im = disc_imp.get(a, False)
            if not has_na:
                redundant.append(a)
            elif not has_im:
                zero_notable_sub.append(a)

    return AttributeHygieneReport(
        attr_nodes=attrs,
        dead_end_attrs=tuple(sorted(dead_ends, key=_node_sort_key)),
        redundant_attrs=tuple(sorted(redundant, key=_node_sort_key)),
        zero_notable_sub_attrs=tuple(sorted(zero_notable_sub, key=_node_sort_key)),
    )
