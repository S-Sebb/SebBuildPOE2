"""Deterministic compiler for all PoE2 1.0.1 Support Gems from ``data/poe2db_1.0/supports_1.0.1.json``.

Compiles every non-excluded support gem record (all 660 modeled supports: 572 non-lineage +
88 obtainable Lineage; excluding unobtainable ``Brutus' Brain`` and ``Catha's Brilliance``)
into structured ``SupportEffect`` field dictionaries, ``mechanic_params``, and ``extra_fields``.

Priority-1 unit & scope invariants enforced here:
- ``constant_stats`` durations/cooldowns are in milliseconds -> converted to seconds (``/ 1000.0``).
- ``constant_stats`` radii/distances are in decimeters (10x metres) -> converted to metres (``/ 10.0``).
- ``minion_fire_damage_%_of_maximum_life_taken_per_minute`` (``Infernal Legion``) -> ``/ 60.0`` for ``%/s``.
- ``base_*_leech_*_permyriad`` (``Life Leech``, ``Mana Leech``) -> ``/ 100.0`` for ``%``.
- ``Stoicism I/II`` explicit cap is ``20%`` (not legacy internal stat key ``30%``).
- ``Adhesive Grenades II`` is ``10%`` more damage per **second** stationary up to ``40%`` (PoE2 1.0.0).
- ``Hulking Minions`` (``minions_are_gigantic``) grants Gigantic: 20% more Life, 20% more Damage, 20% inc size.
- Scoped/conditional damage multipliers (Hit-only, Detonation-only, Aftershock-only, Minion-only,
  Branched-only, Post-Chain/Fork-only, Trap-only, Pursuit/Retreat -100% other-type) are NEVER routed
  into global ``more_damage``.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import paths as _P

EXCLUDED_UNOBTAINABLE_SUPPORTS: frozenset[str] = frozenset({"Brutus' Brain", "Catha's Brilliance"})

# Priority-1/2 evidence for the 7 newly gated unobtainable PoE2 1.0.1 supports (flagged `obtainable_in_101: false`
# in `data/poe2db_1.0/supports_1.0.1.json`):
UNOBTAINABLE_101_EVIDENCE: Mapping[str, str] = {
    "Ballistics": "SkillGemProjectileAccelerationSupportThree removed in PoE2 1.0.0 (Version_1.0.0.txt:1264)",
    "Shock Siphon": "Disabled in Gemcutting since PoE2 0.2.0 (unobtainable legacy support)",
    "Daze": "Empty stats/explicits; replaced/removed in PoE2 0.3.0",
    "Avowed Inexorable Critical": "Legacy variant replaced by Inexorable Critical II (Version_1.0.0.txt:1221)",
    "Frantic Rapid Attacks": "Legacy variant replaced by Rapid Attacks III (Version_1.0.0.txt:1276)",
    "Branching Fissures I": "Removed/unobtainable in PoE2 1.0.0 (Version_1.0.0.txt:1150)",
    "Branching Fissures II": "Removed/unobtainable in PoE2 1.0.0 (Version_1.0.0.txt:1150)",
}

# Typed fields and mechanic_params keys that have real consumers in `unified.sim`.
# Supports whose combat mechanics have NO consumer in `unified.sim` get `sim_modeled=False`
# so unsimulated utility/cosmetic/entity-only supports never displace modeled supports in shortlists.
_SIM_CONSUMED_TYPED_FIELDS: frozenset[str] = frozenset(
    {
        "more_damage",
        "more_hit_dmg",
        "more_spell_dmg",
        "more_proj_dmg",
        "more_ele_attack",
        "more_dot_dmg",
        "more_ailment_mag",
        "more_poison_mag",
        "more_ignite_mag",
        "more_shock_mag",
        "inc_shock_mag",
        "more_minion_dmg",
        "inc_as",
        "more_attack_speed",
        "inc_cast_speed",
        "more_cast_speed",
        "more_skill_speed",
        "inc_aoe",
        "more_aoe",
        "more_duration",
        "inc_duration",
        "inc_cdr",
        "more_cdr",
        "more_crit_chance",
        "inc_crit_chance",
        "inc_curse_effect",
        "pen_ele_res",
        "gain_extra_chaos",
        "extra_projectiles",
        "extra_chains",
        "more_armour_break",
        "gem_lv_bonus",
        "phys_life_leech_pct",
        "phys_mana_leech_pct",
        "remnant_pickup_inc",
        "remnant_effect_inc",
        "combo_cost",
        "combo_finisher_more",
        "more_vs_bleeding",
        "cannot_crit",
        "cannot_freeze",
        "cannot_ignite",
        "cannot_shock",
        "cannot_bleed",
        "cannot_poison",
        "cannot_extract_impale",
        "can_pin",
        "no_ele_dmg",
        "no_chaos_dmg",
    }
)

_SIM_CONSUMED_MP_KEYS: frozenset[str] = frozenset(
    {
        "spell_echo_cascades",
        "unleash_max_seals",
        "trigger_dmg_mult_lo",
        "more_attack_per_ele_ailment",
        "mana_cost_efficiency_inc",
        "more_crit_dmg_bonus",
        "curse_delay_mult",
        "bleed_chance_pct",
        "poison_chance_pct",
        "ignite_faster_pct",
        "armour_break_applies_to_cold",
        "armour_break_applies_to_cold_and_lightning",
        "break_armour_pct_on_freeze_or_electrocute",
        "can_only_damage_low_life",
        "sacrifice_life_pct_on_use",
        "extra_es_cost_pct_of_mana",
        "zero_proj_dmg",
        "zero_melee_dmg",
        "proj_hit_buff_more_melee",
        "melee_hit_buff_more_proj",
        "no_collide_within_m",
        "cadence_lockout_s",
        "unusable_until_moved_m",
        "distance_more_dmg_max",
        "stoicism_more_dmg_per_s",
        "dauntless_more_dmg_cap",
        "clash_more_vs_higher",
        "charged_shots_every_n",
        "retaliate_more_atk_dmg",
        "exploit_weakness_more_dmg",
        "more_spell_dmg_above_90pct_mana",
        "overpowering_fury_extra_phys",
        "bleed_duration_inc",
        "projectiles_fork",
        "minion_non_command_more_dmg",
        "command_skill_cdr_inc",
        "banner_exposure_per_1000_armour_pct",
        "gas_cloud_poison_mag_mult",
        "ward_cost_pct_of_cost",
        "ward_cost_flat",
        "ward_cost_max_pct",
        "added_phys_pct_ward_cost",
        "added_cold_pct_ward_cost",
        "support_double_number_of_cooldown_uses",
        "extra_cooldown_uses",
        "cooldown_uses",
        "more_accuracy",
        "cannot_reload",
        "more_dmg_per_distinct_command",
        "repeat_interval_s",
        "cannot_break_armour",
        "reflect_shock_to_self",
    }
)

_RE_MS_DENOM = re.compile(r"_per_\d+_ms_", re.IGNORECASE)


@dataclass(frozen=True)
class CompiledSupportPayload:
    """Compiled Priority-1 support payload consumed by ``unified.catalog._support_catalog``."""

    name: str
    is_lineage: bool
    obtainable_in_101: bool
    fields: Mapping[str, Any]
    mechanic_params: Mapping[str, Any]
    extra_fields: Mapping[str, Any]


# Unconditional GLOBAL `more_damage` stat keys (verified against exact 1.0.1 explicits).
_GLOBAL_MORE_DMG_KEYS: frozenset[str] = frozenset(
    {
        "support_ancestral_call_damage_+%_final",  # Ahuana's Aid (-50%)
        "support_auto_shotgun_damage_+%_final",  # Streamlined Rounds (-50%)
        "support_deadly_heralds_damage_+%_final",  # Deadly Herald (+30%)
        "support_decay_damage_+%_final",  # Decay (-25%)
        "support_deliberation_damage_+%_final",  # Deliberation (+20%)
        "support_echoing_cry_damage_+%_final",  # Echoing Cry (-40%)
        "support_faster_attacks_damage_+%_final",  # Frantic Rapid Attacks (-50%)
        "support_hourglass_damage_+%_final",  # Hourglass (+30%)
        "support_multiple_damage_+%_final",  # Multishot I/II (-35%/-25%)
        "support_multithrow_damage_+%_final",  # Multitrap (-20%)
        "support_nova_projectiles_damage_+%_final",  # Burst Nova (-50%)
        "support_overpower_damage_+%_final",  # Relentless Stun (-50%)
        "support_short_fuse_damage_+%_final",  # Short Fuse II (-30%)
        "support_spectral_arrows_damage_+%_final_with_non_spectral_projectiles",  # Spectral Twinshot (-30%)
        "support_spell_cascade_damage_+%_final",  # Spell Cascade (-30%)
        "support_zerphis_legacy_damage_+%_final",  # Zerphi's Infamy (+50%)
    }
)

# Hit-only damage multipliers (NEVER routed into global `more_damage` so DoT/ailment scaling stays accurate).
_HIT_ONLY_MORE_DMG_KEYS: frozenset[str] = frozenset(
    {
        "support_additional_fissures_damage_+%_final",  # Seismic Upheaval (-40%), Upheaval (-20%)
        "support_deadly_poison_hit_damage_+%_final",  # Deadly Poison I/II (-25%/-30%)
        "support_deep_cuts_hit_damage_+%_final",  # Deep Cuts I/II (-25%/-30%)
        "support_stronger_ignites_hit_damage_+%_final",  # Searing Flame I/II/III (-10%/-20%/-40%)
        "support_wall_fortress_hit_damage_+%_final",  # Fortress I/II (-40%/-30%)
    }
)

_RE_SCATTERED_PROJ_SPD = re.compile(r"(\d+(?:\.\d+)?)%\s+more\s+Projectile\s+speed", re.IGNORECASE)
_RE_TOXIC_RESIDUE_MAG = re.compile(r"with\s+(\d+(?:\.\d+)?)%\s+more\s+Magnitude", re.IGNORECASE)
_RE_SUBJUGATION_CAP = re.compile(r"up\s+to\s+a\s+maximum\s+of\s+(\d+(?:\.\d+)?)%", re.IGNORECASE)
_RE_STOICISM_CAP = re.compile(r"up\s+to\s+(\d+(?:\.\d+)?)%", re.IGNORECASE)


def _mul_pct(cur: float, pct: float) -> float:
    return cur * max(0.0, 1.0 + pct / 100.0)


def compile_support_record(rec: Mapping[str, Any]) -> CompiledSupportPayload:
    """Deterministically compile one raw ``supports_1.0.1.json`` entry into typed fields + mechanic_params."""
    name = str(rec["name"])
    is_lineage = bool(rec.get("is_lineage", False))
    obtainable = bool(rec.get("obtainable_in_101", True))
    tier_raw = rec.get("tier")
    tier = int(tier_raw) if tier_raw is not None else None
    req_lv = int(rec.get("req_level") or (65 if is_lineage else 1))
    cost_mult = float(rec.get("cost_multiplier_pct", 100) or 100) / 100.0
    res_mult_raw = rec.get("reservation_multiplier_pct")
    res_mult = float(res_mult_raw) / 100.0 if res_mult_raw is not None else 1.0
    add_spirit = int(rec.get("additional_reservation_spirit") or 0)
    res_spirit = int(rec.get("reservation_spirit") or 0)
    spirit_flat = add_spirit + res_spirit
    cooldown_raw = rec.get("cooldown_s")
    cooldown_s = float(cooldown_raw) if cooldown_raw is not None else 0.0
    gem_fams = tuple(str(x) for x in (rec.get("gem_families") or ()) if x)

    const_stats: list[tuple[str, float]] = []
    for item in rec.get("constant_stats") or ():
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            const_stats.append((str(item[0]), float(item[1])))
    ggpk_flags: set[str] = {str(g) for g in (rec.get("ggpk_stats") or ())}
    explicits: tuple[str, ...] = tuple(str(e) for e in (rec.get("explicits") or ()))

    fields: dict[str, Any] = {
        "tier": tier,
        "is_lineage": is_lineage,
        "obtainable_in_101": obtainable,
        "req_lv": req_lv,
        "cost_mult": cost_mult,
        "reservation_mult": res_mult,
        "spirit_cost_flat": spirit_flat,
        "spirit_add": float(spirit_flat),
        "cooldown_s": cooldown_s,
        "gem_family": gem_fams,
    }
    if is_lineage:
        fields["limit_global"] = True

    mp: dict[str, Any] = {}
    ef: dict[str, Any] = {}

    # Typed accumulators (only emitted when non-default so curated backfill stays clean).
    more_damage = 1.0
    more_hit_dmg = 1.0
    more_spell_dmg = 1.0
    more_proj_dmg = 1.0
    more_ele_attack = 1.0
    more_dot_dmg = 1.0
    more_ailment_mag = 1.0
    more_poison_mag = 1.0
    more_ignite_mag = 1.0
    more_shock_mag = 1.0
    inc_shock_mag = 0.0
    more_minion_dmg = 1.0
    more_minion_life = 1.0
    more_totem_dmg = 1.0
    inc_as = 0.0
    more_attack_speed = 1.0
    inc_cast_speed = 0.0
    more_cast_speed = 1.0
    more_skill_speed = 1.0
    inc_aoe = 0.0
    more_aoe = 1.0
    more_duration = 1.0
    inc_duration = 0.0
    inc_cdr = 0.0
    more_cdr = 1.0
    more_crit_chance = 1.0
    inc_crit_chance = 0.0
    inc_curse_effect = 0.0
    pen_ele_res = 0.0
    gain_extra_chaos = 0.0
    extra_projectiles = 0
    extra_chains = 0
    inc_proj_speed = 0.0
    more_proj_speed = 1.0
    more_armour_break = 1.0
    gem_lv_bonus = 0
    phys_life_leech_pct = 0.0
    phys_mana_leech_pct = 0.0
    remnant_pickup_inc = 0.0
    remnant_effect_inc = 0.0
    combo_cost = 0
    combo_finisher_more = 1.0
    more_vs_bleeding = 0.0
    cannot_crit = False
    cannot_freeze = False
    cannot_ignite = False
    cannot_shock = False
    cannot_bleed = False
    cannot_poison = False
    cannot_extract_impale = False
    can_pin = False
    no_ele_dmg = False
    no_chaos_dmg = False

    # Process `constant_stats` deterministically.
    _has_seal_repeats = any(k == "skill_rapid_fire_repeats_per_broken_seal" for k, _ in const_stats)
    for key, val in const_stats:
        if key in _GLOBAL_MORE_DMG_KEYS:
            if val != 0.0:
                more_damage = _mul_pct(more_damage, val)
        elif key in _HIT_ONLY_MORE_DMG_KEYS:
            if val != 0.0:
                more_hit_dmg = _mul_pct(more_hit_dmg, val)
        elif key == "support_controlled_destruction_spell_damage_+%_final":
            more_spell_dmg = _mul_pct(more_spell_dmg, val)
            mp["spell_hit_only"] = True
        elif key == "support_slow_cast_spell_damage_+%_final":
            more_spell_dmg = _mul_pct(more_spell_dmg, val)
        elif key == "support_deceleration_projectile_damage_+%_final":
            more_proj_dmg = _mul_pct(more_proj_dmg, val)
        elif key == "support_attack_skills_elemental_damage_+%_final":
            more_ele_attack = _mul_pct(more_ele_attack, val)
        elif key in (
            "support_acrimony_damage_over_time_+%_final",
            "support_derange_damage_over_time_+%_final",
            "support_rapid_decay_damage_over_time_+%_final",
        ):
            more_dot_dmg = _mul_pct(more_dot_dmg, val)
            mp["more_non_ailment_dot"] = round(more_dot_dmg - 1.0, 6)
        elif key == "support_swift_affliction_damaging_ailment_effect_+%_final":
            more_ailment_mag = _mul_pct(more_ailment_mag, val)
            mp["more_damaging_ailment_mag"] = val / 100.0
        elif key == "support_deadly_poison_poison_effect_+%_final":
            more_poison_mag = _mul_pct(more_poison_mag, val)
        elif key in (
            "support_stronger_ignites_ignite_effect_+%_final",
            "support_scouring_flame_ignite_effect_+%_final",
        ):
            more_ignite_mag = _mul_pct(more_ignite_mag, val)
        elif key == "shock_effect_+%":
            inc_shock_mag += val / 100.0
            mp["inc_shock_mag"] = val / 100.0
        elif key in ("feeding_frenzy_minion_damage_+%_final", "support_meat_shield_minion_damage_+%_final"):
            more_minion_dmg = _mul_pct(more_minion_dmg, val)
        elif (
            key == "feeding_frenzy_minion_damage_taken_+%_final"
            or key == "support_minion_defensive_stance_minion_damage_taken_+%_final"
        ):
            mp["minion_more_dmg_taken"] = round(1.0 + val / 100.0, 6)
        elif key == "support_trusty_companion_minion_life_+%_final":
            more_minion_life = _mul_pct(more_minion_life, val)
        elif key == "support_minion_damage_with_non_command_skills_+%_final":
            mp["minion_non_command_more_dmg"] = max(0.0, 1.0 + val / 100.0)
        elif key == "minion_command_skill_cooldown_speed_+%":
            mp["command_skill_cdr_inc"] = val / 100.0
        elif key == "support_command_skill_damage_+%_final":
            mp["command_skill_more_dmg"] = round(1.0 + val / 100.0, 6)
        elif key == "attack_speed_+%":
            inc_as += val / 100.0
        elif key in (
            "support_auto_shotgun_attack_speed_+%_final",
            "support_dual_cascade_aftershocks_attack_speed_+%_final",
        ):
            more_attack_speed = _mul_pct(more_attack_speed, val)
        elif key == "base_cast_speed_+%":
            inc_cast_speed += val / 100.0
        elif key in ("support_multicast_cast_speed_+%_final", "support_slow_cast_cast_speed_+%_final"):
            more_cast_speed = _mul_pct(more_cast_speed, val)
        elif key in ("support_scattershot_skill_speed_+%_final", "support_additional_fissures_skill_speed_+%_final"):
            more_skill_speed = _mul_pct(more_skill_speed, val)
        elif key == "support_mobile_assault_skill_speed_+%_final":
            # Hit and Run: 40% more Skill Speed, gated on 10m movement requirement!
            mp["hit_and_run_more_speed"] = val / 100.0
        elif key in ("base_skill_area_of_effect_+%", "support_zerphis_legacy_area_of_effect_+%"):
            inc_aoe += val / 100.0
        elif key in (
            "support_corrupting_cry_area_of_effect_+%_final",
            "support_echoing_cry_area_of_effect_+%_final",
            "support_spell_cascade_area_of_effect_+%_final",
            "support_upheaval_area_of_effect_+%_final",
            "support_approaching_storms_area_of_effect_+%_final",
        ):
            more_aoe = _mul_pct(more_aoe, val)
        elif key in (
            "support_chaotic_assassination_skill_effect_duration_+%_final",
            "support_impending_doom_curse_duration_+%_final",
            "support_reduced_duration_skill_effect_duration_+%_final",
            "support_swift_affliction_skill_effect_and_damaging_ailment_duration_+%_final",
        ):
            more_duration = _mul_pct(more_duration, val)
            if key == "support_swift_affliction_skill_effect_and_damaging_ailment_duration_+%_final":
                mp["less_ailment_and_skill_duration"] = abs(val) / 100.0
        elif key in ("base_cooldown_speed_+%", "support_cooldown_reduction_cooldown_recovery_+%"):
            inc_cdr += val / 100.0
        elif key == "base_cooldown_speed_+%_final":
            more_cdr = _mul_pct(more_cdr, val)
            mp["more_cdr"] = val / 100.0
        elif key == "support_crit_cooldown_crit_chance_+%_final":
            more_crit_chance = _mul_pct(more_crit_chance, val)
        elif key == "curse_effect_+%":
            inc_curse_effect += val / 100.0
        elif key == "base_penetrate_elemental_resistances_%":
            pen_ele_res += val / 100.0
        elif key == "non_skill_base_all_damage_%_to_gain_as_chaos":
            gain_extra_chaos += val / 100.0
        elif key == "number_of_additional_projectiles":
            extra_projectiles += round(val)
        elif key == "number_of_chains":
            extra_chains += round(val)
        elif key == "base_projectile_speed_+%":
            inc_proj_speed += val / 100.0
        elif key == "support_slower_projectiles_projectile_speed_+%_final":
            more_proj_speed = _mul_pct(more_proj_speed, val)
        elif key == "support_increased_armour_break_armour_break_amount_+%_final":
            more_armour_break = _mul_pct(more_armour_break, val)
        elif key in (
            "supported_active_skill_gem_level_+",
            "supported_chaos_skill_gem_level_+",
            "supported_cold_skill_gem_level_+",
            "supported_fire_skill_gem_level_+",
            "supported_lightning_skill_gem_level_+",
            "supported_minion_skill_gem_level_+",
            "supported_physical_skill_gem_level_+",
        ):
            gem_lv_bonus += round(val)
        elif key == "base_life_leech_from_physical_attack_damage_permyriad":
            phys_life_leech_pct += val / 100.0
        elif key == "base_mana_leech_from_physical_attack_damage_permyriad":
            phys_mana_leech_pct += val / 100.0
        elif key == "remnant_pickup_range_+%":
            remnant_pickup_inc += val / 100.0
        elif key == "remnant_effect_+%":
            remnant_effect_inc += val / 100.0
        elif key == "support_combo_finisher_required_number_of_combo_stacks":
            combo_cost = max(combo_cost, round(val))
        elif key == "support_combo_finisher_damage_+%_final":
            combo_finisher_more = _mul_pct(combo_finisher_more, val)
        elif key == "support_bloodlust_melee_physical_damage_+%_final_vs_bleeding_enemies":
            more_vs_bleeding = (1.0 + more_vs_bleeding) * (1.0 + val / 100.0) - 1.0
        elif key == "base_number_of_additional_fissures":
            ef["additional_fissures"] = round(val)
            mp["additional_fissures"] = round(val)
        # Special unit conversions & priority-1 trap overrides
        elif key == "minion_fire_damage_%_of_maximum_life_taken_per_minute":
            mp["minion_self_burn_life_pct_per_s"] = round(val / 60.0, 6)
        elif key == "support_no_fear_damage_+%_final_per_second_up_to_30%":
            # PoE2 1.0.0: explicit cap is 20% (not legacy internal stat key 30%).
            cap_pct = 20.0
            for ex in explicits:
                if m := _RE_STOICISM_CAP.search(ex):
                    cap_pct = float(m.group(1))
                    break
            mp["stoicism_more_dmg_per_s"] = val / 100.0
            mp["stoicism_more_dmg_cap"] = cap_pct / 100.0
            mp["stoicism_resets_on_dodge_or_travel"] = True
        elif key == "grenade_hit_damage_+%_final_per_500_ms_stopped_up_to_cap":
            # PoE2 1.0.0: Adhesive Grenades II is 10% more Damage per SECOND stationary (not per 500ms).
            mp["grenade_more_dmg_per_s_stationary"] = val / 100.0
        elif key == "grenade_hit_damage_+%_final_per_500_ms_stopped_cap":
            mp["grenade_more_dmg_stationary_cap"] = val / 100.0
        elif key == "support_measured_speed_attack_speed_+%_final_per_stack":
            mp["cadence_more_as_per_stack"] = val / 100.0
        elif key == "support_measured_speed_maximum_stacks":
            mp["cadence_max_stacks"] = round(val)
        elif key == "support_measured_speed_disabled_ms":
            mp["cadence_lockout_s"] = val / 1000.0
        elif key == "skill_unusable_until_moved_X_distance":
            mp["unusable_until_moved_m"] = val / 10.0
        elif key == "enemies_within_x_units_avoid_your_projectiles":
            mp["no_collide_within_m"] = val / 10.0
        elif key == "base_skill_gain_es_cost_%_of_mana_cost":
            mp["extra_es_cost_pct_of_mana"] = val / 100.0
        elif key == "sacrifice_%_life_on_skill_use":
            mp["sacrifice_life_pct_on_use"] = val / 100.0
        elif key == "support_spell_echo_number_of_echo_cascades":
            mp["spell_echo_cascades"] = round(val)
        elif key == "echoed_spell_area_of_effect_+%":
            mp["echoed_spell_inc_aoe"] = val / 100.0
        elif key == "support_tempered_valour_%_armour_to_apply_to_elemental_damage":
            mp["banner_placed_only"] = True
            mp["banner_armour_applies_to_ele_pct"] = val
        elif key == "support_tempered_valour_deflection_rating_%_of_evasion_rating":
            mp["banner_placed_only"] = True
            mp["banner_deflection_pct_evasion"] = val
        elif key == "support_tempered_valour_banner_applies_%_elemental_exposure_per_1000_armour":
            mp["banner_placed_only"] = True
            mp["banner_exposure_per_1000_armour_pct"] = val
            cap_val = 50.0
            for ex in explicits:
                if m := _RE_SUBJUGATION_CAP.search(ex):
                    cap_val = float(m.group(1))
                    break
            mp["banner_exposure_cap_pct"] = cap_val
        elif key == "support_long_fuse_detonation_damage_+%_final":
            mp["detonation_more_dmg"] = round(1.0 + val / 100.0, 6)
        elif key == "aftershock_damage_+%_final_from_support_dual_cascade_aftershocks":
            mp["aftershock_more_dmg"] = round(1.0 + val / 100.0, 6)
        elif key == "aftershock_area_of_effect_+%_final_from_support_dual_cascade_aftershocks":
            mp["aftershock_more_aoe"] = round(1.0 + val / 100.0, 6)
        elif key == "branching_fissure_damage_+%_final":
            mp["branching_fissure_more_dmg"] = round(1.0 + val / 100.0, 6)
        elif key == "branching_fissure_area_of_effect_+%_final":
            mp["branching_fissure_more_aoe"] = round(1.0 + val / 100.0, 6)
        elif key == "support_chain_hit_damage_+%_final_after_chaining":
            mp["post_chain_more_dmg"] = round(1.0 + val / 100.0, 6)
        elif key == "support_fork_forked_projectile_damage_+%_final":
            mp["forked_proj_more_dmg"] = round(1.0 + val / 100.0, 6)
        elif key == "support_advancing_assault_projectile_damage_+%_final":
            if val <= -100.0:
                mp["zero_proj_dmg"] = True
            else:
                mp["proj_dmg_mult"] = round(1.0 + val / 100.0, 6)
        elif key in (
            "support_advancing_assault_melee_damage_+%_final_if_projectile_attack_damage_hit_in_past_4_seconds",
            "support_advancing_assault_melee_damage_+%_final_if_projectile_attack_damage_hit_in_past_8_seconds",
        ):
            mp["proj_hit_buff_more_melee"] = val / 100.0
            mp["recent_window_s"] = 4.0 if "4_seconds" in key else 8.0
        elif key == "support_retreating_assault_melee_damage_+%_final":
            if val <= -100.0:
                mp["zero_melee_dmg"] = True
            else:
                mp["melee_dmg_mult"] = round(1.0 + val / 100.0, 6)
        elif key in (
            "support_retreating_assault_projectile_damage_+%_final_if_melee_hit_in_past_4_seconds",
            "support_retreating_assault_projectile_damage_+%_final_if_melee_hit_in_past_8_seconds",
        ):
            mp["melee_hit_buff_more_proj"] = val / 100.0
            mp["recent_window_s"] = 4.0 if "4_seconds" in key else 8.0
        elif key == "support_far_combat_attack_damage_+%_final_from_distance":
            mp["distance_more_dmg_max"] = val / 100.0
            mp["distance_full_m"] = 7.0
            mp["distance_zero_m"] = 3.5
        elif key == "support_elemental_armament_attack_damage_+%_final_per_elemental_ailment_on_target":
            mp["more_attack_per_ele_ailment"] = val / 100.0
        elif key == "support_randomise_lower_damage_+%_final":
            mp["trigger_dmg_mult_lo"] = round(1.0 + val / 100.0, 6)
        elif key == "support_randomise_higher_damage_+%_final":
            mp["trigger_dmg_mult_hi"] = round(1.0 + val / 100.0, 6)
        elif key == "support_randomise_lower_recover_%_cost_on_use":
            mp["cost_recover_lo"] = val / 100.0
        elif key == "support_randomise_higher_recover_%_cost_on_use":
            mp["cost_recover_hi"] = val / 100.0
        elif key == "support_spell_damage_+%_final_while_above_90%_maximum_mana":
            mp["more_spell_dmg_above_90pct_mana"] = val / 100.0
        elif key == "base_mana_cost_efficiency_+%":
            mp["mana_cost_efficiency_inc"] = val / 100.0
        elif key == "support_additional_accurary_rating_+%_final":
            mp["more_accuracy"] = val / 100.0
        elif key == "support_overextend_critical_strike_multiplier_+%_final":
            mp["more_crit_dmg_bonus"] = val / 100.0
        elif key == "support_focus_curse_curse_delay_+%_final" or key == "support_ritual_curse_curse_delay_+%_final":
            mp["curse_delay_mult"] = round(1.0 + val / 100.0, 6)
        elif key == "curse_area_of_effect_+%":
            mp["curse_inc_aoe"] = val / 100.0
        elif key == "energy_generated_+%":
            mp["inc_energy_generated"] = val / 100.0
        elif key == "support_chain_reaction_damage_+%_final" or key == "support_trap_damage_+%_final":
            mp["trap_more_dmg"] = round(1.0 + val / 100.0, 6)
        elif key == "support_deliberation_movement_speed_penalty_+%_final_while_performing_action":
            mp["more_ms_penalty_while_using"] = val / 100.0
        elif key == "support_attack_damage_spirit_cost_attack_damage_+%_on_low_life":
            mp["inc_attack_dmg_on_low_life"] = val / 100.0
        elif key == "base_chance_to_inflict_bleeding_%":
            mp["bleed_chance_pct"] = val
        elif key == "base_chance_to_poison_on_hit_%":
            mp["poison_chance_pct"] = val
        elif key == "support_ignition_chance_to_ignite_+%_final":
            mp["more_ignite_chance"] = val / 100.0
        elif (
            key == "support_conduction_chance_to_shock_+%_final"
            or key == "support_lasting_shock_chance_to_shock_+%_final"
        ):
            mp["more_shock_chance"] = val / 100.0
        elif key == "faster_burn_%":
            mp["ignite_faster_pct"] = val
        elif key == "support_hourglass_display_cooldown_time_ms":
            if cooldown_s <= 0.0:
                cooldown_s = val / 1000.0
                fields["cooldown_s"] = cooldown_s
        elif key == "support_double_barrel_crossbow_reload_speed_-%_final":
            # Priority-1: positive val (30 / 20) means 30% / 20% LESS reload speed (`0.70 / 0.80` multiplier).
            mp["reload_speed_more"] = round(max(0.0, 1.0 - val / 100.0), 6)
            mp["support_double_barrel_crossbow_reload_speed_+%_final"] = -val
        elif key == "base_skill_ward_cost_as_%_of_life_and_mana_cost":
            mp["ward_cost_pct_of_cost"] = val / 100.0
        elif key == "base_ward_cost_+":
            mp["ward_cost_flat"] = val
        elif key == "base_ward_cost_+_%_of_maximum_ward":
            mp["ward_cost_max_pct"] = val / 100.0
        elif key == "added_physical_damage_%_ward_cost":
            mp["added_phys_pct_ward_cost"] = val / 100.0
        elif key == "added_cold_damage_%_ward_cost":
            mp["added_cold_pct_ward_cost"] = val / 100.0
        elif key == "added_cooldown_count_if_not_instant":
            mp["extra_cooldown_uses"] = round(val)
        elif key == "base_added_cooldown_count":
            mp["extra_cooldown_uses"] = int(mp.get("extra_cooldown_uses", 0)) + round(val)
        elif key == "base_maximum_seals_for_skill":
            if _has_seal_repeats:
                mp["unleash_max_seals"] = round(val)
            else:
                mp[key] = val
        elif key == "support_%_of_total_cast_time_as_base_skill_seal_gain_interval":
            if _has_seal_repeats:
                mp["unleash_seal_interval_cast_mult"] = val / 100.0
            else:
                mp[key] = val
        elif key == "support_spell_rapid_fire_repeat_use_damage_+%_final":
            if _has_seal_repeats:
                mp["unleash_repeat_dmg_mult"] = round(max(0.0, 1.0 + val / 100.0), 6)
            else:
                mp[key] = val
        elif key == "skill_rapid_fire_repeats_per_broken_seal":
            mp["unleash_repeats_per_seal"] = round(val)
        elif key == "skill_cannot_be_used_unless_stationary_for_X_ms":
            mp["dauntless_stationary_req_s"] = round(val / 1000.0, 6)
        elif key == "support_unmoving_damage_+%_final_per_250_ms_stationary":
            mp["dauntless_more_dmg_per_250ms"] = val / 100.0
        elif key == "support_unmoving_damage_multiplier_cap":
            mp["dauntless_more_dmg_cap"] = val / 100.0
        elif key == "support_melee_damage_+%_final_vs_higher_percent_life_target":
            mp["clash_more_vs_higher"] = val / 100.0
        elif key == "support_melee_damage_+%_final_vs_lower_percent_life_target":
            mp["clash_more_vs_lower"] = val / 100.0
        elif key == "support_charged_shots_applies_every_X_shots":
            mp["charged_shots_every_n"] = round(val)
        elif key == "support_charged_shots_%_damage_to_gain_as_lightning":
            mp["charged_shots_extra_light"] = val / 100.0
        elif key == "support_charged_shots_recover_%_mana_cost_on_use":
            mp["charged_shots_mana_recover_pct"] = val / 100.0
        elif key == "support_max_attack_damage_+%_final_if_current_poise_is_nonzero":
            mp["retaliate_more_atk_dmg"] = val / 100.0
        elif key == "support_gem_consume_enemy_fully_broken_armour_to_gain_damage_+%_final":
            mp["exploit_weakness_more_dmg"] = val / 100.0
        elif key == "support_fury_buff_grant_%_added_physical_damage":
            mp["overpowering_fury_extra_phys"] = val / 100.0
        elif key == "support_fury_base_buff_duration":
            mp["overpowering_fury_dur_s"] = round(val / 1000.0, 6)
        elif key == "base_bleed_duration_+%":
            mp["bleed_duration_inc"] = val / 100.0
        elif key == "support_break_%_armour_on_freeze_or_electrocute":
            mp["break_armour_pct_on_freeze_or_electrocute"] = val
        elif key == "support_djinn_lineage_damage_+%_final_per_different_command_in_last_8_seconds":
            mp["more_dmg_per_distinct_command"] = val / 100.0
        elif key == "support_lundaras_gale_base_repeat_interval_ms":
            mp["repeat_interval_s"] = round(val / 1000.0, 6)
        else:
            # Generic unit-normalized archival into `mechanic_params` so no GGPK stat is lost.
            kl = key.lower()
            is_ms_key = (
                (kl.endswith("_ms") or (kl.endswith(("_duration", "_duration_override")) and "%" not in kl))
                or "duration_x_ms" in kl
                or "duration_ms_" in kl
                or ("_ms_" in kl and "+%" not in kl and "_%" not in kl and not _RE_MS_DENOM.search(kl))
            )
            if is_ms_key:
                mp[f"{key}_s"] = round(val / 1000.0, 6)
            elif kl.endswith("_per_minute") or "_per_minute_" in kl:
                mp[f"{key}_per_s"] = round(val / 60.0, 6)
            elif (
                "%" not in kl
                and (
                    "number_of_" not in kl or key == "support_greatwood_number_of_active_totems_in_base_radius_to_track"
                )
                and (
                    key.endswith(("_radius", "_distance_limit", "_distance_override"))
                    or "_radius_" in kl
                    or "_distance_" in kl
                    or "_within_x_units_" in kl
                )
            ):
                mp[f"{key}_m"] = round(val / 10.0, 6)
            elif key.endswith("_permyriad") or "_permyriad_" in kl:
                mp[f"{key}_pct"] = round(val / 100.0, 6)
            else:
                mp[key] = val

    # Process `ggpk_stats` boolean flags deterministically.
    if "global_cannot_crit" in ggpk_flags:
        cannot_crit = True
        mp["cannot_crit"] = True
    if "never_freeze" in ggpk_flags:
        cannot_freeze = True
    if "never_ignite" in ggpk_flags:
        cannot_ignite = True
    if "never_shock" in ggpk_flags:
        cannot_shock = True
    if "cannot_inflict_elemental_ailments" in ggpk_flags or "active_skill_never_freeze_shock_ignite" in ggpk_flags:
        cannot_freeze = True
        cannot_ignite = True
        cannot_shock = True
        ef["cannot_inflict_ele_ailments"] = True
    if "cannot_cause_bleeding" in ggpk_flags:
        cannot_bleed = True
        ef["cannot_inflict_bleeding"] = True
    if "cannot_extract_impale" in ggpk_flags:
        cannot_extract_impale = True
    if "support_pin_physical_damage_can_pin" in ggpk_flags:
        can_pin = True
    if "deal_no_elemental_damage" in ggpk_flags:
        no_ele_dmg = True
    if "base_deal_no_chaos_damage" in ggpk_flags:
        no_chaos_dmg = True
    if "skill_cannot_generate_frenzy_charges" in ggpk_flags:
        ef["cannot_generate_frenzy_charges"] = True
    if "minions_are_gigantic" in ggpk_flags:
        # Verified live poe2db.tw/us/Gigantic: 20% more Max Life, 20% more Damage, 20% increased size.
        more_minion_dmg = _mul_pct(more_minion_dmg, 20.0)
        more_minion_life = _mul_pct(more_minion_life, 20.0)
        mp["minions_are_gigantic"] = True
        mp["minion_size_inc"] = 0.20
    if "fully_broken_armour_and_sundered_armour_you_inflict_also_applies_to_cold_damage" in ggpk_flags:
        mp["armour_break_applies_to_cold"] = True
    if "shocks_reflected_to_self" in ggpk_flags:
        mp["reflect_shock_to_self"] = True
    if "cannot_break_armour" in ggpk_flags:
        mp["cannot_break_armour"] = True
    if "cannot_pin" in ggpk_flags:
        mp["cannot_pin"] = True
    if "cannot_inflict_blind" in ggpk_flags:
        mp["cannot_blind"] = True
    if "projectiles_fork" in ggpk_flags:
        mp["projectiles_fork"] = True
    if "always_pierce" in ggpk_flags:
        mp["pierce_all"] = True
    if "projectiles_nova" in ggpk_flags:
        mp["nova_pattern"] = True
    if "strikes_are_ancestrally_boosted" in ggpk_flags:
        mp["strikes_are_ancestrally_boosted"] = True
    if "grenade_skill_does_not_bounce_off_ground" in ggpk_flags:
        mp["grenades_stop_on_land"] = True
    if "final_strike_is_ancestrally_boosted" in ggpk_flags:
        mp["final_strike_ancestrally_boosted"] = True
    for g in sorted(ggpk_flags):
        if g not in mp and g not in (
            "global_cannot_crit",
            "never_freeze",
            "never_ignite",
            "never_shock",
            "cannot_inflict_elemental_ailments",
            "active_skill_never_freeze_shock_ignite",
            "cannot_cause_bleeding",
            "cannot_extract_impale",
            "deal_no_elemental_damage",
            "base_deal_no_chaos_damage",
            "minions_are_gigantic",
        ):
            mp.setdefault(g, True)

    # Explicit-only PoE2 1.0.1 supports (empty `constant_stats` in GGPK).
    if name == "Toxic Residue":
        mag = 15.0
        for ex in explicits:
            if m := _RE_TOXIC_RESIDUE_MAG.search(ex):
                mag = float(m.group(1))
                break
        mp["gas_cloud_applies_poison_residue"] = True
        mp["gas_cloud_poison_mag_mult"] = round(1.0 + mag / 100.0, 6)
    elif name == "Scattered Fragments":
        spd_pct = 30.0
        for ex in explicits:
            if m := _RE_SCATTERED_PROJ_SPD.search(ex):
                spd_pct = float(m.group(1))
                break
        more_proj_speed = _mul_pct(more_proj_speed, spd_pct)
        mp["fragment_random_spread"] = True
        mp["fragment_min_dist_override"] = 1
        mp["fragment_max_dist_override"] = 90
        mp["fragment_normal_dist"] = True
    elif name == "Hulking Minions" and "minions_are_gigantic" not in mp:
        more_minion_dmg = _mul_pct(more_minion_dmg, 20.0)
        more_minion_life = _mul_pct(more_minion_life, 20.0)
        mp["minions_are_gigantic"] = True
        mp["minion_size_inc"] = 0.20

    # Emit non-default typed fields.
    def _set_if(k: str, val: Any, default: Any) -> None:
        if val != default:
            fields[k] = val

    _set_if("more_damage", round(more_damage, 6), 1.0)
    _set_if("more_hit_dmg", round(more_hit_dmg, 6), 1.0)
    _set_if("more_spell_dmg", round(more_spell_dmg, 6), 1.0)
    _set_if("more_proj_dmg", round(more_proj_dmg, 6), 1.0)
    _set_if("more_ele_attack", round(more_ele_attack, 6), 1.0)
    _set_if("more_dot_dmg", round(more_dot_dmg, 6), 1.0)
    _set_if("more_ailment_mag", round(more_ailment_mag, 6), 1.0)
    _set_if("more_poison_mag", round(more_poison_mag, 6), 1.0)
    _set_if("more_ignite_mag", round(more_ignite_mag, 6), 1.0)
    _set_if("more_shock_mag", round(more_shock_mag, 6), 1.0)
    _set_if("inc_shock_mag", round(inc_shock_mag, 6), 0.0)
    _set_if("more_minion_dmg", round(more_minion_dmg, 6), 1.0)
    _set_if("more_minion_life", round(more_minion_life, 6), 1.0)
    _set_if("more_totem_dmg", round(more_totem_dmg, 6), 1.0)
    _set_if("inc_as", round(inc_as, 6), 0.0)
    _set_if("more_attack_speed", round(more_attack_speed, 6), 1.0)
    _set_if("inc_cast_speed", round(inc_cast_speed, 6), 0.0)
    _set_if("more_cast_speed", round(more_cast_speed, 6), 1.0)
    _set_if("more_skill_speed", round(more_skill_speed, 6), 1.0)
    _set_if("inc_aoe", round(inc_aoe, 6), 0.0)
    _set_if("more_aoe", round(more_aoe, 6), 1.0)
    _set_if("more_duration", round(more_duration, 6), 1.0)
    _set_if("inc_duration", round(inc_duration, 6), 0.0)
    _set_if("inc_cdr", round(inc_cdr, 6), 0.0)
    _set_if("more_cdr", round(more_cdr, 6), 1.0)
    _set_if("more_crit_chance", round(more_crit_chance, 6), 1.0)
    _set_if("inc_crit_chance", round(inc_crit_chance, 6), 0.0)
    _set_if("inc_curse_effect", round(inc_curse_effect, 6), 0.0)
    _set_if("pen_ele_res", round(pen_ele_res, 6), 0.0)
    _set_if("gain_extra_chaos", round(gain_extra_chaos, 6), 0.0)
    _set_if("extra_projectiles", extra_projectiles, 0)
    _set_if("extra_chains", extra_chains, 0)
    _set_if("inc_proj_speed", round(inc_proj_speed, 6), 0.0)
    _set_if("more_proj_speed", round(more_proj_speed, 6), 1.0)
    _set_if("more_armour_break", round(more_armour_break, 6), 1.0)
    _set_if("gem_lv_bonus", gem_lv_bonus, 0)
    _set_if("phys_life_leech_pct", round(phys_life_leech_pct, 6), 0.0)
    _set_if("phys_mana_leech_pct", round(phys_mana_leech_pct, 6), 0.0)
    _set_if("remnant_pickup_inc", round(remnant_pickup_inc, 6), 0.0)
    _set_if("remnant_effect_inc", round(remnant_effect_inc, 6), 0.0)
    _set_if("combo_cost", combo_cost, 0)
    _set_if("combo_finisher_more", round(combo_finisher_more, 6), 1.0)
    _set_if("more_vs_bleeding", round(more_vs_bleeding, 6), 0.0)
    _set_if("cannot_crit", cannot_crit, False)
    _set_if("cannot_freeze", cannot_freeze, False)
    _set_if("cannot_ignite", cannot_ignite, False)
    _set_if("cannot_shock", cannot_shock, False)
    _set_if("cannot_bleed", cannot_bleed, False)
    _set_if("cannot_poison", cannot_poison, False)
    _set_if("cannot_extract_impale", cannot_extract_impale, False)
    _set_if("can_pin", can_pin, False)
    _set_if("no_ele_dmg", no_ele_dmg, False)
    _set_if("no_chaos_dmg", no_chaos_dmg, False)

    # Honest `sim_modeled` flag: True iff at least one typed field or mechanic_param is consumed by `unified.sim`.
    has_sim_field = any(k in _SIM_CONSUMED_TYPED_FIELDS for k in fields)
    has_sim_mp = any(k in _SIM_CONSUMED_MP_KEYS for k in mp)
    fields["sim_modeled"] = bool(has_sim_field or has_sim_mp)

    return CompiledSupportPayload(
        name=name,
        is_lineage=is_lineage,
        obtainable_in_101=obtainable,
        fields=fields,
        mechanic_params=mp,
        extra_fields=ef,
    )


@functools.lru_cache(maxsize=2)
def compile_all_101_supports(poe2db_dir: Path = _P.POE2DB_DIR) -> dict[str, CompiledSupportPayload]:
    """Compile all non-excluded PoE2 1.0.1 supports from ``supports_1.0.1.json``."""
    fp = poe2db_dir / "supports_1.0.1.json"
    if not fp.is_file():
        return {}
    doc = json.loads(fp.read_text(encoding="utf-8"))
    out: dict[str, CompiledSupportPayload] = {}
    for rec in doc.get("supports", ()):
        if not isinstance(rec, Mapping):
            continue
        name = str(rec.get("name") or "")
        if not name or name in EXCLUDED_UNOBTAINABLE_SUPPORTS:
            continue
        out[name] = compile_support_record(rec)
    return out
