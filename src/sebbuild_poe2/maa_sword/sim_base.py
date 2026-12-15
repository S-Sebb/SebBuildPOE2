"""Thin MAA passive-stat & Infernal Cry table adapter centralized onto `sebbuild_poe2.core.tree_parser`.

Replaces the legacy 3,700-line v2 simulator with direct calls into `core.tree_parser`, while preserving
strict conditional isolation for MAA combat buckets (`Finality`, `Dispatch Foes`, `Hale Heart`,
`Bloodletting`, `Adrenaline Rush`, `Price of Freedom`, `Sand in the Eyes`, `The Frenzied Bear`,
`Frenetic`, `Deafening Cries`, `Glorious Anticipation`).
"""

from __future__ import annotations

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


def parse_infernal_cry_table() -> dict[int, dict[str, float]]:
    """Parse verbatim PoE2DB `Infernal_Cry.txt` level table (Extra Fire %, mana, CD)."""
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
                tbl[lv] = {"extra_fire_pct": ef_pct}
        i += 1
    for lv in range(1, 41):
        tbl.setdefault(lv, {"extra_fire_pct": float(19 + lv)})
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
    "flat_evasion",
    "inc_es",
    "flat_es",
    "ev_to_deflect",
    "armour_to_ele",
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
    "inc_area_dmg",
    "inc_empowered",
    "boss_only_dmg",
    "boss_only_crit_dmg",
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
    "inc_as",
    "inc_skill_speed",
    "inc_acc",
    "inc_aoe",
    "inc_ms",
    "inc_cdr",
    "warcry_cdr",
    "warcry_speed",
    "dmg_per_recent_warcry",
    "frenzy_dmg_8s",
    "frenzy_speed_8s",
    "max_rage",
    "rage_on_melee_hit",
    "life_regen_pct",
    "life_regen_flat",
    "inc_life_regen_rate",
    "inc_life_recovery_rate",
    "inc_flask_life_recovery_rate",
    "inc_life_leeched",
    "mana_regen_pct",
    "mana_cost_eff",
    "mana_cost_red",
    "cost_efficiency",
    "attack_cost_efficiency",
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
    "life_recoup_pct",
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
    "inc_chaos": "inc_chaos",
    "inc_area": "inc_area_dmg",
    "inc_empowered": "inc_empowered",
    "attack_speed": "inc_as",
    "skill_speed": "inc_skill_speed",
    "warcry_speed": "warcry_speed",
    "crit_chance_inc": "inc_crit",
    "acc_pct": "inc_acc",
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
    "life_regen_pct": "life_regen_pct",
    "life_regen_flat": "life_regen_flat",
    "inc_life_regen_rate": "inc_life_regen_rate",
    "inc_life_leeched": "inc_life_leeched",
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
    "Spirit of Daresso": "spirit_of_daresso",
    "Champion of Theopolis": "champ_theopolis",
    "Champion of Sarn": "champ_sarn",
    "Sanguine Rite": "sanguine_rite",
    "Frostwalker": "frostwalker",
    "Flamewalker": "flamewalker",
}


def parse_passive_stats(
    alloc_nodes: Iterable[str],
    nodes: Mapping[str, dict],
    anoint_node: str | None = None,
    hulking_form: bool = False,
    is_dw: bool = False,
) -> tuple[dict[str, float], list[str]]:
    """Parse allocated passive nodes via `core.tree_parser` with strict MAA conditional isolation."""
    st: dict[str, float] = {k: 0.0 for k in _BASE_STAT_KEYS}
    travel_nodes: list[str] = []

    all_nids = [str(n) for n in alloc_nodes]
    if anoint_node and str(anoint_node) not in all_nids and str(anoint_node) in nodes:
        all_nids.append(str(anoint_node))

    for nid in all_nids:
        nd = nodes.get(nid, RAW_NODES.get(nid))
        if not nd:
            continue
        pn = tp.parse_single_node(nid, nd, tp.MAA_2H_SWORD_PROFILE)
        if pn.is_travel:
            travel_nodes.append(nid)
            continue

        is_small = pn.kind == "small" and nid != anoint_node
        sm = 1.5 if (hulking_form and is_small) else 1.0

        flag_k = _NAMED_FLAGS.get(pn.name)
        if flag_k:
            st[flag_k] = 1.0

        # Apply direct bucket mappings from core.tree_parser (scaling small passives by Hulking Form when applicable)
        for src_bucket, mapping in (
            (pn.offence, _CORE_OFFENCE_MAP),
            (pn.boss, _CORE_BOSS_MAP),
            (pn.clear, _CORE_CLEAR_MAP),
            (pn.defence, _CORE_DEFENCE_MAP),
            (pn.sustain, _CORE_SUSTAIN_MAP),
            (pn.utility, _CORE_UTILITY_MAP),
            (pn.attributes, _CORE_ATTR_MAP),
        ):
            for ck, cv in src_bucket.items():
                dst = mapping.get(ck)
                if dst is not None:
                    st[dst] += float(cv) * sm

        if "self_blind_on_blind_hit" in pn.downsides:
            st["self_blind_on_blind_hit"] = 1.0
        for dk, dv in pn.downsides.items():
            fv = float(dv) * sm
            if dk == "life_cost_inc":
                st["life_cost_inc"] += fv
            elif dk == "mana_cost_inc":
                st["mana_cost_inc"] += fv
            elif dk == "minus_chaos_res":
                st["chaos_res"] -= fv
            elif dk == "minus_all_elemental_res":
                st["fire_res"] -= fv
                st["cold_res"] -= fv
                st["light_res"] -= fv
            elif dk in ("reduced_attack_speed", "reduced_skill_speed"):
                st["inc_as"] -= fv
            elif dk == "reduced_movement_speed":
                st["inc_ms"] -= fv
            elif dk == "reduced_critical_hit_chance":
                st["inc_crit"] -= fv
            elif dk == "reduced_damage":
                st["inc_generic_dmg"] -= fv
            elif dk == "reduced_armour":
                st["inc_armour"] -= fv
            elif dk == "reduced_armour_and_evasion_rating":
                st["inc_armour"] -= fv
                st["inc_evasion"] -= fv
            elif dk == "reduced_armour_evasion_and_energy_shield":
                st["inc_armour"] -= fv
                st["inc_evasion"] -= fv
                st["inc_es"] -= fv
            elif dk == "reduced_maximum_life":
                st["pct_life"] -= fv
            elif dk == "reduced_maximum_energy_shield":
                st["inc_es"] -= fv
            elif dk == "reduced_accuracy_rating":
                st["inc_acc"] -= fv
            elif dk == "reduced_area_of_effect":
                st["inc_aoe"] -= fv
            elif dk == "reduced_life_regeneration_rate":
                st["inc_life_regen_rate"] -= fv
            elif dk == "reduced_attributes":
                st["pct_attr"] -= fv

        # Fine-grained line checks for conditional isolation, body-armour-local multipliers, less_*_log, and DW/2H nuances
        for raw_line in nd.get("stats", ()) or ():
            for sub in str(raw_line).splitlines():
                s = tp.clean_stat_text(sub)
                sl = s.lower()
                if not s:
                    continue
                # Isolate Bleeding-enemy Attack Damage & Crit Multi strictly (NEVER unconditional!)
                if m := re.fullmatch(
                    r"(\d+(?:\.\d+)?)% increased (?:Attack )?Damage against Bleeding Enemies", s, re.IGNORECASE
                ):
                    st["bleeding_enemy_attack_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+(?:\.\d+)?)% increased Critical Damage Bonus against Bleeding Enemies", s, re.IGNORECASE
                ):
                    st["bleeding_enemy_crit_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Magnitude of Bleeding you inflict", s, re.IGNORECASE):
                    st["bleed_mag_inc"] += float(m.group(1)) * sm
                    continue
                # Strict Bleed infliction chance ONLY (excludes Knock Back / Maim / Aggravate against Bleeding Enemies!)
                if (
                    "knock back" not in sl
                    and "maim" not in sl
                    and "aggravate" not in sl
                    and (
                        m := re.fullmatch(
                            r"(\d+(?:\.\d+)?)% chance to (?:inflict )?Bleed(?:ing)?(?:\s+on\s+Hit|\s+with\s+.*)?",
                            s,
                            re.IGNORECASE,
                        )
                    )
                ):
                    st["bleed_chance"] += float(m.group(1)) * sm
                    continue
                # Unconditional Critical Damage Bonus (excluding Bleeding / Low-Life / Unique / High-Alert conditionals!)
                if (
                    "bleeding" not in sl
                    and "low life" not in sl
                    and "unique" not in sl
                    and "high alert" not in sl
                    and (
                        m := re.fullmatch(
                            r"\+?(\d+(?:\.\d+)?)% (?:increased|to) Critical Damage Bonus", s, re.IGNORECASE
                        )
                    )
                ):
                    st["inc_crit_dmg"] += float(m.group(1)) * sm
                    continue
                # Unconditional Life Recovery Rate (excluding missing-life / flask-only guard nodes like 62804!)
                if (
                    "missing life" not in sl
                    and "flask" not in sl
                    and "minion" not in sl
                    and "companion" not in sl
                    and (m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Life Recovery rate", s, re.IGNORECASE))
                ):
                    st["inc_life_recovery_rate"] += float(m.group(1)) * sm
                    continue
                # Generic Damage (unconditional or 8s crit)
                if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Damage", s, re.IGNORECASE):
                    st["inc_generic_dmg"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+(?:\.\d+)?)% increased Damage if you've dealt a Critical Hit in the past 8 seconds",
                    s,
                    re.IGNORECASE,
                ):
                    st["inc_generic_dmg"] += float(m.group(1)) * sm
                    continue
                if is_dw and (
                    m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Damage with One Handed Weapons", s, re.IGNORECASE)
                ):
                    st["inc_attack"] += float(m.group(1)) * sm
                    continue
                # Body Armour / Equipped Armour local modifiers & Spirit
                if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Armour from Equipped Body Armour", s, re.IGNORECASE):
                    st["body_armour_pct"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+(?:\.\d+)?)% increased Evasion Rating from Equipped Body Armour", s, re.IGNORECASE
                ):
                    st["body_evasion_pct"] += float(m.group(1)) * sm
                    continue
                if m := re.fullmatch(
                    r"(\d+(?:\.\d+)?)% increased Energy Shield from Equipped Body Armour", s, re.IGNORECASE
                ):
                    st["body_es_pct"] += float(m.group(1)) * sm
                    continue
                if "to maximum fire resistance if you have at least 5 red" in sl:
                    st["max_fire_res"] += 2.0
                    continue
                if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased Spirit", s, re.IGNORECASE):
                    st["inc_spirit"] += float(m.group(1)) * sm
                    continue
                # Negative / reduced / less penalties
                if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced Movement Speed", s, re.IGNORECASE):
                    st["inc_ms"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced Accuracy Rating", s, re.IGNORECASE):
                    st["inc_acc"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced Evasion Rating", s, re.IGNORECASE):
                    st["inc_evasion"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced maximum Energy Shield", s, re.IGNORECASE):
                    st["inc_es"] -= float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced Mana Cost of Skills", s, re.IGNORECASE):
                    st["mana_cost_red"] += float(m.group(1)) * sm
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% less maximum Life", s, re.IGNORECASE):
                    st["less_life_log"] += math.log(max(0.05, 1.0 - float(m.group(1)) / 100.0))
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% less maximum Mana", s, re.IGNORECASE):
                    st["less_mana_log"] += math.log(max(0.05, 1.0 - float(m.group(1)) / 100.0))
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% less Attributes", s, re.IGNORECASE):
                    st["less_attr_log"] += math.log(max(0.05, 1.0 - float(m.group(1)) / 100.0))
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% less Armour", s, re.IGNORECASE):
                    st["less_armour_log"] += math.log(max(0.05, 1.0 - float(m.group(1)) / 100.0))
                elif m := re.fullmatch(r"(\d+(?:\.\d+)?)% less Evasion Rating", s, re.IGNORECASE):
                    st["less_evasion_log"] += math.log(max(0.05, 1.0 - float(m.group(1)) / 100.0))

    return st, travel_nodes
