"""Unified Priority-1 PoE2 1.0+ character resolver, hit evaluator, and chronological combat simulator.

ONE single engine shared by ALL builds (Monk Dagger, Master at Arms Two-Handed Sword, and any future
class/weapon) across ALL 10 stages (Acts 1–6 campaign and Early/Mid/Late/Chase endgame):
- Zero campaign-vs-endgame formula divergence and zero class-specific simulator copies.
- Zero mutation of global ``core.item_model.BASES``.
- Strict Weapon Set I / II / III passive, mastery, item, and Spirit isolation.
- Exact fractional units into ``core.mechanics.resolve_damage_pipeline`` and ``core.sustain_combat.LeechSustainLedger``.
- Independent chronological ``self_life_ledger`` (zero Life Flask, zero enemy-hit Recoup) for ``self_drain_ok``.
- Exact post-conversion elemental feeds into ``core.sustain_combat.AilmentTracker`` with real Freeze/Chill/Shock/Ignite
  uptimes and real Ignite + Bleed DoT integration.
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

# Priority-1 PoE2 1.0 notable / ascendancy / keystone node IDs (`data/reference/tree-1.0.0.json`)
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

# Canonical PoE2 1.0 Keystones (`data/reference/tree-1.0.0.json`)
KS_CHAOS_INOCULATION = "56349"
KS_BLOOD_MAGIC = "51749"
KS_MIND_OVER_MATTER = "45918"
KS_ELDRITCH_BATTERY = "57513"
KS_RESOLUTE_TECHNIQUE = "44017"
KS_AVATAR_OF_FIRE = "18684"
KS_IRON_REFLEXES = "28492"
KS_GIANTS_BLOOD = "32349"

__all__ = [
    "KS_AVATAR_OF_FIRE",
    "KS_BLOOD_MAGIC",
    "KS_CHAOS_INOCULATION",
    "KS_ELDRITCH_BATTERY",
    "KS_GIANTS_BLOOD",
    "KS_IRON_REFLEXES",
    "KS_MIND_OVER_MATTER",
    "KS_RESOLUTE_TECHNIQUE",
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
    weapon_classes: tuple[str, ...]
    tree_stats: dict[str, float]
    # Explicit Priority-1 mechanic & keystone flags (strictly WS-scoped)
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
    chaos_inoculation: bool = False
    blood_magic: bool = False
    mind_over_matter: bool = False
    eldritch_battery: bool = False
    resolute_technique: bool = False
    avatar_of_fire: bool = False
    iron_reflexes: bool = False
    giants_blood: bool = False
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
    is_cost_per_second: bool = False
    lucky_phys_applied: bool = False
    ele_to_chaos_converted: bool = False


@dataclass
class TimelineReport:
    """Chronological combat metrics for Boss, Clear, or Expedition."""

    context: CombatContext
    duration_s: float
    dps: float = 0.0
    direct_dps: float = 0.0
    dot_dps: float = 0.0
    bleed_dps: float = 0.0
    ignite_dps: float = 0.0
    herald_dps: float = 0.0
    impales_inflicted: int = 0
    impales_extracted: int = 0
    avg_jagged_shards: float = 0.0
    freeze_uptime: float = 0.0
    chill_uptime: float = 0.0
    shock_uptime: float = 0.0
    ignite_uptime: float = 0.0
    freezing_mark_uptime: float = 0.0
    mana_remnants_spawned: int = 0
    archon_uptime: float = 0.0
    archon_cast_time_spent_s: float = 0.0
    glory_uptime: float = 0.0
    cyc_meg_blocked_cycles: int = 0
    mana_ok: bool = False
    life_ok: bool = False
    self_drain_ok: bool = False
    min_self_life_pct: float = 0.0
    purple_flame_stacks: float = 0.0
    charge_reg_frenzy_uptime: float = 0.0
    mana_report: sc.SustainLedgerReport | None = None
    life_report: sc.SustainLedgerReport | None = None
    self_life_report: sc.SustainLedgerReport | None = None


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
    spirit_ws2: sc.SpiritLedger
    spirit_ws3: sc.SpiritLedger | None
    skill_slots_used: int
    skill_slots_max: int
    pob_ehp_est: float
    objective: float
    boss_hit_sample: HitBreakdown | None = None
    clear_hit_sample: HitBreakdown | None = None


# ===========================================================================
# 2. Single Character Stat Resolver (Strict WS1 / WS2 / WS3 Isolation)
# ===========================================================================


def _active_items_for_ws(items: Mapping[str, im.LiteralItem], weapon_set: int) -> list[im.LiteralItem]:
    """Return ONLY items active on ``weapon_set`` (strictly excludes opposite WS weapons!)."""
    mh_key = f"Weapon{weapon_set}"
    oh_key = f"Offhand{weapon_set}"
    has_explicit_ws = (mh_key in items) or (oh_key in items)
    # Fall back to WS1 weapons ONLY when no explicit weapons exist for this WS
    eff_mh = mh_key if has_explicit_ws else "Weapon1"
    eff_oh = oh_key if has_explicit_ws else "Offhand1"
    all_weapon_slots = {"Weapon1", "Offhand1", "Weapon2", "Offhand2", "Weapon3", "Offhand3"}

    out: list[im.LiteralItem] = []
    for sl, it in items.items():
        if sl in all_weapon_slots:
            if sl in (eff_mh, eff_oh):
                out.append(it)
        else:
            out.append(it)
    return out


def _aggregate_loadout_unified(
    active_items: list[im.LiteralItem],
    *,
    weapon_set: int,
    lead_me_through_grace: bool,
    giants_blood: bool,
    weapon_attr_red_pct: float,
) -> tuple[im.LoadoutAggregation, tuple[str, ...]]:
    """Aggregate active WS items using local ``cat.get_base_def`` without mutating global ``im.BASES``."""
    # Determine equipped weapon classes on this WS strictly from `active_items`
    weap_classes: list[str] = []
    mh: im.LiteralItem | None = None
    oh: im.LiteralItem | None = None
    for it in active_items:
        b = cat.get_base_def(it.base_name)
        if it.slot.startswith("Weapon"):
            mh = it
        elif it.slot.startswith("Offhand"):
            oh = it
        if b.item_class in im.WEAPON_CLASSES:
            weap_classes.append(b.item_class)

    # Fast path: if all items use canonical `im.BASES` AND weapon_set in (1, 2) with standard slots, delegate directly!
    if weapon_set in (1, 2) and all(it.base_name in im.BASES and not it.slot.endswith("3") for it in active_items):
        agg = im.aggregate_loadout(
            active_items,
            weapon_set=weapon_set,  # type: ignore[arg-type]
            lead_me_through_grace=lead_me_through_grace,
            giants_blood=giants_blood,
            weapon_attr_red_pct=weapon_attr_red_pct,
        )
        return agg, tuple(weap_classes)

    # Local unified aggregation (100% identical math to `im.aggregate_loadout`, zero mutation of `im.BASES`)
    active_weapons = [
        w for w in (mh, oh) if w is not None and cat.get_base_def(w.base_name).item_class in im.WEAPON_CLASSES
    ]
    is_dw = len(active_weapons) >= 2
    weapon_bases = tuple(w.base_name for w in active_weapons)

    def _avg_weap(key: str) -> float:
        return (
            sum(w.computed_local.get(key, 0.0) for w in active_weapons) / len(active_weapons) if active_weapons else 0.0
        )

    w_pmin, w_pmax = _avg_weap("phys_min"), _avg_weap("phys_max")
    w_cmin, w_cmax = _avg_weap("cold_min"), _avg_weap("cold_max")
    w_fmin, w_fmax = _avg_weap("fire_min"), _avg_weap("fire_max")
    w_lmin, w_lmax = _avg_weap("light_min"), _avg_weap("light_max")
    w_chmin, w_chmax = _avg_weap("chaos_min"), _avg_weap("chaos_max")
    w_aps = _avg_weap("aps") or 1.0
    w_crit = _avg_weap("crit_chance") or 5.0
    w_pdps = 0.5 * (w_pmin + w_pmax) * w_aps
    w_edps = 0.5 * (w_cmin + w_cmax + w_fmin + w_fmax + w_lmin + w_lmax) * w_aps
    w_cdps = 0.5 * (w_chmin + w_chmax) * w_aps

    # Handle Kalandra's Touch reflection if present
    by_slot = {it.slot: it for it in active_items}
    eff_items: list[im.LiteralItem] = []
    for it in active_items:
        if it.name == "Kalandra's Touch" and it.slot in ("Ring1", "Ring2"):
            opp = by_slot.get("Ring1" if it.slot == "Ring2" else "Ring2")
            if opp is not None and opp.name != "Kalandra's Touch":
                eff_items.append(opp)
                continue
        eff_items.append(it)

    g_totals: dict[str, float] = {}
    ar_tot = ev_tot = es_tot = body_ar = body_ev = body_es = helm_es = sh_blk = ms_pen = 0.0
    req_lv = req_s = req_d = req_i = 0
    eq_sp = stripped_sp = 0.0
    cant_blind = inev_crit = soul_teth = b_magic = crit_ign = False
    ptaf = b_price = lav_mps = 0.0

    for it in eff_items:
        b = cat.get_base_def(it.base_name)
        is_w = b.item_class in im.WEAPON_CLASSES
        attr_mult = (3.0 if (giants_blood and is_w) else 1.0) * (1.0 - (weapon_attr_red_pct / 100.0 if is_w else 0.0))
        req_lv = max(req_lv, it.req_lv)
        req_s = max(req_s, math.floor(it.req_str * attr_mult))
        req_d = max(req_d, math.floor(it.req_dex * attr_mult))
        req_i = max(req_i, math.floor(it.req_int * attr_mult))
        if b.item_class in im.ARMOUR_CLASSES:
            ar = it.computed_local.get("armour", 0.0)
            ev = it.computed_local.get("evasion", 0.0)
            es = it.computed_local.get("es", 0.0)
            ar_tot += ar
            ev_tot += ev
            es_tot += es
            ms_pen += it.computed_local.get("ms_pen", 0.0)
            if b.item_class == "Body Armours":
                body_ar, body_ev, body_es = ar, ev, es
            elif b.item_class == "Helmets":
                helm_es = es
            elif b.item_class == "Shields":
                sh_blk = it.computed_local.get("block", 0.0)
        for k, v in it.computed_global.items():
            if k == "spirit":
                if lead_me_through_grace:
                    stripped_sp += v
                else:
                    eq_sp += v
                    g_totals[k] = g_totals.get(k, 0.0) + v
            else:
                g_totals[k] = g_totals.get(k, 0.0) + v
        if it.computed_global.get("cannot_be_blinded", 0.0) > 0:
            cant_blind = True
        if it.computed_global.get("inevitable_attack_crits", 0.0) > 0:
            inev_crit = True
        if it.computed_global.get("soul_tether", 0.0) > 0:
            soul_teth = True
        if it.computed_global.get("blood_magic", 0.0) > 0:
            b_magic = True
        if it.computed_global.get("crit_ignores_ele_res", 0.0) > 0:
            crit_ign = True
        ptaf += it.computed_global.get("phys_taken_as_fire_pct", 0.0)
        b_price += it.computed_global.get("blood_price_pct", 0.0)
        lav_mps = max(lav_mps, it.computed_global.get("laviangas_base_mps", 0.0))

    agg = im.LoadoutAggregation(
        weapon_set=2 if weapon_set == 2 else 1,
        is_dual_wield=is_dw,
        weapon_bases=weapon_bases,
        weapon_phys_min=w_pmin,
        weapon_phys_max=w_pmax,
        weapon_cold_min=w_cmin,
        weapon_cold_max=w_cmax,
        weapon_fire_min=w_fmin,
        weapon_fire_max=w_fmax,
        weapon_light_min=w_lmin,
        weapon_light_max=w_lmax,
        weapon_chaos_min=w_chmin,
        weapon_chaos_max=w_chmax,
        weapon_aps=w_aps,
        weapon_crit=w_crit,
        weapon_pdps=w_pdps,
        weapon_edps=w_edps,
        weapon_cdps=w_cdps,
        weapon_total_dps=w_pdps + w_edps + w_cdps,
        glob_phys=(g_totals.get("glob_phys_min", 0.0), g_totals.get("glob_phys_max", 0.0)),
        glob_cold=(g_totals.get("glob_cold_min", 0.0), g_totals.get("glob_cold_max", 0.0)),
        glob_fire=(g_totals.get("glob_fire_min", 0.0), g_totals.get("glob_fire_max", 0.0)),
        glob_light=(g_totals.get("glob_light_min", 0.0), g_totals.get("glob_light_max", 0.0)),
        glob_chaos=(g_totals.get("glob_chaos_min", 0.0), g_totals.get("glob_chaos_max", 0.0)),
        gear_local_armour=ar_tot,
        gear_local_evasion=ev_tot,
        gear_local_es=es_tot,
        body_local_armour=body_ar,
        body_local_evasion=body_ev,
        body_local_es=body_es,
        helm_local_es=helm_es,
        shield_block=sh_blk,
        gear_ms_pen=ms_pen,
        req_lv=req_lv,
        req_str=req_s,
        req_dex=req_d,
        req_int=req_i,
        equipment_spirit=eq_sp,
        stripped_equipment_spirit=stripped_sp,
        cannot_be_blinded=cant_blind,
        inevitable_attack_crits=inev_crit,
        phys_taken_as_fire_pct=ptaf,
        soul_tether=soul_teth,
        blood_magic=b_magic,
        blood_price_pct=b_price,
        crit_ignores_ele_res=crit_ign,
        laviangas_spirits_base_mps=lav_mps,
        global_stats=g_totals,
    )
    return agg, tuple(weap_classes)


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
        elif "bow" in low and "crossbow" not in low:
            wtypes.add("bow")
        elif "crossbow" in low:
            wtypes.add("crossbow")
        elif "spear" in low:
            wtypes.add("spear")
        elif "mace" in low:
            wtypes.add("mace")
        elif "axe" in low:
            wtypes.add("axe")
        elif "claw" in low:
            wtypes.add("claw")
        elif "flail" in low:
            wtypes.add("flail")

    has_spell = any(eq.enabled and cat.load_skill_spec(eq.name).is_spell for eq in skills)
    has_proj = any(eq.enabled and cat.load_skill_spec(eq.name).is_projectile for eq in skills)
    return tp.BuildArchetypeProfile(
        name=spec.build_id,
        weapon_types=frozenset(wtypes),
        uses_attacks=True,
        uses_spells=has_spell,
        uses_projectiles=has_proj,
        uses_aoe=True,
        uses_strikes=True,
        uses_warcry=any(eq.enabled and cat.load_skill_spec(eq.name).is_warcry for eq in skills),
        uses_marks=any(eq.enabled and cat.load_skill_spec(eq.name).is_mark for eq in skills),
        uses_banners=any(eq.enabled and cat.load_skill_spec(eq.name).is_banner for eq in skills),
        uses_heralds=any(eq.enabled and cat.load_skill_spec(eq.name).is_herald for eq in skills),
        uses_channelling=any(eq.enabled and cat.load_skill_spec(eq.name).is_channel for eq in skills),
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


def _aggregate_ws_tree_stats(
    state: BuildState,
    ws_nodes_all: list[str],
    profile: tp.BuildArchetypeProfile,
) -> dict[str, float]:
    """Aggregate passive tree + jewel stat deltas for a single weapon set using ``core.tree_parser``."""
    raw_nodes = tg.load_raw_tree()["nodes"]
    parsed_cache: dict[str, tp.ParsedNodeStats] = {}
    for nid in ws_nodes_all:
        nd = raw_nodes.get(str(nid))
        if nd is not None:
            parsed_cache[str(nid)] = tp.parse_single_node(str(nid), nd, profile)
    if state.anoint_node and str(state.anoint_node) not in parsed_cache:
        nd = raw_nodes.get(str(state.anoint_node))
        if nd is not None:
            parsed_cache[str(state.anoint_node)] = tp.parse_single_node(str(state.anoint_node), nd, profile)

    node_deltas: dict[str, dict[str, float]] = {}
    for nid, pns in parsed_cache.items():
        d: dict[str, float] = {}
        psb.project_parsed_node_buckets(pns, d)
        psb.apply_common_downsides(pns.downsides, d)
        # Preserve any additional flat_stats not in bucket maps (e.g. dagger/projectile/weapon-specific keys)
        for fk, fv in pns.flat_stats.items():
            if fk not in d:
                d[fk] = float(fv)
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
    bonuses = {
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
        if not cat.load_skill_spec(eq.name).is_persistent:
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
    """Resolve exact character stats for ``weapon_set`` with strict WS1/WS2/WS3 isolation and all Keystones."""
    raw_tree = tg.load_raw_tree()
    class_bases = psb.build_class_base_attrs(raw_tree)
    base_str, base_dex, base_int = class_bases[state.spec.class_name]

    ws_specific = {1: state.ws1_nodes, 2: state.ws2_nodes, 3: state.ws3_nodes}[weapon_set]
    ws_mastery = state.asc_choices.get(f"ws{weapon_set}_mastery")
    extra_mastery = (str(ws_mastery),) if ws_mastery else ()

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

    # Ascendancy & Keystone flags
    lead_me_through_grace = NODE_LEAD_ME_THROUGH_GRACE in active_nodes
    protect_me_from_harm = NODE_PROTECT_ME_FROM_HARM in active_nodes
    has_manifold_master = NODE_MANIFOLD_MASTER in active_nodes
    chayulas_gift = NODE_CHAYULAS_GIFT in active_nodes
    lucid_dreaming = NODE_LUCID_DREAMING in active_nodes
    has_celestial_concoction = sc.CELESTIAL_CONCOCTION_NODE_ID in active_nodes

    ci = KS_CHAOS_INOCULATION in active_nodes
    bm = KS_BLOOD_MAGIC in active_nodes
    mom = KS_MIND_OVER_MATTER in active_nodes
    eb = KS_ELDRITCH_BATTERY in active_nodes
    rt = KS_RESOLUTE_TECHNIQUE in active_nodes
    aof = KS_AVATAR_OF_FIRE in active_nodes
    ir = KS_IRON_REFLEXES in active_nodes
    gb = KS_GIANTS_BLOOD in active_nodes

    # Strictly filter items to THIS weapon set BEFORE aggregation & unique detection!
    active_items = _active_items_for_ws(state.items, weapon_set)
    loadout, weap_classes = _aggregate_loadout_unified(
        active_items,
        weapon_set=weapon_set,
        lead_me_through_grace=lead_me_through_grace,
        giants_blood=gb,
        weapon_attr_red_pct=20.0 if has_manifold_master else 0.0,
    )
    if loadout.blood_magic:
        bm = True
    gstats = loadout.global_stats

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

    # Life / Mana / ES / Armour / Evasion with exact PoE2 1.0 Keystones
    str_life_loss = float(tot_str) if gb else 0.0  # Giant's Blood halves inherent Life from Strength
    flat_life = (
        bstats.life
        - str_life_loss
        + camp_flat_life
        + tstats.get("life_flat", 0.0)
        + gstats.get("life", 0.0)
        + gstats.get("life_flat", 0.0)
    )
    inc_life = (camp_inc_life + tstats.get("life_pct", 0.0) + gstats.get("life_pct", 0.0)) / 100.0
    max_life = 1.0 if ci else max(1.0, flat_life * (1.0 + inc_life))

    inc_def = camp_def_inc / 100.0
    es_flat = loadout.gear_local_es + tstats.get("es_flat", 0.0) + gstats.get("es_flat", 0.0)
    max_es = es_flat * (1.0 + inc_def + (tstats.get("es_pct", 0.0) + gstats.get("es_pct", 0.0)) / 100.0)

    flat_mana = bstats.mana + tstats.get("mana_flat", 0.0) + gstats.get("mana", 0.0) + gstats.get("mana_flat", 0.0)
    inc_mana = (camp_inc_mana + tstats.get("mana_pct", 0.0) + gstats.get("mana_pct", 0.0)) / 100.0
    max_mana = max(1.0, flat_mana * (1.0 + inc_mana))
    if eb:
        # Eldritch Battery: Convert 100% of maximum ES to maximum Mana
        max_mana += max_es
        max_es = 0.0
    if bm:
        # Blood Magic: You have no Mana
        max_mana = 0.0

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

    ref_monster = (
        scoring.endgame_boss_profile()
        if not state.stage.is_campaign
        else mech.monster_stats(state.stage.char_lv, "standard_boss")
    )
    wd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Wind Dancer" and weapon_set in s.weapon_sets), None
    )
    if wd_eq is not None and not ir:
        wind_dancer_ev_mult = mech.wind_dancer_expected_evasion_mult(
            evasion_base,
            ref_monster.accuracy,
            gem_lv=wd_eq.gem_lv,
            incoming_attack_rate_s=1.0,
        )
    else:
        wind_dancer_ev_mult = 1.0
    evasion_effective = evasion_base * wind_dancer_ev_mult
    if ir:
        # Iron Reflexes: Converts all Evasion Rating to Armour
        armour += evasion_effective
        evasion_base = 0.0
        evasion_effective = 0.0

    gd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Ghost Dance" and weapon_set in s.weapon_sets), None
    )
    if gd_eq is not None and evasion_effective > 0.0:
        ghost_dance_es_regen_s = mech.ghost_dance_es_regen_s(
            evasion_effective,
            ref_monster.accuracy,
            gem_lv=gd_eq.gem_lv,
            incoming_attack_rate_s=1.0,
        )
    else:
        ghost_dance_es_regen_s = 0.0

    acc_flat = (
        bstats.accuracy
        + tstats.get("acc_flat", 0.0)
        + gstats.get("acc_flat", 0.0)
        + gstats.get("accuracy", 0.0)
        + (tot_str if tstats.get("acc_equal_to_str", 0.0) > 0 else 0.0)
        + (tot_int if tstats.get("acc_equal_to_int", 0.0) > 0 else 0.0)
    )
    acc_inc = (tstats.get("acc_pct", 0.0) + gstats.get("acc_pct", 0.0) + ps_bonuses["accuracy_inc_pct"]) / 100.0
    accuracy = max(1.0, acc_flat * (1.0 + acc_inc) * (2.0 if rt else 1.0))

    mreg_inc = (
        camp_mreg_inc
        + tstats.get("mana_regen_pct", 0.0)
        + gstats.get("mana_regen_pct", 0.0)
        + ps_bonuses["mana_regen_inc_pct"]
    ) / 100.0
    mana_regen_s = max_mana * (bstats.mana_regen_pct_per_s / 100.0) * (1.0 + mreg_inc) * (0.5 if mom else 1.0)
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

    all_ele = gstats.get("all_ele_res", 0.0) + tstats.get("all_ele_res", 0.0)
    fire_res_raw = tstats.get("fire_res", 0.0) + gstats.get("fire_res", 0.0) + all_ele
    cold_res_raw = tstats.get("cold_res", 0.0) + gstats.get("cold_res", 0.0) + all_ele
    light_res_raw = tstats.get("light_res", 0.0) + gstats.get("light_res", 0.0) + all_ele
    chaos_res_raw = 100.0 if ci else (tstats.get("chaos_res", 0.0) + gstats.get("chaos_res", 0.0))
    if chayulas_gift and not ci:
        chaos_res_raw *= 2.0

    max_fire_res = 75.0 + tstats.get("max_fire_res", 0.0) + gstats.get("max_fire_res", 0.0)
    max_cold_res = 75.0 + tstats.get("max_cold_res", 0.0) + gstats.get("max_cold_res", 0.0)
    max_light_res = 75.0 + tstats.get("max_light_res", 0.0) + gstats.get("max_light_res", 0.0)
    max_chaos_res = 100.0 if ci else (75.0 + tstats.get("max_chaos_res", 0.0) + (10.0 if chayulas_gift else 0.0))

    # Strict WS-scoped unique detection (inspects ONLY `active_items`, NEVER opposite WS!)
    ele_to_chaos_100 = False
    belmunds_bane_impales = 0
    for it in active_items:
        if it.name == "Original Sin" or it.computed_global.get("ele_to_chaos_100", 0.0) > 0:
            ele_to_chaos_100 = True
        if it.name == "Belmund's Bane" or it.computed_global.get("belmunds_bane_impales", 0.0) > 0:
            belmunds_bane_impales = max(belmunds_bane_impales, int(it.computed_global.get("belmunds_bane_impales", 5)))

    toc_el = None
    if NODE_THREADS_OF_CHAOS in active_nodes:
        cand = str(state.asc_choices.get("threads_of_chaos_element", "")).strip().lower()
        if cand in ("cold", "fire", "light"):
            toc_el = cand

    ms_pen = loadout.gear_ms_pen * (1.0 - min(1.0, tstats.get("ms_penalty_red", 0.0) / 100.0))
    move_speed_pct = tstats.get("move_speed", 0.0) + gstats.get("move_speed", 0.0) + ms_pen

    # Ordinary 20Q Berserk gives +10% Rage effect ONLY (NO Gemling +5 max Rage!)
    max_rage = 30 + int(tstats.get("max_rage", 0.0))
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
        weapon_classes=weap_classes,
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
        chaos_inoculation=ci,
        blood_magic=bm,
        mind_over_matter=mom,
        eldritch_battery=eb,
        resolute_technique=rt,
        avatar_of_fire=aof,
        iron_reflexes=ir,
        giants_blood=gb,
        max_rage=max_rage,
        rage_on_melee_hit=rage_on_hit,
        presence_radius_m=presence_m,
        active_nodes=active_nodes,
    )


# ===========================================================================
# 3. Single Tag-Scoped Hit Evaluator (Exact Fractional Pipeline!)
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
    enemy_frozen: bool = False,
    enemy_maimed: bool = False,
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
    combo_consumed: bool = False,
    ad_pct_override: float | None = None,
    skill_conv_override: Mapping[str, Mapping[str, float]] | None = None,
) -> HitBreakdown:
    """Evaluate exact pre- and post-mitigation 5-element hit damage for ANY skill respecting its tags."""
    sp = cat.load_skill_spec(eq.name)
    row = sp.row_at(eq.gem_lv)
    ad_scale = max(0.01, (ad_pct_override if ad_pct_override is not None else row.ad_pct) / 100.0)
    sup_effects = [cat.get_support_effect(sn) for sn in eq.supports]
    ld = stats.loadout
    ts = stats.tree_stats
    gs = ld.global_stats

    jagged_add_min = jagged_shards * jagged_flat_phys[0] if sp.is_melee else 0.0
    jagged_add_max = jagged_shards * jagged_flat_phys[1] if sp.is_melee else 0.0

    # Include bridged passive flat attack damage (`core.passive_stat_bridge`: flat_atk_*)
    def _base_pair(
        w_lo: float,
        w_hi: float,
        g_pair: tuple[float, float],
        t_lo: float,
        t_hi: float,
        ex_lo: float = 0.0,
        ex_hi: float = 0.0,
    ):
        lo = (w_lo + g_pair[0] + (t_lo if sp.is_attack else 0.0) + ex_lo) * ad_scale
        hi = (w_hi + g_pair[1] + (t_hi if sp.is_attack else 0.0) + ex_hi) * ad_scale
        return lo, max(lo, hi)

    p_lo, p_hi = _base_pair(
        ld.weapon_phys_min,
        ld.weapon_phys_max,
        ld.glob_phys,
        ts.get("flat_atk_phys_min", 0.0),
        ts.get("flat_atk_phys_max", 0.0),
        jagged_add_min,
        jagged_add_max,
    )
    c_lo, c_hi = _base_pair(
        ld.weapon_cold_min,
        ld.weapon_cold_max,
        ld.glob_cold,
        ts.get("flat_atk_cold_min", 0.0),
        ts.get("flat_atk_cold_max", 0.0),
    )
    f_lo, f_hi = _base_pair(
        ld.weapon_fire_min,
        ld.weapon_fire_max,
        ld.glob_fire,
        ts.get("flat_atk_fire_min", 0.0),
        ts.get("flat_atk_fire_max", 0.0),
    )
    l_lo, l_hi = _base_pair(
        ld.weapon_light_min,
        ld.weapon_light_max,
        ld.glob_light,
        ts.get("flat_atk_light_min", 0.0),
        ts.get("flat_atk_light_max", 0.0),
    )
    ch_lo, ch_hi = _base_pair(
        ld.weapon_chaos_min,
        ld.weapon_chaos_max,
        ld.glob_chaos,
        ts.get("flat_atk_chaos_min", 0.0),
        ts.get("flat_atk_chaos_max", 0.0),
    )

    # Extra damage gains (canonical `core.mechanics.DAMAGE_TYPES`: physical/fire/cold/lightning/chaos)
    gain_all: dict[str, float] = {
        "physical": ts.get("extra_phys", 0.0) / 100.0,
        "cold": (ts.get("extra_cold_all", 0.0) + ts.get("extra_cold", 0.0)) / 100.0 + ice_bite_extra_cold,
        "fire": (ts.get("extra_fire_all", 0.0) + ts.get("extra_fire", 0.0)) / 100.0 + empowered_extra_fire,
        "lightning": (ts.get("extra_light_all", 0.0) + ts.get("extra_light", 0.0)) / 100.0,
        "chaos": ts.get("extra_chaos", 0.0) / 100.0 + purple_flames * purple_flame_extra_chaos_per_stack,
    }
    if freezing_mark_active:
        gain_all["cold"] += 0.30

    # Source-type extra gains from `core.passive_stat_bridge` (`extra_phys_*`, `gain_ele_as_*`, `gain_*_as_*`)
    gain_from_type: dict[str, dict[str, float]] = {
        "physical": {
            "fire": ts.get("extra_phys_fire", 0.0) / 100.0,
            "lightning": ts.get("extra_phys_light", 0.0) / 100.0,
            "chaos": ts.get("extra_phys_chaos", 0.0) / 100.0,
        },
        "cold": {
            "fire": (ts.get("gain_ele_as_fire", 0.0) + ts.get("gain_cold_as_fire", 0.0)) / 100.0,
            "cold": ts.get("gain_ele_as_cold", 0.0) / 100.0,
            "lightning": (ts.get("gain_ele_as_lightning", 0.0) + ts.get("gain_cold_as_lightning", 0.0)) / 100.0,
        },
        "fire": {
            "fire": ts.get("gain_ele_as_fire", 0.0) / 100.0,
            "cold": (ts.get("gain_ele_as_cold", 0.0) + ts.get("gain_fire_as_cold", 0.0)) / 100.0,
            "lightning": (ts.get("gain_ele_as_lightning", 0.0) + ts.get("gain_fire_as_lightning", 0.0)) / 100.0,
        },
        "lightning": {
            "fire": (ts.get("gain_ele_as_fire", 0.0) + ts.get("gain_lightning_as_fire", 0.0)) / 100.0,
            "cold": (ts.get("gain_ele_as_cold", 0.0) + ts.get("gain_lightning_as_cold", 0.0)) / 100.0,
            "lightning": ts.get("gain_ele_as_lightning", 0.0) / 100.0,
        },
    }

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
    converts_to_life = stats.blood_magic
    atalui_rate = 0.0
    atalui_cap = 0.0
    invert_ele_res = False

    eff_chan_s = channel_s if channel_s > 0.0 else eq.channel_s

    for se in sup_effects:
        cost_mult *= se.cost_mult
        more_cost *= se.more_cost
        inc_as_sup += se.inc_as
        # Rage III: +10% increased Attack Speed ONLY while NOT at maximum Rage!
        if se.rage_below_max_inc_as > 0.0 and rage < stats.max_rage - 1e-6:
            inc_as_sup += se.rage_below_max_inc_as
        # Crescendo II: +25% increased Attack Speed on non-final strikes only (2 of 3 strikes -> 2/3 weight)
        if se.crescendo_non_final_inc_as > 0.0 and sp.is_strike:
            inc_as_sup += se.crescendo_non_final_inc_as * (2.0 / 3.0)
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
            # Strictly 1.0x on solo boss!
            global_more *= se.solo_boss_mult if context == "boss" else (1.0 + se.clear_aoe_bonus)
        if se.meginord_more > 1.0 and meginord_ready:
            global_more *= se.meginord_more
        if se.combo_finisher_more > 1.0 and combo_consumed:
            # Combo Finisher II: +50% more ONLY when consuming 8 Combo!
            global_more *= se.combo_finisher_more
        if se.biting_frost_consume_more > 1.0 and enemy_frozen:
            global_more *= se.biting_frost_consume_more
        if se.converts_mana_to_life_cost:
            converts_to_life = True
        if se.atalui_extra_phys_per_20_life > 0.0:
            atalui_rate += se.atalui_extra_phys_per_20_life
            atalui_cap = max(atalui_cap, se.atalui_max_extra_phys)
        if se.invert_ele_res_if_empowered and empowered_extra_fire > 0.0:
            invert_ele_res = True

    # Worldcutter: ordinary 20Q is Stun Threshold (NO Gemling damage per stage!)
    if sp.name == "Worldcutter":
        stages = int(sp.special_flags.get("max_stages", 3))
        per_stage = float(sp.special_flags.get("more_per_stage", 1.50))
        global_more *= 1.0 + max(0, stages - 1) * per_stage
    elif sp.name == "Blade Plunge" and eq.primed:
        global_more *= float(sp.special_flags.get("primed_explosion_more", 2.50))

    # War Banner (`War_Banner.txt`): 25% MORE Attack Damage!
    if war_banner_active and sp.is_attack:
        global_more *= float(cat.load_skill_spec("War Banner").special_flags.get("aura_atk_more", 1.25))

    eff_rage = mech.effective_rage(rage, rage_effect_mult) if sp.is_attack else 0
    if eff_rage > 0:
        global_more *= 1.0 + 0.01 * eff_rage

    if archon_active and context == "boss":
        more_by_type["physical"] *= 1.20
        more_by_type["chaos"] *= 1.20

    # Mana / Life cost calculation (Eldritch Battery doubles Mana costs; Blood Magic converts Mana -> Life)
    cost_eff = 1.0 / (1.0 + (ts.get("mana_cost_eff", 0.0) + ts.get("cost_efficiency", 0.0)) / 100.0)
    eb_cost_mult = 2.0 if (stats.eldritch_battery and not converts_to_life) else 1.0
    raw_cost = row.mana * cost_mult * more_cost * cost_eff * eb_cost_mult
    life_cost = raw_cost if converts_to_life else 0.0
    mana_cost = 0.0 if converts_to_life else raw_cost
    if atalui_rate > 0.0 and life_cost > 0.0:
        # Atalui's Bloodletting (`Ataluis_Bloodletting.txt`): 2% extra Phys per 20 Life cost, up to 40%!
        gain_all["physical"] += min(atalui_cap, atalui_rate * (life_cost / 20.0))

    if embitter:
        moved = gain_all["physical"] + gain_all["fire"] + gain_all["lightning"] + gain_all["chaos"]
        gain_all["cold"] += moved
        gain_all["physical"] = gain_all["fire"] = gain_all["lightning"] = gain_all["chaos"] = 0.0
        for src_map in gain_from_type.values():
            extra_m = sum(v for k, v in src_map.items() if k != "cold")
            if extra_m > 0.0:
                src_map["cold"] = src_map.get("cold", 0.0) + extra_m
                for k in list(src_map):
                    if k != "cold":
                        src_map[k] = 0.0

    # Strict Tag-Scoped % Increased Damage pools (accumulated in % points, converted to FRACTIONS before pipeline!)
    global_inc_pct = (
        ts.get("inc_generic_dmg", 0.0)
        + ts.get("inc_dmg_per_15_str", 0.0) * (stats.strength // 15)
        + ts.get("inc_dmg_per_5_lowest_attr", 0.0) * (min(stats.strength, stats.dexterity, stats.intelligence) // 5)
    )
    if sp.is_attack:
        global_inc_pct += ts.get("inc_attack", 0.0) + gs.get("inc_attack", 0.0)
    if sp.is_melee:
        global_inc_pct += ts.get("inc_melee", 0.0) + gs.get("inc_melee", 0.0)
    if sp.is_area:
        global_inc_pct += ts.get("inc_area", 0.0) + gs.get("inc_area", 0.0)
    if sp.is_projectile:
        global_inc_pct += ts.get("inc_proj", 0.0) + ts.get("inc_projectile", 0.0)
    if sp.is_channel:
        global_inc_pct += ts.get("inc_dmg_channelling", 0.0)
    if empowered_extra_fire > 0.0:
        global_inc_pct += ts.get("inc_empowered", 0.0)
    if moving:
        global_inc_pct += ts.get("inc_atk_while_moving", 0.0)
    if enemy_maimed:
        global_inc_pct += ts.get("inc_dmg_vs_maimed", 0.0)
    if context != "boss" and surrounded:
        global_inc_pct += ts.get("inc_atk_while_surrounded", 0.0)
    if context == "boss":
        global_inc_pct += ts.get("inc_hit_boss", 0.0) + ts.get("dmg_vs_rare_unique", 0.0)
    # Generic weapon-class tags derived purely from `stats.weapon_classes` (ZERO hardcoded base names!)
    wc_set = set(stats.weapon_classes)
    if wc_set & {"One Hand Swords", "Two Hand Swords"}:
        global_inc_pct += ts.get("inc_sword", 0.0)
    if wc_set & {"Two Hand Swords", "Two Hand Axes", "Two Hand Maces", "Quarterstaves"}:
        global_inc_pct += ts.get("inc_2h", 0.0)
    if "Daggers" in wc_set:
        global_inc_pct += ts.get("inc_dagger", 0.0)
    if "Bows" in wc_set:
        global_inc_pct += ts.get("inc_bow", 0.0)

    inc_by_type_pct = {
        "physical": ts.get("inc_phys", 0.0)
        + gs.get("inc_phys", 0.0)
        + ts.get("inc_phys_per_10_rage", 0.0) * (eff_rage // 10),
        "cold": ts.get("inc_cold", 0.0)
        + ts.get("inc_ele", 0.0)
        + (ts.get("inc_ele_attack", 0.0) if sp.is_attack else 0.0),
        "fire": ts.get("inc_fire", 0.0)
        + ts.get("inc_ele", 0.0)
        + (ts.get("inc_ele_attack", 0.0) if sp.is_attack else 0.0)
        + ts.get("fire_dmg_pct_per_rage", 0.0) * eff_rage,
        "lightning": ts.get("inc_light", 0.0)
        + ts.get("inc_ele", 0.0)
        + (ts.get("inc_ele_attack", 0.0) if sp.is_attack else 0.0),
        "chaos": ts.get("inc_chaos", 0.0) + gs.get("inc_chaos", 0.0),
    }

    # Global conversion: Original Sin (100% Ele -> Chaos) and/or Avatar of Fire (75% non-Fire -> Fire, 0 non-Fire)
    global_conv: dict[str, dict[str, float]] = {}
    if stats.ele_to_chaos_100:
        global_conv = {"cold": {"chaos": 1.0}, "fire": {"chaos": 1.0}, "lightning": {"chaos": 1.0}}
        ele_gain_sum = gain_all["cold"] + gain_all["fire"] + gain_all["lightning"]
        gain_all["chaos"] += ele_gain_sum
        gain_all["cold"] = gain_all["fire"] = gain_all["lightning"] = 0.0
        for src_map in gain_from_type.values():
            ele_m = src_map.get("cold", 0.0) + src_map.get("fire", 0.0) + src_map.get("lightning", 0.0)
            if ele_m > 0.0:
                src_map["chaos"] = src_map.get("chaos", 0.0) + ele_m
                src_map["cold"] = src_map["fire"] = src_map["lightning"] = 0.0
    elif stats.avatar_of_fire:
        global_conv = {
            "physical": {"fire": 0.75},
            "cold": {"fire": 0.75},
            "lightning": {"fire": 0.75},
            "chaos": {"fire": 0.75},
        }

    # CRITICAL UNIT CONTRACT: `resolve_damage_pipeline` takes FRACTIONS (0.15 = +15%), NEVER percentage points!
    pipe = mech.resolve_damage_pipeline(
        base_min={"physical": p_lo, "cold": c_lo, "fire": f_lo, "lightning": l_lo, "chaos": ch_lo},
        base_max={"physical": p_hi, "cold": c_hi, "fire": f_hi, "lightning": l_hi, "chaos": ch_hi},
        skill_conv=skill_conv_override,
        global_conv=global_conv or None,
        gain_from_type=gain_from_type,
        gain_from_all=gain_all,
        inc_by_type={k: v / 100.0 for k, v in inc_by_type_pct.items()},
        more_by_type=more_by_type,
        global_inc=global_inc_pct / 100.0,
        global_more=global_more,
        max_more_by_type=max_more_by_type,
        round_endpoints=False,
    )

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
    if stats.avatar_of_fire:
        pre_phys = pre_cold = pre_light = pre_chaos = 0.0

    # Accuracy (with War Banner +50% increased Accuracy!) & Crit (Resolute Technique -> 0 crit)
    eff_acc = stats.accuracy * (1.50 if (war_banner_active and sp.is_attack) else 1.0)
    hit_chance = mech.player_hit_chance(eff_acc, monster.evasion) if sp.is_attack else 1.0
    if stats.resolute_technique:
        crit_exp = mech.CritExpectation(
            effective_crit_chance=0.0, damage_multiplier=1.0, crit_bonus_multiplier=1.0, less_crit_bonus_pct=0
        )
    else:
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

    # Attack / Cast time (War Banner = +25% inc AS, Charge Regulation = +19% additive Skill Speed while Frenzy >= 1)
    inc_speed = (
        (ts.get("attack_speed", 0.0) + gs.get("attack_speed", 0.0)) / 100.0
        + (ts.get("skill_speed", 0.0) + gs.get("inc_skill_speed", 0.0)) / 100.0
        + inc_as_sup
        + (0.25 if war_banner_active and sp.is_attack else 0.0)
        + (0.19 if charge_reg_active and frenzy_charges >= 1 else 0.0)
    )
    if sp.is_channel:
        inc_speed += ts.get("channelling_skill_speed", 0.0) / 100.0
    total_speed_mult = max(0.25, (1.0 + inc_speed) * more_as_sup)

    if sp.attack_time_override_s is not None:
        # Priority-1 `mechanics.py:1758` (e.g. Worldcutter = 2.666s base attack time, NOT weapon APS!)
        atk_time = sp.attack_time_override_s / total_speed_mult
    elif sp.cast_time_s > 0.0 and not sp.is_attack:
        atk_time = sp.cast_time_s / total_speed_mult
    else:
        w_aps = max(0.5, ld.weapon_aps)
        dw_as = 1.0
        if sp.name == "Blade Vortex" and ld.is_dual_wield:
            dw_as = 1.30
        elif sp.name == "Cyclone" and ld.is_dual_wield:
            # Cyclone.txt:53 ("While Dual Wielding, 35% less attack speed and both weapons Hit separately")
            dw_as = 1.0 - float(sp.special_flags.get("dw_less_as", 0.35))
        atk_time = mech.attack_time_s(w_aps, sp.base_as_mult, 0.0, total_speed_mult * dw_as)
        if sp.name == "Blade Plunge" and eq.primed:
            atk_time *= float(sp.special_flags.get("primed_attack_time_mult", 2.0))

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
        is_cost_per_second=sp.is_cost_per_second,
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


def _skill_can_inflict_impale(
    eq: EquippedSkill, stats: ResolvedWeaponSetStats, *, is_empowered: bool
) -> tuple[int, float]:
    """Return ``(new_impale_count, impale_mag_mult)`` for a hit; >0 means hit CANNOT extract Impales!"""
    sp = cat.load_skill_spec(eq.name)
    if sp.special_flags.get("cannot_impale"):
        return 0, 1.0
    sups = [cat.get_support_effect(sn) for sn in eq.supports]
    n_imp = int(sp.special_flags.get("impales_on_hit", 0))
    n_imp += sum(se.impales_on_hit for se in sups)
    n_imp += stats.belmunds_bane_impales
    if stats.empowered_attacks_impale and is_empowered and sp.is_attack:
        n_imp += 1
    mag = 1.0 + float(sp.special_flags.get("more_impale_mag", 0.0))
    return n_imp, mag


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
        return TimelineReport(context=context, duration_s=dur_s), None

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
    archon_eq = _find_skill("Archon of Chayula") if context == "boss" else None
    herald_blood_eq = _find_skill("Herald of Blood")
    herald_chayula_eq = _find_skill("Herald of Chayula")
    herald_ice_eq = _find_skill("Herald of Ice")
    herald_thunder_eq = _find_skill("Herald of Thunder")
    herald_ash_eq = _find_skill("Herald of Ash")
    has_blood_rage = _find_skill("Blood Rage") is not None

    # Find an eligible secondary non-blocked attack (for Meginord Glory building or Impale feeding/extraction)
    other_attacks = [
        s
        for s in state.skills
        if s.enabled
        and ws in s.weapon_sets
        and s is not primary
        and cat.load_skill_spec(s.name).is_attack
        and s.role in ("boss", "clear", "utility", "travel")
    ]
    unblocked_feeder = next(
        (s for s in other_attacks if not any(cat.get_support_effect(sn).requires_glory > 0.0 for sn in s.supports)),
        None,
    )
    # Secondary Impale extractor if primary inherently Impales (e.g., Whirling Blades + Blade Vortex)
    p_base_imp, _ = _skill_can_inflict_impale(primary, stats, is_empowered=False)
    secondary_extractor = (
        next(
            (
                s
                for s in other_attacks
                if _skill_can_inflict_impale(s, stats, is_empowered=False)[0] == 0
                and not any(cat.get_support_effect(sn).cannot_extract_impale for sn in s.supports)
            ),
            None,
        )
        if p_base_imp > 0
        else None
    )

    p_sups = [cat.get_support_effect(sn) for sn in primary.supports]
    has_ice_bite = any(se.ice_bite_extra_cold > 0.0 for se in p_sups)
    ice_bite_val = max((se.ice_bite_extra_cold for se in p_sups), default=0.0)
    meginord_sup = next((se for se in p_sups if se.requires_glory > 0.0), None)
    rageforged_sup = next((se for se in p_sups if se.rageforged_rage_cost > 0.0), None)
    combo_sup = next((se for se in p_sups if se.combo_cost > 0), None)
    imp_blade_sup = next((se for se in p_sups if se.impaling_blade_tier > 0), None)
    sup_rage_on_hit = sum(se.rage_on_melee_hit for se in p_sups)
    cannot_freeze_sup = any(se.cannot_freeze for se in p_sups)

    # Freezing Mark exact gem-level freeze buildup multiplier (`Freezing_Mark.txt`)
    fm_freeze_mult = 1.0
    if freezing_mark_eq is not None:
        fm_row = cat.load_skill_spec("Freezing Mark").row_at(freezing_mark_eq.gem_lv)
        fm_freeze_mult = 1.0 + fm_row.extra_fields.get("freeze_buildup_more_pct", 35.0) / 100.0

    # Herald of Blood bleed magnitude bonus (`Herald_of_Blood.txt`)
    hob_bleed_mag = 1.0
    if herald_blood_eq is not None:
        hob_row = cat.load_skill_spec("Herald of Blood").row_at(herald_blood_eq.gem_lv)
        hob_bleed_mag = 1.0 + hob_row.extra_fields.get("bleed_mag_inc", 26.0) / 100.0

    # CRITICAL UNIT CONTRACT: `LeechSustainLedger` expects FRACTIONAL leech (`0.05` = 5%), NOT `5.0`!
    mana_leech_frac = stats.mana_leech_pct / 100.0
    life_leech_frac = stats.life_leech_pct / 100.0

    tracker = sc.AilmentTracker.for_monster(
        monster,
        freeze_buildup_mult=fm_freeze_mult,
        has_ice_bite2=has_ice_bite,
        bleed_chance=0.25
        if (primary.name in ("Bloodied Blade", "Haemorrhage") or any(se.open_wound_phys_taken_inc > 0 for se in p_sups))
        else 0.0,
        bleed_mag_mult=hob_bleed_mag,
    )
    mana_ledger = sc.LeechSustainLedger(
        pool_max=max(0.0, stats.max_mana),
        flat_regen_s=stats.mana_regen_s,
        leech_pct=mana_leech_frac,
        monster_level=monster.level,
        laviangas_base_mps=stats.loadout.laviangas_spirits_base_mps,
        has_celestial_concoction=stats.has_celestial_concoction,
    )
    life_ledger = sc.LeechSustainLedger(
        pool_max=stats.max_life,
        flat_regen_s=stats.life_regen_s,
        leech_pct=life_leech_frac,
        monster_level=monster.level,
    )
    # Independent chronological `LeechSustainLedger` with ZERO Life Flasks & ZERO enemy-hit Recoup for `self_drain_ok`!
    self_life_ledger = sc.LeechSustainLedger(
        pool_max=stats.max_life,
        flat_regen_s=stats.life_regen_s,
        leech_pct=life_leech_frac,
        monster_level=monster.level,
    )

    # Dynamic combat state
    t = 0.0
    rage = 0.0
    last_rage_gain_t = -10.0  # PoE2 1.0 0.5s Rage gain ICD (`Keywords.txt:555-561`)
    combo_count = 0
    frenzy = 0
    next_charge_reg_consume_t = 10.0
    frenzy_uptime_s = 0.0

    # Impale (strict 20-stack cap!) & Jagged Edge (8.0s shards)
    impale_stacks: deque[float] = deque()
    jagged_shards: deque[float] = deque()
    impales_inflicted = 0
    impales_extracted = 0
    jagged_shard_area = 0.0
    jagged_flat_phys = (3.0, 4.0)
    if jagged_edge_eq is not None:
        je_row = cat.load_skill_spec("Jagged Edge").row_at(jagged_edge_eq.gem_lv)
        jagged_flat_phys = (
            je_row.extra_fields.get("shard_phys_min", 3.0),
            je_row.extra_fields.get("shard_phys_max", 4.0),
        )

    # Separate per-skill Glory pools + 0.5s Glory gain ICD!
    glory_pools: dict[str, float] = {
        "War Banner": 0.0,
        "Sandblast": 0.0,
        "Eclipse": 0.0,
        "Archon of Chayula": 0.0,
        "Meginord": 0.0,
    }
    last_glory_gain_t = -10.0
    cyc_meg_blocked_cycles = 0
    war_banner_until = -1.0
    war_banner_glory_req = 100.0
    if war_banner_eq is not None:
        for sn in war_banner_eq.supports:
            war_banner_glory_req *= cat.get_support_effect(sn).banner_glory_mult
    sandblast_until = -1.0
    next_sandblast_tick_t = 0.0
    archon_until = -1.0
    archon_recover_until = -1.0
    archon_active_s = 0.0
    archon_cast_time_spent_s = 0.0

    # Timers for Warcry / Skewer / Marks / Mana Remnants / Into the Breach / Impaling Blade / Pack kills
    next_warcry_t = 0.0
    empowered_attacks_left = 0
    skewer_weakness_applied = False
    weakness_until = -1.0
    next_fmark_cast_t = 0.0
    fmark_active_on_target_until = -1.0
    freezing_mark_buff_until = -1.0
    freezing_mark_active_s = 0.0
    prev_freeze_count = 0
    next_smark_cast_t = 0.0
    smark_active_on_target_until = -1.0
    next_mana_remnant_t = 0.0
    mana_remnants_expected = 0.0
    next_impaling_blade_t = 0.0

    breach_flames: deque[float] = deque()
    next_breach_spawn_t = 1.21
    breach_pickup_prob = min(1.0, (stats.presence_radius_m / 8.5) ** 2)
    breach_stack_area = 0.0

    # Exact gem-level Berserk rage effect (ordinary quality ONLY: +0.5% per Q; NO Gemling +5 max Rage!)
    berserk_rage_eff = 1.0
    if berserk_eq is not None:
        bz_row = cat.load_skill_spec("Berserk").row_at(berserk_eq.gem_lv)
        bz_base = bz_row.extra_fields.get("rage_effect_pct", 59.0)
        berserk_rage_eff = 1.0 + (bz_base + 0.5 * berserk_eq.quality) / 100.0

    # Exact gem-level Infernal Cry empower fire % (ordinary quality: +0.5% per Q)
    ic_fire_frac = 0.0
    ic_mana = 0.0
    if warcry_eq is not None:
        ic_row = cat.load_skill_spec("Infernal Cry").row_at(warcry_eq.gem_lv)
        ic_fire_frac = (ic_row.extra_fields.get("empower_extra_fire_pct", 49.0) + 0.5 * warcry_eq.quality) / 100.0
        ic_mana = ic_row.mana

    # Track real Ignite instances `(start_t, end_t, ignite_dps)` & Clear/Expedition kill accumulator
    ignite_instances: list[tuple[float, float, float]] = []
    mob_hp_remaining = float(monster.base_life)
    mob_blood_loss_accum = 0.0
    mob_decay_accum = 0.0
    hot_bolts_left = 0

    total_direct_dmg = 0.0
    total_bleed_dmg = 0.0
    total_herald_dmg = 0.0
    war_banner_active_s = 0.0
    first_hit_sample: HitBreakdown | None = None

    def _spend_cost(now_t: float, m_cost: float, l_cost: float) -> None:
        if stats.blood_magic:
            l_cost += m_cost
            m_cost = 0.0
        if m_cost > 0.0:
            mana_ledger.spend(now_t, m_cost)
        if l_cost > 0.0:
            life_ledger.spend(now_t, l_cost)
            self_life_ledger.spend(now_t, l_cost)

    def _advance_ledgers(next_t: float, cur_rage: float) -> None:
        # Update continuous self-drain on `self_life_ledger` (Berserk 0.1%/Rage/s + Blood Rage 2%/s)
        bz_drain = (0.001 * stats.max_life * cur_rage) if berserk_eq is not None else 0.0
        br_drain = (0.02 * stats.max_life) if has_blood_rage else 0.0
        self_life_ledger.drain_s = bz_drain + br_drain
        life_ledger.drain_s = bz_drain + br_drain
        mana_ledger.advance_to(next_t)
        life_ledger.advance_to(next_t)
        self_life_ledger.advance_to(next_t)

    while t < dur_s - 1e-9:
        while jagged_shards and jagged_shards[0] <= t + 1e-9:
            jagged_shards.popleft()
        while breach_flames and breach_flames[0] <= t + 1e-9:
            breach_flames.popleft()
        if into_breach_eq is not None and t >= next_breach_spawn_t - 1e-9:
            breach_flames.append(t + 25.0)
            next_breach_spawn_t = t + 1.21
        if charge_reg_eq is not None and t >= next_charge_reg_consume_t - 1e-9:
            if frenzy > 0:
                frenzy -= 1
            next_charge_reg_consume_t += 10.0

        # Cast Freezing Mark (pays real gem-level mana & 0.50s cast time!)
        if (
            freezing_mark_eq is not None
            and t >= next_fmark_cast_t - 1e-9
            and t >= fmark_active_on_target_until
            and t >= freezing_mark_buff_until
        ):
            fm_sp = cat.load_skill_spec("Freezing Mark")
            fm_row = fm_sp.row_at(freezing_mark_eq.gem_lv)
            dt = min(fm_sp.cast_time_s or 0.50, dur_s - t)
            _spend_cost(t, fm_row.mana, 0.0)
            t += dt
            _advance_ledgers(t, rage)
            fmark_active_on_target_until = t + 8.0
            next_fmark_cast_t = t + max(0.50, fm_sp.cooldown_s)
            continue

        # Cast Sniper's Mark (pays real gem-level mana & 0.50s cast time; Frenzy granted ONLY on actual Crit!)
        if snipers_mark_eq is not None and t >= next_smark_cast_t - 1e-9 and t >= smark_active_on_target_until:
            sm_sp = cat.load_skill_spec("Sniper's Mark")
            sm_row = sm_sp.row_at(snipers_mark_eq.gem_lv)
            dt = min(sm_sp.cast_time_s or 0.50, dur_s - t)
            _spend_cost(t, sm_row.mana, 0.0)
            t += dt
            _advance_ledgers(t, rage)
            smark_active_on_target_until = t + 8.0
            next_smark_cast_t = t + max(6.0, sm_sp.cooldown_s)
            continue

        # Cast Infernal Cry (pays real gem-level mana & 0.80s cast time!)
        if warcry_eq is not None and t >= next_warcry_t - 1e-9 and empowered_attacks_left <= 0:
            dt = min(0.80, dur_s - t)
            _spend_cost(t, ic_mana, 0.0)
            t += dt
            _advance_ledgers(t, rage)
            empowered_attacks_left = 2
            next_warcry_t = t + 8.0
            continue

        # Cast Skewer once per Heavy Stun cycle (`Skewer.txt`: immune to additional Weakness until Heavy Stunned!)
        if skewer_eq is not None and context == "boss" and not skewer_weakness_applied:
            sk_hit = evaluate_skill_hit(stats, skewer_eq, monster, context=context)
            dt = min(max(0.20, sk_hit.attack_time_s), dur_s - t)
            _spend_cost(t, sk_hit.mana_cost, sk_hit.life_cost)
            total_direct_dmg += sk_hit.total_post_mit
            t += dt
            _advance_ledgers(t, rage)
            skewer_weakness_applied = True
            weakness_until = t + 8.0
            continue

        # Activate Archon of Chayula on boss (100 Archon Glory, pays 1.0s cast time, 10s active + 20s recovery)
        if (
            archon_eq is not None
            and context == "boss"
            and glory_pools["Archon of Chayula"] >= 100.0
            and t >= archon_until
            and t >= archon_recover_until
        ):
            dt = min(1.0, dur_s - t)
            archon_cast_time_spent_s += dt
            t += dt
            _advance_ledgers(t, rage)
            glory_pools["Archon of Chayula"] = 0.0
            archon_until = t + 10.0
            archon_recover_until = archon_until + 20.0
            continue

        # Place War Banner (separate War Banner Glory pool, pays 1.0s cast time!)
        if war_banner_eq is not None and glory_pools["War Banner"] >= war_banner_glory_req and t >= war_banner_until:
            dt = min(1.0, dur_s - t)
            t += dt
            _advance_ledgers(t, rage)
            glory_pools["War Banner"] = 0.0
            war_banner_until = t + 10.0
            continue

        # Cast Sandblast (separate Sandblast Glory pool, pays real gem-level mana & 0.75s cast time!)
        if sandblast_eq is not None and glory_pools["Sandblast"] >= 100.0 and t >= sandblast_until:
            sb_sp = cat.load_skill_spec("Sandblast")
            sb_row = sb_sp.row_at(sandblast_eq.gem_lv)
            dt = min(sb_sp.cast_time_s or 0.75, dur_s - t)
            _spend_cost(t, sb_row.mana, 0.0)
            t += dt
            _advance_ledgers(t, rage)
            glory_pools["Sandblast"] = 0.0
            sandblast_until = t + 10.0
            next_sandblast_tick_t = t + 0.15
            continue

        # Determine which attack fires this cycle:
        # 1) Meginord's Pride blocked check (`Meginords_Pride.txt:45-49`): ZERO fallback damage if no other attack!
        active_eq: EquippedSkill | None = primary
        meginord_ready = True
        if meginord_sup is not None:
            if glory_pools["Meginord"] < meginord_sup.requires_glory - 1e-9:
                meginord_ready = False
                cyc_meg_blocked_cycles += 1
                if unblocked_feeder is not None:
                    active_eq = unblocked_feeder
                else:
                    # No eligible unblocked attack on bar -> blocked cycle deals 0 damage, 0 ailments, 0 leech, 0 Glory!
                    dt = min(0.50, dur_s - t)
                    t += dt
                    _advance_ledgers(t, rage)
                    continue
            else:
                glory_pools["Meginord"] -= meginord_sup.requires_glory
        # 2) If primary inherently Impales and we have a non-Impaling secondary extractor + stacked Impales, alternate!
        elif secondary_extractor is not None and len(impale_stacks) >= 2:
            active_eq = secondary_extractor

        assert active_eq is not None
        a_spec = cat.load_skill_spec(active_eq.name)
        a_sups = [cat.get_support_effect(sn) for sn in active_eq.supports]

        rageforged_ok = True
        if active_eq is primary and rageforged_sup is not None:
            if rage < rageforged_sup.rageforged_rage_cost:
                rageforged_ok = False
            else:
                rage -= rageforged_sup.rageforged_rage_cost * (1.0 - rageforged_sup.rageforged_free_chance)

        combo_consumed = False
        if active_eq is primary and combo_sup is not None and combo_count >= combo_sup.combo_cost:
            combo_consumed = True
            combo_count -= combo_sup.combo_cost

        wither_stacks = min(10, int(t // 2.0)) if wither_pres_eq is not None else 0
        archon_on = archon_eq is not None and t < archon_until
        banner_on = t < war_banner_until
        emp_fire = ic_fire_frac if empowered_attacks_left > 0 else 0.0
        if empowered_attacks_left > 0:
            empowered_attacks_left -= 1

        # Freezing Mark (`Freezing_Mark.txt`): activates 10s buff ONLY when Marked enemy is actually Frozen!
        if freezing_mark_eq is not None and tracker.freeze_count > prev_freeze_count:
            prev_freeze_count = tracker.freeze_count
            if t <= fmark_active_on_target_until + 1e-6:
                freezing_mark_buff_until = t + 10.0
                fmark_active_on_target_until = -1.0
        fmark_on = freezing_mark_eq is not None and t < freezing_mark_buff_until
        ib_on = has_ice_bite and (t < tracker.ice_bite_until_t)
        enemy_frz_now = t < tracker.freeze_until_t

        attrition_m = 1.0 + min(0.29, 0.02 * t) if attrition_eq is not None else 1.0
        shock_p, _ = tracker.ailment_probs(t)
        shock_mult = 1.0 + 0.20 * shock_p
        bleed_on = tracker.bleed_prob(t) > 0.10
        eff_purple_stacks = len(breach_flames) * breach_pickup_prob

        hit = evaluate_skill_hit(
            stats,
            active_eq,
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
            jagged_flat_phys=jagged_flat_phys,
            purple_flames=eff_purple_stacks,
            enemy_low_life=(t >= 0.65 * dur_s),
            enemy_bleeding=bleed_on,
            enemy_frozen=enemy_frz_now,
            enemy_maimed=any(se.always_maim for se in a_sups),
            enemy_weakness=(t < weakness_until),
            enemy_shocked_mult=shock_mult,
            moving=(a_spec.name == "Cyclone" or a_spec.is_travel),
            surrounded=(context != "boss"),
            channel_s=min(4.0, t) if a_spec.is_channel else 0.0,
            attrition_more=attrition_m,
            war_banner_active=banner_on,
            meginord_ready=meginord_ready,
            rageforged_has_rage=rageforged_ok,
            combo_consumed=combo_consumed,
        )
        if first_hit_sample is None and active_eq is primary:
            first_hit_sample = hit

        step_dt = max(0.05, hit.attack_time_s)
        dt = min(step_dt, dur_s - t)
        frac = dt / step_dt

        # DW Cyclone hits separately with both weapons (2 hits per cycle at 35% less AS)
        n_hits_this_step = 2 if (a_spec.name == "Cyclone" and stats.loadout.is_dual_wield) else 1
        cycle_dmg = hit.total_post_mit * n_hits_this_step * frac
        if a_spec.name == "Whirling Blades":
            overlap = float(a_spec.special_flags.get("boss_overlap_hits", 2.0)) if context == "boss" else 3.0
            cycle_dmg *= overlap
        elif context != "boss":
            cycle_dmg *= 2.5 if a_spec.is_area else 1.5

        # Priority-1 Impale ordering (`Impale.txt:89-92` / `Impale_kw.txt:137`):
        # Determine whether THIS hit can inflict Impale FIRST! Hits capable of Impaling NEVER extract!
        new_impales, impale_mag = _skill_can_inflict_impale(active_eq, stats, is_empowered=(emp_fire > 0.0))
        cannot_extract = (new_impales > 0) or any(se.cannot_extract_impale for se in a_sups)
        if impale_stacks and not cannot_extract:
            extracted_pre = impale_stacks.popleft()
            phys_dr = mech.enemy_armour_reduction(monster.armour, extracted_pre)
            cycle_dmg += extracted_pre * (1.0 - phys_dr) * hit.hit_chance
            impales_extracted += 1
            if jagged_edge_eq is not None and len(jagged_shards) < 20:
                jagged_shards.append(t + 8.0)

        if new_impales > 0 and hit.pre_phys > 0.0:
            stored = 0.30 * hit.pre_phys * impale_mag
            for _ in range(new_impales):
                if len(impale_stacks) < 20:  # Strict 20-stack Impale cap!
                    impale_stacks.append(stored)
                    impales_inflicted += 1

        # Impaling Blade I/II/III triggered forward sword hit on 5.0s CD
        if imp_blade_sup is not None and active_eq is primary and t >= next_impaling_blade_t - 1e-9:
            ib_ad = 110.0 + (active_eq.gem_lv - 1) * 12.0
            ib_hit = evaluate_skill_hit(stats, active_eq, monster, context=context, ad_pct_override=ib_ad)
            cycle_dmg += ib_hit.total_post_mit
            if imp_blade_sup.impaling_blade_tier >= 2 and ib_hit.pre_phys > 0.0 and len(impale_stacks) < 20:
                impale_stacks.append(0.30 * ib_hit.pre_phys)
                impales_inflicted += 1
            next_impaling_blade_t = t + imp_blade_sup.impaling_blade_cd_s

        # Sandblast 10s disk 0.15s interval ticks (uses Sandblast's own disk AD%!)
        if sandblast_eq is not None and t < sandblast_until:
            sb_ad = float(cat.load_skill_spec("Sandblast").special_flags.get("disk_ad_pct_lv20", 80.0))
            while next_sandblast_tick_t <= t + dt + 1e-9 and next_sandblast_tick_t <= sandblast_until:
                sb_hit = evaluate_skill_hit(stats, sandblast_eq, monster, context=context, ad_pct_override=sb_ad)
                total_direct_dmg += sb_hit.total_post_mit
                next_sandblast_tick_t += 0.15

        total_direct_dmg += cycle_dmg

        # Feed EXACT post-conversion elemental shares into `AilmentTracker`!
        ail_cold = hit.post_cold
        ail_fire = hit.post_fire
        ail_light = hit.post_light
        if stats.threads_of_chaos_element == "cold":
            ail_cold += hit.post_chaos
        elif stats.threads_of_chaos_element == "fire":
            ail_fire += hit.post_chaos
        elif stats.threads_of_chaos_element == "light":
            ail_light += hit.post_chaos

        hflags = sc.HitSourceFlags(can_freeze=not cannot_freeze_sup, source_skill=a_spec.name)
        tracker.on_hit_group(
            t,
            n_hits=n_hits_this_step,
            total_dmg=hit.total_post_mit,
            cold_dmg=ail_cold,
            fire_dmg=ail_fire,
            light_dmg=ail_light,
            phys_pre_mit_dmg=hit.pre_phys,
            flags=hflags,
            p_hit_crit=hit.crit_chance,
            source_skill=a_spec.name,
        )

        # Record real Ignite DoT DPS whenever Fire damage ignites (`mech.IGNITE_BASE_DPS_FRAC` = 0.20 of fire hit/s for 5s)
        if ail_fire > 0.0:
            _, p_ign_now = tracker.ailment_probs(t)
            ign_dps_this = 0.20 * ail_fire * max(0.0, min(1.0, p_ign_now))
            if ign_dps_this > 0.0:
                ignite_instances.append((t, t + 5.0, ign_dps_this))

        # Sniper's Mark: consumes ONLY on actual Crit (`hit.crit_chance > 0`)!
        if snipers_mark_eq is not None and t <= smark_active_on_target_until and hit.crit_chance > 0.0:
            frenzy_gain = 3 if context == "boss" else (2 if context == "expedition" else 1)
            frenzy = min(5, frenzy + round(frenzy_gain * hit.crit_chance))
            smark_active_on_target_until = -1.0

        # Bleed DoT integration over `[t, t + dt]`
        b_dps = tracker.active_bleed_dps(t)
        total_bleed_dmg += b_dps * dt

        # Clear / Expedition Herald explosions driven by ACTUAL monster kills & Priority-1 formulas!
        if context != "boss":
            mob_blood_loss_accum = min(float(monster.base_life), mob_blood_loss_accum + b_dps * dt)
            if herald_chayula_eq is not None:
                hc_row = cat.load_skill_spec("Herald of Chayula").row_at(herald_chayula_eq.gem_lv)
                mob_decay_accum += hc_row.extra_fields.get("decay_per_hit", 108.0) * n_hits_this_step
            mob_hp_remaining -= cycle_dmg + b_dps * dt
            if hot_bolts_left > 0 and herald_thunder_eq is not None:
                ht_row = cat.load_skill_spec("Herald of Thunder").row_at(herald_thunder_eq.gem_lv)
                bolt_ad = ht_row.extra_fields.get("bolt_ad_pct", 122.0)
                b_hit = evaluate_skill_hit(
                    stats,
                    active_eq,
                    monster,
                    context=context,
                    ad_pct_override=bolt_ad,
                    skill_conv_override={"physical": {"lightning": 1.0}},
                )
                total_herald_dmg += b_hit.total_post_mit
                tracker.on_herald_hit(t, "thunder", total_dmg=b_hit.total_post_mit, light_dmg=b_hit.post_light)
                hot_bolts_left -= 1

            if mob_hp_remaining <= 0.0:
                overkill = max(0.0, -mob_hp_remaining)
                # 1. Herald of Blood (`Herald_of_Blood.txt:104-131`): ONLY when enemy has Blood Loss!
                if herald_blood_eq is not None and mob_blood_loss_accum > 0.0:
                    hob_row = cat.load_skill_spec("Herald of Blood").row_at(herald_blood_eq.gem_lv)
                    pmin = hob_row.extra_fields.get("phys_min", 107.0)
                    pmax = hob_row.extra_fields.get("phys_max", 160.0)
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
                    rolled_phys = 0.5 * (pmin + pmax) * h_inc
                    bl_frac = 0.15 + 0.002 * herald_blood_eq.quality  # Ordinary 20Q = 19%
                    unscalable_bl = bl_frac * mob_blood_loss_accum
                    # 1.5m explosion radius hits neighboring pack mobs (~1.0 adjacent target at 1.5m)
                    h_dmg = (
                        rolled_phys * (1.0 - mech.enemy_armour_reduction(monster.armour, rolled_phys)) + unscalable_bl
                    )
                    total_herald_dmg += h_dmg
                    tracker.on_herald_hit(t, "blood", total_dmg=h_dmg, phys_pre_mit_dmg=rolled_phys)

                # 2. Herald of Chayula (`Herald_of_Chayula.txt`, GGPK Skills/other.lua:27599 statSets[2] 14% base crit)
                if herald_chayula_eq is not None and mob_decay_accum > 0.0:
                    hc_inc = (
                        1.0
                        + (
                            stats.tree_stats.get("inc_chaos", 0.0)
                            + stats.tree_stats.get("inc_attack", 0.0)
                            + stats.tree_stats.get("inc_area", 0.0)
                            + stats.tree_stats.get("herald_dmg_inc", 0.0)
                        )
                        / 100.0
                    )
                    hc_crit = min(1.0, 0.14 * (1.0 + stats.tree_stats.get("crit_chance_inc", 0.0) / 100.0))
                    hc_base = mob_decay_accum * hc_inc * (1.0 + hc_crit)
                    hc_dmg = hc_base * max(0.0, 1.0 - monster.chaos_res)
                    total_herald_dmg += hc_dmg

                # 3. Herald of Ice (`Herald_of_Ice.txt`): ONLY on Shattering a Frozen enemy!
                if herald_ice_eq is not None and t < tracker.freeze_until_t:
                    hi_row = cat.load_skill_spec("Herald of Ice").row_at(herald_ice_eq.gem_lv)
                    hi_hit = evaluate_skill_hit(
                        stats,
                        active_eq,
                        monster,
                        context=context,
                        ad_pct_override=hi_row.extra_fields.get("explosion_ad_pct", 286.0),
                        skill_conv_override={"physical": {"cold": 1.0}},
                    )
                    total_herald_dmg += hi_hit.total_post_mit
                    tracker.on_herald_hit(t, "ice", total_dmg=hi_hit.total_post_mit, cold_dmg=hi_hit.post_cold)

                # 4. Herald of Thunder (`Herald_of_Thunder.txt`): ONLY on killing a Shocked enemy!
                if herald_thunder_eq is not None and tracker.ailment_probs(t)[0] > 0.0:
                    ht_row = cat.load_skill_spec("Herald of Thunder").row_at(herald_thunder_eq.gem_lv)
                    hot_bolts_left = round(ht_row.extra_fields.get("bolt_count", 3.0))

                # 5. Herald of Ash (`Herald_of_Ash.txt`): ONLY when Overkill >= 20% of monster max Life!
                if herald_ash_eq is not None and overkill >= 0.20 * float(monster.base_life):
                    ha_row = cat.load_skill_spec("Herald of Ash").row_at(herald_ash_eq.gem_lv)
                    ok_frac = ha_row.extra_fields.get("overkill_pct", 49.0) / 100.0
                    ign_dps_ash = 0.20 * (ok_frac * overkill)
                    ignite_instances.append((t, t + 5.0, ign_dps_ash))

                mob_hp_remaining = float(monster.base_life)
                mob_blood_loss_accum = 0.0
                mob_decay_accum = 0.0

        # Mana Remnants: causal expectation `p_crit * p_ele_ailment` with 2.0s CD!
        if mana_remnants_eq is not None and t >= next_mana_remnant_t - 1e-9:
            p_shk, p_ign = tracker.ailment_probs(t)
            p_chl = 1.0 if t < tracker.chill_until_t else 0.0
            p_frz = 1.0 if t < tracker.freeze_until_t else 0.0
            ele_ail_prob = 1.0 - (1.0 - p_chl) * (1.0 - p_frz) * (1.0 - p_shk) * (1.0 - p_ign)
            p_spawn = ele_ail_prob * hit.crit_chance
            if p_spawn > 0.0:
                mana_remnants_expected += p_spawn
                mana_ledger.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=75.0 * p_spawn)
                next_mana_remnant_t = t + 2.0

        # Spend Mana / Life respecting PER-SECOND channelling cost (`cost_per_s * dt` vs per-hit `cost * frac`)!
        step_m_cost = (hit.mana_cost * dt) if hit.is_cost_per_second else (hit.mana_cost * frac)
        step_l_cost = (hit.life_cost * dt) if hit.is_cost_per_second else (hit.life_cost * frac)
        _spend_cost(t, step_m_cost, step_l_cost)

        # Record real Leech on Mana, Life, and independent `self_life_ledger`!
        mana_ledger.on_hit(t, total_hit=hit.total_post_mit, eligible_hit=hit.post_phys)
        life_ledger.on_hit(t, total_hit=hit.total_post_mit, eligible_hit=hit.post_phys)
        self_life_ledger.on_hit(t, total_hit=hit.total_post_mit, eligible_hit=hit.post_phys)

        # Resource updates with strict 0.5s Rage ICD and 0.5s Glory ICD into SEPARATE per-skill Glory pools!
        if a_spec.is_melee and t - last_rage_gain_t >= 0.5 - 1e-9:
            rage = min(float(stats.max_rage), rage + stats.rage_on_melee_hit + sup_rage_on_hit)
            last_rage_gain_t = t
        if a_spec.is_melee:
            combo_count = min(20, combo_count + n_hits_this_step)
        if t - last_glory_gain_t >= 0.5 - 1e-9:
            g_gain = 10.0 if context == "boss" else 15.0
            if war_banner_eq is not None:
                glory_pools["War Banner"] = min(100.0, glory_pools["War Banner"] + g_gain)
            if sandblast_eq is not None:
                glory_pools["Sandblast"] = min(100.0, glory_pools["Sandblast"] + g_gain)
            if meginord_sup is not None:
                glory_pools["Meginord"] = min(100.0, glory_pools["Meginord"] + g_gain)
            if (
                archon_eq is not None
                and context == "boss"
                and hit.post_chaos > 0.0
                and not archon_on
                and t >= archon_recover_until
            ):
                glory_pools["Archon of Chayula"] = min(100.0, glory_pools["Archon of Chayula"] + 20.0)
            last_glory_gain_t = t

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
        _advance_ledgers(t, rage)

    # Exact Ailment uptimes directly from `AilmentTracker`'s rolling windows & queues!
    freeze_u = tracker._integrate_windows_union(tracker.freeze_windows, 0.0, dur_s) / dur_s
    chill_u = tracker._integrate_windows_union(tracker.chill_windows, 0.0, dur_s) / dur_s
    shock_u = tracker._integrate_queue(tracker.shock_events, 8.0, 0.0, dur_s) / dur_s
    ignite_u = tracker._integrate_queue(tracker.ignite_events, 5.0, 0.0, dur_s) / dur_s

    # Exact Ignite DoT integration (`core.mechanics.ignite_damage_over_interval`)!
    # `ignite_damage_over_interval` takes `(end_t, dps)` over `[start, end]` — integrate piecewise over intervals!
    total_ignite_dmg = 0.0
    if ignite_instances:
        pts = sorted(
            {
                0.0,
                dur_s,
                *(max(0.0, min(dur_s, a)) for a, _, _ in ignite_instances),
                *(max(0.0, min(dur_s, b)) for _, b, _ in ignite_instances),
            }
        )
        for i in range(len(pts) - 1):
            u, v = pts[i], pts[i + 1]
            if v - u <= 1e-9:
                continue
            mid = 0.5 * (u + v)
            best_dps = 0.0
            for a, b, d_val in ignite_instances:
                if a <= mid < b and d_val > best_dps:
                    best_dps = d_val
            total_ignite_dmg += best_dps * (v - u)

    total_dot_dmg = total_bleed_dmg + total_ignite_dmg
    mana_rep = mana_ledger.report(min_pool_pct_gate=0.0, allow_oom=False)
    life_rep = life_ledger.report(min_pool_pct_gate=0.0, allow_oom=False)
    self_rep = self_life_ledger.report(min_pool_pct_gate=0.05, allow_oom=False)
    mana_ok = True if stats.blood_magic else mana_rep.is_sustainable
    self_drain_ok = bool(self_rep.is_sustainable and self_rep.min_pct_exact >= 0.05)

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
        freeze_uptime=freeze_u,
        chill_uptime=chill_u,
        shock_uptime=shock_u,
        ignite_uptime=ignite_u,
        freezing_mark_uptime=freezing_mark_active_s / dur_s,
        mana_remnants_spawned=round(mana_remnants_expected),
        archon_uptime=archon_active_s / dur_s,
        archon_cast_time_spent_s=archon_cast_time_spent_s,
        glory_uptime=war_banner_active_s / dur_s,
        cyc_meg_blocked_cycles=cyc_meg_blocked_cycles,
        mana_ok=mana_ok,
        life_ok=life_rep.is_sustainable,
        self_drain_ok=self_drain_ok,
        min_self_life_pct=self_rep.min_pct_exact,
        purple_flame_stacks=breach_stack_area / dur_s,
        charge_reg_frenzy_uptime=frenzy_uptime_s / dur_s,
        mana_report=mana_rep,
        life_report=life_rep,
        self_life_report=self_rep,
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
        protect_me_from_harm=False,
        chaos_inoculation=stats.chaos_inoculation,
        mind_over_matter_pct=100.0 if stats.mind_over_matter else 0.0,
        available_mana=stats.max_mana if stats.mind_over_matter else 0.0,
        campaign_choices=cc,
        monster_level=82 if not state.stage.is_campaign else state.stage.char_lv,
        monster_profile="pinnacle" if not state.stage.is_campaign else "standard_boss",
    )


def _compute_spirit_for_ws(state: BuildState, ws_stats: ResolvedWeaponSetStats) -> sc.SpiritLedger:
    """Compute Spirit reservation ledger strictly for ``ws_stats.weapon_set``."""
    ws = ws_stats.weapon_set
    act_n = state.stage.act_num
    camp_spirit = 100 if act_n is None else (30 if act_n <= 2 else (60 if act_n <= 4 else 100))
    ps_skills: list[sc.PersistentSpiritSkill] = []
    for eq in state.skills:
        if not eq.enabled or ws not in eq.weapon_sets:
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
                    inc_eff=ws_stats.tree_stats.get("spirit_res_eff", 0.0),
                )
            )
    return sc.compute_spirit_ledger(
        ps_skills,
        campaign_spirit=camp_spirit,
        equipment_flat_spirit=ws_stats.loadout.equipment_spirit + ws_stats.loadout.stripped_equipment_spirit,
        lead_me_through_grace=ws_stats.lead_me_through_grace,
        body_local_evasion=ws_stats.loadout.body_local_evasion,
        body_local_es=ws_stats.loadout.body_local_es,
    )


def _validate_tree_connectivity_and_budget(state: BuildState, violations: list[str]) -> None:
    """Validate passive budget (``<= stage.passive_budget``) and graph connectivity from ``spec.tree_root``."""
    shared = {str(n) for n in state.shared_nodes}
    ws1 = {str(n) for n in state.ws1_nodes}
    ws2 = {str(n) for n in state.ws2_nodes}
    ws3 = {str(n) for n in state.ws3_nodes}
    total_pts = len(shared) + max(len(ws1), len(ws2), len(ws3))
    if total_pts > state.stage.passive_budget:
        violations.append(f"Passive points {total_pts} > {state.stage.name} budget {state.stage.passive_budget}")

    if not (shared or ws1 or ws2 or ws3):
        return
    graph = tg.TreeGraph(
        class_name=state.spec.class_name,
        ascendancy_id=state.ascendancy_id,
        roots=[state.spec.tree_root],
    )
    for label, ws_set in (("WS1", shared | ws1), ("WS2", shared | ws2)):
        if not ws_set:
            continue
        # BFS from `tree_root` over allocated nodes (excluding jewel-disconnected nodes)
        visited: set[str] = {str(state.spec.tree_root)}
        q: deque[str] = deque([str(state.spec.tree_root)])
        while q:
            cur = q.popleft()
            for nb in graph.adj.get(cur, ()):
                if nb in ws_set and nb not in visited:
                    visited.add(nb)
                    q.append(nb)
        unreached = ws_set - visited
        if unreached:
            violations.append(
                f"{label} passive tree disconnected from root {state.spec.tree_root}: {len(unreached)} nodes"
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
    spirit_ws1 = _compute_spirit_for_ws(state, ws1)
    spirit_ws2 = _compute_spirit_for_ws(state, ws2)
    spirit_ws3 = _compute_spirit_for_ws(state, ws3) if ws3 is not None else None

    violations: list[str] = []

    # 1. BuildSpec constraints: allowed ascendancy, allowed weapon classes, tree budget & connectivity
    if state.ascendancy_id and state.ascendancy_id not in state.spec.allowed_ascendancies:
        violations.append(
            f"Ascendancy {state.ascendancy_id!r} not in allowed {state.spec.allowed_ascendancies} for {state.spec.build_id}"
        )
    allowed_weaps = set(state.spec.allowed_weapon_classes)
    for sl, it in state.items.items():
        bdef = cat.get_base_def(it.base_name)
        if bdef.item_class in im.WEAPON_CLASSES and bdef.item_class not in allowed_weaps:
            violations.append(
                f"{sl} ({it.base_name}, {bdef.item_class}) disallowed by {state.spec.build_id} allowed_weapon_classes {state.spec.allowed_weapon_classes}"
            )
    _validate_tree_connectivity_and_budget(state, violations)

    # 2. Banned play-feel keystones (`core.scoring`)
    all_alloc = set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes) | set(state.ws3_nodes)
    banned = scoring.find_banned_playfeel_keystones(all_alloc)
    if banned:
        violations.append(f"Banned play-feel keystones allocated: {banned}")

    # 3. Skill Gem Slots (9 base + Unset Rings)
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

    # 4. Per-WS Spirit legality (WS1, WS2, WS3 checked independently!)
    for label, sp_led in (("WS1", spirit_ws1), ("WS2", spirit_ws2), ("WS3", spirit_ws3)):
        if sp_led is not None and not sp_led.is_legal:
            violations.append(
                f"{label} Spirit over-reserved: {sp_led.total_reserved:.0f} > {sp_led.total_capacity:.0f}"
            )

    # 5. Support & skill weapon-class legality
    bar_errors = gm.validate_skill_bar_legality(
        bar_entries,
        char_lv=state.stage.char_lv,
        max_supports_per_host=max(0, state.stage.max_links - 1),
        max_skill_slots=max_slots,
        check_poe2db_compatibility=True,
    )
    violations.extend(bar_errors)
    ws_map = {1: ws1, 2: ws2, 3: ws3}
    for eq in state.skills:
        if not eq.enabled:
            continue
        sp = cat.load_skill_spec(eq.name)
        if sp.weapon_classes_required:
            for ws_id in eq.weapon_sets:
                wst = ws_map.get(ws_id)
                if (
                    wst is not None
                    and wst.weapon_classes
                    and not cat.weapon_reqs_compatible(sp.weapon_classes_required, wst.weapon_classes)
                ):
                    violations.append(
                        f"{eq.name} on WS{ws_id} requires {sp.weapon_classes_required}, equipped {wst.weapon_classes}"
                    )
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

    # 6. Attributes on Set I & Set II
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

    # 7. Rare item roll policy, campaign ilvl caps, & stage unique budget cap
    prices = cat.load_unique_market_prices()
    unique_spend_div = 0.0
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
        elif it.rarity == "Unique" and it.name in prices:
            unique_spend_div += prices[it.name]
    if state.stage.budget_cap_div is not None and unique_spend_div > state.stage.budget_cap_div + 1e-6:
        violations.append(
            f"Unique spend {unique_spend_div:.2f} Div > {state.stage.name} budget cap {state.stage.budget_cap_div:.2f} Div"
        )

    # 8. Sustain & self-drain gates across Boss, Clear, and Expedition
    if not boss_rep.mana_ok:
        violations.append("Boss mana unsustainable")
    if not clear_rep.mana_ok:
        violations.append("Clear mana unsustainable")
    if not exp_rep.mana_ok:
        violations.append("Expedition mana unsustainable")
    if not boss_rep.self_drain_ok:
        violations.append(f"Boss self-life drain unsustainable (min_self_life_pct={boss_rep.min_self_life_pct:.2%})")
    if not clear_rep.self_drain_ok:
        violations.append(f"Clear self-life drain unsustainable (min_self_life_pct={clear_rep.min_self_life_pct:.2%})")

    # 9. Late/Chase 75% Ele Res & PoB2 EHP floors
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

    # 10. Objective computation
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
        spirit_ledger=spirit_ws1,
        spirit_ws2=spirit_ws2,
        spirit_ws3=spirit_ws3,
        skill_slots_used=slots_used,
        skill_slots_max=max_slots,
        pob_ehp_est=pob_ehp_est,
        objective=obj,
        boss_hit_sample=boss_hit,
        clear_hit_sample=clear_hit,
    )
