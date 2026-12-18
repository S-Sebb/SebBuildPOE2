"""Per-stage search coverage tracking for Phase B reporting."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

TRACKED_DIMENSIONS: tuple[str, ...] = (
    "jewel_sockets_and_choices",
    "attribute_travel",
    "weapon_set_split",
    "gear_bases_affixes_runes_anoints",
    "support_links",
    "main_secondary_skill",
    "herald_grasp_clear",
    "keystones",
    "ascendancy_paths",
    "defense_type",
)


class CoverageTracker:
    """Tracks reachable notable/keystone counts, varied dimensions, and distinct archetypes."""

    def __init__(
        self,
        reachable_notables: Iterable[str],
        reachable_keystones: Iterable[str],
        node_names: Mapping[str, str] | None = None,
    ) -> None:
        self.reachable_notables = frozenset(str(n) for n in reachable_notables)
        self.reachable_keystones = frozenset(str(n) for n in reachable_keystones)
        self.node_names = dict(node_names or {})
        self.notable_counts: Counter[str] = Counter()
        self.keystone_counts: Counter[str] = Counter()
        self.dimension_values: dict[str, set[str]] = {d: set() for d in TRACKED_DIMENSIONS}
        self.archetypes: Counter[str] = Counter()
        self.region_signatures: set[str] = set()
        self.distinct_sigs: set[str] = set()
        self.full_sim_evals = 0
        self.prescreen_evals = 0
        self.prescreen_dropped = 0
        self.cache_hits = 0

    def record_full_sim(
        self,
        nodes: Iterable[str],
        *,
        archetype: str = "unknown",
        dimensions: Mapping[str, Any] | None = None,
        region_sig: str | None = None,
        sig: str | None = None,
    ) -> None:
        self.full_sim_evals += 1
        if sig:
            self.distinct_sigs.add(str(sig)[:24])
        self.archetypes[str(archetype)] += 1
        if region_sig:
            self.region_signatures.add(str(region_sig))
        for nid in nodes:
            s = str(nid)
            if s in self.reachable_notables:
                self.notable_counts[s] += 1
            elif s in self.reachable_keystones:
                self.keystone_counts[s] += 1
        if dimensions:
            for k, v in dimensions.items():
                if k in self.dimension_values and v is not None:
                    self.dimension_values[k].add(str(v))

    def record_cache_hit(
        self,
        sig: str | None = None,
        *,
        nodes: Iterable[str] | None = None,
        archetype: str | None = None,
        dimensions: Mapping[str, Any] | None = None,
        region_sig: str | None = None,
    ) -> None:
        """Record a cached full-sim evaluation so ``distinct_evaluated`` is independent of cache warmth."""
        self.cache_hits += 1
        if sig:
            self.distinct_sigs.add(str(sig)[:24])
        if archetype is not None:
            self.archetypes[str(archetype)] += 1
        if region_sig:
            self.region_signatures.add(str(region_sig))
        if nodes is not None:
            for nid in nodes:
                s = str(nid)
                if s in self.reachable_notables:
                    self.notable_counts[s] += 1
                elif s in self.reachable_keystones:
                    self.keystone_counts[s] += 1
        if dimensions:
            for k, v in dimensions.items():
                if k in self.dimension_values and v is not None:
                    self.dimension_values[k].add(str(v))

    def merge(self, other_dict: Mapping[str, Any]) -> None:
        """Merge a serialized tracker dict from a worker process or checkpoint."""
        self.full_sim_evals += int(other_dict.get("full_sim_evals", 0))
        self.prescreen_evals += int(other_dict.get("prescreen_evals", 0))
        self.prescreen_dropped += int(other_dict.get("prescreen_dropped", 0))
        self.cache_hits += int(other_dict.get("cache_hits", 0))
        self.notable_counts.update(other_dict.get("notable_counts") or {})
        self.keystone_counts.update(other_dict.get("keystone_counts") or {})
        self.archetypes.update(other_dict.get("archetypes") or {})
        self.region_signatures.update(other_dict.get("region_signatures") or ())
        self.distinct_sigs.update(other_dict.get("distinct_sigs") or ())
        for k, vals in (other_dict.get("dimension_values") or {}).items():
            if k in self.dimension_values:
                self.dimension_values[k].update(vals)

    def to_dict(self) -> dict[str, Any]:
        return {
            "full_sim_evals": self.full_sim_evals,
            "distinct_evaluated": len(self.distinct_sigs)
            if self.distinct_sigs
            else (self.full_sim_evals + self.cache_hits),
            "prescreen_evals": self.prescreen_evals,
            "prescreen_dropped": self.prescreen_dropped,
            "cache_hits": self.cache_hits,
            "notable_counts": dict(self.notable_counts),
            "keystone_counts": dict(self.keystone_counts),
            "archetypes": dict(self.archetypes),
            "region_signatures": sorted(self.region_signatures),
            "distinct_sigs": sorted(self.distinct_sigs),
            "dimension_values": {k: sorted(v) for k, v in self.dimension_values.items()},
        }

    def summary(self) -> dict[str, Any]:
        n_tot = len(self.reachable_notables)
        n_seen = sum(1 for n in self.reachable_notables if self.notable_counts.get(n, 0) > 0)
        k_tot = len(self.reachable_keystones)
        k_seen = sum(1 for k in self.reachable_keystones if self.keystone_counts.get(k, 0) > 0)
        unseen_frac = (n_tot - n_seen) / n_tot if n_tot else 0.0
        varied = [d for d in TRACKED_DIMENSIONS if len(self.dimension_values[d]) >= 2]
        fixed = [d for d in TRACKED_DIMENSIONS if len(self.dimension_values[d]) < 2]
        return {
            "full_sim_evals": self.full_sim_evals,
            "distinct_evaluated": len(self.distinct_sigs)
            if self.distinct_sigs
            else (self.full_sim_evals + self.cache_hits),
            "prescreen_evals": self.prescreen_evals,
            "prescreen_dropped": self.prescreen_dropped,
            "cache_hits": self.cache_hits,
            "reachable_notables": n_tot,
            "evaluated_notables": n_seen,
            "never_evaluated_notables": n_tot - n_seen,
            "never_evaluated_notable_frac": round(unseen_frac, 4),
            "reachable_keystones": k_tot,
            "evaluated_keystones": k_seen,
            "distinct_archetypes": len(self.archetypes),
            "distinct_regions": len(self.region_signatures),
            "archetype_counts": dict(self.archetypes),
            "varied_dimensions": varied,
            "fixed_dimensions": fixed,
            "dimension_cardinality": {d: len(self.dimension_values[d]) for d in TRACKED_DIMENSIONS},
            "top_notables": [
                {"id": nid, "name": self.node_names.get(nid, nid), "count": cnt}
                for nid, cnt in self.notable_counts.most_common(15)
            ],
            "keystones": [
                {"id": nid, "name": self.node_names.get(nid, nid), "count": cnt}
                for nid, cnt in self.keystone_counts.most_common()
            ],
        }
