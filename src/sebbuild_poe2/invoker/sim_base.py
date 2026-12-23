"""Thin Invoker Dagger PoE2 1.0 skill tables, Monk passive graph, and core-wired math helpers.

Replaces the legacy 2,350-line monolithic ``sim_base.py`` with direct calls into:
  * ``sebbuild_poe2.core.tree_graph.TreeGraph`` (Monk graph, class overrides, adjacency)
  * ``sebbuild_poe2.core.tree_parser.parse_tree_nodes(INVOKER_DAGGER_PROFILE)`` (whole-tree stat parsing)
  * ``sebbuild_poe2.core.mechanics`` & ``sebbuild_poe2.core.sustain_combat`` (hit chance, armour, Eclipse)
"""

from __future__ import annotations

import re
from collections import defaultdict

from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.core.tree_graph import TreeGraph, load_raw_tree

TREE_PATH = str(_P.TREE_JSON)
TREE = load_raw_tree(_P.TREE_JSON)
RAW_NODES = TREE["nodes"]

BASE_STR = 7
BASE_DEX = 11
BASE_INT = 11
START_ID = "44683"

# Canonical Monk passive tree graph via core.tree_graph
MONK_GRAPH = TreeGraph("Monk", roots=(START_ID,))
TREE_GRAPH = MONK_GRAPH
EFF_NODES: dict[str, dict] = MONK_GRAPH.eff_nodes
ADJ: dict[str, list[str]] = MONK_GRAPH.adj
VALID: set[str] = set(EFF_NODES.keys())
ATTR_NODES: set[str] = {nid for nid, n in EFF_NODES.items() if n.get("isGenericAttribute")}
JEWEL_NODES: set[str] = {nid for nid, n in EFF_NODES.items() if n.get("isJewelSocket")}

SPELL_ONLY_BANNED: set[str] = {
    "Raw Power",
    "Practiced Signs",
    "Arcane Intensity",
    "Spellblade",
    "Archon",
}

# Re-exported core math primitives
clean_stat = tp.clean_stat_text
lua_round = mech.lua_round
pob2_hit_chance = mech.player_hit_chance
pob2_armour_dr = mech.armour_reduction
pob2_phys_max_hit = mech.phys_max_hit


def eclipse_duration(
    start_darkness: float,
    darkness_regen_per_s: float,
    *,
    skill_level: int = 20,
    quality: int = 20,
    gemling_quality: bool = False,
    max_darkness: float | None = None,
) -> float:
    """Exact stepped 1000ms PoE2 1.0 Eclipse duration via ``core.sustain_combat.eclipse_duration_stepped``."""
    return sc.eclipse_duration_stepped(
        start_darkness,
        darkness_regen_per_s,
        skill_level=skill_level,
        quality=quality,
        gemling_quality=gemling_quality,
        max_darkness=max_darkness,
    )


# ===== VERBATIM PoE2 1.0 SHADOW ASSAULT TABLE (parsed directly from data/poe2db_1.0/Shadow_Assault.txt) =====
def _load_sa_tables() -> tuple[dict[int, float], dict[int, float], dict[int, int]]:
    txt = (_P.POE2DB_DIR / "Shadow_Assault.txt").read_text(encoding="utf-8", errors="ignore")
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    idx = lines.index("Shades have 20 maximum Life") + 1
    out_s: dict[int, float] = {}
    out_d: dict[int, float] = {}
    out_m: dict[int, int] = {}
    while idx + 5 < len(lines):
        if not lines[idx].isdigit():
            break
        lv = int(lines[idx])
        if lv <= 20:
            mana = int(lines[idx + 4])
            s_pct = float(lines[idx + 6].rstrip("%")) / 100.0
            d_pct = float(lines[idx + 7].rstrip("%")) / 100.0
            idx += 9
        else:
            mana = int(lines[idx + 1])
            s_pct = float(lines[idx + 3].rstrip("%")) / 100.0
            d_pct = float(lines[idx + 4].rstrip("%")) / 100.0
            idx += 6
        out_s[lv] = s_pct
        out_d[lv] = d_pct
        out_m[lv] = mana
    assert len(out_s) >= 25
    return out_s, out_d, out_m


SA_STRIKE_AD, SA_DASH_AD, SA_MANA = _load_sa_tables()


# ===== VERBATIM PoE2 1.0 BLADE OF NIGHT + GRASP OF DARKNESS TABLE (data/poe2db_1.0/Blade_of_Night.txt) =====
def _load_bon_tables() -> tuple[dict[int, float], dict[int, float], dict[int, int]]:
    txt = (_P.POE2DB_DIR / "Blade_of_Night.txt").read_text(encoding="utf-8", errors="ignore")
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    idx = lines.index("EngulfedInDarknessPlayer") + 1
    out_b: dict[int, float] = {}
    out_g: dict[int, float] = {}
    out_m: dict[int, int] = {}
    while idx + 4 < len(lines):
        if not lines[idx].isdigit():
            break
        lv = int(lines[idx])
        if lv <= 20:
            mana = int(lines[idx + 4])
            b_pct = float(lines[idx + 6].rstrip("%")) / 100.0
            g_pct = float(lines[idx + 7].rstrip("%")) / 100.0
            idx += 8
        else:
            mana = int(lines[idx + 1])
            b_pct = float(lines[idx + 3].rstrip("%")) / 100.0
            g_pct = float(lines[idx + 4].rstrip("%")) / 100.0
            idx += 5
        out_b[lv] = b_pct
        out_g[lv] = g_pct
        out_m[lv] = mana
    assert len(out_b) >= 30
    return out_b, out_g, out_m


BON_AD, GRASP_AD, BON_MANA = _load_bon_tables()

WHISPERS_EXTRA_CH: dict[int, float] = {lv: round(0.29 + 0.01 * lv, 2) for lv in range(1, 31)}
WHISPERS_MANA: dict[int, int] = {
    17: 72,
    18: 76,
    19: 80,
    20: 85,
    21: 90,
    22: 94,
    23: 99,
    24: 104,
    25: 110,
    26: 115,
    27: 120,
    28: 126,
    29: 132,
    30: 138,
}
GRIM_DARK_INC: dict[int, float] = {lv: round(0.02 + 0.01 * lv, 2) for lv in range(1, 31)}
CLOAK_GUARD_PER_DARK: dict[int, int] = {
    17: 16,
    18: 18,
    19: 20,
    20: 22,
    21: 23,
    22: 24,
    23: 25,
    24: 26,
    25: 27,
}
ECLIPSE_DRAIN_BASE: dict[int, float] = {lv: round((558.0 - 6.0 * lv) / 60.0, 2) for lv in range(1, 31)}
ECLIPSE_MANA: dict[int, int] = {
    17: 91,
    18: 99,
    19: 107,
    20: 116,
    21: 125,
    22: 135,
    23: 145,
    24: 156,
    25: 168,
}
SHROUD_MANA: dict[int, int] = {
    1: 12,
    2: 13,
    3: 15,
    4: 18,
    5: 20,
    6: 22,
    7: 25,
    8: 28,
    9: 31,
    10: 34,
    11: 38,
    12: 41,
    13: 45,
    14: 49,
    15: 54,
    16: 58,
    17: 63,
    18: 69,
    19: 74,
    20: 81,
    21: 87,
    22: 94,
    23: 101,
    24: 109,
    25: 117,
    26: 125,
    27: 134,
    28: 144,
    29: 154,
    30: 165,
    31: 177,
    32: 189,
    33: 202,
    34: 215,
    35: 230,
    36: 245,
    37: 261,
    38: 278,
    39: 296,
    40: 315,
}

# Verbatim Priority-1 GGPK `Data/Skills/act_int.lua:ManaRemnantsPlayer` (`mana_remnants_mana_gain_per_globe`).
# Spirit reservation = 30; normal quality = +2 per 1% Q (`altQualityStats` mana regen is Gemling-only!);
# crit vs elemental ailment CD = 2000ms (2.0s); kill elementally-ailmented enemy spawn chance = 25%.
# `Keywords.txt:2896-2897`: Overflow caps recovery at 1.5x maximum Mana.
MANA_REMNANTS_GLOBE_TABLE: dict[int, float] = {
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
}
MANA_REMNANTS_QUAL_PER_PCT: float = 2.0
MANA_REMNANTS_CRIT_CD_S: float = 2.0
MANA_REMNANTS_KILL_CHANCE: float = 0.25
MANA_REMNANTS_OVERFLOW_MULT: float = 1.5

# Priority-1 GGPK `Data/Bases/flask.lua:FourFlaskMana9` (Ultimate Mana Flask, Req Lv60) + realistic Magic affixes:
# Prefix `Abundant` (`Data/ModFlask.lua:38`: (56-60)% increased Amount Recovered; 60% roll)
# Suffix `of the Sylvan` (`Data/ModFlask.lua:28`: Gains 0.25 Charges per Second = 15 charges/min, Req Lv45).
ULTIMATE_MANA_FLASK_BASE_MANA: float = 310.0
ULTIMATE_MANA_FLASK_DUR_S: float = 3.0
ULTIMATE_MANA_FLASK_CHARGES_MAX: float = 75.0
ULTIMATE_MANA_FLASK_CHARGES_USED: float = 10.0
ULTIMATE_MANA_FLASK_QUAL_PCT: float = 20.0
ULTIMATE_MANA_FLASK_LOCAL_INC_PCT: float = 60.0
ULTIMATE_MANA_FLASK_PASSIVE_CPS: float = 0.25

# Verbatim PoE2 1.0 Elemental Expression (Fiery Explosion [Str], Icy Wave [Int], Arcing Bolt [Dex])
# Verified from `data/poe2db_1.0/Elemental_Expression.txt` & PoB2 GGPK `Data/Skills/other.lua`
EE_AD: dict[int, tuple[float, float, float]] = {
    1: (0.95, 0.75, 0.85),
    2: (1.05, 0.82, 0.93),
    3: (1.15, 0.91, 1.03),
    4: (1.25, 0.99, 1.12),
    5: (1.35, 1.07, 1.21),
    6: (1.45, 1.15, 1.30),
    7: (1.56, 1.23, 1.39),
    8: (1.65, 1.30, 1.48),
    9: (1.73, 1.37, 1.55),
    10: (1.82, 1.44, 1.63),
    11: (1.91, 1.51, 1.71),
    12: (2.01, 1.58, 1.79),
    13: (2.11, 1.66, 1.88),
    14: (2.21, 1.75, 1.98),
    15: (2.32, 1.83, 2.08),
    16: (2.44, 1.92, 2.18),
    17: (2.56, 2.02, 2.29),
    18: (2.69, 2.12, 2.40),
    19: (2.82, 2.23, 2.52),
    20: (2.96, 2.34, 2.65),
    21: (3.11, 2.46, 2.78),
    22: (3.27, 2.58, 2.92),
    23: (3.43, 2.71, 3.07),
    24: (3.60, 2.84, 3.22),
    25: (3.78, 2.99, 3.38),
}
EE_MANA: dict[int, int] = {
    1: 3,
    2: 4,
    3: 5,
    4: 6,
    5: 7,
    6: 8,
    7: 9,
    8: 10,
    9: 12,
    10: 13,
    11: 15,
    12: 17,
    13: 19,
    14: 21,
    15: 23,
    16: 26,
    17: 29,
    18: 32,
    19: 36,
    20: 39,
    21: 43,
    22: 48,
    23: 53,
    24: 58,
    25: 64,
}


# ===== CENTRALIZED NODE STAT ADAPTER (wired to core.tree_parser) =====
_PARSED_INVOKER_TREE = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)


def parse_node_stats(node: dict, nid: str | None = None) -> dict[str, float]:
    """Convert ``core.tree_parser`` output into Invoker combat-sim stat dict with exact conditional distinctions."""
    d: dict[str, float] = defaultdict(float)
    nm = str(node.get("name", ""))
    if nm in SPELL_ONLY_BANNED:
        return d

    pn = (
        _PARSED_INVOKER_TREE.get(nid)
        if (nid and nid in _PARSED_INVOKER_TREE)
        else tp.parse_single_node(nid or str(node.get("skill", "")), node, tp.INVOKER_DAGGER_PROFILE)
    )
    for k, v in pn.flat_stats.items():
        if k == "travel_attr_choice":
            continue
        if k == "pct_str":
            d["str_pct"] += float(v)
        elif k == "pct_dex":
            d["dex_pct"] += float(v)
        elif k == "pct_int":
            d["int_pct"] += float(v)
        elif k == "pct_attr":
            d["str_pct"] += float(v)
            d["dex_pct"] += float(v)
            d["int_pct"] += float(v)
        elif k == "herald_dmg_inc":
            d["herald_inc_dmg"] += float(v)
        elif k == "inc_ele_attack":
            d["inc_ele_attack"] += float(v)
        elif k in ("mana_flask_charges_gained_inc", "flask_charges_gained"):
            d["flask_charges_gained_inc"] += float(v)
        elif k in ("gain_ele_as_cold", "gain_ele_as_fire", "gain_ele_as_lightning"):
            dst_el = k.split("_as_", 1)[1]
            for src_el in ("cold", "lightning", "fire"):
                d[f"gain_{src_el}_as_{dst_el}"] += float(v)
        elif k == "attack_speed_rare_unique_presence":
            d["attack_speed_boss"] += float(v)
        elif k == "inc_cold_while_herald_of_ice":
            d["hoi_inc_cold"] += float(v)
        elif k == "inc_fire_while_herald_of_ash":
            d["hoa_inc_fire"] += float(v)
        elif k == "inc_light_while_herald_of_thunder":
            d["hot_inc_light"] += float(v)
        elif k == "inc_chaos_while_herald_of_plague":
            d["hop_inc_chaos"] += float(v)
        elif k == "inc_phys_while_herald_of_blood":
            d["hob_inc_phys"] += float(v)
        elif k == "bleed_chance":
            d["bleed_chance"] += float(v)
        elif k == "inc_dmg_recent_crit_8s":
            d["inc_dmg_crit_8s"] += float(v)
        elif k == "chaos_inoculation_life_1":
            d["chaos_inoculation"] = 1.0
        elif k == "body_es_pct":
            d["body_es_inc"] += float(v)
        elif k == "helm_es_pct":
            d["helm_es_inc"] += float(v)
        elif k == "body_ev_pct":
            d["body_ev_inc"] += float(v)
        elif k == "evasion_if_hit_enemy_recently":
            d["ev_hit_recently"] += float(v)
        elif k in ("mana_regen_pct_while_stationary", "mana_regen_pct_while_moving"):
            # Preserve 50% stationary/moving credit until invoker/sim.py consumes these conditional keys directly.
            d["mana_regen_pct"] += 0.5 * float(v)
        elif k == "downside_reduced_mana_regeneration_rate_while_stationary":
            d["mana_regen_pct"] -= 0.5 * float(v)
        elif k == "evasion_if_hit_recently":
            d["ev_been_hit_rec"] += float(v)
        elif k == "evasion_if_not_hit_recently":
            d["ev_not_been_hit_rec"] += float(v)
        elif k == "evasion_while_sprinting":
            d["ev_while_sprinting"] += float(v)
        elif k == "move_speed_while_sprinting":
            d["move_speed_sprinting"] += float(v)
        elif k == "move_speed_while_has_es":
            d["move_speed_while_has_es"] += float(v)
        elif k == "move_speed_in_stealth":
            d["move_speed_stealth"] += float(v)
        elif k == "shade_life_inc":
            d["shade_life_inc"] += float(v)
            d["shade_life_pct"] += float(v)
        elif k == "downside_reduced_critical_hit_chance":
            d["crit_chance_inc"] -= float(v)
        elif k == "downside_reduced_damage":
            d["inc_generic_dmg"] -= float(v)
        elif k == "downside_mana_cost_inc":
            d["mana_cost_inc"] += float(v)
        elif k == "downside_reduced_maximum_mana":
            d["mana_pct"] -= float(v)
        elif k == "downside_reduced_maximum_life":
            d["life_pct"] -= float(v)
        elif k == "downside_reduced_evasion_rating":
            if nm not in ("...and Protect me from Harm", "Escape Strategy", "Careful Consideration"):
                d["evasion_pct"] -= float(v)
        elif k == "downside_reduced_maximum_energy_shield":
            d["es_pct"] -= float(v)
        elif k == "downside_reduced_attack_speed":
            d["attack_speed"] -= float(v)
        elif k == "downside_reduced_skill_speed":
            d["skill_speed"] -= float(v)
        elif k == "downside_reduced_spirit_reservation_efficiency_of_skills":
            d["spirit_res_eff"] -= float(v)
        elif k == "downside_reduced_area_of_effect":
            d["inc_aoe"] -= float(v)
        elif k == "downside_minus_chaos_res":
            d["chaos_res"] -= float(v)
        elif k == "downside_minus_fire_res":
            d["fire_res"] -= float(v)
        elif k == "downside_minus_cold_res":
            d["cold_res"] -= float(v)
        elif k == "downside_minus_lightning_res":
            d["light_res"] -= float(v)
        elif k == "downside_minus_all_elemental_res":
            d["fire_res"] -= float(v)
            d["cold_res"] -= float(v)
            d["light_res"] -= float(v)
        elif k == "downside_damage_bypasses_es_pct":
            d["damage_bypasses_es_pct"] += float(v)
        elif k == "downside_slower_es_recharge_start":
            d["slower_es_recharge_start"] += float(v)
        elif k == "downside_reduced_energy_shield_recharge_rate":
            d["es_recharge_rate"] -= float(v)
        elif k == "downside_reduced_life_regeneration_rate":
            d["inc_life_regen_rate"] -= float(v)
        elif k == "downside_deflect_dr_penalty":
            d["deflect_prevent_pct"] -= float(v)
        elif k == "more_max_light_dmg":
            d["more_max_light"] += float(v)
            d["more_max_light_dmg"] += float(v)
        elif k == "downside_ms_penalty_inc":
            d["ms_penalty_inc"] += float(v)
        elif k == "downside_reduced_skill_effect_duration":
            d["skill_dur_inc"] -= float(v)
        elif k == "downside_less_spirit":
            d["less_spirit"] += float(v)
        elif k == "downside_reduced_freeze_duration":
            if nm != "Warm the Heart":
                d["freeze_dur_inc"] -= float(v)
        elif k in ("killer_instinct", "barbaric_strength"):
            continue
        elif not k.startswith("downside_"):
            d[k] += float(v)

    # Fine-grained combat-conditional & slot-local refinements so the dynamic time-stepped combat sim
    # never conflates conditional/slot-local modifiers with unconditional global pools.
    for raw in node.get("stats", ()):
        for clause in tp.split_stat_clauses(str(raw)):
            low = clause.lower()
            if "buried blade" in low or "totem" in low:
                continue
            if "per 12 item evasion on equipped body armour" in low:
                d["spectral_ward"] = 1.0
            elif "while not on low mana" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased attack speed", low):
                    val = float(m.group(1))
                    d["attack_speed"] -= val
                    d["as_not_low_mana"] += val
                if m := re.search(r"(\d+(?:\.\d+)?)% increased mana regeneration rate", low):
                    val = float(m.group(1))
                    if "mreg_not_low_mana" not in pn.flat_stats:
                        d["mana_regen_pct"] -= val
                        d["mreg_not_low_mana"] += val
            elif "if you've used a mana flask in the past 8 seconds" in low:
                if "mreg_used_mflask_8s" not in pn.flat_stats and (
                    m := re.search(r"(\d+(?:\.\d+)?)% increased mana (?:recovery|regeneration) rate", low)
                ):
                    val = float(m.group(1))
                    d["flask_mana_rec_inc"] = max(0.0, d["flask_mana_rec_inc"] - val)
                    d["mreg_used_mflask_8s"] += val
            elif (
                "if you've hit an enemy recently" in low or "if you have hit an enemy recently" in low
            ) and "evasion" in low:
                if (
                    "evasion_if_hit_recently" not in pn.flat_stats
                    and "evasion_if_hit_enemy_recently" not in pn.flat_stats
                    and (m := re.search(r"(\d+(?:\.\d+)?)% increased evasion", low))
                ):
                    val = float(m.group(1))
                    d["evasion_pct"] = max(0.0, d["evasion_pct"] - val)
                    d["ev_hit_recently"] += val
            elif "with ambushing skills" in low and "critical damage bonus" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased critical damage bonus", low):
                    val = float(m.group(1))
                    d["crit_multi"] -= val
                    d["cm_ambush"] += val
            elif m := re.search(r"(\d+(?:\.\d+)?)% increased attack speed per (\d+) dexterity", low):
                rate, step = float(m.group(1)), float(m.group(2))
                d["attack_speed"] -= rate
                d["falcon_technique"] = 1.0
                d["falcon_as_rate"] = rate
                d["falcon_as_step"] = step
                if m_cap := re.search(r"up to (?:a maximum of )?(\d+(?:\.\d+)?)%", low):
                    d["falcon_as_cap"] = float(m_cap.group(1))
            elif "if you've chilled an enemy recently" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased elemental damage", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_ele_chilled_rec"] += val
            elif "if you've shocked an enemy recently" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased elemental damage", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_ele_shocked_rec"] += val
            elif "if you've ignited an enemy recently" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased elemental damage", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_ele_ignited_rec"] += val
            elif (
                "against enemies affected by elemental ailments" in low
                or "with hits against enemies affected by ailments" in low
            ):
                if m := re.search(r"(\d+(?:\.\d+)?)% increased (?:damage|attack damage|elemental damage)", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_hit_vs_ailment"] += val
            elif "against chilled enemies" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased (?:damage|attack damage|elemental damage)", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_hit_vs_chilled"] += val
            elif "against shocked enemies" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased (?:damage|attack damage|elemental damage)", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_hit_vs_shocked"] += val
            elif "against frozen enemies" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased (?:damage|attack damage|elemental damage)", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_hit_vs_frozen"] += val
            elif "against ignited enemies" in low or "against burning enemies" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased (?:damage|attack damage|elemental damage)", low):
                    val = float(m.group(1))
                    d["inc_dmg_with_ailment_cond"] = max(0.0, d["inc_dmg_with_ailment_cond"] - val)
                    d["inc_hit_vs_ignited"] += val
            elif "reduced freeze duration" in low and "on you" not in low:
                if "downside_reduced_freeze_duration" not in pn.flat_stats and (
                    m := re.search(r"(\d+(?:\.\d+)?)% reduced freeze duration", low)
                ):
                    d["freeze_dur_inc"] -= float(m.group(1))
            elif "chill and freeze duration" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased chill and freeze duration", low):
                    val = float(m.group(1))
                    d["ailment_dur_inc"] = max(0.0, d["ailment_dur_inc"] - val)
                    d["chill_dur_inc"] += val
                    d["freeze_dur_inc"] += val
            elif "chill duration" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased chill duration", low):
                    val = float(m.group(1))
                    d["ailment_dur_inc"] = max(0.0, d["ailment_dur_inc"] - val)
                    d["chill_dur_inc"] += val
            elif "magnitude of chill" in low or "chill effect" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased", low):
                    val = float(m.group(1))
                    d["ailment_mag_inc"] = max(0.0, d["ailment_mag_inc"] - val)
                    d["chill_mag"] += val
            elif "freeze duration" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased freeze duration", low):
                    val = float(m.group(1))
                    d["ailment_dur_inc"] = max(0.0, d["ailment_dur_inc"] - val)
                    d["freeze_dur_inc"] += val
            elif "shock duration" in low and "on you" not in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased shock duration", low):
                    val = float(m.group(1))
                    d["ailment_dur_inc"] = max(0.0, d["ailment_dur_inc"] - val)
                    d["shock_dur_inc"] += val
            elif "herald of" not in low and "on you" not in low and "duration of" in low and "shock" in low:
                # e.g. 65248/39752/39050: "10%/15% increased Duration of Ignite, Shock and Chill on Enemies"
                if m := re.search(r"(\d+(?:\.\d+)?)% increased duration of [^\n]*shock", low):
                    val = float(m.group(1))
                    d["ailment_dur_inc"] = max(0.0, d["ailment_dur_inc"] - val)
                    d["shock_dur_inc"] += val
                    if "chill" in low:
                        d["chill_dur_inc"] += val
                    if "ignite" in low:
                        d["ignite_dur_inc"] += val
            elif "magnitude of non-damaging ailments" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased", low):
                    val = float(m.group(1))
                    d["ailment_mag_inc"] = max(0.0, d["ailment_mag_inc"] - val)
                    if "with critical hits" in low:
                        d["shock_mag_crit"] += val
                        d["chill_mag_crit"] += val
                    else:
                        d["shock_mag"] += val
                        d["chill_mag"] += val
            elif "magnitude of shock" in low or "shock effect" in low or "magnitude of elemental ailments" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased", low):
                    val = float(m.group(1))
                    d["ailment_mag_inc"] = max(0.0, d["ailment_mag_inc"] - val)
                    if "with critical hits" in low:
                        d["shock_mag_crit"] += val
                    else:
                        d["shock_mag"] += val
            elif "ignite magnitude" in low or "magnitude of ignite" in low:
                if "ignite_mag_inc" not in pn.flat_stats and (m := re.search(r"(\d+(?:\.\d+)?)% increased", low)):
                    val = float(m.group(1))
                    d["ailment_mag_inc"] = max(0.0, d["ailment_mag_inc"] - val)
                    d["ignite_mag_inc"] += val
            elif (
                "magnitude of ailments you inflict" in low
                and "marked" not in low
                and "non-damaging" not in low
                and "damaging ailments" not in low
            ):
                if m := re.search(r"(\d+(?:\.\d+)?)% increased", low):
                    val = float(m.group(1))
                    d["ailment_mag_inc"] = max(0.0, d["ailment_mag_inc"] - val)
                    d["shock_mag"] += val
                    d["chill_mag"] += val
                    d["ignite_mag_inc"] += val
            elif (
                "herald of" not in low
                and "on you" not in low
                and "on beasts" not in low
                and "against cursed" not in low
                and "against enemies with exposure" not in low
                and "while " not in low
                and "if " not in low
                and (
                    "ailment duration" in low
                    or "duration of elemental ailments" in low
                    or "duration of ailments" in low
                )
            ):
                if (m := re.search(r"(\d+(?:\.\d+)?)% increased (?:elemental )?ailment duration", low)) or (
                    m := re.search(r"(\d+(?:\.\d+)?)% increased duration of (?:elemental )?ailments", low)
                ):
                    val = float(m.group(1))
                    d["ailment_dur_inc"] = max(0.0, d["ailment_dur_inc"] - val)
                    d["chill_dur_inc"] += val
                    d["freeze_dur_inc"] += val
                    d["shock_dur_inc"] += val
            elif "gain 1 glory every 2 seconds" in low:
                d["glorious_anticipation"] = 1.0
            if (
                "poison" not in low
                and "against enemies affected by" not in low
                and (m := re.search(r"recover (\d+(?:\.\d+)?)% of (?:maximum )?mana on kill", low))
            ):
                d["mana_on_kill_pct"] += float(m.group(1))
            if "triggered spells deal" in low and (
                m := re.search(r"triggered spells deal (\d+(?:\.\d+)?)% increased spell damage", low)
            ):
                d["inc_triggered_spell_dmg"] += float(m.group(1))
            if "when you use a chaos skill" in low and (
                m := re.search(r"lose (\d+(?:\.\d+)?)% of maximum life and energy shield", low)
            ):
                d["chaos_skill_self_loss_pct"] += float(m.group(1))
            if (
                "flask_charges_gained" not in pn.flat_stats
                and "flask_charges_gained_inc" not in pn.flat_stats
                and "mana_flask_charges_gained_inc" not in pn.flat_stats
                and "on kill" not in low
                and "high alert" not in low
                and "mana flask" not in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased flask charges gained", low))
            ) or (
                "mana_flask_charges_gained_inc" not in pn.flat_stats
                and "on kill" not in low
                and "high alert" not in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased mana flask charges gained", low))
            ):
                d["flask_charges_gained_inc"] += float(m.group(1))

            # Strict Priority-1 PoE2 1.0 downside & conditional isolation (prevent false global credit!)
            if m := re.search(r"(\d+(?:\.\d+)?)% reduced armour, evasion and energy shield", low):
                val = float(m.group(1))
                d["armour_pct"] -= val
                d["evasion_pct"] -= val
                d["es_pct"] -= val
            if (
                "opening blows have" in low
                and "critical damage bonus" in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased critical damage bonus", low))
            ):
                val = float(m.group(1))
                d["crit_multi"] -= val
                d["opening_blow_crit_multi"] += val
            if (
                "within 2 metres" in low
                and "melee damage" in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased melee damage", low))
            ):
                val = float(m.group(1))
                d["inc_melee"] -= val
                d["inc_melee_within_2m"] += val
            if "if you've been hit recently" in low or "if you have been hit recently" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased attack speed", low):
                    val = float(m.group(1))
                    d["attack_speed"] -= val
                    d["as_been_hit_recently"] += val
                if m := re.search(r"(\d+(?:\.\d+)?)% reduced (?:armour and )?evasion rating", low):
                    d["ev_been_hit_rec"] -= float(m.group(1))
            if (
                "if you haven't been hit recently" in low
                and "evasion rating" in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% reduced (?:armour and )?evasion rating", low))
            ):
                d["ev_not_been_hit_rec"] -= float(m.group(1))
            if ("if you've dodge rolled recently" in low or "if you have dodge rolled recently" in low) and (
                "evasion_if_dodge_rolled_recently" not in pn.flat_stats
                and "evasion_if_hit_recently" not in pn.flat_stats
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased evasion rating", low))
            ):
                d["evasion_pct"] = max(0.0, d["evasion_pct"] - float(m.group(1)))
            # Tree 1.0.0, Unexpected Finesse (31189) and the elemental
            # Amplification notables (e.g. 55708). Never apply these globally.
            if "acc_pct" in pn.flat_stats and (
                m := re.fullmatch(r"(\d+)% increased accuracy rating while moving", low)
            ):
                val = float(m.group(1))
                d["acc_pct"] -= val
                d["acc_while_moving"] += val
            if m := re.fullmatch(r"gain (\d+)% of elemental damage as extra (cold|lightning|fire) damage", low):
                val = float(m.group(1))
                dst = m.group(2)
                if f"gain_ele_as_{dst}" not in pn.flat_stats:
                    d["extra_" + ("light" if dst == "lightning" else dst)] -= val
                    for src in ("cold", "lightning", "fire"):
                        d[f"gain_{src}_as_{dst}"] += val
            if (
                "extra_light" in pn.flat_stats
                and "while on shocked ground" in low
                and (m := re.search(r"gain (\d+(?:\.\d+)?)% of damage as extra lightning", low))
            ):
                d["extra_light"] -= float(m.group(1))
            if (
                "extra_cold" in pn.flat_stats
                and "while on chilled ground" in low
                and (m := re.search(r"gain (\d+(?:\.\d+)?)% of damage as extra cold", low))
            ):
                d["extra_cold"] -= float(m.group(1))
            if (
                "extra_fire" in pn.flat_stats
                and "while on ignited ground" in low
                and (m := re.search(r"gain (\d+(?:\.\d+)?)% of damage as extra fire", low))
            ):
                d["extra_fire"] -= float(m.group(1))
            if (
                pn.has_relevant_stats
                and "empowered attacks" in low
                and (m := re.search(r"gain (\d+(?:\.\d+)?)% of damage as extra (cold|lightning|fire)", low))
                and f"emp_extra_{m.group(2)}" not in pn.flat_stats
            ):
                d[f"emp_extra_{m.group(2)}"] += float(m.group(1))
            if m := re.search(
                r"gain (\d+(?:\.\d+)?)% of (cold|lightning|fire) damage as extra (cold|lightning|fire)", low
            ):
                # Element-to-element gain (Drenched, Ice Storm, Lightning Storm, Climate Change): route to gain_from_type!
                val = float(m.group(1))
                src_el, dst_el = m.group(2), m.group(3)
                target_k = (
                    f"gain_{src_el}_as_{dst_el}_frozen" if "against frozen" in low else f"gain_{src_el}_as_{dst_el}"
                )
                if target_k not in pn.flat_stats:
                    d["extra_cold"] = max(0.0, d["extra_cold"] - val)
                    d[target_k] += val
            if "triggered a skill recently" in low and (m := re.search(r"(\d+(?:\.\d+)?)% increased damage", low)):
                d["inc_dmg_triggered_rec"] += float(m.group(1))
            if "if on low mana" in low and (
                m := re.search(r"penetrates (\d+(?:\.\d+)?)% (cold|fire|lightning) resistance", low)
            ):
                el_key = "light" if m.group(2) == "lightning" else m.group(2)
                val = float(m.group(1))
                d[f"pen_{el_key}"] = max(0.0, d[f"pen_{el_key}"] - val)
                d[f"pen_{el_key}_low_mana"] += val
            if "reduced freeze duration on you" in low and (
                m := re.search(r"(\d+(?:\.\d+)?)% reduced freeze duration on you", low)
            ):
                d["freeze_dur_on_you_red"] += float(m.group(1))
            if (
                "reduced mana regeneration rate while stationary" in low
                and "mana_regen_pct_while_moving" not in pn.flat_stats
            ):
                # Ether Flow: only adjust if legacy parser put +50% static.
                d["mana_regen_pct"] -= 37.5
            if "per 1 item energy shield on equipped boots" in low:
                d["es_pct"] = max(0.0, d["es_pct"] - 2.0)
            if (
                "reduced skill effect duration" in low
                and "downside_reduced_skill_effect_duration" not in pn.flat_stats
                and (m := re.search(r"(\d+(?:\.\d+)?)% reduced skill effect duration", low))
            ):
                d["skill_dur_inc"] -= float(m.group(1))
            if "while you have defiler" in low and (
                m := re.search(r"take -(\d+(?:\.\d+)?) physical damage from hits", low)
            ):
                val = float(m.group(1))
                d["flat_phys_dmg_taken_red"] = max(0.0, d["flat_phys_dmg_taken_red"] - val)
                d["defiler_phys_red"] += val
            if (
                "reduced movement speed" in low
                and "movement speed penalty" not in low
                and "enemies" not in low
                and "hinder" not in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% reduced movement speed", low))
            ):
                d["move_speed"] -= float(m.group(1))
            if (
                "reduced accuracy rating" in low
                and "enemies" not in low
                and "while surrounded" not in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% reduced accuracy rating", low))
            ):
                if "while moving" in low:
                    d["acc_while_moving"] -= float(m.group(1))
                else:
                    d["acc_pct"] -= float(m.group(1))
            if (
                "while sprinting" in low
                and "move_speed_while_sprinting" not in pn.flat_stats
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased movement speed", low))
            ):
                val = float(m.group(1))
                d["move_speed"] = max(0.0, d["move_speed"] - val)
                d["move_speed_while_sprinting"] += val
            low_ws = re.sub(r"\s+", " ", low)
            if (
                "damage is taken from mana before life" in low_ws
                and not ("if you've used a" in low_ws and "flask in the past" in low_ws)
                and d["mom_pct"] == 0.0
                and (m := re.search(r"(\d+(?:\.\d+)?)% of damage is taken from mana before life", low_ws))
            ):
                d["mom_pct"] += float(m.group(1))
            if "increased maximum life, mana and energy shield" in low and (
                m := re.search(r"(\d+(?:\.\d+)?)% increased maximum life, mana and energy shield", low)
            ):
                val = float(m.group(1))
                if d["life_pct"] == 0.0 and d["mana_pct"] == 0.0 and d["es_pct"] == 0.0:
                    d["life_pct"] += val
                    d["mana_pct"] += val
                    d["es_pct"] += val
            if (
                "more maximum lightning damage" in low
                and "more_max_light_dmg" not in pn.flat_stats
                and (m := re.search(r"(\d+(?:\.\d+)?)% more maximum lightning damage", low))
            ):
                d["more_max_light_dmg"] += float(m.group(1))
            if (
                "to intelligence" in low
                and d["int"] == 0.0
                and (m := re.search(r"\+(\d+(?:\.\d+)?) to intelligence\b", low))
            ):
                d["int"] += float(m.group(1))
            if "if you haven't dealt a critical hit recently" in low and (
                m := re.search(r"(\d+(?:\.\d+)?)% increased critical damage bonus", low)
            ):
                val = float(m.group(1))
                d["crit_multi"] -= val
                d["cm_no_crit_recently"] += val
            if "exited your presence recently" in low and (
                m := re.search(r"(\d+(?:\.\d+)?)% increased critical damage bonus", low)
            ):
                d["crit_multi"] -= float(m.group(1))
            if "if you've used a" in low_ws and "flask in the past" in low_ws:
                is_life_flask_only = "used a life flask in the past" in low_ws
                if m := re.search(r"(\d+(?:\.\d+)?)% increased attack speed", low_ws):
                    val = float(m.group(1))
                    d["attack_speed"] -= val
                    if not is_life_flask_only:
                        d["as_used_flask_8s"] += val
                if m := re.search(r"(\d+(?:\.\d+)?)% increased elemental damage", low_ws):
                    val = float(m.group(1))
                    if "with attack" in low_ws:
                        d["inc_ele_attack"] = max(0.0, d["inc_ele_attack"] - val)
                    else:
                        d["inc_ele"] = max(0.0, d["inc_ele"] - val)
                    if not is_life_flask_only:
                        d["inc_ele_atk_used_flask_8s"] += val
                if "damage is taken from mana before life" in low_ws and (
                    m := re.search(r"(\d+(?:\.\d+)?)% of damage is taken from mana before life", low_ws)
                ):
                    val = float(m.group(1))
                    d["mom_pct"] = max(0.0, d["mom_pct"] - val)
                    if not is_life_flask_only:
                        d["mom_used_mflask_8s"] += val
                if "evasion_if_flask_recent" not in pn.flat_stats and (
                    m := re.search(r"(\d+(?:\.\d+)?)% increased evasion rating", low_ws)
                ):
                    d["evasion_pct"] = max(0.0, d["evasion_pct"] - float(m.group(1)))
            if (("consume" in low and "maximum mana" in low) or ("per 100 maximum mana" in low)) and (
                m := re.search(r"(\d+(?:\.\d+)?)%", low)
            ):
                d["mana_pct"] = max(0.0, d["mana_pct"] - float(m.group(1)))
            if (
                "mana_pct" in pn.flat_stats
                and "if you have at least" in low
                and "support gems socketed" in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased maximum mana", low))
            ):
                d["mana_pct"] = max(0.0, d["mana_pct"] - float(m.group(1)))
            if "per 1 item energy shield on equipped helmet" in low:
                d["subterfuge_mask"] = 1.0
            if "per 8 item armour on equipped helmet" in low and "es_pct" in pn.flat_stats:
                d["es_pct"] = max(0.0, d["es_pct"] - 1.0)
            if "against stunned enemies" in low or "against heavy stunned enemies" in low:
                if m := re.search(r"(\d+(?:\.\d+)?)% increased critical damage bonus", low):
                    d["crit_multi"] -= float(m.group(1))
                if m := re.search(r"(\d+(?:\.\d+)?)% increased melee damage", low):
                    d["inc_melee"] -= float(m.group(1))
            if (
                "crit_multi" in pn.flat_stats
                and "while readied" in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased critical damage bonus", low))
            ):
                d["crit_multi"] -= float(m.group(1))
            if "while surrounded" in low and (m := re.search(r"(\d+(?:\.\d+)?)% increased attack speed", low)):
                d["attack_speed"] -= float(m.group(1))
            if (
                "while on low mana" in low
                and "mana cost efficiency" in low
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased mana cost efficiency", low))
            ):
                d["mana_cost_eff"] -= float(m.group(1))
            if (
                "extra_fire" in pn.flat_stats
                and "consuming heat" in low
                and (m := re.search(r"gain (\d+(?:\.\d+)?)% of damage as extra fire", low))
            ):
                d["extra_fire"] -= float(m.group(1))
            if "stun buildup with critical hits" in low and (
                m := re.search(r"(\d+(?:\.\d+)?)% more stun buildup with critical hits", low)
            ):
                d["crit_chance_inc"] -= float(m.group(1))
            if (
                "mana regeneration rate while stationary" in low
                and "increased" in low
                and "mana_regen_pct_while_stationary" not in pn.flat_stats
                and (m := re.search(r"(\d+(?:\.\d+)?)% increased mana regeneration rate while stationary", low))
            ):
                # Stationary-only regen does not apply while dashing/moving (credit 50% conservatively)
                d["mana_regen_pct"] -= 0.5 * float(m.group(1))
            if (
                "chaos_skill_level_bonus" not in pn.flat_stats
                and "level of all chaos skills" in low
                and (m := re.search(r"\+?(\d+) to level of all chaos skills", low))
            ):
                d["skill_level_bonus"] -= float(m.group(1))
                d["chaos_skill_level_bonus"] += float(m.group(1))
            if "used a skill that requires glory in the past 6 seconds" in low and (
                m := re.search(r"penetrates (\d+(?:\.\d+)?)% elemental resistance", low)
            ):
                val = float(m.group(1))
                d["pen_ele"] = max(0.0, d["pen_ele"] - val)
                d["pen_ele_glory_6s"] += val

    return {k: v for k, v in d.items() if abs(v) > 1e-12}


NODE_STATS: dict[str, dict[str, float]] = {nid: parse_node_stats(n, nid) for nid, n in EFF_NODES.items()}
