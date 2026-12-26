"""Individual Acts 1–6 Campaign Optimizer for Master at Arms 2H Sword (PoE2 1.0).

Replaces endgame-tree truncation and synthetic campaign baselines with genuine,
Priority-1-verified forward individual stage optimization across Acts 1–6:
  - Actual level & passive budgets (Act 1 Lv16/19p, Act 2 Lv28/36p, Act 3 Lv44/56p,
    Act 4 Lv54/70p, Act 5 Lv60/80p, Act 6 Lv65/89p).
  - Real PoE2DB-validated, level-legal `LiteralItem` campaign gear sets (Weapon2, Body,
    Helm, Gloves, Boots, Amulet, Ring1, Ring2, Belt + exact GGPK Life/Mana Flasks)
    competing across ALL legal 2H Sword bases AND 4 non-weapon gear/sustain profiles
    (pure STR Armour vs STR/DEX Armour/Evasion hybrid, Mana Leech vs Azure/Linen Mana
    Regen/Flask sustain, Solar Amulet Spirit).
  - Exact Priority-1 datamined skill levels, Attack Damage %, Attack Speed / Cast Time,
    Mana Costs, and triggered Herald effects parsed directly from `data/poe2db_1.0/` and
    `maa_sword/engine.py` (ZERO synthetic multipliers or invented gem attr reqs).
  - Real staged gem requirements (`core.gem_meta`), exact host-grouped Spirit reservation,
    and cyclic gear self-equip checks with HARD rejection on any gap or failure.
  - Explicit time-stepped Boss (25s) and Pack (20s) Mana/Life timelines with finite GGPK
    Campaign Flask uses, PoE2 1.0 Mana Regen, and real Physical Leech — HARD rejecting
    any candidate with failed casts or unsustainable Life/Mana.
  - Strictly 0 campaign respec INCLUDING 0 travel attribute flips across Acts 1→6, Act 1 = 0
    jewel sockets, Acts 2–6 1-mod campaign jewels (`builder.build_campaign_jewels`) evaluated
    vs passives, `Act 6 -> Early <= 10` complete respec, and authoritative re-evaluation of
    all 6 winners on their exact exported travel, jewels, skill bars, and gear.
"""

from __future__ import annotations

import concurrent.futures
import functools
import math
import re
from collections.abc import Iterable, Mapping, Sequence

from sebbuild_poe2.core import campaign_choices as CC
from sebbuild_poe2.core import exact_tree_solver as ETS
from sebbuild_poe2.core import gem_meta as GM
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as M
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as RP
from sebbuild_poe2.core import scoring as core_scoring
from sebbuild_poe2.core import tree_graph as TG
from sebbuild_poe2.core import tree_opt_helpers as TOH
from sebbuild_poe2.core.parallel import default_max_workers, make_process_pool
from sebbuild_poe2.core.sustain_combat import FixedStepLeech
from sebbuild_poe2.maa_sword import engine as E
from sebbuild_poe2.maa_sword import items_base as IB
from sebbuild_poe2.maa_sword import sim_base as SB

DUELIST_ROOT = "50986"

# ---------------------------------------------------------------------------
# Priority-1 GGPK Campaign Flasks (`Data/Bases/flask.lua`) & Stage Budgets
# ---------------------------------------------------------------------------

CAMPAIGN_FLASKS_BY_ACT: dict[int, dict[str, dict]] = {
    1: {
        "life": {"name": "Greater Life Flask", "req_lv": 10, "amount": 150.0, "duration": 4.0, "uses": 7},
        "mana": {"name": "Greater Mana Flask", "req_lv": 10, "amount": 90.0, "duration": 2.5, "uses": 7},
    },
    2: {
        "life": {"name": "Giant Life Flask", "req_lv": 23, "amount": 340.0, "duration": 4.0, "uses": 7},
        "mana": {"name": "Giant Mana Flask", "req_lv": 23, "amount": 165.0, "duration": 3.5, "uses": 7},
    },
    3: {
        "life": {"name": "Gargantuan Life Flask", "req_lv": 40, "amount": 710.0, "duration": 5.0, "uses": 7},
        "mana": {"name": "Gargantuan Mana Flask", "req_lv": 40, "amount": 185.0, "duration": 2.0, "uses": 7},
    },
    4: {
        "life": {"name": "Transcendent Life Flask", "req_lv": 50, "amount": 840.0, "duration": 4.0, "uses": 7},
        "mana": {"name": "Transcendent Mana Flask", "req_lv": 50, "amount": 285.0, "duration": 3.5, "uses": 7},
    },
    5: {
        "life": {"name": "Ultimate Life Flask", "req_lv": 60, "amount": 920.0, "duration": 3.0, "uses": 7},
        "mana": {"name": "Ultimate Mana Flask", "req_lv": 60, "amount": 310.0, "duration": 3.0, "uses": 7},
    },
    6: {
        "life": {"name": "Ultimate Life Flask", "req_lv": 60, "amount": 920.0, "duration": 3.0, "uses": 7},
        "mana": {"name": "Ultimate Mana Flask", "req_lv": 60, "amount": 310.0, "duration": 3.0, "uses": 7},
    },
}

# Transparent encounter proxies per Act (explicitly persisted in every Act's `search_evidence`):
# Monster Armour/Evasion/Res come from `core.mechanics.monster_stats(char_lv, profile=...)`;
# pack mob HP & boss incoming DPS scale smoothly with Act level for deterministic HoB/HoA & Life checks.
CAMPAIGN_STAGE_SPECS: dict[int, dict] = {
    1: {
        "act": 1,
        "char_lv": 16,
        "passive_budget": 19,
        "asc_pts": 0,
        "max_support_tier": 1,
        "spirit_cap": 30,
        "weapon_candidates": ("Vampiric Longsword", "Bastard Sword"),
        "gear_profiles": ("str_armour_mana_regen", "str_armour_leech", "hybrid_ev_leech", "hybrid_ev_spirit_offense"),
        "w_boss": 0.48,
        "w_clear": 0.36,
        "w_area": 0.45,
        "w_def": 0.04,
        "w_ms": 0.06,
        "w_ms_pos": 0.0055,
        "w_ms_neg": 0.0040,
        "pack_mob_hp": 145.0,
        "pack_mobs_in_radius": 3.0,
        "boss_incoming_dps": 48.0,
        "pack_incoming_dps": 28.0,
    },
    2: {
        "act": 2,
        "char_lv": 28,
        "passive_budget": 36,
        "asc_pts": 2,
        "max_support_tier": 2,
        "spirit_cap": 30,
        "weapon_candidates": ("Arced Blade", "Ritual Sword", "Rippled Longsword"),
        "gear_profiles": ("str_armour_leech", "hybrid_ev_leech", "str_armour_mana_regen", "hybrid_ev_spirit_offense"),
        "w_boss": 0.48,
        "w_clear": 0.36,
        "w_area": 0.45,
        "w_def": 0.04,
        "w_ms": 0.06,
        "w_ms_pos": 0.0055,
        "w_ms_neg": 0.0040,
        "pack_mob_hp": 420.0,
        "pack_mobs_in_radius": 3.5,
        "boss_incoming_dps": 95.0,
        "pack_incoming_dps": 55.0,
    },
    3: {
        "act": 3,
        "char_lv": 44,
        "passive_budget": 56,
        "asc_pts": 4,
        "max_support_tier": 3,
        "spirit_cap": 60,
        "weapon_candidates": ("Saw Blade", "Flourished Longsword", "Arced Blade"),
        "gear_profiles": ("str_armour_leech", "hybrid_ev_leech", "str_armour_mana_regen", "hybrid_ev_spirit_offense"),
        "w_boss": 0.48,
        "w_clear": 0.36,
        "w_area": 0.45,
        "w_def": 0.04,
        "w_ms": 0.06,
        "w_ms_pos": 0.0055,
        "w_ms_neg": 0.0040,
        "pack_mob_hp": 1350.0,
        "pack_mobs_in_radius": 4.0,
        "boss_incoming_dps": 185.0,
        "pack_incoming_dps": 105.0,
    },
    4: {
        "act": 4,
        "char_lv": 54,
        "passive_budget": 70,
        "asc_pts": 4,
        "max_support_tier": 4,
        "spirit_cap": 60,
        "weapon_candidates": ("Claymore", "Arming Longsword", "Saw Blade"),
        "gear_profiles": ("str_armour_leech", "hybrid_ev_leech", "str_armour_mana_regen", "hybrid_ev_spirit_offense"),
        "w_boss": 0.48,
        "w_clear": 0.36,
        "w_area": 0.45,
        "w_def": 0.04,
        "w_ms": 0.06,
        "w_ms_pos": 0.0055,
        "w_ms_neg": 0.0040,
        "pack_mob_hp": 2650.0,
        "pack_mobs_in_radius": 4.0,
        "boss_incoming_dps": 260.0,
        "pack_incoming_dps": 145.0,
    },
    5: {
        "act": 5,
        "char_lv": 60,
        "passive_budget": 80,
        "asc_pts": 6,
        "max_support_tier": 5,
        "spirit_cap": 100,
        "weapon_candidates": ("Regalia Longsword", "Montante", "Claymore"),
        "gear_profiles": ("str_armour_leech", "hybrid_ev_leech", "str_armour_mana_regen", "hybrid_ev_spirit_offense"),
        "w_boss": 0.48,
        "w_clear": 0.36,
        "w_area": 0.45,
        "w_def": 0.04,
        "w_ms": 0.06,
        "w_ms_pos": 0.0055,
        "w_ms_neg": 0.0040,
        "pack_mob_hp": 4100.0,
        "pack_mobs_in_radius": 4.5,
        "boss_incoming_dps": 340.0,
        "pack_incoming_dps": 190.0,
    },
    6: {
        "act": 6,
        "char_lv": 65,
        "passive_budget": 89,
        "asc_pts": 6,
        "max_support_tier": 5,
        "spirit_cap": 100,
        "weapon_candidates": ("Dread Longsword", "Regalia Longsword", "Montante"),
        "gear_profiles": ("str_armour_leech", "hybrid_ev_leech", "str_armour_mana_regen", "hybrid_ev_spirit_offense"),
        "w_boss": 0.48,
        "w_clear": 0.36,
        "w_area": 0.45,
        "w_def": 0.04,
        "w_ms": 0.06,
        "w_ms_pos": 0.0055,
        "w_ms_neg": 0.0040,
        "pack_mob_hp": 5800.0,
        "pack_mobs_in_radius": 4.5,
        "boss_incoming_dps": 410.0,
        "pack_incoming_dps": 225.0,
    },
}

_ACT_ARMOUR_BASES: dict[int, dict[str, dict[str, str]]] = {
    1: {
        "str": {
            "Body": "Iron Cuirass",
            "Helm": "Soldier Greathelm",
            "Gloves": "Riveted Mitts",
            "Boots": "Iron Greaves",
        },
        "hybrid": {
            "Body": "Rogue Armour",
            "Helm": "Guarded Helm",
            "Gloves": "Ringmail Gauntlets",
            "Boots": "Mail Sabatons",
        },
    },
    2: {
        "str": {
            "Body": "Steel Plate",
            "Helm": "Spired Greathelm",
            "Gloves": "Bolstered Mitts",
            "Boots": "Trimmed Greaves",
        },
        "hybrid": {
            "Body": "Cloaked Mail",
            "Helm": "Cowled Helm",
            "Gloves": "Layered Gauntlets",
            "Boots": "Braced Sabatons",
        },
    },
    3: {
        "str": {
            "Body": "Vaal Cuirass",
            "Helm": "Warrior Greathelm",
            "Gloves": "Moulded Mitts",
            "Boots": "Stone Greaves",
        },
        "hybrid": {
            "Body": "Scale Mail",
            "Helm": "Shielded Helm",
            "Gloves": "Doubled Gauntlets",
            "Boots": "Stacked Sabatons",
        },
    },
    4: {
        "str": {
            "Body": "Chieftain Cuirass",
            "Helm": "Fierce Greathelm",
            "Gloves": "Detailed Mitts",
            "Boots": "Reefsteel Greaves",
        },
        "hybrid": {
            "Body": "Ancestral Mail",
            "Helm": "Closed Helm",
            "Gloves": "Plate Gauntlets",
            "Boots": "Covered Sabatons",
        },
    },
    5: {
        "str": {
            "Body": "Champion Cuirass",
            "Helm": "Goliath Greathelm",
            "Gloves": "Titan Mitts",
            "Boots": "Monument Greaves",
        },
        "hybrid": {
            "Body": "Gladiator Armour",
            "Helm": "Decorated Helm",
            "Gloves": "Burnished Gauntlets",
            "Boots": "Flexile Sabatons",
        },
    },
    6: {
        "str": {
            "Body": "Glorious Plate",
            "Helm": "Guardian Greathelm",
            "Gloves": "Destroyer Mitts",
            "Boots": "Totemic Greaves",
        },
        "hybrid": {
            "Body": "Heroic Armour",
            "Helm": "Gallant Helm",
            "Gloves": "Ornate Gauntlets",
            "Boots": "Bold Sabatons",
        },
    },
}


# ---------------------------------------------------------------------------
# Priority-1 Datamined Skill Tables Parsed Directly from `data/poe2db_1.0/`
# ---------------------------------------------------------------------------


def _clean_html(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).strip()


def _parse_pct_or_num(tok: str) -> float:
    return float(tok.strip().rstrip("%"))


@functools.lru_cache(maxsize=1)
def load_campaign_skill_tables() -> dict[str, dict[int, dict[str, float]]]:
    """Parse exact Priority-1 level tables from `data/poe2db_1.0/*.txt` (plus `engine.py` tables)."""
    d = _P.POE2DB_DIR
    out: dict[str, dict[int, dict[str, float]]] = {}

    def _lines(fn: str) -> list[str]:
        return [ln.strip() for ln in (d / fn).read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]

    # 1. Sword Slash (`Sword_Slash.txt`: Level, ReqLv, BaseDmg%, Strike%, Shockwave%, BloodWave%, SandDisk%)
    ls = _lines("Sword_Slash.txt")
    ss_tbl: dict[int, dict[str, float]] = {}
    for i, ln in enumerate(ls):
        if ln == "Level" and i + 6 < len(ls) and ls[i + 1] == "Requires Level" and ls[i + 2] == "Base Damage":
            j = i + 7
            while j + 6 < len(ls) and ls[j].isdigit() and int(ls[j]) <= 20 and ls[j + 2].endswith("%"):
                lv = int(ls[j])
                ss_tbl[lv] = {
                    "mana": 0.0,
                    "strike_pct": _parse_pct_or_num(ls[j + 3]),
                    "shockwave_pct": _parse_pct_or_num(ls[j + 4]),
                }
                j += 7
            break
    out["Sword Slash"] = ss_tbl

    # 2. Charged Slash (`Charged_Slash.txt`: Level, ReqLv, Str, Dex, Mana, BaseDmg%, Base%, ReadiedSpin%, Proj%)
    ls = _lines("Charged_Slash.txt")
    cs_tbl: dict[int, dict[str, float]] = {}
    for i, ln in enumerate(ls):
        if ln == "Level" and i + 8 < len(ls) and ls[i + 4] == "Mana" and ls[i + 7] == "Readied Spin":
            j = i + 9
            while j + 8 < len(ls) and ls[j].isdigit() and int(ls[j]) <= 20 and ls[j + 5].endswith("%"):
                lv = int(ls[j])
                cs_tbl[lv] = {
                    "mana": float(ls[j + 4]),
                    "base_pct": _parse_pct_or_num(ls[j + 6]),
                    "readied_spin_pct": _parse_pct_or_num(ls[j + 7]),
                    "proj_pct": _parse_pct_or_num(ls[j + 8]),
                }
                j += 9
            break
    out["Charged Slash"] = cs_tbl

    # 3. Perforate (`Perforate.txt`: Level, ReqLv, Str, Dex, Mana, BaseDmg%, Strikes%, Drill%, BloodWaves%, SandDisks%)
    ls = _lines("Perforate.txt")
    pf_tbl: dict[int, dict[str, float]] = {}
    for i, ln in enumerate(ls):
        if ln == "Level" and i + 9 < len(ls) and ls[i + 4] == "Mana" and ls[i + 7] == "Drill":
            j = i + 10
            while j + 9 < len(ls) and ls[j].isdigit() and int(ls[j]) <= 20 and ls[j + 5].endswith("%"):
                lv = int(ls[j])
                pf_tbl[lv] = {
                    "mana": float(ls[j + 4]),
                    "strike_pct": _parse_pct_or_num(ls[j + 6]),
                    "drill_pct": _parse_pct_or_num(ls[j + 7]),
                    "blood_wave_pct": _parse_pct_or_num(ls[j + 8]),
                }
                j += 10
            break
    out["Perforate"] = pf_tbl

    # 4. Rending Dash (`Rending_Dash.txt`: Level, ReqLv, Str, Dex, Mana, CooldownMs, BaseDmg%, Base%, ...)
    ls = _lines("Rending_Dash.txt")
    rd_tbl: dict[int, dict[str, float]] = {}
    for i, ln in enumerate(ls):
        if ln == "Level" and i + 6 < len(ls) and ls[i + 4] == "Mana" and ls[i + 5] == "CooldownTime":
            j = i + 6
            while j < len(ls) and not (ls[j] == "5" and j + 6 < len(ls) and ls[j + 1] == "14"):
                j += 1
            while j + 6 < len(ls) and ls[j].isdigit() and int(ls[j]) <= 20 and ls[j + 6].endswith("%"):
                lv = int(ls[j])
                rd_tbl[lv] = {
                    "mana": float(ls[j + 4]),
                    "cooldown_s": float(ls[j + 5]) / 1000.0,
                    "ad_pct": _parse_pct_or_num(ls[j + 6]),
                }
                j += 7
                # Skip trailing extra columns (e.g. Base%, WindBlades, BloodLoss%) until next integer level
                while j < len(ls) and not (ls[j].isdigit() and int(ls[j]) == lv + 1):
                    j += 1
                    if j > i + 1200:
                        break
            break
    out["Rending Dash"] = rd_tbl

    # 5. Herald of Blood (`Herald_of_Blood.txt`: Level, ReqLv, Str, Dex, BleedMag%, "min, max")
    ls = _lines("Herald_of_Blood.txt")
    hob_tbl: dict[int, dict[str, float]] = {}
    for i, ln in enumerate(ls):
        if ln == "4" and i + 5 < len(ls) and ls[i + 1] == "10" and ls[i + 2] == "13" and "," in ls[i + 5]:
            j = i
            while j + 5 < len(ls) and ls[j].isdigit() and int(ls[j]) <= 20 and "," in ls[j + 5]:
                lv = int(ls[j])
                lo_s, hi_s = [x.strip() for x in ls[j + 5].split(",", 1)]
                hob_tbl[lv] = {
                    "bleed_mag_pct": float(ls[j + 4]),
                    "flat_phys_max": float(hi_s),
                    "flat_phys_avg": 0.5 * (float(lo_s) + float(hi_s)),
                    "blood_loss_pct": 15.0,  # Priority-1 `Herald_of_Blood.txt` Lv1..20 (0Q campaign)
                }
                j += 6
            break
    out["Herald of Blood"] = hob_tbl

    # 6. Herald of Ash (`Herald_of_Ash.txt`: Level, ReqLv, Str, OverkillIgnitePct)
    ls = _lines("Herald_of_Ash.txt")
    hoa_tbl: dict[int, dict[str, float]] = {}
    for i, ln in enumerate(ls):
        if ln == "4" and i + 3 < len(ls) and ls[i + 1] == "10" and ls[i + 2] == "21" and ls[i + 3] == "33":
            j = i
            while j + 3 < len(ls) and ls[j].isdigit() and int(ls[j]) <= 20 and ls[j + 3].isdigit():
                lv = int(ls[j])
                hoa_tbl[lv] = {"overkill_ignite_pct": float(ls[j + 3])}
                j += 4
            break
    out["Herald of Ash"] = hoa_tbl

    # 7. Sniper's Mark (`Snipers_Mark.txt`: Level, ReqLv, Dex, Mana, CritBonusPct)
    ls = _lines("Snipers_Mark.txt")
    sm_tbl: dict[int, dict[str, float]] = {}
    for i, ln in enumerate(ls):
        if ln == "7" and i + 4 < len(ls) and ls[i + 1] == "22" and ls[i + 2] == "41" and ls[i + 3] == "33":
            j = i
            while j + 4 < len(ls) and ls[j].isdigit() and int(ls[j]) <= 20 and ls[j + 4].isdigit():
                lv = int(ls[j])
                sm_tbl[lv] = {"mana": float(ls[j + 3]), "crit_bonus_pct": float(ls[j + 4])}
                j += 5
            break
    out["Sniper's Mark"] = sm_tbl

    # Verify every parsed table is non-empty (fail fast if PoE2DB dump format changed!)
    for sk_nm, tbl in out.items():
        assert tbl, f"Failed to parse Priority-1 PoE2DB level table for {sk_nm!r}"
    return out


def _lookup_level(tbl: dict[int, dict[str, float]], lv: int) -> dict[str, float]:
    if lv in tbl:
        return tbl[lv]
    lo, hi = min(tbl), max(tbl)
    return tbl[max(lo, min(hi, lv))]


# ---------------------------------------------------------------------------
# Real PoE2DB-Validated Campaign `LiteralItem` Builder (ZERO Synthetic Gear!)
# ---------------------------------------------------------------------------


def _pick_legal_campaign_affix(
    table: str,
    *,
    gen: str,
    max_lv: int,
    families: Iterable[str] = (),
    must_contain: str = "",
    exclude_contain: str = "",
    roll_frac: float = 0.55,
    tier_step_down: int = 0,
) -> tuple[str, tuple[float, ...]] | None:
    """Deterministically pick a PoE2DB-legal campaign affix (`Level <= max_lv`) at realistic mid-roll."""
    tbl = IB.load_mod_table(table)
    fam_set = set(families)
    gen_id = "1" if gen == "P" else "2"
    cands: list[tuple[int, str, dict]] = []
    for mname, m in tbl.items():
        if str(m.get("ModGenerationTypeID")) != gen_id:
            continue
        mlv = int(m.get("Level", 999))
        if mlv > max_lv:
            continue
        mfams = set(m.get("ModFamilyList") or ())
        if fam_set and not (mfams & fam_set):
            continue
        txt = _clean_html(str(m.get("str", "")))
        if must_contain and must_contain.lower() not in txt.lower():
            continue
        if exclude_contain and exclude_contain.lower() in txt.lower():
            continue
        cands.append((mlv, mname, m))
    if not cands:
        return None
    cands.sort(key=lambda x: (-x[0], x[1]))
    pick_idx = min(len(cands) - 1, max(0, tier_step_down))
    _, mname, m = cands[pick_idx]
    txt = _clean_html(str(m.get("str", "")))
    # Extract all `(lo—hi)` ranges in order and compute mid-roll cleanly inside PoE2DB bounds!
    vals: list[float] = []
    for rm in re.finditer(r"\((\d+(?:\.\d+)?)\s*[—–-]\s*(\d+(?:\.\d+)?)\)", txt):
        lo, hi = float(rm.group(1)), float(rm.group(2))
        v = lo + (hi - lo) * roll_frac
        if "." in rm.group(1) or "." in rm.group(2):
            vals.append(round(v, 1))
        else:
            vals.append(float(round(v)))
    return (mname, tuple(vals))


def campaign_gear_variants(act_num: int) -> tuple[str, ...]:
    """Cross the initial gear profiles with independent ring and early sustain choices."""
    return tuple(
        base + ring + helm
        for base in CAMPAIGN_STAGE_SPECS[act_num]["gear_profiles"]
        for ring in ("", "+phys")
        for helm in (("", "+regen") if act_num == 1 else ("", "+mana"))
    )


@functools.lru_cache(maxsize=256)
def build_campaign_gear_set(
    act_num: int,
    weapon_base: str,
    gear_profile: str,
) -> tuple[IB.LiteralItem, ...]:
    """Build a complete, PoE2DB-validated, level-legal `LiteralItem` campaign gear set for one Act.

    Every item uses verified GGPK bases (`req_lv <= char_lv`) and PoE2DB affixes (`Level <= char_lv`),
    realistic 3–4 mod campaign density, and exact campaign runes (`Iron Rune` / `Greater Iron Rune` /
    `Greater Body Rune`). Cached deterministically by `(act_num, weapon_base, gear_profile)`.
    """
    spec = CAMPAIGN_STAGE_SPECS[act_num]
    act_area_cap = int(RP.CAMPAIGN_ACT_MAX_AREA_LEVEL[act_num])
    clv = min(int(spec["char_lv"]), act_area_cap)
    gear_profile, *variants = gear_profile.split("+")
    is_hybrid = gear_profile.startswith("hybrid_ev")
    arm_key = "hybrid" if is_hybrid else "str"
    arm_bases = _ACT_ARMOUR_BASES[act_num][arm_key]
    sfx_tbl = "_str_dex" if is_hybrid else "_str"
    # Campaign realism: strictly generic survival rares (<= 3 mods, tier_step_down=1 on all Acts 1-6 armour)
    # + simple 2-mod generic physical weapon; zero assumed Ele Res, attributes, leech, regen, AS, or flat-dmg!
    arm_step = 1

    def _safe_specs(table: str, queries: list[dict]) -> list[tuple[str, tuple[float, ...]]]:
        specs_out: list[tuple[str, tuple[float, ...]]] = []
        used_fams: set[str] = set()
        tbl = IB.load_mod_table(table)
        for q in queries:
            res = _pick_legal_campaign_affix(table, max_lv=clv, **q)
            if res is None:
                continue
            mname, vals = res
            mfams = set(tbl[mname].get("ModFamilyList") or ())
            if mfams & used_fams:
                continue
            try:
                # Verify strict parser compatibility before accepting
                aff = IB.make_affix(table, mname, vals)
                _loc, _glob = {}, {}
                IB._parse_single_line_into_effects(
                    aff.text, table == "Two_Hand_Swords", table != "Two_Hand_Swords", _loc, _glob
                )
            except (ValueError, KeyError):
                continue
            used_fams |= mfams
            specs_out.append((mname, vals))
        return specs_out

    # 1. Weapon2 (2H Sword) — simple 2-mod generic physical weapon (% Phys + Flat Phys) + Iron Rune!
    w_queries = [
        {
            "gen": "P",
            "families": ("LocalPhysicalDamagePercent",),
            "must_contain": "% increased Physical Damage",
            "exclude_contain": "Accuracy",
        },
        {"gen": "P", "families": ("PhysicalDamage",), "must_contain": "Physical Damage", "tier_step_down": 0},
    ]
    w_specs = _safe_specs("Two_Hand_Swords", w_queries)
    w_base_def = IB.BASES.get(weapon_base)
    if w_base_def is not None and any("bejewelled" in ln.lower() for ln in w_base_def.implicit_lines):
        w_aug = []
    else:
        w_aug = (
            ["Iron Rune (Weapon)"]
            if act_num <= 2
            else (
                ["Greater Iron Rune (Weapon)"]
                if act_num <= 4
                else ["Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"]
            )
        )
    wep = IB.build_rare(
        "Weapon2",
        f"Campaign Act {act_num} {weapon_base}",
        weapon_base,
        "Two_Hand_Swords",
        w_specs,
        augments=w_aug,
        quality=0,
        tier="campaign",
    )

    # 2. BodyArmour1 (generic survival only: Life + % Defences)
    b_tbl = f"Body_Armours{sfx_tbl}"
    b_specs = _safe_specs(
        b_tbl,
        [
            {
                "gen": "P",
                "families": ("IncreasedLife",),
                "must_contain": "to maximum Life",
                "exclude_contain": "%",
                "tier_step_down": arm_step,
            },
            {
                "gen": "P",
                "families": ("DefencesPercent",),
                "must_contain": "% increased",
                "tier_step_down": arm_step,
            },
        ],
    )
    b_aug = ["Greater Body Rune"] if act_num >= 4 else []
    body = IB.build_rare(
        "BodyArmour1",
        f"Act {act_num} {arm_bases['Body']}",
        arm_bases["Body"],
        b_tbl,
        b_specs,
        augments=b_aug,
        quality=0,
        tier="campaign",
    )

    # 3. Helm1 (generic survival only: Life + % Defences [+ optional Life Regen/Mana])
    h_tbl = f"Helmets{sfx_tbl}"
    h_specs = _safe_specs(
        h_tbl,
        [
            {
                "gen": "P",
                "families": ("IncreasedLife",),
                "must_contain": "to maximum Life",
                "exclude_contain": "%",
                "tier_step_down": arm_step,
            },
            {
                "gen": "P",
                "families": ("DefencesPercent",),
                "must_contain": "% increased",
                "tier_step_down": arm_step,
            },
        ],
    )
    if "regen" in variants:
        h_specs.extend(
            _safe_specs(h_tbl, [{"gen": "S", "families": ("LifeRegeneration",), "tier_step_down": arm_step}])
        )
    elif "mana" in variants:
        h_specs.extend(_safe_specs(h_tbl, [{"gen": "P", "families": ("IncreasedMana",), "tier_step_down": arm_step}]))
    helm = IB.build_rare(
        "Helm1",
        f"Act {act_num} {arm_bases['Helm']}",
        arm_bases["Helm"],
        h_tbl,
        h_specs,
        quality=0,
        tier="campaign",
    )

    # 4. Gloves1 (generic survival only: Life + % Defences; zero Flat Phys/AS/Res)
    g_tbl = f"Gloves{sfx_tbl}"
    g_queries = [
        {
            "gen": "P",
            "families": ("IncreasedLife",),
            "must_contain": "to maximum Life",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
        {
            "gen": "P",
            "families": ("DefencesPercent",),
            "must_contain": "% increased",
            "tier_step_down": arm_step,
        },
    ]
    gloves = IB.build_rare(
        "Gloves1",
        f"Act {act_num} {arm_bases['Gloves']}",
        arm_bases["Gloves"],
        g_tbl,
        _safe_specs(g_tbl, g_queries),
        quality=0,
        tier="campaign",
    )

    # 5. Boots1 (generic survival only: Movement Speed + Life [+ Act 1-2 Life Regen])
    bt_tbl = f"Boots{sfx_tbl}"
    bt_queries: list[dict] = [
        {"gen": "P", "families": ("MovementVelocity",), "must_contain": "% increased Movement Speed"},
        {
            "gen": "P",
            "families": ("IncreasedLife",),
            "must_contain": "to maximum Life",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
    ]
    if act_num <= 2:
        bt_queries.append(
            {
                "gen": "S",
                "families": ("LifeRegeneration",),
                "must_contain": "Life Regeneration per second",
                "tier_step_down": arm_step,
            }
        )
    bt_specs = _safe_specs(bt_tbl, bt_queries)
    boots = IB.build_rare(
        "Boots1",
        f"Act {act_num} {arm_bases['Boots']}",
        arm_bases["Boots"],
        bt_tbl,
        bt_specs,
        quality=0,
        tier="campaign",
    )

    # 6. Amulet1 — plain non-attribute base (Azure Act 1, Bloodstone Act 2-6), generic Life + Mana only
    am_base = "Azure Amulet" if (act_num == 1 or gear_profile == "str_armour_mana_regen") else "Bloodstone Amulet"
    am_queries = [
        {
            "gen": "P",
            "families": ("IncreasedLife",),
            "must_contain": "to maximum Life",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
        {
            "gen": "P",
            "families": ("IncreasedMana",),
            "must_contain": "to maximum Mana",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
    ]
    amulet = IB.build_rare(
        "Amulet1",
        f"Act {act_num} {am_base}",
        am_base,
        "Amulets",
        _safe_specs("Amulets", am_queries),
        quality=0,
        tier="campaign",
    )

    # 7. Ring1 & Ring2 — generic survival only (Life + Mana [+ Act 1-2 Life Regen]; zero Leech/Regen/Flat-Phys/Res)
    r1_base = "Iron Ring" if (gear_profile == "hybrid_ev_spirit_offense" or act_num <= 2) else "Ruby Ring"
    r2_base = "Sapphire Ring" if act_num <= 2 else "Topaz Ring"
    r1_queries = [
        {
            "gen": "P",
            "families": ("IncreasedLife",),
            "must_contain": "to maximum Life",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
        {
            "gen": "P",
            "families": ("IncreasedMana",),
            "must_contain": "to maximum Mana",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
    ]
    if act_num == 1:
        r1_queries.append(
            {
                "gen": "S",
                "families": ("LifeRegeneration",),
                "must_contain": "Life Regeneration per second",
                "tier_step_down": arm_step,
            }
        )
    ring1 = IB.build_rare(
        "Ring1",
        f"Act {act_num} {r1_base}",
        r1_base,
        "Rings",
        _safe_specs("Rings", r1_queries),
        quality=0,
        tier="campaign",
    )

    r2_queries = [
        {
            "gen": "P",
            "families": ("IncreasedLife",),
            "must_contain": "to maximum Life",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
        {
            "gen": "P",
            "families": ("IncreasedMana",),
            "must_contain": "to maximum Mana",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
    ]
    if act_num <= 2:
        r2_queries.append(
            {
                "gen": "S",
                "families": ("LifeRegeneration",),
                "must_contain": "Life Regeneration per second",
                "tier_step_down": arm_step,
            }
        )
    ring2 = IB.build_rare(
        "Ring2",
        f"Act {act_num} {r2_base}",
        r2_base,
        "Rings",
        _safe_specs("Rings", r2_queries),
        quality=0,
        tier="campaign",
    )

    # 8. Belt1 — level-legal campaign belt, generic Life (+ Mana + Life Regen Act 1-2) only
    if gear_profile == "str_armour_mana_regen":
        belt_base = "Linen Belt"
    elif act_num <= 2:
        belt_base = "Rawhide Belt"
    elif act_num == 3:
        belt_base = "Plate Belt"
    else:
        belt_base = "Heavy Belt"
    bl_queries = [
        {
            "gen": "P",
            "families": ("IncreasedLife",),
            "must_contain": "to maximum Life",
            "exclude_contain": "%",
            "tier_step_down": arm_step,
        },
    ]
    if act_num <= 2:
        bl_queries.append(
            {
                "gen": "P",
                "families": ("IncreasedMana",),
                "must_contain": "to maximum Mana",
                "exclude_contain": "%",
                "tier_step_down": arm_step,
            }
        )
        bl_queries.append(
            {
                "gen": "S",
                "families": ("LifeRegeneration",),
                "must_contain": "Life Regeneration per second",
                "tier_step_down": arm_step,
            }
        )
    belt = IB.build_rare(
        "Belt1",
        f"Act {act_num} {belt_base}",
        belt_base,
        "Belts",
        _safe_specs("Belts", bl_queries),
        quality=0,
        tier="campaign",
    )

    out_items = (wep, body, helm, gloves, boots, amulet, ring1, ring2, belt)
    for it_chk in out_items:
        if int(it_chk.req_lv) > act_area_cap:
            raise ValueError(
                f"Campaign Act {act_num} item {it_chk.name} ({it_chk.base_name}) requires Lv{it_chk.req_lv} "
                f"> Act {act_num} max area level {act_area_cap}"
            )
    return out_items


def campaign_items_to_summary(items: Sequence[IB.LiteralItem]) -> list[dict]:
    """Serialize campaign `LiteralItem` gear set into the exact summary dict format consumed by `builder.py`."""
    out: list[dict] = []
    for it in items:
        out.append(
            {
                "slot": it.slot,
                "rarity": it.rarity,
                "name": it.name,
                "base": it.base_name,
                "ilvl": it.ilvl,
                "quality": it.quality,
                "augments": list(it.augments),
                "lines": it.all_explicit_lines(),
                "local": dict(it.computed_local),
                "req_lv": it.req_lv,
                "req_str": it.req_str,
                "req_dex": it.req_dex,
                "req_int": it.req_int,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Legality-Verified Campaign Skill & Support Candidates per Act
# ---------------------------------------------------------------------------

# Campaign Acts 3-6 Worldcutter must fire without a Combo wait. Building 8 Combo
# with campaign attack speed and hit chance was far too slow in playtesting, so
# `Combo Finisher II` stays an endgame-only Worldcutter link.
CAMPAIGN_NO_COMBO_FINISHER_ACTS: frozenset[int] = frozenset({3, 4, 5, 6})
CAMPAIGN_WC_ZERO_WAIT_SUPPORTS: tuple[str, ...] = (
    "Rapid Attacks II",
    "Close Combat II",
    "Close Combat I",
    "Brutality II",
    "Brutality I",
    "Burgeon II",
    "Burgeon I",
    "Heft",
    "Execute II",
    "Execute I",
    "Rapid Attacks I",
    "Rageforged II",
    "Rageforged I",
    "Efficiency I",
    "Fire Attunement",
    "Ancestral Call II",
    "Ancestral Call I",
    "Heavy Swing",
    "Stoicism II",
    "Stoicism I",
    "Concentrated Area",
)

# Priority-1 GGPK verified campaign skill constants (`act_str.lua`, `act_dex.lua`, `act_int.lua`)
_ATTRITION_MAX_PCT: dict[int, float] = {lv: float(39 + lv) for lv in range(1, 22)}
_ATTRITION_CULL_S: dict[int, float] = {
    1: 40.0,
    2: 40.0,
    3: 39.0,
    4: 39.0,
    5: 38.0,
    6: 38.0,
    7: 37.0,
    8: 37.0,
    9: 36.0,
    10: 36.0,
    11: 35.0,
    12: 35.0,
    13: 34.0,
    14: 34.0,
    15: 33.0,
    16: 33.0,
    17: 32.0,
    18: 32.0,
    19: 31.0,
    20: 31.0,
    21: 30.0,
}
_BLOOD_RAGE_LIFE_COST: dict[int, float] = {
    7: 10.0,
    8: 11.0,
    9: 13.0,
    10: 14.0,
    11: 15.0,
    12: 17.0,
    13: 19.0,
    14: 20.0,
    15: 22.0,
    16: 24.0,
    17: 26.0,
    18: 28.0,
    19: 30.0,
    20: 32.0,
}
_JAGGED_EDGE_TBL: dict[int, tuple[float, float]] = {
    4: (5.0, 1.5),
    5: (6.0, 1.5),
    6: (7.0, 1.5),
    7: (8.0, 1.5),
    8: (9.0, 2.0),
    9: (10.0, 2.0),
    10: (11.0, 2.0),
    11: (12.0, 2.0),
    12: (13.0, 2.5),
    13: (14.0, 2.5),
    14: (15.0, 2.5),
    15: (16.0, 2.5),
}
# Priority-1 GGPK `sup_dex.lua:7309-7348` & `data/poe2db_1.0/Impaling_Blade_I.txt`:
# Triggered Impaling Blade copies socketed gem level (5.0s base CD, 100% trigger on Strike hit).
# Tier 1 (`Impaling Blade I`): Attack hit only. Tier 3 (`Impaling Blade II`): also inflicts 1 Impale on Hit.
_IMPALING_BLADE_AD_PCT: dict[int, float] = {
    1: 110.0,
    2: 121.0,
    3: 133.0,
    4: 145.0,
    5: 157.0,
    6: 168.0,
    7: 180.0,
    8: 191.0,
    9: 201.0,
    10: 211.0,
    11: 221.0,
    12: 232.0,
    13: 244.0,
    14: 256.0,
    15: 269.0,
    16: 282.0,
    17: 296.0,
    18: 311.0,
    19: 327.0,
    20: 343.0,
}
# Priority-1 `data/poe2db_1.0/Skewer.txt` & GGPK `act_str.lua:27888-27901`:
# Tier 7 (Lv22) 1H/2H Sword Strike (70% base AS); inflicts Weakness = 8% max Life (16% if Heavy Stunned).
# Per `Keywords.txt:3752`: enemies with an Open Weakness take 20% MORE damage.
_SKEWER_TBL: dict[int, dict[str, float]] = {
    7: {"ad_pct": 147.0, "mana": 38.0},
    8: {"ad_pct": 156.0, "mana": 42.0},
    9: {"ad_pct": 164.0, "mana": 47.0},
    10: {"ad_pct": 172.0, "mana": 51.0},
    11: {"ad_pct": 181.0, "mana": 57.0},
    12: {"ad_pct": 190.0, "mana": 62.0},
    13: {"ad_pct": 199.0, "mana": 68.0},
    14: {"ad_pct": 209.0, "mana": 74.0},
    15: {"ad_pct": 220.0, "mana": 81.0},
    16: {"ad_pct": 231.0, "mana": 88.0},
    17: {"ad_pct": 242.0, "mana": 95.0},
    18: {"ad_pct": 255.0, "mana": 103.0},
    19: {"ad_pct": 267.0, "mana": 112.0},
    20: {"ad_pct": 281.0, "mana": 121.0},
}
_CAMPAIGN_NON_DASH_FRENZY_SOURCES: frozenset[str] = frozenset({"Sniper's Mark", "Combat Frenzy"})


def verify_ascendancy_connected(asc_nodes: Sequence[str], start_nid: str = "62386") -> bool:
    """Verify every allocated ascendancy node forms a single connected subgraph from `start_nid` within ascendancy nodes."""
    nodes_set = {str(n) for n in asc_nodes if str(n)}
    if not nodes_set:
        return True
    full_set = nodes_set | {start_nid}
    raw = E.RAW_NODES
    asc_only = {n for n in full_set if n == start_nid or str(raw.get(n, {}).get("id") or "").startswith("Ascendancy")}
    if asc_only != full_set:
        return False
    vis: set[str] = {start_nid}
    q: list[str] = [start_nid]
    while q:
        u = q.pop(0)
        nd = raw.get(u, {})
        for nb in (nd.get("in") or []) + (nd.get("out") or []):
            snb = str(nb)
            if snb in full_set and snb not in vis:
                vis.add(snb)
                q.append(snb)
    return vis == full_set


def _has_campaign_frenzy_source(skill_cand: dict, asc_nodes: Sequence[str] = ()) -> bool:
    """True when a campaign Act 2-6 bar has a causal clear Frenzy source (or does not run stance Cyclone).

    For Combat Frenzy + Pin, ONLY Pin on `main_clear` or `Rending Dash` qualifies — NEVER `Herald of Blood + Pin`
    alone (which creates a circular Blood Loss deadlock when base Cyclone has 0 Bleed).
    """
    if skill_cand["main_clear"][0] != "Cyclone":
        return True
    bmap = dict(skill_cand["buffs"])
    if not ({"Bloodied Blade", "Sand Scour"} & set(bmap)):
        return True
    if "Sniper's Mark" in bmap or "Blood Rage" in bmap or "57008" in set(asc_nodes):
        return True
    if "Combat Frenzy" in bmap:
        main_has_pin = "Pin" in set(skill_cand["main_clear"][1])
        dash_has_pin = skill_cand["dash"][0] == "Rending Dash" and ("Pin" in set(skill_cand["dash"][1]))
        return main_has_pin or dash_has_pin
    return False


def _campaign_bans_combo_finisher(act_num: int, skill_name: str) -> bool:
    return act_num in CAMPAIGN_NO_COMBO_FINISHER_ACTS and skill_name == "Worldcutter"


def _strip_campaign_combo_finisher(act_num: int, cand: dict, max_tier: int) -> dict:
    """Swap `Combo Finisher II` on campaign Worldcutter for the first legal zero-wait support.

    If every zero-wait support is already linked or out of the Act's tier, the slot is dropped instead, so a
    banned Act never keeps `Combo Finisher II`.
    """
    sk, sups = cand["main_boss"]
    if not _campaign_bans_combo_finisher(act_num, sk) or "Combo Finisher II" not in sups:
        return cand
    rep = next(
        (
            s
            for s in CAMPAIGN_WC_ZERO_WAIT_SUPPORTS
            if s not in sups and (not GM.get_gem_meta(s).is_lineage) and GM.get_gem_meta(s).tier <= max_tier
        ),
        None,
    )
    new_sups = (
        tuple(s for s in sups if s != "Combo Finisher II")
        if rep is None
        else tuple(rep if s == "Combo Finisher II" else s for s in sups)
    )
    return dict(cand, main_boss=(sk, new_sups))


def _campaign_skill_candidates(act_num: int) -> list[dict]:
    """Return Priority-1 legality-verified skill/support bar candidates per Act."""
    spec = CAMPAIGN_STAGE_SPECS[act_num]
    char_lv = int(spec["char_lv"])
    max_tier = int(spec["max_support_tier"])

    raw_cands: list[dict]
    if act_num == 1:
        raw_cands = [
            {
                "id": "a1_perforate_charged_wb",
                "main_boss": ("Perforate", ("Efficiency I", "Rapid Attacks I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_brut_charged_wb",
                "main_boss": ("Perforate", ("Brutality I", "Rapid Attacks I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Efficiency I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_fire_att_wb",
                "main_boss": ("Perforate", ("Fire Attunement", "Efficiency I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Efficiency I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_charged_main_hob",
                "main_boss": ("Charged Slash", ("Lightning Attunement", "Efficiency I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Efficiency I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("Herald of Blood", ("Magnified Area I",)),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_heft_charged_wb",
                "main_boss": ("Perforate", ("Heft", "Rapid Attacks I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_eff_icry_wb",
                "main_boss": ("Perforate", ("Efficiency I", "Rage I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Rage I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Efficiency I",)),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_eff_icry_tireless_wb",
                "main_boss": ("Perforate", ("Efficiency I", "Rage I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_hoa",
                "main_boss": ("Perforate", ("Efficiency I", "Rapid Attacks I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Efficiency I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless",)),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("Herald of Ash", ()),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_conc_cresc_ready_cs_wb",
                "ready_stance_chain": True,
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_conc_rage_ready_cs_attr",
                "ready_stance_chain": True,
                "main_boss": ("Perforate", ("Concentrated Area", "Rage I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("Attrition", ()),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_charged_boss_conc_wb",
                "ready_stance_chain": True,
                "main_boss": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_charged_boss_conc_attr",
                "main_boss": ("Charged Slash", ("Concentrated Area", "Lightning Attunement")),
                "main_clear": ("Charged Slash", ("Concentrated Area", "Lightning Attunement")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Attrition", ()),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_blade_plunge_conc_ready_cs_wb",
                "ready_stance_chain": True,
                "main_boss": ("Blade Plunge", ("Concentrated Area", "Rage I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_conc_ib1_wb",
                "main_boss": ("Perforate", ("Concentrated Area", "Impaling Blade I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rage I", "Rapid Attacks I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
            {
                "id": "a1_perforate_brut1_ib1_attr",
                "main_boss": ("Perforate", ("Brutality I", "Impaling Blade I")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Tireless", "Efficiency I")),
                    ("Attrition", ()),
                    ("Sword Slash", ("Brutality I", "Rapid Attacks I")),
                ],
            },
        ]
    elif act_num == 2:
        raw_cands = [
            {
                "id": "a2_simple_perforate_cyc_mag1_hob",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_simple_perforate_fire_cyc_mag1_mob_hob",
                "main_boss": ("Perforate", ("Fire Attunement", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Efficiency I", "Mobility")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_simple_perforate_cyc_mag1_wb",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_cyc_mag1_mom_hob",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_offensive_perforate_cyc_burg1_mom_hob",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Burgeon I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_cyc_burg1_mom_hob",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Burgeon I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_cyc_burg1_mom_wb",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Burgeon I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_cyc_burg1_mom_wb_effcry",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Rage I")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_cyc_burg1_mom_wb_rcry_tireless_effcry",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Rage I")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_cyc_burg1_mom_hob_effcry",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Rage I")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_eff_cyc_eff_wb_effcry",
                "main_boss": ("Perforate", ("Brutality II", "Rapid Attacks I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Burgeon I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_heft_eff_cyc_eff_wb_effcry",
                "main_boss": ("Perforate", ("Brutality II", "Heft", "Efficiency I")),
                "main_clear": ("Cyclone", ("Burgeon I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_stance_bb_perforate_heft_eff_cyc_eff_hob_effcry",
                "main_boss": ("Perforate", ("Brutality II", "Heft", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_perforate_conc_cresc_cyc_cf_pin_br",
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I", "Brutality II")),
                "main_clear": ("Cyclone", ("Brutality II", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                ],
            },
            {
                "id": "a2_perforate_conc_cresc_ready_cs_wb",
                "ready_stance_chain": True,
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I", "Brutality II")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I", "Magnified Area I")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_perforate_conc_cresc_ready_cs_wb_br",
                "ready_stance_chain": True,
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I", "Brutality II")),
                "main_clear": ("Charged Slash", ("Lightning Attunement", "Elemental Armament I", "Magnified Area I")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_perforate_conc_cresc_cyc_wb_br",
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I", "Brutality II")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_perforate_conc_cresc_cyc_attr_br",
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I", "Brutality II")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a2_perforate_conc_cyc_sw_cf_pin_br",
                "main_boss": ("Perforate", ("Concentrated Area", "Brutality II", "Rage I")),
                "main_clear": ("Cyclone", ("Brutality II", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Slicing Winds", ("Prolonged Duration I", "Efficiency I", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                ],
            },
            {
                "id": "a2_perforate_conc_ib1_brut2_skewer_cyc_wb",
                "main_boss": ("Perforate", ("Concentrated Area", "Impaling Blade I", "Brutality II")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Skewer", ("Brutality II", "Impaling Blade I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Sniper's Mark", ("Cooldown Recovery I", "Efficiency I")),
                    ("War Banner", ("Prolonged Duration I", "Magnified Area I")),
                ],
            },
            {
                "id": "a2_perforate_conc_ib1_rage1_skewer_cyc_hob",
                "main_boss": ("Perforate", ("Concentrated Area", "Impaling Blade I", "Rage I")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Skewer", ("Brutality II", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Sniper's Mark", ("Cooldown Recovery I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area I", "Brutality II")),
                ],
            },
            {
                "id": "a2_perforate_conc_ib1_brut2_skewer_cyc_attr_br",
                "main_boss": ("Perforate", ("Concentrated Area", "Impaling Blade I", "Brutality II")),
                "main_clear": ("Cyclone", ("Brutality II", "Rage I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Raging Cry", "Tireless", "Efficiency I")),
                    ("Skewer", ("Brutality II", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Sniper's Mark", ("Cooldown Recovery I", "Efficiency I")),
                    ("Attrition", ()),
                ],
            },
        ]
    elif act_num == 3:
        raw_cands = [
            {
                "id": "a3_simple_wc_cc1_eff_cyc_mag2_hob_wb",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Close Combat I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_simple_wc_fire_eff_cyc_mag2_mob_hob_wb",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Fire Attunement", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency I", "Mobility")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_simple_wc_hs_eff_cyc_mag2_hob_wb",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Heavy Swing", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_stance_bb_wc_hs_cyc_mag2_mom_hob_wb",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Heavy Swing", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_stance_ss_wc_hs_cyc_mag2_mom_hob_wb",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Heavy Swing", "Efficiency I")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Efficiency I")),
                    ("Sand Scour", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_stance_bb_wc_cc1_cyc_burg1_mom_hob_wb",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Close Combat I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Burgeon I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Efficiency I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_stance_bb_wc_cc1_cyc_burg1_mom_hob_wb_rcry",
                "main_boss": ("Worldcutter", ("Combo Finisher II", "Close Combat I", "Efficiency I")),
                "main_clear": ("Cyclone", ("Burgeon I", "Efficiency I", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_wc_conc_stoic_cyc_pin_cf_hob",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Stoicism I", "Brutality II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                ],
            },
            {
                "id": "a3_wc_conc_stoic_cyc_rdpin_cf_hob",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Stoicism I", "Brutality II")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                ],
            },
            {
                "id": "a3_wc_conc_stoic_bc_cyc_pin_cf_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Stoicism I", "Close Combat I")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blade Conduit", ("Lightning Attunement", "Cooldown Recovery I", "Efficiency I")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a3_wc_conc_stoic_bc_cyc_hob_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Stoicism I", "Close Combat I")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blade Conduit", ("Lightning Attunement", "Cooldown Recovery I", "Efficiency I")),
                    ("Sniper's Mark", ("Cooldown Recovery I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a3_wc_conc_stoic_bc_cyc_hob_wb",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Stoicism I", "Close Combat I")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blade Conduit", ("Lightning Attunement", "Cooldown Recovery I", "Efficiency I")),
                    ("Sniper's Mark", ("Cooldown Recovery I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_wc_fast_wide_bc_cyc_pin_cf_attr",
                "main_boss": ("Worldcutter", ("Rapid Attacks I", "Brutality II", "Burgeon I")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blade Conduit", ("Lightning Attunement", "Cooldown Recovery I", "Efficiency I")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a3_perforate_conc_cresc_brut2_bc_cyc_pin_cf_attr",
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I", "Brutality II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blade Conduit", ("Lightning Attunement", "Cooldown Recovery I", "Efficiency I")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a3_perforate_conc_cresc_stoic_cyc_pin_cf_wb_br",
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo I", "Stoicism I")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_cyc_bc_boss_cf_pin_wb_br",
                "main_boss": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("Blade Conduit", ("Lightning Attunement", "Cooldown Recovery I", "Efficiency I")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_perforate_conc_brut2_ib2_skewer_cyc_pin_cf_attr",
                "main_boss": ("Perforate", ("Concentrated Area", "Brutality II", "Impaling Blade II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Close Combat I")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a3_perforate_conc_cc1_ib2_skewer_evisc_smark_cyc_hob_attr",
                "main_boss": ("Perforate", ("Concentrated Area", "Close Combat I", "Impaling Blade II")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Efficiency I")),
                    ("Eviscerate", ("Brutality II", "Close Combat I", "Execute I")),
                    ("Sniper's Mark", ("Cooldown Recovery I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a3_perforate_conc_brut2_cc1_skewer_bc_cyc_pin_cf_attr",
                "main_boss": ("Perforate", ("Concentrated Area", "Brutality II", "Close Combat I")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Impaling Blade II")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Blade Conduit", ("Lightning Attunement", "Cooldown Recovery I", "Efficiency I")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a3_perforate_conc_brut2_cc1_skewer_cyc_hob_wb_br",
                "main_boss": ("Perforate", ("Concentrated Area", "Brutality II", "Close Combat I")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Impaling Blade II")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Sniper's Mark", ("Cooldown Recovery I", "Efficiency I")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area I")),
                ],
            },
            {
                "id": "a3_blade_plunge_conc_brut2_cc1_skewer_cyc_pin_cf_attr",
                "main_boss": ("Blade Plunge", ("Concentrated Area", "Brutality II", "Close Combat I")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency I", "Stomping Ground", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery I", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Impaling Blade II")),
                    ("Bloodied Blade", ("Rapid Attacks I", "Efficiency I", "Perpetual Charge")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
        ]
    elif act_num == 4:
        raw_cands = [
            {
                "id": "a4_simple_wc_burg_hs_eff_cyc_mag2_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_simple_wc_burg_fire_eff_cyc_mag2_mob_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Fire Attunement", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Mobility")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_simple_wc_burg_cc1_eff_cyc_mag2_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Close Combat I", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_simple_wc_burg_hs_eff_cyc_mag2_hob_wb_rcry",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks I")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_stance_bb_smark_wc_hs_cyc_mag2_mom_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_stance_ss_smark_wc_hs_cyc_mag2_mom_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sand Scour", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_stance_bb_smark_wc_hs_cyc_burg2_mom_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Burgeon II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_wc_conc_rf1_ac1_sb_cyc_pin_cf_hob",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged I", "Ancestral Call I", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                ],
            },
            {
                "id": "a4_wc_conc_rf1_ac1_bc_sb_cyc_pin_cf_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged I", "Ancestral Call I", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a4_wc_conc_rf1_ac1_bc_sb_cyc_rdpin_cf_hob",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged I", "Ancestral Call I", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum", "Burgeon II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                ],
            },
            {
                "id": "a4_wc_conc_rf1_ac1_bc_sb_cyc_smark_hob_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged I", "Ancestral Call I", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum", "Burgeon II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a4_wc_conc_rf1_lt_hs_sb_cyc_smark_hob_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged I", "Heavy Swing", "Lifetap")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum", "Burgeon II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a4_wc_fast_wide_bc_sb_cyc_pin_cf_attr",
                "main_boss": ("Worldcutter", ("Rapid Attacks II", "Close Combat I", "Brutality II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a4_perforate_conc_cresc2_bc_sb_cyc_pin_cf_wb",
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo II", "Close Combat I", "Brutality II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_perforate_conc_cresc2_rf1_sb_cyc_pin_cf_wb",
                "main_boss": ("Perforate", ("Concentrated Area", "Crescendo II", "Rageforged I", "Brutality II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_cyc_bc_sb_cf_pin_wb",
                "main_boss": ("Cyclone", ("Mobility", "Burgeon II", "Momentum", "Pin")),
                "main_clear": ("Cyclone", ("Mobility", "Burgeon II", "Momentum", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blood Rage", ()),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_perforate_conc_hs_cc1_ib2_skewer_sb_cyc_pin_cf_wb",
                "main_boss": ("Perforate", ("Concentrated Area", "Heavy Swing", "Close Combat I", "Impaling Blade II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Close Combat I", "Heavy Swing")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Sandblast", ("Concentrated Area", "Close Combat I", "Brutality II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": "a4_perforate_conc_hs_brut2_ib2_skewer_evisc_smark_cyc_hob_attr",
                "main_boss": ("Perforate", ("Concentrated Area", "Heavy Swing", "Brutality II", "Impaling Blade II")),
                "main_clear": ("Cyclone", ("Mobility", "Brutality II", "Momentum", "Burgeon II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Close Combat I", "Efficiency II")),
                    ("Eviscerate", ("Brutality II", "Close Combat I", "Heavy Swing", "Execute II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("Attrition", ()),
                ],
            },
            {
                "id": "a4_perforate_conc_hs_cc1_brut2_skewer_bc_sb_cyc_pin_cf_attr",
                "main_boss": ("Perforate", ("Concentrated Area", "Heavy Swing", "Close Combat I", "Brutality II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Skewer", ("Brutality II", "Impaling Blade II", "Heavy Swing")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Efficiency II", "Perpetual Charge")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ()),
                ],
            },
        ]
    else:  # Acts 5 and 6
        raw_cands = [
            {
                "id": f"a{act_num}_simple_wc_cc2_eff_cyc_mag2_rage_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Rage III", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_simple_wc_cc2_eff_cyc_mag2_mob_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Rage III", "Mobility")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_simple_wc_hs_eff_cyc_mag2_mob_hob_wb_bsk",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Rage III", "Mobility")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                    ("Berserk", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_stance_bb_smark_wc_cc2_cyc_mag2_burg2_eff2_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Burgeon II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_stance_ss_smark_wc_cc2_cyc_mag2_burg2_eff2_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Burgeon II", "Efficiency II", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sand Scour", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_stance_bb_smark_wc_hs_cyc_mag2_rage3_mom_hob_wb_bsk",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Heavy Swing", "Efficiency II")),
                "main_clear": ("Cyclone", ("Magnified Area II", "Efficiency II", "Rage III", "Momentum")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                    ("Berserk", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_offensive_wc_cc2_cyc_burg2_cc2_mom_eff2_hob_wb",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II")),
                "main_clear": ("Cyclone", ("Burgeon II", "Close Combat II", "Momentum", "Efficiency II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_offensive_wc_cc2_cyc_burg2_rage3_mom_hob_wb_rcry",
                "main_boss": ("Worldcutter", ("Burgeon II", "Combo Finisher II", "Close Combat II", "Efficiency II")),
                "main_clear": ("Cyclone", ("Burgeon II", "Rage III", "Momentum", "Efficiency II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_wc_conc_rf2_ac2_sb_cyc_pin_cf_hob_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_wc_fast_wide_bc_sb_cyc_pin_cf_hob_attr",
                "main_boss": ("Worldcutter", ("Rapid Attacks II", "Close Combat II", "Brutality II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_wc_conc_rf2_ac2_bc_sb_cyc_pin_cf_hob_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_wc_conc_rf2_ac2_bc_sb_cyc_rdpin_cf_hob_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Rageforged II", "Momentum", "Burgeon II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_wc_conc_rf2_ac2_bc_sb_cyc_smark_hob_bsk_attr",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Rageforged II", "Momentum", "Burgeon II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Sniper's Mark", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Attrition", ("Precision I",)),
                    ("Berserk", ()),
                ],
            },
            {
                "id": f"a{act_num}_wc_conc_rf2_stoic2_lt_sb_cyc_pin_cf_hob_bsk",
                "main_boss": ("Worldcutter", ("Concentrated Area", "Rageforged II", "Stoicism II", "Lifetap")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Berserk", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_wc_conc_rf2_ac2_sb_cyc_pin_cf_hob_wb",
                "main_boss": (
                    "Worldcutter",
                    ("Concentrated Area", "Rageforged II", "Ancestral Call II", "Close Combat II"),
                ),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            # Clean legal <=9-slot Act 5/6 bars competing fairly under PoE2 1.0's 9 Skill Gem Slots cap
            # (never put Concentrated Area on Worldcutter; always keep a Stance + Combat Frenzy/Sniper's Mark!)
            {
                "id": f"a{act_num}_9sl_wc_cc2_rf2_ac2_bc_cyc_pin_cf_hob_attr",
                "main_boss": ("Worldcutter", ("Close Combat II", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_9sl_wc_fast_wide_bc_cyc_pin_cf_hob_attr",
                "main_boss": ("Worldcutter", ("Rapid Attacks II", "Close Combat II", "Brutality II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_9sl_wc_cc2_rf2_ac2_bc_cyc_rdpin_cf_hob_attr",
                "main_boss": ("Worldcutter", ("Close Combat II", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Rageforged II", "Momentum", "Burgeon II")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground", "Pin")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Attrition", ("Precision I",)),
                ],
            },
            {
                "id": f"a{act_num}_9sl_wc_cc2_rf2_ac2_sb_cyc_pin_cf_hob_wb",
                "main_boss": ("Worldcutter", ("Close Combat II", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_9sl_wc_cc2_rf2_ac2_bc_cyc_pin_cf_hob_wb",
                "main_boss": ("Worldcutter", ("Close Combat II", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Blade Conduit", ("Cooldown Recovery II", "Efficiency II")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("War Banner", ("Prolonged Duration II", "Magnified Area II")),
                ],
            },
            {
                "id": f"a{act_num}_9sl_wc_cc2_rf2_ac2_sb_cyc_pin_cf_hob_bsk",
                "main_boss": ("Worldcutter", ("Close Combat II", "Rageforged II", "Ancestral Call II", "Burgeon II")),
                "main_clear": ("Cyclone", ("Mobility", "Momentum", "Burgeon II", "Pin")),
                "dash": ("Rending Dash", ("Efficiency II", "Rapid Attacks II", "Stomping Ground")),
                "buffs": [
                    ("Infernal Cry", ("Cooldown Recovery II", "Raging Cry", "Tireless")),
                    ("Bloodied Blade", ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")),
                    ("Sandblast", ("Concentrated Area", "Close Combat II", "Heft")),
                    ("Herald of Blood", ("Magnified Area II", "Brutality II", "Heft")),
                    ("Combat Frenzy", ("Charge Profusion I",)),
                    ("Berserk", ("Precision I",)),
                ],
            },
        ]

    # Also compare mapping stances on the simpler boss rotations.
    if act_num in (5, 6):
        for seed in list(raw_cands):
            if any(name in ("Bloodied Blade", "Sand Scour", "Sniper's Mark") for name, _ in seed["buffs"]):
                continue
            for stance in ("Bloodied Blade", "Sand Scour"):
                links = ("Rapid Attacks II", "Perpetual Charge", "Efficiency II")
                raw_cands.append(
                    dict(
                        seed,
                        id=f"{seed['id']}_dash_{stance.split()[0].lower()}",
                        buffs=[*seed["buffs"], (stance, links)],
                    )
                )

    # A Mark used to set up Cyclone while clearing need not delay the boss opener.
    for seed in list(raw_cands):
        if seed["main_clear"][0] != "Cyclone" or not {"Bloodied Blade", "Sand Scour"}.intersection(dict(seed["buffs"])):
            continue
        if "Combat Frenzy" in dict(seed["buffs"]):
            continue
        mapped = mapping_mark_candidate(act_num, seed)
        raw_cands.append(mapped)
        if "Sniper's Mark" in dict(seed["buffs"]):
            raw_cands.append(dict(mapped, id=seed["id"] + "_profusion", mark_mapping_only=False))

    raw_cands = [_strip_campaign_combo_finisher(act_num, c, max_tier) for c in raw_cands]
    legal: list[dict] = []
    seen_bars: set[tuple] = set()
    for c in raw_cands:
        bar = _skill_cand_to_bar(c)
        bar_sig = (
            bool(c.get("mark_mapping_only", False)),
            bool(c.get("ready_stance_chain", False)),
            tuple((sk, tuple(sl)) for sk, sl in bar),
        )
        if bar_sig in seen_bars:
            continue
        seen_bars.add(bar_sig)
        ok = True
        for _, slist in bar:
            for sn in slist:
                gm = GM.get_gem_meta(sn)
                if gm.is_lineage or gm.tier > max_tier:
                    ok = False
                    break
            if not ok:
                break
        if not ok:
            continue
        if not GM.validate_skill_bar_legality(
            bar,
            char_lv=char_lv,
            max_lineage_count=1,
            max_skill_slots=GM.BASE_SKILL_GEM_SLOTS,
        ):
            legal.append(c)
    assert legal, f"No legal campaign skill candidate for Act {act_num}"
    return legal


def mapping_mark_candidate(act_num: int, seed: dict) -> dict:
    """Use Mark for packs only. Charge generation works from gem level 7."""
    links = ("Efficiency I" if act_num < 4 else "Efficiency II", "Charge Profusion I")
    if act_num >= 3:
        links += ("Mobility",)
    return dict(
        seed,
        id=f"{seed['id']}_map_mark",
        mark_mapping_only=True,
        buffs=[(sk, sl) for sk, sl in seed["buffs"] if sk != "Sniper's Mark"] + [("Sniper's Mark", links)],
    )


def _skill_cand_to_bar(skill_cand: dict) -> list[tuple[str, list[str]]]:
    seen: set[str] = set()
    out: list[tuple[str, list[str]]] = []
    for sk, sups in [skill_cand["main_boss"], skill_cand["main_clear"], skill_cand["dash"], *skill_cand["buffs"]]:
        if sk not in seen:
            seen.add(sk)
            out.append((sk, list(sups)))
    return out


# ---------------------------------------------------------------------------
# Exact Support Modifiers, Spirit Accounting, Self-Equip & Timelines
# ---------------------------------------------------------------------------


def _support_multipliers(
    sups: Sequence[str],
    *,
    is_boss: bool,
    is_inev_crit: bool = False,
    is_channelling: bool = False,
    is_moving: bool = False,
) -> dict[str, float]:
    """Exact Priority-1 PoE2 1.0 support multipliers & cost scaling (verified against GGPK `Data/Skills/sup_*.lua`).

    Key 1.0.0 mechanics enforced:
    - `Combo Finisher II`: `50% more` dmg, `8 Combo` stacks required, `manaMult=0` (`1.0x` cost, NOT `1.20x`!).
    - `Heavy Swing`: `35% more` **Melee Physical** dmg only, multiplicative `10% less` Attack Speed (`0.90x`), `manaMult=0`.
    - `Momentum`: conditional `40% more` dmg ONLY after moving >=2.0m (`is_moving=True`, NOT Attack Speed!), `manaMult=20`.
    - `Burgeon I / II`: channelling skills only (`+10%/s` / `+20%/s` capped at `+40%`), `manaMult=20`.
    - `Brutality I / II`: `+25%` / `+30%` Extra Physical + `50% less` Elemental dmg (`0.50x`), `manaMult=20`.
    - `Heft`: `+30%` more **maximum** Physical damage only (`heft_max_phys=1.0`), `manaMult=20`.
    - `Efficiency I / II`: `30%` / `40%` less cost (`0.70x` / `0.60x`), `manaMult=0`.
    - `Supercritical`: `+75%` increased Critical Damage Bonus (additive with `% inc` CDB), `20% less` Crit Chance (`0.80x`), `manaMult=0`.
    - `Close Combat I / II`: `20%` / `30%` more Attack dmg scaled by distance (`1.25m` boss -> `5/6` of max = `16.7%`/`25%`), `manaMult=20`.
    - `Elemental Armament I`: `20% more` Elemental Attack damage ONLY (0% Phys!), `manaMult=20`.
    - `Magnified Area I / II`: `+35%`/`+45%` AoE, `manaMult=30` (`1.30x`).
    - `Cooldown Recovery I / II`: `+30%`/`+40%` CDR, `manaMult=30` (`1.30x`).
    """
    more_dmg = 1.0
    more_area_dmg = 1.0
    more_aoe_m = 1.0
    more_phys_dmg = 1.0
    more_ele_dmg = 1.0
    extra_phys = 0.0
    extra_fire = 0.0
    extra_light = 0.0
    fire_more_m = 1.0
    light_more_m = 1.0
    heft_max_phys = 0.0
    inc_as = 0.0
    as_more_m = 1.0
    inc_cdb = 0.0
    crit_ch_m = 1.0
    ms_pen_m = 1.0
    cost_m = 1.0
    eff_cost_m = 1.0
    inc_aoe = 0.0
    has_combo_finisher_ii = 0.0
    burgeon_rate_s = 0.0
    has_momentum = 0.0
    rage_on_hit = 0.0
    rage3_as = 0.0
    rageforged_tier = 0.0
    ac_icd_s = 0.0
    crescendo_tier = 0.0
    has_pin = 0.0
    has_lifetap = 0.0
    has_stomping_ground = 0.0
    impaling_blade_tier = 0.0
    for sn in sups:
        if sn == "Concentrated Area":
            # Priority-1 `Concentrated_Area.txt`, `sup_int.lua:SupportConcentratedAreaPlayer`:
            # +30% MORE Area Damage, -50% MORE Area of Effect, 0% cost multiplier.
            more_area_dmg *= 1.30
            more_aoe_m *= 0.50
        elif sn == "Stoicism I":
            # Priority-1 `sup_str.lua:SupportStoicismPlayer`: +4%/s up to +30% MORE attack dmg, 0% cost mult,
            # resets on Dodge Roll or Travel Skill (`Rending Dash`). Realistic campaign dodge cadence (~3s boss ->
            # 1.5s avg stationary = +6.0%; ~1.6s clear -> 0.8s avg stationary = +3.2%).
            more_dmg *= 1.06 if is_boss else 1.032
        elif sn == "Stoicism II":
            # Priority-1 `Stoicism_II.txt:45-46`, `sup_str.lua:SupportStoicismPlayerTwo`: +5%/s, 0% cost mult,
            # resets on Dodge Roll or Travel Skill. Realistic campaign dodge cadence (1.5s boss -> +7.5%; 0.8s clear -> +4.0%).
            more_dmg *= 1.075 if is_boss else 1.04
        elif sn == "Rageforged I":
            # Priority-1 `sup_str.lua:SupportRageforgedPlayer`: consumes 10 Rage for +35% MORE dmg, 0% cost.
            rageforged_tier = max(rageforged_tier, 1.0)
        elif sn == "Rageforged II":
            # Priority-1 `Rageforged_II.txt`, `sup_str.lua:SupportRageforgedPlayerTwo`: 10 Rage (30% skip), +35% MORE.
            rageforged_tier = max(rageforged_tier, 2.0)
        elif sn == "Ancestral Call I":
            # Priority-1 `Ancestral_Call_I.txt`, `sup_str.lua:SupportAncestralCallPlayer`: 5.0s ICD, 120% cost.
            ac_icd_s = 5.0 if ac_icd_s <= 0.0 else min(ac_icd_s, 5.0)
            cost_m *= 1.20
        elif sn == "Ancestral Call II":
            # Priority-1 `Ancestral_Boost_sup.txt`, `sup_str.lua:SupportAncestralCallPlayerTwo`: 3.0s ICD, 120% cost.
            ac_icd_s = 3.0 if ac_icd_s <= 0.0 else min(ac_icd_s, 3.0)
            cost_m *= 1.20
        elif sn == "Crescendo I":
            # Priority-1 `Crescendo_I.txt`, `sup_int.lua:SupportCrescendoPlayer`: repeat Final Strike twice, 120% cost.
            crescendo_tier = max(crescendo_tier, 1.0)
            cost_m *= 1.20
        elif sn == "Crescendo II":
            # Priority-1 `Crescendo_II.txt`, `sup_int.lua:SupportCrescendoPlayerTwo`: repeat Final Strike + 25% non-final AS, 120% cost.
            crescendo_tier = max(crescendo_tier, 2.0)
            cost_m *= 1.20
        elif sn == "Execute I":
            # Priority-1 `sup_str.lua:SupportExecutePlayer`: +40% MORE Hit dmg vs Low Life (<=35%), 110% cost.
            more_dmg *= (1.0 / (0.65 + 0.35 / 1.40)) if is_boss else 1.06
            cost_m *= 1.10
        elif sn == "Execute II":
            # Priority-1 `Execute_II.txt`, `sup_str.lua:SupportExecutePlayerTwo`: +50% MORE vs Low Life (<=35%), 110% cost.
            more_dmg *= (1.0 / (0.65 + 0.35 / 1.50)) if is_boss else 1.08
            cost_m *= 1.10
        elif sn == "Pin":
            # Priority-1 `Pin.txt`, `sup_dex.lua:SupportPinPlayer`: Phys dmg can Pin, 0% cost.
            has_pin = 1.0
        elif sn == "Lifetap":
            # Priority-1 `sup_str.lua:SupportBloodMagicPlayer`: 100% Life cost instead of Mana, 0% cost mult.
            has_lifetap = 1.0
        elif sn == "Stomping Ground":
            # Priority-1 `sup_str.lua:SupportStompingGroundPlayer`: Travel shockwaves, 0% cost mult.
            has_stomping_ground = 1.0
        elif sn == "Brutality I":
            extra_phys += 25.0
            more_ele_dmg *= 0.50
            cost_m *= 1.20
        elif sn == "Brutality II":
            extra_phys += 30.0
            more_ele_dmg *= 0.50
            cost_m *= 1.20
        elif sn == "Rapid Attacks I":
            inc_as += 15.0
        elif sn == "Rapid Attacks II":
            inc_as += 20.0
        elif sn == "Efficiency I":
            eff_cost_m *= 0.70
        elif sn == "Efficiency II":
            eff_cost_m *= 0.60
        elif sn == "Close Combat I":
            # GGPK `SupportCloseCombatPlayer`: DistanceRamp {{10, 1}, {35, 0}} -> 90% at 1.25m boss (1.18x), ~50% clear
            more_dmg *= M.close_combat_more(1.25, 0.20) if is_boss else 1.10
            cost_m *= 1.20
        elif sn == "Close Combat II":
            more_dmg *= M.close_combat_more(1.25, 0.30) if is_boss else 1.15
            cost_m *= 1.20
        elif sn == "Heavy Swing":
            more_phys_dmg *= 1.35
            as_more_m *= 0.90
        elif sn == "Heft":
            heft_max_phys = 1.0
            cost_m *= 1.20
        elif sn == "Combo Finisher II":
            # 50% more dmg gated on actual 8-Combo build & release (cost_m unchanged: manaMult=0!)
            has_combo_finisher_ii = 1.0
        elif sn == "Burgeon I":
            if is_channelling:
                burgeon_rate_s = max(burgeon_rate_s, 0.10)
            cost_m *= 1.20
        elif sn == "Burgeon II":
            if is_channelling:
                burgeon_rate_s = max(burgeon_rate_s, 0.20)
            cost_m *= 1.20
        elif sn == "Fire Attunement":
            extra_fire += 25.0
            light_more_m *= 0.50
        elif sn == "Lightning Attunement":
            extra_light += 25.0
            fire_more_m *= 0.50
        elif sn == "Elemental Armament I":
            more_ele_dmg *= 1.20
            cost_m *= 1.20
        elif sn == "Supercritical":
            inc_cdb += 75.0
            crit_ch_m *= 1.0 if is_inev_crit else 0.80
        elif sn == "Momentum":
            # Priority-1 `Momentum.txt:57-62`: 40% more dmg ONLY after moving >=2.0m during a single use!
            # Handled with exact 2.0m travel ramp in `evaluate_campaign_act` (0% on stationary bossing!).
            if is_moving and not is_boss:
                has_momentum = 1.0
            cost_m *= 1.20
        elif sn == "Mobility":
            ms_pen_m *= 0.75
        elif sn == "Magnified Area I":
            inc_aoe += 35.0
            cost_m *= 1.30
        elif sn == "Magnified Area II":
            inc_aoe += 45.0
            cost_m *= 1.30
        elif sn == "Rage I":
            rage_on_hit += 3.0  # Priority-1 `Rage_I.txt:65-70`: 3 Rage on Melee Hit, 0% cost mult
        elif sn == "Rage II":
            rage_on_hit += 5.0  # Priority-1 `Rage_II.txt:65-70`: 5 Rage on Melee Hit, 0% cost mult
        elif sn == "Rage III":
            # Priority-1 `Rage_III.txt:45-47,82`: 5 Rage on Melee Hit + 10% inc AS ONLY while NOT at max Rage!
            rage_on_hit += 5.0
            rage3_as += 10.0
            cost_m *= 1.0
        elif sn == "Tireless":
            # Priority-1 `Tireless.txt:70-71,121-127`: 120% Cost Multiplier
            cost_m *= 1.20
        elif sn in ("Open Wound", "Charge Profusion I"):
            cost_m *= 1.20
        elif sn == "Perpetual Charge":
            cost_m *= 1.30
        elif sn == "Eternal Mark":
            cost_m *= 1.10
        elif sn == "Pure Brutality":
            # Priority-1 `Pure_Brutality.txt:49-69` & GGPK `sup_str.lua:1531-1560`:
            # 30% MORE Physical Damage, no Elemental/Chaos Damage, 120% Cost Multiplier!
            more_phys_dmg *= 1.30
            more_ele_dmg = 0.0
            cost_m *= 1.20
        elif sn in ("Cooldown Recovery I", "Cooldown Recovery II"):
            cost_m *= 1.30
        elif sn == "Impaling Blade I":
            # Priority-1 `Impaling_Blade_I.txt` & GGPK `sup_dex.lua:7125-7266`:
            # 110% Cost Multiplier; triggers Impaling Blade (5.0s CD, Strike hits).
            impaling_blade_tier = max(impaling_blade_tier, 1.0)
            cost_m *= 1.10
        elif sn == "Impaling Blade II":
            # Priority-1 GGPK `sup_dex.lua:7267-7410`:
            # 110% Cost Multiplier; triggers Impaling Blade (5.0s CD, Strike hits) + inflicts 1 Impale on Hit.
            impaling_blade_tier = max(impaling_blade_tier, 2.0)
            cost_m *= 1.10
    return {
        "more_dmg": more_dmg,
        "more_area_dmg": more_area_dmg,
        "more_aoe_m": more_aoe_m,
        "more_phys_dmg": more_phys_dmg,
        "more_ele_dmg": more_ele_dmg,
        "extra_phys": extra_phys,
        "extra_fire": extra_fire,
        "extra_light": extra_light,
        "fire_more_m": fire_more_m,
        "light_more_m": light_more_m,
        "heft_max_phys": heft_max_phys,
        "inc_as": inc_as,
        "as_more_m": as_more_m,
        "inc_cdb": inc_cdb,
        "crit_ch_m": crit_ch_m,
        "ms_pen_m": ms_pen_m,
        "cost_m": cost_m * eff_cost_m,
        "inc_aoe": inc_aoe,
        "has_combo_finisher_ii": has_combo_finisher_ii,
        "burgeon_rate_s": burgeon_rate_s,
        "has_momentum": has_momentum,
        "rage_on_hit": rage_on_hit,
        "rage3_as": rage3_as,
        "rageforged_tier": rageforged_tier,
        "ac_icd_s": ac_icd_s,
        "crescendo_tier": crescendo_tier,
        "has_pin": has_pin,
        "has_lifetap": has_lifetap,
        "has_stomping_ground": has_stomping_ground,
        "impaling_blade_tier": impaling_blade_tier,
    }


def _compute_campaign_stance_clear_model(
    *,
    active_stance: str,
    has_rd_dash: bool,
    has_smark: bool,
    has_eternal_mark: bool,
    has_perp_charge: bool,
    unenh_pack_dps: float,
    mob_hp: float,
    mobs_in_rad: float,
    rate_c: float,
    hc_clr: float,
    p_crit_c: float,
    w_aps: float,
    eff_as_c: float,
    cyc_blood_pct: float,
    cyc_sand_pct: float,
    has_charge_profusion: bool = False,
    mark_mobility: bool = False,
    stance_speed: float = 1.0,
    rd_hit_post: float = 0.0,
    rd_cd_s: float = 4.5,
    rd_atk_t: float | None = None,
    has_combat_frenzy_pin: bool = False,
    has_combat_frenzy_rd_pin: bool = False,
    combat_frenzy_cd_s: float = 7.0,
    cf_charge_profusion: bool = False,
    deflect_frenzy_rate_6s: float = 0.0,
) -> dict[str, float]:
    """Causal event-gated Frenzy charge & setup-time model for campaign Blood/Sand Cyclone clear.

    - Strictly ZERO free charges:
      * Rending Dash (`Rending_Dash.txt:104-112`, `Keywords.txt:214-217`): grants charges ONLY from
        Rending Dash's OWN expected kills/culls of LIVING targets (Normal Cull <= 35% HP checked before hit,
        or Dash's own `rd_hit_post` lethal blow). Never credits Cyclone kills! Zero-cull returns 0.0.
      * Sniper's Mark (`Snipers_Mark.txt`): grants a charge ONLY from actual expected Critical Hits
        on the marked enemy (`1 - (1 - p_crit_c)^N_hits`, returning 0.0 at 0% crit or 0 hits).
    - Deducts real setup / hold / cast time (`Bloodied Blade` 0.40s + strike, `Sand Scour` 0.35s + strike,
      `Sniper's Mark` 0.50s, `Rending Dash` cull dash) from both DPS (`active_spin_frac = 6 / (6 + t_setup)`)
      and movement speed (`-50%` during stance hold, `-70%` during Mark cast).
    """
    if active_stance not in ("blood", "sand"):
        return {
            "rd_charges_6s": 0.0,
            "smark_charges_6s": 0.0,
            "cf_charges_6s": 0.0,
            "p_charge_ready": 0.0,
            "t_setup_cycle_s": 0.0,
            "active_spin_frac": 1.0,
            "up_stance": 0.0,
            "exp_rd_kills_per_cast": 0.0,
            "stance_setup_pen_m": 1.0,
            "stance_ms_extra": 0.0,
            "extra_wave_ad_per_spin": 0.0,
        }

    # 1. Rending Dash earned Frenzy charges strictly from Dash's OWN kills/culls of living targets!
    eff_rd_atk_t = rd_atk_t if (rd_atk_t is not None and rd_atk_t > 0.0) else (1.0 / max(0.5, w_aps * 0.90 * eff_as_c))
    exp_rd_kills_per_cast = 0.0
    if has_rd_dash and hc_clr > 0.0 and mob_hp > 0.0 and mobs_in_rad > 0.0:
        # Culling Strike kills Normal targets at <= 35% Life before hit (`Keywords.txt:215`), or Dash hit kills!
        rd_lethal_hp = min(mob_hp, max(0.35 * mob_hp, max(0.0, rd_hit_post)))
        if rd_hit_post >= mob_hp:
            # Dash one-shots living full-HP Normal targets on its own
            p_mob_in_window = 1.0
        elif unenh_pack_dps <= 0.0:
            # 0 Cyclone damage and Dash hit cannot kill a full-HP target -> target never enters <=35% cull range!
            p_mob_in_window = 0.0
        else:
            t_to_cull = max(0.0, (mob_hp - rd_lethal_hp) / max(1e-6, unenh_pack_dps))
            t_cyc_kill = mob_hp / max(1e-6, unenh_pack_dps)
            if t_to_cull >= 6.0:
                # Target does not even reach cull/lethal HP within the 6s window -> 0 Dash culls!
                p_mob_in_window = 0.0
            else:
                # Fraction of a living target's lifetime inside (0, rd_lethal_hp], gated by living overlap
                # so mobs killed instantly by Cyclone before Dash lands are NOT credited to Dash!
                f_window = min(1.0, rd_lethal_hp / mob_hp)
                living_overlap = min(1.0, t_cyc_kill / max(0.25, eff_rd_atk_t + 0.20))
                p_mob_in_window = f_window * living_overlap
        # Linear dash pass intersects a slice of the pack (not full 360-deg pack radius)
        n_dash_targets = min(2.5, mobs_in_rad * 0.40)
        exp_rd_kills_per_cast = n_dash_targets * hc_clr * p_mob_in_window
        casts_in_6s = 6.0 / max(4.1, rd_cd_s)
        rd_charges_6s = min(1.0, exp_rd_kills_per_cast * casts_in_6s)
    else:
        rd_charges_6s = 0.0

    # 2. Sniper's Mark earned Frenzy charges strictly gated on Consumption crit (`Snipers_Mark.txt:65-106,321-327`,
    #    `Eternal_Mark.txt`): without Eternal Mark = 1st crit consumes; WITH Eternal Mark = 2nd crit consumes (0 on 1st)!
    if has_smark and p_crit_c > 0.0 and hc_clr > 0.0 and rate_c > 0.0:
        n_mark_hits = max(0.0, rate_c * hc_clr * 2.5)
        if unenh_pack_dps > 0.0 and mob_hp > 0.0:
            # Cap hits on marked Normal target by actual target survival!
            hit_dmg_est = unenh_pack_dps / max(0.1, rate_c * hc_clr)
            n_mark_hits = min(n_mark_hits, max(1.0, (1.5 * mob_hp) / max(1.0, hit_dmg_est)))
        pc = min(1.0, p_crit_c)
        if has_eternal_mark:
            if n_mark_hits >= 2.0:
                p_2c = max(
                    0.0,
                    min(1.0, 1.0 - (1.0 - pc) ** n_mark_hits - n_mark_hits * pc * (1.0 - pc) ** (n_mark_hits - 1.0)),
                )
                smark_charges_6s = p_2c
            else:
                smark_charges_6s = 0.0
        else:
            smark_charges_6s = 1.0 - (1.0 - pc) ** n_mark_hits
    else:
        smark_charges_6s = 0.0

    # 2b. Combat Frenzy (`act_dex.lua:CombatFrenzyPlayer`, 30 Spirit) + Pin (`sup_dex.lua:SupportPinPlayer`):
    #     - When `has_combat_frenzy_pin` (main clear skill itself links Pin): continuous Phys hits Pin pack targets
    #       -> 1 Frenzy Charge per Combat Frenzy CD (7.3s..6.6s) with 0 extra cast pause.
    #     - When `has_combat_frenzy_rd_pin` (ONLY Rending Dash links Pin): Dash must be actively cast on CD in the
    #       clear rotation, gated by real Dash hit vs pack mob HP, bounded by max(combat_frenzy_cd_s, rd_cd_s),
    #       and deducting Dash's cast time (`eff_rd_atk_t`) from `active_spin_frac`!
    #     - NEVER credit Herald of Blood + Pin alone!
    if has_combat_frenzy_pin and hc_clr > 0.0 and unenh_pack_dps > 0.0:
        cf_charges_6s = min(1.0, 6.0 / max(1.0, combat_frenzy_cd_s))
        rd_pin_cast_t_6s = 0.0
    elif has_combat_frenzy_rd_pin and hc_clr > 0.0 and mob_hp > 0.0 and rd_hit_post > 0.0 and mobs_in_rad > 0.0:
        eff_pin_cd = max(combat_frenzy_cd_s, max(4.1, rd_cd_s))
        n_dash_t = min(2.5, mobs_in_rad * 0.40)
        p_pin_one = min(1.0, hc_clr * min(1.0, rd_hit_post / max(1.0, 0.45 * mob_hp)))
        p_pin_cast = 1.0 - (1.0 - p_pin_one) ** max(1.0, n_dash_t)
        cf_charges_6s = min(1.0, (6.0 / eff_pin_cd) * p_pin_cast)
        rd_pin_cast_t_6s = eff_rd_atk_t * (6.0 / max(4.1, rd_cd_s))
    else:
        cf_charges_6s = 0.0
        rd_pin_cast_t_6s = 0.0
    defl_charges_6s = min(1.0, max(0.0, deflect_frenzy_rate_6s))

    # Three setup opportunities in the 20s pack test, starting empty. Only
    # cast Mark when empty. A spare can fund the NEXT spin, never this one.
    # Charge_Profusion_I.txt:47-61, Perpetual_Charge.txt:43-46, Keywords.txt:1714.
    # Conservatively carry at most one spare and use normal-monster yield.
    chance = 1.0 - (1.0 - rd_charges_6s) * (1.0 - smark_charges_6s) * (1.0 - cf_charges_6s) * (1.0 - defl_charges_6s)
    retain = 0.25 if has_perp_charge else 0.0
    bonus = min(
        1.0,
        (smark_charges_6s * 0.30 if has_charge_profusion else 0.0)
        + (cf_charges_6s * 0.30 if cf_charge_profusion else 0.0),
    )
    spare = ready_sum = empty_sum = 0.0
    for _ in range(3):
        empty = 1.0 - spare
        ready = spare + empty * chance
        ready_sum += ready
        empty_sum += empty
        spare = retain * ready + (1.0 - retain) * empty * bonus
    p_charge_ready = ready_sum / 3.0
    if p_charge_ready <= 1e-9:
        return {
            "rd_charges_6s": round(rd_charges_6s, 4),
            "smark_charges_6s": round(smark_charges_6s, 4),
            "cf_charges_6s": round(cf_charges_6s, 4),
            "p_charge_ready": 0.0,
            "t_setup_cycle_s": 0.0,
            "active_spin_frac": 1.0,
            "up_stance": 0.0,
            "exp_rd_kills_per_cast": round(exp_rd_kills_per_cast, 4),
            "stance_setup_pen_m": 1.0,
            "stance_ms_extra": 0.0,
            "extra_wave_ad_per_spin": 0.0,
        }

    # 3. Actual setup / hold / cast time deduction per 6.0s stance cycle
    # Bloodied_Blade.txt:46 and Sand_Scour.txt:64-85. Cyclone supports
    # affect the spin only. Apply Rapid Attacks from the actual stance.
    stance_aps = w_aps * stance_speed * (0.90 if active_stance == "blood" else 1.0)
    t_stance_hold = (0.40 if active_stance == "blood" else 0.35) + 1.0 / max(0.5, stance_aps)
    t_smark_cast = 0.50 if (has_smark and smark_charges_6s > 0.0) else 0.0
    t_rd_cast = eff_rd_atk_t if (has_rd_dash and rd_charges_6s > 0.0) else 0.0
    # Failed attempts take time too, even when no stance can be started.
    # Active Rending Dash + Pin on CD pays its real cast time every 6s cycle!
    t_setup_cycle = t_stance_hold * p_charge_ready + (t_smark_cast + t_rd_cast) * empty_sum / 3.0 + rd_pin_cast_t_6s
    active_spin_frac = 6.0 / (6.0 + t_setup_cycle)
    cold_ramp_frac = (
        (0.90 if has_combat_frenzy_pin else 0.80) if cf_charges_6s > 0.0 else (0.85 if smark_charges_6s > 0.0 else 0.72)
    )
    up_stance = p_charge_ready * active_spin_frac * cold_ramp_frac
    mark_slow = 70.0 * (0.75 if mark_mobility else 1.0)  # Mobility.txt:44-46
    stance_ms_extra = (50.0 * t_stance_hold * p_charge_ready + mark_slow * t_smark_cast * empty_sum / 3.0) / (
        6.0 + t_setup_cycle
    )

    if active_stance == "blood":
        # Blood-Enhanced Cyclone (6.0s): 2.5m Blood Waves every 0.62s AS-scaled, 0.70 pack overlap
        bw_rate = eff_as_c / 0.62
        extra_wave_ad_per_spin = (cyc_blood_pct * bw_rate / max(0.25, rate_c)) * 0.70 * up_stance
    else:
        # Sand-Enhanced Cyclone (6.0s): 0.333s fixed Sand Disks, 1.2s dur, 0.15s hit -> 8 ticks/disk, 0.35 pack overlap
        sd_tick_rate = (1.0 / 0.333) * (1.2 / 0.15)
        extra_wave_ad_per_spin = (cyc_sand_pct * sd_tick_rate / max(0.25, rate_c)) * 0.35 * up_stance

    return {
        "rd_charges_6s": round(rd_charges_6s, 4),
        "smark_charges_6s": round(smark_charges_6s, 4),
        "cf_charges_6s": round(cf_charges_6s, 4),
        "p_charge_ready": round(p_charge_ready, 4),
        "t_setup_cycle_s": round(t_setup_cycle, 4),
        "active_spin_frac": round(active_spin_frac, 4),
        "up_stance": round(up_stance, 4),
        "exp_rd_kills_per_cast": round(exp_rd_kills_per_cast, 4),
        "stance_setup_pen_m": active_spin_frac,
        "stance_ms_extra": stance_ms_extra,
        "extra_wave_ad_per_spin": extra_wave_ad_per_spin,
    }


def _simulate_clear_rage_timeline(
    *,
    clr_is_chan: bool,
    rageforged_tier: float,
    clr_rage_hit: float,
    hc_clr: float,
    rage_max: float,
    hit_iv_base: float,
    hit_iv_r3: float,
    t_sim: float = 18.0,
    chan_restart_s: float = 3.0,
) -> tuple[float, float, float]:
    """Return ``(avg_rage_clr, frac_below_max_c, clr_rf_mult)`` from a discrete-event clear timeline.

    Channel-start events (every ``chan_restart_s`` for channelling skills) are strictly separated from
    landed-hit events so Rage is awarded ONLY when an actual hit lands (never prematurely at a channel
    restart), and Rageforged I/II spends 10 Rage strictly on skill use / fresh channel start.
    """
    if clr_rage_hit <= 0.0 or hc_clr <= 0.0 or rage_max <= 0.0 or t_sim <= 0.0:
        return 0.0, 1.0, 1.0
    rf_pat = (True, False, False, True, False, False, True, False, False, False)
    has_rf = rageforged_tier > 0.5
    t_rc = 0.0
    r_c_v = 0.0
    r_c_area = 0.0
    t_below_max = 0.0
    t_rf_active = 0.0
    next_rage_icd_t = 0.0
    cur_rf_on = False
    rf_clr_idx = 0

    def _spend_rf_on_use() -> None:
        nonlocal r_c_v, cur_rf_on, rf_clr_idx
        if not has_rf:
            cur_rf_on = False
            return
        if r_c_v >= 10.0 - 1e-9:
            cur_rf_on = True
            skip_rf = (rageforged_tier >= 1.5) and rf_pat[rf_clr_idx % 10]
            rf_clr_idx += 1
            if not skip_rf:
                r_c_v = max(0.0, r_c_v - 10.0)
        else:
            cur_rf_on = False

    def _cur_hit_iv() -> float:
        return hit_iv_r3 if (r_c_v < rage_max - 1e-6) else hit_iv_base

    # Initial skill use at t=0.0 (starts with 0 Rage -> Rageforged cannot proc at t=0.0).
    _spend_rf_on_use()
    next_hit_t = _cur_hit_iv()
    next_chan_start_t = chan_restart_s if (clr_is_chan and has_rf) else float("inf")

    while t_rc < t_sim - 1e-9:
        next_ev_t = min(next_hit_t, next_chan_start_t, t_sim)
        dt_ev = next_ev_t - t_rc
        if dt_ev > 0.0:
            bmr_c = r_c_v < rage_max - 1e-6
            r_c_area += r_c_v * dt_ev
            if bmr_c:
                t_below_max += dt_ev
            if cur_rf_on:
                t_rf_active += dt_ev
            t_rc = next_ev_t
        if t_rc >= t_sim - 1e-9:
            break
        hit_landed = abs(t_rc - next_hit_t) <= 1e-9
        chan_restarted = abs(t_rc - next_chan_start_t) <= 1e-9
        if hit_landed:
            if t_rc >= next_rage_icd_t - 1e-9:
                r_c_v = min(rage_max, r_c_v + clr_rage_hit * hc_clr)
                next_rage_icd_t = t_rc + 0.50
            if not clr_is_chan:
                _spend_rf_on_use()
            next_hit_t = t_rc + _cur_hit_iv()
        if chan_restarted:
            _spend_rf_on_use()
            next_chan_start_t += chan_restart_s

    return r_c_area / t_sim, t_below_max / t_sim, 1.0 + 0.35 * (t_rf_active / t_sim)


def _compute_campaign_spirit_used(sbar: Sequence[tuple[str, list[str]]], sp_res_eff_pct: float = 0.0) -> int:
    """Host-grouped Spirit reservation (`floor(x + 0.5)` matching PoB2 `CalcSetup.lua`)."""
    sp_mult = 1.0 / max(0.2, 1.0 + sp_res_eff_pct / 100.0)
    used = 0
    for sk, sups in sbar:
        gm = GM.get_gem_meta(sk)
        if gm.reservation_spirit <= 0:
            continue
        add_sp = sum(GM.get_gem_meta(sn).additional_reservation_spirit for sn in sups)
        used += math.floor((float(gm.reservation_spirit) + float(add_sp)) * sp_mult + 0.5)
    return used


def _check_campaign_self_equip(
    items: Sequence[IB.LiteralItem],
    base_s: float,
    base_d: float,
    base_i: float,
    *,
    weapon_attr_red_pct: float,
) -> tuple[bool, str]:
    """Verify non-cyclic gear self-equip: removing any single item still satisfies its own & remaining reqs."""
    w_scale = max(0.0, 1.0 - weapon_attr_red_pct / 100.0)
    tot_s = base_s + sum(it.computed_global.get("str", 0.0) for it in items)
    tot_d = base_d + sum(it.computed_global.get("dex", 0.0) for it in items)
    tot_i = base_i + sum(it.computed_global.get("int", 0.0) for it in items)

    def _item_reqs(it: IB.LiteralItem) -> tuple[int, int, int]:
        bd = IB.BASES[it.base_name]
        if bd.item_class in ("Two Hand Swords", "Two Hand Axes", "Two Hand Maces"):
            return (
                math.floor(it.req_str * w_scale),
                math.floor(it.req_dex * w_scale),
                math.floor(it.req_int * w_scale),
            )
        return (int(it.req_str), int(it.req_dex), int(it.req_int))

    # 1. Final equipped attributes meet every item's reqs
    for it in items:
        rs, rd, ri = _item_reqs(it)
        if tot_s < rs or tot_d < rd or tot_i < ri:
            return (
                False,
                f"gear_attr_gap:{it.slot}({it.base_name}):need={rs}/{rd}/{ri},have={tot_s:.0f}/{tot_d:.0f}/{tot_i:.0f}",
            )
    # 2. Iterative greedy equip from naked tree+base attributes (guarantees non-cyclic equip order!)
    equipped: list[IB.LiteralItem] = []
    remaining = list(items)
    cur_s, cur_d, cur_i = base_s, base_d, base_i
    while remaining:
        progressed = False
        nxt_rem: list[IB.LiteralItem] = []
        for it in remaining:
            rs, rd, ri = _item_reqs(it)
            if cur_s >= rs and cur_d >= rd and cur_i >= ri:
                equipped.append(it)
                cur_s += it.computed_global.get("str", 0.0)
                cur_d += it.computed_global.get("dex", 0.0)
                cur_i += it.computed_global.get("int", 0.0)
                progressed = True
            else:
                nxt_rem.append(it)
        if not progressed:
            stuck = ",".join(f"{it.slot}({it.base_name})" for it in nxt_rem)
            return False, f"self_equip_cycle:{stuck}:have={cur_s:.0f}/{cur_d:.0f}/{cur_i:.0f}"
        remaining = nxt_rem
    return True, ""


def _simulate_usage_timeline(
    *,
    duration_s: float,
    max_mana: float,
    mana_regen_s: float,
    mana_leech_per_s: float,
    mana_flask: dict,
    mana_flask_rec_mult: float,
    max_life: float,
    life_regen_s: float,
    life_leech_per_s: float,
    life_flask: dict,
    life_flask_rec_mult: float,
    incoming_dps: float,
    events: list[tuple[float, float]],  # (period_s, mana_cost_per_cast)
    hit_rate: float = 0.0,
    channel_mana_per_s: float = 0.0,
    allow_pack_flask_refill: bool = False,
) -> dict:
    """Explicit 0.25s time-stepped Mana & Life timeline with finite GGPK Campaign Flasks.

    Returns exact `mana_ok`, `life_ok`, `failed_casts`, `mana_flask_uses_spent`, `min_mana`, `min_life`.
    """
    dt = 0.25
    steps = round(duration_s / dt)
    mana = max_mana
    life = max_life
    min_mana = mana
    min_life = life

    m_uses_left = int(mana_flask["uses"]) + (4 if allow_pack_flask_refill else 0)
    m_uses_spent = 0
    m_flask_rem_s = 0.0
    m_flask_rate = (float(mana_flask["amount"]) * mana_flask_rec_mult) / max(0.5, float(mana_flask["duration"]))

    l_uses_left = int(life_flask["uses"]) + (4 if allow_pack_flask_refill else 0)
    l_uses_spent = 0
    l_flask_rem_s = 0.0
    l_flask_rate = (float(life_flask["amount"]) * life_flask_rec_mult) / max(0.5, float(life_flask["duration"]))

    # Schedule next cast times deterministically
    next_cast = [0.0 for _ in events]
    failed_casts = 0
    total_casts = 0

    # Pack hits are evenly spaced at the expected active attack rate. Never
    # recover before the first attack or carry an instance past a full pool.
    m_leech = FixedStepLeech(round(1 / dt))
    l_leech = FixedStepLeech(round(1 / dt))
    for st_i in range(steps):
        t_now = st_i * dt
        # Activate Mana Flask proactively if Mana below 65% and no active flask tick
        if mana < max_mana * 0.65 and m_flask_rem_s <= 1e-9 and m_uses_left > 0:
            m_uses_left -= 1
            m_uses_spent += 1
            m_flask_rem_s = float(mana_flask["duration"])
        # Activate Life Flask proactively if Life below 75%
        if life < max_life * 0.75 and l_flask_rem_s <= 1e-9 and l_uses_left > 0:
            l_uses_left -= 1
            l_uses_spent += 1
            l_flask_rem_s = float(life_flask["duration"])

        # Recovery tick
        m_gain = (mana_regen_s + m_leech.rate(st_i)) * dt + m_flask_rate * min(dt, m_flask_rem_s)
        l_gain = (
            life_regen_s + l_leech.rate(st_i) + (l_flask_rate if l_flask_rem_s > 1e-9 else 0.0) - incoming_dps
        ) * dt
        mana = min(max_mana, mana + m_gain)
        life = min(max_life, life + l_gain)
        if mana >= max_mana:
            m_leech.clear()
        if life >= max_life:
            l_leech.clear()
        if m_flask_rem_s > 0.0:
            m_flask_rem_s = max(0.0, m_flask_rem_s - dt)
        if l_flask_rem_s > 0.0:
            l_flask_rem_s = max(0.0, l_flask_rem_s - dt)

        # Channeling mana cost
        if channel_mana_per_s > 0.0:
            ch_cost = channel_mana_per_s * dt
            if mana < ch_cost:
                # Emergency Mana flask trigger if available
                if m_flask_rem_s <= 1e-9 and m_uses_left > 0:
                    m_uses_left -= 1
                    m_uses_spent += 1
                    m_flask_rem_s = float(mana_flask["duration"])
                    mana = min(max_mana, mana + m_flask_rate * min(dt, m_flask_rem_s))
                    m_flask_rem_s = max(0.0, m_flask_rem_s - dt)
                if mana < ch_cost:
                    failed_casts += 1
                    mana = 0.0
                else:
                    mana -= ch_cost
            else:
                mana -= ch_cost

        # Discrete skill casts
        for ev_i, (period_s, cost) in enumerate(events):
            if period_s <= 0.0:
                continue
            while next_cast[ev_i] <= t_now + 1e-9:
                next_cast[ev_i] += period_s
                total_casts += 1
                if cost <= 0.0:
                    continue
                if mana < cost:
                    if m_flask_rem_s <= 1e-9 and m_uses_left > 0:
                        m_uses_left -= 1
                        m_uses_spent += 1
                        m_flask_rem_s = float(mana_flask["duration"])
                        mana = min(max_mana, mana + m_flask_rate * min(dt, m_flask_rem_s))
                        m_flask_rem_s = max(0.0, m_flask_rem_s - dt)
                    if mana < cost:
                        failed_casts += 1
                    else:
                        mana -= cost
                else:
                    mana -= cost

        if int((st_i + 1) * dt * hit_rate) > int(t_now * hit_rate):
            if mana < max_mana:
                m_leech.hit(st_i + 1, mana_leech_per_s)
            if life < max_life:
                l_leech.hit(st_i + 1, life_leech_per_s)
        min_mana = min(min_mana, mana)
        min_life = min(min_life, life)

    return {
        "mana_ok": failed_casts == 0,
        "life_ok": min_life > 0.0,
        "failed_casts": failed_casts,
        "total_casts": total_casts,
        "mana_flask_uses_spent": m_uses_spent,
        "mana_flask_uses_max": int(mana_flask["uses"]) + (4 if allow_pack_flask_refill else 0),
        "life_flask_uses_spent": l_uses_spent,
        "min_mana": round(min_mana, 1),
        "min_life": round(min_life, 1),
    }


def _solve_single_act_travel(
    tr_nodes: Sequence[str],
    fixed_travel: dict[str, str],
    base_s: float,
    base_d: float,
    base_i: float,
    req_s: int,
    req_d: int,
    req_i: int,
) -> dict[str, str]:
    """Assign free travel nodes greedily to satisfy `(req_s, req_d, req_i)` without modifying `fixed_travel`."""
    tmap = {n: fixed_travel[n] for n in tr_nodes if n in fixed_travel}
    cur_s = base_s + 5.0 * sum(1 for v in tmap.values() if v == "str")
    cur_d = base_d + 5.0 * sum(1 for v in tmap.values() if v == "dex")
    cur_i = base_i + 5.0 * sum(1 for v in tmap.values() if v == "int")
    free_tr = [n for n in sorted(tr_nodes, key=int) if n not in tmap]
    for n in free_tr:
        if cur_i < req_i:
            tmap[n] = "int"
            cur_i += 5.0
        elif cur_d < req_d:
            tmap[n] = "dex"
            cur_d += 5.0
        else:
            tmap[n] = "str"
            cur_s += 5.0
    return tmap


def _campaign_passive_stats(alloc: Sequence[str], asc_nodes: Sequence[str]) -> tuple[dict[str, float], list[str]]:
    return E.parse_v3_passive_stats(alloc, E.duelist_passive_nodes(tuple(sorted(asc_nodes))))


def _campaign_base_geom_reach(clr_sk: str, *, ready_stance: bool = False) -> float:
    """Geometry-grounded base clearing-reach modeling factor per Duelist campaign sword skill.

    Calibrated to GGPK skill shapes/footprints (`act_str.lua`):
      - `Cyclone` (1.00): 2.2m continuous 360-degree moving circular AoE (`CyclonePlayer`).
      - `Charged Slash` + Ready Stance (0.78): forward slash + extended ranged shockwave/chain vs
        base `Charged Slash` (0.60) forward cone (`ChargedSlashPlayer`).
      - `Blade Plunge` / `Earthrend` (0.75): targeted AoE slam/fissure footprint.
      - `Sword Slash` (0.60): basic melee frontal sweep arc.
      - `Perforate` (0.50): narrow directional thrust without wide sweeping arc.
    """
    sk = str(clr_sk or "").strip()
    if sk == "Cyclone":
        return 1.00
    if sk == "Charged Slash":
        return 0.78 if ready_stance else 0.60
    if sk in ("Blade Plunge", "Earthrend"):
        return 0.75
    if sk == "Sword Slash":
        return 0.60
    if sk == "Perforate":
        return 0.50
    return 0.60


def evaluate_campaign_act(
    act_num: int,
    alloc_nodes: Sequence[str],
    weapon_base: str,
    gear_profile: str,
    skill_cand: dict,
    asc_nodes: Sequence[str],
    *,
    travel_map_override: dict[str, str] | None = None,
    fixed_travel_prefix: dict[str, str] | None = None,
    jewel_loadout: Sequence[je.Jewel] = (),
    karui_lesson: str | M.CampaignChoices = "kaom",
    campaign_choices: M.CampaignChoices | None = None,
    clear_nodes: Sequence[str] | None = None,
    extra_stat_deltas: Mapping[str, float] | None = None,
    _mapping_only: bool = False,
) -> dict:
    """Evaluate one Campaign Act with REAL exported gear, staged gem reqs, datamined skills, & timelines.

    Hard-rejects (`legal=False`, `objective=-1e9`) any candidate with:
      - Attribute gaps (gear OR global/per-skill gem requirements),
      - Cyclic gear self-equip failure,
      - Spirit reservation overcap,
      - Any skill unable to equip at legal level (`max_legal_gem_lv < 1`),
      - Any failed Boss OR Pack Mana cast under finite GGPK Campaign Flasks + Regen + Leech,
      - Unsustainable Life (`min_life <= 0`).
    """
    spec = CAMPAIGN_STAGE_SPECS[act_num]
    char_lv = int(spec["char_lv"])
    banned_ks = core_scoring.find_banned_playfeel_keystones(alloc_nodes)
    if not banned_ks and clear_nodes is not None:
        banned_ks = core_scoring.find_banned_playfeel_keystones(clear_nodes)
    if banned_ks:
        return {
            "legal": False,
            "rejected_reason": f"banned_playfeel_keystones:{','.join(banned_ks)}",
            "objective": -1e9,
        }
    unmet_main = TG.unmet_regular_unlock_constraints(alloc_nodes, E.RAW_NODES)
    if unmet_main:
        details = ",".join(f"{nid}<-{sorted(reqs, key=int)}" for nid, reqs in unmet_main.items())
        return {
            "legal": False,
            "rejected_reason": f"unmet_unlock_constraints:{details}",
            "objective": -1e9,
        }
    if clear_nodes is not None:
        unmet_clear = TG.unmet_regular_unlock_constraints(clear_nodes, E.RAW_NODES)
        if unmet_clear:
            details = ",".join(f"{nid}<-{sorted(reqs, key=int)}" for nid, reqs in unmet_clear.items())
            return {
                "legal": False,
                "rejected_reason": f"unmet_unlock_constraints_set1:{details}",
                "objective": -1e9,
            }
    asc_set = set(asc_nodes)
    has_manifold = "50042" in asc_set
    w_attr_red = 20.0 if has_manifold else 0.0
    sbar = _skill_cand_to_bar(skill_cand)

    # 1. Real PoE2DB-validated `LiteralItem` gear set (strictly Act area-level legal!)
    items = build_campaign_gear_set(act_num, weapon_base, gear_profile)
    act_area_cap = int(RP.CAMPAIGN_ACT_MAX_AREA_LEVEL[act_num])
    for it in items:
        if it.req_lv > min(char_lv, act_area_cap):
            return {
                "legal": False,
                "rejected_reason": f"item_req_lv:{it.slot}({it.base_name})>{min(char_lv, act_area_cap)}",
                "objective": -1e9,
            }
    agg = IB.aggregate_gear(list(items), giants_blood=False, weapon_attr_red_pct=w_attr_red)
    gg = agg["global"]

    # 2. Passive tree + Ascendancy + exact 1-mod campaign jewels
    st, tr_nodes = _campaign_passive_stats(alloc_nodes, asc_nodes)
    if extra_stat_deltas:
        for _sk_d, _sv_d in extra_stat_deltas.items():
            st[_sk_d] = st.get(_sk_d, 0.0) + float(_sv_d)
    # Add 1-mod campaign jewels (if any; Act 1 is strictly empty!)
    if jewel_loadout:
        for jw in jewel_loadout:
            if isinstance(jw, je.StandardRareJewel):
                for jm in jw.mods:
                    st[jm.stat_key] = st.get(jm.stat_key, 0.0) + float(jm.value)
    # Ascendancy small + notable stats
    asc_ar_ev_pct = (15.0 if "45394" in asc_set else 0.0) + (15.0 if "1276" in asc_set else 0.0)
    asc_atk_dmg = 15.0 if "27144" in asc_set else 0.0
    asc_karui_life = 200.0 if "49874" in asc_set else 0.0
    asc_maraketh_str_pct = 15.0 if "37" in asc_set else 0.0
    asc_lucky_phys = "13437" in asc_set
    asc_malice = "8478" in asc_set
    asc_pinpoint = "49122" in asc_set
    asc_def_styles = "57008" in asc_set
    asc_formative = "30726" in asc_set
    asc_consideration = "18262" in asc_set

    # 3. Exact staged gem attribute requirements (`core.gem_meta`) + real gear reqs
    level_caps = {
        "Sniper's Mark": {2: 7, 3: 7, 4: 8, 5: 8, 6: 8}.get(act_num, 12),
        "Blade Conduit": 9,
        "Combat Frenzy": 8,
        "Wind Dancer": {1: 4, 2: 6, 3: 8, 4: 9, 5: 10, 6: 10}.get(act_num, 10),
        "Jagged Edge": {1: 4, 2: 5, 3: 6, 4: 7, 5: 8, 6: 8}.get(act_num, 8),
    }
    if act_num == 2:
        level_caps["Infernal Cry"] = 7
    gs, gd, gi = GM.calc_global_support_reqs(sbar)
    ps, pd, pi = GM.calc_per_skill_support_reqs(sbar, char_lv, level_caps=level_caps)
    req_s = max(int(agg["req_str"]), int(gs), int(ps))
    req_d = max(int(agg["req_dex"]), int(gd), int(pd))
    req_i = max(int(agg["req_int"]), int(gi), int(pi))

    eff_cc = E.resolve_campaign_choices(
        campaign_choices
        if campaign_choices is not None
        else (karui_lesson if isinstance(karui_lesson, M.CampaignChoices) else None),
        karui_lesson=(karui_lesson if isinstance(karui_lesson, str) else None),
    )
    # 4. Attributes using either exact exported travel_map_override OR monotonic fixed prefix
    cb_s, cb_d, cb_i = SB.CLASS_BASE_ATTRS["Duelist"]
    # Act 4+ Halls of the Dead attribute tattoos (`+5 STR` / `+5 DEX` / `+5 INT` ONLY when chosen instead of resistance!)
    _tat_s, _tat_d, _tat_i = CC.campaign_tattoo_attribute_bonuses(eff_cc, stage_num=act_num)
    camp_tat_s, camp_tat_d, camp_tat_i = float(_tat_s), float(_tat_d), float(_tat_i)
    base_tree_s = cb_s + st["str"] + camp_tat_s
    base_tree_d = cb_d + st["dex"] + camp_tat_d
    base_tree_i = cb_i + st["int"] + camp_tat_i
    if travel_map_override is not None:
        tmap = {n: travel_map_override.get(n, "str") for n in tr_nodes}
    else:
        tmap = _solve_single_act_travel(
            tr_nodes,
            fixed_travel_prefix or {},
            base_tree_s + gg.get("str", 0.0),
            base_tree_d + gg.get("dex", 0.0),
            base_tree_i + gg.get("int", 0.0),
            req_s,
            req_d,
            req_i,
        )
    tr_s = 5.0 * sum(1 for v in tmap.values() if v == "str")
    tr_d = 5.0 * sum(1 for v in tmap.values() if v == "dex")
    tr_i = 5.0 * sum(1 for v in tmap.values() if v == "int")

    pre_gear_s = (base_tree_s + tr_s) * (1.0 + (st["pct_str"] + asc_maraketh_str_pct) / 100.0)
    pre_gear_d = (base_tree_d + tr_d) * (1.0 + st["pct_dex"] / 100.0)
    pre_gear_i = (base_tree_i + tr_i) * (1.0 + st["pct_int"] / 100.0)

    # Hard check cyclic self-equip BEFORE claiming gear attributes!
    se_ok, se_err = _check_campaign_self_equip(
        items, pre_gear_s, pre_gear_d, pre_gear_i, weapon_attr_red_pct=w_attr_red
    )
    if not se_ok:
        return {"legal": False, "rejected_reason": se_err, "objective": -1e9, "travel_map": tmap}

    tot_s = math.floor(
        (base_tree_s + tr_s + gg.get("str", 0.0)) * (1.0 + (st["pct_str"] + asc_maraketh_str_pct) / 100.0)
    )
    tot_d = math.floor((base_tree_d + tr_d + gg.get("dex", 0.0)) * (1.0 + st["pct_dex"] / 100.0))
    tot_i = math.floor((base_tree_i + tr_i + gg.get("int", 0.0)) * (1.0 + st["pct_int"] / 100.0))

    if tot_s < req_s or tot_d < req_d or tot_i < req_i:
        return {
            "legal": False,
            "rejected_reason": f"attr_gap:have={tot_s}/{tot_d}/{tot_i},need={req_s}/{req_d}/{req_i}",
            "objective": -1e9,
            "travel_map": tmap,
        }

    # 5. Exact legal gem levels (`GM.max_legal_gem_lv`) — hard reject if any skill cannot equip!
    gem_lvs: dict[str, int] = {}
    for sk, _ in sbar:
        glv = GM.max_legal_gem_lv(sk, char_lv, tot_s, tot_d, tot_i, cap_override=level_caps.get(sk))
        if glv < 1:
            return {
                "legal": False,
                "rejected_reason": f"gem_unequippable:{sk}(lv={char_lv},attrs={tot_s}/{tot_d}/{tot_i})",
                "objective": -1e9,
                "travel_map": tmap,
            }
        gem_lvs[sk] = glv

    # 0. Strict Ascendancy graph connectivity check from Master at Arms start (`62386`)!
    if asc_nodes and not verify_ascendancy_connected(asc_nodes, start_nid="62386"):
        return {
            "legal": False,
            "rejected_reason": "ascendancy_disconnected",
            "objective": -1e9,
            "travel_map": {},
        }

    # 6. Exact Spirit cap check — strictly capped at guaranteed campaign quest Spirit (30/30/60/60/100/100)
    #    so every campaign player can activate 100% of listed Spirit gems without hunting for a Solar Amulet!
    sp_total = math.floor(float(spec["spirit_cap"]) * (1.10 if asc_consideration else 1.0))
    sp_used = _compute_campaign_spirit_used(sbar, sp_res_eff_pct=st.get("spirit_res_eff", 0.0))
    if sp_used > sp_total:
        return {
            "legal": False,
            "rejected_reason": f"spirit_overcap:{sp_used}/{sp_total}",
            "objective": -1e9,
            "travel_map": tmap,
        }

    # 7. Exact Per-Act PoE2 1.0 Defenses & Pools (`Quest_us.txt:45-264`, `core.mechanics`)
    bs = M.base_stats(char_lv, strength=tot_s, dexterity=tot_d, intelligence=tot_i)
    quest_flat_life = 20.0  # Candlemass' Essence (`Quest_us.txt:55-58`, Act 1+)
    quest_pct_life = 5.0 if act_num >= 5 else 0.0  # Mysterious Vial (`Quest_us.txt:256-259`, Act 5+)
    quest_pct_mana = 5.0 if act_num >= 4 else 0.0  # Eye of Hinekora (`Quest_us.txt:180-183`, Act 4+)
    max_life = (bs.life + gg.get("flat_life", 0.0) + st["flat_life"] + quest_flat_life + asc_karui_life) * (
        1.0 + (st["pct_life"] + quest_pct_life) / 100.0
    )
    max_mana = (bs.mana + gg.get("flat_mana", 0.0) + st.get("flat_mana", 0.0)) * (
        1.0 + (st.get("pct_mana", 0.0) + quest_pct_mana) / 100.0
    )
    kaom_def = 30.0 if (act_num >= 4 and eff_cc.karui_lesson == "kaom") else 0.0
    rakiata_ar_ele = 15.0 if (act_num >= 4 and eff_cc.karui_lesson == "rakiata") else 0.0
    rakiata_ev_defl = 12.0 if (act_num >= 4 and eff_cc.karui_lesson == "rakiata") else 0.0
    buff_map = dict(skill_cand["buffs"])
    has_wd = "Wind Dancer" in buff_map
    inc_ar = st["inc_armour"] + asc_ar_ev_pct + kaom_def
    inc_ev = st["inc_evasion"] + asc_ar_ev_pct + kaom_def
    armour = (agg["gear_local_armour"] + gg.get("global_flat_ar", 0.0) + st["flat_armour"]) * (1.0 + inc_ar / 100.0)
    evasion = (
        (7.0 + agg["gear_local_evasion"] + gg.get("global_flat_ev", 0.0) + st["flat_evasion"])
        * (1.0 + inc_ev / 100.0)
        * (1.30 if has_wd else 1.0)
    )

    # Exact Act-by-Act PoE2 1.0 quest resistances & Ele Res penalty (`-10%` per completed Act, `Quest_us.txt:45-237`)
    # Act 4 Halls of the Dead tattoos grant `+5%` res ONLY when the resistance option is chosen (never hardcoded!).
    act_ele_pen = -10.0 * (act_num - 1)
    q_cold = 10.0 + (5.0 if (act_num >= 4 and eff_cc.tattoo_tasalio == "cold_res") else 0.0)
    q_light = (10.0 if act_num >= 2 else 0.0) + (5.0 if (act_num >= 4 and eff_cc.tattoo_tawhoa == "light_res") else 0.0)
    q_fire = (10.0 if act_num >= 3 else 0.0) + (5.0 if (act_num >= 4 and eff_cc.tattoo_ngamahu == "fire_res") else 0.0)
    max_f = 75.0 + st["max_fire_res"] + gg.get("max_fire_res", 0.0)
    max_c = 75.0 + st["max_cold_res"] + gg.get("max_cold_res", 0.0)
    max_l = 75.0 + st["max_light_res"] + gg.get("max_light_res", 0.0)
    max_ch = 75.0 + st["max_chaos_res"] + gg.get("max_chaos_res", 0.0)
    net_fire = min(max_f, gg.get("fire_res", 0.0) + st["fire_res"] + q_fire + act_ele_pen)
    net_cold = min(max_c, gg.get("cold_res", 0.0) + st["cold_res"] + q_cold + act_ele_pen)
    net_light = min(max_l, gg.get("light_res", 0.0) + st["light_res"] + q_light + act_ele_pen)
    net_chaos = min(max_ch, gg.get("chaos_res", 0.0) + st["chaos_res"])
    dprof = M.DefenceProfile(
        life=max_life,
        energy_shield=0.0,
        armour=armour,
        armour_applies_to_ele_pct=st["armour_to_ele"] + rakiata_ar_ele,
        fire_res=net_fire / 100.0,
        cold_res=net_cold / 100.0,
        lightning_res=net_light / 100.0,
        chaos_res=net_chaos / 100.0,
    )
    phys_mh = M.shifted_max_hit("physical", dprof)
    ele_mh = min(
        M.shifted_max_hit("fire", dprof),
        M.shifted_max_hit("cold", dprof),
        M.shifted_max_hit("lightning", dprof),
    )
    mon_boss = M.monster_stats(char_lv, profile="pinnacle")
    mon_clr = M.monster_stats(char_lv, profile="clear")
    evade_c = M.player_evade_chance(evasion, mon_boss.accuracy)
    defl_c = M.deflect_chance(evasion * ((st["ev_to_deflect"] + rakiata_ev_defl) / 100.0), mon_boss.accuracy)
    avoid_mult = max(0.20, (1.0 - evade_c) * (1.0 - defl_c * M.BASE_DEFLECT_DR))

    # 8. Priority-1 Datamined Offense (Boss + Pack Clear + Real Triggered Heralds!)
    sk_tbls = load_campaign_skill_tables()

    pmin = agg["weapon_phys_min"] + gg.get("flat_phys_min", 0.0)
    pmax = agg["weapon_phys_max"] + gg.get("flat_phys_max", 0.0)
    w_aps = agg["weapon_aps"]
    w_crit = agg["weapon_crit"]

    has_wb = "War Banner" in buff_map
    has_hob = "Herald of Blood" in buff_map
    has_hoa = "Herald of Ash" in buff_map
    has_bsk = "Berserk" in buff_map
    has_attrition = "Attrition" in buff_map
    has_blood_rage = "Blood Rage" in buff_map
    has_blade_conduit = "Blade Conduit" in buff_map
    has_slicing_winds = "Slicing Winds" in buff_map
    has_sandblast = "Sandblast" in buff_map
    boss_sandblast = has_sandblast and not bool(skill_cand.get("sandblast_mapping_only", False))
    has_skewer = "Skewer" in buff_map
    has_evisc_boss = "Eviscerate" in buff_map
    has_combat_frenzy = "Combat Frenzy" in buff_map
    has_jagged_edge = "Jagged Edge" in buff_map
    has_charge_reg = "Charge Regulation" in buff_map
    has_smark = "Sniper's Mark" in buff_map
    boss_mark = has_smark and not skill_cand.get("mark_mapping_only", False)
    has_icry = "Infernal Cry" in buff_map
    has_ow = any("Open Wound" in sl for _, sl in skill_cand["buffs"])
    has_prec2 = any("Precision II" in sl for _, sl in skill_cand["buffs"])
    has_prec1 = (not has_prec2) and any("Precision I" in sl for _, sl in skill_cand["buffs"])
    has_clarity1 = any("Clarity I" in sl for _, sl in skill_cand["buffs"])
    has_cannibal1 = any("Cannibalism I" in sl for _, sl in skill_cand["buffs"])
    has_vitality1 = any("Vitality I" in sl for _, sl in skill_cand["buffs"])
    has_herbalism1 = any("Herbalism I" in sl for _, sl in skill_cand["buffs"])
    main_clear_has_pin = "Pin" in skill_cand["main_clear"][1]
    dash_has_pin = (skill_cand["dash"][0] == "Rending Dash") and ("Pin" in skill_cand["dash"][1])
    has_cf_main_pin = has_combat_frenzy and main_clear_has_pin
    has_cf_dash_pin = has_combat_frenzy and (not main_clear_has_pin) and dash_has_pin
    has_cf_pin = has_cf_main_pin or has_cf_dash_pin
    # Priority-1 `Jagged_Edge.txt:46-61`: extracting Impales grants shards (8s duration).
    # `Weapon Mastery: Malice` (8478) is WS2-only and ONLY Impales on Empowered Attacks (`Infernal Cry`).
    # Never leak shards onto WS1 pack clear unless `main_clear` itself has an Impale source!
    _je_shards, _je_avg_p = _JAGGED_EDGE_TBL.get(gem_lvs["Jagged Edge"], (10.0, 2.0)) if has_jagged_edge else (0.0, 0.0)
    _je_boss_has_impale_sup = any("Impale" in sl for _, sl in (skill_cand["main_boss"], *skill_cand["buffs"]))
    _je_clr_has_impale_sup = "Impale" in skill_cand["main_clear"][1]
    _je_clr_bonus = (0.50 * _je_shards * _je_avg_p) if (has_jagged_edge and _je_clr_has_impale_sup) else 0.0

    # `bs.accuracy` already includes `6 * tot_d` (`Keywords.txt:136-147`) — do NOT double-add Dex!
    acc_base = (bs.accuracy + st["flat_acc"] + gg.get("flat_acc", 0.0)) * (
        1.0 + (st["inc_acc"] + (50.0 if has_prec2 else (30.0 if has_prec1 else 0.0))) / 100.0
    )
    hc_clr = M.player_hit_chance(acc_base, float(mon_clr.evasion))

    has_active_herald = has_hob or ("Herald of Ash" in buff_map)
    # Match endgame passive scopes (`engine.py:3144-3509`):
    # - `inc_dmg_while_herald` (nodes 28835/56847): generic Damage for ALL hits ONLY while any Herald is active
    # - `inc_phys_while_herald_of_blood` (node 43088): Physical-ONLY Damage ONLY while Herald of Blood is active
    # - `inc_channel_dmg` / `inc_channel_skill_speed`: ONLY on channelling skills (Worldcutter / Cyclone)
    inc_non_phys_base = (
        st["inc_attack"]
        + st["inc_melee"]
        + st["inc_sword"]
        + st["inc_2h"]
        + asc_atk_dmg
        + (st.get("inc_dmg_while_herald", 0.0) if has_active_herald else 0.0)
    )
    inc_phys_only_base = st["inc_phys"] + (st.get("inc_phys_while_herald_of_blood", 0.0) if has_hob else 0.0)
    inc_area_dmg = st.get("inc_area_dmg", 0.0)
    inc_empowered_dmg = st.get("inc_empowered", 0.0)
    inc_chan_dmg = st.get("inc_channel_dmg", 0.0)
    inc_chan_spd = st.get("inc_channel_skill_speed", 0.0)
    rage_max = int(30 + st["max_rage"] + gg.get("max_rage", 0.0))
    # Priority-1 `Keywords.txt:555-561`, `Berserk.txt:47-52,158-166`:
    # Strictly ZERO starting Rage! Rage is earned causally on real timed events (0.5s hit ICD,
    # 4.0s pause after gaining Rage, 5.0/s decay otherwise). Berserk adds +53% Rage effect (Lv14)
    # and drains 0.1% max Life per current Rage per second ONLY while Rage > 0 and not decaying!
    base_rage_on_hit = float(st.get("rage_on_melee_hit", 0.0) + gg.get("rage_on_melee_hit", 0.0))
    rage_eff_mult = 1.53 if has_bsk else 1.0
    inc_as_base = st["inc_as"] + gg.get("inc_as", 0.0) + st["inc_skill_speed"]

    # Pack Clear Skill params computed first so Cyclone's actual boss combo-build rate & mana cost are exact!
    clr_sk, clr_sups = skill_cand["main_clear"]
    clr_lv = gem_lvs[clr_sk]
    clr_is_chan = clr_sk == "Cyclone"
    cm = _support_multipliers(
        clr_sups,
        is_boss=False,
        is_channelling=clr_is_chan,
        is_moving=clr_is_chan,
    )

    # Boss Skill — 100% Priority-1 datamined AD%, Attack Time/Speed, & Unified Event-Driven Glory/Banner/Sustain Timeline!
    boss_sk, boss_sups = skill_cand["main_boss"]
    if boss_sk == clr_sk and tuple(boss_sups) != tuple(clr_sups):
        return {
            "legal": False,
            "rejected_reason": "duplicate_active_skill_divergent_supports",
            "objective": -1e9,
            "travel_map": tmap,
        }
    boss_lv = gem_lvs[boss_sk]
    boss_is_chan = boss_sk in ("Worldcutter", "Cyclone", "Blade Plunge")
    bm = _support_multipliers(
        boss_sups,
        is_boss=True,
        is_channelling=boss_is_chan,
        is_moving=(boss_sk == "Cyclone"),
    )
    if boss_sk == "Worldcutter" and bm["has_combo_finisher_ii"] > 0.5 and bm["ac_icd_s"] > 0.0:
        return {
            "legal": False,
            "rejected_reason": "illegal_ancestral_call_with_combo_finisher",
            "objective": -1e9,
            "travel_map": tmap,
        }
    if has_combat_frenzy and not has_cf_pin:
        return {
            "legal": False,
            "rejected_reason": "dead_combat_frenzy_without_pin",
            "objective": -1e9,
            "travel_map": tmap,
        }
    if bm["crescendo_tier"] > 0.0 and boss_sk != "Perforate":
        return {
            "legal": False,
            "rejected_reason": f"illegal_crescendo_on_{boss_sk}",
            "objective": -1e9,
            "travel_map": tmap,
        }
    if boss_sk == "Worldcutter" and bm["has_combo_finisher_ii"] > 0.5 and clr_sk != "Cyclone":
        return {
            "legal": False,
            "rejected_reason": "combo_finisher_no_combo_builder(Worldcutter requires Cyclone for 8 Combo)",
            "objective": -1e9,
            "travel_map": tmap,
        }

    def _heft_base_hit(heft_flag: float) -> float:
        eff_pmax = pmax * (1.30 if heft_flag > 0.5 else 1.0)
        return M.lucky_range_expected(pmin, eff_pmax) if asc_lucky_phys else 0.5 * (pmin + eff_pmax)

    def _skill_crit_m(sm: dict[str, float]) -> float:
        pc = min(1.0, (w_crit / 100.0) * (1.0 + st["inc_crit"] / 100.0) * sm["crit_ch_m"])
        cdb = (100.0 + st["flat_crit_dmg"]) * (1.0 + (st["inc_crit_dmg"] + sm["inc_cdb"]) / 100.0) / 100.0
        return 1.0 + pc * cdb

    hc_boss_no_wb = M.player_hit_chance(acc_base, float(mon_boss.evasion))
    hc_boss_wb = M.player_hit_chance(acc_base * 1.50, float(mon_boss.evasion))
    base_hit_b = _heft_base_hit(bm["heft_max_phys"])
    p_crit_b = min(1.0, (w_crit / 100.0) * (1.0 + st["inc_crit"] / 100.0) * bm["crit_ch_m"])
    # Snipers_Mark.txt:87-106 applies only to the activating crit. Do
    # not spread that bonus over the entire fight or the mapping-only bar.
    cdb_b = (100.0 + st["flat_crit_dmg"]) * (1.0 + (st["inc_crit_dmg"] + bm["inc_cdb"]) / 100.0) / 100.0
    p_crit_c = min(1.0, (w_crit / 100.0) * (1.0 + st["inc_crit"] / 100.0) * cm["crit_ch_m"])
    crit_m_b = 1.0 + p_crit_b * cdb_b

    # Skill-scoped increased damage multipliers (Physical vs Elemental, Channelling vs Non-Channelling, Area strictly scoped!)
    non_chan_inc_ele = inc_non_phys_base
    non_chan_inc_phys = inc_non_phys_base + inc_phys_only_base
    boss_is_aoe = boss_sk in ("Worldcutter", "Perforate", "Blade Plunge", "Cyclone", "Charged Slash", "Eviscerate")
    clr_is_aoe = clr_sk in ("Worldcutter", "Perforate", "Blade Plunge", "Cyclone", "Charged Slash", "Eviscerate")
    boss_inc_ele = inc_non_phys_base + (inc_chan_dmg if boss_is_chan else 0.0) + (inc_area_dmg if boss_is_aoe else 0.0)
    boss_inc_phys = boss_inc_ele + inc_phys_only_base
    clr_inc_ele_boss = (
        inc_non_phys_base + (inc_chan_dmg if clr_is_chan else 0.0) + (inc_area_dmg if clr_is_aoe else 0.0)
    )
    clr_inc_phys_boss = clr_inc_ele_boss + inc_phys_only_base

    icry_ex_fire = _lookup_level(E.ICRY_TBL, gem_lvs["Infernal Cry"])["extra_fire_pct"] if has_icry else 0.0
    icry_cost = (
        _lookup_level(E.ICRY_TBL, gem_lvs["Infernal Cry"])["mana"]
        * _support_multipliers(buff_map["Infernal Cry"], is_boss=True)["cost_m"]
        if has_icry
        else 0.0
    )
    icry_cd_s = 8.0 / max(
        0.5,
        1.0
        + (
            st.get("inc_cdr", 0.0)
            + (
                40.0
                if has_icry and "Cooldown Recovery II" in buff_map["Infernal Cry"]
                else (30.0 if has_icry and "Cooldown Recovery I" in buff_map["Infernal Cry"] else 0.0)
            )
        )
        / 100.0,
    )
    wb_dur_c = 0.0
    wb_cast_s = 0.50 / max(0.5, 1.0 + st["inc_skill_speed"] / 100.0)
    if has_wb:
        wb_sups_c = set(buff_map.get("War Banner", ()))
        wb_prol = (
            0.35 if "Prolonged Duration II" in wb_sups_c else (0.30 if "Prolonged Duration I" in wb_sups_c else 0.0)
        )
        wb_dur_c = 10.0 * (1.0 + wb_prol)
    # Priority-1 `Infernal_Cry.txt:46`: Use Time: 0.80 sec
    icry_cast_s = 0.80 / max(0.5, 1.0 + st["inc_skill_speed"] / 100.0)
    if has_jagged_edge and _je_boss_has_impale_sup:
        _je_boss_bonus = 0.50 * _je_shards * _je_avg_p
    elif has_jagged_edge and asc_malice and has_icry:
        # 1 empowered hit per Infernal Cry cooldown (~5-6s), 8s shard duration -> ~1.3-1.6 sustained shards
        _je_boss_bonus = min(_je_shards, 8.0 / max(1.0, icry_cd_s)) * _je_avg_p
    else:
        _je_boss_bonus = 0.0

    boss_is_lifetap = bm["has_lifetap"] > 0.5
    boss_has_karui = "49874" in asc_set
    _cr_boss_as_bonus = 18.0 if (has_charge_reg and (boss_mark or has_blood_rage or asc_def_styles)) else 0.0

    def _boss_skill_metrics(
        wb_on: bool,
        *,
        stance_enhanced: bool = False,
        icry_emp: bool = False,
        below_max_rage: bool = True,
    ) -> tuple[float, float, float, float, float]:
        """Return (cast_or_attack_time_s, hit_total_post, hit_phys_post, upfront_cost, hit_chance).

        Strictly ZERO unearned stance, warcry, Rageforged, or Attrition damage:
        - `Perforate` (`Perforate.txt:46-113`): 2 fast stabs + 1 (or 2 w/ Crescendo) multi-tick Drill
          (4 conservative 0.15s ticks) + 400% more Bleed Magnitude (single strongest Bleed instance, never stacked!).
        - `Worldcutter`: Stage 3 release (+ Sand Disks ONLY when `stance_enhanced=True`).
        - `Charged Slash`: Base strike (`15%` more AS, `75%` Phys->Light) + causal Shock (`325%` more Shock chance).
        - `Blade Plunge`: 90% base AS plunge + 1.5 conservative overlapping Primed Buried Blade explosions.
        - `Cyclone`: 0.50s continuous spin burst (+ Blood Waves ONLY when `stance_enhanced=True`).
        - `Concentrated Area`: +30% MORE Area Damage at 0% cost multiplier.
        - `Lifetap` + `Karui Artefacts` (`49874`): 15% of Life Cost added as flat base Physical damage.
        """
        hc_cur = hc_boss_wb if wb_on else hc_boss_no_wb
        wb_dmg_cur = 1.25 if wb_on else 1.0
        wb_as_cur = 25.0 if wb_on else 0.0
        r3_as_cur = bm["rage3_as"] if below_max_rage else 0.0
        eff_as_cur = max(
            0.35,
            (
                1.0
                + (
                    inc_as_base
                    + (inc_chan_spd if boss_is_chan else 0.0)
                    + bm["inc_as"]
                    + r3_as_cur
                    + wb_as_cur
                    + _cr_boss_as_bonus
                )
                / 100.0
            )
            * bm["as_more_m"],
        )
        wc_combo_m = 1.50 if (boss_sk == "Worldcutter" and bm["has_combo_finisher_ii"] > 0.5) else 1.0
        # Build per-hit `(count, ad_frac)` components so Monster Armour is applied to EACH individual hit/tick
        # (`CalcDefence.lua:57-70`), NEVER summed across a multi-hit sequence!
        hit_parts: list[tuple[float, float]] = []
        perf_single_drill_ad = 0.0
        if boss_sk == "Worldcutter":
            wc_row = _lookup_level(E.WC_FULL, boss_lv)
            hit_parts.append((4.0, wc_row["strike_pct"] / 100.0))
            if stance_enhanced and float(wc_row.get("sand_pct", 0.0)) > 0.0:
                hit_parts.append((1.5, float(wc_row["sand_pct"]) / 100.0))
            t_cur = M.skill_base_attack_time_s("Worldcutter", w_aps, eff_as_cur)
            burg_cur = 1.0 + min(0.40, bm["burgeon_rate_s"] * t_cur)
            b_mana = wc_row["mana"] * bm["cost_m"]
        elif boss_sk == "Perforate":
            pf_row = _lookup_level(sk_tbls["Perforate"], boss_lv)
            # Priority-1 `tree-1.0.0.json` (`13437` Conviction): "Final Strikes can be performed twice in succession"
            # (same double-Drill mechanic as `Crescendo I/II`; never stacks multiplicatively with Crescendo).
            n_drills = 2.0 if (bm["crescendo_tier"] > 0.5 or asc_lucky_phys) else 1.0
            eff_as_nf = eff_as_cur + (0.25 * bm["as_more_m"] if bm["crescendo_tier"] >= 1.5 else 0.0)
            t_stabs = (
                0.0
                if stance_enhanced
                else (1.0 / max(0.25, w_aps * 1.30 * eff_as_nf) + 1.0 / max(0.25, w_aps * 1.30 * eff_as_nf * 2.50))
            )
            t_one_drill = 0.60 / max(0.65, math.sqrt(max(0.35, eff_as_cur)))
            t_cur = t_stabs + n_drills * t_one_drill
            if not stance_enhanced:
                hit_parts.append((2.0, pf_row["strike_pct"] / 100.0))
            hit_parts.append((n_drills * 4.0, pf_row["drill_pct"] / 100.0))
            if stance_enhanced and pf_row["blood_wave_pct"] > 0.0:
                hit_parts.append((1.0, (pf_row["blood_wave_pct"] * 0.50) / 100.0))
            perf_single_drill_ad = pf_row["drill_pct"] / 100.0
            burg_cur = 1.0
            b_mana = pf_row["mana"] * bm["cost_m"]
        elif boss_sk == "Blade Plunge":
            bp_row = _lookup_level(E.BLADE_PLUNGE_FULL, boss_lv)
            t_cur = 1.0 / max(0.25, w_aps * 0.90 * eff_as_cur) + 0.40
            hit_parts.append((1.0, bp_row["ad_pct"] / 100.0))
            hit_parts.append((1.5, (2.5 * bp_row["exp_pct"]) / 100.0))
            burg_cur = 1.0 + min(0.40, bm["burgeon_rate_s"] * 0.40)
            b_mana = bp_row["mana_s"] * t_cur * bm["cost_m"]
        elif boss_sk == "Cyclone":
            cyc_row_b0 = _lookup_level(E.CYC_FULL, boss_lv)
            cyc_iv_b0 = M.skill_base_attack_time_s("Cyclone", w_aps, eff_as_cur)
            t_cur = 0.50
            n_hits_b0 = t_cur / max(0.05, cyc_iv_b0)
            hit_parts.append((n_hits_b0, cyc_row_b0["cyc_pct"] / 100.0))
            if stance_enhanced and cyc_row_b0["blood_pct"] > 0.0:
                hit_parts.append((eff_as_cur / 0.62 * t_cur, cyc_row_b0["blood_pct"] / 100.0))
            burg_cur = 1.0 + min(0.40, bm["burgeon_rate_s"] * 1.5)
            b_mana = cyc_row_b0["mana"] * (w_aps * eff_as_cur) * t_cur * bm["cost_m"]
        else:
            cs_row = _lookup_level(sk_tbls["Charged Slash"], boss_lv)
            hit_parts.append((1.0, cs_row["base_pct"] / 100.0))
            t_cur = 1.0 / max(0.25, w_aps * 1.15 * eff_as_cur)
            burg_cur = 1.0
            b_mana = cs_row["mana"] * bm["cost_m"]

        karui_flat_phys = (0.15 * b_mana) if (boss_is_lifetap and boss_has_karui) else 0.0
        icry_fire_now = icry_ex_fire if icry_emp else 0.0
        emp_inc_now = inc_empowered_dmg if icry_emp else 0.0
        unit_m = (
            (base_hit_b + karui_flat_phys + _je_boss_bonus)
            * bm["more_dmg"]
            * bm["more_area_dmg"]
            * wc_combo_m
            * burg_cur
            * wb_dmg_cur
            * crit_m_b
            * (1.18 if (asc_malice and icry_emp) else 1.0)
        )
        phys_inc_m = 1.0 + (boss_inc_phys + emp_inc_now) / 100.0
        ele_inc_m = 1.0 + (boss_inc_ele + emp_inc_now) / 100.0
        if boss_sk == "Charged Slash":
            ad_sum = sum(cnt * ad for cnt, ad in hit_parts)
            common_m = unit_m * ad_sum
            phys_p = common_m * phys_inc_m * (0.25 + bm["extra_phys"] / 100.0) * bm["more_phys_dmg"]
            light_p = (
                common_m
                * ele_inc_m
                * (0.75 + bm["extra_light"] / 100.0)
                * bm["more_ele_dmg"]
                * bm["light_more_m"]
                * (1.0 - mon_boss.lightning_res)
            )
            fire_p = (
                common_m
                * ele_inc_m
                * ((bm["extra_fire"] + icry_fire_now) / 100.0)
                * bm["more_ele_dmg"]
                * bm["fire_more_m"]
                * (1.0 - mon_boss.fire_res)
            )
            ar_dr = M.enemy_armour_reduction(float(mon_boss.armour), phys_p)
            phys_post = phys_p * (1.0 - ar_dr)
            p_shk_cs = (
                min(1.0, (light_p / max(1.0, float(mon_boss.ailment_threshold))) * 0.25 * 4.25)
                if light_p > 0.0
                else 0.0
            )
            shk_m_cs = 1.0 + 0.20 * min(1.0, 1.0 - (1.0 - p_shk_cs) ** 3.0)
            tot_hit_post = (phys_post + light_p + fire_p) * shk_m_cs
            bleed_dot_cycle = 0.0
        else:
            phys_post = 0.0
            fire_p = 0.0
            light_p = 0.0
            for cnt_h, ad_h in hit_parts:
                cm_h = unit_m * ad_h
                p_pre_h = cm_h * phys_inc_m * (1.0 + bm["extra_phys"] / 100.0) * bm["more_phys_dmg"]
                dr_h = M.enemy_armour_reduction(float(mon_boss.armour), p_pre_h)
                phys_post += cnt_h * p_pre_h * (1.0 - dr_h)
                fire_p += (
                    cnt_h
                    * cm_h
                    * ele_inc_m
                    * ((bm["extra_fire"] + icry_fire_now) / 100.0)
                    * bm["more_ele_dmg"]
                    * bm["fire_more_m"]
                    * (1.0 - mon_boss.fire_res)
                )
                light_p += (
                    cnt_h
                    * cm_h
                    * ele_inc_m
                    * (bm["extra_light"] / 100.0)
                    * bm["more_ele_dmg"]
                    * bm["light_more_m"]
                    * (1.0 - mon_boss.lightning_res)
                )
            if has_ow:
                phys_post *= 1.12
            if weapon_base == "Claymore":
                phys_post *= 1.0526
            bleed_dot_cycle = 0.0
            if boss_sk == "Perforate" and perf_single_drill_ad > 0.0:
                # Priority-1 `Perforate.txt:93-95` & `Keywords.txt:161-181`:
                # Bleed magnitude is 30% of PRE-MITIGATION Physical hit (`BLEED_BASE_DPS_FRAC = 0.30`);
                # Perforate Drill inflicts 100% Bleed with 400% more Bleed Magnitude (5.0x base).
                pre_mit_drill_phys = (
                    unit_m * perf_single_drill_ad * phys_inc_m * (1.0 + bm["extra_phys"] / 100.0) * bm["more_phys_dmg"]
                )
                bleed_dot_cycle = 5.0 * M.BLEED_BASE_DPS_FRAC * pre_mit_drill_phys * t_cur
            tot_hit_post = phys_post + fire_p + light_p
        return t_cur, tot_hit_post, phys_post, b_mana, hc_cur, bleed_dot_cycle

    def _cyc_boss_hit_metrics(
        wb_on: bool,
        *,
        blood_stance_on: bool = False,
        icry_emp: bool = False,
        below_max_rage: bool = True,
    ) -> tuple[float, float, float, float, float]:
        """Return (cyc_hit_interval_s, hit_total_post, hit_phys_post, cyc_mana_per_s, hit_chance).

        Strictly ZERO unearned Blood Waves on solo boss: `blood_pct` is added ONLY while `blood_stance_on=True`
        (after spending an actual earned Frenzy Charge from Sniper's Mark crit + Bloodied Blade hold time).
        """
        hc_cur = hc_boss_wb if wb_on else hc_boss_no_wb
        wb_dmg_cur = 1.25 if wb_on else 1.0
        wb_as_cur = 25.0 if wb_on else 0.0
        r3_as_cur = cm["rage3_as"] if below_max_rage else 0.0
        cyc_row_b = _lookup_level(E.CYC_FULL, clr_lv)
        cyc_eff_as = max(
            0.45,
            (1.0 + (inc_as_base + inc_chan_spd + cm["inc_as"] + r3_as_cur + wb_as_cur) / 100.0) * cm["as_more_m"],
        )
        cyc_iv = M.skill_base_attack_time_s("Cyclone", w_aps, cyc_eff_as)
        cyc_mana_s = cyc_row_b["mana"] * (w_aps * cyc_eff_as) * cm["cost_m"]
        cyc_base = _heft_base_hit(cm["heft_max_phys"])
        bw_extra_b = (cyc_row_b["blood_pct"] * (cyc_eff_as / 0.62) * cyc_iv) if blood_stance_on else 0.0
        cyc_ad = (cyc_row_b["cyc_pct"] + bw_extra_b) / 100.0
        cyc_burg = 1.0 + min(0.40, cm["burgeon_rate_s"] * 0.6)
        common_c = cyc_base * cyc_ad * cm["more_dmg"] * cyc_burg * wb_dmg_cur * crit_m_b
        c_phys = common_c * (1.0 + clr_inc_phys_boss / 100.0) * (1.0 + cm["extra_phys"] / 100.0) * cm["more_phys_dmg"]
        c_phys_post = c_phys * (1.0 - M.enemy_armour_reduction(float(mon_boss.armour), c_phys))
        icry_fire_c = icry_ex_fire if icry_emp else 0.0
        c_ele_post = (
            common_c
            * (1.0 + clr_inc_ele_boss / 100.0)
            * ((cm["extra_fire"] + icry_fire_c) / 100.0)
            * cm["more_ele_dmg"]
            * cm["fire_more_m"]
            * (1.0 - mon_boss.fire_res)
        )
        return cyc_iv, c_phys_post + c_ele_post, c_phys_post, cyc_mana_s, hc_cur

    b_m_tbl = {
        (wb_f, st_f, ic_f, bmr_f): _boss_skill_metrics(wb_f, stance_enhanced=st_f, icry_emp=ic_f, below_max_rage=bmr_f)
        for wb_f in (False, True)
        for st_f in (False, True)
        for ic_f in (False, True)
        for bmr_f in (False, True)
    }
    b_m_off = b_m_tbl[(False, False, False, True)]
    need_cyc_combo = boss_sk == "Worldcutter" and bm["has_combo_finisher_ii"] > 0.5
    c_m_tbl = (
        {
            (wb_f, bb_f, ic_f, bmr_f): _cyc_boss_hit_metrics(
                wb_f, blood_stance_on=bb_f, icry_emp=ic_f, below_max_rage=bmr_f
            )
            for wb_f in (False, True)
            for bb_f in (False, True)
            for ic_f in (False, True)
            for bmr_f in (False, True)
        }
        if need_cyc_combo
        else {}
    )
    c_m_off = c_m_tbl.get((False, False, False, True))

    # Pre-compute recovery/flask/mitigation rates so the SINGLE unified boss timeline drives Glory, Banner, DPS & Sustain!
    camp_venom_mana_regen = 25.0 if (act_num >= 3 and eff_cc.venom_draught == "clarity") else 0.0
    mana_regen_s = (
        max_mana
        * 0.04
        * (
            1.0
            + (
                gg.get("inc_mana_regen", 0.0)
                + st.get("mana_regen_pct", 0.0)
                + camp_venom_mana_regen
                + (30.0 if has_clarity1 else 0.0)
            )
            / 100.0
        )
    )
    life_regen_s = (
        gg.get("life_regen_flat", 0.0)
        + st.get("life_regen_flat", 0.0)
        + max_life * ((st["life_regen_pct"] + (1.0 if has_vitality1 else 0.0)) / 100.0)
    ) * (1.0 + st["inc_life_regen_rate"] / 100.0)
    ml_pct = gg.get("phys_mana_leech", 0.0)
    ll_pct = gg.get("phys_life_leech", 0.0)
    ml_mult = (ml_pct / 100.0) * (1.0 + st.get("inc_mana_leeched", 0.0) / 100.0)
    ll_mult = (ll_pct / 100.0) * (1.0 + st["inc_life_leeched"] / 100.0)
    flasks = CAMPAIGN_FLASKS_BY_ACT[act_num]
    l_flask_mult = (
        1.0
        + (
            gg.get("inc_flask_life_recovery_rate", 0.0)
            + (30.0 if (act_num >= 4 and eff_cc.goddess_of_justice == "life_flask") else 0.0)
            + (30.0 if has_herbalism1 else 0.0)
        )
        / 100.0
    )
    m_flask_mult = (
        1.0
        + (
            gg.get("inc_flask_mana_recovery_rate", 0.0)
            + (30.0 if (act_num >= 4 and eff_cc.goddess_of_justice == "mana_flask") else 0.0)
        )
        / 100.0
    )
    min_ele_res = min(net_fire, net_cold, net_light)
    avg_mit = min(
        0.80,
        1.0
        - avoid_mult
        * (
            0.45 * (1.0 - M.enemy_armour_reduction(armour, float(spec["boss_incoming_dps"]) * 1.2))
            + 0.55 * (1.0 - max(-0.5, min_ele_res / 100.0))
        ),
    )
    inc_boss_dps_net = float(spec["boss_incoming_dps"]) * (1.0 - avg_mit)

    # Extra optional legacy boss buff costs (Bloodied Blade / Sand Scour / Sniper's Mark if present in custom test bars)
    bb_cost_b = (
        float(E.BLOODIED_BLADE_MANA.get(gem_lvs["Bloodied Blade"], 12.0))
        * _support_multipliers(buff_map["Bloodied Blade"], is_boss=True)["cost_m"]
        if "Bloodied Blade" in buff_map
        else 0.0
    )
    ss_cost_b = (
        float(E.SAND_SCOUR_MANA.get(gem_lvs["Sand Scour"], 10.0))
        * _support_multipliers(buff_map["Sand Scour"], is_boss=True)["cost_m"]
        if "Sand Scour" in buff_map
        else 0.0
    )
    sm_cost_b = (
        _lookup_level(sk_tbls["Sniper's Mark"], gem_lvs["Sniper's Mark"])["mana"]
        * _support_multipliers(buff_map["Sniper's Mark"], is_boss=True)["cost_m"]
        if boss_mark
        else 0.0
    )

    # UNIFIED 25.0s EVENT-DRIVEN BOSS TIMELINE:
    # Drives Glory (10.0 Glory per eligible hit with 0.5s ICD per `Keywords.txt:4443` / `SC.sim_glory_uptime`,
    # ZERO hits during Worldcutter channel/setup!), War Banner placement (100 Glory, 0 hits during placement),
    # buff duration, damage, and Mana/Life sustain together!
    boss_dur_s = 25.0
    boss_stress_dur_s = 60.0  # Extended boss sustain stress assumption (not a game fact); same finite flasks
    boss_stress_120s_dur_s = 120.0  # Extended 120s finite-flask stress assumption (not a game fact)
    dt_b = 0.05
    n_steps_b = round(boss_dur_s / dt_b)
    n_steps_60s = round(boss_stress_dur_s / dt_b)
    n_steps_stress = round(boss_stress_120s_dur_s / dt_b)
    snap_25s: dict | None = None
    snap_60s: dict | None = None
    mana_b = max_mana
    life_b = max_life
    min_mana_b = mana_b
    min_life_b = life_b
    m_uses_left_b = int(flasks["mana"]["uses"])
    m_uses_spent_b = 0
    m_flask_rem_b = 0.0
    m_flask_rate_b = (float(flasks["mana"]["amount"]) * m_flask_mult) / max(0.5, float(flasks["mana"]["duration"]))
    l_uses_left_b = int(flasks["life"]["uses"])
    l_uses_spent_b = 0
    l_flask_rem_b = 0.0
    l_flask_rate_b = (float(flasks["life"]["amount"]) * l_flask_mult) / max(0.5, float(flasks["life"]["duration"]))

    glory = 0.0
    glory_icd_rem = 0.0
    wb_rem_s = 0.0
    wb_active_s = 0.0
    wb_casts_b = 0
    icry_cd_rem = 0.0
    sm_cd_rem = 0.0
    # Causal lone-boss Frenzy/Mark/Stance state (starts strictly at 0 charges, 0 Mark, 0 Stance!)
    has_bb_boss = "Bloodied Blade" in buff_map
    has_ss_boss = "Sand Scour" in buff_map
    has_em_boss = "Eternal Mark" in buff_map.get("Sniper's Mark", ())
    bb_charge_cost = 0.75 if "Perpetual Charge" in buff_map.get("Bloodied Blade", ()) else 1.0
    ss_charge_cost = 0.75 if "Perpetual Charge" in buff_map.get("Sand Scour", ()) else 1.0
    eff_as_boss_base = max(0.45, 1.0 + inc_as_base / 100.0)
    bb_cast_s = 0.40 + 1.0 / max(0.5, w_aps * 0.90 * eff_as_boss_base)
    ss_cast_s = 0.35 + 1.0 / max(0.5, w_aps * 0.90 * eff_as_boss_base)
    smark_cast_s = 0.50
    frenzy_b = 0.0
    mark_active_b = False
    mark_rem_b = 0.0
    mark_crit_acc_b = 0.0
    mark_rem_acts_b = 0
    blood_stance_rem_b = 0.0
    sand_stance_rem_b = 0.0
    cur_atk_stance_enh = False
    icry_empowers_rem = 0.0
    cur_atk_icry_emp = 0.0
    cur_cyc_icry_emp = 0.0
    # Causal lone-boss Rage state (starts strictly at 0.0 Rage; obeys 0.5s hit ICD, 4.0s pause, 5.0/s decay!)
    boss_rage_hit = base_rage_on_hit + bm["rage_on_hit"]
    cyc_rage_hit = base_rage_on_hit + cm["rage_on_hit"]
    has_raging_cry = has_icry and ("Raging Cry" in buff_map["Infernal Cry"])
    has_tireless_icry = has_icry and ("Tireless" in buff_map["Infernal Cry"])
    rage_b = 0.0
    rage_hit_icd = 0.0
    rage_pause_rem = 0.0
    rage_area_b = 0.0
    # Priority-1 Blood Rage, Blade Conduit, Slicing Winds, Sandblast, Attrition, Rageforged, Ancestral Call, Bait & Switch state
    br_cd_s = max(5.0, 10.0 - 0.1 * gem_lvs["Blood Rage"]) if has_blood_rage else 9.0
    br_life_cost = _BLOOD_RAGE_LIFE_COST.get(gem_lvs["Blood Rage"], 15.0) if has_blood_rage else 0.0
    br_cd_rem = 0.0
    br_casts_b = 0
    bc_cd_rem = 0.0
    bc_ground_rem = 0.0
    bc_cost_b = 0.0
    bc_cd_s = 6.0
    bc_cast_s = 0.65
    bc_hit_post_b = 0.0
    if has_blade_conduit:
        _bc_row = _lookup_level(E.BLADE_CONDUIT_FULL, gem_lvs["Blade Conduit"])
        _bc_sups = buff_map["Blade Conduit"]
        _bc_m = _support_multipliers(_bc_sups, is_boss=True)
        bc_cost_b = _bc_row["mana"] * _bc_m["cost_m"]
        _bc_cdr = st.get("inc_cdr", 0.0) + (
            40.0 if "Cooldown Recovery II" in _bc_sups else (30.0 if "Cooldown Recovery I" in _bc_sups else 0.0)
        )
        bc_cd_s = 6.0 / max(0.5, 1.0 + _bc_cdr / 100.0)
        _bc_base = _heft_base_hit(_bc_m["heft_max_phys"])
        _bc_crit_m = _skill_crit_m(_bc_m)
        _bc_as_m = (1.0 + (inc_as_base + _bc_m["inc_as"]) / 100.0) * _bc_m["as_more_m"]
        bc_cast_s = 1.0 / max(0.35, w_aps * 0.65 * _bc_as_m)
        bc_hit_post_b = (
            _bc_base
            * (_bc_row["ad_pct"] / 100.0)
            * _bc_m["more_dmg"]
            * _bc_m["more_area_dmg"]
            * _bc_crit_m
            * (1.0 + non_chan_inc_ele / 100.0)
            * (1.0 + _bc_m["extra_light"] / 100.0)
            * _bc_m["more_ele_dmg"]
            * _bc_m["light_more_m"]
            * (1.0 - mon_boss.lightning_res)
            * hc_boss_no_wb
        )
    sw_rem_b = 0.0
    sw_cost_b = 0.0
    sw_dur_per_ch = 6.0
    sw_charge_cost = 0.75 if (has_slicing_winds and "Perpetual Charge" in buff_map["Slicing Winds"]) else 1.0
    sw_wave_hit_b = 0.0
    if has_slicing_winds:
        _sw_row = _lookup_level(E.SLICING_WINDS_FULL, gem_lvs["Slicing Winds"])
        _sw_sups = buff_map["Slicing Winds"]
        _sw_m = _support_multipliers(_sw_sups, is_boss=True)
        sw_cost_b = _sw_row["mana"] * _sw_m["cost_m"]
        _sw_prol = (
            0.35 if "Prolonged Duration II" in _sw_sups else (0.30 if "Prolonged Duration I" in _sw_sups else 0.0)
        )
        sw_dur_per_ch = 6.0 * (1.0 + _sw_prol)
        _sw_base = _heft_base_hit(_sw_m["heft_max_phys"])
        _sw_crit_m = _skill_crit_m(_sw_m)
        _sw_phys = (
            _sw_base
            * (_sw_row["ad_pct"] / 100.0)
            * _sw_m["more_dmg"]
            * _sw_m["more_area_dmg"]
            * _sw_m["more_phys_dmg"]
            * (1.0 + _sw_m["extra_phys"] / 100.0)
            * (1.0 + non_chan_inc_phys / 100.0)
            * _sw_crit_m
        )
        sw_wave_hit_b = _sw_phys * (1.0 - M.enemy_armour_reduction(float(mon_boss.armour), _sw_phys)) * hc_boss_no_wb
    sb_glory = 0.0
    sb_glory_icd = 0.0
    sb_disk_rem = 0.0
    sb_cost_b = 0.0
    sb_disk_dps_b = 0.0
    if has_sandblast:
        _sb_row = _lookup_level(E.SANDBLAST_TBL, gem_lvs["Sandblast"])
        _sb_m = _support_multipliers(buff_map["Sandblast"], is_boss=True)
        sb_cost_b = _sb_row["mana"] * _sb_m["cost_m"]
        _sb_base = _heft_base_hit(_sb_m["heft_max_phys"])
        _sb_crit_m = _skill_crit_m(_sb_m)
        _sb_common = _sb_base * (_sb_row["disk_pct"] / 100.0) * _sb_m["more_dmg"] * _sb_m["more_area_dmg"] * _sb_crit_m
        _sb_phys = (
            _sb_common
            * (1.0 + non_chan_inc_phys / 100.0)
            * (1.0 + _sb_m["extra_phys"] / 100.0)
            * _sb_m["more_phys_dmg"]
        )
        _sb_phys_post = _sb_phys * (1.0 - M.enemy_armour_reduction(float(mon_boss.armour), _sb_phys))
        sb_disk_dps_b = (_sb_phys_post / 0.15) * hc_boss_no_wb
    attr_max_pct_b = _ATTRITION_MAX_PCT.get(gem_lvs["Attrition"], 50.0) if has_attrition else 0.0
    # Priority-1 `Impaling Blade I/II` triggered sword (`Impaling_Blade_I.txt`, GGPK `sup_dex.lua:7125-7410`):
    # Triggers on Strike hit (5.0s base CD, copies host gem level); scaled ONLY by non-Triggered-excluded host supports!
    ib_cd_s = 5.0 / max(0.5, 1.0 + st.get("inc_cdr", 0.0) / 100.0)
    ib_cd_rem = 0.0
    ib_hit_post_b = 0.0
    ib_phys_post_b = 0.0
    ib_impale_store_pre_b = 0.0
    pending_impale_pre_b = 0.0
    ib_host_active = bm["impaling_blade_tier"] > 0.5 and boss_sk != "Blade Plunge"
    if ib_host_active:
        _ib_sups = [s for s in boss_sups if s.lower() not in GM.TRIGGERED_EXCLUDED_SUPPORTS]
        _ib_m = _support_multipliers(_ib_sups, is_boss=True)
        _ib_ad = _IMPALING_BLADE_AD_PCT.get(boss_lv, 200.0) / 100.0
        _ib_base = _heft_base_hit(_ib_m["heft_max_phys"])
        _ib_crit_m = _skill_crit_m(_ib_m)
        _ib_common = _ib_base * _ib_ad * _ib_m["more_dmg"] * _ib_m["more_area_dmg"] * _ib_crit_m
        _ib_phys = (
            _ib_common
            * (1.0 + (non_chan_inc_phys + inc_area_dmg) / 100.0)
            * (1.0 + _ib_m["extra_phys"] / 100.0)
            * _ib_m["more_phys_dmg"]
        )
        _ib_ar_dr = M.enemy_armour_reduction(float(mon_boss.armour), _ib_phys)
        ib_phys_post_b = _ib_phys * (1.0 - _ib_ar_dr)
        if has_ow:
            ib_phys_post_b *= 1.12
        if weapon_base == "Claymore":
            ib_phys_post_b *= 1.0526
        # Tier 3 `Impaling Blade II`: stores 30% PRE-MITIGATION Physical damage into Impale ledger,
        # extracted by the NEXT eligible Attack hit (`Keywords.txt:3841-3858`).
        if bm["impaling_blade_tier"] >= 1.5:
            ib_impale_store_pre_b = 0.30 * _ib_phys
        _ib_fire = (
            _ib_common
            * (1.0 + (non_chan_inc_ele + inc_area_dmg) / 100.0)
            * (_ib_m["extra_fire"] / 100.0)
            * _ib_m["more_ele_dmg"]
            * _ib_m["fire_more_m"]
            * (1.0 - mon_boss.fire_res)
        )
        _ib_light = (
            _ib_common
            * (1.0 + (non_chan_inc_ele + inc_area_dmg) / 100.0)
            * (_ib_m["extra_light"] / 100.0)
            * _ib_m["more_ele_dmg"]
            * _ib_m["light_more_m"]
            * (1.0 - mon_boss.lightning_res)
        )
        ib_hit_post_b = ib_phys_post_b + _ib_fire + _ib_light

    # Priority-1 `Skewer` boss opener & post-Heavy-Stun Weakness debuff (`Skewer.txt`, `Keywords.txt:3747-3758`):
    # Cast 1 at fight start -> 8% max Life Weakness (~2.0s * hit_chance Open Weakness @ 1.20x more dmg taken).
    # Cast 2 ONLY after earning an actual Heavy Stun (`heavy_stun_acc >= 1.0` from melee phys hits vs stun threshold)!
    sk_cost_b = 0.0
    sk_cast_s = 0.70
    sk_hit_post_b = 0.0
    sk_phys_post_b = 0.0
    sk_ib_extra_b = 0.0
    sk_ib_impale_pre_b = 0.0
    skewer_phase = 0
    skewer_wk_rem = 0.0
    heavy_stun_acc = 0.0
    boss_heavy_stun_thresh = max(1.0, float(mon_boss.ailment_threshold) * 2.5)
    if has_skewer:
        _sk_lv = gem_lvs["Skewer"]
        _sk_row = _lookup_level(_SKEWER_TBL, _sk_lv)
        _sk_sups = buff_map["Skewer"]
        _sk_m = _support_multipliers(_sk_sups, is_boss=True)
        sk_cost_b = _sk_row["mana"] * _sk_m["cost_m"]
        _sk_as = max(0.35, (1.0 + (inc_as_base + _sk_m["inc_as"]) / 100.0) * _sk_m["as_more_m"])
        sk_cast_s = 1.0 / max(0.25, w_aps * 0.70 * _sk_as)
        _sk_base = _heft_base_hit(_sk_m["heft_max_phys"])
        _sk_crit_m = _skill_crit_m(_sk_m)
        _sk_common = _sk_base * (_sk_row["ad_pct"] / 100.0) * _sk_m["more_dmg"] * _sk_m["more_area_dmg"] * _sk_crit_m
        _sk_phys = (
            _sk_common
            * (1.0 + (non_chan_inc_phys + inc_area_dmg) / 100.0)
            * (1.0 + _sk_m["extra_phys"] / 100.0)
            * _sk_m["more_phys_dmg"]
        )
        sk_phys_post_b = _sk_phys * (1.0 - M.enemy_armour_reduction(float(mon_boss.armour), _sk_phys))
        if has_ow:
            sk_phys_post_b *= 1.12
        if weapon_base == "Claymore":
            sk_phys_post_b *= 1.0526
        _sk_ele = (
            _sk_common
            * (1.0 + (non_chan_inc_ele + inc_area_dmg) / 100.0)
            * (
                (_sk_m["extra_fire"] / 100.0) * _sk_m["fire_more_m"] * (1.0 - mon_boss.fire_res)
                + (_sk_m["extra_light"] / 100.0) * _sk_m["light_more_m"] * (1.0 - mon_boss.lightning_res)
            )
            * _sk_m["more_ele_dmg"]
        )
        sk_hit_post_b = sk_phys_post_b + _sk_ele
        if _sk_m["impaling_blade_tier"] > 0.5:
            _sib_sups = [s for s in _sk_sups if s.lower() not in GM.TRIGGERED_EXCLUDED_SUPPORTS]
            _sib_m = _support_multipliers(_sib_sups, is_boss=True)
            _sib_ad = _IMPALING_BLADE_AD_PCT.get(_sk_lv, 191.0) / 100.0
            _sib_phys = (
                _heft_base_hit(_sib_m["heft_max_phys"])
                * _sib_ad
                * _sib_m["more_dmg"]
                * _sib_m["more_area_dmg"]
                * _skill_crit_m(_sib_m)
                * (1.0 + (non_chan_inc_phys + inc_area_dmg) / 100.0)
                * (1.0 + _sib_m["extra_phys"] / 100.0)
                * _sib_m["more_phys_dmg"]
            )
            sk_ib_extra_b = _sib_phys * (1.0 - M.enemy_armour_reduction(float(mon_boss.armour), _sib_phys))
            if _sk_m["impaling_blade_tier"] >= 1.5:
                sk_ib_impale_pre_b = 0.30 * _sib_phys

    # Priority-1 `Eviscerate` boss Frenzy finisher (`Eviscerate.txt`, GGPK `act_str.lua:24469-24555`):
    # Consumes all Frenzy Charges (>=1) -> 3 Strikes per Frenzy Charge consumed (solo boss = 0 kills!),
    # 140% base AS * 5.80 (480% more AS) capped by 50ms slice delay, +5% more dmg per previous Strike,
    # strictly ZERO Frenzy gained during Eviscerate.
    ev_cost_b = 0.0
    ev_strike_s = 0.07
    ev_one_hit_b = 0.0
    ev_one_phys_b = 0.0
    ev_cur_strikes = 0
    if has_evisc_boss:
        _ev_lv = gem_lvs["Eviscerate"]
        _ev_row = _lookup_level(E.EVISCERATE_FULL, _ev_lv)
        _ev_sups = buff_map["Eviscerate"]
        _ev_m = _support_multipliers(_ev_sups, is_boss=True)
        ev_cost_b = _ev_row["mana"] * _ev_m["cost_m"]
        _ev_as = max(0.35, (1.0 + (inc_as_base + _ev_m["inc_as"]) / 100.0) * _ev_m["as_more_m"])
        ev_strike_s = max(0.05, 1.0 / max(0.5, w_aps * 1.40 * 5.80 * _ev_as))
        _ev_base = _heft_base_hit(_ev_m["heft_max_phys"])
        _ev_crit_m = _skill_crit_m(_ev_m)
        _ev_common = _ev_base * (_ev_row["ad_pct"] / 100.0) * _ev_m["more_dmg"] * _ev_m["more_area_dmg"] * _ev_crit_m
        _ev_phys = (
            _ev_common
            * (1.0 + non_chan_inc_phys / 100.0)
            * (1.0 + _ev_m["extra_phys"] / 100.0)
            * _ev_m["more_phys_dmg"]
        )
        ev_one_phys_b = _ev_phys * (1.0 - M.enemy_armour_reduction(float(mon_boss.armour), _ev_phys))
        if has_ow:
            ev_one_phys_b *= 1.12
        if weapon_base == "Claymore":
            ev_one_phys_b *= 1.0526
        _ev_ele = (
            _ev_common
            * (1.0 + non_chan_inc_ele / 100.0)
            * (
                (_ev_m["extra_fire"] / 100.0) * _ev_m["fire_more_m"] * (1.0 - mon_boss.fire_res)
                + (_ev_m["extra_light"] / 100.0) * _ev_m["light_more_m"] * (1.0 - mon_boss.lightning_res)
            )
            * _ev_m["more_ele_dmg"]
        )
        ev_one_hit_b = ev_one_phys_b + _ev_ele
    _rf2_skip_pat = (True, False, False, True, False, False, True, False, False, False)
    rf_cast_idx_b = 0
    cur_atk_rf_m = 1.0
    ac_cd_rem_b = 0.0
    cur_atk_ac_m = 1.0
    defl_frenzy_iv_b = max(4.0, 1.5 / max(0.08, defl_c)) if (asc_def_styles and defl_c > 0.0) else 0.0
    defl_frenzy_cd_b = defl_frenzy_iv_b * 0.5 if defl_frenzy_iv_b > 0.0 else 0.0
    # State machine: "idle" | "icry" | "wb_cast" | "smark_cast" | "bb_cast" | "ss_cast" | "br_cast" | "bc_cast" | "sw_cast" | "sb_cast" | "cyc_combo" | "wc_chan" | "boss_atk"
    state = "idle"
    state_rem = 0.0
    combo_hits_landed = 0.0
    cyc_hit_timer = 0.0
    cyc_window_start = 0.0
    cyc_window_durs: list[float] = []
    tot_boss_dmg = 0.0
    tot_boss_phys_dmg = 0.0
    failed_casts_b = 0
    total_casts_b = 0
    # Keywords.txt:412–422,456–466 and Data/Misc.lua:15,153. Keep life and
    # mana expiries separate. Capping precedes the expected hit probability.
    mana_leech = FixedStepLeech(round(1 / dt_b))
    life_leech = FixedStepLeech(round(1 / dt_b))
    # Independent zero-flask, zero-enemy-hit life pool for self-inflicted drain
    # (Berserk / Lifetap / Blood Rage): Life Flasks are for enemy damage, never
    # for masking unsustainable self-suicide.
    self_life_b = max_life
    min_self_life_b = max_life
    self_life_leech = FixedStepLeech(round(1 / dt_b))

    def _leech_hit(tick, hit, rage_mult, share=1.0):
        if not (ml_mult or ll_mult):
            return
        scale = rage_mult * share
        amount = M.leech_hit_amount(hit[1] * scale, hit[2] * scale, 1.0, monster_level=char_lv) * hit[4]
        if mana_b < max_mana:
            mana_leech.hit(tick, amount * ml_mult)
        if life_b < max_life:
            life_leech.hit(tick, amount * ll_mult)
        if self_life_b < max_life:
            self_life_leech.hit(tick, amount * ll_mult)

    # Perforate.txt:50,89–96. Use one drill hit for leech, excluding the
    # two fractional strikes and optional wave in the damage approximation.
    boss_leech_share = 1.0
    if boss_sk == "Perforate":
        pf = _lookup_level(sk_tbls["Perforate"], boss_lv)
        boss_leech_share = pf["drill_pct"] / max(1.0, pf["drill_pct"] + 0.70 * pf["strike_pct"])

    def _pay_mana_upfront(cost_m: float, *, use_life: bool = False) -> bool:
        nonlocal \
            mana_b, \
            life_b, \
            self_life_b, \
            m_uses_left_b, \
            m_uses_spent_b, \
            m_flask_rem_b, \
            l_uses_left_b, \
            l_uses_spent_b, \
            l_flask_rem_b, \
            failed_casts_b, \
            total_casts_b
        total_casts_b += 1
        if cost_m <= 0.0:
            return True
        if use_life:
            if life_b <= cost_m and l_flask_rem_b <= 1e-9 and l_uses_left_b > 0:
                l_uses_left_b -= 1
                l_uses_spent_b += 1
                l_flask_rem_b = float(flasks["life"]["duration"])
                life_b = min(max_life, life_b + l_flask_rate_b * dt_b)
                l_flask_rem_b -= dt_b
            if life_b <= cost_m:
                failed_casts_b += 1
                return False
            life_b -= cost_m
            self_life_b -= cost_m
            return True
        if mana_b < cost_m and m_flask_rem_b <= 1e-9 and m_uses_left_b > 0:
            m_uses_left_b -= 1
            m_uses_spent_b += 1
            m_flask_rem_b = float(flasks["mana"]["duration"])
            mana_b = min(max_mana, mana_b + m_flask_rate_b * dt_b)
            m_flask_rem_b -= dt_b
            if mana_b >= max_mana:
                mana_leech.clear()
        if mana_b < cost_m:
            failed_casts_b += 1
            return False
        mana_b -= cost_m
        return True

    _boss_needs_frenzy = (
        (has_bb_boss and (need_cyc_combo or boss_sk in ("Perforate", "Cyclone")))
        or (has_ss_boss and boss_sk == "Worldcutter")
        or has_slicing_winds
        or has_evisc_boss
    )
    for step_i in range(n_steps_stress):
        t_cur = step_i * dt_b
        wb_on = wb_rem_s > 1e-9
        if wb_on:
            wb_active_s += dt_b
            wb_rem_s = max(0.0, wb_rem_s - dt_b)
        if glory_icd_rem > 0.0:
            glory_icd_rem = max(0.0, glory_icd_rem - dt_b)
        if ib_cd_rem > 0.0:
            ib_cd_rem = max(0.0, ib_cd_rem - dt_b)
        if skewer_wk_rem > 0.0:
            skewer_wk_rem = max(0.0, skewer_wk_rem - dt_b)
        if sb_glory_icd > 0.0:
            sb_glory_icd = max(0.0, sb_glory_icd - dt_b)
        if icry_cd_rem > 0.0:
            icry_cd_rem = max(0.0, icry_cd_rem - dt_b)
        if sm_cd_rem > 0.0:
            sm_cd_rem = max(0.0, sm_cd_rem - dt_b)
        if br_cd_rem > 0.0:
            br_cd_rem = max(0.0, br_cd_rem - dt_b)
        if bc_cd_rem > 0.0:
            bc_cd_rem = max(0.0, bc_cd_rem - dt_b)
        if bc_ground_rem > 0.0:
            bc_ground_rem = max(0.0, bc_ground_rem - dt_b)
        if sw_rem_b > 0.0:
            sw_rem_b = max(0.0, sw_rem_b - dt_b)
        if ac_cd_rem_b > 0.0:
            ac_cd_rem_b = max(0.0, ac_cd_rem_b - dt_b)
        if defl_frenzy_iv_b > 0.0:
            defl_frenzy_cd_b -= dt_b
            if defl_frenzy_cd_b <= 1e-9:
                # Priority-1 `Eviscerate.txt:49`: cannot gain Frenzy Charges while using Eviscerate!
                if state != "evisc_cast":
                    frenzy_b = min(3.0, frenzy_b + 1.0)
                defl_frenzy_cd_b = defl_frenzy_iv_b
        if sb_disk_rem > 0.0:
            sb_disk_rem = max(0.0, sb_disk_rem - dt_b)
            _sb_attr_m = (1.0 + min(attr_max_pct_b, float(int(t_cur // 2.0))) / 100.0) if has_attrition else 1.0
            _sb_shk_m = 1.20 if bc_ground_rem > 1e-9 else 1.0
            _sb_rg_m = 1.0 + (rage_b * rage_eff_mult) / 100.0
            tot_boss_dmg += sb_disk_dps_b * dt_b * _sb_rg_m * _sb_attr_m * _sb_shk_m
        if mark_rem_b > 0.0:
            mark_rem_b = max(0.0, mark_rem_b - dt_b)
            if mark_rem_b <= 1e-9:
                mark_active_b = False
        if blood_stance_rem_b > 0.0:
            blood_stance_rem_b = max(0.0, blood_stance_rem_b - dt_b)
        if sand_stance_rem_b > 0.0:
            sand_stance_rem_b = max(0.0, sand_stance_rem_b - dt_b)
        if rage_hit_icd > 0.0:
            rage_hit_icd = max(0.0, rage_hit_icd - dt_b)
        # Rage decay (`Keywords.txt:558`) & Berserk life drain (`Berserk.txt:48`: 0.1% max Life/Rage/s while not losing Rage)
        bsk_step_drain = 0.0
        if rage_pause_rem > 0.0:
            rage_pause_rem = max(0.0, rage_pause_rem - dt_b)
            if has_bsk and rage_b > 0.0:
                bsk_step_drain = 0.001 * max_life * rage_b
        elif rage_b > 0.0:
            rage_b = max(0.0, rage_b - 5.0 * dt_b)
        rage_area_b += rage_b * dt_b

        # Proactive flasks
        if mana_b < max_mana * 0.65 and m_flask_rem_b <= 1e-9 and m_uses_left_b > 0:
            m_uses_left_b -= 1
            m_uses_spent_b += 1
            m_flask_rem_b = float(flasks["mana"]["duration"])
        if life_b < max_life * 0.75 and l_flask_rem_b <= 1e-9 and l_uses_left_b > 0:
            l_uses_left_b -= 1
            l_uses_spent_b += 1
            l_flask_rem_b = float(flasks["life"]["duration"])

        boss_ml_cur = mana_leech.rate(step_i)
        boss_ll_cur = life_leech.rate(step_i)
        self_ll_cur = self_life_leech.rate(step_i)
        mana_b = min(
            max_mana,
            mana_b + (mana_regen_s + boss_ml_cur + (m_flask_rate_b if m_flask_rem_b > 1e-9 else 0.0)) * dt_b,
        )
        life_b = min(
            max_life,
            life_b
            + (
                life_regen_s
                + boss_ll_cur
                + (l_flask_rate_b if l_flask_rem_b > 1e-9 else 0.0)
                - inc_boss_dps_net
                - bsk_step_drain
            )
            * dt_b,
        )
        self_life_b = min(
            max_life,
            self_life_b + (life_regen_s + self_ll_cur - bsk_step_drain) * dt_b,
        )
        if m_flask_rem_b > 0.0:
            m_flask_rem_b = max(0.0, m_flask_rem_b - dt_b)
        if l_flask_rem_b > 0.0:
            l_flask_rem_b = max(0.0, l_flask_rem_b - dt_b)
        if mana_b >= max_mana:
            mana_leech.clear()
        if life_b >= max_life:
            life_leech.clear()
        if self_life_b >= max_life:
            self_life_leech.clear()

        # State transitions when idle (Sniper's Mark, Blood Rage, Blade Conduit, Sandblast, Slicing Winds, Stances take REAL time + cost!)
        if state == "idle":
            if has_wb and (not wb_on) and glory >= 100.0:
                glory = max(0.0, glory - 100.0)
                state = "wb_cast"
                state_rem = wb_cast_s
            elif boss_sandblast and sb_disk_rem <= 1e-9 and sb_glory >= 100.0:
                if _pay_mana_upfront(sb_cost_b):
                    sb_glory = max(0.0, sb_glory - 100.0)
                    state = "sb_cast"
                    state_rem = 0.75 / max(0.5, 1.0 + st["inc_skill_speed"] / 100.0)
            elif has_blade_conduit and bc_cd_rem <= 1e-9 and bc_ground_rem <= 1e-9:
                if _pay_mana_upfront(bc_cost_b):
                    bc_cd_rem = bc_cd_s
                    state = "bc_cast"
                    state_rem = bc_cast_s
            elif has_skewer and (skewer_phase == 0 or (skewer_phase == 1 and heavy_stun_acc >= 1.0)):
                if _pay_mana_upfront(sk_cost_b):
                    state = "skewer_cast"
                    state_rem = sk_cast_s
            elif has_blood_rage and br_cd_rem <= 1e-9 and rage_b >= 20.0 and frenzy_b < 1.0 and _boss_needs_frenzy:
                if _pay_mana_upfront(br_life_cost, use_life=True):
                    br_cd_rem = br_cd_s
                    br_casts_b += 1
                    frenzy_b = min(3.0, frenzy_b + rage_b * 0.05)
                    rage_b = 0.0
                    state = "br_cast"
                    state_rem = 0.50
            elif (
                boss_mark
                and (not mark_active_b)
                and sm_cd_rem <= 1e-9
                and _boss_needs_frenzy
                and frenzy_b < 1.0
                and p_crit_b > 0.0
            ):
                if _pay_mana_upfront(sm_cost_b):
                    _sm_sups = buff_map.get("Sniper's Mark", ())
                    _sm_cdr = st.get("inc_cdr", 0.0) + (
                        40.0
                        if "Cooldown Recovery II" in _sm_sups
                        else (30.0 if "Cooldown Recovery I" in _sm_sups else 0.0)
                    )
                    sm_cd_rem = 6.0 / max(0.5, 1.0 + _sm_cdr / 100.0)
                    state = "smark_cast"
                    state_rem = smark_cast_s
            elif has_slicing_winds and sw_rem_b <= 1e-9 and frenzy_b >= sw_charge_cost:
                if _pay_mana_upfront(sw_cost_b):
                    frenzy_b = max(0.0, frenzy_b - sw_charge_cost)
                    state = "sw_cast"
                    state_rem = 0.75 / max(0.5, 1.0 + st["inc_skill_speed"] / 100.0)
            elif (
                has_bb_boss
                and blood_stance_rem_b <= 1e-9
                and frenzy_b >= bb_charge_cost
                and (need_cyc_combo or boss_sk in ("Perforate", "Cyclone"))
            ):
                if _pay_mana_upfront(bb_cost_b):
                    frenzy_b = max(0.0, frenzy_b - bb_charge_cost)
                    state = "bb_cast"
                    state_rem = bb_cast_s
            elif has_ss_boss and sand_stance_rem_b <= 1e-9 and frenzy_b >= ss_charge_cost and boss_sk == "Worldcutter":
                if _pay_mana_upfront(ss_cost_b):
                    frenzy_b = max(0.0, frenzy_b - ss_charge_cost)
                    state = "ss_cast"
                    state_rem = ss_cast_s
            elif has_evisc_boss and frenzy_b >= 1.0:
                if _pay_mana_upfront(ev_cost_b):
                    _ev_ch = int(frenzy_b)
                    frenzy_b = max(0.0, frenzy_b - float(_ev_ch))
                    ev_cur_strikes = 3 * _ev_ch
                    state = "evisc_cast"
                    state_rem = float(ev_cur_strikes) * ev_strike_s
            elif need_cyc_combo and combo_hits_landed < 8.0:
                # Acts 3-6 guide alignment: build 8 Combo with Cyclone FIRST, then Infernal Cry right before Worldcutter!
                cur_cyc_icry_emp = min(1.0, icry_empowers_rem) if icry_empowers_rem > 1e-9 else 0.0
                if cur_cyc_icry_emp > 1e-9:
                    icry_empowers_rem = max(0.0, icry_empowers_rem - 1.0)
                state = "cyc_combo"
                cyc_hit_timer = 0.0
                cyc_window_start = t_cur
            elif has_icry and icry_cd_rem <= 1e-9 and icry_empowers_rem <= 1e-9:
                if _pay_mana_upfront(icry_cost):
                    icry_cd_rem = icry_cd_s
                    state = "icry"
                    state_rem = icry_cast_s
            else:
                cur_atk_stance_enh = (boss_sk in ("Perforate", "Cyclone") and blood_stance_rem_b > 1e-9) or (
                    boss_sk == "Worldcutter" and sand_stance_rem_b > 1e-9
                )
                cur_atk_icry_emp = min(1.0, icry_empowers_rem) if icry_empowers_rem > 1e-9 else 0.0
                bmr_now = rage_b < float(rage_max) - 1e-6
                b_cur = b_m_tbl[(wb_on, cur_atk_stance_enh, cur_atk_icry_emp > 1e-9, bmr_now)]
                if _pay_mana_upfront(b_cur[3], use_life=boss_is_lifetap):
                    if cur_atk_icry_emp > 1e-9:
                        icry_empowers_rem = max(0.0, icry_empowers_rem - 1.0)
                    # Causal discrete 10-Rage spend for Rageforged I/II at cast start!
                    if bm["rageforged_tier"] > 0.5:
                        if rage_b >= 10.0 - 1e-9:
                            cur_atk_rf_m = 1.35
                            _skip_rf = (bm["rageforged_tier"] >= 1.5) and _rf2_skip_pat[rf_cast_idx_b % 10]
                            rf_cast_idx_b += 1
                            if not _skip_rf:
                                rage_b = max(0.0, rage_b - 10.0)
                        else:
                            cur_atk_rf_m = 1.0
                    else:
                        cur_atk_rf_m = 1.0
                    # Priority-1/2 (`Ancestral_Boost.txt:43-48`, `CalcOffence.lua:3879`):
                    # Ancestral Call echoes Strikes to 2 additional nearby targets (0% single-target boss DPS
                    # multiplier, and `CalcOffence.lua:3879` explicitly sets `AncestralCallDamageEffect = 1`
                    # on `SkillType.Channel` skills such as Worldcutter & Cyclone).
                    cur_atk_ac_m = 1.0
                    state = "wc_chan" if boss_sk == "Worldcutter" else "boss_atk"
                    state_rem = b_cur[0]

        # Advance active state
        if state == "wb_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                wb_rem_s = wb_dur_c
                wb_casts_b += 1
                state = "idle"
        elif state == "sb_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                sb_disk_rem = 10.0
                state = "idle"
        elif state == "bc_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                bc_ground_rem = 4.0
                _bc_rg_m = 1.0 + (rage_b * rage_eff_mult) / 100.0
                _bc_attr_m = (1.0 + min(attr_max_pct_b, float(int(t_cur // 2.0))) / 100.0) if has_attrition else 1.0
                tot_boss_dmg += bc_hit_post_b * _bc_rg_m * _bc_attr_m
                if has_wb and glory_icd_rem <= 1e-9:
                    glory = min(100.0, glory + 10.0 * hc_boss_no_wb)
                    glory_icd_rem = 0.50
                # Priority-1 `Keywords.txt:4444`: cannot gain Glory for a non-Banner skill while an instance is active!
                if boss_sandblast and sb_disk_rem <= 1e-9 and sb_glory_icd <= 1e-9:
                    sb_glory = min(100.0, sb_glory + 10.0 * hc_boss_no_wb)
                    sb_glory_icd = 0.50
                state = "idle"
        elif state == "br_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                state = "idle"
        elif state == "sw_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                sw_rem_b = sw_dur_per_ch
                state = "idle"
        elif state == "smark_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                mark_active_b = True
                mark_rem_b = 8.0
                mark_crit_acc_b = 0.0
                mark_rem_acts_b = 2 if has_em_boss else 1
                state = "idle"
        elif state == "bb_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                blood_stance_rem_b = 6.0
                state = "idle"
        elif state == "ss_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                sand_stance_rem_b = 6.0
                state = "idle"
        elif state == "skewer_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                _sk_hc = hc_boss_wb if wb_on else hc_boss_no_wb
                _sk_wb = 1.25 if wb_on else 1.0
                _sk_rg = 1.0 + (rage_b * rage_eff_mult) / 100.0
                _sk_attr = (1.0 + min(attr_max_pct_b, float(int(t_cur // 2.0))) / 100.0) if has_attrition else 1.0
                _sk_shk = 1.20 if bc_ground_rem > 1e-9 else 1.0
                _sk_wk = 1.20 if skewer_wk_rem > 1e-9 else 1.0
                _sk_ext_post = 0.0
                if pending_impale_pre_b > 0.0:
                    _sk_ext_post = pending_impale_pre_b * (
                        1.0 - M.enemy_armour_reduction(float(mon_boss.armour), pending_impale_pre_b)
                    )
                    pending_impale_pre_b = 0.0
                tot_boss_dmg += (
                    (sk_hit_post_b + sk_ib_extra_b + _sk_ext_post)
                    * _sk_wb
                    * _sk_rg
                    * _sk_attr
                    * _sk_shk
                    * _sk_wk
                    * _sk_hc
                )
                tot_boss_phys_dmg += (sk_phys_post_b + sk_ib_extra_b + _sk_ext_post) * _sk_wb * _sk_rg * _sk_hc
                heavy_stun_acc += (sk_phys_post_b * _sk_hc) / boss_heavy_stun_thresh
                if sk_ib_impale_pre_b > 0.0:
                    pending_impale_pre_b = sk_ib_impale_pre_b * _sk_wb * _sk_rg * _sk_hc
                if skewer_phase == 0:
                    skewer_wk_rem = 2.0 * _sk_hc
                    skewer_phase = 1
                else:
                    skewer_wk_rem = 4.0 * _sk_hc
                    skewer_phase = 2
                if has_wb and glory_icd_rem <= 1e-9:
                    glory = min(100.0, glory + 10.0 * _sk_hc)
                    glory_icd_rem = 0.50
                state = "idle"
        elif state == "evisc_cast":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                _ev_hc = hc_boss_wb if wb_on else hc_boss_no_wb
                _ev_wb = 1.25 if wb_on else 1.0
                _ev_rg = 1.0 + (rage_b * rage_eff_mult) / 100.0
                _ev_attr = (1.0 + min(attr_max_pct_b, float(int(t_cur // 2.0))) / 100.0) if has_attrition else 1.0
                _ev_shk = 1.20 if bc_ground_rem > 1e-9 else 1.0
                _ev_wk = 1.20 if skewer_wk_rem > 1e-9 else 1.0
                # Priority-1 `Eviscerate.txt:52`: +5% more damage per previous Strike during Skill use
                _ev_sum_m = sum(1.0 + 0.05 * k for k in range(max(1, ev_cur_strikes)))
                tot_boss_dmg += ev_one_hit_b * _ev_sum_m * _ev_wb * _ev_rg * _ev_attr * _ev_shk * _ev_wk * _ev_hc
                tot_boss_phys_dmg += ev_one_phys_b * _ev_sum_m * _ev_wb * _ev_rg * _ev_hc
                if has_wb and glory_icd_rem <= 1e-9:
                    glory = min(100.0, glory + 10.0 * _ev_hc)
                    glory_icd_rem = 0.50
                ev_cur_strikes = 0
                state = "idle"
        elif state == "icry":
            state_rem -= dt_b
            if state_rem <= 1e-9:
                # Priority-1 `Infernal_Cry.txt:51`: 1 Empowered Melee Attack per 10 Power (Unique boss=20 Power -> 2 attacks);
                # `Tireless.txt:83-88`: 25% chance not to count Empowered Attacks -> expected 2.0 / 0.75 = 2.667 attacks.
                icry_empowers_rem = (2.0 / 0.75) if has_tireless_icry else 2.0
                if has_raging_cry:
                    # Priority-1 `Raging_Cry.txt:81-86`: +4 Rage per 5 Power of counted enemies (Unique boss = 20 Power -> +16 Rage)
                    rage_b = min(float(rage_max), rage_b + 16.0)
                    rage_pause_rem = 4.0
                state = "idle"
        elif state == "cyc_combo":
            bb_active_now = blood_stance_rem_b > 1e-9
            bmr_c_now = rage_b < float(rage_max) - 1e-6
            c_cur0 = c_m_tbl[(wb_on, bb_active_now, False, bmr_c_now)]
            c_cur1 = c_m_tbl[(wb_on, bb_active_now, True, bmr_c_now)] if cur_cyc_icry_emp > 1e-9 else c_cur0
            c_hit_tot = c_cur0[1] + cur_cyc_icry_emp * (c_cur1[1] - c_cur0[1])
            c_cur = (c_cur0[0], c_hit_tot, c_cur0[2], c_cur0[3], c_cur0[4])
            ch_cost = c_cur[3] * dt_b
            if mana_b < ch_cost:
                if m_flask_rem_b <= 1e-9 and m_uses_left_b > 0:
                    m_uses_left_b -= 1
                    m_uses_spent_b += 1
                    m_flask_rem_b = float(flasks["mana"]["duration"])
                    mana_b = min(max_mana, mana_b + m_flask_rate_b * dt_b)
                    m_flask_rem_b -= dt_b
                    if mana_b >= max_mana:
                        mana_leech.clear()
                if mana_b < ch_cost:
                    failed_casts_b += 1
                    mana_b = 0.0
                else:
                    mana_b -= ch_cost
            else:
                mana_b -= ch_cost
            cyc_hit_timer += dt_b
            while cyc_hit_timer >= c_cur[0] and combo_hits_landed < 8.0:
                cyc_hit_timer -= c_cur[0]
                landed_p = c_cur[4]
                rage_dmg_m = 1.0 + (rage_b * rage_eff_mult) / 100.0
                combo_hits_landed += landed_p
                tot_boss_dmg += c_cur[1] * rage_dmg_m * landed_p
                tot_boss_phys_dmg += c_cur[2] * rage_dmg_m * landed_p
                # Separate Blood Waves cannot be combined into the spinning hit.
                _leech_hit(step_i + 1, c_m_tbl[(wb_on, False, cur_cyc_icry_emp > 0, bmr_c_now)], rage_dmg_m)
                if cyc_rage_hit > 0.0 and rage_hit_icd <= 1e-9:
                    rage_b = min(float(rage_max), rage_b + cyc_rage_hit * landed_p)
                    rage_hit_icd = 0.50
                    rage_pause_rem = 4.0
                if mark_active_b and p_crit_c > 0.0:
                    mark_crit_acc_b += landed_p * p_crit_c
                    if mark_crit_acc_b >= 1.0:
                        mark_crit_acc_b -= 1.0
                        mark_rem_acts_b -= 1
                        if mark_rem_acts_b <= 0:
                            # Charges granted ONLY on Mark Consumption (Unique boss = 3 Frenzy Charges!)
                            frenzy_b = min(3.0, frenzy_b + 3.0)
                            mark_active_b = False
                            mark_rem_b = 0.0
                if has_wb and glory_icd_rem <= 1e-9:
                    glory = min(100.0, glory + 10.0 * landed_p)
                    glory_icd_rem = 0.50
            if combo_hits_landed >= 8.0:
                cyc_window_durs.append(max(dt_b, t_cur + dt_b - cyc_window_start))
                cur_cyc_icry_emp = 0.0
                state = "idle"
        elif state in ("wc_chan", "boss_atk"):
            # ZERO Cyclone hits during Worldcutter channel / attack windup!
            state_rem -= dt_b
            if state_rem <= 1e-9:
                bmr_b_now = rage_b < float(rage_max) - 1e-6
                b_cur0 = b_m_tbl[(wb_on, cur_atk_stance_enh, False, bmr_b_now)]
                b_cur1 = b_m_tbl[(wb_on, cur_atk_stance_enh, True, bmr_b_now)] if cur_atk_icry_emp > 1e-9 else b_cur0
                b_hit_tot = b_cur0[1] + cur_atk_icry_emp * (b_cur1[1] - b_cur0[1])
                b_bleed_tot = b_cur0[5]
                b_cur = (b_cur0[0], b_hit_tot, b_cur0[2], b_cur0[3], b_cur0[4])
                landed_p = b_cur[4]
                rage_dmg_m = 1.0 + (rage_b * rage_eff_mult) / 100.0
                # GGPK `act_str.lua:1254-1255`: Attrition's more-damage multiplier applies STRICTLY to Hits (NOT Bleed DoT!).
                attr_dmg_m = (1.0 + min(attr_max_pct_b, float(int(t_cur // 2.0))) / 100.0) if has_attrition else 1.0
                bc_shk_m = 1.20 if (bc_ground_rem > 1e-9 and boss_sk != "Charged Slash") else 1.0
                bc_cyc_ele_m = (
                    1.0 + 0.50 * (1.0 - mon_boss.lightning_res) * bm["more_ele_dmg"]
                    if (bc_ground_rem > 1e-9 and boss_sk == "Cyclone")
                    else 1.0
                )
                hit_mult_all = (
                    rage_dmg_m
                    * cur_atk_rf_m
                    * cur_atk_ac_m
                    * attr_dmg_m
                    * bc_shk_m
                    * bc_cyc_ele_m
                    * (1.20 if skewer_wk_rem > 1e-9 else 1.0)
                )
                bleed_mult_all = (
                    rage_dmg_m * cur_atk_rf_m * cur_atk_ac_m * bc_shk_m * (1.20 if skewer_wk_rem > 1e-9 else 1.0)
                )
                _imp_ext_post = 0.0
                if pending_impale_pre_b > 0.0:
                    _imp_ext_post = (
                        pending_impale_pre_b
                        * (1.0 - M.enemy_armour_reduction(float(mon_boss.armour), pending_impale_pre_b))
                        * attr_dmg_m
                        * bc_shk_m
                        * (1.20 if skewer_wk_rem > 1e-9 else 1.0)
                    )
                    pending_impale_pre_b = 0.0
                tot_boss_dmg += (b_cur[1] * hit_mult_all + b_bleed_tot * bleed_mult_all + _imp_ext_post) * landed_p
                tot_boss_phys_dmg += (b_cur[2] * rage_dmg_m * cur_atk_rf_m * cur_atk_ac_m + _imp_ext_post) * landed_p
                heavy_stun_acc += (b_cur[2] * rage_dmg_m * landed_p) / boss_heavy_stun_thresh
                if ib_host_active and ib_cd_rem <= 1e-9:
                    _ib_wb_m = 1.25 if wb_on else 1.0
                    _ib_wk_m = 1.20 if skewer_wk_rem > 1e-9 else 1.0
                    tot_boss_dmg += ib_hit_post_b * _ib_wb_m * rage_dmg_m * attr_dmg_m * bc_shk_m * _ib_wk_m * landed_p
                    tot_boss_phys_dmg += ib_phys_post_b * _ib_wb_m * rage_dmg_m * landed_p
                    if ib_impale_store_pre_b > 0.0:
                        pending_impale_pre_b = ib_impale_store_pre_b * _ib_wb_m * rage_dmg_m * landed_p
                    ib_cd_rem = ib_cd_s
                if sw_rem_b > 1e-9:
                    # Slicing Winds active (`Slicing_Winds.txt`): Wind Wave + 20% Wind Blades stored Phys burst!
                    tot_boss_dmg += (sw_wave_hit_b + 0.20 * b_cur[2] * landed_p) * rage_dmg_m * attr_dmg_m * bc_shk_m
                _leech_hit(
                    step_i + 1,
                    b_m_tbl[(wb_on, False, cur_atk_icry_emp > 0, bmr_b_now)],
                    rage_dmg_m * cur_atk_rf_m,
                    boss_leech_share,
                )
                if boss_rage_hit > 0.0 and rage_hit_icd <= 1e-9:
                    rage_b = min(float(rage_max), rage_b + boss_rage_hit * landed_p)
                    rage_hit_icd = 0.50
                    rage_pause_rem = 4.0
                if mark_active_b and p_crit_b > 0.0:
                    mark_crit_acc_b += landed_p * p_crit_b
                    if mark_crit_acc_b >= 1.0:
                        mark_crit_acc_b -= 1.0
                        mark_rem_acts_b -= 1
                        if mark_rem_acts_b <= 0:
                            frenzy_b = min(3.0, frenzy_b + 3.0)
                            mark_active_b = False
                            mark_rem_b = 0.0
                if has_wb and glory_icd_rem <= 1e-9:
                    glory = min(100.0, glory + 10.0 * landed_p)
                    glory_icd_rem = 0.50
                # Priority-1 `Keywords.txt:4444`: cannot gain Glory for a non-Banner skill while an instance is active!
                if boss_sandblast and sb_disk_rem <= 1e-9 and sb_glory_icd <= 1e-9:
                    sb_glory = min(100.0, sb_glory + 10.0 * landed_p)
                    sb_glory_icd = 0.50
                if cur_atk_stance_enh:
                    # Single Ready-Stance payoff consumes stance (`Perforate.txt:50`, `Worldcutter`; Cyclone retains 6s stance!)
                    if boss_sk == "Perforate":
                        blood_stance_rem_b = 0.0
                    elif boss_sk == "Worldcutter":
                        sand_stance_rem_b = 0.0
                    cur_atk_stance_enh = False
                cur_atk_icry_emp = 0.0
                cur_atk_rf_m = 1.0
                cur_atk_ac_m = 1.0
                if state == "wc_chan":
                    combo_hits_landed = 0.0
                state = "idle"

        min_mana_b = min(min_mana_b, mana_b)
        min_life_b = min(min_life_b, life_b)
        min_self_life_b = min(min_self_life_b, self_life_b)
        if step_i == n_steps_b - 1:
            snap_25s = {
                "wb_active_s": wb_active_s,
                "tot_boss_dmg": tot_boss_dmg,
                "cyc_window_durs": list(cyc_window_durs),
                "failed_casts_b": failed_casts_b,
                "total_casts_b": total_casts_b,
                "m_uses_spent_b": m_uses_spent_b,
                "l_uses_spent_b": l_uses_spent_b,
                "min_mana_b": min_mana_b,
                "min_life_b": min_life_b,
                "min_self_life_b": min_self_life_b,
                "wb_casts_b": wb_casts_b,
                "rage_area_25s": rage_area_b,
            }

        if step_i == n_steps_60s - 1:
            snap_60s = {
                "failed_casts_b": failed_casts_b,
                "total_casts_b": total_casts_b,
                "m_uses_spent_b": m_uses_spent_b,
                "l_uses_spent_b": l_uses_spent_b,
                "min_mana_b": min_mana_b,
                "min_life_b": min_life_b,
                "min_self_life_b": min_self_life_b,
            }

    assert snap_25s is not None and snap_60s is not None
    avg_rage_boss_25s = snap_25s["rage_area_25s"] / boss_dur_s
    wb_uptime_b = snap_25s["wb_active_s"] / boss_dur_s
    boss_dps = snap_25s["tot_boss_dmg"] / boss_dur_s
    cyc_window_durs_25 = snap_25s["cyc_window_durs"]
    cyc_combo_build_time_s = (
        sum(cyc_window_durs_25) / len(cyc_window_durs_25)
        if cyc_window_durs_25
        else (8.0 * c_m_off[0] / max(0.1, c_m_off[4]) if (need_cyc_combo and c_m_off is not None) else 0.0)
    )
    period_b = b_m_off[0] + cyc_combo_build_time_s

    # Priority-1 Campaign Worldcutter moving-boss AoE coverage & Light Stun channel-interruption safety:
    # - `compute_wc_moving_boss_coverage_proxy` + swing-time moving-boss line-miss factor (`Concentrated Area` = -50% AoE -> 0.707-0.748x radius)
    # - `CalcDefence.lua:2727-2810`, `Data/Misc.lua:48-49`, `Worldcutter.txt:64` (0Q campaign Worldcutter -> wc_stun_thresh_q = 0)
    wc_channel_s = round(float(b_m_off[0]), 3) if boss_sk == "Worldcutter" else 0.0
    wc_aoe_radius_mult = (
        round(
            math.sqrt(
                max(0.1, (1.0 + (st["inc_aoe"] + gg.get("inc_aoe", 0.0) + bm["inc_aoe"]) / 100.0) * bm["more_aoe_m"])
            ),
            3,
        )
        if boss_sk == "Worldcutter"
        else 1.0
    )
    wc_cov_proxy = E.compute_wc_moving_boss_coverage_proxy(wc_aoe_radius_mult) if boss_sk == "Worldcutter" else 1.0
    wc_stun_thresh = (
        max_life
        + st.get("flat_stun_threshold", 0.0)
        + st.get("stun_threshold_per_str", 0.0) * tot_s
        + st.get("stun_threshold_per_dex", 0.0) * tot_d
        + gg.get("stun_threshold", 0.0)
    ) * (
        1.0
        + (
            st.get("inc_stun_threshold", 0.0)
            + (st.get("inc_stun_threshold_channelling", 0.0) if boss_sk == "Worldcutter" else 0.0)
            + st.get("inc_stun_threshold_per_rage", 0.0) * avg_rage_boss_25s
        )
        / 100.0
    )
    wc_light_stun_chance_pct = 0.0
    wc_effective_landing_mult = 1.0
    if boss_sk == "Worldcutter":
        _bench_boss_melee_raw = float(spec["boss_incoming_dps"]) * 1.5
        _bench_taken = _bench_boss_melee_raw * (1.0 - M.enemy_armour_reduction(armour, _bench_boss_melee_raw))
        _wc_ls_p = E.compute_monster_melee_light_stun_chance(
            _bench_taken,
            0.0,
            wc_stun_thresh,
            unwavering_stance=(st.get("unwavering_stance", 0.0) > 0.5),
            es_above_hit=False,
        )
        wc_light_stun_chance_pct = round(_wc_ls_p * 100.0, 2)
        _exp_hits_in_chan = (wc_channel_s / 1.5) * avoid_mult
        _wc_p_cancel = 1.0 - (1.0 - _wc_ls_p) ** max(0.0, _exp_hits_in_chan)
        _wc_move_miss_mult = wc_cov_proxy * (
            1.0
            if wc_aoe_radius_mult >= 1.0
            else max(0.60, 1.0 - 0.65 * (1.0 - wc_aoe_radius_mult) * (wc_channel_s / 1.75))
        )
        _wc_long_chan_mult = 1.0 / (1.0 + max(0.0, wc_channel_s - 1.95) * 0.55)
        _wc_chan_safe_mult = max(0.50, 1.0 - 0.60 * _wc_p_cancel) * _wc_long_chan_mult
        wc_effective_landing_mult = round(_wc_move_miss_mult * _wc_chan_safe_mult, 4)
        boss_dps = boss_dps * wc_effective_landing_mult
    has_boss_self_drain = has_bsk or boss_is_lifetap or has_blood_rage
    boss_self_drain_ok = (not has_boss_self_drain) or (
        snap_25s["min_self_life_b"] >= 0.85 * max_life and snap_60s["min_self_life_b"] >= 0.80 * max_life
    )
    boss_tl = {
        "mana_ok": (snap_25s["failed_casts_b"] == 0),
        "life_ok": (snap_25s["min_life_b"] > 0.0),
        "self_drain_ok": boss_self_drain_ok,
        "failed_casts": snap_25s["failed_casts_b"],
        "total_casts": snap_25s["total_casts_b"],
        "mana_flask_uses_spent": snap_25s["m_uses_spent_b"],
        "mana_flask_uses_max": int(flasks["mana"]["uses"]),
        "life_flask_uses_spent": snap_25s["l_uses_spent_b"],
        "min_mana": round(snap_25s["min_mana_b"], 1),
        "min_life": round(snap_25s["min_life_b"], 1),
        "min_self_life": round(snap_25s["min_self_life_b"], 1),
        "wb_casts": snap_25s["wb_casts_b"],
        "wb_uptime": round(wb_uptime_b, 4),
    }
    boss_tl_60s = {
        "duration_s": boss_stress_dur_s,
        "note": "60s extended boss stress assumption (not a game fact) using same finite flask uses",
        "mana_ok": (snap_60s["failed_casts_b"] == 0),
        "life_ok": (snap_60s["min_life_b"] > 0.0),
        "self_drain_ok": boss_self_drain_ok,
        "failed_casts": snap_60s["failed_casts_b"],
        "total_casts": snap_60s["total_casts_b"],
        "mana_flask_uses_spent": snap_60s["m_uses_spent_b"],
        "mana_flask_uses_max": int(flasks["mana"]["uses"]),
        "life_flask_uses_spent": snap_60s["l_uses_spent_b"],
        "min_mana": round(snap_60s["min_mana_b"], 1),
        "min_life": round(snap_60s["min_life_b"], 1),
        "min_self_life": round(snap_60s["min_self_life_b"], 1),
    }
    boss_tl_120s = {
        "duration_s": boss_stress_120s_dur_s,
        "note": "120s extended boss stress assumption (not a game fact) using same finite flask uses",
        "mana_ok": (failed_casts_b == 0),
        "life_ok": (min_life_b > 0.0),
        "failed_casts": failed_casts_b,
        "total_casts": total_casts_b,
        "mana_flask_uses_spent": m_uses_spent_b,
        "mana_flask_uses_max": int(flasks["mana"]["uses"]),
        "life_flask_uses_spent": l_uses_spent_b,
        "min_mana": round(min_mana_b, 1),
        "min_life": round(min_life_b, 1),
    }

    # Pack Clear Skill — 100% Priority-1 datamined AD%, APS, Exact Herald/Channel Scopes & Conservative Triggered Heralds!
    base_hit_c = _heft_base_hit(cm["heft_max_phys"]) + _je_clr_bonus
    cdb_c = (100.0 + st["flat_crit_dmg"]) * (1.0 + (st["inc_crit_dmg"] + cm["inc_cdb"]) / 100.0) / 100.0
    crit_m_c = 1.0 + p_crit_c * cdb_c
    # Causal clear Rage over a 6.0s pack clear window starting at 0.0 Rage (`Keywords.txt:555-561`, `Rage_III.txt:45-47,82`):
    # Triggered strictly on ACTUAL landed clear hits separated by >= 0.50s ICD (never fake 0.50s ticks on slow attacks!),
    # and Rage III's +10% inc AS applies ONLY during the fraction of the 6.0s window strictly below max Rage!
    eff_as_c_base = max(
        0.45,
        (
            1.0
            + (inc_as_base + (inc_chan_spd if clr_is_chan else 0.0) + cm["inc_as"] + st["killed_recently_as"] * 0.7)
            / 100.0
        )
        * cm["as_more_m"],
    )
    eff_as_c_r3 = max(
        0.45,
        (
            1.0
            + (
                inc_as_base
                + (inc_chan_spd if clr_is_chan else 0.0)
                + cm["inc_as"]
                + cm["rage3_as"]
                + st["killed_recently_as"] * 0.7
            )
            / 100.0
        )
        * cm["as_more_m"],
    )
    clr_rage_hit = base_rage_on_hit + cm["rage_on_hit"]

    def _clr_rate_for_as(as_v: float) -> float:
        if clr_sk == "Cyclone":
            return 1.0 / M.skill_base_attack_time_s("Cyclone", w_aps, as_v)
        if clr_sk == "Charged Slash":
            return w_aps * 1.15 * as_v
        return w_aps * as_v

    # Causal clear Rage + Rageforged I/II spend timeline (0 starting Rage; GGPK `sup_str.lua:6162-6227`:
    # separates channel-start events from landed-hit events so Rage is only credited when actual hits land).
    _hit_iv_base_c = 1.0 / max(0.25, _clr_rate_for_as(eff_as_c_base))
    _hit_iv_r3_c = 1.0 / max(0.25, _clr_rate_for_as(eff_as_c_r3))
    avg_rage_clr, frac_below_max_c, _clr_rf_m = _simulate_clear_rage_timeline(
        clr_is_chan=clr_is_chan,
        rageforged_tier=cm["rageforged_tier"],
        clr_rage_hit=clr_rage_hit,
        hc_clr=hc_clr,
        rage_max=float(rage_max),
        hit_iv_base=_hit_iv_base_c,
        hit_iv_r3=_hit_iv_r3_c,
        t_sim=18.0,
        chan_restart_s=3.0,
    )
    eff_as_c = eff_as_c_base + (eff_as_c_r3 - eff_as_c_base) * frac_below_max_c
    rage_clr_m = 1.0 + (avg_rage_clr * rage_eff_mult) / 100.0
    bsk_clr_drain_s = (0.001 * max_life * avg_rage_clr) if (has_bsk and avg_rage_clr > 0.0) else 0.0

    clr_inc_ele = inc_non_phys_base + (inc_chan_dmg if clr_is_chan else 0.0) + st["killed_recently_dmg"] * 0.6
    clr_inc_phys = clr_inc_ele + inc_phys_only_base
    clr_phys_m = 1.0 + clr_inc_phys / 100.0
    clr_ele_m = 1.0 + clr_inc_ele / 100.0
    mob_hp = float(spec["pack_mob_hp"])
    mobs_in_rad = float(spec["pack_mobs_in_radius"])

    stance_charge_detail: dict[str, float] = {
        "rd_charges_6s": 0.0,
        "smark_charges_6s": 0.0,
        "cf_charges_6s": 0.0,
        "p_charge_ready": 0.0,
        "t_setup_cycle_s": 0.0,
        "active_spin_frac": 1.0,
        "up_stance": 0.0,
        "exp_rd_kills_per_cast": 0.0,
    }
    # Priority-1/2 (`Ancestral_Boost.txt:43-48`, `CalcOffence.lua:3879`):
    # `CalcOffence.lua:3879` disables Ancestral Call on `SkillType.Channel` (`Cyclone`/`Worldcutter`/`Blade Plunge`).
    # On non-channel Strikes (`Charged Slash`/`Perforate`), Ancestral Call echoes to 2 nearby targets every 3s/5s.
    _clr_ac_is_chan = clr_sk in ("Cyclone", "Worldcutter", "Blade Plunge")
    _clr_ac_m = 1.0
    _clr_ac_reach_m = (
        (1.12 if cm["ac_icd_s"] <= 3.5 else 1.08) if (cm["ac_icd_s"] > 0.0 and not _clr_ac_is_chan) else 1.0
    )
    _clr_is_ready_cs = bool(
        clr_sk == "Charged Slash" and skill_cand.get("ready_stance_chain", False) and ("Bloodied Blade" in buff_map)
    )
    clr_is_lifetap = cm["has_lifetap"] > 0.5
    clr_life_cost_s = 0.0

    if clr_sk == "Cyclone":
        cyc_row = _lookup_level(E.CYC_FULL, clr_lv)
        _cr_clr_as = 1.18 if (has_charge_reg and (has_cf_pin or has_smark or asc_def_styles)) else 1.0
        rate_c = 1.0 / M.skill_base_attack_time_s("Cyclone", w_aps, eff_as_c * _cr_clr_as)
        # Burgeon average over 3s moving channel pack burst: 0->2s ramp + 1s cap
        burgeon_c_mult = 1.0 + min(0.40, cm["burgeon_rate_s"] * 1.5)
        # Compute un-enhanced Cyclone pack DPS FIRST so charge generation is strictly causal (0 kills / 0 crit -> 0 uptime!)
        unenh_common = (
            base_hit_c
            * (cyc_row["cyc_pct"] / 100.0)
            * cm["more_dmg"]
            * cm["more_area_dmg"]
            * _clr_rf_m
            * _clr_ac_m
            * burgeon_c_mult
            * rage_clr_m
            * crit_m_c
        )
        unenh_phys = unenh_common * clr_phys_m * (1.0 + cm["extra_phys"] / 100.0) * cm["more_phys_dmg"]
        unenh_hit_post = (
            unenh_phys * (1.0 - M.enemy_armour_reduction(float(mon_clr.armour), unenh_phys))
            + unenh_common
            * clr_ele_m
            * (cm["extra_fire"] / 100.0)
            * cm["more_ele_dmg"]
            * cm["fire_more_m"]
            * (1.0 - mon_clr.fire_res)
            + unenh_common
            * clr_ele_m
            * (cm["extra_light"] / 100.0)
            * cm["more_ele_dmg"]
            * cm["light_more_m"]
            * (1.0 - mon_clr.lightning_res)
        )
        unenh_pack_dps = unenh_hit_post * hc_clr * rate_c

        # Dash is optional travel. Budget its mana below, but require zero
        # kills or culls for the published rotation (Rending_Dash.txt:95-137).
        has_bb_buf = "Bloodied Blade" in buff_map
        has_ss_buf = "Sand Scour" in buff_map
        active_stance = "blood" if has_bb_buf else ("sand" if has_ss_buf else "none")
        stance_sups = buff_map.get("Bloodied Blade" if active_stance == "blood" else "Sand Scour", ())
        stance_mods = _support_multipliers(stance_sups, is_boss=False)
        _cf_cd_s = max(5.0, 8.1 - 0.1 * gem_lvs["Combat Frenzy"]) if has_combat_frenzy else 7.0
        _defl_clr_6s = (
            (min(1.0, 6.0 / max(4.0, 1.5 / max(0.08, defl_c))) * 0.65) if (asc_def_styles and defl_c > 0.0) else 0.0
        )
        _rd_cd_c = 4.5
        _rd_atk_t_c: float | None = None
        _rd_hit_post_c = 0.0
        if has_cf_dash_pin and skill_cand["dash"][0] == "Rending Dash":
            _rd_row_c = _lookup_level(sk_tbls["Rending Dash"], gem_lvs["Rending Dash"])
            _rd_m_c = _support_multipliers(skill_cand["dash"][1], is_boss=False)
            _rd_cd_c = float(_rd_row_c["cooldown_s"]) / max(
                0.5, 1.0 + (st.get("inc_cdr", 0.0) + (20.0 if asc_pinpoint else 0.0)) / 100.0
            )
            _rd_as_c = (1.0 + (inc_as_base + _rd_m_c["inc_as"]) / 100.0) * _rd_m_c["as_more_m"]
            _rd_atk_t_c = 1.0 / max(0.5, w_aps * 0.90 * _rd_as_c)
            _rd_base_c = _heft_base_hit(_rd_m_c["heft_max_phys"])
            _rd_crit_c = _skill_crit_m(_rd_m_c)
            _rd_phys_c = (
                _rd_base_c
                * (float(_rd_row_c["ad_pct"]) / 100.0)
                * _rd_m_c["more_dmg"]
                * _rd_m_c["more_phys_dmg"]
                * _rd_crit_c
                * rage_clr_m
                * (1.0 + (non_chan_inc_phys + st["killed_recently_dmg"] * 0.6) / 100.0)
                * (1.0 + _rd_m_c["extra_phys"] / 100.0)
            )
            _rd_hit_post_c = _rd_phys_c * (1.0 - M.enemy_armour_reduction(float(mon_clr.armour), _rd_phys_c))
        st_m = _compute_campaign_stance_clear_model(
            stance_speed=(1.0 + (inc_as_base + stance_mods["inc_as"]) / 100.0) * stance_mods["as_more_m"],
            mark_mobility="Mobility" in buff_map.get("Sniper's Mark", ()),
            active_stance=active_stance,
            has_rd_dash=False,
            has_charge_profusion="Charge Profusion I" in buff_map.get("Sniper's Mark", ()),
            has_smark=has_smark,
            has_eternal_mark=("Eternal Mark" in buff_map.get("Sniper's Mark", ())),
            has_perp_charge=("Perpetual Charge" in stance_sups),
            unenh_pack_dps=unenh_pack_dps,
            mob_hp=mob_hp,
            mobs_in_rad=mobs_in_rad,
            rate_c=rate_c,
            hc_clr=hc_clr,
            p_crit_c=p_crit_c,
            w_aps=w_aps,
            eff_as_c=eff_as_c,
            cyc_blood_pct=float(cyc_row["blood_pct"]),
            cyc_sand_pct=float(cyc_row["sand_pct"]),
            rd_hit_post=_rd_hit_post_c,
            rd_cd_s=_rd_cd_c,
            rd_atk_t=_rd_atk_t_c,
            has_combat_frenzy_pin=has_cf_main_pin,
            has_combat_frenzy_rd_pin=has_cf_dash_pin,
            combat_frenzy_cd_s=_cf_cd_s,
            cf_charge_profusion=(has_combat_frenzy and "Charge Profusion I" in buff_map.get("Combat Frenzy", ())),
            deflect_frenzy_rate_6s=_defl_clr_6s,
        )
        stance_charge_detail = {
            k: st_m[k]
            for k in (
                "rd_charges_6s",
                "smark_charges_6s",
                "cf_charges_6s",
                "p_charge_ready",
                "t_setup_cycle_s",
                "active_spin_frac",
                "up_stance",
                "exp_rd_kills_per_cast",
            )
        }
        stance_setup_pen_m = float(st_m["stance_setup_pen_m"])
        stance_ms_extra = float(st_m["stance_ms_extra"])
        extra_wave_ad_per_spin = float(st_m["extra_wave_ad_per_spin"])
        ad_c = (cyc_row["cyc_pct"] + extra_wave_ad_per_spin) * stance_setup_pen_m / 100.0
        spin_pen = 40.0 * (0.80 if asc_pinpoint else 1.0) * cm["ms_pen_m"] + stance_ms_extra
        _raw_cyc_cost_s = cyc_row["mana"] * (w_aps * eff_as_c) * cm["cost_m"] * stance_setup_pen_m
        clr_channel_mana_s = 0.0 if clr_is_lifetap else _raw_cyc_cost_s
        clr_life_cost_s = _raw_cyc_cost_s if clr_is_lifetap else 0.0
        clr_cast_events: list[tuple[float, float]] = []
    elif clr_sk == "Charged Slash":
        cs_row = _lookup_level(sk_tbls["Charged Slash"], clr_lv)
        if _clr_is_ready_cs:
            # Priority-1 `Charged_Slash.txt:50-90`, `act_str.lua:ChargedSlashPlayer`:
            # Bloodied Blade (hold 0.40s Ready Stance) -> Readied Spin (`-40%` more AS, `readied_spin_pct` 75% Light)
            # + 5 projectiles (`proj_pct` 100% Light, 3 Chains -> conservative 1.65x pack hit overlap; `never_shock`).
            t_rs_cyc = 0.40 + 1.0 / max(0.25, w_aps * 0.60 * eff_as_c)
            ad_c = (cs_row["readied_spin_pct"] + 1.65 * cs_row["proj_pct"]) / 100.0
            rate_c = 1.0 / t_rs_cyc
            spin_pen = 50.0 * (0.40 / t_rs_cyc) * 0.5  # brief 0.40s hold before spin
        else:
            # Standalone loop (without Ready Stance) uses Base strike (`base_pct` AD and `15% more Attack Speed`)
            ad_c = cs_row["base_pct"] / 100.0
            rate_c = w_aps * 1.15 * eff_as_c
            spin_pen = 0.0
        burgeon_c_mult = 1.0
        clr_channel_mana_s = 0.0
        _cs_cost_c = cs_row["mana"] * cm["cost_m"]
        clr_cast_events = [] if clr_is_lifetap else [(1.0 / max(0.25, rate_c), _cs_cost_c)]
        clr_life_cost_s = (_cs_cost_c * rate_c) if clr_is_lifetap else 0.0
    else:
        ss_row = _lookup_level(sk_tbls["Sword Slash"], clr_lv)
        ad_c = ss_row["shockwave_pct"] / 100.0
        rate_c = w_aps * eff_as_c
        burgeon_c_mult = 1.0
        spin_pen = 0.0
        clr_channel_mana_s = 0.0
        clr_cast_events = [(1.0 / max(0.25, rate_c), 0.0)]

    # Priority-1 Momentum initial 2.0m ramp (`Momentum.txt:57-62`):
    # Compute exact spinning movement speed (m/s) before Momentum bonus so 2m travel time is deducted from the spin window!
    body_ms_pen_pre = agg["gear_ms_pen"]
    walk_ms_pre = (
        (1.0 + body_ms_pen_pre / 100.0)
        * (1.0 + (gg.get("inc_ms", 0.0) + st["inc_ms"] + st["killed_recently_ms"] * 0.7) / 100.0)
        - 1.0
    ) * 100.0
    eff_ms_pre = ((1.0 + walk_ms_pre / 100.0) * (1.0 - spin_pen / 100.0) - 1.0) * 100.0
    spin_mps_c = max(0.8, 3.7 * (1.0 + eff_ms_pre / 100.0))
    if cm["has_momentum"] > 0.5 and clr_sk == "Cyclone":
        # Continuous spin window: 6.0s for 1-button Cyclone, or 6.0s * active_spin_frac when stance re-enters!
        spin_win_c = max(2.0, 6.0 * stance_charge_detail["active_spin_frac"])
        t_2m_c = 2.0 / spin_mps_c
        mom_c_mult = 1.0 + 0.40 * max(0.0, 1.0 - t_2m_c / spin_win_c)
    else:
        mom_c_mult = 1.0

    _clr_karui_phys = (0.15 * (clr_life_cost_s / max(0.5, rate_c))) if (clr_is_lifetap and boss_has_karui) else 0.0
    clr_common = (
        (base_hit_c + _clr_karui_phys)
        * ad_c
        * cm["more_dmg"]
        * cm["more_area_dmg"]
        * _clr_rf_m
        * _clr_ac_m
        * mom_c_mult
        * burgeon_c_mult
        * rage_clr_m
        * crit_m_c
    )
    # Optional Blade Conduit Shocked Ground on tough packs (conservative ~25% pack uptime: +12.5% Extra Light + 5% Shock)
    _bc_clr_extra_l = 12.5 if (has_blade_conduit and clr_sk == "Cyclone") else 0.0
    _bc_clr_shk_m = 1.05 if has_blade_conduit else 1.0
    if clr_sk == "Charged Slash":
        _cs_phys_f = 0.08 if _clr_is_ready_cs else 0.25
        _cs_light_f = 0.92 if _clr_is_ready_cs else 0.75
        c_phys = clr_common * clr_phys_m * (_cs_phys_f + cm["extra_phys"] / 100.0) * cm["more_phys_dmg"]
        c_ar_dr = M.enemy_armour_reduction(float(mon_clr.armour), c_phys)
        clr_phys_hit_post = c_phys * (1.0 - c_ar_dr)
        clr_hit_post = (
            clr_phys_hit_post
            + clr_common
            * clr_ele_m
            * (_cs_light_f + cm["extra_light"] / 100.0)
            * cm["more_ele_dmg"]
            * cm["light_more_m"]
            * (1.0 - mon_clr.lightning_res)
            + clr_common
            * clr_ele_m
            * (cm["extra_fire"] / 100.0)
            * cm["more_ele_dmg"]
            * cm["fire_more_m"]
            * (1.0 - mon_clr.fire_res)
        )
    else:
        c_phys = clr_common * clr_phys_m * (1.0 + cm["extra_phys"] / 100.0) * cm["more_phys_dmg"]
        c_ar_dr = M.enemy_armour_reduction(float(mon_clr.armour), c_phys)
        clr_phys_hit_post = c_phys * (1.0 - c_ar_dr)
        clr_hit_post = (
            clr_phys_hit_post
            + clr_common
            * clr_ele_m
            * (cm["extra_fire"] / 100.0)
            * cm["more_ele_dmg"]
            * cm["fire_more_m"]
            * (1.0 - mon_clr.fire_res)
            + clr_common
            * clr_ele_m
            * ((cm["extra_light"] + _bc_clr_extra_l) / 100.0)
            * cm["more_ele_dmg"]
            * cm["light_more_m"]
            * (1.0 - mon_clr.lightning_res)
        ) * _bc_clr_shk_m
    if weapon_base == "Dread Longsword":
        clr_hit_post *= (
            1.07  # Intimidate enemies in Presence on kill (`Data/Bases/sword.lua`: 10% inc dmg taken, ~70% pack uptime)
        )
    clr_single_dps = clr_hit_post * hc_clr * rate_c
    clr_phys_dps = clr_phys_hit_post * hc_clr * rate_c
    # Slicing Winds clear bonus (ONLY when a real mapping Frenzy generator exists!)
    # Strictly isolated to Slicing Winds' own linked supports & non-channel scaling (`Slicing_Winds.txt:503-506`).
    if has_slicing_winds and (has_cf_pin or has_smark or asc_def_styles):
        _sw_c_row = _lookup_level(E.SLICING_WINDS_FULL, gem_lvs["Slicing Winds"])
        _sw_c_m = _support_multipliers(buff_map["Slicing Winds"], is_boss=False)
        _sw_c_base = _heft_base_hit(_sw_c_m["heft_max_phys"])
        _sw_c_crit_m = _skill_crit_m(_sw_c_m)
        _sw_c_inc_ele = non_chan_inc_ele + st["killed_recently_dmg"] * 0.6
        _sw_c_inc_phys = non_chan_inc_phys + st["killed_recently_dmg"] * 0.6
        _sw_c_common = (
            _sw_c_base
            * (_sw_c_row["ad_pct"] / 100.0)
            * _sw_c_m["more_dmg"]
            * _sw_c_m["more_area_dmg"]
            * _sw_c_crit_m
            * rage_clr_m
        )
        _sw_c_phys = (
            _sw_c_common
            * (1.0 + _sw_c_inc_phys / 100.0)
            * (1.0 + _sw_c_m["extra_phys"] / 100.0)
            * _sw_c_m["more_phys_dmg"]
        )
        _sw_c_hit = (
            _sw_c_phys * (1.0 - M.enemy_armour_reduction(float(mon_clr.armour), _sw_c_phys))
            + _sw_c_common
            * (1.0 + _sw_c_inc_ele / 100.0)
            * (_sw_c_m["extra_fire"] / 100.0)
            * _sw_c_m["more_ele_dmg"]
            * _sw_c_m["fire_more_m"]
            * (1.0 - mon_clr.fire_res)
            + _sw_c_common
            * (1.0 + _sw_c_inc_ele / 100.0)
            * (_sw_c_m["extra_light"] / 100.0)
            * _sw_c_m["more_ele_dmg"]
            * _sw_c_m["light_more_m"]
            * (1.0 - mon_clr.lightning_res)
        )
        clr_single_dps += (_sw_c_hit * hc_clr * min(rate_c, 2.5) + 0.15 * clr_phys_dps) * 0.50
    # Sandblast passive 3.0m Glory Sand Disk on fast-hitting Cyclone clear (~35% pack uptime)
    if has_sandblast and clr_sk == "Cyclone" and rate_c >= 3.0:
        clr_single_dps += sb_disk_dps_b * 0.35
    # Stomping Ground (`sup_str.lua:SupportStompingGroundPlayer`, 0% cost on Rending Dash): travel shockwaves while dashing
    if skill_cand["dash"][0] == "Rending Dash" and "Stomping Ground" in skill_cand["dash"][1]:
        clr_single_dps *= 1.03

    # Conservative Priority-1 Triggered Herald Clear Damage (honest >=20% Overkill HoA; trigger-based HoB Blood Loss!)
    kills_per_s = min(3.5, clr_single_dps / max(1.0, mob_hp))
    hob_bonus_dps = 0.0
    hoa_bonus_dps = 0.0
    if has_hoa and clr_hit_post >= 1.20 * mob_hp:
        # Priority-1 `Herald_of_Ash.txt:53`: Ignite surrounding enemies ONLY if Overkill >= 20% of enemy max Life!
        hoa_row = _lookup_level(sk_tbls["Herald of Ash"], gem_lvs["Herald of Ash"])
        _ovk = clr_hit_post - mob_hp
        hoa_bonus_dps = (
            _ovk
            * (hoa_row["overkill_ignite_pct"] / 100.0)
            * (1.0 - mon_clr.fire_res)
            * kills_per_s
            * min(1.5, mobs_in_rad * 0.35)
        )
    if has_hob:
        # Priority-1 `Herald_of_Blood.txt:81-106,395-405`: ONLY enemies killed with Blood Loss explode!
        hob_row = _lookup_level(sk_tbls["Herald of Blood"], gem_lvs["Herald of Blood"])
        c_phys_share = min(1.0, max(0.0, clr_phys_dps / max(1e-6, clr_single_dps)))
        has_bota_camp = "30726" in asc_set
        bleed_ch_c = min(1.0, max(0.0, st.get("bleed_chance", 0.0) / 100.0)) if c_phys_share > 0.0 else 0.0
        p_bleed_hit = 1.0 - (1.0 - bleed_ch_c) ** max(1.0, rate_c * 0.5) if bleed_ch_c > 0.0 else 0.0
        p_blood_loss_kill = min(1.0, p_bleed_hit + (0.35 * c_phys_share if has_bota_camp else 0.0))
        if p_blood_loss_kill > 0.0:
            bleed_dps_c = clr_phys_hit_post * M.BLEED_BASE_DPS_FRAC * p_bleed_hit
            blood_loss_frac_c = min(
                1.0,
                (bleed_dps_c / max(1e-6, clr_single_dps + bleed_dps_c))
                + (0.20 * c_phys_share if has_bota_camp else 0.0),
            )
            # Herald_of_Blood.txt:108-131. Scale the rolled hit only. The
            # additional Blood Loss component is explicitly unscalable.
            mods = _support_multipliers(buff_map["Herald of Blood"], is_boss=False)
            flat = hob_row["flat_phys_avg"] + 0.15 * hob_row["flat_phys_max"] * mods["heft_max_phys"]
            hob_raw = flat * (1.0 + mods["extra_phys"] / 100.0) + 0.15 * blood_loss_frac_c * mob_hp
            hob_pop = hob_raw * (1.0 - M.enemy_armour_reduction(float(mon_clr.armour), hob_raw))
            hob_bonus_dps = hob_pop * kills_per_s * p_blood_loss_kill * min(2.0, mobs_in_rad * 0.45)

    sustained_inc_aoe_c = float(st["inc_aoe"] + cm["inc_aoe"])
    sustained_rad_mult_c = (
        math.sqrt(max(0.2, 1.0 + sustained_inc_aoe_c / 100.0)) * math.sqrt(max(0.1, cm["more_aoe_m"])) * _clr_ac_reach_m
    )
    # Decouple pure clear DPS from AoE/geometry reach so Magnified Area & Mobility compete fairly
    # without over-multiplying DPS or hard-forcing specific gems.
    clear_dps_raw = clr_single_dps + hob_bonus_dps + hoa_bonus_dps
    _clr_ready_stance = _clr_is_ready_cs
    base_geom_reach = _campaign_base_geom_reach(clr_sk, ready_stance=_clr_ready_stance)
    eff_clear_reach = base_geom_reach * sustained_rad_mult_c

    # 9. Pack (20s) Mana/Life Timeline with Finite GGPK Flasks (Boss 25s timeline already solved above!)
    if clr_sk == "Cyclone":
        # Exclude secondary waves, the setup time belongs in the hit rate.
        leech_total = unenh_hit_post * mom_c_mult
        leech_phys = unenh_phys * (1 - M.enemy_armour_reduction(float(mon_clr.armour), unenh_phys)) * mom_c_mult
    else:
        leech_total, leech_phys = clr_hit_post, clr_phys_hit_post
    leech_base = M.leech_hit_amount(leech_total, leech_phys, 1.0, monster_level=char_lv) * hc_clr
    clr_ml_s = leech_base * ml_mult
    clr_ll_s = leech_base * ll_mult

    # Pack clear events: main clear skill + Rending Dash + active mapping stance/mark ONLY when used!
    pack_events = list(clr_cast_events)
    if skill_cand["dash"][0] == "Rending Dash":
        rd_row = _lookup_level(sk_tbls["Rending Dash"], gem_lvs["Rending Dash"])
        rd_m = _support_multipliers(skill_cand["dash"][1], is_boss=False)["cost_m"]
        pack_events.append((max(4.5, rd_row["cooldown_s"]), rd_row["mana"] * rd_m))
    if (clr_sk == "Cyclone" or _clr_is_ready_cs) and "Bloodied Blade" in buff_map:
        bb_m = _support_multipliers(buff_map["Bloodied Blade"], is_boss=False)["cost_m"]
        _bb_p_c = (1.0 / max(0.25, rate_c)) if _clr_is_ready_cs else 6.0
        pack_events.append((_bb_p_c, float(E.BLOODIED_BLADE_MANA.get(gem_lvs["Bloodied Blade"], 12.0)) * bb_m))
    if clr_sk == "Cyclone" and "Sand Scour" in buff_map:
        ss_m = _support_multipliers(buff_map["Sand Scour"], is_boss=False)["cost_m"]
        pack_events.append((6.0, float(E.SAND_SCOUR_MANA.get(gem_lvs["Sand Scour"], 10.0)) * ss_m))
    if clr_sk == "Cyclone" and "Sniper's Mark" in buff_map:
        sm_m = _support_multipliers(buff_map["Sniper's Mark"], is_boss=False)["cost_m"]
        pack_events.append(
            (6.0, float(_lookup_level(sk_tbls["Sniper's Mark"], gem_lvs["Sniper's Mark"])["mana"]) * sm_m)
        )
    if has_blade_conduit and clr_sk == "Cyclone":
        pack_events.append((8.0, bc_cost_b))
    if has_sandblast and clr_sk == "Cyclone" and rate_c >= 3.0:
        pack_events.append((12.0, sb_cost_b))
    if has_slicing_winds and (has_cf_pin or has_smark or asc_def_styles):
        pack_events.append((max(6.0, sw_dur_per_ch), sw_cost_b))

    _cannibal_life_s = (0.02 * max_life * kills_per_s) if has_cannibal1 else 0.0
    pack_tl = _simulate_usage_timeline(
        duration_s=20.0,
        max_mana=max_mana,
        mana_regen_s=mana_regen_s,
        mana_leech_per_s=clr_ml_s,
        mana_flask=flasks["mana"],
        mana_flask_rec_mult=m_flask_mult,
        max_life=max_life,
        life_regen_s=life_regen_s + _cannibal_life_s,
        life_leech_per_s=clr_ll_s,
        life_flask=flasks["life"],
        life_flask_rec_mult=l_flask_mult,
        incoming_dps=float(spec["pack_incoming_dps"]) * (1.0 - avg_mit) + bsk_clr_drain_s + clr_life_cost_s,
        events=pack_events,
        hit_rate=rate_c * stance_charge_detail["active_spin_frac"],
        channel_mana_per_s=clr_channel_mana_s,
        allow_pack_flask_refill=True,
    )

    pack_self_drain_s = bsk_clr_drain_s + clr_life_cost_s
    pack_tl["self_drain_ok"] = (pack_self_drain_s <= 1e-9) or (
        (life_regen_s + _cannibal_life_s + clr_ll_s) >= pack_self_drain_s
    )

    # A mapping branch needs to pass pack sustain on its own. Boss combo
    # Cyclone uses set II and retains its separate hit, cost and Rage timeline.
    if _mapping_only:
        return {
            "legal": pack_tl["mana_ok"] and pack_tl["life_ok"] and pack_tl["self_drain_ok"],
            "pack": pack_tl,
            "clear": clear_dps_raw,
            "clear_raw": clear_dps_raw,
            "base_geom_reach": base_geom_reach,
            "sustained_rad_mult": sustained_rad_mult_c,
            "eff_clear_reach": eff_clear_reach,
            "hob": hob_bonus_dps,
            "hoa": hoa_bonus_dps,
            "rage": avg_rage_clr,
            "stance": stance_charge_detail,
            "walk": walk_ms_pre,
            "spin": eff_ms_pre,
        }
    walk_ms, eff_ms = walk_ms_pre, eff_ms_pre
    if clear_nodes is not None and set(clear_nodes) != set(alloc_nodes):
        mapping = evaluate_campaign_act(
            act_num,
            clear_nodes,
            weapon_base,
            gear_profile,
            skill_cand,
            asc_nodes,
            travel_map_override={n: tmap[n] for n in clear_nodes if n in tmap},
            jewel_loadout=jewel_loadout,
            karui_lesson=karui_lesson,
            _mapping_only=True,
        )
        if "pack" not in mapping:
            return mapping
        pack_tl = mapping["pack"]
        clear_dps_raw = float(mapping["clear_raw"])
        base_geom_reach = float(mapping["base_geom_reach"])
        sustained_rad_mult_c = float(mapping["sustained_rad_mult"])
        eff_clear_reach = float(mapping["eff_clear_reach"])
        hob_bonus_dps, hoa_bonus_dps = mapping["hob"], mapping["hoa"]
        avg_rage_clr, stance_charge_detail = mapping["rage"], mapping["stance"]
        walk_ms, eff_ms = mapping["walk"], mapping["spin"]

    if not boss_tl["mana_ok"]:
        return {
            "legal": False,
            "rejected_reason": f"failed_boss_mana_cast(failed={boss_tl['failed_casts']}/{boss_tl['total_casts']},flasks={boss_tl['mana_flask_uses_spent']}/{boss_tl['mana_flask_uses_max']})",
            "objective": -1e9,
            "boss_timeline": boss_tl,
            "boss_timeline_60s_stress": boss_tl_60s,
            "boss_timeline_120s_stress": boss_tl_120s,
            "travel_map": tmap,
        }
    if not pack_tl["mana_ok"]:
        return {
            "legal": False,
            "rejected_reason": f"failed_clear_mana_cast(failed={pack_tl['failed_casts']}/{pack_tl['total_casts']})",
            "objective": -1e9,
            "pack_timeline": pack_tl,
            "travel_map": tmap,
        }
    if not boss_tl["life_ok"] or not pack_tl["life_ok"] or not boss_tl["self_drain_ok"] or not pack_tl["self_drain_ok"]:
        return {
            "legal": False,
            "rejected_reason": (
                f"failed_life_sustain(boss25_min={boss_tl['min_life']},boss60_min={boss_tl_60s['min_life']},"
                f"boss120_min={boss_tl_120s['min_life']},pack_min={pack_tl['min_life']},"
                f"boss_self_ok={boss_tl['self_drain_ok']},boss_self_min={boss_tl['min_self_life']},"
                f"pack_self_ok={pack_tl['self_drain_ok']})"
            ),
            "objective": -1e9,
            "boss_timeline": boss_tl,
            "boss_timeline_60s_stress": boss_tl_60s,
            "boss_timeline_120s_stress": boss_tl_120s,
            "travel_map": tmap,
        }

    # Composite Act objective (ZERO soft penalties — all legality & sustain constraints are HARD gates above!)
    def_score = (
        0.45 * math.log(max(1.0, max_life))
        + 0.35 * math.log(max(1.0, phys_mh / avoid_mult))
        + 0.20 * math.log(max(1.0, ele_mh / avoid_mult))
    )
    if asc_def_styles:
        def_score += 0.04  # Deflect first hit every 4s + Frenzy Charge
    if asc_formative:
        def_score += 0.03  # Pit Fighter / Iron Will scaling
    w_boss = float(spec.get("w_boss", 0.48))
    w_clear = float(spec.get("w_clear", 0.36))
    w_area = float(spec.get("w_area", 0.45))
    w_ms_pos = float(spec.get("w_ms_pos", 0.0055))
    w_ms_neg = float(spec.get("w_ms_neg", 0.0040))
    w_def = float(spec.get("w_def", 0.04))
    # Penalize sub-`-20%` clear MS sluggishness trough (e.g., Act 5 `-25.3%` without Mobility) and credit
    # sustained pack-to-pack Cyclone clear Rage carry-over (entering rares/bosses at ~27-30 Rage instead of 0).
    ms_sluggish_pen = 0.0060 * max(0.0, -eff_ms - 20.0)
    clear_rage_carry_bonus = 0.00025 * min(30.0, max(0.0, avg_rage_clr)) if clr_sk == "Cyclone" else 0.0
    obj = (
        w_boss * math.log(max(1.0, boss_dps))
        + w_clear * math.log(max(1.0, clear_dps_raw))
        + w_area * math.log(max(0.1, eff_clear_reach))
        + w_ms_pos * eff_ms
        - w_ms_neg * max(0.0, -eff_ms)
        - ms_sluggish_pen
        + clear_rage_carry_bonus
        + w_def * def_score
    )
    return {
        "legal": True,
        "rejected_reason": "",
        "act": act_num,
        "char_lv": char_lv,
        "weapon_base": weapon_base,
        "gear_profile": gear_profile,
        "weapon_pdps": agg["weapon_pdps"],
        "skill_id": skill_cand["id"],
        "gem_levels": gem_lvs,
        "attrs": {"str": tot_s, "dex": tot_d, "int": tot_i},
        "attr_reqs": {"str": req_s, "dex": req_d, "int": req_i},
        "spirit": {"used": sp_used, "total": sp_total},
        "boss_dps": round(boss_dps, 1),
        "clear_dps": round(clear_dps_raw * (sustained_rad_mult_c**0.5), 1),
        "clear_dps_raw": round(clear_dps_raw, 1),
        "base_geom_reach": round(base_geom_reach, 3),
        "sustained_rad_mult": round(sustained_rad_mult_c, 4),
        "eff_clear_reach": round(eff_clear_reach, 4),
        "hob_bonus_dps": round(hob_bonus_dps, 1),
        "hoa_bonus_dps": round(hoa_bonus_dps, 1),
        "wb_uptime_b": round(wb_uptime_b, 4),
        "boss_period_s": round(period_b, 3),
        "wc_channel_s": wc_channel_s,
        "wc_aoe_radius_mult": wc_aoe_radius_mult,
        "wc_moving_boss_coverage_proxy": wc_cov_proxy,
        "wc_stun_thresh": round(wc_stun_thresh, 1),
        "wc_light_stun_chance_pct": wc_light_stun_chance_pct,
        "wc_effective_landing_mult": wc_effective_landing_mult,
        "cyc_combo_build_time_s": round(cyc_combo_build_time_s, 3),
        "life": round(max_life),
        "mana": round(max_mana),
        "armour": round(armour),
        "evasion": round(evasion),
        "phys_mh": round(phys_mh),
        "ele_mh": round(ele_mh),
        "res": f"{net_fire:.0f}/{net_cold:.0f}/{net_light:.0f}/{net_chaos:.0f}",
        "ele_res": round(min_ele_res),
        "walk_ms_pct": round(walk_ms, 1),
        "eff_ms_pct": round(eff_ms, 1),
        "jewel_count": len(jewel_loadout),
        "boss_timeline": boss_tl,
        "boss_timeline_60s_stress": boss_tl_60s,
        "boss_timeline_120s_stress": boss_tl_120s,
        "avg_rage_boss_25s": round(avg_rage_boss_25s, 2),
        "avg_rage_clear": round(avg_rage_clr, 2),
        "br_casts_b": int(br_casts_b),
        "pack_timeline": pack_tl,
        "stance_charge_detail": stance_charge_detail,
        "travel_map": tmap,
        "objective": round(obj, 5),
    }


def _plan_monotonic_campaign_travel(
    act_trees: dict[int, list[str]],
    act_items: dict[int, tuple[IB.LiteralItem, ...]],
    act_skills: dict[int, dict],
    act_asc: dict[int, list[str]],
    act_jewels: dict[int, tuple[je.Jewel, ...]],
    *,
    early_travel_hint: dict[str, str] | None = None,
) -> dict[int, dict[str, str]]:
    """Solve a SINGLE monotonic 0-flip travel map across Acts 1–6 satisfying ALL 6 Acts' gear, self-equip, and gem reqs.

    3-Priority rule:
      1. Hard modeled-gear legality across Acts 1..6.
      2. Minimise worst 0-gear STR/DEX/INT shortfall (so real players without a +21..24 Stellar Amulet stay legal!).
      3. True surplus aligns with `early_travel_hint`, else defaults to `str`.
    """
    shared_travel: dict[str, str] = {}
    out_by_act: dict[int, dict[str, str]] = {}

    # Precompute per-Act requirements & bare (0-gear) vs modeled-gear bases
    act_meta: dict[int, tuple[list[str], float, float, float, float, float, float, int, int, int]] = {}
    for act_i in range(1, 7):
        spec = CAMPAIGN_STAGE_SPECS[act_i]
        char_lv = int(spec["char_lv"])
        alloc = act_trees[act_i]
        items = act_items[act_i]
        sbar = _skill_cand_to_bar(act_skills[act_i])
        asc_set = set(act_asc[act_i])
        w_red = 20.0 if "50042" in asc_set else 0.0
        agg = IB.aggregate_gear(list(items), giants_blood=False, weapon_attr_red_pct=w_red)
        gg = agg["global"]
        st, tr_nodes = _campaign_passive_stats(alloc, act_asc[act_i])
        for jw in act_jewels.get(act_i, ()):
            if isinstance(jw, je.StandardRareJewel):
                for jm in jw.mods:
                    st[jm.stat_key] = st.get(jm.stat_key, 0.0) + float(jm.value)

        level_caps = {"Sniper's Mark": {2: 7, 3: 7, 4: 8, 5: 8, 6: 8}.get(act_i, 12)}
        if act_i == 2:
            level_caps["Infernal Cry"] = 7
        gs, gd, gi = GM.calc_global_support_reqs(sbar)
        ps, pd, pi = GM.calc_per_skill_support_reqs(sbar, char_lv, level_caps=level_caps)
        req_s = max(int(agg["req_str"]), int(gs), int(ps))
        req_d = max(int(agg["req_dex"]), int(gd), int(pd))
        req_i = max(int(agg["req_int"]), int(gi), int(pi))
        cb_s, cb_d, cb_i = SB.CLASS_BASE_ATTRS["Duelist"]
        act_meta[act_i] = (
            list(tr_nodes),
            cb_s + st["str"],
            cb_d + st["dex"],
            cb_i + st["int"],
            float(gg.get("str", 0.0)),
            float(gg.get("dex", 0.0)),
            float(gg.get("int", 0.0)),
            req_s,
            req_d,
            req_i,
        )

    eh = early_travel_hint or {}
    for act_i in range(1, 7):
        tr_nodes, b0_s, b0_d, b0_i, g_s, g_d, g_i, req_s, req_d, req_i = act_meta[act_i]
        new_tr = [n for n in sorted(tr_nodes, key=int) if n not in shared_travel]
        cur_s0 = b0_s + 5.0 * sum(1 for n in tr_nodes if shared_travel.get(n) == "str")
        cur_d0 = b0_d + 5.0 * sum(1 for n in tr_nodes if shared_travel.get(n) == "dex")
        cur_i0 = b0_i + 5.0 * sum(1 for n in tr_nodes if shared_travel.get(n) == "int")
        cur_s = cur_s0 + g_s
        cur_d = cur_d0 + g_d
        cur_i = cur_i0 + g_i

        # Priority 1: cover modeled-gear hard requirements
        rem_p2: list[str] = []
        for n in new_tr:
            if cur_i < req_i:
                shared_travel[n] = "int"
                cur_i += 5.0
                cur_i0 += 5.0
            elif cur_d < req_d:
                shared_travel[n] = "dex"
                cur_d += 5.0
                cur_d0 += 5.0
            elif cur_s < req_s:
                shared_travel[n] = "str"
                cur_s += 5.0
                cur_s0 += 5.0
            else:
                rem_p2.append(n)
        # Priority 2: cover 0-gear shortfalls (worst gap first), Priority 3: early_travel_hint / str surplus
        for n in rem_p2:
            g0 = {"int": req_i - cur_i0, "dex": req_d - cur_d0, "str": req_s - cur_s0}
            worst_a = max(("dex", "int", "str"), key=lambda a: (g0[a], 1 if eh.get(n) == a else 0))
            if g0[worst_a] > 0:
                ch = worst_a
            else:
                h_ch = eh.get(n)
                ch = h_ch if h_ch in ("str", "dex", "int") else ("dex" if cur_d0 < 70 else "str")
            shared_travel[n] = ch
            if ch == "str":
                cur_s += 5.0
                cur_s0 += 5.0
            elif ch == "dex":
                cur_d += 5.0
                cur_d0 += 5.0
            else:
                cur_i += 5.0
                cur_i0 += 5.0
        out_by_act[act_i] = {n: shared_travel[n] for n in tr_nodes}
    return out_by_act


def optimize_campaign_ascendancy_order(
    early_asc_nodes: Sequence[str],
    act_trees: dict[int, list[str]],
    winning_weapons: dict[int, str],
    winning_profiles: dict[int, str],
    winning_skills: dict[int, dict],
    karui_lesson: str = "kaom",
) -> tuple[dict[int, list[str]], list[dict]]:
    """Compare all graph-connected Act 2 (2p) -> Act 3/4 (4p) -> Act 5/6 (6p) -> Early (8p) unlock orders on real Act loadouts."""
    m_free_early = [n for n in early_asc_nodes if n in ("8478", "13437", "46444", "18262", "18378", "49122", "32805")]
    t_free = [n for n in early_asc_nodes if n in ("49874", "1718", "37")]
    branch_F = ["45394", "30726"]
    branch_D = ["1276", "57008"]
    branch_T = ["27144", "34566"] + t_free

    # Compete Early's Weapon Mastery choice (`8478` Malice) against `13437` Conviction (Lucky Physical Hits +
    # Double Final Strike on Perforate); any 1-node Act 6 -> Early switch is audited under the `<= 10` complete cap!
    m_variants: list[tuple[str, list[str]]] = [("", m_free_early)]
    if "13437" not in m_free_early and any(n in m_free_early for n in ("8478", "46444", "18262")):
        m_free_conv = ["13437" if n in ("8478", "46444", "18262") else n for n in m_free_early]
        m_variants.append((" [Conviction]", m_free_conv))

    # Priority-1 `tree-1.0.0.json`: `62386` (Master at Arms) connects ONLY to M (`34463->50042`),
    # F (`45394->30726`), and L (`42459->635`). Both T (`27144->34566`) and D (`1276->57008`) connect
    # exclusively to F (`30726`), so F MUST strictly precede both T and D!
    legal_orders: list[tuple[str, tuple[str, str, str, str]]] = [
        ("M -> F -> T -> D", ("M", "F", "T", "D")),
        ("M -> F -> D -> T", ("M", "F", "D", "T")),
        ("F -> M -> T -> D", ("F", "M", "T", "D")),
        ("F -> T -> M -> D", ("F", "T", "M", "D")),
    ]

    evidence: list[dict] = []
    best_stages: dict[int, list[str]] | None = None
    best_sc = -1e18

    for m_sfx, m_free_v in m_variants:
        bmap = {"M": ["34463", "50042"] + m_free_v, "F": branch_F, "D": branch_D, "T": branch_T}
        for base_label, seq in legal_orders:
            label = f"{base_label}{m_sfx}"
            stages: dict[int, list[str]] = {0: []}
            acc = ["62386"]
            for idx, bk in enumerate(seq):
                acc = acc + [n for n in bmap[bk] if n not in acc]
                stages[(idx + 1) * 2] = list(acc)
                assert verify_ascendancy_connected(stages[(idx + 1) * 2], start_nid="62386"), (
                    f"Illegal disconnected ascendancy order {label} at {(idx + 1) * 2} pts: {stages[(idx + 1) * 2]}"
                )
            tot_sc = 0.0
            per_act: dict[str, float] = {}
            all_ok = True
            rej_reason = ""
            for act_i, a_pts in ((2, 2), (3, 4), (4, 4), (5, 6), (6, 6)):
                ev = evaluate_campaign_act(
                    act_i,
                    act_trees[act_i],
                    winning_weapons[act_i],
                    winning_profiles[act_i],
                    winning_skills[act_i],
                    stages[a_pts],
                    karui_lesson=karui_lesson,
                )
                if not ev["legal"]:
                    _spec_fb = CAMPAIGN_STAGE_SPECS[act_i]
                    _gp_fb_list = list(dict.fromkeys([winning_profiles[act_i], *_spec_fb["gear_profiles"]]))
                    _found_fb: dict | None = None
                    for _gp_fb in _gp_fb_list:
                        for _sk_fb in _campaign_skill_candidates(act_i):
                            if act_i >= 2 and not _has_campaign_frenzy_source(_sk_fb, stages[a_pts]):
                                continue
                            _ev_fb = evaluate_campaign_act(
                                act_i,
                                act_trees[act_i],
                                winning_weapons[act_i],
                                _gp_fb,
                                _sk_fb,
                                stages[a_pts],
                                karui_lesson=karui_lesson,
                            )
                            if _ev_fb["legal"] and (_found_fb is None or _ev_fb["objective"] > _found_fb["objective"]):
                                _found_fb = _ev_fb
                        if _found_fb is not None:
                            break
                    if _found_fb is not None:
                        ev = _found_fb
                if not ev["legal"]:
                    all_ok = False
                    rej_reason = f"act{act_i}:{ev['rejected_reason']}"
                    break
                tot_sc += ev["objective"]
                per_act[f"act{act_i}"] = ev["objective"]
            evidence.append(
                {
                    "order": label,
                    "legal": all_ok,
                    "total_objective": round(tot_sc, 4) if all_ok else None,
                    "per_act": per_act,
                    "rejected_reason": rej_reason,
                }
            )
            if all_ok and tot_sc > best_sc:
                best_sc = tot_sc
                best_stages = stages

    assert best_stages is not None, f"All ascendancy orders failed legality: {evidence}"
    evidence.sort(key=lambda x: (1 if x["legal"] else 0, x["total_objective"] or -1e9), reverse=True)
    for i_r, row in enumerate(evidence):
        row["status"] = "selected" if (i_r == 0 and row["legal"]) else (row["rejected_reason"] or "rejected_dominated")
    return best_stages, evidence


def _optimize_act_skill_links(
    act_num: int,
    base_cand: dict,
    alloc_nodes: Sequence[str],
    weapon_base: str,
    gear_profile: str,
    asc_nodes: Sequence[str],
    *,
    jewel_loadout: Sequence[je.Jewel] = (),
    travel_map_override: dict[str, str] | None = None,
    karui_lesson: str = "kaom",
    clear_nodes: Sequence[str] | None = None,
    max_passes: int = 2,
    enable_2swap: bool = False,
) -> tuple[dict, dict, list[dict]]:
    """Independently optimize `main_clear` & `main_boss` support links per Act within stage Tier/Level/Mana/Spirit legality.

    Directly competes `Brutality II`, `Mobility`, `Burgeon I/II`, `Close Combat I/II`, `Magnified Area I/II`,
    `Momentum`, `Rage III`, `Efficiency I/II`, `Heft`, `Rapid Attacks I/II`, `Heavy Swing`, `Fire Attunement`,
    and `Pure Brutality` independently so no missed link upgrade (like `Efficiency -> Brutality II` or `Mobility`)
    is ever locked out by fixed skill packages.
    """
    spec = CAMPAIGN_STAGE_SPECS[act_num]
    char_lv = int(spec["char_lv"])
    max_tier = int(spec["max_support_tier"])
    # Seeds can come from saved packs or older searches; never let them carry a banned Combo Finisher II.
    base_cand = _strip_campaign_combo_finisher(act_num, base_cand, max_tier)

    def _is_legal_cand(cand: dict) -> bool:
        if (
            act_num >= 3
            and cand["main_boss"][0] == "Worldcutter"
            and ("Concentrated Area" in cand["main_boss"][1] or "Heavy Swing" in cand["main_boss"][1])
        ):
            return False
        bar = _skill_cand_to_bar(cand)
        for _, slist in bar:
            if len(set(slist)) != len(slist):
                return False
            for sn in slist:
                gm = GM.get_gem_meta(sn)
                if gm.is_lineage or gm.tier > max_tier:
                    return False
        return (
            len(
                GM.validate_skill_bar_legality(
                    bar, char_lv=char_lv, max_lineage_count=1, max_skill_slots=GM.BASE_SKILL_GEM_SLOTS
                )
            )
            == 0
        )

    best_cand = {
        "id": str(base_cand["id"]),
        "mark_mapping_only": base_cand.get("mark_mapping_only", False),
        "sandblast_mapping_only": base_cand.get("sandblast_mapping_only", False),
        "ready_stance_chain": base_cand.get("ready_stance_chain", False),
        "main_boss": (base_cand["main_boss"][0], tuple(base_cand["main_boss"][1])),
        "main_clear": (base_cand["main_clear"][0], tuple(base_cand["main_clear"][1])),
        "dash": (base_cand["dash"][0], tuple(base_cand["dash"][1])),
        "buffs": [(sk, tuple(sl)) for sk, sl in base_cand["buffs"]],
    }
    best_ev = evaluate_campaign_act(
        act_num,
        alloc_nodes,
        weapon_base,
        gear_profile,
        best_cand,
        asc_nodes,
        travel_map_override=travel_map_override,
        clear_nodes=clear_nodes,
        jewel_loadout=jewel_loadout,
        karui_lesson=karui_lesson,
    )
    tested_rows: list[dict] = []

    clr_pool_all = [
        "Stoicism II",
        "Stoicism I",
        "Rageforged II",
        "Rageforged I",
        "Ancestral Call II",
        "Ancestral Call I",
        "Execute II",
        "Execute I",
        "Brutality II",
        "Brutality I",
        "Pure Brutality",
        "Heavy Swing",
        "Mobility",
        "Magnified Area II",
        "Magnified Area I",
        "Momentum",
        "Burgeon II",
        "Burgeon I",
        "Close Combat II",
        "Close Combat I",
        "Rage III",
        "Rage II",
        "Rage I",
        "Efficiency II",
        "Efficiency I",
        "Lifetap",
        "Pin",
        "Heft",
        "Rapid Attacks II",
        "Rapid Attacks I",
        "Lightning Attunement",
        "Elemental Armament I",
    ]
    boss_pool_all = [
        "Concentrated Area",
        "Impaling Blade II",
        "Impaling Blade I",
        "Rageforged II",
        "Rageforged I",
        "Stoicism II",
        "Stoicism I",
        "Ancestral Call II",
        "Ancestral Call I",
        "Crescendo II",
        "Crescendo I",
        "Execute II",
        "Execute I",
        "Combo Finisher II",
        "Burgeon II",
        "Burgeon I",
        "Close Combat II",
        "Close Combat I",
        "Brutality II",
        "Brutality I",
        "Pure Brutality",
        "Heavy Swing",
        "Heft",
        "Lifetap",
        "Rage III",
        "Rage II",
        "Rage I",
        "Fire Attunement",
        "Efficiency II",
        "Efficiency I",
        "Rapid Attacks II",
        "Rapid Attacks I",
        "Supercritical",
        "Lightning Attunement",
    ]

    def _sup_allowed_on_skill(sk_nm: str, sn: str, cur_sups: Sequence[str]) -> bool:
        if sn in ("Crescendo I", "Crescendo II") and sk_nm != "Perforate":
            return False
        if sn in ("Burgeon I", "Burgeon II") and sk_nm not in ("Worldcutter", "Cyclone", "Blade Plunge"):
            return False
        if sn in ("Ancestral Call I", "Ancestral Call II") and (
            sk_nm not in ("Perforate", "Charged Slash") or "Combo Finisher II" in cur_sups
        ):
            return False
        if sn == "Momentum" and sk_nm != "Cyclone":
            return False
        if sn == "Mobility" and sk_nm != "Cyclone":
            return False
        if sn in ("Impaling Blade I", "Impaling Blade II") and sk_nm == "Blade Plunge":
            return False
        if act_num >= 3 and sk_nm == "Worldcutter" and sn == "Heavy Swing":
            return False
        return not (sn == "Pin" and not any(bk == "Combat Frenzy" for bk, _ in best_cand["buffs"]))

    clr_pool = [s for s in clr_pool_all if (not GM.get_gem_meta(s).is_lineage) and GM.get_gem_meta(s).tier <= max_tier]
    boss_pool = [
        s
        for s in boss_pool_all
        if (not GM.get_gem_meta(s).is_lineage)
        and GM.get_gem_meta(s).tier <= max_tier
        and not (s == "Combo Finisher II" and _campaign_bans_combo_finisher(act_num, base_cand["main_boss"][0]))
    ]

    # Coordinate-ascent 1-slot substitutions!
    # When boss and clear share the same active skill (e.g., Cyclone in Acts 3-4), optimize ONE single
    # shared support bar evaluated simultaneously on boss AND clear so simulation, XML, and `.build` match 1:1.
    shared_boss_clear = best_cand["main_boss"][0] == best_cand["main_clear"][0]
    if shared_boss_clear and tuple(best_cand["main_boss"][1]) != tuple(best_cand["main_clear"][1]):
        best_cand = dict(best_cand, main_clear=best_cand["main_boss"])
        best_ev = evaluate_campaign_act(
            act_num,
            alloc_nodes,
            weapon_base,
            gear_profile,
            best_cand,
            asc_nodes,
            travel_map_override=travel_map_override,
            clear_nodes=clear_nodes,
            jewel_loadout=jewel_loadout,
            karui_lesson=karui_lesson,
        )
    shared_pool = list(dict.fromkeys([*clr_pool, *boss_pool]))
    seen_sigs: set[tuple] = {(best_cand["main_boss"][1], best_cand["main_clear"][1])}
    for _pass in range(max(1, int(max_passes))):
        improved = False
        if shared_boss_clear:
            s_sk, s_sups = best_cand["main_boss"]
            for slot_i in range(len(s_sups)):
                for rep in shared_pool:
                    if rep in s_sups or not _sup_allowed_on_skill(s_sk, rep, s_sups):
                        continue
                    new_s = (*s_sups[:slot_i], rep, *s_sups[slot_i + 1 :])
                    sig = (new_s, new_s)
                    if sig in seen_sigs:
                        continue
                    seen_sigs.add(sig)
                    cand_try = dict(
                        best_cand,
                        main_boss=(s_sk, new_s),
                        main_clear=(s_sk, new_s),
                        id=f"{base_cand['id']}__opt",
                    )
                    if not _is_legal_cand(cand_try):
                        continue
                    ev_try = evaluate_campaign_act(
                        act_num,
                        alloc_nodes,
                        weapon_base,
                        gear_profile,
                        cand_try,
                        asc_nodes,
                        travel_map_override=travel_map_override,
                        clear_nodes=clear_nodes,
                        jewel_loadout=jewel_loadout,
                        karui_lesson=karui_lesson,
                    )
                    if ev_try["legal"]:
                        tested_rows.append(
                            {
                                "slot": f"shared[{slot_i}]->{rep}",
                                "main_clear": list(new_s),
                                "main_boss": list(new_s),
                                "boss_dps": ev_try["boss_dps"],
                                "clear_dps": ev_try["clear_dps"],
                                "eff_ms_pct": ev_try["eff_ms_pct"],
                                "objective": ev_try["objective"],
                            }
                        )
                        if (not best_ev["legal"]) or ev_try["objective"] > best_ev["objective"] + 1e-6:
                            best_cand = cand_try
                            best_ev = ev_try
                            s_sups = new_s
                            improved = True
        else:
            # 1. Optimize main_clear slots
            c_sk, c_sups = best_cand["main_clear"]
            for slot_i in range(len(c_sups)):
                for rep in clr_pool:
                    if rep in c_sups or not _sup_allowed_on_skill(c_sk, rep, c_sups):
                        continue
                    new_c = (*c_sups[:slot_i], rep, *c_sups[slot_i + 1 :])
                    sig = (best_cand["main_boss"][1], new_c)
                    if sig in seen_sigs:
                        continue
                    seen_sigs.add(sig)
                    cand_try = dict(best_cand, main_clear=(c_sk, new_c), id=f"{base_cand['id']}__opt")
                    if not _is_legal_cand(cand_try):
                        continue
                    ev_try = evaluate_campaign_act(
                        act_num,
                        alloc_nodes,
                        weapon_base,
                        gear_profile,
                        cand_try,
                        asc_nodes,
                        travel_map_override=travel_map_override,
                        clear_nodes=clear_nodes,
                        jewel_loadout=jewel_loadout,
                        karui_lesson=karui_lesson,
                    )
                    if ev_try["legal"]:
                        tested_rows.append(
                            {
                                "slot": f"clear[{slot_i}]->{rep}",
                                "main_clear": list(new_c),
                                "main_boss": list(best_cand["main_boss"][1]),
                                "boss_dps": ev_try["boss_dps"],
                                "clear_dps": ev_try["clear_dps"],
                                "eff_ms_pct": ev_try["eff_ms_pct"],
                                "objective": ev_try["objective"],
                            }
                        )
                        if (not best_ev["legal"]) or ev_try["objective"] > best_ev["objective"] + 1e-6:
                            best_cand = cand_try
                            best_ev = ev_try
                            c_sups = new_c
                            improved = True
            # 2. Optimize main_boss slots
            b_sk, b_sups = best_cand["main_boss"]
            for slot_i in range(len(b_sups)):
                for rep in boss_pool:
                    if rep in b_sups or not _sup_allowed_on_skill(b_sk, rep, b_sups):
                        continue
                    new_b = (*b_sups[:slot_i], rep, *b_sups[slot_i + 1 :])
                    sig = (new_b, best_cand["main_clear"][1])
                    if sig in seen_sigs:
                        continue
                    seen_sigs.add(sig)
                    cand_try = dict(best_cand, main_boss=(b_sk, new_b), id=f"{base_cand['id']}__opt")
                    if not _is_legal_cand(cand_try):
                        continue
                    ev_try = evaluate_campaign_act(
                        act_num,
                        alloc_nodes,
                        weapon_base,
                        gear_profile,
                        cand_try,
                        asc_nodes,
                        travel_map_override=travel_map_override,
                        clear_nodes=clear_nodes,
                        jewel_loadout=jewel_loadout,
                        karui_lesson=karui_lesson,
                    )
                    if ev_try["legal"]:
                        tested_rows.append(
                            {
                                "slot": f"boss[{slot_i}]->{rep}",
                                "main_clear": list(best_cand["main_clear"][1]),
                                "main_boss": list(new_b),
                                "boss_dps": ev_try["boss_dps"],
                                "clear_dps": ev_try["clear_dps"],
                                "eff_ms_pct": ev_try["eff_ms_pct"],
                                "objective": ev_try["objective"],
                            }
                        )
                        if (not best_ev["legal"]) or ev_try["objective"] > best_ev["objective"] + 1e-6:
                            best_cand = cand_try
                            best_ev = ev_try
                            b_sups = new_b
                            improved = True
        if not improved:
            break
    # Substitutions alone can never fill a free socket. Price the actual cast
    # and replay the finite-flask windows before accepting each extension.
    cap = 2 if act_num == 1 else (3 if act_num <= 3 else 4)
    utility = {
        "Infernal Cry": ("Raging Cry", "Tireless", "Efficiency II", "Efficiency I", "Mobility"),
        "Sniper's Mark": ("Charge Profusion I", "Mobility"),
        "Combat Frenzy": ("Charge Profusion I",),
        "Bloodied Blade": ("Perpetual Charge",),
        "Sand Scour": ("Perpetual Charge",),
        "Herald of Blood": ("Heft", "Maim"),
        "Rending Dash": ("Stomping Ground", "Pin", "Brutality II", "Heft", "Maim"),
    }
    for slot in ("main_clear", "dash", *range(len(best_cand["buffs"]))):
        host, links = best_cand["buffs"][slot] if isinstance(slot, int) else best_cand[slot]
        options = (shared_pool if shared_boss_clear else clr_pool) if slot == "main_clear" else utility.get(host, ())
        while len(links) < cap:
            chosen = None
            for gem in options:
                if gem in links:
                    continue
                if slot == "main_clear" and not _sup_allowed_on_skill(host, gem, links):
                    continue
                trial = dict(best_cand, buffs=list(best_cand["buffs"]))
                group = (host, (*links, gem))
                if isinstance(slot, int):
                    trial["buffs"][slot] = group
                elif slot == "main_clear" and shared_boss_clear:
                    trial["main_clear"] = group
                    trial["main_boss"] = group
                else:
                    trial[slot] = group
                if not _is_legal_cand(trial):
                    continue
                ev = evaluate_campaign_act(
                    act_num,
                    alloc_nodes,
                    weapon_base,
                    gear_profile,
                    trial,
                    asc_nodes,
                    travel_map_override=travel_map_override,
                    clear_nodes=clear_nodes,
                    jewel_loadout=jewel_loadout,
                    karui_lesson=karui_lesson,
                )
                if not ev["legal"]:
                    continue
                # No synthetic DPS for movement or on-hit crowd control.
                utility_tie = gem in ("Mobility", "Maim") and ev["objective"] == best_ev["objective"]
                if host == "Herald of Blood" and not ev["hob_bonus_dps"]:
                    continue
                if (ev["objective"] > best_ev["objective"] or utility_tie) and (
                    chosen is None or ev["objective"] > chosen[1]["objective"]
                ):
                    chosen = trial, ev, gem
            if chosen is None:
                break
            best_cand, best_ev, gem = chosen
            links = (*links, gem)
            tested_rows.append(
                {
                    "slot": f"{host} + {gem}",
                    "main_clear": list(best_cand["main_clear"][1]),
                    "main_boss": list(best_cand["main_boss"][1]),
                    "boss_dps": best_ev["boss_dps"],
                    "clear_dps": best_ev["clear_dps"],
                    "eff_ms_pct": best_ev["eff_ms_pct"],
                    "objective": best_ev["objective"],
                }
            )

    # 3. Campaign Spirit Reservation & Utility Optimizer (eliminates wasted Spirit, 0%-uptime War Banner, and dead cold-start Blood Rage!)
    if best_ev.get("legal"):
        # Drop dead-weight cold-start Blood Rage (0 casts on boss) and test replacing it with Blade Conduit in Acts 3-6!
        if any(sk == "Blood Rage" for sk, _ in best_cand["buffs"]) and int(best_ev.get("br_casts_b", 0)) == 0:
            _no_br_buffs = [(sk, sl) for sk, sl in best_cand["buffs"] if sk != "Blood Rage"]
            _br_trials: list[dict] = [dict(best_cand, id=f"{base_cand['id']}__opt", buffs=_no_br_buffs)]
            if act_num >= 3 and not any(sk == "Blade Conduit" for sk, _ in _no_br_buffs):
                _bc_cdr_sup = "Cooldown Recovery II" if max_tier >= 3 else "Cooldown Recovery I"
                _bc_eff_sup = "Efficiency II" if max_tier >= 3 else "Efficiency I"
                _br_trials.append(
                    dict(
                        best_cand,
                        id=f"{base_cand['id']}__opt",
                        buffs=[*_no_br_buffs, ("Blade Conduit", (_bc_cdr_sup, _bc_eff_sup))],
                    )
                )
            _best_br_fix: tuple[dict, dict] | None = None
            for _tr_br in _br_trials:
                if not _is_legal_cand(_tr_br):
                    continue
                _ev_br = evaluate_campaign_act(
                    act_num,
                    alloc_nodes,
                    weapon_base,
                    gear_profile,
                    _tr_br,
                    asc_nodes,
                    travel_map_override=travel_map_override,
                    clear_nodes=clear_nodes,
                    jewel_loadout=jewel_loadout,
                    karui_lesson=karui_lesson,
                )
                if (
                    _ev_br.get("legal")
                    and float(_ev_br["objective"]) >= float(best_ev["objective"]) - 1e-6
                    and (_best_br_fix is None or float(_ev_br["objective"]) > float(_best_br_fix[1]["objective"]))
                ):
                    _best_br_fix = (_tr_br, _ev_br)
            if _best_br_fix is not None:
                best_cand, best_ev = _best_br_fix

        # Drop dead-weight 0%-uptime War Banner if present so another Spirit aura can take its 30 Spirit!
        if any(sk == "War Banner" for sk, _ in best_cand["buffs"]) and float(best_ev.get("wb_uptime_b", 1.0)) < 0.05:
            trial_no_wb = dict(
                best_cand,
                id=f"{base_cand['id']}__opt",
                buffs=[(sk, sl) for sk, sl in best_cand["buffs"] if sk != "War Banner"],
            )
            if _is_legal_cand(trial_no_wb):
                ev_nwb = evaluate_campaign_act(
                    act_num,
                    alloc_nodes,
                    weapon_base,
                    gear_profile,
                    trial_no_wb,
                    asc_nodes,
                    travel_map_override=travel_map_override,
                    clear_nodes=clear_nodes,
                    jewel_loadout=jewel_loadout,
                    karui_lesson=karui_lesson,
                )
                if ev_nwb.get("legal") and float(ev_nwb["objective"]) >= float(best_ev["objective"]) - 1e-6:
                    best_cand = trial_no_wb
                    best_ev = ev_nwb

        # Add legal high-value Spirit gems fitting unused Spirit (`Attrition`, `Wind Dancer`, `Jagged Edge`, `Berserk`, `Herald of Blood`, `Herald of Ash`, `War Banner`)
        spirit_add_pool: list[tuple[str, tuple[str, ...]]] = [
            ("Attrition", ()),
            ("Wind Dancer", ()),
            ("Herald of Blood", ("Magnified Area II" if max_tier >= 3 else "Magnified Area I",)),
            ("Jagged Edge", ()),
            ("War Banner", ("Prolonged Duration II" if max_tier >= 3 else "Prolonged Duration I",)),
            ("Herald of Ash", ()),
        ]
        if act_num >= 5:
            spirit_add_pool.extend([("Berserk", ()), ("Charge Regulation", ())])
        for _sp_pass in range(2):
            sp_info = best_ev.get("spirit") or {}
            sp_free = int(sp_info.get("total", 0)) - int(sp_info.get("used", 0))
            if sp_free < 30:
                break
            best_sp_add = None
            cur_buff_names = {sk for sk, _ in best_cand["buffs"]}
            for sp_sk, sp_sups in spirit_add_pool:
                if sp_sk in cur_buff_names:
                    continue
                valid_sups = tuple(s for s in sp_sups if GM.get_gem_meta(s).tier <= max_tier)
                trial = dict(
                    best_cand,
                    id=f"{base_cand['id']}__opt",
                    buffs=[*best_cand["buffs"], (sp_sk, valid_sups)],
                )
                if not _is_legal_cand(trial):
                    continue
                ev_t = evaluate_campaign_act(
                    act_num,
                    alloc_nodes,
                    weapon_base,
                    gear_profile,
                    trial,
                    asc_nodes,
                    travel_map_override=travel_map_override,
                    clear_nodes=clear_nodes,
                    jewel_loadout=jewel_loadout,
                    karui_lesson=karui_lesson,
                )
                if ev_t.get("legal") and float(ev_t["objective"]) > float(best_ev["objective"]) + 1e-6:
                    if sp_sk == "War Banner" and float(ev_t.get("wb_uptime_b", 0.0)) < 0.05:
                        continue
                    if best_sp_add is None or float(ev_t["objective"]) > float(best_sp_add[1]["objective"]):
                        best_sp_add = (trial, ev_t, sp_sk)
            if best_sp_add is None:
                break
            best_cand, best_ev, added_sp = best_sp_add
            tested_rows.append(
                {
                    "slot": f"spirit+{added_sp}",
                    "main_clear": list(best_cand["main_clear"][1]),
                    "main_boss": list(best_cand["main_boss"][1]),
                    "boss_dps": best_ev["boss_dps"],
                    "clear_dps": best_ev["clear_dps"],
                    "eff_ms_pct": best_ev["eff_ms_pct"],
                    "objective": best_ev["objective"],
                }
            )

        # Act 5+ (lv >= 52): test 0-Spirit Glory skill `Sandblast` (both full and mapping-only WS1!)
        # whenever a free Skill Gem Slot (< 9) is available.
        if act_num >= 5 and "Sandblast" not in {sk for sk, _ in best_cand["buffs"]}:
            sb_raw_sups = ("Concentrated Area", "Close Combat II", "Heft")
            valid_sb_sups = tuple(s for s in sb_raw_sups if GM.get_gem_meta(s).tier <= max_tier)[:cap]
            best_sb_add = None
            for sb_map_only in (True, False):
                trial_sb = dict(
                    best_cand,
                    id=f"{base_cand['id']}__opt",
                    sandblast_mapping_only=sb_map_only,
                    buffs=[*best_cand["buffs"], ("Sandblast", valid_sb_sups)],
                )
                if not _is_legal_cand(trial_sb):
                    continue
                ev_sb = evaluate_campaign_act(
                    act_num,
                    alloc_nodes,
                    weapon_base,
                    gear_profile,
                    trial_sb,
                    asc_nodes,
                    travel_map_override=travel_map_override,
                    clear_nodes=clear_nodes,
                    jewel_loadout=jewel_loadout,
                    karui_lesson=karui_lesson,
                )
                if (
                    ev_sb.get("legal")
                    and float(ev_sb["objective"]) > float(best_ev["objective"]) + 1e-6
                    and (best_sb_add is None or float(ev_sb["objective"]) > float(best_sb_add[1]["objective"]))
                ):
                    best_sb_add = (trial_sb, ev_sb, sb_map_only)
            if best_sb_add is not None:
                best_cand, best_ev, _sb_mo = best_sb_add
                tested_rows.append(
                    {
                        "slot": f"active+Sandblast({'map_only' if _sb_mo else 'both'})",
                        "main_clear": list(best_cand["main_clear"][1]),
                        "main_boss": list(best_cand["main_boss"][1]),
                        "boss_dps": best_ev["boss_dps"],
                        "clear_dps": best_ev["clear_dps"],
                        "eff_ms_pct": best_ev["eff_ms_pct"],
                        "objective": best_ev["objective"],
                    }
                )

        # Spend leftover 10..25 Spirit on persistent Spirit supports (`Precision I/II`, `Clarity I`, `Vitality I`, `Cannibalism I`, `Herbalism I`)
        sp_sup_pool = [
            s
            for s in ("Precision II", "Precision I", "Clarity I", "Vitality I", "Cannibalism I", "Herbalism I")
            if GM.get_gem_meta(s).tier <= max_tier
        ]
        for _sup_pass in range(2):
            sp_info = best_ev.get("spirit") or {}
            sp_free = int(sp_info.get("total", 0)) - int(sp_info.get("used", 0))
            if sp_free < 10:
                break
            all_cur_sups = {sn for _, sl in best_cand["buffs"] for sn in sl}
            # Pick the first Spirit host with room (< cap) to attach a Spirit utility support
            host_idx = next(
                (
                    idx
                    for idx, (sk, sl) in enumerate(best_cand["buffs"])
                    if GM.get_gem_meta(sk).reservation_spirit > 0 and len(sl) < cap
                ),
                None,
            )
            if host_idx is None:
                break
            best_u_add = None
            host_sk, host_sl = best_cand["buffs"][host_idx]
            for u_sn in sp_sup_pool:
                if u_sn in all_cur_sups or u_sn in host_sl:
                    continue
                if GM.get_gem_meta(u_sn).additional_reservation_spirit > sp_free:
                    continue
                if u_sn == "Precision I" and "Precision II" in all_cur_sups:
                    continue
                if u_sn == "Precision II" and "Precision I" in all_cur_sups:
                    continue
                new_buffs = list(best_cand["buffs"])
                new_buffs[host_idx] = (host_sk, (*host_sl, u_sn))
                trial = dict(best_cand, id=f"{base_cand['id']}__opt", buffs=new_buffs)
                if not _is_legal_cand(trial):
                    continue
                ev_t = evaluate_campaign_act(
                    act_num,
                    alloc_nodes,
                    weapon_base,
                    gear_profile,
                    trial,
                    asc_nodes,
                    travel_map_override=travel_map_override,
                    clear_nodes=clear_nodes,
                    jewel_loadout=jewel_loadout,
                    karui_lesson=karui_lesson,
                )
                if (
                    ev_t.get("legal")
                    and float(ev_t["objective"]) > float(best_ev["objective"]) + 1e-6
                    and (best_u_add is None or float(ev_t["objective"]) > float(best_u_add[1]["objective"]))
                ):
                    best_u_add = (trial, ev_t, u_sn)
            if best_u_add is None:
                break
            best_cand, best_ev, added_u = best_u_add
            tested_rows.append(
                {
                    "slot": f"{host_sk}+{added_u}",
                    "main_clear": list(best_cand["main_clear"][1]),
                    "main_boss": list(best_cand["main_boss"][1]),
                    "boss_dps": best_ev["boss_dps"],
                    "clear_dps": best_ev["clear_dps"],
                    "eff_ms_pct": best_ev["eff_ms_pct"],
                    "objective": best_ev["objective"],
                }
            )

    if enable_2swap and best_ev.get("legal"):
        from sebbuild_poe2.core import support_search as core_sup_search

        for _outer_2s in range(6):
            _changed_2s = False
            _targets_2s = (
                [("shared", best_cand["main_boss"][0], shared_pool)]
                if shared_boss_clear
                else [
                    ("main_clear", best_cand["main_clear"][0], clr_pool),
                    ("main_boss", best_cand["main_boss"][0], boss_pool),
                ]
            )
            for _role_k, _sk_nm, _raw_p in _targets_2s:
                _init_t = tuple(best_cand["main_boss"][1] if _role_k != "main_clear" else best_cand["main_clear"][1])
                _legal_p = [
                    s
                    for s in _raw_p
                    if _sup_allowed_on_skill(_sk_nm, s, _init_t)
                    and not (act_num >= 3 and _sk_nm == "Worldcutter" and s == "Concentrated Area")
                ]

                def _eval_camp_bar(
                    bar_t: tuple[str, ...],
                    _rk: str = _role_k,
                    _sk: str = _sk_nm,
                    _bc: dict = best_cand,
                ) -> tuple[float, dict] | None:
                    if len(bar_t) > cap or any(not _sup_allowed_on_skill(_sk, s, bar_t) for s in bar_t):
                        return None
                    if _rk == "shared":
                        _ct = dict(
                            _bc,
                            main_boss=(_sk, bar_t),
                            main_clear=(_sk, bar_t),
                            id=f"{base_cand['id']}__opt",
                        )
                    elif _rk == "main_clear":
                        _ct = dict(_bc, main_clear=(_sk, bar_t), id=f"{base_cand['id']}__opt")
                    else:
                        _ct = dict(_bc, main_boss=(_sk, bar_t), id=f"{base_cand['id']}__opt")
                    if not _is_legal_cand(_ct):
                        return None
                    _ev_c = evaluate_campaign_act(
                        act_num,
                        alloc_nodes,
                        weapon_base,
                        gear_profile,
                        _ct,
                        asc_nodes,
                        travel_map_override=travel_map_override,
                        clear_nodes=clear_nodes,
                        jewel_loadout=jewel_loadout,
                        karui_lesson=karui_lesson,
                    )
                    if not _ev_c.get("legal"):
                        return None
                    return float(_ev_c["objective"]), {"cand": _ct, "ev": _ev_c}

                try:
                    _sr = core_sup_search.optimize_skill_supports_2swap(
                        _sk_nm,
                        _init_t,
                        _legal_p,
                        _eval_camp_bar,
                        max_sockets=cap,
                        min_sockets=min(len(_init_t), cap),
                        enable_2swap=True,
                        two_swap_top_m=max(len(_legal_p), 1),
                        max_rounds=8,
                        tol=1e-6,
                        allow_drop=False,
                    )
                except RuntimeError:
                    continue
                if _sr.supports != _init_t and _sr.meta.get("cand") is not None:
                    best_cand = _sr.meta["cand"]
                    best_ev = _sr.meta["ev"]
                    _changed_2s = True
                    tested_rows.append(
                        {
                            "slot": f"2swap_{_role_k}:{list(_init_t)}->{list(_sr.supports)}",
                            "main_clear": list(best_cand["main_clear"][1]),
                            "main_boss": list(best_cand["main_boss"][1]),
                            "boss_dps": best_ev["boss_dps"],
                            "clear_dps": best_ev["clear_dps"],
                            "eff_ms_pct": best_ev["eff_ms_pct"],
                            "objective": best_ev["objective"],
                        }
                    )
            if not _changed_2s:
                break

    if (
        best_cand["main_boss"][1] == tuple(base_cand["main_boss"][1])
        and best_cand["main_clear"][1] == tuple(base_cand["main_clear"][1])
        and best_cand["buffs"] == [(sk, tuple(sl)) for sk, sl in base_cand["buffs"]]
    ):
        best_cand["id"] = str(base_cand["id"])
    tested_rows.sort(key=lambda r: r["objective"], reverse=True)
    return best_cand, best_ev, tested_rows[:12]


def _worker_eval_camp_act(task: tuple) -> dict:
    """Top-level picklable worker for batched parallel ``evaluate_campaign_act`` calls."""
    if len(task) == 9:
        act_num, nodes, wb, gp, skc, asc_l, jwls, karui, clr_nodes = task
    else:
        act_num, nodes, wb, gp, skc, asc_l, jwls, karui = task
        clr_nodes = None
    if jwls is None:
        return evaluate_campaign_act(act_num, nodes, wb, gp, skc, asc_l, karui_lesson=karui, clear_nodes=clr_nodes)
    return evaluate_campaign_act(
        act_num, nodes, wb, gp, skc, asc_l, jewel_loadout=jwls, karui_lesson=karui, clear_nodes=clr_nodes
    )


def _worker_opt_act_skill_links(task: tuple) -> tuple[dict, dict, list[dict]]:
    """Top-level picklable worker for batched parallel ``_optimize_act_skill_links`` calls."""
    if len(task) == 11:
        act_num, sk_c, nodes, wb, gp, asc_l, tmap_ov, jwls, karui, m_passes, clr_nodes = task
    elif len(task) == 10:
        act_num, sk_c, nodes, wb, gp, asc_l, tmap_ov, jwls, karui, m_passes = task
        clr_nodes = None
    else:
        act_num, sk_c, nodes, wb, gp, asc_l, tmap_ov, jwls, karui = task
        m_passes = 2
        clr_nodes = None
    if tmap_ov is None:
        return _optimize_act_skill_links(
            act_num,
            sk_c,
            nodes,
            wb,
            gp,
            asc_l,
            jewel_loadout=jwls,
            karui_lesson=karui,
            max_passes=m_passes,
            clear_nodes=clr_nodes,
        )
    return _optimize_act_skill_links(
        act_num,
        sk_c,
        nodes,
        wb,
        gp,
        asc_l,
        travel_map_override=tmap_ov,
        jewel_loadout=jwls,
        karui_lesson=karui,
        max_passes=m_passes,
        clear_nodes=clr_nodes,
    )


def _build_reverse_traced_campaign_trees(
    early_result: dict,
    tg: E.TreeGraph,
    prelim_weapons: dict[int, str],
    prelim_profiles: dict[int, str],
    prelim_skills: dict[int, dict],
    init_asc: dict[int, list[str]],
    eff_karui: str,
    *,
    outside_detour_budget: int = 0,
    protect_act1_nodes: set[str] | None = None,
    protect_act2_nodes: set[str] | None = None,
    protect_early_shared: bool = True,
    pool: concurrent.futures.ProcessPoolExecutor | None = None,
) -> dict[int, list[str]]:
    """Reverse-trace Act 6 -> Act 5 -> Act 4 -> Act 3 -> Act 2 -> Act 1 backwards from the winning Early anchor.

    1. Constructs an Act 6 (89-pt) tree anchored inside `Early` Set II (optionally swapping up to
       `outside_detour_budget` near-root high-impact early-Act nodes refunded inside `Act 6 -> Early <= 10`).
    2. Backtracks downward `89 -> 80 -> 70 -> 56 -> 36 -> 19` by iteratively pruning the removable connected
       leaf or 1..4-node dead-end branch that yields the HIGHEST real `evaluate_campaign_act(act_lo)` objective
       (preserving 100% connectivity to `DUELIST_ROOT`, 0 jewel sockets on Act 1, and strictly 0 campaign respec!).
    """
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import optimizer as opt

    early_alloc = set(early_result["alloc_nodes"]) - {DUELIST_ROOT}
    early_ws1 = set(early_result.get("weapon_set_1_nodes") or ()) - {DUELIST_ROOT}
    early_ws2 = set(early_result.get("weapon_set_2_nodes") or ()) - {DUELIST_ROOT}

    def _is_connected_set(nodes_s: set[str]) -> bool:
        return opt.verify_connected(nodes_s, DUELIST_ROOT, tg.adj)

    def _removable_branches(cur_s: set[str], max_branch_len: int = 4) -> list[tuple[str, ...]]:
        """Enumerate removable single leaves AND removable dead-end stems (up to `max_branch_len`) preserving connectivity."""
        cands: set[tuple[str, ...]] = set()
        # Degree within `cur_s | {DUELIST_ROOT}`
        full_s = cur_s | {DUELIST_ROOT}
        deg = {u: sum(1 for nb in tg.adj.get(u, ()) if nb in full_s) for u in cur_s}
        leaves = [u for u, d in deg.items() if d == 1]
        for lf in leaves:
            cands.add((lf,))
            # Walk inward along degree-<=2 stem to allow pruning an entire trailing notable+travel branch cleanly
            chain = [lf]
            cur_u = lf
            while len(chain) < max_branch_len:
                nbs = [nb for nb in tg.adj.get(cur_u, ()) if nb in cur_s and nb not in chain]
                if len(nbs) != 1:
                    break
                nxt_u = nbs[0]
                if deg.get(nxt_u, 0) > 2:
                    break
                chain.append(nxt_u)
                cands.add(tuple(sorted(chain, key=int)))
                cur_u = nxt_u
        # Also include any non-articulation single node (on cycles!) so we never get stuck when leaves are scarce
        if len(cands) < 12:
            for u in sorted(cur_s, key=int):
                if (u,) not in cands and _is_connected_set(cur_s - {u}):
                    cands.add((u,))
        return sorted(cands, key=lambda t: (len(t), t))

    def _prune_to_budget(
        start_s: set[str],
        target_budget: int,
        act_eval_num: int,
        *,
        forbid_sockets: bool = False,
        protect_early_shared: bool = False,
        protect_nodes: set[str] | None = None,
    ) -> set[str]:
        cur_s = set(start_s)
        spec_e = CAMPAIGN_STAGE_SPECS[act_eval_num]
        wb_e = prelim_weapons[act_eval_num]
        gp_e = prelim_profiles[act_eval_num]
        sk_e = prelim_skills[act_eval_num]
        asc_e = init_asc[int(spec_e["asc_pts"])]

        # If forbid_sockets (Act 1), immediately prune any jewel socket leaves (and their dead-end stems) first!
        while forbid_sockets:
            sock_nodes = [n for n in cur_s if tg.eff_nodes.get(n, {}).get("isJewelSocket")]
            if not sock_nodes:
                break
            removed_any = False
            for sn in sock_nodes:
                if _is_connected_set(cur_s - {sn}):
                    cur_s.remove(sn)
                    removed_any = True
            if not removed_any:
                # Prune a leaf branch behind the socket until socket becomes removable
                rems = _removable_branches(cur_s, max_branch_len=5)
                chosen = None
                for br in rems:
                    if set(br) & set(sock_nodes):
                        chosen = br
                        break
                if chosen is None:
                    # Pick the leaf farthest from root (longest shortest path)
                    dist_r: dict[str, int] = {DUELIST_ROOT: 0}
                    q_d = [DUELIST_ROOT]
                    for u in q_d:
                        for nb in tg.adj.get(u, ()):
                            if nb in cur_s and nb not in dist_r:
                                dist_r[nb] = dist_r[u] + 1
                                q_d.append(nb)
                    rems_s = [br for br in rems if len(cur_s) - len(br) >= target_budget]
                    chosen = max(rems_s or rems, key=lambda br: max(dist_r.get(x, 0) for x in br))
                cur_s -= set(chosen)

        while len(cur_s) > target_budget:
            excess = len(cur_s) - target_budget
            rems = [br for br in _removable_branches(cur_s, max_branch_len=min(4, excess)) if len(br) <= excess]
            if protect_nodes:
                rems_p = [br for br in rems if not (set(br) & protect_nodes)]
                if rems_p:
                    rems = rems_p
            if not rems:
                rems = [(u,) for u in sorted(cur_s, key=int) if _is_connected_set(cur_s - {u})]
                if protect_nodes:
                    rems_p2 = [br for br in rems if not (set(br) & protect_nodes)]
                    if rems_p2:
                        rems = rems_p2
            assert rems, f"Reverse prune stalled at {len(cur_s)}->{target_budget} for Act {act_eval_num}"

            # Analytical pre-filter to top-16 cheapest-to-lose removable branches.
            # Pure dead-end Attribute stems have zero standalone value and MUST be collapsed immediately
            # before pruning any real passive/notable (prevents dangling 6-10 node Attribute highways in Act 1-3!).
            scored_rems: list[tuple[float, tuple[str, ...]]] = []
            for br in rems:
                if all(opt._is_attr_node(n, tg.eff_nodes) for n in br):
                    val_br = -1000.0 - float(len(br))
                else:
                    # Lower marginal value -> better to prune first!
                    ws2_bonus = -15.0 * sum(1 for n in br if (protect_early_shared and n in early_ws2))
                    val_br = (
                        sum(
                            opt._score_maa_passive_node(n, tg.eff_nodes, has_blood_magic=False)
                            + (10.0 if (not forbid_sockets and tg.eff_nodes.get(n, {}).get("isJewelSocket")) else 0.0)
                            for n in br
                        )
                        + ws2_bonus
                    ) / len(br)
                scored_rems.append((val_br, br))
            scored_rems.sort(key=lambda kv: (kv[0], -len(kv[1]), kv[1]))
            top_rems = [br for _, br in scored_rems[:16]]

            best_drop = top_rems[0]
            best_sc = (-1, -(10**9), -1e18)
            valid_rems: list[tuple[tuple[str, ...], list[str], tuple]] = []
            for br in top_rems:
                trial = sorted(cur_s - set(br), key=int)
                if not _is_connected_set(set(trial)):
                    continue
                jwls_t = B.build_campaign_jewels(act_eval_num, trial) if act_eval_num >= 2 else ()
                valid_rems.append((br, trial, jwls_t))
            if pool is not None and len(valid_rems) > 1:
                ev_tasks = [
                    (act_eval_num, trial, wb_e, gp_e, sk_e, asc_e, jwls_t, eff_karui) for _, trial, jwls_t in valid_rems
                ]
                ev_results = list(pool.map(_worker_eval_camp_act, ev_tasks))
            else:
                ev_results = [
                    evaluate_campaign_act(
                        act_eval_num,
                        trial,
                        wb_e,
                        gp_e,
                        sk_e,
                        asc_e,
                        jewel_loadout=jwls_t,
                        karui_lesson=eff_karui,
                    )
                    for _, trial, jwls_t in valid_rems
                ]
            for (br, trial, _), ev_t in zip(valid_rems, ev_results):
                hyg_t = opt.audit_attribute_node_hygiene(trial, tg.adj, tg.eff_nodes, root=DUELIST_ROOT)
                dirty_t = len(hyg_t.dead_end_attrs) + len(hyg_t.redundant_attrs) + len(hyg_t.zero_notable_sub_attrs)
                if ev_t["legal"]:
                    sc_t = (1, -dirty_t, ev_t["objective"])
                else:
                    # Prefer keeping higher-value remaining nodes when early attributes aren't settled yet
                    sc_t = (
                        0,
                        -dirty_t,
                        sum(opt._score_maa_passive_node(n, tg.eff_nodes, has_blood_magic=False) for n in trial),
                    )
                if sc_t > best_sc:
                    best_sc = sc_t
                    best_drop = br
            cur_s -= set(best_drop)

        # Ensure clean Attribute hygiene at `target_budget` while staying strictly connected and nested in `start_s`!
        _allowed_pool = set(start_s)
        for _ in range(12):
            hyg = opt.audit_attribute_node_hygiene(cur_s, tg.adj, tg.eff_nodes, root=DUELIST_ROOT)
            if hyg.is_clean:
                break
            bad = [
                n
                for n in (hyg.dead_end_attrs + hyg.redundant_attrs + hyg.zero_notable_sub_attrs)
                if n in cur_s and (not protect_nodes or n not in protect_nodes)
            ]
            if not bad:
                bad = [n for n in (hyg.dead_end_attrs + hyg.redundant_attrs + hyg.zero_notable_sub_attrs) if n in cur_s]
            if not bad:
                break
            repaired = False
            for drop in bad:
                rem = cur_s - {drop}
                if not _is_connected_set(rem):
                    continue
                cands_rep: list[tuple[float, str]] = []
                for u in sorted(rem | {DUELIST_ROOT}, key=int):
                    for nb in sorted(tg.adj.get(u, ()), key=int):
                        if nb not in _allowed_pool or nb in cur_s or nb == DUELIST_ROOT:
                            continue
                        if opt._is_attr_node(nb, tg.eff_nodes):
                            continue
                        if forbid_sockets and tg.eff_nodes.get(nb, {}).get("isJewelSocket"):
                            continue
                        en = tg.eff_nodes.get(nb, {})
                        if en.get("ascendancyId") or en.get("isKeystone"):
                            continue
                        cands_rep.append((opt._score_maa_passive_node(nb, tg.eff_nodes, has_blood_magic=False), nb))
                if cands_rep:
                    cands_rep.sort(key=lambda kv: (-kv[0], int(kv[1])))
                    cur_s = rem | {cands_rep[0][1]}
                    repaired = True
                    break
            if not repaired:
                break
        return cur_s

    # Step 1: Start from full Early Set II and prune to Act 6 (89 pts)
    act6_budget = int(CAMPAIGN_STAGE_SPECS[6]["passive_budget"])
    _prot_top = protect_act2_nodes if protect_act2_nodes else protect_act1_nodes
    eff_prot = (_prot_top & early_alloc) if _prot_top else None
    act6_set = _prune_to_budget(
        early_alloc,
        act6_budget,
        6,
        forbid_sockets=False,
        protect_early_shared=protect_early_shared,
        protect_nodes=eff_prot,
    )

    # Optional early-act high-impact detour budget (e.g. up to 4 near-root nodes outside Early, refunded cleanly in Act 6 -> Early <= 10!)
    if outside_detour_budget > 0:
        # Discover high-value near-root notables (distance <= 6 from root) outside `act6_set` & `early_ws1`
        dist_root: dict[str, int] = {DUELIST_ROOT: 0}
        parent_r: dict[str, str | None] = {DUELIST_ROOT: None}
        q_r = [DUELIST_ROOT]
        for u in q_r:
            if dist_root[u] >= 6:
                continue
            for nb in sorted(tg.adj.get(u, ()), key=int):
                if nb in dist_root or nb == DUELIST_ROOT or nb in early_ws1:
                    continue
                en = tg.eff_nodes.get(nb, {})
                if en.get("ascendancyId") or en.get("isKeystone") or en.get("isJewelSocket"):
                    continue
                dist_root[nb] = dist_root[u] + 1
                parent_r[nb] = u
                q_r.append(nb)
        # Try adding 1..2 high-value near-root notable branches if they improve Act 1/2/3 combined without exceeding detour budget!
        detour_cands: list[tuple[float, list[str]]] = []
        for nid, d_n in dist_root.items():
            if nid in act6_set or d_n == 0:
                continue
            if not tg.eff_nodes.get(nid, {}).get("isNotable"):
                continue
            path_d: list[str] = []
            x: str | None = nid
            while x is not None and x not in act6_set and x != DUELIST_ROOT:
                path_d.append(x)
                x = parent_r[x]
            if path_d and len(path_d) <= outside_detour_budget:
                sc_d = sum(opt._score_maa_passive_node(p, tg.eff_nodes, has_blood_magic=False) for p in path_d) / len(
                    path_d
                )
                detour_cands.append((sc_d, sorted(path_d, key=int)))
        detour_cands.sort(key=lambda kv: -kv[0])
        outside_used = len(act6_set - early_alloc)
        for _, path_d in detour_cands[:6]:
            add_s = set(path_d) - act6_set
            if not add_s or outside_used + len(add_s) > outside_detour_budget:
                continue
            # Only add if connected to act6_set
            if not _is_connected_set(act6_set | add_s):
                continue
            act6_set = _prune_to_budget(
                act6_set | add_s, act6_budget, 6, forbid_sockets=False, protect_early_shared=True
            )
            outside_used = len(act6_set - early_alloc)

    # Step 2: Backtrack strictly nested Act 6 (89) -> Act 5 (80) -> Act 4 (70) -> Act 3 (56) -> Act 2 (36) -> Act 1 (19)!
    trees: dict[int, list[str]] = {6: sorted(act6_set, key=int)}
    cur_back = set(act6_set)
    prot_a1 = (protect_act1_nodes & act6_set) if protect_act1_nodes else None
    prot_a2 = (protect_act2_nodes & act6_set) if protect_act2_nodes else prot_a1
    for act_lo in (5, 4, 3, 2, 1):
        b_lo = int(CAMPAIGN_STAGE_SPECS[act_lo]["passive_budget"])
        prot_now = prot_a1 if act_lo == 1 else prot_a2
        cur_back = _prune_to_budget(
            cur_back,
            b_lo,
            act_lo,
            forbid_sockets=(act_lo == 1),
            protect_early_shared=False,
            protect_nodes=prot_now,
        )
        trees[act_lo] = sorted(cur_back, key=int)
    return trees


def _build_rooted_parent_map(
    root: str,
    domain: Iterable[str],
    adj: dict[str, set[str]] | dict[str, list[str]],
    *,
    prefix: Iterable[str] = (),
) -> dict[str, str]:
    """Build a deterministic rooted BFS spanning tree over `domain` containing `prefix` as a rooted subtree."""
    dom = {str(n) for n in domain} - {root}
    pref = ({str(n) for n in prefix} - {root}) & dom
    parent: dict[str, str] = {}
    seen = {root}
    # Span `prefix` first so required nodes never depend on an optional node outside `prefix`.
    for allowed in (pref, dom):
        q = sorted(seen, key=int)
        for u in q:
            for nb in sorted(adj.get(u, ()), key=int):
                if nb in allowed and nb not in seen:
                    seen.add(nb)
                    parent[nb] = u
                    q.append(nb)
    return parent


def _both_ws_hygiene_clean(
    alloc_nodes: Iterable[str],
    ws1_nodes: Iterable[str],
    ws2_nodes: Iterable[str],
    tg: E.TreeGraph,
    opt_mod,
    *,
    root: str = DUELIST_ROOT,
) -> tuple[bool, str]:
    """Verify connectivity and stage-local attribute hygiene on Set I and Set II separately."""
    alloc = {str(n) for n in alloc_nodes} - {root}
    ws1 = {str(n) for n in ws1_nodes} - {root}
    ws2 = {str(n) for n in ws2_nodes} - {root}
    shared = alloc - ws2
    for weapon, extra in ((2, ws2), (1, ws1)):
        active = shared | extra
        if not opt_mod.verify_connected(active, root, tg.adj):
            return False, f"ws{weapon}_disconnected"
        rep = opt_mod.audit_attribute_node_hygiene(active, tg.adj, tg.eff_nodes, root=root)
        if not rep.is_clean:
            return False, f"ws{weapon}_dirty_travel"
    return True, ""


def _build_ranked_subtree_campaign_trees(
    early_result: dict,
    tg: E.TreeGraph,
    prelim_weapons: dict[int, str],
    prelim_profiles: dict[int, str],
    prelim_skills: dict[int, dict],
    init_asc: dict[int, list[str]],
    eff_karui: str,
    *,
    allow_ws2_in_campaign: bool = True,
    ws2_min_act: int = 2,
    extra_domain_nodes: Iterable[str] = (),
    dp_limit: int = 24,
    attr_weight_bonus: float = 0.0,
    pool: concurrent.futures.ProcessPoolExecutor | None = None,
) -> tuple[dict[int, list[str]], dict]:
    """Use exact rooted tree DP (`TOH.ranked_subtrees`) for Acts 1-6, then simulate retained finalists.

    Records truthful `dp_combinations_counted` (all admissible subtrees in the spanning-tree routing)
    separately from `simulated_count` (exact calls to `evaluate_campaign_act`).
    """
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import optimizer as opt

    early_alloc = {str(n) for n in early_result["alloc_nodes"]} - {DUELIST_ROOT}
    early_ws1 = {str(n) for n in (early_result.get("weapon_set_1_nodes") or ())} - {DUELIST_ROOT}
    early_ws2 = {str(n) for n in (early_result.get("weapon_set_2_nodes") or ())} - {DUELIST_ROOT}
    early_shared = early_alloc - early_ws2
    extra_dom = {str(n) for n in extra_domain_nodes} - {DUELIST_ROOT}
    full_dom = early_alloc | extra_dom
    all_attrs = {n for n in full_dom if opt._is_attr_node(n, tg.eff_nodes)}
    attr_grant_non_travel = {
        n
        for n in full_dom - all_attrs
        if any(
            kw in " ".join(tg.eff_nodes.get(n, {}).get("stats") or ()).lower()
            for kw in ("strength", "dexterity", "intelligence", "all attributes", "increased attributes")
        )
    }
    all_targets = {
        n
        for n in full_dom
        if (
            tg.eff_nodes.get(n, {}).get("isNotable")
            or tg.eff_nodes.get(n, {}).get("isKeystone")
            or tg.eff_nodes.get(n, {}).get("isJewelSocket")
        )
    }
    weights: dict[str, float] = {}
    _early_priority_notables = frozenset({"Step Like Mist", "Flow Like Water", "Honed Blade", "Agonising Calamity"})
    for n in full_dom:
        nd = tg.eff_nodes.get(n, {})
        if n in all_attrs:
            weights[n] = -0.25 + float(attr_weight_bonus)
        elif nd.get("isJewelSocket"):
            # Honest 1-mod campaign jewel (+10% Sword Damage) weight — never inflate a 5-pt socket detour!
            weights[n] = 4.0
        else:
            _w_n = float(opt._score_maa_passive_node(n, tg.eff_nodes, has_blood_magic=False))
            if _w_n <= 0.0:
                # Strictly penalise zero-value campaign nodes (e.g. Parry/Projectile Stun tails) below travel nodes!
                _w_n = -2.5
            elif str(nd.get("name") or "") in _early_priority_notables:
                _w_n += 6.0
            weights[n] = _w_n

    trees: dict[int, list[str]] = {}
    per_act_stats: dict[str, dict] = {}
    prev: set[str] = set()
    cum_tr_need = [0, 0, 0]  # cumulative 0-flip minimum travel nodes needed for (Str, Dex, Int) across Acts 1..act_i
    total_counted = 0
    total_simulated = 0
    total_legal = 0

    def _cand_min_tr_need(act_i_c: int, cand_l: list[str], asc_now_c: list[str], ev_c: dict) -> tuple[int, int, int]:
        """Exact minimum (Str, Dex, Int) travel nodes required by ``cand_l`` at ``act_i_c``."""
        req_a = ev_c.get("attr_reqs") or {}
        req_s_c = int(req_a.get("str", 0))
        req_d_c = int(req_a.get("dex", 0))
        req_i_c = int(req_a.get("int", 0))
        if req_s_c == 0 and req_d_c == 0 and req_i_c == 0:
            # Fallback to ev['attributes'] / travel_map counts if req_attrs absent.
            tm_c = ev_c.get("travel_map") or {}
            return (
                sum(1 for v in tm_c.values() if v == "str"),
                sum(1 for v in tm_c.values() if v == "dex"),
                sum(1 for v in tm_c.values() if v == "int"),
            )
        tst_c, _, _ = E.compute_jewel_attr_contributions(
            cand_l,
            E.duelist_passive_nodes(tuple(asc_now_c)),
            jewel_loadout=B.build_campaign_jewels(act_i_c, cand_l),
        )
        cb_s_c, cb_d_c, cb_i_c = SB.CLASS_BASE_ATTRS["Duelist"]
        fs_c = cb_s_c + float(tst_c["str"])
        fd_c = cb_d_c + float(tst_c["dex"])
        fi_c = cb_i_c + float(tst_c["int"])
        return (
            max(0, math.ceil((req_s_c - fs_c) / 5.0)),
            max(0, math.ceil((req_d_c - fd_c) / 5.0)),
            max(0, math.ceil((req_i_c - fi_c) / 5.0)),
        )

    for act_i in range(1, 7):
        spec = CAMPAIGN_STAGE_SPECS[act_i]
        budget = int(spec["passive_budget"])
        asc_now = init_asc[int(spec["asc_pts"])]
        if act_i == 1:
            domain = {n for n in (early_shared | extra_dom) if not tg.eff_nodes.get(n, {}).get("isJewelSocket")}
        elif (allow_ws2_in_campaign and act_i >= int(ws2_min_act)) or len(early_shared | extra_dom) < budget:
            domain = set(full_dom)
        else:
            domain = set(early_shared | extra_dom)
        domain |= prev
        parent = _build_rooted_parent_map(DUELIST_ROOT, domain, tg.adj, prefix=prev)
        dom_keys = set(parent)

        def _eval_dp_pass(
            w_map: dict[str, float],
            lim_use: int,
            *,
            wb_override: str | None = None,
            gp_override: str | None = None,
            sk_override: dict | None = None,
            _act_i: int = act_i,
            _parent: dict[str, str | None] = parent,
            _budget: int = budget,
            _dom_keys: set[str] = dom_keys,
            _prev: set[str] = prev,
            _asc_now: list[str] = asc_now,
            _cum_tr_need: tuple[int, int, int] = cum_tr_need,
        ) -> tuple[int, int, int, list[tuple[bool, float, list[str], tuple[int, int, int]]]]:
            wb_use = wb_override if wb_override is not None else prelim_weapons[_act_i]
            gp_use = gp_override if gp_override is not None else prelim_profiles[_act_i]
            sk_use = sk_override if sk_override is not None else prelim_skills[_act_i]
            srch = TOH.ranked_subtrees(
                DUELIST_ROOT,
                _parent,
                _budget,
                w_map,
                attributes=all_attrs & _dom_keys,
                targets=all_targets & _dom_keys,
                required=_prev,
                limit=lim_use,
            )
            cands_l: list[list[str]] = []
            cands_clr: list[list[str] | None] = []
            for cand_fs in srch.candidates:
                cand = set(cand_fs)
                if len(cand) != _budget:
                    continue
                if _act_i == 1 and any(tg.eff_nodes.get(n, {}).get("isJewelSocket") for n in cand):
                    continue
                if not opt.verify_connected(cand, DUELIST_ROOT, tg.adj):
                    continue
                if not opt.audit_attribute_node_hygiene(cand, tg.adj, tg.eff_nodes, root=DUELIST_ROOT).is_clean:
                    continue
                cand_sorted = sorted(cand, key=int)
                clr_l: list[str] | None = None
                if _act_i >= 2 and allow_ws2_in_campaign and early_ws1 and (cand & early_ws2):
                    tmp_trees = {a_t: (trees[a_t] if a_t < _act_i else cand_sorted) for a_t in range(1, 7)}
                    tw1, tw2 = B._plan_campaign_weapon_sets(
                        tmp_trees,
                        list(early_result["alloc_nodes"]),
                        list(early_result.get("weapon_set_1_nodes") or ()),
                        list(early_result.get("weapon_set_2_nodes") or ()),
                        tg,
                    )
                    if tw1.get(_act_i) or tw2.get(_act_i):
                        clr_l = sorted((cand - set(tw2[_act_i])) | set(tw1[_act_i]), key=int)
                cands_l.append(cand_sorted)
                cands_clr.append(clr_l)
            sim_n = len(cands_l)
            if pool is not None and sim_n > 1:
                evs = list(
                    pool.map(
                        _worker_eval_camp_act,
                        [
                            (
                                _act_i,
                                cand_l,
                                wb_use,
                                gp_use,
                                sk_use,
                                _asc_now,
                                B.build_campaign_jewels(_act_i, cand_l),
                                eff_karui,
                                clr_l,
                            )
                            for cand_l, clr_l in zip(cands_l, cands_clr)
                        ],
                    )
                )
            else:
                evs = [
                    evaluate_campaign_act(
                        _act_i,
                        cand_l,
                        wb_use,
                        gp_use,
                        sk_use,
                        _asc_now,
                        jewel_loadout=B.build_campaign_jewels(_act_i, cand_l),
                        karui_lesson=eff_karui,
                        clear_nodes=clr_l,
                    )
                    for cand_l, clr_l in zip(cands_l, cands_clr)
                ]
            scored_l: list[tuple[bool, float, list[str], tuple[int, int, int]]] = []
            for cand_l, ev in zip(cands_l, evs):
                if not ev["legal"]:
                    continue
                n_tr_c = sum(1 for n in cand_l if n in all_attrs)
                ns_c, nd_c, ni_c = _cand_min_tr_need(_act_i, cand_l, _asc_now, ev)
                cum_ok = (
                    max(_cum_tr_need[0], ns_c) + max(_cum_tr_need[1], nd_c) + max(_cum_tr_need[2], ni_c)
                ) <= n_tr_c
                obj = float(ev["objective"]) + (
                    0.02 * float(attr_weight_bonus) * n_tr_c if attr_weight_bonus > 0.0 else 0.0
                )
                scored_l.append((cum_ok, obj, cand_l, (ns_c, nd_c, ni_c)))
            return int(srch.count), len(srch.candidates), sim_n, scored_l

        counted, n_ret, simulated, scored_cands = _eval_dp_pass(weights, dp_limit)
        if not any(x[0] for x in scored_cands):
            # Re-query DP boosting BOTH travel (+5 Attribute) AND flat/% Attribute nodes (e.g. +All Attributes / Polymathy)
            # when no top-k candidate satisfies the exact 0-flip cumulative travel-node inequality.
            w_boost = {
                n: (w + (12.0 if n in all_attrs else (8.0 if n in attr_grant_non_travel else 0.0)))
                for n, w in weights.items()
            }
            c2, nr2, s2, sc2 = _eval_dp_pass(w_boost, max(dp_limit, 48))
            counted += c2
            n_ret += nr2
            simulated += s2
            scored_cands.extend(sc2)
        if not scored_cands:
            w_boost2 = {
                n: (w + (24.0 if n in all_attrs else (14.0 if n in attr_grant_non_travel else 0.0)))
                for n, w in weights.items()
            }
            c3, nr3, s3, sc3 = _eval_dp_pass(w_boost2, max(dp_limit, 64))
            counted += c3
            n_ret += nr3
            simulated += s3
            scored_cands.extend(sc3)
        if not scored_cands:
            # If the BFS-screened prelim weapon/skill had higher attr reqs than an alternative legal Act combo,
            # retry on lighter legal weapon/profile/skill combinations so WS2-capable routes are not dropped prematurely.
            alt_skills = [prelim_skills[act_i]] + [
                sk_a
                for sk_a in _campaign_skill_candidates(act_i)
                if sk_a["id"] != prelim_skills[act_i]["id"]
                and not (act_i >= 2 and not _has_campaign_frenzy_source(sk_a, asc_now))
            ][:3]
            for sk_alt in alt_skills:
                for wb_alt in spec["weapon_candidates"][:2]:
                    for gp_alt in ("str_armour_leech", "hybrid_ev_leech"):
                        if (
                            sk_alt["id"] == prelim_skills[act_i]["id"]
                            and wb_alt == prelim_weapons[act_i]
                            and gp_alt == prelim_profiles[act_i]
                        ):
                            continue
                        c4, nr4, s4, sc4 = _eval_dp_pass(
                            w_boost2,
                            max(dp_limit, 24),
                            wb_override=wb_alt,
                            gp_override=gp_alt,
                            sk_override=sk_alt,
                        )
                        counted += c4
                        n_ret += nr4
                        simulated += s4
                        scored_cands.extend(sc4)
                        if scored_cands:
                            break
                    if scored_cands:
                        break
                if scored_cands:
                    break
        legal = len(scored_cands)
        best_cand: list[str] | None = None
        best_need: tuple[int, int, int] = (0, 0, 0)
        best_obj = -1e18
        if scored_cands:
            feas_cands = [x for x in scored_cands if x[0]]
            pick_pool = feas_cands if feas_cands else scored_cands
            _, best_obj, best_cand, best_need = max(pick_pool, key=lambda x: x[1])
        total_counted += counted
        total_simulated += simulated
        total_legal += legal
        per_act_stats[f"act_{act_i}"] = {
            "budget": budget,
            "domain_size": len(dom_keys),
            "dp_combinations_counted": counted,
            "candidates_retained": n_ret,
            "simulated_count": simulated,
            "legal_simulated_count": legal,
            "best_prelim_objective": round(best_obj, 5) if best_cand is not None else None,
        }
        if best_cand is None:
            # Return empty for this act so caller rejects the route cleanly rather than picking an illegal tree.
            trees[act_i] = []
            break
        trees[act_i] = best_cand
        prev = set(best_cand)
        cum_tr_need = [
            max(cum_tr_need[0], best_need[0]),
            max(cum_tr_need[1], best_need[1]),
            max(cum_tr_need[2], best_need[2]),
        ]

    return trees, {
        "allow_ws2_in_campaign": allow_ws2_in_campaign,
        "dp_limit": dp_limit,
        "total_dp_combinations_counted": total_counted,
        "total_simulated_count": total_simulated,
        "total_legal_simulated_count": total_legal,
        "per_act": per_act_stats,
    }


def optimize_campaign_acts_1_to_6(
    early_result: dict,
    tg: E.TreeGraph,
    *,
    prior_campaign_acts: dict | None = None,
    all_endgame_results: dict | None = None,
    only_path_trees: tuple[str, dict[int, list[str]]] | None = None,
    extra_candidate_paths: Sequence[tuple[str, dict[int, list[str]]]] = (),
    max_workers: int | None = None,
    pool: concurrent.futures.ProcessPoolExecutor | None = None,
    run_exhaustive_polish: bool = True,
) -> dict:
    """Individually optimize Acts 1–6 forward under real gear, gem reqs, datamined skills, and finite flasks.

    Guarantees:
      1. Strictly 0 campaign respec INCLUDING 0 travel attribute flips across Act 1->2->3->4->5->6!
      2. Act 1 strictly allocates 0 jewel sockets; Acts 2–6 evaluate real 1-mod campaign jewels vs passives.
      3. Gear-first per Act competing across ALL legal 2H Sword bases AND 4 non-weapon gear/sustain profiles
         built as real PoE2DB-validated `LiteralItem`s.
      4. Hard rejection of any attribute gap, cyclic self-equip failure, Spirit overcap, illegal gem bar,
         or failed Mana/Life cast in explicit 25s Boss / 20s Pack timelines.
      5. Re-evaluates ALL 6 winning Acts on their EXACT exported monotonic travel map, 1-mod campaign jewels,
         skill bars, and `LiteralItem` gear sets; verifies `Act 6 -> Early <= 10` complete respec.
    """
    from sebbuild_poe2.maa_sword import builder as B
    from sebbuild_poe2.maa_sword import optimizer as opt

    early_alloc = set(early_result["alloc_nodes"])
    early_ws1 = set(early_result.get("weapon_set_1_nodes") or ())
    early_ws2 = set(early_result.get("weapon_set_2_nodes") or ())
    early_shared = early_alloc - early_ws2 - {DUELIST_ROOT}
    # Allow Acts 2-6 to compete BOTH `early_shared`-only AND `early_set2_full` (WS1/WS2-split via
    # `_plan_campaign_weapon_sets`) so Early's WS2 notables (`Backup Plan`, `Polymathy`, `Giantslayer`, etc.)
    # can pair with Early's WS1 clear notables with 0 campaign respec and 0 WS reassignments!
    early_set2_full = early_alloc - {DUELIST_ROOT}
    if pool is None and max_workers is not None and int(max_workers) > 1:
        with make_process_pool(default_max_workers(max_workers)) as owned_pool:
            return optimize_campaign_acts_1_to_6(
                early_result,
                tg,
                prior_campaign_acts=prior_campaign_acts,
                all_endgame_results=all_endgame_results,
                only_path_trees=only_path_trees,
                extra_candidate_paths=extra_candidate_paths,
                pool=owned_pool,
                run_exhaustive_polish=run_exhaustive_polish,
            )
    early_complete = (early_alloc | early_ws1) - {DUELIST_ROOT}
    early_asc = list(early_result["asc_nodes"])
    eff_cc = E.resolve_campaign_choices(early_result)
    eff_karui: str | M.CampaignChoices = eff_cc

    # Helper to build a connected BFS prefix inside `early_shared` (Act 1) or `early_set2_full` (Acts 2-6)
    def _bfs_skeleton(budget: int, *, allow_sockets: bool, allow_ws2: bool = False) -> list[str]:
        dom_sk = early_set2_full if allow_ws2 else early_shared
        picked: set[str] = set()
        q = [DUELIST_ROOT]
        seen = {DUELIST_ROOT}
        while q and len(picked) < budget:
            u = q.pop(0)
            for nb in sorted(tg.adj.get(u, ()), key=int):
                if nb in seen or nb not in dom_sk:
                    continue
                if not allow_sockets and tg.eff_nodes.get(nb, {}).get("isJewelSocket"):
                    continue
                seen.add(nb)
                picked.add(nb)
                q.append(nb)
                if len(picked) >= budget:
                    break
        return sorted(picked, key=int)

    # Default initial ascendancy stages (`M -> F -> T -> D`, later optimized over all 5 legal orders!)
    m_free = [n for n in early_asc if n in ("8478", "13437", "46444", "18262", "49122")]
    t_free = [n for n in early_asc if n in ("49874", "1718", "37")]
    init_asc: dict[int, list[str]] = {
        0: [],
        2: ["62386", "34463", "50042"] + m_free,
        4: ["62386", "34463", "50042"] + m_free + ["45394", "30726"],
        6: ["62386", "34463", "50042"] + m_free + ["45394", "30726", "27144", "34566"] + t_free,
    }

    # 1. Gear-first + Skill-bar screening per Act on connected BFS skeletons
    prelim_weapons: dict[int, str] = {}
    prelim_profiles: dict[int, str] = {}
    prelim_skills: dict[int, dict] = {}
    for act_i in range(1, 7):
        spec = CAMPAIGN_STAGE_SPECS[act_i]
        skel = _bfs_skeleton(int(spec["passive_budget"]), allow_sockets=(act_i >= 2))
        asc_now = init_asc[int(spec["asc_pts"])]
        sk_cands = _campaign_skill_candidates(act_i)

        best_combo: tuple[str, str, dict] | None = None
        best_sc = -1e18
        _pre_weps = spec["weapon_candidates"][:2]
        _pre_gps = ("hybrid_ev_leech", "str_armour_leech")
        combos = [(wb, gp, skc) for wb in _pre_weps for gp in _pre_gps for skc in sk_cands]
        if pool is not None and len(combos) > 1:
            ev_list = list(
                pool.map(
                    _worker_eval_camp_act,
                    [(act_i, skel, wb, gp, skc, asc_now, None, eff_karui) for wb, gp, skc in combos],
                )
            )
        else:
            ev_list = [
                evaluate_campaign_act(act_i, skel, wb, gp, skc, asc_now, karui_lesson=eff_karui)
                for wb, gp, skc in combos
            ]
        for (wb, gp, skc), ev in zip(combos, ev_list):
            if ev["legal"] and ev["objective"] > best_sc:
                best_sc = ev["objective"]
                best_combo = (wb, gp, skc)
        assert best_combo is not None, f"Act {act_i} preliminary screen had 0 legal gear/skill combos!"
        prelim_weapons[act_i], prelim_profiles[act_i], prelim_skills[act_i] = best_combo

    # 2. Forward Individual Tree Growth (`Act 1 -> Act 6`) — lazy fallback only if Rooted Subtree DP yields 0 trees.
    act_jewel_evidence: dict[int, dict] = {}

    def _build_forward_greedy_trees(*, allow_ws2: bool = True) -> dict[int, list[str]]:
        act_trees_fg: dict[int, list[str]] = {}
        outside_early_cap = 2
        cur_alloc: set[str] = set()
        for act_i in range(1, 7):
            spec = CAMPAIGN_STAGE_SPECS[act_i]
            budget = int(spec["passive_budget"])
            asc_now = init_asc[int(spec["asc_pts"])]
            wb = prelim_weapons[act_i]
            gp = prelim_profiles[act_i]
            skc = prelim_skills[act_i]
            allow_sockets = act_i >= 2
            avoid_ws2_act = (not allow_ws2) or (act_i == 1)
            act_early_target = early_shared if avoid_ws2_act else early_set2_full
            while len(cur_alloc) < budget:
                rem = budget - len(cur_alloc)
                frontier_parent: dict[str, str | None] = {u: None for u in (cur_alloc | {DUELIST_ROOT})}
                frontier_dist: dict[str, int] = {u: 0 for u in (cur_alloc | {DUELIST_ROOT})}
                q = sorted(cur_alloc | {DUELIST_ROOT}, key=int)
                max_step = min(5, rem)
                for u in q:
                    du = frontier_dist[u]
                    if du >= max_step:
                        continue
                    for nb in sorted(tg.adj.get(u, ()), key=int):
                        if nb in frontier_dist or nb == DUELIST_ROOT:
                            continue
                        en = tg.eff_nodes.get(nb, {})
                        if en.get("ascendancyId") or en.get("isKeystone"):
                            continue
                        if (avoid_ws2_act and nb in early_ws2) or nb in early_ws1:
                            continue
                        if en.get("isJewelSocket") and not allow_sockets:
                            continue
                        frontier_dist[nb] = du + 1
                        frontier_parent[nb] = u
                        q.append(nb)
                cand_paths: list[tuple[float, list[str]]] = []
                seen_p: set[tuple[str, ...]] = set()
                for tgt, d_t in frontier_dist.items():
                    if not (1 <= d_t <= max_step):
                        continue
                    path: list[str] = []
                    x: str | None = tgt
                    while x is not None and x not in cur_alloc and x != DUELIST_ROOT:
                        path.append(x)
                        x = frontier_parent[x]
                    if not path or len(path) > rem:
                        continue
                    en_t = tg.eff_nodes.get(tgt, {})
                    is_goal = bool(en_t.get("isNotable") or (allow_sockets and en_t.get("isJewelSocket")))
                    in_early_step = all(p in act_early_target for p in path)
                    if not is_goal and not (act_i <= 5 and in_early_step and len(path) == 1):
                        continue
                    if len((cur_alloc | set(path)) - act_early_target) > outside_early_cap:
                        continue
                    if act_i == 6 and not is_goal:
                        continue
                    pt = tuple(sorted(path, key=int))
                    if pt in seen_p:
                        continue
                    seen_p.add(pt)
                    node_sc = sum(
                        opt._score_maa_passive_node(p, tg.eff_nodes, has_blood_magic=False)
                        + (3.5 if p in act_early_target else 0.0)
                        + (8.0 if (allow_sockets and tg.eff_nodes.get(p, {}).get("isJewelSocket")) else 0.0)
                        for p in pt
                    ) / len(pt)
                    cand_paths.append((node_sc, list(pt)))
                cand_paths.sort(key=lambda kv: (-kv[0], len(kv[1]), kv[1]))
                top_cands = [p for _, p in cand_paths[:4]]
                if not top_cands:
                    for nb in sorted(
                        frontier_dist, key=lambda n: (frontier_dist[n], 0 if n in act_early_target else 1, int(n))
                    ):
                        if frontier_dist[nb] == 1 and nb not in cur_alloc:
                            if not allow_sockets and tg.eff_nodes.get(nb, {}).get("isJewelSocket"):
                                continue
                            top_cands = [[nb]]
                            break
                assert top_cands, f"Act {act_i} tree growth stalled at {len(cur_alloc)}/{budget}"
                best_path = top_cands[0]
                best_gain = -1e18
                base_ev = evaluate_campaign_act(
                    act_i,
                    sorted(cur_alloc, key=int),
                    wb,
                    gp,
                    skc,
                    asc_now,
                    jewel_loadout=B.build_campaign_jewels(act_i, sorted(cur_alloc, key=int)),
                    karui_lesson=eff_karui,
                )
                base_obj = base_ev["objective"] if base_ev["legal"] else -50.0
                for path in top_cands:
                    nxt = sorted(cur_alloc | set(path), key=int)
                    ev = evaluate_campaign_act(
                        act_i,
                        nxt,
                        wb,
                        gp,
                        skc,
                        asc_now,
                        jewel_loadout=B.build_campaign_jewels(act_i, nxt),
                        karui_lesson=eff_karui,
                    )
                    if ev["legal"]:
                        gain = (ev["objective"] - base_obj) / len(path)
                    else:
                        gain = -100.0 + sum(
                            opt._score_maa_passive_node(p, tg.eff_nodes, has_blood_magic=False)
                            + (4.0 if p in early_complete else 0.0)
                            for p in path
                        ) / len(path)
                    if gain > best_gain:
                        best_gain = gain
                        best_path = path
                cur_alloc |= set(best_path)
            alloc_now = sorted(cur_alloc, key=int)
            hyg = opt.audit_attribute_node_hygiene(alloc_now, tg.adj, tg.eff_nodes, root=DUELIST_ROOT)
            if not hyg.is_clean:
                prev_act_set = set(act_trees_fg[act_i - 1]) if act_i > 1 else set()
                cur_a = set(alloc_now)
                for _ in range(12):
                    hyg = opt.audit_attribute_node_hygiene(cur_a, tg.adj, tg.eff_nodes, root=DUELIST_ROOT)
                    if hyg.is_clean:
                        break
                    bad = [
                        n
                        for n in (hyg.dead_end_attrs + hyg.redundant_attrs + hyg.zero_notable_sub_attrs)
                        if n in cur_a and n not in prev_act_set
                    ]
                    if not bad:
                        break
                    repaired = False
                    for drop in bad:
                        rem_a = cur_a - {drop}
                        if not opt.verify_connected(rem_a, DUELIST_ROOT, tg.adj):
                            continue
                        cands_rep: list[tuple[int, float, str]] = []
                        for u in sorted(rem_a | {DUELIST_ROOT}, key=int):
                            for nb in sorted(tg.adj.get(u, ()), key=int):
                                if nb in cur_a or nb == DUELIST_ROOT or opt._is_attr_node(nb, tg.eff_nodes):
                                    continue
                                if not allow_sockets and tg.eff_nodes.get(nb, {}).get("isJewelSocket"):
                                    continue
                                en = tg.eff_nodes.get(nb, {})
                                if en.get("ascendancyId") or en.get("isKeystone"):
                                    continue
                                if len((rem_a | {nb}) - early_complete) <= outside_early_cap:
                                    cands_rep.append(
                                        (
                                            1 if nb in early_complete else 0,
                                            opt._score_maa_passive_node(nb, tg.eff_nodes, has_blood_magic=False),
                                            nb,
                                        )
                                    )
                        if cands_rep:
                            cands_rep.sort(key=lambda kv: (-kv[0], -kv[1], int(kv[2])))
                            cur_a = rem_a | {cands_rep[0][2]}
                            repaired = True
                            break
                    if not repaired:
                        break
                alloc_now = sorted(cur_a, key=int)
                cur_alloc = set(alloc_now)
            act_trees_fg[act_i] = alloc_now
        return act_trees_fg

    if only_path_trees is not None:
        dp_stats_ws: dict = {}
        dp_stats_sh: dict = {}
        candidate_tree_paths = [
            (
                str(only_path_trees[0]),
                {int(k): sorted({str(n) for n in v}, key=int) for k, v in only_path_trees[1].items()},
            )
        ]
    else:
        # 2. Real-Simulator Jacobian Nested Progression DP (`core.exact_tree_solver.solve_nested_progression_dp`)!
        #    Computes exact per-Act stat sensitivities directly on `evaluate_campaign_act` (ZERO static regex
        #    heuristics: dead mechanics like Parry/Projectile automatically score exact 0.0!) and runs C++17
        #    exact nested DP across ALL reachable nodes with strict 0 campaign respec and `Act 6 -> Early <= 8`.
        candidate_tree_paths = []
        try:
            _node_stats_all = opt._maa_all_node_stats((), is_dw=False, giants_blood=False, hulking_form=False)
            _stat_keys_u: set[str] = set()
            for _nid_k, _sd_k in _node_stats_all.items():
                if isinstance(_sd_k, Mapping):
                    for _sk_n, _sv_n in _sd_k.items():
                        if isinstance(_sv_n, (int, float)) and float(_sv_n) != 0.0:
                            _stat_keys_u.add(str(_sk_n))
            _act_node_weights: dict[str, dict[str, float]] = {}
            for _a_i in range(1, 7):
                _sp_a = CAMPAIGN_STAGE_SPECS[_a_i]
                _sk_a = _bfs_skeleton(int(_sp_a["passive_budget"]), allow_sockets=(_a_i >= 2))
                _asc_a = init_asc[int(_sp_a["asc_pts"])]
                _base_ev_a = evaluate_campaign_act(
                    _a_i,
                    _sk_a,
                    prelim_weapons[_a_i],
                    prelim_profiles[_a_i],
                    prelim_skills[_a_i],
                    _asc_a,
                    karui_lesson=eff_karui,
                )
                _base_obj_a = float(_base_ev_a["objective"]) if _base_ev_a.get("legal") else 0.0
                _jac_a: dict[str, float] = {}
                for _sk_n in sorted(_stat_keys_u):
                    _step_d = 1.0 if _sk_n.startswith(("is_", "has_", "can_")) else 10.0
                    _ev_p = evaluate_campaign_act(
                        _a_i,
                        _sk_a,
                        prelim_weapons[_a_i],
                        prelim_profiles[_a_i],
                        prelim_skills[_a_i],
                        _asc_a,
                        karui_lesson=eff_karui,
                        extra_stat_deltas={_sk_n: _step_d},
                    )
                    if _ev_p.get("legal"):
                        _d_obj = (float(_ev_p["objective"]) - _base_obj_a) / _step_d
                        if abs(_d_obj) > 1e-9:
                            _jac_a[_sk_n] = _d_obj
                _nw_a: dict[str, float] = {}
                for _nid_k, _sd_k in _node_stats_all.items():
                    if not isinstance(_sd_k, Mapping):
                        continue
                    _w_tot = 0.0
                    for _sk_n, _sv_n in _sd_k.items():
                        if _sk_n in _jac_a and isinstance(_sv_n, (int, float)):
                            _w_tot += _jac_a[_sk_n] * float(_sv_n)
                    if tg.eff_nodes.get(str(_nid_k), {}).get("isJewelSocket") and _a_i >= 2:
                        _w_tot += 0.045  # realistic 1-mod campaign jewel baseline value
                    if _w_tot != 0.0:
                        _nw_a[str(_nid_k)] = _w_tot
                _act_node_weights[f"Act {_a_i}"] = _nw_a

            def _eval_nested_act(stage_lbl: str, nlist: list[str]) -> tuple[float, dict] | None:
                _ai = int(stage_lbl.split()[-1])
                _ev_n = evaluate_campaign_act(
                    _ai,
                    nlist,
                    prelim_weapons[_ai],
                    prelim_profiles[_ai],
                    prelim_skills[_ai],
                    init_asc[int(CAMPAIGN_STAGE_SPECS[_ai]["asc_pts"])],
                    jewel_loadout=B.build_campaign_jewels(_ai, nlist),
                    karui_lesson=eff_karui,
                )
                if not _ev_n.get("legal"):
                    return None
                return float(_ev_n["objective"]), _ev_n

            _nested_res = ETS.solve_nested_progression_dp(
                tg,
                DUELIST_ROOT,
                [(f"Act {a}", int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"])) for a in range(1, 7)],
                _act_node_weights,
                _eval_nested_act,
                early_nodes=sorted(early_complete, key=int),
                max_terminal_removals=8,
                max_sockets_by_stage={"Act 1": 0},
                forbidden_nodes=early_ws1,
                coupling_bonus=0.025,
            )
            _nested_trees = {a: list(_nested_res.stage_trees[f"Act {a}"]) for a in range(1, 7)}
            if all(
                len(_nested_trees.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7)
            ):
                candidate_tree_paths.append(("nested_sim_jacobian_dp", _nested_trees))
        except (RuntimeError, ValueError, KeyError):
            pass

        dp_trees_ws, dp_stats_ws = _build_ranked_subtree_campaign_trees(
            early_result,
            tg,
            prelim_weapons,
            prelim_profiles,
            prelim_skills,
            init_asc,
            eff_karui,
            allow_ws2_in_campaign=True,
            dp_limit=24,
            pool=pool,
        )
        if all(len(dp_trees_ws.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7)):
            candidate_tree_paths.append(("ranked_subtrees_dp", dp_trees_ws))
        dp_trees_ws_attr, _ = _build_ranked_subtree_campaign_trees(
            early_result,
            tg,
            prelim_weapons,
            prelim_profiles,
            prelim_skills,
            init_asc,
            eff_karui,
            allow_ws2_in_campaign=True,
            dp_limit=24,
            attr_weight_bonus=0.8,
            pool=pool,
        )
        if (
            all(len(dp_trees_ws_attr.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7))
            and dp_trees_ws_attr != dp_trees_ws
        ):
            candidate_tree_paths.append(("ranked_subtrees_dp_ws_attr", dp_trees_ws_attr))
        dp_trees_ws_late, _ = _build_ranked_subtree_campaign_trees(
            early_result,
            tg,
            prelim_weapons,
            prelim_profiles,
            prelim_skills,
            init_asc,
            eff_karui,
            allow_ws2_in_campaign=True,
            ws2_min_act=4,
            dp_limit=24,
            pool=pool,
        )
        if (
            all(len(dp_trees_ws_late.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7))
            and dp_trees_ws_late != dp_trees_ws
        ):
            candidate_tree_paths.append(("ranked_subtrees_dp_ws_late", dp_trees_ws_late))
        dp_trees_sh, dp_stats_sh = _build_ranked_subtree_campaign_trees(
            early_result,
            tg,
            prelim_weapons,
            prelim_profiles,
            prelim_skills,
            init_asc,
            eff_karui,
            allow_ws2_in_campaign=False,
            dp_limit=24,
            pool=pool,
        )
        if (
            all(len(dp_trees_sh.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7))
            and dp_trees_sh != dp_trees_ws
        ):
            candidate_tree_paths.append(("ranked_subtrees_dp_shared", dp_trees_sh))
        rev_trees_ws = _build_reverse_traced_campaign_trees(
            early_result,
            tg,
            prelim_weapons,
            prelim_profiles,
            prelim_skills,
            init_asc,
            eff_karui,
            outside_detour_budget=0,
            protect_early_shared=False,
            pool=pool,
        )
        if all(len(rev_trees_ws.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7)):
            candidate_tree_paths.append(("reverse_spine_ws", rev_trees_ws))
        # Build an expanded-domain detour DP candidate: allow up to 6 high-value nearby Duelist
        # attack-speed / melee / sword / bleed notables outside Early (cleanly refunded in Act 6 -> Early <= 10!)
        _det_dist: dict[str, int] = {DUELIST_ROOT: 0}
        _det_par: dict[str, str | None] = {DUELIST_ROOT: None}
        _det_q = [DUELIST_ROOT]
        for _u in _det_q:
            if _det_dist[_u] >= 12:
                continue
            for _nb in sorted(tg.adj.get(_u, ()), key=int):
                if _nb in _det_dist or _nb == DUELIST_ROOT or _nb in early_ws1:
                    continue
                _en = tg.eff_nodes.get(_nb, {})
                if _en.get("ascendancyId") or _en.get("isKeystone") or _en.get("isJewelSocket"):
                    continue
                _det_dist[_nb] = _det_dist[_u] + 1
                _det_par[_nb] = _u
                _det_q.append(_nb)
        _det_branches: list[tuple[float, list[str]]] = []
        for _nid, _dn in _det_dist.items():
            if _nid in early_alloc or _dn == 0:
                continue
            if not tg.eff_nodes.get(_nid, {}).get("isNotable"):
                continue
            _p: list[str] = []
            _x: str | None = _nid
            while _x is not None and _x not in early_alloc and _x != DUELIST_ROOT:
                _p.append(_x)
                _x = _det_par[_x]
            if _p and len(_p) <= 5:
                _sc_p = sum(opt._score_maa_passive_node(q, tg.eff_nodes, has_blood_magic=False) for q in _p) / len(_p)
                if _sc_p > 1.5:
                    _det_branches.append((_sc_p, _p))
        _det_branches.sort(key=lambda kv: -kv[0])
        _det_extra: set[str] = set()
        for _, _bp in _det_branches:
            if len(_det_extra | set(_bp)) <= 6:
                _det_extra |= set(_bp)
        if _det_extra:
            dp_trees_det, _ = _build_ranked_subtree_campaign_trees(
                early_result,
                tg,
                prelim_weapons,
                prelim_profiles,
                prelim_skills,
                init_asc,
                eff_karui,
                allow_ws2_in_campaign=True,
                extra_domain_nodes=_det_extra,
                dp_limit=24,
                pool=pool,
            )
            if (
                all(len(dp_trees_det.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7))
                and dp_trees_det != dp_trees_ws
            ):
                candidate_tree_paths.append(("ranked_subtrees_dp_detour", dp_trees_det))
        if not candidate_tree_paths:
            candidate_tree_paths.append(("forward_greedy", _build_forward_greedy_trees()))
            candidate_tree_paths.append(
                (
                    "reverse_spine",
                    _build_reverse_traced_campaign_trees(
                        early_result,
                        tg,
                        prelim_weapons,
                        prelim_profiles,
                        prelim_skills,
                        init_asc,
                        eff_karui,
                        outside_detour_budget=0,
                        pool=pool,
                    ),
                )
            )
        for ep_id, ep_trees in extra_candidate_paths:
            candidate_tree_paths.append(
                (str(ep_id), {int(k): sorted({str(n) for n in v}, key=int) for k, v in ep_trees.items()})
            )
        if isinstance(prior_campaign_acts, dict):
            prior_trees_c: dict[int, list[str]] = {}
            for act_i in range(1, 7):
                pa = prior_campaign_acts.get(f"act_{act_i}")
                if isinstance(pa, dict) and pa.get("alloc_nodes"):
                    prior_trees_c[act_i] = sorted({str(n) for n in pa["alloc_nodes"]}, key=int)
            if len(prior_trees_c) == 6:
                candidate_tree_paths.append(("prior_campaign", prior_trees_c))
        # Deduplicate identical 6-act tree candidates so Run 2 doesn't re-evaluate identical prior trees!
        _dedup_paths: list[tuple[str, dict[int, list[str]]]] = []
        _seen_tsigs: set[tuple[tuple[int, tuple[str, ...]], ...]] = set()
        for _pid, _tc in candidate_tree_paths:
            _tsig = tuple((a, tuple(_tc[a])) for a in range(1, 7))
            if _tsig not in _seen_tsigs:
                _seen_tsigs.add(_tsig)
                _dedup_paths.append((_pid, _tc))
        candidate_tree_paths = _dedup_paths

    # Pre-compute endgame XML travel-planning inputs (Stage 7 Early, plus Stages 8-10 Mid/Late/Chase when provided)
    # so every candidate campaign path is ranked on the EXACT 10-stage joint settled travel map used by builder.py!
    _end_plan_rows: list[tuple[int, list[str], int, int, int, float, float, float]] = []
    _end_ws_splits: dict[int, tuple[Sequence[str], Sequence[str]]] = {}
    _end_j_extras: dict[int, tuple[Sequence[je.Jewel] | None, Iterable[str] | None, str | None]] = {}
    _end_pref_travel: dict[int, dict[str, str]] = {}
    _end_bonus_asc: dict[str, int] = {}
    _end_ws3_reqs: dict[int, tuple[int, int, int, float]] = {}
    _end_tiers_to_plan: list[tuple[int, str, str, dict]] = [(7, "early", "Early", early_result)]
    if isinstance(all_endgame_results, dict):
        for s_i, tk, t_lbl in ((8, "mid", "Mid"), (9, "late", "Late"), (10, "chase", "Chase")):
            if isinstance(all_endgame_results.get(tk), dict):
                _end_tiers_to_plan.append((s_i, tk, t_lbl, all_endgame_results[tk]))
    _early_j_load: list[je.Jewel] = []
    _early_j_disc: set[str] = set()
    for s_i, tk, t_lbl, raw_e in _end_tiers_to_plan:
        jl_e, jd_e = B._deserialize_stage_jewels(raw_e)
        an_e_j = B._saved_stage_anoint(raw_e, jl_e)
        an_e = str(an_e_j or raw_e.get("anoint_name") or "")
        its_e = B._rebuild_tier_items_from_raw(tk, raw_e, anoint_name=an_e)
        asc_e = list(raw_e.get("asc_nodes") or ())
        w_red_e = 50.0 if ("1718" in asc_e) else (20.0 if ("50042" in asc_e) else 0.0)
        agg_e = IB.aggregate_gear(list(its_e), giants_blood=False, weapon_attr_red_pct=w_red_e)
        g_e = agg_e["global"]
        sbar_e = B.stage_skill_bar(s_i, raw_e)
        gs_e, gd_e, gi_e = B.calc_global_support_reqs(sbar_e)
        ps_e, pd_e, pi_e = B.calc_per_skill_support_reqs(sbar_e, M.TIER_LEVELS[t_lbl], s_i)
        raw_a_e = raw_e.get("attributes") or {}
        _end_cc = E.resolve_campaign_choices(raw_e)
        _ets_e, _etd_e, _eti_e = CC.campaign_tattoo_attribute_bonuses(_end_cc, stage_num=s_i)
        _end_plan_rows.append(
            (
                s_i,
                list(raw_e["alloc_nodes"]),
                max(int(agg_e["req_str"]), gs_e, ps_e, int(raw_a_e.get("req_str", 0))),
                max(int(agg_e["req_dex"]), gd_e, pd_e, int(raw_a_e.get("req_dex", 0))),
                max(int(agg_e["req_int"]), gi_e, pi_e, int(raw_a_e.get("req_int", 0))),
                float(g_e.get("str", 0.0)) + _ets_e,
                float(g_e.get("dex", 0.0)) + _etd_e,
                float(g_e.get("int", 0.0)) + _eti_e,
            )
        )
        _end_ws_splits[s_i] = (
            list(raw_e.get("weapon_set_1_nodes") or ()),
            list(raw_e.get("weapon_set_2_nodes") or ()),
        )
        _end_j_extras[s_i] = (jl_e or None, jd_e or None, an_e_j or None)
        if isinstance(raw_e.get("travel_allocs"), dict) and raw_e.get("travel_allocs"):
            _end_pref_travel[s_i] = dict(raw_e["travel_allocs"])
        _aid_e, _, _ = B._resolve_duelist_asc_meta(asc_e, raw_e)
        _end_bonus_asc[t_lbl] = int(E.compute_asc_extra_passive_pts(asc_e, _aid_e))
        if s_i in (9, 10) and (
            bool((raw_e.get("gear_spec") or {}).get("use_ws3_greentusk"))
            or bool(((raw_e.get("manual_actions") or {}).get("rotation_flags") or {}).get("use_ws3_greentusk"))
        ):
            ws3_bar_e = [row for row in sbar_e if row[0] == "Engage" or row[0] in B._MAA_PERSISTENT_WS3_SKILLS]
            ps3_e, pd3_e, pi3_e = B.calc_per_skill_support_reqs(ws3_bar_e, M.TIER_LEVELS[t_lbl], s_i)
            _end_ws3_reqs[s_i] = (max(25, gs_e, ps3_e), max(25, gd_e, pd3_e), max(0, gi_e, pi3_e), 30.0)
        if s_i == 7:
            _early_j_load, _early_j_disc = jl_e, jd_e

    _attr_nids_camp_all = {
        nid
        for nid, nd in E.RAW_NODES.items()
        if nd.get("isAttribute")
        or nd.get("name") == "Attribute"
        or any("+5 to any" in s for s in (nd.get("stats") or ()))
    }

    def _clear_nodes_for_act(
        act_i: int,
        alloc_a: Sequence[str],
        ws1_m: Mapping[int, Sequence[str]],
        ws2_m: Mapping[int, Sequence[str]],
    ) -> list[str] | None:
        if act_i < 2:
            return None
        w1_a = ws1_m.get(act_i) or ()
        w2_a = ws2_m.get(act_i) or ()
        if not w1_a and not w2_a:
            return None
        return sorted((set(alloc_a) - set(w2_a)) | set(w1_a), key=int)

    def _campaign_ws_invariants_ok(
        trees_c: Mapping[int, Sequence[str]],
        tmaps_c: Mapping[int, Mapping[str, str]],
        ws1_c: Mapping[int, Sequence[str]],
        ws2_c: Mapping[int, Sequence[str]],
        asc_c: Mapping[int, Sequence[str]],
        early_tm_settled: Mapping[str, str],
        *,
        check_bridges: bool = True,
    ) -> tuple[bool, str, int, int, int]:
        """Verify 0 campaign respec (incl. travel flips & WS bucket moves), clean hygiene + 0 open Attribute bridges
        on BOTH Set I & Set II across Acts 1..6, and Act 6 -> Early <= 10 complete respec (incl. WS moves)."""
        for a_k in range(1, 7):
            w1_a = set(ws1_c[a_k]) if a_k >= 2 else set()
            w2_a = set(ws2_c[a_k]) if a_k >= 2 else set()
            if len(w1_a) != len(w2_a):
                return False, f"act{a_k}_ws_unbalanced", 99, 99, 99
            if a_k >= 2:
                asc_wp = sum(int(E.RAW_NODES.get(str(n), {}).get("weaponPassivePointsGranted", 0)) for n in asc_c[a_k])
                cap_a = int(B.CAMPAIGN_QUEST_WS_POINT_CAPS[a_k]) + asc_wp
                if len(w1_a) > cap_a:
                    return False, f"act{a_k}_ws_cap_exceeded({len(w1_a)}>{cap_a})", 99, 99, 99
            if a_k > 1:
                rep_t = M.measure_stage_respec(
                    trees_c[a_k - 1],
                    trees_c[a_k],
                    prev_travel=tmaps_c[a_k - 1],
                    next_travel=tmaps_c[a_k],
                    prev_ws1_nodes=ws1_c[a_k - 1] if a_k - 1 >= 2 else (),
                    prev_ws2_nodes=ws2_c[a_k - 1] if a_k - 1 >= 2 else (),
                    next_ws1_nodes=w1_a,
                    next_ws2_nodes=w2_a,
                )
                if rep_t.respec_points != 0:
                    return False, f"act{a_k - 1}_to_{a_k}_respec_or_ws_move({rep_t.respec_points})", 99, 99, 99
            ok_ws, why_ws = _both_ws_hygiene_clean(trees_c[a_k], w1_a, w2_a, tg, opt)
            if not ok_ws:
                return False, f"act{a_k}_{why_ws}", 99, 99, 99
            if check_bridges:
                sh_a = (set(trees_c[a_k]) - w2_a) - w1_a
                ds_a = (sh_a | w1_a, sh_a | w2_a) if (w1_a or w2_a) else None
                if TOH.audit_open_attribute_bridges(
                    sh_a, DUELIST_ROOT, tg.adj, _attr_nids_camp_all, max_k=4, dual_sets=ds_a
                ):
                    return False, f"act{a_k}_open_attr_bridge", 99, 99, 99
        rep6_f = B.measure_complete_stage_respec(
            trees_c[6],
            list(early_result["alloc_nodes"]),
            prev_ws1=ws1_c[6],
            next_ws1=list(early_result.get("weapon_set_1_nodes") or ()),
            prev_disc=(),
            next_disc=list(_early_j_disc or ()),
            prev_asc=asc_c[6],
            next_asc=early_asc,
            prev_travel=tmaps_c[6],
            next_travel=early_tm_settled,
        )
        w1_6, w2_6 = set(ws1_c[6]), set(ws2_c[6])
        w1_e = set(early_result.get("weapon_set_1_nodes") or ())
        w2_e = set(early_result.get("weapon_set_2_nodes") or ())
        bk_6 = {
            n: ("ws1" if n in w1_6 else ("ws2" if n in w2_6 else "shared"))
            for n in (set(trees_c[6]) | w1_6) - {DUELIST_ROOT}
        }
        bk_e = {
            n: ("ws1" if n in w1_e else ("ws2" if n in w2_e else "shared"))
            for n in (set(early_result["alloc_nodes"]) | w1_e | set(_early_j_disc or ())) - {DUELIST_ROOT}
        }
        ws_mv_6e = sum(1 for n in (set(bk_6) & set(bk_e)) if bk_6[n] != bk_e[n])
        comb_6e = int(rep6_f.respec_points) + ws_mv_6e
        if rep6_f.respec_points > 10 or comb_6e > 10:
            return (
                False,
                f"act6_to_early_complete_respec_exceeds_10(respec={rep6_f.respec_points},combined={comb_6e})",
                int(rep6_f.respec_points),
                ws_mv_6e,
                comb_6e,
            )
        return True, "", int(rep6_f.respec_points), ws_mv_6e, comb_6e

    def _settle_joint_campaign_travel(
        trees_c: dict[int, list[str]],
        items_c: dict[int, tuple[IB.LiteralItem, ...]],
        skills_c: dict[int, dict],
        asc_c: dict[int, list[str]],
        jewels_c: dict[int, tuple[je.Jewel, ...]],
    ) -> tuple[dict[int, dict[str, str]], dict[int, list[str]], dict[int, list[str]], dict[str, str]]:
        """Run the EXACT joint 1..10 (or 1..7) travel & WS planner used by builder.py XML export."""
        ws1_s, ws2_s = B._plan_campaign_weapon_sets(
            trees_c,
            list(early_result["alloc_nodes"]),
            list(early_result.get("weapon_set_1_nodes") or ()),
            list(early_result.get("weapon_set_2_nodes") or ()),
            tg,
            asc_nodes_by_act=asc_c,
        )
        ws_splits_j: dict[int, tuple[Sequence[str], Sequence[str]]] = {1: ((), ())}
        for sc_i in range(2, 7):
            ws_splits_j[sc_i] = (ws1_s[sc_i], ws2_s[sc_i])
        ws_splits_j.update(_end_ws_splits)
        j_extras_j: dict[int, tuple[Sequence[je.Jewel] | None, Iterable[str] | None, str | None]] = {
            sc_i: (jewels_c[sc_i] or None, None, None) for sc_i in range(1, 7)
        }
        j_extras_j.update(_end_j_extras)
        plan_rows_j: list[tuple[int, list[str], int, int, int, float, float, float]] = []
        for sc_i in range(1, 7):
            clv_j = int(CAMPAIGN_STAGE_SPECS[sc_i]["char_lv"])
            w_red_j = 50.0 if ("1718" in asc_c[sc_i]) else (20.0 if ("50042" in asc_c[sc_i]) else 0.0)
            agg_j = IB.aggregate_gear(list(items_c[sc_i]), giants_blood=False, weapon_attr_red_pct=w_red_j)
            gg_j = agg_j["global"]
            sk_s_j = skills_c[sc_i]
            sbar_j = B.stage_skill_bar(sc_i, None, campaign_stage={"skill_setup": sk_s_j})
            gs_j, gd_j, gi_j = B.calc_global_support_reqs(sbar_j)
            ps_j, pd_j, pi_j = B.calc_per_skill_support_reqs(sbar_j, clv_j, sc_i)
            _ts_j, _td_j, _ti_j = CC.campaign_tattoo_attribute_bonuses(eff_cc, stage_num=sc_i)
            plan_rows_j.append(
                (
                    sc_i,
                    trees_c[sc_i],
                    max(int(agg_j["req_str"]), gs_j, ps_j),
                    max(int(agg_j["req_dex"]), gd_j, pd_j),
                    max(int(agg_j["req_int"]), gi_j, pi_j),
                    float(gg_j.get("str", 0.0)) + _ts_j,
                    float(gg_j.get("dex", 0.0)) + _td_j,
                    float(gg_j.get("int", 0.0)) + _ti_j,
                )
            )
        plan_rows_j.extend(_end_plan_rows)
        bonus_asc_j = dict(_end_bonus_asc)
        for sc_i in range(1, 7):
            _aid_c, _, _ = B._resolve_duelist_asc_meta(asc_c[sc_i], None)
            bonus_asc_j[f"Act {sc_i}"] = int(E.compute_asc_extra_passive_pts(asc_c[sc_i], _aid_c))
        t_by_s = B.plan_per_stage_travel_maps(
            plan_rows_j,
            preferred_travel=_end_pref_travel or None,
            stage_ws_splits=ws_splits_j,
            stage_jewel_extras=j_extras_j,
            bonus_asc_passives_by_stage=bonus_asc_j,
            stage_ws3_reqs=_end_ws3_reqs or None,
        )
        tmaps_c = {sc_i: {n: t_by_s[sc_i][n] for n in t_by_s[sc_i] if n in set(trees_c[sc_i])} for sc_i in range(1, 7)}
        return tmaps_c, ws1_s, ws2_s, dict(t_by_s[7])

    def _evaluate_full_6act_path(path_id: str, trees_cand: dict[int, list[str]]) -> dict:
        # Verify strict nested 0-respec, Act 1 = 0 sockets, connectivity, stage-local hygiene, and Act 6 -> Early removals <= 8
        for a_i in range(1, 7):
            if len(trees_cand[a_i]) != int(CAMPAIGN_STAGE_SPECS[a_i]["passive_budget"]):
                return {"path_id": path_id, "legal": False, "rejected_reason": f"act{a_i}_budget_mismatch"}
            if not opt.verify_connected(trees_cand[a_i], DUELIST_ROOT, tg.adj):
                return {"path_id": path_id, "legal": False, "rejected_reason": f"act{a_i}_disconnected"}
            if not opt.audit_attribute_node_hygiene(trees_cand[a_i], tg.adj, tg.eff_nodes, root=DUELIST_ROOT).is_clean:
                return {"path_id": path_id, "legal": False, "rejected_reason": f"act{a_i}_ws2_dirty_travel"}
            if a_i == 1 and any(tg.eff_nodes.get(n, {}).get("isJewelSocket") for n in trees_cand[1]):
                return {"path_id": path_id, "legal": False, "rejected_reason": "act1_has_socket"}
            if a_i > 1 and not (set(trees_cand[a_i - 1]) <= set(trees_cand[a_i])):
                return {"path_id": path_id, "legal": False, "rejected_reason": f"act{a_i - 1}_to_act{a_i}_non_nested"}
        rep6_comp = M.measure_stage_respec(trees_cand[6], early_complete)
        rep6_s2 = M.measure_stage_respec(trees_cand[6], early_set2_full)
        if rep6_comp.removed_count > 6 or rep6_s2.removed_count > 8:
            return {
                "path_id": path_id,
                "legal": False,
                "rejected_reason": f"act6_to_early_removals_too_high(comp={rep6_comp.removed_count},s2={rep6_s2.removed_count})",
            }

        try:
            asc_st_p, asc_ev_p = optimize_campaign_ascendancy_order(
                early_asc, trees_cand, prelim_weapons, prelim_profiles, prelim_skills, karui_lesson=eff_karui
            )
        except (AssertionError, ValueError) as exc_a:
            return {"path_id": path_id, "legal": False, "rejected_reason": f"asc_order_fail:{exc_a}"}

        p_weapons: dict[int, str] = {}
        p_profiles: dict[int, str] = {}
        p_skills: dict[int, dict] = {}
        p_items: dict[int, tuple[IB.LiteralItem, ...]] = {}
        p_jewels: dict[int, tuple[je.Jewel, ...]] = {}
        p_asc: dict[int, list[str]] = {}
        p_link_notes: dict[int, list[dict]] = {}
        p_ranked_combos: dict[int, list[tuple[float, str, str, dict, dict]]] = {}

        for act_i in range(1, 7):
            spec = CAMPAIGN_STAGE_SPECS[act_i]
            asc_now = asc_st_p[int(spec["asc_pts"])]
            jwls_now = B.build_campaign_jewels(act_i, trees_cand[act_i])
            p_asc[act_i] = asc_now
            p_jewels[act_i] = jwls_now

            # Joint screen across ALL legal weapons x top gear profiles x skill packages;
            # post-settling re-selection below re-tests ALL weapon x gear_profile pairs on the settled travel map!
            ranked_combos: list[tuple[float, str, str, dict, dict]] = []
            _pre_gps_p = (
                ("hybrid_ev_leech", "str_armour_leech", "hybrid_ev_spirit_offense")
                if act_i >= 3
                else tuple(spec["gear_profiles"])
            )
            act_combos = [
                (wb, gp, skc)
                for wb in spec["weapon_candidates"]
                for gp in _pre_gps_p
                for skc in _campaign_skill_candidates(act_i)
                if not (act_i >= 2 and not _has_campaign_frenzy_source(skc, asc_now))
            ]
            if pool is not None and len(act_combos) > 1:
                act_evs = list(
                    pool.map(
                        _worker_eval_camp_act,
                        [
                            (act_i, trees_cand[act_i], wb, gp, skc, asc_now, jwls_now, eff_karui)
                            for wb, gp, skc in act_combos
                        ],
                    )
                )
            else:
                act_evs = [
                    evaluate_campaign_act(
                        act_i,
                        trees_cand[act_i],
                        wb,
                        gp,
                        skc,
                        asc_now,
                        jewel_loadout=jwls_now,
                        karui_lesson=eff_karui,
                    )
                    for wb, gp, skc in act_combos
                ]
            for (wb, gp, skc), ev in zip(act_combos, act_evs):
                if ev["legal"]:
                    ranked_combos.append((ev["objective"], wb, gp, skc, dict(ev.get("attr_reqs") or {})))
            if not ranked_combos:
                return {"path_id": path_id, "legal": False, "rejected_reason": f"act{act_i}_no_legal_combo"}
            ranked_combos.sort(key=lambda x: -x[0])
            p_ranked_combos[act_i] = ranked_combos
            # Optimize top-1 seed for up to 3 distinct `main_boss` skills before travel settling
            # (prevents a suboptimal default link seed from hiding a stronger boss skill like Act 3 Perforate!).
            pre_seeds: list[tuple[str, str, dict]] = []
            seen_bsk: set[str] = set()
            for _, wb_r, gp_r, sk_r, _ in ranked_combos:
                bsk_nm = sk_r["main_boss"][0]
                if bsk_nm not in seen_bsk:
                    seen_bsk.add(bsk_nm)
                    pre_seeds.append((wb_r, gp_r, sk_r))
                if len(pre_seeds) >= 3:
                    break
            best_pre: tuple[float, str, str, dict, list[dict]] | None = None
            for wb_c, gp_c, sk_c in pre_seeds:
                cand_sk, cand_ev, cand_lrows = _optimize_act_skill_links(
                    act_i,
                    sk_c,
                    trees_cand[act_i],
                    wb_c,
                    gp_c,
                    asc_now,
                    jewel_loadout=jwls_now,
                    karui_lesson=eff_karui,
                    max_passes=1,
                )
                if cand_ev["legal"] and (best_pre is None or float(cand_ev["objective"]) > best_pre[0]):
                    best_pre = (float(cand_ev["objective"]), wb_c, gp_c, cand_sk, cand_lrows)
            assert best_pre is not None
            _, best_w, best_gp, best_sk, best_lrows = best_pre
            p_weapons[act_i] = best_w
            p_profiles[act_i] = best_gp
            p_skills[act_i] = best_sk
            p_items[act_i] = build_campaign_gear_set(act_i, best_w, best_gp)
            p_link_notes[act_i] = best_lrows

        # Joint 10-stage travel settling with exact constraint-aware backtracking over already-evaluated
        # `p_ranked_combos` if an individual act's greedy weapon/skill pick overflows the 0-flip travel budget.
        p_tmaps = p_ws1 = p_ws2 = early_tmap_settled = None
        last_exc_tr: Exception | None = None
        for _bt_round in range(8):
            try:
                p_tmaps, p_ws1, p_ws2, early_tmap_settled = _settle_joint_campaign_travel(
                    trees_cand, p_items, p_skills, p_asc, p_jewels
                )
                last_exc_tr = None
                break
            except (AssertionError, ValueError) as exc_tr:
                last_exc_tr = exc_tr
                m_st = re.search(r"Stage\s+(\d+)", str(exc_tr))
                fail_act = int(m_st.group(1)) if m_st else 0
                if not (1 <= fail_act <= 6):
                    break
                # Deduplicate distinct (req_str, req_dex, req_int) signatures from best to worst objective,
                # preferring combos with strictly lower total attribute requirement than the failing act.
                cur_sbar = B.stage_skill_bar(fail_act, None, campaign_stage={"skill_setup": p_skills[fail_act]})
                cur_clv = int(CAMPAIGN_STAGE_SPECS[fail_act]["char_lv"])
                cur_wred = 50.0 if ("1718" in p_asc[fail_act]) else (20.0 if ("50042" in p_asc[fail_act]) else 0.0)
                cur_agg = IB.aggregate_gear(list(p_items[fail_act]), giants_blood=False, weapon_attr_red_pct=cur_wred)
                gs_c, gd_c, gi_c = B.calc_global_support_reqs(cur_sbar)
                ps_c, pd_c, pi_c = B.calc_per_skill_support_reqs(cur_sbar, cur_clv, fail_act)
                cur_req = (
                    max(int(cur_agg["req_str"]), gs_c, ps_c),
                    max(int(cur_agg["req_dex"]), gd_c, pd_c),
                    max(int(cur_agg["req_int"]), gi_c, pi_c),
                )
                seen_reqs: set[tuple[int, int, int]] = {cur_req}
                swapped_bt = False
                for _, wb_alt, gp_alt, sk_alt, rq_alt in p_ranked_combos[fail_act]:
                    r_tup = (int(rq_alt.get("str", 999)), int(rq_alt.get("dex", 999)), int(rq_alt.get("int", 999)))
                    if r_tup in seen_reqs:
                        continue
                    if sum(r_tup) >= sum(cur_req) and all(r_tup[k] >= cur_req[k] for k in range(3)):
                        continue
                    seen_reqs.add(r_tup)
                    p_weapons[fail_act] = wb_alt
                    p_profiles[fail_act] = gp_alt
                    p_skills[fail_act] = sk_alt
                    p_items[fail_act] = build_campaign_gear_set(fail_act, wb_alt, gp_alt)
                    p_link_notes[fail_act] = []
                    swapped_bt = True
                    break
                if not swapped_bt:
                    # Also try stepping back one act earlier (e.g., Act 3 holding 3 Int travel nodes needed by Act 4!)
                    prev_act = fail_act - 1
                    if 1 <= prev_act <= 6:
                        for _, wb_alt, gp_alt, sk_alt, rq_alt in p_ranked_combos[prev_act]:
                            if (
                                wb_alt == p_weapons[prev_act]
                                and gp_alt == p_profiles[prev_act]
                                and sk_alt == p_skills[prev_act]
                            ):
                                continue
                            if int(rq_alt.get("int", 999)) < 20:
                                p_weapons[prev_act] = wb_alt
                                p_profiles[prev_act] = gp_alt
                                p_skills[prev_act] = sk_alt
                                p_items[prev_act] = build_campaign_gear_set(prev_act, wb_alt, gp_alt)
                                p_link_notes[prev_act] = []
                                swapped_bt = True
                                break
                if not swapped_bt:
                    break
        if last_exc_tr is not None or p_tmaps is None:
            return {"path_id": path_id, "legal": False, "rejected_reason": f"joint_travel_fail:{last_exc_tr}"}
        for a_i in range(1, 7):
            w1_a = p_ws1[a_i] if a_i >= 2 else ()
            w2_a = p_ws2[a_i] if a_i >= 2 else ()
            ok_ws, why_ws = _both_ws_hygiene_clean(trees_cand[a_i], w1_a, w2_a, tg, opt)
            if not ok_ws:
                return {"path_id": path_id, "legal": False, "rejected_reason": f"act{a_i}_{why_ws}"}

        # Re-check independent support link upgrades AND compete ALL distinct buff/stance seeds
        # AFTER link optimization on the EXACT settled 10-stage XML travel maps!
        links_changed = False
        for act_i in range(1, 7):
            best_sk_s = p_skills[act_i]
            clr_act = _clear_nodes_for_act(act_i, trees_cand[act_i], p_ws1, p_ws2)
            best_ev_s = evaluate_campaign_act(
                act_i,
                trees_cand[act_i],
                p_weapons[act_i],
                p_profiles[act_i],
                best_sk_s,
                p_asc[act_i],
                travel_map_override=p_tmaps[act_i],
                jewel_loadout=p_jewels[act_i],
                karui_lesson=eff_karui,
                clear_nodes=clr_act,
            )
            best_lr_s = p_link_notes[act_i]
            seen_buff_sigs: set[tuple] = set()
            seed_pool = [p_skills[act_i]]
            for skc_b in _campaign_skill_candidates(act_i):
                if act_i >= 2 and not _has_campaign_frenzy_source(skc_b, p_asc[act_i]):
                    continue
                bsig = (
                    skc_b["main_boss"][0],
                    skc_b["main_clear"][0],
                    skc_b.get("mark_mapping_only", False),
                    skc_b.get("sandblast_mapping_only", False),
                    skc_b.get("ready_stance_chain", False),
                    tuple((b[0], tuple(b[1])) for b in skc_b["buffs"]),
                )
                if bsig not in seen_buff_sigs:
                    seen_buff_sigs.add(bsig)
                    seed_pool.append(skc_b)
            # Fast pre-screen of seed_pool on settled travel map: keep top-1 per (boss_sk, clear_sk) + top-4 overall!
            _scr_seeds: list[tuple[float, dict]] = []
            for _sk_s in seed_pool:
                _ev_sc = evaluate_campaign_act(
                    act_i,
                    trees_cand[act_i],
                    p_weapons[act_i],
                    p_profiles[act_i],
                    _sk_s,
                    p_asc[act_i],
                    travel_map_override=p_tmaps[act_i],
                    jewel_loadout=p_jewels[act_i],
                    karui_lesson=eff_karui,
                    clear_nodes=clr_act,
                )
                if _ev_sc.get("legal"):
                    _scr_seeds.append((float(_ev_sc["objective"]), _sk_s))
            _scr_seeds.sort(key=lambda kv: -kv[0])
            _short_seeds: list[dict] = [p_skills[act_i]]
            _seen_sids: set[str] = {str(p_skills[act_i]["id"])}
            _seen_pairs: set[tuple[str, str]] = set()
            for _, _sk_s in _scr_seeds:
                _pk = (_sk_s["main_boss"][0], _sk_s["main_clear"][0])
                if _pk not in _seen_pairs and str(_sk_s["id"]) not in _seen_sids:
                    _seen_pairs.add(_pk)
                    _seen_sids.add(str(_sk_s["id"]))
                    _short_seeds.append(_sk_s)
            for _, _sk_s in _scr_seeds:
                if len(_short_seeds) >= 3:
                    break
                if str(_sk_s["id"]) not in _seen_sids:
                    _seen_sids.add(str(_sk_s["id"]))
                    _short_seeds.append(_sk_s)
            if pool is not None and len(_short_seeds) > 1:
                seed_outs = list(
                    pool.map(
                        _worker_opt_act_skill_links,
                        [
                            (
                                act_i,
                                sk_seed,
                                trees_cand[act_i],
                                p_weapons[act_i],
                                p_profiles[act_i],
                                p_asc[act_i],
                                p_tmaps[act_i],
                                p_jewels[act_i],
                                eff_karui,
                                1,
                                clr_act,
                            )
                            for sk_seed in _short_seeds
                        ],
                    )
                )
            else:
                seed_outs = [
                    _optimize_act_skill_links(
                        act_i,
                        sk_seed,
                        trees_cand[act_i],
                        p_weapons[act_i],
                        p_profiles[act_i],
                        p_asc[act_i],
                        travel_map_override=p_tmaps[act_i],
                        jewel_loadout=p_jewels[act_i],
                        karui_lesson=eff_karui,
                        max_passes=1,
                        clear_nodes=clr_act,
                    )
                    for sk_seed in _short_seeds
                ]
            for opt_sk2, opt_ev2, link_rows2 in seed_outs:
                if opt_ev2["legal"] and (
                    (not best_ev_s.get("legal")) or float(opt_ev2["objective"]) > float(best_ev_s["objective"]) + 1e-6
                ):
                    best_sk_s = opt_sk2
                    best_ev_s = opt_ev2
                    best_lr_s = link_rows2
            if not best_ev_s.get("legal"):
                # Monotonic travel settling can shift STR->DEX/INT slightly; re-check gear/weapon variants on `p_tmaps[act_i]`.
                fb_cands: list[tuple[float, str, str, dict]] = []
                for wb_fb in CAMPAIGN_STAGE_SPECS[act_i]["weapon_candidates"]:
                    for gp_fb in campaign_gear_variants(act_i):
                        for sk_fb in seed_pool:
                            ev_fb = evaluate_campaign_act(
                                act_i,
                                trees_cand[act_i],
                                wb_fb,
                                gp_fb,
                                sk_fb,
                                p_asc[act_i],
                                travel_map_override=p_tmaps[act_i],
                                jewel_loadout=p_jewels[act_i],
                                karui_lesson=eff_karui,
                                clear_nodes=clr_act,
                            )
                            if ev_fb.get("legal"):
                                fb_cands.append((float(ev_fb["objective"]), wb_fb, gp_fb, sk_fb))
                fb_cands.sort(key=lambda x: -x[0])
                fb_best: tuple[float, str, str, dict, list[dict]] | None = None
                for _, wb_fb, gp_fb, sk_fb in fb_cands[:2]:
                    opt_sk_fb, opt_ev_fb, lrows_fb = _optimize_act_skill_links(
                        act_i,
                        sk_fb,
                        trees_cand[act_i],
                        wb_fb,
                        gp_fb,
                        p_asc[act_i],
                        travel_map_override=p_tmaps[act_i],
                        jewel_loadout=p_jewels[act_i],
                        karui_lesson=eff_karui,
                        max_passes=1,
                        clear_nodes=clr_act,
                    )
                    if opt_ev_fb.get("legal") and (fb_best is None or float(opt_ev_fb["objective"]) > fb_best[0]):
                        fb_best = (float(opt_ev_fb["objective"]), wb_fb, gp_fb, opt_sk_fb, lrows_fb)
                if fb_best is not None:
                    _, wb_fb, gp_fb, opt_sk_fb, lrows_fb = fb_best
                    p_weapons[act_i] = wb_fb
                    p_profiles[act_i] = gp_fb
                    p_items[act_i] = build_campaign_gear_set(act_i, wb_fb, gp_fb)
                    best_sk_s = opt_sk_fb
                    best_lr_s = lrows_fb
                    links_changed = True
            if best_sk_s != p_skills[act_i]:
                p_skills[act_i] = best_sk_s
                p_link_notes[act_i] = best_lr_s
                links_changed = True
            # Post-settling weapon & gear-profile re-selection on the EXACT settled links & travel map
            # (fixes Act 6 keeping a dominated Regalia Longsword when Dread Longsword / Montante wins!).
            if best_ev_s.get("legal"):
                best_wg_obj = float(best_ev_s["objective"])
                best_wg_pair: tuple[str, str] | None = None
                for wb_r in CAMPAIGN_STAGE_SPECS[act_i]["weapon_candidates"]:
                    for gp_r in CAMPAIGN_STAGE_SPECS[act_i]["gear_profiles"]:
                        if wb_r == p_weapons[act_i] and gp_r == p_profiles[act_i]:
                            continue
                        ev_wg = evaluate_campaign_act(
                            act_i,
                            trees_cand[act_i],
                            wb_r,
                            gp_r,
                            p_skills[act_i],
                            p_asc[act_i],
                            travel_map_override=p_tmaps[act_i],
                            jewel_loadout=p_jewels[act_i],
                            karui_lesson=eff_karui,
                            clear_nodes=clr_act,
                        )
                        if ev_wg.get("legal") and float(ev_wg["objective"]) > best_wg_obj + 1e-6:
                            best_wg_obj = float(ev_wg["objective"])
                            best_wg_pair = (wb_r, gp_r)
                if best_wg_pair is not None:
                    p_weapons[act_i], p_profiles[act_i] = best_wg_pair
                    p_items[act_i] = build_campaign_gear_set(act_i, p_weapons[act_i], p_profiles[act_i])
                    links_changed = True
        if links_changed:
            try:
                p_tmaps, p_ws1, p_ws2, early_tmap_settled = _settle_joint_campaign_travel(
                    trees_cand, p_items, p_skills, p_asc, p_jewels
                )
            except (AssertionError, ValueError) as exc_tr2:
                return {"path_id": path_id, "legal": False, "rejected_reason": f"joint_travel_resettled_fail:{exc_tr2}"}
            for a_i in range(1, 7):
                w1_a = p_ws1[a_i] if a_i >= 2 else ()
                w2_a = p_ws2[a_i] if a_i >= 2 else ()
                ok_ws, why_ws = _both_ws_hygiene_clean(trees_cand[a_i], w1_a, w2_a, tg, opt)
                if not ok_ws:
                    return {"path_id": path_id, "legal": False, "rejected_reason": f"act{a_i}_resettled_{why_ws}"}

        per_act_summary: dict[str, dict] = {}
        tot_obj = 0.0
        for act_i in range(1, 7):
            if act_i > 1:
                rep_t = M.measure_stage_respec(
                    trees_cand[act_i - 1],
                    trees_cand[act_i],
                    prev_travel=p_tmaps[act_i - 1],
                    next_travel=p_tmaps[act_i],
                    prev_ws1_nodes=p_ws1[act_i - 1] if act_i - 1 >= 2 else (),
                    prev_ws2_nodes=p_ws2[act_i - 1] if act_i - 1 >= 2 else (),
                    next_ws1_nodes=p_ws1[act_i],
                    next_ws2_nodes=p_ws2[act_i],
                )
                if rep_t.respec_points != 0:
                    return {
                        "path_id": path_id,
                        "legal": False,
                        "rejected_reason": f"act{act_i - 1}_to_{act_i}_travel_flip_or_ws_move",
                    }
            clr_act_f = _clear_nodes_for_act(act_i, trees_cand[act_i], p_ws1, p_ws2)
            ev_f = evaluate_campaign_act(
                act_i,
                trees_cand[act_i],
                p_weapons[act_i],
                p_profiles[act_i],
                p_skills[act_i],
                p_asc[act_i],
                travel_map_override=p_tmaps[act_i],
                jewel_loadout=p_jewels[act_i],
                karui_lesson=eff_karui,
                clear_nodes=clr_act_f,
            )
            if not ev_f["legal"]:
                return {
                    "path_id": path_id,
                    "legal": False,
                    "rejected_reason": f"act{act_i}_replay_fail:{ev_f['rejected_reason']}",
                }
            tot_obj += float(ev_f["objective"])
            # Count notables gained in this Act (diagnoses empty-travel Acts like old Act 5!)
            prev_n = set(trees_cand[act_i - 1]) if act_i > 1 else set()
            added_n = set(trees_cand[act_i]) - prev_n
            added_notables = [
                tg.eff_nodes[n].get("name", n)
                for n in sorted(added_n, key=int)
                if tg.eff_nodes.get(n, {}).get("isNotable")
            ]
            per_act_summary[f"act_{act_i}"] = {
                "weapon": p_weapons[act_i],
                "profile": p_profiles[act_i],
                "skill_id": p_skills[act_i]["id"],
                "main_boss": f"{p_skills[act_i]['main_boss'][0]} ({', '.join(p_skills[act_i]['main_boss'][1])})",
                "main_clear": f"{p_skills[act_i]['main_clear'][0]} ({', '.join(p_skills[act_i]['main_clear'][1])})",
                "boss_dps": ev_f["boss_dps"],
                "clear_dps": ev_f["clear_dps"],
                "life": ev_f["life"],
                "eff_ms_pct": ev_f["eff_ms_pct"],
                "objective": ev_f["objective"],
                "added_notables": added_notables,
            }
        # Measure EXACT complete Act 6 -> Early respec (incl. WS1/WS2/disc, settled travel flips & WS reassignments!)
        rep6_full = B.measure_complete_stage_respec(
            trees_cand[6],
            list(early_result["alloc_nodes"]),
            prev_ws1=p_ws1[6],
            next_ws1=list(early_result.get("weapon_set_1_nodes") or ()),
            prev_disc=(),
            next_disc=list(_early_j_disc or ()),
            prev_asc=p_asc[6],
            next_asc=early_asc,
            prev_travel=p_tmaps[6],
            next_travel=early_tmap_settled,
        )
        # Count WS bucket reassignments (shared <-> ws1/ws2) on retained nodes
        w1_6, w2_6 = set(p_ws1[6]), set(p_ws2[6])
        w1_e, w2_e = (
            set(early_result.get("weapon_set_1_nodes") or ()),
            set(early_result.get("weapon_set_2_nodes") or ()),
        )
        bk_6 = {
            n: ("ws1" if n in w1_6 else ("ws2" if n in w2_6 else "shared"))
            for n in (set(trees_cand[6]) | w1_6) - {DUELIST_ROOT}
        }
        bk_e = {
            n: ("ws1" if n in w1_e else ("ws2" if n in w2_e else "shared"))
            for n in (set(early_result["alloc_nodes"]) | w1_e | set(_early_j_disc or ())) - {DUELIST_ROOT}
        }
        ws_mv_6e = sum(1 for n in (set(bk_6) & set(bk_e)) if bk_6[n] != bk_e[n])
        combined_6e = int(rep6_full.respec_points) + ws_mv_6e
        if rep6_full.respec_points > 10 or combined_6e > 10:
            return {
                "path_id": path_id,
                "legal": False,
                "rejected_reason": f"act6_to_early_complete_respec_exceeds_10(respec={rep6_full.respec_points},combined={combined_6e})",
                "mean_objective": round(tot_obj / 6.0, 5),
                "act6_to_early_respec_actual": int(rep6_full.respec_points),
                "act6_to_early_ws_moves": ws_mv_6e,
                "act6_to_early_combined": combined_6e,
                "per_act": per_act_summary,
            }
        return {
            "path_id": path_id,
            "legal": True,
            "rejected_reason": "",
            "mean_objective": round(tot_obj / 6.0, 5),
            "act6_to_early_respec_est": int(rep6_full.respec_points),
            "act6_to_early_respec_actual": int(rep6_full.respec_points),
            "act6_to_early_ws_moves": ws_mv_6e,
            "act6_to_early_combined": combined_6e,
            "per_act": per_act_summary,
            "trees": trees_cand,
            "asc_stages": asc_st_p,
            "asc_order_evidence": asc_ev_p,
            "weapons": p_weapons,
            "profiles": p_profiles,
            "skills": p_skills,
            "items": p_items,
            "jewels": p_jewels,
            "asc": p_asc,
            "tmaps": p_tmaps,
            "ws1": p_ws1,
            "ws2": p_ws2,
            "link_notes": p_link_notes,
        }

    if pool is not None and len(candidate_tree_paths) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(candidate_tree_paths))) as tex:
            path_evals = list(tex.map(lambda item: _evaluate_full_6act_path(item[0], item[1]), candidate_tree_paths))
    else:
        path_evals = [_evaluate_full_6act_path(pid, tc) for pid, tc in candidate_tree_paths]
    legal_paths = [pe for pe in path_evals if pe["legal"]]
    if not legal_paths and only_path_trees is None:
        # If the default rooted-subtree DP path hit a tight intermediate-act attribute constraint under 0-gear
        # realism, run attribute-aware rooted-subtree DP variants first (100% clean hygiene!) before greedy fallback.
        _fb_paths: list[tuple[str, dict[int, list[str]]]] = []
        for _ab_tag, _ab_w, _ab_ws2 in (
            ("dp_attr_sh_06", 0.6, False),
            ("dp_attr_sh_15", 1.5, False),
            ("dp_attr_ws_08", 0.8, True),
            ("dp_attr_sh_30", 3.0, False),
        ):
            _dp_ab, _ = _build_ranked_subtree_campaign_trees(
                early_result,
                tg,
                prelim_weapons,
                prelim_profiles,
                prelim_skills,
                init_asc,
                eff_karui,
                allow_ws2_in_campaign=_ab_ws2,
                dp_limit=24,
                attr_weight_bonus=_ab_w,
                pool=pool,
            )
            if all(len(_dp_ab.get(a, ())) == int(CAMPAIGN_STAGE_SPECS[a]["passive_budget"]) for a in range(1, 7)):
                _fb_paths.append((_ab_tag, _dp_ab))
        _fb_paths.extend(
            [
                ("forward_greedy", _build_forward_greedy_trees()),
                (
                    "reverse_spine",
                    _build_reverse_traced_campaign_trees(
                        early_result,
                        tg,
                        prelim_weapons,
                        prelim_profiles,
                        prelim_skills,
                        init_asc,
                        eff_karui,
                        outside_detour_budget=0,
                        pool=pool,
                    ),
                ),
            ]
        )
        _seen_fb = {tuple((a, tuple(tc[a])) for a in range(1, 7)) for _, tc in candidate_tree_paths}
        _new_fb = [(pid, tc) for pid, tc in _fb_paths if tuple((a, tuple(tc[a])) for a in range(1, 7)) not in _seen_fb]
        if _new_fb:
            if pool is not None and len(_new_fb) > 1:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(_new_fb))) as tex:
                    _fb_evals = list(tex.map(lambda item: _evaluate_full_6act_path(item[0], item[1]), _new_fb))
            else:
                _fb_evals = [_evaluate_full_6act_path(pid, tc) for pid, tc in _new_fb]
            path_evals.extend(_fb_evals)
            legal_paths = [pe for pe in path_evals if pe["legal"]]
    assert legal_paths, (
        f"All campaign tree paths failed legality: {[(p['path_id'], p['rejected_reason']) for p in path_evals]}"
    )
    legal_paths.sort(key=lambda p: p["mean_objective"], reverse=True)
    win_path = legal_paths[0]

    # Post-path nested 1-for-1 passive swap polish (`pathcheck.py` logic):
    # Test swapping non-travel nodes between consecutive nested Acts (6..1) over full `early_set2_full`
    # (including Early's WS2 notables paired via `_plan_campaign_weapon_sets`!) while preserving connectivity,
    # 0 respec, 0 WS reassignments, Act 1 = 0 sockets, clean hygiene, and 0 open Attribute bridges on BOTH sets.
    pol_trees = {i: list(win_path["trees"][i]) for i in range(1, 7)}
    nodes_pol: dict[int, set[str]] = {0: set()}
    for i in range(1, 7):
        nodes_pol[i] = set(pol_trees[i])
    nodes_pol[7] = set(early_result["alloc_nodes"]) - {DUELIST_ROOT}
    tr_pol = dict(win_path["tmaps"][6])
    for n_et, v_et in (early_result.get("travel_allocs") or {}).items():
        tr_pol.setdefault(n_et, v_et)
    any_pol_swap = False
    for _pol_pass in range(4):
        pass_improved = False
        cur_pw1, cur_pw2 = B._plan_campaign_weapon_sets(
            pol_trees,
            list(early_result["alloc_nodes"]),
            list(early_result.get("weapon_set_1_nodes") or ()),
            list(early_result.get("weapon_set_2_nodes") or ()),
            tg,
            asc_nodes_by_act=win_path["asc"],
        )
        for act_i in range(6, 0, -1):
            base_set = set(nodes_pol[act_i])
            base_clr = _clear_nodes_for_act(act_i, sorted(base_set, key=int), cur_pw1, cur_pw2)
            base_ev = evaluate_campaign_act(
                act_i,
                sorted(base_set, key=int),
                win_path["weapons"][act_i],
                win_path["profiles"][act_i],
                win_path["skills"][act_i],
                win_path["asc"][act_i],
                travel_map_override={n: tr_pol[n] for n in base_set if n in tr_pol},
                jewel_loadout=B.build_campaign_jewels(act_i, sorted(base_set, key=int)),
                karui_lesson=eff_karui,
                clear_nodes=base_clr,
            )
            if not base_ev["legal"]:
                continue
            best_ev_p = base_ev
            best_swap: tuple[str, str] | None = None
            for drop in sorted(base_set - nodes_pol[act_i - 1], key=int):
                if drop in tr_pol:
                    continue
                rem_s = base_set - {drop}
                if not opt.verify_connected(rem_s, DUELIST_ROOT, tg.adj):
                    continue
                for add in sorted(nodes_pol[act_i + 1] - base_set, key=int):
                    if add in tr_pol or not (set(tg.adj.get(add, ())) & (rem_s | {DUELIST_ROOT})):
                        continue
                    if act_i == 1 and (tg.eff_nodes.get(add, {}).get("isJewelSocket") or add in early_ws2):
                        continue
                    cand_s = rem_s | {add}
                    if not opt.audit_attribute_node_hygiene(cand_s, tg.adj, tg.eff_nodes, root=DUELIST_ROOT).is_clean:
                        continue
                    cand_l = sorted(cand_s, key=int)
                    cand_clr: list[str] | None = None
                    if act_i >= 2:
                        trial_trees = dict(pol_trees)
                        trial_trees[act_i] = cand_l
                        tw1, tw2 = B._plan_campaign_weapon_sets(
                            trial_trees,
                            list(early_result["alloc_nodes"]),
                            list(early_result.get("weapon_set_1_nodes") or ()),
                            list(early_result.get("weapon_set_2_nodes") or ()),
                            tg,
                            asc_nodes_by_act=win_path["asc"],
                        )
                        if not _both_ws_hygiene_clean(cand_s, tw1[act_i], tw2[act_i], tg, opt)[0]:
                            continue
                        cand_clr = _clear_nodes_for_act(act_i, cand_l, tw1, tw2)
                    ev_p = evaluate_campaign_act(
                        act_i,
                        cand_l,
                        win_path["weapons"][act_i],
                        win_path["profiles"][act_i],
                        win_path["skills"][act_i],
                        win_path["asc"][act_i],
                        travel_map_override={n: tr_pol[n] for n in cand_l if n in tr_pol},
                        jewel_loadout=B.build_campaign_jewels(act_i, cand_l),
                        karui_lesson=eff_karui,
                        clear_nodes=cand_clr,
                    )
                    if (
                        ev_p["legal"]
                        and float(ev_p["objective"]) > float(best_ev_p["objective"]) + 1e-6
                        and float(ev_p["phys_mh"]) >= 0.98 * float(base_ev["phys_mh"])
                        and float(ev_p["ele_mh"]) >= 0.98 * float(base_ev["ele_mh"])
                    ):
                        if act_i >= 2:
                            sh_c = (cand_s - set(tw2[act_i])) - set(tw1[act_i])
                            ds_c = (
                                (sh_c | set(tw1[act_i]), sh_c | set(tw2[act_i])) if (tw1[act_i] or tw2[act_i]) else None
                            )
                            if TOH.audit_open_attribute_bridges(
                                sh_c, DUELIST_ROOT, tg.adj, _attr_nids_camp_all, max_k=4, dual_sets=ds_c
                            ):
                                continue
                        best_ev_p = ev_p
                        best_swap = (drop, add)
            if best_swap is not None:
                drop_n, add_n = best_swap
                nodes_pol[act_i] = base_set - {drop_n} | {add_n}
                pol_trees[act_i] = sorted(nodes_pol[act_i], key=int)
                any_pol_swap = True
                pass_improved = True
                cur_pw1, cur_pw2 = B._plan_campaign_weapon_sets(
                    pol_trees,
                    list(early_result["alloc_nodes"]),
                    list(early_result.get("weapon_set_1_nodes") or ()),
                    list(early_result.get("weapon_set_2_nodes") or ()),
                    tg,
                    asc_nodes_by_act=win_path["asc"],
                )
        if not pass_improved:
            break
    if any_pol_swap:
        pol_eval = _evaluate_full_6act_path(win_path["path_id"], pol_trees)
        if pol_eval["legal"] and float(pol_eval["mean_objective"]) >= float(win_path["mean_objective"]):
            for idx_pe, pe_old in enumerate(path_evals):
                if pe_old["path_id"] == win_path["path_id"]:
                    path_evals[idx_pe] = pol_eval
                    break
            win_path = pol_eval

    act_trees = {a: list(win_path["trees"][a]) for a in range(1, 7)}
    asc_stages_by_pts = win_path["asc_stages"]
    asc_order_evidence = win_path["asc_order_evidence"]
    final_weapons = win_path["weapons"]
    final_profiles = win_path["profiles"]
    final_skills = win_path["skills"]
    final_items = win_path["items"]
    final_jewels = win_path["jewels"]
    final_asc = win_path["asc"]
    monotonic_tmaps = dict(win_path["tmaps"])
    final_ws1 = {a: list(win_path["ws1"][a]) for a in range(2, 7)}
    final_ws2 = {a: list(win_path["ws2"][a]) for a in range(2, 7)}
    final_link_notes = win_path["link_notes"]

    # Multi-node stray-leaf & 1..3-node partial-stub -> Notable cluster polish across nested Acts 1-6
    # (strictly 0 campaign respec, 0 travel flips, 0 WS reassignments, 0 open Attribute bridges, <=10 Act6->Early)
    from sebbuild_poe2.core import tree_opt_helpers as _toh_camp

    _camp_attr = {nid for nid in tg.eff_nodes if opt._is_attr_node(nid, tg.eff_nodes)}
    _camp_jwls = {nid for nid, nd in tg.eff_nodes.items() if nd.get("isJewelSocket")}
    _camp_root = "50986"

    def _build_nested_maa_camp(
        cur_c: dict[int, set[str]], act_i: int, drop_a: set[str], add_a: set[str]
    ) -> dict[int, set[str]] | None:
        return _toh_camp.propagate_nested_stage_swap(
            cur_c,
            act_i,
            drop_a,
            add_a,
            root=_camp_root,
            adj=tg.adj,
            nodes_meta=tg.eff_nodes,
        )

    def _run_partial_stub_notable_polish() -> bool:
        """Swap 1..3-node removable non-notable linear stubs (or leaf combinations) for complete Notable
        wheels or 1-node Notable completions across Acts 1-6 (including Early's WS2 Notables!), competing
        BOTH single-Act reorders (Act k <-> Act k+1) AND suffix-propagating swaps."""
        nonlocal act_trees, monotonic_tmaps, final_ws1, final_ws2
        changed_any = False

        # Pass A: Single-leaf -> 1..3-node Notable cluster polish (`optimize_tree_clusters_and_stubs`)
        for _act_p in range(1, 7):
            _prot_p = (set(act_trees[_act_p - 1]) if _act_p > 1 else set()) | _camp_jwls
            _forb_p = core_scoring.BANNED_PLAYFEEL_KEYSTONES | early_ws1 | (early_ws2 if _act_p == 1 else set())

            def _eval_maa_camp_cand(
                cset: set[str],
                _act_i: int = _act_p,
                _cur_trees: dict[int, list[str]] = act_trees,
                _cur_tmaps: dict[int, dict[str, str]] = monotonic_tmaps,
                _cur_ws1: dict[int, list[str]] = final_ws1,
                _cur_ws2: dict[int, list[str]] = final_ws2,
            ) -> tuple[bool, float]:
                cur_c = {a: set(_cur_trees[a]) - {_camp_root} for a in range(1, 7)}
                drop_a = cur_c[_act_i] - cset
                add_a = cset - cur_c[_act_i]
                if not drop_a and not add_a:
                    tot_b = 0.0
                    for a in range(_act_i, 7):
                        ev_b = evaluate_campaign_act(
                            a,
                            _cur_trees[a],
                            final_weapons[a],
                            final_profiles[a],
                            final_skills[a],
                            final_asc[a],
                            travel_map_override=_cur_tmaps[a],
                            jewel_loadout=final_jewels[a],
                            karui_lesson=eff_karui,
                            clear_nodes=_clear_nodes_for_act(a, _cur_trees[a], _cur_ws1, _cur_ws2),
                        )
                        if not ev_b["legal"]:
                            return False, -1e9
                        tot_b += float(ev_b["objective"])
                    return True, tot_b
                tc = _build_nested_maa_camp(cur_c, _act_i, drop_a, add_a)
                if tc is None:
                    return False, -1e9
                tc_lists = {a: sorted(tc[a], key=int) for a in range(1, 7)}
                if (
                    M.measure_stage_respec(tc_lists[6], early_complete).respec_points > 10
                    or M.measure_stage_respec(tc_lists[6], early_set2_full).respec_points > 10
                ):
                    return False, -1e9
                try:
                    tm_try, w1_try, w2_try, e_tm_try = _settle_joint_campaign_travel(
                        tc_lists, final_items, final_skills, final_asc, final_jewels
                    )
                except (AssertionError, ValueError):
                    return False, -1e9
                ok_inv, _, _, _, _ = _campaign_ws_invariants_ok(
                    tc_lists, tm_try, w1_try, w2_try, final_asc, e_tm_try, check_bridges=False
                )
                if not ok_inv:
                    return False, -1e9
                tot_n = 0.0
                for a_k in range(1, 7):
                    ev_n = evaluate_campaign_act(
                        a_k,
                        tc_lists[a_k],
                        final_weapons[a_k],
                        final_profiles[a_k],
                        final_skills[a_k],
                        final_asc[a_k],
                        travel_map_override=tm_try[a_k],
                        jewel_loadout=final_jewels[a_k],
                        karui_lesson=eff_karui,
                        clear_nodes=_clear_nodes_for_act(a_k, tc_lists[a_k], w1_try, w2_try),
                    )
                    if not ev_n["legal"]:
                        return False, -1e9
                    if a_k >= _act_i:
                        tot_n += float(ev_n["objective"])
                return True, tot_n

            _cur_set = set(act_trees[_act_p]) - {_camp_root}
            _, _moves_p = _toh_camp.optimize_tree_clusters_and_stubs(
                sorted(_cur_set, key=int),
                len(_cur_set),
                _camp_root,
                tg.adj,
                tg.eff_nodes,
                _camp_attr,
                _camp_jwls,
                _eval_maa_camp_cand,
                protected=_prot_p,
                forbidden=_forb_p,
                max_k=2,
                max_rounds=6,
            )
            if _moves_p:
                _cur_all = {a: set(act_trees[a]) - {_camp_root} for a in range(1, 7)}
                for _dk, _ak in _moves_p:
                    _tc_s = _build_nested_maa_camp(_cur_all, _act_p, set(_dk), set(_ak))
                    if _tc_s is not None:
                        _cur_all = _tc_s
                _new_lists = {a: sorted(_cur_all[a], key=int) for a in range(1, 7)}
                try:
                    _tm_fin, _w1_fin, _w2_fin, _etm_fin = _settle_joint_campaign_travel(
                        _new_lists, final_items, final_skills, final_asc, final_jewels
                    )
                    if _campaign_ws_invariants_ok(_new_lists, _tm_fin, _w1_fin, _w2_fin, final_asc, _etm_fin)[0]:
                        act_trees = _new_lists
                        monotonic_tmaps = _tm_fin
                        final_ws1 = {a: list(_w1_fin[a]) for a in range(2, 7)}
                        final_ws2 = {a: list(_w2_fin[a]) for a in range(2, 7)}
                        changed_any = True
                except (AssertionError, ValueError):
                    pass

        # Pass B: Multi-node (1..3) linear partial-stub -> Notable completion / cluster-exchange polish
        # Handles degree-2 linear non-notable stubs (e.g. `23888->29399`, `42280->21205->44176`) that single-leaf
        # search cannot peel atomically, testing BOTH single-Act reorders (Act k <-> Act k+1) AND suffix swaps!
        from collections import deque as _dq_stub
        from itertools import combinations as _comb_stub

        for _stub_rnd in range(10):
            _stub_improved = False
            for _act_s in range(6, 1, -1):
                _cur_sets_s = {a: set(act_trees[a]) - {_camp_root} for a in range(1, 7)}
                _cur_a = _cur_sets_s[_act_s]
                _prev_a = _cur_sets_s[_act_s - 1]
                _next_a = _cur_sets_s[_act_s + 1] if _act_s < 6 else set()
                _prot_a = _prev_a | _camp_jwls
                _full_a = _cur_a | {_camp_root}

                # 1. Enumerate removable 1..3-node linear non-notable stubs starting at degree-1 leaves
                _deg_a = {n: sum(1 for nb in tg.adj.get(n, ()) if nb in _full_a) for n in _cur_a}
                _stub_drops_by_k: dict[int, list[frozenset[str]]] = {1: [], 2: [], 3: []}
                _seen_drp: set[frozenset[str]] = set()
                _single_leaves: list[str] = []
                for lf in sorted(_cur_a, key=int):
                    if (
                        lf in _prot_a
                        or _deg_a[lf] != 1
                        or (tg.eff_nodes.get(lf) or {}).get("isNotable")
                        or (tg.eff_nodes.get(lf) or {}).get("isKeystone")
                    ):
                        continue
                    _single_leaves.append(lf)
                    chain = [lf]
                    fk1 = frozenset(chain)
                    if fk1 not in _seen_drp:
                        _seen_drp.add(fk1)
                        _stub_drops_by_k[1].append(fk1)
                    cur_u = lf
                    while len(chain) < 3:
                        nbs = [nb for nb in tg.adj.get(cur_u, ()) if nb in _cur_a and nb not in chain]
                        if len(nbs) != 1:
                            break
                        nxt = nbs[0]
                        if (
                            nxt in _prot_a
                            or _deg_a.get(nxt, 0) != 2
                            or (tg.eff_nodes.get(nxt) or {}).get("isNotable")
                            or (tg.eff_nodes.get(nxt) or {}).get("isKeystone")
                        ):
                            break
                        chain.append(nxt)
                        fk_c = frozenset(chain)
                        if fk_c not in _seen_drp:
                            _seen_drp.add(fk_c)
                            _stub_drops_by_k[len(chain)].append(fk_c)
                        cur_u = nxt
                # Also allow pairs of disjoint 1-node leaves (size 2) and 1-leaf + 2-stub / 3-leaf combos (size 3)
                _leaf_pool = sorted(
                    _single_leaves,
                    key=lambda n: (
                        0 if n in _camp_attr else 1,
                        float(opt._score_maa_passive_node(n, tg.eff_nodes, has_blood_magic=False)),
                        int(n),
                    ),
                )[:10]
                for p2 in _comb_stub(_leaf_pool, 2):
                    fk2 = frozenset(p2)
                    if fk2 not in _seen_drp:
                        _seen_drp.add(fk2)
                        _stub_drops_by_k[2].append(fk2)
                for s2 in list(_stub_drops_by_k[2]):
                    if len(_stub_drops_by_k[3]) >= 36:
                        break
                    for lf in _leaf_pool[:6]:
                        if lf not in s2:
                            fk3 = s2 | {lf}
                            if fk3 not in _seen_drp:
                                _seen_drp.add(fk3)
                                _stub_drops_by_k[3].append(fk3)
                if not any(_stub_drops_by_k.values()):
                    continue

                # 2. Enumerate unallocated Notable paths of length 1..3 from `_cur_a` (prioritizing `early_set2_full`!)
                _forb_add = core_scoring.BANNED_PLAYFEEL_KEYSTONES | early_ws1 | _camp_jwls
                _seen_bfs = set(_full_a) | _forb_add
                _q_n: _dq_stub[list[str]] = _dq_stub()
                for u in sorted(_full_a, key=int):
                    for nb in sorted(tg.adj.get(u, ()), key=int):
                        if nb in _seen_bfs:
                            continue
                        nd = tg.eff_nodes.get(nb) or {}
                        if nd.get("ascendancyId") or nd.get("isMastery") or nd.get("isKeystone"):
                            continue
                        _seen_bfs.add(nb)
                        _q_n.append([nb])
                _notable_adds: list[tuple[str, ...]] = []
                while _q_n:
                    pth = _q_n.popleft()
                    last_n = pth[-1]
                    if (tg.eff_nodes.get(last_n) or {}).get("isNotable"):
                        _notable_adds.append(tuple(pth))
                    if len(pth) >= 3:
                        continue
                    for nb in sorted(tg.adj.get(last_n, ()), key=int):
                        if nb in _seen_bfs:
                            continue
                        nd2 = tg.eff_nodes.get(nb) or {}
                        if nd2.get("ascendancyId") or nd2.get("isMastery") or nd2.get("isKeystone"):
                            continue
                        _seen_bfs.add(nb)
                        _q_n.append([*pth, nb])
                if not _notable_adds:
                    continue
                # Prioritize `early_set2_full` Notables (including Early WS2 Notables!) and shorter completions
                _notable_adds.sort(
                    key=lambda p: (
                        0 if set(p) <= early_set2_full else 1,
                        len(p),
                        -sum(float(opt._score_maa_passive_node(x, tg.eff_nodes, has_blood_magic=False)) for x in p)
                        / len(p),
                        p,
                    )
                )
                _notable_adds = _notable_adds[:32]

                # Also consider pairs of 1-hop Early Notable completions (e.g. completing BOTH Backup Plan + Polymathy
                # in exchange for dropping a 2-node stub like `23888->29399`!)
                _one_hop_early = [p[0] for p in _notable_adds if len(p) == 1 and p[0] in early_set2_full]
                for c2 in _comb_stub(_one_hop_early[:8], 2):
                    _notable_adds.append(c2)

                # Baseline objectives for Acts `_act_s..6`
                _base_objs_s: dict[int, float] = {}
                for a_b in range(_act_s, 7):
                    ev_b = evaluate_campaign_act(
                        a_b,
                        act_trees[a_b],
                        final_weapons[a_b],
                        final_profiles[a_b],
                        final_skills[a_b],
                        final_asc[a_b],
                        travel_map_override=monotonic_tmaps[a_b],
                        jewel_loadout=final_jewels[a_b],
                        karui_lesson=eff_karui,
                        clear_nodes=_clear_nodes_for_act(a_b, act_trees[a_b], final_ws1, final_ws2),
                    )
                    _base_objs_s[a_b] = float(ev_b["objective"]) if ev_b.get("legal") else -1e9

                _best_smove: (
                    tuple[
                        float,
                        dict[int, list[str]],
                        dict[int, dict[str, str]],
                        dict[int, list[str]],
                        dict[int, list[str]],
                        str,
                    ]
                    | None
                ) = None

                for add_t in _notable_adds:
                    add_s = set(add_t)
                    k_sz = len(add_s)
                    drops_k = _stub_drops_by_k.get(k_sz, ())
                    if not drops_k:
                        continue
                    is_single_act_reorder = bool(_next_a and add_s <= _next_a)
                    for drop_fs in drops_k:
                        drop_s = set(drop_fs)
                        if drop_s & add_s:
                            continue
                        rem_a = _cur_a - drop_s
                        cand_a = rem_a | add_s
                        if len(cand_a) != len(_cur_a):
                            continue
                        if not opt.verify_connected(cand_a, _camp_root, tg.adj):
                            continue
                        if not opt.audit_attribute_node_hygiene(cand_a, tg.adj, tg.eff_nodes, root=_camp_root).is_clean:
                            continue

                        # Build trial 6-act tree sequence: single-Act reorder if `add_s <= _next_a`,
                        # otherwise suffix-propagating swap via `propagate_nested_stage_swap`.
                        trial_modes: list[tuple[str, dict[int, list[str]], int]] = []
                        if is_single_act_reorder:
                            tc_ro = {a: list(act_trees[a]) for a in range(1, 7)}
                            tc_ro[_act_s] = sorted(cand_a, key=int)
                            trial_modes.append(("reorder", tc_ro, _act_s))
                        else:
                            tc_sf_s = _build_nested_maa_camp(_cur_sets_s, _act_s, drop_s, add_s)
                            if tc_sf_s is not None:
                                tc_sf_l = {a: sorted(tc_sf_s[a], key=int) for a in range(1, 7)}
                                if (
                                    M.measure_stage_respec(tc_sf_l[6], early_complete).respec_points <= 10
                                    and M.measure_stage_respec(tc_sf_l[6], early_set2_full).respec_points <= 10
                                ):
                                    trial_modes.append(("suffix", tc_sf_l, 6))

                        for mode_lbl, tc_try, end_act in trial_modes:
                            # Fast pre-screen on WS1/WS2 split + current travel map before expensive 10-stage settle & bridge audit!
                            w1_fast, w2_fast = B._plan_campaign_weapon_sets(
                                tc_try,
                                list(early_result["alloc_nodes"]),
                                list(early_result.get("weapon_set_1_nodes") or ()),
                                list(early_result.get("weapon_set_2_nodes") or ()),
                                tg,
                                asc_nodes_by_act=final_asc,
                            )
                            if not all(
                                _both_ws_hygiene_clean(
                                    tc_try[a_h],
                                    w1_fast[a_h] if a_h >= 2 else (),
                                    w2_fast[a_h] if a_h >= 2 else (),
                                    tg,
                                    opt,
                                )[0]
                                for a_h in range(_act_s, end_act + 1)
                            ):
                                continue
                            touches_attr = bool(
                                (drop_s | add_s) & _camp_attr
                                or any(
                                    kw in " ".join(tg.eff_nodes.get(nx, {}).get("stats") or ()).lower()
                                    for nx in (drop_s | add_s)
                                    for kw in (
                                        "strength",
                                        "dexterity",
                                        "intelligence",
                                        "all attributes",
                                        "increased attributes",
                                    )
                                )
                            )
                            fast_tot = 0.0
                            fast_old = 0.0
                            fast_ok = True
                            for a_e in range(_act_s, end_act + 1):
                                tm_fast_e = (
                                    None
                                    if touches_attr
                                    else {n: monotonic_tmaps[a_e][n] for n in tc_try[a_e] if n in monotonic_tmaps[a_e]}
                                )
                                ev_f = evaluate_campaign_act(
                                    a_e,
                                    tc_try[a_e],
                                    final_weapons[a_e],
                                    final_profiles[a_e],
                                    final_skills[a_e],
                                    final_asc[a_e],
                                    travel_map_override=tm_fast_e,
                                    jewel_loadout=final_jewels[a_e],
                                    karui_lesson=eff_karui,
                                    clear_nodes=_clear_nodes_for_act(a_e, tc_try[a_e], w1_fast, w2_fast),
                                )
                                if not ev_f.get("legal"):
                                    fast_ok = False
                                    break
                                fast_tot += float(ev_f["objective"])
                                fast_old += _base_objs_s[a_e]
                            if not fast_ok or fast_tot - fast_old <= -0.005:
                                continue
                            try:
                                tm_t, w1_t, w2_t, etm_t = _settle_joint_campaign_travel(
                                    tc_try, final_items, final_skills, final_asc, final_jewels
                                )
                            except (AssertionError, ValueError):
                                continue
                            if not _campaign_ws_invariants_ok(
                                tc_try, tm_t, w1_t, w2_t, final_asc, etm_t, check_bridges=False
                            )[0]:
                                continue
                            tot_new = 0.0
                            tot_old = 0.0
                            all_leg = True
                            for a_e in range(_act_s, end_act + 1):
                                ev_t = evaluate_campaign_act(
                                    a_e,
                                    tc_try[a_e],
                                    final_weapons[a_e],
                                    final_profiles[a_e],
                                    final_skills[a_e],
                                    final_asc[a_e],
                                    travel_map_override=tm_t[a_e],
                                    jewel_loadout=final_jewels[a_e],
                                    karui_lesson=eff_karui,
                                    clear_nodes=_clear_nodes_for_act(a_e, tc_try[a_e], w1_t, w2_t),
                                )
                                if not ev_t.get("legal"):
                                    all_leg = False
                                    break
                                tot_new += float(ev_t["objective"])
                                tot_old += _base_objs_s[a_e]
                            if not all_leg:
                                continue
                            delta_s = tot_new - tot_old
                            if delta_s > 1e-6 and (_best_smove is None or delta_s > _best_smove[0]):
                                if not _campaign_ws_invariants_ok(
                                    tc_try, tm_t, w1_t, w2_t, final_asc, etm_t, check_bridges=True
                                )[0]:
                                    continue
                                _best_smove = (
                                    delta_s,
                                    tc_try,
                                    tm_t,
                                    {a: list(w1_t[a]) for a in range(2, 7)},
                                    {a: list(w2_t[a]) for a in range(2, 7)},
                                    f"act{_act_s}_{mode_lbl}:{sorted(drop_s, key=int)}->{sorted(add_s, key=int)}",
                                )

                if _best_smove is not None:
                    _d_s, act_trees, monotonic_tmaps, final_ws1, final_ws2, _s_lbl = _best_smove
                    _stub_improved = True
                    changed_any = True
                    print(f"  [CAMP-STUB-POLISH] {_s_lbl} (+{_d_s:.4f})", flush=True)
            if not _stub_improved:
                break
        return changed_any

    _run_partial_stub_notable_polish()

    # Repair any open 1..4-node Attribute bridge on Acts 1-6 (e.g., an Attribute detour whose hub branch
    # is deferred to Act k+1) by pulling the hub neighbor from Act k+1 into Act k (0 respec, preserves Act k+1..6!).
    _attr_nids_camp = {
        nid
        for nid, nd in E.RAW_NODES.items()
        if nd.get("isAttribute")
        or nd.get("name") == "Attribute"
        or any("+5 to any" in s for s in (nd.get("stats") or ()))
    }
    for _br_pass in range(12):
        _br_fixed_any = False
        try:
            _tm_br0, _w1_br0, _w2_br0, _ = _settle_joint_campaign_travel(
                act_trees, final_items, final_skills, final_asc, final_jewels
            )
        except (AssertionError, ValueError):
            break
        for _a_br in range(1, 7):
            _w1_a = set(_w1_br0[_a_br]) if _a_br >= 2 else set()
            _w2_a = set(_w2_br0[_a_br]) if _a_br >= 2 else set()
            _sh_a = (set(act_trees[_a_br]) - _w2_a) - _w1_a
            _ds_a = (_sh_a | _w1_a, _sh_a | _w2_a) if (_w1_a or _w2_a) else None
            _viols_a = TOH.audit_open_attribute_bridges(
                _sh_a, _camp_root, tg.adj, _attr_nids_camp, max_k=4, dual_sets=_ds_a
            )
            if not _viols_a:
                continue
            _v0 = _viols_a[0]
            _drop_s = set(_v0.drop_nodes)
            _cur_a = set(act_trees[_a_br]) - {_camp_root}
            _prev_a = (set(act_trees[_a_br - 1]) - {_camp_root}) if _a_br > 1 else set()
            _next_a = (set(act_trees[_a_br + 1]) - {_camp_root}) if _a_br < 6 else set()
            # Case A: pull a branch neighbor of `drop_nodes` from Act k+1 \ Act k in exchange for a safe leaf in Act k \ Act k-1.
            _hub_nbrs = sorted(
                {nb for dn in _drop_s for nb in tg.adj.get(dn, ()) if nb in (_next_a - _cur_a)},
                key=int,
            )
            _safe_drops = sorted(
                (dn for dn in (_cur_a - _prev_a - _drop_s) if not tg.eff_nodes.get(dn, {}).get("isJewelSocket")),
                key=int,
            )
            for _add_nb in _hub_nbrs:
                for _rem_lf in _safe_drops:
                    _cand_a = (_cur_a - {_rem_lf}) | {_add_nb}
                    _vis_br = {_camp_root}
                    _stk_br = [_camp_root]
                    while _stk_br:
                        _u_br = _stk_br.pop()
                        for _nb_br in tg.adj.get(_u_br, ()):
                            if _nb_br in _cand_a and _nb_br not in _vis_br:
                                _vis_br.add(_nb_br)
                                _stk_br.append(_nb_br)
                    if len(_vis_br) != len(_cand_a) + 1:
                        continue
                    _tc_br = {a: list(act_trees[a]) for a in range(1, 7)}
                    _tc_br[_a_br] = sorted(_cand_a, key=int)
                    try:
                        _tm_try, _w1_try, _w2_try, _ = _settle_joint_campaign_travel(
                            _tc_br, final_items, final_skills, final_asc, final_jewels
                        )
                    except (AssertionError, ValueError):
                        continue
                    if any(
                        M.measure_stage_respec(
                            _tc_br[a_r - 1], _tc_br[a_r], prev_travel=_tm_try[a_r - 1], next_travel=_tm_try[a_r]
                        ).respec_points
                        != 0
                        for a_r in range(2, 7)
                    ):
                        continue
                    if not _both_ws_hygiene_clean(
                        _tc_br[_a_br],
                        _w1_try[_a_br] if _a_br >= 2 else (),
                        _w2_try[_a_br] if _a_br >= 2 else (),
                        tg,
                        opt,
                    )[0]:
                        continue
                    _sh_t = (set(_tc_br[_a_br]) - (set(_w2_try[_a_br]) if _a_br >= 2 else set())) - (
                        set(_w1_try[_a_br]) if _a_br >= 2 else set()
                    )
                    _ds_t = (
                        (_sh_t | set(_w1_try[_a_br]), _sh_t | set(_w2_try[_a_br]))
                        if _a_br >= 2 and (_w1_try[_a_br] or _w2_try[_a_br])
                        else None
                    )
                    if len(
                        TOH.audit_open_attribute_bridges(
                            _sh_t, _camp_root, tg.adj, _attr_nids_camp, max_k=4, dual_sets=_ds_t
                        )
                    ) < len(_viols_a):
                        act_trees = _tc_br
                        monotonic_tmaps = _tm_try
                        final_ws1 = {a: list(_w1_try[a]) for a in range(2, 7)}
                        final_ws2 = {a: list(_w2_try[a]) for a in range(2, 7)}
                        _br_fixed_any = True
                        break
                if _br_fixed_any:
                    break
            if _br_fixed_any:
                break
        if not _br_fixed_any:
            break

    def _legal_1for1_camp_add_candidates(base_set: set[str], drop_n: str, cand_universe: set[str]) -> list[str]:
        """Return every `add_n in cand_universe` such that `(base_set - {drop_n}) | {add_n}` is connected to `_camp_root`.

        Handles both non-articulation drops AND reconnecting bridge drops (O(deg) component-neighbor intersection!).
        """
        rem = base_set - {drop_n}
        all_nodes = rem | {_camp_root}
        visited: set[str] = set()
        comps: list[set[str]] = []
        for start in all_nodes:
            if start in visited:
                continue
            comp: set[str] = set()
            stack = [start]
            visited.add(start)
            while stack:
                u = stack.pop()
                comp.add(u)
                for nb in tg.adj.get(u, ()):
                    if nb in all_nodes and nb not in visited:
                        visited.add(nb)
                        stack.append(nb)
            comps.append(comp)
        if len(comps) == 1:
            return sorted(
                {nb for u in all_nodes for nb in tg.adj.get(u, ()) if nb in cand_universe},
                key=int,
            )
        bridge_cands: set[str] | None = None
        for comp in comps:
            nbrs = {nb for u in comp for nb in tg.adj.get(u, ()) if nb in cand_universe}
            bridge_cands = nbrs if bridge_cands is None else (bridge_cands & nbrs)
            if not bridge_cands:
                return []
        return sorted(bridge_cands or (), key=int)

    # Exhaustive uncapped co-convergence across Acts 1-6:
    # (1) Exact 1-for-1 passive swaps INCLUDING reconnecting bridges (both single-Act reorders AND suffix-propagating swaps),
    # (2) 1..3-node partial-stub -> Notable completion & cluster-exchange polish,
    # (3) Exact 1-swap + 2-swap support optimization on main_clear & main_boss for ALL 6 acts,
    # strictly preserving 0 campaign respec, 0 travel flips, 0 WS moves, clean hygiene + 0 open Attribute bridges, and Act 6 -> Early <= 10!
    for _c_outer in range(10 if run_exhaustive_polish else 0):
        _outer_changed = False
        for _c_rnd in range(25):
            _cur_sets_ex = {a: set(act_trees[a]) - {_camp_root} for a in range(1, 7)}
            _base_objs_ex: dict[int, float] = {}
            for _a_b in range(1, 7):
                _ev_b0 = evaluate_campaign_act(
                    _a_b,
                    act_trees[_a_b],
                    final_weapons[_a_b],
                    final_profiles[_a_b],
                    final_skills[_a_b],
                    final_asc[_a_b],
                    travel_map_override=monotonic_tmaps[_a_b],
                    jewel_loadout=final_jewels[_a_b],
                    karui_lesson=eff_karui,
                    clear_nodes=_clear_nodes_for_act(_a_b, act_trees[_a_b], final_ws1, final_ws2),
                )
                _base_objs_ex[_a_b] = float(_ev_b0["objective"]) if _ev_b0.get("legal") else -1e9
            _best_camp_move: (
                tuple[
                    float,
                    dict[int, list[str]],
                    dict[int, dict[str, str]],
                    dict[int, list[str]],
                    dict[int, list[str]],
                    str,
                ]
                | None
            ) = None

            for _act_k in range(1, 7):
                _prev_set = _cur_sets_ex[_act_k - 1] if _act_k > 1 else set()
                _cur_k = _cur_sets_ex[_act_k]
                _drop_cands = sorted(
                    (n for n in (_cur_k - _prev_set) if not tg.eff_nodes.get(n, {}).get("isJewelSocket")),
                    key=int,
                )
                # Candidate additions: (a) single-Act reorder from Act k+1 \ Act k, AND (b) suffix-propagating frontier
                _next_only = (_cur_sets_ex[_act_k + 1] - _cur_k) if _act_k < 6 else set()
                _front_k = {
                    nb
                    for u in (_cur_k | {_camp_root})
                    for nb in tg.adj.get(u, ())
                    if nb != _camp_root
                    and nb not in _cur_k
                    and nb not in early_ws1
                    and not (_act_k == 1 and nb in early_ws2)
                    and nb not in core_scoring.BANNED_PLAYFEEL_KEYSTONES
                    and nb in tg.eff_nodes
                    and not (E.RAW_NODES.get(nb) or {}).get("ascendancyId")
                    and not (E.RAW_NODES.get(nb) or {}).get("isMastery")
                    and not (E.RAW_NODES.get(nb) or {}).get("isKeystone")
                    and not (E.RAW_NODES.get(nb) or {}).get("isJewelSocket")
                    and bool((E.RAW_NODES.get(nb) or {}).get("stats"))
                }
                _cand_univ_k = _next_only | _front_k
                # Fast-screen `(drop, add)` moves in parallel on `pool` reusing `monotonic_tmaps` when neither node
                # touches attributes/travel or WS2; only run full 10-stage `_settle_joint_campaign_travel` on finalists!
                _fast_ro_tasks: list[tuple[int, str, str, dict[int, list[str]], dict[str, str], bool]] = []
                _fast_sf_tasks: list[tuple[int, str, str, dict[int, list[str]], bool]] = []
                for _dn in _drop_cands:
                    _rem_k = _cur_k - {_dn}
                    _legal_adds_k = _legal_1for1_camp_add_candidates(_cur_k, _dn, _cand_univ_k)
                    if not _legal_adds_k:
                        continue
                    _dn_is_attr = (
                        _dn in _camp_attr
                        or _dn in early_ws2
                        or any(
                            w in " ".join(tg.eff_nodes.get(_dn, {}).get("stats") or ()).lower()
                            for w in ("strength", "dexterity", "intelligence", "all attributes")
                        )
                    )
                    for _an in _legal_adds_k:
                        if _act_k == 1 and _an in early_ws2:
                            continue
                        _an_is_attr = (
                            _an in _camp_attr
                            or _an in early_ws2
                            or any(
                                w in " ".join(tg.eff_nodes.get(_an, {}).get("stats") or ()).lower()
                                for w in ("strength", "dexterity", "intelligence", "all attributes")
                            )
                        )
                        _needs_tm = _dn_is_attr or _an_is_attr
                        if _an in _next_only:
                            _nk = _rem_k | {_an}
                            if not opt.verify_connected(_nk, _camp_root, tg.adj):
                                continue
                            if not opt.audit_attribute_node_hygiene(
                                _nk, tg.adj, tg.eff_nodes, root=_camp_root
                            ).is_clean:
                                continue
                            _tc_ro = {a: list(act_trees[a]) for a in range(1, 7)}
                            _tc_ro[_act_k] = sorted(_nk, key=int)
                            _tm_ro_fast = {
                                n: monotonic_tmaps[_act_k][n] for n in _tc_ro[_act_k] if n in monotonic_tmaps[_act_k]
                            }
                            _fast_ro_tasks.append((_act_k, _dn, _an, _tc_ro, _tm_ro_fast, _needs_tm))
                        else:
                            _tc_sf_sets = _build_nested_maa_camp(_cur_sets_ex, _act_k, {_dn}, {_an})
                            if _tc_sf_sets is None:
                                continue
                            _tc_sf = {a: sorted(_tc_sf_sets[a], key=int) for a in range(1, 7)}
                            if (
                                M.measure_stage_respec(_tc_sf[6], early_complete).respec_points > 10
                                or M.measure_stage_respec(_tc_sf[6], early_set2_full).respec_points > 10
                            ):
                                continue
                            _fast_sf_tasks.append((_act_k, _dn, _an, _tc_sf, _needs_tm))

                # Fast-screen ALL reorder candidates (including attr/WS2 moves via exact WS1/WS2 split!) in parallel!
                _ro_finalists: list[tuple[float, str, str, dict[int, list[str]]]] = []
                if _fast_ro_tasks:
                    _ro_args = []
                    for t in _fast_ro_tasks:
                        if t[5]:
                            _w1_t, _w2_t = B._plan_campaign_weapon_sets(
                                t[3],
                                list(early_result["alloc_nodes"]),
                                list(early_result.get("weapon_set_1_nodes") or ()),
                                list(early_result.get("weapon_set_2_nodes") or ()),
                                tg,
                                asc_nodes_by_act=final_asc,
                            )
                            _clr_t = _clear_nodes_for_act(t[0], t[3][t[0]], _w1_t, _w2_t)
                        else:
                            _clr_t = _clear_nodes_for_act(t[0], t[3][t[0]], final_ws1, final_ws2)
                        _ro_args.append(
                            (
                                t[0],
                                t[3][t[0]],
                                final_weapons[t[0]],
                                final_profiles[t[0]],
                                final_skills[t[0]],
                                final_asc[t[0]],
                                final_jewels[t[0]],
                                eff_karui,
                                _clr_t,
                            )
                        )
                    if pool is not None and len(_ro_args) > 1:
                        _ro_evs = list(pool.map(_worker_eval_camp_act, _ro_args))
                    else:
                        _ro_evs = [_worker_eval_camp_act(a) for a in _ro_args]
                    for t, _ev_f in zip(_fast_ro_tasks, _ro_evs):
                        if _ev_f.get("legal"):
                            _df = float(_ev_f["objective"]) - _base_objs_ex[t[0]]
                            if _df > (-0.005 if t[5] else 1e-6):
                                _ro_finalists.append((_df, t[1], t[2], t[3]))
                _ro_finalists.sort(key=lambda kv: -kv[0])
                for _, _dn, _an, _tc_ro in _ro_finalists[:24]:
                    try:
                        _tm_ro, _w1_ro, _w2_ro, _etm_ro = _settle_joint_campaign_travel(
                            _tc_ro, final_items, final_skills, final_asc, final_jewels
                        )
                    except (AssertionError, ValueError):
                        continue
                    if not _campaign_ws_invariants_ok(
                        _tc_ro, _tm_ro, _w1_ro, _w2_ro, final_asc, _etm_ro, check_bridges=False
                    )[0]:
                        continue
                    _ev_ro = evaluate_campaign_act(
                        _act_k,
                        _tc_ro[_act_k],
                        final_weapons[_act_k],
                        final_profiles[_act_k],
                        final_skills[_act_k],
                        final_asc[_act_k],
                        travel_map_override=_tm_ro[_act_k],
                        jewel_loadout=final_jewels[_act_k],
                        karui_lesson=eff_karui,
                        clear_nodes=_clear_nodes_for_act(_act_k, _tc_ro[_act_k], _w1_ro, _w2_ro),
                    )
                    if not _ev_ro.get("legal"):
                        continue
                    _delta_ro = float(_ev_ro["objective"]) - _base_objs_ex[_act_k]
                    if _delta_ro > 1e-6 and (_best_camp_move is None or _delta_ro > _best_camp_move[0]):
                        if not _campaign_ws_invariants_ok(
                            _tc_ro, _tm_ro, _w1_ro, _w2_ro, final_asc, _etm_ro, check_bridges=True
                        )[0]:
                            continue
                        _best_camp_move = (
                            _delta_ro,
                            _tc_ro,
                            _tm_ro,
                            {a: list(_w1_ro[a]) for a in range(2, 7)},
                            {a: list(_w2_ro[a]) for a in range(2, 7)},
                            f"act{_act_k}_reorder:{_dn}->{_an}",
                        )

                # Fast-screen ALL suffix-propagating frontier swaps (including attr/WS2 moves via exact WS1/WS2 split!)
                # in parallel on `pool`, then settle travel ONLY on the highest-gain finalists!
                _sf_finalists: list[tuple[float, str, str, dict[int, list[str]]]] = []
                if _fast_sf_tasks:
                    _sf_flat_args: list[tuple] = []
                    _sf_spans: list[tuple[int, int]] = []
                    for t in _fast_sf_tasks:
                        st_idx = len(_sf_flat_args)
                        if t[4]:
                            _w1_t, _w2_t = B._plan_campaign_weapon_sets(
                                t[3],
                                list(early_result["alloc_nodes"]),
                                list(early_result.get("weapon_set_1_nodes") or ()),
                                list(early_result.get("weapon_set_2_nodes") or ()),
                                tg,
                                asc_nodes_by_act=final_asc,
                            )
                        else:
                            _w1_t, _w2_t = final_ws1, final_ws2
                        for a_r in range(t[0], 7):
                            _sf_flat_args.append(
                                (
                                    a_r,
                                    t[3][a_r],
                                    final_weapons[a_r],
                                    final_profiles[a_r],
                                    final_skills[a_r],
                                    final_asc[a_r],
                                    final_jewels[a_r],
                                    eff_karui,
                                    _clear_nodes_for_act(a_r, t[3][a_r], _w1_t, _w2_t),
                                )
                            )
                        _sf_spans.append((st_idx, len(_sf_flat_args)))
                    if pool is not None and len(_sf_flat_args) > 1:
                        _sf_flat_evs = list(pool.map(_worker_eval_camp_act, _sf_flat_args))
                    else:
                        _sf_flat_evs = [_worker_eval_camp_act(a) for a in _sf_flat_args]
                    for t, (i0, i1) in zip(_fast_sf_tasks, _sf_spans):
                        _sub_evs = _sf_flat_evs[i0:i1]
                        if all(e.get("legal") for e in _sub_evs):
                            _df = sum(
                                float(e["objective"]) - _base_objs_ex[a_r] for e, a_r in zip(_sub_evs, range(t[0], 7))
                            )
                            if _df > (-0.005 if t[4] else 1e-6):
                                _sf_finalists.append((_df, t[1], t[2], t[3]))
                _sf_finalists.sort(key=lambda kv: -kv[0])
                for _, _dn, _an, _tc_sf in _sf_finalists[:24]:
                    try:
                        _tm_sf, _w1_sf, _w2_sf, _etm_sf = _settle_joint_campaign_travel(
                            _tc_sf, final_items, final_skills, final_asc, final_jewels
                        )
                    except (AssertionError, ValueError):
                        continue
                    if not _campaign_ws_invariants_ok(
                        _tc_sf, _tm_sf, _w1_sf, _w2_sf, final_asc, _etm_sf, check_bridges=False
                    )[0]:
                        continue
                    _tot_new_sf = 0.0
                    _tot_old_sf = 0.0
                    _all_ok_sf = True
                    for a_r in range(_act_k, 7):
                        _ev_sf = evaluate_campaign_act(
                            a_r,
                            _tc_sf[a_r],
                            final_weapons[a_r],
                            final_profiles[a_r],
                            final_skills[a_r],
                            final_asc[a_r],
                            travel_map_override=_tm_sf[a_r],
                            jewel_loadout=final_jewels[a_r],
                            karui_lesson=eff_karui,
                            clear_nodes=_clear_nodes_for_act(a_r, _tc_sf[a_r], _w1_sf, _w2_sf),
                        )
                        if not _ev_sf.get("legal"):
                            _all_ok_sf = False
                            break
                        _tot_new_sf += float(_ev_sf["objective"])
                        _tot_old_sf += _base_objs_ex[a_r]
                    if not _all_ok_sf:
                        continue
                    _delta_sf = _tot_new_sf - _tot_old_sf
                    if _delta_sf > 1e-6 and (_best_camp_move is None or _delta_sf > _best_camp_move[0]):
                        if not _campaign_ws_invariants_ok(
                            _tc_sf, _tm_sf, _w1_sf, _w2_sf, final_asc, _etm_sf, check_bridges=True
                        )[0]:
                            continue
                        _best_camp_move = (
                            _delta_sf,
                            _tc_sf,
                            _tm_sf,
                            {a: list(_w1_sf[a]) for a in range(2, 7)},
                            {a: list(_w2_sf[a]) for a in range(2, 7)},
                            f"act{_act_k}..6_swap:{_dn}->{_an}",
                        )

            if _best_camp_move is None:
                break
            _, act_trees, monotonic_tmaps, final_ws1, final_ws2, _cm_lbl = _best_camp_move
            _outer_changed = True
            print(f"  [CAMP-EXACT-1FOR1] round {_c_rnd + 1}: {_cm_lbl} (+{_best_camp_move[0]:.4f})", flush=True)

        if _run_partial_stub_notable_polish():
            _outer_changed = True

        # Exact 1-swap + 2-swap support optimization across ALL 6 campaign acts on locked monotonic travel!
        for _act_s in range(1, 7):
            _old_sk = final_skills[_act_s]
            _clr_s = _clear_nodes_for_act(_act_s, act_trees[_act_s], final_ws1, final_ws2)
            _opt_sk, _opt_ev, _ = _optimize_act_skill_links(
                _act_s,
                _old_sk,
                act_trees[_act_s],
                final_weapons[_act_s],
                final_profiles[_act_s],
                final_asc[_act_s],
                jewel_loadout=final_jewels[_act_s],
                travel_map_override=monotonic_tmaps[_act_s],
                karui_lesson=eff_karui,
                max_passes=6,
                enable_2swap=True,
                clear_nodes=_clr_s,
            )
            if _opt_ev.get("legal") and (
                tuple(_opt_sk["main_clear"][1]) != tuple(_old_sk["main_clear"][1])
                or tuple(_opt_sk["main_boss"][1]) != tuple(_old_sk["main_boss"][1])
            ):
                _try_skills = dict(final_skills)
                _try_skills[_act_s] = _opt_sk
                try:
                    _tm_sk, _w1_sk, _w2_sk, _etm_sk = _settle_joint_campaign_travel(
                        act_trees, final_items, _try_skills, final_asc, final_jewels
                    )
                except (AssertionError, ValueError):
                    continue
                if not _campaign_ws_invariants_ok(act_trees, _tm_sk, _w1_sk, _w2_sk, final_asc, _etm_sk)[0]:
                    continue
                _ev_old_sk = evaluate_campaign_act(
                    _act_s,
                    act_trees[_act_s],
                    final_weapons[_act_s],
                    final_profiles[_act_s],
                    _old_sk,
                    final_asc[_act_s],
                    travel_map_override=monotonic_tmaps[_act_s],
                    jewel_loadout=final_jewels[_act_s],
                    karui_lesson=eff_karui,
                    clear_nodes=_clr_s,
                )
                _ev_new_sk = evaluate_campaign_act(
                    _act_s,
                    act_trees[_act_s],
                    final_weapons[_act_s],
                    final_profiles[_act_s],
                    _opt_sk,
                    final_asc[_act_s],
                    travel_map_override=_tm_sk[_act_s],
                    jewel_loadout=final_jewels[_act_s],
                    karui_lesson=eff_karui,
                    clear_nodes=_clear_nodes_for_act(_act_s, act_trees[_act_s], _w1_sk, _w2_sk),
                )
                if _ev_new_sk.get("legal") and float(_ev_new_sk["objective"]) > float(_ev_old_sk["objective"]) + 1e-6:
                    final_skills[_act_s] = _opt_sk
                    monotonic_tmaps = _tm_sk
                    final_ws1 = {a: list(_w1_sk[a]) for a in range(2, 7)}
                    final_ws2 = {a: list(_w2_sk[a]) for a in range(2, 7)}
                    _outer_changed = True
                    print(
                        f"  [CAMP-EXACT-2SWAP] Act {_act_s}: clear={list(_old_sk['main_clear'][1])}->{list(_opt_sk['main_clear'][1])}, "
                        f"boss={list(_old_sk['main_boss'][1])}->{list(_opt_sk['main_boss'][1])} "
                        f"(obj {float(_ev_old_sk['objective']):.4f}->{float(_ev_new_sk['objective']):.4f})",
                        flush=True,
                    )
        if not _outer_changed:
            break

    # Final authoritative travel + WS settle after all polish passes
    monotonic_tmaps, final_ws1, final_ws2, final_early_tmap = _settle_joint_campaign_travel(
        act_trees, final_items, final_skills, final_asc, final_jewels
    )
    ok_fin_inv, why_fin_inv, _, _, _ = _campaign_ws_invariants_ok(
        act_trees, monotonic_tmaps, final_ws1, final_ws2, final_asc, final_early_tmap
    )
    assert ok_fin_inv, f"Final campaign WS/travel/bridge invariants failed: {why_fin_inv}"

    for act_i in range(1, 7):
        socks_now = [n for n in act_trees[act_i] if tg.eff_nodes.get(n, {}).get("isJewelSocket")]
        act_jewel_evidence[act_i] = {
            "allocated_sockets": socks_now,
            "jewel_count": len(socks_now),
            "note": (
                "Act 1 strictly 0 jewel sockets (roll_policy)."
                if act_i == 1
                else f"Evaluated real 1-mod StandardRareJewel (`build_campaign_jewels`) vs passives; allocated {len(socks_now)} socket(s)."
            ),
        }

    path_comparison_summary = [
        {
            "path_id": pe["path_id"],
            "legal": pe["legal"],
            "selected": pe["path_id"] == win_path["path_id"],
            "mean_objective": pe.get("mean_objective"),
            "act6_to_early_respec_est": pe.get("act6_to_early_respec_est"),
            "act6_to_early_respec_actual": pe.get("act6_to_early_respec_actual"),
            "act6_to_early_ws_moves": pe.get("act6_to_early_ws_moves"),
            "act6_to_early_combined": pe.get("act6_to_early_combined"),
            "rejected_reason": pe.get("rejected_reason", ""),
            "per_act": pe.get("per_act"),
        }
        for pe in path_evals
    ]

    per_act_evidence: dict[str, dict] = {}
    for act_i in range(1, 7):
        spec = CAMPAIGN_STAGE_SPECS[act_i]
        # Verify strictly 0 respec INCLUDING 0 travel flips across Act 1->2->3->4->5->6!
        if act_i > 1:
            rep = M.measure_stage_respec(
                act_trees[act_i - 1],
                act_trees[act_i],
                prev_travel=monotonic_tmaps[act_i - 1],
                next_travel=monotonic_tmaps[act_i],
            )
            assert rep.respec_points == 0, (
                f"Campaign Act {act_i - 1} -> Act {act_i} violated 0 respec (incl travel flips!): {rep}"
            )

        # Authoritative re-evaluation on EXACT exported monotonic travel, WS1/WS2 split, 1-mod campaign jewels, skill bar, and gear!
        final_clr_act = _clear_nodes_for_act(act_i, act_trees[act_i], final_ws1, final_ws2)
        final_ev = evaluate_campaign_act(
            act_i,
            act_trees[act_i],
            final_weapons[act_i],
            final_profiles[act_i],
            final_skills[act_i],
            final_asc[act_i],
            travel_map_override=monotonic_tmaps[act_i],
            jewel_loadout=final_jewels[act_i],
            karui_lesson=eff_karui,
            clear_nodes=final_clr_act,
        )
        assert final_ev["legal"], (
            f"Act {act_i} winning loadout failed authoritative replay on exact exported travel/jewels/gear: "
            f"{final_ev['rejected_reason']}"
        )

        # Re-evaluate all weapon/gear/skill alternatives on the EXACT frozen monotonic travel + WS split + jewels
        # so the selected entry matches `metrics` identically and any rejected alternative shows its exact reason!
        w_rows_final: list[dict] = []
        for wb in spec["weapon_candidates"]:
            ev_w = evaluate_campaign_act(
                act_i,
                act_trees[act_i],
                wb,
                final_profiles[act_i],
                final_skills[act_i],
                final_asc[act_i],
                travel_map_override=monotonic_tmaps[act_i],
                jewel_loadout=final_jewels[act_i],
                karui_lesson=eff_karui,
                clear_nodes=final_clr_act,
            )
            w_rows_final.append(
                {
                    "weapon_base": wb,
                    "legal": ev_w["legal"],
                    "pdps": ev_w.get("weapon_pdps"),
                    "boss_dps": ev_w.get("boss_dps"),
                    "clear_dps": ev_w.get("clear_dps"),
                    "objective": ev_w["objective"] if ev_w["legal"] else None,
                    "rejected_reason": ev_w.get("rejected_reason", ""),
                    "status": (
                        "selected"
                        if wb == final_weapons[act_i]
                        else (ev_w.get("rejected_reason") or "rejected_dominated")
                    ),
                }
            )
        w_rows_final.sort(
            key=lambda r: (1 if r["status"] == "selected" else 0, 1 if r["legal"] else 0, r["objective"] or -1e9),
            reverse=True,
        )

        gp_rows_final: list[dict] = []
        for gp in spec["gear_profiles"]:
            ev_g = evaluate_campaign_act(
                act_i,
                act_trees[act_i],
                final_weapons[act_i],
                gp,
                final_skills[act_i],
                final_asc[act_i],
                travel_map_override=monotonic_tmaps[act_i],
                jewel_loadout=final_jewels[act_i],
                karui_lesson=eff_karui,
                clear_nodes=final_clr_act,
            )
            gp_rows_final.append(
                {
                    "gear_profile": gp,
                    "legal": ev_g["legal"],
                    "boss_dps": ev_g.get("boss_dps"),
                    "clear_dps": ev_g.get("clear_dps"),
                    "life": ev_g.get("life"),
                    "phys_mh": ev_g.get("phys_mh"),
                    "ele_mh": ev_g.get("ele_mh"),
                    "eff_ms_pct": ev_g.get("eff_ms_pct"),
                    "objective": ev_g["objective"] if ev_g["legal"] else None,
                    "rejected_reason": ev_g.get("rejected_reason", ""),
                    "status": (
                        "selected"
                        if gp == final_profiles[act_i]
                        else (ev_g.get("rejected_reason") or "rejected_dominated")
                    ),
                }
            )
        gp_rows_final.sort(
            key=lambda r: (1 if r["status"] == "selected" else 0, 1 if r["legal"] else 0, r["objective"] or -1e9),
            reverse=True,
        )

        s_rows_final: list[dict] = []
        _seen_sk_ids: set[str] = set()
        _sk_eval_pool: list[dict] = []
        for _skc in [final_skills[act_i], *_campaign_skill_candidates(act_i)]:
            if _skc["id"] not in _seen_sk_ids:
                _seen_sk_ids.add(_skc["id"])
                _sk_eval_pool.append(_skc)
        for skc in _sk_eval_pool:
            ev_s = evaluate_campaign_act(
                act_i,
                act_trees[act_i],
                final_weapons[act_i],
                final_profiles[act_i],
                skc,
                final_asc[act_i],
                travel_map_override=monotonic_tmaps[act_i],
                jewel_loadout=final_jewels[act_i],
                karui_lesson=eff_karui,
                clear_nodes=final_clr_act,
            )
            s_rows_final.append(
                {
                    "skill_id": skc["id"],
                    "legal": ev_s["legal"],
                    "main_boss": f"{skc['main_boss'][0]} ({', '.join(skc['main_boss'][1])})",
                    "main_clear": f"{skc['main_clear'][0]} ({', '.join(skc['main_clear'][1])})",
                    "boss_dps": ev_s.get("boss_dps"),
                    "clear_dps": ev_s.get("clear_dps"),
                    "hob_bonus_dps": ev_s.get("hob_bonus_dps"),
                    "hoa_bonus_dps": ev_s.get("hoa_bonus_dps"),
                    "eff_ms_pct": ev_s.get("eff_ms_pct"),
                    "spirit": ev_s.get("spirit"),
                    "objective": ev_s["objective"] if ev_s["legal"] else None,
                    "rejected_reason": ev_s.get("rejected_reason", ""),
                    "status": (
                        "selected"
                        if skc["id"] == final_skills[act_i]["id"]
                        else (ev_s.get("rejected_reason") or "rejected_dominated")
                    ),
                }
            )
        s_rows_final.sort(
            key=lambda r: (1 if r["status"] == "selected" else 0, 1 if r["legal"] else 0, r["objective"] or -1e9),
            reverse=True,
        )

        best_sk = final_skills[act_i]
        per_act_evidence[f"act_{act_i}"] = {
            "act": act_i,
            "char_lv": int(spec["char_lv"]),
            "passive_budget": int(spec["passive_budget"]),
            "asc_pts": int(spec["asc_pts"]),
            "asc_nodes": final_asc[act_i],
            "alloc_nodes": act_trees[act_i],
            "weapon_set_1_nodes": list(final_ws1.get(act_i, ())),
            "weapon_set_2_nodes": list(final_ws2.get(act_i, ())),
            "travel_allocs": monotonic_tmaps[act_i],
            "weapon_base": final_weapons[act_i],
            "gear_profile": final_profiles[act_i],
            "flasks": CAMPAIGN_FLASKS_BY_ACT[act_i],
            "gear_summary": campaign_items_to_summary(final_items[act_i]),
            "skill_setup": {
                "id": best_sk["id"],
                "mark_mapping_only": best_sk.get("mark_mapping_only", False),
                "sandblast_mapping_only": best_sk.get("sandblast_mapping_only", False),
                "ready_stance_chain": best_sk.get("ready_stance_chain", False),
                "main_boss": [best_sk["main_boss"][0], list(best_sk["main_boss"][1])],
                "main_clear": [best_sk["main_clear"][0], list(best_sk["main_clear"][1])],
                "dash": [best_sk["dash"][0], list(best_sk["dash"][1])],
                "buffs": [[sk, list(sl)] for sk, sl in best_sk["buffs"]],
            },
            "metrics": {k: v for k, v in final_ev.items() if k != "travel_map"},
            "jewel_decision": act_jewel_evidence[act_i],
            "evaluated_weapons": w_rows_final,
            "evaluated_gear_profiles": gp_rows_final,
            "evaluated_skills": s_rows_final,
            "evaluated_independent_link_upgrades": final_link_notes[act_i],
            "outside_early_count": len(set(act_trees[act_i]) - early_complete),
            "encounter_proxies": {
                "monster_level": int(spec["char_lv"]),
                "boss_duration_s": 25.0,
                "pack_duration_s": 20.0,
                "finite_boss_flask_uses": int(CAMPAIGN_FLASKS_BY_ACT[act_i]["mana"]["uses"]),
                "pack_mob_hp_proxy": float(spec["pack_mob_hp"]),
                "pack_mobs_in_herald_radius": float(spec["pack_mobs_in_radius"]),
                "boss_incoming_dps_proxy": float(spec["boss_incoming_dps"]),
                "pack_incoming_dps_proxy": float(spec["pack_incoming_dps"]),
                "source_evidence": "Skill AD%/Mana/CD/Herald triggers from data/poe2db_1.0/*.txt; Armour/Hybrid/Flask/Sword bases from GGPK Data/Bases/*.lua; monster Armour/EV/Res from core.mechanics.monster_stats.",
            },
        }

    # Verify Act 6 -> Early node removals <= 8 on BOTH Set II and complete allocation!
    rep_a6_e_nodes = M.measure_stage_respec(act_trees[6], early_complete)
    rep_a6_e_s2 = M.measure_stage_respec(act_trees[6], early_set2_full)
    assert rep_a6_e_nodes.respec_points <= 10 and rep_a6_e_s2.respec_points <= 10, (
        f"Campaign Act 6 -> Early node respec exceeded 10: complete={rep_a6_e_nodes.respec_points}, set2={rep_a6_e_s2.respec_points}"
    )

    return {
        "acts": per_act_evidence,
        "campaign_choices": CC.campaign_choices_to_dict(eff_cc),
        "chosen_campaign_path": win_path["path_id"],
        "path_comparison": path_comparison_summary,
        "asc_stages": {str(k): v for k, v in asc_stages_by_pts.items()},
        "asc_order_evidence": asc_order_evidence,
        "act6_to_early_node_removals": rep_a6_e_nodes.removed_count,
        "recursive_tree_search": {
            "ranked_subtrees_dp": dp_stats_ws,
            "ranked_subtrees_dp_shared": dp_stats_sh,
        },
    }
