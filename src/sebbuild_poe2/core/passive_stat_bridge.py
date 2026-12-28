"""Unified passive stat-key mapping & aggregation bridge on top of ``sebbuild_poe2.core.tree_parser``.

Eliminates parallel maintenance of shared PoE2 1.0 passive stat-key mappings and downside sign-flips
across ``invoker/sim_base.py`` and ``maa_sword/sim_base.py``:
  1. Canonical per-bucket stat-key maps (attack, crit, speed, defence, cost, spirit, resistance,
     attribute, leech, flask, recoup, movement-speed penalty, boss/clear/conditional keys).
  2. Canonical signed downside projection table (``COMMON_DOWNSIDE_RULES``) shared by all builds.
  3. ``project_parsed_node_buckets`` / ``apply_common_downsides`` — project any ``ParsedNodeStats``
     into a build's stat-key namespace via lightweight ``key_renames`` + build-specific deltas.
  4. ``aggregate_passive_node_deltas`` — shared tree-wide aggregation loop with anoint deduplication,
     travel-node extraction, flag application, and optional small-node scaling (e.g. Hulking Form 1.5x).
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import tree_parser as tp

__all__ = [
    "CLASS_START_NODE",
    "COMMON_ATTR_KEYS",
    "COMMON_BOSS_KEYS",
    "COMMON_BUCKET_KEY_MAPS",
    "COMMON_CLEAR_KEYS",
    "COMMON_CONDITIONAL_KEYS",
    "COMMON_DEFENCE_KEYS",
    "COMMON_DOWNSIDE_RULES",
    "COMMON_NAMED_FLAGS",
    "COMMON_OFFENCE_KEYS",
    "COMMON_SUSTAIN_KEYS",
    "COMMON_UTILITY_KEYS",
    "aggregate_passive_node_deltas",
    "apply_common_downsides",
    "build_class_base_attrs",
    "get_projected_tree_deltas",
    "project_parsed_node_buckets",
    "project_parsed_node_flat_stats",
]

# Canonical PoE2 1.0 class starting passive node IDs (`data/tree-1.0.0.json`)
CLASS_START_NODE: dict[str, str] = {
    "Warrior": "47175",
    "Ranger": "50459",
    "Witch": "54447",
    "Mercenary": "50986",
    "Duelist": "50986",
    "Monk": "44683",
    "Huntress": "50459",
    "Sorceress": "54447",
    "Druid": "61525",
}


def build_class_base_attrs(raw_tree: Mapping[str, Any]) -> dict[str, tuple[int, int, int]]:
    """Extract canonical ``{class_name: (base_str, base_dex, base_int)}`` from ``tree-1.0.0.json``."""
    return {str(c["name"]): (int(c["base_str"]), int(c["base_dex"]), int(c["base_int"])) for c in raw_tree["classes"]}


# ---------------------------------------------------------------------------
# Canonical Shared Passive Stat-Key Tables (`core.tree_parser` bucket keys)
# ---------------------------------------------------------------------------

COMMON_OFFENCE_KEYS: dict[str, str] = {
    "inc_attack": "inc_attack",
    "inc_melee": "inc_melee",
    "inc_dagger": "inc_dagger",
    "inc_sword": "inc_sword",
    "inc_2h": "inc_2h",
    "inc_phys": "inc_phys",
    "added_phys_pct_of_life_cost": "added_phys_pct_of_life_cost",
    "inc_phys_per_10_rage": "inc_phys_per_10_rage",
    "fire_dmg_pct_per_rage": "fire_dmg_pct_per_rage",
    "inc_fire": "inc_fire",
    "inc_cold": "inc_cold",
    "inc_light": "inc_light",
    "inc_ele": "inc_ele",
    "inc_ele_attack": "inc_ele_attack",
    "inc_generic_dmg": "inc_generic_dmg",
    "inc_dmg_per_5_lowest_attr": "inc_dmg_per_5_lowest_attr",
    "inc_dmg_per_15_str": "inc_dmg_per_15_str",
    "inc_chaos": "inc_chaos",
    "inc_area": "inc_area",
    "inc_empowered": "inc_empowered",
    "inc_dmg_channelling": "inc_dmg_channelling",
    "channelling_skill_speed": "channelling_skill_speed",
    "attack_speed": "attack_speed",
    "skill_speed": "skill_speed",
    "warcry_speed": "warcry_speed",
    "warcry_extra_empower": "warcry_extra_empower",
    "warcry_empower_chance": "warcry_empower_chance",
    "warcry_min_power": "warcry_min_power",
    "crit_chance_inc": "crit_chance_inc",
    "crit_multi": "crit_multi",
    "acc_pct": "acc_pct",
    "acc_flat": "acc_flat",
    "acc_equal_to_str": "acc_equal_to_str",
    "acc_equal_to_int": "acc_equal_to_int",
    "frenzy_dmg_8s": "frenzy_dmg_8s",
    "frenzy_speed_8s": "frenzy_speed_8s",
    "dmg_per_recent_warcry": "dmg_per_recent_warcry",
    "max_rage": "max_rage",
    "rage_on_melee_hit": "rage_on_melee_hit",
    "rage_fill_chance_on_hit": "rage_fill_chance_on_hit",
    "bleed_chance": "bleed_chance",
    "bleed_faster_pct": "bleed_faster_pct",
    "inc_bleed_dur": "inc_bleed_dur",
    "aggravate_old_bleed": "aggravate_old_bleed",
    "blighted_blade_wither": "blighted_blade_wither",
    "wither_chaos_hit_taken": "wither_chaos_hit_taken",
    "wither_mag_inc": "wither_mag_inc",
    "wither_presence": "wither_presence",
    "ignite_mag_inc": "ignite_mag_inc",
    "ignite_faster_pct": "ignite_faster_pct",
    "flammability_mag_inc": "flammability_mag_inc",
    "ailment_chance_inc": "ailment_chance_inc",
    "ailment_mag_vs_marked": "ailment_mag_vs_marked",
    "dmg_per_ele_ailment": "dmg_per_ele_ailment",
    "inc_dmg_vs_maimed": "inc_dmg_vs_maimed",
    "inc_dmg_vs_immobilised": "inc_dmg_vs_immobilised",
    "inc_atk_full_life": "inc_atk_full_life",
    "inc_atk_low_life": "inc_atk_low_life",
    "inc_atk_while_moving": "inc_atk_while_moving",
    "inc_atk_while_surrounded": "inc_atk_while_surrounded",
    "inc_dmg_recent_crit_8s": "inc_dmg_recent_crit_8s",
    "inc_dmg_recent_trigger": "inc_dmg_recent_trigger",
    "inc_dmg_per_combo_consumed": "inc_dmg_per_combo_consumed",
    "combo_extra_gain_chance": "combo_extra_gain_chance",
    "inc_atk_per_glory_consumed": "inc_atk_per_glory_consumed",
    "banner_aura_mag_inc": "banner_aura_mag_inc",
    "herald_dmg_inc": "herald_dmg_inc",
    "herald_crit_chance": "herald_crit_chance",
    "marked_enemy_dmg_taken_inc": "marked_enemy_dmg_taken_inc",
    "fully_broken_armour_effect_inc": "fully_broken_armour_effect_inc",
    "broken_armour_ele_taken": "broken_armour_ele_taken",
    "max_impales_add": "max_impales_add",
    "impale_extra_extract_chance": "impale_extra_extract_chance",
    "pen_ele": "pen_ele",
    "pen_fire": "pen_fire",
    "pen_cold": "pen_cold",
    "pen_light": "pen_light",
    "ignore_enemy_res": "ignore_enemy_res",
    "onslaught_on_flask": "onslaught_on_flask",
    "lucky_hit_dmg_chance": "lucky_hit_dmg_chance",
    "ready_stance_echo_chance": "ready_stance_echo_chance",
    "skill_quality_bonus": "skill_quality_bonus",
    "stun_buildup_inc": "stun_buildup_inc",
    "immob_buildup_inc": "immob_buildup_inc",
    "intimidate_on_immobilise_dur": "intimidate_on_immobilise_dur",
    "intimidate_effect_inc": "intimidate_effect_inc",
    "extra_phys": "extra_phys",
    "extra_fire_all": "extra_fire_all",
    "extra_cold_all": "extra_cold_all",
    "extra_light_all": "extra_light_all",
    "extra_chaos": "extra_chaos",
    "extra_fire": "extra_fire",
    "extra_cold": "extra_cold",
    "extra_light": "extra_light",
    "extra_phys_fire": "extra_phys_fire",
    "extra_phys_light": "extra_phys_light",
    "extra_phys_chaos": "extra_phys_chaos",
    "gain_ele_as_fire": "gain_ele_as_fire",
    "gain_ele_as_cold": "gain_ele_as_cold",
    "gain_ele_as_lightning": "gain_ele_as_lightning",
    "gain_lightning_as_cold": "gain_lightning_as_cold",
    "gain_cold_as_lightning": "gain_cold_as_lightning",
    "gain_cold_as_fire": "gain_cold_as_fire",
    "gain_fire_as_cold": "gain_fire_as_cold",
    "gain_fire_as_lightning": "gain_fire_as_lightning",
    "gain_lightning_as_fire": "gain_lightning_as_fire",
    "flat_atk_phys_min": "flat_atk_phys_min",
    "flat_atk_phys_max": "flat_atk_phys_max",
    "flat_atk_cold_min": "flat_atk_cold_min",
    "flat_atk_cold_max": "flat_atk_cold_max",
    "flat_atk_fire_min": "flat_atk_fire_min",
    "flat_atk_fire_max": "flat_atk_fire_max",
    "flat_atk_light_min": "flat_atk_light_min",
    "flat_atk_light_max": "flat_atk_light_max",
    "flat_atk_chaos_min": "flat_atk_chaos_min",
    "flat_atk_chaos_max": "flat_atk_chaos_max",
}

COMMON_BOSS_KEYS: dict[str, str] = {
    "cm_boss": "cm_boss",
    "inc_hit_boss": "inc_hit_boss",
    "dmg_vs_rare_unique": "dmg_vs_rare_unique",
    "low_life_enemy_hit_dmg": "low_life_enemy_hit_dmg",
    "low_life_enemy_crit_dmg": "low_life_enemy_crit_dmg",
    "glory_per_s_rare_unique": "glory_per_s_rare_unique",
    "ailment_chance_vs_rare_unique": "ailment_chance_vs_rare_unique",
    "culling_vs_marked": "culling_vs_marked",
}

COMMON_CLEAR_KEYS: dict[str, str] = {
    "killed_recently_as": "killed_recently_as",
    "killed_recently_as_per_kill": "killed_recently_as_per_kill",
    "killed_recently_as_cap": "killed_recently_as_cap",
    "killed_recently_ms": "killed_recently_ms",
    "killed_recently_dmg": "killed_recently_dmg",
    "killed_recently_aoe": "killed_recently_aoe",
    "killed_recently_aoe_per_kill": "killed_recently_aoe_per_kill",
    "killed_recently_aoe_cap": "killed_recently_aoe_cap",
    "strike_splash": "strike_splash",
    "opening_blow_dmg": "opening_blow_dmg",
    "mana_on_kill": "mana_on_kill",
    "mana_on_kill_pct": "mana_on_kill_pct",
    "inc_proj": "inc_proj",
}

COMMON_CONDITIONAL_KEYS: dict[str, str] = {
    "inc_dmg_while_herald": "inc_dmg_while_herald",
    "inc_phys_while_herald_of_blood": "inc_phys_while_herald_of_blood",
    "evasion_if_hit_enemy_recently": "ev_hit_recently",
    "evasion_if_hit_recently": "ev_been_hit_rec",
    "evasion_if_not_hit_recently": "ev_not_been_hit_rec",
    "ev_hit_recently": "ev_hit_recently",
    "ev_been_hit_rec": "ev_been_hit_rec",
    "ev_not_been_hit_rec": "ev_not_been_hit_rec",
    "armour_if_melee_hit_recently": "armour_if_melee_hit_recently",
    "inc_as_while_surrounded": "inc_as_while_surrounded",
    "evasion_while_surrounded": "evasion_while_surrounded",
    "armour_while_surrounded": "armour_while_surrounded",
    "ar_ev_while_surrounded": "ar_ev_while_surrounded",
    "move_speed_while_surrounded": "move_speed_while_surrounded",
    "deflect_rating_while_surrounded": "deflect_rating_while_surrounded",
    "stun_and_ailment_threshold_surrounded": "stun_and_ailment_threshold_surrounded",
    "opening_blow_crit_multi": "opening_blow_crit_multi",
    "inc_crit_dmg_power_charge_recent": "inc_crit_dmg_power_charge_recent",
    "evasion_while_moving": "evasion_while_moving",
    "deflect_rating_while_moving": "deflect_rating_while_moving",
    "acc_while_moving": "acc_while_moving",
    "mana_regen_pct_while_moving": "mana_regen_pct_while_moving",
    "inc_life_regen_rate_while_moving": "inc_life_regen_rate_while_moving",
    "life_recoup_while_channelling_pct": "life_recoup_while_channelling_pct",
    "crit_multi_while_readied": "crit_multi_while_readied",
    "extra_phys_while_readied": "extra_phys_while_readied",
    "aoe_while_readied": "aoe_while_readied",
    "ms_penalty_red_while_readied": "ms_penalty_red_while_readied",
    "extra_fire_consumed_frenzy": "extra_fire_consumed_frenzy",
    "extra_light_consumed_frenzy": "extra_light_consumed_frenzy",
    "extra_cold_consumed_frenzy": "extra_cold_consumed_frenzy",
    "emp_extra_phys_fire": "emp_extra_phys_fire",
    "emp_extra_cold": "emp_extra_cold",
    "crit_dmg_vs_broken_armour": "crit_dmg_vs_broken_armour",
    "impale_mag_per_extracted_8s": "impale_mag_per_extracted_8s",
    "rage_on_melee_hit_frenzy_recent": "rage_on_melee_hit_frenzy_recent",
    "rage_on_life_flask": "rage_on_life_flask",
    "inc_dmg_while_leeching": "inc_dmg_while_leeching",
    "ar_ev_while_leeching": "ar_ev_while_leeching",
    "attack_speed_while_leeching": "attack_speed_while_leeching",
    "as_per_enemy_within_2m": "as_per_enemy_within_2m",
    "move_speed_if_mark_recent": "move_speed_if_mark_recent",
    "aoe_if_stunned_recently": "aoe_if_stunned_recently",
    "cannot_be_light_stunned_if_stunned_recently": "cannot_be_light_stunned_if_stunned_recently",
    "max_fire_res_if_supports": "max_fire_res_if_supports",
    "max_cold_res_if_supports": "max_cold_res_if_supports",
    "max_light_res_if_supports": "max_light_res_if_supports",
    "life_pct_if_red_supports": "life_pct_if_red_supports",
    "mana_pct_if_blue_supports": "mana_pct_if_blue_supports",
    "move_speed_if_green_supports": "move_speed_if_green_supports",
    "celestial_concoction": "celestial_concoction",
    "fortified_flask_mom_pct": "fortified_flask_mom_pct",
}

COMMON_DEFENCE_KEYS: dict[str, str] = {
    "life_flat": "life_flat",
    "life_pct": "life_pct",
    "life_per_dex": "life_per_dex",
    "armour_flat": "armour_flat",
    "armour_pct": "armour_pct",
    "armour_pct_per_rage": "armour_pct_per_rage",
    "armour_if_not_hit_recently": "armour_not_been_hit_rec",
    "armour_not_been_hit_rec": "armour_not_been_hit_rec",
    "evasion_flat": "evasion_flat",
    "evasion_pct": "evasion_pct",
    "evasion_pct_per_10_int": "evasion_pct_per_10_int",
    "evasion_pct_per_rage": "evasion_pct_per_rage",
    "body_ev_pct": "body_ev_pct",
    "es_flat": "es_flat",
    "es_pct": "es_pct",
    "helm_es_pct": "helm_es_pct",
    "spectral_ward": "spectral_ward",
    "subterfuge_mask": "subterfuge_mask",
    "life_to_es_conv_pct": "life_to_es_conv_pct",
    "ev_to_deflect": "ev_to_deflect",
    "deflect_rating_inc": "deflect_rating_inc",
    "deflect_prevent_pct": "deflect_prevent_pct",
    "deflect_crit_prevent_pct": "deflect_crit_prevent_pct",
    "reduced_crit_dmg_taken": "reduced_crit_dmg_taken",
    "enemy_hit_damage_unlucky_chance": "enemy_hit_damage_unlucky_chance",
    "armour_to_ele": "armour_to_ele",
    "armour_to_fire": "armour_to_fire",
    "armour_to_cold": "armour_to_cold",
    "armour_to_light": "armour_to_light",
    "armour_to_chaos": "armour_to_chaos",
    "phys_taken_as_fire": "phys_taken_as_fire",
    "phys_taken_as_cold": "phys_taken_as_cold",
    "phys_taken_as_light": "phys_taken_as_light",
    "phys_taken_as_chaos": "phys_taken_as_chaos",
    "phys_taken_as_random_ele_pct": "phys_taken_as_random_ele_pct",
    "ev_as_extra_armour": "ev_as_extra_armour",
    "armour_per_boots_es": "armour_per_boots_es",
    "ev_per_glove_armour": "ev_per_glove_armour",
    "heavy_armour_str_req_pct": "heavy_armour_str_req_pct",
    "es_to_stun_threshold": "es_to_stun_threshold",
    "stun_thresh_full_life": "stun_thresh_full_life",
    "warcry_debilitate": "warcry_debilitate",
    "marked_enemy_acc_red": "marked_enemy_acc_red",
    "marked_enemies_no_crit": "marked_enemies_no_crit",
    "fire_res": "fire_res",
    "cold_res": "cold_res",
    "light_res": "light_res",
    "chaos_res": "chaos_res",
    "max_fire_res": "max_fire_res",
    "max_cold_res": "max_cold_res",
    "max_light_res": "max_light_res",
    "max_chaos_res": "max_chaos_res",
}

COMMON_SUSTAIN_KEYS: dict[str, str] = {
    "mana_flat": "mana_flat",
    "mana_pct": "mana_pct",
    "mana_regen_pct": "mana_regen_pct",
    "mana_recovery_inc": "mana_recovery_inc",
    "life_regen_flat": "life_regen_flat",
    "life_regen_pct": "life_regen_pct",
    "life_regen_pct_while_surrounded": "life_regen_pct_while_surrounded",
    "inc_life_leeched": "inc_life_leeched",
    "inc_mana_leeched": "inc_mana_leeched",
    "mana_leech_speed_pct": "mana_leech_speed_pct",
    "mana_cost_eff": "mana_cost_eff",
    "mark_mana_cost_eff": "mark_mana_cost_eff",
    "cost_efficiency": "cost_efficiency",
    "attack_cost_efficiency": "attack_cost_efficiency",
    "mana_cost_converted_to_life": "mana_cost_converted_to_life",
    "spirit_res_eff": "spirit_res_eff",
    "inc_spirit": "inc_spirit",
    "herald_res_eff": "herald_res_eff",
    "life_recoup_pct": "life_recoup_pct",
    "ele_life_recoup_pct": "ele_life_recoup_pct",
    "phys_life_recoup_pct": "phys_life_recoup_pct",
    "phys_prevented_life_recoup_pct": "phys_prevented_life_recoup_pct",
    "mana_recoup_pct": "mana_recoup_pct",
    "es_recoup_pct": "es_recoup_pct",
    "deflected_recoup_life": "deflected_recoup_life",
    "recoup_speed_pct": "recoup_speed_pct",
    "faster_es_recharge_start": "faster_es_recharge_start",
    "flask_life_rec_inc": "flask_life_rec_inc",
    "flask_mana_rec_inc": "flask_mana_rec_inc",
    "flask_charges_gained_inc": "flask_charges_gained_inc",
    "flask_charges_used_red": "flask_charges_used_red",
    "flask_duration_inc": "flask_duration_inc",
    "flask_no_consume_chance": "flask_no_consume_chance",
    "mana_flask_charges_per_s": "mana_flask_charges_per_s",
    "life_flask_charges_per_s": "life_flask_charges_per_s",
    "mana_flask_charges_gained_inc": "mana_flask_charges_gained_inc",
}

COMMON_UTILITY_KEYS: dict[str, str] = {
    "move_speed": "move_speed",
    "ms_penalty_red": "ms_penalty_red",
    "ignore_armour_ms_penalty": "ignore_armour_ms_penalty",
    "inc_aoe": "inc_aoe",
    "surrounded_aoe_inc": "surrounded_aoe_inc",
    "herald_aoe_inc": "herald_aoe_inc",
    "warcry_aoe_inc": "warcry_aoe_inc",
    "cdr_inc": "cdr_inc",
    "warcry_cdr": "warcry_cdr",
    "skill_dur_inc": "skill_dur_inc",
    "buff_slower_expiry": "buff_slower_expiry",
    "armour_break_dur_inc": "armour_break_dur_inc",
    "glory_gen_inc": "glory_gen_inc",
    "glory_no_consume_chance": "glory_no_consume_chance",
    "aura_magnitude_inc": "aura_magnitude_inc",
    "banner_glory_refund_pct": "banner_glory_refund_pct",
    "charge_retain_chance_pct": "charge_retain_chance_pct",
    "charge_duration_inc": "charge_duration_inc",
    "frenzy_extra_gain_chance": "frenzy_extra_gain_chance",
    "thaumaturgical_dynamism": "thaumaturgical_dynamism",
    "extra_skill_slots": "extra_skill_slots",
    "extra_remnant_chance": "extra_remnant_chance",
    "remnant_effect_inc": "remnant_effect_inc",
    "remnant_pickup_range_inc": "remnant_pickup_range_inc",
    "max_darkness": "max_darkness",
    "shade_dur_inc": "shade_dur_inc",
    "shade_limit": "shade_limit",
}

COMMON_ATTR_KEYS: dict[str, str] = {
    "str": "str",
    "dex": "dex",
    "int": "int",
    "pct_attr": "pct_attr",
    "pct_str": "pct_str",
    "pct_dex": "pct_dex",
    "pct_int": "pct_int",
}

COMMON_BUCKET_KEY_MAPS: dict[str, dict[str, str]] = {
    "offence": COMMON_OFFENCE_KEYS,
    "boss": COMMON_BOSS_KEYS,
    "clear": COMMON_CLEAR_KEYS,
    "conditionals": COMMON_CONDITIONAL_KEYS,
    "defence": COMMON_DEFENCE_KEYS,
    "sustain": COMMON_SUSTAIN_KEYS,
    "utility": COMMON_UTILITY_KEYS,
    "attributes": COMMON_ATTR_KEYS,
}

# Canonical signed downside projection rules shared across Invoker & MAA (`ParsedNodeStats.downsides` keys).
# Target keys use the canonical `core.tree_parser` names above and are mapped through each build's `key_renames`.
COMMON_DOWNSIDE_RULES: dict[str, tuple[tuple[str, float], ...]] = {
    "life_cost_inc": (("life_cost_inc", 1.0),),
    "mana_cost_inc": (("mana_cost_inc", 1.0),),
    "minus_chaos_res": (("chaos_res", -1.0),),
    "minus_fire_res": (("fire_res", -1.0),),
    "minus_cold_res": (("cold_res", -1.0),),
    "minus_lightning_res": (("light_res", -1.0),),
    "minus_all_elemental_res": (("fire_res", -1.0), ("cold_res", -1.0), ("light_res", -1.0)),
    "reduced_attack_speed": (("attack_speed", -1.0),),
    "reduced_skill_speed": (("skill_speed", -1.0),),
    "reduced_movement_speed": (("move_speed", -1.0),),
    "ms_penalty_inc": (("ms_penalty_inc", 1.0),),
    "reduced_critical_hit_chance": (("crit_chance_inc", -1.0),),
    "reduced_damage": (("inc_generic_dmg", -1.0),),
    "reduced_armour": (("armour_pct", -1.0),),
    "reduced_evasion_rating": (("evasion_pct", -1.0),),
    "reduced_armour_and_evasion_rating": (("armour_pct", -1.0), ("evasion_pct", -1.0)),
    "reduced_armour_evasion_and_energy_shield": (
        ("armour_pct", -1.0),
        ("evasion_pct", -1.0),
        ("es_pct", -1.0),
    ),
    "reduced_maximum_life": (("life_pct", -1.0),),
    "reduced_maximum_mana": (("mana_pct", -1.0),),
    "reduced_maximum_energy_shield": (("es_pct", -1.0),),
    "reduced_accuracy_rating": (("acc_pct", -1.0),),
    "reduced_accuracy_rating_while_moving": (("acc_while_moving", -1.0),),
    "reduced_area_of_effect": (("inc_aoe", -1.0),),
    "reduced_skill_effect_duration": (("skill_dur_inc", -1.0),),
    "reduced_spirit_reservation_efficiency_of_skills": (("spirit_res_eff", -1.0),),
    "reduced_minion_res_eff": (("reduced_minion_res_eff", 1.0),),
    "totem_spirit_reservation_cost": (("totem_spirit_reservation_cost", 1.0),),
    "reduced_attributes": (("pct_attr", -1.0),),
    "deflect_dr_penalty": (("deflect_prevent_pct", -1.0),),
    "slower_life_leech_pct": (("life_leech_speed_pct", -1.0),),
    "damage_bypasses_es_pct": (("damage_bypasses_es_pct", 1.0),),
    "slower_es_recharge_start": (("slower_es_recharge_start", 1.0),),
    "reduced_energy_shield_recharge_rate": (("es_recharge_rate", -1.0),),
    "reduced_life_regeneration_rate": (("inc_life_regen_rate", -1.0),),
    "less_spirit": (("less_spirit", 1.0),),
    "reduced_spirit": (("inc_spirit", -1.0),),
    "no_spirit": (("no_spirit", 1.0),),
    "no_spirit_from_equipment": (("no_spirit_from_equipment", 1.0),),
    "less_spirit_res_eff": (("less_spirit_res_eff", 1.0),),
    "reduced_freeze_duration_on_enemies": (("freeze_dur_inc", -1.0),),
    "es_no_recharge": (("es_no_recharge", 1.0),),
    "es_recovery_restricted": (("es_recovery_restricted", 1.0),),
    "reduced_mana_recovery_rate": (("mana_recovery_inc", -1.0),),
    "reduced_life_recovery_from_flasks": (("flask_life_rec_inc", -1.0),),
    "mana_cost_doubled": (("mana_cost_doubled", 1.0),),
    "more_mana_cost_no_es": (("more_mana_cost_no_es", 1.0),),
    "str_life_halved": (("str_life_halved", 1.0),),
    "triple_weapon_attr_req": (("triple_weapon_attr_req", 1.0),),
    "never_crit": (("never_crit", 1.0),),
    "no_non_fire_dmg": (("no_non_fire_dmg", 1.0),),
    "no_damage_over_time": (("no_damage_over_time", 1.0),),
    "no_rage_effect": (("no_rage_effect", 1.0),),
    "evade_unlucky": (("evade_unlucky", 1.0),),
    "leech_only_life_recovery": (("leech_only_life_recovery", 1.0),),
    "less_life_leech_speed_pct": (("life_leech_speed_pct", -1.0),),
    "reduced_presence_area_of_effect": (("presence_aoe_inc", -1.0),),
    "reduced_proj_speed": (("proj_speed_inc", -1.0),),
    "reduced_accuracy_rating_while_surrounded": (("acc_while_surrounded", -1.0),),
    "acc_range_penalty_inc": (("acc_range_penalty_inc", 1.0),),
    "reduced_magnitude_of_chill_you_inflict": (("chill_mag_inc", -1.0),),
    "reduced_magnitude_of_shock_you_inflict": (("shock_mag_inc", -1.0),),
    "reduced_mana_regeneration_rate_while_stationary": (("mana_regen_pct_while_stationary", -1.0),),
    "reduced_sand_disk_aoe": (("sand_disk_aoe_inc", -1.0),),
    "reduced_sand_disk_travel_distance": (("sand_disk_travel_dist_inc", -1.0),),
    "mechanic_downside": (("mechanic_downside", 1.0),),
    "amulet_disabled_for_player": (("amulet_disabled_for_player", 1.0),),
    "archon_less_effect": (("archon_less_effect", 1.0),),
    "archon_rec_slower": (("archon_rec_slower", 1.0),),
    "cannot_use_charms": (("cannot_use_charms", 1.0),),
    "dodge_roll_no_avoid": (("dodge_roll_no_avoid", 1.0),),
    "dot_taken_inc_pct_conditional": (("dot_taken_inc_pct_conditional", 1.0),),
    "enemy_crit_dmg_more_pct": (("enemy_crit_dmg_more_pct", 1.0),),
    "increased_damage_taken": (("increased_damage_taken", 1.0),),
    "lose_defiler_on_phys_hit": (("lose_defiler_on_phys_hit", 1.0),),
    "self_blind_on_blind_hit": (("self_blind_on_blind_hit", 1.0),),
    "self_ignite_reflect": (("self_ignite_reflect", 1.0),),
    "short_base_bleed_dur": (("short_base_bleed_dur", 1.0),),
    "sprint_ms_halved": (("sprint_ms_halved", 1.0),),
}

COMMON_NAMED_FLAGS: dict[str, str] = {
    "Subterfuge Mask": "subterfuge_mask",
    "Spectral Ward": "spectral_ward",
    "Unwavering Stance": "unwavering_stance",
}


_EMPTY_MAPPING: Mapping[str, Any] = MappingProxyType({})
_BUCKET_KEY_MAP_ITEMS: tuple[tuple[str, dict[str, str]], ...] = tuple(COMMON_BUCKET_KEY_MAPS.items())


def apply_common_downsides(
    downsides: Mapping[str, float],
    out: MutableMapping[str, float],
    *,
    key_renames: Mapping[str, str] = (),  # type: ignore[assignment]
    rule_overrides: Mapping[str, tuple[tuple[str, float], ...]] | None = None,
    allowed_downsides: frozenset[str] | None = None,
    skip_downsides: frozenset[str] = frozenset(),
) -> None:
    """Project signed ``ParsedNodeStats.downsides`` entries into ``out`` using shared rules + build renames."""
    if not downsides:
        return
    renames = key_renames if isinstance(key_renames, Mapping) else _EMPTY_MAPPING
    overrides = rule_overrides if rule_overrides is not None else _EMPTY_MAPPING
    for dk, dv in downsides.items():
        if skip_downsides and dk in skip_downsides:
            continue
        if allowed_downsides is not None and dk not in allowed_downsides:
            continue
        rules = overrides.get(dk, COMMON_DOWNSIDE_RULES.get(dk)) if overrides else COMMON_DOWNSIDE_RULES.get(dk)
        if not rules:
            continue
        fv = float(dv)
        if renames:
            for target_k, sign in rules:
                dst = renames.get(target_k, target_k)
                out[dst] = out.get(dst, 0.0) + sign * fv
        else:
            for target_k, sign in rules:
                out[target_k] = out.get(target_k, 0.0) + sign * fv


def project_parsed_node_buckets(
    pn: tp.ParsedNodeStats,
    out: MutableMapping[str, float],
    *,
    key_renames: Mapping[str, str] | None = None,
    bucket_overrides: Mapping[str, Mapping[str, str]] | None = None,
    downside_rule_overrides: Mapping[str, tuple[tuple[str, float], ...]] | None = None,
    allowed_downsides: frozenset[str] | None = None,
    skip_downsides: frozenset[str] = frozenset(),
) -> None:
    """Project all 8 ``ParsedNodeStats`` positive buckets + signed downsides into ``out``."""
    renames = key_renames if key_renames is not None else _EMPTY_MAPPING
    b_over = bucket_overrides if bucket_overrides is not None else _EMPTY_MAPPING
    has_renames = bool(renames)
    has_over = bool(b_over)
    for bname, base_map in _BUCKET_KEY_MAP_ITEMS:
        bucket: Mapping[str, float] = getattr(pn, bname)
        if not bucket:
            continue
        over_map = b_over.get(bname) if has_over else None
        for ck, cv in bucket.items():
            if over_map is not None and ck in over_map:
                dst = over_map[ck]
            else:
                canon = base_map.get(ck)
                if canon is None:
                    continue
                dst = renames.get(canon, canon) if has_renames else canon
            if dst:
                out[dst] = out.get(dst, 0.0) + float(cv)

    if pn.downsides:
        apply_common_downsides(
            pn.downsides,
            out,
            key_renames=renames,
            rule_overrides=downside_rule_overrides,
            allowed_downsides=allowed_downsides,
            skip_downsides=skip_downsides,
        )


def _freeze_mapping(m: Mapping[str, str] | None) -> tuple[tuple[str, str], ...]:
    if not m:
        return ()
    return tuple(sorted(m.items()))


def _freeze_bucket_overrides(
    m: Mapping[str, Mapping[str, str]] | None,
) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    if not m:
        return ()
    return tuple(sorted((b, tuple(sorted(d.items()))) for b, d in m.items()))


def _freeze_downside_overrides(
    m: Mapping[str, tuple[tuple[str, float], ...]] | None,
) -> tuple[tuple[str, tuple[tuple[str, float], ...]], ...]:
    if not m:
        return ()
    return tuple(sorted(m.items()))


@functools.lru_cache(maxsize=64)
def _projected_tree_deltas_cached(
    profile: tp.BuildArchetypeProfile,
    tree_path: Path,
    key_renames_t: tuple[tuple[str, str], ...],
    bucket_overrides_t: tuple[tuple[str, tuple[tuple[str, str], ...]], ...],
    downside_overrides_t: tuple[tuple[str, tuple[tuple[str, float], ...]], ...],
    allowed_downsides: frozenset[str] | None,
    skip_downsides: frozenset[str],
) -> Mapping[str, tuple[tuple[str, float], ...]]:
    parsed_map = tp.parse_tree_nodes(profile, tree_path)
    renames = dict(key_renames_t) if key_renames_t else None
    b_over = {b: dict(items) for b, items in bucket_overrides_t} if bucket_overrides_t else None
    d_over = dict(downside_overrides_t) if downside_overrides_t else None
    flat_map: dict[str, tuple[tuple[str, float], ...]] = {}
    for nid, pn in parsed_map.items():
        tmp: dict[str, float] = {}
        project_parsed_node_buckets(
            pn,
            tmp,
            key_renames=renames,
            bucket_overrides=b_over,
            downside_rule_overrides=d_over,
            allowed_downsides=allowed_downsides,
            skip_downsides=skip_downsides,
        )
        if tmp:
            flat_map[nid] = tuple(tmp.items())
        else:
            flat_map[nid] = ()
    return MappingProxyType(flat_map)


def get_projected_tree_deltas(
    profile: tp.BuildArchetypeProfile,
    *,
    tree_path: Path = _P.TREE_JSON,
    key_renames: Mapping[str, str] | None = None,
    bucket_overrides: Mapping[str, Mapping[str, str]] | None = None,
    downside_rule_overrides: Mapping[str, tuple[tuple[str, float], ...]] | None = None,
    allowed_downsides: frozenset[str] | None = None,
    skip_downsides: frozenset[str] = frozenset(),
) -> Mapping[str, tuple[tuple[str, float], ...]]:
    """Return a cached read-only mapping of ``node_id -> tuple[(stat_key, delta), ...]`` for ``profile``."""
    return _projected_tree_deltas_cached(
        profile,
        tree_path,
        _freeze_mapping(key_renames),
        _freeze_bucket_overrides(bucket_overrides),
        _freeze_downside_overrides(downside_rule_overrides),
        allowed_downsides,
        skip_downsides,
    )


def project_parsed_node_flat_stats(
    pn: tp.ParsedNodeStats,
    out: MutableMapping[str, float],
    *,
    key_renames: Mapping[str, str] | None = None,
    multi_target_keys: Mapping[str, tuple[tuple[str, float], ...]] | None = None,
    skip_keys: frozenset[str] = frozenset(),
    downside_rule_overrides: Mapping[str, tuple[tuple[str, float], ...]] | None = None,
    allowed_downsides: frozenset[str] | None = None,
    skip_downsides: frozenset[str] = frozenset(),
) -> None:
    """Project ``pn.flat_stats`` (passthrough mode with canonical renames & shared signed downsides) into ``out``."""
    renames = key_renames or {}
    multi = multi_target_keys or {}
    for k, v in pn.flat_stats.items():
        if k in skip_keys or k.startswith("downside_"):
            continue
        fv = float(v)
        if k in multi:
            for dst, mult in multi[k]:
                out[dst] = out.get(dst, 0.0) + mult * fv
        else:
            dst = renames.get(k, k)
            out[dst] = out.get(dst, 0.0) + fv

    apply_common_downsides(
        pn.downsides,
        out,
        key_renames=renames,
        rule_overrides=downside_rule_overrides,
        allowed_downsides=allowed_downsides,
        skip_downsides=skip_downsides,
    )


def aggregate_passive_node_deltas(
    alloc_nodes: Iterable[str],
    nodes: Mapping[str, dict],
    *,
    raw_nodes: Mapping[str, dict],
    parse_node_fn: Callable[
        [str, tp.NodeKind, str, tuple[str, ...]],
        tuple[bool, bool, tuple[str, ...], tuple[tuple[str, float], ...], tuple[tuple[str, float], ...]],
    ],
    base_template: Mapping[str, float],
    anoint_node: str | None = None,
    small_node_mult: float = 1.0,
) -> tuple[dict[str, float], list[str]]:
    """Aggregate cached passive node deltas across ``alloc_nodes`` (+ optional ``anoint_node``).

    Returns ``(totals_dict, travel_node_ids)``. Small passive nodes (excluding ``anoint_node``) scale
    their ``scaled`` deltas by ``small_node_mult`` (e.g. ``1.5`` for Titan's Hulking Form).
    """
    st: dict[str, float] = dict(base_template)
    travel_nodes: list[str] = []

    anoint_nid = str(anoint_node) if anoint_node else None
    all_nids = list(dict.fromkeys(str(n) for n in alloc_nodes))
    if anoint_nid and anoint_nid not in all_nids and anoint_nid in nodes:
        all_nids.append(anoint_nid)

    nodes_get = nodes.get
    raw_get = raw_nodes.get
    classify = tp.classify_node_kind
    scale_small = abs(small_node_mult - 1.0) > 1e-9

    for nid in all_nids:
        nd = nodes_get(nid)
        if nd is None:
            nd = raw_get(nid)
            if nd is None:
                continue
        raw_stats = nd.get("stats")
        stats_t = tuple(str(r) for r in raw_stats) if raw_stats else ()
        is_travel, is_small_kind, flags, scaled, unscaled = parse_node_fn(
            nid,
            classify(nd),
            str(nd.get("name", "")),
            stats_t,
        )
        if is_travel:
            travel_nodes.append(nid)
            continue

        for fk in flags:
            st[fk] = 1.0

        if scale_small and is_small_kind and nid != anoint_nid:
            for k, v in scaled:
                st[k] = st.get(k, 0.0) + v * small_node_mult
        else:
            for k, v in scaled:
                st[k] = st.get(k, 0.0) + v

        if unscaled:
            for k, v in unscaled:
                st[k] = st.get(k, 0.0) + v

    return st, travel_nodes
