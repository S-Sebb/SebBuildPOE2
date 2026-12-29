"""Unified Priority-1 PoE2 1.0+ character resolver, hit evaluator, and chronological combat simulator.

ONE single engine shared by ALL builds across ALL 10 stages (Acts 1–6 campaign and Endgame):
- Direct reuse of ``core.item_model.aggregate_loadout(..., bases=...)`` (zero global ``im.BASES`` mutation).
- Strict canonical gear stat key mapping (``GEAR_STAT_KEY_MAP``) covering every ``parse_mod_line`` key.
- Strict Weapon Set I / II / III passive, mastery, item, and Spirit isolation (plus WS3 ``Engage``).
- Data-driven ``SkillSpec`` properties (zero scattered skill-name branches) & fast hit-memo caching.
- Independent chronological ``self_life_ledger`` (zero Life Flask, zero enemy-hit Recoup) for ``self_drain_ok``.
"""

from __future__ import annotations

import functools
import inspect
import itertools
import json
import math
import re
import unicodedata
from collections import OrderedDict, defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from sebbuild_poe2.core import campaign_choices as cc_mod
from sebbuild_poe2.core import fun_comfort as fc
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import unique_primitives as up
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

#: Exact 33 legacy bespoke uniques already hand-modeled in ``sim.py`` / ``uniques_engine.MODELED_BESPOKE_UNIQUES``.
#: ``unique_primitives.py`` hooks MUST skip these so upsides/downsides are never double-counted.
_LEGACY_SIM_HANDLED_UNIQUES: frozenset[str] = frozenset(
    {
        "Abyssus",
        "Atziri's Disdain",
        "Atziri's Splendour",
        "Blood Price",
        "Cloak of Defiance",
        "Cloak of Flame",
        "Constricting Command",
        "Darkness Enthroned",
        "Ghostwrithe",
        "Hand of Wisdom and Action",
        "Headhunter",
        "Hinekora's Sight",
        "Ingenuity",
        "Kalandra's Touch",
        "Kaom's Heart",
        "Lightning Coil",
        "Loreweave",
        "Mageblood",
        "Maligaro's Virtuosity",
        "Ming's Heart",
        "Morior Invictus",
        "Original Sin",
        "Oro's Sacrifice",
        "Pillar of the Caged God",
        "Ryslatha's Coil",
        "Skin of the Loyal",
        "Soul Tether",
        "Temporalis",
        "The Brass Dome",
        "The Everlasting Gaze",
        "Ventor's Gamble",
        "Widowhail",
        "Xoph's Blood",
        "Yoke of Suffering",
    }
)

SkillRole = Literal["boss", "clear", "travel", "utility", "banner", "warcry", "mark", "herald", "spirit"]
CombatContext = Literal["boss", "clear", "expedition"]

# Priority-1 PoE2 1.0 notable / ascendancy / keystone node IDs (`data/reference/tree-1.0.0.json`)
NODE_RAW_POWER = "51184"
NODE_FRANTIC_FIGHTER = "59208"
NODE_MASTERY_CONVICTION = "13437"
NODE_MASTERY_MALICE = "8478"
NODE_MASTERY_PINPOINT = "49122"
NODE_MASTERY_RUIN = "32805"
NODE_MASTERY_DETERMINATION = "46444"
NODE_KARUI_ARTEFACTS = "49874"
NODE_SUNDER_MY_ENEMIES = "63713"
NODE_LEAD_THE_CRUSADE = "52121"
NODE_DEFENSIVE_STYLES = "57008"
NODE_LEAD_ME_THROUGH_GRACE = "8143"
NODE_PROTECT_ME_FROM_HARM = "65173"
NODE_MANIFOLD_MASTER = "50042"
NODE_THREADS_OF_CHAOS = "3781"
NODE_CHAYULAS_GIFT = "59759"
NODE_LUCID_DREAMING = "52395"
NODE_ARCHON_OF_CHAYULA = "34567"
NODE_RUNIC_MERIDIANS = "39552"
NODE_WHISPERS_OF_DOOM = "47759"

KS_CHAOS_INOCULATION = "56349"
KS_BLOOD_MAGIC = "51749"
KS_MIND_OVER_MATTER = "45918"
KS_ELDRITCH_BATTERY = "57513"
KS_RESOLUTE_TECHNIQUE = "44017"
KS_AVATAR_OF_FIRE = "18684"
KS_IRON_REFLEXES = "28492"
KS_GIANTS_BLOOD = "32349"

_TWO_HAND_WEAPON_CLASSES: frozenset[str] = frozenset(
    {
        "Two Hand Swords",
        "Two Hand Axes",
        "Two Hand Maces",
        "Quarterstaves",
        "Bows",
        "Crossbows",
        "Staves",
        "Talismans",
    }
)
_ONE_HAND_WEAPON_CLASSES: frozenset[str] = frozenset(
    {
        "One Hand Swords",
        "One Hand Axes",
        "One Hand Maces",
        "Daggers",
        "Claws",
        "Flails",
        "Spears",
        "Wands",
        "Sceptres",
    }
)


def _tier_rank(tier: str) -> int:
    t = str(tier or "").strip().lower()
    if t in ("campaign", "act1", "act2", "act3", "act4", "act5", "act6") or t.startswith("act"):
        return 0
    return {"early": 1, "mid": 2, "late": 3, "chase": 4}.get(t, 3)


def _toks(raw: str) -> list[str]:
    return raw.split()


_ID_KEYS_RAW = (
    "str dex int all_attr pct_attr pct_str pct_dex pct_int life_flat life_pct mana_flat mana_pct armour_flat armour_pct evasion_flat "
    "evasion_pct es_flat es_pct inc_block block_pct armour_to_ele armour_to_fire phys_taken_as_fire phys_dr_pct "
    "life_as_extra_es_pct fire_res cold_res light_res chaos_res all_ele_res max_fire_res max_cold_res "
    "max_light_res max_chaos_res acc_flat acc_pct attack_speed skill_speed crit_chance_inc crit_dmg_bonus "
    "move_speed inc_aoe inc_area inc_proj inc_projectile inc_sword inc_2h inc_dagger inc_bow "
    "inc_generic_dmg inc_attack inc_melee inc_phys inc_cold inc_fire inc_light inc_ele inc_chaos "
    "pen_ele pen_cold pen_fire pen_light inc_bleed_mag cdr cdr_inc "
    "inc_mana_leeched melee_gem_lv all_gem_lv corrupted_gem_lv life_regen_flat life_regen_pct mana_regen_pct "
    "phys_life_leech phys_mana_leech inc_life_leeched life_leech_speed_pct inc_life_regen_rate "
    "less_life_regen_rate_pct inc_life_recovery_rate life_recovery_inc inc_es_recovery_rate mana_recovery_inc "
    "cost_efficiency attack_cost_efficiency "
    "mana_cost_converted_to_life mana_cost_inc life_cost_inc "
    "fortified_flask_mom_pct celestial_concoction "
    "rage_on_hit rage_on_melee_hit max_rage spirit extra_skill_slots laviangas_base_mps ele_to_chaos_100 "
    "belmunds_bane_impales greentusk_parry_engage es_degen_pct_per_sec soul_tether "
    "crit_ignores_ele_res inevitable_attack_crits blood_price_pct boss_life_reserved_pct "
    "infinite_shades max_darkness shade_limit shade_dur_inc skill_dur_inc deflect_prevent_pct "
    "flask_inc_amount_pct flask_charges_per_second flask_reduced_amount_pct flask_mana_rec_inc "
    "flask_life_rec_inc flask_charges_gained_inc flask_charges_used_red flask_no_consume_chance "
    "flask_duration_inc mana_flask_charges_per_s life_flask_charges_per_s instant_life_flask "
    "mana_on_kill mana_on_kill_pct recover_life_on_kill "
    "item_rarity life_regen_to_es life_flask_overflow mana_cost_to_life_corrupted "
    "max_frenzy_charges max_power_charges recoup_life_pct recoup_mana_pct "
    "spell_gem_lv fire_gem_lv cold_gem_lv lightning_gem_lv chaos_spell_gem_lv "
    "physical_spell_gem_lv elemental_gem_lv minion_gem_lv no_spirit "
    "life_to_es_conv_pct self_life_degen_pct item_rarity_per_socket soul_core_effect_pct "
    "augment_also_body socketed_augment_effect_pct phys_taken_as_light phys_taken_as_cold "
    "phys_taken_as_chaos life_recovery_rate_inc es_recharge_rate_inc life_on_kill "
    "spirit_pct spirit_res_eff extra_phys extra_fire extra_cold extra_light extra_chaos "
    "ingenuity_ring_eff_pct loreweave_max_res mageblood_charm_slots atziris_splendour_target "
    "damage_bypasses_es_pct yoke_inc_dmg_per_ailment reduced_ele_ailment_dur_pct "
    "non_fire_taken_as_fire_pct abyssus_phys_min_per_rage abyssus_phys_max_per_rage "
    "abyssus_inc_phys_taken_per_rage abyssus_life_on_kill_per_rage "
    "ryslatha_less_min_phys_pct ryslatha_more_max_phys_pct widowhail_quiver_eff_pct "
    "flat_cd_s mana_as_extra_es_pct uncapped_fire_res_to_armour "
    "uncapped_cold_res_to_es uncapped_light_res_to_evasion mom_pct "
    "attr_req_inc_pct cast_speed _unique_price_div "
    "avatar_of_fire cannot_reroll_crit inc_spell less_attack_dmg_pct "
    "less_skill_speed_pct presence_enemy_fire_res uncapped_chaos_res_to_ailment_thresh "
    "extra_phys_cold extra_phys_fire extra_phys_light extra_phys_chaos "
    "extra_ele_phys extra_ele_cold extra_ele_fire extra_ele_light extra_ele_chaos "
    "ailment_mag_inc armour_break_flat armour_break_inc armour_pct_per_rage armour_to_chaos "
    "attack_base_crit_flat attack_crit_chance_inc attack_crit_dmg_bonus attack_gem_lv attack_life_on_hit "
    "bleed_faster_pct blocked_dmg_recoup_mana_pct blocked_hit_dmg_taken_pct cannot_be_ignited "
    "cannot_be_light_stunned charm_charges_gained_inc charm_charges_per_second charm_charges_used_red "
    "charm_duration_inc chill_mag_inc cold_spell_gem_lv crit_chance_taken_red_pct crit_dmg_taken_red_pct "
    "curse_gem_lv curse_mag_inc damaging_ailment_mag_inc ele_ailment_threshold_inc "
    "es_recharge_delay_faster_pct ev_as_extra_armour_pct ev_to_chaos_dr exposure_effect_inc "
    "extra_endurance_charge_chance_pct extra_frenzy_charge_chance_pct extra_power_charge_chance_pct "
    "fire_spell_gem_lv flammability_immune flammability_mag_inc flask_charge_on_kill_pct "
    "flask_max_charges_inc flask_recovery_rate_inc flat_phys_taken_from_attacks freeze_buildup_inc "
    "herald_gem_lv ignite_mag_inc ignore_armour_ms_pen life_on_block life_on_hit lightning_spell_gem_lv "
    "maim_chance_pct mana_cost_to_life_pct mana_on_hit attack_mana_on_hit mark_gem_lv max_block_pct max_endurance_charges "
    "mana_leech_speed_pct mana_flask_charges_gained "
    "meta_energy_gain_inc more_spell_dmg_pct move_speed_per_frenzy poison_chance_pct proj_speed_inc "
    "projectile_gem_lv reduced_bleed_dur_pct reduced_chill_dur_pct reduced_chill_effect_pct "
    "reduced_freeze_dur_pct reduced_ignite_dur_pct reduced_ignite_effect_pct reduced_poison_dur_pct "
    "reduced_shock_dur_pct reduced_shock_effect_pct shock_chance_inc shock_mag_inc "
    "skill_ms_penalty_red_pct slam_gem_lv socketed_rune_effect_pct spell_crit_chance_inc "
    "spell_crit_dmg_bonus spell_mana_cost_to_life_pct spell_wither_chance_on_hit str_req_inc_pct "
    "stun_buildup_inc stun_recovery_inc stun_thresh_per_rage stun_threshold_flat stun_threshold_inc "
    "surrounded_fewer_enemies "
    "unaffected_by_slows warcry_gem_lv warcry_speed_inc withered_mag_inc "
    "inc_attack_dmg_vs_rare_unique ele_pen_all fire_pen cold_pen light_pen strike_gem_lv "
    "inc_skill_speed_per_corrupted inc_spirit_per_corrupted chaos_res_per_corrupted "
    "extra_random_ele_per_rune spirit_per_idol cursed_enemies_inc_dmg_taken "
    "onslaught_charm added_phys_pct_max_life lucky_block block_dmg_taken_pct "
    "fire_extra_per_block_pct cold_pen_vs_frozen inc_as_while_leeching phys_to_chaos_pct "
    "inc_dmg_vs_immobilised extra_curse_limit "
    "body_armour_pct body_ev_pct body_es_pct cc_ambush instant_max_rage_chance_pct "
    "global_base_crit_flat ignore_enemy_fire_res ignore_enemy_cold_res ignore_enemy_light_res "
    "spell_cost_efficiency attack_aoe_inc spell_aoe_inc mana_recovery_rate_inc life_flask_charges_gained "
    "physical_gem_lv chaos_gem_lv aura_gem_lv minion_inc_dmg minion_inc_life minion_inc_ms "
    "minion_all_ele_res minion_chaos_res aura_reservation_eff_inc companion_reservation_eff_inc "
    "minion_reservation_eff_inc phys_recoup_es_pct ele_recoup_es_pct presence_aoe_inc ally_all_ele_res "
    "tribute inc_ele_res_pct deflect_rating_inc es_to_stun_threshold es_to_ailment_threshold "
    "inc_fire_skill_speed inc_cold_skill_speed inc_light_skill_speed "
    "poison_dur_inc bleed_dur_inc ignite_dur_inc chill_dur_inc freeze_dur_inc pin_dur_inc "
    "poison_mag_inc ignite_faster_pct damaging_ailment_faster_pct damaging_ailment_dur_inc "
    "ailment_chance_inc reduced_ailment_dur_pct inc_bone_dmg inc_plant_dmg inc_spell_area_dmg "
    "melee_strike_range_m aura_mag_inc curse_aoe_inc faster_curse_activation_pct "
    "reduced_curse_effect_on_you_pct curse_cast_speed_inc curse_mana_cost_eff_inc "
    "blind_effect_inc decay_inc pin_buildup_inc impale_mag_inc culling_strike_threshold_inc "
    "max_impales max_poisons spell_proj_speed_inc minion_revive_speed_inc minion_pdr_pct "
    "minion_life_regen_pct companion_inc_ms companion_inc_life companion_all_ele_res "
    "mark_effect_inc warcry_aoe_inc warcry_power_inc empowered_extra_phys_pct "
    "reduced_slow_potency_pct faster_debuff_expiry_pct slower_buff_expiry_pct "
    "life_spent_per_s undead_minion_power "
    "charm_slots charm_slots_delta offering_buff_effect_inc intimidate_on_hit_taken "
    "recoup_speed_inc ailment_threshold_flat max_fire_infusions max_cold_infusions max_light_infusions "
    "str_req_flat dex_req_flat int_req_flat dex_req_inc_pct int_req_inc_pct "
    "more_spell_phys_dmg_pct more_spell_fire_dmg_pct more_spell_cold_dmg_pct more_spell_light_dmg_pct "
    "more_spell_chaos_dmg_pct spell_total_cast_time_add_s lose_life_pct_on_kill lose_mana_pct_on_kill "
    "no_int_mana_bonus es_recharge_delay_set self_bleed_on_hit_chance less_rage_effect_pct "
    "more_global_ev_pct more_global_es_pct bleed_chance_pct base_dmg_to_cold_pct base_dmg_to_fire_pct "
    "runic_ward_max runic_ward_flat extra_fire_per_sacrificial_flame_pct frenzy_per_sec_at_max_sacrificial_flame "
    "vertex_gems_no_attr_req vertex_equipment_no_attr_req "
    "attack_extra_phys attack_extra_fire attack_extra_cold attack_extra_light attack_extra_chaos "
    "way_of_the_stonefist_variant unmodifiable byrnabas_cold_variant raven_touched "
    "desecrated_custom_mod_slots fallen_formation_aura_mode "
    "glob_phys_min glob_phys_max glob_fire_min glob_fire_max glob_cold_min glob_cold_max "
    "glob_light_min glob_light_max glob_chaos_min glob_chaos_max"
)
_ALIAS_KEYS_RAW = (
    "flat_life:life_flat life:life_flat inc_life:life_pct flat_mana:mana_flat mana:mana_flat inc_mana:mana_pct "
    "vertex_skill_gems_no_attr_req:vertex_gems_no_attr_req "
    "flat_phys_min:glob_phys_min flat_phys_max:glob_phys_max flat_fire_min:glob_fire_min flat_fire_max:glob_fire_max "
    "flat_cold_min:glob_cold_min flat_cold_max:glob_cold_max flat_light_min:glob_light_min flat_light_max:glob_light_max "
    "flat_chaos_min:glob_chaos_min flat_chaos_max:glob_chaos_max "
    "flat_phys:glob_phys_min flat_fire:glob_fire_min flat_cold:glob_cold_min flat_light:glob_light_min "
    "global_flat_ar:armour_flat global_flat_armour:armour_flat inc_armour:armour_pct global_flat_ev:evasion_flat "
    "evasion:evasion_flat inc_evasion:evasion_pct global_flat_es:es_flat inc_es:es_pct "
    "ev_to_deflection_pct:ev_to_deflect deflection_dmg_prevented_pct:deflect_prevent_pct "
    "phys_taken_as_fire_pct:phys_taken_as_fire dmg_taken_from_mana_before_life_pct:mom_pct flat_acc:acc_flat "
    "global_flat_acc:acc_flat accuracy:acc_flat inc_acc:acc_pct inc_as:attack_speed inc_skill_speed:skill_speed "
    "inc_crit:crit_chance_inc inc_crit_dmg:crit_dmg_bonus crit_mult_flat:crit_dmg_bonus inc_ms:move_speed "
    "inc_dmg:inc_generic_dmg inc_atk_dmg:inc_attack inc_ele_attack_dmg:inc_ele_attack "
    "inc_empowered_dmg:inc_empowered inc_attack_dmg_surrounded:inc_atk_while_surrounded "
    "inc_dmg_vs_rare_unique:dmg_vs_rare_unique gain_extra_fire_pct:extra_fire gain_extra_cold_pct:extra_cold "
    "gain_extra_lightning_pct:extra_light gain_extra_chaos_pct:extra_chaos "
    "extra_fire_all:extra_fire extra_cold_all:extra_cold extra_light_all:extra_light extra_chaos_all:extra_chaos "
    "life_leech:phys_life_leech "
    "mana_leech:phys_mana_leech cost_eff:cost_efficiency mana_cost_efficiency:mana_cost_eff "
    "life_cost_efficiency:life_cost_eff all_skill_lv:all_gem_lv "
    "lightning_res:light_res max_lightning_res:max_light_res flat_spirit:spirit "
    "inc_str_pct:pct_str inc_dex_pct:pct_dex inc_int_pct:pct_int "
    "strength:str dexterity:dex intelligence:int "
    "extra_lightning:extra_light crit_chance:crit_chance_inc crit_damage_bonus:crit_dmg_bonus "
    "movement_speed:move_speed mana_regen_rate:mana_regen_pct life_regen_rate:inc_life_regen_rate "
    "life_regen_rate_inc:inc_life_regen_rate "
    "armour_body_armour:body_armour_pct evasion_body_armour:body_ev_pct es_body_armour:body_es_pct "
    "reduced_crit_dmg_taken:crit_dmg_taken_red_pct "
    "cooldown_recovery:cdr_inc cooldown_recovery_suffix:cdr_inc "
    "skill_effect_duration:skill_dur_inc skill_effect_duration_suffix:skill_dur_inc "
    "damage_taken_from_mana:mom_pct recover_mana_on_kill:mana_on_kill "
    "corrupted_gem_mana_to_life_pct:mana_cost_to_life_corrupted "
    "dmg_bypasses_es_pct:damage_bypasses_es_pct "
    "flask_charges_gained:flask_charges_gained_inc flask_duration:flask_duration_inc "
    "acc_inc:acc_pct flask_amount_recovered_inc:flask_inc_amount_pct "
    "mana_regeneration:mana_regen_pct recover_mana_kill:mana_on_kill_pct "
    "amount_mana_leeched:inc_mana_leeched mana_costs_converted_life:mana_cost_to_life_pct "
    "mana_recovery_flask:flask_mana_rec_inc flask_mana_recovery:flask_mana_rec_inc "
    "mana_flask_charge:mana_flask_charges_gained mana_flask_charges_gained_inc:mana_flask_charges_gained "
    "flask_charge:flask_charges_gained_inc damage_recoup_mana:recoup_mana_pct "
    "inc_attack_dmg:inc_attack inc_bow_dmg:inc_bow inc_melee_dmg:inc_melee "
    "proj_dmg_inc:inc_proj skill_gem_lv:all_gem_lv inc_spirit:spirit_pct"
)
_IGN_KEYS_RAW = (
    "augment_socket_override blood_magic boss_soul_eater "
    "cannot_be_blinded cannot_be_light_stunned_deflected "
    "fidelio_curtain_call full_mana_threshold_pct "
    "glancing_blows glory_max_rage inc_crit_dmg_power_charge_recent inc_deflection_while_moving "
    "inc_life_regen_per_soul inc_skill_speed_full_mana "
    "instant_flask_recovery_pct "
    "kalandras_touch laviangas_spirits life_degen_per_sec_with_soul "
    "life_regen_overflow lose_all_power_charges_at_max lose_all_rage_at_max "
    "lunaris_ambush melee_strike_range_pct no_attr_requirements no_phys_dmg "
    "only_soul_cores phys_blood_loss_pct power_charge_remnant_chance_pct random_charge_on_max_rage_cd "
    "soul_eater sulphur_consecrated_ground "
    "tailwind_on_stealth vaal_pact "
    "all_attrs_per_socket all_ele_res_per_socket chaos_res_per_socket "
    "global_def_pct_per_socket life_per_socket life_regen_per_socket "
    "mana_per_socket reduced_crit_taken_per_socket spirit_per_socket "
    "stun_thresh_per_socket"
)

GEAR_STAT_KEY_MAP: Mapping[str, str | None] = {
    **{k: k for k in _toks(_ID_KEYS_RAW)},
    **dict(pair.split(":") for pair in _toks(_ALIAS_KEYS_RAW)),
    **dict.fromkeys(_toks(_IGN_KEYS_RAW), None),
}

# Canonical Pale Sovereign's Demand parsed stat keys that currently have no combat/defence consumer in sim.py.
_UNCONSUMED_PALE_SOVEREIGN_STAT_KEYS: frozenset[str] = frozenset(
    {
        "ailment_chance_inc",
        "ally_all_ele_res",
        "armour_break_inc",
        "armour_to_chaos",
        "attack_aoe_inc",
        "aura_mag_inc",
        "aura_reservation_eff_inc",
        "bleed_dur_inc",
        "blind_effect_inc",
        "cc_ambush",
        "chill_dur_inc",
        "chill_mag_inc",
        "companion_all_ele_res",
        "companion_inc_life",
        "companion_inc_ms",
        "companion_reservation_eff_inc",
        "crit_dmg_taken_red_pct",
        "culling_strike_threshold_inc",
        "curse_aoe_inc",
        "curse_cast_speed_inc",
        "curse_mana_cost_eff_inc",
        "damaging_ailment_dur_inc",
        "damaging_ailment_faster_pct",
        "decay_inc",
        "ele_ailment_threshold_inc",
        "ele_recoup_es_pct",
        "empowered_extra_phys_pct",
        "es_recharge_delay_faster_pct",
        "es_to_ailment_threshold",
        "es_to_stun_threshold",
        "faster_curse_activation_pct",
        "faster_debuff_expiry_pct",
        "freeze_buildup_inc",
        "freeze_dur_inc",
        "ignite_dur_inc",
        "ignite_faster_pct",
        "impale_mag_inc",
        "instant_max_rage_chance_pct",
        "life_flask_charges_gained",
        "mark_effect_inc",
        "max_block_pct",
        "max_impales",
        "max_poisons",
        "melee_strike_range_m",
        "meta_energy_gain_inc",
        "minion_all_ele_res",
        "minion_chaos_res",
        "minion_inc_dmg",
        "minion_inc_life",
        "minion_inc_ms",
        "minion_life_regen_pct",
        "minion_pdr_pct",
        "minion_reservation_eff_inc",
        "minion_revive_speed_inc",
        "phys_recoup_es_pct",
        "pin_buildup_inc",
        "pin_dur_inc",
        "poison_dur_inc",
        "poison_mag_inc",
        "presence_aoe_inc",
        "recoup_mana_pct",
        "reduced_ailment_dur_pct",
        "reduced_bleed_dur_pct",
        "reduced_chill_effect_pct",
        "reduced_curse_effect_on_you_pct",
        "reduced_freeze_dur_pct",
        "reduced_ignite_effect_pct",
        "reduced_shock_effect_pct",
        "reduced_slow_potency_pct",
        "shock_chance_inc",
        "shock_mag_inc",
        "slower_buff_expiry_pct",
        "spell_aoe_inc",
        "spell_proj_speed_inc",
        "stun_buildup_inc",
        "stun_threshold_flat",
        "stun_threshold_inc",
        "warcry_aoe_inc",
        "warcry_power_inc",
        "withered_mag_inc",
    }
)

# Priority-1 PoE2 1.0 (GGPK `Data/Bases/flask.lua:140-327`) base flask tables: (amount, duration_s, max_charges, charges_per_use)
_MANA_FLASK_BASES: Mapping[str, tuple[float, float, float, float]] = {
    "Lesser Mana Flask": (50.0, 2.0, 60.0, 10.0),
    "Medium Mana Flask": (70.0, 3.0, 65.0, 10.0),
    "Greater Mana Flask": (90.0, 2.5, 70.0, 10.0),
    "Grand Mana Flask": (110.0, 2.5, 75.0, 10.0),
    "Giant Mana Flask": (165.0, 3.5, 75.0, 10.0),
    "Colossal Mana Flask": (165.0, 2.5, 75.0, 10.0),
    "Gargantuan Mana Flask": (185.0, 2.0, 75.0, 10.0),
    "Transcendent Mana Flask": (285.0, 3.5, 75.0, 10.0),
    "Ultimate Mana Flask": (310.0, 3.0, 75.0, 10.0),
}
_LIFE_FLASK_BASES: Mapping[str, tuple[float, float, float, float]] = {
    "Lesser Life Flask": (50.0, 3.0, 60.0, 10.0),
    "Medium Life Flask": (90.0, 5.0, 65.0, 10.0),
    "Greater Life Flask": (150.0, 4.0, 70.0, 10.0),
    "Grand Life Flask": (260.0, 5.0, 75.0, 10.0),
    "Giant Life Flask": (340.0, 4.0, 75.0, 10.0),
    "Colossal Life Flask": (450.0, 4.0, 75.0, 10.0),
    "Gargantuan Life Flask": (710.0, 5.0, 75.0, 10.0),
    "Transcendent Life Flask": (840.0, 4.0, 75.0, 10.0),
    "Ultimate Life Flask": (920.0, 3.0, 75.0, 10.0),
}


def _fold_ascii_lower(name: str) -> str:
    return unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii").lower().strip()


def _smooth_ms_cov(move_speed_pct: float) -> float:
    """Smooth, strictly increasing MS coverage curve with tanh diminishing returns above +45%."""
    ms = float(move_speed_pct)
    raw = (0.85 + ms / 100.0) if ms <= 45.0 else (1.30 + 0.25 * math.tanh((ms - 45.0) / 45.0))
    return max(0.45, raw)


_LEDGER_HAS_LEECH_RATE_MULT: bool = "leech_rate_mult" in inspect.signature(sc.LeechSustainLedger.__init__).parameters

__all__ = [
    "GEAR_STAT_KEY_MAP",
    "KS_AVATAR_OF_FIRE",
    "KS_BLOOD_MAGIC",
    "KS_CHAOS_INOCULATION",
    "KS_ELDRITCH_BATTERY",
    "KS_GIANTS_BLOOD",
    "KS_IRON_REFLEXES",
    "KS_MIND_OVER_MATTER",
    "KS_RESOLUTE_TECHNIQUE",
    "BuildState",
    "EquippedSkill",
    "EvalBaseContext",
    "HitBreakdown",
    "ResolvedWeaponSetStats",
    "SimResult",
    "TimelineReport",
    "effective_passive_budget",
    "evaluate_build_state",
    "evaluate_passive_swap_delta",
    "evaluate_skill_hit",
    "has_frenzy_charge_generator",
    "has_valid_impale_source",
    "paid_ascendancy_point_count",
    "prepare_passive_eval_context",
    "resolve_character_stats",
    "simulate_timeline",
]


# ===========================================================================
# 1. Unified State & Result Data Structures
# ===========================================================================


@dataclass(frozen=True)
class EquippedSkill:
    name: str
    supports: tuple[str, ...] = ()
    gem_lv: int = 20
    quality: int = 20
    weapon_sets: frozenset[int] = frozenset({1, 2})
    role: SkillRole = "boss"
    enabled: bool = True
    is_ascendancy_granted: bool = False
    primed: bool = False
    channel_s: float = 0.0
    distance_m: float = 1.0
    corrupted: bool = False
    alt_quality: bool = False
    trigger_parent: str | None = None


@dataclass
class BuildState:
    spec: BuildSpec
    stage: StageSpec
    ascendancy_id: str = ""
    asc_nodes: tuple[str, ...] = ()
    shared_nodes: tuple[str, ...] = ()
    ws1_nodes: tuple[str, ...] = ()
    ws2_nodes: tuple[str, ...] = ()
    ws3_nodes: tuple[str, ...] = ()
    travel_map: Mapping[str, str] = field(default_factory=dict)
    disconnected_nodes: tuple[str, ...] = ()
    anoint_node: str | None = None
    jewels: Mapping[str, je.Jewel] = field(default_factory=dict)
    items: Mapping[str, im.LiteralItem] = field(default_factory=dict)
    skills: tuple[EquippedSkill, ...] = ()
    campaign_choices: mech.CampaignChoices = field(default_factory=mech.CampaignChoices)
    asc_choices: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class ResolvedWeaponSetStats:
    weapon_set: int
    strength: int
    dexterity: int
    intelligence: int
    max_life: float
    max_mana: float
    max_es: float
    armour: float
    evasion_base: float
    evasion_pre_pmfh: float
    evasion_effective: float
    wind_dancer_ev_mult: float
    ghost_dance_es_regen_s: float
    accuracy: float
    mana_regen_s: float
    life_regen_s: float
    life_on_kill_pct: float
    life_leech_pct: float
    mana_leech_pct: float
    move_speed_pct: float
    fire_res_raw: float
    cold_res_raw: float
    light_res_raw: float
    chaos_res_raw: float
    max_fire_res: float
    max_cold_res: float
    max_light_res: float
    max_chaos_res: float
    loadout: im.LoadoutAggregation
    gear_stats: dict[str, float]
    weapon_classes: tuple[str, ...]
    tree_stats: dict[str, float]
    phys_hits_lucky: bool = False
    final_strike_twice: bool = False
    empowered_attacks_impale: bool = False
    ambush_corrupted_blood_frac: float = 0.0
    ele_to_chaos_100: bool = False
    threads_of_chaos_element: str | None = None
    lead_me_through_grace: bool = False
    protect_me_from_harm: bool = False
    chayulas_gift: bool = False
    lucid_dreaming: bool = False
    has_manifold_master: bool = False
    has_celestial_concoction: bool = False
    belmunds_bane_impales: int = 0
    greentusk_parry_engage: bool = False
    chaos_inoculation: bool = False
    blood_magic: bool = False
    mind_over_matter: bool = False
    eldritch_battery: bool = False
    resolute_technique: bool = False
    avatar_of_fire: bool = False
    iron_reflexes: bool = False
    giants_blood: bool = False
    max_rage: int = 30
    rage_on_melee_hit: int = 0
    presence_radius_m: float = 4.0
    active_nodes: frozenset[str] = frozenset()
    crit_ignores_ele_res: bool = False
    inevitable_attack_crits: bool = False
    blood_price_pct: float = 0.0
    boss_life_reserved_pct: float = 0.0
    added_phys_pct_of_life_cost: float = 0.0
    life_regen_pct_s: float = 0.0
    life_regen_flat_s: float = 0.0
    life_regen_rate_mult: float = 1.0
    life_recovery_rate_mult: float = 1.0
    mana_recovery_rate_mult: float = 1.0
    inc_mana_leeched_pct: float = 0.0
    inc_life_leeched_pct: float = 0.0
    max_darkness: int = 30
    shade_limit_bonus: int = 0
    flesh_crucible_less_damage: float = 1.0
    lead_the_crusade_mode: str = ""
    defensive_styles_mode: str = ""
    lucid_flame_color: str = "purple"
    mana_flask_rate_boss_s: float = 0.0
    mana_flask_rate_clear_s: float = 0.0
    life_flask_rate_boss_s: float = 0.0
    life_flask_rate_clear_s: float = 0.0
    ambush_lucky_frac: float = 0.0
    # Wave 3: Equipment Item Rarity & bespoke PoE2 1.0+ unique mechanics
    item_rarity_pct: float = 0.0
    has_atziris_acuity: bool = False
    has_ryslathas_coil: bool = False
    has_doryanis_prototype: bool = False
    has_defiance_of_destiny: bool = False
    has_yoke_of_suffering: bool = False
    has_xophs_blood: bool = False
    has_aegis_aurora: bool = False
    has_sacred_flame: bool = False
    has_brass_dome: bool = False
    has_maligaros_virtuosity: bool = False
    has_howa: bool = False
    temporalis_flat_cdr_s: float = 0.0
    self_life_degen_pct_s: float = 0.0
    corrupted_mana_to_life_pct: float = 0.0
    has_flask_equipped: bool = False
    has_life_flask_equipped: bool = False
    has_mana_flask_equipped: bool = False
    has_shield: bool = False
    cannot_evade: bool = False
    cannot_block: bool = False
    no_life_regen: bool = False
    no_mana_regen: bool = False
    max_endurance_charges: int = 3
    has_endurance_charge_gen: bool = False
    has_external_ignite_source: bool = False
    has_external_pin_source: bool = False
    has_active_attack_skill: bool = False
    n_distinct_cd_skills: int = 0
    poison_stacks: float = 0.0
    life_recovery_rate_red_pct: float = 0.0
    proj_speed_inc_pct: float = 0.0
    life_reserved_pct: float = 0.0
    has_abyssus: bool = False
    has_atziris_disdain: bool = False
    has_her_declaration: bool = False
    has_oisins_oath: bool = False
    yoke_inc_dmg_per_ailment_pct: float = 17.5
    reduced_ele_ailment_dur_pct: float = 0.0
    non_fire_taken_as_fire_pct: float = 0.0
    abyssus_phys_min_per_rage: float = 0.0
    abyssus_phys_max_per_rage: float = 0.0
    abyssus_inc_phys_taken_per_rage: float = 0.0
    abyssus_life_on_kill_per_rage: float = 0.0
    ryslatha_less_min_phys_pct: float = 30.0
    ryslatha_more_max_phys_pct: float = 35.0
    es_recharge_rate_inc: float = 0.0
    inc_es_recovery_rate: float = 0.0
    life_leech_speed_pct: float = 0.0
    life_regen_to_es: bool = False
    unreserved_max_life: float = 1.0
    # v16b: non-legacy unique primitives, granted keystones, and Bonded rune state
    equipped_prims: tuple[tuple[str, Mapping[str, Any]], ...] = ()
    granted_keystones: frozenset[str] = frozenset()
    can_use_bonded: bool = False
    # v20e: Frenzy Charge / Sword / Dagger Priority-1 stat fields
    max_frenzy_charges: int = 3
    has_external_electrocute_source: bool = False
    move_speed_per_frenzy: float = 0.0
    parried_debuff_extra_s: float = 0.0
    vampiric_strikes_cd_s: float = 0.0
    ruin_extra_empowered: int = 0
    greentusk_keeps_parried: bool = False
    armour_to_ele_pct: float = 0.0
    life_recoup_pct: float = 0.0
    phys_dr_pct: float = 0.0
    # v20h: mana sustain / leech speed / flask scaling / Karui Artefacts guard
    mana_regen_inc_pct: float = 0.0
    mana_flask_recovery_inc_pct: float = 0.0
    mana_leech_speed_pct: float = 0.0
    mana_flask_guard_amt: float = 0.0
    mana_flask_removes_life_pct: float = 0.0
    # v20i: Surrounded threshold & boss activation (`Keywords.txt:2609`, PoB2 `CalcPerform.lua:725-727`).
    surrounded_min_enemies: int = 5
    surrounded_boss_active: bool = False
    acc_inc_pct: float = 0.0
    # Wave 21: Runic Meridians, Curse limit, per-corrupted/rune/idol counts, & new unique flags
    corrupted_item_count: int = 0
    socketed_rune_count: int = 0
    socketed_idol_count: int = 0
    extra_rune_sockets: int = 0
    extra_curse_limit: int = 0
    spirit_per_idol_bonus: float = 0.0
    onslaught_charm_active: bool = False
    added_phys_pct_max_life: float = 0.0
    lucky_block: bool = False
    block_dmg_taken_pct: float = 0.0
    fire_extra_per_block_pct: float = 0.0
    cold_pen_vs_frozen: float = 0.0
    bleed_faster_pct: float = 0.0
    inc_as_while_leeching: float = 0.0
    phys_to_chaos_pct: float = 0.0
    inc_dmg_vs_immobilised: float = 0.0
    immobilise_threshold_pct: float | None = None
    # PoE2 1.0.1 Undying Hate (5 Abyssal keystones) & diagnostic warnings
    mana_regen_rate_mult: float = 1.0
    mana_regen_overflow: bool = False
    mana_regen_overflow_cap: float = 0.0
    has_sacrifice_of_blood: bool = False
    life_cost_mult: float = 1.0
    has_sacrifice_of_flesh: bool = False
    hit_life_loss_prevented_frac: float = 0.0
    hit_life_loss_deferred_mult: float = 0.0
    hit_life_loss_deferred_dur_s: float = 4.0
    has_sacrifice_of_loyalty: bool = False
    undead_minion_life_mult: float = 1.0
    undead_minion_power: float = 0.0
    sacrifice_of_loyalty_more_dmg_mult: float = 1.0
    has_sacrifice_of_sight: bool = False
    sacrifice_of_sight_proj_hit_mult: float = 1.0
    sacrifice_of_sight_fork_chance: float = 0.0
    sacrifice_of_sight_chain_chance: float = 0.0
    sacrifice_of_sight_terrain_chain_chance: float = 0.0
    # PR 4: Priority-1 PoE2 1.0.1 unique equipment subsystems & honest downsides
    runic_ward_max: float = 0.0
    runic_ward_regen_s: float = 0.0
    guard_amount: float = 0.0
    es_recharge_delay_s: float = 4.0
    spell_total_cast_time_add_s: float = 0.0
    lose_life_pct_on_kill: float = 0.0
    lose_mana_pct_on_kill: float = 0.0
    self_bleed_on_hit_chance: float = 0.0
    no_int_mana_bonus: bool = False
    non_regen_mana_lock: bool = False
    no_life_flask_use: bool = False
    max_phys_dr_cap: float = 90.0
    mana_loss_pct_on_block: float = 0.0
    less_rage_effect_pct: float = 0.0
    has_indigon: bool = False
    has_cradle_of_blood: bool = False
    has_olroths_resolve: bool = False
    has_keeper_of_the_arc: bool = False
    has_dustbloom: bool = False
    has_daressos_defiance: bool = False
    has_redblade_banner: bool = False
    has_goldshaper: bool = False
    has_benevolence: bool = False
    has_oros_sacrifice: bool = False
    has_amor_mandragora: bool = False
    has_myris_uxor: bool = False
    has_corona_of_the_red_sun: bool = False
    has_reins_of_the_lord: bool = False
    has_stone_of_lazhwar: bool = False
    has_rathpith_globe: bool = False
    aegis_es_regen_on_block_s: float = 0.0
    bloodwell_extra_phys_pct: float = 0.0
    dmg_taken_red_pct: float = 0.0
    ar_to_deflect_pct: float = 0.0
    parry_crit_weakness_stacks: float = 0.0
    parried_mode_spell: bool = False
    parried_mag_inc_pct: float = 0.0
    parried_dur_inc_pct: float = 0.0
    magic_barrier_deflect_prevent_pct: float = 0.0
    # Round 1 fixes: exact gating, downsides, stat_conversion_pool, and unconsumed parsed keys
    has_active_warcry: bool = False
    has_active_rage_spender: bool = False
    rage_spent_per_10s_est: float = 0.0
    flat_deflection_rating: float = 0.0
    recoup_speed_inc: float = 0.0
    hit_bypass_es_below_half_pct: float = 0.0
    self_phys_pct_mana_cost: float = 0.0
    fire_dmg_on_ignite: float = 0.0
    chaos_dmg_pct_current_mana_on_flask_end: float = 0.0
    overencumbrance_on_dodge_roll: bool = False
    lose_life_flat_on_kill: float = 0.0
    has_the_burden_of_shadows: bool = False
    has_cannot_use_proj_attacks: bool = False
    has_no_warcries: bool = False
    disabled_slots: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    # PoE2 1.0.1 support wiring (appended defaults for backwards compatibility).
    max_ward: float = 0.0
    enabled_proj_attack_skills: frozenset[str] = frozenset()
    enabled_melee_attack_skills: frozenset[str] = frozenset()
    enabled_command_skills: int = 0
    trigger_child_dmg_mult: float = 1.0
    trigger_child_cost_mult: float = 1.0
    trigger_meta_dmg_mults: Mapping[str, float] = field(default_factory=dict)
    trigger_meta_cost_mults: Mapping[str, float] = field(default_factory=dict)
    shock_mag_inc_pct: float = 0.0
    poison_chance_pct: float = 0.0
    poison_mag_inc_pct: float = 0.0
    cannot_be_stunned: bool = False

    def sacrifice_of_flesh_deferred_drain_per_s(self, hit_life_loss: float) -> float:
        """Deferred life loss per second over 4s under Sacrifice of Flesh (`0.30 * hit_life_loss / 4s`)."""
        if not self.has_sacrifice_of_flesh or hit_life_loss <= 0.0 or self.hit_life_loss_deferred_dur_s <= 0.0:
            return 0.0
        prevented = float(hit_life_loss) * self.hit_life_loss_prevented_frac
        return (prevented * self.hit_life_loss_deferred_mult) / self.hit_life_loss_deferred_dur_s


@dataclass(frozen=True)
class HitBreakdown:
    skill_name: str
    pre_phys: float
    pre_cold: float
    pre_fire: float
    pre_light: float
    pre_chaos: float
    post_phys: float
    post_cold: float
    post_fire: float
    post_light: float
    post_chaos: float
    total_post_mit: float
    crit_chance: float
    crit_mult: float
    hit_chance: float
    attack_time_s: float
    mana_cost: float
    life_cost: float
    is_cost_per_second: bool = False
    lucky_phys_applied: bool = False
    ele_to_chaos_converted: bool = False
    es_cost: float = 0.0
    ward_cost: float = 0.0


@dataclass
class TimelineReport:
    context: CombatContext
    duration_s: float
    dps: float = 0.0
    direct_dps: float = 0.0
    dot_dps: float = 0.0
    bleed_dps: float = 0.0
    ignite_dps: float = 0.0
    herald_dps: float = 0.0
    impales_inflicted: int = 0
    impales_extracted: int = 0
    avg_jagged_shards: float = 0.0
    freeze_uptime: float = 0.0
    chill_uptime: float = 0.0
    shock_uptime: float = 0.0
    ignite_uptime: float = 0.0
    freezing_mark_uptime: float = 0.0
    mana_remnants_spawned: int = 0
    archon_uptime: float = 0.0
    archon_cast_time_spent_s: float = 0.0
    glory_uptime: float = 0.0
    cyc_meg_blocked_cycles: int = 0
    combo_blocked_cycles: int = 0
    max_rage_reached: float = 0.0
    ws3_engage_parried: bool = False
    mana_ok: bool = False
    life_ok: bool = False
    self_drain_ok: bool = False
    min_self_life_pct: float = 0.0
    purple_flame_stacks: float = 0.0
    charge_reg_frenzy_uptime: float = 0.0
    mana_report: sc.SustainLedgerReport | None = None
    life_report: sc.SustainLedgerReport | None = None
    self_life_report: sc.SustainLedgerReport | None = None
    mana_waived_while_surrounded: bool = False
    poison_dps: float = 0.0
    non_ailment_dot_dps: float = 0.0
    es_cost_ok: bool = True
    ward_cost_ok: bool = True


@dataclass
class SimResult:
    legal: bool
    violations: list[str]
    ws1_stats: ResolvedWeaponSetStats
    ws2_stats: ResolvedWeaponSetStats
    ws3_stats: ResolvedWeaponSetStats | None
    boss: TimelineReport
    clear: TimelineReport
    expedition: TimelineReport
    defense_ws1: sc.DefenseSummary
    defense_ws2: sc.DefenseSummary
    wind_dancer_ev_mult: float
    ghost_dance_es_regen_s: float
    spirit_ledger: sc.SpiritLedger
    spirit_ws2: sc.SpiritLedger
    spirit_ws3: sc.SpiritLedger | None
    skill_slots_used: int
    skill_slots_max: int
    pob_ehp_est: float
    objective: float
    boss_hit_sample: HitBreakdown | None = None
    clear_hit_sample: HitBreakdown | None = None
    fun_score: float = 0.0
    fun_criteria_met: int = 0
    flashy_score: float = 0.0
    flashy_effects: tuple[str, ...] = ()
    fun_criteria: dict[str, bool] = field(default_factory=dict)
    equip_item_rarity_pct: float = 0.0
    warnings: tuple[str, ...] = ()


# ===========================================================================
# 2. Character Stat Resolver (Reusing `core.item_model.aggregate_loadout`)
# ===========================================================================


def _normalize_gear_global_stats(raw_gstats: Mapping[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    has_mom_key = "mom_pct" in raw_gstats
    for k, v in raw_gstats.items():
        if k == "dmg_taken_from_mana_before_life_pct" and has_mom_key:
            continue
        if not k.startswith("glob_") and (canon := GEAR_STAT_KEY_MAP.get(k, k)) is not None:
            out[canon] = out.get(canon, 0.0) + float(v)
    return out


def _active_items_for_ws(items: Mapping[str, im.LiteralItem], weapon_set: int) -> list[im.LiteralItem]:
    mh, oh = f"Weapon{weapon_set}", f"Offhand{weapon_set}"
    eff = (mh, oh) if (mh in items or oh in items) else ("Weapon1", "Offhand1")
    w_slots = {"Weapon1", "Offhand1", "Weapon2", "Offhand2", "Weapon3", "Offhand3"}
    return [it for sl, it in items.items() if sl not in w_slots or sl in eff]


_WEAPON_TAG_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dagger", ("dagger",)),
    ("two hand sword", ("sword", "two_hand", "two_hand_sword")),
    ("one hand sword", ("sword", "one_hand", "one_hand_sword")),
    ("quartersta", ("quarterstaff",)),
    ("crossbow", ("crossbow",)),
    ("spear", ("spear",)),
    ("mace", ("mace",)),
    ("axe", ("axe",)),
    ("claw", ("claw",)),
    ("flail", ("flail",)),
)
_ALWAYS_TRUE_PROFILE_FLAGS = _toks(
    "uses_attacks uses_aoe uses_strikes uses_rage uses_bleed uses_impale uses_freeze_chill "
    "uses_shock uses_ignite uses_glory uses_darkness uses_armour uses_evasion uses_es "
    "uses_shades uses_stealth uses_ambush uses_empowered uses_frenzy_charges "
    "uses_power_charges uses_endurance_charges uses_wither uses_remnants uses_archon uses_deflection"
)


@functools.lru_cache(maxsize=256)
def _build_archetype_profile_cached(
    build_id: str,
    allowed_weapon_classes: tuple[str, ...],
    enabled_skill_names: tuple[str, ...],
) -> tp.BuildArchetypeProfile:
    wtypes: set[str] = {"melee"}
    for wc in allowed_weapon_classes:
        low = wc.lower()
        for needle, tags in _WEAPON_TAG_RULES:
            if needle in low:
                wtypes.update(tags)
        if "bow" in low and "crossbow" not in low:
            wtypes.add("bow")
    en = [cat.load_skill_spec(name) for name in enabled_skill_names]
    return tp.BuildArchetypeProfile(
        name=build_id,
        weapon_types=frozenset(wtypes),
        uses_spells=any(s.is_spell for s in en),
        uses_projectiles=any(s.is_projectile for s in en),
        uses_warcry=any(s.is_warcry for s in en),
        uses_marks=any(s.is_mark for s in en),
        uses_banners=any(s.is_banner for s in en),
        uses_heralds=any(s.is_herald for s in en),
        uses_channelling=any(s.is_channel for s in en),
        **dict.fromkeys(_ALWAYS_TRUE_PROFILE_FLAGS, True),
    )


def _build_archetype_profile(spec: BuildSpec, skills: tuple[EquippedSkill, ...]) -> tp.BuildArchetypeProfile:
    return _build_archetype_profile_cached(
        spec.build_id,
        tuple(spec.allowed_weapon_classes),
        tuple(eq.name for eq in skills if eq.enabled),
    )


@functools.lru_cache(maxsize=64)
def _cached_profile_node_table(
    profile: tp.BuildArchetypeProfile, class_name: str = "", tree_root: str = ""
) -> dict[str, tuple[bool, tuple[tuple[str, float], ...]]]:
    return {}


@functools.lru_cache(maxsize=65536)
def _cached_node_delta(
    nid: str, profile: tp.BuildArchetypeProfile, class_name: str = "", tree_root: str = ""
) -> tuple[bool, tuple[tuple[str, float], ...]]:
    nd = _cached_tree_graph(class_name, "", tree_root).eff_nodes.get(nid) if (class_name and tree_root) else None
    nd = tg.load_raw_tree()["nodes"].get(nid) if nd is None else nd
    if nd is None:
        return (False, ())
    pns = tp.parse_single_node(nid, nd, profile)
    if pns.is_travel:
        return (True, ())
    d: dict[str, float] = {}
    psb.project_parsed_node_buckets(pns, d, allowed_downsides=frozenset() if nid == NODE_PROTECT_ME_FROM_HARM else None)
    for fk, fv in pns.flat_stats.items():
        if not fk.startswith("downside_") and fk not in d:
            d[fk] = float(fv)
    return (False, tuple(d.items()))


def _lookup_tree_node(nid: str, graph: Any | None = None) -> Mapping[str, Any] | None:
    sid = str(nid)
    if graph is not None:
        eff = getattr(graph, "eff_nodes", None)
        if isinstance(eff, Mapping) and sid in eff:
            return eff[sid]
        nds = getattr(graph, "nodes", None)
        if isinstance(nds, Mapping) and sid in nds:
            return nds[sid]
    return tg.load_raw_tree()["nodes"].get(sid)


def paid_ascendancy_point_count(asc_nodes: Iterable[str], graph: Any | None = None) -> int:
    """Count ONLY paid ascendancy nodes (skips ``isAscendancyStart``, ``isFree``, and ``isMultipleChoiceOption``)."""
    paid = 0
    seen: set[str] = set()
    for anid in asc_nodes:
        sid = str(anid)
        if sid in seen:
            continue
        seen.add(sid)
        nd = _lookup_tree_node(sid, graph)
        if nd is None:
            paid += 1
            continue
        if nd.get("isAscendancyStart") or nd.get("isFree") or nd.get("isMultipleChoiceOption"):
            continue
        paid += 1
    return paid


def effective_passive_budget(stage: StageSpec, asc_nodes: Iterable[str], graph: Any | None = None) -> int:
    """Return ``stage.passive_budget + extra_asc_pts`` from ``grantedPassivePoints`` on allocated ``asc_nodes``."""
    extra = 0
    seen: set[str] = set()
    for anid in asc_nodes:
        sid = str(anid)
        if sid in seen:
            continue
        seen.add(sid)
        nd = _lookup_tree_node(sid, graph)
        if nd is not None:
            extra += int(nd.get("grantedPassivePoints", 0) or 0)
    return int(stage.passive_budget) + extra


def _extract_node_id_choice(val: Any) -> str | None:
    if val is None or val == "":
        return None
    s = str(val).strip()
    if s.isdigit():
        return s
    if "(" in s and s.endswith(")"):
        inner = s[s.rfind("(") + 1 : -1].strip()
        if inner.isdigit():
            return inner
    return None


def _normalize_jewel_stats(raw_j: Mapping[str, float], totals: dict[str, float]) -> None:
    """Normalize HeartOfTheWell / AgainstTheDarkness / TimeLost / CorruptImplicit keys into canonical tree_stats."""
    has_mom_key = "mom_pct" in raw_j
    for jk, jv_raw in raw_j.items():
        if jk == "dmg_taken_from_mana_before_life_pct" and has_mom_key:
            continue
        jv = float(jv_raw)
        if jv == 0.0:
            continue
        if jk == "all_max_ele_res":
            for rk in ("max_fire_res", "max_cold_res", "max_light_res"):
                totals[rk] = totals.get(rk, 0.0) + jv
            continue
        if jk == "all_attributes":
            for ak in ("str", "dex", "int"):
                totals[ak] = totals.get(ak, 0.0) + jv
            continue
        if jk == "attack_speed_presence":
            totals["attack_speed_presence"] = totals.get("attack_speed_presence", 0.0) + jv
            continue
        if jk.startswith(("glob_", "timeless_keystone:", "conquered_keystone_nid:", "conquered_notable_nid:")):
            if jk.startswith(("timeless_keystone:", "conquered_keystone_nid:", "conquered_notable_nid:")):
                totals[jk] = totals.get(jk, 0.0) + jv
            continue
        canon = GEAR_STAT_KEY_MAP.get(jk, jk)
        if canon is not None:
            totals[canon] = totals.get(canon, 0.0) + jv


@functools.lru_cache(maxsize=4096)
def _cached_pure_tree_anoint_totals(
    profile: tp.BuildArchetypeProfile,
    cls_n: str,
    t_root: str,
    nodes_fs: frozenset[str],
    travel_items: tuple[tuple[str, str], ...],
    anoint_node: str,
) -> tuple[tuple[str, float], ...]:
    node_tbl = _cached_profile_node_table(profile, cls_n, t_root)

    def _entry(sid: str) -> tuple[bool, tuple[tuple[str, float], ...]]:
        if (e := node_tbl.get(sid)) is None:
            e = _cached_node_delta(sid, profile, cls_n, t_root)
            node_tbl[sid] = e
        return e

    travel_map = dict(travel_items)
    totals: dict[str, float] = {}
    for sid in nodes_fs:
        is_tr, pairs = _entry(sid)
        if is_tr:
            ap = travel_map.get(sid, "dex")
            if ap in ("str", "dex", "int"):
                totals[ap] = totals.get(ap, 0.0) + 5.0
        else:
            for k, v in pairs:
                totals[k] = totals.get(k, 0.0) + v

    if anoint_node and anoint_node not in nodes_fs:
        for k, v in _entry(anoint_node)[1]:
            totals[k] = totals.get(k, 0.0) + v
    return tuple(totals.items())


def _aggregate_ws_tree_stats(
    state: BuildState,
    ws_nodes_all: list[str],
    profile: tp.BuildArchetypeProfile,
    *,
    warnings_out: list[str] | None = None,
) -> tuple[dict[str, float], set[str], dict[str, float]]:
    """Aggregate tree + anoint + all unique/rare jewel stats, returning ``(totals, extra_keystones, fc_penalties)``."""
    cls_n, t_root = state.spec.class_name, state.spec.tree_root
    seen = frozenset(str(nid) for nid in ws_nodes_all)
    travel_items = tuple(sorted((str(k), str(v).lower()) for k, v in state.travel_map.items()))
    anoint_sid = str(state.anoint_node) if state.anoint_node else ""
    totals = dict(_cached_pure_tree_anoint_totals(profile, cls_n, t_root, seen, travel_items, anoint_sid))
    extra_keystones: set[str] = set()
    fc_penalties: dict[str, float] = {}

    if not state.jewels:
        return totals, extra_keystones, fc_penalties

    node_tbl = _cached_profile_node_table(profile, cls_n, t_root)

    def _entry(sid: str) -> tuple[bool, tuple[tuple[str, float], ...]]:
        if (e := node_tbl.get(sid)) is None:
            e = _cached_node_delta(sid, profile, cls_n, t_root)
            node_tbl[sid] = e
        return e

    geom = je.get_default_geometry()

    def _nd_fn(n_: str) -> dict[str, float]:
        return dict(_entry(str(n_))[1])

    all_jewels = list(state.jewels.values())
    adorned_mult = je.evaluate_the_adorned_multiplier(all_jewels)
    adorned_rare_mult = je.evaluate_the_adorned_rare_multiplier(all_jewels)
    gs_list = [j for j in all_jewels if isinstance(j, je.GrandSpectrumJewel)]
    gs_raw = je.evaluate_grand_spectrum(gs_list[: je.GRAND_SPECTRUM_LIMIT]) if gs_list else {}
    if gs_raw:
        _normalize_jewel_stats(gs_raw, totals)

    gs_seen = 0
    for jw in all_jewels:
        if isinstance(jw, je.GrandSpectrumJewel):
            gs_seen += 1
            if gs_seen > je.GRAND_SPECTRUM_LIMIT:
                continue
            ci_gs = getattr(jw, "corrupt_implicit", None)
            if isinstance(ci_gs, je.CorruptImplicit):
                _normalize_jewel_stats({str(ci_gs.key): float(ci_gs.value)}, totals)
            continue
        if isinstance(jw, je.TheAdornedJewel):
            if jw.is_cultivated:
                pen_stats = je.evaluate_the_adorned_cultivated_penalty(jw)
                if pen_stats:
                    _normalize_jewel_stats(pen_stats, totals)
            continue
        is_std_rare = isinstance(jw, je.StandardRareJewel)
        if is_std_rare and je.is_corrupted_magic_jewel(jw):
            j_mult = adorned_mult
        elif is_std_rare and je.is_corrupted_rare_jewel(jw):
            j_mult = adorned_rare_mult
        else:
            j_mult = 1.0
        ci_mod = getattr(jw, "corrupt_implicit", None)
        if isinstance(ci_mod, je.CorruptImplicit):
            _normalize_jewel_stats({str(ci_mod.key): float(ci_mod.value) * j_mult}, totals)
        if isinstance(jw, je.PrismOfBeliefJewel):
            pk = f"prism_lv:{jw.skill_name}"
            totals[pk] = totals.get(pk, 0.0) + float(jw.level_bonus)
            continue
        if isinstance(jw, (je.FromNothingJewel, je.VoicesJewel, je.SplitPersonalityJewel)):
            # Structural tree-reachability / socket-expansion jewels (handled in tree validation).
            continue
        if isinstance(jw, je.ControlledMetamorphosisJewel):
            _normalize_jewel_stats(jw.resistance_deltas(), totals)
            continue
        if isinstance(jw, je.FleshCrucibleJewel):
            try:
                ks_nid = str(geom.resolve_keystone_nid(jw.keystone_name))
            except KeyError:
                ks_nid = ""
            if ks_nid and ks_nid not in seen:
                extra_keystones.add(ks_nid)
                for k, v in _entry(ks_nid)[1]:
                    totals[k] = totals.get(k, 0.0) + v
            pt = str(jw.penalty_type)
            fc_penalties[pt] = fc_penalties.get(pt, 1.0) * jw.penalty_multiplier()
            continue
        if isinstance(jw, je.HeroicTragedyJewel):
            unlocked_for_jewels = seen | {str(n) for n in state.asc_nodes}
            ht_eval = je.evaluate_heroic_tragedy(
                jw, seen, geom, ascendancy_id=state.ascendancy_id, unlocked_nodes=unlocked_for_jewels
            )
            if ht_eval.converted_keystone is not None:
                totals[f"timeless_keystone:{ht_eval.converted_keystone}"] = 1.0
                for cks in ht_eval.conquered_keystone_nodes:
                    totals[f"conquered_keystone_nid:{cks}"] = 1.0
                    for k, v in _entry(cks)[1]:
                        totals[k] = totals.get(k, 0.0) - v
            if ht_eval.conquered_notable_nodes:
                for cnid in ht_eval.conquered_notable_nodes:
                    totals[f"conquered_notable_nid:{cnid}"] = 1.0
                    for k, v in _entry(cnid)[1]:
                        totals[k] = totals.get(k, 0.0) - v
                if warnings_out is not None:
                    sorted_cn = sorted(ht_eval.conquered_notable_nodes, key=int)
                    warnings_out.append(
                        f"Heroic Tragedy (leader={jw.leader}, seed={jw.seed}): stripped original stats from "
                        f"{len(sorted_cn)} conquered notable(s) {sorted_cn}; per-seed notable replacements are unmodeled"
                    )
            continue
        if isinstance(jw, je.UndyingHateJewel):
            unlocked_for_jewels = seen | {str(n) for n in state.asc_nodes}
            uh_eval = je.evaluate_undying_hate(
                jw, seen, geom, ascendancy_id=state.ascendancy_id, unlocked_nodes=unlocked_for_jewels
            )
            if uh_eval.converted_keystone is not None:
                totals[f"timeless_keystone:{uh_eval.converted_keystone}"] = 1.0
                for cks in uh_eval.conquered_keystone_nodes:
                    totals[f"conquered_keystone_nid:{cks}"] = 1.0
                    for k, v in _entry(cks)[1]:
                        totals[k] = totals.get(k, 0.0) - v
            if uh_eval.conquered_notable_nodes:
                for cnid in uh_eval.conquered_notable_nodes:
                    totals[f"conquered_notable_nid:{cnid}"] = 1.0
                    for k, v in _entry(cnid)[1]:
                        totals[k] = totals.get(k, 0.0) - v
                if warnings_out is not None:
                    sorted_cn = sorted(uh_eval.conquered_notable_nodes, key=int)
                    warnings_out.append(
                        f"Undying Hate (leader={jw.leader}, seed={jw.seed}): stripped original stats from "
                        f"{len(sorted_cn)} conquered notable(s) {sorted_cn}; per-seed notable replacements are unmodeled"
                    )
            raw_j = uh_eval.stat_totals
        elif isinstance(jw, je.PaleSovereignsDemandJewel):
            # 1.0.1 Hotfix 1 + 3: counts all equipped items across ALL weapon sets including weapons.
            psd_eval = je.evaluate_pale_sovereigns_demand(jw, state.items)
            if warnings_out is not None:
                for uline in psd_eval.unparsed_bonus_lines:
                    warnings_out.append(f"Pale Sovereign's Demand unparsed/conditional bonus line: {uline}")
                unconsumed_keys = sorted(
                    {
                        canon
                        for sk, sv in psd_eval.stat_totals.items()
                        if float(sv) != 0.0
                        and (canon := GEAR_STAT_KEY_MAP.get(sk, sk)) in _UNCONSUMED_PALE_SOVEREIGN_STAT_KEYS
                    }
                )
                for ukey in unconsumed_keys:
                    warnings_out.append(f"Pale Sovereign's Demand unmodeled/unconsumed stat key in sim: {ukey}")
            raw_j = psd_eval.stat_totals
        elif is_std_rare:
            tmp: dict[str, float] = {}
            for m in jw.mods:
                ck = je.canonical_rare_jewel_stat_key(m.stat_key)
                tmp[ck] = tmp.get(ck, 0.0) + float(m.value) * j_mult
            raw_j: Mapping[str, float] = tmp
        elif isinstance(jw, je.HeartOfTheWellJewel):
            raw_j = je.evaluate_heart_of_the_well(jw)
        elif isinstance(jw, je.AgainstTheDarknessJewel):
            unlocked_for_jewels = seen | {str(n) for n in state.asc_nodes}
            raw_j = je.evaluate_against_the_darkness(
                jw, seen, geom, ascendancy_id=state.ascendancy_id, unlocked_nodes=unlocked_for_jewels
            ).stat_totals
        elif isinstance(jw, je.TimeLostJewel):
            unlocked_for_jewels = seen | {str(n) for n in state.asc_nodes}
            raw_j = je.evaluate_time_lost_effects(
                jw, seen, geom, _nd_fn, ascendancy_id=state.ascendancy_id, unlocked_nodes=unlocked_for_jewels
            ).total_stat_deltas
        elif isinstance(jw, je.MegalomaniacJewel):
            raw_j = je.evaluate_megalomaniac(
                jw, seen, geom, amulet_anoint=state.anoint_node, node_stat_fn=_nd_fn
            ).stat_totals
        else:
            raw_j = {}
        _normalize_jewel_stats(raw_j, totals)
    return totals, extra_keystones, fc_penalties


def _collect_persistent_spirit_support_bonuses(skills: tuple[EquippedSkill, ...], weapon_set: int) -> dict[str, float]:
    bonuses = dict.fromkeys(
        ("mana_regen_inc_pct", "life_regen_pct_s", "life_on_kill_pct", "life_flask_rec_inc_pct", "accuracy_inc_pct"),
        0.0,
    )
    applied: set[str] = set()
    for eq in skills:
        if eq.enabled and weapon_set in eq.weapon_sets and cat.load_skill_spec(eq.name).is_persistent:
            for sname in eq.supports:
                if (eff := mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS.get(sname)) and sname not in applied:
                    applied.add(sname)
                    for k, v in eff.items():
                        if k in bonuses:
                            bonuses[k] += float(v)
    return bonuses


@functools.lru_cache(maxsize=1)
def _cached_class_base_attrs() -> dict[str, tuple[int, int, int]]:
    return psb.build_class_base_attrs(tg.load_raw_tree())


_LOADOUT_CACHE: OrderedDict[tuple[Any, ...], tuple[im.LoadoutAggregation, dict[str, float]]] = OrderedDict()
_LOADOUT_CACHE_MAXSIZE = 16384


def _thaw_prim_value(val: Any) -> Any:
    """Recursively convert read-only ``MappingProxyType``/``Mapping`` trees into plain picklable dicts/tuples."""
    if isinstance(val, Mapping):
        return {k: _thaw_prim_value(v) for k, v in val.items()}
    if isinstance(val, (tuple, list)):
        return tuple(_thaw_prim_value(v) for v in val)
    return val


def _item_cache_sig(it: im.LiteralItem) -> tuple[Any, ...]:
    affs = tuple(
        (
            a.table,
            a.mod_name,
            a.affix_tier,
            tuple(a.values),
            bool(a.is_desecrated),
            bool(a.is_essence),
            a.text,
            a.level,
            a.gen,
            tuple(a.families),
            tuple(a.tags),
        )
        for a in it.affixes
    )
    imp = tuple(it.implicit_lines_override) if it.implicit_lines_override is not None else None
    imp_eff = frozenset(it.implicit_effects_override.items()) if it.implicit_effects_override is not None else None
    cloc = frozenset(it.computed_local.items())
    cglob = frozenset((k, v) for k, v in it.computed_global.items() if not k.startswith("_"))
    bonded_applied = bool(it.computed_global.get("_bonded_applied"))
    h = (
        it.slot,
        it.rarity,
        it.name,
        it.base_name,
        it.ilvl,
        it.quality,
        it.req_lv,
        it.req_str,
        it.req_dex,
        it.req_int,
    )
    return (
        *h,
        affs,
        tuple(it.unique_lines),
        tuple(it.corrupted_implicit_lines),
        bool(it.corrupted),
        bool(it.is_corrupted),
        bool(it.is_sanctified),
        bonded_applied,
        tuple(it.augments),
        it.anoint_node,
        it.anoint_name,
        imp,
        imp_eff,
        cloc,
        cglob,
    )


def _cached_aggregate_loadout_and_gs(
    active_items: list[im.LiteralItem],
    weapon_set: int,
    lmtg: bool,
    gb: bool,
    w_attr_red: float,
    can_use_bonded: bool = False,
) -> tuple[im.LoadoutAggregation, dict[str, float]]:
    key = (tuple(_item_cache_sig(it) for it in active_items), weapon_set, lmtg, gb, w_attr_red, can_use_bonded)
    if (hit := _LOADOUT_CACHE.get(key)) is not None:
        _LOADOUT_CACHE.move_to_end(key)
        return hit[0], dict(hit[1])
    res = im.aggregate_loadout(
        active_items,
        weapon_set=weapon_set,
        lead_me_through_grace=lmtg,
        giants_blood=gb,
        weapon_attr_red_pct=w_attr_red,
        bases=cat.all_base_items(),
        can_use_bonded=can_use_bonded,
    )
    gs = _normalize_gear_global_stats(res.global_stats)
    _LOADOUT_CACHE[key] = (res, gs)
    if len(_LOADOUT_CACHE) > _LOADOUT_CACHE_MAXSIZE:
        _LOADOUT_CACHE.popitem(last=False)
    return res, dict(gs)


def _cached_aggregate_loadout(
    active_items: list[im.LiteralItem],
    weapon_set: int,
    lmtg: bool,
    gb: bool,
    w_attr_red: float,
    can_use_bonded: bool = False,
) -> im.LoadoutAggregation:
    res, _ = _cached_aggregate_loadout_and_gs(active_items, weapon_set, lmtg, gb, w_attr_red, can_use_bonded)
    return res


def _extract_non_legacy_equipped_primitives(
    items: Mapping[str, im.LiteralItem],
) -> tuple[tuple[str, Mapping[str, Any]], ...]:
    """Return ``(unique_name, primitive_entry)`` pairs ONLY for uniques NOT in ``_LEGACY_SIM_HANDLED_UNIQUES``.

    Zero-overhead fast path: returns ``()`` immediately when no non-legacy unique is equipped.
    Thaws ``MappingProxyType`` recursively so ``SimResult`` remains picklable.
    """
    if not items:
        return ()
    has_cand = False
    for it in items.values():
        if it is not None and it.rarity == "Unique" and it.name not in _LEGACY_SIM_HANDLED_UNIQUES:
            has_cand = True
            break
    if not has_cand:
        return ()
    return tuple(
        (nm, _thaw_prim_value(entry))
        for nm, entry in up.extract_equipped_primitives(items)
        if nm not in _LEGACY_SIM_HANDLED_UNIQUES
    )


def _compute_flask_recovery_rates(
    items: Mapping[str, im.LiteralItem],
    ts: Mapping[str, float],
    crw: mech.CampaignRewards,
    ps_bon: Mapping[str, float],
    *,
    gs: Mapping[str, float] | None = None,
    mana_rec_mult: float,
    life_rec_mult: float,
    boss_dur_s: float,
) -> tuple[float, float, float, float]:
    """Compute honest charge-limited ManaFlask1 & LifeFlask1 recovery rates (boss_mps, clear_mps, boss_lps, clear_lps)."""
    m_boss = m_clear = l_boss = l_clear = 0.0
    _gs = gs or {}
    mf = items.get("ManaFlask1")
    lf = items.get("LifeFlask1")
    _mf_g = mf.computed_global if mf is not None else {}
    _lf_g = lf.computed_global if lf is not None else {}

    def _fg_non_flask(k: str) -> float:
        if gs is None:
            return ts.get(k, 0.0)
        return ts.get(k, 0.0) + _gs.get(k, 0.0) - _mf_g.get(k, 0.0) - _lf_g.get(k, 0.0)

    if mf is not None and mf.name != "Lavianga's Spirits" and mf.base_name in _MANA_FLASK_BASES:
        mg = mf.computed_global
        if mg.get("laviangas_spirits", 0.0) <= 0.0 and mg.get("no_mana_recovery", 0.0) <= 0.0:
            base_amt, base_dur, max_chg, use_chg = _MANA_FLASK_BASES[mf.base_name]
            qual_m = 1.0 + max(0.0, float(mf.quality)) / 100.0
            mf_dur_m = max(
                0.25, 1.0 + (_fg_non_flask("flask_duration_inc") + mg.get("flask_duration_inc", 0.0)) / 100.0
            )
            loc_m = max(
                0.1,
                1.0
                + (
                    mg.get("flask_inc_amount_pct", 0.0)
                    + mg.get("flask_mana_rec_inc", 0.0)
                    + mg.get("flask_mana_recovery", 0.0)
                    - mg.get("flask_reduced_amount_pct", 0.0)
                )
                / 100.0,
            )
            glob_m = max(
                0.1,
                1.0
                + (
                    float(crw.inc_mana_flask_recovery_pct)
                    + _fg_non_flask("flask_mana_rec_inc")
                    + _fg_non_flask("flask_mana_recovery")
                )
                / 100.0,
            )
            amt_per_use = base_amt * qual_m * loc_m * glob_m * mana_rec_mult
            mf_rec_rate_m = max(
                0.1,
                1.0 + (_fg_non_flask("flask_recovery_rate_inc") + mg.get("flask_recovery_rate_inc", 0.0)) / 100.0,
            )
            eff_dur = (
                1.0 if mg.get("instant_life_flask", 0.0) > 0.0 else max(0.5, (base_dur * mf_dur_m) / mf_rec_rate_m)
            )
            mf_use_chg_m = max(
                0.1,
                1.0 - (_fg_non_flask("flask_charges_used_red") + mg.get("flask_charges_used_red", 0.0)) / 100.0,
            ) * max(0.1, 1.0 - _fg_non_flask("flask_no_consume_chance") / 100.0)
            eff_use_chg = max(1.0, use_chg * mf_use_chg_m)
            mf_max_chg = max(
                1.0,
                max_chg
                * max(
                    0.1,
                    1.0 + (_fg_non_flask("flask_max_charges_inc") + mg.get("flask_max_charges_inc", 0.0)) / 100.0,
                ),
            )
            mf_chg_gain_m = max(
                0.1,
                1.0
                + (
                    _fg_non_flask("flask_charges_gained_inc")
                    + _fg_non_flask("mana_flask_charges_gained")
                    + mg.get("flask_charges_gained_inc", 0.0)
                    + mg.get("mana_flask_charges_gained", 0.0)
                )
                / 100.0,
            )
            passive_cps = (
                mg.get("flask_charges_per_second", 0.0) + _fg_non_flask("mana_flask_charges_per_s")
            ) * mf_chg_gain_m
            boss_uses = min(boss_dur_s / eff_dur, (mf_max_chg + passive_cps * boss_dur_s) / eff_use_chg)
            m_boss = min(amt_per_use / eff_dur, (boss_uses * amt_per_use) / max(1.0, boss_dur_s))
            # Clear/Expedition pack kills steadily refill Mana Flask charges -> full active flask rate.
            m_clear = amt_per_use / eff_dur

    if lf is not None and lf.base_name in _LIFE_FLASK_BASES:
        lg = lf.computed_global
        base_amt, base_dur, max_chg, use_chg = _LIFE_FLASK_BASES[lf.base_name]
        qual_m = 1.0 + max(0.0, float(lf.quality)) / 100.0
        lf_dur_m = max(0.25, 1.0 + (_fg_non_flask("flask_duration_inc") + lg.get("flask_duration_inc", 0.0)) / 100.0)
        loc_m = max(
            0.1,
            1.0
            + (
                lg.get("flask_inc_amount_pct", 0.0)
                + lg.get("flask_life_rec_inc", 0.0)
                - lg.get("flask_reduced_amount_pct", 0.0)
            )
            / 100.0,
        )
        glob_m = max(
            0.1,
            1.0
            + (
                float(crw.inc_life_flask_recovery_pct)
                + _fg_non_flask("flask_life_rec_inc")
                + ps_bon.get("life_flask_rec_inc_pct", 0.0)
            )
            / 100.0,
        )
        amt_per_use = base_amt * qual_m * loc_m * glob_m * life_rec_mult
        lf_rec_rate_m = max(
            0.1, 1.0 + (_fg_non_flask("flask_recovery_rate_inc") + lg.get("flask_recovery_rate_inc", 0.0)) / 100.0
        )
        eff_dur = 1.0 if lg.get("instant_life_flask", 0.0) > 0.0 else max(0.5, (base_dur * lf_dur_m) / lf_rec_rate_m)
        lf_use_chg_m = max(
            0.1, 1.0 - (_fg_non_flask("flask_charges_used_red") + lg.get("flask_charges_used_red", 0.0)) / 100.0
        ) * max(0.1, 1.0 - _fg_non_flask("flask_no_consume_chance") / 100.0)
        eff_use_chg = max(1.0, use_chg * lf_use_chg_m)
        lf_max_chg = max(
            1.0,
            max_chg
            * max(0.1, 1.0 + (_fg_non_flask("flask_max_charges_inc") + lg.get("flask_max_charges_inc", 0.0)) / 100.0),
        )
        lf_chg_gain_m = max(
            0.1,
            1.0 + (_fg_non_flask("flask_charges_gained_inc") + lg.get("flask_charges_gained_inc", 0.0)) / 100.0,
        )
        passive_cps = (
            lg.get("flask_charges_per_second", 0.0) + _fg_non_flask("life_flask_charges_per_s")
        ) * lf_chg_gain_m
        boss_uses = min(boss_dur_s / eff_dur, (lf_max_chg + passive_cps * boss_dur_s) / eff_use_chg)
        l_boss = min(amt_per_use / eff_dur, (boss_uses * amt_per_use) / max(1.0, boss_dur_s))
        l_clear = amt_per_use / eff_dur

    return m_boss, m_clear, l_boss, l_clear


class _TrackedTreeStats(dict[str, float]):
    """Lightweight dict subclass recording every stat key queried during a baseline sim evaluation."""

    __slots__ = ("_accessed",)

    def __init__(self, data: Mapping[str, float], accessed: set[str]) -> None:
        super().__init__(data)
        self._accessed = accessed

    def get(self, key: str, default: Any = None) -> Any:
        self._accessed.add(key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> float:
        self._accessed.add(key)
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            self._accessed.add(key)
        return super().__contains__(key)


def _has_self_curse_support(state: BuildState, weapon_set: int) -> bool:
    """Return True if any enabled skill on ``weapon_set`` uses a self-cursing support (e.g. Overabundance III)."""
    for eq in state.skills:
        if not eq.enabled or weapon_set not in eq.weapon_sets:
            continue
        for sn in eq.supports:
            if cat.get_support_effect(sn).self_curse_on_use:
                return True
    return False


def _apply_unique_ring_scaling(active_items: Sequence[im.LiteralItem], gs: dict[str, float]) -> None:
    """Apply ``Ingenuity`` ring effect scaling to effective (mirrored) ring stats without double-mirroring."""
    ing_pct = float(gs.get("ingenuity_ring_eff_pct", 0.0) or 0.0)
    if ing_pct <= 0.0:
        return
    r1 = next((it for it in active_items if it.slot == "Ring1"), None)
    r2 = next((it for it in active_items if it.slot == "Ring2"), None)
    scale_delta = ing_pct / 100.0
    # Resolve effective ring stats for each slot (Kalandra's Touch reflects the opposite ring).
    eff_r1 = (
        r2
        if (r1 is not None and r1.name == "Kalandra's Touch" and r2 is not None and r2.name != "Kalandra's Touch")
        else r1
    )
    eff_r2 = (
        r1
        if (r2 is not None and r2.name == "Kalandra's Touch" and r1 is not None and r1.name != "Kalandra's Touch")
        else r2
    )
    for ring_it in (eff_r1, eff_r2):
        if ring_it is None:
            continue
        for rk, rv in ring_it.computed_global.items():
            if not isinstance(rv, (int, float)) or rk.startswith(("glob_", "_")):
                continue
            canon = GEAR_STAT_KEY_MAP.get(rk, rk)
            if canon is not None and canon != "ingenuity_ring_eff_pct" and not canon.startswith("_"):
                gs[canon] = gs.get(canon, 0.0) + float(rv) * scale_delta


def _apply_unique_mechanics(
    active_items: Sequence[im.LiteralItem],
    item_names: set[str],
    gs: dict[str, float],
    ts: Mapping[str, float],
    tot_str: int,
    tot_dex: int,
    tot_int: int,
) -> dict[str, Any]:
    """Compute clean, data-driven bespoke unique mechanic outputs for a weapon set."""
    has_howa = "Hand of Wisdom and Action" in item_names
    if has_howa and tot_dex >= 20:
        gs["attack_speed"] = gs.get("attack_speed", 0.0) + float(tot_dex // 20)
    if "Pillar of the Caged God" in item_names:
        gs["inc_attack"] = gs.get("inc_attack", 0.0) + 10.0 * float(tot_str // 10)
        gs["attack_speed"] = gs.get("attack_speed", 0.0) + 1.0 * float(tot_dex // 10)
        gs["inc_area"] = gs.get("inc_area", 0.0) + 1.0 * float(tot_int // 10)
    if "Widowhail" in item_names:
        quiver = next((it for it in active_items if it.slot.startswith("Offhand")), None)
        if quiver is not None:
            w_eff_pct = float(gs.get("widowhail_quiver_eff_pct", 0.0) or 0.0)
            if w_eff_pct <= 0.0:
                w_eff_pct = 200.0
            w_scale = w_eff_pct / 100.0
            for qk, qv in quiver.computed_global.items():
                if not isinstance(qv, (int, float)) or qk.startswith("_"):
                    continue
                if qk.startswith("glob_"):
                    gs[qk] = gs.get(qk, 0.0) + float(qv) * w_scale
                else:
                    canon = GEAR_STAT_KEY_MAP.get(qk, qk)
                    if canon is not None and not canon.startswith("_"):
                        gs[canon] = gs.get(canon, 0.0) + float(qv) * w_scale

    loreweave_max_raw = float(gs.get("loreweave_max_res", 0.0) or 0.0)
    if loreweave_max_raw <= 0.0 and "Loreweave" in item_names:
        loreweave_max_raw = 78.0
    loreweave_max = max(75.0, min(80.0, loreweave_max_raw)) if loreweave_max_raw > 0.0 else None

    iir_total = float(gs.get("item_rarity", 0.0) or 0.0) + float(ts.get("item_rarity", 0.0) or 0.0)
    if "Fists of Stone" in item_names:
        iir_total = min(20.0, iir_total)
    if "The Wanderer" in item_names or "Gravebind" in item_names:
        iir_total = 0.0

    corrupted_m2l = float(gs.get("mana_cost_to_life_corrupted", 0.0) or 0.0)
    if "Atziri's Splendour" in item_names and corrupted_m2l <= 0.0:
        corrupted_m2l = 50.0

    raw_temp_cdr = float(gs.get("flat_cd_s", 0.0) or 0.0)
    temp_cdr_s = abs(raw_temp_cdr) if raw_temp_cdr != 0.0 else (1.5 if "Temporalis" in item_names else 0.0)

    has_yoke = "Yoke of Suffering" in item_names
    yoke_pct = float(gs.get("yoke_inc_dmg_per_ailment", 0.0) or 0.0)
    if has_yoke and yoke_pct <= 0.0:
        yoke_pct = 17.5

    has_xoph = "Xoph's Blood" in item_names
    nf_to_fire = float(gs.get("non_fire_taken_as_fire_pct", 0.0) or 0.0)
    if has_xoph and nf_to_fire <= 0.0:
        nf_to_fire = 15.0

    has_abyssus = "Abyssus" in item_names
    ab_min = float(gs.get("abyssus_phys_min_per_rage", 0.0) or 0.0) or (1.0 if has_abyssus else 0.0)
    ab_max = float(gs.get("abyssus_phys_max_per_rage", 0.0) or 0.0) or (3.0 if has_abyssus else 0.0)
    ab_pt = float(gs.get("abyssus_inc_phys_taken_per_rage", 0.0) or 0.0) or (1.0 if has_abyssus else 0.0)
    ab_lok = float(gs.get("abyssus_life_on_kill_per_rage", 0.0) or 0.0) or (1.0 if has_abyssus else 0.0)

    rys_min = float(gs.get("ryslatha_less_min_phys_pct", 0.0) or 0.0) or 30.0
    rys_max = float(gs.get("ryslatha_more_max_phys_pct", 0.0) or 0.0) or 35.0

    return {
        "item_rarity_pct": iir_total,
        "loreweave_max_res": loreweave_max,
        "has_atziris_acuity": "Atziri's Acuity" in item_names,
        "has_ryslathas_coil": "Ryslatha's Coil" in item_names,
        "has_doryanis_prototype": "Doryani's Prototype" in item_names,
        "has_defiance_of_destiny": "Defiance of Destiny" in item_names,
        "has_yoke_of_suffering": has_yoke,
        "has_xophs_blood": has_xoph,
        "has_aegis_aurora": "Aegis Aurora" in item_names,
        "has_sacred_flame": "Sacred Flame" in item_names,
        "has_brass_dome": "The Brass Dome" in item_names,
        "has_maligaros_virtuosity": "Maligaro's Virtuosity" in item_names,
        "has_howa": has_howa,
        "has_abyssus": has_abyssus,
        "has_atziris_disdain": "Atziri's Disdain" in item_names,
        "temporalis_flat_cdr_s": temp_cdr_s,
        "self_life_degen_pct_s": float(gs.get("self_life_degen_pct", 0.0) or 0.0)
        + float(ts.get("self_life_degen_pct", 0.0) or 0.0),
        "corrupted_mana_to_life_pct": corrupted_m2l,
        "yoke_inc_dmg_per_ailment_pct": yoke_pct,
        "reduced_ele_ailment_dur_pct": float(gs.get("reduced_ele_ailment_dur_pct", 0.0) or 0.0)
        + float(ts.get("reduced_ele_ailment_dur_pct", 0.0) or 0.0),
        "non_fire_taken_as_fire_pct": nf_to_fire,
        "abyssus_phys_min_per_rage": ab_min,
        "abyssus_phys_max_per_rage": ab_max,
        "abyssus_inc_phys_taken_per_rage": ab_pt,
        "abyssus_life_on_kill_per_rage": ab_lok,
        "ryslatha_less_min_phys_pct": rys_min,
        "ryslatha_more_max_phys_pct": rys_max,
    }


def resolve_character_stats(
    state: BuildState,
    weapon_set: Literal[1, 2, 3] = 1,
    *,
    extra_tree_stats: Mapping[str, float] | None = None,
    _accessed_tree_keys: set[str] | None = None,
) -> ResolvedWeaponSetStats:
    """Resolve exact character stats for ``weapon_set`` with strict WS1/WS2/WS3 isolation and all Keystones."""
    base_str, base_dex, base_int = _cached_class_base_attrs()[state.spec.class_name]
    ws_spec = (state.ws1_nodes, state.ws2_nodes, state.ws3_nodes)[weapon_set - 1]
    ws_m = _extract_node_id_choice(state.asc_choices.get(f"ws{weapon_set}_mastery"))
    active_list = [str(n) for n in (*state.shared_nodes, *ws_spec, *state.disconnected_nodes, *state.asc_nodes)]
    if ws_m and ws_m not in active_list:
        active_list.append(ws_m)
    # Include any isMultipleChoiceOption node ID selected via `asc_choices` (e.g., 49874 Karui Artefacts).
    raw_nodes = tg.load_raw_tree()["nodes"]
    for ck, cv in state.asc_choices.items():
        if ck in ("ws1_mastery", "ws2_mastery", "ws3_mastery", "threads_of_chaos_element"):
            continue
        opt_id = _extract_node_id_choice(cv)
        if opt_id and opt_id not in active_list and raw_nodes.get(opt_id, {}).get("isMultipleChoiceOption"):
            active_list.append(opt_id)

    ws_warnings: list[str] = []
    ts, extra_ks, fc_pen = _aggregate_ws_tree_stats(
        state,
        active_list,
        _build_archetype_profile(state.spec, state.skills),
        warnings_out=ws_warnings,
    )
    if extra_tree_stats:
        ts = dict(ts)
        for k_ex, v_ex in extra_tree_stats.items():
            ts[k_ex] = ts.get(k_ex, 0.0) + float(v_ex)
    if _accessed_tree_keys is not None:
        ts = _TrackedTreeStats(ts, _accessed_tree_keys)
    conquered_ks_nids = frozenset(
        k.split(":", 1)[1] for k, v in ts.items() if k.startswith("conquered_keystone_nid:") and float(v) > 0.0
    )
    active = frozenset((*active_list, *extra_ks)) - conquered_ks_nids

    lmtg, pmfh = NODE_LEAD_ME_THROUGH_GRACE in active, NODE_PROTECT_ME_FROM_HARM in active
    has_mm, cg, ld_n = NODE_MANIFOLD_MASTER in active, NODE_CHAYULAS_GIFT in active, NODE_LUCID_DREAMING in active
    ci, bm = KS_CHAOS_INOCULATION in active, KS_BLOOD_MAGIC in active
    mom, eb = KS_MIND_OVER_MATTER in active, KS_ELDRITCH_BATTERY in active
    rt, aof = KS_RESOLUTE_TECHNIQUE in active, KS_AVATAR_OF_FIRE in active
    ir, gb = KS_IRON_REFLEXES in active, KS_GIANTS_BLOOD in active

    # Evaluate ascendancy `variantEffects` selections cleanly from `state.asc_choices`.
    def _variant_eff(nid: str) -> int | None:
        raw_v = state.asc_choices.get(nid)
        if raw_v is None:
            nd_nm = str(raw_nodes.get(nid, {}).get("name") or "")
            raw_v = state.asc_choices.get(f"{nd_nm} ({nid})")
        ext = _extract_node_id_choice(raw_v)
        return int(ext) if ext is not None else None

    lead_crusade_mode = ""
    if NODE_LEAD_THE_CRUSADE in active:
        lc_eff = _variant_eff(NODE_LEAD_THE_CRUSADE)
        lead_crusade_mode = "surrounded" if lc_eff == 996 else "boss"
    def_styles_mode = ""
    if NODE_DEFENSIVE_STYLES in active:
        ds_eff = _variant_eff(NODE_DEFENSIVE_STYLES)
        if ds_eff == 60964:
            def_styles_mode = "rage_prevent"
        elif ds_eff == 14514:
            def_styles_mode = "leech_overflow"
        elif ds_eff == 25284:
            def_styles_mode = "deflect_frenzy"
    lucid_color = "purple"
    if ld_n:
        ld_eff = _variant_eff(NODE_LUCID_DREAMING)
        if ld_eff == 26283:
            lucid_color = "blue"
        elif ld_eff == 56331:
            lucid_color = "red"

    raw_active_items = _active_items_for_ws(state.items, weapon_set)
    # Enforce disabled slots (`Thief's Torment` disables the other Ring slot; `The Bringer of Rain` disables Body Armour)
    # BEFORE loadout aggregation and primitive extraction so direct `resolve_character_stats` / `evaluate_build_state`
    # callers NEVER gain stats from illegal paired slots.
    _disabled_slots: list[str] = []
    _raw_names = {it.name for it in raw_active_items}
    if "Thief's Torment" in _raw_names and "Ring1" in state.items and "Ring2" in state.items:
        _other_ring = "Ring2" if state.items["Ring1"].name == "Thief's Torment" else "Ring1"
        _disabled_slots.append(_other_ring)
        ws_warnings.append(
            f"Thief's Torment: You cannot use your other Ring slot ({_other_ring} disabled and stats ignored)"
        )
    if "The Bringer of Rain" in _raw_names and "BodyArmour1" in state.items:
        _disabled_slots.append("BodyArmour1")
        ws_warnings.append(
            "The Bringer of Rain: Body Armour slot is disabled while The Bringer of Rain is equipped (stats ignored)"
        )
    if _disabled_slots:
        _dis_set = set(_disabled_slots)
        active_items = tuple(it for it in raw_active_items if it.slot not in _dis_set)
    else:
        active_items = raw_active_items
    can_use_bonded = bool(
        state.asc_choices.get("can_use_bonded")
        or ts.get("can_use_bonded", 0.0) > 0.0
        or any(it.computed_global.get("can_use_bonded", 0.0) > 0.0 for it in active_items)
    )
    # Extract non-legacy unique primitives & granted keystones BEFORE loadout aggregation
    # so granted Giant's Blood / keystones apply to aggregate_loadout.
    active_items_map = {
        sl: it for sl, it in state.items.items() if it in active_items and it.name not in _LEGACY_SIM_HANDLED_UNIQUES
    }
    equipped_prims = _extract_non_legacy_equipped_primitives(active_items_map)
    granted_ks: frozenset[str] = frozenset()
    if equipped_prims:
        granted_ks = up.collect_granted_keystones(active_items_map)
        if granted_ks:
            ci = ci or ("Chaos Inoculation" in granted_ks)
            bm = bm or ("Blood Magic" in granted_ks)
            mom = mom or ("Mind over Matter" in granted_ks)
            eb = eb or ("Eldritch Battery" in granted_ks)
            rt = rt or ("Resolute Technique" in granted_ks)
            aof = aof or ("Avatar of Fire" in granted_ks)
            ir = ir or ("Iron Reflexes" in granted_ks)
            gb = gb or ("Giant's Blood" in granted_ks)
    ub = cat.all_base_items()
    loadout, gs = _cached_aggregate_loadout_and_gs(
        active_items, weapon_set, lmtg, gb, 20.0 if has_mm else 0.0, can_use_bonded
    )
    _def_pm = up.compute_defense_primitive_mods(equipped_prims, context="boss") if equipped_prims else None
    _sp_pm = up.compute_spirit_primitive_mods(equipped_prims) if equipped_prims else None
    if equipped_prims:
        ws_warnings.extend(up.collect_primitive_warnings(equipped_prims))
    # Strict honesty warning for unmodeled party/ally aura uniques (e.g. Leer Cast, The Brass Dome).
    for _it_w in active_items:
        if _it_w.rarity != "Unique":
            continue
        _bdef_w = ub.get(_it_w.base_name)
        _all_w_lines = tuple(_it_w.unique_lines) + (
            tuple(_it_w.implicit_lines_override)
            if _it_w.implicit_lines_override is not None
            else (tuple(_bdef_w.implicit_lines) if _bdef_w is not None else ())
        )
        if any("allies in your presence" in str(ln).lower() for ln in _all_w_lines) and not any(
            _it_w.name in w for w in ws_warnings
        ):
            ws_warnings.append(f"{_it_w.name}: Allies-in-Presence party aura is unmodeled in solo combat sim.")
    weap_classes = tuple(
        ub[it.base_name].item_class for it in active_items if ub[it.base_name].item_class in im.WEAPON_CLASSES
    )
    if _def_pm and _def_pm.get("cannot_dual_wield") and loadout.is_dual_wield:
        ws_warnings.append("Feral Amulet: Cannot Dual Wield while a Feral unique amulet is equipped")
    bm = (
        bm
        or loadout.blood_magic
        or bool(loadout.global_stats.get("blood_magic", 0.0) > 0.0)
        or bool(_sp_pm and _sp_pm.get("blood_magic_life_cost"))
    )
    _apply_unique_ring_scaling(active_items, gs)

    # Wave 21: count corrupted items, socketed runes, and socketed idols across active_items.
    _corrupted_item_count = sum(
        1 for it in active_items if bool(getattr(it, "is_corrupted", False) or getattr(it, "corrupted", False))
    )
    _aug_db = im.load_all_augments_data()
    _socketed_rune_count = 0
    _socketed_idol_count = 0
    for _it_aug in active_items:
        for _anm in _it_aug.augments or ():
            _adef = _aug_db.get(_anm)
            if _adef is not None:
                _at = str(getattr(_adef, "aug_type", "") or "").strip()
                if _at == "Rune" or (not _at and "rune" in _anm.lower()):
                    _socketed_rune_count += 1
                elif _at == "Idol" or "idol" in _anm.lower():
                    _socketed_idol_count += 1
            else:
                _anl = _anm.lower()
                if "rune" in _anl:
                    _socketed_rune_count += 1
                elif "idol" in _anl:
                    _socketed_idol_count += 1
    if _corrupted_item_count > 0:
        _ss_pc = ts.get("inc_skill_speed_per_corrupted", 0.0) + gs.get("inc_skill_speed_per_corrupted", 0.0)
        if _ss_pc != 0.0:
            gs["skill_speed"] = gs.get("skill_speed", 0.0) + _ss_pc * _corrupted_item_count
        _sp_pc = ts.get("inc_spirit_per_corrupted", 0.0) + gs.get("inc_spirit_per_corrupted", 0.0)
        if _sp_pc != 0.0:
            gs["spirit_pct"] = gs.get("spirit_pct", 0.0) + _sp_pc * _corrupted_item_count
        _cr_pc = ts.get("chaos_res_per_corrupted", 0.0) + gs.get("chaos_res_per_corrupted", 0.0)
        if _cr_pc != 0.0:
            gs["chaos_res"] = gs.get("chaos_res", 0.0) + _cr_pc * _corrupted_item_count
    if _socketed_rune_count > 0:
        _ere_pr = ts.get("extra_random_ele_per_rune", 0.0) + gs.get("extra_random_ele_per_rune", 0.0)
        if _ere_pr != 0.0:
            _share = (_ere_pr * _socketed_rune_count) / 3.0
            gs["extra_fire"] = gs.get("extra_fire", 0.0) + _share
            gs["extra_cold"] = gs.get("extra_cold", 0.0) + _share
            gs["extra_light"] = gs.get("extra_light", 0.0) + _share
    _spirit_per_idol_bonus = (ts.get("spirit_per_idol", 0.0) + gs.get("spirit_per_idol", 0.0)) * _socketed_idol_count
    _extra_rune_sockets = 5 if (NODE_RUNIC_MERIDIANS in active) else 0
    _extra_curse_limit = (1 if (NODE_WHISPERS_OF_DOOM in active) else 0) + int(
        ts.get("extra_curse_limit", 0.0) + gs.get("extra_curse_limit", 0.0)
    )
    _onslaught_charm_active = bool((_def_pm and _def_pm.get("onslaught_charm")) or gs.get("onslaught_charm", 0.0) > 0.0)
    _lucky_block = bool((_def_pm and _def_pm.get("lucky_block")) or gs.get("lucky_block", 0.0) > 0.0)
    _bdt_pm = _def_pm.get("block_dmg_taken_pct") if _def_pm else None
    _block_dmg_taken_pct = max(
        float(_bdt_pm) if _bdt_pm is not None else 0.0,
        float(gs.get("block_dmg_taken_pct", 0.0) or 0.0),
        float(gs.get("blocked_hit_dmg_taken_pct", 0.0) or 0.0),
    )

    def _s(k: str) -> float:
        return ts.get(k, 0.0) + gs.get(k, 0.0)

    act_n = state.stage.act_num
    cc = cc_mod.normalize_campaign_choices(state.campaign_choices)
    crw = mech.resolve_campaign_rewards(choices=cc, act_num=act_n)
    t_str, t_dex, t_int = cc_mod.campaign_tattoo_attribute_bonuses(cc, stage_num=act_n)
    c_life = crw.flat_life if (act_n is None or act_n >= 1) else 0
    c_ilife = crw.inc_life_pct if (act_n is None or act_n >= 3) else 0
    c_imana = crw.inc_mana_pct if (act_n is None or act_n >= 3) else 0
    c_mreg = crw.inc_mana_regen_pct if (act_n is None or act_n >= 3) else 0
    inc_def = (crw.inc_global_defences_pct if (act_n is None or act_n >= 4) else 0) / 100.0

    pct_a, all_a = _s("pct_attr") / 100.0, _s("all_attr")
    tot_str = math.floor((base_str + t_str + _s("str") + all_a) * (1.0 + pct_a + _s("pct_str") / 100.0))
    tot_dex = math.floor((base_dex + t_dex + _s("dex") + all_a) * (1.0 + pct_a + _s("pct_dex") / 100.0))
    tot_int = math.floor((base_int + t_int + _s("int") + all_a) * (1.0 + pct_a + _s("pct_int") / 100.0))

    has_bst = ts.get("timeless_keystone:Black Scythe Training", 0.0) > 0.0
    has_ct = ts.get("timeless_keystone:Circular Teachings", 0.0) > 0.0
    has_kt = ts.get("timeless_keystone:Knightly Tenets", 0.0) > 0.0
    has_sac_mind = ts.get("timeless_keystone:Sacrifice of Mind", 0.0) > 0.0
    has_sac_blood = ts.get("timeless_keystone:Sacrifice of Blood", 0.0) > 0.0
    has_sac_flesh = ts.get("timeless_keystone:Sacrifice of Flesh", 0.0) > 0.0
    has_sac_loyalty = ts.get("timeless_keystone:Sacrifice of Loyalty", 0.0) > 0.0
    has_sac_sight = ts.get("timeless_keystone:Sacrifice of Sight", 0.0) > 0.0
    _no_int_mana_bonus = bool(
        gs.get("no_int_mana_bonus", 0.0) > 0.0
        or (_def_pm and _def_pm.get("no_int_mana_bonus"))
        or any(it.name == "Enfolding Dawn" for it in active_items)
    )
    bstats = mech.base_stats(
        state.stage.char_lv,
        0 if has_bst else tot_str,
        0 if has_ct else tot_dex,
        0 if (has_kt or _no_int_mana_bonus) else tot_int,
    )
    ps_bon = _collect_persistent_spirit_support_bonuses(state.skills, weapon_set)

    fc_life_m = fc_pen.get("less_life", 1.0)
    fc_mana_m = fc_pen.get("less_mana", 1.0)
    fc_def_m = fc_pen.get("less_defences", 1.0)
    fc_ms_m = fc_pen.get("less_ms", 1.0)
    fc_dmg_m = fc_pen.get("less_damage", 1.0)

    item_names = {it.name for it in active_items}
    uniq_meta = _apply_unique_mechanics(active_items, item_names, gs, ts, tot_str, tot_dex, tot_int)

    flat_life = bstats.life - (float(tot_str) if (gb and not has_bst) else 0.0) + c_life + _s("life_flat")
    life_conv = 0.0
    life_to_es_pct = max(0.0, _s("life_to_es_conv_pct"))
    if not ci and life_to_es_pct > 0.0:
        life_conv = flat_life * min(0.95, life_to_es_pct / 100.0)
        flat_life -= life_conv
    max_life = 1.0 if ci else max(1.0, flat_life * max(0.0, 1.0 + (c_ilife + _s("life_pct")) / 100.0) * fc_life_m)
    aof = aof or uniq_meta["has_xophs_blood"] or _s("avatar_of_fire") > 0.0
    all_ele = _s("all_ele_res")
    raw_fire_res = _s("fire_res") + all_ele
    raw_cold_res = _s("cold_res") + all_ele
    raw_light_res = _s("light_res") + all_ele
    uncap_fire_to_ar = _s("uncapped_fire_res_to_armour")
    uncap_cold_to_es = _s("uncapped_cold_res_to_es")
    uncap_light_to_ev = _s("uncapped_light_res_to_evasion")
    helm_it = state.items.get("Helm1")
    body_it = state.items.get("BodyArmour1")
    helm_es = float(helm_it.computed_local.get("es", 0.0)) if helm_it is not None else 0.0
    body_ar = float(body_it.computed_local.get("armour", 0.0)) if body_it is not None else 0.0
    body_ev = float(body_it.computed_local.get("evasion", 0.0)) if body_it is not None else 0.0
    body_es = float(body_it.computed_local.get("es", 0.0)) if body_it is not None else 0.0
    sw_es = (body_ev / 12.0) if (ts.get("spectral_ward", 0.0) > 0.0 and body_ev > 0.0) else 0.0
    max_mana = max(
        1.0, (bstats.mana + _s("mana_flat")) * max(0.0, 1.0 + (c_imana + _s("mana_pct")) / 100.0) * fc_mana_m
    )
    life_extra_es = (max_life * max(0.0, _s("life_as_extra_es_pct")) / 100.0) if not ci else 0.0
    mana_extra_es = max_mana * max(0.0, _s("mana_as_extra_es_pct")) / 100.0
    skin_es = max(0.0, raw_cold_res) * uncap_cold_to_es if uncap_cold_to_es > 0.0 else 0.0
    bst_es_pct = float(tot_str // 2) if has_bst else 0.0
    max_es = max(
        0.0,
        (
            (loadout.gear_local_es + _s("es_flat") + life_conv + sw_es + skin_es)
            * max(0.0, 1.0 + inc_def + (_s("es_pct") + bst_es_pct) / 100.0)
            * fc_def_m
            + helm_es * (_s("helm_es_pct") / 100.0) * fc_def_m
            + body_es * (_s("body_es_pct") / 100.0) * fc_def_m
            + life_extra_es
            + mana_extra_es
        )
        * max(0.0, 1.0 + _s("more_global_es_pct") / 100.0),
    )
    if eb:
        max_mana, max_es = max_mana + max_es, 0.0
    if bm:
        max_mana = 0.0

    # Conditional surrounded state (`Keywords.txt:2609`, PoB2 `CalcPerform.lua:725-727`).
    _surr_fewer = round(max(0.0, _s("surrounded_fewer_enemies")))
    surrounded_min_enemies = max(1, 5 - _surr_fewer)
    surrounded_boss_active = surrounded_min_enemies <= 1

    # Conditional evasion/armour matching PoB2 defaults (`HitRecently=True, BeenHitRecently=False`).
    skin_ar = max(0.0, raw_fire_res) * uncap_fire_to_ar if uncap_fire_to_ar > 0.0 else 0.0
    skin_ev = max(0.0, raw_light_res) * uncap_light_to_ev if uncap_light_to_ev > 0.0 else 0.0
    ar_surr = (
        ts.get("armour_while_surrounded", 0.0) + ts.get("ar_ev_while_surrounded", 0.0)
        if surrounded_boss_active
        else 0.0
    )
    ev_surr = (
        ts.get("evasion_while_surrounded", 0.0) + ts.get("ar_ev_while_surrounded", 0.0)
        if surrounded_boss_active
        else 0.0
    )
    ct_ar_pct = float(tot_dex // 2) if has_ct else 0.0
    armour_inc = inc_def + (_s("armour_pct") + ct_ar_pct + ts.get("armour_not_been_hit_rec", 0.0) + ar_surr) / 100.0
    armour = max(
        0.0,
        (loadout.gear_local_armour + _s("armour_flat") + skin_ar) * max(0.0, 1.0 + armour_inc) * fc_def_m
        + body_ar * (_s("body_armour_pct") / 100.0) * fc_def_m,
    )
    ev_cond = ts.get("ev_not_been_hit_rec", 0.0) + ts.get("ev_hit_recently", 0.0) + ev_surr
    kt_ev_pct = float(tot_int // 2) if has_kt else 0.0
    ev_inc = (_s("evasion_pct") + kt_ev_pct + ev_cond + ts.get("evasion_pct_per_10_int", 0.0) * (tot_int // 10)) / 100.0
    sm_ev = helm_es if (ts.get("subterfuge_mask", 0.0) > 0.0 and helm_es > 0.0) else 0.0
    ev_base = max(
        0.0,
        (
            (bstats.evasion + loadout.gear_local_evasion + _s("evasion_flat") + sm_ev + skin_ev)
            * max(0.0, 1.0 + inc_def + ev_inc)
            * fc_def_m
            + body_ev * (_s("body_ev_pct") / 100.0) * fc_def_m
        )
        * max(0.0, 1.0 + _s("more_global_ev_pct") / 100.0),
    )

    ref_m = (
        scoring.endgame_boss_profile()
        if not state.stage.is_campaign
        else mech.monster_stats(state.stage.char_lv, "standard_boss")
    )
    wd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Wind Dancer" and weapon_set in s.weapon_sets), None
    )
    ev_wd_in = ev_base * (sc.PROTECT_ME_FROM_HARM_EV_MULT if pmfh else 1.0)
    wd_mult = (
        mech.wind_dancer_expected_evasion_mult(
            ev_wd_in, ref_m.accuracy, gem_lv=wd_eq.gem_lv, incoming_attack_rate_s=1.0
        )
        if (wd_eq is not None and not ir)
        else 1.0
    )
    ev_pre = ev_base * wd_mult
    ev_eff = ev_pre * (sc.PROTECT_ME_FROM_HARM_EV_MULT if pmfh else 1.0)
    if ir:
        armour += ev_eff
        ev_base = ev_pre = ev_eff = 0.0

    gd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Ghost Dance" and weapon_set in s.weapon_sets), None
    )
    gd_reg = (
        mech.ghost_dance_es_regen_s(ev_eff, ref_m.accuracy, gem_lv=gd_eq.gem_lv, incoming_attack_rate_s=1.0)
        if (gd_eq and ev_eff > 0.0)
        else 0.0
    )

    acc_ex = (tot_str if ts.get("acc_equal_to_str", 0.0) > 0 else 0.0) + (
        tot_int if ts.get("acc_equal_to_int", 0.0) > 0 else 0.0
    )
    acc_inc_pct = _s("acc_pct") + ps_bon["accuracy_inc_pct"]
    acc_m = (1.0 + acc_inc_pct / 100.0) * (2.0 if rt else 1.0)
    accuracy = max(1.0, (bstats.accuracy + _s("acc_flat") + acc_ex) * acc_m)
    tot_mreg_pct = c_mreg + _s("mana_regen_pct") + ps_bon["mana_regen_inc_pct"]
    mreg_m = 1.0 + tot_mreg_pct / 100.0
    # Priority-1 `Sacrifice of Mind` (Kurgal): 50% less Mana Regeneration Rate + Mana Regeneration Overflows max Mana.
    mana_regen_rate_mult = 0.50 if has_sac_mind else 1.0
    # Priority-1 `45918 Mind Over Matter`: "50% less Mana Recovery Rate" is multiplicative (* 0.5),
    # not additive; cancel the additive -50.0 projected by `passive_stat_bridge` before applying `* 0.5`.
    mana_rec_inc = _s("mana_recovery_inc") + _s("mana_recovery_rate_inc") + (50.0 if mom else 0.0)
    mana_rec_mult = max(0.1, 1.0 + mana_rec_inc / 100.0) * (0.5 if mom else 1.0)
    mana_regen_s = max_mana * (bstats.mana_regen_pct_per_s / 100.0) * mreg_m * mana_regen_rate_mult * mana_rec_mult
    life_regen_flat = _s("life_regen_flat")
    # Priority-1 `Sacrifice of Blood` (Tecrod): Regenerate 1 Life/s per 16 Life spent in the past 4 seconds.
    _steady_life_spent_s = max(0.0, _s("life_spent_per_s"))
    if has_sac_blood and _steady_life_spent_s > 0.0:
        life_regen_flat += (_steady_life_spent_s * 4.0) / 16.0
    life_regen_pct_s = _s("life_regen_pct") + ps_bon["life_regen_pct_s"]
    if surrounded_boss_active and not ci:
        life_regen_pct_s += _s("life_regen_pct_while_surrounded")
    life_regen_rate_mult = max(
        0.0, (1.0 + _s("inc_life_regen_rate") / 100.0) * (1.0 - _s("less_life_regen_rate_pct") / 100.0)
    )
    life_rec_red_pct = float(_def_pm.get("life_recovery_rate_red_pct", 0.0) or 0.0) if _def_pm else 0.0
    life_rec_base = max(
        0.1, 1.0 + (_s("inc_life_recovery_rate") + _s("life_recovery_inc") + _s("life_recovery_rate_inc")) / 100.0
    )
    life_rec_mult = (
        life_rec_base * max(0.0, 1.0 - life_rec_red_pct / 100.0) if life_rec_red_pct > 0.0 else life_rec_base
    )
    life_regen_to_es = _s("life_regen_to_es") > 0.0 or ("Zealot's Oath" in granted_ks)
    life_regen_s = (life_regen_flat + max_life * (life_regen_pct_s / 100.0)) * life_regen_rate_mult * life_rec_mult
    if life_regen_to_es:
        life_regen_s = 0.0

    # Apply pre-stat unique primitives (non-legacy uniques only; zero overhead when empty).
    _flat_deflection_rating = 0.0
    if equipped_prims:
        _est_spirit_tot = max(
            0.0,
            (gs.get("spirit", 0.0) + ts.get("spirit", 0.0) + float(crw.spirit))
            * max(0.0, 1.0 + _s("spirit_pct") / 100.0),
        )
        _has_rage_gen_ps = bool(_s("rage_on_melee_hit") > 0.0 or gs.get("rage_on_hit", 0.0) > 0.0)
        _ps_in: dict[str, float] = {
            "level": float(state.stage.char_lv),
            "str": float(tot_str),
            "dex": float(tot_dex),
            "int": float(tot_int),
            "life": max_life,
            "max_life": max_life,
            "mana": max_mana,
            "max_mana": max_mana,
            "es": max_es,
            "max_es": max_es,
            "max_es_pre_zero": max_es,
            "armour": armour,
            "evasion": ev_eff,
            "deflection_rating": 0.0,
            "life_regen": life_regen_s,
            "mana_regen": mana_regen_s,
            "fire_res": _s("fire_res") + _s("all_ele_res"),
            "cold_res": _s("cold_res") + _s("all_ele_res"),
            "lightning_res": _s("light_res") + _s("all_ele_res"),
            "chaos_res": _s("chaos_res"),
            "chaos_res_above_zero": max(0.0, _s("chaos_res")),
            "fire_max_res": 75.0 + _s("max_fire_res"),
            "cold_max_res": 75.0 + _s("max_cold_res"),
            "lightning_max_res": 75.0 + _s("max_light_res"),
            "chaos_max_res": 75.0 + _s("max_chaos_res"),
            "max_rage": 30.0 + _s("max_rage"),
            "rage": (15.0 if _has_rage_gen_ps else 0.0),
            "max_frenzy": 3.0 + _s("max_frenzy_charges"),
            "max_power": 3.0 + _s("max_power_charges"),
            "max_endurance": 3.0 + _s("max_endurance_charges"),
            "spirit": _est_spirit_tot,
            "unreserved_spirit": _est_spirit_tot,
            "reservation_eff_pct": gs.get("reservation_eff_pct", 0.0),
            "buff_spirit_res_eff_pct": _s("spirit_res_eff"),
            "skill_cost_inc_pct": gs.get("skill_cost_inc_pct", 0.0),
            "blood_magic_life_cost": 1.0 if bm else 0.0,
            # `stat_modifier_applies_to` & `stat_per_stat` bridges (all 9 applies_to + computable per-stat uniques)
            "minion_damage": _s("minion_inc_dmg"),
            "player_damage": _s("inc_generic_dmg"),
            "spell_damage": _s("inc_spell"),
            "spell_dmg_inc": _s("inc_spell"),
            "attack_damage": _s("inc_attack"),
            "mana_regen_rate": _s("mana_regen_pct"),
            "es_recharge_rate": _s("es_recharge_rate_inc"),
            "max_block_chance": _s("max_block_pct"),
            "max_all_res": 0.0,
            "stun_buildup_inc": _s("stun_buildup_inc"),
            "freeze_buildup_inc": _s("freeze_buildup_inc"),
            "light_radius": _s("light_radius"),
            "ignite_magnitude": _s("ignite_mag_inc"),
            "blind_effect": _s("blind_effect_inc"),
            "chill_effect": _s("chill_mag_inc"),
            "minion_attack_speed": _s("minion_attack_speed"),
            "player_attack_speed": _s("attack_speed"),
            "damage_recouped_as_life_pct": _s("recoup_life_pct"),
            "convert_life_to_2x_armour_pct": 0.0,
        }
        _ps_out = up.apply_pre_stat_primitives(equipped_prims, _ps_in, context="boss")
        tot_str = int(max(0.0, _ps_out.get("str", float(tot_str))))
        tot_dex = int(max(0.0, _ps_out.get("dex", float(tot_dex))))
        tot_int = int(max(0.0, _ps_out.get("int", float(tot_int))))
        max_life = 1.0 if ci else max(1.0, _ps_out.get("max_life", max_life))
        max_mana = 0.0 if bm else max(0.0, _ps_out.get("max_mana", max_mana))
        max_es = 0.0 if eb else max(0.0, _ps_out.get("max_es", max_es))
        armour = max(0.0, _ps_out.get("armour", armour))
        ev_eff = max(0.0, _ps_out.get("evasion", ev_eff))
        _flat_deflection_rating = max(0.0, _ps_out.get("deflection_rating", 0.0) - _ps_in["deflection_rating"])
        life_regen_s = max(0.0, _ps_out.get("life_regen", life_regen_s))
        mana_regen_s = max(0.0, _ps_out.get("mana_regen", mana_regen_s))
        if _ps_out.get("convert_life_to_2x_armour_pct", 0.0) > 0.0 and not ci:
            _dl_conv = min(0.99, _ps_out["convert_life_to_2x_armour_pct"] / 100.0)
            _dl_amt = max_life * _dl_conv
            max_life = max(1.0, max_life - _dl_amt)
            armour += 2.0 * _dl_amt
        gs["fire_res"] = gs.get("fire_res", 0.0) + (_ps_out["fire_res"] - _ps_in["fire_res"])
        gs["cold_res"] = gs.get("cold_res", 0.0) + (_ps_out["cold_res"] - _ps_in["cold_res"])
        gs["light_res"] = gs.get("light_res", 0.0) + (_ps_out["lightning_res"] - _ps_in["lightning_res"])
        gs["chaos_res"] = gs.get("chaos_res", 0.0) + (_ps_out["chaos_res"] - _ps_in["chaos_res"])
        _mar_d = _ps_out.get("max_all_res", 0.0) - _ps_in["max_all_res"]
        gs["max_fire_res"] = gs.get("max_fire_res", 0.0) + (_ps_out["fire_max_res"] - _ps_in["fire_max_res"]) + _mar_d
        gs["max_cold_res"] = gs.get("max_cold_res", 0.0) + (_ps_out["cold_max_res"] - _ps_in["cold_max_res"]) + _mar_d
        gs["max_light_res"] = (
            gs.get("max_light_res", 0.0) + (_ps_out["lightning_max_res"] - _ps_in["lightning_max_res"]) + _mar_d
        )
        gs["max_chaos_res"] = gs.get("max_chaos_res", 0.0) + (_ps_out["chaos_max_res"] - _ps_in["chaos_max_res"])
        for _rk, _gk in (
            ("max_rage", "max_rage"),
            ("max_frenzy", "max_frenzy_charges"),
            ("max_power", "max_power_charges"),
            ("max_endurance", "max_endurance_charges"),
            ("reservation_eff_pct", "reservation_eff_pct"),
            ("buff_spirit_res_eff_pct", "spirit_res_eff"),
            ("skill_cost_inc_pct", "skill_cost_inc_pct"),
            ("player_damage", "inc_generic_dmg"),
            ("attack_damage", "inc_attack"),
            ("spell_dmg_inc", "inc_spell"),
            ("es_recharge_rate", "es_recharge_rate_inc"),
            ("freeze_buildup_inc", "freeze_buildup_inc"),
            ("ignite_magnitude", "ignite_mag_inc"),
            ("blind_effect", "blind_effect_inc"),
            ("chill_effect", "chill_mag_inc"),
            ("player_attack_speed", "attack_speed"),
            ("damage_recouped_as_life_pct", "recoup_life_pct"),
        ):
            if _ps_out.get(_rk, _ps_in[_rk]) != _ps_in[_rk]:
                gs[_gk] = gs.get(_gk, 0.0) + (_ps_out[_rk] - _ps_in[_rk])
        if _ps_out.get("blood_magic_life_cost", 0.0) > 0.0 and not bm:
            bm = True
            max_mana = 0.0
        if _ps_out.get("spirit", _ps_in["spirit"]) != _ps_in["spirit"]:
            gs["spirit"] = gs.get("spirit", 0.0) + (_ps_out["spirit"] - _ps_in["spirit"])
        raw_fire_res = _s("fire_res") + _s("all_ele_res")
        raw_cold_res = _s("cold_res") + _s("all_ele_res")
        raw_light_res = _s("light_res") + _s("all_ele_res")

    # Defense primitive hard downsides (cannot_evade, cannot_block, cannot_have_es, no_life_regen, no_mana_regen, life_drain_per_s_pct).
    # Note: apply_pre_stat_primitives already applies max_life_less_pct / max_es_less_pct / max_mana_less_pct
    # and res_penalty_all, so we do NOT double-multiply those here.
    prim_cannot_evade = bool(_def_pm and _def_pm.get("cannot_evade"))
    prim_cannot_block = bool(_def_pm and _def_pm.get("cannot_block"))
    prim_cannot_have_es = bool(_def_pm and _def_pm.get("cannot_have_es"))
    prim_no_life_regen = bool(_def_pm and _def_pm.get("no_life_regen"))
    prim_no_mana_regen = bool(_def_pm and _def_pm.get("no_mana_regen"))
    prim_life_drain_pct_s = float(_def_pm.get("life_drain_per_s_pct", 0.0) or 0.0) if _def_pm else 0.0
    if prim_cannot_have_es:
        max_es = 0.0
    if prim_cannot_evade:
        ev_base = ev_pre = ev_eff = 0.0
        gd_reg = 0.0
    if prim_no_life_regen:
        life_regen_s = 0.0
        life_regen_pct_s = 0.0
        life_regen_flat = 0.0
    if prim_no_mana_regen:
        mana_regen_s = 0.0

    # PR 4: Shared Priority-1 subsystems (Runic Ward + Guard, Indigon, Cradle of Blood,
    # Olroth's Resolve, Stone of Lazhwar, Rathpith Globe, Daresso's Defiance, Reins of the Lord,
    # Aegis Aurora, Adonia's Ego, Aurseize/Arvil's Wheel, Coat of Red, Gloamgown, Doedre's Tenure).
    _has_indigon = "Indigon" in item_names
    _has_cradle_of_blood = "Cradle of Blood" in item_names
    _has_olroths_resolve = "Olroth's Resolve" in item_names
    _has_keeper_of_the_arc = "Keeper of the Arc" in item_names
    _has_dustbloom = "Dustbloom" in item_names
    _has_daressos_defiance = "Daresso's Defiance" in item_names
    _has_redblade_banner = "Redblade Banner" in item_names
    _has_goldshaper = "Goldshaper" in item_names
    _has_benevolence = "Benevolence" in item_names
    _has_oros_sacrifice = "Oro's Sacrifice" in item_names
    _has_amor_mandragora = "Amor Mandragora" in item_names
    _has_myris_uxor = "Myris Uxor" in item_names
    _has_corona_of_the_red_sun = "Corona of the Red Sun" in item_names
    _has_reins_of_the_lord = "Reins of the Lord" in item_names
    _has_stone_of_lazhwar = "Stone of Lazhwar" in item_names
    _has_rathpith_globe = "Rathpith Globe" in item_names

    _non_regen_mana_lock = bool(_has_indigon or (_def_pm and _def_pm.get("non_regen_mana_lock")))
    _no_life_flask_use = bool(_def_pm and _def_pm.get("no_life_flask_use"))
    _es_delay_raw = max(
        float(gs.get("es_recharge_delay_set", 0.0) or 0.0),
        float((_def_pm.get("es_recharge_delay_set") or 0.0) if _def_pm else 0.0),
        10.0 if "Gloamgown" in item_names else 0.0,
    )
    _es_recharge_delay_s = _es_delay_raw if _es_delay_raw > 0.0 else 4.0
    _lose_life_on_kill_pct = max(
        float(gs.get("lose_life_pct_on_kill", 0.0) or 0.0),
        float((_def_pm.get("lose_life_pct_on_kill", 0.0) or 0.0) if _def_pm else 0.0),
    )
    if _lose_life_on_kill_pct <= 0.0:
        if "Aurseize" in item_names:
            _lose_life_on_kill_pct += 2.0
        if "Arvil's Wheel" in item_names:
            _lose_life_on_kill_pct += 1.0
    _lose_mana_on_kill_pct = max(
        float(gs.get("lose_mana_pct_on_kill", 0.0) or 0.0),
        float((_def_pm.get("lose_mana_pct_on_kill", 0.0) or 0.0) if _def_pm else 0.0),
    )
    if _lose_mana_on_kill_pct <= 0.0 and "Arvil's Wheel" in item_names:
        _lose_mana_on_kill_pct += 1.0
    _self_bleed_on_hit_chance = max(
        float(gs.get("self_bleed_on_hit_chance", 0.0) or 0.0),
        float((_def_pm.get("self_bleed_on_hit_chance", 0.0) or 0.0) if _def_pm else 0.0),
    )
    if _self_bleed_on_hit_chance <= 0.0 and "Coat of Red" in item_names:
        _self_bleed_on_hit_chance = 25.0
    _spell_cast_time_add_s = float(gs.get("spell_total_cast_time_add_s", 0.0) or 0.0)
    if _spell_cast_time_add_s <= 0.0 and "Doedre's Tenure" in item_names:
        _spell_cast_time_add_s = 0.1
    _max_phys_dr_cap = float((_def_pm.get("max_phys_dr_cap") or 90.0) if _def_pm else 90.0)
    if "Goregirdle" in item_names:
        _max_phys_dr_cap = min(_max_phys_dr_cap, 50.0)
    _has_shield_pre = any(
        it.slot in (f"Offhand{weapon_set}", "Offhand1") and ub[it.base_name].item_class in im.SHIELD_CLASSES
        for it in active_items
    )
    _mana_loss_on_block_pct = float((_def_pm.get("mana_loss_pct_on_block", 0.0) or 0.0) if _def_pm else 0.0)
    if _has_stone_of_lazhwar:
        if _mana_loss_on_block_pct <= 0.0:
            # Priority-1 live `poe2db.tw/us/Stone_of_Lazhwar` GGPK stat: `mana % gained on block -10 — -10 Global`.
            _mana_loss_on_block_pct = 10.0
        # +5% to Block chance per 10% of current maximum Mana you have; Lose 10% of maximum Mana when you Block.
        # Require shield/block eligibility AND sustainable mana regen against block-triggered mana loss
        # so an OOM or shieldless build NEVER gets free permanent +50% Block!
        if _has_shield_pre and not prim_cannot_block and max_mana > 0.0 and not bm and not _non_regen_mana_lock:
            _blk_drain_s = 0.50 * (_mana_loss_on_block_pct / 100.0) * max_mana
            _sust_frac = min(1.0, max(0.0, mana_regen_s / max(1e-6, _blk_drain_s))) if mana_regen_s > 0.0 else 0.0
            _mana_buckets = int(_sust_frac * 10.0)
            if _mana_buckets > 0:
                gs["block_pct"] = gs.get("block_pct", 0.0) + 5.0 * float(_mana_buckets)
        ws_warnings.append(
            f"Stone of Lazhwar: +5% Block per 10% current Mana requires shield/block eligibility and sustains against "
            f"{_mana_loss_on_block_pct:.0f}% max Mana lost per Block."
        )
    _less_rage_eff_pct = float(gs.get("less_rage_effect_pct", 0.0) or 0.0)
    if _less_rage_eff_pct <= 0.0 and any(
        it.name == "Caged Mammoth" and it.computed_global.get("way_of_the_stonefist_variant", 0.0) > 0.0
        for it in active_items
    ):
        _less_rage_eff_pct = 50.0
    # Adonia's Ego: -10% to all Elemental Resistances per Power Charge (apply conservative penalty per active max PC).
    _res_pen_per_pc = float((_def_pm.get("res_penalty_per_power_charge", 0.0) or 0.0) if _def_pm else 0.0)
    if _res_pen_per_pc <= 0.0 and "Adonia's Ego" in item_names:
        _res_pen_per_pc = 10.0
    if _res_pen_per_pc > 0.0:
        _pc_pen = _res_pen_per_pc * max(1.0, float(3 + int(_s("max_power_charges"))))
        gs["fire_res"] = gs.get("fire_res", 0.0) - _pc_pen
        gs["cold_res"] = gs.get("cold_res", 0.0) - _pc_pen
        gs["light_res"] = gs.get("light_res", 0.0) - _pc_pen
        raw_fire_res -= _pc_pen
        raw_cold_res -= _pc_pen
        raw_light_res -= _pc_pen
    # Runic Ward + Guard subsystem (`Svalinn`, `Olroth's Resolve`, `Uhtred's Chalice`, `Eventide Petals`, `Duality`).
    _runic_ward_max = (
        float(gs.get("runic_ward_max", 0.0) or 0.0)
        + float(gs.get("runic_ward_flat", 0.0) or 0.0)
        + float((_def_pm.get("runic_ward_max", 0.0) or 0.0) if _def_pm else 0.0)
    )
    if _runic_ward_max <= 0.0:
        if "Eventide Petals" in item_names:
            _runic_ward_max += 35.0
        if "Duality" in item_names:
            _runic_ward_max += 40.0
    _runic_ward_regen_s = 0.05 * _runic_ward_max
    # Priority-1 `poe2db.tw/us/Olroths_Resolve` 1.0.0 rework: flask-end transition (lose 50% current Runic Ward ->
    # gain 200% as Guard for 10s) is NOT permanently stacked in baseline EHP (`guard_amount = 0.0` conservatively).
    _guard_amount = 0.0
    # Uhtred's Chalice: Lose 5% Life per second while you have no Runic Ward during Effect.
    _uhtred_no_rw_drain = float((_def_pm.get("self_life_pct_no_runic_ward", 0.0) or 0.0) if _def_pm else 0.0)
    if _uhtred_no_rw_drain <= 0.0 and "Uhtred's Chalice" in item_names:
        _uhtred_no_rw_drain = 5.0
    if _uhtred_no_rw_drain > 0.0 and _runic_ward_max <= 0.0:
        prim_life_drain_pct_s += _uhtred_no_rw_drain
    # Nebuloch (`100` Chaos/s per Endurance Charge) & Makoto (`100` Chaos/s) & Fireflower (`100` Fire dmg on Ignite)
    _neb_chaos_per_end = float((_def_pm.get("self_chaos_per_endurance", 0.0) or 0.0) if _def_pm else 0.0)
    _makoto_chaos_dot = float((_def_pm.get("entropic_wasting_chaos_dot", 0.0) or 0.0) if _def_pm else 0.0)
    _fireflower_dmg = float((_def_pm.get("fire_dmg_on_ignite", 0.0) or 0.0) if _def_pm else 0.0)
    _mm_chaos_mana_pct = float((_def_pm.get("chaos_dmg_pct_current_mana_on_flask_end", 0.0) or 0.0) if _def_pm else 0.0)
    _hit_bypass_es_below_half = float((_def_pm.get("hit_bypass_es_below_half_pct", 0.0) or 0.0) if _def_pm else 0.0)
    _overenc_dodge = bool(_def_pm and _def_pm.get("overencumbrance_on_dodge_roll"))
    _lose_life_flat_on_kill = float((_def_pm.get("lose_life_flat_on_kill", 0.0) or 0.0) if _def_pm else 0.0)
    _ch_res_est = 100.0 if ci else min(75.0 + _s("max_chaos_res"), _s("chaos_res") * (2.0 if cg else 1.0))
    if not ci and max_life > 1.0:
        if _neb_chaos_per_end > 0.0:
            _neb_stacks = max(1, 3 + int(_s("max_endurance_charges")))
            _neb_dps = _neb_chaos_per_end * float(_neb_stacks) * max(0.0, 1.0 - _ch_res_est / 100.0)
            prim_life_drain_pct_s += (_neb_dps / max_life) * 100.0
            ws_warnings.append(
                f"Nebuloch: {_neb_chaos_per_end:.0f} Chaos damage/s per Endurance Charge ({_neb_stacks} charges) enforced as self-degen."
            )
        if _makoto_chaos_dot > 0.0:
            _mak_dps = _makoto_chaos_dot * max(0.0, 1.0 - _ch_res_est / 100.0)
            prim_life_drain_pct_s += (_mak_dps / max_life) * 100.0
        if _fireflower_dmg > 0.0:
            _f_res_est = min(
                75.0 + _s("max_fire_res"), raw_fire_res - float(mech.act_ele_res_penalty_pct(state.stage.act_num))
            )
            _ff_dps = _fireflower_dmg * max(0.0, 1.0 - _f_res_est / 100.0)
            prim_life_drain_pct_s += (_ff_dps / max_life) * 100.0
            ws_warnings.append(
                f"Fireflower: Take {_fireflower_dmg:.0f} Fire damage when you Ignite an enemy enforced as self-damage."
            )
    if _mm_chaos_mana_pct > 0.0:
        ws_warnings.append(
            f"Melting Maelstrom: Take {_mm_chaos_mana_pct:.0f}% of current Mana as Chaos damage when Flask effect ends enforced on EHP."
        )
    # Aegis Aurora: Recover ES equal to 2% of Armour over 4s when you Block.
    _aegis_es_pct = float((_def_pm.get("aegis_es_on_block_pct", 0.0) or 0.0) if _def_pm else 0.0)
    if _aegis_es_pct <= 0.0 and uniq_meta["has_aegis_aurora"]:
        _aegis_es_pct = 2.0
    _aegis_es_regen_on_block_s = (
        (armour * (_aegis_es_pct / 100.0) / 4.0) if (_aegis_es_pct > 0.0 and armour > 0.0) else 0.0
    )
    # Reins of the Lord: Petrified Blood (+Armour = unreserved max Life at 50% conservative steady uptime).
    if _has_reins_of_the_lord and not ci:
        armour += 0.50 * max_life
    # Cradle of Blood (`Bloodwell`): 1% Extra Phys per 10 flask charges consumed (max 200 charges at mid-roll 300% inc -> 20% when upfront life cost exists).
    _bloodwell_extra_phys_pct = 0.0
    if _has_cradle_of_blood and (
        bm or _s("mana_cost_to_life_pct") > 0.0 or _s("life_cost_inc") > 0.0 or _has_rathpith_globe
    ):
        # Conservative 100 charges consumed (10% Extra Phys) when build actually pays upfront Life costs.
        _bloodwell_extra_phys_pct = 10.0
    _dmg_taken_red_pct = float((_def_pm.get("dmg_taken_red_pct", 0.0) or 0.0) if _def_pm else 0.0)
    _ar_to_deflect_pct = float((_def_pm.get("ar_to_deflect_pct", 0.0) or 0.0) if _def_pm else 0.0)
    _magic_barrier_defl_prev = float((_def_pm.get("magic_barrier_deflect_prevent_pct", 0.0) or 0.0) if _def_pm else 0.0)
    if _magic_barrier_defl_prev <= 0.0 and "Stalwart Ode" in item_names:
        _magic_barrier_defl_prev = 7.5
    if _has_daressos_defiance:
        # Priority-1 `Daresso's Defiance`: +5% of Armour applies to Elemental Damage per 5% Deflect chance.
        # Use exact `mech.deflect_chance(rating, monster_acc)` (NOT invented `rating / (rating + 1000)`!).
        _dd_defl_rating = (
            ev_eff * max(0.0, (_s("ev_to_deflect") / 100.0))
            + armour * (_ar_to_deflect_pct / 100.0)
            + _flat_deflection_rating
        )
        _dd_mon_lv = state.stage.char_lv if state.stage.is_campaign else 82
        _dd_mon_acc = float(mech.monster_stats(_dd_mon_lv).accuracy)
        _dd_defl_ch = mech.deflect_chance(_dd_defl_rating, _dd_mon_acc) if _dd_defl_rating > 0.0 else 0.0
        gs["armour_to_ele"] = gs.get("armour_to_ele", 0.0) + float(int(_dd_defl_ch * 100.0 // 5)) * 5.0
    # Dustbloom (`Fragile Regrowth`): 1 stack/s (max 10), when hit recover 10% max Life/Mana per stack over 4s (conservative 2-stack cadence).
    if _has_dustbloom and not ci and not prim_no_life_regen:
        life_regen_s += (0.20 * max_life / 4.0) * life_rec_mult
    # Parry Buckler primitive modifiers
    _parry_cw_stacks = 10.0 if "Silverthorne" in item_names else 0.0
    _parried_mode_spell = "Nocturne" in item_names
    _parried_mag_inc_pct = 50.0 if "Dunkelhalt" in item_names else 0.0
    _parried_dur_inc_pct = (50.0 if "Calgyra's Arc" in item_names else 0.0) + (
        100.0 if "Nocturne" in item_names else 0.0
    )
    if "Dunkelhalt" in item_names and _block_dmg_taken_pct < 50.0:
        _block_dmg_taken_pct = 50.0

    life_reserved_pct = 0.0
    has_her_declaration = False
    has_oisins_oath = False
    for eq_ws in state.skills:
        if not eq_ws.enabled or weapon_set not in eq_ws.weapon_sets:
            continue
        sp_ws = cat.load_skill_spec(eq_ws.name)
        has_atziri_c = False
        for sn_ws in eq_ws.supports:
            se_ws = cat.get_support_effect(sn_ws)
            if se_ws.lineage_mechanic == "atziris_communion":
                has_atziri_c = True
            elif se_ws.lineage_mechanic == "her_declaration":
                has_her_declaration = True
            elif (
                se_ws.mana_leech_from_elemental
                or se_ws.lineage_mechanic == "oisins_oath"
                or _fold_ascii_lower(sn_ws) == "oisin's oath"
            ):
                has_oisins_oath = True
        if has_atziri_c and sp_ws.reservation_spirit > 0:
            life_reserved_pct += 0.66 * float(sp_ws.reservation_spirit)
    unreserved_max_life = max(1.0, max_life * max(0.0, 1.0 - life_reserved_pct / 100.0)) if not ci else 1.0

    boss_dur_ref = 25.0 if state.stage.is_campaign else 48.0
    mf_boss, mf_clear, lf_boss, lf_clear = _compute_flask_recovery_rates(
        state.items,
        ts,
        crw,
        ps_bon,
        gs=gs,
        mana_rec_mult=mana_rec_mult,
        life_rec_mult=life_rec_mult,
        boss_dur_s=boss_dur_ref,
    )
    if _non_regen_mana_lock or _has_cradle_of_blood:
        mf_boss = 0.0
        mf_clear = 0.0
    if _no_life_flask_use:
        lf_boss = 0.0
        lf_clear = 0.0
    else:
        _flask_cu_inc = float((_def_pm.get("flask_charges_used_inc_pct", 0.0) or 0.0) if _def_pm else 0.0)
        if _flask_cu_inc <= 0.0 and _has_olroths_resolve:
            _flask_cu_inc = 125.0
        if _flask_cu_inc > 0.0:
            _cu_scale = 1.0 / (1.0 + _flask_cu_inc / 100.0)
            lf_boss *= _cu_scale
            lf_clear *= _cu_scale
        if _def_pm and float(_def_pm.get("less_life_recovered_pct", 0.0) or 0.0) > 0.0:
            _lfr_m = max(0.0, 1.0 - float(_def_pm["less_life_recovered_pct"]) / 100.0)
            lf_boss *= _lfr_m
            lf_clear *= _lfr_m

    toc_c = str(state.asc_choices.get("threads_of_chaos_element", "")).strip().lower()
    if not toc_c and NODE_THREADS_OF_CHAOS in active:
        toc_eff = _variant_eff(NODE_THREADS_OF_CHAOS)
        toc_c = {63530: "fire", 48096: "cold", 53592: "light"}.get(toc_eff or -1, "")
    toc_el = toc_c if (NODE_THREADS_OF_CHAOS in active and toc_c in ("cold", "fire", "light")) else None
    ignore_armour_ms = bool(
        ts.get("ignore_armour_ms_penalty", 0.0) > 0.0
        or ts.get("ignore_armour_ms_pen", 0.0) > 0.0
        or gs.get("ignore_armour_ms_pen", 0.0) > 0.0
        or gs.get("ignore_armour_ms_penalty", 0.0) > 0.0
    )
    base_ms_pen_frac = 0.0 if ignore_armour_ms else (loadout.gear_ms_pen / 100.0)
    _max_frenzy = max(1, int(3 + _s("max_frenzy_charges")))
    _ms_per_fc = gs.get("move_speed_per_frenzy", 0.0) + ts.get("move_speed_per_frenzy", 0.0)
    _fc_ms_bonus = (_ms_per_fc * _max_frenzy) if (_ms_per_fc != 0.0 and has_frenzy_charge_generator(state)) else 0.0
    _surr_ms_bonus = ts.get("move_speed_while_surrounded", 0.0) if surrounded_boss_active else 0.0
    # Gate The Fall of the Axe Onslaught Charm conservatively to 0.0 on boss (weapon_set == 2); clear 0.80 if charms allowed.
    _charms_blocked = bool(_def_pm and _def_pm.get("charms_cannot_be_used"))
    _onslaught_ms_bonus = (
        (10.0 * (0.0 if weapon_set == 2 else 0.80)) if (_onslaught_charm_active and not _charms_blocked) else 0.0
    )
    inc_ms_frac = (_s("move_speed") + _fc_ms_bonus + _surr_ms_bonus + _onslaught_ms_bonus) / 100.0
    ms_mult = max(0.0, (1.0 + base_ms_pen_frac) * (1.0 + inc_ms_frac) * fc_ms_m)
    eff_ms = (ms_mult - 1.0) * 100.0
    if _overenc_dodge:
        eff_ms -= 10.0
    if (_def_pm and _def_pm.get("qotf_ms_override")) or "Queen of the Forest" in item_names:
        # Priority-1 `poe2db.tw/us/Queen_of_the_Forest`: Increases Movement Speed by 25%, plus 1% per 600 Evasion Rating,
        # up to a maximum of 75%. Other Modifiers to Movement Speed except for Sprinting do not apply.
        _qotf_p = (_def_pm.get("qotf_ms_params") if _def_pm else None) or {}
        _q_base = float(_qotf_p.get("base_ms_pct", 25.0))
        _q_per = max(1.0, float(_qotf_p.get("evasion_per_1pct", 600.0)))
        _q_cap = float(_qotf_p.get("cap_pct", 75.0))
        eff_ms = min(_q_cap, _q_base + float(int(max(0.0, ev_eff) // _q_per)))
    e2c = gs.get("ele_to_chaos_100", 0.0) > 0.0
    bb_imp = round(gs.get("belmunds_bane_impales", 0.0)) or (5 if "Belmund's Bane" in item_names else 0)
    # Priority-1 `Greentusk.txt`: Engage applies Parried only while in Off-hand.
    _act_item_ids = {id(it) for it in active_items}
    gt_pe = any(
        sl in ("Offhand1", "Offhand2", "Offhand3") and it.name == "Greentusk"
        for sl, it in state.items.items()
        if id(it) in _act_item_ids
    )
    crit_ign = bool(
        NODE_SUNDER_MY_ENEMIES in active
        or ts.get("ignore_enemy_res", 0.0) > 0.0
        or gs.get("crit_ignores_ele_res", 0.0) > 0.0
        or ts.get("crit_ignores_ele_res", 0.0) > 0.0
    )
    inev_crits = bool(
        loadout.inevitable_attack_crits
        or gs.get("inevitable_attack_crits", 0.0) > 0.0
        or ts.get("inevitable_attack_crits", 0.0) > 0.0
    )
    life_on_kill_pct = ps_bon["life_on_kill_pct"] + _s("recover_life_on_kill") - _lose_life_on_kill_pct
    rem_pickup_inc = ts.get("remnant_pickup_range_inc", 0.0) / 100.0
    p1 = (weapon_set, tot_str, tot_dex, tot_int, max_life, max_mana, max_es, armour)
    p2 = (ev_base, ev_pre, ev_eff, wd_mult, gd_reg, accuracy, mana_regen_s, life_regen_s)
    _eff_mana_leech = 0.0 if _non_regen_mana_lock else _s("phys_mana_leech")
    p3 = (life_on_kill_pct, _s("phys_life_leech"), _eff_mana_leech, eff_ms)
    p4a = (raw_fire_res, raw_cold_res, raw_light_res)
    lw_cap = uniq_meta["loreweave_max_res"]
    p4b = (
        100.0 if ci else _s("chaos_res") * (2.0 if cg else 1.0),
        lw_cap if lw_cap is not None else (75.0 + _s("max_fire_res")),
        lw_cap if lw_cap is not None else (75.0 + _s("max_cold_res")),
    )
    # Priority-1: Chayula's Gift (`59759`) already projects `+10%` into `ts["max_chaos_res"]`; never double-add!
    p4c = (
        lw_cap if lw_cap is not None else (75.0 + _s("max_light_res")),
        100.0 if ci else (75.0 + _s("max_chaos_res")),
    )
    p5 = (loadout, gs, weap_classes, ts, NODE_MASTERY_CONVICTION in active, NODE_MASTERY_CONVICTION in active)
    p6 = (NODE_MASTERY_MALICE in active, 0.30 if (NODE_MASTERY_MALICE in active) else 0.0, e2c, toc_el)
    _has_celestial_conc = bool(
        sc.CELESTIAL_CONCOCTION_NODE_ID in active
        or str(state.anoint_node or "") == sc.CELESTIAL_CONCOCTION_NODE_ID
        or ts.get("celestial_concoction", 0.0) > 0.0
    )
    p7 = (lmtg, pmfh, cg, ld_n, has_mm, _has_celestial_conc, bb_imp, gt_pe)
    p8a, p8b = (
        (ci, bm, mom, eb, rt, aof, ir, gb),
        (30 + int(_s("max_rage")), int(_s("rage_on_melee_hit") + gs.get("rage_on_hit", 0.0))),
    )
    _act_weaps = [it for it in active_items if ub[it.base_name].item_class in im.WEAPON_CLASSES]
    _has_shield = any(
        it.slot in (f"Offhand{weapon_set}", "Offhand1")
        and ub[it.base_name].item_class in ("Shields", "Tower Shields", "Bucklers", "Targes", "Crest Shields")
        for it in active_items
    )
    _max_end = max(0, 3 + int(_s("max_endurance_charges")))
    _has_end_gen = bool(
        _s("extra_endurance_charge_chance_pct") > 0.0
        or _s("endurance_charge_on_hit") > 0.0
        or _s("endurance_charge_on_kill") > 0.0
        or _s("endurance_charge_on_block") > 0.0
        or _s("endurance_charge_when_hit") > 0.0
        or any(
            eq_e.enabled
            and weapon_set in eq_e.weapon_sets
            and eq_e.name in ("Enduring Cry", "Magma Barrier", "Charge Regulation", "Resonating Shield")
            for eq_e in state.skills
        )
    )
    _has_ext_ignite = bool(
        aof
        or uniq_meta["has_xophs_blood"]
        or loadout.weapon_fire_max > 0.0
        or loadout.glob_fire[1] > 0.0
        or _s("extra_fire") > 0.0
        or ts.get("extra_fire_all", 0.0) > 0.0
        or any(
            eq_i.enabled
            and weapon_set in eq_i.weapon_sets
            and not any(
                cat.get_support_effect(sn_i).lineage_mechanic == "innocences_ambition" for sn_i in eq_i.supports
            )
            and (
                eq_i.name
                in (
                    "Herald of Ash",
                    "Infernal Cry",
                    "Flame Wall",
                    "Solar Orb",
                    "Flammability",
                    "Fireball",
                    "Incinerate",
                    "Firestorm",
                    "Ember Fusillade",
                    "Living Bomb",
                )
                or bool(cat.load_skill_spec(eq_i.name).special_flags.get("can_ignite"))
                or bool(
                    (cat.load_skill_spec(eq_i.name).skill_conversions or {}).get("physical", {}).get("fire", 0.0) > 0.0
                )
            )
            for eq_i in state.skills
        )
    )
    _has_ext_pin = bool(
        _s("pin_chance_pct") > 0.0
        or any(
            eq_p.enabled
            and weapon_set in eq_p.weapon_sets
            and not any(
                cat.get_support_effect(sn_p).lineage_mechanic == "darktongues_reproach" for sn_p in eq_p.supports
            )
            and (
                bool(cat.load_skill_spec(eq_p.name).special_flags.get("can_pin"))
                or any(
                    cat.get_support_effect(sn_p).can_pin
                    or bool(cat.get_support_effect(sn_p).extra_fields.get("can_pin"))
                    for sn_p in eq_p.supports
                )
            )
            for eq_p in state.skills
        )
    )
    _has_active_atk = any(
        (sp_a := cat.load_skill_spec(eq_a.name)).is_attack
        and not sp_a.base_deals_no_damage
        and not sp_a.is_persistent
        and not sp_a.is_herald
        and not sp_a.is_triggered
        and (not sp_a.is_travel or sp_a.moves_while_using or eq_a.role in ("boss", "clear"))
        for eq_a in state.skills
        if eq_a.enabled and weapon_set in eq_a.weapon_sets
    )
    _n_distinct_cd = len(
        {
            eq_c.name
            for eq_c in state.skills
            if eq_c.enabled and weapon_set in eq_c.weapon_sets and cat.load_skill_spec(eq_c.name).cooldown_s > 0.0
        }
    )
    _poison_ch = ts.get("poison_chance", 0.0) + gs.get("poison_chance_pct", 0.0)
    _poison_stacks = float(
        gs.get("poison_stacks", 0.0)
        or ts.get("poison_stacks", 0.0)
        or (min(5.0, max(0.0, _poison_ch / 100.0 * 3.0)) if _poison_ch > 0.0 else 0.0)
    )
    _vilenta_pct = 0.0
    for eq_v in state.skills:
        if eq_v.enabled and weapon_set in eq_v.weapon_sets:
            for sn_v in eq_v.supports:
                se_v = cat.get_support_effect(sn_v)
                _vp = float(
                    se_v.extra_fields.get("cast_speed_to_proj_speed_pct", 0.0)
                    or (se_v.extra_fields.get("extra_fields") or {}).get("cast_speed_to_proj_speed_pct", 0.0)
                    or 0.0
                )
                if _vp > 0.0:
                    _vilenta_pct += _vp
    _proj_spd_inc = _s("proj_speed_inc") + _vilenta_pct * max(0.0, _s("cast_speed"))
    _ambush_lucky_frac = (
        sum(1 for it in _act_weaps if float(it.computed_global.get("ambushing_hits_lucky", 0.0) or 0.0) > 0.0)
        / float(len(_act_weaps))
        if _act_weaps
        else 0.0
    )
    _has_ext_electrocute = bool(
        any(it.name in ("Kitoko's Current", "Beyond Reach", "Zalatl's Ire") for it in active_items)
        or _s("electrocute_chance_pct") > 0.0
        or any(
            eq_el.enabled
            and weapon_set in eq_el.weapon_sets
            and any("electrocute" in sn_el.lower() or "eonyr" in sn_el.lower() for sn_el in eq_el.supports)
            for eq_el in state.skills
        )
    )
    _parried_extra_s = gs.get("parried_debuff_extra_s", 0.0) + ts.get("parried_debuff_extra_s", 0.0)
    if NODE_MASTERY_DETERMINATION in active:
        _parried_extra_s = max(_parried_extra_s, 1.0)
    _vamp_cd_s = gs.get("vampiric_strikes_cd_s", 0.0) or ts.get("vampiric_strikes_cd_s", 0.0)
    if NODE_MASTERY_DETERMINATION in active and _vamp_cd_s <= 0.0:
        _vamp_cd_s = 6.0
    _ruin_extra_emp = 1 if (NODE_MASTERY_RUIN in active) else 0
    # Priority-1 `Greentusk.txt`: Hits do not remove Parried Debuff only while in Main Hand.
    _gt_keeps_parried = any(
        sl in ("Weapon1", "Weapon2", "Weapon3") and it.name == "Greentusk"
        for sl, it in state.items.items()
        if id(it) in _act_item_ids
    )
    _arm_to_ele = ts.get("armour_to_ele", 0.0) + gs.get("armour_to_ele", 0.0)
    _life_recoup_pct = ts.get("recoup_life_pct", 0.0) + gs.get("recoup_life_pct", 0.0)
    _phys_dr_pct = min(0.90, max(0.0, (ts.get("phys_dr_pct", 0.0) + gs.get("phys_dr_pct", 0.0)) / 100.0))
    _mf_it = state.items.get("ManaFlask1")
    _lf_it = state.items.get("LifeFlask1")
    _mf_g_r = _mf_it.computed_global if _mf_it is not None else {}
    _lf_g_r = _lf_it.computed_global if _lf_it is not None else {}
    _mf_rec_inc_pct = (
        float(crw.inc_mana_flask_recovery_pct)
        + ts.get("flask_mana_rec_inc", 0.0)
        + gs.get("flask_mana_rec_inc", 0.0)
        - _mf_g_r.get("flask_mana_rec_inc", 0.0)
        - _lf_g_r.get("flask_mana_rec_inc", 0.0)
        + ts.get("flask_mana_recovery", 0.0)
        + gs.get("flask_mana_recovery", 0.0)
        - _mf_g_r.get("flask_mana_recovery", 0.0)
        - _lf_g_r.get("flask_mana_recovery", 0.0)
    )
    _mf_removes_life_pct = 0.0
    if (
        _mf_it is not None
        and _mf_it.name != "Lavianga's Spirits"
        and _mf_it.base_name in _MANA_FLASK_BASES
        and _mf_g_r.get("laviangas_spirits", 0.0) <= 0.0
        and _mf_g_r.get("no_mana_recovery", 0.0) <= 0.0
    ):
        _mf_removes_life_pct = max(0.0, float(_mf_g_r.get("flask_removes_mana_as_life_pct", 0.0) or 0.0))
    _mf_guard_pct = max(
        ts.get("mana_flask_guard_pct", 0.0) + gs.get("mana_flask_guard_pct", 0.0),
        100.0 if NODE_KARUI_ARTEFACTS in active else 0.0,
    )
    _mf_guard_amt = 0.0
    if (
        _mf_guard_pct > 0.0
        and not bm
        and _mf_it is not None
        and _mf_it.name != "Lavianga's Spirits"
        and _mf_it.base_name in _MANA_FLASK_BASES
    ):
        _mg_g = _mf_g_r
        if _mg_g.get("laviangas_spirits", 0.0) <= 0.0 and _mg_g.get("no_mana_recovery", 0.0) <= 0.0:
            _g_base_amt = _MANA_FLASK_BASES[_mf_it.base_name][0]
            _g_qual_m = 1.0 + max(0.0, float(_mf_it.quality)) / 100.0
            _g_loc_m = max(
                0.1,
                1.0
                + (
                    _mg_g.get("flask_inc_amount_pct", 0.0)
                    + _mg_g.get("flask_mana_rec_inc", 0.0)
                    + _mg_g.get("flask_mana_recovery", 0.0)
                    - _mg_g.get("flask_reduced_amount_pct", 0.0)
                )
                / 100.0,
            )
            _g_glob_m = max(0.1, 1.0 + _mf_rec_inc_pct / 100.0)
            _mf_guard_amt = _g_base_amt * _g_qual_m * _g_loc_m * _g_glob_m * mana_rec_mult * (_mf_guard_pct / 100.0)
    _meta_dmg_map: dict[str, float] = {}
    _meta_cost_map: dict[str, float] = {}
    _meta_trigger_names = (
        "Cast on Critical",
        "Cast on Elemental Ailment",
        "Reaper's Invocation",
        "Ancestral Cry",
    )
    for eq_tr in state.skills:
        if not eq_tr.enabled or weapon_set not in eq_tr.weapon_sets:
            continue
        if not (cat.load_skill_spec(eq_tr.name).is_meta or eq_tr.name in _meta_trigger_names):
            continue
        _m_d = 1.0
        _m_c = 1.0
        for sn_tr in eq_tr.supports:
            se_tr = cat.get_support_effect(sn_tr)
            mp_tr = se_tr.mechanic_params or {}
            if "trigger_dmg_mult_lo" in mp_tr and "trigger_dmg_mult_hi" in mp_tr:
                _m_d *= 0.5 * (float(mp_tr["trigger_dmg_mult_lo"]) + float(mp_tr["trigger_dmg_mult_hi"]))
                _m_c *= max(
                    0.0,
                    1.0
                    - 0.5
                    * (
                        float(mp_tr.get("cost_recover_lo", 0.0) or 0.0)
                        + float(mp_tr.get("cost_recover_hi", 0.0) or 0.0)
                    ),
                )
            elif se_tr.lineage_mechanic == "ixchels_torment":
                _m_d *= 0.5 * (float(mp_tr.get("dmg_mult_lo", 0.60)) + float(mp_tr.get("dmg_mult_hi", 1.60)))
                _m_c *= max(
                    0.0,
                    1.0
                    - 0.5
                    * (
                        float(mp_tr.get("cost_recover_lo", 0.0) or 0.0)
                        + float(mp_tr.get("cost_recover_hi", 0.0) or 0.0)
                    ),
                )
        if eq_tr.name not in _meta_dmg_map:
            _meta_dmg_map[eq_tr.name] = _m_d
            _meta_cost_map[eq_tr.name] = _m_c
    _first_meta_d = next(iter(_meta_dmg_map.values()), 1.0)
    _first_meta_c = next(iter(_meta_cost_map.values()), 1.0)
    _has_active_warcry = any(
        eq_w.enabled and weapon_set in eq_w.weapon_sets and cat.load_skill_spec(eq_w.name).is_warcry
        for eq_w in state.skills
    )
    _rage_spent_10s_est = 0.0
    for eq_r in state.skills:
        if not eq_r.enabled or weapon_set not in eq_r.weapon_sets:
            continue
        for sn_r in eq_r.supports:
            se_r = cat.get_support_effect(sn_r)
            if se_r.rageforged_rage_cost > 0.0:
                _rage_spent_10s_est += se_r.rageforged_rage_cost * (1.0 - se_r.rageforged_free_chance) * 10.0
    _has_active_rage_spender = _rage_spent_10s_est >= 20.0
    _hit_pm_ws = up.compute_hit_primitive_mods(equipped_prims, context="boss") if equipped_prims else None
    _self_phys_pct_mc = float(_hit_pm_ws.get("self_phys_pct_mana_cost", 0.0) or 0.0) if _hit_pm_ws else 0.0
    _cannot_use_proj_atk = bool(_hit_pm_ws and _hit_pm_ws.get("cannot_use_proj_attacks"))
    _no_warcries_flag = bool(_hit_pm_ws and _hit_pm_ws.get("no_warcries"))
    return ResolvedWeaponSetStats(
        *p1,
        *p2,
        *p3,
        *p4a,
        *p4b,
        *p4c,
        *p5,
        *p6,
        *p7,
        *p8a,
        *p8b,
        4.0 * (1.0 + rem_pickup_inc),
        active,
        crit_ignores_ele_res=crit_ign,
        inevitable_attack_crits=inev_crits,
        blood_price_pct=gs.get("blood_price_pct", 0.0),
        boss_life_reserved_pct=gs.get("boss_life_reserved_pct", 0.0),
        added_phys_pct_of_life_cost=ts.get("added_phys_pct_of_life_cost", 0.0)
        + gs.get("added_phys_pct_of_life_cost", 0.0),
        life_regen_pct_s=life_regen_pct_s,
        life_regen_flat_s=life_regen_flat,
        life_regen_rate_mult=life_regen_rate_mult,
        life_recovery_rate_mult=life_rec_mult,
        mana_recovery_rate_mult=mana_rec_mult,
        inc_mana_leeched_pct=_s("inc_mana_leeched"),
        inc_life_leeched_pct=_s("inc_life_leeched"),
        max_darkness=30 + int(_s("max_darkness")),
        shade_limit_bonus=int(_s("shade_limit")),
        flesh_crucible_less_damage=fc_dmg_m,
        lead_the_crusade_mode=lead_crusade_mode,
        defensive_styles_mode=def_styles_mode,
        lucid_flame_color=lucid_color,
        mana_flask_rate_boss_s=mf_boss,
        mana_flask_rate_clear_s=mf_clear,
        life_flask_rate_boss_s=lf_boss,
        life_flask_rate_clear_s=lf_clear,
        ambush_lucky_frac=_ambush_lucky_frac,
        item_rarity_pct=uniq_meta["item_rarity_pct"],
        has_atziris_acuity=uniq_meta["has_atziris_acuity"],
        has_ryslathas_coil=uniq_meta["has_ryslathas_coil"],
        has_doryanis_prototype=uniq_meta["has_doryanis_prototype"],
        has_defiance_of_destiny=uniq_meta["has_defiance_of_destiny"],
        has_yoke_of_suffering=uniq_meta["has_yoke_of_suffering"],
        has_xophs_blood=uniq_meta["has_xophs_blood"],
        has_aegis_aurora=uniq_meta["has_aegis_aurora"],
        has_sacred_flame=uniq_meta["has_sacred_flame"],
        has_brass_dome=uniq_meta["has_brass_dome"],
        has_maligaros_virtuosity=uniq_meta["has_maligaros_virtuosity"],
        has_howa=uniq_meta["has_howa"],
        temporalis_flat_cdr_s=uniq_meta["temporalis_flat_cdr_s"],
        self_life_degen_pct_s=uniq_meta["self_life_degen_pct_s"] + prim_life_drain_pct_s,
        corrupted_mana_to_life_pct=uniq_meta["corrupted_mana_to_life_pct"],
        has_flask_equipped=("LifeFlask1" in state.items or "ManaFlask1" in state.items),
        has_life_flask_equipped=("LifeFlask1" in state.items),
        has_mana_flask_equipped=("ManaFlask1" in state.items),
        has_shield=_has_shield,
        cannot_evade=prim_cannot_evade,
        cannot_block=prim_cannot_block,
        no_life_regen=prim_no_life_regen,
        no_mana_regen=prim_no_mana_regen,
        max_endurance_charges=_max_end,
        has_endurance_charge_gen=_has_end_gen,
        has_external_ignite_source=_has_ext_ignite,
        has_external_pin_source=_has_ext_pin,
        has_active_attack_skill=_has_active_atk,
        n_distinct_cd_skills=_n_distinct_cd,
        poison_stacks=_poison_stacks,
        life_recovery_rate_red_pct=life_rec_red_pct,
        proj_speed_inc_pct=_proj_spd_inc,
        life_reserved_pct=life_reserved_pct,
        has_abyssus=uniq_meta["has_abyssus"],
        has_atziris_disdain=uniq_meta["has_atziris_disdain"],
        has_her_declaration=has_her_declaration,
        has_oisins_oath=has_oisins_oath,
        yoke_inc_dmg_per_ailment_pct=uniq_meta["yoke_inc_dmg_per_ailment_pct"],
        reduced_ele_ailment_dur_pct=uniq_meta["reduced_ele_ailment_dur_pct"],
        non_fire_taken_as_fire_pct=uniq_meta["non_fire_taken_as_fire_pct"],
        abyssus_phys_min_per_rage=uniq_meta["abyssus_phys_min_per_rage"],
        abyssus_phys_max_per_rage=uniq_meta["abyssus_phys_max_per_rage"],
        abyssus_inc_phys_taken_per_rage=uniq_meta["abyssus_inc_phys_taken_per_rage"],
        abyssus_life_on_kill_per_rage=uniq_meta["abyssus_life_on_kill_per_rage"],
        ryslatha_less_min_phys_pct=uniq_meta["ryslatha_less_min_phys_pct"],
        ryslatha_more_max_phys_pct=uniq_meta["ryslatha_more_max_phys_pct"],
        es_recharge_rate_inc=_s("es_recharge_rate_inc"),
        inc_es_recovery_rate=_s("inc_es_recovery_rate"),
        life_leech_speed_pct=_s("life_leech_speed_pct"),
        life_regen_to_es=life_regen_to_es,
        unreserved_max_life=unreserved_max_life,
        equipped_prims=equipped_prims,
        granted_keystones=granted_ks,
        can_use_bonded=can_use_bonded,
        max_frenzy_charges=_max_frenzy,
        has_external_electrocute_source=_has_ext_electrocute,
        move_speed_per_frenzy=_ms_per_fc,
        parried_debuff_extra_s=_parried_extra_s,
        vampiric_strikes_cd_s=_vamp_cd_s,
        ruin_extra_empowered=_ruin_extra_emp,
        greentusk_keeps_parried=_gt_keeps_parried,
        armour_to_ele_pct=_arm_to_ele,
        life_recoup_pct=_life_recoup_pct,
        phys_dr_pct=_phys_dr_pct,
        mana_regen_inc_pct=tot_mreg_pct,
        mana_flask_recovery_inc_pct=_mf_rec_inc_pct,
        mana_leech_speed_pct=_s("mana_leech_speed_pct"),
        mana_flask_guard_amt=_mf_guard_amt,
        mana_flask_removes_life_pct=_mf_removes_life_pct,
        surrounded_min_enemies=surrounded_min_enemies,
        surrounded_boss_active=surrounded_boss_active,
        acc_inc_pct=acc_inc_pct,
        corrupted_item_count=_corrupted_item_count,
        socketed_rune_count=_socketed_rune_count,
        socketed_idol_count=_socketed_idol_count,
        extra_rune_sockets=_extra_rune_sockets,
        extra_curse_limit=_extra_curse_limit,
        spirit_per_idol_bonus=_spirit_per_idol_bonus,
        onslaught_charm_active=_onslaught_charm_active,
        added_phys_pct_max_life=float(gs.get("added_phys_pct_max_life", 0.0) or 0.0),
        lucky_block=_lucky_block,
        block_dmg_taken_pct=_block_dmg_taken_pct,
        fire_extra_per_block_pct=float(gs.get("fire_extra_per_block_pct", 0.0) or 0.0),
        cold_pen_vs_frozen=float(gs.get("cold_pen_vs_frozen", 0.0) or 0.0),
        bleed_faster_pct=float(_s("bleed_faster_pct")),
        inc_as_while_leeching=float(_s("inc_as_while_leeching")),
        phys_to_chaos_pct=float(gs.get("phys_to_chaos_pct", 0.0) or 0.0),
        inc_dmg_vs_immobilised=float(_s("inc_dmg_vs_immobilised")),
        immobilise_threshold_pct=float(gs["immobilise_threshold_pct"])
        if gs.get("immobilise_threshold_pct", 0.0) > 0.0
        else None,
        mana_regen_rate_mult=mana_regen_rate_mult,
        mana_regen_overflow=has_sac_mind,
        mana_regen_overflow_cap=(2.0 * max_mana if has_sac_mind else max_mana),
        has_sacrifice_of_blood=has_sac_blood,
        life_cost_mult=(1.20 if has_sac_blood else 1.0),
        has_sacrifice_of_flesh=has_sac_flesh,
        hit_life_loss_prevented_frac=(0.20 if has_sac_flesh else 0.0),
        hit_life_loss_deferred_mult=(1.50 if has_sac_flesh else 0.0),
        hit_life_loss_deferred_dur_s=4.0,
        has_sacrifice_of_loyalty=has_sac_loyalty,
        undead_minion_life_mult=(0.75 if has_sac_loyalty else 1.0),
        undead_minion_power=max(0.0, _s("undead_minion_power")),
        sacrifice_of_loyalty_more_dmg_mult=(
            1.0 + (int(max(0.0, _s("undead_minion_power"))) // 2) / 100.0 if has_sac_loyalty else 1.0
        ),
        has_sacrifice_of_sight=has_sac_sight,
        sacrifice_of_sight_proj_hit_mult=(0.75 if has_sac_sight else 1.0),
        sacrifice_of_sight_fork_chance=(0.25 if has_sac_sight else 0.0),
        sacrifice_of_sight_chain_chance=(0.25 if has_sac_sight else 0.0),
        sacrifice_of_sight_terrain_chain_chance=(0.25 if has_sac_sight else 0.0),
        runic_ward_max=_runic_ward_max,
        runic_ward_regen_s=_runic_ward_regen_s,
        guard_amount=_guard_amount,
        es_recharge_delay_s=_es_recharge_delay_s,
        spell_total_cast_time_add_s=_spell_cast_time_add_s,
        lose_life_pct_on_kill=_lose_life_on_kill_pct,
        lose_mana_pct_on_kill=_lose_mana_on_kill_pct,
        self_bleed_on_hit_chance=_self_bleed_on_hit_chance,
        no_int_mana_bonus=_no_int_mana_bonus,
        non_regen_mana_lock=_non_regen_mana_lock,
        no_life_flask_use=_no_life_flask_use,
        max_phys_dr_cap=_max_phys_dr_cap,
        mana_loss_pct_on_block=_mana_loss_on_block_pct,
        less_rage_effect_pct=_less_rage_eff_pct,
        has_indigon=_has_indigon,
        has_cradle_of_blood=_has_cradle_of_blood,
        has_olroths_resolve=_has_olroths_resolve,
        has_keeper_of_the_arc=_has_keeper_of_the_arc,
        has_dustbloom=_has_dustbloom,
        has_daressos_defiance=_has_daressos_defiance,
        has_redblade_banner=_has_redblade_banner,
        has_goldshaper=_has_goldshaper,
        has_benevolence=_has_benevolence,
        has_oros_sacrifice=_has_oros_sacrifice,
        has_amor_mandragora=_has_amor_mandragora,
        has_myris_uxor=_has_myris_uxor,
        has_corona_of_the_red_sun=_has_corona_of_the_red_sun,
        has_reins_of_the_lord=_has_reins_of_the_lord,
        has_stone_of_lazhwar=_has_stone_of_lazhwar,
        has_rathpith_globe=_has_rathpith_globe,
        aegis_es_regen_on_block_s=_aegis_es_regen_on_block_s,
        bloodwell_extra_phys_pct=_bloodwell_extra_phys_pct,
        dmg_taken_red_pct=_dmg_taken_red_pct,
        ar_to_deflect_pct=_ar_to_deflect_pct,
        parry_crit_weakness_stacks=_parry_cw_stacks,
        parried_mode_spell=_parried_mode_spell,
        parried_mag_inc_pct=_parried_mag_inc_pct,
        parried_dur_inc_pct=_parried_dur_inc_pct,
        magic_barrier_deflect_prevent_pct=_magic_barrier_defl_prev,
        has_active_warcry=_has_active_warcry,
        has_active_rage_spender=_has_active_rage_spender,
        rage_spent_per_10s_est=_rage_spent_10s_est,
        flat_deflection_rating=_flat_deflection_rating,
        recoup_speed_inc=_s("recoup_speed_inc"),
        hit_bypass_es_below_half_pct=_hit_bypass_es_below_half,
        self_phys_pct_mana_cost=_self_phys_pct_mc,
        fire_dmg_on_ignite=_fireflower_dmg,
        chaos_dmg_pct_current_mana_on_flask_end=_mm_chaos_mana_pct,
        overencumbrance_on_dodge_roll=_overenc_dodge,
        lose_life_flat_on_kill=_lose_life_flat_on_kill,
        has_the_burden_of_shadows=("The Burden of Shadows" in item_names),
        has_cannot_use_proj_attacks=_cannot_use_proj_atk,
        has_no_warcries=_no_warcries_flag,
        disabled_slots=tuple(_disabled_slots),
        warnings=tuple(dict.fromkeys(ws_warnings)),
        max_ward=max(0.0, float(gs.get("ward", 0.0) or 0.0) + float(ts.get("ward", 0.0) or 0.0)),
        enabled_proj_attack_skills=frozenset(
            eq_pa.name
            for eq_pa in state.skills
            if eq_pa.enabled
            and weapon_set in eq_pa.weapon_sets
            and (sp_pa := cat.load_skill_spec(eq_pa.name)).is_attack
            and sp_pa.is_projectile
            and not sp_pa.base_deals_no_damage
        ),
        enabled_melee_attack_skills=frozenset(
            eq_ma.name
            for eq_ma in state.skills
            if eq_ma.enabled
            and weapon_set in eq_ma.weapon_sets
            and (sp_ma := cat.load_skill_spec(eq_ma.name)).is_attack
            and sp_ma.is_melee
            and not sp_ma.base_deals_no_damage
        ),
        enabled_command_skills=len(
            {
                eq_cm.name
                for eq_cm in state.skills
                if eq_cm.enabled and weapon_set in eq_cm.weapon_sets and cat.load_skill_spec(eq_cm.name).is_command
            }
        ),
        trigger_child_dmg_mult=_first_meta_d,
        trigger_child_cost_mult=_first_meta_c,
        trigger_meta_dmg_mults=_meta_dmg_map,
        trigger_meta_cost_mults=_meta_cost_map,
        shock_mag_inc_pct=float(_s("shock_mag_inc")),
        poison_chance_pct=float(_poison_ch),
        poison_mag_inc_pct=float(ts.get("poison_mag_inc", 0.0) + gs.get("poison_mag_inc", 0.0)),
        cannot_be_stunned=bool(ts.get("cannot_be_stunned", 0.0) > 0.0 or gs.get("cannot_be_stunned", 0.0) > 0.0),
    )


# ===========================================================================
# 3. Single Tag-Scoped Hit Evaluator (Data-Driven `SkillSpec` + Exact Pipeline)
# ===========================================================================


@functools.lru_cache(maxsize=512)
def _cached_skill_gem_tags(skill_name: str) -> frozenset[str]:
    try:
        meta = gm.get_gem_meta(skill_name)
    except KeyError:
        return frozenset()
    return frozenset(str(t).strip().lower() for t in (getattr(meta, "tags", ()) or ()) if str(t).strip())


def _effective_gem_lv(eq: EquippedSkill, sp: cat.SkillSpec, stats: ResolvedWeaponSetStats) -> int:
    sup_bonus = 0
    other_cnt = max(0, len(eq.supports) - 1)
    for sn in eq.supports:
        se = cat.get_support_effect(sn)
        sup_bonus += se.gem_lv_bonus
        cond_lv = se.extra_fields.get("conditional_gem_lv_bonus")
        cond_other = se.extra_fields.get("conditional_exact_other_supports")
        if cond_lv is not None and cond_other is not None and other_cnt == int(cond_other):
            sup_bonus += int(cond_lv)
    is_corrupted_gem = bool(getattr(eq, "corrupted", False))
    gs, ts = stats.gear_stats, stats.tree_stats

    def _sg(k: str) -> int:
        return int(gs.get(k, 0.0) + ts.get(k, 0.0))

    gtags = _cached_skill_gem_tags(eq.name)
    return min(
        40,
        max(
            sp.min_level,
            eq.gem_lv
            + _sg("all_gem_lv")
            + (_sg("attack_gem_lv") if sp.is_attack else 0)
            + (_sg("melee_gem_lv") if sp.is_melee else 0)
            + (_sg("strike_gem_lv") if sp.is_strike else 0)
            + (_sg("spell_gem_lv") if not sp.is_attack else 0)
            + (_sg("curse_gem_lv") if sp.is_curse else 0)
            + (_sg("herald_gem_lv") if sp.is_herald else 0)
            + (_sg("mark_gem_lv") if sp.is_mark else 0)
            + (_sg("projectile_gem_lv") if sp.is_projectile else 0)
            + (_sg("slam_gem_lv") if sp.is_slam else 0)
            + (_sg("warcry_gem_lv") if sp.is_warcry else 0)
            + (_sg("fire_gem_lv") if "fire" in gtags else 0)
            + (_sg("cold_gem_lv") if "cold" in gtags else 0)
            + (_sg("lightning_gem_lv") if "lightning" in gtags else 0)
            + (_sg("physical_gem_lv") if "physical" in gtags else 0)
            + (_sg("chaos_gem_lv") if "chaos" in gtags else 0)
            + (_sg("aura_gem_lv") if "aura" in gtags else 0)
            + (_sg("corrupted_gem_lv") if is_corrupted_gem else 0)
            + int(ts.get(f"prism_lv:{eq.name}", 0.0))
            + sup_bonus,
        ),
    )


@dataclass(frozen=True)
class _SkillHitTemplate:
    """Precomputed skill+WS+support invariants factored out of ``evaluate_skill_hit`` for fast timeline evaluation."""

    sp: cat.SkillSpec
    sup_effects: tuple[cat.SupportEffect, ...]
    ad_scale: float
    row_mana: float
    b_min: tuple[float, float, float, float, float]
    b_max: tuple[float, float, float, float, float]
    gain_all: tuple[float, float, float, float, float]
    gain_from_type: Mapping[str, Mapping[str, float]]
    embitter: bool
    converts_to_life: bool
    base_global_more: float
    base_more_as: float
    base_inc_as_sup: float
    base_cost_mult: float
    base_more_cost: float
    base_cost_eff_denom: float
    eb_mult: float
    atalui_rate: float
    atalui_cap: float
    karui_pct: float
    base_g_inc: float
    base_inc_by_type: tuple[float, float, float, float, float]
    base_more_by_type: tuple[float, float, float, float, float]
    max_more_by_type: Mapping[str, float]
    global_conv: Mapping[str, Mapping[str, float]] | None
    skill_conv: Mapping[str, Mapping[str, float]] | None
    base_inc_spd: float
    sup_more_crit: float
    sup_crit_dmg_inc: float
    base_crit_raw: float
    base_crit_dmg_bonus: float
    inev: bool
    pen_e: float
    pen_cold: float
    pen_fire: float
    pen_light: float
    has_open_wound: bool
    has_invert_emp: bool
    has_rbm_as: float
    cond_more_flags: tuple[tuple[int, float], ...]  # (cond_idx, mult)
    burgeon_per_s: float
    burgeon_cap: float
    exec_self_ll_more: float
    # Precomputed v15 fast-path invariants (lossless parity with mech.resolve_damage_pipeline)
    conv_rows: tuple[tuple[float, float, float, float, float], ...]
    retained_tuple: tuple[float, float, float, float, float]
    gain_from_type_mat: tuple[tuple[float, float, float, float, float], ...]  # [dst_idx][src_idx] in mech.DAMAGE_TYPES
    has_gft: bool
    max_m_phys: float
    has_medved: bool
    has_atziri_imp: bool
    has_uruk: bool
    has_bhatair: bool
    has_proto17: bool
    has_garukhan: bool
    war_banner_atk_more: float
    inc_as_surrounded: float
    crit_chance_inc_sum: float
    inc_empowered_sum: float
    inc_atk_moving: float
    inc_dmg_maimed: float
    inc_atk_surrounded_sum: float
    inc_atk_full_life: float
    inc_atk_low_life: float
    inc_dmg_recent_crit_8s_sum: float
    inc_phys_per_10_rage: float
    fire_dmg_pct_per_rage: float
    presence_enemy_fire_res: float
    wither_mag_inc: float
    wither_chaos_hit_taken: float
    cannot_reroll_crit: float
    # v16b: precomputed flags for newly modeled bespoke Lineage supports + non-legacy unique primitives
    has_arakaali_lust: bool = False
    has_arbiters_ignition: bool = False
    has_atziris_allure: bool = False
    has_darktongues_reproach: bool = False
    has_eshs_prowess: bool = False
    has_innocences_ambition: bool = False
    has_khatals_rejuvenation: bool = False
    has_ngamahus_fire: bool = False
    has_paquates_pact: bool = False
    has_seviras_devotion: bool = False
    has_seviras_malice: bool = False
    has_styrns_ferocity: bool = False
    has_styrns_mountain: bool = False
    has_uhtreds_constellation: bool = False
    has_uhtreds_rite: bool = False
    has_vruuns_inevitability: bool = False
    has_zarokhs_refrain: bool = False
    has_zarokhs_revolt: bool = False
    has_ailiths_chimes: bool = False
    eff_gem_lv: int = 20
    prim_hit_mods: Mapping[str, Any] | None = None
    cannot_ignite: bool = False
    cannot_pin: bool = False
    enemy_res_delta: tuple[tuple[str, float], ...] = ()
    ignore_enemy_res: frozenset[str] = frozenset()
    enemy_res_lowest: bool = False
    pen_floor: float = 0.0
    enemy_dmg_taken_inc_pct: float = 0.0
    set_base_weapon_crit: float | None = None
    poison_faster_per_rage: float = 0.0
    cast_speed_to_proj_speed_pct: float = 0.0
    sevira_blood_nova_min: float = 0.0
    sevira_blood_nova_max: float = 0.0
    # v20e support/mastery flags
    has_empowered_source: bool = False
    no_ele_dmg: bool = False
    no_chaos_dmg: bool = False
    more_freeze_buildup: float = 1.0
    phys_life_leech_pct: float = 0.0
    self_cb_life_pct_on_hit: float = 0.0
    shade_explosion_on_death: bool = False
    # v20h: per-resource cost scaling, hybrid life conversion, and skill-local Oisin's Oath
    base_mana_cost_eff_denom: float = 1.0
    base_life_cost_eff_denom: float = 1.0
    base_mana_cost_inc_mult: float = 1.0
    base_life_cost_inc_mult: float = 1.0
    hybrid_life_cost_frac: float = 0.0
    has_oisins_oath: bool = False
    # v20i: Surrounded support & accuracy traits (`Defy I/II`, `Frantic Fighter 59208`).
    lucky_hits_while_surrounded: bool = False
    usable_without_mana_while_surrounded: bool = False
    acc_while_surrounded: float = 0.0
    # Wave 21: unique primitives, dropped augments, & 28 regular support traits
    cold_pen_vs_frozen: float = 0.0
    bleed_faster_pct: float = 0.0
    inc_dmg_vs_immobilised: float = 0.0
    immobilise_threshold_pct: float | None = None
    cursed_enemies_inc_dmg_taken: float = 0.0
    more_vs_bleeding: float = 0.0
    more_bleed_magnitude: float = 0.0
    consume_frenzy_more_speed: float = 0.0
    cannot_generate_frenzy: bool = False
    cannot_inflict_bleeding: bool = False
    cannot_inflict_ele_ailments: bool = False
    combo_builder_more_per_combo: float = 0.0
    combo_builder_max_stacks: int = 10
    rising_tempest_more_per_type: float = 0.0
    aftershock_chance: float = 0.0
    ancestral_boost_cd_s: float = 0.0
    ancestral_boost_more_dmg: float = 0.0
    # PoE2 1.0.1 complete support catalog wiring
    cannot_crit: bool = False
    cannot_shock: bool = False
    cannot_poison: bool = False
    more_hit_dmg: float = 1.0
    more_dot_dmg: float = 1.0
    more_ignite_mag: float = 1.0
    more_poison_mag: float = 1.0
    more_ailment_mag: float = 1.0
    more_shock_mag: float = 1.0
    inc_shock_mag: float = 0.0
    poison_chance_pct: float = 0.0
    echo_hit_mult: float = 1.0
    armour_break_applies_to_cold: bool = False
    armour_break_applies_to_lightning: bool = False
    break_armour_pct_on_freeze_or_electrocute: float = 0.0
    chaos_armour_break_pct: float = 0.0
    more_armour_break: float = 1.0
    cannot_break_armour: bool = False
    exploit_weakness_more_dmg: float = 0.0
    can_only_damage_low_life: bool = False
    sacrifice_life_pct_on_use: float = 0.0
    extra_es_cost_pct_of_mana: float = 0.0
    ward_cost_flat: float = 0.0
    ward_cost_pct_of_cost: float = 0.0
    ward_cost_max_pct: float = 0.0
    added_phys_pct_ward_cost: float = 0.0
    added_cold_pct_ward_cost: float = 0.0
    scouring_flame_ignite_mag: float = 1.0
    phys_mana_leech_pct: float = 0.0
    has_sins_lament: bool = False
    has_solerais_spite: bool = False
    has_eonyrs_thunder: bool = False
    has_lundaras_gale: bool = False
    lundara_avg_phys: float = 0.0
    lundara_interval_s: float = 2.5
    cadence_lockout_s: float = 0.0
    cadence_max_stacks: int = 6
    unusable_until_moved_m: float = 0.0
    more_attack_per_ele_ailment: float = 0.0
    stoicism_more_per_s: float = 0.0
    stoicism_more_cap: float = 0.0
    dauntless_req_s: float = 0.0
    dauntless_per_250ms: float = 0.0
    dauntless_cap: float = 0.0
    clash_more_vs_higher: float = 0.0
    clash_more_vs_lower: float = 0.0
    retaliate_more_atk_dmg: float = 0.0
    more_spell_dmg_above_90pct_mana: float = 0.0
    overpowering_fury_extra_phys: float = 0.0
    bleed_duration_inc: float = 0.0
    more_accuracy: float = 0.0
    extra_projectiles: int = 0
    extra_chains: int = 0
    projectiles_fork: bool = False
    unleash_max_seals: int = 0
    unleash_seal_interval_cast_mult: float = 2.0
    unleash_repeat_dmg_mult: float = 0.5
    unleash_repeats_per_seal: int = 1
    pursuit_more_melee: float = 0.0
    pursuit_window_s: float = 0.0
    retreat_more_proj: float = 0.0
    retreat_window_s: float = 0.0


_DT_ORDER: tuple[str, ...] = ("physical", "cold", "fire", "lightning", "chaos")


def _build_skill_hit_template(
    stats: ResolvedWeaponSetStats,
    eq: EquippedSkill,
    *,
    context: CombatContext = "boss",
    ad_pct_override: float | None = None,
    skill_conv_override: Mapping[str, Mapping[str, float]] | None = None,
) -> _SkillHitTemplate:
    sp = cat.load_skill_spec(eq.name)
    ld, ts, gs = stats.loadout, stats.tree_stats, stats.gear_stats
    t, g = ts.get, gs.get

    def _s(k: str) -> float:
        return t(k, 0.0) + g(k, 0.0)

    row = sp.row_at(_effective_gem_lv(eq, sp, stats))
    eff_lv = _effective_gem_lv(eq, sp, stats)
    ad_scale = max(0.01, (ad_pct_override if ad_pct_override is not None else row.ad_pct) / 100.0)
    sup_effects = tuple(cat.get_support_effect(sn) for sn in eq.supports)

    # Non-legacy unique primitive hit mods (zero overhead when stats.equipped_prims == ()).
    prim_hit_mods: dict[str, Any] | None = None
    if stats.equipped_prims:
        _sk_tags: set[str] = set()
        if sp.is_attack:
            _sk_tags.add("attack")
        if sp.is_spell:
            _sk_tags.add("spell")
        if sp.is_melee:
            _sk_tags.add("melee")
        if sp.is_area:
            _sk_tags.add("area")
        if sp.is_projectile:
            _sk_tags.add("projectile")
        if "shield" in _cached_skill_gem_tags(eq.name) or "shield" in eq.name.lower():
            _sk_tags.add("shield")
        if eq.name.lower() == "parry":
            _sk_tags.add("parry")
        prim_hit_mods = up.compute_hit_primitive_mods(
            stats.equipped_prims, context=context, skill_tags=frozenset(_sk_tags)
        )

    b_min_l: list[float] = []
    b_max_l: list[float] = []
    for w_lo, w_hi, gp, tk in (
        (ld.weapon_phys_min, ld.weapon_phys_max, ld.glob_phys, "phys"),
        (ld.weapon_cold_min, ld.weapon_cold_max, ld.glob_cold, "cold"),
        (ld.weapon_fire_min, ld.weapon_fire_max, ld.glob_fire, "fire"),
        (ld.weapon_light_min, ld.weapon_light_max, ld.glob_light, "light"),
        (ld.weapon_chaos_min, ld.weapon_chaos_max, ld.glob_chaos, "chaos"),
    ):
        fa_lo = t(f"flat_atk_{tk}_min", 0.0) if sp.is_attack else 0.0
        fa_hi = t(f"flat_atk_{tk}_max", 0.0) if sp.is_attack else 0.0
        if stats.has_howa and sp.is_attack and tk == "light" and stats.intelligence >= 20:
            stacks = float(stats.intelligence // 20)
            fa_lo += 1.0 * stacks
            fa_hi += 10.0 * stacks
        lo = (w_lo + gp[0] + fa_lo) * ad_scale
        hi = (w_hi + gp[1] + fa_hi) * ad_scale
        if stats.has_ryslathas_coil and sp.is_attack and tk == "phys":
            lo *= max(0.0, 1.0 - stats.ryslatha_less_min_phys_pct / 100.0)
            hi *= 1.0 + stats.ryslatha_more_max_phys_pct / 100.0
        b_min_l.append(lo)
        b_max_l.append(max(lo, hi))

    g_phys = (t("extra_phys", 0.0) + g("extra_phys", 0.0)) / 100.0
    g_cold = (t("extra_cold_all", 0.0) + t("extra_cold", 0.0) + g("extra_cold", 0.0)) / 100.0
    g_fire = (t("extra_fire_all", 0.0) + t("extra_fire", 0.0) + g("extra_fire", 0.0)) / 100.0
    g_light = (t("extra_light_all", 0.0) + t("extra_light", 0.0) + g("extra_light", 0.0)) / 100.0
    extra_qual = sum(se.quality_bonus for se in sup_effects)
    g_chaos = (t("extra_chaos", 0.0) + g("extra_chaos", 0.0)) / 100.0 + sp.quality_extra_chaos_per_q * (
        eq.quality + extra_qual
    )

    ele_g = {
        d: t(f"gain_ele_as_{d}", 0.0) + g(f"extra_ele_{tk}", 0.0)
        for d, tk in (("fire", "fire"), ("cold", "cold"), ("lightning", "light"))
    }
    gain_from_type: dict[str, dict[str, float]] = {
        "physical": {
            k: (t(f"extra_phys_{tk}", 0.0) + g(f"extra_phys_{tk}", 0.0)) / 100.0
            for k, tk in (("cold", "cold"), ("fire", "fire"), ("lightning", "light"), ("chaos", "chaos"))
        },
        **{
            src: {
                **{d: (ele_g[d] + (0.0 if src == d else t(f"gain_{src}_as_{d}", 0.0))) / 100.0 for d in ele_g},
                **({"chaos": g("extra_ele_chaos", 0.0) / 100.0} if g("extra_ele_chaos", 0.0) > 0.0 else {}),
            }
            for src in ele_g
        },
    }
    if g("extra_ele_phys", 0.0) > 0.0:
        for src in ele_g:
            gain_from_type[src]["physical"] = g("extra_ele_phys", 0.0) / 100.0

    embitter = False
    converts_to_life = stats.blood_magic
    global_more = stats.flesh_crucible_less_damage
    if sp.is_attack and g("less_attack_dmg_pct", 0.0) > 0.0:
        global_more *= max(0.0, 1.0 - g("less_attack_dmg_pct", 0.0) / 100.0)
    if sp.is_spell and g("more_spell_dmg_pct", 0.0) != 0.0:
        global_more *= max(0.0, 1.0 + g("more_spell_dmg_pct", 0.0) / 100.0)
    if stats.bloodwell_extra_phys_pct > 0.0:
        g_phys += stats.bloodwell_extra_phys_pct / 100.0
    if sp.is_attack:
        g_phys += _s("attack_extra_phys") / 100.0
        g_fire += _s("attack_extra_fire") / 100.0
        g_cold += _s("attack_extra_cold") / 100.0
        g_light += _s("attack_extra_light") / 100.0
        g_chaos += _s("attack_extra_chaos") / 100.0
    if stats.has_cannot_use_proj_attacks and sp.is_attack and sp.is_projectile:
        global_more = 0.0
    if stats.has_no_warcries and sp.is_warcry:
        global_more = 0.0
    if stats.lead_the_crusade_mode == "boss" and context == "boss":
        global_more *= 1.15
    if ld.is_dual_wield and sp.dw_hits_per_swing > 1 and sp.dw_damage_mult != 1.0:
        global_more *= sp.dw_damage_mult
    more_as_sup = sp.more_as_mult * max(0.1, 1.0 - g("less_skill_speed_pct", 0.0) / 100.0)
    cost_mult = max(0.0, 1.0 + g("skill_cost_inc_pct", 0.0) / 100.0)
    more_cost = sup_more_crit = 1.0
    m_phys = (1.0 + g("more_spell_phys_dmg_pct", 0.0) / 100.0) if sp.is_spell else 1.0
    m_cold = (1.0 + g("more_spell_cold_dmg_pct", 0.0) / 100.0) if sp.is_spell else 1.0
    m_fire = (1.0 + g("more_spell_fire_dmg_pct", 0.0) / 100.0) if sp.is_spell else 1.0
    m_light = (1.0 + g("more_spell_light_dmg_pct", 0.0) / 100.0) if sp.is_spell else 1.0
    m_chaos = (1.0 + g("more_spell_chaos_dmg_pct", 0.0) / 100.0) if sp.is_spell else 1.0
    max_m_phys = 1.0
    inc_as_sup = sup_crit_dmg_inc = atalui_rate = atalui_cap = 0.0
    has_open_wound = has_invert_emp = False
    has_emp_src = no_ele_dmg = no_chaos_dmg = shade_exp_on_death = False
    lucky_hits_while_surrounded = usable_without_mana_while_surrounded = False
    more_freeze_buildup = 1.0
    sup_phys_life_leech_pct = self_cb_life_pct_on_hit = 0.0
    has_rbm_as = 0.0
    burg_per_s = burg_cap = 0.0
    exec_self_ll_more = 1.0
    cond_more_l: list[tuple[int, float]] = []
    # Wave 21: regular support trait accumulators
    sup_more_vs_bleeding = 0.0
    sup_more_bleed_mag = 0.0
    sup_consume_fc_more_spd = 0.0
    sup_cannot_gen_fc = False
    sup_cannot_inflict_bleed = False
    sup_cannot_inflict_ele_ail = False
    sup_combo_more_per = 0.0
    sup_combo_max_stacks = 10
    sup_rt_more_per_type = 0.0
    sup_aftershock_ch = 0.0
    sup_anc_cd = 0.0
    sup_anc_more = 0.0
    # PoE2 1.0.1 complete support catalog accumulators
    sup_cannot_crit = False
    sup_cannot_shock = False
    sup_cannot_ignite_flag = False
    sup_cannot_poison = False
    sup_more_hit_dmg = 1.0
    sup_more_dot_dmg = 1.0
    sup_more_ignite_mag = 1.0
    sup_more_poison_mag = 1.0
    sup_more_ailment_mag = 1.0
    sup_more_shock_mag = 1.0
    sup_inc_shock_mag = 0.0
    sup_poison_chance_pct = 0.0
    sup_echo_hit_mult = 1.0
    sup_inc_dmg = 0.0
    sup_inc_crit_chance_pct = 0.0
    sup_more_crit_dmg_bonus = 1.0
    sup_pen_ele_res = 0.0
    sup_phys_mana_leech_pct = 0.0
    sup_ab_cold = False
    sup_ab_light = False
    sup_ab_freeze_elec_pct = 0.0
    sup_chaos_ab_pct = 0.0
    sup_more_ab = 1.0
    sup_cannot_ab = False
    sup_exploit_weakness_more = 0.0
    sup_only_low_life = False
    sup_sacrifice_life_pct = 0.0
    sup_extra_es_cost_pct = 0.0
    sup_ward_cost_flat = 0.0
    sup_ward_cost_pct = 0.0
    sup_ward_cost_max_pct = 0.0
    sup_added_phys_ward = 0.0
    sup_added_cold_ward = 0.0
    sup_scouring_flame_ign = 1.0
    sup_cadence_lockout_s = 0.0
    sup_cadence_max_stacks = 6
    sup_unusable_moved_m = 0.0
    sup_more_atk_per_ele_ail = 0.0
    sup_mana_cost_eff_inc_pct = 0.0
    sup_stoicism_per_s = 0.0
    sup_stoicism_cap = 0.0
    sup_dauntless_req_s = 0.0
    sup_dauntless_per_250ms = 0.0
    sup_dauntless_cap = 0.0
    sup_clash_hi = 0.0
    sup_clash_lo = 0.0
    sup_retaliate_more = 0.0
    sup_zenith_more = 0.0
    sup_overpower_phys = 0.0
    sup_bleed_dur_inc = 0.0
    sup_more_acc = 0.0
    sup_extra_proj = 0
    sup_extra_chains = 0
    sup_fork = False
    sup_unleash_seals = 0
    sup_unleash_int_mult = 2.0
    sup_unleash_rep_dmg = 0.5
    sup_unleash_rep_per_seal = 1
    sup_pursuit_more_melee = 0.0
    sup_pursuit_window_s = 0.0
    sup_retreat_more_proj = 0.0
    sup_retreat_window_s = 0.0
    has_sins_lament = False
    has_solerais_spite = False
    has_eonyrs_thunder = False
    has_lundaras_gale = False
    lundara_avg_phys = 0.0
    lundara_interval_s = 2.5

    for se in sup_effects:
        cost_mult *= se.cost_mult
        more_cost *= se.more_cost
        more_as_sup *= (
            se.more_as
            * se.more_skill_speed
            * (se.more_attack_speed if sp.is_attack else 1.0)
            * (se.more_cast_speed if sp.is_spell else 1.0)
        )
        inc_as_sup += (
            (se.inc_as if sp.is_attack else 0.0)
            + (se.inc_cast_speed if sp.is_spell else 0.0)
            + (se.crescendo_non_final_inc_as * (2.0 / 3.0) if sp.is_strike else 0.0)
        )
        has_rbm_as += se.rage_below_max_inc_as
        sup_crit_dmg_inc += se.inc_crit_dmg
        sup_more_crit *= se.more_crit_chance
        sup_inc_crit_chance_pct += se.inc_crit_chance * 100.0
        sup_inc_dmg += se.inc_dmg
        sup_pen_ele_res += se.pen_ele_res
        sup_phys_mana_leech_pct += se.phys_mana_leech_pct
        sup_more_hit_dmg *= se.more_hit_dmg
        sup_more_dot_dmg *= se.more_dot_dmg
        sup_more_ignite_mag *= se.more_ignite_mag
        sup_more_poison_mag *= se.more_poison_mag
        sup_more_ailment_mag *= se.more_ailment_mag
        sup_more_shock_mag *= se.more_shock_mag
        sup_inc_shock_mag += se.inc_shock_mag
        sup_more_ab *= se.more_armour_break
        sup_extra_proj += se.extra_projectiles
        sup_extra_chains += se.extra_chains
        sup_cannot_crit = sup_cannot_crit or se.cannot_crit
        sup_cannot_shock = sup_cannot_shock or se.cannot_shock
        sup_cannot_ignite_flag = sup_cannot_ignite_flag or se.cannot_ignite
        sup_cannot_poison = sup_cannot_poison or se.cannot_poison
        sup_cannot_inflict_bleed = sup_cannot_inflict_bleed or se.cannot_bleed
        embitter = embitter or se.embitter_all_extra_to_cold
        converts_to_life = converts_to_life or se.converts_mana_to_life_cost
        has_invert_emp = has_invert_emp or se.invert_ele_res_if_empowered
        has_open_wound = has_open_wound or (se.open_wound_phys_taken_inc > 0.0)
        has_emp_src = has_emp_src or se.is_empowered_source
        no_ele_dmg = no_ele_dmg or se.no_ele_dmg
        no_chaos_dmg = no_chaos_dmg or se.no_chaos_dmg
        more_freeze_buildup *= se.more_freeze_buildup
        sup_phys_life_leech_pct += se.phys_life_leech_pct
        self_cb_life_pct_on_hit += se.self_cb_life_pct_on_hit
        shade_exp_on_death = shade_exp_on_death or se.shade_explosion_on_death
        lucky_hits_while_surrounded = lucky_hits_while_surrounded or se.lucky_hits_while_surrounded
        usable_without_mana_while_surrounded = (
            usable_without_mana_while_surrounded or se.usable_without_mana_while_surrounded
        )
        g_phys += se.gain_extra_phys
        g_cold += se.gain_extra_cold
        g_fire += se.gain_extra_fire
        g_light += se.gain_extra_light
        g_chaos += se.gain_extra_chaos
        # Verified PoB2 `dev` `CalcOffence.lua:4560-4571, 5552` & `SkillStatMap.lua:1763-1768`:
        # In PoE2 1.0, Damaging Ailments (Ignite, Bleed, Poison) are derived from pre-mitigation Hit damage
        # (`StoredHitMin/Max`, which includes `ModFlag.Hit`) multiplied by `AilmentMagnitude`.
        # Therefore `se.more_hit_dmg` applies to Hit damage and hit-derived Damaging Ailments
        # (`Searing Flame`, `Deep Cuts`, `Deadly Poison`), while NEVER applying to non-ailment DoT (`more_dot_dmg`).
        global_more *= (
            se.more_damage
            * se.more_hit_dmg
            * (se.more_area if sp.is_area else 1.0)
            * (se.more_spell_dmg if sp.is_spell else 1.0)
            * (se.more_proj_dmg if sp.is_projectile else 1.0)
            * (se.more_minion_dmg if sp.is_minion else 1.0)
        )
        # Process PoE2 1.0.1 mechanic_params & downsides cleanly.
        mp = se.mechanic_params or {}
        if mp:
            if mp.get("cannot_crit"):
                sup_cannot_crit = True
            if mp.get("cannot_shock"):
                sup_cannot_shock = True
            if mp.get("cannot_ignite"):
                sup_cannot_ignite_flag = True
            if mp.get("cannot_break_armour"):
                sup_cannot_ab = True
            if mp.get("projectiles_fork"):
                sup_fork = True
            if mp.get("armour_break_applies_to_cold_and_lightning"):
                sup_ab_cold = True
                sup_ab_light = True
            elif mp.get("armour_break_applies_to_cold"):
                sup_ab_cold = True
            if float(mp.get("break_armour_pct_on_freeze_or_electrocute", 0.0) or 0.0) > 0.0:
                sup_ab_freeze_elec_pct = max(
                    sup_ab_freeze_elec_pct, float(mp["break_armour_pct_on_freeze_or_electrocute"])
                )
            if mp.get("can_only_damage_low_life"):
                sup_only_low_life = True
            if float(mp.get("sacrifice_life_pct_on_use", 0.0) or 0.0) > 0.0:
                _sac_v = float(mp["sacrifice_life_pct_on_use"])
                sup_sacrifice_life_pct += (_sac_v / 100.0) if _sac_v > 1.0 else _sac_v
            if float(mp.get("extra_es_cost_pct_of_mana", 0.0) or 0.0) > 0.0:
                sup_extra_es_cost_pct += float(mp["extra_es_cost_pct_of_mana"])
            if float(mp.get("ward_cost_flat", 0.0) or 0.0) > 0.0:
                sup_ward_cost_flat += float(mp["ward_cost_flat"])
            if float(mp.get("ward_cost_pct_of_cost", 0.0) or 0.0) > 0.0:
                sup_ward_cost_pct += float(mp["ward_cost_pct_of_cost"])
                if se.name == "Scouring Flame" and se.more_ignite_mag > 1.0:
                    sup_scouring_flame_ign *= se.more_ignite_mag
            if float(mp.get("ward_cost_max_pct", 0.0) or 0.0) > 0.0:
                _wmp = float(mp["ward_cost_max_pct"])
                sup_ward_cost_max_pct += (_wmp / 100.0) if _wmp > 1.0 else _wmp
            if float(mp.get("added_phys_pct_ward_cost", 0.0) or 0.0) > 0.0:
                _apw = float(mp["added_phys_pct_ward_cost"])
                sup_added_phys_ward += (_apw / 100.0) if _apw > 1.0 else _apw
            if float(mp.get("added_cold_pct_ward_cost", 0.0) or 0.0) > 0.0:
                _acw = float(mp["added_cold_pct_ward_cost"])
                sup_added_cold_ward += (_acw / 100.0) if _acw > 1.0 else _acw
            if float(mp.get("more_crit_dmg_bonus", 0.0) or 0.0) != 0.0:
                sup_more_crit_dmg_bonus *= max(0.0, 1.0 + float(mp["more_crit_dmg_bonus"]))
            if float(mp.get("more_accuracy", 0.0) or 0.0) != 0.0:
                sup_more_acc = (1.0 + sup_more_acc) * (1.0 + float(mp["more_accuracy"])) - 1.0
            if float(mp.get("poison_chance_pct", 0.0) or 0.0) > 0.0:
                sup_poison_chance_pct += float(mp["poison_chance_pct"])
            if mp.get("gas_cloud_applies_poison_residue"):
                sup_poison_chance_pct = max(sup_poison_chance_pct, 100.0)
                _gc_pm = float(mp.get("gas_cloud_poison_mag_mult", 1.15) or 1.15)
                sup_more_poison_mag *= _gc_pm
            if mp.get("zero_proj_dmg") and sp.is_projectile:
                global_more = 0.0
            if mp.get("zero_melee_dmg") and sp.is_melee:
                global_more = 0.0
            # Pursuit I-III: +20/25/35% more Melee damage ONLY after a qualifying Projectile Attack Hit within recent_window_s (8s I/II, 4s III).
            _p_melee_b = float(mp.get("proj_hit_buff_more_melee", 0.0) or 0.0)
            if _p_melee_b > 0.0 and sp.is_melee:
                sup_pursuit_more_melee = (1.0 + sup_pursuit_more_melee) * (1.0 + _p_melee_b) - 1.0
                sup_pursuit_window_s = max(sup_pursuit_window_s, float(mp.get("recent_window_s", 4.0) or 4.0))
            # Retreat I-III: +20/25/35% more Projectile damage ONLY after a qualifying Melee Attack Hit within recent_window_s (8s I/II, 4s III).
            _m_proj_b = float(mp.get("melee_hit_buff_more_proj", 0.0) or 0.0)
            if _m_proj_b > 0.0 and sp.is_projectile:
                sup_retreat_more_proj = (1.0 + sup_retreat_more_proj) * (1.0 + _m_proj_b) - 1.0
                sup_retreat_window_s = max(sup_retreat_window_s, float(mp.get("recent_window_s", 4.0) or 4.0))
            if "minion_non_command_more_dmg" in mp and sp.is_minion and not sp.is_command:
                global_more *= max(0.0, float(mp["minion_non_command_more_dmg"]))
            _no_col_m = float(mp.get("no_collide_within_m", 0.0) or 0.0)
            if _no_col_m > 0.0 and sp.is_projectile and eq.distance_m < _no_col_m:
                global_more = 0.0
            _cad_lo = float(mp.get("cadence_lockout_s", 0.0) or 0.0)
            if _cad_lo > 0.0:
                sup_cadence_lockout_s = max(sup_cadence_lockout_s, _cad_lo)
                sup_cadence_max_stacks = int(mp.get("cadence_max_stacks", 6) or 6)
                _cad_as = float(mp.get("cadence_more_as_per_stack", 0.0) or 0.0)
                if _cad_as > 0.0:
                    # Mean stack across 6 uses before lockout: (0+1+2+3+4+5)/6 = 2.5 stacks.
                    more_as_sup *= 1.0 + 2.5 * _cad_as
            _move_req = float(mp.get("unusable_until_moved_m", 0.0) or 0.0)
            if _move_req > 0.0:
                sup_unusable_moved_m = max(sup_unusable_moved_m, _move_req)
                _hr_spd = float(mp.get("hit_and_run_more_speed", 0.0) or 0.0)
                if _hr_spd > 0.0:
                    more_as_sup *= 1.0 + _hr_spd
            _dist_max = float(mp.get("distance_more_dmg_max", 0.0) or 0.0)
            if _dist_max > 0.0 and sp.is_attack:
                _d_zero = float(mp.get("distance_zero_m", 3.5) or 3.5)
                _d_full = float(mp.get("distance_full_m", 7.0) or 7.0)
                if _d_full > _d_zero:
                    _d_frac = max(0.0, min(1.0, (eq.distance_m - _d_zero) / (_d_full - _d_zero)))
                    global_more *= 1.0 + _dist_max * _d_frac
            # Spell Echo repeats the spell as multiple post-mitigation hits (NEVER double single-hit size!).
            _echo_n = int(mp.get("spell_echo_cascades", 0) or 0)
            if _echo_n > 0 and sp.is_spell and se.lineage_mechanic != "zarokhs_refrain":
                sup_echo_hit_mult *= 1.0 + float(_echo_n)
            # Unleash: amortized seal burst applied post-mitigation via `echo_hit_mult` (NOT scaling hit size!).
            _u_seals = int(mp.get("unleash_max_seals", 0) or 0)
            if _u_seals > 0 and sp.is_spell and se.lineage_mechanic != "zarokhs_revolt":
                sup_unleash_seals = max(sup_unleash_seals, _u_seals)
                sup_unleash_int_mult = float(mp.get("unleash_seal_interval_cast_mult", 2.0) or 2.0)
                sup_unleash_rep_dmg = float(mp.get("unleash_repeat_dmg_mult", 0.5) or 0.5)
                sup_unleash_rep_per_seal = int(mp.get("unleash_repeats_per_seal", 1) or 1)
            # Charged Shots I/II: 1 in 3 shots gains +30/60% extra Lightning (EV +10/20%) & tier I recovers 100% mana on charged shot.
            _cs_n = int(mp.get("charged_shots_every_n", 0) or 0)
            if _cs_n > 0 and sp.is_attack and sp.is_projectile:
                _cs_el = float(mp.get("charged_shots_extra_light", 0.0) or 0.0)
                if _cs_el > 0.0:
                    g_light += _cs_el / float(_cs_n)
                _cs_mr = float(mp.get("charged_shots_mana_recover_pct", 0.0) or 0.0)
                if _cs_mr > 0.0:
                    more_cost *= max(0.0, 1.0 - _cs_mr / float(_cs_n))
            if float(mp.get("stoicism_more_dmg_per_s", 0.0) or 0.0) > 0.0:
                sup_stoicism_per_s = max(sup_stoicism_per_s, float(mp["stoicism_more_dmg_per_s"]))
                sup_stoicism_cap = max(sup_stoicism_cap, float(mp.get("stoicism_more_dmg_cap", 0.20) or 0.20))
            if float(mp.get("dauntless_more_dmg_cap", 0.0) or 0.0) > 0.0:
                sup_dauntless_req_s = max(sup_dauntless_req_s, float(mp.get("dauntless_stationary_req_s", 1.5) or 1.5))
                sup_dauntless_per_250ms = max(
                    sup_dauntless_per_250ms, float(mp.get("dauntless_more_dmg_per_250ms", 0.03) or 0.03)
                )
                sup_dauntless_cap = max(sup_dauntless_cap, float(mp["dauntless_more_dmg_cap"]))
            if float(mp.get("clash_more_vs_higher", 0.0) or 0.0) != 0.0:
                sup_clash_hi = float(mp["clash_more_vs_higher"])
                sup_clash_lo = float(mp.get("clash_more_vs_lower", -0.20) or -0.20)
            if float(mp.get("retaliate_more_atk_dmg", 0.0) or 0.0) > 0.0:
                sup_retaliate_more = max(sup_retaliate_more, float(mp["retaliate_more_atk_dmg"]))
            if float(mp.get("exploit_weakness_more_dmg", 0.0) or 0.0) > 0.0:
                sup_exploit_weakness_more = max(sup_exploit_weakness_more, float(mp["exploit_weakness_more_dmg"]))
            if float(mp.get("more_spell_dmg_above_90pct_mana", 0.0) or 0.0) > 0.0 and sp.is_spell:
                sup_zenith_more = max(sup_zenith_more, float(mp["more_spell_dmg_above_90pct_mana"]))
            if float(mp.get("overpowering_fury_extra_phys", 0.0) or 0.0) > 0.0:
                sup_overpower_phys += float(mp["overpowering_fury_extra_phys"])
            if float(mp.get("bleed_duration_inc", 0.0) or 0.0) > 0.0:
                sup_bleed_dur_inc += float(mp["bleed_duration_inc"])
            if "trigger_dmg_mult_lo" in mp and "trigger_dmg_mult_hi" in mp and sp.is_triggered:
                _lo_t = float(mp["trigger_dmg_mult_lo"])
                _hi_t = float(mp["trigger_dmg_mult_hi"])
                global_more *= 0.5 * (_lo_t + _hi_t)
                _rc_lo = float(mp.get("cost_recover_lo", 0.0) or 0.0)
                _rc_hi = float(mp.get("cost_recover_hi", 0.0) or 0.0)
                more_cost *= max(0.0, 1.0 - 0.5 * (_rc_lo + _rc_hi))
            _ma_ea = float(mp.get("more_attack_per_ele_ailment", 0.0) or 0.0)
            if _ma_ea > 0.0 and sp.is_attack:
                sup_more_atk_per_ele_ail += _ma_ea
            _mce_inc = float(mp.get("mana_cost_efficiency_inc", 0.0) or 0.0)
            if _mce_inc != 0.0:
                sup_mana_cost_eff_inc_pct += _mce_inc * 100.0
            if mp.get("cannot_reload") and sp.is_crossbow:
                # Ratha's Assault: skips manual reload via dodge-loading 4 bolts (+3 extra bolts capacity).
                more_as_sup *= 1.12
            if float(mp.get("more_dmg_per_distinct_command", 0.0) or 0.0) > 0.0 and stats.enabled_command_skills > 0:
                global_more *= 1.0 + float(mp["more_dmg_per_distinct_command"]) * float(stats.enabled_command_skills)
        if se.self_curse_on_use:
            # Priority-1 `Overabundance_III.txt`: inflicts a random uncapped Curse on use (avg Enfeeble/TempChains loss).
            global_more *= 0.92
        m_phys *= se.more_phys * (se.more_melee_phys if sp.is_melee else 1.0)
        ele_m = (se.more_ele_attack if sp.is_attack else 1.0) * se.less_ele
        m_cold *= ele_m * se.less_cold
        m_fire *= ele_m * se.less_fire
        m_light *= ele_m * se.less_light
        max_m_phys *= se.more_max_phys
        if se.close_combat_max_more > 0.0 and sp.is_attack:
            global_more *= mech.close_combat_more(eq.distance_m, se.close_combat_max_more)
        if se.burgeon_per_s > 0.0 and sp.is_channel:
            burg_per_s = se.burgeon_per_s
            burg_cap = se.burgeon_cap
        if se.ancestral_call_cd_s > 0.0:
            global_more *= se.solo_boss_mult if context == "boss" else (1.0 + se.clear_aoe_bonus)
        if se.momentum_more > 1.0:
            cond_more_l.append((0, se.momentum_more))
        if se.execute_low_life_more > 1.0:
            cond_more_l.append((1, se.execute_low_life_more))
        if se.rageforged_more > 1.0:
            cond_more_l.append((2, se.rageforged_more))
        if se.meginord_more > 1.0:
            cond_more_l.append((3, se.meginord_more))
        if se.combo_finisher_more > 1.0:
            cond_more_l.append((4, se.combo_finisher_more))
        if se.biting_frost_consume_more > 1.0:
            cond_more_l.append((5, se.biting_frost_consume_more))
        if se.execute_self_low_life_more > 1.0:
            exec_self_ll_more *= se.execute_self_low_life_more
        if se.atalui_extra_phys_per_20_life > 0.0:
            atalui_rate += se.atalui_extra_phys_per_20_life
            atalui_cap = max(atalui_cap, se.atalui_max_extra_phys)
        # Wave 21: 28 regular support mechanical traits
        if se.more_vs_bleeding > 0.0:
            sup_more_vs_bleeding = (1.0 + sup_more_vs_bleeding) * (1.0 + se.more_vs_bleeding) - 1.0
        if se.more_bleed_magnitude > 0.0:
            sup_more_bleed_mag = (1.0 + sup_more_bleed_mag) * (1.0 + se.more_bleed_magnitude) - 1.0
        if se.consume_frenzy_more_speed > 0.0:
            sup_consume_fc_more_spd = (1.0 + sup_consume_fc_more_spd) * (1.0 + se.consume_frenzy_more_speed) - 1.0
        if (
            se.dismember_chunk_ad_pct > 0.0
            and sp.is_attack
            and context != "boss"
            and (bool(sp.special_flags.get("dismembers")) or _s("dismember_chance") > 0.0)
        ):
            # PoB2 `sup_dex.lua:6599,6752`: Flesh Chunks only trigger from targets actually Dismembered.
            global_more *= 1.0 + (se.dismember_chunk_ad_pct / max(100.0, row.ad_pct)) * 0.35
        if se.less_crit_dmg > 0.0:
            pass  # applied multiplicatively to base_cdb below
        if se.more_ele_no_ailments > 0.0:
            _em_na = 1.0 + se.more_ele_no_ailments
            m_cold *= _em_na
            m_fire *= _em_na
            m_light *= _em_na
            sup_cannot_inflict_ele_ail = True
        if se.combo_builder_more_per_combo > 0.0:
            sup_combo_more_per += se.combo_builder_more_per_combo
            sup_combo_max_stacks = max(sup_combo_max_stacks, int(se.extra_fields.get("max_combo_stacks", 10)))
        if se.aftershock_chance > 0.0 and (sp.is_slam or sp.is_area):
            sup_aftershock_ch += se.aftershock_chance
        if se.perfect_timing_more_dmg > 0.0 and bool(sp.special_flags.get("has_perfect_timing")):
            # PoB2 `sup_dex.lua:5819,5855`: requires a Channelling skill with Perfect Timing release mechanics.
            global_more *= 1.0 + se.perfect_timing_more_dmg * 0.65
        if se.ancestral_boost_cd_s > 0.0 and se.ancestral_boost_more_dmg > 0.0 and (sp.is_slam or sp.is_strike):
            if sup_anc_cd <= 0.0 or se.ancestral_boost_cd_s < sup_anc_cd:
                sup_anc_cd = se.ancestral_boost_cd_s
            sup_anc_more = max(sup_anc_more, se.ancestral_boost_more_dmg)
        # PoE2 1.0+ Lineage support mechanics (data-driven from `support_def_fields` / `lineage_mechanic`).
        ef = se.extra_fields
        if ef.get("cannot_generate_frenzy_charges"):
            sup_cannot_gen_fc = True
        if ef.get("cannot_inflict_bleeding"):
            sup_cannot_inflict_bleed = True
        if ef.get("cannot_inflict_ele_ailments"):
            sup_cannot_inflict_ele_ail = True
        if float(ef.get("more_ele_per_recent_ele_skill_type", 0.0) or 0.0) > 0.0:
            # PoB2 `sup_int.lua:7860`: scored dynamically per elemental skill type used in the past 8s.
            sup_rt_more_per_type += float(ef["more_ele_per_recent_ele_skill_type"])
        if int(ef.get("steal_rare_mods_count", 0) or 0) > 0:
            # PoB2 `sup_str.lua:958,988`: steals Rare modifiers on kill; no flat unconditional DPS multiplier.
            pass
        if int(ef.get("additional_fissures", 0) or 0) > 0 and bool(sp.special_flags.get("creates_fissures")):
            global_more *= 1.0 + (0.25 if context != "boss" else 0.10) * int(ef["additional_fissures"])
        if (
            ef.get("triggers_fiery_explosion_on_full_break")
            and context != "boss"
            and sp.is_attack
            and (
                _s("armour_break_flat") > 0.0
                or g("armour_break_on_hit", 0.0) > 0.0
                or bool(sp.special_flags.get("breaks_armour"))
            )
        ):
            _exp_ad = float(ef.get("explosion_ad_lv20_pct", 145.0) or 145.0)
            global_more *= 1.0 + min(0.50, (_exp_ad / max(100.0, row.ad_pct)) * 0.25)
        if ef.get("bleed_duration_inc"):
            sup_bleed_dur_inc += float(ef["bleed_duration_inc"])
        if ef.get("chaos_armour_break_pct"):
            sup_chaos_ab_pct += float(ef["chaos_armour_break_pct"])
        lm = se.lineage_mechanic
        if lm == "breachlords_rift":
            sup_ab_cold = True
            sup_ab_light = True
            sup_ab_freeze_elec_pct = max(
                sup_ab_freeze_elec_pct,
                float(mp.get("break_armour_pct_on_freeze_or_electrocute", 50.0) or 50.0),
            )
        elif lm == "sins_lament":
            has_sins_lament = True
        elif lm == "solerais_spite":
            has_solerais_spite = True
            sup_cannot_ignite_flag = True
        elif lm == "eonyrs_thunder":
            has_eonyrs_thunder = True
            sup_cannot_shock = True
        elif lm == "lundaras_gale" and sp.is_storm:
            has_lundaras_gale = True
            _lg_t = max(0.0, min(1.0, (eff_lv - 1) / 19.0))
            _lg_lo = 7.0 + (180.0 - 7.0) * _lg_t
            _lg_hi = 10.0 + (271.0 - 10.0) * _lg_t
            lundara_avg_phys = 0.5 * (_lg_lo + _lg_hi)
            lundara_interval_s = float(mp.get("repeat_interval_s", 2.5) or 2.5)
        elif lm == "ixchels_torment" and sp.is_triggered:
            _lo_ix = float(mp.get("dmg_mult_lo", 0.60) or 0.60)
            _hi_ix = float(mp.get("dmg_mult_hi", 1.60) or 1.60)
            global_more *= 0.5 * (_lo_ix + _hi_ix)
            _rlo_ix = float(mp.get("cost_recover_lo", 0.0) or 0.0)
            _rhi_ix = float(mp.get("cost_recover_hi", 0.20) or 0.20)
            more_cost *= max(0.0, 1.0 - 0.5 * (_rlo_ix + _rhi_ix))
        elif lm == "tasalios_rhythm" and bool(sp.special_flags.get("has_perfect_timing")):
            # PoE2 1.0.0: 15% more dmg/stack up to 3 stacks (50% shorter window/stack -> conservative 1.5 avg stacks).
            _tr_per = float(mp.get("more_dmg_per_stack", 0.15) or 0.15)
            global_more *= 1.0 + 1.5 * _tr_per
        elif lm == "greatwolfs_bane" and sp.is_attack and stats.has_endurance_charge_gen:
            # Bloodmoon Beams on 2.0s CD (Lv1-20 60-217% AD + 100% CB) when Endurance Charge generation is active.
            _gb_t = max(0.0, min(1.0, (eff_lv - 1) / 19.0))
            _gb_ad = 60.0 + (217.0 - 60.0) * _gb_t
            global_more *= 1.0 + min(0.35, (_gb_ad / max(100.0, row.ad_pct)) * 0.20)
        elif lm == "siones_temper" and sp.is_spell and sp.is_projectile and context != "boss":
            # Wildshards Markov mean (~1 nova per 2.92 casts, +8 nova projectiles for clear only; 0 solo-boss shotgun).
            global_more *= 1.25
        if se.more_dmg_vs_isolated != 1.0 and context == "boss":
            global_more *= se.more_dmg_vs_isolated
        if lm == "rigwalds_ferocity":
            if stats.weapon_set == 1:
                inc_as_sup += float(ef.get("rigwald_set1_inc_as", 0.30))
                global_more *= float(ef.get("rigwald_set1_more_dmg", 0.85))
            else:
                inc_as_sup += float(ef.get("rigwald_set2_inc_as", -0.10))
                global_more *= float(ef.get("rigwald_set2_more_dmg", 1.30))
        for src_key, fkey in (
            ("physical", "gain_extra_chaos_from_phys"),
            ("lightning", "gain_extra_chaos_from_lightning"),
            ("cold", "gain_extra_chaos_from_cold"),
            ("fire", "gain_extra_chaos_from_fire"),
        ):
            val = float(ef.get(fkey, 0.0) or 0.0)
            if val > 0.0:
                gain_from_type.setdefault(src_key, {})
                gain_from_type[src_key]["chaos"] = gain_from_type[src_key].get("chaos", 0.0) + val

    if sp.stage_max > 1 and sp.more_dmg_per_stage > 0.0:
        global_more *= 1.0 + (sp.stage_max - 1) * sp.more_dmg_per_stage
    if eq.primed and sp.primed_more_dmg != 1.0:
        global_more *= sp.primed_more_dmg
    # Priority-1 `Sacrifice of Loyalty` (Kulemak): 1% more Damage per 2 total Power of Undead Minions.
    if stats.sacrifice_of_loyalty_more_dmg_mult != 1.0:
        global_more *= stats.sacrifice_of_loyalty_more_dmg_mult
    # Priority-1 `Sacrifice of Sight` (Ulaman): 1-in-4 Projectiles cannot collide with targets (0.75x single-target hits).
    if sp.is_projectile and stats.has_sacrifice_of_sight:
        global_more *= stats.sacrifice_of_sight_proj_hit_mult

    gtags = _cached_skill_gem_tags(eq.name)
    wc = set(stats.weapon_classes)
    g_inc = (
        _s("inc_generic_dmg")
        + t("inc_dmg_per_15_str", 0.0) * (stats.strength // 15)
        + t("inc_dmg_per_5_lowest_attr", 0.0) * (min(stats.strength, stats.dexterity, stats.intelligence) // 5)
        + (_s("inc_attack") if sp.is_attack else 0.0)
        + (_s("inc_spell") if sp.is_spell else 0.0)
        + (_s("inc_spell_area_dmg") if (sp.is_spell and sp.is_area) else 0.0)
        + (_s("inc_bone_dmg") if "bone" in gtags else 0.0)
        + (_s("inc_plant_dmg") if "plant" in gtags else 0.0)
        + (_s("inc_melee") if sp.is_melee else 0.0)
        + (_s("inc_area") if sp.is_area else 0.0)
        + ((_s("inc_proj") + _s("inc_projectile")) if sp.is_projectile else 0.0)
        + (t("inc_dmg_channelling", 0.0) if sp.is_channel else 0.0)
        + ((t("inc_hit_boss", 0.0) + t("dmg_vs_rare_unique", 0.0)) if context == "boss" else 0.0)
        + (_s("inc_attack_dmg_vs_rare_unique") if (sp.is_attack and context in ("boss", "expedition")) else 0.0)
        + (_s("inc_sword") if (wc & {"One Hand Swords", "Two Hand Swords"}) else 0.0)
        + (_s("inc_2h") if (wc & {"Two Hand Swords", "Two Hand Axes", "Two Hand Maces", "Quarterstaves"}) else 0.0)
        + (_s("inc_dagger") if "Daggers" in wc else 0.0)
        + (_s("inc_bow") if "Bows" in wc else 0.0)
    ) / 100.0 + sup_inc_dmg
    ea = _s("inc_ele_attack") if sp.is_attack else 0.0
    inc_by_type = (
        _s("inc_phys") / 100.0,
        (_s("inc_cold") + _s("inc_ele") + ea) / 100.0,
        (_s("inc_fire") + _s("inc_ele") + ea) / 100.0,
        (_s("inc_light") + _s("inc_ele") + ea) / 100.0,
        _s("inc_chaos") / 100.0,
    )
    global_conv: dict[str, dict[str, float]] | None = None
    if stats.ele_to_chaos_100:
        global_conv = {"cold": {"chaos": 1.0}, "fire": {"chaos": 1.0}, "lightning": {"chaos": 1.0}}
    elif stats.has_benevolence and sp.is_attack:
        # Priority-1 `Chaos Incarnate`: 100% of Attack Damage Converted to Chaos.
        global_conv = {
            "physical": {"chaos": 1.0},
            "cold": {"chaos": 1.0},
            "fire": {"chaos": 1.0},
            "lightning": {"chaos": 1.0},
        }
    elif stats.avatar_of_fire:
        global_conv = {k: {"fire": 0.75} for k in ("physical", "cold", "lightning", "chaos")}

    _attack_cost_eff = _s("attack_cost_efficiency") if sp.is_attack else 0.0
    _spell_cost_eff = _s("spell_cost_efficiency") if sp.is_spell else 0.0
    _mana_cost_eff_pct = (
        _s("mana_cost_eff") + _s("cost_efficiency") + _attack_cost_eff + _spell_cost_eff + sup_mana_cost_eff_inc_pct
    )
    _life_cost_eff_pct = _s("life_cost_eff") + _s("cost_efficiency")
    cost_eff_pct = _life_cost_eff_pct if converts_to_life else _mana_cost_eff_pct
    _mana_cost_inc_mult = max(0.0, 1.0 + _s("mana_cost_inc") / 100.0)
    _life_cost_inc_mult = max(0.0, 1.0 + _s("life_cost_inc") / 100.0) * stats.life_cost_mult
    _is_corrupted_gem = bool(getattr(eq, "corrupted", False))
    _partial_m2l_pct = (
        _s("mana_cost_to_life_pct")
        + _s("mana_cost_converted_to_life")
        + (_s("spell_mana_cost_to_life_pct") if sp.is_spell else 0.0)
        + (stats.corrupted_mana_to_life_pct if _is_corrupted_gem else 0.0)
    )
    _hybrid_life_cost_frac = 0.0 if converts_to_life else min(1.0, max(0.0, _partial_m2l_pct / 100.0))
    _has_oisins_oath_skill = any(
        se_o.mana_leech_from_elemental
        or se_o.lineage_mechanic == "oisins_oath"
        or _fold_ascii_lower(sn_o) == "oisin's oath"
        for sn_o, se_o in zip(eq.supports, sup_effects, strict=True)
    )
    _ele_skill_spd = (
        (_s("inc_fire_skill_speed") if "fire" in gtags else 0.0)
        + (_s("inc_cold_skill_speed") if "cold" in gtags else 0.0)
        + (_s("inc_light_skill_speed") if "lightning" in gtags else 0.0)
    )
    base_inc_spd = (
        (
            (_s("attack_speed") if sp.is_attack else _s("cast_speed"))
            + _s("skill_speed")
            + _ele_skill_spd
            + (t("attack_speed_presence", 0.0) if context == "boss" else 0.0)
            + (20.0 * (0.0 if context == "boss" else 0.80) if stats.onslaught_charm_active else 0.0)
            + (
                stats.inc_as_while_leeching * (0.50 if context == "boss" else 0.80)
                if (sp.is_attack and (stats.life_leech_pct > 0.0 or stats.mana_leech_pct > 0.0))
                else 0.0
            )
        )
        / 100.0
        + inc_as_sup
        + (t("channelling_skill_speed", 0.0) / 100.0 if sp.is_channel else 0.0)
    )
    _typed_crit_inc = _s("spell_crit_chance_inc") if sp.is_spell else _s("attack_crit_chance_inc")
    base_cr = (
        (sp.base_crit_pct if sp.base_crit_pct is not None else max(5.0, ld.weapon_crit)) + _s("global_base_crit_flat")
    ) / 100.0
    base_crit_raw = (
        0.0
        if sup_cannot_crit
        else base_cr
        * (1.0 + (_s("crit_chance_inc") + _typed_crit_inc + sup_inc_crit_chance_pct) / 100.0)
        * sup_more_crit
    )
    _less_cd_mult = math.prod(max(0.0, 1.0 - se.less_crit_dmg) for se in sup_effects) if sup_effects else 1.0
    base_cdb = (
        (
            (
                mech.BASE_CRIT_DAMAGE_BONUS_PCT
                + t("crit_multi", 0.0)
                + _s("crit_dmg_bonus")
                + (_s("spell_crit_dmg_bonus") if sp.is_spell else _s("attack_crit_dmg_bonus"))
                + (t("cm_boss", 0.0) if context == "boss" else 0.0)
                + sup_crit_dmg_inc
            )
            / 100.0
        )
        * _less_cd_mult
        * sup_more_crit_dmg_bonus
    )
    scv = skill_conv_override if skill_conv_override is not None else (sp.skill_conversions or None)
    conv_rows, retained_tuple = mech.compile_damage_conversion_matrix(
        mech._conv_map_to_key(scv),
        mech._conv_map_to_key(global_conv),
    )

    # Pre-redirect gain_from_type for Embitter / ele_to_chaos_100 and pack into [dst_idx][src_idx] in mech.DAMAGE_TYPES order.
    gft_redir = {k: dict(v) for k, v in gain_from_type.items()}
    if embitter:
        for sm in gft_redir.values():
            mv = sum(sm.get(k, 0.0) for k in ("physical", "fire", "lightning", "chaos"))
            if mv > 0.0:
                sm["cold"] = sm.get("cold", 0.0) + mv
                for k in ("physical", "fire", "lightning", "chaos"):
                    if k in sm:
                        sm[k] = 0.0
    if stats.ele_to_chaos_100:
        for sm in gft_redir.values():
            mv = sum(sm.get(k, 0.0) for k in ("cold", "fire", "lightning"))
            if mv > 0.0:
                sm["chaos"] = sm.get("chaos", 0.0) + mv
                for k in ("cold", "fire", "lightning"):
                    if k in sm:
                        sm[k] = 0.0
    dt_idx = mech._DAMAGE_TYPE_IDX
    gft_grid = [[0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(5)]
    has_gft = False
    for src_k, dst_map in gft_redir.items():
        s_i = dt_idx.get(src_k.lower())
        if s_i is None:
            continue
        for dst_k, val in dst_map.items():
            d_i = dt_idx.get(dst_k.lower())
            if d_i is None:
                continue
            fv = float(val)
            if fv > 0.0:
                gft_grid[d_i][s_i] += fv
                has_gft = True
    gain_from_type_mat = tuple((r[0], r[1], r[2], r[3], r[4]) for r in gft_grid)

    has_medved = any(se.lineage_mechanic == "medveds_felling" for se in sup_effects)
    has_atziri_imp = any(se.lineage_mechanic == "atziris_impatience" for se in sup_effects)
    has_uruk = any(se.lineage_mechanic == "uruks_smelting" for se in sup_effects)
    has_bhatair = any(se.lineage_mechanic == "bhatairs_vengeance" for se in sup_effects)
    has_proto17 = any(se.lineage_mechanic == "prototype_seventeen" for se in sup_effects)
    has_garukhan = any(se.lineage_mechanic == "garukhans_resolve" for se in sup_effects)
    _lm_set = {se.lineage_mechanic for se in sup_effects if se.lineage_mechanic}
    has_arakaali_lust = "arakaalis_lust" in _lm_set
    has_arbiters_ignition = "arbiters_ignition" in _lm_set
    has_atziris_allure = "atziris_allure" in _lm_set
    has_darktongues_reproach = "darktongues_reproach" in _lm_set
    has_eshs_prowess = "eshs_prowess" in _lm_set
    has_innocences_ambition = "innocences_ambition" in _lm_set
    has_khatals_rejuvenation = "khatals_rejuvenation" in _lm_set
    has_ngamahus_fire = "ngamahus_fire" in _lm_set
    has_paquates_pact = "paquates_pact" in _lm_set
    has_seviras_devotion = "seviras_devotion" in _lm_set
    has_seviras_malice = "seviras_malice" in _lm_set
    has_styrns_ferocity = "styrns_ferocity" in _lm_set
    has_styrns_mountain = "styrns_mountain" in _lm_set
    has_uhtreds_constellation = "uhtreds_constellation" in _lm_set
    has_uhtreds_rite = "uhtreds_rite" in _lm_set
    has_vruuns_inevitability = "vruuns_inevitability" in _lm_set
    has_zarokhs_refrain = "zarokhs_refrain" in _lm_set
    has_zarokhs_revolt = "zarokhs_revolt" in _lm_set
    has_ailiths_chimes = "ailiths_chimes" in _lm_set
    wb_atk_more = float(cat.load_skill_spec("War Banner").special_flags.get("aura_atk_more", 1.25))

    # Apply non-legacy unique primitive hit mods (flat_added, extra_as, conversions, downsides).
    _enemy_res_delta: dict[str, float] = {}
    _ignore_enemy_res: set[str] = set()
    if _s("ignore_enemy_fire_res") > 0.0:
        _ignore_enemy_res.add("fire")
    if _s("ignore_enemy_cold_res") > 0.0:
        _ignore_enemy_res.add("cold")
    if _s("ignore_enemy_light_res") > 0.0:
        _ignore_enemy_res.add("lightning")
    _enemy_res_lowest = False
    _pen_floor = 0.0
    _enemy_dmg_taken_inc_pct = 0.0
    _set_base_weapon_crit: float | None = None
    _poison_faster_per_rage = 0.0
    _cast_spd_to_proj_spd_pct = 0.0
    _sevira_bn_min = 0.0
    _sevira_bn_max = 0.0
    for _se_ef in sup_effects:
        _ef_d = _se_ef.extra_fields
        _ef_nested = _ef_d.get("extra_fields") if isinstance(_ef_d.get("extra_fields"), Mapping) else {}
        _pf_r = float(_ef_d.get("poison_faster_per_rage", 0.0) or _ef_nested.get("poison_faster_per_rage", 0.0) or 0.0)
        if _pf_r > 0.0:
            _poison_faster_per_rage += _pf_r
        _vp_r = float(
            _ef_d.get("cast_speed_to_proj_speed_pct", 0.0) or _ef_nested.get("cast_speed_to_proj_speed_pct", 0.0) or 0.0
        )
        if _vp_r > 0.0:
            _cast_spd_to_proj_spd_pct += _vp_r
        if _se_ef.lineage_mechanic == "seviras_devotion" and _se_ef.lv_table:
            _row_sd = _se_ef.lv_table.get(min(20, max(1, eff_lv))) or _se_ef.lv_table.get(20)
            if isinstance(_row_sd, Mapping):
                _sevira_bn_min += float(_row_sd.get("phys_min", 0.0) or 0.0)
                _sevira_bn_max += float(_row_sd.get("phys_max", 0.0) or 0.0)

    if prim_hit_mods is not None:
        if prim_hit_mods.get("no_ele_dmg"):
            no_ele_dmg = True
        _cond_eff = prim_hit_mods.get("conditional_effects") or {}
        if _cond_eff:
            g_inc += float(_cond_eff.get("inc_generic_dmg", 0.0) or 0.0) / 100.0
            base_inc_spd += float(_cond_eff.get("skill_speed", 0.0) or 0.0) / 100.0
        # Rathpith Globe 1.0.1: Non-Channelling Skills get +1% Spell Crit & +7% Spell Dmg per 100 max Life.
        if sp.is_spell and not sp.is_channel:
            _rp_crit_p100 = float(prim_hit_mods.get("spell_crit_per_100_life", 0.0) or 0.0)
            _rp_dmg_p100 = float(prim_hit_mods.get("spell_dmg_per_100_life", 0.0) or 0.0)
            if stats.has_rathpith_globe:
                if _rp_crit_p100 <= 0.0:
                    _rp_crit_p100 = 1.0
                if _rp_dmg_p100 <= 0.0:
                    _rp_dmg_p100 = 7.0
            _life_steps = float(int(stats.max_life // 100.0))
            if _life_steps > 0.0:
                if _rp_dmg_p100 > 0.0:
                    g_inc += (_life_steps * _rp_dmg_p100) / 100.0
                if _rp_crit_p100 > 0.0:
                    base_crit_raw = (
                        base_cr
                        * (1.0 + (_s("crit_chance_inc") + _typed_crit_inc + _life_steps * _rp_crit_p100) / 100.0)
                        * sup_more_crit
                    )
        if sp.is_attack:
            _cm_min_pct = float(prim_hit_mods.get("added_cold_pct_max_mana_min", 0.0) or 0.0)
            _cm_max_pct = float(prim_hit_mods.get("added_cold_pct_max_mana_max", 0.0) or 0.0)
            if _cm_max_pct > 0.0 and stats.max_mana > 0.0:
                b_min_l[2] += stats.max_mana * (_cm_min_pct / 100.0) * ad_scale
                b_max_l[2] += stats.max_mana * (_cm_max_pct / 100.0) * ad_scale
            _ib_min = float(prim_hit_mods.get("added_phys_per_block_min", 0.0) or 0.0)
            _ib_max = float(prim_hit_mods.get("added_phys_per_block_max", 0.0) or 0.0)
            if _ib_max > 0.0 and not stats.cannot_block:
                _ib_blk = min(
                    75.0,
                    max(
                        0.0,
                        float(getattr(ld, "shield_block", 0.0) or 0.0)
                        * max(0.0, 1.0 + (t("inc_block", 0.0) + g("inc_block", 0.0)) / 100.0)
                        + (t("block_pct", 0.0) + g("block_pct", 0.0)),
                    ),
                )
                b_min_l[0] += _ib_blk * _ib_min * ad_scale
                b_max_l[0] += _ib_blk * _ib_max * ad_scale
        if float(prim_hit_mods.get("reduced_cold_damage_pct", 0.0) or 0.0) > 0.0:
            inc_by_type = (
                inc_by_type[0],
                inc_by_type[1] - float(prim_hit_mods["reduced_cold_damage_pct"]) / 100.0,
                inc_by_type[2],
                inc_by_type[3],
                inc_by_type[4],
            )
        if prim_hit_mods.get("cannot_inflict_ele_ailments"):
            sup_cannot_inflict_ele_ail = True
        if sp.is_spell and float(prim_hit_mods.get("crit_spell_dmg_bonus_red_per_recent_crit", 0.0) or 0.0) > 0.0:
            # Priority-1 `Seed of Cataclysm`: 5% reduced Critical Spell Damage Bonus per Spell Crit dealt Recently (4s).
            _sc_per = float(prim_hit_mods["crit_spell_dmg_bonus_red_per_recent_crit"]) / 100.0
            _sc_cast_t = max(
                0.10, (sp.cast_time_s if sp.cast_time_s > 0.0 else 0.70) / max(0.25, (1.0 + base_inc_spd) * more_as_sup)
            )
            _sc_recent_crits = min(10.0, (4.0 / _sc_cast_t) * max(0.0, min(1.0, base_crit_raw)))
            base_cdb = max(0.0, base_cdb * max(0.0, 1.0 - _sc_per * _sc_recent_crits))
        _flat_add = prim_hit_mods["flat_added"]
        if _flat_add:
            for _idx, _dt_nm in enumerate(("physical", "cold", "fire", "lightning", "chaos")):
                if _dt_nm in _flat_add:
                    _flo, _fhi = _flat_add[_dt_nm]
                    b_min_l[_idx] += _flo * ad_scale
                    b_max_l[_idx] += _fhi * ad_scale
        for _esrc, _edst, _epct, _escope in prim_hit_mods["extra_as"]:
            if _esrc in ("all", "", "damage"):
                _efrac = _epct / 100.0
                if _edst == "physical":
                    g_phys += _efrac
                elif _edst == "cold":
                    g_cold += _efrac
                elif _edst == "fire":
                    g_fire += _efrac
                elif _edst == "lightning":
                    g_light += _efrac
                elif _edst == "chaos":
                    g_chaos += _efrac
            else:
                gain_from_type.setdefault(_esrc, {})
                gain_from_type[_esrc][_edst] = gain_from_type[_esrc].get(_edst, 0.0) + _epct / 100.0
        for _csrc, _cdst, _cpct in prim_hit_mods["conversions"]:
            global_conv = dict(global_conv) if global_conv is not None else {}
            global_conv.setdefault(_csrc, {})
            global_conv[_csrc] = dict(global_conv[_csrc])
            global_conv[_csrc][_cdst] = global_conv[_csrc].get(_cdst, 0.0) + _cpct / 100.0
        if prim_hit_mods["dmg_more_mult"] != 1.0:
            global_more *= prim_hit_mods["dmg_more_mult"]
        # Scope attack_speed_less_pct ONLY to attacks and cast_speed_less_pct ONLY to spells.
        _atk_spd_less_mult = 1.0
        _cast_spd_less_mult = 1.0
        _saw_spd_ds = False
        for _ds in prim_hit_mods.get("downsides", ()) or ():
            _dk = str(_ds.get("kind", "")).strip().lower()
            _dv = abs(float(_ds.get("value", 0.0) or 0.0))
            if _dk == "attack_speed_less_pct":
                _atk_spd_less_mult *= max(0.0, 1.0 - _dv / 100.0)
                _saw_spd_ds = True
            elif _dk == "cast_speed_less_pct":
                _cast_spd_less_mult *= max(0.0, 1.0 - _dv / 100.0)
                _saw_spd_ds = True
        if _saw_spd_ds:
            more_as_sup *= _atk_spd_less_mult if sp.is_attack else _cast_spd_less_mult
        else:
            if sp.is_attack and float(prim_hit_mods.get("attack_speed_less_pct", 0.0) or 0.0) > 0.0:
                more_as_sup *= max(0.0, 1.0 - float(prim_hit_mods["attack_speed_less_pct"]) / 100.0)
            elif (not sp.is_attack) and float(prim_hit_mods.get("cast_speed_less_pct", 0.0) or 0.0) > 0.0:
                more_as_sup *= max(0.0, 1.0 - float(prim_hit_mods["cast_speed_less_pct"]) / 100.0)
            elif prim_hit_mods.get("speed_more_mult", 1.0) != 1.0:
                more_as_sup *= float(prim_hit_mods["speed_more_mult"])
        # Store enemy_dmg_taken_inc_pct for additive enemy-damage-taken bucket (NOT global_more).
        _enemy_dmg_taken_inc_pct += float(prim_hit_mods.get("enemy_dmg_taken_inc_pct", 0.0) or 0.0)
        for _er_k, _er_v in (prim_hit_mods.get("enemy_res_delta") or {}).items():
            _enemy_res_delta[str(_er_k).lower()] = _enemy_res_delta.get(str(_er_k).lower(), 0.0) + float(_er_v)
        _enemy_res_lowest = bool(prim_hit_mods.get("enemy_res_lowest", False))
        _pf_raw = float(prim_hit_mods.get("pen_floor", 0.0) or 0.0)
        _pen_floor = (_pf_raw / 100.0) if abs(_pf_raw) > 1.0 else _pf_raw
        if stats.equipped_prims:
            _def_ign = up.compute_defense_primitive_mods(stats.equipped_prims, context=context)
            for _iel in _def_ign.get("ignore_enemy_res", ()) or ():
                _ignore_enemy_res.add(str(_iel).lower())
        _cm_less = float(prim_hit_mods.get("crit_multi_less_pct", 0.0))
        if _cm_less > 0.0:
            base_cdb *= max(0.0, 1.0 - _cm_less / 100.0)
        if prim_hit_mods["crit_mods"]["set_crit_multi"] is not None:
            base_cdb = float(prim_hit_mods["crit_mods"]["set_crit_multi"]) / 100.0
        if prim_hit_mods["crit_mods"]["crit_multi_delta"] != 0.0:
            base_cdb += float(prim_hit_mods["crit_mods"]["crit_multi_delta"]) / 100.0
        if prim_hit_mods["crit_mods"]["crit_chance_more_pct"] != 0.0:
            sup_more_crit *= max(0.0, 1.0 + float(prim_hit_mods["crit_mods"]["crit_chance_more_pct"]) / 100.0)
        if prim_hit_mods["crit_mods"].get("set_base_weapon_crit") is not None:
            _set_base_weapon_crit = float(prim_hit_mods["crit_mods"]["set_base_weapon_crit"])
            if sp.base_crit_pct is None:
                base_cr = _set_base_weapon_crit / 100.0
                base_crit_raw = base_cr * (1.0 + _s("crit_chance_inc") / 100.0) * sup_more_crit
        if prim_hit_mods["conversions"]:
            conv_rows, retained_tuple = mech.compile_damage_conversion_matrix(
                mech._conv_map_to_key(scv),
                mech._conv_map_to_key(global_conv),
            )
        if prim_hit_mods["extra_as"]:
            _gft_grid2 = [[0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(5)]
            _has_gft2 = False
            for _sk2, _dm2 in gain_from_type.items():
                _si2 = dt_idx.get(_sk2.lower())
                if _si2 is None:
                    continue
                for _dk2, _dv2 in _dm2.items():
                    _di2 = dt_idx.get(_dk2.lower())
                    if _di2 is None:
                        continue
                    _fv2 = float(_dv2)
                    if _fv2 > 0.0:
                        _gft_grid2[_di2][_si2] += _fv2
                        _has_gft2 = True
            gain_from_type_mat = tuple((r[0], r[1], r[2], r[3], r[4]) for r in _gft_grid2)
            has_gft = _has_gft2
        if prim_hit_mods["crit_mods"]["crit_chance_more_pct"] != 0.0:
            base_crit_raw = base_cr * (1.0 + _s("crit_chance_inc") / 100.0) * sup_more_crit
        if prim_hit_mods["crit_mods"]["set_crit_chance"] is not None:
            base_crit_raw = max(0.0, min(1.0, float(prim_hit_mods["crit_mods"]["set_crit_chance"]) / 100.0))
        if prim_hit_mods["crit_mods"]["cannot_crit"]:
            base_crit_raw = 0.0
        elif prim_hit_mods["crit_mods"]["always_crit"]:
            base_crit_raw = 1.0

    # Wave 21: Bursting Decay (added_phys_pct_max_life), Chernobog's Pillar (fire_extra_per_block_pct),
    # Agnar (cold_pen_vs_frozen), Sable Edge (bleed_faster_pct), Makoto (phys_to_chaos_pct), Sine Aequo (immob)
    _added_phys_pct_ml = (
        float(prim_hit_mods.get("added_phys_pct_max_life", 0.0) or 0.0)
        if prim_hit_mods is not None
        else stats.added_phys_pct_max_life
    )
    if _added_phys_pct_ml == 0.0 and stats.added_phys_pct_max_life > 0.0:
        _added_phys_pct_ml = stats.added_phys_pct_max_life
    if sp.is_attack and _added_phys_pct_ml > 0.0 and not stats.chaos_inoculation:
        _bd_flat = stats.max_life * (_added_phys_pct_ml / 100.0) * ad_scale
        b_min_l[0] += _bd_flat
        b_max_l[0] += _bd_flat
    _fire_extra_pb = (
        float(prim_hit_mods.get("fire_extra_per_block_pct", 0.0) or 0.0)
        if prim_hit_mods is not None
        else stats.fire_extra_per_block_pct
    )
    if _fire_extra_pb == 0.0 and stats.fire_extra_per_block_pct > 0.0:
        _fire_extra_pb = stats.fire_extra_per_block_pct
    if _fire_extra_pb > 0.0 and not stats.cannot_block:
        _cb_base = float(getattr(ld, "shield_block", 0.0) or 0.0)
        _cb_inc = t("inc_block", 0.0) + g("inc_block", 0.0)
        _cb_flat = t("block_pct", 0.0) + g("block_pct", 0.0)
        _cb_blk = min(75.0, max(0.0, _cb_base * max(0.0, 1.0 + _cb_inc / 100.0) + _cb_flat)) / 100.0
        if stats.lucky_block and _cb_blk > 0.0:
            _cb_blk = 1.0 - (1.0 - _cb_blk) ** 2
        g_fire += _cb_blk * _fire_extra_pb
    _cold_pen_vs_frz = (
        float(prim_hit_mods.get("cold_pen_vs_frozen", 0.0) or 0.0)
        if prim_hit_mods is not None
        else stats.cold_pen_vs_frozen
    )
    if _cold_pen_vs_frz == 0.0 and stats.cold_pen_vs_frozen > 0.0:
        _cold_pen_vs_frz = stats.cold_pen_vs_frozen
    _bleed_faster = max(
        stats.bleed_faster_pct,
        float(prim_hit_mods.get("bleed_faster_pct", 0.0) or 0.0) if prim_hit_mods is not None else 0.0,
    )
    _immob_thr = (
        prim_hit_mods.get("immobilise_threshold_pct") if prim_hit_mods is not None else stats.immobilise_threshold_pct
    )
    if _immob_thr is None:
        _immob_thr = stats.immobilise_threshold_pct
    _has_prim_p2c = bool(
        prim_hit_mods is not None
        and any(
            str(cs).lower() == "physical" and str(cd).lower() == "chaos" for cs, cd, _ in prim_hit_mods["conversions"]
        )
    )
    if stats.phys_to_chaos_pct > 0.0 and not _has_prim_p2c and not stats.avatar_of_fire:
        global_conv = dict(global_conv) if global_conv is not None else {}
        global_conv.setdefault("physical", {})
        global_conv["physical"] = dict(global_conv["physical"])
        global_conv["physical"]["chaos"] = global_conv["physical"].get("chaos", 0.0) + min(
            1.0, stats.phys_to_chaos_pct / 100.0
        )
        conv_rows, retained_tuple = mech.compile_damage_conversion_matrix(
            mech._conv_map_to_key(scv),
            mech._conv_map_to_key(global_conv),
        )

    # Indigon steady-state fixed-point solver for Spell skills (strictly capped by mana_regen_s * 4s).
    if stats.has_indigon and sp.is_spell and not stats.blood_magic and stats.mana_regen_s > 0.0 and row.mana > 0.0:
        _ind_base_t = (
            max(0.05, sp.cast_time_s / max(0.25, (1.0 + base_inc_spd) * more_as_sup)) if sp.cast_time_s > 0.0 else 0.5
        )
        _ind_cps = 1.0 / _ind_base_t
        _ind_c0 = row.mana * cost_mult * more_cost / max(0.10, 1.0 + cost_eff_pct / 100.0)
        _ind_cap_4s = stats.mana_regen_s * 4.0
        _ind_spent = min(_ind_cap_4s, _ind_c0 * _ind_cps * 4.0)
        for _ in range(10):
            _ind_stacks = float(int(_ind_spent // 200.0))
            _ind_cm = 1.0 + 0.075 * _ind_stacks
            _ind_next = min(_ind_cap_4s, _ind_c0 * _ind_cm * _ind_cps * 4.0)
            if abs(_ind_next - _ind_spent) < 1e-3:
                _ind_spent = _ind_next
                break
            _ind_spent = _ind_next
        _ind_stacks_final = float(int(_ind_spent // 200.0))
        if _ind_stacks_final > 0.0:
            cost_mult *= 1.0 + 0.075 * _ind_stacks_final
            g_inc += (12.5 * _ind_stacks_final) / 100.0

    # Redblade Banner (`Redblade Ferocity`): Shield skills always Critically Hit for 8s ONLY when an enabled
    # Warcry counting >=20 Power is actually equipped (conservatively gated to 0% when no Warcry is equipped).
    if stats.has_redblade_banner and stats.has_active_warcry and ("shield" in gtags or "shield" in eq.name.lower()):
        base_crit_raw = 1.0

    # Amor Mandragora (`Druidic Prowess`): +10% Skill Speed per stack (max 3 = +30%), gained per 20 total Rage spent.
    # Strictly driven by actual Rage spending (0 stacks by default when Rage spending is inactive).
    if stats.has_amor_mandragora and stats.has_active_rage_spender:
        _dp_stacks = min(3, int(stats.rage_spent_per_10s_est // 20.0))
        if _dp_stacks > 0:
            base_inc_spd += 0.10 * float(_dp_stacks)

    # Apply bespoke Lineage support static multipliers & downsides (Wave 16b / v18 fixes).
    _cannot_ignite = bool(has_innocences_ambition or sup_cannot_inflict_ele_ail or sup_cannot_ignite_flag)
    _cannot_shock = bool(sup_cannot_inflict_ele_ail or sup_cannot_shock)
    _cannot_pin = bool(has_darktongues_reproach)
    if has_arbiters_ignition and sp.is_spell:
        # Verified Elemental Archon: 1.25x only for fire/ignite-capable spell with no active non-instant attacks.
        if stats.has_external_ignite_source and not stats.has_active_attack_skill:
            global_more *= 1.25
        m_phys = 0.0
        m_chaos = 0.0
    if has_zarokhs_refrain and sp.is_spell and sp.cooldown_s <= 0:
        # 1 initial cast + 3 Echoes = 4 post-mitigation hits per 5s cooldown cycle (NEVER scale single-hit size!).
        sup_echo_hit_mult *= 4.0
    if has_zarokhs_revolt and sp.is_spell and sp.cooldown_s <= 0:
        # Conservative baseline: 1 initial (1.0x) + 3 seals (0.8x each) = 3.4x post-mitigation hits per 10s CD cycle.
        sup_echo_hit_mult *= 1.0 + min(5, 3) * 0.80
    if has_uhtreds_rite and stats.has_mana_flask_equipped:
        # Overflowing Chalice / Mana Flask buff (`Efficiency_I.txt:126`): +20% MANA Cost Efficiency only.
        _mana_cost_eff_pct += 20.0
        if not converts_to_life:
            cost_eff_pct += 20.0
    if has_innocences_ambition and sp.is_projectile and stats.has_external_ignite_source:
        # Added Fire (20, 30) vs Ignited targets ONLY when an external Ignite source exists; downside: cannot Ignite.
        b_min_l[2] += 20.0 * ad_scale
        b_max_l[2] += 30.0 * ad_scale
    if has_darktongues_reproach and stats.has_external_pin_source:
        # Triggered Bone Spire Lv1-20 table lookup (phys AoE spell) ONLY when an external Pin source exists.
        for _se_dt in sup_effects:
            if _se_dt.lineage_mechanic == "darktongues_reproach" and _se_dt.lv_table:
                _row_bs = _se_dt.lv_table.get(min(20, max(1, eff_lv))) or _se_dt.lv_table.get(20)
                if isinstance(_row_bs, Mapping):
                    b_min_l[0] += float(_row_bs.get("phys_min", 0.0)) * 0.25
                    b_max_l[0] += float(_row_bs.get("phys_max", 0.0)) * 0.25
                break

    return _SkillHitTemplate(
        sp=sp,
        sup_effects=sup_effects,
        ad_scale=ad_scale,
        row_mana=row.mana,
        b_min=tuple(b_min_l),  # type: ignore[arg-type]
        b_max=tuple(b_max_l),  # type: ignore[arg-type]
        gain_all=(g_phys, g_cold, g_fire, g_light, g_chaos),
        gain_from_type=gain_from_type,
        embitter=embitter,
        converts_to_life=converts_to_life,
        base_global_more=global_more,
        base_more_as=more_as_sup,
        base_inc_as_sup=inc_as_sup,
        base_cost_mult=cost_mult,
        base_more_cost=more_cost,
        base_cost_eff_denom=max(0.10, 1.0 + cost_eff_pct / 100.0),
        eb_mult=2.0 if stats.eldritch_battery else 1.0,
        atalui_rate=atalui_rate,
        atalui_cap=atalui_cap,
        karui_pct=stats.added_phys_pct_of_life_cost if sp.is_attack else 0.0,
        base_g_inc=g_inc,
        base_inc_by_type=inc_by_type,
        base_more_by_type=(m_phys, m_cold, m_fire, m_light, m_chaos),
        max_more_by_type={"physical": max_m_phys, "cold": 1.0, "fire": 1.0, "lightning": 1.0, "chaos": 1.0},
        global_conv=global_conv,
        skill_conv=scv,
        base_inc_spd=base_inc_spd,
        sup_more_crit=sup_more_crit,
        sup_crit_dmg_inc=sup_crit_dmg_inc,
        base_crit_raw=base_crit_raw,
        base_crit_dmg_bonus=base_cdb,
        inev=bool(stats.inevitable_attack_crits and sp.is_attack),
        pen_e=(_s("pen_ele") + _s("ele_pen_all")) / 100.0 + sup_pen_ele_res,
        pen_cold=(_s("pen_cold") + _s("cold_pen")) / 100.0,
        pen_fire=(_s("pen_fire") + _s("fire_pen")) / 100.0,
        pen_light=(_s("pen_light") + _s("light_pen")) / 100.0,
        has_open_wound=has_open_wound,
        has_invert_emp=has_invert_emp,
        has_rbm_as=has_rbm_as,
        cond_more_flags=tuple(cond_more_l),
        burgeon_per_s=burg_per_s,
        burgeon_cap=burg_cap,
        exec_self_ll_more=exec_self_ll_more,
        conv_rows=conv_rows,
        retained_tuple=retained_tuple,
        gain_from_type_mat=gain_from_type_mat,
        has_gft=has_gft,
        max_m_phys=max_m_phys,
        has_medved=has_medved,
        has_atziri_imp=has_atziri_imp,
        has_uruk=has_uruk,
        has_bhatair=has_bhatair,
        has_proto17=has_proto17,
        has_garukhan=has_garukhan,
        war_banner_atk_more=wb_atk_more,
        inc_as_surrounded=t("inc_as_while_surrounded", 0.0) / 100.0,
        crit_chance_inc_sum=(
            t("crit_chance_inc", 0.0)
            + g("crit_chance_inc", 0.0)
            + sup_inc_crit_chance_pct
            + (
                t("spell_crit_chance_inc", 0.0) + g("spell_crit_chance_inc", 0.0)
                if sp.is_spell
                else t("attack_crit_chance_inc", 0.0) + g("attack_crit_chance_inc", 0.0)
            )
        ),
        inc_empowered_sum=t("inc_empowered", 0.0) + g("inc_empowered", 0.0),
        inc_atk_moving=t("inc_atk_while_moving", 0.0),
        inc_dmg_maimed=t("inc_dmg_vs_maimed", 0.0),
        inc_atk_surrounded_sum=t("inc_atk_while_surrounded", 0.0) + g("inc_atk_while_surrounded", 0.0),
        inc_atk_full_life=t("inc_atk_full_life", 0.0),
        inc_atk_low_life=t("inc_atk_low_life", 0.0),
        inc_dmg_recent_crit_8s_sum=t("inc_dmg_recent_crit_8s", 0.0) + g("inc_dmg_recent_crit_8s", 0.0),
        inc_phys_per_10_rage=t("inc_phys_per_10_rage", 0.0),
        fire_dmg_pct_per_rage=t("fire_dmg_pct_per_rage", 0.0),
        presence_enemy_fire_res=g("presence_enemy_fire_res", 0.0),
        wither_mag_inc=t("wither_mag_inc", 0.0),
        wither_chaos_hit_taken=t("wither_chaos_hit_taken", 0.0),
        cannot_reroll_crit=g("cannot_reroll_crit", 0.0),
        has_arakaali_lust=has_arakaali_lust,
        has_arbiters_ignition=has_arbiters_ignition,
        has_atziris_allure=has_atziris_allure,
        has_darktongues_reproach=has_darktongues_reproach,
        has_eshs_prowess=has_eshs_prowess,
        has_innocences_ambition=has_innocences_ambition,
        has_khatals_rejuvenation=has_khatals_rejuvenation,
        has_ngamahus_fire=has_ngamahus_fire,
        has_paquates_pact=has_paquates_pact,
        has_seviras_devotion=has_seviras_devotion,
        has_seviras_malice=has_seviras_malice,
        has_styrns_ferocity=has_styrns_ferocity,
        has_styrns_mountain=has_styrns_mountain,
        has_uhtreds_constellation=has_uhtreds_constellation,
        has_uhtreds_rite=has_uhtreds_rite,
        has_vruuns_inevitability=has_vruuns_inevitability,
        has_zarokhs_refrain=has_zarokhs_refrain,
        has_zarokhs_revolt=has_zarokhs_revolt,
        has_ailiths_chimes=has_ailiths_chimes,
        eff_gem_lv=eff_lv,
        prim_hit_mods=prim_hit_mods,
        cannot_ignite=_cannot_ignite,
        cannot_pin=_cannot_pin,
        enemy_res_delta=tuple(sorted(_enemy_res_delta.items())),
        ignore_enemy_res=frozenset(_ignore_enemy_res),
        enemy_res_lowest=_enemy_res_lowest,
        pen_floor=_pen_floor,
        enemy_dmg_taken_inc_pct=_enemy_dmg_taken_inc_pct,
        set_base_weapon_crit=_set_base_weapon_crit,
        poison_faster_per_rage=_poison_faster_per_rage,
        cast_speed_to_proj_speed_pct=_cast_spd_to_proj_spd_pct,
        sevira_blood_nova_min=_sevira_bn_min,
        sevira_blood_nova_max=_sevira_bn_max,
        has_empowered_source=has_emp_src,
        no_ele_dmg=no_ele_dmg,
        no_chaos_dmg=no_chaos_dmg,
        more_freeze_buildup=more_freeze_buildup,
        phys_life_leech_pct=sup_phys_life_leech_pct,
        self_cb_life_pct_on_hit=self_cb_life_pct_on_hit,
        shade_explosion_on_death=shade_exp_on_death,
        base_mana_cost_eff_denom=max(0.10, 1.0 + _mana_cost_eff_pct / 100.0),
        base_life_cost_eff_denom=max(0.10, 1.0 + _life_cost_eff_pct / 100.0),
        base_mana_cost_inc_mult=_mana_cost_inc_mult,
        base_life_cost_inc_mult=_life_cost_inc_mult,
        hybrid_life_cost_frac=_hybrid_life_cost_frac,
        has_oisins_oath=_has_oisins_oath_skill,
        lucky_hits_while_surrounded=lucky_hits_while_surrounded,
        usable_without_mana_while_surrounded=usable_without_mana_while_surrounded,
        acc_while_surrounded=t("acc_while_surrounded", 0.0) + g("acc_while_surrounded", 0.0),
        cold_pen_vs_frozen=_cold_pen_vs_frz,
        bleed_faster_pct=_bleed_faster,
        inc_dmg_vs_immobilised=stats.inc_dmg_vs_immobilised,
        immobilise_threshold_pct=_immob_thr,
        cursed_enemies_inc_dmg_taken=_s("cursed_enemies_inc_dmg_taken"),
        more_vs_bleeding=sup_more_vs_bleeding,
        more_bleed_magnitude=sup_more_bleed_mag,
        consume_frenzy_more_speed=sup_consume_fc_more_spd,
        cannot_generate_frenzy=sup_cannot_gen_fc,
        cannot_inflict_bleeding=sup_cannot_inflict_bleed,
        cannot_inflict_ele_ailments=sup_cannot_inflict_ele_ail,
        combo_builder_more_per_combo=sup_combo_more_per,
        combo_builder_max_stacks=sup_combo_max_stacks,
        rising_tempest_more_per_type=sup_rt_more_per_type,
        aftershock_chance=sup_aftershock_ch,
        ancestral_boost_cd_s=sup_anc_cd,
        ancestral_boost_more_dmg=sup_anc_more,
        cannot_crit=sup_cannot_crit,
        cannot_shock=_cannot_shock,
        cannot_poison=sup_cannot_poison,
        more_hit_dmg=sup_more_hit_dmg,
        more_dot_dmg=sup_more_dot_dmg,
        more_ignite_mag=sup_more_ignite_mag,
        more_poison_mag=sup_more_poison_mag,
        more_ailment_mag=sup_more_ailment_mag,
        more_shock_mag=sup_more_shock_mag,
        inc_shock_mag=sup_inc_shock_mag,
        poison_chance_pct=sup_poison_chance_pct,
        echo_hit_mult=sup_echo_hit_mult,
        armour_break_applies_to_cold=sup_ab_cold,
        armour_break_applies_to_lightning=sup_ab_light,
        break_armour_pct_on_freeze_or_electrocute=sup_ab_freeze_elec_pct,
        chaos_armour_break_pct=sup_chaos_ab_pct,
        more_armour_break=sup_more_ab,
        cannot_break_armour=sup_cannot_ab,
        exploit_weakness_more_dmg=sup_exploit_weakness_more,
        can_only_damage_low_life=sup_only_low_life,
        sacrifice_life_pct_on_use=sup_sacrifice_life_pct,
        extra_es_cost_pct_of_mana=sup_extra_es_cost_pct,
        ward_cost_flat=sup_ward_cost_flat,
        ward_cost_pct_of_cost=sup_ward_cost_pct,
        ward_cost_max_pct=sup_ward_cost_max_pct,
        added_phys_pct_ward_cost=sup_added_phys_ward,
        added_cold_pct_ward_cost=sup_added_cold_ward,
        scouring_flame_ignite_mag=sup_scouring_flame_ign,
        phys_mana_leech_pct=sup_phys_mana_leech_pct,
        has_sins_lament=has_sins_lament,
        has_solerais_spite=has_solerais_spite,
        has_eonyrs_thunder=has_eonyrs_thunder,
        has_lundaras_gale=has_lundaras_gale,
        lundara_avg_phys=lundara_avg_phys,
        lundara_interval_s=lundara_interval_s,
        cadence_lockout_s=sup_cadence_lockout_s,
        cadence_max_stacks=sup_cadence_max_stacks,
        unusable_until_moved_m=sup_unusable_moved_m,
        more_attack_per_ele_ailment=sup_more_atk_per_ele_ail,
        stoicism_more_per_s=sup_stoicism_per_s,
        stoicism_more_cap=sup_stoicism_cap,
        dauntless_req_s=sup_dauntless_req_s,
        dauntless_per_250ms=sup_dauntless_per_250ms,
        dauntless_cap=sup_dauntless_cap,
        clash_more_vs_higher=sup_clash_hi,
        clash_more_vs_lower=sup_clash_lo,
        retaliate_more_atk_dmg=sup_retaliate_more,
        more_spell_dmg_above_90pct_mana=sup_zenith_more,
        overpowering_fury_extra_phys=sup_overpower_phys,
        bleed_duration_inc=sup_bleed_dur_inc,
        more_accuracy=sup_more_acc,
        extra_projectiles=sup_extra_proj,
        extra_chains=sup_extra_chains,
        projectiles_fork=sup_fork,
        unleash_max_seals=sup_unleash_seals,
        unleash_seal_interval_cast_mult=sup_unleash_int_mult,
        unleash_repeat_dmg_mult=sup_unleash_rep_dmg,
        unleash_repeats_per_seal=sup_unleash_rep_per_seal,
        pursuit_more_melee=sup_pursuit_more_melee,
        pursuit_window_s=sup_pursuit_window_s,
        retreat_more_proj=sup_retreat_more_proj,
        retreat_window_s=sup_retreat_window_s,
    )


def _resolve_trigger_meta_mults(stats: ResolvedWeaponSetStats, eq: EquippedSkill) -> tuple[float, float]:
    """Return ``(dmg_mult, cost_mult)`` from at most the single hosting trigger meta skill for ``eq``."""
    if eq.trigger_parent:
        return (
            float(stats.trigger_meta_dmg_mults.get(eq.trigger_parent, 1.0)),
            float(stats.trigger_meta_cost_mults.get(eq.trigger_parent, 1.0)),
        )
    if stats.trigger_meta_dmg_mults:
        host = next(iter(stats.trigger_meta_dmg_mults))
        return (
            float(stats.trigger_meta_dmg_mults.get(host, 1.0)),
            float(stats.trigger_meta_cost_mults.get(host, 1.0)),
        )
    return (float(stats.trigger_child_dmg_mult), float(stats.trigger_child_cost_mult))


def _evaluate_template_hit(
    tpl: _SkillHitTemplate,
    stats: ResolvedWeaponSetStats,
    eq: EquippedSkill,
    monster: mech.MonsterProfile,
    *,
    context: CombatContext = "boss",
    rage: float = 0.0,
    rage_effect_mult: float = 1.0,
    frenzy_charges: int = 0,
    charge_reg_speed_inc: float = 0.0,
    wither_stacks: int = 0,
    archon_active: bool = False,
    empowered_extra_fire: float = 0.0,
    extra_fire_gain: float = 0.0,
    vampiric_boost: bool = False,
    freezing_mark_active: bool = False,
    ice_bite_extra_cold: float = 0.0,
    jagged_shards: float = 0.0,
    jagged_flat_phys: tuple[float, float] = (3.0, 4.0),
    purple_flames: float = 0.0,
    purple_flame_extra_chaos_per_stack: float = 0.07,
    enemy_low_life: bool = False,
    enemy_bleeding: bool = False,
    enemy_frozen: bool = False,
    enemy_maimed: bool = False,
    enemy_armour_broken: bool = False,
    enemy_weakness: bool = False,
    enemy_shocked_mult: float = 1.0,
    moving: bool = False,
    surrounded: bool = False,
    channel_s: float = 0.0,
    attrition_more: float = 1.0,
    war_banner_active: bool = False,
    meginord_ready: bool = True,
    rageforged_has_rage: bool = True,
    combo_consumed: bool = False,
    extracted_impale_phys: float = 0.0,
    cannot_be_evaded: bool = False,
    rage_below_max_override: bool | None = None,
    self_low_life: bool = False,
    ambush_more: float = 1.0,
    grim_crit_inc: float = 0.0,
    ad_pct_override: float | None = None,
    is_ambush: bool = False,
    uruk_breaks: int = 0,
    poison_stacks: float | None = None,
    combo_stacks: int = 0,
    recent_ele_skill_types: int = 0,
    ancestral_boost: bool = False,
    enemy_cursed: bool = False,
    enemy_armour_reduction_flat: float = 0.0,
    enemy_ele_res_delta: float = 0.0,
    enemy_chaos_res_delta: float = 0.0,
    crit_weakness_stacks: float = 0.0,
    crit_weakness_mag_mult: float = 1.0,
    use_clear_defy_lucky_prob: bool = False,
    enemy_chilled: bool = False,
    enemy_ignited: bool = False,
    enemy_electrocuted: bool = False,
    triggered_by_meta: bool = False,
    stoicism_s: float | None = None,
    stationary_s: float = 2.0,
    above_90pct_mana: bool = True,
    player_has_stun_buildup: bool | None = None,
    enemy_higher_life_pct: bool | None = None,
    enemy_heavy_stunned: bool = False,
    banner_exposure_pct: float = 0.0,
    recent_proj_attack_hit: bool = False,
    recent_melee_attack_hit: bool = False,
    molten_gold_active: bool = False,
) -> HitBreakdown:
    sp, ld = tpl.sp, stats.loadout
    rb_below = rage_below_max_override if rage_below_max_override is not None else (rage < stats.max_rage - 1e-6)

    med_stacks = float(int(rage) // 5) if (tpl.has_medved and rage >= 5.0) else 0.0

    inc_spd = (
        tpl.base_inc_spd
        + (0.05 * med_stacks)
        + (tpl.has_rbm_as if rb_below else 0.0)
        + (0.25 if war_banner_active and sp.is_attack else 0.0)
        + (charge_reg_speed_inc if frenzy_charges >= 1 else 0.0)
        + (tpl.inc_as_surrounded if surrounded else 0.0)
    )
    total_spd = max(0.25, (1.0 + inc_spd) * tpl.base_more_as)
    if frenzy_charges > 0 and tpl.consume_frenzy_more_speed > 0.0:
        total_spd *= 1.0 + tpl.consume_frenzy_more_speed
    eff_spd = total_spd * (sp.dw_as_mult if ld.is_dual_wield else 1.0)
    if sp.attack_time_override_s is not None:
        atk_time = sp.attack_time_override_s / total_spd
    elif sp.cast_time_s > 0.0 and not sp.is_attack:
        _cast_add = stats.spell_total_cast_time_add_s
        if tpl.prim_hit_mods is not None:
            _cast_add = max(_cast_add, float(tpl.prim_hit_mods.get("spell_total_cast_time_add_s", 0.0) or 0.0))
        atk_time = sp.cast_time_s / total_spd + max(0.0, _cast_add)
    else:
        atk_time = mech.attack_time_s(max(0.5, ld.weapon_aps), sp.base_as_mult, 0.0, eff_spd)
        if eq.primed and sp.primed_as_mult != 1.0:
            atk_time /= sp.primed_as_mult
        if sp.additional_attack_time_s > 0.0:
            atk_time += sp.additional_attack_time_s
    # Hard sustained-speed downsides: Cadence (10s lockout after 6 uses in 4s) & Hit and Run (10m move req).
    if tpl.cadence_lockout_s > 0.0 and atk_time > 0.0:
        _burst_t = float(max(1, tpl.cadence_max_stacks)) * atk_time
        if _burst_t <= 4.0 + 1e-9:
            atk_time = (_burst_t + tpl.cadence_lockout_s) / float(max(1, tpl.cadence_max_stacks))
    if tpl.unusable_until_moved_m > 0.0:
        _move_spd_mps = 4.0 * max(0.5, 1.0 + stats.move_speed_pct / 100.0)
        atk_time = max(atk_time, tpl.unusable_until_moved_m / _move_spd_mps)

    _common_cost = tpl.row_mana * tpl.base_cost_mult * tpl.base_more_cost * (eff_spd if sp.is_cost_per_second else 1.0)
    if tpl.converts_to_life:
        life_cost = _common_cost * tpl.base_life_cost_inc_mult / tpl.base_life_cost_eff_denom
        mana_cost = 0.0
    elif tpl.hybrid_life_cost_frac > 0.0:
        _hf = tpl.hybrid_life_cost_frac
        mana_cost = (
            _common_cost * (1.0 - _hf) * tpl.base_mana_cost_inc_mult / tpl.base_mana_cost_eff_denom * tpl.eb_mult
        )
        life_cost = _common_cost * _hf * tpl.base_life_cost_inc_mult / tpl.base_life_cost_eff_denom
    else:
        mana_cost = _common_cost * tpl.base_mana_cost_inc_mult / tpl.base_mana_cost_eff_denom * tpl.eb_mult
        life_cost = 0.0
    if med_stacks > 0.0:
        life_cost += stats.max_life * 0.01 * med_stacks
    if tpl.has_atziri_imp:
        life_cost += stats.max_life * 0.25
        mana_cost += stats.max_mana * 0.25
    # PR 4: Rathpith Globe (7% max Life on Non-Channelling Spells), The Covenant (+100% mana cost as extra Life cost),
    # and Crown of Thorns (flat Life cost on skill use).
    _extra_ml_cost_pct = (
        float(tpl.prim_hit_mods.get("extra_max_life_cost_pct", 0.0) or 0.0) if tpl.prim_hit_mods else 0.0
    )
    if stats.has_rathpith_globe and _extra_ml_cost_pct <= 0.0:
        _extra_ml_cost_pct = 7.0
    if _extra_ml_cost_pct > 0.0 and sp.is_spell and not sp.is_channel:
        life_cost += stats.max_life * (_extra_ml_cost_pct / 100.0)
    if tpl.prim_hit_mods is not None:
        _ex_lc_mana_pct = float(tpl.prim_hit_mods.get("extra_life_cost_pct_mana", 0.0) or 0.0)
        if _ex_lc_mana_pct > 0.0 and mana_cost > 0.0:
            life_cost += mana_cost * (_ex_lc_mana_pct / 100.0)
        _flat_lc_use = float(tpl.prim_hit_mods.get("life_cost_on_skill_use", 0.0) or 0.0)
        if _flat_lc_use > 0.0:
            life_cost += _flat_lc_use
    # Apply Paquate's Pact (Warcry-only) & Sevira's Devotion (CD-gated) life costs BEFORE ka_flat & Atalui's Bloodletting.
    if tpl.has_paquates_pact and sp.is_warcry:
        # Upfront Life cost = min(0.30, 0.10 * recent_uses_4s) * max_life (conservative 1 use = 10%).
        life_cost += stats.max_life * 0.10
    _sevira_cd_scale = 0.0
    if tpl.has_seviras_devotion and sp.is_attack:
        _aps_sd = 1.0 / max(0.05, atk_time)
        _sevira_cd_scale = 1.0 / max(1.0, 4.0 * max(0.5, _aps_sd))
        life_cost += 0.25 * stats.max_life * _sevira_cd_scale
    if tpl.sacrifice_life_pct_on_use > 0.0:
        life_cost += stats.max_life * tpl.sacrifice_life_pct_on_use
    # Fluke / Ixchel's Torment on hosting trigger meta gem: cost recovery on triggered child skills (single-meta scoped).
    _is_meta_child = bool(triggered_by_meta or eq.role == "triggered")
    _tr_dmg_m, _tr_cost_m = (
        _resolve_trigger_meta_mults(stats, eq) if (_is_meta_child and not sp.is_triggered) else (1.0, 1.0)
    )
    if _tr_cost_m != 1.0:
        mana_cost *= _tr_cost_m
        life_cost *= _tr_cost_m
    # Derange: +100% of Mana cost as actual Energy Shield cost (NO invented mana surcharge or fake life cost!).
    es_cost = (
        (mana_cost * tpl.extra_es_cost_pct_of_mana)
        if (tpl.extra_es_cost_pct_of_mana > 0.0 and mana_cost > 0.0)
        else 0.0
    )
    # Runic Ward cost (Scouring Flame, Olroth's Conviction/Hubris, Runic Infusion/Extraction).
    ward_cost = (
        tpl.ward_cost_flat
        + (mana_cost + life_cost) * tpl.ward_cost_pct_of_cost
        + stats.max_ward * tpl.ward_cost_max_pct
    )
    ward_payable = (ward_cost <= 0.0) or (stats.max_ward >= ward_cost - 1e-9)

    if (sp.base_deals_no_damage and ad_pct_override is None and sp.name != "Sandblast") or (
        tpl.can_only_damage_low_life and not enemy_low_life
    ):
        return HitBreakdown(
            eq.name,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            0.0,
            1.0,
            1.0,
            atk_time,
            mana_cost,
            life_cost,
            sp.is_cost_per_second,
            stats.phys_hits_lucky,
            stats.ele_to_chaos_100,
            es_cost,
            ward_cost,
        )

    j_lo = (jagged_shards * jagged_flat_phys[0] * tpl.ad_scale) if (sp.is_melee and jagged_shards > 0.0) else 0.0
    j_hi = (jagged_shards * jagged_flat_phys[1] * tpl.ad_scale) if (sp.is_melee and jagged_shards > 0.0) else 0.0
    ab_lo = (
        (stats.abyssus_phys_min_per_rage * rage * tpl.ad_scale)
        if (stats.has_abyssus and sp.is_melee and rage > 0.0)
        else 0.0
    )
    ab_hi = (
        (stats.abyssus_phys_max_per_rage * rage * tpl.ad_scale)
        if (stats.has_abyssus and sp.is_melee and rage > 0.0)
        else 0.0
    )
    # Priority-1 `49874 Karui Artefacts`: Attacks gain added Physical damage equal to 15% of their Life Cost.
    ka_flat = ((tpl.karui_pct / 100.0) * life_cost * tpl.ad_scale) if (tpl.karui_pct > 0.0 and life_cost > 0.0) else 0.0
    # Sevira's Devotion Blood Nova phys hit contribution (4s CD amortized).
    sd_lo = tpl.sevira_blood_nova_min * _sevira_cd_scale if _sevira_cd_scale > 0.0 else 0.0
    sd_hi = tpl.sevira_blood_nova_max * _sevira_cd_scale if _sevira_cd_scale > 0.0 else 0.0
    # Olroth's Hubris / Runic Infusion: added flat phys & cold equal to % of Runic Ward cost (ONLY when Ward is available!).
    _ward_add_phys = (
        (ward_cost * tpl.added_phys_pct_ward_cost * tpl.ad_scale)
        if (ward_payable and ward_cost > 0.0 and tpl.added_phys_pct_ward_cost > 0.0)
        else 0.0
    )
    _ward_add_cold = (
        (ward_cost * tpl.added_cold_pct_ward_cost * tpl.ad_scale)
        if (ward_payable and ward_cost > 0.0 and tpl.added_cold_pct_ward_cost > 0.0)
        else 0.0
    )
    # In mech.DAMAGE_TYPES order: (0=physical, 1=fire, 2=cold, 3=lightning, 4=chaos)
    b0_lo = tpl.b_min[0] + j_lo + ab_lo + ka_flat + sd_lo + _ward_add_phys
    b0_hi = max(b0_lo, tpl.b_max[0] + j_hi + ab_hi + ka_flat + sd_hi + _ward_add_phys)
    _sin_c_lo = 40.0 if (tpl.has_sins_lament and sp.is_projectile and enemy_frozen and context != "boss") else 0.0
    _sin_c_hi = 60.0 if _sin_c_lo > 0.0 else 0.0
    b_min_t = (b0_lo, tpl.b_min[2], tpl.b_min[1] + _sin_c_lo + _ward_add_cold, tpl.b_min[3], tpl.b_min[4])
    b_max_t = (b0_hi, tpl.b_max[2], tpl.b_max[1] + _sin_c_hi + _ward_add_cold, tpl.b_max[3], tpl.b_max[4])

    phys_t_uruk = (0.05 * min(4, max(0, uruk_breaks))) if (enemy_armour_broken and tpl.has_uruk) else 0.0
    bhatair_cold = (0.01 * float(int(rage) // 2)) if (tpl.has_bhatair and enemy_frozen and rage >= 2.0) else 0.0
    ga_p = (
        tpl.gain_all[0]
        + (
            min(tpl.atalui_cap, tpl.atalui_rate * (life_cost / 20.0))
            if (tpl.atalui_rate > 0.0 and life_cost > 0.0)
            else 0.0
        )
        + (tpl.overpowering_fury_extra_phys if enemy_heavy_stunned else 0.0)
    )
    ga_c = tpl.gain_all[1] + ice_bite_extra_cold + (0.30 if freezing_mark_active else 0.0) + bhatair_cold
    ga_f = tpl.gain_all[2] + empowered_extra_fire + extra_fire_gain
    ga_l = tpl.gain_all[3]
    ga_ch = tpl.gain_all[4] + purple_flames * purple_flame_extra_chaos_per_stack

    if tpl.embitter:
        ga_c += ga_p + ga_f + ga_l + ga_ch
        ga_p = ga_f = ga_l = ga_ch = 0.0
    if stats.ele_to_chaos_100:
        ga_ch += ga_c + ga_f + ga_l
        ga_c = ga_f = ga_l = 0.0
    ga_t = (ga_p, ga_f, ga_c, ga_l, ga_ch)

    global_more = tpl.base_global_more * attrition_more * ambush_more
    # Fluke / Ixchel's Torment on hosting trigger meta gem: randomized damage EV (1.10x) on triggered child skills.
    if _tr_dmg_m != 1.0:
        global_more *= _tr_dmg_m
    if recent_proj_attack_hit and tpl.pursuit_more_melee > 0.0:
        global_more *= 1.0 + tpl.pursuit_more_melee
    if recent_melee_attack_hit and tpl.retreat_more_proj > 0.0:
        global_more *= 1.0 + tpl.retreat_more_proj
    if tpl.more_attack_per_ele_ailment > 0.0 and sp.is_attack:
        # Elemental Confluence: counts ALL 5 Elemental Ailments (Ignite, Chill, Freeze, Shock, Electrocute).
        _ea_cnt = (
            int(enemy_ignited)
            + int(enemy_chilled)
            + int(enemy_frozen)
            + int(enemy_shocked_mult > 1.0)
            + int(enemy_electrocuted)
        )
        if _ea_cnt > 0:
            global_more *= 1.0 + tpl.more_attack_per_ele_ailment * float(_ea_cnt)
    if tpl.stoicism_more_per_s > 0.0 and not (sp.is_travel and not sp.moves_while_using):
        _st_t = 4.0 if stoicism_s is None else max(0.0, float(stoicism_s))
        if _st_t > 0.0:
            global_more *= 1.0 + min(tpl.stoicism_more_cap, tpl.stoicism_more_per_s * _st_t)
    if tpl.dauntless_cap > 0.0:
        if moving or sp.is_travel or stationary_s < tpl.dauntless_req_s - 1e-9:
            global_more = 0.0
        else:
            global_more *= 1.0 + min(tpl.dauntless_cap, tpl.dauntless_per_250ms * (stationary_s / 0.25))
    if tpl.clash_more_vs_higher != 0.0 and sp.is_melee:
        _e_hi = (
            enemy_higher_life_pct if enemy_higher_life_pct is not None else bool(self_low_life and not enemy_low_life)
        )
        global_more *= max(0.0, 1.0 + (tpl.clash_more_vs_higher if _e_hi else tpl.clash_more_vs_lower))
    if tpl.retaliate_more_atk_dmg > 0.0 and sp.is_attack and not stats.cannot_be_stunned:
        _ret_up = (1.0 if player_has_stun_buildup else 0.0) if player_has_stun_buildup is not None else 0.25
        global_more *= 1.0 + tpl.retaliate_more_atk_dmg * _ret_up
    if tpl.exploit_weakness_more_dmg > 0.0 and enemy_armour_broken:
        global_more *= 1.0 + tpl.exploit_weakness_more_dmg
    if tpl.more_spell_dmg_above_90pct_mana > 0.0 and sp.is_spell and above_90pct_mana:
        global_more *= 1.0 + tpl.more_spell_dmg_above_90pct_mana
    if tpl.has_solerais_spite and sp.is_spell and (enemy_ignited or stats.has_external_ignite_source):
        # Solerai's Spite: consumes/triggers Solar Orb (1.0s CD, 3 charges, 5s dur) vs Ignited enemies.
        global_more *= 1.15
    if enemy_bleeding and tpl.more_vs_bleeding > 0.0:
        global_more *= 1.0 + tpl.more_vs_bleeding
    if combo_stacks > 0 and tpl.combo_builder_more_per_combo > 0.0:
        global_more *= 1.0 + tpl.combo_builder_more_per_combo * min(tpl.combo_builder_max_stacks, combo_stacks)
    if tpl.aftershock_chance > 0.0:
        global_more *= 1.0 + min(1.0, tpl.aftershock_chance)
    if ancestral_boost and tpl.ancestral_boost_more_dmg > 0.0:
        global_more *= 1.0 + tpl.ancestral_boost_more_dmg
    if stats.lead_the_crusade_mode == "surrounded" and surrounded:
        global_more *= 1.15
    if self_low_life and tpl.exec_self_ll_more > 1.0:
        global_more *= tpl.exec_self_ll_more
    eff_chan_s = 0.0 if channel_s < 0.0 else (channel_s if channel_s > 0.0 else eq.channel_s)
    if tpl.burgeon_per_s > 0.0 and eff_chan_s > 0.0:
        global_more *= 1.0 + min(tpl.burgeon_cap, tpl.burgeon_per_s * eff_chan_s)
    if tpl.cond_more_flags:
        c_bools = (moving, enemy_low_life, rageforged_has_rage, meginord_ready, combo_consumed, enemy_frozen)
        for ci_idx, cm_val in tpl.cond_more_flags:
            if c_bools[ci_idx]:
                global_more *= cm_val
    if war_banner_active and sp.is_attack:
        global_more *= tpl.war_banner_atk_more
    # Wave 16b / v18 bespoke Lineage runtime modifiers in hit evaluation.
    if tpl.has_arakaali_lust:
        # 8% more Hit damage per active Poison stack on enemy (up to 40% at 5 stacks).
        _act_ps = stats.poison_stacks if poison_stacks is None else float(poison_stacks)
        if _act_ps > 0.0:
            global_more *= 1.0 + min(0.40, 0.08 * _act_ps)
    if tpl.has_ngamahus_fire and sp.is_spell and stats.max_endurance_charges > 0 and stats.has_endurance_charge_gen:
        # Fail closed unless build has max_endurance > 0 AND an Endurance Charge generator.
        global_more *= 1.30
    if tpl.has_uhtreds_rite and stats.has_life_flask_equipped:
        # Life Flask used in past 8s: 1.20x more dmg with realistic uptime (0.65 boss, 1.0 clear).
        _uf_up = 0.65 if context == "boss" else 1.0
        global_more *= 1.0 + 0.20 * _uf_up
    if tpl.has_uhtreds_constellation and sp.cooldown_s > 0.0 and stats.n_distinct_cd_skills > 0:
        global_more *= 1.0 + 0.08 * min(4, stats.n_distinct_cd_skills)
    if tpl.has_styrns_mountain and sp.is_melee and stats.has_shield:
        _base_blk = float(getattr(ld, "shield_block", 0.0) or 0.0)
        _blk_frac = (
            0.0
            if stats.cannot_block
            else min(
                0.75,
                max(
                    0.0,
                    _base_blk
                    * max(
                        0.0,
                        1.0 + (stats.tree_stats.get("inc_block", 0.0) + stats.gear_stats.get("inc_block", 0.0)) / 100.0,
                    )
                    + (stats.tree_stats.get("block_pct", 0.0) + stats.gear_stats.get("block_pct", 0.0)),
                ),
            )
            / 100.0
        )
        global_more *= 1.0 + 0.20 * min(1.0, _blk_frac)

    _less_rage_m = max(0.0, 1.0 - stats.less_rage_effect_pct / 100.0)
    if tpl.prim_hit_mods is not None and float(tpl.prim_hit_mods.get("less_rage_effect_pct", 0.0) or 0.0) > 0.0:
        _less_rage_m = min(_less_rage_m, max(0.0, 1.0 - float(tpl.prim_hit_mods["less_rage_effect_pct"]) / 100.0))
    eff_rage = mech.effective_rage(rage, rage_effect_mult * _less_rage_m) if sp.is_attack else 0
    if eff_rage > 0:
        global_more *= 1.0 + 0.01 * eff_rage

    archon_m = 1.20 if (archon_active and context == "boss") else 1.0
    vamp_phys_m = 1.30 if vampiric_boost else 1.0
    rt_m = (
        1.0 + tpl.rising_tempest_more_per_type * min(3, max(0, int(recent_ele_skill_types)))
        if (recent_ele_skill_types > 0 and tpl.rising_tempest_more_per_type > 0.0)
        else 1.0
    )
    more_t = (
        tpl.base_more_by_type[0] * archon_m * vamp_phys_m,
        tpl.base_more_by_type[2] * rt_m,
        tpl.base_more_by_type[1] * rt_m,
        tpl.base_more_by_type[3] * rt_m,
        tpl.base_more_by_type[4] * archon_m,
    )

    acc_eff = (
        stats.accuracy * (1.50 if (war_banner_active and sp.is_attack) else 1.0) * max(0.10, 1.0 + tpl.more_accuracy)
    )
    if surrounded and tpl.acc_while_surrounded != 0.0:
        _base_acc_d = max(0.01, 1.0 + stats.acc_inc_pct / 100.0)
        _surr_acc_n = max(0.0, 1.0 + (stats.acc_inc_pct + tpl.acc_while_surrounded) / 100.0)
        acc_eff *= _surr_acc_n / _base_acc_d
    hit_ch = 1.0 if (cannot_be_evaded or not sp.is_attack) else mech.player_hit_chance(acc_eff, monster.evasion)
    _phm = tpl.prim_hit_mods
    _cm = _phm["crit_mods"] if _phm is not None else None
    if stats.resolute_technique or tpl.cannot_crit:
        crit_exp = mech.CritExpectation(0.0, 1.0, 1.0, 0)
    else:
        proto_crit_inc = (20.0 * float(int(rage) // 5)) if (tpl.has_proto17 and rage >= 5.0) else 0.0
        ambush_crit_inc = float(stats.gear_stats.get("cc_ambush", 0.0) or 0.0) if is_ambush else 0.0
        eff_grim_crit = grim_crit_inc + proto_crit_inc + ambush_crit_inc
        if _cm is not None and _cm.get("cannot_crit"):
            raw_cr = 0.0
        elif _cm is not None and _cm.get("always_crit"):
            raw_cr = 1.0
        elif _cm is not None and _cm.get("set_crit_chance") is not None:
            raw_cr = max(0.0, min(1.0, float(_cm["set_crit_chance"]) / 100.0))
        elif eff_grim_crit > 0.0:
            _bcr_pct = (
                sp.base_crit_pct
                if sp.base_crit_pct is not None
                else (tpl.set_base_weapon_crit if tpl.set_base_weapon_crit is not None else max(5.0, ld.weapon_crit))
            )
            base_cr = _bcr_pct / 100.0
            raw_cr = min(1.0, base_cr * (1.0 + (tpl.crit_chance_inc_sum + eff_grim_crit) / 100.0) * tpl.sup_more_crit)
        else:
            raw_cr = min(1.0, tpl.base_crit_raw)
        if crit_weakness_stacks > 0.0:
            # Priority-1 `Keywords.txt:1979-1983`: Critical Weakness adds +1% to Total Crit Chance per stack (cap 10).
            raw_cr = min(1.0, raw_cr + min(10.0, crit_weakness_stacks) * 0.01 * max(0.0, crit_weakness_mag_mult))
        if tpl.has_garukhan:
            raw_cr = min(0.50, raw_cr)
        eff_cdb = 2.50 if stats.has_maligaros_virtuosity else tpl.base_crit_dmg_bonus
        acc_c = sp.is_attack and not cannot_be_evaded
        # Maligaro's Virtuosity: "Your Critical Hit Chance cannot be rerolled" (disables Lucky/Bifurcate/Inevitable).
        allow_reroll = not stats.has_maligaros_virtuosity and tpl.cannot_reroll_crit <= 0.0
        _lucky_crit = bool(_cm.get("lucky_crit")) and allow_reroll if _cm is not None else False
        _bif_crit = (tpl.has_garukhan or bool(_cm and _cm.get("bifurcate_crits"))) and allow_reroll
        crit_exp = mech.effective_crit_expectation(
            raw_cr,
            hit_ch,
            eff_cdb,
            lucky_crit=_lucky_crit,
            bifurcate=_bif_crit,
            inevitable=(tpl.inev and allow_reroll),
            accuracy_check=acc_c,
        )

    eff_crit_8s = max(0.0, min(1.0, crit_exp.effective_crit_chance))
    hits_per_swing_8s = sp.dw_hits_per_swing if ld.is_dual_wield else 1
    hits_in_8s = max(0.0, (8.0 / max(0.05, atk_time)) * float(hits_per_swing_8s))
    crit_8s_uptime = (
        0.0
        if (stats.resolute_technique or eff_crit_8s <= 0.0 or hits_in_8s <= 0.0)
        else max(0.0, min(1.0, 1.0 - (1.0 - eff_crit_8s) ** hits_in_8s))
    )

    is_empowered = (empowered_extra_fire > 0.0) or vampiric_boost or tpl.has_empowered_source
    dyn_g_inc = (
        (tpl.inc_empowered_sum if is_empowered else 0.0)
        + (tpl.inc_atk_moving if moving else 0.0)
        + (tpl.inc_dmg_maimed if enemy_maimed else 0.0)
        + (tpl.inc_atk_surrounded_sum if surrounded else 0.0)
        + (
            (tpl.inc_atk_full_life if (stats.chaos_inoculation or not self_low_life) else tpl.inc_atk_low_life)
            if sp.is_attack
            else 0.0
        )
        + (tpl.inc_dmg_recent_crit_8s_sum * crit_8s_uptime)
        + (
            tpl.inc_dmg_vs_immobilised * (1.0 if enemy_frozen else 0.60)
            if (
                tpl.inc_dmg_vs_immobilised > 0.0
                and (enemy_frozen or (context != "boss" and tpl.immobilise_threshold_pct is not None))
            )
            else 0.0
        )
        + (
            100.0
            if (
                enemy_low_life
                and (
                    stats.has_myris_uxor
                    or (_phm is not None and float(_phm.get("executioner_low_life_inc_pct", 0.0) or 0.0) > 0.0)
                )
            )
            else 0.0
        )
    ) / 100.0
    g_inc_tot = tpl.base_g_inc + dyn_g_inc
    inc_t = (
        tpl.base_inc_by_type[0] + (tpl.inc_phys_per_10_rage * (eff_rage // 10)) / 100.0,
        tpl.base_inc_by_type[2] + (tpl.fire_dmg_pct_per_rage * eff_rage) / 100.0,
        tpl.base_inc_by_type[1],
        tpl.base_inc_by_type[3],
        tpl.base_inc_by_type[4],
    )

    # Inlined 5-type PoE2 1.0 damage pipeline (matches mech.resolve_damage_pipeline(round_endpoints=False) bit-for-bit).
    conv_rows = tpl.conv_rows
    if conv_rows is mech._IDENTITY_CONV_ROWS:
        post_min_t = b_min_t
        post_max_t = b_max_t
    else:
        ret_t = tpl.retained_tuple
        pm_lo: list[float] = [0.0, 0.0, 0.0, 0.0, 0.0]
        pm_hi: list[float] = [0.0, 0.0, 0.0, 0.0, 0.0]
        for dt_i in range(5):
            p_lo = b_min_t[dt_i] * ret_t[dt_i]
            p_hi = b_max_t[dt_i] * ret_t[dt_i]
            for s_i in range(5):
                if s_i != dt_i:
                    c = conv_rows[s_i][dt_i]
                    if c > 0.0:
                        p_lo += b_min_t[s_i] * c
                        p_hi += b_max_t[s_i] * c
            pm_lo[dt_i] = p_lo
            pm_hi[dt_i] = p_hi
        post_min_t = (pm_lo[0], pm_lo[1], pm_lo[2], pm_lo[3], pm_lo[4])
        post_max_t = (pm_hi[0], pm_hi[1], pm_hi[2], pm_hi[3], pm_hi[4])

    out_min_l = [0.0, 0.0, 0.0, 0.0, 0.0]
    out_max_l = [0.0, 0.0, 0.0, 0.0, 0.0]
    out_avg_l = [0.0, 0.0, 0.0, 0.0, 0.0]
    has_gft = tpl.has_gft
    gft_mat = tpl.gain_from_type_mat
    any_ga = ga_p > 0.0 or ga_f > 0.0 or ga_c > 0.0 or ga_l > 0.0 or ga_ch > 0.0
    max_m_p = max(0.0, tpl.max_m_phys)
    for dt_i in range(5):
        if has_gft or any_ga:
            g_all = max(0.0, ga_t[dt_i])
            g_lo = 0.0
            g_hi = 0.0
            gft_row = gft_mat[dt_i] if has_gft else None
            for s_i in range(5):
                gm = (gft_row[s_i] if gft_row is not None else 0.0) + g_all
                if gm > 0.0:
                    g_lo += post_min_t[s_i] * gm
                    g_hi += post_max_t[s_i] * gm
            s_lo = post_min_t[dt_i] + g_lo
            s_hi = post_max_t[dt_i] + g_hi
        else:
            s_lo = post_min_t[dt_i]
            s_hi = post_max_t[dt_i]
        if s_lo == 0.0 and s_hi == 0.0:
            continue
        inc = max(0.0, 1.0 + g_inc_tot + inc_t[dt_i])
        more = max(0.0, global_more * more_t[dt_i])
        f_lo = s_lo * inc * more
        f_hi = s_hi * inc * more * (max_m_p if dt_i == 0 else 1.0)
        out_min_l[dt_i] = f_lo
        out_max_l[dt_i] = f_hi
        out_avg_l[dt_i] = (f_lo + f_hi) / 2.0

    use_defy_lucky = (not tpl.has_eshs_prowess) and tpl.lucky_hits_while_surrounded and surrounded
    defy_lk_w = 0.40 if (use_defy_lucky and use_clear_defy_lucky_prob) else (1.0 if use_defy_lucky else 0.0)
    use_amb_lucky = (not tpl.has_eshs_prowess) and is_ambush and stats.ambush_lucky_frac > 0.0
    amb_lk = stats.ambush_lucky_frac
    phys_lucky_now = (not tpl.has_eshs_prowess) and (stats.phys_hits_lucky or defy_lk_w > 0.0)
    if (not tpl.has_eshs_prowess) and stats.phys_hits_lucky:
        pre_p = mech.lucky_range_expected(out_min_l[0], out_max_l[0], mode="lucky")
    elif defy_lk_w > 0.0:
        pre_p = (1.0 - defy_lk_w) * out_avg_l[0] + defy_lk_w * mech.lucky_range_expected(
            out_min_l[0], out_max_l[0], mode="lucky"
        )
    elif use_amb_lucky:
        pre_p = (1.0 - amb_lk) * out_avg_l[0] + amb_lk * mech.lucky_range_expected(
            out_min_l[0], out_max_l[0], mode="lucky"
        )
    else:
        pre_p = out_avg_l[0]

    if defy_lk_w > 0.0:
        pre_f = (1.0 - defy_lk_w) * out_avg_l[1] + defy_lk_w * mech.lucky_range_expected(
            out_min_l[1], out_max_l[1], mode="lucky"
        )
        pre_c = (1.0 - defy_lk_w) * out_avg_l[2] + defy_lk_w * mech.lucky_range_expected(
            out_min_l[2], out_max_l[2], mode="lucky"
        )
        pre_l = (1.0 - defy_lk_w) * out_avg_l[3] + defy_lk_w * mech.lucky_range_expected(
            out_min_l[3], out_max_l[3], mode="lucky"
        )
        pre_ch = (1.0 - defy_lk_w) * out_avg_l[4] + defy_lk_w * mech.lucky_range_expected(
            out_min_l[4], out_max_l[4], mode="lucky"
        )
    elif use_amb_lucky:
        pre_f = (1.0 - amb_lk) * out_avg_l[1] + amb_lk * mech.lucky_range_expected(
            out_min_l[1], out_max_l[1], mode="lucky"
        )
        pre_c = (1.0 - amb_lk) * out_avg_l[2] + amb_lk * mech.lucky_range_expected(
            out_min_l[2], out_max_l[2], mode="lucky"
        )
        pre_l = (1.0 - amb_lk) * out_avg_l[3] + amb_lk * mech.lucky_range_expected(
            out_min_l[3], out_max_l[3], mode="lucky"
        )
        pre_ch = (1.0 - amb_lk) * out_avg_l[4] + amb_lk * mech.lucky_range_expected(
            out_min_l[4], out_max_l[4], mode="lucky"
        )
    else:
        pre_f, pre_c, pre_l, pre_ch = out_avg_l[1], out_avg_l[2], out_avg_l[3], out_avg_l[4]
    if stats.avatar_of_fire:
        pre_p = pre_c = pre_l = pre_ch = 0.0
    if tpl.no_ele_dmg:
        pre_f = pre_c = pre_l = 0.0
    if tpl.no_chaos_dmg:
        pre_ch = 0.0

    # Wave 16b / v18: scoped non-legacy unique primitive luck roll EV (disables when Esh's Prowess active).
    if _phm is not None and not tpl.has_eshs_prowess:
        _is_bimodal = bool(_phm.get("bimodal_min_or_max"))
        _l_scopes = _phm.get("lucky_damage_scopes")
        _u_scopes = _phm.get("unlucky_damage_scopes")
        if _l_scopes or _u_scopes:

            def _scope_to_idxs(scopes: Any) -> set[int]:
                idxs: set[int] = set()
                for _sc_nm in scopes or ():
                    _s = str(_sc_nm).strip().lower()
                    if _s in ("all", "hit", "damage"):
                        idxs.update((0, 1, 2, 3, 4))
                    elif _s in ("elemental", "ele"):
                        idxs.update((1, 2, 3))
                    elif _s in ("physical", "phys"):
                        idxs.add(0)
                    elif _s == "fire":
                        idxs.add(1)
                    elif _s == "cold":
                        idxs.add(2)
                    elif _s == "lightning":
                        idxs.add(3)
                    elif _s == "chaos":
                        idxs.add(4)
                return idxs

            _lk_idxs = _scope_to_idxs(_l_scopes)
            _uk_idxs = _scope_to_idxs(_u_scopes)
            _vals = [pre_p, pre_f, pre_c, pre_l, pre_ch]
            for _di in range(5):
                if _di in _uk_idxs:
                    _vals[_di] = (
                        (0.75 * out_min_l[_di] + 0.25 * out_max_l[_di])
                        if _is_bimodal
                        else mech.lucky_range_expected(out_min_l[_di], out_max_l[_di], mode="unlucky")
                    )
                elif _di in _lk_idxs:
                    _vals[_di] = (
                        (0.25 * out_min_l[_di] + 0.75 * out_max_l[_di])
                        if _is_bimodal
                        else mech.lucky_range_expected(out_min_l[_di], out_max_l[_di], mode="lucky")
                    )
            pre_p, pre_f, pre_c, pre_l, pre_ch = _vals
        elif _phm.get("lucky_damage") is not None:
            _lk_mode = "lucky" if _phm["lucky_damage"] else "unlucky"
            if _is_bimodal:
                _w_lo, _w_hi = (0.25, 0.75) if _lk_mode == "lucky" else (0.75, 0.25)
                pre_p = _w_lo * out_min_l[0] + _w_hi * out_max_l[0]
                pre_f = _w_lo * out_min_l[1] + _w_hi * out_max_l[1]
                pre_c = _w_lo * out_min_l[2] + _w_hi * out_max_l[2]
                pre_l = _w_lo * out_min_l[3] + _w_hi * out_max_l[3]
                pre_ch = _w_lo * out_min_l[4] + _w_hi * out_max_l[4]
            else:
                pre_p = mech.lucky_range_expected(out_min_l[0], out_max_l[0], mode=_lk_mode)
                pre_f = mech.lucky_range_expected(out_min_l[1], out_max_l[1], mode=_lk_mode)
                pre_c = mech.lucky_range_expected(out_min_l[2], out_max_l[2], mode=_lk_mode)
                pre_l = mech.lucky_range_expected(out_min_l[3], out_max_l[3], mode=_lk_mode)
                pre_ch = mech.lucky_range_expected(out_min_l[4], out_max_l[4], mode=_lk_mode)
        elif _phm.get("unlucky_damage"):
            pre_p = mech.lucky_range_expected(out_min_l[0], out_max_l[0], mode="unlucky")
            pre_f = mech.lucky_range_expected(out_min_l[1], out_max_l[1], mode="unlucky")
            pre_c = mech.lucky_range_expected(out_min_l[2], out_max_l[2], mode="unlucky")
            pre_l = mech.lucky_range_expected(out_min_l[3], out_max_l[3], mode="unlucky")
            pre_ch = mech.lucky_range_expected(out_min_l[4], out_max_l[4], mode="unlucky")
        # Seed of Cataclysm: (15-30)% chance for Spell Damage with Critical Hits to be Lucky.
        _lk_cs_ch = float(_phm.get("lucky_crit_spell_chance", 0.0) or 0.0)
        if sp.is_spell and _lk_cs_ch > 0.0 and crit_exp.effective_crit_chance > 0.0:
            _crit_dmg_share = (crit_exp.effective_crit_chance * (1.0 + eff_cdb * crit_exp.crit_bonus_multiplier)) / max(
                1e-9, crit_exp.damage_multiplier
            )
            _w_lk = min(1.0, max(0.0, _lk_cs_ch * _crit_dmg_share))
            _vals_cs = [pre_p, pre_f, pre_c, pre_l, pre_ch]
            for _di in range(5):
                _lk_ev = (
                    (0.25 * out_min_l[_di] + 0.75 * out_max_l[_di])
                    if _is_bimodal
                    else mech.lucky_range_expected(out_min_l[_di], out_max_l[_di], mode="lucky")
                )
                _vals_cs[_di] = (1.0 - _w_lk) * _vals_cs[_di] + _w_lk * _lk_ev
            pre_p, pre_f, pre_c, pre_l, pre_ch = _vals_cs

    # The Burden of Shadows: Gain 1% of Damage as Extra Chaos Damage per 3 Life Cost of Skill.
    if stats.has_the_burden_of_shadows and life_cost >= 3.0 and not tpl.no_chaos_dmg:
        _bos_extra_ch = float(int(life_cost // 3.0)) / 100.0
        pre_ch += (pre_p + pre_f + pre_c + pre_l) * _bos_extra_ch

    pre_p_imp = pre_p * crit_exp.damage_multiplier + max(0.0, extracted_impale_phys)
    eff_mon_armour = max(0.0, monster.armour - max(0.0, enemy_armour_reduction_flat))
    phys_dr = mech.enemy_armour_reduction(eff_mon_armour, pre_p_imp, fully_broken=enemy_armour_broken)
    if tpl.has_styrns_ferocity and sp.is_attack and stats.has_shield:
        # Crushed lowers enemy PDR by 15% (strictly gated behind Attack + Shield).
        phys_dr -= 0.15
    if _phm is not None and float(_phm.get("enemy_pdr_delta", 0.0) or 0.0) != 0.0:
        phys_dr += float(_phm["enemy_pdr_delta"]) / 100.0
    ow_b = 0.15 if (enemy_bleeding and tpl.has_open_wound) else 0.0
    phys_t = 1.0 + (mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC if enemy_armour_broken else 0.0) + ow_b + phys_t_uruk
    invert_ele_res = tpl.has_invert_emp and is_empowered
    _er_d = dict(tpl.enemy_res_delta) if tpl.enemy_res_delta else {}

    def _ele_crit_mult(br: float, ps: float, el_name: str) -> float:
        if el_name in tpl.ignore_enemy_res:
            eff_r = 0.0
        elif invert_ele_res:
            eff_r = -br
        elif tpl.pen_floor != 0.0:
            eff_r = max(br - max(0.0, tpl.pen_e + ps), tpl.pen_floor) if br > tpl.pen_floor else br
        else:
            eff_r = mech.effective_penetration_res(br, tpl.pen_e + ps)
        base_m = max(0.0, 1.0 - eff_r)
        if stats.crit_ignores_ele_res and not invert_ele_res and crit_exp.effective_crit_chance > 0.0 and br > 0.0:
            # Priority-1 `63713 Sunder my Enemies...`: Critical Hits ignore non-negative Enemy Monster Elemental Resistances.
            non_crit_w = 1.0 - crit_exp.effective_crit_chance
            crit_w = crit_exp.damage_multiplier - non_crit_w
            return non_crit_w * base_m + crit_w * max(0.0, 1.0 - min(0.0, br))
        return base_m * crit_exp.damage_multiplier

    # Yoke of Suffering: counts Elemental ailments ONLY (NOT Bleed!), using rolled pct (default 17.5%).
    yoke_ailments = int(enemy_frozen) + int(enemy_shocked_mult > 1.0)
    yoke_inc = (
        ((stats.yoke_inc_dmg_per_ailment_pct / 100.0) * yoke_ailments)
        if (stats.has_yoke_of_suffering and yoke_ailments > 0)
        else 0.0
    )
    # Her Declaration: Intimidates enemies in Presence (10% increased damage taken, non-stacking).
    intimidate_inc = 0.10 if (stats.has_her_declaration and context == "boss") else 0.0
    # Additive enemy-damage-taken bucket (Yoke + Intimidate + Cursed + primitive enemy_dmg_taken_inc_pct).
    _cursed_inc = (
        (tpl.cursed_enemies_inc_dmg_taken / 100.0) if (enemy_cursed and tpl.cursed_enemies_inc_dmg_taken > 0.0) else 0.0
    )
    enemy_taken_mult = max(0.0, 1.0 + tpl.enemy_dmg_taken_inc_pct / 100.0 + yoke_inc + intimidate_inc + _cursed_inc)
    eh = enemy_shocked_mult * hit_ch * enemy_taken_mult
    _eff_ele_res_d = enemy_ele_res_delta - max(0.0, float(banner_exposure_pct))
    cold_res_eff = monster.cold_res + _er_d.get("cold", 0.0) / 100.0 + _eff_ele_res_d / 100.0
    pres_fres = tpl.presence_enemy_fire_res
    fire_res_eff = (
        monster.fire_res
        + (pres_fres / 100.0 if pres_fres != 0.0 else (-0.25 if stats.has_xophs_blood else 0.0))
        + _er_d.get("fire", 0.0) / 100.0
        + _eff_ele_res_d / 100.0
    )
    light_res_eff = (
        ((stats.light_res_raw / 100.0) if stats.has_doryanis_prototype else monster.lightning_res)
        + _er_d.get("lightning", 0.0) / 100.0
        + _eff_ele_res_d / 100.0
    )
    if tpl.enemy_res_lowest:
        _low_r = min(cold_res_eff, fire_res_eff, light_res_eff)
        cold_res_eff = fire_res_eff = light_res_eff = _low_r
    chaos_res_eff = (
        0.0
        if stats.ele_to_chaos_100
        else (monster.chaos_res + _er_d.get("chaos", 0.0) / 100.0 + enemy_chaos_res_delta / 100.0)
    )
    pp = pre_p_imp * (1.0 - phys_dr) * phys_t * eh
    _eff_pen_cold = tpl.pen_cold + (
        tpl.cold_pen_vs_frozen / 100.0 if (enemy_frozen and tpl.cold_pen_vs_frozen > 0.0) else 0.0
    )
    cold_t = (
        1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC
        if (enemy_armour_broken and tpl.armour_break_applies_to_cold)
        else 1.0
    )
    light_t = (
        1.0 + mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC
        if (enemy_armour_broken and tpl.armour_break_applies_to_lightning)
        else 1.0
    )
    pc = pre_c * _ele_crit_mult(cold_res_eff, _eff_pen_cold, "cold") * cold_t * eh
    pf = pre_f * _ele_crit_mult(fire_res_eff, tpl.pen_fire, "fire") * eh
    pl = pre_l * _ele_crit_mult(light_res_eff, tpl.pen_light, "lightning") * light_t * eh
    if ((molten_gold_active or enemy_heavy_stunned) and stats.has_goldshaper) or (
        _phm is not None and _phm.get("molten_gold")
    ):
        # Priority-1 `Molten Gold`: targets take 50% of Phys/Cold/Light Hit damage as Fire Damage
        # (conservatively gated to 0% boss uptime unless Heavy Stun in past 10s is active).
        _mg_f_m = _ele_crit_mult(fire_res_eff, tpl.pen_fire, "fire")
        _mg_p_fire = 0.50 * pre_p * _mg_f_m * eh
        _mg_c_fire = 0.50 * pre_c * _mg_f_m * eh
        _mg_l_fire = 0.50 * pre_l * _mg_f_m * eh
        pp = 0.50 * pp
        pc = 0.50 * pc
        pl = 0.50 * pl
        pf += _mg_p_fire + _mg_c_fire + _mg_l_fire
    # Priority-1 `Keywords.txt:1132-1133` + `59451 Withering Disintegration` (Withered applies to Chaos Hits when allocated).
    wither_hit_mult = (
        1.0 + 0.05 * min(10, max(0, wither_stacks)) * (1.0 + tpl.wither_mag_inc / 100.0)
        if (wither_stacks > 0 and tpl.wither_chaos_hit_taken > 0.0)
        else 1.0
    )
    pch = pre_ch * max(0.0, 1.0 - chaos_res_eff) * crit_exp.damage_multiplier * eh * wither_hit_mult
    # Apply Spell Echo / Zarokh's Refrain / Zarokh's Revolt / Unleash repeats AFTER armour mitigation
    # so single-hit size & armour DR are NEVER inflated!
    eff_echo_mult = tpl.echo_hit_mult
    if tpl.unleash_max_seals > 0 and sp.is_spell:
        _seal_int_s = max(0.05, atk_time * max(0.10, tpl.unleash_seal_interval_cast_mult))
        _cast_gap_s = max(atk_time, float(sp.cooldown_s or 0.0))
        _seals_per_cast = min(float(tpl.unleash_max_seals), _cast_gap_s / _seal_int_s)
        eff_echo_mult *= 1.0 + _seals_per_cast * float(tpl.unleash_repeats_per_seal) * tpl.unleash_repeat_dmg_mult
    if eff_echo_mult != 1.0:
        pp *= eff_echo_mult
        pc *= eff_echo_mult
        pf *= eff_echo_mult
        pl *= eff_echo_mult
        pch *= eff_echo_mult
    if tpl.has_lundaras_gale and sp.is_storm and tpl.lundara_avg_phys > 0.0:
        # Lundara's Gale: 5 twisters per trigger (2.5s base interval, scaled by CDR) dealing Phys hit damage.
        _gale_cdr = max(
            0.25,
            1.0
            + (
                stats.tree_stats.get("cdr_inc", 0.0)
                + stats.gear_stats.get("cdr", 0.0)
                + stats.gear_stats.get("cdr_inc", 0.0)
            )
            / 100.0,
        )
        _gale_int = max(0.25, tpl.lundara_interval_s / _gale_cdr)
        _gale_hits_per_cast = min(3.0, (atk_time / _gale_int) * 2.0)
        _gale_pre = tpl.lundara_avg_phys * max(0.0, 1.0 + tpl.base_g_inc + tpl.base_inc_by_type[0]) * global_more
        _gale_dr = mech.enemy_armour_reduction(eff_mon_armour, _gale_pre, fully_broken=enemy_armour_broken)
        pp += _gale_pre * (1.0 - _gale_dr) * phys_t * eh * _gale_hits_per_cast
    pre, post = (pre_p, pre_c, pre_f, pre_l, pre_ch), (pp, pc, pf, pl, pch)
    t1, t2 = (
        (sum(post), crit_exp.effective_crit_chance, crit_exp.damage_multiplier, hit_ch),
        (atk_time, mana_cost, life_cost),
    )
    return HitBreakdown(
        eq.name,
        *pre,
        *post,
        *t1,
        *t2,
        sp.is_cost_per_second,
        phys_lucky_now,
        stats.ele_to_chaos_100,
        es_cost,
        ward_cost,
    )


def evaluate_skill_non_ailment_dot_dps(
    stats: ResolvedWeaponSetStats,
    eq: EquippedSkill,
    monster: mech.MonsterProfile,
    *,
    base_dot_dps: float,
    damage_type: str = "chaos",
    wither_stacks: int = 0,
    enemy_shocked_mult: float = 1.0,
) -> float:
    """Evaluate non-ailment DoT DPS (e.g. Contagion, Essence Drain, ground DoTs).

    Per PoB2 `dev` `CalcOffence.lua:4560-4571, 5552`: ``se.more_dot_dmg`` (Derange, Acrimony,
    Swift Affliction) scales non-ailment DoT, while ``se.more_hit_dmg`` (Searing Flame, Deep Cuts,
    Deadly Poison) NEVER scales non-ailment DoT!
    """
    if base_dot_dps <= 0.0:
        return 0.0
    tpl = _build_skill_hit_template(stats, eq, context="boss")
    dt_l = damage_type.lower()
    dt_idx = {"physical": 0, "cold": 1, "fire": 2, "lightning": 3, "chaos": 4}.get(dt_l, 4)
    inc_m = max(0.0, 1.0 + tpl.base_g_inc + tpl.base_inc_by_type[dt_idx])
    sup_more = math.prod(
        se.more_damage
        * se.more_dot_dmg
        * (se.more_area if tpl.sp.is_area else 1.0)
        * (se.more_spell_dmg if tpl.sp.is_spell else 1.0)
        for se in tpl.sup_effects
    )
    res_map = {
        "physical": 0.0,
        "cold": monster.cold_res,
        "fire": monster.fire_res,
        "lightning": monster.lightning_res,
        "chaos": monster.chaos_res,
    }
    res_m = max(0.0, 1.0 - res_map.get(dt_l, monster.chaos_res))
    wither_m = (
        1.0 + 0.05 * min(10, max(0, wither_stacks)) * (1.0 + tpl.wither_mag_inc / 100.0)
        if (dt_l == "chaos" and wither_stacks > 0)
        else 1.0
    )
    return base_dot_dps * inc_m * sup_more * res_m * enemy_shocked_mult * wither_m * stats.flesh_crucible_less_damage


def evaluate_skill_hit(
    stats: ResolvedWeaponSetStats,
    eq: EquippedSkill,
    monster: mech.MonsterProfile,
    *,
    context: CombatContext = "boss",
    rage: float = 0.0,
    rage_effect_mult: float = 1.0,
    frenzy_charges: int = 0,
    charge_reg_speed_inc: float = 0.0,
    wither_stacks: int = 0,
    archon_active: bool = False,
    empowered_extra_fire: float = 0.0,
    extra_fire_gain: float = 0.0,
    vampiric_boost: bool = False,
    freezing_mark_active: bool = False,
    ice_bite_extra_cold: float = 0.0,
    jagged_shards: float = 0.0,
    jagged_flat_phys: tuple[float, float] = (3.0, 4.0),
    purple_flames: float = 0.0,
    purple_flame_extra_chaos_per_stack: float = 0.07,
    enemy_low_life: bool = False,
    enemy_bleeding: bool = False,
    enemy_frozen: bool = False,
    enemy_maimed: bool = False,
    enemy_armour_broken: bool = False,
    enemy_weakness: bool = False,
    enemy_shocked_mult: float = 1.0,
    moving: bool = False,
    surrounded: bool = False,
    channel_s: float = 0.0,
    attrition_more: float = 1.0,
    war_banner_active: bool = False,
    meginord_ready: bool = True,
    rageforged_has_rage: bool = True,
    combo_consumed: bool = False,
    extracted_impale_phys: float = 0.0,
    cannot_be_evaded: bool = False,
    ad_pct_override: float | None = None,
    skill_conv_override: Mapping[str, Mapping[str, float]] | None = None,
    rage_below_max_override: bool | None = None,
    self_low_life: bool = False,
    ambush_more: float = 1.0,
    grim_crit_inc: float = 0.0,
    is_ambush: bool = False,
    uruk_breaks: int = 0,
    poison_stacks: float | None = None,
    enemy_chilled: bool = False,
    enemy_ignited: bool = False,
    enemy_electrocuted: bool = False,
    triggered_by_meta: bool = False,
    stoicism_s: float | None = None,
    stationary_s: float = 2.0,
    above_90pct_mana: bool = True,
    player_has_stun_buildup: bool | None = None,
    enemy_higher_life_pct: bool | None = None,
    enemy_heavy_stunned: bool = False,
    banner_exposure_pct: float = 0.0,
    recent_proj_attack_hit: bool = False,
    recent_melee_attack_hit: bool = False,
    molten_gold_active: bool = False,
) -> HitBreakdown:
    """Evaluate exact pre- and post-mitigation 5-element hit damage for ANY skill using generic ``SkillSpec`` traits."""
    tpl = _build_skill_hit_template(
        stats,
        eq,
        context=context,
        ad_pct_override=ad_pct_override,
        skill_conv_override=skill_conv_override,
    )
    return _evaluate_template_hit(
        tpl,
        stats,
        eq,
        monster,
        context=context,
        rage=rage,
        rage_effect_mult=rage_effect_mult,
        frenzy_charges=frenzy_charges,
        charge_reg_speed_inc=charge_reg_speed_inc,
        wither_stacks=wither_stacks,
        archon_active=archon_active,
        empowered_extra_fire=empowered_extra_fire,
        extra_fire_gain=extra_fire_gain,
        vampiric_boost=vampiric_boost,
        freezing_mark_active=freezing_mark_active,
        ice_bite_extra_cold=ice_bite_extra_cold,
        jagged_shards=jagged_shards,
        jagged_flat_phys=jagged_flat_phys,
        purple_flames=purple_flames,
        purple_flame_extra_chaos_per_stack=purple_flame_extra_chaos_per_stack,
        enemy_low_life=enemy_low_life,
        enemy_bleeding=enemy_bleeding,
        enemy_frozen=enemy_frozen,
        enemy_maimed=enemy_maimed,
        enemy_armour_broken=enemy_armour_broken,
        enemy_weakness=enemy_weakness,
        enemy_shocked_mult=enemy_shocked_mult,
        moving=moving,
        surrounded=surrounded,
        channel_s=channel_s,
        attrition_more=attrition_more,
        war_banner_active=war_banner_active,
        meginord_ready=meginord_ready,
        rageforged_has_rage=rageforged_has_rage,
        combo_consumed=combo_consumed,
        extracted_impale_phys=extracted_impale_phys,
        cannot_be_evaded=cannot_be_evaded,
        rage_below_max_override=rage_below_max_override,
        self_low_life=self_low_life,
        ambush_more=ambush_more,
        grim_crit_inc=grim_crit_inc,
        ad_pct_override=ad_pct_override,
        is_ambush=is_ambush,
        uruk_breaks=uruk_breaks,
        poison_stacks=poison_stacks,
        enemy_chilled=enemy_chilled,
        enemy_ignited=enemy_ignited,
        enemy_electrocuted=enemy_electrocuted,
        triggered_by_meta=triggered_by_meta,
        stoicism_s=stoicism_s,
        stationary_s=stationary_s,
        above_90pct_mana=above_90pct_mana,
        player_has_stun_buildup=player_has_stun_buildup,
        enemy_higher_life_pct=enemy_higher_life_pct,
        enemy_heavy_stunned=enemy_heavy_stunned,
        banner_exposure_pct=banner_exposure_pct,
        recent_proj_attack_hit=recent_proj_attack_hit,
        recent_melee_attack_hit=recent_melee_attack_hit,
        molten_gold_active=molten_gold_active,
    )


# ===========================================================================
# 4. Decomposed Chronological Combat Timeline (Boss / Clear / Expedition)
# ===========================================================================


def _monster_for_context(stage: StageSpec, context: CombatContext) -> mech.MonsterProfile:
    if stage.is_campaign:
        m = mech.monster_stats(stage.char_lv, "standard_boss" if context == "boss" else "clear")
        if context != "expedition":
            return m
    elif context == "boss":
        return scoring.endgame_boss_profile()
    else:
        m = mech.monster_stats(82, "clear")
        if context == "clear":
            er = scoring.ENDGAME_CLEAR_ELE_RES
            return replace(
                m,
                fire_res=er,
                cold_res=er,
                lightning_res=er,
                chaos_res=scoring.ENDGAME_CLEAR_CHAOS_RES,
                poise_threshold_mult=1.0,
            )
    er = scoring.EXPEDITION_CLEAR_ELE_RES
    return replace(
        m,
        armour=round(m.armour * scoring.EXPEDITION_CLEAR_ARMOUR_MULT),
        base_life=round(m.base_life * scoring.EXPEDITION_CLEAR_HP_MULT),
        fire_res=er,
        cold_res=er,
        lightning_res=er,
        chaos_res=scoring.EXPEDITION_CLEAR_CHAOS_RES,
        poise_threshold_mult=2.0 if not stage.is_campaign else m.poise_threshold_mult,
    )


def _is_usable_primary_attack(eq: EquippedSkill) -> bool:
    sp = cat.load_skill_spec(eq.name)
    if sp.base_deals_no_damage:
        return False
    return not (sp.is_persistent or sp.is_herald or sp.is_triggered or sp.is_warcry or sp.is_mark or sp.is_banner) and (
        sp.is_attack or (sp.is_spell and eq.role in ("boss", "clear"))
    )


def _has_attack_empowering_warcry(skills: Sequence[EquippedSkill], weapon_set: int | None = None) -> bool:
    for eq in skills:
        if not eq.enabled:
            continue
        if weapon_set is not None and weapon_set not in eq.weapon_sets:
            continue
        sp = cat.load_skill_spec(eq.name)
        if eq.name == "Infernal Cry" or bool(sp.special_flags.get("empowers_attacks")):
            return True
    return False


def has_valid_impale_source(
    state: BuildState,
    ws_stats: ResolvedWeaponSetStats | SimResult | None = None,
    skills: Sequence[EquippedSkill] | None = None,
) -> bool:
    """Return True iff the build has a genuine Priority-1 Impale source (direct, support, Belmund's Bane, or Malice+Infernal Cry)."""
    eq_list = tuple(skills) if skills is not None else state.skills
    enabled = [eq for eq in eq_list if eq.enabled]
    if any((sp := cat.load_skill_spec(eq.name)).impales_on_hit > 0 and not sp.cannot_impale for eq in enabled):
        return True
    if any(
        (se := cat.get_support_effect(sn)).impales_on_hit > 0 or se.impaling_blade_impales > 0
        for eq in enabled
        for sn in eq.supports
    ):
        return True

    ws_list: list[ResolvedWeaponSetStats] = []
    if isinstance(ws_stats, SimResult):
        ws_list.extend([ws_stats.ws1_stats, ws_stats.ws2_stats])
        if ws_stats.ws3_stats is not None:
            ws_list.append(ws_stats.ws3_stats)
    elif isinstance(ws_stats, ResolvedWeaponSetStats):
        ws_list.append(ws_stats)

    if ws_list:
        if any(s.belmunds_bane_impales > 0 for s in ws_list):
            return True
        for s in ws_list:
            if s.empowered_attacks_impale and _has_attack_empowering_warcry(enabled, weapon_set=s.weapon_set):
                return True
        return False

    if any(it.name == "Belmund's Bane" for it in state.items.values()):
        return True
    ws_masteries = {
        _extract_node_id_choice(state.asc_choices.get(k)) for k in ("ws1_mastery", "ws2_mastery", "ws3_mastery")
    }
    has_malice = (NODE_MASTERY_MALICE in ws_masteries) or (NODE_MASTERY_MALICE in {str(n) for n in state.asc_nodes})
    return bool(has_malice and _has_attack_empowering_warcry(enabled))


def _select_primary_skill(state: BuildState, context: CombatContext, weapon_set: int) -> EquippedSkill | None:
    target = "boss" if context == "boss" else "clear"
    for match_role in (True, False):
        for eq in state.skills:
            if (
                eq.enabled
                and weapon_set in eq.weapon_sets
                and (not match_role or eq.role == target)
                and _is_usable_primary_attack(eq)
            ):
                return eq
    return None


def _skill_can_inflict_impale(
    eq: EquippedSkill, stats: ResolvedWeaponSetStats, *, is_empowered: bool
) -> tuple[int, float]:
    sp = cat.load_skill_spec(eq.name)
    if sp.cannot_impale:
        return 0, 1.0
    n = (
        sp.impales_on_hit
        + sum(cat.get_support_effect(sn).impales_on_hit for sn in eq.supports)
        + stats.belmunds_bane_impales
        + (1 if (stats.empowered_attacks_impale and is_empowered and sp.is_attack) else 0)
    )
    return n, 1.0 + sp.more_impale_mag


def _extra_field(
    by: Mapping[str, EquippedSkill],
    name: str,
    key: str,
    default: float,
    stats: ResolvedWeaponSetStats | None = None,
) -> float:
    eq = by.get(name)
    if eq is None:
        return default
    sp = cat.load_skill_spec(name)
    lv = _effective_gem_lv(eq, sp, stats) if stats is not None else eq.gem_lv
    return sp.row_at(lv).extra_fields.get(key, default)


def _sup_cdr_mult(sups: Sequence[cat.SupportEffect]) -> float:
    """Multiplicative more/less Cooldown Recovery Rate from supports (e.g. Second Wind, Uhtred's Constellation)."""
    cdr_mult = 1.0
    for se in sups:
        if se.more_cdr != 1.0:
            cdr_mult *= se.more_cdr
        elif se.lineage_mechanic == "uhtreds_constellation":
            cdr_mult *= float(se.extra_fields.get("more_cdr_mult", 0.5))
    return cdr_mult


def _effective_skill_cooldown_uses(sp: cat.SkillSpec, sups: Sequence[cat.SupportEffect]) -> int:
    """Effective maximum cooldown charges for ``sp`` with ``sups`` (Second Wind 2x, Breachlord's Amalgam 3, Uhtred +2)."""
    base_uses = 1
    extra_uses = 0
    double_uses = False
    for se in sups:
        mp = se.mechanic_params or {}
        ef = se.extra_fields or {}
        if int(mp.get("cooldown_uses", 0) or 0) > base_uses:
            base_uses = int(mp["cooldown_uses"])
        _add_u = int(mp.get("extra_cooldown_uses", ef.get("extra_cooldown_uses", 0)) or 0)
        if _add_u != 0:
            extra_uses += _add_u
        if mp.get("support_double_number_of_cooldown_uses"):
            double_uses = True
    uses = max(1, base_uses + extra_uses)
    if double_uses:
        uses *= 2
    return max(1, uses)


def _effective_skill_cooldown_s(
    eq: EquippedSkill,
    sp: cat.SkillSpec,
    stats: ResolvedWeaponSetStats,
    sups: Sequence[cat.SupportEffect],
) -> float:
    row = sp.row_at(_effective_gem_lv(eq, sp, stats))
    base_cd = float(row.extra_fields.get("cooldown_s", 0.0) or sp.cooldown_s or 0.0)
    # Guard Zarokh's Refrain / Zarokh's Revolt granted cooldown strictly behind `sp.is_spell`!
    sup_granted_cd = max(
        (
            se.cooldown_s
            for se in sups
            if se.cooldown_s > 0.0 and (sp.is_spell or se.lineage_mechanic not in ("zarokhs_refrain", "zarokhs_revolt"))
        ),
        default=0.0,
    )
    if sup_granted_cd > 0.0:
        base_cd = max(base_cd, sup_granted_cd)
    has_zr_refrain = sp.is_spell and any(se.lineage_mechanic == "zarokhs_refrain" for se in sups)
    has_zr_revolt = sp.is_spell and any(se.lineage_mechanic == "zarokhs_revolt" for se in sups)
    if base_cd <= 0.0 and not (has_zr_refrain or has_zr_revolt):
        return 0.0
    if base_cd > 0.0:
        base_cd = max(0.0, base_cd - stats.temporalis_flat_cdr_s)
    if base_cd <= 0.0 and not (has_zr_refrain or has_zr_revolt):
        return 0.0
    ts, gs = stats.tree_stats, stats.gear_stats
    cmd_cdr = (
        sum(float((se.mechanic_params or {}).get("command_skill_cdr_inc", 0.0) or 0.0) for se in sups)
        if sp.is_command
        else 0.0
    )
    cdr_inc = (
        (
            ts.get("cdr_inc", 0.0)
            + gs.get("cdr", 0.0)
            + gs.get("cdr_inc", 0.0)
            + (float(eq.quality) if sp.name == "Shroud" else 0.0)
        )
        / 100.0
        + sum(se.inc_cdr for se in sups)
        + cmd_cdr
    )
    eff_cdr = max(0.10, (1.0 + cdr_inc) * _sup_cdr_mult(sups))
    eff_cd = (base_cd / eff_cdr) if base_cd > 0.0 else 0.0
    if has_zr_refrain:
        eff_cd = max(eff_cd, 5.0 / eff_cdr)
    if has_zr_revolt:
        eff_cd = max(eff_cd, 10.0 / eff_cdr)
    return max(0.10, eff_cd)


# Priority-1 `data/poe2db_1.0/Volatile_Shades.txt` Level Effect table (Lv 1-40 AD% of base).
_VOLATILE_SHADES_AD_PCT: tuple[float, ...] = (
    60.0,
    66.0,
    73.0,
    80.0,
    87.0,
    94.0,
    102.0,
    109.0,
    116.0,
    123.0,
    131.0,
    140.0,
    149.0,
    160.0,
    171.0,
    183.0,
    197.0,
    211.0,
    227.0,
    245.0,
    264.0,
    284.0,
    306.0,
    330.0,
    355.0,
    383.0,
    413.0,
    444.0,
    479.0,
    516.0,
    556.0,
    599.0,
    645.0,
    695.0,
    748.0,
    806.0,
    869.0,
    936.0,
    1008.0,
    1086.0,
)


def _volatile_shades_ad_pct(gem_lv: int) -> float:
    """Return Priority-1 Shade Explosion attack damage % of base for ``Volatile Shades``."""
    lv = max(1, int(gem_lv))
    if lv <= len(_VOLATILE_SHADES_AD_PCT):
        return _VOLATILE_SHADES_AD_PCT[lv - 1]
    return _VOLATILE_SHADES_AD_PCT[-1] * ((1086.0 / 1008.0) ** (lv - len(_VOLATILE_SHADES_AD_PCT)))


def _select_timeline_skills(
    state: BuildState,
    stats: ResolvedWeaponSetStats,
    monster: mech.MonsterProfile,
    context: CombatContext,
    dur_s: float,
    ws3_stats: ResolvedWeaponSetStats | None,
) -> dict[str, Any] | None:
    """Resolve primary/support/utility skills, hoist constant hits, and initialize the timeline state dict."""
    primary = _select_primary_skill(state, context, stats.weapon_set)
    if primary is None:
        return None
    ws = stats.weapon_set
    ts, gs = stats.tree_stats, stats.gear_stats
    by_name = {s.name: s for s in state.skills if s.enabled and ws in s.weapon_sets}
    if context != "boss":
        by_name.pop("Archon of Chayula", None)
        by_name.pop("Eclipse", None)
    en_ws = [s for s in state.skills if s.enabled and ws in s.weapon_sets]
    banned_clr = (
        frozenset(getattr(state.stage, "banned_clear_skills", ()) or ())
        if context in ("clear", "expedition")
        else frozenset()
    )
    allowed_clr = (
        frozenset(getattr(state.stage, "allowed_clear_skills", ()) or ())
        if context in ("clear", "expedition")
        else frozenset()
    )

    def _allowed_as_feeder(eq_s: EquippedSkill) -> bool:
        if eq_s.name in banned_clr:
            return False
        # Disallow spammable 0-CD non-allowed attacks (e.g. 0L Cyclone) from hijacking
        # Clear/Expedition DPS while keeping cooldown support skills (e.g. Rending Dash).
        return not (
            allowed_clr
            and eq_s.name not in allowed_clr
            and float(cat.load_skill_spec(eq_s.name).cooldown_s or 0.0) <= 0.0
        )

    others = [s for s in en_ws if s is not primary and _is_usable_primary_attack(s) and _allowed_as_feeder(s)]
    engage_ws3 = (
        next((s for s in state.skills if s.enabled and s.name == "Engage" and 3 in s.weapon_sets), None)
        if ws3_stats
        else None
    )
    if engage_ws3 is None and stats.greentusk_parry_engage:
        engage_ws3 = next((s for s in state.skills if s.enabled and s.name == "Engage" and ws in s.weapon_sets), None)
        if engage_ws3 is not None and ws3_stats is None:
            ws3_stats = stats

    def _no_gate(eq: EquippedSkill) -> bool:
        sp_e = cat.load_skill_spec(eq.name)
        return sp_e.requires_frenzy_charges == 0 and not any(
            cat.get_support_effect(sn).requires_glory > 0.0 or cat.get_support_effect(sn).combo_cost > 0
            for sn in eq.supports
        )

    def _can_ext(eq: EquippedSkill) -> bool:
        if context == "boss" and ws not in eq.weapon_sets:
            return False
        return _skill_can_inflict_impale(eq, stats, is_empowered=False)[0] == 0 and not any(
            cat.get_support_effect(sn).cannot_extract_impale for sn in eq.supports
        )

    has_empower_ws = _has_attack_empowering_warcry(en_ws, weapon_set=ws)
    # Prefer ungated melee feeders, then any melee skill (for Combo/Meginord/Rage building without deadlocks).
    melee_others = [s for s in others if cat.load_skill_spec(s.name).is_melee]
    feeder = next((s for s in melee_others if _no_gate(s)), None) or next((s for s in others if _no_gate(s)), None)
    feeders_pool = tuple(
        [s for s in melee_others if _no_gate(s)]
        + [s for s in melee_others if not _no_gate(s)]
        + [s for s in others if s not in melee_others and _no_gate(s)]
    )
    primary_can_impale = _skill_can_inflict_impale(primary, stats, is_empowered=has_empower_ws)[0] > 0
    extractor = (
        next((s for s in others if _can_ext(s) and s.role != "clear"), None)
        or next((s for s in others if _can_ext(s)), None)
        if primary_can_impale
        else None
    )
    p_sups = [cat.get_support_effect(sn) for sn in primary.supports]
    imp_blade_sup = next((se for se in p_sups if se.impaling_blade_tier > 0), None)

    def _hoist(eq: EquippedSkill | None, ad: float, **kw: Any) -> HitBreakdown | None:
        return evaluate_skill_hit(stats, eq, monster, context=context, ad_pct_override=ad, **kw) if eq else None

    def _ef(name: str, key: str, default: float) -> float:
        return _extra_field(by_name, name, key, default, stats)

    sb_eq = by_name.get("Sandblast")
    ht_eq = by_name.get("Herald of Thunder") if context != "boss" else None
    hi_eq = by_name.get("Herald of Ice") if context != "boss" else None
    sb_sp = cat.load_skill_spec("Sandblast") if sb_eq is not None else None
    sb_ad = (
        sb_sp.row_at(_effective_gem_lv(sb_eq, sb_sp, stats)).ad_pct
        if (sb_eq is not None and sb_sp is not None)
        else 0.0
    )
    sb_hit = _hoist(sb_eq, sb_ad, meginord_ready=False, rageforged_has_rage=False)
    sb_more_dur = (
        math.prod(cat.get_support_effect(sn).more_duration for sn in sb_eq.supports) if sb_eq is not None else 1.0
    )
    ht_hit = _hoist(
        ht_eq,
        _ef("Herald of Thunder", "bolt_ad_pct", 122.0),
        cannot_be_evaded=True,
        skill_conv_override={"physical": {"lightning": 1.0}},
    )
    hi_hit = _hoist(
        hi_eq,
        _ef("Herald of Ice", "explosion_ad_pct", 286.0),
        cannot_be_evaded=True,
        skill_conv_override={"physical": {"cold": 1.0}},
    )
    p_sp = cat.load_skill_spec(primary.name)
    p_eff_lv = _effective_gem_lv(primary, p_sp, stats)
    ib_hit = _hoist(
        EquippedSkill(primary.name, (), primary.gem_lv, 0, role="utility") if imp_blade_sup else None,
        110.0 + (p_eff_lv - 1) * 12.0,
    )

    # Worldcutter Sand-Enhanced Sandstorm & Blood-Enhanced Blood Ground (`Worldcutter.txt:50-84`)
    wc_eq = by_name.get("Worldcutter")
    wc_sand_hit: HitBreakdown | None = None
    wc_blood_dps = 0.0
    wc_more_dur = 1.0
    if wc_eq is not None:
        wc_sp = cat.load_skill_spec("Worldcutter")
        wc_eff_lv = _effective_gem_lv(wc_eq, wc_sp, stats)
        wc_row = wc_sp.row_at(wc_eff_lv)
        wc_sups = [cat.get_support_effect(sn) for sn in wc_eq.supports]
        wc_more_dur = math.prod(se.more_duration for se in wc_sups) if wc_sups else 1.0
        has_gp = "Gladiator's Prowess" in by_name
        if "Sand Scour" in by_name or has_gp:
            sand_ad = float(wc_row.extra_fields.get("sand_enhanced_ad_pct", 37.0))
            wc_sand_hit = _hoist(wc_eq, sand_ad, meginord_ready=False, rageforged_has_rage=False)
        if "Bloodied Blade" in by_name or has_gp:
            bg_base = float(wc_row.extra_fields.get("blood_ground_dps", 176.9))
            stage_m = 1.0 + (wc_sp.stage_max - 1) * wc_sp.more_dmg_per_stage
            bg_inc = (
                1.0
                + (
                    ts.get("inc_generic_dmg", 0.0)
                    + gs.get("inc_generic_dmg", 0.0)
                    + ts.get("inc_phys", 0.0)
                    + gs.get("inc_phys", 0.0)
                    + ts.get("inc_area", 0.0)
                )
                / 100.0
            )
            bg_more = (
                math.prod(se.more_damage * se.more_dot_dmg * se.more_phys * se.more_area for se in wc_sups)
                if wc_sups
                else 1.0
            )
            wc_blood_dps = bg_base * stage_m * bg_inc * bg_more * stats.flesh_crucible_less_damage

    fm_m = 1.0 + (_ef("Freezing Mark", "freeze_buildup_more_pct", 35.0) / 100.0 if "Freezing Mark" in by_name else 0.0)
    hob_m = (
        1.0
        + gs.get("inc_bleed_mag", 0.0) / 100.0
        + (_ef("Herald of Blood", "bleed_mag_inc", 26.0) / 100.0 if "Herald of Blood" in by_name else 0.0)
    )
    p_bleed_mag_mult = (
        math.prod((1.0 + se.more_bleed_magnitude) * se.more_ailment_mag for se in p_sups) if p_sups else 1.0
    )
    p_bleed_dur_mult = (
        max(
            0.10,
            (
                1.0
                + sum(
                    float(se.extra_fields.get("bleed_duration_inc", 0.0) or 0.0)
                    + float(se.mechanic_params.get("bleed_duration_inc", 0.0) or 0.0)
                    for se in p_sups
                )
            )
            * math.prod(se.more_duration for se in p_sups),
        )
        if p_sups
        else 1.0
    )
    p_cannot_inflict_bleed = any(se.cannot_bleed or se.extra_fields.get("cannot_inflict_bleeding") for se in p_sups)
    p_cannot_gen_fc = any(se.extra_fields.get("cannot_generate_frenzy_charges") for se in p_sups)
    p_anc_cd = min((se.ancestral_boost_cd_s for se in p_sups if se.ancestral_boost_cd_s > 0.0), default=0.0)
    p_has_combo_builder = any(se.combo_builder_more_per_combo > 0.0 for se in p_sups)
    p_has_rising_tempest = any(
        float(se.extra_fields.get("more_ele_per_recent_ele_skill_type", 0.0) or 0.0) > 0.0 for se in p_sups
    )
    culm_skills: dict[str, int] = {}
    for _eq_cm in en_ws:
        _cm_max = 0
        for _sn_cm in _eq_cm.supports:
            _se_cm = cat.get_support_effect(_sn_cm)
            if _se_cm.combo_builder_more_per_combo > 0.0:
                _cm_max = max(_cm_max, int(_se_cm.extra_fields.get("max_combo_stacks", 10)))
        if _cm_max > 0:
            culm_skills[_eq_cm.name] = _cm_max
    p_cannot_ele_ail = any(
        se.more_ele_no_ailments > 0.0 or se.extra_fields.get("cannot_inflict_ele_ailments") for se in p_sups
    )
    cr_eq = by_name.get("Charge Regulation")
    # Priority-1 `Charge_Regulation.txt:105-110`: Quality consumes one Charge every (0 - 2.4)s sooner -> 7.6s at Q20.
    cr_interval_s = max(1.0, 10.0 - 0.12 * float(cr_eq.quality)) if cr_eq is not None else 10.0
    charge_reg_speed_inc = (
        _ef("Charge Regulation", "frenzy_skill_speed_pct", 19.0) / 100.0 if cr_eq is not None else 0.0
    )

    # Wave 21: Curses (`Vulnerability`, `Despair`, `Elemental Weakness`), `Blasphemy`, Meta triggers, `Assassin's Mark`
    rarity_curse_mult = 0.50 if context == "boss" else (0.70 if context == "expedition" else 0.85)
    curse_limit = 1 + int(stats.extra_curse_limit)
    curse_mag_inc = (ts.get("curse_mag_inc", 0.0) + gs.get("curse_mag_inc", 0.0)) / 100.0
    blasphemy_eq = by_name.get("Blasphemy")
    coc_eq = by_name.get("Cast on Critical")
    coea_eq = by_name.get("Cast on Elemental Ailment")
    has_meta_trigger = (coc_eq is not None and not stats.resolute_technique) or (
        coea_eq is not None and not p_cannot_ele_ail
    )
    curse_eqs = [
        eq_c
        for eq_c in en_ws
        if (sp_c := cat.load_skill_spec(eq_c.name)).is_curse
        and (
            sp_c.curse_armour_reduction_lv20 > 0.0
            or sp_c.curse_ele_res_delta_lv20 != 0.0
            or sp_c.curse_chaos_res_delta_lv20 != 0.0
        )
    ][:curse_limit]
    blasphemy_mult = 1.0
    if blasphemy_eq is not None:
        bl_sp = cat.load_skill_spec("Blasphemy")
        bl_lv = _effective_gem_lv(blasphemy_eq, bl_sp, stats)
        bl_less = max(0.0, 0.47 - 0.5 * max(0, min(12, bl_lv - 8)) / 100.0)
        blasphemy_mult = max(0.0, 1.0 - bl_less) * (1.0 + 0.01 * float(blasphemy_eq.quality))
    curse_delay_base_s = 3.0 if (NODE_WHISPERS_OF_DOOM in stats.active_nodes) else 1.5
    curse_entries: list[dict[str, Any]] = []
    for c_eq in curse_eqs:
        c_sp = cat.load_skill_spec(c_eq.name)
        c_lv = _effective_gem_lv(c_eq, c_sp, stats)
        c_t = max(0.0, min(1.0, (c_lv - max(1, c_sp.min_level)) / max(1.0, 20.0 - max(1, c_sp.min_level))))
        c_sups = [cat.get_support_effect(sn) for sn in c_eq.supports]
        c_more_dur = math.prod(se.more_duration for se in c_sups) if c_sups else 1.0
        c_sup_curse_inc = sum(se.inc_curse_effect for se in c_sups)
        c_delay_mult = math.prod(float(se.mechanic_params.get("curse_delay_mult", 1.0) or 1.0) for se in c_sups)
        c_dur = max(1.0, (c_sp.duration_s or 9.0) * c_more_dur)
        c_cast = (c_sp.cast_time_s or 0.70) / max(
            0.25,
            1.0
            + (
                ts.get("cast_speed", 0.0)
                + gs.get("cast_speed", 0.0)
                + ts.get("skill_speed", 0.0)
                + gs.get("skill_speed", 0.0)
            )
            / 100.0,
        )
        c_mana = c_sp.row_at(c_lv).mana * (math.prod(se.cost_mult for se in c_sups) if c_sups else 1.0)
        c_lvl_scale = 0.55 + 0.45 * c_t
        c_eff = (
            max(0.0, 1.0 + curse_mag_inc + c_sup_curse_inc)
            * rarity_curse_mult
            * (blasphemy_mult if blasphemy_eq is not None else 1.0)
        )
        curse_entries.append(
            {
                "eq": c_eq,
                "name": c_eq.name,
                "armour_red": c_sp.curse_armour_reduction_lv20 * c_lvl_scale * c_eff,
                "ele_res_delta": c_sp.curse_ele_res_delta_lv20 * c_lvl_scale * c_eff,
                "chaos_res_delta": c_sp.curse_chaos_res_delta_lv20 * c_lvl_scale * c_eff,
                "dur_s": c_dur,
                "delay_s": 0.0 if blasphemy_eq is not None else (curse_delay_base_s * c_delay_mult),
                "cast_s": 0.0 if (blasphemy_eq is not None or has_meta_trigger) else c_cast,
                "mana": 0.0 if blasphemy_eq is not None else c_mana,
                "is_aura": blasphemy_eq is not None,
                "is_triggered": (blasphemy_eq is None and has_meta_trigger),
                "active_from": 0.0 if blasphemy_eq is not None else (1.5 if has_meta_trigger else 1e9),
                "active_until": 1e9 if blasphemy_eq is not None else (-1.0),
                "next_cast_t": 0.0,
            }
        )
    amark_eq = by_name.get("Assassin's Mark")
    if amark_eq is not None:
        am_sp = cat.load_skill_spec("Assassin's Mark")
        am_lv = _effective_gem_lv(amark_eq, am_sp, stats)
        am_cw_stacks = float(am_sp.grants_critical_weakness_stacks)
        am_cw_mag_mult = 1.0 + (25.0 + min(19.0, max(0.0, float(am_lv - 1)))) / 100.0
        am_mana = am_sp.row_at(am_lv).mana
        am_cast_s = 0.0 if has_meta_trigger else (am_sp.cast_time_s or 0.50)
        am_cd_s = max(
            1.0,
            _effective_skill_cooldown_s(
                amark_eq, am_sp, stats, [cat.get_support_effect(sn) for sn in amark_eq.supports]
            ),
        )
    else:
        am_cw_stacks, am_cw_mag_mult, am_mana, am_cast_s, am_cd_s = 0.0, 1.0, 0.0, 0.50, 1.0
    archon_eq = by_name.get("Archon of Chayula") if context == "boss" else None
    archon_cw_hit: HitBreakdown | None = None
    if archon_eq is not None:
        ac_sp = cat.load_skill_spec("Archon of Chayula")
        ac_lv = _effective_gem_lv(archon_eq, ac_sp, stats)
        ac_ad = ac_sp.row_at(ac_lv).ad_pct
        archon_cw_hit = _hoist(
            archon_eq,
            ac_ad,
            skill_conv_override={"physical": {"chaos": 0.70}},
        )

    # Priority-1 `Into the Breach` / Purple Flames (`Keywords.txt:2685-2689`: 8s buff, 10 stack cap, 1.0.1 +25% extra remnant)
    itb_eq = by_name.get("Into the Breach")
    itb_sups = [cat.get_support_effect(sn) for sn in itb_eq.supports] if itb_eq else []
    itb_extra_rem = sum(se.remnant_extra_chance for se in itb_sups)
    itb_pickup_inc = sum(se.remnant_pickup_inc for se in itb_sups)
    itb_eff_inc = sum(se.remnant_effect_inc for se in itb_sups)
    itb_more_dur = math.prod(se.more_duration for se in itb_sups) if itb_sups else 1.0
    rem_eff_tree = ts.get("remnant_effect_inc", 0.0) / 100.0
    rem_pickup_tree = ts.get("remnant_pickup_range_inc", 0.0) / 100.0
    rem_extra_tree = ts.get("extra_remnant_chance", 0.0) / 100.0
    itb_101_extra = (
        float(cat.load_skill_spec("Into the Breach").special_flags.get("extra_remnant_chance", 0.25))
        if itb_eq is not None
        else 0.0
    )
    breach_spawn_rate_s = (
        (1.0 + itb_101_extra + itb_extra_rem + rem_extra_tree)
        / max(0.10, _ef("Into the Breach", "spawn_interval_s", 1.21))
        if itb_eq is not None
        else 0.0
    )
    purple_frac = (
        1.0
        if (stats.lucid_dreaming and stats.lucid_flame_color == "purple")
        else (0.0 if stats.lucid_dreaming else (1.0 / 3.0))
    )
    blue_frac = (
        1.0
        if (stats.lucid_dreaming and stats.lucid_flame_color == "blue")
        else (0.0 if stats.lucid_dreaming else (1.0 / 3.0))
    )
    red_frac = (
        1.0
        if (stats.lucid_dreaming and stats.lucid_flame_color == "red")
        else (0.0 if stats.lucid_dreaming else (1.0 / 3.0))
    )
    breach_pickup_frac = min(1.0, (4.0 * (1.0 + rem_pickup_tree + itb_pickup_inc)) / 8.5)
    purple_buff_dur_s = 8.0 * itb_more_dur
    itb_eff_mult = (
        1.0 + _ef("Into the Breach", "flame_effect_inc_pct", 50.0) / 100.0 + rem_eff_tree + itb_eff_inc
        if itb_eq is not None
        else 1.0
    )
    purple_per_stack = 0.07 * itb_eff_mult if itb_eq is not None else 0.07

    # Dynamic Shades / Shroud / Eclipse / Grim Bargain / Darkness (`Shadow_Assault.txt`, `Eclipse.txt`, `Keywords.txt:7408`)
    shroud_eq = by_name.get("Shroud")
    ecl_eq = by_name.get("Eclipse") if context == "boss" else None
    grim_eq = by_name.get("Grim Bargain")
    has_shade_sys = bool(
        shroud_eq is not None
        or ecl_eq is not None
        or grim_eq is not None
        or cat.load_skill_spec(primary.name).shade_dash_ad_range is not None
    )
    skill_dur_only_inc = ts.get("skill_dur_inc", 0.0) + gs.get("skill_dur_inc", 0.0)
    shade_dur_inc = ts.get("shade_dur_inc", 0.0) + gs.get("shade_dur_inc", 0.0)
    shade_total_dur_inc = skill_dur_only_inc + shade_dur_inc
    inf_shades = gs.get("infinite_shades", 0.0) > 0.0
    shroud_sups = [cat.get_support_effect(sn) for sn in shroud_eq.supports] if shroud_eq else []
    shroud_sp = cat.load_skill_spec("Shroud") if shroud_eq is not None else None
    shroud_cd_s = (
        _effective_skill_cooldown_s(shroud_eq, shroud_sp, stats, shroud_sups)
        if (shroud_eq is not None and shroud_sp is not None)
        else 9.0
    )
    shroud_more_dur = math.prod(se.more_duration for se in shroud_sups) if shroud_sups else 1.0
    shroud_shade_dur_s = 999.0 if inf_shades else 6.0 * max(0.1, 1.0 + shade_total_dur_inc / 100.0) * shroud_more_dur
    shroud_mana = (
        shroud_sp.row_at(_effective_gem_lv(shroud_eq, shroud_sp, stats)).mana
        if (shroud_eq is not None and shroud_sp is not None)
        else 0.0
    )
    shroud_has_conceal = any(sn == "Conceal" for sn in shroud_eq.supports) if shroud_eq is not None else False
    grim_dark_mult = (
        1.0 + (_ef("Grim Bargain", "darkness_consumed_inc", 22.0) + 0.25 * float(grim_eq.quality)) / 100.0
        if grim_eq is not None
        else 1.0
    )
    grim_crit_q = float(grim_eq.quality) if grim_eq is not None else 0.0
    ecl_sp = cat.load_skill_spec("Eclipse") if ecl_eq is not None else None
    ecl_eff_lv = _effective_gem_lv(ecl_eq, ecl_sp, stats) if (ecl_eq is not None and ecl_sp is not None) else 0
    ecl_base_drain_s = max(60.0, 558.0 - 6.0 * ecl_eff_lv) / 60.0 if ecl_eq is not None else 7.3
    ecl_retain_pct = round(1.25 * float(ecl_eq.quality)) if ecl_eq is not None else 0
    ecl_cast_s = (
        0.75 / max(0.25, 1.0 + (ts.get("skill_speed", 0.0) + gs.get("skill_speed", 0.0)) / 100.0)
        if ecl_eq is not None
        else 0.75
    )
    ecl_mana = ecl_sp.row_at(ecl_eff_lv).mana if (ecl_eq is not None and ecl_sp is not None) else 0.0

    has_ice_bite = any(se.ice_bite_extra_cold > 0.0 for se in p_sups)
    ice_bite_val = max((se.ice_bite_extra_cold for se in p_sups), default=0.0)
    # Priority-1 (`Open_Wound.txt`): Open Wound grants 0% bleed chance; bleed must come from real sources.
    bleed_ch = (
        0.0
        if p_cannot_inflict_bleed
        else min(
            1.0,
            max(
                0.0,
                cat.load_skill_spec(primary.name).inherent_bleed_chance
                + (
                    ts.get("bleed_chance", 0.0)
                    + gs.get("bleed_chance", 0.0)
                    + ts.get("bleed_chance_pct", 0.0)
                    + gs.get("bleed_chance_pct", 0.0)
                )
                / 100.0,
            ),
        )
    )
    tracker = sc.AilmentTracker.for_monster(
        monster,
        freeze_buildup_mult=fm_m,
        has_ice_bite2=has_ice_bite,
        bleed_chance=bleed_ch,
        bleed_mag_mult=hob_m * p_bleed_mag_mult,
        bleed_dur_mult=p_bleed_dur_mult,
    )

    # Priority-1: Blood Rage has NO PoE1 2% life drain; Soul Tether 5% ES degen routes to ES (NOT life_ledger!).
    es_deg = gs.get("es_degen_pct_per_sec", 0.0)
    es_net_drain = (
        max(0.0, (es_deg / 100.0) * stats.max_es - stats.ghost_dance_es_regen_s)
        if (es_deg > 0.0 and stats.max_es > 0.0)
        else 0.0
    )
    es_drain_ok = not (es_net_drain > 0.0 and stats.life_leech_pct <= 0.0)
    _has_partial_m2l = (
        (ts.get("mana_cost_to_life_pct", 0.0) + gs.get("mana_cost_to_life_pct", 0.0)) > 0.0
        or (ts.get("mana_cost_converted_to_life", 0.0) + gs.get("mana_cost_converted_to_life", 0.0)) > 0.0
        or (
            (ts.get("spell_mana_cost_to_life_pct", 0.0) + gs.get("spell_mana_cost_to_life_pct", 0.0)) > 0.0
            and any(cat.load_skill_spec(eq.name).is_spell for eq in state.skills if eq.enabled)
        )
        or (
            stats.corrupted_mana_to_life_pct > 0.0
            and any(getattr(eq, "corrupted", False) for eq in state.skills if eq.enabled)
        )
    )
    reg_mf_rate = (
        (stats.mana_flask_rate_boss_s if context == "boss" else stats.mana_flask_rate_clear_s)
        if stats.loadout.laviangas_spirits_base_mps <= 0.0
        else 0.0
    )
    caustic_mana_life_pct = stats.mana_flask_removes_life_pct if (not stats.blood_magic and reg_mf_rate > 0.0) else 0.0
    has_life_drain = (
        ("Berserk" in by_name)
        or stats.blood_magic
        or stats.self_life_degen_pct_s > 0.0
        or caustic_mana_life_pct > 0.0
        or _has_partial_m2l
        or any(
            (se_ld := cat.get_support_effect(sn)).converts_mana_to_life_cost
            or se_ld.self_cb_life_pct_on_hit > 0.0
            or float(se_ld.mechanic_params.get("sacrifice_life_pct_on_use", 0.0) or 0.0) > 0.0
            for eq in state.skills
            if eq.enabled
            for sn in eq.supports
        )
    )
    _mana_ledger_kwargs: dict[str, Any] = {
        "pool_max": max(0.0, stats.max_mana),
        "flat_regen_s": stats.mana_regen_s / max(1e-9, stats.mana_recovery_rate_mult),
        "recovery_rate_mult": stats.mana_recovery_rate_mult,
        "leech_pct": 0.0 if stats.non_regen_mana_lock else (stats.mana_leech_pct / 100.0),
        "leech_amount_mult": max(0.0, 1.0 + stats.inc_mana_leeched_pct / 100.0),
        "monster_level": monster.level,
        "laviangas_base_mps": 0.0 if stats.non_regen_mana_lock else stats.loadout.laviangas_spirits_base_mps,
        "flask_recovery_inc_pct": stats.mana_flask_recovery_inc_pct,
        "mana_regen_inc_pct": stats.mana_regen_inc_pct,
        "has_celestial_concoction": stats.has_celestial_concoction,
    }
    if _LEDGER_HAS_LEECH_RATE_MULT:
        _mana_ledger_kwargs["leech_rate_mult"] = max(0.01, 1.0 + stats.mana_leech_speed_pct / 100.0)
    mana_ledger = sc.LeechSustainLedger(**_mana_ledger_kwargs)
    if reg_mf_rate > 0.0 and not stats.non_regen_mana_lock:
        mana_ledger.flask_rate_s += reg_mf_rate
    if itb_eq is not None and blue_frac > 0.0 and not stats.blood_magic and not stats.non_regen_mana_lock:
        itb_blue_mps = min(
            0.50 * max(0.0, stats.max_mana),
            breach_spawn_rate_s * blue_frac * breach_pickup_frac * (0.20 * itb_eff_mult * max(0.0, stats.max_mana)),
        )
        mana_ledger.flat_regen_s += itb_blue_mps

    itb_red_lps = (
        min(
            0.50 * stats.max_life,
            breach_spawn_rate_s * red_frac * breach_pickup_frac * (0.20 * itb_eff_mult * stats.max_life),
        )
        if (itb_eq is not None and red_frac > 0.0 and not stats.chaos_inoculation and stats.max_life > 1.0)
        else 0.0
    )
    self_life_ledger = sc.LeechSustainLedger(
        pool_max=stats.unreserved_max_life,
        flat_regen_s=stats.life_regen_flat_s + itb_red_lps,
        pct_regen_per_s=stats.life_regen_pct_s,
        regen_rate_mult=stats.life_regen_rate_mult,
        recovery_rate_mult=stats.life_recovery_rate_mult,
        leech_pct=stats.life_leech_pct / 100.0,
        leech_amount_mult=max(0.0, 1.0 + stats.inc_life_leeched_pct / 100.0),
        monster_level=monster.level,
    )
    lf_rate = stats.life_flask_rate_boss_s if context == "boss" else stats.life_flask_rate_clear_s
    if lf_rate > 0.0:
        life_ledger = sc.LeechSustainLedger(
            pool_max=stats.unreserved_max_life,
            flat_regen_s=stats.life_regen_flat_s + itb_red_lps,
            pct_regen_per_s=stats.life_regen_pct_s,
            regen_rate_mult=stats.life_regen_rate_mult,
            recovery_rate_mult=stats.life_recovery_rate_mult,
            leech_pct=stats.life_leech_pct / 100.0,
            leech_amount_mult=max(0.0, 1.0 + stats.inc_life_leeched_pct / 100.0),
            monster_level=monster.level,
        )
        life_ledger.flask_rate_s += lf_rate
    else:
        life_ledger = self_life_ledger
    base_self_degen_s = stats.max_life * (max(0.0, stats.self_life_degen_pct_s) / 100.0)
    if context != "boss" and stats.lose_life_flat_on_kill > 0.0 and not stats.chaos_inoculation:
        base_self_degen_s += stats.lose_life_flat_on_kill * 1.5
    # Avoid double-charging `lose_life_pct_on_kill` (Aurseize / Arvil's Wheel):
    # `stats.life_on_kill_pct` ALREADY subtracts `lose_life_pct_on_kill`, so only net negative on-kill
    # life loss is drained on kills (below at kill time, or here ONLY for the net deficit, NEVER twice!).
    if base_self_degen_s > 0.0:
        self_life_ledger.drain_s += base_self_degen_s
        if life_ledger is not self_life_ledger:
            life_ledger.drain_s += base_self_degen_s
    if context != "boss" and stats.lose_mana_pct_on_kill > 0.0 and not stats.blood_magic:
        _net_mok_pct = (
            0.0 if stats.non_regen_mana_lock else (ts.get("mana_on_kill_pct", 0.0) + gs.get("mana_on_kill_pct", 0.0))
        ) - stats.lose_mana_pct_on_kill
        if _net_mok_pct < 0.0:
            mana_ledger.drain_s += stats.max_mana * (-_net_mok_pct / 100.0) * 1.5

    bz_eff = (
        1.0 + (_ef("Berserk", "rage_effect_pct", 59.0) + 0.5 * by_name["Berserk"].quality) / 100.0
        if "Berserk" in by_name
        else 1.0
    )
    if stats.defensive_styles_mode == "rage_prevent":
        bz_eff *= 0.70
    ic_eq = by_name.get("Infernal Cry")
    ic_sups = [cat.get_support_effect(sn) for sn in ic_eq.supports] if ic_eq is not None else []
    ic_fire = (
        (_ef("Infernal Cry", "empower_extra_fire_pct", 49.0) + 0.5 * ic_eq.quality) / 100.0
        if ic_eq is not None
        else 0.0
    )
    ic_sp = cat.load_skill_spec("Infernal Cry") if ic_eq is not None else None
    ic_mana = (
        ic_sp.row_at(_effective_gem_lv(ic_eq, ic_sp, stats)).mana if (ic_eq is not None and ic_sp is not None) else 0.0
    )
    ic_cd_s = (
        _effective_skill_cooldown_s(ic_eq, ic_sp, stats, ic_sups) if (ic_eq is not None and ic_sp is not None) else 8.0
    )
    ic_raging_cry_rage = sum(se.rage_per_power for se in ic_sups)
    ic_extra_empowered = sum(
        int(se.mechanic_params.get("empowers_additional_uses", 0) or 0)
        for se in ic_sups
        if float(se.mechanic_params.get("ward_cost_flat", 0.0) or 0.0) <= stats.max_ward + 1e-9
    )
    wb_eq = by_name.get("War Banner")
    wb_sups = [cat.get_support_effect(sn) for sn in wb_eq.supports] if wb_eq is not None else []
    wb_glory_req = 100.0 * math.prod(se.banner_glory_mult for se in wb_sups) if wb_eq is not None else 100.0
    wb_dur_s = 10.0 * (math.prod(se.more_duration for se in wb_sups) if wb_sups else 1.0)
    wb_exposure_pct = 0.0
    if wb_eq is not None:
        for _wbs in wb_sups:
            _per1k = float((_wbs.mechanic_params or {}).get("banner_exposure_per_1000_armour_pct", 0.0) or 0.0)
            if _per1k > 0.0:
                _cap_exp = float((_wbs.mechanic_params or {}).get("banner_exposure_cap_pct", 50.0) or 50.0)
                wb_exposure_pct = max(wb_exposure_pct, min(_cap_exp, _per1k * (stats.armour / 1000.0)))
    pack_mob_hp = float(monster.base_life) * (0.5 if context == "clear" else 1.0)
    meginord_sup = next((se for se in p_sups if se.requires_glory > 0.0), None)
    rageforged_sup = next((se for se in p_sups if se.rageforged_rage_cost > 0.0), None)
    combo_sup = next((se for se in p_sups if se.combo_cost > 0), None)
    meg_skills: list[tuple[str, float, float]] = []
    zerphi_skills: list[tuple[str, float, float]] = []
    for eq_m in en_ws:
        for sn in eq_m.supports:
            se_m = cat.get_support_effect(sn)
            if se_m.requires_glory > 0.0:
                if se_m.lineage_mechanic == "zerphis_infamy":
                    z_pct = float(se_m.extra_fields.get("glory_pct_other_life_spent", 0.05) or 0.05)
                    zerphi_skills.append((eq_m.name, se_m.requires_glory, z_pct))
                elif se_m.glory_pct_monster_power > 0.0:
                    meg_skills.append((eq_m.name, se_m.requires_glory, se_m.glory_pct_monster_power))
                break
    sup_rage_on_hit = sum(se.rage_on_melee_hit for se in p_sups)
    cannot_freeze_sup = any(se.cannot_freeze for se in p_sups) or p_cannot_ele_ail
    jagged_flat = (_ef("Jagged Edge", "shard_phys_min", 3.0), _ef("Jagged Edge", "shard_phys_max", 4.0))
    ht_bolt_count = round(_ef("Herald of Thunder", "bolt_count", 3.0)) if ht_eq else 3
    dyn_b = (
        "Archon of Chayula",
        "Infernal Cry",
        "Freezing Mark",
        "Jagged Edge",
        "Into the Breach",
        "War Banner",
        "Shroud",
        "Eclipse",
        "Grim Bargain",
    )
    ws_wep = state.items.get(f"Weapon{ws}") or (state.items.get("Weapon1") if ws == 2 else None)
    has_oro_active = bool(ws_wep is not None and ws_wep.name == "Oro's Sacrifice")
    p_can_break_armour = bool(
        any(
            se.lineage_mechanic in ("breachlords_rift", "uul_netols_embrace")
            or float((se.mechanic_params or {}).get("break_armour_pct_on_freeze_or_electrocute", 0.0) or 0.0) > 0.0
            or float((se.extra_fields or {}).get("chaos_armour_break_pct", 0.0) or 0.0) > 0.0
            or se.sundered_armour
            for se in p_sups
        )
        or stats.tree_stats.get("armour_break_flat", 0.0) > 0.0
        or stats.gear_stats.get("armour_break_on_hit", 0.0) > 0.0
    )
    static_hit_flags = (
        charge_reg_speed_inc == 0.0
        and not any(k in by_name for k in dyn_b)
        and not has_ice_bite
        and meginord_sup is None
        and rageforged_sup is None
        and combo_sup is None
        and stats.vampiric_strikes_cd_s <= 0.0
        and not has_oro_active
        and not curse_entries
        and amark_eq is None
        and p_anc_cd <= 0.0
        and not p_has_combo_builder
        and not p_has_rising_tempest
        and not (stats.inc_dmg_vs_immobilised > 0.0)
        and not (stats.cold_pen_vs_frozen > 0.0)
        and not p_can_break_armour
        and not any(
            se.consume_frenzy_more_speed > 0.0
            or float((se.mechanic_params or {}).get("stoicism_more_dmg_per_s", 0.0) or 0.0) > 0.0
            or float((se.mechanic_params or {}).get("more_spell_dmg_above_90pct_mana", 0.0) or 0.0) > 0.0
            or float((se.mechanic_params or {}).get("more_attack_per_ele_ailment", 0.0) or 0.0) > 0.0
            or float((se.mechanic_params or {}).get("exploit_weakness_more_dmg", 0.0) or 0.0) > 0.0
            or float((se.mechanic_params or {}).get("proj_hit_buff_more_melee", 0.0) or 0.0) > 0.0
            or float((se.mechanic_params or {}).get("melee_hit_buff_more_proj", 0.0) or 0.0) > 0.0
            for se in p_sups
        )
    )
    wp_eq = by_name.get("Withering Presence")
    wp_int = 1.74 - 0.32 * max(0.0, min(1.0, (wp_eq.gem_lv - 4) / 16.0)) if wp_eq is not None else 1.74
    wp_dur = (6.0 + 0.05 * wp_eq.quality) if wp_eq is not None else 6.0
    if has_oro_active or "Infernal Step" in by_name:
        _cc_oro = cc_mod.normalize_campaign_choices(state.campaign_choices)
        _rw_oro = mech.resolve_campaign_rewards(choices=_cc_oro, act_num=state.stage.act_num)
        _pen_oro = mech.act_ele_res_penalty_pct(state.stage.act_num)
        _net_f_oro = min(stats.max_fire_res, stats.fire_res_raw + float(_rw_oro.res_pct["fire"]) + float(_pen_oro))
        oro_fire_res_mult = max(0.0, 1.0 - _net_f_oro / 100.0)
    else:
        oro_fire_res_mult = 0.0
    rd_eq = by_name.get("Rending Dash")
    if rd_eq is not None:
        rd_sp = cat.load_skill_spec("Rending Dash")
        rd_sups = [cat.get_support_effect(sn) for sn in rd_eq.supports]
        rd_cd_s = max(0.5, _effective_skill_cooldown_s(rd_eq, rd_sp, stats, rd_sups))
    else:
        rd_cd_s = 4.1
    has_valako_roar = any(it.name == "Valako's Roar" for it in state.items.values())
    max_fc = max(1, int(stats.max_frenzy_charges))
    base_extra_fc_pct = stats.tree_stats.get("frenzy_extra_gain_chance", 0.0) + stats.gear_stats.get(
        "extra_frenzy_charge_chance_pct", 0.0
    )
    cf_eq = by_name.get("Combat Frenzy")
    if cf_eq is not None:
        _cf_alt = bool(getattr(cf_eq, "alt_quality", False))
        cf_cd_s = max(
            2.0, (7.3 - 0.1 * max(0, min(12, cf_eq.gem_lv - 8))) - (0.05 * float(cf_eq.quality) if _cf_alt else 0.0)
        )
        cf_extra_pct = (0.0 if _cf_alt else 0.5 * float(cf_eq.quality)) + sum(
            cat.get_support_effect(sn).extra_charge_chance * 100.0 for sn in cf_eq.supports
        )
    else:
        cf_cd_s, cf_extra_pct = 6.1, 0.0
    sm_eq = by_name.get("Sniper's Mark")
    if sm_eq is not None:
        sm_extra_acts = sum(cat.get_support_effect(sn).mark_extra_activations for sn in sm_eq.supports)
        sm_extra_pct = sum(cat.get_support_effect(sn).extra_charge_chance * 100.0 for sn in sm_eq.supports)
    else:
        sm_extra_acts, sm_extra_pct = 0, 0.0
    ctw_eq = by_name.get("Cull The Weak")
    ctw_extra_pct = (
        sum(cat.get_support_effect(sn).extra_charge_chance * 100.0 for sn in ctw_eq.supports)
        if ctw_eq is not None
        else 0.0
    )
    ctw_has_spear = "Spears" in stats.weapon_classes
    rd_has_sword = ("One Hand Swords" in stats.weapon_classes) or ("Two Hand Swords" in stats.weapon_classes)
    shade_exp_hit_dmg = 0.0
    if has_shade_sys:
        for _eq_se in en_ws:
            if any(cat.get_support_effect(sn).shade_explosion_on_death for sn in _eq_se.supports):
                _sp_se = cat.load_skill_spec(_eq_se.name)
                if _sp_se.shade_dash_ad_range is not None or _eq_se.name in (
                    "Shroud",
                    "Shadow Extraction",
                    "Duplicity",
                ):
                    _lv_se = _effective_gem_lv(_eq_se, _sp_se, stats)
                    _se_ad = _volatile_shades_ad_pct(_lv_se)
                    _se_hb = _hoist(_eq_se, _se_ad, meginord_ready=False, rageforged_has_rage=False)
                    shade_exp_hit_dmg = max(shade_exp_hit_dmg, _se_hb.total_post_mit)
    has_utilities = bool(
        engage_ws3 is not None
        or "Freezing Mark" in by_name
        or "Sniper's Mark" in by_name
        or "Infernal Cry" in by_name
        or ("Skewer" in by_name and context == "boss")
        or ("Archon of Chayula" in by_name and context == "boss")
        or "War Banner" in by_name
        or "Sandblast" in by_name
        or shroud_eq is not None
        or ecl_eq is not None
        or amark_eq is not None
        or any(not ce["is_aura"] for ce in curse_entries)
    )
    glory_map: dict[str, float] = defaultdict(float)
    if ecl_eq is not None and (grim_eq is not None or shroud_eq is not None):
        glory_map["Eclipse"] = 100.0

    s: dict[str, Any] = defaultdict(float)
    s.update(
        {
            "wb_until": -1.0,
            "sb_until": -1.0,
            "max_self_life_last_q_pct": 0.0,
            "archon_until": -1.0,
            "archon_rec_until": -1.0,
            "fmark_target_until": -1.0,
            "fmark_buff_until": -1.0,
            "smark_target_until": -1.0,
            "sandstorm_until": -1.0,
            "blood_ground_until": -1.0,
            "next_sandstorm_t": 1e9,
            "impale_stacks": deque(),
            "jagged_shards": deque(),
            "bv_blades": deque(),
            "wither_stacks": deque(),
            "shades_rem": [],
            "skill_cd_until": {},
            "skill_cd_charges": {},
            "primary_fast_hits": {},
            "hit_memo": {},
            "ignite_instances": [],
            "poison_instances": [],
            "total_poison_dmg": 0.0,
            "total_non_ailment_dot_dmg": 0.0,
            "armour_break_acc": 0.0,
            "armour_broken_until": -1.0,
            "prev_frz_cnt_ab": 0,
            "active_shock_val": 0.20 * max(0.0, 1.0 + stats.shock_mag_inc_pct / 100.0),
            "stoicism_t": 0.0,
            "es_cost_total": 0.0,
            "es_cost_failed": False,
            "ward_cost_failed": False,
            "ic_extra_empowered": ic_extra_empowered,
            "wb_exposure_pct": wb_exposure_pct,
            "glory": glory_map,
            "primary": primary,
            "by_name": by_name,
            "engage_ws3": engage_ws3,
            "feeder": feeder,
            "feeders_pool": feeders_pool,
            "extractor": extractor,
            "has_ice_bite": has_ice_bite,
            "ice_bite_val": ice_bite_val,
            "meginord_sup": meginord_sup,
            "meg_skills": meg_skills,
            "zerphi_skills": zerphi_skills,
            "uruk_breaks": 0,
            "rageforged_sup": rageforged_sup,
            "combo_sup": combo_sup,
            "imp_blade_sup": imp_blade_sup,
            "sup_rage_on_hit": sup_rage_on_hit,
            "cannot_freeze_sup": cannot_freeze_sup,
            "ht_bolt_count": ht_bolt_count,
            "sb_hit": sb_hit,
            "sb_more_dur": sb_more_dur,
            "ht_hit": ht_hit,
            "hi_hit": hi_hit,
            "ib_hit": ib_hit,
            "wc_sand_hit": wc_sand_hit,
            "wc_blood_dps": wc_blood_dps,
            "wc_more_dur": wc_more_dur,
            "stats": stats,
            "ws3_stats": ws3_stats,
            "monster": monster,
            "monster_power": 20.0 if context == "boss" else (10.0 if context == "expedition" else 5.0),
            "context": context,
            "dur_s": dur_s,
            "tracker": tracker,
            "mana_ledger": mana_ledger,
            "life_ledger": life_ledger,
            "self_life_ledger": self_life_ledger,
            "has_life_drain": has_life_drain,
            "es_drain_ok": es_drain_ok,
            "charge_reg_speed_inc": charge_reg_speed_inc,
            "bz_eff": bz_eff,
            "ic_fire": ic_fire,
            "ic_mana": ic_mana,
            "ic_cd_s": ic_cd_s,
            "ic_raging_cry_rage": ic_raging_cry_rage,
            "purple_per_stack": purple_per_stack,
            "breach_spawn_rate_s": breach_spawn_rate_s,
            "purple_frac": purple_frac,
            "breach_pickup_frac": breach_pickup_frac,
            "purple_buff_dur_s": purple_buff_dur_s,
            "jagged_flat": jagged_flat,
            "wb_glory_req": wb_glory_req,
            "wb_dur_s": wb_dur_s,
            "pack_mob_hp": pack_mob_hp,
            "mob_hp": pack_mob_hp,
            "last_rage_t": -10.0,
            "last_glory_t": -10.0,
            "last_cf_t": -10.0,
            "last_valako_t": -10.0,
            "last_def_style_t": -10.0,
            "last_vamp_boost_t": -1e9,
            "last_crit_t": -10.0,
            "last_proj_attack_hit_t": -1e9,
            "last_melee_attack_hit_t": -1e9,
            "max_fc": max_fc,
            "base_extra_fc_pct": base_extra_fc_pct,
            "frenzy_extra_acc": 0.0,
            "fc_keep_acc": 0.0,
            "cf_cd_s": cf_cd_s,
            "cf_extra_pct": cf_extra_pct,
            "sm_extra_acts": sm_extra_acts,
            "sm_extra_pct": sm_extra_pct,
            "smark_uses_left": 0,
            "ctw_extra_pct": ctw_extra_pct,
            "ctw_has_spear": ctw_has_spear,
            "rd_has_sword": rd_has_sword,
            "parried_until": -1.0,
            "shade_exp_hit_dmg": shade_exp_hit_dmg,
            "frenzy": 1 if (context in ("clear", "expedition") and has_frenzy_charge_generator(state)) else 0,
            "next_rd_frenzy_t": 0.0,
            "rd_cd_s": rd_cd_s,
            "has_oro_active": has_oro_active,
            "oro_fire_res_mult": oro_fire_res_mult,
            "sacrificial_flames": 0,
            "last_oro_frenzy_t": -1.0,
            "es_self_dmg_total": 0.0,
            "es_pool_rem": float(stats.max_es),
            "next_cr_t": cr_interval_s,
            "cr_interval_s": cr_interval_s,
            "curse_entries": curse_entries,
            "amark_eq": amark_eq,
            "am_cw_stacks": am_cw_stacks,
            "am_cw_mag_mult": am_cw_mag_mult,
            "am_mana": am_mana,
            "am_cast_s": am_cast_s,
            "am_cd_s": am_cd_s,
            "am_cw_until": -1.0,
            "next_amark_t": 0.0,
            "archon_cw_hit": archon_cw_hit,
            "next_chayula_will_t": 1e9,
            "last_anc_boost_t": -1e9,
            "culm_skills": culm_skills,
            "culm_combo": {nm: 0 for nm in culm_skills},
            "culm_combo_acc": {nm: 0.0 for nm in culm_skills},
            "culm_combo_acc_last_t": {nm: -1e9 for nm in culm_skills},
            "culm_combo_last_t": {nm: -1e9 for nm in culm_skills},
            "recent_ele_skill_ts": {"fire": -1e9, "cold": -1e9, "lightning": -1e9},
            "p_cannot_gen_fc": p_cannot_gen_fc,
            "p_cannot_inflict_bleed": p_cannot_inflict_bleed,
            "p_anc_cd": p_anc_cd,
            "p_bleed_faster_mult": 1.0 + max(0.0, stats.bleed_faster_pct) / 100.0,
            "next_wither_t": 0.0,
            "wither_hit_acc": 0.0,
            "wither_mag_inc": stats.tree_stats.get("wither_mag_inc", 0.0) / 100.0,
            "wither_chaos_hit_taken": stats.tree_stats.get("wither_chaos_hit_taken", 0.0) > 0.0,
            "no_dot": stats.tree_stats.get("wither_chaos_hit_taken", 0.0) > 0.0,
            "ws3_engage_parried": False,
            "ws3_engage_done": False,
            "static_hit_flags": static_hit_flags,
            "wp_int": wp_int,
            "wp_dur": wp_dur,
            "is_campaign": state.stage.is_campaign,
            "has_utilities": has_utilities,
            "has_valako_roar": has_valako_roar,
            "has_shade_sys": has_shade_sys,
            "shroud_eq": shroud_eq,
            "shroud_cd_s": shroud_cd_s,
            "shroud_shade_dur_s": shroud_shade_dur_s,
            "shroud_mana": shroud_mana,
            "shroud_has_conceal": shroud_has_conceal,
            "ecl_eq": ecl_eq,
            "ecl_base_drain_s": ecl_base_drain_s,
            "ecl_retain_pct": ecl_retain_pct,
            "ecl_cast_s": ecl_cast_s,
            "ecl_mana": ecl_mana,
            "grim_eq": grim_eq,
            "grim_dark_mult": grim_dark_mult,
            "grim_crit_q": grim_crit_q,
            "darkness_cur": float(stats.max_darkness) if has_shade_sys else 0.0,
            "eclipse_active": False,
            "eclipse_t": 0.0,
            "eclipse_cycles": 0,
            "ambush_pending": False,
            "sa_combo_idx": 0,
            "cb_pool": 0.0,
            "skill_dur_only_inc": skill_dur_only_inc,
            "shade_dur_inc": shade_total_dur_inc,
            "inf_shades": inf_shades,
        }
    )

    same_life = life_ledger is self_life_ledger
    _base_life_flat_regen_s = float(life_ledger.flat_regen_s)
    _sac_blood_hist: deque[tuple[float, float]] = deque()
    _sac_blood_window_sum = 0.0

    def _prune_sac_blood(now_t: float) -> float:
        nonlocal _sac_blood_window_sum
        cutoff = now_t - 4.0
        while _sac_blood_hist and _sac_blood_hist[0][0] < cutoff - 1e-9:
            _, old_amt = _sac_blood_hist.popleft()
            _sac_blood_window_sum = max(0.0, _sac_blood_window_sum - old_amt)
        return _sac_blood_window_sum / 16.0

    def _spend(mc: float, lc: float, *, waive_mana_shortfall: bool = False) -> None:
        nonlocal _sac_blood_window_sum
        if stats.blood_magic:
            lc, mc = lc + mc, 0.0
        if mc > 0.0:
            if waive_mana_shortfall:
                mana_ledger.advance_to(s["t"])
                mc = min(max(0.0, mana_ledger.cur), mc)
            if mc > 0.0:
                mana_ledger.spend(s["t"], mc)
        if lc > 0.0:
            life_ledger.spend(s["t"], lc)
            if not same_life:
                self_life_ledger.spend(s["t"], lc)
            if stats.has_sacrifice_of_blood and not stats.life_regen_to_es and not stats.no_life_regen:
                _sac_blood_hist.append((s["t"], lc))
                _sac_blood_window_sum += lc

    def _advance() -> None:
        prev_mana_cur = mana_ledger.cur
        prev_mana_t = mana_ledger.now_t
        if not stats.blood_magic:
            mana_ledger.advance_to(s["t"])
        if has_life_drain:
            if stats.has_sacrifice_of_blood and not stats.life_regen_to_es and not stats.no_life_regen:
                _sb_regen = _prune_sac_blood(s["t"])
                life_ledger.flat_regen_s = _base_life_flat_regen_s + _sb_regen
                if not same_life:
                    self_life_ledger.flat_regen_s = _base_life_flat_regen_s + _sb_regen
            dr = (0.001 * stats.max_life * s["rage"]) if "Berserk" in by_name else 0.0
            dr += stats.max_life * (max(0.0, stats.self_life_degen_pct_s) / 100.0)
            if caustic_mana_life_pct > 0.0 and not stats.blood_magic:
                dt_adv = s["t"] - prev_mana_t
                if mana_ledger.cur < mana_ledger.pool_max - 1e-6:
                    caustic_mps = reg_mf_rate
                elif prev_mana_cur < mana_ledger.pool_max - 1e-6 and dt_adv > 1e-9:
                    caustic_mps = min(reg_mf_rate, (mana_ledger.pool_max - prev_mana_cur) / dt_adv)
                else:
                    caustic_mps = 0.0
                dr += caustic_mps * (caustic_mana_life_pct / 100.0)
            life_ledger.drain_s = dr
            life_ledger.advance_to(s["t"])
            if not same_life:
                self_life_ledger.drain_s = dr
                self_life_ledger.advance_to(s["t"])

    def _advance_darkness_and_shades(dt_s: float) -> None:
        if not has_shade_sys or dt_s <= 0.0:
            return
        max_d = float(stats.max_darkness)
        in_ecl = bool(s["eclipse_active"])
        if not in_ecl and s["shades_rem"]:
            prev_n = len(s["shades_rem"])
            s["shades_rem"] = [r - dt_s for r in s["shades_rem"] if r - dt_s > 1e-9]
            expired_n = prev_n - len(s["shades_rem"])
            if expired_n > 0 and s["shade_exp_hit_dmg"] > 0.0:
                s["total_direct_dmg"] += s["shade_exp_hit_dmg"] * expired_n
        recent_crit = (s["t"] - s["last_crit_t"]) <= 4.0
        regen_s = 3.0 if (grim_eq is not None and recent_crit) else 0.0
        if in_ecl:
            rem_dt = dt_s
            ecl_t = float(s["eclipse_t"])
            dark = float(s["darkness_cur"])
            net_gain = regen_s * 0.20
            while rem_dt > 1e-9 and dark > 1e-9:
                if ecl_t < 3.0 - 1e-9:
                    seg = min(rem_dt, 3.0 - ecl_t)
                    dark = min(max_d, dark + net_gain * seg)
                    ecl_t += seg
                    rem_dt -= seg
                else:
                    step_k = int(ecl_t - 3.0 + 1e-9)
                    next_edge = 3.0 + float(step_k + 1)
                    seg = min(rem_dt, max(1e-6, next_edge - ecl_t))
                    drain_r = ecl_base_drain_s * (1.0 + step_k) - net_gain
                    if drain_r > 0.0 and dark <= drain_r * seg:
                        ecl_t += dark / drain_r
                        dark = 0.0
                        in_ecl = False
                        break
                    dark = min(max_d, max(0.0, dark - drain_r * seg))
                    ecl_t += seg
                    rem_dt -= seg
            s["darkness_cur"] = dark
            s["eclipse_t"] = ecl_t
            if dark <= 1e-9:
                s["eclipse_active"] = False
        else:
            if regen_s > 0.0:
                cur_d = float(s["darkness_cur"])
                new_d = min(max_d, cur_d + regen_s * dt_s)
                gained = max(0.0, new_d - cur_d)
                s["darkness_cur"] = new_d
                if ecl_eq is not None and gained > 0.0:
                    s["glory"]["Eclipse"] = min(100.0, s["glory"]["Eclipse"] + gained)

    s["spend"] = _spend
    s["advance"] = _advance
    s["advance_dark_shades"] = _advance_darkness_and_shades
    return s


def _gain_frenzy(s: dict[str, Any], base_amt: int, max_fc: int, extra_pct: float = 0.0) -> int:
    """Add Frenzy Charges with deterministic fractional carry for extra-charge chances."""
    if base_amt <= 0 or max_fc <= 0:
        return int(s["frenzy"])
    eff_extra = max(0.0, float(extra_pct))
    total_amt = base_amt
    if eff_extra > 0.0:
        s["frenzy_extra_acc"] = float(s.get("frenzy_extra_acc", 0.0)) + float(base_amt) * (eff_extra / 100.0)
        bonus = int(s["frenzy_extra_acc"])
        if bonus > 0:
            s["frenzy_extra_acc"] -= bonus
            total_amt += bonus
    s["frenzy"] = min(max_fc, int(s["frenzy"]) + total_amt)
    return int(s["frenzy"])


def _spawn_shade(s: dict[str, Any], shade_dur_s: float, shade_limit: int) -> None:
    if shade_limit <= 0:
        return
    sh = s["shades_rem"]
    if len(sh) >= shade_limit:
        sh.pop(0)
        if s.get("shade_exp_hit_dmg", 0.0) > 0.0:
            s["total_direct_dmg"] += s["shade_exp_hit_dmg"]
    sh.append(shade_dur_s)


_SKILL_ELE_TYPES: dict[str, tuple[str, ...]] = {
    "Infernal Step": ("fire",),
    "Infernal Cry": ("fire",),
    "Flammability": ("fire",),
    "Freezing Mark": ("cold",),
}


@functools.lru_cache(maxsize=256)
def _skill_ele_types(skill_name: str) -> tuple[str, ...]:
    """Return elemental skill types (fire/cold/lightning) from Priority-1 gem tags and conversions."""
    found: set[str] = set(_SKILL_ELE_TYPES.get(skill_name, ()))
    try:
        meta = gm.get_gem_meta(skill_name)
    except KeyError:
        meta = None
    if meta is not None:
        for tag in meta.tags or ():
            tl = str(tag).strip().lower()
            if tl in ("fire", "cold", "lightning"):
                found.add(tl)
    try:
        sp = cat.load_skill_spec(skill_name)
    except KeyError:
        sp = None
    if sp is not None:
        for dsts in (sp.skill_conversions or {}).values():
            for dt_k, frac in dsts.items():
                if frac > 0.0 and dt_k in ("fire", "cold", "lightning"):
                    found.add(dt_k)
    return tuple(sorted(found))


def _record_recent_ele_skill(s: dict[str, Any], skill_name: str, t: float) -> None:
    """Record elemental skill types used at time ``t`` for Rising Tempest (past 8s window)."""
    etypes = _skill_ele_types(skill_name)
    if etypes:
        rts = s["recent_ele_skill_ts"]
        for et in etypes:
            rts[et] = t


def _step_utility_casts(s: dict[str, Any], primary_shade_limit: int) -> bool:
    """Execute one ready opener/utility cast (WS3 Engage, Marks, Warcry, Skewer, Shroud, Eclipse, Archon, Banner, Sandblast)."""
    if not s["has_utilities"]:
        return False
    by, t, dur_s, stats, monster, ctx = s["by_name"], s["t"], s["dur_s"], s["stats"], s["monster"], s["context"]

    def _done(dt: float, mc: float = 0.0, lc: float = 0.0, reset_ch: bool = False) -> bool:
        step = min(dt, dur_s - t)
        s["spend"](mc, lc)
        s["advance_dark_shades"](step)
        s["t"] += step
        s["advance"]()
        if reset_ch:
            s["continuous_channel_s"] = 0.0
        return True

    if s["engage_ws3"] and s["ws3_stats"] and not s["ws3_engage_done"]:
        eh = evaluate_skill_hit(s["ws3_stats"], s["engage_ws3"], monster, context=ctx)
        s["total_direct_dmg"] += eh.total_post_mit
        s["ws3_engage_done"], s["ws3_engage_parried"] = True, s["ws3_stats"].greentusk_parry_engage
        if s["ws3_engage_parried"]:
            parried_extra = max(stats.parried_debuff_extra_s, s["ws3_stats"].parried_debuff_extra_s)
            s["parried_until"] = t + 2.0 + 1.0 + parried_extra
            eng_lv = int(s["engage_ws3"].gem_lv)
            eng_fc = 3 if eng_lv >= 16 else (2 if eng_lv >= 8 else 1)
            _gain_frenzy(s, eng_fc, s["max_fc"], s["base_extra_fc_pct"])
        return _done(max(0.20, eh.attack_time_s), eh.mana_cost, eh.life_cost)
    # Wave 21: Self-cast / triggered Curses & Assassin's Mark cadence
    for ce in s["curse_entries"]:
        if ce["is_aura"] or t < ce["next_cast_t"] - 1e-9:
            continue
        if ce["is_triggered"]:
            if t >= ce["active_until"] - 1e-6:
                ce["active_from"] = t + ce["delay_s"]
                ce["active_until"] = ce["active_from"] + ce["dur_s"]
                ce["next_cast_t"] = t + max(2.0, ce["dur_s"] * 0.85)
            continue
        if t >= ce["active_until"] - ce["delay_s"]:
            _done(ce["cast_s"], ce["mana"])
            _record_recent_ele_skill(s, ce["name"], s["t"])
            ce["active_from"] = s["t"] + ce["delay_s"]
            ce["active_until"] = ce["active_from"] + ce["dur_s"]
            ce["next_cast_t"] = s["t"] + max(1.0, ce["dur_s"] - ce["delay_s"])
            return True
    if s["amark_eq"] is not None and t >= s["next_amark_t"] - 1e-9 and t >= s["am_cw_until"] - 1.0:
        if s["am_cast_s"] > 0.0:
            _done(s["am_cast_s"], s["am_mana"])
        s["am_cw_until"] = s["t"] + 8.0
        s["next_amark_t"] = s["t"] + max(4.0, s["am_cd_s"])
        if s["am_cast_s"] > 0.0:
            return True
    if (
        s["ecl_eq"] is not None
        and not s["eclipse_active"]
        and s["glory"]["Eclipse"] >= 100.0 - 1e-9
        and s["darkness_cur"] > 1e-6
    ):
        _done(s["ecl_cast_s"], s["ecl_mana"], reset_ch=True)
        s["eclipse_active"] = True
        s["eclipse_t"] = 0.0
        s["eclipse_cycles"] += 1
        ret = (s["eclipse_cycles"] * s["ecl_retain_pct"]) // 100 > (
            (s["eclipse_cycles"] - 1) * s["ecl_retain_pct"]
        ) // 100
        s["glory"]["Eclipse"] = 40.0 if ret else 0.0
        return True
    if s["shroud_eq"] is not None and t >= s["next_shroud_t"] - 1e-9 and not s["eclipse_active"]:
        sp_sh = cat.load_skill_spec("Shroud")
        sh_dt = max(0.15, mech.attack_time_s(max(0.5, stats.loadout.weapon_aps), sp_sh.base_as_mult, 0.0, 1.0))
        _done(sh_dt, s["shroud_mana"])
        _spawn_shade(s, s["shroud_shade_dur_s"], primary_shade_limit)
        s["ambush_pending"] = True
        if s["shroud_has_conceal"] or s["darkness_cur"] < float(stats.max_darkness):
            cur_d = float(s["darkness_cur"])
            new_d = min(float(stats.max_darkness), cur_d + (10.0 if s["shroud_has_conceal"] else 5.0))
            s["darkness_cur"] = new_d
            if s["ecl_eq"] is not None:
                s["glory"]["Eclipse"] = min(100.0, s["glory"]["Eclipse"] + max(0.0, new_d - cur_d))
        s["next_shroud_t"] = s["t"] + s["shroud_cd_s"]
        return True
    if (
        (fm := by.get("Freezing Mark"))
        and t >= s["next_fmark_t"] - 1e-9
        and t >= max(s["fmark_target_until"], s["fmark_buff_until"])
    ):
        sp = cat.load_skill_spec("Freezing Mark")
        sups_fm = [cat.get_support_effect(sn) for sn in fm.supports]
        fm_dur = 8.0 * (math.prod(se.more_duration for se in sups_fm) if sups_fm else 1.0)
        fm_cd = max(0.50, _effective_skill_cooldown_s(fm, sp, stats, sups_fm))
        _done(sp.cast_time_s or 0.50, sp.row_at(fm.gem_lv).mana)
        _record_recent_ele_skill(s, "Freezing Mark", s["t"])
        s["fmark_target_until"], s["next_fmark_t"] = s["t"] + fm_dur, s["t"] + fm_cd
        return True
    if (sm := by.get("Sniper's Mark")) and t >= s["next_smark_t"] - 1e-9 and t >= s["smark_target_until"]:
        sp = cat.load_skill_spec("Sniper's Mark")
        sups_sm = [cat.get_support_effect(sn) for sn in sm.supports]
        sm_dur = 8.0 * (math.prod(se.more_duration for se in sups_sm) if sups_sm else 1.0)
        sm_cd = max(0.50, _effective_skill_cooldown_s(sm, sp, stats, sups_sm))
        _done(sp.cast_time_s or 0.50, sp.row_at(_effective_gem_lv(sm, sp, stats)).mana)
        s["smark_target_until"], s["smark_crit_acc"], s["next_smark_t"] = (
            s["t"] + sm_dur,
            0.0,
            s["t"] + sm_cd,
        )
        s["smark_uses_left"] = 1 + int(s["sm_extra_acts"])
        return True
    if "Infernal Cry" in by and t >= s["next_warcry_t"] - 1e-9 and s["empowered_left"] <= 0:
        _done(0.80, s["ic_mana"], reset_ch=True)
        _record_recent_ele_skill(s, "Infernal Cry", s["t"])
        ic_emp_count = (
            max(1, min(50, int(s["monster_power"])) // 10)
            + int(stats.ruin_extra_empowered)
            + int(s.get("ic_extra_empowered", 0))
        )
        s["empowered_left"], s["next_warcry_t"] = ic_emp_count, s["t"] + s["ic_cd_s"]
        if s["ic_raging_cry_rage"] > 0.0:
            s["rage"] = min(float(stats.max_rage), s["rage"] + s["monster_power"] * s["ic_raging_cry_rage"])
            s["max_rage_reached"] = max(s["max_rage_reached"], s["rage"])
        return True
    if (skw := by.get("Skewer")) and ctx == "boss" and t >= s["next_skewer_t"] - 1e-9 and s["weakness_rem"] <= 0.0:
        sups = [cat.get_support_effect(sn) for sn in skw.supports]
        meg = next((se for se in sups if se.requires_glory > 0.0), None)
        rf = next((se for se in sups if se.rageforged_more > 1.0), None)
        meg_key = f"meg:{skw.name}"
        meg_ok = meg is None or s["glory"][meg_key] >= meg.requires_glory - 1e-9
        rf_ok = rf is None or s["rage"] >= rf.rageforged_rage_cost
        if meg and meg_ok:
            s["glory"][meg_key] -= meg.requires_glory
        if rf and rf_ok:
            s["rage"] -= rf.rageforged_rage_cost * (1.0 - rf.rageforged_free_chance)
        sh = evaluate_skill_hit(stats, skw, monster, context=ctx, meginord_ready=meg_ok, rageforged_has_rage=rf_ok)
        s["total_direct_dmg"] += sh.total_post_mit
        sk_sp = cat.load_skill_spec("Skewer")
        sk_raw_cd = _effective_skill_cooldown_s(skw, sk_sp, stats, sups)
        if sk_raw_cd > 0.0:
            sk_cd = max(1.0, sk_raw_cd)
        else:
            sk_cdr = (
                stats.tree_stats.get("cdr_inc", 0.0)
                + stats.gear_stats.get("cdr", 0.0)
                + stats.gear_stats.get("cdr_inc", 0.0)
            ) / 100.0 + sum(se.inc_cdr for se in sups)
            sk_cd = max(1.0, 15.0 / max(0.10, (1.0 + sk_cdr) * _sup_cdr_mult(sups)))
        _done(max(0.20, sh.attack_time_s), sh.mana_cost, sh.life_cost, reset_ch=True)
        s["weakness_rem"] = sk_sp.weakness_hp_pct * float(monster.base_life)
        s["next_skewer_t"] = s["t"] + sk_cd
        return True
    if (
        "Archon of Chayula" in by
        and ctx == "boss"
        and s["glory"]["Archon of Chayula"] >= 100.0
        and t >= max(s["archon_until"], s["archon_rec_until"])
    ):
        dt = min(1.0, dur_s - t)
        s["archon_cast_s"] += dt
        _done(dt, reset_ch=True)
        s["glory"]["Archon of Chayula"], s["archon_until"], s["archon_rec_until"] = 0.0, s["t"] + 10.0, s["t"] + 30.0
        s["next_chayula_will_t"] = s["t"] + 3.0
        return True
    if "War Banner" in by and s["glory"]["War Banner"] >= s["wb_glory_req"] and t >= s["wb_until"]:
        _done(1.0, reset_ch=True)
        s["glory"]["War Banner"], s["wb_until"] = 0.0, s["t"] + s["wb_dur_s"]
        return True
    if (sb := by.get("Sandblast")) and s["glory"]["Sandblast"] >= 100.0 and t >= s["sb_until"]:
        sp = cat.load_skill_spec("Sandblast")
        _done(sp.cast_time_s or 0.75, sp.row_at(sb.gem_lv).mana, reset_ch=True)
        s["glory"]["Sandblast"], s["sb_until"], s["next_sb_tick_t"] = (
            0.0,
            s["t"] + 10.0 * s["sb_more_dur"],
            s["t"] + 0.15,
        )
        return True
    return False


_BASE_HIT_KEYS = _toks(
    "context rage rage_effect_mult jagged_flat_phys purple_flame_extra_chaos_per_stack "
    "enemy_maimed moving surrounded channel_s rage_below_max_override self_low_life grim_crit_inc is_ambush"
)
_DYN_HIT_KEYS = _toks(
    "frenzy_charges charge_reg_speed_inc archon_active empowered_extra_fire freezing_mark_active "
    "ice_bite_extra_cold jagged_shards purple_flames enemy_low_life enemy_bleeding enemy_frozen "
    "war_banner_active meginord_ready rageforged_has_rage combo_consumed"
)


def _evaluate_step_hit(
    s: dict[str, Any], active_eq: EquippedSkill, meta: tuple[Any, ...], cond: tuple[Any, ...]
) -> tuple[HitBreakdown, float, float, float, float, float, float, float, float]:
    """Fast template-cached hit evaluator factoring exact linear post-pipeline scalars outside `_hit_memo`."""
    a_spec, _, has_burg, burg_p, uses_ll, uses_bl, uses_frz, e_maimed, rage_lin, has_rbm = meta[:10]
    tpl: _SkillHitTemplate = meta[18]
    (
        bleed_on,
        is_mov,
        is_surr,
        ban_on,
        meg_ok,
        rf_ok,
        combo_u,
        att_m,
        chan_s,
        shock_m,
        _wither_st,
        ext_p,
        amb_m,
        g_cr,
        s_ll,
        is_amb,
        vamp_on,
        oro_ef,
    ) = (
        cond[7],
        *cond[9:],
    )
    rage_k = int(s["rage"])
    rb_flag = (s["rage"] < s["stats"].max_rage - 1e-6) if has_rbm else False
    # Compute active Curse / Critical Weakness / Clear-Defy state for this hit
    t_now = s["t"]
    cur_arm_red = 0.0
    cur_ele_res_d = 0.0
    cur_ch_res_d = 0.0
    enemy_cursed = False
    for ce in s["curse_entries"]:
        if ce["active_from"] <= t_now <= ce["active_until"]:
            enemy_cursed = True
            cur_arm_red += ce["armour_red"]
            cur_ele_res_d += ce["ele_res_delta"]
            cur_ch_res_d += ce["chaos_res_delta"]
    cw_stacks = s["am_cw_stacks"] if t_now <= s["am_cw_until"] else 0.0
    cw_mag_m = s["am_cw_mag_mult"] if cw_stacks > 0.0 else 1.0
    use_clear_defy_prob = (s["context"] != "boss") and (not s["stats"].surrounded_boss_active)
    anc_boost_on = False
    if s["p_anc_cd"] > 0.0 and active_eq is s["primary"] and t_now - s["last_anc_boost_t"] >= s["p_anc_cd"] - 1e-9:
        anc_boost_on = True
        s["last_anc_boost_t"] = t_now
    if tpl.combo_builder_more_per_combo > 0.0:
        cname = active_eq.name
        if t_now - s["culm_combo_last_t"].get(cname, -1e9) > 6.0 + 1e-9:
            s["culm_combo"][cname] = 0
            s["culm_combo_acc"][cname] = 0.0
        cur_combo = int(s["culm_combo"].get(cname, 0))
        # PoB2 `sup_dex.lua:1670,1702`: Culmination expends/resets all Combo on use.
        s["culm_combo"][cname] = 0
        s["culm_combo_acc"][cname] = 0.0
    else:
        cur_combo = 0
    rt_types = (
        sum(1 for ts_v in s["recent_ele_skill_ts"].values() if t_now - ts_v <= 8.0 + 1e-9)
        if tpl.rising_tempest_more_per_type > 0.0
        else 0
    )
    e_ab = t_now < float(s.get("armour_broken_until", -1.0))
    e_chilled = t_now < s["tracker"].chill_until_t
    e_ignited = bool(
        s["tracker"].ignite_events and s["tracker"]._queue_prob(s["tracker"].ignite_events, t_now, 5.0) > 0.10
    )
    e_elec = bool(s["stats"].has_external_electrocute_source and (t_now < s["tracker"].freeze_until_t or shock_m > 1.0))
    above_90m = (
        s["mana_ledger"].cur >= 0.90 * s["mana_ledger"].pool_max - 1e-6 if s["mana_ledger"].pool_max > 0.0 else True
    )
    stoic_t_k = (
        round(min(tpl.stoicism_more_cap / max(1e-6, tpl.stoicism_more_per_s), float(s.get("stoicism_t", 0.0))), 1)
        if tpl.stoicism_more_per_s > 0.0
        else 0.0
    )
    ban_exp_k = float(s.get("wb_exposure_pct", 0.0)) if ban_on else 0.0
    recent_proj_hit = (
        tpl.pursuit_more_melee > 0.0
        and (t_now - float(s.get("last_proj_attack_hit_t", -1e9))) <= tpl.pursuit_window_s + 1e-9
    )
    recent_melee_hit = (
        tpl.retreat_more_proj > 0.0
        and (t_now - float(s.get("last_melee_attack_hit_t", -1e9))) <= tpl.retreat_window_s + 1e-9
    )
    fast_ok = (
        s["static_hit_flags"]
        and active_eq is s["primary"]
        and rage_lin
        and not (uses_ll or uses_bl or uses_frz)
        and g_cr == 0.0
        and not s_ll
        and (not is_amb or s["stats"].ambush_lucky_frac == 0.0)
        and not vamp_on
        and oro_ef == 0.0
        and not enemy_cursed
        and cw_stacks == 0.0
        and not anc_boost_on
        and cur_combo == 0
        and rt_types == 0
        and not e_ab
        and ban_exp_k == 0.0
        and tpl.stoicism_more_per_s == 0.0
        and tpl.more_spell_dmg_above_90pct_mana == 0.0
        and tpl.more_attack_per_ele_ailment == 0.0
        and tpl.exploit_weakness_more_dmg == 0.0
        and tpl.pursuit_more_melee == 0.0
        and tpl.retreat_more_proj == 0.0
    )
    cache, memo_r = (s["primary_fast_hits"] if fast_ok else s["hit_memo"]), (0 if (fast_ok or rage_lin) else rage_k)
    fr_k = s["frenzy"] if (s["charge_reg_speed_inc"] > 0.0 or tpl.consume_frenzy_more_speed > 0.0) else 0
    ckey: Any = (
        rb_flag
        if fast_ok
        else (
            id(active_eq),
            memo_r,
            rb_flag,
            1.0 if rage_lin else s["bz_eff"],
            fr_k,
            *cond[:15],
            e_maimed,
            g_cr,
            s_ll,
            is_amb,
            vamp_on,
            oro_ef,
            enemy_cursed,
            round(cur_arm_red, 1),
            round(cur_ele_res_d, 2),
            round(cur_ch_res_d, 2),
            cw_stacks,
            cur_combo,
            rt_types,
            anc_boost_on,
            use_clear_defy_prob,
            e_ab,
            e_chilled if tpl.more_attack_per_ele_ailment > 0.0 else False,
            e_ignited if (tpl.more_attack_per_ele_ailment > 0.0 or tpl.has_solerais_spite) else False,
            e_elec if tpl.more_attack_per_ele_ailment > 0.0 else False,
            above_90m if tpl.more_spell_dmg_above_90pct_mana > 0.0 else True,
            stoic_t_k,
            round(ban_exp_k, 1),
            recent_proj_hit,
            recent_melee_hit,
        )
    )
    if (base_hit := cache.get(ckey)) is None:
        if fast_ok:
            base_hit = _evaluate_template_hit(
                tpl,
                s["stats"],
                active_eq,
                s["monster"],
                context=s["context"],
                rage=float(memo_r),
                rage_effect_mult=s["bz_eff"],
                jagged_flat_phys=s["jagged_flat"],
                purple_flame_extra_chaos_per_stack=s["purple_per_stack"],
                enemy_maimed=e_maimed,
                moving=is_mov,
                surrounded=is_surr,
                channel_s=-1.0 if has_burg else 0.0,
                rage_below_max_override=rb_flag if has_rbm else None,
                self_low_life=s_ll,
                grim_crit_inc=g_cr,
                is_ambush=is_amb,
                use_clear_defy_lucky_prob=use_clear_defy_prob,
            )
        else:
            base_hit = _evaluate_template_hit(
                tpl,
                s["stats"],
                active_eq,
                s["monster"],
                context=s["context"],
                rage=float(memo_r),
                rage_effect_mult=s["bz_eff"],
                frenzy_charges=int(s["frenzy"]),
                charge_reg_speed_inc=s["charge_reg_speed_inc"],
                archon_active=cond[0],
                empowered_extra_fire=cond[1],
                extra_fire_gain=oro_ef,
                vampiric_boost=vamp_on,
                freezing_mark_active=cond[2],
                ice_bite_extra_cold=cond[3],
                jagged_shards=cond[4],
                jagged_flat_phys=s["jagged_flat"],
                purple_flames=cond[5],
                purple_flame_extra_chaos_per_stack=s["purple_per_stack"],
                enemy_low_life=cond[6],
                enemy_bleeding=bleed_on,
                enemy_frozen=cond[8],
                enemy_maimed=e_maimed,
                enemy_armour_broken=e_ab,
                moving=is_mov,
                surrounded=is_surr,
                channel_s=-1.0 if has_burg else 0.0,
                war_banner_active=ban_on,
                meginord_ready=meg_ok,
                rageforged_has_rage=rf_ok,
                combo_consumed=combo_u,
                rage_below_max_override=rb_flag if has_rbm else None,
                self_low_life=s_ll,
                grim_crit_inc=g_cr,
                is_ambush=is_amb,
                combo_stacks=cur_combo,
                recent_ele_skill_types=rt_types,
                ancestral_boost=anc_boost_on,
                enemy_cursed=enemy_cursed,
                enemy_armour_reduction_flat=cur_arm_red,
                enemy_ele_res_delta=cur_ele_res_d,
                enemy_chaos_res_delta=cur_ch_res_d,
                crit_weakness_stacks=cw_stacks,
                crit_weakness_mag_mult=cw_mag_m,
                use_clear_defy_lucky_prob=use_clear_defy_prob,
                enemy_chilled=e_chilled,
                enemy_ignited=e_ignited,
                enemy_electrocuted=e_elec,
                stoicism_s=stoic_t_k if tpl.stoicism_more_per_s > 0.0 else None,
                above_90pct_mana=above_90m,
                banner_exposure_pct=ban_exp_k,
                recent_proj_attack_hit=recent_proj_hit,
                recent_melee_attack_hit=recent_melee_hit,
            )
        cache[ckey] = base_hit

    g_scale = att_m * amb_m * (1.0 + min(burg_p[1], burg_p[0] * chan_s) if (has_burg and chan_s > 0.0) else 1.0)
    if rage_lin and rage_k > 0 and a_spec.is_attack and (eff_r := mech.effective_rage(float(rage_k), s["bz_eff"])) > 0:
        g_scale *= 1.0 + 0.01 * eff_r

    h_pre_p, ele_s = base_hit.pre_phys * g_scale, g_scale * shock_m
    h_pc, h_pf, h_pl = base_hit.post_cold * ele_s, base_hit.post_fire * ele_s, base_hit.post_light * ele_s
    wither_hit_mult = (
        1.0 + 0.05 * min(10, max(0, _wither_st)) * (1.0 + s["wither_mag_inc"])
        if (_wither_st > 0 and s["wither_chaos_hit_taken"])
        else 1.0
    )
    h_pch = base_hit.post_chaos * ele_s * wither_hit_mult
    if h_pre_p == 0.0 and ext_p == 0.0:
        h_pp = 0.0
    elif g_scale == 1.0 and ext_p == 0.0:
        h_pp = base_hit.post_phys * shock_m
    else:
        pre_i = h_pre_p * base_hit.crit_mult + ext_p
        pdr = mech.enemy_armour_reduction(s["monster"].armour, pre_i, fully_broken=e_ab)
        _pt_ab = mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC if e_ab else 0.0
        _em_pp = tpl.echo_hit_mult
        h_pp = (
            pre_i
            * (1.0 - pdr)
            * (1.0 + _pt_ab + (0.15 if (bleed_on and uses_bl) else 0.0))
            * shock_m
            * base_hit.hit_chance
            * _em_pp
        )
    if e_ab and tpl.exploit_weakness_more_dmg > 0.0:
        # Exploit Weakness consumes Enemy Fully Broken Armour on hit.
        s["armour_broken_until"] = -1.0
    return base_hit, g_scale, h_pre_p, h_pp, h_pc, h_pf, h_pl, h_pch, h_pp + h_pc + h_pf + h_pl + h_pch


def _step_herald_effects(
    s: dict[str, Any],
    single_target_dmg: float,
    b_dps: float,
    dt: float,
    n_hits: int,
    *,
    single_hit_dmg: float | None = None,
    grasp_exp_dmg: float = 0.0,
    can_gain_frenzy: bool = True,
) -> None:
    """Update Clear/Expedition pack mob HP, overkill, on-kill recovery, Grasp of Darkness, and all 5 Heralds."""
    by, stats, monster, t, tr = s["by_name"], s["stats"], s["monster"], s["t"], s["tracker"]
    s["mob_bl"] = min(float(monster.base_life), s["mob_bl"] + b_dps * dt)
    if "Herald of Chayula" in by:
        s["mob_decay"] += _extra_field(by, "Herald of Chayula", "decay_per_hit", 108.0, stats) * n_hits
    s["mob_hp"] -= single_target_dmg + b_dps * dt
    if s["hot_bolts"] > 0 and s["ht_hit"]:
        s["total_herald_dmg"] += s["ht_hit"].total_post_mit
        tr.on_herald_hit(t, "thunder", total_dmg=s["ht_hit"].total_post_mit, light_dmg=s["ht_hit"].post_light)
        s["hot_bolts"] -= 1
    # Priority-1 `Blade_of_Night.txt:127-135`: Grasp of Darkness explodes ONLY on Kill or Immobilise (Frozen)!
    frozen_now = t < tr.freeze_until_t
    killed_now = s["mob_hp"] <= 0.0
    if grasp_exp_dmg > 0.0 and (killed_now or frozen_now):
        s["total_direct_dmg"] += grasp_exp_dmg
        if s["has_shade_sys"]:
            cur_d = float(s["darkness_cur"])
            new_d = min(float(stats.max_darkness), cur_d + 3.0)
            s["darkness_cur"] = new_d
            if s["ecl_eq"] is not None:
                s["glory"]["Eclipse"] = min(100.0, s["glory"]["Eclipse"] + max(0.0, new_d - cur_d))
    if not killed_now:
        return

    # On-kill recovery / drain: net `life_on_kill_pct` (single source of truth; no double-charge on Aurseize/Arvil's Wheel)
    if stats.life_on_kill_pct > 0.0:
        lok = stats.max_life * (stats.life_on_kill_pct / 100.0)
        s["life_ledger"].on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=lok)
        if s["self_life_ledger"] is not s["life_ledger"]:
            s["self_life_ledger"].on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=lok)
    elif stats.life_on_kill_pct < 0.0 and not stats.chaos_inoculation:
        lok_loss = stats.max_life * (-stats.life_on_kill_pct / 100.0)
        s["self_life_ledger"].spend(t, lok_loss)
        if s["self_life_ledger"] is not s["life_ledger"]:
            s["life_ledger"].spend(t, lok_loss)
    mok_pct = stats.tree_stats.get("mana_on_kill_pct", 0.0) + stats.gear_stats.get("mana_on_kill_pct", 0.0)
    mok_flat = stats.tree_stats.get("mana_on_kill", 0.0) + stats.gear_stats.get("mana_on_kill", 0.0)
    mok = stats.max_mana * (mok_pct / 100.0) + mok_flat
    if mok > 0.0 and not stats.blood_magic and not stats.non_regen_mana_lock:
        s["mana_ledger"].on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=mok)
    mrem_globe = float(s.get("mrem_per_globe", 0.0) or 0.0)
    if mrem_globe > 0.0 and not stats.blood_magic and not stats.non_regen_mana_lock:
        ps, pi = tr.ailment_probs(t) if (tr.shock_events or tr.ignite_events) else (0.0, 0.0)
        no_ch, no_fr = (0.0 if t < tr.chill_until_t else 1.0), (0.0 if t < tr.freeze_until_t else 1.0)
        p_ail = 1.0 - no_ch * no_fr * (1.0 - ps) * (1.0 - pi)
        if p_ail > 0.0:
            s["mana_ledger"].on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=mrem_globe * 0.25 * p_ail)
    if "Cull The Weak" in by and can_gain_frenzy and s["ctw_has_spear"]:
        _gain_frenzy(s, 1, s["max_fc"], s["base_extra_fc_pct"] + s["ctw_extra_pct"])
    if (
        can_gain_frenzy
        and s["rd_has_sword"]
        and s["context"] in ("clear", "expedition")
        and "Rending Dash" in by
        and t >= s["next_rd_frenzy_t"] - 1e-9
    ):
        _gain_frenzy(s, 2 if s["context"] == "expedition" else 1, s["max_fc"], s["base_extra_fc_pct"])
        s["next_rd_frenzy_t"] = t + s["rd_cd_s"]
    # Shroud resets CD on kill when on cooldown and not in Stealth (`Shroud.txt:39`).
    if s["shroud_eq"] is not None and not s["ambush_pending"] and s["next_shroud_t"] > t:
        s["next_shroud_t"] = t

    overkill, ts, gs = max(0.0, -s["mob_hp"]), stats.tree_stats, stats.gear_stats
    if (hb := by.get("Herald of Blood")) and s["mob_bl"] > 0.0:
        hm = math.prod((e := cat.get_support_effect(sn)).more_damage * e.more_phys * e.more_area for sn in hb.supports)
        hi = 1.0 + sum(ts.get(k, 0.0) for k in ("inc_phys", "inc_attack", "inc_area", "herald_dmg_inc")) / 100.0
        rp_v = (
            0.5
            * (
                _extra_field(by, "Herald of Blood", "phys_min", 107.0, stats)
                + _extra_field(by, "Herald of Blood", "phys_max", 160.0, stats)
            )
            * hi
            * hm
        )
        hd = (
            rp_v * (1.0 - mech.enemy_armour_reduction(monster.armour, rp_v)) + (0.15 + 0.002 * hb.quality) * s["mob_bl"]
        )
        s["total_herald_dmg"] += hd
        tr.on_herald_hit(t, "blood", total_dmg=hd, phys_pre_mit_dmg=rp_v)
    if (hc := by.get("Herald of Chayula")) and s["mob_decay"] > 0.0:
        hm = math.prod((e := cat.get_support_effect(sn)).more_damage * e.more_area for sn in hc.supports)
        hi = 1.0 + sum(ts.get(k, 0.0) for k in ("inc_chaos", "inc_attack", "inc_area", "herald_dmg_inc")) / 100.0
        hcr = min(1.0, 0.14 * (1.0 + (ts.get("crit_chance_inc", 0.0) + gs.get("crit_chance_inc", 0.0)) / 100.0))
        s["total_herald_dmg"] += (
            s["mob_decay"]
            * hi
            * hm
            * (1.0 + hcr)
            * max(0.0, 1.0 - (0.0 if stats.ele_to_chaos_100 else monster.chaos_res))
        )
    if s["hi_hit"] and frozen_now:
        s["total_herald_dmg"] += s["hi_hit"].total_post_mit
        tr.on_herald_hit(t, "ice", total_dmg=s["hi_hit"].total_post_mit, cold_dmg=s["hi_hit"].post_cold)
    if "Herald of Thunder" in by and (tr._shock_prob_fast(t) if tr.shock_events else 0.0) > 0.0:
        s["hot_bolts"] = s["ht_bolt_count"]
    if (not s["no_dot"]) and "Herald of Ash" in by and overkill >= 0.20 * float(monster.base_life):
        # Wave 21: overkill strictly from a single killing blow + 0.35 clear pack overlap (1.2m radius).
        kb_overkill = min(overkill, single_hit_dmg) if single_hit_dmg is not None else overkill
        if kb_overkill >= 0.20 * float(monster.base_life):
            wither_dot = 1.0 + 0.05 * len(s["wither_stacks"]) * (1.0 + s["wither_mag_inc"])
            s["ignite_instances"].append(
                (
                    t,
                    t + 5.0,
                    0.35
                    * 0.20
                    * (_extra_field(by, "Herald of Ash", "overkill_pct", 49.0, stats) / 100.0)
                    * kb_overkill
                    * wither_dot,
                )
            )
    s["mob_hp"], s["mob_bl"], s["mob_decay"] = s["pack_mob_hp"], 0.0, 0.0


def _build_timeline_report(s: dict[str, Any]) -> TimelineReport:
    dur_s, tr, stats = s["dur_s"], s["tracker"], s["stats"]
    if stats.blood_magic:
        s["mana_ledger"].advance_to(dur_s)
    if not s["has_life_drain"]:
        s["life_ledger"].advance_to(dur_s)
        if s["self_life_ledger"] is not s["life_ledger"]:
            s["self_life_ledger"].advance_to(dur_s)

    total_ign = 0.0
    if s["ignite_instances"]:
        ign_s = sorted(s["ignite_instances"], key=lambda x: x[0])
        pts = sorted(
            {
                0.0,
                dur_s,
                *(max(0.0, min(dur_s, a)) for a, _, _ in ign_s),
                *(max(0.0, min(dur_s, b)) for _, b, _ in ign_s),
            }
        )
        lo_i, n_ign = 0, len(ign_s)
        for u, v in itertools.pairwise(pts):
            if v - u <= 1e-9:
                continue
            mid = 0.5 * (u + v)
            while lo_i < n_ign and ign_s[lo_i][1] <= mid:
                lo_i += 1
            best = 0.0
            for j in range(lo_i, n_ign):
                a, b, dv = ign_s[j]
                if a > mid:
                    break
                if mid < b and dv > best:
                    best = dv
            total_ign += best * (v - u)

    tot_dot = s["total_bleed_dmg"] + total_ign + s["total_poison_dmg"] + s["total_non_ailment_dot_dmg"]
    m_rep = s["mana_ledger"].report(min_pool_pct_gate=0.0, allow_oom=False)
    l_rep = s["life_ledger"].report(min_pool_pct_gate=0.0, allow_oom=False)
    sl_rep = s["self_life_ledger"].report(min_pool_pct_gate=50.0, allow_oom=False)
    m_inflow = (
        m_rep.total_regen_effective
        + m_rep.total_leech_effective
        + m_rep.total_on_hit_effective
        + m_rep.total_flask_effective
        + m_rep.total_recoup_effective
    )
    primary_mana_waived = bool(s.get("primary_mana_waived", False))
    steady_mana = (
        stats.blood_magic
        or primary_mana_waived
        or s["is_campaign"]
        or m_rep.min_pct_exact >= 15.0
        or m_rep.total_spent <= 1e-9
        or m_inflow >= 0.95 * m_rep.total_spent
    )
    mana_ok = True if stats.blood_magic else bool(m_rep.is_sustainable and steady_mana)
    sl_inflow = (
        sl_rep.total_regen_effective
        + sl_rep.total_leech_effective
        + sl_rep.total_on_hit_effective
        + sl_rep.total_flask_effective
        + sl_rep.total_recoup_effective
    )
    # Strict 50% floor + steady-state drain check (catches slow Berserk drains emptying at 76s/188s).
    start_pct = 100.0 * s["self_life_ledger"].start_pool / max(1.0, s["self_life_ledger"].pool_max)
    net_loss_pct_s = (start_pct - sl_rep.end_pct_exact) / max(1.0, dur_s)
    max_lq_pct = max(float(s.get("max_self_life_last_q_pct", 0.0)), sl_rep.end_pct_exact)
    steady_life_ok = (
        not s["has_life_drain"]
        or sl_rep.total_spent <= 1e-9
        or sl_inflow >= 0.99 * sl_rep.total_spent
        or (sl_rep.end_pct_exact >= 95.0 and net_loss_pct_s <= 0.05)
        or (max_lq_pct >= 99.0 and sl_rep.end_pct_exact >= 70.0)
    )
    ci_es_self_ok = True
    if stats.chaos_inoculation and s["es_self_dmg_total"] > 0.0:
        ci_es_rec = stats.ghost_dance_es_regen_s * max(1.0, dur_s)
        ci_es_self_ok = (stats.max_es > 0.0) and (
            s["es_pool_rem"] >= 0.50 * stats.max_es or ci_es_rec >= 0.99 * s["es_self_dmg_total"]
        )
    es_cost_ok = True
    if s["es_cost_failed"]:
        es_cost_ok = False
    elif s["es_cost_total"] > 0.0:
        es_rec = stats.ghost_dance_es_regen_s * max(1.0, dur_s)
        es_cost_ok = (stats.max_es > 0.0) and (s["es_pool_rem"] > 0.0 or es_rec >= 0.95 * s["es_cost_total"])
    ward_cost_ok = not bool(s["ward_cost_failed"])
    self_drain_ok = bool(
        sl_rep.is_sustainable
        and sl_rep.min_pct_exact >= 50.0
        and steady_life_ok
        and s["es_drain_ok"]
        and ci_es_self_ok
        and es_cost_ok
        and ward_cost_ok
    )
    life_ok = bool(l_rep.is_sustainable and (not s["has_life_drain"] or l_rep.min_pct_exact > 0.0))

    # Priority-1 `Blood Price`: reserving enemy Life reduces effective HP to kill -> `1 / (1 - res_pct/100)` effective DPS.
    bp_res = stats.boss_life_reserved_pct if s["context"] == "boss" else stats.blood_price_pct
    bp_mult = (1.0 / max(0.50, 1.0 - bp_res / 100.0)) if bp_res > 0.0 else 1.0

    fu = tr._integrate_windows_union(tr.freeze_windows, 0.0, dur_s) / dur_s if tr.freeze_windows else 0.0
    cu = tr._integrate_windows_union(tr.chill_windows, 0.0, dur_s) / dur_s if tr.chill_windows else 0.0
    su = tr._integrate_queue(tr.shock_events, 8.0, 0.0, dur_s) / dur_s if tr.shock_events else 0.0
    iu = tr._integrate_queue(tr.ignite_events, 5.0, 0.0, dur_s) / dur_s if tr.ignite_events else 0.0
    r1 = (
        s["context"],
        dur_s,
        bp_mult * (s["total_direct_dmg"] + tot_dot + s["total_herald_dmg"]) / dur_s,
        bp_mult * s["total_direct_dmg"] / dur_s,
    )
    r2 = (
        bp_mult * tot_dot / dur_s,
        bp_mult * s["total_bleed_dmg"] / dur_s,
        bp_mult * total_ign / dur_s,
        bp_mult * s["total_herald_dmg"] / dur_s,
    )
    r3 = (int(s["impales_inflicted"]), int(s["impales_extracted"]), s["jagged_area"] / dur_s, fu, cu, su, iu)
    r4 = (
        s["fmark_active_s"] / dur_s,
        round(s["mana_rem_exp"]),
        s["archon_active_s"] / dur_s,
        s["archon_cast_s"],
        s["wb_active_s"] / dur_s,
    )
    r5 = (int(s["meg_blocked"]), int(s["combo_blocked"]), s["max_rage_reached"], bool(s["ws3_engage_parried"]))
    r6 = (
        mana_ok,
        life_ok,
        self_drain_ok,
        sl_rep.min_pct_exact,
    )
    return TimelineReport(
        *r1,
        *r2,
        *r3,
        *r4,
        *r5,
        *r6,
        s["breach_area"] / dur_s,
        s["frenzy_uptime_s"] / dur_s,
        m_rep,
        l_rep,
        sl_rep,
        mana_waived_while_surrounded=primary_mana_waived,
        poison_dps=bp_mult * s["total_poison_dmg"] / dur_s,
        non_ailment_dot_dps=bp_mult * s["total_non_ailment_dot_dmg"] / dur_s,
        es_cost_ok=es_cost_ok,
        ward_cost_ok=ward_cost_ok,
    )


_MULTI_STRIKE_COMBO_SKILLS: frozenset[str] = frozenset(
    {"Shadow Assault", "Haemorrhage", "Ice Strike", "Tempest Flurry", "Perforate", "Primal Strikes"}
)


def _build_skill_meta(
    eq_k: EquippedSkill,
    stats: ResolvedWeaponSetStats,
    context: CombatContext,
    aoe_base: float,
    tree_maim: bool,
    rage_lin: bool,
    cannot_freeze_sup: bool,
    skill_dur_inc: float,
    inf_shades: bool,
) -> tuple[Any, ...]:
    sp_k = cat.load_skill_spec(eq_k.name)
    sups_k = [cat.get_support_effect(sn) for sn in eq_k.supports]
    burg = next((se for se in sups_k if se.burgeon_per_s > 0.0), None) if sp_k.is_channel else None
    eff_aoe = max(0.35, (1.0 + aoe_base + sum(se.inc_aoe for se in sups_k)) * math.prod(se.more_aoe for se in sups_k))
    aoe_cov = eff_aoe if eff_aoe < 1.0 else math.sqrt(eff_aoe)
    eff_lv = _effective_gem_lv(eq_k, sp_k, stats)
    t_lv = max(0.0, min(1.0, (eff_lv - sp_k.min_level) / max(1.0, 20.0 - sp_k.min_level)))
    sa_rat: float | None = None
    sa_shade_limit = math.floor(
        (3 + stats.shade_limit_bonus + sum(se.extra_limit for se in sups_k)) * math.prod(se.limit_mult for se in sups_k)
    )
    more_dur_k = math.prod(se.more_duration for se in sups_k) if sups_k else 1.0
    sa_q_dur = float(eq_k.quality) if sp_k.shade_dash_ad_range is not None else 0.0
    sa_shade_dur = 999.0 if inf_shades else 6.0 * max(0.1, 1.0 + (sa_q_dur + skill_dur_inc) / 100.0) * more_dur_k
    if sp_k.shade_dash_ad_range is not None:
        sr, (lo, hi) = sp_k.row_at(eff_lv), sp_k.shade_dash_ad_range
        sa_rat = (sr.extra_fields.get("shade_dash_ad_pct") or (lo + (hi - lo) * t_lv)) / max(1.0, sr.ad_pct)
    ke_m: float | None = None
    if sp_k.kill_explosion_ad_range is not None:
        lo, hi = sp_k.kill_explosion_ad_range
        ke_m = ((lo + (hi - lo) * t_lv) / max(1.0, sp_k.row_at(eff_lv).ad_pct)) * aoe_cov
    double_final = (stats.final_strike_twice or any(se.crescendo_double_final for se in sups_k)) and (
        sp_k.shade_dash_ad_range is not None or sp_k.name in _MULTI_STRIKE_COMBO_SKILLS
    )
    less_ms_pen = 1.0 - math.prod((1.0 - se.less_ms_penalty) for se in sups_k) if sups_k else 0.0
    cd_s = _effective_skill_cooldown_s(eq_k, sp_k, stats, sups_k)
    cd_uses = _effective_skill_cooldown_uses(sp_k, sups_k)
    tpl = _build_skill_hit_template(stats, eq_k, context=context)

    r1 = (sp_k, sups_k, burg is not None, (burg.burgeon_per_s, burg.burgeon_cap) if burg else (0.0, 0.0))
    r2 = (
        any(
            se.execute_low_life_more > 1.0 or bool(se.mechanic_params.get("can_only_damage_low_life")) for se in sups_k
        ),
        any(se.open_wound_phys_taken_inc > 0.0 or se.more_vs_bleeding > 0.0 for se in sups_k),
        any(
            se.biting_frost_consume_more > 1.0
            or se.lineage_mechanic == "sins_lament"
            or float(se.mechanic_params.get("more_attack_per_ele_ailment", 0.0) or 0.0) > 0.0
            for se in sups_k
        ),
        bool(tree_maim and any(se.always_maim for se in sups_k)),
        rage_lin,
        any(se.rage_below_max_inc_as > 0.0 for se in sups_k),
        any(se.cannot_extract_impale for se in sups_k),
    )
    i0 = _skill_can_inflict_impale(eq_k, stats, is_empowered=False)
    i1 = _skill_can_inflict_impale(eq_k, stats, is_empowered=True)
    sup_rage = sum(se.rage_on_melee_hit for se in sups_k)
    hf = sc.HitSourceFlags(
        can_freeze=not (cannot_freeze_sup or any(se.cannot_freeze for se in sups_k)),
        can_ignite=not tpl.cannot_ignite,
        can_shock=not tpl.cannot_shock,
        source_skill=sp_k.name,
    )
    return (
        *r1,
        *r2,
        i0,
        i1,
        hf,
        aoe_cov,
        sa_rat,
        ke_m,
        sup_rage,
        tpl,
        sa_shade_limit,
        sa_shade_dur,
        double_final,
        less_ms_pen,
        cd_s,
        cd_uses,
    )


def simulate_timeline(
    state: BuildState,
    stats: ResolvedWeaponSetStats,
    context: CombatContext,
    *,
    ws3_stats: ResolvedWeaponSetStats | None = None,
) -> tuple[TimelineReport, HitBreakdown | None]:
    """Run the single unified chronological combat simulator for Boss, Clear, or Expedition."""
    monster = _monster_for_context(state.stage, context)
    dur_s = (25.0 if state.stage.is_campaign else 48.0) if context == "boss" else (16.0 if context == "clear" else 24.0)
    s = _select_timeline_skills(state, stats, monster, context, dur_s, ws3_stats)
    if s is None:
        return TimelineReport(context=context, duration_s=dur_s), None

    by, primary, tracker = s["by_name"], s["primary"], s["tracker"]
    mana_lf, life_lf, pack_hp = stats.mana_leech_pct / 100.0, stats.life_leech_pct / 100.0, s["pack_mob_hp"]
    ts, gs = stats.tree_stats, stats.gear_stats
    tree_maim = ts.get("inc_dmg_vs_maimed", 0.0) != 0.0
    rage_lin = ts.get("inc_phys_per_10_rage", 0.0) == 0.0 and ts.get("fire_dmg_pct_per_rage", 0.0) == 0.0
    aoe_base = (ts.get("inc_aoe", 0.0) + gs.get("inc_aoe", 0.0)) / 100.0
    ms_cov_base = _smooth_ms_cov(stats.move_speed_pct)
    has_wither_presence_skill = "Withering Presence" in by
    has_wither_away = ts.get("wither_presence", 0.0) > 0.0
    blighted_w_ch = ts.get("blighted_blade_wither", 0.0) / 100.0
    hit_w_ch = ts.get("wither_on_hit_chance", 0.0) / 100.0
    has_wither = has_wither_presence_skill or has_wither_away or blighted_w_ch > 0.0 or hit_w_ch > 0.0
    wither_mag = 1.0 + s["wither_mag_inc"]
    has_itb = "Into the Breach" in by
    has_cr = "Charge Regulation" in by
    has_fmark = "Freezing Mark" in by
    has_smark = "Sniper's Mark" in by
    has_att = "Attrition" in by and context == "boss"
    has_je = "Jagged Edge" in by
    has_mrem = "Mana Remnants" in by
    if has_mrem:
        _mrem_eq = by["Mana Remnants"]
        _mrem_sp = cat.load_skill_spec("Mana Remnants")
        _mrem_eff_lv = _effective_gem_lv(_mrem_eq, _mrem_sp, stats)
        mrem_per_globe = cat.mana_remnants_per_globe(_mrem_eff_lv, _mrem_eq.quality)
    else:
        mrem_per_globe = 0.0
    s["mrem_per_globe"] = mrem_per_globe
    has_cfrenzy = "Combat Frenzy" in by
    has_archon = "Archon of Chayula" in by and context == "boss"
    has_wb = "War Banner" in by
    has_sb = "Sandblast" in by
    s_life_ledger = s["life_ledger"]
    s_self_life_ledger = s["self_life_ledger"]
    s_mana_ledger = s["mana_ledger"]
    same_life = s_self_life_ledger is s_life_ledger
    s_has_life_drain = s["has_life_drain"]
    s_no_dot = s["no_dot"]
    s_has_utilities = s["has_utilities"]
    s_glory = s["glory"]
    s_meg_skills = s["meg_skills"]
    s_zerphi_skills = s["zerphi_skills"]
    s_spend = s["spend"]
    s_advance = s["advance"]
    s_advance_dark_shades = s["advance_dark_shades"]
    has_sap_of_nightmares = "25781" in stats.active_nodes
    is_boss_ctx = context == "boss"
    meta_cache: dict[int, tuple[Any, ...]] = {}

    def _get_meta(eq_k: EquippedSkill) -> tuple[Any, ...]:
        if (m := meta_cache.get(id(eq_k))) is None:
            m = _build_skill_meta(
                eq_k,
                stats,
                context,
                aoe_base,
                tree_maim,
                rage_lin,
                s["cannot_freeze_sup"],
                s["shade_dur_inc"],
                s["inf_shades"],
            )
            meta_cache[id(eq_k)] = m
        return m

    p_meta = _get_meta(primary)
    p_shade_limit = int(p_meta[19])
    p_cd_s = float(p_meta[23])
    p_cd_uses = int(p_meta[24])
    p_meg_key = f"meg:{primary.name}"
    is_surr_ctx = (not is_boss_ctx) or stats.surrounded_boss_active
    # Wave 21: `Defy II` zero-mana waiver requires `stats.surrounded_boss_active` (i.e. Constricting Command -4).
    s["primary_mana_waived"] = bool(stats.surrounded_boss_active and p_meta[18].usable_without_mana_while_surrounded)
    first_hit: HitBreakdown | None = None

    def _skill_cd_ready(eq_c: EquippedSkill, cd_c: float, max_u: int, cur_t: float) -> bool:
        if cd_c <= 0.0:
            return True
        ek = id(eq_c)
        mu = max(1, int(max_u))
        st_cd = s["skill_cd_charges"].get(ek)
        if st_cd is None:
            return cur_t >= s["skill_cd_until"].get(ek, -1.0) - 1e-9
        ch, next_t = st_cd
        while ch < mu and cur_t >= next_t - 1e-9:
            ch += 1
            next_t = (next_t + cd_c) if ch < mu else float("inf")
        s["skill_cd_charges"][ek] = (ch, next_t)
        s["skill_cd_until"][ek] = next_t if ch <= 0 else cur_t
        return ch >= 1

    def _consume_skill_cd(eq_c: EquippedSkill, cd_c: float, max_u: int, cur_t: float) -> None:
        if cd_c <= 0.0:
            return
        ek = id(eq_c)
        mu = max(1, int(max_u))
        ch, next_t = s["skill_cd_charges"].get(ek, (mu, float("inf")))
        while ch < mu and cur_t >= next_t - 1e-9:
            ch += 1
            next_t = (next_t + cd_c) if ch < mu else float("inf")
        if ch >= mu:
            next_t = cur_t + cd_c
        ch = max(0, ch - 1)
        s["skill_cd_charges"][ek] = (ch, next_t)
        s["skill_cd_until"][ek] = next_t if ch <= 0 else cur_t

    def _pick_ready_feeder(cur_t: float) -> EquippedSkill | None:
        for cand in s["feeders_pool"]:
            cm = _get_meta(cand)
            c_cd = float(cm[23])
            if c_cd > 0.0 and not _skill_cd_ready(cand, c_cd, int(cm[24]), cur_t):
                continue
            c_sp = cm[0]
            if c_sp.requires_frenzy_charges > 0 and s["frenzy"] < c_sp.requires_frenzy_charges:
                continue
            c_sups = cm[1]
            c_meg = next((se for se in c_sups if se.requires_glory > 0.0), None)
            if c_meg is not None and s["glory"][f"meg:{cand.name}"] < c_meg.requires_glory - 1e-9:
                continue
            c_cmb = next((se for se in c_sups if se.combo_cost > 0), None)
            if c_cmb is not None and s["combo"] < c_cmb.combo_cost:
                continue
            return cand
        return None

    while s["t"] < dur_s - 1e-9:
        t = s["t"]
        if has_je:
            dq = s["jagged_shards"]
            while dq and dq[0] <= t + 1e-9:
                dq.popleft()
        if has_wither:
            dq_w = s["wither_stacks"]
            while dq_w and dq_w[0] <= t + 1e-9:
                dq_w.popleft()
            if has_wither_presence_skill:
                while t >= s["next_wither_t"] - 1e-9:
                    if len(dq_w) >= 10:
                        dq_w.popleft()
                    dq_w.append(s["next_wither_t"] + s["wp_dur"])
                    s["next_wither_t"] += s["wp_int"]
            if has_wither_away and not dq_w:
                dq_w.append(t + 8.0 * max(0.1, 1.0 + s["skill_dur_only_inc"] / 100.0))
        if has_cr and t >= s["next_cr_t"] - 1e-9:
            s["frenzy"], s["next_cr_t"] = max(0, s["frenzy"] - 1), s["next_cr_t"] + s["cr_interval_s"]
        if s_has_utilities and _step_utility_casts(s, p_shade_limit):
            continue

        active_eq: EquippedSkill | None = primary
        meg_ready, combo_used, blocked = True, False, False
        if p_cd_s > 0.0 and not _skill_cd_ready(primary, p_cd_s, p_cd_uses, t):
            blocked = True
        elif s["meginord_sup"] and s["glory"][p_meg_key] < s["meginord_sup"].requires_glory - 1e-9:
            meg_ready, blocked = False, True
            s["meg_blocked"] += 1
        elif s["combo_sup"] and s["combo"] < s["combo_sup"].combo_cost:
            blocked = True
            s["combo_blocked"] += 1
        elif p_meta[0].requires_frenzy_charges > 0 and s["frenzy"] < p_meta[0].requires_frenzy_charges:
            blocked = True
        if blocked:
            f_pick = _pick_ready_feeder(t)
            if f_pick is None:
                # While idle (not using a skill with cannot_gain_frenzy_during_use), passive timers still tick.
                if s["has_valako_roar"] and t - s["last_valako_t"] >= 10.0 - 1e-9:
                    _gain_frenzy(s, 1, s["max_fc"], s["base_extra_fc_pct"])
                    s["last_valako_t"] = t
                if stats.defensive_styles_mode == "deflect_frenzy" and t - s["last_def_style_t"] >= 4.0 - 1e-9:
                    _gain_frenzy(s, 1, s["max_fc"], s["base_extra_fc_pct"])
                    s["last_def_style_t"] = t
                step = min(0.50, dur_s - t)
                s["advance_dark_shades"](step)
                s["t"] += step
                s["advance"]()
                if s["t"] >= 0.75 * dur_s - 1e-9 and s_self_life_ledger.pool_max > 0.0:
                    s["max_self_life_last_q_pct"] = max(
                        float(s["max_self_life_last_q_pct"]),
                        100.0 * s_self_life_ledger.cur / s_self_life_ledger.pool_max,
                    )
                continue
            active_eq = f_pick
        else:
            if s["meginord_sup"]:
                s["glory"][p_meg_key] -= s["meginord_sup"].requires_glory
            if s["combo_sup"]:
                combo_used, s["combo"] = True, s["combo"] - s["combo_sup"].combo_cost
            elif s["extractor"] and len(s["impale_stacks"]) >= 2:
                ext_eq = s["extractor"]
                ext_meta = _get_meta(ext_eq)
                ext_sp = ext_meta[0]
                ext_cd_ok = float(ext_meta[23]) <= 0.0 or _skill_cd_ready(
                    ext_eq, float(ext_meta[23]), int(ext_meta[24]), t
                )
                if ext_cd_ok and (ext_sp.requires_frenzy_charges == 0 or s["frenzy"] >= ext_sp.requires_frenzy_charges):
                    active_eq = ext_eq

        assert active_eq is not None
        meta = p_meta if active_eq is primary else _get_meta(active_eq)
        a_spec, _, has_burg, _, uses_ll, uses_bl, uses_frz = meta[:7]
        cannot_ext, imp_no, imp_emp, hflags, aoe_cov, sa_rat, ke_m, active_sup_rage = meta[10:18]
        a_shade_limit, a_shade_dur, double_final, less_ms_pen, active_cd_s, active_cd_uses = meta[19:25]

        # Priority-1 `Oros_Sacrifice.txt`: Gain 1 Frenzy Charge every 1 second while at maximum Sacrificial Flame (3).
        if (
            s["has_oro_active"]
            and s["sacrificial_flames"] >= 3
            and not a_spec.cannot_gain_frenzy_during_use
            and t - s["last_oro_frenzy_t"] >= 1.0 - 1e-9
        ):
            _gain_frenzy(s, 1, s["max_fc"], s["base_extra_fc_pct"])
            s["last_oro_frenzy_t"] = t
        # Valako's Roar Charm (10.0s Wildwood Bonus) & Defensive Styles 25284 (4.0s Recent deflect cadence)
        if s["has_valako_roar"] and not a_spec.cannot_gain_frenzy_during_use and t - s["last_valako_t"] >= 10.0 - 1e-9:
            _gain_frenzy(s, 1, s["max_fc"], s["base_extra_fc_pct"])
            s["last_valako_t"] = t
        if (
            stats.defensive_styles_mode == "deflect_frenzy"
            and not a_spec.cannot_gain_frenzy_during_use
            and t - s["last_def_style_t"] >= 4.0 - 1e-9
        ):
            _gain_frenzy(s, 1, s["max_fc"], s["base_extra_fc_pct"])
            s["last_def_style_t"] = t

        rf_ok = True
        if active_eq is primary and (rfs := s["rageforged_sup"]):
            if s["rage"] < rfs.rageforged_rage_cost:
                rf_ok = False
            else:
                s["rage"] -= rfs.rageforged_rage_cost * (1.0 - rfs.rageforged_free_chance)

        wither_st = len(s["wither_stacks"]) if has_wither else 0
        wither_dot_mult = 1.0 + 0.05 * wither_st * wither_mag
        archon_on = has_archon and t < s["archon_until"]
        banner_on = has_wb and t < s["wb_until"]
        emp_fire = s["ic_fire"] if s["empowered_left"] > 0 else 0.0
        s["empowered_left"] = max(0, s["empowered_left"] - 1)
        if has_fmark and tracker.freeze_count > s["prev_frz_cnt"]:
            s["prev_frz_cnt"] = tracker.freeze_count
            if t <= s["fmark_target_until"] + 1e-6:
                s["fmark_buff_until"], s["fmark_target_until"] = t + 10.0, -1.0
        fmark_on = has_fmark and t < s["fmark_buff_until"]
        att_m = 1.0 + min((39.0 + float(by["Attrition"].gem_lv)) / 100.0, int(t // 2.0) * 0.01) if has_att else 1.0
        shk_p = tracker._shock_prob_fast(t) if tracker.shock_events else 0.0
        shock_m = (1.0 + float(s["active_shock_val"]) * shk_p) if shk_p > 0.0 else 1.0
        eff_purple = (
            min(
                10.0,
                s["breach_spawn_rate_s"] * s["purple_frac"] * s["breach_pickup_frac"] * min(t, s["purple_buff_dur_s"]),
            )
            if has_itb
            else 0.0
        )

        # Ambush / Darkness bonus (`Eclipse` = every attack Ambushing at max Darkness; `Shroud` = next attack Ambushing!)
        is_ambush = bool(a_spec.is_attack and (s["eclipse_active"] or s["ambush_pending"]))
        if is_ambush:
            if s["eclipse_active"]:
                dark_exp = float(stats.max_darkness) * s["grim_dark_mult"]
            else:
                dark_exp = float(s["darkness_cur"]) * s["grim_dark_mult"]
                s["darkness_cur"] = 0.0
                s["ambush_pending"] = False
            ambush_more = 1.0 + 0.02 * dark_exp
        else:
            ambush_more = 1.0
        grim_cr = (
            s["grim_crit_q"]
            if (s["grim_eq"] is not None and s["darkness_cur"] < float(stats.max_darkness) - 1e-6)
            else 0.0
        )
        self_ll = s["self_life_ledger"].cur <= 0.35 * max(1.0, stats.max_life)

        new_imp, imp_mag = imp_emp if emp_fire > 0.0 else imp_no
        ext_p = 0.0
        if s["impale_stacks"] and not (new_imp > 0 or cannot_ext):
            ext_p = s["impale_stacks"].popleft()
            s["impales_extracted"] += 1
            if has_je and len(s["jagged_shards"]) < 20:
                s["jagged_shards"].append(t + 8.0)

        is_moving = a_spec.moves_while_using or a_spec.is_travel
        if has_burg:
            as_t = ts.get("attack_speed", 0.0) + gs.get("attack_speed", 0.0) + ts.get("channelling_skill_speed", 0.0)
            raw_ch = (
                ((a_spec.attack_time_override_s or 2.666) / max(0.25, 1.0 + as_t / 100.0))
                if a_spec.resets_channel_each_cast
                else s["continuous_channel_s"]
            )
            chan_s = min(4.0, raw_ch)
        else:
            chan_s = 0.0
            if not a_spec.is_channel:
                s["continuous_channel_s"] = 0.0

        ib_c = s["ice_bite_val"] if (s["has_ice_bite"] and t < tracker.ice_bite_until_t) else 0.0
        e_ll = ((t >= 0.65 * dur_s) if context == "boss" else (s["mob_hp"] <= 0.35 * pack_hp)) if uses_ll else False
        e_bl = (tracker.bleed_prob(t) > 0.10) if (uses_bl and tracker.bleed_events) else False
        c1 = (archon_on, emp_fire, fmark_on, ib_c, float(len(s["jagged_shards"])) if has_je else 0.0)
        c2 = (eff_purple, e_ll, e_bl, (t < tracker.freeze_until_t) if uses_frz else False, is_moving)
        # Priority-1 `46444 Weapon Mastery: Determination`: Strikes are Vampirically Boosted once every 6 seconds.
        # Wave 21: Do NOT double-dip 1.30x * 1.30x when already Vampirically Boosted via `Silas' Hunger`.
        _has_silas = any(se.lineage_mechanic == "silas_hunger" for se in meta[1])
        vamp_boost_on = False
        if (
            a_spec.is_strike
            and not _has_silas
            and stats.vampiric_strikes_cd_s > 0.0
            and t - s["last_vamp_boost_t"] >= stats.vampiric_strikes_cd_s - 1e-9
        ):
            vamp_boost_on = True
            s["last_vamp_boost_t"] = t
        # Priority-1 `Oros_Sacrifice.txt`: Gain 12% of Damage as Extra Fire Damage per Sacrificial Flame (additive pre-mit).
        _oro_fl_hit = (
            min(3, int(s["sacrificial_flames"]) + 1) if a_spec.name == "Infernal Step" else int(s["sacrificial_flames"])
        )
        oro_extra_fire = (0.12 * _oro_fl_hit) if (s["has_oro_active"] and _oro_fl_hit > 0) else 0.0
        c3 = (
            is_surr_ctx,
            banner_on,
            meg_ready,
            rf_ok,
            combo_used,
            att_m,
            chan_s,
            shock_m,
            wither_st,
            ext_p,
            ambush_more,
            grim_cr,
            self_ll,
            is_ambush,
            vamp_boost_on,
            oro_extra_fire,
        )
        # Record elemental skill type at use time so Rising Tempest counts this cast in its own hit & next 8s.
        _record_recent_ele_skill(s, a_spec.name, t)
        bh, g_sc, h_pre_p, h_pp, h_pc, h_pf, h_pl, h_pch, h_tot = _evaluate_step_hit(
            s, active_eq, meta, (*c1, *c2, *c3)
        )
        # Parried debuff: 50% more Attack Damage and cannot Evade (hit_chance = 1.0); consumed unless MH Greentusk.
        if a_spec.is_attack and t <= s["parried_until"]:
            evade_fix = (1.0 / max(1e-6, bh.hit_chance)) if bh.hit_chance < 1.0 else 1.0
            p_mult = 1.50 * evade_fix
            h_pp *= p_mult
            h_pc *= p_mult
            h_pf *= p_mult
            h_pl *= p_mult
            h_pch *= p_mult
            h_tot *= p_mult
            if not stats.greentusk_keeps_parried:
                s["parried_until"] = -1.0
        if first_hit is None and active_eq is primary:
            if g_sc == 1.0 and shock_m == 1.0 and wither_st == 0 and ext_p == 0.0:
                first_hit = bh
            else:
                pre_s = (h_pre_p, bh.pre_cold * g_sc, bh.pre_fire * g_sc, bh.pre_light * g_sc, bh.pre_chaos * g_sc)
                t1 = (bh.crit_chance, bh.crit_mult, bh.hit_chance, bh.attack_time_s, bh.mana_cost, bh.life_cost)
                t2 = (bh.is_cost_per_second, bh.lucky_phys_applied, bh.ele_to_chaos_converted)
                first_hit = HitBreakdown(bh.skill_name, *pre_s, h_pp, h_pc, h_pf, h_pl, h_pch, h_tot, *t1, *t2)

        consumed_fc = 0
        charge_strikes = 1
        charge_strike_dmg_mult = 1.0
        if a_spec.consumes_frenzy_charges and s["frenzy"] >= max(1, a_spec.requires_frenzy_charges):
            consumed_fc = int(s["frenzy"])
            _ev_alt = bool(getattr(active_eq, "alt_quality", False))
            per_fc = max(1, a_spec.strikes_per_frenzy_charge) + (1 if (not _ev_alt and active_eq.quality >= 20) else 0)
            bonus_strikes = 0
            if a_spec.name == "Eviscerate":
                # Priority-1 `Eviscerate.txt`: extra strikes trigger ONLY on Killing Blows (0 on surviving solo Boss).
                bonus_strikes = 0 if context == "boss" else (2 if context == "expedition" else 1)
            double_p = min(1.0, sum(se.double_charge_benefit_chance for se in meta[1]))
            eff_per_fc = per_fc * (1.0 + double_p)
            charge_strikes = max(1, round(consumed_fc * eff_per_fc + bonus_strikes))
            charge_strike_dmg_mult = 1.0 + 0.025 * (charge_strikes - 1)
            q_keep_p = (a_spec.keep_charge_chance_per_q * float(active_eq.quality)) if _ev_alt else 0.0
            keep_p = min(
                0.95,
                q_keep_p
                + sum(se.keep_charge_chance for se in meta[1])
                + stats.tree_stats.get("charge_retain_chance_pct", 0.0) / 100.0,
            )
            s["fc_keep_acc"] = float(s.get("fc_keep_acc", 0.0)) + consumed_fc * keep_p
            kept_fc = int(s["fc_keep_acc"])
            s["fc_keep_acc"] -= kept_fc
            s["frenzy"] = min(s["max_fc"], kept_fc)

        raw_step_dt = bh.attack_time_s
        if consumed_fc > 0:
            raw_step_dt = bh.attack_time_s + (bh.attack_time_s / max(1.0, a_spec.charge_more_as)) * max(
                0, charge_strikes - 1
            )
        step_dt = max(0.05, raw_step_dt)
        dt = min(step_dt, dur_s - t)
        frac = dt / step_dt
        if active_cd_s > 0.0:
            _consume_skill_cd(active_eq, active_cd_s, active_cd_uses, t)
        s["stoicism_t"] = (
            0.0 if (a_spec.is_travel and not a_spec.moves_while_using) else (float(s.get("stoicism_t", 0.0)) + dt)
        )
        s["continuous_channel_s"] = (
            min(4.0, s["continuous_channel_s"] + dt)
            if (a_spec.is_channel and not a_spec.resets_channel_each_cast)
            else 0.0
        )
        n_hits = (a_spec.dw_hits_per_swing if stats.loadout.is_dual_wield else 1) * charge_strikes
        st_dmg = 0.0 if a_spec.base_deals_no_damage else (h_tot * n_hits * charge_strike_dmg_mult * frac)

        # Priority-1 `Infernal_Step.txt` + `Oros_Sacrifice.txt`: Sacrificial Flame stacking, self Fire hit, extra Fire & strikes.
        if a_spec.name == "Infernal Step":
            prev_fl = int(s["sacrificial_flames"])
            fl = min(3, prev_fl + 1)
            s["sacrificial_flames"] = fl
            if prev_fl < 3 and fl == 3:
                s["last_oro_frenzy_t"] = t
            raw_self_fire = 400.0 * fl * s["oro_fire_res_mult"]
            arm_ele = stats.armour * (stats.armour_to_ele_pct / 100.0)
            arm_red = mech.enemy_armour_reduction(arm_ele, raw_self_fire) if arm_ele > 0.0 else 0.0
            recoup_mult = 1.0 - min(0.8, max(0.0, stats.life_recoup_pct / 100.0))
            self_fire_hit = raw_self_fire * (1.0 - arm_red) * recoup_mult
            if self_fire_hit > 0.0:
                if stats.chaos_inoculation:
                    s["es_self_dmg_total"] += self_fire_hit
                    s["es_pool_rem"] = max(0.0, s["es_pool_rem"] - self_fire_hit)
                else:
                    s_self_life_ledger.spend(t, self_fire_hit)
                    if not same_life:
                        s_life_ledger.spend(t, self_fire_hit)
            base_strikes = 2
            extra_strikes = 3 * fl
            step_dt = max(0.05, bh.attack_time_s + extra_strikes * (bh.attack_time_s / 2.13))
            dt = min(step_dt, dur_s - t)
            frac = dt / step_dt
            more_dmg = 1.0 + (0.15 + 0.002 * float(active_eq.quality)) * fl
            n_hits = base_strikes + extra_strikes
            st_dmg = 0.0 if a_spec.base_deals_no_damage else (h_tot * n_hits * more_dmg * frac)

        # Dynamic Shadow Assault 3-strike / 4-strike combo + Shade Dash pool (Priority-1 `Shadow_Assault.txt`)
        if sa_rat is not None and not a_spec.base_deals_no_damage:
            dw_w = 2.0 if stats.loadout.is_dual_wield else 1.0
            if is_ambush:
                # Ambushing skips straight to Final Strike (`Shadow_Assault.txt:24`).
                is_final = True
                strike_hits = dw_w
                s["sa_combo_idx"] = 0
            else:
                combo_len = 4 if double_final else 3
                c_idx = int(s["sa_combo_idx"]) % combo_len
                is_final = c_idx >= 2
                strike_hits = dw_w if (c_idx == 0 or is_final) else 1.0
                s["sa_combo_idx"] = (c_idx + 1) % combo_len
            shade_dashes = 0
            if is_final:
                _spawn_shade(s, a_shade_dur, a_shade_limit)
                shade_dashes = len(s["shades_rem"])
            st_dmg = h_tot * (strike_hits + float(shade_dashes) * sa_rat * dw_w) * frac
            n_hits = max(1, round(strike_hits + float(shade_dashes) * dw_w))
        elif double_final and not a_spec.base_deals_no_damage:
            # Crescendo I/II / Conviction final-strike doubling on non-Shade multi-strike combos (e.g. Haemorrhage).
            st_dmg *= 4.0 / 3.0

        if a_spec.requires_impaled_target:
            if ext_p > 0.0 and len(s["bv_blades"]) < 50:
                s["bv_blades"].append(9)
            if not s["bv_blades"] and ext_p <= 0.0:
                st_dmg = 0.0
            elif s["bv_blades"]:
                st_dmg *= 1.0 + 0.25 * min(10, len(s["bv_blades"]))
                s["bv_blades"][0] -= 1
                if s["bv_blades"][0] <= 0:
                    s["bv_blades"].popleft()
        elif (
            sa_rat is None
            and context == "boss"
            and a_spec.boss_overlap_hits != 1.0
            and a_spec.name != "Whirling Blades"
        ):
            # Whirling_Blades.txt specifies no guaranteed 2.0x single-target boss overlap multiplier.
            st_dmg *= a_spec.boss_overlap_hits

        # Malice (`8478`): Ambushing Hits inflict Corrupted Blood equal to 30% of Damage (converts to extra life loss).
        if s["cb_pool"] > 0.0 and st_dmg > 0.0:
            cb_pop = min(s["cb_pool"], st_dmg)
            s["cb_pool"] -= cb_pop
            st_dmg += cb_pop
        if is_ambush and stats.ambush_corrupted_blood_frac > 0.0 and st_dmg > 0.0:
            s["cb_pool"] = min(
                0.50 * float(monster.base_life), s["cb_pool"] + stats.ambush_corrupted_blood_frac * st_dmg
            )

        # Worldcutter Sand-Enhanced Sandstorm & Blood-Enhanced Blood Ground (`Worldcutter.txt:50-84`)
        if a_spec.name == "Worldcutter":
            if s["wc_sand_hit"] is not None:
                s["sandstorm_until"] = max(s["sandstorm_until"], t + 1.2 * s["wc_more_dur"])
                if s["next_sandstorm_t"] > t + 1e6 or s["next_sandstorm_t"] < t:
                    s["next_sandstorm_t"] = t + 0.15
            if s["wc_blood_dps"] > 0.0:
                s["blood_ground_until"] = max(s["blood_ground_until"], t + 8.0 * s["wc_more_dur"])

        if context == "boss" and s["weakness_rem"] > 0.0 and st_dmg > 0.0:
            wp = min(s["weakness_rem"], 0.25 * st_dmg)
            s["weakness_rem"], st_dmg = s["weakness_rem"] - wp, st_dmg + wp

        if context != "boss":
            _skill_ms_red = max(0.0, (ts.get("ms_penalty_red", 0.0) + gs.get("skill_ms_penalty_red_pct", 0.0)) / 100.0)
            _ms_pen_saved = 1.0 - max(0.0, (1.0 - _skill_ms_red) * (1.0 - less_ms_pen))
            ms_cov = ms_cov_base + 0.10 * _ms_pen_saved
            w_cov = (
                (1.15 + 0.10 * _ms_pen_saved)
                if is_moving
                else (max(0.20, 0.75 / bh.attack_time_s) if bh.attack_time_s > 0.85 else 1.0)
            )
            bp = a_spec.base_pack_mult if a_spec.base_pack_mult is not None else (2.5 if a_spec.is_area else 1.5)
            # Multishot / Burst Nova / Chain / Fork boost multi-target clear coverage (ZERO solo-boss inflation!).
            _a_tpl_cov: _SkillHitTemplate = meta[18]
            _proj_cov_m = 1.0
            if a_spec.is_projectile:
                if _a_tpl_cov.extra_projectiles > 0:
                    _proj_cov_m *= 1.0 + min(0.55, 0.12 * float(_a_tpl_cov.extra_projectiles))
                if _a_tpl_cov.extra_chains > 0:
                    _proj_cov_m *= 1.0 + min(0.45, 0.18 * float(_a_tpl_cov.extra_chains))
                if _a_tpl_cov.projectiles_fork:
                    _proj_cov_m *= 1.25
            cap_h = pack_hp * (1.25 if context == "clear" else 2.25)
            cycle_dmg = min(st_dmg, cap_h) * max(0.15, bp * aoe_cov * _proj_cov_m * ms_cov * w_cov)
            if _a_tpl_cov.has_eonyrs_thunder and h_pl > 0.0:
                # Eonyr's Thunder: Voltaic Fulmination on-death 15% corpse max Life Lightning explosion in clear.
                cycle_dmg += (
                    0.15 * pack_hp * max(0.0, 1.0 - monster.lightning_res) * min(1.0, st_dmg / max(1.0, pack_hp))
                )
        else:
            cycle_dmg = st_dmg

        if new_imp > 0 and h_pre_p > 0.0:
            for _ in range(min(new_imp, 20 - len(s["impale_stacks"]))):
                s["impale_stacks"].append(0.30 * h_pre_p * imp_mag)
                s["impales_inflicted"] += 1
        if s["ib_hit"] and s["imp_blade_sup"] and active_eq is primary and t >= s["next_ib_t"] - 1e-9:
            cycle_dmg += s["ib_hit"].total_post_mit
            if s["imp_blade_sup"].impaling_blade_impales > 0 and s["ib_hit"].pre_phys > 0.0:
                for _ in range(min(s["imp_blade_sup"].impaling_blade_impales, 20 - len(s["impale_stacks"]))):
                    s["impale_stacks"].append(0.30 * s["ib_hit"].pre_phys)
                    s["impales_inflicted"] += 1
            s["next_ib_t"] = t + s["imp_blade_sup"].impaling_blade_cd_s
        if s["sb_hit"] and t < s["sb_until"]:
            while s["next_sb_tick_t"] <= min(t + dt + 1e-9, s["sb_until"]):
                s["total_direct_dmg"] += s["sb_hit"].total_post_mit
                s["next_sb_tick_t"] += 0.15
        if s["wc_sand_hit"] is not None and t < s["sandstorm_until"]:
            while s["next_sandstorm_t"] <= min(t + dt + 1e-9, s["sandstorm_until"]):
                s["total_direct_dmg"] += s["wc_sand_hit"].total_post_mit
                s["next_sandstorm_t"] += 0.15
        s["total_direct_dmg"] += cycle_dmg

        if bh.crit_chance > 0.0 and bh.hit_chance > 0.0:
            s["last_crit_t"] = t

        a_tpl_fb: _SkillHitTemplate = meta[18]
        # Single-hit damage for Ailment buildup & Ignite base (Spell Echo / Zarokh echoes are multiple hits, NEVER one giant hit!).
        _echo_div = max(1.0, a_tpl_fb.echo_hit_mult)
        if a_tpl_fb.unleash_max_seals > 0 and a_spec.is_spell:
            _u_si = max(0.05, bh.attack_time_s * max(0.10, a_tpl_fb.unleash_seal_interval_cast_mult))
            _u_gap = max(bh.attack_time_s, float(a_spec.cooldown_s or 0.0))
            _u_sc = min(float(a_tpl_fb.unleash_max_seals), _u_gap / _u_si)
            _echo_div *= 1.0 + _u_sc * float(a_tpl_fb.unleash_repeats_per_seal) * a_tpl_fb.unleash_repeat_dmg_mult
        _n_ail_hits = max(1, round(n_hits * _echo_div))
        _sh_tot = h_tot / _echo_div
        _sh_pc = h_pc / _echo_div
        _sh_pf = h_pf / _echo_div
        _sh_pl = h_pl / _echo_div
        _sh_pch = h_pch / _echo_div
        ail_c = _sh_pc + (_sh_pch if stats.threads_of_chaos_element == "cold" else 0.0)
        ail_f = _sh_pf + (_sh_pch if stats.threads_of_chaos_element == "fire" else 0.0)
        ail_l = _sh_pl + (_sh_pch if stats.threads_of_chaos_element == "light" else 0.0)
        if a_tpl_fb.cannot_inflict_ele_ailments:
            ail_c = ail_f = ail_l = 0.0
        _prev_frz_ab = tracker.freeze_count
        if ail_c > 0.0 or ail_f > 0.0 or ail_l > 0.0 or tracker.bleed_chance > 0.0:
            _prev_fbm = tracker.freeze_buildup_mult
            try:
                tracker.freeze_buildup_mult = _prev_fbm * a_tpl_fb.more_freeze_buildup
                tracker.on_hit_group(
                    t,
                    n_hits=_n_ail_hits,
                    total_dmg=_sh_tot * _n_ail_hits,
                    cold_dmg=ail_c * _n_ail_hits,
                    fire_dmg=ail_f * _n_ail_hits,
                    light_dmg=ail_l * _n_ail_hits,
                    phys_pre_mit_dmg=h_pre_p * _n_ail_hits,
                    flags=hflags,
                    p_hit_crit=bh.crit_chance,
                    source_skill=a_spec.name,
                )
            finally:
                tracker.freeze_buildup_mult = _prev_fbm
        # Shock magnitude update (`Amplification` +30% -> 26%, `Overamplification` +50% -> 30%).
        if hflags.can_shock and ail_l > 0.0:
            _eff_shk_v = (
                0.20
                * max(0.0, 1.0 + (stats.shock_mag_inc_pct / 100.0) + a_tpl_fb.inc_shock_mag)
                * a_tpl_fb.more_shock_mag
            )
            s["active_shock_val"] = max(float(s["active_shock_val"]), _eff_shk_v)
        # Armour Break accumulation (Breachlord's Rift 50% on Freeze/Electrocute, Uul-Netol 5% Chaos, flat Armour Break).
        if not a_tpl_fb.cannot_break_armour and monster.armour > 0.0:
            _ab_gain = 0.0
            _frz_delta = tracker.freeze_count - _prev_frz_ab
            if a_tpl_fb.break_armour_pct_on_freeze_or_electrocute > 0.0:
                if _frz_delta > 0:
                    _ab_gain += (
                        monster.armour
                        * (a_tpl_fb.break_armour_pct_on_freeze_or_electrocute / 100.0)
                        * float(_frz_delta)
                    )
                if (a_tpl_fb.has_eonyrs_thunder or stats.has_external_electrocute_source) and ail_l > 0.0:
                    # Electrocute buildup rate mirrors Freeze poise scaling -> breaks 50% Armour per Electrocute.
                    _elec_frac = min(1.0, (ail_l * _n_ail_hits) / max(1.0, float(monster.poise_threshold)))
                    _ab_gain += (
                        monster.armour * (a_tpl_fb.break_armour_pct_on_freeze_or_electrocute / 100.0) * _elec_frac
                    )
            if a_tpl_fb.chaos_armour_break_pct > 0.0 and h_pch > 0.0:
                _ab_gain += h_pch * a_tpl_fb.chaos_armour_break_pct * float(n_hits)
            _flat_ab = float(ts.get("armour_break_flat", 0.0) + gs.get("armour_break_on_hit", 0.0))
            if _flat_ab > 0.0:
                _ab_gain += _flat_ab * float(_n_ail_hits)
            if _ab_gain > 0.0:
                _ab_inc = 1.0 + (ts.get("armour_break_inc", 0.0) + gs.get("armour_break_inc", 0.0)) / 100.0
                s["armour_break_acc"] = (
                    float(s["armour_break_acc"]) + _ab_gain * max(0.1, _ab_inc) * a_tpl_fb.more_armour_break
                )
                if s["armour_break_acc"] >= monster.armour - 1e-9:
                    s["armour_break_acc"] = 0.0
                    s["armour_broken_until"] = max(float(s["armour_broken_until"]), t + 12.0)
                    s["uruk_breaks"] = int(s["uruk_breaks"]) + 1
        a_tpl: _SkillHitTemplate = meta[18]
        # Scouring Flame: Ward-gated +50% Ignite magnitude requires payable Runic Ward!
        _ward_ok_hit = (bh.ward_cost <= 0.0) or (stats.max_ward >= bh.ward_cost - 1e-9)
        _eff_ign_mag = a_tpl.more_ignite_mag / (
            a_tpl.scouring_flame_ignite_mag if (not _ward_ok_hit and a_tpl.scouring_flame_ignite_mag > 1.0) else 1.0
        )
        if (not s_no_dot) and (not a_tpl.cannot_ignite) and ail_f > 0.0 and tracker.ignite_events:
            ig = (
                0.20
                * ail_f
                * max(0.0, min(1.0, tracker._queue_prob(tracker.ignite_events, t, 5.0)))
                * wither_dot_mult
                * _eff_ign_mag
                * a_tpl.more_ailment_mag
            )
            if ig > 0.0:
                s["ignite_instances"].append((t, t + 5.0, ig))
        # PoE2 1.0 Poison DPS (`Keywords.txt:505-545`, PoB2 `CalcOffence.lua:4560-4571, 5552`):
        # 20% of pre-mitigation Phys + Chaos hit damage per second for 4s, scaled by `more_poison_mag` & `more_ailment_mag`.
        if (not s_no_dot) and (not a_tpl.cannot_poison):
            _p_ch = min(1.0, max(0.0, (stats.poison_chance_pct + a_tpl.poison_chance_pct) / 100.0))
            if _p_ch > 0.0:
                _pre_p_ch = (h_pre_p + bh.pre_chaos * g_sc) * bh.crit_mult
                if _pre_p_ch > 0.0:
                    _ch_res_p = 0.0 if stats.ele_to_chaos_100 else monster.chaos_res
                    _p_dps_1 = (
                        0.20
                        * _pre_p_ch
                        * max(0.0, 1.0 - _ch_res_p)
                        * shock_m
                        * wither_dot_mult
                        * max(0.0, 1.0 + stats.poison_mag_inc_pct / 100.0)
                        * a_tpl.more_poison_mag
                        * a_tpl.more_ailment_mag
                        * _p_ch
                    )
                    if _p_dps_1 > 0.0:
                        _p_dur = 4.0 * max(0.25, 1.0 - float(gs.get("reduced_poison_dur_pct", 0.0)) / 100.0)
                        s["poison_instances"].append((t + _p_dur, _p_dps_1))
            if s["poison_instances"]:
                _pi_act = [x for x in s["poison_instances"] if x[0] > t + 1e-9]
                s["poison_instances"] = _pi_act
                if _pi_act:
                    _max_p_st = max(1, round(stats.poison_stacks)) if stats.poison_stacks >= 1.0 else 1
                    _pi_top = sorted((x[1] for x in _pi_act), reverse=True)[:_max_p_st]
                    s["total_poison_dmg"] = float(s["total_poison_dmg"]) + sum(_pi_top) * dt
        if archon_on and s["archon_cw_hit"] is not None and t >= s["next_chayula_will_t"] - 1e-9:
            # Priority-1 `Archon of Chayula` (`tree-1.0.0.json` 34567): triggers Chayula's Will every 3s.
            s["total_direct_dmg"] += s["archon_cw_hit"].total_post_mit
            s["next_chayula_will_t"] = t + 3.0
        if (has_wither and (hit_w_ch > 0.0 or blighted_w_ch > 0.0)) or archon_on:
            p_w = (hit_w_ch if has_wither else 0.0) + (
                blighted_w_ch if (has_wither and is_ambush and "Daggers" in stats.weapon_classes) else 0.0
            )
            if archon_on:
                p_w += 0.25  # Priority-1 `Archon of Chayula`: 25% chance to Wither for 4s on Hit
            if p_w > 0.0:
                dq_w = s["wither_stacks"]
                s["wither_hit_acc"] += min(1.0, p_w) * max(1, n_hits)
                while s["wither_hit_acc"] >= 1.0:
                    s["wither_hit_acc"] -= 1.0
                    if len(dq_w) >= 10:
                        dq_w.popleft()
                    dq_w.append(t + 4.0 * max(0.1, 1.0 + s["skill_dur_only_inc"] / 100.0))
        if (
            not a_spec.cannot_gain_frenzy_during_use
            and not s["p_cannot_gen_fc"]
            and has_smark
            and t <= s["smark_target_until"]
            and bh.crit_chance > 0.0
        ):
            s["smark_crit_acc"] += bh.hit_chance * bh.crit_chance * n_hits
            if s["smark_crit_acc"] >= 1.0 - 1e-9:
                _gain_frenzy(
                    s,
                    3 if context == "boss" else (2 if context == "expedition" else 1),
                    s["max_fc"],
                    s["base_extra_fc_pct"] + s["sm_extra_pct"],
                )
                s["smark_uses_left"] = max(0, int(s.get("smark_uses_left", 1)) - 1)
                if s["smark_uses_left"] <= 0:
                    s["smark_target_until"], s["smark_crit_acc"] = -1.0, 0.0
                else:
                    s["smark_crit_acc"] = max(0.0, s["smark_crit_acc"] - 1.0)
        cf_trigger = (
            (t < tracker.freeze_until_t)
            or (stats.has_external_pin_source and h_pre_p > 0.0)
            or (stats.has_external_electrocute_source and h_pl > 0.0)
        )
        if (
            not a_spec.cannot_gain_frenzy_during_use
            and has_cfrenzy
            and cf_trigger
            and t - s["last_cf_t"] >= s["cf_cd_s"] - 1e-9
        ):
            _gain_frenzy(s, 1, s["max_fc"], s["base_extra_fc_pct"] + s["cf_extra_pct"])
            s["last_cf_t"] = t

        if s_no_dot:
            b_dps = 0.0
        else:
            b_dps = (
                (tracker.active_bleed_dps(t) if tracker.bleed_events else 0.0)
                * wither_dot_mult
                * s["p_bleed_faster_mult"]
            )
            if s["wc_blood_dps"] > 0.0 and t < s["blood_ground_until"]:
                b_dps += s["wc_blood_dps"] * wither_dot_mult
            s["total_bleed_dmg"] += b_dps * dt
        if not is_boss_ctx:
            grasp_dmg = (h_tot * ke_m * frac) if ke_m else 0.0
            _step_herald_effects(
                s,
                st_dmg,
                b_dps,
                dt,
                n_hits,
                single_hit_dmg=(h_tot * frac) if n_hits == 1 else h_tot,
                grasp_exp_dmg=grasp_dmg,
                can_gain_frenzy=(not a_spec.cannot_gain_frenzy_during_use and not s["p_cannot_gen_fc"]),
            )

        if has_mrem and not stats.non_regen_mana_lock and t >= s["next_mrem_t"] - 1e-9:
            ps, pi = tracker.ailment_probs(t) if (tracker.shock_events or tracker.ignite_events) else (0.0, 0.0)
            no_ch, no_fr = (0.0 if t < tracker.chill_until_t else 1.0), (0.0 if t < tracker.freeze_until_t else 1.0)
            if (p_sp := (1.0 - no_ch * no_fr * (1.0 - ps) * (1.0 - pi)) * bh.crit_chance) > 0.0:
                s["mana_rem_exp"] += p_sp
                s_mana_ledger.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=mrem_per_globe * p_sp)
                s["next_mrem_t"] = t + 2.0

        m_mult = dt if bh.is_cost_per_second else frac
        life_spent_step = bh.life_cost * m_mult
        mana_spent_step = bh.mana_cost * m_mult
        a_tpl_cb: _SkillHitTemplate = meta[18]
        # Derange ES cost tracking against Energy Shield pool (fail if max_es < es_cost).
        if bh.es_cost > 0.0:
            if stats.max_es < bh.es_cost - 1e-9:
                s["es_cost_failed"] = True
            _es_step = bh.es_cost * m_mult
            s["es_cost_total"] = float(s["es_cost_total"]) + _es_step
            s["es_pool_rem"] = max(0.0, float(s["es_pool_rem"]) - _es_step)
        # Runic Ward cost gate (Scouring Flame, Olroth's Hubris/Conviction).
        if bh.ward_cost > 0.0 and stats.max_ward < bh.ward_cost - 1e-9:
            s["ward_cost_failed"] = True
        s_spend(
            mana_spent_step,
            life_spent_step,
            waive_mana_shortfall=bool(stats.surrounded_boss_active and a_tpl_cb.usable_without_mana_while_surrounded),
        )
        # Scold's Bridle: Take (50-75)% of Mana Cost of Skills as Physical Damage on skill use.
        if stats.self_phys_pct_mana_cost > 0.0 and mana_spent_step > 0.0 and not stats.blood_magic:
            _sb_raw = mana_spent_step * (stats.self_phys_pct_mana_cost / 100.0)
            _sb_dmg = _sb_raw * (1.0 - min(stats.max_phys_dr_cap / 100.0, max(0.0, stats.phys_dr_pct)))
            if _sb_dmg > 0.0:
                if stats.chaos_inoculation:
                    s["es_self_dmg_total"] += _sb_dmg
                    s["es_pool_rem"] = max(0.0, s["es_pool_rem"] - _sb_dmg)
                else:
                    s_self_life_ledger.spend(t, _sb_dmg)
                    if not same_life:
                        s_life_ledger.spend(t, _sb_dmg)
        if a_tpl_cb.self_cb_life_pct_on_hit > 0.0 and not a_spec.base_deals_no_damage:
            pool_ref = stats.max_es if stats.chaos_inoculation else stats.max_life
            cb_raw = pool_ref * (a_tpl_cb.self_cb_life_pct_on_hit / 100.0) * float(n_hits) * frac
            cb_self_dmg = cb_raw * (1.0 - min(0.90, max(0.0, stats.phys_dr_pct)))
            if cb_self_dmg > 0.0:
                if stats.chaos_inoculation:
                    s["es_self_dmg_total"] += cb_self_dmg
                    s["es_pool_rem"] = max(0.0, s["es_pool_rem"] - cb_self_dmg)
                else:
                    s_self_life_ledger.spend(t, cb_self_dmg)
                    if not same_life:
                        s_life_ledger.spend(t, cb_self_dmg)
        if life_spent_step > 0.0 and s_zerphi_skills:
            for z_name, z_req, z_pct in s_zerphi_skills:
                if z_name != a_spec.name:
                    zk = f"meg:{z_name}"
                    s_glory[zk] = min(max(100.0, z_req), s_glory[zk] + life_spent_step * z_pct)
        _moh_base = ts.get("mana_on_hit", 0.0) + gs.get("mana_on_hit", 0.0)
        _moh_atk = (ts.get("attack_mana_on_hit", 0.0) + gs.get("attack_mana_on_hit", 0.0)) if a_spec.is_attack else 0.0
        _moh_flat = max(0.0, _moh_base + _moh_atk) * float(max(1, n_hits))
        if (
            not stats.blood_magic
            and not stats.non_regen_mana_lock
            and _moh_flat > 0.0
            and not a_spec.base_deals_no_damage
        ):
            s_mana_ledger.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=_moh_flat)
        _loh_base = ts.get("life_on_hit", 0.0) + gs.get("life_on_hit", 0.0)
        _loh_atk = (ts.get("attack_life_on_hit", 0.0) + gs.get("attack_life_on_hit", 0.0)) if a_spec.is_attack else 0.0
        _loh_flat = max(0.0, _loh_base + _loh_atk) * float(max(1, n_hits))
        if not stats.chaos_inoculation and _loh_flat > 0.0 and not a_spec.base_deals_no_damage:
            s_life_ledger.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=_loh_flat)
            if not same_life:
                s_self_life_ledger.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=_loh_flat)
        if a_tpl_cb.has_oisins_oath:
            mana_leech_elig = h_pc + h_pf + h_pl + (h_pch if has_sap_of_nightmares else 0.0)
        else:
            mana_leech_elig = h_pp + (h_pch if has_sap_of_nightmares else 0.0)
        life_leech_elig = h_pp + (h_pch if has_sap_of_nightmares else 0.0)
        eff_life_lf = life_lf + a_tpl_cb.phys_life_leech_pct / 100.0 + (0.30 if vamp_boost_on else 0.0)
        eff_mana_lf = mana_lf + a_tpl_cb.phys_mana_leech_pct / 100.0
        if not stats.blood_magic and not stats.non_regen_mana_lock and eff_mana_lf > 0.0 and mana_leech_elig > 0.0:
            _prev_ml_s = s_mana_ledger.leech_pct
            try:
                s_mana_ledger.leech_pct = eff_mana_lf
                if s_mana_ledger.instant_leech_frac == 0.0:
                    s_mana_ledger.on_hit(t, total_hit=h_tot, eligible_hit=mana_leech_elig)
                else:
                    for _ in range(n_hits):
                        s_mana_ledger.on_hit(t, total_hit=h_tot, eligible_hit=mana_leech_elig)
            finally:
                s_mana_ledger.leech_pct = _prev_ml_s
        if s_has_life_drain and eff_life_lf > 0.0 and life_leech_elig > 0.0:
            _prev_ll_s = s_life_ledger.leech_pct
            try:
                s_life_ledger.leech_pct = eff_life_lf
                if s_life_ledger.instant_leech_frac == 0.0:
                    s_life_ledger.on_hit(t, total_hit=h_tot, eligible_hit=life_leech_elig)
                else:
                    for _ in range(n_hits):
                        s_life_ledger.on_hit(t, total_hit=h_tot, eligible_hit=life_leech_elig)
            finally:
                s_life_ledger.leech_pct = _prev_ll_s
            if not same_life:
                _prev_sll_s = s_self_life_ledger.leech_pct
                try:
                    s_self_life_ledger.leech_pct = eff_life_lf
                    if s_self_life_ledger.instant_leech_frac == 0.0:
                        s_self_life_ledger.on_hit(t, total_hit=h_tot, eligible_hit=life_leech_elig)
                    else:
                        for _ in range(n_hits):
                            s_self_life_ledger.on_hit(t, total_hit=h_tot, eligible_hit=life_leech_elig)
                finally:
                    s_self_life_ledger.leech_pct = _prev_sll_s

        a_tpl: _SkillHitTemplate = meta[18]
        if a_spec.is_attack and not a_spec.base_deals_no_damage and bh.hit_chance > 0.0 and h_tot > 0.0:
            if a_spec.is_projectile and not any((se.mechanic_params or {}).get("zero_proj_dmg") for se in meta[1]):
                s["last_proj_attack_hit_t"] = t
            if a_spec.is_melee and not any((se.mechanic_params or {}).get("zero_melee_dmg") for se in meta[1]):
                s["last_melee_attack_hit_t"] = t
        if bh.crit_chance > 0.0 and bh.hit_chance > 0.0 and a_tpl.has_proto17:
            s["rage"] = max(0.0, s["rage"] * (1.0 - min(1.0, bh.crit_chance)))
        rg = stats.rage_on_melee_hit + active_sup_rage
        if a_spec.is_melee:
            s["combo"] = min(20, s["combo"] + n_hits)
            # PoB2 `sup_dex.lua:1670,1702` & `Culmination_II.txt`: gain Combo ONLY from successful strikes with *other* Melee Attacks; expire after 6s.
            if a_spec.is_attack and not a_spec.base_deals_no_damage and bh.hit_chance > 0.0:
                landed_hits = float(n_hits) * max(0.0, min(1.0, float(bh.hit_chance)))
                for c_nm, c_max in s["culm_skills"].items():
                    if a_spec.name != c_nm and landed_hits > 0.0:
                        if t - s["culm_combo_last_t"].get(c_nm, -1e9) > 6.0 + 1e-9:
                            s["culm_combo"][c_nm] = 0
                        if t - s["culm_combo_acc_last_t"].get(c_nm, -1e9) > 6.0 + 1e-9:
                            s["culm_combo_acc"][c_nm] = 0.0
                        acc = float(s["culm_combo_acc"].get(c_nm, 0.0)) + landed_hits
                        gained = int(acc + 1e-9)
                        s["culm_combo_acc"][c_nm] = max(0.0, acc - gained)
                        s["culm_combo_acc_last_t"][c_nm] = t
                        if gained > 0:
                            s["culm_combo"][c_nm] = min(c_max, int(s["culm_combo"].get(c_nm, 0)) + gained)
                            s["culm_combo_last_t"][c_nm] = t
            if a_tpl.has_medved:
                s["rage"] = min(float(stats.max_rage), s["rage"] + 0.20 * float(stats.max_rage))
                s["max_rage_reached"] = max(s["max_rage_reached"], s["rage"])
            # Priority-1 `Meginords_Pride.txt`: generates 50% of Monster Power as Glory per-skill on melee hit.
            if s_meg_skills:
                mp = s["monster_power"]
                for m_name, m_req, m_pct in s_meg_skills:
                    mk = f"meg:{m_name}"
                    s_glory[mk] = min(max(100.0, m_req), s_glory[mk] + mp * m_pct * n_hits)
            if rg > 0 and t - s["last_rage_t"] >= 0.5 - 1e-9:
                s["rage"] = min(float(stats.max_rage), s["rage"] + rg)
                s["max_rage_reached"], s["last_rage_t"] = max(s["max_rage_reached"], s["rage"]), t
            if a_tpl.has_uruk:
                s["uruk_breaks"] = min(4, int(s["uruk_breaks"]) + 1)

        if t - s["last_glory_t"] >= 0.5 - 1e-9:
            gg = 10.0 if is_boss_ctx else 15.0
            if has_wb:
                s_glory["War Banner"] = min(100.0, s_glory["War Banner"] + gg)
            if has_sb and t >= s["sb_until"]:
                s_glory["Sandblast"] = min(100.0, s_glory["Sandblast"] + gg)
            if has_archon and h_pch > 0.0 and not archon_on and t >= s["archon_rec_until"]:
                s_glory["Archon of Chayula"] = min(100.0, s_glory["Archon of Chayula"] + 20.0)
            s["last_glory_t"] = t

        s["archon_active_s"] += dt if archon_on else 0.0
        s["wb_active_s"] += dt if banner_on else 0.0
        s["fmark_active_s"] += dt if fmark_on else 0.0
        s["frenzy_uptime_s"] += dt if s["frenzy"] >= 1 else 0.0
        s["jagged_area"] += len(s["jagged_shards"]) * dt
        s["breach_area"] += eff_purple * dt
        if stats.chaos_inoculation and s["es_self_dmg_total"] > 0.0 and stats.ghost_dance_es_regen_s > 0.0:
            s["es_pool_rem"] = min(stats.max_es, s["es_pool_rem"] + stats.ghost_dance_es_regen_s * dt)
        s_advance_dark_shades(dt)
        s["t"] += dt
        s_advance()
        if s["t"] >= 0.75 * dur_s - 1e-9 and s_self_life_ledger.pool_max > 0.0:
            s["max_self_life_last_q_pct"] = max(
                float(s["max_self_life_last_q_pct"]),
                100.0 * s_self_life_ledger.cur / s_self_life_ledger.pool_max,
            )

    return _build_timeline_report(s), first_hit


# ===========================================================================
# 5. Single Legality & Objective Evaluator (`evaluate_build_state`)
# ===========================================================================


def _phys_taken_as_fire_pct(stats: ResolvedWeaponSetStats) -> float:
    return stats.tree_stats.get("phys_taken_as_fire", 0.0) + max(
        stats.loadout.phys_taken_as_fire_pct, stats.gear_stats.get("phys_taken_as_fire", 0.0)
    )


_DEF_KEYS = _toks(
    "level life energy_shield armour evasion raw_fire_res_pct raw_cold_res_pct raw_light_res_pct raw_chaos_res_pct "
    "max_fire_res_pct max_cold_res_pct max_light_res_pct max_chaos_res_pct armour_applies_to_ele_pct "
    "deflection_pct_of_evasion phys_taken_as_fire_pct hit_conversions protect_me_from_harm chaos_inoculation "
    "mind_over_matter_pct available_mana campaign_choices monster_level monster_profile resistance_penalty_override"
)


def _damage_bypasses_es_frac(stats: ResolvedWeaponSetStats) -> float:
    raw = stats.tree_stats.get("damage_bypasses_es_pct", 0.0) + stats.gear_stats.get("damage_bypasses_es_pct", 0.0)
    if raw <= 0.0 and stats.has_atziris_disdain:
        raw = 10.0
    if stats.hit_bypass_es_below_half_pct > 0.0 and stats.max_es > 0.0:
        # The Unleashed: 20% of Damage taken from Hits bypasses ES while below half ES (conservative 50% weight = 10%).
        raw += 0.50 * stats.hit_bypass_es_below_half_pct
    return min(1.0, max(0.0, raw / 100.0))


def _compute_defense_for_ws(
    state: BuildState,
    stats: ResolvedWeaponSetStats,
    *,
    self_cursed: bool | None = None,
) -> sc.DefenseSummary:
    ts, gs, is_c = stats.tree_stats, stats.gear_stats, state.stage.is_campaign
    cc = cc_mod.normalize_campaign_choices(state.campaign_choices)
    act_n = state.stage.act_num
    rf, rc, rl = stats.fire_res_raw, stats.cold_res_raw, stats.light_res_raw
    rch = stats.chaos_res_raw
    if self_cursed is None:
        self_cursed = _has_self_curse_support(state, stats.weapon_set)
    has_atziri_allure = any(
        eq.enabled
        and stats.weapon_set in eq.weapon_sets
        and any(cat.get_support_effect(sn).lineage_mechanic == "atziris_allure" for sn in eq.supports)
        for eq in state.skills
    )
    has_seraphs_heart = any(
        eq.enabled
        and stats.weapon_set in eq.weapon_sets
        and any(cat.get_support_effect(sn).lineage_mechanic == "seraphs_heart" for sn in eq.supports)
        for eq in state.skills
    )
    if self_cursed or has_atziri_allure:
        # Priority-1 `Overabundance_III.txt` / `Atziris_Allure.txt`: reflected Curse at 100% effect on player.
        rf -= 12.0
        rc -= 12.0
        rl -= 12.0
        rch -= 12.0
    # Wave 16b / v18: apply non-legacy unique primitive defense mods (zero overhead when empty).
    _def_pm: dict[str, Any] | None = None
    if stats.equipped_prims:
        _def_pm = up.compute_defense_primitive_mods(stats.equipped_prims, context="boss")
        if _def_pm.get("curses_reflected_to_self"):
            self_cursed = True
    if act_n is not None:
        # `sc.compute_defense_summary` adds full Act 1-6 campaign rewards; adjust raw res so Acts 1-6
        # receive ONLY the resistances earned up to `act_num` from `mech.resolve_campaign_rewards`.
        act_rw = mech.resolve_campaign_rewards(choices=cc, act_num=act_n)
        full_rw = mech.resolve_campaign_rewards(choices=cc, act_num=None)
        rf -= float(full_rw.res_pct["fire"] - act_rw.res_pct["fire"])
        rc -= float(full_rw.res_pct["cold"] - act_rw.res_pct["cold"])
        rl -= float(full_rw.res_pct["lightning"] - act_rw.res_pct["lightning"])
    # Priority-2 PoB2 `CalcDefence.lua:964-976`: `% increased Elemental Resistances` scales total uncapped
    # base Elemental Resistance (including campaign rewards & act penalty) and truncates toward zero.
    _inc_ele_res_pct = ts.get("inc_ele_res_pct", 0.0) + gs.get("inc_ele_res_pct", 0.0)
    if _inc_ele_res_pct != 0.0:
        _res_scale = max(0.0, 1.0 + _inc_ele_res_pct / 100.0)
        _full_rw_er = mech.resolve_campaign_rewards(choices=cc, act_num=None)
        _act_pen_er = float(mech.act_ele_res_penalty_pct(act_n))
        _f_off = float(_full_rw_er.res_pct["fire"]) - _act_pen_er
        _c_off = float(_full_rw_er.res_pct["cold"]) - _act_pen_er
        _l_off = float(_full_rw_er.res_pct["lightning"]) - _act_pen_er
        rf = float(math.trunc((rf + _f_off) * _res_scale)) - _f_off
        rc = float(math.trunc((rc + _c_off) * _res_scale)) - _c_off
        rl = float(math.trunc((rl + _l_off) * _res_scale)) - _l_off
    # Apply absolute resistance overrides (`Veil of the Night`, `The Leviathan`, `Glimpse of Chaos`) AFTER
    # campaign rewards, act penalty, and `% increased Elemental Resistances` so final total resistance equals
    # EXACTLY `_res_v` (0.0%, NOT -45%!).
    if _def_pm and _def_pm.get("res_overrides"):
        _full_rw_ov = mech.resolve_campaign_rewards(choices=cc, act_num=None)
        _act_pen_ov = float(mech.act_ele_res_penalty_pct(act_n))
        for _el_k, _res_v in _def_pm["res_overrides"].items():
            if _el_k == "fire":
                rf = float(_res_v) - (float(_full_rw_ov.res_pct["fire"]) + _act_pen_ov)
            elif _el_k == "cold":
                rc = float(_res_v) - (float(_full_rw_ov.res_pct["cold"]) + _act_pen_ov)
            elif _el_k == "lightning":
                rl = float(_res_v) - (float(_full_rw_ov.res_pct["lightning"]) + _act_pen_ov)
            elif _el_k == "chaos":
                rch = float(_res_v) - float(_full_rw_ov.res_pct["chaos"])
    _eff_ev_in = 0.0 if (stats.cannot_evade or (_def_pm and _def_pm.get("cannot_evade"))) else stats.evasion_pre_pmfh
    _hit_convs: dict[str, dict[str, float]] = {}
    if stats.chayulas_gift:
        _hit_convs["physical"] = {"chaos": 0.20}
    _dta_phys_to_fire = 0.0
    if _def_pm:
        for _d_src, _d_dst, _d_pct, _d_hit_only in _def_pm.get("damage_taken_as", ()) or ():
            _src_l = str(_d_src).strip().lower()
            _dst_l = str(_d_dst).strip().lower()
            _frac = float(_d_pct) / 100.0
            if _frac <= 0.0 or not _src_l or not _dst_l:
                continue
            if _src_l == "physical" and _dst_l == "fire":
                _dta_phys_to_fire += float(_d_pct)
            else:
                _row_hc = _hit_convs.setdefault(_src_l, {})
                _row_hc[_dst_l] = _row_hc.get(_dst_l, 0.0) + _frac
    d1 = (state.stage.char_lv, stats.max_life, stats.max_es, stats.armour, _eff_ev_in)
    d2 = (rf, rc, rl, rch)
    d3 = (stats.max_fire_res, stats.max_cold_res, stats.max_light_res, stats.max_chaos_res)
    _ev_to_defl = ts.get("ev_to_deflect", 0.0) + gs.get("ev_to_deflect", 0.0)
    if stats.flat_deflection_rating > 0.0 and _eff_ev_in > 0.0:
        _ev_to_defl += (stats.flat_deflection_rating / _eff_ev_in) * 100.0
    _defl_inc = ts.get("deflect_rating_inc", 0.0) + gs.get("deflect_rating_inc", 0.0)
    if stats.surrounded_boss_active:
        _defl_inc += ts.get("deflect_rating_while_surrounded", 0.0) + gs.get("deflect_rating_while_surrounded", 0.0)
    if _defl_inc != 0.0:
        _ev_to_defl *= max(0.0, 1.0 + _defl_inc / 100.0)
    d4 = (
        ts.get("armour_to_ele", 0.0) + gs.get("armour_to_ele", 0.0),
        _ev_to_defl,
    )
    _ff_mom = ts.get("fortified_flask_mom_pct", 0.0) + gs.get("fortified_flask_mom_pct", 0.0)
    _can_use_mflask = stats.has_mana_flask_equipped and not stats.blood_magic
    _raw_mom_pct = ts.get("mom_pct", 0.0) + gs.get("mom_pct", 0.0) + (_ff_mom if _can_use_mflask else 0.0)
    mom_eff_pct = 100.0 if stats.mind_over_matter else min(100.0, max(0.0, _raw_mom_pct))
    d5 = (_phys_taken_as_fire_pct(stats) + _dta_phys_to_fire, _hit_convs or None)
    d6 = (stats.protect_me_from_harm, stats.chaos_inoculation, mom_eff_pct)
    d7 = (stats.max_mana if mom_eff_pct > 0.0 else 0.0, cc)
    d8 = (
        state.stage.char_lv if is_c else 82,
        "standard_boss" if is_c else "pinnacle",
        mech.act_ele_res_penalty_pct(act_n),
    )
    dsum = sc.compute_defense_summary(**dict(zip(_DEF_KEYS, (*d1, *d2, *d3, *d4, *d5, *d6, *d7, *d8), strict=True)))
    if has_seraphs_heart:
        # Seraph's Heart: 20% chance enemy hits treat all resists as 90% -> EV computed AFTER act penalty & cap.
        def _sh_eff_res(capped_res: float) -> float:
            eff_taken = 0.80 * (1.0 - capped_res / 100.0) + 0.20 * 0.10
            return 100.0 * (1.0 - eff_taken)

        _sh_f = _sh_eff_res(dsum.net_fire_res_pct)
        _sh_c = _sh_eff_res(dsum.net_cold_res_pct)
        _sh_l = _sh_eff_res(dsum.net_light_res_pct)
        _sh_ch = 100.0 if stats.chaos_inoculation else _sh_eff_res(dsum.net_chaos_res_pct)
        _rw_sh = mech.resolve_campaign_rewards(choices=cc)
        _pen_sh = _rw_sh.ele_res_penalty_pct
        dsum = sc.compute_defense_summary(
            **dict(
                zip(
                    _DEF_KEYS,
                    (
                        *d1,
                        _sh_f - (_rw_sh.net_res_pct["fire"] - _pen_sh),
                        _sh_c - (_rw_sh.net_res_pct["cold"] - _pen_sh),
                        _sh_l - (_rw_sh.net_res_pct["lightning"] - _pen_sh),
                        _sh_ch - _rw_sh.net_res_pct["chaos"],
                        max(90.0, stats.max_fire_res),
                        max(90.0, stats.max_cold_res),
                        max(90.0, stats.max_light_res),
                        max(90.0, stats.max_chaos_res),
                        *d4,
                        *d5,
                        *d6,
                        *d7,
                        state.stage.char_lv if is_c else 82,
                        "standard_boss" if is_c else "pinnacle",
                        0,
                    ),
                    strict=True,
                )
            )
        )
    if _def_pm is not None and dsum.total_hit_pool > 0.0:
        _all_taken_inc = float(_def_pm.get("dmg_taken_inc_pct", 0.0) or 0.0)
        _phys_taken_m = max(
            0.01, 1.0 + (_all_taken_inc + float(_def_pm.get("phys_dmg_taken_inc_pct", 0.0) or 0.0)) / 100.0
        )
        _ele_taken_m = max(
            0.01, 1.0 + (_all_taken_inc + float(_def_pm.get("ele_dmg_taken_inc_pct", 0.0) or 0.0)) / 100.0
        )
        _chaos_taken_m = max(
            0.01, 1.0 + (_all_taken_inc + float(_def_pm.get("chaos_dmg_taken_inc_pct", 0.0) or 0.0)) / 100.0
        )
        if _phys_taken_m != 1.0 or _ele_taken_m != 1.0 or _chaos_taken_m != 1.0:
            _ps = 1.0 / _phys_taken_m
            _es = 1.0 / _ele_taken_m
            _cs = 1.0 / _chaos_taken_m
            _pool_s = 1.0 / max(_phys_taken_m, _ele_taken_m, _chaos_taken_m)
            dsum = replace(
                dsum,
                total_hit_pool=dsum.total_hit_pool * _pool_s,
                phys_max_hit=dsum.phys_max_hit * _ps,
                fire_max_hit=dsum.fire_max_hit * _es,
                cold_max_hit=dsum.cold_max_hit * _es,
                light_max_hit=dsum.light_max_hit * _es,
                ele_max_hit=dsum.ele_max_hit * _es,
                chaos_max_hit=(dsum.chaos_max_hit if math.isinf(dsum.chaos_max_hit) else dsum.chaos_max_hit * _cs),
                phys_ehp=dsum.phys_ehp * _ps,
                ele_ehp=dsum.ele_ehp * _es,
                chaos_ehp=(dsum.chaos_ehp if math.isinf(dsum.chaos_ehp) else dsum.chaos_ehp * _cs),
            )
    if (self_cursed or has_atziri_allure) and dsum.total_hit_pool > 0.0:
        c_scale = 1.0 / 1.10
        dsum = replace(
            dsum,
            total_hit_pool=dsum.total_hit_pool * c_scale,
            phys_max_hit=dsum.phys_max_hit * c_scale,
            fire_max_hit=dsum.fire_max_hit * c_scale,
            cold_max_hit=dsum.cold_max_hit * c_scale,
            light_max_hit=dsum.light_max_hit * c_scale,
            ele_max_hit=dsum.ele_max_hit * c_scale,
            chaos_max_hit=(dsum.chaos_max_hit if math.isinf(dsum.chaos_max_hit) else dsum.chaos_max_hit * c_scale),
            phys_ehp=dsum.phys_ehp * c_scale,
            ele_ehp=dsum.ele_ehp * c_scale,
            chaos_ehp=(dsum.chaos_ehp if math.isinf(dsum.chaos_ehp) else dsum.chaos_ehp * c_scale),
        )
    bypass = _damage_bypasses_es_frac(stats)
    if bypass > 0.0 and dsum.total_hit_pool > 0.0:
        eff_pool = min(dsum.total_hit_pool, dsum.mom_effective_life / bypass)
        if eff_pool < dsum.total_hit_pool:
            scale = eff_pool / dsum.total_hit_pool
            dsum = replace(
                dsum,
                total_hit_pool=eff_pool,
                phys_max_hit=dsum.phys_max_hit * scale,
                fire_max_hit=dsum.fire_max_hit * scale,
                cold_max_hit=dsum.cold_max_hit * scale,
                light_max_hit=dsum.light_max_hit * scale,
                ele_max_hit=dsum.ele_max_hit * scale,
                chaos_max_hit=(dsum.chaos_max_hit if math.isinf(dsum.chaos_max_hit) else dsum.chaos_max_hit * scale),
                phys_ehp=dsum.phys_ehp * scale,
                ele_ehp=dsum.ele_ehp * scale,
                chaos_ehp=(dsum.chaos_ehp if math.isinf(dsum.chaos_ehp) else dsum.chaos_ehp * scale),
            )
    # Priority-1 `Sacrifice of Flesh` (Amanamu): 20% of Hit Life Loss is prevented (1/0.80 1-shot life buffer).
    if stats.has_sacrifice_of_flesh and not stats.chaos_inoculation and dsum.total_hit_pool > 0.0:
        _sf_life_mult = 1.0 / max(1e-6, 1.0 - stats.hit_life_loss_prevented_frac)
        _sf_new_life = dsum.mom_effective_life * _sf_life_mult
        _sf_new_total = dsum.energy_shield + _sf_new_life
        _sf_nonch_scale = _sf_new_total / dsum.total_hit_pool
        _sf_ch_denom = 0.5 * dsum.energy_shield + dsum.mom_effective_life
        _sf_ch_scale = (0.5 * dsum.energy_shield + _sf_new_life) / _sf_ch_denom if _sf_ch_denom > 0.0 else 1.0
        dsum = replace(
            dsum,
            total_hit_pool=_sf_new_total,
            phys_max_hit=dsum.phys_max_hit * _sf_nonch_scale,
            fire_max_hit=dsum.fire_max_hit * _sf_nonch_scale,
            cold_max_hit=dsum.cold_max_hit * _sf_nonch_scale,
            light_max_hit=dsum.light_max_hit * _sf_nonch_scale,
            ele_max_hit=dsum.ele_max_hit * _sf_nonch_scale,
            chaos_max_hit=(dsum.chaos_max_hit if math.isinf(dsum.chaos_max_hit) else dsum.chaos_max_hit * _sf_ch_scale),
            phys_ehp=dsum.phys_ehp * _sf_nonch_scale,
            ele_ehp=dsum.ele_ehp * _sf_nonch_scale,
            chaos_ehp=(dsum.chaos_ehp if math.isinf(dsum.chaos_ehp) else dsum.chaos_ehp * _sf_ch_scale),
        )
    # Priority-1 `Keeper of the Arc` (`Runic Influx`): worst-case 10% less Hit dmg taken for one-shot max-hit check.
    if (stats.has_keeper_of_the_arc or (_def_pm and _def_pm.get("runic_influx"))) and dsum.total_hit_pool > 0.0:
        _ri_worst_scale = 1.0 / 0.90
        dsum = replace(
            dsum,
            phys_max_hit=dsum.phys_max_hit * _ri_worst_scale,
            fire_max_hit=dsum.fire_max_hit * _ri_worst_scale,
            cold_max_hit=dsum.cold_max_hit * _ri_worst_scale,
            light_max_hit=dsum.light_max_hit * _ri_worst_scale,
            ele_max_hit=dsum.ele_max_hit * _ri_worst_scale,
            chaos_max_hit=(
                dsum.chaos_max_hit if math.isinf(dsum.chaos_max_hit) else dsum.chaos_max_hit * _ri_worst_scale
            ),
        )
    # Enforce Vigilant View max evade chance cap in DefenseSummary.evade_chance as well as _estimate_pob2_total_ehp.
    if _def_pm and _def_pm.get("max_evade_chance_cap") is not None:
        _ev_cap_d = max(0.0, min(0.95, float(_def_pm["max_evade_chance_cap"]) / 100.0))
        if dsum.evade_chance > _ev_cap_d:
            dsum = replace(dsum, evade_chance=_ev_cap_d)
    # Enforce Doryani's Prototype Lightning Res override in DefenseSummary (`light_max_hit` uses Armour, NOT Lightning Res!).
    if (
        stats.has_doryanis_prototype or (_def_pm and _def_pm.get("doryani_armour_to_light"))
    ) and dsum.total_hit_pool > 0.0:
        _dp_pool = dsum.total_hit_pool
        # Solve h * (1 - armour / (armour + 10 * h)) = pool  =>  h = pool + 0.5 * (sqrt(pool^2 + 0.4*pool*armour) - pool)
        # Exact PoE2 armour formula `dr = ar / (ar + 10*h)` capped at 90%:
        _dp_ar = max(0.0, dsum.armour)
        _dp_lo, _dp_hi = _dp_pool, _dp_pool * 10.0
        for _ in range(32):
            _dp_mid = 0.5 * (_dp_lo + _dp_hi)
            _dp_dr = min(0.90, _dp_ar / (_dp_ar + 10.0 * _dp_mid)) if (_dp_ar + 10.0 * _dp_mid) > 0.0 else 0.0
            if _dp_mid * (1.0 - _dp_dr) <= _dp_pool:
                _dp_lo = _dp_mid
            else:
                _dp_hi = _dp_mid
        _dp_l_mh = _dp_lo
        dsum = replace(
            dsum,
            light_max_hit=_dp_l_mh,
            ele_max_hit=min(dsum.fire_max_hit, dsum.cold_max_hit, _dp_l_mh),
        )
    # Enforce Goregirdle (50% max PDR cap), Abyssus (inc phys dmg taken per Rage), and Coat of Red (self-bleed)
    # in DefenseSummary (`phys_max_hit` & `phys_ehp`) as well as `_estimate_pob2_total_ehp`.
    if dsum.total_hit_pool > 0.0:
        _pdr_cap_d = max(0.10, min(0.90, stats.max_phys_dr_cap / 100.0))
        _new_phys_mh = dsum.phys_max_hit
        _new_phys_ehp = dsum.phys_ehp
        if _pdr_cap_d < 0.90:
            _capped_phys_mh = dsum.total_hit_pool / max(1e-6, 1.0 - _pdr_cap_d)
            if _new_phys_mh > _capped_phys_mh:
                _ratio_p = _capped_phys_mh / max(1e-9, _new_phys_mh)
                _new_phys_mh = _capped_phys_mh
                _new_phys_ehp *= _ratio_p
        _ab_d_m = (
            (1.0 + (stats.abyssus_inc_phys_taken_per_rage * float(stats.max_rage) * 0.5) / 100.0)
            if (stats.has_abyssus and stats.abyssus_inc_phys_taken_per_rage > 0.0)
            else 1.0
        )
        _sb_d_m = 1.0 + (stats.self_bleed_on_hit_chance / 100.0) * 0.15
        if _ab_d_m > 1.0 or _sb_d_m > 1.0:
            _pm_s = 1.0 / (_ab_d_m * _sb_d_m)
            _new_phys_mh *= _pm_s
            _new_phys_ehp *= _pm_s
        if _new_phys_mh != dsum.phys_max_hit or _new_phys_ehp != dsum.phys_ehp:
            dsum = replace(dsum, phys_max_hit=_new_phys_mh, phys_ehp=_new_phys_ehp)
    # Enforce Melting Maelstrom (25% current-Mana Chaos self-damage on flask end) & Ab Aeterno (overencumbrance)
    # conservatively on DefenseSummary.
    if (
        stats.chaos_dmg_pct_current_mana_on_flask_end > 0.0
        and not stats.chaos_inoculation
        and dsum.total_hit_pool > 0.0
    ):
        _mm_ch_m = max(0.0, 1.0 - dsum.net_chaos_res_pct / 100.0)
        _mm_self_dmg = stats.max_mana * (stats.chaos_dmg_pct_current_mana_on_flask_end / 100.0) * _mm_ch_m
        if _mm_self_dmg > 0.0:
            _mm_rem = max(1.0, dsum.total_hit_pool - _mm_self_dmg)
            _mm_s = _mm_rem / dsum.total_hit_pool
            dsum = replace(
                dsum,
                total_hit_pool=_mm_rem,
                phys_max_hit=dsum.phys_max_hit * _mm_s,
                fire_max_hit=dsum.fire_max_hit * _mm_s,
                cold_max_hit=dsum.cold_max_hit * _mm_s,
                light_max_hit=dsum.light_max_hit * _mm_s,
                ele_max_hit=dsum.ele_max_hit * _mm_s,
                chaos_max_hit=(dsum.chaos_max_hit if math.isinf(dsum.chaos_max_hit) else dsum.chaos_max_hit * _mm_s),
                phys_ehp=dsum.phys_ehp * _mm_s,
                ele_ehp=dsum.ele_ehp * _mm_s,
                chaos_ehp=(dsum.chaos_ehp if math.isinf(dsum.chaos_ehp) else dsum.chaos_ehp * _mm_s),
            )
    if stats.overencumbrance_on_dodge_roll and dsum.total_hit_pool > 0.0:
        dsum = replace(
            dsum,
            phys_ehp=dsum.phys_ehp * 0.92,
            ele_ehp=dsum.ele_ehp * 0.92,
            chaos_ehp=(dsum.chaos_ehp if math.isinf(dsum.chaos_ehp) else dsum.chaos_ehp * 0.92),
        )
    # Priority-1 `Runic Ward` + `Guard` (`Svalinn`, `Eventide Petals`, `Duality`): add fatal-hit / hit buffer to pool.
    _rw_guard_buf = max(0.0, stats.runic_ward_max + stats.guard_amount)
    if _rw_guard_buf > 0.0 and dsum.total_hit_pool > 0.0:
        _rw_scale = (dsum.total_hit_pool + _rw_guard_buf) / dsum.total_hit_pool
        dsum = replace(
            dsum,
            total_hit_pool=dsum.total_hit_pool + _rw_guard_buf,
            phys_max_hit=dsum.phys_max_hit * _rw_scale,
            fire_max_hit=dsum.fire_max_hit * _rw_scale,
            cold_max_hit=dsum.cold_max_hit * _rw_scale,
            light_max_hit=dsum.light_max_hit * _rw_scale,
            ele_max_hit=dsum.ele_max_hit * _rw_scale,
            chaos_max_hit=(dsum.chaos_max_hit if math.isinf(dsum.chaos_max_hit) else dsum.chaos_max_hit * _rw_scale),
            phys_ehp=dsum.phys_ehp * _rw_scale,
            ele_ehp=dsum.ele_ehp * _rw_scale,
            chaos_ehp=(dsum.chaos_ehp if math.isinf(dsum.chaos_ehp) else dsum.chaos_ehp * _rw_scale),
        )
    return dsum


def _compute_spirit_for_ws(
    state: BuildState,
    ws_stats: ResolvedWeaponSetStats,
    *,
    skill_specs: Mapping[str, cat.SkillSpec] | None = None,
    sup_effects: Mapping[str, cat.SupportEffect] | None = None,
) -> sc.SpiritLedger:
    ws, act_n = ws_stats.weapon_set, state.stage.act_num
    camp_sp = 100 if act_n is None else (30 if act_n <= 2 else (60 if act_n <= 4 else 100))
    ps_skills: list[sc.PersistentSpiritSkill] = []
    for eq in state.skills:
        if not eq.enabled or ws not in eq.weapon_sets:
            continue
        sp = skill_specs[eq.name] if skill_specs is not None else cat.load_skill_spec(eq.name)
        if sp.reservation_spirit <= 0 and not sp.is_persistent:
            continue
        ex = 0.0
        has_atziri_comm = False
        res_mult = 1.0
        for sn in eq.supports:
            se_sp = sup_effects[sn] if sup_effects is not None else cat.get_support_effect(sn)
            ex += se_sp.spirit_add
            if se_sp.lineage_mechanic == "atziris_communion":
                has_atziri_comm = True
            if se_sp.reservation_mult != 1.0:
                res_mult *= se_sp.reservation_mult
        if sp.reservation_spirit > 0 or ex > 0:
            if has_atziri_comm:
                # Atziri's Communion converts Spirit reservation to % max Life reserved (0 Spirit reserved).
                continue
            eff = (
                ws_stats.tree_stats.get("spirit_res_eff", 0.0)
                + ws_stats.gear_stats.get("spirit_res_eff", 0.0)
                + sp.quality_res_eff_per_q * float(eq.quality) * 100.0
            )
            base_res = float(sp.reservation_spirit)
            if eq.name == "Blasphemy":
                # Blasphemy reserves 60 Spirit per socketed/active Curse on this Weapon Set (scaled by each curse's reservation_mult).
                curse_res_sum = 0.0
                for ceq in state.skills:
                    if (
                        ceq.enabled
                        and ws in ceq.weapon_sets
                        and (
                            skill_specs[ceq.name] if skill_specs is not None else cat.load_skill_spec(ceq.name)
                        ).is_curse
                    ):
                        c_rm = 1.0
                        for csn in ceq.supports:
                            cse = sup_effects[csn] if sup_effects is not None else cat.get_support_effect(csn)
                            if cse.reservation_mult != 1.0:
                                c_rm *= cse.reservation_mult
                        curse_res_sum += 60.0 * c_rm
                base_res = curse_res_sum if curse_res_sum > 0.0 else 60.0
            ps_skills.append(sc.PersistentSpiritSkill(eq.name, base_res * res_mult, float(ex) * res_mult, inc_eff=eff))
    tree_spirit = ws_stats.tree_stats.get("spirit", 0.0)
    no_eq_spirit = bool(ws_stats.tree_stats.get("no_spirit_from_equipment", 0.0) > 0.0)
    eq_spirit = (
        0.0
        if (no_eq_spirit and not ws_stats.lead_me_through_grace)
        else (
            ws_stats.loadout.equipment_spirit
            + ws_stats.loadout.stripped_equipment_spirit
            + ws_stats.spirit_per_idol_bonus
        )
    )
    inc_spirit_pct = float(ws_stats.gear_stats.get("spirit_pct", 0.0) + ws_stats.tree_stats.get("spirit_pct", 0.0))
    has_no_spirit = bool(
        ws_stats.tree_stats.get("no_spirit", 0.0) > 0.0 or ws_stats.gear_stats.get("no_spirit", 0.0) > 0.0
    )
    spirit_set_val: float | None = None
    res_eff_bonus = 0.0
    if ws_stats.equipped_prims:
        _sp_pm = up.compute_spirit_primitive_mods(ws_stats.equipped_prims)
        if _sp_pm.get("no_spirit"):
            has_no_spirit = True
        if _sp_pm.get("spirit_set") is not None:
            spirit_set_val = float(_sp_pm["spirit_set"])
        if _sp_pm.get("spirit_flat"):
            tree_spirit += float(_sp_pm["spirit_flat"])
        res_eff_bonus += float(_sp_pm.get("reservation_eff_pct", 0.0) or 0.0)
        _stat_lookup = {
            "str": float(ws_stats.strength),
            "strength": float(ws_stats.strength),
            "dex": float(ws_stats.dexterity),
            "dexterity": float(ws_stats.dexterity),
            "int": float(ws_stats.intelligence),
            "intelligence": float(ws_stats.intelligence),
            "life": float(ws_stats.max_life),
            "max_life": float(ws_stats.max_life),
            "mana": float(ws_stats.max_mana),
            "max_mana": float(ws_stats.max_mana),
            "es": float(ws_stats.max_es),
            "max_es": float(ws_stats.max_es),
        }
        for _sps in _sp_pm.get("spirit_per_stat", ()) or ():
            _src_k = str(_sps.get("src_stat", "")).strip().lower()
            _per = float(_sps.get("per_amount", 0.0) or 0.0)
            _dst = float(_sps.get("dst_amount", 0.0) or 0.0)
            if _per > 0.0 and _dst != 0.0 and _src_k in _stat_lookup:
                _gain = math.floor(max(0.0, _stat_lookup[_src_k]) / _per) * _dst
                if _sps.get("cap") is not None:
                    _gain = min(_gain, float(_sps["cap"]))
                tree_spirit += _gain
    ledger = sc.compute_spirit_ledger(
        ps_skills,
        campaign_spirit=camp_sp,
        equipment_flat_spirit=eq_spirit,
        passive_area_spirit=tree_spirit,
        lead_me_through_grace=ws_stats.lead_me_through_grace,
        body_local_evasion=ws_stats.loadout.body_local_evasion,
        body_local_es=ws_stats.loadout.body_local_es,
        global_inc_res_eff_pct=res_eff_bonus,
        less_spirit_pct=float(ws_stats.tree_stats.get("less_spirit", 0.0)),
        inc_spirit_pct=inc_spirit_pct,
        has_no_spirit=has_no_spirit,
        less_spirit_res_eff_pct=float(ws_stats.tree_stats.get("less_spirit_res_eff", 0.0)),
    )
    if not has_no_spirit and spirit_set_val is not None:
        _cap = max(0, math.floor(spirit_set_val))
        ledger = replace(
            ledger,
            campaign_spirit=0,
            equipment_spirit_effective=0,
            jewel_item_spirit_effective=0,
            passive_area_spirit=0,
            grace_body_spirit=0,
            total_capacity=_cap,
            unreserved_spirit=_cap - ledger.total_reserved,
            is_legal=ledger.total_reserved <= _cap,
        )
    return ledger


def _ascendancy_id_to_name(raw_tree: Mapping[str, Any]) -> dict[str, str]:
    return {
        str(a["id"]): str(a["name"])
        for cls in raw_tree.get("classes", ())
        for a in cls.get("ascendancies", ())
        if a.get("id") and a.get("name")
    }


@functools.lru_cache(maxsize=64)
def _cached_tree_graph(class_name: str, ascendancy_id: str, tree_root: str) -> tg.TreeGraph:
    return tg.TreeGraph(class_name=class_name, ascendancy_id=ascendancy_id, roots=[tree_root])


@functools.lru_cache(maxsize=1)
def _cached_ascendancy_id_to_name() -> dict[str, str]:
    return _ascendancy_id_to_name(tg.load_raw_tree())


@functools.lru_cache(maxsize=4096)
def _cached_rare_policy_errors(
    tier: str,
    slot: str,
    name: str,
    lines: tuple[str, ...],
    tiers: tuple[int | None, ...],
    cnt: int,
    rv: tuple[Any, ...],
    special_affix_indices: tuple[int, ...] = (),
    stage_num: int | None = None,
) -> tuple[str, ...]:
    return tuple(
        rp.validate_rare_item_policy(
            tier,
            slot=slot,
            item_name=name,
            explicit_lines=lines,
            affix_tiers=list(tiers),
            affix_mod_count=cnt,
            affix_ranges_and_values=list(rv),
            stage_num=stage_num,
            special_affix_indices=list(special_affix_indices),
        )
    )


@functools.lru_cache(maxsize=2048)
def _cached_skill_bar_legality(
    bar_sig: tuple[tuple[str, tuple[str, ...], int, int, bool, bool, frozenset[int]], ...],
    char_lv: int,
    max_sup: int,
    max_slots: int,
) -> tuple[tuple[str, ...], int, dict[int, tuple[int, int, int]]]:
    entries = [gm.SkillBarEntry(*row) for row in bar_sig]
    slots_used, _, _ = gm.count_socketed_skill_gem_slots(entries)
    errs = tuple(
        gm.validate_skill_bar_legality(
            entries,
            char_lv=char_lv,
            max_supports_per_host=max_sup,
            max_skill_slots=max_slots,
            check_poe2db_compatibility=True,
        )
    )
    ws_reqs = {}
    for wn in (1, 2, 3):
        a, b = (
            gm.calc_global_support_reqs(entries, weapon_set=wn),
            gm.calc_per_skill_support_reqs(entries, char_lv, weapon_set=wn),
        )
        ws_reqs[wn] = (max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2]))
    return errs, slots_used, ws_reqs


@functools.lru_cache(maxsize=4096)
def _cached_disconnected_count(
    class_name: str,
    ascendancy_id: str,
    tree_root: str,
    ws_fs: frozenset[str],
    extra_roots: tuple[str, ...] = (),
) -> int:
    graph = _cached_tree_graph(class_name, ascendancy_id, tree_root)
    starts = {tree_root, *(r for r in extra_roots if r in graph.adj)}
    vis, q = set(starts), deque(sorted(starts))
    while q:
        for nb in graph.adj.get(q.popleft(), ()):
            if nb in ws_fs and nb not in vis:
                vis.add(nb)
                q.append(nb)
    return len(ws_fs - vis)


def _jewel_disc_cache_sig(jw: je.Jewel) -> tuple[Any, ...]:
    if isinstance(jw, je.FromNothingJewel):
        return ("FromNothing", str(jw.socket_nid), str(jw.keystone_name))
    if isinstance(jw, je.ControlledMetamorphosisJewel):
        return ("ControlledMetamorphosis", str(jw.socket_nid), str(jw.ring_name))
    if isinstance(jw, je.VoicesJewel):
        ss_val: Any = (
            jw.sinister_sockets
            if (isinstance(jw.sinister_sockets, int) and not isinstance(jw.sinister_sockets, bool))
            else repr(jw.sinister_sockets)
        )
        return ("Voices", str(jw.socket_nid), ss_val, tuple(jw.allocated_sinister_sockets))
    if isinstance(jw, je.SplitPersonalityJewel):
        return ("SplitPersonality", str(jw.socket_nid), str(jw.starting_class))
    return (type(jw).__name__, str(getattr(jw, "socket_nid", "")))


@functools.lru_cache(maxsize=2048)
def _cached_disconnected_jewel_errors(
    base_nodes_fs: frozenset[str],
    disc_nodes_fs: frozenset[str],
    jewel_sigs: tuple[tuple[Any, ...], ...],
    ascendancy_id: str,
    unlocked_nodes_fs: frozenset[str],
) -> tuple[str, ...]:
    jewels_min: list[je.Jewel] = []
    for sig in jewel_sigs:
        kind = sig[0]
        if kind == "FromNothing":
            jewels_min.append(je.FromNothingJewel(keystone_name=sig[2], socket_nid=sig[1]))
        elif kind == "ControlledMetamorphosis":
            jewels_min.append(
                je.ControlledMetamorphosisJewel(ring_name=sig[2], socket_nid=sig[1], all_ele_res_penalty=0.0)
            )
        elif kind == "Voices":
            if isinstance(sig[2], int) and not isinstance(sig[2], bool):
                jewels_min.append(
                    je.VoicesJewel(
                        sinister_sockets=sig[2],
                        socket_nid=sig[1],
                        allocated_sinister_sockets=tuple(sig[3]),
                    )
                )
        elif kind == "SplitPersonality":
            jewels_min.append(je.SplitPersonalityJewel(starting_class=sig[2], socket_nid=sig[1]))
    report = je.get_default_geometry().validate_disconnected_allocations(
        base_nodes_fs,
        disc_nodes_fs,
        jewels_min,
        ascendancy_id=ascendancy_id,
        unlocked_nodes=unlocked_nodes_fs,
    )
    return tuple(report.errors)


def _independently_reachable_from_root(
    graph: tg.TreeGraph,
    root_s: str,
    node_set: set[str],
) -> set[str]:
    """Return subset of ``node_set`` connected to ``root_s`` without any Split Personality extra roots."""
    if not node_set or root_s not in graph.adj:
        return set()
    vis = {root_s}
    q = deque([root_s])
    while q:
        u = q.popleft()
        for nb in graph.adj.get(u, ()):
            if nb in node_set and nb not in vis:
                vis.add(nb)
                q.append(nb)
    return vis & node_set


def _validate_tree_ascendancy_and_disconnected(state: BuildState, violations: list[str]) -> None:
    raw_nodes, asc_names = tg.load_raw_tree()["nodes"], _cached_ascendancy_id_to_name()
    graph = _cached_tree_graph(state.spec.class_name, state.ascendancy_id, state.spec.tree_root)
    if state.asc_nodes:
        if not state.ascendancy_id:
            violations.append(f"asc_nodes allocated ({len(state.asc_nodes)}) without selecting an ascendancy_id")
        else:
            exp_name = asc_names.get(state.ascendancy_id, "")
            for anid in state.asc_nodes:
                if (nd := raw_nodes.get(str(anid))) is None:
                    violations.append(f"Unknown ascendancy node {anid!r}")
                    continue
                nd_aid = str(nd.get("ascendancyId") or "")
                nd_anm = str(nd.get("ascendancyName") or asc_names.get(nd_aid, ""))
                if (nd_aid and nd_aid != state.ascendancy_id) or (not nd_aid and exp_name and nd_anm != exp_name):
                    violations.append(
                        f"Ascendancy node {anid} ({nd.get('name')}) belongs to {nd_anm or nd_aid!r}, not {exp_name or state.ascendancy_id!r}"
                    )
            paid_pts = paid_ascendancy_point_count(state.asc_nodes, graph)
            if paid_pts > state.stage.asc_pts:
                violations.append(f"Ascendancy points {paid_pts} > {state.stage.name} budget {state.stage.asc_pts}")

    has_mm = NODE_MANIFOLD_MASTER in {str(n) for n in state.asc_nodes}
    for ws_k in ("ws1_mastery", "ws2_mastery", "ws3_mastery"):
        if state.asc_choices.get(ws_k) and not has_mm:
            violations.append(f"{ws_k} ({state.asc_choices[ws_k]}) requires Manifold Master ({NODE_MANIFOLD_MASTER})")
    sh, w1, w2, w3, disc = (
        {str(n) for n in xs}
        for xs in (state.shared_nodes, state.ws1_nodes, state.ws2_nodes, state.ws3_nodes, state.disconnected_nodes)
    )
    has_unlock_jewel = any(
        isinstance(
            jw,
            (
                je.FromNothingJewel,
                je.ControlledMetamorphosisJewel,
                je.MegalomaniacJewel,
                je.VoicesJewel,
                je.SplitPersonalityJewel,
            ),
        )
        for jw in state.jewels.values()
    )
    if disc and not has_unlock_jewel:
        violations.append(
            f"disconnected_nodes ({len(state.disconnected_nodes)}) require an unlocking radius/Megalomaniac/Voices/Split Personality jewel"
        )

    base_union = sh | w1 | w2 | w3
    geom = je.get_default_geometry()
    if state.jewels:
        _, j_struct_errs = je.validate_jewel_loadout_structural(list(state.jewels.values()), base_union, geom)
        violations.extend(j_struct_errs)
    if overlap := (disc & base_union):
        violations.append(f"disconnected_nodes overlap connected tree nodes: {sorted(overlap)}")
    non_overlap_disc = disc - base_union
    cls_n, asc_id, root_s = state.spec.class_name, state.ascendancy_id, str(state.spec.tree_root)
    base_union_reachable = _independently_reachable_from_root(graph, root_s, base_union) if base_union else set()

    # Valid Voices jewels whose host socket is independently reachable from `root_s` (or allocated in base_union
    # for disconnected-only helper tests where `root_s` is omitted from minimal fixtures).
    has_root_in_base = root_s in base_union
    union_voices_sinister: set[str] = set()
    valid_voices: list[je.VoicesJewel] = []
    for jw in state.jewels.values():
        if isinstance(jw, je.VoicesJewel) and not je.validate_jewel_mechanics(jw, geom=geom):
            valid_voices.append(jw)
            host_ok = (jw.socket_nid in base_union_reachable) if has_root_in_base else (jw.socket_nid in base_union)
            if host_ok:
                union_voices_sinister.update(jw.effective_sinister_sockets())

    if non_overlap_disc and has_unlock_jewel:
        eligible_disc_jewels: list[je.Jewel] = []
        for jw in state.jewels.values():
            if isinstance(jw, (je.FromNothingJewel, je.ControlledMetamorphosisJewel)):
                eligible_disc_jewels.append(jw)
            elif isinstance(jw, je.VoicesJewel):
                if jw in valid_voices:
                    eligible_disc_jewels.append(jw)
            elif isinstance(jw, je.SplitPersonalityJewel):
                sp_host_ok = (
                    jw.socket_nid in (base_union_reachable | union_voices_sinister)
                    if has_root_in_base
                    else jw.socket_nid in (base_union | union_voices_sinister)
                )
                if sp_host_ok:
                    eligible_disc_jewels.append(jw)
        jewel_sigs = tuple(sorted(_jewel_disc_cache_sig(jw) for jw in eligible_disc_jewels))
        unlocked_fs = frozenset(base_union | {str(n) for n in state.asc_nodes})
        violations.extend(
            _cached_disconnected_jewel_errors(
                frozenset(base_union),
                frozenset(non_overlap_disc),
                jewel_sigs,
                state.ascendancy_id,
                unlocked_fs,
            )
        )
    free_disc: set[str] = set(union_voices_sinister)
    for jw in state.jewels.values():
        if isinstance(jw, je.SplitPersonalityJewel):
            sp_host_ok = (
                jw.socket_nid in (base_union_reachable | union_voices_sinister)
                if has_root_in_base
                else jw.socket_nid in (base_union | union_voices_sinister)
            )
            if sp_host_ok:
                sr = je.SPLIT_PERSONALITY_CLASS_ROOTS.get(jw.starting_class)
                if sr:
                    free_disc.add(sr)
    eff_budget = effective_passive_budget(state.stage, state.asc_nodes, graph)
    if (tot := len(sh) + len((disc - base_union) - free_disc) + max(len(w1), len(w2), len(w3))) > eff_budget:
        violations.append(f"Passive points {tot} > {state.stage.name} budget {eff_budget}")
    if not (sh or w1 or w2 or w3):
        return
    for lbl, ws_set in [("WS1", sh | w1), ("WS2", sh | w2)] + ([("WS3", sh | w3)] if w3 else []):
        if not ws_set:
            continue
        ws_base_reach = _independently_reachable_from_root(graph, root_s, ws_set)
        ws_voices_sin: set[str] = set()
        for vjw in valid_voices:
            if vjw.socket_nid in ws_base_reach:
                ws_voices_sin.update(vjw.effective_sinister_sockets())
        ws_sp_hosts = ws_base_reach | ws_voices_sin
        ws_sp_roots: list[str] = []
        for jw in state.jewels.values():
            if isinstance(jw, je.SplitPersonalityJewel) and jw.socket_nid in ws_sp_hosts:
                sr = je.SPLIT_PERSONALITY_CLASS_ROOTS.get(jw.starting_class)
                if sr:
                    ws_sp_roots.append(sr)
        disc_cnt = _cached_disconnected_count(cls_n, asc_id, root_s, frozenset(ws_set), tuple(sorted(set(ws_sp_roots))))
        if disc_cnt:
            violations.append(f"{lbl} passive tree disconnected from root {state.spec.tree_root}: {disc_cnt} nodes")


def _estimate_pob2_total_ehp(
    dsum: sc.DefenseSummary,
    stats: ResolvedWeaponSetStats,
    *,
    is_campaign: bool,
    state: BuildState | None = None,
    self_cursed: bool | None = None,
) -> float:
    """Calibrated PoB2 v0.26.0 TotalEHP estimator matching ``CalcDefence.lua`` (full EV + 70% enemy crit bonus)."""
    # Raw headless PoB2 v0.26.0 evaluates TotalEHP using un-buffed base evasion (without Wind Dancer stages);
    # keep `wind_dancer_ev_mult` in `def_ws1`/`def_ws2` combat stats and `SimResult.wind_dancer_ev_mult`.
    if (
        abs(float(stats.wind_dancer_ev_mult) - 1.0) > 1e-9
        and abs(float(stats.evasion_pre_pmfh) - float(stats.evasion_base)) > 1e-9
        and not stats.cannot_evade
    ):
        if state is not None:
            dsum = _compute_defense_for_ws(
                state, replace(stats, evasion_pre_pmfh=stats.evasion_base), self_cursed=self_cursed
            )
        else:
            ev_base_in = max(0.0, float(stats.evasion_base)) * (
                sc.PROTECT_ME_FROM_HARM_EV_MULT if stats.protect_me_from_harm else 1.0
            )
            monster = mech.monster_stats(
                level=dsum.level if is_campaign else 82,
                profile="standard_boss" if is_campaign else "pinnacle",
            )
            dsum = replace(dsum, evade_chance=mech.player_evade_chance(ev_base_in, monster.accuracy))
    base_d = 965.0 if not is_campaign else max(50.0, 12.0 * dsum.level)
    d_chaos = float(round(base_d / 2.5))
    total_in = 4.0 * base_d + d_chaos
    ele_pen = 0.0 if is_campaign else 3.0
    _ehp_def_pm = (
        up.compute_defense_primitive_mods(stats.equipped_prims, context="boss") if stats.equipped_prims else None
    )
    _ev_cap_pct = float((_ehp_def_pm.get("max_evade_chance_cap") or 95.0) if _ehp_def_pm else 95.0)
    ev_c = max(0.0, min(_ev_cap_pct / 100.0, float(dsum.evade_chance)))
    crit_eff = 1.0 if stats.has_brass_dome else (1.0 + 0.05 * (1.0 - ev_c) * 0.70)

    def _ar(arm: float, dmg: float) -> float:
        return min(0.90, arm / (arm + 10.0 * dmg)) if (arm > 0.0 and dmg > 0.0) else 0.0

    gs = stats.gear_stats
    ts = stats.tree_stats
    p_f = min(1.0, max(0.0, _phys_taken_as_fire_pct(stats) / 100.0))
    p_l = min(1.0, max(0.0, (ts.get("phys_taken_as_light", 0.0) + gs.get("phys_taken_as_light", 0.0)) / 100.0))
    p_c = min(1.0, max(0.0, (ts.get("phys_taken_as_cold", 0.0) + gs.get("phys_taken_as_cold", 0.0)) / 100.0))
    p_ch_g = min(1.0, max(0.0, (ts.get("phys_taken_as_chaos", 0.0) + gs.get("phys_taken_as_chaos", 0.0)) / 100.0))
    p_ch = min(1.0, (0.20 if stats.chayulas_gift else 0.0) + p_ch_g)
    nf_to_f = min(1.0, max(0.0, stats.non_fire_taken_as_fire_pct / 100.0)) if stats.has_xophs_blood else 0.0
    if _ehp_def_pm:
        for _d_src, _d_dst, _d_pct, _d_ho in _ehp_def_pm.get("damage_taken_as", ()) or ():
            _s_l = str(_d_src).strip().lower()
            _d_l = str(_d_dst).strip().lower()
            _fr = max(0.0, float(_d_pct) / 100.0)
            if _s_l == "physical":
                if _d_l == "fire":
                    p_f += _fr
                elif _d_l == "lightning":
                    p_l += _fr
                elif _d_l == "cold":
                    p_c += _fr
                elif _d_l == "chaos":
                    p_ch += _fr
            elif _s_l in ("non_fire", "non-fire", "all_non_fire") and _d_l == "fire":
                nf_to_f = min(1.0, nf_to_f + _fr)
    p_tot = p_f + p_l + p_c + p_ch
    if p_tot > 1.0:
        p_f, p_l, p_c, p_ch = p_f / p_tot, p_l / p_tot, p_c / p_tot, p_ch / p_tot
    ele_arm = dsum.armour * max(0.0, dsum.armour_applies_to_ele_pct) / 100.0
    fire_arm = ele_arm + dsum.armour * max(0.0, (ts.get("armour_to_fire", 0.0) + gs.get("armour_to_fire", 0.0))) / 100.0
    p_raw = base_d * crit_eff
    p_phys = p_raw * max(0.0, 1.0 - p_f - p_l - p_c - p_ch)
    p_fire = p_raw * p_f + (p_phys + p_raw * (p_l + p_c)) * nf_to_f
    p_phys *= 1.0 - nf_to_f
    p_light_c = p_raw * p_l * (1.0 - nf_to_f)
    p_cold_c = p_raw * p_c * (1.0 - nf_to_f)
    _doryani_on = bool(stats.has_doryanis_prototype or (_ehp_def_pm and _ehp_def_pm.get("doryani_armour_to_light")))
    f_m, c_m, l_m = (
        max(0.0, 1.0 - (r - ele_pen) / 100.0)
        for r in (dsum.net_fire_res_pct, dsum.net_cold_res_pct, dsum.net_light_res_pct)
    )
    if _doryani_on:
        # Priority-1 `Doryani's Prototype`: Lightning Res does not affect Lightning dmg taken; Armour applies to Lightning.
        l_m = 1.0
    ch_m = 0.0 if stats.chaos_inoculation else max(0.0, 1.0 - dsum.net_chaos_res_pct / 100.0)
    eh_dr = 1.0 - _ar(ele_arm, p_raw)
    eh_f_dr = 1.0 - _ar(fire_arm, p_raw)
    eh_l_dr = (1.0 - _ar(dsum.armour, p_raw)) if _doryani_on else eh_dr
    flat_pdr = min(0.90, max(0.0, (ts.get("phys_dr_pct", 0.0) + gs.get("phys_dr_pct", 0.0)) / 100.0))
    abyssus_pt_mult = (
        (1.0 + (stats.abyssus_inc_phys_taken_per_rage * float(stats.max_rage) * 0.5) / 100.0)
        if stats.has_abyssus
        else 1.0
    )
    _all_ti = float(_ehp_def_pm.get("dmg_taken_inc_pct", 0.0) or 0.0) if _ehp_def_pm else 0.0
    _phys_ti_m = (
        max(0.01, 1.0 + (_all_ti + float(_ehp_def_pm.get("phys_dmg_taken_inc_pct", 0.0) or 0.0)) / 100.0)
        if _ehp_def_pm
        else 1.0
    )
    _ele_ti_m = (
        max(0.01, 1.0 + (_all_ti + float(_ehp_def_pm.get("ele_dmg_taken_inc_pct", 0.0) or 0.0)) / 100.0)
        if _ehp_def_pm
        else 1.0
    )
    _chaos_ti_m = (
        max(0.01, 1.0 + (_all_ti + float(_ehp_def_pm.get("chaos_dmg_taken_inc_pct", 0.0) or 0.0)) / 100.0)
        if _ehp_def_pm
        else 1.0
    )
    _pdr_cap = max(0.10, min(0.90, stats.max_phys_dr_cap / 100.0))
    _self_bleed_m = 1.0 + (stats.self_bleed_on_hit_chance / 100.0) * 0.15
    t_phys = (
        p_phys
        * max(1.0 - _pdr_cap, 1.0 - min(_pdr_cap, _ar(dsum.effective_armour_for_phys, p_phys) + flat_pdr))
        * abyssus_pt_mult
        * _phys_ti_m
        * _self_bleed_m
    )
    _molten_tenet_fire_m = 1.0 + (
        float(_ehp_def_pm.get("enemies_extra_fire_pct", 0.0) or 0.0) / 100.0 if _ehp_def_pm else 0.0
    )
    t_fire = (p_fire * (1.0 - _ar(fire_arm, p_fire)) * f_m + p_raw * eh_f_dr * f_m) * _ele_ti_m * _molten_tenet_fire_m
    _t_light_arm = dsum.armour if _doryani_on else ele_arm
    t_light_conv = p_light_c * (1.0 - _ar(_t_light_arm, p_light_c)) * l_m * _ele_ti_m
    t_cold_conv = p_cold_c * (1.0 - _ar(ele_arm, p_cold_c)) * c_m * _ele_ti_m
    t_chaos = (d_chaos * crit_eff + p_raw * p_ch) * ch_m * _chaos_ti_m
    _unlucky_in = (_ehp_def_pm.get("enemy_hit_unlucky_scopes") or set()) if _ehp_def_pm else set()
    _unlk_phys_m = (2.0 * 0.8 + 1.2) / 3.0 if "physical" in _unlucky_in else 1.0
    _unlk_light_m = (2.0 * 0.2 + 1.8) / 3.0 if "lightning" in _unlucky_in else 1.0
    _unlk_all_m = 0.97 if "all_low_life" in _unlucky_in else 1.0
    t_phys *= _unlk_phys_m * _unlk_all_m
    t_light_conv *= _unlk_light_m * _unlk_all_m
    t_fire *= _unlk_all_m
    t_cold_conv *= _unlk_all_m
    t_chaos *= _unlk_all_m

    base_blk = float(getattr(stats.loadout, "shield_block", 0.0) or 0.0)
    inc_blk = ts.get("inc_block", 0.0) + gs.get("inc_block", 0.0)
    flat_blk = ts.get("block_pct", 0.0) + gs.get("block_pct", 0.0)
    _cant_blk = stats.cannot_block or bool(_ehp_def_pm and _ehp_def_pm.get("cannot_block"))
    block_c = 0.0 if _cant_blk else (min(75.0, max(0.0, base_blk * max(0.0, 1.0 + inc_blk / 100.0) + flat_blk)) / 100.0)
    _lucky_blk = bool((_ehp_def_pm and _ehp_def_pm.get("lucky_block")) or stats.lucky_block)
    if _lucky_blk and block_c > 0.0:
        block_c = 1.0 - (1.0 - block_c) ** 2
    _bdt_raw = _ehp_def_pm.get("block_dmg_taken_pct") if _ehp_def_pm else None
    if _bdt_raw is None and stats.block_dmg_taken_pct > 0.0:
        _bdt_raw = stats.block_dmg_taken_pct
    _bdt_frac = max(0.0, min(1.0, float(_bdt_raw) / 100.0)) if _bdt_raw is not None else 0.0
    defl_eff = min(
        1.0,
        max(
            0.0,
            mech.BASE_DEFLECT_DR
            + (
                ts.get("deflect_prevent_pct", 0.0)
                + gs.get("deflect_prevent_pct", 0.0)
                + stats.magic_barrier_deflect_prevent_pct
            )
            / 100.0,
        ),
    )
    _taken_red_m = max(0.10, 1.0 - stats.dmg_taken_red_pct / 100.0)
    _runic_influx_m = (
        0.75 if (stats.has_keeper_of_the_arc or (_ehp_def_pm and _ehp_def_pm.get("runic_influx"))) else 1.0
    )
    mit = (
        max(0.05, (1.0 - block_c * (1.0 - _bdt_frac)) * (1.0 - dsum.deflect_chance * defl_eff))
        * _taken_red_m
        * _runic_influx_m
    )
    non_ch = (
        t_phys
        + t_fire
        + t_light_conv
        + t_cold_conv
        + p_raw * (eh_dr * c_m + eh_l_dr * l_m * _unlk_light_m) * _unlk_all_m * _ele_ti_m
    ) * mit
    if stats.overencumbrance_on_dodge_roll:
        non_ch *= 1.08
        t_chaos *= 1.08
    ch_hit = t_chaos * mit
    es_pool = max(0.0, dsum.energy_shield)
    if stats.es_recharge_delay_s > 4.0 and es_pool > 0.0:
        # Honest Gloamgown downside: 10s base ES Recharge Delay impairs sustained ES recovery vs 4s base.
        _delay_pen = max(0.75, 1.0 - 0.025 * (stats.es_recharge_delay_s - 4.0))
        es_pool *= _delay_pen
    # Wave 21 PoB2 v0.26.0 parity: strip conditional `fortified_flask_mom_pct` ("used a Mana Flask in past 8s")
    # and temporary 4s Guard (`mana_flask_guard_amt`) so TotalEHP matches unbuffed PoB2 `CalcDefence.lua`.
    _ff_mom_ehp = ts.get("fortified_flask_mom_pct", 0.0) + gs.get("fortified_flask_mom_pct", 0.0)
    if (
        _ff_mom_ehp > 0.0
        and stats.has_mana_flask_equipped
        and not stats.blood_magic
        and not stats.mind_over_matter
        and not stats.chaos_inoculation
    ):
        _base_mom_pct = min(100.0, max(0.0, ts.get("mom_pct", 0.0) + gs.get("mom_pct", 0.0)))
        life_pool = max(
            1.0,
            sc.compute_mom_pool(
                dsum.effective_life, stats.max_mana if _base_mom_pct > 0.0 else 0.0, _base_mom_pct / 100.0
            ),
        )
    else:
        life_pool = 1.0 if stats.chaos_inoculation else max(1.0, dsum.mom_effective_life)
    if stats.has_sacrifice_of_flesh and not stats.chaos_inoculation:
        life_pool = life_pool / max(1e-6, 1.0 - stats.hit_life_loss_prevented_frac)
    if stats.runic_ward_max > 0.0 or stats.guard_amount > 0.0:
        life_pool += max(0.0, stats.runic_ward_max + stats.guard_amount)
    if stats.recoup_speed_inc > 0.0 and stats.life_recoup_pct > 0.0 and not stats.chaos_inoculation:
        # Faster recoup speeds up effective life recovery against sustained hits (small conservative EHP credit).
        life_pool *= 1.0 + min(0.15, (stats.life_recoup_pct / 100.0) * (stats.recoup_speed_inc / 100.0) * 0.25)
    if stats.chaos_dmg_pct_current_mana_on_flask_end > 0.0 and not stats.chaos_inoculation:
        _mm_ehp_dmg = stats.max_mana * (stats.chaos_dmg_pct_current_mana_on_flask_end / 100.0) * ch_m
        life_pool = max(1.0, life_pool - _mm_ehp_dmg)
    es_rate = non_ch + (0.0 if stats.chaos_inoculation else 2.0 * ch_hit)
    hits_to_die = ((es_pool / es_rate) if (es_pool > 0.0 and es_rate > 1e-9) else 0.0) + (
        life_pool / max(1e-9, non_ch + ch_hit)
    )
    bypass = _damage_bypasses_es_frac(stats)
    if bypass > 0.0:
        hits_to_die = min(hits_to_die, life_pool / max(1e-9, non_ch * bypass + ch_hit))
    ehp = float(hits_to_die * total_in / max(0.05, 1.0 - ev_c))
    if self_cursed is None:
        self_cursed = state is not None and _has_self_curse_support(state, stats.weapon_set)
    if self_cursed:
        ehp *= 1.0 / 1.10
    if stats.lead_the_crusade_mode == "surrounded" or (
        stats.lead_the_crusade_mode == "boss" and stats.surrounded_boss_active
    ):
        ehp *= 1.0 / 0.85
    return ehp


@functools.lru_cache(maxsize=4096)
def _cached_mod_entry(table: str, mod_name: str) -> tuple[bool, int, tuple[tuple[float, float], ...]]:
    try:
        row = im.load_mod_table(table).get(mod_name)
    except (FileNotFoundError, KeyError, OSError):
        return (False, 0, ())
    if not row:
        return (False, 0, ())
    raw = str(row.get("str", ""))
    req_ilvl = int(row.get("level", 0) or 0)
    rngs = tuple((float(lo), float(hi)) for lo, hi in rp.parse_rare_mod_ranges(raw))
    return (True, req_ilvl, rngs)


_SPECIAL_RANGE_RE = re.compile(r"\(([-+]?\d+(?:\.\d+)?)\s*[-—–]\s*([-+]?\d+(?:\.\d+)?)\)")


def _validate_special_affix_text(
    text: str,
    raw_lines: tuple[str, ...],
    rngs: tuple[tuple[float, float], ...],
    values: tuple[float, ...],
) -> bool:
    """Strictly verify a Desecrated/Essence affix's text and values match a datamined template."""
    if len(values) != len(rngs):
        return False
    tmpl = "\n".join(raw_lines).strip()
    if not tmpl:
        return False

    def _esc_ws(chunk: str) -> str:
        return r"\s+".join(re.escape(tok) for tok in re.split(r"\s+", chunk))

    parts: list[str] = []
    pos = 0
    for m in _SPECIAL_RANGE_RE.finditer(tmpl):
        parts.append(_esc_ws(tmpl[pos : m.start()]))
        parts.append(r"([-+]?\d+(?:\.\d+)?)")
        pos = m.end()
    parts.append(_esc_ws(tmpl[pos:]))
    rx = re.compile("^" + "".join(parts) + "$", re.IGNORECASE)
    mt = rx.fullmatch(str(text or "").strip())
    if mt is None or len(mt.groups()) != len(rngs):
        return False
    for idx, (g_s, (lo, hi)) in enumerate(zip(mt.groups(), rngs)):
        try:
            gv = float(g_s)
            vv = float(values[idx])
        except (ValueError, TypeError):
            return False
        if not (math.isfinite(gv) and math.isfinite(vv) and math.isfinite(lo) and math.isfinite(hi)):
            return False
        if abs(gv - vv) > 0.01 + 1e-6:
            return False
        lo_n, hi_n = min(lo, hi), max(lo, hi)
        if gv < lo_n - 1e-6 or gv > hi_n + 1e-6:
            return False
    return True


@functools.lru_cache(maxsize=1)
def _special_mod_entries_index() -> tuple[
    dict[str, tuple[tuple[int, tuple[tuple[float, float], ...], tuple[str, ...]], ...]],
    dict[str, tuple[tuple[int, tuple[tuple[float, float], ...], tuple[str, ...]], ...]],
]:
    fp = _P.POE2DB_DIR / "special_mods_1.0.json"
    if not fp.is_file():
        return ({}, {})
    raw = json.loads(fp.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        return ({}, {})
    des_tmp: dict[str, list[tuple[int, tuple[tuple[float, float], ...], tuple[str, ...]]]] = defaultdict(list)
    for entry in raw.get("desecrated_mods") or ():
        if not isinstance(entry, Mapping):
            continue
        mid = str(entry.get("id") or "").strip()
        if not mid:
            continue
        lv = int(entry.get("level", 1) or 1)
        lines_t = tuple(str(x) for x in (entry.get("lines") or ()))
        rngs = tuple((float(lo), float(hi)) for lo, hi in rp.parse_rare_mod_ranges("\n".join(lines_t)))
        cand = (lv, rngs, lines_t)
        if cand not in des_tmp[mid]:
            des_tmp[mid].append(cand)
    ess_tmp: dict[str, list[tuple[int, tuple[tuple[float, float], ...], tuple[str, ...]]]] = defaultdict(list)
    for ess in raw.get("essences") or ():
        if not isinstance(ess, Mapping):
            continue
        tier_lv = int(ess.get("tier_level", 1) or 1)
        for sm in ess.get("slot_mods") or ():
            if not isinstance(sm, Mapping) or not sm.get("resolved"):
                continue
            mid = str(sm.get("mod_id") or "").strip()
            if not mid:
                continue
            lines_t = tuple(str(x) for x in (sm.get("lines") or ()))
            rngs = tuple((float(lo), float(hi)) for lo, hi in rp.parse_rare_mod_ranges("\n".join(lines_t)))
            cand = (tier_lv, rngs, lines_t)
            if cand not in ess_tmp[mid]:
                ess_tmp[mid].append(cand)
    desecrated_idx = {k: tuple(sorted(v, key=lambda x: x[0])) for k, v in des_tmp.items()}
    essence_idx = {k: tuple(sorted(v, key=lambda x: x[0])) for k, v in ess_tmp.items()}
    return (desecrated_idx, essence_idx)


def _lookup_special_affix_candidates(
    a: im.ValidatedAffix,
) -> tuple[tuple[int, tuple[tuple[float, float], ...], tuple[str, ...]], ...] | None:
    if getattr(a, "is_desecrated", False):
        hit = _special_mod_entries_index()[0].get(a.mod_name)
        if hit is not None:
            return hit
    if getattr(a, "is_essence", False):
        hit = _special_mod_entries_index()[1].get(a.mod_name)
        if hit is not None:
            return hit
    return None


def _lookup_affix_entry(a: im.ValidatedAffix) -> tuple[bool, int, tuple[tuple[float, float], ...]]:
    sp_cands = _lookup_special_affix_candidates(a)
    if sp_cands is not None:
        vals_t = tuple(a.values)
        for lv, rngs, lines_t in sp_cands:
            if _validate_special_affix_text(a.text, lines_t, rngs, vals_t):
                return (True, lv, rngs)
        return (True, sp_cands[0][0], sp_cands[0][1])
    return _cached_mod_entry(a.table, a.mod_name)


def _rare_affix_integrity_and_ranges(
    item: im.LiteralItem, slot: str
) -> tuple[list[str], tuple[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]], ...]]:
    errs: list[str] = []
    out: list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]] = []
    for a in item.affixes:
        sp_cands = _lookup_special_affix_candidates(a)
        if sp_cands is not None:
            vals_t = tuple(a.values)
            matched = next(
                (
                    (lv, rngs, lines_t)
                    for lv, rngs, lines_t in sp_cands
                    if _validate_special_affix_text(a.text, lines_t, rngs, vals_t)
                ),
                None,
            )
            if matched is None:
                errs.append(
                    f"{slot} ({item.name}): special affix {a.mod_name!r} text/values {a.text!r}/{vals_t} "
                    f"do not match Priority-1 datamine"
                )
                continue
            lv, rngs, _ = matched
            eff_req = max(int(a.level), lv)
            if eff_req > item.ilvl:
                errs.append(
                    f"{slot} ({item.name}): affix {a.mod_name!r} requires ilvl {eff_req} > item ilvl {item.ilvl}"
                )
            if rngs:
                out.append((a.mod_name, rngs, vals_t))
            continue
        found, req_ilvl, rngs = _cached_mod_entry(a.table, a.mod_name)
        if not found:
            errs.append(f"{slot} ({item.name}): unknown/missing mod table or affix {a.table!r}:{a.mod_name!r}")
            continue
        eff_req = max(int(a.level), req_ilvl)
        if eff_req > item.ilvl:
            errs.append(f"{slot} ({item.name}): affix {a.mod_name!r} requires ilvl {eff_req} > item ilvl {item.ilvl}")
        if rngs:
            if len(rngs) != len(a.values):
                errs.append(
                    f"{slot} ({item.name}): affix {a.mod_name!r} value count {len(a.values)} != range count {len(rngs)}"
                )
            out.append((a.mod_name, rngs, tuple(a.values)))
    return errs, tuple(out)


def rare_item_affix_ranges_and_values(
    item: im.LiteralItem,
) -> list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]]:
    out: list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]] = []
    for a in item.affixes:
        found, _, rngs = _lookup_affix_entry(a)
        if found and rngs:
            out.append((a.mod_name, rngs, tuple(a.values)))
    return out


def validate_rare_affix_integrity(item: im.LiteralItem, slot: str) -> list[str]:
    """Fail-closed validation of every rare affix against Priority-1 mod tables and item ilvl."""
    errs, _ = _rare_affix_integrity_and_ranges(item, slot)
    return errs


def has_frenzy_charge_generator(state: BuildState) -> bool:
    """Return True iff the build equips an active Frenzy Charge generator matching simulator mechanics."""
    ub = cat.all_base_items()
    for eq in state.skills:
        if not eq.enabled:
            continue
        if eq.name in ("Sniper's Mark", "Combat Frenzy"):
            return True
        if eq.name in ("Cull The Weak", "Rending Dash", "Engage"):
            ws_set = eq.weapon_sets or frozenset({1})
            act_ids = {id(it) for ws in ws_set for it in _active_items_for_ws(state.items, ws)}
            if eq.name == "Cull The Weak" and any(
                ub[it.base_name].item_class == "Spears"
                for it in state.items.values()
                if id(it) in act_ids and it.base_name in ub
            ):
                return True
            if eq.name == "Rending Dash" and any(
                ub[it.base_name].item_class in ("One Hand Swords", "Two Hand Swords")
                for it in state.items.values()
                if id(it) in act_ids and it.base_name in ub
            ):
                return True
            # Priority-1 `Greentusk.txt`: Engage applies Parried only while in Off-hand.
            if eq.name == "Engage" and any(
                sl in ("Offhand1", "Offhand2", "Offhand3") and it.name == "Greentusk"
                for sl, it in state.items.items()
                if id(it) in act_ids
            ):
                return True
    if any(it.name in ("Valako's Roar", "Oro's Sacrifice") for it in state.items.values()):
        return True
    if NODE_DEFENSIVE_STYLES in {str(n) for n in state.asc_nodes}:
        raw_v = state.asc_choices.get(NODE_DEFENSIVE_STYLES) or state.asc_choices.get(
            f"Defensive Styles ({NODE_DEFENSIVE_STYLES})"
        )
        if _extract_node_id_choice(raw_v) == "25284":
            return True
    return False


_SKILL_VISUAL_MAP: Mapping[str, tuple[str, ...]] = {
    "Herald of Ice": ("herald_ice",),
    "Herald of Ash": ("herald_ash",),
    "Herald of Thunder": ("herald_thunder",),
    "Herald of Blood": ("herald_blood",),
    "Herald of Chayula": ("herald_of_chayula",),
    "Elemental Expression": ("elemental_expression",),
    "Blade of Night": ("grasp_of_darkness",),
    "Void Illusion": ("void_illusion",),
    "Hollow Resonance": ("hollow_resonance",),
    "Hollow Form": ("hollow_form",),
    "Worldcutter": ("repeated_worldcutter",),
    "Sandblast": ("sandblast", "sand_disks"),
    "Blade Vortex": ("blade_vortex",),
    "Whirling Blades": ("whirling_blades",),
    "Eviscerate": ("eviscerate",),
    "Blade Plunge": ("blade_plunge",),
    "Infernal Step": ("infernal_step",),
    "Rain of Steel": ("rain_of_steel",),
    "Seething Metal": ("seething_metal",),
    "Fangs of Agnar": ("fangs_of_agnar",),
    "Tear Through Reality": ("tear_through_reality",),
    "Perfect Draw": ("perfect_draw",),
    "Guillotine": ("guillotine",),
    "Echoing Strikes": ("echoing_strikes",),
    "Shock and Awe": ("shock_and_awe",),
    "Slicing Winds": ("slicing_winds",),
    "Honourbound Blade": ("honourbound_blade",),
    "Ancestral Cry": ("ancestral_cry_volcanic",),
    "Karui Standard": ("karui_standard_slam",),
    "Maraketh Standard": ("maraketh_standard_whirlwind",),
    "Vaal Standard": ("vaal_blood_field",),
    "Kalguuran Standard": ("kalguuran_runemarks",),
}
_TELEPORT_ATTACK_SKILLS: frozenset[str] = frozenset(
    {"Shadow Assault", "Blade of Night", "Eviscerate", "Flicker Strike", "Infernal Step", "Rending Dash"}
)


def _evaluate_fun_and_flashy(
    state: BuildState,
    ws1: ResolvedWeaponSetStats,
    ws2: ResolvedWeaponSetStats,
    boss_rep: TimelineReport,
    clear_rep: TimelineReport,
    exp_rep: TimelineReport,
    def_ws1: sc.DefenseSummary,
    def_ws2: sc.DefenseSummary,
    pob_ehp_est: float,
) -> tuple[float, int, float, tuple[str, ...], dict[str, bool]]:
    """Evaluate honest 7-criterion fun/comfort & flashy effects through ``core.fun_comfort``."""
    en = [eq for eq in state.skills if eq.enabled]
    en_names = {eq.name for eq in en}
    item_names = {it.name for it in state.items.values()}
    vis: set[str] = set()
    auto_tr: set[str] = set()
    other_fun: set[str] = set()

    herald_verified = bool(
        (clear_rep.herald_dps > 0.0 or exp_rep.herald_dps > 0.0)
        or any(
            eq.name in ("Herald of Ice", "Herald of Ash", "Herald of Thunder", "Herald of Blood", "Herald of Chayula")
            and 1 in eq.weapon_sets
            for eq in en
        )
    )
    can_ignite_glory = boss_rep.ignite_uptime > 1e-4 or clear_rep.ignite_uptime > 1e-4
    for eq in en:
        if eq.name == "Ancestral Cry" and not can_ignite_glory:
            continue
        if eq.name in _SKILL_VISUAL_MAP:
            for tok in _SKILL_VISUAL_MAP[eq.name]:
                if tok in fc.ALLOWED_VISUAL_SOURCES:
                    vis.add(tok)
                if tok in fc.ALLOWED_AUTO_TRIGGER_SOURCES:
                    auto_tr.add(tok)
        if eq.name == "Shadow Assault":
            sa_sups = [cat.get_support_effect(sn) for sn in eq.supports]
            sh_lim = math.floor(
                (3 + ws2.shade_limit_bonus + sum(se.extra_limit for se in sa_sups))
                * math.prod(se.limit_mult for se in sa_sups)
            )
            if sh_lim >= 6:
                vis.add("shade_swarm_6plus")
                other_fun.add("shade_swarm_6plus")
            elif sh_lim >= 5:
                vis.add("shade_swarm_5plus")
        if eq.name == "Worldcutter":
            if "Bloodied Blade" in en_names or "Gladiator's Prowess" in en_names:
                vis.add("blood_waves")
                auto_tr.add("blood_waves")
            if "Sand Scour" in en_names or "Gladiator's Prowess" in en_names:
                vis.add("sand_disks")
                auto_tr.add("sand_disks")
        if eq.name == "Eviscerate":
            other_fun.add("eviscerate_flicker")
        if eq.name == "Rending Dash":
            other_fun.add("rending_dash_cull_frenzy")
        if eq.name == "Infernal Step":
            other_fun.add("infernal_step_flicker")
        if eq.name == "Hollow Form":
            other_fun.add("hollow_form_clones")
        eq_sp_f = cat.load_skill_spec(eq.name)
        can_create_shades = bool(
            eq_sp_f.shade_dash_ad_range is not None
            or eq.name
            in ("Shroud", "Shadow Extraction", "Duplicity", "Shadow Assault", "Blade of Night", "Whirling Blades")
        )
        for sn in eq.supports:
            if sn.startswith("Impaling Blade") and eq_sp_f.is_strike:
                vis.add("impaling_blade")
                auto_tr.add("impaling_blade")
            elif sn == "Volatile Shades" and can_create_shades:
                vis.add("volatile_shades")
                auto_tr.add("volatile_shades")
                other_fun.add("volatile_shades")
            elif sn == "Armour Explosion":
                vis.add("armour_explosion")
                auto_tr.add("armour_explosion")
            elif sn.startswith("Behead"):
                other_fun.add("behead_rare_mods")

    if "Headhunter" in item_names:
        other_fun.add("headhunter")
    if "Trampletoe" in item_names:
        vis.add("trampletoe")
        auto_tr.add("trampletoe")
        other_fun.add("trampletoe")
    if "Choir of the Storm" in item_names:
        vis.add("choir_lightning_bolt")
        auto_tr.add("choir_lightning_bolt")
        other_fun.add("choir_of_the_storm")
    if "Valako's Roar" in item_names:
        other_fun.add("valako_roar_frenzy_engine")

    ws1_active_btns = sum(
        1
        for eq in en
        if 1 in eq.weapon_sets
        and not (
            (sp := cat.load_skill_spec(eq.name)).is_persistent
            or sp.is_herald
            or sp.is_triggered
            or eq.role in ("spirit", "herald", "travel")
        )
    )
    ws2_active_btns = sum(
        1
        for eq in en
        if 2 in eq.weapon_sets
        and not (
            (sp := cat.load_skill_spec(eq.name)).is_persistent
            or sp.is_herald
            or sp.is_triggered
            or eq.role in ("spirit", "herald", "travel")
        )
    )
    periodic_btns = sum(
        1
        for eq in en
        if 2 in eq.weapon_sets
        and not (eq.name == "Ancestral Cry" and not can_ignite_glory)
        and ((sp := cat.load_skill_spec(eq.name)).is_warcry or sp.is_mark or sp.is_banner or sp.glory_cost > 0.0)
    )

    clr_prim = _select_primary_skill(state, "clear", 1)
    aoe_inc_ws1 = (ws1.tree_stats.get("inc_aoe", 0.0) + ws1.gear_stats.get("inc_aoe", 0.0)) / 100.0
    if clr_prim is not None:
        clr_sp = cat.load_skill_spec(clr_prim.name)
        clr_sups = [cat.get_support_effect(sn) for sn in clr_prim.supports]
        eff_aoe = max(
            0.35, (1.0 + aoe_inc_ws1 + sum(se.inc_aoe for se in clr_sups)) * math.prod(se.more_aoe for se in clr_sups)
        )
        aoe_cov = eff_aoe if eff_aoe < 1.0 else math.sqrt(eff_aoe)
        proj_cov = 1.0
        if clr_sp.is_projectile:
            _ep = sum(se.extra_projectiles for se in clr_sups)
            _ec = sum(se.extra_chains for se in clr_sups)
            _fk = any(bool((se.mechanic_params or {}).get("projectiles_fork")) for se in clr_sups)
            if _ep > 0:
                proj_cov *= 1.0 + min(0.45, 0.10 * float(_ep))
            if _ec > 0:
                proj_cov *= 1.0 + min(0.35, 0.15 * float(_ec))
            if _fk:
                proj_cov *= 1.20
        clear_cov = min(
            1.55,
            aoe_cov * proj_cov * _smooth_ms_cov(ws1.move_speed_pct) * (1.10 if herald_verified else 0.95),
        )
        clear_rad = (4.2 if (clr_sp.is_area or herald_verified) else 2.2) * aoe_cov
        atk_travel_m = (
            6.0 if (clr_sp.moves_while_using or clr_sp.is_travel or clr_prim.name in _TELEPORT_ATTACK_SKILLS) else 2.5
        )
    else:
        clear_cov, clear_rad, atk_travel_m = 0.0, 0.0, 0.0

    cdr_ws1 = (
        ws1.tree_stats.get("cdr_inc", 0.0) + ws1.gear_stats.get("cdr", 0.0) + ws1.gear_stats.get("cdr_inc", 0.0)
    ) / 100.0
    blink_eq = next((eq for eq in en if eq.name == "Blink"), None)
    has_blink = blink_eq is not None
    blink_sups = [cat.get_support_effect(sn) for sn in blink_eq.supports] if blink_eq else []
    blink_cd = 4.0 / max(
        0.25,
        (1.0 + cdr_ws1 + sum(se.inc_cdr for se in blink_sups)) * _sup_cdr_mult(blink_sups),
    )
    has_tp_atk = any(eq.name in _TELEPORT_ATTACK_SKILLS for eq in en)
    fast_travel_eq = next((eq for eq in en if cat.load_skill_spec(eq.name).is_travel and eq.name != "Blink"), None)
    has_fast_travel = fast_travel_eq is not None
    fast_travel_cd = (
        2.0 if (fast_travel_eq is not None and fast_travel_eq.name in ("Shroud", "Whirling Blades", "Engage")) else 3.8
    )
    fast_travel_dist = 9.0 if has_fast_travel else 0.0

    stg = state.stage
    ehp_ref = float(stg.min_pob_ehp if stg.min_pob_ehp > 0.0 else (stg.target_pob_ehp or 4500.0))
    ehp_ratio = pob_ehp_est / max(1.0, ehp_ref)
    phys_ref = 4000.0 if not stg.is_campaign else max(300.0, 45.0 * stg.char_lv)
    phys_ratio = min(def_ws1.phys_max_hit, def_ws2.phys_max_hit) / phys_ref
    m_min = (boss_rep.mana_report.min_pct_exact / 100.0) if (boss_rep.mana_report and not ws2.blood_magic) else 1.0
    l_min = (boss_rep.self_life_report.min_pct_exact / 100.0) if boss_rep.self_life_report else 1.0
    sustain_norm = min(1.2, max(0.0, min(m_min, l_min) if (boss_rep.mana_ok and boss_rep.self_drain_ok) else 0.0))

    vis_t = tuple(sorted(vis))
    auto_t = tuple(sorted(auto_tr))
    other_t = tuple(sorted(other_fun))
    metrics = fc.FunComfortMetrics(
        boss_dps=max(1.0, boss_rep.dps),
        clear_dps=max(1.0, clear_rep.dps),
        expedition_clear_dps=max(1.0, exp_rep.dps),
        clear_active_buttons=max(1, ws1_active_btns),
        boss_active_buttons=max(1, ws2_active_btns),
        clear_coverage_score=clear_cov,
        herald_active_and_verified=herald_verified,
        flashy_trigger_count=len(vis_t) + len(auto_t),
        flashy_trigger_sources=tuple(sorted(vis | auto_tr)),
        has_blink=has_blink,
        blink_cd_s=blink_cd,
        has_teleport_attack=has_tp_atk,
        net_move_speed_pct=ws1.move_speed_pct,
        ehp_headroom_ratio=ehp_ratio,
        phys_mh_headroom_ratio=phys_ratio,
        sustain_margin_norm=sustain_norm,
        auto_utility_comfort=bool(len(auto_t) >= 1),
        extra_shade_bonus=min(1.0, max(0.0, float(ws2.shade_limit_bonus) / 3.0)),
        clear_effective_radius_m=clear_rad,
        has_screen_clear_chain=bool(
            herald_verified or ("Whirling Blades" in en_names) or ("Blade of Night" in en_names)
        ),
        verified_flashy_visual_sources=vis_t,
        verified_auto_trigger_sources=auto_t,
        verified_other_fun_sources=other_t,
        attack_movement_speed_pct=ws1.move_speed_pct,
        attack_travel_distance_m=atk_travel_m,
        sustained_map_ms_pct=ws1.move_speed_pct,
        has_fast_travel_skill=has_fast_travel,
        travel_skill_cd_s=fast_travel_cd,
        travel_skill_distance_m=fast_travel_dist,
        periodic_buff_buttons=periodic_btns,
    )
    criteria = fc.evaluate_fun_criteria(metrics)
    self_ref = fc.DamageOptimumRef(
        stage=stg.name,
        boss_dps=max(1.0, boss_rep.dps),
        clear_dps=max(1.0, clear_rep.dps),
        expedition_clear_dps=max(1.0, exp_rep.dps),
        boss_metric="boss_dps",
        clear_metric="clear_dps",
    )
    bd = fc.compute_fun_comfort_score(metrics, self_ref)
    met_cnt = sum(1 for ok in criteria.values() if ok)
    flashy_fx = tuple(sorted(set(fc.resolve_visual_sources(metrics)) | set(fc.resolve_auto_trigger_sources(metrics))))
    return float(bd["total"]), met_cnt, float(bd["flashy_triggers"]), flashy_fx, criteria


def evaluate_build_state(
    state: BuildState,
    *,
    extra_tree_stats: Mapping[str, float] | None = None,
    relax_attrs: bool = False,
    _accessed_tree_keys: set[str] | None = None,
) -> SimResult:
    """Evaluate ANY stage of ANY build through ONE unified Priority-1 PoE2 1.0+ engine."""
    ws1 = resolve_character_stats(
        state, weapon_set=1, extra_tree_stats=extra_tree_stats, _accessed_tree_keys=_accessed_tree_keys
    )

    skill_specs: dict[str, cat.SkillSpec] = {}
    sup_effects: dict[str, cat.SupportEffect] = {}
    for eq in state.skills:
        if eq.name not in skill_specs:
            skill_specs[eq.name] = cat.load_skill_spec(eq.name)
        for sn in eq.supports:
            if sn not in sup_effects:
                sup_effects[sn] = cat.get_support_effect(sn)

    def _self_curse_ws(wn: int) -> bool:
        return any(
            eq.enabled and wn in eq.weapon_sets and any(sup_effects[sn].self_curse_on_use for sn in eq.supports)
            for eq in state.skills
        )

    self_curse_ws1 = _self_curse_ws(1)
    self_curse_ws2 = _self_curse_ws(2)
    self_curse_ws3 = _self_curse_ws(3)
    self_curse_map = {1: self_curse_ws1, 2: self_curse_ws2, 3: self_curse_ws3}

    def _ws_same(w: int, nodes: tuple[str, ...]) -> bool:
        return (
            state.ws1_nodes == nodes
            and f"Weapon{w}" not in state.items
            and f"Offhand{w}" not in state.items
            and state.asc_choices.get("ws1_mastery") == state.asc_choices.get(f"ws{w}_mastery")
            and self_curse_ws1 == self_curse_map[w]
            and all(
                (1 in e.weapon_sets) == (w in e.weapon_sets)
                for e in state.skills
                if e.enabled and (skill_specs[e.name].is_persistent or e.role in ("spirit", "herald", "banner"))
            )
        )

    ws2_same = _ws_same(2, state.ws2_nodes)
    ws2 = (
        replace(ws1, weapon_set=2)
        if ws2_same
        else resolve_character_stats(
            state, weapon_set=2, extra_tree_stats=extra_tree_stats, _accessed_tree_keys=_accessed_tree_keys
        )
    )
    has_ws3 = ws1.has_manifold_master or bool(state.ws3_nodes) or "Weapon3" in state.items or "Offhand3" in state.items
    ws3_same = has_ws3 and not state.ws3_nodes and _ws_same(3, ())
    ws3 = (
        (
            replace(ws1, weapon_set=3)
            if ws3_same
            else resolve_character_stats(
                state, weapon_set=3, extra_tree_stats=extra_tree_stats, _accessed_tree_keys=_accessed_tree_keys
            )
        )
        if has_ws3
        else None
    )

    boss_rep, boss_hit = simulate_timeline(state, ws2, "boss", ws3_stats=ws3)
    clear_rep, clear_hit = simulate_timeline(state, ws1, "clear", ws3_stats=ws3)
    exp_rep, _ = simulate_timeline(state, ws1, "expedition", ws3_stats=ws3)

    def _apply_sac_blood_steady_regen(wst: ResolvedWeaponSetStats, hit: HitBreakdown | None) -> ResolvedWeaponSetStats:
        if (
            not wst.has_sacrifice_of_blood
            or hit is None
            or hit.life_cost <= 0.0
            or wst.life_regen_to_es
            or wst.no_life_regen
            or (wst.tree_stats.get("life_spent_per_s", 0.0) + wst.gear_stats.get("life_spent_per_s", 0.0)) > 0.0
        ):
            return wst
        spent_s = hit.life_cost if hit.is_cost_per_second else (hit.life_cost / max(1e-6, hit.attack_time_s))
        bonus_flat = (spent_s * 4.0) / 16.0
        bonus_regen = bonus_flat * wst.life_regen_rate_mult * wst.life_recovery_rate_mult
        return replace(
            wst, life_regen_flat_s=wst.life_regen_flat_s + bonus_flat, life_regen_s=wst.life_regen_s + bonus_regen
        )

    ws1 = _apply_sac_blood_steady_regen(ws1, clear_hit)
    ws2 = _apply_sac_blood_steady_regen(ws2, boss_hit)

    def _def_sig(wst: ResolvedWeaponSetStats, sc_flag: bool) -> tuple[Any, ...]:
        ts, gs = wst.tree_stats, wst.gear_stats
        return (
            wst.max_life,
            wst.max_es,
            wst.max_mana,
            wst.armour,
            wst.evasion_pre_pmfh,
            wst.fire_res_raw,
            wst.cold_res_raw,
            wst.light_res_raw,
            wst.chaos_res_raw,
            wst.max_fire_res,
            wst.max_cold_res,
            wst.max_light_res,
            wst.max_chaos_res,
            wst.protect_me_from_harm,
            wst.chaos_inoculation,
            wst.mind_over_matter,
            wst.chayulas_gift,
            wst.has_xophs_blood,
            wst.non_fire_taken_as_fire_pct,
            _phys_taken_as_fire_pct(wst),
            wst.has_brass_dome,
            wst.has_abyssus,
            wst.abyssus_inc_phys_taken_per_rage,
            wst.max_rage,
            ts.get("armour_to_ele", 0.0),
            gs.get("armour_to_ele", 0.0),
            ts.get("ev_to_deflect", 0.0),
            gs.get("ev_to_deflect", 0.0),
            ts.get("mom_pct", 0.0),
            gs.get("mom_pct", 0.0),
            ts.get("fortified_flask_mom_pct", 0.0),
            gs.get("fortified_flask_mom_pct", 0.0),
            wst.has_mana_flask_equipped,
            wst.blood_magic,
            wst.mana_flask_guard_amt,
            ts.get("phys_taken_as_fire", 0.0),
            gs.get("phys_taken_as_fire", 0.0),
            ts.get("phys_taken_as_light", 0.0),
            gs.get("phys_taken_as_light", 0.0),
            ts.get("phys_taken_as_cold", 0.0),
            gs.get("phys_taken_as_cold", 0.0),
            ts.get("phys_taken_as_chaos", 0.0),
            gs.get("phys_taken_as_chaos", 0.0),
            ts.get("armour_to_fire", 0.0),
            gs.get("armour_to_fire", 0.0),
            ts.get("phys_dr_pct", 0.0),
            gs.get("phys_dr_pct", 0.0),
            ts.get("inc_block", 0.0),
            gs.get("inc_block", 0.0),
            ts.get("block_pct", 0.0),
            gs.get("block_pct", 0.0),
            wst.lucky_block,
            wst.block_dmg_taken_pct,
            ts.get("deflect_prevent_pct", 0.0),
            gs.get("deflect_prevent_pct", 0.0),
            float(getattr(wst.loadout, "shield_block", 0.0) or 0.0),
            _damage_bypasses_es_frac(wst),
            wst.cannot_evade,
            wst.cannot_block,
            tuple(sorted({nm for nm, _ in wst.equipped_prims})),
            wst.surrounded_boss_active,
            wst.lead_the_crusade_mode,
            ts.get("deflect_rating_while_surrounded", 0.0),
            gs.get("deflect_rating_while_surrounded", 0.0),
            ts.get("deflect_rating_inc", 0.0),
            gs.get("deflect_rating_inc", 0.0),
            ts.get("inc_ele_res_pct", 0.0),
            gs.get("inc_ele_res_pct", 0.0),
            wst.has_sacrifice_of_flesh,
            sc_flag,
        )

    def_ws1 = _compute_defense_for_ws(state, ws1, self_cursed=self_curse_ws1)
    def_same_12 = ws2_same or (_def_sig(ws1, self_curse_ws1) == _def_sig(ws2, self_curse_ws2))
    def_ws2 = def_ws1 if def_same_12 else _compute_defense_for_ws(state, ws2, self_cursed=self_curse_ws2)
    sp_ws1 = _compute_spirit_for_ws(state, ws1, skill_specs=skill_specs, sup_effects=sup_effects)
    sp_ws2 = (
        sp_ws1 if ws2_same else _compute_spirit_for_ws(state, ws2, skill_specs=skill_specs, sup_effects=sup_effects)
    )
    sp_ws3 = (
        (sp_ws1 if ws3_same else _compute_spirit_for_ws(state, ws3, skill_specs=skill_specs, sup_effects=sup_effects))
        if ws3
        else None
    )

    violations: list[str] = []
    add_v, spec, stg = violations.append, state.spec, state.stage
    if state.ascendancy_id and state.ascendancy_id not in spec.allowed_ascendancies:
        add_v(f"Ascendancy {state.ascendancy_id!r} not in allowed {spec.allowed_ascendancies}")
    allowed_w, prices, unique_spend = set(spec.allowed_weapon_classes), cat.load_unique_market_prices(), 0.0
    for sl, it in state.items.items():
        if (ic := cat.get_base_def(it.base_name).item_class) in im.WEAPON_CLASSES and ic not in allowed_w:
            add_v(f"{sl} ({it.base_name}, {ic}) disallowed by {spec.build_id}")
        if it.req_lv > stg.char_lv:
            add_v(f"{sl} ({it.name}): req_lv {it.req_lv} > {stg.name} char_lv {stg.char_lv}")
        if it.ilvl > stg.ilvl_cap:
            add_v(f"{sl} ({it.name}): ilvl {it.ilvl} > {stg.name} ilvl_cap {stg.ilvl_cap}")
        if it.rarity == "Rare":
            aff_errs, rv_t = _rare_affix_integrity_and_ranges(it, sl)
            violations.extend(aff_errs)
            aff_t = tuple(a.affix_tier for a in it.affixes)
            special_idxs = tuple(
                i
                for i, a in enumerate(it.affixes)
                if getattr(a, "is_desecrated", False) or getattr(a, "is_essence", False)
            )
            violations.extend(
                _cached_rare_policy_errors(
                    stg.tier,
                    sl,
                    it.name,
                    tuple(it.all_explicit_lines()),
                    aff_t,
                    len(it.affixes),
                    rv_t,
                    special_idxs,
                    stg.stage_num,
                )
            )
            for d_msg in rp.validate_desecrated_affix_policy(stg.tier, it.affixes):
                add_v(f"{sl} ({it.name}): {d_msg}")
            is_corr = bool(getattr(it, "is_corrupted", False) or getattr(it, "corrupted", False))
            is_sanc = bool(getattr(it, "is_sanctified", False))
            corr_imps = getattr(it, "corrupted_implicit_lines", ()) or ()
            for c_msg in rp.validate_corruption_policy(stg.tier, ic, is_corr, is_sanc, corr_imps):
                add_v(f"{sl} ({it.name}): {c_msg}")
        elif it.rarity == "Unique":
            if stg.is_campaign:
                add_v(f"{sl} ({it.name}): traded Unique disallowed in campaign {stg.name}")
            elif it.name in prices:
                unique_spend += prices[it.name]
            elif stg.budget_cap_div is not None:
                add_v(f"{sl} ({it.name}): unpriced Unique cannot pass {stg.name} budget gate")
    if stg.budget_cap_div is not None and unique_spend > stg.budget_cap_div + 1e-6:
        add_v(f"Unique spend {unique_spend:.2f} Div > {stg.name} cap {stg.budget_cap_div:.2f} Div")
    # Hard equipment slot-restriction legality checks from equipped items' unique_lines.
    for _it_r in state.items.values():
        if _it_r is None:
            continue
        for _ul_raw in _it_r.unique_lines or ():
            _ul = str(_ul_raw).replace("\u2019", "'").strip().lower()
            if "can't use body armour" in _ul and "BodyArmour1" in state.items:
                add_v("illegal slot pairing: Can't use Body Armour while BodyArmour1 is equipped")
            if "can't use other rings" in _ul and "Ring1" in state.items and "Ring2" in state.items:
                add_v("illegal slot pairing: Can't use other Rings while both Ring1 and Ring2 are equipped")
            if ("can't use helmets" in _ul or "can't use helmet" in _ul) and "Helm1" in state.items:
                add_v("illegal slot pairing: Can't use Helmets while Helm1 is equipped")
            if "can't use gloves" in _ul and "Gloves1" in state.items:
                add_v("illegal slot pairing: Can't use Gloves while Gloves1 is equipped")
            if "can't use boots" in _ul and "Boots1" in state.items:
                add_v("illegal slot pairing: Can't use Boots while Boots1 is equipped")
            if "can't use offhand" in _ul or "can't use off-hand" in _ul:
                for _oh_s in ("Offhand1", "Offhand2", "Offhand3"):
                    if _oh_s in state.items:
                        add_v(f"illegal slot pairing: Can't use Offhand while {_oh_s} is equipped")
    ws_s = {1: ws1, 2: ws2, 3: ws3}
    for wn in (1, 2, 3):
        w_it = state.items.get(f"Weapon{wn}")
        o_it = state.items.get(f"Offhand{wn}")
        if o_it is not None:
            o_ic = cat.get_base_def(o_it.base_name).item_class
            if o_ic in _TWO_HAND_WEAPON_CLASSES:
                add_v(f"WS{wn}: Two-handed weapon {o_it.base_name!r} ({o_ic}) cannot be equipped in Offhand{wn}")
            if w_it is not None:
                w_ic = cat.get_base_def(w_it.base_name).item_class
                if w_ic in _TWO_HAND_WEAPON_CLASSES and not (w_ic == "Bows" and o_ic == "Quivers"):
                    add_v(
                        f"WS{wn}: Two-handed weapon {w_it.base_name!r} ({w_ic}) cannot be paired with "
                        f"Offhand{wn} {o_it.base_name!r} ({o_ic})"
                    )
    for wn, wst in ws_s.items():
        if wst and wst.loadout.is_dual_wield:
            if not spec.dual_wield_allowed:
                add_v(f"WS{wn}: dual wielding disallowed by {spec.build_id}")
            if any(wc in _TWO_HAND_WEAPON_CLASSES for wc in wst.weapon_classes) and not wst.giants_blood:
                add_v(f"WS{wn}: dual-wielding two-handed weapons requires Giant's Blood ({KS_GIANTS_BLOOD})")
        if wst and wst.life_reserved_pct > 0.0:
            if wst.chaos_inoculation:
                add_v(f"WS{wn}: Atziri's Communion cannot reserve Life with Chaos Inoculation")
            elif wst.life_reserved_pct >= 99.0:
                add_v(f"WS{wn}: Life reserved {wst.life_reserved_pct:.1f}% >= 99%")
        if wst and wst.chaos_inoculation and wst.mana_flask_removes_life_pct > 0.0:
            add_v(
                f"WS{wn}: Mana Flask removes {wst.mana_flask_removes_life_pct:.0f}% of Mana Recovered from Life, "
                "fatal with Chaos Inoculation"
            )
    _validate_tree_ascendancy_and_disconnected(state, violations)

    all_n = (
        set(state.shared_nodes)
        | set(state.ws1_nodes)
        | set(state.ws2_nodes)
        | set(state.ws3_nodes)
        | set(state.disconnected_nodes)
    )
    if banned := scoring.find_banned_playfeel_keystones(all_n):
        add_v(f"Banned play-feel keystones allocated: {banned}")

    has_unset = 1 if any(it.base_name == "Unset Ring" for it in state.items.values()) else 0
    max_slots = gm.BASE_SKILL_GEM_SLOTS + max(int(ws1.gear_stats.get("extra_skill_slots", 0.0)), has_unset)
    ws_map, allowed_ascs = ws_s, set(spec.allowed_ascendancies)
    if _select_primary_skill(state, "boss", 2) is None and _select_primary_skill(state, "clear", 1) is None:
        add_v("No usable active primary Attack/Spell skill equipped")
    clr_eq = _select_primary_skill(state, "clear", 1)
    allowed_clr = tuple(getattr(stg, "allowed_clear_skills", ()) or ())
    banned_clr = tuple(getattr(stg, "banned_clear_skills", ()) or ())
    if allowed_clr and (clr_eq is None or clr_eq.name not in allowed_clr):
        add_v(f"Clear skill {clr_eq.name if clr_eq else None!r} not in allowed_clear_skills {allowed_clr}")
    if banned_clr and clr_eq is not None and clr_eq.name in banned_clr:
        add_v(f"Clear skill {clr_eq.name!r} is banned for clear in {stg.name}")
    if banned_clr:
        for eq_bc in state.skills:
            if not eq_bc.enabled or eq_bc.name not in banned_clr:
                continue
            if eq_bc.role != "boss" or set(eq_bc.weapon_sets) != {2}:
                add_v(
                    f"Banned clear skill {eq_bc.name!r} in {stg.name} must be dedicated WS2 role='boss' only "
                    f"(got role={eq_bc.role!r}, weapon_sets={sorted(eq_bc.weapon_sets)})"
                )
    boss_eq = _select_primary_skill(state, "boss", 2)
    allowed_boss = tuple(getattr(stg, "allowed_boss_skills", ()) or ())
    banned_boss = tuple(getattr(stg, "banned_boss_skills", ()) or ())
    if allowed_boss and (boss_eq is None or boss_eq.name not in allowed_boss):
        add_v(f"Boss skill {boss_eq.name if boss_eq else None!r} not in allowed_boss_skills {allowed_boss}")
    if banned_boss and boss_eq is not None and boss_eq.name in banned_boss:
        add_v(f"Boss skill {boss_eq.name!r} is banned for boss in {stg.name}")

    bar_sig = []
    seen_lineage_names: dict[str, str] = {}
    seen_lineage_families: dict[str, str] = {}
    for eq in state.skills:
        sp = skill_specs[eq.name]
        lv_c = max(sp.min_level, min(21, eq.gem_lv))
        bar_sig.append((eq.name, eq.supports, lv_c, eq.quality, eq.enabled, eq.is_ascendancy_granted, eq.weapon_sets))
        if not eq.enabled:
            continue
        if eq.name == "Infernal Step":
            if stg.char_lv < 54:
                add_v(f"Infernal Step (Oro's Sacrifice) requires char_lv >= 54 (current {stg.char_lv})")
            if eq.gem_lv != 13:
                add_v(f"Infernal Step (Oro's Sacrifice) is granted at level 13 (got {eq.gem_lv})")
            for wid in eq.weapon_sets:
                w_it = state.items.get(f"Weapon{wid}")
                if w_it is None and wid == 2:
                    w_it = state.items.get("Weapon1")
                if w_it is None or w_it.name != "Oro's Sacrifice":
                    add_v("Infernal Step requires Oro's Sacrifice equipped on its active Weapon Set")
                    break
        elif eq.gem_lv < sp.min_level or eq.gem_lv > 21:
            add_v(f"{eq.name}: invalid gem level {eq.gem_lv} (valid {sp.min_level}..21)")
        elif (rlv := sp.row_at(eq.gem_lv).req_lv) > stg.char_lv:
            add_v(f"{eq.name} Lv{eq.gem_lv} requires Lv{rlv} > char_lv {stg.char_lv}")
        if sp.ascendancy_owner and (
            sp.ascendancy_owner not in allowed_ascs or state.ascendancy_id != sp.ascendancy_owner
        ):
            add_v(
                f"{eq.name} granted by {sp.ascendancy_owner!r}, invalid for {spec.build_id} ({state.ascendancy_id!r})"
            )
        if sp.requires_frenzy_charges > 0 and not has_frenzy_charge_generator(state):
            add_v(
                f"{eq.name} requires {sp.requires_frenzy_charges} Frenzy Charge(s) to use, "
                "but no Frenzy Charge generator is equipped"
            )
        for wid in eq.weapon_sets:
            if (wst := ws_map.get(wid)) is None:
                continue
            if sp.weapon_classes_required:
                if not wst.weapon_classes:
                    add_v(f"{eq.name} on WS{wid} requires {sp.weapon_classes_required}, but no weapon is equipped")
                elif not cat.weapon_reqs_compatible(sp.weapon_classes_required, wst.weapon_classes):
                    add_v(f"{eq.name} on WS{wid} requires {sp.weapon_classes_required}, equipped {wst.weapon_classes}")
            if sp.special_flags.get("requires_dual_wield") and not wst.loadout.is_dual_wield:
                off_it = state.items.get(f"Offhand{wid}")
                off_ic = cat.get_base_def(off_it.base_name).item_class if off_it else ""
                if not (sp.special_flags.get("allows_parrying_shield") and off_ic in im.SHIELD_CLASSES):
                    add_v(f"{eq.name} on WS{wid} requires Dual Wielding")
            if wst.has_cannot_use_proj_attacks and sp.is_attack and sp.is_projectile:
                add_v(f"{eq.name} on WS{wid}: Tyranny's Grip forbids Projectile Attack skills")
            if wst.has_no_warcries and sp.is_warcry:
                add_v(f"{eq.name} on WS{wid}: The Empty Roar forbids Warcry skills")
        combo_builder_checked = False
        combo_has_builder = False
        for sn in eq.supports:
            se = sup_effects[sn]
            if se.is_lineage and not stg.allow_lineage:
                add_v(f"{eq.name}: Lineage support {sn!r} disallowed in {stg.name}")
            elif se.is_lineage and _tier_rank(stg.tier) < _tier_rank(se.min_tier):
                add_v(
                    f"{eq.name}: Lineage support {sn!r} requires tier {se.min_tier!r} "
                    f"(stage {stg.name} is tier {stg.tier!r})"
                )
            if se.is_lineage and se.limit_global:
                if se.name in seen_lineage_names and seen_lineage_names[se.name] != eq.name:
                    add_v(
                        f"{eq.name}: duplicate global Limit-1 Lineage support {se.name!r} (already on {seen_lineage_names[se.name]})"
                    )
                seen_lineage_names[se.name] = eq.name
                for gf in se.gem_family:
                    if gf in seen_lineage_families and seen_lineage_families[gf] != se.name:
                        add_v(
                            f"{eq.name}: Lineage gemFamily {gf!r} conflict between {se.name!r} and {seen_lineage_families[gf]!r}"
                        )
                    seen_lineage_families[gf] = se.name
            if se.tier is not None and se.tier > stg.max_support_tier:
                add_v(f"{eq.name}: support {sn!r} tier {se.tier} > {stg.name} cap {stg.max_support_tier}")
            if se.requires_limit_skill and not sp.has_limit:
                add_v(f"{eq.name}: {sn!r} only supports skills with a Limit")
            if se.combo_cost > 0:
                if not combo_builder_checked:
                    combo_builder_checked = True
                    combo_has_builder = any(
                        other is not eq
                        and other.enabled
                        and bool(other.weapon_sets & eq.weapon_sets)
                        and skill_specs[other.name].is_melee
                        and _is_usable_primary_attack(other)
                        and not any(sup_effects[osn].combo_cost > 0 for osn in other.supports)
                        for other in state.skills
                    )
                if not combo_has_builder:
                    add_v(f"{eq.name}: {sn!r} requires a melee combo builder skill on the same Weapon Set")

    bar_errors, slots_used, ws_gem_reqs = _cached_skill_bar_legality(
        tuple(bar_sig), stg.char_lv, max(0, stg.max_links - 1), max_slots
    )
    if slots_used > max_slots:
        add_v(f"Skill gem slots {slots_used} > cap {max_slots}")
    spirit_over = 0.0
    for lbl, sp_l in (("WS1", sp_ws1), ("WS2", sp_ws2), ("WS3", sp_ws3)):
        if sp_l and not sp_l.is_legal:
            spirit_over += max(0.0, float(sp_l.total_reserved) - float(sp_l.total_capacity))
            add_v(f"{lbl} Spirit over-reserved: {sp_l.total_reserved:.0f} > {sp_l.total_capacity:.0f}")
    violations.extend(bar_errors)

    # Hard illegal pairing violations for slot-disabling uniques (`Thief's Torment`, `The Bringer of Rain`).
    for wn_d, wst_d in ((1, ws1), (2, ws2), (3, ws3)):
        if wst_d is None:
            continue
        for dis_sl in wst_d.disabled_slots:
            add_v(f"WS{wn_d}: illegal item in disabled slot {dis_sl} (disabled by equipped unique)")

    zero_margin = 0
    attr_deficit = 0.0
    if not relax_attrs:
        for wn, wst in ((1, ws1), (2, ws2), (3, ws3)):
            if wst is None:
                continue
            gems_waived = wst.gear_stats.get("vertex_gems_no_attr_req", 0.0) > 0.0
            equip_waived = wst.gear_stats.get("vertex_equipment_no_attr_req", 0.0) > 0.0
            gs_r, gd_r, gi_r = (0, 0, 0) if gems_waived else ws_gem_reqs[wn]
            eq_s, eq_d, eq_i = (
                (0, 0, 0) if equip_waived else (wst.loadout.req_str, wst.loadout.req_dex, wst.loadout.req_int)
            )
            rs, rd, ri = max(gs_r, eq_s), max(gd_r, eq_d), max(gi_r, eq_i)
            if wst.strength < rs or wst.dexterity < rd or wst.intelligence < ri:
                attr_deficit += float(
                    max(0, rs - wst.strength) + max(0, rd - wst.dexterity) + max(0, ri - wst.intelligence)
                )
                add_v(f"WS{wn} attributes ({wst.strength}/{wst.dexterity}/{wst.intelligence}) < req ({rs}/{rd}/{ri})")
            elif wn in (1, 2):
                zero_margin += (
                    (rs > 0 and wst.strength == rs)
                    + (rd > 0 and wst.dexterity == rd)
                    + (ri > 0 and wst.intelligence == ri)
                )

    for lbl, rep in (("Boss", boss_rep), ("Clear", clear_rep), ("Expedition", exp_rep)):
        if not rep.mana_ok:
            add_v(f"{lbl} mana unsustainable")
        if not rep.life_ok:
            add_v(f"{lbl} life unsustainable")
        if not rep.self_drain_ok:
            add_v(f"{lbl} self-life drain unsustainable (min={rep.min_self_life_pct:.1f}%)")
    if (
        any(it.name == "Soul Tether" for it in state.items.values())
        and ws1.life_leech_pct <= 0.0
        and ws2.life_leech_pct <= 0.0
    ):
        add_v("Soul Tether equipped with 0% Life Leech")
    if any(e.enabled and e.name == "Jagged Edge" for e in state.skills):
        has_imp = has_valid_impale_source(state, ws2, state.skills) or has_valid_impale_source(state, ws1, state.skills)
        if not has_imp:
            add_v("Jagged Edge equipped without any Impale source")
    if (
        stg.tier in ("late", "chase")
        and not ws2.chaos_inoculation
        and max(ws2.life_regen_s, ws2.life_leech_pct, ws2.ghost_dance_es_regen_s) <= 0.0
    ):
        add_v(f"{stg.name} requires continuous boss Life/ES recovery")
    elif stg.tier in ("late", "chase") and ws2.chaos_inoculation and ws2.max_es <= 0.0:
        add_v(f"{stg.name} Chaos Inoculation requires non-zero Energy Shield")
    if any(
        wst.chaos_inoculation and _damage_bypasses_es_frac(wst) > 0.0
        for wst in ((ws1, ws2) if ws3 is None else (ws1, ws2, ws3))
    ):
        add_v("Chaos Inoculation combined with damage bypassing Energy Shield (fatal 1-Life bypass)")
    if (ws1.chaos_inoculation and clear_hit is not None and clear_hit.life_cost > 1.0) or (
        ws2.chaos_inoculation and boss_hit is not None and boss_hit.life_cost > 1.0
    ):
        add_v("Chaos Inoculation combined with skill life cost > 1 (fatal 1-Life cost)")

    pob_ehp_1 = _estimate_pob2_total_ehp(
        def_ws1, ws1, is_campaign=stg.is_campaign, state=state, self_cursed=self_curse_ws1
    )
    pob_ehp_2 = (
        pob_ehp_1
        if def_same_12
        else _estimate_pob2_total_ehp(
            def_ws2, ws2, is_campaign=stg.is_campaign, state=state, self_cursed=self_curse_ws2
        )
    )
    pob_ehp_est = min(pob_ehp_1, pob_ehp_2)
    equip_iir = min(ws1.item_rarity_pct, ws2.item_rarity_pct)
    if ws3 is not None and any(
        eq.enabled and 3 in eq.weapon_sets and not skill_specs[eq.name].is_persistent for eq in state.skills
    ):
        equip_iir = min(equip_iir, ws3.item_rarity_pct)
    iir_shortfall = 0.0
    if stg.min_item_rarity > 0.0 and equip_iir + 1e-6 < stg.min_item_rarity:
        add_v(f"Equipment Item Rarity {equip_iir:.0f}% < {stg.name} floor {stg.min_item_rarity:.0f}%")
        iir_shortfall = (stg.min_item_rarity - equip_iir) / max(1.0, stg.min_item_rarity)
    res_deficit = 0.0
    if stg.require_ele_res_cap:
        for lbl, ds in (("WS1", def_ws1), ("WS2", def_ws2)):
            for rnm, rv in (
                ("Fire", ds.net_fire_res_pct),
                ("Cold", ds.net_cold_res_pct),
                ("Light", ds.net_light_res_pct),
            ):
                if rv < 75.0 - 1e-6:
                    res_deficit += max(0.0, 75.0 - float(rv))
                    add_v(f"{lbl} {rnm} Res {rv:.1f}% < 75%")
    ehp_shortfall = 0.0
    if stg.min_pob_ehp > 0.0:
        if stg.tier == "chase":
            if pob_ehp_est <= stg.min_pob_ehp:
                ehp_shortfall = max(0.0, float(stg.min_pob_ehp) - float(pob_ehp_est))
                add_v(f"Estimated PoB EHP {pob_ehp_est:.0f} <= {stg.name} floor {stg.min_pob_ehp:.0f}")
        elif pob_ehp_est < stg.min_pob_ehp:
            ehp_shortfall = max(0.0, float(stg.min_pob_ehp) - float(pob_ehp_est))
            add_v(f"Estimated PoB EHP {pob_ehp_est:.0f} < {stg.name} floor {stg.min_pob_ehp:.0f}")
    ms_shortfall = 0.0
    if "Boots1" in state.items:
        if stg.tier in ("late", "chase") and ws1.move_speed_pct < 20.0 - 1e-6:
            add_v(f"WS1 movement speed {ws1.move_speed_pct:+.1f}% < +20% floor for {stg.name}")
            ms_shortfall = max(0.0, 20.0 - float(ws1.move_speed_pct)) / 20.0
        elif (stg.act_num is None or stg.act_num >= 3) and ws1.move_speed_pct < 10.0 - 1e-6:
            add_v(f"WS1 movement speed {ws1.move_speed_pct:+.1f}% < +10% floor for {stg.name}")
            ms_shortfall = max(0.0, 10.0 - float(ws1.move_speed_pct)) / 10.0

    ms_comfort_pen = 0.0
    if "Boots1" in state.items and stg.tier in ("late", "chase") and ws1.move_speed_pct < 30.0:
        ms_comfort_pen = 0.08 * math.log1p(max(0.0, 30.0 - float(ws1.move_speed_pct)) / 10.0)

    fun_score, fun_criteria_met, flashy_score, flashy_effects, fun_criteria = _evaluate_fun_and_flashy(
        state, ws1, ws2, boss_rep, clear_rep, exp_rep, def_ws1, def_ws2, pob_ehp_est
    )

    mana_mag_pen = 0.0
    if not (ws1.blood_magic and ws2.blood_magic):
        for _rep in (boss_rep, clear_rep, exp_rep):
            _mr = _rep.mana_report
            if _mr is None:
                continue
            if (not _rep.mana_ok) or _mr.total_drain_deficit > 0.0:
                mana_mag_pen += 0.35 * math.log1p(
                    max(0.0, float(_mr.total_drain_deficit)) / max(50.0, float(_mr.pool_max))
                )
            elif (not _rep.mana_waived_while_surrounded) and _mr.min_pct_exact < 15.0:
                mana_mag_pen += 0.03 * ((15.0 - float(_mr.min_pct_exact)) / 15.0) ** 2

    mag_pen = (
        0.12 * math.log1p(attr_deficit)
        + 0.12 * math.log1p(res_deficit)
        + 0.50 * math.log1p(ehp_shortfall / max(1000.0, 0.25 * float(stg.min_pob_ehp or 4000.0)))
        + 0.12 * math.log1p(spirit_over)
        + mana_mag_pen
    )
    pen = (
        2.0 * len(violations)
        + mag_pen
        + 0.15 * zero_margin
        + 1.5 * iir_shortfall
        + 0.50 * ms_shortfall
        + ms_comfort_pen
    )
    if stg.is_campaign:
        nudge = (0.03 * math.log(max(200.0, pob_ehp_est))) if (stg.act_num or 1) >= 2 else 0.0
        obj = 0.50 * math.log(max(1.0, boss_rep.dps)) + 0.50 * math.log(max(1.0, clear_rep.dps)) + nudge - pen
    else:
        ref = stg.min_pob_ehp if stg.min_pob_ehp > 0.0 else (4500.0 if stg.tier == "early" else 7500.0)
        hr: tuple[float, ...] = (pob_ehp_est / ref,) if stg.min_pob_ehp > 0.0 else (min(1.5, pob_ehp_est / ref),)
        tgt_ref = max(500.0, float(stg.target_pob_ehp or ref))
        eff_ehp = max(500.0, pob_ehp_est)
        if eff_ehp <= tgt_ref:
            ehp_term = 0.16 * math.tanh(math.log(eff_ehp / tgt_ref))
        elif eff_ehp <= 1.25 * tgt_ref:
            ehp_term = 0.025 * math.tanh(math.log(eff_ehp / tgt_ref))
        else:
            ehp_term = 0.025 * math.tanh(math.log(1.25)) + 0.008 * math.tanh(math.log(eff_ehp / (1.25 * tgt_ref)))
        neg_res_pen = 0.0
        if stg.min_pob_ehp == 0.0:
            min_ele_res = min(
                def_ws1.net_fire_res_pct,
                def_ws1.net_cold_res_pct,
                def_ws1.net_light_res_pct,
                def_ws2.net_fire_res_pct,
                def_ws2.net_cold_res_pct,
                def_ws2.net_light_res_pct,
            )
            if min_ele_res < 0.0:
                neg_res_pen = 0.008 * abs(min_ele_res)
        chaos_res_pen = 0.0
        if stg.tier in ("late", "chase") and not (ws1.chaos_inoculation and ws2.chaos_inoculation):
            ch_tgt = 50.0 if stg.tier == "late" else 60.0
            min_ch = min(def_ws1.net_chaos_res_pct, def_ws2.net_chaos_res_pct)
            if min_ch < ch_tgt:
                chaos_res_pen = 0.003 * (ch_tgt - min_ch)
        if stg.min_fun_criteria > 0:
            capped_fc = min(fun_criteria_met, stg.min_fun_criteria)
            playfeel = (
                0.04 * float(capped_fc)
                + 0.0005 * min(100.0, fun_score)
                - 0.12 * max(0, stg.min_fun_criteria - fun_criteria_met)
            )
        else:
            playfeel = 0.015 * float(fun_criteria_met) + 0.0005 * min(100.0, fun_score)
        obj = (
            scoring.compute_unified_endgame_objective(
                boss_rep.dps, clear_rep.dps, exp_rep.dps, def_headroom_ratios=hr, floor_penalty=pen
            )
            + ehp_term
            + playfeel
            - neg_res_pen
            - chaos_res_pen
        )

    all_warnings = tuple(dict.fromkeys((*ws1.warnings, *ws2.warnings, *(ws3.warnings if ws3 is not None else ()))))
    sr1 = (len(violations) == 0, violations, ws1, ws2, ws3, boss_rep, clear_rep, exp_rep, def_ws1, def_ws2)
    sr2 = (ws1.wind_dancer_ev_mult, ws1.ghost_dance_es_regen_s, sp_ws1, sp_ws2, sp_ws3, slots_used, max_slots)
    return SimResult(
        *sr1,
        *sr2,
        pob_ehp_est,
        obj,
        boss_hit,
        clear_hit,
        fun_score=fun_score,
        fun_criteria_met=fun_criteria_met,
        flashy_score=flashy_score,
        flashy_effects=flashy_effects,
        fun_criteria=fun_criteria,
        equip_item_rarity_pct=equip_iir,
        warnings=all_warnings,
    )


# ===========================================================================
# 7. Incremental Passive-Swap Delta Evaluator
# ===========================================================================

_SIM_SPECIAL_NODE_IDS: frozenset[str] = frozenset(
    {
        NODE_RAW_POWER,
        NODE_FRANTIC_FIGHTER,
        NODE_MASTERY_CONVICTION,
        NODE_MASTERY_MALICE,
        NODE_MASTERY_PINPOINT,
        NODE_KARUI_ARTEFACTS,
        NODE_SUNDER_MY_ENEMIES,
        NODE_LEAD_THE_CRUSADE,
        NODE_DEFENSIVE_STYLES,
        NODE_LEAD_ME_THROUGH_GRACE,
        NODE_PROTECT_ME_FROM_HARM,
        NODE_MANIFOLD_MASTER,
        NODE_THREADS_OF_CHAOS,
        NODE_CHAYULAS_GIFT,
        NODE_LUCID_DREAMING,
        NODE_ARCHON_OF_CHAYULA,
        NODE_RUNIC_MERIDIANS,
        NODE_WHISPERS_OF_DOOM,
        KS_CHAOS_INOCULATION,
        KS_BLOOD_MAGIC,
        KS_MIND_OVER_MATTER,
        KS_ELDRITCH_BATTERY,
        KS_RESOLUTE_TECHNIQUE,
        KS_AVATAR_OF_FIRE,
        KS_IRON_REFLEXES,
        KS_GIANTS_BLOOD,
    }
)


@functools.lru_cache(maxsize=1)
def _static_sensitive_tree_nodes() -> frozenset[str]:
    """Return tree node IDs whose allocation can change keystones, sockets, ascendancy, or unlocks."""
    sensitive: set[str] = set(_SIM_SPECIAL_NODE_IDS)
    raw_nodes = tg.load_raw_tree()["nodes"]
    for nid, nd in raw_nodes.items():
        if (
            nd.get("isKeystone")
            or nd.get("isJewelSocket")
            or nd.get("isMultipleChoiceOption")
            or nd.get("isAscendancyStart")
            or nd.get("ascendancyId")
            or nd.get("ascendancyName")
            or nd.get("unlockConstraint")
        ):
            sensitive.add(str(nid))
    return frozenset(sensitive)


def _compute_sensitive_nodes_for_state(state: BuildState, base_union: frozenset[str]) -> frozenset[str]:
    sensitive = set(_static_sensitive_tree_nodes())
    if state.anoint_node:
        sensitive.add(str(state.anoint_node))
    if not state.jewels:
        return frozenset(sensitive)
    geom = je.get_default_geometry()
    unlocked = base_union | {str(n) for n in state.asc_nodes}
    for sock_id, jw in state.jewels.items():
        sensitive.add(str(sock_id))
        jw_sock = str(getattr(jw, "socket_nid", "") or "")
        if jw_sock:
            sensitive.add(jw_sock)
        if isinstance(jw, je.FromNothingJewel):
            try:
                ks_nid = str(geom.resolve_keystone_nid(jw.keystone_name))
                sensitive.add(ks_nid)
                sensitive.update(
                    geom.nodes_in_circle(
                        ks_nid,
                        "small",
                        include_small=True,
                        include_attribute=True,
                        include_notable=True,
                        include_keystone=True,
                        include_jewel_socket=True,
                        ascendancy_id=state.ascendancy_id,
                        unlocked_nodes=unlocked,
                    )
                )
            except (KeyError, ValueError):
                pass
        elif isinstance(jw, je.ControlledMetamorphosisJewel):
            try:
                sensitive.update(
                    geom.nodes_in_ring(
                        jw.socket_nid,
                        jw.ring_name,
                        include_small=True,
                        include_attribute=True,
                        include_notable=True,
                        include_keystone=True,
                        include_jewel_socket=True,
                        ascendancy_id=state.ascendancy_id,
                        unlocked_nodes=unlocked,
                    )
                )
            except (KeyError, ValueError):
                pass
        elif isinstance(jw, je.AgainstTheDarknessJewel):
            try:
                sensitive.update(
                    geom.nodes_in_circle(
                        jw.socket_nid,
                        "small",
                        include_small=True,
                        include_attribute=False,
                        include_notable=True,
                        include_keystone=False,
                        include_jewel_socket=False,
                        ascendancy_id=state.ascendancy_id,
                        unlocked_nodes=unlocked,
                    )
                )
            except (KeyError, ValueError):
                pass
        elif isinstance(jw, je.TimeLostJewel):
            try:
                sensitive.update(
                    geom.nodes_in_circle(
                        jw.socket_nid,
                        jw.radius_tier,
                        include_small=True,
                        include_attribute=False,
                        include_notable=True,
                        include_keystone=False,
                        include_jewel_socket=False,
                        ascendancy_id=state.ascendancy_id,
                        unlocked_nodes=unlocked,
                    )
                )
            except (KeyError, ValueError):
                pass
        elif isinstance(jw, je.MegalomaniacJewel):
            for nm in jw.notables:
                try:
                    sensitive.add(str(geom.resolve_anointable_notable_nid(nm)))
                except (KeyError, ValueError):
                    pass
        elif isinstance(jw, je.FleshCrucibleJewel):
            try:
                sensitive.add(str(geom.resolve_keystone_nid(jw.keystone_name)))
            except (KeyError, ValueError):
                pass
    return frozenset(sensitive)


def _is_ws_connected(adj: Mapping[str, Any], root_s: str, ws_set: frozenset[str]) -> bool:
    if not ws_set:
        return True
    vis: set[str] = {root_s}
    q: deque[str] = deque([root_s])
    while q:
        for nb in adj.get(q.popleft(), ()):
            if nb in ws_set and nb not in vis:
                vis.add(nb)
                q.append(nb)
    return len(ws_set - vis) == 0


@dataclass(frozen=True)
class EvalBaseContext:
    """Immutable base-state context for fast incremental passive-swap evaluation."""

    base_state: BuildState
    base_result: SimResult
    accessed_tree_keys: frozenset[str]
    profile: tp.BuildArchetypeProfile
    node_table: dict[str, tuple[bool, tuple[tuple[str, float], ...]]]
    graph: tg.TreeGraph
    base_shared: frozenset[str]
    ws1_nodes: frozenset[str]
    ws2_nodes: frozenset[str]
    ws3_nodes: frozenset[str]
    non_shared_nodes: frozenset[str]
    sensitive_nodes: frozenset[str]
    travel_map: Mapping[str, str]
    extra_tree_stats: Mapping[str, float] | None = None
    relax_attrs: bool = False
    eff_passive_budget: int = 0
    base_total_passives: int = 0
    base_ws_connected_ok: bool = True
    base_tree_stats_ws1: Mapping[str, float] = field(default_factory=dict)


def prepare_passive_eval_context(
    state: BuildState,
    *,
    extra_tree_stats: Mapping[str, float] | None = None,
    relax_attrs: bool = False,
) -> EvalBaseContext:
    """Capture base tree stats, accessed dependency keys, and legality guards for ``state``."""
    accessed: set[str] = set()
    snap_travel = {str(k): str(v).lower() for k, v in state.travel_map.items()}
    snap_extra = dict(extra_tree_stats) if extra_tree_stats is not None else None
    snap_shared = tuple(str(n) for n in state.shared_nodes)
    snap_state = replace(state, shared_nodes=snap_shared, travel_map=snap_travel)

    base_result = evaluate_build_state(
        snap_state,
        extra_tree_stats=snap_extra,
        relax_attrs=relax_attrs,
        _accessed_tree_keys=accessed,
    )
    # Snapshot plain dicts so downstream reads of base_result never mutate `accessed`.
    base_ts_ws1 = dict(base_result.ws1_stats.tree_stats)
    base_result.ws1_stats.tree_stats = base_ts_ws1
    base_result.ws2_stats.tree_stats = dict(base_result.ws2_stats.tree_stats)
    if base_result.ws3_stats is not None:
        base_result.ws3_stats.tree_stats = dict(base_result.ws3_stats.tree_stats)

    cls_n, asc_id, root_s = snap_state.spec.class_name, snap_state.ascendancy_id, str(snap_state.spec.tree_root)
    profile = _build_archetype_profile(snap_state.spec, snap_state.skills)
    node_table = _cached_profile_node_table(profile, cls_n, root_s)
    graph = _cached_tree_graph(cls_n, asc_id, root_s)

    base_shared = frozenset(snap_shared)
    ws1_fs = frozenset(str(n) for n in snap_state.ws1_nodes)
    ws2_fs = frozenset(str(n) for n in snap_state.ws2_nodes)
    ws3_fs = frozenset(str(n) for n in snap_state.ws3_nodes)
    disc_fs = frozenset(str(n) for n in snap_state.disconnected_nodes)
    asc_fs = frozenset(str(n) for n in snap_state.asc_nodes)
    base_union = base_shared | ws1_fs | ws2_fs | ws3_fs
    non_shared = ws1_fs | ws2_fs | ws3_fs | disc_fs | asc_fs
    sensitive = _compute_sensitive_nodes_for_state(snap_state, base_union)

    ws_ok = True
    for ws_set in (base_shared | ws1_fs, base_shared | ws2_fs):
        if ws_set and _cached_disconnected_count(cls_n, asc_id, root_s, ws_set) != 0:
            ws_ok = False
            break
    if ws_ok and ws3_fs and _cached_disconnected_count(cls_n, asc_id, root_s, base_shared | ws3_fs) != 0:
        ws_ok = False

    eff_budget = effective_passive_budget(snap_state.stage, snap_state.asc_nodes, graph)
    base_tot = len(base_shared) + len(disc_fs - base_union) + max(len(ws1_fs), len(ws2_fs), len(ws3_fs))
    return EvalBaseContext(
        base_state=snap_state,
        base_result=base_result,
        accessed_tree_keys=frozenset(accessed),
        profile=profile,
        node_table=node_table,
        graph=graph,
        base_shared=base_shared,
        ws1_nodes=ws1_fs,
        ws2_nodes=ws2_fs,
        ws3_nodes=ws3_fs,
        non_shared_nodes=non_shared,
        sensitive_nodes=sensitive,
        travel_map=snap_travel,
        extra_tree_stats=snap_extra,
        relax_attrs=relax_attrs,
        eff_passive_budget=eff_budget,
        base_total_passives=base_tot,
        base_ws_connected_ok=ws_ok,
        base_tree_stats_ws1=base_ts_ws1,
    )


def evaluate_passive_swap_delta(
    ctx: EvalBaseContext,
    added_nodes: Iterable[str],
    removed_nodes: Iterable[str],
) -> SimResult:
    """Evaluate swapping ``removed_nodes`` out for ``added_nodes`` in ``shared_nodes``.

    Short-circuits in O(|delta|) returning ``ctx.base_result`` when:
    - no touched node is a keystone, jewel socket, jewel-radius node, anoint,
      ascendancy/multiple-choice/unlockConstraint node, or WS/disconnected node;
    - net passive count and WS1/WS2/WS3 connectivity are unchanged; and
    - no stat key in ``ctx.accessed_tree_keys`` has a non-zero net delta.

    Otherwise transparently builds the updated ``BuildState`` and delegates to
    ``evaluate_build_state(...)`` for exact parity.
    """
    rem_set = {str(n) for n in removed_nodes}
    add_set = {str(n) for n in added_nodes}
    if overlap := (rem_set & add_set):
        rem_set -= overlap
        add_set -= overlap
    actual_rem = rem_set & ctx.base_shared
    actual_add = add_set - ctx.base_shared
    if not actual_rem and not actual_add:
        return ctx.base_result

    def _full_eval() -> SimResult:
        new_shared = tuple(n for n in ctx.base_state.shared_nodes if n not in actual_rem) + tuple(sorted(actual_add))
        new_state = replace(ctx.base_state, shared_nodes=new_shared)
        return evaluate_build_state(
            new_state,
            extra_tree_stats=ctx.extra_tree_stats,
            relax_attrs=ctx.relax_attrs,
        )

    # Guard: node count change, disconnected base, sensitive node, or WS/disc/asc overlap.
    if not ctx.base_ws_connected_ok or len(actual_add) != len(actual_rem):
        return _full_eval()
    touched = actual_rem | actual_add
    if (touched & ctx.sensitive_nodes) or (touched & ctx.non_shared_nodes):
        return _full_eval()

    # Compute exact net stat delta across only removed & added nodes.
    node_tbl = ctx.node_table
    cls_n = ctx.base_state.spec.class_name
    root_s = str(ctx.base_state.spec.tree_root)
    profile = ctx.profile
    travel_map = ctx.travel_map
    delta: dict[str, float] = {}

    for sid in actual_rem:
        if (entry := node_tbl.get(sid)) is None:
            entry = _cached_node_delta(sid, profile, cls_n, root_s)
            node_tbl[sid] = entry
        is_tr, pairs = entry
        if is_tr:
            ap = travel_map.get(sid, "dex")
            if ap in ("str", "dex", "int"):
                delta[ap] = delta.get(ap, 0.0) - 5.0
        else:
            for k, v in pairs:
                if v != 0.0:
                    delta[k] = delta.get(k, 0.0) - v

    for sid in actual_add:
        if (entry := node_tbl.get(sid)) is None:
            entry = _cached_node_delta(sid, profile, cls_n, root_s)
            node_tbl[sid] = entry
        is_tr, pairs = entry
        if is_tr:
            ap = travel_map.get(sid, "dex")
            if ap in ("str", "dex", "int"):
                delta[ap] = delta.get(ap, 0.0) + 5.0
        else:
            for k, v in pairs:
                if v != 0.0:
                    delta[k] = delta.get(k, 0.0) + v

    accessed = ctx.accessed_tree_keys
    for k, dv in delta.items():
        if abs(dv) > 1e-12 and k in accessed:
            return _full_eval()

    # Verify tree connectivity stays intact across every active weapon set.
    adj = ctx.graph.adj
    new_shared_set = (ctx.base_shared - actual_rem) | actual_add
    if len(actual_rem) == 1 and len(actual_add) == 1 and not ctx.ws1_nodes and not ctx.ws2_nodes and not ctx.ws3_nodes:
        (u,) = actual_rem
        (v,) = actual_add
        if u != root_s and sum(1 for nb in adj.get(u, ()) if nb in ctx.base_shared or nb == root_s) <= 1:
            rem_core = ctx.base_shared - actual_rem
            if v == root_s or any(nb in rem_core or nb == root_s for nb in adj.get(v, ())):
                return ctx.base_result

    if not _is_ws_connected(adj, root_s, new_shared_set | ctx.ws1_nodes):
        return _full_eval()
    if (ctx.ws1_nodes != ctx.ws2_nodes) and not _is_ws_connected(adj, root_s, new_shared_set | ctx.ws2_nodes):
        return _full_eval()
    if ctx.ws3_nodes and not _is_ws_connected(adj, root_s, new_shared_set | ctx.ws3_nodes):
        return _full_eval()

    return ctx.base_result
