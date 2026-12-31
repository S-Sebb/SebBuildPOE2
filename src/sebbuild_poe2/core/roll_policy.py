"""
User-confirmed publishing roll-realism policy shared by every SebBuildPOE2 build.

Published stages must assume gear a real player can buy or craft at that tier — never perfect rolls:

* Rare items (affix count, tiers [1 = T1], within-tier numeric rolls, and generic-only early stages):
    Campaign (Act 1-6): generic survival rares only (<= 3 mods: Life / local Armour-EV-ES / Boots MS / flat Mana)
        + simple 2-mod generic damage weapon (zero assumed attributes, zero Ele/Chaos Res suffixes, zero mana/life
        leech or mana regen, zero +skill levels, zero crit/AS/acc/spirit/flat-dmg on non-weapons); within-tier
        rolls capped at <= 0.50.
    Early  (Lv75): generic survival rares only (<= 3 mods, 0 T1, <=1 T2, rest T3/T4) + simple 2-mod damage weapon;
        zero build-specific rare mods or Ele/Chaos Res suffixes assumed; within-tier rolls capped at <= 0.55.
    Mid    (Lv85): generic survival rares only (<= 3 mods, 0 T1, <=2 T2, rest T3) + simple 3-mod damage weapon;
        zero build-specific rare mods or Ele/Chaos Res suffixes assumed; within-tier rolls capped at <= 0.60.
    Late   (Lv95): build-specific rare mods allowed, strictly <= 5 mods per rare, 0 T1 (all T2 or lower);
        within-tier rolls capped at <= 0.70. Hard 75% Elemental & Chaos Resistance gates strictly enforced.
    Chase  (Lv98): <= 6 mods per rare, at most TWO T1 affixes per item (never 6/6 T1); unchanged rolls.
        Hard 75% Elemental & Chaos Resistance gates strictly enforced.
* Uniques & desecrated / Time-Lost jewels (continuous numeric rolls):
    normalized roll position `(v - lo) / (hi - lo)` capped at Early 0.55 / Mid 0.60 / Late 0.70 / Chase 0.80;
    discrete rolls with only two possible values (e.g. `2-3%` Attack Speed) are exempt from the per-roll cap, but an
    item whose every variable roll sits at its maximum is always rejected;
    Time-Lost `of Potency` / `of Supremacy` (16-24%) <= 20% Early/Mid/Late and <= 22% Chase;
    Mageblood duplicate effect (25-50%) <= 40% and Charm Slots (1-3) <= 2 unless explicitly justified;
    Prism of Belief <= +2 Early/Mid/Late and +3 only in Chase.
* Standard Rare Jewels: <= 3 ideal mods with `roll_quality` recomputed from PoE2DB (`core.jewel_engine`).
* Campaign Jewels (Act 2–6): Act 1 allows 0 jewel sockets/jewels; Act 2–6 allow jewel sockets on the 0-respec tree
  with at most 1 desired mod on a `StandardRareJewel` (no Unique/Time-Lost jewels, realistic rolls within `early` caps).
"""

from __future__ import annotations

import functools
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sebbuild_poe2.core import jewel_engine as je

TIERS: tuple[str, ...] = ("early", "mid", "late", "chase")
RARE_POLICY_TIERS: tuple[str, ...] = ("campaign", "early", "mid", "late", "chase")

#: Earliest campaign act where passive-tree jewel sockets & jewels are allowed (Act 1 = 0 jewel sockets).
CAMPAIGN_JEWEL_MIN_ACT: int = 2
#: Max desired mods allowed on a campaign (Act 2–6) jewel (`StandardRareJewel` only, `early` roll caps).
CAMPAIGN_JEWEL_MAX_MODS: int = 1
#: Max desired mods allowed on an Early-tier `StandardRareJewel`.
EARLY_JEWEL_MAX_MODS: int = 2
#: Campaign jewel tiers accepted by `validate_jewel_roll_realism`.
CAMPAIGN_JEWEL_TIERS: tuple[str, ...] = ("campaign", "act2", "act3", "act4", "act5", "act6")

#: Priority-1 PoE2 1.0 maximum Area Level per Campaign Act (`poe2db.tw`: Act 1 Ogham 1-15, Act 2 Vastiri 16-31,
#: Act 3 Vaal Jungle 33-45, Act 4 Karui Islands 46-53, Act 5 Oriath 54-60, Act 6 Dreams & Beast 61-64).
#: No campaign stage may equip or recommend a base item whose `req_lv` exceeds its Act's maximum area level!
CAMPAIGN_ACT_MAX_AREA_LEVEL: dict[int, int] = {1: 15, 2: 31, 3: 45, 4: 53, 5: 60, 6: 64}

#: Max normalized roll position for continuous unique / jewel rolls.
UNIQUE_ROLL_POSITION_CAP: dict[str, float] = {
    "campaign": 0.50,
    "early": 0.55,
    "mid": 0.60,
    "late": 0.70,
    "chase": 0.80,
}

#: Hard minimum total Item Rarity (%) floor per stage tier.
STAGE_MIN_ITEM_RARITY: dict[str, float] = {
    "campaign": 0.0,
    "early": 0.0,
    "mid": 0.0,
    "late": 30.0,
    "chase": 100.0,
}

#: Roll-position caps stratified by unique market sensitivity (`uniq_14_pricing_policy.json`).
UNIQUE_SENSITIVITY_ROLL_CAPS: dict[str, dict[str, float]] = {
    "normal": {"campaign": 0.50, "early": 0.55, "mid": 0.60, "late": 0.70, "chase": 0.80},
    "high_roll_dependent": {"campaign": 0.45, "early": 0.45, "mid": 0.50, "late": 0.60, "chase": 0.80},
    "high_combo_and_socket_dependent": {"campaign": 0.40, "early": 0.40, "mid": 0.50, "late": 0.60, "chase": 0.80},
}

#: Per-slot divine cap by tier (`None` = uncapped).
TIER_PER_SLOT_DIV_CAP: dict[str, float | None] = {
    "campaign": 0.25,
    "early": 1.5,
    "mid": 4.5,
    "late": 20.0,
    "chase": None,
}

#: Total build divine cap by tier (`None` = uncapped).
TIER_TOTAL_BUILD_DIV_CAP: dict[str, float | None] = {
    "campaign": 0.5,
    "early": 5.0,
    "mid": 10.0,
    "late": 40.0,
    "chase": None,
}

#: Max normalized within-tier roll position for rare affixes (`None` = unchanged on Chase).
RARE_ROLL_POSITION_CAP: dict[str, float | None] = {
    "campaign": 0.50,
    "early": 0.55,
    "mid": 0.60,
    "late": 0.70,
    "chase": None,
}

#: Rare affix tier density limits per item (1 = T1). Late is strictly 0 T1 (5x T2 max); Chase <= 2 T1.
RARE_MAX_T1: dict[str, int] = {"campaign": 0, "early": 0, "mid": 0, "late": 0, "chase": 2}
RARE_MAX_T2: dict[str, int | None] = {"campaign": 0, "early": 1, "mid": 2, "late": None, "chase": None}

#: Max explicit affix count per rare item (non-jewel).
RARE_MAX_MODS: dict[str, int] = {"campaign": 3, "early": 3, "mid": 3, "late": 5, "chase": 6}
#: Max explicit affix count per rare weapon (Campaign & Early = 2 generic dmg mods; Mid = 3; Late = 5; Chase = 6).
RARE_WEAPON_MAX_MODS: dict[str, int] = {"campaign": 2, "early": 2, "mid": 3, "late": 5, "chase": 6}

#: Tiers where rares MUST NOT assume build-specific / guide-specific mods (generic survival + simple weapon only).
GENERIC_ONLY_RARE_TIERS: frozenset[str] = frozenset({"campaign", "early", "mid"})

#: Gradual stage-total explicit attribute suffix budget across all generic non-weapon rares (Act 1..Mid).
#: Act 1-2 = 0; Act 3..Mid scale 15 -> 65; Late/Chase are uncapped (`None`).
STAGE_GENERIC_RARE_ATTR_BUDGET: dict[int, int] = {
    1: 0,
    2: 0,
    3: 15,
    4: 25,
    5: 35,
    6: 45,
    7: 55,
    8: 65,
}
_EXPLICIT_ATTR_LINE_RE = re.compile(
    r"^\+?(\d+(?:\.\d+)?)\s+to\s+"
    r"(strength|dexterity|intelligence|all\s+attributes|"
    r"(?:strength|dexterity|intelligence)\s+and\s+(?:strength|dexterity|intelligence))$",
    re.IGNORECASE,
)

#: Explicit line patterns forbidden on ALL rare slots (including weapons) in Campaign / Early / Mid.
_FORBIDDEN_GENERIC_RARE_ALL_RE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("attribute", re.compile(r"\bto\s+(?:strength|dexterity|intelligence|all\s+attributes)\b", re.IGNORECASE)),
    ("resistance", re.compile(r"\bto\s+(?:fire|cold|lightning|chaos|all\s+elemental)\s+resistance", re.IGNORECASE)),
    ("mana_regen", re.compile(r"\bmana\s+regeneration\b", re.IGNORECASE)),
    ("leech", re.compile(r"\bleech(?:es)?\b.*\bas\s+(?:life|mana)\b", re.IGNORECASE)),
    ("mana_on_kill", re.compile(r"\bmana\s+per\s+enemy\s+killed\b", re.IGNORECASE)),
    ("skill_level", re.compile(r"\bto\s+level\s+of\s+all\b", re.IGNORECASE)),
    ("crit", re.compile(r"\bcritical\s+(?:hit\s+chance|damage\s+bonus)\b", re.IGNORECASE)),
    ("attack_speed", re.compile(r"\bincreased\s+attack\s+speed\b", re.IGNORECASE)),
    ("accuracy", re.compile(r"\baccuracy\s+rating\b", re.IGNORECASE)),
    ("spirit", re.compile(r"\bto\s+spirit\b", re.IGNORECASE)),
)
_FORBIDDEN_ANY_RE = re.compile(
    "|".join(f"(?:{pat.pattern})" for _, pat in _FORBIDDEN_GENERIC_RARE_ALL_RE),
    re.IGNORECASE,
)
#: Additional explicit line patterns forbidden on NON-weapon rares in Campaign / Early / Mid.
_FORBIDDEN_GENERIC_RARE_NON_WEAPON_RE: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("flat_attack_damage", re.compile(r"\badds\b.*\bdamage\s+to\s+attacks\b", re.IGNORECASE)),
)
#: Strict survival allowlist for NON-weapon explicit lines in Campaign / Early / Mid
#: (Life, Mana, Energy Shield, Armour, Evasion, Life Regen; Movement Speed allowed on Boots only).
_ALLOWED_GENERIC_RARE_NON_WEAPON_RE: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\+?\d+(?:\.\d+)?\s+to\s+maximum\s+(?:life|mana|energy\s+shield)$", re.IGNORECASE),
    re.compile(r"^\+?\d+(?:\.\d+)?\s+to\s+(?:armour|evasion(?:\s+rating)?)$", re.IGNORECASE),
    re.compile(
        r"^\d+(?:\.\d+)?%\s+increased\s+(?:maximum\s+(?:life|mana|energy\s+shield)|"
        r"(?:armour|evasion(?:\s+rating)?|energy\s+shield)"
        r"(?:\s*(?:,|and)\s*(?:armour|evasion(?:\s+rating)?|energy\s+shield))*)$",
        re.IGNORECASE,
    ),
    re.compile(r"^\d+(?:\.\d+)?\s+life\s+regeneration\s+per\s+second$", re.IGNORECASE),
)
_ALLOWED_GENERIC_RARE_BOOTS_MS_RE = re.compile(r"^\d+(?:\.\d+)?%\s+increased\s+movement\s+speed$", re.IGNORECASE)
_ALLOWED_GENERIC_RARE_ELE_RES_RE = re.compile(
    r"^\+?\d+(?:\.\d+)?%\s+to\s+"
    r"(?:(?:fire|cold|lightning|all\s+elemental)"
    r"|(?:fire|cold|lightning)\s+and\s+(?:fire|cold|lightning))\s+resistances?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TierRarePolicy:
    """Declarative rare-item affix policy per progression tier (single source of truth)."""

    allow_non_weapon_ele_res: bool
    allow_chaos_res: bool
    require_ele_res_cap: bool
    generic_only: bool


TIER_RARE_POLICIES: dict[str, TierRarePolicy] = {
    "campaign": TierRarePolicy(False, False, False, True),
    "early": TierRarePolicy(True, False, False, True),
    "mid": TierRarePolicy(True, False, False, True),
    "late": TierRarePolicy(True, True, True, False),
    "chase": TierRarePolicy(True, True, True, False),
}
#: Strict generic damage allowlist for WEAPON explicit lines in Campaign / Early / Mid
#: (local % increased Physical Damage and local flat Physical / Fire / Cold / Lightning Damage only).
_ALLOWED_GENERIC_RARE_WEAPON_RE: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\d+(?:\.\d+)?%\s+increased\s+physical\s+damage$", re.IGNORECASE),
    re.compile(
        r"^adds\s+\d+(?:\.\d+)?\s+to\s+\d+(?:\.\d+)?\s+(?:physical|fire|cold|lightning)\s+damage$",
        re.IGNORECASE,
    ),
)
_BOOTS_SLOTS: frozenset[str] = frozenset({"Boots", "Boots1", "Boots2"})
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_RANGE_RE = re.compile(r"\(([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*[-–—]\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\)")

#: Absolute caps on specific named rolls (`(item, roll) -> tier -> max value`).
TIME_LOST_EFFECT_CAP: dict[str, float] = {"early": 20.0, "mid": 20.0, "late": 20.0, "chase": 22.0}
MAGEBLOOD_DUPLICATE_EFFECT_CAP: float = 40.0
MAGEBLOOD_CHARM_SLOTS_CAP: int = 2
PRISM_OF_BELIEF_MAX_LEVEL: dict[str, int] = {"early": 2, "mid": 2, "late": 2, "chase": 3}

#: PoE2DB 1.0 unique roll ranges referenced by the publishing policy (verbatim from `data/poe2db_1.0/*.txt`).
UNIQUE_ROLL_RANGES: dict[str, dict[str, tuple[float, float]]] = {
    "Cloak of Flame": {
        "energy_shield": (30.0, 50.0),
        "fire_res": (30.0, 50.0),
        "reduced_ignite_duration": (30.0, 50.0),
    },
    "Blood Price": {
        "inc_armour": (80.0, 100.0),
        "life": (180.0, 220.0),
        "life_cost_as_phys": (15.0, 20.0),
    },
    # `data/poe2db_1.0/Hinekoras_Sight.txt:52-77` (1.0.0 rework: Req Lv 24, Inevitable Attack Critical Hits)
    "Hinekora's Sight": {
        "all_attributes": (5.0, 7.0),
        "accuracy": (500.0, 1000.0),
        "evasion": (500.0, 1000.0),
    },
    "Mageblood": {
        "charm_slots": (1.0, 3.0),
        "duplicate_effect": (25.0, 50.0),
    },
    # `data/poe2db_1.0/Laviangas_Spirits.txt` (1.0.0: `(80—70)% reduced Amount Recovered`; lower is better)
    "Lavianga's Spirits": {
        "reduced_amount_recovered": (70.0, 80.0),
    },
    # `data/poe2db_1.0/Sorrowshroud.txt:61-80` (1.0.0 Ascetic Garb)
    "Sorrowshroud": {
        "inc_ev_es": (180.0, 240.0),
        "dexterity": (20.0, 30.0),
        "ambushing_crit_chance": (30.0, 50.0),
    },
    # `data/poe2db_1.0/Fidelio.txt:59-72` (1.0.0 Shaded Mask)
    "Fidelio": {
        "inc_ev_es": (100.0, 120.0),
        "dex_and_int": (10.0, 20.0),
    },
    # Live `https://poe2db.tw/us/Bereks_Respite` (1.0.0 Two-Stone Ring)
    "Berek's Respite": {
        "str_and_dex": (10.0, 20.0),
        "fire_and_light_res": (10.0, 20.0),
        "crit_dmg_while_shocked": (15.0, 25.0),
    },
    # Live `https://poe2db.tw/us/Bereks_Pass` (1.0.0 Two-Stone Ring)
    "Berek's Pass": {
        "str_and_int": (10.0, 20.0),
        "fire_and_cold_res": (10.0, 20.0),
        "life_regen_while_ignited": (1.0, 2.0),
    },
    # `data/poe2db_1.0/Polcirkeln.txt:12-31` (1.0.0 Sapphire Ring)
    "Polcirkeln": {
        "cold_res": (20.0, 30.0),
        "inc_cold_dmg": (20.0, 30.0),
        "mana": (40.0, 60.0),
        "strength": (10.0, 15.0),
    },
    # Live `https://poe2db.tw/us/Oros_Sacrifice` (`poe2db_live/Oros_Sacrifice.txt:34-49`, 1.0.0 Twilight Longsword)
    "Oro's Sacrifice": {
        "fire_min": (234.0, 268.0),
        "fire_max": (332.0, 410.0),
        "inc_attack_speed": (14.0, 22.0),
    },
}

#: Unique roll keys `(item_name, roll_name)` where a lower numeric value is stronger (`higher_is_better=False`).
LOWER_IS_BETTER_ROLLS: frozenset[tuple[str, str]] = frozenset({("Lavianga's Spirits", "reduced_amount_recovered")})

#: PoE2 1.0.0 removed/unobtainable runes (official 1.0.0 patch notes: "Vision Runes can no longer be obtained.";
#: Legacy of Kingsguard Rune and Rune of the Ancients are disabled/removed). Note: Lesser/Greater/Perfect Vision
#: Runes are separate active 1.0.0 tiers and remain legal.
UNOBTAINABLE_AUGMENTS_1_0: frozenset[str] = frozenset(
    {
        "vision rune",
        "legacy of kingsguard",
        "legacy of kingsguard rune",
        "rune of the ancients",
    }
)


def is_unobtainable_augment_1_0(name: str) -> bool:
    """Return True iff ``name`` is an exact PoE2 1.0.0 removed/unobtainable augment."""
    cleaned = re.sub(r"^Rune:\s*", "", str(name or "").strip(), flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s*\([^)]*\)\s*$", "", cleaned).strip().lower()
    cleaned = " ".join(cleaned.split())
    return cleaned in UNOBTAINABLE_AUGMENTS_1_0


_EPS = 1e-9


def _tier(tier: str) -> str:
    t = str(tier).strip().lower()
    if t not in TIERS:
        raise KeyError(f"Unknown tier {tier!r}; expected one of {TIERS}")
    return t


_CAMPAIGN_ACT_TIER_RE = re.compile(r"^act\s*[-_]?\s*([1-6])$", re.IGNORECASE)
_CAMPAIGN_STAGE_RE = re.compile(r"^(?:act\s*[-_]?\s*)?([1-6])$", re.IGNORECASE)


def parse_campaign_act_number(stage: str | int) -> int:
    """Parse a campaign stage label (`'Act 1'`..`'Act 6'`, `'act2'`, or int `1`..`6`) into act number `1..6`."""
    if isinstance(stage, bool):
        raise TypeError(f"Campaign stage must be str or int (1..6), not bool: {stage!r}")
    if isinstance(stage, int):
        if 1 <= stage <= 6:
            return stage
        raise ValueError(f"Campaign stage {stage!r} out of range 1..6")
    match = _CAMPAIGN_STAGE_RE.match(str(stage).strip())
    if match is None:
        raise ValueError(f"Unknown campaign stage {stage!r}; expected Act 1..Act 6 or 1..6")
    return int(match.group(1))


def _parse_campaign_jewel_tier(tier: str) -> str | None:
    """Return normalized campaign jewel tier (`'act1'`, `'campaign'`, `'act2'`..`'act6'`) or `None`."""
    raw = str(tier).strip()
    if raw.lower() == "campaign":
        return "campaign"
    match = _CAMPAIGN_ACT_TIER_RE.match(raw)
    if match is not None:
        return f"act{match.group(1)}"
    return None


def _safe_finite_float(val: Any) -> float | None:
    """Convert non-bool int/float to finite float, returning ``None`` on bool, wrong type, OverflowError, or NaN/Inf."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        fv = float(val)
    except OverflowError:
        return None
    return fv if math.isfinite(fv) else None


def _safe_float_allow_nonfinite(val: Any) -> float:
    """Convert non-bool int/float to float preserving NaN/Inf; map bool, wrong type, or OverflowError to NaN."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return float("nan")
    try:
        return float(val)
    except OverflowError:
        return float("nan")


def _infer_roll_step(min_val: float, max_val: float, value: float) -> float:
    """Infer roll step: `1.0` for integer ranges, or decimal precision (`0.1`, `0.01`, ...) for fractional bounds."""
    vals = [fv for v in (min_val, max_val, value) if (fv := _safe_finite_float(v)) is not None]
    if not vals:
        return 1.0
    if all(abs(v - round(v)) <= _EPS for v in vals):
        return 1.0
    max_dec = 1
    for v in vals:
        if 0.0 < abs(v) < 1e-6:
            from decimal import Decimal

            exp = Decimal(str(v)).normalize().as_tuple().exponent
            if isinstance(exp, int) and exp < 0:
                max_dec = max(max_dec, -exp)
            continue
        s = f"{v:.6f}".rstrip("0").rstrip(".")
        if "." in s:
            max_dec = max(max_dec, len(s.split(".", 1)[1]))
    return 10.0 ** (-max_dec)


@dataclass(frozen=True)
class UniqueRoll:
    """One numeric roll on a unique / jewel. `higher_is_better=False` for penalties (e.g. Flesh Crucible)."""

    name: str
    value: float
    min_val: float
    max_val: float
    step: float | None = None
    higher_is_better: bool = True

    @property
    def effective_step(self) -> float:
        if self.step is not None:
            return self.step
        return _infer_roll_step(self.min_val, self.max_val, self.value)

    @property
    def is_fixed(self) -> bool:
        lo_f = _safe_finite_float(self.min_val)
        hi_f = _safe_finite_float(self.max_val)
        if lo_f is None or hi_f is None:
            return False
        return abs(hi_f - lo_f) <= _EPS

    @property
    def possible_values(self) -> int:
        lo_f = _safe_finite_float(self.min_val)
        hi_f = _safe_finite_float(self.max_val)
        step_f = _safe_finite_float(self.effective_step)
        if self.is_fixed or lo_f is None or hi_f is None or step_f is None or step_f <= 0.0:
            return 1
        lo, hi = min(lo_f, hi_f), max(lo_f, hi_f)
        span_steps = (hi - lo) / step_f
        if not math.isfinite(span_steps):
            return 1
        return round(span_steps) + 1

    @property
    def is_two_value(self) -> bool:
        """Discrete roll with exactly two outcomes (e.g. `2-3%`), exempt from the per-roll position cap."""
        return self.possible_values == 2

    @property
    def position(self) -> float:
        """Normalized `[0, 1]` quality of the roll (1.0 = best possible)."""
        for _fn, _fv in (("value", self.value), ("min_val", self.min_val), ("max_val", self.max_val)):
            if isinstance(_fv, bool) or not isinstance(_fv, (int, float)):
                raise TypeError(f"UniqueRoll.{_fn} must be int or float, not {type(_fv).__name__}")
        val_f = _safe_finite_float(self.value)
        min_f = _safe_finite_float(self.min_val)
        max_f = _safe_finite_float(self.max_val)
        if val_f is None or min_f is None or max_f is None:
            raise ValueError(
                f"UniqueRoll({self.name!r}) value/bounds must be finite numbers, got "
                f"value={self.value!r}, min_val={self.min_val!r}, max_val={self.max_val!r}"
            )
        if self.is_fixed:
            return 1.0
        lo, hi = min(min_f, max_f), max(min_f, max_f)
        span = hi - lo
        if math.isfinite(span):
            pos = (val_f - lo) / span
        else:
            pos = (val_f * 0.5 - lo * 0.5) / (hi * 0.5 - lo * 0.5)
        return pos if self.higher_is_better else 1.0 - pos

    @property
    def is_best(self) -> bool:
        return self.position >= 1.0 - _EPS


def roll_position(value: float, min_val: float, max_val: float) -> float:
    return UniqueRoll("roll", value, min_val, max_val).position


def validate_unique_rolls(
    item_name: str,
    rolls: Sequence[UniqueRoll],
    tier: str,
    *,
    caps: Mapping[str, float] | None = None,
    justified: Iterable[str] = (),
) -> list[str]:
    """Validate continuous unique / jewel rolls against the tier's realism policy.

    `caps` maps roll names to absolute value caps (checked in addition to the position cap). Roll names listed in
    `justified` skip the position & absolute caps (explicit, documented exception) but still count toward the
    all-max rejection.
    """
    t = _tier(tier)
    cap = UNIQUE_ROLL_POSITION_CAP[t]
    ok = set(justified)
    errors: list[str] = []
    valid_variable: list[UniqueRoll] = []
    for r in rolls:
        fv_r = _safe_finite_float(r.value)
        flo_r = _safe_finite_float(r.min_val)
        fhi_r = _safe_finite_float(r.max_val)
        if fv_r is None or flo_r is None or fhi_r is None:
            errors.append(
                f"{item_name}: invalid non-finite or bool roll {r.name}={r.value!r} [{r.min_val!r}, {r.max_val!r}]"
            )
            continue
        lo, hi = min(flo_r, fhi_r), max(flo_r, fhi_r)
        if not (lo - _EPS <= fv_r <= hi + _EPS):
            errors.append(f"{item_name}: {r.name}={fv_r:g} outside roll range [{lo:g}, {hi:g}]")
            continue
        if r.is_fixed:
            continue
        valid_variable.append(r)
        if r.name in ok:
            continue
        pos = r.position
        if not math.isfinite(pos):
            errors.append(f"{item_name}: {r.name}={r.value:g} has non-finite roll position (range [{lo:g}, {hi:g}])")
            continue
        if not r.is_two_value and pos > cap + _EPS:
            errors.append(
                f"{item_name}: {r.name}={r.value:g} is at roll position {pos:.2f} > {t} cap {cap:.2f} "
                f"(range [{lo:g}, {hi:g}])"
            )
        if caps and r.name in caps:
            limit = caps[r.name]
            beyond = r.value > limit + _EPS if r.higher_is_better else r.value < limit - _EPS
            if beyond:
                errors.append(f"{item_name}: {r.name}={r.value:g} exceeds the {t} cap of {limit:g}")
    if len(valid_variable) >= 2 and all(r.is_best for r in valid_variable):
        vals = "/".join(f"{r.value:g}" for r in valid_variable)
        errors.append(f"{item_name}: every variable roll is maxed ({vals}); all-max multi-roll items are unrealistic")
    return errors


def validate_named_unique(
    item_name: str,
    values: Mapping[str, float],
    tier: str,
    *,
    justified: Iterable[str] = (),
    allow_partial: bool = True,
) -> list[str]:
    """Validate a unique from `UNIQUE_ROLL_RANGES` by roll name (adds Mageblood's absolute caps).

    By default ``allow_partial=True`` validates only the supplied roll keys (legacy callers that omit fixed rolls).
    Pass ``allow_partial=False`` to fail closed when any registered roll key is missing from ``values``.
    """
    ranges = UNIQUE_ROLL_RANGES.get(item_name)
    if ranges is None:
        raise KeyError(f"No PoE2DB roll ranges registered for {item_name!r}")
    errors: list[str] = []
    if not allow_partial:
        for name in ranges:
            if name not in values:
                errors.append(f"{item_name}: missing registered roll {name!r}; expected all of {sorted(ranges)}")
    rolls = []
    for name, val in values.items():
        if name not in ranges:
            errors.append(f"{item_name}: unknown roll {name!r}; expected one of {sorted(ranges)}")
            continue
        lo, hi = ranges[name]
        fval = _safe_finite_float(val)
        if fval is None:
            errors.append(f"{item_name}: invalid non-numeric, bool, or non-finite roll {name}={val!r}")
            continue
        rolls.append(UniqueRoll(name, fval, lo, hi, higher_is_better=(item_name, name) not in LOWER_IS_BETTER_ROLLS))
    caps: dict[str, float] = {}
    if item_name == "Mageblood":
        caps = {"duplicate_effect": MAGEBLOOD_DUPLICATE_EFFECT_CAP, "charm_slots": float(MAGEBLOOD_CHARM_SLOTS_CAP)}
    return errors + validate_unique_rolls(item_name, rolls, tier, caps=caps, justified=justified)


def validate_prism_of_belief(level_bonus: int, tier: str) -> list[str]:
    t = _tier(tier)
    if isinstance(level_bonus, bool) or not isinstance(level_bonus, int):
        return [f"Prism of Belief level_bonus must be int, not {type(level_bonus).__name__}"]
    if level_bonus < 1:
        return [f"Prism of Belief level_bonus must be >= 1, got {level_bonus}"]
    limit = PRISM_OF_BELIEF_MAX_LEVEL[t]
    if level_bonus > limit:
        return [f"Prism of Belief +{level_bonus} not allowed in {t} (max +{limit}; +3 is Chase-only)"]
    return []


def stage_min_item_rarity(tier: str) -> float:
    """Return the minimum required total Item Rarity (%) floor for ``tier``."""
    return STAGE_MIN_ITEM_RARITY[_rare_tier(tier)]


def unique_roll_cap_for_tier(tier: str, sensitivity: str = "normal") -> float:
    """Return the normalized roll-position cap for ``tier`` and market ``sensitivity``."""
    t = _rare_tier(tier)
    sens = str(sensitivity).strip().lower()
    if sens not in UNIQUE_SENSITIVITY_ROLL_CAPS:
        raise KeyError(
            f"Unknown unique sensitivity {sensitivity!r}; expected one of {tuple(UNIQUE_SENSITIVITY_ROLL_CAPS)}"
        )
    return UNIQUE_SENSITIVITY_ROLL_CAPS[sens][t]


def validate_unique_variant_policy(
    tier: str,
    *,
    name: str,
    price_div: float | None,
    sensitivity: str = "normal",
    has_vaal_extra_socket: bool = False,
    is_cultivated: bool = False,
    combo_synergy_count: int = 0,
    roll_positions: Sequence[float] = (),
) -> list[str]:
    """Validate a unique variant against roll-, mod-combo-, socket-, cultivated-, and price-tier rules."""
    t = _rare_tier(tier)
    errors: list[str] = []

    price_valid = False
    price_f = 0.0
    if price_div is not None:
        pf_chk = _safe_finite_float(price_div)
        if pf_chk is None or pf_chk < 0.0:
            errors.append(f"{name}: invalid price_div {price_div!r} (must be finite and non-negative)")
        else:
            price_f = pf_chk
            price_valid = True

    if has_vaal_extra_socket and t != "chase":
        errors.append(f"{name}: Vaal +1 extra socket corruption is chase-only (disallowed in {t})")

    reported_price_cap = False
    if is_cultivated:
        if t in ("campaign", "early", "mid"):
            errors.append(f"{name}: Cultivated variant is disallowed in {t} (late/chase only)")
        elif t == "late":
            late_cap = TIER_PER_SLOT_DIV_CAP["late"]
            if price_div is None:
                errors.append(f"{name}: unpriced Cultivated variant is disallowed in late (chase-only)")
            elif price_valid and late_cap is not None and price_f > late_cap + _EPS:
                errors.append(
                    f"{name}: Cultivated variant price {price_f:g} div exceeds late per-slot cap {late_cap:g} div"
                )
                reported_price_cap = True

    if isinstance(combo_synergy_count, bool) or not isinstance(combo_synergy_count, int):
        errors.append(f"{name}: invalid combo_synergy_count {combo_synergy_count!r} (must be int)")
    elif combo_synergy_count >= 3 and t != "chase":
        errors.append(f"{name}: high-synergy {combo_synergy_count}-mod combo is chase-only (disallowed in {t})")

    slot_cap = TIER_PER_SLOT_DIV_CAP[t]
    if price_valid and not reported_price_cap and slot_cap is not None and price_f > slot_cap + _EPS:
        errors.append(f"{name}: price {price_f:g} div exceeds {t} per-slot cap {slot_cap:g} div")

    if roll_positions:
        roll_cap = unique_roll_cap_for_tier(t, sensitivity)
        valid_positions: list[float] = []
        for idx, pos in enumerate(roll_positions):
            fp = _safe_finite_float(pos)
            if fp is None or fp < 0.0:
                errors.append(f"{name}: invalid roll[{idx}] position {pos!r} (must be finite and non-negative)")
                continue
            valid_positions.append(fp)
            if fp > roll_cap + _EPS:
                errors.append(
                    f"{name}: roll[{idx}] position {fp:.2f} exceeds {t} cap {roll_cap:.2f} (sensitivity={sensitivity})"
                )
        if (
            len(valid_positions) >= 2
            and len(valid_positions) == len(roll_positions)
            and all(p >= 1.0 - _EPS for p in valid_positions)
        ):
            errors.append(f"{name}: every variable roll is maxed; all-max multi-roll items are unrealistic")

    return errors


def _rare_tier(tier: str) -> str:
    raw = str(tier).strip().lower()
    if raw in RARE_POLICY_TIERS:
        return raw
    if _parse_campaign_jewel_tier(raw) is not None:
        return "campaign"
    raise KeyError(f"Unknown rare policy tier {tier!r}; expected one of {RARE_POLICY_TIERS}")


def parse_rare_mod_ranges(raw_mod_html: str) -> list[tuple[float, float]]:
    """Extract all numeric ``(lo, hi)`` roll ranges from a PoE2DB ``mods_json`` ``str`` entry."""
    clean = _HTML_TAG_RE.sub("", str(raw_mod_html or ""))
    return [(float(lo), float(hi)) for lo, hi in _RANGE_RE.findall(clean)]


def clamp_rare_affix_values(
    raw_mod_html: str,
    values: Sequence[float],
    tier: str,
) -> tuple[float, ...]:
    """Clamp rare affix numeric values to `RARE_ROLL_POSITION_CAP[tier]` (leaves Chase unchanged)."""
    t = _rare_tier(tier)
    cap = RARE_ROLL_POSITION_CAP.get(t)
    if cap is None or not values:
        return tuple(_safe_float_allow_nonfinite(v) for v in values)
    ranges = parse_rare_mod_ranges(raw_mod_html)
    if not ranges:
        return tuple(_safe_float_allow_nonfinite(v) for v in values)
    out: list[float] = []
    for idx, v_raw in enumerate(values):
        v = _safe_float_allow_nonfinite(v_raw)
        if not math.isfinite(v):
            out.append(v)
            continue
        if idx < len(ranges):
            lo, hi = min(ranges[idx][0], ranges[idx][1]), max(ranges[idx][0], ranges[idx][1])
            if math.isfinite(lo) and math.isfinite(hi) and hi > lo + _EPS:
                step = _infer_roll_step(lo, hi, v)
                span = hi - lo
                span_steps = (span / step) if math.isfinite(span) else math.inf
                if math.isfinite(span_steps):
                    if round(span_steps) + 1 > 2:
                        max_allowed_raw = lo + span * cap
                        # Floor onto the valid discrete grid `lo + k * step` so position <= cap strictly!
                        k_max = math.floor((max_allowed_raw - lo) / step + 1e-9)
                        _step_exp = Decimal(str(step)).normalize().as_tuple().exponent
                        _dec_places = max(6, -int(_step_exp) if isinstance(_step_exp, int) and _step_exp < 0 else 0)
                        max_allowed = round(lo + max(0, k_max) * step, _dec_places)
                        if v > max_allowed + _EPS:
                            v = max_allowed
                else:
                    # Continuous fallback for overflowing spans (e.g. (-1e308, 1e308)) matching validate_rare_item_policy.
                    lo_h, hi_h = lo * 0.5, hi * 0.5
                    max_allowed = (lo_h + (hi_h - lo_h) * cap) * 2.0
                    if math.isfinite(max_allowed) and v > max_allowed:
                        v = max_allowed
        out.append(v)
    return tuple(out)


def validate_rare_tier_density(affix_tiers: Sequence[int], tier: str, *, item_name: str = "Rare item") -> list[str]:
    """Validate a rare item's affix tiers (1 = T1) against the tier's density policy."""
    t = _rare_tier(tier)
    errors: list[str] = []
    valid_tiers: list[int] = []
    for x in affix_tiers:
        if isinstance(x, bool) or not isinstance(x, int):
            errors.append(f"{item_name}: affix tier {x!r} must be an integer >= 1")
            continue
        if x < 1:
            errors.append(f"{item_name}: affix tiers must be >= 1, got {list(affix_tiers)}")
            continue
        valid_tiers.append(x)
    n_t1 = sum(1 for x in valid_tiers if x == 1)
    n_t2 = sum(1 for x in valid_tiers if x == 2)
    if n_t1 > RARE_MAX_T1[t]:
        errors.append(f"{item_name}: {n_t1} T1 affixes exceeds {t} max {RARE_MAX_T1[t]}")
    max_t2 = RARE_MAX_T2[t]
    if max_t2 is not None and n_t2 > max_t2:
        errors.append(f"{item_name}: {n_t2} T2 affixes exceeds {t} max {max_t2}")
    return errors


def stage_generic_rare_attr_budget(stage_num: int, tier: str) -> int | None:
    """Return max total explicit attribute suffix points across all rares for ``(stage_num, tier)``.

    Returns ``None`` for ``"late"`` and ``"chase"`` (uncapped endgame rares), otherwise
    ``STAGE_GENERIC_RARE_ATTR_BUDGET.get(stage_num, 0)``.
    """
    t = _rare_tier(tier)
    if t in ("late", "chase"):
        return None
    return STAGE_GENERIC_RARE_ATTR_BUDGET.get(int(stage_num), 0)


def count_rare_explicit_attr_points(item_mod_lines: Sequence[str]) -> tuple[int, int, int, int]:
    """Count explicit rare attribute suffix points as ``(str_pts, dex_pts, int_pts, total_combined_pts)``.

    - ``+X to Strength/Dexterity/Intelligence`` adds ``X`` to that stat and ``X`` to ``total``.
    - ``+X to all Attributes`` adds ``X`` to all 3 stats and ``3 * X`` to ``total``.
    - Only inspects explicit rare affix lines passed in (NOT base implicits or augments).
    """
    s_pts = 0
    d_pts = 0
    i_pts = 0
    for raw_ln in item_mod_lines:
        raw = str(raw_ln)
        sub_lines = raw.splitlines() if ("\n" in raw or "\r" in raw) else (raw,)
        for sub_ln in sub_lines:
            ln = sub_ln.strip()
            if not ln or "to " not in ln.lower():
                continue
            m = _EXPLICIT_ATTR_LINE_RE.match(ln)
            if m is None:
                continue
            val = round(float(m.group(1)))
            kind = " ".join(m.group(2).lower().split())
            if kind == "strength":
                s_pts += val
            elif kind == "dexterity":
                d_pts += val
            elif kind == "intelligence":
                i_pts += val
            elif kind == "all attributes":
                s_pts += val
                d_pts += val
                i_pts += val
            elif " and " in kind:
                parts = [p.strip() for p in kind.split(" and ")]
                for p in parts:
                    if p == "strength":
                        s_pts += val
                    elif p == "dexterity":
                        d_pts += val
                    elif p == "intelligence":
                        i_pts += val
    return (s_pts, d_pts, i_pts, s_pts + d_pts + i_pts)


def validate_rare_item_policy(
    tier: str,
    *,
    slot: str,
    item_name: str,
    explicit_lines: Sequence[str],
    affix_tiers: Sequence[int] = (),
    affix_mod_count: int | None = None,
    affix_ranges_and_values: Sequence[tuple[str, Sequence[tuple[float, float]], Sequence[float]]] = (),
    fail_closed_missing_ranges: bool = False,
    stage_num: int | None = None,
    allow_generic_attrs: bool | None = None,
    special_affix_indices: Iterable[int] = (),
    base_name: str | None = None,
    is_weapon_override: bool | None = None,
) -> list[str]:
    """Unified rare item policy validator shared identically by Monk and Master at Arms across all 10 stages.

    Enforces:
    1. Max explicit mod count (`RARE_WEAPON_MAX_MODS` for weapons, `RARE_MAX_MODS` for armour/jewellery).
    2. Affix tier density (`RARE_MAX_T1`, `RARE_MAX_T2`; skipped on campaign where ilvl caps apply, and
       excludes indices in `special_affix_indices` so Desecrated/Essence affixes without natural tiers do
       not trigger natural T1/T2 limits).
    3. Within-tier numeric roll cap (`RARE_ROLL_POSITION_CAP`: 0.50 campaign / 0.55 early / 0.60 mid / 0.70 late).
    4. Generic-only rare mod rule on `campaign`, `early`, and `mid` (zero build-specific dependency mods).
    5. When ``fail_closed_missing_ranges=True``, explicit lines without matching roll ranges/values are rejected
       (used by unified builders so unvalidated mods cannot bypass the within-tier roll caps).
    """
    if str(slot).startswith("Jewel"):
        return []
    t = _rare_tier(tier)
    if is_weapon_override is not None:
        is_weapon = bool(is_weapon_override)
    elif str(slot) in ("Weapon1", "Weapon2", "Weapon3"):
        is_weapon = True
    elif str(slot) in ("Offhand1", "Offhand2", "Offhand3"):
        from sebbuild_poe2.core import item_model as im

        bkey = base_name if (base_name and base_name in im.BASES) else (item_name if item_name in im.BASES else None)
        if bkey is not None:
            is_weapon = im.BASES[bkey].item_class in im.WEAPON_CLASSES
        else:
            ln_low = f"{base_name or ''} {item_name}".lower()
            is_non_w = any(tok in ln_low for tok in ("shield", "buckler", "targe", "focus", "quiver", "crest"))
            is_weapon = not is_non_w
    else:
        is_weapon = False
    errors: list[str] = []

    if affix_mod_count is None:
        n_mods = len(affix_tiers)
    elif isinstance(affix_mod_count, bool) or not isinstance(affix_mod_count, int) or affix_mod_count < 0:
        errors.append(f"{item_name} ({slot}): affix_mod_count {affix_mod_count!r} must be a non-negative integer")
        n_mods = max(len(affix_tiers), sum(1 for ln in explicit_lines if str(ln).strip()))
    else:
        n_mods = affix_mod_count
    _non_empty_lines = sum(1 for ln in explicit_lines if str(ln).strip())
    _expected_ranges = n_mods if n_mods > 0 else _non_empty_lines
    if fail_closed_missing_ranges and _non_empty_lines > 0 and len(affix_ranges_and_values) < _expected_ranges:
        errors.append(
            f"{item_name} ({slot}): missing affix roll ranges/values for explicit line(s) in {t} "
            f"(covered {len(affix_ranges_and_values)}/{_expected_ranges}; fail-closed rare roll policy)"
        )
    if n_mods == 0 and explicit_lines:
        n_mods = len(explicit_lines)
    max_mods = RARE_WEAPON_MAX_MODS[t] if is_weapon else RARE_MAX_MODS[t]
    if n_mods > max_mods:
        errors.append(f"{item_name} ({slot}): {n_mods} explicit mods exceeds {t} max {max_mods}")

    special_set: set[int] = set()
    tier_bound = len(affix_tiers) if affix_tiers else n_mods
    for raw_i in special_affix_indices:
        if isinstance(raw_i, bool) or not isinstance(raw_i, int):
            errors.append(f"{item_name} ({slot}): special_affix_indices entry {raw_i!r} must be an integer index")
            continue
        if raw_i < 0 or raw_i >= tier_bound:
            errors.append(
                f"{item_name} ({slot}): special_affix_indices index {raw_i} out of bounds (affix count {tier_bound})"
            )
            continue
        special_set.add(raw_i)
    if len(special_set) > 2:
        errors.append(
            f"{item_name} ({slot}): {len(special_set)} special_affix_indices exceeds max 2 "
            "(at most 1 Desecrated + 1 Essence)"
        )
        valid_special_idx: frozenset[int] = frozenset()
    else:
        valid_special_idx = frozenset(special_set)
    if affix_tiers:
        if t == "campaign":
            for _idx_t, _tv in enumerate(affix_tiers):
                if isinstance(_tv, bool) or not isinstance(_tv, int) or _tv < 1:
                    errors.append(f"{item_name} ({slot}): affix tier at index {_idx_t} must be int >= 1, got {_tv!r}")
        else:
            natural_tiers = [tier_val for idx, tier_val in enumerate(affix_tiers) if idx not in valid_special_idx]
            if natural_tiers:
                errors.extend(validate_rare_tier_density(natural_tiers, t, item_name=item_name))

    cap = RARE_ROLL_POSITION_CAP.get(t)
    for mname, ranges, vals in affix_ranges_and_values:
        if len(ranges) != len(vals):
            errors.append(f"{item_name} ({slot}): affix {mname} value count {len(vals)} != range count {len(ranges)}")
            continue
        for (lo, hi), v in zip(ranges, vals):
            flo = _safe_finite_float(lo)
            fhi = _safe_finite_float(hi)
            fv = _safe_finite_float(v)
            if flo is None or fhi is None or fv is None:
                errors.append(
                    f"{item_name} ({slot}): affix {mname} has non-numeric, bool, or non-finite roll/range ({v!r}, [{lo!r}, {hi!r}])"
                )
                continue
            lo_c, hi_c = min(flo, fhi), max(flo, fhi)
            if fv < lo_c - 1e-6 or fv > hi_c + 1e-6:
                errors.append(
                    f"{item_name} ({slot}): affix {mname}={fv:g} is out of legal tier range [{lo_c:g}, {hi_c:g}]"
                )
                continue
            if cap is None or hi_c <= lo_c + _EPS:
                continue
            step = _infer_roll_step(lo_c, hi_c, fv)
            span_steps = (hi_c - lo_c) / step
            if math.isfinite(span_steps) and round(span_steps) + 1 <= 2:
                continue
            span_c = hi_c - lo_c
            pos = (
                ((fv - lo_c) / span_c)
                if math.isfinite(span_c)
                else ((fv * 0.5 - lo_c * 0.5) / (hi_c * 0.5 - lo_c * 0.5))
            )
            if not math.isfinite(pos) or pos > cap + 1e-6:
                errors.append(
                    f"{item_name} ({slot}): affix {mname}={fv:g} is at within-tier roll {pos:.2f} > {t} cap {cap:.2f} "
                    f"(range [{lo_c:g}, {hi_c:g}])"
                )

    if t in GENERIC_ONLY_RARE_TIERS:
        is_boots = str(slot) in _BOOTS_SLOTS
        camp_sub = _parse_campaign_jewel_tier(tier)
        inferred_stage_num = stage_num
        if inferred_stage_num is None and camp_sub is not None and camp_sub.startswith("act"):
            inferred_stage_num = int(camp_sub[3:])
        if is_weapon:
            attrs_allowed = False
        elif allow_generic_attrs is not None:
            attrs_allowed = bool(allow_generic_attrs)
        elif inferred_stage_num is not None:
            bud = STAGE_GENERIC_RARE_ATTR_BUDGET.get(int(inferred_stage_num), 0)
            attrs_allowed = bud > 0
        else:
            # Unqualified generic tier call (no stage_num/allow_generic_attrs): permit pure single/all-attr
            # suffixes on non-weapons; exact per-stage 0/0/15/25/35/45/55/65 caps are enforced when stage_num
            # is supplied and in unified audit/catalog/optimizer.
            attrs_allowed = True
        for raw_ln in explicit_lines:
            raw = str(raw_ln)
            sub_lines = raw.splitlines() if ("\n" in raw or "\r" in raw) else (raw,)
            for sub_ln in sub_lines:
                ln = sub_ln.strip()
                if not ln:
                    continue
                if attrs_allowed and "to " in ln.lower() and _EXPLICIT_ATTR_LINE_RE.match(ln) is not None:
                    continue
                if (
                    not is_weapon
                    and TIER_RARE_POLICIES[t].allow_non_weapon_ele_res
                    and "resistance" in ln.lower()
                    and _ALLOWED_GENERIC_RARE_ELE_RES_RE.match(ln) is not None
                ):
                    continue
                matched_forbidden = False
                if _FORBIDDEN_ANY_RE.search(ln):
                    for tag, pat in _FORBIDDEN_GENERIC_RARE_ALL_RE:
                        if pat.search(ln):
                            errors.append(
                                f"{item_name} ({slot}): forbidden build-specific rare mod ({tag}) in {t}: {ln!r}"
                            )
                            matched_forbidden = True
                if not is_weapon:
                    for tag, pat in _FORBIDDEN_GENERIC_RARE_NON_WEAPON_RE:
                        if pat.search(ln):
                            errors.append(
                                f"{item_name} ({slot}): forbidden non-weapon offensive rare mod ({tag}) in {t}: {ln!r}"
                            )
                            matched_forbidden = True
                if matched_forbidden:
                    continue
                if is_weapon:
                    if not any(pat.match(ln) for pat in _ALLOWED_GENERIC_RARE_WEAPON_RE):
                        errors.append(f"{item_name} ({slot}): non-generic weapon rare mod disallowed in {t}: {ln!r}")
                else:
                    allowed = any(pat.match(ln) for pat in _ALLOWED_GENERIC_RARE_NON_WEAPON_RE) or (
                        is_boots and _ALLOWED_GENERIC_RARE_BOOTS_MS_RE.match(ln) is not None
                    )
                    if not allowed:
                        errors.append(f"{item_name} ({slot}): non-survival rare mod disallowed in {t}: {ln!r}")
    return errors


def _effect_rolls(jewel: je.TimeLostJewel) -> list[UniqueRoll]:
    lo, hi = je.TIME_LOST_EFFECT_ROLL_RANGE
    out = []
    if jewel.small_effect_pct > 0:
        out.append(UniqueRoll("of Potency (small effect)", jewel.small_effect_pct, lo, hi))
    if jewel.notable_effect_pct > 0:
        out.append(UniqueRoll("of Supremacy (notable effect)", jewel.notable_effect_pct, lo, hi))
    return out


def validate_jewel_roll_realism(jewel: je.Jewel, tier: str) -> list[str]:
    """Dispatch the roll-realism policy for any `core.jewel_engine` jewel family.

    Supports endgame tiers (`early`, `mid`, `late`, `chase`) and campaign stages (`campaign`, `act2`..`act6`, plus
    `act1` which rejects all jewels). Campaign Act 2–6 stages enforce `StandardRareJewel` only with
    `<= CAMPAIGN_JEWEL_MAX_MODS` (1) desired mod and `early` roll caps.
    """
    camp_t = _parse_campaign_jewel_tier(tier)
    if camp_t is not None:
        if camp_t == "act1":
            return [
                f"Campaign Act 1 allows 0 jewels (jewels unlock in Act {CAMPAIGN_JEWEL_MIN_ACT}); got {jewel.family}"
            ]
        if not isinstance(jewel, je.StandardRareJewel):
            return [
                (
                    f"Campaign ({tier}) only allows StandardRareJewel with <= {CAMPAIGN_JEWEL_MAX_MODS} desired mod "
                    f"(no Unique or Time-Lost jewels); got {jewel.family}"
                )
            ]
        errors = list(je.validate_standard_rare_jewel_publishability(jewel, tier="campaign"))
        if len(jewel.mods) > CAMPAIGN_JEWEL_MAX_MODS:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}): {len(jewel.mods)} desired mods exceeds "
                f"campaign ({tier}) max {CAMPAIGN_JEWEL_MAX_MODS}"
            )
        bmap = je.load_standard_rare_jewel_pool().get(jewel.base_type, {})
        rolls: list[UniqueRoll] = []
        for mod in jewel.mods:
            spec = bmap.get(je.canonical_rare_jewel_stat_key(mod.stat_key))
            if spec is not None and spec.min_val <= float(mod.value) <= spec.max_val:
                rolls.append(UniqueRoll(mod.stat_key, float(mod.value), spec.min_val, spec.max_val))
        return errors + validate_unique_rolls(f"StandardRareJewel ({jewel.base_type})", rolls, "early")

    t = _tier(tier)
    if isinstance(jewel, je.PrismOfBeliefJewel):
        return validate_prism_of_belief(jewel.level_bonus, t)
    if isinstance(jewel, je.GrandSpectrumJewel):
        if jewel.variant not in je.GRAND_SPECTRUM_VARIANT_STATS:
            return [f"Grand Spectrum: unknown variant {jewel.variant!r}"]
        return []
    if isinstance(jewel, je.TheAdornedJewel):
        errs = je.validate_jewel_mechanics(jewel)
        if jewel.is_cultivated:
            r_lo, r_hi = je.THE_ADORNED_RARE_EFFECT_RANGE
            if t != "chase":
                errs.append(f"The Adorned (Cultivated) is Chase-tier only (100+ Div); not allowed in {t!r}")
            errs.extend(
                validate_unique_rolls(
                    "The Adorned (Cultivated)",
                    [UniqueRoll("rare_effect_pct", jewel.rare_effect_pct, r_lo, r_hi)],
                    t,
                )
            )
            return errs
        lo, hi = je.THE_ADORNED_EFFECT_RANGE
        errs.extend(
            validate_unique_rolls(
                "The Adorned",
                [UniqueRoll("effect_pct", jewel.effect_pct, lo, hi)],
                t,
            )
        )
        return errs
    if isinstance(jewel, je.HeroicTragedyJewel):
        return je.validate_jewel_mechanics(jewel)
    if isinstance(jewel, je.UndyingHateJewel):
        errs = je.validate_jewel_mechanics(jewel)
        rolls: list[UniqueRoll] = []
        for r in jewel.desecrated_mods:
            spec = je.UNDYING_HATE_DESECRATED_MODS.get(r.mod_key)
            if spec is not None and spec.min_val <= float(r.value) <= spec.max_val:
                rolls.append(UniqueRoll(r.mod_key, float(r.value), spec.min_val, spec.max_val))
        if rolls:
            errs.extend(validate_unique_rolls("Undying Hate", rolls, t))
        return errs
    if isinstance(jewel, je.VoicesJewel):
        errs = je.validate_jewel_mechanics(jewel)
        if t != "chase":
            errs.append(f"Voices (215+ Div) is Chase-tier only; not allowed in {t!r}")
        return errs
    if isinstance(jewel, je.SplitPersonalityJewel):
        return je.validate_jewel_mechanics(jewel)
    if isinstance(jewel, je.PaleSovereignsDemandJewel):
        errs = je.validate_jewel_mechanics(jewel)
        if jewel.greater_affinity is not None and t in ("early", "mid"):
            errs.append(f"Pale Sovereign's Demand with Greater Affinity (30+ Div) requires late/chase; got {t!r}")
        elif t == "early":
            errs.append(f"Pale Sovereign's Demand (9+ Div) requires mid/late/chase; got {t!r}")
        return errs
    if isinstance(jewel, je.StandardRareJewel):
        errors = list(je.validate_standard_rare_jewel_publishability(jewel, tier=t))
        if t == "early" and len(jewel.mods) > EARLY_JEWEL_MAX_MODS:
            errors.append(
                f"StandardRareJewel ({jewel.base_type}): {len(jewel.mods)} desired mods exceeds "
                f"early max {EARLY_JEWEL_MAX_MODS}"
            )
        bmap = je.load_standard_rare_jewel_pool().get(jewel.base_type, {})
        rolls: list[UniqueRoll] = []
        for mod in jewel.mods:
            spec = bmap.get(je.canonical_rare_jewel_stat_key(mod.stat_key))
            if spec is not None and spec.min_val <= float(mod.value) <= spec.max_val:
                rolls.append(UniqueRoll(mod.stat_key, float(mod.value), spec.min_val, spec.max_val))
        return errors + validate_unique_rolls(f"StandardRareJewel ({jewel.base_type})", rolls, t)
    if isinstance(jewel, je.HeartOfTheWellJewel):
        specs = {**je.HEART_OF_THE_WELL_PREFIXES, **je.HEART_OF_THE_WELL_SUFFIXES}
        rolls, errors = [], []
        for r in (*jewel.prefixes, *jewel.suffixes):
            spec = specs.get(r.mod_key)
            if spec is None:
                errors.append(f"Heart of the Well: unknown mod {r.mod_key!r}")
                continue
            rolls.append(UniqueRoll(r.mod_key, r.value, spec.min_val, spec.max_val))
        return errors + validate_unique_rolls("Heart of the Well", rolls, t)
    if isinstance(jewel, je.AgainstTheDarknessJewel):
        rolls, errors = [], []
        for r in jewel.mods:
            spec = je.AGAINST_THE_DARKNESS_MODS.get(r.mod_key)
            if spec is None:
                errors.append(f"Against the Darkness: unknown mod {r.mod_key!r}")
                continue
            rolls.append(UniqueRoll(r.mod_key, r.value, spec.min_val, spec.max_val))
        return errors + validate_unique_rolls("Against the Darkness", rolls, t)
    if isinstance(jewel, je.TimeLostJewel):
        rolls = _effect_rolls(jewel)
        caps = {r.name: TIME_LOST_EFFECT_CAP[t] for r in rolls}
        grants = [(g, False) for g in (*jewel.small_grants, *jewel.notable_grants)]
        if jewel.desecrated_mod is not None:
            grants.append((jewel.desecrated_mod, True))
        errors: list[str] = []
        for g, desecrated in grants:
            spec = je.resolve_time_lost_grant_spec(g, base_type=jewel.base_type, is_desecrated=desecrated)
            if spec is None:
                errors.append(f"Time-Lost {jewel.base_type}: grant {g.stat_key!r} not resolvable in PoE2DB")
                continue
            rolls.append(UniqueRoll(f"{g.stat_key} ({spec.name})", g.value, spec.min_val, spec.max_val))
        return errors + validate_unique_rolls(f"Time-Lost {jewel.base_type}", rolls, t, caps=caps)
    if isinstance(jewel, je.FleshCrucibleJewel):
        lo, hi = je.FLESH_CRUCIBLE_PENALTIES[jewel.penalty_type]
        return validate_unique_rolls(
            "Flesh Crucible", [UniqueRoll(jewel.penalty_type, jewel.penalty_pct, lo, hi, higher_is_better=False)], t
        )
    if isinstance(jewel, je.ControlledMetamorphosisJewel):
        lo, hi = je.CONTROLLED_METAMORPHOSIS_ELE_RES_RANGE
        roll = UniqueRoll("all_ele_res_penalty", jewel.all_ele_res_penalty, lo, hi)
        return validate_unique_rolls("Controlled Metamorphosis", [roll], t)
    return []


# ===========================================================================
# PoE2 1.0+ Special-Mod Legality & Tier-Budget Validators
# (PoB2 `Classes/Item.lua` & `special_mods_spec.json`)
# ===========================================================================

#: Allowed Essence tiers by stage (`special_mods_spec.json:essence_crafting_rules.stage_gating_recommendation`).
ESSENCE_ALLOWED_TIERS: dict[str, frozenset[str]] = {
    "campaign": frozenset(),
    "early": frozenset({"lesser"}),
    "mid": frozenset({"lesser", "regular"}),
    "late": frozenset({"lesser", "regular", "greater"}),
    "chase": frozenset({"lesser", "regular", "greater", "perfect", "corrupted"}),
}
_KNOWN_ESSENCE_TIERS: frozenset[str] = frozenset({"lesser", "regular", "greater", "perfect", "corrupted"})

#: Item classes that cannot be corrupted (`Classes/Item.lua:1913`: `Flask`, `Charm`, `Transcendent Limb`).
UNCORRUPTIBLE_ITEM_CLASSES: frozenset[str] = frozenset(
    {"Flask", "Life Flasks", "Mana Flasks", "Utility Flasks", "Charm", "Charms", "Transcendent Limb"}
)
_UNCORRUPTIBLE_ITEM_CLASSES_LOWER: frozenset[str] = frozenset(c.lower() for c in UNCORRUPTIBLE_ITEM_CLASSES)
_FLASK_ITEM_CLASSES: frozenset[str] = frozenset({"Flask", "Life Flasks", "Mana Flasks", "Utility Flasks"})
_FLASK_ITEM_CLASSES_LOWER: frozenset[str] = frozenset(c.lower() for c in _FLASK_ITEM_CLASSES)
_CHARM_ITEM_CLASSES: frozenset[str] = frozenset({"Charm", "Charms"})
_CHARM_ITEM_CLASSES_LOWER: frozenset[str] = frozenset(c.lower() for c in _CHARM_ITEM_CLASSES)


def _normalize_affix_gen(affix: Any) -> str | None:
    raw = getattr(affix, "gen", None)
    if not isinstance(raw, str):
        return None
    norm = raw.strip().lower()
    if norm in ("p", "prefix"):
        return "P"
    if norm in ("s", "suffix"):
        return "S"
    return None


def validate_desecrated_affix_policy(tier: str, affixes: Sequence[Any]) -> list[str]:
    """Validate Desecrated/Abyssal affixes on a rare item (`Classes/Item.lua:735-736,1845`; `Data/ModVeiled.lua`).

    Enforces:
    - Disallowed in ``campaign``, ``early``, and ``mid`` stages (matches ``GENERIC_ONLY_RARE_TIERS``).
    - At most 1 Desecrated affix per item.
    - Desecrated affixes count toward the standard 3P/3S rare item affix cap.
    """
    t = _rare_tier(tier)
    errors: list[str] = []
    desecrated = [a for a in affixes if bool(getattr(a, "is_desecrated", False))]
    if not desecrated:
        return errors
    if t in GENERIC_ONLY_RARE_TIERS:
        errors.append(f"Desecrated affixes are disallowed in {t} (allowed in late/chase only)")
    if len(desecrated) > 1:
        errors.append(f"Item has {len(desecrated)} Desecrated affixes; maximum is 1 per rare item")
    p_cnt = 0
    s_cnt = 0
    for idx, a in enumerate(affixes):
        g = _normalize_affix_gen(a)
        if g == "P":
            p_cnt += 1
        elif g == "S":
            s_cnt += 1
        else:
            errors.append(f"Affix[{idx}] has unrecognized/missing gen {getattr(a, 'gen', None)!r}")
    if p_cnt > 3 or s_cnt > 3:
        errors.append(f"Desecrated affix exceeds 3P/3S rare cap ({p_cnt}P/{s_cnt}S)")
    return errors


def validate_essence_policy(tier: str, essence_tier: str) -> list[str]:
    """Validate Essence crafting tier against stage policy (`Data/Essence.lua`, `special_mods_spec.json`).

    Stage gating: early=Lesser, mid=Lesser/Regular, late=Lesser/Regular/Greater,
    chase=Lesser/Regular/Greater/Perfect/Corrupted; campaign disallows all Essence crafts.
    """
    t = _rare_tier(tier)
    et = str(essence_tier).strip().lower()
    if et not in _KNOWN_ESSENCE_TIERS:
        return [f"Unknown essence tier {essence_tier!r}; expected one of {sorted(_KNOWN_ESSENCE_TIERS)}"]
    allowed = ESSENCE_ALLOWED_TIERS[t]
    if et not in allowed:
        return [f"Essence tier {essence_tier!r} is disallowed in {t} (allowed: {sorted(allowed) or ['none']})"]
    return []


def validate_corruption_policy(
    tier: str,
    item_class: str,
    is_corrupted: bool,
    is_sanctified: bool,
    corrupted_implicit_lines: Sequence[str] = (),
) -> list[str]:
    """Validate corruption legality (`Classes/Item.lua:1913`: not sanctified, not Flask/Charm/Transcendent Limb)."""
    t = _rare_tier(tier)
    errors: list[str] = []
    has_imp = any(str(ln).strip() for ln in corrupted_implicit_lines)
    if has_imp and not is_corrupted:
        errors.append("Item has corrupted_implicit_lines but is_corrupted=False")
    if not (is_corrupted or has_imp):
        return errors
    if is_sanctified:
        errors.append("Sanctified items cannot be corrupted (Classes/Item.lua:1913)")
    cls = str(item_class).strip()
    if cls.lower() in _UNCORRUPTIBLE_ITEM_CLASSES_LOWER:
        errors.append(f"Item class {cls!r} cannot be corrupted (Classes/Item.lua:1913)")
    if t == "campaign":
        errors.append("Corrupted items and corrupted implicits are disallowed in campaign")
    return errors


def validate_flask_charm_policy(
    tier: str,
    item_class: str,
    affixes: Sequence[Any],
    *,
    quality: int = 0,
) -> list[str]:
    """Validate Magic Flask / Charm affix limits (max 1P/1S) and Charm quality=0 (`Classes/Item.lua:1985`)."""
    _rare_tier(tier)
    cls = str(item_class).strip()
    cls_low = cls.lower()
    is_flask = cls_low in _FLASK_ITEM_CLASSES_LOWER
    is_charm = cls_low in _CHARM_ITEM_CLASSES_LOWER
    if not (is_flask or is_charm):
        return []
    errors: list[str] = []
    p_cnt = 0
    s_cnt = 0
    for idx, a in enumerate(affixes):
        g = _normalize_affix_gen(a)
        if g == "P":
            p_cnt += 1
        elif g == "S":
            s_cnt += 1
        else:
            errors.append(f"{cls}: affix[{idx}] has unrecognized/missing gen {getattr(a, 'gen', None)!r}")
    if p_cnt > 1 or s_cnt > 1:
        errors.append(f"{cls}: illegal affix counts {p_cnt}P/{s_cnt}S (max 1P/1S)")
    if isinstance(quality, bool) or not isinstance(quality, int):
        errors.append(f"{cls}: quality must be an integer (got {quality!r})")
        return errors
    q = quality
    if is_charm and q != 0:
        errors.append(f"{cls}: quality must be 0 (got {q}); Charms cannot gain quality (Classes/Item.lua:1985)")
    if is_flask and not (0 <= q <= 20):
        errors.append(f"{cls}: quality {q} outside legal range [0, 20]")
    return errors


@functools.lru_cache(maxsize=4096)
def _validate_affix_family_exclusivity_cached(
    affix_sig: tuple[tuple[str, str, tuple[str, ...], str], ...],
) -> tuple[str, ...]:
    from sebbuild_poe2.core import item_model as im

    errors: list[str] = []
    seen_fams: dict[str, int] = {}
    seen_sigs: dict[tuple[str, str], int] = {}
    for idx, (mod_name, side, raw_fams, text) in enumerate(affix_sig):
        fams = im.canonicalize_mod_families(raw_fams)
        for fam in fams:
            if fam in seen_fams:
                prev = seen_fams[fam]
                errors.append(
                    f"Duplicate canonical mod family {fam!r} on affix[{prev}] "
                    f"({affix_sig[prev][0]!r}) and affix[{idx}] ({mod_name!r})"
                )
            else:
                seen_fams[fam] = idx
        sig = im.normalize_mod_stat_signature(text)
        if sig and len(sig) >= 8:
            key = (side, sig)
            if key in seen_sigs:
                prev = seen_sigs[key]
                errors.append(
                    f"Duplicate normalized explicit mod {sig!r} ({side}) on affix[{prev}] "
                    f"({affix_sig[prev][0]!r}) and affix[{idx}] ({mod_name!r})"
                )
            else:
                seen_sigs[key] = idx
    return tuple(errors)


def validate_affix_family_exclusivity(affixes: Sequence[Any]) -> list[str]:
    """Fail-closed check ensuring no two explicit affixes share a canonical mod family or stat line.

    Canonicalizes PoB2 GGPK `group` names (`special_mods_1.0.json`) against PoE2DB `ModFamilyList`
    names (`mods_json/*.json`), blocking cross-source collisions such as natural
    `IncreasedAttackSpeed` + Essence `LocalIncreasedAttackSpeed` or Amulet natural `+3 Melee`
    + Ulaman desecrated `+1 All Skills` (`IncreaseSocketedGemLevel`).
    """
    if not affixes:
        return []
    sig = tuple(
        (
            str(getattr(a, "mod_name", "") or ""),
            str(getattr(a, "gen", "") or "").strip().upper(),
            tuple(str(f) for f in (getattr(a, "families", ()) or ())),
            str(getattr(a, "text", "") or ""),
        )
        for a in affixes
    )
    return list(_validate_affix_family_exclusivity_cached(sig))


# ---------------------------------------------------------------------------
# Wave 23: Serle's Triumph, Astrid's Creativity, Sanctification & Forgemarks
# ---------------------------------------------------------------------------


def effective_max_suffixes(*, has_serles_triumph: bool = False) -> int:
    """Maximum explicit suffixes allowed on a Rare item (4 with socket-bound Serle's Triumph)."""
    return 4 if has_serles_triumph else 3


def effective_crafted_mod_cap(*, has_astrids_creativity: bool = False) -> int:
    """Maximum crafted modifiers allowed (2 with socket-bound Astrid's Creativity)."""
    return 2 if has_astrids_creativity else 1


def validate_sanctification_policy(
    tier: str,
    is_corrupted: bool,
    is_sanctified: bool,
) -> list[str]:
    """Validate PoE2 1.0 Omen of Sanctification policy (Chase-only, mutually exclusive with corruption)."""
    t = _rare_tier(tier)
    if not is_sanctified:
        return []
    errors: list[str] = []
    if t != "chase":
        errors.append(f"Sanctified items are allowed in chase only (got {t})")
    if is_corrupted:
        errors.append("Sanctified items cannot also be corrupted (mutually exclusive irreversible finishers)")
    return errors


def validate_forgemark_policy(
    tier: str,
    forgemark_name: str,
    ilvl: int,
    *,
    has_existing_fractured: bool = False,
    bloodmark_count: int = 0,
) -> list[str]:
    """Validate Conquerors of Wraeclast Forgemark/Bloodmark legality against verified `poe2db.tw` rules."""
    t = _rare_tier(tier)
    errors: list[str] = []
    if has_existing_fractured:
        errors.append("Cannot apply a Forgemark to an item that already has a Fractured Modifier")
    if isinstance(bloodmark_count, bool) or not isinstance(bloodmark_count, int):
        errors.append(f"Invalid bloodmark_count {bloodmark_count!r} (must be int)")
    elif bloodmark_count > 1:
        errors.append(f"Item has {bloodmark_count} Bloodmarks; maximum is 1 per item (poe2db.tw/us/Forgemarks)")
    if isinstance(ilvl, bool) or not isinstance(ilvl, int):
        errors.append(f"Invalid Forgemark ilvl {ilvl!r} (must be int)")
    else:
        if t == "campaign" and ilvl > 35:
            errors.append(f"Campaign Forgemark ilvl {ilvl} exceeds Upgrading Forgemark limit (35)")
        if forgemark_name in ("Crimson Iron", "Scarlet Hide", "Vermilion Gold") and ilvl > 64:
            errors.append(f"{forgemark_name} cannot be used above item level 64 (got {ilvl})")
    return errors
