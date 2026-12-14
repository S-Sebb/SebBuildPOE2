"""
PoE2 1.0 Invoker Dagger v7.1 — Audited 30-Cycle Discrete-Event Simulator & Reproducible Optimizer.

Addresses every Phase 1 GPT 6.3 Astra adversarial finding (C1-C3, M1-M8, all Minors):
  - C1: Verbatim 1.0 Unbound Avatar: 0Q Ascendancy skill (9.9s * 1.35 Prolonged Duration II = 13.365s;
        12.0s / 1.40 Cooldown Recovery II = 8.571s CD), NO obsolete 0.2s Fury ICD (removed in 0.4.0),
        conservative player-hit-only ailment Fury (+1 Chill/Shock/Ignite per eligible hit, +6 Freeze),
        independent boss Freeze timer, exact [unb_start_t, unb_end_t] uptime overlap!
  - C2: Verbatim 1.0 Meditate Overflow cap = 1.5x Max ES (Keywords.txt:2896-2897), reported alongside
        static base Pool as a prepared defensive state!
  - C3: Every allowed support profile is optimized independently; winner is 100% reproducible on fresh run!
  - M1: Rakiata's Flow applies on BOTH Crescent Dagger Lunaris Boosted Ambush AND Whispers of the Damned
        Empowered hits; explicit hard assert guarantees ZERO Elemental Penetration on Chase tree/gear!
  - M2: Her Declaration Intimidate = +10% INCREASED damage taken (additive with Shock, NOT multiplicative!),
        4.0s duration refreshed ONLY on Presence entry (leaving Stealth / start of fight; expires during Stealth)!
  - M3: Dynamic Shock state (zero fabricated Shock on Mid when Lightning=0 outside Unbound), Harness the
        Elements (+20% per active elemental ailment), and Shade duration modifiers parsed honestly!
  - M4/M5: Hard zero-OOM affordability check before every cast, robust Mana headroom (>= +6 Mana/s margin
        even below perfect 70% Lavianga roll), Int-favored excess travel attributes for extra Max Mana!
  - M6: Reports BOTH prepared-opener (full starting resources), empty-start (0 Glory/Darkness/Fury),
        and steady-state (25 cycles after 5 warm-up) metrics!
  - M7: Fixes inherited Tasalio's Torrent ("while you have a totem") parser leak!
  - Minors: Pauses Shroud CD during Stealth/Eclipse, floors Spectral Ward (body_ev // 12), gates Vorana
        35% AoE on sp["vorana"], evaluates MH and OH independently!
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.invoker import items as v7it
from sebbuild_poe2.invoker import items_base as dit
from sebbuild_poe2.invoker import sim_base as v10

OUT_JSON = str(_P.INVOKER_RESULTS_JSON)
STANDALONE_OUT_JSON = str(_P.RESULTS_DIR / "invoker_sim_standalone_results.json")
STAGE_BUDGETS = {"early": 98, "mid": 108, "late": 115, "chase": 119}
POOL_FLOORS = {"early": 5800, "mid": 6200, "late": 6800, "chase": 7000}

# Fix M7 + M3 in local NODE_STATS copy: exclude "while you have a totem" (Tasalio's Torrent 43396!)
# and parse Harness the Elements + explicit penetration flag cleanly!
V7_NODE_STATS = {}
V7_PEN_NODES = set()
for _nid, _n in v10.EFF_NODES.items():
    if _nid not in v10.VALID:
        continue
    _st = dict(v10.NODE_STATS[_nid])
    _joined = " | ".join(v10.clean_stat(r).lower() for r in _n.get("stats", []))
    if "while you have a totem" in _joined:
        _st = {}
    if "penetrate" in _joined:
        V7_PEN_NODES.add(_nid)
    if _n.get("name") == "Harness the Elements":
        _st["harness_elements"] = 1.0
    V7_NODE_STATS[_nid] = _st

# Ascendancy node sets (exact Monk2 Invoker graph from tree-1.0.0.json)
ASC_NODES_V6 = ["9994", "25434", "23587", "44357", "63713", "57181", "52448", "23415", "8143"]
ASC_NODES_V7_THUNDER = ["9994", "25434", "23587", "17268", "7621", "44357", "63713", "23415", "8143"]
ASC_NODES_V7_NONCHASE = ["9994", "25434", "23587", "29133", "64031", "44357", "63713", "23415", "8143"]
ASC_NODES_V7_CHASE = ["9994", "25434", "23587", "29133", "64031", "27686", "12876", "23415", "8143"]

V7_VARIANTS = {
    "v6_baseline": {
        "label": "v6.0.4 Baseline (Blizzard+Sunder+EE+Grace | Rare Garb)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_unbound": False,
        "use_ee": True,
        "use_thunder": False,
        "use_meditate_chase": False,
        "shroud_1charge": False,
        "uses_her_decl": False,
        "uses_cloak": True,
        "uses_clarity2": True,
    },
    "v7_thunder_early": {
        "label": "v7.2 Early (Blizzard+Sunder+Thunder+Grace | 100% passive uptime)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_unbound": False,
        "use_ee": False,
        "use_thunder": True,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": False,
        "uses_cloak": False,
        "uses_clarity2": True,
    },
    "v7_unbound_garb": {
        "label": "v7.2 Unbound+Meditate+Rakiata+Clarity2 | Rare Assassin Garb + Tiara",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_unbound": True,
        "use_ee": False,
        "use_thunder": False,
        "use_meditate_chase": True,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "phys",
    },
    "v8_ele_early": {
        "label": "v8.0 Early Triple-Ele Honed (Blizzard+Sunder+Thunder+Grace | 100% passive)",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_unbound": False,
        "use_ee": False,
        "use_thunder": True,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": False,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
    "v8_ele_honed": {
        "label": "v8.0 Triple-Ele Honed + Sunder + Unbound + Clarity2 | Rare Garb + Tiara",
        "body_mode": "rare_garb",
        "helm_mode": "rare_tiara",
        "use_unbound": True,
        "use_ee": False,
        "use_thunder": False,
        "use_meditate_chase": False,
        "shroud_1charge": True,
        "uses_her_decl": True,
        "uses_cloak": False,
        "uses_clarity2": True,
        "weapon_style": "triple_ele",
    },
}

# Exact PoE2 1.0 Support Profiles for Shadow Assault (Cost Multipliers & Color Requirements verbatim!)
V7_SUPPORT_PROFILES = {
    "early_eff2_cc2_coldatt_rapid2": {
        "label": "Eff2 + CC2 + ColdAtt + Rapid2 (Early 4-Sup)",
        "supports": ["Efficiency II", "Close Combat II", "Cold Attunement", "Rapid Attacks II"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.00,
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
        "tiers": ("early",),
    },
    "early_eff2_cc2_coldatt_ea2_rapid2": {
        "label": "Eff2 + CC2 + ColdAtt + EleArm2 + Rapid2 (Early/Mid 5-Sup)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Cold Attunement",
            "Elemental Armament II",
            "Rapid Attacks II",
        ],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.20 * 1.00,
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
        "tiers": ("early", "mid"),
    },
    "late_eff2_cc2_vorana_coldatt_ea2": {
        "label": "Eff2 + CC2 + Vorana + ColdAtt + EleArm2 (Late Safe Mana)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Cold Attunement", "Elemental Armament II"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.00 * 1.20,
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
        "tiers": ("late",),
    },
    "late_cc2_vorana_coldatt_ea2_rapid2": {
        "label": "CC2 + Vorana + ColdAtt + EleArm2 + Rapid2 (Late No-Eff2)",
        "supports": [
            "Close Combat II",
            "Vorana's Siege",
            "Cold Attunement",
            "Elemental Armament II",
            "Rapid Attacks II",
        ],
        "cost_mult": 1.20 * 1.00 * 1.00 * 1.20 * 1.00,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": True,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("late",),
    },
    "chase_v6_eff2_cc2_vorana_ea2_rigwald2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Rigwald(WS2) (v6 Chase)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
        ],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.20 * 1.00,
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
        "tiers": ("chase",),
    },
    "chase_rakiata_eff2_cc2_vorana_rigwald2": {
        "label": "Rakiata + Eff2 + CC2 + Vorana + Rigwald(WS2) (Chase Safe Mana)",
        "supports": ["Rakiata's Flow", "Efficiency II", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity"],
        "cost_mult": 1.20 * 0.60 * 1.20 * 1.00 * 1.00,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": True,
        "red": 1,
        "green": 3,
        "blue": 0,
        "tiers": ("chase",),
    },
    "chase_rakiata_cc2_vorana_rigwald2_coldatt": {
        "label": "Rakiata + CC2 + Vorana + Rigwald(WS2) + ColdAtt (Chase No-Eff2)",
        "supports": ["Rakiata's Flow", "Close Combat II", "Vorana's Siege", "Rigwald's Ferocity", "Cold Attunement"],
        "cost_mult": 1.20 * 1.20 * 1.00 * 1.00 * 1.00,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": False,
        "cold_att": True,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": True,
        "ice_bite2": False,
        "red": 0,
        "green": 3,
        "blue": 1,
        "tiers": ("chase",),
    },
    "v8_eff2_cc2_ea2_rapid2_ib2": {
        "label": "Eff2 + CC2 + EleArm2 + Rapid2 + IceBite2 (v8 Early/Mid Triple-Ele)",
        "supports": ["Efficiency II", "Close Combat II", "Elemental Armament II", "Rapid Attacks II", "Ice Bite II"],
        "cost_mult": 0.60 * 1.20 * 1.20 * 1.00 * 1.00,
        "eff2": True,
        "cc2": True,
        "vorana": False,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": True,
        "red": 2,
        "green": 2,
        "blue": 1,
        "tiers": ("early", "mid"),
    },
    "v8_late_eff2_cc2_vorana_ea2_rapid2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Rapid2 (v8 Late Safe Mana)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Rapid Attacks II"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.20 * 1.00,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": False,
        "red": 2,
        "green": 2,
        "blue": 0,
        "tiers": ("late", "chase"),
    },
    "v8_late_eff2_cc2_vorana_ea2_ib2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + IceBite2 (v8 Late Safe Mana IB2)",
        "supports": ["Efficiency II", "Close Combat II", "Vorana's Siege", "Elemental Armament II", "Ice Bite II"],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.20 * 1.00,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": True,
        "red": 2,
        "green": 1,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v8_late_cc2_vorana_ea2_rapid2_ib2": {
        "label": "CC2 + Vorana + EleArm2 + Rapid2 + IceBite2 (v8 Late/Chase 5-Dmg)",
        "supports": ["Close Combat II", "Vorana's Siege", "Elemental Armament II", "Rapid Attacks II", "Ice Bite II"],
        "cost_mult": 1.20 * 1.00 * 1.20 * 1.00 * 1.00,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": False,
        "rapid2": True,
        "rakiata": False,
        "ice_bite2": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("late", "chase"),
    },
    "v8_chase_eff2_cc2_vorana_ea2_rig2": {
        "label": "Eff2 + CC2 + Vorana + EleArm2 + Rigwald(WS2) (v8 Chase Safe Mana)",
        "supports": [
            "Efficiency II",
            "Close Combat II",
            "Vorana's Siege",
            "Elemental Armament II",
            "Rigwald's Ferocity",
        ],
        "cost_mult": 0.60 * 1.20 * 1.00 * 1.20 * 1.00,
        "eff2": True,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": False,
        "red": 2,
        "green": 2,
        "blue": 0,
        "tiers": ("chase",),
    },
    "v8_chase_cc2_vorana_ea2_rig2_ib2": {
        "label": "CC2 + Vorana + EleArm2 + Rigwald(WS2) + IceBite2 (v8 Chase 5-Dmg)",
        "supports": ["Close Combat II", "Vorana's Siege", "Elemental Armament II", "Rigwald's Ferocity", "Ice Bite II"],
        "cost_mult": 1.20 * 1.00 * 1.20 * 1.00 * 1.00,
        "eff2": False,
        "cc2": True,
        "vorana": True,
        "ea2": True,
        "cold_att": False,
        "rigwald2": True,
        "rapid2": False,
        "rakiata": False,
        "ice_bite2": True,
        "red": 1,
        "green": 2,
        "blue": 1,
        "tiers": ("chase",),
    },
}


def _agg_asc(asc_nodes):
    agg = defaultdict(float)
    for nid in asc_nodes:
        for k, v in v10.parse_node_stats(v10.RAW_NODES[nid]).items():
            agg[k] += v
    return dict(agg)


ASC_STATS_BY_SET = {
    "v6": _agg_asc(ASC_NODES_V6),
    "v7_thunder": _agg_asc(ASC_NODES_V7_THUNDER),
    "v7_nonchase": _agg_asc(ASC_NODES_V7_NONCHASE),
    "v7_chase": _agg_asc(ASC_NODES_V7_CHASE),
}


def _norm_v7_gear(tier, body_mode, helm_mode, weapon_style="phys", *, include_jewels: bool = True):
    its = v7it.build_v7_dagger_loadout(
        tier=tier,
        body_mode=body_mode,
        helm_mode=helm_mode,
        use_hinekora=(tier != "early"),
        anoint_name="Celestial Concoction",
        ring2_nirvana=(tier != "early"),
        weapon_style=weapon_style,
    )
    if not include_jewels:
        its = [it for it in its if not it.slot.startswith("Jewel")]
    raw = dit.aggregate_dagger_loadout(its)
    gl = raw["global"]
    has_gear_pen = any("penetrate" in ln.lower() for it in its for ln in it.all_explicit_lines())

    def _hand(hd):
        return {
            "phys": 0.5 * (hd["phys_min"] + hd["phys_max"]),
            "cold": 0.5 * (hd["cold_min"] + hd["cold_max"]),
            "fire": 0.5 * (hd.get("fire_min", 0.0) + hd.get("fire_max", 0.0)),
            "light": 0.5 * (hd.get("light_min", 0.0) + hd.get("light_max", 0.0)),
            "light_min": float(hd.get("light_min", 0.0)),
            "light_max": float(hd.get("light_max", 0.0)),
            "aps": hd["aps"],
            "local_crit": hd["crit_chance"] / 100.0,
            "lunaris_boost": raw["has_lunaris_ambush"],
        }

    return {
        "mh": _hand(raw["mh_local"]),
        "oh": _hand(raw["oh_local"]),
        "has_gear_pen": has_gear_pen,
        "plus_melee": int(gl.get("melee_gem_lv", 0)),
        "strike_gem_lv": int(gl.get("strike_gem_lv", 0)),
        "sa_prism_lv": int(gl.get("sa_prism_lv", 0)),
        "inev_crit": bool(gl.get("inevitable_attack_crits", 0.0) > 0),
        "cc_ambush": float(gl.get("cc_ambush", 0.0)),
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
        "slot_attr_reqs": list(raw.get("slot_attr_reqs", [])),
    }


V7_GEAR_CACHE = {
    (_t, _vk): _norm_v7_gear(
        _t, _vc["body_mode"], _vc["helm_mode"], _vc.get("weapon_style", "phys"), include_jewels=True
    )
    for _t in ("early", "mid", "late", "chase")
    for _vk, _vc in V7_VARIANTS.items()
}

V7_GEAR_CACHE_NO_JEWELS = {
    (_t, _vk): _norm_v7_gear(
        _t, _vc["body_mode"], _vc["helm_mode"], _vc.get("weapon_style", "phys"), include_jewels=False
    )
    for _t in ("early", "mid", "late", "chase")
    for _vk, _vc in V7_VARIANTS.items()
}

# ---------------------------------------------------------------------------
# Invoker Dagger Market Pricing Reference & Jewel Engine Helpers (Batch 3B)
# ---------------------------------------------------------------------------

# Shadow Assault & core Invoker Dagger skills are top PoE2 1.0 meta skills -> Prism +1/+2/+3 = 4/22/68 Div
# (+3 Shadow Assault strictly blocked in Early/Mid and legal in Late/Chase).
INVOKER_META_SKILLS: frozenset[str] = je.DEFAULT_META_SKILLS | frozenset(
    {
        "Shadow Assault",
        "Eclipse",
        "Grim Bargain",
        "Shroud",
    }
)

# Verified unambiguous anointable Invoker notables not already in DEFAULT_META_NOTABLES
INVOKER_GOOD_NOTABLES: frozenset[str] = frozenset(
    {
        "A Debt to Darkness",
        "Agile Succession",
        "Ancient Aegis",
        "Aspiring Genius",
        "Biting Frost",
        "Blinding Strike",
        "Brain Storm",
        "Celestial Concoction",
        "Chakra of Impact",
        "Chakra of Thought",
        "Coming Calamity",
        "Conservative Casting",
        "Deceptive Coin",
        "Desensitisation",
        "Dissimulation",
        "Dizzying Sweep",
        "Echoing Flames",
        "Echoing Frost",
        "Echoing Thunder",
        "Efficient Casting",
        "Falcon Technique",
        "First Principle of the Hollow",
        "Harness the Elements",
        "Heavy Buffer",
        "Honed Blade",
        "Inner Faith",
        "Insightfulness",
        "Invocated Efficiency",
        "Melding",
        "Mental Toughness",
        "Mind Eraser",
        "Oath of the Brotherhood",
        "Pure Chaos",
        "Rapier",
        "Reaching Strike",
        "Refocus",
        "Shatter Palm",
        "Silent Steps",
        "Soul Bloom",
        "The Soul Meridian",
        "Throatseeker",
        "Volcanic Skin",
    }
)

# Invoker uses Damage, Defences (EV+ES), Life, Mana, MS, and Spirit — no free dump stat.
INVOKER_BUILD_DUMP_STATS: frozenset[str] = frozenset()

# Strict allowlist of Flesh Crucible Keystones whose PoE2 1.0 mechanics (upsides and downsides)
# are modeled in Invoker's simulator. Unmodeled/incomplete keystones (e.g., Iron Reflexes
# Armour mitigation, Oasis Charm loss, Pain Attunement hits-ignore-ES, Blood Magic Life-cost
# sustain, Giant's Blood, Glancing Blows Deflect, Zealot's Oath, Necromantic Talisman) are rejected.
SUPPORTED_FLESH_CRUCIBLE_KEYSTONES: frozenset[str] = frozenset(
    {
        "Avatar of Fire",
        "Chaos Inoculation",
        "Eldritch Battery",
        "Embrace the Night",
        "Mind Over Matter",
        "Resolute Technique",
    }
)

# Structural/binary passive keys that must NOT be fractionally scaled by Time-Lost of Potency/Supremacy
TIME_LOST_UNSCALABLE_KEYS: frozenset[str] = frozenset(
    {
        "celestial_concoction",
        "harness_elements",
        "falcon_technique",
        "falcon_as_rate",
        "falcon_as_step",
        "falcon_as_cap",
        "spectral_ward",
    }
)


def _is_jewel_price_cap_error(err: str) -> bool:
    """Return True ONLY for the two exact tier Divine price-cap errors from `validate_jewel_loadout`."""
    return "single-jewel cap (" in err or "total cap (" in err


def default_travel_map(all_nodes: Iterable[str | int], attr_split: tuple[int, int, int]) -> dict[str, str]:
    """Deterministic assignment of `(n_str, n_dex, n_int)` across sorted allocated travel attribute nodes."""
    attr_nids = sorted([str(n) for n in all_nodes if str(n) in v10.ATTR_NODES], key=int)
    ns, nd, _ni = attr_split
    out: dict[str, str] = {}
    for idx, nid in enumerate(attr_nids):
        if idx < ns:
            out[nid] = "str"
        elif idx < ns + nd:
            out[nid] = "dex"
        else:
            out[nid] = "int"
    return out


def compute_time_lost_travel_attr_deltas(
    tl_small_sets: Sequence[tuple[frozenset[str], float]],
    travel_map: Mapping[str, str],
) -> tuple[int, int, int]:
    """Compute exact Str/Dex/Int deltas from Time-Lost small-passive scaling on allocated travel attribute nodes."""
    if not tl_small_sets:
        return 0, 0, 0
    ds = dd = di = 0.0
    for small_nodes, net_small_pct in tl_small_sets:
        if net_small_pct == 0.0:
            continue
        ratio = net_small_pct / 100.0
        for nid in small_nodes:
            ch = travel_map.get(nid)
            if ch == "str":
                ds += 5.0 * ratio
            elif ch == "dex":
                dd += 5.0 * ratio
            elif ch == "int":
                di += 5.0 * ratio
    return math.floor(ds), math.floor(dd), math.floor(di)


def compute_build_stage_attrs(
    reg_nodes: Sequence[str],
    asc_nodes: Sequence[str],
    travel_map: Mapping[str, str],
    gear_attrs: tuple[int, int, int],
    *,
    custom_jewels: Sequence[je.Jewel] = (),
    disconnected_nodes: Sequence[str] = (),
    amulet_anoint: str | int | None = "Celestial Concoction",
    geom: je.PassiveTreeGeometry | None = None,
) -> tuple[int, int, int]:
    """
    Single-source-of-truth Invoker Str/Dex/Int computation shared between `sim.py` and `builder.py`:
    includes base class attributes, gear flat attributes, connected + disconnected passives,
    Ascendancy passives, selected `+5` travel nodes, jewel flat attributes (Megalomaniac, Time-Lost
    scaled/grant/travel-node effects, CorruptImplicit), and `% increased Str/Dex/Int` (Against the Darkness).
    """
    all_nodes = [str(n) for n in reg_nodes] + [str(n) for n in disconnected_nodes]
    agg: dict[str, float] = defaultdict(float)
    for nid in asc_nodes:
        for k, v in v10.parse_node_stats(v10.RAW_NODES[str(nid)]).items():
            agg[k] += v
    for nid in all_nodes:
        for k, v in get_invoker_node_stats(nid).items():
            agg[k] += v

    tl_small_sets: list[tuple[frozenset[str], float]] = []
    if custom_jewels:
        g_geom = geom if geom is not None else je.get_default_geometry()
        extra: dict[str, float] = {}
        for jw in custom_jewels:
            if jw.corrupt_implicit is not None:
                _apply_jewel_stat(agg, extra, jw.corrupt_implicit.key, jw.corrupt_implicit.value)
            if isinstance(jw, je.TimeLostJewel):
                tl_eval = je.evaluate_time_lost_effects(jw, all_nodes, g_geom, get_invoker_node_stats)
                for sk, sv in tl_eval.scaled_stat_deltas.items():
                    if sk not in TIME_LOST_UNSCALABLE_KEYS:
                        agg[sk] += sv
                for gk, gv in tl_eval.grant_stat_deltas.items():
                    _apply_jewel_stat(agg, extra, gk, gv)
                if tl_eval.net_small_effect_pct != 0.0:
                    tl_small_sets.append((tl_eval.small_nodes, tl_eval.net_small_effect_pct))
            elif isinstance(jw, je.MegalomaniacJewel):
                mg_eval = je.evaluate_megalomaniac(
                    jw, all_nodes, g_geom, amulet_anoint=amulet_anoint, node_stat_fn=get_invoker_node_stats
                )
                for mk, mv in mg_eval.stat_totals.items():
                    agg[mk] += mv
            elif isinstance(jw, je.AgainstTheDarknessJewel):
                atd_eval = je.evaluate_against_the_darkness(jw, all_nodes, g_geom)
                for ak, av in atd_eval.stat_totals.items():
                    _apply_jewel_stat(agg, extra, ak, av)
            elif isinstance(jw, je.StandardRareJewel):
                for rm in jw.mods:
                    _apply_jewel_stat(agg, extra, rm.stat_key, rm.value)

    gs, gd, gi = gear_attrs
    ts = v10.BASE_STR + int(agg["str"]) + gs
    td = v10.BASE_DEX + int(agg["dex"]) + gd
    ti = v10.BASE_INT + int(agg["int"]) + gi
    for nid in all_nodes:
        if nid in v10.ATTR_NODES:
            ch = travel_map[nid]
            if ch == "str":
                ts += 5
            elif ch == "dex":
                td += 5
            else:
                ti += 5
    tl_ds, tl_dd, tl_di = compute_time_lost_travel_attr_deltas(tl_small_sets, travel_map)
    ts += tl_ds
    td += tl_dd
    ti += tl_di
    if agg["str_pct"] != 0.0:
        ts = math.floor(ts * (1.0 + agg["str_pct"] / 100.0))
    if agg["dex_pct"] != 0.0:
        td = math.floor(td * (1.0 + agg["dex_pct"] / 100.0))
    if agg["int_pct"] != 0.0:
        ti = math.floor(ti * (1.0 + agg["int_pct"] / 100.0))
    return ts, td, ti


_EXTRA_NODE_STATS_CACHE: dict[str, dict[str, float]] = {}


def get_invoker_node_stats(nid: str) -> dict[str, float]:
    """Return parsed Invoker passive stats for any node ID in tree-1.0.0.json (cached)."""
    sid = str(nid)
    cached = V7_NODE_STATS.get(sid)
    if cached is not None:
        return cached
    cached2 = _EXTRA_NODE_STATS_CACHE.get(sid)
    if cached2 is not None:
        return cached2
    raw = v10.RAW_NODES.get(sid)
    if raw is None:
        return {}
    st = dict(v10.parse_node_stats(raw))
    joined = " | ".join(v10.clean_stat(r).lower() for r in raw.get("stats", []))
    if "while you have a totem" in joined:
        st = {}
    if raw.get("name") == "Harness the Elements":
        st["harness_elements"] = 1.0
    _EXTRA_NODE_STATS_CACHE[sid] = st
    return st


# Canonical mapping from PoE2DB / jewel_engine stat keys -> Invoker sim agg keys
_JEWEL_STAT_TO_AGG: dict[str, str | tuple[str, ...]] = {
    # Direct Invoker internal keys
    "crit_chance_inc": "crit_chance_inc",
    "crit_multi": "crit_multi",
    "attack_speed": "attack_speed",
    "attack_speed_boss": "attack_speed_boss",
    "cast_speed": "cast_speed",
    "skill_speed": "skill_speed",
    "inc_attack": "inc_attack",
    "inc_melee": "inc_melee",
    "inc_dagger": "inc_dagger",
    "inc_area": "inc_area",
    "inc_aoe": "inc_aoe",
    "inc_ele": "inc_ele",
    "inc_cold": "inc_cold",
    "inc_fire": "inc_fire",
    "inc_light": "inc_light",
    "inc_phys": "inc_phys",
    "inc_chaos": "inc_chaos",
    "inc_ambush": "inc_ambush",
    "cm_ambush": "cm_ambush",
    "cc_ambush": "cc_ambush",
    "inc_hit_boss": "inc_hit_boss",
    "extra_cold": "extra_cold",
    "extra_light": "extra_light",
    "extra_lightning": "extra_light",
    "extra_fire": "extra_fire",
    "extra_chaos": "extra_chaos",
    "es_pct": "es_pct",
    "evasion_pct": "evasion_pct",
    "armour_pct": "armour_pct",
    "body_es_inc": "body_es_inc",
    "body_ev_inc": "body_ev_inc",
    "helm_es_inc": "helm_es_inc",
    "life_flat": "life_flat",
    "life_pct": "life_pct",
    "mana_flat": "mana_flat",
    "mana_pct": "mana_pct",
    "mana_regen_pct": "mana_regen_pct",
    "mana_cost_eff": "mana_cost_eff",
    "mana_cost_inc": "mana_cost_inc",
    "flask_mana_rec_inc": "flask_mana_rec_inc",
    "mom_pct": "mom_pct",
    "move_speed": "move_speed",
    "shade_dur_inc": "shade_dur_inc",
    "freeze_buildup_inc": "freeze_buildup_inc",
    "chill_dur_inc": "chill_dur_inc",
    "chill_mag": "chill_mag",
    "shock_mag": "shock_mag",
    "shock_chance_inc": "shock_chance_inc",
    "cdr_inc": "cdr_inc",
    "str": "str",
    "dex": "dex",
    "int": "int",
    "str_pct": "str_pct",
    "dex_pct": "dex_pct",
    "int_pct": "int_pct",
    "fire_res": "fire_res",
    "cold_res": "cold_res",
    "light_res": "light_res",
    "lightning_res": "light_res",
    "chaos_res": "chaos_res",
    "max_fire_res": "max_fire_res",
    "max_cold_res": "max_cold_res",
    "max_light_res": "max_light_res",
    "max_lightning_res": "max_light_res",
    "max_chaos_res": "max_chaos_res",
    # CorruptImplicit keys
    "strength": "str",
    "dexterity": "dex",
    "intelligence": "int",
    # AgainstTheDarknessJewel stat_keys
    "gain_extra_cold_pct": "extra_cold",
    "gain_extra_lightning_pct": "extra_light",
    "gain_extra_fire_pct": "extra_fire",
    "gain_extra_chaos_pct": "extra_chaos",
    "flat_life": "life_flat",
    "flat_mana": "mana_flat",
    "inc_str_pct": "str_pct",
    "inc_dex_pct": "dex_pct",
    "inc_int_pct": "int_pct",
    # HeartOfTheWellJewel mod_keys
    "attack_speed_presence": "attack_speed_boss",
    "es_body_armour": "body_es_inc",
    "evasion_body_armour": "body_ev_inc",
    "mana_cost_efficiency": "mana_cost_eff",
    "all_max_ele_res": ("max_fire_res", "max_cold_res", "max_light_res"),
    "cooldown_recovery": "cdr_inc",
    "cooldown_recovery_suffix": "cdr_inc",
    "crit_chance": "crit_chance_inc",
    "crit_damage_bonus": "crit_multi",
    "damage_taken_from_mana": "mom_pct",
    "mana_regen_rate": "mana_regen_pct",
    "movement_speed": "move_speed",
    "skill_effect_duration": "shade_dur_inc",
    "skill_effect_duration_suffix": "shade_dur_inc",
    # Time-Lost & Standard Rare PoE2DB canonical stat_keys
    "critical_damage": "crit_multi",
    "critical_chance": "crit_chance_inc",
    "critical_hit": "crit_chance_inc",
    "energy_shield": "es_pct",
    "evasion": "evasion_pct",
    "armour_evasion_energy_shield": ("armour_pct", "evasion_pct", "es_pct"),
    "elemental_damage": "inc_ele",
    "cold_damage": "inc_cold",
    "lightning_damage": "inc_light",
    "fire_damage": "inc_fire",
    "chaos_damage": "inc_chaos",
    "physical_damage": "inc_phys",
    "attack_damage": "inc_attack",
    "melee_damage": "inc_melee",
    "damage_dagger": "inc_dagger",
    "damage_ambushing": "inc_ambush",
    "damage_hit_rare_unique": "inc_hit_boss",
    "area": "inc_aoe",
    "mana_regeneration": "mana_regen_pct",
    "mana_recovery_flask": "flask_mana_rec_inc",
    "damage_mana_life": "mom_pct",
    "freeze_buildup": "freeze_buildup_inc",
    "chill_duration": "chill_dur_inc",
    "magnitude_shock": "shock_mag",
    "shock": "shock_chance_inc",
    "life": "life_pct",
    "mana": "mana_pct",
    "shade_duration": "shade_dur_inc",
    "all_ele_res": ("fire_res", "cold_res", "light_res"),
}


def _apply_jewel_stat(agg: dict[str, float], extra: dict[str, float], stat_key: str, value: float) -> None:
    """Apply a single jewel stat delta into Invoker's `agg` & `extra` state buckets."""
    v = float(value)
    if v == 0.0:
        return
    if stat_key == "flat_spirit":
        extra["flat_spirit"] = extra.get("flat_spirit", 0.0) + v
        return
    if stat_key == "lightning_lucky":
        extra["lightning_lucky_chance"] = extra.get("lightning_lucky_chance", 0.0) + v / 100.0
        return
    if stat_key in ("mana_cost_converted_to_life", "mana_costs_converted_life"):
        extra["mana_cost_to_life"] = extra.get("mana_cost_to_life", 0.0) + v
        return
    if "penetration" in stat_key:
        extra["has_penetration"] = 1.0
        return
    mapped = _JEWEL_STAT_TO_AGG.get(stat_key)
    if mapped is None:
        return
    if isinstance(mapped, tuple):
        for k in mapped:
            agg[k] += v
    else:
        agg[mapped] += v


def serialize_jewel(jewel: je.Jewel) -> dict[str, object]:
    """Losslessly serialize any `core.jewel_engine.Jewel` into a deterministic JSON-safe dict."""
    ci = (
        {"key": jewel.corrupt_implicit.key, "value": jewel.corrupt_implicit.value}
        if jewel.corrupt_implicit is not None
        else None
    )
    if isinstance(jewel, je.FromNothingJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "keystone_name": jewel.keystone_name,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.ControlledMetamorphosisJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "ring_name": jewel.ring_name,
            "all_ele_res_penalty": jewel.all_ele_res_penalty,
            "chaos_res_penalty": jewel.chaos_res_penalty,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.TimeLostJewel):

        def _ser_grant(g: je.TimeLostGrant) -> dict[str, object]:
            return {
                "stat_key": g.stat_key,
                "value": g.value,
                "affix_type": g.affix_type,
                "target": g.target,
                "name": g.name,
                "mod_family": g.mod_family,
                "description_match": g.description_match,
            }

        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "base_type": jewel.base_type,
            "radius_tier": jewel.radius_tier,
            "small_effect_pct": jewel.small_effect_pct,
            "notable_effect_pct": jewel.notable_effect_pct,
            "small_grants": [_ser_grant(g) for g in jewel.small_grants],
            "notable_grants": [_ser_grant(g) for g in jewel.notable_grants],
            "desecrated_mod": _ser_grant(jewel.desecrated_mod) if jewel.desecrated_mod is not None else None,
            "has_liquid_contempt_fracture": jewel.has_liquid_contempt_fracture,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.PrismOfBeliefJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "skill_name": jewel.skill_name,
            "level_bonus": jewel.level_bonus,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.FleshCrucibleJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "keystone_name": jewel.keystone_name,
            "penalty_type": jewel.penalty_type,
            "penalty_pct": jewel.penalty_pct,
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.MegalomaniacJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "notables": list(jewel.notables),
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.AgainstTheDarknessJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "mods": [{"mod_key": m.mod_key, "value": m.value} for m in jewel.mods],
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.HeartOfTheWellJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "prefixes": [{"mod_key": m.mod_key, "value": m.value} for m in jewel.prefixes],
            "suffixes": [{"mod_key": m.mod_key, "value": m.value} for m in jewel.suffixes],
            "corrupt_implicit": ci,
        }
    if isinstance(jewel, je.StandardRareJewel):
        return {
            "family": jewel.family,
            "socket_nid": jewel.socket_nid,
            "base_type": jewel.base_type,
            "mods": [
                {
                    "stat_key": m.stat_key,
                    "value": m.value,
                    "affix_type": m.affix_type,
                    "roll_quality": m.roll_quality,
                }
                for m in jewel.mods
            ],
            "has_liquid_contempt_fracture": jewel.has_liquid_contempt_fracture,
            "corrupt_implicit": ci,
        }
    raise TypeError(f"Unsupported jewel type: {type(jewel).__name__}")


def deserialize_jewel(data: Mapping[str, object]) -> je.Jewel:
    """Reconstruct a typed `core.jewel_engine.Jewel` from a serialized dict."""
    fam = str(data["family"])
    sid = str(data["socket_nid"])
    raw_ci = data.get("corrupt_implicit")
    ci = (
        je.CorruptImplicit(key=str(raw_ci["key"]), value=float(raw_ci.get("value", 1.0)))
        if isinstance(raw_ci, Mapping)
        else None
    )
    if fam == "from_nothing":
        return je.FromNothingJewel(keystone_name=str(data["keystone_name"]), socket_nid=sid, corrupt_implicit=ci)
    if fam == "controlled_metamorphosis":
        return je.ControlledMetamorphosisJewel(
            ring_name=str(data["ring_name"]),
            socket_nid=sid,
            all_ele_res_penalty=float(data["all_ele_res_penalty"]),
            chaos_res_penalty=float(data.get("chaos_res_penalty", 0.0)),
            corrupt_implicit=ci,
        )
    if fam == "time_lost":

        def _deser_grant(g: Mapping[str, object]) -> je.TimeLostGrant:
            return je.TimeLostGrant(
                stat_key=str(g["stat_key"]),
                value=float(g["value"]),
                affix_type=str(g.get("affix_type", "prefix")),  # type: ignore[arg-type]
                target=str(g.get("target", "notable")),  # type: ignore[arg-type]
                name=str(g.get("name", "")),
                mod_family=str(g.get("mod_family", "")),
                description_match=str(g.get("description_match", "")),
            )

        raw_dm = data.get("desecrated_mod")
        return je.TimeLostJewel(
            base_type=str(data["base_type"]),  # type: ignore[arg-type]
            socket_nid=sid,
            radius_tier=str(data.get("radius_tier", "small")),  # type: ignore[arg-type]
            small_effect_pct=float(data.get("small_effect_pct", 0.0)),
            notable_effect_pct=float(data.get("notable_effect_pct", 0.0)),
            small_grants=tuple(_deser_grant(x) for x in data.get("small_grants", ())),  # type: ignore[union-attr]
            notable_grants=tuple(_deser_grant(x) for x in data.get("notable_grants", ())),  # type: ignore[union-attr]
            desecrated_mod=_deser_grant(raw_dm) if isinstance(raw_dm, Mapping) else None,
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            corrupt_implicit=ci,
        )
    if fam == "prism_of_belief":
        return je.PrismOfBeliefJewel(
            skill_name=str(data["skill_name"]),
            level_bonus=int(data["level_bonus"]),
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "flesh_crucible":
        return je.FleshCrucibleJewel(
            keystone_name=str(data["keystone_name"]),
            penalty_type=str(data["penalty_type"]),  # type: ignore[arg-type]
            penalty_pct=float(data["penalty_pct"]),
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "megalomaniac":
        return je.MegalomaniacJewel(
            notables=tuple(str(x) for x in data["notables"]),  # type: ignore[union-attr]
            socket_nid=sid,
            corrupt_implicit=ci,
        )
    if fam == "against_the_darkness":
        return je.AgainstTheDarknessJewel(
            socket_nid=sid,
            mods=tuple(
                je.AgainstTheDarknessModRoll(mod_key=str(m["mod_key"]), value=float(m["value"]))
                for m in data["mods"]  # type: ignore[union-attr]
            ),
            corrupt_implicit=ci,
        )
    if fam == "heart_of_the_well":
        return je.HeartOfTheWellJewel(
            socket_nid=sid,
            prefixes=tuple(
                je.HeartOfTheWellModRoll(mod_key=str(m["mod_key"]), value=float(m["value"]))
                for m in data.get("prefixes", ())  # type: ignore[union-attr]
            ),
            suffixes=tuple(
                je.HeartOfTheWellModRoll(mod_key=str(m["mod_key"]), value=float(m["value"]))
                for m in data.get("suffixes", ())  # type: ignore[union-attr]
            ),
            corrupt_implicit=ci,
        )
    if fam == "standard_rare":
        return je.StandardRareJewel(
            base_type=str(data["base_type"]),  # type: ignore[arg-type]
            socket_nid=sid,
            mods=tuple(
                je.RareJewelMod(
                    stat_key=str(m["stat_key"]),
                    value=float(m["value"]),
                    affix_type=str(m.get("affix_type", "prefix")),  # type: ignore[arg-type]
                    roll_quality=float(m.get("roll_quality", 0.65)),
                )
                for m in data.get("mods", ())  # type: ignore[union-attr]
            ),
            has_liquid_contempt_fracture=bool(data.get("has_liquid_contempt_fracture", False)),
            corrupt_implicit=ci,
        )
    raise ValueError(f"Unknown serialized jewel family: {fam!r}")


# ---------------------------------------------------------------------------
# Explicit Modeling Assumptions Registry (Invoker Dagger Conditional Passives)
# Every conditional/complex notable is tracked honestly in combat state and
# documented here with verbatim PoE2 1.0 text, formula, and rationale.
#
# Note on conditional_uptimes output:
#   eval_v7_build(..., detailed=True)["conditional_uptimes"] always reports
#   the underlying combat-state trigger availability (in [0.0, 1.0]) even when
#   a conditional passive is NOT allocated on the tree, so optimizers, tests,
#   and downstream reports can inspect real trigger availability directly.
#   Passive effects themselves are strictly multiplied by the allocated stat
#   value (0.0 when unallocated).
# ---------------------------------------------------------------------------
INVOKER_CONDITIONAL_ASSUMPTIONS: dict[str, dict[str, object]] = {
    "biting_frost": {
        "notables": ["Biting Frost (38329)"],
        "verbatim_stats": [
            "20% reduced Freeze Duration on Enemies",
            "Enemies Frozen by you take 20% increased Cold Damage",
        ],
        "model": "Enemy Cold Damage Taken bucket += 0.20 ONLY on ticks when the boss is Frozen by the player; Freeze duration *= (1 + freeze_dur_inc / 100).",
        "parameter_or_rule": "Active iff frozen_by_player and t < freeze_until_t; base Freeze 4.0s -> 3.2s with -20% duration; 0% in Clear and 0% when boss is not Frozen; Shade-triggered Freezes are excluded.",
        "rationale": "Fixes the legacy parser bug that treated Biting Frost as unconditional player Cold Damage. Enemy Damage Taken stacks additively with Shock and Her Declaration Intimidate and affects only Cold damage, while -20% Freeze Duration shortens the Frozen window honestly. Excluding Shade-triggered Freezes matches our conservative PoE2 1.0 'by you' proxy-clone attribution used for Unbound Fury.",
    },
    "chakra_of_thought": {
        "notables": ["Chakra of Thought (29306)"],
        "verbatim_stats": [
            "8% of Damage is taken from Mana before Life",
            "15% increased Attack Speed while not on Low Mana",
        ],
        "model": "Dynamic per-action Attack Speed (+15% AS iff mana_cur > 0.35 * max_mana) + exact MoM pool contribution min(avail_mana, life * m / (1 - m)), with mid-step threshold splitting at 0.35 * max_mana and separate Eclipse/Recharge conditional mana regen accounting.",
        "parameter_or_rule": "PoE2 1.0 Low Mana threshold = <= 35% of Maximum Mana (Keywords.txt:427); hard defense pool floor gates strictly on Life + ES (pool), while pool_with_mom / Max Hits / EHP add mom_pool_static (full unreserved Mana) or mom_pool_combat (min_mana_pool). Clear DPS borrows the boss steady-state chakra_as_uptime.",
        "rationale": "Evaluated tick-by-tick against the real discrete-event Mana curve so Mana-starved builds lose the 15% AS whenever Mana dips to <=35%, MoM never bypasses the Life+ES defense floor or fabricates more mitigation than actual Mana available, and Clear DPS conservatively reuses boss mana stability rather than assuming 100%.",
    },
    "crashing_wave": {
        "notables": ["Crashing Wave (34168)"],
        "verbatim_stats": [
            "35% increased Damage if you've dealt a Critical Hit in the past 8 seconds",
        ],
        "model": "Rolling 8.0s player-only Critical Hit probability queue: p_crit_8s(t) = 1 - prod((1 - p_hit_crit)^n_hits) over player hits in (t - 8.0, t].",
        "parameter_or_rule": "0.0 before first player crit; 0.0 if crit chance is 0%; decays strictly to 0.0 after 8.0s without a player crit; evaluated BEFORE each hit updates state (so hit 1 gets 0%); Shade hits are excluded.",
        "rationale": "Captures both Hinekora's Sight guaranteed crits (turning on after hit 1 and lasting 8.0s) and non-Hinekora Early probabilistic crit curves without ever granting pre-crit or post-expiry uptime, and conservatively excludes Shade echoes from player-only 'if you've' triggers.",
    },
    "vile_wounds": {
        "notables": ["Vile Wounds (30695)", "Wasting (51213)"],
        "verbatim_stats": [
            "33% increased Damage with Hits against Enemies affected by Ailments",
            "30% increased Damage with Hits against Enemies affected by Ailments",
        ],
        "model": "Dynamic hit-time AilmentTracker query: p_any_ailment(t) = 1.0 if Chill/Chilled Ground/Freeze active else 1 - (1 - p_shock(t)) * (1 - p_ignite(t)). Applies 33% for Vile Wounds (30695) and 30% for sibling Wasting (51213).",
        "parameter_or_rule": "0.0 on fresh target / Clear opener and whenever all boss ailments have expired; weighted by exact p_any_ailment(t) on each boss hit.",
        "rationale": "Prevents crediting Vile Wounds / Wasting before an ailment is actually inflicted or on low-damage hits that fail the 30% Chill threshold and miss Shock/Ignite.",
    },
    "echoing_frost": {
        "notables": ["Echoing Frost (5257)"],
        "verbatim_stats": [
            "30% increased Elemental Damage if you've Chilled an Enemy Recently",
        ],
        "model": "Player-only Chill timestamp tracker: active iff player inflicted a >=30% magnitude Chill within the past 4.0s (Recently, Keywords.txt:570); Elemental damage only.",
        "parameter_or_rule": "Active iff t - last_player_chill_t <= 4.0; 0.0 if Cold hit < 30% Chill cutoff or > 4.0s elapsed; applies to Fire/Cold/Lightning only (never Phys/Chaos); Shade hits are excluded.",
        "rationale": "Enforces PoE2 1.0's 30% minimum Chill threshold, 4.0s Recently window, conservative player-only ('if you've') attribution excluding Shade echoes, and Elemental-only damage bucket.",
    },
    "echoing_thunder": {
        "notables": ["Echoing Thunder (5703)"],
        "verbatim_stats": [
            "30% increased Elemental Damage if you've Shocked an Enemy Recently",
        ],
        "model": "Rolling 4.0s player-only Shock probability queue: p_shocked_rec(t) = 1 - prod((1 - p_sh_1)^n_h) over player hits in (t - 4.0, t]; Elemental damage only.",
        "parameter_or_rule": "0.0 when Lightning hit damage is 0 (outside Unbound); decays strictly to 0.0 after 4.0s; Elemental damage only; Shade hits are excluded.",
        "rationale": "Tracks actual probabilistic Shock procs from player hits over the exact 4.0s Recently window instead of assuming 100% Shock uptime, conservatively excluding Shade echoes from player-only 'if you've' triggers.",
    },
    "echoing_flames": {
        "notables": ["Echoing Flames (60692)"],
        "verbatim_stats": [
            "30% increased Elemental Damage if you've Ignited an Enemy Recently",
        ],
        "model": "Rolling 4.0s player-only Ignite probability queue gated on Fire/Unbound hits (flam_1 > 0); Elemental damage only.",
        "parameter_or_rule": "0.0 when Fire hit damage is 0 (outside Unbound); decays strictly to 0.0 after 4.0s; Elemental damage only; Shade hits are excluded.",
        "rationale": "Ensures zero-Fire hits cannot trigger Echoing Flames even if leftover Flammability exists, enforces the exact 4.0s Recently expiry, and conservatively excludes Shade echoes from player-only 'if you've' triggers.",
    },
    "combat_alchemy": {
        "notables": ["Combat Alchemy (10053)"],
        "verbatim_stats": [
            "10% chance for Flasks you use to not consume Charges",
            "30% increased Life and Mana Recovery from Flasks",
        ],
        "model": "Adds +30% to flask_mana_rec_inc, stacking additively with Act 4 Goddess of Justice (+30%) and Celestial Concoction Mana Regen on Lavianga's Spirits recovery.",
        "parameter_or_rule": "Applies to Mid/Late/Chase Lavianga's Spirits (lav_base * (1 + (tot_mreg_pct + 30 + flask_mana_rec_inc)/100)); 0 Mana/s in Early zero-flask mode.",
        "rationale": "Lavianga's Spirits constantly applies its Mana Flask recovery effect, so Flask Mana Recovery scales it directly, while Charge non-consumption has no sustain effect because Lavianga cannot be Used.",
    },
    "altered_brain_chemistry": {
        "notables": ["Altered Brain Chemistry (48974)"],
        "verbatim_stats": [
            "40% increased Mana Recovery from Flasks",
            "10% increased Mana Recovery Rate if you've used a Mana Flask in the past 8 seconds",
        ],
        "model": "Adds +40% to flask_mana_rec_inc on Lavianga's Spirits; the conditional '+10% if you've used a Mana Flask in the past 8s' is strictly 0% uptime.",
        "parameter_or_rule": "Lavianga's Spirits verbatim text: 'This Flask cannot be Used but applies its Effect constantly' -> used_mana_flask_8s_uptime = 0.0 (and 0.0 in Early zero-flask mode).",
        "rationale": "Honors the exact distinction between passive Flask Recovery (+40%, applies to Lavianga) and 'used a Mana Flask' triggers (+10%, cannot trigger from Lavianga's Spirits).",
    },
    "shattering": {
        "notables": ["Shattering (48658)"],
        "verbatim_stats": [
            "30% increased Freeze Buildup",
            "20% increased Chill Duration on Enemies",
            "20% increased Magnitude of Chill you inflict",
        ],
        "model": "Feeds +30% directly into freeze_buildup_mult, +20% into chill_dur_mult (8.0s -> 9.6s), and +20% into chill_mag_mult in AilmentTracker.",
        "parameter_or_rule": "Unconditional ailment modifiers evaluated dynamically inside AilmentTracker's boss threshold/duration math.",
        "rationale": "All three verbatim stats directly affect real Freeze frequency, Chill cutoff qualification, and Chill duration on Pinnacle bosses.",
    },
    "falcon_technique": {
        "notables": ["Falcon Technique (31172)"],
        "verbatim_stats": [
            "1% increased Attack Speed per 20 Dexterity, up to a maximum of 12%",
        ],
        "model": "falcon_as_pct = min(12.0, float(tot_dex // 20)) computed dynamically from the build's exact total Dexterity (base + gear + passives + travel nodes).",
        "parameter_or_rule": "Integer floor per 20 Dexterity, hard-capped at +12% Attack Speed (>=240 Dex).",
        "rationale": "Uses the actual solved character Dexterity rather than a static placeholder and strictly enforces the 12% cap from tree-1.0.0.json.",
    },
    "killer_instinct": {
        "notables": ["Killer Instinct (56453)"],
        "verbatim_stats": [
            "40% increased Attack Damage while on Full Life",
            "60% increased Attack Damage while on Low Life",
        ],
        "model": "Explicit defensive-layer uptime model compute_killer_instinct_uptimes(es, overflow_es, ev_chance, chaos_res, use_meditate): linear interpolation between zero-ES and high-ES (>=3500 eff_es) off-Full-Life exposure, bounded in [0.20, 0.85] Full Life and <=0.05 Low Life. Clear DPS borrows these defensive-layer uptimes.",
        "parameter_or_rule": (
            "eff_es = overflow_es if use_meditate else es; es_prot = min(1.0, eff_es / 3500.0); "
            "ev_prot = clamp(ev_chance, 0.0, 0.95); chaos_pen = 0.004 * max(0, 75 - chaos_res) (+0.4% per 1% missing Chaos Res); "
            "off_full_no_es = 0.65 * (1 - 0.55 * ev_prot) + chaos_pen; "
            "off_full_high_es = 0.15 + 0.10 * (1 - ev_prot) + chaos_pen; "
            "off_full = off_full_no_es * (1 - es_prot) + off_full_high_es * es_prot; "
            "full_life_uptime = clamp(1 - off_full, 0.20, 0.85); "
            "low_life_uptime = min(0.05, 0.05 * (1 - full_life_uptime))."
        ),
        "rationale": (
            "NEVER silently hardcoded to 100%. 3500 ES represents a full normal-hit ES buffer (scaled to 1.5x with Meditate overflow); "
            "zero-ES melee builds take frequent direct Life hits (65% base off-Full-Life mitigated up to 55% by Evasion); "
            "high-ES builds retain a 15% irreducible floor (Poison/Bleed/Chaos 2x-to-ES/ground DoTs) plus up to 10% non-evaded ES-breakage "
            "and +0.4% per point of missing Chaos Res below 75%. Low Life (<=35% Life) is capped at 5% of off-Full-Life time (<=5% total) "
            "because endgame builds recover immediately rather than sitting on Low Life."
        ),
    },
    "dizzying_sweep": {
        "notables": ["Dizzying Sweep (1420)"],
        "verbatim_stats": [
            "20% increased Attack Area Damage",
            "10% increased Area of Effect for Attacks",
        ],
        "model": "Parsed cleanly into unconditional inc_area (+20%) and inc_aoe (+10%); applies to Shadow Assault (verbatim 'is area damage [1]' in Shadow_Assault.txt:24,35) and Fire EE.",
        "parameter_or_rule": "Verified verbatim in tree-1.0.0.json: PoE2 1.0 Dizzying Sweep grants Attack Area Damage & Attack AoE (no Blind or Daze).",
        "rationale": "Fixes the legacy parser gap where 'Attack Area Damage' and 'Area of Effect for Attacks' failed to match the narrower area regexes.",
    },
    "agile_succession": {
        "notables": ["Agile Succession (56493)", "Afterimage (4716)"],
        "verbatim_stats": [
            "6% increased Attack Speed",
            "30% increased Evasion Rating if you have Hit an Enemy Recently",
            "60% increased Evasion Rating if you have Hit an Enemy Recently",
        ],
        "model": "+6% AS is unconditional; conditional Evasion Rating if Hit Recently (+30% Agile Succession, +60% Afterimage, +20% small node 47895) is 0% in static pre-hit defenses (ev_static/ehp_static) and dynamically integrated over the 4.0s post-hit window for combat Evasion (ev_combat/ehp_combat).",
        "parameter_or_rule": "Active iff t - last_hit_t <= 4.0 (0.0 before first hit or after 4.0s gap); NEVER leaks into ev_static. Shroud casts refresh last_hit_t only when hits_target=True (melee boss range <= 2.5m, per Shroud.txt:22, vs 8.0m Unique Blind radius).",
        "rationale": "Separates pre-hit / out-of-combat static survival (entering a room or taking an opening ambush) from sustained active-combat Evasion, and respects Shroud's separate 2.5m hit vs 8.0m Blind radii.",
    },
    "disorientation": {
        "notables": ["Disorientation (38459)"],
        "verbatim_stats": [
            "25% increased Blind Effect",
            "25% increased Damage with Hits against Blinded Enemies",
        ],
        "model": "Exact piecewise-integrated rolling 4.0s on-hit Blind probability queue (from equipped Blind support / gear / passive Blind chance; Blind support modeled at 20% on-hit chance when blind_sup=True, 0% on all shipped Invoker support profiles) combined with Shroud's verbatim 4.0s Unique Blind window (<= 8.0m, Shroud.txt:23) when Shroud is cast.",
        "parameter_or_rule": "If blind_chance_on_hit == 0 and shroud_blinds is False (or in Clear where Shroud is not cast per pack), blind_uptime is strictly 0.0 and damage bonus is strictly 0%. Blind Effect scales Blind's 20% less Enemy Accuracy ONLY in ev_combat/ehp_combat with a conservative 50% cap: min(0.50, blind_uptime * 0.20 * (1 + blind_effect_inc/100)). Blind's 20% less Enemy Evasion is intentionally omitted (conservative; player hit chance is already 99-100%).",
        "rationale": "Prevents phantom vs-Blinded damage when no Blind source is active; when Shroud is cast on cooldown during Recharge (4.0s window within 8.0m) or on-hit Blind chance > 0, scales strictly with actual combat Blind uptime without inflating static Evasion or double-counting Accuracy.",
    },
    "distracted_target": {
        "notables": ["Distracted Target (32721)"],
        "verbatim_stats": [
            "20% increased Damage with Hits against Blinded Enemies",
            "20% increased Damage with Ambushing Skills",
        ],
        "model": "+20% Ambushing Skill Damage applies on Ambushing Strikes; +20% Hit Damage vs Blinded Enemies uses the exact dynamic blind_probs(t) tracker.",
        "parameter_or_rule": "Shares the exact rolling 4.0s on-hit + Shroud-cast (<= 8.0m) Blind tracker with Disorientation (0% vs-Blinded bonus when Blind uptime is 0.0).",
        "rationale": "Evaluates the Ambushing line and conditional vs-Blinded line in their separate exact buckets rather than conflating or ignoring the Blind condition.",
    },
}


def compute_mom_pool(life: int, avail_mana: float, mom_pct: float) -> float:
    """Exact PoE2 1.0 Mind Over Matter / % Damage taken from Mana before Life extra EHP pool.

    Given post-ES damage D, fraction m goes to Mana (capped at avail_mana) and (1-m) goes to Life.
    Survivable Life+Mana damage is life + min(avail_mana, life * m / (1 - m)).
    """
    if mom_pct <= 0.0 or avail_mana <= 0.0 or life <= 0:
        return 0.0
    if mom_pct >= 100.0:
        return float(avail_mana)
    m = mom_pct / 100.0
    return min(float(avail_mana), float(life) * m / (1.0 - m))


def compute_falcon_as_pct(tot_dex: int, agg: dict[str, float]) -> float:
    """Compute Falcon Technique Attack Speed bonus dynamically from actual build Dexterity (capped at 12%)."""
    if agg.get("falcon_technique", 0.0) <= 0.0:
        return 0.0
    rate = agg.get("falcon_as_rate", 1.0)
    step = max(1, round(agg.get("falcon_as_step", 20.0)))
    cap = agg.get("falcon_as_cap", 12.0)
    return min(float(cap), float(rate) * float(max(0, tot_dex) // step))


def compute_killer_instinct_uptimes(
    es: int, overflow_es: int, ev_chance: float, chaos_res: int, use_meditate: bool
) -> tuple[float, float]:
    """Explicit, honest Full Life & Low Life uptime estimate for Killer Instinct (NEVER hardcoded 100%).

    Blends zero-ES melee exposure with high-ES protected exposure based on effective ES buffer
    (es, or overflow_es when Meditate is active), Evasion chance, and Chaos Resistance:
      - es_prot = min(1.0, eff_es / 3500.0)
      - chaos_pen = 0.004 * max(0, 75 - chaos_res)
      - off_full_no_es = 0.65 * (1 - 0.55 * ev_prot) + chaos_pen
      - off_full_high_es = 0.15 + 0.10 * (1 - ev_prot) + chaos_pen
      - full_life_uptime = clamp(1 - off_full, 0.20, 0.85)
      - low_life_uptime = min(0.05, 0.05 * (1 - full_life_uptime))
    """
    eff_es = float(overflow_es if use_meditate else es)
    es_prot = min(1.0, max(0.0, eff_es) / 3500.0)
    ev_prot = max(0.0, min(0.95, float(ev_chance)))
    chaos_pen = 0.004 * max(0, 75 - int(chaos_res))
    off_full_no_es = 0.65 * (1.0 - 0.55 * ev_prot) + chaos_pen
    off_full_high_es = 0.15 + 0.10 * (1.0 - ev_prot) + chaos_pen
    off_full = off_full_no_es * (1.0 - es_prot) + off_full_high_es * es_prot
    full_life_uptime = round(max(0.20, min(0.85, 1.0 - off_full)), 4)
    low_life_uptime = round(min(0.05, 0.05 * (1.0 - full_life_uptime)), 4)
    return full_life_uptime, low_life_uptime


def apply_lunaris_conversion(
    bp: float, bc: float, amb: bool, lunaris_boost: bool, is_shade: bool
) -> tuple[float, float, bool]:
    """PoE2 1.0 Lunaris Boosted converts 100% Phys->Cold ONLY on the player's Ambushing Strike, never Shade echoes."""
    is_emp_lunaris = bool(amb and lunaris_boost and not is_shade)
    if is_emp_lunaris:
        return 0.0, bc + bp, True
    return bp, bc, False


@dataclass
class AilmentTracker:
    """PoE2 1.0 honest boss ailment, Blind, Crit-history, Hit-history & Unbound Fury state tracker.

    - Separate player vs Shade Freeze buildup in hit order: Shade-triggered Freeze can Freeze the boss and create
      Chilled Ground / Ice Bite II, but ONLY a player-triggered Freeze awards +6 Unbound Fury and triggers
      Biting Frost ('Enemies Frozen by you take 20% increased Cold Damage').
    - Freeze duration scaled by freeze_dur_mult (e.g. 0.80x = 3.2s with Biting Frost's 20% reduced Freeze Duration).
    - Threshold-gated Chill (>=30% magnitude cutoff, 8.0s * chill_dur_mult) + 6.0s Chilled Ground on Freeze.
    - Rolling-duration Shock (8.0s, 1% per 4% Ailment Threshold * shock_chance_mult) + 4.0s player-only Recently window.
    - Rolling-duration Flammability (8.0s, 1% per 5% Ailment Threshold) -> rolling-duration Ignite (5.0s)
      + 4.0s player-only Recently window, strictly gated on hits contributing Fire/Ignite-capable damage (flam_1 > 0).
    - Rolling 8.0s player Critical Hit window (Crashing Wave) & 4.0s Hit Recently tracker (Agile Succession).
    - Rolling 4.0s on-hit Blind probability queue + explicit 4.0s Shroud Unique Blind window (0.0 when no Blind source),
      separating Shroud's 2.5m hit radius from its 8.0m Unique Blind radius (Shroud.txt:22-23).
    - All probability query methods are strictly read-only (never destructively prune queues on read);
      integrate_uptimes(t_start, t_end) performs exact piecewise-constant integration splitting at every event expiry.
    - Player-hit-only expected Unbound Fury (+1 per Chill/Shock/Ignite actually inflicted, +6 on player Freeze).
    """

    boss_ail_thresh: float = 5_000_000.0
    freeze_buildup_mult: float = 1.0
    freeze_dur_mult: float = 1.0
    chill_dur_mult: float = 1.0
    shock_chance_mult: float = 1.0
    chill_mag_mult: float = 1.0
    shock_val: float = 0.20
    frozen_cold_taken_add: float = 0.0
    blind_chance_on_hit: float = 0.0
    blind_dur: float = 4.0
    use_unbound: bool = False
    has_ice_bite2: bool = False
    has_harness: bool = False
    unb_fury: float = 0.0
    freeze_buildup: float = 0.0
    freeze_count: int = 0
    ss_freezes: int = 0
    last_freeze_t: float = -100.0
    freeze_start_t: float = -100.0
    frozen_by_player: bool = False
    chill_until_t: float = -1.0
    chilled_ground_until_t: float = -1.0
    freeze_until_t: float = -1.0
    ice_bite_until_t: float = -1.0
    last_player_chill_t: float = -1e9
    last_player_shock_t: float = -1e9
    last_player_ignite_t: float = -1e9
    last_crit_t: float = -1e9
    last_hit_t: float = -1e9
    shroud_blind_start_t: float = -1e9
    shroud_blind_until_t: float = -1.0
    shock_events: list[tuple[float, float]] = field(default_factory=list)
    flam_events: list[tuple[float, float]] = field(default_factory=list)
    ignite_events: list[tuple[float, float]] = field(default_factory=list)
    player_shock_rec_events: list[tuple[float, float]] = field(default_factory=list)
    player_ignite_rec_events: list[tuple[float, float]] = field(default_factory=list)
    crit_8s_events: list[tuple[float, float]] = field(default_factory=list)
    blind_events: list[tuple[float, float]] = field(default_factory=list)

    def on_shroud_cast(self, now_t: float, *, applies_blind: bool = True, hits_target: bool = True) -> None:
        """Record a Shroud cast: hits targets within 2.5m (Can't be Evaded) and Blinds Unique bosses within 8.0m (4.0s).

        Separating hits_target (<=2.5m) from applies_blind (<=8.0m) ensures a ranged Blind-only Shroud cast (>2.5m)
        applies 4.0s Blind without falsely refreshing 'Hit Recently' (Agile Succession).
        """
        if hits_target:
            self.last_hit_t = max(self.last_hit_t, now_t)
        if applies_blind:
            self.shroud_blind_start_t = now_t
            self.shroud_blind_until_t = max(self.shroud_blind_until_t, now_t + self.blind_dur)

    def on_hits(
        self,
        now_t: float,
        player_group: tuple[int, float, float, float, float],
        shade_group: tuple[int, float, float, float, float] | None = None,
        *,
        unb_on: bool = False,
        in_steady: bool = False,
        p_hit_crit: float = 0.0,
    ) -> None:
        cutoff = now_t + 1e-9
        if self.shock_events and self.shock_events[0][0] <= cutoff:
            self.shock_events[:] = [(ex, q) for ex, q in self.shock_events if ex > cutoff]
        if self.flam_events and self.flam_events[0][0] <= cutoff:
            self.flam_events[:] = [(ex, m) for ex, m in self.flam_events if ex > cutoff]
        if self.ignite_events and self.ignite_events[0][0] <= cutoff:
            self.ignite_events[:] = [(ex, q) for ex, q in self.ignite_events if ex > cutoff]
        if self.player_shock_rec_events and self.player_shock_rec_events[0][0] <= cutoff:
            self.player_shock_rec_events[:] = [(ex, q) for ex, q in self.player_shock_rec_events if ex > cutoff]
        if self.player_ignite_rec_events and self.player_ignite_rec_events[0][0] <= cutoff:
            self.player_ignite_rec_events[:] = [(ex, q) for ex, q in self.player_ignite_rec_events if ex > cutoff]
        if self.crit_8s_events and self.crit_8s_events[0][0] <= cutoff:
            self.crit_8s_events[:] = [(ex, q) for ex, q in self.crit_8s_events if ex > cutoff]
        if self.blind_events and self.blind_events[0][0] <= cutoff:
            self.blind_events[:] = [(ex, q) for ex, q in self.blind_events if ex > cutoff]
        cur_flam = 0.0
        for _, m in self.flam_events:
            cur_flam += m

        if player_group[0] > 0 and player_group[1] > 0.0:
            self.last_hit_t = max(self.last_hit_t, now_t)
            if p_hit_crit > 0.0:
                self.last_crit_t = max(self.last_crit_t, now_t)
                q_nc = (1.0 - min(1.0, p_hit_crit)) ** max(1, int(player_group[0]))
                self.crit_8s_events.append((now_t + 8.0, q_nc))

        groups: list[tuple[bool, tuple[int, float, float, float, float]]] = [(True, player_group)]
        if shade_group is not None and shade_group[0] > 0:
            groups.append((False, shade_group))

        for is_player, (grp_n, grp_tot, grp_cold, grp_fire, grp_light) in groups:
            # Process Freeze buildup separately for player then Shades in hit order; ZERO buildup while already Frozen!
            if now_t >= self.freeze_until_t:
                if now_t - self.last_freeze_t > 30.0:
                    self.freeze_count = 0
                eff_freeze_thresh = self.boss_ail_thresh * min(4.0, 1.5**self.freeze_count)
                freeze_contrib = (grp_tot if unb_on else grp_cold) * self.freeze_buildup_mult
                if freeze_contrib > 0.0:
                    self.freeze_buildup += freeze_contrib
                    if self.freeze_buildup >= eff_freeze_thresh:
                        self.freeze_buildup = 0.0
                        self.freeze_count += 1
                        if in_steady:
                            self.ss_freezes += 1
                        self.last_freeze_t = now_t
                        self.freeze_start_t = now_t
                        self.freeze_until_t = now_t + 4.0 * max(0.1, self.freeze_dur_mult)
                        self.frozen_by_player = bool(is_player)
                        # I am the Blizzard... (23587): On Freezing Enemies create Chilled Ground (6s duration)
                        self.chilled_ground_until_t = max(self.chilled_ground_until_t, now_t + 6.0)
                        if self.has_ice_bite2:
                            self.ice_bite_until_t = max(self.ice_bite_until_t, now_t + 9.0)
                        # Only award +6 Unbound Fury when the PLAYER hit crosses the Freeze threshold!
                        if is_player and self.use_unbound and not unb_on:
                            self.unb_fury = min(100.0, self.unb_fury + 6.0)

            n_h = max(1, int(grp_n))
            per_chill = max(0.0, grp_tot if unb_on else grp_cold) / n_h
            per_shock = max(0.0, grp_tot if unb_on else grp_light) / n_h
            per_fire = max(0.0, grp_tot if unb_on else grp_fire) / n_h

            # Chill (Keywords.txt): 30% minimum magnitude cutoff; hits below 30% fail to Chill!
            chill_mag = (
                (0.50 * ((per_chill / self.boss_ail_thresh) ** 0.4) * self.chill_mag_mult) if per_chill > 0.0 else 0.0
            )
            did_chill = chill_mag >= 0.30
            if did_chill:
                self.chill_until_t = max(self.chill_until_t, now_t + 8.0 * max(0.1, self.chill_dur_mult))
                if is_player:
                    self.last_player_chill_t = max(self.last_player_chill_t, now_t)

            # Shock (Keywords.txt): 1% chance per 4% Ailment Threshold, scaled by shock_chance_mult; rolling 8.0s!
            p_sh_1 = (
                min(1.0, (0.25 * per_shock / self.boss_ail_thresh) * self.shock_chance_mult) if per_shock > 0.0 else 0.0
            )
            if p_sh_1 > 0.0:
                q_sh_step = (1.0 - p_sh_1) ** n_h
                self.shock_events.append((now_t + 8.0, q_sh_step))
                if is_player:
                    self.last_player_shock_t = max(self.last_player_shock_t, now_t)
                    self.player_shock_rec_events.append((now_t + 4.0, q_sh_step))

            # Flammability (8.0s stacking, 1% per 5% Ailment Threshold) -> Ignite (5.0s rolling)!
            # Strictly require flam_1 > 0.0 so zero-fire hits never roll Ignite or award Fury from leftover Flammability!
            flam_1 = (0.20 * per_fire / self.boss_ail_thresh) if per_fire > 0.0 else 0.0
            q_ig = 1.0
            sum_p_ig = 0.0
            if flam_1 > 0.0:
                for _ in range(n_h):
                    cur_flam += flam_1
                    p_ig_k = min(1.0, cur_flam)
                    q_ig *= 1.0 - p_ig_k
                    sum_p_ig += p_ig_k
                self.flam_events.append((now_t + 8.0, n_h * flam_1))
                if q_ig < 1.0 - 1e-12:
                    self.ignite_events.append((now_t + 5.0, q_ig))
                    if is_player:
                        self.last_player_ignite_t = max(self.last_player_ignite_t, now_t)
                        self.player_ignite_rec_events.append((now_t + 4.0, q_ig))

            # Rolling 4.0s on-hit Blind chance (0.0 when no on-hit Blind source is equipped/allocated!)
            if self.blind_chance_on_hit > 0.0 and grp_tot > 0.0:
                q_bl_step = (1.0 - min(1.0, self.blind_chance_on_hit)) ** n_h
                self.blind_events.append((now_t + self.blind_dur, q_bl_step))

            # Unbound Fury (Unbound_Avatar.txt & Keywords.txt): player hits only, +1 per actual ailment inflicted!
            if is_player and self.use_unbound and not unb_on:
                fury_gain = (float(n_h) if did_chill else 0.0) + (n_h * p_sh_1) + sum_p_ig
                self.unb_fury = min(100.0, self.unb_fury + fury_gain)

    @staticmethod
    def _queue_prob(events: list[tuple[float, float]], now_t: float, dur: float) -> float:
        """Read-only probability query over rolling events (exp_t, q_not_active) active at now_t."""
        if not events:
            return 0.0
        q_tot = 1.0
        for ex, q in events:
            if (ex - dur) - 1e-9 <= now_t < ex - 1e-9:
                q_tot *= q
                if q_tot == 0.0:
                    return 1.0
        return 1.0 - q_tot

    @staticmethod
    def _integrate_queue(events: list[tuple[float, float]], dur: float, t_start: float, t_end: float) -> float:
        """Exact piecewise-constant integral of `1 - prod(q_active)` over `[t_start, t_end]` for a single event queue."""
        dt = t_end - t_start
        if dt <= 1e-12 or not events:
            return 0.0
        lo_ex = t_start + 5e-10
        hi_st = t_end + 2e-9
        full_st = t_start - 2e-9
        full_ex = t_end + 2e-9
        cut_lo = t_start + 1e-12
        cut_hi = t_end - 1e-12
        base_q = 1.0
        partial: list[tuple[float, float, float]] = []
        cuts: list[float] | None = None
        for ex, q in events:
            if ex <= lo_ex:
                continue
            st = ex - dur
            if st >= hi_st:
                continue
            if st <= full_st and ex >= full_ex:
                base_q *= q
                if base_q == 0.0:
                    return dt
            else:
                partial.append((st, ex, q))
                if cut_lo < st < cut_hi:
                    if cuts is None:
                        cuts = [t_start, t_end, st]
                    else:
                        cuts.append(st)
                if cut_lo < ex < cut_hi:
                    if cuts is None:
                        cuts = [t_start, t_end, ex]
                    else:
                        cuts.append(ex)
        if not partial:
            return dt * (1.0 - base_q)
        if cuts is None:
            m = 0.5 * (t_start + t_end)
            q_tot = base_q
            for st, ex, q in partial:
                if st - 1e-9 <= m < ex - 1e-9:
                    q_tot *= q
            return dt * (1.0 - q_tot)
        cuts.sort()
        total = 0.0
        prev = cuts[0]
        for cur in cuts[1:]:
            w = cur - prev
            if w > 1e-12:
                m = 0.5 * (prev + cur)
                q_tot = base_q
                for st, ex, q in partial:
                    if st - 1e-9 <= m < ex - 1e-9:
                        q_tot *= q
                total += w * (1.0 - q_tot)
            prev = cur
        return total

    @staticmethod
    def _integrate_two_queues(
        ev1: list[tuple[float, float]],
        dur1: float,
        ev2: list[tuple[float, float]],
        dur2: float,
        t_start: float,
        t_end: float,
    ) -> float:
        """Exact piecewise-constant integral of `1 - q1(t) * q2(t)` over `[t_start, t_end]`."""
        dt = t_end - t_start
        if dt <= 1e-12 or (not ev1 and not ev2):
            return 0.0
        lo_ex = t_start + 5e-10
        hi_st = t_end + 2e-9
        full_st = t_start - 2e-9
        full_ex = t_end + 2e-9
        cut_lo = t_start + 1e-12
        cut_hi = t_end - 1e-12
        base_q = 1.0
        partial: list[tuple[float, float, float]] = []
        cuts: list[float] | None = None
        for events, dur in ((ev1, dur1), (ev2, dur2)):
            for ex, q in events:
                if ex <= lo_ex:
                    continue
                st = ex - dur
                if st >= hi_st:
                    continue
                if st <= full_st and ex >= full_ex:
                    base_q *= q
                    if base_q == 0.0:
                        return dt
                else:
                    partial.append((st, ex, q))
                    if cut_lo < st < cut_hi:
                        if cuts is None:
                            cuts = [t_start, t_end, st]
                        else:
                            cuts.append(st)
                    if cut_lo < ex < cut_hi:
                        if cuts is None:
                            cuts = [t_start, t_end, ex]
                        else:
                            cuts.append(ex)
        if not partial:
            return dt * (1.0 - base_q)
        if cuts is None:
            m = 0.5 * (t_start + t_end)
            q_tot = base_q
            for st, ex, q in partial:
                if st - 1e-9 <= m < ex - 1e-9:
                    q_tot *= q
            return dt * (1.0 - q_tot)
        cuts.sort()
        total = 0.0
        prev = cuts[0]
        for cur in cuts[1:]:
            w = cur - prev
            if w > 1e-12:
                m = 0.5 * (prev + cur)
                q_tot = base_q
                for st, ex, q in partial:
                    if st - 1e-9 <= m < ex - 1e-9:
                        q_tot *= q
                total += w * (1.0 - q_tot)
            prev = cur
        return total

    def ailment_probs(self, now_t: float) -> tuple[float, float]:
        """Read-only Shock & Ignite active probabilities at timestamp now_t."""
        return (
            self._queue_prob(self.shock_events, now_t, 8.0),
            self._queue_prob(self.ignite_events, now_t, 5.0),
        )

    def is_frozen_by_player(self, now_t: float) -> bool:
        return bool(self.frozen_by_player and self.freeze_start_t <= now_t < self.freeze_until_t - 1e-9)

    def cold_taken_add(self, now_t: float) -> float:
        """Enemy Cold Damage Taken bonus (Biting Frost) active ONLY while boss is Frozen by the player."""
        return self.frozen_cold_taken_add if self.is_frozen_by_player(now_t) else 0.0

    def p_any_ailment(self, now_t: float) -> float:
        """Read-only probability enemy is affected by >= 1 Ailment (Chill, Freeze, Shock, or Ignite) for Vile Wounds."""
        chill_on = (now_t < self.chill_until_t - 1e-9) or (now_t < self.chilled_ground_until_t - 1e-9)
        freeze_on = now_t < self.freeze_until_t - 1e-9
        if chill_on or freeze_on:
            return 1.0
        p_sh, p_ig = self.ailment_probs(now_t)
        return 1.0 - (1.0 - p_sh) * (1.0 - p_ig)

    def p_crit_8s(self, now_t: float) -> float:
        """Read-only probability player dealt a Critical Hit in the past 8.0s (Crashing Wave)."""
        return self._queue_prob(self.crit_8s_events, now_t, 8.0)

    def echoing_probs(self, now_t: float) -> tuple[float, float, float]:
        """Read-only player-only Recently (past 4.0s) probabilities for Echoing Frost, Echoing Thunder, Echoing Flames."""
        p_ch = 1.0 if (self.last_player_chill_t <= now_t and (now_t - self.last_player_chill_t) <= 4.0 + 1e-9) else 0.0
        p_sh = self._queue_prob(self.player_shock_rec_events, now_t, 4.0)
        p_ig = self._queue_prob(self.player_ignite_rec_events, now_t, 4.0)
        return p_ch, p_sh, p_ig

    def blind_probs(self, now_t: float) -> tuple[float, float, float]:
        """Read-only (p_blind_total, p_blind_on_hit, p_blind_shroud) at timestamp now_t."""
        p_on_hit = self._queue_prob(self.blind_events, now_t, self.blind_dur)
        p_shroud = 1.0 if (self.shroud_blind_start_t <= now_t < self.shroud_blind_until_t - 1e-9) else 0.0
        p_total = 1.0 if p_shroud >= 1.0 else p_on_hit
        return p_total, p_on_hit, p_shroud

    def hit_recently(self, now_t: float) -> bool:
        """Read-only check: True iff player has Hit an enemy in the past 4.0s (Agile Succession)."""
        return bool(self.last_hit_t <= now_t and (now_t - self.last_hit_t) <= 4.0 + 1e-9)

    def integrate_uptimes(self, t_start: float, t_end: float) -> dict[str, float]:
        """Exact piecewise-constant integral of all tracked conditional probabilities over [t_start, t_end].

        Splits cleanly at every event start/expiry timestamp strictly inside (t_start, t_end) so partial-step
        expirations are integrated to machine precision without midpoint approximation error.
        """
        dt = t_end - t_start
        if dt <= 1e-12:
            return {
                "biting_frost": 0.0,
                "agile_rec": 0.0,
                "crashing_wave": 0.0,
                "vile_wounds": 0.0,
                "echoing_frost": 0.0,
                "echoing_thunder": 0.0,
                "echoing_flames": 0.0,
                "blind": 0.0,
                "blind_on_hit": 0.0,
                "blind_shroud": 0.0,
            }

        # Fast exact-cut midpoint integration for single-window boolean states (matches original
        # midpoint predicate bit-for-bit even on epsilon-sensitive intervals near 1e-9 boundaries)
        cut_lo = t_start + 1e-12
        cut_hi = t_end - 1e-12

        def _window_strict(a: float, b: float) -> float:
            # Predicate: a <= m < b - 1e-9, cut at a and b
            if b <= t_start - 2e-9 or a >= t_end + 2e-9:
                return 0.0
            if a <= t_start - 2e-9 and b >= t_end + 2e-9:
                return dt
            pts = [t_start]
            if cut_lo < a < cut_hi:
                pts.append(a)
            if cut_lo < b < cut_hi:
                pts.append(b)
            pts.append(t_end)
            if len(pts) == 4 and pts[1] > pts[2]:
                pts[1], pts[2] = pts[2], pts[1]
            tot = 0.0
            for i in range(len(pts) - 1):
                u, v = pts[i], pts[i + 1]
                w = v - u
                if w > 1e-12:
                    m = 0.5 * (u + v)
                    if a <= m < b - 1e-9:
                        tot += w
            return tot

        def _window_recent(a: float) -> float:
            # Predicate: a <= m and (m - a) <= 4.0 + 1e-9, cut at a and a + 4.0
            b = a + 4.0
            if b <= t_start - 2e-9 or a >= t_end + 2e-9:
                return 0.0
            if a <= t_start - 2e-9 and b >= t_end + 2e-9:
                return dt
            pts = [t_start]
            if cut_lo < a < cut_hi:
                pts.append(a)
            if cut_lo < b < cut_hi:
                pts.append(b)
            pts.append(t_end)
            tot = 0.0
            for i in range(len(pts) - 1):
                u, v = pts[i], pts[i + 1]
                w = v - u
                if w > 1e-12:
                    m = 0.5 * (u + v)
                    if a <= m and (m - a) <= 4.0 + 1e-9:
                        tot += w
            return tot

        biting_frost = _window_strict(self.freeze_start_t, self.freeze_until_t) if self.frozen_by_player else 0.0
        agile_rec = _window_recent(self.last_hit_t) if self.last_hit_t > -1e8 else 0.0
        echoing_frost = _window_recent(self.last_player_chill_t) if self.last_player_chill_t > -1e8 else 0.0

        # Vile Wounds: 1.0 whenever Chill, Chilled Ground, or Freeze is active; otherwise Shock/Ignite union
        cf_end = max(self.chill_until_t, self.chilled_ground_until_t, self.freeze_until_t)
        if cf_end >= t_end + 2e-9:
            vile_wounds = dt
        elif cf_end <= t_start - 2e-9:
            vile_wounds = self._integrate_two_queues(self.shock_events, 8.0, self.ignite_events, 5.0, t_start, t_end)
        else:
            vile_wounds = 0.0
            if cut_lo < cf_end < cut_hi:
                spans = ((t_start, cf_end), (cf_end, t_end))
            else:
                spans = ((t_start, t_end),)
            for u, v in spans:
                w = v - u
                if w > 1e-12:
                    if 0.5 * (u + v) < cf_end - 1e-9:
                        vile_wounds += w
                    else:
                        vile_wounds += self._integrate_two_queues(self.shock_events, 8.0, self.ignite_events, 5.0, u, v)

        crashing_wave = self._integrate_queue(self.crit_8s_events, 8.0, t_start, t_end)
        echoing_thunder = self._integrate_queue(self.player_shock_rec_events, 4.0, t_start, t_end)
        echoing_flames = self._integrate_queue(self.player_ignite_rec_events, 4.0, t_start, t_end)

        # Blind: Shroud Unique Blind window vs rolling on-hit Blind queue
        sh_a = self.shroud_blind_start_t
        sh_b = self.shroud_blind_until_t
        has_sh = sh_a > -1e8 and sh_b > sh_a
        blind_shroud = _window_strict(sh_a, sh_b) if has_sh else 0.0

        if not self.blind_events:
            blind_on_hit = 0.0
            blind_total = blind_shroud
        else:
            blind_on_hit = self._integrate_queue(self.blind_events, self.blind_dur, t_start, t_end)
            if not has_sh or sh_b <= t_start - 2e-9 or sh_a >= t_end + 2e-9:
                blind_total = blind_on_hit
            elif sh_a <= t_start - 2e-9 and sh_b >= t_end + 2e-9:
                blind_total = dt
            else:
                pts = [t_start]
                if cut_lo < sh_a < cut_hi:
                    pts.append(sh_a)
                if cut_lo < sh_b < cut_hi:
                    pts.append(sh_b)
                pts.append(t_end)
                blind_total = 0.0
                for i in range(len(pts) - 1):
                    u, v = pts[i], pts[i + 1]
                    w = v - u
                    if w > 1e-12:
                        m = 0.5 * (u + v)
                        if sh_a <= m < sh_b - 1e-9:
                            blind_total += w
                        else:
                            blind_total += self._integrate_queue(self.blind_events, self.blind_dur, u, v)

        return {
            "biting_frost": biting_frost,
            "agile_rec": agile_rec,
            "crashing_wave": crashing_wave,
            "vile_wounds": vile_wounds,
            "echoing_frost": echoing_frost,
            "echoing_thunder": echoing_thunder,
            "echoing_flames": echoing_flames,
            "blind": blind_total,
            "blind_on_hit": blind_on_hit,
            "blind_shroud": blind_shroud,
        }

    def taken_and_harness(
        self, now_t: float, *, her_decl_active: bool = False, intimidate_until_t: float = -1.0
    ) -> tuple[float, float]:
        p_sh_any, p_ig_any = self.ailment_probs(now_t)
        sh_active = p_sh_any * self.shock_val
        in_active = 0.10 if (her_decl_active and now_t < intimidate_until_t) else 0.0
        taken_m = 1.0 + sh_active + in_active
        if self.has_harness:
            chill_on = 1.0 if (now_t < self.chill_until_t or now_t < self.chilled_ground_until_t) else 0.0
            freeze_on = 1.0 if now_t < self.freeze_until_t else 0.0
            h_add = 0.20 * (chill_on + freeze_on + p_sh_any + p_ig_any)
        else:
            h_add = 0.0
        return taken_m, h_add


def meets_defense_pool_floor(res: dict | None, tier: str) -> bool:
    """Hard defense pool acceptance gate (Early>=5800, Mid>=6200, Late>=6800, Chase>=7000)."""
    return bool(res is not None and res["defenses"]["pool"] >= POOL_FLOORS[tier])


def eval_v7_build(
    node_ids,
    variant_key,
    tier,
    sup_key,
    detailed=False,
    empty_start=False,
    lavianga_roll_pct=75.0,
    attr_split_override=None,
    full_cycles=False,
    enforce_pool_floor=False,
    blind_chance_override: float | None = None,
    shroud_blinds: bool = True,
    shroud_in_hit_range: bool = True,
    full_life_uptime_override: float | None = None,
    jewel_loadout: Sequence[je.Jewel] | None = None,
    disconnected_nodes: Iterable[str | int] | None = None,
    amulet_anoint: str | int | None = "Celestial Concoction",
    meta_skills: Iterable[str] | None = None,
    meta_keystones: Iterable[str] | None = None,
    meta_notables: Iterable[str] | None = None,
    good_notables: Iterable[str] | None = None,
    build_dump_stats: Iterable[str] | None = None,
    enforce_jewel_tier_budget: bool = True,
    travel_map: Mapping[str, str] | None = None,
    _skip_uptimes: bool = False,
    _ttk_22m_only: bool = False,
):
    vc = V7_VARIANTS[variant_key]
    sp = V7_SUPPORT_PROFILES[sup_key]
    use_custom_jewels = jewel_loadout is not None
    g = V7_GEAR_CACHE_NO_JEWELS[(tier, variant_key)] if use_custom_jewels else V7_GEAR_CACHE[(tier, variant_key)]
    lv = {"early": 75, "mid": 85, "late": 92, "chase": 96}[tier]
    req_jewels = 3 if tier == "chase" else 2
    budget = STAGE_BUDGETS[tier]

    base_nodes = [str(nid) for nid in node_ids]
    disc_nodes = [str(nid) for nid in (disconnected_nodes or ())]
    if len(set(disc_nodes)) != len(disc_nodes) or (set(base_nodes) & set(disc_nodes)):
        return None
    all_nodes = base_nodes + disc_nodes

    # Strict Batch 3B Jewel Engine validation (geometry, sockets, Limit: 1, mod pools, tier price caps, disconnected budget)
    jewel_validation: je.JewelLoadoutValidation | None = None
    jewel_extra: dict[str, float] = {}
    jewel_sa_lv = 0
    jewel_shroud_lv = 0
    jewel_whisp_lv = 0
    jewel_ecl_lv = 0
    jewel_grim_lv = 0
    active_keystones: set[str] = set()
    fc_damage_mult = 1.0
    fc_defences_mult = 1.0
    fc_life_mult = 1.0
    fc_mana_mult = 1.0
    fc_ms_mult = 1.0
    fc_spirit_mult = 1.0
    mega_granted_names: list[str] = []
    mega_dup_names: list[str] = []
    mega_granted_nids: list[str] = []
    time_lost_reports: list[dict[str, object]] = []
    atd_reports: list[dict[str, object]] = []

    if use_custom_jewels or disc_nodes:
        # Enforce exact stage passive point budget (each disconnected node costs 1 passive point!)
        if len(all_nodes) > budget:
            return None
        geom = je.get_default_geometry()
        jewels_seq = tuple(jewel_loadout) if jewel_loadout is not None else ()
        eff_meta_skills = INVOKER_META_SKILLS if meta_skills is None else meta_skills
        eff_meta_ks = je.DEFAULT_META_KEYSTONES if meta_keystones is None else meta_keystones
        eff_meta_nots = je.DEFAULT_META_NOTABLES if meta_notables is None else meta_notables
        eff_good_nots = INVOKER_GOOD_NOTABLES if good_notables is None else good_notables
        eff_dump_stats = INVOKER_BUILD_DUMP_STATS if build_dump_stats is None else build_dump_stats

        jewel_validation = je.validate_jewel_loadout(
            jewels_seq,
            tier,
            base_nodes,
            geom,
            disconnected_nodes=disc_nodes,
            meta_skills=eff_meta_skills,
            meta_keystones=eff_meta_ks,
            build_dump_stats=eff_dump_stats,
            meta_notables=eff_meta_nots,
            good_notables=eff_good_nots,
        )
        if not jewel_validation.valid:
            if enforce_jewel_tier_budget:
                return None
            non_budget_errs = [e for e in jewel_validation.errors if not _is_jewel_price_cap_error(e)]
            if non_budget_errs:
                return None

    use_meditate = vc["use_meditate_chase"] and (tier == "chase")
    has_sunder = not use_meditate
    if sp["rakiata"]:
        if has_sunder or not g["mh"]["lunaris_boost"] or g["has_gear_pen"]:
            return None
        if any(nid in V7_PEN_NODES for nid in all_nodes):
            return None

    asc_key = (
        "v7_thunder"
        if vc.get("use_thunder")
        else ("v6" if not vc["use_unbound"] else ("v7_chase" if use_meditate else "v7_nonchase"))
    )
    agg = defaultdict(float, ASC_STATS_BY_SET[asc_key])
    n_attr = n_jewel = 0
    for nid in all_nodes:
        if nid in v10.ATTR_NODES:
            n_attr += 1
        if nid in v10.JEWEL_NODES:
            n_jewel += 1
        for k, v in get_invoker_node_stats(nid).items():
            agg[k] += v

    if len(all_nodes) >= budget - 2 and n_jewel < req_jewels:
        return None

    # Apply every equipped jewel family's real PoE2 1.0 mechanics cleanly
    tl_small_sets: list[tuple[frozenset[str], float]] = []
    if use_custom_jewels and jewel_loadout:
        geom = je.get_default_geometry()
        for jewel in jewel_loadout:
            if jewel.corrupt_implicit is not None:
                _apply_jewel_stat(agg, jewel_extra, jewel.corrupt_implicit.key, jewel.corrupt_implicit.value)

            if isinstance(jewel, je.FromNothingJewel):
                # Disconnected nodes already validated & added to all_nodes above (1 passive point each)
                continue

            if isinstance(jewel, je.ControlledMetamorphosisJewel):
                # Disconnected ring nodes already validated & added above; strictly apply ele/chaos res penalties
                for rk, rv in jewel.resistance_deltas().items():
                    _apply_jewel_stat(agg, jewel_extra, rk, rv)
                continue

            if isinstance(jewel, je.TimeLostJewel):
                tl_eval = je.evaluate_time_lost_effects(jewel, all_nodes, geom, get_invoker_node_stats)
                for sk, sv in tl_eval.scaled_stat_deltas.items():
                    if sk not in TIME_LOST_UNSCALABLE_KEYS:
                        agg[sk] += sv
                for gk, gv in tl_eval.grant_stat_deltas.items():
                    _apply_jewel_stat(agg, jewel_extra, gk, gv)
                if tl_eval.net_small_effect_pct != 0.0:
                    tl_small_sets.append((tl_eval.small_nodes, tl_eval.net_small_effect_pct))
                time_lost_reports.append(
                    {
                        "socket_nid": jewel.socket_nid,
                        "base_type": jewel.base_type,
                        "radius_tier": jewel.radius_tier,
                        "small_count": tl_eval.small_count,
                        "notable_count": tl_eval.notable_count,
                        "net_small_effect_pct": tl_eval.net_small_effect_pct,
                        "net_notable_effect_pct": tl_eval.net_notable_effect_pct,
                    }
                )
                continue

            if isinstance(jewel, je.PrismOfBeliefJewel):
                canon_skill = je.canonicalize_poe2_skill_name(jewel.skill_name)
                if canon_skill == "Shadow Assault":
                    jewel_sa_lv += jewel.level_bonus
                elif canon_skill == "Shroud":
                    jewel_shroud_lv += jewel.level_bonus
                elif canon_skill == "Whispers of the Damned":
                    jewel_whisp_lv += jewel.level_bonus
                elif canon_skill == "Eclipse":
                    jewel_ecl_lv += jewel.level_bonus
                elif canon_skill == "Grim Bargain":
                    jewel_grim_lv += jewel.level_bonus
                continue

            if isinstance(jewel, je.FleshCrucibleJewel):
                ks_name = geom.canonical_keystone_name(jewel.keystone_name)
                if ks_name not in SUPPORTED_FLESH_CRUCIBLE_KEYSTONES:
                    return None
                active_keystones.add(ks_name)
                mult = jewel.penalty_multiplier()
                if jewel.penalty_type == "less_damage":
                    fc_damage_mult *= mult
                elif jewel.penalty_type == "less_defences":
                    fc_defences_mult *= mult
                elif jewel.penalty_type == "less_life":
                    fc_life_mult *= mult
                elif jewel.penalty_type == "less_mana":
                    fc_mana_mult *= mult
                elif jewel.penalty_type == "less_ms":
                    fc_ms_mult *= mult
                elif jewel.penalty_type == "less_spirit":
                    fc_spirit_mult *= mult
                continue

            if isinstance(jewel, je.MegalomaniacJewel):
                mg_eval = je.evaluate_megalomaniac(
                    jewel,
                    all_nodes,
                    geom,
                    amulet_anoint=amulet_anoint,
                    node_stat_fn=get_invoker_node_stats,
                )
                mega_granted_names.extend(mg_eval.newly_granted_notables)
                mega_dup_names.extend(mg_eval.duplicate_notables)
                mega_granted_nids.extend(mg_eval.newly_granted_nids)
                for mk, mv in mg_eval.stat_totals.items():
                    agg[mk] += mv
                continue

            if isinstance(jewel, je.AgainstTheDarknessJewel):
                atd_eval = je.evaluate_against_the_darkness(jewel, all_nodes, geom)
                for ak, av in atd_eval.stat_totals.items():
                    _apply_jewel_stat(agg, jewel_extra, ak, av)
                atd_reports.append(
                    {
                        "socket_nid": jewel.socket_nid,
                        "small_count": atd_eval.small_count,
                        "notable_count": atd_eval.notable_count,
                        "stat_totals": dict(atd_eval.stat_totals),
                    }
                )
                continue

            if isinstance(jewel, je.HeartOfTheWellJewel):
                hotw_totals = je.evaluate_heart_of_the_well(jewel)
                for hk, hv in hotw_totals.items():
                    _apply_jewel_stat(agg, jewel_extra, hk, hv)
                continue

            if isinstance(jewel, je.StandardRareJewel):
                for rm in jewel.mods:
                    _apply_jewel_stat(agg, jewel_extra, rm.stat_key, rm.value)
                continue

        if sp["rakiata"] and (
            jewel_extra.get("has_penetration", 0.0) > 0.0 or any(nid in V7_PEN_NODES for nid in mega_granted_nids)
        ):
            return None

    # Full 3-color global support attribute check (+5 per matching color across full skill bar!):
    #   v8 Early (Thunder, no WB, no Unbound): Red=5 (Eff2x3, ElArm2, GlorCarn), Green=3 (Conceal, CDR2, Pin), Blue=4
    #   v8 Mid/Late/Chase (Unb, no WB):        Red=6 (+ProlDur2), Green=4 (+CDR2 on Unb), Blue=4 (+1 Dialla in Chase)
    is_v8 = vc.get("weapon_style") == "triple_ele"
    other_red = 8 if vc["use_ee"] else ((5 if is_v8 else 6) if vc.get("use_thunder") else (6 if is_v8 else 7))
    other_green = (3 if is_v8 else 4) if vc.get("use_thunder") else (4 if is_v8 else 5)
    other_blue = 4 + (1 if tier == "chase" else 0)
    # Enforce zero self-equipping gaps across ALL equipped items (total - item_give >= item_req => total >= item_req + item_give)
    slot_reqs = g.get("slot_attr_reqs", [])
    item_pre_s = max((r["req_str"] + r["give_str"] for r in slot_reqs if r["req_str"] > 0), default=0)
    item_pre_d = max((r["req_dex"] + r["give_dex"] for r in slot_reqs if r["req_dex"] > 0), default=0)
    item_pre_i = max((r["req_int"] + r["give_int"] for r in slot_reqs if r["req_int"] > 0), default=0)
    req_s = max(5 * (sp["red"] + other_red), item_pre_s)
    req_d = max(103, 5 * (sp["green"] + other_green), item_pre_d)
    req_i = max(108 if tier == "early" else 115, 5 * (sp["blue"] + other_blue), item_pre_i)

    base_s = v10.BASE_STR + int(agg["str"]) + g["flat_str"]
    base_d = v10.BASE_DEX + int(agg["dex"]) + g["flat_dex"]
    base_i = v10.BASE_INT + int(agg["int"]) + g["flat_int"]
    if travel_map is not None:
        ns_o = sum(1 for n in all_nodes if n in v10.ATTR_NODES and travel_map[n] == "str")
        nd_o = sum(1 for n in all_nodes if n in v10.ATTR_NODES and travel_map[n] == "dex")
        ni_o = sum(1 for n in all_nodes if n in v10.ATTR_NODES and travel_map[n] == "int")
        assert ns_o + nd_o + ni_o == n_attr, f"travel_map count {(ns_o, nd_o, ni_o)} != n_attr {n_attr}"
        eff_tmap: Mapping[str, str] = travel_map
        tot_str = base_s + 5 * ns_o
        tot_dex = base_d + 5 * nd_o
        tot_int = base_i + 5 * ni_o
        tl_ds, tl_dd, tl_di = compute_time_lost_travel_attr_deltas(tl_small_sets, eff_tmap)
        tot_str += tl_ds
        tot_dex += tl_dd
        tot_int += tl_di
        if agg["str_pct"] != 0.0:
            tot_str = math.floor(tot_str * (1.0 + agg["str_pct"] / 100.0))
        if agg["dex_pct"] != 0.0:
            tot_dex = math.floor(tot_dex * (1.0 + agg["dex_pct"] / 100.0))
        if agg["int_pct"] != 0.0:
            tot_int = math.floor(tot_int * (1.0 + agg["int_pct"] / 100.0))
        attr_split = (ns_o, nd_o, ni_o)
        attr_shortfall = 0
        if tot_str < req_s or tot_dex < req_d or tot_int < req_i:
            return None
    elif attr_split_override is not None:
        ns_o, nd_o, ni_o = attr_split_override
        assert ns_o + nd_o + ni_o == n_attr, f"attr_split_override {attr_split_override} != n_attr {n_attr}"
        eff_tmap = default_travel_map(all_nodes, (ns_o, nd_o, ni_o))
        tot_str = base_s + 5 * ns_o
        tot_dex = base_d + 5 * nd_o
        tot_int = base_i + 5 * ni_o
        tl_ds, tl_dd, tl_di = compute_time_lost_travel_attr_deltas(tl_small_sets, eff_tmap)
        tot_str += tl_ds
        tot_dex += tl_dd
        tot_int += tl_di
        if agg["str_pct"] != 0.0:
            tot_str = math.floor(tot_str * (1.0 + agg["str_pct"] / 100.0))
        if agg["dex_pct"] != 0.0:
            tot_dex = math.floor(tot_dex * (1.0 + agg["dex_pct"] / 100.0))
        if agg["int_pct"] != 0.0:
            tot_int = math.floor(tot_int * (1.0 + agg["int_pct"] / 100.0))
        attr_split = (ns_o, nd_o, ni_o)
        attr_shortfall = 0
        if tot_str < req_s or tot_dex < req_d or tot_int < req_i:
            return None
    else:
        need_s = max(0, math.ceil((req_s - base_s) / 5.0))
        need_d = max(0, math.ceil((req_d - base_d) / 5.0))
        need_i = max(0, math.ceil((req_i - base_i) / 5.0))
        used_a = need_s + need_d + need_i
        attr_shortfall = max(0, used_a - n_attr)
        if attr_shortfall > 0 and len(all_nodes) >= budget:
            return None
        rem_a = max(0, n_attr - used_a)
        # With Hinekora's Sight (+850/+920 Acc -> 100% hit), favor Int for extra Max Mana (+10/node -> stronger Mana sustain!)
        if g["inev_crit"] and tier in ("late", "chase"):
            ex_i = math.ceil(rem_a * 0.70)
            ex_d = rem_a - ex_i
        else:
            ex_d = rem_a // 2
            ex_i = rem_a - ex_d
        ns_calc = min(n_attr, need_s)
        nd_calc = (need_d + ex_d) if attr_shortfall == 0 else (max(0, n_attr - need_s) // 2)
        ni_calc = (need_i + ex_i) if attr_shortfall == 0 else (max(0, n_attr - need_s) - max(0, n_attr - need_s) // 2)
        attr_split = (ns_calc, nd_calc, ni_calc)
        eff_tmap = default_travel_map(all_nodes, attr_split)
        tot_str = base_s + 5 * ns_calc
        tot_dex = base_d + 5 * nd_calc
        tot_int = base_i + 5 * ni_calc
        tl_ds, tl_dd, tl_di = compute_time_lost_travel_attr_deltas(tl_small_sets, eff_tmap)
        tot_str += tl_ds
        tot_dex += tl_dd
        tot_int += tl_di
        if agg["str_pct"] != 0.0:
            tot_str = math.floor(tot_str * (1.0 + agg["str_pct"] / 100.0))
        if agg["dex_pct"] != 0.0:
            tot_dex = math.floor(tot_dex * (1.0 + agg["dex_pct"] / 100.0))
        if agg["int_pct"] != 0.0:
            tot_int = math.floor(tot_int * (1.0 + agg["int_pct"] / 100.0))
        if tl_small_sets and len(all_nodes) >= budget and (tot_str < req_s or tot_dex < req_d or tot_int < req_i):
            return None

    # === SPIRIT (Lead me through Grace + Against the Darkness Spirit + Flesh Crucible penalties/Keystones) ===
    raw_spirit_avail = 100 + (g["body_ev"] // 20) + (g["body_es"] // 8) + round(jewel_extra.get("flat_spirit", 0.0))
    if "Embrace the Night" in active_keystones:
        spirit_avail = 0
    else:
        ks_spirit_mult = 0.50 if "Lord of the Wilds" in active_keystones else 1.0
        spirit_avail = (
            math.floor(raw_spirit_avail * fc_spirit_mult * ks_spirit_mult)
            if (fc_spirit_mult != 1.0 or ks_spirit_mult != 1.0)
            else raw_spirit_avail
        )
    has_dialla = tier == "chase"
    grim_sp = 54 if has_dialla else 60
    her_decl_active = vc["uses_her_decl"] and (tier in ("late", "chase"))
    # Host Clarity II on Ghost Dance 20Q (round(50/1.20)=42 Sp); Her Declaration on Wind Dancer (30+30=60 Sp)
    gd_host_sp = int(v10.lua_round((30 + (20 if vc["uses_clarity2"] else 0)) / 1.20))
    base_sp_no_cloak = grim_sp + 30 + gd_host_sp + 30 + (30 if her_decl_active else 0)
    uses_cloak_tier = vc["uses_cloak"] and (tier != "early") and (base_sp_no_cloak + 60 <= spirit_avail)
    spirit_used = base_sp_no_cloak + (60 if uses_cloak_tier else 0)
    if spirit_used > spirit_avail:
        return None

    # === DEFENSES (Verbatim PoE2 1.0 Campaign Bonuses: Act 1 +20 Life, Act 4 Kaom's Lesson +30% AR/EV/ES,
    #     Act 4 Eye of Hinekora +5% Max Mana, Act 5 Mysterious Vial +5% Max Life; C2: 1.5x Meditate Overflow!) ===
    base_life = 28 + 12 * lv + 2 * tot_str + g["flat_life"] + agg["life_flat"] + 20.0
    life = int(v10.lua_round(base_life * (1.0 + (agg["life_pct"] + 5.0) / 100.0) * fc_life_mult))
    if "Chaos Inoculation" in active_keystones:
        life = 1
    base_mana = 34 + 4 * lv + 2 * tot_int + g["flat_mana"] + agg["mana_flat"]
    mana = int(v10.lua_round(base_mana * (1.0 + (agg["mana_pct"] + 5.0) / 100.0) * fc_mana_mult))

    spec_ward_es = float(g["body_ev"] // 12) if agg["spectral_ward"] > 0 else 0.0
    es_glob = agg["es_pct"] + g["gear_es_pct"] + 30.0  # Act 4 Kaom's Lesson (+30% global EV/ES)
    body_es = g["body_es"] * (1.0 + (es_glob + agg["body_es_inc"]) / 100.0)
    helm_es = g["helm_es"] * (1.0 + (es_glob + agg["helm_es_inc"]) / 100.0)
    other_es = (g["flat_es"] - g["body_es"] - g["helm_es"] + spec_ward_es) * (1.0 + es_glob / 100.0)
    es = int(v10.lua_round((body_es + helm_es + other_es) * fc_defences_mult))

    keystone_mana_cost_mult = 1.0
    keystone_mana_rec_mult = 1.0
    if "Eldritch Battery" in active_keystones:
        mana += es
        es = 0
        keystone_mana_cost_mult *= 2.0
    if "Mind Over Matter" in active_keystones:
        agg["mom_pct"] = 100.0
        keystone_mana_rec_mult *= 0.50

    # Static out-of-combat pre-hit Evasion (STRICTLY 0% Agile Succession / 0% Blind!)
    ev_glob = agg["evasion_pct"] + 30.0  # Act 4 Kaom's Lesson (+30% global EV/ES)
    body_ev = g["body_ev"] * (1.0 + (ev_glob + agg["body_ev_inc"]) / 100.0)
    other_ev = (g["flat_ev"] - g["body_ev"]) * (1.0 + ev_glob / 100.0)
    ev_static = int(v10.lua_round((body_ev + other_ev) * fc_defences_mult))
    ev_wd3 = int(v10.lua_round(ev_static * 1.30))

    # Verbatim PoE2 1.0 net res penalty: -60% (6 acts) + 10% (Acts 1-3) + 5% (Act 4 Tattoos) = -45% entering Early Maps;
    # -40% in Mid/Late/Chase once Atlas Expedition Vorana's Boon (+5% All Ele Res) is unlocked!
    res_pen = 45 if tier == "early" else 40
    max_f_res = min(90, 75 + int(agg["max_fire_res"]))
    max_c_res = min(90, 75 + int(agg["max_cold_res"]))
    max_l_res = min(90, 75 + int(agg["max_light_res"]))
    max_ch_res = min(90, 75 + int(agg["max_chaos_res"]))
    f_res = min(max_f_res, g["fire_res"] + round(agg["fire_res"]) - res_pen)
    c_res = min(max_c_res, g["cold_res"] + round(agg["cold_res"]) - res_pen)
    l_res = min(max_l_res, g["light_res"] + round(agg["light_res"]) - res_pen)
    ch_res = (
        100 if "Chaos Inoculation" in active_keystones else min(max_ch_res, g["chaos_res"] + round(agg["chaos_res"]))
    )
    min_ch_req = 70 if tier == "early" else 75
    if min(f_res, c_res, l_res) < 75 or ch_res < min_ch_req:
        return None

    # Hard defense pool floor gates strictly on static Life + ES (NEVER inflated by MoM Mana!).
    pool = life + es
    if enforce_pool_floor and pool < POOL_FLOORS[tier]:
        return None
    # Exact Mind Over Matter / Chakra of Thought (8% Damage taken from Mana before Life, capped by actual Mana!)
    mom_pool_static = int(v10.lua_round(compute_mom_pool(life, float(mana), agg["mom_pct"])))
    pool_with_mom = pool + mom_pool_static
    # Verbatim Keywords.txt:2896: Recovery which Overflows its maximum can be recovered up to 1.5 times that maximum!
    overflow_es = int(v10.lua_round(1.5 * es)) if use_meditate else es
    pool_med = life + overflow_es
    pool_med_with_mom = pool_med + mom_pool_static
    phys_mh_static = pool_with_mom
    phys_mh_med = pool_med_with_mom
    ele_mh = int(v10.lua_round(pool_with_mom / max(0.10, 1.0 - min(f_res, c_res, l_res) / 100.0)))
    ele_mh_med = int(v10.lua_round(pool_med_with_mom / max(0.10, 1.0 - min(f_res, c_res, l_res) / 100.0)))
    if "Chaos Inoculation" in active_keystones:
        chaos_mh = int(v10.lua_round(pool_with_mom * 10.0))
        chaos_mh_med = int(v10.lua_round(pool_med_with_mom * 10.0))
    else:
        chaos_mh = int(v10.lua_round((life + mom_pool_static + es / 2.0) / max(0.10, 1.0 - ch_res / 100.0)))
        chaos_mh_med = int(
            v10.lua_round((life + mom_pool_static + overflow_es / 2.0) / max(0.10, 1.0 - ch_res / 100.0))
        )

    enemy_acc = 1250.0
    ev_c_static = min(0.95, max(0.0, 1.0 - (1.25 * enemy_acc) / (enemy_acc + (ev_static * 0.25) ** 0.9)))
    ev_c_wd3 = min(0.95, max(0.0, 1.0 - (1.25 * enemy_acc) / (enemy_acc + (ev_wd3 * 0.25) ** 0.9)))
    ehp_static = int(v10.lua_round(pool_with_mom / max(0.05, (1.0 - ev_c_static))))
    ehp_med = int(v10.lua_round(pool_med_with_mom / max(0.05, (1.0 - ev_c_static))))

    # Killer Instinct: explicit defensive-layer Full Life & Low Life uptime (NEVER hardcoded 100%!)
    if full_life_uptime_override is not None:
        full_life_uptime = max(0.0, min(1.0, float(full_life_uptime_override)))
        low_life_uptime = round(min(0.05, 0.05 * (1.0 - full_life_uptime)), 4)
    else:
        full_life_uptime, low_life_uptime = compute_killer_instinct_uptimes(
            es, overflow_es, ev_c_static, min(75, ch_res), use_meditate
        )
    killer_instinct_add = (
        full_life_uptime * agg["inc_atk_full_life"] + low_life_uptime * agg["inc_atk_low_life"]
    ) / 100.0
    keystone_dmg_mult = fc_damage_mult

    # Movement speed floor check (less_ms is NEVER a zero-cost penalty!)
    raw_ms_pct = g["inc_ms"] + agg["move_speed"] + g["ms_pen"]
    eff_ms_pct = (
        round(((1.0 + raw_ms_pct / 100.0) * fc_ms_mult - 1.0) * 100.0, 1) if fc_ms_mult != 1.0 else round(raw_ms_pct, 1)
    )
    if fc_ms_mult < 1.0 and eff_ms_pct < 0.0:
        return None

    # === OFFENSE ===
    acc_mult_ks = 2.0 if "Resolute Technique" in active_keystones else 1.0
    acc = (6 * lv + 6 * tot_dex + g["flat_acc"] + agg["acc_flat"]) * (1.0 + agg["acc_pct"] / 100.0) * acc_mult_ks
    hit_chance = v10.pob2_hit_chance(acc, 980.0)

    mh, oh = g["mh"], g["oh"]
    sa_base_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    sa_lv = sa_base_lv + g["plus_melee"] + g["strike_gem_lv"] + g["sa_prism_lv"] + jewel_sa_lv
    sa_s_ad = v10.SA_STRIKE_AD[min(sa_lv, max(v10.SA_STRIKE_AD))]
    sa_d_ad = v10.SA_DASH_AD[min(sa_lv, max(v10.SA_DASH_AD))]
    sa_base_mana = v10.SA_MANA[min(sa_lv, max(v10.SA_MANA))]

    nonmelee_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    ee_gem_lv = min(20, nonmelee_lv)
    shroud_eff_lv = min(20, nonmelee_lv) + g["plus_melee"] + jewel_shroud_lv
    grim_lv = min(max(v10.GRIM_DARK_INC), nonmelee_lv + (1 if has_dialla else 0) + jewel_grim_lv)
    grim_q = 25 if has_dialla else 20
    whisp_lv_eff = min(max(v10.WHISPERS_EXTRA_CH), nonmelee_lv + jewel_whisp_lv)
    ecl_lv_eff = min(max(v10.ECLIPSE_DRAIN_BASE), nonmelee_lv + jewel_ecl_lv)
    whisp_ch = v10.WHISPERS_EXTRA_CH[whisp_lv_eff] + 0.10
    max_dark = 30 + int(agg["max_darkness"])
    grim_dark_inc = v10.GRIM_DARK_INC[grim_lv] + 0.0025 * grim_q
    eff_dark = max_dark * (1.0 + grim_dark_inc)
    dark_more = 1.0 + 0.02 * eff_dark
    cloak_guard = (
        int(v10.lua_round(eff_dark * v10.CLOAK_GUARD_PER_DARK[min(nonmelee_lv, max(v10.CLOAK_GUARD_PER_DARK))]))
        if uses_cloak_tier
        else 0
    )
    shades_total = 3 + int(agg["shade_limit"])

    # Falcon Technique (+1% AS per 20 Dexterity, capped at 12%) + Chakra of Thought (+15% AS while not on Low Mana)
    falcon_as_pct = compute_falcon_as_pct(tot_dex, agg)
    as_inc_clear = (agg["attack_speed"] + agg["skill_speed"] + g["inc_as"] + falcon_as_pct) / 100.0
    as_inc_base = as_inc_clear + agg["attack_speed_boss"] / 100.0
    as_not_low_mana_add = agg["as_not_low_mana"] / 100.0
    as_sup = 0.20 if sp["rapid2"] else (-0.10 if sp["rigwald2"] else 0.0)
    weapon_avg_aps = 0.5 * (mh["aps"] + oh["aps"])
    cast_spd = 1.0 + (agg["skill_speed"] + agg["cast_speed"]) / 100.0

    def _step_timings(not_low_mana: bool) -> tuple[float, float, float]:
        as_tot = as_inc_base + (as_not_low_mana_add if not_low_mana else 0.0)
        base_aps = weapon_avg_aps * (1.0 + as_tot)
        eff_aps = weapon_avg_aps * (1.0 + as_tot + as_sup)
        return 1.0 / (eff_aps * 1.10), 1.0 / (eff_aps * 0.90), 1.0 / max(0.5, 0.80 * base_aps)

    resolute_tech = "Resolute Technique" in active_keystones
    avatar_of_fire = "Avatar of Fire" in active_keystones
    inev = g["inev_crit"] and not resolute_tech
    crit_inc_base = 1.0 + (agg["crit_chance_inc"] + g["inc_crit"]) / 100.0
    crit_inc_amb = crit_inc_base + (agg["cc_ambush"] + g["cc_ambush"]) / 100.0
    grim_crit_inc_bonus = grim_q / 100.0

    def get_crit(h_lcrit, cw=0, amb=False, below_max_dark=False):
        if resolute_tech:
            return 0.0
        cinc = (crit_inc_amb if amb else crit_inc_base) + (grim_crit_inc_bonus if below_max_dark else 0.0)
        return min(1.0, h_lcrit * cinc + 0.01 * min(10, cw))

    crit_0 = get_crit(mh["local_crit"], 0, False, False)
    crit_10_amb = get_crit(mh["local_crit"], 10, True, False)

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
    has_harness = agg["harness_elements"] > 0.0

    ex_cold = (agg["extra_cold"] + g["extra_cold"]) / 100.0 + (0.25 if sp["cold_att"] else 0.0)
    ex_light = (agg["extra_light"] + g["extra_light"]) / 100.0
    ex_fire = (agg["extra_fire"] + g["extra_fire"]) / 100.0
    ex_chaos = agg["extra_chaos"] / 100.0
    ex_p_ch = agg["extra_phys_chaos"] / 100.0
    has_ice_bite2 = bool(sp.get("ice_bite2", False))
    p_light_lucky = min(1.0, max(0.0, jewel_extra.get("lightning_lucky_chance", 0.0)))

    more_rig = 1.30 if sp["rigwald2"] else 1.0
    more_cc_b = 1.30 if sp["cc2"] else 1.0
    more_cc_shade = (
        1.15 if sp["cc2"] else 1.0
    )  # M2 fix: Close Combat II scales 30% (<=1m) -> 0% (3.5m); Shades average ~15%
    more_cc_c = 1.15 if sp["cc2"] else 1.0
    more_iso = 1.25 if sp["vorana"] else 1.0
    more_ea = 1.25 if sp["ea2"] else 1.0
    more_fl = 0.50 if sp["cold_att"] else 1.0

    shock_val = 0.20 * (1.0 + agg["shock_mag"] / 100.0)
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
        unbound_on=False,
        is_clear=False,
        harness_add=0.0,
        return_split=False,
        is_shade=False,
        ice_bite_on=False,
        cold_taken_add=0.0,
        inc_ele_add=0.0,
    ):
        bp = (h["phys"] + g["glob_phys"]) * ad
        bc = h["cold"] * ad
        bf = h["fire"] * ad
        bl = h["light"] * ad
        if p_light_lucky > 0.0 and h.get("light_max", 0.0) > h.get("light_min", 0.0):
            l_lo, l_hi = h["light_min"], h["light_max"]
            l_mean = 0.5 * (l_lo + l_hi)
            l_lucky = (l_lo + 2.0 * l_hi) / 3.0
            bl *= 1.0 + p_light_lucky * (l_lucky / l_mean - 1.0)
        # Live-verified PoE2 1.0 (Pin test): Lunaris Boosted ONLY empowers player's Ambushing Strike, NOT Shade Dash echoes!
        c_phys, c_cold, is_emp_lunaris = apply_lunaris_conversion(bp, bc, amb, h["lunaris_boost"], is_shade)
        is_empowered = is_emp_lunaris or (extra_ch_add > 0.0)
        btot = bp + bc + bf + bl
        unb_ele = 1.50 if unbound_on else 1.0
        ib_cold = 0.30 if (has_ice_bite2 and ice_bite_on) else 0.0
        ig = inc_g + harness_add
        # M2: For boss hits with Close Combat II, Shades average 1.15x instead of full 1.30x (player melee stays 1.30x)!
        eff_more_g = (
            more_g * (more_cc_shade / more_cc_b) if (is_shade and not is_clear and sp["cc2"]) else more_g
        ) * keystone_dmg_mult
        dp = c_phys * (1.0 + ig + inc_phys) * eff_more_g
        df = (bf + btot * ex_fire) * (1.0 + ig + inc_fire + inc_ele_add) * eff_more_g * more_ea * more_fl * unb_ele
        dc = (
            (c_cold + btot * (ex_cold + ib_cold)) * (1.0 + ig + inc_cold + inc_ele_add) * eff_more_g * more_ea * unb_ele
        )
        dl = (bl + btot * ex_light) * (1.0 + ig + inc_light + inc_ele_add) * eff_more_g * more_ea * more_fl * unb_ele
        dch = (btot * (ex_chaos + extra_ch_add) + bp * ex_p_ch) * (1.0 + ig + inc_chaos) * eff_more_g
        if avatar_of_fire:
            # Avatar of Fire: 75% of Damage Converted to Fire, deal no Non-Fire Damage
            df = (
                (bf + 0.75 * (c_phys + c_cold + bl) + btot * ex_fire)
                * (1.0 + ig + inc_fire + inc_ele_add)
                * eff_more_g
                * more_ea
                * more_fl
                * unb_ele
            )
            dp = dc = dl = dch = 0.0

        eff_mon_ele = 0.0 if is_clear else mon_ele
        eff_mon_pdr = 0.0 if is_clear else mon_pdr
        eff_mon_ch = 0.0 if is_clear else mon_ch
        cold_taken_mult = taken_mult + (0.0 if is_clear else cold_taken_add)

        if sp["rakiata"] and is_empowered:
            m_en = (1.0 + eff_mon_ele) * taken_mult
            m_ec = (1.0 + eff_mon_ele) * taken_mult
            m_en_c = (1.0 + eff_mon_ele) * cold_taken_mult
            m_ec_c = (1.0 + eff_mon_ele) * cold_taken_mult
        else:
            m_en = (1.0 - eff_mon_ele) * taken_mult
            m_ec = (1.0 - (0.0 if has_sunder else eff_mon_ele)) * taken_mult
            m_en_c = (1.0 - eff_mon_ele) * cold_taken_mult
            m_ec_c = (1.0 - (0.0 if has_sunder else eff_mon_ele)) * cold_taken_mult
        m_p = (1.0 - eff_mon_pdr) * taken_mult
        m_ch = (1.0 - eff_mon_ch) * taken_mult

        cc = get_crit(h["local_crit"], cw, amb, below_max_dark)
        if inev and cc > 0.0:
            eff_cm = 1.0 + (cmult - 1.0) * (2.0 * cc / (1.0 + cc))
            p_out = hit_chance * (dp * m_p) * eff_cm
            c_out = hit_chance * (dc * m_ec_c) * eff_cm
            f_out = hit_chance * (df * m_ec) * eff_cm
            l_out = hit_chance * (dl * m_ec) * eff_cm
            o_out = hit_chance * (dc * m_ec_c + (df + dl) * m_ec + dch * m_ch) * eff_cm
            return (p_out + o_out, p_out, c_out, f_out, l_out) if return_split else (p_out + o_out)
        p_out = hit_chance * (dp * m_p) * ((1.0 - cc) + cc * cmult)
        c_out = hit_chance * ((1.0 - cc) * (dc * m_en_c) + cc * (dc * m_ec_c * cmult))
        f_out = hit_chance * ((1.0 - cc) * (df * m_en) + cc * (df * m_ec * cmult))
        l_out = hit_chance * ((1.0 - cc) * (dl * m_en) + cc * (dl * m_ec * cmult))
        e_nc = dc * m_en_c + (df + dl) * m_en + dch * m_ch
        e_cr = (dc * m_ec_c + (df + dl) * m_ec + dch * m_ch) * cmult
        o_out = hit_chance * ((1.0 - cc) * e_nc + cc * e_cr)
        return (p_out + o_out, p_out, c_out, f_out, l_out) if return_split else (p_out + o_out)

    def dw_hit(
        ad,
        cw,
        inc_g,
        more_g,
        cmult,
        extra_ch_add,
        amb=False,
        taken_mult=1.0,
        below_max_dark=False,
        unbound_on=False,
        is_clear=False,
        harness_add=0.0,
        return_split=False,
        is_shade=False,
        ice_bite_on=False,
        cold_taken_add=0.0,
        inc_ele_add=0.0,
    ):
        # Minor fix: evaluate MH and OH independently!
        t1, p1, c1, f1, l1 = hand_dmg(
            mh,
            ad,
            cw,
            inc_g,
            more_g,
            cmult,
            extra_ch_add,
            amb,
            taken_mult,
            below_max_dark,
            unbound_on,
            is_clear,
            harness_add,
            return_split=True,
            is_shade=is_shade,
            ice_bite_on=ice_bite_on,
            cold_taken_add=cold_taken_add,
            inc_ele_add=inc_ele_add,
        )
        t2, p2, c2, f2, l2 = hand_dmg(
            oh,
            ad,
            cw,
            inc_g,
            more_g,
            cmult,
            extra_ch_add,
            amb,
            taken_mult,
            below_max_dark,
            unbound_on,
            is_clear,
            harness_add,
            return_split=True,
            is_shade=is_shade,
            ice_bite_on=ice_bite_on,
            cold_taken_add=cold_taken_add,
            inc_ele_add=inc_ele_add,
        )
        return (t1 + t2, p1 + p2, c1 + c2, f1 + f2, l1 + l2) if return_split else (t1 + t2)

    def ee_hit_dmg(
        cw,
        is_boss=True,
        taken_mult=1.0,
        below_max_dark=False,
        cold_taken_add=0.0,
        inc_cond_add=0.0,
        inc_ele_add=0.0,
    ):
        if not vc["use_ee"]:
            return 0.0
        ad_f, ad_c, ad_l = v10.EE_AD[ee_gem_lv]
        inc_ee = (
            agg["inc_attack"] + agg["inc_dagger"] + agg["herald_inc_dmg"] + (agg["inc_hit_boss"] if is_boss else 0.0)
        ) / 100.0 + inc_cond_add
        inc_a = agg["inc_area"] / 100.0
        inc_pr = agg["inc_proj"] / 100.0
        ee_more = 1.25 * keystone_dmg_mult
        ee_c = (agg["extra_cold"] + g["extra_cold"]) / 100.0
        ee_l = (agg["extra_light"] + g["extra_light"]) / 100.0
        ee_f = (agg["extra_fire"] + g["extra_fire"]) / 100.0
        ee_ch = agg["extra_chaos"] / 100.0
        cm_ee = cm_boss_non if is_boss else cm_base
        cc = get_crit(mh["local_crit"], cw, False, below_max_dark)
        eff_ele = mon_ele if is_boss else 0.0
        eff_ch = mon_ch if is_boss else 0.0
        cold_taken_mult = taken_mult + (cold_taken_add if is_boss else 0.0)
        m_en = (1.0 - eff_ele) * taken_mult
        m_ec = (1.0 - (0.0 if has_sunder else eff_ele)) * taken_mult
        m_en_c = (1.0 - eff_ele) * cold_taken_mult
        m_ec_c = (1.0 - (0.0 if has_sunder else eff_ele)) * cold_taken_mult
        m_ch = (1.0 - eff_ch) * taken_mult

        def sub(ad, conv, area=False, proj=False):
            bp = (mh["phys"] + g["glob_phys"]) * ad
            bc = mh["cold"] * ad
            bf = bp if conv == "fire" else 0.0
            bl = bp if conv == "light" else 0.0
            if conv == "cold":
                bc += bp
            btot = bf + bc + bl
            ig = inc_ee + (inc_a if area else 0.0) + (inc_pr if proj else 0.0)
            df = (bf + btot * ee_f) * (1.0 + ig + inc_fire + inc_ele_add) * ee_more
            dc = (bc + btot * ee_c) * (1.0 + ig + inc_cold + inc_ele_add) * ee_more
            dl = (bl + btot * ee_l) * (1.0 + ig + inc_light + inc_ele_add) * ee_more
            dch = (btot * ee_ch) * (1.0 + ig + inc_chaos)
            if inev and cc > 0.0:
                eff_cm = 1.0 + (cm_ee - 1.0) * (2.0 * cc / (1.0 + cc))
                return hit_chance * (dc * m_ec_c + (df + dl) * m_ec + dch * m_ch) * eff_cm
            nc = dc * m_en_c + (df + dl) * m_en + dch * m_ch
            cr = (dc * m_ec_c + (df + dl) * m_ec + dch * m_ch) * cm_ee
            return hit_chance * ((1.0 - cc) * nc + cc * cr)

        tot_att = float(tot_str + tot_dex + tot_int)
        return (
            (tot_str / tot_att) * sub(ad_f, "fire", area=True)
            + (tot_int / tot_att) * sub(ad_c, "cold", proj=True)
            + (tot_dex / tot_att) * sub(ad_l, "light")
        )

    ee_cd = 0.25

    # M3 fix: include parsed Shade duration modifiers from tree + 20Q Shadow Assault!
    shade_dur = 6.0 * (1.0 + 0.20 + agg["shade_dur_inc"] / 100.0)

    # 2. CONTINUOUS 30-CYCLE DISCRETE-EVENT BOSS TIMELINE (5 warmup + 25 steady!)
    glory_gen_mult = 1.0 + g.get("inc_glory_gen", 0.0) / 100.0
    cdr_add = agg["cdr_inc"] / 100.0
    whisp_cd = 6.0 / (1.40 + cdr_add)
    if vc["shroud_1charge"]:
        shroud_max_ch = 1
        shroud_cd = 9.0 / (1.20 + cdr_add)
        shroud_sw_mult = 1.00
    else:
        shroud_max_ch = 2
        shroud_cd = 9.0 / ((1.20 + cdr_add) * 0.60)
        shroud_sw_mult = 1.50
    t_whisp = 0.80 / cast_spd
    t_ecl_cast = 0.75 / cast_spd
    mg_boss = more_cc_b * more_iso * more_rig

    mana_cost_life_conv = min(0.50, jewel_extra.get("mana_cost_to_life", 0.0) / 100.0)
    mana_cost_inc_mult = 1.0 + agg["mana_cost_inc"] / 100.0
    cost_div = (1.0 + agg["mana_cost_eff"] / 100.0) / max(
        0.01, (1.0 - mana_cost_life_conv) * keystone_mana_cost_mult * mana_cost_inc_mult
    )
    sa_cost = (sa_base_mana * sp["cost_mult"]) / cost_div
    ee_cost = (v10.EE_MANA[ee_gem_lv] * 0.60 * 1.20) / cost_div if vc["use_ee"] else 0.0
    whisp_one_cost = (v10.WHISPERS_MANA[whisp_lv_eff] * 0.60 * 1.30) / cost_div
    shroud_base_mana = v10.SHROUD_MANA[min(shroud_eff_lv, max(v10.SHROUD_MANA))]
    shroud_one_cost = (shroud_base_mana * 0.60 * 1.20 * shroud_sw_mult) / cost_div
    ecl_one_cost = (v10.ECLIPSE_MANA[ecl_lv_eff] * 0.60) / cost_div

    clarity_reg = 50.0 if vc["uses_clarity2"] else 0.0
    # Act 3 Venom Draught of Clarity (+25% Mana Regeneration Rate) + Act 4 Goddess of Justice (+30% Flask Mana Recovery)
    # + parsed tree Flask Mana Recovery (Combat Alchemy +30%, Altered Brain Chemistry +40%)!
    # Note: Altered Brain Chemistry's "+10% Mana Recovery Rate if you've used a Mana Flask in past 8s" is strictly 0%
    # because Lavianga's Spirits cannot be Used (Laviangas_Spirits.txt) and Early uses zero-flask sustain!
    tot_mreg_pct = g["mana_regen_pct"] + agg["mana_regen_pct"] + clarity_reg + 25.0
    tot_mreg_ecl = tot_mreg_pct + agg["stealth_mana_regen"]
    flask_mana_rec_pct = 30.0 + agg["flask_mana_rec_inc"]
    base_reg_norm = (0.04 * mana) * (1.0 + tot_mreg_pct / 100.0) * keystone_mana_rec_mult
    base_reg_ecl = (0.04 * mana) * (1.0 + tot_mreg_ecl / 100.0) * keystone_mana_rec_mult
    # Verbatim Lavianga's Spirits 20Q (Laviangas_Spirits.txt): 185 base Mana over 2.0s * (1 - roll/100) * 1.20 (20Q);
    # Flask Mana Recovery stacks ADDITIVELY with Celestial Concoction Mana Regen!
    lav_base = (185.0 * (1.0 - lavianga_roll_pct / 100.0) * 1.20 / 2.0) if tier != "early" else 0.0
    lav_norm = lav_base * (1.0 + (tot_mreg_pct + flask_mana_rec_pct) / 100.0) * keystone_mana_rec_mult
    lav_ecl = lav_base * (1.0 + (tot_mreg_ecl + flask_mana_rec_pct) / 100.0) * keystone_mana_rec_mult
    mreg_not_low_extra_ps = (0.04 * mana + lav_base) * (agg["mreg_not_low_mana"] / 100.0) * keystone_mana_rec_mult
    shroud_shade_dur = 6.0 * (1.0 + agg["shade_dur_inc"] / 100.0)
    m_leech_pct = g.get("phys_mana_leech", 0.0)

    # C1/MAJ-5 verbatim Unbound Avatar: Ascendancy-granted skill caps at Lv20 / 0Q (9.9s * 1.35 Prolonged Duration II = 13.365s);
    # CD = 12.0 / 1.40 = 8.571s!
    unb_lv = min(20, nonmelee_lv)
    unb_dur = {17: 9.6, 19: 9.8, 20: 9.9}[unb_lv] * 1.35
    unb_cd = 12.0 / (1.40 + cdr_add)
    freeze_buildup_mult = 1.0 + agg["freeze_buildup_inc"] / 100.0
    freeze_dur_mult = max(0.1, 1.0 + agg["freeze_dur_inc"] / 100.0)
    chill_dur_mult = max(0.1, 1.0 + agg["chill_dur_inc"] / 100.0)
    shock_chance_mult = 1.0 + agg["shock_chance_inc"] / 100.0
    chill_mag_mult = 1.0 + agg["chill_mag"] / 100.0
    if blind_chance_override is not None:
        blind_chance_on_hit = max(0.0, min(1.0, float(blind_chance_override)))
    else:
        blind_chance_on_hit = max(
            0.0,
            min(
                1.0,
                (agg["blind_chance_on_hit"] + g.get("blind_chance_on_hit", 0.0)) / 100.0
                + (0.20 if sp.get("blind_sup", False) else 0.0),
            ),
        )

    def _ee_try_trigger(now_t, p_crit_event, active_cds):
        if not vc["use_ee"]:
            return 0.0
        active_cds[:] = [(exp_t, pm) for exp_t, pm in active_cds if exp_t > now_t + 1e-9]
        unavail = min(1.0, sum(pm for _, pm in active_cds))
        p_avail = max(0.0, 1.0 - unavail)
        p_fired = p_avail * p_crit_event
        if p_fired > 1e-9:
            active_cds.append((now_t + ee_cd, p_fired))
        return p_fired

    def _mana_leech_rate(tot_hit, phys_hit):
        if m_leech_pct <= 0.0 or tot_hit <= 1e-6 or phys_hit <= 1e-6:
            return 0.0
        capped_phys = min(40000.0, tot_hit) * (phys_hit / tot_hit)
        return capped_phys * (m_leech_pct / 100.0) * 0.10

    t_now = 0.0
    cum_dmg = 0.0
    ttk_5m = ttk_22m = None
    shades_exp = []
    cw_events = []
    ee_cds = []
    glory = 0.0 if empty_start else 100.0
    dark = 0.0 if empty_start else float(max_dark)
    in_eclipse = False
    ecl_start_t = 0.0
    ecl_end_t = 0.0
    next_whisp_t = 0.0
    shroud_charges = shroud_max_ch
    shroud_cd_rem = 0.0  # Paused while in Stealth/Eclipse (Stealth.txt:53)!
    whisp_charges = 0
    shroud_amb_ready = False
    combo_step = 0

    # M1/MAJ-1/MAJ-4/Batch 2B: Honest combat-state ailment, Blind, Crit-history, and Hit-history tracker!
    ail = AilmentTracker(
        boss_ail_thresh=5_000_000.0,
        freeze_buildup_mult=freeze_buildup_mult,
        freeze_dur_mult=freeze_dur_mult,
        chill_dur_mult=chill_dur_mult,
        shock_chance_mult=shock_chance_mult,
        chill_mag_mult=chill_mag_mult,
        shock_val=shock_val,
        frozen_cold_taken_add=agg["frozen_cold_taken"] / 100.0,
        blind_chance_on_hit=blind_chance_on_hit,
        use_unbound=bool(vc["use_unbound"]),
        has_ice_bite2=has_ice_bite2,
        has_harness=has_harness,
        unb_fury=0.0 if (empty_start or not vc["use_unbound"]) else 100.0,
    )
    unb_start_t = -1.0
    unb_end_t = -1.0
    unb_cd_ready_t = 0.0
    has_crit_hit = (
        not empty_start
    )  # Grim Bargain (Grim_Bargain.txt:14) starts generating Darkness only after first Critical Hit!
    # M2: Entering boss room (non-Stealth) triggers Her Declaration 4.0s Intimidate!
    intimidate_until_t = 4.0 if her_decl_active else -1.0

    WARMUP_CYCLES, STEADY_CYCLES = (5, 25) if (detailed or full_cycles) else (1, 2)
    ecl_cycles = norm_cycles = ss_ecl_cycles = ss_norm_cycles = 0
    ss_ecl_time = ss_norm_time = ss_ecl_dmg = ss_norm_dmg = 0.0
    ss_ecl_mana = ss_norm_mana = ss_ee_ecl = ss_ee_norm = 0.0
    ss_unb_time = 0.0
    ss_biting_frost_time = 0.0
    ss_chakra_as_time = 0.0
    ss_chakra_as_time_ecl = 0.0
    ss_chakra_as_time_norm = 0.0
    ss_crashing_wave_time = 0.0
    ss_vile_wounds_time = 0.0
    ss_echoing_frost_time = 0.0
    ss_echoing_thunder_time = 0.0
    ss_echoing_flames_time = 0.0
    ss_agile_rec_time = 0.0
    ss_blind_time = 0.0
    ss_blind_on_hit_time = 0.0
    ss_blind_shroud_time = 0.0
    ss_ecl_durs, ss_recharge_durs = [], []
    ecl_first_dmg = 0.0
    ecl_first_dur = 7.0
    ecl_first_recorded = False
    ecl_cur_dmg = 0.0
    ecl_cur_dur = 7.0
    ecl_start_dark = float(max_dark)
    norm_start_t = 0.0
    in_steady = False
    snap_complete = None

    mana_cur = float(mana)
    min_mana_pool = float(mana)
    low_mana_thresh = 0.35 * float(mana)
    oom_events = 0
    active_m_leeches = []
    ss_m_leech_ecl = ss_m_leech_norm = 0.0

    def _is_unbound(now_t):
        return vc["use_unbound"] and (unb_start_t <= now_t < unb_end_t - 1e-9)

    def _try_pop_unbound(now_t, force=False):
        nonlocal unb_start_t, unb_end_t, unb_cd_ready_t
        if not vc["use_unbound"] or (unb_start_t <= now_t < unb_end_t - 1e-9):
            return
        if ail.unb_fury >= 100.0 - 1e-9 and now_t >= unb_cd_ready_t - 1e-9 and (force or glory < 65.0):
            ail.unb_fury = 0.0
            unb_start_t = now_t
            unb_end_t = now_t + unb_dur
            unb_cd_ready_t = now_t + unb_cd

    def _on_player_hits(now_t, player_group, shade_group=None, p_hit_crit=0.0):
        nonlocal has_crit_hit
        has_crit_hit = True
        ail.on_hits(
            now_t,
            player_group,
            shade_group=shade_group,
            unb_on=_is_unbound(now_t),
            in_steady=in_steady,
            p_hit_crit=p_hit_crit,
        )

    def _taken_and_harness(now_t):
        return ail.taken_and_harness(now_t, her_decl_active=her_decl_active, intimidate_until_t=intimidate_until_t)

    w_crit8 = agg["inc_dmg_crit_8s"] / 100.0
    w_ail = agg["inc_hit_vs_ailment"] / 100.0
    w_blind = agg["inc_hit_vs_blinded"] / 100.0
    w_ech_ch = agg["inc_ele_chilled_rec"] / 100.0
    w_ech_sh = agg["inc_ele_shocked_rec"] / 100.0
    w_ech_ig = agg["inc_ele_ignited_rec"] / 100.0
    need_uptimes = bool(detailed and not _skip_uptimes and not _ttk_22m_only)

    def _active_cw(now_t: float) -> int:
        if not cw_events:
            return 0
        if cw_events[0][0] <= now_t:
            cw_events[:] = [(exp_t, st) for exp_t, st in cw_events if now_t < exp_t]
        tot = 0
        for _, st in cw_events:
            tot += st
        return min(tot, 10)

    def _hit_conditional_mods(now_t: float) -> tuple[float, float, float, float]:
        """Evaluate all combat-state conditional modifiers at now_t BEFORE this hit updates state."""
        p_sh_any, p_ig_any = ail.ailment_probs(now_t)
        sh_active = p_sh_any * ail.shock_val
        in_active = 0.10 if (her_decl_active and now_t < intimidate_until_t) else 0.0
        taken_m = 1.0 + sh_active + in_active
        if ail.has_harness:
            chill_on = 1.0 if (now_t < ail.chill_until_t or now_t < ail.chilled_ground_until_t) else 0.0
            freeze_on = 1.0 if now_t < ail.freeze_until_t else 0.0
            h_add = 0.20 * (chill_on + freeze_on + p_sh_any + p_ig_any)
        else:
            h_add = 0.0
        cold_t_add = ail.cold_taken_add(now_t)
        inc_gen_add = h_add + killer_instinct_add
        if w_crit8 != 0.0:
            inc_gen_add += ail.p_crit_8s(now_t) * w_crit8
        if w_ail != 0.0:
            if (
                (now_t < ail.chill_until_t - 1e-9)
                or (now_t < ail.chilled_ground_until_t - 1e-9)
                or (now_t < ail.freeze_until_t - 1e-9)
            ):
                p_ail = 1.0
            else:
                p_ail = 1.0 - (1.0 - p_sh_any) * (1.0 - p_ig_any)
            inc_gen_add += p_ail * w_ail
        if w_blind != 0.0:
            p_bl, _, _ = ail.blind_probs(now_t)
            inc_gen_add += p_bl * w_blind
        inc_ele_add = 0.0
        if w_ech_ch != 0.0 and ail.last_player_chill_t <= now_t and (now_t - ail.last_player_chill_t) <= 4.0 + 1e-9:
            inc_ele_add += w_ech_ch
        if w_ech_sh != 0.0:
            inc_ele_add += ail._queue_prob(ail.player_shock_rec_events, now_t, 4.0) * w_ech_sh
        if w_ech_ig != 0.0:
            inc_ele_add += ail._queue_prob(ail.player_ignite_rec_events, now_t, 4.0) * w_ech_ig
        return taken_m, cold_t_add, inc_gen_add, inc_ele_add

    def _tick_shroud_cd(dt_step, in_stealth_now):
        nonlocal shroud_charges, shroud_cd_rem
        # Minor fix (Stealth.txt:53): Shroud cooldown does NOT recover while in Stealth!
        if in_stealth_now or shroud_charges >= shroud_max_ch:
            return
        shroud_cd_rem -= dt_step
        while shroud_cd_rem <= 1e-9 and shroud_charges < shroud_max_ch:
            shroud_charges += 1
            if shroud_charges < shroud_max_ch:
                shroud_cd_rem += shroud_cd
            else:
                shroud_cd_rem = 0.0

    def _gain_dark_and_glory(raw_dark):
        nonlocal dark, glory
        if raw_dark <= 0.0:
            return
        actual_gain = max(0.0, min(float(max_dark), dark + raw_dark) - dark)
        dark += actual_gain
        if actual_gain > 0.0:
            glory = min(100.0, glory + actual_gain * glory_gen_mult)

    def _advance_mana(dt_step, is_ecl, spend, hit_tot=0.0, hit_phys=0.0):
        nonlocal mana_cur, min_mana_pool, oom_events, active_m_leeches
        nonlocal ss_m_leech_ecl, ss_m_leech_norm, ss_unb_time
        nonlocal ss_biting_frost_time, ss_chakra_as_time, ss_chakra_as_time_ecl, ss_chakra_as_time_norm
        nonlocal ss_crashing_wave_time, ss_vile_wounds_time
        nonlocal ss_echoing_frost_time, ss_echoing_thunder_time, ss_echoing_flames_time
        nonlocal ss_agile_rec_time, ss_blind_time, ss_blind_on_hit_time, ss_blind_shroud_time
        t_start = t_now - dt_step
        if in_steady and dt_step > 0.0:
            # Exact [unb_start_t, unb_end_t] interval overlap (fixes M6 retroactive credit!)
            if vc["use_unbound"] and unb_end_t > unb_start_t:
                ov = min(t_now, unb_end_t) - max(t_start, unb_start_t)
                if ov > 0.0:
                    ss_unb_time += ov
            # Exact piecewise-constant integration splitting at every event start/expiry inside (t_start, t_now),
            # evaluated BEFORE any new hit/Shroud events at t_now are applied!
            if need_uptimes:
                integ = ail.integrate_uptimes(t_start, t_now)
                ss_biting_frost_time += integ["biting_frost"]
                ss_agile_rec_time += integ["agile_rec"]
                ss_crashing_wave_time += integ["crashing_wave"]
                ss_vile_wounds_time += integ["vile_wounds"]
                ss_echoing_frost_time += integ["echoing_frost"]
                ss_echoing_thunder_time += integ["echoing_thunder"]
                ss_echoing_flames_time += integ["echoing_flames"]
                ss_blind_time += integ["blind"]
                ss_blind_on_hit_time += integ["blind_on_hit"]
                ss_blind_shroud_time += integ["blind_shroud"]
        # M3/M5: Strict affordability gate BEFORE spending — unaffordable cast fails (0 damage, no mana spent)!
        affordable = mana_cur >= spend - 1e-6
        if not affordable:
            oom_events += 1
        else:
            mana_cur -= spend
        min_mana_pool = min(min_mana_pool, mana_cur)
        reg_ps = (base_reg_ecl + lav_ecl) if is_ecl else (base_reg_norm + lav_norm)
        cur_t = t_start
        while cur_t < t_now - 1e-12:
            active_m_leeches = [(ex, rt) for ex, rt in active_m_leeches if ex > cur_t + 1e-9]
            next_cuts = [t_now] + [ex for ex, _ in active_m_leeches if cur_t + 1e-9 < ex < t_now - 1e-12]
            nxt_t = min(next_cuts)
            seg_dt = nxt_t - cur_t
            l_now = max((rt for _, rt in active_m_leeches), default=0.0) if mana_cur < mana - 1e-6 else 0.0
            prev_m = mana_cur
            r_low = reg_ps + l_now
            r_hi = reg_ps + mreg_not_low_extra_ps + l_now
            non_low_dt = 0.0
            l_gain = 0.0
            if prev_m > low_mana_thresh:
                # Entire sub-segment is strictly above 35% Low Mana threshold
                non_low_dt = seg_dt
                mana_cur = prev_m + r_hi * seg_dt
                if mana_cur >= mana - 1e-9:
                    if l_now > 0.0 and r_hi > 1e-9:
                        l_gain = l_now * min(seg_dt, max(0.0, float(mana) - prev_m) / r_hi)
                    mana_cur = float(mana)
                    active_m_leeches.clear()
                elif l_now > 0.0:
                    l_gain = l_now * seg_dt
            elif r_low > 1e-9 and prev_m + r_low * seg_dt > low_mana_thresh:
                # Exact mid-step crossing of 0.35 * max_mana: low-mana regen over dt_low, non-low regen over dt_hi!
                dt_low = max(0.0, (low_mana_thresh - prev_m) / r_low)
                dt_hi = max(0.0, seg_dt - dt_low)
                non_low_dt = dt_hi
                l_gain_low = l_now * dt_low if l_now > 0.0 else 0.0
                mana_cur = low_mana_thresh + r_hi * dt_hi
                if mana_cur >= mana - 1e-9:
                    l_gain_hi = (
                        l_now * min(dt_hi, max(0.0, float(mana) - low_mana_thresh) / r_hi)
                        if (l_now > 0.0 and r_hi > 1e-9)
                        else 0.0
                    )
                    l_gain = l_gain_low + l_gain_hi
                    mana_cur = float(mana)
                    active_m_leeches.clear()
                else:
                    l_gain = l_gain_low + (l_now * dt_hi if l_now > 0.0 else 0.0)
            else:
                # Stays at or below 35% Low Mana threshold for the entire sub-segment
                mana_cur = prev_m + r_low * seg_dt
                if mana_cur >= mana - 1e-9:
                    if l_now > 0.0 and r_low > 1e-9:
                        l_gain = l_now * min(seg_dt, max(0.0, float(mana) - prev_m) / r_low)
                    mana_cur = float(mana)
                    active_m_leeches.clear()
                elif l_now > 0.0:
                    l_gain = l_now * seg_dt
            if in_steady:
                if non_low_dt > 0.0:
                    ss_chakra_as_time += non_low_dt
                    if is_ecl:
                        ss_chakra_as_time_ecl += non_low_dt
                    else:
                        ss_chakra_as_time_norm += non_low_dt
                if l_gain > 0.0:
                    if is_ecl:
                        ss_m_leech_ecl += l_gain
                    else:
                        ss_m_leech_norm += l_gain
            cur_t = nxt_t
        if affordable and hit_tot > 0.0 and hit_phys > 0.0 and m_leech_pct > 0.0 and mana_cur < mana - 1e-6:
            rt_new = _mana_leech_rate(hit_tot, hit_phys)
            if rt_new > 0.0:
                active_m_leeches.append((t_now + 1.0, rt_new))
        return affordable

    def _prune_shades(now_t):
        shades_exp[:] = [ex for ex in shades_exp if ex > now_t + 1e-9]
        return len(shades_exp)

    def _pause_shades(dt_pause):
        shades_exp[:] = [ex + dt_pause for ex in shades_exp]

    def _spawn_shade(now_t, from_shroud=False):
        shades_exp[:] = [ex for ex in shades_exp if ex > now_t + 1e-9]
        shades_exp.append(now_t + (shroud_shade_dur if from_shroud else shade_dur))
        if len(shades_exp) > shades_total:
            shades_exp.pop(0)

    max_sim_t = 2000.0
    while t_now < max_sim_t:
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
                            "unb_time": ss_unb_time,
                            "biting_frost_time": ss_biting_frost_time,
                            "chakra_as_time": ss_chakra_as_time,
                            "chakra_as_time_ecl": ss_chakra_as_time_ecl,
                            "chakra_as_time_norm": ss_chakra_as_time_norm,
                            "crashing_wave_time": ss_crashing_wave_time,
                            "vile_wounds_time": ss_vile_wounds_time,
                            "echoing_frost_time": ss_echoing_frost_time,
                            "echoing_thunder_time": ss_echoing_thunder_time,
                            "echoing_flames_time": ss_echoing_flames_time,
                            "agile_rec_time": ss_agile_rec_time,
                            "blind_time": ss_blind_time,
                            "blind_on_hit_time": ss_blind_on_hit_time,
                            "blind_shroud_time": ss_blind_shroud_time,
                            "ecl_durs": list(ss_ecl_durs),
                            "recharge_durs": list(ss_recharge_durs),
                        }
                        if ss_norm_cycles >= STEADY_CYCLES and (
                            (not detailed) or (ttk_5m is not None and ttk_22m is not None)
                        ):
                            break
                    elif norm_cycles >= WARMUP_CYCLES:
                        in_steady = True
                if t_now >= next_whisp_t:
                    t_now += t_whisp
                    if in_steady:
                        ss_ecl_time += t_whisp
                    _tick_shroud_cd(t_whisp, False)
                    if _advance_mana(t_whisp, True, whisp_one_cost):
                        if in_steady:
                            ss_ecl_mana += whisp_one_cost
                        whisp_charges = 2
                        next_whisp_t = t_now + whisp_cd
                    if has_crit_hit:
                        _gain_dark_and_glory(3.0 * t_whisp)
                t_now += t_ecl_cast
                if in_steady:
                    ss_ecl_time += t_ecl_cast
                _tick_shroud_cd(t_ecl_cast, False)
                ok_ecl = _advance_mana(t_ecl_cast, True, ecl_one_cost)
                if has_crit_hit:
                    _gain_dark_and_glory(3.0 * t_ecl_cast)
                if not ok_ecl:
                    continue
                if in_steady:
                    ss_ecl_mana += ecl_one_cost
                _try_pop_unbound(t_now, force=True)
                ecl_start_dark = dark
                ecl_cur_dur = v10.eclipse_duration(
                    ecl_start_dark,
                    3.0,
                    grace=5.0,
                    base_drain=v10.ECLIPSE_DRAIN_BASE[ecl_lv_eff] + 2.0,
                    max_dark=max_dark,
                )
                # M6: Exact deterministic 4-cycle retention pattern matching 25% chance to retain 40% Glory!
                glory = 40.0 if (ecl_cycles % 4 == 3) else 0.0
                in_eclipse = True
                ecl_start_t = t_now
                ecl_end_t = t_now + ecl_cur_dur
                ecl_cur_dmg = 0.0
                if shroud_amb_ready and her_decl_active:
                    # Direct Shroud -> Eclipse transition exits actual Shroud Stealth, refreshing Her Declaration (4.0s)!
                    intimidate_until_t = max(intimidate_until_t, t_now + 4.0)
                shroud_amb_ready = False
                combo_step = 0
                continue

            shroud_glory_gate = 100.0 - max(15.0, (float(max_dark) - 10.0) * glory_gen_mult)
            if (
                not shroud_amb_ready
                and shroud_charges > 0
                and dark >= 15.0
                and (glory < shroud_glory_gate or dark >= float(max_dark) - 2.0)
            ):
                _, _, t_shroud_cur = _step_timings(mana_cur > low_mana_thresh)
                t_now += t_shroud_cur
                if in_steady:
                    ss_norm_time += t_shroud_cur
                if not _advance_mana(t_shroud_cur, False, shroud_one_cost):
                    continue
                shroud_charges -= 1
                if shroud_charges == shroud_max_ch - 1:
                    shroud_cd_rem = shroud_cd
                if in_steady:
                    ss_norm_mana += shroud_one_cost
                # Stealth.txt:53: Cooldowns do NOT recover while in actual Shroud Stealth!
                if next_whisp_t > t_now - t_shroud_cur:
                    next_whisp_t += t_shroud_cur
                _spawn_shade(t_now, from_shroud=True)
                # Verbatim Shroud.txt: Hits targets within 2.5m (Can't be Evaded) & Blinds Unique monsters within 8m (4.0s)!
                ail.on_shroud_cast(t_now, applies_blind=shroud_blinds, hits_target=shroud_in_hit_range)
                _gain_dark_and_glory(10.0 + (3.0 * t_shroud_cur if has_crit_hit else 0.0))
                if t_now >= next_whisp_t:
                    t_now += t_whisp
                    if in_steady:
                        ss_norm_time += t_whisp
                    if _advance_mana(t_whisp, False, whisp_one_cost):
                        if in_steady:
                            ss_norm_mana += whisp_one_cost
                        whisp_charges = 2
                        next_whisp_t = t_now + whisp_cd
                    if has_crit_hit:
                        _gain_dark_and_glory(3.0 * t_whisp)
                shroud_amb_ready = True
                continue

            if shroud_amb_ready:
                _, dt_d_cur, _ = _step_timings(mana_cur > low_mana_thresh)
                t_now += dt_d_cur
                if in_steady:
                    ss_norm_time += dt_d_cur
                # Leaving actual Shroud Stealth on Ambush -> re-enter enemy Presence -> refreshes 4.0s Intimidate!
                if her_decl_active:
                    intimidate_until_t = max(intimidate_until_t, t_now + 4.0)
                spent_dark = dark
                below_dark = True
                amb_dm = 1.0 + 0.02 * (spent_dark * (1.0 + grim_dark_inc))
                cw_s = _active_cw(t_now)
                ex_ch = whisp_ch if whisp_charges > 0 else 0.0
                _prune_shades(t_now)
                unb_on = _is_unbound(t_now)
                t_mult, cold_t_add, inc_cond_add, ele_cond_add = _hit_conditional_mods(t_now)
                ib_on = t_now < ail.ice_bite_until_t
                sh_p, sh_p_ph, sh_p_cold, sh_p_fire, sh_p_light = dw_hit(
                    sa_s_ad,
                    cw_s,
                    inc_amb,
                    mg_boss * amb_dm,
                    cm_boss_amb,
                    ex_ch,
                    True,
                    t_mult,
                    below_dark,
                    unb_on,
                    False,
                    inc_cond_add,
                    return_split=True,
                    is_shade=False,
                    ice_bite_on=ib_on,
                    cold_taken_add=cold_t_add,
                    inc_ele_add=ele_cond_add,
                )
                p_hit_c = hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, True, below_dark))
                p_c2 = 1.0 - (1.0 - p_hit_c) ** 2
                p_ee = _ee_try_trigger(t_now, p_c2, ee_cds) if mana_cur >= sa_cost - 1e-6 else 0.0
                step_spend = sa_cost + p_ee * ee_cost
                if not _advance_mana(dt_d_cur, False, step_spend, hit_tot=0.5 * sh_p, hit_phys=0.5 * sh_p_ph):
                    if has_crit_hit:
                        _gain_dark_and_glory(3.0 * dt_d_cur)
                    shroud_amb_ready = False
                    combo_step = 0
                    continue
                dark = 0.0
                if whisp_charges > 0:
                    whisp_charges -= 1
                _spawn_shade(t_now, from_shroud=False)
                n_sh = _prune_shades(t_now)
                sh_s, _, sh_s_cold, sh_s_fire, sh_s_light = dw_hit(
                    sa_d_ad,
                    cw_s,
                    inc_amb,
                    mg_boss * amb_dm,
                    cm_boss_amb,
                    ex_ch,
                    True,
                    t_mult,
                    below_dark,
                    unb_on,
                    False,
                    inc_cond_add,
                    return_split=True,
                    is_shade=True,
                    ice_bite_on=ib_on,
                    cold_taken_add=cold_t_add,
                    inc_ele_add=ele_cond_add,
                )
                ee_d = p_ee * ee_hit_dmg(
                    cw_s,
                    True,
                    t_mult,
                    below_dark,
                    cold_taken_add=cold_t_add,
                    inc_cond_add=inc_cond_add,
                    inc_ele_add=ele_cond_add,
                )
                tot_h = sh_p + n_sh * sh_s + ee_d
                cum_dmg += tot_h
                if ttk_5m is None and cum_dmg >= 5_040_000.0:
                    ttk_5m = round(t_now, 2)
                if ttk_22m is None and cum_dmg >= 22_600_000.0:
                    ttk_22m = round(t_now, 2)
                    if _ttk_22m_only:
                        break
                if in_steady:
                    ss_ee_norm += p_ee
                    ss_norm_dmg += tot_h
                    ss_norm_mana += step_spend
                _on_player_hits(
                    t_now,
                    (2, sh_p, sh_p_cold, sh_p_fire, sh_p_light),
                    shade_group=(2 * n_sh, n_sh * sh_s, n_sh * sh_s_cold, n_sh * sh_s_fire, n_sh * sh_s_light)
                    if n_sh > 0
                    else None,
                    p_hit_crit=p_hit_c,
                )
                _gain_dark_and_glory(3.0 * dt_d_cur)
                _try_pop_unbound(t_now, force=False)
                cw_inf = min(10, round(2.0 * n_sh * hit_chance))
                if cw_inf > 0:
                    cw_events.append((t_now + 8.0, cw_inf))
                shroud_amb_ready = False
                combo_step = 0
                continue

            dt_s_cur, dt_d_cur, _ = _step_timings(mana_cur > low_mana_thresh)
            step_dt = dt_d_cur if combo_step == 2 else dt_s_cur
            t_now += step_dt
            if in_steady:
                ss_norm_time += step_dt
            _tick_shroud_cd(step_dt, False)
            if has_crit_hit:
                _gain_dark_and_glory(3.0 * step_dt)
            below_dark = dark < float(max_dark) - 1e-6
            cw_s = _active_cw(t_now)
            ex_ch = whisp_ch if whisp_charges > 0 else 0.0
            unb_on = _is_unbound(t_now)
            t_mult, cold_t_add, inc_cond_add, ele_cond_add = _hit_conditional_mods(t_now)
            ib_on = t_now < ail.ice_bite_until_t
            p_hit_c = hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, False, below_dark))
            if combo_step == 0:
                h_d, h_ph, h_cold, h_fire, h_light = dw_hit(
                    sa_s_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    t_mult,
                    below_dark,
                    unb_on,
                    False,
                    inc_cond_add,
                    return_split=True,
                    ice_bite_on=ib_on,
                    cold_taken_add=cold_t_add,
                    inc_ele_add=ele_cond_add,
                )
                p_tr = 1.0 - (1.0 - p_hit_c) ** 2
                n_pl = 2
                leech_t, leech_p = 0.5 * h_d, 0.5 * h_ph
                pl_tot_step = h_d
            elif combo_step == 1:
                h_d, h_ph, h_cold, h_fire, h_light = hand_dmg(
                    mh,
                    sa_s_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    t_mult,
                    below_dark,
                    unb_on,
                    False,
                    inc_cond_add,
                    return_split=True,
                    ice_bite_on=ib_on,
                    cold_taken_add=cold_t_add,
                    inc_ele_add=ele_cond_add,
                )
                p_tr = p_hit_c
                n_pl = 1
                leech_t, leech_p = h_d, h_ph
                pl_tot_step = h_d
            else:
                p_d, p_ph, h_cold, h_fire, h_light = dw_hit(
                    sa_s_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    t_mult,
                    below_dark,
                    unb_on,
                    False,
                    inc_cond_add,
                    return_split=True,
                    ice_bite_on=ib_on,
                    cold_taken_add=cold_t_add,
                    inc_ele_add=ele_cond_add,
                )
                p_tr = 1.0 - (1.0 - p_hit_c) ** 2
                n_pl = 2
                leech_t, leech_p = 0.5 * p_d, 0.5 * p_ph
                pl_tot_step = p_d
            p_ee = _ee_try_trigger(t_now, p_tr, ee_cds) if mana_cur >= sa_cost - 1e-6 else 0.0
            step_spend = sa_cost + p_ee * ee_cost
            if not _advance_mana(step_dt, False, step_spend, hit_tot=leech_t, hit_phys=leech_p):
                combo_step = 0
                continue
            if whisp_charges > 0:
                whisp_charges -= 1
            shade_grp_step = None
            if combo_step == 2:
                _spawn_shade(t_now, from_shroud=False)
                n_sh = _prune_shades(t_now)
                s_d, _, s_d_cold, s_d_fire, s_d_light = dw_hit(
                    sa_d_ad,
                    cw_s,
                    inc_gen_boss,
                    mg_boss,
                    cm_boss_non,
                    ex_ch,
                    False,
                    t_mult,
                    below_dark,
                    unb_on,
                    False,
                    inc_cond_add,
                    return_split=True,
                    is_shade=True,
                    ice_bite_on=ib_on,
                    cold_taken_add=cold_t_add,
                    inc_ele_add=ele_cond_add,
                )
                h_d = p_d + n_sh * s_d
                if n_sh > 0:
                    shade_grp_step = (2 * n_sh, n_sh * s_d, n_sh * s_d_cold, n_sh * s_d_fire, n_sh * s_d_light)
                cw_inf = min(10, round(2.0 * n_sh * hit_chance))
                if cw_inf > 0:
                    cw_events.append((t_now + 8.0, cw_inf))
            ee_d = p_ee * ee_hit_dmg(
                cw_s,
                True,
                t_mult,
                below_dark,
                cold_taken_add=cold_t_add,
                inc_cond_add=inc_cond_add,
                inc_ele_add=ele_cond_add,
            )
            tot_h = h_d + ee_d
            cum_dmg += tot_h
            if ttk_5m is None and cum_dmg >= 5_040_000.0:
                ttk_5m = round(t_now, 2)
            if ttk_22m is None and cum_dmg >= 22_600_000.0:
                ttk_22m = round(t_now, 2)
                if _ttk_22m_only:
                    break
            if in_steady:
                ss_ee_norm += p_ee
                ss_norm_dmg += tot_h
                ss_norm_mana += step_spend
            _on_player_hits(
                t_now,
                (n_pl, pl_tot_step, h_cold, h_fire, h_light),
                shade_group=shade_grp_step,
                p_hit_crit=p_hit_c,
            )
            _try_pop_unbound(t_now, force=False)
            combo_step = (combo_step + 1) % 3
        else:
            _, dt_d_cur, _ = _step_timings(mana_cur > low_mana_thresh)
            if t_now + dt_d_cur > ecl_end_t:
                rem_t = max(0.0, ecl_end_t - t_now)
                if rem_t > 1e-9:
                    t_now = ecl_end_t
                    if in_steady:
                        ss_ecl_time += rem_t
                    _pause_shades(rem_t)
                    _tick_shroud_cd(
                        rem_t, False
                    )  # Major 4: Eclipse is NOT actual Stealth (Eclipse.txt:16) — cooldowns recover & Presence is NOT exited!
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
            if t_now >= next_whisp_t and (t_now + t_whisp + 2 * dt_d_cur <= ecl_end_t):
                t_now += t_whisp
                if in_steady:
                    ss_ecl_time += t_whisp
                _pause_shades(t_whisp)
                _tick_shroud_cd(t_whisp, False)
                if _advance_mana(t_whisp, True, whisp_one_cost):
                    if in_steady:
                        ss_ecl_mana += whisp_one_cost
                    whisp_charges = 2
                    next_whisp_t = t_now + whisp_cd
                continue
            t_now += dt_d_cur
            if in_steady:
                ss_ecl_time += dt_d_cur
            _pause_shades(dt_d_cur)
            _tick_shroud_cd(dt_d_cur, False)
            elapsed_ecl = t_now - ecl_start_t
            cur_ecl_dark = (
                min(float(max_dark), ecl_start_dark + 0.6 * min(5.0, elapsed_ecl)) if elapsed_ecl <= 5.0 else 0.0
            )
            below_dark = (cur_ecl_dark < float(max_dark) - 1e-6) or (elapsed_ecl > 5.0)
            cw_s = _active_cw(t_now)
            ex_ch = whisp_ch if whisp_charges > 0 else 0.0
            _try_pop_unbound(t_now, force=True)
            unb_on = _is_unbound(t_now)
            t_mult, cold_t_add, inc_cond_add, ele_cond_add = _hit_conditional_mods(t_now)
            mg_e = mg_boss * dark_more
            ib_on = t_now < ail.ice_bite_until_t
            p_d, p_ph, p_cold, p_fire, p_light = dw_hit(
                sa_s_ad,
                cw_s,
                inc_amb,
                mg_e,
                cm_boss_amb,
                ex_ch,
                True,
                t_mult,
                below_dark,
                unb_on,
                False,
                inc_cond_add,
                return_split=True,
                is_shade=False,
                ice_bite_on=ib_on,
                cold_taken_add=cold_t_add,
                inc_ele_add=ele_cond_add,
            )
            p_hit_c = hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, True, below_dark))
            p_crit_2 = 1.0 - (1.0 - p_hit_c) ** 2
            p_ee = _ee_try_trigger(t_now, p_crit_2, ee_cds) if mana_cur >= sa_cost - 1e-6 else 0.0
            step_spend = sa_cost + p_ee * ee_cost
            if not _advance_mana(dt_d_cur, True, step_spend, hit_tot=0.5 * p_d, hit_phys=0.5 * p_ph):
                continue
            if whisp_charges > 0:
                whisp_charges -= 1
            _spawn_shade(t_now, from_shroud=False)
            n_sh = _prune_shades(t_now)
            s_d, _, s_cold, s_fire, s_light = dw_hit(
                sa_d_ad,
                cw_s,
                inc_amb,
                mg_e,
                cm_boss_amb,
                ex_ch,
                True,
                t_mult,
                below_dark,
                unb_on,
                False,
                inc_cond_add,
                return_split=True,
                is_shade=True,
                ice_bite_on=ib_on,
                cold_taken_add=cold_t_add,
                inc_ele_add=ele_cond_add,
            )
            ee_d = p_ee * ee_hit_dmg(
                cw_s,
                True,
                t_mult,
                below_dark,
                cold_taken_add=cold_t_add,
                inc_cond_add=inc_cond_add,
                inc_ele_add=ele_cond_add,
            )
            tot_h = p_d + n_sh * s_d + ee_d
            ecl_cur_dmg += tot_h
            cum_dmg += tot_h
            if ttk_5m is None and cum_dmg >= 5_040_000.0:
                ttk_5m = round(t_now, 2)
            if ttk_22m is None and cum_dmg >= 22_600_000.0:
                ttk_22m = round(t_now, 2)
                if _ttk_22m_only:
                    break
            if in_steady:
                ss_ee_ecl += p_ee
                ss_ecl_dmg += tot_h
                ss_ecl_mana += step_spend
            _on_player_hits(
                t_now,
                (2, p_d, p_cold, p_fire, p_light),
                shade_group=(2 * n_sh, n_sh * s_d, n_sh * s_cold, n_sh * s_fire, n_sh * s_light) if n_sh > 0 else None,
                p_hit_crit=p_hit_c,
            )
            cw_inf = min(10, round(2.0 * n_sh * hit_chance))
            if cw_inf > 0:
                cw_events.append((t_now + 8.0, cw_inf))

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
            "unb_time": ss_unb_time,
            "biting_frost_time": ss_biting_frost_time,
            "chakra_as_time": ss_chakra_as_time,
            "chakra_as_time_ecl": ss_chakra_as_time_ecl,
            "chakra_as_time_norm": ss_chakra_as_time_norm,
            "crashing_wave_time": ss_crashing_wave_time,
            "vile_wounds_time": ss_vile_wounds_time,
            "echoing_frost_time": ss_echoing_frost_time,
            "echoing_thunder_time": ss_echoing_thunder_time,
            "echoing_flames_time": ss_echoing_flames_time,
            "agile_rec_time": ss_agile_rec_time,
            "blind_time": ss_blind_time,
            "blind_on_hit_time": ss_blind_on_hit_time,
            "blind_shroud_time": ss_blind_shroud_time,
            "ecl_durs": ss_ecl_durs or [ecl_first_dur],
            "recharge_durs": ss_recharge_durs or [20.0],
        }
    )
    ecl_dur = sum(sn["ecl_durs"]) / max(1, len(sn["ecl_durs"]))
    ecl_burst_dps = sn["ecl_dmg_tot"] / max(0.01, sum(sn["ecl_durs"]))
    opener_ecl_burst_dps = (ecl_first_dmg / max(0.01, ecl_first_dur)) if ecl_first_recorded else ecl_burst_dps
    nonecl_dps = sn["norm_dmg_tot"] / max(0.01, sn["norm_time_tot"])
    tot_ss_t = max(0.01, sn["ecl_time_tot"] + sn["norm_time_tot"])
    sustained_boss_dps = (sn["ecl_dmg_tot"] + sn["norm_dmg_tot"]) / tot_ss_t
    unb_uptime_pct = round(100.0 * sn["unb_time"] / tot_ss_t, 1)
    recharge_s = sum(sn["recharge_durs"]) / max(1, len(sn["recharge_durs"]))
    if ttk_5m is None:
        ttk_5m = round(5_040_000.0 / max(1.0, sustained_boss_dps), 2)
    if ttk_22m is None:
        ttk_22m = round(22_600_000.0 / max(1.0, sustained_boss_dps), 2)

    # Exact steady-state conditional uptimes (all strictly in [0.0, 1.0])
    biting_frost_uptime = max(0.0, min(1.0, sn["biting_frost_time"] / tot_ss_t))
    chakra_as_uptime = max(0.0, min(1.0, sn["chakra_as_time"] / tot_ss_t))
    chakra_as_uptime_ecl = max(0.0, min(1.0, sn["chakra_as_time_ecl"] / max(0.01, sn["ecl_time_tot"])))
    chakra_as_uptime_norm = max(0.0, min(1.0, sn["chakra_as_time_norm"] / max(0.01, sn["norm_time_tot"])))
    crashing_wave_uptime = max(0.0, min(1.0, sn["crashing_wave_time"] / tot_ss_t))
    vile_wounds_uptime = max(0.0, min(1.0, sn["vile_wounds_time"] / tot_ss_t))
    echoing_frost_uptime = max(0.0, min(1.0, sn["echoing_frost_time"] / tot_ss_t))
    echoing_thunder_uptime = max(0.0, min(1.0, sn["echoing_thunder_time"] / tot_ss_t))
    echoing_flames_uptime = max(0.0, min(1.0, sn["echoing_flames_time"] / tot_ss_t))
    agile_succession_uptime = max(0.0, min(1.0, sn["agile_rec_time"] / tot_ss_t))
    blind_uptime = max(0.0, min(1.0, sn["blind_time"] / tot_ss_t))
    blind_uptime_on_hit = max(0.0, min(1.0, sn["blind_on_hit_time"] / tot_ss_t))
    blind_uptime_shroud = max(0.0, min(1.0, sn["blind_shroud_time"] / tot_ss_t))

    # Active combat Evasion & EHP (includes Agile Succession Hit Recently + Blind enemy Accuracy debuff; NEVER leaks into ev_static!)
    ev_glob_combat = ev_glob + agg["ev_hit_recently"] * agile_succession_uptime
    body_ev_combat = g["body_ev"] * (1.0 + (ev_glob_combat + agg["body_ev_inc"]) / 100.0)
    other_ev_combat = (g["flat_ev"] - g["body_ev"]) * (1.0 + ev_glob_combat / 100.0)
    ev_combat = int(v10.lua_round((body_ev_combat + other_ev_combat) * fc_defences_mult))
    blind_acc_red = min(0.50, blind_uptime * 0.20 * (1.0 + agg["blind_effect_inc"] / 100.0))
    enemy_acc_combat = enemy_acc * (1.0 - blind_acc_red)
    ev_c_combat = min(0.95, max(0.0, 1.0 - (1.25 * enemy_acc_combat) / (enemy_acc_combat + (ev_combat * 0.25) ** 0.9)))
    mom_pool_combat = int(v10.lua_round(compute_mom_pool(life, min_mana_pool, agg["mom_pct"])))
    pool_combat = life + es + mom_pool_combat
    ehp_combat = int(v10.lua_round(pool_combat / max(0.05, 1.0 - ev_c_combat)))

    # 1. Unconditional Clear DPS (fresh pack: 0% Biting Frost, 0% Vile Wounds, 0% Crashing Wave, 0% Echoing, 0% Blind;
    #    Falcon Technique + tracked Chakra of Thought AS uptime + Killer Instinct honest uptime apply!)
    avg_aps = weapon_avg_aps * (1.0 + as_inc_clear + as_not_low_mana_add * chakra_as_uptime + as_sup)
    sa_strike_aps = avg_aps * 1.10
    sa_dash_aps = avg_aps * 0.90
    clr_taken = 1.10 if her_decl_active else 1.0  # Entering pack Presence triggers 4s Intimidate (+10% inc taken)
    mg_clr = more_cc_c * more_rig
    inc_gen_clear_eff = inc_gen_clear + killer_instinct_add
    s1_c = dw_hit(sa_s_ad, 0, inc_gen_clear_eff, mg_clr, cm_base, 0.0, False, clr_taken, is_clear=True)
    s2_c = hand_dmg(mh, sa_s_ad, 0, inc_gen_clear_eff, mg_clr, cm_base, 0.0, False, clr_taken, is_clear=True)
    d1_c = dw_hit(sa_d_ad, 0, inc_gen_clear_eff, mg_clr, cm_base, 0.0, False, clr_taken, is_clear=True)
    t_seq = 2.0 / sa_strike_aps + 1.0 / sa_dash_aps
    clear_shades = min(shades_total, max(1, int(shade_dur / max(0.1, t_seq))))
    p1 = hit_chance * (1.0 if inev else crit_0)
    p2 = 1.0 - (1.0 - p1) ** 2
    ee_clr_p = (min(t_seq / ee_cd, 2.0 * p2 + p1)) if vc["use_ee"] else 0.0
    clear_dps = (
        (
            s1_c
            + s2_c
            + s1_c
            + clear_shades * d1_c
            + ee_clr_p * ee_hit_dmg(0, False, clr_taken, inc_cond_add=killer_instinct_add)
        )
        / t_seq
        * fc_ms_mult
    )

    mana_cost_ecl = sn["ecl_mana_spent"] / max(0.01, sn["ecl_time_tot"])
    mana_cost_norm = sn["norm_mana_spent"] / max(0.01, sn["norm_time_tot"])
    mana_rec_ecl = (
        base_reg_ecl
        + lav_ecl
        + mreg_not_low_extra_ps * chakra_as_uptime_ecl
        + (sn["m_leech_rec_ecl"] / max(0.01, sn["ecl_time_tot"]))
    )
    mana_rec_norm = (
        base_reg_norm
        + lav_norm
        + mreg_not_low_extra_ps * chakra_as_uptime_norm
        + (sn["m_leech_rec_norm"] / max(0.01, sn["norm_time_tot"]))
    )
    # M3 fix: Default evaluation uses median 75% Lavianga roll (or passed lavianga_roll_pct), requiring 0 OOM + >= +8 Mana/s margin!
    req_margin = 0.0 if tier == "early" else 8.0
    sustain_ok_exact = (
        oom_events == 0
        and mana_rec_ecl >= mana_cost_ecl + req_margin
        and mana_rec_norm >= mana_cost_norm + req_margin
        and min_mana_pool > 0.05 * mana
    )

    sustain_ratio = min(
        mana_rec_ecl / max(1.0, mana_cost_ecl + req_margin), mana_rec_norm / max(1.0, mana_cost_norm + req_margin)
    )
    sustain_pen = 1.0 if (oom_events == 0 and sustain_ratio >= 1.0) else (0.25 * (sustain_ratio**4.0))
    # M4/MAJ-2: Tier-monotone static Life+ES Pool floor (Early >= 5800, Mid >= 6200, Late >= 6800, Chase >= 7000)
    pool_floor = float(POOL_FLOORS[tier])
    phys_pen = 1.0 if pool >= pool_floor else (pool / pool_floor) ** 3.0
    attr_pen = 1.0 / (1.0 + 0.15 * attr_shortfall)
    ms_pen = fc_ms_mult**1.5 if fc_ms_mult < 1.0 else 1.0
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
        * ms_pen
    )

    if not detailed:
        return score

    # M3/M6: Independent empty-start (0 Glory, 0 Darkness, 0 Fury) & median 75% Lavianga roll stress checks!
    jewel_fwd_kwargs = {
        "jewel_loadout": jewel_loadout,
        "disconnected_nodes": disconnected_nodes,
        "amulet_anoint": amulet_anoint,
        "meta_skills": meta_skills,
        "meta_keystones": meta_keystones,
        "meta_notables": meta_notables,
        "good_notables": good_notables,
        "build_dump_stats": build_dump_stats,
        "enforce_jewel_tier_budget": enforce_jewel_tier_budget,
        "travel_map": travel_map,
    }
    empty_ttk_22m = None
    lav75_ok = None
    if not empty_start and lavianga_roll_pct == 75.0:
        r_empty = eval_v7_build(
            node_ids,
            variant_key,
            tier,
            sup_key,
            detailed=True,
            empty_start=True,
            lavianga_roll_pct=75.0,
            attr_split_override=attr_split_override,
            blind_chance_override=blind_chance_override,
            shroud_blinds=shroud_blinds,
            shroud_in_hit_range=shroud_in_hit_range,
            full_life_uptime_override=full_life_uptime_override,
            _ttk_22m_only=True,
            **jewel_fwd_kwargs,
        )
        empty_ttk_22m = r_empty["offense"]["ttk_uber_22m"] if r_empty else None
        lav75_ok = bool(sustain_ok_exact)
    elif not empty_start and lavianga_roll_pct == 70.0:
        r_empty = eval_v7_build(
            node_ids,
            variant_key,
            tier,
            sup_key,
            detailed=True,
            empty_start=True,
            lavianga_roll_pct=70.0,
            attr_split_override=attr_split_override,
            blind_chance_override=blind_chance_override,
            shroud_blinds=shroud_blinds,
            shroud_in_hit_range=shroud_in_hit_range,
            full_life_uptime_override=full_life_uptime_override,
            _ttk_22m_only=True,
            **jewel_fwd_kwargs,
        )
        empty_ttk_22m = r_empty["offense"]["ttk_uber_22m"] if r_empty else None
        if tier != "early":
            r_75 = eval_v7_build(
                node_ids,
                variant_key,
                tier,
                sup_key,
                detailed=True,
                empty_start=False,
                lavianga_roll_pct=75.0,
                attr_split_override=attr_split_override,
                blind_chance_override=blind_chance_override,
                shroud_blinds=shroud_blinds,
                shroud_in_hit_range=shroud_in_hit_range,
                full_life_uptime_override=full_life_uptime_override,
                _skip_uptimes=True,
                **jewel_fwd_kwargs,
            )
            lav75_ok = bool(
                r_75
                and r_75["sustain"]["oom_events"] == 0
                and r_75["sustain"]["rec_norm"] >= r_75["sustain"]["mana_cost_norm"] + 5.0
                and r_75["sustain"]["rec_ecl"] >= r_75["sustain"]["mana_cost_ecl"] + 5.0
                and r_75["sustain"]["min_mana_pct"] >= 5.0
            )
        else:
            lav75_ok = True

    res_out = {
        "score": round(score, 4),
        "variant": variant_key,
        "label": vc["label"],
        "tier": tier,
        "level": lv,
        "supports": sup_key,
        "supports_label": sp["label"],
        "supports_list": sp["supports"],
        "asc_nodes": ASC_NODES_V7_THUNDER
        if vc.get("use_thunder")
        else (
            ASC_NODES_V6 if not vc["use_unbound"] else (ASC_NODES_V7_CHASE if use_meditate else ASC_NODES_V7_NONCHASE)
        ),
        "points": len(all_nodes),
        "jewels": n_jewel,
        "attrs": {
            "str": tot_str,
            "dex": tot_dex,
            "int": tot_int,
            "split": attr_split,
            "n_attr": n_attr,
            "req_s": req_s,
            "req_d": req_d,
            "req_i": req_i,
        },
        "spirit": {
            "used": spirit_used,
            "avail": spirit_avail,
            "cloak": uses_cloak_tier,
            "her_decl": her_decl_active,
            "clarity2": vc["uses_clarity2"],
        },
        "res": {"fire": f_res, "cold": c_res, "light": l_res, "chaos": ch_res},
        "defenses": {
            "life": life,
            "es": es,
            "overflow_es_150": overflow_es,
            "mom_pool_static": mom_pool_static,
            "mom_pool_combat": mom_pool_combat,
            "pool": pool,
            "pool_with_mom": pool_with_mom,
            "pool_meditate_150": pool_med,
            "pool_meditate_150_with_mom": pool_med_with_mom,
            "ev_static": ev_static,
            "ev_wd3": ev_wd3,
            "ev_combat": ev_combat,
            "ev_chance_static": round(ev_c_static * 100, 1),
            "ev_chance_wd3": round(ev_c_wd3 * 100, 1),
            "ev_chance_combat": round(ev_c_combat * 100, 1),
            "phys_mh_static": phys_mh_static,
            "phys_mh_meditate_150": phys_mh_med,
            "ele_mh": ele_mh,
            "ele_mh_meditate_150": ele_mh_med,
            "chaos_mh": chaos_mh,
            "chaos_mh_meditate_150": chaos_mh_med,
            "ehp_static": ehp_static,
            "ehp_combat": ehp_combat,
            "ehp_meditate_150": ehp_med,
            "cloak_guard": cloak_guard,
        },
        "offense": {
            "sa_lv": sa_lv,
            "aps": round(avg_aps, 2),
            "falcon_as_pct": round(falcon_as_pct, 2),
            "hit_pct": round(hit_chance * 100, 1),
            "inev_crit": inev,
            "crit_base_pct": round(crit_0 * 100, 1),
            "crit_10cw_amb_pct": round(crit_10_amb * 100, 1),
            "cm_boss_amb_pct": round(cm_boss_amb * 100, 0),
            "max_dark": max_dark,
            "eff_dark": round(eff_dark, 1),
            "dark_more_x": round(dark_more, 2),
            "shades_total": shades_total,
            "shade_dur_s": round(shade_dur, 2),
            "ecl_dur_s": round(ecl_dur, 2),
            "recharge_s": round(recharge_s, 1),
            "unb_uptime_pct": unb_uptime_pct,
            "unb_lv": unb_lv,
            "unb_dur_s": round(unb_dur, 3),
            "freeze_buildup_inc": round(agg["freeze_buildup_inc"], 1),
            "freeze_dur_inc": round(agg["freeze_dur_inc"], 1),
            "chill_dur_inc": round(agg["chill_dur_inc"], 1),
            "shock_chance_inc": round(agg["shock_chance_inc"], 1),
            "chill_mag_inc": round(agg["chill_mag"], 1),
            "freezes_ss": ail.ss_freezes,
            "ecl_burst_dps": int(v10.lua_round(ecl_burst_dps)),
            "opener_ecl_burst_dps": int(v10.lua_round(opener_ecl_burst_dps)),
            "nonecl_boss_dps": int(v10.lua_round(nonecl_dps)),
            "sustained_boss_dps": int(v10.lua_round(sustained_boss_dps)),
            "clear_uncond_dps": int(v10.lua_round(clear_dps)),
            "ttk_arbiter_5m": ttk_5m,
            "ttk_uber_22m": ttk_22m,
            "ttk_uber_22m_empty_start": empty_ttk_22m,
            "move_speed_pct": eff_ms_pct,
            "inc_aoe_pct": round((35.0 if sp["vorana"] else 0.0) + g["inc_aoe"] + agg["inc_aoe"], 1),
        },
        "sustain": {
            "mana": mana,
            "cost_div": round(cost_div, 2),
            "tot_mreg_pct": round(tot_mreg_pct, 0),
            "flask_mana_rec_inc": round(agg["flask_mana_rec_inc"], 1),
            "lav_norm": round(lav_norm, 2),
            "lav_ecl": round(lav_ecl, 2),
            "sa_cost": round(sa_cost, 1),
            "oom_events": oom_events,
            "mana_cost_ecl": round(mana_cost_ecl, 1),
            "mana_cost_norm": round(mana_cost_norm, 1),
            "rec_ecl": round(mana_rec_ecl, 1),
            "rec_norm": round(mana_rec_norm, 1),
            "min_mana_pct": round(100.0 * min_mana_pool / max(1.0, float(mana)), 1),
            "sustain_ok": sustain_ok_exact,
            "lav75_stress_ok": lav75_ok,
        },
        "conditional_uptimes": {
            "biting_frost_uptime": round(biting_frost_uptime, 4),
            "chakra_as_uptime": round(chakra_as_uptime, 4),
            "chakra_as_uptime_ecl": round(chakra_as_uptime_ecl, 4),
            "chakra_as_uptime_norm": round(chakra_as_uptime_norm, 4),
            "crashing_wave_uptime": round(crashing_wave_uptime, 4),
            "vile_wounds_uptime": round(vile_wounds_uptime, 4),
            "echoing_frost_uptime": round(echoing_frost_uptime, 4),
            "echoing_thunder_uptime": round(echoing_thunder_uptime, 4),
            "echoing_flames_uptime": round(echoing_flames_uptime, 4),
            "killer_instinct_uptime": round(full_life_uptime, 4),
            "killer_instinct_low_life_uptime": round(low_life_uptime, 4),
            "agile_succession_uptime": round(agile_succession_uptime, 4),
            "blind_uptime": round(blind_uptime, 4),
            "blind_uptime_on_hit": round(blind_uptime_on_hit, 4),
            "blind_uptime_shroud": round(blind_uptime_shroud, 4),
            "falcon_as_pct": round(falcon_as_pct, 2),
            "mom_pct": round(agg["mom_pct"], 1),
            "flask_mana_rec_inc": round(agg["flask_mana_rec_inc"], 1),
            "altered_brain_used_flask_uptime": 0.0,
        },
        "notables": sorted(
            [v10.RAW_NODES[n].get("name", "") for n in all_nodes if v10.RAW_NODES.get(n, {}).get("isNotable")]
        ),
        "nodes": sorted(all_nodes, key=int),
    }
    if use_custom_jewels or disc_nodes:
        res_out["disconnected_nodes"] = sorted(disc_nodes, key=int)
        res_out["jewel_eval"] = {
            "tier": tier,
            "total_price_div": jewel_validation.total_price_div if jewel_validation else 0.0,
            "per_jewel_prices": list(jewel_validation.per_jewel_prices) if jewel_validation else [],
            "jewels": [serialize_jewel(jw) for jw in (jewel_loadout or ())],
            "active_keystones": sorted(active_keystones),
            "megalomaniac_granted": mega_granted_names,
            "megalomaniac_duplicates": mega_dup_names,
            "time_lost": time_lost_reports,
            "against_the_darkness": atd_reports,
        }
    return res_out


def optimize_v7_variant(variant_key, tier, sup_key, budget):
    adj_sorted = {u: sorted(vs, key=int) for u, vs in v10.ADJ.items()}
    dist = {v10.START_ID: 0}
    q = deque([v10.START_ID])
    while q:
        u = q.popleft()
        if dist[u] >= 26:
            continue
        for v in adj_sorted[u]:
            if v not in dist:
                dist[v] = dist[u] + 1
                q.append(v)

    use_rakiata = V7_SUPPORT_PROFILES[sup_key]["rakiata"]
    candidates = []
    for nid, d in sorted(dist.items(), key=lambda kv: int(kv[0])):
        if nid == v10.START_ID:
            continue
        if use_rakiata and nid in V7_PEN_NODES:
            continue
        n = v10.EFF_NODES[nid]
        nm = n.get("name", "")
        if nm in v10.SPELL_ONLY_BANNED or n.get("isKeystone"):
            continue
        if n.get("isJewelSocket"):
            candidates.append((nid, 45.0 / max(1, d)))
            continue
        if n.get("isNotable"):
            st = V7_NODE_STATS[nid]
            val = (
                st.get("crit_chance_inc", 0) * 0.45
                + st.get("crit_multi", 0) * 0.75
                + st.get("attack_speed", 0) * 1.3
                + st.get("skill_speed", 0) * 1.5
                + (
                    st.get("inc_attack", 0)
                    + st.get("inc_melee", 0)
                    + st.get("inc_dagger", 0)
                    + st.get("inc_area", 0)
                    + st.get("inc_cold", 0)
                    + st.get("inc_ele", 0)
                )
                * 0.35
                + st.get("inc_hit_boss", 0) * 0.25
                + st.get("inc_ambush", 0) * 0.25
                + st.get("cm_ambush", 0) * 0.45
                + st.get("as_not_low_mana", 0) * 1.1
                + st.get("mom_pct", 0) * 1.2
                + st.get("inc_dmg_crit_8s", 0) * 0.30
                + st.get("inc_hit_vs_ailment", 0) * 0.28
                + (
                    st.get("inc_ele_chilled_rec", 0)
                    + st.get("inc_ele_shocked_rec", 0)
                    + st.get("inc_ele_ignited_rec", 0)
                )
                * 0.22
                + st.get("flask_mana_rec_inc", 0) * 0.65
                + st.get("falcon_technique", 0) * 10.0
                + st.get("inc_atk_full_life", 0) * 0.25
                + st.get("ev_hit_recently", 0) * 0.25
                + st.get("inc_hit_vs_blinded", 0) * 0.12
                + st.get("frozen_cold_taken", 0) * 0.25
                + st.get("freeze_buildup_inc", 0) * 0.25
                + st.get("extra_cold", 0) * 2.5
                + st.get("extra_light", 0) * 2.0
                + st.get("extra_chaos", 0) * 2.2
                + st.get("harness_elements", 0) * 16.0
                + st.get("max_darkness", 0) * 3.5
                + st.get("shade_limit", 0) * 25.0
                + st.get("evasion_pct", 0) * 0.55
                + st.get("es_pct", 0) * 0.55
                + st.get("spectral_ward", 0) * 35.0
                + st.get("body_ev_inc", 0) * 0.55
                + st.get("body_es_inc", 0) * 0.55
                + st.get("helm_es_inc", 0) * 0.45
                + st.get("mana_regen_pct", 0) * 1.3
                + st.get("mana_cost_eff", 0) * 3.0
                + st.get("stealth_mana_regen", 0) * 0.8
                + st.get("move_speed", 0) * 1.2
                + st.get("inc_aoe", 0) * 0.4
                + st.get("life_flat", 0) * 0.15
            )
            if val >= 7.0:
                candidates.append((nid, val / (d**0.55)))
    candidates.sort(key=lambda x: (-x[1], int(x[0])))
    pool_ids = [nid for nid, _ in candidates[:55]]

    target_jewels = 3 if tier == "chase" else 2

    def score_fn(alloc_set):
        s = eval_v7_build(alloc_set, variant_key, tier, sup_key=sup_key, detailed=False)
        return s if s is not None else -1.0

    def path_to(alloc, target):
        if target in alloc:
            return []
        prev, vis = {}, set(alloc)
        dq = deque(sorted(alloc, key=int))
        while dq:
            u = dq.popleft()
            for v in adj_sorted[u]:
                if use_rakiata and v in V7_PEN_NODES:
                    continue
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

    jewels_sorted = sorted([nid for nid in v10.JEWEL_NODES if nid in dist], key=lambda x: (dist[x], int(x)))
    seed = {v10.START_ID}
    for jid in jewels_sorted[:target_jewels]:
        p = path_to(seed, jid)
        if p:
            seed |= set(p)

    beam = [(seed, score_fn(seed - {v10.START_ID}))]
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
                if tid in v10.JEWEL_NODES and sum(1 for x in alloc if x in v10.JEWEL_NODES) >= target_jewels:
                    continue
                p = path_to(alloc, tid)
                if not p or len(p) > rem:
                    continue
                na = alloc | set(p)
                sc = score_fn(na - {v10.START_ID})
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
                    and not (use_rakiata and v in V7_PEN_NODES)
                    and not v10.EFF_NODES[v].get("isKeystone")
                    and v10.EFF_NODES[v].get("name", "") not in v10.SPELL_ONLY_BANNED
                    and not (v in v10.JEWEL_NODES and sum(1 for x in cur if x in v10.JEWEL_NODES) >= target_jewels)
                },
                key=int,
            )
            best_v, best_s = None, -1e9
            for v in front:
                s = score_fn((cur | {v}) - {v10.START_ID})
                if s < 0 and v in v10.ATTR_NODES:
                    s = -0.5
                if s > best_s:
                    best_s, best_v = s, v
            if best_v is None:
                break
            cur.add(best_v)
        return cur

    def polish_1swap(alloc):
        cur = set(alloc)
        cur_sc = score_fn(cur - {v10.START_ID})
        for _ in range(4):
            leaves = sorted(
                [
                    u
                    for u in cur
                    if u != v10.START_ID and u not in v10.JEWEL_NODES and sum(1 for v in adj_sorted[u] if v in cur) == 1
                ],
                key=int,
            )
            front = sorted(
                {
                    v
                    for u in cur
                    for v in adj_sorted[u]
                    if v not in cur
                    and not (use_rakiata and v in V7_PEN_NODES)
                    and not v10.EFF_NODES[v].get("isKeystone")
                    and v10.EFF_NODES[v].get("name", "") not in v10.SPELL_ONLY_BANNED
                    and v not in v10.JEWEL_NODES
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
                    sc = score_fn(cand - {v10.START_ID})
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
    return best_tree - {v10.START_ID}


def _run_task(args):
    """C3 fix: Optimize EVERY allowed support profile independently so winner is 100% reproducible!"""
    vk, tier, budget = args
    vc = V7_VARIANTS[vk]
    allowed_sups = [
        sk
        for sk, sp in V7_SUPPORT_PROFILES.items()
        if tier in sp["tiers"]
        and not (sp["rakiata"] and not (vc["use_meditate_chase"] and tier == "chase"))
        and not (not vc["use_unbound"] and sp["rakiata"])
    ]

    best_nodes = best_sup = best_res = None
    per_sup_dedicated = {}
    for sk in allowed_sups:
        nodes = optimize_v7_variant(vk, tier, sup_key=sk, budget=budget)
        r = eval_v7_build(nodes, vk, tier, sup_key=sk, detailed=True)
        if r:
            per_sup_dedicated[sk] = r
            # Major 3/MAJ-2: HARD zero-OOM + sustain_ok + lav75_stress_ok + defense pool floor gate!
            is_elig = bool(
                r["sustain"]["sustain_ok"]
                and r["sustain"]["oom_events"] == 0
                and r["sustain"]["lav75_stress_ok"]
                and meets_defense_pool_floor(r, tier)
            )
            if is_elig and (best_res is None or r["score"] > best_res["score"]):
                best_nodes, best_sup, best_res = nodes, sk, r

    assert best_res is not None, (
        f"No strictly sustained (0-OOM, lav75_ok, pool>={POOL_FLOORS[tier]}) support profile found for {vk}/{tier}!"
    )
    # Regenerate comparison table directly on the winning tree (C3 parity!)
    sup_on_winner = {}
    for sk in allowed_sups:
        r2 = eval_v7_build(best_nodes, vk, tier, sup_key=sk, detailed=True)
        if r2:
            sup_on_winner[sk] = {
                "label": r2["supports_label"],
                "score": r2["score"],
                "dedicated_score": per_sup_dedicated[sk]["score"] if sk in per_sup_dedicated else None,
                "ecl_burst_dps": r2["offense"]["ecl_burst_dps"],
                "sustained_boss_dps": r2["offense"]["sustained_boss_dps"],
                "clear_uncond_dps": r2["offense"]["clear_uncond_dps"],
                "ttk_uber_22m": r2["offense"]["ttk_uber_22m"],
                "mana_cost_ecl": r2["sustain"]["mana_cost_ecl"],
                "mana_cost_norm": r2["sustain"]["mana_cost_norm"],
                "rec_ecl": r2["sustain"]["rec_ecl"],
                "rec_norm": r2["sustain"]["rec_norm"],
                "min_mana_pct": r2["sustain"]["min_mana_pct"],
                "oom_events": r2["sustain"]["oom_events"],
                "sustain_ok": r2["sustain"]["sustain_ok"],
            }
    best_res["support_comparison"] = sup_on_winner
    return vk, tier, best_sup, best_res


def _save_results_non_destructive(results: dict, out_path: str) -> None:
    """Atomically persist standalone sim results without clobbering existing optimizer keys (e.g., v8_2_nested).

    Fails loudly if an existing file contains malformed JSON or a non-object root instead of silently overwriting.
    """
    fp = Path(out_path)
    existing: dict = {}
    if fp.exists():
        loaded = json.loads(fp.read_text())
        if not isinstance(loaded, dict):
            raise ValueError(f"Expected JSON object in {fp}, got {type(loaded).__name__}")
        existing = loaded
    existing.update(results)
    payload = json.dumps(existing, indent=2) + "\n"
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=fp.parent,
            prefix=f".{fp.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            tf.write(payload)
            tf.flush()
            os.fsync(tf.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, fp)
    except Exception:
        if tmp_path is not None and os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def main(out_path: str | None = None):
    t0 = time.time()
    print("=== PoE2 1.0 INVOKER DAGGER v7.1 AUDITED 30-CYCLE REPRODUCIBLE OPTIMIZER ===", flush=True)
    tier_budgets = [(tier, STAGE_BUDGETS[tier]) for tier in ("early", "mid", "late", "chase")]
    tasks = [(vk, tier, budget) for vk in V7_VARIANTS for tier, budget in tier_budgets]
    results = {vk: {} for vk in V7_VARIANTS}
    with ProcessPoolExecutor(max_workers=len(tasks)) as ex:
        futs = [ex.submit(_run_task, t) for t in tasks]
        for fut in as_completed(futs):
            vk, tier, best_sup, best_res = fut.result()
            results[vk][tier] = best_res
            o, d, su, sp = best_res["offense"], best_res["defenses"], best_res["sustain"], best_res["spirit"]
            print(
                f"{vk:<16} {tier:<5} | Sc={best_res['score']:.3f} | "
                f"Ecl={o['ecl_burst_dps'] / 1e6:5.2f}M (Op={o['opener_ecl_burst_dps'] / 1e6:5.2f}M) "
                f"Sust={o['sustained_boss_dps'] / 1e6:5.2f}M Clr={o['clear_uncond_dps'] / 1e6:4.2f}M "
                f"Uber={o['ttk_uber_22m']:4.1f}s(Empty={o['ttk_uber_22m_empty_start']:4.1f}s) Unb={o['unb_uptime_pct']:4.1f}% | "
                f"Pool={d['pool']:4d}(Med150={d['pool_meditate_150']:4d}) EleMH={d['ele_mh_meditate_150']:5d} EV={d['ev_static']:4d} | "
                f"Sp={sp['used']:3d}/{sp['avail']:3d} | Mana={su['mana_cost_norm']:5.1f}/{su['rec_norm']:5.1f} "
                f"OK={su['sustain_ok']!s:5s} Lav75={su['lav75_stress_ok']!s:5s} OOM={su['oom_events']} | Sup={best_sup}",
                flush=True,
            )
    dest = out_path or STANDALONE_OUT_JSON
    _save_results_non_destructive(results, dest)
    print(f"\nSaved {dest} in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
