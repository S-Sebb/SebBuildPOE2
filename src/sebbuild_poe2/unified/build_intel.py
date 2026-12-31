"""Build Intelligence, Synergy Decomposition, Shadow Pricing, & Stage Transition Guards.

Clean-room absorption of high-value build-analysis algorithms from open-source PoE2
tooling (``grayslawson/exile-mcp`` and ``liuzhanhao-923/poe2-next-upgrade``), backed
exclusively by ``SebBuildPOE2``'s deterministic PoE2 1.0.1 simulator and Priority-1 data.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

# Verified against data/poe2db_1.0/augments_1.0.json:
# Desert/Glacial/Storm +14% single ele res, Soul Core of Tacati +13% chaos res, Soul Core of Citaqualotl +6% all ele res.
RUNE_COMPENSATION_TABLE: tuple[tuple[str, dict[str, float]], ...] = (
    ("Desert Rune", {"fire_res": 14.0}),
    ("Glacial Rune", {"cold_res": 14.0}),
    ("Storm Rune", {"light_res": 14.0}),
    ("Soul Core of Tacati", {"chaos_res": 13.0}),
    ("Soul Core of Citaqualotl", {"fire_res": 6.0, "cold_res": 6.0, "light_res": 6.0}),
)

DamageCadence = Literal["per_hit_burst", "dot_single_instance", "cooldown_trigger", "sustained_hit"]
SlotSafety = Literal["SAFE", "FIXABLE_WITH_RUNES", "BREAKS_CONSTRAINTS"]


@dataclass(frozen=True)
class SlotConstraintEntry:
    slot: str
    item_name: str
    status: SlotSafety
    replacement_floors: dict[str, float]
    swappable_sockets: int
    rune_fixes: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class SynergyDecomposition:
    labels: tuple[str, ...]
    baseline_value: float
    full_value: float
    independent_product: float
    extra_vs_product_pct: float
    shapley_pp: dict[str, float]
    mobius_effects: dict[tuple[str, ...], float]


@dataclass(frozen=True)
class ShadowPriceEntry:
    resource: str
    delta_amount: float
    delta_objective: float
    marginal_per_unit: float
    shared_cost_key: str | None = None


@dataclass(frozen=True)
class InvariantDiffFinding:
    code: str
    severity: Literal["WARNING", "HIGH"]
    message: str


@dataclass(frozen=True)
class WaystoneCheckResult:
    safe_mods: tuple[str, ...]
    warning_mods: tuple[str, ...]
    brick_mods: tuple[str, ...]
    revive_note: str
    ttk_note: str


@dataclass(frozen=True)
class EquipOrderResult:
    order: tuple[str, ...]
    valid: bool
    needs_temp_attribute_bridge: bool
    bridge_slots: tuple[str, ...]
    deficits: dict[str, int]


def classify_damage_cadence(skill_spec: Any) -> DamageCadence:
    """Classify a skill's damage cadence for speed-perturbation discounting in weight probes."""
    if bool(getattr(skill_spec, "is_dot_skill", False)):
        return "dot_single_instance"
    if float(getattr(skill_spec, "cooldown_s", 0.0) or 0.0) >= 1.5 or bool(getattr(skill_spec, "is_triggered", False)):
        return "cooldown_trigger"
    if (
        bool(getattr(skill_spec, "consumes_frenzy_charges", False))
        or float(getattr(skill_spec, "glory_cost", 0.0) or 0.0) > 0.0
    ):
        return "per_hit_burst"
    return "sustained_hit"


def speed_probe_discount(cadence: DamageCadence) -> float:
    """Return speed-perturbation weight multiplier (0.25x for burst/DoT/cooldown skills)."""
    return 1.0 if cadence == "sustained_hit" else 0.25


_MANA_FLASK_NOTABLE_RE_KW = ("mana flask", "flask effect", "charges gained")


def _active_ws1_nodes(state: Any) -> set[str]:
    """Return node IDs active on Weapon Set 1 (never leaks WS2/WS3 or orphaned disconnected nodes)."""
    from sebbuild_poe2.core import jewel_engine as je

    active = {str(n) for n in (*state.shared_nodes, *state.ws1_nodes)}
    disc = {str(n) for n in (getattr(state, "disconnected_nodes", ()) or ())}
    jewels = tuple((getattr(state, "jewels", None) or {}).values())
    if not disc or not jewels:
        return active
    try:
        geom = je.get_default_geometry()
    except (OSError, ValueError, KeyError):
        return active
    asc_id = str(getattr(state, "ascendancy_id", "") or "")
    unlocked: set[str] = set()
    voices_unlocked: set[str] = set()
    split_roots: set[str] = set()
    for jw in jewels:
        if not isinstance(jw, je.VoicesJewel):
            continue
        if (
            isinstance(jw.sinister_sockets, bool)
            or not isinstance(jw.sinister_sockets, int)
            or jw.sinister_sockets not in je.VOICES_SOCKET_VARIANTS
            or jw.socket_nid not in geom.regular_jewel_sockets
            or jw.socket_nid in geom.sinister_jewel_sockets
            or jw.socket_nid not in active
        ):
            continue
        sin_socks = set(jw.effective_sinister_sockets()) & geom.sinister_jewel_sockets
        voices_unlocked.update(sin_socks)
        unlocked.update(sin_socks)
    effective_host_sockets = active | voices_unlocked
    for jw in jewels:
        if isinstance(jw, je.FromNothingJewel):
            if jw.socket_nid in geom.regular_jewel_sockets and jw.socket_nid in effective_host_sockets:
                try:
                    unlocked.update(geom.from_nothing_allocatable(jw.keystone_name, ascendancy_id=asc_id))
                except KeyError:
                    pass
        elif isinstance(jw, je.ControlledMetamorphosisJewel):
            if jw.socket_nid in geom.regular_jewel_sockets and jw.socket_nid in effective_host_sockets:
                try:
                    unlocked.update(
                        geom.controlled_metamorphosis_allocatable(jw.socket_nid, jw.ring_name, ascendancy_id=asc_id)
                    )
                except ValueError:
                    pass
        elif (
            isinstance(jw, je.SplitPersonalityJewel)
            and jw.socket_nid in geom.regular_jewel_sockets
            and jw.socket_nid in effective_host_sockets
        ):
            sp_root = je.SPLIT_PERSONALITY_CLASS_ROOTS.get(jw.starting_class)
            if sp_root is not None:
                split_roots.add(sp_root)
    if split_roots:
        frontier_sp = set(split_roots)
        visited_sp = set(split_roots)
        while frontier_sp:
            nxt_sp: set[str] = set()
            for u in frontier_sp:
                for nb in geom.adj.get(u, ()):
                    if nb in disc and nb not in visited_sp and nb not in active:
                        nd = geom.nodes.get(nb)
                        if nd is None or je._is_radius_globally_excluded(nd):
                            continue
                        if nd.get("unlockConstraint") and not je._satisfies_unlock_constraint(
                            nd, ascendancy_id=asc_id, unlocked_nodes=()
                        ):
                            continue
                        visited_sp.add(nb)
                        unlocked.add(nb)
                        nxt_sp.add(nb)
            frontier_sp = nxt_sp
        for sr in split_roots:
            if sr in disc:
                unlocked.add(sr)
    active.update(disc & unlocked)
    return active


def _state_has_flesh_crucible_keystone(state: Any, keystone_name: str) -> bool:
    from sebbuild_poe2.core import jewel_engine as je

    return any(
        isinstance(j, je.FleshCrucibleJewel) and j.keystone_name == keystone_name
        for j in (getattr(state, "jewels", None) or {}).values()
    )


def _state_has_flesh_crucible_ci(state: Any) -> bool:
    return _state_has_flesh_crucible_keystone(state, "Chaos Inoculation")


def diff_build_invariants(before: Any | None, after: Any) -> list[InvariantDiffFinding]:
    """Detect high-impact PoE2 1.0 mechanic regressions & trap combinations on a build (or before/after diff)."""
    findings: list[InvariantDiffFinding] = []
    items_after = after.items or {}
    item_names = {str(getattr(it, "name", "") or "") for it in items_after.values() if it is not None}
    asc_after = {str(n) for n in (after.asc_nodes or ())} | {
        str(v) for v in (getattr(after, "asc_choices", None) or {}).values() if v is not None
    }
    ws1_nodes_after = _active_ws1_nodes(after)
    all_nodes_after = ws1_nodes_after | {str(n) for n in (*after.ws2_nodes, *after.ws3_nodes)}

    # 1. Karui Artefacts (node 49874) + Cradle of Blood => zero Guard conflict!
    if "49874" in asc_after and "Cradle of Blood" in item_names:
        findings.append(
            InvariantDiffFinding(
                "KARUI_CRADLE_ZERO_GUARD",
                "HIGH",
                "Karui Artefacts (node 49874) paired with Cradle of Blood grants zero Guard.",
            )
        )

    # 2. Cradle of Blood + Mana-Flask-dependent notables warning
    if "Cradle of Blood" in item_names:
        from sebbuild_poe2.core import tree_graph as tg

        raw_nodes = tg.load_raw_tree().get("nodes", {})
        for nid in sorted(all_nodes_after):
            nd = raw_nodes.get(nid) or {}
            stats_txt = " ".join(str(s) for s in (nd.get("stats") or ())).lower()
            if "mana flask" in stats_txt:
                findings.append(
                    InvariantDiffFinding(
                        "CRADLE_MANA_FLASK_NOTABLE",
                        "WARNING",
                        f"Notable {nd.get('name', nid)} ({nid}) references Mana Flasks while Cradle of Blood is equipped.",
                    )
                )

    # 3. Iron Reflexes (node 28492 or Flesh Crucible) zeros Deflect/Evade (ignore orphaned disconnected nodes)
    if "28492" in ws1_nodes_after or _state_has_flesh_crucible_keystone(after, "Iron Reflexes"):
        findings.append(
            InvariantDiffFinding(
                "IRON_REFLEXES_NO_EVADE_DEFLECT",
                "WARNING",
                "Iron Reflexes (node 28492) converts all Evasion Rating to Armour, eliminating Evade and Deflect.",
            )
        )

    # 4. Non-CI endgame ES build with <50% Chaos Res (WS1-scoped, ignoring WS2/WS3/orphaned disconnected nodes)
    has_ci = "56349" in ws1_nodes_after or _state_has_flesh_crucible_ci(after)
    tier = str(getattr(after.stage, "tier", "") or "")
    if not has_ci and tier in ("late", "chase"):
        from sebbuild_poe2.unified import sim

        try:
            wst = sim.resolve_character_stats(after, weapon_set=1)
            dsum = sim._compute_defense_for_ws(after, wst)
            _chaos_req_bi = float(getattr(after.stage, "min_chaos_res_pct", 0.0) or (60.0 if tier == "chase" else 50.0))
            if float(wst.max_es) >= 1500.0 and float(dsum.net_chaos_res_pct) < _chaos_req_bi:
                findings.append(
                    InvariantDiffFinding(
                        "LOW_CHAOS_RES_HIGH_ES",
                        "WARNING",
                        f"Non-CI endgame build with {wst.max_es:.0f} ES has only {dsum.net_chaos_res_pct:.0f}% Chaos Res (<{_chaos_req_bi:.0f}%).",
                    )
                )
        except (ValueError, KeyError, AttributeError, TypeError):
            pass

    # 5. Rageforged II without an active Rage source (independent of `before`)
    all_sups_after = {sn for sk in (after.skills or ()) if sk.enabled for sn in (sk.supports or ())}
    if "Rageforged II" in all_sups_after or "Rageforged I" in all_sups_after:
        # Check whether Rage support / Rage-on-hit is present (Berserk amplifies Rage; it does not generate Rage).
        has_rage_src = any(
            (sk.enabled and any(s in ("Rage", "Rage I", "Rage II", "Rage III") for s in sk.supports))
            for sk in (after.skills or ())
        )
        if not has_rage_src:
            try:
                from sebbuild_poe2.unified import sim as _sim_r

                _wst_r = _sim_r.resolve_character_stats(after, weapon_set=1)
                has_rage_src = bool(
                    float(getattr(_wst_r, "rage_on_melee_hit", 0.0) or 0.0) > 0.0
                    or float(getattr(_wst_r, "eternal_rage_per_s", 0.0) or 0.0) > 0.0
                    or float((getattr(_wst_r, "gear_stats", None) or {}).get("rage_on_hit", 0.0) or 0.0) > 0.0
                    or float((getattr(_wst_r, "tree_stats", None) or {}).get("rage_on_hit", 0.0) or 0.0) > 0.0
                )
            except (ValueError, KeyError, AttributeError, TypeError):
                pass
        if not has_rage_src:
            findings.append(
                InvariantDiffFinding(
                    "RAGEFORGED_NO_RAGE_SOURCE",
                    "HIGH",
                    "Rageforged support is socketed with no active Rage generation source (e.g. Rage III / Rage on Hit).",
                )
            )

    # 6. Before/after diffs: Raven-Touched Helmet 2nd anoint drop
    if before is not None:
        # Preserve Raven-Touched Helmet 2nd anoint across transitions
        helm_b = (before.items or {}).get("Helm1")
        helm_a = items_after.get("Helm1")
        if helm_b and getattr(helm_b, "anoint_node", None) and helm_a and not getattr(helm_a, "anoint_node", None):
            findings.append(
                InvariantDiffFinding(
                    "HELM_SECOND_ANOINT_DROPPED",
                    "WARNING",
                    "Helmet secondary anoint (Raven-Touched) was present before and is missing after.",
                )
            )
    return findings
