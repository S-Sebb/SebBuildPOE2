"""Unified Priority-1 PoE2 1.0+ character resolver, hit evaluator, and chronological combat simulator.

ONE single engine shared by ALL builds (Monk Dagger, Master at Arms Two-Handed Sword, and any future
class/weapon) across ALL 10 stages (Acts 1–6 campaign and Early/Mid/Late/Chase endgame):
- Zero campaign-vs-endgame formula divergence.
- Zero class-specific simulator copies.
- Strict Weapon Set I / II / III passive & mastery isolation.
- Exact post-conversion elemental feeds into ``core.sustain_combat.AilmentTracker``.
- Exact zero-Life-Flask, zero-enemy-hit ``self_life`` tracker for ``self_drain_ok``.
- Direct reuse of ``core.mechanics``, ``core.sustain_combat``, ``core.gem_meta``, ``core.item_model``,
  ``core.roll_policy``, ``core.tree_parser``, ``core.passive_stat_bridge``, ``core.jewel_engine``,
  ``core.campaign_choices``, and ``core.scoring``.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sebbuild_poe2.core import campaign_choices as cc_mod
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import tree_parser as tp
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified.specs import BuildSpec, StageSpec

SkillRole = Literal["boss", "clear", "travel", "utility", "banner", "warcry", "mark", "herald", "spirit"]
CombatContext = Literal["boss", "clear", "expedition"]

# Priority-1 PoE2 1.0 notable / ascendancy node IDs (`data/reference/tree-1.0.0.json`)
NODE_RAW_POWER = "51184"
NODE_FRANTIC_FIGHTER = "59208"
NODE_MASTERY_CONVICTION = "13437"
NODE_MASTERY_MALICE = "8478"
NODE_LEAD_ME_THROUGH_GRACE = "8143"
NODE_PROTECT_ME_FROM_HARM = "65173"
NODE_MANIFOLD_MASTER = "50042"
NODE_THREADS_OF_CHAOS = "3781"
NODE_CHAYULAS_GIFT = "59759"
NODE_LUCID_DREAMING = "52395"
NODE_ARCHON_OF_CHAYULA = "34567"

__all__ = [
    "BuildState",
    "EquippedSkill",
    "HitBreakdown",
    "ResolvedWeaponSetStats",
    "SimResult",
    "TimelineReport",
    "evaluate_build_state",
    "evaluate_skill_hit",
    "resolve_character_stats",
    "simulate_timeline",
]


# ===========================================================================
# 1. Unified State & Result Data Structures
# ===========================================================================


@dataclass(frozen=True)
class EquippedSkill:
    """One skill gem + linked supports in the character's skill bar."""

    name: str
    supports: tuple[str, ...] = ()
    gem_lv: int = 20
    quality: int = 20
    weapon_sets: frozenset[int] = frozenset({1, 2})
    role: SkillRole = "boss"
    enabled: bool = True
    is_ascendancy_granted: bool = False
    primed: bool = False
    channel_s: float = 0.0
    distance_m: float = 1.0


@dataclass
class BuildState:
    """Complete build state for ANY stage of ANY build evaluated by the unified engine."""

    spec: BuildSpec
    stage: StageSpec
    ascendancy_id: str = ""
    asc_nodes: tuple[str, ...] = ()
    shared_nodes: tuple[str, ...] = ()
    ws1_nodes: tuple[str, ...] = ()
    ws2_nodes: tuple[str, ...] = ()
    ws3_nodes: tuple[str, ...] = ()
    travel_map: Mapping[str, str] = field(default_factory=dict)
    disconnected_nodes: tuple[str, ...] = ()
    anoint_node: str | None = None
    jewels: Mapping[str, je.Jewel] = field(default_factory=dict)
    items: Mapping[str, im.LiteralItem] = field(default_factory=dict)
    skills: tuple[EquippedSkill, ...] = ()
    campaign_choices: mech.CampaignChoices = field(default_factory=mech.CampaignChoices)
    asc_choices: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class ResolvedWeaponSetStats:
    """Exact resolved character stats for one Weapon Set (1, 2, or 3) with strict WS isolation."""

    weapon_set: int
    strength: int
    dexterity: int
    intelligence: int
    max_life: float
    max_mana: float
    max_es: float
    armour: float
    evasion_base: float
    evasion_effective: float
    wind_dancer_ev_mult: float
    ghost_dance_es_regen_s: float
    accuracy: float
    mana_regen_s: float
    life_regen_s: float
    life_on_kill_pct: float
    life_leech_pct: float
    mana_leech_pct: float
    move_speed_pct: float
    fire_res_raw: float
    cold_res_raw: float
    light_res_raw: float
    chaos_res_raw: float
    max_fire_res: float
    max_cold_res: float
    max_light_res: float
    max_chaos_res: float
    loadout: im.LoadoutAggregation
    tree_stats: dict[str, float]
    # Explicit Priority-1 mechanic flags (strictly WS-scoped where applicable)
    phys_hits_lucky: bool = False
    final_strike_twice: bool = False
    empowered_attacks_impale: bool = False
    ambush_corrupted_blood_frac: float = 0.0
    ele_to_chaos_100: bool = False
    threads_of_chaos_element: str | None = None
    lead_me_through_grace: bool = False
    protect_me_from_harm: bool = False
    chayulas_gift: bool = False
    lucid_dreaming: bool = False
    has_manifold_master: bool = False
    has_celestial_concoction: bool = False
    belmunds_bane_impales: int = 0
    max_rage: int = 30
    rage_on_melee_hit: int = 1
    presence_radius_m: float = 4.0
    active_nodes: frozenset[str] = frozenset()


@dataclass(frozen=True)
class HitBreakdown:
    """Exact pre- and post-mitigation 5-element breakdown for a single skill hit."""

    skill_name: str
    pre_phys: float
    pre_cold: float
    pre_fire: float
    pre_light: float
    pre_chaos: float
    post_phys: float
    post_cold: float
    post_fire: float
    post_light: float
    post_chaos: float
    total_post_mit: float
    crit_chance: float
    crit_mult: float
    hit_chance: float
    attack_time_s: float
    mana_cost: float
    life_cost: float
    lucky_phys_applied: bool = False
    ele_to_chaos_converted: bool = False


@dataclass
class TimelineReport:
    """Chronological combat metrics for Boss, Clear, or Expedition."""

    context: CombatContext
    duration_s: float
    dps: float
    direct_dps: float
    dot_dps: float
    bleed_dps: float
    ignite_dps: float
    herald_dps: float
    impales_inflicted: int
    impales_extracted: int
    avg_jagged_shards: float
    freeze_uptime: float
    chill_uptime: float
    shock_uptime: float
    ignite_uptime: float
    freezing_mark_uptime: float
    mana_remnants_spawned: int
    archon_uptime: float
    archon_cast_time_spent_s: float
    glory_uptime: float
    cyc_meg_blocked_cycles: int
    mana_ok: bool
    life_ok: bool
    self_drain_ok: bool
    min_self_life_pct: float
    purple_flame_stacks: float
    charge_reg_frenzy_uptime: float
    mana_report: sc.SustainLedgerReport | None = None
    life_report: sc.SustainLedgerReport | None = None


@dataclass
class SimResult:
    """Complete unified evaluation result for a ``BuildState``."""

    legal: bool
    violations: list[str]
    ws1_stats: ResolvedWeaponSetStats
    ws2_stats: ResolvedWeaponSetStats
    ws3_stats: ResolvedWeaponSetStats | None
    boss: TimelineReport
    clear: TimelineReport
    expedition: TimelineReport
    defense_ws1: sc.DefenseSummary
    defense_ws2: sc.DefenseSummary
    wind_dancer_ev_mult: float
    ghost_dance_es_regen_s: float
    spirit_ledger: sc.SpiritLedger
    skill_slots_used: int
    skill_slots_max: int
    pob_ehp_est: float
    objective: float
    boss_hit_sample: HitBreakdown | None = None
    clear_hit_sample: HitBreakdown | None = None


# ===========================================================================
# 2. Single Character Stat Resolver (Strict WS1 / WS2 / WS3 Isolation)
# ===========================================================================


def _build_archetype_profile(spec: BuildSpec, skills: tuple[EquippedSkill, ...]) -> tp.BuildArchetypeProfile:
    wtypes: set[str] = {"melee"}
    for wc in spec.allowed_weapon_classes:
        low = wc.lower()
        if "dagger" in low:
            wtypes.add("dagger")
        elif "two hand sword" in low:
            wtypes.update({"sword", "two_hand", "two_hand_sword"})
        elif "one hand sword" in low:
            wtypes.update({"sword", "one_hand", "one_hand_sword"})
        elif "quartersta" in low:
            wtypes.add("quarterstaff")
        elif "bow" in low:
            wtypes.add("bow")
        elif "spear" in low:
            wtypes.add("spear")
        elif "mace" in low:
            wtypes.add("mace")
        elif "axe" in low:
            wtypes.add("axe")

    has_spell = any(eq.enabled and cat.load_skill_spec(eq.name).is_spell for eq in skills)
    has_proj = any(eq.enabled and cat.load_skill_spec(eq.name).is_projectile for eq in skills)
    has_warcry = any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in skills)
    has_mark = any(eq.enabled and cat.load_skill_spec(eq.name).is_mark for eq in skills)
    has_banner = any(eq.enabled and cat.load_skill_spec(eq.name).is_banner for eq in skills)
    has_herald = any(eq.enabled and cat.load_skill_spec(eq.name).is_herald for eq in skills)
    has_channel = any(eq.enabled and cat.load_skill_spec(eq.name).is_channel for eq in skills)

    return tp.BuildArchetypeProfile(
        name=spec.build_id,
        weapon_types=frozenset(wtypes),
        uses_attacks=True,
        uses_spells=has_spell,
        uses_projectiles=has_proj,
        uses_aoe=True,
        uses_strikes=True,
        uses_warcry=has_warcry,
        uses_marks=has_mark,
        uses_banners=has_banner,
        uses_heralds=has_herald,
        uses_channelling=has_channel,
        uses_rage=True,
        uses_bleed=True,
        uses_impale=True,
        uses_freeze_chill=True,
        uses_shock=True,
        uses_ignite=True,
        uses_glory=True,
        uses_darkness=True,
        uses_armour=True,
        uses_evasion=True,
        uses_es=True,
        uses_shades=True,
        uses_stealth=True,
        uses_ambush=True,
        uses_empowered=True,
        uses_frenzy_charges=True,
        uses_power_charges=True,
        uses_endurance_charges=True,
        uses_wither=True,
        uses_remnants=True,
        uses_archon=True,
        uses_deflection=True,
    )


def _items_for_weapon_set(items: Mapping[str, im.LiteralItem], weapon_set: int) -> list[im.LiteralItem]:
    """Return equipped items for ``weapon_set``, remapping WS3 weapons to WS1 slots for ``aggregate_loadout``."""
    if weapon_set in (1, 2):
        return [it for sl, it in items.items() if sl not in ("Weapon3", "Offhand3")]
    out: list[im.LiteralItem] = []
    for sl, it in items.items():
        if sl in ("Weapon1", "Offhand1", "Weapon2", "Offhand2"):
            continue
        if sl == "Weapon3":
            cloned = im.LiteralItem(
                slot="Weapon1",
                rarity=it.rarity,
                name=it.name,
                base_name=it.base_name,
                ilvl=it.ilvl,
                quality=it.quality,
                affixes=list(it.affixes),
                unique_lines=list(it.unique_lines),
                augments=list(it.augments),
                computed_local=dict(it.computed_local),
                computed_global=dict(it.computed_global),
                req_lv=it.req_lv,
                req_str=it.req_str,
                req_dex=it.req_dex,
                req_int=it.req_int,
            )
            out.append(cloned)
        elif sl == "Offhand3":
            cloned = im.LiteralItem(
                slot="Offhand1",
                rarity=it.rarity,
                name=it.name,
                base_name=it.base_name,
                ilvl=it.ilvl,
                quality=it.quality,
                affixes=list(it.affixes),
                unique_lines=list(it.unique_lines),
                augments=list(it.augments),
                computed_local=dict(it.computed_local),
                computed_global=dict(it.computed_global),
                req_lv=it.req_lv,
                req_str=it.req_str,
                req_dex=it.req_dex,
                req_int=it.req_int,
            )
            out.append(cloned)
        else:
            out.append(it)
    return out


def _aggregate_ws_tree_stats(
    state: BuildState,
    ws_nodes_all: list[str],
    profile: tp.BuildArchetypeProfile,
) -> dict[str, float]:
    """Aggregate passive tree + jewel stat deltas for a single weapon set using ``core.tree_parser``."""
    raw_tree = tg.load_raw_tree()
    raw_nodes = raw_tree["nodes"]
    parsed_cache: dict[str, tp.ParsedNodeStats] = {}
    for nid in ws_nodes_all:
        nd = raw_nodes.get(str(nid))
        if nd is not None:
            parsed_cache[str(nid)] = tp.parse_single_node(str(nid), nd, profile)
    if state.anoint_node and str(state.anoint_node) not in parsed_cache:
        nd = raw_nodes.get(str(state.anoint_node))
        if nd is not None:
            parsed_cache[str(state.anoint_node)] = tp.parse_single_node(str(state.anoint_node), nd, profile)

    # Project each parsed node into canonical stat namespace via `core.passive_stat_bridge`
    node_deltas: dict[str, dict[str, float]] = {}
    for nid, pns in parsed_cache.items():
        d: dict[str, float] = {}
        psb.project_parsed_node_buckets(pns, d)
        psb.apply_common_downsides(pns.downsides, d)
        node_deltas[nid] = d

    totals: dict[str, float] = {}
    seen: set[str] = set()
    for nid in ws_nodes_all:
        sid = str(nid)
        if sid in seen:
            continue
        seen.add(sid)
        pns = parsed_cache.get(sid)
        if pns is not None and pns.is_travel:
            attr_pick = str(state.travel_map.get(sid, "dex")).lower()
            if attr_pick in ("str", "dex", "int"):
                totals[attr_pick] = totals.get(attr_pick, 0.0) + 5.0
            continue
        for k, v in node_deltas.get(sid, {}).items():
            totals[k] = totals.get(k, 0.0) + float(v)

    if state.anoint_node and str(state.anoint_node) not in seen:
        for k, v in node_deltas.get(str(state.anoint_node), {}).items():
            totals[k] = totals.get(k, 0.0) + float(v)

    # Evaluate socketed jewels (`core.jewel_engine`)
    if state.jewels:
        geom = je.load_tree_geometry()
        alloc_set = set(seen)
        for jw in state.jewels.values():
            if isinstance(jw, je.StandardRareJewel):
                for m in jw.mods:
                    ck = je.canonical_rare_jewel_stat_key(m.stat_key)
                    totals[ck] = totals.get(ck, 0.0) + float(m.value)
            elif isinstance(jw, je.HeartOfTheWellJewel):
                for k, v in je.evaluate_heart_of_the_well(jw).items():
                    totals[k] = totals.get(k, 0.0) + float(v)
            elif isinstance(jw, je.AgainstTheDarknessJewel):
                ev = je.evaluate_against_the_darkness(jw, alloc_set, geom, ascendancy_id=state.ascendancy_id)
                for k, v in ev.stat_totals.items():
                    totals[k] = totals.get(k, 0.0) + float(v)
            elif isinstance(jw, je.TimeLostJewel):
                ev = je.evaluate_time_lost_effects(
                    jw,
                    alloc_set,
                    geom,
                    lambda nid_: node_deltas.get(str(nid_), {}),
                    ascendancy_id=state.ascendancy_id,
                )
                for k, v in ev.total_stat_deltas.items():
                    totals[k] = totals.get(k, 0.0) + float(v)
            elif isinstance(jw, je.MegalomaniacJewel):
                ev = je.evaluate_megalomaniac(
                    jw,
                    alloc_set,
                    geom,
                    amulet_anoint=state.anoint_node,
                    node_stat_fn=lambda nid_: node_deltas.get(str(nid_), {}),
                )
                for k, v in ev.stat_totals.items():
                    totals[k] = totals.get(k, 0.0) + float(v)

    return totals


def _collect_persistent_spirit_support_bonuses(skills: tuple[EquippedSkill, ...], weapon_set: int) -> dict[str, float]:
    """Sum ``core.mechanics.PERSISTENT_SPIRIT_SUPPORT_EFFECTS`` across enabled persistent skills on ``weapon_set``."""
    bonuses: dict[str, float] = {
        "mana_regen_inc_pct": 0.0,
        "life_regen_pct_s": 0.0,
        "life_on_kill_pct": 0.0,
        "life_flask_rec_inc_pct": 0.0,
        "accuracy_inc_pct": 0.0,
    }
    applied: set[str] = set()
    for eq in skills:
        if not eq.enabled or weapon_set not in eq.weapon_sets:
            continue
        sp = cat.load_skill_spec(eq.name)
        if not sp.is_persistent:
            continue
        for sname in eq.supports:
            eff = mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS.get(sname)
            if eff and sname not in applied:
                applied.add(sname)
                for k, v in eff.items():
                    if k in bonuses:
                        bonuses[k] += float(v)
    return bonuses


def resolve_character_stats(state: BuildState, weapon_set: Literal[1, 2, 3] = 1) -> ResolvedWeaponSetStats:
    """Resolve exact character stats for ``weapon_set`` with strict WS1/WS2/WS3 isolation."""
    cat.all_base_items()
    raw_tree = tg.load_raw_tree()
    class_bases = psb.build_class_base_attrs(raw_tree)
    base_str, base_dex, base_int = class_bases[state.spec.class_name]

    ws_specific = {1: state.ws1_nodes, 2: state.ws2_nodes, 3: state.ws3_nodes}[weapon_set]
    ws_mastery = state.asc_choices.get(f"ws{weapon_set}_mastery")
    extra_mastery = (str(ws_mastery),) if ws_mastery else ()

    # Strictly scope active nodes to THIS weapon set (no cross-WS leakage!)
    active_node_list = [
        *[str(n) for n in state.shared_nodes],
        *[str(n) for n in ws_specific],
        *[str(n) for n in state.disconnected_nodes],
        *[str(n) for n in state.asc_nodes],
        *extra_mastery,
    ]
    active_nodes = frozenset(active_node_list)

    profile = _build_archetype_profile(state.spec, state.skills)
    tstats = _aggregate_ws_tree_stats(state, active_node_list, profile)

    lead_me_through_grace = NODE_LEAD_ME_THROUGH_GRACE in active_nodes
    protect_me_from_harm = NODE_PROTECT_ME_FROM_HARM in active_nodes
    has_manifold_master = NODE_MANIFOLD_MASTER in active_nodes
    chayulas_gift = NODE_CHAYULAS_GIFT in active_nodes
    lucid_dreaming = NODE_LUCID_DREAMING in active_nodes
    has_celestial_concoction = sc.CELESTIAL_CONCOCTION_NODE_ID in active_nodes

    agg_ws: Literal[1, 2] = 2 if weapon_set == 2 else 1
    ws_items = _items_for_weapon_set(state.items, weapon_set)
    weapon_attr_red = 20.0 if has_manifold_master else 0.0
    loadout = im.aggregate_loadout(
        ws_items,
        weapon_set=agg_ws,
        lead_me_through_grace=lead_me_through_grace,
        weapon_attr_red_pct=weapon_attr_red,
    )
    gstats = loadout.global_stats

    # Campaign rewards (Act-gated for Acts 1..6; full campaign for Endgame)
    act_n = state.stage.act_num
    cc = cc_mod.normalize_campaign_choices(state.campaign_choices)
    _, camp_rw = sc.campaign_ledger(state.stage.char_lv, choices=cc)
    t_str, t_dex, t_int = cc_mod.campaign_tattoo_attribute_bonuses(cc, stage_num=act_n)
    camp_flat_life = camp_rw.flat_life if (act_n is None or act_n >= 1) else 0
    camp_inc_life = camp_rw.inc_life_pct if (act_n is None or act_n >= 3) else 0
    camp_inc_mana = camp_rw.inc_mana_pct if (act_n is None or act_n >= 3) else 0
    camp_mreg_inc = camp_rw.inc_mana_regen_pct if (act_n is None or act_n >= 3) else 0
    camp_def_inc = camp_rw.inc_global_defences_pct if (act_n is None or act_n >= 4) else 0

    pct_attr = (tstats.get("pct_attr", 0.0) + gstats.get("pct_attr", 0.0)) / 100.0
    tot_str = math.floor(
        (base_str + t_str + tstats.get("str", 0.0) + gstats.get("str", 0.0) + gstats.get("all_attr", 0.0))
        * (1.0 + pct_attr + tstats.get("pct_str", 0.0) / 100.0)
    )
    tot_dex = math.floor(
        (base_dex + t_dex + tstats.get("dex", 0.0) + gstats.get("dex", 0.0) + gstats.get("all_attr", 0.0))
        * (1.0 + pct_attr + tstats.get("pct_dex", 0.0) / 100.0)
    )
    tot_int = math.floor(
        (base_int + t_int + tstats.get("int", 0.0) + gstats.get("int", 0.0) + gstats.get("all_attr", 0.0))
        * (1.0 + pct_attr + tstats.get("pct_int", 0.0) / 100.0)
    )

    bstats = mech.base_stats(state.stage.char_lv, tot_str, tot_dex, tot_int)
    ps_bonuses = _collect_persistent_spirit_support_bonuses(state.skills, weapon_set)

    # Life / Mana / ES / Armour / Evasion
    flat_life = (
        bstats.life
        + camp_flat_life
        + tstats.get("life_flat", 0.0)
        + gstats.get("life", 0.0)
        + gstats.get("life_flat", 0.0)
    )
    inc_life = (camp_inc_life + tstats.get("life_pct", 0.0) + gstats.get("life_pct", 0.0)) / 100.0
    max_life = max(1.0, flat_life * (1.0 + inc_life))

    flat_mana = bstats.mana + tstats.get("mana_flat", 0.0) + gstats.get("mana", 0.0) + gstats.get("mana_flat", 0.0)
    inc_mana = (camp_inc_mana + tstats.get("mana_pct", 0.0) + gstats.get("mana_pct", 0.0)) / 100.0
    max_mana = max(1.0, flat_mana * (1.0 + inc_mana))

    inc_def = camp_def_inc / 100.0
    armour_flat = loadout.gear_local_armour + tstats.get("armour_flat", 0.0) + gstats.get("armour_flat", 0.0)
    armour = armour_flat * (1.0 + inc_def + (tstats.get("armour_pct", 0.0) + gstats.get("armour_pct", 0.0)) / 100.0)

    ev_flat = bstats.evasion + loadout.gear_local_evasion + tstats.get("evasion_flat", 0.0) + gstats.get("evasion", 0.0)
    ev_inc = (
        tstats.get("evasion_pct", 0.0)
        + gstats.get("evasion_pct", 0.0)
        + tstats.get("evasion_pct_per_10_int", 0.0) * (tot_int // 10)
    ) / 100.0
    evasion_base = ev_flat * (1.0 + inc_def + ev_inc)
    if protect_me_from_harm:
        evasion_base *= sc.PROTECT_ME_FROM_HARM_EV_MULT

    es_flat = loadout.gear_local_es + tstats.get("es_flat", 0.0) + gstats.get("es_flat", 0.0)
    max_es = es_flat * (1.0 + inc_def + (tstats.get("es_pct", 0.0) + gstats.get("es_pct", 0.0)) / 100.0)

    # Wind Dancer & Ghost Dance via shared `core.mechanics` PR #126 helpers!
    ref_monster = (
        scoring.endgame_boss_profile()
        if not state.stage.is_campaign
        else mech.monster_stats(state.stage.char_lv, "standard_boss")
    )
    wd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Wind Dancer" and weapon_set in s.weapon_sets), None
    )
    if wd_eq is not None:
        wind_dancer_ev_mult = mech.wind_dancer_expected_evasion_mult(
            evasion_base,
            ref_monster.accuracy,
            gem_lv=wd_eq.gem_lv,
            incoming_attack_rate_s=1.0,
        )
    else:
        wind_dancer_ev_mult = 1.0
    evasion_effective = evasion_base * wind_dancer_ev_mult

    gd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Ghost Dance" and weapon_set in s.weapon_sets), None
    )
    if gd_eq is not None:
        ghost_dance_es_regen_s = mech.ghost_dance_es_regen_s(
            evasion_effective,
            ref_monster.accuracy,
            gem_lv=gd_eq.gem_lv,
            incoming_attack_rate_s=1.0,
        )
    else:
        ghost_dance_es_regen_s = 0.0

    # Accuracy (with Precision I/II persistent support)
    acc_flat = bstats.accuracy + tstats.get("acc_flat", 0.0) + gstats.get("acc_flat", 0.0) + gstats.get("accuracy", 0.0)
    acc_inc = (tstats.get("acc_pct", 0.0) + gstats.get("acc_pct", 0.0) + ps_bonuses["accuracy_inc_pct"]) / 100.0
    accuracy = max(1.0, acc_flat * (1.0 + acc_inc))

    # Mana & Life regen (with Clarity I/II, Vitality I/II, Cannibalism I/II)
    mreg_inc = (
        camp_mreg_inc
        + tstats.get("mana_regen_pct", 0.0)
        + gstats.get("mana_regen_pct", 0.0)
        + ps_bonuses["mana_regen_inc_pct"]
    ) / 100.0
    mana_regen_s = max_mana * (bstats.mana_regen_pct_per_s / 100.0) * (1.0 + mreg_inc)
    life_regen_s = (
        tstats.get("life_regen_flat", 0.0)
        + gstats.get("life_regen_flat", 0.0)
        + max_life * (ps_bonuses["life_regen_pct_s"] / 100.0)
    )

    life_leech_pct = (
        tstats.get("phys_life_leech", 0.0) + gstats.get("phys_life_leech", 0.0) + gstats.get("life_leech", 0.0)
    )
    mana_leech_pct = (
        tstats.get("phys_mana_leech", 0.0) + gstats.get("phys_mana_leech", 0.0) + gstats.get("mana_leech", 0.0)
    )

    # Resistances (raw before campaign penalties, applied cleanly by `compute_defense_summary`)
    all_ele = gstats.get("all_ele_res", 0.0) + tstats.get("all_ele_res", 0.0)
    fire_res_raw = tstats.get("fire_res", 0.0) + gstats.get("fire_res", 0.0) + all_ele
    cold_res_raw = tstats.get("cold_res", 0.0) + gstats.get("cold_res", 0.0) + all_ele
    light_res_raw = tstats.get("light_res", 0.0) + gstats.get("light_res", 0.0) + all_ele
    chaos_res_raw = tstats.get("chaos_res", 0.0) + gstats.get("chaos_res", 0.0)
    if chayulas_gift:
        chaos_res_raw *= 2.0

    max_fire_res = 75.0 + tstats.get("max_fire_res", 0.0) + gstats.get("max_fire_res", 0.0)
    max_cold_res = 75.0 + tstats.get("max_cold_res", 0.0) + gstats.get("max_cold_res", 0.0)
    max_light_res = 75.0 + tstats.get("max_light_res", 0.0) + gstats.get("max_light_res", 0.0)
    max_chaos_res = 75.0 + tstats.get("max_chaos_res", 0.0) + (10.0 if chayulas_gift else 0.0)

    # Original Sin detection (100% Ele Converted to Chaos) & Belmund's Bane detection
    ele_to_chaos_100 = False
    belmunds_bane_impales = 0
    for it in ws_items:
        if it.name == "Original Sin" or any(
            "100% of elemental damage converted to chaos" in ln.lower() for ln in it.all_explicit_lines()
        ):
            ele_to_chaos_100 = True
        if it.name == "Belmund's Bane" or any("impale 5 times" in ln.lower() for ln in it.all_explicit_lines()):
            belmunds_bane_impales = max(belmunds_bane_impales, 5)

    toc_el = None
    if NODE_THREADS_OF_CHAOS in active_nodes:
        cand = str(state.asc_choices.get("threads_of_chaos_element", "")).strip().lower()
        if cand in ("cold", "fire", "light"):
            toc_el = cand

    ms_pen = loadout.gear_ms_pen * (1.0 - min(1.0, tstats.get("ms_penalty_red", 0.0) / 100.0))
    move_speed_pct = tstats.get("move_speed", 0.0) + gstats.get("move_speed", 0.0) + ms_pen

    berserk_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Berserk" and weapon_set in s.weapon_sets), None
    )
    berserk_max_rage = round(5 * (berserk_eq.quality / 20.0)) if berserk_eq is not None else 0
    max_rage = 30 + int(tstats.get("max_rage", 0.0)) + berserk_max_rage
    rage_on_hit = 1 + int(tstats.get("rage_on_melee_hit", 0.0))

    presence_m = 4.0 * (1.0 + (0.50 if lucid_dreaming else 0.0))

    return ResolvedWeaponSetStats(
        weapon_set=weapon_set,
        strength=tot_str,
        dexterity=tot_dex,
        intelligence=tot_int,
        max_life=max_life,
        max_mana=max_mana,
        max_es=max_es,
        armour=armour,
        evasion_base=evasion_base,
        evasion_effective=evasion_effective,
        wind_dancer_ev_mult=wind_dancer_ev_mult,
        ghost_dance_es_regen_s=ghost_dance_es_regen_s,
        accuracy=accuracy,
        mana_regen_s=mana_regen_s,
        life_regen_s=life_regen_s,
        life_on_kill_pct=ps_bonuses["life_on_kill_pct"],
        life_leech_pct=life_leech_pct,
        mana_leech_pct=mana_leech_pct,
        move_speed_pct=move_speed_pct,
        fire_res_raw=fire_res_raw,
        cold_res_raw=cold_res_raw,
        light_res_raw=light_res_raw,
        chaos_res_raw=chaos_res_raw,
        max_fire_res=max_fire_res,
        max_cold_res=max_cold_res,
        max_light_res=max_light_res,
        max_chaos_res=max_chaos_res,
        loadout=loadout,
        tree_stats=tstats,
        phys_hits_lucky=(NODE_MASTERY_CONVICTION in active_nodes),
        final_strike_twice=(NODE_MASTERY_CONVICTION in active_nodes),
        empowered_attacks_impale=(NODE_MASTERY_MALICE in active_nodes),
        ambush_corrupted_blood_frac=0.30 if (NODE_MASTERY_MALICE in active_nodes) else 0.0,
        ele_to_chaos_100=ele_to_chaos_100,
        threads_of_chaos_element=toc_el,
        lead_me_through_grace=lead_me_through_grace,
        protect_me_from_harm=protect_me_from_harm,
        chayulas_gift=chayulas_gift,
        lucid_dreaming=lucid_dreaming,
        has_manifold_master=has_manifold_master,
        has_celestial_concoction=has_celestial_concoction,
        belmunds_bane_impales=belmunds_bane_impales,
        max_rage=max_rage,
        rage_on_melee_hit=rage_on_hit,
        presence_radius_m=presence_m,
        active_nodes=active_nodes,
    )


# ===========================================================================
# 3. Single Tag-Scoped Hit & DoT Evaluator
# ===========================================================================


def evaluate_skill_hit(
    stats: ResolvedWeaponSetStats,
    eq: EquippedSkill,
    monster: mech.MonsterProfile,
    *,
    context: CombatContext = "boss",
    rage: float = 0.0,
    rage_effect_mult: float = 1.0,
    frenzy_charges: int = 0,
    charge_reg_active: bool = False,
    wither_stacks: int = 0,
    archon_active: bool = False,
    empowered_extra_fire: float = 0.0,
    freezing_mark_active: bool = False,
    ice_bite_extra_cold: float = 0.0,
    jagged_shards: float = 0.0,
    jagged_flat_phys: tuple[float, float] = (3.0, 4.0),
    purple_flames: float = 0.0,
    purple_flame_extra_chaos_per_stack: float = 0.07,
    enemy_low_life: bool = False,
    enemy_bleeding: bool = False,
    enemy_armour_broken: bool = False,
    enemy_weakness: bool = False,
    enemy_shocked_mult: float = 1.0,
    moving: bool = False,
    surrounded: bool = False,
    channel_s: float = 0.0,
    attrition_more: float = 1.0,
    war_banner_active: bool = False,
    meginord_ready: bool = True,
    rageforged_has_rage: bool = True,
) -> HitBreakdown:
    """Evaluate exact pre- and post-mitigation 5-element hit damage for ANY skill respecting its tags."""
    sp = cat.load_skill_spec(eq.name)
    row = sp.row_at(eq.gem_lv)
    ad_scale = max(0.01, row.ad_pct / 100.0)
    sup_effects = [cat.get_support_effect(sn) for sn in eq.supports]
    ld = stats.loadout
    ts = stats.tree_stats
    gs = ld.global_stats

    # Base min/max weapon + global flat attack damage + Jagged Edge shards (Melee hits only)
    jagged_add_min = jagged_shards * jagged_flat_phys[0] if sp.is_melee else 0.0
    jagged_add_max = jagged_shards * jagged_flat_phys[1] if sp.is_melee else 0.0

    def _base_pair(w_lo: float, w_hi: float, g_pair: tuple[float, float], extra_lo: float = 0.0, extra_hi: float = 0.0):
        lo = (w_lo + g_pair[0] + extra_lo) * ad_scale
        hi = (w_hi + g_pair[1] + extra_hi) * ad_scale
        return lo, max(lo, hi)

    p_lo, p_hi = _base_pair(ld.weapon_phys_min, ld.weapon_phys_max, ld.glob_phys, jagged_add_min, jagged_add_max)
    c_lo, c_hi = _base_pair(ld.weapon_cold_min, ld.weapon_cold_max, ld.glob_cold)
    f_lo, f_hi = _base_pair(ld.weapon_fire_min, ld.weapon_fire_max, ld.glob_fire)
    l_lo, l_hi = _base_pair(ld.weapon_light_min, ld.weapon_light_max, ld.glob_light)
    ch_lo, ch_hi = _base_pair(ld.weapon_chaos_min, ld.weapon_chaos_max, ld.glob_chaos)

    # Extra damage gains (canonical `core.mechanics.DAMAGE_TYPES`: physical/fire/cold/lightning/chaos)
    gain_all: dict[str, float] = {
        "physical": ts.get("extra_phys", 0.0) / 100.0,
        "cold": (ts.get("extra_cold_all", 0.0) + ts.get("extra_cold", 0.0)) / 100.0 + ice_bite_extra_cold,
        "fire": (ts.get("extra_fire_all", 0.0) + ts.get("extra_fire", 0.0)) / 100.0 + empowered_extra_fire,
        "lightning": (ts.get("extra_light_all", 0.0) + ts.get("extra_light", 0.0)) / 100.0,
        "chaos": ts.get("extra_chaos", 0.0) / 100.0 + purple_flames * purple_flame_extra_chaos_per_stack,
    }
    if freezing_mark_active:
        gain_all["cold"] += 0.30  # Freezing_Mark.txt: ONLY when Marked enemy was actually Frozen!

    embitter = False
    global_more = attrition_more
    more_by_type: dict[str, float] = {"physical": 1.0, "cold": 1.0, "fire": 1.0, "lightning": 1.0, "chaos": 1.0}
    max_more_by_type: dict[str, float] = {"physical": 1.0, "cold": 1.0, "fire": 1.0, "lightning": 1.0, "chaos": 1.0}
    inc_as_sup = 0.0
    more_as_sup = 1.0
    cost_mult = 1.0
    more_cost = 1.0
    sup_crit_dmg_inc = 0.0
    sup_more_crit = 1.0
    converts_to_life = False
    atalui_rate = 0.0
    invert_ele_res = False

    eff_chan_s = channel_s if channel_s > 0.0 else eq.channel_s

    for se in sup_effects:
        cost_mult *= se.cost_mult
        more_cost *= se.more_cost
        inc_as_sup += se.inc_as
        more_as_sup *= se.more_as
        sup_crit_dmg_inc += se.inc_crit_dmg
        sup_more_crit *= se.more_crit_chance
        if se.embitter_all_extra_to_cold:
            embitter = True
        gain_all["physical"] += se.gain_extra_phys
        gain_all["cold"] += se.gain_extra_cold
        gain_all["fire"] += se.gain_extra_fire
        gain_all["lightning"] += se.gain_extra_light
        gain_all["chaos"] += se.gain_extra_chaos

        global_more *= se.more_damage
        more_by_type["physical"] *= se.more_phys
        if sp.is_melee:
            more_by_type["physical"] *= se.more_melee_phys
        if sp.is_attack:
            for e in ("cold", "fire", "lightning"):
                more_by_type[e] *= se.more_ele_attack
        if sp.is_area:
            # Concentrated Area applies ONLY to Area skills (never Whirling Blades!)
            global_more *= se.more_area
        if se.more_max_phys != 1.0:
            max_more_by_type["physical"] *= se.more_max_phys

        for e in ("cold", "fire", "lightning"):
            more_by_type[e] *= se.less_ele
        more_by_type["cold"] *= se.less_cold
        more_by_type["fire"] *= se.less_fire
        more_by_type["lightning"] *= se.less_light

        if se.close_combat_max_more > 0.0 and sp.is_attack:
            global_more *= mech.close_combat_more(eq.distance_m, se.close_combat_max_more)
        if se.burgeon_per_s > 0.0 and sp.is_channel and eff_chan_s > 0.0:
            global_more *= 1.0 + min(se.burgeon_cap, se.burgeon_per_s * eff_chan_s)
        if se.momentum_more > 1.0 and moving:
            global_more *= se.momentum_more
        if se.execute_low_life_more > 1.0 and enemy_low_life:
            global_more *= se.execute_low_life_more
        if se.rageforged_more > 1.0 and rageforged_has_rage:
            global_more *= se.rageforged_more
        if se.ancestral_call_cd_s > 0.0:
            # Strictly `1.0x` on solo boss! Only grants AoE/pack bonus in clear/expedition.
            global_more *= se.solo_boss_mult if context == "boss" else (1.0 + se.clear_aoe_bonus)
        if se.meginord_more > 1.0 and meginord_ready:
            global_more *= se.meginord_more
        if se.combo_finisher_more > 1.0:
            global_more *= se.combo_finisher_more
        if se.converts_mana_to_life_cost:
            converts_to_life = True
        if se.atalui_extra_phys_per_10_life > 0.0:
            atalui_rate += se.atalui_extra_phys_per_10_life
        if se.invert_ele_res_if_empowered and empowered_extra_fire > 0.0:
            invert_ele_res = True

    # Skill-specific staged / primed / Archon multipliers
    if sp.name == "Worldcutter":
        stages = int(sp.special_flags.get("max_stages", 3))
        per_stage = float(sp.special_flags.get("more_per_stage", 1.50)) + (
            float(sp.special_flags.get("quality_more_per_stage_at_20", 0.50)) * (eq.quality / 20.0)
        )
        global_more *= 1.0 + max(0, stages - 1) * per_stage
    elif sp.name == "Blade Plunge" and eq.primed:
        global_more *= float(sp.special_flags.get("primed_explosion_more", 2.50))

    # Rage more Attack damage: 1% more Attack Damage per effective Rage (PoE2 1.0)
    eff_rage = mech.effective_rage(rage, rage_effect_mult) if sp.is_attack else 0
    if eff_rage > 0:
        global_more *= 1.0 + 0.01 * eff_rage

    # Archon of Chayula: 20% more Physical & Chaos damage (strictly boss-only when active!)
    if archon_active and context == "boss":
        more_by_type["physical"] *= 1.20
        more_by_type["chaos"] *= 1.20

    # Mana / Life cost calculation (needed before Atalui's extra phys)
    cost_eff = 1.0 / (1.0 + (ts.get("mana_cost_eff", 0.0) + ts.get("cost_efficiency", 0.0)) / 100.0)
    raw_cost = row.mana * cost_mult * more_cost * cost_eff
    life_cost = raw_cost if converts_to_life else 0.0
    mana_cost = 0.0 if converts_to_life else raw_cost
    if atalui_rate > 0.0 and life_cost > 0.0:
        gain_all["physical"] += atalui_rate * (life_cost / 10.0)

    # Embitter redirects ALL extra-damage gains to Cold BEFORE Original Sin global conversion!
    if embitter:
        moved = gain_all["physical"] + gain_all["fire"] + gain_all["lightning"] + gain_all["chaos"]
        gain_all["cold"] += moved
        gain_all["physical"] = 0.0
        gain_all["fire"] = 0.0
        gain_all["lightning"] = 0.0
        gain_all["chaos"] = 0.0

    # Strict Tag-Scoped % Increased Damage pools
    global_inc = ts.get("inc_generic_dmg", 0.0)
    if sp.is_attack:
        global_inc += ts.get("inc_attack", 0.0) + gs.get("inc_attack", 0.0)
    if sp.is_melee:
        # Strictly Melee skills ONLY (NEVER Whirling Blades, Blade Vortex, or Chayula's Will!)
        global_inc += ts.get("inc_melee", 0.0) + gs.get("inc_melee", 0.0)
    if sp.is_area:
        # Strictly Area skills ONLY (NEVER Whirling Blades!)
        global_inc += ts.get("inc_area", 0.0) + gs.get("inc_area", 0.0)
    if sp.is_channel:
        global_inc += ts.get("inc_dmg_channelling", 0.0)
    if empowered_extra_fire > 0.0:
        global_inc += ts.get("inc_empowered", 0.0)
    if war_banner_active and sp.is_attack:
        global_inc += 25.0
    if context != "boss" and surrounded:
        # Frantic Fighter (59208): strictly ZERO on solo boss!
        global_inc += ts.get("inc_atk_while_surrounded", 0.0)
    if context == "boss":
        global_inc += ts.get("inc_hit_boss", 0.0) + ts.get("dmg_vs_rare_unique", 0.0)
    if any(b in ("Greatsword", "Flamberge", "Vampiric Longsword", "Twilight Longsword") for b in ld.weapon_bases):
        global_inc += ts.get("inc_sword", 0.0) + ts.get("inc_2h", 0.0)

    inc_by_type = {
        "physical": ts.get("inc_phys", 0.0) + gs.get("inc_phys", 0.0),
        "cold": ts.get("inc_cold", 0.0)
        + ts.get("inc_ele", 0.0)
        + (ts.get("inc_ele_attack", 0.0) if sp.is_attack else 0.0),
        "fire": ts.get("inc_fire", 0.0)
        + ts.get("inc_ele", 0.0)
        + (ts.get("inc_ele_attack", 0.0) if sp.is_attack else 0.0),
        "lightning": ts.get("inc_light", 0.0)
        + ts.get("inc_ele", 0.0)
        + (ts.get("inc_ele_attack", 0.0) if sp.is_attack else 0.0),
        "chaos": ts.get("inc_chaos", 0.0) + gs.get("inc_chaos", 0.0),
    }

    # Global conversion: Original Sin converts 100% Cold/Fire/Lightning (including gained-as-extra Ele) -> Chaos!
    global_conv: dict[str, dict[str, float]] | None = None
    if stats.ele_to_chaos_100:
        global_conv = {
            "cold": {"chaos": 1.0},
            "fire": {"chaos": 1.0},
            "lightning": {"chaos": 1.0},
        }
        ele_gain_sum = gain_all["cold"] + gain_all["fire"] + gain_all["lightning"]
        gain_all["chaos"] += ele_gain_sum
        gain_all["cold"] = 0.0
        gain_all["fire"] = 0.0
        gain_all["lightning"] = 0.0

    pipe = mech.resolve_damage_pipeline(
        base_min={"physical": p_lo, "cold": c_lo, "fire": f_lo, "lightning": l_lo, "chaos": ch_lo},
        base_max={"physical": p_hi, "cold": c_hi, "fire": f_hi, "lightning": l_hi, "chaos": ch_hi},
        global_conv=global_conv,
        gain_from_all=gain_all,
        inc_by_type=inc_by_type,
        more_by_type=more_by_type,
        global_inc=global_inc,
        global_more=global_more,
        max_more_by_type=max_more_by_type,
        round_endpoints=False,
    )

    # Lucky Physical Damage (`Weapon Mastery: Conviction 13437`) via `core.mechanics.lucky_range_expected`!
    lucky_phys = stats.phys_hits_lucky
    pre_phys = mech.lucky_range_expected(
        pipe.min_by_type["physical"],
        pipe.max_by_type["physical"],
        mode="lucky" if lucky_phys else "normal",
    )
    pre_cold = pipe.avg_by_type["cold"]
    pre_fire = pipe.avg_by_type["fire"]
    pre_light = pipe.avg_by_type["lightning"]
    pre_chaos = pipe.avg_by_type["chaos"]

    # Accuracy & Crit expectation
    hit_chance = mech.player_hit_chance(stats.accuracy, monster.evasion) if sp.is_attack else 1.0
    base_crit = (sp.base_crit_pct if sp.base_crit_pct is not None else max(5.0, ld.weapon_crit)) / 100.0
    crit_inc = (ts.get("crit_chance_inc", 0.0) + gs.get("crit_chance_inc", 0.0)) / 100.0
    raw_crit = min(1.0, base_crit * (1.0 + crit_inc) * sup_more_crit)
    cdb_bonus = (
        mech.BASE_CRIT_DAMAGE_BONUS_PCT
        + ts.get("cm_boss", 0.0) * (1.0 if context == "boss" else 0.0)
        + gs.get("crit_dmg_bonus", 0.0)
        + sup_crit_dmg_inc
    ) / 100.0
    crit_exp = mech.effective_crit_expectation(
        raw_crit,
        hit_chance,
        cdb_bonus,
        inevitable=bool(ld.inevitable_attack_crits and sp.is_attack),
        accuracy_check=sp.is_attack,
    )

    # Post-mitigation resistances, Armour DR, Wither, Shock, Open Wound, Skewer Weakness
    phys_dr = mech.enemy_armour_reduction(monster.armour, pre_phys, fully_broken=enemy_armour_broken)
    phys_taken_mult = 1.0 + (mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC if enemy_armour_broken else 0.0)
    if enemy_bleeding and any(se.open_wound_phys_taken_inc > 0.0 for se in sup_effects):
        phys_taken_mult += 0.15

    pen_ele = (ts.get("pen_ele", 0.0) + gs.get("pen_ele", 0.0)) / 100.0

    def _ele_mult(base_res: float, pen_specific: float) -> float:
        r = -base_res if invert_ele_res else mech.effective_penetration_res(base_res, pen_ele + pen_specific)
        return max(0.0, 1.0 - r)

    cold_m = _ele_mult(monster.cold_res, ts.get("pen_cold", 0.0) / 100.0)
    fire_m = _ele_mult(monster.fire_res, ts.get("pen_fire", 0.0) / 100.0)
    light_m = _ele_mult(monster.lightning_res, ts.get("pen_light", 0.0) / 100.0)
    chaos_res = 0.0 if stats.ele_to_chaos_100 else monster.chaos_res
    wither_mult = 1.0 + 0.05 * min(10, wither_stacks)
    chaos_m = max(0.0, 1.0 - chaos_res) * wither_mult

    common_taken = enemy_shocked_mult * (1.20 if enemy_weakness else 1.0)
    post_phys = pre_phys * (1.0 - phys_dr) * phys_taken_mult * common_taken * crit_exp.damage_multiplier * hit_chance
    post_cold = pre_cold * cold_m * common_taken * crit_exp.damage_multiplier * hit_chance
    post_fire = pre_fire * fire_m * common_taken * crit_exp.damage_multiplier * hit_chance
    post_light = pre_light * light_m * common_taken * crit_exp.damage_multiplier * hit_chance
    post_chaos = pre_chaos * chaos_m * common_taken * crit_exp.damage_multiplier * hit_chance

    # Attack / Cast time (Charge Regulation grants additive Skill Speed ONLY when Frenzy >= 1!)
    inc_speed = (
        (ts.get("attack_speed", 0.0) + gs.get("attack_speed", 0.0)) / 100.0
        + (ts.get("skill_speed", 0.0) + gs.get("inc_skill_speed", 0.0)) / 100.0
        + inc_as_sup
        + (0.15 if war_banner_active and sp.is_attack else 0.0)
        + (0.19 if charge_reg_active and frenzy_charges >= 1 else 0.0)
    )
    if sp.is_channel:
        inc_speed += ts.get("channelling_skill_speed", 0.0) / 100.0
    total_speed_mult = max(0.25, (1.0 + inc_speed) * more_as_sup)

    if sp.cast_time_s > 0.0 and not sp.is_attack:
        atk_time = sp.cast_time_s / total_speed_mult
    else:
        w_aps = max(0.5, ld.weapon_aps)
        dw_as = 1.30 if (sp.name == "Blade Vortex" and ld.is_dual_wield) else 1.0
        atk_time = mech.attack_time_s(w_aps, sp.base_as_mult, 0.0, total_speed_mult * dw_as)
        # Blade Plunge primed explosion requires 1 additional attack time -> 2.0x attack time!
        if sp.name == "Blade Plunge" and eq.primed:
            atk_time *= float(sp.special_flags.get("primed_attack_time_mult", 2.0))
        elif sp.name == "Worldcutter":
            atk_time += (
                int(sp.special_flags.get("max_stages", 3))
                * float(sp.special_flags.get("channel_per_stage_s", 0.45))
                / max(0.5, total_speed_mult)
            )

    return HitBreakdown(
        skill_name=eq.name,
        pre_phys=pre_phys,
        pre_cold=pre_cold,
        pre_fire=pre_fire,
        pre_light=pre_light,
        pre_chaos=pre_chaos,
        post_phys=post_phys,
        post_cold=post_cold,
        post_fire=post_fire,
        post_light=post_light,
        post_chaos=post_chaos,
        total_post_mit=post_phys + post_cold + post_fire + post_light + post_chaos,
        crit_chance=crit_exp.effective_crit_chance,
        crit_mult=crit_exp.damage_multiplier,
        hit_chance=hit_chance,
        attack_time_s=atk_time,
        mana_cost=mana_cost,
        life_cost=life_cost,
        lucky_phys_applied=lucky_phys,
        ele_to_chaos_converted=stats.ele_to_chaos_100,
    )


# ===========================================================================
# 4. Single Chronological Combat Timeline (Boss / Clear / Expedition)
# ===========================================================================


def _monster_for_context(stage: StageSpec, context: CombatContext) -> mech.MonsterProfile:
    if stage.is_campaign:
        prof: mech.MonsterProfileName = "standard_boss" if context == "boss" else "clear"
        m = mech.monster_stats(stage.char_lv, prof)
        if context == "expedition":
            return mech.MonsterProfile(
                profile=m.profile,
                level=m.level,
                accuracy=m.accuracy,
                evasion=m.evasion,
                armour=round(m.armour * scoring.EXPEDITION_CLEAR_ARMOUR_MULT),
                base_life=round(m.base_life * scoring.EXPEDITION_CLEAR_HP_MULT),
                fire_res=scoring.EXPEDITION_CLEAR_ELE_RES,
                cold_res=scoring.EXPEDITION_CLEAR_ELE_RES,
                lightning_res=scoring.EXPEDITION_CLEAR_ELE_RES,
                chaos_res=scoring.EXPEDITION_CLEAR_CHAOS_RES,
                ailment_threshold=m.ailment_threshold,
                poise_threshold=m.poise_threshold,
                poise_threshold_mult=m.poise_threshold_mult,
                leech_resistance=m.leech_resistance,
            )
        return m

    if context == "boss":
        return scoring.endgame_boss_profile()
    base_m = mech.monster_stats(82, "clear")
    if context == "clear":
        return mech.MonsterProfile(
            profile="clear",
            level=82,
            accuracy=base_m.accuracy,
            evasion=base_m.evasion,
            armour=base_m.armour,
            base_life=base_m.base_life,
            fire_res=scoring.ENDGAME_CLEAR_ELE_RES,
            cold_res=scoring.ENDGAME_CLEAR_ELE_RES,
            lightning_res=scoring.ENDGAME_CLEAR_ELE_RES,
            chaos_res=scoring.ENDGAME_CLEAR_CHAOS_RES,
            ailment_threshold=base_m.ailment_threshold,
            poise_threshold=base_m.poise_threshold,
            poise_threshold_mult=1.0,
            leech_resistance=base_m.leech_resistance,
        )
    return mech.MonsterProfile(
        profile="clear",
        level=82,
        accuracy=base_m.accuracy,
        evasion=base_m.evasion,
        armour=round(base_m.armour * scoring.EXPEDITION_CLEAR_ARMOUR_MULT),
        base_life=round(base_m.base_life * scoring.EXPEDITION_CLEAR_HP_MULT),
        fire_res=scoring.EXPEDITION_CLEAR_ELE_RES,
        cold_res=scoring.EXPEDITION_CLEAR_ELE_RES,
        lightning_res=scoring.EXPEDITION_CLEAR_ELE_RES,
        chaos_res=scoring.EXPEDITION_CLEAR_CHAOS_RES,
        ailment_threshold=base_m.ailment_threshold,
        poise_threshold=base_m.poise_threshold,
        poise_threshold_mult=2.0,
        leech_resistance=base_m.leech_resistance,
    )


def _select_primary_skill(state: BuildState, context: CombatContext, weapon_set: int) -> EquippedSkill | None:
    target_role = "boss" if context == "boss" else "clear"
    for eq in state.skills:
        if eq.enabled and eq.role == target_role and weapon_set in eq.weapon_sets:
            return eq
    for eq in state.skills:
        if eq.enabled and weapon_set in eq.weapon_sets and cat.load_skill_spec(eq.name).is_attack:
            return eq
    return None


def simulate_timeline(
    state: BuildState,
    stats: ResolvedWeaponSetStats,
    context: CombatContext,
) -> tuple[TimelineReport, HitBreakdown | None]:
    """Run the single unified chronological combat simulator for Boss, Clear, or Expedition."""
    ws = stats.weapon_set
    monster = _monster_for_context(state.stage, context)
    dur_s = (25.0 if state.stage.is_campaign else 48.0) if context == "boss" else (16.0 if context == "clear" else 24.0)

    primary = _select_primary_skill(state, context, ws)
    if primary is None:
        empty = TimelineReport(
            context=context,
            duration_s=dur_s,
            dps=0.0,
            direct_dps=0.0,
            dot_dps=0.0,
            bleed_dps=0.0,
            ignite_dps=0.0,
            herald_dps=0.0,
            impales_inflicted=0,
            impales_extracted=0,
            avg_jagged_shards=0.0,
            freeze_uptime=0.0,
            chill_uptime=0.0,
            shock_uptime=0.0,
            ignite_uptime=0.0,
            freezing_mark_uptime=0.0,
            mana_remnants_spawned=0,
            archon_uptime=0.0,
            archon_cast_time_spent_s=0.0,
            glory_uptime=0.0,
            cyc_meg_blocked_cycles=0,
            mana_ok=False,
            life_ok=False,
            self_drain_ok=False,
            min_self_life_pct=0.0,
            purple_flame_stacks=0.0,
            charge_reg_frenzy_uptime=0.0,
        )
        return empty, None

    p_spec = cat.load_skill_spec(primary.name)
    p_sups = [cat.get_support_effect(sn) for sn in primary.supports]

    def _find_skill(name: str) -> EquippedSkill | None:
        return next((s for s in state.skills if s.enabled and s.name == name and ws in s.weapon_sets), None)

    warcry_eq = _find_skill("Infernal Cry")
    skewer_eq = _find_skill("Skewer")
    freezing_mark_eq = _find_skill("Freezing Mark")
    snipers_mark_eq = _find_skill("Sniper's Mark")
    jagged_edge_eq = _find_skill("Jagged Edge")
    attrition_eq = _find_skill("Attrition")
    berserk_eq = _find_skill("Berserk")
    charge_reg_eq = _find_skill("Charge Regulation")
    wither_pres_eq = _find_skill("Withering Presence")
    mana_remnants_eq = _find_skill("Mana Remnants")
    into_breach_eq = _find_skill("Into the Breach")
    war_banner_eq = _find_skill("War Banner")
    sandblast_eq = _find_skill("Sandblast")
    archon_eq = _find_skill("Archon of Chayula") if context == "boss" else None  # NEVER leaks into clear!
    herald_blood_eq = _find_skill("Herald of Blood")
    herald_chayula_eq = _find_skill("Herald of Chayula")
    herald_ice_eq = _find_skill("Herald of Ice")
    herald_thunder_eq = _find_skill("Herald of Thunder")
    has_blood_rage = _find_skill("Blood Rage") is not None

    # Identify secondary Impale feeder if present on this weapon set (e.g. Whirling Blades alongside another skill)
    impale_feeder_eq = (
        primary
        if (
            p_spec.special_flags.get("impales_on_hit", 0) > 0
            or any(se.impales_on_hit > 0 for se in p_sups)
            or stats.belmunds_bane_impales > 0
        )
        else None
    )
    primary_cannot_extract = any(se.cannot_extract_impale for se in p_sups)
    has_ice_bite = any(se.ice_bite_extra_cold > 0.0 for se in p_sups)
    ice_bite_val = max((se.ice_bite_extra_cold for se in p_sups), default=0.0)
    meginord_sup = next((se for se in p_sups if se.requires_glory > 0.0), None)
    rageforged_sup = next((se for se in p_sups if se.rageforged_rage_cost > 0.0), None)
    sup_rage_on_hit = sum(se.rage_on_melee_hit for se in p_sups)

    # AilmentTracker & Sustain Ledgers (`core.sustain_combat`)
    tracker = sc.AilmentTracker.for_monster(
        monster,
        has_ice_bite2=has_ice_bite,
        bleed_chance=0.25
        if (p_spec.name in ("Bloodied Blade", "Haemorrhage") or any(se.open_wound_phys_taken_inc > 0 for se in p_sups))
        else 0.0,
    )
    mana_ledger = sc.LeechSustainLedger(
        pool_max=stats.max_mana,
        flat_regen_s=stats.mana_regen_s,
        leech_pct=stats.mana_leech_pct,
        monster_level=monster.level,
        laviangas_base_mps=stats.loadout.laviangas_spirits_base_mps,
        has_celestial_concoction=stats.has_celestial_concoction,
    )
    life_ledger = sc.LeechSustainLedger(
        pool_max=stats.max_life,
        flat_regen_s=stats.life_regen_s,
        leech_pct=stats.life_leech_pct,
        monster_level=monster.level,
    )

    # Independent ZERO-Life-Flask, ZERO-enemy-hit self-life tracker for `self_drain_ok`!
    self_life = stats.max_life
    min_self_life = stats.max_life
    self_drain_ok = True

    # Dynamic combat state
    t = 0.0
    rage = 0.0
    frenzy = 0
    next_charge_reg_consume_t = 10.0
    frenzy_uptime_s = 0.0

    # Impale & Jagged Edge ledgers (stored pre-mit phys per stack; 8.0s shard expiry queue)
    impale_stacks: deque[float] = deque()
    jagged_shards: deque[float] = deque()
    impales_inflicted = 0
    impales_extracted = 0
    jagged_shard_area = 0.0

    # Glory & Buff ledgers
    glory = 0.0  # Starts at 0 on Cycle 0!
    cyc_meg_blocked_cycles = 0
    war_banner_until = -1.0
    war_banner_glory_req = 100.0
    if war_banner_eq is not None:
        for sn in war_banner_eq.supports:
            war_banner_glory_req *= cat.get_support_effect(sn).banner_glory_mult
    sandblast_until = -1.0
    next_sandblast_tick_t = 0.0

    archon_glory = 0.0
    archon_until = -1.0
    archon_recover_until = -1.0
    archon_active_s = 0.0
    archon_cast_time_spent_s = 0.0

    # Warcry / Mark / Skewer / Mana Remnants / Into the Breach timers
    next_warcry_t = 0.0
    empowered_attacks_left = 0
    next_skewer_t = 0.0
    weakness_until = -1.0
    freezing_mark_buff_until = -1.0
    freezing_mark_active_s = 0.0
    prev_freeze_count = 0
    next_snipers_mark_t = 0.0
    next_mana_remnant_t = 0.0
    mana_remnants_spawned = 0

    # Into the Breach: 8.5m spawn radius, Presence pickup discount, cold-start ramp from 0 stacks
    breach_flames: deque[float] = deque()
    next_breach_spawn_t = 1.21
    breach_pickup_prob = min(1.0, (stats.presence_radius_m / 8.5) ** 2)
    breach_stack_area = 0.0

    # Berserk rage effect & drain rate (`Berserk.txt:48-52`: 0.1% max Life / Rage / s)
    berserk_rage_eff = 1.0
    if berserk_eq is not None:
        berserk_rage_eff = 1.0 + 0.59 + 0.10 * (berserk_eq.quality / 20.0)

    total_direct_dmg = 0.0
    total_dot_dmg = 0.0
    total_bleed_dmg = 0.0
    total_ignite_dmg = 0.0
    total_herald_dmg = 0.0
    war_banner_active_s = 0.0
    first_hit_sample: HitBreakdown | None = None

    while t < dur_s - 1e-9:
        # Prune expired Jagged Edge shards (8s) and Into the Breach flames (25s)
        while jagged_shards and jagged_shards[0] <= t + 1e-9:
            jagged_shards.popleft()
        while breach_flames and breach_flames[0] <= t + 1e-9:
            breach_flames.popleft()

        # Into the Breach flame spawns (strictly cold-start from 0 with Presence radius discount)
        if into_breach_eq is not None and t >= next_breach_spawn_t - 1e-9:
            breach_flames.append(t + 25.0)
            next_breach_spawn_t = t + 1.21

        # Charge Regulation: consumes 1 Frenzy every 10s
        if charge_reg_eq is not None and t >= next_charge_reg_consume_t - 1e-9:
            if frenzy > 0:
                frenzy -= 1
            next_charge_reg_consume_t += 10.0

        # Sniper's Mark (grants 1/2/3 Frenzy on Crit, 6s CD)
        if snipers_mark_eq is not None and t >= next_snipers_mark_t - 1e-9:
            frenzy_gain = 3 if context == "boss" else (2 if context == "expedition" else 1)
            frenzy = min(5, frenzy + frenzy_gain)
            next_snipers_mark_t = t + 6.0

        # Infernal Cry warcry empower on boss (pays 0.80s cast time, empowers next 2 melee attacks!)
        if warcry_eq is not None and t >= next_warcry_t - 1e-9 and empowered_attacks_left <= 0:
            wc_time = 0.80
            dt = min(wc_time, dur_s - t)
            mana_ledger.spend(t, 45.0)
            t += dt
            mana_ledger.advance_to(t)
            life_ledger.advance_to(t)
            empowered_attacks_left = 2
            next_warcry_t = t + 8.0
            continue

        # Skewer Open Weakness on boss
        if skewer_eq is not None and context == "boss" and t >= next_skewer_t - 1e-9 and t >= weakness_until:
            weakness_until = t + 8.0
            next_skewer_t = t + 10.0

        # Archon of Chayula activation on boss (100 Glory, pays 1.0s cast time, 10s active + 20s recovery)
        if (
            archon_eq is not None
            and context == "boss"
            and archon_glory >= 100.0
            and t >= archon_until
            and t >= archon_recover_until
        ):
            cast_t = float(cat.load_skill_spec("Archon of Chayula").special_flags.get("cast_time_s", 1.0))
            dt = min(cast_t, dur_s - t)
            archon_cast_time_spent_s += dt
            t += dt
            mana_ledger.advance_to(t)
            life_ledger.advance_to(t)
            archon_glory = 0.0
            archon_until = t + 10.0
            archon_recover_until = archon_until + 20.0
            continue

        # War Banner / Sandblast Glory triggers
        if war_banner_eq is not None and glory >= war_banner_glory_req and t >= war_banner_until:
            glory -= war_banner_glory_req
            war_banner_until = t + 10.0
        if sandblast_eq is not None and glory >= 100.0 and t >= sandblast_until:
            glory -= 100.0
            sandblast_until = t + 10.0
            next_sandblast_tick_t = t + 0.15

        # Meginord's Pride Cycle-0 0-Glory lockout check!
        meginord_ready = True
        if meginord_sup is not None:
            if glory < meginord_sup.requires_glory - 1e-9:
                meginord_ready = False
                cyc_meg_blocked_cycles += 1
            else:
                glory -= meginord_sup.requires_glory

        # Rageforged Rage check
        rageforged_ok = True
        if rageforged_sup is not None:
            if rage < rageforged_sup.rageforged_rage_cost:
                rageforged_ok = False
            else:
                rage -= rageforged_sup.rageforged_rage_cost * (1.0 - rageforged_sup.rageforged_free_chance)

        wither_stacks = min(10, int(t // 2.0)) if wither_pres_eq is not None else 0
        archon_on = archon_eq is not None and t < archon_until
        banner_on = t < war_banner_until
        emp_fire = 0.49 if empowered_attacks_left > 0 else 0.0
        if empowered_attacks_left > 0:
            empowered_attacks_left -= 1

        # Freezing Mark buff activates ONLY after the enemy was actually Frozen!
        if freezing_mark_eq is not None and tracker.freeze_count > prev_freeze_count:
            prev_freeze_count = tracker.freeze_count
            freezing_mark_buff_until = t + 8.0
        fmark_on = freezing_mark_eq is not None and t < freezing_mark_buff_until
        ib_on = has_ice_bite and (t < tracker.ice_bite_until_t)

        attrition_m = 1.0 + min(0.29, 0.02 * t) if attrition_eq is not None else 1.0
        shock_p, _ignite_p = tracker.ailment_probs(t)
        shock_mult = 1.0 + 0.20 * shock_p
        bleed_on = tracker.bleed_prob(t) > 0.10
        eff_purple_stacks = len(breach_flames) * breach_pickup_prob

        hit = evaluate_skill_hit(
            stats,
            primary,
            monster,
            context=context,
            rage=rage,
            rage_effect_mult=berserk_rage_eff,
            frenzy_charges=frenzy,
            charge_reg_active=(charge_reg_eq is not None),
            wither_stacks=wither_stacks,
            archon_active=archon_on,
            empowered_extra_fire=emp_fire,
            freezing_mark_active=fmark_on,
            ice_bite_extra_cold=ice_bite_val if ib_on else 0.0,
            jagged_shards=float(len(jagged_shards)) if jagged_edge_eq is not None else 0.0,
            purple_flames=eff_purple_stacks,
            enemy_low_life=(t >= 0.65 * dur_s),
            enemy_bleeding=bleed_on,
            enemy_weakness=(t < weakness_until),
            enemy_shocked_mult=shock_mult,
            moving=(p_spec.name == "Cyclone" or p_spec.is_travel),
            surrounded=(context != "boss"),
            channel_s=min(4.0, t) if p_spec.is_channel else 0.0,
            attrition_more=attrition_m,
            war_banner_active=banner_on,
            meginord_ready=meginord_ready,
            rageforged_has_rage=rageforged_ok,
        )
        if first_hit_sample is None:
            first_hit_sample = hit

        step_dt = max(0.05, hit.attack_time_s)
        dt = min(step_dt, dur_s - t)
        frac = dt / step_dt

        # If Meginord's Pride blocked this cycle (0 Glory), player must use fallback basic strike to build Glory
        cycle_dmg = hit.total_post_mit * frac if meginord_ready else hit.total_post_mit * 0.40 * frac
        if p_spec.name == "Whirling Blades":
            overlap = float(p_spec.special_flags.get("boss_overlap_hits", 2.0)) if context == "boss" else 3.0
            cycle_dmg *= overlap
        elif context != "boss":
            # Pack clear hits multiple monsters per attack; scale modestly by area tag
            pack_mult = 2.5 if p_spec.is_area else 1.5
            cycle_dmg *= pack_mult

        # Impale extraction (ONLY on non-Impaling Attack hits when stacks exist!)
        if impale_stacks and not primary_cannot_extract:
            extracted_pre = impale_stacks.popleft()
            phys_dr = mech.enemy_armour_reduction(monster.armour, extracted_pre)
            cycle_dmg += extracted_pre * (1.0 - phys_dr) * hit.hit_chance
            impales_extracted += 1
            if jagged_edge_eq is not None and len(jagged_shards) < 20:
                jagged_shards.append(t + 8.0)

        # Impale infliction (ONLY from real Impale sources!)
        # - Weapon Mastery: Malice (8478) inflicts Impale ONLY when the Attack is Empowered (emp_fire > 0)!
        #   With no Warcry/Empower equipped, Malice produces 0 Impales and NEVER multiplies Fire or Bleed.
        new_impales = 0
        impale_mag = 1.0
        if impale_feeder_eq is not None:
            new_impales += int(p_spec.special_flags.get("impales_on_hit", 0))
            new_impales += sum(se.impales_on_hit for se in p_sups)
            new_impales += stats.belmunds_bane_impales
            impale_mag += float(p_spec.special_flags.get("more_impale_mag", 0.0))
        if stats.empowered_attacks_impale and emp_fire > 0.0 and p_spec.is_attack:
            new_impales += 1
        if new_impales > 0 and hit.pre_phys > 0.0:
            stored = 0.30 * hit.pre_phys * impale_mag
            for _ in range(new_impales):
                impale_stacks.append(stored)
                impales_inflicted += 1

        total_direct_dmg += cycle_dmg

        # Sandblast 10s disk 0.15s interval ticks
        if sandblast_eq is not None and t < sandblast_until:
            while next_sandblast_tick_t <= t + dt + 1e-9 and next_sandblast_tick_t <= sandblast_until:
                total_direct_dmg += hit.total_post_mit * 0.25
                next_sandblast_tick_t += 0.15

        # Feed EXACT post-conversion elemental shares into `core.sustain_combat.AilmentTracker`!
        # With Original Sin (and no Threads of Chaos), post_cold == post_fire == post_light == 0.0!
        ail_cold = hit.post_cold
        ail_fire = hit.post_fire
        ail_light = hit.post_light
        if stats.threads_of_chaos_element == "cold":
            ail_cold += hit.post_chaos
        elif stats.threads_of_chaos_element == "fire":
            ail_fire += hit.post_chaos
        elif stats.threads_of_chaos_element == "light":
            ail_light += hit.post_chaos

        tracker.on_hit_group(
            t,
            n_hits=1,
            total_dmg=hit.total_post_mit,
            cold_dmg=ail_cold,
            fire_dmg=ail_fire,
            light_dmg=ail_light,
            phys_pre_mit_dmg=hit.pre_phys,
            p_hit_crit=hit.crit_chance,
            source_skill=p_spec.name,
        )

        # Bleed & Ignite DoT integration over `[t, t + dt]`
        b_dps = tracker.active_bleed_dps(t)
        total_bleed_dmg += b_dps * dt
        total_dot_dmg += b_dps * dt

        # Clear / Expedition Herald explosions (strictly NO self-chaining via HitSourceFlags!)
        if context != "boss":
            if herald_blood_eq is not None:
                # Herald of Blood: rolled Phys (107..160 at Lv20) scaled by Phys/Atk/Area + UNSCALABLE 15% Blood Loss
                h_inc = (
                    1.0
                    + (
                        stats.tree_stats.get("inc_phys", 0.0)
                        + stats.tree_stats.get("inc_attack", 0.0)
                        + stats.tree_stats.get("inc_area", 0.0)
                        + stats.tree_stats.get("herald_dmg_inc", 0.0)
                    )
                    / 100.0
                )
                rolled_phys = 0.5 * (107.0 + 160.0) * h_inc
                unscalable_bl = 0.15 * float(monster.base_life)
                h_dmg = (rolled_phys + unscalable_bl) * 1.5 * frac
                total_herald_dmg += h_dmg
                tracker.on_herald_hit(t, "blood", total_dmg=h_dmg, phys_pre_mit_dmg=rolled_phys)
            if herald_chayula_eq is not None:
                # Herald of Chayula: 14% base crit per GGPK `statSets[2]`
                hc_crit = min(1.0, 0.14 * (1.0 + stats.tree_stats.get("crit_chance_inc", 0.0) / 100.0))
                hc_dmg = 0.25 * hit.total_post_mit * (1.0 + hc_crit) * frac
                total_herald_dmg += hc_dmg
            if herald_ice_eq is not None and t < tracker.freeze_until_t:
                hi_dmg = 0.20 * hit.post_cold * frac
                total_herald_dmg += hi_dmg
                tracker.on_herald_hit(t, "ice", total_dmg=hi_dmg, cold_dmg=hi_dmg)
            if herald_thunder_eq is not None and tracker.ailment_probs(t)[0] > 0.05:
                ht_dmg = 0.20 * hit.post_light * frac
                total_herald_dmg += ht_dmg
                tracker.on_herald_hit(t, "thunder", total_dmg=ht_dmg, light_dmg=ht_dmg)

        # Mana Remnants: spawns ONLY on Crit vs an enemy that ACTUALLY has an Elemental Ailment (2.0s CD)!
        if mana_remnants_eq is not None and t >= next_mana_remnant_t - 1e-9:
            p_shk, p_ign = tracker.ailment_probs(t)
            p_chl = 1.0 if t < tracker.chill_until_t else 0.0
            p_frz = 1.0 if t < tracker.freeze_until_t else 0.0
            ele_ail_prob = 1.0 - (1.0 - p_chl) * (1.0 - p_frz) * (1.0 - p_shk) * (1.0 - p_ign)
            if ele_ail_prob > 0.05 and hit.crit_chance > 0.05:
                mana_remnants_spawned += 1
                mana_ledger.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=75.0)
                next_mana_remnant_t = t + 2.0

        # Spend Mana / Life and record Leech
        if hit.mana_cost > 0.0:
            mana_ledger.spend(t, hit.mana_cost * frac)
        if hit.life_cost > 0.0:
            life_ledger.spend(t, hit.life_cost * frac)
        mana_ledger.on_hit(t, total_hit=hit.total_post_mit, eligible_hit=hit.post_phys)
        life_rec_leech, life_rec_inst = life_ledger.on_hit(t, total_hit=hit.total_post_mit, eligible_hit=hit.post_phys)

        # Independent zero-Life-Flask, zero-enemy-hit `self_life` drain check!
        # Covers Berserk (0.1% max Life / Rage / s while not losing Rage), Lifetap/Atalui life costs, Blood Rage.
        berserk_drain_s = (0.001 * stats.max_life * rage) if berserk_eq is not None else 0.0
        blood_rage_drain_s = (0.02 * stats.max_life) if has_blood_rage else 0.0
        self_drain = (berserk_drain_s + blood_rage_drain_s) * dt + hit.life_cost * frac
        # Only sustainable self-recovery (flat/pct regen + real physical life leech — ZERO Life Flask, ZERO Recoup!)
        leech_rate_s = (life_rec_leech / 1.0) + life_rec_inst
        self_rec = (stats.life_regen_s + leech_rate_s) * dt
        self_life = min(stats.max_life, self_life - self_drain + self_rec)
        min_self_life = min(min_self_life, self_life)
        if self_life <= 0.0:
            self_drain_ok = False

        # Resource updates: Rage, Glory, Archon Glory
        if p_spec.is_melee:
            rage = min(float(stats.max_rage), rage + stats.rage_on_melee_hit + sup_rage_on_hit)
        # Glory generation (Monster Power = 20 for Boss/Unique; 50% less from Unique on War Banner/Sandblast -> 10/hit)
        glory_gain = 10.0 if context == "boss" else 15.0
        glory = min(100.0, glory + glory_gain)
        if (
            archon_eq is not None
            and context == "boss"
            and hit.post_chaos > 0.0
            and not archon_on
            and t >= archon_recover_until
        ):
            archon_glory = min(100.0, archon_glory + 20.0)

        # Time-weighted accumulators
        if archon_on:
            archon_active_s += dt
        if banner_on:
            war_banner_active_s += dt
        if fmark_on:
            freezing_mark_active_s += dt
        if frenzy >= 1:
            frenzy_uptime_s += dt
        jagged_shard_area += len(jagged_shards) * dt
        breach_stack_area += eff_purple_stacks * dt

        t += dt
        mana_ledger.advance_to(t)
        life_ledger.advance_to(t)

    uptimes = tracker.integrate_uptimes(0.0, dur_s)
    mana_rep = mana_ledger.report(min_pool_pct_gate=0.0, allow_oom=False)
    life_rep = life_ledger.report(min_pool_pct_gate=0.0, allow_oom=False)
    if self_life < 0.05 * stats.max_life:
        self_drain_ok = False

    total_dmg = total_direct_dmg + total_dot_dmg + total_herald_dmg
    report = TimelineReport(
        context=context,
        duration_s=dur_s,
        dps=total_dmg / dur_s,
        direct_dps=total_direct_dmg / dur_s,
        dot_dps=total_dot_dmg / dur_s,
        bleed_dps=total_bleed_dmg / dur_s,
        ignite_dps=total_ignite_dmg / dur_s,
        herald_dps=total_herald_dmg / dur_s,
        impales_inflicted=impales_inflicted,
        impales_extracted=impales_extracted,
        avg_jagged_shards=jagged_shard_area / dur_s,
        freeze_uptime=uptimes.get("freeze", 0.0),
        chill_uptime=uptimes.get("chill", 0.0),
        shock_uptime=uptimes.get("shock", 0.0),
        ignite_uptime=uptimes.get("ignite", 0.0),
        freezing_mark_uptime=freezing_mark_active_s / dur_s,
        mana_remnants_spawned=mana_remnants_spawned,
        archon_uptime=archon_active_s / dur_s,
        archon_cast_time_spent_s=archon_cast_time_spent_s,
        glory_uptime=war_banner_active_s / dur_s,
        cyc_meg_blocked_cycles=cyc_meg_blocked_cycles,
        mana_ok=mana_rep.is_sustainable,
        life_ok=life_rep.is_sustainable,
        self_drain_ok=self_drain_ok,
        min_self_life_pct=max(0.0, min_self_life / max(1.0, stats.max_life)),
        purple_flame_stacks=breach_stack_area / dur_s,
        charge_reg_frenzy_uptime=frenzy_uptime_s / dur_s,
        mana_report=mana_rep,
        life_report=life_rep,
    )
    return report, first_hit_sample


# ===========================================================================
# 5. Single Legality & Objective Evaluator (`evaluate_build_state`)
# ===========================================================================


def _compute_defense_for_ws(state: BuildState, stats: ResolvedWeaponSetStats) -> sc.DefenseSummary:
    cc = cc_mod.normalize_campaign_choices(state.campaign_choices)
    ts = stats.tree_stats
    hit_conv: dict[str, dict[str, float]] = {}
    if stats.chayulas_gift:
        hit_conv["physical"] = {"chaos": 0.20}
    return sc.compute_defense_summary(
        level=state.stage.char_lv,
        life=stats.max_life,
        energy_shield=stats.max_es,
        armour=stats.armour,
        evasion=stats.evasion_effective,
        raw_fire_res_pct=stats.fire_res_raw,
        raw_cold_res_pct=stats.cold_res_raw,
        raw_light_res_pct=stats.light_res_raw,
        raw_chaos_res_pct=stats.chaos_res_raw,
        max_fire_res_pct=stats.max_fire_res,
        max_cold_res_pct=stats.max_cold_res,
        max_light_res_pct=stats.max_light_res,
        max_chaos_res_pct=stats.max_chaos_res,
        armour_applies_to_ele_pct=ts.get("armour_to_ele", 0.0),
        deflection_pct_of_evasion=ts.get("ev_to_deflect", 0.0),
        phys_taken_as_fire_pct=stats.loadout.phys_taken_as_fire_pct,
        hit_conversions=hit_conv or None,
        protect_me_from_harm=False,  # Already applied once inside `resolve_character_stats`!
        campaign_choices=cc,
        monster_level=82 if not state.stage.is_campaign else state.stage.char_lv,
        monster_profile="pinnacle" if not state.stage.is_campaign else "standard_boss",
    )


def _compute_spirit_for_state(state: BuildState, ws1: ResolvedWeaponSetStats) -> sc.SpiritLedger:
    act_n = state.stage.act_num
    camp_spirit = 100 if act_n is None else (30 if act_n <= 2 else (60 if act_n <= 4 else 100))
    ps_skills: list[sc.PersistentSpiritSkill] = []
    for eq in state.skills:
        if not eq.enabled:
            continue
        sp = cat.load_skill_spec(eq.name)
        if sp.reservation_spirit <= 0 and not sp.is_persistent:
            continue
        extra_spirit = sum(cat.get_support_effect(sn).spirit_add for sn in eq.supports)
        if sp.reservation_spirit > 0 or extra_spirit > 0:
            ps_skills.append(
                sc.PersistentSpiritSkill(
                    name=eq.name,
                    base_spirit=float(sp.reservation_spirit),
                    extra_spirit=float(extra_spirit),
                    inc_eff=ws1.tree_stats.get("spirit_res_eff", 0.0),
                )
            )
    return sc.compute_spirit_ledger(
        ps_skills,
        campaign_spirit=camp_spirit,
        equipment_flat_spirit=ws1.loadout.equipment_spirit + ws1.loadout.stripped_equipment_spirit,
        lead_me_through_grace=ws1.lead_me_through_grace,
        body_local_evasion=ws1.loadout.body_local_evasion,
        body_local_es=ws1.loadout.body_local_es,
    )


def evaluate_build_state(state: BuildState) -> SimResult:
    """Evaluate ANY stage of ANY build through ONE unified Priority-1 PoE2 1.0+ engine."""
    ws1 = resolve_character_stats(state, weapon_set=1)
    ws2 = resolve_character_stats(state, weapon_set=2)
    ws3 = (
        resolve_character_stats(state, weapon_set=3)
        if (ws1.has_manifold_master or "Weapon3" in state.items or "Offhand3" in state.items)
        else None
    )

    boss_rep, boss_hit = simulate_timeline(state, ws2, "boss")
    clear_rep, clear_hit = simulate_timeline(state, ws1, "clear")
    exp_rep, _ = simulate_timeline(state, ws1, "expedition")

    def_ws1 = _compute_defense_for_ws(state, ws1)
    def_ws2 = _compute_defense_for_ws(state, ws2)
    spirit_ledger = _compute_spirit_for_state(state, ws1)

    violations: list[str] = []

    # 1. Banned play-feel keystones (`core.scoring`)
    all_alloc = set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes) | set(state.ws3_nodes)
    banned = scoring.find_banned_playfeel_keystones(all_alloc)
    if banned:
        violations.append(f"Banned play-feel keystones allocated: {banned}")

    # 2. Skill Gem Slots (9 base + Unset Rings)
    extra_slots = int(ws1.loadout.global_stats.get("extra_skill_slots", 0.0))
    for it in state.items.values():
        if it.base_name == "Unset Ring":
            extra_slots = max(extra_slots, 1)
    max_slots = gm.BASE_SKILL_GEM_SLOTS + extra_slots
    bar_entries = [
        gm.SkillBarEntry(
            name=eq.name,
            supports=eq.supports,
            level=eq.gem_lv,
            quality=eq.quality,
            enabled=eq.enabled,
            is_ascendancy_granted=eq.is_ascendancy_granted,
            weapon_sets=eq.weapon_sets,
        )
        for eq in state.skills
    ]
    slots_used, _, _ = gm.count_socketed_skill_gem_slots(bar_entries)
    if slots_used > max_slots:
        violations.append(f"Skill gem slots {slots_used} > cap {max_slots}")

    # 3. Spirit legality
    if not spirit_ledger.is_legal:
        violations.append(
            f"Spirit over-reserved: {spirit_ledger.total_reserved:.0f} > {spirit_ledger.total_capacity:.0f}"
        )

    # 4. Support legality (core.gem_meta + tier, lineage, max links, Overabundance only on Limit skills, attributes)
    bar_errors = gm.validate_skill_bar_legality(
        bar_entries,
        char_lv=state.stage.char_lv,
        max_supports_per_host=max(0, state.stage.max_links - 1),
        max_skill_slots=max_slots,
        check_poe2db_compatibility=True,
    )
    violations.extend(bar_errors)
    for eq in state.skills:
        if not eq.enabled:
            continue
        sp = cat.load_skill_spec(eq.name)
        for sn in eq.supports:
            se = cat.get_support_effect(sn)
            if se.is_lineage and not state.stage.allow_lineage:
                violations.append(f"{eq.name}: Lineage support {sn!r} disallowed in {state.stage.name}")
            if se.tier is not None and se.tier > state.stage.max_support_tier:
                violations.append(
                    f"{eq.name}: support {sn!r} tier {se.tier} > {state.stage.name} cap {state.stage.max_support_tier}"
                )
            if se.requires_limit_skill and not sp.has_limit:
                violations.append(f"{eq.name}: {sn!r} only supports skills with a Limit")

    # Attributes on Set I & Set II (`core.gem_meta`)
    for ws_num, wst in ((1, ws1), (2, ws2)):
        g_s, g_d, g_i = gm.calc_global_support_reqs(bar_entries, weapon_set=ws_num)
        p_s, p_d, p_i = gm.calc_per_skill_support_reqs(bar_entries, state.stage.char_lv, weapon_set=ws_num)
        req_s = max(g_s, p_s, wst.loadout.req_str)
        req_d = max(g_d, p_d, wst.loadout.req_dex)
        req_i = max(g_i, p_i, wst.loadout.req_int)
        if wst.strength < req_s or wst.dexterity < req_d or wst.intelligence < req_i:
            violations.append(
                f"WS{ws_num} attributes ({wst.strength}/{wst.dexterity}/{wst.intelligence}) < req ({req_s}/{req_d}/{req_i})"
            )

    # 5. Rare item roll policy & campaign ilvl caps (`core.roll_policy`)
    for sl, it in state.items.items():
        if it.rarity == "Rare":
            if state.stage.is_campaign and it.ilvl > state.stage.ilvl_cap:
                violations.append(f"{sl} ({it.name}): ilvl {it.ilvl} > {state.stage.name} cap {state.stage.ilvl_cap}")
            violations.extend(
                rp.validate_rare_item_policy(
                    state.stage.tier,
                    slot=sl,
                    item_name=it.name,
                    explicit_lines=it.all_explicit_lines(),
                    affix_tiers=[a.affix_tier for a in it.affixes],
                    affix_mod_count=len(it.affixes),
                )
            )

    # 6. Sustain & self-drain gates
    if not boss_rep.mana_ok:
        violations.append("Boss mana unsustainable")
    if not boss_rep.self_drain_ok:
        violations.append(f"Boss self-life drain unsustainable (min_self_life_pct={boss_rep.min_self_life_pct:.2%})")
    if not clear_rep.self_drain_ok:
        violations.append(f"Clear self-life drain unsustainable (min_self_life_pct={clear_rep.min_self_life_pct:.2%})")

    # 7. Late/Chase 75% Ele Res & PoB2 EHP floors
    pob_ehp_est = min(def_ws1.phys_ehp, def_ws1.ele_ehp, def_ws2.phys_ehp, def_ws2.ele_ehp)
    if state.stage.require_ele_res_cap:
        for label, dsum in (("WS1", def_ws1), ("WS2", def_ws2)):
            for rname, rval in (
                ("Fire", dsum.net_fire_res_pct),
                ("Cold", dsum.net_cold_res_pct),
                ("Light", dsum.net_light_res_pct),
            ):
                if rval < 75.0 - 1e-6:
                    violations.append(f"{label} {rname} Res {rval:.1f}% < 75%")
    if state.stage.min_pob_ehp > 0.0 and pob_ehp_est < state.stage.min_pob_ehp:
        violations.append(f"PoB EHP {pob_ehp_est:.0f} < {state.stage.name} floor {state.stage.min_pob_ehp:.0f}")

    # 8. Objective computation (`core.scoring.compute_unified_endgame_objective` for Endgame)
    penalty = 2.0 * len(violations)
    if state.stage.is_campaign:
        obj = 0.50 * math.log(max(1.0, boss_rep.dps)) + 0.50 * math.log(max(1.0, clear_rep.dps)) - penalty
    else:
        headroom = (pob_ehp_est / state.stage.min_pob_ehp,) if state.stage.min_pob_ehp > 0.0 else ()
        obj = scoring.compute_unified_endgame_objective(
            boss_rep.dps,
            clear_rep.dps,
            exp_rep.dps,
            def_headroom_ratios=headroom,
            floor_penalty=penalty,
        )

    return SimResult(
        legal=(len(violations) == 0),
        violations=violations,
        ws1_stats=ws1,
        ws2_stats=ws2,
        ws3_stats=ws3,
        boss=boss_rep,
        clear=clear_rep,
        expedition=exp_rep,
        defense_ws1=def_ws1,
        defense_ws2=def_ws2,
        wind_dancer_ev_mult=ws1.wind_dancer_ev_mult,
        ghost_dance_es_regen_s=ws1.ghost_dance_es_regen_s,
        spirit_ledger=spirit_ledger,
        skill_slots_used=slots_used,
        skill_slots_max=max_slots,
        pob_ehp_est=pob_ehp_est,
        objective=obj,
        boss_hit_sample=boss_hit,
        clear_hit_sample=clear_hit,
    )
