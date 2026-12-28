"""
PoE2 1.0 Core Mechanics — single source of truth shared by every SebBuildPOE2 simulator & optimizer.

Every formula, constant and table in this module is transcribed from upstream `PathOfBuilding-PoE2` (`dev`) Lua
(`src/Data/Misc.lua`, `src/Modules/{Data,CalcSetup,CalcPerform,CalcDefence,CalcOffence,CalcTools,ConfigOptions}.lua`,
`src/Data/Skills/*.lua`, `src/Data/Bases/body.lua`) or from the committed PoE2DB 1.0 dumps in `data/poe2db_1.0/`
(`Quest_us.txt`, `Keywords.txt`). Source lines are cited inline so every number can be re-verified.

All functions are pure, deterministic and side-effect free. Percentages are passed as *fractions* (`0.30` = 30%)
unless a parameter name ends in `_pct`, mirroring the PoB2 Lua argument exactly.

Sections:
  1. Lua rounding helpers
  2. Character progression tiers, passive budgets & stage respec rules
  3. Base character stats
  4. PoE2 1.0 campaign permanent reward ledger (Acts 1-6) + Grand Expedition boons
  5. Vendored PoB2 monster tables & unified enemy profiles
  6. Hit / evade / deflect / armour / shifted mitigation / max-hit
  7. Critical hits, Lucky / Unlucky
  8. Leech
  9. Ailments, Bleed & Rage
 10. Spirit reservation, server-tick cooldowns & skill timing
 11. Damage immunity, resistance floors & keystone exclusivity
 12. Ordinary vs. Gemling skill quality registry
 13. Penetration floor & unified 5-type PoE2 1.0 damage pipeline
"""

from __future__ import annotations

import functools
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Literal

# ===========================================================================
# 1. Lua rounding helpers
# ===========================================================================


def lua_round(x: float) -> int:
    """PoB2 `round(val)` without decimals: `math.floor(val + 0.5)` (`src/Modules/Common.lua:732-738`).

    Note: this is *round-half-up* for every sign (e.g. `lua_round(-2.5) == -2`), unlike Python's banker's `round`.
    """
    return math.floor(x + 0.5)


def lua_round_dec(x: float, dec: int) -> float:
    """PoB2 `round(val, dec)`: `math.floor(val * 10^dec + 0.5) / 10^dec` (`Common.lua:732-735`)."""
    p = 10.0**dec
    return math.floor(x * p + 0.5) / p


def lua_floor_dec(x: float, dec: int) -> float:
    """PoB2 `floor(val, dec)`: `math.floor(val * 10^dec + 0.0001) / 10^dec` (`Common.lua:744-751`)."""
    p = 10.0**dec
    return math.floor(x * p + 0.0001) / p


def quality_stat_trunc(per_q: float, quality: int) -> int:
    """Gem quality stat value: `math.modf(stat[2] * quality)` truncation toward zero (`CalcTools.lua:166-173`)."""
    return int(math.modf(per_q * quality)[1])


# ===========================================================================
# 2. Character progression tiers, passive budgets & stage respec rules
# ===========================================================================

#: Character level reached at each Endgame publishing tier (user-confirmed).
TIER_LEVELS: dict[str, int] = {"Early": 75, "Mid": 85, "Late": 95, "Chase": 98}

#: Permanent quest passive points from Acts 1-6 (`Quest_us.txt:2250-2415`, 12 rewards x 2 points).
#: Olroth's Boon (+1, Grand Expedition) is ultra-chase and is NEVER included here — see `ExpeditionBoons`.
CAMPAIGN_QUEST_PASSIVES: int = 24

#: Ordered 10-stage plan shared by both builds.
STAGE_ORDER: tuple[str, ...] = (
    "Act 1",
    "Act 2",
    "Act 3",
    "Act 4",
    "Act 5",
    "Act 6",
    "Early",
    "Mid",
    "Late",
    "Chase",
)


def _canon_tier(tier: str) -> str:
    for k in TIER_LEVELS:
        if k.lower() == str(tier).strip().lower():
            return k
    raise KeyError(f"Unknown Endgame tier {tier!r}; expected one of {sorted(TIER_LEVELS)}")


def stage_passive_budget(tier: str, extra_asc_pts: int = 0) -> int:
    """Total regular passive points at an Endgame tier: `(level - 1) + 24 quest points + extra`.

    Base budgets are Early 98 / Mid 108 / Late 118 / Chase 121 (99 / 109 / 119 / 122 with `extra_asc_pts=1`).
    """
    if extra_asc_pts < 0:
        raise ValueError("extra_asc_pts must be >= 0")
    return (TIER_LEVELS[_canon_tier(tier)] - 1) + CAMPAIGN_QUEST_PASSIVES + int(extra_asc_pts)


def stage_transition_name(prev_stage: str, next_stage: str) -> str:
    """Canonical transition key used by `STAGE_RESPEC_LIMITS` (e.g. `"Act 6 → Early"`)."""
    return f"{prev_stage} → {next_stage}"


#: Maximum respec points per stage transition (`None` = unlimited). One respec point = one removed passive node OR
#: one attribute flip on a retained travel (+5 attribute) node, matching PoE2's per-node respec charge.
STAGE_RESPEC_LIMITS: dict[str, int | None] = {
    "Act 1 → Act 2": 0,
    "Act 2 → Act 3": 0,
    "Act 3 → Act 4": 0,
    "Act 4 → Act 5": 0,
    "Act 5 → Act 6": 0,
    "Act 6 → Early": 10,
    "Early → Mid": 10,
    "Mid → Late": None,
    "Late → Chase": None,
}


def _canon_transition(name: str) -> str:
    key = " ".join(str(name).replace("->", "→").replace("=>", "→").split())
    key = key.replace(" →", "→").replace("→ ", "→").replace("→", " → ")
    for k in STAGE_RESPEC_LIMITS:
        if k.lower() == key.lower():
            return k
    raise KeyError(f"Unknown stage transition {name!r}; expected one of {list(STAGE_RESPEC_LIMITS)}")


@dataclass(frozen=True)
class RespecReport:
    """Exact respec cost between two consecutive stage trees."""

    removed_nodes: frozenset[str]
    added_nodes: frozenset[str]
    travel_flips: frozenset[str]
    asc_removed_nodes: frozenset[str] = frozenset()
    ws_transfer_nodes: frozenset[str] = frozenset()
    ws_swap_nodes: frozenset[str] = frozenset()

    @property
    def removed_count(self) -> int:
        return len(self.removed_nodes)

    @property
    def travel_flip_count(self) -> int:
        return len(self.travel_flips)

    @property
    def asc_removed_count(self) -> int:
        return len(self.asc_removed_nodes)

    @property
    def ws_transfer_count(self) -> int:
        return len(self.ws_transfer_nodes)

    @property
    def ws_swap_count(self) -> int:
        return len(self.ws_swap_nodes)

    @property
    def combined_changed_nodes(self) -> frozenset[str]:
        """Deduplicated union of regular removals, ascendancy removals, travel flips, WS transfers, and WS1↔WS2 swaps."""
        return (
            self.removed_nodes
            | self.asc_removed_nodes
            | self.travel_flips
            | self.ws_transfer_nodes
            | self.ws_swap_nodes
        )

    @property
    def combined_changed_nodes_count(self) -> int:
        return len(self.combined_changed_nodes)

    @property
    def respec_points(self) -> int:
        """PoE2 respec charge: deduplicated count across removals, ascendancy removals, travel flips, and WS transfers."""
        return self.combined_changed_nodes_count


def measure_stage_respec(
    prev_nodes: Iterable[str | int],
    next_nodes: Iterable[str | int],
    prev_travel: Mapping[str | int, str] | None = None,
    next_travel: Mapping[str | int, str] | None = None,
    *,
    prev_asc_nodes: Iterable[str | int] | None = None,
    next_asc_nodes: Iterable[str | int] | None = None,
    prev_ws1_nodes: Iterable[str | int] | None = None,
    prev_ws2_nodes: Iterable[str | int] | None = None,
    next_ws1_nodes: Iterable[str | int] | None = None,
    next_ws2_nodes: Iterable[str | int] | None = None,
) -> RespecReport:
    """Measure node removals + travel-attribute flips on nodes allocated in BOTH stages.

    `prev_travel` / `next_travel` map travel (attribute) node IDs to the chosen attribute (`"str"`/`"dex"`/`"int"`).
    Optional `*_asc_nodes` and `*_ws1_nodes`/`*_ws2_nodes` extend the report to ascendancy removals and retained
    shared ↔ weapon-set transfers without double-counting any node that changed in multiple ways.
    Newly allocated nodes are free; only removals, flips, and WS transfers on retained nodes cost respec points.
    """
    prev = {str(n) for n in prev_nodes}
    nxt = {str(n) for n in next_nodes}
    pt = {str(k): str(v).lower() for k, v in (prev_travel or {}).items()}
    nt = {str(k): str(v).lower() for k, v in (next_travel or {}).items()}

    ws_transfers_set: set[str] = set()
    ws_swaps_set: set[str] = set()
    has_prev_ws = prev_ws1_nodes is not None or prev_ws2_nodes is not None
    has_next_ws = next_ws1_nodes is not None or next_ws2_nodes is not None
    if has_prev_ws or has_next_ws:
        p_ws1 = {str(n) for n in (prev_ws1_nodes or ())}
        p_ws2 = {str(n) for n in (prev_ws2_nodes or ())}
        n_ws1 = {str(n) for n in (next_ws1_nodes or ())}
        n_ws2 = {str(n) for n in (next_ws2_nodes or ())}
        prev_all = prev | p_ws1 | p_ws2
        nxt_all = nxt | n_ws1 | n_ws2
        kept = prev_all & nxt_all

        if has_prev_ws and has_next_ws:
            p_shared = prev - p_ws1 - p_ws2
            n_shared = nxt - n_ws1 - n_ws2

            def _ws_bucket(nid: str, sh: set[str], w1: set[str], w2: set[str]) -> str:
                if nid in w1:
                    return "ws1"
                if nid in w2:
                    return "ws2"
                if nid in sh:
                    return "shared"
                return "none"

            for nid in kept:
                b0 = _ws_bucket(nid, p_shared, p_ws1, p_ws2)
                b1 = _ws_bucket(nid, n_shared, n_ws1, n_ws2)
                if b0 != b1:
                    if {b0, b1} == {"ws1", "ws2"}:
                        ws_swaps_set.add(nid)
                    else:
                        ws_transfers_set.add(nid)
        else:
            # One-sided WS metadata (e.g. campaign -> Early): do not fabricate transfers for
            # nodes present in both regular trees, but DO charge nodes that cross between a
            # regular tree and WS-only on the other side.
            prev_ws_only = (p_ws1 | p_ws2) - prev
            next_ws_only = (n_ws1 | n_ws2) - nxt
            ws_transfers_set.update((prev & next_ws_only) | (prev_ws_only & nxt))
    else:
        prev_all = prev
        nxt_all = nxt
        kept = prev & nxt

    if prev_travel is not None and next_travel is not None:
        missing_next = sorted(n for n in kept if n in pt and n not in nt)
        missing_prev = sorted(n for n in kept if n in nt and n not in pt)
        if missing_next:
            raise ValueError(f"Retained travel nodes missing from next_travel: {missing_next}")
        if missing_prev:
            raise ValueError(f"Retained travel nodes missing from prev_travel: {missing_prev}")
    flips = frozenset(n for n in kept if n in pt and n in nt and pt[n] != nt[n])

    asc_removed: frozenset[str] = frozenset()
    if prev_asc_nodes is not None or next_asc_nodes is not None:
        p_asc = {str(n) for n in (prev_asc_nodes or ())}
        n_asc = {str(n) for n in (next_asc_nodes or ())}
        asc_removed = frozenset(p_asc - n_asc)

    return RespecReport(
        removed_nodes=frozenset(prev_all - nxt_all),
        added_nodes=frozenset(nxt_all - prev_all),
        travel_flips=flips,
        asc_removed_nodes=asc_removed,
        ws_transfer_nodes=frozenset(ws_transfers_set),
        ws_swap_nodes=frozenset(ws_swaps_set),
    )


class StageRespecError(ValueError):
    """Raised when a stage transition exceeds its user-confirmed respec budget."""


def assert_stage_respec_legal(transition_name: str, report: RespecReport) -> None:
    """Raise `StageRespecError` if `report` exceeds `STAGE_RESPEC_LIMITS[transition_name]`."""
    key = _canon_transition(transition_name)
    limit = STAGE_RESPEC_LIMITS[key]
    if limit is None:
        return
    if report.respec_points > limit:
        extras: list[str] = []
        if report.asc_removed_count:
            extras.append(f"{report.asc_removed_count} ascendancy removed")
        if report.ws_transfer_count:
            extras.append(f"{report.ws_transfer_count} WS transfers")
        if report.ws_swap_count:
            extras.append(f"{report.ws_swap_count} WS swaps")
        detail = f" + {' + '.join(extras)}" if extras else ""
        raise StageRespecError(
            f"{key}: {report.respec_points} respec points ({report.removed_count} removed nodes + "
            f"{report.travel_flip_count} travel flips{detail}) exceeds limit {limit}"
        )


# ===========================================================================
# 3. Base character stats
# ===========================================================================

#: `data.characterConstants` (`Misc.lua:284-297`, `:382`) and `data.misc` (`Data.lua:250-273`).
BASE_EVASION: int = 7
LIFE_PER_LEVEL: int = 12
MANA_PER_LEVEL: int = 4
ACCURACY_PER_LEVEL: int = 6
LIFE_PER_STRENGTH: int = 2  # `CalcPerform.lua:705`
MANA_PER_INTELLIGENCE: int = 2  # `CalcPerform.lua:715`
ACCURACY_PER_DEXTERITY: int = 6  # `Data.lua:250` AccuracyPerDexBase
BASE_WALK_SPEED_INTERNAL: int = 37  # `Misc.lua:382` `base_speed`
BASE_WALK_SPEED_MPS: float = 3.7
BASE_MANA_REGEN_PCT_PER_S: float = 240 / 60  # 4.0 %/s (`Misc.lua:285`, `Data.lua:271`)
BASE_ES_RECHARGE_PCT_PER_S: float = 750 / 60  # 12.5 %/s (`Misc.lua:284`, `Data.lua:272`)
BASE_ES_RECHARGE_DELAY_S: float = 4.0  # `Data.lua:273`
BASE_CRIT_DAMAGE_BONUS_PCT: int = 100  # `Misc.lua:297`
PLAYER_MAX_PHYS_DR: float = 0.90  # `maximum_physical_damage_reduction_%`
BASE_MAX_RES_PCT: int = 75

#: Body armour base Movement Speed penalty in percentage points (`Data/Bases/body.lua` `MovementPenalty`,
#: applied as `MovementSpeed BASE -penalty` in `Classes/Item.lua:2783-2784`). Hybrid `str_dex_int` bases vary
#: between 3 and 4 per base and are intentionally omitted.
BODY_ARMOUR_MS_PENALTY: dict[str, int] = {"ar": -5, "ar_ev": -4, "ar_es": -4, "ev": -3, "es": -3, "ev_es": -3}


@dataclass(frozen=True)
class BaseStats:
    life: int
    mana: int
    accuracy: int
    evasion: int
    walk_speed_mps: float = BASE_WALK_SPEED_MPS
    mana_regen_pct_per_s: float = BASE_MANA_REGEN_PCT_PER_S
    es_recharge_pct_per_s: float = BASE_ES_RECHARGE_PCT_PER_S
    es_recharge_delay_s: float = BASE_ES_RECHARGE_DELAY_S


def base_stats(level: int, strength: int = 0, dexterity: int = 0, intelligence: int = 0) -> BaseStats:
    """Un-modified base pools (`CalcSetup.lua:969-977` + attribute bonuses `CalcPerform.lua:694-718`).

    Life `16 + 12*L + 2*Str`, Mana `30 + 4*L + 2*Int`, Accuracy `6*(L-1) + 6*Dex`, Evasion `7`.
    """
    lv = max(1, min(100, int(level)))
    return BaseStats(
        life=16 + LIFE_PER_LEVEL * lv + LIFE_PER_STRENGTH * int(strength),
        mana=30 + MANA_PER_LEVEL * lv + MANA_PER_INTELLIGENCE * int(intelligence),
        accuracy=ACCURACY_PER_LEVEL * (lv - 1) + ACCURACY_PER_DEXTERITY * int(dexterity),
        evasion=BASE_EVASION,
    )


# ===========================================================================
# 4. Campaign permanent reward ledger (PoE2DB 1.0 `Quest_us.txt:2250-2415`, `:90-280`)
# ===========================================================================

#: PoB2 default `resistancePenalty` after Act 6 (`CalcSetup.lua:980-983`): -60% Fire/Cold/Lightning, 0% Chaos.
CAMPAIGN_ELE_RES_PENALTY_PCT: int = -60
#: PoB2 `ConfigOptions.lua:113` per-act campaign elemental resistance penalties (Acts 1-6: 0% to -50%, Endgame: -60%).
CAMPAIGN_ACT_ELE_RES_PENALTY_PCT: dict[int, int] = {
    1: 0,
    2: -10,
    3: -20,
    4: -30,
    5: -40,
    6: -50,
}
#: Priority-1 PoE2 1.0 support gem tier minimum unlock levels (Tier 1..5).
SUPPORT_TIER_MIN_LEVEL: dict[int, int] = {1: 1, 2: 22, 3: 41, 4: 45, 5: 55}


def act_ele_res_penalty_pct(act_num: int | None) -> int:
    """Return the PoE2 1.0 elemental resistance penalty for a campaign act (1..6) or endgame (`None` -> -60)."""
    if act_num is None:
        return CAMPAIGN_ELE_RES_PENALTY_PCT
    return CAMPAIGN_ACT_ELE_RES_PENALTY_PCT.get(int(act_num), CAMPAIGN_ELE_RES_PENALTY_PCT)


CAMPAIGN_CHAOS_RES_PENALTY_PCT: int = 0
CAMPAIGN_SPIRIT: int = 100  # King in the Mists 30 + Ignagduk 30 + Blighted Revulsion 40
CAMPAIGN_FLAT_LIFE: int = 20  # Candlemass
CAMPAIGN_INC_LIFE_PCT: int = 5  # Mysterious Vial (Cisterns)
CAMPAIGN_INC_MANA_PCT: int = 5  # Eye of Hinekora (Navali)
CAMPAIGN_FIXED_RES_PCT: dict[str, int] = {"fire": 10, "cold": 10, "lightning": 10}  # Blackjaw / Beira / Garukhan

_CHOICE_VALUES: dict[str, frozenset[str]] = {
    "clan_relic": frozenset({"kabala", "sun"}),
    "venom_draught": frozenset({"stone", "veil", "clarity"}),
    "karui_lesson": frozenset({"kaom", "rakiata"}),
    "tattoo_ngamahu": frozenset({"fire_res", "str"}),
    "tattoo_tasalio": frozenset({"cold_res", "int"}),
    "tattoo_tawhoa": frozenset({"light_res", "dex"}),
    "goddess_of_justice": frozenset({"life_flask", "mana_flask"}),
}


@dataclass(frozen=True)
class CampaignChoices:
    """Mutually exclusive Act 1-6 permanent reward choices (each validated on construction)."""

    clan_relic: Literal["kabala", "sun"] = "kabala"
    venom_draught: Literal["stone", "veil", "clarity"] = "stone"
    karui_lesson: Literal["kaom", "rakiata"] = "kaom"
    tattoo_ngamahu: Literal["fire_res", "str"] = "fire_res"
    tattoo_tasalio: Literal["cold_res", "int"] = "cold_res"
    tattoo_tawhoa: Literal["light_res", "dex"] = "light_res"
    goddess_of_justice: Literal["life_flask", "mana_flask"] = "life_flask"

    def __post_init__(self) -> None:
        for fname, allowed in _CHOICE_VALUES.items():
            val = getattr(self, fname)
            if val not in allowed:
                raise ValueError(f"CampaignChoices.{fname}={val!r} not in {sorted(allowed)}")


@dataclass(frozen=True)
class ExpeditionBoons:
    """Grand Expedition boons (`Quest_us.txt:898-910`). Ultra-chase: ALL default to False in every tier."""

    olroth: bool = False  # +1 Weapon Set Passive Skill Point (NOT a regular passive point)
    vorana: bool = False  # +5% to all Elemental Resistances
    uhtred: bool = False  # +10 Spirit
    medved: bool = False  # 5% increased maximum Life and Mana


#: Zero boons assumed for every Endgame tier (user-confirmed).
DEFAULT_ENDGAME_BOONS: ExpeditionBoons = ExpeditionBoons()


@dataclass(frozen=True)
class CampaignRewards:
    """Resolved permanent stat ledger after Act 6 (+ optional Grand Expedition boons)."""

    passive_points: int
    spirit: int
    flat_life: int
    inc_life_pct: int
    inc_mana_pct: int
    res_pct: dict[str, int]  # raw quest resistances before the Act-6 penalty
    net_res_pct: dict[str, int]  # after the -60% Ele penalty (chaos penalty 0)
    ele_res_penalty_pct: int
    weapon_set_passive_points: int = 0  # +1 from Olroth's Boon (`Quest_us.txt:898-901`)
    strength: int = 0
    dexterity: int = 0
    intelligence: int = 0
    charm_slots: int = 0
    inc_charm_charges_gained_pct: int = 0
    inc_charm_duration_pct: int = 0
    inc_stun_threshold_pct: int = 0
    inc_ele_ailment_threshold_pct: int = 0
    inc_mana_regen_pct: int = 0
    inc_global_defences_pct: int = 0  # Kaom: Armour, Evasion and Energy Shield
    armour_applies_to_ele_pct: int = 0  # Rakiata
    deflection_pct_of_evasion: int = 0  # Rakiata
    faster_es_recharge_start_pct: int = 0  # Rakiata
    inc_life_flask_recovery_pct: int = 0
    inc_mana_flask_recovery_pct: int = 0
    boons: ExpeditionBoons = field(default_factory=ExpeditionBoons)


@functools.lru_cache(maxsize=256)
def _resolve_campaign_rewards_cached(
    choices: CampaignChoices | None,
    boons: ExpeditionBoons,
    act_num: int | None,
) -> CampaignRewards:
    c = choices if choices is not None else CampaignChoices()
    act = None if act_num is None else int(act_num)
    if act is None:
        res = dict(CAMPAIGN_FIXED_RES_PCT)
    else:
        res = {
            "fire": 10 if act >= 3 else 0,
            "cold": 10 if act >= 1 else 0,
            "lightning": 10 if act >= 2 else 0,
        }
    res["chaos"] = 0
    strength = dexterity = intelligence = 0
    if act is None or act >= 4:
        if c.tattoo_ngamahu == "fire_res":
            res["fire"] += 5
        else:
            strength += 5
        if c.tattoo_tasalio == "cold_res":
            res["cold"] += 5
        else:
            intelligence += 5
        if c.tattoo_tawhoa == "light_res":
            res["lightning"] += 5
        else:
            dexterity += 5

    passive_points = CAMPAIGN_QUEST_PASSIVES
    weapon_set_passive_points = 1 if boons.olroth else 0
    spirit = CAMPAIGN_SPIRIT + (10 if boons.uhtred else 0)
    inc_life = CAMPAIGN_INC_LIFE_PCT + (5 if boons.medved else 0)
    inc_mana = CAMPAIGN_INC_MANA_PCT + (5 if boons.medved else 0)
    if boons.vorana:
        for k in ("fire", "cold", "lightning"):
            res[k] += 5

    ele_res_penalty = act_ele_res_penalty_pct(act)
    net = {k: v + (ele_res_penalty if k != "chaos" else CAMPAIGN_CHAOS_RES_PENALTY_PCT) for k, v in res.items()}
    rakiata = c.karui_lesson == "rakiata"
    return CampaignRewards(
        passive_points=passive_points,
        spirit=spirit,
        flat_life=CAMPAIGN_FLAT_LIFE,
        inc_life_pct=inc_life,
        inc_mana_pct=inc_mana,
        res_pct=res,
        net_res_pct=net,
        ele_res_penalty_pct=ele_res_penalty,
        weapon_set_passive_points=weapon_set_passive_points,
        strength=strength,
        dexterity=dexterity,
        intelligence=intelligence,
        charm_slots=1,
        inc_charm_charges_gained_pct=30 if c.clan_relic == "kabala" else 0,
        inc_charm_duration_pct=30 if c.clan_relic == "sun" else 0,
        inc_stun_threshold_pct=25 if c.venom_draught == "stone" else 0,
        inc_ele_ailment_threshold_pct=30 if c.venom_draught == "veil" else 0,
        inc_mana_regen_pct=25 if c.venom_draught == "clarity" else 0,
        inc_global_defences_pct=30 if c.karui_lesson == "kaom" else 0,
        armour_applies_to_ele_pct=15 if rakiata else 0,
        deflection_pct_of_evasion=12 if rakiata else 0,
        faster_es_recharge_start_pct=12 if rakiata else 0,
        inc_life_flask_recovery_pct=30 if c.goddess_of_justice == "life_flask" else 0,
        inc_mana_flask_recovery_pct=30 if c.goddess_of_justice == "mana_flask" else 0,
        boons=boons,
    )


def resolve_campaign_rewards(
    choices: CampaignChoices | None = None,
    boons: ExpeditionBoons = DEFAULT_ENDGAME_BOONS,
    act_num: int | None = None,
) -> CampaignRewards:
    """Resolve the complete PoE2 1.0 Acts 1-6 permanent reward ledger for a set of choices.

    With all three resistance tattoos and zero boons the net Elemental Resistance is `-60 + 10 + 5 = -45%`.
    Rakiata's Lesson grants ALL three effects (15% Armour→Ele, Deflection = 12% of Evasion, 12% faster ES start).
    Olroth's Boon (`Quest_us.txt:898-901`) grants +1 Weapon Set Passive Skill Point (`weapon_set_passive_points`),
    leaving regular quest `passive_points == 24`.

    When ``act_num`` is set (1..6), only campaign rewards earned up to that act are included: Act 1 Beira
    (+10% Cold), Act 2 Garukhan (+10% Lightning), Act 3 Blackjaw (+10% Fire), and Act 4+ Halls of the Dead
    tattoos; the per-act elemental resistance penalty from ``act_ele_res_penalty_pct(act_num)`` applies instead of
    the endgame -60%. ``act_num=None`` preserves the full Act-6/endgame ledger exactly.
    """
    act = None if act_num is None else int(act_num)
    cached = _resolve_campaign_rewards_cached(choices, boons, act)
    # Return a defensive copy so callers mutating res_pct / net_res_pct cannot corrupt the cache.
    return CampaignRewards(
        passive_points=cached.passive_points,
        spirit=cached.spirit,
        flat_life=cached.flat_life,
        inc_life_pct=cached.inc_life_pct,
        inc_mana_pct=cached.inc_mana_pct,
        res_pct=dict(cached.res_pct),
        net_res_pct=dict(cached.net_res_pct),
        ele_res_penalty_pct=cached.ele_res_penalty_pct,
        weapon_set_passive_points=cached.weapon_set_passive_points,
        strength=cached.strength,
        dexterity=cached.dexterity,
        intelligence=cached.intelligence,
        charm_slots=cached.charm_slots,
        inc_charm_charges_gained_pct=cached.inc_charm_charges_gained_pct,
        inc_charm_duration_pct=cached.inc_charm_duration_pct,
        inc_stun_threshold_pct=cached.inc_stun_threshold_pct,
        inc_ele_ailment_threshold_pct=cached.inc_ele_ailment_threshold_pct,
        inc_mana_regen_pct=cached.inc_mana_regen_pct,
        inc_global_defences_pct=cached.inc_global_defences_pct,
        armour_applies_to_ele_pct=cached.armour_applies_to_ele_pct,
        deflection_pct_of_evasion=cached.deflection_pct_of_evasion,
        faster_es_recharge_start_pct=cached.faster_es_recharge_start_pct,
        inc_life_flask_recovery_pct=cached.inc_life_flask_recovery_pct,
        inc_mana_flask_recovery_pct=cached.inc_mana_flask_recovery_pct,
        boons=cached.boons,
    )


# ===========================================================================
# 5. Vendored PoB2 monster tables & unified enemy profiles
# ===========================================================================

# fmt: off
# PoB2 `src/Data/Misc.lua:6` (`data.monsterEvasionTable`), index = monster level 1..100.
MONSTER_EVASION_TABLE: tuple[int, ...] = (
    24, 30, 36, 43, 49, 56, 63, 70, 77, 84, 91, 98, 105, 113, 120, 128, 136, 144, 152, 160, 168, 176, 185, 193,
    202, 211, 220, 229, 238, 247, 257, 266, 276, 286, 296, 306, 316, 326, 337, 347, 358, 369, 380, 391, 403,
    414, 426, 438, 449, 462, 474, 486, 499, 511, 524, 537, 551, 564, 578, 591, 605, 619, 634, 648, 663, 677,
    692, 708, 723, 738, 754, 770, 786, 803, 819, 836, 853, 870, 887, 905, 923, 941, 959, 977, 996, 1015, 1034,
    1053, 1073, 1093, 1113, 1133, 1154, 1174, 1195, 1217, 1238, 1260, 1282, 1304,
)

# PoB2 `src/Data/Misc.lua:7` (`data.monsterAccuracyTable`), index = monster level 1..100.
MONSTER_ACCURACY_TABLE: tuple[int, ...] = (
    32, 35, 39, 43, 48, 52, 57, 62, 67, 72, 78, 84, 90, 96, 103, 110, 117, 124, 132, 140, 149, 158, 167, 176,
    186, 196, 207, 218, 230, 242, 254, 267, 281, 295, 309, 325, 340, 356, 373, 391, 409, 428, 447, 468, 489,
    511, 533, 557, 581, 606, 632, 659, 688, 717, 747, 778, 810, 844, 878, 914, 951, 990, 1030, 1071, 1114, 1158,
    1204, 1251, 1300, 1351, 1403, 1457, 1514, 1572, 1632, 1694, 1758, 1824, 1893, 1964, 2038, 2114, 2192, 2273,
    2357, 2444, 2534, 2626, 2722, 2821, 2923, 3029, 3138, 3251, 3368, 3488, 3613, 3741, 3874, 4011,
)

# PoB2 `src/Data/Misc.lua:8` (`data.monsterLifeTable`), index = monster level 1..100.
MONSTER_LIFE_TABLE: tuple[int, ...] = (
    15, 20, 24, 28, 33, 38, 45, 50, 58, 67, 78, 89, 103, 118, 134, 158, 178, 200, 224, 249, 276, 305, 335, 366,
    400, 434, 472, 510, 551, 593, 637, 683, 731, 790, 853, 921, 995, 1074, 1160, 1253, 1353, 1462, 1578, 1705,
    1841, 1967, 2101, 2244, 2395, 2556, 2726, 2909, 3102, 3307, 3525, 3756, 4002, 4264, 4540, 4834, 5147, 5478,
    5829, 6203, 6555, 7079, 7646, 8257, 8918, 11148, 11984, 12882, 13849, 14887, 18609, 20005, 21505, 23118,
    24852, 31065, 31997, 32956, 33945, 34963, 36012, 37093, 38206, 39352, 40532, 41748, 43001, 44291, 45619,
    46988, 48398, 49850, 51345, 52885, 54472, 56106,
)

# PoB2 `src/Data/Misc.lua:12` (`data.monsterArmourTable`), index = monster level 1..100.
MONSTER_ARMOUR_TABLE: tuple[int, ...] = (
    3, 6, 8, 10, 13, 16, 19, 22, 26, 30, 34, 39, 43, 49, 54, 60, 67, 73, 81, 89, 97, 106, 116, 126, 137, 149,
    161, 174, 189, 204, 220, 237, 255, 274, 295, 317, 340, 364, 391, 418, 448, 479, 512, 547, 585, 624, 666,
    711, 758, 808, 861, 917, 976, 1039, 1105, 1176, 1250, 1329, 1412, 1500, 1594, 1692, 1796, 1906, 2023, 2146,
    2276, 2413, 2558, 2712, 2874, 3044, 3225, 3416, 3617, 3829, 4053, 4290, 4540, 4803, 5081, 5375, 5684, 6011,
    6355, 6718, 7101, 7505, 7930, 8379, 8852, 9351, 9877, 10431, 11015, 11630, 12279, 12962, 13682, 14441,
)

# PoB2 `src/Data/Misc.lua:13` (`data.monsterAilmentThresholdTable`), index = monster level 1..100.
MONSTER_AILMENT_THRESHOLD_TABLE: tuple[int, ...] = (
    15, 20, 24, 28, 34, 39, 46, 52, 60, 70, 81, 95, 110, 126, 144, 171, 193, 218, 245, 275, 306, 340, 376, 413,
    455, 497, 543, 590, 641, 695, 752, 812, 874, 950, 1033, 1123, 1220, 1326, 1442, 1568, 1705, 1854, 2015,
    2192, 2384, 2564, 2757, 2966, 3188, 3426, 3681, 3955, 4247, 4560, 4895, 5254, 5638, 6049, 6489, 6959, 7462,
    8001, 8576, 9193, 9649, 10228, 10841, 11492, 12181, 18272, 19369, 20531, 21763, 23068, 34602, 36679, 38879,
    41212, 43685, 65527, 68415, 71303, 74191, 77079, 79967, 82855, 85743, 88631, 91519, 94407, 97295, 100183,
    103071, 105959, 108847, 111735, 114623, 117511, 120399, 123287,
)

# PoB2 `src/Data/Misc.lua:14` (`data.monsterPoiseThresholdTable`), index = monster level 1..100.
MONSTER_POISE_THRESHOLD_TABLE: tuple[int, ...] = (
    30, 40, 48, 57, 67, 79, 93, 106, 122, 142, 165, 192, 220, 254, 290, 344, 390, 437, 488, 542, 599, 659, 724,
    791, 862, 937, 1015, 1097, 1183, 1273, 1367, 1464, 1567, 1660, 1758, 1864, 1976, 2093, 2219, 2352, 2494,
    2644, 2804, 2971, 3150, 3369, 3598, 3846, 4109, 4387, 4685, 5002, 5338, 5697, 6078, 6485, 6915, 7377, 7866,
    8386, 8940, 9528, 10153, 10819, 26703, 28651, 30662, 32890, 35192, 53405, 57263, 61392, 65810, 70537,
    106973, 114630, 122820, 131580, 140949, 213635, 225270, 236905, 248540, 260175, 271810, 283445, 295080,
    306715, 318350, 329985, 341620, 353255, 364890, 376525, 388160, 399795, 411430, 423065, 434700, 446335,
)

# PoB2 `src/Data/Misc.lua:15` (`data.monsterLeechResistanceTable`), index = monster level 1..100.
MONSTER_LEECH_RESISTANCE_BPS: tuple[int, ...] = (
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 248, 638, 987,
    1416, 1835, 2246, 2634, 3013, 3384, 3742, 4077, 4405, 4717, 5022, 5307, 5453, 5601, 5749, 5892, 6038, 6178,
    6314, 6453, 6586, 6718, 6848, 6973, 7097, 7218, 7336, 7453, 7565, 7674, 7781, 7884, 8003, 8119, 8227, 8332,
    8432, 8528, 8619, 8706, 8789, 8867, 8942, 9013, 9080, 9144, 9204, 9262, 9316, 9367, 9415, 9460, 9502, 9542,
    9579, 9613, 9645, 9675, 9703, 9729, 9752, 9775, 9795, 9814, 9831, 9847, 9861,
)
# fmt: on

#: `data.gameConstants` / `data.misc` / `data.monsterConstants` values used below.
MONSTER_MAX_PHYS_DR: float = 0.75  # `Misc.lua` monsterConstants `maximum_physical_damage_reduction_%`
LEECH_HIT_DAMAGE_CAP: float = 40_000.0  # `EffectiveMaxDamageForLeech` -> `data.misc.LeechDmgCap`
FREEZE_DAMAGE_SCALE: float = 2.1  # `FreezeDamageScale`
CHILL_EFFECT_MULTIPLIER: float = 100.0  # `ChillEffectMultiplier` (percent per 100% of threshold)
CHILL_MIN_MAGNITUDE: float = 0.30  # `data/poe2db_1.0/Keywords.txt:193-203` ("Chills smaller than 30% will be ignored")
CHILL_MAX_MAGNITUDE: float = 0.50  # `ChillMaxEffect`
SHOCK_CHANCE_MULTIPLIER: float = 0.25  # `ShockChanceMultiplier` 25 (percent)
IGNITE_CHANCE_MULTIPLIER: float = 0.20  # `IgniteChanceMultiplier` 20 (Flammability percent)
BASE_FLAMMABILITY_DURATION_S: float = 8.0  # `data.gameConstants.BaseFlammabilityDuration` (8s)
BASE_DEFLECT_DR: float = 0.40  # `BasePercentDamageDeflected`
DEFLECT_CHANCE_CAP: float = 0.95  # `data.misc.DeflectionChanceCap`
EVADE_CHANCE_CAP: float = 0.95  # `DefaultMaxEvadeChancePercent`
INEVITABLE_CRIT_BONUS_PER_REROLL: float = -0.50  # `data.inevitableCritDamageBonusPerReroll = -50`

#: PoB2 ConfigOptions.lua:2028-2185 "Is the enemy a Boss?" MORE modifiers (rounded by `ModDB:More` to 2 dp).
#: MonsterUnique2 `PoiseThreshold MORE 500` (x6); Map Boss `MORE 213` (x3.13); Pinnacle/Uber "Xesht" `MORE 838` (x9.38).
POISE_MORE_UNIQUE: float = 6.0
POISE_MORE_MAP_BOSS: float = lua_round_dec(6.0 * 3.13, 2)  # 18.78
POISE_MORE_PINNACLE: float = lua_round_dec(6.0 * 9.38, 2)  # 56.28
#: MonsterUnique13/14/11: Curse / Exposure / Slow effect on Unique enemies `MORE -50`.
UNIQUE_DEBUFF_LESS_MULT: float = 0.50
#: `data.bossStats` (`Data.lua:920-925`) computed from all 22 `Data/Bosses.lua` entries.
PINNACLE_ARMOUR_MEAN: float = 1.50
PINNACLE_EVASION_MEAN: float = 1.0 + 548.0 / 22.0 / 100.0  # 124.909...%
UBER_ARMOUR_MEAN: float = 1.25
UBER_EVASION_MEAN: float = 1.0 + 116.0 / 7.0 / 100.0  # 116.571...%
PINNACLE_BOSS_ELE_PEN_PCT: float = 15 / 5  # `data.misc.pinnacleBossPen`
UBER_BOSS_ELE_PEN_PCT: float = 40 / 5  # `data.misc.uberBossPen`

#: Named time-to-kill HP scenario benchmarks shared by both builds (project benchmarks, NOT PoB2 data).
SCENARIO_HP_ARBITER_T3: int = 5_040_000
SCENARIO_HP_UBER: int = 22_600_000
SCENARIO_HP_JUICED_UBER: int = 32_000_000


def _table(tbl: tuple[int, ...], level: int) -> int:
    if not 1 <= int(level) <= 100:
        raise ValueError(f"monster level {level} outside 1..100")
    return tbl[int(level) - 1]


def monster_leech_resistance(level: int = 82) -> float:
    """Enemy leech resistance fraction (`CalcOffence.lua:5153`: `table[level] / 100` percent; Lv82 = 0.9316)."""
    return _table(MONSTER_LEECH_RESISTANCE_BPS, level) / 10_000.0


MonsterProfileName = Literal["clear", "pob2_map_boss", "standard_boss", "pinnacle", "uber", "expedition_boss"]


@dataclass(frozen=True)
class MonsterProfile:
    """Unified enemy profile consumed by every simulator."""

    profile: str
    level: int
    accuracy: int
    evasion: int
    armour: int
    base_life: int
    fire_res: float
    cold_res: float
    lightning_res: float
    chaos_res: float
    ailment_threshold: int
    poise_threshold: int  # raw `monsterPoiseThresholdTable[level]`
    poise_threshold_mult: float  # PoB2 boss MORE multiplier on poise (Freeze/Electrocute/HeavyStun/Pin)
    leech_resistance: float
    boss_curse_mult: float = 1.0
    exposure_effect_mult: float = 1.0
    slow_effect_mult: float = 1.0
    is_unique: bool = False
    ele_pen_vs_player_pct: float = 0.0
    damage_taken_mult: float = 1.0

    @property
    def effective_poise_threshold(self) -> int:
        """`m_floor(table[level] * mod)` exactly as `CalcOffence.lua:5939`."""
        return math.floor(self.poise_threshold * self.poise_threshold_mult)


def monster_stats(level: int = 82, profile: MonsterProfileName = "pinnacle") -> MonsterProfile:
    """Unified enemy profiles.

    PoB2-faithful profiles (`ConfigOptions.lua:2028-2185`):
      * ``clear`` — "None": normal monster, table Accuracy/Evasion/Armour, 0% resistances.
      * ``pob2_map_boss`` — "Standard Boss": table EV/Armour, +30% Ele / 0% Chaos, poise x18.78.
      * ``pinnacle`` — "Guardian/Pinnacle Boss": EV x1.249, Armour x1.50, 50% Ele / 0% Chaos, poise x56.28.
      * ``uber`` — "Uber Pinnacle Boss": EV x1.166, Armour x1.25, 50% Ele / 0% Chaos, 70% less damage taken.

    Project stress benchmarks (explicit, NOT PoB2 defaults):
      * ``standard_boss`` — EV `round(941 * 1.249) = 1175`, table Armour, 50% Ele / 30% Chaos, poise x18.78.
      * ``expedition_boss`` — Pinnacle EV/Armour/poise with 75% Ele / 50% Chaos.

    Every boss profile applies MonsterUnique `UNIQUE_DEBUFF_LESS_MULT` to curses, exposure and slows.
    Ailment threshold is never scaled for bosses in PoB2 (`CalcOffence.lua:5334` uses only `EnemyAilmentThreshold`).
    """
    lv = int(level)
    acc = _table(MONSTER_ACCURACY_TABLE, lv)
    ev = _table(MONSTER_EVASION_TABLE, lv)
    arm = _table(MONSTER_ARMOUR_TABLE, lv)
    common = {
        "level": lv,
        "accuracy": acc,
        "base_life": _table(MONSTER_LIFE_TABLE, lv),
        "ailment_threshold": _table(MONSTER_AILMENT_THRESHOLD_TABLE, lv),
        "poise_threshold": _table(MONSTER_POISE_THRESHOLD_TABLE, lv),
        "leech_resistance": monster_leech_resistance(lv),
    }
    unique = {
        "boss_curse_mult": UNIQUE_DEBUFF_LESS_MULT,
        "exposure_effect_mult": UNIQUE_DEBUFF_LESS_MULT,
        "slow_effect_mult": UNIQUE_DEBUFF_LESS_MULT,
        "is_unique": True,
    }
    pin_ev = lua_round(ev * PINNACLE_EVASION_MEAN)
    pin_arm = lua_round(arm * PINNACLE_ARMOUR_MEAN)

    def ele(e: float, c: float) -> dict[str, float]:
        return {"fire_res": e, "cold_res": e, "lightning_res": e, "chaos_res": c}

    if profile == "clear":
        return MonsterProfile("clear", evasion=ev, armour=arm, poise_threshold_mult=1.0, **ele(0.0, 0.0), **common)
    if profile == "pob2_map_boss":
        return MonsterProfile(
            "pob2_map_boss",
            evasion=ev,
            armour=arm,
            poise_threshold_mult=POISE_MORE_MAP_BOSS,
            **ele(0.30, 0.0),
            **common,
            **unique,
        )
    if profile == "standard_boss":
        return MonsterProfile(
            "standard_boss",
            evasion=pin_ev,
            armour=arm,
            poise_threshold_mult=POISE_MORE_MAP_BOSS,
            **ele(0.50, 0.30),
            **common,
            **unique,
        )
    if profile == "pinnacle":
        return MonsterProfile(
            "pinnacle",
            evasion=pin_ev,
            armour=pin_arm,
            poise_threshold_mult=POISE_MORE_PINNACLE,
            ele_pen_vs_player_pct=PINNACLE_BOSS_ELE_PEN_PCT,
            **ele(0.50, 0.0),
            **common,
            **unique,
        )
    if profile == "uber":
        return MonsterProfile(
            "uber",
            evasion=lua_round(ev * UBER_EVASION_MEAN),
            armour=lua_round(arm * UBER_ARMOUR_MEAN),
            poise_threshold_mult=POISE_MORE_PINNACLE,
            ele_pen_vs_player_pct=UBER_BOSS_ELE_PEN_PCT,
            damage_taken_mult=0.30,
            **ele(0.50, 0.0),
            **common,
            **unique,
        )
    if profile == "expedition_boss":
        return MonsterProfile(
            "expedition_boss",
            evasion=pin_ev,
            armour=pin_arm,
            poise_threshold_mult=POISE_MORE_PINNACLE,
            ele_pen_vs_player_pct=PINNACLE_BOSS_ELE_PEN_PCT,
            **ele(0.75, 0.50),
            **common,
            **unique,
        )
    raise KeyError(f"Unknown monster profile {profile!r}")


# ===========================================================================
# 6. Hit / evade / deflect / armour / mitigation / max hit (`CalcDefence.lua`)
# ===========================================================================


def player_hit_chance(accuracy: float, enemy_evasion: float, uncapped: bool = False) -> float:
    """Player hit chance vs enemy evasion (`calcs.hitChance`, `CalcDefence.lua:33-39`).

    `round(1.25 * acc / (acc + 0.3 * ev) * 100)` clamped to `[5%, 100%]` (lower clamp only when `uncapped`).
    """
    if accuracy <= 0:
        return 0.05
    denom = accuracy + enemy_evasion * 0.3
    if denom <= 0.0:
        return 1.0
    raw = (accuracy * 1.25) / denom * 100.0
    pct = max(lua_round(raw), 5) if uncapped else max(min(lua_round(raw), 100), 5)
    return pct / 100.0


def enemy_hit_chance(evasion: float, enemy_accuracy: float) -> float:
    """Monster hit chance vs player evasion (`calcs.monsterHitChance`, `CalcDefence.lua:41-47`).

    `round((1 - 0.95 * EV / (EV + 4 * Acc)) * 100)` clamped to `[5%, 100%]`.
    """
    if enemy_accuracy < 0:
        return 0.05
    denom = evasion + 4.0 * enemy_accuracy
    if denom <= 0.0:
        return 0.05 if evasion > 0.0 else 1.0
    raw = (1.0 - (0.95 * evasion) / denom) * 100.0
    return max(min(lua_round(raw), 100), 5) / 100.0


def player_evade_chance(evasion: float, enemy_accuracy: float) -> float:
    """Chance to evade = `1 - enemy_hit_chance` (`0%-95%`)."""
    return round(1.0 - enemy_hit_chance(evasion, enemy_accuracy), 10)


def deflect_chance(deflection_rating: float, enemy_accuracy: float, cap: float = DEFLECT_CHANCE_CAP) -> float:
    """Deflect chance (`calcs.deflectChance`, `CalcDefence.lua:49-55`).

    `0` if rating < 1, else `clamp(100 - round(150 * acc / (acc + 0.12 * defl) - 50), 0, cap)`.
    A deflected hit has `BASE_DEFLECT_DR` (40%) of its damage prevented.
    """
    if deflection_rating < 1:
        return 0.0
    not_deflect = enemy_accuracy / (enemy_accuracy + deflection_rating * 0.12) * 150.0 - 50.0
    return max(min(100 - lua_round(not_deflect), cap * 100.0), 0) / 100.0


ARMOUR_RATIO: float = 10.0  # `data.misc.ArmourRatio`
#: Fully Broken Armour on non-player targets (`Keywords.txt:1755-1778`): +25% Physical Hit damage taken for 15s.
FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC: float = 0.25
FULLY_BROKEN_ARMOUR_DURATION_S: float = 15.0


def armour_reduction(
    armour: float, raw_hit: float, max_dr: float = PLAYER_MAX_PHYS_DR, *, rounded: bool = False
) -> float:
    """Armour damage reduction fraction (`calcs.armourReductionF` / `armourReduction`, `CalcDefence.lua:57-70`).

    `armour / (armour + 10 * raw_hit)`, capped at `max_dr`. With `rounded=True` the percentage is Lua-rounded to an
    integer first, exactly as PoB2's hit-mitigation path does. Negative armour yields negative reduction.
    """
    if armour == 0 and raw_hit == 0:
        return 0.0
    if armour < 0:
        a = -armour
        pct = -(a / (a + raw_hit * ARMOUR_RATIO) * 100.0)
    else:
        pct = armour / (armour + raw_hit * ARMOUR_RATIO) * 100.0
    if rounded:
        pct = float(lua_round(pct))
    return min(max_dr, pct / 100.0)


def enemy_armour_reduction(
    enemy_armour: float,
    phys_hit: float,
    *,
    fully_broken: bool = False,
    max_dr: float = MONSTER_MAX_PHYS_DR,
    rounded: bool = False,
) -> float:
    """Per-hit enemy Armour reduction (`Keywords.txt:1755-1778`, `CalcDefence.lua:57-69`, `CalcOffence.lua:4468-4494`).

    Signed `A / (abs(A) + 10 * H)` capped at `max_dr` (monster cap `0.75`). When `fully_broken and enemy_armour >= 0`,
    Armour grants `0.0` reduction (negative Armour broken below 0 still yields negative DR, increasing hit damage taken).
    """
    if fully_broken and enemy_armour >= 0.0:
        return 0.0
    return armour_reduction(enemy_armour, max(0.0, phys_hit), max_dr=max_dr, rounded=rounded)


DamageType = Literal["physical", "fire", "cold", "lightning", "chaos"]
DAMAGE_TYPES: tuple[str, ...] = ("physical", "fire", "cold", "lightning", "chaos")
ELEMENTAL_TYPES: frozenset[str] = frozenset({"fire", "cold", "lightning"})


@dataclass(frozen=True)
class DefenceProfile:
    """Player defensive snapshot used by `mitigated_damage_and_max_hit` (resistances as fractions)."""

    life: float
    energy_shield: float = 0.0
    armour: float = 0.0
    armour_applies_to_ele_pct: float = 0.0  # e.g. Rakiata's Lesson 15
    armour_applies_to_chaos_pct: float = 0.0
    flat_dr: Mapping[str, float] = field(default_factory=dict)  # "Base X Damage Reduction" fractions
    fire_res: float = 0.0
    cold_res: float = 0.0
    lightning_res: float = 0.0
    chaos_res: float = 0.0
    max_dr: float = PLAYER_MAX_PHYS_DR
    chaos_inoculation: bool = False
    taken_mult: Mapping[str, float] = field(default_factory=dict)  # increased/more damage taken per type
    taken_flat: Mapping[str, float] = field(default_factory=dict)  # flat DamageTaken per type (`CalcDefence.lua:2550`)
    armour_defence_inc: float = 0.0  # `output.ArmourDefense` fractional modifier (`CalcDefence.lua:2529`)

    def resistance(self, damage_type: str) -> float:
        return {
            "physical": 0.0,
            "fire": self.fire_res,
            "cold": self.cold_res,
            "lightning": self.lightning_res,
            "chaos": self.chaos_res,
        }[damage_type]

    def armour_applies_pct(self, damage_type: str) -> float:
        if damage_type == "physical":
            return 100.0
        if damage_type in ELEMENTAL_TYPES:
            return self.armour_applies_to_ele_pct
        return self.armour_applies_to_chaos_pct

    @property
    def effective_life(self) -> float:
        """Maximum Life after Chaos Inoculation (`CalcDefence.lua:124-126` sets Life = 1 under CI)."""
        return 1.0 if self.chaos_inoculation else self.life

    def pool(self, damage_type: str) -> float:
        """Hit pool: Life + ES; Chaos deals double damage to ES (`CalcDefence.lua:590`). CI forces Life = 1."""
        life = self.effective_life
        if damage_type == "chaos":
            return life + self.energy_shield / 2.0
        return life + self.energy_shield


@dataclass(frozen=True)
class MitigationResult:
    raw_hit: float
    taken: float
    armour_dr: float
    total_dr: float
    res_mult: float


def mitigate_hit(
    raw_hit: float,
    damage_type: str,
    defences: DefenceProfile,
    *,
    enemy_pen_pct: float = 0.0,
    enemy_overwhelm: float = 0.0,
) -> MitigationResult:
    """PoB2 hit mitigation ordering (`CalcDefence.lua:2509-2630`).

    1. Effective armour = `(Armour * percentOfArmourApplies / 100) * (1 + armour_defence_inc)`.
    2. Armour DR = `round(armourReductionF(effectiveArmour, PRE-resistance hit))`, capped at `max_dr`.
    3. Total DR = `min(max_dr, armourDR + flat DR) - overwhelm`, clamped `>= 0`.
    4. `resMult = 1 - (max(res - pen, 0) if res > 0 else res)`;
       taken = `max(raw * resMult * (1 - totalDR) + takenFlat, 0) * takenMult`.
    """
    dt = damage_type.lower()
    if dt == "chaos" and defences.chaos_inoculation:
        return MitigationResult(raw_hit, 0.0, 0.0, 0.0, 0.0)
    max_pct = defences.max_dr * 100.0
    eff_armour = (defences.armour * defences.armour_applies_pct(dt) / 100.0) * (1.0 + defences.armour_defence_inc)
    armour_pct = 0.0
    if eff_armour > 0:
        armour_pct = min(max_pct, 100.0 * armour_reduction(eff_armour, raw_hit, max_dr=1.0, rounded=True))
    flat_pct = 100.0 * float(defences.flat_dr.get(dt, 0.0))
    total_pct = min(max_pct, armour_pct + flat_pct)
    reduct_mult = 1.0 - max(min(max_pct, total_pct - 100.0 * enemy_overwhelm), 0.0) / 100.0
    res_pct = 100.0 * defences.resistance(dt)
    res_mult = 1.0 - (max(res_pct - enemy_pen_pct, 0.0) if res_pct > 0 else res_pct) / 100.0
    taken_flat = float(defences.taken_flat.get(dt, 0.0))
    taken = max(raw_hit * res_mult * reduct_mult + taken_flat, 0.0) * float(defences.taken_mult.get(dt, 1.0))
    return MitigationResult(raw_hit, taken, armour_pct / 100.0, 1.0 - reduct_mult, res_mult)


def max_hit_taken(damage_type: str, defences: DefenceProfile, *, enemy_pen_pct: float = 0.0) -> float:
    """Largest single raw hit of `damage_type` the pool survives (exact bisection; `math.inf` if immune)."""
    dt = damage_type.lower()
    if dt == "chaos" and defences.chaos_inoculation:
        return math.inf
    pool = defences.pool(dt)

    def taken(x: float) -> float:
        return mitigate_hit(x, dt, defences, enemy_pen_pct=enemy_pen_pct).taken

    hi = max(pool, 1.0)
    while taken(hi) < pool:
        hi *= 2.0
        if hi > 1e15:
            return math.inf
    lo = 0.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if taken(mid) < pool:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-6 * max(1.0, hi):
            break
    return lo


def phys_max_hit(defences: DefenceProfile) -> float:
    return max_hit_taken("physical", defences)


def ele_max_hit(defences: DefenceProfile, element: str = "fire", *, enemy_pen_pct: float = 0.0) -> float:
    return max_hit_taken(element, defences, enemy_pen_pct=enemy_pen_pct)


def chaos_max_hit(defences: DefenceProfile) -> float:
    return max_hit_taken("chaos", defences)


def mitigated_damage_and_max_hit(
    raw_hit: float,
    damage_type: str,
    defences: DefenceProfile,
    *,
    enemy_pen_pct: float = 0.0,
) -> tuple[float, float]:
    """Return `(damage taken from raw_hit, static max hit of that type)`."""
    res = mitigate_hit(raw_hit, damage_type, defences, enemy_pen_pct=enemy_pen_pct)
    return res.taken, max_hit_taken(damage_type, defences, enemy_pen_pct=enemy_pen_pct)


@dataclass(frozen=True)
class ShiftedMitigationResult:
    """Per-component breakdown of a single-pass shifted hit (`CalcDefence.lua:2363-2630`)."""

    raw_hit: float
    source_type: str
    taken: float
    routed: dict[str, float]
    components: dict[str, MitigationResult]


def _route_single_source_hit(
    raw_hit: float,
    source_type: str,
    hit_conversions: Mapping[str, Mapping[str, float]] | None,
) -> dict[str, float]:
    """Single-pass damage-taken shift for a single incoming `source_type` (`CalcDefence.lua:2363-2409`).

    Note: outgoing shifts summing >100% are scaled proportionally to 100% so a single hit cannot multiply itself,
    whereas PoB2's `CalcDefence.lua:2375` floors retained damage at 0 without normalizing oversubscribed shifts.
    """
    src = source_type.lower()
    if src not in DAMAGE_TYPES:
        raise KeyError(f"Unknown damage type {source_type!r}; expected one of {DAMAGE_TYPES}")
    if raw_hit <= 0.0:
        return {src: 0.0}
    dsts: dict[str, float] = {}
    for s_key, targets in (hit_conversions or {}).items():
        if s_key.lower() != src:
            continue
        for d_key, frac in targets.items():
            d = d_key.lower()
            if d not in DAMAGE_TYPES:
                raise KeyError(f"Unknown destination damage type {d_key!r}; expected one of {DAMAGE_TYPES}")
            if d != src and float(frac) > 0.0:
                dsts[d] = dsts.get(d, 0.0) + float(frac)
    total = sum(dsts.values())
    scale = min(1.0, total) / total if total > 0.0 else 0.0
    retained = max(0.0, 1.0 - min(1.0, total))
    routed: dict[str, float] = {}
    if retained > 0.0:
        routed[src] = raw_hit * retained
    for d in DAMAGE_TYPES:
        if d in dsts:
            routed[d] = raw_hit * dsts[d] * scale
    return routed


def mitigate_shifted_hit(
    raw_hit: float,
    source_type: str,
    defences: DefenceProfile,
    *,
    hit_conversions: Mapping[str, Mapping[str, float]] | None = None,
    enemy_pen_pct: float = 0.0,
    enemy_overwhelm: float = 0.0,
) -> ShiftedMitigationResult:
    """Route `raw_hit` from `source_type` in a single pass, then mitigate each destination component.

    Mirrors `CalcDefence.lua:2363-2630`: Armour (including Armour-to-Elemental such as Rakiata's Lesson) is evaluated
    against each destination type's **pre-resistance routed amount**, resistance & DR are applied per destination,
    and surviving damage is summed across components.
    """
    src = source_type.lower()
    routed = _route_single_source_hit(raw_hit, src, hit_conversions)
    components: dict[str, MitigationResult] = {}
    total_taken = 0.0
    for dt, amt in routed.items():
        res = mitigate_hit(amt, dt, defences, enemy_pen_pct=enemy_pen_pct, enemy_overwhelm=enemy_overwhelm)
        components[dt] = res
        total_taken += res.taken
    return ShiftedMitigationResult(
        raw_hit=raw_hit,
        source_type=src,
        taken=total_taken,
        routed=routed,
        components=components,
    )


def _survives_shifted_hit(result: ShiftedMitigationResult, defences: DefenceProfile) -> bool:
    """PoB2 mixed-type pool drain (`CalcDefence.lua:585-620`): Chaos drains ES at 2x first, then non-Chaos at 1x."""
    es = max(0.0, float(defences.energy_shield))
    life = float(defences.effective_life)
    chaos_taken = result.components["chaos"].taken if "chaos" in result.components else 0.0
    other_taken = sum(res.taken for dt, res in result.components.items() if dt != "chaos")

    es_for_chaos = min(chaos_taken * 2.0, es)
    es -= es_for_chaos
    life_lost = chaos_taken - es_for_chaos / 2.0

    es_for_other = min(other_taken, es)
    life_lost += other_taken - es_for_other
    return life_lost < life


def shifted_max_hit(
    source_type: str,
    defences: DefenceProfile,
    *,
    hit_conversions: Mapping[str, Mapping[str, float]] | None = None,
    enemy_pen_pct: float = 0.0,
    enemy_overwhelm: float = 0.0,
) -> float:
    """Largest single raw hit of `source_type` survived after single-pass `hit_conversions` (`CalcDefence.lua:2363-2630`)."""
    src = source_type.lower()
    if src not in DAMAGE_TYPES:
        raise KeyError(f"Unknown damage type {source_type!r}; expected one of {DAMAGE_TYPES}")

    # Fast bit-exact scalar path when no hit_conversions route `src` to other damage types.
    # Inspect EVERY case-insensitive matching source key and validate destination types.
    has_shift = False
    if hit_conversions:
        for k, cmap in hit_conversions.items():
            if k.lower() == src:
                for d, v in cmap.items():
                    dl = d.lower()
                    if dl not in DAMAGE_TYPES:
                        raise KeyError(f"Unknown damage type {d!r}; expected one of {DAMAGE_TYPES}")
                    if dl != src and float(v) > 0.0:
                        has_shift = True
    if not has_shift:
        if src == "chaos" and defences.chaos_inoculation:
            return math.inf
        es = max(0.0, float(defences.energy_shield))
        life = float(defences.effective_life)
        is_chaos = src == "chaos"
        max_pct = defences.max_dr * 100.0
        eff_armour = (defences.armour * defences.armour_applies_pct(src) / 100.0) * (1.0 + defences.armour_defence_inc)
        flat_pct = 100.0 * float(defences.flat_dr.get(src, 0.0))
        overwhelm_pct = 100.0 * float(enemy_overwhelm)
        res_pct = 100.0 * defences.resistance(src)
        res_mult = 1.0 - (max(res_pct - enemy_pen_pct, 0.0) if res_pct > 0 else res_pct) / 100.0
        taken_flat = float(defences.taken_flat.get(src, 0.0))
        taken_mult = float(defences.taken_mult.get(src, 1.0))
        ar_ratio = ARMOUR_RATIO
        _floor = math.floor

        def survives_fast(x: float) -> bool:
            if eff_armour > 0.0:
                pct = eff_armour / (eff_armour + x * ar_ratio) * 100.0
                pct_r = float(_floor(pct + 0.5))
                armour_pct = min(pct_r, max_pct)
            else:
                armour_pct = 0.0
            total_pct = armour_pct + flat_pct
            total_pct = min(total_pct, max_pct)
            red_pct = total_pct - overwhelm_pct
            if red_pct > max_pct:
                red_pct = max_pct
            elif red_pct < 0.0:
                red_pct = 0.0
            reduct_mult = 1.0 - red_pct / 100.0
            raw_t = x * res_mult * reduct_mult + taken_flat
            taken = (raw_t * taken_mult) if raw_t > 0.0 else 0.0
            if is_chaos:
                es_for_c = taken * 2.0
                es_for_c = min(es_for_c, es)
                return (taken - es_for_c / 2.0) < life
            es_for_o = min(es, taken)
            return (taken - es_for_o) < life

        hi = max(life + es, 1.0)
        while survives_fast(hi):
            hi *= 2.0
            if hi > 1e15:
                return math.inf
        lo = 0.0
        for _ in range(200):
            mid = (lo + hi) / 2.0
            if survives_fast(mid):
                lo = mid
            else:
                hi = mid
            if hi - lo <= 1e-6 * (max(1.0, hi)):
                break
        return lo

    def survives(x: float) -> bool:
        res = mitigate_shifted_hit(
            x,
            src,
            defences,
            hit_conversions=hit_conversions,
            enemy_pen_pct=enemy_pen_pct,
            enemy_overwhelm=enemy_overwhelm,
        )
        return _survives_shifted_hit(res, defences)

    hi = max(defences.effective_life + defences.energy_shield, 1.0)
    while survives(hi):
        hi *= 2.0
        if hi > 1e15:
            return math.inf
    lo = 0.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if survives(mid):
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-6 * max(1.0, hi):
            break
    return lo


# ===========================================================================
# 7. Critical hits, Lucky / Unlucky (`CalcOffence.lua:4049-4203`, `:4433-4443`)
# ===========================================================================


@dataclass(frozen=True)
class CritExpectation:
    effective_crit_chance: float  # after accuracy check / lucky / bifurcate; 1.0 under Inevitable
    damage_multiplier: float  # PoB2 `CritEffect` = 1 - c + c * CritMultiplier
    crit_bonus_multiplier: float  # Inevitable expected bonus factor `p * (1.5 - 0.5 p)`; 1.0 otherwise
    less_crit_bonus_pct: int  # Inevitable rounded `CritMultiplier MORE` (e.g. -35); 0 otherwise


def effective_crit_expectation(
    raw_crit: float,
    hit_chance: float,
    cdb_bonus: float,
    *,
    lucky_crit: bool = False,
    bifurcate: bool = False,
    inevitable: bool = False,
    accuracy_check: bool = True,
    round_less_crit_bonus: bool = True,
    enemy_self_crit_bonus: float = 0.0,
) -> CritExpectation:
    """PoB2 effective crit expectation (`CalcOffence.lua:4057-4101`, `:4150-4202`).

    * `c = raw_crit * hit_chance` when `accuracy_check` (a failed second accuracy roll nullifies the crit).
    * Lucky: `c = 1 - (1 - c)^2`; Bifurcate rolls again the same way.
    * Inevitable (`c > 0`): each re-roll stacks an *additive* -50% Crit Damage Bonus until no bonus is left, so
      `bonus_mult = c + 0.5 * c * (1 - c) = c * (1.5 - 0.5 c)`; PoB2 applies it as a rounded
      `CritMultiplier MORE round((1 - bonus_mult) * -100)` and treats every hit as a crit (`c = 1`).
    * `enemy_self_crit_bonus` (e.g., `Sniper's Mark` `SelfCritMultiplier` on `enemyDB`, `CalcOffence.lua:4187-4202`)
      is added to `extra` AFTER character Inevitable `lessCritBonus` degradation and BEFORE `round(..., 2)`.
    `cdb_bonus` is the total Critical Damage Bonus as a fraction (`1.0` = +100%).
    """
    c = max(0.0, min(1.0, raw_crit))
    if accuracy_check:
        c *= max(0.0, min(1.0, hit_chance))
    if lucky_crit:
        c = 1.0 - (1.0 - c) ** 2
    pre_bif = c
    if bifurcate:
        c = 1.0 - (1.0 - c) ** 2
    if inevitable and c > 0:
        q = 1.0 - c
        bonus_mult = 0.0
        rerolls = 0
        while True:
            b = 1.0 + INEVITABLE_CRIT_BONUS_PER_REROLL * rerolls
            if b <= 0 or rerolls >= 100:
                break
            bonus_mult += b * (q**rerolls) * c
            rerolls += 1
        if bifurcate:
            bonus_mult = bonus_mult * 2.0 * pre_bif / c
        less = lua_round((1.0 - bonus_mult) * -100.0)
        factor = (1.0 + less / 100.0) if round_less_crit_bonus else bonus_mult
        extra = cdb_bonus * factor + enemy_self_crit_bonus
        if round_less_crit_bonus:
            extra = lua_round_dec(extra, 2)
        mult = 1.0 + max(0.0, extra)
        return CritExpectation(1.0, mult, bonus_mult, less)
    extra = cdb_bonus
    if bifurcate and c > 0:
        extra = cdb_bonus + (pre_bif**2 / c) * cdb_bonus
    extra += enemy_self_crit_bonus
    if round_less_crit_bonus:
        extra = lua_round_dec(extra, 2)
    crit_mult = 1.0 + max(0.0, extra)
    return CritExpectation(c, 1.0 - c + c * crit_mult, 1.0, 0)


def lucky_prob(p: float) -> float:
    """Probability a Lucky roll succeeds: `1 - (1 - p)^2`."""
    return 1.0 - (1.0 - p) ** 2


def unlucky_prob(p: float) -> float:
    """Probability an Unlucky roll succeeds: `p^2`."""
    return p * p


def lucky_range_expected(
    min_val: float, max_val: float, mode: Literal["normal", "lucky", "unlucky"] = "normal"
) -> float:
    """Expected value of a uniform roll in `[min, max]` (`CalcOffence.lua:4441-4442`).

    normal `(a+b)/2`, lucky `(a+2b)/3`, unlucky `(2a+b)/3`.
    """
    if mode == "normal":
        return (min_val + max_val) / 2.0
    if mode == "lucky":
        return min_val / 3.0 + 2.0 * max_val / 3.0
    if mode == "unlucky":
        return 2.0 * min_val / 3.0 + max_val / 3.0
    raise ValueError(f"Unknown roll mode {mode!r}")


# ===========================================================================
# 8. Leech (`CalcOffence.lua:4700-4725`, `:5150-5160`)
# ===========================================================================


def leech_hit_amount(
    total_hit: float,
    eligible_hit: float,
    leech_pct: float,
    amount_mult: float = 1.0,
    monster_level: int = 82,
) -> float:
    """Leech recovered from one hit.

    `min(LeechDmgCap, total) * (eligible / total) * leech_pct * amount_mult * max(1 - leech_res, 0)` where the
    40,000 hit cap applies to the WHOLE hit before the eligible share is taken, and `leech_res` comes from
    `MONSTER_LEECH_RESISTANCE_BPS` (Lv82 = 93.16%). `leech_pct` is a fraction (`0.08` = 8%).
    """
    if total_hit <= 0 or eligible_hit <= 0 or leech_pct <= 0:
        return 0.0
    share = min(1.0, eligible_hit / total_hit)
    leechable = min(LEECH_HIT_DAMAGE_CAP, total_hit) * share
    res_mod = max(1.0 - monster_leech_resistance(monster_level), 0.0)
    return leechable * leech_pct * max(amount_mult, 0.0) * res_mod


# ===========================================================================
# 9. Ailments (`CalcOffence.lua:5334`, `:5919-6064`; `Data.lua:425-429`; Keywords.txt)
# ===========================================================================


def chill_magnitude(
    cold_dmg: float,
    ele_thresh: float,
    effect_mult: float = 1.0,
    min_cutoff: float = CHILL_MIN_MAGNITUDE,
    max_cap: float = CHILL_MAX_MAGNITUDE,
) -> float:
    """Chill magnitude: linear `100 * dmg / thresh * effect` percent, capped 50%, ignored below 30% (fraction)."""
    if ele_thresh <= 0 or cold_dmg <= 0:
        return 0.0
    mag = (CHILL_EFFECT_MULTIPLIER / 100.0) * (cold_dmg / ele_thresh) * effect_mult
    if mag < min_cutoff:
        return 0.0
    return min(max_cap, mag)


def shock_chance(light_dmg: float, ele_thresh: float, chance_mult: float = 1.0) -> float:
    """Shock chance per hit: `min(1, 0.25 * dmg / thresh * mult)` (uses MITIGATED lightning damage in PoB2)."""
    if ele_thresh <= 0 or light_dmg <= 0:
        return 0.0
    return min(1.0, SHOCK_CHANCE_MULTIPLIER * (light_dmg / ele_thresh) * chance_mult)


def flammability_gain(fire_dmg: float, ele_thresh: float, chance_mult: float = 1.0) -> float:
    """Flammability magnitude per hit: `0.20 * dmg / thresh * mult` (UNMITIGATED fire damage; uncapped per hit)."""
    if ele_thresh <= 0 or fire_dmg <= 0:
        return 0.0
    return IGNITE_CHANCE_MULTIPLIER * (fire_dmg / ele_thresh) * chance_mult


def ignite_chance_from_flammability(
    hit_flammability: float,
    crit_flammability: float,
    crit_chance: float,
    hit_rate_per_s: float,
    *,
    duration_s: float = BASE_FLAMMABILITY_DURATION_S,
) -> tuple[float, float]:
    """PoB2 8-second Flammability accumulation and capped Ignite chance (`CalcOffence.lua:5996-6010`).

    Returns `(ignite_chance_on_hit, ignite_chance_on_crit)` clamped to `[0, 1]`.
    """
    c = max(0.0, min(1.0, crit_chance))
    avg = hit_flammability * (1.0 - c) + crit_flammability * c
    other = avg * max(hit_rate_per_s * duration_s - 1.0, 0.0)
    return (
        max(0.0, min(1.0, hit_flammability + other)),
        max(0.0, min(1.0, crit_flammability + other)),
    )


def ignite_damage_over_interval(ignites: Iterable[tuple[float, float]], start: float, end: float) -> float:
    """Integrate the strongest active Ignite over [start, end].

    Each pair is (application time, effective fire damage used as the Ignite base).
    Keywords.txt:287-336,1839-1840 gives 20%/s for five seconds, strongest Debuff only.
    Herald_of_Ash.txt:51-63,216-217 supplies an unscalable overkill-based fire amount.
    """
    if end <= start:
        return 0.0
    spans = [(max(start, t), min(end, t + 5.0), base) for t, base in ignites if t < end and t + 5.0 > start]
    if not spans:
        return 0.0
    times = sorted({t for a, b, _ in spans for t in (a, b)})
    return 0.20 * sum(
        (right - left) * max((base for a, b, base in spans if a <= left < b), default=0.0)
        for left, right in pairwise(times)
    )


def freeze_buildup_fraction(
    cold_dmg: float,
    poise_thresh: float,
    buildup_mult: float = 1.0,
    boss_threshold_mult: float = 1.0,
) -> float:
    """Freeze buildup per hit as a fraction of the threshold (`CalcOffence.lua:5938-5945`).

    `2.1 * dmg * buildup_mult / floor(poise_thresh * boss_threshold_mult)`. PoB2 boss multipliers are
    `POISE_MORE_UNIQUE` (6.0), `POISE_MORE_MAP_BOSS` (18.78) and `POISE_MORE_PINNACLE` (56.28); prefer passing
    `MonsterProfile.poise_threshold` + `.poise_threshold_mult`.
    """
    eff = math.floor(poise_thresh * boss_threshold_mult)
    if eff <= 0:
        return 0.0
    return FREEZE_DAMAGE_SCALE * cold_dmg * buildup_mult / eff


#: PoE2 1.0 Bleeding constants (`data/poe2db_1.0/Keywords.txt:148-178`).
BLEED_BASE_DPS_FRAC: float = 0.30  # 30% of pre-mitigation Physical hit per second
BLEED_DURATION_MONSTER_S: float = 8.0  # 8s on non-players
BLEED_DURATION_PLAYER_S: float = 5.0  # 5s on players
BLEED_AGGRAVATED_MULT: float = 2.0  # +100% extra damage while moving or Aggravated

#: PoE2 1.0 Rage constants (`data/poe2db_1.0/Rage.txt:794-806`, `CalcPerform.lua:1000-1018`).


def close_combat_more(dist_m: float, max_more: float) -> float:
    """Priority-1 GGPK `SupportCloseCombatPlayer*` distance ramp (`DistanceRamp = {{10, 1}, {35, 0}}`).

    Returns total multiplier (`1.0 + max_more * ramp`): 100% of `max_more` at `<= 1.0m`,
    90% at `1.25m` (`1.27x` for Close Combat II, `1.18x` for Close Combat I), 0% at `>= 3.5m`.
    """
    d = float(dist_m)
    if d <= 1.0:
        frac = 1.0
    elif d >= 3.5:
        frac = 0.0
    else:
        frac = (3.5 - d) / 2.5
    return 1.0 + float(max_more) * frac


def bait_and_switch_deflect_prob(base_deflect: float, landed_hit_interval_s: float, cd_s: float = 4.0) -> float:
    """Exact steady-state Deflect probability with Master at Arms `Bait and Switch` (`Master_at_Arms.txt:116-120`).

    Guaranteed Deflect iff you have not Deflected in the last `cd_s` (4.0s). Any regular Deflect resets
    the 4.0s timer, so marginal value shrinks as `base_deflect` increases.
    """
    p = min(1.0, max(0.0, float(base_deflect)))
    if p >= 1.0 - 1e-12:
        return 1.0
    dt = max(0.05, float(landed_hit_interval_s))
    k = max(0, math.floor(float(cd_s) / dt))
    if p <= 1e-12:
        return 1.0 / float(k + 1)
    return min(1.0, p / max(1e-12, 1.0 - (1.0 - p) ** (k + 1)))


RAGE_BASE_MAX: int = 30
RAGE_GAIN_ICD_S: float = 0.5  # only one Hit every 0.5s can grant Rage
RAGE_DECAY_DELAY_S: float = 4.0  # Rage loss paused for 4s upon gaining Rage or taking damage
RAGE_DECAY_PER_S: float = 5.0  # 1 Rage lost every 0.2s


def melee_rage_window(
    duration: float,
    start: float,
    rage: float,
    next_gain: float,
    cap: float,
    gain: float,
    base_hits: float,
    speed: float,
    rage_iii: bool,
    progress: float = 0.0,
) -> tuple[float, float, float, float, float, int]:
    """Return final Rage, next eligible time, mean Rage/speed, swing progress and hits during contact.

    Keywords.txt:555–561 and Rage_III.txt:45–47,82–86. A partial swing cannot grant
    Rage. The 0.5s cooldown carries across casts, while a new channel restarts the swing.
    The caller supplies the contact window and handles any out-of-combat decay.
    """
    if duration < 0 or speed <= 0 or base_hits <= 0 or not 0 <= progress < 1:
        raise ValueError("Expected positive hit rate, nonnegative duration and fractional progress")
    if duration == 0:
        return rage, next_gain, rage, speed + (0.10 if rage_iii and rage < cap else 0.0), progress, 0
    elapsed = rage_area = speed_area = 0.0
    hits = 0
    while elapsed < duration:
        current = speed + (0.10 if rage_iii and rage < cap else 0.0)
        rate = base_hits * current
        interval = (1.0 - progress) / rate
        dt = min(interval, duration - elapsed)
        rage_area += rage * dt
        speed_area += current * dt
        elapsed += dt
        if dt + 1e-10 < interval:
            progress += dt * rate
            break
        progress = 0.0
        hits += 1
        if gain > 0 and start + elapsed >= next_gain - 1e-9:
            rage = min(cap, rage + gain)
            next_gain = start + elapsed + RAGE_GAIN_ICD_S
    return rage, next_gain, rage_area / duration, speed_area / duration, progress, hits


def effective_rage(rage: float, rage_effect_mult: float = 1.0) -> int:
    """Effective Rage bonus stacks (`CalcPerform.lua:1004`: `math.floor(stacks * rageEffect)`)."""
    return math.floor(max(0.0, rage) * max(0.0, rage_effect_mult))


# ===========================================================================
# 10. Spirit reservation, server-tick cooldowns & skill timing
# ===========================================================================

#: PoE2 server tick rate (`Modules/Data.lua:249`: `ServerTickRate = 1 / 0.033`, ~30.303 Hz).
SERVER_TICK_RATE: float = 1.0 / 0.033


def host_spirit_reservation(
    base: float,
    extra: float = 0.0,
    res_mult: float = 1.0,
    inc_res: float = 0.0,
    more_res: float = 1.0,
    inc_eff: float = 0.0,
    more_eff: float = 1.0,
) -> int:
    """Flat Spirit reserved by a persistent skill (`CalcDefence.lua:202-268`).

    `round((base + ExtraSpirit) * floor(ReservationMultiplier, 4) * (100 + inc) / 100 * more
    / (1 + eff / 100) / effMore)`, floored at 0. `inc_res` / `inc_eff` are percentage points.
    Support-gem *cost* (Mana) multipliers never touch Spirit reservation — this function deliberately has no such input.
    """
    if inc_eff <= -100.0:
        raise ValueError(f"inc_eff must be > -100.0 (got {inc_eff})")
    if more_eff <= 0.0:
        raise ValueError(f"more_eff must be > 0.0 (got {more_eff})")
    flat = (base + extra) * lua_floor_dec(res_mult, 4)
    if not (more_res > 0 and inc_res > -100 and flat != 0):
        return 0
    return max(lua_round(flat * (100.0 + inc_res) / 100.0 * more_res / (1.0 + inc_eff / 100.0) / more_eff), 0)


def server_tick_cooldown(
    cooldown_s: float,
    *,
    stored_uses: int = 1,
    tick_rate: float = SERVER_TICK_RATE,
) -> float:
    """Cooldown rounded up to server ticks when `stored_uses <= 1`, raw when `stored_uses > 1` (`CalcOffence.lua:420-435`)."""
    if cooldown_s < 0.0:
        raise ValueError(f"cooldown_s must be >= 0.0 (got {cooldown_s})")
    if tick_rate <= 0.0:
        raise ValueError(f"tick_rate must be > 0.0 (got {tick_rate})")
    if cooldown_s == 0.0 or stored_uses > 1:
        return float(cooldown_s)
    return math.ceil(cooldown_s * tick_rate) / tick_rate


def attack_time_s(
    weapon_aps: float,
    skill_as_mult: float = 1.0,
    added_time_s: float = 0.0,
    total_speed_mult: float = 1.0,
) -> float:
    """Attack time (`CalcOffence.lua:3040-3053`): `(1/aps + added) / (skill_as_mult * total_speed_mult)`.

    `skill_as_mult` is `1 + attackSpeedMultiplier/100` from the gem; PoB2 divides the flat added time
    (`additionalAttackTime`, e.g. Bloodied Blade +0.50 s, Sand Scour +0.25 s) by the same skill multiplier.
    """
    return (1.0 / weapon_aps + added_time_s) / (skill_as_mult * total_speed_mult)


# ===========================================================================
# 11. Damage immunity, resistance floors & keystone exclusivity
# ===========================================================================


def _route(conversions: Mapping[str, Mapping[str, float]] | None, immune: set[str]) -> dict[str, float]:
    """Single-pass PoB2 damage-taken shift (`CalcDefence.lua:2357-2400`).

    Each source damage type shifts independently from its original pre-shift weight; shifted damage never converts a
    second time, making the result invariant to dictionary insertion order.
    """
    conv_map: dict[str, dict[str, float]] = {}
    for src, dsts in (conversions or {}).items():
        s = src.lower()
        row = conv_map.setdefault(s, {})
        for dst, frac in dsts.items():
            d = dst.lower()
            if d != s and float(frac) > 0.0:
                row[d] = row.get(d, 0.0) + float(frac)
    weights = {t: 0.0 for t in DAMAGE_TYPES}
    for s in DAMAGE_TYPES:
        dsts = conv_map.get(s, {})
        total = sum(dsts.values())
        scale = min(1.0, total) / total if total > 0.0 else 0.0
        retained = max(0.0, 1.0 - min(1.0, total))
        weights[s] += retained
        for d, frac in dsts.items():
            weights[d] = weights.get(d, 0.0) + frac * scale
    for t in immune:
        weights[t] = 0.0
    return weights


def resolve_resistance_floors(
    base_floors: Mapping[str, float],
    *,
    chaos_immune: bool = False,
    immune_types: Iterable[str] = (),
    hit_conversions: Mapping[str, Mapping[str, float]] | None = None,
    dot_conversions: Mapping[str, Mapping[str, float]] | None = None,
) -> dict[str, float | None]:
    """Resolve which resistance floors still apply after damage-taken routing and immunities.

    Hits and DoTs are routed separately (`{"physical": {"fire": 0.5}}` = "50% of Physical Damage taken as Fire").
    A floor is waived (`None`) ONLY when neither hits nor DoTs can deal that type to the player any more —
    e.g. Chaos Inoculation waives the chaos floor, while Cloak of Flame (50% Phys→Fire) keeps the Fire floor.
    """
    immune = {t.lower() for t in immune_types}
    if chaos_immune:
        immune.add("chaos")
    hit_w = _route(hit_conversions, immune)
    dot_w = _route(dot_conversions, immune)
    out: dict[str, float | None] = {}
    for dtype, floor in base_floors.items():
        t = dtype.lower()
        reachable = hit_w.get(t, 0.0) > 1e-12 or dot_w.get(t, 0.0) > 1e-12
        out[dtype] = floor if reachable else None
    return out


#: Keystone pairs our optimizers treat as illegal (mechanically self-defeating in PoE2 1.0; stats verbatim from
#: `TreeData/1_0/tree.lua`).
KEYSTONE_EXCLUSIONS: tuple[tuple[str, str, str], ...] = (
    (
        "Chaos Inoculation",
        "Blood Magic",
        "Maximum Life is 1 while every Mana cost is converted to a Life cost — no skill can be paid",
    ),
    ("Blood Magic", "Eldritch Battery", "'You have no Mana' contradicts converting Energy Shield to Mana"),
    ("Blood Magic", "Mind Over Matter", "'You have no Mana' leaves Mind Over Matter with an empty pool"),
    ("Chaos Inoculation", "Eternal Youth", "Life Recharge on a 1-Life pool replaces all Energy Shield recharge"),
)


def validate_keystone_combination(active_keystones: Iterable[str]) -> list[str]:
    """Return human-readable violations for mutually exclusive keystones (empty list = legal)."""
    active = {k.strip().lower() for k in active_keystones}
    errors: list[str] = []
    for a, b, why in KEYSTONE_EXCLUSIONS:
        if a.lower() in active and b.lower() in active:
            errors.append(f"Illegal keystone combination: {a} + {b} ({why})")
    return errors


# ===========================================================================
# 12. Ordinary vs. Gemling skill quality registry (`Data/Skills/*.lua`, `CalcTools.lua:160-175`)
# ===========================================================================


@dataclass(frozen=True)
class SkillQualitySpec:
    """Verbatim PoB2 gem data. `quality_stats` apply to every gem; `alt_quality_stats` ONLY with Gemling's
    `GemlingQuality` flag ("Gem Quality grants Socketed Skills an additional effect", `CalcSetup.lua:1153`)."""

    name: str
    skill_id: str
    source: str
    quality_stats: tuple[tuple[str, float], ...]
    alt_quality_stats: tuple[tuple[str, float], ...]
    cast_time_s: float
    is_attack: bool = False
    attack_speed_multiplier_pct: float = 0.0  # gem `attackSpeedMultiplier` (constant across gem levels)
    additional_attack_time_s: float = 0.0  # gem `additionalAttackTime`
    attack_time_override_s: float | None = None  # gem `attackTime` (ms/1000): own attack time replaces weapon APS
    cooldown_s: float | None = None  # gem level 20
    spirit_reservation_flat: int | None = None  # gem level 20

    @property
    def skill_as_mult(self) -> float:
        return 1.0 + self.attack_speed_multiplier_pct / 100.0


SKILL_QUALITY_SPECS: dict[str, SkillQualitySpec] = {
    s.name: s
    for s in (
        # ---- Invoker (Monk) ------------------------------------------------------------------------------------
        SkillQualitySpec(
            "Shadow Assault", "ShadowAssaultPlayer", "act_int.lua:30177",
            (("shade_duration_+%", 1.0),), (),
            cast_time_s=1.0, is_attack=True, attack_speed_multiplier_pct=10.0,
        ),
        SkillQualitySpec(
            "Shade Dash", "ShadowAssaultShadeStabPlayer", "act_int.lua:30300",
            (("dummy_stat_display_nothing", 0.0),), (("apply_X_stacks_of_critical_weakness_on_hit", 0.05),),
            cast_time_s=1.0, is_attack=True, attack_speed_multiplier_pct=-10.0,
        ),
        SkillQualitySpec(
            "Grim Bargain", "GrimBargainPlayer", "act_int.lua:28537",
            (("skill_buff_grants_skills_count_as_consuming_darkness_amount_+%", 0.25),),
            (("skill_buff_grants_critical_strike_chance_+%_while_not_at_maximum_darkness", 1.0),),
            cast_time_s=1.0, spirit_reservation_flat=60,
        ),
        SkillQualitySpec(
            "Eclipse", "EclipsePlayer", "act_int.lua:26972",
            (("chance_to_retain_40%_of_glory_on_use_%", 1.25),),
            (("eclipse_duration_until_darkness_drain_starts_ms", 100.0), ("eclipse_base_darkness_drain_per_minute", 6.0)),
            cast_time_s=0.75,
        ),
        SkillQualitySpec(
            "Shroud", "ShroudPlayer", "act_int.lua:30921",
            (("shade_maximum_life_+%", 1.0),), (("base_cooldown_speed_+%", 1.0),),
            cast_time_s=1.0, is_attack=True, attack_speed_multiplier_pct=-20.0, cooldown_s=9.0,
        ),
        SkillQualitySpec(
            "Whispers of the Damned", "WhispersOfTheDamnedPlayer", "act_int.lua:32211",
            (("dark_whispers_cry_gain_all_damage_%_as_chaos", 0.5),), (("base_skill_effect_duration", 100.0),),
            cast_time_s=0.8, cooldown_s=6.0,
        ),
        SkillQualitySpec(
            "Unbound Avatar", "UnboundAvatarPlayer", "other.lua:19660",
            (("base_skill_effect_duration", 50.0),), (),
            cast_time_s=0.0, cooldown_s=12.0,
        ),
        SkillQualitySpec(
            "Sniper's Mark", "SnipersMarkPlayer", "act_dex.lua:7523",
            (("enemy_additional_critical_strike_multiplier_against_self", 0.75),),
            (("gem_quality_marked_enemy_damage_dealt_+%_final", -0.5),),
            cast_time_s=0.5, cooldown_s=6.0,
        ),
        # ---- Master at Arms (Duelist) ------------------------------------------------------------------------
        SkillQualitySpec(
            "Worldcutter", "WorldcutterPlayer", "act_str.lua:28240",
            (("active_skill_stun_threshold_+%_while_performing_action", 5.0),),
            (("world_cutter_damage_+%_final_per_additional_stage", 2.5),),
            cast_time_s=1.0, is_attack=True, attack_time_override_s=2.666,
        ),
        SkillQualitySpec(
            "Cyclone", "CyclonePlayer", "act_str.lua:23689",
            (("movement_speed_penalty_+%_while_performing_action", -1.0),),
            (("active_skill_area_of_effect_+%_final", 1.0),),
            cast_time_s=1.0, is_attack=True, attack_speed_multiplier_pct=230.0,
        ),
        SkillQualitySpec(
            "Bloodied Blade", "ChannelledBloodiedBladePlayer", "act_str.lua:23124",
            (("active_skill_bleeding_effect_+%_final", 1.0),), (("active_skill_area_of_effect_+%_final", 1.0),),
            cast_time_s=1.0, is_attack=True, attack_speed_multiplier_pct=-10.0, additional_attack_time_s=0.5,
        ),
        SkillQualitySpec(
            "Sand Scour", "ChannelledSandScourPlayer", "act_str.lua:26844",
            (("active_skill_hit_damage_stun_multiplier_+%_final", 1.5),),
            (("sand_disk_base_number_of_disks_to_create", 0.05),),
            cast_time_s=1.0, is_attack=True, additional_attack_time_s=0.25,
        ),
        SkillQualitySpec(
            "Sandblast", "SandblastPlayer", "act_str.lua:27035",
            (("base_skill_effect_duration", 150.0),), (("active_skill_base_area_of_effect_radius", 0.5),),
            cast_time_s=0.75,
        ),
        SkillQualitySpec(
            "War Banner", "WarBannerReservationPlayer", "act_str.lua:20631",
            (("base_reservation_efficiency_+%", 0.5),), (("active_skill_area_of_effect_+%_final", 1.5),),
            cast_time_s=1.0, spirit_reservation_flat=30,
        ),
        SkillQualitySpec(
            "Infernal Cry", "InfernalCryPlayer", "act_str.lua:7704",
            (("infernal_cry_exerted_attack_all_damage_%_to_gain_as_fire_%", 0.5),),
            (("active_skill_area_of_effect_+%_final", 1.0),),
            cast_time_s=0.8, cooldown_s=8.0,
        ),
        SkillQualitySpec(
            "Berserk", "BerserkPlayer", "act_str.lua:1431",
            (("skill_base_rage_effect_+%_to_apply", 0.5),), (("berserk_maximum_rage_granted_+", 0.25),),
            cast_time_s=1.0, spirit_reservation_flat=30,
        ),
        SkillQualitySpec(
            "Herald of Blood", "HeraldOfBloodPlayer", "act_str.lua:7491",
            (("skill_herald_bleeding_enemies_explode_for_%_blood_loss_as_unscalable_physical_damage", 0.2),),
            (("herald_of_blood_global_physical_damage_granted_+%", 1.0),),
            cast_time_s=1.0, spirit_reservation_flat=30,
        ),
        SkillQualitySpec(
            "Rending Dash", "RendingDashPlayer", "act_str.lua:26707",
            (("active_skill_base_area_of_effect_radius", 0.2),), (("base_cooldown_speed_+%", 1.5),),
            cast_time_s=1.0, is_attack=True, attack_speed_multiplier_pct=-10.0, cooldown_s=4.1,
        ),
    )
}  # fmt: skip

#: Base `constantStats` referenced by quality tests (verbatim from the same gem blocks).
WORLDCUTTER_DAMAGE_PER_ADDITIONAL_STAGE_PCT: int = 150  # `act_str.lua` worldcutter_statset_0
WORLDCUTTER_MAX_STAGES: int = 3
ECLIPSE_BASE_DRAIN_DELAY_MS: int = 3000  # `act_int.lua` `eclipse_duration_until_darkness_drain_starts_ms`


def get_skill_quality_effects(skill_name: str, quality: int = 20, gemling_quality: bool = False) -> dict[str, int]:
    """Exact quality stat grants for a gem (`calcLib.buildSkillInstanceStats`, `CalcTools.lua:160-175`).

    Ordinary `qualityStats` always apply; Gemling-only `altQualityStats` are added ONLY when `gemling_quality=True`.
    Each value is `math.modf(per_quality * quality)` (truncated toward zero) and same-stat values are summed.
    """
    spec = SKILL_QUALITY_SPECS.get(skill_name)
    if spec is None:
        raise KeyError(f"Unknown skill {skill_name!r}; registered: {sorted(SKILL_QUALITY_SPECS)}")
    out: dict[str, int] = {}
    if quality <= 0:
        return out
    stats = list(spec.quality_stats) + (list(spec.alt_quality_stats) if gemling_quality else [])
    for stat, per_q in stats:
        out[stat] = out.get(stat, 0) + quality_stat_trunc(per_q, quality)
    return out


def skill_base_attack_time_s(skill_name: str, weapon_aps: float, total_speed_mult: float = 1.0) -> float:
    """Attack time for a registered attack skill, honouring gem attack-time overrides and added attack time."""
    spec = SKILL_QUALITY_SPECS[skill_name]
    aps = 1.0 / spec.attack_time_override_s if spec.attack_time_override_s else weapon_aps
    return attack_time_s(aps, spec.skill_as_mult, spec.additional_attack_time_s, total_speed_mult)


# ===========================================================================
# 13. Penetration floor & unified 5-type PoE2 1.0 damage pipeline (`CalcOffence.lua`)
# ===========================================================================


def effective_penetration_res(enemy_res: float, pen: float) -> float:
    """PoE2 penetration floor (`CalcOffence.lua:471-479`): penetration cannot lower resistance below 0%.

    If `enemy_res > 0`, returns `max(enemy_res - max(0, pen), 0)`; if `enemy_res <= 0` (e.g. from Curse / Exposure /
    Rakiata's Flow inversion), returns `enemy_res` unchanged.
    """
    if enemy_res > 0.0:
        return max(enemy_res - max(0.0, pen), 0.0)
    return enemy_res


@functools.lru_cache(maxsize=512)
def _normalize_conv_row_cached(
    src: str, items: tuple[tuple[str, float], ...]
) -> tuple[tuple[tuple[str, float], ...], float]:
    out: dict[str, float] = {}
    total = 0.0
    for dst_raw, frac_raw in items:
        dst = dst_raw.lower()
        if dst not in DAMAGE_TYPES:
            raise KeyError(f"Unknown damage type {dst_raw!r}; expected one of {DAMAGE_TYPES}")
        frac = float(frac_raw)
        if dst != src and frac > 0.0:
            out[dst] = out.get(dst, 0.0) + frac
            total += frac
    if total > 1.0:
        scale = 1.0 / total
        out = {d: v * scale for d, v in out.items()}
        total = 1.0
    return tuple(out.items()), total


def _normalize_conv_row(row: Mapping[str, float] | None, src: str) -> tuple[dict[str, float], float]:
    """Normalize outgoing conversion fractions from `src` (`CalcOffence.lua:74-103`), scaling if sum > 1.0."""
    key_items = tuple((str(dst), float(frac)) for dst, frac in (row or {}).items())
    norm_items, total = _normalize_conv_row_cached(src, key_items)
    return dict(norm_items), total


@dataclass(frozen=True)
class DamagePipelineResult:
    """Resolved 5-type PoE2 1.0 damage pipeline outputs (`CalcOffence.lua:144-224,2598-2680`)."""

    min_by_type: dict[str, float]
    max_by_type: dict[str, float]
    avg_by_type: dict[str, float]
    post_conversion_min: dict[str, float]
    post_conversion_max: dict[str, float]
    gained_min: dict[str, float]
    gained_max: dict[str, float]

    @property
    def total_min(self) -> float:
        return sum(self.min_by_type.values())

    @property
    def total_max(self) -> float:
        return sum(self.max_by_type.values())

    @property
    def total_avg(self) -> float:
        return sum(self.avg_by_type.values())


_DAMAGE_TYPE_IDX: dict[str, int] = {t: i for i, t in enumerate(DAMAGE_TYPES)}
_ConvMapKey = tuple[tuple[str, tuple[tuple[str, float], ...]], ...]
_IDENTITY_CONV_ROWS: tuple[tuple[float, float, float, float, float], ...] = (
    (0.0, 0.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 0.0, 0.0),
)
_IDENTITY_RETAINED: tuple[float, float, float, float, float] = (1.0, 1.0, 1.0, 1.0, 1.0)


def _conv_map_to_key(conv_map: Mapping[str, Mapping[str, float]] | None) -> _ConvMapKey:
    if not conv_map:
        return ()
    return tuple(
        (str(src_k), tuple((str(dst_k), float(frac)) for dst_k, frac in (dst_map or {}).items()))
        for src_k, dst_map in conv_map.items()
    )


def _validate_conv_key_sources(conv_key: _ConvMapKey, label: str) -> dict[str, tuple[tuple[str, float], ...]]:
    validated: dict[str, tuple[tuple[str, float], ...]] = {}
    for src_k, dst_items in conv_key:
        s = src_k.lower()
        if s not in _DAMAGE_TYPE_IDX:
            raise KeyError(f"Unknown {label} source damage type {src_k!r}; expected one of {DAMAGE_TYPES}")
        if s in validated:
            raise ValueError(f"Duplicate case-insensitive {label} source damage type {src_k!r}")
        validated[s] = dst_items
    return validated


@functools.lru_cache(maxsize=4096)
def compile_damage_conversion_matrix(
    skill_conv_key: _ConvMapKey = (),
    global_conv_key: _ConvMapKey = (),
) -> tuple[tuple[tuple[float, float, float, float, float], ...], tuple[float, float, float, float, float]]:
    """Compile skill + simultaneous global conversion into immutable 5-tuples `(conv_rows, retained_tuple)`.

    Preserves exact case-insensitive source/destination validation, >100% row scaling, and PoE2 whole-percent
    largest-remainder rounding (`CalcOffence.lua:2668-2676`). Cached cleanly by immutable tuple keys.
    """
    if not skill_conv_key and not global_conv_key:
        return _IDENTITY_CONV_ROWS, _IDENTITY_RETAINED

    skill_conv_l = _validate_conv_key_sources(skill_conv_key, "skill_conv")
    global_conv_l = _validate_conv_key_sources(global_conv_key, "global_conv")

    norm_global: dict[str, tuple[tuple[tuple[str, float], ...], float]] = {
        t: _normalize_conv_row_cached(t, global_conv_l.get(t, ())) for t in DAMAGE_TYPES
    }

    conv_rows: list[tuple[float, float, float, float, float]] = []
    retained_list: list[float] = []

    for src in DAMAGE_TYPES:
        s_row, s_total = _normalize_conv_row_cached(src, skill_conv_l.get(src, ()))
        s_retained = 1.0 - s_total

        dest_weights = [0.0, 0.0, 0.0, 0.0, 0.0]
        src_idx = _DAMAGE_TYPE_IDX[src]

        if s_retained > 0.0:
            g_row, g_total = norm_global[src]
            dest_weights[src_idx] += s_retained * (1.0 - g_total)
            for g_dst, g_frac in g_row:
                dest_weights[_DAMAGE_TYPE_IDX[g_dst]] += s_retained * g_frac

        for s_dst, s_frac in s_row:
            if s_frac > 0.0:
                g_row, g_total = norm_global[s_dst]
                dest_weights[_DAMAGE_TYPE_IDX[s_dst]] += s_frac * (1.0 - g_total)
                for g_dst, g_frac in g_row:
                    dest_weights[_DAMAGE_TYPE_IDX[g_dst]] += s_frac * g_frac

        # PoE2 stores each outgoing conversion destination as a whole percent (`CalcOffence.lua:2668-2676`).
        # Cap total outgoing rounded conversion at 100% via largest-remainder adjustment so rounding never hits 101%.
        exact_pcts: dict[str, float] = {}
        rounded_pcts: dict[str, int] = {}
        converted_pct_total = 0
        for d_idx, dst in enumerate(DAMAGE_TYPES):
            if d_idx != src_idx:
                val = dest_weights[d_idx] * 100.0
                r_val = lua_round(val)
                exact_pcts[dst] = val
                rounded_pcts[dst] = r_val
                converted_pct_total += r_val
        if converted_pct_total > 100:
            excess = converted_pct_total - 100
            candidates = [dst for dst in DAMAGE_TYPES if dst != src and rounded_pcts[dst] > 0]
            candidates.sort(key=lambda d: (exact_pcts[d] - rounded_pcts[d], _DAMAGE_TYPE_IDX[d]))
            for dst in candidates:
                if excess <= 0:
                    break
                take = min(excess, rounded_pcts[dst])
                rounded_pcts[dst] -= take
                excess -= take
            converted_pct_total = sum(rounded_pcts.values())

        row_vals = [0.0, 0.0, 0.0, 0.0, 0.0]
        for dst, pct in rounded_pcts.items():
            row_vals[_DAMAGE_TYPE_IDX[dst]] = pct / 100.0
        conv_rows.append((row_vals[0], row_vals[1], row_vals[2], row_vals[3], row_vals[4]))
        retained_list.append(max(0.0, 1.0 - converted_pct_total / 100.0))

    return (
        (conv_rows[0], conv_rows[1], conv_rows[2], conv_rows[3], conv_rows[4]),
        (retained_list[0], retained_list[1], retained_list[2], retained_list[3], retained_list[4]),
    )


def resolve_damage_pipeline(
    base_min: Mapping[str, float],
    base_max: Mapping[str, float],
    *,
    skill_conv: Mapping[str, Mapping[str, float]] | None = None,
    global_conv: Mapping[str, Mapping[str, float]] | None = None,
    gain_from_type: Mapping[str, Mapping[str, float]] | None = None,
    gain_from_all: Mapping[str, float] | None = None,
    inc_by_type: Mapping[str, float] | None = None,
    more_by_type: Mapping[str, float] | None = None,
    global_inc: float = 0.0,
    global_more: float = 1.0,
    min_more_by_type: Mapping[str, float] | None = None,
    max_more_by_type: Mapping[str, float] | None = None,
    round_endpoints: bool = True,
) -> DamagePipelineResult:
    """Unified 5-type PoE2 1.0 damage pipeline (`CalcOffence.lua:144-224,2598-2680,4346-4357`).

    All percentages are fractions (`0.50` = 50% conversion/gain/increased; `1.30` = 30% more).
      1. Skill innate conversion (`skill_conv`, scaled if >100%).
      2. Simultaneous global conversion (`global_conv`, applied to both unconverted and skill-converted damage in a
         single pass without global-to-global chaining), rounded to whole percent (`round(amount * 100) / 100`).
      3. Gains (`gain_from_type`, `gain_from_all`) computed strictly from **post-conversion** source damage
         (e.g. 100% Phys→Fire leaves 0 Phys for Phys-as-Extra-Lightning).
      4. Final-type-only increased/more scaling (`1 + global_inc + inc_by_type[t]`, `global_more * more_by_type[t]`)
         plus `min_more_by_type` / `max_more_by_type` (e.g. `Heft` `{"physical": 1.30}` applies ONLY to final max
         Physical and never leaks into generic extra Fire/Elemental damage).
      5. When `round_endpoints=True` (default, matching `CalcOffence.lua:225-226`), final min/max endpoints are
         rounded with `lua_round` (e.g. `5 * 1.10 -> 6`); pass `round_endpoints=False` for unrounded analytic floats.
    """
    b_min_t = (
        float(base_min.get("physical", 0.0)),
        float(base_min.get("fire", 0.0)),
        float(base_min.get("cold", 0.0)),
        float(base_min.get("lightning", 0.0)),
        float(base_min.get("chaos", 0.0)),
    )
    b_max_t = (
        float(base_max.get("physical", 0.0)),
        float(base_max.get("fire", 0.0)),
        float(base_max.get("cold", 0.0)),
        float(base_max.get("lightning", 0.0)),
        float(base_max.get("chaos", 0.0)),
    )

    conv_rows, retained_t = compile_damage_conversion_matrix(
        _conv_map_to_key(skill_conv),
        _conv_map_to_key(global_conv),
    )

    # Step 1+2 application: post-conversion damage by type.
    if conv_rows is _IDENTITY_CONV_ROWS:
        post_min_l = list(b_min_t)
        post_max_l = list(b_max_t)
    else:
        post_min_l = [0.0, 0.0, 0.0, 0.0, 0.0]
        post_max_l = [0.0, 0.0, 0.0, 0.0, 0.0]
        for dt_idx in range(5):
            p_min = b_min_t[dt_idx] * retained_t[dt_idx]
            p_max = b_max_t[dt_idx] * retained_t[dt_idx]
            for src_idx in range(5):
                if src_idx != dt_idx:
                    c = conv_rows[src_idx][dt_idx]
                    if c > 0.0:
                        p_min += b_min_t[src_idx] * c
                        p_max += b_max_t[src_idx] * c
            post_min_l[dt_idx] = p_min
            post_max_l[dt_idx] = p_max

    post_min = {DAMAGE_TYPES[i]: post_min_l[i] for i in range(5)}
    post_max = {DAMAGE_TYPES[i]: post_max_l[i] for i in range(5)}

    # Step 3: Gains from POST-CONVERSION source damage (`CalcOffence.lua:162-179`).
    gained_min_l = [0.0, 0.0, 0.0, 0.0, 0.0]
    gained_max_l = [0.0, 0.0, 0.0, 0.0, 0.0]
    if gain_from_type or gain_from_all:
        gft_rows: list[list[float]] | None = None
        if gain_from_type:
            gft_rows = [[0.0, 0.0, 0.0, 0.0, 0.0] for _ in range(5)]
            for src_k, dst_map in gain_from_type.items():
                s = src_k.lower()
                s_idx = _DAMAGE_TYPE_IDX.get(s)
                if s_idx is None:
                    raise KeyError(f"Unknown gain source type {src_k!r}; expected one of {DAMAGE_TYPES}")
                row = gft_rows[s_idx]
                for dst_k, val in dst_map.items():
                    d = dst_k.lower()
                    d_idx = _DAMAGE_TYPE_IDX.get(d)
                    if d_idx is None:
                        raise KeyError(f"Unknown gain destination type {dst_k!r}; expected one of {DAMAGE_TYPES}")
                    fv = float(val)
                    if fv > 0.0:
                        row[d_idx] += fv

        gfa_vals = [0.0, 0.0, 0.0, 0.0, 0.0]
        if gain_from_all:
            for dst_k, val in gain_from_all.items():
                d = dst_k.lower()
                d_idx = _DAMAGE_TYPE_IDX.get(d)
                if d_idx is None:
                    raise KeyError(f"Unknown gain_from_all destination {dst_k!r}; expected one of {DAMAGE_TYPES}")
                fv = float(val)
                if fv > 0.0:
                    gfa_vals[d_idx] += fv

        for dst_idx in range(5):
            g_all = gfa_vals[dst_idx]
            g_min = 0.0
            g_max = 0.0
            for src_idx in range(5):
                g_mult = (gft_rows[src_idx][dst_idx] if gft_rows is not None else 0.0) + g_all
                if g_mult > 0.0:
                    g_min += post_min_l[src_idx] * g_mult
                    g_max += post_max_l[src_idx] * g_mult
            gained_min_l[dst_idx] = g_min
            gained_max_l[dst_idx] = g_max

    gained_min = {DAMAGE_TYPES[i]: gained_min_l[i] for i in range(5)}
    gained_max = {DAMAGE_TYPES[i]: gained_max_l[i] for i in range(5)}

    # Step 4: Final-type-only increased/more scaling + min/max roll-specific more multipliers (`CalcOffence.lua:207-226`).
    inc_l = {k.lower(): float(v) for k, v in (inc_by_type or {}).items()} if inc_by_type else {}
    more_l = {k.lower(): float(v) for k, v in (more_by_type or {}).items()} if more_by_type else {}
    min_m_l = {k.lower(): float(v) for k, v in (min_more_by_type or {}).items()} if min_more_by_type else {}
    max_m_l = {k.lower(): float(v) for k, v in (max_more_by_type or {}).items()} if max_more_by_type else {}

    out_min: dict[str, float] = {}
    out_max: dict[str, float] = {}
    out_avg: dict[str, float] = {}
    for dt_idx in range(5):
        dt = DAMAGE_TYPES[dt_idx]
        s_min = post_min_l[dt_idx] + gained_min_l[dt_idx]
        s_max = post_max_l[dt_idx] + gained_max_l[dt_idx]
        if s_min == 0.0 and s_max == 0.0:
            out_min[dt] = 0.0
            out_max[dt] = 0.0
            out_avg[dt] = 0.0
            continue
        inc = max(0.0, 1.0 + global_inc + inc_l.get(dt, 0.0))
        more = max(0.0, global_more * more_l.get(dt, 1.0))
        min_m = max(0.0, min_m_l.get(dt, 1.0))
        max_m = max(0.0, max_m_l.get(dt, 1.0))
        f_min = s_min * inc * more * min_m
        f_max = s_max * inc * more * max_m
        if round_endpoints:
            f_min = float(lua_round(f_min))
            f_max = float(lua_round(f_max))
        out_min[dt] = f_min
        out_max[dt] = f_max
        out_avg[dt] = (f_min + f_max) / 2.0

    return DamagePipelineResult(
        min_by_type=out_min,
        max_by_type=out_max,
        avg_by_type=out_avg,
        post_conversion_min=post_min,
        post_conversion_max=post_max,
        gained_min=gained_min,
        gained_max=gained_max,
    )


# ===========================================================================
# 14. Shared Persistent Spirit Buffs & Supports (Priority-1 PoE2 1.0+ Datamine)
# ===========================================================================

#: Exact Priority-1 PoE2 1.0+ persistent Spirit support effects (`data/poe2db_1.0/{Clarity,Vitality,Cannibalism,Herbalism,Precision}_{I,II}.txt`).
PERSISTENT_SPIRIT_SUPPORT_EFFECTS: dict[str, dict[str, float]] = {
    "Clarity I": {"spirit": 10.0, "mana_regen_inc_pct": 30.0},
    "Clarity II": {"spirit": 20.0, "mana_regen_inc_pct": 50.0},
    "Vitality I": {"spirit": 20.0, "life_regen_pct_s": 1.0},
    "Vitality II": {"spirit": 40.0, "life_regen_pct_s": 2.0},
    "Cannibalism I": {"spirit": 15.0, "life_on_kill_pct": 2.0},
    "Cannibalism II": {"spirit": 30.0, "life_on_kill_pct": 3.0},
    "Herbalism I": {"spirit": 15.0, "life_flask_rec_inc_pct": 30.0},
    "Herbalism II": {"spirit": 30.0, "life_flask_rec_inc_pct": 50.0},
    "Precision I": {"spirit": 10.0, "accuracy_inc_pct": 30.0},
    "Precision II": {"spirit": 20.0, "accuracy_inc_pct": 50.0},
}


def wind_dancer_stage_interval_s(gem_lv: int) -> float:
    """PoE2 1.0+ Wind Dancer stage gain interval: `1.44s` (Lv4) -> `1.12s` (Lv20) (`Wind_Dancer.txt:23,237`)."""
    lv = max(4, min(20, int(gem_lv)))
    return round(1.52 - 0.02 * lv, 4)


def wind_dancer_expected_stages(
    base_evasion: float,
    monster_accuracy: float,
    *,
    gem_lv: int = 20,
    incoming_attack_rate_s: float = 1.0,
) -> float:
    """Exact 4-state continuous-time Markov steady-state stages for PoE2 1.0+ Wind Dancer.

    Priority-1 `Wind_Dancer.txt:21-25,237`: 3 maximum stages, +10% more Evasion Rating per stage,
    gain 1 stage every `(1.52 - 0.02 * lv)` s (Lv4..20), lose ALL stages when hit by an enemy.
    """
    if incoming_attack_rate_s <= 0.0:
        return 3.0
    g = 1.0 / max(0.5, wind_dancer_stage_interval_s(gem_lv))
    h = []
    for k in range(4):
        ev_k = max(0.0, float(base_evasion)) * (1.0 + 0.10 * k)
        p_ev = min(0.95, float(player_evade_chance(ev_k, monster_accuracy))) if ev_k > 0.0 else 0.0
        h.append(incoming_attack_rate_s * (1.0 - p_ev))
    pi0 = 1.0
    pi1 = pi0 * g / (g + h[1])
    pi2 = pi1 * g / (g + h[2])
    pi3 = pi2 * g / max(1e-6, h[3])
    return (pi1 + 2.0 * pi2 + 3.0 * pi3) / (pi0 + pi1 + pi2 + pi3)


def wind_dancer_expected_evasion_mult(
    base_evasion: float,
    monster_accuracy: float,
    *,
    gem_lv: int = 20,
    incoming_attack_rate_s: float = 1.0,
) -> float:
    """Expected `1 + 0.10 * E[stages]` Evasion multiplier for Wind Dancer (`Wind_Dancer.txt:21-25`)."""
    return 1.0 + 0.10 * wind_dancer_expected_stages(
        base_evasion,
        monster_accuracy,
        gem_lv=gem_lv,
        incoming_attack_rate_s=incoming_attack_rate_s,
    )


def ghost_dance_shroud_interval_s(gem_lv: int) -> float:
    """PoE2 1.0+ Ghost Dance shroud gain interval: `11.7s` (Lv4) -> `10.1s` (Lv20) (`Ghost_Dance.txt:14`)."""
    lv = max(4, min(20, int(gem_lv)))
    return round(12.1 - 0.1 * lv, 4)


def ghost_dance_es_regen_s(
    evasion: float,
    monster_accuracy: float,
    *,
    gem_lv: int = 20,
    incoming_attack_rate_s: float = 1.0,
) -> float:
    """Expected steady-state ES regeneration/s from PoE2 1.0+ Ghost Dance (`Ghost_Dance.txt:14-19`).

    Priority-1 `Ghost_Dance.txt:14-19`: Gain a Ghost Shroud every `11.7..10.1s` (max 3), lose a Shroud
    when hit, and regenerate Energy Shield equal to `2%` of Evasion Rating per second for 4.0s
    ("Recently") after losing a Shroud. Steady-state Shroud consumption rate is bounded by both
    the Shroud gain rate `1 / interval_s` and incoming un-evaded hit rate `r_hit`, giving
    expected "Recently" (4.0s) uptime `min(1.0, 4.0 * min(r_hit, 1 / interval_s))`.
    """
    ev = max(0.0, float(evasion))
    if ev <= 0.0 or incoming_attack_rate_s <= 0.0:
        return 0.0
    p_ev = min(0.95, float(player_evade_chance(ev, monster_accuracy)))
    r_hit = incoming_attack_rate_s * (1.0 - p_ev)
    r_gain = 1.0 / max(1.0, ghost_dance_shroud_interval_s(gem_lv))
    r_consume = min(r_hit, r_gain)
    recent_uptime = min(1.0, 4.0 * r_consume)
    return 0.02 * ev * recent_uptime
