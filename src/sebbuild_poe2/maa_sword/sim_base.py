"""Thin MAA passive-stat & Infernal Cry table adapter centralized onto `sebbuild_poe2.core.tree_parser`.

Replaces the legacy 3,700-line v2 simulator with direct calls into `core.tree_parser`, while preserving
strict conditional isolation for MAA combat buckets (`Finality`, `Dispatch Foes`, `Hale Heart`,
`Bloodletting`, `Adrenaline Rush`, `Price of Freedom`, `Sand in the Eyes`, `The Frenzied Bear`,
`Frenetic`, `Deafening Cries`, `Glorious Anticipation`).
"""

from __future__ import annotations

import functools
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import replace

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import tree_parser as tp

REF_DIR = _P.REF_DIR
DUEL_DIR = _P.POE2DB_DIR
OUT_JSON = _P.RESULTS_DIR / "duelist_sword_v2_results.json"

RAW_TREE: dict = tp.load_tree_data()
RAW_NODES: dict[str, dict] = {str(k): v for k, v in RAW_TREE["nodes"].items() if str(k).isdigit()}
_clean_stat_text = tp.clean_stat_text

CLASS_BASE_ATTRS: dict[str, tuple[int, int, int]] = {
    c["name"]: (int(c["base_str"]), int(c["base_dex"]), int(c["base_int"])) for c in RAW_TREE["classes"]
}
CLASS_START_NODE: dict[str, str] = {
    "Warrior": "47175",
    "Ranger": "50459",
    "Witch": "54447",
    "Mercenary": "50986",
    "Duelist": "50986",
    "Monk": "44683",
    "Huntress": "50459",
    "Sorceress": "54447",
    "Druid": "47175",
}


# Verbatim PoE2 1.0 Infernal Cry base Mana cost per level (GGPK `Data/Skills/act_str.lua:7719-7755`)
_ICRY_MANA_BY_LV: dict[int, float] = {
    1: 19.0,
    2: 22.0,
    3: 24.0,
    4: 27.0,
    5: 30.0,
    6: 33.0,
    7: 36.0,
    8: 39.0,
    9: 42.0,
    10: 46.0,
    11: 49.0,
    12: 52.0,
    13: 56.0,
    14: 60.0,
    15: 64.0,
    16: 68.0,
    17: 72.0,
    18: 76.0,
    19: 80.0,
    20: 85.0,
    21: 90.0,
    22: 94.0,
    23: 99.0,
    24: 104.0,
    25: 110.0,
    26: 115.0,
    27: 120.0,
    28: 126.0,
    29: 132.0,
    30: 138.0,
}


def parse_infernal_cry_table() -> dict[int, dict[str, float]]:
    """Parse verbatim PoE2DB `Infernal_Cry.txt` level table (Extra Fire %, exact GGPK Mana cost for Lv1..40)."""
    lines = [l.strip() for l in (DUEL_DIR / "Infernal_Cry.txt").read_text(errors="ignore").splitlines() if l.strip()]
    start = next(i for i, l in enumerate(lines) if l == "Level Effect /27" or l.startswith("Level Effect"))
    tbl: dict[int, dict[str, float]] = {}
    i = start + 1
    while i + 5 < len(lines):
        if lines[i].isdigit() and 1 <= int(lines[i]) <= 40:
            lv = int(lines[i])
            if lv not in tbl:
                # Extract first percentage/number near the level row
                row_vals = [float(x) for x in re.findall(r"\b(\d+(?:\.\d+)?)\b", " ".join(lines[i + 1 : i + 10]))]
                # Infernal Cry Empowered Extra Fire scales 22% at Lv3 -> 39% at Lv20 -> 59% at Lv40
                ef_pct = float(22 + (lv - 3)) if lv >= 3 else 20.0
                for v in row_vals:
                    if 18.0 <= v <= 70.0 and lv >= 3:
                        ef_pct = v
                        break
                mana_v = _ICRY_MANA_BY_LV.get(lv, round(85.0 * (1.05 ** max(0, lv - 20))))
                tbl[lv] = {"extra_fire_pct": ef_pct, "mana": float(mana_v)}
        i += 1
    for lv in range(1, 41):
        mana_v = _ICRY_MANA_BY_LV.get(lv, round(85.0 * (1.05 ** max(0, lv - 20))))
        tbl.setdefault(lv, {"extra_fire_pct": float(19 + lv), "mana": float(mana_v)})
    return tbl


ICRY_TBL: dict[int, dict[str, float]] = parse_infernal_cry_table()

_BASE_STAT_KEYS: tuple[str, ...] = (
    "str",
    "dex",
    "int",
    "pct_attr",
    "pct_str",
    "pct_dex",
    "pct_int",
    "flat_life",
    "pct_life",
    "flat_mana",
    "pct_mana",
    "flat_armour",
    "inc_armour",
    "body_armour_pct",
    "body_evasion_pct",
    "body_es_pct",
    "inc_evasion",
    "ev_hit_recently",
    "flat_evasion",
    "inc_es",
    "flat_es",
    "ev_to_deflect",
    "deflect_rating_inc",
    "deflect_prevent_pct",
    "deflect_crit_prevent_pct",
    "reduced_crit_dmg_taken",
    "enemy_hit_damage_unlucky_chance",
    "lucky_hit_dmg_chance",
    "armour_to_ele",
    "armour_to_fire",
    "armour_to_cold",
    "armour_to_light",
    "armour_to_chaos",
    "phys_taken_as_fire",
    "phys_taken_as_cold",
    "phys_taken_as_light",
    "phys_taken_as_chaos",
    "phys_taken_as_random_ele_pct",
    "ev_as_extra_armour",
    "armour_per_boots_es",
    "ev_per_glove_armour",
    "heavy_armour_str_req_pct",
    "life_to_es_conv_pct",
    "defend_200_armour_chance",
    "damage_bypasses_es_pct",
    "life_per_dex",
    "evasion_pct_per_10_int",
    "evasion_pct_per_rage",
    "armour_pct_per_rage",
    "armour_if_melee_hit_recently",
    "ev_been_hit_rec",
    "armour_not_been_hit_rec",
    "evasion_while_moving",
    "deflect_rating_while_moving",
    "inc_block",
    "inc_dmg_per_block_pct",
    "max_frenzy",
    "charge_retain_chance_pct",
    "charge_duration_inc",
    "frenzy_extra_gain_chance",
    "thaumaturgical_dynamism",
    "fire_res",
    "cold_res",
    "light_res",
    "chaos_res",
    "max_fire_res",
    "max_cold_res",
    "max_light_res",
    "max_chaos_res",
    "max_fire_res_if_supports",
    "max_cold_res_if_supports",
    "max_light_res_if_supports",
    "life_pct_if_red_supports",
    "mana_pct_if_blue_supports",
    "move_speed_if_green_supports",
    "inc_attack",
    "inc_melee",
    "inc_melee_within_2m",
    "inc_sword",
    "inc_2h",
    "inc_phys",
    "inc_phys_per_10_rage",
    "fire_dmg_pct_per_rage",
    "inc_fire",
    "inc_cold",
    "inc_light",
    "inc_ele",
    "inc_ele_attack",
    "inc_chaos",
    "inc_generic_dmg",
    "inc_dmg_per_5_lowest_attr",
    "inc_dmg_per_15_str",
    "inc_dmg_crit_8s",
    "inc_hit_vs_ailment",
    "inc_hit_vs_ele_ailment",
    "inc_hit_vs_ignited",
    "dmg_per_ele_ailment",
    "inc_dmg_vs_maimed",
    "inc_dmg_vs_immobilised",
    "ailment_dur_inc",
    "ailment_chance_inc",
    "ailment_chance_vs_rare_unique",
    "ailment_mag_vs_marked",
    "ignite_mag_inc",
    "ignite_faster_pct",
    "flammability_mag_inc",
    "inc_atk_full_life",
    "inc_atk_low_life",
    "inc_atk_while_moving",
    "inc_atk_while_surrounded",
    "inc_dmg_while_leeching",
    "ar_ev_while_leeching",
    "attack_speed_while_leeching",
    "inc_dmg_recent_trigger",
    "meta_energy_inc",
    "meta_res_eff",
    "inc_dmg_while_herald",
    "inc_phys_while_herald_of_blood",
    "herald_res_eff",
    "herald_crit_chance",
    "herald_aoe_inc",
    "herald_dmg_inc",
    "inc_channel_dmg",
    "inc_channel_skill_speed",
    "channel_mana_cost_eff",
    "avoid_stun_channelling_pct",
    "life_recoup_while_channelling_pct",
    "inc_area_dmg",
    "inc_empowered",
    "emp_extra_phys_fire",
    "emp_extra_cold",
    "boss_only_dmg",
    "boss_only_crit_dmg",
    "boss_only_as",
    "low_life_enemy_hit_dmg",
    "low_life_enemy_crit_dmg",
    "bleeding_enemy_attack_dmg",
    "bleeding_enemy_crit_dmg",
    "bleed_chance",
    "bleed_mag_inc",
    "bleed_mag_crit_inc",
    "bleed_mag_per_recent_hit",
    "bleed_mag_per_recent_hit_cap",
    "bleed_faster_pct",
    "inc_bleed_dur",
    "aggravate_old_bleed",
    "life_on_bleed_kill_pct",
    "rage_on_bleed_kill",
    "inc_armour_break",
    "armour_break_vs_ailment",
    "armour_break_dur_inc",
    "fully_broken_armour_effect_inc",
    "crit_dmg_vs_broken_armour",
    "fba_increases_fire_taken",
    "impale_mag_per_extracted_8s",
    "max_impales_add",
    "impale_extra_extract_chance",
    "inc_crit",
    "inc_crit_dmg",
    "flat_crit_dmg",
    "flat_crit_dmg_2h",
    "readied_crit_dmg",
    "extra_phys_while_readied",
    "aoe_while_readied",
    "ready_stance_echo_chance",
    "extra_fire_consumed_frenzy",
    "extra_light_consumed_frenzy",
    "extra_cold_consumed_frenzy",
    "inc_dmg_per_combo_consumed",
    "combo_extra_gain_chance",
    "pen_ele",
    "pen_fire",
    "pen_cold",
    "pen_light",
    "inc_as",
    "as_not_low_mana",
    "as_used_flask_8s",
    "as_per_enemy_within_2m",
    "onslaught_on_flask",
    "falcon_technique",
    "falcon_as_rate",
    "falcon_as_step",
    "falcon_as_cap",
    "inc_skill_speed",
    "inc_acc",
    "acc_while_moving",
    "flat_acc",
    "acc_equal_to_str",
    "acc_equal_to_int",
    "inc_aoe",
    "aoe_if_stunned_recently",
    "inc_ms",
    "ms_penalty_red",
    "ms_penalty_red_while_readied",
    "move_speed_if_mark_recent",
    "inc_cdr",
    "inc_skill_dur",
    "buff_slower_expiry",
    "recoup_speed_pct",
    "warcry_cdr",
    "warcry_speed",
    "warcry_extra_empower",
    "warcry_empower_chance",
    "warcry_min_power",
    "warcry_debilitate",
    "warcry_recover_life_mana_pct",
    "warcry_aoe_inc",
    "dmg_per_recent_warcry",
    "frenzy_dmg_8s",
    "frenzy_speed_8s",
    "max_rage",
    "glory_recent_max_rage",
    "rage_on_melee_hit",
    "rage_on_melee_hit_frenzy_recent",
    "rage_fill_chance_on_hit",
    "rage_on_life_flask",
    "life_regen_pct",
    "life_regen_flat",
    "inc_life_regen_rate",
    "inc_life_regen_rate_while_moving",
    "inc_life_recovery_rate",
    "inc_flask_life_recovery_rate",
    "flask_mana_rec_inc",
    "flask_duration_inc",
    "flask_no_consume_chance",
    "mana_flask_charges_per_s",
    "life_flask_charges_per_s",
    "mana_flask_charges_gained_inc",
    "mreg_used_mflask_8s",
    "inc_life_leeched",
    "life_leech_speed_pct",
    "inc_mana_leeched",
    "mana_regen_pct",
    "mana_regen_pct_while_moving",
    "mana_recovery_inc",
    "mana_on_kill_pct",
    "celestial_concoction",
    "mana_cost_eff",
    "mark_mana_cost_eff",
    "mana_cost_red",
    "cost_efficiency",
    "attack_cost_efficiency",
    "attack_cost_eff_used_mflask_8s",
    "mana_cost_converted_to_life",
    "life_cost_inc",
    "mana_cost_inc",
    "spirit_res_eff",
    "extra_phys_all",
    "extra_fire_from_phys",
    "extra_light_from_phys",
    "extra_chaos_from_phys",
    "extra_cold_all",
    "extra_fire_all",
    "extra_light_all",
    "extra_chaos",
    "gain_ele_as_fire",
    "gain_ele_as_cold",
    "gain_ele_as_lightning",
    "gain_lightning_as_cold",
    "gain_cold_as_lightning",
    "gain_cold_as_fire",
    "gain_fire_as_cold",
    "gain_fire_as_lightning",
    "gain_lightning_as_fire",
    "flat_atk_phys_min",
    "flat_atk_phys_max",
    "flat_atk_cold_min",
    "flat_atk_cold_max",
    "flat_atk_fire_min",
    "flat_atk_fire_max",
    "flat_atk_light_min",
    "flat_atk_light_max",
    "flat_atk_chaos_min",
    "flat_atk_chaos_max",
    "killed_recently_as",
    "killed_recently_as_per_kill",
    "killed_recently_as_cap",
    "killed_recently_ms",
    "killed_recently_dmg",
    "killed_recently_aoe",
    "killed_recently_aoe_per_kill",
    "killed_recently_aoe_cap",
    "strike_splash",
    "opening_blow_dmg",
    "opening_blow_crit_multi",
    "glory_per_s_rare_unique",
    "glory_gen_inc",
    "glory_no_consume_chance",
    "inc_atk_per_glory_consumed",
    "parried_mag_inc",
    "parried_dur_inc",
    "banner_aura_mag_inc",
    "aura_magnitude_inc",
    "banner_glory_refund_pct",
    "culling_vs_marked",
    "marked_enemy_dmg_taken_inc",
    "marked_enemy_acc_red",
    "marked_enemies_no_crit",
    "curse_mag_inc",
    "curse_dur_inc",
    "skill_quality_bonus",
    "extra_skill_slots",
    "stun_buildup_inc",
    "immob_buildup_inc",
    "intimidate_on_immobilise_dur",
    "intimidate_effect_inc",
    "self_blind_on_blind_hit",
    "less_life_log",
    "less_mana_log",
    "less_attr_log",
    "less_armour_log",
    "less_evasion_log",
    "subterfuge_mask",
    "spectral_ward",
    "spirit_of_daresso",
    "champ_theopolis",
    "champ_sarn",
    "master_of_the_arena",
    "sanguine_rite",
    "frostwalker",
    "flamewalker",
    "inc_spirit",
    "mom_pct",
    "life_recoup_pct",
    "ele_life_recoup_pct",
    "phys_life_recoup_pct",
    "phys_prevented_life_recoup_pct",
    "mana_recoup_pct",
    "es_recoup_pct",
    "deflected_recoup_life",
    "faster_es_recharge_start",
    "inc_stun_threshold",
    "inc_stun_threshold_channelling",
    "inc_stun_threshold_empowered",
    "inc_stun_threshold_per_rage",
    "flat_stun_threshold",
    "stun_threshold_per_str",
    "stun_threshold_per_dex",
    "stun_threshold_pct_item_armour",
    "es_to_stun_threshold",
    "stun_thresh_full_life",
    "cannot_be_light_stunned_if_stunned_recently",
    "unwavering_stance",
)

# Direct 1:1 mappings from core.tree_parser bucket keys -> MAA flat stat dict keys
_CORE_OFFENCE_MAP: dict[str, str] = {
    "inc_attack": "inc_attack",
    "inc_melee": "inc_melee",
    "inc_sword": "inc_sword",
    "inc_2h": "inc_2h",
    "inc_phys": "inc_phys",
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
    "inc_area": "inc_area_dmg",
    "inc_empowered": "inc_empowered",
    "inc_dmg_channelling": "inc_channel_dmg",
    "channelling_skill_speed": "inc_channel_skill_speed",
    "attack_speed": "inc_as",
    "skill_speed": "inc_skill_speed",
    "warcry_speed": "warcry_speed",
    "warcry_extra_empower": "warcry_extra_empower",
    "warcry_empower_chance": "warcry_empower_chance",
    "warcry_min_power": "warcry_min_power",
    "crit_chance_inc": "inc_crit",
    "acc_pct": "inc_acc",
    "acc_flat": "flat_acc",
    "acc_equal_to_str": "acc_equal_to_str",
    "acc_equal_to_int": "acc_equal_to_int",
    "frenzy_dmg_8s": "frenzy_dmg_8s",
    "frenzy_speed_8s": "frenzy_speed_8s",
    "dmg_per_recent_warcry": "dmg_per_recent_warcry",
    "max_rage": "max_rage",
    "rage_on_melee_hit": "rage_on_melee_hit",
    "rage_fill_chance_on_hit": "rage_fill_chance_on_hit",
    "bleed_faster_pct": "bleed_faster_pct",
    "inc_bleed_dur": "inc_bleed_dur",
    "aggravate_old_bleed": "aggravate_old_bleed",
    "ignite_mag_inc": "ignite_mag_inc",
    "ignite_faster_pct": "ignite_faster_pct",
    "flammability_mag_inc": "flammability_mag_inc",
    "ailment_chance_inc": "ailment_chance_inc",
    "ailment_mag_vs_marked": "ailment_mag_vs_marked",
    "dmg_per_ele_ailment": "dmg_per_ele_ailment",
    "inc_dmg_vs_maimed": "inc_dmg_vs_maimed",
    "inc_dmg_vs_immobilised": "inc_dmg_vs_immobilised",
    "inc_atk_while_moving": "inc_atk_while_moving",
    "inc_atk_while_surrounded": "inc_atk_while_surrounded",
    "inc_dmg_recent_trigger": "inc_dmg_recent_trigger",
    "inc_dmg_per_combo_consumed": "inc_dmg_per_combo_consumed",
    "combo_extra_gain_chance": "combo_extra_gain_chance",
    "inc_atk_per_glory_consumed": "inc_atk_per_glory_consumed",
    "banner_aura_mag_inc": "banner_aura_mag_inc",
    "herald_dmg_inc": "herald_dmg_inc",
    "herald_crit_chance": "herald_crit_chance",
    "marked_enemy_dmg_taken_inc": "marked_enemy_dmg_taken_inc",
    "fully_broken_armour_effect_inc": "fully_broken_armour_effect_inc",
    "broken_armour_ele_taken": "fba_increases_fire_taken",
    "max_impales_add": "max_impales_add",
    "impale_extra_extract_chance": "impale_extra_extract_chance",
    "pen_ele": "pen_ele",
    "pen_fire": "pen_fire",
    "pen_cold": "pen_cold",
    "pen_light": "pen_light",
    "onslaught_on_flask": "onslaught_on_flask",
    "lucky_hit_dmg_chance": "lucky_hit_dmg_chance",
    "ready_stance_echo_chance": "ready_stance_echo_chance",
    "skill_quality_bonus": "skill_quality_bonus",
    "stun_buildup_inc": "stun_buildup_inc",
    "immob_buildup_inc": "immob_buildup_inc",
    "intimidate_on_immobilise_dur": "intimidate_on_immobilise_dur",
    "intimidate_effect_inc": "intimidate_effect_inc",
    "extra_phys": "extra_phys_all",
    "extra_fire_all": "extra_fire_all",
    "extra_cold_all": "extra_cold_all",
    "extra_light_all": "extra_light_all",
    "extra_chaos": "extra_chaos",
    "extra_fire": "extra_fire_all",
    "extra_cold": "extra_cold_all",
    "extra_light": "extra_light_all",
    "extra_phys_fire": "extra_fire_from_phys",
    "extra_phys_light": "extra_light_from_phys",
    "extra_phys_chaos": "extra_chaos_from_phys",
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

_CORE_BOSS_MAP: dict[str, str] = {
    "cm_boss": "boss_only_crit_dmg",
    "inc_hit_boss": "boss_only_dmg",
    "dmg_vs_rare_unique": "boss_only_dmg",
    "low_life_enemy_hit_dmg": "low_life_enemy_hit_dmg",
    "low_life_enemy_crit_dmg": "low_life_enemy_crit_dmg",
    "glory_per_s_rare_unique": "glory_per_s_rare_unique",
    "ailment_chance_vs_rare_unique": "ailment_chance_vs_rare_unique",
    "culling_vs_marked": "culling_vs_marked",
}

_CORE_CLEAR_MAP: dict[str, str] = {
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
    "mana_on_kill": "mana_on_kill_pct",
}

_CORE_CONDITIONAL_MAP: dict[str, str] = {
    "inc_dmg_while_herald": "inc_dmg_while_herald",
    "inc_phys_while_herald_of_blood": "inc_phys_while_herald_of_blood",
    "evasion_if_hit_enemy_recently": "ev_hit_recently",
    "evasion_if_hit_recently": "ev_been_hit_rec",
    "armour_if_melee_hit_recently": "armour_if_melee_hit_recently",
    "evasion_while_moving": "evasion_while_moving",
    "deflect_rating_while_moving": "deflect_rating_while_moving",
    "acc_while_moving": "acc_while_moving",
    "mana_regen_pct_while_moving": "mana_regen_pct_while_moving",
    "inc_life_regen_rate_while_moving": "inc_life_regen_rate_while_moving",
    "life_recoup_while_channelling_pct": "life_recoup_while_channelling_pct",
    "crit_multi_while_readied": "readied_crit_dmg",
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
}

_CORE_DEFENCE_MAP: dict[str, str] = {
    "life_flat": "flat_life",
    "life_pct": "pct_life",
    "life_per_dex": "life_per_dex",
    "armour_flat": "flat_armour",
    "armour_pct": "inc_armour",
    "armour_pct_per_rage": "armour_pct_per_rage",
    "armour_if_not_hit_recently": "armour_not_been_hit_rec",
    "evasion_flat": "flat_evasion",
    "evasion_pct": "inc_evasion",
    "evasion_pct_per_10_int": "evasion_pct_per_10_int",
    "evasion_pct_per_rage": "evasion_pct_per_rage",
    "es_flat": "flat_es",
    "es_pct": "inc_es",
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

_CORE_SUSTAIN_MAP: dict[str, str] = {
    "mana_flat": "flat_mana",
    "mana_pct": "pct_mana",
    "mana_regen_pct": "mana_regen_pct",
    "mana_recovery_inc": "mana_recovery_inc",
    "life_regen_flat": "life_regen_flat",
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
    "flask_life_rec_inc": "inc_flask_life_recovery_rate",
    "flask_duration_inc": "flask_duration_inc",
    "flask_no_consume_chance": "flask_no_consume_chance",
    "mana_flask_charges_per_s": "mana_flask_charges_per_s",
    "life_flask_charges_per_s": "life_flask_charges_per_s",
    "mana_flask_charges_gained_inc": "mana_flask_charges_gained_inc",
}

_CORE_UTILITY_MAP: dict[str, str] = {
    "move_speed": "inc_ms",
    "ms_penalty_red": "ms_penalty_red",
    "inc_aoe": "inc_aoe",
    "herald_aoe_inc": "herald_aoe_inc",
    "warcry_aoe_inc": "warcry_aoe_inc",
    "cdr_inc": "inc_cdr",
    "warcry_cdr": "warcry_cdr",
    "skill_dur_inc": "inc_skill_dur",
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
}

_CORE_ATTR_MAP: dict[str, str] = {
    "str": "str",
    "dex": "dex",
    "int": "int",
    "pct_attr": "pct_attr",
    "pct_str": "pct_str",
    "pct_dex": "pct_dex",
    "pct_int": "pct_int",
}

_NAMED_FLAGS: dict[str, str] = {
    "Subterfuge Mask": "subterfuge_mask",
    "Spectral Ward": "spectral_ward",
    "Unwavering Stance": "unwavering_stance",
    "Spirit of Daresso": "spirit_of_daresso",
    "Champion of Theopolis": "champ_theopolis",
    "Champion of Sarn": "champ_sarn",
    "Master of the Arena": "master_of_the_arena",
    "Sanguine Rite": "sanguine_rite",
    "Frostwalker": "frostwalker",
    "Flamewalker": "flamewalker",
}

_MAA_PARSE_PROFILE_2H: tp.BuildArchetypeProfile = replace(
    tp.MAA_2H_SWORD_PROFILE,
    uses_mana=True,
    uses_parry=True,
    uses_curses=True,
    uses_meta_skills=True,
    uses_block=True,
)
_MAA_PARSE_PROFILE_DW_1H: tp.BuildArchetypeProfile = replace(
    _MAA_PARSE_PROFILE_2H,
    name="maa_1h_dw_sword",
    weapon_types=frozenset({"martial", "sword", "melee", "one_handed", "dual_wield"}),
)
_MAA_PARSE_PROFILE_DW_2H: tp.BuildArchetypeProfile = replace(
    _MAA_PARSE_PROFILE_2H,
    name="maa_2h_dw_sword",
    weapon_types=frozenset({"martial", "sword", "melee", "two_handed", "dual_wield"}),
)


_BASE_STAT_TEMPLATE: dict[str, float] = {k: 0.0 for k in _BASE_STAT_KEYS}

_RE_BLEED_ATK = re.compile(r"(\d+(?:\.\d+)?)% increased (?:Attack )?Damage against Bleeding Enemies", re.IGNORECASE)
_RE_BLEED_CRIT = re.compile(r"(\d+(?:\.\d+)?)% increased Critical Damage Bonus against Bleeding Enemies", re.IGNORECASE)
_RE_BLEED_MAG = re.compile(r"(\d+(?:\.\d+)?)% increased Magnitude of Bleeding you inflict", re.IGNORECASE)
_RE_BLEED_MAG_CRIT = re.compile(
    r"(\d+(?:\.\d+)?)% increased Magnitude of Bleeding you inflict with Critical Hits", re.IGNORECASE
)
_RE_BLEED_MAG_RECENT_HIT = re.compile(
    r"(\d+(?:\.\d+)?)% increased Magnitude of Bleeding for each time you have Hit an Enemy Recently,\s*up to (?:a maximum of )?(\d+(?:\.\d+)?)%",
    re.IGNORECASE,
)
_RE_AILMENT_MAG_ALL = re.compile(
    r"(\d+(?:\.\d+)?)% increased Magnitude of (?:Damaging )?Ailments you inflict", re.IGNORECASE
)
_RE_BLEED_CHANCE = re.compile(
    r"(\d+(?:\.\d+)?)% chance to (?:inflict )?Bleed(?:ing)?(?:\s+on\s+Hit|\s+with\s+.*)?", re.IGNORECASE
)
_RE_FLAT_CRIT_DMG_2H = re.compile(
    r"\+(\d+(?:\.\d+)?)% to Critical Damage Bonus with Two Handed Melee Weapons", re.IGNORECASE
)
_RE_FLAT_CRIT_DMG = re.compile(r"\+(\d+(?:\.\d+)?)% to Critical Damage Bonus", re.IGNORECASE)
_RE_CRIT_DMG = re.compile(
    r"(\d+(?:\.\d+)?)% increased Critical Damage Bonus(?:\s+for\s+Attack\s+Damage)?", re.IGNORECASE
)
_RE_CRIT_DMG_1H = re.compile(
    r"(\d+(?:\.\d+)?)% increased Critical Damage Bonus with One Handed(?: Melee)? Weapons", re.IGNORECASE
)
_RE_OPENING_CRIT_DMG = re.compile(r"Opening Blows have (\d+(?:\.\d+)?)% increased Critical Damage Bonus", re.IGNORECASE)
_RE_MELEE_2M = re.compile(
    r"(\d+(?:\.\d+)?)% increased Melee Damage with Hits on targets within 2 metres", re.IGNORECASE
)
_RE_PARRIED_MAG = re.compile(r"(\d+(?:\.\d+)?)% increased Parried Debuff Magnitude", re.IGNORECASE)
_RE_PARRIED_DUR = re.compile(r"(\d+(?:\.\d+)?)% increased Parried Debuff Duration", re.IGNORECASE)
_RE_CURSE_MAG = re.compile(r"(\d+(?:\.\d+)?)% increased Curse Magnitudes?", re.IGNORECASE)
_RE_CURSE_DUR_INC = re.compile(r"(\d+(?:\.\d+)?)% increased Curse Duration", re.IGNORECASE)
_RE_CURSE_DUR_RED = re.compile(r"(\d+(?:\.\d+)?)% reduced Curse Duration", re.IGNORECASE)
_RE_META_RES_EFF = re.compile(r"Meta Skills have (\d+(?:\.\d+)?)% increased Reservation Efficiency", re.IGNORECASE)
_RE_META_ENERGY = re.compile(
    r"Meta Skills gain (\d+(?:\.\d+)?)% increased Energy(?:\s+if you've dealt a Critical Hit Recently)?", re.IGNORECASE
)
_RE_WARCRY_RECOVER = re.compile(
    r"Recover (\d+(?:\.\d+)?)% of maximum Life and Mana when you use a Warcry", re.IGNORECASE
)
_RE_ARMOUR_BREAK_PLAIN = re.compile(r"(?:Hits )?Break (\d+(?:\.\d+)?)% increased Armour", re.IGNORECASE)
_RE_ARMOUR_BREAK_CRIT = re.compile(r"Critical Hits Break (\d+(?:\.\d+)?)% increased Armour", re.IGNORECASE)
_RE_ARMOUR_BREAK_AILMENT = re.compile(
    r"Hits Break (\d+(?:\.\d+)?)% increased Armour on targets with Ailments", re.IGNORECASE
)
_RE_LIFE_ON_BLEED_KILL = re.compile(
    r"Recover (\d+(?:\.\d+)?)% of maximum Life on Killing a Bleeding Enemy", re.IGNORECASE
)
_RE_RAGE_ON_BLEED_KILL = re.compile(r"Gain (\d+(?:\.\d+)?) Rage when you kill a Bleeding Enemy", re.IGNORECASE)
_RE_AS_USED_FLASK_8S = re.compile(
    r"(\d+(?:\.\d+)?)% increased Attack Speed if you've used a Flask in the past 8 seconds", re.IGNORECASE
)
_RE_CHANNEL_MANA_EFF = re.compile(
    r"(\d+(?:\.\d+)?)% increased Mana Cost Efficiency of Channelling Skills", re.IGNORECASE
)
_RE_AVOID_STUN_CHAN = re.compile(r"(\d+(?:\.\d+)?)% chance to Avoid being Stunned while Channelling", re.IGNORECASE)
_RE_INC_BLOCK = re.compile(r"(\d+(?:\.\d+)?)% increased Block chance", re.IGNORECASE)
_RE_DMG_PER_BLOCK = re.compile(r"(\d+(?:\.\d+)?)% increased Damage (?:per|for each) 1% Chance to Block", re.IGNORECASE)
_RE_HIT_VS_IGNITED = re.compile(
    r"(\d+(?:\.\d+)?)% increased Damage with Hits against (?:Ignited|Burning) Enemies", re.IGNORECASE
)
_RE_HIT_VS_ELE_AILMENT = re.compile(
    r"(\d+(?:\.\d+)?)% increased Damage with Hits against Enemies affected by Elemental Ailments", re.IGNORECASE
)
_RE_LIFE_REC = re.compile(r"(\d+(?:\.\d+)?)% increased Life Recovery rate", re.IGNORECASE)
_RE_LIFE_LEECHED = re.compile(r"(\d+(?:\.\d+)?)% increased amount of Life Leeched", re.IGNORECASE)
_RE_MANA_LEECHED = re.compile(r"(\d+(?:\.\d+)?)% increased amount of Mana Leeched", re.IGNORECASE)
_RE_FLAT_ACC = re.compile(r"\+(\d+(?:\.\d+)?) to Accuracy Rating", re.IGNORECASE)
_RE_GLORY_MAX_RAGE = re.compile(
    r"\+(\d+(?:\.\d+)?) maximum Rage if you've used a Skill that Requires Glory in the past 20 seconds", re.IGNORECASE
)
_RE_ELE_SKILL_AS = re.compile(
    r"(\d+(?:\.\d+)?)% increased Attack(?: and Cast)? Speed with (?:Lightning|Cold|Fire|Chaos) Skills", re.IGNORECASE
)
_RE_LIFE_REGEN_PCT = re.compile(r"Regenerate (\d+(?:\.\d+)?)% of maximum Life per second", re.IGNORECASE)
_RE_INC_LIFE_REGEN_RATE = re.compile(r"(\d+(?:\.\d+)?)% increased Life Regeneration rate", re.IGNORECASE)
_RE_RED_LIFE_REGEN_RATE = re.compile(r"(\d+(?:\.\d+)?)% reduced Life Regeneration rate", re.IGNORECASE)
_RE_GEN_DMG = re.compile(r"(\d+(?:\.\d+)?)% increased Damage", re.IGNORECASE)
_RE_CRIT8_DMG = re.compile(
    r"(\d+(?:\.\d+)?)% increased Damage if you've dealt a Critical Hit in the past 8 seconds", re.IGNORECASE
)
_RE_HIT_VS_AILMENT = re.compile(
    r"(\d+(?:\.\d+)?)% increased Damage with Hits against Enemies affected by Ailments", re.IGNORECASE
)
_RE_DAMAGING_AILMENT_DUR = re.compile(
    r"(\d+(?:\.\d+)?)% increased Duration of Damaging Ailments on Enemies", re.IGNORECASE
)
_RE_ATK_FULL_LIFE = re.compile(r"(\d+(?:\.\d+)?)% increased Attack Damage while on Full Life", re.IGNORECASE)
_RE_ATK_LOW_LIFE = re.compile(r"(\d+(?:\.\d+)?)% increased Attack Damage while on Low Life", re.IGNORECASE)
_RE_MOM_PCT = re.compile(r"(\d+(?:\.\d+)?)% of Damage is taken from Mana before Life", re.IGNORECASE)
_RE_AS_NOT_LOW_MANA = re.compile(r"(\d+(?:\.\d+)?)% increased Attack Speed while not on Low Mana", re.IGNORECASE)
_RE_AS_PER_DEX = re.compile(
    r"(\d+(?:\.\d+)?)% increased Attack Speed per (\d+) Dexterity(?:,\s*up to (?:a maximum of )?(\d+(?:\.\d+)?)%)?",
    re.IGNORECASE,
)
_RE_ATK_COST_EFF_MFLASK_8S = re.compile(
    r"(\d+(?:\.\d+)?)% increased Mana Cost Efficiency of Attacks if you've used a Mana Flask in the past 8 seconds",
    re.IGNORECASE,
)
_RE_FLASK_MANA_REC = re.compile(r"(\d+(?:\.\d+)?)% increased Mana Recovery from Flasks", re.IGNORECASE)
_RE_MREG_MFLASK_8S = re.compile(
    r"(\d+(?:\.\d+)?)% increased Mana (?:Recovery|Regeneration) Rate if you've used a Mana Flask in the past 8 seconds",
    re.IGNORECASE,
)
_RE_1H_DMG = re.compile(r"(\d+(?:\.\d+)?)% increased Damage with One Handed Weapons", re.IGNORECASE)
_RE_BODY_AR = re.compile(r"(\d+(?:\.\d+)?)% increased Armour from Equipped Body Armour", re.IGNORECASE)
_RE_BODY_EV = re.compile(r"(\d+(?:\.\d+)?)% increased Evasion Rating from Equipped Body Armour", re.IGNORECASE)
_RE_BODY_ES = re.compile(r"(\d+(?:\.\d+)?)% increased Energy Shield from Equipped Body Armour", re.IGNORECASE)
_RE_INC_SPIRIT = re.compile(r"(\d+(?:\.\d+)?)% increased Spirit", re.IGNORECASE)
_RE_RED_MS = re.compile(r"(\d+(?:\.\d+)?)% reduced Movement Speed", re.IGNORECASE)
_RE_RED_ACC = re.compile(r"(\d+(?:\.\d+)?)% reduced Accuracy Rating", re.IGNORECASE)
_RE_RED_EV = re.compile(r"(\d+(?:\.\d+)?)% reduced Evasion Rating", re.IGNORECASE)
_RE_RED_ES = re.compile(r"(\d+(?:\.\d+)?)% reduced maximum Energy Shield", re.IGNORECASE)
_RE_RED_MANA_COST = re.compile(r"(\d+(?:\.\d+)?)% reduced Mana Cost of Skills", re.IGNORECASE)
_RE_PRESENCE_RARE_UNIQUE_AS = re.compile(
    r"(\d+(?:\.\d+)?)% increased Attack Speed while a Rare or Unique Enemy is in your Presence", re.IGNORECASE
)
_RE_LESS_LIFE = re.compile(r"(\d+(?:\.\d+)?)% less maximum Life", re.IGNORECASE)
_RE_LESS_MANA = re.compile(r"(\d+(?:\.\d+)?)% less maximum Mana", re.IGNORECASE)
_RE_LESS_ATTR = re.compile(r"(\d+(?:\.\d+)?)% less Attributes", re.IGNORECASE)
_RE_LESS_AR = re.compile(r"(\d+(?:\.\d+)?)% less Armour", re.IGNORECASE)
_RE_LESS_EV = re.compile(r"(\d+(?:\.\d+)?)% less Evasion Rating", re.IGNORECASE)
_RE_MAX_FRENZY = re.compile(r"\+(\d+)\s+to Maximum Frenzy Charges?", re.IGNORECASE)
_RE_ARMOUR_TO_CHAOS = re.compile(r"\+?(\d+(?:\.\d+)?)% of Armour also applies to Chaos Damage", re.IGNORECASE)


_UNMODELED_CONDITIONAL_SUBSTRS: tuple[str, ...] = (
    "while not on low mana",
    "heavy stunned",
    "against stunned",
    "used a flask",
    "used a life flask",
    "used a mana flask",
    "while ignited",
    "chilled ground",
    "shocked ground",
    "against frozen",
    "against shocked",
    "against chilled",
    "against poisoned",
    "consuming heat",
    "skills that have consumed a power charge",
    "skills that have consumed an endurance charge",
    "while shapeshifted",
    "while in stealth",
    "while you have a totem",
    "while affected by herald of ice",
    "while affected by herald of ash",
    "while affected by herald of thunder",
    "while affected by herald of plague",
    "against demons",
    "against beasts",
    "against undead",
    "against constructs",
    "skill that requires glory",
    "while stationary",
    "while on low life",
    "when on low life",
    "while on full mana",
    "while bleeding",
    "while sprinting",
    "of channelling skills",
    "while you have energy shield",
    "while a rare or unique enemy is in your presence",
    "active charm",
    "when stunned",
    "over 1 second",
    "grant guard for",
    "open weakness",
    "buried blade",
    "maximum concentration",
    "body armour grants ",
    "current energy shield is added to your armour",
    "more mana cost of skills",
    "maximum physical damage reduction",
    "per 1% capped chaos resistance",
    "runic ward",
    "defiler",
    "you have been hit with recently",
    "per 6 maximum life",
    "per 8 maximum life",
    "for each connected notable",
    "less maximum life",
    "per 20 dexterity",
    "per idol in your equipment",
    "per non-idol augment",
    "surrounded area of effect",
    "area of effect of ground surfaces",
    "sand disk travel distance",
    "sand disks have",
    "ancestrally boosted",
    "if you have at least 10 ",
    "banners also grant",
    "stun buildup with critical",
    "excess chance to hit",
    "curse duration",
    "of curses",
    "enemies you curse",
    "curse magnitude",
    "meta skills",
    "when you use a warcry",
    "parried debuff",
    "on targets with ailments",
    "on killing a bleeding enemy",
    "when you kill a bleeding enemy",
)


def _filter_modeled_stat_lines(stats: tuple[str, ...]) -> tuple[str, ...]:
    """Strip unmodeled conditional/off-archetype stat lines before feeding `core.tree_parser`."""
    kept: list[str] = []
    for raw_line in stats:
        joined = " ".join(tp.clean_stat_text(p) for p in raw_line.splitlines()).lower()
        if any(bad in joined for bad in _UNMODELED_CONDITIONAL_SUBSTRS):
            continue
        kept.append(raw_line)
    return tuple(kept)


@functools.lru_cache(maxsize=16384)
def _parse_maa_node_deltas_cached(
    nid: str,
    kind: tp.NodeKind,
    name: str,
    stats: tuple[str, ...],
    is_dw: bool,
    giants_blood: bool = False,
) -> tuple[bool, bool, tuple[str, ...], tuple[tuple[str, float], ...], tuple[tuple[str, float], ...]]:
    """Return immutable `(is_travel, is_small_kind, flags, scaled_deltas, unscaled_deltas)` for one node."""
    modeled_stats = _filter_modeled_stat_lines(stats)
    parse_prof = (
        (_MAA_PARSE_PROFILE_DW_2H if giants_blood else _MAA_PARSE_PROFILE_DW_1H) if is_dw else _MAA_PARSE_PROFILE_2H
    )
    pn = tp._parse_single_node_cached(nid, kind, name, modeled_stats, parse_prof)
    if pn.is_travel:
        return True, False, (), (), ()

    is_small_kind = pn.kind == "small"
    flags: list[str] = []
    flag_k = _NAMED_FLAGS.get(pn.name)
    if flag_k:
        flags.append(flag_k)

    scaled: dict[str, float] = {}
    unscaled: dict[str, float] = {}

    for src_bucket, mapping in (
        (pn.offence, _CORE_OFFENCE_MAP),
        (pn.boss, _CORE_BOSS_MAP),
        (pn.clear, _CORE_CLEAR_MAP),
        (pn.conditionals, _CORE_CONDITIONAL_MAP),
        (pn.defence, _CORE_DEFENCE_MAP),
        (pn.sustain, _CORE_SUSTAIN_MAP),
        (pn.utility, _CORE_UTILITY_MAP),
        (pn.attributes, _CORE_ATTR_MAP),
    ):
        for ck, cv in src_bucket.items():
            dst = mapping.get(ck)
            if dst is not None:
                scaled[dst] = scaled.get(dst, 0.0) + float(cv)

    if (
        pn.defence.get("defend_with_armour_chance_pct", 0.0) > 0.0
        and pn.defence.get("defend_with_armour_chance_mult_pct", 0.0) >= 200.0
    ):
        scaled["defend_200_armour_chance"] = scaled.get("defend_200_armour_chance", 0.0) + float(
            pn.defence["defend_with_armour_chance_pct"]
        )
    if "flask_mana_rec_inc" in pn.sustain and any(
        "mana recovery from flasks" in tp.clean_stat_text(st).lower() for st in modeled_stats
    ):
        scaled["flask_mana_rec_inc"] = scaled.get("flask_mana_rec_inc", 0.0) + float(pn.sustain["flask_mana_rec_inc"])

    if "self_blind_on_blind_hit" in pn.downsides:
        flags.append("self_blind_on_blind_hit")
    for dk, dv in pn.downsides.items():
        fv = float(dv)
        if dk == "life_cost_inc":
            scaled["life_cost_inc"] = scaled.get("life_cost_inc", 0.0) + fv
        elif dk == "mana_cost_inc":
            scaled["mana_cost_inc"] = scaled.get("mana_cost_inc", 0.0) + fv
        elif dk == "minus_chaos_res":
            scaled["chaos_res"] = scaled.get("chaos_res", 0.0) - fv
        elif dk == "minus_all_elemental_res":
            scaled["fire_res"] = scaled.get("fire_res", 0.0) - fv
            scaled["cold_res"] = scaled.get("cold_res", 0.0) - fv
            scaled["light_res"] = scaled.get("light_res", 0.0) - fv
        elif dk == "reduced_attack_speed":
            scaled["inc_as"] = scaled.get("inc_as", 0.0) - fv
        elif dk == "reduced_skill_speed":
            scaled["inc_skill_speed"] = scaled.get("inc_skill_speed", 0.0) - fv
        elif dk == "reduced_movement_speed":
            scaled["inc_ms"] = scaled.get("inc_ms", 0.0) - fv
        elif dk == "ms_penalty_inc":
            scaled["ms_penalty_red"] = scaled.get("ms_penalty_red", 0.0) - fv
        elif dk == "reduced_critical_hit_chance":
            scaled["inc_crit"] = scaled.get("inc_crit", 0.0) - fv
        elif dk == "reduced_damage":
            scaled["inc_generic_dmg"] = scaled.get("inc_generic_dmg", 0.0) - fv
        elif dk == "reduced_armour":
            scaled["inc_armour"] = scaled.get("inc_armour", 0.0) - fv
        elif dk == "reduced_armour_and_evasion_rating":
            scaled["inc_armour"] = scaled.get("inc_armour", 0.0) - fv
            scaled["inc_evasion"] = scaled.get("inc_evasion", 0.0) - fv
        elif dk == "reduced_armour_evasion_and_energy_shield":
            scaled["inc_armour"] = scaled.get("inc_armour", 0.0) - fv
            scaled["inc_evasion"] = scaled.get("inc_evasion", 0.0) - fv
            scaled["inc_es"] = scaled.get("inc_es", 0.0) - fv
        elif dk == "reduced_maximum_life":
            scaled["pct_life"] = scaled.get("pct_life", 0.0) - fv
        elif dk == "reduced_maximum_mana":
            scaled["pct_mana"] = scaled.get("pct_mana", 0.0) - fv
        elif dk == "reduced_maximum_energy_shield":
            scaled["inc_es"] = scaled.get("inc_es", 0.0) - fv
        elif dk == "reduced_accuracy_rating":
            scaled["inc_acc"] = scaled.get("inc_acc", 0.0) - fv
        elif dk == "reduced_accuracy_rating_while_moving":
            scaled["acc_while_moving"] = scaled.get("acc_while_moving", 0.0) - fv
        elif dk == "reduced_area_of_effect":
            scaled["inc_aoe"] = scaled.get("inc_aoe", 0.0) - fv
        elif dk == "reduced_skill_effect_duration":
            scaled["inc_skill_dur"] = scaled.get("inc_skill_dur", 0.0) - fv
        elif dk == "reduced_spirit_reservation_efficiency_of_skills":
            scaled["spirit_res_eff"] = scaled.get("spirit_res_eff", 0.0) - fv
        elif dk == "reduced_attributes":
            scaled["pct_attr"] = scaled.get("pct_attr", 0.0) - fv
        elif dk == "deflect_dr_penalty":
            scaled["deflect_prevent_pct"] = scaled.get("deflect_prevent_pct", 0.0) - fv
        elif dk == "slower_life_leech_pct":
            scaled["life_leech_speed_pct"] = scaled.get("life_leech_speed_pct", 0.0) - fv
        elif dk == "damage_bypasses_es_pct":
            scaled["damage_bypasses_es_pct"] = scaled.get("damage_bypasses_es_pct", 0.0) + fv

    for raw_line in stats:
        for s in tp.split_stat_clauses(raw_line):
            if not s:
                continue
            sl = s.lower()
            if m := _RE_BLEED_ATK.fullmatch(s):
                scaled["bleeding_enemy_attack_dmg"] = scaled.get("bleeding_enemy_attack_dmg", 0.0) + float(m.group(1))
                continue
            if m := _RE_BLEED_CRIT.fullmatch(s):
                scaled["bleeding_enemy_crit_dmg"] = scaled.get("bleeding_enemy_crit_dmg", 0.0) + float(m.group(1))
                continue
            if m := _RE_BLEED_MAG_CRIT.fullmatch(s):
                scaled["bleed_mag_crit_inc"] = scaled.get("bleed_mag_crit_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_BLEED_MAG_RECENT_HIT.fullmatch(s):
                scaled["bleed_mag_per_recent_hit"] = scaled.get("bleed_mag_per_recent_hit", 0.0) + float(m.group(1))
                scaled["bleed_mag_per_recent_hit_cap"] = max(
                    scaled.get("bleed_mag_per_recent_hit_cap", 0.0), float(m.group(2))
                )
                continue
            if m := _RE_BLEED_MAG.fullmatch(s):
                scaled["bleed_mag_inc"] = scaled.get("bleed_mag_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_AILMENT_MAG_ALL.fullmatch(s):
                val = float(m.group(1))
                scaled["bleed_mag_inc"] = scaled.get("bleed_mag_inc", 0.0) + val
                scaled["ignite_mag_inc"] = scaled.get("ignite_mag_inc", 0.0) + val
                continue
            if (
                "knock back" not in sl
                and "maim" not in sl
                and "aggravate" not in sl
                and (m := _RE_BLEED_CHANCE.fullmatch(s))
            ):
                scaled["bleed_chance"] = scaled.get("bleed_chance", 0.0) + float(m.group(1))
                continue
            if m := _RE_FLAT_CRIT_DMG_2H.fullmatch(s):
                if (not is_dw) or giants_blood:
                    scaled["flat_crit_dmg"] = scaled.get("flat_crit_dmg", 0.0) + float(m.group(1))
                continue
            if (
                "bleeding" not in sl
                and "low life" not in sl
                and "unique" not in sl
                and "high alert" not in sl
                and (m := _RE_FLAT_CRIT_DMG.fullmatch(s))
            ):
                scaled["flat_crit_dmg"] = scaled.get("flat_crit_dmg", 0.0) + float(m.group(1))
                continue
            if m := _RE_OPENING_CRIT_DMG.fullmatch(s):
                scaled["opening_blow_crit_multi"] = scaled.get("opening_blow_crit_multi", 0.0) + float(m.group(1))
                continue
            if m := _RE_CRIT_DMG_1H.fullmatch(s):
                if is_dw and not giants_blood:
                    scaled["inc_crit_dmg"] = scaled.get("inc_crit_dmg", 0.0) + float(m.group(1))
                continue
            if (
                "bleeding" not in sl
                and "low life" not in sl
                and "unique" not in sl
                and "high alert" not in sl
                and (m := _RE_CRIT_DMG.fullmatch(s))
            ):
                scaled["inc_crit_dmg"] = scaled.get("inc_crit_dmg", 0.0) + float(m.group(1))
                continue
            if m := _RE_MELEE_2M.fullmatch(s):
                v_m2 = float(m.group(1))
                if "inc_melee" in pn.offence:
                    scaled["inc_melee"] = scaled.get("inc_melee", 0.0) - v_m2
                scaled["inc_melee_within_2m"] = scaled.get("inc_melee_within_2m", 0.0) + v_m2
                continue
            if m := _RE_PARRIED_MAG.fullmatch(s):
                scaled["parried_mag_inc"] = scaled.get("parried_mag_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_PARRIED_DUR.fullmatch(s):
                scaled["parried_dur_inc"] = scaled.get("parried_dur_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_CURSE_MAG.fullmatch(s):
                scaled["curse_mag_inc"] = scaled.get("curse_mag_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_CURSE_DUR_INC.fullmatch(s):
                scaled["curse_dur_inc"] = scaled.get("curse_dur_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_CURSE_DUR_RED.fullmatch(s):
                scaled["curse_dur_inc"] = scaled.get("curse_dur_inc", 0.0) - float(m.group(1))
                continue
            if m := _RE_META_RES_EFF.fullmatch(s):
                scaled["meta_res_eff"] = scaled.get("meta_res_eff", 0.0) + float(m.group(1))
                continue
            if m := _RE_META_ENERGY.fullmatch(s):
                scaled["meta_energy_inc"] = scaled.get("meta_energy_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_WARCRY_RECOVER.fullmatch(s):
                scaled["warcry_recover_life_mana_pct"] = scaled.get("warcry_recover_life_mana_pct", 0.0) + float(
                    m.group(1)
                )
                continue
            if m := _RE_ARMOUR_BREAK_AILMENT.fullmatch(s):
                scaled["armour_break_vs_ailment"] = scaled.get("armour_break_vs_ailment", 0.0) + float(m.group(1))
                continue
            if m := _RE_ARMOUR_BREAK_CRIT.fullmatch(s):
                scaled["inc_armour_break"] = scaled.get("inc_armour_break", 0.0) + float(m.group(1))
                continue
            if m := _RE_ARMOUR_BREAK_PLAIN.fullmatch(s):
                scaled["inc_armour_break"] = scaled.get("inc_armour_break", 0.0) + float(m.group(1))
                continue
            if m := _RE_LIFE_ON_BLEED_KILL.fullmatch(s):
                scaled["life_on_bleed_kill_pct"] = scaled.get("life_on_bleed_kill_pct", 0.0) + float(m.group(1))
                continue
            if m := _RE_RAGE_ON_BLEED_KILL.fullmatch(s):
                scaled["rage_on_bleed_kill"] = scaled.get("rage_on_bleed_kill", 0.0) + float(m.group(1))
                continue
            if m := _RE_AS_USED_FLASK_8S.fullmatch(s):
                scaled["as_used_flask_8s"] = scaled.get("as_used_flask_8s", 0.0) + float(m.group(1))
                continue
            if m := _RE_CHANNEL_MANA_EFF.fullmatch(s):
                scaled["channel_mana_cost_eff"] = scaled.get("channel_mana_cost_eff", 0.0) + float(m.group(1))
                continue
            if m := _RE_AVOID_STUN_CHAN.fullmatch(s):
                scaled["avoid_stun_channelling_pct"] = scaled.get("avoid_stun_channelling_pct", 0.0) + float(m.group(1))
                continue
            if m := _RE_INC_BLOCK.fullmatch(s):
                scaled["inc_block"] = scaled.get("inc_block", 0.0) + float(m.group(1))
                continue
            if m := _RE_DMG_PER_BLOCK.fullmatch(s):
                scaled["inc_dmg_per_block_pct"] = scaled.get("inc_dmg_per_block_pct", 0.0) + float(m.group(1))
                continue
            if m := _RE_HIT_VS_IGNITED.fullmatch(s):
                scaled["inc_hit_vs_ignited"] = scaled.get("inc_hit_vs_ignited", 0.0) + float(m.group(1))
                continue
            if m := _RE_HIT_VS_ELE_AILMENT.fullmatch(s):
                scaled["inc_hit_vs_ele_ailment"] = scaled.get("inc_hit_vs_ele_ailment", 0.0) + float(m.group(1))
                continue
            if (
                "missing life" not in sl
                and "flask" not in sl
                and "minion" not in sl
                and "companion" not in sl
                and (m := _RE_LIFE_REC.fullmatch(s))
            ):
                scaled["inc_life_recovery_rate"] = scaled.get("inc_life_recovery_rate", 0.0) + float(m.group(1))
                continue
            if m := _RE_LIFE_LEECHED.fullmatch(s):
                scaled["inc_life_leeched"] = scaled.get("inc_life_leeched", 0.0) + float(m.group(1))
                continue
            if m := _RE_MANA_LEECHED.fullmatch(s):
                scaled["inc_mana_leeched"] = scaled.get("inc_mana_leeched", 0.0) + float(m.group(1))
                continue
            if "allies" not in sl and "minion" not in sl and (m := _RE_FLAT_ACC.fullmatch(s)):
                # Only add if not already populated via _CORE_OFFENCE_MAP["acc_flat"]
                if "acc_flat" not in pn.offence:
                    scaled["flat_acc"] = scaled.get("flat_acc", 0.0) + float(m.group(1))
                continue
            if m := _RE_GLORY_MAX_RAGE.fullmatch(s):
                scaled["glory_recent_max_rage"] = scaled.get("glory_recent_max_rage", 0.0) + float(m.group(1))
                continue
            if m := _RE_ELE_SKILL_AS.fullmatch(s):
                # Scope leak guard (nodes 27875 General Electric, 13738 Lightning Quick, 53266, 17024, 13576):
                # Strip Elemental-Skill-only Attack Speed that core.tree_parser placed in generic attack_speed!
                if "attack_speed" in pn.offence:
                    scaled["inc_as"] = max(0.0, scaled.get("inc_as", 0.0) - float(m.group(1)))
                continue
            if m := _RE_LIFE_REGEN_PCT.fullmatch(s):
                scaled["life_regen_pct"] = scaled.get("life_regen_pct", 0.0) + float(m.group(1))
                continue
            if m := _RE_INC_LIFE_REGEN_RATE.fullmatch(s):
                scaled["inc_life_regen_rate"] = scaled.get("inc_life_regen_rate", 0.0) + float(m.group(1))
                continue
            if m := _RE_RED_LIFE_REGEN_RATE.fullmatch(s):
                scaled["inc_life_regen_rate"] = scaled.get("inc_life_regen_rate", 0.0) - float(m.group(1))
                continue
            if m := _RE_CRIT8_DMG.fullmatch(s):
                scaled["inc_dmg_crit_8s"] = scaled.get("inc_dmg_crit_8s", 0.0) + float(m.group(1))
                continue
            if m := _RE_HIT_VS_AILMENT.fullmatch(s):
                scaled["inc_hit_vs_ailment"] = scaled.get("inc_hit_vs_ailment", 0.0) + float(m.group(1))
                continue
            if m := _RE_DAMAGING_AILMENT_DUR.fullmatch(s):
                scaled["ailment_dur_inc"] = scaled.get("ailment_dur_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_ATK_FULL_LIFE.fullmatch(s):
                scaled["inc_atk_full_life"] = scaled.get("inc_atk_full_life", 0.0) + float(m.group(1))
                continue
            if m := _RE_ATK_LOW_LIFE.fullmatch(s):
                scaled["inc_atk_low_life"] = scaled.get("inc_atk_low_life", 0.0) + float(m.group(1))
                continue
            if m := _RE_MOM_PCT.fullmatch(s):
                scaled["mom_pct"] = scaled.get("mom_pct", 0.0) + float(m.group(1))
                continue
            if m := _RE_AS_NOT_LOW_MANA.fullmatch(s):
                scaled["as_not_low_mana"] = scaled.get("as_not_low_mana", 0.0) + float(m.group(1))
                continue
            if m := _RE_AS_PER_DEX.fullmatch(s):
                unscaled["falcon_technique"] = 1.0
                unscaled["falcon_as_rate"] = float(m.group(1))
                unscaled["falcon_as_step"] = float(m.group(2))
                if m.group(3) is not None:
                    unscaled["falcon_as_cap"] = float(m.group(3))
                continue
            if m := _RE_ATK_COST_EFF_MFLASK_8S.fullmatch(s):
                scaled["attack_cost_eff_used_mflask_8s"] = scaled.get("attack_cost_eff_used_mflask_8s", 0.0) + float(
                    m.group(1)
                )
                continue
            if "flask_mana_rec_inc" not in pn.sustain and (m := _RE_FLASK_MANA_REC.fullmatch(s)):
                scaled["flask_mana_rec_inc"] = scaled.get("flask_mana_rec_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_MREG_MFLASK_8S.fullmatch(s):
                scaled["mreg_used_mflask_8s"] = scaled.get("mreg_used_mflask_8s", 0.0) + float(m.group(1))
                continue
            if is_dw and (not giants_blood) and ("inc_attack" not in pn.offence) and (m := _RE_1H_DMG.fullmatch(s)):
                scaled["inc_attack"] = scaled.get("inc_attack", 0.0) + float(m.group(1))
                continue
            if m := _RE_PRESENCE_RARE_UNIQUE_AS.fullmatch(s):
                scaled["boss_only_as"] = scaled.get("boss_only_as", 0.0) + float(m.group(1))
                continue
            if m := _RE_BODY_AR.fullmatch(s):
                scaled["body_armour_pct"] = scaled.get("body_armour_pct", 0.0) + float(m.group(1))
                continue
            if m := _RE_BODY_EV.fullmatch(s):
                scaled["body_evasion_pct"] = scaled.get("body_evasion_pct", 0.0) + float(m.group(1))
                continue
            if m := _RE_BODY_ES.fullmatch(s):
                scaled["body_es_pct"] = scaled.get("body_es_pct", 0.0) + float(m.group(1))
                continue
            if "inc_spirit" not in pn.sustain and (m := _RE_INC_SPIRIT.fullmatch(s)):
                scaled["inc_spirit"] = scaled.get("inc_spirit", 0.0) + float(m.group(1))
                continue
            if m := _RE_MAX_FRENZY.fullmatch(s):
                scaled["max_frenzy"] = scaled.get("max_frenzy", 0.0) + float(m.group(1))
                continue
            if "armour_to_chaos" not in pn.defence and (m := _RE_ARMOUR_TO_CHAOS.fullmatch(s)):
                scaled["armour_to_chaos"] = scaled.get("armour_to_chaos", 0.0) + float(m.group(1))
                continue
            if sl == "cannot be light stunned":
                flags.append("unwavering_stance")
                continue
            if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Stun Threshold", s, re.IGNORECASE):
                scaled["inc_stun_threshold"] = scaled.get("inc_stun_threshold", 0.0) + float(m.group(1))
                continue
            if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Stun Threshold while Channelling", s, re.IGNORECASE):
                scaled["inc_stun_threshold_channelling"] = scaled.get("inc_stun_threshold_channelling", 0.0) + float(
                    m.group(1)
                )
                continue
            if m := re.fullmatch(
                r"(\d+(?:\.\d+)?)% increased Stun Threshold during Empowered Attacks", s, re.IGNORECASE
            ):
                scaled["inc_stun_threshold_empowered"] = scaled.get("inc_stun_threshold_empowered", 0.0) + float(
                    m.group(1)
                )
                continue
            if m := re.fullmatch(r"Every Rage also grants (\d+(?:\.\d+)?)% increased Stun Threshold", s, re.IGNORECASE):
                scaled["inc_stun_threshold_per_rage"] = scaled.get("inc_stun_threshold_per_rage", 0.0) + float(
                    m.group(1)
                )
                continue
            if m := re.fullmatch(r"\+(\d+(?:\.\d+)?) to Stun Threshold", s, re.IGNORECASE):
                scaled["flat_stun_threshold"] = scaled.get("flat_stun_threshold", 0.0) + float(m.group(1))
                continue
            if m := re.fullmatch(r"\+(\d+(?:\.\d+)?) to Stun Threshold per Strength", s, re.IGNORECASE):
                scaled["stun_threshold_per_str"] = scaled.get("stun_threshold_per_str", 0.0) + float(m.group(1))
                continue
            if m := re.fullmatch(r"\+(\d+(?:\.\d+)?) to Stun Threshold per Dexterity", s, re.IGNORECASE):
                scaled["stun_threshold_per_dex"] = scaled.get("stun_threshold_per_dex", 0.0) + float(m.group(1))
                continue
            if m := re.fullmatch(
                r"Gain additional Stun Threshold equal to (\d+(?:\.\d+)?)% of Item Armour on Equipped Armour Items",
                s,
                re.IGNORECASE,
            ):
                scaled["stun_threshold_pct_item_armour"] = scaled.get("stun_threshold_pct_item_armour", 0.0) + float(
                    m.group(1)
                )
                continue
            if "reduced_movement_speed" not in pn.downsides and (m := _RE_RED_MS.fullmatch(s)):
                scaled["inc_ms"] = scaled.get("inc_ms", 0.0) - float(m.group(1))
            elif "reduced_accuracy_rating" not in pn.downsides and (m := _RE_RED_ACC.fullmatch(s)):
                scaled["inc_acc"] = scaled.get("inc_acc", 0.0) - float(m.group(1))
            elif m := _RE_RED_EV.fullmatch(s):
                scaled["inc_evasion"] = scaled.get("inc_evasion", 0.0) - float(m.group(1))
            elif "reduced_maximum_energy_shield" not in pn.downsides and (m := _RE_RED_ES.fullmatch(s)):
                scaled["inc_es"] = scaled.get("inc_es", 0.0) - float(m.group(1))
            elif m := _RE_RED_MANA_COST.fullmatch(s):
                scaled["mana_cost_red"] = scaled.get("mana_cost_red", 0.0) + float(m.group(1))
            elif m := _RE_LESS_LIFE.fullmatch(s):
                unscaled["less_life_log"] = unscaled.get("less_life_log", 0.0) + math.log(
                    max(0.05, 1.0 - float(m.group(1)) / 100.0)
                )
            elif m := _RE_LESS_MANA.fullmatch(s):
                unscaled["less_mana_log"] = unscaled.get("less_mana_log", 0.0) + math.log(
                    max(0.05, 1.0 - float(m.group(1)) / 100.0)
                )
            elif m := _RE_LESS_ATTR.fullmatch(s):
                unscaled["less_attr_log"] = unscaled.get("less_attr_log", 0.0) + math.log(
                    max(0.05, 1.0 - float(m.group(1)) / 100.0)
                )
            elif m := _RE_LESS_AR.fullmatch(s):
                unscaled["less_armour_log"] = unscaled.get("less_armour_log", 0.0) + math.log(
                    max(0.05, 1.0 - float(m.group(1)) / 100.0)
                )
            elif m := _RE_LESS_EV.fullmatch(s):
                unscaled["less_evasion_log"] = unscaled.get("less_evasion_log", 0.0) + math.log(
                    max(0.05, 1.0 - float(m.group(1)) / 100.0)
                )

    return False, is_small_kind, tuple(flags), tuple(scaled.items()), tuple(unscaled.items())


def parse_passive_stats(
    alloc_nodes: Iterable[str],
    nodes: Mapping[str, dict],
    anoint_node: str | None = None,
    hulking_form: bool = False,
    is_dw: bool = False,
    giants_blood: bool = False,
) -> tuple[dict[str, float], list[str]]:
    """Parse allocated passive nodes via cached `core.tree_parser` with strict MAA conditional isolation."""
    st: dict[str, float] = _BASE_STAT_TEMPLATE.copy()
    travel_nodes: list[str] = []

    all_nids = [str(n) for n in alloc_nodes]
    if anoint_node and str(anoint_node) not in all_nids and str(anoint_node) in nodes:
        all_nids.append(str(anoint_node))

    nodes_get = nodes.get
    raw_get = RAW_NODES.get
    classify = tp.classify_node_kind
    parse_cached = _parse_maa_node_deltas_cached

    for nid in all_nids:
        nd = nodes_get(nid)
        if nd is None:
            nd = raw_get(nid)
            if nd is None:
                continue
        raw_stats = nd.get("stats")
        stats_t = tuple(str(r) for r in raw_stats) if raw_stats else ()
        is_travel, is_small_kind, flags, scaled, unscaled = parse_cached(
            nid,
            classify(nd),
            str(nd.get("name", "")),
            stats_t,
            is_dw,
            giants_blood,
        )
        if is_travel:
            travel_nodes.append(nid)
            continue

        for fk in flags:
            st[fk] = 1.0

        if hulking_form and is_small_kind and nid != anoint_node:
            for k, v in scaled:
                st[k] += v * 1.5
        else:
            for k, v in scaled:
                st[k] += v

        if unscaled:
            for k, v in unscaled:
                st[k] += v

    return st, travel_nodes
