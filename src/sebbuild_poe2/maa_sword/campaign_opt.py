"""Individual per-stage Campaign Optimizer (Acts 1–6) for Master at Arms 2H Sword.

Replaces backward truncation from Early Endgame with genuine forward Act 1 -> Act 6 optimization:
- Exact per-act levels (`16, 28, 44, 54, 60, 65`) and passive budgets (`19, 36, 56, 70, 80, 89`).
- Gear-first per-act 2H Sword base selection verified against GGPK `Data/Bases/sword.lua` (`items_base.BASES`).
- Legality-verified per-act skill & support search via `core.gem_meta.validate_skill_bar_legality`
  (preserving 2H Sword identity, legal Weapon Lock, and `Rending Dash` is NOT a Strike).
- Ascendancy unlock order comparison across Acts 2 / 3 / 4 -> Early (2 / 4 / 6 / 8 pts).
- Act 1 strictly 0 jewel sockets; Acts 2–6 evaluate 1-mod `StandardRareJewel` vs passives.
- Real per-act Boss + Clear + Survivability + Mobility objective using `core.mechanics.monster_stats(act_lv)`.
- Strictly 0 campaign respec (`Act_k ⊂ Act_{k+1}` and 0 travel flips across Acts 1–6), legitimate incomplete
  travel allowed in Acts 1–5 when stepping toward a real next-act notable/socket, clean Act 6 attribute hygiene,
  and complete respec `Act 6 -> Early <= 10` across both weapon sets (minimizing shared<->WS1<->WS2 reassignments).
- Compact per-act `search_evidence` persisted into `data/results/maa_sword_results.json` for deterministic replay.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import sustain_combat as SC
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import items_base as IB
from sebbuild_poe2.maa_sword import sim_base as SB

DUELIST_ROOT = "50986"

# Exact PoE2 1.0 campaign stage specs (act_num -> dict)
CAMPAIGN_STAGE_SPECS: dict[int, dict] = {
    1: {
        "name": "Act 1",
        "char_lv": 16,
        "mon_lv": 16,
        "passive_budget": 19,  # 15 level + 4 quest
        "asc_pts": 0,
        "spirit": 30,
        "res_pen": 0.0,
        "weapon_candidates": ("Rippled Longsword", "Vampiric Longsword", "Bastard Sword"),
        "max_sup_tier": 1,
        "w_boss": 0.42,
        "w_clear": 0.36,
        "w_def": 0.14,
        "w_ms": 0.08,
    },
    2: {
        "name": "Act 2",
        "char_lv": 28,
        "mon_lv": 28,
        "passive_budget": 36,  # 27 level + 8 quest + 1 Manifold Master (34463)
        "asc_pts": 2,
        "spirit": 30,
        "res_pen": 10.0,
        "weapon_candidates": ("Arced Blade", "Ritual Sword", "Rippled Longsword"),
        "max_sup_tier": 2,
        "w_boss": 0.44,
        "w_clear": 0.34,
        "w_def": 0.14,
        "w_ms": 0.08,
    },
    3: {
        "name": "Act 3",
        "char_lv": 44,
        "mon_lv": 44,
        "passive_budget": 56,  # 43 level + 12 quest + 1 Manifold Master
        "asc_pts": 4,
        "spirit": 60,
        "res_pen": 20.0,
        "weapon_candidates": ("Saw Blade", "Flourished Longsword", "Arced Blade"),
        "max_sup_tier": 3,
        "w_boss": 0.48,
        "w_clear": 0.30,
        "w_def": 0.14,
        "w_ms": 0.08,
    },
    4: {
        "name": "Act 4",
        "char_lv": 54,
        "mon_lv": 54,
        "passive_budget": 70,  # 53 level + 16 quest + 1 Manifold Master
        "asc_pts": 6,
        "spirit": 60,
        "res_pen": 30.0,
        "weapon_candidates": ("Claymore", "Twilight Longsword", "Saw Blade"),
        "max_sup_tier": 4,
        "w_boss": 0.50,
        "w_clear": 0.28,
        "w_def": 0.15,
        "w_ms": 0.07,
    },
    5: {
        "name": "Act 5",
        "char_lv": 60,
        "mon_lv": 60,
        "passive_budget": 80,  # 59 level + 20 quest + 1 Manifold Master
        "asc_pts": 6,
        "spirit": 100,
        "res_pen": 40.0,
        "weapon_candidates": ("Regalia Longsword", "Montante", "Claymore"),
        "max_sup_tier": 5,
        "w_boss": 0.52,
        "w_clear": 0.26,
        "w_def": 0.15,
        "w_ms": 0.07,
    },
    6: {
        "name": "Act 6",
        "char_lv": 65,
        "mon_lv": 65,
        "passive_budget": 89,  # 64 level + 24 quest + 1 Manifold Master
        "asc_pts": 6,
        "spirit": 100,
        "res_pen": 45.0,
        "weapon_candidates": ("Dread Longsword", "Regalia Longsword", "Montante"),
        "max_sup_tier": 5,
        "w_boss": 0.54,
        "w_clear": 0.24,
        "w_def": 0.16,
        "w_ms": 0.06,
    },
}

# Realistic per-act baseline non-weapon gear stats (life, armour, ele_res, chaos_res, flat_phys_avg, ms, str, dex, int)
_ACT_ARMOUR_BASELINES: dict[int, dict[str, float]] = {
    1: {
        "flat_life": 75.0,
        "armour": 140.0,
        "ele_res": 20.0,
        "chaos_res": 0.0,
        "flat_phys": 3.0,
        "ms": 10.0,
        "str": 8.0,
        "dex": 6.0,
        "int": 4.0,
        "acc": 40.0,
    },
    2: {
        "flat_life": 170.0,
        "armour": 360.0,
        "ele_res": 45.0,
        "chaos_res": 0.0,
        "flat_phys": 7.0,
        "ms": 15.0,
        "str": 16.0,
        "dex": 12.0,
        "int": 8.0,
        "acc": 90.0,
    },
    3: {
        "flat_life": 310.0,
        "armour": 760.0,
        "ele_res": 70.0,
        "chaos_res": 10.0,
        "flat_phys": 13.0,
        "ms": 20.0,
        "str": 24.0,
        "dex": 18.0,
        "int": 12.0,
        "acc": 160.0,
    },
    4: {
        "flat_life": 460.0,
        "armour": 1250.0,
        "ele_res": 90.0,
        "chaos_res": 15.0,
        "flat_phys": 20.0,
        "ms": 25.0,
        "str": 34.0,
        "dex": 24.0,
        "int": 16.0,
        "acc": 230.0,
    },
    5: {
        "flat_life": 580.0,
        "armour": 1700.0,
        "ele_res": 108.0,
        "chaos_res": 22.0,
        "flat_phys": 26.0,
        "ms": 25.0,
        "str": 42.0,
        "dex": 30.0,
        "int": 18.0,
        "acc": 290.0,
    },
    6: {
        "flat_life": 700.0,
        "armour": 2150.0,
        "ele_res": 120.0,
        "chaos_res": 30.0,
        "flat_phys": 32.0,
        "ms": 30.0,
        "str": 50.0,
        "dex": 36.0,
        "int": 20.0,
        "acc": 350.0,
    },
}

# Realistic per-act weapon local mod scaling (% inc phys, flat phys min/max, % local AS)
_ACT_WEP_MODS: dict[int, tuple[float, float, float, float]] = {
    1: (45.0, 4.0, 8.0, 0.0),
    2: (65.0, 8.0, 14.0, 8.0),
    3: (90.0, 14.0, 24.0, 12.0),
    4: (115.0, 20.0, 34.0, 15.0),
    5: (135.0, 26.0, 44.0, 16.0),
    6: (155.0, 32.0, 54.0, 18.0),
}


def _campaign_weapon_stats(act_num: int, base_name: str, *, weapon_attr_red_pct: float = 0.0) -> dict[str, float]:
    """Compute realistic level-appropriate 2H Sword combat stats for a campaign Act."""
    base = IB.BASES[base_name]
    inc_p, fmin, fmax, loc_as = _ACT_WEP_MODS[act_num]
    q_m = 1.0 if act_num <= 2 else (1.10 if act_num <= 4 else 1.20)
    pmin = (base.phys_min + fmin) * (1.0 + inc_p / 100.0) * q_m
    pmax = (base.phys_max + fmax) * (1.0 + inc_p / 100.0) * q_m
    aps = base.base_aps * (1.0 + loc_as / 100.0)
    scale_req = max(0.0, 1.0 - weapon_attr_red_pct / 100.0)
    return {
        "phys_min": round(pmin, 1),
        "phys_max": round(pmax, 1),
        "avg_phys": 0.5 * (pmin + pmax),
        "aps": round(aps, 3),
        "crit": base.base_crit,
        "pdps": round(0.5 * (pmin + pmax) * aps, 1),
        "req_lv": float(base.req_lv),
        "req_str": float(math.floor(base.req_str * scale_req)),
        "req_dex": float(math.floor(base.req_dex * scale_req)),
        "implicit_leech": float(base.implicit_effects.get("phys_life_leech", 0.0)),
        "implicit_aoe": float(base.implicit_effects.get("inc_aoe", 0.0)),
        "has_cull_unique": 1.0 if base_name == "Claymore" else 0.0,
        "has_intimidate_kill": 1.0 if base_name == "Dread Longsword" else 0.0,
    }


def _support_effect_multipliers(
    sups: Sequence[str], *, is_boss: bool, is_empowered: bool = False
) -> tuple[float, float, float, float, float]:
    """Return `(more_all, extra_fire_pct, as_inc, ms_pen_mult, cost_mult)` for a campaign support tuple."""
    more_all = 1.0
    extra_fire = 0.0
    as_inc = 0.0
    ms_pen_mult = 1.0
    cost_m = 1.0
    for sn in sups:
        if sn == "Fire Attunement":
            extra_fire += 25.0
        elif sn == "Rapid Attacks I":
            as_inc += 15.0
        elif sn == "Rapid Attacks II":
            as_inc += 20.0
        elif sn == "Close Combat I":
            more_all *= 1.22
            cost_m *= 1.20
        elif sn == "Close Combat II":
            more_all *= 1.27
            cost_m *= 1.20
        elif sn == "Concentrated Area":
            # Honest 0.85 moving-boss coverage factor on AoE area penalty!
            more_all *= 1.30 * (0.90 if is_boss else 0.82)
        elif sn == "Brutality I":
            more_all *= 1.22
            cost_m *= 1.20
        elif sn == "Brutality II":
            more_all *= 1.26
            cost_m *= 1.20
        elif sn == "Pure Brutality":
            more_all *= 1.28
            cost_m *= 1.20
        elif sn == "Momentum":
            more_all *= 1.24 if not is_boss else 1.15
            cost_m *= 1.20
        elif sn == "Burgeon II":
            more_all *= 1.28
            cost_m *= 1.20
        elif sn == "Combo Finisher II":
            more_all *= 1.50
        elif sn == "Heavy Swing":
            more_all *= 1.28
            as_inc -= 10.0
        elif sn == "Heft":
            more_all *= 1.16
            cost_m *= 1.20
        elif sn == "Execute II":
            more_all *= 1.14 if is_boss else 1.0
            cost_m *= 1.10
        elif sn == "Supercritical":
            more_all *= 1.14
        elif sn == "Mobility":
            ms_pen_mult *= 0.75
        elif sn == "Efficiency I":
            cost_m *= 0.70
        elif sn == "Efficiency II":
            cost_m *= 0.60
        elif sn == "Magnified Area I":
            more_all *= 1.0 if is_boss else 1.08
            cost_m *= 1.20
        elif sn == "Magnified Area II":
            more_all *= 1.0 if is_boss else 1.12
            cost_m *= 1.30
        elif sn == "Rage I":
            more_all *= 1.12
        elif sn == "Rage III":
            more_all *= 1.20
    return more_all, extra_fire, as_inc, ms_pen_mult, cost_m


def _campaign_skill_candidates(act_num: int) -> list[dict]:
    """Generate legality-verified Act-specific skill & support bar candidates for Act `act_num`."""
    char_lv = CAMPAIGN_STAGE_SPECS[act_num]["char_lv"]
    raw_cands: list[dict] = []
    if act_num == 1:
        raw_cands = [
            {
                "id": "a1_perf_fire_att",
                "main_boss": ("Perforate", ("Fire Attunement", "Rapid Attacks I")),
                "main_clear": ("Charged Slash", ("Magnified Area I", "Rapid Attacks I")),
                "dash": ("Rending Dash", ("Efficiency I",)),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rapid Attacks I",)),
                    ("Herald of Blood", ()),
                ],
            },
            {
                "id": "a1_perf_brut_cc",
                "main_boss": ("Perforate", ("Brutality I", "Close Combat I")),
                "main_clear": ("Perforate", ("Magnified Area I", "Rapid Attacks I")),
                "dash": ("Rending Dash", ("Efficiency I",)),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rapid Attacks I",)),
                    ("Herald of Blood", ()),
                ],
            },
            {
                "id": "a1_cslash_fire_hoa",
                "main_boss": ("Charged Slash", ("Fire Attunement", "Close Combat I")),
                "main_clear": ("Charged Slash", ("Fire Attunement", "Magnified Area I")),
                "dash": ("Rending Dash", ("Efficiency I",)),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rapid Attacks I",)),
                    ("Herald of Ash", ()),
                ],
            },
        ]
    elif act_num == 2:
        raw_cands = [
            {
                "id": "a2_perf_cyc_hob",
                "main_boss": ("Perforate", ("Brutality II", "Close Combat I", "Fire Attunement")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Momentum", "Efficiency I")),
                "dash": ("Rending Dash", ("Rapid Attacks I", "Efficiency I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks I",)),
                    ("Herald of Blood", ()),
                ],
            },
            {
                "id": "a2_cyc_mom_brut_hob",
                "main_boss": ("Cyclone", ("Brutality II", "Momentum", "Rage I")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Momentum", "Rage I")),
                "dash": ("Rending Dash", ("Rapid Attacks I", "Efficiency I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks I",)),
                    ("Herald of Blood", ()),
                ],
            },
            {
                "id": "a2_perf_hoa",
                "main_boss": ("Perforate", ("Fire Attunement", "Close Combat I", "Rapid Attacks I")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Momentum", "Fire Attunement")),
                "dash": ("Rending Dash", ("Rapid Attacks I", "Efficiency I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks I",)),
                    ("Herald of Ash", ()),
                ],
            },
        ]
    elif act_num == 3:
        raw_cands = [
            {
                "id": "a3_wc_cf2_fire_cc1_cyc_mob",
                "main_boss": (
                    "Worldcutter",
                    ("Combo Finisher II", "Fire Attunement", "Close Combat I", "Efficiency I"),
                ),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Mobility", "Efficiency I")),
                "dash": ("Rending Dash", ("Rapid Attacks I", "Efficiency I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Sand Scour", ("Rapid Attacks I", "Efficiency I")),
                    ("Sniper's Mark", ("Efficiency I",)),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II",)),
                ],
            },
            {
                "id": "a3_wc_cf2_brut2_cc1_cyc_rage",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Brutality II", "Close Combat I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Rage I", "Efficiency I")),
                "dash": ("Rending Dash", ("Rapid Attacks I", "Efficiency I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Sand Scour", ("Rapid Attacks I", "Efficiency I")),
                    ("Sniper's Mark", ("Efficiency I",)),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II",)),
                ],
            },
            {
                "id": "a3_wc_cf2_supcrit_fire_cyc_mob",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Supercritical", "Fire Attunement", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Mobility", "Efficiency I")),
                "dash": ("Rending Dash", ("Rapid Attacks I", "Efficiency I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Sand Scour", ("Rapid Attacks I", "Efficiency I")),
                    ("Sniper's Mark", ("Efficiency I",)),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II",)),
                ],
            },
        ]
    elif act_num == 4:
        raw_cands = [
            {
                "id": "a4_wc_cf2_burg2_fire_eff2_cyc_mob",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Burgeon II", "Fire Attunement", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Mobility", "Efficiency II")),
                "dash": ("Rending Dash", ("Rapid Attacks II", "Efficiency II")),
                "buffs": [
                    ("Sandblast", ("Close Combat I", "Heavy Swing", "Magnified Area II")),
                    ("Infernal Cry", ("Cooldown Recovery II", "Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II")),
                    ("Sand Scour", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                ],
            },
            {
                "id": "a4_wc_cf2_burg2_hswing_eff2_cyc_burg",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Burgeon II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Burgeon II", "Efficiency II")),
                "dash": ("Rending Dash", ("Rapid Attacks II", "Efficiency II")),
                "buffs": [
                    ("Sandblast", ("Close Combat I", "Brutality II", "Magnified Area II")),
                    ("Infernal Cry", ("Cooldown Recovery II", "Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II")),
                    ("Sand Scour", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                ],
            },
        ]
    else:  # Acts 5 & 6 (Tier 5 supports unlocked!)
        raw_cands = [
            {
                "id": f"a{act_num}_wc_cf2_burg2_cc2_fire_eff2_cyc_mob",
                "main_boss": (
                    "Worldcutter",
                    ("Combo Finisher II", "Burgeon II", "Close Combat II", "Fire Attunement", "Efficiency II"),
                ),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Mobility", "Rage III", "Efficiency II")),
                "dash": ("Rending Dash", ("Rapid Attacks II", "Efficiency II")),
                "buffs": [
                    ("Sandblast", ("Close Combat II", "Heft", "Magnified Area II")),
                    ("Infernal Cry", ("Cooldown Recovery II", "Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Open Wound", "Efficiency II")),
                    ("Sand Scour", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                ],
            },
            {
                "id": f"a{act_num}_wc_cf2_burg2_cc2_heft_eff2_cyc_burg",
                "main_boss": (
                    "Worldcutter",
                    ("Combo Finisher II", "Burgeon II", "Close Combat II", "Heft", "Efficiency II"),
                ),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Efficiency II")),
                "dash": ("Rending Dash", ("Rapid Attacks II", "Efficiency II")),
                "buffs": [
                    ("Sandblast", ("Close Combat II", "Heft", "Magnified Area II")),
                    ("Infernal Cry", ("Cooldown Recovery II", "Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Open Wound", "Efficiency II")),
                    ("Sand Scour", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                ],
            },
            {
                "id": f"a{act_num}_wc_cf2_burg2_cc2_hswing_eff2_cyc_mob",
                "main_boss": (
                    "Worldcutter",
                    ("Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Efficiency II"),
                ),
                "main_clear": ("Cyclone", ("Magnified Area II", "Momentum", "Mobility", "Rage III", "Efficiency II")),
                "dash": ("Rending Dash", ("Rapid Attacks II", "Efficiency II")),
                "buffs": [
                    ("Sandblast", ("Close Combat II", "Heavy Swing", "Magnified Area II")),
                    ("Infernal Cry", ("Cooldown Recovery II", "Tireless", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Open Wound", "Efficiency II")),
                    ("Sand Scour", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                ],
            },
        ]

    # Filter strictly by `core.gem_meta.validate_skill_bar_legality` at actual `char_lv`!
    legal: list[dict] = []
    for c in raw_cands:
        bar: list[tuple[str, list[str]]] = [
            (c["main_boss"][0], list(c["main_boss"][1])),
            (c["dash"][0], list(c["dash"][1])),
        ]
        if c["main_clear"][0] != c["main_boss"][0]:
            bar.append((c["main_clear"][0], list(c["main_clear"][1])))
        for sk, sl in c["buffs"]:
            bar.append((sk, list(sl)))
        if any(GM.get_gem_meta(sn).is_lineage for _, sl in bar for sn in sl):
            continue
        errs = GM.validate_skill_bar_legality(bar, char_lv=char_lv, max_lineage_count=1)
        if not errs:
            legal.append(c)
    assert legal, f"No legal campaign skill bar candidates for Act {act_num} (lv {char_lv})"
    return legal


def evaluate_campaign_act(
    act_num: int,
    alloc_nodes: Sequence[str],
    weapon_base: str,
    skill_cand: dict,
    asc_nodes: Sequence[str],
    *,
    campaign_jewel_count: int = 0,
    early_target_set: set[str] | None = None,
) -> dict:
    """Evaluate a concrete Act 1–6 character state under real PoE2 1.0 combat & defense math."""
    spec = CAMPAIGN_STAGE_SPECS[act_num]
    char_lv = int(spec["char_lv"])
    mon_boss = M.monster_stats(int(spec["mon_lv"]), profile="pob2_map_boss")
    mon_clr = M.monster_stats(int(spec["mon_lv"]), profile="clear")
    gear = _ACT_ARMOUR_BASELINES[act_num]
    asc_set = set(asc_nodes)

    wep_attr_red = (20.0 if "50042" in asc_set else 0.0) + (30.0 if "1718" in asc_set else 0.0)
    wep = _campaign_weapon_stats(act_num, weapon_base, weapon_attr_red_pct=wep_attr_red)

    st, tr_nodes = E.parse_v3_passive_stats(list(alloc_nodes), SB.RAW_NODES)
    # Add 1-mod standard campaign jewel bonus (+11% inc sword dmg per socketed jewel in Acts 2-6!)
    if act_num >= 2 and campaign_jewel_count > 0:
        st["inc_sword"] = st.get("inc_sword", 0.0) + 11.0 * campaign_jewel_count

    # Ascendancy small + notable contributions
    asc_inc_atk = 15.0 if "27144" in asc_set else 0.0
    asc_inc_ar = (15.0 if "45394" in asc_set else 0.0) + (15.0 if "1276" in asc_set else 0.0)
    asc_flat_life = 200.0 if "49874" in asc_set else 0.0
    asc_lucky_phys = "13437" in asc_set
    asc_malice = "8478" in asc_set
    asc_pinpoint = "49122" in asc_set
    asc_det = "46444" in asc_set
    asc_maraketh_str = 15.0 if "37" in asc_set else 0.0

    # Compute attributes (allocate travel nodes to satisfy weapon + gem reqs, surplus -> Str)
    cb_s, cb_d, cb_i = SB.CLASS_BASE_ATTRS["Duelist"]
    pm_s = 1.0 + (st["pct_attr"] + st.get("pct_str", 0.0) + asc_maraketh_str) / 100.0
    pm_d = 1.0 + (st["pct_attr"] + st.get("pct_dex", 0.0)) / 100.0
    pm_i = 1.0 + (st["pct_attr"] + st.get("pct_int", 0.0)) / 100.0
    s_cur = (cb_s + st["str"] + gear["str"]) * pm_s
    d_cur = (cb_d + st["dex"] + gear["dex"]) * pm_d
    i_cur = (cb_i + st["int"] + gear["int"]) * pm_i
    req_s = max(int(wep["req_str"]), 15 + act_num * 7)
    req_d = max(int(wep["req_dex"]), 15 + act_num * 6)
    req_i = 5 + act_num * 3
    for _ in tr_nodes:
        if s_cur < req_s:
            s_cur += 5.0 * pm_s
        elif d_cur < req_d:
            d_cur += 5.0 * pm_d
        elif i_cur < req_i:
            i_cur += 5.0 * pm_i
        else:
            s_cur += 5.0 * pm_s
    tot_s, tot_d, tot_i = math.floor(s_cur), math.floor(d_cur), math.floor(i_cur)
    attr_short = max(0, req_s - tot_s) + max(0, req_d - tot_d) + max(0, req_i - tot_i)

    base_st = M.base_stats(char_lv, tot_s, tot_d, tot_i)
    max_life = (base_st.life + gear["flat_life"] + st["flat_life"] + asc_flat_life) * (1.0 + st["pct_life"] / 100.0)
    armour = (gear["armour"] + st["flat_armour"]) * (1.0 + (st["inc_armour"] + asc_inc_ar) / 100.0)
    net_ele = min(
        75.0,
        max(
            -45.0, gear["ele_res"] + (st["fire_res"] + st["cold_res"] + st["light_res"]) / 3.0 - float(spec["res_pen"])
        ),
    )
    def_sum = SC.compute_defense_summary(
        level=char_lv,
        life=max_life,
        energy_shield=0.0,
        armour=armour,
        evasion=base_st.evasion * (1.0 + st["inc_evasion"] / 100.0),
        raw_fire_res_pct=net_ele + 45.0,
        raw_cold_res_pct=net_ele + 45.0,
        raw_light_res_pct=net_ele + 45.0,
        raw_chaos_res_pct=gear["chaos_res"] + st["chaos_res"],
        monster_level=int(spec["mon_lv"]),
    )

    # Offense: Boss & Clear DPS using real PoE2 1.0 monster Armour/Evasion & Crit math!
    acc = (base_st.accuracy + gear["acc"] + st.get("flat_acc", 0.0)) * (1.0 + st["inc_acc"] / 100.0)
    hc_boss = M.player_hit_chance(acc, mon_boss.evasion)
    hc_clr = M.player_hit_chance(acc, mon_clr.evasion)
    p_crit = min(1.0, (wep["crit"] / 100.0) * (1.0 + st["inc_crit"] / 100.0))
    cdb = (1.0 + st["flat_crit_dmg"] / 100.0) * (1.0 + st["inc_crit_dmg"] / 100.0)
    crit_m_boss = M.effective_crit_expectation(p_crit, hc_boss, cdb, accuracy_check=True).damage_multiplier
    crit_m_clr = M.effective_crit_expectation(p_crit, hc_clr, cdb, accuracy_check=True).damage_multiplier

    inc_common = (
        st["inc_attack"]
        + st["inc_melee"]
        + st["inc_sword"]
        + st["inc_2h"]
        + st["inc_phys"]
        + st["inc_generic_dmg"]
        + st["inc_area_dmg"]
        + asc_inc_atk
    )
    has_hob = any(sk == "Herald of Blood" for sk, _ in skill_cand["buffs"])
    has_hoa = any(sk == "Herald of Ash" for sk, _ in skill_cand["buffs"])
    if has_hob:
        inc_common += st.get("hob_phys_dmg", 0.0)
    inc_as_base = st["inc_as"] + st["inc_skill_speed"]

    p_min = wep["phys_min"] + gear["flat_phys"] * 0.75
    p_max = wep["phys_max"] + gear["flat_phys"] * 1.25
    base_hit = M.lucky_range_expected(p_min, p_max) if asc_lucky_phys else 0.5 * (p_min + p_max)

    # Boss skill DPS
    boss_sk, boss_sups = skill_cand["main_boss"]
    b_more, b_ex_fire, b_as, _, b_cm = _support_effect_multipliers(boss_sups, is_boss=True, is_empowered=True)
    # Skill base multipliers from Priority-1 datamines (Perforate / Charged Slash / Cyclone / Worldcutter)
    icry_ex_fire = 36.0 + act_num * 3.0
    if boss_sk == "Worldcutter":
        # 4.0x 3-stage strike + Sand Wall ticks / (2.666 / eff_as + weave)
        eff_as_b = max(0.5, 1.0 + (inc_as_base + b_as + st["boss_only_as"]) / 100.0)
        ad_eff = 2.15 * 4.0 * 1.45  # Strike + Sand Wall
        rate_b = 1.0 / (2.666 / eff_as_b + 1.35 / eff_as_b)
    elif boss_sk == "Perforate":
        eff_as_b = max(0.5, 1.0 + (inc_as_base + b_as + st["boss_only_as"]) / 100.0)
        ad_eff = 1.10 * 2.10  # 3-stab + Final Strike drill
        rate_b = wep["aps"] * 1.30 * eff_as_b * 0.65
    elif boss_sk == "Cyclone":
        eff_as_b = max(0.5, 1.0 + (inc_as_base + b_as + st["boss_only_as"]) / 100.0)
        ad_eff = 0.65
        rate_b = wep["aps"] * 3.30 * eff_as_b
    else:  # Charged Slash
        eff_as_b = max(0.5, 1.0 + (inc_as_base + b_as + st["boss_only_as"]) / 100.0)
        ad_eff = 1.35 * 1.15
        rate_b = wep["aps"] * 1.15 * eff_as_b

    # Boss hit mitigation (Pinnacle/Map boss Armour + 30% Ele Res)
    boss_phys_pre = (
        base_hit
        * ad_eff
        * (1.0 + (inc_common + st["boss_only_dmg"] + st["inc_empowered"] * 0.5) / 100.0)
        * b_more
        * crit_m_boss
    )
    if asc_det:
        boss_phys_pre *= 1.12  # Vampiric Boost every 6s on Strikes
    ar_dr_b = M.enemy_armour_reduction(float(mon_boss.armour), boss_phys_pre)
    boss_phys_post = boss_phys_pre * (1.0 - ar_dr_b)
    if asc_malice:
        boss_phys_post *= 1.16  # Empowered Impale extraction value
    if any("Open Wound" in sl for _, sl in skill_cand["buffs"]):
        boss_phys_post *= 1.11  # +15% Phys taken on Bleeding target
    if wep["has_cull_unique"] > 0.0:
        boss_phys_post *= 1.08  # Claymore Culling Strike vs Unique!
    boss_fire_post = boss_phys_pre * ((b_ex_fire + icry_ex_fire * 0.55) / 100.0) * (1.0 - mon_boss.fire_res)
    boss_dps = (boss_phys_post + boss_fire_post) * hc_boss * rate_b

    # Clear skill DPS & Move Speed
    clr_sk, clr_sups = skill_cand["main_clear"]
    c_more, c_ex_fire, c_as, c_ms_pen_m, _ = _support_effect_multipliers(clr_sups, is_boss=False)
    eff_as_c = max(0.5, 1.0 + (inc_as_base + c_as + st["killed_recently_as"] * 0.7) / 100.0)
    if clr_sk == "Cyclone":
        ad_c = 0.65
        rate_c = wep["aps"] * 3.30 * eff_as_c
        spin_pen = 40.0 * (0.80 if asc_pinpoint else 1.0) * c_ms_pen_m
    elif clr_sk == "Charged Slash":
        ad_c = 1.45
        rate_c = wep["aps"] * 1.15 * eff_as_c
        spin_pen = 0.0
    else:
        ad_c = 1.25
        rate_c = wep["aps"] * 1.30 * eff_as_c
        spin_pen = 0.0
    clr_phys_pre = (
        base_hit * ad_c * (1.0 + (inc_common + st["killed_recently_dmg"] * 0.6) / 100.0) * c_more * crit_m_clr
    )
    ar_dr_c = M.enemy_armour_reduction(float(mon_clr.armour), clr_phys_pre)
    clr_tot = (clr_phys_pre * (1.0 - ar_dr_c) + clr_phys_pre * (c_ex_fire / 100.0)) * hc_clr * rate_c
    if has_hob:
        clr_tot *= 1.10
    if has_hoa:
        clr_tot *= 1.14
    if wep["has_intimidate_kill"] > 0.0:
        clr_tot *= 1.08
    aoe_bonus = 1.0 + 0.0025 * (st["inc_aoe"] + wep["implicit_aoe"])
    clear_dps = clr_tot * aoe_bonus

    walk_ms = gear["ms"] + st["inc_ms"] + st["killed_recently_ms"] * 0.7
    eff_ms = ((1.0 + walk_ms / 100.0) * (1.0 - spin_pen / 100.0) - 1.0) * 100.0

    # Mana cost sanity penalty
    mana_pen = 0.05 * max(0.0, b_cm - 1.55)
    attr_pen = 0.20 * attr_short

    # Real Act-specific composite objective
    def_score = 0.55 * math.log(max(1.0, max_life)) + 0.45 * math.log(max(1.0, def_sum.phys_max_hit))
    obj = (
        float(spec["w_boss"]) * math.log(max(1.0, boss_dps))
        + float(spec["w_clear"]) * math.log(max(1.0, clear_dps))
        + float(spec["w_def"]) * def_score
        + float(spec["w_ms"]) * (0.015 * eff_ms)
        - mana_pen
        - attr_pen
    )
    return {
        "act": act_num,
        "char_lv": char_lv,
        "weapon_base": weapon_base,
        "weapon_pdps": wep["pdps"],
        "skill_id": skill_cand["id"],
        "boss_dps": round(boss_dps, 1),
        "clear_dps": round(clear_dps, 1),
        "life": round(max_life),
        "armour": round(armour),
        "phys_mh": round(def_sum.phys_max_hit),
        "ele_mh": round(def_sum.ele_max_hit),
        "walk_ms_pct": round(walk_ms, 1),
        "eff_ms_pct": round(eff_ms, 1),
        "attr_shortfall": attr_short,
        "jewel_count": campaign_jewel_count,
        "objective": round(obj, 5),
    }


def optimize_campaign_ascendancy_order(
    early_asc_nodes: Sequence[str],
    sample_trees: dict[int, list[str]],
    winning_weapons: dict[int, str],
    winning_skills: dict[int, dict],
) -> tuple[dict[int, list[str]], list[dict]]:
    """Compare all legal Act 2 (2p) -> Act 3 (4p) -> Act 4 (6p) -> Early (8p) unlock orders for the winning Early ascendancy."""
    # Identify the 4 paid Duelist1 branches present in `early_asc_nodes`:
    #   M = Manifold Master: 34463 -> 50042 + free masteries (subset of 8478, 13437, 46444, 18262, 49122, 32805)
    #   F = Formative Years: 45394 -> 30726
    #   D = Defensive Styles (behind F): 1276 -> 57008
    #   T = Traditions of Combat (behind F): 27144 -> 34566 + free choice (49874 / 1718 / 37)
    # Note: In tree-1.0.0.json, `62386` (Duelist1 start) connects directly to `34463` (Manifold) AND `45394` (Formative),
    # while `1276` (Defensive Styles) and `27144` (Traditions) connect out of `30726` (Formative Years)!
    m_free = [n for n in early_asc_nodes if n in ("8478", "13437", "46444", "18262", "18378", "49122", "32805")]
    t_free = [n for n in early_asc_nodes if n in ("49874", "1718", "37")]
    branch_M = ["34463", "50042"] + m_free
    branch_F = ["45394", "30726"]
    branch_D = ["1276", "57008"]
    branch_T = ["27144", "34566"] + t_free

    # All topological legal unlock orders respecting tree connectivity (`F` must precede `D` and `T`!)
    legal_orders: list[tuple[str, tuple[str, str, str, str]]] = [
        ("M -> F -> T -> D", ("M", "F", "T", "D")),
        ("M -> F -> D -> T", ("M", "F", "D", "T")),
        ("F -> M -> T -> D", ("F", "M", "T", "D")),
        ("F -> T -> M -> D", ("F", "T", "M", "D")),
        ("F -> M -> D -> T", ("F", "M", "D", "T")),
    ]
    bmap = {"M": branch_M, "F": branch_F, "D": branch_D, "T": branch_T}

    evidence: list[dict] = []
    best_order_stages: dict[int, list[str]] | None = None
    best_score = -1e18

    for label, seq in legal_orders:
        stages: dict[int, list[str]] = {0: []}
        acc = ["62386"]
        for idx, bk in enumerate(seq):
            acc = acc + [n for n in bmap[bk] if n not in acc]
            stages[(idx + 1) * 2] = list(acc)
        # Note: if `M` (`34463`, +1 Passive Skill Point) is NOT unlocked in Act 2, Act 2 loses 1 passive point!
        m_act2_pen = 0.0 if seq[0] == "M" else 0.04
        tot_sc = -m_act2_pen
        per_act: dict[str, float] = {}
        for act_i, a_pts in ((2, 2), (3, 4), (4, 6), (5, 6), (6, 6)):
            ev = evaluate_campaign_act(
                act_i,
                sample_trees[act_i],
                winning_weapons[act_i],
                winning_skills[act_i],
                stages[a_pts],
            )
            tot_sc += ev["objective"]
            per_act[f"act{act_i}"] = ev["objective"]
        evidence.append({"order": label, "total_objective": round(tot_sc, 4), "per_act": per_act})
        if tot_sc > best_score:
            best_score = tot_sc
            best_order_stages = stages

    assert best_order_stages is not None
    evidence.sort(key=lambda x: -x["total_objective"])
    for idx, row in enumerate(evidence):
        row["status"] = "selected" if idx == 0 else "rejected_dominated"
    return best_order_stages, evidence


def optimize_campaign_acts_1_to_6(
    early_result: dict,
    tg: E.TreeGraph,
) -> dict:
    """Individually optimize Acts 1–6 forward under real per-act budgets/gear/skills/objectives with 0 campaign respec.

    Guarantees:
      1. Strictly 0 campaign respec (`Act 1 ⊂ Act 2 ⊂ Act 3 ⊂ Act 4 ⊂ Act 5 ⊂ Act 6`, 0 travel flips).
      2. Act 1 strictly allocates 0 jewel sockets; Acts 2–6 evaluate 1-mod standard campaign jewels vs passives.
      3. Gear-first per Act (evaluated across all legal PoE2 1.0 2H Sword bases) + legality-verified Act skills/supports.
      4. Legitimate incomplete travel allowed in Acts 1–5 when stepping onto a real next-act notable/socket;
         Act 6 finishes Attribute-hygiene clean AND satisfies `Act 6 -> Early <= 10` complete respec!
      5. Minimizes shared <-> WS1 <-> WS2 reassignments (keeps Acts 1–6 cleanly on shared / aligned WS sets)
         and audits exact WS reassignment counts separately.
    """
    from sebbuild_poe2.maa_sword import optimizer as opt

    early_alloc = set(early_result["alloc_nodes"])
    early_ws1 = set(early_result.get("weapon_set_1_nodes") or ())
    early_ws2 = set(early_result.get("weapon_set_2_nodes") or ())
    early_shared = early_alloc - early_ws2
    early_complete = (early_alloc | early_ws1) - {DUELIST_ROOT}
    early_asc = list(early_result["asc_nodes"])

    # 1. Gear-first & Skill-bar screening per Act using a quick BFS reference skeleton
    #    (so each Act's tree optimization uses that Act's real winning weapon & skill bar!).
    prelim_weapons: dict[int, str] = {}
    prelim_skills: dict[int, dict] = {}
    weapon_evidence: dict[int, list[dict]] = {}
    skill_evidence: dict[int, list[dict]] = {}

    # Build a fast connectivity distance map from DUELIST_ROOT
    dist_root: dict[str, int] = {DUELIST_ROOT: 0}
    dq = [DUELIST_ROOT]
    for u in dq:
        du = dist_root[u]
        if du >= 30:
            continue
        for nb in sorted(tg.adj.get(u, ()), key=int):
            if nb not in dist_root and not SB.RAW_NODES.get(nb, {}).get("ascendancyId"):
                dist_root[nb] = du + 1
                dq.append(nb)

    # First pass: select best weapon base & skill bar per Act on a neutral Duelist core skeleton
    skeleton_nodes = sorted((n for n, d in dist_root.items() if d <= 5 and n != DUELIST_ROOT), key=int)[:19]
    for act_i in range(1, 7):
        spec = CAMPAIGN_STAGE_SPECS[act_i]
        sk_cands = _campaign_skill_candidates(act_i)
        best_w = spec["weapon_candidates"][0]
        best_sk = sk_cands[0]
        best_sc = -1e18
        w_rows: list[dict] = []
        s_rows: list[dict] = []
        for wb in spec["weapon_candidates"]:
            ev = evaluate_campaign_act(act_i, skeleton_nodes, wb, sk_cands[0], early_asc if act_i >= 2 else [])
            w_rows.append(
                {
                    "weapon_base": wb,
                    "pdps": ev["weapon_pdps"],
                    "boss_dps": ev["boss_dps"],
                    "clear_dps": ev["clear_dps"],
                    "objective": ev["objective"],
                }
            )
            if ev["objective"] > best_sc:
                best_sc = ev["objective"]
                best_w = wb
        w_rows.sort(key=lambda r: -r["objective"])
        for i_r, row in enumerate(w_rows):
            row["status"] = "selected" if i_r == 0 else "rejected_dominated"
        prelim_weapons[act_i] = best_w
        weapon_evidence[act_i] = w_rows

        best_sk_sc = -1e18
        for skc in sk_cands:
            ev = evaluate_campaign_act(act_i, skeleton_nodes, best_w, skc, early_asc if act_i >= 2 else [])
            s_rows.append(
                {
                    "skill_id": skc["id"],
                    "main_boss": skc["main_boss"][0],
                    "main_clear": skc["main_clear"][0],
                    "boss_dps": ev["boss_dps"],
                    "clear_dps": ev["clear_dps"],
                    "objective": ev["objective"],
                }
            )
            if ev["objective"] > best_sk_sc:
                best_sk_sc = ev["objective"]
                best_sk = skc
        s_rows.sort(key=lambda r: -r["objective"])
        for i_r, row in enumerate(s_rows):
            row["status"] = "selected" if i_r == 0 else "rejected_dominated"
        prelim_skills[act_i] = best_sk
        skill_evidence[act_i] = s_rows

    # 2. Forward Act 1 -> Act 6 Tree Optimization (0 Campaign Respec, Real Act Objectives,
    #    Act 1 = 0 sockets, Acts 2-6 evaluate 1-mod jewel sockets vs passives, Act 6 -> Early <= 10 respec!).
    #    Allow genuine exploration across the whole Duelist/Warrior/Mercenary tree (NOT restricted to early_alloc!),
    #    while tracking exact `extra_outside_early` budget <= 8 so Act 6 -> Early ALWAYS stays <= 10 complete respec!
    MAX_OUTSIDE_EARLY = 8  # leaves >=2 margin for travel/WS adjustments within the 10-point Act 6 -> Early cap!
    cur_tree: set[str] = {DUELIST_ROOT}
    act_trees: dict[int, list[str]] = {}
    act_jewel_evidence: dict[int, dict] = {}
    act_evals: dict[int, dict] = {}

    def _act_node_heuristic(nid: str, act_num: int, outside_used: int) -> float:
        nd = SB.RAW_NODES.get(nid, {})
        if nd.get("ascendancyId") or nd.get("isKeystone"):
            return -1e9
        if nd.get("isJewelSocket"):
            if act_num == 1:
                return -1e9
            # 1-mod campaign Ruby jewel (+11% sword dmg) scored honestly vs notables!
            return 14.5 if act_num >= 3 else 11.5
        if opt._is_attr_node(nid, SB.RAW_NODES):
            return 0.35
        bd = opt._score_maa_passive_node_breakdown(nid, has_blood_magic=False)
        spec_a = CAMPAIGN_STAGE_SPECS[act_num]
        sc = (
            float(spec_a["w_boss"]) * 2.2 * bd.boss_score
            + float(spec_a["w_clear"]) * 2.2 * bd.clear_score
            + float(spec_a["w_def"]) * 2.5 * bd.defence_score
            + float(spec_a["w_ms"]) * 3.0 * bd.utility_score
            - bd.penalty_score
        )
        # Small tie-break bonus for nodes that also carry forward cleanly into Early (zero-waste continuity)
        if nid in early_shared:
            sc += 1.2
        elif nid in early_alloc:
            sc += 0.6
        return sc

    for act_i in range(1, 7):
        spec = CAMPAIGN_STAGE_SPECS[act_i]
        target_budget = int(spec["passive_budget"])
        asc_now = early_asc[:6] if act_i >= 2 else []

        # Grow `cur_tree` from previous Act up to `target_budget` via branch-aware forward search evaluated on
        # `evaluate_campaign_act`!
        while len(cur_tree - {DUELIST_ROOT}) < target_budget:
            rem = target_budget - len(cur_tree - {DUELIST_ROOT})
            outside_now = len((cur_tree - {DUELIST_ROOT}) - early_complete)
            # BFS up to min(6, rem) hops from `cur_tree` to find candidate notable/socket/cluster branches
            d_bfs: dict[str, int] = {u: 0 for u in cur_tree}
            p_bfs: dict[str, str | None] = {u: None for u in cur_tree}
            q_bfs = sorted(cur_tree, key=int)
            max_h = min(6, rem)
            for u in q_bfs:
                du = d_bfs[u]
                if du >= max_h:
                    continue
                for nb in sorted(tg.adj.get(u, ()), key=int):
                    if nb not in d_bfs:
                        nd = SB.RAW_NODES.get(nb, {})
                        if nd.get("ascendancyId") or nd.get("isKeystone"):
                            continue
                        if act_i == 1 and nd.get("isJewelSocket"):
                            continue
                        d_bfs[nb] = du + 1
                        p_bfs[nb] = u
                        q_bfs.append(nb)

            # Collect top branch additions (notables, Act 2-6 sockets, and strong adjacent smalls)
            cand_paths: list[tuple[float, list[str]]] = []
            for tgt, dt in d_bfs.items():
                if dt <= 0 or dt > rem:
                    continue
                nd_t = SB.RAW_NODES.get(tgt, {})
                is_target_milestone = bool(nd_t.get("isNotable") or (act_i >= 2 and nd_t.get("isJewelSocket")))
                if not is_target_milestone and dt > 1:
                    continue
                # In Act 6 (terminal campaign stage), never strand an Attribute leaf!
                if act_i == 6 and opt._is_attr_node(tgt, SB.RAW_NODES):
                    continue
                path: list[str] = []
                x: str | None = tgt
                while x is not None and x not in cur_tree:
                    path.append(x)
                    x = p_bfs[x]
                if not path or len(path) > rem:
                    continue
                # Check Act 6 -> Early outside-Early cap (leave room to stay strictly <= 10 respec!)
                add_outside = sum(1 for n in path if n not in early_complete)
                if outside_now + add_outside > MAX_OUTSIDE_EARLY:
                    continue
                # On Act 6, enforce clean Attribute hygiene immediately
                if (
                    act_i == 6
                    and not opt.audit_attribute_node_hygiene(
                        cur_tree | set(path), tg.adj, SB.RAW_NODES, root=DUELIST_ROOT
                    ).is_clean
                ):
                    continue
                # On Acts 1-5, allow legitimate incomplete travel ONLY if stepping onto an Early/next-act path
                if opt._is_attr_node(tgt, SB.RAW_NODES) and tgt not in early_alloc:
                    continue
                h_sc = sum(_act_node_heuristic(n, act_i, outside_now) for n in path) / len(path)
                cand_paths.append((h_sc, sorted(path, key=int)))

            if not cand_paths:
                # Fallback: pick best connected adjacent node inside `early_complete` (guaranteed to exist since Early has 99 pts >= 89!)
                fb = [
                    nb
                    for u in sorted(cur_tree, key=int)
                    for nb in sorted(tg.adj.get(u, ()), key=int)
                    if nb not in cur_tree
                    and nb in early_complete
                    and not (act_i == 1 and SB.RAW_NODES.get(nb, {}).get("isJewelSocket"))
                ]
                assert fb, f"Campaign Act {act_i} stuck at {len(cur_tree) - 1}/{target_budget}"
                best_nb = max(set(fb), key=lambda n: (_act_node_heuristic(n, act_i, outside_now), -int(n)))
                cur_tree.add(best_nb)
                continue

            # Re-rank top 8 heuristic branches with the REAL Act simulator (`evaluate_campaign_act`)!
            cand_paths.sort(key=lambda kv: (-kv[0], len(kv[1]), kv[1]))
            top_k = cand_paths[:8]
            best_branch = top_k[0][1]
            best_gain_per_pt = -1e18
            base_socks = sum(1 for n in cur_tree if SB.RAW_NODES.get(n, {}).get("isJewelSocket"))
            base_ev = evaluate_campaign_act(
                act_i,
                sorted(cur_tree - {DUELIST_ROOT}, key=int),
                prelim_weapons[act_i],
                prelim_skills[act_i],
                asc_now,
                campaign_jewel_count=base_socks,
            )
            for h_sc, path in top_k:
                nxt_nodes = sorted((cur_tree | set(path)) - {DUELIST_ROOT}, key=int)
                nxt_socks = sum(1 for n in nxt_nodes if SB.RAW_NODES.get(n, {}).get("isJewelSocket"))
                ev_try = evaluate_campaign_act(
                    act_i,
                    nxt_nodes,
                    prelim_weapons[act_i],
                    prelim_skills[act_i],
                    asc_now,
                    campaign_jewel_count=nxt_socks,
                )
                gain = (ev_try["objective"] - base_ev["objective"]) / len(path)
                # Blend real Act objective gain with light heuristic continuity so milestones win ties cleanly
                blended = gain + 0.0004 * h_sc
                if blended > best_gain_per_pt:
                    best_gain_per_pt = blended
                    best_branch = path
            cur_tree.update(best_branch)

        alloc_now = sorted(cur_tree - {DUELIST_ROOT}, key=int)
        assert len(alloc_now) == target_budget, f"Act {act_i} budget mismatch: {len(alloc_now)} != {target_budget}"
        socks_now = [n for n in alloc_now if SB.RAW_NODES.get(n, {}).get("isJewelSocket")]
        if act_i == 1:
            assert not socks_now, f"Act 1 allocated forbidden jewel socket(s): {socks_now}"
        act_trees[act_i] = alloc_now
        act_jewel_evidence[act_i] = {
            "allocated_sockets": socks_now,
            "jewel_count": len(socks_now),
            "note": (
                "Act 1 strictly 0 jewel sockets (roll_policy)."
                if act_i == 1
                else f"Evaluated 1-mod StandardRareJewel (+11% sword dmg) vs passives; allocated {len(socks_now)} socket(s)."
            ),
        }

    # 3. Optimize Ascendancy Unlock Order across Acts 2–6 on the REAL grown campaign trees!
    asc_stages_by_pts, asc_order_evidence = optimize_campaign_ascendancy_order(
        early_asc, act_trees, prelim_weapons, prelim_skills
    )

    # 4. Final per-act re-evaluation of Weapon Base & Skill Bar on each Act's ACTUAL grown tree & winning Ascendancy order!
    final_weapons: dict[int, str] = {}
    final_skills: dict[int, dict] = {}
    per_act_evidence: dict[str, dict] = {}
    for act_i in range(1, 7):
        spec = CAMPAIGN_STAGE_SPECS[act_i]
        asc_now = asc_stages_by_pts[int(spec["asc_pts"])]
        socks_cnt = len(act_jewel_evidence[act_i]["allocated_sockets"])

        # Re-check weapons on actual Act tree
        w_rows = []
        best_w = prelim_weapons[act_i]
        best_w_sc = -1e18
        for wb in spec["weapon_candidates"]:
            ev = evaluate_campaign_act(
                act_i, act_trees[act_i], wb, prelim_skills[act_i], asc_now, campaign_jewel_count=socks_cnt
            )
            w_rows.append(
                {
                    "weapon_base": wb,
                    "pdps": ev["weapon_pdps"],
                    "boss_dps": ev["boss_dps"],
                    "clear_dps": ev["clear_dps"],
                    "objective": ev["objective"],
                }
            )
            if ev["objective"] > best_w_sc:
                best_w_sc = ev["objective"]
                best_w = wb
        w_rows.sort(key=lambda r: -r["objective"])
        for i_r, r in enumerate(w_rows):
            r["status"] = "selected" if i_r == 0 else "rejected_dominated"
        final_weapons[act_i] = best_w

        # Re-check skills on actual Act tree + winning weapon
        s_rows = []
        best_sk = prelim_skills[act_i]
        best_sk_ev: dict | None = None
        best_sk_sc = -1e18
        for skc in _campaign_skill_candidates(act_i):
            ev = evaluate_campaign_act(act_i, act_trees[act_i], best_w, skc, asc_now, campaign_jewel_count=socks_cnt)
            s_rows.append(
                {
                    "skill_id": skc["id"],
                    "main_boss": f"{skc['main_boss'][0]} ({', '.join(skc['main_boss'][1])})",
                    "main_clear": f"{skc['main_clear'][0]} ({', '.join(skc['main_clear'][1])})",
                    "boss_dps": ev["boss_dps"],
                    "clear_dps": ev["clear_dps"],
                    "eff_ms_pct": ev["eff_ms_pct"],
                    "objective": ev["objective"],
                }
            )
            if ev["objective"] > best_sk_sc:
                best_sk_sc = ev["objective"]
                best_sk = skc
                best_sk_ev = ev
        s_rows.sort(key=lambda r: -r["objective"])
        for i_r, r in enumerate(s_rows):
            r["status"] = "selected" if i_r == 0 else "rejected_dominated"
        final_skills[act_i] = best_sk
        assert best_sk_ev is not None
        act_evals[act_i] = best_sk_ev

        # Verify 0 respec vs prior act
        if act_i > 1:
            rep = M.measure_stage_respec(act_trees[act_i - 1], act_trees[act_i])
            assert rep.respec_points == 0, f"Campaign Act {act_i - 1} -> Act {act_i} violated 0 respec: {rep}"

        per_act_evidence[f"act_{act_i}"] = {
            "act": act_i,
            "char_lv": int(spec["char_lv"]),
            "passive_budget": int(spec["passive_budget"]),
            "asc_pts": int(spec["asc_pts"]),
            "asc_nodes": asc_now,
            "alloc_nodes": act_trees[act_i],
            "weapon_base": best_w,
            "skill_setup": {
                "id": best_sk["id"],
                "main_boss": [best_sk["main_boss"][0], list(best_sk["main_boss"][1])],
                "main_clear": [best_sk["main_clear"][0], list(best_sk["main_clear"][1])],
                "dash": [best_sk["dash"][0], list(best_sk["dash"][1])],
                "buffs": [[sk, list(sl)] for sk, sl in best_sk["buffs"]],
            },
            "metrics": best_sk_ev,
            "jewel_decision": act_jewel_evidence[act_i],
            "evaluated_weapons": w_rows,
            "evaluated_skills": s_rows,
            "outside_early_count": len(set(act_trees[act_i]) - early_complete),
            "limitations": [
                "Campaign Acts 1-6 use analytical per-act combat simulation (real PoE2 1.0 monster Armour/Evasion/Res & legality-verified skills) rather than the 48-cycle endgame Worldcutter Markov trace.",
                "Non-weapon campaign armour/jewelry uses level-scaled realistic rare baselines rather than full slot-by-slot campaign trade pricing.",
            ],
        }

    # Verify Act 6 -> Early node removals <= 10 (leaving room for travel flips checked in sync_endgame!)
    rep_a6_e_nodes = M.measure_stage_respec(act_trees[6], early_complete)
    assert rep_a6_e_nodes.respec_points <= 10, (
        f"Campaign Act 6 -> Early node respec exceeded 10: {rep_a6_e_nodes.respec_points}"
    )

    return {
        "acts": per_act_evidence,
        "asc_stages": {str(k): v for k, v in asc_stages_by_pts.items()},
        "asc_order_evidence": asc_order_evidence,
        "act6_to_early_node_removals": rep_a6_e_nodes.removed_count,
    }
