"""Mandatory native Blood v0.0.28 engine bridge for `sebbuild.{tree_engine,combat_sim,timeless_engine,mmkp_engine,gear_engine}`.

Compiles and caches `libsebbuild_blood.so` from `native/blood/` on SSD2 keyed by SHA-256 of all
workspace `.blood` / `blood-lint.json` sources. Native Blood is required; `load_blood_engine()`
raises `RuntimeError` if the toolchain is missing, compilation fails, or loading the shared library
fails.

Single-threaded, zero-global, and fork-safe (`multiprocessing.fork()` safe).
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock, local
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BLOOD_WORKSPACE = _REPO_ROOT / "native" / "blood"
_DEFAULT_BLOOD_HOME = Path("/media/ssd2/tony/scratch/SebBuildPOE2/blood")
_DEFAULT_BLOOD_DB = Path("/media/ssd2/tony/scratch/SebBuildPOE2/blood-db-engine")
_DEFAULT_CLANG = Path("/media/ssd2/tony/scratch/SebBuildPOE2/llvm/bin/clang")
_DEFAULT_BUILD_DIR = Path("/media/ssd2/tony/scratch/SebBuildPOE2/blood-build")

_LOAD_LOCK = Lock()
_CACHED_LIB: BloodEngine | None = None
_LOAD_ATTEMPTED = False
_LOAD_ERROR: str | None = None
_THREAD_LOCAL = local()


def get_pooled_f64_buf(n: int) -> Any:
    """Return a fork-safe, thread-local reusable `(ctypes.c_double * n)` buffer."""
    if n <= 0:
        return None
    cache: dict[int, Any] | None = getattr(_THREAD_LOCAL, "f64_bufs", None)
    if cache is None:
        cache = {}
        _THREAD_LOCAL.f64_bufs = cache
    buf = cache.get(n)
    if buf is None:
        if len(cache) >= 64:
            cache.clear()
        buf = (ctypes.c_double * n)()
        cache[n] = buf
    return buf


def _get_pooled_out_i32_buf(n: int) -> Any:
    """Return a fork-safe, thread-local reusable `(ctypes.c_int32 * n)` output scratch buffer."""
    if n <= 0:
        return None
    cache: dict[int, Any] | None = getattr(_THREAD_LOCAL, "out_i32_bufs", None)
    if cache is None:
        cache = {}
        _THREAD_LOCAL.out_i32_bufs = cache
    buf = cache.get(n)
    if buf is None:
        if len(cache) >= 64:
            cache.clear()
        buf = (ctypes.c_int32 * n)()
        cache[n] = buf
    return buf


class AilmentConfigC(ctypes.Structure):
    _fields_ = [
        ("ailment_threshold", ctypes.c_double),
        ("poise_threshold", ctypes.c_double),
        ("boss_poise_mult", ctypes.c_double),
        ("freeze_buildup_mult", ctypes.c_double),
        ("freeze_dur_mult", ctypes.c_double),
        ("chill_dur_mult", ctypes.c_double),
        ("chill_mag_mult", ctypes.c_double),
        ("shock_chance_mult", ctypes.c_double),
        ("shock_val", ctypes.c_double),
        ("ignite_chance_mult", ctypes.c_double),
        ("bleed_chance", ctypes.c_double),
        ("bleed_mag_mult", ctypes.c_double),
        ("bleed_dur_mult", ctypes.c_double),
        ("bleed_faster_mult", ctypes.c_double),
        ("frozen_cold_taken_add", ctypes.c_double),
        ("blind_chance_on_hit", ctypes.c_double),
        ("blind_effect_mult", ctypes.c_double),
        ("blind_dur", ctypes.c_double),
        ("ignite_dur", ctypes.c_double),
        ("shock_dur", ctypes.c_double),
        ("t_start", ctypes.c_double),
        ("t_end", ctypes.c_double),
        ("bleed_aggravated", ctypes.c_int32),
        ("use_unbound", ctypes.c_int32),
        ("has_ice_bite2", ctypes.c_int32),
        ("ice_bite_source_skill_id", ctypes.c_int32),
        ("track_echoing", ctypes.c_int32),
        ("track_crit_8s", ctypes.c_int32),
    ]


class AilmentEventC(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_int32),
        ("n_hits", ctypes.c_int32),
        ("flags", ctypes.c_int32),
        ("source_skill_id", ctypes.c_int32),
        ("t", ctypes.c_double),
        ("total_dmg", ctypes.c_double),
        ("cold_dmg", ctypes.c_double),
        ("fire_dmg", ctypes.c_double),
        ("light_dmg", ctypes.c_double),
        ("phys_pre_mit_dmg", ctypes.c_double),
        ("p_hit_crit", ctypes.c_double),
        ("bleed_chance_override", ctypes.c_double),
        ("ignite_dur_override", ctypes.c_double),
    ]


class AilmentReportC(ctypes.Structure):
    _fields_ = [
        ("biting_frost", ctypes.c_double),
        ("agile_rec", ctypes.c_double),
        ("crashing_wave", ctypes.c_double),
        ("vile_wounds", ctypes.c_double),
        ("echoing_frost", ctypes.c_double),
        ("echoing_thunder", ctypes.c_double),
        ("echoing_flames", ctypes.c_double),
        ("blind", ctypes.c_double),
        ("blind_on_hit", ctypes.c_double),
        ("blind_shroud", ctypes.c_double),
        ("bleed", ctypes.c_double),
        ("freeze_uptime", ctypes.c_double),
        ("chill_uptime", ctypes.c_double),
        ("chilled_ground_uptime", ctypes.c_double),
        ("shock_uptime", ctypes.c_double),
        ("ignite_uptime", ctypes.c_double),
        ("ice_bite_uptime", ctypes.c_double),
        ("flam_sum_end", ctypes.c_double),
        ("bleed_dps_end", ctypes.c_double),
        ("unb_fury_end", ctypes.c_double),
        ("ss_freezes", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
    ]


class LedgerConfigC(ctypes.Structure):
    _fields_ = [
        ("pool_max", ctypes.c_double),
        ("regen_pool_max", ctypes.c_double),
        ("start_pool", ctypes.c_double),
        ("flat_regen_s", ctypes.c_double),
        ("pct_regen_per_s", ctypes.c_double),
        ("regen_rate_mult", ctypes.c_double),
        ("recovery_rate_mult", ctypes.c_double),
        ("has_regen_eff_mult", ctypes.c_int32),
        ("monster_level", ctypes.c_int32),
        ("regen_eff_mult", ctypes.c_double),
        ("non_regen_recovery_s", ctypes.c_double),
        ("drain_s", ctypes.c_double),
        ("flask_rate_s", ctypes.c_double),
        ("leech_pct", ctypes.c_double),
        ("leech_amount_mult", ctypes.c_double),
        ("leech_rate_mult", ctypes.c_double),
        ("instant_leech_frac", ctypes.c_double),
        ("recoup_duration_s", ctypes.c_double),
        ("vaal_pact", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
    ]


class LedgerEventC(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.c_int32),
        ("has_leech_pct_override", ctypes.c_int32),
        ("t", ctypes.c_double),
        ("a", ctypes.c_double),
        ("b", ctypes.c_double),
        ("c", ctypes.c_double),
        ("d", ctypes.c_double),
    ]


class LedgerReportC(ctypes.Structure):
    _fields_ = [
        ("min_pool", ctypes.c_double),
        ("end_pool", ctypes.c_double),
        ("total_spent", ctypes.c_double),
        ("total_drain_deficit", ctypes.c_double),
        ("total_regen_effective", ctypes.c_double),
        ("total_leech_effective", ctypes.c_double),
        ("total_instant_leech", ctypes.c_double),
        ("total_recoup_effective", ctypes.c_double),
        ("total_on_hit_effective", ctypes.c_double),
        ("total_flask_effective", ctypes.c_double),
        ("energy_residual", ctypes.c_double),
        ("oom_events", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
    ]


class AilQueryC(ctypes.Structure):
    _fields_ = [
        ("shock_prob", ctypes.c_double),
        ("ignite_prob", ctypes.c_double),
        ("bleed_prob", ctypes.c_double),
        ("bleed_dps", ctypes.c_double),
        ("freeze_until_t", ctypes.c_double),
        ("chill_until_t", ctypes.c_double),
        ("ice_bite_until_t", ctypes.c_double),
        ("freeze_count", ctypes.c_int32),
        ("shock_event_count", ctypes.c_int32),
        ("has_shock_events", ctypes.c_int32),
        ("has_ignite_events", ctypes.c_int32),
        ("has_bleed_events", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
    ]


class DefenseInputC(ctypes.Structure):
    _fields_ = [
        ("effective_life", ctypes.c_double),
        ("energy_shield", ctypes.c_double),
        ("armour", ctypes.c_double),
        ("armour_applies_to_ele_pct", ctypes.c_double),
        ("armour_defence_inc", ctypes.c_double),
        ("max_dr", ctypes.c_double),
        ("res", ctypes.c_double * 5),
        ("ele_pen_pct", ctypes.c_double),
        ("enemy_overwhelm", ctypes.c_double),
        ("avg_taken_mult", ctypes.c_double),
        ("conv", ctypes.c_double * 25),
        ("chaos_inoculation", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
    ]


class DefenseOutputC(ctypes.Structure):
    _fields_ = [
        ("phys_max_hit", ctypes.c_double),
        ("fire_max_hit", ctypes.c_double),
        ("cold_max_hit", ctypes.c_double),
        ("light_max_hit", ctypes.c_double),
        ("ele_max_hit", ctypes.c_double),
        ("chaos_max_hit", ctypes.c_double),
        ("phys_ehp", ctypes.c_double),
        ("ele_ehp", ctypes.c_double),
        ("chaos_ehp", ctypes.c_double),
    ]


class Pob2EhpInputC(ctypes.Structure):
    _fields_ = [
        ("conv", ctypes.c_double * 25),
        ("non_fire_taken_as_fire_pct", ctypes.c_double),
        ("evade_chance", ctypes.c_double),
        ("ev_cap_pct", ctypes.c_double),
        ("armour", ctypes.c_double),
        ("effective_armour_for_phys", ctypes.c_double),
        ("armour_applies_to_ele_pct", ctypes.c_double),
        ("armour_to_fire_pct", ctypes.c_double),
        ("net_fire_res_pct", ctypes.c_double),
        ("net_cold_res_pct", ctypes.c_double),
        ("net_light_res_pct", ctypes.c_double),
        ("net_chaos_res_pct", ctypes.c_double),
        ("flat_pdr_pct", ctypes.c_double),
        ("max_phys_dr_cap_pct", ctypes.c_double),
        ("all_dmg_taken_inc_pct", ctypes.c_double),
        ("abyssus_inc_taken_pct", ctypes.c_double),
        ("phys_dmg_taken_inc_pct", ctypes.c_double),
        ("ele_dmg_taken_inc_pct", ctypes.c_double),
        ("chaos_dmg_taken_inc_pct", ctypes.c_double),
        ("self_bleed_on_hit_chance", ctypes.c_double),
        ("enemies_extra_fire_pct", ctypes.c_double),
        ("block_chance", ctypes.c_double),
        ("block_dmg_taken_frac", ctypes.c_double),
        ("deflect_chance", ctypes.c_double),
        ("deflect_prevent_pct", ctypes.c_double),
        ("energy_shield", ctypes.c_double),
        ("effective_life", ctypes.c_double),
        ("mom_effective_life", ctypes.c_double),
        ("max_mana", ctypes.c_double),
        ("uncond_mom_frac", ctypes.c_double),
        ("es_recharge_delay_s", ctypes.c_double),
        ("hit_life_loss_prevented_frac", ctypes.c_double),
        ("runic_ward_max", ctypes.c_double),
        ("guard_amount", ctypes.c_double),
        ("recoup_speed_inc", ctypes.c_double),
        ("life_recoup_pct", ctypes.c_double),
        ("chaos_dmg_pct_current_mana_on_flask_end", ctypes.c_double),
        ("damage_bypasses_es_frac", ctypes.c_double),
        ("level", ctypes.c_int32),
        ("is_campaign", ctypes.c_int32),
        ("include_combat_mods", ctypes.c_int32),
        ("has_brass_dome", ctypes.c_int32),
        ("has_doryanis_prototype", ctypes.c_int32),
        ("chaos_inoculation", ctypes.c_int32),
        ("self_vuln_cursed", ctypes.c_int32),
        ("unlucky_scopes_mask", ctypes.c_int32),
        ("cannot_block", ctypes.c_int32),
        ("lucky_block", ctypes.c_int32),
        ("overencumbrance_on_dodge_roll", ctypes.c_int32),
        ("has_sacrifice_of_flesh", ctypes.c_int32),
        ("lead_the_crusade_boss", ctypes.c_int32),
        ("_pad_ehp", ctypes.c_int32),
    ]


class MmkpSingleResultC(ctypes.Structure):
    _fields_ = [
        ("status", ctypes.c_int32),
        ("feasible", ctypes.c_int32),
        ("value", ctypes.c_double),
        ("cost", ctypes.c_double),
    ]


class GearBaseCfgC(ctypes.Structure):
    _fields_ = [
        ("tier_code", ctypes.c_int32),
        ("is_weapon", ctypes.c_int32),
        ("is_armour", ctypes.c_int32),
        ("is_amulet", ctypes.c_int32),
        ("is_boots", ctypes.c_int32),
        ("max_t1", ctypes.c_int32),
        ("max_t2", ctypes.c_int32),
        ("max_attr_pts", ctypes.c_int32),
        ("quality", ctypes.c_int32),
        ("has_corr", ctypes.c_int32),
        ("base_phys_avg", ctypes.c_double),
        ("base_ele_avg", ctypes.c_double),
        ("base_aps", ctypes.c_double),
        ("base_crit", ctypes.c_double),
        ("crit_mult_eff", ctypes.c_double),
        ("w_pdps_eff", ctypes.c_double),
        ("w_edps_eff", ctypes.c_double),
        ("w_inc_crit_x5", ctypes.c_double),
        ("base_ar", ctypes.c_double),
        ("base_ev", ctypes.c_double),
        ("base_es", ctypes.c_double),
        ("w_flat_ar", ctypes.c_double),
        ("w_flat_ev", ctypes.c_double),
        ("w_flat_es", ctypes.c_double),
        ("pres_overhead", ctypes.c_double),
        ("corr_mult", ctypes.c_double),
        ("corr_add", ctypes.c_double),
        ("target_cap", ctypes.c_double),
    ]


class GearAffixEntryC(ctypes.Structure):
    _fields_ = [
        ("gen", ctypes.c_int32),
        ("affix_tier", ctypes.c_int32),
        ("bucket", ctypes.c_int32),
        ("is_local_dps", ctypes.c_int32),
        ("is_desecrated", ctypes.c_int32),
        ("is_essence", ctypes.c_int32),
        ("is_high_ess", ctypes.c_int32),
        ("flags", ctypes.c_int32),
        ("attr_pts", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
        ("fam_mask_lo", ctypes.c_uint64),
        ("fam_mask_hi", ctypes.c_uint64),
        ("global_score", ctypes.c_double),
        ("pts", ctypes.c_double),
        ("des_cost", ctypes.c_double),
        ("ess_cost", ctypes.c_double),
        ("flat_phys_avg", ctypes.c_double),
        ("flat_ele_avg", ctypes.c_double),
        ("inc_phys", ctypes.c_double),
        ("inc_as", ctypes.c_double),
        ("flat_crit", ctypes.c_double),
        ("crit_pct", ctypes.c_double),
        ("flat_ar", ctypes.c_double),
        ("flat_ev", ctypes.c_double),
        ("flat_es", ctypes.c_double),
        ("inc_ar", ctypes.c_double),
        ("inc_ev", ctypes.c_double),
        ("inc_es", ctypes.c_double),
        ("extra_local_score", ctypes.c_double),
    ]


class CombatSessionConfigC(ctypes.Structure):
    _fields_ = [
        ("ail_cfg", AilmentConfigC),
        ("mana_cfg", LedgerConfigC),
        ("life_cfg", LedgerConfigC),
        ("self_life_cfg", LedgerConfigC),
        ("dur_s", ctypes.c_double),
        ("base_life_flat_regen_s", ctypes.c_double),
        ("caustic_mana_life_pct", ctypes.c_double),
        ("reg_mf_rate", ctypes.c_double),
        ("self_life_degen_s", ctypes.c_double),
        ("max_life", ctypes.c_double),
        ("same_life", ctypes.c_int32),
        ("blood_magic", ctypes.c_int32),
        ("has_life_drain", ctypes.c_int32),
        ("has_sac_blood", ctypes.c_int32),
        ("has_berserk", ctypes.c_int32),
        ("_pad", ctypes.c_int32),
    ]


class CombatAilStepInC(ctypes.Structure):
    _fields_ = [
        ("t", ctypes.c_double),
        ("do_ail_hit", ctypes.c_int32),
        ("n_ail_hits", ctypes.c_int32),
        ("ail_flags", ctypes.c_int32),
        ("ail_source_skill_id", ctypes.c_int32),
        ("ail_total_dmg", ctypes.c_double),
        ("ail_cold_dmg", ctypes.c_double),
        ("ail_fire_dmg", ctypes.c_double),
        ("ail_light_dmg", ctypes.c_double),
        ("ail_phys_pre_mit_dmg", ctypes.c_double),
        ("ail_p_hit_crit", ctypes.c_double),
        ("ail_ign_dur_ov", ctypes.c_double),
        ("ail_fbm_scale", ctypes.c_double),
        ("ail_shm_scale", ctypes.c_double),
        ("do_ignite", ctypes.c_int32),
        ("do_poison", ctypes.c_int32),
        ("ign_dur", ctypes.c_double),
        ("ign_coeff", ctypes.c_double),
        ("poison_n_hits", ctypes.c_int32),
        ("poison_max_stacks", ctypes.c_int32),
        ("poison_dur", ctypes.c_double),
        ("poison_dps_1", ctypes.c_double),
    ]


class CombatSustainStepInC(ctypes.Structure):
    _fields_ = [
        ("t", ctypes.c_double),
        ("t_next", ctypes.c_double),
        ("rage", ctypes.c_double),
        ("base_kill_degen_s", ctypes.c_double),
        ("mana_spend", ctypes.c_double),
        ("life_spend", ctypes.c_double),
        ("waive_mana_shortfall", ctypes.c_int32),
        ("n_hits", ctypes.c_int32),
        ("extra_self_life_spend", ctypes.c_double),
        ("mana_on_hit_flat", ctypes.c_double),
        ("life_on_hit_flat", ctypes.c_double),
        ("mana_leech_total_hit", ctypes.c_double),
        ("mana_leech_elig", ctypes.c_double),
        ("mana_leech_pct", ctypes.c_double),
        ("do_mana_leech", ctypes.c_int32),
        ("do_life_leech", ctypes.c_int32),
        ("life_leech_total_hit", ctypes.c_double),
        ("life_leech_elig", ctypes.c_double),
        ("life_leech_pct", ctypes.c_double),
    ]


class CombatHeraldSustainInC(ctypes.Structure):
    _fields_ = [
        ("sus", CombatSustainStepInC),
        ("do_h1", ctypes.c_int32),
        ("h1_flags", ctypes.c_int32),
        ("h1_total_dmg", ctypes.c_double),
        ("h1_cold_dmg", ctypes.c_double),
        ("h1_fire_dmg", ctypes.c_double),
        ("h1_light_dmg", ctypes.c_double),
        ("h1_phys_pre_mit", ctypes.c_double),
        ("do_h2", ctypes.c_int32),
        ("h2_flags", ctypes.c_int32),
        ("h2_total_dmg", ctypes.c_double),
        ("h2_cold_dmg", ctypes.c_double),
        ("h2_fire_dmg", ctypes.c_double),
        ("h2_light_dmg", ctypes.c_double),
        ("h2_phys_pre_mit", ctypes.c_double),
        ("do_h3", ctypes.c_int32),
        ("h3_flags", ctypes.c_int32),
        ("h3_total_dmg", ctypes.c_double),
        ("h3_cold_dmg", ctypes.c_double),
        ("h3_fire_dmg", ctypes.c_double),
        ("h3_light_dmg", ctypes.c_double),
        ("h3_phys_pre_mit", ctypes.c_double),
        ("do_h4", ctypes.c_int32),
        ("h4_flags", ctypes.c_int32),
        ("h4_total_dmg", ctypes.c_double),
        ("h4_cold_dmg", ctypes.c_double),
        ("h4_fire_dmg", ctypes.c_double),
        ("h4_light_dmg", ctypes.c_double),
        ("h4_phys_pre_mit", ctypes.c_double),
        ("do_push_ign", ctypes.c_int32),
        ("_pad_hs", ctypes.c_int32),
        ("push_ign_a", ctypes.c_double),
        ("push_ign_b", ctypes.c_double),
        ("push_ign_dps", ctypes.c_double),
        ("kill_life_flat", ctypes.c_double),
        ("kill_self_life_spend", ctypes.c_double),
        ("kill_mana_flat", ctypes.c_double),
        ("mrem_kill_globe", ctypes.c_double),
    ]


class CombatQueryC(ctypes.Structure):
    _fields_ = [
        ("ail", AilQueryC),
        ("mana_cur", ctypes.c_double),
        ("life_cur", ctypes.c_double),
        ("self_life_cur", ctypes.c_double),
        ("active_ignite_dps", ctypes.c_double),
        ("active_poison_dps", ctypes.c_double),
        ("prev_freeze_count", ctypes.c_int32),
        ("has_active_poison", ctypes.c_int32),
        ("max_poison_expiry", ctypes.c_double),
    ]


class CombatFinishC(ctypes.Structure):
    _fields_ = [
        ("ail", AilmentReportC),
        ("mana", LedgerReportC),
        ("life", LedgerReportC),
        ("self_life", LedgerReportC),
        ("total_ignite_dmg", ctypes.c_double),
        ("total_poison_dmg", ctypes.c_double),
        ("max_self_life_last_q_pct", ctypes.c_double),
    ]


class HitCoreInputC(ctypes.Structure):
    _fields_ = [
        ("b_min", ctypes.c_double * 5),
        ("b_max", ctypes.c_double * 5),
        ("conv_rows", ctypes.c_double * 25),
        ("retained", ctypes.c_double * 5),
        ("gain_from_type", ctypes.c_double * 25),
        ("ga", ctypes.c_double * 5),
        ("inc_t", ctypes.c_double * 5),
        ("more_t", ctypes.c_double * 5),
        ("g_inc_tot", ctypes.c_double),
        ("global_more", ctypes.c_double),
        ("max_m_phys", ctypes.c_double),
        ("atk_time", ctypes.c_double),
        ("inc_spd", ctypes.c_double),
        ("trinity_more_per_30", ctypes.c_double),
        ("trinity_q_speed_inc", ctypes.c_double),
        ("defy_lk_w", ctypes.c_double),
        ("amb_lk_w", ctypes.c_double),
        ("lucky_crit_spell_w", ctypes.c_double),
        ("crit_dmg_mult", ctypes.c_double),
        ("eff_crit_chance", ctypes.c_double),
        ("hit_chance", ctypes.c_double),
        ("extracted_impale_phys", ctypes.c_double),
        ("eff_mon_armour", ctypes.c_double),
        ("pdr_delta", ctypes.c_double),
        ("enemy_taken_mult", ctypes.c_double),
        ("phys_t_inc", ctypes.c_double),
        ("ele_res_eff", ctypes.c_double * 3),
        ("ele_pen", ctypes.c_double * 3),
        ("ele_taken_add", ctypes.c_double * 3),
        ("pen_floor", ctypes.c_double),
        ("chaos_res_eff", ctypes.c_double),
        ("wither_hit_mult", ctypes.c_double),
        ("eff_echo_mult", ctypes.c_double),
        ("has_conv", ctypes.c_int32),
        ("has_gft", ctypes.c_int32),
        ("has_any_ga", ctypes.c_int32),
        ("allow_trinity", ctypes.c_int32),
        ("has_eshs_prowess", ctypes.c_int32),
        ("phys_hits_lucky", ctypes.c_int32),
        ("lk_idxs_mask", ctypes.c_int32),
        ("uk_idxs_mask", ctypes.c_int32),
        ("lucky_all_mode", ctypes.c_int32),
        ("is_bimodal", ctypes.c_int32),
        ("avatar_of_fire", ctypes.c_int32),
        ("no_ele_dmg", ctypes.c_int32),
        ("no_chaos_dmg", ctypes.c_int32),
        ("enemy_armour_broken", ctypes.c_int32),
        ("invert_ele_res", ctypes.c_int32),
        ("crit_ignores_ele_res", ctypes.c_int32),
        ("ele_ignore_mask", ctypes.c_int32),
        ("molten_gold", ctypes.c_int32),
        ("crit_ignore_ele_mask", ctypes.c_int32),
    ]


class HitCoreOutputC(ctypes.Structure):
    _fields_ = [
        ("pre", ctypes.c_double * 5),
        ("post", ctypes.c_double * 5),
        ("atk_time_out", ctypes.c_double),
        ("phys_lucky_out", ctypes.c_int32),
    ]


class TimelineBurstCfgC(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_uint64),
        ("flags2", ctypes.c_uint64),
        ("dur_s", ctypes.c_double),
        ("stop_t", ctypes.c_double),
        ("attack_time_s", ctypes.c_double),
        ("base_pre_phys", ctypes.c_double),
        ("base_post_phys", ctypes.c_double),
        ("base_post_cold", ctypes.c_double),
        ("base_post_fire", ctypes.c_double),
        ("base_post_light", ctypes.c_double),
        ("base_pre_chaos", ctypes.c_double),
        ("base_post_chaos", ctypes.c_double),
        ("pf_slope_pre", ctypes.c_double),
        ("pf_slope_post", ctypes.c_double),
        ("crit_chance", ctypes.c_double),
        ("crit_mult", ctypes.c_double),
        ("hit_chance", ctypes.c_double),
        ("base_taken", ctypes.c_double),
        ("phys_t_inc", ctypes.c_double),
        ("ab_c_inc", ctypes.c_double),
        ("ab_l_inc", ctypes.c_double),
        ("eff_mon_armour", ctypes.c_double),
        ("pdr_delta", ctypes.c_double),
        ("echo_div", ctypes.c_double),
        ("em_pp", ctypes.c_double),
        ("wither_hit_mult", ctypes.c_double),
        ("wither_dot_mult", ctypes.c_double),
        ("bz_eff", ctypes.c_double),
        ("att_cap", ctypes.c_double),
        ("att_step_base", ctypes.c_double),
        ("presence_uptime", ctypes.c_double),
        ("breach_rate", ctypes.c_double),
        ("purple_buff_dur_s", ctypes.c_double),
        ("sg_shock_val", ctypes.c_double),
        ("eff_shk_v", ctypes.c_double),
        ("burg_per_s", ctypes.c_double),
        ("burg_cap", ctypes.c_double),
        ("burg_reset_ch_s", ctypes.c_double),
        ("stoic_per_s", ctypes.c_double),
        ("stoic_cap", ctypes.c_double),
        ("rf_rage_cost", ctypes.c_double),
        ("rf_free_chance", ctypes.c_double),
        ("rec_crit_multi_pct", ctypes.c_double),
        ("base_cdb_mult", ctypes.c_double),
        ("dw_hits_per_swing", ctypes.c_double),
        ("boss_overlap_hits", ctypes.c_double),
        ("sa_rat", ctypes.c_double),
        ("sa_shade_dur", ctypes.c_double),
        ("shade_exp_hit_dmg", ctypes.c_double),
        ("monster_base_life", ctypes.c_double),
        ("monster_light_res", ctypes.c_double),
        ("pack_hp", ctypes.c_double),
        ("clear_cov_base", ctypes.c_double),
        ("clear_cov_poisoned", ctypes.c_double),
        ("boss_max_hp", ctypes.c_double),
        ("mana_cost", ctypes.c_double),
        ("life_cost", ctypes.c_double),
        ("es_cost", ctypes.c_double),
        ("max_es", ctypes.c_double),
        ("max_life", ctypes.c_double),
        ("max_rage", ctypes.c_double),
        ("rg_step", ctypes.c_double),
        ("eternal_rage_per_s", ctypes.c_double),
        ("rage_delay_s", ctypes.c_double),
        ("base_kill_degen_s", ctypes.c_double),
        ("moh_flat_per_hit", ctypes.c_double),
        ("loh_flat_per_hit", ctypes.c_double),
        ("eff_ll_pct", ctypes.c_double),
        ("eff_ml_pct", ctypes.c_double),
        ("self_phys_mana_scale", ctypes.c_double),
        ("self_cb_scale", ctypes.c_double),
        ("lok_amt", ctypes.c_double),
        ("mok_amt", ctypes.c_double),
        ("ci_es_regen_s", ctypes.c_double),
        ("ign_dur_ov", ctypes.c_double),
        ("ign_dur_step", ctypes.c_double),
        ("ign_fast_m", ctypes.c_double),
        ("eff_ign_mag", ctypes.c_double),
        ("more_ailment_mag", ctypes.c_double),
        ("poison_ch", ctypes.c_double),
        ("poison_res_mult", ctypes.c_double),
        ("poison_mult_const", ctypes.c_double),
        ("poison_dur_base", ctypes.c_double),
        ("poison_faster_per_rage", ctypes.c_double),
        ("more_freeze_buildup", ctypes.c_double),
        ("shock_chance_mult", ctypes.c_double),
        ("bleed_faster_mult", ctypes.c_double),
        ("open_wound_bl_add", ctypes.c_double),
        ("wc_blood_dps", ctypes.c_double),
        ("blood_ground_until", ctypes.c_double),
        ("hoch_dph", ctypes.c_double),
        ("saa_glory_per_shock", ctypes.c_double),
        ("wb_glory_req", ctypes.c_double),
        ("db_glory_req", ctypes.c_double),
        ("drb_glory_req", ctypes.c_double),
        ("monster_power", ctypes.c_double),
        ("meg_gain_scale", ctypes.c_double),
        ("meg_req", ctypes.c_double),
        ("zerphi_gain_scale", ctypes.c_double),
        ("zerphi_req", ctypes.c_double),
        ("glory_gain_amt", ctypes.c_double),
        ("max_steps", ctypes.c_int32),
        ("ail_flags", ctypes.c_int32),
        ("ail_ib_sid", ctypes.c_int32),
        ("sa_shade_limit", ctypes.c_int32),
        ("poison_max_stacks", ctypes.c_int32),
        ("base_n_hits", ctypes.c_int32),
        ("ht_bolt_count", ctypes.c_int32),
        ("_pad_ht", ctypes.c_int32),
        ("ht_total_dmg", ctypes.c_double),
        ("ht_light_dmg", ctypes.c_double),
        ("archon_cw_hit_dmg", ctypes.c_double),
        ("max_darkness", ctypes.c_double),
        ("darkness_regen_s", ctypes.c_double),
        ("ecl_dur_s", ctypes.c_double),
        ("ecl_grace_s", ctypes.c_double),
        ("ecl_base_drain_s", ctypes.c_double),
        ("dw_combo_len", ctypes.c_int32),
        ("dw_combo_hits", ctypes.c_int32 * 4),
        ("_pad_ext", ctypes.c_int32),
        ("hc_base_factor", ctypes.c_double),
        ("hc_purple_slope", ctypes.c_double),
        ("hb_rp_v", ctypes.c_double),
        ("hb_crit_avg", ctypes.c_double),
        ("hb_armour", ctypes.c_double),
        ("hb_bleed_frac", ctypes.c_double),
        ("hb_aof_fire_crit_m", ctypes.c_double),
        ("hb_aof_base_fm", ctypes.c_double),
        ("hi_total_dmg", ctypes.c_double),
        ("hi_cold_dmg", ctypes.c_double),
        ("hoa_ok_frac", ctypes.c_double),
        ("hoa_fire_res_m", ctypes.c_double),
        ("mrem_kill_globe", ctypes.c_double),
        ("saa_until", ctypes.c_double),
        ("saa_bolt_dmg", ctypes.c_double),
        ("sb_until", ctypes.c_double),
        ("sb_tick_dmg", ctypes.c_double),
        ("intimidate_sw_dmg", ctypes.c_double),
        ("smark_target_until", ctypes.c_double),
        ("ab_flat_per_ail_hit", ctypes.c_double),
        ("ab_chaos_pct", ctypes.c_double),
        ("ab_frz_pct", ctypes.c_double),
        ("ab_elec_pct", ctypes.c_double),
        ("ab_mon_poise", ctypes.c_double),
        ("ab_mult", ctypes.c_double),
        ("monster_armour", ctypes.c_double),
        ("rage_bucket_div", ctypes.c_int32),
        ("init_rage_bucket", ctypes.c_int32),
        ("grasp_exp_mult", ctypes.c_double),
    ]


class TimelineBurstStateC(ctypes.Structure):
    _fields_ = [
        ("t", ctypes.c_double),
        ("boss_spawn_t", ctypes.c_double),
        ("boss_dmg_acc", ctypes.c_double),
        ("last_pack_kill_t", ctypes.c_double),
        ("mob_hp", ctypes.c_double),
        ("mob_bl", ctypes.c_double),
        ("mob_decay", ctypes.c_double),
        ("total_direct_dmg", ctypes.c_double),
        ("total_bleed_dmg", ctypes.c_double),
        ("boss_decay", ctypes.c_double),
        ("rage", ctypes.c_double),
        ("max_rage_reached", ctypes.c_double),
        ("last_rage_t", ctypes.c_double),
        ("last_glory_t", ctypes.c_double),
        ("last_crit_t", ctypes.c_double),
        ("last_proj_hit_t", ctypes.c_double),
        ("last_melee_hit_t", ctypes.c_double),
        ("stoicism_t", ctypes.c_double),
        ("continuous_channel_s", ctypes.c_double),
        ("active_shock_val", ctypes.c_double),
        ("meta_energy", ctypes.c_double),
        ("coc_energy", ctypes.c_double),
        ("coea_energy", ctypes.c_double),
        ("glory_saa", ctypes.c_double),
        ("glory_wb", ctypes.c_double),
        ("glory_db", ctypes.c_double),
        ("glory_drb", ctypes.c_double),
        ("glory_sb", ctypes.c_double),
        ("glory_archon", ctypes.c_double),
        ("glory_meg", ctypes.c_double),
        ("glory_zerphi", ctypes.c_double),
        ("es_cost_total", ctypes.c_double),
        ("es_self_dmg_total", ctypes.c_double),
        ("es_pool_rem", ctypes.c_double),
        ("wither_mult_area", ctypes.c_double),
        ("eff_purple_area", ctypes.c_double),
        ("att_m_area", ctypes.c_double),
        ("archon_active_s", ctypes.c_double),
        ("wb_active_s", ctypes.c_double),
        ("banner_on_s", ctypes.c_double),
        ("fmark_active_s", ctypes.c_double),
        ("frenzy_uptime_s", ctypes.c_double),
        ("breach_area", ctypes.c_double),
        ("step_enemy_taken_mult", ctypes.c_double),
        ("step_pre_chaos", ctypes.c_double),
        ("step_pf_val", ctypes.c_double),
        ("step_att_m", ctypes.c_double),
        ("step_eff_purple", ctypes.c_double),
        ("steps_run", ctypes.c_int32),
        ("stop_reason", ctypes.c_int32),
        ("sa_combo_idx", ctypes.c_int32),
        ("shades_len", ctypes.c_int32),
        ("saa_prev_shock_cnt", ctypes.c_int32),
        ("last_sh_len_mag", ctypes.c_int32),
        ("dw_steps", ctypes.c_int32),
        ("combo", ctypes.c_int32),
        ("frenzy", ctypes.c_int32),
        ("es_cost_failed", ctypes.c_int32),
        ("hot_bolts", ctypes.c_int32),
        ("hot_activated", ctypes.c_int32),
        ("n_archon_torns", ctypes.c_int32),
        ("_pad_st", ctypes.c_int32),
        ("total_herald_dmg", ctypes.c_double),
        ("archon_torn_exp", ctypes.c_double * 8),
        ("darkness_cur", ctypes.c_double),
        ("eclipse_t", ctypes.c_double),
        ("glory_eclipse", ctypes.c_double),
        ("am_marked_until", ctypes.c_double),
        ("dw_combo_idx", ctypes.c_int32),
        ("eclipse_active", ctypes.c_int32),
        ("saa_bolt_next_t", ctypes.c_double),
        ("next_sb_tick_t", ctypes.c_double),
        ("smark_crit_acc", ctypes.c_double),
        ("armour_break_acc", ctypes.c_double),
        ("intimidate_sw_left", ctypes.c_int32),
        ("activated_mask", ctypes.c_uint32),
        ("event_flags", ctypes.c_uint32),
        ("_pad_st2", ctypes.c_int32),
    ]


# Compile-time ABI verification against generated `sebbuild_blood.h`.
assert ctypes.sizeof(AilmentConfigC) == 200
assert ctypes.sizeof(AilmentEventC) == 88
assert ctypes.sizeof(AilmentReportC) == 168
assert ctypes.sizeof(AilQueryC) == 80
assert ctypes.sizeof(DefenseInputC) == 320
assert ctypes.sizeof(DefenseOutputC) == 72
assert ctypes.sizeof(Pob2EhpInputC) == 552
assert ctypes.sizeof(LedgerConfigC) == 144
assert ctypes.sizeof(LedgerEventC) == 48
assert ctypes.sizeof(LedgerReportC) == 96
assert ctypes.sizeof(CombatSessionConfigC) == 704
assert ctypes.sizeof(CombatAilStepInC) == 144
assert ctypes.sizeof(CombatSustainStepInC) == 136
assert ctypes.sizeof(CombatHeraldSustainInC) == 392
assert ctypes.sizeof(CombatQueryC) == 136
assert ctypes.sizeof(CombatFinishC) == 480
assert ctypes.sizeof(HitCoreInputC) == 968
assert ctypes.sizeof(HitCoreOutputC) == 96
assert ctypes.sizeof(TimelineBurstCfgC) == 1152
assert ctypes.sizeof(TimelineBurstStateC) == 600
assert ctypes.sizeof(MmkpSingleResultC) == 24
assert ctypes.sizeof(GearBaseCfgC) == 184
assert ctypes.sizeof(GearAffixEntryC) == 192


# Event & flag constants matching `pkg/combat_sim/{ledger,ailments}.blood`.
LEDGER_EV_ADVANCE = 0
LEDGER_EV_SPEND = 1
LEDGER_EV_ON_HIT = 2
LEDGER_EV_ADD_RECOUP = 3
LEDGER_EV_SET_DRAIN = 4
LEDGER_EV_ADD_ON_HIT_INSTANT = 5

AIL_EV_HIT_GROUP = 0
AIL_EV_SHROUD_CAST = 1

FLAG_CAN_CHILL = 1
FLAG_CAN_FREEZE = 2
FLAG_CAN_SHOCK = 4
FLAG_CAN_IGNITE = 8
FLAG_CAN_BLEED = 16
FLAG_CAN_BLIND = 32
FLAG_CAN_UNBOUND_FURY = 64
FLAG_IS_PLAYER = 128
FLAG_UNB_ON = 256
FLAG_IN_STEADY = 512
FLAG_ENEMY_MOVING = 1024
FLAG_HAS_BLEED_OV = 2048
FLAG_HAS_IGN_DUR_OV = 4096
FLAG_SHROUD_BLIND = 1
FLAG_SHROUD_HITS = 2

# PoB2 TotalEHP unlucky-scope flags matching `pkg/combat_sim/defense.blood`.
EHP_UNLUCKY_PHYS = 1
EHP_UNLUCKY_LIGHT = 2
EHP_UNLUCKY_ALL_LL = 4

# Burst driver flags matching `pkg/combat_sim/timeline_driver.blood`.
BF_IS_BOSS = 1 << 0
BF_IS_EXPEDITION = 1 << 1
BF_IS_CAMPAIGN = 1 << 2
BF_IS_ATTACK = 1 << 3
BF_IS_MELEE = 1 << 4
BF_IS_PROJECTILE = 1 << 5
BF_IS_CHANNEL_KEEP = 1 << 6
BF_IS_TRAVEL_RESET_STOIC = 1 << 7
BF_RAGE_LIN = 1 << 8
BF_HAS_BURG = 1 << 9
BF_BURG_RESET_CH = 1 << 10
BF_HAS_ATT = 1 << 11
BF_HAS_ITB = 1 << 12
BF_SG_ACTIVE = 1 << 13
BF_HAS_RBM = 1 << 14
BF_RB_INITIAL = 1 << 15
BF_HAS_REC_CRIT = 1 << 16
BF_HAS_RF = 1 << 17
BF_HAS_STOIC = 1 << 18
BF_SA_COMBO = 1 << 19
BF_DOUBLE_FINAL = 1 << 20
BF_IS_DUAL_WIELD = 1 << 21
BF_CAN_SHOCK = 1 << 22
BF_CAN_IGNITE = 1 << 23
BF_NO_DOT = 1 << 24
BF_HAS_OPEN_WOUND = 1 << 25
BF_HAS_STYRN = 1 << 26
BF_IS_MOLTEN_GOLD = 1 << 27
BF_ARMOUR_BROKEN = 1 << 28
BF_AB_COLD = 1 << 29
BF_AB_LIGHT = 1 << 30
BF_WAIVE_MANA = 1 << 31
BF_COMPLEX_KILL = 1 << 32
BF_HAS_HOCH_BOSS = 1 << 33
BF_HAS_PROTO17 = 1 << 34
BF_HAS_MEDVED = 1 << 35
BF_HAS_SAA = 1 << 36
BF_STOP_ON_FREEZE = 1 << 37
BF_STOP_ON_META_E = 1 << 38
BF_USES_LL = 1 << 39
BF_HAS_SELF_LL_GATE = 1 << 40
BF_SELF_LL_INITIAL = 1 << 41
BF_HAS_WB = 1 << 42
BF_HAS_DB = 1 << 43
BF_HAS_DRB = 1 << 44
BF_HAS_SB = 1 << 45
BF_HAS_ARCHON = 1 << 46
BF_HAS_EONYR = 1 << 47
BF_NON_REGEN_MANA_LOCK = 1 << 48
BF_CHAOS_INOCULATION = 1 << 49
BF_BLOOD_MAGIC = 1 << 50
BF_HAS_LIFE_DRAIN = 1 << 51
BF_OISINS_OATH = 1 << 52
BF_SAP_NIGHTMARES = 1 << 53
BF_ETERNAL_RAGE = 1 << 54
BF_DO_POISON = 1 << 55
BF_DO_IGNITE = 1 << 56
BF_TRACK_PROJ_HIT = 1 << 57
BF_TRACK_MELEE_HIT = 1 << 58
BF_BANNER_ON = 1 << 59
BF_ARCHON_ON = 1 << 60
BF_FMARK_ON = 1 << 61
BF_HAS_POISON_CHAIN = 1 << 62
BF_CAN_ELE_AILMENTS = 1 << 63

BF2_HAS_ES_COST = 1 << 0
BF2_IS_COST_PER_S = 1 << 1
BF2_STOP_ON_ARCHON_READY = 1 << 2
BF2_STOP_ON_WB_READY = 1 << 3
BF2_STOP_ON_DB_READY = 1 << 4
BF2_STOP_ON_DRB_READY = 1 << 5
BF2_STOP_ON_SB_READY = 1 << 6
BF2_STOP_ON_MEG = 1 << 7
BF2_STOP_ON_ZERPHI = 1 << 8
BF2_ARCHON_REC_OK = 1 << 9
BF2_SB_READY_WIN = 1 << 10
BF2_HAS_SB_HIT = 1 << 11
BF2_HAS_LOK_POS = 1 << 12
BF2_HAS_LOK_NEG = 1 << 13
BF2_HAS_MOK = 1 << 14
BF2_TOC_COLD = 1 << 15
BF2_TOC_FIRE = 1 << 16
BF2_TOC_LIGHT = 1 << 17
BF2_HAS_BLEED_SRC = 1 << 18
BF2_HAS_SELF_PHYS_MANA = 1 << 19
BF2_HAS_SELF_CB = 1 << 20
BF2_IS_STRIKE_FOR_COMBO = 1 << 21
BF2_IS_SURROUNDED_BOSS = 1 << 22
BF2_HAS_HOT = 1 << 23
BF2_HAS_COC_TRIG = 1 << 24
BF2_HAS_COEA_TRIG = 1 << 25
BF2_HAS_ECLIPSE = 1 << 26
BF2_DARKNESS_REQUIRES_CRIT = 1 << 27
BF2_HAS_HOC = 1 << 28
BF2_HOC_AOF = 1 << 29
BF2_HAS_HOB = 1 << 30
BF2_HOB_AOF = 1 << 31
BF2_HAS_HOI = 1 << 32
BF2_HAS_HOA = 1 << 33
BF2_HAS_MREM_KILL = 1 << 34
BF2_SHROUD_ON_CD = 1 << 35
BF2_CLEAR_DEBUFF_ON = 1 << 36
BF2_SAA_ACTIVE = 1 << 37
BF2_SB_ACTIVE = 1 << 38
BF2_SMARK_ACTIVE = 1 << 39
BF2_HAS_ARMOUR_BREAK = 1 << 40
BF2_HAS_SHADE_SYS = 1 << 41

STOP_DONE = 0
STOP_RF_FLIP = 1
STOP_RB_FLIP = 2
STOP_COMPLEX_KILL = 3
STOP_FREEZE = 4
STOP_META_ENERGY = 5
STOP_GLORY = 6
STOP_LOW_LIFE = 7
STOP_SELF_LL = 8
STOP_ECLIPSE_READY = 9
STOP_ECLIPSE_END = 10
STOP_AM_IMMOBILISE = 11
STOP_SHROUD_RESET = 12
STOP_CLEAR_DEBUFF_EXPIRE = 13
STOP_RAGE_BUCKET = 14
STOP_SMARK_PROC = 15
STOP_ARMOUR_BREAK = 16

ACTIVATED_HOT = 1
ACTIVATED_HOB = 2
ACTIVATED_HOC = 4
ACTIVATED_HOI = 8
ACTIVATED_HOA = 16

EV_SHROUD_RESET = 1
EV_CLEAR_DEBUFF_EXPIRE = 2
EV_SMARK_PROC = 4
EV_ARMOUR_BREAK = 8
EV_AM_IMMOBILISE = 16

BURST_MAX_SHADES = 16

# Gear affix combo scoring & pruning constants matching `pkg/gear_engine/affix_prune.blood`.
TIER_EARLY = 0
TIER_MID = 1
TIER_LATE = 2
TIER_CHASE = 3

BUCKET_STANDARD = 0
BUCKET_CORE = 1
BUCKET_PREMIUM = 2

GEN_PREFIX = 0
GEN_SUFFIX = 1

FLAG_AMU_SKILLS = 1
FLAG_AMU_PARTNER = 2
FLAG_BOOTS_MS = 4
FLAG_BOOTS_LIFE_ES = 8
FLAG_BOOTS_RARITY = 16
FLAG_IS_GENERIC_ATTR = 32

BUDGET_EPS = 1e-6


@dataclass(frozen=True)
class BloodEngine:
    lib: ctypes.CDLL
    so_path: Path


def _source_digest(*, blood_cpu: str = "native", tool_version: str = "") -> str:
    h = hashlib.sha256()
    h.update(f"cpu={blood_cpu}\0ver={tool_version}\0".encode())
    files = sorted(
        p
        for p in _BLOOD_WORKSPACE.rglob("*")
        if p.is_file() and (p.suffix == ".blood" or p.name == "blood-lint.json") and not p.name.endswith("_tests.blood")
    )
    for p in files:
        h.update(str(p.relative_to(_BLOOD_WORKSPACE)).encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:16]


def _tool_version_string(blood_bin: Path, clang_bin: Path) -> str:
    parts: list[str] = []
    for cmd in ([str(blood_bin), "-V"], [str(clang_bin), "--version"]):
        try:
            res = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=5)
            first = (res.stdout or res.stderr).splitlines()
            parts.append(first[0].strip() if first else "")
        except (OSError, subprocess.SubprocessError):
            parts.append("")
    return "|".join(parts)


def _resolve_blood_tools() -> tuple[Path, Path, Path] | None:
    if not (_BLOOD_WORKSPACE / "workspace.blood").is_file():
        return None
    env_home = os.environ.get("BLOOD_HOME", "").strip()
    blood_home = Path(env_home) if env_home else _DEFAULT_BLOOD_HOME
    blood_bin = blood_home / "bin" / "blood"
    if not blood_bin.is_file():
        found = shutil.which("blood")
        if not found:
            return None
        blood_bin = Path(found)
    env_cc = os.environ.get("BLOOD_CC", "").strip()
    clang_bin = Path(env_cc) if env_cc else _DEFAULT_CLANG
    if not clang_bin.is_file():
        found_cc = shutil.which("clang")
        if not found_cc:
            return None
        clang_bin = Path(found_cc)
    env_db = os.environ.get("BLOOD_DB", "").strip()
    blood_db = Path(env_db) if env_db else _DEFAULT_BLOOD_DB
    return blood_bin, clang_bin, blood_db


def _resolve_build_dir() -> Path:
    if _DEFAULT_BUILD_DIR.parent.is_dir() and os.access(_DEFAULT_BUILD_DIR.parent, os.W_OK):
        return _DEFAULT_BUILD_DIR
    return Path.home() / "scratch" / "SebBuildPOE2" / "cache" / "blood-build"


def _bind_symbols(lib: ctypes.CDLL) -> None:
    i32_p = ctypes.POINTER(ctypes.c_int32)
    u8_p = ctypes.POINTER(ctypes.c_uint8)
    f64_p = ctypes.POINTER(ctypes.c_double)
    sz = ctypes.c_size_t
    i32 = ctypes.c_int32

    lib.blood_last_trap_code.argtypes = []
    lib.blood_last_trap_code.restype = i32
    lib.blood_last_trap_msg.argtypes = []
    lib.blood_last_trap_msg.restype = ctypes.c_char_p

    lib.sebbuild_tree_knapsack_exact.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        f64_p,
        sz,
        u8_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        f64_p,
    ]
    lib.sebbuild_tree_knapsack_exact.restype = i32

    lib.sebbuild_tree_knapsack_batch.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        f64_p,
        sz,
        u8_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        f64_p,
        sz,
    ]
    lib.sebbuild_tree_knapsack_batch.restype = i32

    lib.sebbuild_enum_ws_1for1_swaps.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
    ]
    lib.sebbuild_enum_ws_1for1_swaps.restype = i32

    lib.sebbuild_repair_tree_hygiene.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        f64_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
    ]
    lib.sebbuild_repair_tree_hygiene.restype = i32

    lib.sebbuild_simulate_ledger_events.argtypes = [
        ctypes.POINTER(LedgerConfigC),
        ctypes.POINTER(LedgerEventC),
        sz,
        ctypes.POINTER(LedgerReportC),
    ]
    lib.sebbuild_simulate_ledger_events.restype = i32

    lib.sebbuild_simulate_ailment_events.argtypes = [
        ctypes.POINTER(AilmentConfigC),
        ctypes.POINTER(AilmentEventC),
        sz,
        ctypes.POINTER(AilmentReportC),
    ]
    lib.sebbuild_simulate_ailment_events.restype = i32

    lib.sebbuild_compute_defense_max_hits.argtypes = [
        ctypes.POINTER(DefenseInputC),
        ctypes.POINTER(DefenseOutputC),
    ]
    lib.sebbuild_compute_defense_max_hits.restype = i32

    u64 = ctypes.c_uint64
    f64 = ctypes.c_double
    lib.sebbuild_ail_session_new.argtypes = [ctypes.POINTER(AilmentConfigC)]
    lib.sebbuild_ail_session_new.restype = u64

    lib.sebbuild_ail_session_query.argtypes = [u64, f64, ctypes.POINTER(AilQueryC)]
    lib.sebbuild_ail_session_query.restype = i32

    lib.sebbuild_ail_session_hit_group.argtypes = [
        u64,
        ctypes.POINTER(AilmentEventC),
        f64,
        f64,
        ctypes.POINTER(AilQueryC),
    ]
    lib.sebbuild_ail_session_hit_group.restype = i32

    lib.sebbuild_ail_session_shroud_cast.argtypes = [
        u64,
        ctypes.POINTER(AilmentEventC),
        ctypes.POINTER(AilQueryC),
    ]
    lib.sebbuild_ail_session_shroud_cast.restype = i32

    lib.sebbuild_ail_session_finish.argtypes = [u64, f64, f64, ctypes.POINTER(AilmentReportC)]
    lib.sebbuild_ail_session_finish.restype = i32

    lib.sebbuild_ail_session_drop.argtypes = [u64]
    lib.sebbuild_ail_session_drop.restype = i32

    lib.sebbuild_eval_hit_core.argtypes = [
        ctypes.POINTER(HitCoreInputC),
        ctypes.POINTER(HitCoreOutputC),
    ]
    lib.sebbuild_eval_hit_core.restype = i32

    lib.sebbuild_combat_session_new.argtypes = [ctypes.POINTER(CombatSessionConfigC)]
    lib.sebbuild_combat_session_new.restype = u64

    lib.sebbuild_combat_session_query.argtypes = [u64, f64, ctypes.POINTER(CombatQueryC)]
    lib.sebbuild_combat_session_query.restype = i32

    lib.sebbuild_combat_session_step_ail.argtypes = [
        u64,
        ctypes.POINTER(CombatAilStepInC),
        ctypes.POINTER(CombatQueryC),
    ]
    lib.sebbuild_combat_session_step_ail.restype = i32

    lib.sebbuild_combat_session_step_sustain.argtypes = [
        u64,
        ctypes.POINTER(CombatSustainStepInC),
        ctypes.POINTER(CombatQueryC),
    ]
    lib.sebbuild_combat_session_step_sustain.restype = i32

    lib.sebbuild_combat_session_step_full.argtypes = [
        u64,
        ctypes.POINTER(CombatAilStepInC),
        ctypes.POINTER(CombatSustainStepInC),
        ctypes.POINTER(CombatQueryC),
    ]
    lib.sebbuild_combat_session_step_full.restype = i32

    lib.sebbuild_combat_session_step_herald_sustain.argtypes = [
        u64,
        ctypes.POINTER(CombatHeraldSustainInC),
        ctypes.POINTER(CombatQueryC),
    ]
    lib.sebbuild_combat_session_step_herald_sustain.restype = i32

    lib.sebbuild_combat_session_spend.argtypes = [u64, f64, f64, f64, i32]
    lib.sebbuild_combat_session_spend.restype = i32

    lib.sebbuild_combat_session_spend_self_dmg.argtypes = [u64, f64, f64]
    lib.sebbuild_combat_session_spend_self_dmg.restype = i32

    lib.sebbuild_combat_session_advance.argtypes = [u64, f64, f64, f64]
    lib.sebbuild_combat_session_advance.restype = i32

    lib.sebbuild_combat_session_ledger_hit.argtypes = [u64, i32, f64, f64, f64, f64, i32, f64]
    lib.sebbuild_combat_session_ledger_hit.restype = i32

    lib.sebbuild_combat_session_push_ignite.argtypes = [u64, f64, f64, f64]
    lib.sebbuild_combat_session_push_ignite.restype = i32

    lib.sebbuild_combat_session_shroud_cast.argtypes = [
        u64,
        ctypes.POINTER(AilmentEventC),
        ctypes.POINTER(CombatQueryC),
    ]
    lib.sebbuild_combat_session_shroud_cast.restype = i32

    lib.sebbuild_combat_session_finish.argtypes = [u64, f64, ctypes.POINTER(CombatFinishC)]
    lib.sebbuild_combat_session_finish.restype = i32

    lib.sebbuild_combat_session_run_burst.argtypes = [
        u64,
        ctypes.POINTER(TimelineBurstCfgC),
        ctypes.POINTER(TimelineBurstStateC),
        f64_p,
        sz,
        ctypes.POINTER(CombatQueryC),
    ]
    lib.sebbuild_combat_session_run_burst.restype = i32

    lib.sebbuild_combat_session_drop.argtypes = [u64]
    lib.sebbuild_combat_session_drop.restype = i32

    u32 = ctypes.c_uint32
    u32_p = ctypes.POINTER(ctypes.c_uint32)
    u64_p = ctypes.POINTER(ctypes.c_uint64)

    lib.sebbuild_timeless_eval_seed.argtypes = [
        u32,
        u32,
        u32,
        u32_p,
        sz,
        u32_p,
        sz,
        i32_p,
        sz,
        i32_p,
    ]
    lib.sebbuild_timeless_eval_seed.restype = i32

    lib.sebbuild_timeless_place_overrides.argtypes = [
        i32,
        u32,
        u32,
        i32,
        u32,
        i32,
        u32,
        i32_p,
        i32_p,
    ]
    lib.sebbuild_timeless_place_overrides.restype = i32

    lib.sebbuild_timeless_scan_top_seeds.argtypes = [
        u32,
        u32,
        u32,
        u32,
        u32_p,
        sz,
        u32_p,
        sz,
        f64_p,
        sz,
        i32,
        u32_p,
        sz,
        f64_p,
        sz,
    ]
    lib.sebbuild_timeless_scan_top_seeds.restype = i32

    lib.sebbuild_mmkp_solve_mheu.argtypes = [
        i32,
        i32,
        i32_p,
        sz,
        f64_p,
        sz,
        f64_p,
        sz,
        f64_p,
        sz,
        u64_p,
        sz,
        f64_p,
        sz,
        i32,
        f64,
        i32,
        i32_p,
        sz,
        ctypes.POINTER(MmkpSingleResultC),
    ]
    lib.sebbuild_mmkp_solve_mheu.restype = i32

    lib.sebbuild_mmkp_solve_topk.argtypes = [
        i32,
        i32,
        i32_p,
        sz,
        f64_p,
        sz,
        f64_p,
        sz,
        f64_p,
        sz,
        u64_p,
        sz,
        f64_p,
        sz,
        i32,
        f64,
        i32,
        i32,
        i32,
        i32_p,
        sz,
        f64_p,
        sz,
        f64_p,
        sz,
    ]
    lib.sebbuild_mmkp_solve_topk.restype = i32

    lib.sebbuild_build_spanning_tree_csr.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        f64_p,
        sz,
        u8_p,
        sz,
        i32,
        f64,
        f64_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
    ]
    lib.sebbuild_build_spanning_tree_csr.restype = i32

    lib.sebbuild_is_attr_hygiene_clean_csr.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        i32_p,
        sz,
        i32,
    ]
    lib.sebbuild_is_attr_hygiene_clean_csr.restype = i32

    lib.sebbuild_enum_ws_branch_1for1_swaps.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
    ]
    lib.sebbuild_enum_ws_branch_1for1_swaps.restype = i32

    lib.sebbuild_enum_ws_cross_swaps.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
    ]
    lib.sebbuild_enum_ws_cross_swaps.restype = i32

    lib.sebbuild_estimate_pob2_total_ehp.argtypes = [
        ctypes.POINTER(Pob2EhpInputC),
        f64_p,
    ]
    lib.sebbuild_estimate_pob2_total_ehp.restype = i32

    lib.sebbuild_path_relink_walk_csr.argtypes = [
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        u8_p,
        sz,
        f64_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        i32_p,
        sz,
    ]
    lib.sebbuild_path_relink_walk_csr.restype = i32

    lib.sebbuild_gear_score_affix_combo_batch.argtypes = [
        ctypes.POINTER(GearBaseCfgC),
        ctypes.POINTER(GearAffixEntryC),
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32,
        f64_p,
        sz,
    ]
    lib.sebbuild_gear_score_affix_combo_batch.restype = i32

    lib.sebbuild_gear_prune_rare_to_budget.argtypes = [
        ctypes.POINTER(GearBaseCfgC),
        ctypes.POINTER(GearAffixEntryC),
        sz,
        i32_p,
        sz,
        i32_p,
        sz,
        i32_p,
        f64_p,
        f64_p,
    ]
    lib.sebbuild_gear_prune_rare_to_budget.restype = i32


def _check_trap(lib: ctypes.CDLL, fn_name: str) -> None:
    code = int(lib.blood_last_trap_code())
    if code != 0:
        raw_msg = lib.blood_last_trap_msg()
        msg = raw_msg.decode("utf-8", errors="replace") if raw_msg else "unknown Blood trap"
        raise RuntimeError(f"Blood trap in {fn_name} (code={code}): {msg}")


def load_blood_engine() -> BloodEngine:
    """Return cached native Blood engine handle, raising `RuntimeError` if unavailable or build fails."""
    global _CACHED_LIB, _LOAD_ATTEMPTED, _LOAD_ERROR
    if _CACHED_LIB is not None:
        return _CACHED_LIB
    if _LOAD_ATTEMPTED:
        raise RuntimeError(_LOAD_ERROR or "Native Blood engine failed to load")
    with _LOAD_LOCK:
        if _CACHED_LIB is not None:
            return _CACHED_LIB
        if _LOAD_ATTEMPTED:
            raise RuntimeError(_LOAD_ERROR or "Native Blood engine failed to load")
        _LOAD_ATTEMPTED = True
        tools = _resolve_blood_tools()
        if tools is None:
            _LOAD_ERROR = (
                "Native Blood toolchain (blood/clang/BLOOD_DB) not found; "
                "set BLOOD_HOME/BLOOD_CC/BLOOD_DB or ensure blood/clang are on PATH"
            )
            raise RuntimeError(_LOAD_ERROR)
        blood_bin, clang_bin, blood_db = tools
        build_dir = _resolve_build_dir()
        build_dir.mkdir(parents=True, exist_ok=True)
        blood_cpu = os.environ.get("BLOOD_CPU", "native")
        tool_ver = _tool_version_string(blood_bin, clang_bin)
        digest = _source_digest(blood_cpu=blood_cpu, tool_version=tool_ver)
        so_path = build_dir / f"libsebbuild_blood_{digest}.so"
        if not so_path.is_file():
            blood_db.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(blood_db, 0o700)
            except OSError:
                pass
            env = dict(os.environ)
            env["BLOOD_DB"] = str(blood_db)
            env["BLOOD_CC"] = str(clang_bin)
            env["BLOOD_LLVM_BIN"] = str(clang_bin.parent)
            env["BLOOD_CPU"] = blood_cpu
            env["PATH"] = f"{clang_bin.parent}:{blood_bin.parent}:{env.get('PATH', '')}"
            tmp_so = build_dir / f"libsebbuild_blood_{digest}.{os.getpid()}.tmp.so"
            try:
                proc = subprocess.run(
                    [
                        str(blood_bin),
                        "build",
                        "pkg/cabi",
                        "--release",
                        "--emit",
                        "cdylib",
                        "--opt",
                        "3",
                        "--lto",
                        "thin",
                        "-o",
                        str(tmp_so),
                    ],
                    cwd=str(_BLOOD_WORKSPACE),
                    check=False,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                tmp_so.unlink(missing_ok=True)
                _LOAD_ERROR = f"Native Blood build failed in {_BLOOD_WORKSPACE}: {exc}"
                raise RuntimeError(_LOAD_ERROR) from exc
            output_exists = tmp_so.is_file()
            if proc.returncode != 0 or not output_exists:
                tmp_so.unlink(missing_ok=True)
                stderr_tail = (proc.stderr or "")[-2000:]
                stdout_tail = (proc.stdout or "")[-2000:]
                header = f"Native Blood build failed (returncode={proc.returncode}"
                if not output_exists:
                    header += f", output missing: {tmp_so}"
                header += ")"
                extra: list[str] = []
                if stderr_tail:
                    extra.append(f"stderr:\n{stderr_tail}")
                if stdout_tail:
                    extra.append(f"stdout:\n{stdout_tail}")
                _LOAD_ERROR = header + ("\n" + "\n".join(extra) if extra else "")
                raise RuntimeError(_LOAD_ERROR)
            os.replace(tmp_so, so_path)
        try:
            lib = ctypes.CDLL(str(so_path))
            _bind_symbols(lib)
            _CACHED_LIB = BloodEngine(lib=lib, so_path=so_path)
            return _CACHED_LIB
        except OSError as exc:
            _LOAD_ERROR = f"Failed to load native Blood library {so_path}: {exc}"
            raise RuntimeError(_LOAD_ERROR) from exc


def solve_tree_knapsack_exact_blood(
    n: int,
    c_order: Any,
    c_parent: Any,
    c_weights: Any,
    c_req: Any,
    has_req: bool,
    budget: int,
    c_out: Any,
) -> tuple[int, int, float]:
    eng = load_blood_engine()
    lib = eng.lib
    out_cnt = ctypes.c_int32(0)
    out_best = ctypes.c_double(0.0)
    req_ptr = c_req if has_req else None
    req_len = n if has_req else 0
    rc = int(
        lib.sebbuild_tree_knapsack_exact(
            n,
            c_order,
            n,
            c_parent,
            n,
            c_weights,
            n,
            req_ptr,
            req_len,
            1 if has_req else 0,
            budget,
            c_out,
            budget,
            ctypes.byref(out_cnt),
            ctypes.byref(out_best),
        )
    )
    _check_trap(lib, "sebbuild_tree_knapsack_exact")
    return rc, int(out_cnt.value), float(out_best.value)


def solve_tree_knapsack_batch_blood(
    n: int,
    c_order: Any,
    c_parent: Any,
    num_problems: int,
    c_weights_flat: Any,
    c_req: Any,
    has_req: bool,
    budget: int,
    c_out_flat: Any,
    c_out_counts: Any,
    c_out_vals: Any,
) -> int:
    eng = load_blood_engine()
    lib = eng.lib
    req_ptr = c_req if has_req else None
    req_len = n if has_req else 0
    rc = int(
        lib.sebbuild_tree_knapsack_batch(
            n,
            c_order,
            n,
            c_parent,
            n,
            num_problems,
            c_weights_flat,
            num_problems * n,
            req_ptr,
            req_len,
            1 if has_req else 0,
            budget,
            c_out_flat,
            num_problems * budget,
            c_out_counts,
            num_problems,
            c_out_vals,
            num_problems,
        )
    )
    _check_trap(lib, "sebbuild_tree_knapsack_batch")
    return rc


def enumerate_legal_shared_ws_1for1_swaps_blood(
    n: int,
    c_aoff: Any,
    aoff_len: int,
    c_adst: Any,
    adst_len: int,
    c_sock: Any,
    c_attr: Any,
    c_imp: Any,
    sh_indices: Sequence[int],
    ws1_indices: Sequence[int],
    ws2_indices: Sequence[int],
    ws3_indices: Sequence[int],
    root_idx: int,
    req_indices: Sequence[int],
    forb_indices: Sequence[int],
    min_sockets: int,
    max_sockets: int,
    c_unodes: Any,
    n_unl: int,
    c_uoff: Any,
    uoff_len: int,
    c_ureq: Any,
    ureq_len: int,
    out_u: Any,
    out_v: Any,
    max_out: int,
) -> int:
    eng = load_blood_engine()
    lib = eng.lib

    def _pack_i32(xs: Sequence[int]) -> tuple[Any, int]:
        ln = len(xs)
        if ln == 0:
            return None, 0
        return (ctypes.c_int32 * ln)(*xs), ln

    c_sh, n_sh = _pack_i32(sh_indices)
    c_w1, n_w1 = _pack_i32(ws1_indices)
    c_w2, n_w2 = _pack_i32(ws2_indices)
    c_w3, n_w3 = _pack_i32(ws3_indices)
    c_rq, n_rq = _pack_i32(req_indices)
    c_fb, n_fb = _pack_i32(forb_indices)
    cnt = int(
        lib.sebbuild_enum_ws_1for1_swaps(
            n,
            c_aoff,
            aoff_len,
            c_adst,
            adst_len,
            c_sock,
            n if c_sock is not None else 0,
            c_attr,
            n if c_attr is not None else 0,
            c_imp,
            n if c_imp is not None else 0,
            c_sh,
            n_sh,
            c_w1,
            n_w1,
            c_w2,
            n_w2,
            c_w3,
            n_w3,
            1 if n_w3 > 0 else 0,
            root_idx,
            c_rq,
            n_rq,
            c_fb,
            n_fb,
            min_sockets,
            max_sockets,
            c_unodes if n_unl > 0 else None,
            n_unl,
            c_uoff,
            uoff_len,
            c_ureq if ureq_len > 0 else None,
            ureq_len,
            out_u,
            max_out,
            out_v,
            max_out,
        )
    )
    _check_trap(lib, "sebbuild_enum_ws_1for1_swaps")
    return cnt


def repair_tree_hygiene_blood(
    n: int,
    c_aoff: Any,
    aoff_len: int,
    c_adst: Any,
    adst_len: int,
    c_nid_key: Any,
    c_sock: Any,
    c_attr: Any,
    c_imp: Any,
    c_weights: Any,
    alloc_indices: Sequence[int],
    root_idx: int,
    budget: int,
    req_indices: Sequence[int],
    forb_indices: Sequence[int],
    min_sockets: int,
    max_sockets: int,
    c_unodes: Any,
    n_unl: int,
    c_uoff: Any,
    uoff_len: int,
    c_ureq: Any,
    ureq_len: int,
) -> list[int]:
    """Call native Blood `repair_tree_hygiene`. Returns `[]` if budget==0, `[-1]` on failure, or sorted indices."""
    eng = load_blood_engine()
    lib = eng.lib

    def _pack_i32(xs: Sequence[int]) -> tuple[Any, int]:
        ln = len(xs)
        if ln == 0:
            return None, 0
        return (ctypes.c_int32 * ln)(*xs), ln

    c_alloc, n_alloc = _pack_i32(alloc_indices)
    c_req, n_req = _pack_i32(req_indices)
    c_forb, n_forb = _pack_i32(forb_indices)
    w_p, w_n = _pack_f64_pooled(c_weights, n)
    out_cap = max(1, budget)
    out_arr = _get_pooled_out_i32_buf(out_cap)
    cnt = int(
        lib.sebbuild_repair_tree_hygiene(
            n,
            c_aoff,
            aoff_len,
            c_adst,
            adst_len,
            c_nid_key,
            n,
            c_sock,
            n,
            c_attr,
            n,
            c_imp,
            n,
            w_p,
            w_n,
            c_alloc,
            n_alloc,
            root_idx,
            budget,
            c_req,
            n_req,
            c_forb,
            n_forb,
            min_sockets,
            max_sockets,
            c_unodes if n_unl > 0 else None,
            n_unl,
            c_uoff,
            uoff_len,
            c_ureq if ureq_len > 0 else None,
            ureq_len,
            out_arr,
            out_cap,
        )
    )
    _check_trap(lib, "sebbuild_repair_tree_hygiene")
    if cnt < 0:
        return [-1]
    return list(out_arr[:cnt])


def _pack_c_buf(xs: Any, ctype: Any, default_len: int = 0) -> tuple[Any, int]:
    if xs is None:
        return None, 0
    if isinstance(xs, ctypes.Array):
        ln = len(xs)
        return (xs, ln) if ln > 0 else (None, 0)
    if isinstance(xs, Sequence):
        ln = len(xs)
        if ln == 0:
            return None, 0
        return (ctype * ln)(*xs), ln
    return xs, default_len


def _pack_f64_pooled(xs: Any, default_len: int = 0) -> tuple[Any, int]:
    if xs is None:
        return None, 0
    if isinstance(xs, ctypes.Array):
        ln = len(xs)
        return (xs, ln) if ln > 0 else (None, 0)
    if isinstance(xs, Sequence):
        ln = len(xs)
        if ln == 0:
            return None, 0
        buf = get_pooled_f64_buf(ln)
        buf[:] = xs
        return buf, ln
    return xs, default_len


def path_relink_walk_csr_blood(
    n: int,
    c_aoff: Any,
    aoff_len: int,
    c_adst: Any,
    adst_len: int,
    c_nid_key: Any,
    c_sock: Any,
    c_attr: Any,
    c_imp: Any,
    c_weights: Any,
    src_indices: Sequence[int],
    dst_indices: Sequence[int],
    root_idx: int,
    budget: int,
    req_indices: Sequence[int],
    forb_indices: Sequence[int],
    min_sockets: int,
    max_sockets: int,
    c_unodes: Any,
    n_unl: int,
    c_uoff: Any,
    uoff_len: int,
    c_ureq: Any,
    ureq_len: int,
    max_out_trees: int | None = None,
) -> list[list[int]]:
    """Walk a legal path-relinking trajectory from `src_indices` to `dst_indices` in native Blood."""
    eng = load_blood_engine()
    if budget <= 0:
        return []
    max_out = int(budget) if max_out_trees is None else int(max_out_trees)
    if max_out <= 0:
        return []
    lib = eng.lib
    aoff_p, aoff_n = _pack_c_buf(c_aoff, ctypes.c_int32, aoff_len)
    adst_p, adst_n = _pack_c_buf(c_adst, ctypes.c_int32, adst_len)
    key_p, key_n = _pack_c_buf(c_nid_key, ctypes.c_int32, n)
    sock_p, sock_n = _pack_c_buf(c_sock, ctypes.c_uint8, n)
    attr_p, attr_n = _pack_c_buf(c_attr, ctypes.c_uint8, n)
    imp_p, imp_n = _pack_c_buf(c_imp, ctypes.c_uint8, n)
    w_p, w_n = _pack_f64_pooled(c_weights, n)
    src_p, src_n = _pack_c_buf(src_indices, ctypes.c_int32)
    dst_p, dst_n = _pack_c_buf(dst_indices, ctypes.c_int32)
    req_p, req_n = _pack_c_buf(req_indices, ctypes.c_int32)
    forb_p, forb_n = _pack_c_buf(forb_indices, ctypes.c_int32)
    un_p, un_n = _pack_c_buf(c_unodes, ctypes.c_int32, n_unl) if n_unl > 0 else (None, 0)
    uoff_p, uoff_n = _pack_c_buf(c_uoff, ctypes.c_int32, uoff_len)
    ureq_p, ureq_n = _pack_c_buf(c_ureq, ctypes.c_int32, ureq_len) if ureq_len > 0 else (None, 0)
    flat_cap = max_out * budget
    out_flat = _get_pooled_out_i32_buf(flat_cap)
    cnt = int(
        lib.sebbuild_path_relink_walk_csr(
            n,
            aoff_p,
            aoff_n,
            adst_p,
            adst_n,
            key_p,
            key_n,
            sock_p,
            sock_n,
            attr_p,
            attr_n,
            imp_p,
            imp_n,
            w_p,
            w_n,
            src_p,
            src_n,
            dst_p,
            dst_n,
            root_idx,
            budget,
            req_p,
            req_n,
            forb_p,
            forb_n,
            min_sockets,
            max_sockets,
            un_p,
            un_n,
            uoff_p,
            uoff_n,
            ureq_p,
            ureq_n,
            max_out,
            out_flat,
            flat_cap,
        )
    )
    _check_trap(lib, "sebbuild_path_relink_walk_csr")
    if cnt < 0:
        raise ValueError(f"Blood sebbuild_path_relink_walk_csr invalid arguments (rc={cnt})")
    if cnt == 0:
        return []
    flat_vals = out_flat[: cnt * budget]
    return [flat_vals[k * budget : (k + 1) * budget] for k in range(cnt)]


def gear_score_affix_combo_batch_blood(
    cfg: GearBaseCfgC,
    pool: Any,
    combo_off: Any,
    combo_idx: Any,
    n_combos: int | None = None,
    *,
    pool_len: int | None = None,
    combo_off_len: int | None = None,
    combo_idx_len: int | None = None,
    out_scores: Any = None,
) -> list[float]:
    """Evaluate a CSR batch of rare-item affix combinations in native Blood."""
    eng = load_blood_engine()
    pool_p, pool_n = _pack_c_buf(pool, GearAffixEntryC, 0 if pool_len is None else int(pool_len))
    off_p, off_n = _pack_c_buf(combo_off, ctypes.c_int32, 0 if combo_off_len is None else int(combo_off_len))
    idx_p, idx_n = _pack_c_buf(combo_idx, ctypes.c_int32, 0 if combo_idx_len is None else int(combo_idx_len))
    nc = max(0, off_n - 1) if n_combos is None else int(n_combos)
    if nc < 0:
        raise ValueError(f"Invalid n_combos={nc} for gear_score_affix_combo_batch_blood")
    if nc == 0:
        return []
    out_buf = get_pooled_f64_buf(nc) if out_scores is None else out_scores
    out_len = len(out_buf) if isinstance(out_buf, ctypes.Array) else nc
    lib = eng.lib
    rc = int(
        lib.sebbuild_gear_score_affix_combo_batch(
            ctypes.byref(cfg),
            pool_p,
            pool_n,
            off_p,
            off_n,
            idx_p,
            idx_n,
            nc,
            out_buf,
            out_len,
        )
    )
    _check_trap(lib, "sebbuild_gear_score_affix_combo_batch")
    if rc != nc:
        raise ValueError(f"Blood sebbuild_gear_score_affix_combo_batch invalid arguments (rc={rc})")
    return list(out_buf[:nc])


def gear_prune_rare_to_budget_blood(
    cfg: GearBaseCfgC,
    pool: Any,
    init_idx: Any,
    *,
    pool_len: int | None = None,
    init_len: int | None = None,
) -> tuple[int, list[int], float, float]:
    """Prune a rare-item affix set to `cfg.target_cap` via tier downgrades then greedy drops.

    Returns `(status, out_indices, out_cost, out_score)` where `status == 1` means affordable
    and `status == 0` means no affordable subset exists.
    """
    eng = load_blood_engine()
    pool_p, pool_n = _pack_c_buf(pool, GearAffixEntryC, 0 if pool_len is None else int(pool_len))
    init_p, init_n = _pack_c_buf(init_idx, ctypes.c_int32, 0 if init_len is None else int(init_len))
    out_cap = max(1, init_n)
    out_buf = _get_pooled_out_i32_buf(out_cap)
    out_len = ctypes.c_int32(0)
    out_cost = ctypes.c_double(0.0)
    out_score = ctypes.c_double(0.0)
    lib = eng.lib
    rc = int(
        lib.sebbuild_gear_prune_rare_to_budget(
            ctypes.byref(cfg),
            pool_p,
            pool_n,
            init_p,
            init_n,
            out_buf,
            out_cap,
            ctypes.byref(out_len),
            ctypes.byref(out_cost),
            ctypes.byref(out_score),
        )
    )
    _check_trap(lib, "sebbuild_gear_prune_rare_to_budget")
    if rc < 0:
        raise ValueError(f"Blood sebbuild_gear_prune_rare_to_budget invalid arguments (rc={rc})")
    if rc == 0:
        return 0, [], 0.0, 0.0
    n_out = int(out_len.value)
    return 1, list(out_buf[:n_out]), float(out_cost.value), float(out_score.value)


def build_spanning_tree_csr_blood(
    n: int,
    c_aoff: Any,
    aoff_len: int,
    c_adst: Any,
    adst_len: int,
    c_nid_key: Any,
    c_weights: Any,
    c_forb: Any,
    root_idx: int,
    edge_penalty: float = 0.0,
    c_jitter: Any = None,
    out_order: Any = None,
    out_parent: Any = None,
) -> tuple[int, Any, Any]:
    eng = load_blood_engine()
    lib = eng.lib
    aoff_p, aoff_n = _pack_c_buf(c_aoff, ctypes.c_int32, aoff_len)
    adst_p, adst_n = _pack_c_buf(c_adst, ctypes.c_int32, adst_len)
    key_p, key_n = _pack_c_buf(c_nid_key, ctypes.c_int32, n)
    w_p, w_n = _pack_c_buf(c_weights, ctypes.c_double, n)
    forb_p, forb_n = _pack_c_buf(c_forb, ctypes.c_uint8, n)
    jit_p, jit_n = _pack_c_buf(c_jitter, ctypes.c_double, n)
    ord_buf = (ctypes.c_int32 * max(1, n))() if out_order is None else out_order
    par_buf = (ctypes.c_int32 * max(1, n))() if out_parent is None else out_parent
    ord_len = len(ord_buf) if isinstance(ord_buf, ctypes.Array) else max(0, n)
    par_len = len(par_buf) if isinstance(par_buf, ctypes.Array) else max(0, n)
    cnt = int(
        lib.sebbuild_build_spanning_tree_csr(
            n,
            aoff_p,
            aoff_n,
            adst_p,
            adst_n,
            key_p,
            key_n,
            w_p,
            w_n,
            forb_p,
            forb_n,
            root_idx,
            float(edge_penalty),
            jit_p,
            jit_n,
            ord_buf if ord_len > 0 else None,
            ord_len,
            par_buf if par_len > 0 else None,
            par_len,
        )
    )
    _check_trap(lib, "sebbuild_build_spanning_tree_csr")
    return cnt, ord_buf, par_buf


def is_attr_hygiene_clean_csr_blood(
    n: int,
    c_aoff: Any,
    aoff_len: int,
    c_adst: Any,
    adst_len: int,
    c_attr: Any,
    c_imp: Any,
    alloc_indices: Sequence[int],
    root_idx: int,
) -> bool:
    eng = load_blood_engine()
    lib = eng.lib
    aoff_p, aoff_n = _pack_c_buf(c_aoff, ctypes.c_int32, aoff_len)
    adst_p, adst_n = _pack_c_buf(c_adst, ctypes.c_int32, adst_len)
    attr_p, attr_n = _pack_c_buf(c_attr, ctypes.c_uint8, n)
    imp_p, imp_n = _pack_c_buf(c_imp, ctypes.c_uint8, n)
    alloc_p, alloc_n = _pack_c_buf(alloc_indices, ctypes.c_int32, len(alloc_indices))
    rc = int(
        lib.sebbuild_is_attr_hygiene_clean_csr(
            n,
            aoff_p,
            aoff_n,
            adst_p,
            adst_n,
            attr_p,
            attr_n,
            imp_p,
            imp_n,
            alloc_p,
            alloc_n,
            root_idx,
        )
    )
    _check_trap(lib, "sebbuild_is_attr_hygiene_clean_csr")
    if rc < 0:
        raise ValueError(f"Blood sebbuild_is_attr_hygiene_clean_csr invalid arguments (rc={rc})")
    return rc != 0


def enumerate_legal_ws_branch_1for1_swaps_blood(
    n: int,
    c_aoff: Any,
    aoff_len: int,
    c_adst: Any,
    adst_len: int,
    c_sock: Any,
    c_attr: Any,
    c_imp: Any,
    sh_indices: Sequence[int],
    ws1_indices: Sequence[int],
    ws2_indices: Sequence[int],
    ws3_indices: Sequence[int],
    branch_id: int,
    root_idx: int,
    req_indices: Sequence[int],
    forb_indices: Sequence[int],
    c_unodes: Any,
    n_unl: int,
    c_uoff: Any,
    uoff_len: int,
    c_ureq: Any,
    ureq_len: int,
    out_u: Any,
    out_v: Any,
    max_out: int,
) -> int:
    eng = load_blood_engine()
    lib = eng.lib
    c_sh, n_sh = _pack_c_buf(sh_indices, ctypes.c_int32)
    c_w1, n_w1 = _pack_c_buf(ws1_indices, ctypes.c_int32)
    c_w2, n_w2 = _pack_c_buf(ws2_indices, ctypes.c_int32)
    c_w3, n_w3 = _pack_c_buf(ws3_indices, ctypes.c_int32)
    c_rq, n_rq = _pack_c_buf(req_indices, ctypes.c_int32)
    c_fb, n_fb = _pack_c_buf(forb_indices, ctypes.c_int32)
    cnt = int(
        lib.sebbuild_enum_ws_branch_1for1_swaps(
            n,
            c_aoff,
            aoff_len,
            c_adst,
            adst_len,
            c_sock,
            n if c_sock is not None else 0,
            c_attr,
            n if c_attr is not None else 0,
            c_imp,
            n if c_imp is not None else 0,
            c_sh,
            n_sh,
            c_w1,
            n_w1,
            c_w2,
            n_w2,
            c_w3,
            n_w3,
            1 if n_w3 > 0 else 0,
            branch_id,
            root_idx,
            c_rq,
            n_rq,
            c_fb,
            n_fb,
            c_unodes if n_unl > 0 else None,
            n_unl,
            c_uoff,
            uoff_len,
            c_ureq if ureq_len > 0 else None,
            ureq_len,
            out_u,
            max_out,
            out_v,
            max_out,
        )
    )
    _check_trap(lib, "sebbuild_enum_ws_branch_1for1_swaps")
    return cnt


def enumerate_legal_ws_cross_swaps_blood(
    n: int,
    c_aoff: Any,
    aoff_len: int,
    c_adst: Any,
    adst_len: int,
    c_sock: Any,
    c_attr: Any,
    c_imp: Any,
    sh_indices: Sequence[int],
    ws1_indices: Sequence[int],
    ws2_indices: Sequence[int],
    ws3_indices: Sequence[int],
    root_idx: int,
    req_indices: Sequence[int],
    forb_indices: Sequence[int],
    c_unodes: Any,
    n_unl: int,
    c_uoff: Any,
    uoff_len: int,
    c_ureq: Any,
    ureq_len: int,
    out_u: Any,
    out_v: Any,
    max_out: int,
) -> int:
    eng = load_blood_engine()
    lib = eng.lib
    c_sh, n_sh = _pack_c_buf(sh_indices, ctypes.c_int32)
    c_w1, n_w1 = _pack_c_buf(ws1_indices, ctypes.c_int32)
    c_w2, n_w2 = _pack_c_buf(ws2_indices, ctypes.c_int32)
    c_w3, n_w3 = _pack_c_buf(ws3_indices, ctypes.c_int32)
    c_rq, n_rq = _pack_c_buf(req_indices, ctypes.c_int32)
    c_fb, n_fb = _pack_c_buf(forb_indices, ctypes.c_int32)
    cnt = int(
        lib.sebbuild_enum_ws_cross_swaps(
            n,
            c_aoff,
            aoff_len,
            c_adst,
            adst_len,
            c_sock,
            n if c_sock is not None else 0,
            c_attr,
            n if c_attr is not None else 0,
            c_imp,
            n if c_imp is not None else 0,
            c_sh,
            n_sh,
            c_w1,
            n_w1,
            c_w2,
            n_w2,
            c_w3,
            n_w3,
            1 if n_w3 > 0 else 0,
            root_idx,
            c_rq,
            n_rq,
            c_fb,
            n_fb,
            c_unodes if n_unl > 0 else None,
            n_unl,
            c_uoff,
            uoff_len,
            c_ureq if ureq_len > 0 else None,
            ureq_len,
            out_u,
            max_out,
            out_v,
            max_out,
        )
    )
    _check_trap(lib, "sebbuild_enum_ws_cross_swaps")
    return cnt


def simulate_ledger_events_blood(cfg: LedgerConfigC, events: Sequence[LedgerEventC]) -> LedgerReportC:
    eng = load_blood_engine()
    lib = eng.lib
    n_ev = len(events)
    if n_ev > 0:
        arr = (LedgerEventC * n_ev)(*events)
        ev_ptr: Any = arr
    else:
        ev_ptr = None
    rep = LedgerReportC()
    rc = int(lib.sebbuild_simulate_ledger_events(ctypes.byref(cfg), ev_ptr, n_ev, ctypes.byref(rep)))
    if rc != 1:
        _check_trap(lib, "sebbuild_simulate_ledger_events")
        raise RuntimeError(f"Blood sebbuild_simulate_ledger_events failed (rc={rc})")
    return rep


def simulate_ailment_events_blood(cfg: AilmentConfigC, events: Sequence[AilmentEventC]) -> AilmentReportC:
    eng = load_blood_engine()
    lib = eng.lib
    n_ev = len(events)
    if n_ev > 0:
        arr = (AilmentEventC * n_ev)(*events)
        ev_ptr: Any = arr
    else:
        ev_ptr = None
    rep = AilmentReportC()
    rc = int(lib.sebbuild_simulate_ailment_events(ctypes.byref(cfg), ev_ptr, n_ev, ctypes.byref(rep)))
    if rc != 1:
        _check_trap(lib, "sebbuild_simulate_ailment_events")
        raise RuntimeError(f"Blood sebbuild_simulate_ailment_events failed (rc={rc})")
    return rep


def compute_defense_max_hits_blood(inp: DefenseInputC) -> DefenseOutputC:
    eng = load_blood_engine()
    lib = eng.lib
    out = DefenseOutputC()
    rc = int(lib.sebbuild_compute_defense_max_hits(ctypes.byref(inp), ctypes.byref(out)))
    if rc != 1:
        _check_trap(lib, "sebbuild_compute_defense_max_hits")
        raise RuntimeError(f"Blood sebbuild_compute_defense_max_hits failed (rc={rc})")
    return out


def estimate_pob2_total_ehp_blood(inp: Pob2EhpInputC) -> float:
    eng = load_blood_engine()
    lib = eng.lib
    out_ehp = ctypes.c_double(0.0)
    rc = int(lib.sebbuild_estimate_pob2_total_ehp(ctypes.byref(inp), ctypes.byref(out_ehp)))
    if rc != 1:
        _check_trap(lib, "sebbuild_estimate_pob2_total_ehp")
        raise RuntimeError(f"Blood sebbuild_estimate_pob2_total_ehp failed (rc={rc})")
    return float(out_ehp.value)


def timeless_eval_seed_blood(
    seed: int,
    version: int,
    slot_idx: int,
    node_ids: Sequence[int],
    weights: Sequence[int],
) -> tuple[int, list[int]]:
    eng = load_blood_engine()
    lib = eng.lib
    nids_p, nids_n = _pack_c_buf(node_ids, ctypes.c_uint32)
    wts_p, wts_n = _pack_c_buf(weights, ctypes.c_uint32)
    out_picks = (ctypes.c_int32 * nids_n)() if nids_n > 0 else None
    out_break = ctypes.c_int32(0)
    rc = int(
        lib.sebbuild_timeless_eval_seed(
            seed,
            version,
            slot_idx,
            nids_p,
            nids_n,
            wts_p,
            wts_n,
            out_picks,
            nids_n,
            ctypes.byref(out_break),
        )
    )
    if rc != 1:
        _check_trap(lib, "sebbuild_timeless_eval_seed")
        raise RuntimeError(f"Blood sebbuild_timeless_eval_seed failed (rc={rc})")
    picks = [int(out_picks[i]) for i in range(nids_n)] if out_picks is not None else []
    return int(out_break.value), picks


def timeless_place_overrides_blood(
    break_val: int,
    hash_base: int,
    key3: int,
    n_cands: int,
    first_hash: int,
    has_second: bool,
    second_hash: int,
) -> tuple[int, int]:
    eng = load_blood_engine()
    lib = eng.lib
    out_first = ctypes.c_int32(-1)
    out_second = ctypes.c_int32(-1)
    rc = int(
        lib.sebbuild_timeless_place_overrides(
            break_val,
            hash_base,
            key3,
            n_cands,
            first_hash,
            1 if has_second else 0,
            second_hash,
            ctypes.byref(out_first),
            ctypes.byref(out_second),
        )
    )
    if rc != 1:
        _check_trap(lib, "sebbuild_timeless_place_overrides")
        raise RuntimeError(f"Blood sebbuild_timeless_place_overrides failed (rc={rc})")
    return int(out_first.value), int(out_second.value)


def timeless_scan_top_seeds_blood(
    version: int,
    slot_idx: int,
    seed_min: int,
    seed_max: int,
    node_ids: Sequence[int],
    weights: Sequence[int],
    pool_scores: Sequence[float],
    top_k: int,
) -> list[tuple[int, float]]:
    eng = load_blood_engine()
    if top_k <= 0:
        return []
    lib = eng.lib
    nids_p, nids_n = _pack_c_buf(node_ids, ctypes.c_uint32)
    wts_p, wts_n = _pack_c_buf(weights, ctypes.c_uint32)
    ps_p, ps_n = _pack_c_buf(pool_scores, ctypes.c_double)
    out_seeds = (ctypes.c_uint32 * top_k)()
    out_scores = (ctypes.c_double * top_k)()
    cnt = int(
        lib.sebbuild_timeless_scan_top_seeds(
            version,
            slot_idx,
            seed_min,
            seed_max,
            nids_p,
            nids_n,
            wts_p,
            wts_n,
            ps_p,
            ps_n,
            top_k,
            out_seeds,
            top_k,
            out_scores,
            top_k,
        )
    )
    _check_trap(lib, "sebbuild_timeless_scan_top_seeds")
    if cnt <= 0:
        return []
    return [(int(out_seeds[i]), float(out_scores[i])) for i in range(cnt)]


def solve_mmkp_mheu_blood(
    n_groups: int,
    num_res: int,
    group_off: Sequence[int],
    cand_val: Sequence[float],
    cand_cost: Sequence[float],
    cand_res_flat: Sequence[float],
    cand_mask: Sequence[int],
    caps: Sequence[float],
    cost_cap: float | None,
    max_iters: int = 200,
) -> tuple[MmkpSingleResultC, list[int]]:
    eng = load_blood_engine()
    lib = eng.lib
    goff_p, goff_n = _pack_c_buf(group_off, ctypes.c_int32)
    cval_p, cval_n = _pack_c_buf(cand_val, ctypes.c_double)
    ccost_p, ccost_n = _pack_c_buf(cand_cost, ctypes.c_double)
    cres_p, cres_n = _pack_c_buf(cand_res_flat, ctypes.c_double)
    cmask_p, cmask_n = _pack_c_buf(cand_mask, ctypes.c_uint64)
    caps_p, caps_n = _pack_c_buf(caps, ctypes.c_double)
    out_indices = (ctypes.c_int32 * n_groups)() if n_groups > 0 else None
    out_res = MmkpSingleResultC()
    rc = int(
        lib.sebbuild_mmkp_solve_mheu(
            n_groups,
            num_res,
            goff_p,
            goff_n,
            cval_p,
            cval_n,
            ccost_p,
            ccost_n,
            cres_p,
            cres_n,
            cmask_p,
            cmask_n,
            caps_p,
            caps_n,
            1 if cost_cap is not None else 0,
            0.0 if cost_cap is None else float(cost_cap),
            max_iters,
            out_indices,
            max(0, n_groups),
            ctypes.byref(out_res),
        )
    )
    if rc != 1:
        _check_trap(lib, "sebbuild_mmkp_solve_mheu")
        raise RuntimeError(f"Blood sebbuild_mmkp_solve_mheu failed (rc={rc})")
    if out_res.status == 1 and out_indices is not None:
        return out_res, [int(out_indices[g]) for g in range(n_groups)]
    return out_res, []


def solve_mmkp_topk_blood(
    n_groups: int,
    num_res: int,
    group_off: Sequence[int],
    cand_val: Sequence[float],
    cand_cost: Sequence[float],
    cand_res_flat: Sequence[float],
    cand_mask: Sequence[int],
    caps: Sequence[float],
    cost_cap: float | None,
    top_k: int,
    min_hamming: int = 0,
    node_limit: int = 200000,
) -> list[tuple[tuple[int, ...], float, float]]:
    eng = load_blood_engine()
    if top_k <= 0:
        return []
    lib = eng.lib
    goff_p, goff_n = _pack_c_buf(group_off, ctypes.c_int32)
    cval_p, cval_n = _pack_c_buf(cand_val, ctypes.c_double)
    ccost_p, ccost_n = _pack_c_buf(cand_cost, ctypes.c_double)
    cres_p, cres_n = _pack_c_buf(cand_res_flat, ctypes.c_double)
    cmask_p, cmask_n = _pack_c_buf(cand_mask, ctypes.c_uint64)
    caps_p, caps_n = _pack_c_buf(caps, ctypes.c_double)
    flat_len = top_k * max(0, n_groups)
    out_indices_flat = (ctypes.c_int32 * flat_len)() if flat_len > 0 else None
    out_values = (ctypes.c_double * top_k)()
    out_costs = (ctypes.c_double * top_k)()
    cnt = int(
        lib.sebbuild_mmkp_solve_topk(
            n_groups,
            num_res,
            goff_p,
            goff_n,
            cval_p,
            cval_n,
            ccost_p,
            ccost_n,
            cres_p,
            cres_n,
            cmask_p,
            cmask_n,
            caps_p,
            caps_n,
            1 if cost_cap is not None else 0,
            0.0 if cost_cap is None else float(cost_cap),
            top_k,
            min_hamming,
            node_limit,
            out_indices_flat,
            flat_len,
            out_values,
            top_k,
            out_costs,
            top_k,
        )
    )
    _check_trap(lib, "sebbuild_mmkp_solve_topk")
    if cnt < 0:
        raise ValueError(f"Blood sebbuild_mmkp_solve_topk invalid arguments (rc={cnt})")
    results: list[tuple[tuple[int, ...], float, float]] = []
    for i in range(cnt):
        if n_groups > 0 and out_indices_flat is not None:
            base = i * n_groups
            idxs = tuple(int(out_indices_flat[base + g]) for g in range(n_groups))
        else:
            idxs = ()
        results.append((idxs, float(out_values[i]), float(out_costs[i])))
    return results


_HERALD_FLAG_MAP: dict[str, int] = {
    "ice": FLAG_CAN_CHILL
    | FLAG_CAN_SHOCK
    | FLAG_CAN_IGNITE
    | FLAG_CAN_BLEED
    | FLAG_CAN_BLIND
    | FLAG_CAN_UNBOUND_FURY
    | FLAG_IS_PLAYER,
    "thunder": FLAG_CAN_CHILL
    | FLAG_CAN_FREEZE
    | FLAG_CAN_IGNITE
    | FLAG_CAN_BLEED
    | FLAG_CAN_BLIND
    | FLAG_CAN_UNBOUND_FURY
    | FLAG_IS_PLAYER,
    "blood": FLAG_CAN_CHILL
    | FLAG_CAN_FREEZE
    | FLAG_CAN_SHOCK
    | FLAG_CAN_IGNITE
    | FLAG_CAN_BLIND
    | FLAG_CAN_UNBOUND_FURY
    | FLAG_IS_PLAYER,
}


def hit_flags_to_bitmask(flags: Any) -> int:
    m = 0
    if flags.can_chill:
        m |= FLAG_CAN_CHILL
    if flags.can_freeze:
        m |= FLAG_CAN_FREEZE
    if flags.can_shock:
        m |= FLAG_CAN_SHOCK
    if flags.can_ignite:
        m |= FLAG_CAN_IGNITE
    if flags.can_bleed:
        m |= FLAG_CAN_BLEED
    if flags.can_blind:
        m |= FLAG_CAN_BLIND
    if flags.can_grant_unbound_fury:
        m |= FLAG_CAN_UNBOUND_FURY
    if flags.is_player:
        m |= FLAG_IS_PLAYER
    return m


def _ail_cfg_from_tracker(tracker: Any) -> AilmentConfigC:
    ib_src = tracker.ice_bite_source_skill
    return AilmentConfigC(
        ailment_threshold=float(tracker.ailment_threshold),
        poise_threshold=float(tracker.poise_threshold),
        boss_poise_mult=float(tracker.boss_poise_mult),
        freeze_buildup_mult=float(tracker.freeze_buildup_mult),
        freeze_dur_mult=float(tracker.freeze_dur_mult),
        chill_dur_mult=float(tracker.chill_dur_mult),
        chill_mag_mult=float(tracker.chill_mag_mult),
        shock_chance_mult=float(tracker.shock_chance_mult),
        shock_val=float(tracker.shock_val),
        ignite_chance_mult=float(tracker.ignite_chance_mult),
        bleed_chance=float(tracker.bleed_chance),
        bleed_mag_mult=float(tracker.bleed_mag_mult),
        bleed_dur_mult=float(tracker.bleed_dur_mult),
        bleed_faster_mult=float(tracker.bleed_faster_mult),
        frozen_cold_taken_add=float(tracker.frozen_cold_taken_add),
        blind_chance_on_hit=float(tracker.blind_chance_on_hit),
        blind_effect_mult=float(tracker.blind_effect_mult),
        blind_dur=float(tracker.blind_dur),
        ignite_dur=float(tracker.ignite_dur),
        shock_dur=float(tracker.shock_dur),
        t_start=0.0,
        t_end=0.0,
        bleed_aggravated=1 if tracker.bleed_aggravated else 0,
        use_unbound=1 if tracker.use_unbound else 0,
        has_ice_bite2=1 if tracker.has_ice_bite2 else 0,
        ice_bite_source_skill_id=-1 if ib_src is None else 1,
        track_echoing=1 if tracker.track_echoing else 0,
        track_crit_8s=1 if tracker.track_crit_8s else 0,
    )


def _ledger_cfg_from_py(ledger: Any) -> LedgerConfigC:
    return LedgerConfigC(
        pool_max=float(ledger.pool_max),
        regen_pool_max=float(ledger.regen_pool_max),
        start_pool=float(ledger.start_pool),
        flat_regen_s=float(ledger.flat_regen_s),
        pct_regen_per_s=float(ledger.pct_regen_per_s),
        regen_rate_mult=float(ledger.regen_rate_mult),
        recovery_rate_mult=float(ledger.recovery_rate_mult),
        has_regen_eff_mult=1 if ledger.regen_eff_mult is not None else 0,
        monster_level=int(ledger.monster_level),
        regen_eff_mult=0.0 if ledger.regen_eff_mult is None else float(ledger.regen_eff_mult),
        non_regen_recovery_s=float(ledger.non_regen_recovery_s),
        drain_s=float(ledger.drain_s),
        flask_rate_s=float(ledger.flask_rate_s),
        leech_pct=float(ledger.leech_pct),
        leech_amount_mult=float(ledger.leech_amount_mult),
        leech_rate_mult=float(ledger.leech_rate_mult),
        instant_leech_frac=float(ledger.instant_leech_frac),
        recoup_duration_s=float(ledger.recoup_duration_s),
        vaal_pact=1 if ledger.vaal_pact else 0,
        _pad=0,
    )


class BloodAilSession:
    """Stateful Blood `AilSession` with reusable ctypes buffers & lazy `AilQueryC` reads."""

    __slots__ = (
        "_ev",
        "_ev_ref",
        "_handle",
        "_has_poison",
        "_has_pushed_ignite",
        "_hs_in",
        "_hs_ref",
        "_ib_src_name",
        "_last_q_t",
        "_last_q_valid",
        "_lib",
        "_q",
        "_q_ref",
        "bleed_chance",
        "ignite_dur",
        "shock_dur",
    )

    def __init__(self, lib: ctypes.CDLL, cfg: AilmentConfigC, ib_src_name: str | None = None) -> None:
        h = int(lib.sebbuild_ail_session_new(ctypes.byref(cfg)))
        if h == 0:
            _check_trap(lib, "sebbuild_ail_session_new")
            raise RuntimeError("Blood sebbuild_ail_session_new returned null handle")
        self._lib = lib
        self._handle = h
        self._has_poison = False
        self._has_pushed_ignite = False
        self._ev = AilmentEventC()
        self._ev_ref = ctypes.byref(self._ev)
        self._q = AilQueryC()
        self._q.freeze_until_t = -1.0
        self._q.chill_until_t = -1.0
        self._q.ice_bite_until_t = -1.0
        self._q_ref = ctypes.byref(self._q)
        self._ib_src_name = ib_src_name
        self._last_q_t = -1e18
        self._last_q_valid = False
        self.shock_dur = float(cfg.shock_dur)
        self.ignite_dur = float(cfg.ignite_dur)
        self.bleed_chance = float(cfg.bleed_chance)

    @property
    def freeze_count(self) -> int:
        return int(self._q.freeze_count)

    @property
    def freeze_until_t(self) -> float:
        return float(self._q.freeze_until_t)

    @property
    def chill_until_t(self) -> float:
        return float(self._q.chill_until_t)

    @property
    def ice_bite_until_t(self) -> float:
        return float(self._q.ice_bite_until_t)

    @property
    def shock_event_count(self) -> int:
        return int(self._q.shock_event_count)

    @property
    def has_shock_events(self) -> bool:
        return bool(self._q.has_shock_events)

    @property
    def has_ignite_events(self) -> bool:
        return bool(self._q.has_ignite_events)

    @property
    def has_bleed_events(self) -> bool:
        return bool(self._q.has_bleed_events)

    @property
    def shock_prob(self) -> float:
        return float(self._q.shock_prob)

    @property
    def ignite_prob(self) -> float:
        return float(self._q.ignite_prob)

    @property
    def bleed_prob(self) -> float:
        return float(self._q.bleed_prob)

    @property
    def bleed_dps(self) -> float:
        return float(self._q.bleed_dps)

    @classmethod
    def from_tracker(cls, tracker: Any) -> BloodAilSession:
        eng = load_blood_engine()
        return cls(eng.lib, _ail_cfg_from_tracker(tracker), ib_src_name=tracker.ice_bite_source_skill)

    def query_at(self, t: float) -> None:
        q = self._q
        if not (q.has_shock_events or q.has_ignite_events or q.has_bleed_events):
            return
        if self._last_q_valid and t == self._last_q_t:
            return
        rc = int(self._lib.sebbuild_ail_session_query(self._handle, t, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_ail_session_query")
            raise RuntimeError(f"Blood sebbuild_ail_session_query failed (rc={rc})")
        self._last_q_t = t
        self._last_q_valid = True

    def on_hit_group_raw(
        self,
        t: float,
        n_hits: int,
        flag_bits: int,
        source_skill_id: int,
        total_dmg: float,
        cold_dmg: float,
        fire_dmg: float,
        light_dmg: float,
        phys_pre_mit_dmg: float,
        p_hit_crit: float,
        bleed_chance_override: float = 0.0,
        ignite_dur_override: float = 0.0,
        fbm_scale: float = 1.0,
        shm_scale: float = 1.0,
    ) -> None:
        ev = self._ev
        ev.kind = AIL_EV_HIT_GROUP
        ev.n_hits = n_hits
        ev.flags = flag_bits
        ev.source_skill_id = source_skill_id
        ev.t = t
        ev.total_dmg = total_dmg
        ev.cold_dmg = cold_dmg
        ev.fire_dmg = fire_dmg
        ev.light_dmg = light_dmg
        ev.phys_pre_mit_dmg = phys_pre_mit_dmg
        ev.p_hit_crit = p_hit_crit
        ev.bleed_chance_override = bleed_chance_override
        ev.ignite_dur_override = ignite_dur_override
        rc = int(
            self._lib.sebbuild_ail_session_hit_group(self._handle, self._ev_ref, fbm_scale, shm_scale, self._q_ref)
        )
        if rc != 1:
            _check_trap(self._lib, "sebbuild_ail_session_hit_group")
            raise RuntimeError(f"Blood sebbuild_ail_session_hit_group failed (rc={rc})")
        self._last_q_t = t
        self._last_q_valid = True

    def on_herald_hit(
        self,
        t: float,
        herald: str,
        *,
        total_dmg: float,
        cold_dmg: float = 0.0,
        fire_dmg: float = 0.0,
        light_dmg: float = 0.0,
        phys_pre_mit_dmg: float = 0.0,
        unb_on: bool = False,
    ) -> None:
        fb = _HERALD_FLAG_MAP[herald] | (FLAG_UNB_ON if unb_on else 0)
        self.on_hit_group_raw(
            t,
            1,
            fb,
            0,
            total_dmg,
            cold_dmg,
            fire_dmg,
            light_dmg,
            phys_pre_mit_dmg,
            0.0,
        )

    def on_shroud_cast(self, t: float, *, applies_blind: bool = True, hits_target: bool = True) -> None:
        ev = self._ev
        ev.kind = AIL_EV_SHROUD_CAST
        ev.n_hits = 0
        ev.flags = (FLAG_SHROUD_BLIND if applies_blind else 0) | (FLAG_SHROUD_HITS if hits_target else 0)
        ev.source_skill_id = 0
        ev.t = t
        ev.total_dmg = 0.0
        ev.cold_dmg = 0.0
        ev.fire_dmg = 0.0
        ev.light_dmg = 0.0
        ev.phys_pre_mit_dmg = 0.0
        ev.p_hit_crit = 0.0
        ev.bleed_chance_override = 0.0
        ev.ignite_dur_override = 0.0
        rc = int(self._lib.sebbuild_ail_session_shroud_cast(self._handle, self._ev_ref, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_ail_session_shroud_cast")
            raise RuntimeError(f"Blood sebbuild_ail_session_shroud_cast failed (rc={rc})")
        self._last_q_t = t
        self._last_q_valid = True

    def finish(self, t_start: float, t_end: float) -> AilmentReportC:
        rep = AilmentReportC()
        rc = int(self._lib.sebbuild_ail_session_finish(self._handle, t_start, t_end, ctypes.byref(rep)))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_ail_session_finish")
            raise RuntimeError(f"Blood sebbuild_ail_session_finish failed (rc={rc})")
        return rep

    def close(self, *, _from_del: bool = False) -> None:
        h = self._handle
        if h != 0:
            drop_fn = getattr(self._lib, "sebbuild_ail_session_drop", None)
            if drop_fn is None:
                self._handle = 0
                return
            rc = int(drop_fn(h))
            if rc == 1:
                self._handle = 0
            elif rc == 0:
                if not _from_del:
                    _check_trap(self._lib, "sebbuild_ail_session_drop")
            elif not _from_del:
                raise RuntimeError(f"Blood sebbuild_ail_session_drop failed (rc={rc}, handle={h})")

    def __del__(self) -> None:
        if getattr(self, "_handle", 0) != 0:
            self.close(_from_del=True)


def eval_hit_core_blood(inp: HitCoreInputC, out: HitCoreOutputC | None = None) -> HitCoreOutputC | None:
    """Evaluate the pure 5-type PoE2 1.0 hit pipeline in native Blood (`max_heap_allocs: 0`)."""
    eng = load_blood_engine()
    res = HitCoreOutputC() if out is None else out
    rc = int(eng.lib.sebbuild_eval_hit_core(ctypes.byref(inp), ctypes.byref(res)))
    if rc != 1:
        _check_trap(eng.lib, "sebbuild_eval_hit_core")
        return None
    return res


class BloodCombatSession:
    """Fused Blood `CombatSession` owning `AilState` + 3 `LedgerState`s + rolling dot windows."""

    __slots__ = (
        "_ail_in",
        "_ail_ref",
        "_burst_cfg",
        "_burst_cfg_ref",
        "_burst_shades",
        "_burst_st",
        "_burst_st_ref",
        "_ev",
        "_ev_ref",
        "_handle",
        "_has_poison",
        "_has_pushed_ignite",
        "_hs_in",
        "_hs_ref",
        "_ib_src_name",
        "_last_q_t",
        "_last_q_valid",
        "_lib",
        "_max_poison_b",
        "_pools_valid",
        "_q",
        "_q_ref",
        "_sus_in",
        "_sus_ref",
        "poison_max_stacks",
    )

    def __init__(self, lib: ctypes.CDLL, cfg: CombatSessionConfigC, ib_src_name: str | None = None) -> None:
        h = int(lib.sebbuild_combat_session_new(ctypes.byref(cfg)))
        if h == 0:
            _check_trap(lib, "sebbuild_combat_session_new")
            raise RuntimeError("Blood sebbuild_combat_session_new returned null handle")
        self._lib = lib
        self._handle = h
        self._has_poison = False
        self._has_pushed_ignite = False
        self._ail_in = CombatAilStepInC()
        self._ail_ref = ctypes.byref(self._ail_in)
        self._burst_cfg = TimelineBurstCfgC()
        self._burst_cfg_ref = ctypes.byref(self._burst_cfg)
        self._burst_st = TimelineBurstStateC()
        self._burst_st_ref = ctypes.byref(self._burst_st)
        self._burst_shades = (ctypes.c_double * BURST_MAX_SHADES)()
        self._sus_in = CombatSustainStepInC()
        self._sus_ref = ctypes.byref(self._sus_in)
        self._hs_in = CombatHeraldSustainInC()
        self._hs_in.do_h4 = 0
        self._hs_ref = ctypes.byref(self._hs_in)
        self._ev = AilmentEventC()
        self._ev_ref = ctypes.byref(self._ev)
        self._q = CombatQueryC()
        self._q.ail.freeze_until_t = -1.0
        self._q.ail.chill_until_t = -1.0
        self._q.ail.ice_bite_until_t = -1.0
        self._q.mana_cur = float(cfg.mana_cfg.start_pool)
        self._q.life_cur = float(cfg.life_cfg.start_pool)
        self._q.self_life_cur = float(cfg.life_cfg.start_pool if cfg.same_life else cfg.self_life_cfg.start_pool)
        self._q_ref = ctypes.byref(self._q)
        self._ib_src_name = ib_src_name
        self._last_q_t = -1e18
        self._last_q_valid = False
        self._pools_valid = True
        self._max_poison_b = -1e9
        self.poison_max_stacks = 1

    @classmethod
    def create(cls, cfg: CombatSessionConfigC, *, ib_src_name: str | None = None) -> BloodCombatSession:
        eng = load_blood_engine()
        return cls(eng.lib, cfg, ib_src_name=ib_src_name)

    @classmethod
    def from_timeline_setup(
        cls,
        tracker: Any,
        mana_ledger: Any,
        life_ledger: Any,
        self_life_ledger: Any,
        *,
        dur_s: float,
        base_life_flat_regen_s: float,
        caustic_mana_life_pct: float,
        reg_mf_rate: float,
        self_life_degen_s: float,
        max_life: float,
        same_life: bool,
        blood_magic: bool,
        has_life_drain: bool,
        has_sac_blood: bool,
        has_berserk: bool,
    ) -> BloodCombatSession:
        eng = load_blood_engine()
        m_cfg = _ledger_cfg_from_py(mana_ledger)
        l_cfg = _ledger_cfg_from_py(life_ledger)
        sl_cfg = l_cfg if same_life else _ledger_cfg_from_py(self_life_ledger)
        cfg = CombatSessionConfigC(
            ail_cfg=_ail_cfg_from_tracker(tracker),
            mana_cfg=m_cfg,
            life_cfg=l_cfg,
            self_life_cfg=sl_cfg,
            dur_s=float(dur_s),
            base_life_flat_regen_s=float(base_life_flat_regen_s),
            caustic_mana_life_pct=float(caustic_mana_life_pct),
            reg_mf_rate=float(reg_mf_rate),
            self_life_degen_s=float(self_life_degen_s),
            max_life=float(max_life),
            same_life=1 if same_life else 0,
            blood_magic=1 if blood_magic else 0,
            has_life_drain=1 if has_life_drain else 0,
            has_sac_blood=1 if has_sac_blood else 0,
            has_berserk=1 if has_berserk else 0,
            _pad=0,
        )
        return cls(eng.lib, cfg, ib_src_name=tracker.ice_bite_source_skill)

    @property
    def mana_cur(self) -> float:
        return float(self._q.mana_cur)

    @property
    def life_cur(self) -> float:
        return float(self._q.life_cur)

    @property
    def self_life_cur(self) -> float:
        return float(self._q.self_life_cur)

    @property
    def active_ignite_dps(self) -> float:
        return float(self._q.active_ignite_dps)

    @property
    def active_poison_dps(self) -> float:
        return float(self._q.active_poison_dps)

    @property
    def prev_freeze_count(self) -> int:
        return int(self._q.prev_freeze_count)

    @property
    def has_active_poison(self) -> bool:
        return bool(self._q.has_active_poison)

    def has_active_poison_at(self, t: float) -> bool:
        return self._max_poison_b > t + 1e-9

    @property
    def freeze_count(self) -> int:
        return int(self._q.ail.freeze_count)

    @property
    def freeze_until_t(self) -> float:
        return float(self._q.ail.freeze_until_t)

    @property
    def chill_until_t(self) -> float:
        return float(self._q.ail.chill_until_t)

    @property
    def ice_bite_until_t(self) -> float:
        return float(self._q.ail.ice_bite_until_t)

    @property
    def shock_event_count(self) -> int:
        return int(self._q.ail.shock_event_count)

    @property
    def has_shock_events(self) -> bool:
        return bool(self._q.ail.has_shock_events)

    @property
    def has_ignite_events(self) -> bool:
        return bool(self._q.ail.has_ignite_events)

    @property
    def has_bleed_events(self) -> bool:
        return bool(self._q.ail.has_bleed_events)

    @property
    def shock_prob(self) -> float:
        return float(self._q.ail.shock_prob)

    @property
    def ignite_prob(self) -> float:
        return float(self._q.ail.ignite_prob)

    @property
    def bleed_prob(self) -> float:
        return float(self._q.ail.bleed_prob)

    @property
    def bleed_dps(self) -> float:
        return float(self._q.ail.bleed_dps)

    def ensure_pools(self, t: float) -> None:
        if not self._pools_valid:
            rc = int(self._lib.sebbuild_combat_session_query(self._handle, t, self._q_ref))
            if rc != 1:
                _check_trap(self._lib, "sebbuild_combat_session_query")
                raise RuntimeError(f"Blood sebbuild_combat_session_query failed (rc={rc})")
            self._last_q_t = t
            self._last_q_valid = True
            self._pools_valid = True

    def query_at(self, t: float) -> None:
        q = self._q.ail
        if self._pools_valid:
            if self._last_q_valid and t == self._last_q_t:
                return
            if not (
                q.has_shock_events
                or q.has_ignite_events
                or q.has_bleed_events
                or self._has_poison
                or self._has_pushed_ignite
            ):
                return
        rc = int(self._lib.sebbuild_combat_session_query(self._handle, t, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_query")
            raise RuntimeError(f"Blood sebbuild_combat_session_query failed (rc={rc})")
        self._last_q_t = t
        self._last_q_valid = True
        self._pools_valid = True

    def step_ail(self, ail_in: CombatAilStepInC) -> None:
        rc = int(self._lib.sebbuild_combat_session_step_ail(self._handle, ctypes.byref(ail_in), self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_ail")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_ail failed (rc={rc})")
        if ail_in.do_poison and ail_in.poison_dps_1 > 0.0:
            self._has_poison = True
            if ail_in.poison_max_stacks > 0:
                self.poison_max_stacks = int(ail_in.poison_max_stacks)
            pb = ail_in.t + ail_in.poison_dur
            self._max_poison_b = max(self._max_poison_b, pb)
        if ail_in.do_ignite and ail_in.ign_dur > 0.0 and ail_in.ign_coeff > 0.0:
            self._has_pushed_ignite = True
        self._last_q_t = float(ail_in.t)
        self._last_q_valid = True
        self._pools_valid = True

    def step_ail_raw(
        self,
        t: float,
        do_ail_hit: int,
        n_ail_hits: int,
        ail_flags: int,
        ail_source_skill_id: int,
        ail_total_dmg: float,
        ail_cold_dmg: float,
        ail_fire_dmg: float,
        ail_light_dmg: float,
        ail_phys_pre_mit_dmg: float,
        ail_p_hit_crit: float,
        ail_ign_dur_ov: float,
        ail_fbm_scale: float,
        ail_shm_scale: float,
        do_ignite: int,
        do_poison: int,
        ign_dur: float,
        ign_coeff: float,
        poison_n_hits: int,
        poison_max_stacks: int,
        poison_dur: float,
        poison_dps_1: float,
    ) -> None:
        a = self._ail_in
        a.t = t
        a.do_ail_hit = do_ail_hit
        a.n_ail_hits = n_ail_hits
        a.ail_flags = ail_flags
        a.ail_source_skill_id = ail_source_skill_id
        a.ail_total_dmg = ail_total_dmg
        a.ail_cold_dmg = ail_cold_dmg
        a.ail_fire_dmg = ail_fire_dmg
        a.ail_light_dmg = ail_light_dmg
        a.ail_phys_pre_mit_dmg = ail_phys_pre_mit_dmg
        a.ail_p_hit_crit = ail_p_hit_crit
        a.ail_ign_dur_ov = ail_ign_dur_ov
        a.ail_fbm_scale = ail_fbm_scale
        a.ail_shm_scale = ail_shm_scale
        a.do_ignite = do_ignite
        a.do_poison = do_poison
        a.ign_dur = ign_dur
        a.ign_coeff = ign_coeff
        a.poison_n_hits = poison_n_hits
        a.poison_max_stacks = poison_max_stacks
        a.poison_dur = poison_dur
        a.poison_dps_1 = poison_dps_1
        rc = int(self._lib.sebbuild_combat_session_step_ail(self._handle, self._ail_ref, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_ail")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_ail failed (rc={rc})")
        if do_poison and poison_dps_1 > 0.0:
            self._has_poison = True
            if poison_max_stacks > 0:
                self.poison_max_stacks = poison_max_stacks
            pb = t + poison_dur
            self._max_poison_b = max(self._max_poison_b, pb)
        if do_ignite and ign_dur > 0.0 and ign_coeff > 0.0:
            self._has_pushed_ignite = True
        self._last_q_t = t
        self._last_q_valid = True
        self._pools_valid = True

    def on_herald_hit(
        self,
        t: float,
        herald: str,
        *,
        total_dmg: float,
        cold_dmg: float = 0.0,
        fire_dmg: float = 0.0,
        light_dmg: float = 0.0,
        phys_pre_mit_dmg: float = 0.0,
        unb_on: bool = False,
    ) -> None:
        fb = _HERALD_FLAG_MAP[herald] | (FLAG_UNB_ON if unb_on else 0)
        self.step_ail_raw(
            t,
            1,
            1,
            fb,
            0,
            total_dmg,
            cold_dmg,
            fire_dmg,
            light_dmg,
            phys_pre_mit_dmg,
            0.0,
            0.0,
            1.0,
            1.0,
            0,
            0,
            0.0,
            0.0,
            0,
            0,
            0.0,
            0.0,
        )

    def step_sustain(self, sus_in: CombatSustainStepInC) -> None:
        rc = int(self._lib.sebbuild_combat_session_step_sustain(self._handle, ctypes.byref(sus_in), self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_sustain")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_sustain failed (rc={rc})")
        self._last_q_t = float(sus_in.t_next)
        self._last_q_valid = True
        self._pools_valid = True

    def step_sustain_raw(
        self,
        t: float,
        t_next: float,
        rage: float,
        base_kill_degen_s: float,
        mana_spend: float,
        life_spend: float,
        waive_mana_shortfall: int,
        n_hits: int,
        extra_self_life_spend: float,
        mana_on_hit_flat: float,
        life_on_hit_flat: float,
        mana_leech_total_hit: float,
        mana_leech_elig: float,
        mana_leech_pct: float,
        do_mana_leech: int,
        do_life_leech: int,
        life_leech_total_hit: float,
        life_leech_elig: float,
        life_leech_pct: float,
    ) -> None:
        u = self._sus_in
        u.t = t
        u.t_next = t_next
        u.rage = rage
        u.base_kill_degen_s = base_kill_degen_s
        u.mana_spend = mana_spend
        u.life_spend = life_spend
        u.waive_mana_shortfall = waive_mana_shortfall
        u.n_hits = n_hits
        u.extra_self_life_spend = extra_self_life_spend
        u.mana_on_hit_flat = mana_on_hit_flat
        u.life_on_hit_flat = life_on_hit_flat
        u.mana_leech_total_hit = mana_leech_total_hit
        u.mana_leech_elig = mana_leech_elig
        u.mana_leech_pct = mana_leech_pct
        u.do_mana_leech = do_mana_leech
        u.do_life_leech = do_life_leech
        u.life_leech_total_hit = life_leech_total_hit
        u.life_leech_elig = life_leech_elig
        u.life_leech_pct = life_leech_pct
        rc = int(self._lib.sebbuild_combat_session_step_sustain(self._handle, self._sus_ref, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_sustain")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_sustain failed (rc={rc})")
        self._last_q_t = t_next
        self._last_q_valid = True
        self._pools_valid = True

    def step_full(self, ail_in: CombatAilStepInC, sus_in: CombatSustainStepInC) -> None:
        rc = int(
            self._lib.sebbuild_combat_session_step_full(
                self._handle, ctypes.byref(ail_in), ctypes.byref(sus_in), self._q_ref
            )
        )
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_full")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_full failed (rc={rc})")
        if ail_in.do_poison and ail_in.poison_dps_1 > 0.0:
            self._has_poison = True
            if ail_in.poison_max_stacks > 0:
                self.poison_max_stacks = int(ail_in.poison_max_stacks)
            pb = ail_in.t + ail_in.poison_dur
            self._max_poison_b = max(self._max_poison_b, pb)
        if ail_in.do_ignite and ail_in.ign_dur > 0.0 and ail_in.ign_coeff > 0.0:
            self._has_pushed_ignite = True
        self._last_q_t = float(ail_in.t)
        self._last_q_valid = True
        self._pools_valid = True

    def step_full_raw(
        self,
        t: float,
        do_ail_hit: int,
        n_ail_hits: int,
        ail_flags: int,
        ail_source_skill_id: int,
        ail_total_dmg: float,
        ail_cold_dmg: float,
        ail_fire_dmg: float,
        ail_light_dmg: float,
        ail_phys_pre_mit_dmg: float,
        ail_p_hit_crit: float,
        ail_ign_dur_ov: float,
        ail_fbm_scale: float,
        ail_shm_scale: float,
        do_ignite: int,
        do_poison: int,
        ign_dur: float,
        ign_coeff: float,
        poison_n_hits: int,
        poison_max_stacks: int,
        poison_dur: float,
        poison_dps_1: float,
        t_next: float,
        rage: float,
        base_kill_degen_s: float,
        mana_spend: float,
        life_spend: float,
        waive_mana_shortfall: int,
        n_hits: int,
        extra_self_life_spend: float,
        mana_on_hit_flat: float,
        life_on_hit_flat: float,
        mana_leech_total_hit: float,
        mana_leech_elig: float,
        mana_leech_pct: float,
        do_mana_leech: int,
        do_life_leech: int,
        life_leech_total_hit: float,
        life_leech_elig: float,
        life_leech_pct: float,
    ) -> None:
        a = self._ail_in
        a.t = t
        a.do_ail_hit = do_ail_hit
        a.n_ail_hits = n_ail_hits
        a.ail_flags = ail_flags
        a.ail_source_skill_id = ail_source_skill_id
        a.ail_total_dmg = ail_total_dmg
        a.ail_cold_dmg = ail_cold_dmg
        a.ail_fire_dmg = ail_fire_dmg
        a.ail_light_dmg = ail_light_dmg
        a.ail_phys_pre_mit_dmg = ail_phys_pre_mit_dmg
        a.ail_p_hit_crit = ail_p_hit_crit
        a.ail_ign_dur_ov = ail_ign_dur_ov
        a.ail_fbm_scale = ail_fbm_scale
        a.ail_shm_scale = ail_shm_scale
        a.do_ignite = do_ignite
        a.do_poison = do_poison
        a.ign_dur = ign_dur
        a.ign_coeff = ign_coeff
        a.poison_n_hits = poison_n_hits
        a.poison_max_stacks = poison_max_stacks
        a.poison_dur = poison_dur
        a.poison_dps_1 = poison_dps_1
        u = self._sus_in
        u.t = t
        u.t_next = t_next
        u.rage = rage
        u.base_kill_degen_s = base_kill_degen_s
        u.mana_spend = mana_spend
        u.life_spend = life_spend
        u.waive_mana_shortfall = waive_mana_shortfall
        u.n_hits = n_hits
        u.extra_self_life_spend = extra_self_life_spend
        u.mana_on_hit_flat = mana_on_hit_flat
        u.life_on_hit_flat = life_on_hit_flat
        u.mana_leech_total_hit = mana_leech_total_hit
        u.mana_leech_elig = mana_leech_elig
        u.mana_leech_pct = mana_leech_pct
        u.do_mana_leech = do_mana_leech
        u.do_life_leech = do_life_leech
        u.life_leech_total_hit = life_leech_total_hit
        u.life_leech_elig = life_leech_elig
        u.life_leech_pct = life_leech_pct
        rc = int(self._lib.sebbuild_combat_session_step_full(self._handle, self._ail_ref, self._sus_ref, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_full")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_full failed (rc={rc})")
        if do_poison and poison_dps_1 > 0.0:
            self._has_poison = True
            if poison_max_stacks > 0:
                self.poison_max_stacks = poison_max_stacks
            pb = t + poison_dur
            self._max_poison_b = max(self._max_poison_b, pb)
        if do_ignite and ign_dur > 0.0 and ign_coeff > 0.0:
            self._has_pushed_ignite = True
        self._last_q_t = t
        self._last_q_valid = True
        self._pools_valid = True

    def spend(self, t: float, mc: float, lc: float, *, waive_mana: bool = False) -> None:
        rc = int(self._lib.sebbuild_combat_session_spend(self._handle, t, mc, lc, 1 if waive_mana else 0))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_spend")
            raise RuntimeError(f"Blood sebbuild_combat_session_spend failed (rc={rc})")
        self._pools_valid = False

    def spend_self_dmg(self, t: float, amt: float) -> None:
        rc = int(self._lib.sebbuild_combat_session_spend_self_dmg(self._handle, t, amt))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_spend_self_dmg")
            raise RuntimeError(f"Blood sebbuild_combat_session_spend_self_dmg failed (rc={rc})")
        self._pools_valid = False

    def advance(self, t_next: float, rage: float = 0.0, base_kill_degen_s: float = 0.0) -> None:
        rc = int(self._lib.sebbuild_combat_session_advance(self._handle, t_next, rage, base_kill_degen_s))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_advance")
            raise RuntimeError(f"Blood sebbuild_combat_session_advance failed (rc={rc})")
        self._pools_valid = False

    def ledger_hit(
        self,
        target_mask: int,
        t: float,
        total_hit: float,
        eligible_hit: float,
        on_hit_flat: float = 0.0,
        *,
        has_lp_ov: bool = False,
        lp_ov: float = 0.0,
    ) -> None:
        rc = int(
            self._lib.sebbuild_combat_session_ledger_hit(
                self._handle, target_mask, t, total_hit, eligible_hit, on_hit_flat, 1 if has_lp_ov else 0, lp_ov
            )
        )
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_ledger_hit")
            raise RuntimeError(f"Blood sebbuild_combat_session_ledger_hit failed (rc={rc})")
        self._pools_valid = False

    def push_ignite(self, a: float, b: float, dps: float) -> None:
        rc = int(self._lib.sebbuild_combat_session_push_ignite(self._handle, a, b, dps))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_push_ignite")
            raise RuntimeError(f"Blood sebbuild_combat_session_push_ignite failed (rc={rc})")
        if dps > 0.0:
            self._has_pushed_ignite = True
            self._last_q_valid = False

    def on_shroud_cast(self, t: float, *, applies_blind: bool = True, hits_target: bool = True) -> None:
        ev = self._ev
        ev.kind = AIL_EV_SHROUD_CAST
        ev.n_hits = 0
        ev.flags = (FLAG_SHROUD_BLIND if applies_blind else 0) | (FLAG_SHROUD_HITS if hits_target else 0)
        ev.source_skill_id = 0
        ev.t = t
        ev.total_dmg = 0.0
        ev.cold_dmg = 0.0
        ev.fire_dmg = 0.0
        ev.light_dmg = 0.0
        ev.phys_pre_mit_dmg = 0.0
        ev.p_hit_crit = 0.0
        ev.bleed_chance_override = 0.0
        ev.ignite_dur_override = 0.0
        rc = int(self._lib.sebbuild_combat_session_shroud_cast(self._handle, self._ev_ref, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_shroud_cast")
            raise RuntimeError(f"Blood sebbuild_combat_session_shroud_cast failed (rc={rc})")
        self._last_q_t = t
        self._last_q_valid = True
        self._pools_valid = True

    def step_herald_sustain_raw(
        self,
        t: float,
        t_next: float,
        rage: float,
        base_kill_degen_s: float,
        mana_spend: float,
        life_spend: float,
        waive_mana_shortfall: int,
        n_hits: int,
        extra_self_life_spend: float,
        mana_on_hit_flat: float,
        life_on_hit_flat: float,
        mana_leech_total_hit: float,
        mana_leech_elig: float,
        mana_leech_pct: float,
        do_mana_leech: int,
        do_life_leech: int,
        life_leech_total_hit: float,
        life_leech_elig: float,
        life_leech_pct: float,
        do_h1: int = 0,
        h1_flags: int = 0,
        h1_total_dmg: float = 0.0,
        h1_cold_dmg: float = 0.0,
        h1_fire_dmg: float = 0.0,
        h1_light_dmg: float = 0.0,
        h1_phys_pre_mit: float = 0.0,
        do_h2: int = 0,
        h2_flags: int = 0,
        h2_total_dmg: float = 0.0,
        h2_cold_dmg: float = 0.0,
        h2_fire_dmg: float = 0.0,
        h2_light_dmg: float = 0.0,
        h2_phys_pre_mit: float = 0.0,
        do_h3: int = 0,
        h3_flags: int = 0,
        h3_total_dmg: float = 0.0,
        h3_cold_dmg: float = 0.0,
        h3_fire_dmg: float = 0.0,
        h3_light_dmg: float = 0.0,
        h3_phys_pre_mit: float = 0.0,
        do_h4: int = 0,
        h4_flags: int = 0,
        h4_total_dmg: float = 0.0,
        h4_cold_dmg: float = 0.0,
        h4_fire_dmg: float = 0.0,
        h4_light_dmg: float = 0.0,
        h4_phys_pre_mit: float = 0.0,
        do_push_ign: int = 0,
        push_ign_a: float = 0.0,
        push_ign_b: float = 0.0,
        push_ign_dps: float = 0.0,
        kill_life_flat: float = 0.0,
        kill_self_life_spend: float = 0.0,
        kill_mana_flat: float = 0.0,
        mrem_kill_globe: float = 0.0,
    ) -> None:
        hs = self._hs_in
        u = hs.sus
        u.t = t
        u.t_next = t_next
        u.rage = rage
        u.base_kill_degen_s = base_kill_degen_s
        u.mana_spend = mana_spend
        u.life_spend = life_spend
        u.waive_mana_shortfall = waive_mana_shortfall
        u.n_hits = n_hits
        u.extra_self_life_spend = extra_self_life_spend
        u.mana_on_hit_flat = mana_on_hit_flat
        u.life_on_hit_flat = life_on_hit_flat
        u.mana_leech_total_hit = mana_leech_total_hit
        u.mana_leech_elig = mana_leech_elig
        u.mana_leech_pct = mana_leech_pct
        u.do_mana_leech = do_mana_leech
        u.do_life_leech = do_life_leech
        u.life_leech_total_hit = life_leech_total_hit
        u.life_leech_elig = life_leech_elig
        u.life_leech_pct = life_leech_pct
        hs.do_h1 = do_h1
        if do_h1:
            hs.h1_flags = h1_flags
            hs.h1_total_dmg = h1_total_dmg
            hs.h1_cold_dmg = h1_cold_dmg
            hs.h1_fire_dmg = h1_fire_dmg
            hs.h1_light_dmg = h1_light_dmg
            hs.h1_phys_pre_mit = h1_phys_pre_mit
        hs.do_h2 = do_h2
        if do_h2:
            hs.h2_flags = h2_flags
            hs.h2_total_dmg = h2_total_dmg
            hs.h2_cold_dmg = h2_cold_dmg
            hs.h2_fire_dmg = h2_fire_dmg
            hs.h2_light_dmg = h2_light_dmg
            hs.h2_phys_pre_mit = h2_phys_pre_mit
        hs.do_h3 = do_h3
        if do_h3:
            hs.h3_flags = h3_flags
            hs.h3_total_dmg = h3_total_dmg
            hs.h3_cold_dmg = h3_cold_dmg
            hs.h3_fire_dmg = h3_fire_dmg
            hs.h3_light_dmg = h3_light_dmg
            hs.h3_phys_pre_mit = h3_phys_pre_mit
        hs.do_h4 = do_h4
        if do_h4:
            hs.h4_flags = h4_flags
            hs.h4_total_dmg = h4_total_dmg
            hs.h4_cold_dmg = h4_cold_dmg
            hs.h4_fire_dmg = h4_fire_dmg
            hs.h4_light_dmg = h4_light_dmg
            hs.h4_phys_pre_mit = h4_phys_pre_mit
        hs.do_push_ign = do_push_ign
        if do_push_ign:
            hs.push_ign_a = push_ign_a
            hs.push_ign_b = push_ign_b
            hs.push_ign_dps = push_ign_dps
        hs.kill_life_flat = kill_life_flat
        hs.kill_self_life_spend = kill_self_life_spend
        hs.kill_mana_flat = kill_mana_flat
        hs.mrem_kill_globe = mrem_kill_globe
        rc = int(self._lib.sebbuild_combat_session_step_herald_sustain(self._handle, self._hs_ref, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_herald_sustain")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_herald_sustain failed (rc={rc})")
        if do_push_ign and push_ign_dps > 0.0:
            self._has_pushed_ignite = True
        self._last_q_t = t_next
        self._last_q_valid = True
        self._pools_valid = True

    def step_herald_sustain_buf(
        self,
        t: float,
        t_next: float,
        rage: float,
        base_kill_degen_s: float,
        mana_spend: float,
        life_spend: float,
        waive_mana_shortfall: int,
        n_hits: int,
        extra_self_life_spend: float,
        mana_on_hit_flat: float,
        life_on_hit_flat: float,
        mana_leech_total_hit: float,
        mana_leech_elig: float,
        mana_leech_pct: float,
        do_mana_leech: int,
        do_life_leech: int,
        life_leech_total_hit: float,
        life_leech_elig: float,
        life_leech_pct: float,
        hs_buf: list[Any],
    ) -> None:
        hs = self._hs_in
        u = hs.sus
        u.t = t
        u.t_next = t_next
        u.rage = rage
        u.base_kill_degen_s = base_kill_degen_s
        u.mana_spend = mana_spend
        u.life_spend = life_spend
        u.waive_mana_shortfall = waive_mana_shortfall
        u.n_hits = n_hits
        u.extra_self_life_spend = extra_self_life_spend
        u.mana_on_hit_flat = mana_on_hit_flat
        u.life_on_hit_flat = life_on_hit_flat
        u.mana_leech_total_hit = mana_leech_total_hit
        u.mana_leech_elig = mana_leech_elig
        u.mana_leech_pct = mana_leech_pct
        u.do_mana_leech = do_mana_leech
        u.do_life_leech = do_life_leech
        u.life_leech_total_hit = life_leech_total_hit
        u.life_leech_elig = life_leech_elig
        u.life_leech_pct = life_leech_pct
        hs.do_h4 = 0
        d1 = hs_buf[1]
        hs.do_h1 = d1
        if d1:
            hs.h1_flags = hs_buf[2]
            hs.h1_total_dmg = hs_buf[3]
            hs.h1_cold_dmg = 0.0
            hs.h1_fire_dmg = 0.0
            hs.h1_light_dmg = hs_buf[4]
            hs.h1_phys_pre_mit = 0.0
            hs_buf[1] = 0
            hs_buf[2] = 0
            hs_buf[3] = 0.0
            hs_buf[4] = 0.0
        d2 = hs_buf[9]
        hs.do_h2 = d2
        if d2:
            hs.h2_flags = hs_buf[10]
            hs.h2_total_dmg = hs_buf[11]
            hs.h2_cold_dmg = 0.0
            hs.h2_fire_dmg = 0.0
            hs.h2_light_dmg = 0.0
            hs.h2_phys_pre_mit = hs_buf[12]
            hs_buf[9] = 0
            hs_buf[10] = 0
            hs_buf[11] = 0.0
            hs_buf[12] = 0.0
        d3 = hs_buf[13]
        hs.do_h3 = d3
        if d3:
            hs.h3_flags = hs_buf[14]
            hs.h3_total_dmg = hs_buf[15]
            hs.h3_cold_dmg = hs_buf[16]
            hs.h3_fire_dmg = 0.0
            hs.h3_light_dmg = 0.0
            hs.h3_phys_pre_mit = 0.0
            hs_buf[13] = 0
            hs_buf[14] = 0
            hs_buf[15] = 0.0
            hs_buf[16] = 0.0
        d_ign = hs_buf[17]
        hs.do_push_ign = d_ign
        ign_dps = 0.0
        if d_ign:
            hs.push_ign_a = hs_buf[18]
            hs.push_ign_b = hs_buf[19]
            ign_dps = hs_buf[20]
            hs.push_ign_dps = ign_dps
            hs_buf[17] = 0
            hs_buf[18] = 0.0
            hs_buf[19] = 0.0
            hs_buf[20] = 0.0
        hs.kill_life_flat = hs_buf[5]
        hs.kill_self_life_spend = hs_buf[6]
        hs.kill_mana_flat = hs_buf[7]
        hs.mrem_kill_globe = hs_buf[8]
        if hs_buf[5]:
            hs_buf[5] = 0.0
        if hs_buf[6]:
            hs_buf[6] = 0.0
        if hs_buf[7]:
            hs_buf[7] = 0.0
        if hs_buf[8]:
            hs_buf[8] = 0.0
        hs_buf[0] = 0
        rc = int(self._lib.sebbuild_combat_session_step_herald_sustain(self._handle, self._hs_ref, self._q_ref))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_step_herald_sustain")
            raise RuntimeError(f"Blood sebbuild_combat_session_step_herald_sustain failed (rc={rc})")
        if d_ign and ign_dps > 0.0:
            self._has_pushed_ignite = True
        self._last_q_t = t_next
        self._last_q_valid = True
        self._pools_valid = True

    def reset_burst_buffers(self) -> None:
        """Zero-clear reusable burst cfg, state, and shades buffers cleanly."""
        ctypes.memset(ctypes.byref(self._burst_cfg), 0, ctypes.sizeof(self._burst_cfg))
        ctypes.memset(ctypes.byref(self._burst_st), 0, ctypes.sizeof(self._burst_st))
        ctypes.memset(ctypes.byref(self._burst_shades), 0, ctypes.sizeof(self._burst_shades))

    def run_burst(
        self,
        cfg: TimelineBurstCfgC | None = None,
        st: TimelineBurstStateC | None = None,
        shades_buf: Any | None = None,
    ) -> CombatQueryC:
        c_cfg = self._burst_cfg if cfg is None else cfg
        c_st = self._burst_st if st is None else st
        c_sh = self._burst_shades if shades_buf is None else shades_buf
        c_cfg_ref = self._burst_cfg_ref if cfg is None else ctypes.byref(cfg)
        c_st_ref = self._burst_st_ref if st is None else ctypes.byref(st)
        rc = int(
            self._lib.sebbuild_combat_session_run_burst(
                self._handle, c_cfg_ref, c_st_ref, c_sh, BURST_MAX_SHADES, self._q_ref
            )
        )
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_run_burst")
            raise RuntimeError(f"Blood sebbuild_combat_session_run_burst failed (rc={rc})")
        if c_st.steps_run > 0:
            self._pools_valid = True
            self._last_q_valid = False
            if (c_cfg.flags & BF_DO_POISON) and c_cfg.poison_ch > 0.0:
                self._has_poison = True
                if c_cfg.poison_max_stacks > 0:
                    self.poison_max_stacks = int(c_cfg.poison_max_stacks)
                if self._q.has_active_poison:
                    self._max_poison_b = max(self._max_poison_b, float(self._q.max_poison_expiry))
                else:
                    self._max_poison_b = -1e9
            if (c_cfg.flags & BF_DO_IGNITE) and (self._q.ail.has_ignite_events or self._q.active_ignite_dps > 0.0):
                self._has_pushed_ignite = True
        return self._q

    def finish(self, dur_s: float) -> CombatFinishC:
        rep = CombatFinishC()
        rc = int(self._lib.sebbuild_combat_session_finish(self._handle, dur_s, ctypes.byref(rep)))
        if rc != 1:
            _check_trap(self._lib, "sebbuild_combat_session_finish")
            raise RuntimeError(f"Blood sebbuild_combat_session_finish failed (rc={rc})")
        return rep

    def close(self, *, _from_del: bool = False) -> None:
        h = self._handle
        if h != 0:
            drop_fn = getattr(self._lib, "sebbuild_combat_session_drop", None)
            if drop_fn is None:
                self._handle = 0
                return
            rc = int(drop_fn(h))
            if rc == 1:
                self._handle = 0
            elif rc == 0:
                if not _from_del:
                    _check_trap(self._lib, "sebbuild_combat_session_drop")
            elif not _from_del:
                raise RuntimeError(f"Blood sebbuild_combat_session_drop failed (rc={rc}, handle={h})")

    def __del__(self) -> None:
        if getattr(self, "_handle", 0) != 0:
            self.close(_from_del=True)
