"""
User-confirmed publishing roll-realism policy shared by every SebBuildPOE2 build.

Published stages must assume gear a real player can buy or craft at that tier — never perfect rolls:

* Rare items (affix tiers, 1 = T1):
    Early  T3/T4 — zero T1, at most one T2
    Mid    T2/T3 — at most one T1
    Late   T2/T3 — at most one T1
    Chase  at most TWO T1 affixes per item (never 6/6 T1)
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

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from sebbuild_poe2.core import jewel_engine as je

TIERS: tuple[str, ...] = ("early", "mid", "late", "chase")

#: Earliest campaign act where passive-tree jewel sockets & jewels are allowed (Act 1 = 0 jewel sockets).
CAMPAIGN_JEWEL_MIN_ACT: int = 2
#: Max desired mods allowed on a campaign (Act 2–6) jewel (`StandardRareJewel` only, `early` roll caps).
CAMPAIGN_JEWEL_MAX_MODS: int = 1
#: Max desired mods allowed on an Early-tier `StandardRareJewel`.
EARLY_JEWEL_MAX_MODS: int = 2
#: Campaign jewel tiers accepted by `validate_jewel_roll_realism`.
CAMPAIGN_JEWEL_TIERS: tuple[str, ...] = ("campaign", "act2", "act3", "act4", "act5", "act6")

#: Max normalized roll position for continuous unique / jewel rolls.
UNIQUE_ROLL_POSITION_CAP: dict[str, float] = {"early": 0.55, "mid": 0.60, "late": 0.70, "chase": 0.80}

#: Rare affix tier density limits per item.
RARE_MAX_T1: dict[str, int] = {"early": 0, "mid": 1, "late": 1, "chase": 2}
RARE_MAX_T2: dict[str, int | None] = {"early": 1, "mid": None, "late": None, "chase": None}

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


def _infer_roll_step(min_val: float, max_val: float, value: float) -> float:
    """Infer roll step: `1.0` for integer ranges, or decimal precision (`0.1`, `0.01`, ...) for fractional bounds."""
    vals = (min_val, max_val, value)
    if all(abs(v - round(v)) <= _EPS for v in vals):
        return 1.0
    max_dec = 1
    for v in vals:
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
        return self.max_val - self.min_val <= _EPS

    @property
    def possible_values(self) -> int:
        if self.is_fixed:
            return 1
        return round((self.max_val - self.min_val) / self.effective_step) + 1

    @property
    def is_two_value(self) -> bool:
        """Discrete roll with exactly two outcomes (e.g. `2-3%`), exempt from the per-roll position cap."""
        return self.possible_values == 2

    @property
    def position(self) -> float:
        """Normalized `[0, 1]` quality of the roll (1.0 = best possible)."""
        if self.is_fixed:
            return 1.0
        pos = (self.value - self.min_val) / (self.max_val - self.min_val)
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
    variable = [r for r in rolls if not r.is_fixed]
    for r in rolls:
        lo, hi = min(r.min_val, r.max_val), max(r.min_val, r.max_val)
        if not (lo - _EPS <= r.value <= hi + _EPS):
            errors.append(f"{item_name}: {r.name}={r.value:g} outside roll range [{lo:g}, {hi:g}]")
            continue
        if r.is_fixed or r.name in ok:
            continue
        if not r.is_two_value and r.position > cap + _EPS:
            errors.append(
                f"{item_name}: {r.name}={r.value:g} is at roll position {r.position:.2f} > {t} cap {cap:.2f} "
                f"(range [{lo:g}, {hi:g}])"
            )
        if caps and r.name in caps:
            limit = caps[r.name]
            beyond = r.value > limit + _EPS if r.higher_is_better else r.value < limit - _EPS
            if beyond:
                errors.append(f"{item_name}: {r.name}={r.value:g} exceeds the {t} cap of {limit:g}")
    if len(variable) >= 2 and all(r.is_best for r in variable):
        vals = "/".join(f"{r.value:g}" for r in variable)
        errors.append(f"{item_name}: every variable roll is maxed ({vals}); all-max multi-roll items are unrealistic")
    return errors


def validate_named_unique(
    item_name: str, values: Mapping[str, float], tier: str, *, justified: Iterable[str] = ()
) -> list[str]:
    """Validate a unique from `UNIQUE_ROLL_RANGES` by roll name (adds Mageblood's absolute caps)."""
    ranges = UNIQUE_ROLL_RANGES.get(item_name)
    if ranges is None:
        raise KeyError(f"No PoE2DB roll ranges registered for {item_name!r}")
    errors: list[str] = []
    rolls = []
    for name, val in values.items():
        if name not in ranges:
            errors.append(f"{item_name}: unknown roll {name!r}; expected one of {sorted(ranges)}")
            continue
        lo, hi = ranges[name]
        rolls.append(
            UniqueRoll(name, float(val), lo, hi, higher_is_better=(item_name, name) not in LOWER_IS_BETTER_ROLLS)
        )
    caps: dict[str, float] = {}
    if item_name == "Mageblood":
        caps = {"duplicate_effect": MAGEBLOOD_DUPLICATE_EFFECT_CAP, "charm_slots": float(MAGEBLOOD_CHARM_SLOTS_CAP)}
    return errors + validate_unique_rolls(item_name, rolls, tier, caps=caps, justified=justified)


def validate_prism_of_belief(level_bonus: int, tier: str) -> list[str]:
    t = _tier(tier)
    limit = PRISM_OF_BELIEF_MAX_LEVEL[t]
    if int(level_bonus) > limit:
        return [f"Prism of Belief +{int(level_bonus)} not allowed in {t} (max +{limit}; +3 is Chase-only)"]
    return []


def validate_rare_tier_density(affix_tiers: Sequence[int], tier: str, *, item_name: str = "Rare item") -> list[str]:
    """Validate a rare item's affix tiers (1 = T1) against the tier's density policy."""
    t = _tier(tier)
    errors: list[str] = []
    n_t1 = sum(1 for x in affix_tiers if int(x) == 1)
    n_t2 = sum(1 for x in affix_tiers if int(x) == 2)
    if any(int(x) < 1 for x in affix_tiers):
        errors.append(f"{item_name}: affix tiers must be >= 1, got {list(affix_tiers)}")
    if n_t1 > RARE_MAX_T1[t]:
        errors.append(f"{item_name}: {n_t1} T1 affixes exceeds {t} max {RARE_MAX_T1[t]}")
    max_t2 = RARE_MAX_T2[t]
    if max_t2 is not None and n_t2 > max_t2:
        errors.append(f"{item_name}: {n_t2} T2 affixes exceeds {t} max {max_t2}")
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
        errors = list(je.validate_standard_rare_jewel_publishability(jewel))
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
    if isinstance(jewel, je.StandardRareJewel):
        errors = list(je.validate_standard_rare_jewel_publishability(jewel))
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
