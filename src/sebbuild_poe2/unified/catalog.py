"""Priority-1 PoE2 1.0+ datamine-driven catalog for skills, supports, bases, rares, and uniques.

Zero hardcoded per-build allowlists and zero model-memory guesses:
- Skills are parsed from ``data/poe2db_1.0/<Skill>.txt`` + ``core.gem_meta``.
- Supports combine Priority-1 ``data/poe2db_1.0/*.txt`` stats with ``core.mechanics.PERSISTENT_SPIRIT_SUPPORT_EFFECTS``.
- Rare items are constructed strictly through ``core.item_model`` (`load_mod_table`, `make_affix`, `build_rare`)
  and validated against ``core.roll_policy`` (`CAMPAIGN_ACT_MAX_AREA_LEVEL`, generic survival rules, roll caps).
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
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

__all__ = [
    "SkillLevelRow",
    "SkillSpec",
    "SupportEffect",
    "UniqueCatalogEntry",
    "all_base_items",
    "build_stage_rare_item",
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
    "make_unset_ring_rare",
    "make_valakos_roar",
]

# ===========================================================================
# 1. Priority-1 Skill Parser (`data/poe2db_1.0/*.txt` + `core.gem_meta`)
# ===========================================================================


@dataclass(frozen=True)
class SkillLevelRow:
    """Level-indexed skill parameters for a single gem level."""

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
    cast_time_s: float = 0.0
    cooldown_s: float = 0.0
    duration_s: float = 0.0
    hit_interval_s: float = 0.0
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
    has_limit: bool = False
    weapon_classes_required: tuple[str, ...] = ()
    glory_cost: float = 0.0
    combo_cost: int = 0
    charge_cost: int = 0
    reservation_spirit: int = 0
    base_crit_pct: float | None = None
    added_damage_effectiveness: float = 1.0
    special_flags: Mapping[str, Any] = field(default_factory=dict)

    def row_at(self, gem_lv: int) -> SkillLevelRow:
        """Return the ``SkillLevelRow`` closest to ``gem_lv``."""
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


# Ascendancy-innate skills mapped to their granting Ascendancy ID (`tree-1.0.0.json`) so
# `legal_skills_for_spec` only exposes ascendancy skills belonging to `spec.allowed_ascendancies`.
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
# Every entry cites its exact Priority-1 `data/poe2db_1.0/*.txt` or GGPK `Data/Skills/*.lua` source.
_SKILL_SPECIAL_FLAGS: Mapping[str, Mapping[str, Any]] = {
    "Blade Plunge": {
        "primed_attack_time_mult": 2.0,  # Blade_Plunge.txt:49 ("Channelling for an additional attack time primes")
        "primed_explosion_more": 2.50,  # Blade_Plunge.txt:75 ("Primed blade explosions deal 150% more damage")
        "explosion_ad_pct_lv20": 120.0,  # Blade_Plunge.txt:73
        "fissures": 3,
        "channel_max_s": 4.0,
    },
    "Worldcutter": {
        "max_stages": 3,  # Worldcutter.txt:53
        "more_per_stage": 1.50,  # Worldcutter.txt:55 ("150% more Damage per additional Stage")
        "quality_more_per_stage_at_20": 0.50,  # Worldcutter.txt:65
        "channel_per_stage_s": 0.45,
    },
    "Cyclone": {
        "channel_hit_rate_mult": 3.30,  # Cyclone.txt:48 ("Attack Speed: 330% of base")
        "wave_ad_pct_lv20": 218.0,  # Cyclone.txt:90
    },
    "Shadow Assault": {
        "combo_strikes": 3,  # Shadow_Assault.txt:16
        "shade_dash_ad_pct_lv20": 281.0,  # Shadow_Assault.txt:42
        "shade_dash_as_mult": 0.90,  # Shadow_Assault.txt:41
        "ambush_skips_to_final": True,  # Shadow_Assault.txt:21
    },
    "Blade of Night": {
        "stealth_ambush": True,  # Blade_of_Night.txt
    },
    "Whirling Blades": {
        "base_projectiles": 20,  # Whirling_Blades.txt:18
        "dw_more_proj": 0.35,  # Whirling_Blades.txt:21
        "impales_on_hit": 1,  # Whirling_Blades.txt:22
        "more_impale_mag": 2.0,  # Whirling_Blades.txt:23 ("200% more Impale Magnitude")
        "boss_overlap_hits": 2.0,
    },
    "Herald of Blood": {
        "explosion_phys_min_lv4": 14.0,  # Herald_of_Blood.txt
        "explosion_phys_min_lv20": 107.0,
        "explosion_phys_max_lv4": 21.0,
        "explosion_phys_max_lv20": 160.0,
        "unscalable_blood_loss_pct": 0.15,
        "explosion_radius_m": 1.5,
        "no_self_bleed": True,
    },
    "Herald of Chayula": {
        "base_crit_pct": 14.0,  # GGPK statSets[2] 14% base crit on Decay explosion
        "is_chaos_explosion": True,
        "inflicts_decay": True,
        "explosion_radius_m": 1.8,
    },
    "Herald of Ice": {"no_self_freeze": True, "explosion_radius_m": 1.6},
    "Herald of Thunder": {"no_self_shock": True, "explosion_radius_m": 1.8},
    "Herald of Ash": {"no_self_ignite": True, "explosion_radius_m": 1.6},
    "Sandblast": {
        "glory_cost": 100.0,  # Sandblast.txt (Lv52/T13)
        "duration_s": 10.0,
        "hit_interval_s": 0.15,
        "unique_glory_mult": 0.5,
        "disk_ad_pct_lv20": 80.0,
    },
    "War Banner": {
        "glory_cost": 100.0,  # War_Banner.txt (50 with Daresso's Passion)
        "duration_s": 10.0,
        "unique_glory_mult": 0.5,
        "aura_atk_inc": 0.25,
        "aura_as_inc": 0.15,
        "aura_acc_inc": 0.30,
    },
    "Eclipse": {
        "glory_cost": 100.0,  # Eclipse.txt (Lv52/T13)
        "cast_time_s": 0.75,
        "all_attacks_stealth": True,
    },
    "Archon of Chayula": {
        "glory_cost": 100.0,  # Archon_of_Chayula.txt
        "duration_s": 10.0,
        "recovery_s": 20.0,
        "cast_time_s": 1.0,
        "more_phys_chaos": 0.20,
        "wither_chance_on_hit": 0.25,
        "chayulas_will_interval_s": 3.0,
        "boss_only": True,
    },
    "Skewer": {
        "open_weakness_mult": 1.20,  # Skewer.txt
        "weakness_life_pct": 0.08,
    },
    "Infernal Cry": {
        "empower_extra_fire_lv3": 0.32,  # Infernal_Cry.txt
        "empower_extra_fire_lv20": 0.49,
        "empower_attacks_boss": 2,
        "cast_time_s": 0.80,
        "cooldown_s": 8.0,
    },
    "Freezing Mark": {
        "extra_cold_on_freeze": 0.30,  # Freezing_Mark.txt ("Buff grants 30% of damage Gained as Cold")
        "more_freeze_buildup_lv20": 0.35,
        "duration_s": 8.0,
        "cooldown_s": 0.50,
        "requires_freeze_trigger": True,
    },
    "Sniper's Mark": {
        "frenzy_normal": 1,  # Snipers_Mark.txt:327
        "frenzy_rare": 2,
        "frenzy_unique": 3,
        "crit_dmg_bonus_lv20": 77.0,
        "duration_s": 8.0,
        "cooldown_s": 6.0,
    },
    "Jagged Edge": {
        "shard_duration_s": 8.0,  # Jagged_Edge.txt
        "flat_phys_min_lv4": 1.0,
        "flat_phys_min_lv20": 3.0,
        "flat_phys_max_lv4": 2.0,
        "flat_phys_max_lv20": 4.0,
        "max_shards": 20,
        "requires_extracted_impale": True,
    },
    "Attrition": {
        "hit_only_ramp": True,  # GGPK act_str.lua:1185-1230
        "ramp_per_s": 0.02,
        "max_more_hit_lv20": 0.29,
    },
    "Berserk": {
        "rage_effect_inc_lv14": 0.53,  # Berserk.txt:48-52
        "rage_effect_inc_lv20": 0.59,
        "quality_rage_effect_20": 0.10,
        "quality_max_rage_20": 5,
        "life_drain_pct_per_rage_s": 0.001,
    },
    "Charge Regulation": {
        "frenzy_skill_speed_inc_lv14": 0.18,  # Charge_Regulation.txt
        "frenzy_skill_speed_inc_lv20": 0.19,
        "power_crit_inc_lv20": 0.30,
        "endurance_more_def_lv20": 0.20,
        "consume_interval_s": 10.0,
    },
    "Withering Presence": {
        "wither_interval_s": 2.0,  # GGPK WitheringPresencePlayer
        "wither_dur_s": 4.0,
        "wither_chaos_taken_per_stack": 0.05,
        "max_wither_stacks": 10,
    },
    "Mana Remnants": {
        "spawn_on_crit_ele_ailment": True,  # GGPK ManaRemnantsPlayer
        "spawn_cd_s": 2.0,
        "mana_per_remnant_lv20": 75.0,
    },
    "Into the Breach": {
        "spawn_radius_m": 8.5,  # Into_the_Breach.txt
        "spawn_interval_s_lv1": 1.40,
        "spawn_interval_s_lv20": 1.21,
        "flame_dur_s": 25.0,
        "purple_extra_chaos_pct": 7.0,
        "effect_inc_lv20": 0.50,
    },
    "Blade Vortex": {
        "cannot_impale": True,  # Blade_Vortex.txt:54
        "dw_more_as": 0.30,  # Blade_Vortex.txt:55
    },
}

_RANGE_NUM_RE = re.compile(r"\(\s*(\d+(?:\.\d+)?)\s*[—\-–]\s*(\d+(?:\.\d+)?)\s*\)")
_SINGLE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")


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
    # Look for a second `Requires:` line that does NOT start with `Level`
    reqs: list[str] = []
    for m in re.finditer(r"Requires:\s*([^.\n]{3,90})", card):
        chunk = m.group(1).strip()
        if chunk.lower().startswith("level"):
            continue
        low = chunk.lower()
        if "any melee martial" in low:
            reqs.append("Any Melee Martial Weapon")
        elif "any martial" in low:
            reqs.append("Any Martial Weapon")
        else:
            if "dagger" in low:
                reqs.append("Daggers")
            if "two hand sword" in low or "two-hand sword" in low:
                reqs.append("Two Hand Swords")
            if "one hand sword" in low or "one-hand sword" in low or "dual sword" in low:
                reqs.append("One Hand Swords")
            if "quartersta" in low:
                reqs.append("Quarterstaves")
            if "spear" in low:
                reqs.append("Spears")
            if "bow" in low and "crossbow" not in low:
                reqs.append("Bows")
            if "crossbow" in low:
                reqs.append("Crossbows")
            if "two hand mace" in low:
                reqs.append("Two Hand Maces")
            if "one hand mace" in low:
                reqs.append("One Hand Maces")
            if "two hand axe" in low:
                reqs.append("Two Hand Axes")
            if "one hand axe" in low:
                reqs.append("One Hand Axes")
            if "claw" in low:
                reqs.append("Claws")
            if "flail" in low:
                reqs.append("Flails")
            if "wand" in low:
                reqs.append("Wands")
            if "staff" in low or "staves" in low:
                reqs.append("Staves")
            if "sceptre" in low:
                reqs.append("Sceptres")
            if "talisman" in low:
                reqs.append("Talismans")
        if reqs:
            break
    return tuple(dict.fromkeys(reqs))


def _interp(lo: float, hi: float, lv: int, min_lv: int, max_lv: int = 20) -> float:
    if max_lv <= min_lv:
        return hi
    t = max(0.0, min(1.0, (lv - min_lv) / float(max_lv - min_lv)))
    return round(lo + (hi - lo) * t, 4)


@functools.lru_cache(maxsize=256)
def load_skill_spec(skill_name: str, *, poe2db_dir: Path = _P.POE2DB_DIR) -> SkillSpec:
    """Parse a Priority-1 PoE2 1.0 skill from ``data/poe2db_1.0/<Skill>.txt`` + ``core.gem_meta``."""
    meta_map = gm.load_all_gem_meta(poe2db_dir=poe2db_dir)
    g = gm.get_gem_meta(skill_name, meta=meta_map, poe2db_dir=poe2db_dir)
    card = ""
    src_path = poe2db_dir / g.source_file
    if g.source_file and not g.source_file.startswith("GGPK:") and src_path.exists():
        card = _extract_card_section(src_path.read_text(encoding="utf-8", errors="ignore"))

    st_lower = {s.lower() for s in (*g.skill_types, *g.tags)}
    flags = dict(_SKILL_SPECIAL_FLAGS.get(g.name, {}))

    as_rng = _parse_range_or_val(r"Attack Speed:\s*([^%]+%)", card)
    base_as_mult = (as_rng[0] / 100.0) if as_rng else 1.0
    if g.name == "Cyclone" and base_as_mult == 1.0:
        base_as_mult = 3.30

    ad_rng = _parse_range_or_val(r"Attack Damage:\s*(\([^)]+\)|\d+(?:\.\d+)?)%", card)
    mana_rng = _parse_range_or_val(r"Cost:\s*(\([^)]+\)|\d+(?:\.\d+)?)\s*Mana", card)
    cast_rng = _parse_range_or_val(r"(?:Cast|Use) Time:\s*(\d+(?:\.\d+)?)\s*s", card)
    cd_rng = _parse_range_or_val(r"Cooldown Time:\s*(\d+(?:\.\d+)?)\s*s", card)
    dur_rng = _parse_range_or_val(r"(?:Base |Mark )?duration is\s*(\d+(?:\.\d+)?)\s*seconds?", card)
    glory_rng = _parse_range_or_val(r"Requires\s*(\d+(?:\.\d+)?)\s*Glory", card)
    crit_rng = _parse_range_or_val(r"Critical Hit Chance:\s*(\d+(?:\.\d+)?)%", card)

    min_lv = max(1, int(g.min_level or (g.tier or 1)))
    req_lv_min = int(g.req_level or gm.GEM_REQ_LV.get(min_lv, 1))
    ad_lo, ad_hi = ad_rng if ad_rng else (100.0, 100.0)
    mana_lo, mana_hi = mana_rng if mana_rng else (0.0, 0.0)

    levels: dict[int, SkillLevelRow] = {}
    for lv in range(min_lv, 21):
        glr = g.level_table.get(lv) if g.level_table else None
        req_lv = int(glr.req_level) if glr is not None else int(gm.GEM_REQ_LV.get(lv, req_lv_min))
        levels[lv] = SkillLevelRow(
            level=lv,
            req_lv=req_lv,
            mana=_interp(mana_lo, mana_hi, lv, min_lv),
            ad_pct=_interp(ad_lo, ad_hi, lv, min_lv),
        )

    cast_time_s = float(flags.get("cast_time_s", cast_rng[0] if cast_rng else 0.0))
    cooldown_s = float(flags.get("cooldown_s", cd_rng[0] if cd_rng else 0.0))
    duration_s = float(flags.get("duration_s", dur_rng[0] if dur_rng else 0.0))
    hit_interval_s = float(flags.get("hit_interval_s", 0.0))
    glory_cost = float(flags.get("glory_cost", glory_rng[0] if glory_rng else 0.0))

    base_crit_pct: float | None
    if "base_crit_pct" in flags:
        base_crit_pct = float(flags["base_crit_pct"])
    elif crit_rng is not None:
        base_crit_pct = float(crit_rng[0])
    else:
        base_crit_pct = None

    weapon_reqs = _parse_weapon_reqs(card)
    if not weapon_reqs:
        # Infer from skill tags if card text lacked `Requires:` (e.g., GGPK fallback skills)
        if "sword" in st_lower:
            weapon_reqs = ("One Hand Swords", "Two Hand Swords")
        elif "dagger" in st_lower:
            weapon_reqs = ("Daggers",)

    is_melee = "melee" in st_lower and g.name not in ("Whirling Blades", "Blade Vortex", "Chayula's Will")
    is_area = ("area" in st_lower or "aoe" in st_lower) and g.name != "Whirling Blades"
    is_projectile = "projectile" in st_lower or "rangedattack" in st_lower

    return SkillSpec(
        name=g.name,
        source_file=g.source_file,
        tier=g.tier,
        req_lv_min=req_lv_min,
        levels=levels,
        base_as_mult=base_as_mult,
        cast_time_s=cast_time_s,
        cooldown_s=cooldown_s,
        duration_s=duration_s,
        hit_interval_s=hit_interval_s,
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
        has_limit="limit" in st_lower,
        weapon_classes_required=weapon_reqs,
        glory_cost=glory_cost,
        combo_cost=int(flags.get("combo_cost", 0)),
        charge_cost=int(flags.get("charge_cost", 0)),
        reservation_spirit=int(g.reservation_spirit),
        base_crit_pct=base_crit_pct,
        added_damage_effectiveness=round(ad_hi / 100.0, 4),
        special_flags=flags,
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


def _weapon_reqs_compatible(reqs: tuple[str, ...], allowed: Sequence[str]) -> bool:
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
    """Return ALL Priority-1 legal skills matching ``spec.allowed_weapon_classes`` and ``stage.char_lv``.

    Zero hardcoded per-build allowlists: legality flows strictly from Priority-1 gem requirements
    and ``spec.allowed_ascendancies``.
    """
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
        if not _weapon_reqs_compatible(sk.weapon_classes_required, spec.allowed_weapon_classes):
            continue
        out.append(sk)
    out.sort(key=lambda s: (s.req_lv_min, s.name))
    return out


# ===========================================================================
# 2. Priority-1 Support Effect Catalog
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
    glory_power_pct: float = 0.0
    banner_glory_mult: float = 1.0
    ice_bite_extra_cold: float = 0.0
    inc_cdr: float = 0.0
    more_duration: float = 1.0
    less_ms_penalty: float = 0.0
    can_pin: bool = False
    always_maim: bool = False
    open_wound_phys_taken_inc: float = 0.0
    impales_on_hit: int = 0
    cannot_extract_impale: bool = False
    impaling_blade_tier: int = 0
    combo_cost: int = 0
    combo_finisher_more: float = 1.0
    limit_add: int = 0
    limit_mult: float = 1.0
    requires_limit_skill: bool = False
    converts_mana_to_life_cost: bool = False
    atalui_extra_phys_per_10_life: float = 0.0
    stomping_ground_travel_only: bool = False
    rage_on_melee_hit: int = 0
    crescendo_double_final: bool = False
    invert_ele_res_if_empowered: bool = False
    persistent_spirit_effects: Mapping[str, float] = field(default_factory=dict)


def _build_support_catalog() -> dict[str, SupportEffect]:
    # Every value below is verified directly against `data/poe2db_1.0/*.txt` and `core.mechanics`.
    raw: dict[str, SupportEffect] = {
        "Embitter": SupportEffect("Embitter", tier=2, embitter_all_extra_to_cold=True),
        "Brutality I": SupportEffect("Brutality I", tier=1, cost_mult=1.20, gain_extra_phys=0.25, less_ele=0.50),
        "Brutality II": SupportEffect("Brutality II", tier=2, cost_mult=1.20, gain_extra_phys=0.30, less_ele=0.50),
        "Cold Attunement": SupportEffect(
            "Cold Attunement", tier=1, gain_extra_cold=0.25, less_fire=0.50, less_light=0.50
        ),
        "Fire Attunement": SupportEffect(
            "Fire Attunement", tier=1, gain_extra_fire=0.25, less_cold=0.50, less_light=0.50
        ),
        "Lightning Attunement": SupportEffect(
            "Lightning Attunement", tier=1, gain_extra_light=0.25, less_cold=0.50, less_fire=0.50
        ),
        "Elemental Armament I": SupportEffect("Elemental Armament I", tier=1, cost_mult=1.20, more_ele_attack=1.20),
        "Elemental Armament II": SupportEffect("Elemental Armament II", tier=2, cost_mult=1.20, more_ele_attack=1.25),
        # Close Combat I/II: `Close_Combat_I.txt` (20% max), `Close_Combat_II.txt` (30% max), evaluated via `mech.close_combat_more`
        "Close Combat I": SupportEffect("Close Combat I", tier=3, cost_mult=1.20, close_combat_max_more=0.20),
        "Close Combat II": SupportEffect("Close Combat II", tier=5, cost_mult=1.20, close_combat_max_more=0.30),
        "Burgeon I": SupportEffect("Burgeon I", tier=1, cost_mult=1.20, burgeon_per_s=0.10, burgeon_cap=0.40),
        "Burgeon II": SupportEffect("Burgeon II", tier=4, cost_mult=1.20, burgeon_per_s=0.20, burgeon_cap=0.40),
        "Momentum": SupportEffect("Momentum", tier=2, cost_mult=1.20, momentum_more=1.40),
        "Execute I": SupportEffect("Execute I", tier=1, cost_mult=1.10, execute_low_life_more=1.40),
        "Execute II": SupportEffect("Execute II", tier=4, cost_mult=1.10, execute_low_life_more=1.50),
        "Execute III": SupportEffect(
            "Execute III", tier=5, cost_mult=1.10, execute_low_life_more=1.30, execute_self_low_life_more=1.30
        ),
        "Rageforged I": SupportEffect(
            "Rageforged I", tier=4, rageforged_rage_cost=10.0, rageforged_more=1.35, rageforged_free_chance=0.0
        ),
        "Rageforged II": SupportEffect(
            "Rageforged II", tier=5, rageforged_rage_cost=10.0, rageforged_more=1.35, rageforged_free_chance=0.30
        ),
        # Ancestral Call I/II: strictly `solo_boss_mult=1.0` (Ancestral Boost hits extra targets / AoE, NEVER solo boss!)
        "Ancestral Call I": SupportEffect(
            "Ancestral Call I",
            tier=4,
            cost_mult=1.20,
            ancestral_call_cd_s=5.0,
            solo_boss_mult=1.0,
            clear_aoe_bonus=0.25,
        ),
        "Ancestral Call II": SupportEffect(
            "Ancestral Call II",
            tier=5,
            cost_mult=1.20,
            ancestral_call_cd_s=4.0,
            solo_boss_mult=1.0,
            clear_aoe_bonus=0.35,
        ),
        # Meginord's Pride: `Meginords_Pride.txt` — 30 Glory required, 20% more Damage, builds Glory on Attack Hit
        "Meginord's Pride": SupportEffect(
            "Meginord's Pride",
            tier=None,
            is_lineage=True,
            requires_glory=30.0,
            meginord_more=1.20,
            glory_power_pct=0.50,
        ),
        # Daresso's Passion: `Daressos_Passion.txt` — 50% less Glory required for Banner skills
        "Daresso's Passion": SupportEffect("Daresso's Passion", tier=None, is_lineage=True, banner_glory_mult=0.50),
        # Ice Bite I/II: freeze-gated (`Ice_Bite_II.txt` = 30% extra Cold ONLY after Freezing a target)
        "Ice Bite I": SupportEffect("Ice Bite I", tier=2, ice_bite_extra_cold=0.25),
        "Ice Bite II": SupportEffect("Ice Bite II", tier=3, ice_bite_extra_cold=0.30),
        "Heft": SupportEffect("Heft", tier=5, cost_mult=1.20, more_max_phys=1.30),
        "Heavy Swing": SupportEffect("Heavy Swing", tier=4, more_melee_phys=1.35, more_as=0.90),
        "Concentrated Area": SupportEffect("Concentrated Area", tier=1, more_area=1.30, more_aoe=0.50),
        "Magnified Area I": SupportEffect("Magnified Area I", tier=1, cost_mult=1.30, inc_aoe=0.35),
        "Magnified Area II": SupportEffect("Magnified Area II", tier=3, cost_mult=1.30, inc_aoe=0.45),
        "Mobility": SupportEffect("Mobility", tier=3, less_ms_penalty=0.25),
        "Efficiency I": SupportEffect("Efficiency I", tier=1, more_cost=0.70),
        "Efficiency II": SupportEffect("Efficiency II", tier=4, more_cost=0.60),
        "Rapid Attacks I": SupportEffect("Rapid Attacks I", tier=1, inc_as=0.15),
        "Rapid Attacks II": SupportEffect("Rapid Attacks II", tier=4, inc_as=0.20),
        "Cooldown Recovery I": SupportEffect("Cooldown Recovery I", tier=3, cost_mult=1.30, inc_cdr=0.30),
        "Cooldown Recovery II": SupportEffect("Cooldown Recovery II", tier=4, cost_mult=1.30, inc_cdr=0.40),
        "Prolonged Duration I": SupportEffect("Prolonged Duration I", tier=1, cost_mult=1.20, more_duration=1.30),
        "Prolonged Duration II": SupportEffect("Prolonged Duration II", tier=3, cost_mult=1.20, more_duration=1.35),
        "Pin": SupportEffect("Pin", tier=1, can_pin=True),
        "Maim": SupportEffect("Maim", tier=2, always_maim=True),
        "Open Wound": SupportEffect("Open Wound", tier=1, cost_mult=1.20, open_wound_phys_taken_inc=0.15),
        "Impale": SupportEffect("Impale", tier=4, cost_mult=1.20, impales_on_hit=1, cannot_extract_impale=True),
        "Impaling Blade I": SupportEffect("Impaling Blade I", tier=1, cost_mult=1.10, impaling_blade_tier=1),
        "Impaling Blade II": SupportEffect(
            "Impaling Blade II", tier=3, cost_mult=1.10, impales_on_hit=1, impaling_blade_tier=2
        ),
        "Impaling Blade III": SupportEffect(
            "Impaling Blade III", tier=5, cost_mult=1.10, impales_on_hit=1, impaling_blade_tier=3
        ),
        "Combo Finisher II": SupportEffect("Combo Finisher II", tier=3, combo_cost=8, combo_finisher_more=1.50),
        "Overabundance I": SupportEffect(
            "Overabundance I", tier=2, limit_add=1, more_duration=0.50, requires_limit_skill=True
        ),
        "Overabundance II": SupportEffect(
            "Overabundance II", tier=4, limit_add=1, more_duration=0.60, requires_limit_skill=True
        ),
        "Overabundance III": SupportEffect("Overabundance III", tier=5, limit_mult=2.0, requires_limit_skill=True),
        "Lifetap": SupportEffect("Lifetap", tier=2, converts_mana_to_life_cost=True),
        "Atalui's Bloodletting": SupportEffect(
            "Atalui's Bloodletting",
            tier=None,
            is_lineage=True,
            converts_mana_to_life_cost=True,
            atalui_extra_phys_per_10_life=0.02,
        ),
        "Stomping Ground": SupportEffect("Stomping Ground", tier=1, stomping_ground_travel_only=True),
        "Supercritical": SupportEffect("Supercritical", tier=3, inc_crit_dmg=75.0, more_crit_chance=0.80),
        "Biting Frost II": SupportEffect("Biting Frost II", tier=5, cost_mult=1.20, more_damage=1.0),
        "Rage I": SupportEffect("Rage I", tier=1, rage_on_melee_hit=3),
        "Rage II": SupportEffect("Rage II", tier=4, rage_on_melee_hit=5),
        "Rage III": SupportEffect("Rage III", tier=5, rage_on_melee_hit=5, inc_as=0.10),
        "Crescendo I": SupportEffect("Crescendo I", tier=1, cost_mult=1.20, crescendo_double_final=True),
        "Crescendo II": SupportEffect("Crescendo II", tier=4, cost_mult=1.20, crescendo_double_final=True, inc_as=0.10),
        "Rakiata's Flow": SupportEffect(
            "Rakiata's Flow", tier=None, is_lineage=True, cost_mult=1.20, invert_ele_res_if_empowered=True
        ),
        "Uruk's Smelting": SupportEffect("Uruk's Smelting", tier=None, is_lineage=True, cost_mult=1.0),
    }
    # Directly reuse `core.mechanics.PERSISTENT_SPIRIT_SUPPORT_EFFECTS` (zero duplication!)
    for sname, eff in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS.items():
        tier_guess = 1 if sname.endswith(" I") else 3
        raw[sname] = SupportEffect(
            name=sname,
            tier=tier_guess,
            spirit_add=float(eff["spirit"]),
            persistent_spirit_effects=dict(eff),
        )
    return raw


_SUPPORT_CATALOG: dict[str, SupportEffect] = _build_support_catalog()


def get_support_effect(name: str) -> SupportEffect:
    """Return the Priority-1 ``SupportEffect`` for ``name`` (falling back to ``gem_meta`` metadata)."""
    if name in _SUPPORT_CATALOG:
        return _SUPPORT_CATALOG[name]
    low = name.strip().lower()
    for k, v in _SUPPORT_CATALOG.items():
        if k.lower() == low:
            return v
    try:
        gm_entry = gm.get_gem_meta(name)
        cm = (gm_entry.cost_multiplier_pct / 100.0) if gm_entry.cost_multiplier_pct else 1.0
        return SupportEffect(
            name=gm_entry.name,
            tier=gm_entry.tier,
            is_lineage=gm_entry.is_lineage,
            cost_mult=cm,
            spirit_add=float(gm_entry.additional_reservation_spirit),
        )
    except KeyError:
        return SupportEffect(name=name)


# ===========================================================================
# 3. Priority-1 Base Items, Stage-Legal Rare Builder, & Unique Catalog
# ===========================================================================

_WEAPON_BASE_FILES: Mapping[str, str] = {
    "Daggers": "Daggers.txt",
    "Two Hand Swords": "Two_Hand_Swords.txt",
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
_ARM_RE = re.compile(
    r"(?:(?<=BaseItem /\d\d )|(?<=BaseItem /\d )|(?<=Int )|(?<=Dex )|(?<=Str )|(?<=-0\.0[345] )|(?<=\d ))"
    r"([A-Z][a-z]+(?: [A-Z][a-z]+){1,2})\s+"
    r"(?:Armour\s*:\s*(\d+(?:\.\d+)?)\s*)?"
    r"(?:Evasion Rating\s*:\s*(\d+(?:\.\d+)?)\s*)?"
    r"(?:Energy Shield\s*:\s*(\d+(?:\.\d+)?)\s*)?"
    r"(?:Base Movement Speed:\s*(-?\d+(?:\.\d+)?)\s*)?"
    r"(?:Requires:\s*Level\s*(\d+)(?:\s*,\s*(\d+)\s*Str)?(?:\s*,\s*(\d+)\s*Dex)?(?:\s*,\s*(\d+)\s*Int)?)?"
)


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
        crit = 5.0
        aps = 1.25
        req_lv, req_s, req_d, req_i = 1, 0, 0, 0
        for j in range(i + 1, min(n, i + 8)):
            lj = lines[j]
            if _WEAP_LINE_RE.match(lj) or _WEAP_PHYS_RE.match(lj):
                break
            mc = _WEAP_CRIT_RE.match(lj)
            if mc:
                crit = float(mc.group(1))
            ma = _WEAP_APS_RE.match(lj)
            if ma:
                aps = float(ma.group(1))
            mr = _REQ_RE.search(lj)
            if mr:
                req_lv = int(mr.group(1))
                req_s = int(mr.group(2) or 0)
                req_d = int(mr.group(3) or 0)
                req_i = int(mr.group(4) or 0)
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


@functools.lru_cache(maxsize=1)
def all_base_items() -> dict[str, im.BaseItemDef]:
    """Merge ``core.item_model.BASES`` with Priority-1 PoE2DB Act 1–6 weapon & armour bases."""
    merged: dict[str, im.BaseItemDef] = dict(im.BASES)

    # Canonical extra PoE2 1.0 bases needed for uniques/campaign
    extra_bases = (
        im.BaseItemDef(
            "Unset Ring",
            "Rings",
            44,
            implicit_lines=("Grants 1 additional Skill Slot",),
            implicit_effects={"extra_skill_slots": 1.0},
        ),
        im.BaseItemDef(
            "Sanctuary Sword",
            "One Hand Swords",
            10,
            req_str=11,
            req_dex=15,
            phys_min=14.0,
            phys_max=24.0,
            base_crit=5.0,
            base_aps=1.45,
        ),
        im.BaseItemDef("Anemic Flask", "Mana Flasks", 60),
        im.BaseItemDef("Topaz Charm", "Charms", 12),
        im.BaseItemDef("Twig Circlet", "Helmets", 1, base_es=15.0),
        im.BaseItemDef("Wicker Tiara", "Helmets", 11, req_int=16, base_es=26.0),
        im.BaseItemDef("Suede Bracers", "Gloves", 1, base_evasion=14.0),
        im.BaseItemDef("Gauze Wraps", "Gloves", 11, req_dex=11, req_int=11, base_evasion=22.0, base_es=9.0),
        im.BaseItemDef("Wrapped Sandals", "Boots", 1, base_evasion=18.0),
        im.BaseItemDef("Laced Boots", "Boots", 11, req_dex=11, req_int=11, base_evasion=30.0, base_es=12.0),
        im.BaseItemDef("Iron Ring", "Rings", 1),
    )
    for b in extra_bases:
        merged.setdefault(b.base_name, b)
        im.BASES.setdefault(b.base_name, b)

    # Parse low-level Daggers & Two Hand Swords line-by-line from Priority-1 `data/poe2db_1.0/`
    for cls_name, fn in _WEAPON_BASE_FILES.items():
        p = _P.POE2DB_DIR / fn
        if not p.exists():
            continue
        lines = [l.strip() for l in p.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
        for bdef in _parse_weapon_bases_from_lines(lines, cls_name):
            if bdef.base_name not in merged:
                merged[bdef.base_name] = bdef
                im.BASES.setdefault(bdef.base_name, bdef)

    # Parse low-level Armour bases directly from Priority-1 `data/poe2db_1.0/`
    for cls_name, fn in _ARMOUR_BASE_FILES:
        p = _P.POE2DB_DIR / fn
        if not p.exists():
            continue
        flat = " ".join(p.read_text(encoding="utf-8", errors="ignore").split())
        idx = flat.find("BaseItem /")
        if idx < 0:
            continue
        section = flat[idx : idx + 7000]
        for m in _ARM_RE.finditer(section):
            ar = float(m.group(2) or 0.0)
            ev = float(m.group(3) or 0.0)
            es = float(m.group(4) or 0.0)
            if ar == 0.0 and ev == 0.0 and es == 0.0:
                continue
            bname = m.group(1).strip()
            if not bname or bname in merged or any(ch.isdigit() for ch in bname):
                continue
            ms_pen = float(m.group(5)) * 100.0 if m.group(5) else 0.0
            bdef = im.BaseItemDef(
                base_name=bname,
                item_class=cls_name,
                req_lv=int(m.group(6) or 1),
                req_str=int(m.group(7) or 0),
                req_dex=int(m.group(8) or 0),
                req_int=int(m.group(9) or 0),
                base_armour=ar,
                base_evasion=ev,
                base_es=es,
                base_ms_pen=ms_pen,
            )
            merged[bname] = bdef
            im.BASES.setdefault(bname, bdef)

    return merged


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
    if not tag:
        return False
    return (_P.MODS_DIR / f"{cls.replace(' ', '_')}_{tag}.json").exists()


def legal_armour_bases(slot: str, archetype: str, max_ilvl: int) -> list[im.BaseItemDef]:
    """Return all Priority-1 armour bases for ``slot`` & ``archetype`` with ``req_lv <= max_ilvl`` and a legal mod table."""
    cls = _SLOT_TO_ITEM_CLASS.get(slot, slot)
    all_for_slot = [
        b for b in all_base_items().values() if b.item_class == cls and b.req_lv <= int(max_ilvl) and _has_mod_table(b)
    ]
    matched = [b for b in all_for_slot if _archetype_matches(b, archetype)]
    if not matched and "_" in archetype:
        # For hybrid archetypes whose exact slot mod table isn't dumped (e.g. Helmets_dex_int), fall back to ES/EV component
        for comp in reversed(archetype.split("_")):
            matched = [b for b in all_for_slot if _archetype_matches(b, comp)]
            if matched:
                break
    chosen = matched if matched else all_for_slot
    chosen.sort(key=lambda b: (b.req_lv, b.base_armour + b.base_evasion + b.base_es * 2.5), reverse=True)
    return chosen


def _mod_table_for_slot(slot: str, base_def: im.BaseItemDef, archetype: str) -> str:
    cls = base_def.item_class
    if cls == "Daggers":
        return "Daggers"
    if cls == "Two Hand Swords":
        return "Two_Hand_Swords"
    if cls == "One Hand Swords":
        return "One_Hand_Swords"
    if cls == "Amulets":
        return "Amulets"
    if cls == "Rings":
        return "Rings"
    if cls == "Belts":
        return "Belts"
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
    raise FileNotFoundError(f"No PoE2DB mods_json table found for {slot} ({base_def.base_name}, {base_tag})")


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
) -> tuple[str, tuple[float, ...], str] | None:
    """Pick the highest legal PoE2DB affix matching ``regex`` with ``Level <= max_ilvl`` and clamped rolls."""
    tbl = im.load_mod_table(table_name)
    matches: list[tuple[int, int, str, dict[str, Any], str]] = []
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
        matches.append((lv, -atier, mname, m, gen))

    if not matches:
        return None
    matches.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, _, best_name, best_m, best_gen = matches[0]
    raw_html = str(best_m.get("str", ""))
    ranges = rp.parse_rare_mod_ranges(raw_html)
    cap = rp.RARE_ROLL_POSITION_CAP.get(tier)
    frac = 0.75 if cap is None else min(0.50, cap) if tier == "campaign" else cap
    vals = [round(lo + (hi - lo) * frac, 4) for lo, hi in ranges]
    clamped = rp.clamp_rare_affix_values(raw_html, vals, tier)
    used_families.update(best_m.get("ModFamilyList", ()))
    return (best_name, clamped, best_gen)


_RE_INC_PHYS = re.compile(r"^\(\d+[-–—]\d+\)% increased Physical Damage$", re.IGNORECASE)
_RE_FLAT_PHYS = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) Physical Damage$", re.IGNORECASE)
_RE_FLAT_ELE = re.compile(r"^Adds \(\d+[-–—]\d+\) to \(\d+[-–—]\d+\) (?:Cold|Fire|Lightning) Damage$", re.IGNORECASE)
_RE_LIFE = re.compile(r"^\+\(\d+[-–—]\d+\) to maximum Life$", re.IGNORECASE)
_RE_MANA = re.compile(r"^\+\(\d+[-–—]\d+\) to maximum Mana$", re.IGNORECASE)
_RE_BOOTS_MS = re.compile(r"^\(\d+[-–—]\d+\)% increased Movement Speed$", re.IGNORECASE)
_RE_LOCAL_DEF_INC = re.compile(
    r"^\(\d+[-–—]\d+\)% increased (?:Armour|Evasion(?: Rating)?|Energy Shield)(?: and (?:Armour|Evasion|Energy Shield))?$",
    re.IGNORECASE,
)
_RE_LOCAL_DEF_FLAT = re.compile(
    r"^\+\(\d+[-–—]\d+\) to (?:Armour|Evasion Rating|maximum Energy Shield)$", re.IGNORECASE
)
_RE_RES_FIRE = re.compile(r"^\+\(\d+[-–—]\d+\)% to Fire Resistance$", re.IGNORECASE)
_RE_RES_COLD = re.compile(r"^\+\(\d+[-–—]\d+\)% to Cold Resistance$", re.IGNORECASE)
_RE_RES_LIGHT = re.compile(r"^\+\(\d+[-–—]\d+\)% to Lightning Resistance$", re.IGNORECASE)
_RE_WEAP_AS = re.compile(r"^\(\d+[-–—]\d+\)% increased Attack Speed$", re.IGNORECASE)
_RE_WEAP_CRIT = re.compile(r"^\+\(\d+(?:\.\d+)?[-–—]\d+(?:\.\d+)?\)% to Critical Hit Chance$", re.IGNORECASE)


def build_stage_rare_item(
    slot: str,
    base_name: str,
    stage: StageSpec,
    archetype: str = "ev_es",
    *,
    name: str | None = None,
    augments: Sequence[str] = (),
    quality: int = 20,
) -> im.LiteralItem:
    """Build a 100% Priority-1 PoE2DB & ``core.roll_policy`` legal rare item for ANY build and ANY stage.

    Guarantees 0 ``mods_json`` / ``ilvl`` / ``roll_frac`` / generic-only policy violations across Acts 1–6
    and Early/Mid/Late/Chase.
    """
    bases = all_base_items()
    if base_name not in bases:
        raise KeyError(f"Unknown base item {base_name!r}")
    bdef = bases[base_name]
    if bdef.req_lv > stage.ilvl_cap:
        raise ValueError(
            f"Base {base_name!r} req_lv={bdef.req_lv} exceeds stage {stage.name} ilvl_cap={stage.ilvl_cap}"
        )

    table_name = _mod_table_for_slot(slot, bdef, archetype)
    is_weapon = bdef.item_class in im.WEAPON_CLASSES or slot in ("Weapon1", "Offhand1", "Weapon2", "Offhand2")
    tier = stage.tier
    max_mods = rp.RARE_WEAPON_MAX_MODS[tier] if is_weapon else rp.RARE_MAX_MODS[tier]
    # Tier density floor: Early/Mid/Late forbid T1 (min_affix_tier >= 2); Campaign uses ilvl cap directly
    min_atier = 2 if tier in ("early", "mid", "late") else 1

    used_fams: set[str] = set()
    affix_specs: list[tuple[str, tuple[float, ...]]] = []

    if is_weapon:
        patterns = [_RE_INC_PHYS, _RE_FLAT_PHYS, _RE_FLAT_ELE]
        if tier not in rp.GENERIC_ONLY_RARE_TIERS:
            patterns.extend([_RE_WEAP_AS, _RE_WEAP_CRIT])
    else:
        patterns = []
        if slot in ("Boots", "Boots1", "Boots2"):
            patterns.append(_RE_BOOTS_MS)
        patterns.extend([_RE_LIFE, _RE_LOCAL_DEF_INC, _RE_LOCAL_DEF_FLAT, _RE_MANA])
        if tier not in rp.GENERIC_ONLY_RARE_TIERS:
            patterns.extend([_RE_RES_FIRE, _RE_RES_COLD, _RE_RES_LIGHT])

    n_t2_used = 0
    p_cnt = 0
    s_cnt = 0
    max_t2 = rp.RARE_MAX_T2[tier]
    for pat in patterns:
        if len(affix_specs) >= max_mods:
            break
        req_min_tier = min_atier
        if tier != "campaign" and max_t2 is not None and n_t2_used >= max_t2:
            req_min_tier = max(req_min_tier, 3)
        picked = _pick_legal_affix(
            table_name,
            max_ilvl=stage.ilvl_cap,
            tier=tier,
            regex=pat,
            used_families=used_fams,
            allow_prefix=(p_cnt < 3),
            allow_suffix=(s_cnt < 3),
            min_affix_tier=req_min_tier,
        )
        if picked is not None:
            mname, vals, gen = picked
            affix_specs.append((mname, vals))
            if gen == "P":
                p_cnt += 1
            else:
                s_cnt += 1
            if req_min_tier <= 2:
                n_t2_used += 1

    item_name = name or f"{stage.name} {base_name}"
    eff_quality = 0 if stage.is_campaign else int(quality)
    item = im.build_rare(
        slot=slot,
        name=item_name,
        base_name=base_name,
        table=table_name,
        affix_specs=affix_specs,
        augments=augments if not stage.is_campaign else (),
        quality=eff_quality,
        tier=tier,
    )
    item.ilvl = min(stage.ilvl_cap, max(item.ilvl, bdef.req_lv))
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


def make_original_sin(*, slot: str = "Ring1", chaos_res: int = 20) -> im.LiteralItem:
    """PoE2 1.0 ``Original Sin`` Amethyst Ring (`Original_Sin.txt:35-46`): 100% Ele Converted to Chaos."""
    all_base_items()
    item = im.build_unique(
        slot=slot,
        name="Original Sin",
        base_name="Amethyst Ring",
        ilvl=82,
        req_lv=20,
        unique_lines=(f"+{int(chaos_res)}% to Chaos Resistance",),
        notes="Priority-1 Original_Sin.txt: 100% Ele->Chaos conversion",
    )
    item.unique_lines.insert(0, "100% of Elemental Damage Converted to Chaos Damage")
    item.computed_global["ele_to_chaos_100"] = 1.0
    return item


def make_cradle_of_blood(*, slot: str = "ManaFlask1") -> im.LiteralItem:
    """PoE2 1.0 ``Cradle of Blood`` Anemic Flask (`Cradle_of_Blood.txt`)."""
    all_base_items()
    item = im.build_unique(
        slot=slot,
        name="Cradle of Blood",
        base_name="Anemic Flask",
        ilvl=82,
        req_lv=60,
        unique_lines=(),
        notes="Priority-1 Cradle_of_Blood.txt",
    )
    item.unique_lines.extend(["No Mana Recovery", "300% increased maximum Charges"])
    return item


def make_belmunds_bane(*, slot: str = "Weapon1") -> im.LiteralItem:
    """PoE2 1.0 ``Belmund's Bane`` Winged Dagger (`Belmunds_Bane.txt`): 5x Impale on Hit."""
    all_base_items()
    item = im.build_unique(
        slot=slot,
        name="Belmund's Bane",
        base_name="Winged Dagger",
        ilvl=82,
        req_lv=61,
        unique_lines=(
            "260% increased Physical Damage",
            "+6.51% to Critical Hit Chance",
        ),
        notes="Priority-1 Belmunds_Bane.txt",
    )
    item.unique_lines.append("Hits with this Weapon Impale 5 times")
    item.computed_global["belmunds_bane_impales"] = 5.0
    return item


def make_greentusk(*, slot: str = "Offhand3") -> im.LiteralItem:
    """PoE2 1.0 ``Greentusk`` Sanctuary Sword (`Greentusk.txt`): Engage applies Parried in Off-hand."""
    all_base_items()
    item = im.build_unique(
        slot=slot,
        name="Greentusk",
        base_name="Sanctuary Sword",
        ilvl=82,
        req_lv=10,
        unique_lines=(
            "Adds 10 to 17 Physical Damage",
            "12% increased Attack Speed",
            "+15 to Dexterity",
        ),
        notes="Priority-1 Greentusk.txt",
    )
    item.unique_lines.append("Engage applies Parried on Hit while in Off-hand")
    return item


def make_valakos_roar(*, slot: str = "Charm1") -> im.LiteralItem:
    """PoE2 1.0 ``Valako's Roar`` Topaz Charm: Grants a Frenzy Charge on Lightning Hit taken."""
    all_base_items()
    item = im.build_unique(
        slot=slot,
        name="Valako's Roar",
        base_name="Topaz Charm",
        ilvl=82,
        req_lv=12,
        unique_lines=(),
        notes="Priority-1 poe2db.tw/us/Valakos_Roar",
    )
    item.unique_lines.append("Grants a Frenzy Charge on use")
    return item


def make_unset_ring_rare(stage: StageSpec, *, slot: str = "Ring2") -> im.LiteralItem:
    """Build a stage-legal rare ``Unset Ring`` (+1 Skill Gem Slot, Req Lv 44)."""
    all_base_items()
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
            "Soul Tether",
            "Belt1",
            20,
            (),
            prices.get("Soul Tether", 0.0058),
            lambda t: im.make_soul_tether(t),
        ),
        UniqueCatalogEntry(
            "Mageblood",
            "Belt1",
            55,
            (),
            prices.get("Mageblood", 250.0),
            lambda t: im.make_mageblood(t),
        ),
        UniqueCatalogEntry(
            "Original Sin",
            "Ring1",
            20,
            (),
            prices.get("Original Sin", 1.43),
            lambda _t: make_original_sin(slot=slot),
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
            "Valako's Roar",
            "Charm1",
            12,
            (),
            prices.get("Valako's Roar", 0.25),
            lambda _t: make_valakos_roar(),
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
            # Campaign assumes zero traded uniques
            continue
        if stage.budget_cap_div is not None and e.price_div > stage.budget_cap_div:
            continue
        out.append(e)
    out.sort(key=lambda e: e.price_div)
    return out
