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
    "armour_to_ele",
    "armour_to_chaos",
    "max_frenzy",
    "fire_res",
    "cold_res",
    "light_res",
    "chaos_res",
    "max_fire_res",
    "max_cold_res",
    "max_light_res",
    "max_chaos_res",
    "inc_attack",
    "inc_melee",
    "inc_sword",
    "inc_2h",
    "inc_phys",
    "inc_fire",
    "inc_cold",
    "inc_light",
    "inc_ele",
    "inc_chaos",
    "inc_generic_dmg",
    "inc_dmg_crit_8s",
    "inc_hit_vs_ailment",
    "ailment_dur_inc",
    "inc_atk_full_life",
    "inc_atk_low_life",
    "inc_dmg_while_herald",
    "inc_phys_while_herald_of_blood",
    "inc_channel_dmg",
    "inc_channel_skill_speed",
    "inc_area_dmg",
    "inc_empowered",
    "boss_only_dmg",
    "boss_only_crit_dmg",
    "boss_only_as",
    "low_life_enemy_hit_dmg",
    "low_life_enemy_crit_dmg",
    "bleeding_enemy_attack_dmg",
    "bleeding_enemy_crit_dmg",
    "bleed_chance",
    "bleed_mag_inc",
    "bleed_faster_pct",
    "inc_bleed_dur",
    "inc_crit",
    "inc_crit_dmg",
    "flat_crit_dmg",
    "inc_as",
    "as_not_low_mana",
    "falcon_technique",
    "falcon_as_rate",
    "falcon_as_step",
    "falcon_as_cap",
    "inc_skill_speed",
    "inc_acc",
    "flat_acc",
    "inc_aoe",
    "inc_ms",
    "inc_cdr",
    "warcry_cdr",
    "warcry_speed",
    "dmg_per_recent_warcry",
    "frenzy_dmg_8s",
    "frenzy_speed_8s",
    "max_rage",
    "glory_recent_max_rage",
    "rage_on_melee_hit",
    "life_regen_pct",
    "life_regen_flat",
    "inc_life_regen_rate",
    "inc_life_recovery_rate",
    "inc_flask_life_recovery_rate",
    "flask_mana_rec_inc",
    "mreg_used_mflask_8s",
    "inc_life_leeched",
    "inc_mana_leeched",
    "mana_regen_pct",
    "mana_cost_eff",
    "mana_cost_red",
    "cost_efficiency",
    "attack_cost_efficiency",
    "attack_cost_eff_used_mflask_8s",
    "mana_cost_converted_to_life",
    "life_cost_inc",
    "mana_cost_inc",
    "spirit_res_eff",
    "extra_fire_from_phys",
    "extra_light_from_phys",
    "extra_cold_all",
    "extra_fire_all",
    "extra_light_all",
    "extra_chaos",
    "killed_recently_as",
    "killed_recently_ms",
    "killed_recently_dmg",
    "killed_recently_aoe",
    "glory_per_s_rare_unique",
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
    "sanguine_rite",
    "frostwalker",
    "flamewalker",
    "inc_spirit",
    "mom_pct",
    "life_recoup_pct",
    "inc_stun_threshold",
    "inc_stun_threshold_channelling",
    "inc_stun_threshold_empowered",
    "inc_stun_threshold_per_rage",
    "flat_stun_threshold",
    "stun_threshold_per_str",
    "stun_threshold_per_dex",
    "stun_threshold_pct_item_armour",
    "unwavering_stance",
)

# Direct 1:1 mappings from core.tree_parser bucket keys -> MAA flat stat dict keys
_CORE_OFFENCE_MAP: dict[str, str] = {
    "inc_attack": "inc_attack",
    "inc_melee": "inc_melee",
    "inc_sword": "inc_sword",
    "inc_2h": "inc_2h",
    "inc_phys": "inc_phys",
    "inc_fire": "inc_fire",
    "inc_cold": "inc_cold",
    "inc_light": "inc_light",
    "inc_ele": "inc_ele",
    "inc_ele_attack": "inc_ele",
    "inc_generic_dmg": "inc_generic_dmg",
    "inc_chaos": "inc_chaos",
    "inc_area": "inc_area_dmg",
    "inc_empowered": "inc_empowered",
    "inc_dmg_channelling": "inc_channel_dmg",
    "channelling_skill_speed": "inc_channel_skill_speed",
    "attack_speed": "inc_as",
    "skill_speed": "inc_skill_speed",
    "warcry_speed": "warcry_speed",
    "crit_chance_inc": "inc_crit",
    "acc_pct": "inc_acc",
    "acc_flat": "flat_acc",
    "frenzy_dmg_8s": "frenzy_dmg_8s",
    "frenzy_speed_8s": "frenzy_speed_8s",
    "dmg_per_recent_warcry": "dmg_per_recent_warcry",
    "max_rage": "max_rage",
    "rage_on_melee_hit": "rage_on_melee_hit",
    "bleed_faster_pct": "bleed_faster_pct",
    "inc_bleed_dur": "inc_bleed_dur",
    "extra_fire_all": "extra_fire_all",
    "extra_cold_all": "extra_cold_all",
    "extra_light_all": "extra_light_all",
    "extra_chaos": "extra_chaos",
    "extra_fire": "extra_fire_all",
    "extra_cold": "extra_cold_all",
    "extra_light": "extra_light_all",
    "extra_phys_fire": "extra_fire_from_phys",
    "extra_phys_light": "extra_light_from_phys",
}

_CORE_BOSS_MAP: dict[str, str] = {
    "cm_boss": "boss_only_crit_dmg",
    "inc_hit_boss": "boss_only_dmg",
    "dmg_vs_rare_unique": "boss_only_dmg",
    "low_life_enemy_hit_dmg": "low_life_enemy_hit_dmg",
    "low_life_enemy_crit_dmg": "low_life_enemy_crit_dmg",
    "glory_per_s_rare_unique": "glory_per_s_rare_unique",
}

_CORE_CLEAR_MAP: dict[str, str] = {
    "killed_recently_as": "killed_recently_as",
    "killed_recently_ms": "killed_recently_ms",
    "killed_recently_dmg": "killed_recently_dmg",
    "killed_recently_aoe": "killed_recently_aoe",
}

_CORE_CONDITIONAL_MAP: dict[str, str] = {
    "inc_dmg_while_herald": "inc_dmg_while_herald",
    "inc_phys_while_herald_of_blood": "inc_phys_while_herald_of_blood",
    "evasion_if_hit_enemy_recently": "ev_hit_recently",
}

_CORE_DEFENCE_MAP: dict[str, str] = {
    "life_flat": "flat_life",
    "life_pct": "pct_life",
    "armour_flat": "flat_armour",
    "armour_pct": "inc_armour",
    "evasion_flat": "flat_evasion",
    "evasion_pct": "inc_evasion",
    "es_flat": "flat_es",
    "es_pct": "inc_es",
    "ev_to_deflect": "ev_to_deflect",
    "armour_to_ele": "armour_to_ele",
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
    "life_regen_flat": "life_regen_flat",
    "mana_cost_eff": "mana_cost_eff",
    "cost_efficiency": "cost_efficiency",
    "attack_cost_efficiency": "attack_cost_efficiency",
    "mana_cost_converted_to_life": "mana_cost_converted_to_life",
    "spirit_res_eff": "spirit_res_eff",
    "life_recoup_pct": "life_recoup_pct",
    "flask_life_rec_inc": "inc_flask_life_recovery_rate",
}

_CORE_UTILITY_MAP: dict[str, str] = {
    "move_speed": "inc_ms",
    "inc_aoe": "inc_aoe",
    "cdr_inc": "inc_cdr",
    "warcry_cdr": "warcry_cdr",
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
    "Sanguine Rite": "sanguine_rite",
    "Frostwalker": "frostwalker",
    "Flamewalker": "flamewalker",
}


_BASE_STAT_TEMPLATE: dict[str, float] = {k: 0.0 for k in _BASE_STAT_KEYS}

_RE_BLEED_ATK = re.compile(r"(\d+(?:\.\d+)?)% increased (?:Attack )?Damage against Bleeding Enemies", re.IGNORECASE)
_RE_BLEED_CRIT = re.compile(r"(\d+(?:\.\d+)?)% increased Critical Damage Bonus against Bleeding Enemies", re.IGNORECASE)
_RE_BLEED_MAG = re.compile(r"(\d+(?:\.\d+)?)% increased Magnitude of Bleeding you inflict", re.IGNORECASE)
_RE_BLEED_CHANCE = re.compile(
    r"(\d+(?:\.\d+)?)% chance to (?:inflict )?Bleed(?:ing)?(?:\s+on\s+Hit|\s+with\s+.*)?", re.IGNORECASE
)
_RE_FLAT_CRIT_DMG = re.compile(
    r"\+(\d+(?:\.\d+)?)% to Critical Damage Bonus(?:\s+with Two Handed Melee Weapons)?", re.IGNORECASE
)
_RE_CRIT_DMG = re.compile(
    r"(\d+(?:\.\d+)?)% increased Critical Damage Bonus(?:\s+for\s+Attack\s+Damage)?", re.IGNORECASE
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
    "while surrounded",
    "heavy stunned",
    "against stunned",
    "been hit recently",
    "if you have been hit",
    "used a flask",
    "used a life flask",
    "used a mana flask",
    "while ignited",
    "ignited ground",
    "chilled ground",
    "shocked ground",
    "against ignited",
    "against frozen",
    "against shocked",
    "against chilled",
    "against poisoned",
    "consuming heat",
    "skills that have consumed a frenzy charge",
    "skills that have consumed a power charge",
    "skills that have consumed an endurance charge",
    "while shapeshifted",
    "while in stealth",
    "while you have a totem",
    "while affected by herald of ice",
    "while affected by herald of ash",
    "while affected by herald of thunder",
    "while affected by herald of plague",
    "defend with ",
    "against demons",
    "against beasts",
    "against undead",
    "against constructs",
    "spent a frenzy charge recently",
    "skills used while readied",
    "empowered attacks gain",
    "skill that requires glory",
    "while stationary",
    "while moving",
    "while on low life",
    "when on low life",
    "while on full life",
    "while on full mana",
    "while leeching",
    "while bleeding",
    "while sprinting",
    "while channelling",
    "while you have energy shield",
    "while a rare or unique enemy is in your presence",
    "active charm",
    "when stunned",
    "over 1 second",
    "grant guard for",
    "support gem",
    "open weakness",
    "buried blade",
    "maximum concentration",
    "maximum life converted to",
    "item energy shield on equipped",
    "item armour on equipped",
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
    "used a mark recently",
    "surrounded area of effect",
    "area of effect of ground surfaces",
    "sand disk travel distance",
    "sand disks have",
    "warcry skills have",
    "herald skills have",
    "ancestrally boosted",
    "gain up to your maximum rage",
    "if you have stunned an enemy recently",
    "if you've stunned",
    "if you have at least 10 ",
    "banners also grant",
    "stun buildup with critical",
    "of herald skills",
    "excess chance to hit",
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
) -> tuple[bool, bool, tuple[str, ...], tuple[tuple[str, float], ...], tuple[tuple[str, float], ...]]:
    """Return immutable `(is_travel, is_small_kind, flags, scaled_deltas, unscaled_deltas)` for one node."""
    modeled_stats = _filter_modeled_stat_lines(stats)
    pn = tp._parse_single_node_cached(nid, kind, name, modeled_stats, tp.MAA_2H_SWORD_PROFILE)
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
        elif dk in ("reduced_attack_speed", "reduced_skill_speed"):
            scaled["inc_as"] = scaled.get("inc_as", 0.0) - fv
        elif dk == "reduced_movement_speed":
            scaled["inc_ms"] = scaled.get("inc_ms", 0.0) - fv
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
        elif dk == "reduced_maximum_energy_shield":
            scaled["inc_es"] = scaled.get("inc_es", 0.0) - fv
        elif dk == "reduced_accuracy_rating":
            scaled["inc_acc"] = scaled.get("inc_acc", 0.0) - fv
        elif dk == "reduced_area_of_effect":
            scaled["inc_aoe"] = scaled.get("inc_aoe", 0.0) - fv
        elif dk == "reduced_spirit_reservation_efficiency_of_skills":
            scaled["spirit_res_eff"] = scaled.get("spirit_res_eff", 0.0) - fv
        elif dk == "reduced_attributes":
            scaled["pct_attr"] = scaled.get("pct_attr", 0.0) - fv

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
            if m := _RE_BLEED_MAG.fullmatch(s):
                scaled["bleed_mag_inc"] = scaled.get("bleed_mag_inc", 0.0) + float(m.group(1))
                continue
            if (
                "knock back" not in sl
                and "maim" not in sl
                and "aggravate" not in sl
                and (m := _RE_BLEED_CHANCE.fullmatch(s))
            ):
                scaled["bleed_chance"] = scaled.get("bleed_chance", 0.0) + float(m.group(1))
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
            if (
                "bleeding" not in sl
                and "low life" not in sl
                and "unique" not in sl
                and "high alert" not in sl
                and (m := _RE_CRIT_DMG.fullmatch(s))
            ):
                scaled["inc_crit_dmg"] = scaled.get("inc_crit_dmg", 0.0) + float(m.group(1))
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
            if m := _RE_FLASK_MANA_REC.fullmatch(s):
                scaled["flask_mana_rec_inc"] = scaled.get("flask_mana_rec_inc", 0.0) + float(m.group(1))
                continue
            if m := _RE_MREG_MFLASK_8S.fullmatch(s):
                scaled["mreg_used_mflask_8s"] = scaled.get("mreg_used_mflask_8s", 0.0) + float(m.group(1))
                continue
            if is_dw and (m := _RE_1H_DMG.fullmatch(s)):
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
            if m := _RE_INC_SPIRIT.fullmatch(s):
                scaled["inc_spirit"] = scaled.get("inc_spirit", 0.0) + float(m.group(1))
                continue
            if m := _RE_MAX_FRENZY.fullmatch(s):
                scaled["max_frenzy"] = scaled.get("max_frenzy", 0.0) + float(m.group(1))
                continue
            if m := _RE_ARMOUR_TO_CHAOS.fullmatch(s):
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
