"""
Whole-Tree Zero-Value Auditor & Deterministic Bossing/Clearing Node Scorer.

Enforces the strict SebBuildPOE2 rule:
  **NO relevant passive node (small passive, `+5` attribute travel node, notable, or keystone) in
  `data/reference/tree-1.0.0.json` may ever evaluate to `0.0` across all scenarios (Bossing + Clearing +
  Defence/Sustain/Utility); ONLY verified architectural misses for the given `BuildArchetypeProfile` may
  evaluate to `0.0`.**
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.tree_parser import (
    BuildArchetypeProfile,
    NodeKind,
    ParsedNodeStats,
    load_tree_data,
    parse_single_node,
    parse_tree_nodes,
)

RelevanceStatus = Literal["RELEVANT", "ARCHITECTURAL_MISS", "EMPTY_OR_SOCKET"]


# ===========================================================================
# 1. Node Relevance Classification
# ===========================================================================


@dataclass(frozen=True)
class NodeRelevance:
    """Explicit relevance classification for a single passive node under a `BuildArchetypeProfile`."""

    node_id: str
    name: str
    kind: NodeKind
    status: RelevanceStatus
    reason: str
    relevant_lines: tuple[str, ...] = ()
    missed_lines: tuple[tuple[str, str], ...] = ()
    unmatched_lines: tuple[str, ...] = ()


def classify_node_relevance(
    node: Mapping[str, object] | ParsedNodeStats,
    profile: BuildArchetypeProfile,
    *,
    node_id: str = "",
) -> NodeRelevance:
    """Classify a raw tree node (or `ParsedNodeStats`) as `RELEVANT`, `ARCHITECTURAL_MISS`, or `EMPTY_OR_SOCKET`."""
    if isinstance(node, ParsedNodeStats):
        pn = node
    else:
        nid = str(node_id or node.get("skill", node.get("id", "")))
        pn = parse_single_node(nid, node, profile)

    if pn.kind in ("empty", "jewel_socket"):
        reason = "jewel_socket" if pn.kind == "jewel_socket" else "mastery_or_empty_node"
        return NodeRelevance(
            node_id=pn.node_id,
            name=pn.name,
            kind=pn.kind,
            status="EMPTY_OR_SOCKET",
            reason=reason,
        )

    rel_lines = tuple(pl.raw_line for pl in pn.parsed_lines if pl.bucket is not None)
    if pn.has_relevant_stats or pn.unmatched_lines:
        if pn.unmatched_lines and not pn.has_relevant_stats:
            reason = f"unparsed_relevant_lines:{len(pn.unmatched_lines)}"
        elif pn.is_travel:
            reason = "travel_attribute_node"
        else:
            active_buckets = [
                b
                for b in (
                    "boss",
                    "clear",
                    "offence",
                    "defence",
                    "sustain",
                    "utility",
                    "attributes",
                    "conditionals",
                    "downsides",
                )
                if getattr(pn, b)
            ]
            reason = "relevant:" + ",".join(active_buckets)
        return NodeRelevance(
            node_id=pn.node_id,
            name=pn.name,
            kind=pn.kind,
            status="RELEVANT",
            reason=reason,
            relevant_lines=rel_lines,
            missed_lines=pn.missed_lines,
            unmatched_lines=pn.unmatched_lines,
        )

    # Every stat line was a verified architectural miss!
    miss_reasons = sorted({r for _, r in pn.missed_lines})
    reason = "architectural_miss:" + (",".join(miss_reasons) if miss_reasons else "no_applicable_stats")
    return NodeRelevance(
        node_id=pn.node_id,
        name=pn.name,
        kind=pn.kind,
        status="ARCHITECTURAL_MISS",
        reason=reason,
        relevant_lines=(),
        missed_lines=pn.missed_lines,
        unmatched_lines=(),
    )


# ===========================================================================
# 2. Deterministic Bossing vs. Clearing + Defence/Sustain/Utility Scorer
# ===========================================================================


@dataclass(frozen=True)
class ScoreWeights:
    """Scenario & domain weights for `score_node_boss_clear` (customizable per build optimizer)."""

    boss_weight: float = 1.0
    clear_weight: float = 0.65
    defence_weight: float = 0.75
    sustain_weight: float = 0.65
    utility_weight: float = 0.45
    attribute_weight: float = 0.50
    downside_weight: float = 0.40


DEFAULT_SCORE_WEIGHTS: ScoreWeights = ScoreWeights()

# Per-key normalization multipliers so 1% AS, 10% inc dmg, +5 attr, binary conditionals all land on a clean scale.
_OFFENCE_KEY_WEIGHT: dict[str, float] = {
    "attack_speed": 2.2,
    "skill_speed": 2.4,
    "crit_chance_inc": 0.9,
    "crit_multi": 1.1,
    "extra_cold": 2.5,
    "extra_fire": 2.5,
    "extra_light": 2.5,
    "extra_chaos": 2.5,
    "extra_phys_cold": 2.2,
    "extra_phys_fire": 2.2,
    "extra_phys_light": 2.2,
    "extra_phys_chaos": 2.2,
    "pen_fire": 1.6,
    "pen_cold": 1.6,
    "pen_light": 1.6,
    "pen_elemental": 1.8,
    "max_rage": 3.0,
    "rage_on_melee_hit": 5.0,
    "acc_pct": 0.45,
    "acc_flat": 0.08,
    "frenzy_dmg_8s": 0.85,
    "frenzy_speed_8s": 2.0,
    "dmg_per_recent_warcry": 1.5,
    "inc_atk_full_life": 0.65,
    "inc_atk_low_life": 0.35,
    "ailment_scaling": 0.60,
    "bleed_scaling": 0.70,
    "offence_stat": 0.55,
}

_BOSS_KEY_WEIGHT: dict[str, float] = {
    "cm_boss": 1.2,
    "inc_hit_boss": 1.0,
    "ailment_chance_vs_rare_unique": 0.8,
    "glory_per_s_rare_unique": 24.0,
    "culling_vs_marked": 14.0,
    "culling_strike": 15.0,
    "culling_threshold_inc": 0.6,
    "low_life_enemy_hit_dmg": 0.55,
    "low_life_enemy_crit_dmg": 0.65,
    "high_alert_enemy_crit_dmg": 0.70,
    "opening_blow_dmg": 0.35,
    "boss_conditional_bonus": 0.80,
}

_CLEAR_KEY_WEIGHT: dict[str, float] = {
    "killed_recently_as": 1.8,
    "killed_recently_ms": 2.0,
    "killed_recently_dmg": 0.85,
    "killed_recently_aoe": 1.0,
    "life_on_kill": 2.5,
    "mana_on_kill": 2.5,
    "on_kill_bonus": 1.5,
    "opening_blow_dmg": 0.65,
    "culling_strike": 10.0,
    "culling_threshold_inc": 0.45,
    "inc_aoe": 1.0,
}

_DEFENCE_KEY_WEIGHT: dict[str, float] = {
    "life_flat": 0.30,
    "life_pct": 3.0,
    "evasion_pct": 0.75,
    "es_pct": 0.90,
    "armour_pct": 0.75,
    "ev_to_deflect": 1.1,
    "armour_to_ele": 0.95,
    "fire_res": 1.2,
    "cold_res": 1.2,
    "light_res": 1.2,
    "chaos_res": 1.8,
    "max_fire_res": 12.0,
    "max_cold_res": 12.0,
    "max_light_res": 12.0,
    "max_chaos_res": 12.0,
    "mom_pct": 0.85,
    "spectral_ward": 25.0,
    "subterfuge_mask": 25.0,
    "cannot_be_blinded_full_life": 8.0,
    "evasion_full_life": 0.50,
    "stun_thresh_full_life": 0.40,
    "evasion_while_has_es": 0.65,
    "defence_stat": 0.55,
}

_SUSTAIN_KEY_WEIGHT: dict[str, float] = {
    "celestial_concoction": 30.0,
    "mana_cost_eff": 1.3,
    "cost_efficiency": 1.4,
    "attack_cost_efficiency": 1.4,
    "mana_cost_converted_to_life": 0.65,
    "mana_regen_pct": 0.65,
    "stealth_mana_regen": 0.60,
    "mreg_on_full_life": 0.45,
    "life_regen_pct": 8.0,
    "inc_life_regen_rate": 0.70,
    "inc_life_recovery_rate": 1.2,
    "inc_life_leeched": 0.85,
    "life_recoup_pct": 0.80,
    "mana_recoup_pct": 0.65,
    "deflected_recoup_life": 0.65,
    "faster_es_recharge_start": 0.65,
    "faster_es_recharge_not_full_life": 0.55,
    "es_recharge_rate": 0.60,
    "flask_mana_rec_inc": 0.65,
    "flask_life_rec_inc": 0.65,
    "flask_no_consume_chance": 0.90,
    "mana_flat": 0.15,
    "mana_pct": 0.70,
    "sustain_stat": 0.55,
}

_UTILITY_KEY_WEIGHT: dict[str, float] = {
    "move_speed": 3.0,
    "warcry_cdr": 0.95,
    "inc_aoe": 0.50,
    "utility_stat": 0.50,
}

_ATTR_KEY_WEIGHT: dict[str, float] = {
    "travel_attr_choice": 1.0,
    "str": 0.85,
    "dex": 0.85,
    "int": 0.85,
    "pct_attr": 3.5,
    "pct_str": 2.2,
    "pct_dex": 2.2,
    "pct_int": 2.2,
    "attr_stat": 0.70,
}


@dataclass(frozen=True)
class NodeScoreBreakdown:
    """Deterministic multi-scenario valuation for one passive node."""

    boss_score: float
    clear_score: float
    defence_score: float
    sustain_score: float
    utility_score: float
    total_score: float
    penalty_score: float = 0.0

    @property
    def max_abs_component(self) -> float:
        return max(
            abs(self.boss_score),
            abs(self.clear_score),
            abs(self.defence_score),
            abs(self.sustain_score),
            abs(self.utility_score),
            abs(self.penalty_score),
            abs(self.total_score),
        )


def _sum_weighted(bucket: Mapping[str, float], table: Mapping[str, float], default_w: float = 0.75) -> float:
    tot = 0.0
    for k, val in bucket.items():
        w = table.get(k, default_w)
        tot += abs(float(val)) * w
    return tot


def score_node_boss_clear(
    parsed_node: ParsedNodeStats,
    profile: BuildArchetypeProfile,
    weights: ScoreWeights | None = None,
) -> NodeScoreBreakdown:
    """Compute a clean deterministic Bossing vs. Clearing + Defence/Sustain/Utility score for `parsed_node`.

    * Pure Bossing stats contribute ONLY to `boss_score` (never `clear_score`).
    * Pure Clearing stats contribute ONLY to `clear_score` (never `boss_score`).
    * Shared offence stats contribute to BOTH `boss_score` and `clear_score`.
    * Attributes contribute to `utility_score` (and `defence_score` for Str/Int/Dex secondary scaling).
    * Downsides are reported in `penalty_score` and subtracted from `total_score` (and if a node is pure downside,
      `total_score < 0.0` so its non-zero negative impact is still visible to any optimizer or auditor!).
    """
    w = weights if weights is not None else DEFAULT_SCORE_WEIGHTS
    if not parsed_node.has_relevant_stats:
        return NodeScoreBreakdown(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    shared_off = _sum_weighted(parsed_node.offence, _OFFENCE_KEY_WEIGHT, default_w=0.80)
    boss_only = _sum_weighted(parsed_node.boss, _BOSS_KEY_WEIGHT, default_w=0.85)
    clear_only = _sum_weighted(parsed_node.clear, _CLEAR_KEY_WEIGHT, default_w=0.85)

    boss_score = boss_only + shared_off
    clear_score = clear_only + shared_off
    defence_score = _sum_weighted(parsed_node.defence, _DEFENCE_KEY_WEIGHT, default_w=0.65)
    sustain_score = _sum_weighted(parsed_node.sustain, _SUSTAIN_KEY_WEIGHT, default_w=0.65)
    utility_score = _sum_weighted(parsed_node.utility, _UTILITY_KEY_WEIGHT, default_w=0.55)
    attr_score = _sum_weighted(parsed_node.attributes, _ATTR_KEY_WEIGHT, default_w=0.80)
    utility_score += attr_score * w.attribute_weight

    # Keystones / binary conditionals that carry major build-defining impact even without numeric small stats
    # (never inflate pure-downside nodes like Overzealous for Attack builds or Raw Mana under Blood Magic!)
    if (
        parsed_node.conditionals
        and not parsed_node.downsides
        and (boss_score + clear_score + defence_score + sustain_score + utility_score) == 0.0
    ):
        cond_bonus = 12.0 * len(parsed_node.conditionals)
        if parsed_node.kind == "keystone":
            defence_score += cond_bonus
        else:
            utility_score += cond_bonus

    penalty_score = sum(max(1.0, abs(float(v))) * 0.65 for v in parsed_node.downsides.values())

    total_score = (
        boss_score * w.boss_weight
        + clear_score * w.clear_weight
        + defence_score * w.defence_weight
        + sustain_score * w.sustain_weight
        + utility_score * w.utility_weight
        - penalty_score * w.downside_weight
    )
    # Guard against accidental exact cancellation when both positive and negative terms exist on a relevant node
    if (
        abs(total_score) < 1e-9
        and (boss_score + clear_score + defence_score + sustain_score + utility_score + penalty_score) > 0.0
    ):
        total_score = 1e-4 if penalty_score <= 0.0 else -1e-4

    return NodeScoreBreakdown(
        boss_score=round(boss_score, 4),
        clear_score=round(clear_score, 4),
        defence_score=round(defence_score, 4),
        sustain_score=round(sustain_score, 4),
        utility_score=round(utility_score, 4),
        total_score=round(total_score, 4),
        penalty_score=round(penalty_score, 4),
    )


# ===========================================================================
# 3. Whole-Tree Zero-Value Auditor
# ===========================================================================


@dataclass(frozen=True)
class ZeroNodeRecord:
    """One unexplained zero-value relevant node caught by `audit_tree_zero_value`."""

    node_id: str
    name: str
    kind: NodeKind
    stats: tuple[str, ...]
    unmatched_lines: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class KindAuditStats:
    """Per-kind counts (`small`, `travel`, `notable`, `keystone`) from a whole-tree audit."""

    total: int
    relevant_nonzero: int
    architectural_miss: int
    unexplained_zero: int


@dataclass(frozen=True)
class TreeAuditReport:
    """Complete whole-tree audit result over all non-ascendancy nodes in `tree-1.0.0.json`."""

    profile_name: str
    total_non_ascendancy_nodes: int
    empty_or_socket_nodes: int
    by_kind: dict[str, KindAuditStats]
    unexplained_zero_nodes: tuple[ZeroNodeRecord, ...] = ()
    architectural_miss_reasons: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return len(self.unexplained_zero_nodes) == 0

    def summary_markdown(self) -> str:
        """Render a concise Markdown audit summary table suitable for PR descriptions or logs."""
        lines = [
            f"### Whole-Tree Zero-Value Audit — `{self.profile_name}`",
            "| Node Kind | Total | Relevant (Non-Zero) | Architectural Miss | Unexplained Zero |",
            "|---|---:|---:|---:|---:|",
        ]
        for k in ("small", "travel", "notable", "keystone"):
            st = self.by_kind[k]
            lines.append(
                f"| `{k}` | {st.total} | {st.relevant_nonzero} | {st.architectural_miss} | {st.unexplained_zero} |"
            )
        tot_n = sum(st.total for st in self.by_kind.values())
        tot_r = sum(st.relevant_nonzero for st in self.by_kind.values())
        tot_m = sum(st.architectural_miss for st in self.by_kind.values())
        tot_z = sum(st.unexplained_zero for st in self.by_kind.values())
        lines.append(f"| **Total active** | **{tot_n}** | **{tot_r}** | **{tot_m}** | **{tot_z}** |")
        return "\n".join(lines)


def audit_tree_zero_value(
    profile: BuildArchetypeProfile,
    score_fn: Callable[[ParsedNodeStats, BuildArchetypeProfile], NodeScoreBreakdown | float] | None = None,
    *,
    tree_path: Path = _P.TREE_JSON,
) -> TreeAuditReport:
    """Audit EVERY non-ascendancy node in `data/reference/tree-1.0.0.json` against `profile`.

    A relevant node passes iff its evaluation is non-zero across at least one scenario/component (`boss_score`,
    `clear_score`, `defence_score`, `sustain_score`, `utility_score`, `penalty_score`, or `total_score`).
    """
    raw = load_tree_data(tree_path)
    parsed_map = parse_tree_nodes(profile, tree_path)
    scorer = score_fn if score_fn is not None else score_node_boss_clear

    counts: dict[str, list[int]] = {
        "small": [0, 0, 0, 0],  # total, relevant_nonzero, arch_miss, unexplained_zero
        "travel": [0, 0, 0, 0],
        "notable": [0, 0, 0, 0],
        "keystone": [0, 0, 0, 0],
    }
    miss_reasons: Counter[str] = Counter()
    unexplained: list[ZeroNodeRecord] = []
    empty_or_socket = 0
    total_non_asc = 0

    for nid, ndata in raw["nodes"].items():
        if ndata.get("ascendancyId"):
            continue
        total_non_asc += 1
        pn = parsed_map[str(nid)]
        rel = classify_node_relevance(pn, profile)
        if rel.status == "EMPTY_OR_SOCKET":
            empty_or_socket += 1
            continue
        kind_key = pn.kind if pn.kind in counts else "small"
        counts[kind_key][0] += 1

        if rel.status == "ARCHITECTURAL_MISS":
            counts[kind_key][2] += 1
            for _, r in rel.missed_lines:
                miss_reasons[r] += 1
            continue

        # Relevant node: verify score is strictly non-zero!
        sc = scorer(pn, profile)
        if isinstance(sc, NodeScoreBreakdown):
            is_nonzero = sc.max_abs_component > 0.0
        else:
            is_nonzero = abs(float(sc)) > 0.0

        if is_nonzero:
            counts[kind_key][1] += 1
        else:
            counts[kind_key][3] += 1
            unexplained.append(
                ZeroNodeRecord(
                    node_id=pn.node_id,
                    name=pn.name,
                    kind=pn.kind,
                    stats=tuple(str(x) for x in (ndata.get("stats") or ())),
                    unmatched_lines=pn.unmatched_lines,
                    reason=rel.reason,
                )
            )

    by_kind = {
        k: KindAuditStats(total=v[0], relevant_nonzero=v[1], architectural_miss=v[2], unexplained_zero=v[3])
        for k, v in counts.items()
    }
    return TreeAuditReport(
        profile_name=profile.name,
        total_non_ascendancy_nodes=total_non_asc,
        empty_or_socket_nodes=empty_or_socket,
        by_kind=by_kind,
        unexplained_zero_nodes=tuple(unexplained),
        architectural_miss_reasons=dict(miss_reasons.most_common()),
    )
