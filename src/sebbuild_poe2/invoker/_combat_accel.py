"""On-demand C++17 whole-loop combat accelerator for Invoker (`invoker/sim.py`)."""

from __future__ import annotations

import ctypes
import hashlib
import os
import random
import shutil
import subprocess
import threading
import warnings
from collections import defaultdict
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import sustain_combat as sc

_ACCEL_SRC = Path(__file__).resolve().with_name("_combat_accel.cpp")
_ACCEL_LIB: ctypes.CDLL | None = None
_ACCEL_TRIED = False
_ACCEL_LOCK = threading.Lock()
_USE_COMPENSATED_SUM = sum([1.0, 1e-16, 1e-16]) != 1.0

_SKILL_KEYS: tuple[str, ...] = (
    "whispers",
    "eclipse",
    "shroud",
    "despair",
    "unbound_avatar",
    "shadow_assault",
    "elemental_expression",
)
_UP_KEYS: tuple[str, ...] = (
    "biting_frost",
    "agile_rec",
    "crashing_wave",
    "vile_wounds",
    "echoing_frost",
    "echoing_thunder",
    "echoing_flames",
    "blind",
    "blind_on_hit",
    "blind_shroud",
    "bleed",
)

_LEECH_RES_MOD_82 = max(1.0 - mech.monster_leech_resistance(82), 0.0)


class SaSlot(ctypes.Structure):
    _fields_ = [
        ("valid", ctypes.c_int32),
        ("is_lucky", ctypes.c_int32),
        ("p_min", ctypes.c_double),
        ("p_max", ctypes.c_double),
        ("f_min", ctypes.c_double),
        ("f_max", ctypes.c_double),
        ("c_min", ctypes.c_double),
        ("c_max", ctypes.c_double),
        ("l_min", ctypes.c_double),
        ("l_max", ctypes.c_double),
        ("ch_min", ctypes.c_double),
        ("ch_max", ctypes.c_double),
        ("mf_p", ctypes.c_double),
        ("mf_f", ctypes.c_double),
        ("mf_c", ctypes.c_double),
        ("mf_l", ctypes.c_double),
        ("mf_ch", ctypes.c_double),
        ("p_crit", ctypes.c_double),
        ("g_more", ctypes.c_double),
        ("g_fl", ctypes.c_double),
        ("g_c", ctypes.c_double),
        ("ib_p", ctypes.c_double),
        ("ib_f", ctypes.c_double),
        ("ib_c", ctypes.c_double),
        ("ib_l", ctypes.c_double),
        ("ib_ch", ctypes.c_double),
        ("enemy_ar", ctypes.c_double),
        ("unmit_f", ctypes.c_double),
        ("cr_hm", ctypes.c_double),
        ("cr_sf", ctypes.c_double),
    ]


class EeBranch(ctypes.Structure):
    _fields_ = [
        ("weight", ctypes.c_double),
        ("ad_mult", ctypes.c_double),
        ("base_inc_c", ctypes.c_double),
        ("r_min", ctypes.c_double * 5),
        ("r_max", ctypes.c_double * 5),
    ]


_SA_SLOT_ARRAY = SaSlot * 256
_EE_BRANCH_ARRAY = EeBranch * 3


class BossLoopInput(ctypes.Structure):
    _fields_ = [
        ("freeze_dmg_scale", ctypes.c_double),
        ("chill_eff_frac", ctypes.c_double),
        ("chill_min_mag", ctypes.c_double),
        ("shock_chance_mult_c", ctypes.c_double),
        ("ignite_chance_mult_c", ctypes.c_double),
        ("flam_dur_s", ctypes.c_double),
        ("bleed_base_dps_frac", ctypes.c_double),
        ("bleed_dur_monster_s", ctypes.c_double),
        ("bleed_aggravated_mult", ctypes.c_double),
        ("blind_less_ev_acc_frac", ctypes.c_double),
        ("leech_hit_cap", ctypes.c_double),
        ("leech_res_mod", ctypes.c_double),
        ("scenario_hp_arbiter", ctypes.c_double),
        ("scenario_hp_uber", ctypes.c_double),
        ("despair_apply_delay_s", ctypes.c_double),
        ("unbound_more_ele", ctypes.c_double),
        ("base_mana_regen_pct_per_s", ctypes.c_double),
        ("ailment_threshold", ctypes.c_double),
        ("poise_threshold", ctypes.c_double),
        ("boss_poise_mult", ctypes.c_double),
        ("freeze_buildup_mult", ctypes.c_double),
        ("freeze_dur_mult", ctypes.c_double),
        ("chill_dur_mult", ctypes.c_double),
        ("chill_mag_mult", ctypes.c_double),
        ("shock_chance_mult", ctypes.c_double),
        ("shock_val", ctypes.c_double),
        ("frozen_cold_taken_add", ctypes.c_double),
        ("blind_chance_on_hit", ctypes.c_double),
        ("blind_effect_mult", ctypes.c_double),
        ("harness_inc_per_ailment", ctypes.c_double),
        ("use_unbound", ctypes.c_int32),
        ("has_ice_bite2", ctypes.c_int32),
        ("has_harness", ctypes.c_int32),
        ("track_echoing", ctypes.c_int32),
        ("track_crit_8s", ctypes.c_int32),
        ("sa_can_ailment", ctypes.c_int32),
        ("mana_max", ctypes.c_double),
        ("tot_mreg_pct", ctypes.c_double),
        ("tot_mreg_pct_base", ctypes.c_double),
        ("mreg_not_low_extra", ctypes.c_double),
        ("mreg_shock_extra", ctypes.c_double),
        ("regen_mult_high", ctypes.c_double),
        ("regen_mult_low", ctypes.c_double),
        ("flask_rate_high", ctypes.c_double),
        ("flask_rate_low", ctypes.c_double),
        ("lav_base_mps", ctypes.c_double),
        ("flask_rec_inc_tot", ctypes.c_double),
        ("keystone_mana_rec_mult", ctypes.c_double),
        ("leech_frac", ctypes.c_double),
        ("leech_amount_mult", ctypes.c_double),
        ("instant_leech_frac", ctypes.c_double),
        ("has_celestial", ctypes.c_int32),
        ("sim_dur", ctypes.c_double),
        ("steady_start", ctypes.c_double),
        ("empty_start", ctypes.c_int32),
        ("skip_uptimes", ctypes.c_int32),
        ("skip_diagnostics", ctypes.c_int32),
        ("ttk_22m_only", ctypes.c_int32),
        ("compensated_sum", ctypes.c_int32),
        ("max_dark", ctypes.c_double),
        ("eff_dark", ctypes.c_double),
        ("dark_more", ctypes.c_double),
        ("glory_gen_mult", ctypes.c_double),
        ("ecl_grace_s", ctypes.c_double),
        ("ecl_drain_base_s", ctypes.c_double),
        ("ecl_cost", ctypes.c_double),
        ("t_ecl_cast", ctypes.c_double),
        ("ecl_retain_pct_int", ctypes.c_int32),
        ("has_glorious_ant", ctypes.c_int32),
        ("has_dark_torture", ctypes.c_int32),
        ("whisp_emp_per_cast", ctypes.c_int32),
        ("whisp_charge_step", ctypes.c_double),
        ("whisp_cost", ctypes.c_double),
        ("t_whisp_cast", ctypes.c_double),
        ("whisp_cd_s", ctypes.c_double),
        ("whisp_on_cooldown", ctypes.c_int32),
        ("shroud_cost", ctypes.c_double),
        ("shroud_cd", ctypes.c_double),
        ("shroud_shade_dur", ctypes.c_double),
        ("shroud_rapid_attacks", ctypes.c_int32),
        ("shroud_blinds", ctypes.c_int32),
        ("shroud_in_hit_range", ctypes.c_int32),
        ("shroud_volatile_hit", ctypes.c_double),
        ("sa_volatile_hit", ctypes.c_double),
        ("use_despair", ctypes.c_int32),
        ("despair_active_lv", ctypes.c_int32),
        ("despair_cost", ctypes.c_double),
        ("despair_cast_dt", ctypes.c_double),
        ("despair_dur_s", ctypes.c_double),
        ("chayula_grasp_of_void", ctypes.c_int32),
        ("void_ill_cd", ctypes.c_double),
        ("her_decl_active", ctypes.c_int32),
        ("inf_shades", ctypes.c_int32),
        ("shades_total", ctypes.c_int32),
        ("shade_dur", ctypes.c_double),
        ("unb_dur", ctypes.c_double),
        ("unb_cd_s", ctypes.c_double),
        ("has_crescendo2", ctypes.c_int32),
        ("has_anc_crescendo", ctypes.c_int32),
        ("sa_heavy_swing", ctypes.c_int32),
        ("sa_ele_confl", ctypes.c_int32),
        ("sa_execute2", ctypes.c_int32),
        ("sa_execute3", ctypes.c_int32),
        ("sa_tul_stillness", ctypes.c_int32),
        ("has_aof_ks", ctypes.c_int32),
        ("has_frozen_gft", ctypes.c_int32),
        ("sa_has_ib2", ctypes.c_int32),
        ("chayula_sap_of_nightmares", ctypes.c_int32),
        ("sa_cost", ctypes.c_double),
        ("base_sa_aps", ctypes.c_double),
        ("inc_as_base", ctypes.c_double),
        ("inc_as_base_sup", ctypes.c_double),
        ("as_not_low_mana", ctypes.c_double),
        ("attack_speed_boss", ctypes.c_double),
        ("sa_as_more_mult", ctypes.c_double),
        ("archon_avg_more_pc", ctypes.c_double),
        ("sa_execute2_ss_mult", ctypes.c_double),
        ("sa_execute3_ss_mult", ctypes.c_double),
        ("sa_execute3_player_mult", ctypes.c_double),
        ("ll_hit_m", ctypes.c_double),
        ("ll_crit_m", ctypes.c_double),
        ("ll_hit_ss_mult", ctypes.c_double),
        ("ll_crit_ss_mult", ctypes.c_double),
        ("cond_inc_static", ctypes.c_double),
        ("w_crit8", ctypes.c_double),
        ("w_ail", ctypes.c_double),
        ("w_blind", ctypes.c_double),
        ("need_echoing", ctypes.c_int32),
        ("w_ech_ch", ctypes.c_double),
        ("w_ech_sh", ctypes.c_double),
        ("w_ech_ig", ctypes.c_double),
        ("hit_chance", ctypes.c_double),
        ("blind_hit_ratio", ctypes.c_double),
        ("use_attrition", ctypes.c_int32),
        ("attrition_max_pct", ctypes.c_double),
        ("attrition_cull_s", ctypes.c_double),
        ("hr_active", ctypes.c_int32),
        ("hr_cd_s", ctypes.c_double),
        ("toc_c", ctypes.c_double),
        ("toc_f", ctypes.c_double),
        ("toc_l", ctypes.c_double),
        ("use_ee", ctypes.c_int32),
        ("ee_no_ailments", ctypes.c_int32),
        ("ee_cd_s", ctypes.c_double),
        ("ee_cost", ctypes.c_double),
        ("ee_life_cost", ctypes.c_double),
        ("ee_more_ele_base", ctypes.c_double),
        ("ee_g_more_boss", ctypes.c_double),
        ("ee_enemy_ar", ctypes.c_double),
        ("ee_p_c", ctypes.c_double),
        ("ee_mf_p", ctypes.c_double),
        ("ee_mf_f", ctypes.c_double),
        ("ee_mf_c", ctypes.c_double),
        ("ee_mf_l", ctypes.c_double),
        ("ee_mf_ch", ctypes.c_double),
        ("ee_mf_p_emp", ctypes.c_double),
        ("ee_mf_f_emp", ctypes.c_double),
        ("ee_mf_c_emp", ctypes.c_double),
        ("ee_mf_l_emp", ctypes.c_double),
        ("ee_mf_ch_emp", ctypes.c_double),
        ("ee_unmit_f", ctypes.c_double),
        ("ee_cr_hm", ctypes.c_double),
        ("ee_cr_sf", ctypes.c_double),
        ("agg_inc_phys", ctypes.c_double),
        ("agg_inc_fire_all", ctypes.c_double),
        ("agg_inc_cold_all", ctypes.c_double),
        ("agg_inc_light_all", ctypes.c_double),
        ("agg_inc_chaos", ctypes.c_double),
        ("n_ee_branches", ctypes.c_int32),
        ("n_ee_branches_emp", ctypes.c_int32),
        ("sa_slots", ctypes.POINTER(SaSlot)),
        ("ee_branches", ctypes.POINTER(EeBranch)),
        ("ee_branches_emp", ctypes.POINTER(EeBranch)),
        # P0/P1 Deep Skills & Ascendancy Extensions
        ("boss_skill_mode", ctypes.c_int32),
        ("stealth_blocked_by_minion", ctypes.c_int32),
        ("use_wb_glory_battery", ctypes.c_int32),
        ("use_blade_vortex", ctypes.c_int32),
        ("use_ethereal_knives", ctypes.c_int32),
        ("use_shadow_extraction", ctypes.c_int32),
        ("use_hollow_form", ctypes.c_int32),
        ("fidelio_curtain_call", ctypes.c_int32),
        ("gloomform_presence_blind", ctypes.c_int32),
        ("ho_chayula_active", ctypes.c_int32),
        ("hoc_decay_per_hit", ctypes.c_double),
        ("hoc_dmg_per_decay_boss", ctypes.c_double),
        ("wrath_cycle_s", ctypes.c_double),
        ("bon_boss_dt", ctypes.c_double),
        ("bon_boss_cost", ctypes.c_double),
        ("bon_boss_hit", ctypes.c_double),
        ("wb_boss_dt", ctypes.c_double),
        ("wb_boss_cost", ctypes.c_double),
        ("wb_boss_hits_norm", ctypes.c_int32),
        ("wb_boss_hits_amb", ctypes.c_int32),
        ("wb_boss_hit_1", ctypes.c_double),
        ("wb_impale_stored_1", ctypes.c_double),
        ("wb_impales_per_hit", ctypes.c_int32),
        ("bv_extract_dt", ctypes.c_double),
        ("bv_extract_mana", ctypes.c_double),
        ("bv_max_hits_boss", ctypes.c_double),
        ("bv_extract_hit", ctypes.c_double),
        ("bv_blade_hit", ctypes.c_double),
        ("bv_blade_hit_spectral", ctypes.c_double),
        ("ek_dt", ctypes.c_double),
        ("ek_cost", ctypes.c_double),
        ("ek_boss_hits", ctypes.c_int32),
        ("ek_spectral_stored_1", ctypes.c_double),
        ("se_dt", ctypes.c_double),
        ("se_cost", ctypes.c_double),
        ("se_spin_hit", ctypes.c_double),
        ("se_backstab_hit", ctypes.c_double),
        ("se_grasp_hit", ctypes.c_double),
        ("impale_phys_mit_factor", ctypes.c_double),
        ("impale_chaos_mit_factor", ctypes.c_double),
        ("sa_impales_per_hit", ctypes.c_int32),
        ("sa_impale_stored_1", ctypes.c_double),
        # CoEA / CoC Meta Comet discrete boss loop fields
        ("meta_mode_id", ctypes.c_int32),
        ("meta_boss_power", ctypes.c_double),
        ("meta_energy_mult", ctypes.c_double),
        ("meta_comet_single_cost", ctypes.c_double),
        ("meta_comet_boss_hit", ctypes.c_double),
        ("meta_ignite_unmit_mult", ctypes.c_double),
        ("meta_coc_crit_ratio_norm", ctypes.c_double),
        ("meta_coc_crit_ratio_amb", ctypes.c_double),
        ("meta_sa_can_ail", ctypes.c_int32),
        # Oisin's Oath, Breachlord's Rift, Weaving Fire + Blackflame
        ("sa_oisins_oath", ctypes.c_int32),
        ("sa_breachlords_rift", ctypes.c_int32),
        ("fully_broken_dur_s", ctypes.c_double),
        ("fully_broken_taken_inc", ctypes.c_double),
        ("ring_blackflame", ctypes.c_int32),
        ("ignite_dot_on", ctypes.c_int32),
        ("eff_ignite_dur_s", ctypes.c_double),
        ("ignite_mag_mult", ctypes.c_double),
        ("ignite_res_mult", ctypes.c_double),
        ("rm_ch_boss_dot", ctypes.c_double),
        ("hoc_rm_boss", ctypes.c_double),
        ("wp_freq_s", ctypes.c_double),
        ("wp_dur_s", ctypes.c_double),
        ("wither_rate_s", ctypes.c_double),
        # Mana Remnants, charge-limited Ultimate Mana Flask, and Blazing Critical
        ("mr_active", ctypes.c_int32),
        ("mr_gain_per_spawn", ctypes.c_double),
        ("mr_crit_cd_s", ctypes.c_double),
        ("mr_overflow_mult", ctypes.c_double),
        ("reg_flask_active", ctypes.c_int32),
        ("reg_flask_max_charges", ctypes.c_double),
        ("reg_flask_use_charges", ctypes.c_double),
        ("reg_flask_dur_s", ctypes.c_double),
        ("reg_flask_passive_cps", ctypes.c_double),
        ("reg_flask_mps", ctypes.c_double),
        ("shroud_blazing_crit", ctypes.c_int32),
        ("shroud_crit_p", ctypes.c_double),
        ("n_ee_branches_blaz", ctypes.c_int32),
        ("n_ee_branches_emp_blaz", ctypes.c_int32),
        ("ee_branches_blaz", ctypes.POINTER(EeBranch)),
        ("ee_branches_emp_blaz", ctypes.POINTER(EeBranch)),
        ("shock_dur_mult", ctypes.c_double),
        ("shock_val_crit", ctypes.c_double),
        ("boss_open_norm_m", ctypes.c_double),
        ("boss_open_amb_m", ctypes.c_double),
        ("boss_open_ss_norm_m", ctypes.c_double),
        ("boss_open_ss_amb_m", ctypes.c_double),
        ("create_chilled_ground_on_freeze", ctypes.c_int32),
        ("create_shocked_ground_on_shock", ctypes.c_int32),
        ("ignite_chance_mult", ctypes.c_double),
        ("w_chilled", ctypes.c_double),
        ("w_shocked", ctypes.c_double),
        ("w_frozen", ctypes.c_double),
        ("w_ignited", ctypes.c_double),
        ("p_lucky_other", ctypes.c_double),
        ("p_lucky_light", ctypes.c_double),
    ]


class BossLoopOutput(ctypes.Structure):
    _fields_ = [
        ("ss_dmg_tot", ctypes.c_double),
        ("ss_dmg_player", ctypes.c_double),
        ("ss_dmg_shades", ctypes.c_double),
        ("ss_dmg_player_ecl", ctypes.c_double),
        ("ss_dmg_shades_ecl", ctypes.c_double),
        ("ss_dmg_player_norm", ctypes.c_double),
        ("ss_dmg_shades_norm", ctypes.c_double),
        ("ss_dmg_ecl", ctypes.c_double),
        ("ss_dmg_norm", ctypes.c_double),
        ("ss_dmg_ee", ctypes.c_double),
        ("ss_dmg_vol_shades", ctypes.c_double),
        ("ss_vol_shades_procs", ctypes.c_int32),
        ("ss_player_swings", ctypes.c_int32),
        ("ss_final_strikes", ctypes.c_int32),
        ("ss_shade_dash_echoes", ctypes.c_int32),
        ("ss_shade_hits", ctypes.c_int32),
        ("ss_active_shades_w", ctypes.c_double),
        ("ss_time_ecl", ctypes.c_double),
        ("ss_time_norm", ctypes.c_double),
        ("ss_time_unb", ctypes.c_double),
        ("ss_chakra_time", ctypes.c_double),
        ("ss_chakra_ecl_time", ctypes.c_double),
        ("ss_chakra_norm_time", ctypes.c_double),
        ("ss_shock_rec_time", ctypes.c_double),
        ("ss_mana_spend_ecl", ctypes.c_double),
        ("ss_mana_spend_norm", ctypes.c_double),
        ("ss_ee_life_spend", ctypes.c_double),
        ("ss_aps_sum", ctypes.c_double),
        ("ss_aps_w", ctypes.c_double),
        ("ss_whisp_casts", ctypes.c_int32),
        ("ss_whisp_emp_attacks", ctypes.c_double),
        ("ss_whisp_emp_ee_triggers", ctypes.c_double),
        ("ss_hr_triggers", ctypes.c_double),
        ("ss_leech_0", ctypes.c_double),
        ("ss_leech_1", ctypes.c_double),
        ("cum_dmg_from_0", ctypes.c_double),
        ("ttk_5m", ctypes.c_double),
        ("ttk_22m", ctypes.c_double),
        ("opener_ecl_dmg", ctypes.c_double),
        ("opener_ecl_t", ctypes.c_double),
        ("ecl_cycle_count", ctypes.c_int32),
        ("ail_ss_freezes", ctypes.c_int32),
        ("paid_casts", ctypes.c_int32 * 7),
        ("failed_casts", ctypes.c_int32 * 7),
        ("mana_spend_by_skill", ctypes.c_double * 7),
        ("spend_touched_mask", ctypes.c_uint32),
        ("up_acc", ctypes.c_double * 11),
        ("ml_pool_max", ctypes.c_double),
        ("ml_cur", ctypes.c_double),
        ("ml_start_pool", ctypes.c_double),
        ("ml_min_pool", ctypes.c_double),
        ("ml_oom_events", ctypes.c_int32),
        ("ml_total_spent", ctypes.c_double),
        ("ml_total_drain_deficit", ctypes.c_double),
        ("ml_total_regen_effective", ctypes.c_double),
        ("ml_total_leech_effective", ctypes.c_double),
        ("ml_total_instant_leech", ctypes.c_double),
        ("ml_total_recoup_effective", ctypes.c_double),
        ("ml_total_on_hit_effective", ctypes.c_double),
        ("ml_total_flask_effective", ctypes.c_double),
        # P0/P1 Deep Skill Boss Outputs
        ("ss_dmg_wrath", ctypes.c_double),
        ("ss_dmg_wb", ctypes.c_double),
        ("ss_dmg_bv", ctypes.c_double),
        ("ss_dmg_ek_se", ctypes.c_double),
        ("ss_wrath_procs", ctypes.c_int32),
        ("ss_boss_decay_detonated", ctypes.c_double),
        ("ss_impale_dark_gained", ctypes.c_double),
        ("ss_bv_avg_blades_w", ctypes.c_double),
        # CoEA / CoC Meta Comet discrete boss outputs
        ("ss_meta_comet_triggers", ctypes.c_int32),
        ("ss_dmg_meta_comet", ctypes.c_double),
        ("paid_meta_comet", ctypes.c_int32),
        ("failed_meta_comet", ctypes.c_int32),
        ("spend_meta_comet", ctypes.c_double),
        # Breachlord's Rift & Weaving Fire + Blackflame boss outputs
        ("ss_dmg_ignite", ctypes.c_double),
        ("ss_fb_time", ctypes.c_double),
        ("ss_ab_procs", ctypes.c_int32),
        ("ss_fb_procs", ctypes.c_int32),
        ("ss_wither_stacks_w", ctypes.c_double),
        ("ss_ignite_time_w", ctypes.c_double),
        # Mana Remnants & Blazing Critical boss outputs
        ("ss_remnant_raw_0", ctypes.c_double),
        ("ss_remnant_raw_1", ctypes.c_double),
        ("ss_remnant_eff_0", ctypes.c_double),
        ("ss_remnant_eff_1", ctypes.c_double),
        ("ss_blazing_time", ctypes.c_double),
    ]


def _warn_fallback(reason: str) -> None:
    warnings.warn(
        f"Invoker combat accelerator falling back to Python implementation ({reason}).",
        RuntimeWarning,
        stacklevel=3,
    )


def _load_combat_accel() -> ctypes.CDLL | None:
    """Compile (once, cached) and load the C++17 Invoker combat accelerator when g++ is available."""
    global _ACCEL_LIB, _ACCEL_TRIED
    if _ACCEL_TRIED:
        return _ACCEL_LIB
    with _ACCEL_LOCK:
        if _ACCEL_TRIED:
            return _ACCEL_LIB
        try:
            if os.environ.get("SEBBUILD_NO_INVOKER_ACCEL", "").strip() in ("1", "true", "yes"):
                return None
            gxx = shutil.which("g++")
            if not gxx:
                _warn_fallback("g++ not found on PATH")
                return None
            if not _ACCEL_SRC.is_file():
                _warn_fallback(f"missing source {_ACCEL_SRC}")
                return None
            try:
                from sebbuild_poe2.search.cache import default_scratch_dir

                target_dir = default_scratch_dir() / "cache" / "bin"
                target_dir.mkdir(parents=True, exist_ok=True)
                compile_flags = [
                    "-O3",
                    "-std=c++17",
                    "-shared",
                    "-fPIC",
                    "-ffp-contract=off",
                    "-fno-fast-math",
                    "-fno-builtin-pow",
                ]
                digest = hashlib.sha256(_ACCEL_SRC.read_bytes() + " ".join(compile_flags).encode()).hexdigest()[:12]
                so_path = target_dir / f"invoker_combat_accel_{digest}.so"
                if not so_path.is_file():
                    # Serialize cold builds across workers. Closing the file releases the POSIX lock.
                    with (target_dir / f".lock_ica_{digest}").open("a+") as lock_fp:
                        if os.name == "posix":
                            import fcntl

                            fcntl.flock(lock_fp, fcntl.LOCK_EX)
                        if not so_path.is_file():
                            tmp_so = target_dir / f".tmp_ica_{digest}_{os.getpid()}_{random.randint(0, 1_000_000)}.so"
                            try:
                                subprocess.run(
                                    [gxx, *compile_flags, "-o", str(tmp_so), str(_ACCEL_SRC)],
                                    check=True,
                                    capture_output=True,
                                    text=True,
                                    env=dict(os.environ, TMPDIR=str(target_dir)),
                                )
                                os.replace(tmp_so, so_path)
                            except subprocess.CalledProcessError as exc:
                                lines = (exc.stderr or "").strip().splitlines()
                                _warn_fallback(f"g++ compile failed: {lines[-1] if lines else exc.returncode}")
                                return None
                            finally:
                                tmp_so.unlink(missing_ok=True)
                lib = ctypes.CDLL(str(so_path))
                lib.inv_run_boss_loop.argtypes = [ctypes.POINTER(BossLoopInput), ctypes.POINTER(BossLoopOutput)]
                lib.inv_run_boss_loop.restype = None
                lib.inv_run_camp_boss_timeline.argtypes = [
                    ctypes.POINTER(CampBossInput),
                    ctypes.POINTER(CampBossOutput),
                ]
                lib.inv_run_camp_boss_timeline.restype = None
                lib.inv_run_camp_pack_sim.argtypes = [ctypes.POINTER(CampPackInput), ctypes.POINTER(CampPackOutput)]
                lib.inv_run_camp_pack_sim.restype = None
                lib.inv_run_pack_clear_sim.argtypes = [ctypes.POINTER(PackClearInput), ctypes.POINTER(PackClearOutput)]
                lib.inv_run_pack_clear_sim.restype = None
                lib.inv_eval_active_ignites_step.argtypes = [
                    ctypes.c_int32,
                    ctypes.POINTER(ctypes.c_double),
                    ctypes.POINTER(ctypes.c_double),
                    ctypes.POINTER(ctypes.c_double),
                    ctypes.c_double,
                    ctypes.c_double,
                    ctypes.POINTER(ctypes.c_double),
                    ctypes.POINTER(ctypes.c_double),
                ]
                lib.inv_eval_active_ignites_step.restype = None
                _ACCEL_LIB = lib
            except (OSError, AttributeError, ImportError, subprocess.SubprocessError) as exc:
                _warn_fallback(f"load failed: {exc}")
                _ACCEL_LIB = None
            return _ACCEL_LIB
        finally:
            _ACCEL_TRIED = True


def pack_sa_slots(slot_list: list[tuple[int, list[Any]]]) -> Any:
    """Pack `(mask, slot_row)` pairs (from `_sa_state_cache`) into a `SaSlot[128]` array."""
    arr = _SA_SLOT_ARRAY()
    for mask, s in slot_list:
        sl = arr[mask]
        sl.valid = 1
        sl.p_min = s[3]
        sl.p_max = s[4]
        sl.f_min = s[5]
        sl.f_max = s[6]
        sl.c_min = s[7]
        sl.c_max = s[8]
        sl.l_min = s[9]
        sl.l_max = s[10]
        sl.ch_min = s[11]
        sl.ch_max = s[12]
        sl.mf_p = s[13]
        sl.mf_f = s[14]
        sl.mf_c = s[15]
        sl.mf_l = s[16]
        sl.mf_ch = s[17]
        sl.p_crit = s[18]
        sl.g_more = s[19]
        sl.g_fl = s[20]
        sl.g_c = s[21]
        sl.ib_p = s[22]
        sl.ib_f = s[23]
        sl.ib_c = s[24]
        sl.ib_l = s[25]
        sl.ib_ch = s[26]
        sl.is_lucky = 1 if s[27] else 0
        sl.enemy_ar = s[28]
        sl.unmit_f = s[29]
        sl.cr_hm = s[30]
        sl.cr_sf = s[31]
    return arr


def pack_ee_branches(branches: list[Any]) -> tuple[Any, int]:
    arr = _EE_BRANCH_ARRAY()
    n = min(3, len(branches))
    for i in range(n):
        weight, ad_mult, base_inc_c, ranges = branches[i]
        b = arr[i]
        b.weight = weight
        b.ad_mult = ad_mult
        b.base_inc_c = base_inc_c
        for j in range(5):
            b.r_min[j] = ranges[j][0]
            b.r_max[j] = ranges[j][1]
    return arr, n


def run_boss_loop_cpp(
    inp: BossLoopInput,
) -> (
    tuple[
        BossLoopOutput, defaultdict[str, int], defaultdict[str, int], defaultdict[str, float], defaultdict[str, float]
    ]
    | None
):
    lib = _ACCEL_LIB if _ACCEL_TRIED else _load_combat_accel()
    if lib is None:
        return None
    if not bool(inp.sa_slots):
        raise ValueError("BossLoopInput.sa_slots must not be null")
    if not (0 <= inp.n_ee_branches <= 3):
        raise ValueError(f"BossLoopInput.n_ee_branches out of range 0..3: {inp.n_ee_branches}")
    if not (0 <= inp.n_ee_branches_emp <= 3):
        raise ValueError(f"BossLoopInput.n_ee_branches_emp out of range 0..3: {inp.n_ee_branches_emp}")
    if inp.n_ee_branches > 0 and not bool(inp.ee_branches):
        raise ValueError("BossLoopInput.ee_branches must not be null when n_ee_branches > 0")
    if inp.n_ee_branches_emp > 0 and not bool(inp.ee_branches_emp):
        raise ValueError("BossLoopInput.ee_branches_emp must not be null when n_ee_branches_emp > 0")
    out = BossLoopOutput()
    lib.inv_run_boss_loop(ctypes.byref(inp), ctypes.byref(out))
    paid: defaultdict[str, int] = defaultdict(int)
    failed: defaultdict[str, int] = defaultdict(int)
    spend: defaultdict[str, float] = defaultdict(float)
    mask = out.spend_touched_mask
    for i, k in enumerate(_SKILL_KEYS):
        pv = int(out.paid_casts[i])
        if pv:
            paid[k] = pv
        fv = int(out.failed_casts[i])
        if fv:
            failed[k] = fv
        if mask & (1 << i):
            spend[k] = float(out.mana_spend_by_skill[i])
    if out.paid_meta_comet:
        paid["meta_comet"] = int(out.paid_meta_comet)
    if out.failed_meta_comet:
        failed["meta_comet"] = int(out.failed_meta_comet)
    if out.spend_meta_comet > 0.0:
        spend["meta_comet"] = float(out.spend_meta_comet)
    up_acc: defaultdict[str, float] = defaultdict(float)
    for i, k in enumerate(_UP_KEYS):
        uv = float(out.up_acc[i])
        if uv != 0.0:
            up_acc[k] = uv
    return out, paid, failed, spend, up_acc


def build_sustain_report(out: BossLoopOutput, min_pool_pct_gate: float = 5.0) -> sc.SustainLedgerReport:
    pm = out.ml_pool_max
    min_pct = 100.0 * out.ml_min_pool / pm
    end_pct = 100.0 * out.ml_cur / pm
    inflow_tot = (
        out.ml_total_regen_effective
        + out.ml_total_flask_effective
        + out.ml_total_leech_effective
        + out.ml_total_recoup_effective
        + out.ml_total_on_hit_effective
    )
    covered = out.ml_total_spent - out.ml_total_drain_deficit
    resid = (inflow_tot - covered) - (out.ml_cur - out.ml_start_pool)
    sustainable = (out.ml_oom_events == 0 and out.ml_total_drain_deficit <= 1e-9) and (
        min_pct >= float(min_pool_pct_gate)
    )
    return sc.SustainLedgerReport(
        pool_max=pm,
        min_pool=out.ml_min_pool,
        end_pool=out.ml_cur,
        min_pct_exact=min_pct,
        end_pct_exact=end_pct,
        oom_events=int(out.ml_oom_events),
        total_spent=out.ml_total_spent,
        total_drain_deficit=out.ml_total_drain_deficit,
        total_regen_effective=out.ml_total_regen_effective,
        total_leech_effective=out.ml_total_leech_effective,
        total_instant_leech=out.ml_total_instant_leech,
        total_recoup_effective=out.ml_total_recoup_effective,
        total_on_hit_effective=out.ml_total_on_hit_effective,
        total_flask_effective=out.ml_total_flask_effective,
        energy_residual=resid,
        is_sustainable=sustainable,
    )


_RARITY_MAP: dict[str, int] = {"white": 0, "magic": 1, "rare": 2, "unique": 3}
_HERALD_MAP: dict[str, int] = {"none": 0, "ice": 1, "ash": 2, "thunder": 3, "blood": 4}
_RESET_MAP: dict[str, int] = {"break_on_use": 0, "non_ambush_only": 1, "never": 2}
_CAMP_BOSS_KEYS: tuple[str, ...] = (
    "eclipse",
    "unbound_avatar",
    "whispers",
    "shroud",
    "shadow_assault",
    "elemental_expression",
    "ethereal_knives",
    "elemental_weakness",
    "despair",
    "freezing_mark",
    "snipers_mark",
    "dreamers_wrath",
    "blade_vortex",
)
_CAMP_DEBUFF_MAP: dict[str, int] = {
    "none": -1,
    "elemental_weakness": 7,
    "despair": 8,
    "freezing_mark": 9,
    "snipers_mark": 10,
}
_CAMP_PACK_KEYS: tuple[str, ...] = (
    "shroud_clear",
    "blade_of_night_clear",
    "shadow_assault_clear",
    "ee_clear",
)
_CLEAR_SHARED_KEYS: tuple[str, ...] = (
    "shroud_clear",
    "blade_of_night_clear",
    "shadow_assault_clear",
    "elemental_expression_clear",
)


class AilmentConsts(ctypes.Structure):
    _fields_ = [
        ("freeze_dmg_scale", ctypes.c_double),
        ("chill_eff_frac", ctypes.c_double),
        ("chill_min_mag", ctypes.c_double),
        ("shock_chance_mult", ctypes.c_double),
        ("ignite_chance_mult", ctypes.c_double),
        ("flam_dur_s", ctypes.c_double),
        ("bleed_base_dps_frac", ctypes.c_double),
        ("bleed_dur_monster_s", ctypes.c_double),
        ("bleed_aggravated_mult", ctypes.c_double),
        ("blind_less_ev_acc_frac", ctypes.c_double),
    ]


_DEFAULT_AIL_CONSTS = AilmentConsts(
    freeze_dmg_scale=sc._FREEZE_DMG_SCALE,
    chill_eff_frac=sc._CHILL_EFF_FRAC,
    chill_min_mag=sc._CHILL_MIN_MAG,
    shock_chance_mult=sc._SHOCK_CHANCE_MULT,
    ignite_chance_mult=sc._IGNITE_CHANCE_MULT,
    flam_dur_s=sc._FLAM_DUR_S,
    bleed_base_dps_frac=mech.BLEED_BASE_DPS_FRAC,
    bleed_dur_monster_s=mech.BLEED_DURATION_MONSTER_S,
    bleed_aggravated_mult=mech.BLEED_AGGRAVATED_MULT,
    blind_less_ev_acc_frac=sc.BLIND_LESS_EV_ACC_FRAC,
)


class CampHitSlot(ctypes.Structure):
    _fields_ = [
        ("valid", ctypes.c_int32),
        ("has_dt", ctypes.c_int32 * 5),
        ("d_nc_pre_dark", ctypes.c_double * 5),
        ("rm_nc", ctypes.c_double * 5),
        ("rm_cr", ctypes.c_double * 5),
        ("hit_ch", ctypes.c_double),
        ("nc_w", ctypes.c_double),
        ("cr_w", ctypes.c_double),
        ("cr_m", ctypes.c_double),
        ("ce_dmg_mult", ctypes.c_double),
        ("chaos_mit", ctypes.c_double),
        ("target_ar", ctypes.c_double),
    ]


CAMP_HIT_SLOT_ARRAY = CampHitSlot * 16


class EnemyTemplate(ctypes.Structure):
    _fields_ = [
        ("rarity", ctypes.c_int32),
        ("hp_m", ctypes.c_double),
        ("ail_m", ctypes.c_double),
        ("px", ctypes.c_double),
        ("py", ctypes.c_double),
    ]


def pack_enemy_template(tmpl: tuple[tuple[str, float, float, float, float], ...]) -> tuple[Any, int]:
    n = len(tmpl)
    arr = (EnemyTemplate * max(1, n))()
    for i, (rar, hm, am, px, py) in enumerate(tmpl):
        arr[i].rarity = _RARITY_MAP.get(rar, 0)
        arr[i].hp_m = float(hm)
        arr[i].ail_m = float(am)
        arr[i].px = float(px)
        arr[i].py = float(py)
    return arr, n


class CampBossInput(ctypes.Structure):
    _fields_ = [
        ("ac", AilmentConsts),
        ("leech_hit_cap", ctypes.c_double),
        ("leech_res_mod", ctypes.c_double),
        ("ail_thresh", ctypes.c_double),
        ("poise_thresh", ctypes.c_double),
        ("boss_poise_mult", ctypes.c_double),
        ("camp_frz_mult", ctypes.c_double),
        ("use_unbound", ctypes.c_int32),
        ("has_ib2", ctypes.c_int32),
        ("has_ele_focus", ctypes.c_int32),
        ("mana", ctypes.c_double),
        ("mreg_full_s", ctypes.c_double),
        ("mreg_low_s", ctypes.c_double),
        ("flask_dur_s", ctypes.c_double),
        ("flask_mps", ctypes.c_double),
        ("flask_cap", ctypes.c_int32),
        ("leech_frac", ctypes.c_double),
        ("leech_amt_m", ctypes.c_double),
        ("window_s", ctypes.c_double),
        ("burst_T", ctypes.c_double),
        ("boss_T_bench", ctypes.c_double),
        ("prebuilt_opener", ctypes.c_int32),
        ("max_dark", ctypes.c_int32),
        ("shades_lim", ctypes.c_int32),
        ("shade_dur_sa_s", ctypes.c_double),
        ("shade_dur_shroud_s", ctypes.c_double),
        ("shroud_max_uses", ctypes.c_int32),
        ("shroud_cd_s", ctypes.c_double),
        ("shroud_cost", ctypes.c_double),
        ("shroud_dt_boss", ctypes.c_double),
        ("has_eclipse", ctypes.c_int32),
        ("ecl_cost", ctypes.c_double),
        ("t_ecl_cast_s", ctypes.c_double),
        ("ecl_drain_base_s", ctypes.c_double),
        ("has_whispers", ctypes.c_int32),
        ("whisp_cost", ctypes.c_double),
        ("whisp_emp_per_cast", ctypes.c_double),
        ("t_whisp_cast_s", ctypes.c_double),
        ("whisp_cd_s", ctypes.c_double),
        ("unb_dur_s", ctypes.c_double),
        ("unb_cd_s", ctypes.c_double),
        ("has_cresc_any", ctypes.c_int32),
        ("has_cresc2", ctypes.c_int32),
        ("has_lunaris", ctypes.c_int32),
        ("sa_cost", ctypes.c_double),
        ("dt_boss_final", ctypes.c_double),
        ("dt_boss_nonfinal", ctypes.c_double),
        ("shade_dash_dt_boss", ctypes.c_double),
        ("hit_ch_boss", ctypes.c_double),
        ("ce_boss_eff_crit", ctypes.c_double),
        ("use_ee", ctypes.c_int32),
        ("ee_cost", ctypes.c_double),
        ("ee_cd_s", ctypes.c_double),
        ("ee_dmg", ctypes.c_double * 2),
        ("shade_dmg", ctypes.c_double * 4),
        ("p_slots", ctypes.POINTER(CampHitSlot)),
        ("has_ek", ctypes.c_int32),
        ("ek_cost", ctypes.c_double),
        ("ek_dt_boss", ctypes.c_double),
        ("ek_impales_per_cast", ctypes.c_int32),
        ("ek_spec_impale_extract_dmg", ctypes.c_double),
        ("sa_ext_per_hit", ctypes.c_int32),
        ("shade_ext_per_hit", ctypes.c_int32),
        ("je_max_shards", ctypes.c_int32),
        ("je_sa_dmg_per_shard", ctypes.c_double),
        ("je_sh_dmg_per_shard", ctypes.c_double),
        ("has_gb", ctypes.c_int32),
        ("gb_dark_pot", ctypes.c_double),
        ("ambush_cb_frac", ctypes.c_double),
        ("debuff_idx", ctypes.c_int32),
        ("debuff_cast_cost", ctypes.c_double),
        ("debuff_cast_dt", ctypes.c_double),
        ("debuff_recast_s", ctypes.c_double),
        ("fm_frz_more", ctypes.c_double),
        ("ho_chayula_active", ctypes.c_int32),
        ("hoc_decay_per_hit", ctypes.c_double),
        ("camp_hoc_dmg_per_decay_boss", ctypes.c_double),
        ("wrath_dt_s", ctypes.c_double),
        ("eff_leech_chaos_frac", ctypes.c_double),
        ("has_bv", ctypes.c_int32),
        ("bv_cost_s_c", ctypes.c_double),
        ("bv_blades_per_s", ctypes.c_double),
        ("bv_max_hits_boss", ctypes.c_double),
        ("bv_hit_boss_c", ctypes.c_double),
        ("extra_impale_extract", ctypes.c_int32),
        ("bv_impales_per_blade", ctypes.c_int32),
        ("has_ew_window", ctypes.c_int32),
        ("ew_apply_delay_s", ctypes.c_double),
        ("ew_dur_s", ctypes.c_double),
        ("p_slots_ew", ctypes.POINTER(CampHitSlot)),
        ("shade_dmg_ew", ctypes.c_double * 4),
        ("ee_dmg_ew", ctypes.c_double * 2),
        ("je_sa_dmg_per_shard_ew", ctypes.c_double),
        ("je_sh_dmg_per_shard_ew", ctypes.c_double),
        ("bv_hit_boss_c_ew", ctypes.c_double),
        ("s_slots", ctypes.POINTER(CampHitSlot)),
        ("s_slots_ew", ctypes.POINTER(CampHitSlot)),
    ]


class CampBossOutput(ctypes.Structure):
    _fields_ = [
        ("boss_dps", ctypes.c_double),
        ("boss_dps_25s", ctypes.c_double),
        ("boss_dps_120s", ctypes.c_double),
        ("min_mana_pct", ctypes.c_double),
        ("oom", ctypes.c_int32),
        ("oom_60s", ctypes.c_int32),
        ("paid", ctypes.c_int32 * 13),
        ("failed", ctypes.c_int32 * 13),
        ("spend_tot", ctypes.c_double),
        ("rec_tot", ctypes.c_double),
        ("leech_tot", ctypes.c_double),
        ("flask_uses", ctypes.c_int32),
    ]


def run_camp_boss_cpp(inp: CampBossInput) -> dict[str, Any] | None:
    lib = _ACCEL_LIB if _ACCEL_TRIED else _load_combat_accel()
    if lib is None:
        return None
    if not bool(inp.p_slots):
        raise ValueError("CampBossInput.p_slots must not be null")
    out = CampBossOutput()
    lib.inv_run_camp_boss_timeline(ctypes.byref(inp), ctypes.byref(out))
    return {
        "boss_dps": out.boss_dps,
        "boss_dps_25s": out.boss_dps_25s,
        "boss_dps_120s": out.boss_dps_120s,
        "min_mana_pct": out.min_mana_pct,
        "oom": int(out.oom),
        "oom_60s": int(out.oom_60s),
        "paid": {k: int(out.paid[i]) for i, k in enumerate(_CAMP_BOSS_KEYS) if out.paid[i]},
        "failed": {k: int(out.failed[i]) for i, k in enumerate(_CAMP_BOSS_KEYS) if out.failed[i]},
        "spend_tot": out.spend_tot,
        "rec_tot": out.rec_tot,
        "leech_tot": out.leech_tot,
        "flask_uses": int(out.flask_uses),
    }


class CampPackInput(ctypes.Structure):
    _fields_ = [
        ("n_tmpl", ctypes.c_int32),
        ("tmpl_cap", ctypes.c_int32),
        ("n_pk", ctypes.c_int32),
        ("max_swings", ctypes.c_int32),
        ("clear_mode", ctypes.c_int32),
        ("herald_mode", ctypes.c_int32),
        ("reset_mode", ctypes.c_int32),
        ("ho_chayula_active", ctypes.c_int32),
        ("compensated_sum", ctypes.c_int32),
        ("entry_dist_m", ctypes.c_double),
        ("freeze_threshold_scale", ctypes.c_double),
        ("hp_scale", ctypes.c_double),
        ("t_travel", ctypes.c_double),
        ("camp_move_mps", ctypes.c_double),
        ("mon_life", ctypes.c_double),
        ("mon_ail_thr", ctypes.c_double),
        ("mon_poise_thr", ctypes.c_double),
        ("mon_res_clear", ctypes.c_double),
        ("camp_frz_mult", ctypes.c_double),
        ("shock_chance_mult", ctypes.c_double),
        ("freeze_dmg_scale", ctypes.c_double),
        ("shock_chance_mult_c", ctypes.c_double),
        ("leech_hit_cap", ctypes.c_double),
        ("leech_res_mod", ctypes.c_double),
        ("mana", ctypes.c_double),
        ("mreg_full_s", ctypes.c_double),
        ("mreg_low_s", ctypes.c_double),
        ("flask_dur_s", ctypes.c_double),
        ("flask_mps", ctypes.c_double),
        ("flask_max_uses", ctypes.c_int32),
        ("leech_frac", ctypes.c_double),
        ("leech_amt_m", ctypes.c_double),
        ("hit_ch_clear", ctypes.c_double),
        ("max_dark", ctypes.c_int32),
        ("shades_lim", ctypes.c_int32),
        ("shade_dur_sa_s", ctypes.c_double),
        ("shade_dur_shroud_s", ctypes.c_double),
        ("shroud_max_uses", ctypes.c_int32),
        ("shroud_cd_s", ctypes.c_double),
        ("shroud_cost", ctypes.c_double),
        ("shroud_dt_clear", ctypes.c_double),
        ("has_lunaris", ctypes.c_int32),
        ("has_ib2", ctypes.c_int32),
        ("has_ele_focus", ctypes.c_int32),
        ("has_cresc_any", ctypes.c_int32),
        ("has_cresc2", ctypes.c_int32),
        ("bon_can_ail", ctypes.c_int32),
        ("bon_has_ib2", ctypes.c_int32),
        ("bon_has_exec2", ctypes.c_int32),
        ("bon_has_momentum", ctypes.c_int32),
        ("bon_frz_more_c", ctypes.c_double),
        ("bon_cost", ctypes.c_double),
        ("bon_dt_amb_c", ctypes.c_double),
        ("bon_dt_norm_c", ctypes.c_double),
        ("r_bon_amb_c_m", ctypes.c_double),
        ("r_bon_norm_c_m", ctypes.c_double),
        ("r_grasp_c_m", ctypes.c_double),
        ("bon_amb_1w", ctypes.c_double),
        ("bon_amb_1w_ib", ctypes.c_double),
        ("bon_amb_phys", ctypes.c_double),
        ("bon_amb_phys_ib", ctypes.c_double),
        ("bon_amb_cold", ctypes.c_double),
        ("bon_amb_cold_ib", ctypes.c_double),
        ("bon_amb_light", ctypes.c_double),
        ("bon_norm_1w", ctypes.c_double),
        ("bon_norm_1w_ib", ctypes.c_double),
        ("bon_norm_phys", ctypes.c_double),
        ("bon_norm_phys_ib", ctypes.c_double),
        ("bon_norm_cold", ctypes.c_double),
        ("bon_norm_cold_ib", ctypes.c_double),
        ("bon_norm_light", ctypes.c_double),
        ("grasp_hit_c", ctypes.c_double),
        ("grasp_hit_c_ib", ctypes.c_double),
        ("grasp_cold_c", ctypes.c_double),
        ("grasp_cold_c_ib", ctypes.c_double),
        ("sa_cost", ctypes.c_double),
        ("dt_clear_final", ctypes.c_double),
        ("dt_clear_nonfinal", ctypes.c_double),
        ("shade_dash_dt_clear", ctypes.c_double),
        ("r_sa_c_m", ctypes.c_double),
        ("w_sa_dash_c_m", ctypes.c_double),
        ("cl_p_amb", ctypes.c_double),
        ("cl_p_amb_ib", ctypes.c_double),
        ("cl_p_phys", ctypes.c_double),
        ("cl_p_phys_ib", ctypes.c_double),
        ("cl_p_cold", ctypes.c_double),
        ("cl_p_cold_ib", ctypes.c_double),
        ("cl_p_light", ctypes.c_double),
        ("cl_p_norm", ctypes.c_double),
        ("cl_p_norm_ib", ctypes.c_double),
        ("cl_pn_phys", ctypes.c_double),
        ("cl_pn_phys_ib", ctypes.c_double),
        ("cl_pn_cold", ctypes.c_double),
        ("cl_pn_cold_ib", ctypes.c_double),
        ("cl_pn_light", ctypes.c_double),
        ("cl_sh_dmg", ctypes.c_double),
        ("cl_sh_dmg_ib", ctypes.c_double),
        ("cl_sh_cold", ctypes.c_double),
        ("cl_sh_cold_ib", ctypes.c_double),
        ("use_ee", ctypes.c_int32),
        ("ee_cost", ctypes.c_double),
        ("ee_cd_s", ctypes.c_double),
        ("cl_ee_hit", ctypes.c_double),
        ("r_ee_c_m", ctypes.c_double),
        ("ce_bon_clear_crit", ctypes.c_double),
        ("ce_clear_crit", ctypes.c_double),
        ("camp_hoi_hit", ctypes.c_double),
        ("r_hoi_c_m", ctypes.c_double),
        ("camp_hoa_overkill_frac", ctypes.c_double),
        ("r_hoa_c_m", ctypes.c_double),
        ("camp_hot_hit", ctypes.c_double),
        ("hoc_decay_per_hit", ctypes.c_double),
        ("camp_hoc_dmg_per_decay", ctypes.c_double),
        ("r_hoc_c_m", ctypes.c_double),
        ("tmpl", ctypes.POINTER(EnemyTemplate)),
        ("cl_sh_amb", ctypes.c_double),
        ("cl_sh_amb_ib", ctypes.c_double),
        ("cl_sh_amb_cold", ctypes.c_double),
        ("cl_sh_amb_cold_ib", ctypes.c_double),
    ]


class CampPackOutput(ctypes.Structure):
    _fields_ = [
        ("time_s", ctypes.c_double),
        ("dps", ctypes.c_double),
        ("min_mana_pct", ctypes.c_double),
        ("oom", ctypes.c_int32),
        ("spend", ctypes.c_double),
        ("leech_tot", ctypes.c_double),
        ("paid", ctypes.c_int32 * 4),
        ("failed", ctypes.c_int32 * 4),
        ("earned_grasps", ctypes.c_int32),
        ("grasp_packs", ctypes.c_int32),
        ("secondary_packs", ctypes.c_int32),
        ("packs_failed", ctypes.c_int32),
        ("shroud_resets", ctypes.c_int32),
        ("momentum_procs", ctypes.c_int32),
        ("shatters", ctypes.c_int32),
        ("white_shatters", ctypes.c_int32),
        ("magic_shatters", ctypes.c_int32),
        ("packs_with_non_rare_shatter", ctypes.c_int32),
        ("damaging_ice_explosions", ctypes.c_int32),
        ("ice_hits", ctypes.c_int32),
        ("ash_overkills", ctypes.c_int32),
        ("damaging_ash_explosions", ctypes.c_int32),
        ("ash_hits", ctypes.c_int32),
        ("packs_with_herald_damage", ctypes.c_int32),
        ("thunder_bolts", ctypes.c_double),
        ("chayula_explosions", ctypes.c_int32),
        ("damaging_chayula_explosions", ctypes.c_int32),
        ("chayula_hits", ctypes.c_int32),
        ("chayula_decay_consumed", ctypes.c_double),
        ("packs_with_chayula_damage", ctypes.c_int32),
    ]


def _validate_tmpl_bounds(inp: CampPackInput | PackClearInput, tmpl_arr: Any | None) -> None:
    # Capacity is always derived from the owning array; a caller-supplied tmpl_cap is never trusted.
    if tmpl_arr is not None:
        inp.tmpl = tmpl_arr
        inp.tmpl_cap = len(tmpl_arr)
    elif inp.n_tmpl > 0:
        raise ValueError("tmpl_arr (owning array) is required when n_tmpl > 0")
    else:
        inp.tmpl_cap = 0
    if inp.tmpl_cap < 0:
        raise ValueError(f"tmpl_cap must be non-negative, got {inp.tmpl_cap}")
    if inp.n_tmpl < 0 or inp.n_tmpl > inp.tmpl_cap:
        raise ValueError(f"n_tmpl ({inp.n_tmpl}) out of bounds for tmpl_cap ({inp.tmpl_cap})")
    if inp.n_tmpl > 0 and not bool(inp.tmpl):
        raise ValueError("tmpl pointer must not be null when n_tmpl > 0")


def run_camp_pack_cpp(
    inp: CampPackInput, ho_chayula_active: bool, *, tmpl_arr: Any | None = None
) -> dict[str, Any] | None:
    lib = _ACCEL_LIB if _ACCEL_TRIED else _load_combat_accel()
    if lib is None:
        return None
    _validate_tmpl_bounds(inp, tmpl_arr)
    out = CampPackOutput()
    lib.inv_run_camp_pack_sim(ctypes.byref(inp), ctypes.byref(out))
    paid = {k: int(out.paid[i]) for i, k in enumerate(_CAMP_PACK_KEYS) if out.paid[i]}
    failed = {k: int(out.failed[i]) for i, k in enumerate(_CAMP_PACK_KEYS) if out.failed[i]}
    hev: dict[str, Any] = {
        "shatters": int(out.shatters),
        "white_shatters": int(out.white_shatters),
        "magic_shatters": int(out.magic_shatters),
        "packs_with_non_rare_shatter": int(out.packs_with_non_rare_shatter),
        "damaging_ice_explosions": int(out.damaging_ice_explosions),
        "ice_hits": int(out.ice_hits),
        "ash_overkills": int(out.ash_overkills),
        "damaging_ash_explosions": int(out.damaging_ash_explosions),
        "ash_hits": int(out.ash_hits),
        "packs_with_herald_damage": int(out.packs_with_herald_damage),
        "thunder_bolts": float(out.thunder_bolts),
        "blood_explosions": 0,
        "damaging_blood_explosions": 0,
        "blood_hits": 0,
    }
    if ho_chayula_active:
        hev.update(
            {
                "chayula_explosions": int(out.chayula_explosions),
                "damaging_chayula_explosions": int(out.damaging_chayula_explosions),
                "chayula_hits": int(out.chayula_hits),
                "chayula_decay_consumed": float(out.chayula_decay_consumed),
                "packs_with_chayula_damage": int(out.packs_with_chayula_damage),
            }
        )
    return {
        "time_s": out.time_s,
        "dps": out.dps,
        "min_mana_pct": out.min_mana_pct,
        "oom": int(out.oom),
        "spend": out.spend,
        "leech_tot": out.leech_tot,
        "paid": paid,
        "failed": failed,
        "earned_grasps": int(out.earned_grasps),
        "grasp_packs": int(out.grasp_packs),
        "secondary_packs": int(out.secondary_packs),
        "packs_failed": int(out.packs_failed),
        "shroud_casts": int(paid.get("shroud_clear", 0)),
        "shroud_resets": int(out.shroud_resets),
        "momentum_procs": int(out.momentum_procs),
        "herald_events": hev,
    }


class PackClearInput(ctypes.Structure):
    _fields_ = [
        ("n_tmpl", ctypes.c_int32),
        ("tmpl_cap", ctypes.c_int32),
        ("max_pack_swings", ctypes.c_int32),
        ("clear_mode", ctypes.c_int32),
        ("herald_mode", ctypes.c_int32),
        ("reset_mode", ctypes.c_int32),
        ("record_shared_ledgers", ctypes.c_int32),
        ("ho_chayula_active", ctypes.c_int32),
        ("ring_polcirkeln", ctypes.c_int32),
        ("has_wither_disint", ctypes.c_int32),
        ("compensated_sum", ctypes.c_int32),
        ("coord_scale", ctypes.c_double),
        ("entry_dist_m", ctypes.c_double),
        ("hp_scale", ctypes.c_double),
        ("freeze_threshold_scale", ctypes.c_double),
        ("pack_total_hp", ctypes.c_double),
        ("cl_mon_life", ctypes.c_double),
        ("cl_ail_th", ctypes.c_double),
        ("cl_poise_th", ctypes.c_double),
        ("melee_reach_m", ctypes.c_double),
        ("player_base_move_mps", ctypes.c_double),
        ("shade_echo_delay_s", ctypes.c_double),
        ("remnant_max_collect", ctypes.c_double),
        ("remnant_pickup_rate", ctypes.c_double),
        ("clear_travel_dt", ctypes.c_double),
        ("clear_shroud_dt", ctypes.c_double),
        ("freeze_dmg_scale", ctypes.c_double),
        ("chill_eff_frac", ctypes.c_double),
        ("chill_min_mag", ctypes.c_double),
        ("shock_chance_mult_c", ctypes.c_double),
        ("leech_hit_cap", ctypes.c_double),
        ("leech_res_mod", ctypes.c_double),
        ("base_mana_regen_pct_per_s", ctypes.c_double),
        ("chill_mag_mult", ctypes.c_double),
        ("shock_chance_mult", ctypes.c_double),
        ("cl_frz_mult_base", ctypes.c_double),
        ("conflux_ele_more", ctypes.c_double),
        ("fire_res_mult_clear", ctypes.c_double),
        ("clear_hit_chance", ctypes.c_double),
        ("mana_max", ctypes.c_double),
        ("mreg_not_low_extra", ctypes.c_double),
        ("regen_mult_high", ctypes.c_double),
        ("regen_mult_low", ctypes.c_double),
        ("flask_rate_high", ctypes.c_double),
        ("flask_rate_low", ctypes.c_double),
        ("lav_base_mps", ctypes.c_double),
        ("flask_rec_inc_tot", ctypes.c_double),
        ("tot_mreg_pct", ctypes.c_double),
        ("keystone_mana_rec_mult", ctypes.c_double),
        ("leech_frac", ctypes.c_double),
        ("leech_amount_mult", ctypes.c_double),
        ("instant_leech_frac", ctypes.c_double),
        ("has_celestial", ctypes.c_int32),
        ("max_dark", ctypes.c_double),
        ("dark_eff_factor", ctypes.c_double),
        ("dark_more", ctypes.c_double),
        ("dark_tort_dmg_scale", ctypes.c_double),
        ("shades_total", ctypes.c_int32),
        ("shade_dur", ctypes.c_double),
        ("shroud_shade_dur", ctypes.c_double),
        ("shroud_max_uses_cl", ctypes.c_int32),
        ("shroud_cd", ctypes.c_double),
        ("shroud_cost", ctypes.c_double),
        ("sa_has_lunaris", ctypes.c_int32),
        ("sa_can_ailment", ctypes.c_int32),
        ("has_crescendo2", ctypes.c_int32),
        ("player_low_life", ctypes.c_int32),
        ("bon_present", ctypes.c_int32),
        ("bon_can_ail", ctypes.c_int32),
        ("bon_has_ice_bite2", ctypes.c_int32),
        ("bon_has_execute2", ctypes.c_int32),
        ("bon_has_execute3", ctypes.c_int32),
        ("bon_has_momentum", ctypes.c_int32),
        ("bon_frz_more", ctypes.c_double),
        ("bon_cost", ctypes.c_double),
        ("bon_dt_amb", ctypes.c_double),
        ("bon_dt_norm", ctypes.c_double),
        ("r_bon_amb_m", ctypes.c_double),
        ("r_bon_norm_m", ctypes.c_double),
        ("r_grasp_m", ctypes.c_double),
        ("bon_amb_1w_base", ctypes.c_double),
        ("bon_amb_1w_ib_base", ctypes.c_double),
        ("bon_amb_c_base", ctypes.c_double),
        ("bon_amb_c_ib_base", ctypes.c_double),
        ("bon_amb_p_base", ctypes.c_double),
        ("bon_amb_l_base", ctypes.c_double),
        ("bon_norm_1", ctypes.c_double),
        ("bon_norm_1_ib", ctypes.c_double),
        ("bon_norm_c", ctypes.c_double),
        ("bon_norm_c_ib", ctypes.c_double),
        ("bon_norm_p", ctypes.c_double),
        ("bon_norm_l", ctypes.c_double),
        ("bon_pc_amb", ctypes.c_double),
        ("bon_pc_norm", ctypes.c_double),
        ("cl_grasp_hit_val", ctypes.c_double),
        ("cl_grasp_hit_ib_val", ctypes.c_double),
        ("cl_grasp_cold_val", ctypes.c_double),
        ("cl_grasp_cold_ib_val", ctypes.c_double),
        ("sa_cost", ctypes.c_double),
        ("clear_sa_dt_nonfinal", ctypes.c_double),
        ("clear_sa_dt_final", ctypes.c_double),
        ("clear_shade_dt", ctypes.c_double),
        ("r_sa_m", ctypes.c_double),
        ("w_sa_dash_m", ctypes.c_double),
        ("anc_clear_mult", ctypes.c_double),
        ("clear_hit_amb", ctypes.c_double),
        ("clear_phys_amb", ctypes.c_double),
        ("clear_l_amb", ctypes.c_double),
        ("clear_c_amb", ctypes.c_double),
        ("clear_pc_amb", ctypes.c_double),
        ("clear_hit_norm", ctypes.c_double),
        ("clear_phys_norm", ctypes.c_double),
        ("clear_l_norm", ctypes.c_double),
        ("clear_c_norm", ctypes.c_double),
        ("clear_pc_norm", ctypes.c_double),
        ("clear_shade_hit", ctypes.c_double),
        ("clear_shade_c", ctypes.c_double),
        ("base_bleed_chance", ctypes.c_double),
        ("ambush_bleed_hands", ctypes.c_int32),
        ("use_ee", ctypes.c_int32),
        ("ee_cost", ctypes.c_double),
        ("ee_cd_s", ctypes.c_double),
        ("ee_clear_hit", ctypes.c_double),
        ("r_ee_m", ctypes.c_double),
        ("herald_ice_hit", ctypes.c_double),
        ("r_hoi_m", ctypes.c_double),
        ("hoa_overkill_frac_cl", ctypes.c_double),
        ("r_hoa_m", ctypes.c_double),
        ("herald_thunder_hit", ctypes.c_double),
        ("hot_bolts_per_kill", ctypes.c_double),
        ("herald_blood_base_hit", ctypes.c_double),
        ("hob_blood_loss_frac", ctypes.c_double),
        ("r_hob_m", ctypes.c_double),
        ("hoc_decay_per_hit", ctypes.c_double),
        ("hoc_dmg_per_decay", ctypes.c_double),
        ("r_hoc_m", ctypes.c_double),
        ("trampletoe_overkill_frac", ctypes.c_double),
        ("trampletoe_radius_m", ctypes.c_double),
        ("shroud_volatile_hit", ctypes.c_double),
        ("sa_volatile_hit", ctypes.c_double),
        ("volatile_shades_radius_m", ctypes.c_double),
        ("frozen_spite_hit_frac", ctypes.c_double),
        ("frozen_spite_radius_m", ctypes.c_double),
        ("shroud_shades_volatile", ctypes.c_int32),
        ("sa_shades_volatile", ctypes.c_int32),
        ("tmpl", ctypes.POINTER(EnemyTemplate)),
        # P0/P1 Deep Skill & Public-Meta Clear Extensions
        ("stealth_blocked_by_minion", ctypes.c_int32),
        ("wb_clear_cost", ctypes.c_double),
        ("wb_clear_dt", ctypes.c_double),
        ("wb_clear_n_proj_norm", ctypes.c_int32),
        ("wb_clear_n_proj_amb", ctypes.c_int32),
        ("wb_clear_hit_1", ctypes.c_double),
        ("r_wb_m", ctypes.c_double),
        ("use_blade_vortex", ctypes.c_int32),
        ("bv_clear_hit_1", ctypes.c_double),
        ("r_bv_m", ctypes.c_double),
        ("hoc_wrath_clear_dt", ctypes.c_double),
        ("necrolyte_decay_spread", ctypes.c_double),
        ("coming_calamity_tri", ctypes.c_int32),
        ("midnight_zenith_hit", ctypes.c_double),
        ("midnight_zenith_r_m", ctypes.c_double),
        # CoEA / CoC Meta Comet clear fields
        ("meta_mode_id", ctypes.c_int32),
        ("meta_energy_mult", ctypes.c_double),
        ("meta_comet_single_cost", ctypes.c_double),
        ("meta_comet_clear_hit", ctypes.c_double),
        ("meta_comet_radius_m", ctypes.c_double),
        ("meta_ignite_unmit_mult", ctypes.c_double),
        ("meta_clear_crit_chance", ctypes.c_double),
        ("meta_coc_crit_ratio", ctypes.c_double),
        ("meta_clear_light_frac", ctypes.c_double),
        ("meta_clear_fire_frac", ctypes.c_double),
        ("ignite_chance_mult_c", ctypes.c_double),
        ("ignite_chance_mult_cl", ctypes.c_double),
        # Honest paid Blade Vortex clear channeling & Impale extraction parameters
        ("bv_extract_dt", ctypes.c_double),
        ("bv_mana_per_s", ctypes.c_double),
        ("bv_max_hits", ctypes.c_double),
        ("r_bv_ext_m", ctypes.c_double),
        ("bv_impales_per_blade", ctypes.c_int32),
        ("wb_impales_per_hit", ctypes.c_int32),
        # Oisin's Oath & Breachlord's Rift clear fields
        ("sa_oisins_oath", ctypes.c_int32),
        ("bon_oisins_oath", ctypes.c_int32),
        ("sa_breachlords_rift", ctypes.c_int32),
        ("bon_breachlords_rift", ctypes.c_int32),
        ("fully_broken_dur_s", ctypes.c_double),
        ("fully_broken_taken_inc", ctypes.c_double),
        ("clear_ele_amb", ctypes.c_double),
        ("clear_ele_norm", ctypes.c_double),
        ("bon_amb_ele_base", ctypes.c_double),
        ("bon_amb_ele_ib_base", ctypes.c_double),
        ("bon_norm_ele", ctypes.c_double),
        ("bon_norm_ele_ib", ctypes.c_double),
        ("bon_amb_p_half_base", ctypes.c_double),
        ("bon_amb_p_unmit_base", ctypes.c_double),
        ("bon_norm_p_half", ctypes.c_double),
        ("bon_norm_p_unmit", ctypes.c_double),
        ("clear_phys_amb_half", ctypes.c_double),
        ("clear_phys_amb_unmit", ctypes.c_double),
        ("clear_phys_norm_half", ctypes.c_double),
        ("clear_phys_norm_unmit", ctypes.c_double),
        ("clear_shade_phys", ctypes.c_double),
        ("clear_shade_phys_half", ctypes.c_double),
        ("clear_shade_phys_unmit", ctypes.c_double),
        ("clear_shade_l", ctypes.c_double),
        # Mana Remnants, charge-limited Ultimate Mana Flask, Mana on Kill, Blazing Critical, Ancestral Call II
        ("mr_active", ctypes.c_int32),
        ("mr_gain_per_spawn", ctypes.c_double),
        ("mr_crit_cd_s", ctypes.c_double),
        ("mr_kill_chance", ctypes.c_double),
        ("mr_overflow_mult", ctypes.c_double),
        ("reg_flask_active", ctypes.c_int32),
        ("reg_flask_max_charges", ctypes.c_double),
        ("reg_flask_use_charges", ctypes.c_double),
        ("reg_flask_dur_s", ctypes.c_double),
        ("reg_flask_passive_cps", ctypes.c_double),
        ("reg_flask_mps", ctypes.c_double),
        ("flask_ch_gain_mult", ctypes.c_double),
        ("mana_on_kill_pct", ctypes.c_double),
        ("shroud_blazing_crit", ctypes.c_int32),
        ("bon_blazing_crit", ctypes.c_int32),
        ("shroud_crit_p", ctypes.c_double),
        ("blaz_tot_mult_amb", ctypes.c_double),
        ("blaz_cold_mult_amb", ctypes.c_double),
        ("blaz_tot_mult_norm", ctypes.c_double),
        ("blaz_cold_mult_norm", ctypes.c_double),
        ("bon_has_ancestral_call2", ctypes.c_int32),
        ("cl_grasp_hit_blaz_val", ctypes.c_double),
        ("cl_grasp_hit_ib_blaz_val", ctypes.c_double),
        ("cl_grasp_cold_blaz_val", ctypes.c_double),
        ("cl_grasp_cold_ib_blaz_val", ctypes.c_double),
        ("ee_clear_hit_blaz", ctypes.c_double),
        ("cl_freeze_dur_s", ctypes.c_double),
        ("cl_chill_dur_s", ctypes.c_double),
        ("cl_shock_dur_s", ctypes.c_double),
        ("n_packs", ctypes.c_int32),
        ("clear_shroud_dt_lo", ctypes.c_double),
        ("bon_dt_amb_lo", ctypes.c_double),
        ("bon_dt_norm_lo", ctypes.c_double),
        ("clear_sa_dt_nonfinal_lo", ctypes.c_double),
        ("clear_sa_dt_final_lo", ctypes.c_double),
        ("clear_shade_dt_lo", ctypes.c_double),
        ("wb_clear_dt_lo", ctypes.c_double),
        ("hoc_wrath_clear_dt_lo", ctypes.c_double),
        ("bon_2m_mult_amb", ctypes.c_double),
        ("bon_2m_mult_norm", ctypes.c_double),
        ("sa_2m_mult_amb", ctypes.c_double),
        ("sa_2m_mult_norm", ctypes.c_double),
        ("sa_2m_mult_shade", ctypes.c_double),
        ("bon_open_mult_amb", ctypes.c_double),
        ("bon_open_mult_norm", ctypes.c_double),
        ("grasp_open_mult", ctypes.c_double),
        ("sa_open_mult_amb", ctypes.c_double),
        ("sa_open_mult_norm", ctypes.c_double),
        ("sa_open_mult_shade", ctypes.c_double),
        ("hoi_open_mult", ctypes.c_double),
        ("hot_open_mult", ctypes.c_double),
        ("hob_open_mult", ctypes.c_double),
        ("ee_open_mult", ctypes.c_double),
        ("cl_shock_val_base", ctypes.c_double),
        ("cl_shock_val_crit", ctypes.c_double),
        ("disable_fixed_point_exit", ctypes.c_int32),
        ("clear_shade_amb_hit", ctypes.c_double),
        ("clear_shade_amb_c", ctypes.c_double),
        ("clear_shade_amb_l", ctypes.c_double),
        ("clear_shade_amb_phys", ctypes.c_double),
        ("clear_shade_amb_phys_half", ctypes.c_double),
        ("clear_shade_amb_phys_unmit", ctypes.c_double),
        ("sa_2m_mult_shade_amb", ctypes.c_double),
        ("sa_open_mult_shade_amb", ctypes.c_double),
    ]


class PackClearOutput(ctypes.Structure):
    _fields_ = [
        ("t_end", ctypes.c_double),
        ("eff_dur", ctypes.c_double),
        ("act_dur", ctypes.c_double),
        ("cap_primary", ctypes.c_double),
        ("cap_shade", ctypes.c_double),
        ("cap_grasp", ctypes.c_double),
        ("cap_herald", ctypes.c_double),
        ("cap_ee", ctypes.c_double),
        ("cap_extra", ctypes.c_double),
        ("cap_vol_shades", ctypes.c_double),
        ("raw_primary", ctypes.c_double),
        ("raw_shade", ctypes.c_double),
        ("raw_grasp", ctypes.c_double),
        ("raw_herald", ctypes.c_double),
        ("raw_ee", ctypes.c_double),
        ("raw_extra", ctypes.c_double),
        ("m_mana_spend", ctypes.c_double),
        ("m_surviving_hp_frac_sum", ctypes.c_double),
        ("m_remnants_collected_sum", ctypes.c_double),
        ("ambush_dmg_sample", ctypes.c_double),
        ("ambush_dark_sample", ctypes.c_double),
        ("least_ambush_mult", ctypes.c_double),
        ("m_packs_cleared", ctypes.c_int32),
        ("m_whites_killed", ctypes.c_int32),
        ("m_magics_killed", ctypes.c_int32),
        ("m_rares_killed", ctypes.c_int32),
        ("m_swings_sum", ctypes.c_int32),
        ("m_earned_grasp_sum", ctypes.c_int32),
        ("m_grasp_overlap_hits_sum", ctypes.c_int32),
        ("m_shade_echoes_fired", ctypes.c_int32),
        ("m_shade_echoes_skipped_dead", ctypes.c_int32),
        ("m_shroud_casts", ctypes.c_int32),
        ("m_shroud_resets", ctypes.c_int32),
        ("m_momentum_procs", ctypes.c_int32),
        ("packs_with_secondary_damage", ctypes.c_int32),
        ("trampletoe_procs", ctypes.c_int32),
        ("volatile_shades_procs", ctypes.c_int32),
        ("frozen_spite_procs", ctypes.c_int32),
        ("freezes_before_kill", ctypes.c_int32),
        ("freezes_on_kill", ctypes.c_int32),
        ("non_herald_shatters", ctypes.c_int32),
        ("packs_with_non_rare_shatter", ctypes.c_int32),
        ("white_shatters", ctypes.c_int32),
        ("magic_shatters", ctypes.c_int32),
        ("rare_shatters", ctypes.c_int32),
        ("damaging_ice_explosions", ctypes.c_int32),
        ("ice_hits", ctypes.c_int32),
        ("ash_overkills", ctypes.c_int32),
        ("damaging_ash_explosions", ctypes.c_int32),
        ("ash_explosions", ctypes.c_int32),
        ("ash_hits", ctypes.c_int32),
        ("packs_with_herald_damage", ctypes.c_int32),
        ("thunder_bolts", ctypes.c_double),
        ("blood_explosions", ctypes.c_int32),
        ("damaging_blood_explosions", ctypes.c_int32),
        ("blood_hits", ctypes.c_int32),
        ("chayula_explosions", ctypes.c_int32),
        ("damaging_chayula_explosions", ctypes.c_int32),
        ("chayula_hits", ctypes.c_int32),
        ("chayula_decay_consumed", ctypes.c_double),
        ("packs_with_chayula_damage", ctypes.c_int32),
        ("paid_delta", ctypes.c_int32 * 4),
        ("failed_delta", ctypes.c_int32 * 4),
        ("spend_delta", ctypes.c_double * 4),
        ("spend_touched", ctypes.c_uint32),
        ("ml_pool_max", ctypes.c_double),
        ("ml_cur", ctypes.c_double),
        ("ml_start_pool", ctypes.c_double),
        ("ml_min_pool", ctypes.c_double),
        ("ml_oom_events", ctypes.c_int32),
        ("ml_total_spent", ctypes.c_double),
        ("ml_total_drain_deficit", ctypes.c_double),
        ("ml_total_regen_effective", ctypes.c_double),
        ("ml_total_leech_effective", ctypes.c_double),
        ("ml_total_instant_leech", ctypes.c_double),
        ("ml_total_recoup_effective", ctypes.c_double),
        ("ml_total_on_hit_effective", ctypes.c_double),
        ("ml_total_flask_effective", ctypes.c_double),
        ("meta_comet_clear_procs", ctypes.c_int32),
        ("cap_meta_comet", ctypes.c_double),
        ("bv_blades_created", ctypes.c_int32),
        ("cap_bv_clear", ctypes.c_double),
        ("m_chakra_time", ctypes.c_double),
        ("m_chakra_tot_time", ctypes.c_double),
    ]


def run_pack_clear_cpp(
    inp: PackClearInput,
    *,
    ho_chayula_active: bool,
    pack_total_hp: float,
    hp_scale: float,
    cl_mana: sc.LeechSustainLedger | None,
    paid_casts: dict[str, int] | None,
    failed_casts: dict[str, int] | None,
    mana_spend_by_skill: dict[str, float] | None,
    tmpl_arr: Any | None = None,
) -> dict[str, Any] | None:
    lib = _ACCEL_LIB if _ACCEL_TRIED else _load_combat_accel()
    if lib is None:
        return None
    _validate_tmpl_bounds(inp, tmpl_arr)
    out = PackClearOutput()
    lib.inv_run_pack_clear_sim(ctypes.byref(inp), ctypes.byref(out))
    if inp.record_shared_ledgers:
        if cl_mana is not None:
            cl_mana.pool_max = out.ml_pool_max
            cl_mana.cur = out.ml_cur
            cl_mana.start_pool = out.ml_start_pool
            cl_mana.min_pool = out.ml_min_pool
            cl_mana.now_t = out.t_end
            cl_mana.oom_events = int(out.ml_oom_events)
            cl_mana.total_spent = out.ml_total_spent
            cl_mana.total_drain_deficit = out.ml_total_drain_deficit
            cl_mana.total_regen_effective = out.ml_total_regen_effective
            cl_mana.total_leech_effective = out.ml_total_leech_effective
            cl_mana.total_instant_leech = out.ml_total_instant_leech
            cl_mana.total_recoup_effective = out.ml_total_recoup_effective
            cl_mana.total_on_hit_effective = out.ml_total_on_hit_effective
            cl_mana.total_flask_effective = out.ml_total_flask_effective
        if paid_casts is not None:
            for i, k in enumerate(_CLEAR_SHARED_KEYS):
                if out.paid_delta[i]:
                    paid_casts[k] += int(out.paid_delta[i])
        if failed_casts is not None:
            for i, k in enumerate(_CLEAR_SHARED_KEYS):
                if out.failed_delta[i]:
                    failed_casts[k] += int(out.failed_delta[i])
        if mana_spend_by_skill is not None:
            for i, k in enumerate(_CLEAR_SHARED_KEYS):
                if out.spend_touched & (1 << i):
                    mana_spend_by_skill[k] += float(out.spend_delta[i])

    min_pct = 100.0 * out.ml_min_pool / out.ml_pool_max
    m_sustain_ok = bool(out.ml_oom_events == 0 and out.ml_total_drain_deficit <= 1e-9 and min_pct >= 5.0)
    cap_tot = out.cap_primary + out.cap_shade + out.cap_grasp + out.cap_herald + out.cap_ee + out.cap_extra
    raw_tot = out.raw_primary + out.raw_shade + out.raw_grasp + out.raw_herald + out.raw_ee + out.raw_extra
    eff_dur = out.eff_dur
    act_dur = out.act_dur
    cleared_avg = max(0.0, min(1.0, 1.0 - out.m_surviving_hp_frac_sum / 4.0))
    layout_clear_dps = (
        ((4.0 * pack_total_hp * hp_scale) / eff_dur) * min(1.0, cleared_avg / 0.05) if cap_tot > 1e-6 else 0.0
    )
    cap_denom = max(1e-9, cap_tot)
    ice_events: dict[str, Any] = {
        "freezes_before_kill": int(out.freezes_before_kill),
        "freezes_on_kill": int(out.freezes_on_kill),
        "non_herald_shatters": int(out.non_herald_shatters),
        "packs_with_non_rare_shatter": int(out.packs_with_non_rare_shatter),
        "white_shatters": int(out.white_shatters),
        "magic_shatters": int(out.magic_shatters),
        "rare_shatters": int(out.rare_shatters),
        "damaging_ice_explosions": int(out.damaging_ice_explosions),
        "ice_hits": int(out.ice_hits),
        "ash_overkills": int(out.ash_overkills),
        "damaging_ash_explosions": int(out.damaging_ash_explosions),
        "ash_explosions": int(out.ash_explosions),
        "ash_hits": int(out.ash_hits),
        "packs_with_herald_damage": int(out.packs_with_herald_damage),
        "thunder_bolts": float(out.thunder_bolts),
        "blood_explosions": int(out.blood_explosions),
        "damaging_blood_explosions": int(out.damaging_blood_explosions),
        "blood_hits": int(out.blood_hits),
    }
    if ho_chayula_active:
        ice_events.update(
            {
                "chayula_explosions": int(out.chayula_explosions),
                "damaging_chayula_explosions": int(out.damaging_chayula_explosions),
                "chayula_hits": int(out.chayula_hits),
                "chayula_decay_consumed": float(out.chayula_decay_consumed),
                "packs_with_chayula_damage": int(out.packs_with_chayula_damage),
            }
        )
    return {
        "ice_events": ice_events,
        "t_end": out.t_end,
        "eff_dur": eff_dur,
        "act_dur": act_dur,
        "cap_tot": cap_tot,
        "cap_primary": out.cap_primary,
        "cap_shade": out.cap_shade,
        "cap_grasp": out.cap_grasp,
        "packs_with_secondary_damage": int(out.packs_with_secondary_damage),
        "cap_herald": out.cap_herald,
        "cap_ee": out.cap_ee,
        "cap_extra": out.cap_extra,
        "cap_vol_shades": out.cap_vol_shades,
        "trampletoe_procs": int(out.trampletoe_procs),
        "volatile_shades_procs": int(out.volatile_shades_procs),
        "frozen_spite_procs": int(out.frozen_spite_procs),
        "meta_comet_clear_procs": int(out.meta_comet_clear_procs),
        "cap_meta_comet": out.cap_meta_comet,
        "bv_blades_created": int(out.bv_blades_created),
        "cap_bv_clear": out.cap_bv_clear,
        "sustain_ok": m_sustain_ok,
        "oom_events": int(out.ml_oom_events),
        "min_mana_pct": float(min_pct),
        "chakra_as_uptime_clear": (out.m_chakra_time / out.m_chakra_tot_time) if out.m_chakra_tot_time > 1e-12 else 1.0,
        "clear_dps": layout_clear_dps,
        "clear_primary_dps": layout_clear_dps * (out.cap_primary / cap_denom) if cap_tot > 1e-6 else 0.0,
        "clear_shade_dps": layout_clear_dps * (out.cap_shade / cap_denom) if cap_tot > 1e-6 else 0.0,
        "clear_grasp_dps": layout_clear_dps * (out.cap_grasp / cap_denom) if cap_tot > 1e-6 else 0.0,
        "clear_herald_dps": layout_clear_dps * (out.cap_herald / cap_denom) if cap_tot > 1e-6 else 0.0,
        "ee_clear_dps": layout_clear_dps * (out.cap_ee / cap_denom) if cap_tot > 1e-6 else 0.0,
        "raw_uncapped_clear_dps": raw_tot / act_dur,
        "raw_uncapped_clear_primary_dps": out.raw_primary / act_dur,
        "raw_uncapped_clear_shade_dps": out.raw_shade / act_dur,
        "raw_uncapped_clear_grasp_dps": out.raw_grasp / act_dur,
        "raw_uncapped_ee_clear_dps": out.raw_ee / act_dur,
        "pack_ttk_s": round(eff_dur / 4.0, 3),
        "pack_actual_time_s": round(act_dur / 4.0, 3),
        "packs_cleared_frac": round(out.m_packs_cleared / 4.0, 3),
        "white_killed_frac": round(out.m_whites_killed / 28.0, 3),
        "magic_killed_frac": round(out.m_magics_killed / 8.0, 3),
        "rare_killed_frac": round(out.m_rares_killed / 4.0, 3),
        "surviving_hp_frac": round(out.m_surviving_hp_frac_sum / 4.0, 4),
        "avg_swings_per_pack": round(out.m_swings_sum / 4.0, 2),
        "mana_spend_s": round(out.m_mana_spend / act_dur, 1),
        "earned_grasp_explosions_per_pack": round(out.m_earned_grasp_sum / 4.0, 2),
        "grasp_overlap_hits_per_pack": round(out.m_grasp_overlap_hits_sum / 4.0, 2),
        "remnants_collected_per_pack": round(out.m_remnants_collected_sum / 4.0, 2),
        "shade_echoes_fired": int(out.m_shade_echoes_fired),
        "shade_echoes_skipped_dead": int(out.m_shade_echoes_skipped_dead),
        "shroud_casts_4packs": int(out.m_shroud_casts),
        "shroud_resets_4packs": int(out.m_shroud_resets),
        "momentum_procs_4packs": int(out.m_momentum_procs),
        "ambush_dmg_sample": out.ambush_dmg_sample,
        "ambush_dark_sample": out.ambush_dark_sample,
        "least_ambush_mult": max(out.least_ambush_mult, 0.0),
    }


def eval_active_ignites_step_cpp(
    active_ignites: list[tuple[float, float, float]],
    t_start: float,
    dt_s: float,
) -> tuple[float, float] | None:
    """Invoke the C++17 piecewise-constant Ignite step helper directly (for differential parity testing)."""
    lib = _ACCEL_LIB if _ACCEL_TRIED else _load_combat_accel()
    if lib is None:
        return None
    n = len(active_ignites)
    arr_t = ctypes.c_double * max(1, n)
    exp_a = arr_t(*(float(x[0]) for x in active_ignites)) if n > 0 else arr_t(0.0)
    dps_a = arr_t(*(float(x[1]) for x in active_ignites)) if n > 0 else arr_t(0.0)
    pw_a = arr_t(*(float(x[2]) for x in active_ignites)) if n > 0 else arr_t(0.0)
    out_dt = ctypes.c_double(0.0)
    out_en = ctypes.c_double(0.0)
    lib.inv_eval_active_ignites_step(
        ctypes.c_int32(n),
        exp_a,
        dps_a,
        pw_a,
        ctypes.c_double(t_start),
        ctypes.c_double(dt_s),
        ctypes.byref(out_dt),
        ctypes.byref(out_en),
    )
    return float(out_dt.value), float(out_en.value)
