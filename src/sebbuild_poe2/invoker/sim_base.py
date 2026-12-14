"""
PoE2 1.0 Invoker Dagger v10 — Exact Simulator & Fast Exhaustive Tree Optimizer.
"""

import json
import math
import re
import time
from collections import defaultdict, deque

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.invoker import items_base as dit

TREE_PATH = str(_P.TREE_JSON)
OUT_JSON = str(_P.RESULTS_DIR / "invoker_v10_results.json")

with open(TREE_PATH) as f:
    TREE = json.load(f)
RAW_NODES = TREE["nodes"]


def lua_round(x):
    return math.floor(x + 0.5)


# ===== VERBATIM PoE2 1.0 SHADOW ASSAULT TABLE (parsed directly from Shadow_Assault.txt) =====
def _load_sa_tables():
    with open(str(_P.POE2DB_DIR / "Shadow_Assault.txt")) as f:
        txt = f.read()
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    idx = lines.index("Shades have 20 maximum Life") + 1
    out_s, out_d, out_m = {}, {}, {}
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

WHISPERS_EXTRA_CH = {
    17: 0.46,
    18: 0.47,
    19: 0.48,
    20: 0.49,
    21: 0.50,
    22: 0.51,
    23: 0.52,
    24: 0.53,
    25: 0.54,
}
WHISPERS_MANA = {
    17: 72,
    18: 76,
    19: 80,
    20: 85,
    21: 90,
    22: 94,
    23: 99,
    24: 104,
    25: 110,
}
GRIM_DARK_INC = {
    17: 0.19,
    18: 0.20,
    19: 0.21,
    20: 0.22,
    21: 0.23,
    22: 0.24,
    23: 0.25,
    24: 0.26,
    25: 0.27,
}
CLOAK_GUARD_PER_DARK = {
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
ECLIPSE_DRAIN_BASE = {
    17: 7.6,
    18: 7.5,
    19: 7.4,
    20: 7.3,
    21: 7.2,
    22: 7.1,
    23: 7.0,
    24: 6.9,
    25: 6.8,
}
ECLIPSE_MANA = {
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
# Verbatim PoE2DB Shroud mana by effective level (Shroud has the Melee tag -> scales with +Melee Skill Levels!)
SHROUD_MANA = {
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
}
EE_AD = {17: (2.56, 2.02, 2.29), 18: (2.69, 2.12, 2.40), 19: (2.82, 2.23, 2.52), 20: (2.96, 2.34, 2.65)}
EE_MANA = {17: 29, 18: 32, 19: 36, 20: 39}

# ===== 4 ZERO-RESPEC INVOKER DAGGER ARCHITECTURES =====
ASC_VARIANTS = {
    "blizzard_grace_hinekora": {
        "label": "Invoker Dagger (Blizzard + Sunder + EE + Grace | Hinekora's Sight)",
        "nodes": ["9994", "25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"],
        "solar_amulet": False,
        "use_hinekora": True,
        "uses_grace": True,
        "uses_protect": False,
        "has_blizzard": True,
        "has_thunder": False,
        "has_sunder": True,
        "has_ee": True,
        "uses_cloak": True,
        "uses_clarity2": True,
    },
    "grace_protect_hinekora": {
        "label": "Invoker Dagger (Sunder + EE + Grace + Protect | Hinekora's Sight)",
        "nodes": ["9994", "44357", "63713", "57181", "52448", "23415", "8143", "16100", "65173"],
        "solar_amulet": False,
        "use_hinekora": True,
        "uses_grace": True,
        "uses_protect": True,
        "has_blizzard": False,
        "has_thunder": False,
        "has_sunder": True,
        "has_ee": True,
        "uses_cloak": True,
        "uses_clarity2": True,
    },
    "blizzard_grace_rare": {
        "label": "Invoker Dagger (Blizzard + Sunder + EE + Grace | Rare +3 Amulet)",
        "nodes": ["9994", "25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"],
        "solar_amulet": False,
        "use_hinekora": False,
        "uses_grace": True,
        "uses_protect": False,
        "has_blizzard": True,
        "has_thunder": False,
        "has_sunder": True,
        "has_ee": True,
        "uses_cloak": True,
        "uses_clarity2": True,
    },
    "blizzard_thunder_solar": {
        "label": "Invoker Dagger (Blizzard + Thunder + Sunder + EE | Solar Amulet)",
        "nodes": ["9994", "25434", "23587", "17268", "7621", "44357", "63713", "57181", "52448"],
        "solar_amulet": True,
        "use_hinekora": False,
        "uses_grace": False,
        "uses_protect": False,
        "has_blizzard": True,
        "has_thunder": True,
        "has_sunder": True,
        "has_ee": True,
        "uses_cloak": False,
        "uses_clarity2": False,
    },
}

SPELL_ONLY_BANNED = {
    "Raw Power",
    "Practiced Signs",
    "Pure Power",
    "Arcane Intensity",
    "Volatile Catalyst",
    "Spellblade",
    "Archon",
    "Eldritch Will",
    "Mental Perseverance",
}


def clean_stat(s):
    return re.sub(r"\[(?:[^|\]]+\|)?([^\]]+)\]", r"\1", s).strip()


def parse_node_stats(node):
    d = defaultdict(float)
    nm = node.get("name", "")
    # Note: Do NOT add grantedStrength/Dexterity/Intelligence here — every attribute node's
    # stats[] lines are parsed below (adding both double-counts +5/+10/+25 attr notables!).
    if nm in SPELL_ONLY_BANNED:
        return d
    for raw in node.get("stats", []):
        clean = clean_stat(raw)
        low = clean.lower()
        if any(
            w in low
            for w in (
                "companions ",
                "allies ",
                "minions ",
                "totems ",
                "traps ",
                "hazards ",
                "banners ",
                "banner skills",
            )
        ):
            continue
        if "shade" in low:
            m = re.search(r"(\d+)% increased shade duration", low)
            if m:
                d["shade_dur_inc"] += float(m.group(1))
            m2 = re.search(r"\+(\d+) to shade limit", low)
            if m2:
                d["shade_limit"] += float(m2.group(1))
            continue
        # Spectral Ward: +1 to Maximum Energy Shield per 12 Item Evasion on Equipped Body Armour
        if "per 12 item evasion on equipped body armour" in low:
            d["spectral_ward"] += 1.0
            continue
        # Celestial Concoction
        if "mana regeneration rate also" in low and "flasks" in low:
            d["celestial_concoction"] = 1.0
            continue
        # Mana Cost Efficiency & Increased Mana Cost downsides (exact PoE2 1.0 stats, e.g., Barbaric Strength +10% Cost!)
        m = re.search(r"(\d+)% increased mana cost efficiency$", low)
        if m:
            d["mana_cost_eff"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased mana cost of skills$", low)
        if m:
            d["mana_cost_inc"] += float(m.group(1))
            continue
        # Teachings of the Brotherhood: 40% inc Mana Regen while in Stealth (active 100% during Eclipse!)
        m = re.search(r"(\d+)% increased mana regeneration rate while in stealth", low)
        if m:
            d["stealth_mana_regen"] += float(m.group(1))
            continue
        # Enemies Frozen by you take X% increased Cold Damage (Biting Frost — NEVER unconditional player Cold Damage!)
        m = re.search(r"^enemies frozen by you take (\d+)% increased cold damage$", low)
        if m:
            d["frozen_cold_taken"] += float(m.group(1))
            continue
        # Freeze / Chill duration on enemies (including Biting Frost's 20% reduced Freeze Duration & Shattering's 20% inc Chill Duration)
        m = re.search(r"^(\d+)% reduced freeze duration on enemies$", low)
        if m:
            d["freeze_dur_inc"] -= float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased (chill and )?freeze duration on enemies$", low)
        if m:
            v = float(m.group(1))
            d["freeze_dur_inc"] += v
            if m.group(2):
                d["chill_dur_inc"] += v
            continue
        m = re.search(r"^(\d+)% increased chill duration on enemies$", low)
        if m:
            d["chill_dur_inc"] += float(m.group(1))
            continue
        # Tracked combat-state conditional & complex notables (NEVER folded into unconditional buckets!)
        m = re.search(r"^(\d+)% of damage is taken from mana before life$", low)
        if m:
            d["mom_pct"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased attack speed while not on low mana$", low)
        if m:
            d["as_not_low_mana"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased mana regeneration rate while not on low mana$", low)
        if m:
            d["mreg_not_low_mana"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased damage if you've dealt a critical hit in the past 8 seconds$", low)
        if m:
            d["inc_dmg_crit_8s"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased damage with hits against enemies affected by ailments$", low)
        if m:
            d["inc_hit_vs_ailment"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased elemental damage if you've chilled an enemy recently$", low)
        if m:
            d["inc_ele_chilled_rec"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased elemental damage if you've shocked an enemy recently$", low)
        if m:
            d["inc_ele_shocked_rec"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased elemental damage if you've ignited an enemy recently$", low)
        if m:
            d["inc_ele_ignited_rec"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% chance for flasks you use to not consume charges$", low)
        if m:
            d["flask_no_consume_chance"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased (?:life and )?mana recovery from flasks$", low)
        if m:
            d["flask_mana_rec_inc"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased mana recovery rate if you've used a mana flask in the past 8 seconds$", low)
        if m:
            d["mreg_used_mflask_8s"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased attack speed per (\d+) dexterity, up to a maximum of (\d+)%$", low)
        if m:
            d["falcon_technique"] += 1.0
            d["falcon_as_rate"] = float(m.group(1))
            d["falcon_as_step"] = float(m.group(2))
            d["falcon_as_cap"] += float(m.group(3))
            continue
        m = re.search(r"^(\d+)% increased attack damage while on full life$", low)
        if m:
            d["inc_atk_full_life"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased attack damage while on low life$", low)
        if m:
            d["inc_atk_low_life"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased evasion rating if you have hit an enemy recently$", low)
        if m:
            d["ev_hit_recently"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased blind effect$", low)
        if m:
            d["blind_effect_inc"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased damage with hits against blinded enemies$", low)
        if m:
            d["inc_hit_vs_blinded"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% chance to blind enemies on hit$", low)
        if m:
            d["blind_chance_on_hit"] += float(m.group(1))
            continue
        # Player downsides
        m = re.search(r"^(\d+)% reduced critical hit chance", low)
        if m and "enemies" not in low:
            d["crit_chance_inc"] -= float(m.group(1))
            continue
        m = re.search(r"^(\d+)% reduced armour, evasion and energy shield", low)
        if m:
            v = float(m.group(1))
            d["armour_pct"] -= v
            d["evasion_pct"] -= v
            d["es_pct"] -= v
            continue
        m = re.search(r"^(\d+)% reduced (?:attack|skill) speed", low)
        if m and "enemies" not in low:
            d["attack_speed"] -= float(m.group(1))
            continue
        m = re.search(r"^(\d+)% reduced movement speed(?! penalty)", low)
        if m and "enemies" not in low:
            d["move_speed"] -= float(m.group(1))
            continue
        m = re.search(r"^(\d+)% reduced maximum mana", low)
        if m:
            d["mana_pct"] -= float(m.group(1))
            continue
        if "reduced" in low and "penalty" not in low:
            continue
        # Slot-scoped body/helm defences
        if "from equipped body armour" in low or "from equipped helmet" in low:
            m = re.search(r"(\d+)% increased evasion rating and energy shield from equipped body armour", low)
            if m:
                d["body_ev_inc"] += float(m.group(1))
                d["body_es_inc"] += float(m.group(1))
                continue
            m = re.search(r"(\d+)% increased evasion rating from equipped body armour", low)
            if m:
                d["body_ev_inc"] += float(m.group(1))
                continue
            m = re.search(r"(\d+)% increased energy shield from equipped body armour", low)
            if m:
                d["body_es_inc"] += float(m.group(1))
                continue
            m = re.search(r"(\d+)% increased energy shield from equipped helmet", low)
            if m:
                d["helm_es_inc"] += float(m.group(1))
                continue
            m = re.search(r"(\d+)% increased evasion rating from equipped helmet", low)
            if m:
                d["helm_ev_inc"] += float(m.group(1))
                continue
            continue
        if any(
            w in low
            for w in (
                "while sprinting",
                "on full life",
                "on full energy shield",
                "opening blow",
                "while surrounded",
                "while stationary",
                "while shapeshifted",
                "while on low",
                "while on chilled ground",
                "while on shocked ground",
                "while on ignited ground",
                "while you have a totem",
                "per buried blade in your presence",
                "consumed a frenzy",
                "consumed a power",
                "consumed an endurance",
                "consumed a charge",
                "against frozen",
                "against pinned",
                "against immobilised",
                "against burning",
                "against dazed",
                "against bleeding",
                "against poisoned",
                "against maimed",
                "against enemies with",
                "if you've used",
                "if you haven't",
                "if you have been hit",
                "if you've blocked",
                "if you've killed",
                "if you've stunned",
                "if you've dodged",
                "if you've dodge rolled",
                "if you've consumed",
                "if you've gained",
                "if you've triggered",
                "exited your presence",
                "per enemy",
                "per impale",
                "per stack",
                "per frenzy",
                "per power",
                "per endurance",
                "per rage",
                "for each",
                "after 7 metres",
                "within 2m",
                "further than",
                "with quarterstaves",
                "with maces",
                "with axes",
                "with swords",
                "with spears",
                "with bows",
                "with crossbows",
                "with two handed",
                "with shields",
                "with spells",
                "spell damage",
                "invocation",
                "spell critical",
                "cast speed",
                "projectiles have",
                "arrows gain",
                "unarmed",
                "from equipped",
            )
        ):
            continue

        # Boss-only damage (never leaks into clear!)
        m = re.search(r"(\d+)% increased damage with hits against rare and unique enemies", low)
        if m:
            d["inc_hit_boss"] += float(m.group(1))
            continue
        m = re.search(r"(\d+)% increased critical damage bonus against unique enemies", low)
        if m:
            d["cm_boss"] += float(m.group(1))
            continue

        # Extra damage (anchored to exclude spells/totems/grenades/heat/empowered leaks)
        m = re.search(r"^(?:attacks )?gain (\d+)% of damage as extra cold damage$", low)
        if m:
            d["extra_cold"] += float(m.group(1))
            continue
        m = re.search(r"^(?:attacks )?gain (\d+)% of damage as extra lightning damage$", low)
        if m:
            d["extra_light"] += float(m.group(1))
            continue
        m = re.search(r"^(?:attacks )?gain (\d+)% of damage as extra fire damage$", low)
        if m:
            d["extra_fire"] += float(m.group(1))
            continue
        m = re.search(r"^(?:attacks )?gain (\d+)% of damage as extra chaos damage$", low)
        if m:
            d["extra_chaos"] += float(m.group(1))
            continue
        m = re.search(r"^gain (\d+)% of physical damage as extra chaos damage$", low)
        if m:
            d["extra_phys_chaos"] += float(m.group(1))
            continue

        m = re.search(r"\+(\d+) to maximum darkness", low)
        if m:
            d["max_darkness"] += float(m.group(1))
            continue
        if "while affected by herald of ice" in low:
            m = re.search(r"(\d+)% increased cold damage", low)
            if m:
                d["hoi_inc_cold"] += float(m.group(1))
            continue
        if "while affected by a herald" in low:
            m = re.search(r"(\d+)% increased damage", low)
            if m:
                d["herald_inc_dmg"] += float(m.group(1))
            continue
        if "ambush" in low:
            m = re.search(r"(\d+)% increased (?:attack )?damage with ambushing", low)
            if m:
                d["inc_ambush"] += float(m.group(1))
                continue
            m = re.search(r"(\d+)% increased critical damage bonus (?:with|for) ambushing", low)
            if m:
                d["cm_ambush"] += float(m.group(1))
                continue
            m = re.search(r"(\d+)% increased critical hit chance (?:with|for) ambushing", low)
            if m:
                d["cc_ambush"] += float(m.group(1))
                continue
            continue

        m = re.search(r"\+(\d+) to all attributes", low)
        if m:
            v = float(m.group(1))
            d["str"] += v
            d["dex"] += v
            d["int"] += v
            continue
        m = re.search(r"\+(\d+) to strength and dexterity", low)
        if m:
            v = float(m.group(1))
            d["str"] += v
            d["dex"] += v
            continue
        m = re.search(r"\+(\d+) to dexterity and intelligence", low)
        if m:
            v = float(m.group(1))
            d["dex"] += v
            d["int"] += v
            continue
        m = re.search(r"\+(\d+) to strength and intelligence", low)
        if m:
            v = float(m.group(1))
            d["str"] += v
            d["int"] += v
            continue
        m = re.search(r"\+(\d+) to strength\b", low)
        if m:
            d["str"] += float(m.group(1))
            continue
        m = re.search(r"\+(\d+) to dexterity\b", low)
        if m:
            d["dex"] += float(m.group(1))
            continue
        m = re.search(r"\+(\d+) to intelligence\b", low)
        if m:
            d["int"] += float(m.group(1))
            continue

        m = re.search(
            r"^(\d+)% increased critical hit chance(?: with (?:attacks|melee|daggers|one handed melee weapons))?$", low
        )
        if m:
            d["crit_chance_inc"] += float(m.group(1))
            continue
        m = re.search(
            r"^(\d+)% increased critical damage bonus(?: with (?:attacks|melee|daggers|one handed melee weapons))?$",
            low,
        )
        if m:
            d["crit_multi"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+)% to critical damage bonus$", low)
        if m:
            d["crit_multi"] += float(m.group(1))
            continue

        m = re.search(r"^(\d+)% increased attack speed while dual wielding$", low)
        if m:
            d["attack_speed"] += float(m.group(1))
            continue
        m = re.search(
            r"^(\d+)% increased attack speed(?: with (?:daggers|one handed melee weapons|melee|attacks))?$", low
        )
        if m:
            d["attack_speed"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased skill speed$", low)
        if m:
            d["skill_speed"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased movement speed$", low)
        if m:
            d["move_speed"] += float(m.group(1))
            continue

        m = re.search(r"^(\d+)% increased attack damage while dual wielding$", low)
        if m:
            d["inc_attack"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased (?:attack )?damage with daggers$", low)
        if m:
            d["inc_dagger"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased (?:attack )?damage with one handed melee weapons$", low)
        if m:
            d["inc_melee"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased melee damage$", low)
        if m:
            d["inc_melee"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased attack damage$", low)
        if m:
            d["inc_attack"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased (?:attack )?area damage$", low)
        if m:
            d["inc_area"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased area of effect(?: (?:of|for) attacks)?$", low)
        if m:
            d["inc_aoe"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased projectile damage$", low)
        if m:
            d["inc_proj"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased physical damage$", low)
        if m:
            d["inc_phys"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased elemental damage(?: with attacks)?$", low)
        if m:
            d["inc_ele"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased cold damage$", low)
        if m:
            d["inc_cold"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased lightning damage$", low)
        if m:
            d["inc_light"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased fire damage$", low)
        if m:
            d["inc_fire"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased chaos damage$", low)
        if m:
            d["inc_chaos"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased damage$", low)
        if m:
            d["inc_attack"] += float(m.group(1))
            continue

        m = re.search(r"^(\d+)% increased evasion rating and energy shield$", low)
        if m:
            d["evasion_pct"] += float(m.group(1))
            d["es_pct"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased evasion rating$", low)
        if m:
            d["evasion_pct"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased maximum energy shield$", low)
        if m:
            d["es_pct"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased armour$", low)
        if m:
            d["armour_pct"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+) to maximum life$", low)
        if m:
            d["life_flat"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased maximum life$", low)
        if m:
            d["life_pct"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+) to maximum mana$", low)
        if m:
            d["mana_flat"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased maximum mana$", low)
        if m:
            d["mana_pct"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased mana regeneration rate$", low)
        if m:
            d["mana_regen_pct"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased accuracy rating$", low)
        if m:
            d["acc_pct"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+) to accuracy rating$", low)
        if m:
            d["acc_flat"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+)% to all elemental resistances$", low)
        if m:
            v = float(m.group(1))
            d["fire_res"] += v
            d["cold_res"] += v
            d["light_res"] += v
            continue
        m = re.search(r"^\+(\d+)% to fire resistance$", low)
        if m:
            d["fire_res"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+)% to cold resistance$", low)
        if m:
            d["cold_res"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+)% to lightning resistance$", low)
        if m:
            d["light_res"] += float(m.group(1))
            continue
        m = re.search(r"^\+(\d+)% to chaos resistance$", low)
        if m:
            d["chaos_res"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased magnitude of shock you inflict$", low)
        if m:
            d["shock_mag"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased magnitude of chill you inflict$", low)
        if m:
            d["chill_mag"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased freeze buildup$", low)
        if m:
            d["freeze_buildup_inc"] += float(m.group(1))
            continue
        m = re.search(r"^(\d+)% increased chance to shock$", low)
        if m:
            d["shock_chance_inc"] += float(m.group(1))
            continue
    return dict(d)


def build_monk_graph():
    cls = next(c for c in TREE["classes"] if c["name"] == "Monk")
    cidx = TREE["classes"].index(cls)
    op = cls.get("overridePairs", {})
    ovs = TREE.get("skillOverrides", {})
    eff = {}
    for nid, n in RAW_NODES.items():
        if nid == "root":
            continue
        ns = str(nid)
        if ns in op:
            ov = ovs.get(str(op[ns]), {})
            m = dict(n)
            for k in (
                "name",
                "stats",
                "isNotable",
                "isKeystone",
                "grantedStrength",
                "grantedDexterity",
                "grantedIntelligence",
            ):
                if k in ov:
                    m[k] = ov[k]
            eff[ns] = m
        else:
            eff[ns] = n
    start_id = next(
        nid
        for nid, n in eff.items()
        if (isinstance(n.get("classStartIndex"), list) and cidx in n["classStartIndex"])
        or n.get("classStartIndex") == cidx
    )
    valid = set()
    for nid, n in eff.items():
        if (
            n.get("isMastery")
            or n.get("ascendancyId")
            or n.get("ascendancyName")
            or n.get("isOnlyImage")
            or n.get("isBlighted")
            or n.get("isProxy")
            or n.get("isMultipleChoiceOption")
            or n.get("isAscendancyStart")
            or n.get("isOracleOnly")
            or n.get("oracleOnly")
            or n.get("unlockConstraint")
        ):
            continue
        csi = n.get("classStartIndex")
        if csi is not None and ((isinstance(csi, list) and cidx not in csi) or (isinstance(csi, int) and csi != cidx)):
            continue
        valid.add(nid)
    adj_s = defaultdict(set)
    for nid in valid:
        n = eff[nid]
        nbrs = {str(x) for x in n.get("out", []) + n.get("in", [])}
        for c in n.get("connections", []):
            if isinstance(c, dict) and "to" in c:
                nbrs.add(str(c["to"]))
        for cid in nbrs:
            if cid in valid and cid != nid:
                adj_s[nid].add(cid)
                adj_s[cid].add(nid)
    adj = {k: sorted(v, key=int) for k, v in adj_s.items()}
    return start_id, adj, valid, eff


START_ID, ADJ, VALID, EFF_NODES = build_monk_graph()
NODE_STATS = {nid: parse_node_stats(EFF_NODES[nid]) for nid in VALID}
ATTR_NODES = {nid for nid in VALID if EFF_NODES[nid].get("isGenericAttribute")}
JEWEL_NODES = {nid for nid in VALID if EFF_NODES[nid].get("isJewelSocket")}
MONK_CLS = next(c for c in TREE["classes"] if c["name"] == "Monk")
BASE_STR, BASE_DEX, BASE_INT = MONK_CLS["base_str"], MONK_CLS["base_dex"], MONK_CLS["base_int"]

ASC_STATS = {}
for vk, vc in ASC_VARIANTS.items():
    agg = defaultdict(float)
    for nid in vc["nodes"]:
        for k, v in parse_node_stats(RAW_NODES[nid]).items():
            agg[k] += v
    ASC_STATS[vk] = dict(agg)


def _norm_dagger_gear(tier, use_solar, use_hinekora):
    raw = dit.aggregate_dagger_loadout(
        dit.build_dagger_loadout(
            tier=tier,
            use_solar_amulet=use_solar,
            anoint_name="Celestial Concoction",
            use_hinekora=(use_hinekora and tier != "early"),
            ring2_nirvana=(tier != "early"),
        )
    )
    gl = raw["global"]

    def _hand(hd):
        return {
            "phys": 0.5 * (hd["phys_min"] + hd["phys_max"]),
            "cold": 0.5 * (hd["cold_min"] + hd["cold_max"]),
            "fire": 0.0,
            "light": 0.0,
            "aps": hd["aps"],
            "local_crit": hd["crit_chance"] / 100.0,
            "lunaris_boost": raw["has_lunaris_ambush"],
        }

    return {
        "mh": _hand(raw["mh_local"]),
        "oh": _hand(raw["oh_local"]),
        "plus_melee": int(gl.get("melee_gem_lv", 0)),
        "strike_gem_lv": int(gl.get("strike_gem_lv", 0)),
        "sa_prism_lv": int(gl.get("sa_prism_lv", 0)),
        "inev_crit": bool(gl.get("inevitable_attack_crits", 0.0) > 0),
        "flat_str": int(gl.get("str", 0)),
        "flat_dex": int(gl.get("dex", 0)),
        "flat_int": int(gl.get("int", 0)),
        "flat_life": float(gl.get("flat_life", 0.0)),
        "flat_mana": float(gl.get("flat_mana", 0.0)),
        "flat_spirit": int(gl.get("spirit", 0)),
        "flat_acc": float(gl.get("global_flat_acc", 0.0)) + float(raw.get("weapon_accuracy", 0.0)),
        "flat_ar": float(raw["gear_local_armour"]),
        "flat_ev": float(raw["gear_local_evasion"]) + float(gl.get("global_flat_ev", 0.0)),
        "flat_es": float(raw["gear_local_es"]) + float(gl.get("global_flat_es", 0.0)),
        "body_ev": round(raw["body_local_evasion"]),
        "body_es": round(raw["body_local_es"]),
        "helm_es": float(raw["helm_local_es"]),
        "gear_es_pct": float(gl.get("inc_es", 0.0)),
        "fire_res": int(gl.get("fire_res", 0)),
        "cold_res": int(gl.get("cold_res", 0)),
        "light_res": int(gl.get("light_res", 0)),
        "chaos_res": int(gl.get("chaos_res", 0)),
        "glob_phys": 0.5 * (float(gl.get("flat_phys_min", 0.0)) + float(gl.get("flat_phys_max", 0.0))),
        "inc_as": float(gl.get("inc_as", 0.0)),
        "inc_crit": float(gl.get("inc_crit", 0.0)),
        "crit_dmg": float(gl.get("inc_crit_dmg", 0.0)),
        "inc_ms": float(gl.get("inc_ms", 0.0)),
        "ms_pen": float(raw.get("gear_ms_pen", -3.0)),
        "mana_regen_pct": float(gl.get("mana_regen_pct", 0.0)),
        "phys_mana_leech": float(gl.get("phys_mana_leech", 0.0)),
        "inc_aoe": float(gl.get("inc_aoe", 0.0)),
        "inc_glory_gen": float(gl.get("inc_glory_gen", 0.0)),
        "extra_fire": float(gl.get("extra_fire_all", 0.0)),
        "extra_cold": float(gl.get("extra_cold_all", 0.0)),
        "extra_light": float(gl.get("extra_light_all", 0.0)),
    }


GEAR_CACHE = {}
for _t in ("early", "mid", "late", "chase"):
    for _vk, _vc in ASC_VARIANTS.items():
        GEAR_CACHE[(_t, _vk)] = _norm_dagger_gear(_t, _vc["solar_amulet"], _vc["use_hinekora"])

SA_SUPPORT_PROFILES = {
    "eff2_cc2_vorana_coldatt_rigwald2": {
        "label": "Eff2 + CC2 + Vorana + ColdAtt + Rigwald(WS2)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Cold Attunement", "Rigwald's Ferocity"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.00 * 1.00,  # 0.72x!
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": True,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "red": 1,
        "green": 2,
        "blue": 1,
    },
    "eff2_cc2_vorana_ea2_rigwald2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Rigwald(WS2)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
        ],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.20 * 1.00,  # 0.864x!
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "red": 2,
        "green": 2,
        "blue": 0,
    },
    "eff2_cc2_vorana_coldatt_ea2": {
        "label": "Eff2 + CC2 + Vorana + ColdAtt + EleArm2 (Set I, NO Rigwald)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Cold Attunement", "Elemental Armament II"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.00 * 1.20,  # 0.864x!
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "red": 2,
        "green": 1,
        "blue": 1,
    },
    "eff2_cc2_vorana_coldatt_rapid2": {
        "label": "Eff2 + CC2 + Vorana + ColdAtt + Rapid2 (Set I, NO Rigwald)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Cold Attunement", "Rapid Attacks II"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.00 * 1.00,  # 0.72x!
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "red": 1,
        "green": 2,
        "blue": 1,
    },
    "eff2_cc2_coldatt_rapid2": {
        "label": "Eff2 + CC2 + ColdAtt + Rapid2 (Early 4-Sup: 0 Lineage, Zero-Flask Mana)",
        "supports": ["Efficiency II", "Close Combat II", "Cold Attunement", "Rapid Attacks II"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.00,  # 0.72x!
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": False,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "red": 1,
        "green": 2,
        "blue": 1,
    },
    "eff2_cc2_coldatt_ea2_rapid2": {
        "label": "Eff2 + CC2 + ColdAtt + EleArm2 + Rapid2 (Early/Mid: 0 Lineage)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Cold Attunement",
            "Elemental Armament II",
            "Rapid Attacks II",
        ],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.20 * 1.00,  # 0.864x!
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "red": 2,
        "green": 2,
        "blue": 1,
    },
    "cc2_vorana_ea2_coldatt_rigwald2": {
        "label": "CC2 + Vorana + EleArm2 + ColdAtt + Rigwald(WS2)",
        "supports": [
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Cold Attunement",
            "Rigwald's Ferocity",
        ],
        "cost_mult": 1.20 * 1.00 * 1.20 * 1.00 * 1.00,  # 1.44x!
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": True,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "red": 1,
        "green": 2,
        "blue": 1,
    },
}


def pob2_hit_chance(acc, enemy_ev):
    return max(0.05, min(1.0, (1.25 * acc) / (acc + (enemy_ev * 0.25) ** 0.9)))


def pob2_armour_dr(ar, raw_hit):
    return 0.0 if (ar <= 0 or raw_hit <= 0) else min(0.90, ar / (ar + 10.0 * raw_hit))


def pob2_phys_max_hit(pool, ar):
    if ar <= 0:
        return pool
    raw = (10.0 * pool + math.sqrt(100.0 * pool * pool + 40.0 * ar * pool)) / 20.0
    return min(raw, pool / 0.10)


def eclipse_duration(start_dark, dark_regen_ps, grace=5.0, base_drain=9.3, max_dark=None):
    # Verbatim Eclipse.txt:21-33 + Grim_Bargain.txt:15-16: 80% less Darkness gained (0.20x * 3/s = 0.6/s) during grace & drain!
    dt, t, net = 0.005, grace, dark_regen_ps * 0.20
    dark = float(start_dark) + grace * net
    if max_dark is not None:
        dark = min(float(max_dark), dark)
    while dark > 0.0 and t < 60.0:
        dark -= (base_drain * (1.0 + (t - grace)) - net) * dt
        t += dt
    return round(t, 3)


def eval_invoker_build(
    node_ids, variant_key, tier, sup_key="eff2_cc2_vorana_coldatt_rigwald2", detailed=False, attr_split_override=None
):
    vc = ASC_VARIANTS[variant_key]
    sp = SA_SUPPORT_PROFILES[sup_key]
    g = GEAR_CACHE[(tier, variant_key)]
    lv = {"early": 75, "mid": 85, "late": 92, "chase": 96}[tier]
    req_jewels = 3 if tier == "chase" else 2
    budget = {"early": 96, "mid": 108, "late": 115, "chase": 119}[tier]

    agg = defaultdict(float, ASC_STATS[variant_key])
    n_attr = n_jewel = 0
    for nid in node_ids:
        if nid in ATTR_NODES:
            n_attr += 1
        if nid in JEWEL_NODES:
            n_jewel += 1
        for k, v in NODE_STATS[nid].items():
            agg[k] += v

    # Enforce exact literal jewel socket count on full trees (no phantom jewels!)
    if len(node_ids) >= budget - 2 and n_jewel < req_jewels:
        return None

    # Global attribute requirements (Wind Dancer capped at Lv14 = 103 Dex, exact same 30% more EV!):
    # Red supports: SA(1: Eff2) + HoI(1: EleArm2) + EE(2: EleArm2, Eff2) + Eclipse(2: Eff2, Glorious Carnage) + Shroud(1: Eff2) + Whispers(1: Eff2) + WB(1: Eff2) = 9 Red -> 45 Str!
    req_s = 5 * (sp["red"] + 8)
    req_d = 103
    req_i = 108 if tier == "early" else 115

    base_s = BASE_STR + int(agg["str"]) + g["flat_str"]
    base_d = BASE_DEX + int(agg["dex"]) + g["flat_dex"]
    base_i = BASE_INT + int(agg["int"]) + g["flat_int"]
    if attr_split_override is not None:
        ns, nd, ni = attr_split_override
        assert ns + nd + ni == n_attr, f"attr_split_override sum {ns + nd + ni} != n_attr {n_attr}"
        tot_str = base_s + 5 * ns
        tot_dex = base_d + 5 * nd
        tot_int = base_i + 5 * ni
        attr_split = (ns, nd, ni)
        attr_shortfall = 0
        if tot_str < req_s or tot_dex < req_d or tot_int < req_i:
            return None
    else:
        need_s = max(0, math.ceil((req_s - base_s) / 5.0))
        need_d = max(0, math.ceil((req_d - base_d) / 5.0))
        need_i = max(0, math.ceil((req_i - base_i) / 5.0))
        used_a = need_s + need_d + need_i
        attr_shortfall = max(0, used_a - n_attr)
        if attr_shortfall > 0 and len(node_ids) >= budget:
            return None
        rem_a = max(0, n_attr - used_a)
        ex_d = rem_a // 2
        ex_i = rem_a - ex_d
        tot_str = base_s + 5 * min(n_attr, need_s)
        tot_dex = base_d + 5 * (need_d + ex_d) if attr_shortfall == 0 else base_d + 5 * (max(0, n_attr - need_s) // 2)
        tot_int = (
            base_i + 5 * (need_i + ex_i)
            if attr_shortfall == 0
            else base_i + 5 * (max(0, n_attr - need_s) - max(0, n_attr - need_s) // 2)
        )
        attr_split = (need_s, need_d + ex_d, need_i + ex_i)

    # === SPIRIT ===
    spirit_avail = (100 + (g["body_ev"] // 20) + (g["body_es"] // 8)) if vc["uses_grace"] else (100 + g["flat_spirit"])
    # Host-grouped PoE2 Spirit (strict stage realism: Dialla's Desire ONLY in Chase, NOT in Late!):
    #   Late:  Grim Bargain (60 Sp, Lv20, 20Q) + HoI (30) + Ghost Dance 20Q+Clarity II (42) + Wind Dancer (30) + Cloak (60) = 222/227 Sp!
    #   Chase: Grim Bargain (60 * 0.90 Dialla = 54 Sp, Lv22, 25Q) + HoI (30) + GD+Clarity (42) + WD (30) + Cloak (60) = 216/243 Sp!
    has_dialla = tier == "chase"
    uses_cloak_tier = vc["uses_cloak"] and (tier != "early")
    grim_sp = 54 if has_dialla else 60
    gd_host_sp = int(lua_round((30 + (20 if vc["uses_clarity2"] else 0)) / 1.20))
    spirit_used = grim_sp + 30 + gd_host_sp + 30 + (60 if uses_cloak_tier else 0)
    if spirit_used > spirit_avail:
        return None

    # === DEFENSES ===
    base_life = 28 + 12 * lv + 2 * tot_str + g["flat_life"] + agg["life_flat"]
    life = int(lua_round(base_life * (1.0 + agg["life_pct"] / 100.0)))
    base_mana = 34 + 4 * lv + 2 * tot_int + g["flat_mana"] + agg["mana_flat"]
    mana = int(lua_round(base_mana * (1.0 + agg["mana_pct"] / 100.0)))

    # Energy Shield (exact literal jewels already inside g["gear_es_pct"]! + Spectral Ward!)
    spec_ward_es = (g["body_ev"] / 12.0) if agg["spectral_ward"] > 0 else 0.0
    es_glob = agg["es_pct"] + g["gear_es_pct"]
    body_es = g["body_es"] * (1.0 + (es_glob + agg["body_es_inc"]) / 100.0)
    helm_es = g["helm_es"] * (1.0 + (es_glob + agg["helm_es_inc"]) / 100.0)
    other_es = (g["flat_es"] - g["body_es"] - g["helm_es"] + spec_ward_es) * (1.0 + es_glob / 100.0)
    es = int(lua_round(body_es + helm_es + other_es))

    # Evasion (includes Hinekora's +850/+920 flat EV!)
    ev_glob = agg["evasion_pct"]
    body_ev = g["body_ev"] * (1.0 + (ev_glob + agg["body_ev_inc"]) / 100.0)
    other_ev = (g["flat_ev"] - g["body_ev"]) * (1.0 + ev_glob / 100.0)
    ev_less = 0.75 if vc["uses_protect"] else 1.0
    ev_static = int(lua_round((body_ev + other_ev) * ev_less))
    ev_wd3 = int(lua_round(ev_static * 1.30))

    # Effective Armour (Protect me from Harm = Armour + Evasion)
    eff_ar_static = g["flat_ar"] * (1.0 + agg["armour_pct"] / 100.0) + (ev_static if vc["uses_protect"] else 0.0)
    eff_ar_wd3 = g["flat_ar"] * (1.0 + agg["armour_pct"] / 100.0) + (ev_wd3 if vc["uses_protect"] else 0.0)

    # PoE2 1.0 net campaign resistance penalty (-40% = -60% base + 20% permanent campaign quest rewards, matching duelist_v3_sim & BUILD_PRINCIPLES!)
    f_res = min(75, g["fire_res"] + int(agg["fire_res"]) - 40)
    c_res = min(75, g["cold_res"] + int(agg["cold_res"]) - 40)
    l_res = min(75, g["light_res"] + int(agg["light_res"]) - 40)
    ch_res = min(75, g["chaos_res"] + int(agg["chaos_res"]))
    min_ch_req = 70 if tier == "early" else 75
    if min(f_res, c_res, l_res) < 75 or ch_res < min_ch_req:
        return None

    pool = life + es
    phys_mh_static = int(lua_round(pob2_phys_max_hit(pool, eff_ar_static)))
    phys_mh_wd3 = int(lua_round(pob2_phys_max_hit(pool, eff_ar_wd3)))
    ele_mh = int(lua_round(pool / max(0.10, 1.0 - min(f_res, c_res, l_res) / 100.0)))
    # PoE2 1.0 rule: Chaos damage deals 2x damage to Energy Shield -> Pool_Chaos = Life + ES/2!
    chaos_mh = int(lua_round((life + es / 2.0) / max(0.10, 1.0 - ch_res / 100.0)))

    enemy_acc = 1250.0
    ev_c_static = min(0.95, max(0.0, 1.0 - (1.25 * enemy_acc) / (enemy_acc + (ev_static * 0.25) ** 0.9)))
    ev_c_wd3 = min(0.95, max(0.0, 1.0 - (1.25 * enemy_acc) / (enemy_acc + (ev_wd3 * 0.25) ** 0.9)))
    pdr_3k = pob2_armour_dr(eff_ar_static, 3000.0)
    ehp_static = int(lua_round(pool / max(0.05, (1.0 - ev_c_static) * (1.0 - pdr_3k))))
    ehp_wd3 = int(lua_round(pool / max(0.05, (1.0 - ev_c_wd3) * (1.0 - pob2_armour_dr(eff_ar_wd3, 3000.0)))))

    # === OFFENSE ===
    acc = (6 * lv + 6 * tot_dex + g["flat_acc"] + agg["acc_flat"]) * (1.0 + agg["acc_pct"] / 100.0)
    hit_chance = pob2_hit_chance(acc, 980.0)

    mh, oh = g["mh"], g["oh"]
    sa_base_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    # Shadow Assault has BOTH Melee & Strike tags -> +Melee (daggers+gloves+amulet) + Strike (Jiquani Soul Core) + Prism!
    sa_lv = sa_base_lv + g["plus_melee"] + g["strike_gem_lv"] + g["sa_prism_lv"]
    sa_s_ad = SA_STRIKE_AD[min(sa_lv, max(SA_STRIKE_AD))]
    sa_d_ad = SA_DASH_AD[min(sa_lv, max(SA_DASH_AD))]
    sa_base_mana = SA_MANA[min(sa_lv, max(SA_MANA))]

    # Exact gem parity with XML across all 4 Endgame tiers:
    nonmelee_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    ee_gem_lv = min(20, nonmelee_lv)
    shroud_eff_lv = min(20, nonmelee_lv) + g["plus_melee"]
    grim_lv = nonmelee_lv + (1 if has_dialla else 0)
    grim_q = 25 if has_dialla else 20
    whisp_ch = WHISPERS_EXTRA_CH[nonmelee_lv] + 0.10
    max_dark = 30 + int(agg["max_darkness"])
    grim_dark_inc = GRIM_DARK_INC[grim_lv] + 0.0025 * grim_q
    eff_dark = max_dark * (1.0 + grim_dark_inc)
    dark_more = 1.0 + 0.02 * eff_dark
    cloak_guard = int(lua_round(eff_dark * CLOAK_GUARD_PER_DARK[nonmelee_lv])) if uses_cloak_tier else 0
    shades_total = 3 + int(agg["shade_limit"])

    as_inc = (agg["attack_speed"] + agg["skill_speed"] + g["inc_as"]) / 100.0
    as_sup = 0.20 if sp["rapid2"] else (-0.10 if sp["rigwald2"] else 0.0)
    base_aps_no_sa_sup = 0.5 * (mh["aps"] + oh["aps"]) * (1.0 + as_inc)
    avg_aps = 0.5 * (mh["aps"] + oh["aps"]) * (1.0 + as_inc + as_sup)
    sa_strike_aps = avg_aps * 1.10
    sa_dash_aps = avg_aps * 0.90
    cast_spd = 1.0 + agg["skill_speed"] / 100.0

    inev = g["inev_crit"]
    crit_inc_base = 1.0 + (agg["crit_chance_inc"] + g["inc_crit"]) / 100.0
    crit_inc_amb = crit_inc_base + agg["cc_ambush"] / 100.0
    # Verbatim Grim_Bargain.txt:20: +(0-20)% (20Q) / +25% (25Q Dialla) increased Critical Hit Chance while below maximum Darkness!
    grim_crit_inc_bonus = grim_q / 100.0
    lcrit = mh["local_crit"]

    def get_crit(cw=0, amb=False, below_max_dark=False):
        cinc = (crit_inc_amb if amb else crit_inc_base) + (grim_crit_inc_bonus if below_max_dark else 0.0)
        return min(1.0, lcrit * cinc + 0.01 * min(10, cw))

    crit_0 = get_crit(0, False, False)
    crit_10_amb = get_crit(10, True, False)
    crit_10_amb_dark = get_crit(10, True, True)

    # Anoint = Celestial Concoction (no extra CDB from anoint!)
    cm_base = 1.0 + 1.0 * (1.0 + (agg["crit_multi"] + g["crit_dmg"]) / 100.0)
    cm_boss_amb = 1.0 + 1.0 * (1.0 + (agg["crit_multi"] + agg["cm_ambush"] + agg["cm_boss"] + g["crit_dmg"]) / 100.0)
    cm_boss_non = 1.0 + 1.0 * (1.0 + (agg["crit_multi"] + agg["cm_boss"] + g["crit_dmg"]) / 100.0)

    inc_gen_clear = (
        agg["inc_attack"] + agg["inc_melee"] + agg["inc_dagger"] + agg["inc_area"] + agg["herald_inc_dmg"]
    ) / 100.0
    inc_gen_boss = inc_gen_clear + agg["inc_hit_boss"] / 100.0
    inc_amb = inc_gen_boss + agg["inc_ambush"] / 100.0
    inc_phys = agg["inc_phys"] / 100.0
    inc_ele = agg["inc_ele"] / 100.0
    inc_fire = inc_ele + agg["inc_fire"] / 100.0
    inc_cold = inc_ele + agg["inc_cold"] / 100.0 + agg["hoi_inc_cold"] / 100.0
    inc_light = inc_ele + agg["inc_light"] / 100.0
    inc_chaos = agg["inc_chaos"] / 100.0

    ex_cold = (agg["extra_cold"] + g["extra_cold"]) / 100.0 + (0.25 if sp["cold_att"] else 0.0)
    ex_light = (agg["extra_light"] + g["extra_light"]) / 100.0
    ex_fire = (agg["extra_fire"] + g["extra_fire"]) / 100.0
    ex_chaos = agg["extra_chaos"] / 100.0
    ex_p_ch = agg["extra_phys_chaos"] / 100.0

    more_rig = 1.30 if sp["rigwald2"] else 1.0
    more_cc_b = 1.30 if sp["cc2"] else 1.0
    more_cc_c = 1.15 if sp["cc2"] else 1.0
    more_iso = 1.25 if sp["vorana"] else 1.0
    more_ea = 1.25 if sp["ea2"] else 1.0
    more_fl = 0.50 if sp["cold_att"] else 1.0

    shock_val = 0.20 * (1.0 + agg["shock_mag"] / 100.0)
    boss_shock_mult = 1.0 + shock_val * (0.65 if vc["has_thunder"] else 0.35)
    mon_pdr, mon_ele, mon_ch = 0.12, 0.50, 0.30

    def hand_dmg(
        h,
        ad,
        cw,
        inc_g,
        more_g,
        cmult,
        extra_ch_add,
        amb=False,
        taken_mult=1.0,
        below_max_dark=False,
        return_split=False,
    ):
        bp = (h["phys"] + g["glob_phys"]) * ad
        bc = h["cold"] * ad
        if amb and h["lunaris_boost"]:
            c_phys, c_cold = 0.0, bc + bp
        else:
            c_phys, c_cold = bp, bc
        btot = bp + bc
        dp = c_phys * (1.0 + inc_g + inc_phys) * more_g
        df = (btot * ex_fire) * (1.0 + inc_g + inc_fire) * more_g * more_ea * more_fl
        dc = (c_cold + btot * ex_cold) * (1.0 + inc_g + inc_cold) * more_g * more_ea
        dl = (btot * ex_light) * (1.0 + inc_g + inc_light) * more_g * more_ea * more_fl
        dch = (btot * (ex_chaos + extra_ch_add) + bp * ex_p_ch) * (1.0 + inc_g + inc_chaos) * more_g

        m_p = (1.0 - mon_pdr) * taken_mult
        m_en = (1.0 - mon_ele) * taken_mult
        m_ec = (1.0 - (0.0 if vc["has_sunder"] else mon_ele)) * taken_mult
        m_ch = (1.0 - mon_ch) * taken_mult
        cc = get_crit(cw, amb, below_max_dark)
        if inev and cc > 0.0:
            eff_cm = 1.0 + (cmult - 1.0) * (2.0 * cc / (1.0 + cc))
            p_out = hit_chance * (dp * m_p) * eff_cm
            o_out = hit_chance * ((df + dc + dl) * m_ec + dch * m_ch) * eff_cm
            return (p_out + o_out, p_out) if return_split else (p_out + o_out)
        p_out = hit_chance * (dp * m_p) * ((1.0 - cc) + cc * cmult)
        e_nc = (df + dc + dl) * m_en + dch * m_ch
        e_cr = ((df + dc + dl) * m_ec + dch * m_ch) * cmult
        o_out = hit_chance * ((1.0 - cc) * e_nc + cc * e_cr)
        return (p_out + o_out, p_out) if return_split else (p_out + o_out)

    def ee_hit_dmg(cw, is_boss=True, taken_mult=1.0, below_max_dark=False):
        ad_f, ad_c, ad_l = EE_AD[ee_gem_lv]
        inc_ee = (
            agg["inc_attack"] + agg["inc_dagger"] + agg["herald_inc_dmg"] + (agg["inc_hit_boss"] if is_boss else 0.0)
        ) / 100.0
        inc_a = agg["inc_area"] / 100.0
        inc_pr = agg["inc_proj"] / 100.0
        ee_more = 1.25  # Elemental Armament II linked on EE
        ee_c = (agg["extra_cold"] + g["extra_cold"]) / 100.0
        ee_l = (agg["extra_light"] + g["extra_light"]) / 100.0
        ee_f = (agg["extra_fire"] + g["extra_fire"]) / 100.0
        ee_ch = agg["extra_chaos"] / 100.0
        cm_ee = cm_boss_non if is_boss else cm_base
        cc = get_crit(cw, False, below_max_dark)
        m_en = (1.0 - mon_ele) * taken_mult
        m_ec = (1.0 - (0.0 if vc["has_sunder"] else mon_ele)) * taken_mult
        m_ch = (1.0 - mon_ch) * taken_mult

        def sub(ad, conv, area=False, proj=False):
            bp = (mh["phys"] + g["glob_phys"]) * ad
            bc = mh["cold"] * ad
            bf = bp if conv == "fire" else 0.0
            bl = bp if conv == "light" else 0.0
            if conv == "cold":
                bc += bp
            btot = bf + bc + bl
            ig = inc_ee + (inc_a if area else 0.0) + (inc_pr if proj else 0.0)
            df = (bf + btot * ee_f) * (1.0 + ig + inc_fire) * ee_more
            dc = (bc + btot * ee_c) * (1.0 + ig + inc_cold) * ee_more
            dl = (bl + btot * ee_l) * (1.0 + ig + inc_light) * ee_more
            dch = (btot * ee_ch) * (1.0 + ig + inc_chaos)
            if inev and cc > 0.0:
                eff_cm = 1.0 + (cm_ee - 1.0) * (2.0 * cc / (1.0 + cc))
                return hit_chance * ((df + dc + dl) * m_ec + dch * m_ch) * eff_cm
            nc = (df + dc + dl) * m_en + dch * m_ch
            cr = ((df + dc + dl) * m_ec + dch * m_ch) * cm_ee
            return hit_chance * ((1.0 - cc) * nc + cc * cr)

        tot_att = float(tot_str + tot_dex + tot_int)
        return (
            (tot_str / tot_att) * sub(ad_f, "fire", area=True)
            + (tot_int / tot_att) * sub(ad_c, "cold", proj=True)
            + (tot_dex / tot_att) * sub(ad_l, "light")
        )

    # EE Cooldown: 0.25s base (linked Efficiency II + Elemental Armament II; zero CDR2 130% mana penalty -> cleaner mana & 4 procs/s max!)
    ee_cd = 0.25

    # 1. Unconditional Clear DPS (persistent 7.2s Shades = 6.0s base per Ambushing.txt * 1.20 from 20Q Shadow Assault per Shadow_Assault.txt:29!)
    shade_dur = 6.0 * 1.20  # 7.2s at 20Q Shadow Assault (Ambushing.txt + Shadow_Assault.txt:29)
    mg_clr = more_cc_c * more_rig
    s1_c = 2.0 * hand_dmg(mh, sa_s_ad, 0, inc_gen_clear, mg_clr, cm_base, 0.0, False, 1.0)
    s2_c = hand_dmg(mh, sa_s_ad, 0, inc_gen_clear, mg_clr, cm_base, 0.0, False, 1.0)
    d1_c = 2.0 * hand_dmg(mh, sa_d_ad, 0, inc_gen_clear, mg_clr, cm_base, 0.0, False, 1.0)
    t_seq = 2.0 / sa_strike_aps + 1.0 / sa_dash_aps
    clear_shades = min(shades_total, max(1, int(shade_dur / max(0.1, t_seq))))
    p1 = hit_chance * (1.0 if inev else crit_0)
    p2 = 1.0 - (1.0 - p1) ** 2
    ee_clr_p = min(t_seq / ee_cd, 2.0 * p2 + p1)
    clear_dps = (s1_c + s2_c + s1_c + clear_shades * d1_c + ee_clr_p * ee_hit_dmg(0, False, 1.0)) / t_seq

    # 2. SINGLE CONTINUOUS MULTI-CYCLE DISCRETE-EVENT BOSS TIMELINE!
    #    - Persistent 7.2s Shades (6.0s base Ambushing.txt * 1.20 from 20Q Shadow_Assault.txt:29); durations PAUSED during Eclipse (Eclipse.txt:20)!
    #    - Shroud spawns a Shade (Shroud.txt:18), uses 2-charge 12.5s CD (9s / (1.20*0.60) for 20Q+SW2), and 80% of non-SA-support base APS!
    #    - Shroud Ambush expends ALL current Darkness (Ambushing.txt:15, Keywords.txt:7421)!
    #    - Eclipse Glory ONLY credits ACTUAL Darkness gained up to max_dark (Eclipse.txt:24)!
    #    - Shade Dash hits inflict Critical Weakness per dual-wielding Shade hit (Shadow_Assault.txt:41-51)!
    #    - Continuous probabilistic EE cooldown (never reset between phases; failed triggers leave CD free!)
    #    - Exact Eclipse expiration advance to ecl_end_t + exact completed-cycle snapshots for steady-state DPS & Mana!
    #    - Exact expiry-split ZERO-FLASK Early Mana Leech (Keywords.txt:412-422: 40k cap, Phys ratio, 90% boss leech res, 1.0s single-instance!)
    ecl_dur = eclipse_duration(
        max_dark, 3.0, grace=5.0, base_drain=ECLIPSE_DRAIN_BASE[nonmelee_lv] + 2.0, max_dark=max_dark
    )
    glory_gen_mult = 1.0 + g.get("inc_glory_gen", 0.0) / 100.0
    whisp_cd = 6.0 / 1.40
    shroud_cd = 9.0 / (
        1.20 * 0.60
    )  # Exact 12.5s recovery for 20Q Shroud (+20% CDR) + Second Wind II (40% less CDR, 2 charges)!
    t_whisp = 0.80 / cast_spd
    t_ecl_cast = 0.75 / cast_spd
    t_shroud = 1.0 / max(
        0.5, 0.80 * base_aps_no_sa_sup
    )  # Verbatim Shroud.txt: 80% of base Attack Speed (no SA-only supports!)
    dt_s = 1.0 / sa_strike_aps
    dt_d = 1.0 / sa_dash_aps
    mg_boss = more_cc_b * more_iso * more_rig

    cost_div = 1.0 + agg["mana_cost_eff"] / 100.0
    sa_cost = (sa_base_mana * sp["cost_mult"]) / cost_div
    ee_cost = (EE_MANA[ee_gem_lv] * 0.60 * 1.20) / cost_div
    whisp_one_cost = (WHISPERS_MANA[nonmelee_lv] * 0.60 * 1.30) / cost_div
    shroud_base_mana = SHROUD_MANA[min(shroud_eff_lv, max(SHROUD_MANA))]
    shroud_one_cost = (shroud_base_mana * 0.60 * 1.20 * 1.50) / cost_div
    ecl_one_cost = (ECLIPSE_MANA[nonmelee_lv] * 0.60) / cost_div

    clarity_reg = 50.0 if vc["uses_clarity2"] else 0.0
    tot_mreg_pct = g["mana_regen_pct"] + agg["mana_regen_pct"] + clarity_reg
    tot_mreg_ecl = tot_mreg_pct + agg["stealth_mana_regen"]
    base_reg_norm = (0.04 * mana) * (1.0 + tot_mreg_pct / 100.0)
    base_reg_ecl = (0.04 * mana) * (1.0 + tot_mreg_ecl / 100.0)
    lav_norm = (33.3 * (1.0 + tot_mreg_pct / 100.0)) if tier != "early" else 0.0
    lav_ecl = (33.3 * (1.0 + tot_mreg_ecl / 100.0)) if tier != "early" else 0.0
    m_leech_pct = g.get("phys_mana_leech", 0.0)

    def _ee_try_trigger(now_t: float, p_crit_event: float, active_cds: list) -> float:
        active_cds[:] = [(exp_t, pm) for exp_t, pm in active_cds if exp_t > now_t + 1e-9]
        unavail = min(1.0, sum(pm for _, pm in active_cds))
        p_avail = max(0.0, 1.0 - unavail)
        p_fired = p_avail * p_crit_event
        if p_fired > 1e-9:
            active_cds.append((now_t + ee_cd, p_fired))
        return p_fired

    def _mana_leech_rate(tot_hit: float, phys_hit: float) -> float:
        if m_leech_pct <= 0.0 or tot_hit <= 1e-6 or phys_hit <= 1e-6:
            return 0.0
        capped_phys = min(40000.0, tot_hit) * (phys_hit / tot_hit)
        return capped_phys * (m_leech_pct / 100.0) * 0.10

    # Continuous multi-cycle simulation state
    t_now = 0.0
    cum_dmg = 0.0
    ttk_5m = ttk_22m = None
    shades_exp = []  # Active Shade expiry timestamps (each lasts 7.2s at 20Q; paused during Eclipse!)
    cw_events = []  # (expiry_t, stacks)
    ee_cds = []  # Continuous EE cooldown tracker across ALL phases!
    glory = 100.0  # Enter boss with full 100 Eclipse Glory
    dark = float(max_dark)
    in_eclipse = False
    ecl_start_t = 0.0
    ecl_end_t = 0.0
    next_whisp_t = 0.0
    shroud_charges = 2
    shroud_rec_at = 1e9
    whisp_charges = 0
    shroud_amb_ready = False
    combo_step = 0

    # Phase accumulators — discard warm-up cycles to eliminate opener banked-charge bias; full detailed runs measure 25 steady cycles (fast scoring uses 3+5 for identical ranking 4x faster!)
    WARMUP_CYCLES, STEADY_CYCLES = (5, 25) if detailed else (3, 5)
    ecl_cycles = 0
    norm_cycles = 0
    ss_ecl_cycles = 0
    ss_norm_cycles = 0
    ss_ecl_time = 0.0
    ss_norm_time = 0.0
    ss_ecl_dmg = 0.0
    ss_norm_dmg = 0.0
    ss_ecl_mana = 0.0
    ss_norm_mana = 0.0
    ss_ee_ecl = 0.0
    ss_ee_norm = 0.0
    ss_ecl_durs = []
    ss_recharge_durs = []
    ecl_first_dmg = 0.0
    ecl_first_dur = ecl_dur
    ecl_first_recorded = False
    ecl_cur_dmg = 0.0
    ecl_cur_dur = ecl_dur
    ecl_start_dark = float(max_dark)
    norm_start_t = 0.0
    in_steady = False
    snap_complete = None  # Exact integer completed steady-state (Eclipse + Recharge) cycle snapshot!

    # Exact expiry-split time-resolved Mana pool (ZERO-FLASK for Early; Lavianga for Mid/Late/Chase!)
    mana_cur = float(mana)
    min_mana_pool = float(mana)
    active_m_leeches = []  # (expire_t, rate_per_s)
    ss_m_leech_ecl = 0.0
    ss_m_leech_norm = 0.0

    def _update_shroud_charges(now_t: float):
        nonlocal shroud_charges, shroud_rec_at
        while shroud_charges < 2 and now_t >= shroud_rec_at - 1e-9:
            shroud_charges += 1
            if shroud_charges < 2:
                shroud_rec_at += shroud_cd
            else:
                shroud_rec_at = 1e9

    def _gain_dark_and_glory(raw_dark: float):
        nonlocal dark, glory
        if raw_dark <= 0.0:
            return
        # Verbatim Eclipse.txt:24: generates 100% of ACTUAL Darkness gained as Glory (0 Glory if already at max_dark!)
        actual_gain = max(0.0, min(float(max_dark), dark + raw_dark) - dark)
        dark += actual_gain
        if actual_gain > 0.0:
            glory = min(100.0, glory + actual_gain * glory_gen_mult)

    def _advance_mana(dt_step: float, is_ecl: bool, spend: float, hit_tot: float = 0.0, hit_phys: float = 0.0):
        nonlocal mana_cur, min_mana_pool, active_m_leeches, ss_m_leech_ecl, ss_m_leech_norm
        t_start = t_now - dt_step
        mana_cur = max(0.0, mana_cur - spend)
        min_mana_pool = min(min_mana_pool, mana_cur)
        reg_ps = (base_reg_ecl + lav_ecl) if is_ecl else (base_reg_norm + lav_norm)
        # Exact expiry-split integration over [t_start, t_now]
        cur_t = t_start
        while cur_t < t_now - 1e-12:
            active_m_leeches = [(ex, rt) for ex, rt in active_m_leeches if ex > cur_t + 1e-9]
            next_cuts = [t_now] + [ex for ex, _ in active_m_leeches if cur_t + 1e-9 < ex < t_now - 1e-12]
            nxt_t = min(next_cuts)
            seg_dt = nxt_t - cur_t
            l_now = max((rt for _, rt in active_m_leeches), default=0.0) if mana_cur < mana - 1e-6 else 0.0
            prev_m = mana_cur
            mana_cur += (reg_ps + l_now) * seg_dt
            if mana_cur >= mana - 1e-9:
                if l_now > 0.0 and (reg_ps + l_now) > 1e-9:
                    t_fill = max(0.0, float(mana) - prev_m) / (reg_ps + l_now)
                    l_gain = l_now * min(seg_dt, t_fill)
                    if in_steady:
                        if is_ecl:
                            ss_m_leech_ecl += l_gain
                        else:
                            ss_m_leech_norm += l_gain
                mana_cur = float(mana)
                active_m_leeches.clear()
            else:
                if l_now > 0.0 and in_steady:
                    l_gain = l_now * seg_dt
                    if is_ecl:
                        ss_m_leech_ecl += l_gain
                    else:
                        ss_m_leech_norm += l_gain
            cur_t = nxt_t
        # Only append a new Mana Leech instance if strictly below Full Mana (Keywords.txt:417!)
        if hit_tot > 0.0 and hit_phys > 0.0 and m_leech_pct > 0.0 and mana_cur < mana - 1e-6:
            rt_new = _mana_leech_rate(hit_tot, hit_phys)
            if rt_new > 0.0:
                active_m_leeches.append((t_now + 1.0, rt_new))

    def _prune_shades(now_t: float) -> int:
        shades_exp[:] = [ex for ex in shades_exp if ex > now_t + 1e-9]
        return len(shades_exp)

    def _pause_shades(dt_pause: float):
        # Verbatim Eclipse.txt:20: Shades' durations are paused while Eclipse is active!
        shades_exp[:] = [ex + dt_pause for ex in shades_exp]

    def _spawn_shade(now_t: float):
        shades_exp[:] = [ex for ex in shades_exp if ex > now_t + 1e-9]
        shades_exp.append(now_t + shade_dur)
        if len(shades_exp) > shades_total:
            shades_exp.pop(0)

    # Run WARMUP_CYCLES (5) + STEADY_CYCLES (25) completed (Eclipse + Recharge) cycles AND until both bosses die (cap 2000s)
    max_sim_t = 2000.0
    while t_now < max_sim_t:
        _update_shroud_charges(t_now)
        if not in_eclipse:
            if glory >= 100.0 - 1e-9:
                if ecl_first_recorded:
                    norm_cycles += 1
                    if in_steady:
                        ss_recharge_durs.append(t_now - norm_start_t)
                        ss_norm_cycles += 1
                        snap_complete = {
                            "ecl_cycles": ss_ecl_cycles,
                            "norm_cycles": ss_norm_cycles,
                            "ecl_time_tot": ss_ecl_time,
                            "norm_time_tot": ss_norm_time,
                            "ecl_dmg_tot": ss_ecl_dmg,
                            "norm_dmg_tot": ss_norm_dmg,
                            "ecl_mana_spent": ss_ecl_mana,
                            "norm_mana_spent": ss_norm_mana,
                            "ee_procs_ecl_tot": ss_ee_ecl,
                            "ee_procs_norm_tot": ss_ee_norm,
                            "m_leech_rec_ecl": ss_m_leech_ecl,
                            "m_leech_rec_norm": ss_m_leech_norm,
                            "ecl_durs": list(ss_ecl_durs),
                            "recharge_durs": list(ss_recharge_durs),
                        }
                        if ss_norm_cycles >= STEADY_CYCLES and ttk_5m is not None and ttk_22m is not None:
                            break
                    elif norm_cycles >= WARMUP_CYCLES:
                        # Warm-up complete -> begin measuring clean steady-state cycles!
                        in_steady = True
                # Opener: Whispers (if off CD) -> Eclipse (NEVER fake-refill Darkness; Eclipse starts with actual current Darkness!)
                if t_now >= next_whisp_t:
                    t_now += t_whisp
                    if in_steady:
                        ss_ecl_time += t_whisp
                        ss_ecl_mana += whisp_one_cost
                    _advance_mana(t_whisp, True, whisp_one_cost)
                    # Grim Bargain continues ticking 3 Darkness/s during pre-Eclipse Whispers cast!
                    _gain_dark_and_glory(3.0 * t_whisp)
                    whisp_charges = 2
                    next_whisp_t = t_now + whisp_cd
                t_now += t_ecl_cast
                if in_steady:
                    ss_ecl_time += t_ecl_cast
                    ss_ecl_mana += ecl_one_cost
                _advance_mana(t_ecl_cast, True, ecl_one_cost)
                _gain_dark_and_glory(3.0 * t_ecl_cast)
                # Verbatim Eclipse.txt:16-33: Eclipse starts with ACTUAL current Darkness (NO refill on use!), regens +0.6/s during 5.0s grace (capped at max_dark), then drains!
                ecl_start_dark = dark
                ecl_cur_dur = eclipse_duration(
                    ecl_start_dark, 3.0, grace=5.0, base_drain=ECLIPSE_DRAIN_BASE[nonmelee_lv] + 2.0, max_dark=max_dark
                )
                # Verbatim Eclipse 20Q: 25% chance to retain 40% of Glory -> expected retained Glory = 10.0!
                glory = 10.0
                in_eclipse = True
                ecl_start_t = t_now
                ecl_end_t = t_now + ecl_cur_dur
                ecl_cur_dmg = 0.0
                shroud_amb_ready = False
                combo_step = 0
                continue
            # Normal Recharge Phase: cast Shroud whenever charge is ready and Darkness won't cap AND we won't immediately dump Darkness right before 100 Glory!
            # Keeping Darkness >= 15-30 entering Eclipse preserves a real 6.3-7.0s Eclipse window without any fake refill!
            shroud_glory_gate = 100.0 - max(15.0, (float(max_dark) - 10.0) * glory_gen_mult)
            if (
                not shroud_amb_ready
                and shroud_charges > 0
                and dark >= 15.0
                and (glory < shroud_glory_gate or dark >= float(max_dark) - 2.0)
            ):
                shroud_charges -= 1
                if shroud_charges == 1 and shroud_rec_at >= 1e8:
                    shroud_rec_at = t_now + shroud_cd
                t_now += t_shroud
                if in_steady:
                    ss_norm_time += t_shroud
                    ss_norm_mana += shroud_one_cost
                _advance_mana(t_shroud, False, shroud_one_cost)
                _spawn_shade(t_now)  # Verbatim Shroud.txt:18: entering Stealth creates a Shade!
                _gain_dark_and_glory(
                    10.0 + 3.0 * t_shroud
                )  # Conceal +10 Darkness + Grim Bargain 3/s (capped at max_dark!)
                if t_now >= next_whisp_t:
                    t_now += t_whisp
                    if in_steady:
                        ss_norm_time += t_whisp
                        ss_norm_mana += whisp_one_cost
                    _advance_mana(t_whisp, False, whisp_one_cost)
                    _gain_dark_and_glory(3.0 * t_whisp)
                    whisp_charges = 2
                    next_whisp_t = t_now + whisp_cd
                shroud_amb_ready = True
                continue
            if shroud_amb_ready:
                t_now += dt_d
                if in_steady:
                    ss_norm_time += dt_d
                # Ambush expends ALL current Darkness (Ambushing.txt:15, Keywords.txt:7421)!
                spent_dark = dark
                dark = 0.0
                below_dark = True  # Spent all Darkness -> strictly below max_dark!
                amb_dm = 1.0 + 0.02 * (spent_dark * (1.0 + grim_dark_inc))
                cw_s = min(10, sum(st for exp_t, st in cw_events if t_now < exp_t))
                ex_ch = whisp_ch if whisp_charges > 0 else 0.0
                if whisp_charges > 0:
                    whisp_charges -= 1
                _spawn_shade(t_now)
                n_sh = _prune_shades(t_now)
                sh_p, sh_p_ph = hand_dmg(
                    mh,
                    sa_s_ad,
                    cw_s,
                    inc_amb,
                    mg_boss * amb_dm,
                    cm_boss_amb,
                    ex_ch,
                    True,
                    boss_shock_mult,
                    below_max_dark=below_dark,
                    return_split=True,
                )
                sh_s, _sh_s_ph = hand_dmg(
                    mh,
                    sa_d_ad,
                    cw_s,
                    inc_amb,
                    mg_boss * amb_dm,
                    cm_boss_amb,
                    ex_ch,
                    True,
                    boss_shock_mult,
                    below_max_dark=below_dark,
                    return_split=True,
                )
                p_c2 = 1.0 - (1.0 - hit_chance * (1.0 if inev else get_crit(cw_s, True, below_dark))) ** 2
                p_ee = _ee_try_trigger(t_now, p_c2, ee_cds)
                ee_d = p_ee * ee_hit_dmg(cw_s, True, boss_shock_mult, below_max_dark=below_dark)
                tot_h = 2.0 * sh_p + n_sh * (2.0 * sh_s) + ee_d
                cum_dmg += tot_h
                if ttk_5m is None and cum_dmg >= 5_040_000.0:
                    ttk_5m = round(t_now, 2)
                if ttk_22m is None and cum_dmg >= 22_600_000.0:
                    ttk_22m = round(t_now, 2)
                step_spend = sa_cost + p_ee * ee_cost
                if in_steady:
                    ss_ee_norm += p_ee
                    ss_norm_dmg += tot_h
                    ss_norm_mana += step_spend
                _advance_mana(dt_d, False, step_spend, hit_tot=sh_p, hit_phys=sh_p_ph)
                _gain_dark_and_glory(3.0 * dt_d)
                cw_inf = min(10, round(2.0 * n_sh * hit_chance))
                if cw_inf > 0:
                    cw_events.append((t_now + 8.0, cw_inf))
                shroud_amb_ready = False
                combo_step = 0
                continue
            # Regular 3-strike Shadow Assault sequence (persistent 7.2s Shades repeat every Final Dash!)
            step_dt = dt_d if combo_step == 2 else dt_s
            t_now += step_dt
            if in_steady:
                ss_norm_time += step_dt
            _gain_dark_and_glory(3.0 * step_dt)
            below_dark = dark < float(max_dark) - 1e-6
            cw_s = min(10, sum(st for exp_t, st in cw_events if t_now < exp_t))
            ex_ch = whisp_ch if whisp_charges > 0 else 0.0
            if whisp_charges > 0:
                whisp_charges -= 1
            if combo_step == 0:
                h_one, h_ph = hand_dmg(
                    mh,
                    sa_s_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    boss_shock_mult,
                    below_max_dark=below_dark,
                    return_split=True,
                )
                h_d = 2.0 * h_one
                p_tr = 1.0 - (1.0 - hit_chance * (1.0 if inev else get_crit(cw_s, False, below_dark))) ** 2
            elif combo_step == 1:
                h_one, h_ph = hand_dmg(
                    mh,
                    sa_s_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    boss_shock_mult,
                    below_max_dark=below_dark,
                    return_split=True,
                )
                h_d = h_one
                p_tr = hit_chance * (1.0 if inev else get_crit(cw_s, False, below_dark))
            else:
                _spawn_shade(t_now)
                n_sh = _prune_shades(t_now)
                h_one, h_ph = hand_dmg(
                    mh,
                    sa_s_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    boss_shock_mult,
                    below_max_dark=below_dark,
                    return_split=True,
                )
                d_one = hand_dmg(
                    mh,
                    sa_d_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    boss_shock_mult,
                    below_max_dark=below_dark,
                )
                h_d = 2.0 * h_one + n_sh * (2.0 * d_one)
                p_tr = 1.0 - (1.0 - hit_chance * (1.0 if inev else get_crit(cw_s, False, below_dark))) ** 2
                cw_inf = min(10, round(2.0 * n_sh * hit_chance))
                if cw_inf > 0:
                    cw_events.append((t_now + 8.0, cw_inf))
            p_ee = _ee_try_trigger(t_now, p_tr, ee_cds)
            ee_d = p_ee * ee_hit_dmg(cw_s, True, boss_shock_mult, below_max_dark=below_dark)
            tot_h = h_d + ee_d
            cum_dmg += tot_h
            if ttk_5m is None and cum_dmg >= 5_040_000.0:
                ttk_5m = round(t_now, 2)
            if ttk_22m is None and cum_dmg >= 22_600_000.0:
                ttk_22m = round(t_now, 2)
            step_spend = sa_cost + p_ee * ee_cost
            if in_steady:
                ss_ee_norm += p_ee
                ss_norm_dmg += tot_h
                ss_norm_mana += step_spend
            _advance_mana(step_dt, False, step_spend, hit_tot=h_one, hit_phys=h_ph)
            combo_step = (combo_step + 1) % 3
        else:
            # Active Eclipse Window [ecl_start_t, ecl_end_t]
            if t_now + dt_d > ecl_end_t:
                rem_t = max(0.0, ecl_end_t - t_now)
                if rem_t > 1e-9:
                    t_now = ecl_end_t
                    if in_steady:
                        ss_ecl_time += rem_t
                    _pause_shades(rem_t)
                    _advance_mana(rem_t, True, 0.0)
                in_eclipse = False
                ecl_cycles += 1
                if in_steady:
                    ss_ecl_cycles += 1
                    ss_ecl_durs.append(ecl_cur_dur)
                if not ecl_first_recorded:
                    ecl_first_dmg = ecl_cur_dmg
                    ecl_first_dur = ecl_cur_dur
                    ecl_first_recorded = True
                dark = 0.0
                norm_start_t = t_now
                combo_step = 0
                continue
            if t_now >= next_whisp_t and (t_now + t_whisp + 2 * dt_d <= ecl_end_t):
                t_now += t_whisp
                if in_steady:
                    ss_ecl_time += t_whisp
                    ss_ecl_mana += whisp_one_cost
                _pause_shades(t_whisp)
                _advance_mana(t_whisp, True, whisp_one_cost)
                whisp_charges = 2
                next_whisp_t = t_now + whisp_cd
                continue
            t_now += dt_d
            if in_steady:
                ss_ecl_time += dt_d
            _pause_shades(dt_d)
            # Verbatim Eclipse: if started below max_dark (or elapsed > 5.0s grace drain), Darkness is strictly below max_dark!
            elapsed_ecl = t_now - ecl_start_t
            cur_ecl_dark = (
                min(float(max_dark), ecl_start_dark + 0.6 * min(5.0, elapsed_ecl)) if elapsed_ecl <= 5.0 else 0.0
            )
            below_dark = (cur_ecl_dark < float(max_dark) - 1e-6) or (elapsed_ecl > 5.0)
            cw_s = min(10, sum(st for exp_t, st in cw_events if t_now < exp_t))
            _spawn_shade(t_now)
            n_sh = _prune_shades(t_now)
            ex_ch = whisp_ch if whisp_charges > 0 else 0.0
            if whisp_charges > 0:
                whisp_charges -= 1
            mg_e = mg_boss * dark_more
            p_one, p_ph = hand_dmg(
                mh,
                sa_s_ad,
                cw_s,
                inc_amb,
                mg_e,
                cm_boss_amb,
                ex_ch,
                True,
                boss_shock_mult,
                below_max_dark=below_dark,
                return_split=True,
            )
            s_one = hand_dmg(
                mh, sa_d_ad, cw_s, inc_amb, mg_e, cm_boss_amb, ex_ch, True, boss_shock_mult, below_max_dark=below_dark
            )
            p_crit_2 = 1.0 - (1.0 - hit_chance * (1.0 if inev else get_crit(cw_s, True, below_dark))) ** 2
            p_ee = _ee_try_trigger(t_now, p_crit_2, ee_cds)
            ee_d = p_ee * ee_hit_dmg(cw_s, True, boss_shock_mult, below_max_dark=below_dark)
            tot_h = 2.0 * p_one + n_sh * (2.0 * s_one) + ee_d
            ecl_cur_dmg += tot_h
            cum_dmg += tot_h
            if ttk_5m is None and cum_dmg >= 5_040_000.0:
                ttk_5m = round(t_now, 2)
            if ttk_22m is None and cum_dmg >= 22_600_000.0:
                ttk_22m = round(t_now, 2)
            step_spend = sa_cost + p_ee * ee_cost
            if in_steady:
                ss_ee_ecl += p_ee
                ss_ecl_dmg += tot_h
                ss_ecl_mana += step_spend
            _advance_mana(dt_d, True, step_spend, hit_tot=p_one, hit_phys=p_ph)
            cw_inf = min(10, round(2.0 * n_sh * hit_chance))
            if cw_inf > 0:
                cw_events.append((t_now + 8.0, cw_inf))

    # Extract exact converged steady-state metrics (discarded first 5 warm-up cycles, measured over 25 completed cycles!)
    sn = (
        snap_complete
        if snap_complete is not None
        else {
            "ecl_cycles": max(1, ss_ecl_cycles),
            "norm_cycles": max(1, ss_norm_cycles),
            "ecl_time_tot": max(0.01, ss_ecl_time),
            "norm_time_tot": max(0.01, ss_norm_time),
            "ecl_dmg_tot": ss_ecl_dmg,
            "norm_dmg_tot": ss_norm_dmg,
            "ecl_mana_spent": ss_ecl_mana,
            "norm_mana_spent": ss_norm_mana,
            "ee_procs_ecl_tot": ss_ee_ecl,
            "ee_procs_norm_tot": ss_ee_norm,
            "m_leech_rec_ecl": ss_m_leech_ecl,
            "m_leech_rec_norm": ss_m_leech_norm,
            "ecl_durs": ss_ecl_durs or [ecl_first_dur],
            "recharge_durs": ss_recharge_durs or [20.0],
        }
    )
    ecl_dur = sum(sn["ecl_durs"]) / max(1, len(sn["ecl_durs"]))
    # Steady-state active-window Eclipse Burst DPS (exact match to steady-state ecl_dur_s; opener burst saved separately!)
    ecl_burst_dps = sn["ecl_dmg_tot"] / max(0.01, sum(sn["ecl_durs"]))
    opener_ecl_burst_dps = (ecl_first_dmg / max(0.01, ecl_first_dur)) if ecl_first_recorded else ecl_burst_dps
    nonecl_dps = sn["norm_dmg_tot"] / max(0.01, sn["norm_time_tot"])
    sustained_boss_dps = (sn["ecl_dmg_tot"] + sn["norm_dmg_tot"]) / max(0.01, sn["ecl_time_tot"] + sn["norm_time_tot"])
    recharge_s = sum(sn["recharge_durs"]) / max(1, len(sn["recharge_durs"]))
    if ttk_5m is None:
        ttk_5m = round(5_040_000.0 / max(1.0, sustained_boss_dps), 2)
    if ttk_22m is None:
        ttk_22m = round(22_600_000.0 / max(1.0, sustained_boss_dps), 2)
    ee_procs_ecl = sn["ee_procs_ecl_tot"] / max(1, sn["ecl_cycles"])
    ee_cps_ecl = (sn["ee_procs_ecl_tot"] * ee_cost) / max(0.01, sn["ecl_time_tot"])
    ee_cps_norm = (sn["ee_procs_norm_tot"] * ee_cost) / max(0.01, sn["norm_time_tot"])
    ecl_act_cps = (sn["ecl_cycles"] * ecl_one_cost) / max(0.01, sn["ecl_time_tot"] + sn["norm_time_tot"])

    mana_cost_ecl = sn["ecl_mana_spent"] / max(0.01, sn["ecl_time_tot"])
    mana_cost_norm = sn["norm_mana_spent"] / max(0.01, sn["norm_time_tot"])
    mana_rec_ecl = base_reg_ecl + lav_ecl + (sn["m_leech_rec_ecl"] / max(0.01, sn["ecl_time_tot"]))
    mana_rec_norm = base_reg_norm + lav_norm + (sn["m_leech_rec_norm"] / max(0.01, sn["norm_time_tot"]))
    sustain_ok_exact = mana_rec_ecl >= mana_cost_ecl and mana_rec_norm >= mana_cost_norm and min_mana_pool > 0.05 * mana

    # STRICT MANA SUSTAIN GATE: reward full sustain (rec >= cost), heavily penalize deficit!
    sustain_ratio = min(mana_rec_ecl / max(1.0, mana_cost_ecl), mana_rec_norm / max(1.0, mana_cost_norm))
    sustain_pen = 1.0 if sustain_ratio >= 1.0 else (sustain_ratio**3.0)
    phys_pen = 1.0 if phys_mh_static >= 4500 else (phys_mh_static / 4500.0) ** 1.5
    attr_pen = 1.0 / (1.0 + 0.15 * attr_shortfall)
    score = (
        (sustained_boss_dps / 1_000_000.0) ** 0.45
        * (ecl_burst_dps / 1_000_000.0) ** 0.20
        * (clear_dps / 1_000_000.0) ** 0.20
        * (phys_mh_static / 5000.0) ** 0.30
        * (ele_mh / 15000.0) ** 0.20
        * (ehp_static / 12000.0) ** 0.15
        * sustain_pen
        * phys_pen
        * attr_pen
    )

    if not detailed:
        return score

    return {
        "score": round(score, 4),
        "variant": variant_key,
        "label": vc["label"],
        "tier": tier,
        "level": lv,
        "supports": sup_key,
        "supports_label": sp["label"],
        "points": len(node_ids),
        "jewels": n_jewel,
        "attrs": {
            "str": tot_str,
            "dex": tot_dex,
            "int": tot_int,
            "split": attr_split,
            "n_attr": n_attr,
            "req_s": req_s,
        },
        "spirit": {"used": spirit_used, "avail": spirit_avail},
        "res": {"fire": f_res, "cold": c_res, "light": l_res, "chaos": ch_res},
        "defenses": {
            "life": life,
            "es": es,
            "pool": pool,
            "ev_static": ev_static,
            "ev_wd3": ev_wd3,
            "ev_chance_static": round(ev_c_static * 100, 1),
            "ev_chance_wd3": round(ev_c_wd3 * 100, 1),
            "phys_mh_static": phys_mh_static,
            "phys_mh_wd3": phys_mh_wd3,
            "ele_mh": ele_mh,
            "chaos_mh": chaos_mh,
            "ehp_static": ehp_static,
            "ehp_wd3": ehp_wd3,
            "cloak_guard": cloak_guard,
        },
        "offense": {
            "sa_lv": sa_lv,
            "aps": round(avg_aps, 2),
            "hit_pct": round(hit_chance * 100, 1),
            "inev_crit": inev,
            "crit_base_pct": round(crit_0 * 100, 1),
            "crit_10cw_amb_pct": round(crit_10_amb * 100, 1),
            "crit_10cw_amb_below_dark_pct": round(crit_10_amb_dark * 100, 1),
            "cm_boss_amb_pct": round(cm_boss_amb * 100, 0),
            "max_dark": max_dark,
            "eff_dark": round(eff_dark, 1),
            "grim_dark_inc_pct": round(grim_dark_inc * 100, 2),
            "dark_more_x": round(dark_more, 2),
            "shades_total": shades_total,
            "ecl_dur_s": ecl_dur,
            "recharge_s": round(recharge_s, 1),
            "ecl_burst_dps": int(lua_round(ecl_burst_dps)),
            "opener_ecl_burst_dps": int(lua_round(opener_ecl_burst_dps)),
            "nonecl_boss_dps": int(lua_round(nonecl_dps)),
            "sustained_boss_dps": int(lua_round(sustained_boss_dps)),
            "clear_uncond_dps": int(lua_round(clear_dps)),
            "ttk_arbiter_5m": ttk_5m,
            "ttk_uber_22m": ttk_22m,
            "ee_procs_ecl": round(ee_procs_ecl, 1),
            "move_speed_pct": round(g["inc_ms"] + agg["move_speed"] + g["ms_pen"], 1),
            "inc_aoe_pct": round(35.0 + g["inc_aoe"] + agg["inc_aoe"], 1),
        },
        "sustain": {
            "mana": mana,
            "cost_div": round(cost_div, 2),
            "tot_mreg_pct": round(tot_mreg_pct, 0),
            "sa_cost": round(sa_cost, 1),
            "ee_cps_ecl": round(ee_cps_ecl, 1),
            "ee_cps_norm": round(ee_cps_norm, 1),
            "ecl_act_cps": round(ecl_act_cps, 1),
            "mana_cost_ecl": round(mana_cost_ecl, 1),
            "mana_cost_norm": round(mana_cost_norm, 1),
            "rec_ecl": round(mana_rec_ecl, 1),
            "rec_norm": round(mana_rec_norm, 1),
            "min_mana_pct": round(100.0 * min_mana_pool / max(1.0, float(mana)), 1),
            "sustain_ok": sustain_ok_exact,
        },
        "notables": sorted([EFF_NODES[n].get("name", "") for n in node_ids if EFF_NODES[n].get("isNotable")]),
        "nodes": sorted(node_ids, key=int),
    }


def optimize_variant(variant_key, tier, sup_key="eff2_cc2_vorana_coldatt_rigwald2", budget=115):
    # Strictly deterministic across any PYTHONHASHSEED (every set/adjacency iterated in sorted int order!)
    adj_sorted = {u: sorted(vs, key=int) for u, vs in ADJ.items()}
    dist = {START_ID: 0}
    q = deque([START_ID])
    while q:
        u = q.popleft()
        if dist[u] >= 26:
            continue
        for v in adj_sorted[u]:
            if v not in dist:
                dist[v] = dist[u] + 1
                q.append(v)

    candidates = []
    for nid, d in sorted(dist.items(), key=lambda kv: int(kv[0])):
        if nid == START_ID:
            continue
        n = EFF_NODES[nid]
        nm = n.get("name", "")
        if nm in SPELL_ONLY_BANNED or n.get("isKeystone"):
            continue
        if n.get("isJewelSocket"):
            candidates.append((nid, 45.0 / max(1, d)))
            continue
        if n.get("isNotable"):
            st = NODE_STATS[nid]
            val = (
                st.get("crit_chance_inc", 0) * 0.45
                + st.get("crit_multi", 0) * 0.75
                + st.get("attack_speed", 0) * 1.3
                + st.get("skill_speed", 0) * 1.5
                + (
                    st.get("inc_attack", 0)
                    + st.get("inc_melee", 0)
                    + st.get("inc_dagger", 0)
                    + st.get("inc_cold", 0)
                    + st.get("inc_ele", 0)
                )
                * 0.35
                + st.get("inc_hit_boss", 0) * 0.25
                + st.get("inc_ambush", 0) * 0.25
                + st.get("cm_ambush", 0) * 0.45
                + st.get("extra_cold", 0) * 2.5
                + st.get("extra_light", 0) * 2.0
                + st.get("extra_chaos", 0) * 2.2
                + st.get("max_darkness", 0) * 3.5
                + st.get("shade_limit", 0) * 25.0
                + st.get("evasion_pct", 0) * 0.55
                + st.get("es_pct", 0) * 0.55
                + st.get("spectral_ward", 0) * 35.0
                + st.get("body_ev_inc", 0) * 0.55
                + st.get("body_es_inc", 0) * 0.55
                + st.get("helm_es_inc", 0) * 0.45
                + st.get("mana_regen_pct", 0) * 1.1
                + st.get("mana_cost_eff", 0) * 2.5
                + st.get("stealth_mana_regen", 0) * 0.8
                + st.get("move_speed", 0) * 1.2
                + st.get("inc_aoe", 0) * 0.4
                + st.get("life_flat", 0) * 0.15
            )
            if val >= 7.0:
                candidates.append((nid, val / (d**0.55)))
    candidates.sort(key=lambda x: (-x[1], int(x[0])))
    pool_ids = [nid for nid, _ in candidates[:55]]

    target_jewels = 2 if tier == "late" else 3

    def score_fn(alloc_set):
        s = eval_invoker_build(alloc_set, variant_key, tier, sup_key=sup_key, detailed=False)
        return s if s is not None else -1.0

    def path_to(alloc, target):
        if target in alloc:
            return []
        prev, vis = {}, set(alloc)
        dq = deque(sorted(alloc, key=int))
        while dq:
            u = dq.popleft()
            for v in adj_sorted[u]:
                if v not in vis:
                    vis.add(v)
                    prev[v] = u
                    if v == target:
                        p, cur = [], v
                        while cur not in alloc:
                            p.append(cur)
                            cur = prev[cur]
                        p.reverse()
                        return p
                    dq.append(v)
        return None

    # First ensure target_jewels closest jewel sockets are included in beam seeds!
    jewels_sorted = sorted([nid for nid in JEWEL_NODES if nid in dist], key=lambda x: (dist[x], int(x)))
    seed = {START_ID}
    for jid in jewels_sorted[:target_jewels]:
        p = path_to(seed, jid)
        if p:
            seed |= set(p)

    beam = [(seed, score_fn(seed - {START_ID}))]
    for _step in range(22):
        nxt, seen = [], set()
        for alloc, _ in beam:
            rem = budget - (len(alloc) - 1)
            if rem <= 0:
                continue
            moves = []
            for tid in pool_ids:
                if tid in alloc:
                    continue
                if tid in JEWEL_NODES and sum(1 for x in alloc if x in JEWEL_NODES) >= target_jewels:
                    continue
                p = path_to(alloc, tid)
                if not p or len(p) > rem:
                    continue
                na = alloc | set(p)
                sc = score_fn(na - {START_ID})
                if sc >= 0:
                    moves.append((sc, len(p), tuple(sorted(na, key=int)), na))
            if not moves:
                continue
            moves.sort(key=lambda x: (-x[0], x[1], x[2]))
            for sc, _, _, na in moves[:3]:
                sig = frozenset(na)
                if sig not in seen:
                    seen.add(sig)
                    nxt.append((na, sc))
        if not nxt:
            break
        nxt.sort(key=lambda x: (-x[1], tuple(sorted(x[0], key=int))))
        beam = nxt[:2]

    def fill_to_budget(alloc):
        cur = set(alloc)
        while len(cur) - 1 < budget:
            front = sorted(
                {
                    v
                    for u in cur
                    for v in adj_sorted[u]
                    if v not in cur
                    and not EFF_NODES[v].get("isKeystone")
                    and EFF_NODES[v].get("name", "") not in SPELL_ONLY_BANNED
                    and not (v in JEWEL_NODES and sum(1 for x in cur if x in JEWEL_NODES) >= target_jewels)
                },
                key=int,
            )
            best_v, best_s = None, -1e9
            for v in front:
                s = score_fn((cur | {v}) - {START_ID})
                if s < 0 and v in ATTR_NODES:
                    s = -0.5
                if s > best_s:
                    best_s, best_v = s, v
            if best_v is None:
                break
            cur.add(best_v)
        return cur

    def polish_1swap(alloc):
        cur = set(alloc)
        cur_sc = score_fn(cur - {START_ID})
        for _ in range(8):
            leaves = sorted(
                [
                    u
                    for u in cur
                    if u != START_ID and u not in JEWEL_NODES and sum(1 for v in adj_sorted[u] if v in cur) == 1
                ],
                key=int,
            )
            front = sorted(
                {
                    v
                    for u in cur
                    for v in adj_sorted[u]
                    if v not in cur
                    and not EFF_NODES[v].get("isKeystone")
                    and EFF_NODES[v].get("name", "") not in SPELL_ONLY_BANNED
                    and v not in JEWEL_NODES
                },
                key=int,
            )
            best_c = None
            for rm in leaves:
                base = cur - {rm}
                for add in front:
                    if not any(v in base for v in adj_sorted[add]):
                        continue
                    cand = base | {add}
                    sc = score_fn(cand - {START_ID})
                    if sc > cur_sc + 1e-6:
                        cur_sc, best_c = sc, cand
            if best_c is None:
                break
            cur = best_c
        return cur, cur_sc

    best_tree, best_sc = None, -1.0
    for alloc, _ in beam:
        filled = fill_to_budget(alloc)
        pol, sc = polish_1swap(filled)
        if sc > best_sc:
            best_sc, best_tree = sc, pol
    assert best_tree is not None and len(best_tree) - 1 == budget
    return best_tree - {START_ID}


def _opt_one_task(args):
    vk, tier, budget = args
    allowed_sups = [sk for sk, sp in SA_SUPPORT_PROFILES.items() if (tier == "chase" or not sp["rigwald2"])]
    seed_sup = "eff2_cc2_vorana_coldatt_ea2" if tier == "late" else "eff2_cc2_vorana_coldatt_rigwald2"
    best_nodes = optimize_variant(vk, tier, sup_key=seed_sup, budget=budget)
    sup_evals = {}
    best_sup, best_res = None, None
    for sk in allowed_sups:
        r = eval_invoker_build(best_nodes, vk, tier, sup_key=sk, detailed=True)
        if r:
            sup_evals[sk] = r
            if best_res is None or r["score"] > best_res["score"]:
                best_res, best_sup = r, sk
    if best_sup and best_sup != seed_sup:
        cand_nodes = optimize_variant(vk, tier, sup_key=best_sup, budget=budget)
        cand_res = eval_invoker_build(cand_nodes, vk, tier, sup_key=best_sup, detailed=True)
        if cand_res and cand_res["score"] > best_res["score"]:
            best_nodes, best_res = cand_nodes, cand_res
            for sk in allowed_sups:
                r2 = eval_invoker_build(best_nodes, vk, tier, sup_key=sk, detailed=True)
                if r2:
                    sup_evals[sk] = r2
    best_res["support_comparison"] = {
        sk: {
            "label": sr["supports_label"],
            "score": sr["score"],
            "ecl_burst_dps": sr["offense"]["ecl_burst_dps"],
            "sustained_boss_dps": sr["offense"]["sustained_boss_dps"],
            "clear_uncond_dps": sr["offense"]["clear_uncond_dps"],
            "ttk_uber_22m": sr["offense"]["ttk_uber_22m"],
            "mana_cost_ecl": sr["sustain"]["mana_cost_ecl"],
            "mana_cost_norm": sr["sustain"]["mana_cost_norm"],
            "rec_ecl": sr["sustain"]["rec_ecl"],
            "rec_norm": sr["sustain"]["rec_norm"],
            "sustain_ok": sr["sustain"]["sustain_ok"],
        }
        for sk, sr in sup_evals.items()
    }
    return vk, tier, best_sup, best_res


def main():
    from concurrent.futures import ProcessPoolExecutor

    t0 = time.time()
    print("=== PoE2 1.0 INVOKER DAGGER v10 FAST EXHAUSTIVE OPTIMIZER (REAL ECLIPSE MANA SUSTAIN) ===", flush=True)
    tasks = [(vk, tier, budget) for vk in ASC_VARIANTS for tier, budget in [("late", 115), ("chase", 119)]]
    results = {vk: {} for vk in ASC_VARIANTS}
    with ProcessPoolExecutor(max_workers=len(tasks)) as ex:
        for vk, tier, best_sup, best_res in ex.map(_opt_one_task, tasks):
            results[vk][tier] = best_res
            o, d, su, sp, at = (
                best_res["offense"],
                best_res["defenses"],
                best_res["sustain"],
                best_res["spirit"],
                best_res["attrs"],
            )
            print(
                f"{vk:<24} {tier:<5} | Sc={best_res['score']:.3f} | "
                f"Ecl={o['ecl_burst_dps'] / 1e6:.2f}M Sust={o['sustained_boss_dps'] / 1e6:.2f}M Clr={o['clear_uncond_dps'] / 1e6:.2f}M Uber={o['ttk_uber_22m']}s | "
                f"Pool={d['pool']}({d['life']}+{d['es']}) PhysMH={d['phys_mh_static']}/{d['phys_mh_wd3']} EleMH={d['ele_mh']} EV={d['ev_static']}({d['ev_chance_static']}%) EHP={d['ehp_static']} Guard={d['cloak_guard']} | "
                f"Sp={sp['used']}/{sp['avail']} | ManaEcl={su['mana_cost_ecl']}/{su['rec_ecl']} Norm={su['mana_cost_norm']}/{su['rec_norm']} OK={su['sustain_ok']} | "
                f"Attr={at['str']}/{at['dex']}/{at['int']} | Sup={best_sup}",
                flush=True,
            )
    with open(OUT_JSON, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nSaved {OUT_JSON} in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
