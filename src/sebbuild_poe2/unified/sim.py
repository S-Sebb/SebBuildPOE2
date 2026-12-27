"""Unified Priority-1 PoE2 1.0+ character resolver, hit evaluator, and chronological combat simulator.

ONE single engine shared by ALL builds across ALL 10 stages (Acts 1–6 campaign and Endgame):
- Direct reuse of ``core.item_model.aggregate_loadout(..., bases=...)`` (zero global ``im.BASES`` mutation).
- Strict canonical gear stat key mapping (``GEAR_STAT_KEY_MAP``) covering every ``parse_mod_line`` key.
- Strict Weapon Set I / II / III passive, mastery, item, and Spirit isolation (plus WS3 ``Engage``).
- Data-driven ``SkillSpec`` properties (zero scattered skill-name branches) & fast hit-memo caching.
- Independent chronological ``self_life_ledger`` (zero Life Flask, zero enemy-hit Recoup) for ``self_drain_ok``.
"""

from __future__ import annotations

import functools
import itertools
import math
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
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

KS_CHAOS_INOCULATION = "56349"
KS_BLOOD_MAGIC = "51749"
KS_MIND_OVER_MATTER = "45918"
KS_ELDRITCH_BATTERY = "57513"
KS_RESOLUTE_TECHNIQUE = "44017"
KS_AVATAR_OF_FIRE = "18684"
KS_IRON_REFLEXES = "28492"
KS_GIANTS_BLOOD = "32349"

_TWO_HAND_WEAPON_CLASSES: frozenset[str] = frozenset(
    {"Two Hand Swords", "Two Hand Axes", "Two Hand Maces", "Quarterstaves", "Bows", "Crossbows", "Staves"}
)


def _toks(raw: str) -> list[str]:
    return raw.split()


_ID_KEYS_RAW = (
    "str dex int all_attr pct_attr life_flat life_pct mana_flat mana_pct armour_flat armour_pct evasion_flat "
    "evasion_pct es_flat es_pct inc_block armour_to_ele armour_to_fire phys_taken_as_fire phys_dr_pct "
    "life_as_extra_es_pct fire_res cold_res light_res chaos_res all_ele_res max_fire_res max_cold_res "
    "max_light_res max_chaos_res acc_flat acc_pct attack_speed skill_speed crit_chance_inc crit_dmg_bonus "
    "move_speed inc_aoe inc_generic_dmg inc_attack inc_melee inc_phys inc_chaos inc_bleed_mag cdr "
    "inc_mana_leeched melee_gem_lv all_gem_lv corrupted_gem_lv life_regen_flat mana_regen_pct phys_life_leech "
    "phys_mana_leech inc_life_leeched life_leech_speed_pct inc_life_regen_rate less_life_regen_rate_pct "
    "inc_es_recovery_rate cost_efficiency rage_on_hit rage_on_melee_hit max_rage spirit extra_skill_slots "
    "laviangas_base_mps ele_to_chaos_100 belmunds_bane_impales greentusk_parry_engage es_degen_pct_per_sec soul_tether"
)
_ALIAS_KEYS_RAW = (
    "flat_life:life_flat life:life_flat inc_life:life_pct flat_mana:mana_flat mana:mana_flat inc_mana:mana_pct "
    "global_flat_ar:armour_flat global_flat_armour:armour_flat inc_armour:armour_pct global_flat_ev:evasion_flat "
    "evasion:evasion_flat inc_evasion:evasion_pct global_flat_es:es_flat inc_es:es_pct "
    "ev_to_deflection_pct:ev_to_deflect deflection_dmg_prevented_pct:deflect_prevent_pct "
    "phys_taken_as_fire_pct:phys_taken_as_fire dmg_taken_from_mana_before_life_pct:mom_pct flat_acc:acc_flat "
    "global_flat_acc:acc_flat accuracy:acc_flat inc_acc:acc_pct inc_as:attack_speed inc_skill_speed:skill_speed "
    "inc_crit:crit_chance_inc inc_crit_dmg:crit_dmg_bonus crit_mult_flat:crit_dmg_bonus inc_ms:move_speed "
    "inc_dmg:inc_generic_dmg inc_atk_dmg:inc_attack inc_ele_attack_dmg:inc_ele_attack "
    "inc_empowered_dmg:inc_empowered inc_attack_dmg_surrounded:inc_atk_while_surrounded "
    "inc_dmg_vs_rare_unique:dmg_vs_rare_unique gain_extra_fire_pct:extra_fire gain_extra_cold_pct:extra_cold "
    "gain_extra_lightning_pct:extra_light gain_extra_chaos_pct:extra_chaos "
    "extra_fire_all:extra_fire extra_cold_all:extra_cold extra_light_all:extra_light extra_chaos_all:extra_chaos "
    "life_leech:phys_life_leech "
    "mana_leech:phys_mana_leech cost_eff:cost_efficiency mana_cost_efficiency:mana_cost_eff "
    "life_cost_efficiency:life_cost_eff all_skill_lv:all_gem_lv"
)
_IGN_KEYS_RAW = (
    "augment_socket_override blood_magic blood_price_pct boss_life_reserved_pct boss_soul_eater "
    "cannot_be_blinded cannot_be_light_stunned_deflected cc_ambush corrupted_gem_mana_to_life_pct "
    "crit_ignores_ele_res fidelio_curtain_call flask_reduced_amount_pct full_mana_threshold_pct "
    "glancing_blows glory_max_rage inc_crit_dmg_power_charge_recent inc_deflection_while_moving "
    "inc_life_regen_per_soul inc_skill_speed_full_mana inevitable_attack_crits infinite_shades "
    "instant_flask_recovery_pct instant_life_flask instant_max_rage_chance_pct item_rarity "
    "kalandras_touch laviangas_spirits life_degen_per_sec_with_soul life_flask_overflow "
    "life_regen_overflow life_regen_to_es lose_all_power_charges_at_max lose_all_rage_at_max "
    "lunaris_ambush max_darkness melee_strike_range_pct no_attr_requirements no_phys_dmg "
    "only_soul_cores phys_blood_loss_pct power_charge_remnant_chance_pct random_charge_on_max_rage_cd "
    "soul_core_effect_pct soul_eater sulphur_consecrated_ground surrounded_fewer_enemies "
    "tailwind_on_stealth vaal_pact"
)

GEAR_STAT_KEY_MAP: Mapping[str, str | None] = {
    **{k: k for k in _toks(_ID_KEYS_RAW)},
    **dict(pair.split(":") for pair in _toks(_ALIAS_KEYS_RAW)),
    **dict.fromkeys(_toks(_IGN_KEYS_RAW), None),
}

__all__ = [
    "GEAR_STAT_KEY_MAP",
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
    weapon_set: int
    strength: int
    dexterity: int
    intelligence: int
    max_life: float
    max_mana: float
    max_es: float
    armour: float
    evasion_base: float
    evasion_pre_pmfh: float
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
    gear_stats: dict[str, float]
    weapon_classes: tuple[str, ...]
    tree_stats: dict[str, float]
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
    greentusk_parry_engage: bool = False
    chaos_inoculation: bool = False
    blood_magic: bool = False
    mind_over_matter: bool = False
    eldritch_battery: bool = False
    resolute_technique: bool = False
    avatar_of_fire: bool = False
    iron_reflexes: bool = False
    giants_blood: bool = False
    max_rage: int = 30
    rage_on_melee_hit: int = 0
    presence_radius_m: float = 4.0
    active_nodes: frozenset[str] = frozenset()


@dataclass(frozen=True)
class HitBreakdown:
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
    combo_blocked_cycles: int = 0
    max_rage_reached: float = 0.0
    ws3_engage_parried: bool = False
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
# 2. Character Stat Resolver (Reusing `core.item_model.aggregate_loadout`)
# ===========================================================================


def _normalize_gear_global_stats(raw_gstats: Mapping[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in raw_gstats.items():
        if not k.startswith("glob_") and (canon := GEAR_STAT_KEY_MAP.get(k, k)) is not None:
            out[canon] = out.get(canon, 0.0) + float(v)
    return out


def _active_items_for_ws(items: Mapping[str, im.LiteralItem], weapon_set: int) -> list[im.LiteralItem]:
    mh, oh = f"Weapon{weapon_set}", f"Offhand{weapon_set}"
    eff = (mh, oh) if (mh in items or oh in items) else ("Weapon1", "Offhand1")
    w_slots = {"Weapon1", "Offhand1", "Weapon2", "Offhand2", "Weapon3", "Offhand3"}
    return [it for sl, it in items.items() if sl not in w_slots or sl in eff]


_WEAPON_TAG_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dagger", ("dagger",)),
    ("two hand sword", ("sword", "two_hand", "two_hand_sword")),
    ("one hand sword", ("sword", "one_hand", "one_hand_sword")),
    ("quartersta", ("quarterstaff",)),
    ("crossbow", ("crossbow",)),
    ("spear", ("spear",)),
    ("mace", ("mace",)),
    ("axe", ("axe",)),
    ("claw", ("claw",)),
    ("flail", ("flail",)),
)
_ALWAYS_TRUE_PROFILE_FLAGS = _toks(
    "uses_attacks uses_aoe uses_strikes uses_rage uses_bleed uses_impale uses_freeze_chill "
    "uses_shock uses_ignite uses_glory uses_darkness uses_armour uses_evasion uses_es "
    "uses_shades uses_stealth uses_ambush uses_empowered uses_frenzy_charges "
    "uses_power_charges uses_endurance_charges uses_wither uses_remnants uses_archon uses_deflection"
)


def _build_archetype_profile(spec: BuildSpec, skills: tuple[EquippedSkill, ...]) -> tp.BuildArchetypeProfile:
    wtypes: set[str] = {"melee"}
    for wc in spec.allowed_weapon_classes:
        low = wc.lower()
        for needle, tags in _WEAPON_TAG_RULES:
            if needle in low:
                wtypes.update(tags)
        if "bow" in low and "crossbow" not in low:
            wtypes.add("bow")
    en = [cat.load_skill_spec(eq.name) for eq in skills if eq.enabled]
    return tp.BuildArchetypeProfile(
        name=spec.build_id,
        weapon_types=frozenset(wtypes),
        uses_spells=any(s.is_spell for s in en),
        uses_projectiles=any(s.is_projectile for s in en),
        uses_warcry=any(s.is_warcry for s in en),
        uses_marks=any(s.is_mark for s in en),
        uses_banners=any(s.is_banner for s in en),
        uses_heralds=any(s.is_herald for s in en),
        uses_channelling=any(s.is_channel for s in en),
        **dict.fromkeys(_ALWAYS_TRUE_PROFILE_FLAGS, True),
    )


@functools.lru_cache(maxsize=64)
def _cached_profile_node_table(
    profile: tp.BuildArchetypeProfile, class_name: str = "", tree_root: str = ""
) -> dict[str, tuple[bool, tuple[tuple[str, float], ...]]]:
    return {}


@functools.lru_cache(maxsize=65536)
def _cached_node_delta(
    nid: str, profile: tp.BuildArchetypeProfile, class_name: str = "", tree_root: str = ""
) -> tuple[bool, tuple[tuple[str, float], ...]]:
    nd = _cached_tree_graph(class_name, "", tree_root).eff_nodes.get(nid) if (class_name and tree_root) else None
    nd = tg.load_raw_tree()["nodes"].get(nid) if nd is None else nd
    if nd is None:
        return (False, ())
    pns = tp.parse_single_node(nid, nd, profile)
    if pns.is_travel:
        return (True, ())
    d: dict[str, float] = {}
    psb.project_parsed_node_buckets(pns, d, allowed_downsides=frozenset() if nid == NODE_PROTECT_ME_FROM_HARM else None)
    for fk, fv in pns.flat_stats.items():
        if not fk.startswith("downside_") and fk not in d:
            d[fk] = float(fv)
    return (False, tuple(d.items()))


def _aggregate_ws_tree_stats(
    state: BuildState, ws_nodes_all: list[str], profile: tp.BuildArchetypeProfile
) -> dict[str, float]:
    cls_n, t_root = state.spec.class_name, state.spec.tree_root
    node_tbl = _cached_profile_node_table(profile, cls_n, t_root)

    def _entry(sid: str) -> tuple[bool, tuple[tuple[str, float], ...]]:
        if (e := node_tbl.get(sid)) is None:
            e = _cached_node_delta(sid, profile, cls_n, t_root)
            node_tbl[sid] = e
        return e

    totals: dict[str, float] = {}
    seen: set[str] = set()
    for nid in ws_nodes_all:
        sid = str(nid)
        if sid in seen:
            continue
        seen.add(sid)
        is_tr, pairs = _entry(sid)
        if is_tr:
            ap = str(state.travel_map.get(sid, "dex")).lower()
            if ap in ("str", "dex", "int"):
                totals[ap] = totals.get(ap, 0.0) + 5.0
        else:
            for k, v in pairs:
                totals[k] = totals.get(k, 0.0) + v

    if state.anoint_node and str(state.anoint_node) not in seen:
        for k, v in _entry(str(state.anoint_node))[1]:
            totals[k] = totals.get(k, 0.0) + v

    if not state.jewels:
        return totals

    needs_nd = any(isinstance(jw, (je.TimeLostJewel, je.MegalomaniacJewel)) for jw in state.jewels.values())
    nd_map = {sid: dict(_entry(sid)[1]) for sid in seen} if needs_nd else {}
    if needs_nd and state.anoint_node and str(state.anoint_node) not in nd_map:
        nd_map[str(state.anoint_node)] = dict(_entry(str(state.anoint_node))[1])
    geom = je.get_default_geometry()
    nd_fn = lambda n_: nd_map.get(str(n_), {})
    for jw in state.jewels.values():
        if isinstance(jw, je.PrismOfBeliefJewel):
            pk = f"prism_lv:{jw.skill_name}"
            totals[pk] = totals.get(pk, 0.0) + float(jw.level_bonus)
            continue
        if isinstance(jw, je.StandardRareJewel):
            raw_j: Mapping[str, float] = {}
            tmp: dict[str, float] = {}
            for m in jw.mods:
                ck = je.canonical_rare_jewel_stat_key(m.stat_key)
                tmp[ck] = tmp.get(ck, 0.0) + float(m.value)
            raw_j = tmp
        elif isinstance(jw, je.HeartOfTheWellJewel):
            raw_j = je.evaluate_heart_of_the_well(jw)
        elif isinstance(jw, je.AgainstTheDarknessJewel):
            raw_j = je.evaluate_against_the_darkness(jw, seen, geom, ascendancy_id=state.ascendancy_id).stat_totals
        elif isinstance(jw, je.TimeLostJewel):
            raw_j = je.evaluate_time_lost_effects(
                jw, seen, geom, nd_fn, ascendancy_id=state.ascendancy_id
            ).total_stat_deltas
        elif isinstance(jw, je.MegalomaniacJewel):
            raw_j = je.evaluate_megalomaniac(
                jw, seen, geom, amulet_anoint=state.anoint_node, node_stat_fn=nd_fn
            ).stat_totals
        else:
            raw_j = {}
        for jk, jv in _normalize_gear_global_stats(raw_j).items():
            totals[jk] = totals.get(jk, 0.0) + float(jv)
    return totals


def _collect_persistent_spirit_support_bonuses(skills: tuple[EquippedSkill, ...], weapon_set: int) -> dict[str, float]:
    bonuses = dict.fromkeys(
        ("mana_regen_inc_pct", "life_regen_pct_s", "life_on_kill_pct", "life_flask_rec_inc_pct", "accuracy_inc_pct"),
        0.0,
    )
    applied: set[str] = set()
    for eq in skills:
        if eq.enabled and weapon_set in eq.weapon_sets and cat.load_skill_spec(eq.name).is_persistent:
            for sname in eq.supports:
                if (eff := mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS.get(sname)) and sname not in applied:
                    applied.add(sname)
                    for k, v in eff.items():
                        if k in bonuses:
                            bonuses[k] += float(v)
    return bonuses


@functools.lru_cache(maxsize=1)
def _cached_class_base_attrs() -> dict[str, tuple[int, int, int]]:
    return psb.build_class_base_attrs(tg.load_raw_tree())


_LOADOUT_CACHE: dict[tuple[Any, ...], im.LoadoutAggregation] = {}


def _item_cache_sig(it: im.LiteralItem) -> tuple[Any, ...]:
    affs = tuple((a.table, a.mod_name, a.affix_tier, tuple(a.values)) for a in it.affixes)
    imp = tuple(it.implicit_lines_override) if it.implicit_lines_override is not None else None
    h = (it.slot, it.rarity, it.name, it.base_name, it.ilvl, it.quality)
    return (*h, affs, tuple(it.unique_lines), tuple(it.augments), it.anoint_node, imp)


def _cached_aggregate_loadout(
    active_items: list[im.LiteralItem], weapon_set: int, lmtg: bool, gb: bool, w_attr_red: float
) -> im.LoadoutAggregation:
    key = (tuple(_item_cache_sig(it) for it in active_items), weapon_set, lmtg, gb, w_attr_red)
    if (hit := _LOADOUT_CACHE.get(key)) is not None:
        return hit
    res = im.aggregate_loadout(
        active_items,
        weapon_set=weapon_set,
        lead_me_through_grace=lmtg,
        giants_blood=gb,
        weapon_attr_red_pct=w_attr_red,
        bases=cat.all_base_items(),
    )
    if len(_LOADOUT_CACHE) >= 2048:
        _LOADOUT_CACHE.clear()
    _LOADOUT_CACHE[key] = res
    return res


def resolve_character_stats(state: BuildState, weapon_set: Literal[1, 2, 3] = 1) -> ResolvedWeaponSetStats:
    """Resolve exact character stats for ``weapon_set`` with strict WS1/WS2/WS3 isolation and all Keystones."""
    base_str, base_dex, base_int = _cached_class_base_attrs()[state.spec.class_name]
    ws_spec = (state.ws1_nodes, state.ws2_nodes, state.ws3_nodes)[weapon_set - 1]
    ws_m = state.asc_choices.get(f"ws{weapon_set}_mastery")
    active_list = [str(n) for n in (*state.shared_nodes, *ws_spec, *state.disconnected_nodes, *state.asc_nodes)]
    if ws_m:
        active_list.append(str(ws_m))
    active = frozenset(active_list)
    ts = _aggregate_ws_tree_stats(state, active_list, _build_archetype_profile(state.spec, state.skills))

    lmtg, pmfh = NODE_LEAD_ME_THROUGH_GRACE in active, NODE_PROTECT_ME_FROM_HARM in active
    has_mm, cg, ld_n = NODE_MANIFOLD_MASTER in active, NODE_CHAYULAS_GIFT in active, NODE_LUCID_DREAMING in active
    ci, bm = KS_CHAOS_INOCULATION in active, KS_BLOOD_MAGIC in active
    mom, eb = KS_MIND_OVER_MATTER in active, KS_ELDRITCH_BATTERY in active
    rt, aof = KS_RESOLUTE_TECHNIQUE in active, KS_AVATAR_OF_FIRE in active
    ir, gb = KS_IRON_REFLEXES in active, KS_GIANTS_BLOOD in active

    active_items = _active_items_for_ws(state.items, weapon_set)
    ub = cat.all_base_items()
    loadout = _cached_aggregate_loadout(active_items, weapon_set, lmtg, gb, 20.0 if has_mm else 0.0)
    weap_classes = tuple(
        ub[it.base_name].item_class for it in active_items if ub[it.base_name].item_class in im.WEAPON_CLASSES
    )
    bm = bm or loadout.blood_magic
    gs = _normalize_gear_global_stats(loadout.global_stats)

    def _s(k: str) -> float:
        return ts.get(k, 0.0) + gs.get(k, 0.0)

    act_n = state.stage.act_num
    cc = cc_mod.normalize_campaign_choices(state.campaign_choices)
    _, crw = sc.campaign_ledger(state.stage.char_lv, choices=cc)
    t_str, t_dex, t_int = cc_mod.campaign_tattoo_attribute_bonuses(cc, stage_num=act_n)
    c_life = crw.flat_life if (act_n is None or act_n >= 1) else 0
    c_ilife = crw.inc_life_pct if (act_n is None or act_n >= 3) else 0
    c_imana = crw.inc_mana_pct if (act_n is None or act_n >= 3) else 0
    c_mreg = crw.inc_mana_regen_pct if (act_n is None or act_n >= 3) else 0
    inc_def = (crw.inc_global_defences_pct if (act_n is None or act_n >= 4) else 0) / 100.0

    pct_a, all_a = _s("pct_attr") / 100.0, gs.get("all_attr", 0.0)
    tot_str = math.floor((base_str + t_str + _s("str") + all_a) * (1.0 + pct_a + ts.get("pct_str", 0.0) / 100.0))
    tot_dex = math.floor((base_dex + t_dex + _s("dex") + all_a) * (1.0 + pct_a + ts.get("pct_dex", 0.0) / 100.0))
    tot_int = math.floor((base_int + t_int + _s("int") + all_a) * (1.0 + pct_a + ts.get("pct_int", 0.0) / 100.0))

    bstats = mech.base_stats(state.stage.char_lv, tot_str, tot_dex, tot_int)
    ps_bon = _collect_persistent_spirit_support_bonuses(state.skills, weapon_set)

    flat_life = bstats.life - (float(tot_str) if gb else 0.0) + c_life + _s("life_flat")
    max_life = 1.0 if ci else max(1.0, flat_life * (1.0 + (c_ilife + _s("life_pct")) / 100.0))
    max_es = (loadout.gear_local_es + _s("es_flat")) * (1.0 + inc_def + _s("es_pct") / 100.0)
    max_mana = max(1.0, (bstats.mana + _s("mana_flat")) * (1.0 + (c_imana + _s("mana_pct")) / 100.0))
    if eb:
        max_mana, max_es = max_mana + max_es, 0.0
    if bm:
        max_mana = 0.0

    armour = (loadout.gear_local_armour + _s("armour_flat")) * (1.0 + inc_def + _s("armour_pct") / 100.0)
    ev_inc = (_s("evasion_pct") + ts.get("evasion_pct_per_10_int", 0.0) * (tot_int // 10)) / 100.0
    ev_base = (bstats.evasion + loadout.gear_local_evasion + _s("evasion_flat")) * (1.0 + inc_def + ev_inc)

    ref_m = (
        scoring.endgame_boss_profile()
        if not state.stage.is_campaign
        else mech.monster_stats(state.stage.char_lv, "standard_boss")
    )
    wd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Wind Dancer" and weapon_set in s.weapon_sets), None
    )
    ev_wd_in = ev_base * (sc.PROTECT_ME_FROM_HARM_EV_MULT if pmfh else 1.0)
    wd_mult = (
        mech.wind_dancer_expected_evasion_mult(
            ev_wd_in, ref_m.accuracy, gem_lv=wd_eq.gem_lv, incoming_attack_rate_s=1.0
        )
        if (wd_eq is not None and not ir)
        else 1.0
    )
    ev_pre = ev_base * wd_mult
    ev_eff = ev_pre * (sc.PROTECT_ME_FROM_HARM_EV_MULT if pmfh else 1.0)
    if ir:
        armour += ev_eff
        ev_base = ev_pre = ev_eff = 0.0

    gd_eq = next(
        (s for s in state.skills if s.enabled and s.name == "Ghost Dance" and weapon_set in s.weapon_sets), None
    )
    gd_reg = (
        mech.ghost_dance_es_regen_s(ev_eff, ref_m.accuracy, gem_lv=gd_eq.gem_lv, incoming_attack_rate_s=1.0)
        if (gd_eq and ev_eff > 0.0)
        else 0.0
    )

    acc_ex = (tot_str if ts.get("acc_equal_to_str", 0.0) > 0 else 0.0) + (
        tot_int if ts.get("acc_equal_to_int", 0.0) > 0 else 0.0
    )
    acc_m = (1.0 + (_s("acc_pct") + ps_bon["accuracy_inc_pct"]) / 100.0) * (2.0 if rt else 1.0)
    accuracy = max(1.0, (bstats.accuracy + _s("acc_flat") + acc_ex) * acc_m)
    mreg_m = 1.0 + (c_mreg + _s("mana_regen_pct") + ps_bon["mana_regen_inc_pct"]) / 100.0
    mana_regen_s = max_mana * (bstats.mana_regen_pct_per_s / 100.0) * mreg_m * (0.5 if mom else 1.0)
    life_regen_s = _s("life_regen_flat") + max_life * (ps_bon["life_regen_pct_s"] / 100.0)

    all_ele = _s("all_ele_res")
    toc_c = str(state.asc_choices.get("threads_of_chaos_element", "")).strip().lower()
    toc_el = toc_c if (NODE_THREADS_OF_CHAOS in active and toc_c in ("cold", "fire", "light")) else None
    ms_pen = loadout.gear_ms_pen * (1.0 - min(1.0, ts.get("ms_penalty_red", 0.0) / 100.0))
    item_names = {it.name for it in active_items}
    e2c = gs.get("ele_to_chaos_100", 0.0) > 0.0
    bb_imp = round(gs.get("belmunds_bane_impales", 0.0)) or (5 if "Belmund's Bane" in item_names else 0)
    gt_pe = gs.get("greentusk_parry_engage", 0.0) > 0.0 or ("Greentusk" in item_names)
    p1 = (weapon_set, tot_str, tot_dex, tot_int, max_life, max_mana, max_es, armour)
    p2 = (ev_base, ev_pre, ev_eff, wd_mult, gd_reg, accuracy, mana_regen_s, life_regen_s)
    p3 = (ps_bon["life_on_kill_pct"], _s("phys_life_leech"), _s("phys_mana_leech"), _s("move_speed") + ms_pen)
    p4a = (_s("fire_res") + all_ele, _s("cold_res") + all_ele, _s("light_res") + all_ele)
    p4b = (
        100.0 if ci else _s("chaos_res") * (2.0 if cg else 1.0),
        75.0 + _s("max_fire_res"),
        75.0 + _s("max_cold_res"),
    )
    p4c = (75.0 + _s("max_light_res"), 100.0 if ci else (75.0 + ts.get("max_chaos_res", 0.0) + (10.0 if cg else 0.0)))
    p5 = (loadout, gs, weap_classes, ts, NODE_MASTERY_CONVICTION in active, NODE_MASTERY_CONVICTION in active)
    p6 = (NODE_MASTERY_MALICE in active, 0.30 if (NODE_MASTERY_MALICE in active) else 0.0, e2c, toc_el)
    p7 = (lmtg, pmfh, cg, ld_n, has_mm, sc.CELESTIAL_CONCOCTION_NODE_ID in active, bb_imp, gt_pe)
    p8a, p8b = (
        (ci, bm, mom, eb, rt, aof, ir, gb),
        (30 + int(_s("max_rage")), int(_s("rage_on_melee_hit") + gs.get("rage_on_hit", 0.0))),
    )
    return ResolvedWeaponSetStats(
        *p1, *p2, *p3, *p4a, *p4b, *p4c, *p5, *p6, *p7, *p8a, *p8b, 4.0 * (1.0 + (0.50 if ld_n else 0.0)), active
    )


# ===========================================================================
# 3. Single Tag-Scoped Hit Evaluator (Data-Driven `SkillSpec` + Exact Pipeline)
# ===========================================================================


def _effective_gem_lv(eq: EquippedSkill, sp: cat.SkillSpec, stats: ResolvedWeaponSetStats) -> int:
    return min(
        40,
        max(
            sp.min_level,
            eq.gem_lv
            + int(stats.gear_stats.get("all_gem_lv", 0.0))
            + (int(stats.gear_stats.get("melee_gem_lv", 0.0)) if sp.is_melee else 0)
            + int(stats.tree_stats.get(f"prism_lv:{eq.name}", 0.0)),
        ),
    )


def evaluate_skill_hit(
    stats: ResolvedWeaponSetStats,
    eq: EquippedSkill,
    monster: mech.MonsterProfile,
    *,
    context: CombatContext = "boss",
    rage: float = 0.0,
    rage_effect_mult: float = 1.0,
    frenzy_charges: int = 0,
    charge_reg_speed_inc: float = 0.0,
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
    extracted_impale_phys: float = 0.0,
    cannot_be_evaded: bool = False,
    ad_pct_override: float | None = None,
    skill_conv_override: Mapping[str, Mapping[str, float]] | None = None,
    rage_below_max_override: bool | None = None,
) -> HitBreakdown:
    """Evaluate exact pre- and post-mitigation 5-element hit damage for ANY skill using generic ``SkillSpec`` traits."""
    sp = cat.load_skill_spec(eq.name)
    ld, ts, gs = stats.loadout, stats.tree_stats, stats.gear_stats
    t, g = ts.get, gs.get

    def _s(k: str) -> float:
        return t(k, 0.0) + g(k, 0.0)

    row = sp.row_at(_effective_gem_lv(eq, sp, stats))
    ad_scale = max(0.01, (ad_pct_override if ad_pct_override is not None else row.ad_pct) / 100.0)
    sup_effects = [cat.get_support_effect(sn) for sn in eq.supports]

    b_min, b_max = {}, {}
    j_ex = (jagged_shards * jagged_flat_phys[0], jagged_shards * jagged_flat_phys[1]) if sp.is_melee else (0.0, 0.0)
    z0 = (0.0, 0.0)
    for dt_k, w_lo, w_hi, gp, tk, ex in (
        ("physical", ld.weapon_phys_min, ld.weapon_phys_max, ld.glob_phys, "phys", j_ex),
        ("cold", ld.weapon_cold_min, ld.weapon_cold_max, ld.glob_cold, "cold", z0),
        ("fire", ld.weapon_fire_min, ld.weapon_fire_max, ld.glob_fire, "fire", z0),
        ("lightning", ld.weapon_light_min, ld.weapon_light_max, ld.glob_light, "light", z0),
        ("chaos", ld.weapon_chaos_min, ld.weapon_chaos_max, ld.glob_chaos, "chaos", z0),
    ):
        fa_lo = t(f"flat_atk_{tk}_min", 0.0) if sp.is_attack else 0.0
        fa_hi = t(f"flat_atk_{tk}_max", 0.0) if sp.is_attack else 0.0
        lo, hi = (w_lo + gp[0] + fa_lo + ex[0]) * ad_scale, (w_hi + gp[1] + fa_hi + ex[1]) * ad_scale
        b_min[dt_k], b_max[dt_k] = lo, max(lo, hi)

    g_ch = (
        (t("extra_chaos", 0.0) + g("extra_chaos", 0.0)) / 100.0
        + sp.quality_extra_chaos_per_q * eq.quality
        + purple_flames * purple_flame_extra_chaos_per_stack
    )
    g_cd = (
        (t("extra_cold_all", 0.0) + t("extra_cold", 0.0) + g("extra_cold", 0.0)) / 100.0
        + ice_bite_extra_cold
        + (0.30 if freezing_mark_active else 0.0)
    )
    gain_all = {
        "physical": (t("extra_phys", 0.0) + g("extra_phys", 0.0)) / 100.0,
        "cold": g_cd,
        "fire": (t("extra_fire_all", 0.0) + t("extra_fire", 0.0) + g("extra_fire", 0.0)) / 100.0 + empowered_extra_fire,
        "lightning": (t("extra_light_all", 0.0) + t("extra_light", 0.0) + g("extra_light", 0.0)) / 100.0,
        "chaos": g_ch,
    }
    ele_g = {d: t(f"gain_ele_as_{d}", 0.0) for d in ("fire", "cold", "lightning")}
    gain_from_type: dict[str, dict[str, float]] = {
        "physical": {
            k: t(f"extra_phys_{tk}", 0.0) / 100.0
            for k, tk in (("fire", "fire"), ("lightning", "light"), ("chaos", "chaos"))
        },
        **{
            src: {d: (ele_g[d] + (0.0 if src == d else t(f"gain_{src}_as_{d}", 0.0))) / 100.0 for d in ele_g}
            for src in ele_g
        },
    }

    embitter = invert_ele_res = False
    converts_to_life = stats.blood_magic
    global_more, more_as_sup, cost_mult, more_cost, sup_more_crit = attrition_more, 1.0, 1.0, 1.0, 1.0
    more_by_type = dict.fromkeys(("physical", "cold", "fire", "lightning", "chaos"), 1.0)
    max_more_by_type = dict(more_by_type)
    inc_as_sup = sup_crit_dmg_inc = atalui_rate = atalui_cap = 0.0
    eff_chan_s = 0.0 if channel_s < 0.0 else (channel_s if channel_s > 0.0 else eq.channel_s)
    rb_below = rage_below_max_override if rage_below_max_override is not None else (rage < stats.max_rage - 1e-6)

    c_ms = (
        (moving, "momentum_more"),
        (enemy_low_life, "execute_low_life_more"),
        (rageforged_has_rage, "rageforged_more"),
        (meginord_ready, "meginord_more"),
        (combo_consumed, "combo_finisher_more"),
        (enemy_frozen, "biting_frost_consume_more"),
    )
    for se in sup_effects:
        cost_mult, more_cost, more_as_sup = cost_mult * se.cost_mult, more_cost * se.more_cost, more_as_sup * se.more_as
        inc_as_sup += se.inc_as + (se.rage_below_max_inc_as if rb_below else 0.0)
        inc_as_sup += se.crescendo_non_final_inc_as * (2.0 / 3.0) if sp.is_strike else 0.0
        sup_crit_dmg_inc, sup_more_crit = sup_crit_dmg_inc + se.inc_crit_dmg, sup_more_crit * se.more_crit_chance
        embitter = embitter or se.embitter_all_extra_to_cold
        converts_to_life = converts_to_life or se.converts_mana_to_life_cost
        invert_ele_res = invert_ele_res or (se.invert_ele_res_if_empowered and empowered_extra_fire > 0.0)
        gain_all["physical"] += se.gain_extra_phys
        gain_all["cold"] += se.gain_extra_cold
        gain_all["fire"] += se.gain_extra_fire
        gain_all["lightning"] += se.gain_extra_light
        gain_all["chaos"] += se.gain_extra_chaos
        global_more *= se.more_damage * (se.more_area if sp.is_area else 1.0)
        more_by_type["physical"] *= se.more_phys * (se.more_melee_phys if sp.is_melee else 1.0)
        ele_m = (se.more_ele_attack if sp.is_attack else 1.0) * se.less_ele
        more_by_type["cold"] *= ele_m * se.less_cold
        more_by_type["fire"] *= ele_m * se.less_fire
        more_by_type["lightning"] *= ele_m * se.less_light
        max_more_by_type["physical"] *= se.more_max_phys
        if se.close_combat_max_more > 0.0 and sp.is_attack:
            global_more *= mech.close_combat_more(eq.distance_m, se.close_combat_max_more)
        if se.burgeon_per_s > 0.0 and sp.is_channel and eff_chan_s > 0.0:
            global_more *= 1.0 + min(se.burgeon_cap, se.burgeon_per_s * eff_chan_s)
        if se.ancestral_call_cd_s > 0.0:
            global_more *= se.solo_boss_mult if context == "boss" else (1.0 + se.clear_aoe_bonus)
        for cond_m, attr_m in c_ms:
            if cond_m and (mv := getattr(se, attr_m)) > 1.0:
                global_more *= mv
        if se.atalui_extra_phys_per_20_life > 0.0:
            atalui_rate += se.atalui_extra_phys_per_20_life
            atalui_cap = max(atalui_cap, se.atalui_max_extra_phys)

    if sp.stage_max > 1 and sp.more_dmg_per_stage > 0.0:
        global_more *= 1.0 + (sp.stage_max - 1) * sp.more_dmg_per_stage
    if eq.primed and sp.primed_more_dmg != 1.0:
        global_more *= sp.primed_more_dmg
    if war_banner_active and sp.is_attack:
        global_more *= float(cat.load_skill_spec("War Banner").special_flags.get("aura_atk_more", 1.25))
    eff_rage = mech.effective_rage(rage, rage_effect_mult) if sp.is_attack else 0
    if eff_rage > 0:
        global_more *= 1.0 + 0.01 * eff_rage
    if archon_active and context == "boss":
        more_by_type["physical"] *= 1.20
        more_by_type["chaos"] *= 1.20

    inc_spd = (
        (_s("attack_speed") + _s("skill_speed")) / 100.0
        + inc_as_sup
        + (0.25 if war_banner_active and sp.is_attack else 0.0)
        + (charge_reg_speed_inc if frenzy_charges >= 1 else 0.0)
        + (t("channelling_skill_speed", 0.0) / 100.0 if sp.is_channel else 0.0)
    )
    total_spd = max(0.25, (1.0 + inc_spd) * more_as_sup)
    eff_spd = total_spd * (sp.dw_as_mult if ld.is_dual_wield else 1.0)
    if sp.attack_time_override_s is not None:
        atk_time = sp.attack_time_override_s / total_spd
    elif sp.cast_time_s > 0.0 and not sp.is_attack:
        atk_time = sp.cast_time_s / total_spd
    else:
        atk_time = mech.attack_time_s(max(0.5, ld.weapon_aps), sp.base_as_mult, 0.0, eff_spd)
        if eq.primed and sp.primed_as_mult != 1.0:
            atk_time /= sp.primed_as_mult

    eb_m = 2.0 if (stats.eldritch_battery and not converts_to_life) else 1.0
    raw_cost = (
        row.mana
        * cost_mult
        * more_cost
        / (1.0 + (_s("mana_cost_eff") + _s("cost_efficiency")) / 100.0)
        * eb_m
        * (eff_spd if sp.is_cost_per_second else 1.0)
    )
    life_cost, mana_cost = (raw_cost, 0.0) if converts_to_life else (0.0, raw_cost)
    if atalui_rate > 0.0 and life_cost > 0.0:
        gain_all["physical"] += min(atalui_cap, atalui_rate * (life_cost / 20.0))

    def _redirect(dst: str, srcs: tuple[str, ...]) -> None:
        gain_all[dst] += sum(gain_all[k] for k in srcs)
        for k in srcs:
            gain_all[k] = 0.0
        for sm in gain_from_type.values():
            if (mv := sum(sm.get(k, 0.0) for k in srcs)) > 0.0:
                sm[dst] = sm.get(dst, 0.0) + mv
                for k in srcs:
                    if k in sm:
                        sm[k] = 0.0

    if embitter:
        _redirect("cold", ("physical", "fire", "lightning", "chaos"))

    wc = set(stats.weapon_classes)
    g_inc = (
        _s("inc_generic_dmg")
        + t("inc_dmg_per_15_str", 0.0) * (stats.strength // 15)
        + t("inc_dmg_per_5_lowest_attr", 0.0) * (min(stats.strength, stats.dexterity, stats.intelligence) // 5)
        + (_s("inc_attack") if sp.is_attack else 0.0)
        + (_s("inc_melee") if sp.is_melee else 0.0)
        + (t("inc_area", 0.0) if sp.is_area else 0.0)
        + ((t("inc_proj", 0.0) + t("inc_projectile", 0.0)) if sp.is_projectile else 0.0)
        + (t("inc_dmg_channelling", 0.0) if sp.is_channel else 0.0)
        + (_s("inc_empowered") if empowered_extra_fire > 0.0 else 0.0)
        + (t("inc_atk_while_moving", 0.0) if moving else 0.0)
        + (t("inc_dmg_vs_maimed", 0.0) if enemy_maimed else 0.0)
        + (_s("inc_atk_while_surrounded") if (context != "boss" and surrounded) else 0.0)
        + ((t("inc_hit_boss", 0.0) + t("dmg_vs_rare_unique", 0.0)) if context == "boss" else 0.0)
        + (t("inc_sword", 0.0) if (wc & {"One Hand Swords", "Two Hand Swords"}) else 0.0)
        + (t("inc_2h", 0.0) if (wc & {"Two Hand Swords", "Two Hand Axes", "Two Hand Maces", "Quarterstaves"}) else 0.0)
        + (t("inc_dagger", 0.0) if "Daggers" in wc else 0.0)
        + (t("inc_bow", 0.0) if "Bows" in wc else 0.0)
    ) / 100.0
    ea = _s("inc_ele_attack") if sp.is_attack else 0.0
    inc_by_type = {
        "physical": (_s("inc_phys") + t("inc_phys_per_10_rage", 0.0) * (eff_rage // 10)) / 100.0,
        "cold": (t("inc_cold", 0.0) + t("inc_ele", 0.0) + ea) / 100.0,
        "fire": (t("inc_fire", 0.0) + t("inc_ele", 0.0) + ea + t("fire_dmg_pct_per_rage", 0.0) * eff_rage) / 100.0,
        "lightning": (t("inc_light", 0.0) + t("inc_ele", 0.0) + ea) / 100.0,
        "chaos": _s("inc_chaos") / 100.0,
    }

    global_conv: dict[str, dict[str, float]] = {}
    if stats.ele_to_chaos_100:
        global_conv = {"cold": {"chaos": 1.0}, "fire": {"chaos": 1.0}, "lightning": {"chaos": 1.0}}
        _redirect("chaos", ("cold", "fire", "lightning"))
    elif stats.avatar_of_fire:
        global_conv = {k: {"fire": 0.75} for k in ("physical", "cold", "lightning", "chaos")}

    scv = skill_conv_override if skill_conv_override is not None else (sp.skill_conversions or None)
    pipe = mech.resolve_damage_pipeline(
        b_min,
        b_max,
        skill_conv=scv,
        global_conv=global_conv or None,
        gain_from_type=gain_from_type,
        gain_from_all=gain_all,
        inc_by_type=inc_by_type,
        more_by_type=more_by_type,
        global_inc=g_inc,
        global_more=global_more,
        max_more_by_type=max_more_by_type,
        round_endpoints=False,
    )
    pre_p = mech.lucky_range_expected(
        pipe.min_by_type["physical"], pipe.max_by_type["physical"], mode="lucky" if stats.phys_hits_lucky else "normal"
    )
    pre_c, pre_f, pre_l, pre_ch = (pipe.avg_by_type[k] for k in ("cold", "fire", "lightning", "chaos"))
    if stats.avatar_of_fire:
        pre_p = pre_c = pre_l = pre_ch = 0.0

    acc_eff = stats.accuracy * (1.50 if (war_banner_active and sp.is_attack) else 1.0)
    hit_ch = 1.0 if (cannot_be_evaded or not sp.is_attack) else mech.player_hit_chance(acc_eff, monster.evasion)
    if stats.resolute_technique:
        crit_exp = mech.CritExpectation(0.0, 1.0, 1.0, 0)
    else:
        base_cr = (sp.base_crit_pct if sp.base_crit_pct is not None else max(5.0, ld.weapon_crit)) / 100.0
        raw_cr = min(1.0, base_cr * (1.0 + _s("crit_chance_inc") / 100.0) * sup_more_crit)
        cdb = (
            mech.BASE_CRIT_DAMAGE_BONUS_PCT
            + t("crit_multi", 0.0)
            + _s("crit_dmg_bonus")
            + (t("cm_boss", 0.0) if context == "boss" else 0.0)
            + sup_crit_dmg_inc
        ) / 100.0
        inev, acc_c = bool(ld.inevitable_attack_crits and sp.is_attack), (sp.is_attack and not cannot_be_evaded)
        crit_exp = mech.effective_crit_expectation(raw_cr, hit_ch, cdb, inevitable=inev, accuracy_check=acc_c)

    pre_p_imp = pre_p * crit_exp.damage_multiplier + max(0.0, extracted_impale_phys)
    phys_dr = mech.enemy_armour_reduction(monster.armour, pre_p_imp, fully_broken=enemy_armour_broken)
    ow_b = 0.15 if (enemy_bleeding and any(se.open_wound_phys_taken_inc > 0.0 for se in sup_effects)) else 0.0
    phys_t = 1.0 + (mech.FULLY_BROKEN_ARMOUR_PHYS_TAKEN_INC if enemy_armour_broken else 0.0) + ow_b
    pen_e = _s("pen_ele") / 100.0

    def _em(br: float, ps: float) -> float:
        return max(0.0, 1.0 - (-br if invert_ele_res else mech.effective_penetration_res(br, pen_e + ps)))

    cm = enemy_shocked_mult * crit_exp.damage_multiplier * hit_ch
    pp = pre_p_imp * (1.0 - phys_dr) * phys_t * enemy_shocked_mult * hit_ch
    pc = pre_c * _em(monster.cold_res, t("pen_cold", 0.0) / 100.0) * cm
    pf = pre_f * _em(monster.fire_res, t("pen_fire", 0.0) / 100.0) * cm
    pl = pre_l * _em(monster.lightning_res, t("pen_light", 0.0) / 100.0) * cm
    # Priority-1 `Keywords.txt:1132-1133`: Withered is DoT taken ONLY (5%/stack), NOT Chaos Hit damage.
    pch = pre_ch * max(0.0, 1.0 - (0.0 if stats.ele_to_chaos_100 else monster.chaos_res)) * cm
    pre, post = (pre_p, pre_c, pre_f, pre_l, pre_ch), (pp, pc, pf, pl, pch)
    t1, t2 = (
        (sum(post), crit_exp.effective_crit_chance, crit_exp.damage_multiplier, hit_ch),
        (atk_time, mana_cost, life_cost),
    )
    return HitBreakdown(
        eq.name, *pre, *post, *t1, *t2, sp.is_cost_per_second, stats.phys_hits_lucky, stats.ele_to_chaos_100
    )


# ===========================================================================
# 4. Decomposed Chronological Combat Timeline (Boss / Clear / Expedition)
# ===========================================================================


def _monster_for_context(stage: StageSpec, context: CombatContext) -> mech.MonsterProfile:
    if stage.is_campaign:
        m = mech.monster_stats(stage.char_lv, "standard_boss" if context == "boss" else "clear")
        if context != "expedition":
            return m
    elif context == "boss":
        return scoring.endgame_boss_profile()
    else:
        m = mech.monster_stats(82, "clear")
        if context == "clear":
            er = scoring.ENDGAME_CLEAR_ELE_RES
            return replace(
                m,
                fire_res=er,
                cold_res=er,
                lightning_res=er,
                chaos_res=scoring.ENDGAME_CLEAR_CHAOS_RES,
                poise_threshold_mult=1.0,
            )
    er = scoring.EXPEDITION_CLEAR_ELE_RES
    return replace(
        m,
        armour=round(m.armour * scoring.EXPEDITION_CLEAR_ARMOUR_MULT),
        base_life=round(m.base_life * scoring.EXPEDITION_CLEAR_HP_MULT),
        fire_res=er,
        cold_res=er,
        lightning_res=er,
        chaos_res=scoring.EXPEDITION_CLEAR_CHAOS_RES,
        poise_threshold_mult=2.0 if not stage.is_campaign else m.poise_threshold_mult,
    )


def _is_usable_primary_attack(eq: EquippedSkill) -> bool:
    sp = cat.load_skill_spec(eq.name)
    return not (sp.is_persistent or sp.is_herald or sp.is_triggered or sp.is_warcry or sp.is_mark or sp.is_banner) and (
        sp.is_attack or (sp.is_spell and eq.role in ("boss", "clear"))
    )


def _select_primary_skill(state: BuildState, context: CombatContext, weapon_set: int) -> EquippedSkill | None:
    target = "boss" if context == "boss" else "clear"
    for match_role in (True, False):
        for eq in state.skills:
            if (
                eq.enabled
                and weapon_set in eq.weapon_sets
                and (not match_role or eq.role == target)
                and _is_usable_primary_attack(eq)
            ):
                return eq
    return None


def _skill_can_inflict_impale(
    eq: EquippedSkill, stats: ResolvedWeaponSetStats, *, is_empowered: bool
) -> tuple[int, float]:
    sp = cat.load_skill_spec(eq.name)
    if sp.cannot_impale:
        return 0, 1.0
    n = (
        sp.impales_on_hit
        + sum(cat.get_support_effect(sn).impales_on_hit for sn in eq.supports)
        + stats.belmunds_bane_impales
        + (1 if (stats.empowered_attacks_impale and is_empowered and sp.is_attack) else 0)
    )
    return n, 1.0 + sp.more_impale_mag


def _extra_field(by: Mapping[str, EquippedSkill], name: str, key: str, default: float) -> float:
    eq = by.get(name)
    return cat.load_skill_spec(name).row_at(eq.gem_lv).extra_fields.get(key, default) if eq is not None else default


def _select_timeline_skills(
    state: BuildState,
    stats: ResolvedWeaponSetStats,
    monster: mech.MonsterProfile,
    context: CombatContext,
    dur_s: float,
    ws3_stats: ResolvedWeaponSetStats | None,
) -> dict[str, Any] | None:
    """Resolve primary/support/utility skills, hoist constant hits, and initialize the timeline state dict."""
    primary = _select_primary_skill(state, context, stats.weapon_set)
    if primary is None:
        return None
    ws = stats.weapon_set
    by_name = {s.name: s for s in state.skills if s.enabled and ws in s.weapon_sets}
    if context != "boss":
        by_name.pop("Archon of Chayula", None)
    en_ws = [s for s in state.skills if s.enabled and ws in s.weapon_sets]
    others = [s for s in en_ws if s is not primary and _is_usable_primary_attack(s)]
    engage_ws3 = (
        next((s for s in state.skills if s.enabled and s.name == "Engage" and 3 in s.weapon_sets), None)
        if ws3_stats
        else None
    )

    def _no_gate(eq: EquippedSkill) -> bool:
        sp_e = cat.load_skill_spec(eq.name)
        return sp_e.requires_frenzy_charges == 0 and not any(
            cat.get_support_effect(sn).requires_glory > 0.0 or cat.get_support_effect(sn).combo_cost > 0
            for sn in eq.supports
        )

    def _can_ext(eq: EquippedSkill) -> bool:
        return _skill_can_inflict_impale(eq, stats, is_empowered=False)[0] == 0 and not any(
            cat.get_support_effect(sn).cannot_extract_impale for sn in eq.supports
        )

    feeder = next((s for s in others if _no_gate(s)), None)
    extractor = (
        next((s for s in others if _can_ext(s)), None)
        if _skill_can_inflict_impale(primary, stats, is_empowered=False)[0] > 0
        else None
    )
    p_sups = [cat.get_support_effect(sn) for sn in primary.supports]
    imp_blade_sup = next((se for se in p_sups if se.impaling_blade_tier > 0), None)

    def _hoist(eq: EquippedSkill | None, ad: float, **kw: Any) -> HitBreakdown | None:
        return evaluate_skill_hit(stats, eq, monster, context=context, ad_pct_override=ad, **kw) if eq else None

    def _ef(name: str, key: str, default: float) -> float:
        return _extra_field(by_name, name, key, default)

    sb_eq = by_name.get("Sandblast")
    ht_eq = by_name.get("Herald of Thunder") if context != "boss" else None
    hi_eq = by_name.get("Herald of Ice") if context != "boss" else None
    sb_ad = cat.load_skill_spec("Sandblast").row_at(sb_eq.gem_lv).ad_pct if sb_eq else 0.0
    sb_hit = _hoist(sb_eq, sb_ad, meginord_ready=False, rageforged_has_rage=False)
    ht_hit = _hoist(
        ht_eq,
        _ef("Herald of Thunder", "bolt_ad_pct", 122.0),
        cannot_be_evaded=True,
        skill_conv_override={"physical": {"lightning": 1.0}},
    )
    hi_hit = _hoist(
        hi_eq,
        _ef("Herald of Ice", "explosion_ad_pct", 286.0),
        cannot_be_evaded=True,
        skill_conv_override={"physical": {"cold": 1.0}},
    )
    ib_hit = _hoist(
        EquippedSkill(primary.name, (), primary.gem_lv, 0, role="utility") if imp_blade_sup else None,
        110.0 + (primary.gem_lv - 1) * 12.0,
    )

    fm_m = 1.0 + (_ef("Freezing Mark", "freeze_buildup_more_pct", 35.0) / 100.0 if "Freezing Mark" in by_name else 0.0)
    hob_m = (
        1.0
        + stats.gear_stats.get("inc_bleed_mag", 0.0) / 100.0
        + (_ef("Herald of Blood", "bleed_mag_inc", 26.0) / 100.0 if "Herald of Blood" in by_name else 0.0)
    )
    charge_reg_speed_inc = (
        _ef("Charge Regulation", "frenzy_skill_speed_pct", 19.0) / 100.0 if "Charge Regulation" in by_name else 0.0
    )
    itb_eq = by_name.get("Into the Breach")
    itb_sups = [cat.get_support_effect(sn) for sn in itb_eq.supports] if itb_eq else []
    itb_extra_rem = sum(se.remnant_extra_chance for se in itb_sups)
    itb_pickup_inc = sum(se.remnant_pickup_inc for se in itb_sups)
    itb_eff_inc = sum(se.remnant_effect_inc for se in itb_sups)
    breach_int = (
        (_ef("Into the Breach", "spawn_interval_s", 1.21) / (1.0 + itb_extra_rem)) if itb_eq is not None else 1.21
    )
    purple_per_stack = (
        0.07
        * (
            1.0
            + _ef("Into the Breach", "flame_effect_inc_pct", 50.0) / 100.0
            + (0.50 if stats.lucid_dreaming else 0.0)
            + itb_eff_inc
        )
        if itb_eq is not None
        else 0.07
    )
    has_ice_bite = any(se.ice_bite_extra_cold > 0.0 for se in p_sups)
    ice_bite_val = max((se.ice_bite_extra_cold for se in p_sups), default=0.0)
    bleed_ch = max(
        cat.load_skill_spec(primary.name).inherent_bleed_chance,
        0.25 if any(se.open_wound_phys_taken_inc > 0 for se in p_sups) else 0.0,
    )
    tracker = sc.AilmentTracker.for_monster(
        monster, freeze_buildup_mult=fm_m, has_ice_bite2=has_ice_bite, bleed_chance=bleed_ch, bleed_mag_mult=hob_m
    )

    es_deg = stats.gear_stats.get("es_degen_pct_per_sec", 0.0)
    es_drain = (
        max(0.0, (es_deg / 100.0) * stats.max_es - stats.ghost_dance_es_regen_s)
        if (es_deg > 0.0 and stats.max_es > 0.0)
        else 0.0
    )
    br_drain = (0.02 * stats.max_life) if "Blood Rage" in by_name else 0.0
    has_life_drain = (
        ("Berserk" in by_name)
        or ("Blood Rage" in by_name)
        or (es_drain > 0.0)
        or stats.blood_magic
        or any(
            cat.get_support_effect(sn).converts_mana_to_life_cost
            for eq in state.skills
            if eq.enabled
            for sn in eq.supports
        )
    )
    mana_ledger = sc.LeechSustainLedger(
        pool_max=max(0.0, stats.max_mana),
        flat_regen_s=stats.mana_regen_s,
        leech_pct=stats.mana_leech_pct / 100.0,
        monster_level=monster.level,
        laviangas_base_mps=stats.loadout.laviangas_spirits_base_mps,
        has_celestial_concoction=stats.has_celestial_concoction,
    )
    life_ledger = sc.LeechSustainLedger(
        pool_max=stats.max_life,
        flat_regen_s=stats.life_regen_s,
        leech_pct=stats.life_leech_pct / 100.0,
        monster_level=monster.level,
    )
    bz_eff = (
        1.0 + (_ef("Berserk", "rage_effect_pct", 59.0) + 0.5 * by_name["Berserk"].quality) / 100.0
        if "Berserk" in by_name
        else 1.0
    )
    ic_fire = (
        (_ef("Infernal Cry", "empower_extra_fire_pct", 49.0) + 0.5 * by_name["Infernal Cry"].quality) / 100.0
        if "Infernal Cry" in by_name
        else 0.0
    )
    ic_mana = (
        cat.load_skill_spec("Infernal Cry").row_at(by_name["Infernal Cry"].gem_lv).mana
        if "Infernal Cry" in by_name
        else 0.0
    )
    wb_glory_req = (
        100.0 * math.prod(cat.get_support_effect(sn).banner_glory_mult for sn in by_name["War Banner"].supports)
        if "War Banner" in by_name
        else 100.0
    )
    pack_mob_hp = mob_hp = float(monster.base_life) * (0.5 if context == "clear" else 1.0)
    meginord_sup = next((se for se in p_sups if se.requires_glory > 0.0), None)
    rageforged_sup = next((se for se in p_sups if se.rageforged_rage_cost > 0.0), None)
    combo_sup = next((se for se in p_sups if se.combo_cost > 0), None)
    sup_rage_on_hit = sum(se.rage_on_melee_hit for se in p_sups)
    cannot_freeze_sup = any(se.cannot_freeze for se in p_sups)
    jagged_flat = (_ef("Jagged Edge", "shard_phys_min", 3.0), _ef("Jagged Edge", "shard_phys_max", 4.0))
    ht_bolt_count = round(_ef("Herald of Thunder", "bolt_count", 3.0)) if ht_eq else 3
    breach_prob = min(1.0, ((stats.presence_radius_m * (1.0 + itb_pickup_inc)) / 8.5) ** 2)
    dyn_b = ("Archon of Chayula", "Infernal Cry", "Freezing Mark", "Jagged Edge", "Into the Breach", "War Banner")
    static_hit_flags = (
        charge_reg_speed_inc == 0.0
        and not any(k in by_name for k in dyn_b)
        and not has_ice_bite
        and meginord_sup is None
        and rageforged_sup is None
        and combo_sup is None
    )
    wp_eq = by_name.get("Withering Presence")
    # Priority-1 live `poe2db.tw/us/Withering_Presence`: interval 1.74s (Lv4) -> 1.42s (Lv20), 6s base + 0.05s/quality.
    wp_int = 1.74 - 0.32 * max(0.0, min(1.0, (wp_eq.gem_lv - 4) / 16.0)) if wp_eq is not None else 1.74
    wp_dur = (6.0 + 0.05 * wp_eq.quality) if wp_eq is not None else 6.0
    next_wither_t = 0.0
    is_campaign = state.stage.is_campaign
    last_rage_t, last_glory_t, next_cr_t, next_breach_t = -10.0, -10.0, 10.0, breach_int
    ws3_engage_parried, ws3_engage_done = False, False
    loc = locals()
    s: dict[str, Any] = defaultdict(float)
    s.update(
        dict.fromkeys(
            _toks(
                "wb_until sb_until archon_until archon_rec_until fmark_target_until fmark_buff_until smark_target_until"
            ),
            -1.0,
        )
    )
    for k in _toks("impale_stacks jagged_shards breach_flames bv_blades wither_stacks"):
        s[k] = deque()
    s["primary_fast_hits"], s["hit_memo"], s["ignite_instances"], s["glory"] = {}, {}, [], defaultdict(float)
    for k in _toks(
        "primary by_name engage_ws3 feeder extractor has_ice_bite ice_bite_val meginord_sup rageforged_sup combo_sup "
        "imp_blade_sup sup_rage_on_hit cannot_freeze_sup ht_bolt_count sb_hit ht_hit hi_hit ib_hit stats ws3_stats "
        "monster context dur_s tracker mana_ledger life_ledger has_life_drain charge_reg_speed_inc bz_eff ic_fire "
        "ic_mana purple_per_stack jagged_flat breach_int breach_prob wb_glory_req pack_mob_hp mob_hp last_rage_t "
        "last_glory_t next_cr_t next_breach_t ws3_engage_parried ws3_engage_done static_hit_flags "
        "wp_int wp_dur next_wither_t is_campaign"
    ):
        s[k] = loc[k]

    def _spend(mc: float, lc: float) -> None:
        if stats.blood_magic:
            lc, mc = lc + mc, 0.0
        if mc > 0.0:
            mana_ledger.spend(s["t"], mc)
        if lc > 0.0:
            life_ledger.spend(s["t"], lc)

    def _advance() -> None:
        if not stats.blood_magic:
            mana_ledger.advance_to(s["t"])
        if has_life_drain:
            life_ledger.drain_s = (
                ((0.001 * stats.max_life * s["rage"]) if "Berserk" in by_name else 0.0) + br_drain + es_drain
            )
            life_ledger.advance_to(s["t"])

    s["spend"], s["advance"] = _spend, _advance
    return s


def _step_utility_casts(s: dict[str, Any]) -> bool:
    """Execute one ready opener/utility cast (WS3 Engage, Marks, Warcry, Skewer, Archon, Banner, Sandblast)."""
    by, t, dur_s, stats, monster, ctx = s["by_name"], s["t"], s["dur_s"], s["stats"], s["monster"], s["context"]

    def _done(dt: float, mc: float = 0.0, lc: float = 0.0, reset_ch: bool = False) -> bool:
        s["spend"](mc, lc)
        s["t"] += min(dt, dur_s - t)
        s["advance"]()
        if reset_ch:
            s["continuous_channel_s"] = 0.0
        return True

    if s["engage_ws3"] and s["ws3_stats"] and not s["ws3_engage_done"]:
        eh = evaluate_skill_hit(s["ws3_stats"], s["engage_ws3"], monster, context=ctx)
        s["total_direct_dmg"] += eh.total_post_mit
        s["ws3_engage_done"], s["ws3_engage_parried"] = True, s["ws3_stats"].greentusk_parry_engage
        return _done(max(0.20, eh.attack_time_s), eh.mana_cost, eh.life_cost)
    if (
        (fm := by.get("Freezing Mark"))
        and t >= s["next_fmark_t"] - 1e-9
        and t >= max(s["fmark_target_until"], s["fmark_buff_until"])
    ):
        sp = cat.load_skill_spec("Freezing Mark")
        _done(sp.cast_time_s or 0.50, sp.row_at(fm.gem_lv).mana)
        s["fmark_target_until"], s["next_fmark_t"] = s["t"] + 8.0, s["t"] + max(0.50, sp.cooldown_s)
        return True
    if (sm := by.get("Sniper's Mark")) and t >= s["next_smark_t"] - 1e-9 and t >= s["smark_target_until"]:
        sp = cat.load_skill_spec("Sniper's Mark")
        _done(sp.cast_time_s or 0.50, sp.row_at(sm.gem_lv).mana)
        s["smark_target_until"], s["smark_crit_acc"], s["next_smark_t"] = (
            s["t"] + 8.0,
            0.0,
            s["t"] + max(6.0, sp.cooldown_s),
        )
        return True
    if "Infernal Cry" in by and t >= s["next_warcry_t"] - 1e-9 and s["empowered_left"] <= 0:
        _done(0.80, s["ic_mana"], reset_ch=True)
        s["empowered_left"], s["next_warcry_t"] = 2, s["t"] + 8.0
        return True
    if (skw := by.get("Skewer")) and ctx == "boss" and t >= s["next_skewer_t"] - 1e-9 and s["weakness_rem"] <= 0.0:
        sups = [cat.get_support_effect(sn) for sn in skw.supports]
        meg = next((se for se in sups if se.requires_glory > 0.0), None)
        rf = next((se for se in sups if se.rageforged_more > 1.0), None)
        meg_ok = meg is None or s["glory"]["Meginord"] >= meg.requires_glory - 1e-9
        rf_ok = rf is None or s["rage"] >= rf.rageforged_rage_cost
        if meg and meg_ok:
            s["glory"]["Meginord"] -= meg.requires_glory
        if rf and rf_ok:
            s["rage"] -= rf.rageforged_rage_cost * (1.0 - rf.rageforged_free_chance)
        sh = evaluate_skill_hit(stats, skw, monster, context=ctx, meginord_ready=meg_ok, rageforged_has_rage=rf_ok)
        s["total_direct_dmg"] += sh.total_post_mit
        _done(max(0.20, sh.attack_time_s), sh.mana_cost, sh.life_cost, reset_ch=True)
        s["weakness_rem"] = cat.load_skill_spec("Skewer").weakness_hp_pct * float(monster.base_life)
        s["next_skewer_t"] = s["t"] + 15.0
        return True
    if (
        "Archon of Chayula" in by
        and ctx == "boss"
        and s["glory"]["Archon of Chayula"] >= 100.0
        and t >= max(s["archon_until"], s["archon_rec_until"])
    ):
        dt = min(1.0, dur_s - t)
        s["archon_cast_s"] += dt
        _done(dt, reset_ch=True)
        s["glory"]["Archon of Chayula"], s["archon_until"], s["archon_rec_until"] = 0.0, s["t"] + 10.0, s["t"] + 30.0
        return True
    if "War Banner" in by and s["glory"]["War Banner"] >= s["wb_glory_req"] and t >= s["wb_until"]:
        _done(1.0, reset_ch=True)
        s["glory"]["War Banner"], s["wb_until"] = 0.0, s["t"] + 10.0
        return True
    if (sb := by.get("Sandblast")) and s["glory"]["Sandblast"] >= 100.0 and t >= s["sb_until"]:
        sp = cat.load_skill_spec("Sandblast")
        _done(sp.cast_time_s or 0.75, sp.row_at(sb.gem_lv).mana, reset_ch=True)
        s["glory"]["Sandblast"], s["sb_until"], s["next_sb_tick_t"] = 0.0, s["t"] + 10.0, s["t"] + 0.15
        return True
    return False


_BASE_HIT_KEYS = _toks(
    "context rage rage_effect_mult jagged_flat_phys purple_flame_extra_chaos_per_stack "
    "enemy_maimed moving surrounded channel_s rage_below_max_override"
)
_DYN_HIT_KEYS = _toks(
    "frenzy_charges charge_reg_speed_inc archon_active empowered_extra_fire freezing_mark_active "
    "ice_bite_extra_cold jagged_shards purple_flames enemy_low_life enemy_bleeding enemy_frozen "
    "war_banner_active meginord_ready rageforged_has_rage combo_consumed"
)


def _evaluate_step_hit(
    s: dict[str, Any], active_eq: EquippedSkill, meta: tuple[Any, ...], cond: tuple[Any, ...]
) -> tuple[HitBreakdown, float, float, float, float, float, float, float, float]:
    """10x cached hit evaluator factoring exact linear post-pipeline scalars outside `_hit_memo`."""
    a_spec, _, has_burg, burg_p, uses_ll, uses_bl, uses_frz, e_maimed, rage_lin, has_rbm = meta[:10]
    bleed_on, is_mov, is_surr, ban_on, meg_ok, rf_ok, combo_u, att_m, chan_s, shock_m, _wither_st, ext_p = (
        cond[7],
        *cond[9:],
    )
    rage_k = int(s["rage"])
    rb_flag = (s["rage"] < s["stats"].max_rage - 1e-6) if has_rbm else False
    fast_ok = s["static_hit_flags"] and active_eq is s["primary"] and rage_lin and not (uses_ll or uses_bl or uses_frz)
    cache, memo_r = (s["primary_fast_hits"] if fast_ok else s["hit_memo"]), (0 if (fast_ok or rage_lin) else rage_k)
    fr_k = s["frenzy"] if s["charge_reg_speed_inc"] > 0.0 else 0
    ckey: Any = (
        rb_flag
        if fast_ok
        else (id(active_eq), memo_r, rb_flag, 1.0 if rage_lin else s["bz_eff"], fr_k, *cond[:15], e_maimed)
    )
    if (base_hit := cache.get(ckey)) is None:
        b1 = (s["context"], float(memo_r), s["bz_eff"], s["jagged_flat"], s["purple_per_stack"])
        b2 = (e_maimed, is_mov, is_surr, -1.0 if has_burg else 0.0, rb_flag if has_rbm else None)
        kw = dict(zip(_BASE_HIT_KEYS, (*b1, *b2), strict=True))
        if not fast_ok:
            dyn_v = (int(s["frenzy"]), s["charge_reg_speed_inc"], *cond[:9], ban_on, meg_ok, rf_ok, combo_u)
            kw.update(zip(_DYN_HIT_KEYS, dyn_v, strict=True))
        base_hit = evaluate_skill_hit(s["stats"], active_eq, s["monster"], **kw)
        cache[ckey] = base_hit

    g_scale = att_m * (1.0 + min(burg_p[1], burg_p[0] * chan_s) if (has_burg and chan_s > 0.0) else 1.0)
    if rage_lin and rage_k > 0 and a_spec.is_attack and (eff_r := mech.effective_rage(float(rage_k), s["bz_eff"])) > 0:
        g_scale *= 1.0 + 0.01 * eff_r

    h_pre_p, ele_s = base_hit.pre_phys * g_scale, g_scale * shock_m
    h_pc, h_pf, h_pl = base_hit.post_cold * ele_s, base_hit.post_fire * ele_s, base_hit.post_light * ele_s
    # Priority-1 `Keywords.txt:1132-1133`: Withered is DoT taken ONLY, NOT Chaos Hit damage.
    h_pch = base_hit.post_chaos * ele_s
    if h_pre_p == 0.0 and ext_p == 0.0:
        h_pp = 0.0
    elif g_scale == 1.0 and ext_p == 0.0:
        h_pp = base_hit.post_phys * shock_m
    else:
        pre_i = h_pre_p * base_hit.crit_mult + ext_p
        pdr = mech.enemy_armour_reduction(s["monster"].armour, pre_i, fully_broken=False)
        h_pp = pre_i * (1.0 - pdr) * (1.15 if (bleed_on and uses_bl) else 1.0) * shock_m * base_hit.hit_chance
    return base_hit, g_scale, h_pre_p, h_pp, h_pc, h_pf, h_pl, h_pch, h_pp + h_pc + h_pf + h_pl + h_pch


def _step_herald_effects(s: dict[str, Any], single_target_dmg: float, b_dps: float, dt: float, n_hits: int) -> None:
    """Update Clear/Expedition pack mob HP, overkill, and all 5 Herald explosion triggers."""
    by, stats, monster, t, tr = s["by_name"], s["stats"], s["monster"], s["t"], s["tracker"]
    s["mob_bl"] = min(float(monster.base_life), s["mob_bl"] + b_dps * dt)
    if "Herald of Chayula" in by:
        s["mob_decay"] += _extra_field(by, "Herald of Chayula", "decay_per_hit", 108.0) * n_hits
    s["mob_hp"] -= single_target_dmg + b_dps * dt
    if s["hot_bolts"] > 0 and s["ht_hit"]:
        s["total_herald_dmg"] += s["ht_hit"].total_post_mit
        tr.on_herald_hit(t, "thunder", total_dmg=s["ht_hit"].total_post_mit, light_dmg=s["ht_hit"].post_light)
        s["hot_bolts"] -= 1
    if s["mob_hp"] > 0.0:
        return
    overkill, ts, gs = max(0.0, -s["mob_hp"]), stats.tree_stats, stats.gear_stats
    if (hb := by.get("Herald of Blood")) and s["mob_bl"] > 0.0:
        hm = math.prod((e := cat.get_support_effect(sn)).more_damage * e.more_phys * e.more_area for sn in hb.supports)
        hi = 1.0 + sum(ts.get(k, 0.0) for k in ("inc_phys", "inc_attack", "inc_area", "herald_dmg_inc")) / 100.0
        rp_v = (
            0.5
            * (
                _extra_field(by, "Herald of Blood", "phys_min", 107.0)
                + _extra_field(by, "Herald of Blood", "phys_max", 160.0)
            )
            * hi
            * hm
        )
        hd = (
            rp_v * (1.0 - mech.enemy_armour_reduction(monster.armour, rp_v)) + (0.15 + 0.002 * hb.quality) * s["mob_bl"]
        )
        s["total_herald_dmg"] += hd
        tr.on_herald_hit(t, "blood", total_dmg=hd, phys_pre_mit_dmg=rp_v)
    if (hc := by.get("Herald of Chayula")) and s["mob_decay"] > 0.0:
        hm = math.prod((e := cat.get_support_effect(sn)).more_damage * e.more_area for sn in hc.supports)
        hi = 1.0 + sum(ts.get(k, 0.0) for k in ("inc_chaos", "inc_attack", "inc_area", "herald_dmg_inc")) / 100.0
        hcr = min(1.0, 0.14 * (1.0 + (ts.get("crit_chance_inc", 0.0) + gs.get("crit_chance_inc", 0.0)) / 100.0))
        s["total_herald_dmg"] += s["mob_decay"] * hi * hm * (1.0 + hcr) * max(0.0, 1.0 - monster.chaos_res)
    if s["hi_hit"] and t < tr.freeze_until_t:
        s["total_herald_dmg"] += s["hi_hit"].total_post_mit
        tr.on_herald_hit(t, "ice", total_dmg=s["hi_hit"].total_post_mit, cold_dmg=s["hi_hit"].post_cold)
    if "Herald of Thunder" in by and (tr._shock_prob_fast(t) if tr.shock_events else 0.0) > 0.0:
        s["hot_bolts"] = s["ht_bolt_count"]
    if "Herald of Ash" in by and overkill >= 0.20 * float(monster.base_life):
        wither_dot = 1.0 + 0.05 * len(s["wither_stacks"])
        s["ignite_instances"].append(
            (
                t,
                t + 5.0,
                0.20 * (_extra_field(by, "Herald of Ash", "overkill_pct", 49.0) / 100.0) * overkill * wither_dot,
            )
        )
    s["mob_hp"], s["mob_bl"], s["mob_decay"] = s["pack_mob_hp"], 0.0, 0.0


def _build_timeline_report(s: dict[str, Any]) -> TimelineReport:
    dur_s, tr = s["dur_s"], s["tracker"]
    if s["stats"].blood_magic:
        s["mana_ledger"].advance_to(dur_s)
    if not s["has_life_drain"]:
        s["life_ledger"].advance_to(dur_s)

    total_ign = 0.0
    if s["ignite_instances"]:
        ign_s = sorted(s["ignite_instances"], key=lambda x: x[0])
        pts = sorted(
            {
                0.0,
                dur_s,
                *(max(0.0, min(dur_s, a)) for a, _, _ in ign_s),
                *(max(0.0, min(dur_s, b)) for _, b, _ in ign_s),
            }
        )
        lo_i, n_ign = 0, len(ign_s)
        for u, v in itertools.pairwise(pts):
            if v - u <= 1e-9:
                continue
            mid = 0.5 * (u + v)
            while lo_i < n_ign and ign_s[lo_i][1] <= mid:
                lo_i += 1
            best = 0.0
            for j in range(lo_i, n_ign):
                a, b, dv = ign_s[j]
                if a > mid:
                    break
                if mid < b and dv > best:
                    best = dv
            total_ign += best * (v - u)

    tot_dot = s["total_bleed_dmg"] + total_ign
    m_rep = s["mana_ledger"].report(min_pool_pct_gate=0.0, allow_oom=False)
    l_rep = s["life_ledger"].report(min_pool_pct_gate=0.0, allow_oom=False)
    sl_rep = s["life_ledger"].report(min_pool_pct_gate=50.0, allow_oom=False)
    m_inflow = (
        m_rep.total_regen_effective
        + m_rep.total_leech_effective
        + m_rep.total_on_hit_effective
        + m_rep.total_flask_effective
        + m_rep.total_recoup_effective
    )
    steady_mana = (
        s["stats"].blood_magic
        or s["is_campaign"]
        or m_rep.min_pct_exact >= 15.0
        or m_rep.total_spent <= 1e-9
        or m_inflow >= 0.95 * m_rep.total_spent
    )
    mana_ok = True if s["stats"].blood_magic else bool(m_rep.is_sustainable and steady_mana)
    sl_inflow = (
        sl_rep.total_regen_effective
        + sl_rep.total_leech_effective
        + sl_rep.total_on_hit_effective
        + sl_rep.total_flask_effective
        + sl_rep.total_recoup_effective
    )
    self_drain_ok = bool(
        l_rep.is_sustainable
        and (sl_rep.min_pct_exact >= 50.0 or (sl_rep.total_spent > 0.0 and sl_inflow >= sl_rep.total_spent - 1e-6))
    )
    fu = tr._integrate_windows_union(tr.freeze_windows, 0.0, dur_s) / dur_s if tr.freeze_windows else 0.0
    cu = tr._integrate_windows_union(tr.chill_windows, 0.0, dur_s) / dur_s if tr.chill_windows else 0.0
    su = tr._integrate_queue(tr.shock_events, 8.0, 0.0, dur_s) / dur_s if tr.shock_events else 0.0
    iu = tr._integrate_queue(tr.ignite_events, 5.0, 0.0, dur_s) / dur_s if tr.ignite_events else 0.0
    r1 = (
        s["context"],
        dur_s,
        (s["total_direct_dmg"] + tot_dot + s["total_herald_dmg"]) / dur_s,
        s["total_direct_dmg"] / dur_s,
    )
    r2 = (tot_dot / dur_s, s["total_bleed_dmg"] / dur_s, total_ign / dur_s, s["total_herald_dmg"] / dur_s)
    r3 = (int(s["impales_inflicted"]), int(s["impales_extracted"]), s["jagged_area"] / dur_s, fu, cu, su, iu)
    r4 = (
        s["fmark_active_s"] / dur_s,
        round(s["mana_rem_exp"]),
        s["archon_active_s"] / dur_s,
        s["archon_cast_s"],
        s["wb_active_s"] / dur_s,
    )
    r5 = (int(s["meg_blocked"]), int(s["combo_blocked"]), s["max_rage_reached"], bool(s["ws3_engage_parried"]))
    r6 = (
        mana_ok,
        l_rep.is_sustainable,
        self_drain_ok,
        sl_rep.min_pct_exact,
    )
    return TimelineReport(
        *r1, *r2, *r3, *r4, *r5, *r6, s["breach_area"] / dur_s, s["frenzy_uptime_s"] / dur_s, m_rep, l_rep, sl_rep
    )


def _build_skill_meta(
    eq_k: EquippedSkill,
    stats: ResolvedWeaponSetStats,
    aoe_base: float,
    tree_maim: bool,
    rage_lin: bool,
    cannot_freeze_sup: bool,
) -> tuple[Any, ...]:
    sp_k = cat.load_skill_spec(eq_k.name)
    sups_k = [cat.get_support_effect(sn) for sn in eq_k.supports]
    burg = next((se for se in sups_k if se.burgeon_per_s > 0.0), None) if sp_k.is_channel else None
    eff_aoe = max(0.35, (1.0 + aoe_base + sum(se.inc_aoe for se in sups_k)) * math.prod(se.more_aoe for se in sups_k))
    aoe_cov = eff_aoe if eff_aoe < 1.0 else math.sqrt(eff_aoe)
    eff_lv = _effective_gem_lv(eq_k, sp_k, stats)
    t_lv = max(0.0, min(1.0, (eff_lv - sp_k.min_level) / max(1.0, 20.0 - sp_k.min_level)))
    sa_m = ke_m = None
    if sp_k.shade_dash_ad_range is not None:
        sr, (lo, hi) = sp_k.row_at(eff_lv), sp_k.shade_dash_ad_range
        rat = (sr.extra_fields.get("shade_dash_ad_pct") or (lo + (hi - lo) * t_lv)) / max(1.0, sr.ad_pct)
        extra_lim = sum(se.extra_limit for se in sups_k)
        shade_cnt = 1.0 + float(extra_lim)
        sa_m = (
            ((5.0 / 3.0) + (2.0 / 3.0) * rat * shade_cnt)
            if stats.loadout.is_dual_wield
            else (1.0 + (1.0 / 3.0) * rat * shade_cnt)
        )
    if sp_k.kill_explosion_ad_range is not None:
        lo, hi = sp_k.kill_explosion_ad_range
        ke_m = ((lo + (hi - lo) * t_lv) / max(1.0, sp_k.row_at(eff_lv).ad_pct)) * 1.5 * aoe_cov
    r1 = (sp_k, sups_k, burg is not None, (burg.burgeon_per_s, burg.burgeon_cap) if burg else (0.0, 0.0))
    r2 = (
        any(se.execute_low_life_more > 1.0 for se in sups_k),
        any(se.open_wound_phys_taken_inc > 0.0 for se in sups_k),
        any(se.biting_frost_consume_more > 1.0 for se in sups_k),
        bool(tree_maim and any(se.always_maim for se in sups_k)),
        rage_lin,
        any(se.rage_below_max_inc_as > 0.0 for se in sups_k),
        any(se.cannot_extract_impale for se in sups_k),
    )
    i0 = _skill_can_inflict_impale(eq_k, stats, is_empowered=False)
    i1 = _skill_can_inflict_impale(eq_k, stats, is_empowered=True)
    hf = sc.HitSourceFlags(can_freeze=not cannot_freeze_sup, source_skill=sp_k.name)
    sup_rage = sum(se.rage_on_melee_hit for se in sups_k)
    return (*r1, *r2, i0, i1, hf, aoe_cov, sa_m, ke_m, sup_rage)


def simulate_timeline(
    state: BuildState,
    stats: ResolvedWeaponSetStats,
    context: CombatContext,
    *,
    ws3_stats: ResolvedWeaponSetStats | None = None,
) -> tuple[TimelineReport, HitBreakdown | None]:
    """Run the single unified chronological combat simulator for Boss, Clear, or Expedition."""
    monster = _monster_for_context(state.stage, context)
    dur_s = (25.0 if state.stage.is_campaign else 48.0) if context == "boss" else (16.0 if context == "clear" else 24.0)
    s = _select_timeline_skills(state, stats, monster, context, dur_s, ws3_stats)
    if s is None:
        return TimelineReport(context=context, duration_s=dur_s), None

    by, primary, tracker = s["by_name"], s["primary"], s["tracker"]
    mana_lf, life_lf, pack_hp = stats.mana_leech_pct / 100.0, stats.life_leech_pct / 100.0, s["pack_mob_hp"]
    ts, gs = stats.tree_stats, stats.gear_stats
    tree_maim = ts.get("inc_dmg_vs_maimed", 0.0) != 0.0
    rage_lin = ts.get("inc_phys_per_10_rage", 0.0) == 0.0 and ts.get("fire_dmg_pct_per_rage", 0.0) == 0.0
    aoe_base = (ts.get("inc_aoe", 0.0) + gs.get("inc_aoe", 0.0)) / 100.0
    ms_cov = max(0.70, min(1.45, 1.0 + stats.move_speed_pct / 100.0))
    meta_cache: dict[int, tuple[Any, ...]] = {}

    def _get_meta(eq_k: EquippedSkill) -> tuple[Any, ...]:
        if (m := meta_cache.get(id(eq_k))) is None:
            m = _build_skill_meta(eq_k, stats, aoe_base, tree_maim, rage_lin, s["cannot_freeze_sup"])
            meta_cache[id(eq_k)] = m
        return m

    p_meta = _get_meta(primary)
    first_hit: HitBreakdown | None = None

    while s["t"] < dur_s - 1e-9:
        t = s["t"]
        for dq_k in ("jagged_shards", "breach_flames", "wither_stacks"):
            while s[dq_k] and s[dq_k][0] <= t + 1e-9:
                s[dq_k].popleft()
        if "Withering Presence" in by:
            while t >= s["next_wither_t"] - 1e-9:
                if len(s["wither_stacks"]) >= 10:
                    s["wither_stacks"].popleft()
                s["wither_stacks"].append(s["next_wither_t"] + s["wp_dur"])
                s["next_wither_t"] += s["wp_int"]
        if "Into the Breach" in by and t >= s["next_breach_t"] - 1e-9:
            s["breach_flames"].append(t + 25.0)
            s["next_breach_t"] = t + s["breach_int"]
        if "Charge Regulation" in by and t >= s["next_cr_t"] - 1e-9:
            s["frenzy"], s["next_cr_t"] = max(0, s["frenzy"] - 1), s["next_cr_t"] + 10.0
        if _step_utility_casts(s):
            continue

        active_eq: EquippedSkill | None = primary
        meg_ready, combo_used, blocked = True, False, False
        if s["meginord_sup"] and s["glory"]["Meginord"] < s["meginord_sup"].requires_glory - 1e-9:
            meg_ready, blocked = False, True
            s["meg_blocked"] += 1
        elif s["combo_sup"] and s["combo"] < s["combo_sup"].combo_cost:
            blocked = True
            s["combo_blocked"] += 1
        elif p_meta[0].requires_frenzy_charges > 0 and s["frenzy"] < p_meta[0].requires_frenzy_charges:
            blocked = True
        if blocked:
            if s["feeder"] is None:
                s["t"] += min(0.50, dur_s - t)
                s["advance"]()
                continue
            active_eq = s["feeder"]
        else:
            if s["meginord_sup"]:
                s["glory"]["Meginord"] -= s["meginord_sup"].requires_glory
            if s["combo_sup"]:
                combo_used, s["combo"] = True, s["combo"] - s["combo_sup"].combo_cost
            elif s["extractor"] and len(s["impale_stacks"]) >= 2:
                ext_sp = cat.load_skill_spec(s["extractor"].name)
                if ext_sp.requires_frenzy_charges == 0 or s["frenzy"] >= ext_sp.requires_frenzy_charges:
                    active_eq = s["extractor"]

        assert active_eq is not None
        meta = p_meta if active_eq is primary else _get_meta(active_eq)
        a_spec, _, has_burg, _, uses_ll, uses_bl, uses_frz = meta[:7]
        cannot_ext, imp_no, imp_emp, hflags, aoe_cov, sa_m, ke_m, active_sup_rage = meta[10:18]

        rf_ok = True
        if active_eq is primary and (rfs := s["rageforged_sup"]):
            if s["rage"] < rfs.rageforged_rage_cost:
                rf_ok = False
            else:
                s["rage"] -= rfs.rageforged_rage_cost * (1.0 - rfs.rageforged_free_chance)

        wither_st = len(s["wither_stacks"]) if "Withering Presence" in by else 0
        wither_dot_mult = 1.0 + 0.05 * wither_st
        archon_on = "Archon of Chayula" in by and t < s["archon_until"]
        banner_on = "War Banner" in by and t < s["wb_until"]
        emp_fire = s["ic_fire"] if s["empowered_left"] > 0 else 0.0
        s["empowered_left"] = max(0, s["empowered_left"] - 1)
        if "Freezing Mark" in by and tracker.freeze_count > s["prev_frz_cnt"]:
            s["prev_frz_cnt"] = tracker.freeze_count
            if t <= s["fmark_target_until"] + 1e-6:
                s["fmark_buff_until"], s["fmark_target_until"] = t + 10.0, -1.0
        fmark_on = "Freezing Mark" in by and t < s["fmark_buff_until"]
        att_m = (
            1.0 + min((39.0 + float(by["Attrition"].gem_lv)) / 100.0, int(t // 2.0) * 0.01)
            if ("Attrition" in by and context == "boss")
            else 1.0
        )
        shk_p = tracker._shock_prob_fast(t) if tracker.shock_events else 0.0
        shock_m = round(1.0 + 0.20 * shk_p, 3) if shk_p > 1e-4 else 1.0
        eff_purple = len(s["breach_flames"]) * s["breach_prob"] if "Into the Breach" in by else 0.0

        new_imp, imp_mag = imp_emp if emp_fire > 0.0 else imp_no
        ext_p = 0.0
        if s["impale_stacks"] and not (new_imp > 0 or cannot_ext):
            ext_p = s["impale_stacks"].popleft()
            s["impales_extracted"] += 1
            if "Jagged Edge" in by and len(s["jagged_shards"]) < 20:
                s["jagged_shards"].append(t + 8.0)

        is_moving = a_spec.moves_while_using or a_spec.is_travel
        if has_burg:
            as_t = ts.get("attack_speed", 0.0) + gs.get("attack_speed", 0.0) + ts.get("channelling_skill_speed", 0.0)
            raw_ch = (
                ((a_spec.attack_time_override_s or 2.666) / max(0.25, 1.0 + as_t / 100.0))
                if a_spec.resets_channel_each_cast
                else s["continuous_channel_s"]
            )
            chan_s = round(min(4.0, raw_ch), 1)
        else:
            chan_s = 0.0
            if not a_spec.is_channel:
                s["continuous_channel_s"] = 0.0

        ib_c = s["ice_bite_val"] if (s["has_ice_bite"] and t < tracker.ice_bite_until_t) else 0.0
        e_ll = ((t >= 0.65 * dur_s) if context == "boss" else (s["mob_hp"] <= 0.35 * pack_hp)) if uses_ll else False
        e_bl = (tracker.bleed_prob(t) > 0.10) if (uses_bl and tracker.bleed_events) else False
        c1 = (archon_on, emp_fire, fmark_on, ib_c, float(len(s["jagged_shards"])) if "Jagged Edge" in by else 0.0)
        c2 = (eff_purple, e_ll, e_bl, (t < tracker.freeze_until_t) if uses_frz else False, is_moving)
        c3 = (context != "boss", banner_on, meg_ready, rf_ok, combo_used, att_m, chan_s, shock_m, wither_st, ext_p)
        bh, g_sc, h_pre_p, h_pp, h_pc, h_pf, h_pl, h_pch, h_tot = _evaluate_step_hit(
            s, active_eq, meta, (*c1, *c2, *c3)
        )
        if first_hit is None and active_eq is primary:
            if g_sc == 1.0 and shock_m == 1.0 and wither_st == 0 and ext_p == 0.0:
                first_hit = bh
            else:
                pre_s = (h_pre_p, bh.pre_cold * g_sc, bh.pre_fire * g_sc, bh.pre_light * g_sc, bh.pre_chaos * g_sc)
                t1 = (bh.crit_chance, bh.crit_mult, bh.hit_chance, bh.attack_time_s, bh.mana_cost, bh.life_cost)
                t2 = (bh.is_cost_per_second, bh.lucky_phys_applied, bh.ele_to_chaos_converted)
                first_hit = HitBreakdown(bh.skill_name, *pre_s, h_pp, h_pc, h_pf, h_pl, h_pch, h_tot, *t1, *t2)

        consumed_fc = 0
        charge_strikes = 1
        charge_strike_dmg_mult = 1.0
        if a_spec.consumes_frenzy_charges and s["frenzy"] >= max(1, a_spec.requires_frenzy_charges):
            consumed_fc = int(s["frenzy"])
            per_fc = max(1, a_spec.strikes_per_frenzy_charge) + (1 if active_eq.quality >= 20 else 0)
            charge_strikes = max(1, consumed_fc * per_fc)
            charge_strike_dmg_mult = 1.0 + 0.025 * (charge_strikes - 1)
            keep_p = a_spec.keep_charge_chance_per_q * float(active_eq.quality)
            s["frenzy"] = int(consumed_fc * keep_p)

        raw_step_dt = bh.attack_time_s
        if consumed_fc > 0:
            raw_step_dt = (bh.attack_time_s / max(1.0, a_spec.charge_more_as)) * charge_strikes
        step_dt = max(0.05, raw_step_dt)
        dt = min(step_dt, dur_s - t)
        frac = dt / step_dt
        s["continuous_channel_s"] = (
            min(4.0, s["continuous_channel_s"] + dt)
            if (a_spec.is_channel and not a_spec.resets_channel_each_cast)
            else 0.0
        )
        n_hits = (a_spec.dw_hits_per_swing if stats.loadout.is_dual_wield else 1) * charge_strikes
        st_dmg = h_tot * n_hits * charge_strike_dmg_mult * frac

        if a_spec.requires_impaled_target:
            if ext_p > 0.0 and len(s["bv_blades"]) < 50:
                s["bv_blades"].append(9)
            if not s["bv_blades"] and ext_p <= 0.0:
                st_dmg = 0.0
            elif s["bv_blades"]:
                st_dmg *= 1.0 + 0.25 * min(10, len(s["bv_blades"]))
                s["bv_blades"][0] -= 1
                if s["bv_blades"][0] <= 0:
                    s["bv_blades"].popleft()
        elif sa_m is not None:
            st_dmg *= sa_m
        elif context == "boss" and a_spec.boss_overlap_hits != 1.0:
            st_dmg *= a_spec.boss_overlap_hits

        if context == "boss" and s["weakness_rem"] > 0.0 and st_dmg > 0.0:
            wp = min(s["weakness_rem"], 0.25 * st_dmg)
            s["weakness_rem"], st_dmg = s["weakness_rem"] - wp, st_dmg + wp

        if context != "boss":
            w_cov = 1.15 if is_moving else (max(0.35, 0.75 / bh.attack_time_s) if bh.attack_time_s > 0.85 else 1.0)
            bp = a_spec.base_pack_mult if a_spec.base_pack_mult is not None else (2.5 if a_spec.is_area else 1.5)
            cap_h = pack_hp * (1.25 if context == "clear" else 2.25)
            cycle_dmg = min(st_dmg, cap_h) * max(0.50, bp * aoe_cov * ms_cov * w_cov) + (
                (h_tot * ke_m * frac) if ke_m else 0.0
            )
        else:
            cycle_dmg = st_dmg

        if new_imp > 0 and h_pre_p > 0.0:
            for _ in range(min(new_imp, 20 - len(s["impale_stacks"]))):
                s["impale_stacks"].append(0.30 * h_pre_p * imp_mag)
                s["impales_inflicted"] += 1
        if s["ib_hit"] and s["imp_blade_sup"] and active_eq is primary and t >= s["next_ib_t"] - 1e-9:
            cycle_dmg += s["ib_hit"].total_post_mit
            if s["imp_blade_sup"].impaling_blade_impales > 0 and s["ib_hit"].pre_phys > 0.0:
                for _ in range(min(s["imp_blade_sup"].impaling_blade_impales, 20 - len(s["impale_stacks"]))):
                    s["impale_stacks"].append(0.30 * s["ib_hit"].pre_phys)
                    s["impales_inflicted"] += 1
            s["next_ib_t"] = t + s["imp_blade_sup"].impaling_blade_cd_s
        if s["sb_hit"] and t < s["sb_until"]:
            while s["next_sb_tick_t"] <= min(t + dt + 1e-9, s["sb_until"]):
                s["total_direct_dmg"] += s["sb_hit"].total_post_mit
                s["next_sb_tick_t"] += 0.15
        s["total_direct_dmg"] += cycle_dmg

        ail_c = h_pc + (h_pch if stats.threads_of_chaos_element == "cold" else 0.0)
        ail_f = h_pf + (h_pch if stats.threads_of_chaos_element == "fire" else 0.0)
        ail_l = h_pl + (h_pch if stats.threads_of_chaos_element == "light" else 0.0)
        if ail_c > 0.0 or ail_f > 0.0 or ail_l > 0.0 or tracker.bleed_chance > 0.0:
            tracker.on_hit_group(
                t,
                n_hits=n_hits,
                total_dmg=h_tot * n_hits,
                cold_dmg=ail_c * n_hits,
                fire_dmg=ail_f * n_hits,
                light_dmg=ail_l * n_hits,
                phys_pre_mit_dmg=h_pre_p * n_hits,
                flags=hflags,
                p_hit_crit=bh.crit_chance,
                source_skill=a_spec.name,
            )
        if ail_f > 0.0 and tracker.ignite_events:
            ig = 0.20 * ail_f * max(0.0, min(1.0, tracker._queue_prob(tracker.ignite_events, t, 5.0))) * wither_dot_mult
            if ig > 0.0:
                s["ignite_instances"].append((t, t + 5.0, ig))
        if (
            not a_spec.cannot_gain_frenzy_during_use
            and "Sniper's Mark" in by
            and t <= s["smark_target_until"]
            and bh.crit_chance > 0.0
        ):
            s["smark_crit_acc"] += bh.hit_chance * bh.crit_chance * n_hits
            if s["smark_crit_acc"] >= 1.0 - 1e-9:
                s["frenzy"] = min(5, s["frenzy"] + (3 if context == "boss" else (2 if context == "expedition" else 1)))
                s["smark_target_until"], s["smark_crit_acc"] = -1.0, 0.0

        b_dps = (tracker.active_bleed_dps(t) if tracker.bleed_events else 0.0) * wither_dot_mult
        s["total_bleed_dmg"] += b_dps * dt
        if context != "boss":
            _step_herald_effects(s, st_dmg, b_dps, dt, n_hits)

        if "Mana Remnants" in by and t >= s["next_mrem_t"] - 1e-9:
            ps, pi = tracker.ailment_probs(t) if (tracker.shock_events or tracker.ignite_events) else (0.0, 0.0)
            no_ch, no_fr = (0.0 if t < tracker.chill_until_t else 1.0), (0.0 if t < tracker.freeze_until_t else 1.0)
            if (p_sp := (1.0 - no_ch * no_fr * (1.0 - ps) * (1.0 - pi)) * bh.crit_chance) > 0.0:
                s["mana_rem_exp"] += p_sp
                s["mana_ledger"].on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=75.0 * p_sp)
                s["next_mrem_t"] = t + 2.0

        m_mult = dt if bh.is_cost_per_second else frac
        s["spend"](bh.mana_cost * m_mult, bh.life_cost * m_mult)
        if h_pp > 0.0:
            if not stats.blood_magic and mana_lf > 0.0:
                for _ in range(n_hits):
                    s["mana_ledger"].on_hit(t, total_hit=h_tot, eligible_hit=h_pp)
            if s["has_life_drain"] and life_lf > 0.0:
                for _ in range(n_hits):
                    s["life_ledger"].on_hit(t, total_hit=h_tot, eligible_hit=h_pp)

        rg = stats.rage_on_melee_hit + active_sup_rage
        if a_spec.is_melee:
            s["combo"] = min(20, s["combo"] + n_hits)
            if rg > 0 and t - s["last_rage_t"] >= 0.5 - 1e-9:
                s["rage"] = min(float(stats.max_rage), s["rage"] + rg)
                s["max_rage_reached"], s["last_rage_t"] = max(s["max_rage_reached"], s["rage"]), t

        if t - s["last_glory_t"] >= 0.5 - 1e-9:
            gg, gl = (10.0 if context == "boss" else 15.0), s["glory"]
            if "War Banner" in by:
                gl["War Banner"] = min(100.0, gl["War Banner"] + gg)
            if "Sandblast" in by and t >= s["sb_until"]:
                gl["Sandblast"] = min(100.0, gl["Sandblast"] + gg)
            if s["meginord_sup"] is not None:
                gl["Meginord"] = min(100.0, gl["Meginord"] + gg)
            if (
                "Archon of Chayula" in by
                and context == "boss"
                and h_pch > 0.0
                and not archon_on
                and t >= s["archon_rec_until"]
            ):
                gl["Archon of Chayula"] = min(100.0, gl["Archon of Chayula"] + 20.0)
            s["last_glory_t"] = t

        s["archon_active_s"] += dt if archon_on else 0.0
        s["wb_active_s"] += dt if banner_on else 0.0
        s["fmark_active_s"] += dt if fmark_on else 0.0
        s["frenzy_uptime_s"] += dt if s["frenzy"] >= 1 else 0.0
        s["jagged_area"] += len(s["jagged_shards"]) * dt
        s["breach_area"] += eff_purple * dt
        s["t"] += dt
        s["advance"]()

    return _build_timeline_report(s), first_hit


# ===========================================================================
# 5. Single Legality & Objective Evaluator (`evaluate_build_state`)
# ===========================================================================


def _phys_taken_as_fire_pct(stats: ResolvedWeaponSetStats) -> float:
    return stats.tree_stats.get("phys_taken_as_fire", 0.0) + max(
        stats.loadout.phys_taken_as_fire_pct, stats.gear_stats.get("phys_taken_as_fire", 0.0)
    )


_DEF_KEYS = _toks(
    "level life energy_shield armour evasion raw_fire_res_pct raw_cold_res_pct raw_light_res_pct raw_chaos_res_pct "
    "max_fire_res_pct max_cold_res_pct max_light_res_pct max_chaos_res_pct armour_applies_to_ele_pct "
    "deflection_pct_of_evasion phys_taken_as_fire_pct hit_conversions protect_me_from_harm chaos_inoculation "
    "mind_over_matter_pct available_mana campaign_choices monster_level monster_profile resistance_penalty_override"
)


def _compute_defense_for_ws(state: BuildState, stats: ResolvedWeaponSetStats) -> sc.DefenseSummary:
    ts, gs, is_c = stats.tree_stats, stats.gear_stats, state.stage.is_campaign
    d1 = (state.stage.char_lv, stats.max_life, stats.max_es, stats.armour, stats.evasion_pre_pmfh)
    d2 = (stats.fire_res_raw, stats.cold_res_raw, stats.light_res_raw, stats.chaos_res_raw)
    d3 = (stats.max_fire_res, stats.max_cold_res, stats.max_light_res, stats.max_chaos_res)
    d4 = (
        ts.get("armour_to_ele", 0.0) + gs.get("armour_to_ele", 0.0),
        ts.get("ev_to_deflect", 0.0) + gs.get("ev_to_deflect", 0.0),
    )
    d5 = (_phys_taken_as_fire_pct(stats), {"physical": {"chaos": 0.20}} if stats.chayulas_gift else None)
    d6 = (stats.protect_me_from_harm, stats.chaos_inoculation, 100.0 if stats.mind_over_matter else 0.0)
    d7 = (stats.max_mana if stats.mind_over_matter else 0.0, cc_mod.normalize_campaign_choices(state.campaign_choices))
    d8 = (
        state.stage.char_lv if is_c else 82,
        "standard_boss" if is_c else "pinnacle",
        mech.act_ele_res_penalty_pct(state.stage.act_num),
    )
    return sc.compute_defense_summary(**dict(zip(_DEF_KEYS, (*d1, *d2, *d3, *d4, *d5, *d6, *d7, *d8), strict=True)))


def _compute_spirit_for_ws(state: BuildState, ws_stats: ResolvedWeaponSetStats) -> sc.SpiritLedger:
    ws, act_n = ws_stats.weapon_set, state.stage.act_num
    camp_sp = 100 if act_n is None else (30 if act_n <= 2 else (60 if act_n <= 4 else 100))
    ps_skills: list[sc.PersistentSpiritSkill] = []
    for eq in state.skills:
        if not eq.enabled or ws not in eq.weapon_sets:
            continue
        sp = cat.load_skill_spec(eq.name)
        if sp.reservation_spirit <= 0 and not sp.is_persistent:
            continue
        ex = sum(cat.get_support_effect(sn).spirit_add for sn in eq.supports)
        if sp.reservation_spirit > 0 or ex > 0:
            eff = ws_stats.tree_stats.get("spirit_res_eff", 0.0) + sp.quality_res_eff_per_q * float(eq.quality) * 100.0
            ps_skills.append(sc.PersistentSpiritSkill(eq.name, float(sp.reservation_spirit), float(ex), inc_eff=eff))
    return sc.compute_spirit_ledger(
        ps_skills,
        campaign_spirit=camp_sp,
        equipment_flat_spirit=ws_stats.loadout.equipment_spirit + ws_stats.loadout.stripped_equipment_spirit,
        lead_me_through_grace=ws_stats.lead_me_through_grace,
        body_local_evasion=ws_stats.loadout.body_local_evasion,
        body_local_es=ws_stats.loadout.body_local_es,
    )


def _ascendancy_id_to_name(raw_tree: Mapping[str, Any]) -> dict[str, str]:
    return {
        str(a["id"]): str(a["name"])
        for cls in raw_tree.get("classes", ())
        for a in cls.get("ascendancies", ())
        if a.get("id") and a.get("name")
    }


@functools.lru_cache(maxsize=64)
def _cached_tree_graph(class_name: str, ascendancy_id: str, tree_root: str) -> tg.TreeGraph:
    return tg.TreeGraph(class_name=class_name, ascendancy_id=ascendancy_id, roots=[tree_root])


@functools.lru_cache(maxsize=1)
def _cached_ascendancy_id_to_name() -> dict[str, str]:
    return _ascendancy_id_to_name(tg.load_raw_tree())


@functools.lru_cache(maxsize=4096)
def _cached_rare_policy_errors(
    tier: str,
    slot: str,
    name: str,
    lines: tuple[str, ...],
    tiers: tuple[int | None, ...],
    cnt: int,
    rv: tuple[Any, ...],
) -> tuple[str, ...]:
    return tuple(
        rp.validate_rare_item_policy(
            tier,
            slot=slot,
            item_name=name,
            explicit_lines=lines,
            affix_tiers=list(tiers),
            affix_mod_count=cnt,
            affix_ranges_and_values=list(rv),
        )
    )


@functools.lru_cache(maxsize=2048)
def _cached_skill_bar_legality(
    bar_sig: tuple[tuple[str, tuple[str, ...], int, int, bool, bool, frozenset[int]], ...],
    char_lv: int,
    max_sup: int,
    max_slots: int,
) -> tuple[tuple[str, ...], int, dict[int, tuple[int, int, int]]]:
    entries = [gm.SkillBarEntry(*row) for row in bar_sig]
    slots_used, _, _ = gm.count_socketed_skill_gem_slots(entries)
    errs = tuple(
        gm.validate_skill_bar_legality(
            entries,
            char_lv=char_lv,
            max_supports_per_host=max_sup,
            max_skill_slots=max_slots,
            check_poe2db_compatibility=True,
        )
    )
    ws_reqs = {}
    for wn in (1, 2, 3):
        a, b = (
            gm.calc_global_support_reqs(entries, weapon_set=wn),
            gm.calc_per_skill_support_reqs(entries, char_lv, weapon_set=wn),
        )
        ws_reqs[wn] = (max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2]))
    return errs, slots_used, ws_reqs


def _validate_tree_ascendancy_and_disconnected(state: BuildState, violations: list[str]) -> None:
    raw_nodes, asc_names = tg.load_raw_tree()["nodes"], _cached_ascendancy_id_to_name()
    if state.asc_nodes:
        if not state.ascendancy_id:
            violations.append(f"asc_nodes allocated ({len(state.asc_nodes)}) without selecting an ascendancy_id")
        else:
            exp_name, non_start = asc_names.get(state.ascendancy_id, ""), 0
            for anid in state.asc_nodes:
                if (nd := raw_nodes.get(str(anid))) is None:
                    violations.append(f"Unknown ascendancy node {anid!r}")
                    continue
                nd_aid = str(nd.get("ascendancyId") or "")
                nd_anm = str(nd.get("ascendancyName") or asc_names.get(nd_aid, ""))
                if (nd_aid and nd_aid != state.ascendancy_id) or (not nd_aid and exp_name and nd_anm != exp_name):
                    violations.append(
                        f"Ascendancy node {anid} ({nd.get('name')}) belongs to {nd_anm or nd_aid!r}, not {exp_name or state.ascendancy_id!r}"
                    )
                non_start += 0 if nd.get("isAscendancyStart") else 1
            if non_start > state.stage.asc_pts:
                violations.append(f"Ascendancy points {non_start} > {state.stage.name} budget {state.stage.asc_pts}")

    has_mm = NODE_MANIFOLD_MASTER in {str(n) for n in state.asc_nodes}
    for ws_k in ("ws1_mastery", "ws2_mastery", "ws3_mastery"):
        if state.asc_choices.get(ws_k) and not has_mm:
            violations.append(f"{ws_k} ({state.asc_choices[ws_k]}) requires Manifold Master ({NODE_MANIFOLD_MASTER})")
    if state.disconnected_nodes and not any(
        isinstance(jw, (je.ControlledMetamorphosisJewel, je.MegalomaniacJewel)) for jw in state.jewels.values()
    ):
        violations.append(
            f"disconnected_nodes ({len(state.disconnected_nodes)}) require an unlocking radius/Megalomaniac jewel"
        )

    sh, w1, w2, w3 = (
        {str(n) for n in xs} for xs in (state.shared_nodes, state.ws1_nodes, state.ws2_nodes, state.ws3_nodes)
    )
    if (tot := len(sh) + max(len(w1), len(w2), len(w3))) > state.stage.passive_budget:
        violations.append(f"Passive points {tot} > {state.stage.name} budget {state.stage.passive_budget}")
    if not (sh or w1 or w2 or w3):
        return
    graph = _cached_tree_graph(state.spec.class_name, state.ascendancy_id, state.spec.tree_root)
    for lbl, ws_set in [("WS1", sh | w1), ("WS2", sh | w2)] + ([("WS3", sh | w3)] if w3 else []):
        if ws_set:
            vis, q = {str(state.spec.tree_root)}, deque([str(state.spec.tree_root)])
            while q:
                for nb in graph.adj.get(q.popleft(), ()):
                    if nb in ws_set and nb not in vis:
                        vis.add(nb)
                        q.append(nb)
            if ws_set - vis:
                violations.append(
                    f"{lbl} passive tree disconnected from root {state.spec.tree_root}: {len(ws_set - vis)} nodes"
                )


def _estimate_pob2_total_ehp(dsum: sc.DefenseSummary, stats: ResolvedWeaponSetStats, *, is_campaign: bool) -> float:
    base_d = 965.0 if not is_campaign else max(50.0, 12.0 * dsum.level)
    d_chaos = round(base_d / 2.5)
    total_in, ele_pen, ev_avg = 4.0 * base_d + d_chaos, (0.0 if is_campaign else 3.0), dsum.evade_chance * 0.5
    crit_eff = 1.0 + 0.05 * (1.0 - ev_avg) * 0.30

    def _ar(arm: float, dmg: float) -> float:
        return min(0.90, arm / (arm + 10.0 * dmg)) if (arm > 0.0 and dmg > 0.0) else 0.0

    p_f, p_ch = min(1.0, max(0.0, _phys_taken_as_fire_pct(stats) / 100.0)), (0.20 if stats.chayulas_gift else 0.0)
    if p_f + p_ch > 1.0:
        p_f, p_ch = p_f / (p_f + p_ch), p_ch / (p_f + p_ch)
    ele_arm, p_raw = dsum.armour * max(0.0, dsum.armour_applies_to_ele_pct) / 100.0, base_d * crit_eff
    p_phys, p_fire = p_raw * max(0.0, 1.0 - p_f - p_ch), p_raw * p_f
    f_m, c_m, l_m = (
        max(0.0, 1.0 - (r - ele_pen) / 100.0)
        for r in (dsum.net_fire_res_pct, dsum.net_cold_res_pct, dsum.net_light_res_pct)
    )
    ch_m = 0.0 if stats.chaos_inoculation else max(0.0, 1.0 - dsum.net_chaos_res_pct / 100.0)
    eh_dr = 1.0 - _ar(ele_arm, p_raw)
    t_phys = p_phys * (1.0 - _ar(dsum.effective_armour_for_phys, p_phys))
    t_fire = p_fire * (1.0 - _ar(ele_arm, p_fire)) * f_m + p_raw * eh_dr * f_m
    t_chaos = (d_chaos * crit_eff + p_raw * p_ch) * ch_m

    block_c = (
        min(75.0, max(0.0, stats.tree_stats.get("block_pct", 0.0) + stats.gear_stats.get("block_pct", 0.0))) / 100.0
    )
    mit = max(0.05, (1.0 - block_c) * (1.0 - dsum.deflect_chance * mech.BASE_DEFLECT_DR))
    non_ch, ch_hit = (t_phys + t_fire + p_raw * eh_dr * (c_m + l_m)) * mit, t_chaos * mit
    es_pool, life_pool = (
        max(0.0, dsum.energy_shield),
        (1.0 if stats.chaos_inoculation else max(1.0, dsum.mom_effective_life)),
    )
    es_rate = non_ch + (0.0 if stats.chaos_inoculation else 2.0 * ch_hit)
    hits_to_die = ((es_pool / es_rate) if (es_pool > 0.0 and es_rate > 1e-9) else 0.0) + (
        life_pool / max(1e-9, non_ch + ch_hit)
    )
    return float(hits_to_die * total_in / max(0.05, 1.0 - ev_avg))


@functools.lru_cache(maxsize=4096)
def _cached_mod_entry(table: str, mod_name: str) -> tuple[bool, int, tuple[tuple[float, float], ...]]:
    try:
        row = im.load_mod_table(table).get(mod_name)
    except (FileNotFoundError, KeyError, OSError):
        return (False, 0, ())
    if not row:
        return (False, 0, ())
    raw = str(row.get("str", ""))
    req_ilvl = int(row.get("level", 0) or 0)
    rngs = tuple((float(lo), float(hi)) for lo, hi in rp.parse_rare_mod_ranges(raw))
    return (True, req_ilvl, rngs)


def rare_item_affix_ranges_and_values(
    item: im.LiteralItem,
) -> list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]]:
    out: list[tuple[str, tuple[tuple[float, float], ...], tuple[float, ...]]] = []
    for a in item.affixes:
        found, _, rngs = _cached_mod_entry(a.table, a.mod_name)
        if found and rngs:
            out.append((a.mod_name, rngs, tuple(a.values)))
    return out


def validate_rare_affix_integrity(item: im.LiteralItem, slot: str) -> list[str]:
    """Fail-closed validation of every rare affix against Priority-1 mod tables and item ilvl."""
    errs: list[str] = []
    for a in item.affixes:
        found, req_ilvl, rngs = _cached_mod_entry(a.table, a.mod_name)
        if not found:
            errs.append(f"{slot} ({item.name}): unknown/missing mod table or affix {a.table!r}:{a.mod_name!r}")
            continue
        eff_req = max(int(a.level), req_ilvl)
        if eff_req > item.ilvl:
            errs.append(f"{slot} ({item.name}): affix {a.mod_name!r} requires ilvl {eff_req} > item ilvl {item.ilvl}")
        if rngs and len(rngs) != len(a.values):
            errs.append(
                f"{slot} ({item.name}): affix {a.mod_name!r} value count {len(a.values)} != range count {len(rngs)}"
            )
    return errs


def has_frenzy_charge_generator(state: BuildState) -> bool:
    """Return True iff the build equips an active Frenzy Charge generator."""
    for eq in state.skills:
        if not eq.enabled:
            continue
        if eq.name in ("Sniper's Mark", "Combat Frenzy", "Cull The Weak"):
            return True
    return False


def evaluate_build_state(state: BuildState) -> SimResult:
    """Evaluate ANY stage of ANY build through ONE unified Priority-1 PoE2 1.0+ engine."""
    ws1 = resolve_character_stats(state, weapon_set=1)

    def _ws_same(w: int, nodes: tuple[str, ...]) -> bool:
        return (
            state.ws1_nodes == nodes
            and f"Weapon{w}" not in state.items
            and f"Offhand{w}" not in state.items
            and state.asc_choices.get("ws1_mastery") == state.asc_choices.get(f"ws{w}_mastery")
            and all(
                (1 in e.weapon_sets) == (w in e.weapon_sets)
                for e in state.skills
                if e.enabled and (cat.load_skill_spec(e.name).is_persistent or e.role in ("spirit", "herald", "banner"))
            )
        )

    ws2_same = _ws_same(2, state.ws2_nodes)
    ws2 = replace(ws1, weapon_set=2) if ws2_same else resolve_character_stats(state, weapon_set=2)
    has_ws3 = ws1.has_manifold_master or bool(state.ws3_nodes) or "Weapon3" in state.items or "Offhand3" in state.items
    ws3_same = has_ws3 and not state.ws3_nodes and _ws_same(3, ())
    ws3 = (
        (replace(ws1, weapon_set=3) if ws3_same else resolve_character_stats(state, weapon_set=3)) if has_ws3 else None
    )

    boss_rep, boss_hit = simulate_timeline(state, ws2, "boss", ws3_stats=ws3)
    clear_rep, clear_hit = simulate_timeline(state, ws1, "clear", ws3_stats=ws3)
    exp_rep, _ = simulate_timeline(state, ws1, "expedition", ws3_stats=ws3)
    def_ws1 = _compute_defense_for_ws(state, ws1)
    def_ws2 = def_ws1 if ws2_same else _compute_defense_for_ws(state, ws2)
    sp_ws1 = _compute_spirit_for_ws(state, ws1)
    sp_ws2 = sp_ws1 if ws2_same else _compute_spirit_for_ws(state, ws2)
    sp_ws3 = (sp_ws1 if ws3_same else _compute_spirit_for_ws(state, ws3)) if ws3 else None

    violations: list[str] = []
    add_v, spec, stg = violations.append, state.spec, state.stage
    if state.ascendancy_id and state.ascendancy_id not in spec.allowed_ascendancies:
        add_v(f"Ascendancy {state.ascendancy_id!r} not in allowed {spec.allowed_ascendancies}")
    allowed_w, prices, unique_spend = set(spec.allowed_weapon_classes), cat.load_unique_market_prices(), 0.0
    for sl, it in state.items.items():
        if (ic := cat.get_base_def(it.base_name).item_class) in im.WEAPON_CLASSES and ic not in allowed_w:
            add_v(f"{sl} ({it.base_name}, {ic}) disallowed by {spec.build_id}")
        if it.req_lv > stg.char_lv:
            add_v(f"{sl} ({it.name}): req_lv {it.req_lv} > {stg.name} char_lv {stg.char_lv}")
        if it.ilvl > stg.ilvl_cap:
            add_v(f"{sl} ({it.name}): ilvl {it.ilvl} > {stg.name} ilvl_cap {stg.ilvl_cap}")
        if it.rarity == "Rare":
            violations.extend(validate_rare_affix_integrity(it, sl))
            aff_t, rv_t = tuple(a.affix_tier for a in it.affixes), tuple(rare_item_affix_ranges_and_values(it))
            violations.extend(
                _cached_rare_policy_errors(
                    stg.tier, sl, it.name, tuple(it.all_explicit_lines()), aff_t, len(it.affixes), rv_t
                )
            )
        elif it.rarity == "Unique":
            if stg.is_campaign:
                add_v(f"{sl} ({it.name}): traded Unique disallowed in campaign {stg.name}")
            elif it.name in prices:
                unique_spend += prices[it.name]
            elif stg.budget_cap_div is not None:
                add_v(f"{sl} ({it.name}): unpriced Unique cannot pass {stg.name} budget gate")
    if stg.budget_cap_div is not None and unique_spend > stg.budget_cap_div + 1e-6:
        add_v(f"Unique spend {unique_spend:.2f} Div > {stg.name} cap {stg.budget_cap_div:.2f} Div")
    ws_s = {1: ws1, 2: ws2, 3: ws3}
    for wn, wst in ws_s.items():
        if wst and wst.loadout.is_dual_wield:
            if not spec.dual_wield_allowed:
                add_v(f"WS{wn}: dual wielding disallowed by {spec.build_id}")
            if any(wc in _TWO_HAND_WEAPON_CLASSES for wc in wst.weapon_classes) and not wst.giants_blood:
                add_v(f"WS{wn}: dual-wielding two-handed weapons requires Giant's Blood ({KS_GIANTS_BLOOD})")
    _validate_tree_ascendancy_and_disconnected(state, violations)

    all_n = set(state.shared_nodes) | set(state.ws1_nodes) | set(state.ws2_nodes) | set(state.ws3_nodes)
    if banned := scoring.find_banned_playfeel_keystones(all_n):
        add_v(f"Banned play-feel keystones allocated: {banned}")

    has_unset = 1 if any(it.base_name == "Unset Ring" for it in state.items.values()) else 0
    max_slots = gm.BASE_SKILL_GEM_SLOTS + max(int(ws1.gear_stats.get("extra_skill_slots", 0.0)), has_unset)
    ws_map, allowed_ascs = ws_s, set(spec.allowed_ascendancies)
    if _select_primary_skill(state, "boss", 2) is None and _select_primary_skill(state, "clear", 1) is None:
        add_v("No usable active primary Attack/Spell skill equipped")

    bar_sig = []
    for eq in state.skills:
        sp = cat.load_skill_spec(eq.name)
        lv_c = max(sp.min_level, min(21, eq.gem_lv))
        bar_sig.append((eq.name, eq.supports, lv_c, eq.quality, eq.enabled, eq.is_ascendancy_granted, eq.weapon_sets))
        if not eq.enabled:
            continue
        if eq.gem_lv < sp.min_level or eq.gem_lv > 21:
            add_v(f"{eq.name}: invalid gem level {eq.gem_lv} (valid {sp.min_level}..21)")
        elif (rlv := sp.row_at(eq.gem_lv).req_lv) > stg.char_lv:
            add_v(f"{eq.name} Lv{eq.gem_lv} requires Lv{rlv} > char_lv {stg.char_lv}")
        if sp.ascendancy_owner and (
            sp.ascendancy_owner not in allowed_ascs or state.ascendancy_id != sp.ascendancy_owner
        ):
            add_v(
                f"{eq.name} granted by {sp.ascendancy_owner!r}, invalid for {spec.build_id} ({state.ascendancy_id!r})"
            )
        if sp.requires_frenzy_charges > 0 and not has_frenzy_charge_generator(state):
            add_v(
                f"{eq.name} requires {sp.requires_frenzy_charges} Frenzy Charge(s) to use, "
                "but no Frenzy Charge generator is equipped"
            )
        for wid in eq.weapon_sets:
            if (wst := ws_map.get(wid)) is None:
                continue
            if sp.weapon_classes_required:
                if not wst.weapon_classes:
                    add_v(f"{eq.name} on WS{wid} requires {sp.weapon_classes_required}, but no weapon is equipped")
                elif not cat.weapon_reqs_compatible(sp.weapon_classes_required, wst.weapon_classes):
                    add_v(f"{eq.name} on WS{wid} requires {sp.weapon_classes_required}, equipped {wst.weapon_classes}")
            if sp.special_flags.get("requires_dual_wield") and not wst.loadout.is_dual_wield:
                off_it = state.items.get(f"Offhand{wid}")
                off_ic = cat.get_base_def(off_it.base_name).item_class if off_it else ""
                if not (sp.special_flags.get("allows_parrying_shield") and off_ic in ("Bucklers", "Shields")):
                    add_v(f"{eq.name} on WS{wid} requires Dual Wielding")
        for sn in eq.supports:
            se = cat.get_support_effect(sn)
            if se.is_lineage and not stg.allow_lineage:
                add_v(f"{eq.name}: Lineage support {sn!r} disallowed in {stg.name}")
            if se.tier is not None and se.tier > stg.max_support_tier:
                add_v(f"{eq.name}: support {sn!r} tier {se.tier} > {stg.name} cap {stg.max_support_tier}")
            if se.requires_limit_skill and not sp.has_limit:
                add_v(f"{eq.name}: {sn!r} only supports skills with a Limit")

    bar_errors, slots_used, ws_gem_reqs = _cached_skill_bar_legality(
        tuple(bar_sig), stg.char_lv, max(0, stg.max_links - 1), max_slots
    )
    if slots_used > max_slots:
        add_v(f"Skill gem slots {slots_used} > cap {max_slots}")
    for lbl, sp_l in (("WS1", sp_ws1), ("WS2", sp_ws2), ("WS3", sp_ws3)):
        if sp_l and not sp_l.is_legal:
            add_v(f"{lbl} Spirit over-reserved: {sp_l.total_reserved:.0f} > {sp_l.total_capacity:.0f}")
    violations.extend(bar_errors)

    zero_margin = 0
    for wn, wst in ((1, ws1), (2, ws2), (3, ws3)):
        if wst is None:
            continue
        gs_r, gd_r, gi_r = ws_gem_reqs[wn]
        rs, rd, ri = max(gs_r, wst.loadout.req_str), max(gd_r, wst.loadout.req_dex), max(gi_r, wst.loadout.req_int)
        if wst.strength < rs or wst.dexterity < rd or wst.intelligence < ri:
            add_v(f"WS{wn} attributes ({wst.strength}/{wst.dexterity}/{wst.intelligence}) < req ({rs}/{rd}/{ri})")
        elif wn in (1, 2):
            zero_margin += (
                (rs > 0 and wst.strength == rs) + (rd > 0 and wst.dexterity == rd) + (ri > 0 and wst.intelligence == ri)
            )

    for lbl, rep in (("Boss", boss_rep), ("Clear", clear_rep), ("Expedition", exp_rep)):
        if not rep.mana_ok:
            add_v(f"{lbl} mana unsustainable")
        if not rep.self_drain_ok:
            add_v(f"{lbl} self-life drain unsustainable (min={rep.min_self_life_pct:.1f}%)")
    if (
        any(it.name == "Soul Tether" for it in state.items.values())
        and ws1.life_leech_pct <= 0.0
        and ws2.life_leech_pct <= 0.0
    ):
        add_v("Soul Tether equipped with 0% Life Leech")
    if any(e.enabled and e.name == "Jagged Edge" for e in state.skills):
        has_wc = any(x.enabled and cat.load_skill_spec(x.name).is_warcry for x in state.skills)
        has_imp = bool(ws1.belmunds_bane_impales or ws2.belmunds_bane_impales) or any(
            _skill_can_inflict_impale(e, ws2, is_empowered=has_wc)[0] > 0
            or any(cat.get_support_effect(sn).impaling_blade_impales > 0 for sn in e.supports)
            for e in state.skills
            if e.enabled
        )
        if not has_imp:
            add_v("Jagged Edge equipped without any Impale source")
    if (
        stg.tier in ("late", "chase")
        and not ws2.chaos_inoculation
        and max(ws2.life_regen_s, ws2.life_leech_pct, ws2.ghost_dance_es_regen_s) <= 0.0
    ):
        add_v(f"{stg.name} requires continuous boss Life/ES recovery")
    elif stg.tier in ("late", "chase") and ws2.chaos_inoculation and ws2.max_es <= 0.0:
        add_v(f"{stg.name} Chaos Inoculation requires non-zero Energy Shield")

    pob_ehp_est = min(
        _estimate_pob2_total_ehp(def_ws1, ws1, is_campaign=stg.is_campaign),
        _estimate_pob2_total_ehp(def_ws2, ws2, is_campaign=stg.is_campaign),
    )
    if stg.require_ele_res_cap:
        for lbl, ds in (("WS1", def_ws1), ("WS2", def_ws2)):
            for rnm, rv in (
                ("Fire", ds.net_fire_res_pct),
                ("Cold", ds.net_cold_res_pct),
                ("Light", ds.net_light_res_pct),
            ):
                if rv < 75.0 - 1e-6:
                    add_v(f"{lbl} {rnm} Res {rv:.1f}% < 75%")
    if stg.min_pob_ehp > 0.0 and pob_ehp_est < stg.min_pob_ehp:
        add_v(f"Estimated PoB EHP {pob_ehp_est:.0f} < {stg.name} floor {stg.min_pob_ehp:.0f}")

    pen = 2.0 * len(violations) + 0.40 * zero_margin
    if stg.is_campaign:
        nudge = (0.03 * math.log(max(200.0, pob_ehp_est))) if (stg.act_num or 1) >= 2 else 0.0
        obj = 0.50 * math.log(max(1.0, boss_rep.dps)) + 0.50 * math.log(max(1.0, clear_rep.dps)) + nudge - pen
    else:
        ref = stg.min_pob_ehp if stg.min_pob_ehp > 0.0 else (4500.0 if stg.tier == "early" else 7500.0)
        hr: tuple[float, ...] = (pob_ehp_est / ref,) if stg.min_pob_ehp > 0.0 else (min(1.5, pob_ehp_est / ref),)
        ehp_em = 0.0 if stg.min_pob_ehp > 0.0 else 0.06 * math.log(max(500.0, pob_ehp_est))
        obj = (
            scoring.compute_unified_endgame_objective(
                boss_rep.dps, clear_rep.dps, exp_rep.dps, def_headroom_ratios=hr, floor_penalty=pen
            )
            + ehp_em
        )

    sr1 = (len(violations) == 0, violations, ws1, ws2, ws3, boss_rep, clear_rep, exp_rep, def_ws1, def_ws2)
    sr2 = (ws1.wind_dancer_ev_mult, ws1.ghost_dance_es_regen_s, sp_ws1, sp_ws2, sp_ws3, slots_used, max_slots)
    return SimResult(*sr1, *sr2, pob_ehp_est, obj, boss_hit, clear_hit)
