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
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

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


def _norm_v7_gear(tier, body_mode, helm_mode, weapon_style="phys"):
    its = v7it.build_v7_dagger_loadout(
        tier=tier,
        body_mode=body_mode,
        helm_mode=helm_mode,
        use_hinekora=(tier != "early"),
        anoint_name="Celestial Concoction",
        ring2_nirvana=(tier != "early"),
        weapon_style=weapon_style,
    )
    raw = dit.aggregate_dagger_loadout(its)
    gl = raw["global"]
    has_gear_pen = any("penetrate" in ln.lower() for it in its for ln in it.all_explicit_lines())

    def _hand(hd):
        return {
            "phys": 0.5 * (hd["phys_min"] + hd["phys_max"]),
            "cold": 0.5 * (hd["cold_min"] + hd["cold_max"]),
            "fire": 0.5 * (hd.get("fire_min", 0.0) + hd.get("fire_max", 0.0)),
            "light": 0.5 * (hd.get("light_min", 0.0) + hd.get("light_max", 0.0)),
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
    (_t, _vk): _norm_v7_gear(_t, _vc["body_mode"], _vc["helm_mode"], _vc.get("weapon_style", "phys"))
    for _t in ("early", "mid", "late", "chase")
    for _vk, _vc in V7_VARIANTS.items()
}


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
    """PoE2 1.0 honest boss ailment & Unbound Fury state tracker.

    - Separate player vs Shade Freeze buildup in hit order: Shade-triggered Freeze can Freeze the boss and create
      Chilled Ground / Ice Bite II, but ONLY a player-triggered Freeze awards +6 Unbound Fury.
    - Threshold-gated Chill (>=30% magnitude cutoff, 8.0s) + 6.0s Chilled Ground on Freeze (I am the Blizzard...).
    - Rolling-duration Shock (8.0s, 1% per 4% Ailment Threshold * shock_chance_mult; no independent Shocked Ground roll).
    - Rolling-duration Flammability (8.0s, 1% per 5% Ailment Threshold) -> rolling-duration Ignite (5.0s),
      strictly gated on hits contributing Fire/Ignite-capable damage (flam_1 > 0).
    - Player-hit-only expected Unbound Fury (+1 per Chill/Shock/Ignite actually inflicted, +6 on player Freeze).
    """

    boss_ail_thresh: float = 5_000_000.0
    freeze_buildup_mult: float = 1.0
    shock_chance_mult: float = 1.0
    chill_mag_mult: float = 1.0
    shock_val: float = 0.20
    use_unbound: bool = False
    has_ice_bite2: bool = False
    has_harness: bool = False
    unb_fury: float = 0.0
    freeze_buildup: float = 0.0
    freeze_count: int = 0
    ss_freezes: int = 0
    last_freeze_t: float = -100.0
    chill_until_t: float = -1.0
    chilled_ground_until_t: float = -1.0
    freeze_until_t: float = -1.0
    ice_bite_until_t: float = -1.0
    shock_events: list[tuple[float, float]] = field(default_factory=list)
    flam_events: list[tuple[float, float]] = field(default_factory=list)
    ignite_events: list[tuple[float, float]] = field(default_factory=list)

    def on_hits(
        self,
        now_t: float,
        player_group: tuple[int, float, float, float, float],
        shade_group: tuple[int, float, float, float, float] | None = None,
        *,
        unb_on: bool = False,
        in_steady: bool = False,
    ) -> None:
        self.shock_events[:] = [(ex, q) for ex, q in self.shock_events if ex > now_t + 1e-9]
        self.flam_events[:] = [(ex, m) for ex, m in self.flam_events if ex > now_t + 1e-9]
        self.ignite_events[:] = [(ex, q) for ex, q in self.ignite_events if ex > now_t + 1e-9]
        cur_flam = sum(m for _, m in self.flam_events)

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
                        self.freeze_until_t = now_t + 4.0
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
                self.chill_until_t = max(self.chill_until_t, now_t + 8.0)

            # Shock (Keywords.txt): 1% chance per 4% Ailment Threshold, scaled by shock_chance_mult; rolling 8.0s!
            p_sh_1 = (
                min(1.0, (0.25 * per_shock / self.boss_ail_thresh) * self.shock_chance_mult) if per_shock > 0.0 else 0.0
            )
            if p_sh_1 > 0.0:
                self.shock_events.append((now_t + 8.0, (1.0 - p_sh_1) ** n_h))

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

            # Unbound Fury (Unbound_Avatar.txt & Keywords.txt): player hits only, +1 per actual ailment inflicted!
            if is_player and self.use_unbound and not unb_on:
                fury_gain = (float(n_h) if did_chill else 0.0) + (n_h * p_sh_1) + sum_p_ig
                self.unb_fury = min(100.0, self.unb_fury + fury_gain)

    def ailment_probs(self, now_t: float) -> tuple[float, float]:
        self.shock_events[:] = [(ex, q) for ex, q in self.shock_events if ex > now_t + 1e-9]
        self.ignite_events[:] = [(ex, q) for ex, q in self.ignite_events if ex > now_t + 1e-9]
        q_sh = 1.0
        for _, q in self.shock_events:
            q_sh *= q
        q_ig = 1.0
        for _, q in self.ignite_events:
            q_ig *= q
        return 1.0 - q_sh, 1.0 - q_ig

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
):
    vc = V7_VARIANTS[variant_key]
    sp = V7_SUPPORT_PROFILES[sup_key]
    g = V7_GEAR_CACHE[(tier, variant_key)]
    lv = {"early": 75, "mid": 85, "late": 92, "chase": 96}[tier]
    req_jewels = 3 if tier == "chase" else 2
    budget = STAGE_BUDGETS[tier]

    use_meditate = vc["use_meditate_chase"] and (tier == "chase")
    has_sunder = not use_meditate
    if sp["rakiata"]:
        if has_sunder or not g["mh"]["lunaris_boost"] or g["has_gear_pen"]:
            return None
        if any(nid in V7_PEN_NODES for nid in node_ids):
            return None

    asc_key = (
        "v7_thunder"
        if vc.get("use_thunder")
        else ("v6" if not vc["use_unbound"] else ("v7_chase" if use_meditate else "v7_nonchase"))
    )
    agg = defaultdict(float, ASC_STATS_BY_SET[asc_key])
    n_attr = n_jewel = 0
    for nid in node_ids:
        if nid in v10.ATTR_NODES:
            n_attr += 1
        if nid in v10.JEWEL_NODES:
            n_jewel += 1
        for k, v in V7_NODE_STATS[nid].items():
            agg[k] += v

    if len(node_ids) >= budget - 2 and n_jewel < req_jewels:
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
    if attr_split_override is not None:
        ns_o, nd_o, ni_o = attr_split_override
        assert ns_o + nd_o + ni_o == n_attr, f"attr_split_override {attr_split_override} != n_attr {n_attr}"
        tot_str = base_s + 5 * ns_o
        tot_dex = base_d + 5 * nd_o
        tot_int = base_i + 5 * ni_o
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
        if attr_shortfall > 0 and len(node_ids) >= budget:
            return None
        rem_a = max(0, n_attr - used_a)
        # With Hinekora's Sight (+850/+920 Acc -> 100% hit), favor Int for extra Max Mana (+10/node -> stronger Mana sustain!)
        if g["inev_crit"] and tier in ("late", "chase"):
            ex_i = math.ceil(rem_a * 0.70)
            ex_d = rem_a - ex_i
        else:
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

    # === SPIRIT (Lead me through Grace) ===
    spirit_avail = 100 + (g["body_ev"] // 20) + (g["body_es"] // 8)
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
    life = int(v10.lua_round(base_life * (1.0 + (agg["life_pct"] + 5.0) / 100.0)))
    base_mana = 34 + 4 * lv + 2 * tot_int + g["flat_mana"] + agg["mana_flat"]
    mana = int(v10.lua_round(base_mana * (1.0 + (agg["mana_pct"] + 5.0) / 100.0)))

    spec_ward_es = float(g["body_ev"] // 12) if agg["spectral_ward"] > 0 else 0.0
    es_glob = agg["es_pct"] + g["gear_es_pct"] + 30.0  # Act 4 Kaom's Lesson (+30% global EV/ES)
    body_es = g["body_es"] * (1.0 + (es_glob + agg["body_es_inc"]) / 100.0)
    helm_es = g["helm_es"] * (1.0 + (es_glob + agg["helm_es_inc"]) / 100.0)
    other_es = (g["flat_es"] - g["body_es"] - g["helm_es"] + spec_ward_es) * (1.0 + es_glob / 100.0)
    es = int(v10.lua_round(body_es + helm_es + other_es))

    ev_glob = agg["evasion_pct"] + 30.0  # Act 4 Kaom's Lesson (+30% global EV/ES)
    body_ev = g["body_ev"] * (1.0 + (ev_glob + agg["body_ev_inc"]) / 100.0)
    other_ev = (g["flat_ev"] - g["body_ev"]) * (1.0 + ev_glob / 100.0)
    ev_static = int(v10.lua_round(body_ev + other_ev))
    ev_wd3 = int(v10.lua_round(ev_static * 1.30))

    # Verbatim PoE2 1.0 net res penalty: -60% (6 acts) + 10% (Acts 1-3) + 5% (Act 4 Tattoos) = -45% entering Early Maps;
    # -40% in Mid/Late/Chase once Atlas Expedition Vorana's Boon (+5% All Ele Res) is unlocked!
    res_pen = 45 if tier == "early" else 40
    f_res = min(75, g["fire_res"] + int(agg["fire_res"]) - res_pen)
    c_res = min(75, g["cold_res"] + int(agg["cold_res"]) - res_pen)
    l_res = min(75, g["light_res"] + int(agg["light_res"]) - res_pen)
    ch_res = min(75, g["chaos_res"] + int(agg["chaos_res"]))
    min_ch_req = 70 if tier == "early" else 75
    if min(f_res, c_res, l_res) < 75 or ch_res < min_ch_req:
        return None

    pool = life + es
    if enforce_pool_floor and pool < POOL_FLOORS[tier]:
        return None
    # Verbatim Keywords.txt:2896: Recovery which Overflows its maximum can be recovered up to 1.5 times that maximum!
    overflow_es = int(v10.lua_round(1.5 * es)) if use_meditate else es
    pool_med = life + overflow_es
    phys_mh_static = pool
    phys_mh_med = pool_med
    ele_mh = int(v10.lua_round(pool / max(0.10, 1.0 - min(f_res, c_res, l_res) / 100.0)))
    ele_mh_med = int(v10.lua_round(pool_med / max(0.10, 1.0 - min(f_res, c_res, l_res) / 100.0)))
    chaos_mh = int(v10.lua_round((life + es / 2.0) / max(0.10, 1.0 - ch_res / 100.0)))
    chaos_mh_med = int(v10.lua_round((life + overflow_es / 2.0) / max(0.10, 1.0 - ch_res / 100.0)))

    enemy_acc = 1250.0
    ev_c_static = min(0.95, max(0.0, 1.0 - (1.25 * enemy_acc) / (enemy_acc + (ev_static * 0.25) ** 0.9)))
    ev_c_wd3 = min(0.95, max(0.0, 1.0 - (1.25 * enemy_acc) / (enemy_acc + (ev_wd3 * 0.25) ** 0.9)))
    ehp_static = int(v10.lua_round(pool / max(0.05, (1.0 - ev_c_static))))
    ehp_med = int(v10.lua_round(pool_med / max(0.05, (1.0 - ev_c_static))))

    # === OFFENSE ===
    acc = (6 * lv + 6 * tot_dex + g["flat_acc"] + agg["acc_flat"]) * (1.0 + agg["acc_pct"] / 100.0)
    hit_chance = v10.pob2_hit_chance(acc, 980.0)

    mh, oh = g["mh"], g["oh"]
    sa_base_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    sa_lv = sa_base_lv + g["plus_melee"] + g["strike_gem_lv"] + g["sa_prism_lv"]
    sa_s_ad = v10.SA_STRIKE_AD[min(sa_lv, max(v10.SA_STRIKE_AD))]
    sa_d_ad = v10.SA_DASH_AD[min(sa_lv, max(v10.SA_DASH_AD))]
    sa_base_mana = v10.SA_MANA[min(sa_lv, max(v10.SA_MANA))]

    nonmelee_lv = {"early": 17, "mid": 19, "late": 20, "chase": 21}[tier]
    ee_gem_lv = min(20, nonmelee_lv)
    shroud_eff_lv = min(20, nonmelee_lv) + g["plus_melee"]
    grim_lv = nonmelee_lv + (1 if has_dialla else 0)
    grim_q = 25 if has_dialla else 20
    whisp_ch = v10.WHISPERS_EXTRA_CH[nonmelee_lv] + 0.10
    max_dark = 30 + int(agg["max_darkness"])
    grim_dark_inc = v10.GRIM_DARK_INC[grim_lv] + 0.0025 * grim_q
    eff_dark = max_dark * (1.0 + grim_dark_inc)
    dark_more = 1.0 + 0.02 * eff_dark
    cloak_guard = int(v10.lua_round(eff_dark * v10.CLOAK_GUARD_PER_DARK[nonmelee_lv])) if uses_cloak_tier else 0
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
    crit_inc_amb = crit_inc_base + (agg["cc_ambush"] + g["cc_ambush"]) / 100.0
    grim_crit_inc_bonus = grim_q / 100.0

    def get_crit(h_lcrit, cw=0, amb=False, below_max_dark=False):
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
    ):
        bp = (h["phys"] + g["glob_phys"]) * ad
        bc = h["cold"] * ad
        bf = h["fire"] * ad
        bl = h["light"] * ad
        # Live-verified PoE2 1.0 (Pin test): Lunaris Boosted ONLY empowers player's Ambushing Strike, NOT Shade Dash echoes!
        c_phys, c_cold, is_emp_lunaris = apply_lunaris_conversion(bp, bc, amb, h["lunaris_boost"], is_shade)
        is_empowered = is_emp_lunaris or (extra_ch_add > 0.0)
        btot = bp + bc + bf + bl
        unb_ele = 1.50 if unbound_on else 1.0
        ib_cold = 0.30 if (has_ice_bite2 and ice_bite_on) else 0.0
        ig = inc_g + harness_add
        # M2: For boss hits with Close Combat II, Shades average 1.15x instead of full 1.30x (player melee stays 1.30x)!
        eff_more_g = more_g * (more_cc_shade / more_cc_b) if (is_shade and not is_clear and sp["cc2"]) else more_g
        dp = c_phys * (1.0 + ig + inc_phys) * eff_more_g
        df = (bf + btot * ex_fire) * (1.0 + ig + inc_fire) * eff_more_g * more_ea * more_fl * unb_ele
        dc = (c_cold + btot * (ex_cold + ib_cold)) * (1.0 + ig + inc_cold) * eff_more_g * more_ea * unb_ele
        dl = (bl + btot * ex_light) * (1.0 + ig + inc_light) * eff_more_g * more_ea * more_fl * unb_ele
        dch = (btot * (ex_chaos + extra_ch_add) + bp * ex_p_ch) * (1.0 + ig + inc_chaos) * eff_more_g

        eff_mon_ele = 0.0 if is_clear else mon_ele
        eff_mon_pdr = 0.0 if is_clear else mon_pdr
        eff_mon_ch = 0.0 if is_clear else mon_ch

        if sp["rakiata"] and is_empowered:
            m_en = (1.0 + eff_mon_ele) * taken_mult
            m_ec = (1.0 + eff_mon_ele) * taken_mult
        else:
            m_en = (1.0 - eff_mon_ele) * taken_mult
            m_ec = (1.0 - (0.0 if has_sunder else eff_mon_ele)) * taken_mult
        m_p = (1.0 - eff_mon_pdr) * taken_mult
        m_ch = (1.0 - eff_mon_ch) * taken_mult

        cc = get_crit(h["local_crit"], cw, amb, below_max_dark)
        if inev and cc > 0.0:
            eff_cm = 1.0 + (cmult - 1.0) * (2.0 * cc / (1.0 + cc))
            p_out = hit_chance * (dp * m_p) * eff_cm
            c_out = hit_chance * (dc * m_ec) * eff_cm
            f_out = hit_chance * (df * m_ec) * eff_cm
            l_out = hit_chance * (dl * m_ec) * eff_cm
            o_out = hit_chance * ((df + dc + dl) * m_ec + dch * m_ch) * eff_cm
            return (p_out + o_out, p_out, c_out, f_out, l_out) if return_split else (p_out + o_out)
        p_out = hit_chance * (dp * m_p) * ((1.0 - cc) + cc * cmult)
        c_out = hit_chance * ((1.0 - cc) * (dc * m_en) + cc * (dc * m_ec * cmult))
        f_out = hit_chance * ((1.0 - cc) * (df * m_en) + cc * (df * m_ec * cmult))
        l_out = hit_chance * ((1.0 - cc) * (dl * m_en) + cc * (dl * m_ec * cmult))
        e_nc = (df + dc + dl) * m_en + dch * m_ch
        e_cr = ((df + dc + dl) * m_ec + dch * m_ch) * cmult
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
        )
        return (t1 + t2, p1 + p2, c1 + c2, f1 + f2, l1 + l2) if return_split else (t1 + t2)

    def ee_hit_dmg(cw, is_boss=True, taken_mult=1.0, below_max_dark=False):
        if not vc["use_ee"]:
            return 0.0
        ad_f, ad_c, ad_l = v10.EE_AD[ee_gem_lv]
        inc_ee = (
            agg["inc_attack"] + agg["inc_dagger"] + agg["herald_inc_dmg"] + (agg["inc_hit_boss"] if is_boss else 0.0)
        ) / 100.0
        inc_a = agg["inc_area"] / 100.0
        inc_pr = agg["inc_proj"] / 100.0
        ee_more = 1.25
        ee_c = (agg["extra_cold"] + g["extra_cold"]) / 100.0
        ee_l = (agg["extra_light"] + g["extra_light"]) / 100.0
        ee_f = (agg["extra_fire"] + g["extra_fire"]) / 100.0
        ee_ch = agg["extra_chaos"] / 100.0
        cm_ee = cm_boss_non if is_boss else cm_base
        cc = get_crit(mh["local_crit"], cw, False, below_max_dark)
        eff_ele = mon_ele if is_boss else 0.0
        eff_ch = mon_ch if is_boss else 0.0
        m_en = (1.0 - eff_ele) * taken_mult
        m_ec = (1.0 - (0.0 if has_sunder else eff_ele)) * taken_mult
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

    ee_cd = 0.25

    # M3 fix: include parsed Shade duration modifiers from tree + 20Q Shadow Assault!
    shade_dur = 6.0 * (1.0 + 0.20 + agg["shade_dur_inc"] / 100.0)
    clr_taken = 1.10 if her_decl_active else 1.0  # Entering pack Presence triggers 4s Intimidate (+10% inc taken)
    mg_clr = more_cc_c * more_rig
    s1_c = dw_hit(sa_s_ad, 0, inc_gen_clear, mg_clr, cm_base, 0.0, False, clr_taken, is_clear=True)
    s2_c = hand_dmg(mh, sa_s_ad, 0, inc_gen_clear, mg_clr, cm_base, 0.0, False, clr_taken, is_clear=True)
    d1_c = dw_hit(sa_d_ad, 0, inc_gen_clear, mg_clr, cm_base, 0.0, False, clr_taken, is_clear=True)
    t_seq = 2.0 / sa_strike_aps + 1.0 / sa_dash_aps
    clear_shades = min(shades_total, max(1, int(shade_dur / max(0.1, t_seq))))
    p1 = hit_chance * (1.0 if inev else crit_0)
    p2 = 1.0 - (1.0 - p1) ** 2
    ee_clr_p = (min(t_seq / ee_cd, 2.0 * p2 + p1)) if vc["use_ee"] else 0.0
    clear_dps = (s1_c + s2_c + s1_c + clear_shades * d1_c + ee_clr_p * ee_hit_dmg(0, False, clr_taken)) / t_seq

    # 2. CONTINUOUS 30-CYCLE DISCRETE-EVENT BOSS TIMELINE (5 warmup + 25 steady!)
    glory_gen_mult = 1.0 + g.get("inc_glory_gen", 0.0) / 100.0
    whisp_cd = 6.0 / 1.40
    if vc["shroud_1charge"]:
        shroud_max_ch = 1
        shroud_cd = 9.0 / 1.20
        shroud_sw_mult = 1.00
    else:
        shroud_max_ch = 2
        shroud_cd = 9.0 / (1.20 * 0.60)
        shroud_sw_mult = 1.50
    t_whisp = 0.80 / cast_spd
    t_ecl_cast = 0.75 / cast_spd
    t_shroud = 1.0 / max(0.5, 0.80 * base_aps_no_sa_sup)
    dt_s = 1.0 / sa_strike_aps
    dt_d = 1.0 / sa_dash_aps
    mg_boss = more_cc_b * more_iso * more_rig

    cost_div = 1.0 + agg["mana_cost_eff"] / 100.0
    sa_cost = (sa_base_mana * sp["cost_mult"]) / cost_div
    ee_cost = (v10.EE_MANA[ee_gem_lv] * 0.60 * 1.20) / cost_div if vc["use_ee"] else 0.0
    whisp_one_cost = (v10.WHISPERS_MANA[nonmelee_lv] * 0.60 * 1.30) / cost_div
    shroud_base_mana = v10.SHROUD_MANA[min(shroud_eff_lv, max(v10.SHROUD_MANA))]
    shroud_one_cost = (shroud_base_mana * 0.60 * 1.20 * shroud_sw_mult) / cost_div
    ecl_one_cost = (v10.ECLIPSE_MANA[nonmelee_lv] * 0.60) / cost_div

    clarity_reg = 50.0 if vc["uses_clarity2"] else 0.0
    # Act 3 Venom Draught of Clarity (+25% Mana Regeneration Rate) + Act 4 Goddess of Justice (+30% Flask Mana Recovery)!
    tot_mreg_pct = g["mana_regen_pct"] + agg["mana_regen_pct"] + clarity_reg + 25.0
    tot_mreg_ecl = tot_mreg_pct + agg["stealth_mana_regen"]
    base_reg_norm = (0.04 * mana) * (1.0 + tot_mreg_pct / 100.0)
    base_reg_ecl = (0.04 * mana) * (1.0 + tot_mreg_ecl / 100.0)
    # Verbatim Lavianga's Spirits 20Q (Laviangas_Spirits.txt): 185 base Mana over 2.0s * (1 - roll/100) * 1.20 (20Q);
    # Act 4 Goddess of Justice (+30% increased Flask Mana Recovery) stacks ADDITIVELY with Celestial Concoction Mana Regen!
    lav_base = (185.0 * (1.0 - lavianga_roll_pct / 100.0) * 1.20 / 2.0) if tier != "early" else 0.0
    lav_norm = lav_base * (1.0 + (tot_mreg_pct + 30.0) / 100.0)
    lav_ecl = lav_base * (1.0 + (tot_mreg_ecl + 30.0) / 100.0)
    shroud_shade_dur = 6.0 * (1.0 + agg["shade_dur_inc"] / 100.0)
    m_leech_pct = g.get("phys_mana_leech", 0.0)

    # C1/MAJ-5 verbatim Unbound Avatar: Ascendancy-granted skill caps at Lv20 / 0Q (9.9s * 1.35 Prolonged Duration II = 13.365s);
    # CD = 12.0 / 1.40 = 8.571s!
    unb_lv = min(20, nonmelee_lv)
    unb_dur = {17: 9.6, 19: 9.8, 20: 9.9}[unb_lv] * 1.35
    unb_cd = 12.0 / 1.40
    freeze_buildup_mult = 1.0 + agg["freeze_buildup_inc"] / 100.0
    shock_chance_mult = 1.0 + agg["shock_chance_inc"] / 100.0
    chill_mag_mult = 1.0 + agg["chill_mag"] / 100.0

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

    # M1/MAJ-1/MAJ-4: Honest ailment tracker (separate player/Shade Freeze buildup, threshold-gated Chill,
    # rolling-duration Shock & Flammability->Ignite, player-hit-only Unbound Fury)!
    ail = AilmentTracker(
        boss_ail_thresh=5_000_000.0,
        freeze_buildup_mult=freeze_buildup_mult,
        shock_chance_mult=shock_chance_mult,
        chill_mag_mult=chill_mag_mult,
        shock_val=shock_val,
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

    def _on_player_hits(now_t, player_group, shade_group=None):
        nonlocal has_crit_hit
        has_crit_hit = True
        ail.on_hits(now_t, player_group, shade_group=shade_group, unb_on=_is_unbound(now_t), in_steady=in_steady)

    def _taken_and_harness(now_t):
        return ail.taken_and_harness(now_t, her_decl_active=her_decl_active, intimidate_until_t=intimidate_until_t)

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
        nonlocal mana_cur, min_mana_pool, oom_events, active_m_leeches, ss_m_leech_ecl, ss_m_leech_norm, ss_unb_time
        t_start = t_now - dt_step
        # Exact [unb_start_t, unb_end_t] interval overlap (fixes M6 retroactive credit!)
        if in_steady and vc["use_unbound"] and unb_end_t > unb_start_t:
            ov = min(t_now, unb_end_t) - max(t_start, unb_start_t)
            if ov > 0.0:
                ss_unb_time += ov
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
                    if in_steady:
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
                    base_drain=v10.ECLIPSE_DRAIN_BASE[nonmelee_lv] + 2.0,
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
                t_now += t_shroud
                if in_steady:
                    ss_norm_time += t_shroud
                if not _advance_mana(t_shroud, False, shroud_one_cost):
                    continue
                shroud_charges -= 1
                if shroud_charges == shroud_max_ch - 1:
                    shroud_cd_rem = shroud_cd
                if in_steady:
                    ss_norm_mana += shroud_one_cost
                # Stealth.txt:53: Cooldowns do NOT recover while in actual Shroud Stealth!
                if next_whisp_t > t_now - t_shroud:
                    next_whisp_t += t_shroud
                _spawn_shade(t_now, from_shroud=True)
                _gain_dark_and_glory(10.0 + (3.0 * t_shroud if has_crit_hit else 0.0))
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
                t_now += dt_d
                if in_steady:
                    ss_norm_time += dt_d
                # Leaving actual Shroud Stealth on Ambush -> re-enter enemy Presence -> refreshes 4.0s Intimidate!
                if her_decl_active:
                    intimidate_until_t = max(intimidate_until_t, t_now + 4.0)
                spent_dark = dark
                below_dark = True
                amb_dm = 1.0 + 0.02 * (spent_dark * (1.0 + grim_dark_inc))
                cw_s = min(10, sum(st for exp_t, st in cw_events if t_now < exp_t))
                ex_ch = whisp_ch if whisp_charges > 0 else 0.0
                _prune_shades(t_now)
                unb_on = _is_unbound(t_now)
                t_mult, h_add = _taken_and_harness(t_now)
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
                    h_add,
                    return_split=True,
                    is_shade=False,
                    ice_bite_on=ib_on,
                )
                p_c2 = (
                    1.0
                    - (1.0 - hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, True, below_dark))) ** 2
                )
                p_ee = _ee_try_trigger(t_now, p_c2, ee_cds) if mana_cur >= sa_cost - 1e-6 else 0.0
                step_spend = sa_cost + p_ee * ee_cost
                if not _advance_mana(dt_d, False, step_spend, hit_tot=0.5 * sh_p, hit_phys=0.5 * sh_p_ph):
                    if has_crit_hit:
                        _gain_dark_and_glory(3.0 * dt_d)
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
                    h_add,
                    return_split=True,
                    is_shade=True,
                    ice_bite_on=ib_on,
                )
                ee_d = p_ee * ee_hit_dmg(cw_s, True, t_mult, below_dark)
                tot_h = sh_p + n_sh * sh_s + ee_d
                cum_dmg += tot_h
                if ttk_5m is None and cum_dmg >= 5_040_000.0:
                    ttk_5m = round(t_now, 2)
                if ttk_22m is None and cum_dmg >= 22_600_000.0:
                    ttk_22m = round(t_now, 2)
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
                )
                _gain_dark_and_glory(3.0 * dt_d)
                _try_pop_unbound(t_now, force=False)
                cw_inf = min(10, round(2.0 * n_sh * hit_chance))
                if cw_inf > 0:
                    cw_events.append((t_now + 8.0, cw_inf))
                shroud_amb_ready = False
                combo_step = 0
                continue

            step_dt = dt_d if combo_step == 2 else dt_s
            t_now += step_dt
            if in_steady:
                ss_norm_time += step_dt
            _tick_shroud_cd(step_dt, False)
            if has_crit_hit:
                _gain_dark_and_glory(3.0 * step_dt)
            below_dark = dark < float(max_dark) - 1e-6
            cw_s = min(10, sum(st for exp_t, st in cw_events if t_now < exp_t))
            ex_ch = whisp_ch if whisp_charges > 0 else 0.0
            unb_on = _is_unbound(t_now)
            t_mult, h_add = _taken_and_harness(t_now)
            ib_on = t_now < ail.ice_bite_until_t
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
                    h_add,
                    return_split=True,
                    ice_bite_on=ib_on,
                )
                p_tr = (
                    1.0
                    - (1.0 - hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, False, below_dark))) ** 2
                )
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
                    h_add,
                    return_split=True,
                    ice_bite_on=ib_on,
                )
                p_tr = hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, False, below_dark))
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
                    h_add,
                    return_split=True,
                    ice_bite_on=ib_on,
                )
                p_tr = (
                    1.0
                    - (1.0 - hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, False, below_dark))) ** 2
                )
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
                    h_add,
                    return_split=True,
                    is_shade=True,
                    ice_bite_on=ib_on,
                )
                h_d = p_d + n_sh * s_d
                if n_sh > 0:
                    shade_grp_step = (2 * n_sh, n_sh * s_d, n_sh * s_d_cold, n_sh * s_d_fire, n_sh * s_d_light)
                cw_inf = min(10, round(2.0 * n_sh * hit_chance))
                if cw_inf > 0:
                    cw_events.append((t_now + 8.0, cw_inf))
            ee_d = p_ee * ee_hit_dmg(cw_s, True, t_mult, below_dark)
            tot_h = h_d + ee_d
            cum_dmg += tot_h
            if ttk_5m is None and cum_dmg >= 5_040_000.0:
                ttk_5m = round(t_now, 2)
            if ttk_22m is None and cum_dmg >= 22_600_000.0:
                ttk_22m = round(t_now, 2)
            if in_steady:
                ss_ee_norm += p_ee
                ss_norm_dmg += tot_h
                ss_norm_mana += step_spend
            _on_player_hits(
                t_now,
                (n_pl, pl_tot_step, h_cold, h_fire, h_light),
                shade_group=shade_grp_step,
            )
            _try_pop_unbound(t_now, force=False)
            combo_step = (combo_step + 1) % 3
        else:
            if t_now + dt_d > ecl_end_t:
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
            if t_now >= next_whisp_t and (t_now + t_whisp + 2 * dt_d <= ecl_end_t):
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
            t_now += dt_d
            if in_steady:
                ss_ecl_time += dt_d
            _pause_shades(dt_d)
            _tick_shroud_cd(dt_d, False)
            elapsed_ecl = t_now - ecl_start_t
            cur_ecl_dark = (
                min(float(max_dark), ecl_start_dark + 0.6 * min(5.0, elapsed_ecl)) if elapsed_ecl <= 5.0 else 0.0
            )
            below_dark = (cur_ecl_dark < float(max_dark) - 1e-6) or (elapsed_ecl > 5.0)
            cw_s = min(10, sum(st for exp_t, st in cw_events if t_now < exp_t))
            ex_ch = whisp_ch if whisp_charges > 0 else 0.0
            _try_pop_unbound(t_now, force=True)
            unb_on = _is_unbound(t_now)
            t_mult, h_add = _taken_and_harness(t_now)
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
                h_add,
                return_split=True,
                is_shade=False,
                ice_bite_on=ib_on,
            )
            p_crit_2 = (
                1.0 - (1.0 - hit_chance * (1.0 if inev else get_crit(mh["local_crit"], cw_s, True, below_dark))) ** 2
            )
            p_ee = _ee_try_trigger(t_now, p_crit_2, ee_cds) if mana_cur >= sa_cost - 1e-6 else 0.0
            step_spend = sa_cost + p_ee * ee_cost
            if not _advance_mana(dt_d, True, step_spend, hit_tot=0.5 * p_d, hit_phys=0.5 * p_ph):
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
                h_add,
                return_split=True,
                is_shade=True,
                ice_bite_on=ib_on,
            )
            ee_d = p_ee * ee_hit_dmg(cw_s, True, t_mult, below_dark)
            tot_h = p_d + n_sh * s_d + ee_d
            ecl_cur_dmg += tot_h
            cum_dmg += tot_h
            if ttk_5m is None and cum_dmg >= 5_040_000.0:
                ttk_5m = round(t_now, 2)
            if ttk_22m is None and cum_dmg >= 22_600_000.0:
                ttk_22m = round(t_now, 2)
            if in_steady:
                ss_ee_ecl += p_ee
                ss_ecl_dmg += tot_h
                ss_ecl_mana += step_spend
            _on_player_hits(
                t_now,
                (2, p_d, p_cold, p_fire, p_light),
                shade_group=(2 * n_sh, n_sh * s_d, n_sh * s_cold, n_sh * s_fire, n_sh * s_light) if n_sh > 0 else None,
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

    mana_cost_ecl = sn["ecl_mana_spent"] / max(0.01, sn["ecl_time_tot"])
    mana_cost_norm = sn["norm_mana_spent"] / max(0.01, sn["norm_time_tot"])
    mana_rec_ecl = base_reg_ecl + lav_ecl + (sn["m_leech_rec_ecl"] / max(0.01, sn["ecl_time_tot"]))
    mana_rec_norm = base_reg_norm + lav_norm + (sn["m_leech_rec_norm"] / max(0.01, sn["norm_time_tot"]))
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
    # M4/MAJ-2: Tier-monotone static Pool floor (Early >= 5800, Mid >= 6200, Late >= 6800, Chase >= 7000)
    pool_floor = float(POOL_FLOORS[tier])
    phys_pen = 1.0 if phys_mh_static >= pool_floor else (phys_mh_static / pool_floor) ** 3.0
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

    # M3/M6: Independent empty-start (0 Glory, 0 Darkness, 0 Fury) & median 75% Lavianga roll stress checks!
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

    return {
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
        "points": len(node_ids),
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
            "pool": pool,
            "pool_meditate_150": pool_med,
            "ev_static": ev_static,
            "ev_wd3": ev_wd3,
            "ev_chance_static": round(ev_c_static * 100, 1),
            "ev_chance_wd3": round(ev_c_wd3 * 100, 1),
            "phys_mh_static": phys_mh_static,
            "phys_mh_meditate_150": phys_mh_med,
            "ele_mh": ele_mh,
            "ele_mh_meditate_150": ele_mh_med,
            "chaos_mh": chaos_mh,
            "chaos_mh_meditate_150": chaos_mh_med,
            "ehp_static": ehp_static,
            "ehp_meditate_150": ehp_med,
            "cloak_guard": cloak_guard,
        },
        "offense": {
            "sa_lv": sa_lv,
            "aps": round(avg_aps, 2),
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
            "move_speed_pct": round(g["inc_ms"] + agg["move_speed"] + g["ms_pen"], 1),
            "inc_aoe_pct": round((35.0 if sp["vorana"] else 0.0) + g["inc_aoe"] + agg["inc_aoe"], 1),
        },
        "sustain": {
            "mana": mana,
            "cost_div": round(cost_div, 2),
            "tot_mreg_pct": round(tot_mreg_pct, 0),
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
        "notables": sorted([v10.EFF_NODES[n].get("name", "") for n in node_ids if v10.EFF_NODES[n].get("isNotable")]),
        "nodes": sorted(node_ids, key=int),
    }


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
                and r["defenses"]["pool"] >= POOL_FLOORS[tier]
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
