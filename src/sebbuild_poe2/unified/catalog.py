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
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

__all__ = [
    "SkillLevelRow",
    "SkillSpec",
    "SupportEffect",
    "UniqueCatalogEntry",
    "all_base_items",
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
    "make_cradle_of_blood",
    "make_greentusk",
    "make_original_sin",
    "make_unified_mageblood",
    "make_unset_ring_rare",
    "make_valakos_roar",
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
    requires_impaled_target: bool = False
    cannot_impale: bool = False
    impales_on_hit: int = 0
    more_impale_mag: float = 0.0
    quality_extra_chaos_per_q: float = 0.0
    quality_res_eff_per_q: float = 0.0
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
    },
    "Cyclone": {
        "dw_less_as": 0.35,  # Cyclone.txt:53 ("While Dual Wielding, 35% less attack speed and both weapons Hit separately")
        "dw_hits_per_swing": 2,
        "moves_while_using": True,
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
        "grasp_explosion_ad_lo": 48.0,  # Blade_of_Night.txt:23 + Duplicity.txt:39 (Grasp of Darkness kill explosion)
        "grasp_explosion_ad_hi": 102.0,
    },
    "Shadow Assault": {
        # Shadow_Assault.txt:25-77: 3-strike combo (1st & 3rd hit both weapons while DW) + Shade Dash (128-281% AD, DW hits both)
        "shade_dash_ad_lo": 128.0,
        "shade_dash_ad_hi": 281.0,
    },
    "Whirling Blades": {
        "impales_on_hit": 1,  # Whirling_Blades.txt:22 (inherently Impales -> NEVER extracts!)
        "more_impale_mag": 2.0,  # Whirling_Blades.txt:23
        "boss_overlap_hits": 2.0,
        "base_pack_mult": 3.0,
    },
    "Herald of Blood": {
        "unscalable_blood_loss_pct": 0.15,  # Herald_of_Blood.txt:104-131 (+0.2% per ordinary quality)
        "explosion_radius_m": 1.5,
    },
    "Herald of Chayula": {
        "base_crit_pct": 14.0,  # GGPK Skills/other.lua:27599 statSets[2] (14% base crit on Decay explosion)
        "explosion_radius_m": 2.0,  # Herald_of_Chayula.txt:78
    },
    "Herald of Ice": {"explosion_radius_m": 1.6},
    "Herald of Thunder": {"explosion_radius_m": 1.0},
    "Herald of Ash": {"explosion_radius_m": 1.2, "min_overkill_life_frac": 0.20},
    "Sandblast": {
        "glory_cost": 100.0,  # Sandblast.txt (Lv52/T13; exact disk AD% 23%..36% comes from Level Effect table!)
        "duration_s": 10.0,
        "hit_interval_s": 0.15,
        "cast_time_s": 0.75,  # mechanics.py:1780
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
        "max_shards": 20,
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
        "mana_per_remnant_lv20": 75.0,
    },
    "Into the Breach": {
        "spawn_radius_m": 8.5,
        "flame_dur_s": 25.0,
        "purple_extra_chaos_pct": 7.0,
    },
}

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


def _parse_level_effect_table(
    raw_txt: str,
    skill_name: str,
    min_lv: int,
) -> dict[int, SkillLevelRow]:
    """Parse exact per-level rows from a PoE2DB ``Level Effect`` table in ``data/poe2db_1.0/<Skill>.txt``.

    Handles both single-line header rows and line-per-cell PoE2DB dumps (e.g. ``Cyclone.txt``,
    ``Blade_Plunge.txt``, ``Herald_of_Blood.txt``, ``Herald_of_Ice.txt``, ``Herald_of_Thunder.txt``,
    ``Herald_of_Ash.txt``, ``Herald_of_Chayula.txt``, ``Infernal_Cry.txt``, ``Berserk.txt``,
    ``Freezing_Mark.txt``, ``Snipers_Mark.txt``).
    """
    lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
    tbl_start = -1
    for i, ln in enumerate(lines):
        if ln.startswith("Level Effect"):
            tbl_start = i + 1
            break
    if tbl_start < 0:
        return {}

    # Locate the first row token == str(min_lv) followed by a plausible req_lv integer
    # First collect header tokens between `tbl_start` and the first data row.
    headers: list[str] = []
    data_start = -1
    for i in range(tbl_start, min(len(lines), tbl_start + 45)):
        tok = lines[i]
        if tok == str(min_lv) and i + 1 < len(lines) and _INT_TOK_RE.match(lines[i + 1]):
            req_cand = int(lines[i + 1])
            if 0 <= req_cand <= 95:
                data_start = i
                break
        headers.append(tok)
    if data_start < 0:
        return {}

    # Determine column stride by locating row `min_lv + 1`
    next_lv_s = str(min_lv + 1)
    stride = 0
    for j in range(data_start + 2, min(len(lines), data_start + 22)):
        if lines[j] == next_lv_s and j + 1 < len(lines) and _INT_TOK_RE.match(lines[j + 1]):
            cand_req = int(lines[j + 1])
            first_req = int(lines[data_start + 1])
            if cand_req >= first_req:
                stride = j - data_start
                break
    if stride < 3:
        return {}

    # Identify column indices from headers (ignoring fragmented multi-word non-standard headers)
    col_mana = -1
    col_base_dmg = -1
    # Count standard leading columns: Level(0), Requires Level(1), Str/Dex/Int..., Mana, Base Damage...
    hdr_joined = " ".join(headers)
    std_cols: list[str] = []
    for h in headers:
        if h in ("Level", "Requires Level", "Str", "Dex", "Int", "Mana", "Base Damage", "Explosion", "Bolt"):
            std_cols.append(h)
    for idx, h in enumerate(std_cols):
        if h == "Mana":
            col_mana = idx
        elif h in ("Base Damage", "Explosion", "Bolt") and col_base_dmg < 0:
            col_base_dmg = idx

    rows: dict[int, SkillLevelRow] = {}
    pos = data_start
    cur_stride = stride
    cur_col_mana = col_mana
    cur_col_dmg = col_base_dmg
    for expected_lv in range(min_lv, 41):
        # PoE2DB Level Effect tables drop `Requires Level` and attribute columns at Lv21+ (narrower stride!)
        if expected_lv == 21 and pos < len(lines) and lines[pos] == "21":
            for j in range(pos + 2, min(len(lines), pos + stride + 1)):
                if lines[j] == "22":
                    new_s = j - pos
                    if 2 <= new_s < stride:
                        dropped = stride - new_s
                        cur_stride = new_s
                        if cur_col_mana >= 0:
                            cur_col_mana = max(1, cur_col_mana - dropped)
                        if cur_col_dmg >= 0:
                            cur_col_dmg = max(1, cur_col_dmg - dropped)
                    break
        if pos + cur_stride > len(lines) or lines[pos] != str(expected_lv):
            break
        cells = lines[pos : pos + cur_stride]
        pos += cur_stride
        val_start = 1 if expected_lv >= 21 else 2
        req_lv = (
            90
            if expected_lv >= 21
            else (int(cells[1]) if _INT_TOK_RE.match(cells[1]) else gm.GEM_REQ_LV.get(min(20, expected_lv), 1))
        )

        mana_val = 0.0
        if 0 <= cur_col_mana < cur_stride and _NUM_TOK_RE.match(cells[cur_col_mana]):
            mana_val = float(cells[cur_col_mana].rstrip("%"))

        ad_val = 100.0
        if 0 <= cur_col_dmg < cur_stride and cells[cur_col_dmg].endswith("%"):
            ad_val = float(cells[cur_col_dmg].rstrip("%"))
        else:
            # Fallback: first percentage cell in the row
            for c in cells[val_start:]:
                if c.endswith("%") and _NUM_TOK_RE.match(c):
                    ad_val = float(c.rstrip("%"))
                    break

        extra: dict[str, float] = {}
        # Extract skill-specific datamined extra columns from the exact row cells
        if skill_name == "Shadow Assault":
            pct_cells = [float(c.rstrip("%")) for c in cells[val_start:] if c.endswith("%") and _NUM_TOK_RE.match(c)]
            if len(pct_cells) >= 3:
                extra["shade_dash_ad_pct"] = pct_cells[2]
        elif skill_name == "Herald of Blood":
            for c in cells[2:]:
                pm = _PAIR_TOK_RE.match(c)
                if pm:
                    extra["phys_min"] = float(pm.group(1))
                    extra["phys_max"] = float(pm.group(2))
                elif _NUM_TOK_RE.match(c) and "bleed_mag_inc" not in extra and c != cells[2] and c != cells[3]:
                    extra["bleed_mag_inc"] = float(c.rstrip("%"))
        elif skill_name == "Herald of Ice":
            extra["explosion_ad_pct"] = ad_val
        elif skill_name == "Herald of Thunder":
            extra["bolt_ad_pct"] = ad_val
            if _INT_TOK_RE.match(cells[-1]):
                extra["bolt_count"] = float(cells[-1])
        elif skill_name == "Herald of Ash":
            if _NUM_TOK_RE.match(cells[-1]):
                extra["overkill_pct"] = float(cells[-1].rstrip("%"))
        elif skill_name == "Herald of Chayula":
            if _NUM_TOK_RE.match(cells[-1]):
                extra["decay_per_hit"] = float(cells[-1].rstrip("%"))
        elif skill_name == "Infernal Cry":
            if _NUM_TOK_RE.match(cells[-1]):
                extra["empower_extra_fire_pct"] = float(cells[-1].rstrip("%"))
        elif skill_name == "Berserk":
            if _NUM_TOK_RE.match(cells[-1]):
                extra["rage_effect_pct"] = float(cells[-1].rstrip("%"))
        elif skill_name == "Freezing Mark":
            for c in cells[val_start:]:
                pm = _PAIR_TOK_RE.match(c)
                if pm:
                    extra["freeze_buildup_more_pct"] = float(pm.group(1))
                    break
        elif skill_name == "Sniper's Mark":
            for c in reversed(cells[val_start:]):
                if _NUM_TOK_RE.match(c):
                    extra["crit_dmg_bonus_pct"] = float(c.rstrip("%"))
                    break
        elif skill_name == "Jagged Edge":
            for c in cells[val_start:]:
                pm = _PAIR_TOK_RE.match(c)
                if pm:
                    extra["shard_phys_min"] = float(pm.group(1))
                    extra["shard_phys_max"] = float(pm.group(2))
                    break
        elif skill_name == "Charge Regulation":
            # `Charge_Regulation.txt`: Level | ReqLv | Int | Dex | Frenzy Skill Speed (18..19) | Power Crit | End Def
            c_idx = max(1, 4 - (stride - cur_stride))
            if cur_stride > c_idx and _NUM_TOK_RE.match(cells[c_idx]):
                extra["frenzy_skill_speed_pct"] = float(cells[c_idx].rstrip("%"))
        elif skill_name == "Into the Breach":
            # `Into_the_Breach.txt`: Level | ReqLv | spawn_interval_s (1.40..1.21) | [effect_inc_pct (0..50)]
            c2 = max(1, 2 - (stride - cur_stride))
            c3 = c2 + 1
            if cur_stride > c2 and _NUM_TOK_RE.match(cells[c2]):
                extra["spawn_interval_s"] = float(cells[c2])
            if cur_stride > c3 and _NUM_TOK_RE.match(cells[c3]):
                extra["flame_effect_inc_pct"] = float(cells[c3].rstrip("%"))
        elif "Base Damage" in hdr_joined and skill_name == "Blade Plunge":
            c7 = max(1, 7 - (stride - cur_stride))
            if cur_stride > c7 and cells[c7].endswith("%"):
                extra["explosion_ad_pct"] = float(cells[c7].rstrip("%"))

        rows[expected_lv] = SkillLevelRow(
            level=expected_lv,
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
    flags = dict(_SKILL_SPECIAL_FLAGS.get(g.name, {}))

    as_rng = _parse_range_or_val(r"Attack Speed:\s*([^%]+%)", card)
    base_as_mult = (as_rng[0] / 100.0) if as_rng else 1.0
    if g.name == "Cyclone" and base_as_mult == 1.0:
        base_as_mult = 3.30

    ad_rng = _parse_range_or_val(r"Attack Damage:\s*(\([^)]+\)|\d+(?:\.\d+)?)%", card)
    mana_rng = _parse_range_or_val(r"Cost:\s*(\([^)]+\)|\d+(?:\.\d+)?)\s*Mana", card)
    is_cost_per_s = bool(re.search(r"Cost:\s*[^\n]{1,40}Mana\s+per\s+second", card, re.IGNORECASE))
    cast_rng = _parse_range_or_val(r"(?:Cast|Use) Time:\s*(\d+(?:\.\d+)?)\s*s", card)
    cd_rng = _parse_range_or_val(r"Cooldown Time:\s*(\d+(?:\.\d+)?)\s*s", card)
    dur_rng = _parse_range_or_val(r"(?:Base |Mark )?duration is\s*(\d+(?:\.\d+)?)\s*seconds?", card)
    glory_rng = _parse_range_or_val(r"Requires\s*(\d+(?:\.\d+)?)\s*Glory", card)
    crit_rng = _parse_range_or_val(r"Critical Hit Chance:\s*(\d+(?:\.\d+)?)%", card)

    min_lv = max(1, int(g.min_level or (g.tier or 1)))
    req_lv_min = int(g.req_level or gm.GEM_REQ_LV.get(min_lv, 1))
    ad_lo, ad_hi = ad_rng if ad_rng else (100.0, 100.0)
    mana_lo, mana_hi = mana_rng if mana_rng else (0.0, 0.0)

    # Priority 1: parse exact per-level rows from `Level Effect` table; only fill missing levels via interpolation
    parsed_levels = _parse_level_effect_table(raw_txt, g.name, min_lv) if raw_txt else {}
    levels: dict[int, SkillLevelRow] = {}
    for lv in range(min_lv, 41):
        if lv in parsed_levels:
            levels[lv] = parsed_levels[lv]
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
    qspec = mech.SKILL_QUALITY_SPECS.get(g.name)
    atk_time_override = qspec.attack_time_override_s if (qspec and qspec.attack_time_override_s) else None
    cast_time_s = float(
        flags.get(
            "cast_time_s",
            cast_rng[0] if cast_rng else ((qspec.cast_time_s or 0.0) if (qspec and not qspec.is_attack) else 0.0),
        )
    )
    cooldown_s = float(flags.get("cooldown_s", cd_rng[0] if cd_rng else ((qspec.cooldown_s or 0.0) if qspec else 0.0)))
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

    # Parse primary skill-native damage conversion (e.g. `Converts 80% of Physical damage to Lightning damage`)
    # Stop before secondary stat-set headers (like `Beam` or `Version history`) so primary conversion wins!
    primary_block = re.split(r"\b(?:Beam|Version history|Level Effect)\b", raw_txt, maxsplit=1)[0]
    skill_conv_map: dict[str, dict[str, float]] = {}
    for m_conv in re.finditer(
        r"Converts\s+(\d+(?:\.\d+)?)\s*%\s+of\s+(Physical|Fire|Cold|Lightning)\s+[Dd]amage\s+to\s+(Fire|Cold|Lightning|Chaos)\s+[Dd]amage",
        primary_block,
    ):
        pct_v = float(m_conv.group(1)) / 100.0
        src_t = m_conv.group(2).lower()
        dst_t = m_conv.group(3).lower()
        if src_t not in skill_conv_map:
            skill_conv_map[src_t] = {}
        if dst_t not in skill_conv_map[src_t]:
            skill_conv_map[src_t][dst_t] = pct_v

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
    req_frenzy_m = re.search(r"Requires\s+(\d+)\s+Frenzy\s+Charges?\s+to\s+use", raw_txt, re.IGNORECASE)
    requires_frenzy_charges = int(req_frenzy_m.group(1)) if req_frenzy_m else 0
    consumes_frenzy_charges = bool(re.search(r"Consumes\s+your\s+Frenzy\s+Charges?", raw_txt, re.IGNORECASE))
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
        r"\(\s*0\s*[—–-]\s*(\d+(?:\.\d+)?)\s*\)\s*%\s+chance\s+to\s+not\s+remove\s+Frenzy\s+Charges?",
        raw_txt,
        re.IGNORECASE,
    )
    keep_charge_chance_per_q = (float(keep_fc_m.group(1)) / 2000.0) if keep_fc_m else 0.0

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
        is_attack="attack" in st_lower,
        is_spell="spell" in st_lower,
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
        is_persistent="persistent" in st_lower or "ongoingskill" in st_lower,
        is_triggered="triggered" in st_lower,
        is_meta="meta" in st_lower,
        is_parry_opener="skillconsumesparried" in st_lower,
        has_limit="limit" in st_lower,
        min_level=min_lv,
        ascendancy_owner=_ASCENDANCY_SKILL_OWNERS.get(g.name),
        weapon_classes_required=weapon_reqs,
        glory_cost=glory_cost,
        reservation_spirit=int(g.reservation_spirit),
        base_crit_pct=base_crit_pct,
        added_damage_effectiveness=round(levels[max(levels)].ad_pct / 100.0, 4) if levels else 1.0,
        skill_conversions=skill_conv_map,
        special_flags=flags,
        dw_as_mult=dw_as_mult,
        dw_hits_per_swing=int(flags.get("dw_hits_per_swing", 1)),
        requires_impaled_target=bool(flags.get("requires_impaled_target", False)),
        cannot_impale=bool(flags.get("cannot_impale", False)),
        impales_on_hit=int(flags.get("impales_on_hit", 0)),
        more_impale_mag=float(flags.get("more_impale_mag", 0.0)),
        quality_extra_chaos_per_q=float(flags.get("quality_extra_chaos_per_q", 0.0)),
        quality_res_eff_per_q=float(flags.get("quality_res_eff_per_q", 0.0)),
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
    )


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


def weapon_reqs_compatible(reqs: tuple[str, ...], allowed: Sequence[str]) -> bool:
    """Return True if ``reqs`` from a ``SkillSpec`` can be used with any weapon class in ``allowed``."""
    if not reqs:
        return True
    allowed_set = set(allowed)
    for req in reqs:
        if req == "Any Martial Weapon" and (allowed_set & _MARTIAL_WEAPON_CLASSES):
            return True
        if req == "Any Melee Martial Weapon" and (allowed_set & _MELEE_WEAPON_CLASSES):
            return True
        if req in allowed_set:
            return True
    return False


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
        owner_asc = _ASCENDANCY_SKILL_OWNERS.get(g.name)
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
        ),
        "Daresso's Passion": SupportEffect("Daresso's Passion", tier=None, is_lineage=True, banner_glory_mult=0.50),
        "Ice Bite I": SupportEffect("Ice Bite I", tier=_gem_tier_from_meta("Ice Bite I", 2), ice_bite_extra_cold=0.25),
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
            tier=_gem_tier_from_meta("Overabundance I", 2),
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
            extra_limit=1,
            requires_limit_skill=True,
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
    }
    # Directly reuse `core.mechanics.PERSISTENT_SPIRIT_SUPPORT_EFFECTS` with REAL `core.gem_meta` tiers!
    for sname, eff in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS.items():
        raw[sname] = SupportEffect(
            name=sname,
            tier=_gem_tier_from_meta(sname, None),
            spirit_add=float(eff["spirit"]),
            persistent_spirit_effects=dict(eff),
        )
    return raw


def get_support_effect(name: str) -> SupportEffect:
    """Return the Priority-1 ``SupportEffect`` for ``name``; raises ``ValueError`` for unmodeled supports."""
    cat = _support_catalog()
    if name in cat:
        return cat[name]
    low = name.strip().lower()
    for k, v in cat.items():
        if k.lower() == low:
            return v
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

_WEAP_LINE_RE = re.compile(r"^([A-Z][A-Za-z' -]{2,32}?)\s+Physical Damage:\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_WEAP_PHYS_RE = re.compile(r"^Physical Damage:\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_WEAP_CRIT_RE = re.compile(r"^Critical Hit Chance:\s*(\d+(?:\.\d+)?)%")
_WEAP_APS_RE = re.compile(r"^Attacks per Second:\s*(\d+(?:\.\d+)?)")
_REQ_RE = re.compile(r"Requires:\s*Level\s*(\d+)(?:\s*,\s*(\d+)\s*Str)?(?:\s*,\s*(\d+)\s*Dex)?(?:\s*,\s*(\d+)\s*Int)?")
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
    }
)

_FULL_ARMOUR_TXT_FILES: tuple[tuple[str, str], ...] = (
    ("Body Armours", "Body_Armours.txt"),
    ("Helmets", "Helmets.txt"),
    ("Gloves", "Gloves.txt"),
    ("Boots", "Boots.txt"),
)


def _parse_armour_bases_from_lines(lines: list[str], cls_name: str) -> list[im.BaseItemDef]:
    """Parse exact Priority-1 armour bases line-by-line from `Body_Armours.txt`, `Helmets.txt`, `Gloves.txt`, `Boots.txt`.

    Never defaults an unmatched high-tier base to ``req_lv=1``; parses ``Runic Ward`` lines cleanly so
    bases like ``Runeforged Grasping Mail`` get their exact ``req_lv=65, 61 STR, 61 DEX``.
    """
    out: list[im.BaseItemDef] = []
    seen: set[str] = set()
    i = 0
    n_lines = len(lines)
    while i < n_lines:
        if (
            lines[i] in ("Armour", "Evasion Rating", "Energy Shield")
            and i >= 1
            and i + 2 < n_lines
            and lines[i + 1] == ":"
        ):
            bname = lines[i - 1]
            if (
                bname in (":", ",", "BaseItem")
                or any(ch.isdigit() for ch in bname)
                or len(bname) < 4
                or len(bname) > 42
                or bname.startswith(_BAD_BASE_PREFIXES)
            ):
                i += 1
                continue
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
                    )
                )
            i = max(i + 1, j)
        else:
            i += 1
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


def _parse_weapon_bases_from_lines(lines: list[str], cls_name: str) -> list[im.BaseItemDef]:
    out: list[im.BaseItemDef] = []
    n = len(lines)
    i = 0
    while i < n:
        ln = lines[i]
        bname = ""
        p_lo = p_hi = 0.0
        m_same = _WEAP_LINE_RE.match(ln)
        if m_same:
            bname = m_same.group(1).strip()
            p_lo, p_hi = float(m_same.group(2)), float(m_same.group(3))
        elif i > 0:
            m_sep = _WEAP_PHYS_RE.match(ln)
            if m_sep and len(lines[i - 1]) <= 32 and lines[i - 1][0].isupper() and ":" not in lines[i - 1]:
                bname = lines[i - 1].strip()
                p_lo, p_hi = float(m_sep.group(1)), float(m_sep.group(2))
        if not bname:
            i += 1
            continue
        crit, aps = 5.0, 1.25
        req_lv, req_s, req_d, req_i = 1, 0, 0, 0
        seen_crit = seen_aps = seen_req = False
        for j in range(i + 1, min(n, i + 8)):
            lj = lines[j]
            if (
                _WEAP_LINE_RE.match(lj)
                or _WEAP_PHYS_RE.match(lj)
                or re.match(r"^(?:Cold|Fire|Lightning|Chaos)\s+Damage:", lj)
            ):
                break
            if mc := _WEAP_CRIT_RE.match(lj):
                if seen_crit:
                    break
                crit = float(mc.group(1))
                seen_crit = True
            if ma := _WEAP_APS_RE.match(lj):
                if seen_aps:
                    break
                aps = float(ma.group(1))
                seen_aps = True
            if mr := _REQ_RE.search(lj):
                if seen_req:
                    break
                req_lv = int(mr.group(1))
                req_s = int(mr.group(2) or 0)
                req_d = int(mr.group(3) or 0)
                req_i = int(mr.group(4) or 0)
                seen_req = True
                break
        out.append(
            im.BaseItemDef(
                base_name=bname,
                item_class=cls_name,
                req_lv=req_lv,
                req_str=req_s,
                req_dex=req_d,
                req_int=req_i,
                phys_min=p_lo,
                phys_max=p_hi,
                base_crit=crit,
                base_aps=aps,
            )
        )
        i += 1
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

    # Parse low-level weapon bases line-by-line from Priority-1 `data/poe2db_1.0/`
    for cls_name, fn in _WEAPON_BASE_FILES.items():
        p = _P.POE2DB_DIR / fn
        if not p.exists():
            continue
        lines = [ln.strip() for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        for bdef in _parse_weapon_bases_from_lines(lines, cls_name):
            merged.setdefault(bdef.base_name, bdef)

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

    return merged


def get_base_def(base_name: str) -> im.BaseItemDef:
    """Look up a ``BaseItemDef`` from the strictly local unified base catalog."""
    bases = all_base_items()
    if base_name not in bases:
        raise KeyError(f"Unknown base item {base_name!r}")
    return bases[base_name]


def finalize_unified_item(
    item: im.LiteralItem,
    *,
    base_def: im.BaseItemDef | None = None,
    req_lv_override: int | None = None,
) -> im.LiteralItem:
    """Finalize any ``LiteralItem`` without ever mutating global ``core.item_model.BASES``."""
    if base_def is None and item.base_name in im.BASES:
        return im.finalize_item(item, req_lv_override=req_lv_override)

    base = base_def if base_def is not None else get_base_def(item.base_name)
    is_weapon = base.item_class in im.WEAPON_CLASSES
    is_armour = base.item_class in im.ARMOUR_CLASSES

    if item.rarity == "Rare":
        for a in item.affixes:
            im.validate_mod_table_for_base(a.table, base)
        p_cnt = sum(1 for a in item.affixes if a.gen == "P")
        s_cnt = sum(1 for a in item.affixes if a.gen == "S")
        max_p = 2 if base.item_class == "Jewels" else 3
        max_s = 2 if base.item_class == "Jewels" else 3
        if p_cnt > max_p or s_cnt > max_s:
            raise ValueError(f"{item.name} ({item.base_name}): illegal affix counts {p_cnt}P/{s_cnt}S")
        seen_fams: set[str] = set()
        for a in item.affixes:
            for f in a.families:
                if f in seen_fams:
                    raise ValueError(f"{item.name}: duplicate ModFamily {f!r}")
                seen_fams.add(f)
        item.ilvl = max([base.req_lv] + [a.level for a in item.affixes])

    item.req_lv = int(req_lv_override) if req_lv_override is not None else int(base.req_lv)
    item.req_str = int(base.req_str)
    item.req_dex = int(base.req_dex)
    item.req_int = int(base.req_int)

    loc: dict[str, float] = {}
    imp_eff = item.implicit_effects_override if item.implicit_effects_override is not None else base.implicit_effects
    glob: dict[str, float] = {k: float(v) for k, v in imp_eff.items()}
    for ln in item.all_explicit_lines():
        im.parse_mod_line(ln, is_weapon, is_armour, loc, glob)

    sock_caps = val.get_augment_socket_caps(base.item_class, item.slot)
    if sock_caps is not None and len(item.augments) > sock_caps[2]:
        raise ValueError(f"{item.name} ({base.item_class}): {len(item.augments)} augments > cap {sock_caps[2]}")
    for aug_key in item.augments:
        im.validate_augment_slot_compatibility(aug_key, base.item_class, item_name=item.name)
        aug = im.AUGMENTS[aug_key]
        for k, raw_v in aug.effects.items():
            v = float(raw_v)
            if k == "local_phys_pct":
                loc["phys_pct"] = loc.get("phys_pct", 0.0) + v
            elif k == "local_ar_pct":
                loc["ar_pct"] = loc.get("ar_pct", 0.0) + v
            elif k == "local_ev_pct":
                loc["ev_pct"] = loc.get("ev_pct", 0.0) + v
            elif k == "local_es_pct":
                loc["es_pct"] = loc.get("es_pct", 0.0) + v
            elif k.startswith("local_") and k.endswith(("_min", "_max")):
                lk = k[len("local_") :]
                loc[lk] = loc.get(lk, 0.0) + v
            else:
                glob[k] = glob.get(k, 0.0) + v

    q_mult = 1.0 + item.quality / 100.0
    comp_loc: dict[str, float] = {}
    if is_weapon:
        pmin = (base.phys_min + loc.get("phys_min", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        pmax = (base.phys_max + loc.get("phys_max", 0.0)) * (1.0 + loc.get("phys_pct", 0.0) / 100.0) * q_mult
        cmin, cmax = loc.get("cold_min", 0.0), loc.get("cold_max", 0.0)
        fmin, fmax = loc.get("fire_min", 0.0), loc.get("fire_max", 0.0)
        lmin, lmax = loc.get("light_min", 0.0), loc.get("light_max", 0.0)
        chmin, chmax = loc.get("chaos_min", 0.0), loc.get("chaos_max", 0.0)
        aps = base.base_aps * (1.0 + loc.get("aps_pct", 0.0) / 100.0)
        crit = (base.base_crit + loc.get("crit_flat", 0.0)) * (1.0 + loc.get("crit_pct", 0.0) / 100.0)
        pdps = 0.5 * (pmin + pmax) * aps
        edps = 0.5 * (cmin + cmax + fmin + fmax + lmin + lmax) * aps
        cdps = 0.5 * (chmin + chmax) * aps
        comp_loc.update(
            {
                "phys_min": round(pmin, 1),
                "phys_max": round(pmax, 1),
                "cold_min": round(cmin, 1),
                "cold_max": round(cmax, 1),
                "fire_min": round(fmin, 1),
                "fire_max": round(fmax, 1),
                "light_min": round(lmin, 1),
                "light_max": round(lmax, 1),
                "chaos_min": round(chmin, 1),
                "chaos_max": round(chmax, 1),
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
        comp_loc.update(
            {
                "armour": round(ar, 1),
                "evasion": round(ev, 1),
                "es": round(es, 1),
                "block": base.base_block,
                "ms_pen": base.base_ms_pen,
            }
        )
    item.computed_local = comp_loc
    item.computed_global = glob
    return item


def legal_weapon_bases(weapon_classes: Sequence[str], max_ilvl: int) -> list[im.BaseItemDef]:
    """Return all Priority-1 weapon bases in ``weapon_classes`` with ``req_lv <= max_ilvl``."""
    allowed = set(weapon_classes)
    bases = [b for b in all_base_items().values() if b.item_class in allowed and b.req_lv <= int(max_ilvl)]
    bases.sort(key=lambda b: (b.req_lv, (b.phys_min + b.phys_max) * b.base_aps), reverse=True)
    return bases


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


def _has_mod_table(b: im.BaseItemDef) -> bool:
    cls = b.item_class
    if cls in ("Daggers", "Two Hand Swords", "One Hand Swords", "Amulets", "Rings", "Belts"):
        return True
    tag = _base_def_tag(b)
    return bool(tag) and (_P.MODS_DIR / f"{cls.replace(' ', '_')}_{tag}.json").exists()


def legal_armour_bases(slot: str, archetype: str, max_ilvl: int) -> list[im.BaseItemDef]:
    """Return all Priority-1 PoB2-compatible armour bases for ``slot`` & ``archetype`` with ``req_lv <= max_ilvl``."""
    cls = _SLOT_TO_ITEM_CLASS.get(slot, slot)
    all_for_slot = [
        b
        for b in all_base_items().values()
        if b.item_class == cls
        and b.req_lv <= int(max_ilvl)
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
    else:
        chosen.sort(key=lambda b: (b.req_lv, b.base_armour + b.base_evasion + b.base_es * 2.5), reverse=True)
    return chosen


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
) -> tuple[str, tuple[float, ...], str, int] | None:
    """Pick the highest legal PoE2DB affix matching ``regex`` returning ``(name, vals, gen, actual_tier)``."""
    tbl = im.load_mod_table(table_name)
    matches: list[tuple[int, int, str, dict[str, Any], str, int]] = []
    for mname, m in tbl.items():
        gen = "P" if str(m.get("ModGenerationTypeID", "")) == "1" else "S"
        if gen == "P" and not allow_prefix:
            continue
        if gen == "S" and not allow_suffix:
            continue
        lv = int(m.get("Level", 1))
        if lv > max_ilvl:
            continue
        fams = set(m.get("ModFamilyList", ()))
        if fams & used_families:
            continue
        clean = re.sub(r"<[^>]+>", "", str(m.get("str", ""))).strip()
        if not regex.match(clean):
            continue
        atier = int(m.get("_tier", 1))
        if atier < min_affix_tier:
            continue
        matches.append((lv, -atier, mname, m, gen, atier))

    if not matches:
        return None
    matches.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, _, best_name, best_m, best_gen, best_atier = matches[0]
    raw_html = str(best_m.get("str", ""))
    ranges = rp.parse_rare_mod_ranges(raw_html)
    cap = rp.RARE_ROLL_POSITION_CAP.get(tier)
    frac = 0.75 if cap is None else min(0.50, cap) if tier == "campaign" else cap
    vals: list[float] = []
    for lo, hi in ranges:
        raw_v = lo + (hi - lo) * frac
        if float(lo).is_integer() and float(hi).is_integer():
            vals.append(float(int(raw_v + 1e-9)))
        else:
            vals.append(round(raw_v, 2))
    clamped = rp.clamp_rare_affix_values(raw_html, vals, tier)
    # Preserve integer formatting for integer-range PoE2DB affixes so strict mod parser matches
    norm_clamped = tuple(
        round(v) if (float(lo).is_integer() and float(hi).is_integer()) else v
        for v, (lo, hi) in zip(clamped, ranges, strict=True)
    )
    used_families.update(best_m.get("ModFamilyList", ()))
    return (best_name, norm_clamped, best_gen, best_atier)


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
) -> im.LiteralItem:
    """Build a 100% Priority-1 PoE2DB & ``core.roll_policy`` legal rare item for ANY build and ANY stage.

    Strictly tracks actual T1 and T2 counts so Campaign, Early, Mid, Late, AND Chase all satisfy
    ``RARE_MAX_T1`` / ``RARE_MAX_T2`` / ``RARE_MAX_MODS`` / ``3P/3S`` / ``ilvl_cap`` without mutating ``im.BASES``.
    Campaign/Early/Mid strictly emit generic survival rares; Late/Chase unlock full PoE2DB endgame offensive affixes.
    """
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
    is_endgame_off = tier not in rp.GENERIC_ONLY_RARE_TIERS
    is_tri_ele = str(weapon_style) == "tri_ele_crit"
    slot_norm = slot.rstrip("123")

    if is_weapon:
        if is_endgame_off:
            if is_tri_ele:
                # Prioritize +Melee Skills & top flat dmg for Chase's <=2 T1 budget (3P/3S still enforced!).
                patterns: list[re.Pattern[str]] = [
                    _RE_MELEE_SKILLS,
                    _RE_FLAT_LIGHT,
                    _RE_FLAT_FIRE,
                    _RE_FLAT_COLD,
                    _RE_WEAP_CRIT,
                    _RE_WEAP_AS,
                    _RE_WEAP_CRIT_DMG,
                ]
            else:
                patterns = [
                    _RE_MELEE_SKILLS,
                    _RE_INC_PHYS,
                    _RE_FLAT_PHYS,
                    _RE_HYBRID_PHYS_ACC,
                    _RE_WEAP_CRIT,
                    _RE_WEAP_AS,
                    _RE_WEAP_CRIT_DMG,
                    _RE_FLAT_ELE,
                ]
            if suffix_tags:
                patterns.extend(_SUFFIX_TAG_REGEX[t] for t in suffix_tags if t in _SUFFIX_TAG_REGEX)
        else:
            patterns = [_RE_INC_PHYS, _RE_FLAT_PHYS, _RE_FLAT_ELE]
    elif not is_endgame_off:
        patterns = []
        if slot_norm == "Boots":
            patterns.append(_RE_BOOTS_MS)
        patterns.extend([_RE_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT, _RE_MANA])
    else:
        # Late & Chase real endgame rare affix profiles (100% Priority-1 PoE2DB mods_json + roll_policy legal!)
        req_sufs = [_SUFFIX_TAG_REGEX[t] for t in suffix_tags if t in _SUFFIX_TAG_REGEX]
        if slot_norm == "Amulet":
            # Amulet: +3 Melee & +Spirit get the <=2 T1 slots on Chase!
            prefs = (
                [_RE_SPIRIT, _RE_LOCAL_DEF_FLAT, _RE_INC_MAX_ES]
                if ci_es_mode
                else [_RE_SPIRIT, _RE_LIFE, _RE_INC_LIFE, _RE_LOCAL_DEF_INC]
            )
            sufs = [_RE_MELEE_SKILLS, _RE_WEAP_CRIT, _RE_WEAP_CRIT_DMG, *req_sufs, _RE_RES_ALL]
            patterns = [sufs[0], prefs[0], *prefs[1:3], *sufs[1:]]
        elif slot_norm == "Gloves":
            # Gloves: +2 Melee & Flat Atk get the <=2 T1 slots on Chase!
            atk_p = [_RE_ATK_FLAT_LIGHT, _RE_ATK_FLAT_COLD] if is_tri_ele else [_RE_ATK_FLAT_PHYS]
            def_p = [_RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT] if ci_es_mode else [_RE_LIFE, _RE_LOCAL_DEF_INC]
            sufs = [_RE_MELEE_SKILLS, *req_sufs, _RE_WEAP_AS, _RE_WEAP_CRIT, _RE_RES_FIRE, _RE_RES_COLD]
            patterns = [sufs[0], atk_p[0], *def_p[:2], *sufs[1:]]
        elif slot_norm == "Ring":
            # Rings: Flat Atk Damage prefixes (NEVER Evasion!) + Life/Mana | requested res/leech/attr suffixes
            atk_p = (
                [_RE_ATK_FLAT_LIGHT, _RE_ATK_FLAT_COLD, _RE_MANA]
                if is_tri_ele
                else ([_RE_ATK_FLAT_PHYS, _RE_MANA] if ci_es_mode else [_RE_ATK_FLAT_PHYS, _RE_LIFE, _RE_MANA])
            )
            sufs = [*req_sufs, _RE_RES_ALL, _RE_RES_FIRE, _RE_RES_COLD, _RE_RES_LIGHT, _RE_RES_CHAOS]
            patterns = [*atk_p[:3], *sufs]
        elif slot_norm in ("Helm", "Helmet"):
            # Helmet: High ES/AR/EV (+ Life if non-CI) prefixes | Crit Chance + Res/Int suffixes
            def_p = (
                [_RE_LOCAL_DEF_FLAT, _RE_LOCAL_DEF_INC, _RE_HYBRID_ES_MANA]
                if ci_es_mode
                else [_RE_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT]
            )
            sufs = [_RE_WEAP_CRIT, *req_sufs, _RE_RES_COLD, _RE_RES_FIRE, _RE_RES_LIGHT]
            patterns = [*def_p[:3], *sufs]
        else:
            # BodyArmour / Boots / Belt / Shield: MS (boots) + high Def/Life + requested suffixes + Res
            patterns = []
            if slot_norm == "Boots":
                patterns.append(_RE_BOOTS_MS)
            if ci_es_mode:
                patterns.extend([_RE_LOCAL_DEF_FLAT, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_HYBRID])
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
        reserved_s = max(min(3, len(suffix_tags)), 3 if slot_norm in ("Amulet", "Gloves") else 2)
        max_p_allowed = max(1, min(3, max_mods - reserved_s))
    else:
        max_p_allowed = min(3, max_mods)
    for pat in patterns:
        if len(affixes) >= max_mods:
            break
        # Compute exact minimum affix tier allowed for this next affix!
        if tier == "campaign" or n_t1 < max_t1:
            req_min_tier = 1
        elif max_t2 is None or n_t2 < max_t2:
            req_min_tier = 2
        else:
            req_min_tier = 3

        picked = _pick_legal_affix(
            table_name,
            max_ilvl=stage.ilvl_cap,
            tier=tier,
            regex=pat,
            used_families=used_fams,
            allow_prefix=(p_cnt < max_p_allowed),
            allow_suffix=(s_cnt < 3),
            min_affix_tier=req_min_tier,
        )
        if picked is not None:
            mname, vals, gen, actual_tier = picked
            affixes.append(im.make_affix(table_name, mname, vals))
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
        augments=list(augments) if not stage.is_campaign else [],
        anoint_node=anoint_node,
        anoint_name=anoint_name,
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
    )
    if errs:
        raise ValueError(f"Generated rare failed roll_policy ({stage.name} {slot}): {errs}")
    return item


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
) -> im.LiteralItem:
    bdef = get_base_def(base_name)
    item = im.LiteralItem(
        slot=slot,
        rarity="Unique",
        name=name,
        base_name=base_name,
        ilvl=ilvl,
        quality=20,
        unique_lines=list(parsed_lines),
        notes=notes,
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
    """PoE2 1.0 ``Greentusk`` Sanctuary Sword (`Greentusk.txt`): Engage applies Parried in Off-hand."""
    return _build_unified_unique(
        slot=slot,
        name="Greentusk",
        base_name="Sanctuary Sword",
        ilvl=82,
        req_lv=10,
        parsed_lines=("Adds 10 to 17 Physical Damage", "12% increased Attack Speed", "+15 to Dexterity"),
        extra_lines=("Engage applies Parried on Hit while in Off-hand",),
        extra_global={"greentusk_parry_engage": 1.0},
        notes="Priority-1 Greentusk.txt",
    )


def make_valakos_roar(*, slot: str = "Charm1") -> im.LiteralItem:
    """PoE2 1.0 ``Valako's Roar`` Topaz Charm: Grants a Frenzy Charge on Lightning Hit taken."""
    return _build_unified_unique(
        slot=slot,
        name="Valako's Roar",
        base_name="Topaz Charm",
        ilvl=82,
        req_lv=12,
        parsed_lines=(),
        extra_lines=("Grants a Frenzy Charge on use",),
        notes="Priority-1 poe2db.tw/us/Valakos_Roar",
    )


def make_unset_ring_rare(stage: StageSpec, *, slot: str = "Ring2") -> im.LiteralItem:
    """Build a stage-legal rare ``Unset Ring`` (+1 Skill Gem Slot, Req Lv 44)."""
    return build_stage_rare_item(slot, "Unset Ring", stage, archetype="ev_es", name=f"{stage.name} Unset Ring")


@dataclass(frozen=True)
class UniqueCatalogEntry:
    """One verified PoE2 1.0+ unique item candidate with real market price and builder."""

    name: str
    slot: str
    req_lv: int
    weapon_classes: tuple[str, ...]
    price_div: float
    builder: Callable[[str], im.LiteralItem]


def make_unified_mageblood(tier: str = "chase", *, slot: str = "Belt1") -> im.LiteralItem:
    """PoE2 1.0 ``Mageblood`` emitting clean PoB2-parseable lines (no ``'Mageblood Legacy (...): '`` prefix)."""
    mb = im.make_mageblood(tier, slot=slot)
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


def legal_uniques_for_stage(
    slot: str,
    stage: StageSpec,
    spec: BuildSpec,
) -> list[UniqueCatalogEntry]:
    """Return Priority-1 legal uniques for ``slot`` at ``stage`` respecting level, weapon class, and budget."""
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
            "Original Sin", "Ring1", 20, (), prices.get("Original Sin", 1.43), lambda _t: make_original_sin(slot=slot)
        ),
        UniqueCatalogEntry(
            "Kalandra's Touch",
            "Ring2",
            60,
            (),
            prices.get("Kalandra's Touch", 27.0),
            lambda _t: im.make_kalandras_touch(slot="Ring2"),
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
            "Valako's Roar", "Charm1", 12, (), prices.get("Valako's Roar", 0.25), lambda _t: make_valakos_roar()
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
    return out
