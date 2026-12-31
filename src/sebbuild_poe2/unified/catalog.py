"""Priority-1 PoE2 1.0+ datamine-driven catalog for skills, supports, bases, rares, and uniques.

Zero hardcoded per-build allowlists, zero model-memory guesses, and ZERO mutation of global
``core.item_model.BASES``:
- Skills are parsed from exact ``Level Effect`` tables in ``data/poe2db_1.0/<Skill>.txt`` + ``core.gem_meta``.
- Supports combine Priority-1 ``data/poe2db_1.0/*.txt`` stats with ``core.mechanics.PERSISTENT_SPIRIT_SUPPORT_EFFECTS``
  and real ``core.gem_meta`` tiers; unknown/unmodeled supports raise explicit ``ValueError``.
- Bases live in a strictly local ``_UNIFIED_BASES`` map (never mutating ``im.BASES``) covering all weapon classes.
- Rare items are constructed strictly through ``core.item_model`` mod tables and validated against ``core.roll_policy``
  (including exact T1/T2 density tracking so Chase rares always satisfy ``RARE_MAX_T1["chase"] == 2``).
- Uniques reuse ``core.item_model`` builders with verified market quotes from
  ``data/poe2db_1.0/special_variant_market_2026-12-16.json``.
"""

from __future__ import annotations

import functools
import json
import math
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import support_effects_101 as se101
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

__all__ = [
    "SkillLevelRow",
    "SkillMechanics",
    "SkillSpec",
    "SupportEffect",
    "UniqueCatalogEntry",
    "all_base_items",
    "belt_charm_slots",
    "build_stage_flasks_and_charms",
    "build_stage_rare_item",
    "finalize_unified_item",
    "get_base_def",
    "get_support_effect",
    "legal_armour_bases",
    "legal_skills_for_spec",
    "legal_uniques_for_stage",
    "legal_weapon_bases",
    "load_skill_spec",
    "load_unique_market_prices",
    "make_belmunds_bane",
    "make_blood_price",
    "make_cradle_of_blood",
    "make_greentusk",
    "make_original_sin",
    "make_oros_sacrifice",
    "make_unified_mageblood",
    "make_unset_ring_rare",
    "make_valakos_roar",
    "skill_weapon_requirements_ok",
    "weapon_reqs_compatible",
]

# ===========================================================================
# 1. Priority-1 Skill Parser (`data/poe2db_1.0/*.txt` + `core.gem_meta`)
# ===========================================================================


@dataclass(frozen=True)
class SkillLevelRow:
    """Exact level-indexed skill parameters for a single gem level."""

    level: int
    req_lv: int
    mana: float
    ad_pct: float
    extra_fields: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class SkillMechanics:
    """Declarative Priority-1 PoE2 1.0+ skill mechanics consumed generically by ``unified.sim``."""

    # Ground & debuff application
    creates_shocked_ground_dur_s: float = 0.0  # Blade Conduit: 4.0s Shocked Ground (Blade_Conduit.txt:56)
    inflicts_intimidate_dur_s: float = 0.0  # Intimidate: 8.0s (+10% inc dmg taken, Intimidate.txt:54)
    fate_link_dur_s: float = 0.0  # Whispers of the Damned: 6.5-8.0s (Whispers_of_the_Damned.txt:62-66)
    fate_link_chaos_share_pct: float = 0.0  # Whispers of the Damned: 25% life loss share
    inflicts_wind_blades: int = 0  # Slicing Winds: Hits inflict 1 Wind Blades (Keywords.txt:6089-6105)

    # Warcry / Attack Empowerment (Infernal Cry, Intimidate, Whispers of the Damned, Seismic Cry, Echoing Strikes)
    empower_per_power: int = 0  # 10 enemy Power per empowered attack
    empower_power_cap: int = 0  # 50 enemy Power cap (max 5 empowered attacks vs boss)
    empower_extra_fire_lo: float = 0.0  # Infernal Cry: 32-49% (+0.5%/q)
    empower_extra_fire_hi: float = 0.0
    empower_extra_fire_per_q: float = 0.0
    empower_extra_chaos_lo: float = 0.0  # Whispers of the Damned: 34-49% (+0.5%/q)
    empower_extra_chaos_hi: float = 0.0
    empower_extra_chaos_per_q: float = 0.0
    does_not_break_stealth: bool = False  # Whispers of the Damned: Does not break Stealth
    empower_shockwave_ad_lo: float = 0.0  # Intimidate Shockwave: 48-145% AD (Intimidate.txt:66-72)
    empower_shockwave_ad_hi: float = 0.0
    empower_shockwave_max_targets: int = 0  # Intimidate: 5-7 enemies hit
    empower_slam_aftershock: bool = False  # Seismic Cry: +1 additional Aftershock on Slams
    empower_strike_echo_base: int = 0  # Echoing Strikes: 1 + 1 per Frenzy Charge consumed
    empower_strike_echo_per_fc: int = 0
    quality_warcry_speed_per_q: float = (
        0.0  # Intimidate altQualityStats (Gemling only): 0-40% inc Warcry Speed (2.0%/q)
    )

    # Timed weapon / Glory / Rage-to-Frenzy buffs
    buff_dur_s: float = 0.0  # Shock and Awe: 10.0s (+0.15s/q)
    buff_dur_per_q_s: float = 0.0
    buff_dur_per_fc_s: float = 0.0  # Slicing Winds: 6.0s per FC consumed
    buff_flat_phys_per_fc_min_lo: float = 0.0  # Slicing Winds: (1-2) to (1-4) added Phys per FC
    buff_flat_phys_per_fc_min_hi: float = 0.0
    buff_flat_phys_per_fc_max_lo: float = 0.0
    buff_flat_phys_per_fc_max_hi: float = 0.0
    buff_wind_wave_ad_lo: float = 0.0  # Slicing Winds Shockwave: (40-66)% AD
    buff_wind_wave_ad_hi: float = 0.0
    buff_flat_light_min_lo: float = 0.0  # Shock and Awe: (1-2) to (28-47) added Attack Lightning
    buff_flat_light_min_hi: float = 0.0
    buff_flat_light_max_lo: float = 0.0
    buff_flat_light_max_hi: float = 0.0
    glory_per_shock: float = 0.0  # Shock and Awe: 5.0 Glory per Shock (+0.005/q)
    glory_per_shock_per_q: float = 0.0
    triggered_bolt_ad_lo: float = 0.0  # Shock and Awe Charged Bolts: (66-94)% AD, 0.10s CD
    triggered_bolt_ad_hi: float = 0.0
    triggered_bolt_cd_s: float = 0.0
    glory_per_shade: float = 0.0  # Nightmare: 10 Glory per Shade created, 100 Glory req
    demon_shade_dur_s: float = 0.0  # Nightmare: 15.0s Demon Shade duration
    demon_shade_whip_ad_lo: float = 0.0  # Nightmare Shade Whip: (111-156)% AD, 30% base AS, +30% more AS DW
    demon_shade_whip_ad_hi: float = 0.0
    glory_per_heavy_stun: float = 0.0  # Rain of Steel: 40 Glory, 200% MP per Heavy Stun
    consumes_rage_for_frenzy_pct_per_rage: float = 0.0  # Blood Rage: 5% surpassing chance per Rage
    blood_rage_life_cost_lo: float = 0.0
    blood_rage_life_cost_hi: float = 0.0
    blood_rage_cd_lo: float = 0.0
    blood_rage_cd_hi: float = 0.0
    blood_rage_dmg_inc_per_q: float = 0.0  # Blood Rage Q: +1%/q dmg if consumed FC recently
    blood_rage_extra_fc_per_q: float = 0.0  # Blood Rage Q: +0.5%/q extra FC chance

    # Storm / Slam-trigger / Poison / Dagger / Charged Slash primitives
    storm_dur_s: float = 0.0  # Batwing Brume: 12.0s (+50% Stealth), 0.33s interval, Limit 2
    storm_hit_interval_s: float = 0.0
    storm_limit: int = 0
    storm_more_evasion_lo: float = 0.0
    storm_more_evasion_hi: float = 0.0
    triggered_on_slam_ad_lo: float = 0.0  # Blades of the Blackguard: (30-94)% AD on Slam
    triggered_on_slam_ad_hi: float = 0.0
    triggered_on_slam_max_blades: int = 0
    inherent_poison_chance: float = 0.0  # Viper Strike: 1.0
    inherent_more_poison_mag: float = 0.0  # Viper Strike: 1.20
    quality_more_poison_mag_per_q: float = 0.0  # Viper Strike: +0.025/q = +50% at Q20
    dw_extra_poison_stacks: int = 0  # Viper Strike: +1 Poison while DW
    ambush_empowers_burst_lo: int = 0  # Viper Strike: Ambush empowers 3-5 (+0.1/q) attacks
    ambush_empowers_burst_hi: int = 0
    ambush_empowers_burst_per_q: float = 0.0
    virulent_burst_ad_lo: float = 0.0  # Viper Strike Virulent Burst: (18-73)% AD
    virulent_burst_ad_hi: float = 0.0
    poisoned_extra_chains_lo: int = 0  # Cobra Lash: +4-6 chains on Poisoned
    poisoned_extra_chains_hi: int = 0
    inherent_more_shock_chance_pct: float = 0.0  # Charged Slash: 325% more chance to Shock
    quality_shock_mag_per_q: float = 0.0  # Charged Slash: +1.25%/q = +25% at Q20
    quality_cdr_per_q: float = 0.0  # Default qualityStats "(0 — 20) % increased Cooldown Recovery Rate"
    alt_quality_cdr_per_q: float = 0.0  # Gemling altQualityStats "(0 — 30) % increased Cooldown Recovery Rate"
    quality_dur_inc_per_q: float = 0.0  # "(0 — 20) % increased Skill Effect Duration"


@dataclass(frozen=True)
class SkillSpec:
    """Unified Priority-1 skill specification shared by all builds."""

    name: str
    source_file: str
    tier: int | None
    req_lv_min: int
    levels: Mapping[int, SkillLevelRow]
    base_as_mult: float = 1.0
    attack_time_override_s: float | None = None
    cast_time_s: float = 0.0
    cooldown_s: float = 0.0
    duration_s: float = 0.0
    hit_interval_s: float = 0.0
    is_cost_per_second: bool = False
    is_attack: bool = False
    is_spell: bool = False
    is_melee: bool = False
    is_area: bool = False
    is_projectile: bool = False
    is_channel: bool = False
    is_strike: bool = False
    is_slam: bool = False
    is_travel: bool = False
    is_warcry: bool = False
    is_mark: bool = False
    is_banner: bool = False
    is_herald: bool = False
    is_persistent: bool = False
    is_triggered: bool = False
    is_meta: bool = False
    is_parry_opener: bool = False
    has_limit: bool = False
    min_level: int = 1
    ascendancy_owner: str | None = None
    weapon_classes_required: tuple[str, ...] = ()
    glory_cost: float = 0.0
    reservation_spirit: int = 0
    base_crit_pct: float | None = None
    added_damage_effectiveness: float = 1.0
    skill_conversions: Mapping[str, Mapping[str, float]] = field(default_factory=dict)
    special_flags: Mapping[str, Any] = field(default_factory=dict)
    # Data-driven Priority-1 mechanical traits (read generically by `unified.sim`)
    dw_as_mult: float = 1.0
    dw_hits_per_swing: int = 1
    dw_combo_hits: tuple[int, ...] = ()
    requires_impaled_target: bool = False
    cannot_impale: bool = False
    impales_on_hit: int = 0
    more_impale_mag: float = 0.0
    quality_extra_chaos_per_q: float = 0.0
    quality_res_eff_per_q: float = 0.0
    alt_quality_res_eff_per_q: float = 0.0
    primed_more_dmg: float = 1.0
    primed_as_mult: float = 1.0
    stage_max: int = 1
    more_dmg_per_stage: float = 0.0
    resets_channel_each_cast: bool = False
    moves_while_using: bool = False
    base_pack_mult: float | None = None
    boss_overlap_hits: float = 1.0
    inherent_bleed_chance: float = 0.0
    weakness_hp_pct: float = 0.0
    shade_dash_ad_range: tuple[float, float] | None = None
    kill_explosion_ad_range: tuple[float, float] | None = None
    requires_frenzy_charges: int = 0
    consumes_frenzy_charges: bool = False
    cannot_gain_frenzy_during_use: bool = False
    strikes_per_frenzy_charge: int = 0
    charge_more_as: float = 1.0
    keep_charge_chance_per_q: float = 0.0
    # Appended optional Priority-1 traits (defaults preserve positional compatibility).
    additional_attack_time_s: float = 0.0
    base_deals_no_damage: bool = False
    more_as_mult: float = 1.0
    dw_damage_mult: float = 1.0
    # Wave 21 Batch 1: Curse / Critical Weakness / Eclipse / Engage traits (appended defaults).
    is_curse: bool = False
    curse_armour_reduction_lv20: float = 0.0
    curse_ele_res_delta_lv20: float = 0.0
    curse_chaos_res_delta_lv20: float = 0.0
    grants_critical_weakness_stacks: int = 0
    is_eclipse_ambush_buff: bool = False
    is_parry_engage: bool = False
    is_minion: bool = False
    is_command: bool = False
    is_storm: bool = False
    is_crossbow: bool = False
    is_dot_skill: bool = False
    base_dot_dps_lv20: float = 0.0
    must_be_both_weapon_sets: bool = False
    spirit_sim_modeled: bool = True
    # First-principles clear delivery mode (replaces uncited per-skill `base_pack_mult` overrides).
    clear_delivery: Literal["aoe", "sequential_chain", "dash_echo"] = "aoe"
    slice_delay_ms: float = 0.0
    chain_splash_mult: float = 1.0
    # Wave 22l: Declarative Priority-1 mechanics schema (appended default preserves positional compatibility).
    mechanics: SkillMechanics = field(default_factory=SkillMechanics)

    @property
    def has_utility_mechanics(self) -> bool:
        """True iff this skill provides any modeled utility, buff, debuff, ground, empower, glory, or trigger effect."""
        m = self.mechanics
        return bool(
            self.is_warcry
            or self.is_mark
            or self.is_curse
            or self.is_banner
            or self.is_travel
            or self.glory_cost > 0.0
            or self.weakness_hp_pct > 0.0
            or self.is_parry_opener
            or self.is_parry_engage
            or self.is_eclipse_ambush_buff
            or self.grants_critical_weakness_stacks > 0
            or m.creates_shocked_ground_dur_s > 0.0
            or m.inflicts_intimidate_dur_s > 0.0
            or m.empower_strike_echo_base > 0
            or m.buff_dur_s > 0.0
            or m.buff_dur_per_fc_s > 0.0
            or m.storm_dur_s > 0.0
            or m.consumes_rage_for_frenzy_pct_per_rage > 0.0
            or m.triggered_on_slam_ad_lo > 0.0
        )

    def row_at(self, gem_lv: int) -> SkillLevelRow:
        """Return the ``SkillLevelRow`` for ``gem_lv`` (clamped to valid gem levels)."""
        if not self.levels:
            return SkillLevelRow(level=gem_lv, req_lv=self.req_lv_min, mana=0.0, ad_pct=100.0)
        if gem_lv in self.levels:
            return self.levels[gem_lv]
        keys = sorted(self.levels)
        if gem_lv <= keys[0]:
            return self.levels[keys[0]]
        if gem_lv >= keys[-1]:
            return self.levels[keys[-1]]
        nearest = min(keys, key=lambda k: abs(k - gem_lv))
        return self.levels[nearest]


_ASCENDANCY_SKILL_OWNERS: Mapping[str, str] = {
    "Elemental Expression": "Monk2",
    "Unbound Avatar": "Monk2",
    "Into the Breach": "Monk3",
    "Herald of Chayula": "Monk3",
    "Dreamer's Wrath": "Monk3",
    "Archon of Chayula": "Monk3",
    "Void Illusion": "Monk3",
    "Keeper of the Flame": "Monk3",
    "Dreamer's Path": "Monk3",
    "Hollow Focus": "Monk1",
    "Hollow Resonance": "Monk1",
    "Hollow Form": "Monk1",
    "Blessing of Lunaris": "Monk1",
}

_GRANTS_SKILL_NODE_RE = re.compile(r"Grants Skill:\s*(?:<[^>]+>)?\{([^}]+)\}")


@functools.lru_cache(maxsize=1)
def _ascendancy_skill_owners() -> dict[str, str]:
    """Tree-derived ascendancy-owner map (`tree-1.0.0.json` Grants Skill nodes) over fallback dict."""
    owners: dict[str, str] = dict(_ASCENDANCY_SKILL_OWNERS)
    try:
        raw = json.loads(_P.TREE_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return owners
    nodes = raw.get("nodes", raw) if isinstance(raw, dict) else {}
    if not isinstance(nodes, dict):
        return owners
    for node in nodes.values():
        if not isinstance(node, dict):
            continue
        asc = node.get("ascendancyId")
        if not asc:
            continue
        for stat in node.get("stats") or ():
            m = _GRANTS_SKILL_NODE_RE.search(str(stat))
            if m:
                owners[m.group(1).strip()] = str(asc)
    return owners


# Verified Priority-1 mechanical metadata for skills with multi-statset / non-trivial PoE2 1.0 rules.
_SKILL_SPECIAL_FLAGS: Mapping[str, Mapping[str, Any]] = {
    "Blade Plunge": {
        "primed_attack_time_mult": 2.0,  # Blade_Plunge.txt:49
        "primed_explosion_more": 2.50,  # Blade_Plunge.txt:75 ("150% more damage")
    },
    "Worldcutter": {
        "max_stages": mech.WORLDCUTTER_MAX_STAGES,  # Worldcutter.txt:53 (3)
        "more_per_stage": mech.WORLDCUTTER_DAMAGE_PER_ADDITIONAL_STAGE_PCT / 100.0,  # 1.50
        "resets_channel_each_cast": True,
        # Primary staged channel has no global duration; Blood Ground/Sandstorm are secondary stat-set timers.
        "duration_s": 0.0,
        "blood_ground_dps_lo": 39.5,  # Worldcutter.txt:67 (Lv11..20 range)
        "blood_ground_dps_hi": 176.9,
        "blood_ground_duration_s": 8.0,  # Worldcutter.txt:70
        "sand_enhanced_ad_lo": 24.0,  # Worldcutter.txt:80
        "sand_enhanced_ad_hi": 37.0,
        "sandstorm_duration_s": 1.2,  # Worldcutter.txt:83
        "sandstorm_hit_interval_s": 0.15,  # Worldcutter.txt:84
        "sandstorm_ticks": 8.0,
    },
    "Cyclone": {
        "dw_less_as": 0.35,  # Cyclone.txt:53 ("While Dual Wielding, 35% less attack speed and both weapons Hit separately")
        "dw_hits_per_swing": 2,
        "moves_while_using": True,
        # Requires: Dual Swords, Two Hand Sword -> 1H swords require dual wield; 2H swords are always legal.
        "or_requirements": True,
        "weapon_requirements_or": True,
        "dual_wield_or_two_hand": True,
        "dual_wield_required_for_classes": ("One Hand Swords",),
    },
    "Bloodied Blade": {
        "inherent_bleed_chance": 0.25,
    },
    "Haemorrhage": {
        "inherent_bleed_chance": 0.25,
    },
    "Blade of Night": {
        "dw_more_as": 0.30,  # Blade_of_Night.txt:64 ("30% more attack speed while Dual Wielding")
        "quality_extra_chaos_per_q": 0.01,  # Blade_of_Night.txt:74 ("Gains (0-20)% of damage as Chaos damage")
        "grasp_explosion_ad_lo": 30.0,  # Blade_of_Night.txt:127-131 + Level Effect Lv3 (Grasp of Darkness)
        "grasp_explosion_ad_hi": 102.0,
    },
    "Shadow Assault": {
        # Shadow_Assault.txt:25-77: 3-strike combo (1st & 3rd hit both weapons while DW) + Shade Dash (128-281% AD, DW hits both)
        "shade_dash_ad_lo": 128.0,
        "shade_dash_ad_hi": 281.0,
        "clear_delivery": "dash_echo",
    },
    "Whirling Blades": {
        "impales_on_hit": 1,  # Whirling_Blades.txt:22 (inherently Impales -> NEVER extracts!)
        "more_impale_mag": 2.0,  # Whirling_Blades.txt:23
        "boss_overlap_hits": 2.0,
        "base_pack_mult": 3.0,
    },
    # Priority-1 `Eviscerate.txt` (`slice delay ms [50]`) & `Infernal_Step.txt`: sequential teleport chains.
    "Eviscerate": {"clear_delivery": "sequential_chain", "slice_delay_ms": 50.0, "chain_splash_mult": 1.25},
    "Infernal Step": {"clear_delivery": "sequential_chain", "chain_splash_mult": 1.35},
    "Herald of Blood": {
        "unscalable_blood_loss_pct": 0.15,  # Herald_of_Blood.txt:104-131 (+0.2% per ordinary quality)
        "explosion_radius_m": 1.5,
    },
    "Herald of Chayula": {
        # Herald_of_Chayula.txt: card Critical Hit Chance: 7.00%; ascent 0 Spirit; base deal no damage.
        "explosion_radius_m": 2.0,  # Herald_of_Chayula.txt:78
        "base_deals_no_damage": True,
    },
    "Herald of Ice": {"explosion_radius_m": 1.6},
    "Herald of Thunder": {"explosion_radius_m": 1.0},
    "Herald of Ash": {"explosion_radius_m": 1.2, "min_overkill_life_frac": 0.20},
    "Sandblast": {
        "glory_cost": 100.0,  # Sandblast.txt (Lv52/T13; exact disk AD% 23%..36% comes from Level Effect table!)
        "duration_s": 10.0,
        "hit_interval_s": 0.15,
        "cast_time_s": 0.75,  # mechanics.py:1780
        "base_deals_no_damage": True,  # Sandblast.txt:116
    },
    "War Banner": {
        "glory_cost": 100.0,  # War_Banner.txt (50 with Daresso's Passion)
        "duration_s": 10.0,
        "cast_time_s": 1.0,  # mechanics.py:1785
        "aura_atk_more": 1.25,  # War_Banner.txt: 25% MORE Attack Damage
        "aura_as_inc": 0.25,  # War_Banner.txt: 25% increased Attack Speed
        "aura_acc_inc": 0.50,  # War_Banner.txt: 50% increased Accuracy Rating
        "quality_res_eff_per_q": 0.005,  # War_Banner.txt:99-105 ((0-10)% increased Reservation Efficiency)
    },
    "Blade Vortex": {
        "cannot_impale": True,  # Blade_Vortex.txt:54
        "dw_more_as": 0.30,  # Blade_Vortex.txt:55
        "requires_impaled_target": True,  # Blade_Vortex.txt:50-56,77-86 (must Extract Impale to create orbiting blades)
    },
    "Eclipse": {
        "glory_cost": 100.0,  # Eclipse.txt (Lv52/T13)
        "cast_time_s": 0.75,
        "base_deals_no_damage": True,  # Eclipse.txt primary
        "is_eclipse_ambush_buff": True,
        "darkness_drain_lv20_per_s": 7.3,
        "darkness_grace_s": 3.0,
        "less_darkness_gained": 0.80,
    },
    # Wave 21 Batch 1: Curses, Mark, Eye of Winter, Engage, Meta hosts (Priority-1 verified)
    "Vulnerability": {
        "curse_armour_reduction_lv20": 19210.0,  # Vulnerability.txt Lv20 (-19210 Total Armour)
        "curse_delay_s": 1.5,
        "duration_s": 9.0,  # Vulnerability.txt Lv20 (1.0.0: 8.4-9s at Lv7-20)
        "cast_time_s": 0.70,
        "more_aoe_pct": 20.0,  # Vulnerability.txt 1.0.0 Version history
        "base_deals_no_damage": True,
    },
    "Despair": {
        "curse_chaos_res_delta_lv20": -49.0,  # Despair.txt Lv20 (-49% Chaos Resistance)
        "curse_delay_s": 1.5,
        "duration_s": 9.0,  # Despair.txt Lv20
        "cast_time_s": 0.70,
        "more_aoe_pct": 20.0,  # Despair.txt 1.0.0 Version history
        "base_deals_no_damage": True,
    },
    "Elemental Weakness": {
        "curse_ele_res_delta_lv20": -59.0,  # Elemental_Weakness.txt Lv20 (-59% Elemental Resistances)
        "curse_delay_s": 1.5,
        "duration_s": 9.0,  # Elemental_Weakness.txt Lv20 (1.0.0: 8.4-9s at Lv7-20)
        "cast_time_s": 0.70,
        "base_deals_no_damage": True,
    },
    "Assassin's Mark": {
        "grants_critical_weakness_stacks": 10,  # Assassins_Mark.txt: Inflict 10 Critical Weakness when Activated
        "critical_weakness_mag_lv20_pct": 44.0,  # Assassins_Mark.txt Lv20 (25-44% increased Magnitude)
        "duration_s": 4.0,
        "cooldown_s": 1.0,
        "cast_time_s": 0.50,  # PoB2 0.28.1 other.lua:22195
        "base_deals_no_damage": True,
    },
    "Bloodhound's Mark": {
        "duration_s": 8.0,
        "cooldown_s": 0.50,
        "cast_time_s": 0.50,  # PoB2 0.28.1 act_dex.lua castTime = 0.5
        "base_deals_no_damage": True,
    },
    "Eye of Winter": {
        # PoB2 act_int.lua:7478 (eye_of_winter_new): PoE2 1.0 Eye of Winter does NOT inflict Critical Weakness.
        "cast_time_s": 2.0,
        "base_crit_pct": 12.0,
        "first_hit_more_pct": 400.0,
        "projectiles_per_s": 20.0,
        "ground_gain_pct": 50.0,
        "grants_critical_weakness_stacks": 0,
        "ggpk_cold_levels": {
            13: (52, 94.0, 9.0, 13.0),
            14: (58, 105.0, 10.0, 15.0),
            15: (64, 117.0, 11.0, 17.0),
            16: (66, 130.0, 13.0, 19.0),
            17: (72, 144.0, 15.0, 22.0),
            18: (78, 159.0, 17.0, 25.0),
            19: (84, 176.0, 19.0, 29.0),
            20: (90, 195.0, 22.0, 32.0),
            21: (90, 215.0, 24.0, 36.0),
            22: (90, 236.0, 27.0, 41.0),
            23: (90, 260.0, 31.0, 47.0),
            24: (90, 286.0, 35.0, 53.0),
            25: (90, 314.0, 39.0, 59.0),
            26: (90, 345.0, 45.0, 67.0),
            27: (90, 378.0, 50.0, 75.0),
            28: (90, 414.0, 57.0, 85.0),
            29: (90, 453.0, 64.0, 96.0),
            30: (90, 496.0, 72.0, 108.0),
            31: (90, 542.0, 81.0, 122.0),
            32: (90, 592.0, 92.0, 138.0),
            33: (90, 646.0, 104.0, 156.0),
            34: (90, 705.0, 117.0, 176.0),
            35: (90, 769.0, 133.0, 199.0),
            36: (90, 838.0, 150.0, 225.0),
            37: (90, 913.0, 170.0, 255.0),
            38: (90, 994.0, 193.0, 289.0),
            39: (90, 1081.0, 218.0, 328.0),
            40: (90, 1176.0, 248.0, 372.0),
        },
    },
    "Engage": {
        "is_parry_engage": True,  # Engage.txt (1.0.0 new skill, paired with Greentusk Parry)
        "dw_damage_mult": 0.65,  # Engage.txt: While Dual Wielding, both weapons hit with 35% less damage
        "dw_hits_per_swing": 2,  # Engage.txt: Both weapons Hit separately while Dual Wielding
        "explosion_ad_lv20_pct": 367.0,  # Engage.txt Explosion Lv20 (90-367%)
        "explosion_radius_m": 2.0,
        "frenzy_charges_on_parry_lv20": 3,
    },
    "Blasphemy": {
        "reservation_spirit": 60,  # Blasphemy.txt: Reserves 60 Spirit per socketed Curse
        "spirit_per_curse": 60,
        "blasphemy_less_mag_lv20_pct": 41.0,  # Blasphemy.txt Lv20 (41% less Magnitudes)
        "quality_res_eff_per_q": 0.005,  # act_int.lua:BlasphemyPlayer (+10% res eff at Q20)
        "base_deals_no_damage": True,
    },
    "Cast on Critical": {
        "reservation_spirit": 100,  # Cast_on_Critical.txt
        "socketed_less_dmg_pct": 20.0,
        "energy_gain_inc_lv20_pct": 57.0,  # Cast_on_Critical.txt Lv14-20 (39-57%)
        "quality_res_eff_per_q": 0.005,  # PoB2 0.28.1 act_int.lua MetaCastOnCritPlayer (+10% res eff at Q20 -> 91 Spirit)
        "alt_quality_crit_inc_per_q": 0.5,  # PoB2 0.28.1 act_int.lua altQualityStats (Gemling only)
        "base_deals_no_damage": True,
    },
    "Cast on Elemental Ailment": {
        "reservation_spirit": 100,  # Cast_on_Elemental_Ailment.txt
        "energy_gain_inc_lv20_pct": 57.0,  # Cast_on_Elemental_Ailment.txt Lv14-20 (39-57%)
        "quality_energy_inc_per_q": 0.75,
        "alt_quality_res_eff_per_q": 0.02,  # PoB2 0.28.1 act_int.lua altQualityStats (+40% res eff at Q20, Gemling only)
        "base_deals_no_damage": True,
    },
    "Archon of Chayula": {
        "glory_cost": 100.0,  # Archon_of_Chayula.txt
        "duration_s": 10.0,
        "recovery_s": 20.0,
        "cast_time_s": 1.0,
        "more_phys_chaos": 0.20,
    },
    "Skewer": {
        # Skewer.txt:49-52: "Inflicts a Weakness equal to 8% of the target's maximum Life, or 16% if Heavy Stunned"
        "weakness_max_life_frac": 0.08,
    },
    "Infernal Cry": {
        "cast_time_s": 0.80,
        "cooldown_s": 8.0,
    },
    "Freezing Mark": {
        "extra_cold_on_freeze": 0.30,  # Freezing_Mark.txt
        "buff_duration_s": 10.0,  # Freezing_Mark.txt ("Buff duration is 10 seconds")
        "cooldown_s": 0.50,
        "cast_time_s": 0.50,
    },
    "Sniper's Mark": {
        "duration_s": 8.0,
        "cooldown_s": 6.0,
        "cast_time_s": 0.50,  # mechanics.py:1751
    },
    "Jagged Edge": {
        "shard_duration_s": 8.0,  # Jagged_Edge.txt
        "max_shards": 41,  # Jagged_Edge.txt Level Effect Lv21..40 (21 at Lv20 -> 41 at Lv40)
    },
    "Attrition": {
        # Priority-1 GGPK `act_str.lua:1255-1290`: 1% more Hit dmg per 2s (0.5%/s) vs Rare/Unique ONLY, cap (39+lv)%
        "ramp_per_2s": 0.01,
        "rare_or_unique_only": True,
        "cap_base_pct": 39.0,
    },
    "Berserk": {
        "life_drain_pct_per_rage_s": 0.001,  # Berserk.txt:48 (0.1% max Life / Rage / s)
    },
    "Charge Regulation": {
        "consume_interval_s": 10.0,
    },
    "Withering Presence": {
        "wither_interval_s": 2.0,
        "max_wither_stacks": 10,
    },
    "Mana Remnants": {
        "spawn_cd_s": 2.0,
        "on_kill_spawn_chance": 0.25,
        "remnant_duration_s": 8.0,
        "mana_per_remnant_lv20": 281.0,
        # Exact PoE2 1.0 GGPK table (`PathOfBuilding-PoE2/src/Data/Skills/act_int.lua:15628-15727`).
        "mana_per_remnant_by_lv": {
            1: 28.0,
            2: 32.0,
            3: 39.0,
            4: 47.0,
            5: 55.0,
            6: 68.0,
            7: 80.0,
            8: 92.0,
            9: 105.0,
            10: 120.0,
            11: 135.0,
            12: 151.0,
            13: 169.0,
            14: 186.0,
            15: 205.0,
            16: 224.0,
            17: 231.0,
            18: 251.0,
            19: 271.0,
            20: 281.0,
            21: 302.0,
            22: 325.0,
            23: 348.0,
            24: 371.0,
            25: 394.0,
            26: 417.0,
            27: 440.0,
            28: 463.0,
            29: 486.0,
            30: 509.0,
            31: 532.0,
            32: 555.0,
            33: 578.0,
            34: 601.0,
            35: 624.0,
            36: 647.0,
            37: 670.0,
            38: 693.0,
            39: 716.0,
            40: 738.0,
        },
        "quality_mana_per_globe_per_q": 2.0,
        "alt_quality_mana_regen_pct_per_q": 2.0,
    },
    "Into the Breach": {
        "spawn_radius_m": 8.5,
        "flame_dur_s": 25.0,
        "purple_extra_chaos_pct": 7.0,
        # Into_the_Breach.txt:239-240 (1.0.1): 20-30% chance to gain an additional Remnant.
        "extra_remnant_chance": 0.25,
        "remnant_extra_chance": 0.25,
        "extra_remnant_chance_min": 0.20,
        "extra_remnant_chance_max": 0.30,
    },
    # Wave 22j: Complete Priority-1 PoE2 1.0+ Spirit skill metadata & Reservation Efficiency.
    "Ghost Dance": {
        "quality_res_eff_per_q": 0.01,  # Ghost_Dance.txt & act_int.lua (+20% res eff at Q20 -> 25 Spirit)
        "base_deals_no_damage": True,
    },
    "Defiance Banner": {
        "glory_cost": 100.0,  # Defiance_Banner.txt
        "duration_s": 10.0,
        "cast_time_s": 1.0,
        "quality_res_eff_per_q": 0.005,  # Defiance_Banner.txt (+10% res eff at Q20 -> 27 Spirit)
        "aura_more_ar_ev_pct": 30.0,
        "aura_ms_inc_pct": 30.0,
        "base_deals_no_damage": True,
    },
    "Dread Banner": {
        "glory_cost": 100.0,  # Dread_Banner.txt
        "duration_s": 10.0,
        "cast_time_s": 1.0,
        "quality_res_eff_per_q": 0.005,  # Dread_Banner.txt (+10% res eff at Q20 -> 27 Spirit)
        "aura_max_ele_res": 4.0,
        "aura_flask_charges_per_s": 0.5,
        "base_deals_no_damage": True,
    },
    "Blink": {
        "must_be_both_weapon_sets": True,  # Blink.txt:15 & ReserveInAllSets
        "base_deals_no_damage": True,
    },
    "Alchemist's Boon": {
        "flask_charges_per_s_lo": 0.40,  # Alchemists_Boon.txt 1.0.0 Lv4..20 (24..40/min)
        "flask_charges_per_s_hi": 40.0 / 60.0,
        "quality_flask_charges_per_s_per_q": 0.005,  # +0.10/s at Q20
        "base_deals_no_damage": True,
    },
    "Overwhelming Presence": {
        "less_ailment_thresh_lo": 18.0,  # Overwhelming_Presence.txt 1.0.0 Lv8..20 (-18..-24%)
        "less_ailment_thresh_hi": 24.0,
        "less_stun_thresh_lo": 19.0,  # Overwhelming_Presence.txt 1.0.0 Lv8..20 (-19..-25%)
        "less_stun_thresh_hi": 25.0,
        "quality_aura_eff_per_q": 0.0075,
        "base_deals_no_damage": True,
    },
    "Scavenged Plating": {
        "more_armour_per_stack_pct": 4.0,  # Scavenged_Plating.txt (4% more Armour x 10 stacks)
        "max_stacks": 10,
        "duration_s": 8.0,
        "base_deals_no_damage": True,
    },
    "Time of Need": {
        "interval_lo_s": 9.3,  # act_str.lua:TimeOfNeedPlayer Lv8..20
        "interval_hi_s": 8.1,
        "heal_lo": 117.0,
        "heal_hi": 628.0,
        "quality_heal_per_q": 2.0,
        "alt_quality_life_regen_rate_per_q": 1.0,  # PoB2 0.28.1 act_str.lua altQualityStats (Gemling only)
        "base_deals_no_damage": True,
    },
    "Cloak of Darkness": {
        "guard_per_darkness_lo": 10.0,  # Cloak_of_Darkness.txt 1.0.0 Lv14..20
        "guard_per_darkness_hi": 22.0,
        "guard_duration_s": 4.0,
        "base_deals_no_damage": True,
    },
    "Elemental Conflux": {
        "more_ele_lo": 53.0,  # Elemental_Conflux.txt 1.0.0 Lv14..20 (60 Spirit)
        "more_ele_hi": 59.0,
        "quality_more_ele_per_q": 0.5,
        "base_deals_no_damage": True,
    },
    "Trinity": {
        "more_ele_per_30_lo": 3.0,  # Trinity.txt 1.0.0 Lv14..20 (100 Spirit, per 30 Affinity)
        "more_ele_per_30_hi": 6.0,
        "quality_skill_speed_per_q": 0.75,
        "base_deals_no_damage": True,
    },
    "Seething Metal": {
        "interval_s": 2.0,  # Seething_Metal.txt Lv4..20
        "max_swords_lo": 6,
        "max_swords_hi": 9,
        "quality_max_swords_per_q": 0.1,
        "proj_ad_lo": 107.0,
        "proj_ad_hi": 327.0,
        "quality_cdr_per_q": 0.0,  # act_str.lua:27595 — CDR is Gemling altQualityStats ONLY
        "alt_quality_cdr_per_q": 1.5,
    },
    "Blood Rage": {
        "is_persistent": False,  # act_str.lua:BloodRagePlayer (0 Spirit, 9.9-8.0s CD active skill)
        "cast_time_s": 0.50,
        "cooldown_s": 8.0,
        "base_deals_no_damage": True,
        "consumes_rage_for_frenzy_pct_per_rage": 5.0,
        "blood_rage_life_cost_lo": 5.0,
        "blood_rage_life_cost_hi": 33.0,
        "blood_rage_cd_lo": 9.9,
        "blood_rage_cd_hi": 8.0,
        "blood_rage_dmg_inc_per_q": 1.0,
        "blood_rage_extra_fc_per_q": 0.5,
    },
    # Wave 22l: Priority-1 secondary stat-set metadata for declaratively modeled skills.
    "Intimidate": {
        "cast_time_s": 0.80,
        "cooldown_s": 8.0,
        "base_deals_no_damage": True,
        "empower_shockwave_ad_lo": 48.0,
        "empower_shockwave_ad_hi": 145.0,
        "empower_shockwave_max_targets": 7,
        "quality_warcry_speed_per_q": 2.0,  # PoB2 0.28.1 act_str.lua IntimidatePlayer altQualityStats (Gemling only)
    },
    "Whispers of the Damned": {
        "cast_time_s": 0.80,
        "cooldown_s": 6.0,
        "base_deals_no_damage": True,
        "fate_link_dur_s": 8.0,
        "fate_link_chaos_share_pct": 25.0,
        "empower_extra_chaos_per_q": 0.5,
        "does_not_break_stealth": True,
    },
    "Seismic Cry": {
        "cast_time_s": 0.80,
        "cooldown_s": 8.0,
        "empower_slam_aftershock": True,
    },
    "Echoing Strikes": {
        "cast_time_s": 0.80,
        "base_deals_no_damage": True,
        "empower_strike_echo_base": 1,
        "empower_strike_echo_per_fc": 1,
    },
    "Slicing Winds": {
        "cast_time_s": 0.75,
        "base_deals_no_damage": True,
        "buff_dur_per_fc_s": 6.0,
        "buff_flat_phys_per_fc_min_lo": 1.0,
        "buff_flat_phys_per_fc_min_hi": 2.0,
        "buff_flat_phys_per_fc_max_lo": 1.0,
        "buff_flat_phys_per_fc_max_hi": 4.0,
        "buff_wind_wave_ad_lo": 40.0,
        "buff_wind_wave_ad_hi": 66.0,
        "inflicts_wind_blades": 1,
    },
    "Shock and Awe": {
        "cast_time_s": 0.75,
        "base_deals_no_damage": True,
        "glory_cost": 50.0,
        "buff_dur_s": 10.0,
        "buff_dur_per_q_s": 0.15,
        "buff_flat_light_min_lo": 1.0,
        "buff_flat_light_min_hi": 2.0,
        "buff_flat_light_max_lo": 28.0,
        "buff_flat_light_max_hi": 47.0,
        "glory_per_shock": 5.0,
        "glory_per_shock_per_q": 0.005,
        "triggered_bolt_ad_lo": 66.0,
        "triggered_bolt_ad_hi": 94.0,
        "triggered_bolt_cd_s": 0.10,
    },
    "Nightmare": {
        "glory_cost": 100.0,
        "base_deals_no_damage": True,
        "glory_per_shade": 10.0,
        "demon_shade_dur_s": 15.0,
        "demon_shade_whip_ad_lo": 111.0,
        "demon_shade_whip_ad_hi": 156.0,
    },
    "Batwing Brume": {
        "cannot_impale": True,
        "cooldown_s": 4.0,
        "storm_dur_s": 12.0,
        "storm_hit_interval_s": 0.33,
        "storm_limit": 2,
        "storm_more_evasion_lo": 20.0,
        "storm_more_evasion_hi": 39.0,
    },
    "Blades of the Blackguard": {
        "cooldown_s": 0.50,
        "triggered_on_slam_ad_lo": 30.0,
        "triggered_on_slam_ad_hi": 94.0,
        "triggered_on_slam_max_blades": 5,
    },
    "Rain of Steel": {
        "glory_cost": 40.0,
        "glory_per_heavy_stun": 200.0,
    },
    "Viper Strike": {
        "base_pack_mult": 1.15,
        "inherent_poison_chance": 1.0,
        "inherent_more_poison_mag": 1.20,
        "quality_more_poison_mag_per_q": 0.025,
        "dw_extra_poison_stacks": 1,
        "ambush_empowers_burst_lo": 3,
        "ambush_empowers_burst_hi": 5,
        "ambush_empowers_burst_per_q": 0.1,
        "virulent_burst_ad_lo": 18.0,
        "virulent_burst_ad_hi": 73.0,
    },
    "Cobra Lash": {
        "dw_more_as": 0.30,
        "poisoned_extra_chains_lo": 4,
        "poisoned_extra_chains_hi": 6,
    },
    "Ethereal Knives": {
        "impales_on_hit": 1,
        "more_impale_mag": 1.0,
        "boss_overlap_hits": 2.5,
    },
    "Charged Slash": {
        "inherent_more_shock_chance_pct": 325.0,
        "quality_shock_mag_per_q": 1.25,
    },
    "Magma Barrier": {
        "base_block_inc_pct": 25.0,  # act_str.lua:MagmaBarrierPlayer (Tier 4, 30 Spirit, Shield-only)
        "quality_block_inc_per_q": 0.25,
        "requires_shield": True,
        "base_deals_no_damage": True,
    },
    "Barkskin": {
        "es_lost_to_armour_lo": 50.0,  # act_str.lua:BarkskinPlayer (Tier 8, 30 Spirit, Lv8..20)
        "es_lost_to_armour_hi": 62.0,
        "quality_es_lost_per_q": 0.75,
        "duration_s": 6.0,
        "base_deals_no_damage": True,
    },
    "Eternal Rage": {
        "rage_per_s_lo": 3.5,  # act_str.lua:EternalRagePlayer (Tier 14, 100 Spirit, Lv14..20, ReserveInAllSets)
        "rage_per_s_hi": 5.0,
        "quality_rage_per_s_per_q": 0.025,
        "alt_quality_res_eff_per_q": 0.0075,  # act_str.lua:4851-4853 (Gemling altQualityStats only)
        "must_be_both_weapon_sets": True,
        "base_deals_no_damage": True,
    },
    "Rending Dash": {
        "quality_cdr_per_q": 0.0,  # act_str.lua:27055 — CDR is Gemling altQualityStats ONLY
        "alt_quality_cdr_per_q": 1.5,
    },
    "Shroud": {
        "quality_cdr_per_q": 0.0,  # Gemling altQualityStats ONLY
        "alt_quality_cdr_per_q": 1.0,
    },
    "Unleash": {
        "cast_time_s": 0.75,  # Unleash.txt:217 & act_int.lua:22826-22834 (item-granted skill)
    },
    # Unmodeled zero-effect Spirit shells excluded from optimizer Spirit search.
    "Arcane Parry": {
        "spirit_sim_modeled": False,
        "quality_cdr_per_q": 0.0,  # act_str.lua:21593 — CDR is Gemling altQualityStats ONLY
        "alt_quality_cdr_per_q": 1.5,
    },
    "Ezomyte Standard": {"spirit_sim_modeled": False},
    "Blood of the Arena": {"spirit_sim_modeled": False},
    "Flamewalker": {"spirit_sim_modeled": False},
    "Sectioned Bracers": {"spirit_sim_modeled": False},
    "Liberator's Chariot": {"spirit_sim_modeled": False},
    "Summon Squire": {"spirit_sim_modeled": False},
}


def mana_remnants_per_globe(gem_lv: int, quality: float = 0.0, *, alt_quality: bool = False) -> float:
    """Exact PoE2 1.0 GGPK Mana Remnants mana per globe (`act_int.lua:15628-15727`).

    Regular quality adds +2 mana/globe per 1% Q (321 at Lv20 Q20);
    Gemling alt quality instead grants +2% increased mana regen rate per 1% Q.
    """
    mrem = _SKILL_SPECIAL_FLAGS["Mana Remnants"]
    tbl = mrem["mana_per_remnant_by_lv"]
    lv = max(1, min(40, int(gem_lv)))
    base = float(tbl[lv])
    if alt_quality:
        return base
    return base + float(mrem["quality_mana_per_globe_per_q"]) * max(0.0, float(quality))


_RANGE_NUM_RE = re.compile(r"\(\s*(\d+(?:\.\d+)?)\s*[—\-–]\s*(\d+(?:\.\d+)?)\s*\)")
_SINGLE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_INT_TOK_RE = re.compile(r"^\d+$")
_NUM_TOK_RE = re.compile(r"^\d+(?:\.\d+)?%?$")
_PAIR_TOK_RE = re.compile(r"^(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)$")


def _extract_card_section(txt: str) -> str:
    flat = " ".join(txt.split())
    m = re.search(
        r"(?:SkillGem\w+|SupportGem\w+)\s*\">\s*(.*?)(?=Skills can be managed|Place into|Recommended Support|Show hidden|\Z)",
        flat,
    )
    return m.group(1) if m else flat[:1200]


def _parse_range_or_val(pattern: str, text: str) -> tuple[float, float] | None:
    m = re.search(pattern, text, re.IGNORECASE)
    if not m:
        return None
    frag = m.group(1)
    rm = _RANGE_NUM_RE.search(frag)
    if rm:
        return (float(rm.group(1)), float(rm.group(2)))
    sm = _SINGLE_NUM_RE.search(frag)
    if sm:
        v = float(sm.group(1))
        return (v, v)
    return None


def _parse_weapon_reqs(card: str) -> tuple[str, ...]:
    """Extract normalized required weapon classes from a PoE2DB skill card."""
    reqs: list[str] = []
    for m in re.finditer(r"Requires:\s*(.*?)(?=\s+Requires:|\.|\Z)", card):
        chunk = m.group(1).strip()[:90]
        if chunk.lower().startswith("level"):
            continue
        low = chunk.lower()
        if "any melee martial" in low:
            reqs.append("Any Melee Martial Weapon")
        elif "any martial" in low:
            reqs.append("Any Martial Weapon")
        else:
            checks = (
                ("dagger", "Daggers"),
                ("two hand sword", "Two Hand Swords"),
                ("two-hand sword", "Two Hand Swords"),
                ("one hand sword", "One Hand Swords"),
                ("one-hand sword", "One Hand Swords"),
                ("dual sword", "One Hand Swords"),
                ("quartersta", "Quarterstaves"),
                ("spear", "Spears"),
                ("crossbow", "Crossbows"),
                ("two hand mace", "Two Hand Maces"),
                ("one hand mace", "One Hand Maces"),
                ("two hand axe", "Two Hand Axes"),
                ("one hand axe", "One Hand Axes"),
                ("claw", "Claws"),
                ("flail", "Flails"),
                ("wand", "Wands"),
                ("sceptre", "Sceptres"),
                ("talisman", "Talismans"),
            )
            for needle, cls_name in checks:
                if needle in low:
                    reqs.append(cls_name)
            if "bow" in low and "crossbow" not in low:
                reqs.append("Bows")
            if ("staff" in low or "staves" in low) and "quartersta" not in low:
                reqs.append("Staves")
        if reqs:
            break
    return tuple(dict.fromkeys(reqs))


def _interp(lo: float, hi: float, lv: int, min_lv: int, max_lv: int = 20) -> float:
    if max_lv <= min_lv:
        return hi
    t = max(0.0, min(1.0, (lv - min_lv) / float(max_lv - min_lv)))
    return round(lo + (hi - lo) * t, 4)


_CELL_TOK_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?%?$|^[+-]?\d+(?:\.\d+)?(?:\s*,\s*[+-]?\d+(?:\.\d+)?)+$")
_LEVEL_TABLE_END_MARKERS: frozenset[str] = frozenset(
    {
        "Acronym",
        "Id",
        "BaseType",
        "Class",
        "TargetTypes",
        "Type",
        "ItemType",
        "ActiveSkillsCode",
    }
)


def _level_req_for(gem_meta: Any | None, lv: int) -> int:
    """Return the exact PoE2DB ``Requires Level`` token for a gem level (Lv1=0, Lv21+=90)."""
    if lv <= 1:
        return 0
    if gem_meta is not None:
        lt = getattr(gem_meta, "level_table", None) or {}
        row = lt.get(lv) or lt.get(min(20, lv))
        if row is not None:
            req = int(getattr(row, "req_level", 0) or 0)
            if req > 0:
                return req
    if lv >= 21:
        return 90
    return int(gm.GEM_REQ_LV.get(min(20, lv), 0))


def _header_attrs_and_mana(header_tokens: Sequence[str]) -> tuple[int, bool]:
    """Count attribute columns after ``Requires Level`` and detect a leading ``Mana`` column."""
    try:
        idx = list(header_tokens).index("Requires Level")
    except ValueError:
        return 0, False
    j = idx + 1
    attrs = 0
    while j < len(header_tokens) and header_tokens[j] in ("Str", "Dex", "Int"):
        attrs += 1
        j += 1
    has_mana = j < len(header_tokens) and header_tokens[j].strip().lower() == "mana"
    return attrs, has_mana


def _numeric_cell(tok: str) -> float | None:
    ts = tok.strip()
    if not ts or "," in ts or ts.endswith("%"):
        return None
    try:
        return float(ts)
    except ValueError:
        return None


def _pct_cell(tok: str) -> float | None:
    ts = tok.strip()
    if not ts.endswith("%") or "," in ts:
        return None
    try:
        return float(ts[:-1])
    except ValueError:
        return None


def _parse_level_effect_table(
    raw_txt: str,
    skill_name: str,
    min_lv: int,
    *,
    gem_meta: Any | None = None,
) -> dict[int, SkillLevelRow]:
    """Parse exact per-level rows from a PoE2DB ``Level Effect`` table in ``data/poe2db_1.0/<Skill>.txt``.

    Handles both markdown pipe tables and line-per-cell PoE2DB dumps. At Lv21+ the ``Requires Level`` and
    attribute columns are dropped, so effect columns are aligned using the header's attribute count.
    """
    lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
    tbl_start = -1
    for i, ln in enumerate(lines):
        if ln.startswith("Level Effect"):
            tbl_start = i + 1
            break
    if tbl_start < 0:
        return {}
    # Trim trailing non-table dumps (`Acronym`, `Version history`, etc.).
    tail = lines[tbl_start:]
    for i, ln in enumerate(tail):
        if ln in _LEVEL_TABLE_END_MARKERS or ln.startswith(
            ("Version history", "Supported By", "Show hidden", "Skills can be managed", "$(function")
        ):
            tail = tail[:i]
            break
    if not tail:
        return {}

    raw_rows: dict[int, list[str]] = {}
    if tail[0].startswith("|"):
        header_cells = [c.strip() for c in tail[0].strip("|").split("|")]
        attrs, has_mana = _header_attrs_and_mana(header_cells)
        for ln in tail[1:]:
            if not ln.startswith("|"):
                if raw_rows:
                    break
                continue
            parts = [c.strip() for c in ln.strip("|").split("|")]
            if not parts or not parts[0].isdigit():
                continue
            # Keep non-empty cells; Lv21+ rows omit Req/attr cells entirely.
            raw_rows[int(parts[0])] = [p for p in parts if p]
    else:
        min_lv_eff = max(1, int(min_lv))
        # Lv21..40 rows have a constant effect-column width and terminate the table.
        start21 = width = -1
        empty_tail = False
        for w_cand in range(2, 20):
            i_cand = len(tail) - 20 * w_cand
            if i_cand < 0:
                continue
            if not all(tail[i_cand + k * w_cand] == str(21 + k) for k in range(20)):
                continue
            if not all(
                _CELL_TOK_RE.match(tok)
                for k in range(20)
                for tok in tail[i_cand + k * w_cand + 1 : i_cand + (k + 1) * w_cand]
            ):
                continue
            start21, width = i_cand, w_cand
            break
        if start21 < 0 and len(tail) >= 20 and tail[-20:] == [str(21 + k) for k in range(20)]:
            # Degenerate tables (e.g. Vaal Standard) with empty Lv21+ rows (`21`, `22`, ...).
            start21, width, empty_tail = len(tail) - 20, 1, True
        if start21 < 0:
            return {}
        pre = tail[:start21]

        @functools.cache
        def _solve(pos: int, lv: int) -> tuple[tuple[str, ...], ...] | None:
            if pos >= len(pre) or pre[pos] != str(lv):
                return None
            if pos + 1 >= len(pre) or pre[pos + 1] != str(_level_req_for(gem_meta, lv)):
                return None
            if lv == 20:
                row = pre[pos:]
                if len(row) <= 20 and all(_CELL_TOK_RE.match(t) for t in row[2:]):
                    return (tuple(row),)
                return None
            nxt = str(lv + 1)
            req_nxt = str(_level_req_for(gem_meta, lv + 1))
            for j in range(pos + 2, len(pre) - 1):
                if pre[j] != nxt or pre[j + 1] != req_nxt:
                    continue
                if not all(_CELL_TOK_RE.match(t) for t in pre[pos + 2 : j]):
                    continue
                rest = _solve(j, lv + 1)
                if rest is not None:
                    return (tuple(pre[pos:j]),) + rest
            return None

        solved: tuple[tuple[str, ...], ...] | None = None
        data_start = -1
        for ds in range(len(pre) - 2, -1, -1):
            if pre[ds] == str(min_lv_eff) and pre[ds + 1] == str(_level_req_for(gem_meta, min_lv_eff)):
                cand = _solve(ds, min_lv_eff)
                if cand is not None:
                    solved, data_start = cand, ds
                    break
        if solved is None or data_start < 0:
            return {}
        header_cells = pre[:data_start]
        attrs, has_mana = _header_attrs_and_mana(header_cells)
        for i, row in enumerate(solved):
            raw_rows[min_lv_eff + i] = list(row)
        for k in range(20):
            raw_rows[21 + k] = tail[start21 + k * width : start21 + (k + 1) * width]
        if empty_tail:
            pass

    rows: dict[int, SkillLevelRow] = {}
    for lv in sorted(raw_rows):
        cells = raw_rows[lv]
        if not cells:
            continue
        if lv >= 21:
            req_lv = 90
            eff = cells[1:]
        else:
            req_lv = int(cells[1]) if len(cells) > 1 and _INT_TOK_RE.match(cells[1]) else _level_req_for(gem_meta, lv)
            eff = cells[2 + attrs :]

        mana_val = 0.0
        if has_mana and eff:
            mv = _numeric_cell(eff[0])
            if mv is not None:
                mana_val = mv

        pct_vals = [v for t in eff if (v := _pct_cell(t)) is not None]
        ad_val = pct_vals[0] if pct_vals else 100.0

        extra: dict[str, float] = {}
        if skill_name == "Shadow Assault":
            if len(pct_vals) >= 3:
                extra["shade_dash_ad_pct"] = pct_vals[2]
        elif skill_name == "Herald of Blood":
            if eff:
                bm = _numeric_cell(eff[0])
                if bm is not None:
                    extra["bleed_mag_inc"] = bm
            for c in eff:
                pm = _PAIR_TOK_RE.match(c.strip())
                if pm:
                    extra["phys_min"] = float(pm.group(1))
                    extra["phys_max"] = float(pm.group(2))
                    break
        elif skill_name == "Herald of Ice":
            extra["explosion_ad_pct"] = ad_val
        elif skill_name == "Herald of Thunder":
            extra["bolt_ad_pct"] = ad_val
            for c in reversed(eff):
                if _INT_TOK_RE.match(c):
                    extra["bolt_count"] = float(c)
                    break
        elif skill_name == "Herald of Ash":
            if eff:
                last = _numeric_cell(eff[-1])
                if last is not None:
                    extra["overkill_pct"] = last
        elif skill_name == "Herald of Chayula":
            if eff:
                last = _numeric_cell(eff[-1])
                if last is not None:
                    extra["decay_per_hit"] = last
        elif skill_name == "Infernal Cry":
            if eff and (last := _numeric_cell(eff[-1])) is not None:
                extra["empower_extra_fire_pct"] = last
        elif skill_name == "Berserk":
            if eff and (last := _numeric_cell(eff[-1])) is not None:
                extra["rage_effect_pct"] = last
        elif skill_name == "Freezing Mark":
            for c in eff:
                pm = _PAIR_TOK_RE.match(c.strip())
                if pm:
                    extra["freeze_buildup_more_pct"] = float(pm.group(1))
                    break
        elif skill_name == "Sniper's Mark":
            for c in reversed(eff):
                if _pct_cell(c) is not None:
                    extra["crit_dmg_bonus_pct"] = float(_pct_cell(c) or 0.0)
                    break
                if _numeric_cell(c) is not None:
                    extra["crit_dmg_bonus_pct"] = float(_numeric_cell(c) or 0.0)
                    break
        elif skill_name == "Jagged Edge":
            if eff:
                ms = _numeric_cell(eff[0])
                if ms is not None:
                    extra["max_shards"] = ms
            for c in eff:
                pm = _PAIR_TOK_RE.match(c.strip())
                if pm:
                    extra["shard_phys_min"] = float(pm.group(1))
                    extra["shard_phys_max"] = float(pm.group(2))
                    break
        elif skill_name == "Charge Regulation":
            if eff:
                v = _numeric_cell(eff[0])
                if v is not None:
                    extra["frenzy_skill_speed_pct"] = v
        elif skill_name == "Into the Breach":
            if eff:
                v = _numeric_cell(eff[0])
                if v is not None:
                    extra["spawn_interval_s"] = v
            v2 = _numeric_cell(eff[1]) if len(eff) > 1 else 0.0
            extra["flame_effect_inc_pct"] = float(v2 if v2 is not None else 0.0)
        elif skill_name == "Blade Plunge":
            if len(eff) > 3:
                v = _pct_cell(eff[3])
                if v is not None:
                    extra["explosion_ad_pct"] = v
        elif skill_name == "Rending Dash":
            if len(eff) > 1:
                v = _numeric_cell(eff[1])
                if v is not None:
                    extra["cooldown_s"] = v / 1000.0
        elif skill_name == "Blade of Night":
            if pct_vals:
                extra["grasp_explosion_ad_pct"] = pct_vals[-1]
        elif skill_name == "Worldcutter":
            if len(eff) > 3 and (v := _pct_cell(eff[3])) is not None:
                extra["sand_enhanced_ad_pct"] = v
            if len(eff) > 4 and (v := _numeric_cell(eff[4])) is not None:
                extra["blood_ground_dps"] = v
        elif skill_name == "Sand Scour" and len(pct_vals) >= 2:
            extra["sand_disk_ad_pct"] = pct_vals[-1]

        rows[lv] = SkillLevelRow(
            level=lv,
            req_lv=req_lv,
            mana=mana_val,
            ad_pct=ad_val,
            extra_fields=extra,
        )
    return rows


@functools.lru_cache(maxsize=256)
def load_skill_spec(skill_name: str, *, poe2db_dir: Path = _P.POE2DB_DIR) -> SkillSpec:
    """Parse a Priority-1 PoE2 1.0 skill from ``data/poe2db_1.0/<Skill>.txt`` + ``core.gem_meta``."""
    meta_map = gm.load_all_gem_meta(poe2db_dir=poe2db_dir)
    g = gm.get_gem_meta(skill_name, meta=meta_map, poe2db_dir=poe2db_dir)
    raw_txt = ""
    card = ""
    src_path = poe2db_dir / g.source_file
    if g.source_file and not g.source_file.startswith("GGPK:") and src_path.exists():
        raw_txt = src_path.read_text(encoding="utf-8", errors="ignore")
        card = _extract_card_section(raw_txt)

    st_lower = {s.lower() for s in (*g.skill_types, *g.tags)}
    ggpk_st = {s.lower() for s in g.skill_types}
    flags = dict(_SKILL_SPECIAL_FLAGS.get(g.name, {}))
    qspec = mech.SKILL_QUALITY_SPECS.get(g.name)
    # Primary stat set only: exclude secondary stat sets (Ambushing, Readied Spin, Sand-Enhanced, etc.).
    primary_card = card.split("Additional Effects From Quality", 1)[0]

    as_rng = _parse_range_or_val(r"Attack Speed:\s*([^%]+%)", card)
    if as_rng:
        base_as_mult = as_rng[0] / 100.0
    elif qspec is not None and qspec.is_attack:
        base_as_mult = qspec.skill_as_mult
    else:
        base_as_mult = 1.0
    if g.name == "Cyclone" and base_as_mult == 1.0:
        base_as_mult = 3.30

    ad_rng = _parse_range_or_val(r"Attack Damage:\s*(\([^)]+\)|\d+(?:\.\d+)?)%", primary_card)
    mana_rng = _parse_range_or_val(r"Cost:\s*(\([^)]+\)|\d+(?:\.\d+)?)\s*Mana", card)
    is_cost_per_s = bool(re.search(r"Cost:\s*[^\n]{1,40}Mana\s+per\s+second", card, re.IGNORECASE))
    cast_rng = _parse_range_or_val(r"(?:Cast|Use) Time:\s*(\d+(?:\.\d+)?)\s*s", primary_card)
    cd_rng = _parse_range_or_val(r"Cooldown Time:\s*(\([^)]+\)|\d+(?:\.\d+)?)\s*s", primary_card)
    dur_val: float | None = None
    for m_dur in re.finditer(r"(?:(?:Base|Mark) )?duration is\s*(\d+(?:\.\d+)?)\s*seconds?", primary_card):
        prefix = primary_card[max(0, m_dur.start() - 20) : m_dur.start()].strip().lower()
        if prefix.endswith(("blood ground", "sandstorm")):
            continue
        dur_val = float(m_dur.group(1))
        break
    dur_rng = (dur_val, dur_val) if dur_val is not None else None
    glory_rng = _parse_range_or_val(r"Requires\s*(\d+(?:\.\d+)?)\s*Glory", card)
    crit_rng = _parse_range_or_val(r"Critical Hit Chance:\s*(\d+(?:\.\d+)?)%", primary_card)

    min_lv = max(1, int(g.min_level or (g.tier or 1)))
    req_lv_min = int(g.req_level or gm.GEM_REQ_LV.get(min_lv, 1))
    ad_lo, ad_hi = ad_rng if ad_rng else (100.0, 100.0)
    mana_lo, mana_hi = mana_rng if mana_rng else (0.0, 0.0)

    # Priority 1: parse exact per-level rows from `Level Effect` table; only fill missing levels via interpolation
    parsed_levels = _parse_level_effect_table(raw_txt, g.name, min_lv, gem_meta=g) if raw_txt else {}
    _parsed_has_mana = any(r.mana > 0.0 for r in parsed_levels.values())
    ggpk_cold_levels = flags.get("ggpk_cold_levels") if isinstance(flags.get("ggpk_cold_levels"), Mapping) else None
    levels: dict[int, SkillLevelRow] = {}
    for lv in range(min_lv, 41):
        if ggpk_cold_levels is not None and lv in ggpk_cold_levels:
            g_req, g_mana, g_lo, g_hi = ggpk_cold_levels[lv]
            levels[lv] = SkillLevelRow(
                level=lv,
                req_lv=int(g_req),
                mana=float(g_mana),
                ad_pct=100.0,
                extra_fields={"min_cold": float(g_lo), "max_cold": float(g_hi)},
            )
            continue
        if lv in parsed_levels:
            pr = parsed_levels[lv]
            if not _parsed_has_mana and mana_lo > 0.0 and pr.mana == 0.0:
                pr = SkillLevelRow(
                    level=pr.level,
                    req_lv=pr.req_lv,
                    mana=_interp(mana_lo, mana_hi, min(20, lv), min_lv),
                    ad_pct=pr.ad_pct,
                    extra_fields=pr.extra_fields,
                )
            levels[lv] = pr
            continue
        glr = g.level_table.get(min(20, lv)) if g.level_table else None
        req_lv = int(glr.req_level) if glr is not None else int(gm.GEM_REQ_LV.get(min(20, lv), req_lv_min))
        extra_fb: dict[str, float] = {}
        if g.name == "Charge Regulation":
            extra_fb["frenzy_skill_speed_pct"] = round(_interp(18.0, 19.0, min(20, lv), 14, 20), 2)
        elif g.name == "Into the Breach":
            extra_fb["spawn_interval_s"] = round(_interp(1.40, 1.21, min(20, lv), 1, 20), 4)
            extra_fb["flame_effect_inc_pct"] = round(_interp(0.0, 50.0, min(20, lv), 1, 20), 2)
        if lv <= 20:
            ad_lv = _interp(ad_lo, ad_hi, lv, min_lv)
            mana_lv = _interp(mana_lo, mana_hi, lv, min_lv)
        else:
            # Extrapolate cleanly for +1..+5 skill gem levels (e.g. Prism of Belief) using Lv19->20 slope
            r20 = levels.get(20)
            r19 = levels.get(19)
            step_ad = (r20.ad_pct - r19.ad_pct) if (r20 and r19) else max(0.0, (ad_hi - ad_lo) / max(1, 20 - min_lv))
            step_m = (r20.mana - r19.mana) if (r20 and r19) else max(0.0, (mana_hi - mana_lo) / max(1, 20 - min_lv))
            ad_lv = round((r20.ad_pct if r20 else ad_hi) + step_ad * (lv - 20), 4)
            mana_lv = round((r20.mana if r20 else mana_hi) + step_m * (lv - 20), 4)
            if r20 and r19 and "shade_dash_ad_pct" in r20.extra_fields and "shade_dash_ad_pct" in r19.extra_fields:
                extra_fb["shade_dash_ad_pct"] = round(
                    r20.extra_fields["shade_dash_ad_pct"]
                    + (r20.extra_fields["shade_dash_ad_pct"] - r19.extra_fields["shade_dash_ad_pct"]) * (lv - 20),
                    2,
                )
        levels[lv] = SkillLevelRow(
            level=lv,
            req_lv=req_lv,
            mana=mana_lv,
            ad_pct=ad_lv,
            extra_fields=extra_fb,
        )

    # Pull canonical attack_time_override_s & cast_time_s from `core.mechanics.SKILL_QUALITY_SPECS` when present
    atk_time_override = qspec.attack_time_override_s if (qspec and qspec.attack_time_override_s) else None
    cast_time_s = float(
        flags.get(
            "cast_time_s",
            cast_rng[0] if cast_rng else ((qspec.cast_time_s or 0.0) if (qspec and not qspec.is_attack) else 0.0),
        )
    )
    cooldown_s = float(flags.get("cooldown_s", cd_rng[1] if cd_rng else ((qspec.cooldown_s or 0.0) if qspec else 0.0)))
    duration_s = float(flags.get("duration_s", dur_rng[0] if dur_rng else 0.0))
    hit_interval_s = float(flags.get("hit_interval_s", 0.0))
    glory_cost = float(flags.get("glory_cost", glory_rng[0] if glory_rng else 0.0))

    if "base_crit_pct" in flags:
        base_crit_pct: float | None = float(flags["base_crit_pct"])
    elif crit_rng is not None:
        base_crit_pct = float(crit_rng[0])
    else:
        base_crit_pct = None

    weapon_reqs = _parse_weapon_reqs(card)
    if not weapon_reqs:
        if "sword" in st_lower:
            weapon_reqs = ("One Hand Swords", "Two Hand Swords")
        elif "dagger" in st_lower:
            weapon_reqs = ("Daggers",)

    # Priority-1 reactive block / parry counter-skills (`Duplicity.txt:23`: "Can Block Damage from enemies")
    # and strict Dual-Wield-only weapon requirements (`Gladiators_Prowess.txt`, `Duplicity.txt`).
    if re.search(r"Can\s+Block\s+Damage\s+from\s+enemies", raw_txt, re.IGNORECASE):
        flags["is_reactive_block"] = True
    req_line_m = re.search(r"Requires:\s*([^\n]+)", card)
    if req_line_m:
        req_txt = req_line_m.group(1)
        if re.search(r"\bDual\s+(?:Daggers|Swords)\b", req_txt, re.IGNORECASE) and not re.search(
            r"\b(?:Two\s+Hand|One\s+Hand)\b", req_txt, re.IGNORECASE
        ):
            flags["requires_dual_wield"] = True
            if re.search(r"Parrying\s+Shield", req_txt, re.IGNORECASE):
                flags["allows_parrying_shield"] = True

    is_melee = "melee" in st_lower and g.name not in ("Whirling Blades", "Blade Vortex", "Chayula's Will")
    is_area = ("area" in st_lower or "aoe" in st_lower) and g.name != "Whirling Blades"
    is_projectile = "projectile" in st_lower or "rangedattack" in st_lower

    # Parse primary skill-native damage conversion (e.g. `Converts 80% of Physical damage to Lightning damage`).
    # Read strictly from `primary_card` (pre-quality, pre-secondary stat sets) and skip warcry Boosted Attacks clauses.
    primary_block = re.split(r"\b(?:Beam|Version history|Level Effect)\b", primary_card, maxsplit=1)[0]
    skill_conv_map: dict[str, dict[str, float]] = {}
    for m_conv in re.finditer(
        r"Converts\s+(\d+(?:\.\d+)?)\s*%\s+of\s+(Physical|Fire|Cold|Lightning)\s+[Dd]amage\s+to\s+(Fire|Cold|Lightning|Chaos)\s+[Dd]amage",
        primary_block,
    ):
        if re.match(r"\s*with\s+(?:Boosted|Empowered)\s+Attacks\b", primary_block[m_conv.end() :], re.IGNORECASE):
            continue
        pct_v = float(m_conv.group(1)) / 100.0
        src_t = m_conv.group(2).lower()
        dst_t = m_conv.group(3).lower()
        if src_t not in skill_conv_map:
            skill_conv_map[src_t] = {}
        if dst_t not in skill_conv_map[src_t]:
            skill_conv_map[src_t][dst_t] = pct_v

    # Data-driven primary stat-set modifiers (never read secondary Ambushing/Readied Spin stat sets).
    base_deals_no_damage = bool(
        flags.get("base_deals_no_damage")
        or re.search(
            r"\b(?:base\s+deal\s+no\s+damage|display\s+statset\s+no\s+hit\s+damage)\b", primary_card, re.IGNORECASE
        )
    )
    if base_deals_no_damage:
        flags["base_deals_no_damage"] = True
    more_as_mult = float(flags.get("more_as_mult", 1.0))
    if "more_as_mult" not in flags and raw_txt:
        _raw_card_m = re.search(
            r"(?:SkillGem\w+|SupportGem\w+)\s*\">\s*(.*?)(?=Skills can be managed|Place into|Recommended Support|Show hidden|\Z)",
            raw_txt,
            re.DOTALL,
        )
        _raw_primary = (_raw_card_m.group(1) if _raw_card_m else raw_txt[:2500]).split(
            "Additional Effects From Quality", 1
        )[0]
        prev_nonempty = ""
        for raw_ln in _raw_primary.splitlines():
            stripped_ln = raw_ln.strip()
            if not stripped_ln:
                continue
            m_more_as = re.fullmatch(
                r"(\d+(?:\.\d+)?)\s*%\s*more\s+Attack\s+Speed",
                stripped_ln,
                re.IGNORECASE,
            )
            if m_more_as and "dual wielding" not in prev_nonempty.lower():
                more_as_mult = 1.0 + float(m_more_as.group(1)) / 100.0
                break
            prev_nonempty = stripped_ln
    if more_as_mult != 1.0:
        flags["more_as_mult"] = more_as_mult
        flags["more_as_pct"] = round((more_as_mult - 1.0) * 100.0, 4)
    dw_damage_mult = float(flags.get("dw_damage_mult", 1.0))
    _dw_full_card = raw_txt.split("Show hidden stats", 1)[0] if raw_txt else primary_card
    _dw_search_card = _dw_full_card if base_deals_no_damage else primary_card
    m_dw_dmg = re.search(
        r"While\s+Dual\s+Wielding\s*,?\s*both\s+weapons\s+hit\s+with\s+(\d+(?:\.\d+)?)\s*%\s*less\s+damage",
        _dw_search_card,
        re.IGNORECASE,
    )
    if m_dw_dmg and "dw_damage_mult" not in flags:
        dw_damage_mult = 1.0 - float(m_dw_dmg.group(1)) / 100.0
    elif "dw_damage_mult" not in flags:
        m_dw_final = re.search(
            r"active\s+skill\s+damage\s+\+%\s+final\s+while\s+dual\s+wielding\s*\[\s*(-?\d+(?:\.\d+)?)\s*\]",
            _dw_search_card,
            re.IGNORECASE,
        )
        if m_dw_final:
            dw_damage_mult = max(0.0, 1.0 + float(m_dw_final.group(1)) / 100.0)
    if dw_damage_mult != 1.0:
        flags["dw_damage_mult"] = dw_damage_mult
        if dw_damage_mult < 1.0:
            flags["dw_damage_less_pct"] = round((1.0 - dw_damage_mult) * 100.0, 4)
        else:
            flags["dw_damage_more_pct"] = round((dw_damage_mult - 1.0) * 100.0, 4)
    if re.search(
        r"Both\s+weapons\s+Hit\s+separately(?:\s+with\s+\d+(?:\.\d+)?\s*%\s*less\s+damage)?\s+while\s+Dual\s+Wielding"
        r"|both\s+weapons\s+Hit\s+separately\s+with\s+\d+(?:\.\d+)?\s*%\s*less\s+damage"
        r"|Performs\s+an\s+additional\s+main\s+hand\s+Hit\s+while\s+Dual\s+Wielding",
        _dw_search_card,
        re.IGNORECASE,
    ):
        flags["dw_hits_per_swing"] = 2
    elif "dw_combo_hits" not in flags:
        if re.search(
            r"First\s+Attack\s+Hits\s+separately\s+with\s+both\s+weapons\s+while\s+Dual\s+Wielding",
            _dw_full_card,
            re.IGNORECASE,
        ):
            _dw_final_sec = _dw_full_card.split("Final Strike", 1)[1] if "Final Strike" in _dw_full_card else ""
            if _dw_final_sec and re.search(
                r"Both\s+weapons\s+Hit\s+separately\s+while\s+Dual\s+Wielding",
                _dw_final_sec,
                re.IGNORECASE,
            ):
                flags["dw_combo_hits"] = (2, 1, 2)
            else:
                flags["dw_combo_hits"] = (2, 1, 1)
        elif re.search(
            r"Second\s+and\s+third\s+Attack\s+Hit\s+separately\s+with\s+both\s+weapons\s+while\s+Dual\s+Wielding",
            _dw_full_card,
            re.IGNORECASE,
        ):
            flags["dw_combo_hits"] = (1, 2, 2)
        elif re.search(
            r"First\s+and\s+third\s+Attack\s+Hit\s+separately\s+with\s+both\s+weapons\s+while\s+Dual\s+Wielding",
            _dw_full_card,
            re.IGNORECASE,
        ):
            flags["dw_combo_hits"] = (2, 1, 2)
    m_dw_more_as = re.search(
        r"(\d+(?:\.\d+)?)\s*%\s*more\s+attack\s+speed\s+while\s+Dual\s+Wielding",
        primary_card,
        re.IGNORECASE,
    )
    if m_dw_more_as and "dw_more_as" not in flags:
        flags["dw_more_as"] = float(m_dw_more_as.group(1)) / 100.0
    additional_attack_time_s = float(
        flags.get("additional_attack_time_s", (qspec.additional_attack_time_s if qspec else 0.0))
    )
    if additional_attack_time_s > 0.0:
        flags["additional_attack_time_s"] = additional_attack_time_s

    dw_as_mult = 1.0
    if "dw_more_as" in flags:
        dw_as_mult = 1.0 + float(flags["dw_more_as"])
    elif "dw_less_as" in flags:
        dw_as_mult = 1.0 - float(flags["dw_less_as"])
    primed_t_mult = float(flags.get("primed_attack_time_mult", 1.0))
    shade_rng = (
        (float(flags["shade_dash_ad_lo"]), float(flags["shade_dash_ad_hi"]))
        if ("shade_dash_ad_lo" in flags and "shade_dash_ad_hi" in flags)
        else None
    )
    grasp_rng = (
        (float(flags["grasp_explosion_ad_lo"]), float(flags["grasp_explosion_ad_hi"]))
        if ("grasp_explosion_ad_lo" in flags and "grasp_explosion_ad_hi" in flags)
        else None
    )
    req_frenzy_m = re.search(
        r"Requires\s+(\d+)\s+Frenzy\s+Charges?\s+to\s+use|active\s+skill\s+requires\s+X\s+frenzy\s+charges\s*\[\s*(\d+)\s*\]",
        raw_txt,
        re.IGNORECASE,
    )
    if req_frenzy_m:
        requires_frenzy_charges = int(req_frenzy_m.group(1) or req_frenzy_m.group(2))
    elif re.search(r"Requires\s+at\s+least\s+one\s+Frenzy\s+Charge\s+to\s+use", raw_txt, re.IGNORECASE):
        requires_frenzy_charges = 1
    else:
        requires_frenzy_charges = 0
    consumes_frenzy_charges = bool(re.search(r"Consumes?\s+(?:your|all)\s+Frenzy\s+Charges?", raw_txt, re.IGNORECASE))
    cannot_gain_frenzy_during_use = bool(
        re.search(r"cannot\s+gain\s+Frenzy\s+Charges?\s+while\s+using", raw_txt, re.IGNORECASE)
    )
    strikes_fc_m = re.search(
        r"Strikes\s+(\d+)\s+times?\s+per\s+Frenzy\s+Charge\s+Consumed(?:,\s*with\s+(\d+(?:\.\d+)?)\s*%\s+more\s+Attack\s+Speed)?",
        raw_txt,
        re.IGNORECASE,
    )
    strikes_per_frenzy_charge = int(strikes_fc_m.group(1)) if strikes_fc_m else 0
    charge_more_as = (1.0 + float(strikes_fc_m.group(2)) / 100.0) if (strikes_fc_m and strikes_fc_m.group(2)) else 1.0
    keep_fc_m = re.search(
        r"\(\s*0\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s+chance\s+to\s+not\s+remove\s+(?:Frenzy\s+)?Charges?",
        raw_txt,
        re.IGNORECASE,
    )
    keep_charge_chance_per_q = (float(keep_fc_m.group(1)) / 2000.0) if keep_fc_m else 0.0

    # Wave 22l: Auto-parse declarative `SkillMechanics` from primary card + structured flags.
    m_sg_dur = re.search(r"Shocked\s+Ground\s+duration\s+is\s+(\d+(?:\.\d+)?)\s+seconds?", primary_card, re.IGNORECASE)
    m_intim = re.search(r"Intimidates\s+enemies\s+for\s+(\d+(?:\.\d+)?)\s+seconds?", primary_card, re.IGNORECASE)
    m_emp_pow = re.search(
        r"Empowers\s+one\s+Attack\s+per\s+(\d+)\s+enemy\s+Power\s+in\s+range,\s*counting\s+up\s+to\s+(\d+)\s+Power",
        primary_card,
        re.IGNORECASE,
    )
    m_emp_fire = re.search(
        r"Empowered\s+Attacks\s+Gain\s+\(\s*(\d+(?:\.\d+)?)\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s+of\s+damage\s+as\s+extra\s+Fire",
        primary_card,
        re.IGNORECASE,
    )
    m_emp_chaos = re.search(
        r"Empowered\s+Attacks\s+Gain\s+\(\s*(\d+(?:\.\d+)?)\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s+of\s+damage\s+as\s+extra\s+Chaos",
        primary_card,
        re.IGNORECASE,
    )
    m_q_cdr = re.search(
        r"\(\s*0\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s*increased\s+Cooldown\s+Recovery\s+Rate",
        card,
        re.IGNORECASE,
    )
    m_q_dur = re.search(
        r"\(\s*0\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s*increased\s+Skill\s+Effect\s+Duration",
        card,
        re.IGNORECASE,
    )
    m_q_fire = re.search(
        r"Empowered\s+Attacks\s+Gain\s+\+\(\s*0\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s+of\s+damage\s+as\s+extra\s+Fire",
        card,
        re.IGNORECASE,
    )
    m_q_chaos = re.search(
        r"Empowered\s+Attacks\s+Gain\s+\+\(\s*0\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s+of\s+damage\s+as\s+extra\s+Chaos",
        card,
        re.IGNORECASE,
    )
    m_storm_int = re.search(r"Storm\s+Hits\s+enemies\s+every\s+(\d+(?:\.\d+)?)\s+seconds?", primary_card, re.IGNORECASE)
    m_storm_dur = re.search(r"Storm\s+duration\s+is\s+(\d+(?:\.\d+)?)\s+seconds?", primary_card, re.IGNORECASE)
    m_storm_lim = re.search(r"Limit\s+(\d+)\s+Storms?", primary_card, re.IGNORECASE)
    m_storm_ev = re.search(
        r"\(\s*(\d+(?:\.\d+)?)\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s*more\s+Evasion\s+Rating\s+while\s+in\s+Storm",
        primary_card,
        re.IGNORECASE,
    )
    m_pois_mag = re.search(
        r"(\d+(?:\.\d+)?)\s*%\s*more\s+Magnitude\s+of\s+Poison\s+inflicted", primary_card, re.IGNORECASE
    )
    m_dw_pois = re.search(
        r"Targets\s+can\s+be\s+affected\s+by\s+\+(\d+)\s+Poisons?\s+from\s+this\s+Skill",
        primary_card,
        re.IGNORECASE,
    )
    mechanics = SkillMechanics(
        creates_shocked_ground_dur_s=float(
            flags.get("creates_shocked_ground_dur_s", m_sg_dur.group(1) if m_sg_dur else 0.0)
        ),
        inflicts_intimidate_dur_s=float(flags.get("inflicts_intimidate_dur_s", m_intim.group(1) if m_intim else 0.0)),
        fate_link_dur_s=float(flags.get("fate_link_dur_s", 0.0)),
        fate_link_chaos_share_pct=float(flags.get("fate_link_chaos_share_pct", 0.0)),
        inflicts_wind_blades=int(flags.get("inflicts_wind_blades", 0)),
        empower_per_power=int(flags.get("empower_per_power", m_emp_pow.group(1) if m_emp_pow else 0)),
        empower_power_cap=int(flags.get("empower_power_cap", m_emp_pow.group(2) if m_emp_pow else 0)),
        empower_extra_fire_lo=float(flags.get("empower_extra_fire_lo", m_emp_fire.group(1) if m_emp_fire else 0.0)),
        empower_extra_fire_hi=float(flags.get("empower_extra_fire_hi", m_emp_fire.group(2) if m_emp_fire else 0.0)),
        empower_extra_fire_per_q=float(
            flags.get(
                "empower_extra_fire_per_q",
                float(m_q_fire.group(1)) / 20.0 if m_q_fire else (0.5 if m_emp_fire else 0.0),
            )
        ),
        empower_extra_chaos_lo=float(flags.get("empower_extra_chaos_lo", m_emp_chaos.group(1) if m_emp_chaos else 0.0)),
        empower_extra_chaos_hi=float(flags.get("empower_extra_chaos_hi", m_emp_chaos.group(2) if m_emp_chaos else 0.0)),
        empower_extra_chaos_per_q=float(
            flags.get("empower_extra_chaos_per_q", float(m_q_chaos.group(1)) / 20.0 if m_q_chaos else 0.0)
        ),
        does_not_break_stealth=bool(
            flags.get(
                "does_not_break_stealth", bool(re.search(r"Does\s+not\s+break\s+Stealth", primary_card, re.IGNORECASE))
            )
        ),
        empower_shockwave_ad_lo=float(flags.get("empower_shockwave_ad_lo", 0.0)),
        empower_shockwave_ad_hi=float(flags.get("empower_shockwave_ad_hi", 0.0)),
        empower_shockwave_max_targets=int(flags.get("empower_shockwave_max_targets", 0)),
        empower_slam_aftershock=bool(flags.get("empower_slam_aftershock", False)),
        empower_strike_echo_base=int(flags.get("empower_strike_echo_base", 0)),
        empower_strike_echo_per_fc=int(flags.get("empower_strike_echo_per_fc", 0)),
        quality_warcry_speed_per_q=float(flags.get("quality_warcry_speed_per_q", 0.0)),
        buff_dur_s=float(flags.get("buff_dur_s", 0.0)),
        buff_dur_per_q_s=float(flags.get("buff_dur_per_q_s", 0.0)),
        buff_dur_per_fc_s=float(flags.get("buff_dur_per_fc_s", 0.0)),
        buff_flat_phys_per_fc_min_lo=float(flags.get("buff_flat_phys_per_fc_min_lo", 0.0)),
        buff_flat_phys_per_fc_min_hi=float(flags.get("buff_flat_phys_per_fc_min_hi", 0.0)),
        buff_flat_phys_per_fc_max_lo=float(flags.get("buff_flat_phys_per_fc_max_lo", 0.0)),
        buff_flat_phys_per_fc_max_hi=float(flags.get("buff_flat_phys_per_fc_max_hi", 0.0)),
        buff_wind_wave_ad_lo=float(flags.get("buff_wind_wave_ad_lo", 0.0)),
        buff_wind_wave_ad_hi=float(flags.get("buff_wind_wave_ad_hi", 0.0)),
        buff_flat_light_min_lo=float(flags.get("buff_flat_light_min_lo", 0.0)),
        buff_flat_light_min_hi=float(flags.get("buff_flat_light_min_hi", 0.0)),
        buff_flat_light_max_lo=float(flags.get("buff_flat_light_max_lo", 0.0)),
        buff_flat_light_max_hi=float(flags.get("buff_flat_light_max_hi", 0.0)),
        glory_per_shock=float(flags.get("glory_per_shock", 0.0)),
        glory_per_shock_per_q=float(flags.get("glory_per_shock_per_q", 0.0)),
        triggered_bolt_ad_lo=float(flags.get("triggered_bolt_ad_lo", 0.0)),
        triggered_bolt_ad_hi=float(flags.get("triggered_bolt_ad_hi", 0.0)),
        triggered_bolt_cd_s=float(flags.get("triggered_bolt_cd_s", 0.0)),
        glory_per_shade=float(flags.get("glory_per_shade", 0.0)),
        demon_shade_dur_s=float(flags.get("demon_shade_dur_s", 0.0)),
        demon_shade_whip_ad_lo=float(flags.get("demon_shade_whip_ad_lo", 0.0)),
        demon_shade_whip_ad_hi=float(flags.get("demon_shade_whip_ad_hi", 0.0)),
        glory_per_heavy_stun=float(flags.get("glory_per_heavy_stun", 0.0)),
        consumes_rage_for_frenzy_pct_per_rage=float(flags.get("consumes_rage_for_frenzy_pct_per_rage", 0.0)),
        blood_rage_life_cost_lo=float(flags.get("blood_rage_life_cost_lo", 0.0)),
        blood_rage_life_cost_hi=float(flags.get("blood_rage_life_cost_hi", 0.0)),
        blood_rage_cd_lo=float(flags.get("blood_rage_cd_lo", 0.0)),
        blood_rage_cd_hi=float(flags.get("blood_rage_cd_hi", 0.0)),
        blood_rage_dmg_inc_per_q=float(flags.get("blood_rage_dmg_inc_per_q", 0.0)),
        blood_rage_extra_fc_per_q=float(flags.get("blood_rage_extra_fc_per_q", 0.0)),
        storm_dur_s=float(flags.get("storm_dur_s", m_storm_dur.group(1) if m_storm_dur else 0.0)),
        storm_hit_interval_s=float(flags.get("storm_hit_interval_s", m_storm_int.group(1) if m_storm_int else 0.0)),
        storm_limit=int(flags.get("storm_limit", m_storm_lim.group(1) if m_storm_lim else 0)),
        storm_more_evasion_lo=float(flags.get("storm_more_evasion_lo", m_storm_ev.group(1) if m_storm_ev else 0.0)),
        storm_more_evasion_hi=float(flags.get("storm_more_evasion_hi", m_storm_ev.group(2) if m_storm_ev else 0.0)),
        triggered_on_slam_ad_lo=float(flags.get("triggered_on_slam_ad_lo", 0.0)),
        triggered_on_slam_ad_hi=float(flags.get("triggered_on_slam_ad_hi", 0.0)),
        triggered_on_slam_max_blades=int(flags.get("triggered_on_slam_max_blades", 0)),
        inherent_poison_chance=float(
            flags.get(
                "inherent_poison_chance",
                1.0 if re.search(r"Hits\s+inflict\s+Poison", primary_card, re.IGNORECASE) else 0.0,
            )
        ),
        inherent_more_poison_mag=float(
            flags.get("inherent_more_poison_mag", float(m_pois_mag.group(1)) / 100.0 if m_pois_mag else 0.0)
        ),
        quality_more_poison_mag_per_q=float(flags.get("quality_more_poison_mag_per_q", 0.0)),
        dw_extra_poison_stacks=int(flags.get("dw_extra_poison_stacks", m_dw_pois.group(1) if m_dw_pois else 0)),
        ambush_empowers_burst_lo=int(flags.get("ambush_empowers_burst_lo", 0)),
        ambush_empowers_burst_hi=int(flags.get("ambush_empowers_burst_hi", 0)),
        ambush_empowers_burst_per_q=float(flags.get("ambush_empowers_burst_per_q", 0.0)),
        virulent_burst_ad_lo=float(flags.get("virulent_burst_ad_lo", 0.0)),
        virulent_burst_ad_hi=float(flags.get("virulent_burst_ad_hi", 0.0)),
        poisoned_extra_chains_lo=int(flags.get("poisoned_extra_chains_lo", 0)),
        poisoned_extra_chains_hi=int(flags.get("poisoned_extra_chains_hi", 0)),
        inherent_more_shock_chance_pct=float(flags.get("inherent_more_shock_chance_pct", 0.0)),
        quality_shock_mag_per_q=float(flags.get("quality_shock_mag_per_q", 0.0)),
        quality_cdr_per_q=float(flags.get("quality_cdr_per_q", float(m_q_cdr.group(1)) / 20.0 if m_q_cdr else 0.0)),
        alt_quality_cdr_per_q=float(flags.get("alt_quality_cdr_per_q", 0.0)),
        quality_dur_inc_per_q=float(
            flags.get("quality_dur_inc_per_q", float(m_q_dur.group(1)) / 20.0 if m_q_dur else 0.0)
        ),
    )

    return SkillSpec(
        name=g.name,
        source_file=g.source_file,
        tier=g.tier,
        req_lv_min=req_lv_min,
        levels=levels,
        base_as_mult=base_as_mult,
        attack_time_override_s=atk_time_override,
        cast_time_s=cast_time_s,
        cooldown_s=cooldown_s,
        duration_s=duration_s,
        hit_interval_s=hit_interval_s,
        is_cost_per_second=is_cost_per_s,
        is_attack="attack" in (ggpk_st if ggpk_st else st_lower),
        is_spell="spell" in (ggpk_st if ggpk_st else st_lower),
        is_melee=is_melee,
        is_area=is_area,
        is_projectile=is_projectile,
        is_channel="channel" in st_lower or "channelling" in st_lower,
        is_strike="strike" in st_lower,
        is_slam="slam" in st_lower,
        is_travel="travel" in st_lower or "movement" in st_lower,
        is_warcry="warcry" in st_lower,
        is_mark="mark" in st_lower,
        is_banner="banner" in st_lower,
        is_herald="herald" in st_lower,
        is_persistent=(
            bool(flags["is_persistent"])
            if "is_persistent" in flags
            else ("persistent" in st_lower or "ongoingskill" in st_lower)
        ),
        is_triggered="triggered" in st_lower,
        is_meta="meta" in st_lower,
        is_parry_opener="skillconsumesparried" in st_lower,
        has_limit="limit" in st_lower,
        min_level=min_lv,
        ascendancy_owner=_ascendancy_skill_owners().get(g.name),
        weapon_classes_required=weapon_reqs,
        glory_cost=glory_cost,
        reservation_spirit=int(flags.get("reservation_spirit", g.reservation_spirit)),
        base_crit_pct=base_crit_pct,
        added_damage_effectiveness=round(levels[max(levels)].ad_pct / 100.0, 4) if levels else 1.0,
        skill_conversions=skill_conv_map,
        special_flags=flags,
        dw_as_mult=dw_as_mult,
        dw_hits_per_swing=int(flags.get("dw_hits_per_swing", 1)),
        dw_combo_hits=tuple(int(x) for x in flags.get("dw_combo_hits", ())),
        requires_impaled_target=bool(flags.get("requires_impaled_target", False)),
        cannot_impale=bool(flags.get("cannot_impale", False)),
        impales_on_hit=int(flags.get("impales_on_hit", 0)),
        more_impale_mag=float(flags.get("more_impale_mag", 0.0)),
        quality_extra_chaos_per_q=float(flags.get("quality_extra_chaos_per_q", 0.0)),
        quality_res_eff_per_q=float(flags.get("quality_res_eff_per_q", 0.0)),
        alt_quality_res_eff_per_q=float(flags.get("alt_quality_res_eff_per_q", 0.0)),
        primed_more_dmg=float(flags.get("primed_explosion_more", 1.0)),
        primed_as_mult=(1.0 / primed_t_mult) if primed_t_mult > 0.0 else 1.0,
        stage_max=int(flags.get("max_stages", 1)),
        more_dmg_per_stage=float(flags.get("more_per_stage", 0.0)),
        resets_channel_each_cast=bool(flags.get("resets_channel_each_cast", False)),
        moves_while_using=bool(flags.get("moves_while_using", False)),
        base_pack_mult=float(flags["base_pack_mult"]) if "base_pack_mult" in flags else None,
        boss_overlap_hits=float(flags.get("boss_overlap_hits", 1.0)),
        inherent_bleed_chance=float(flags.get("inherent_bleed_chance", 0.0)),
        weakness_hp_pct=float(flags.get("weakness_max_life_frac", 0.0)),
        shade_dash_ad_range=shade_rng,
        kill_explosion_ad_range=grasp_rng,
        requires_frenzy_charges=requires_frenzy_charges,
        consumes_frenzy_charges=consumes_frenzy_charges,
        cannot_gain_frenzy_during_use=cannot_gain_frenzy_during_use,
        strikes_per_frenzy_charge=strikes_per_frenzy_charge,
        charge_more_as=charge_more_as,
        keep_charge_chance_per_q=keep_charge_chance_per_q,
        additional_attack_time_s=additional_attack_time_s,
        base_deals_no_damage=base_deals_no_damage,
        more_as_mult=more_as_mult,
        dw_damage_mult=dw_damage_mult,
        is_curse=("appliescurse" in st_lower or ("curse" in st_lower and "meta" not in st_lower)),
        curse_armour_reduction_lv20=float(flags.get("curse_armour_reduction_lv20", 0.0)),
        curse_ele_res_delta_lv20=float(flags.get("curse_ele_res_delta_lv20", 0.0)),
        curse_chaos_res_delta_lv20=float(flags.get("curse_chaos_res_delta_lv20", 0.0)),
        grants_critical_weakness_stacks=int(flags.get("grants_critical_weakness_stacks", 0)),
        is_eclipse_ambush_buff=bool(flags.get("is_eclipse_ambush_buff", False)),
        is_parry_engage=bool(flags.get("is_parry_engage", False)),
        is_minion=("minion" in st_lower or "commandableminion" in st_lower),
        is_command=("command" in st_lower or "commandskill" in st_lower),
        is_storm=("storm" in st_lower),
        is_crossbow=("crossbowskill" in st_lower or "crossbowammoskill" in st_lower or "Crossbows" in weapon_reqs),
        is_dot_skill=("damageovertime" in st_lower or "degenonlyspelldamage" in st_lower),
        base_dot_dps_lv20=float(flags.get("base_dot_dps_lv20", 0.0)),
        must_be_both_weapon_sets=bool(flags.get("must_be_both_weapon_sets", False)),
        spirit_sim_modeled=bool(flags.get("spirit_sim_modeled", True)),
        clear_delivery=str(flags.get("clear_delivery", "aoe")),  # type: ignore[arg-type]
        slice_delay_ms=float(flags.get("slice_delay_ms", 0.0)),
        chain_splash_mult=float(flags.get("chain_splash_mult", 1.0)),
        mechanics=mechanics,
    )


# Skills whose parent gem has `base_deals_no_damage=True` (and no direct `hit`/`attack` type) yet spawns
# a verified damaging Attack/Hit subskill (PoE2 1.0+ `data/poe2db_1.0/`).
SKILLS_WITH_DAMAGING_HIT_SUBSKILL: frozenset[str] = frozenset(
    {
        "Slicing Winds",
        "Intimidate",
        "Shock and Awe",
        "Wind Dancer",
    }
)


def dead_support_reason_for_host(skill_name: str, support_name: str) -> tuple[str, str] | None:
    """Return ``(audit_code, message)`` when ``support_name`` is a dead Armour-Break/damage support on ``skill_name``."""
    try:
        hm = gm.get_gem_meta(skill_name)
        sp = load_skill_spec(skill_name)
    except (KeyError, ValueError):
        return None
    sn_low = support_name.strip().lower()
    st_low = hm.lower_skill_types
    has_sub_hit = skill_name in SKILLS_WITH_DAMAGING_HIT_SUBSKILL
    can_hit = bool(
        sp.is_attack or ("hit" in st_low) or ("damage" in st_low and not sp.base_deals_no_damage) or has_sub_hit
    )
    can_dmg = bool(can_hit or ("damageovertime" in st_low and not sp.base_deals_no_damage))
    host_direct_dmg = bool(sp.is_attack or (st_low & {"hit", "damage", "damageovertime"}))
    if not can_hit and sn_low in (
        "uruk's smelting",
        "armour break",
        "armour break i",
        "armour break ii",
        "armour break iii",
    ):
        return ("DEAD_ARMOUR_BREAK_SUPPORT", f"{skill_name} links {support_name!r} to a non-hitting skill")
    if (not host_direct_dmg) and sn_low == "considered casting":
        return (
            "DEAD_DAMAGE_SUPPORT_ON_NON_DAMAGING_HOST",
            f"{skill_name} links {support_name!r} to non-damaging buff skill {skill_name}",
        )
    if (not can_dmg) and sn_low in (
        "hourglass",
        "deliberation",
        "concentrated area",
        "brutality",
        "brutality i",
        "brutality ii",
        "brutality iii",
        "pure brutality",
    ):
        return (
            "DEAD_DAMAGE_SUPPORT_ON_NON_DAMAGING_HOST",
            f"{skill_name} links {support_name!r} to non-damaging buff skill {skill_name}",
        )
    return None


_MELEE_WEAPON_CLASSES: frozenset[str] = frozenset(
    {
        "Daggers",
        "Claws",
        "One Hand Swords",
        "Two Hand Swords",
        "One Hand Axes",
        "Two Hand Axes",
        "One Hand Maces",
        "Two Hand Maces",
        "Quarterstaves",
        "Spears",
        "Flails",
    }
)
_MARTIAL_WEAPON_CLASSES: frozenset[str] = _MELEE_WEAPON_CLASSES | frozenset({"Bows", "Crossbows"})


def weapon_reqs_compatible(
    reqs: tuple[str, ...],
    allowed: Sequence[str],
    *,
    is_dual_wield: bool | None = None,
    dual_wield_classes: Sequence[str] = (),
) -> bool:
    """Return True if ``reqs`` from a ``SkillSpec`` can be used with any weapon class in ``allowed``.

    ``dual_wield_classes`` (e.g. Cyclone's ``("One Hand Swords",)``) are only usable when dual wielding; a
    two-handed alternative in ``reqs`` remains legal regardless. ``is_dual_wield`` defaults to True for the
    pure weapon-class compatibility check unless explicitly False.
    """
    if not reqs:
        return True
    allowed_set = set(allowed)
    if is_dual_wield is False and dual_wield_classes:
        allowed_set -= set(dual_wield_classes)
    for req in reqs:
        if req == "Any Martial Weapon" and (allowed_set & _MARTIAL_WEAPON_CLASSES):
            return True
        if req == "Any Melee Martial Weapon" and (allowed_set & _MELEE_WEAPON_CLASSES):
            return True
        if req in allowed_set:
            return True
    return False


def skill_weapon_requirements_ok(
    skill: SkillSpec,
    allowed: Sequence[str],
    *,
    is_dual_wield: bool = True,
    weapon_class: str | None = None,
) -> bool:
    """Evaluate a skill's exact weapon requirements, including OR/dual-wield semantics (e.g. Cyclone)."""
    dw_classes: tuple[str, ...] = ()
    if bool(skill.special_flags.get("dual_wield_or_two_hand")) or bool(skill.special_flags.get("or_requirements")):
        dw_classes = tuple(skill.special_flags.get("dual_wield_required_for_classes") or ())
        if not dw_classes and "One Hand Swords" in skill.weapon_classes_required:
            dw_classes = ("One Hand Swords",)
    if bool(skill.special_flags.get("requires_dual_wield")) and not is_dual_wield:
        return False
    if weapon_class is not None:
        return weapon_reqs_compatible(
            skill.weapon_classes_required,
            (weapon_class,),
            is_dual_wield=is_dual_wield,
            dual_wield_classes=dw_classes,
        )
    return weapon_reqs_compatible(
        skill.weapon_classes_required,
        allowed,
        is_dual_wield=is_dual_wield,
        dual_wield_classes=dw_classes,
    )


def legal_skills_for_spec(
    spec: BuildSpec,
    stage: StageSpec,
    *,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> list[SkillSpec]:
    """Return ALL Priority-1 legal skills matching ``spec.allowed_weapon_classes`` and ``stage.char_lv``."""
    meta_map = gm.load_all_gem_meta(poe2db_dir=poe2db_dir)
    out: list[SkillSpec] = []
    allowed_ascs = set(spec.allowed_ascendancies)
    for g in meta_map.values():
        if g.is_support:
            continue
        owner_asc = _ascendancy_skill_owners().get(g.name)
        if owner_asc is not None and owner_asc not in allowed_ascs:
            continue
        sk = load_skill_spec(g.name, poe2db_dir=poe2db_dir)
        if sk.req_lv_min > stage.char_lv:
            continue
        if not weapon_reqs_compatible(sk.weapon_classes_required, spec.allowed_weapon_classes):
            continue
        out.append(sk)
    out.sort(key=lambda s: (s.req_lv_min, s.name))
    return out


# ===========================================================================
# 2. Priority-1 Support Effect Catalog (Exact Tiers & Strict Unknown Rejection)
# ===========================================================================


@dataclass(frozen=True)
class SupportEffect:
    """Single Priority-1 verified effect record for a PoE2 1.0+ Support Gem."""

    name: str
    tier: int | None = None
    is_lineage: bool = False
    cost_mult: float = 1.0
    spirit_add: float = 0.0
    more_damage: float = 1.0
    more_phys: float = 1.0
    more_melee_phys: float = 1.0
    more_ele_attack: float = 1.0
    more_area: float = 1.0
    more_max_phys: float = 1.0
    less_ele: float = 1.0
    less_cold: float = 1.0
    less_fire: float = 1.0
    less_light: float = 1.0
    gain_extra_phys: float = 0.0
    gain_extra_cold: float = 0.0
    gain_extra_fire: float = 0.0
    gain_extra_light: float = 0.0
    gain_extra_chaos: float = 0.0
    embitter_all_extra_to_cold: bool = False
    inc_as: float = 0.0
    more_as: float = 1.0
    inc_aoe: float = 0.0
    more_aoe: float = 1.0
    more_cost: float = 1.0
    inc_crit_dmg: float = 0.0
    more_crit_chance: float = 1.0
    close_combat_max_more: float = 0.0
    burgeon_per_s: float = 0.0
    burgeon_cap: float = 0.0
    momentum_more: float = 1.0
    execute_low_life_more: float = 1.0
    execute_self_low_life_more: float = 1.0
    rageforged_rage_cost: float = 0.0
    rageforged_more: float = 1.0
    rageforged_free_chance: float = 0.0
    ancestral_call_cd_s: float = 0.0
    solo_boss_mult: float = 1.0
    clear_aoe_bonus: float = 0.0
    requires_glory: float = 0.0
    meginord_more: float = 1.0
    banner_glory_mult: float = 1.0
    ice_bite_extra_cold: float = 0.0
    biting_frost_consume_more: float = 1.0
    cannot_freeze: bool = False
    inc_cdr: float = 0.0
    more_duration: float = 1.0
    less_ms_penalty: float = 0.0
    can_pin: bool = False
    always_maim: bool = False
    open_wound_phys_taken_inc: float = 0.0
    impales_on_hit: int = 0
    cannot_extract_impale: bool = False
    impaling_blade_tier: int = 0
    impaling_blade_cd_s: float = 0.0
    impaling_blade_impales: int = 0
    combo_cost: int = 0
    combo_finisher_more: float = 1.0
    requires_limit_skill: bool = False
    converts_mana_to_life_cost: bool = False
    atalui_extra_phys_per_20_life: float = 0.0
    atalui_max_extra_phys: float = 0.0
    stomping_ground_travel_only: bool = False
    rage_on_melee_hit: int = 0
    rage_below_max_inc_as: float = 0.0
    crescendo_double_final: bool = False
    crescendo_non_final_inc_as: float = 0.0
    invert_ele_res_if_empowered: bool = False
    extra_limit: int = 0
    remnant_extra_chance: float = 0.0
    remnant_pickup_inc: float = 0.0
    remnant_effect_inc: float = 0.0
    persistent_spirit_effects: Mapping[str, float] = field(default_factory=dict)
    # Priority-1 `Raging_Cry.txt` / `Meginords_Pride.txt` (appended optional fields).
    rage_per_5_power: float = 0.0
    glory_pct_monster_power: float = 0.0
    rage_per_power: float = 0.0
    sundered_armour: bool = False
    self_curse_on_use: bool = False
    limit_mult: float = 1.0
    # PoE2 1.0+ Lineage Support Gem optional fields (appended to preserve positional compatibility).
    min_tier: str = "campaign"
    limit_global: bool = False
    req_lv: int = 1
    gem_lv_bonus: int = 0
    quality_bonus: int = 0
    reservation_mult: float = 1.0
    spirit_cost_flat: int = 0
    more_dmg_vs_isolated: float = 1.0
    more_armour_break: float = 1.0
    lineage_mechanic: str = ""
    gem_family: tuple[str, ...] = ()
    extra_fields: Mapping[str, Any] = field(default_factory=dict)
    extra_projectiles: int = 0
    more_proj_speed: float = 1.0
    more_chains: float = 1.0
    more_skill_speed: float = 1.0
    mana_leech_from_elemental: bool = False
    # v16b: optional Lineage mechanic parameters & Lv1-20 tables (defaults preserve compatibility).
    mechanic_params: Mapping[str, Any] = field(default_factory=dict)
    lv_table: Mapping[int, Any] = field(default_factory=dict)
    # v20e: Frenzy Charge / Mark / Freeze / Pure Brutality / Empowered / Vampiric / Shade Explosion traits.
    keep_charge_chance: float = 0.0
    double_charge_benefit_chance: float = 0.0
    extra_charge_chance: float = 0.0
    mark_extra_activations: int = 0
    more_freeze_buildup: float = 1.0
    no_ele_dmg: bool = False
    no_chaos_dmg: bool = False
    is_empowered_source: bool = False
    self_cb_life_pct_on_hit: float = 0.0
    phys_life_leech_pct: float = 0.0
    shade_explosion_on_death: bool = False
    # v20i: Surrounded support traits (`Defy I` / `Defy II`, PoB2 `sup_str.lua:2738-2790`).
    lucky_hits_while_surrounded: bool = False
    usable_without_mana_while_surrounded: bool = False
    # Wave 21 Batch 1: regular support mechanical traits (appended defaults; `more_crit_chance` already exists above).
    more_vs_bleeding: float = 0.0
    more_bleed_magnitude: float = 0.0
    armour_break_pct: float = 0.0
    consume_frenzy_more_speed: float = 0.0
    dismember_chunk_ad_pct: float = 0.0
    less_crit_dmg: float = 0.0
    more_ele_no_ailments: float = 0.0
    combo_builder_more_per_combo: float = 0.0
    aftershock_chance: float = 0.0
    perfect_timing_more_dmg: float = 0.0
    ancestral_boost_cd_s: float = 0.0
    ancestral_boost_more_dmg: float = 0.0
    # PoE2 1.0.1 complete support catalog fields (appended defaults for backwards compatibility).
    cooldown_s: float = 0.0
    more_hit_dmg: float = 1.0
    more_spell_dmg: float = 1.0
    more_proj_dmg: float = 1.0
    more_dot_dmg: float = 1.0
    more_ailment_mag: float = 1.0
    more_poison_mag: float = 1.0
    more_ignite_mag: float = 1.0
    more_shock_mag: float = 1.0
    inc_shock_mag: float = 0.0
    more_minion_dmg: float = 1.0
    more_minion_life: float = 1.0
    more_totem_dmg: float = 1.0
    inc_dmg: float = 0.0
    inc_crit_chance: float = 0.0
    inc_cast_speed: float = 0.0
    more_cast_speed: float = 1.0
    more_attack_speed: float = 1.0
    inc_duration: float = 0.0
    inc_proj_speed: float = 0.0
    inc_curse_effect: float = 0.0
    pen_ele_res: float = 0.0
    cannot_ignite: bool = False
    cannot_shock: bool = False
    cannot_bleed: bool = False
    cannot_poison: bool = False
    cannot_crit: bool = False
    phys_mana_leech_pct: float = 0.0
    extra_chains: int = 0
    more_cdr: float = 1.0
    obtainable_in_101: bool = True
    sim_modeled: bool = True


def _fold_diacritics(text: str) -> str:
    """Fold Unicode diacritics to plain ASCII (e.g. ``Mórrigan's`` -> ``Morrigan's``)."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _lineage_mechanic_slug(name: str) -> str:
    """Return a clean snake_case mechanic identifier for a Lineage support name."""
    folded = _fold_diacritics(name).lower().replace("'", "").replace("-", "_")
    return re.sub(r"[^a-z0-9]+", "_", folded).strip("_")


_MODELED_LINEAGE_SUPPORTS: frozenset[str] = frozenset(
    {
        "Dialla's Desire",
        "Atalui's Bloodletting",
        "Rigwald's Ferocity",
        "Garukhan's Resolve",
        "Vorana's Siege",
        "Rakiata's Flow",
        "Daresso's Passion",
        "Uhtred's Augury",
        "Uhtred's Omen",
        "Uhtred's Exodus",
        "Meginord's Pride",
        "Mórrigan's Insight",
        "Uruk's Smelting",
        "Medved's Felling",
        "Zerphi's Infamy",
        "Esh's Radiance",
        "Tul's Stillness",
        "Xoph's Pyre",
        "Uul-Netol's Embrace",
        "Bhatair's Vengeance",
        "Her Declaration",
        "Atziri's Communion",
        "Atziri's Impatience",
        "Prototype Seventeen",
        "Hyrri's Draw",
        "Dominus' Grasp",
        "Oisín's Oath",
        # v16b: 3 newly modeled generic Lineage supports
        "Seraph's Heart",
        "Tacati's Ire",
        "Vilenta's Propulsion",
        # v16b: 19 newly modeled bespoke Lineage supports
        "Ailith's Chimes",
        "Arakaali's Lust",
        "Arbiter's Ignition",
        "Atziri's Allure",
        "Darktongue's Reproach",
        "Esh's Prowess",
        "Innocence's Ambition",
        "Khatal's Rejuvenation",
        "Ngamahu's Fire",
        "Paquate's Pact",
        "Sevira's Devotion",
        "Sevira's Malice",
        "Styrn's Ferocity",
        "Styrn's Mountain",
        "Uhtred's Constellation",
        "Uhtred's Rite",
        "Vruun's Inevitability",
        "Zarokh's Refrain",
        "Zarokh's Revolt",
        # v20e: Vampirically Boosted Strike lineage support
        "Silas' Hunger",
        # PR 2 (PoE2 1.0.1): remaining 38 obtainable Lineage supports (88 total modeled; 2 unobtainable excluded)
        "Ahn's Citadel",
        "Amanamu's Tithe",
        "Arbiter's Reach",
        "Arjun's Medal",
        "Breachlord's Amalgam",
        "Breachlord's Rift",
        "Cirel's Cultivation",
        "Doedre's Undoing",
        "Einhar's Beastrite",
        "Eonyr's Thunder",
        "Greatwolf's Bane",
        "Guatelitzi's Ablation",
        "Hayoxi's Fulmination",
        "Helbrym's Hide",
        "Ixchel's Torment",
        "Kalisa's Crescendo",
        "Kaom's Madness",
        "Kulemak's Dominion",
        "Kurgal's Leash",
        "Lundara's Gale",
        "Morgana's Tempest",
        "Olroth's Conviction",
        "Olroth's Hubris",
        "Ratha's Assault",
        "Romira's Requital",
        "Sin's Lament",
        "Sione's Temper",
        "Solerai's Spite",
        "Tangmazu's Thurible",
        "Tasalio's Rhythm",
        "Tawhoa's Tending",
        "Tecrod's Revenge",
        "Trickster's Shard",
        "Tul's Avalanche",
        "Varashta's Blessing",
        "Viridi's Lead",
        "Vruun's Aftermath",
        "Xibaqua's Rending",
    }
)
_MODELED_LINEAGE_SUPPORTS_FOLDED: frozenset[str] = frozenset(
    _fold_diacritics(n).lower() for n in _MODELED_LINEAGE_SUPPORTS
)
_LINEAGE_GEM_FAMILY_DEFAULTS: dict[str, tuple[str, ...]] = {
    "esh's radiance": ("BreachLineage",),
    "tul's stillness": ("BreachLineage",),
    "xoph's pyre": ("BreachLineage",),
    "uul-netol's embrace": ("BreachLineage",),
    "medved's felling": ("Rage",),
}
_EXCLUDED_LINEAGE_SUPPORTS: frozenset[str] = frozenset({"Brutus' Brain", "Catha's Brilliance"})
# Lineage supports whose primary combat/entity mechanics (walls, totems, offerings, corpses, companions,
# kill-steals, block-seals) have no `unified.sim` consumer yet; honestly marked `sim_modeled=False`.
_UNMODELED_LINEAGE_MECHANICS: frozenset[str] = frozenset(
    {
        "ahns_citadel",
        "amanamus_tithe",
        "arbiters_reach",
        "arjuns_medal",
        "cirels_cultivation",
        "doedres_undoing",
        "helbryms_hide",
        "kalisas_crescendo",
        "kulemaks_dominion",
        "kurgals_leash",
        "romiras_requital",
        "tawhoas_tending",
        "tecrods_revenge",
        "tricksters_shard",
        "tuls_avalanche",
        "viridis_lead",
        "vruuns_aftermath",
        "xibaquas_rending",
    }
)


def _load_lineage_support_entries(raw: dict[str, SupportEffect]) -> None:
    """Load strictly the 88 modeled obtainable PoE2 1.0+ Lineage supports from ``data/poe2db_1.0/lineage_supports_1.0.json``."""
    path = _P.POE2DB_DIR / "lineage_supports_1.0.json"
    if not path.exists():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("lineage_supports", {})
    if not isinstance(entries, Mapping):
        return
    for name, entry in entries.items():
        if not isinstance(entry, Mapping):
            continue
        folded_name = _fold_diacritics(name).lower()
        if name in _EXCLUDED_LINEAGE_SUPPORTS or folded_name not in _MODELED_LINEAGE_SUPPORTS_FOLDED:
            continue
        if entry.get("obtainable_in_1_0") is not True:
            continue
        cls = entry.get("classification")
        if cls not in ("generic_support_effect", "bespoke_sim_mechanic", "bespoke_primitive"):
            continue
        flds = entry.get("support_def_fields") if isinstance(entry.get("support_def_fields"), Mapping) else {}
        gen_eff = entry.get("generic_effects") if isinstance(entry.get("generic_effects"), Mapping) else {}
        mech_params_raw = entry.get("mechanic_params") if isinstance(entry.get("mechanic_params"), Mapping) else {}
        mech_params = dict(mech_params_raw)
        raw_lt = entry.get("lv_table") or entry.get("level_table_1_20") or mech_params_raw.get("level_table_1_20")
        lv_table: dict[int, Any] = {}
        if isinstance(raw_lt, Mapping):
            for lk, lv_v in raw_lt.items():
                try:
                    lv_table[int(lk)] = dict(lv_v) if isinstance(lv_v, Mapping) else lv_v
                except (TypeError, ValueError):
                    continue
        compat = entry.get("compatibility_rules") if isinstance(entry.get("compatibility_rules"), Mapping) else {}
        gf_raw = compat.get("gem_family") or ()
        gem_fam = tuple(str(x) for x in gf_raw if x) if isinstance(gf_raw, (list, tuple)) else ()
        if not gem_fam and folded_name in _LINEAGE_GEM_FAMILY_DEFAULTS:
            gem_fam = _LINEAGE_GEM_FAMILY_DEFAULTS[folded_name]
        req_lv = int(entry.get("req_lv", 65) or 65)
        min_tier = str(entry.get("min_tier", "late") or "late")
        cost_mult = float(flds.get("cost_mult", entry.get("cost_mult", 1.0)) or 1.0)
        res_raw = flds.get("reservation_mult", entry.get("reservation_mult"))
        res_mult = float(res_raw) if res_raw is not None else 1.0
        sp_flat = int(flds.get("spirit_cost_flat", entry.get("spirit_cost_flat", 0)) or 0)
        sp_add = float(flds.get("spirit_add", sp_flat) or 0.0)
        gem_lv_bonus = int(flds.get("gem_lv_bonus", flds.get("extra_skill_level", 0)) or 0)
        qual_bonus = int(flds.get("gem_quality_bonus", 0) or 0)
        inc_cdr = float(flds.get("inc_cdr", 0.0) or 0.0)
        more_iso = float(flds.get("isolated_hit_more_damage", 1.0) or 1.0)
        more_ab = float(flds.get("more_armour_break", 1.0) or 1.0)
        extra_proj = int(flds.get("extra_projectiles", 0) or 0)
        more_proj_spd = float(flds.get("more_proj_speed", 1.0) or 1.0)
        more_ch = float(flds.get("more_chains", 1.0) or 1.0)
        more_sk_spd = float(flds.get("more_skill_speed", 1.0) or 1.0)
        ele_mana_leech = bool(flds.get("mana_leech_from_elemental", False))
        f_more_phys = float(flds.get("more_phys", 1.0) or 1.0)
        f_keep_fc = float(flds.get("keep_charge_chance", 0.0) or 0.0)
        f_double_fc = float(flds.get("double_charge_benefit_chance", 0.0) or 0.0)
        f_extra_fc = float(flds.get("extra_charge_chance", 0.0) or 0.0)
        f_mark_acts = int(flds.get("mark_extra_activations", 0) or 0)
        f_more_frz = float(flds.get("more_freeze_buildup", 1.0) or 1.0)
        f_no_ele = bool(flds.get("no_ele_dmg", False))
        f_no_chaos = bool(flds.get("no_chaos_dmg", False))
        f_emp_src = bool(flds.get("is_empowered_source", False))
        f_cb_pct = float(flds.get("self_cb_life_pct_on_hit", 0.0) or 0.0)
        f_phys_leech = float(flds.get("phys_life_leech_pct", 0.0) or 0.0)
        f_shade_exp = bool(flds.get("shade_explosion_on_death", False))
        # Only populate `SupportEffect.cooldown_s` from the support's own granted cooldown (`flds`),
        # NEVER from `mech_params["cooldown_s"]` (which may belong to triggered sub-skills like Blood Nova!).
        f_cooldown_s = float(flds.get("cooldown_s", 0.0) or 0.0)
        f_more_aoe = float(flds.get("more_aoe", 1.0) or 1.0)
        f_extra_limit = int(flds.get("extra_limit", 0) or 0)
        f_more_hit_dmg = float(flds.get("more_hit_dmg", 1.0) or 1.0)
        f_more_minion_dmg = float(flds.get("more_minion_dmg", 1.0) or 1.0)
        f_more_minion_life = float(flds.get("more_minion_life", 1.0) or 1.0)
        f_cannot_ignite = bool(flds.get("cannot_ignite", False))
        f_cannot_shock = bool(flds.get("cannot_shock", False))
        slug = str(entry.get("lineage_mechanic") or "") or _lineage_mechanic_slug(name)
        gen_extra = gen_eff.get("extra_fields") if isinstance(gen_eff.get("extra_fields"), Mapping) else {}
        merged_extra = {**gen_extra, **gen_eff, **flds}
        merged_extra.pop("extra_fields", None)
        pse_raw = flds.get("persistent_spirit_effects") or gen_eff.get("persistent_spirit_effects")
        pse_map = dict(pse_raw) if isinstance(pse_raw, Mapping) else {}

        if name in raw:
            existing = raw[name]
            raw[name] = replace(
                existing,
                is_lineage=True,
                min_tier=min_tier,
                limit_global=True,
                req_lv=req_lv,
                cost_mult=cost_mult if existing.cost_mult == 1.0 else existing.cost_mult,
                reservation_mult=res_mult if res_mult != 1.0 else existing.reservation_mult,
                spirit_cost_flat=sp_flat if sp_flat != 0 else existing.spirit_cost_flat,
                spirit_add=sp_add if existing.spirit_add == 0.0 else existing.spirit_add,
                gem_lv_bonus=gem_lv_bonus or existing.gem_lv_bonus,
                quality_bonus=qual_bonus or existing.quality_bonus,
                inc_cdr=inc_cdr or existing.inc_cdr,
                more_dmg_vs_isolated=more_iso
                if existing.more_dmg_vs_isolated == 1.0
                else existing.more_dmg_vs_isolated,
                more_armour_break=more_ab if existing.more_armour_break == 1.0 else existing.more_armour_break,
                lineage_mechanic=existing.lineage_mechanic or slug,
                gem_family=gem_fam or existing.gem_family,
                extra_fields=merged_extra,
                extra_projectiles=extra_proj or existing.extra_projectiles,
                more_proj_speed=more_proj_spd if existing.more_proj_speed == 1.0 else existing.more_proj_speed,
                more_chains=more_ch if existing.more_chains == 1.0 else existing.more_chains,
                more_skill_speed=more_sk_spd if existing.more_skill_speed == 1.0 else existing.more_skill_speed,
                mana_leech_from_elemental=ele_mana_leech or existing.mana_leech_from_elemental,
                mechanic_params=mech_params or existing.mechanic_params,
                lv_table=lv_table or existing.lv_table,
                more_phys=f_more_phys if existing.more_phys == 1.0 else existing.more_phys,
                keep_charge_chance=f_keep_fc or existing.keep_charge_chance,
                double_charge_benefit_chance=f_double_fc or existing.double_charge_benefit_chance,
                extra_charge_chance=f_extra_fc or existing.extra_charge_chance,
                mark_extra_activations=f_mark_acts or existing.mark_extra_activations,
                more_freeze_buildup=f_more_frz if existing.more_freeze_buildup == 1.0 else existing.more_freeze_buildup,
                no_ele_dmg=f_no_ele or existing.no_ele_dmg,
                no_chaos_dmg=f_no_chaos or existing.no_chaos_dmg,
                is_empowered_source=f_emp_src or existing.is_empowered_source,
                self_cb_life_pct_on_hit=f_cb_pct or existing.self_cb_life_pct_on_hit,
                phys_life_leech_pct=f_phys_leech or existing.phys_life_leech_pct,
                shade_explosion_on_death=f_shade_exp or existing.shade_explosion_on_death,
                cooldown_s=f_cooldown_s or existing.cooldown_s,
                more_aoe=f_more_aoe if existing.more_aoe == 1.0 else existing.more_aoe,
                more_hit_dmg=f_more_hit_dmg if existing.more_hit_dmg == 1.0 else existing.more_hit_dmg,
                extra_limit=f_extra_limit or existing.extra_limit,
                more_minion_dmg=f_more_minion_dmg if existing.more_minion_dmg == 1.0 else existing.more_minion_dmg,
                more_minion_life=f_more_minion_life if existing.more_minion_life == 1.0 else existing.more_minion_life,
                cannot_ignite=f_cannot_ignite or existing.cannot_ignite,
                cannot_shock=f_cannot_shock or existing.cannot_shock,
                sim_modeled=(slug not in _UNMODELED_LINEAGE_MECHANICS),
            )
        else:
            raw[name] = SupportEffect(
                name=name,
                tier=None,
                is_lineage=True,
                cost_mult=cost_mult,
                spirit_add=sp_add,
                more_damage=float(flds.get("more_damage", 1.0) or 1.0),
                more_hit_dmg=f_more_hit_dmg,
                more_phys=f_more_phys,
                inc_aoe=float(flds.get("inc_aoe", 0.0) or 0.0),
                more_aoe=f_more_aoe,
                requires_glory=float(flds.get("requires_glory", 0.0) or 0.0),
                meginord_more=float(flds.get("meginord_more", 1.0) or 1.0),
                banner_glory_mult=float(flds.get("banner_glory_mult", 1.0) or 1.0),
                biting_frost_consume_more=float(flds.get("biting_frost_consume_more", 1.0) or 1.0),
                cannot_freeze=bool(flds.get("cannot_freeze", False)),
                inc_cdr=inc_cdr,
                combo_cost=int(flds.get("combo_cost", 0) or 0),
                converts_mana_to_life_cost=bool(flds.get("converts_mana_to_life_cost", False)),
                atalui_extra_phys_per_20_life=float(flds.get("atalui_extra_phys_per_20_life", 0.0) or 0.0),
                atalui_max_extra_phys=float(flds.get("atalui_max_extra_phys", 0.0) or 0.0),
                invert_ele_res_if_empowered=bool(flds.get("invert_ele_res_if_empowered", False)),
                extra_limit=f_extra_limit,
                persistent_spirit_effects=pse_map,
                glory_pct_monster_power=float(flds.get("glory_pct_monster_power", 0.0) or 0.0),
                sundered_armour=bool(flds.get("sundered_armour", False)),
                min_tier=min_tier,
                limit_global=True,
                req_lv=req_lv,
                gem_lv_bonus=gem_lv_bonus,
                quality_bonus=qual_bonus,
                reservation_mult=res_mult,
                spirit_cost_flat=sp_flat,
                more_dmg_vs_isolated=more_iso,
                more_armour_break=more_ab,
                lineage_mechanic=slug,
                gem_family=gem_fam,
                extra_fields=merged_extra,
                extra_projectiles=extra_proj,
                more_proj_speed=more_proj_spd,
                more_chains=more_ch,
                more_skill_speed=more_sk_spd,
                mana_leech_from_elemental=ele_mana_leech,
                mechanic_params=mech_params,
                lv_table=lv_table,
                keep_charge_chance=f_keep_fc,
                double_charge_benefit_chance=f_double_fc,
                extra_charge_chance=f_extra_fc,
                mark_extra_activations=f_mark_acts,
                more_freeze_buildup=f_more_frz,
                no_ele_dmg=f_no_ele,
                no_chaos_dmg=f_no_chaos,
                is_empowered_source=f_emp_src,
                self_cb_life_pct_on_hit=f_cb_pct,
                phys_life_leech_pct=f_phys_leech,
                shade_explosion_on_death=f_shade_exp,
                cooldown_s=f_cooldown_s,
                more_minion_dmg=f_more_minion_dmg,
                more_minion_life=f_more_minion_life,
                cannot_ignite=f_cannot_ignite,
                cannot_shock=f_cannot_shock,
                sim_modeled=(slug not in _UNMODELED_LINEAGE_MECHANICS),
            )


def _gem_tier_from_meta(name: str, fallback: int | None) -> int | None:
    try:
        gm_entry = gm.get_gem_meta(name)
        return gm_entry.tier if gm_entry.tier is not None else fallback
    except KeyError:
        return fallback


@functools.lru_cache(maxsize=1)
def _support_catalog() -> dict[str, SupportEffect]:
    # Every value below is verified directly against `data/poe2db_1.0/*.txt` and `core.mechanics`.
    raw: dict[str, SupportEffect] = {
        "Embitter": SupportEffect("Embitter", tier=_gem_tier_from_meta("Embitter", 2), embitter_all_extra_to_cold=True),
        "Brutality I": SupportEffect(
            "Brutality I",
            tier=_gem_tier_from_meta("Brutality I", 1),
            cost_mult=1.20,
            gain_extra_phys=0.25,
            less_ele=0.50,
        ),
        "Brutality II": SupportEffect(
            "Brutality II",
            tier=_gem_tier_from_meta("Brutality II", 2),
            cost_mult=1.20,
            gain_extra_phys=0.30,
            less_ele=0.50,
        ),
        "Cold Attunement": SupportEffect(
            "Cold Attunement",
            tier=_gem_tier_from_meta("Cold Attunement", 1),
            gain_extra_cold=0.25,
            less_fire=0.50,
            less_light=0.50,
        ),
        "Fire Attunement": SupportEffect(
            "Fire Attunement",
            tier=_gem_tier_from_meta("Fire Attunement", 1),
            gain_extra_fire=0.25,
            less_cold=0.50,
            less_light=0.50,
        ),
        "Lightning Attunement": SupportEffect(
            "Lightning Attunement",
            tier=_gem_tier_from_meta("Lightning Attunement", 1),
            gain_extra_light=0.25,
            less_cold=0.50,
            less_fire=0.50,
        ),
        "Elemental Armament I": SupportEffect(
            "Elemental Armament I",
            tier=_gem_tier_from_meta("Elemental Armament I", 1),
            cost_mult=1.20,
            more_ele_attack=1.20,
        ),
        "Elemental Armament II": SupportEffect(
            "Elemental Armament II",
            tier=_gem_tier_from_meta("Elemental Armament II", 2),
            cost_mult=1.20,
            more_ele_attack=1.25,
        ),
        "Close Combat I": SupportEffect(
            "Close Combat I",
            tier=_gem_tier_from_meta("Close Combat I", 3),
            cost_mult=1.20,
            close_combat_max_more=0.20,
        ),
        "Close Combat II": SupportEffect(
            "Close Combat II",
            tier=_gem_tier_from_meta("Close Combat II", 5),
            cost_mult=1.20,
            close_combat_max_more=0.30,
        ),
        "Burgeon I": SupportEffect(
            "Burgeon I",
            tier=_gem_tier_from_meta("Burgeon I", 1),
            cost_mult=1.20,
            burgeon_per_s=0.10,
            burgeon_cap=0.40,
        ),
        "Burgeon II": SupportEffect(
            "Burgeon II",
            tier=_gem_tier_from_meta("Burgeon II", 4),
            cost_mult=1.20,
            burgeon_per_s=0.20,
            burgeon_cap=0.40,
        ),
        "Momentum": SupportEffect(
            "Momentum", tier=_gem_tier_from_meta("Momentum", 2), cost_mult=1.20, momentum_more=1.40
        ),
        "Execute I": SupportEffect(
            "Execute I", tier=_gem_tier_from_meta("Execute I", 1), cost_mult=1.10, execute_low_life_more=1.40
        ),
        "Execute II": SupportEffect(
            "Execute II", tier=_gem_tier_from_meta("Execute II", 4), cost_mult=1.10, execute_low_life_more=1.50
        ),
        "Execute III": SupportEffect(
            "Execute III",
            tier=_gem_tier_from_meta("Execute III", 5),
            cost_mult=1.10,
            execute_low_life_more=1.30,
            execute_self_low_life_more=1.30,
        ),
        "Rageforged I": SupportEffect(
            "Rageforged I",
            tier=_gem_tier_from_meta("Rageforged I", 4),
            rageforged_rage_cost=10.0,
            rageforged_more=1.35,
            rageforged_free_chance=0.0,
        ),
        "Rageforged II": SupportEffect(
            "Rageforged II",
            tier=_gem_tier_from_meta("Rageforged II", 5),
            rageforged_rage_cost=10.0,
            rageforged_more=1.35,
            rageforged_free_chance=0.30,
        ),
        # Strictly `solo_boss_mult=1.0` on solo boss!
        "Ancestral Call I": SupportEffect(
            "Ancestral Call I",
            tier=_gem_tier_from_meta("Ancestral Call I", 4),
            cost_mult=1.20,
            ancestral_call_cd_s=5.0,
            solo_boss_mult=1.0,
            clear_aoe_bonus=0.25,
        ),
        "Ancestral Call II": SupportEffect(
            "Ancestral Call II",
            tier=_gem_tier_from_meta("Ancestral Call II", 5),
            cost_mult=1.20,
            ancestral_call_cd_s=4.0,
            solo_boss_mult=1.0,
            clear_aoe_bonus=0.35,
        ),
        "Meginord's Pride": SupportEffect(
            "Meginord's Pride",
            tier=None,
            is_lineage=True,
            requires_glory=30.0,
            meginord_more=1.20,
            glory_pct_monster_power=0.50,
            sundered_armour=True,
        ),
        # Raging Cry (`Raging_Cry.txt:80-83`): supported Warcries grant 4 Rage per 5 counted monster Power.
        "Raging Cry": SupportEffect(
            "Raging Cry",
            tier=_gem_tier_from_meta("Raging Cry", 2),
            rage_per_5_power=4.0,
            rage_per_power=0.8,
        ),
        "Daresso's Passion": SupportEffect("Daresso's Passion", tier=None, is_lineage=True, banner_glory_mult=0.50),
        "Ice Bite I": SupportEffect("Ice Bite I", tier=_gem_tier_from_meta("Ice Bite I", 1), ice_bite_extra_cold=0.25),
        "Ice Bite II": SupportEffect(
            "Ice Bite II", tier=_gem_tier_from_meta("Ice Bite II", 3), ice_bite_extra_cold=0.30
        ),
        # Biting Frost II (`Biting_Frost_II.txt`): 40% more damage when consuming Freeze; cannot cause Freeze buildup!
        "Biting Frost II": SupportEffect(
            "Biting Frost II",
            tier=_gem_tier_from_meta("Biting Frost II", 5),
            cost_mult=1.20,
            biting_frost_consume_more=1.40,
            cannot_freeze=True,
        ),
        "Heft": SupportEffect("Heft", tier=_gem_tier_from_meta("Heft", 5), cost_mult=1.20, more_max_phys=1.30),
        "Heavy Swing": SupportEffect(
            "Heavy Swing", tier=_gem_tier_from_meta("Heavy Swing", 4), more_melee_phys=1.35, more_as=0.90
        ),
        "Concentrated Area": SupportEffect(
            "Concentrated Area", tier=_gem_tier_from_meta("Concentrated Area", 1), more_area=1.30, more_aoe=0.50
        ),
        "Magnified Area I": SupportEffect(
            "Magnified Area I", tier=_gem_tier_from_meta("Magnified Area I", 1), cost_mult=1.30, inc_aoe=0.35
        ),
        "Magnified Area II": SupportEffect(
            "Magnified Area II", tier=_gem_tier_from_meta("Magnified Area II", 3), cost_mult=1.30, inc_aoe=0.45
        ),
        "Mobility": SupportEffect("Mobility", tier=_gem_tier_from_meta("Mobility", 3), less_ms_penalty=0.25),
        "Efficiency I": SupportEffect("Efficiency I", tier=_gem_tier_from_meta("Efficiency I", 1), more_cost=0.70),
        "Efficiency II": SupportEffect("Efficiency II", tier=_gem_tier_from_meta("Efficiency II", 4), more_cost=0.60),
        "Rapid Attacks I": SupportEffect(
            "Rapid Attacks I", tier=_gem_tier_from_meta("Rapid Attacks I", 1), inc_as=0.15
        ),
        "Rapid Attacks II": SupportEffect(
            "Rapid Attacks II", tier=_gem_tier_from_meta("Rapid Attacks II", 4), inc_as=0.20
        ),
        "Cooldown Recovery I": SupportEffect(
            "Cooldown Recovery I", tier=_gem_tier_from_meta("Cooldown Recovery I", 3), cost_mult=1.30, inc_cdr=0.30
        ),
        "Cooldown Recovery II": SupportEffect(
            "Cooldown Recovery II", tier=_gem_tier_from_meta("Cooldown Recovery II", 4), cost_mult=1.30, inc_cdr=0.40
        ),
        "Prolonged Duration I": SupportEffect(
            "Prolonged Duration I",
            tier=_gem_tier_from_meta("Prolonged Duration I", 1),
            cost_mult=1.20,
            more_duration=1.30,
        ),
        "Prolonged Duration II": SupportEffect(
            "Prolonged Duration II",
            tier=_gem_tier_from_meta("Prolonged Duration II", 3),
            cost_mult=1.20,
            more_duration=1.35,
        ),
        "Pin": SupportEffect("Pin", tier=_gem_tier_from_meta("Pin", 1), can_pin=True),
        "Maim": SupportEffect("Maim", tier=_gem_tier_from_meta("Maim", 2), always_maim=True),
        "Open Wound": SupportEffect(
            "Open Wound", tier=_gem_tier_from_meta("Open Wound", 1), cost_mult=1.20, open_wound_phys_taken_inc=0.15
        ),
        "Impale": SupportEffect(
            "Impale",
            tier=_gem_tier_from_meta("Impale", 4),
            cost_mult=1.20,
            impales_on_hit=1,
            cannot_extract_impale=True,
        ),
        # Impaling Blade I/II/III (`Impaling_Blade_I/III.txt`): triggered 5.0s CD forward sword hit (0 / 1 / 3 Impales)
        "Impaling Blade I": SupportEffect(
            "Impaling Blade I",
            tier=_gem_tier_from_meta("Impaling Blade I", 1),
            cost_mult=1.10,
            impaling_blade_tier=1,
            impaling_blade_cd_s=5.0,
            impaling_blade_impales=0,
        ),
        "Impaling Blade II": SupportEffect(
            "Impaling Blade II",
            tier=_gem_tier_from_meta("Impaling Blade II", 3),
            cost_mult=1.10,
            impaling_blade_tier=2,
            impaling_blade_cd_s=5.0,
            impaling_blade_impales=1,
        ),
        "Impaling Blade III": SupportEffect(
            "Impaling Blade III",
            tier=_gem_tier_from_meta("Impaling Blade III", 5),
            cost_mult=1.10,
            impaling_blade_tier=3,
            impaling_blade_cd_s=5.0,
            impaling_blade_impales=3,
        ),
        # Combo Finisher II (`Combo_Finisher_II.txt`): +50% more ONLY when consuming 8 Combo!
        "Combo Finisher II": SupportEffect(
            "Combo Finisher II",
            tier=_gem_tier_from_meta("Combo Finisher II", 3),
            combo_cost=8,
            combo_finisher_more=1.50,
        ),
        "Overabundance I": SupportEffect(
            "Overabundance I",
            tier=_gem_tier_from_meta("Overabundance I", 1),
            more_duration=0.50,
            extra_limit=1,
            requires_limit_skill=True,
        ),
        "Overabundance II": SupportEffect(
            "Overabundance II",
            tier=_gem_tier_from_meta("Overabundance II", 4),
            more_duration=0.60,
            extra_limit=1,
            requires_limit_skill=True,
        ),
        "Overabundance III": SupportEffect(
            "Overabundance III",
            tier=_gem_tier_from_meta("Overabundance III", 5),
            extra_limit=0,
            limit_mult=2.0,
            requires_limit_skill=True,
            self_curse_on_use=True,
        ),
        # Priority-1 GGPK Remnant supports (`sup_int.lua:5233-5290,9200-9260`, `sup_str.lua:6481-6500`)
        "Abundant Remnants I": SupportEffect(
            "Abundant Remnants I",
            tier=_gem_tier_from_meta("Abundant Remnants I", 1),
            remnant_extra_chance=0.25,
        ),
        "Abundant Remnants II": SupportEffect(
            "Abundant Remnants II",
            tier=_gem_tier_from_meta("Abundant Remnants II", 3),
            remnant_extra_chance=0.35,
        ),
        "Harmonic Remnants I": SupportEffect(
            "Harmonic Remnants I",
            tier=_gem_tier_from_meta("Harmonic Remnants I", 1),
            remnant_pickup_inc=0.40,
        ),
        "Harmonic Remnants II": SupportEffect(
            "Harmonic Remnants II",
            tier=_gem_tier_from_meta("Harmonic Remnants II", 3),
            remnant_pickup_inc=0.60,
        ),
        "Remnant Potency": SupportEffect(
            "Remnant Potency",
            tier=_gem_tier_from_meta("Remnant Potency", 2),
            remnant_effect_inc=0.25,
        ),
        "Lifetap": SupportEffect("Lifetap", tier=_gem_tier_from_meta("Lifetap", 2), converts_mana_to_life_cost=True),
        # Atalui's Bloodletting (`Ataluis_Bloodletting.txt`): 2% extra Phys per 20 Life cost, up to 40% max!
        "Atalui's Bloodletting": SupportEffect(
            "Atalui's Bloodletting",
            tier=None,
            is_lineage=True,
            converts_mana_to_life_cost=True,
            atalui_extra_phys_per_20_life=0.02,
            atalui_max_extra_phys=0.40,
        ),
        "Stomping Ground": SupportEffect(
            "Stomping Ground", tier=_gem_tier_from_meta("Stomping Ground", 1), stomping_ground_travel_only=True
        ),
        "Supercritical": SupportEffect(
            "Supercritical", tier=_gem_tier_from_meta("Supercritical", 3), inc_crit_dmg=75.0, more_crit_chance=0.80
        ),
        "Rage I": SupportEffect("Rage I", tier=_gem_tier_from_meta("Rage I", 1), rage_on_melee_hit=3),
        "Rage II": SupportEffect("Rage II", tier=_gem_tier_from_meta("Rage II", 4), rage_on_melee_hit=5),
        # Rage III (`Rage_III.txt`): +10% increased Attack Speed ONLY while NOT at maximum Rage!
        "Rage III": SupportEffect(
            "Rage III", tier=_gem_tier_from_meta("Rage III", 5), rage_on_melee_hit=5, rage_below_max_inc_as=0.10
        ),
        "Crescendo I": SupportEffect(
            "Crescendo I", tier=_gem_tier_from_meta("Crescendo I", 1), cost_mult=1.20, crescendo_double_final=True
        ),
        # Crescendo II (`Crescendo_II.txt` 1.0.0): +25% increased AS on non-final strikes ONLY!
        "Crescendo II": SupportEffect(
            "Crescendo II",
            tier=_gem_tier_from_meta("Crescendo II", 4),
            cost_mult=1.20,
            crescendo_double_final=True,
            crescendo_non_final_inc_as=0.25,
        ),
        "Rakiata's Flow": SupportEffect(
            "Rakiata's Flow", tier=None, is_lineage=True, cost_mult=1.20, invert_ele_res_if_empowered=True
        ),
        "Uruk's Smelting": SupportEffect("Uruk's Smelting", tier=None, is_lineage=True, cost_mult=1.0),
        # v20e Priority-1 Frenzy Charge / Mark / Freeze / Pure Brutality / Volatile Shades / Silas' Hunger supports
        "Perpetual Charge": SupportEffect(
            "Perpetual Charge",
            tier=_gem_tier_from_meta("Perpetual Charge", 1),
            cost_mult=1.30,
            keep_charge_chance=0.25,
        ),
        "Heightened Charges": SupportEffect(
            "Heightened Charges",
            tier=_gem_tier_from_meta("Heightened Charges", 2),
            cost_mult=1.15,
            double_charge_benefit_chance=0.25,
        ),
        "Charge Profusion I": SupportEffect(
            "Charge Profusion I",
            tier=_gem_tier_from_meta("Charge Profusion I", 1),
            cost_mult=1.20,
            extra_charge_chance=0.30,
        ),
        "Eternal Mark": SupportEffect(
            "Eternal Mark",
            tier=_gem_tier_from_meta("Eternal Mark", 3),
            cost_mult=1.10,
            mark_extra_activations=1,
        ),
        "Pure Brutality": SupportEffect(
            "Pure Brutality",
            tier=_gem_tier_from_meta("Pure Brutality", 5),
            cost_mult=1.20,
            more_phys=1.30,
            no_ele_dmg=True,
            no_chaos_dmg=True,
        ),
        "Freeze": SupportEffect(
            "Freeze",
            tier=_gem_tier_from_meta("Freeze", 2),
            cost_mult=1.20,
            more_freeze_buildup=1.50,
        ),
        "Volatile Shades": SupportEffect(
            "Volatile Shades",
            tier=_gem_tier_from_meta("Volatile Shades", 1),
            cost_mult=1.20,
            shade_explosion_on_death=True,
        ),
        # Priority-1 GGPK `sup_str.lua:2738-2790` (`Defy I` / `Defy II`, gemFamily={"Defy"}, no manaMultiplier -> cost_mult=1.0).
        "Defy I": SupportEffect(
            "Defy I",
            tier=_gem_tier_from_meta("Defy I", 2),
            cost_mult=1.0,
            req_lv=16,
            gem_family=("Defy",),
            lucky_hits_while_surrounded=True,
        ),
        "Defy II": SupportEffect(
            "Defy II",
            tier=_gem_tier_from_meta("Defy II", 5),
            cost_mult=1.0,
            req_lv=55,
            gem_family=("Defy",),
            lucky_hits_while_surrounded=True,
            usable_without_mana_while_surrounded=True,
        ),
        "Silas' Hunger": SupportEffect(
            "Silas' Hunger",
            tier=None,
            is_lineage=True,
            min_tier="chase",
            limit_global=True,
            req_lv=65,
            cost_mult=1.20,
            more_phys=1.30,
            phys_life_leech_pct=30.0,
            is_empowered_source=True,
            self_cb_life_pct_on_hit=10.0,
            gem_family=("BoostedStrike",),
            lineage_mechanic="silas_hunger",
        ),
        # Wave 21 Batch 1: Priority-1 GGPK regular supports (`sup_{str,dex,int}.lua` + `data/poe2db_1.0/*.txt`).
        "Ferocity": SupportEffect(
            "Ferocity",
            tier=_gem_tier_from_meta("Ferocity", None),
            cost_mult=1.0,
            gem_family=("Ferocity",),
            consume_frenzy_more_speed=0.40,
            extra_fields={"cannot_generate_frenzy_charges": True},
        ),
        "Dismember I": SupportEffect(
            "Dismember I",
            tier=_gem_tier_from_meta("Dismember I", 1),
            cost_mult=1.0,
            gem_family=("Dismember",),
            dismember_chunk_ad_pct=168.0,  # TriggeredSupportDismemberPlayer Lv20 baseMultiplier=1.68
            extra_fields={"flesh_chunks_on_slice_pct": 100.0},
        ),
        "Dismember II": SupportEffect(
            "Dismember II",
            tier=_gem_tier_from_meta("Dismember II", 3),
            cost_mult=1.0,
            gem_family=("Dismember",),
            dismember_chunk_ad_pct=168.0,
            extra_fields={"flesh_chunks_on_slice_pct": 100.0, "flesh_chunks_on_windblade_hit_pct": 10.0},
        ),
        "Fist of War I": SupportEffect(
            "Fist of War I",
            tier=_gem_tier_from_meta("Fist of War I", 1),
            cost_mult=1.50,
            gem_family=("FistOfWar",),
            ancestral_boost_cd_s=6.0,
            ancestral_boost_more_dmg=0.30,  # Ancestral_Boost.txt: 30% more damage
        ),
        "Fist of War II": SupportEffect(
            "Fist of War II",
            tier=_gem_tier_from_meta("Fist of War II", 3),
            cost_mult=1.50,
            gem_family=("FistOfWar",),
            ancestral_boost_cd_s=4.0,
            ancestral_boost_more_dmg=0.30,
        ),
        "Fist of War III": SupportEffect(
            "Fist of War III",
            tier=_gem_tier_from_meta("Fist of War III", 5),
            cost_mult=2.00,
            gem_family=("FistOfWar",),
            ancestral_boost_cd_s=10.0,
            ancestral_boost_more_dmg=0.60,  # sup_str.lua:4136 double_ancestral_boost_effect
        ),
        "Aftershock I": SupportEffect(
            "Aftershock I",
            tier=_gem_tier_from_meta("Aftershock I", 2),
            cost_mult=1.0,
            gem_family=("Aftershock",),
            aftershock_chance=0.25,
        ),
        "Aftershock II": SupportEffect(
            "Aftershock II",
            tier=_gem_tier_from_meta("Aftershock II", 4),
            cost_mult=1.0,
            gem_family=("Aftershock",),
            aftershock_chance=0.35,
        ),
        "Elemental Focus": SupportEffect(
            "Elemental Focus",
            tier=_gem_tier_from_meta("Elemental Focus", 3),
            cost_mult=1.0,
            gem_family=("ElementalFocus",),
            more_ele_no_ailments=0.25,
            cannot_freeze=True,
            cannot_ignite=True,
            cannot_shock=True,
            extra_fields={"cannot_inflict_ele_ailments": True},
        ),
        "Pinpoint Critical": SupportEffect(
            "Pinpoint Critical",
            tier=_gem_tier_from_meta("Pinpoint Critical", None),
            cost_mult=1.0,
            gem_family=("PinpointCritical",),
            more_crit_chance=1.60,  # sup_int.lua:7569 +60% more crit chance
            less_crit_dmg=0.30,  # sup_int.lua:7569 -30% more crit multiplier
        ),
        "Window of Opportunity I": SupportEffect(
            "Window of Opportunity I",
            tier=_gem_tier_from_meta("Window of Opportunity I", 1),
            cost_mult=1.0,
            gem_family=("WindowOfOpportunity",),
            perfect_timing_more_dmg=0.35,
            extra_fields={"perfect_timing_window_pct": -35.0},
        ),
        "Window of Opportunity II": SupportEffect(
            "Window of Opportunity II",
            tier=_gem_tier_from_meta("Window of Opportunity II", 5),
            cost_mult=1.0,
            gem_family=("WindowOfOpportunity",),
            perfect_timing_more_dmg=0.45,
            extra_fields={"perfect_timing_window_pct": -35.0},
        ),
        "Rising Tempest": SupportEffect(
            "Rising Tempest",
            tier=_gem_tier_from_meta("Rising Tempest", 2),
            cost_mult=1.20,
            gem_family=("RisingTempest",),
            extra_fields={"more_ele_per_recent_ele_skill_type": 0.12},
        ),
        "Culmination I": SupportEffect(
            "Culmination I",
            tier=_gem_tier_from_meta("Culmination I", 3),
            cost_mult=1.0,
            gem_family=("Culmination",),
            combo_builder_more_per_combo=0.03,
            extra_fields={"max_combo_stacks": 10},
        ),
        "Culmination II": SupportEffect(
            "Culmination II",
            tier=_gem_tier_from_meta("Culmination II", 5),
            cost_mult=1.0,
            gem_family=("Culmination",),
            combo_builder_more_per_combo=0.04,
            extra_fields={"max_combo_stacks": 10},
        ),
        "Bloodlust": SupportEffect(
            "Bloodlust",
            tier=_gem_tier_from_meta("Bloodlust", None),
            cost_mult=1.0,
            gem_family=("Bloodlust",),
            more_vs_bleeding=0.30,  # Blood_lust.txt / sup_str.lua:1144 (legacy)
            extra_fields={"cannot_inflict_bleeding": True},
        ),
        "Deep Cuts I": SupportEffect(
            "Deep Cuts I",
            tier=_gem_tier_from_meta("Deep Cuts I", 3),
            cost_mult=1.0,
            gem_family=("DeepCuts",),
            more_hit_dmg=0.75,  # sup_str.lua:2661 -25% more Hit dmg (PoB2 CalcOffence.lua:4560-4571, 5552)
            more_bleed_magnitude=0.75,  # sup_str.lua:2661 +75% more Bleed mag
        ),
        "Deep Cuts II": SupportEffect(
            "Deep Cuts II",
            tier=_gem_tier_from_meta("Deep Cuts II", 5),
            cost_mult=1.0,
            gem_family=("DeepCuts",),
            more_hit_dmg=0.70,  # sup_str.lua:2700 -30% more Hit dmg (PoB2 CalcOffence.lua:4560-4571, 5552)
            more_bleed_magnitude=1.00,  # sup_str.lua:2700 +100% more Bleed mag
        ),
        "Armour Break": SupportEffect(
            "Armour Break",
            tier=_gem_tier_from_meta("Armour Break", None),
            cost_mult=1.0,
            gem_family=("BreakEndurance",),
            armour_break_pct=0.0,  # PoE2 1.0 sup_str.lua:199 grants Endurance Charge on full break; no flat % scalar
            extra_fields={"endurance_charge_per_power_on_full_break_pct": 10.0},
        ),
        "Armour Break II": SupportEffect(
            "Armour Break II",
            tier=_gem_tier_from_meta("Armour Break II", None),
            cost_mult=1.0,
            gem_family=("BreakEndurance",),
            armour_break_pct=0.0,  # PoE2 1.0 sup_str.lua:230 & Armour_Break_II.txt: no flat % scalar in datamine
            extra_fields={"endurance_charge_per_power_on_full_break_pct": 10.0},
        ),
        "Armour Break III": SupportEffect(
            "Armour Break III",
            tier=_gem_tier_from_meta("Armour Break III", None),
            cost_mult=1.0,
            gem_family=("BreakEndurance",),
            armour_break_pct=0.0,  # PoE2 1.0 sup_str.lua:260 & Armour_Break_III.txt: no flat % scalar in datamine
            extra_fields={"endurance_charge_per_power_on_full_break_pct": 10.0},
        ),
        "Armour Explosion": SupportEffect(
            "Armour Explosion",
            tier=_gem_tier_from_meta("Armour Explosion", 1),
            cost_mult=1.0,
            gem_family=("ArmourExplosion",),
            extra_fields={
                "triggers_fiery_explosion_on_full_break": True,
                "explosion_ad_lv20_pct": 145.0,
                "phys_to_fire_pct": 100.0,
            },
        ),
        "Behead I": SupportEffect(
            "Behead I",
            tier=_gem_tier_from_meta("Behead I", 2),
            cost_mult=1.0,
            gem_family=("Behead",),
            extra_fields={"steal_rare_mods_count": 1, "steal_rare_mods_duration_s": 30.0},
        ),
        "Behead II": SupportEffect(
            "Behead II",
            tier=_gem_tier_from_meta("Behead II", 3),
            cost_mult=1.0,
            gem_family=("Behead",),
            extra_fields={"steal_rare_mods_count": 2, "steal_rare_mods_duration_s": 20.0},
        ),
        "Upheaval": SupportEffect(
            "Upheaval",
            tier=_gem_tier_from_meta("Upheaval", 1),
            cost_mult=1.0,
            gem_family=("Fissures",),
            more_hit_dmg=0.80,  # sup_str.lua:8295 -20% more Hit dmg
            more_skill_speed=0.80,  # sup_str.lua:8296 -20% more Skill Speed
            extra_fields={"additional_fissures": 1},
        ),
        "Charge Profusion II": SupportEffect(
            "Charge Profusion II",
            tier=_gem_tier_from_meta("Charge Profusion II", 5),
            cost_mult=1.20,
            gem_family=("ChargeProfusion",),
            extra_charge_chance=0.30,
            extra_fields={"extra_random_charge_chance": 0.15},
        ),
        "Biting Frost I": SupportEffect(
            "Biting Frost I",
            tier=_gem_tier_from_meta("Biting Frost I", 3),
            cost_mult=1.20,
            gem_family=("BitingFrost",),
            biting_frost_consume_more=1.40,
            cannot_freeze=True,
        ),
        "Open Wound II": SupportEffect(
            "Open Wound II",
            tier=_gem_tier_from_meta("Open Wound II", 5),
            cost_mult=1.20,
            gem_family=("OpenWound",),
            open_wound_phys_taken_inc=0.15,
            extra_fields={"bleed_duration_inc": 0.15},
        ),
    }
    # Directly reuse `core.mechanics.PERSISTENT_SPIRIT_SUPPORT_EFFECTS` with REAL `core.gem_meta` tiers!
    for sname, eff in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS.items():
        raw[sname] = SupportEffect(
            name=sname,
            tier=_gem_tier_from_meta(sname, None),
            spirit_add=float(eff["spirit"]),
            persistent_spirit_effects=dict(eff),
        )
    # Dynamically load ALL modeled obtainable PoE2 1.0+ Lineage supports (enriching existing entries).
    _load_lineage_support_entries(raw)
    # Merge ALL remaining PoE2 1.0.1 supports (curated entries retain precedence; unset defaults backfilled).
    _merge_compiled_101_supports(raw)
    return raw


def _merge_compiled_101_supports(raw: dict[str, SupportEffect]) -> None:
    """Merge compiled PoE2 1.0.1 supports into ``raw``, keeping curated precedence and backfilling defaults."""
    compiled = se101.compile_all_101_supports()
    valid_fields = SupportEffect.__dataclass_fields__
    for name, payload in compiled.items():
        if name in _EXCLUDED_LINEAGE_SUPPORTS:
            continue
        if payload.is_lineage:
            # Lineage supports are registered exclusively by `_load_lineage_support_entries`;
            # only backfill unset metadata defaults onto already-registered Lineage entries.
            existing = raw.get(name)
            if existing is None:
                continue
            updates: dict[str, Any] = {}
            flds = payload.fields
            if existing.reservation_mult == 1.0 and flds.get("reservation_mult", 1.0) != 1.0:
                updates["reservation_mult"] = float(flds["reservation_mult"])
            if existing.cooldown_s == 0.0 and flds.get("cooldown_s", 0.0) != 0.0:
                updates["cooldown_s"] = float(flds["cooldown_s"])
            if existing.req_lv == 1 and flds.get("req_lv", 1) != 1:
                updates["req_lv"] = int(flds["req_lv"])
            if not existing.gem_family and flds.get("gem_family"):
                updates["gem_family"] = tuple(flds["gem_family"])
            if existing.spirit_cost_flat == 0 and flds.get("spirit_cost_flat", 0) != 0:
                updates["spirit_cost_flat"] = int(flds["spirit_cost_flat"])
            if existing.spirit_add == 0.0 and flds.get("spirit_add", 0.0) != 0.0:
                updates["spirit_add"] = float(flds["spirit_add"])
            if not payload.obtainable_in_101 and existing.obtainable_in_101:
                updates["obtainable_in_101"] = False
            if updates:
                raw[name] = replace(existing, **updates)
            continue

        if name in raw:
            existing = raw[name]
            flds = payload.fields
            updates = {}
            if existing.reservation_mult == 1.0 and flds.get("reservation_mult", 1.0) != 1.0:
                updates["reservation_mult"] = float(flds["reservation_mult"])
            if existing.cooldown_s == 0.0 and flds.get("cooldown_s", 0.0) != 0.0:
                updates["cooldown_s"] = float(flds["cooldown_s"])
            if existing.req_lv == 1 and flds.get("req_lv", 1) != 1:
                updates["req_lv"] = int(flds["req_lv"])
            if not existing.gem_family and flds.get("gem_family"):
                updates["gem_family"] = tuple(flds["gem_family"])
            for _cf in (
                "cannot_freeze",
                "cannot_ignite",
                "cannot_shock",
                "cannot_bleed",
                "cannot_poison",
                "cannot_crit",
                "no_ele_dmg",
                "no_chaos_dmg",
            ):
                if flds.get(_cf) and not getattr(existing, _cf):
                    updates[_cf] = True
            if existing.tier is None and flds.get("tier") is not None:
                updates["tier"] = int(flds["tier"])
            if existing.spirit_cost_flat == 0 and flds.get("spirit_cost_flat", 0) != 0:
                updates["spirit_cost_flat"] = int(flds["spirit_cost_flat"])
            if existing.spirit_add == 0.0 and flds.get("spirit_add", 0.0) != 0.0:
                updates["spirit_add"] = float(flds["spirit_add"])
            if not payload.obtainable_in_101 and existing.obtainable_in_101:
                updates["obtainable_in_101"] = False
            if payload.mechanic_params:
                merged_mp = {**payload.mechanic_params, **existing.mechanic_params}
                if merged_mp != dict(existing.mechanic_params):
                    updates["mechanic_params"] = merged_mp
            if payload.extra_fields:
                merged_ef = {**payload.extra_fields, **existing.extra_fields}
                if merged_ef != dict(existing.extra_fields):
                    updates["extra_fields"] = merged_ef
            if updates:
                raw[name] = replace(existing, **updates)
        else:
            kwargs = {k: v for k, v in payload.fields.items() if k in valid_fields}
            kwargs["name"] = name
            if payload.mechanic_params:
                kwargs["mechanic_params"] = dict(payload.mechanic_params)
            if payload.extra_fields:
                kwargs["extra_fields"] = dict(payload.extra_fields)
            raw[name] = SupportEffect(**kwargs)


_SUPPORT_EXACT_MAP: dict[str, SupportEffect] = {}


@functools.lru_cache(maxsize=1)
def _support_catalog_indexes() -> tuple[dict[str, SupportEffect], dict[str, SupportEffect], dict[str, SupportEffect]]:
    cat = _support_catalog()
    low_map: dict[str, SupportEffect] = {}
    folded_map: dict[str, SupportEffect] = {}
    for k, v in cat.items():
        lk = k.lower()
        low_map.setdefault(lk, v)
        folded_map.setdefault(_fold_diacritics(lk), v)
    _SUPPORT_EXACT_MAP.clear()
    _SUPPORT_EXACT_MAP.update(cat)
    return (cat, low_map, folded_map)


_orig_sup_idx_clear = _support_catalog_indexes.cache_clear
_orig_sup_cat_clear = _support_catalog.cache_clear


def _clear_support_catalog_indexes() -> None:
    _SUPPORT_EXACT_MAP.clear()
    _orig_sup_idx_clear()


def _clear_support_catalog() -> None:
    _SUPPORT_EXACT_MAP.clear()
    _orig_sup_idx_clear()
    _orig_sup_cat_clear()


_support_catalog_indexes.cache_clear = _clear_support_catalog_indexes  # type: ignore[method-assign]
_support_catalog.cache_clear = _clear_support_catalog  # type: ignore[method-assign]


def get_support_effect(name: str) -> SupportEffect:
    """Return the Priority-1 ``SupportEffect`` for ``name``; raises ``ValueError`` for unmodeled supports."""
    if (hit := _SUPPORT_EXACT_MAP.get(name)) is not None:
        return hit
    cat, low_map, folded_map = _support_catalog_indexes()
    hit = cat.get(name)
    if hit is not None:
        return hit
    low = name.strip().lower()
    hit = low_map.get(low)
    if hit is not None:
        return hit
    hit = folded_map.get(_fold_diacritics(low))
    if hit is not None:
        return hit
    raise ValueError(f"Unknown or unmodeled support gem: {name!r}")


# ===========================================================================
# 3. Local Base Registry (ZERO mutation of `core.item_model.BASES`!)
# ===========================================================================

_WEAPON_BASE_FILES: Mapping[str, str] = {
    "Daggers": "Daggers.txt",
    "Two Hand Swords": "Two_Hand_Swords.txt",
    "One Hand Swords": "One_Hand_Swords.txt",
}
_ARMOUR_BASE_FILES: tuple[tuple[str, str], ...] = (
    ("Body Armours", "Body_Armours_str_bases.txt"),
    ("Body Armours", "Body_Armours_dex_int.txt"),
    ("Helmets", "Helmets_str_bases.txt"),
    ("Gloves", "Gloves_str_bases.txt"),
    ("Boots", "Boots_str_bases.txt"),
)

_WEAP_DAMAGE_TYPES: Mapping[str, str] = {
    "Physical": "physical",
    "Cold": "cold",
    "Fire": "fire",
    "Lightning": "lightning",
    "Chaos": "chaos",
}
_WEAP_INLINE_RE = re.compile(
    r"^(.+?)\s+(Physical|Cold|Fire|Lightning|Chaos) Damage:\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)$"
)
# PoE2DB enriched/prefixed bases NOT present in live PoB2 v0.26.0 `Data/Bases/*.lua`
# (kept in `all_base_items()` for backwards-compatible lookup, excluded from production base selection!)
POB2_UNSUPPORTED_BASES: frozenset[str] = frozenset(
    {
        "Enriched Bloodstone Amulet",
        "Enriched Crimson Amulet",
        "Intelligence Assassin Garb",
        "Presence Glorious Plate",
        "Stealth Umbral Garb",
        "Warcry Conqueror Plate",
        "Nailed Fist",
        "Rusted Hatchet",
        "Stone Axe",
        "Speed Austere Garb",
        "Stunned Champion Cuirass",
        "Threshold Warlord Cuirass",
        "Runemastered Ascetic Garb",
        "Runemastered Chieftain Cuirass",
        "Runemastered Gladiator Armour",
        "Runemastered Lamellar Mail",
        "Runemastered Reckoner Jacket",
        "Runemastered Bold Sabatons",
        "Runemastered Featherweight Boots",
        "Runemastered Frayed Shoes",
        "Runemastered Monument Greaves",
        "Runemastered Reefsteel Greaves",
        "Runemastered Laminate Buckler",
        "Runeforged Piercing Crossbow",
        "Runeforged Bloodletting Dagger",
        "Runeforged Crone Knife",
        "Runeforged Glass Shank",
        "Runemastered Destroyer Mitts",
        "Runemastered Closed Helm",
        "Runemastered Goliath Greathelm",
        "Runemastered Lavish Crown",
        "Runemastered Shaded Mask",
        "Runeforged Sanctuary Sword",
        "Runeforged Shortsword",
        "Runemastered Deified Crest Shield",
    }
)

_FULL_ARMOUR_TXT_FILES: tuple[tuple[str, str], ...] = (
    ("Body Armours", "Body_Armours.txt"),
    ("Helmets", "Helmets.txt"),
    ("Gloves", "Gloves.txt"),
    ("Boots", "Boots.txt"),
)

_RANGE_PAREN_RE = re.compile(r"\(\s*(\d+(?:\.\d+)?)\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)")
_IMPLICIT_HIDDEN_RE = re.compile(
    r"^local weapon implicit hidden % base damage is (cold|fire|lightning|chaos) \[(\d+)\]$"
)


def _fmt_num(v: float) -> str:
    if abs(v - round(v)) < 1e-9:
        return str(round(v))
    return f"{v:.3f}".rstrip("0").rstrip(".")


def _normalize_implicit_line(raw: str) -> str:
    """Replace PoE2DB ``(lo—hi)`` implicit roll ranges with their midpoint and normalize spacing."""
    s = _RANGE_PAREN_RE.sub(lambda m: _fmt_num((float(m.group(1)) + float(m.group(2))) / 2.0), raw)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s+%", "%", s)
    s = re.sub(r"%\s+", "% ", s)
    s = re.sub(r"\+\s+", "+", s)
    s = re.sub(r"-\s+", "-", s)
    s = re.sub(r"\s+([,.;:)])", r"\1", s)
    s = re.sub(r"\(\s+", "(", s)
    if s == "Grants 1 additional Skill Slots":
        s = "Grants 1 additional Skill Slot"
    return s


_IMP_MAX_DARKNESS_RE = re.compile(r"\+(\d+(?:\.\d+)?) to Maximum Darkness")
_IMP_MELEE_STRIKE_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)% increased Melee Strike Range with this weapon")
_IMP_EXTRA_SKILL_SLOT_RE = re.compile(r"Grants (\d+(?:\.\d+)?) additional Skill Slots?")
_IMP_ACC_FLAT_RE = re.compile(r"\+(\d+(?:\.\d+)?) to Accuracy Rating")
_IMP_CAST_SPEED_RE = re.compile(r"(\d+(?:\.\d+)?)% increased Cast Speed")
_IMP_MAX_QUALITY_RE = re.compile(r"\+(\d+(?:\.\d+)?)% to Maximum Quality")
_IMP_ADDS_DMG_ATTACKS_RE = re.compile(
    r"Adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) (Physical|Cold|Fire|Lightning|Chaos) Damage to Attacks"
)
_IMP_DUAL_RES_RE = re.compile(
    r"\+(\d+(?:\.\d+)?)% to (Fire and Cold|Fire and Lightning|Cold and Lightning) Resistances"
)
_IMP_ALL_MAX_RES_RE = re.compile(r"\+(\d+(?:\.\d+)?)% to all maximum Resistances")
_IMP_RAGE_ON_HIT_SEARCH_RE = re.compile(r"Grants? (\d+(?:\.\d+)?) Rage on Hit")
_IMP_CHAOS_PER_RAGE_SEARCH_RE = re.compile(r"Gains? (\d+) to (\d+) Added Chaos damage per Rage")
_IMP_LIFE_ON_KILL_RE = re.compile(r"Gains? (\d+(?:\.\d+)?) Life per enemy killed")
_IMP_PREFIX_ALLOWED_RE = re.compile(r"([+-]\d+) Prefix Modifiers? allowed")
_IMP_SUFFIX_ALLOWED_RE = re.compile(r"([+-]\d+) Suffix Modifiers? allowed")
_IMP_EXTRA_FIRE_SAC_FLAME_RE = re.compile(r"Gain (\d+(?:\.\d+)?)% of Damage as Extra Fire Damage per Sacrificial Flame")
_IMP_FRENZY_SAC_FLAME_RE = re.compile(r"Gain (\d+) Frenzy Charge every (\d+) second while at maximum Sacrificial Flame")
_IMP_GRANTS_SKILL_RE = re.compile(r"Grants Skill: (.+)")
_IMP_SKILL_SLUG_RE = re.compile(r"[^a-z0-9]+")
_IMP_BLEED_REFRESH_RE = re.compile(r"Hits have (\d+(?:\.\d+)?)% chance to refresh Bleeding Duration")
_IMP_ARMOUR_BREAK_RE = re.compile(r"Breaks (\d+(?:\.\d+)?) Armour on Hit")
_IMP_ATTACK_AOE_RE = re.compile(r"(\d+(?:\.\d+)?)% increased Area of Effect for Attacks")
_IMP_PARRIED_MAG_RE = re.compile(r"(\d+(?:\.\d+)?)% increased Parried Debuff Magnitude")
_IMP_RALLY_DMG_RE = re.compile(r"Rallies for (\d+(?:\.\d+)?)% of Weapon Damage")
_IMP_READY_MS_LESS_RE = re.compile(r"Ready Stance has (\d+(?:\.\d+)?)% less Movement Speed Penalty")
_IMP_MAX_SOCKETS_RE = re.compile(r"\+(\d+) to maximum Sockets")
_IMP_READIED_AOE_RE = re.compile(r"Skills used while Readied have (\d+(?:\.\d+)?)% increased Area of Effect")
_IMP_EXTRA_IMPALE_EXTRACT_RE = re.compile(r"Extracts up to (\d+) additional Impales on Hit")
_IMP_AMBUSH_CORR_BREAK_RE = re.compile(r"Ambushing Hits with this [Ww]eapon (?:inflict|Break).*")
_IMP_IGNITE_FASTER_RE = re.compile(r"Igni?t?es? you inflict deal Damage (\d+(?:\.\d+)?)% faster")


def _implicit_effects_from_line(line: str) -> dict[str, float]:
    """Map one normalized Priority-1 base implicit line onto canonical sim gear stat keys."""
    s = line.strip()
    if not s:
        return {}
    if s == "Bejewelled":
        return {"bejewelled": 1.0}
    if m := _IMPLICIT_HIDDEN_RE.fullmatch(s):
        return {f"base_damage_is_{m.group(1)}_pct": float(m.group(2))}
    if s.startswith("Grants Skill: Parry Dagger"):
        return {"grants_skill_parry_dagger_if_offhand": 1.0}
    if s == "Ambushing Strikes are Lunaris Boosted":
        return {"lunaris_ambush": 1.0}
    if m := _IMP_MAX_DARKNESS_RE.fullmatch(s):
        return {"max_darkness": float(m.group(1))}
    if m := _IMP_MELEE_STRIKE_RANGE_RE.fullmatch(s):
        return {"melee_strike_range_pct": float(m.group(1))}
    if m := _IMP_EXTRA_SKILL_SLOT_RE.fullmatch(s):
        return {"extra_skill_slots": float(m.group(1))}
    if m := _IMP_ACC_FLAT_RE.fullmatch(s):
        return {"acc_flat": float(m.group(1))}
    if m := _IMP_CAST_SPEED_RE.fullmatch(s):
        return {"inc_cast_speed": float(m.group(1))}
    if m := _IMP_MAX_QUALITY_RE.fullmatch(s):
        return {"max_quality_pct": float(m.group(1))}
    if m := _IMP_ADDS_DMG_ATTACKS_RE.fullmatch(s):
        dt = (
            "light"
            if m.group(3).lower() == "lightning"
            else ("chaos" if m.group(3).lower() == "chaos" else m.group(3).lower()[:4])
        )
        lo_v, hi_v = float(m.group(1)), float(m.group(2))
        return {
            f"glob_{dt}_min": lo_v,
            f"glob_{dt}_max": hi_v,
            f"flat_{dt}_min": lo_v,
            f"flat_{dt}_max": hi_v,
        }
    if m := _IMP_DUAL_RES_RE.fullmatch(s):
        a, b = m.group(2).split(" and ")
        v = float(m.group(1))
        out: dict[str, float] = {}
        for el in (a, b):
            out[f"{'light' if el == 'Lightning' else el.lower()}_res"] = v
        return out
    if m := _IMP_ALL_MAX_RES_RE.fullmatch(s):
        v = float(m.group(1))
        return {"max_fire_res": v, "max_cold_res": v, "max_light_res": v, "max_chaos_res": v}
    if "Rage on Hit" in s and "Added Chaos damage per Rage" in s:
        out = {}
        if m := _IMP_RAGE_ON_HIT_SEARCH_RE.search(s):
            out["rage_on_hit"] = float(m.group(1))
        if m := _IMP_CHAOS_PER_RAGE_SEARCH_RE.search(s):
            out["added_chaos_per_rage_min"] = float(m.group(1))
            out["added_chaos_per_rage_max"] = float(m.group(2))
        return out
    if m := _IMP_RAGE_ON_HIT_SEARCH_RE.fullmatch(s):
        return {"rage_on_hit": float(m.group(1))}
    if m := _IMP_CHAOS_PER_RAGE_SEARCH_RE.fullmatch(s):
        return {"added_chaos_per_rage_min": float(m.group(1)), "added_chaos_per_rage_max": float(m.group(2))}
    if m := _IMP_LIFE_ON_KILL_RE.fullmatch(s):
        return {"life_on_kill_flat": float(m.group(1))}
    if m := _IMP_PREFIX_ALLOWED_RE.fullmatch(s):
        return {"prefix_mods_allowed": float(m.group(1))}
    if m := _IMP_SUFFIX_ALLOWED_RE.fullmatch(s):
        return {"suffix_mods_allowed": float(m.group(1))}
    if "Inflict Abyssal Wasting on Hit" in s:
        return {"inflict_abyssal_wasting": 1.0}
    if "bonuses from Socketed Items as though it was Gloves" in s:
        return {"socketed_as_gloves": 1.0}
    if "Can roll Ring Modifiers" in s:
        return {"can_roll_ring_modifiers": 1.0}
    if "Catalysts can be applied" in s:
        return {"catalysts_applicable": 1.0}
    if "always Ignite targets that are on Full Life" in s:
        return {"always_ignite_full_life": 1.0}
    if m := _IMP_EXTRA_FIRE_SAC_FLAME_RE.fullmatch(s):
        return {"extra_fire_per_sacrificial_flame_pct": float(m.group(1))}
    if m := _IMP_FRENZY_SAC_FLAME_RE.fullmatch(s):
        return {
            "frenzy_per_sec_at_max_sacrificial_flame": float(m.group(1)) / max(1.0, float(m.group(2))),
        }

    out = {}
    loc: dict[str, float] = {}
    glob: dict[str, float] = {}
    try:
        im.parse_mod_line(s, False, False, loc, glob)
    except ValueError:
        pass
    else:
        for k, v in glob.items():
            if k == "global_flat_acc" and "flat_acc" in glob:
                continue
            out[k] = float(v)

    # Common descriptive implicit lines without dedicated `parse_mod_line` handlers.
    if m := _IMP_GRANTS_SKILL_RE.fullmatch(s):
        slug = _IMP_SKILL_SLUG_RE.sub("_", m.group(1).lower()).strip("_")
        out[f"grants_skill_{slug}"] = 1.0
    elif m := _IMP_BLEED_REFRESH_RE.fullmatch(s):
        out["bleeding_refresh_chance_pct"] = float(m.group(1))
    elif m := _IMP_ARMOUR_BREAK_RE.fullmatch(s):
        out["armour_break_on_hit"] = float(m.group(1))
    elif m := _IMP_ATTACK_AOE_RE.fullmatch(s):
        out["inc_aoe"] = float(m.group(1))
    elif m := _IMP_PARRIED_MAG_RE.fullmatch(s):
        out["inc_parried_debuff_mag"] = float(m.group(1))
    elif m := _IMP_RALLY_DMG_RE.fullmatch(s):
        out["rally_weapon_damage_pct"] = float(m.group(1))
    elif m := _IMP_READY_MS_LESS_RE.fullmatch(s):
        out["ready_stance_ms_penalty_less_pct"] = float(m.group(1))
    elif m := _IMP_MAX_SOCKETS_RE.fullmatch(s):
        out["max_sockets_bonus"] = float(m.group(1))
    elif m := _IMP_READIED_AOE_RE.fullmatch(s):
        out["readied_skill_aoe_pct"] = float(m.group(1))
    elif "Buried Blades are Ancestrally Boosted" in s:
        out["buried_blades_ancestral"] = 1.0
    elif "Culling Strike against Unique Enemies" in s:
        out["culling_strike_unique"] = 1.0
    elif "Purifies on Killing Blow" in s:
        out["purifies_on_kill"] = 1.0
    elif "Intimidate enemies in your Presence on kill" in s:
        out["intimidate_on_kill"] = 1.0
    elif "Parried Debuff lasts for an additional" in s:
        num = _SINGLE_NUM_RE.search(s)
        out["parried_debuff_extra_s"] = float(num.group(1)) if num else 1.0
    elif "Vampirically Boosted once every" in s:
        num = _SINGLE_NUM_RE.search(s)
        out["vampiric_strikes_cd_s"] = float(num.group(1)) if num else 6.0
    elif "Impales inflicted with this Weapon are Electrified" in s:
        out["impales_electrified"] = 1.0
    elif m := _IMP_EXTRA_IMPALE_EXTRACT_RE.fullmatch(s):
        out["extra_impale_extractions"] = float(m.group(1))
    elif "Projectile Attacks Chain an additional time" in s:
        out["projectile_chain_extra"] = 1.0
    elif "Damage of Ambushing Hits with this weapon is Lucky" in s:
        out["ambushing_hits_lucky"] = 1.0
    elif "Ambushing Hits with this weapon inflict Bleeding" in s:
        out["ambushing_hits_bleed"] = 1.0
    elif _IMP_AMBUSH_CORR_BREAK_RE.fullmatch(s):
        if "Corrupted Blood" in s:
            num = _SINGLE_NUM_RE.search(s)
            if num:
                out["ambushing_corrupted_blood_pct"] = float(num.group(1))
        elif "Break" in s:
            num = _SINGLE_NUM_RE.search(s)
            if num:
                out["ambushing_armour_break"] = float(num.group(1))
    elif m := _IMP_IGNITE_FASTER_RE.fullmatch(s):
        out["ignite_damage_faster_pct"] = float(m.group(1))
    return out


_RAW_GGPK_HIDDEN_IMPLICIT_RE = re.compile(r"^local\s+.*\s+\[\d+\]$", re.IGNORECASE)


def _is_raw_ggpk_hidden_implicit(line: str) -> bool:
    """Return True for raw GGPK bracketed internal implicit strings (e.g. ``local weapon implicit hidden ... [25]``)."""
    s = line.strip()
    return s.startswith("local weapon implicit hidden") or bool(_RAW_GGPK_HIDDEN_IMPLICIT_RE.fullmatch(s))


def _implicit_records_from_raw(raw: str, *, split_newlines: bool = True) -> tuple[tuple[str, ...], dict[str, float]]:
    """Normalize raw implicit text into ``(implicit_lines, merged_effects)``.

    Raw GGPK hidden implicit strings (e.g. ``local weapon implicit hidden % base damage is cold [25]``) are
    already reflected in base elemental damage and are NOT emitted into ``implicit_lines`` (only their
    structured ``implicit_effects`` are retained).
    """
    pieces = [ln.strip() for ln in raw.splitlines() if ln.strip()] if split_newlines else [raw.strip()]
    lines: list[str] = []
    effects: dict[str, float] = {}
    for piece in pieces:
        if _is_raw_ggpk_hidden_implicit(piece):
            line = piece.rstrip()
            for k, v in _implicit_effects_from_line(line).items():
                effects[k] = effects.get(k, 0.0) + float(v)
            continue
        elif piece.lower().startswith("local grants skill parry dagger"):
            line = "Grants Skill: Parry Dagger while in Off Hand"
        else:
            line = _normalize_implicit_line(piece)
        if not line:
            continue
        lines.append(line)
        for k, v in _implicit_effects_from_line(line).items():
            effects[k] = effects.get(k, 0.0) + float(v)
    return tuple(lines), effects


def _parse_armour_bases_from_lines(lines: list[str], cls_name: str) -> list[im.BaseItemDef]:
    """Parse Priority-1 armour bases (defences, requirements, and implicit mod lines) from PoE2DB dumps."""
    n_lines = len(lines)
    starts: list[int] = []
    for si in range(1, n_lines - 1):
        if lines[si] in ("Armour", "Evasion Rating", "Energy Shield") and lines[si + 1] == ":":
            nb = lines[si - 1]
            if not (
                nb in (":", ",", "BaseItem")
                or any(ch.isdigit() for ch in nb)
                or len(nb) < 4
                or len(nb) > 42
                or nb.startswith(_BAD_BASE_PREFIXES)
            ):
                starts.append(si)

    out: list[im.BaseItemDef] = []
    seen: set[str] = set()
    for si_pos, i in enumerate(starts):
        bname = lines[i - 1]
        ar = ev = es = 0.0
        ms_pen = 0.0
        req_lv: int | None = None
        req_s = req_d = req_i = 0
        j = i
        while j < min(n_lines, i + 28):
            ln = lines[j]
            if ln == "Armour" and j + 2 < n_lines and lines[j + 1] == ":":
                try:
                    ar = float(lines[j + 2])
                except ValueError:
                    break
                j += 3
                continue
            if ln == "Evasion Rating" and j + 2 < n_lines and lines[j + 1] == ":":
                try:
                    ev = float(lines[j + 2])
                except ValueError:
                    break
                j += 3
                continue
            if ln == "Energy Shield" and j + 2 < n_lines and lines[j + 1] == ":":
                try:
                    es = float(lines[j + 2])
                except ValueError:
                    break
                j += 3
                continue
            if ln == "Base Movement Speed:" and j + 1 < n_lines:
                try:
                    ms_pen = float(lines[j + 1]) * 100.0
                except ValueError:
                    pass
                j += 2
                continue
            if ln == "Runic Ward" and j + 2 < n_lines and lines[j + 1] == ":":
                j += 3
                continue
            if ln == "Requires:":
                k = j + 1
                while k < min(n_lines, j + 12):
                    tok = lines[k]
                    m_lv = re.fullmatch(r"Level\s+(\d+)", tok)
                    m_st = re.fullmatch(r"(\d+)\s+Str", tok)
                    m_dx = re.fullmatch(r"(\d+)\s+Dex", tok)
                    m_in = re.fullmatch(r"(\d+)\s+Int", tok)
                    if m_lv:
                        req_lv = int(m_lv.group(1))
                    elif m_st:
                        req_s = int(m_st.group(1))
                    elif m_dx:
                        req_d = int(m_dx.group(1))
                    elif m_in:
                        req_i = int(m_in.group(1))
                    elif tok == ",":
                        pass
                    else:
                        break
                    k += 1
                j = k
                break
            break
        # Only accept unmatched req_lv (Lv1 starter bases) when raw base defense <= 45!
        if (ar + ev + es) > 0.0 and bname not in seen and (req_lv is not None or (ar + ev + es) <= 45.0):
            next_start = starts[si_pos + 1] if si_pos + 1 < len(starts) else n_lines
            raw_imp: list[str] = []
            for k in range(j, max(j, min(next_start - 1, n_lines))):
                ln_k = lines[k]
                if ln_k in (
                    "Show Crafting",
                    "Close",
                    "Ulaman",
                    "Amanamu",
                    "Kurgal",
                    "Featherweight Boots",
                    "Golden Visage",
                    "Golden Bracers",
                    "Golden Greaves",
                ) or ln_k.startswith("Vaal Orb Corrupted Enchantment"):
                    break
                raw_imp.append(ln_k)
            raw_txt = " ".join(raw_imp).strip()
            imp_lines: tuple[str, ...] = ()
            imp_effects: dict[str, float] = {}
            if raw_txt:
                norm = _normalize_implicit_line(raw_txt)
                if "Can roll Ring Modifiers" in norm and "Catalysts can be applied" in norm:
                    imp_lines = ("Can roll Ring Modifiers", "Catalysts can be applied to this item")
                else:
                    imp_lines = (norm,)
                for ln in imp_lines:
                    for ek, ev2 in _implicit_effects_from_line(ln).items():
                        imp_effects[ek] = imp_effects.get(ek, 0.0) + float(ev2)
            seen.add(bname)
            out.append(
                im.BaseItemDef(
                    base_name=bname,
                    item_class=cls_name,
                    req_lv=int(req_lv if req_lv is not None else 1),
                    req_str=req_s,
                    req_dex=req_d,
                    req_int=req_i,
                    base_armour=ar,
                    base_evasion=ev,
                    base_es=es,
                    base_ms_pen=ms_pen,
                    implicit_lines=imp_lines,
                    implicit_effects=imp_effects,
                )
            )
    return out


_ARM_BLOCK_RE = re.compile(
    r"([A-Z][a-z]+(?: [A-Z][a-z]+){1,2})\s+"
    r"(?:Armour\s*:\s*(\d+(?:\.\d+)?)\s*)?"
    r"(?:Evasion Rating\s*:\s*(\d+(?:\.\d+)?)\s*)?"
    r"(?:Energy Shield\s*:\s*(\d+(?:\.\d+)?)\s*)?"
    r"(?:Base Movement Speed:\s*(-?\d+(?:\.\d+)?)\s*)?"
    r"(?:Runic Ward\s*:\s*\d+(?:\.\d+)?\s*)?"
    r"Requires:\s*Level\s*(\d+)(?:\s*,\s*(\d+)\s*Str)?(?:\s*,\s*(\d+)\s*Dex)?(?:\s*,\s*(\d+)\s*Int)?"
)
_BAD_BASE_PREFIXES: tuple[str, ...] = ("Str ", "Dex ", "Int ", "Level ", "Total ", "Close ", "Requires ")


def _valid_base_name(s: str) -> bool:
    return (
        3 <= len(s) <= 42
        and s[0].isupper()
        and not any(ch.isdigit() for ch in s)
        and ":" not in s
        and "{{{" not in s
        and not s.startswith(("Show Crafting", "BaseItem", "Requires"))
    )


def _weapon_txt_section(lines: list[str], cls_name: str) -> list[str]:
    marker = f"{cls_name} Item /"
    idxs = [i for i, ln in enumerate(lines) if ln.startswith(marker)]
    if not idxs:
        return []
    start = idxs[-1] + 1
    end = len(lines)
    for i in range(start, len(lines)):
        if lines[i].startswith(("Show Crafting", "{{{")):
            end = i
            break
    return lines[start:end]


def _split_weapon_records(lines: list[str], cls_name: str) -> list[tuple[str, list[str]]]:
    """Segment a Priority-1 weapon dump into ``(base_name, raw_field_lines)`` records."""
    sec = _weapon_txt_section(lines, cls_name)
    if not sec:
        return []
    starts: list[tuple[int, str]] = []
    if cls_name == "Daggers":
        for i, ln in enumerate(sec):
            m = _WEAP_INLINE_RE.match(ln)
            if m and _valid_base_name(m.group(1).strip()):
                starts.append((i, m.group(1).strip()))
    elif cls_name == "Two Hand Swords":
        for i in range(len(sec) - 1):
            name = sec[i]
            if not _valid_base_name(name):
                continue
            nxt = sec[i + 1]
            if re.match(r"^(?:Physical|Cold|Fire|Lightning|Chaos) Damage:", nxt) or nxt.startswith(
                "Critical Hit Chance:"
            ):
                starts.append((i, name))
    else:  # One Hand Swords token-per-line dump
        for i in range(len(sec) - 2):
            name = sec[i]
            if not _valid_base_name(name):
                continue
            nxt = sec[i + 1]
            if (
                (nxt == "Physical" and sec[i + 2] == "Damage:")
                or (nxt == "Critical Hit" and sec[i + 2] == "Chance:")
                or (nxt in ("Cold", "Fire", "Lightning", "Chaos") and sec[i + 2] == "Damage:")
            ):
                starts.append((i, name))
    out: list[tuple[str, list[str]]] = []
    for k, (i, name) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(sec)
        chunk = sec[i:end]
        if cls_name == "Daggers":
            m = _WEAP_INLINE_RE.match(chunk[0])
            assert m is not None
            chunk = [f"{m.group(2)} Damage: {m.group(3)}-{m.group(4)}", *chunk[1:]]
        else:
            chunk = chunk[1:]
        out.append((name, chunk))
    return out


def _parse_weapon_record(name: str, raw_lines: list[str], cls_name: str) -> im.BaseItemDef:
    # Split every line into whitespace tokens while remembering line boundaries for implicit grouping.
    toks: list[tuple[str, int]] = []
    for li, line in enumerate(raw_lines):
        for tok in line.split():
            toks.append((tok, li))
    n = len(toks)
    damage: dict[str, tuple[float, float]] = {}
    crit, aps = 5.0, 1.25
    req_lv, req_s, req_d, req_i = 1, 0, 0, 0
    implicit_tokens: list[tuple[str, int]] = []
    i = 0
    while i < n:
        tok, _li = toks[i]
        if tok in _WEAP_DAMAGE_TYPES and i + 2 < n and toks[i + 1][0] == "Damage:":
            m = re.fullmatch(r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)", toks[i + 2][0])
            if m:
                damage[_WEAP_DAMAGE_TYPES[tok]] = (float(m.group(1)), float(m.group(2)))
                i += 3
                continue
            i += 2
            continue
        if tok == "Critical" and i + 3 < n and toks[i + 1][0] == "Hit" and toks[i + 2][0] == "Chance:":
            m = re.fullmatch(r"(\d+(?:\.\d+)?)%", toks[i + 3][0])
            if m:
                crit = float(m.group(1))
            i += 4
            continue
        if tok == "Attacks" and i + 3 < n and toks[i + 1][0] == "per" and toks[i + 2][0] == "Second:":
            try:
                aps = float(toks[i + 3][0])
            except ValueError:
                pass
            i += 4
            continue
        if tok == "Weapon" and i + 2 < n and toks[i + 1][0] == "Range:":
            i += 3
            continue
        if tok == "Requires:":
            j = i + 1
            while j < n:
                tj = toks[j][0]
                if tj == ",":
                    j += 1
                    continue
                if tj == "Level" and j + 1 < n and re.fullmatch(r"\d+", toks[j + 1][0]):
                    req_lv = int(toks[j + 1][0])
                    j += 2
                    continue
                if re.fullmatch(r"\d+", tj) and j + 1 < n and toks[j + 1][0] in ("Str", "Dex", "Int"):
                    val = int(tj)
                    attr = toks[j + 1][0]
                    if attr == "Str":
                        req_s = val
                    elif attr == "Dex":
                        req_d = val
                    else:
                        req_i = val
                    j += 2
                    continue
                break
            i = j
            continue
        implicit_tokens.append((tok, _li))
        i += 1

    # Reconstruct implicit lines. Token-per-line dumps (e.g. One Hand Swords) and wrapped
    # PoE2DB lines are flattened back into full implicit clauses, while each hidden marker
    # (`local weapon implicit hidden ...`) stays a separate line.
    raw_imp: list[str] = []
    if implicit_tokens:
        phys_lines: list[tuple[int, list[str]]] = []
        for tok, li in implicit_tokens:
            if not phys_lines or phys_lines[-1][0] != li:
                phys_lines.append((li, [tok]))
            else:
                phys_lines[-1][1].append(tok)
        non_hidden_parts: list[str] = []
        for _li, parts in phys_lines:
            seg = " ".join(parts)
            if seg.startswith("local weapon implicit hidden"):
                if non_hidden_parts:
                    raw_imp.append(" ".join(non_hidden_parts))
                    non_hidden_parts = []
                raw_imp.append(seg)
            else:
                non_hidden_parts.append(seg)
        if non_hidden_parts:
            raw_imp.append(" ".join(non_hidden_parts))

    imp_lines: list[str] = []
    imp_effects: dict[str, float] = {}
    for raw in raw_imp:
        lines, effs = _implicit_records_from_raw(raw, split_newlines=False)
        imp_lines.extend(lines)
        for ek, ev in effs.items():
            imp_effects[ek] = imp_effects.get(ek, 0.0) + float(ev)
    p = damage.get("physical", (0.0, 0.0))
    return im.BaseItemDef(
        base_name=name,
        item_class=cls_name,
        req_lv=req_lv,
        req_str=req_s,
        req_dex=req_d,
        req_int=req_i,
        phys_min=p[0],
        phys_max=p[1],
        base_crit=crit,
        base_aps=aps,
        cold_min=damage.get("cold", (0.0, 0.0))[0],
        cold_max=damage.get("cold", (0.0, 0.0))[1],
        fire_min=damage.get("fire", (0.0, 0.0))[0],
        fire_max=damage.get("fire", (0.0, 0.0))[1],
        lightning_min=damage.get("lightning", (0.0, 0.0))[0],
        lightning_max=damage.get("lightning", (0.0, 0.0))[1],
        chaos_min=damage.get("chaos", (0.0, 0.0))[0],
        chaos_max=damage.get("chaos", (0.0, 0.0))[1],
        implicit_lines=tuple(imp_lines),
        implicit_effects=imp_effects,
    )


def _parse_weapon_bases_from_lines(lines: list[str], cls_name: str) -> list[im.BaseItemDef]:
    """Parse all Priority-1 weapon bases (damage types, crit, APS, requirements, implicits)."""
    out: list[im.BaseItemDef] = []
    for name, raw in _split_weapon_records(lines, cls_name):
        out.append(_parse_weapon_record(name, raw, cls_name))
    return out


def _parse_ring_bases_from_lines(lines: list[str]) -> list[im.BaseItemDef]:
    """Parse Priority-1 ring bases from ``Rings.txt`` (token-per-line dump)."""
    idxs = [i for i, ln in enumerate(lines) if ln.startswith("Rings Item /")]
    if not idxs:
        return []
    start = idxs[-1] + 1
    end = len(lines)
    for i in range(start, len(lines)):
        if lines[i].startswith(("Show Crafting", "{{{")):
            end = i
            break
    sec = lines[start:end]
    name_re = re.compile(r"^(?:[A-Z][A-Za-z' -]*(?:Ring|Hoop|Signet)|Ring)$")
    starts = [(i, ln) for i, ln in enumerate(sec) if name_re.fullmatch(ln)]
    out: list[im.BaseItemDef] = []
    for k, (i, name) in enumerate(starts):
        j_end = starts[k + 1][0] if k + 1 < len(starts) else len(sec)
        body = [ln for ln in sec[i + 1 : j_end] if not ln.startswith("{{{")]
        req_lv = 1
        idx = 0
        if idx < len(body) and body[idx].startswith("Requires:"):
            m = re.match(r"Requires:\s*Level\s+(\d+)", body[idx])
            if m:
                req_lv = int(m.group(1))
                idx += 1
            elif idx + 1 < len(body) and (m2 := re.match(r"Level\s+(\d+)", body[idx + 1])):
                req_lv = int(m2.group(1))
                idx += 2
        raw = " ".join(body[idx:]).strip()
        if not raw:
            if name == "Ring":
                out.append(im.BaseItemDef("Ring", "Rings", 1))
            continue
        norm = _normalize_implicit_line(raw)
        imp_lines_list: list[str] = []
        if name in ("Dusk Ring", "Gloam Ring", "Penumbra Ring", "Tenebrous Ring"):
            for m in re.finditer(r"([+-]\d+)\s+(Prefix|Suffix) Modifiers? allowed", norm):
                imp_lines_list.append(
                    f"{m.group(1)} {m.group(2)} Modifier(s) allowed".replace(
                        "(s)", "s" if m.group(1) not in ("+1", "-1") else ""
                    )
                )
        else:
            imp_lines_list.append(norm)
        imp_lines = tuple(imp_lines_list)
        imp_effects: dict[str, float] = {}
        for ln in imp_lines:
            for ek, ev in _implicit_effects_from_line(ln).items():
                imp_effects[ek] = imp_effects.get(ek, 0.0) + float(ev)
        out.append(
            im.BaseItemDef(
                base_name=name,
                item_class="Rings",
                req_lv=req_lv,
                implicit_lines=imp_lines,
                implicit_effects=imp_effects,
            )
        )
    return out


def _clean_armour_base_name(raw_name: str) -> str:
    name = raw_name.strip()
    changed = True
    while changed:
        changed = False
        for pref in _BAD_BASE_PREFIXES:
            if name.startswith(pref):
                name = name[len(pref) :].strip()
                changed = True
    return name


@functools.lru_cache(maxsize=1)
def all_base_items() -> dict[str, im.BaseItemDef]:
    """Return a strictly local ``_UNIFIED_BASES`` map (NEVER mutates ``core.item_model.BASES``!)."""
    merged: dict[str, im.BaseItemDef] = dict(im.BASES)

    # Canonical extra PoE2 1.0 bases for campaign, uniques, and all weapon classes
    extra_bases = (
        im.BaseItemDef(
            "Unset Ring",
            "Rings",
            44,
            implicit_lines=("Grants 1 additional Skill Slot",),
            implicit_effects={"extra_skill_slots": 1.0},
        ),
        # Priority-1 `Rings.txt:1515-1547`: Amethyst Ring Req Lv20, Prismatic Ring Req Lv35 (local override only!)
        im.BaseItemDef(
            "Prismatic Ring",
            "Rings",
            35,
            implicit_lines=("+9% to all Elemental Resistances",),
            implicit_effects={"fire_res": 9.0, "cold_res": 9.0, "light_res": 9.0},
        ),
        im.BaseItemDef(
            "Amethyst Ring",
            "Rings",
            20,
            implicit_lines=("+11% to Chaos Resistance",),
            implicit_effects={"chaos_res": 11.0},
        ),
        im.BaseItemDef(
            "Sanctuary Sword",
            "One Hand Swords",
            10,
            req_str=11,
            req_dex=15,
            phys_min=10.0,
            phys_max=17.0,
            base_crit=5.0,
            base_aps=1.45,
        ),
        im.BaseItemDef("Anemic Flask", "Mana Flasks", 60),
        im.BaseItemDef("Topaz Charm", "Charms", 12),
        im.BaseItemDef("Twig Circlet", "Helmets", 1, base_es=15.0),
        im.BaseItemDef("Wicker Tiara", "Helmets", 10, req_int=17, base_es=29.0),
        im.BaseItemDef("Suede Bracers", "Gloves", 1, base_evasion=14.0),
        im.BaseItemDef("Gauze Wraps", "Gloves", 4, req_dex=6, req_int=6, base_evasion=9.0, base_es=6.0),
        im.BaseItemDef("Wrapped Sandals", "Boots", 1, base_evasion=18.0),
        # Priority-1 `Boots.txt:890-897`: Laced Boots = pure Evasion (47 EV, Req Lv11, 17 Dex)
        im.BaseItemDef("Laced Boots", "Boots", 11, req_dex=17, base_evasion=47.0),
        # Priority-1 PoB2-supported Amulets & Belts (`amulet.lua`, `belt.lua`)
        im.BaseItemDef(
            "Bloodstone Amulet",
            "Amulets",
            18,
            implicit_lines=("+35 to maximum Life",),
            implicit_effects={"life": 35.0},
        ),
        im.BaseItemDef(
            "Crimson Amulet",
            "Amulets",
            1,
            implicit_lines=("3 Life Regeneration per second",),
            implicit_effects={"life_regen_flat": 3.0},
        ),
        im.BaseItemDef(
            "Lapis Amulet",
            "Amulets",
            8,
            implicit_lines=("+14 to Intelligence",),
            implicit_effects={"int": 14.0},
        ),
        im.BaseItemDef(
            "Jade Amulet",
            "Amulets",
            8,
            implicit_lines=("+14 to Dexterity",),
            implicit_effects={"dex": 14.0},
        ),
        im.BaseItemDef(
            "Rawhide Belt",
            "Belts",
            1,
            implicit_lines=("Has 1 Charm Slot", "35% increased Life Recovery from Flasks"),
            implicit_effects={"life_flask_rec_pct": 35.0},
        ),
        im.BaseItemDef("Iron Ring", "Rings", 1),
        # Cross-class starter & endgame weapon bases so any custom BuildSpec works natively
        im.BaseItemDef("Crude Bow", "Bows", 1, phys_min=6.0, phys_max=10.0, base_crit=5.0, base_aps=1.20),
        im.BaseItemDef(
            "Gemini Bow", "Bows", 78, req_dex=180, phys_min=52.0, phys_max=96.0, base_crit=5.0, base_aps=1.20
        ),
        im.BaseItemDef("Makeshift Crossbow", "Crossbows", 1, phys_min=8.0, phys_max=14.0, base_crit=5.0, base_aps=1.60),
        im.BaseItemDef(
            "Wrapped Quarterstaff", "Quarterstaves", 1, phys_min=9.0, phys_max=15.0, base_crit=10.0, base_aps=1.40
        ),
        im.BaseItemDef(
            "Gothic Quarterstaff",
            "Quarterstaves",
            77,
            req_dex=98,
            req_int=98,
            phys_min=54.0,
            phys_max=90.0,
            base_crit=11.5,
            base_aps=1.40,
        ),
        im.BaseItemDef("Hardwood Spear", "Spears", 1, phys_min=7.0, phys_max=13.0, base_crit=5.0, base_aps=1.50),
        im.BaseItemDef("Wooden Club", "One Hand Maces", 1, phys_min=7.0, phys_max=12.0, base_crit=5.0, base_aps=1.45),
        im.BaseItemDef(
            "Felled Greatclub", "Two Hand Maces", 1, phys_min=13.0, phys_max=22.0, base_crit=5.0, base_aps=1.10
        ),
        im.BaseItemDef("Rusted Hatchet", "One Hand Axes", 1, phys_min=7.0, phys_max=13.0, base_crit=5.0, base_aps=1.45),
        im.BaseItemDef("Stone Axe", "Two Hand Axes", 1, phys_min=12.0, phys_max=23.0, base_crit=5.0, base_aps=1.20),
        im.BaseItemDef("Nailed Fist", "Claws", 1, phys_min=5.0, phys_max=11.0, base_crit=7.0, base_aps=1.60),
        im.BaseItemDef("Splintered Flail", "Flails", 1, phys_min=6.0, phys_max=12.0, base_crit=7.0, base_aps=1.40),
    )
    for b in extra_bases:
        merged[b.base_name] = b

    # Parse Priority-1 weapon bases (first record wins for duplicate names like Golden Blade/Montante/
    # Runemastered Vampiric Longsword) and override any stale/incomplete global `im.BASES` weapon entries.
    parsed_weapons: dict[str, im.BaseItemDef] = {}
    for cls_name, fn in _WEAPON_BASE_FILES.items():
        p = _P.POE2DB_DIR / fn
        if not p.exists():
            continue
        lines = [ln.strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        for bdef in _parse_weapon_bases_from_lines(lines, cls_name):
            if bdef.base_name not in parsed_weapons:
                parsed_weapons[bdef.base_name] = bdef
    merged.update(parsed_weapons)

    # Parse Priority-1 Ring bases from `Rings.txt` (duplicate Two-Stone Ring variants: first Fire+Cold wins).
    ring_txt = _P.POE2DB_DIR / "Rings.txt"
    if ring_txt.exists():
        ring_lines = [
            ln.strip() for ln in ring_txt.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()
        ]
        seen_rings: set[str] = set()
        for bdef in _parse_ring_bases_from_lines(ring_lines):
            if bdef.base_name in seen_rings:
                continue
            seen_rings.add(bdef.base_name)
            if bdef.base_name == "Prismatic Ring":
                bdef = im.BaseItemDef(
                    base_name="Prismatic Ring",
                    item_class="Rings",
                    req_lv=bdef.req_lv,
                    implicit_lines=("+9% to all Elemental Resistances",),
                    implicit_effects={"fire_res": 9.0, "cold_res": 9.0, "light_res": 9.0},
                )
            elif bdef.base_name == "Amethyst Ring":
                bdef = im.BaseItemDef(
                    base_name="Amethyst Ring",
                    item_class="Rings",
                    req_lv=bdef.req_lv,
                    implicit_lines=("+11% to Chaos Resistance",),
                    implicit_effects={"chaos_res": 11.0},
                )
            merged[bdef.base_name] = bdef

    # Parse complete Priority-1 Armour bases (ALL 6 archetypes: ar, ev, es, ar_ev, ev_es, ar_es) from PoE2DB dumps
    for cls_name, fn in _FULL_ARMOUR_TXT_FILES:
        p = _P.POE2DB_DIR / fn
        if not p.exists():
            continue
        lines = [ln.strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        for bdef in _parse_armour_bases_from_lines(lines, cls_name):
            merged.setdefault(bdef.base_name, bdef)

    # Fallback: supplemental `*_str_bases.txt` dumps (never default missing req_lv to 1!)
    for cls_name, fn in _ARMOUR_BASE_FILES:
        p = _P.POE2DB_DIR / fn
        if not p.exists():
            continue
        flat = " ".join(p.read_text(encoding="utf-8", errors="ignore").split())
        idx = flat.find("BaseItem /")
        if idx < 0:
            continue
        section = flat[idx + 12 : idx + 7000]
        for m in _ARM_BLOCK_RE.finditer(section):
            ar = float(m.group(2) or 0.0)
            ev = float(m.group(3) or 0.0)
            es = float(m.group(4) or 0.0)
            if ar == 0.0 and ev == 0.0 and es == 0.0:
                continue
            bname = _clean_armour_base_name(m.group(1))
            if not bname or len(bname) < 4 or bname in merged or any(ch.isdigit() for ch in bname):
                continue
            ms_pen = float(m.group(5)) * 100.0 if m.group(5) else 0.0
            merged[bname] = im.BaseItemDef(
                base_name=bname,
                item_class=cls_name,
                req_lv=int(m.group(6)),
                req_str=int(m.group(7) or 0),
                req_dex=int(m.group(8) or 0),
                req_int=int(m.group(9) or 0),
                base_armour=ar,
                base_evasion=ev,
                base_es=es,
                base_ms_pen=ms_pen,
            )

    # Priority-1 flask / charm bases (local overrides — fix stale global `Gargantuan Mana Flask` req Lv49 -> 40).
    flask_charm_bases = (
        im.BaseItemDef("Lesser Life Flask", "Life Flasks", 1),
        im.BaseItemDef("Medium Life Flask", "Life Flasks", 4),
        im.BaseItemDef("Greater Life Flask", "Life Flasks", 10),
        im.BaseItemDef("Giant Life Flask", "Life Flasks", 23),
        im.BaseItemDef("Gargantuan Life Flask", "Life Flasks", 40),
        im.BaseItemDef("Transcendent Life Flask", "Life Flasks", 50),
        im.BaseItemDef("Ultimate Life Flask", "Life Flasks", 60),
        im.BaseItemDef("Lesser Mana Flask", "Mana Flasks", 1),
        im.BaseItemDef("Medium Mana Flask", "Mana Flasks", 4),
        im.BaseItemDef("Greater Mana Flask", "Mana Flasks", 10),
        im.BaseItemDef("Giant Mana Flask", "Mana Flasks", 23),
        im.BaseItemDef("Gargantuan Mana Flask", "Mana Flasks", 40),
        im.BaseItemDef("Transcendent Mana Flask", "Mana Flasks", 50),
        im.BaseItemDef("Ultimate Mana Flask", "Mana Flasks", 60),
        im.BaseItemDef(
            "Anemic Flask",
            "Mana Flasks",
            60,
            implicit_lines=("No Mana Recovery",),
            implicit_effects={"no_mana_recovery": 1.0},
        ),
        im.BaseItemDef(
            "Thawing Charm",
            "Charms",
            12,
            implicit_lines=("Used when you become Frozen",),
            implicit_effects={"charm_used_when_frozen": 1.0},
        ),
        im.BaseItemDef(
            "Stone Charm",
            "Charms",
            8,
            implicit_lines=("Used when you become Stunned",),
            implicit_effects={"charm_used_when_stunned": 1.0},
        ),
        im.BaseItemDef(
            "Staunching Charm",
            "Charms",
            18,
            implicit_lines=("Used when you start Bleeding",),
            implicit_effects={"charm_used_when_bleeding": 1.0},
        ),
        im.BaseItemDef(
            "Topaz Charm",
            "Charms",
            12,
            implicit_lines=("Used when you take Lightning damage from a Hit",),
            implicit_effects={"charm_used_when_lightning_hit": 1.0},
        ),
    )
    for bdef in flask_charm_bases:
        merged[bdef.base_name] = bdef

    # Merge all 1,800 PoE2 1.0+ bases from `data/poe2db_1.0/bases_1.0.json` without overriding explicit
    # local `extra_bases` / Ring / Flask overrides (never mutating `im.BASES`).
    _reconciled_101_body_armours = frozenset(
        {
            "Conqueror Plate",
            "Runeforged Conqueror Plate",
            "Belted Coat",
            "Runeforged Belted Coat",
            "Arcane Raiment",
            "Runeforged Arcane Raiment",
            "Glorious Plate",
            "Runeforged Glorious Plate",
            "Exquisite Vest",
            "Runeforged Exquisite Vest",
            "Havoc Raiment",
            "Runeforged Havoc Raiment",
            "Corvus Mantle",
            "Runeforged Corvus Mantle",
            "Tournament Mail",
            "Runeforged Tournament Mail",
            "Umbral Garb",
            "Runeforged Umbral Garb",
            "Heroic Armour",
            "Runeforged Heroic Armour",
            "Revered Vestments",
            "Runeforged Revered Vestments",
            "Reckoner Jacket",
            "Runeforged Reckoner Jacket",
        }
    )
    bases_json = _P.POE2DB_DIR / "bases_1.0.json"
    if bases_json.exists():
        raw_bases = json.loads(bases_json.read_text(encoding="utf-8"))
        bmap = raw_bases.get("bases", raw_bases) if isinstance(raw_bases, Mapping) else {}
        for bname, rec in bmap.items():
            if not isinstance(rec, Mapping):
                continue
            if bname in merged:
                upd_kw: dict[str, Any] = {}
                if bname in _reconciled_101_body_armours:
                    upd_kw.update(
                        {
                            "req_str": int(rec.get("req_str", 0) or 0),
                            "req_dex": int(rec.get("req_dex", 0) or 0),
                            "req_int": int(rec.get("req_int", 0) or 0),
                        }
                    )
                    if bname == "Runeforged Exquisite Vest":
                        upd_kw["base_evasion"] = float(rec.get("base_evasion", 0.0) or 0.0)
                        upd_kw["base_es"] = float(rec.get("base_es", 0.0) or 0.0)
                cur_b = merged[bname]
                for _min_k, _max_k in (
                    ("cold_min", "cold_max"),
                    ("fire_min", "fire_max"),
                    ("lightning_min", "lightning_max"),
                    ("chaos_min", "chaos_max"),
                ):
                    _rmax = float(rec.get(_max_k, 0.0) or 0.0)
                    if _rmax > 0.0 and float(getattr(cur_b, _max_k, 0.0) or 0.0) <= 0.0:
                        upd_kw[_min_k] = float(rec.get(_min_k, 0.0) or 0.0)
                        upd_kw[_max_k] = _rmax
                if upd_kw:
                    merged[bname] = replace(cur_b, **upd_kw)
                continue
            raw_imps = rec.get("implicit_lines") or ()
            if any("{variant:" in str(ln) or "Modifier allowed" in str(ln) for ln in raw_imps):
                continue
            imp_lines_out: list[str] = []
            imp_eff: dict[str, float] = {}
            for raw_ln in raw_imps:
                if not raw_ln or _is_raw_ggpk_hidden_implicit(str(raw_ln)):
                    continue
                mid_ln = _RANGE_PAREN_RE.sub(
                    lambda m: _fmt_num((float(m.group(1)) + float(m.group(2))) / 2.0),
                    str(raw_ln).strip(),
                )
                imp_lines_out.append(mid_ln)
                loc_tmp: dict[str, float] = {}
                glob_tmp: dict[str, float] = {}
                try:
                    im.parse_mod_line(mid_ln, False, False, loc_tmp, glob_tmp)
                    for ek, ev in glob_tmp.items():
                        imp_eff[ek] = imp_eff.get(ek, 0.0) + float(ev)
                except ValueError:
                    for ek, ev in _implicit_effects_from_line(mid_ln).items():
                        imp_eff[ek] = imp_eff.get(ek, 0.0) + float(ev)
            merged[str(bname)] = im.BaseItemDef(
                base_name=str(rec.get("name") or bname),
                item_class=str(rec.get("item_class") or ""),
                req_lv=int(rec.get("req_lv", 0) or 0),
                req_str=int(rec.get("req_str", 0) or 0),
                req_dex=int(rec.get("req_dex", 0) or 0),
                req_int=int(rec.get("req_int", 0) or 0),
                base_armour=float(rec.get("base_armour", 0.0) or 0.0),
                base_evasion=float(rec.get("base_evasion", 0.0) or 0.0),
                base_es=float(rec.get("base_es", 0.0) or 0.0),
                base_block=float(rec.get("base_block", 0.0) or 0.0),
                base_ms_pen=float(rec.get("base_ms_pen", 0.0) or 0.0),
                phys_min=float(rec.get("phys_min", 0.0) or 0.0),
                phys_max=float(rec.get("phys_max", 0.0) or 0.0),
                base_crit=float(rec.get("base_crit", 0.0) or 0.0),
                base_aps=float(rec.get("base_aps", 0.0) or 0.0),
                cold_min=float(rec.get("cold_min", 0.0) or 0.0),
                cold_max=float(rec.get("cold_max", 0.0) or 0.0),
                fire_min=float(rec.get("fire_min", 0.0) or 0.0),
                fire_max=float(rec.get("fire_max", 0.0) or 0.0),
                lightning_min=float(rec.get("lightning_min", 0.0) or 0.0),
                lightning_max=float(rec.get("lightning_max", 0.0) or 0.0),
                chaos_min=float(rec.get("chaos_min", 0.0) or 0.0),
                chaos_max=float(rec.get("chaos_max", 0.0) or 0.0),
                implicit_lines=tuple(imp_lines_out),
                implicit_effects=imp_eff,
            )

    # Apply non-real/internal base filter AFTER merging ALL base sources
    # (prevents Dusk Ring / Gloam Ring from leaking via Rings.txt).
    # Keep Priority-1 PoE2 1.0.1 `Fists of Stone` (`Caged_Mammoth.txt:209-223`, `Version_1.0.1.txt:207`)
    # in `all_base_items()` (Req Lv 1, 0 Armour/EV/ES, Gloves) while keeping it excluded from rare `gear_synth`.
    _dropped_base_names = frozenset({"Energy Blade", "Runeforged Fists of Stone"})
    merged = {
        bname: bdef
        for bname, bdef in merged.items()
        if bname not in _dropped_base_names
        and not any(
            ("{variant:" in ln or "Modifier allowed" in ln or "Modifiers allowed" in ln) for ln in bdef.implicit_lines
        )
    }
    merged["Fists of Stone"] = im.BaseItemDef(
        base_name="Fists of Stone",
        item_class="Gloves",
        req_lv=1,
        req_str=0,
        req_dex=0,
        req_int=0,
        base_armour=0.0,
        base_evasion=0.0,
        base_es=0.0,
        base_block=0.0,
        base_ms_pen=0.0,
        implicit_lines=(
            "Has +3 to Evasion Rating per 2 player levels",
            "Has +1 to maximum Energy Shield per 2 player levels",
        ),
        implicit_effects={},
    )
    return merged


def get_base_def(base_name: str) -> im.BaseItemDef:
    """Look up a ``BaseItemDef`` from the strictly local unified base catalog."""
    bases = all_base_items()
    if base_name not in bases:
        raise KeyError(f"Unknown base item {base_name!r}")
    return bases[base_name]


def _clone_literal_item(x: im.LiteralItem) -> im.LiteralItem:
    """Fast mutable clone of a cached ``LiteralItem`` (shares immutable frozen ``ValidatedAffix`` rows)."""
    return im.LiteralItem(
        slot=x.slot,
        rarity=x.rarity,
        name=x.name,
        base_name=x.base_name,
        ilvl=x.ilvl,
        quality=x.quality,
        affixes=list(x.affixes),
        unique_lines=list(x.unique_lines),
        augments=list(x.augments),
        computed_local=dict(x.computed_local),
        computed_global=dict(x.computed_global),
        req_lv=x.req_lv,
        req_str=x.req_str,
        req_dex=x.req_dex,
        req_int=x.req_int,
        anoint_node=x.anoint_node,
        anoint_name=x.anoint_name,
        implicit_lines_override=x.implicit_lines_override,
        implicit_effects_override=(
            dict(x.implicit_effects_override) if x.implicit_effects_override is not None else None
        ),
        notes=x.notes,
        corrupted=x.corrupted,
    )


_RE_UNIFIED_INC_AMOUNT = re.compile(r"^(\d+(?:\.\d+)?)% increased Amount Recovered$")
_RE_UNIFIED_CHARGES_PER_SEC = re.compile(r"^Gains? (\d+(?:\.\d+)?) Charges per Second$")
_RE_UNIFIED_ORO_IGNITE = re.compile(
    r"^Hits with this Weapon always Ignite targets that are on Full Life$", re.IGNORECASE
)
_RE_UNIFIED_ORO_EXTRA_FIRE = re.compile(
    r"^Gain (\d+(?:\.\d+)?)% of Damage as Extra Fire Damage per Sacrificial Flame$", re.IGNORECASE
)
_RE_UNIFIED_ORO_FRENZY = re.compile(
    r"^Gain (\d+) Frenzy Charges? every (\d+(?:\.\d+)?) seconds? while at maximum Sacrificial Flame$",
    re.IGNORECASE,
)


def _parse_unified_mod_line(
    line: str,
    is_weapon: bool,
    is_armour: bool,
    loc: dict[str, float],
    glob: dict[str, float],
) -> None:
    """Parse one explicit line of a unified-catalog item (flask/charm/Bejewelled/Oro's additions first)."""
    s = line.strip()
    if not s:
        return
    if s == "Instant Recovery":
        glob["instant_life_flask"] = 1.0
        return
    if m := _RE_UNIFIED_INC_AMOUNT.fullmatch(s):
        glob["flask_inc_amount_pct"] = glob.get("flask_inc_amount_pct", 0.0) + float(m.group(1))
        return
    if m := _RE_UNIFIED_CHARGES_PER_SEC.fullmatch(s):
        glob["flask_charges_per_second"] = glob.get("flask_charges_per_second", 0.0) + float(m.group(1))
        return
    if s == "Bejewelled":
        glob["bejewelled"] = 1.0
        return
    if _RE_UNIFIED_ORO_IGNITE.fullmatch(s):
        glob["always_ignite_full_life"] = 1.0
        return
    if m := _RE_UNIFIED_ORO_EXTRA_FIRE.fullmatch(s):
        glob["extra_fire_per_sacrificial_flame_pct"] = glob.get("extra_fire_per_sacrificial_flame_pct", 0.0) + float(
            m.group(1)
        )
        return
    if m := _RE_UNIFIED_ORO_FRENZY.fullmatch(s):
        glob["frenzy_per_sec_at_max_sacrificial_flame"] = glob.get("frenzy_per_sec_at_max_sacrificial_flame", 0.0) + (
            float(m.group(1)) / max(1.0, float(m.group(2)))
        )
        return
    im.parse_mod_line(s, is_weapon, is_armour, loc, glob)


def finalize_unified_item(
    item: im.LiteralItem,
    *,
    base_def: im.BaseItemDef | None = None,
    req_lv_override: int | None = None,
    can_use_bonded: bool = False,
) -> im.LiteralItem:
    """Finalize any ``LiteralItem`` without ever mutating global ``core.item_model.BASES``.

    Routes to the upgraded global ``im.finalize_item(..., enforce_ordinary_socket_cap=True)`` when the catalog base is
    the exact unchanged ``im.BASES`` object; otherwise mirrors that implementation locally with catalog base data
    (elemental weapon bases, ring/flask overrides, Bejewelled augment ban, etc.).
    """
    prev_ilvl = int(item.ilvl)
    catalog_base = base_def if base_def is not None else get_base_def(item.base_name)
    explicit_lines = item.all_explicit_lines()
    needs_local_special = any(ln.strip() in ("Corrupted", "Sanctified", "Bejewelled") for ln in explicit_lines)
    if catalog_base is im.BASES.get(item.base_name) and not needs_local_special:
        im.finalize_item(
            item,
            req_lv_override=req_lv_override,
            enforce_ordinary_socket_cap=True,
            can_use_bonded=can_use_bonded,
        )
        item.ilvl = max(prev_ilvl, int(item.ilvl))
        return item

    base = catalog_base
    is_weapon = base.item_class in im.WEAPON_CLASSES
    is_armour = base.item_class in im.ARMOUR_CLASSES or base.item_class == "Bucklers"

    if item.rarity == "Rare":
        for a in item.affixes:
            im.validate_mod_table_for_base(a.table, base)
        p_cnt = sum(1 for a in item.affixes if a.gen == "P")
        s_cnt = sum(1 for a in item.affixes if a.gen == "S")
        max_p = 2 if base.item_class == "Jewels" else 3
        max_s = 2 if base.item_class == "Jewels" else 3
        if p_cnt > max_p or s_cnt > max_s:
            raise ValueError(f"{item.name} ({item.base_name}): illegal affix counts {p_cnt}P/{s_cnt}S")
        if base.item_class == "Jewels" and len(item.affixes) > 3:
            raise ValueError(f"Publishability rule: rare jewel {item.name} must have <= 3 mods")
        seen_fams: set[str] = set()
        for a in item.affixes:
            for f in a.families:
                if f in seen_fams:
                    raise ValueError(f"{item.name}: duplicate ModFamily {f!r}")
                seen_fams.add(f)
        item.ilvl = max([prev_ilvl, base.req_lv] + [a.level for a in item.affixes])

    item.req_lv = int(req_lv_override) if req_lv_override is not None else int(base.req_lv)
    item.req_str = int(base.req_str)
    item.req_dex = int(base.req_dex)
    item.req_int = int(base.req_int)

    loc: dict[str, float] = {}
    imp_eff = item.implicit_effects_override if item.implicit_effects_override is not None else base.implicit_effects
    glob: dict[str, float] = {k: float(v) for k, v in imp_eff.items()}
    for ln in explicit_lines:
        _parse_unified_mod_line(ln, is_weapon, is_armour, loc, glob)
    for ln in item.corrupted_implicit_lines:
        _parse_unified_mod_line(ln, is_weapon, is_armour, loc, glob)

    if glob.get("no_attr_requirements", 0.0) > 0.0:
        item.req_str = 0
        item.req_dex = 0
        item.req_int = 0
    else:
        if glob.get("str_req_flat", 0.0) != 0.0:
            item.req_str = max(0, item.req_str + round(glob["str_req_flat"]))
        if glob.get("dex_req_flat", 0.0) != 0.0:
            item.req_dex = max(0, item.req_dex + round(glob["dex_req_flat"]))
        if glob.get("int_req_flat", 0.0) != 0.0:
            item.req_int = max(0, item.req_int + round(glob["int_req_flat"]))
        if glob.get("attr_req_inc_pct", 0.0) != 0.0:
            req_mult = max(0.0, 1.0 + glob["attr_req_inc_pct"] / 100.0)
            item.req_str = math.floor(item.req_str * req_mult + 1e-9)
            item.req_dex = math.floor(item.req_dex * req_mult + 1e-9)
            item.req_int = math.floor(item.req_int * req_mult + 1e-9)
        if glob.get("str_req_inc_pct", 0.0) != 0.0:
            item.req_str = math.floor(item.req_str * max(0.0, 1.0 + glob["str_req_inc_pct"] / 100.0) + 1e-9)
        if glob.get("dex_req_inc_pct", 0.0) != 0.0:
            item.req_dex = math.floor(item.req_dex * max(0.0, 1.0 + glob["dex_req_inc_pct"] / 100.0) + 1e-9)
        if glob.get("int_req_inc_pct", 0.0) != 0.0:
            item.req_int = math.floor(item.req_int * max(0.0, 1.0 + glob["int_req_inc_pct"] / 100.0) + 1e-9)

    explicit_corrupted = any(ln.strip() in ("Corrupted", "Sanctified") for ln in explicit_lines)
    explicit_sanctified = any(ln.strip() == "Sanctified" for ln in explicit_lines)
    item.is_corrupted = bool(item.is_corrupted or item.corrupted or explicit_corrupted)
    item.is_sanctified = bool(item.is_sanctified or explicit_sanctified)
    effective_corrupted = bool(item.is_corrupted or item.is_sanctified)
    bejewelled = glob.get("bejewelled", 0.0) > 0.0

    only_soul_cores = glob.get("only_soul_cores", 0.0) > 0.0
    max_sock_override = max(
        int(glob.get("augment_socket_override", 0.0) or 0.0),
        int(glob.get("socket_count", 0.0) or 0.0),
    )
    if max_sock_override <= 0:
        low_nm = item.name.lower()
        if "atziri's splendour" in low_nm or "atziri's splendor" in low_nm:
            max_sock_override = 6
        elif "morior invictus" in low_nm:
            max_sock_override = max(4, int(glob.get("morior_socket_count", 0.0) or 0.0))
        elif "darkness enthroned" in low_nm:
            max_sock_override = 2
    sock_caps = val.get_augment_socket_caps(
        base.item_class,
        item.slot,
        explicit_socket_override=max_sock_override if max_sock_override > 0 else None,
        base_name=base.base_name,
        is_bejewelled=bejewelled,
    )
    if bejewelled:
        if item.augments:
            raise ValueError(f"{item.name} ({base.base_name}): Bejewelled items cannot gain Augment Sockets")
    elif sock_caps is not None:
        ordinary_sock_cap, _, hard_sock_cap = sock_caps
        if len(item.augments) > hard_sock_cap:
            raise ValueError(
                f"{item.name} ({base.item_class}): has {len(item.augments)} augments, "
                f"exceeding socket cap {hard_sock_cap}"
            )
        if not effective_corrupted and len(item.augments) > ordinary_sock_cap:
            raise ValueError(
                f"{item.name} ({base.item_class}): has {len(item.augments)} augments, exceeding ordinary socket cap "
                f"{ordinary_sock_cap} (uncorrupted item)"
            )

    additional_slot_types = im.parse_additional_augment_slot_types(explicit_lines)
    eff_can_use_bonded = bool(can_use_bonded or glob.get("socketed_idols_use_bonded_modifiers", 0.0) > 0.0)
    if eff_can_use_bonded and item.augments:
        glob["_bonded_applied"] = 1.0
    _AUG_EFF_KEYS = ("socketed_augment_effect_pct", "soul_core_effect_pct", "socketed_rune_effect_pct")
    _resolved_augs: list[tuple[str, Any]] = []
    _aug_eff_totals: dict[str, float] = {k: float(glob.get(k, 0.0) or 0.0) for k in _AUG_EFF_KEYS}
    for aug_key in item.augments:
        im.validate_augment_slot_compatibility(
            aug_key,
            base.item_class,
            additional_slot_types=additional_slot_types,
            item_name=item.name,
        )
        aug = im._resolve_augment(aug_key)
        if aug is None:
            raise KeyError(f"Unknown augment: {aug_key!r}")
        if (
            only_soul_cores
            and aug.aug_type != "SoulCore"
            and (aug.aug_type or ("soul core" not in aug.name.lower() and "soul core" not in aug_key.lower()))
        ):
            raise ValueError(f"{item.name}: Only Soul Cores can be Socketed in this item (got {aug_key!r})")
        for ek in _AUG_EFF_KEYS:
            if ek in aug.effects:
                _aug_eff_totals[ek] += float(aug.effects[ek])
        _resolved_augs.append((aug_key, aug))
    for aug_key, aug in _resolved_augs:
        eff_glob = {ek: _aug_eff_totals[ek] - float(aug.effects.get(ek, 0.0) or 0.0) for ek in _AUG_EFF_KEYS}
        eff_mult, _ = im.compute_augment_effect_mult(aug_key, aug.name, eff_glob, aug_type=aug.aug_type)
        for k, raw_v in aug.effects.items():
            v = float(math.floor(raw_v * eff_mult + 1e-9)) if eff_mult != 1.0 else float(raw_v)
            if k in (
                "local_phys_pct",
                "local_ele_pct",
                "local_fire_pct",
                "local_cold_pct",
                "local_light_pct",
                "local_ar_pct",
                "local_ev_pct",
                "local_es_pct",
                "local_aps_pct",
                "local_crit_flat",
                "local_crit_pct",
                "local_ar_flat",
                "local_ev_flat",
                "local_es_flat",
            ) or (k.startswith("local_") and k.endswith(("_min", "_max"))):
                lk = k[len("local_") :]
                loc[lk] = loc.get(lk, 0.0) + v
            else:
                glob[k] = glob.get(k, 0.0) + v
        if eff_can_use_bonded and aug.bonded_lines:
            for bl in aug.bonded_lines:
                try:
                    ops = im._parse_mod_line_ops(bl, bool(is_weapon), bool(is_armour))
                except ValueError:
                    continue
                for is_glob, op, k, raw_v in ops:
                    target = glob if is_glob else loc
                    if op == 0:
                        v = float(math.floor(raw_v * eff_mult + 1e-9)) if eff_mult != 1.0 else float(raw_v)
                        target[k] = target.get(k, 0.0) + v
                    elif op == 1:
                        target[k] = float(raw_v)
                    else:
                        v = float(math.floor(raw_v * eff_mult + 1e-9)) if eff_mult != 1.0 else float(raw_v)
                        target[k] = max(target.get(k, 0.0), v)

    n_sock = len(item.augments)
    if n_sock > 0:
        if (per_sock_rarity := glob.get("item_rarity_per_socket", 0.0)) != 0.0:
            glob["item_rarity"] = glob.get("item_rarity", 0.0) + per_sock_rarity * n_sock
        _per_socket_targets: dict[str, tuple[str, ...]] = {
            "item_rarity_per_socket": ("item_rarity",),
            "all_attrs_per_socket": ("str", "dex", "int"),
            "all_ele_res_per_socket": ("fire_res", "cold_res", "light_res"),
            "life_per_socket": ("flat_life",),
            "mana_per_socket": ("flat_mana",),
            "chaos_res_per_socket": ("chaos_res",),
            "global_def_pct_per_socket": ("inc_armour", "inc_evasion", "inc_es"),
            "life_regen_per_socket": ("life_regen_flat",),
            "reduced_crit_taken_per_socket": ("reduced_crit_dmg_taken",),
            "spirit_per_socket": ("spirit",),
            "stun_thresh_per_socket": ("stun_threshold_flat",),
        }
        for k in list(glob.keys()):
            if k.startswith("_"):
                continue
            if k.endswith("_per_socket") and k != "item_rarity_per_socket":
                targets = _per_socket_targets.get(k, (k[: -len("_per_socket")],))
                for base_k in targets:
                    glob[base_k] = glob.get(base_k, 0.0) + glob[k] * n_sock

    q_mult = 1.0 + item.quality / 100.0
    comp_loc: dict[str, float] = {}
    if is_weapon:
        # Priority-1 PoB2 `Item.lua:2760-2785` + `ModParser.lua:3666`:
        # - Weapon Quality (`q_mult`) applies strictly to Physical base weapon damage (NOT innate Fire/Cold/Light/Chaos).
        # - Local weapon `% increased Elemental Damage` (`ele_pct` + per-elem) scales innate Fire/Cold/Light (NOT Phys/Chaos).
        # - Guard base cold/fire split so bases that already bake the split (e.g. Crone Knife) are never double-converted.
        base_cold_frac = (
            max(0.0, min(1.0, glob.get("base_dmg_to_cold_pct", 0.0) / 100.0)) if base.cold_max <= 0.0 else 0.0
        )
        base_fire_frac = (
            max(0.0, min(1.0 - base_cold_frac, glob.get("base_dmg_to_fire_pct", 0.0) / 100.0))
            if base.fire_max <= 0.0
            else 0.0
        )
        eff_base_pmin = base.phys_min * (1.0 - base_cold_frac - base_fire_frac)
        eff_base_pmax = base.phys_max * (1.0 - base_cold_frac - base_fire_frac)
        eff_base_cmin = base.cold_min + base.phys_min * base_cold_frac
        eff_base_cmax = base.cold_max + base.phys_max * base_cold_frac
        eff_base_fmin = base.fire_min + base.phys_min * base_fire_frac
        eff_base_fmax = base.fire_max + base.phys_max * base_fire_frac
        if glob.get("no_phys_dmg", 0.0) > 0.0:
            pmin, pmax = 0.0, 0.0
        else:
            pmin = (eff_base_pmin + loc.get("phys_min", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
            pmax = (eff_base_pmax + loc.get("phys_max", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        ele_pct = loc.get("ele_pct", 0.0)
        c_mult = max(0.0, 1.0 + (ele_pct + loc.get("cold_pct", 0.0)) / 100.0)
        f_mult = max(0.0, 1.0 + (ele_pct + loc.get("fire_pct", 0.0)) / 100.0)
        l_mult = max(0.0, 1.0 + (ele_pct + loc.get("light_pct", 0.0)) / 100.0)

        def _pob_round_ep(val: float) -> float:
            return float(math.floor(val + 0.5)) if val > 0.0 else 0.0

        cmin = _pob_round_ep((eff_base_cmin + loc.get("cold_min", 0.0)) * c_mult)
        cmax = _pob_round_ep((eff_base_cmax + loc.get("cold_max", 0.0)) * c_mult)
        fmin = _pob_round_ep((eff_base_fmin + loc.get("fire_min", 0.0)) * f_mult)
        fmax = _pob_round_ep((eff_base_fmax + loc.get("fire_max", 0.0)) * f_mult)
        lmin = _pob_round_ep((base.lightning_min + loc.get("light_min", 0.0)) * l_mult)
        lmax = _pob_round_ep((base.lightning_max + loc.get("light_max", 0.0)) * l_mult)
        chmin = _pob_round_ep(base.chaos_min + loc.get("chaos_min", 0.0))
        chmax = _pob_round_ep(base.chaos_max + loc.get("chaos_max", 0.0))
        aps = base.base_aps * (1.0 + loc.get("aps_pct", 0.0) / 100.0)
        crit = (base.base_crit + loc.get("crit_flat", 0.0)) * (1.0 + loc.get("crit_pct", 0.0) / 100.0)
        pdps = 0.5 * (pmin + pmax) * aps
        edps = 0.5 * (cmin + cmax + fmin + fmax + lmin + lmax) * aps
        cdps = 0.5 * (chmin + chmax) * aps
        comp_loc.update(
            {
                "phys_min": round(pmin, 1),
                "phys_max": round(pmax, 1),
                "cold_min": cmin,
                "cold_max": cmax,
                "fire_min": fmin,
                "fire_max": fmax,
                "light_min": lmin,
                "light_max": lmax,
                "chaos_min": chmin,
                "chaos_max": chmax,
                "aps": round(aps, 3),
                "crit_chance": round(crit, 2),
                "pdps": round(pdps, 1),
                "edps": round(edps, 1),
                "cdps": round(cdps, 1),
                "total_dps": round(pdps + edps + cdps, 1),
            }
        )
    if is_armour:
        ar = (base.base_armour + loc.get("ar_flat", 0.0)) * (1.0 + loc.get("ar_pct", 0.0) / 100.0) * q_mult
        ev = (base.base_evasion + loc.get("ev_flat", 0.0)) * (1.0 + loc.get("ev_pct", 0.0) / 100.0) * q_mult
        es = (base.base_es + loc.get("es_flat", 0.0)) * (1.0 + loc.get("es_pct", 0.0) / 100.0) * q_mult
        blk = base.base_block
        if base.item_class in im.SHIELD_CLASSES and glob.get("inc_block", 0.0) != 0.0:
            # Priority-1 `Redblade_Banner.txt:103`: `% increased Block chance` on Shields/Bucklers is LOCAL (`local block chance +%`).
            loc_blk_pct = float(glob.pop("inc_block", 0.0))
            blk = float(math.floor(base.base_block * max(0.0, 1.0 + loc_blk_pct / 100.0) + 0.5))
        comp_loc.update(
            {
                "armour": round(ar, 1),
                "evasion": round(ev, 1),
                "es": round(es, 1),
                "block": blk,
                "ms_pen": base.base_ms_pen,
            }
        )
    if base.item_class == "Mana Flasks" and glob.get("laviangas_spirits", 0.0) > 0.0:
        red_pct = glob.get("flask_reduced_amount_pct", 75.0)
        base_mps = 185.0 * (1.0 - red_pct / 100.0) * q_mult / 2.0
        comp_loc["laviangas_base_mps"] = round(base_mps, 4)
        glob["laviangas_base_mps"] = round(base_mps, 4)
    item.computed_local = comp_loc
    item.computed_global = glob
    return item


def _weapon_base_avg_hit_dps(b: im.BaseItemDef) -> float:
    """Ranking score: average damage across all 5 damage types * APS * (1 + crit%)."""
    avg_dmg = 0.5 * (
        (b.phys_min + b.phys_max)
        + (b.cold_min + b.cold_max)
        + (b.fire_min + b.fire_max)
        + (b.lightning_min + b.lightning_max)
        + (b.chaos_min + b.chaos_max)
    )
    crit_mult = 1.0 + float(b.base_crit) / 100.0
    return avg_dmg * float(b.base_aps) * crit_mult


@functools.lru_cache(maxsize=128)
def _legal_weapon_bases_cached(
    weapon_classes: tuple[str, ...],
    max_ilvl: int,
    min_req_lv: int = 0,
) -> tuple[im.BaseItemDef, ...]:
    allowed = set(weapon_classes)
    bases = [
        b
        for b in all_base_items().values()
        if b.item_class in allowed
        and b.req_lv <= max_ilvl
        and b.base_name not in POB2_UNSUPPORTED_BASES
        and not b.base_name.startswith(("Runeforged ", "Runemastered "))
    ]
    if min_req_lv > 0:
        filtered: list[im.BaseItemDef] = []
        for cls in sorted(allowed):
            cls_bases = [b for b in bases if b.item_class == cls]
            high_lv = [b for b in cls_bases if b.req_lv >= min_req_lv]
            filtered.extend(high_lv if high_lv else cls_bases)
        bases = filtered
    bases.sort(key=lambda b: (_weapon_base_avg_hit_dps(b), b.req_lv, b.base_name), reverse=True)
    return tuple(bases)


def legal_weapon_bases(
    weapon_classes: Sequence[str],
    max_ilvl: int,
    *,
    stage: StageSpec | None = None,
    tier: str | None = None,
) -> list[im.BaseItemDef]:
    """Return all Priority-1 weapon bases in ``weapon_classes`` with ``req_lv <= max_ilvl``, best DPS first.

    For ``stage.tier`` / ``tier`` in ``("late", "chase")``, excludes low-level campaign bases with
    ``req_lv < 45`` when higher-level bases exist for that weapon class.
    """
    eff_tier = str(tier if tier is not None else (stage.tier if stage is not None else "")).strip().lower()
    min_req_lv = 45 if eff_tier in ("late", "chase") else 0
    key = tuple(sorted({str(c) for c in weapon_classes}))
    return list(_legal_weapon_bases_cached(key, int(max_ilvl), min_req_lv))


_SLOT_TO_ITEM_CLASS: Mapping[str, str] = {
    "BodyArmour": "Body Armours",
    "BodyArmour1": "Body Armours",
    "Helm": "Helmets",
    "Helm1": "Helmets",
    "Helmet": "Helmets",
    "Gloves": "Gloves",
    "Gloves1": "Gloves",
    "Boots": "Boots",
    "Boots1": "Boots",
    "Amulet": "Amulets",
    "Amulet1": "Amulets",
    "Ring1": "Rings",
    "Ring2": "Rings",
    "Belt": "Belts",
    "Belt1": "Belts",
}


def _archetype_matches(b: im.BaseItemDef, archetype: str) -> bool:
    a = archetype.lower()
    if a == "ar":
        return b.base_armour > 0 and b.base_evasion == 0 and b.base_es == 0
    if a == "ev":
        return b.base_evasion > 0 and b.base_armour == 0 and b.base_es == 0
    if a == "es":
        return b.base_es > 0 and b.base_armour == 0 and b.base_evasion == 0
    if a == "ev_es":
        return b.base_evasion > 0 and b.base_es > 0
    if a == "ar_ev":
        return b.base_armour > 0 and b.base_evasion > 0
    if a == "ar_es":
        return b.base_armour > 0 and b.base_es > 0
    return True


def _base_def_tag(b: im.BaseItemDef) -> str:
    parts: list[str] = []
    if b.base_armour > 0:
        parts.append("str")
    if b.base_evasion > 0:
        parts.append("dex")
    if b.base_es > 0:
        parts.append("int")
    return "_".join(parts)


@functools.lru_cache(maxsize=512)
def _has_mod_table_cached(cls: str, tag: str) -> bool:
    if cls in ("Daggers", "Two Hand Swords", "One Hand Swords", "Amulets", "Rings", "Belts"):
        return True
    return bool(tag) and (_P.MODS_DIR / f"{cls.replace(' ', '_')}_{tag}.json").exists()


def _has_mod_table(b: im.BaseItemDef) -> bool:
    return _has_mod_table_cached(b.item_class, _base_def_tag(b))


@functools.lru_cache(maxsize=256)
def _legal_armour_bases_cached(slot: str, archetype: str, max_ilvl: int) -> tuple[im.BaseItemDef, ...]:
    cls = _SLOT_TO_ITEM_CLASS.get(slot, slot)
    all_for_slot = [
        b
        for b in all_base_items().values()
        if b.item_class == cls
        and b.req_lv <= max_ilvl
        and b.base_name not in POB2_UNSUPPORTED_BASES
        and not b.base_name.startswith(("Runeforged ", "Runemastered "))
        and _has_mod_table(b)
    ]
    matched = [b for b in all_for_slot if _archetype_matches(b, archetype)]
    if not matched and archetype == "es":
        matched = [b for b in all_for_slot if b.base_es > 0]
    if not matched and "_" in archetype:
        for comp in reversed(archetype.split("_")):
            matched = [b for b in all_for_slot if _archetype_matches(b, comp)]
            if matched:
                break
    chosen = matched if matched else all_for_slot
    if archetype == "es":
        chosen.sort(key=lambda b: (b.req_lv, b.base_es, b.base_evasion + b.base_armour), reverse=True)
    elif archetype == "ev_es":
        chosen.sort(key=lambda b: (b.base_armour + b.base_evasion + b.base_es * 2.5, b.req_lv), reverse=True)
    else:
        chosen.sort(key=lambda b: (b.req_lv, b.base_armour + b.base_evasion + b.base_es * 2.5), reverse=True)
    return tuple(chosen)


def legal_armour_bases(slot: str, archetype: str, max_ilvl: int) -> list[im.BaseItemDef]:
    """Return all Priority-1 PoB2-compatible armour bases for ``slot`` & ``archetype`` with ``req_lv <= max_ilvl``."""
    return list(_legal_armour_bases_cached(str(slot), str(archetype), int(max_ilvl)))


def _mod_table_for_slot(slot: str, base_def: im.BaseItemDef, archetype: str) -> str:
    cls = base_def.item_class
    direct = {
        "Daggers": "Daggers",
        "Two Hand Swords": "Two_Hand_Swords",
        "One Hand Swords": "One_Hand_Swords",
        "Bows": "Bows",
        "Quarterstaves": "Quarterstaves",
        "Two Hand Maces": "Two_Hand_Maces",
        "One Hand Maces": "One_Hand_Maces",
        "Two Hand Axes": "Two_Hand_Axes",
        "One Hand Axes": "One_Hand_Axes",
        "Spears": "Spears",
        "Crossbows": "Crossbows",
        "Claws": "Claws",
        "Flails": "Flails",
        "Wands": "Wands",
        "Staves": "Staves",
        "Sceptres": "Sceptres",
        "Shields": "Shields_str",
        "Bucklers": "Bucklers_dex",
        "Foci": "Foci_int",
        "Amulets": "Amulets",
        "Rings": "Rings",
        "Belts": "Belts",
    }
    if cls in direct:
        tbl = direct[cls]
        if (_P.MODS_DIR / f"{tbl}.json").exists():
            return tbl
        raise ValueError(f"Missing PoE2DB mods_json table {tbl!r} for {slot} ({base_def.base_name}, class={cls!r})")
    prefix = cls.replace(" ", "_")
    base_tag = _base_def_tag(base_def)
    if base_tag and (_P.MODS_DIR / f"{prefix}_{base_tag}.json").exists():
        return f"{prefix}_{base_tag}"
    arch_suffix = {
        "ar": "str",
        "ev": "dex",
        "es": "int",
        "ev_es": "dex_int",
        "ar_ev": "str_dex",
        "ar_es": "str_int",
    }.get(archetype.lower(), "str")
    cand = f"{prefix}_{arch_suffix}"
    if (_P.MODS_DIR / f"{cand}.json").exists():
        return cand
    raise ValueError(
        f"Unmapped PoE2DB mods_json table for {slot} ({base_def.base_name!r}, item_class={cls!r}, tag={base_tag!r})"
    )


@functools.lru_cache(maxsize=4096)
def _cached_mod_ranges(raw_html: str) -> tuple[tuple[float, float], ...]:
    return tuple(rp.parse_rare_mod_ranges(raw_html))


@functools.lru_cache(maxsize=8192)
def _candidate_affixes(
    table_name: str,
    pattern_str: str,
    pattern_flags: int,
    max_ilvl: int,
    min_affix_tier: int,
    allow_prefix: bool,
    allow_suffix: bool,
) -> tuple[tuple[str, str, int, tuple[str, ...], str], ...]:
    """Cache the sorted legal PoE2DB affix candidates for ``(table, regex, tier, flags)``."""
    regex = re.compile(pattern_str, pattern_flags)
    rows: list[tuple[int, int, str, str, int, tuple[str, ...], str]] = []
    for mname, m in im.load_mod_table(table_name).items():
        gen = "P" if str(m.get("ModGenerationTypeID", "")) == "1" else "S"
        if gen == "P" and not allow_prefix:
            continue
        if gen == "S" and not allow_suffix:
            continue
        lv = int(m.get("Level", 1))
        if lv > max_ilvl:
            continue
        atier = int(m.get("_tier", 1))
        if atier < min_affix_tier:
            continue
        clean = re.sub(r"<[^>]+>", "", str(m.get("str", ""))).strip()
        if not regex.match(clean):
            continue
        fams = tuple(str(f) for f in m.get("ModFamilyList", ()))
        rows.append((lv, -atier, mname, gen, atier, fams, str(m.get("str", ""))))
    rows.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return tuple((mname, gen, atier, fams, raw_html) for _lv, _neg, mname, gen, atier, fams, raw_html in rows)


def _pick_legal_affix(
    table_name: str,
    *,
    max_ilvl: int,
    tier: str,
    regex: re.Pattern[str],
    used_families: set[str],
    allow_prefix: bool = True,
    allow_suffix: bool = True,
    min_affix_tier: int = 1,
    max_attr_cost: int | None = None,
    attr_cost_mult: int = 1,
) -> tuple[str, tuple[float, ...], str, int, tuple[tuple[float, float], ...]] | None:
    """Pick the highest legal PoE2DB affix matching ``regex``.

    Returns ``(name, vals, gen, actual_tier, ranges)``.
    When ``max_attr_cost`` is set, selects the highest legal tier whose attribute cost
    (``val * attr_cost_mult``) fits ``<= max_attr_cost`` while staying within ``[lo, hi]`` and the
    tier roll cap.
    """
    candidates = _candidate_affixes(
        table_name,
        regex.pattern,
        regex.flags,
        int(max_ilvl),
        int(min_affix_tier),
        bool(allow_prefix),
        bool(allow_suffix),
    )
    cap = rp.RARE_ROLL_POSITION_CAP.get(tier)
    frac = 0.75 if cap is None else min(0.50, cap) if tier == "campaign" else cap
    for cand in candidates:
        best_name, best_gen, best_atier, best_fams, raw_html = cand
        if set(best_fams) & used_families:
            continue
        ranges = _cached_mod_ranges(raw_html)
        vals: list[float] = []
        for lo, hi in ranges:
            raw_v = lo + (hi - lo) * frac
            if float(lo).is_integer() and float(hi).is_integer():
                vals.append(float(int(raw_v + 1e-9)))
            else:
                vals.append(round(raw_v, 2))
        clamped = rp.clamp_rare_affix_values(raw_html, vals, tier)
        norm_list = [
            round(v) if (float(lo).is_integer() and float(hi).is_integer()) else v
            for v, (lo, hi) in zip(clamped, ranges, strict=True)
        ]
        if max_attr_cost is not None and norm_list and ranges:
            mult = max(1, int(attr_cost_mult))
            lo0 = ranges[0][0]
            v0 = float(norm_list[0])
            if round(v0) * mult > max_attr_cost:
                max_v_fit = int(max_attr_cost // mult)
                if max_v_fit < math.ceil(lo0 - 1e-9):
                    continue
                norm_list[0] = max_v_fit if float(lo0).is_integer() else float(max_v_fit)
        used_families.update(best_fams)
        return (best_name, tuple(norm_list), best_gen, best_atier, ranges)
    return None


_RE_INC_PHYS = re.compile(r"^\(\d+[-–—]\d+\)% increased Physical Damage$", re.IGNORECASE)
_RE_HYBRID_PHYS_ACC = re.compile(
    r"^\(\d+[-–—]\d+\)% increased Physical Damage\+\(\d+[-–—]\d+\) to Accuracy Rating$", re.IGNORECASE
)
_RE_FLAT_PHYS = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Physical Damage$", re.IGNORECASE)
_RE_FLAT_FIRE = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Fire Damage$", re.IGNORECASE)
_RE_FLAT_COLD = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Cold Damage$", re.IGNORECASE)
_RE_FLAT_LIGHT = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Lightning Damage$", re.IGNORECASE)
_RE_FLAT_ELE = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) (?:Cold|Fire|Lightning) Damage$", re.IGNORECASE)
_RE_ATK_FLAT_PHYS = re.compile(
    r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Physical [Dd]amage to Attacks$", re.IGNORECASE
)
_RE_ATK_FLAT_FIRE = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Fire [Dd]amage to Attacks$", re.IGNORECASE)
_RE_ATK_FLAT_COLD = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Cold [Dd]amage to Attacks$", re.IGNORECASE)
_RE_ATK_FLAT_LIGHT = re.compile(
    r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Lightning [Dd]amage to Attacks$", re.IGNORECASE
)
_RE_MELEE_SKILLS = re.compile(r"^\+\d+ to Level of all Melee Skills$", re.IGNORECASE)
_RE_SPIRIT = re.compile(r"^\+\(\d+[-–—]\d+\) to Spirit$", re.IGNORECASE)
_RE_LIFE = re.compile(r"^\+\(\d+[-–—]\d+\) to maximum Life$", re.IGNORECASE)
_RE_INC_LIFE = re.compile(r"^\(\d+[-–—]\d+\)% increased maximum Life$", re.IGNORECASE)
_RE_MANA = re.compile(r"^\+\(\d+[-–—]\d+\) to maximum Mana$", re.IGNORECASE)
_RE_BOOTS_MS = re.compile(r"^(?:\(\d+[-–—]\d+\)|\d+)% increased Movement Speed$", re.IGNORECASE)
_RE_INC_MAX_ES = re.compile(r"^\(\d+[-–—]\d+\)% increased maximum Energy Shield$", re.IGNORECASE)
_RE_LOCAL_DEF_INC = re.compile(
    r"^\(\d+[-–—]\d+\)% increased (?:maximum )?(?:Armour|Evasion(?: Rating)?|Energy Shield)(?: and (?:Armour|Evasion|Energy Shield))?$",
    re.IGNORECASE,
)
_RE_LOCAL_DEF_FLAT = re.compile(
    r"^(?:\+\(\d+[-–—]\d+\) to (?:Armour|Evasion Rating|maximum Energy Shield)){1,2}$", re.IGNORECASE
)
_RE_LOCAL_DEF_HYBRID = re.compile(
    r"^(?:\+\(\d+[-–—]\d+\) to (?:Armour|Evasion Rating|maximum Energy Shield)){1,2}"
    r"\(\d+[-–—]\d+\)% increased (?:Armour|Evasion(?: Rating)?|Energy Shield)(?: and (?:Armour|Evasion|Energy Shield))?$",
    re.IGNORECASE,
)
_RE_LOCAL_DEF_HYBRID_LIFE = re.compile(
    r"^\(\d+[-–—]\d+\)% increased (?:Armour|Evasion(?: Rating)?|Energy Shield)"
    r"(?: and (?:Armour|Evasion(?: Rating)?|Energy Shield))?\+\(\d+[-–—]\d+\) to maximum Life$",
    re.IGNORECASE,
)
_RE_HYBRID_ES_MANA = re.compile(
    r"^\(\d+[-–—]\d+\)% increased Energy Shield\+\(\d+[-–—]\d+\) to maximum Mana$", re.IGNORECASE
)
_RE_RES_FIRE = re.compile(r"^\+\(\d+[-–—]\d+\)% to Fire Resistance$", re.IGNORECASE)
_RE_RES_COLD = re.compile(r"^\+\(\d+[-–—]\d+\)% to Cold Resistance$", re.IGNORECASE)
_RE_RES_LIGHT = re.compile(r"^\+\(\d+[-–—]\d+\)% to Lightning Resistance$", re.IGNORECASE)
_RE_RES_ALL = re.compile(r"^\+\(\d+[-–—]\d+\)% to all Elemental Resistances$", re.IGNORECASE)
_RE_RES_CHAOS = re.compile(r"^\+\(\d+[-–—]\d+\)% to Chaos Resistance$", re.IGNORECASE)
_RE_ATTR_STR = re.compile(r"^\+\(\d+[-–—]\d+\) to Strength$", re.IGNORECASE)
_RE_ATTR_DEX = re.compile(r"^\+\(\d+[-–—]\d+\) to Dexterity$", re.IGNORECASE)
_RE_ATTR_INT = re.compile(r"^\+\(\d+[-–—]\d+\) to Intelligence$", re.IGNORECASE)
_RE_ATTR_ALL = re.compile(r"^\+\(\d+[-–—]\d+\) to all Attributes$", re.IGNORECASE)
_RE_MANA_LEECH = re.compile(
    r"^Leech(?:es)? \(\d+(?:\.\d+)?[-–—]\d+(?:\.\d+)?\)% of Physical(?: Attack)? Damage as Mana$", re.IGNORECASE
)
_RE_LIFE_LEECH = re.compile(
    r"^Leech(?:es)? \(\d+(?:\.\d+)?[-–—]\d+(?:\.\d+)?\)% of Physical(?: Attack)? Damage as Life$", re.IGNORECASE
)
_RE_MANA_REGEN = re.compile(r"^\(\d+[-–—]\d+\)% increased Mana Regeneration Rate$", re.IGNORECASE)
_RE_LIFE_REGEN = re.compile(r"^\(\d+(?:\.\d+)?[-–—]\d+(?:\.\d+)?\) Life Regeneration per second$", re.IGNORECASE)
_RE_WEAP_AS = re.compile(r"^\(\d+[-–—]\d+\)% increased Attack Speed$", re.IGNORECASE)
_RE_WEAP_CRIT = re.compile(
    r"^(?:\+\(\d+(?:\.\d+)?[-–—]\d+(?:\.\d+)?\)% to|\(\d+[-–—]\d+\)% increased) Critical Hit Chance$", re.IGNORECASE
)
_RE_WEAP_CRIT_DMG = re.compile(
    r"^(?:\+\(\d+[-–—]\d+\)% to|\(\d+[-–—]\d+\)% increased) Critical Damage Bonus$", re.IGNORECASE
)

_SUFFIX_TAG_REGEX: Mapping[str, re.Pattern[str]] = {
    "fire_res": _RE_RES_FIRE,
    "cold_res": _RE_RES_COLD,
    "light_res": _RE_RES_LIGHT,
    "all_ele_res": _RE_RES_ALL,
    "chaos_res": _RE_RES_CHAOS,
    "str": _RE_ATTR_STR,
    "dex": _RE_ATTR_DEX,
    "int": _RE_ATTR_INT,
    "all_attr": _RE_ATTR_ALL,
    "mana_leech": _RE_MANA_LEECH,
    "life_leech": _RE_LIFE_LEECH,
    "mana_regen": _RE_MANA_REGEN,
    "life_regen": _RE_LIFE_REGEN,
    "attack_speed": _RE_WEAP_AS,
    "crit_chance": _RE_WEAP_CRIT,
    "crit_dmg": _RE_WEAP_CRIT_DMG,
    "melee_skills": _RE_MELEE_SKILLS,
}


@functools.lru_cache(maxsize=8192)
def _build_stage_rare_item_cached(
    slot: str,
    base_name: str,
    stage: StageSpec,
    archetype: str,
    name: str | None,
    augments_t: tuple[str, ...],
    quality: int,
    suffix_tags_t: tuple[str, ...],
    anoint_node: str | None,
    anoint_name: str | None,
    weapon_style: str,
    ci_es_mode: bool,
    es_hybrid_mode: bool,
    max_attr_suffix_points: int | None = None,
    allow_chaos_mana_leech: bool = False,
    has_oisins_oath: bool = False,
) -> im.LiteralItem:
    bdef = get_base_def(base_name)
    if bdef.req_lv > stage.ilvl_cap:
        raise ValueError(
            f"Base {base_name!r} req_lv={bdef.req_lv} exceeds stage {stage.name} ilvl_cap={stage.ilvl_cap}"
        )

    table_name = _mod_table_for_slot(slot, bdef, archetype)
    is_weapon = bdef.item_class in im.WEAPON_CLASSES or slot in (
        "Weapon1",
        "Offhand1",
        "Weapon2",
        "Offhand2",
        "Weapon3",
        "Offhand3",
    )
    tier = stage.tier
    max_mods = rp.RARE_WEAPON_MAX_MODS[tier] if is_weapon else rp.RARE_MAX_MODS[tier]
    max_t1 = rp.RARE_MAX_T1[tier]
    max_t2 = rp.RARE_MAX_T2[tier]

    used_fams: set[str] = set()
    affixes: list[im.ValidatedAffix] = []
    affix_ranges_and_values: list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]] = []
    is_endgame_off = tier not in rp.GENERIC_ONLY_RARE_TIERS
    style = str(weapon_style)
    is_tri_ele = style == "tri_ele_crit"
    is_ele_style = style in ("tri_ele_crit", "ele_as_crit")
    use_hybrid_es = bool(es_hybrid_mode) and not bool(ci_es_mode)
    slot_norm = slot.rstrip("123")

    if is_weapon:
        if is_endgame_off:
            if style == "ele_as_crit":
                # 3P/2S on Late (all 3 flat ele + Melee + Attack Speed) and 3P/3S on Chase (+ local Crit).
                patterns: list[re.Pattern[str]] = [
                    _RE_MELEE_SKILLS,
                    _RE_FLAT_LIGHT,
                    _RE_FLAT_FIRE,
                    _RE_FLAT_COLD,
                    _RE_WEAP_AS,
                    _RE_WEAP_CRIT,
                    _RE_WEAP_CRIT_DMG,
                ]
            elif is_tri_ele:
                # Prioritize +Melee Skills & top flat dmg for Chase's <=2 T1 budget, and ALWAYS secure local crit
                # inside Late's 5-mod weapon cap (3P/3S still enforced!).
                patterns = [
                    _RE_MELEE_SKILLS,
                    _RE_FLAT_LIGHT,
                    _RE_WEAP_CRIT,
                    _RE_FLAT_FIRE,
                    _RE_FLAT_COLD,
                    _RE_WEAP_AS,
                    _RE_WEAP_CRIT_DMG,
                ]
            elif style == "phys_as_crit":
                patterns = [
                    _RE_MELEE_SKILLS,
                    _RE_INC_PHYS,
                    _RE_FLAT_PHYS,
                    _RE_HYBRID_PHYS_ACC,
                    _RE_WEAP_AS,
                    _RE_WEAP_CRIT,
                    _RE_WEAP_CRIT_DMG,
                    _RE_FLAT_ELE,
                ]
            elif style == "phys_crit_critdmg":
                patterns = [
                    _RE_MELEE_SKILLS,
                    _RE_INC_PHYS,
                    _RE_WEAP_CRIT,
                    _RE_FLAT_PHYS,
                    _RE_HYBRID_PHYS_ACC,
                    _RE_WEAP_CRIT_DMG,
                    _RE_WEAP_AS,
                    _RE_FLAT_ELE,
                ]
            else:
                patterns = [
                    _RE_MELEE_SKILLS,
                    _RE_INC_PHYS,
                    _RE_WEAP_CRIT,
                    _RE_FLAT_PHYS,
                    _RE_HYBRID_PHYS_ACC,
                    _RE_WEAP_AS,
                    _RE_WEAP_CRIT_DMG,
                    _RE_FLAT_ELE,
                ]
            if suffix_tags_t:
                patterns.extend(_SUFFIX_TAG_REGEX[t] for t in suffix_tags_t if t in _SUFFIX_TAG_REGEX)
        else:
            patterns = [_RE_INC_PHYS, _RE_FLAT_PHYS, _RE_FLAT_ELE]
    elif not is_endgame_off:
        stage_attr_bud = rp.stage_generic_rare_attr_budget(stage.stage_num, tier)
        eff_attr_cap: int | None = None
        if stage_attr_bud is not None and stage_attr_bud > 0:
            eff_attr_cap = (
                stage_attr_bud
                if max_attr_suffix_points is None
                else max(0, min(stage_attr_bud, int(max_attr_suffix_points)))
            )
        attr_req_tags = (
            list(dict.fromkeys(t for t in suffix_tags_t if t in ("str", "dex", "int", "all_attr")))
            if (eff_attr_cap is not None and eff_attr_cap > 0)
            else []
        )
        attr_pats = [_SUFFIX_TAG_REGEX[t] for t in attr_req_tags]
        res_req_tags = (
            list(dict.fromkeys(t for t in suffix_tags_t if t in ("fire_res", "cold_res", "light_res", "all_ele_res")))
            if (not stage.is_campaign and not stage.require_ele_res_cap and not is_weapon)
            else []
        )
        res_pats = [_SUFFIX_TAG_REGEX[t] for t in res_req_tags]
        patterns = []
        if slot_norm == "Boots":
            patterns.append(_RE_BOOTS_MS)
        if attr_pats:
            # Reserve room for requested attribute suffix(es) within max_mods=3 while keeping core survival prefixes.
            if slot_norm == "Boots":
                if len(attr_pats) == 1:
                    patterns.extend([_RE_LIFE, *attr_pats, *res_pats, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT, _RE_MANA])
                else:
                    patterns.extend(
                        [*attr_pats[:2], _RE_LIFE, *res_pats, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT, _RE_MANA]
                    )
            else:
                if use_hybrid_es:
                    patterns.append(_RE_LOCAL_DEF_HYBRID_LIFE)
                if len(attr_pats) == 1:
                    patterns.extend([_RE_LIFE, _RE_LOCAL_DEF_INC, *attr_pats, *res_pats, _RE_LOCAL_DEF_FLAT, _RE_MANA])
                else:
                    patterns.extend(
                        [_RE_LIFE, *attr_pats[:2], *res_pats, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT, _RE_MANA]
                    )
        else:
            if use_hybrid_es:
                patterns.append(_RE_LOCAL_DEF_HYBRID_LIFE)
            patterns.extend([_RE_LIFE, _RE_LOCAL_DEF_INC, *res_pats, _RE_LOCAL_DEF_FLAT, _RE_MANA])
    else:
        # Late & Chase real endgame rare affix profiles (100% Priority-1 PoE2DB mods_json + roll_policy legal!)
        req_sufs = [_SUFFIX_TAG_REGEX[t] for t in suffix_tags_t if t in _SUFFIX_TAG_REGEX]
        if slot_norm == "Amulet":
            # Amulet: +3 Melee & +Spirit get the <=2 T1 slots on Chase!
            if ci_es_mode:
                prefs = [_RE_SPIRIT, _RE_LOCAL_DEF_FLAT, _RE_INC_MAX_ES]
            elif use_hybrid_es:
                prefs = [_RE_SPIRIT, _RE_LIFE, _RE_INC_MAX_ES, _RE_LOCAL_DEF_FLAT]
            else:
                prefs = [_RE_SPIRIT, _RE_LIFE, _RE_INC_LIFE, _RE_LOCAL_DEF_INC]
            sufs_attr = [_SUFFIX_TAG_REGEX[t] for t in suffix_tags_t if t in ("all_attr", "str", "dex", "int")]
            sufs_other = [
                _SUFFIX_TAG_REGEX[t]
                for t in suffix_tags_t
                if t in _SUFFIX_TAG_REGEX and t not in ("all_attr", "str", "dex", "int")
            ]
            sufs = [_RE_MELEE_SKILLS, _RE_WEAP_CRIT, *sufs_attr, _RE_WEAP_CRIT_DMG, *sufs_other, _RE_RES_ALL]
            patterns = [sufs[0], *prefs, *sufs[1:]]
        elif slot_norm == "Gloves":
            # Gloves: +2 Melee & Flat Atk get the <=2 T1 slots on Chase!
            atk_p = [_RE_ATK_FLAT_LIGHT, _RE_ATK_FLAT_COLD] if is_ele_style else [_RE_ATK_FLAT_PHYS]
            if ci_es_mode:
                def_p = [_RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT]
            elif use_hybrid_es:
                def_p = [_RE_LOCAL_DEF_HYBRID_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT]
            else:
                def_p = [_RE_LIFE, _RE_LOCAL_DEF_INC]
            sufs = [_RE_MELEE_SKILLS, *req_sufs, _RE_WEAP_AS, _RE_WEAP_CRIT, _RE_RES_FIRE, _RE_RES_COLD]
            patterns = [sufs[0], atk_p[0], *def_p, *sufs[1:]]
        elif slot_norm == "Ring":
            # Rings: Flat Atk Damage prefixes (NEVER Evasion!) + Life/Mana | requested res/leech/attr suffixes.
            # Never assign dead physical mana leech on elemental-dominant weapons unless Chaos-leech is active!
            atk_p = (
                [_RE_ATK_FLAT_LIGHT, _RE_ATK_FLAT_COLD, _RE_MANA]
                if is_ele_style
                else ([_RE_ATK_FLAT_PHYS, _RE_MANA] if ci_es_mode else [_RE_ATK_FLAT_PHYS, _RE_LIFE, _RE_MANA])
            )
            ring_tags = list(suffix_tags_t)
            if is_ele_style and not (allow_chaos_mana_leech or has_oisins_oath) and "mana_leech" in ring_tags:
                repl_tag = "mana_regen" if "mana_regen" not in ring_tags else ("int" if ci_es_mode else "fire_res")
                ring_tags = list(dict.fromkeys(repl_tag if t == "mana_leech" else t for t in ring_tags))
            ring_req_sufs = [_SUFFIX_TAG_REGEX[t] for t in ring_tags if t in _SUFFIX_TAG_REGEX]
            sufs = [*ring_req_sufs, _RE_RES_ALL, _RE_RES_FIRE, _RE_RES_COLD, _RE_RES_LIGHT, _RE_RES_CHAOS]
            patterns = [*atk_p[:3], *sufs]
        elif slot_norm in ("Helm", "Helmet"):
            # Helmet: High ES/AR/EV (+ Life if non-CI) prefixes | Crit Chance + Res/Int suffixes
            if ci_es_mode:
                def_p = [_RE_LOCAL_DEF_FLAT, _RE_LOCAL_DEF_INC, _RE_HYBRID_ES_MANA]
            elif use_hybrid_es:
                def_p = [_RE_LOCAL_DEF_HYBRID_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT]
            else:
                def_p = [_RE_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT]
            sufs = [_RE_WEAP_CRIT, *req_sufs, _RE_RES_COLD, _RE_RES_FIRE, _RE_RES_LIGHT]
            patterns = [*def_p[:3], *sufs]
        else:
            # BodyArmour / Boots / Belt / Shield: MS (boots) + high Def/Life + requested suffixes + Res
            patterns = []
            if slot_norm == "Boots":
                patterns.append(_RE_BOOTS_MS)
            if ci_es_mode:
                patterns.extend([_RE_LOCAL_DEF_FLAT, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_HYBRID])
            elif use_hybrid_es:
                patterns.extend([_RE_LOCAL_DEF_HYBRID_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT, _RE_LIFE])
            else:
                patterns.extend([_RE_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT])
            patterns.extend([*req_sufs, _RE_RES_FIRE, _RE_RES_COLD, _RE_RES_LIGHT, _RE_RES_CHAOS])

    n_t1 = 0
    n_t2 = 0
    p_cnt = 0
    s_cnt = 0
    if is_weapon:
        max_p_allowed = 3
    elif is_endgame_off:
        reserved_s = max(min(3, len(suffix_tags_t)), 3 if slot_norm in ("Amulet", "Gloves") else 2)
        max_p_allowed = max(1, min(3, max_mods - reserved_s))
    else:
        max_p_allowed = min(3, max_mods)
        if not is_weapon and not stage.is_campaign and not stage.require_ele_res_cap and res_req_tags:
            # Reserve at least 1 suffix slot on Early/Mid non-weapon rares so res suffixes are never starved.
            max_p_allowed = min(max_p_allowed, max(1, max_mods - 1))
    rem_generic_attr_cap: int | None = None
    if not is_weapon and not is_endgame_off:
        _sab = rp.stage_generic_rare_attr_budget(stage.stage_num, tier)
        if _sab is not None and _sab > 0:
            rem_generic_attr_cap = (
                _sab if max_attr_suffix_points is None else max(0, min(_sab, int(max_attr_suffix_points)))
            )
    _ATTR_PATS = (_RE_ATTR_STR, _RE_ATTR_DEX, _RE_ATTR_INT, _RE_ATTR_ALL)

    for pat in patterns:
        if len(affixes) >= max_mods:
            break
        is_attr_pat = pat in _ATTR_PATS
        if is_attr_pat and not is_endgame_off and (rem_generic_attr_cap is None or rem_generic_attr_cap <= 0):
            continue
        # Compute exact minimum affix tier allowed for this next affix!
        if tier == "campaign" or n_t1 < max_t1:
            req_min_tier = 1
        elif max_t2 is None or n_t2 < max_t2:
            req_min_tier = 2
        else:
            req_min_tier = 3

        attr_mult = 3 if pat is _RE_ATTR_ALL else 1
        picked = _pick_legal_affix(
            table_name,
            max_ilvl=stage.ilvl_cap,
            tier=tier,
            regex=pat,
            used_families=used_fams,
            allow_prefix=(p_cnt < max_p_allowed),
            allow_suffix=(s_cnt < 3),
            min_affix_tier=req_min_tier,
            max_attr_cost=(rem_generic_attr_cap if (is_attr_pat and not is_endgame_off) else None),
            attr_cost_mult=attr_mult,
        )
        if picked is not None:
            mname, vals, gen, actual_tier, ranges = picked
            aff = im.make_affix(table_name, mname, vals)
            affixes.append(aff)
            if len(ranges) == len(aff.values):
                affix_ranges_and_values.append((mname, ranges, tuple(aff.values)))
            if is_attr_pat and not is_endgame_off and rem_generic_attr_cap is not None and aff.values:
                rem_generic_attr_cap = max(0, rem_generic_attr_cap - round(float(aff.values[0])) * attr_mult)
            if gen == "P":
                p_cnt += 1
            else:
                s_cnt += 1
            if actual_tier == 1:
                n_t1 += 1
            elif actual_tier == 2:
                n_t2 += 1

    item_name = name or f"{stage.name} {base_name}"
    eff_quality = 0 if stage.is_campaign else int(quality)
    eff_ilvl = (
        max(bdef.req_lv, stage.ilvl_cap)
        if not stage.is_campaign
        else min(stage.ilvl_cap, max([bdef.req_lv] + [a.level for a in affixes]))
    )
    eff_ilvl = min(stage.ilvl_cap, eff_ilvl)
    item = im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=item_name,
        base_name=base_name,
        ilvl=eff_ilvl,
        quality=eff_quality,
        affixes=affixes,
        augments=list(augments_t),
        anoint_node=(anoint_node if slot == "Amulet1" else None),
        anoint_name=(anoint_name if slot == "Amulet1" else None),
    )
    finalize_unified_item(item, base_def=bdef)
    item.ilvl = min(stage.ilvl_cap, max(item.ilvl, eff_ilvl))
    errs = rp.validate_rare_item_policy(
        tier,
        slot=slot,
        item_name=item.name,
        explicit_lines=item.all_explicit_lines(),
        affix_tiers=[a.affix_tier for a in item.affixes],
        affix_mod_count=len(item.affixes),
        affix_ranges_and_values=affix_ranges_and_values,
        fail_closed_missing_ranges=True,
        stage_num=stage.stage_num,
    )
    if errs:
        raise ValueError(f"Generated rare failed roll_policy ({stage.name} {slot}): {errs}")
    return item


def build_stage_rare_item(
    slot: str,
    base_name: str,
    stage: StageSpec,
    archetype: str = "ev_es",
    *,
    name: str | None = None,
    augments: Sequence[str] = (),
    quality: int = 20,
    suffix_tags: Sequence[str] = (),
    anoint_node: str | None = None,
    anoint_name: str | None = None,
    weapon_style: str = "phys_crit",
    ci_es_mode: bool = False,
    es_hybrid_mode: bool = False,
    max_attr_suffix_points: int | None = None,
    allow_chaos_mana_leech: bool = False,
    has_oisins_oath: bool = False,
) -> im.LiteralItem:
    """Build a 100% Priority-1 PoE2DB & ``core.roll_policy`` legal rare item for ANY build and ANY stage.

    Strictly tracks actual T1 and T2 counts so Campaign, Early, Mid, Late, AND Chase all satisfy
    ``RARE_MAX_T1`` / ``RARE_MAX_T2`` / ``RARE_MAX_MODS`` / ``3P/3S`` / ``ilvl_cap`` without mutating ``im.BASES``.
    Campaign/Early/Mid strictly emit generic survival rares (with gradual Act 3..Mid attribute suffix budget
    on non-weapons); Late/Chase unlock full PoE2DB endgame offensive affixes.
    """
    return _clone_literal_item(
        _build_stage_rare_item_cached(
            slot,
            base_name,
            stage,
            archetype,
            name,
            tuple(str(a) for a in augments),
            int(quality),
            tuple(str(t) for t in suffix_tags),
            anoint_node,
            anoint_name,
            str(weapon_style),
            bool(ci_es_mode),
            bool(es_hybrid_mode),
            None if max_attr_suffix_points is None else int(max_attr_suffix_points),
            bool(allow_chaos_mana_leech),
            bool(has_oisins_oath),
        )
    )


# ===========================================================================
# 4. Priority-1 Unique Catalog & Verified Market Prices
# ===========================================================================


@functools.lru_cache(maxsize=1)
def load_unique_market_prices() -> dict[str, float]:
    """Load verified poe.ninja Divine prices from ``special_variant_market_2026-12-16.json``."""
    p = _P.POE2DB_DIR / "special_variant_market_2026-12-16.json"
    if not p.exists():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    out: dict[str, float] = {}
    for uname, info in raw.get("base_uniques", {}).items():
        if isinstance(info, dict) and info.get("price_div") is not None:
            out[str(uname)] = float(info["price_div"])
    return out


def _build_unified_unique(
    slot: str,
    name: str,
    base_name: str,
    ilvl: int,
    req_lv: int,
    parsed_lines: Sequence[str],
    extra_lines: Sequence[str] = (),
    extra_global: Mapping[str, float] = (),
    notes: str = "",
    augments: Sequence[str] = (),
    quality: int = 20,
    implicit_lines_override: Sequence[str] | None = None,
) -> im.LiteralItem:
    bdef = get_base_def(base_name)
    item = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name=name,
        base_name=base_name,
        ilvl=ilvl,
        quality=int(quality),
        unique_lines=list(parsed_lines),
        augments=list(augments),
        notes=notes,
        implicit_lines_override=tuple(implicit_lines_override) if implicit_lines_override is not None else None,
    )
    finalize_unified_item(item, base_def=bdef, req_lv_override=req_lv)
    for ln in extra_lines:
        item.unique_lines.append(ln)
    if isinstance(extra_global, Mapping):
        for k, v in extra_global.items():
            item.computed_global[k] = float(v)
    return item


def make_original_sin(*, slot: str = "Ring1", chaos_res: int = 20) -> im.LiteralItem:
    """PoE2 1.0 ``Original Sin`` Amethyst Ring (`Original_Sin.txt:35-46, 92-97`)."""
    return _build_unified_unique(
        slot=slot,
        name="Original Sin",
        base_name="Amethyst Ring",
        ilvl=82,
        req_lv=20,
        parsed_lines=(f"+{int(chaos_res)}% to Chaos Resistance",),
        extra_lines=(
            "100% of Elemental Damage Converted to Chaos Damage",
            "Chaos Resistance of Enemies in your Presence is 0",
        ),
        extra_global={"ele_to_chaos_100": 1.0},
        notes="Priority-1 Original_Sin.txt (1.0.0): 100% Ele->Chaos conversion + 0 enemy Chaos Res in Presence",
    )


def make_cradle_of_blood(*, slot: str = "ManaFlask1") -> im.LiteralItem:
    """PoE2 1.0 ``Cradle of Blood`` Anemic Flask (`Cradle_of_Blood.txt`)."""
    return _build_unified_unique(
        slot=slot,
        name="Cradle of Blood",
        base_name="Anemic Flask",
        ilvl=82,
        req_lv=60,
        parsed_lines=(),
        extra_lines=("No Mana Recovery", "300% increased maximum Charges"),
        notes="Priority-1 Cradle_of_Blood.txt",
    )


def make_belmunds_bane(*, slot: str = "Weapon1") -> im.LiteralItem:
    """PoE2 1.0 ``Belmund's Bane`` Winged Dagger (`Belmunds_Bane.txt`): 5x Impale on Hit."""
    return _build_unified_unique(
        slot=slot,
        name="Belmund's Bane",
        base_name="Winged Dagger",
        ilvl=82,
        req_lv=61,
        parsed_lines=("260% increased Physical Damage", "+6.51% to Critical Hit Chance"),
        extra_lines=("Hits with this Weapon Impale 5 times",),
        extra_global={"belmunds_bane_impales": 5.0},
        notes="Priority-1 Belmunds_Bane.txt",
    )


def make_greentusk(*, slot: str = "Offhand3") -> im.LiteralItem:
    """PoE2 1.0 ``Greentusk`` Sanctuary Sword (`Greentusk.txt:49-56`): Parry, Off-hand Engage, Main Hand keep/consume."""
    return _build_unified_unique(
        slot=slot,
        name="Greentusk",
        base_name="Sanctuary Sword",
        ilvl=82,
        req_lv=10,
        parsed_lines=("Adds 10 to 17 Physical Damage", "12% increased Attack Speed", "+15 to Dexterity"),
        extra_lines=(
            "Engage applies Parried on Hit while in Off-hand",
            "Hits do not remove the Parried Debuff while in your Main Hand",
            "All Hits count as Consuming the Parried Debuff while in your Main Hand",
        ),
        extra_global={"greentusk_parry_engage": 1.0},
        implicit_lines_override=(
            "Grants Skill: Parry",
            "Parried Debuff lasts for an additional +1 second",
        ),
        notes="Priority-1 Greentusk.txt:49-56",
    )


def make_valakos_roar(*, slot: str = "Charm1") -> im.LiteralItem:
    """PoE2 1.0 ``Valako's Roar`` Topaz Charm: Grants a Frenzy Charge on Lightning Hit taken."""
    return _build_unified_unique(
        slot=slot,
        name="Valako's Roar",
        base_name="Topaz Charm",
        ilvl=82,
        req_lv=5,
        parsed_lines=(),
        extra_lines=("Grants a Frenzy Charge on use",),
        quality=0,
        notes="Priority-1 poe2db.tw/us/Valakos_Roar",
    )


def make_blood_price(
    tier: str = "chase",
    *,
    slot: str = "Helm1",
    inc_armour: int | None = None,
    life: int | None = None,
    life_cost_as_phys: int | None = None,
    augments: Sequence[str] = (),
) -> im.LiteralItem:
    """PoE2 1.0 ``Blood Price`` Fierce Greathelm (`data/poe2db_1.0/Blood_Price.txt`: Req Lv 51, 73 Str)."""
    t = str(tier).strip().lower()
    if t == "campaign":
        t = "early"
    ar_roll = {"early": 90, "mid": 92, "late": 92, "chase": 96}.get(t, 96)
    life_roll = {"early": 195, "mid": 204, "late": 204, "chase": 210}.get(t, 210)
    bp_pct = {"early": 17, "mid": 18, "late": 18, "chase": 19}.get(t, 19)
    if inc_armour is not None:
        ar_roll = int(inc_armour)
    if life is not None:
        life_roll = int(life)
    if life_cost_as_phys is not None:
        bp_pct = int(life_cost_as_phys)
    errs = rp.validate_named_unique(
        "Blood Price",
        {
            "inc_armour": float(ar_roll),
            "life": float(life_roll),
            "life_cost_as_phys": float(bp_pct),
        },
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return _build_unified_unique(
        slot=slot,
        name="Blood Price",
        base_name="Fierce Greathelm",
        ilvl=82,
        req_lv=51,
        parsed_lines=(
            f"{ar_roll}% increased Armour",
            f"+{life_roll} to maximum Life",
            f"Attacks gain added Physical damage equal to {bp_pct}% of their Life Cost",
            "Enemies in your Presence have at least 10% of Life Reserved",
            "Blood Magic",
        ),
        augments=augments,
        notes="Priority-1 Blood_Price.txt (1.0.0: Fierce Greathelm Req Lv 51, 73 Str)",
    )


def make_oros_sacrifice(
    tier: str = "chase",
    *,
    slot: str = "Weapon1",
    fire_min: int | None = None,
    fire_max: int | None = None,
    inc_attack_speed: int | None = None,
    augments: Sequence[str] = (),
) -> im.LiteralItem:
    """PoE2 1.0 ``Oro's Sacrifice`` Twilight Longsword (`data/poe2db_1.0/Oros_Sacrifice.txt`).

    Twilight Longsword is ``Bejewelled`` (`Two_Hand_Swords.txt:227-233`, `Bejewelled.txt:38`), so it has zero
    Augment Sockets and rejects every socketed augment.
    """
    t = str(tier).strip().lower()
    if t == "campaign":
        t = "early"
    if augments:
        raise ValueError(
            "Oro's Sacrifice is Bejewelled (`Two_Hand_Swords.txt:227-233`, `Bejewelled.txt:38`) "
            "and cannot gain Augment Sockets."
        )
    if t in ("early", "mid"):
        f_min, f_max, ias, ilvl = 242, 352, 16, 75
    elif t == "late":
        f_min, f_max, ias, ilvl = 250, 368, 18, 75
    else:
        f_min, f_max, ias, ilvl = 260, 392, 20, 82
    if fire_min is not None:
        f_min = int(fire_min)
    if fire_max is not None:
        f_max = int(fire_max)
    if inc_attack_speed is not None:
        ias = int(inc_attack_speed)
    errs = rp.validate_named_unique(
        "Oro's Sacrifice",
        {"fire_min": float(f_min), "fire_max": float(f_max), "inc_attack_speed": float(ias)},
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return _build_unified_unique(
        slot=slot,
        name="Oro's Sacrifice",
        base_name="Twilight Longsword",
        ilvl=ilvl,
        req_lv=54,
        parsed_lines=(
            "Grants Skill: Level 13 Infernal Step",
            "No Physical Damage",
            f"Adds {f_min} to {f_max} Fire Damage",
            "Hits with this Weapon always Ignite targets that are on Full Life",
            "Gain 12% of Damage as Extra Fire Damage per Sacrificial Flame",
            "Gain 1 Frenzy Charge every 1 second while at maximum Sacrificial Flame",
            f"{ias}% increased Attack Speed",
        ),
        extra_global={"bejewelled": 1.0},
        notes="Infernal Step stacks 3 Sacrificial Flame (+36% Extra Fire + 1 Frenzy Charge/s); Bejewelled (0 augments).",
    )


def make_unset_ring_rare(stage: StageSpec, *, slot: str = "Ring2") -> im.LiteralItem:
    """Build a stage-legal rare ``Unset Ring`` (+1 Skill Gem Slot, Req Lv 44)."""
    return build_stage_rare_item(slot, "Unset Ring", stage, archetype="ev_es", name=f"{stage.name} Unset Ring")


_LIFE_FLASK_LADDER: tuple[tuple[str, int], ...] = (
    ("Ultimate Life Flask", 60),
    ("Transcendent Life Flask", 50),
    ("Gargantuan Life Flask", 40),
    ("Giant Life Flask", 23),
    ("Greater Life Flask", 10),
    ("Medium Life Flask", 4),
    ("Lesser Life Flask", 1),
)
_MANA_FLASK_LADDER: tuple[tuple[str, int], ...] = (
    ("Ultimate Mana Flask", 60),
    ("Transcendent Mana Flask", 50),
    ("Gargantuan Mana Flask", 40),
    ("Giant Mana Flask", 23),
    ("Greater Mana Flask", 10),
    ("Medium Mana Flask", 4),
    ("Lesser Mana Flask", 1),
)
# Preferred (Life Flask, Mana Flask) base names per campaign act; each pick is
# still gated against Priority-1 `get_base_def(name).req_lv <= max_lv`.
_CAMPAIGN_FLASKS_BY_ACT: dict[int, tuple[str, str]] = {
    1: ("Greater Life Flask", "Greater Mana Flask"),
    2: ("Giant Life Flask", "Giant Mana Flask"),
    3: ("Gargantuan Life Flask", "Gargantuan Mana Flask"),
    4: ("Transcendent Life Flask", "Transcendent Mana Flask"),
    5: ("Ultimate Life Flask", "Ultimate Mana Flask"),
    6: ("Ultimate Life Flask", "Ultimate Mana Flask"),
}


def _pick_flask_base(preferred: str, ladder: Sequence[tuple[str, int]], max_lv: int) -> str:
    try:
        if get_base_def(preferred).req_lv <= max_lv:
            return preferred
    except KeyError:
        pass
    for base_name, req_lv in ladder:
        if req_lv <= max_lv:
            return base_name
    return ladder[-1][0]


_RE_CHARM_SLOTS = re.compile(r"\bHas\s+(\d+)\s+Charm\s+Slots?\b", re.IGNORECASE)


def belt_charm_slots(belt: im.LiteralItem | None) -> int:
    """Return Priority-1 charm slot count granted by ``belt`` (e.g. Mageblood ``Has 2 Charm Slots`` -> 2)."""
    if belt is None:
        return 0
    lines: list[str] = [*belt.unique_lines, *belt.all_explicit_lines()]
    try:
        lines.extend(get_base_def(belt.base_name).implicit_lines)
    except KeyError:
        pass
    for ln in lines:
        m = _RE_CHARM_SLOTS.search(str(ln))
        if m:
            return max(1, int(m.group(1)))
    return 1


@functools.lru_cache(maxsize=128)
def _build_stage_flasks_and_charms_cached(
    stage: StageSpec, char_lv: int, charm_slots: int = 1
) -> tuple[tuple[str, im.LiteralItem], ...]:
    max_lv = min(int(stage.ilvl_cap), int(char_lv))
    if stage.is_campaign:
        act = int(stage.stage_num)
        pref_life, pref_mana = _CAMPAIGN_FLASKS_BY_ACT.get(act, _CAMPAIGN_FLASKS_BY_ACT[1])
        life_base = _pick_flask_base(pref_life, _LIFE_FLASK_LADDER, max_lv)
        mana_base = _pick_flask_base(pref_mana, _MANA_FLASK_LADDER, max_lv)
    else:
        life_base = _pick_flask_base("Ultimate Life Flask", _LIFE_FLASK_LADDER, max_lv)
        mana_base = _pick_flask_base("Ultimate Mana Flask", _MANA_FLASK_LADDER, max_lv)

    charm_base = next(
        (c for c in ("Thawing Charm", "Stone Charm") if get_base_def(c).req_lv <= max_lv),
        None,
    )
    quality = 0 if stage.is_campaign else 20

    def _ilvl_for(base_name: str) -> int:
        return max_lv

    life_bdef = get_base_def(life_base)
    life_item = im.LiteralItem(
        slot="LifeFlask1",
        rarity="Magic",
        name=f"Seething {life_base}",
        base_name=life_base,
        ilvl=_ilvl_for(life_base),
        quality=quality,
        unique_lines=["50% reduced Amount Recovered", "Instant Recovery"],
        notes=f"Stage-legal instant Life Flask ({life_base}, req Lv {life_bdef.req_lv})",
    )
    finalize_unified_item(life_item, base_def=life_bdef)

    mana_bdef = get_base_def(mana_base)
    mana_item = im.LiteralItem(
        slot="ManaFlask1",
        rarity="Magic",
        name=f"Abundant {mana_base} of the Sylvan",
        base_name=mana_base,
        ilvl=_ilvl_for(mana_base),
        quality=quality,
        unique_lines=["60% increased Amount Recovered", "Gains 0.25 Charges per Second"],
        notes=f"Stage-legal Mana Flask ({mana_base}, req Lv {mana_bdef.req_lv})",
    )
    finalize_unified_item(mana_item, base_def=mana_bdef)

    out_items: list[tuple[str, im.LiteralItem]] = [
        ("LifeFlask1", life_item),
        ("ManaFlask1", mana_item),
    ]
    if charm_base is not None:
        charm_bdef = get_base_def(charm_base)
        charm_item = im.LiteralItem(
            slot="Charm1",
            rarity="Normal",
            name=charm_base,
            base_name=charm_base,
            ilvl=_ilvl_for(charm_base),
            quality=0,
            unique_lines=[],
            notes=f"Stage-legal utility Charm ({charm_base}, req Lv {charm_bdef.req_lv})",
        )
        finalize_unified_item(charm_item, base_def=charm_bdef)
        out_items.append(("Charm1", charm_item))

        if int(charm_slots) >= 2:
            c2_base = next(
                (
                    c
                    for c in ("Staunching Charm", "Stone Charm", "Thawing Charm")
                    if c != charm_base and get_base_def(c).req_lv <= max_lv
                ),
                None,
            )
            if c2_base is not None:
                c2_bdef = get_base_def(c2_base)
                charm2_item = im.LiteralItem(
                    slot="Charm2",
                    rarity="Normal",
                    name=c2_base,
                    base_name=c2_base,
                    ilvl=_ilvl_for(c2_base),
                    quality=0,
                    unique_lines=[],
                    notes=f"Stage-legal secondary utility Charm ({c2_base}, req Lv {c2_bdef.req_lv})",
                )
                finalize_unified_item(charm2_item, base_def=c2_bdef)
                out_items.append(("Charm2", charm2_item))

    return tuple(out_items)


def build_stage_flasks_and_charms(
    stage: StageSpec, char_lv: int | None = None, *, charm_slots: int = 1
) -> dict[str, im.LiteralItem]:
    """Build stage-legal instant Life/Mana flasks + utility Charm(s) (cached templates, deep-copied outputs)."""
    lv = int(stage.char_lv if char_lv is None else char_lv)
    cs = max(1, int(charm_slots))
    return {slot: _clone_literal_item(it) for slot, it in _build_stage_flasks_and_charms_cached(stage, lv, cs)}


@dataclass(frozen=True)
class UniqueCatalogEntry:
    """One verified PoE2 1.0+ unique item candidate with real market price and builder."""

    name: str
    slot: str
    req_lv: int
    weapon_classes: tuple[str, ...]
    price_div: float
    builder: Callable[[str], im.LiteralItem]


@functools.lru_cache(maxsize=256)
def _make_unified_mageblood_cached(tier: str, slot: str, legacies_t: tuple[str, ...] | None) -> im.LiteralItem:
    t = str(tier).strip().lower()
    chosen: tuple[str, ...] | None = None
    if legacies_t is not None:
        raw = tuple(str(x) for x in legacies_t)
        for leg in raw:
            if leg not in im.MAGEBLOOD_LEGACY_BASE:
                raise KeyError(f"Unknown Mage's Legacy {leg!r}; expected one of {sorted(im.MAGEBLOOD_LEGACY_BASE)}")
        if len(raw) == 3:
            chosen = (raw[0], *raw)
        elif len(raw) == 4:
            chosen = raw
        else:
            raise ValueError(f"Mageblood must have 3 or 4 Mage's Legacies, got {len(raw)}")
    mb = im.make_mageblood(t, legacies=chosen, slot=slot) if chosen is not None else im.make_mageblood(t, slot=slot)
    clean_lines = [
        ln.split("): ", 1)[1].strip() if (ln.startswith("Mageblood Legacy (") and "): " in ln) else ln
        for ln in mb.unique_lines
    ]
    item = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name=mb.name,
        base_name=mb.base_name,
        ilvl=mb.ilvl,
        quality=0,
        unique_lines=clean_lines,
        notes=mb.notes,
    )
    finalize_unified_item(item, req_lv_override=mb.req_lv)
    return item


def make_unified_mageblood(
    tier: str = "chase",
    *,
    slot: str = "Belt1",
    legacies: Sequence[str] | None = None,
) -> im.LiteralItem:
    """PoE2 1.0 ``Mageblood`` emitting clean PoB2-parseable lines (no ``'Mageblood Legacy (...): '`` prefix).

    Priority-1 ``data/poe2db_1.0/Mageblood.txt`` (lines 90-95, 535, 577-581):
    - ``Legacy of Jade`` grants ``+2000 to Evasion Rating`` (scaled by ``1 + n_dups * dup_effect / 100``).
    - Duplicate Mage's Legacies are allowed (each duplicate grants ``25-50%`` increased effect, capped at
      ``40%`` per ``roll_policy``), while only one instance of each distinct legacy applies its bonus.

    ``legacies`` accepts 4 Mage's Legacies (duplicates allowed) or 3 legacies (first is prepended to form a
    duplicate pair, matching the optimizer's 4-tuple keys; the default preset is
    Diamond/Diamond/Quicksilver/Bismuth = +105% Crit, +42% MS, +63% all Ele Res).
    """
    legs_t = tuple(str(x) for x in legacies) if legacies is not None else None
    return _clone_literal_item(_make_unified_mageblood_cached(str(tier), str(slot), legs_t))


@functools.lru_cache(maxsize=512)
def _legal_uniques_cached(
    slot: str,
    stage: StageSpec,
    spec: BuildSpec,
) -> tuple[UniqueCatalogEntry, ...]:
    prices = load_unique_market_prices()
    all_entries: tuple[UniqueCatalogEntry, ...] = (
        UniqueCatalogEntry(
            "Hinekora's Sight",
            "Amulet1",
            24,
            (),
            prices.get("Hinekora's Sight", 0.1132),
            lambda t: im.make_hinekoras_sight(t),
        ),
        UniqueCatalogEntry(
            "Cloak of Flame",
            "BodyArmour1",
            22,
            (),
            prices.get("Cloak of Flame", 0.0383),
            lambda t: im.make_cloak_of_flame(t),
        ),
        UniqueCatalogEntry(
            "Blood Price",
            "Helm1",
            51,
            (),
            prices.get("Blood Price", 1.26),
            lambda t: make_blood_price(t),
        ),
        UniqueCatalogEntry(
            "Oro's Sacrifice",
            "Weapon1",
            54,
            ("Two Hand Swords",),
            prices.get("Oro's Sacrifice", 0.2309),
            lambda t: make_oros_sacrifice(t),
        ),
        UniqueCatalogEntry(
            "Soul Tether", "Belt1", 20, (), prices.get("Soul Tether", 0.0058), lambda t: im.make_soul_tether(t)
        ),
        UniqueCatalogEntry(
            "Mageblood",
            "Belt1",
            55,
            (),
            prices.get("Mageblood", 250.0),
            lambda t: make_unified_mageblood(t),
        ),
        UniqueCatalogEntry(
            "Original Sin",
            slot if slot.rstrip("123") == "Ring" else "Ring1",
            20,
            (),
            prices.get("Original Sin", 1.43),
            lambda _t, _sl=slot: make_original_sin(slot=_sl),
        ),
        UniqueCatalogEntry(
            "Kalandra's Touch",
            slot if slot.rstrip("123") == "Ring" else "Ring2",
            60,
            (),
            prices.get("Kalandra's Touch", 27.0),
            lambda _t, _sl=slot: im.make_kalandras_touch(slot="Ring1" if _sl == "Ring1" else "Ring2"),
        ),
        UniqueCatalogEntry(
            "Lavianga's Spirits",
            "ManaFlask1",
            49,
            (),
            prices.get("Lavianga's Spirits", 1.70),
            lambda t: im.make_laviangas_spirits(t),
        ),
        UniqueCatalogEntry(
            "Cradle of Blood",
            "ManaFlask1",
            60,
            (),
            prices.get("Cradle of Blood", 12.0),
            lambda _t: make_cradle_of_blood(),
        ),
        UniqueCatalogEntry(
            "Belmund's Bane",
            "Weapon1",
            61,
            ("Daggers",),
            prices.get("Belmund's Bane", 67.1),
            lambda _t: make_belmunds_bane(),
        ),
        UniqueCatalogEntry(
            "Greentusk",
            "Offhand3",
            10,
            ("One Hand Swords",),
            prices.get("Greentusk", 0.1886),
            lambda _t: make_greentusk(),
        ),
        UniqueCatalogEntry(
            "Valako's Roar", "Charm1", 5, (), prices.get("Valako's Roar", 0.25), lambda _t: make_valakos_roar()
        ),
    )

    slot_norm = slot.rstrip("123")
    allowed_weaps = set(spec.allowed_weapon_classes)
    out: list[UniqueCatalogEntry] = []
    for e in all_entries:
        if e.slot.rstrip("123") != slot_norm:
            continue
        if e.req_lv > stage.ilvl_cap or e.req_lv > stage.char_lv:
            continue
        if e.weapon_classes and not (set(e.weapon_classes) & allowed_weaps):
            continue
        if stage.is_campaign:
            continue
        if stage.budget_cap_div is not None and e.price_div > stage.budget_cap_div:
            continue
        out.append(e)
    out.sort(key=lambda e: e.price_div)
    return tuple(out)


def legal_uniques_for_stage(
    slot: str,
    stage: StageSpec,
    spec: BuildSpec,
) -> list[UniqueCatalogEntry]:
    """Return Priority-1 legal uniques for ``slot`` at ``stage`` respecting level, weapon class, and budget."""
    from sebbuild_poe2.unified import uniques_engine as ue

    banned = ue.BANNED_UNIQUES
    return [e for e in _legal_uniques_cached(str(slot), stage, spec) if e.name not in banned]
