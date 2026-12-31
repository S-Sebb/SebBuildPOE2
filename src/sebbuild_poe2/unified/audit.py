"""Built-in 4-pillar pre-deploy auditor for the unified PoE2 1.0+ build engine.

Audits any ``UnifiedBuildResults`` (plus optional exported `.build` / PoB2 XML artifacts) across:
  - **Pillar 1 — Legality, Sanity & Priority-1 Mechanics**:
      fresh ``evaluate_build_state`` legality, ``core.roll_policy`` on every rare/unique/jewel,
      attribute deficits & campaign/early/mid safety margins, Late/Chase 75% Ele Res, Spirit caps,
      dead/stray passive leaves, dead archetype-mismatched passives (e.g. Parry without Parry),
      unenabled conditional payoffs (Malice without Empower, Jagged Edge without Impale, Combo
      Finisher without Combo), and ``self_drain_ok``.
  - **Pillar 2 — Optimality & Dead-Capacity**:
      independent ``StageOptimalityAudit`` verification (passive 1-for-1 + support 1-swap),
      unspent ``>= 10`` Spirit when a legal beneficial persistent Spirit support or Spirit skill
      fits, and unused primary gem links when a legal support strictly improves score.
  - **Pillar 3 — Playfeel & Ergonomics**:
      Boss & Clear mana/life sustain & 0 failed casts, active clear button bloat check, movement
      speed sanity, and monotonic respec bounds across consecutive stages.
  - **Pillar 4 — Export & Prose/Tooltip Consistency**:
      Draft 2020-12 `.build` schema validation, balanced ``{}`` braces, description ``<= 8`` lines,
      valid PoB2 XML parsing, and zero-drift prose verification catching stale skill/unique names
      or mislabeled Weapon Set I/II/III assignments in both EN and ``zh_TW``.
"""

from __future__ import annotations

import copy
import functools
import inspect
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import jsonschema

from sebbuild_poe2.core import campaign_choices as cc_mod
from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import exact_polish as ep
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _paths
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import scoring
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import support_families as sf
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import build_intel, sim
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import unique_primitives as up

__all__ = [
    "AuditFinding",
    "Severity",
    "UnifiedAuditReport",
    "audit_unified_results",
]

Severity = Literal["CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO"]

_FAIL_SEVERITIES: frozenset[str] = frozenset({"CRITICAL", "HIGH"})

_TWO_HAND_WEAPON_CLASSES: frozenset[str] = im.TWO_HAND_WEAPON_CLASSES
_ONE_HAND_WEAPON_CLASSES: frozenset[str] = im.ONE_HAND_WEAPON_CLASSES
_INNATE_SOCKET_UNIQUES: frozenset[str] = frozenset({"Morior Invictus", "Atziri's Splendour", "Darkness Enthroned"})


@dataclass(frozen=True)
class AuditFinding:
    """Single structured audit finding emitted by ``audit_unified_results``."""

    pillar: int
    severity: Severity
    stage: str
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class UnifiedAuditReport:
    """Complete 4-pillar audit verdict (``passed`` is False whenever any CRITICAL or HIGH finding exists)."""

    passed: bool
    findings: list[AuditFinding] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def findings_by_pillar(self, pillar: int) -> list[AuditFinding]:
        return [f for f in self.findings if f.pillar == pillar]

    def findings_with_code(self, code: str) -> list[AuditFinding]:
        return [f for f in self.findings if f.code == code]


# ===========================================================================
# Pillar 1 — Legality, Sanity & Priority-1 Mechanics
# ===========================================================================


def _has_attack_empowering_warcry(st: sim.BuildState) -> bool:
    """Return True iff an enabled real attack-empowering warcry (Infernal Cry) is present."""
    for eq in st.skills:
        if not eq.enabled:
            continue
        sp = cat.load_skill_spec(eq.name)
        if eq.name == "Infernal Cry" or bool(sp.special_flags.get("empowers_attacks")):
            return True
    return False


def _has_valid_impale_source(
    st: sim.BuildState,
    fresh_sim: sim.SimResult,
    has_empower: bool,
) -> bool:
    """Delegate to ``sim.has_valid_impale_source`` when present, else exact defensive fallback."""
    shared_fn = getattr(sim, "has_valid_impale_source", None)
    if callable(shared_fn):
        for args in ((st, fresh_sim), (st,), (fresh_sim,)):
            try:
                return bool(shared_fn(*args))
            except TypeError:
                continue

    enabled = [eq for eq in st.skills if eq.enabled]
    direct = any((sp := cat.load_skill_spec(eq.name)).impales_on_hit > 0 and not sp.cannot_impale for eq in enabled)
    support = any(
        (se := cat.get_support_effect(sn)).impales_on_hit > 0 or se.impaling_blade_impales > 0
        for eq in enabled
        for sn in eq.supports
    )
    ws_stats = [fresh_sim.ws1_stats, fresh_sim.ws2_stats]
    ws3_stats = getattr(fresh_sim, "ws3_stats", None)
    if ws3_stats is not None:
        ws_stats.append(ws3_stats)
    bane = any(getattr(s, "belmunds_bane_impales", 0) > 0 for s in ws_stats)
    ws_masteries = {str(st.asc_choices.get(k, "")) for k in ("ws1_mastery", "ws2_mastery", "ws3_mastery")}
    malice = sim.NODE_MASTERY_MALICE in ws_masteries or any(
        getattr(s, "empowered_attacks_impale", False) for s in ws_stats
    )
    return bool(direct or support or bane or (malice and has_empower))


def _is_cultivated_item(it: Any) -> bool:
    return bool(
        float((getattr(it, "computed_global", None) or {}).get("_unique_is_cultivated", 0.0) or 0.0) > 0.0
        or "cultivated" in str(getattr(it, "notes", "") or "").lower()
    )


def _validate_equipped_unique_rolls(it: Any, tier: str) -> list[str]:
    """Validate numeric rolls of an equipped Unique item generically from ``uniques_engine.load_uniques_catalog()``.

    Derives ``(min—max)`` range checks directly from Priority-1 ``data/poe2db_1.0/uniques_1.0.json``
    mod templates instead of maintaining hardcoded per-unique regex tables.
    """
    from sebbuild_poe2.unified import uniques_engine as ue_mod

    eff_tier = str(tier).strip().lower()
    if eff_tier not in rp.TIERS:
        eff_tier = "early"
    cat_entry = _cached_unique_catalog().get(str(it.name))
    if not cat_entry:
        return []
    imp_tmpls = [str(ln).strip() for ln in (cat_entry.get("implicit_lines") or ()) if "(" in str(ln) and ")" in str(ln)]
    exp_tmpls = [str(ln).strip() for ln in (cat_entry.get("explicit_lines") or ()) if "(" in str(ln) and ")" in str(ln)]
    is_cult = _is_cultivated_item(it)
    if is_cult and cat_entry.get("cultivated_pool"):
        cult_tmpls = [
            str(ln).strip()
            for pool_e in cat_entry["cultivated_pool"]
            if isinstance(pool_e, Mapping)
            for ln in (pool_e.get("added_mods") or ())
            if "(" in str(ln) and ")" in str(ln)
        ]
        exp_tmpls = [*cult_tmpls, *exp_tmpls]
    if not imp_tmpls and not exp_tmpls:
        return []
    imp_item_lines = [str(ln).strip() for ln in (it.implicit_lines_override or ())]
    exp_item_lines = [str(ln).strip() for ln in it.all_explicit_lines()]
    rng_re = re.compile(r"\(([-+]?\d+(?:\.\d+)?)\s*[-—–]\s*([-+]?\d+(?:\.\d+)?)\)")
    rolls: list[rp.UniqueRoll] = []

    def _collect_section(tmpls: list[str], item_lines: list[str]) -> None:
        used_idx: set[int] = set()
        for t_ln in tmpls:
            if rng_re.search(t_ln) is None:
                continue
            parts = rng_re.split(t_ln)
            pat_parts: list[str] = ["^"]
            bounds: list[tuple[float, float]] = []
            i = 0
            while i < len(parts):
                pat_parts.append(re.escape(parts[i]))
                if i + 2 < len(parts):
                    lo_v, hi_v = float(parts[i + 1]), float(parts[i + 2])
                    bounds.append((min(lo_v, hi_v), max(lo_v, hi_v)))
                    pat_parts.append(r"([-+]?\d+(?:\.\d+)?)")
                i += 3
            pat_parts.append("$")
            pat = re.compile("".join(pat_parts), re.IGNORECASE)
            for idx_ln, ln in enumerate(item_lines):
                if idx_ln in used_idx:
                    continue
                m = pat.match(ln)
                if m is None:
                    continue
                used_idx.add(idx_ln)
                for idx_b, (lo_b, hi_b) in enumerate(bounds):
                    val_b = float(m.group(idx_b + 1))
                    # Discrete 2-value and constant rolls are handled natively by `rp.validate_unique_rolls`.
                    rolls.append(
                        rp.UniqueRoll(
                            f"{t_ln[:32]}#{idx_b}",
                            val_b,
                            lo_b,
                            hi_b,
                            higher_is_better=not ue_mod.is_inverted_downside_line(t_ln),
                        )
                    )
                break

    # Match implicit templates strictly against implicit lines and explicit templates strictly against explicit lines
    # so e.g. Berek's Pass implicit `+(12-16)%` never collides with explicit `+(10-20)%` Fire and Cold Resistances.
    _collect_section(imp_tmpls, imp_item_lines)
    _collect_section(exp_tmpls, exp_item_lines)
    item_lines = [*exp_item_lines, *imp_item_lines]
    # Keep Mageblood charm_slots / duplicate_effect named checks authoritative through roll_policy.
    if it.name == "Mageblood":
        mb_vals: dict[str, float] = {}
        for ln in item_lines:
            if m_cs := re.match(r"^Has (\d+) Charm Slots?$", ln, re.IGNORECASE):
                mb_vals["charm_slots"] = float(m_cs.group(1))
            elif m_de := re.match(r"^All Mage's Legacies have (\d+(?:\.\d+)?)% increased effect", ln, re.IGNORECASE):
                mb_vals["duplicate_effect"] = float(m_de.group(1))
        if mb_vals:
            return rp.validate_named_unique(it.name, mb_vals, eff_tier)
    _ = ue_mod  # ensure uniques_engine imported cleanly for catalog cache
    justified_rolls: list[str] = []
    if it.name == "Constricting Command" and eff_tier in ("late", "chase"):
        justified_rolls = [r.name for r in rolls if "fewer enemies" in r.name.lower()]
    return rp.validate_unique_rolls(it.name, rolls, eff_tier, justified=justified_rolls) if rolls else []


@functools.lru_cache(maxsize=1)
def _cached_unique_catalog() -> dict[str, Mapping[str, Any]]:
    from sebbuild_poe2.unified import uniques_engine as ue_mod

    return dict(ue_mod._load_uniques_catalog_cached())


def _audit_pillar_1_legality(
    sr: opt.UnifiedStageResult,
    fresh_sim: sim.SimResult | None,
    findings: list[AuditFinding],
    *,
    graph: tg.TreeGraph | None = None,
) -> None:
    st = sr.state
    stage = st.stage
    sname = stage.name

    # 1.1 Simulator legality & violations
    if fresh_sim is not None and (not fresh_sim.legal or fresh_sim.violations):
        for vmsg in fresh_sim.violations or ["sim.legal is False"]:
            code = (
                "ELE_RES_UNCAP"
                if "Res " in vmsg and "< 75%" in vmsg
                else (
                    "ILVL_EXCEEDED"
                    if "ilvl " in vmsg and "ilvl_cap" in vmsg
                    else (
                        "SPIRIT_OVERRESERVED"
                        if "Spirit over-reserved" in vmsg
                        else (
                            "ATTR_DEFICIT"
                            if "attributes (" in vmsg
                            else ("SELF_DRAIN_FAIL" if "self-life drain" in vmsg else "SIM_VIOLATION")
                        )
                    )
                )
            )
            findings.append(AuditFinding(1, "CRITICAL", sname, code, vmsg))

    # 1.1b Weapon handedness legality across all weapon sets (Weapon{w}/Offhand{w})
    _GB_ALLOWED_2H_CLASSES: frozenset[str] = frozenset({"Two Hand Axes", "Two Hand Maces", "Two Hand Swords"})
    _has_bringer = any(it is not None and it.name == "The Bringer of Rain" for it in st.items.values())
    _has_fc_gb = any(
        isinstance(j, je.FleshCrucibleJewel) and j.keystone_name.strip().lower() == "giant's blood"
        for j in (st.jewels or {}).values()
    )
    _granted_ks_low = {str(k).strip().lower() for k in up.collect_granted_keystones(st.items)}
    if _has_bringer or _has_fc_gb or ("giant's blood" in _granted_ks_low):
        _allow_gb_ws: frozenset[int] = frozenset({1, 2, 3})
    else:
        _base_sh_disc = set(st.shared_nodes) | set(st.disconnected_nodes)
        _allow_gb_ws = frozenset(
            ws for ws in (1, 2, 3) if sim.KS_GIANTS_BLOOD in (_base_sh_disc | set(getattr(st, f"ws{ws}_nodes", ())))
        )
    for ws in (1, 2, 3):
        w_sl = f"Weapon{ws}"
        o_sl = f"Offhand{ws}"
        w_it = st.items.get(w_sl)
        o_it = st.items.get(o_sl)
        if o_it is None:
            continue
        try:
            o_cls = cat.get_base_def(o_it.base_name).item_class
        except KeyError:
            o_cls = ""
        if w_it is None and (o_cls in _ONE_HAND_WEAPON_CLASSES or o_cls == "Quivers"):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "OFFHAND_WITHOUT_MAINHAND",
                    f"{o_sl} ({o_it.name}, {o_cls}) cannot be equipped while {w_sl} is empty",
                    details={"weapon_slot": w_sl, "offhand_slot": o_sl, "offhand_class": o_cls, "weapon_set": ws},
                )
            )
        if o_cls in _TWO_HAND_WEAPON_CLASSES and not (ws in _allow_gb_ws and o_cls in _GB_ALLOWED_2H_CLASSES):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "TWO_HAND_IN_OFFHAND",
                    f"{o_sl} ({o_it.name}, {o_cls}) cannot hold a Two-Handed weapon",
                    details={"slot": o_sl, "item_class": o_cls, "weapon_set": ws},
                )
            )
        if w_it is not None:
            try:
                w_cls = cat.get_base_def(w_it.base_name).item_class
            except KeyError:
                w_cls = ""
            if (
                w_cls in _TWO_HAND_WEAPON_CLASSES
                and not (w_cls == "Bows" and o_cls == "Quivers")
                and not (ws in _allow_gb_ws and w_cls in _GB_ALLOWED_2H_CLASSES)
            ):
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "TWO_HAND_WITH_OFFHAND",
                        f"{w_sl} ({w_it.name}, {w_cls}) cannot be paired with {o_sl} ({o_it.name}, {o_cls})",
                        details={
                            "weapon_slot": w_sl,
                            "weapon_class": w_cls,
                            "offhand_slot": o_sl,
                            "offhand_class": o_cls,
                            "weapon_set": ws,
                        },
                    )
                )

    # 1.1c Unique slot-restriction pairings (e.g. "Can't use Body Armour", "Can't use other Rings")
    _ring1_eq = st.items.get("Ring1") is not None
    _ring2_eq = st.items.get("Ring2") is not None
    _slot_restr_rules: tuple[tuple[tuple[str, ...], str, str], ...] = (
        (("can't use body armour",), "BodyArmour1", "Body Armour"),
        (("can't use helmet", "can't use helmets"), "Helm1", "Helmet"),
        (("can't use gloves",), "Gloves1", "Gloves"),
        (("can't use boots",), "Boots1", "Boots"),
    )
    for sl_u, it_u in st.items.items():
        if not it_u.unique_lines:
            continue
        low_ulines = [str(ln).lower() for ln in it_u.unique_lines]
        for markers, forbidden_sl, label in _slot_restr_rules:
            if any(m in ln for m in markers for ln in low_ulines) and st.items.get(forbidden_sl) is not None:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "ILLEGAL_UNIQUE_SLOT_PAIRING",
                        f"{sl_u} ({it_u.name}) forbids equipping {label} ({forbidden_sl}: {st.items[forbidden_sl].name})",
                        details={"slot": sl_u, "item_name": it_u.name, "forbidden_slot": forbidden_sl},
                    )
                )
        if any("can't use other rings" in ln for ln in low_ulines) and _ring1_eq and _ring2_eq:
            other_sl = "Ring2" if sl_u == "Ring1" else "Ring1"
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "ILLEGAL_UNIQUE_SLOT_PAIRING",
                    f"{sl_u} ({it_u.name}) forbids equipping other Rings ({other_sl}: {st.items[other_sl].name})",
                    details={"slot": sl_u, "item_name": it_u.name, "forbidden_slot": other_sl},
                )
            )
        if any(("can't use offhand" in ln or "can't use off-hand" in ln) for ln in low_ulines):
            oh_slots = (
                ("Offhand2",) if sl_u == "Weapon2" else ("Offhand1",) if sl_u == "Weapon1" else ("Offhand1", "Offhand2")
            )
            for oh_sl in oh_slots:
                if st.items.get(oh_sl) is not None:
                    findings.append(
                        AuditFinding(
                            1,
                            "CRITICAL",
                            sname,
                            "ILLEGAL_UNIQUE_SLOT_PAIRING",
                            f"{sl_u} ({it_u.name}) forbids equipping Offhand ({oh_sl}: {st.items[oh_sl].name})",
                            details={"slot": sl_u, "item_name": it_u.name, "forbidden_slot": oh_sl},
                        )
                    )

    # 1.2 Explicit roll_policy verification on every item & jewel
    tier_jewel_key = f"act{stage.act_num}" if stage.act_num is not None else stage.tier
    for sl, it in st.items.items():
        if it.ilvl > stage.ilvl_cap:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "ITEM_ILVL_CAP",
                    f"{sl} ({it.name}) ilvl={it.ilvl} exceeds {sname} ilvl_cap={stage.ilvl_cap}",
                )
            )
        bdef: Any = None
        try:
            bdef = cat.get_base_def(it.base_name)
        except KeyError:
            bdef = None
        is_kalandra_ring = it.name == "Kalandra's Touch" and it.base_name == "Ring"
        if not is_kalandra_ring and (
            bdef is None
            or (it.base_name == "Ring" and not stage.is_campaign)
            or (it.req_lv == 1 and int(bdef.req_lv) > 1)
        ):
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "BASE_ITEM_CORRUPTION",
                    f"{sl} ({it.name}) has corrupt/stub base item {it.base_name!r} "
                    f"(req_lv={it.req_lv}, catalog_req_lv={getattr(bdef, 'req_lv', None)})",
                )
            )
        if it.base_name in getattr(cat, "POB2_UNSUPPORTED_BASES", frozenset()):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "POB2_UNSUPPORTED_BASE",
                    f"{sl} ({it.name}) uses PoB2-unsupported base {it.base_name!r}",
                    details={"slot": sl, "item_name": it.name, "base_name": it.base_name},
                )
            )
        if it.rarity == "Unique":
            for ue_msg in _validate_equipped_unique_rolls(it, stage.tier):
                findings.append(AuditFinding(1, "CRITICAL", sname, "ROLL_POLICY_UNIQUE", f"{sl}: {ue_msg}"))
        if it.rarity == "Rare":
            special_idxs = [
                i
                for i, a in enumerate(it.affixes)
                if getattr(a, "is_desecrated", False) or getattr(a, "is_essence", False)
            ]
            rp_errs = rp.validate_rare_item_policy(
                stage.tier,
                slot=sl,
                item_name=it.name,
                explicit_lines=it.all_explicit_lines(),
                affix_tiers=[a.affix_tier for a in it.affixes],
                affix_mod_count=len(it.affixes),
                affix_ranges_and_values=sim.rare_item_affix_ranges_and_values(it),
                stage_num=stage.stage_num,
                special_affix_indices=special_idxs,
                base_name=it.base_name,
            )
            for re_msg in rp_errs:
                findings.append(AuditFinding(1, "CRITICAL", sname, "ROLL_POLICY_RARE", re_msg))

        # Desecrated / Corruption / Flask-Charm policy checks (Wave 16b Pillar 1)
        ic = str(getattr(bdef, "item_class", "") or getattr(it, "item_class", "") or "")
        for d_msg in rp.validate_desecrated_affix_policy(stage.tier, it.affixes):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "DESECRATED_POLICY_VIOLATION",
                    f"{sl} ({it.name}): {d_msg}",
                )
            )
        if it.rarity == "Rare":
            for fam_msg in rp.validate_affix_family_exclusivity(it.affixes):
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "AFFIX_FAMILY_COLLISION",
                        f"{sl} ({it.name}): {fam_msg}",
                    )
                )
        is_corr = bool(getattr(it, "is_corrupted", False) or getattr(it, "corrupted", False))
        is_sanc = bool(getattr(it, "is_sanctified", False))
        corr_imps = getattr(it, "corrupted_implicit_lines", ()) or ()
        for c_msg in rp.validate_corruption_policy(stage.tier, ic, is_corr, is_sanc, corr_imps):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "CORRUPTION_POLICY_VIOLATION",
                    f"{sl} ({it.name}): {c_msg}",
                )
            )
        for s_msg in rp.validate_sanctification_policy(stage.tier, is_corr, is_sanc):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "SANCTIFICATION_POLICY_VIOLATION",
                    f"{sl} ({it.name}): {s_msg}",
                )
            )
        # Flag illegal anoint on "Cannot be Anointed" amulet (truthiness matches sim.py:13839).
        _am_an = getattr(it, "anoint_node", None)
        _eff_am_anoint = _am_an if bool(_am_an) else getattr(sr.state, "anoint_node", None)
        if (
            sl == "Amulet1"
            and bool(_eff_am_anoint)
            and any("cannot be anointed" in str(ln).lower() for ln in (getattr(it, "unique_lines", ()) or ()))
        ):
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "ILLEGAL_ANOINT_ON_UNANOINTABLE_AMULET",
                    f"Amulet1 ({it.name}) cannot be anointed (has anoint_node={_eff_am_anoint!r})",
                )
            )
        # Flag leaked non-amulet anoint_node (excluding explicit Raven-Touched / helmet anoint items).
        if (
            sl != "Amulet1"
            and getattr(it, "anoint_node", None) is not None
            and not (sl == "Helm1" and float(it.computed_global.get("raven_touched", 0.0) or 0.0) > 0.0)
        ):
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "NON_AMULET_ANOINT_LEAK",
                    f"{sl} ({it.name}) carries unexpected anoint_node={it.anoint_node!r}",
                )
            )
        if ic in ("Life Flasks", "Mana Flasks", "Charms"):
            for fc_msg in rp.validate_flask_charm_policy(stage.tier, ic, it.affixes, quality=it.quality):
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "FLASK_CHARM_POLICY_VIOLATION",
                        f"{sl} ({it.name}): {fc_msg}",
                    )
                )

        # Fail-closed check: every equipped Unique must be modeled and safe
        if it.rarity == "Unique":
            from sebbuild_poe2.unified import uniques_engine as ue_mod

            if not ue_mod.is_unique_modeled_and_safe(it.name):
                findings.append(
                    AuditFinding(
                        1,
                        "HIGH",
                        sname,
                        "UNMODELED_UNIQUE_EQUIPPED",
                        f"{sl}: equipped Unique {it.name!r} is not modeled and safe (fail-closed)",
                        details={"slot": sl, "item_name": it.name},
                    )
                )

        # Stale stage gear check (no Act 1-3 armour in Early/Mid or stale i60 weapons in Mid/Late!)
        if it.rarity == "Rare" and not stage.is_campaign and sl in ("Weapon1", "BodyArmour1", "Boots1"):
            min_ilvl = 55 if stage.tier == "early" else (65 if stage.tier == "mid" else 75)
            if it.ilvl < min_ilvl:
                findings.append(
                    AuditFinding(
                        1,
                        "HIGH",
                        sname,
                        "STALE_STAGE_GEAR",
                        f"{sl} ({it.base_name}) ilvl={it.ilvl} is stale for {sname} (expected >= {min_ilvl})",
                    )
                )

        # Rune/socket underfill check on ordinary rare gear (Artificer cap from Priority-1 validators)
        if it.rarity == "Rare" and bdef is not None:
            sock_caps = val.get_augment_socket_caps(
                bdef.item_class,
                sl,
                base_name=bdef.base_name,
                is_bejewelled=(
                    float((it.computed_global or {}).get("bejewelled", 0.0) or 0.0) > 0.0
                    or val.is_bejewelled_base(bdef.base_name, bdef.implicit_lines)
                ),
            )
            art_cap = int(sock_caps[0]) if sock_caps is not None else 0
            if art_cap > 0:
                require_full = bool(getattr(stage, "require_full_runes", stage.tier in ("late", "chase")))
                if require_full:
                    check_required = True
                    min_sockets = art_cap
                else:
                    check_required = (not stage.is_campaign) and sl in ("Weapon1", "BodyArmour1")
                    min_sockets = 1
                if check_required and len(it.augments) < min_sockets:
                    f_code = "EMPTY_RUNE_SOCKETS" if len(it.augments) == 0 else "UNDERFILLED_RUNE_SOCKETS"
                    findings.append(
                        AuditFinding(
                            1,
                            "HIGH",
                            sname,
                            f_code,
                            f"{sl} ({it.base_name}) has {len(it.augments)}/{min_sockets} socketed Runes/Soul Cores "
                            f"in {sname} (requires {min_sockets})",
                        )
                    )

        # Innate-socket unique checks: empty sockets & SoulCore-only restriction on Atziri's Splendour
        if it.rarity == "Unique" and it.name in _INNATE_SOCKET_UNIQUES:
            innate_sock = int(it.computed_global.get("socket_count", 0) or 0)
            if innate_sock > 0 and len(it.augments) < innate_sock:
                findings.append(
                    AuditFinding(
                        1,
                        "HIGH",
                        sname,
                        "EMPTY_RUNE_SOCKETS",
                        f"{sl} ({it.name}) has {len(it.augments)}/{innate_sock} innate sockets filled",
                        details={"slot": sl, "item_name": it.name, "filled": len(it.augments), "total": innate_sock},
                    )
                )
        if it.rarity == "Unique" and it.name == "Atziri's Splendour" and it.augments:
            aug_meta_map = _load_augment_meta()
            for aug_name in it.augments:
                ak = val._canonical_augment_key(aug_name)
                am = aug_meta_map.get(ak)
                is_soul_core = ("SoulCore" in am["types"]) if am is not None else ("soul core" in aug_name.lower())
                if not is_soul_core:
                    findings.append(
                        AuditFinding(
                            1,
                            "HIGH",
                            sname,
                            "ATZIRI_NON_SOULCORE_AUGMENT",
                            f"{sl} (Atziri's Splendour) only accepts Soul Cores, found {aug_name!r}",
                            details={"slot": sl, "augment": aug_name},
                        )
                    )

    # 1.2b Duplicate Limit: 1 augment check across all equipped items
    _audit_limited_augments(st, sname, findings)

    # Gradual equipment-suffix attribute budget check on stages 1..8 (Act 1=0, Act 2=0, Act 3..Mid = 15..65).
    stage_attr_budget = rp.stage_generic_rare_attr_budget(stage.stage_num, stage.tier)
    if stage_attr_budget is not None:
        total_rare_attr_pts = 0
        attr_by_slot: dict[str, int] = {}
        for sl, it in st.items.items():
            if it.rarity != "Rare" or str(sl).startswith("Jewel"):
                continue
            _, _, _, pts = rp.count_rare_explicit_attr_points(it.all_explicit_lines())
            if pts > 0:
                total_rare_attr_pts += pts
                attr_by_slot[sl] = pts
        if total_rare_attr_pts > stage_attr_budget:
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "GENERIC_RARE_ATTR_BUDGET_EXCEEDED",
                    f"{sname} rare explicit attribute suffixes total {total_rare_attr_pts} pts > "
                    f"stage budget {stage_attr_budget} (slots: {attr_by_slot})",
                    details={
                        "total_attr_pts": total_rare_attr_pts,
                        "stage_budget": stage_attr_budget,
                        "by_slot": attr_by_slot,
                    },
                )
            )

    # Rare boots must roll Movement Speed (all stages Act 1-Chase!)
    boots_it = st.items.get("Boots1")
    if boots_it is not None and boots_it.rarity == "Rare" and boots_it.computed_global.get("inc_ms", 0.0) <= 0.0:
        findings.append(
            AuditFinding(
                1,
                "HIGH",
                sname,
                "BOOTS_MISSING_MS",
                f"Boots1 ({boots_it.base_name}) has 0% Movement Speed affix",
            )
        )

    has_ws3 = bool(st.ws3_nodes) or ("Weapon3" in st.items) or ("Offhand3" in st.items)
    sh = set(st.shared_nodes)
    w1 = set(st.ws1_nodes)
    w2 = set(st.ws2_nodes)
    w3 = set(st.ws3_nodes)
    alloc_reg = sh | w1 | w2 | w3

    # 1.2c Original Sin 100% Elemental->Chaos conversion fail-loud guard (prevents Monk Chase regression!)
    if fresh_sim is not None:
        for os_sl, os_it in st.items.items():
            if os_it.name == "Original Sin":
                ws_check_list: list[tuple[str, Any]] = [("WS1", fresh_sim.ws1_stats), ("WS2", fresh_sim.ws2_stats)]
                _ws3_os = getattr(fresh_sim, "ws3_stats", None)
                if has_ws3 and _ws3_os is not None:
                    ws_check_list.append(("WS3", _ws3_os))
                missing_ws = [lbl for lbl, wst in ws_check_list if not bool(getattr(wst, "ele_to_chaos_100", False))]
                if missing_ws:
                    findings.append(
                        AuditFinding(
                            1,
                            "CRITICAL",
                            sname,
                            "ORIGINAL_SIN_CONVERSION_MISSING",
                            f"{os_sl} (Original Sin) equipped on {sname}, but ele_to_chaos_100 is False on {missing_ws}",
                            details={"slot": os_sl, "missing_weapon_sets": missing_ws},
                        )
                    )
                break

    _duck_jewel_names = ("GrandSpectrumJewel", "TheAdornedJewel")
    core_jewels: list[Any] = []
    duck_jewels: list[Any] = []
    for sid, jw in st.jewels.items():
        j_cname = type(jw).__name__
        if j_cname in _duck_jewel_names and not hasattr(je, j_cname):
            duck_jewels.append((sid, jw))
            continue
        try:
            j_errs = rp.validate_jewel_roll_realism(jw, tier_jewel_key)
        except (TypeError, AttributeError, KeyError):
            if j_cname in _duck_jewel_names:
                duck_jewels.append((sid, jw))
                continue
            raise
        for je_msg in j_errs:
            findings.append(AuditFinding(1, "CRITICAL", sname, "ROLL_POLICY_JEWEL", f"Socket {sid}: {je_msg}"))
        core_jewels.append(jw)

    if duck_jewels:
        gs_count = 0
        adorned_count = 0
        seen_duck_sids: set[str] = set()
        for sid, dj in duck_jewels:
            d_cname = type(dj).__name__
            sid_str = str(getattr(dj, "socket_nid", sid) or sid)
            if sid_str not in alloc_reg:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "JEWEL_LOADOUT_ILLEGAL",
                        f"{d_cname}: socket {sid_str!r} is not allocated in passive tree",
                    )
                )
            elif sid_str in seen_duck_sids:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "JEWEL_LOADOUT_ILLEGAL",
                        f"Duplicate jewel socket {sid_str!r} ({d_cname})",
                    )
                )
            seen_duck_sids.add(sid_str)
            if d_cname == "GrandSpectrumJewel":
                gs_count += 1
            elif d_cname == "TheAdornedJewel":
                adorned_count += 1
        if gs_count > 3:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "JEWEL_LOADOUT_ILLEGAL",
                    f"Grand Spectrum exceeds Limit: 3 ({gs_count} equipped)",
                )
            )
        if adorned_count > 1:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "JEWEL_LOADOUT_ILLEGAL",
                    f"The Adorned exceeds Limit: 1 ({adorned_count} equipped)",
                )
            )

    if core_jewels:
        je_tier = stage.tier if stage.tier in je.TIER_JEWEL_BUDGETS else "early"
        jlv = je.validate_jewel_loadout(
            core_jewels,
            tier=je_tier,
            allocated_nodes=alloc_reg,
            geom=je.get_default_geometry(),
            disconnected_nodes=st.disconnected_nodes,
            ascendancy_id=st.ascendancy_id,
            enforce_obtainability=True,
        )
        for j_err in jlv.errors:
            findings.append(AuditFinding(1, "CRITICAL", sname, "JEWEL_LOADOUT_ILLEGAL", j_err))

    # 1.3 Attribute safety margin check: ZERO_ATTR_MARGIN (HIGH) when margin == 0; warn <5 campaign / <10 endgame!
    if fresh_sim is not None:
        req_s, req_d, req_i = opt._calc_required_attrs(st)
        min_safe_buf = 5 if stage.is_campaign else 10
        ws_stats_checks: list[tuple[str, Any]] = [("WS1", fresh_sim.ws1_stats), ("WS2", fresh_sim.ws2_stats)]
        _ws3_attr = getattr(fresh_sim, "ws3_stats", None)
        if has_ws3 and _ws3_attr is not None:
            ws_stats_checks.append(("WS3", _ws3_attr))
        for ws_lbl, wst in ws_stats_checks:
            for aname, cur_v, req_v in (
                ("STR", wst.strength, req_s),
                ("DEX", wst.dexterity, req_d),
                ("INT", wst.intelligence, req_i),
            ):
                if req_v <= 0:
                    continue
                margin = cur_v - req_v
                if margin == 0:
                    findings.append(
                        AuditFinding(
                            1,
                            "HIGH",
                            sname,
                            "ZERO_ATTR_MARGIN",
                            f"{ws_lbl} {aname} has zero safety margin ({cur_v} == req {req_v})",
                        )
                    )
                elif 0 < margin < min_safe_buf:
                    findings.append(
                        AuditFinding(
                            1,
                            "MEDIUM",
                            sname,
                            "THIN_ATTR_MARGIN",
                            f"{ws_lbl} {aname} margin is thin ({cur_v} vs req {req_v}, +{margin} < +{min_safe_buf})",
                        )
                    )

        # 1.4 Hard 75% Ele Res when stage.require_ele_res_cap
        if stage.require_ele_res_cap:
            ws_def_checks: list[tuple[str, Any]] = [("WS1", fresh_sim.defense_ws1), ("WS2", fresh_sim.defense_ws2)]
            _ws3_def = getattr(fresh_sim, "ws3_stats", None)
            if has_ws3 and _ws3_def is not None:
                ws_def_checks.append(("WS3", sim._compute_defense_for_ws(st, _ws3_def)))
            for ws_lbl, dsum in ws_def_checks:
                for rname, rval in (
                    ("Fire", dsum.net_fire_res_pct),
                    ("Cold", dsum.net_cold_res_pct),
                    ("Lightning", dsum.net_light_res_pct),
                ):
                    if rval < 75.0 - 1e-6:
                        findings.append(
                            AuditFinding(
                                1,
                                "CRITICAL",
                                sname,
                                "ELE_RES_BELOW_75",
                                f"{ws_lbl} {rname} Resistance {rval:.1f}% < 75% hard floor",
                            )
                        )

    # 1.5 Dead / stray attribute leaves, WS point caps & dead archetype-mismatched passives
    ws_cap = opt.ws_point_cap_for_stage(stage, st.asc_nodes)
    if len(st.ws1_nodes) > ws_cap or len(st.ws2_nodes) > ws_cap or (has_ws3 and len(st.ws3_nodes) > ws_cap):
        ws_desc = f"WS1={len(st.ws1_nodes)}, WS2={len(st.ws2_nodes)}"
        if has_ws3:
            ws_desc += f", WS3={len(st.ws3_nodes)}"
        findings.append(
            AuditFinding(
                1,
                "CRITICAL",
                sname,
                "WS_CAP_EXCEEDED",
                f"Weapon Set specialization points ({ws_desc}) exceed {sname} cap {ws_cap}",
            )
        )
    if graph is None:
        graph = tg.TreeGraph(class_name=st.spec.class_name, ascendancy_id=st.ascendancy_id, roots=[st.spec.tree_root])
    ws_hyg_checks: list[tuple[str, set[str]]] = [("WS1", sh | w1), ("WS2", sh | w2)]
    if has_ws3:
        ws_hyg_checks.append(("WS3", sh | w3))
    for ws_lbl, eff_nodes in ws_hyg_checks:
        if not eff_nodes:
            continue
        hyg = ta.audit_attribute_node_hygiene(eff_nodes, graph.adj, graph.eff_nodes, root=st.spec.tree_root)
        if not hyg.is_clean:
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "DEAD_ATTRIBUTE_LEAF",
                    f"{ws_lbl} passive tree failed attribute-node hygiene: dead_end={sorted(hyg.dead_end_attrs)}, "
                    f"redundant={sorted(hyg.redundant_attrs)}, zero_notable={sorted(hyg.zero_notable_sub_attrs)}",
                )
            )

    dead_arch = opt.dead_archetype_node_ids(st.spec, st.skills, items=st.items)
    alloc_reg = sh | w1 | w2 | w3
    bad_arch_nodes = sorted(alloc_reg & dead_arch)
    if bad_arch_nodes:
        raw_nodes = tg.load_raw_tree()["nodes"]
        names = [f"{n} ({raw_nodes.get(n, {}).get('name', '?')})" for n in bad_arch_nodes[:5]]
        findings.append(
            AuditFinding(
                1,
                "HIGH",
                sname,
                "DEAD_ARCHETYPE_PASSIVE",
                f"Allocated {len(bad_arch_nodes)} dead archetype-mismatched passive(s): {', '.join(names)}",
                details={"node_ids": bad_arch_nodes},
            )
        )

    dead_asc = sorted(opt.dead_ascendancy_node_ids(st.asc_nodes, st.skills, st.items))
    if dead_asc:
        raw_nodes = tg.load_raw_tree()["nodes"]
        anames = [f"{n} ({raw_nodes.get(n, {}).get('name', '?')})" for n in dead_asc[:5]]
        findings.append(
            AuditFinding(
                1,
                "HIGH",
                sname,
                "DEAD_ASCENDANCY_NODE",
                f"Allocated {len(dead_asc)} dead ascendancy notable(s) without prerequisite mechanic: {', '.join(anames)}",
                details={"node_ids": dead_asc},
            )
        )

    # 1.6 Unenabled main skills & conditional payoffs (Blade Vortex without Impale, Malice without Empower, etc.)
    enabled_skills = [eq for eq in st.skills if eq.enabled]
    has_frenzy_gen = sim.has_frenzy_charge_generator(st)
    for eq in enabled_skills:
        sp_eq = cat.load_skill_spec(eq.name)
        if sp_eq.requires_frenzy_charges > 0 and not has_frenzy_gen:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "UNMET_CHARGE_REQUIREMENT",
                    f"{eq.name} requires {sp_eq.requires_frenzy_charges} Frenzy Charge(s) to use, "
                    "but build has 0 Frenzy Charge generators equipped",
                )
            )
    has_empower = _has_attack_empowering_warcry(st)
    ws_masteries = {str(st.asc_choices.get(k, "")) for k in ("ws1_mastery", "ws2_mastery", "ws3_mastery")}
    if fresh_sim is not None:
        has_impale_src = _has_valid_impale_source(st, fresh_sim, has_empower)
        for eq in enabled_skills:
            if cat.load_skill_spec(eq.name).special_flags.get("requires_impaled_target") and not has_impale_src:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "UNENABLED_MAIN_SKILL",
                        f"{eq.name} requires extracting Impales to create blades, but build has 0 Impale sources",
                    )
                )
    if sim.NODE_MASTERY_MALICE in ws_masteries and not has_empower:
        findings.append(
            AuditFinding(
                1,
                "HIGH",
                sname,
                "UNENABLED_MALICE",
                "Weapon Mastery: Malice allocated without an Empower source (e.g. Infernal Cry)",
            )
        )

    has_jagged = any(eq.name == "Jagged Edge" for eq in enabled_skills)
    if fresh_sim is not None and has_jagged and not has_impale_src:
        findings.append(
            AuditFinding(
                1,
                "HIGH",
                sname,
                "UNENABLED_JAGGED_EDGE",
                "Jagged Edge equipped without any Impale source on gear, skills, supports, or masteries",
            )
        )

    # Soul Tether & Late/Chase Boss Life Recovery checks
    has_soul_tether = any(it.rarity == "Unique" and it.name == "Soul Tether" for it in st.items.values())
    if (
        fresh_sim is not None
        and has_soul_tether
        and fresh_sim.ws1_stats.life_leech_pct <= 0.0
        and fresh_sim.ws2_stats.life_leech_pct <= 0.0
    ):
        findings.append(
            AuditFinding(
                1,
                "HIGH",
                sname,
                "UNENABLED_SOUL_TETHER",
                "Soul Tether equipped with 0% Life Leech (loses 5% ES/s without Leech overflow!)",
            )
        )
    if fresh_sim is not None and stage.tier in ("late", "chase"):
        if fresh_sim.ws2_stats.chaos_inoculation:
            _es_rec_ok = (
                (fresh_sim.ws2_stats.ghost_dance_es_regen_s + fresh_sim.ws2_stats.es_regen_s)
                if fresh_sim.ws2_stats.max_es > 0.0
                else 0.0
            )
            if _es_rec_ok <= 1e-6:
                findings.append(
                    AuditFinding(
                        1,
                        "HIGH",
                        sname,
                        "ZERO_BOSS_ES_RECOVERY",
                        f"{sname} (CI) has zero continuous boss ES recovery (0 Ghost Dance / ES regen)",
                    )
                )
        else:
            if not sim.has_valid_boss_recovery(fresh_sim.ws2_stats):
                findings.append(
                    AuditFinding(
                        1,
                        "HIGH",
                        sname,
                        "ZERO_BOSS_LIFE_RECOVERY",
                        f"{sname} has zero valid continuous boss Life/ES recovery (0 life regen/leech and insufficient ES recovery)",
                    )
                )

    has_combo_finisher = any(cat.get_support_effect(sn).combo_cost > 0 for eq in enabled_skills for sn in eq.supports)
    if has_combo_finisher:
        has_melee_gen = any(
            cat.load_skill_spec(eq.name).is_melee
            and not any(cat.get_support_effect(sn).combo_cost > 0 for sn in eq.supports)
            for eq in enabled_skills
        )
        if not has_melee_gen:
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "UNENABLED_COMBO_FINISHER",
                    "Combo Finisher support equipped without a melee Combo generator attack on the skill bar",
                )
            )

    # 1.6b Generic forced 0% Elemental Resistance ban & ReserveInAllSets (e.g. Blink / Eternal Rage) check
    if fresh_sim is not None:
        _ws_res_chk = [
            ("WS1", fresh_sim.ws1_stats),
            ("WS2", fresh_sim.ws2_stats),
        ]
        if getattr(fresh_sim, "ws3_stats", None) is not None:
            _ws_res_chk.append(("WS3", fresh_sim.ws3_stats))
        for ws_lbl, wst in _ws_res_chk:
            if getattr(wst, "equipped_prims", None):
                _dp_au = up.compute_defense_primitive_mods(wst.equipped_prims, context="boss")
                for _el_k, _res_v in (_dp_au.get("res_overrides") or {}).items():
                    if _el_k in ("fire", "cold", "lightning") and float(_res_v) <= 0.0:
                        findings.append(
                            AuditFinding(
                                1,
                                "HIGH",
                                sname,
                                "FORCED_ZERO_ELE_RES",
                                f"{ws_lbl} item forces 0% Elemental Resistance ({_el_k})",
                            )
                        )
    _req_all_ws_au = (
        frozenset({1, 2, 3})
        if (fresh_sim is not None and getattr(fresh_sim, "ws3_stats", None) is not None)
        else frozenset({1, 2})
    )
    for eq in enabled_skills:
        sp_au = cat.load_skill_spec(eq.name)
        if sp_au.must_be_both_weapon_sets and not _req_all_ws_au.issubset(eq.weapon_sets):
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "MUST_BE_BOTH_WEAPON_SETS",
                    f"{eq.name} must be active in both Weapon Sets (got {sorted(eq.weapon_sets)})",
                )
            )

    # 1.7 Self-drain check across Expedition / Boss / Clear
    if fresh_sim is not None and not (
        fresh_sim.expedition.self_drain_ok and fresh_sim.boss.self_drain_ok and fresh_sim.clear.self_drain_ok
    ):
        findings.append(
            AuditFinding(
                1,
                "CRITICAL",
                sname,
                "SELF_DRAIN_UNSUSTAINABLE",
                f"Self-life drain fails without flasks (expedition={fresh_sim.expedition.self_drain_ok}, "
                f"boss={fresh_sim.boss.self_drain_ok}, clear={fresh_sim.clear.self_drain_ok})",
            )
        )

    # 1.8 Hard Equipment Item Rarity floor check (Late >= 30%, Chase >= 100%)
    min_iir = float(getattr(stage, "min_item_rarity", 0.0) or 0.0)
    if fresh_sim is not None and min_iir > 0.0:
        equip_iir = exp._compute_equip_item_rarity(st, fresh_sim)
        if equip_iir + 1e-6 < min_iir:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "ITEM_RARITY_BELOW_FLOOR",
                    f"{sname} Equipment Item Rarity {equip_iir:.1f}% < required floor {min_iir:.1f}%",
                    details={"equip_item_rarity_pct": equip_iir, "min_item_rarity": min_iir},
                )
            )

    # 1.9 Unique budget & roll/combo/socket policy check
    _audit_unique_budget_and_variant_policy(st, stage, sname, findings)

    # 1.10 Lineage support obtainability & Limit-1 check
    _audit_lineage_supports(st, sname, findings, stage=stage, fresh_sim=fresh_sim)

    # 1.11 Main clearing & bossing skill hard limits
    allowed_clr = getattr(stage, "allowed_clear_skills", ()) or ()
    banned_clr = getattr(stage, "banned_clear_skills", ()) or ()
    if allowed_clr or banned_clr:
        clr_eq = sim._select_primary_skill(st, "clear", 1)
        clr_name = clr_eq.name if clr_eq is not None else None
        if allowed_clr and (clr_eq is None or clr_eq.name not in allowed_clr):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "DISALLOWED_CLEAR_SKILL",
                    f"{sname} main clearing skill {clr_name!r} is not in allowed_clear_skills {list(allowed_clr)}",
                    details={
                        "clear_skill": clr_name,
                        "allowed_clear_skills": list(allowed_clr),
                    },
                )
            )
        if banned_clr and clr_eq is not None and clr_eq.name in banned_clr:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "DISALLOWED_CLEAR_SKILL",
                    f"{sname} main clearing skill {clr_eq.name!r} is banned (banned_clear_skills={list(banned_clr)})",
                    details={
                        "clear_skill": clr_eq.name,
                        "banned_clear_skills": list(banned_clr),
                    },
                )
            )
        if banned_clr:
            for eq_bc in st.skills:
                if not eq_bc.enabled or eq_bc.name not in banned_clr:
                    continue
                if clr_eq is not None and eq_bc is clr_eq and clr_eq.name in banned_clr:
                    continue
                if eq_bc.role != "boss" or set(eq_bc.weapon_sets) != {2}:
                    findings.append(
                        AuditFinding(
                            1,
                            "CRITICAL",
                            sname,
                            "DISALLOWED_CLEAR_SKILL",
                            (
                                f"{sname} banned clear skill {eq_bc.name!r} must be dedicated WS2 role='boss' only "
                                f"(got role={eq_bc.role!r}, weapon_sets={sorted(eq_bc.weapon_sets)})"
                            ),
                            details={
                                "clear_skill": eq_bc.name,
                                "role": eq_bc.role,
                                "weapon_sets": sorted(eq_bc.weapon_sets),
                                "banned_clear_skills": list(banned_clr),
                            },
                        )
                    )
    allowed_boss = getattr(stage, "allowed_boss_skills", ()) or ()
    banned_boss = getattr(stage, "banned_boss_skills", ()) or ()
    if allowed_boss or banned_boss:
        boss_eq = sim._select_primary_skill(st, "boss", 2)
        boss_name = boss_eq.name if boss_eq is not None else None
        if allowed_boss and (boss_eq is None or boss_eq.name not in allowed_boss):
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "DISALLOWED_BOSS_SKILL",
                    f"{sname} main bossing skill {boss_name!r} is not in allowed_boss_skills {list(allowed_boss)}",
                    details={
                        "boss_skill": boss_name,
                        "allowed_boss_skills": list(allowed_boss),
                    },
                )
            )
        if banned_boss and boss_eq is not None and boss_eq.name in banned_boss:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "DISALLOWED_BOSS_SKILL",
                    f"{sname} main bossing skill {boss_eq.name!r} is banned (banned_boss_skills={list(banned_boss)})",
                    details={
                        "boss_skill": boss_eq.name,
                        "banned_boss_skills": list(banned_boss),
                    },
                )
            )


@functools.lru_cache(maxsize=1)
def _load_unique_market_base_prices() -> dict[str, float]:
    fp = _paths.SPECIAL_VARIANT_MARKET_SNAPSHOT_JSON
    if not fp.is_file():
        return {}
    raw = json.loads(fp.read_text(encoding="utf-8"))
    out: dict[str, float] = {}
    base_u = raw.get("base_uniques", {}) if isinstance(raw, Mapping) else {}
    if isinstance(base_u, Mapping):
        for uname, info in base_u.items():
            if isinstance(info, Mapping) and info.get("price_div") is not None:
                try:
                    out[str(uname)] = float(info["price_div"])
                except (TypeError, ValueError):
                    continue
    return out


@functools.lru_cache(maxsize=1)
def _load_augment_meta() -> dict[str, dict[str, Any]]:
    fp = _paths.POE2DB_DIR / "augments_1.0.json"
    if not fp.is_file():
        return {}
    raw = json.loads(fp.read_text(encoding="utf-8"))
    entries = raw.get("augments", raw) if isinstance(raw, Mapping) else ()
    if isinstance(entries, Mapping):
        entries = list(entries.values())
    out: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        slots = entry.get("slots") if isinstance(entry.get("slots"), Mapping) else {}
        types: set[str] = set()
        limit_val: int | None = None
        limit_id: str | None = None
        for info in slots.values():
            if not isinstance(info, Mapping):
                continue
            if info.get("type"):
                types.add(str(info["type"]))
            if info.get("limit") is not None:
                lv = int(info["limit"])
                limit_val = lv if limit_val is None else min(limit_val, lv)
            if info.get("limit_id") is not None:
                limit_id = str(info["limit_id"])
        key = val._canonical_augment_key(name)
        out[key] = {
            "name": name,
            "types": frozenset(types),
            "limit": limit_val,
            "limit_id": limit_id,
        }
    return out


def _audit_limited_augments(
    st: sim.BuildState,
    sname: str,
    findings: list[AuditFinding],
) -> None:
    """Flag duplicated ``Limit: 1`` augments (or shared ``limit_id``/group) across equipped items."""
    aug_meta = _load_augment_meta()
    val_reg = val.load_limited_augments()
    buckets: dict[str, tuple[int, list[str]]] = {}

    for sl, it in st.items.items():
        for raw_aug in it.augments:
            if rp.is_unobtainable_augment_1_0(raw_aug):
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "UNOBTAINABLE_AUGMENT_1_0",
                        f"{sl} ({it.name}) sockets removed PoE2 1.0.0 augment {raw_aug!r}",
                    )
                )
            key = val._canonical_augment_key(raw_aug)
            if not key:
                continue
            v_entry = val_reg.get(key)
            a_entry = aug_meta.get(key)
            lim_max: int | None = None
            bucket_id: str | None = None
            disp_name = raw_aug
            if v_entry is not None:
                lim_max = int(v_entry.limit)
                bucket_id = f"group:{val._norm_key(v_entry.limit_group)}" if v_entry.limit_group else f"item:{key}"
                disp_name = v_entry.name
            elif a_entry is not None and (a_entry["limit"] is not None or a_entry["limit_id"] is not None):
                lim_max = int(a_entry["limit"] if a_entry["limit"] is not None else 1)
                bucket_id = f"limit_id:{a_entry['limit_id']}" if a_entry["limit_id"] else f"item:{key}"
                disp_name = a_entry["name"]
            if lim_max is not None and bucket_id is not None:
                cur_lim, holders = buckets.get(bucket_id, (lim_max, []))
                holders.append(f"{disp_name} ({sl})")
                buckets[bucket_id] = (min(cur_lim, lim_max), holders)

    for bucket_id, (lim_max, holders) in buckets.items():
        if len(holders) > lim_max:
            findings.append(
                AuditFinding(
                    1,
                    "HIGH",
                    sname,
                    "DUPLICATE_LIMITED_AUGMENT",
                    f"Limit-{lim_max} augment exceeded ({len(holders)}): {', '.join(holders)}",
                    details={"bucket": bucket_id, "limit": lim_max, "holders": holders},
                )
            )


@functools.lru_cache(maxsize=1)
def _load_lineage_support_meta() -> dict[str, dict[str, Any]]:
    fp = _paths.POE2DB_DIR / "lineage_supports_1.0.json"
    if not fp.is_file():
        return {}
    raw = json.loads(fp.read_text(encoding="utf-8"))
    entries = raw.get("lineage_supports", {}) if isinstance(raw, Mapping) else {}
    if not isinstance(entries, Mapping):
        return {}
    return {val._norm_key(str(k)): dict(v) for k, v in entries.items() if isinstance(v, Mapping)}


def _audit_unique_budget_and_variant_policy(
    st: sim.BuildState,
    stage: Any,
    sname: str,
    findings: list[AuditFinding],
) -> None:
    # Whole-build & per-slot economy budget checks (covers rares, uniques, special mods,
    # socketables, Lineage supports, jewels, and anointments — even when no uniques are equipped).
    bd: econ.BuildCostBreakdown | None = None
    try:
        items_map = getattr(st, "items", None)
        if items_map is not None:
            if hasattr(st, "stage"):
                bd = econ.estimate_build_total_cost_div(st, stage)
            else:
                bd = econ.estimate_build_total_cost_div(
                    items_map,
                    stage,
                    skills=getattr(st, "skills", ()),
                    jewels=getattr(st, "jewels", None),
                    anoint_node=getattr(st, "anoint_node", None),
                    anoint_name=getattr(st, "anoint_name", None),
                )
    except (AttributeError, TypeError, ValueError):
        bd = None

    if bd is not None:
        for msg in bd.violations:
            if "per-slot cap" in msg:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "PER_SLOT_BUDGET_EXCEEDED",
                        f"{sname}: {msg}",
                        details={
                            "per_slot_cap_div": bd.per_slot_cap_div,
                            "per_slot_div": bd.per_slot_div,
                            "snapshot_date": econ.MARKET_SNAPSHOT_DATE,
                        },
                    )
                )
        if bd.budget_cap_div is not None and bd.total_div > float(bd.budget_cap_div) + 1e-6:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "WHOLE_BUILD_BUDGET_EXCEEDED",
                    f"{sname} whole-build cost {bd.total_div:.2f} div > budget_cap_div {float(bd.budget_cap_div):.2f}",
                    details={
                        "rares_div": bd.rares_div,
                        "uniques_div": bd.uniques_div,
                        "special_mods_div": bd.special_mods_div,
                        "socketables_div": bd.socketables_div,
                        "lineage_div": bd.lineage_div,
                        "jewels_div": bd.jewels_div,
                        "anoint_div": bd.anoint_div,
                        "total_div": bd.total_div,
                        "budget_cap_div": bd.budget_cap_div,
                        "per_slot_cap_div": bd.per_slot_cap_div,
                        "snapshot_date": econ.MARKET_SNAPSHOT_DATE,
                    },
                )
            )

    prices = _load_unique_market_base_prices()
    unique_items = [(sl, it) for sl, it in st.items.items() if it.rarity == "Unique"]
    if not unique_items:
        return

    from sebbuild_poe2.unified import uniques_engine as ue_mod

    banned_uniques: frozenset[str] = frozenset(str(x) for x in (getattr(ue_mod, "BANNED_UNIQUES", ()) or ()))
    ue_violations: list[str] = []
    est_fn = getattr(ue_mod, "estimate_build_unique_cost_div", None)
    if callable(est_fn):
        res = est_fn(st.items, stage)
        if isinstance(res, tuple) and len(res) >= 2 and isinstance(res[1], (list, tuple)):
            ue_violations = [str(v) for v in res[1]]
    for ue_msg in ue_violations:
        findings.append(
            AuditFinding(
                1,
                "HIGH",
                sname,
                "UNIQUE_POLICY_VIOLATION",
                ue_msg,
            )
        )

    for sl, it in unique_items:
        if it.name in banned_uniques:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "BANNED_UNIQUE_EQUIPPED",
                    f"{sl}: {it.name} is banned from optimizer selection",
                    details={"slot": sl, "item_name": it.name},
                )
            )
        eff_sockets = max(
            len(it.augments),
            int((it.computed_global or {}).get("socket_count", 0) or 0),
            int(getattr(it, "socket_count", 0) or 0),
        )
        notes_l = str(getattr(it, "notes", "") or "").lower()
        is_cultivated = _is_cultivated_item(it)
        has_vaal_extra = bool(getattr(it, "is_corrupted", False) or getattr(it, "corrupted", False)) and (
            ("vaal" in notes_l and "socket" in notes_l)
            or (it.name == "Morior Invictus" and eff_sockets >= 5)
            or (it.name == "Atziri's Splendour" and eff_sockets >= 7)
            or (it.name == "Darkness Enthroned" and eff_sockets >= 3)
        )
        p_div = prices.get(it.name)
        errs = rp.validate_unique_variant_policy(
            stage.tier,
            name=it.name,
            price_div=p_div,
            has_vaal_extra_socket=has_vaal_extra,
            is_cultivated=is_cultivated,
        )
        for msg in errs:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "UNIQUE_BUDGET_EXCEEDED",
                    f"{sl}: {msg}",
                    details={"slot": sl, "item_name": it.name, "price_div": p_div},
                )
            )


def _tier_rank(tier: str) -> int:
    tl = str(tier or "").strip().lower()
    if tl in ("campaign", "act1", "act2", "act3", "act4", "act5", "act6"):
        return 0
    return {"early": 1, "mid": 2, "late": 3, "chase": 4}.get(tl, 0)


def _audit_lineage_supports(
    st: sim.BuildState,
    sname: str,
    findings: list[AuditFinding],
    *,
    stage: Any | None = None,
    fresh_sim: sim.SimResult | None = None,
) -> None:
    lin_meta = _load_lineage_support_meta()
    seen_lineage: dict[str, list[str]] = {}
    seen_families_by_skill: dict[str, dict[str, list[str]]] = {}
    cur_tier = str(getattr(stage, "tier", "") or "") if stage is not None else ""
    cur_rank = _tier_rank(cur_tier) if cur_tier else 999

    if fresh_sim is not None:
        bm_by_ws_a: dict[int, bool] = {
            1: bool(getattr(fresh_sim.ws1_stats, "blood_magic", False)),
            2: bool(getattr(fresh_sim.ws2_stats, "blood_magic", False)),
        }
        ci_by_ws_a: dict[int, bool] = {
            1: bool(getattr(fresh_sim.ws1_stats, "chaos_inoculation", False)),
            2: bool(getattr(fresh_sim.ws2_stats, "chaos_inoculation", False)),
        }
        _ws3_a = getattr(fresh_sim, "ws3_stats", None)
        if _ws3_a is not None:
            bm_by_ws_a[3] = bool(getattr(_ws3_a, "blood_magic", False))
            ci_by_ws_a[3] = bool(getattr(_ws3_a, "chaos_inoculation", False))
        stats_by_ws_a: dict[int, sim.ResolvedWeaponSetStats] | None = {
            1: fresh_sim.ws1_stats,
            2: fresh_sim.ws2_stats,
            **({3: _ws3_a} if _ws3_a is not None else {}),
        }
        has_ci_audit = any(ci_by_ws_a.values())
        has_bm_audit = any(bm_by_ws_a.values())
    else:
        stats_by_ws_a = None
        _sh_a = set(getattr(st, "shared_nodes", ())) | set(getattr(st, "disconnected_nodes", ()))
        ci_by_ws_a = {
            1: sim.KS_CHAOS_INOCULATION in (_sh_a | set(getattr(st, "ws1_nodes", ()))),
            2: sim.KS_CHAOS_INOCULATION in (_sh_a | set(getattr(st, "ws2_nodes", ()))),
            3: sim.KS_CHAOS_INOCULATION in (_sh_a | set(getattr(st, "ws3_nodes", ()))),
        }
        bm_by_ws_a = {
            1: sim.KS_BLOOD_MAGIC in (_sh_a | set(getattr(st, "ws1_nodes", ()))),
            2: sim.KS_BLOOD_MAGIC in (_sh_a | set(getattr(st, "ws2_nodes", ()))),
            3: sim.KS_BLOOD_MAGIC in (_sh_a | set(getattr(st, "ws3_nodes", ()))),
        }
        has_ci_audit = any(ci_by_ws_a.values())
        has_bm_audit = any(bm_by_ws_a.values())

    for eq in st.skills:
        if not eq.enabled:
            continue
        skill_fams = seen_families_by_skill.setdefault(eq.name, {})
        for sn in eq.supports:
            sn_key = val._norm_key(sn)
            if sn_key == "zerphi's infamy":
                _z_err = sim.zerphis_infamy_unusable_reason(
                    st,
                    has_ci=has_ci_audit,
                    has_bm=has_bm_audit,
                    bm_by_ws=bm_by_ws_a,
                    ci_by_ws=ci_by_ws_a,
                    stats_by_ws=stats_by_ws_a,
                    host_skill_name=eq.name,
                )
                if _z_err is not None:
                    findings.append(
                        AuditFinding(
                            1,
                            "HIGH",
                            sname,
                            _z_err[0],
                            _z_err[1],
                            details={"skill": eq.name, "support": sn},
                        )
                    )
            _dead_sup = cat.dead_support_reason_for_host(eq.name, sn)
            if _dead_sup is not None:
                findings.append(
                    AuditFinding(
                        2,
                        "HIGH",
                        sname,
                        _dead_sup[0],
                        _dead_sup[1],
                        details={"skill": eq.name, "support": sn},
                    )
                )
            if sn_key in val.UNOBTAINABLE_LINEAGE_1_0:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "UNOBTAINABLE_LINEAGE",
                        f"{eq.name} uses unobtainable PoE2 1.0 Lineage support {sn!r}",
                        details={"skill": eq.name, "support": sn},
                    )
                )
                continue
            try:
                gm_sup = gm.get_gem_meta(sn)
            except KeyError:
                gm_sup = None
            if gm_sup is not None and gm_sup.is_support and not gm_sup.obtainable_in_101:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "UNOBTAINABLE_SUPPORT_101",
                        f"{eq.name} uses unobtainable PoE2 1.0.1 support {sn!r}",
                        details={"skill": eq.name, "support": sn},
                    )
                )
                continue

            meta = lin_meta.get(sn_key)
            is_known_lineage = meta is not None or val.is_obtainable_lineage_support(sn)
            sup_eff: Any = None
            try:
                sup_eff = cat.get_support_effect(sn)
            except ValueError:
                if is_known_lineage:
                    findings.append(
                        AuditFinding(
                            1,
                            "HIGH",
                            sname,
                            "UNMODELED_LINEAGE_SUPPORT",
                            f"{eq.name} uses Lineage support {sn!r} which is not modeled in catalog.get_support_effect",
                            details={"skill": eq.name, "support": sn},
                        )
                    )
                    sup_eff = None
                else:
                    findings.append(
                        AuditFinding(
                            1,
                            "CRITICAL",
                            sname,
                            "UNKNOWN_SUPPORT",
                            f"{eq.name} uses unknown/unmodeled support {sn!r}",
                            details={"skill": eq.name, "support": sn},
                        )
                    )
                    continue
            is_lineage = is_known_lineage or bool(getattr(sup_eff, "is_lineage", False))
            if is_lineage:
                min_tier_raw = (
                    str(
                        (getattr(sup_eff, "min_tier", "") if sup_eff is not None else "")
                        or (meta or {}).get("min_tier")
                        or ""
                    )
                    .strip()
                    .lower()
                )
                if stage is not None and min_tier_raw and cur_rank < _tier_rank(min_tier_raw):
                    findings.append(
                        AuditFinding(
                            1,
                            "CRITICAL",
                            sname,
                            "LINEAGE_TIER_VIOLATION",
                            f"{eq.name} uses {sn!r} requiring min_tier={min_tier_raw!r} in {sname} ({cur_tier!r})",
                            details={"skill": eq.name, "support": sn, "min_tier": min_tier_raw, "tier": cur_tier},
                        )
                    )

            if is_lineage:
                limit_rule = str((meta or {}).get("limit_rule") or "")
                if (
                    is_known_lineage
                    or (sup_eff is not None and bool(getattr(sup_eff, "is_lineage", False)))
                    or "limit: 1" in limit_rule.lower()
                    or "lineage" in limit_rule.lower()
                ):
                    seen_lineage.setdefault(sn_key, []).append(eq.name)

            # Priority-1 datamine (e.g. Voranas_Siege.txt, Tuls_Stillness.txt):
            # Support category exclusivity applies across ALL supports within one Skill.
            fams: set[str] = set()
            for fam in sf.SUPPORT_GEM_FAMILIES.get(sn_key, ()):
                if fam:
                    fams.add(str(fam))
            if sup_eff is not None:
                for fam in getattr(sup_eff, "gem_family", ()) or ():
                    if fam:
                        fams.add(str(fam))
            compat_rules = (meta or {}).get("compatibility_rules") or {}
            for fam_key in ("family", "gem_family"):
                compat_fam = compat_rules.get(fam_key) or ()
                if isinstance(compat_fam, str):
                    if compat_fam:
                        fams.add(compat_fam)
                else:
                    for fam in compat_fam:
                        if fam:
                            fams.add(str(fam))
            for fam in fams:
                skill_fams.setdefault(fam, []).append(sn)

    for sn_key, skills_using in seen_lineage.items():
        if len(skills_using) > 1:
            disp_name = lin_meta.get(sn_key, {}).get("name_en", sn_key)
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sname,
                    "DUPLICATE_LIMIT1_LINEAGE",
                    f"Limit-1 Lineage support {disp_name!r} equipped on multiple skills: {', '.join(skills_using)}",
                    details={"support": disp_name, "skills": skills_using},
                )
            )

    for skill_name, fam_map in seen_families_by_skill.items():
        for fam, holders in fam_map.items():
            if len(holders) > 1:
                findings.append(
                    AuditFinding(
                        1,
                        "CRITICAL",
                        sname,
                        "LINEAGE_FAMILY_CONFLICT",
                        f"Support gem family {fam!r} conflict within skill {skill_name!r}: {', '.join(holders)}",
                        details={"skill": skill_name, "gem_family": fam, "holders": holders},
                    )
                )


# ===========================================================================
# Pillar 2 — Optimality & Dead-Capacity
# ===========================================================================


def _audit_pillar_2_optimality(
    sr: opt.UnifiedStageResult,
    fresh_sim: sim.SimResult,
    findings: list[AuditFinding],
    *,
    prev_sr: opt.UnifiedStageResult | None = None,
    recheck_optimality: bool = True,
    graph: tg.TreeGraph | None = None,
) -> None:
    st = sr.state
    stage = st.stage
    sname = stage.name

    # 2.0 Unspent Ascendancy Points & Unspent Passive Points checks (Item 2)
    if stage.asc_pts > 0 and st.spec.allowed_ascendancies:
        spent_asc = sim.paid_ascendancy_point_count(st.asc_nodes)
        if spent_asc < stage.asc_pts:
            # Verify legal ascendancy subtrees of size `stage.asc_pts` actually exist for this spec
            has_legal_full = any(
                bool(opt._ascendancy_subtrees(aid, stage.asc_pts)) for aid in st.spec.allowed_ascendancies
            )
            if has_legal_full:
                findings.append(
                    AuditFinding(
                        2,
                        "HIGH",
                        sname,
                        "UNSPENT_ASC_POINTS",
                        f"Allocated {spent_asc}/{stage.asc_pts} ascendancy points ({stage.asc_pts - spent_asc} unspent)",
                    )
                )
    # Weapon Set III (`ws3_nodes`) is an optional utility-only swap (`2x Greentusk + Engage`) and is
    # intentionally excluded from Pillar 2 `UNSPENT_PASSIVE_POINTS`.
    eff_budget = sim.effective_passive_budget(stage, st.asc_nodes)
    tot_ws1 = len(st.shared_nodes) + len(st.disconnected_nodes) + len(st.ws1_nodes)
    tot_ws2 = len(st.shared_nodes) + len(st.disconnected_nodes) + len(st.ws2_nodes)
    min_pas = min(tot_ws1, tot_ws2)
    if min_pas < eff_budget:
        findings.append(
            AuditFinding(
                2,
                "HIGH",
                sname,
                "UNSPENT_PASSIVE_POINTS",
                f"Allocated WS1={tot_ws1}/{eff_budget}, WS2={tot_ws2}/{eff_budget} passive points "
                f"({eff_budget - min_pas} unspent)",
            )
        )

    # 2.1 Local-optimality verification (check cached audit + re-verify passive 1-for-1 swaps!)
    # NEVER clear an already-recorded incomplete certificate (`passive_audit_complete=False` or
    # `support_audit_complete=False`) via a partial recheck that skips 2-swap supports!
    audit_obj = sr.optimality_audit
    is_fast_mode = sr.search_metadata.get("mode") == "fast"
    is_fast_large = is_fast_mode and (len(st.shared_nodes) > 25)
    prior_pas_incomplete = bool(audit_obj is not None and not audit_obj.passive_audit_complete)
    prior_sup_incomplete = bool(audit_obj is not None and not audit_obj.support_audit_complete)
    stale_or_missing = (
        audit_obj is None
        or abs(fresh_sim.objective - audit_obj.baseline_score) > 1e-4
        or bool(audit_obj.improving_passive_swaps)
        or bool(audit_obj.improving_support_swaps)
    )
    need_recheck = recheck_optimality and stale_or_missing
    if need_recheck and (st.shared_nodes or st.ws1_nodes or st.ws2_nodes or st.ws3_nodes):
        if graph is None:
            graph = tg.TreeGraph(
                class_name=st.spec.class_name, ascendancy_id=st.ascendancy_id, roots=[st.spec.tree_root]
            )
        dead_nodes = opt.dead_archetype_node_ids(st.spec, st.skills, items=st.items)
        lock_prev = bool(prev_sr is not None and stage.max_respec_from_prev == 0)
        req_nodes: set[str] = set(prev_sr.state.shared_nodes) if lock_prev else set()
        req_nodes.update(str(sid) for sid in st.jewels)
        forb = (set(scoring.BANNED_PLAYFEEL_KEYSTONES) | set(dead_nodes)) - req_nodes
        forb.update(str(n) for n in st.disconnected_nodes)
        if stage.act_num == 1:
            forb.update(nid for nid, nd in graph.eff_nodes.items() if nd.get("isJewelSocket"))

        sup_cat = cat._support_catalog()
        modeled_sups = tuple(sup_cat.keys())
        primary_bars = {eq.name: tuple(eq.supports) for eq in st.skills if eq.enabled and eq.role in ("boss", "clear")}
        st_lin_cnt: Counter[str] = Counter()
        for _sups in primary_bars.values():
            for _sn in _sups:
                if opt._is_lineage_support(sup_cat, _sn):
                    st_lin_cnt[_sn] += 1
        st_bd: Any = None
        st_cap: float | None = getattr(stage, "budget_cap_div", None)
        st_bud_ok = True
        try:
            st_bd = econ.estimate_build_total_cost_div(st, stage)
            st_cap = (
                st_bd.budget_cap_div if st_bd.budget_cap_div is not None else getattr(stage, "budget_cap_div", None)
            )
            st_bud_ok = (not st_bd.violations) and (st_cap is None or float(st_bd.total_div) <= float(st_cap) + 1e-6)
        except (AttributeError, TypeError, ValueError):
            st_bd = None
        travel_cache: dict[
            tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]],
            tuple[Any, bool],
        ] = {
            (tuple(st.shared_nodes), tuple(st.ws1_nodes), tuple(st.ws2_nodes)): (st.travel_map, True),
        }

        def _eval_check(
            sh: list[str], w1: list[str], w2: list[str], bars: dict[str, tuple[str, ...]], _d: dict[str, Any]
        ):
            if len(sh) + len(st.disconnected_nodes) + max(len(w1), len(w2), len(st.ws3_nodes)) > eff_budget:
                return None
            sh_t = tuple(sh)
            w1_t = tuple(w1)
            w2_t = tuple(w2)
            cand = copy.copy(st)
            cand.shared_nodes = sh_t
            cand.ws1_nodes = w1_t
            cand.ws2_nodes = w2_t
            cand.skills = tuple(replace(eq, supports=bars.get(eq.name, eq.supports)) for eq in st.skills)
            if bars != primary_bars and st_bd is not None:
                cand_lin_cnt: Counter[str] = Counter()
                for _sups in bars.values():
                    for _sn in _sups:
                        if opt._is_lineage_support(sup_cat, _sn):
                            cand_lin_cnt[_sn] += 1
                if any(cnt > st_lin_cnt.get(sn, 0) for sn, cnt in cand_lin_cnt.items()):
                    try:
                        cand_bd = econ.estimate_build_total_cost_div(cand, stage)
                    except (AttributeError, TypeError, ValueError):
                        cand_bd = None
                    if cand_bd is not None:
                        if st_bud_ok and (
                            cand_bd.violations
                            or (st_cap is not None and float(cand_bd.total_div) > float(st_cap) + 1e-6)
                        ):
                            return None
                        if (not st_bud_ok) and float(cand_bd.total_div) > float(st_bd.total_div) + 1e-6:
                            return None
            t_key = (sh_t, w1_t, w2_t)
            cached_t = travel_cache.get(t_key)
            if cached_t is not None:
                travel_map_val, respec_ok = cached_t
                if not respec_ok:
                    return None
                cand.travel_map = travel_map_val
            else:
                rem_flips = (
                    opt._remaining_travel_flips(prev_sr, cand)
                    if (
                        prev_sr is not None
                        and stage.max_respec_from_prev is not None
                        and stage.max_respec_from_prev > 0
                    )
                    else None
                )
                cand.travel_map = opt._plan_travel_map_for_state(
                    cand,
                    prev_travel_map=prev_sr.state.travel_map if prev_sr is not None else None,
                    lock_prev_travel=lock_prev or (rem_flips == 0),
                    max_travel_flips=rem_flips,
                )
                respec_ok = not (
                    prev_sr is not None
                    and stage.max_respec_from_prev is not None
                    and stage.max_respec_from_prev > 0
                    and opt._total_stage_respec(prev_sr.state, cand) > stage.max_respec_from_prev
                )
                travel_cache[t_key] = (cand.travel_map, respec_ok)
                if not respec_ok:
                    return None
            r = sim.evaluate_build_state(cand)
            return (r.objective - (0.0 if r.legal else 3.0 * len(r.violations)), {})

        max_sups_p2 = max(0, stage.max_links - 1)
        clear_prim_p2 = sim._select_primary_skill(st, "clear", 1)
        forb_sups_p2 = {
            eq.name: ("Concentrated Area",)
            for eq in st.skills
            if eq.enabled
            and eq.name in primary_bars
            and (eq.role == "clear" or (clear_prim_p2 is not None and eq.name == clear_prim_p2.name))
        }
        _ep_params = inspect.signature(ep.audit_stage_optimality).parameters
        _ep_extra: dict[str, Any] = {}
        if "tier" in _ep_params:
            _ep_extra["tier"] = stage.tier
        if "ws3_nodes" in _ep_params and st.ws3_nodes:
            _ep_extra["ws3_nodes"] = list(st.ws3_nodes)
        audit_obj = ep.audit_stage_optimality(
            sname,
            list(st.shared_nodes),
            primary_bars,
            graph,
            st.spec.tree_root,
            _eval_check,
            ws1_nodes=list(st.ws1_nodes),
            ws2_nodes=list(st.ws2_nodes),
            required_nodes=req_nodes,
            forbidden_nodes=forb,
            max_sockets=0 if stage.act_num == 1 else None,
            char_lv=stage.char_lv,
            max_support_tier=stage.max_support_tier,
            allow_lineage=stage.allow_lineage,
            candidate_pools_by_skill={k: modeled_sups for k in primary_bars},
            forbidden_supports_by_skill=forb_sups_p2,
            max_links_by_skill={k: max_sups_p2 for k in primary_bars},
            audit_passives=True,
            audit_2swap_supports=False,
            tol=1e-5,
            **_ep_extra,
        )
        # Preserve any prior support-2swap incompleteness, and never falsely mark a full-mode
        # >=4-link stage's support audit complete when 2-swap supports were skipped in recheck!
        if prior_sup_incomplete or (not is_fast_mode and stage.max_links >= 4):
            audit_obj.support_audit_complete = False
        if prior_pas_incomplete and not audit_obj.passive_audit_complete:
            audit_obj.passive_audit_complete = False

    lock_prev_p2 = bool(prev_sr is not None and stage.max_respec_from_prev == 0)
    expected_locked_p2 = len(
        ((set(prev_sr.state.shared_nodes) if lock_prev_p2 else set()) | {str(sid) for sid in st.jewels})
        & (set(st.shared_nodes) | set(st.ws1_nodes) | set(st.ws2_nodes) | set(st.ws3_nodes))
    )
    if audit_obj is not None and audit_obj.locked_node_count == 0 and expected_locked_p2 > 0:
        audit_obj.locked_node_count = expected_locked_p2
    if audit_obj is None:
        findings.append(
            AuditFinding(
                2,
                "HIGH",
                sname,
                "MISSING_OPTIMALITY_AUDIT",
                "Stage is missing a local-optimality audit certificate",
            )
        )
    else:
        if not audit_obj.passive_audit_complete and not is_fast_large:
            findings.append(
                AuditFinding(
                    2, "HIGH", sname, "INCOMPLETE_PASSIVE_AUDIT", "Passive local-optimality audit is incomplete"
                )
            )
        elif not audit_obj.passive_audit_complete and is_fast_large:
            findings.append(
                AuditFinding(
                    2,
                    "INFO",
                    sname,
                    "FAST_MODE_LARGE_TREE_AUDIT_SKIPPED",
                    f"Fast mode skipped >25-node exhaustive passive sweep ({len(st.shared_nodes)} nodes); run full mode for deploy",
                )
            )
        if not audit_obj.support_audit_complete:
            findings.append(
                AuditFinding(
                    2, "HIGH", sname, "INCOMPLETE_SUPPORT_AUDIT", "Support local-optimality audit is incomplete"
                )
            )
        if audit_obj.improving_passive_swaps:
            top = audit_obj.improving_passive_swaps[0]
            findings.append(
                AuditFinding(
                    2,
                    "HIGH",
                    sname,
                    "SUBOPTIMAL_PASSIVE_TREE",
                    f"Found {len(audit_obj.improving_passive_swaps)} strictly improving legal 1-for-1 passive swap(s); "
                    f"best: {top[0]} -> {top[1]} (+{top[2]:.5f})",
                    details={"top_swaps": audit_obj.improving_passive_swaps[:5]},
                )
            )
        if audit_obj.improving_support_swaps:
            top_s = audit_obj.improving_support_swaps[0]
            findings.append(
                AuditFinding(
                    2,
                    "HIGH",
                    sname,
                    "SUBOPTIMAL_SUPPORTS",
                    f"Found {len(audit_obj.improving_support_swaps)} strictly improving legal support swap(s); "
                    f"best: {top_s[0]} -> {list(top_s[1])} (+{top_s[2]:.5f})",
                )
            )

    # 2.2 Unspent >= 10 Spirit dead-capacity check (per-WS `rem1`, `rem2`!)
    rem1 = fresh_sim.spirit_ledger.unreserved_spirit
    rem2 = fresh_sim.spirit_ws2.unreserved_spirit
    rem_spirit = max(rem1, rem2)
    max_sups = max(0, stage.max_links - 1)
    if rem_spirit >= 10.0 - 1e-6:
        used_ps = {
            sn for eq in st.skills if eq.enabled for sn in eq.supports if sn in mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS
        }
        spirit_hosts = [
            (idx, eq)
            for idx, eq in enumerate(st.skills)
            if eq.enabled and cat.load_skill_spec(eq.name).is_persistent and len(eq.supports) < max_sups
        ]
        missed_ps: list[str] = []
        for idx, host_eq in spirit_hosts:
            host_rem = min(rem1 if 1 in host_eq.weapon_sets else 1e9, rem2 if 2 in host_eq.weapon_sets else 1e9)
            if host_rem < 10.0 - 1e-6:
                continue
            legal_ps = sks.datamined_legal_supports(
                host_eq.name,
                char_lv=stage.char_lv,
                max_support_tier=stage.max_support_tier,
                allow_lineage=stage.allow_lineage,
                tier=stage.tier,
                candidate_pool=opt.PERSISTENT_SPIRIT_SUPPORTS,
                other_skills_supports=[e.supports for e in st.skills if e.name != host_eq.name],
            )
            for ps_name in legal_ps:
                if ps_name in host_eq.supports or ps_name in used_ps:
                    continue
                cost = float(mech.PERSISTENT_SPIRIT_SUPPORT_EFFECTS[ps_name]["spirit"])
                if cost > host_rem + 1e-6:
                    continue
                cand = copy.copy(st)
                sks_new = list(st.skills)
                sks_new[idx] = replace(host_eq, supports=(*host_eq.supports, ps_name))
                cand.skills = tuple(sks_new)
                try:
                    bd_c = econ.estimate_build_total_cost_div(cand, stage)
                    if bd_c.violations or (
                        bd_c.budget_cap_div is not None and bd_c.total_div > float(bd_c.budget_cap_div) + 1e-6
                    ):
                        continue
                except (AttributeError, TypeError, ValueError):
                    pass
                c_res = sim.evaluate_build_state(cand)
                if not c_res.legal:
                    continue
                improves_obj = c_res.objective > fresh_sim.objective + 1e-6
                improves_sustain = (
                    (c_res.ws1_stats.mana_regen_s > fresh_sim.ws1_stats.mana_regen_s + 0.1)
                    or (c_res.ws2_stats.mana_regen_s > fresh_sim.ws2_stats.mana_regen_s + 0.1)
                    or (c_res.ws1_stats.life_regen_s > fresh_sim.ws1_stats.life_regen_s + 0.1)
                    or (c_res.ws2_stats.life_regen_s > fresh_sim.ws2_stats.life_regen_s + 0.1)
                    or (c_res.ws1_stats.life_on_kill_pct > fresh_sim.ws1_stats.life_on_kill_pct + 0.1)
                    or (c_res.ws1_stats.accuracy > fresh_sim.ws1_stats.accuracy + 1.0)
                    or (c_res.ws2_stats.accuracy > fresh_sim.ws2_stats.accuracy + 1.0)
                ) and c_res.objective >= fresh_sim.objective - 1e-6
                if improves_obj or improves_sustain:
                    missed_ps.append(f"{ps_name} ({cost:.0f} Spirit) on {host_eq.name}")
                    break
            if missed_ps:
                break

        # Weapon Set III Spirit is intentionally excluded from Pillar 2 `UNSPENT_SPIRIT_CAPACITY`
        # because WS3 is an optional utility-only swap (`2x Greentusk + Engage`).
        if missed_ps:
            findings.append(
                AuditFinding(
                    2,
                    "HIGH",
                    sname,
                    "UNSPENT_SPIRIT_CAPACITY",
                    f"WS1={rem1:.0f}/WS2={rem2:.0f} unspent Spirit with beneficial persistent Spirit support available: {missed_ps[0]}",
                )
            )
        elif rem_spirit >= 30.0 - 1e-6 and fresh_sim.skill_slots_used < fresh_sim.skill_slots_max:
            # Also test eligible 30-Spirit skills at attribute-fitting gem levels (shared & per-WS)!
            cur_names_sp = {eq.name for eq in st.skills if eq.enabled}
            avail_s_a = min(fresh_sim.ws1_stats.strength, fresh_sim.ws2_stats.strength)
            avail_d_a = min(fresh_sim.ws1_stats.dexterity, fresh_sim.ws2_stats.dexterity)
            avail_i_a = min(fresh_sim.ws1_stats.intelligence, fresh_sim.ws2_stats.intelligence)
            found_sp_miss = False
            for sk_sp in opt._eligible_stage_skills(st.spec, stage, st.ascendancy_id, st.asc_nodes):
                if (
                    sk_sp.name in cur_names_sp
                    or sk_sp.reservation_spirit <= 0
                    or sk_sp.reservation_spirit > rem_spirit + 1e-6
                ):
                    continue
                if getattr(sk_sp, "is_meta", False):
                    continue
                lv_fit = opt._max_attr_fitting_gem_lv(
                    sk_sp.name,
                    stage,
                    avail_s_a,
                    avail_d_a,
                    avail_i_a,
                    is_ascendancy_granted=(sk_sp.ascendancy_owner is not None),
                )
                ws_cands = []
                if sk_sp.reservation_spirit <= min(rem1, rem2) + 1e-6:
                    ws_cands.append(frozenset({1, 2}))
                else:
                    if sk_sp.reservation_spirit <= rem1 + 1e-6:
                        ws_cands.append(frozenset({1}))
                    if sk_sp.reservation_spirit <= rem2 + 1e-6 and not sk_sp.is_herald:
                        ws_cands.append(frozenset({2}))
                for ws_c in ws_cands:
                    cand_sp = copy.copy(st)
                    cand_sp.skills = (
                        *st.skills,
                        sim.EquippedSkill(
                            name=sk_sp.name,
                            supports=(),
                            gem_lv=lv_fit,
                            quality=opt._skill_quality(sk_sp, stage),
                            weapon_sets=ws_c,
                            role="herald" if sk_sp.is_herald else ("banner" if sk_sp.is_banner else "spirit"),
                            enabled=True,
                            is_ascendancy_granted=(sk_sp.ascendancy_owner is not None),
                        ),
                    )
                    r_sp = sim.evaluate_build_state(cand_sp)
                    if r_sp.legal and r_sp.objective > fresh_sim.objective + 0.005:
                        findings.append(
                            AuditFinding(
                                2,
                                "HIGH",
                                sname,
                                "UNSPENT_SPIRIT_CAPACITY",
                                f"WS1={rem1:.0f}/WS2={rem2:.0f} unspent Spirit with beneficial Spirit skill available: "
                                f"{sk_sp.name} Lv{lv_fit} on WS{sorted(ws_c)} ({sk_sp.reservation_spirit:.0f} Spirit, +{r_sp.objective - fresh_sim.objective:.4f})",
                            )
                        )
                        found_sp_miss = True
                        break
                if found_sp_miss:
                    break

    # 2.3 Unused active gem links on primary & herald skills
    for idx, eq in enumerate(st.skills):
        if not eq.enabled or eq.role not in ("boss", "clear", "herald"):
            continue
        if len(eq.supports) >= max_sups:
            continue
        legal_s = sks.datamined_legal_supports(
            eq.name,
            char_lv=stage.char_lv,
            max_support_tier=stage.max_support_tier,
            allow_lineage=stage.allow_lineage,
            tier=stage.tier,
            candidate_pool=tuple(cat._support_catalog().keys()),
            other_skills_supports=[e.supports for e in st.skills if e.name != eq.name],
        )
        for sn in legal_s:
            if sn in eq.supports:
                continue
            cand = copy.copy(st)
            sks_new = list(st.skills)
            sks_new[idx] = replace(eq, supports=(*eq.supports, sn))
            cand.skills = tuple(sks_new)
            try:
                bd_c = econ.estimate_build_total_cost_div(cand, stage)
                if bd_c.violations or (
                    bd_c.budget_cap_div is not None and bd_c.total_div > float(bd_c.budget_cap_div) + 1e-6
                ):
                    continue
            except (AttributeError, TypeError, ValueError):
                pass
            c_res = sim.evaluate_build_state(cand)
            if c_res.legal and c_res.objective > fresh_sim.objective + 1e-4:
                findings.append(
                    AuditFinding(
                        2,
                        "HIGH",
                        sname,
                        "UNUSED_GEM_LINK",
                        f"{eq.name} uses {len(eq.supports)}/{max_sups} supports; adding {sn!r} improves objective by "
                        f"+{c_res.objective - fresh_sim.objective:.4f}",
                    )
                )
                break


# ===========================================================================
# Pillar 3 — Playfeel & Ergonomics
# ===========================================================================


def _audit_pillar_3_playfeel(
    sr: opt.UnifiedStageResult,
    fresh_sim: sim.SimResult,
    findings: list[AuditFinding],
    *,
    prev_sr: opt.UnifiedStageResult | None = None,
) -> None:
    st = sr.state
    stage = st.stage
    sname = stage.name

    # 3.1 Boss & Clear sustain + 0 failed casts
    if not fresh_sim.boss.mana_ok:
        findings.append(AuditFinding(3, "HIGH", sname, "BOSS_MANA_FAIL", "Boss rotation mana is unsustainable"))
    if not fresh_sim.boss.life_ok:
        findings.append(AuditFinding(3, "HIGH", sname, "BOSS_LIFE_FAIL", "Boss rotation life sustain fails"))
    if not fresh_sim.clear.mana_ok:
        findings.append(AuditFinding(3, "HIGH", sname, "CLEAR_MANA_FAIL", "Clear rotation mana is unsustainable"))
    if not fresh_sim.clear.life_ok:
        findings.append(AuditFinding(3, "HIGH", sname, "CLEAR_LIFE_FAIL", "Clear rotation life sustain fails"))

    for lbl, rep in (("Boss", fresh_sim.boss), ("Clear", fresh_sim.clear)):
        if rep.mana_report is not None and rep.mana_report.oom_events > 0:
            findings.append(
                AuditFinding(
                    3,
                    "HIGH",
                    sname,
                    "FAILED_CASTS",
                    f"{lbl} timeline suffered {rep.mana_report.oom_events} OOM/failed cast event(s)",
                )
            )

    # 3.2 Clear active button count (no 6-button piano bar on clear!)
    clear_buttons = [
        eq
        for eq in st.skills
        if eq.enabled
        and 1 in eq.weapon_sets
        and not cat.load_skill_spec(eq.name).is_persistent
        and cat.load_skill_spec(eq.name).reservation_spirit == 0
    ]
    if len(clear_buttons) >= 6:
        findings.append(
            AuditFinding(
                3,
                "HIGH",
                sname,
                "PIANO_CLEAR_BAR",
                f"Clear bar has {len(clear_buttons)} active buttons (>= 6 piano bloat): {[e.name for e in clear_buttons]}",
            )
        )

    # 3.3 Movement speed, Shrunken Clear AoE & positive DPS sanity
    if fresh_sim.boss.dps <= 0.0 or fresh_sim.clear.dps <= 0.0:
        findings.append(
            AuditFinding(
                3,
                "CRITICAL",
                sname,
                "ZERO_DPS",
                f"Non-positive DPS: boss={fresh_sim.boss.dps:.1f}, clear={fresh_sim.clear.dps:.1f}",
            )
        )
    ms_ws1 = fresh_sim.ws1_stats.move_speed_pct
    if stage.tier in ("late", "chase") and ms_ws1 < 20.0 - 1e-6:
        findings.append(
            AuditFinding(
                3,
                "HIGH",
                sname,
                "LOW_MOVE_SPEED",
                f"WS1 movement speed {ms_ws1:+.1f}% < +20% floor for {sname}",
            )
        )
    elif (stage.act_num is None or stage.act_num >= 3) and ms_ws1 < 10.0 - 1e-6:
        findings.append(
            AuditFinding(
                3,
                "HIGH",
                sname,
                "LOW_MOVE_SPEED",
                f"WS1 movement speed {ms_ws1:+.1f}% < +10% floor for {sname}",
            )
        )
    elif ms_ws1 < 0.0:
        findings.append(
            AuditFinding(
                3,
                "MEDIUM",
                sname,
                "LOW_MOVE_SPEED",
                f"WS1 movement speed modifier is sluggish ({ms_ws1:+.1f}%)",
            )
        )

    # 3.3b Fun / comfort / flashy criteria (defensive towards extended SimResult fields)
    min_fun_raw = getattr(stage, "min_fun_criteria", 0)
    try:
        min_fun = int(min_fun_raw or 0)
    except (TypeError, ValueError):
        min_fun = 0
    met_raw = getattr(fresh_sim, "fun_criteria_met", None)
    if met_raw is None:
        met_val = 0
    elif isinstance(met_raw, (int, float)):
        met_val = int(met_raw)
    elif isinstance(met_raw, Mapping):
        met_val = sum(1 for v in met_raw.values() if v)
    else:
        try:
            met_items = list(met_raw)
        except TypeError:
            met_val = int(bool(met_raw))
        else:
            if met_items and all(isinstance(v, bool) for v in met_items):
                met_val = sum(1 for v in met_items if v)
            else:
                met_val = len(met_items)
    late_or_chase = stage.tier in ("late", "chase")
    has_fun_fields = any(
        hasattr(fresh_sim, a) for a in ("fun_score", "fun_criteria_met", "flashy_score", "flashy_effects")
    )
    fun_enforced = min_fun > 0 or (late_or_chase and has_fun_fields)
    if hasattr(fresh_sim, "fun_criteria_met") and min_fun > 0 and met_val < min_fun:
        findings.append(
            AuditFinding(
                3,
                "HIGH",
                sname,
                "FUN_CRITERIA_INSUFFICIENT",
                f"Fun criteria met {met_val} < required {min_fun} on {sname}",
            )
        )
    if fun_enforced and has_fun_fields:
        if hasattr(fresh_sim, "fun_score"):
            try:
                fun_score_v = float(fresh_sim.fun_score or 0.0)
            except (TypeError, ValueError):
                fun_score_v = 0.0
            if fun_score_v <= 0.0:
                findings.append(
                    AuditFinding(
                        3,
                        "HIGH",
                        sname,
                        "FUN_SCORE_MISSING",
                        f"{sname} has zero/missing fun_score ({fun_score_v:.3f})",
                    )
                )
        if hasattr(fresh_sim, "flashy_score"):
            try:
                flashy_score_v = float(fresh_sim.flashy_score or 0.0)
            except (TypeError, ValueError):
                flashy_score_v = 0.0
            if flashy_score_v <= 0.0:
                findings.append(
                    AuditFinding(
                        3,
                        "HIGH",
                        sname,
                        "FLASHY_SCORE_MISSING",
                        f"{sname} has zero/missing flashy_score ({flashy_score_v:.3f})",
                    )
                )
        if hasattr(fresh_sim, "flashy_effects") and not fresh_sim.flashy_effects:
            findings.append(
                AuditFinding(
                    3,
                    "HIGH",
                    sname,
                    "FLASHY_EFFECTS_MISSING",
                    f"{sname} has no verified flashy visual/trigger effects",
                )
            )
        _is_ci_fc = bool(fresh_sim.ws1_stats.chaos_inoculation or fresh_sim.ws2_stats.chaos_inoculation)
        _req_fc_slots = ("ManaFlask1", "Charm1") if _is_ci_fc else ("LifeFlask1", "ManaFlask1", "Charm1")
        missing_fc = [sl for sl in _req_fc_slots if sl not in st.items]
        if missing_fc:
            findings.append(
                AuditFinding(
                    3,
                    "HIGH",
                    sname,
                    "MISSING_FLASKS_OR_CHARMS",
                    f"{sname} is missing flask/charm equipment slot(s): {missing_fc}",
                )
            )

    # Shrunken Clear AoE check: primary clear skill should not run Concentrated Area (-50% AoE) or slow non-clear slam!
    clear_prim = sim._select_primary_skill(st, "clear", 1)
    if clear_prim is not None:
        if "Concentrated Area" in clear_prim.supports:
            findings.append(
                AuditFinding(
                    3,
                    "HIGH",
                    sname,
                    "SHRUNKEN_CLEAR_AOE",
                    f"Primary Clear skill {clear_prim.name!r} uses 'Concentrated Area' (50% less Area of Effect on clear!)",
                )
            )
        elif clear_prim.name == "Worldcutter" and not stage.is_campaign:
            findings.append(
                AuditFinding(
                    3,
                    "HIGH",
                    sname,
                    "SHRUNKEN_CLEAR_AOE",
                    "Primary Clear skill is slow stationary 'Worldcutter' on endgame stage (use fast AoE/mobility clear!)",
                )
            )

    # 3.4 Stage skill-bar regression check (prev stage bar beating current stage on current gear/tree!)
    if prev_sr is not None and prev_sr.state.ascendancy_id == st.ascendancy_id:
        max_s_reg = max(0, stage.max_links - 1)
        prev_bar_cand = copy.copy(st)
        prev_bar_cand.skills = tuple(
            replace(
                eq,
                supports=tuple(eq.supports[:max_s_reg]),
                gem_lv=max(eq.gem_lv, opt._max_gem_lv_for_stage(eq.name, stage.char_lv)),
                quality=opt._skill_quality(cat.load_skill_spec(eq.name), stage),
            )
            for eq in prev_sr.state.skills
            if eq.enabled
        )
        r_prev_bar = sim.evaluate_build_state(prev_bar_cand)
        if r_prev_bar.legal and r_prev_bar.objective > fresh_sim.objective + 0.05:
            findings.append(
                AuditFinding(
                    3,
                    "HIGH",
                    sname,
                    "STAGE_SKILL_BAR_REGRESSION",
                    f"{prev_sr.stage_name} skill bar beats {sname} bar on {sname} gear/tree "
                    f"({r_prev_bar.objective:.4f} > {fresh_sim.objective:.4f})",
                )
            )

    # 3.5 Monotonic respec & campaign ascendancy continuity compliance across consecutive stages
    if prev_sr is not None and stage.max_respec_from_prev is not None:
        if stage.max_respec_from_prev == 0 and prev_sr.state.ascendancy_id:
            if st.ascendancy_id != prev_sr.state.ascendancy_id:
                findings.append(
                    AuditFinding(
                        3,
                        "CRITICAL",
                        sname,
                        "CAMPAIGN_ASC_REGRESSION",
                        f"Transition {prev_sr.stage_name} -> {sname} switched ascendancy "
                        f"{prev_sr.state.ascendancy_id!r} -> {st.ascendancy_id!r} with 0 respec cap",
                    )
                )
            elif not set(prev_sr.state.asc_nodes).issubset(set(st.asc_nodes)):
                dropped_asc = sorted(set(prev_sr.state.asc_nodes) - set(st.asc_nodes))
                findings.append(
                    AuditFinding(
                        3,
                        "CRITICAL",
                        sname,
                        "CAMPAIGN_ASC_REGRESSION",
                        f"Transition {prev_sr.stage_name} -> {sname} dropped campaign ascendancy node(s) "
                        f"{dropped_asc} with 0 respec cap",
                    )
                )
        total_respec = opt._total_stage_respec(prev_sr.state, st)
        if total_respec > stage.max_respec_from_prev:
            findings.append(
                AuditFinding(
                    3,
                    "CRITICAL",
                    sname,
                    "RESPEC_CAP_EXCEEDED",
                    f"Transition {prev_sr.stage_name} -> {sname} uses {total_respec} total respec points "
                    f"(incl. ascendancy/travel/WS; limit {stage.max_respec_from_prev})",
                )
            )


# ===========================================================================
# Pillar 4 — Export & Prose / Tooltip Consistency
# ===========================================================================

_SET_SEGMENT_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (1, re.compile(r"(?:Set\s+I(?![I])|套裝\s*I(?![I]))\s*[:：]\}?([^|\n｜]+)")),
    (2, re.compile(r"(?:Set\s+II(?![I])|套裝\s*II(?![I]))\s*[:：]\}?([^|\n｜]+)")),
    (3, re.compile(r"(?:Set\s+III|套裝\s*III)\s*[:：]\}?([^|\n｜]+)")),
)


_TAG_RE = re.compile(r"<[^>]+>")
_ENG_WORD_RE = re.compile(r"[A-Za-z]{4,}")
_SHORT_ENG_LEAK_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:a|an|of|to|in|on|at|by|for|the|and|or|is|be|as|if|per|you|has|are|can|all|any|not|its|was|who|may|use|hit|dmg|low|up|no|one|but|get|off|new|max|min|add|end|out|non|own|due|via|yet|too|two|six|ten)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_ALLOWED_EN_TOKENS = frozenset({"PoB2", "PoE2", "http", "https", "ninja", "github"})
_ALIAS_PATTERNS: dict[str, re.Pattern[str] | None] = {}


@functools.lru_cache(maxsize=1)
def _known_skill_aliases() -> dict[str, str]:
    """Return mapping of lowercase EN & zh_TW skill display names -> canonical EN skill name."""
    meta = gm.load_all_gem_meta()
    out: dict[str, str] = {}
    for g in meta.values():
        if not g.is_support and (g.tier is not None or g.name in exp._ZH_SKILLS):
            out[g.name.lower()] = g.name
    for en_name, zh_name in exp._ZH_SKILLS.items():
        out[en_name.lower()] = en_name
        out[zh_name.lower()] = en_name
    # Common legacy/stale names to guard against explicitly
    out["wind slash"] = "Wind Slash"
    return out


@functools.lru_cache(maxsize=1)
def _known_unique_aliases() -> dict[str, str]:
    out: dict[str, str] = {}
    for en_name, zh_name in exp._ZH_UNIQUES.items():
        out[en_name.lower()] = en_name
        out[zh_name.lower()] = en_name
    return out


def _get_alias_pattern(alias: str) -> re.Pattern[str] | None:
    if alias in _ALIAS_PATTERNS:
        return _ALIAS_PATTERNS[alias]
    if any("\u4e00" <= ch <= "\u9fff" for ch in alias):
        pat: re.Pattern[str] | None = None
    else:
        pat = re.compile(rf"(?<![A-Za-z]){re.escape(alias)}(?![A-Za-z])", re.IGNORECASE)
    _ALIAS_PATTERNS[alias] = pat
    return pat


def _mention_present(text: str, alias: str) -> bool:
    pat = _get_alias_pattern(alias)
    if pat is None:
        return alias in text
    return pat.search(text) is not None


def _audit_stage_doc_consistency(
    sr: opt.UnifiedStageResult,
    doc: Mapping[str, Any],
    findings: list[AuditFinding],
    *,
    schema_validator: jsonschema.Draft202012Validator,
    skill_aliases: Mapping[str, str],
    unique_aliases: Mapping[str, str],
) -> None:
    st = sr.state
    sname = st.stage.name

    # 4.1 Schema compliance
    errs = sorted(schema_validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
    if errs:
        findings.append(
            AuditFinding(
                4,
                "CRITICAL",
                sname,
                "BUILD_SCHEMA_INVALID",
                f".build document failed JSON schema validation: {errs[0].message}",
            )
        )

    # 4.2 Balanced `{}` braces & description line cap <= 8 & non-empty valid link
    desc = str(doc.get("description") or "")
    try:
        se.check_balanced_braces(desc, label=f"{sname}.description")
    except ValueError as exc:
        findings.append(AuditFinding(4, "CRITICAL", sname, "UNBALANCED_BRACES", str(exc)))

    desc_lines = [ln for ln in desc.splitlines() if ln.strip()]
    if len(desc_lines) > 8:
        findings.append(
            AuditFinding(
                4,
                "HIGH",
                sname,
                "DESCRIPTION_TOO_LONG",
                f".build description has {len(desc_lines)} lines (max 8)",
            )
        )

    link = str(doc.get("link") or "").strip()
    if not link or not link.startswith(("http://", "https://")):
        findings.append(
            AuditFinding(4, "HIGH", sname, "INVALID_POB_LINK", f".build link is missing or non-URL: {link!r}")
        )

    # 4.3 Zero-drift prose skill & unique verification
    equipped_skill_names = {eq.name for eq in st.skills if eq.enabled}
    equipped_by_name = {eq.name: eq for eq in st.skills if eq.enabled}
    equipped_uniques = {it.name for it in st.items.values() if it.rarity == "Unique"}

    # Check description + skill tooltips for stale skill mentions
    prose_blobs = [desc] + [
        str(sk.get("additional_text") or "") for sk in (doc.get("skills") or ()) if isinstance(sk, Mapping)
    ]
    combined_prose = "\n".join(prose_blobs)

    equipped_support_aliases: set[str] = set()
    for eq in st.skills:
        if not eq.enabled:
            continue
        for sn in eq.supports:
            equipped_support_aliases.add(sn.lower())
            equipped_support_aliases.add(exp._loc_support(sn, "zh_TW").lower())

    def _has_skill_ctx_mention(text: str, al: str) -> bool:
        esc = re.escape(al)
        return bool(
            re.search(
                rf"(?:開啟|使用|掛上|開|常駐|放|施放)\s*{esc}|{esc}\s*(?:精魂技|光環|詛咒|技能|常駐|buff)",
                text,
                re.IGNORECASE,
            )
        )

    seen_stale_sk: set[str] = set()
    for alias, canon in skill_aliases.items():
        if canon in equipped_skill_names or canon in seen_stale_sk:
            continue
        if alias in equipped_support_aliases and not _has_skill_ctx_mention(combined_prose, alias):
            continue
        # Avoid false positives on short common words like "Shroud" inside "Sorrowshroud" (word boundary handles EN)
        if _mention_present(combined_prose, alias):
            seen_stale_sk.add(canon)
            findings.append(
                AuditFinding(
                    4,
                    "CRITICAL",
                    sname,
                    "STALE_PROSE_SKILL",
                    f".build prose mentions skill {canon!r} (matched {alias!r}) which is NOT equipped on skill bar "
                    f"{sorted(equipped_skill_names)}",
                )
            )

    seen_stale_u: set[str] = set()
    for alias, canon in unique_aliases.items():
        if canon in equipped_uniques or canon in seen_stale_u:
            continue
        if _mention_present(desc, alias):
            seen_stale_u.add(canon)
            findings.append(
                AuditFinding(
                    4,
                    "HIGH",
                    sname,
                    "STALE_PROSE_UNIQUE",
                    f".build description mentions unique {canon!r} which is NOT equipped in items {sorted(equipped_uniques)}",
                )
            )

    # 4.4 Weapon Set label consistency (`Set I` / `Set II` / `Set III` & `套裝 I/II/III`)
    for ws_num, pat in _SET_SEGMENT_PATTERNS:
        for m in pat.finditer(desc):
            seg = m.group(1)
            for alias, canon in skill_aliases.items():
                if canon not in equipped_by_name:
                    continue
                if _mention_present(seg, alias):
                    eq = equipped_by_name[canon]
                    if ws_num not in eq.weapon_sets:
                        findings.append(
                            AuditFinding(
                                4,
                                "HIGH",
                                sname,
                                "MISLABELED_WEAPON_SET",
                                f".build prose lists {canon!r} under Weapon Set {ws_num}, "
                                f"but actual weapon_sets={sorted(eq.weapon_sets)}",
                            )
                        )

    # 4.4b Unreachable rotation step check (Boss rotation mentions a Glory/Banner skill with 0% Boss uptime or off WS2!)
    boss_line = next(
        (ln for ln in desc_lines if ("{Boss:}" in ln or "{打王：}" in ln)),
        "",
    )
    if boss_line:
        for alias, canon in skill_aliases.items():
            if canon not in equipped_by_name:
                continue
            if not _mention_present(boss_line, alias):
                continue
            eq = equipped_by_name[canon]
            if 2 not in eq.weapon_sets and canon != "Engage":
                findings.append(
                    AuditFinding(
                        4,
                        "HIGH",
                        sname,
                        "UNREACHABLE_ROTATION_STEP",
                        f".build Boss rotation lists {canon!r}, which is NOT enabled on Weapon Set II ({sorted(eq.weapon_sets)})",
                    )
                )
            elif canon == "War Banner" and sr.sim.boss.glory_uptime <= 0.0:
                findings.append(
                    AuditFinding(
                        4,
                        "HIGH",
                        sname,
                        "UNREACHABLE_ROTATION_STEP",
                        ".build Boss rotation lists 'War Banner' with 0% simulated Boss uptime",
                    )
                )
            elif canon == "Archon of Chayula" and sr.sim.boss.archon_uptime <= 0.0:
                findings.append(
                    AuditFinding(
                        4,
                        "HIGH",
                        sname,
                        "UNREACHABLE_ROTATION_STEP",
                        ".build Boss rotation lists 'Archon of Chayula' with 0% simulated Boss uptime",
                    )
                )

    # 4.5 Structural cross-check: .build skills, inventory items, and passives/masteries MUST match BuildState!
    gem_map = gm.load_all_gem_meta()
    doc_skill_entries: list[tuple[str, tuple[str, ...]]] = []
    for sk_obj in doc.get("skills") or ():
        if isinstance(sk_obj, Mapping) and sk_obj.get("id"):
            sup_ids = tuple(
                str(s["id"]) for s in (sk_obj.get("support_skills") or ()) if isinstance(s, Mapping) and s.get("id")
            )
            doc_skill_entries.append((str(sk_obj["id"]), sup_ids))

    expected_skill_entries: list[tuple[str, tuple[str, ...], str]] = []
    for eq in st.skills:
        if not eq.enabled:
            continue
        exp_id = gm.get_gem_meta(eq.name, meta=gem_map).metadata_id
        exp_sups = tuple(gm.get_gem_meta(sn, meta=gem_map).metadata_id for sn in eq.supports)
        expected_skill_entries.append((exp_id, exp_sups, eq.name))

    remaining_doc_skills = list(doc_skill_entries)
    for exp_id, exp_sups, eq_name in expected_skill_entries:
        exact_idx = next(
            (i for i, (did, dsups) in enumerate(remaining_doc_skills) if did == exp_id and dsups == exp_sups),
            None,
        )
        if exact_idx is not None:
            remaining_doc_skills.pop(exact_idx)
            continue
        same_id_idx = next((i for i, (did, _) in enumerate(remaining_doc_skills) if did == exp_id), None)
        if same_id_idx is None:
            findings.append(
                AuditFinding(
                    4,
                    "CRITICAL",
                    sname,
                    "BUILD_SKILLS_MISMATCH",
                    f".build skills array is missing equipped skill {eq_name!r} ({exp_id})",
                )
            )
            continue
        _, doc_sups = remaining_doc_skills.pop(same_id_idx)
        exp_counter = Counter(exp_sups)
        doc_counter = Counter(doc_sups)
        missing_sups = sorted((exp_counter - doc_counter).elements())
        extra_sups = sorted((doc_counter - exp_counter).elements())
        if missing_sups or extra_sups:
            findings.append(
                AuditFinding(
                    4,
                    "CRITICAL",
                    sname,
                    "BUILD_SKILLS_MISMATCH",
                    f".build skill {eq_name!r} support mismatch: missing={missing_sups}, extra={extra_sups}",
                )
            )
    for extra_id, extra_sups in remaining_doc_skills:
        findings.append(
            AuditFinding(
                4,
                "CRITICAL",
                sname,
                "BUILD_EXTRA_SKILL",
                f".build skills array contains extra unequipped skill occurrence: {extra_id} (supports={list(extra_sups)})",
            )
        )

    doc_inv_by_key: dict[tuple[str, int, int], Mapping[str, Any]] = {}
    for inv_obj in doc.get("inventory_slots") or ():
        if isinstance(inv_obj, Mapping) and inv_obj.get("inventory_id"):
            k_inv = (str(inv_obj["inventory_id"]), int(inv_obj.get("slot_x", 0)), int(inv_obj.get("slot_y", 0)))
            doc_inv_by_key[k_inv] = inv_obj
    _doc_title = str(doc.get("name") or "").strip() or str(doc.get("title") or "").strip()
    _doc_author = str(doc.get("author") or "").strip()
    if _doc_title or _doc_author:
        loc_doc: exp.ExportLocale = (
            "zh_TW" if any("\u4e00" <= _ch <= "\u9fff" for _ch in f"{_doc_title}{_doc_author}") else "en"
        )
    else:
        loc_doc = st.spec.locale
    expected_inv_keys = exp.expected_inventory_slot_keys(st.items)
    slot_by_inv_key = {v: k for k, v in exp._SLOT_TO_INVENTORY_ID.items()}
    for missing_key in sorted(expected_inv_keys - set(doc_inv_by_key)):
        findings.append(
            AuditFinding(
                4,
                "CRITICAL",
                sname,
                "BUILD_ITEMS_MISMATCH",
                f".build inventory is missing expected slot "
                f"{slot_by_inv_key.get(missing_key, missing_key)!r} ({missing_key})",
            )
        )
    for extra_key in sorted(set(doc_inv_by_key) - expected_inv_keys):
        findings.append(
            AuditFinding(
                4,
                "CRITICAL",
                sname,
                "BUILD_EXTRA_ITEM",
                f".build inventory contains unexpected/extra slot {extra_key}",
            )
        )
    for sl_key, it_obj in st.items.items():
        if sl_key in exp._SLOT_TO_INVENTORY_ID:
            exp_inv_key = exp._SLOT_TO_INVENTORY_ID[sl_key]
            if exp_inv_key in doc_inv_by_key:
                tip_txt = str(doc_inv_by_key[exp_inv_key].get("additional_text") or "")
                exp_tokens = (
                    (it_obj.name, exp._loc_unique(it_obj.name, loc_doc))
                    if it_obj.rarity == "Unique"
                    else (it_obj.base_name, exp._loc_base(it_obj.base_name, loc_doc))
                )
                if not any(tok and tok in tip_txt for tok in exp_tokens):
                    findings.append(
                        AuditFinding(
                            4,
                            "CRITICAL",
                            sname,
                            "BUILD_ITEM_TOOLTIP_MISMATCH",
                            f".build inventory slot {sl_key!r} tooltip does not reference expected item {exp_tokens}",
                        )
                    )

    # 4.6 Unlocalized zh_TW check: flag any English skill/support/base/anoint/unique/mod text leaking into zh_TW!
    if loc_doc == "zh_TW":
        zh_texts = [desc]
        zh_texts.extend(
            str(sk.get("additional_text") or "") for sk in (doc.get("skills") or ()) if isinstance(sk, Mapping)
        )
        zh_texts.extend(
            str(inv.get("additional_text") or "")
            for inv in (doc.get("inventory_slots") or ())
            if isinstance(inv, Mapping)
        )
        zh_texts.extend(
            str(p.get("additional_text") or "")
            for p in (doc.get("passives") or ())
            if isinstance(p, Mapping) and p.get("additional_text")
        )
        leaked_words: list[str] = []
        for blob in zh_texts:
            cleaned = _TAG_RE.sub(" ", blob)
            for m_w in _ENG_WORD_RE.finditer(cleaned):
                w = m_w.group(0)
                if w not in _ALLOWED_EN_TOKENS and w not in leaked_words:
                    leaked_words.append(w)
            for m_s in _SHORT_ENG_LEAK_RE.finditer(cleaned):
                w_s = m_s.group(0)
                if w_s not in leaked_words:
                    leaked_words.append(w_s)
        if leaked_words:
            findings.append(
                AuditFinding(
                    4,
                    "HIGH",
                    sname,
                    "UNLOCALIZED_ZH_TW",
                    f"zh_TW .build text contains unlocalized English word(s): {leaked_words[:8]}",
                    details={"leaked_words": leaked_words[:20]},
                )
            )

    raw_nodes = tg.load_raw_tree()["nodes"]
    doc_pids = {str(p["id"]) for p in (doc.get("passives") or ()) if isinstance(p, Mapping) and p.get("id")}
    ws1_m, ws2_m, _, clean_asc, _ = exp._resolve_mastery_export_sets(st)
    expected_nids = (
        set(st.shared_nodes)
        | set(st.ws1_nodes)
        | set(st.ws2_nodes)
        | set(st.disconnected_nodes)
        | set(clean_asc)
        | {m for m in (ws1_m, ws2_m) if m}
    )
    expected_pids: set[str] = set()
    missing_pids = []
    for nid in sorted(expected_nids):
        pid = str(raw_nodes.get(str(nid), {}).get("id") or "")
        if pid:
            expected_pids.add(pid)
            if pid not in doc_pids:
                missing_pids.append(f"{nid}({pid})")
    if missing_pids:
        findings.append(
            AuditFinding(
                4,
                "CRITICAL",
                sname,
                "BUILD_PASSIVES_MISMATCH",
                f".build passives missing {len(missing_pids)} allocated passive/mastery node(s): {missing_pids[:5]}",
            )
        )
    extra_pids = sorted(doc_pids - expected_pids)
    if extra_pids:
        findings.append(
            AuditFinding(
                4,
                "CRITICAL",
                sname,
                "BUILD_EXTRA_PASSIVE",
                f".build passives contains {len(extra_pids)} extra unallocated passive(s): {extra_pids[:5]}",
            )
        )


@functools.lru_cache(maxsize=1)
def _cached_build_schema_validator() -> jsonschema.Draft202012Validator:
    """Compile and cache the Draft 2020-12 ``.build`` JSON schema validator once per process."""
    schema = se.load_build_schema()
    return jsonschema.Draft202012Validator(schema)


def _audit_pillar_4_exports(
    results: opt.UnifiedBuildResults,
    findings: list[AuditFinding],
    *,
    export_dir: Path | str | None = None,
    stage_docs: Mapping[int, Mapping[str, Any]] | None = None,
    pob_xml_text: str | None = None,
) -> None:
    schema_validator = _cached_build_schema_validator()
    skill_aliases = _known_skill_aliases()
    unique_aliases = _known_unique_aliases()

    docs_to_check: dict[int, Mapping[str, Any]] = {}
    if stage_docs is not None:
        docs_to_check = {int(k): v for k, v in stage_docs.items()}

    xml_text = pob_xml_text
    edir: Path | None = None
    if export_dir is not None:
        edir = Path(export_dir)
        if not edir.is_dir():
            findings.append(
                AuditFinding(4, "CRITICAL", "Pack", "EXPORT_DIR_MISSING", f"Export directory does not exist: {edir}")
            )
            return

        stages_dir = edir / "stages"
        missing_doc_stages = [sr for sr in results.ordered_stages() if sr.stage_num not in docs_to_check]
        if missing_doc_stages:
            if not stages_dir.is_dir():
                findings.append(
                    AuditFinding(
                        4, "CRITICAL", "Pack", "MISSING_STAGES_DIR", f"Missing exported stages directory: {stages_dir}"
                    )
                )
            else:
                for sr in missing_doc_stages:
                    expected_f = stages_dir / exp._stage_filename(results.spec, sr.state.stage)
                    if not expected_f.is_file():
                        findings.append(
                            AuditFinding(
                                4,
                                "CRITICAL",
                                sr.stage_name,
                                "MISSING_BUILD_FILE",
                                f"Expected exported .build file not found: {expected_f}",
                            )
                        )
                        continue
                    try:
                        docs_to_check[sr.stage_num] = json.loads(expected_f.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError) as exc:
                        findings.append(
                            AuditFinding(
                                4,
                                "CRITICAL",
                                sr.stage_name,
                                "CORRUPT_BUILD_JSON",
                                f"Failed to parse exported .build JSON ({expected_f}): {exc}",
                            )
                        )

        pob_dir = edir / "pob2"
        if xml_text is None:
            if not pob_dir.is_dir():
                findings.append(
                    AuditFinding(4, "CRITICAL", "Pack", "MISSING_POB_DIR", f"Missing PoB2 directory: {pob_dir}")
                )
            else:
                expected_xml = pob_dir / f"{results.spec.build_id}_1.0.xml"
                if expected_xml.is_file():
                    xml_text = expected_xml.read_text(encoding="utf-8")
                else:
                    xml_files = sorted(pob_dir.glob("*.xml"))
                    if not xml_files:
                        findings.append(
                            AuditFinding(4, "CRITICAL", "Pack", "MISSING_POB_XML", f"No PoB2 .xml found in {pob_dir}")
                        )
                    else:
                        xml_text = xml_files[0].read_text(encoding="utf-8")

        # Flag stale exports when results JSON is newer than exported stage .build files.
        res_json_candidates: list[Path] = []
        spec_rp = getattr(results.spec, "results_path", None)
        if spec_rp is not None:
            res_json_candidates.append(Path(spec_rp))
        res_json_candidates.append(edir / f"{results.spec.build_id}_unified_results.json")
        res_json_candidates.extend(sorted(edir.glob("*results*.json")))
        existing_res_jsons = [p for p in dict.fromkeys(res_json_candidates) if p.is_file()]
        if existing_res_jsons and stages_dir.is_dir():
            newest_results_json = max(existing_res_jsons, key=lambda p: p.stat().st_mtime_ns)
            newest_mtime = newest_results_json.stat().st_mtime_ns
            for sr in results.ordered_stages():
                build_f = stages_dir / exp._stage_filename(results.spec, sr.state.stage)
                if build_f.is_file() and newest_mtime > build_f.stat().st_mtime_ns:
                    findings.append(
                        AuditFinding(
                            4,
                            "HIGH",
                            sr.stage_name,
                            "STALE_EXPORT",
                            f"Exported .build file {build_f.name} is older than results JSON {newest_results_json.name} "
                            "(re-run export after updating results)",
                        )
                    )

    for sr in results.ordered_stages():
        doc = docs_to_check.get(sr.stage_num)
        if doc is not None:
            _audit_stage_doc_consistency(
                sr,
                doc,
                findings,
                schema_validator=schema_validator,
                skill_aliases=skill_aliases,
                unique_aliases=unique_aliases,
            )

    if xml_text is not None:
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as exc:
            findings.append(AuditFinding(4, "CRITICAL", "Pack", "INVALID_POB_XML", f"XML parse error: {exc}"))
            return
        ordered = results.ordered_stages()
        specs = root.findall("./Tree/Spec")
        item_sets = root.findall("./Items/ItemSet")
        skill_sets = root.findall("./Skills/SkillSet")
        xml_items_by_id = {str(it_el.attrib.get("id")): (it_el.text or "") for it_el in root.findall("./Items/Item")}
        if len(specs) != len(ordered):
            findings.append(
                AuditFinding(
                    4,
                    "CRITICAL",
                    "Pack",
                    "XML_SPEC_COUNT_MISMATCH",
                    f"PoB2 XML has {len(specs)} <Spec> elements, expected {len(ordered)}",
                )
            )
        if len(item_sets) != len(ordered):
            findings.append(
                AuditFinding(
                    4,
                    "CRITICAL",
                    "Pack",
                    "XML_ITEMSET_COUNT_MISMATCH",
                    f"PoB2 XML has {len(item_sets)} <ItemSet> elements, expected {len(ordered)}",
                )
            )
        if len(skill_sets) != len(ordered):
            findings.append(
                AuditFinding(
                    4,
                    "CRITICAL",
                    "Pack",
                    "XML_SKILLSET_COUNT_MISMATCH",
                    f"PoB2 XML has {len(skill_sets)} <SkillSet> elements, expected {len(ordered)}",
                )
            )
        if not xml_items_by_id:
            findings.append(
                AuditFinding(4, "CRITICAL", "Pack", "XML_ITEMS_MISSING", "PoB2 XML <Items> has 0 <Item> definitions")
            )
        for idx_s, sr in enumerate(ordered):
            st = sr.state
            sname = sr.stage_name
            # Cross-check XML Items (slot presence AND item name/base match!) per stage
            if idx_s < len(item_sets):
                slot_map = {
                    str(sl.attrib.get("name")): str(sl.attrib.get("itemId"))
                    for sl in item_sets[idx_s].findall("Slot")
                    if sl.attrib.get("itemId") and sl.attrib.get("itemId") != "0"
                }
                for sl_k, it_obj in st.items.items():
                    pob_sl = exp._SLOT_TO_POB_NAME.get(sl_k)
                    if not pob_sl:
                        continue
                    if pob_sl not in slot_map or slot_map[pob_sl] not in xml_items_by_id:
                        findings.append(
                            AuditFinding(
                                4,
                                "CRITICAL",
                                sname,
                                "XML_ITEMS_MISSING",
                                f"PoB2 XML ItemSet[{idx_s + 1}] missing equipped slot {pob_sl!r} ({sl_k})",
                            )
                        )
                    else:
                        item_txt = xml_items_by_id[slot_map[pob_sl]]
                        if it_obj.base_name not in item_txt or (
                            it_obj.rarity == "Unique" and it_obj.name not in item_txt
                        ):
                            findings.append(
                                AuditFinding(
                                    4,
                                    "CRITICAL",
                                    sname,
                                    "XML_ITEM_MISMATCH",
                                    f"PoB2 XML ItemSet[{idx_s + 1}] slot {pob_sl!r} item text does not match "
                                    f"{it_obj.name!r} ({it_obj.base_name!r})",
                                )
                            )
            # Cross-check XML Passives & Masteries per stage (exact: missing AND extra!)
            if idx_s < len(specs):
                sp_el = specs[idx_s]
                xml_nodes = {n.strip() for n in (sp_el.attrib.get("nodes") or "").split(",") if n.strip()}
                for ws_tag in ("./WeaponSet1", "./WeaponSet2"):
                    for ws_el in sp_el.findall(ws_tag):
                        xml_nodes.update(n.strip() for n in (ws_el.attrib.get("nodes") or "").split(",") if n.strip())
                ws1_m, ws2_m, _, clean_asc, _ = exp._resolve_mastery_export_sets(st)
                exp_xml_nodes = (
                    set(st.shared_nodes)
                    | set(st.ws1_nodes)
                    | set(st.ws2_nodes)
                    | set(st.disconnected_nodes)
                    | set(clean_asc)
                    | {m for m in (ws1_m, ws2_m) if m}
                )
                missing_xn = sorted(exp_xml_nodes - xml_nodes)
                if missing_xn:
                    findings.append(
                        AuditFinding(
                            4,
                            "CRITICAL",
                            sname,
                            "XML_PASSIVES_MISMATCH",
                            f"PoB2 XML Spec[{idx_s + 1}] missing {len(missing_xn)} passive/mastery node(s): {missing_xn[:5]}",
                        )
                    )
                quest_xml_nodes = {
                    str(n)
                    for n in cc_mod.pob2_quest_reward_nodes_and_overrides(st.stage.act_num, st.campaign_choices)[0]
                }
                extra_xn = sorted(xml_nodes - exp_xml_nodes - quest_xml_nodes)
                if extra_xn:
                    findings.append(
                        AuditFinding(
                            4,
                            "CRITICAL",
                            sname,
                            "XML_EXTRA_PASSIVE",
                            f"PoB2 XML Spec[{idx_s + 1}] contains {len(extra_xn)} extra unallocated node(s): {extra_xn[:5]}",
                        )
                    )
            # Cross-check XML Skills, Support Gems AND set1/set2 bindings (ordered multiset, duplicates safe!)
            if idx_s < len(skill_sets):
                actual_xml_skills: list[tuple[str, tuple[str, ...], frozenset[int]]] = []
                for sk_el in skill_sets[idx_s].findall("Skill"):
                    gems = [
                        str(g.attrib.get("nameSpec") or "") for g in sk_el.findall("Gem") if g.attrib.get("nameSpec")
                    ]
                    if not gems:
                        continue
                    active_sets = frozenset(
                        ws for ws in (1, 2) if str(sk_el.attrib.get(f"set{ws}", "")).strip().lower() == "true"
                    )
                    actual_xml_skills.append((gems[0], tuple(gems[1:]), active_sets))
                expected_xml_skills = [
                    (
                        eq.name,
                        tuple(eq.supports),
                        frozenset(ws for ws in (1, 2) if ws in eq.weapon_sets),
                    )
                    for eq in st.skills
                    if eq.enabled and any(ws in (1, 2) for ws in eq.weapon_sets)
                ]
                remaining_xml_skills = list(actual_xml_skills)
                for eq_name, exp_sups, exp_sets in expected_xml_skills:
                    exact_full_idx = next(
                        (
                            i
                            for i, (nm, sups, sets) in enumerate(remaining_xml_skills)
                            if nm == eq_name and sups == exp_sups and sets == exp_sets
                        ),
                        None,
                    )
                    exact_idx = (
                        exact_full_idx
                        if exact_full_idx is not None
                        else next(
                            (
                                i
                                for i, (nm, sups, _sets) in enumerate(remaining_xml_skills)
                                if nm == eq_name and sups == exp_sups
                            ),
                            None,
                        )
                    )
                    same_idx = (
                        exact_idx
                        if exact_idx is not None
                        else next(
                            (i for i, (nm, _sups, _sets) in enumerate(remaining_xml_skills) if nm == eq_name),
                            None,
                        )
                    )
                    if same_idx is None:
                        findings.append(
                            AuditFinding(
                                4,
                                "CRITICAL",
                                sname,
                                "XML_SKILLS_MISMATCH",
                                f"PoB2 XML SkillSet[{idx_s + 1}] missing equipped skill {eq_name!r}",
                            )
                        )
                        continue
                    _, xml_sups, xml_sets = remaining_xml_skills.pop(same_idx)
                    if exact_idx is None:
                        exp_c, xml_c = Counter(exp_sups), Counter(xml_sups)
                        missing_xml_sups = sorted((exp_c - xml_c).elements())
                        extra_xml_sups = sorted((xml_c - exp_c).elements())
                        if missing_xml_sups or extra_xml_sups:
                            findings.append(
                                AuditFinding(
                                    4,
                                    "CRITICAL",
                                    sname,
                                    "XML_SUPPORTS_MISMATCH",
                                    f"PoB2 XML SkillSet[{idx_s + 1}] skill {eq_name!r} support mismatch: "
                                    f"missing={missing_xml_sups}, extra={extra_xml_sups}",
                                )
                            )
                    if xml_sets != exp_sets:
                        findings.append(
                            AuditFinding(
                                4,
                                "CRITICAL",
                                sname,
                                "XML_WEAPON_SET_MISMATCH",
                                f"PoB2 XML SkillSet[{idx_s + 1}] skill {eq_name!r} set1/set2={sorted(xml_sets)} "
                                f"does not match expected weapon_sets={sorted(exp_sets)}",
                            )
                        )
                for extra_name, extra_sups, _ in remaining_xml_skills:
                    findings.append(
                        AuditFinding(
                            4,
                            "CRITICAL",
                            sname,
                            "XML_EXTRA_SKILL",
                            f"PoB2 XML SkillSet[{idx_s + 1}] contains extra skill occurrence {extra_name!r} "
                            f"(supports={list(extra_sups)})",
                        )
                    )

        xml_errs = val.validate_pob_xml_export(xml_text)
        for xe in xml_errs:
            findings.append(AuditFinding(4, "CRITICAL", "Pack", "POB_XML_VALIDATION_FAIL", xe))


# ===========================================================================
# Public Entrypoint
# ===========================================================================


def audit_unified_results(
    results: opt.UnifiedBuildResults,
    *,
    export_dir: Path | str | None = None,
    stage_docs: Mapping[int, Mapping[str, Any]] | None = None,
    pob_xml_text: str | None = None,
    recheck_optimality: bool = True,
) -> UnifiedAuditReport:
    """Run the 4-pillar pre-deploy audit on ``results`` (and optional exported `.build` / PoB2 XML)."""
    findings: list[AuditFinding] = []
    ordered = results.ordered_stages()
    # Pillar 1 pack-wide invariant: permanent PoE2 1.0+ campaign quest choices MUST NOT mutate after unlock.
    for cc_err in cc_mod.audit_permanent_campaign_consistency(
        [(sr.stage_num, sr.state.campaign_choices) for sr in ordered]
    ):
        findings.append(AuditFinding(1, "CRITICAL", "Pack", "PERMANENT_CAMPAIGN_CHOICE_DRIFT", cc_err))
    prev_sr: opt.UnifiedStageResult | None = None
    graph_cache: dict[tuple[str, str, str], tg.TreeGraph] = {}

    for sr in ordered:
        g_key = (sr.state.spec.class_name, sr.state.ascendancy_id, sr.state.spec.tree_root)
        graph = graph_cache.get(g_key)
        if graph is None:
            graph = tg.TreeGraph(class_name=g_key[0], ascendancy_id=g_key[1], roots=[g_key[2]])
            graph_cache[g_key] = graph
        try:
            fresh_sim = sim.evaluate_build_state(sr.state)
        except (KeyError, ValueError) as exc:
            findings.append(
                AuditFinding(
                    1,
                    "CRITICAL",
                    sr.stage_name,
                    "SIM_EVAL_ERROR",
                    f"Failed to evaluate stage {sr.stage_name!r}: {type(exc).__name__}: {exc}",
                    details={"error_type": type(exc).__name__, "error": str(exc)},
                )
            )
            _audit_pillar_1_legality(sr, None, findings, graph=graph)
            prev_sr = sr
            continue
        use_prev = (
            prev_sr
            if (prev_sr is not None and (sr.state.stage.is_campaign or prev_sr.stage_num == sr.stage_num - 1))
            else None
        )
        _audit_pillar_1_legality(sr, fresh_sim, findings, graph=graph)
        _audit_pillar_2_optimality(
            sr, fresh_sim, findings, prev_sr=use_prev, recheck_optimality=recheck_optimality, graph=graph
        )
        _audit_pillar_3_playfeel(sr, fresh_sim, findings, prev_sr=use_prev)
        # Wave 23 warning-level build intelligence diagnostics (MEDIUM / LOW — never block hard gates).
        if sr.state.stage.tier in ("late", "chase"):
            _, _rw_exp = sim.sc.campaign_ledger(sr.state.stage.char_lv, choices=sr.state.campaign_choices)
            _ws_exp_checks: list[tuple[str, Any]] = [("WS1", fresh_sim.ws1_stats), ("WS2", fresh_sim.ws2_stats)]
            if getattr(fresh_sim, "ws3_stats", None) is not None:
                _ws_exp_checks.append(("WS3", fresh_sim.ws3_stats))
            for _ws_lbl, _wst in _ws_exp_checks:
                for _rk, _rraw, _rmax in (
                    ("Fire", _wst.fire_res_raw + _rw_exp.net_res_pct["fire"], _wst.max_fire_res),
                    ("Cold", _wst.cold_res_raw + _rw_exp.net_res_pct["cold"], _wst.max_cold_res),
                    ("Lightning", _wst.light_res_raw + _rw_exp.net_res_pct["lightning"], _wst.max_light_res),
                ):
                    _overcap = float(_rraw) - float(_rmax)
                    if _overcap < 30.0:
                        findings.append(
                            AuditFinding(
                                1,
                                "LOW",
                                sr.stage_name,
                                "EXPOSURE_OVERCAP_LOW",
                                f"{_ws_lbl} {_rk} Resistance overcap is {_overcap:.1f}% (<30% Exposure buffer)",
                                details={"weapon_set": _ws_lbl, "resistance": _rk, "overcap_pct": round(_overcap, 1)},
                            )
                        )
        # Flag unbacked combat toggle assumptions if any asc_choices flags lack matching skill/item sources.
        _asc_c = sr.state.asc_choices or {}
        if bool(_asc_c.get("assume_surrounded")):
            _has_surr = any(
                getattr(it, "name", "") in ("Constricting Command", "Surrounded")
                for it in (sr.state.items or {}).values()
                if it is not None
            )
            if not _has_surr:
                findings.append(
                    AuditFinding(
                        1,
                        "MEDIUM",
                        sr.stage_name,
                        "UNBACKED_CONFIG_FLAG",
                        "asc_choices sets assume_surrounded without a backing surrounded-enabling item",
                    )
                )
        for _di in build_intel.diff_build_invariants(use_prev.state if use_prev is not None else None, sr.state):
            findings.append(
                AuditFinding(
                    1,
                    "MEDIUM" if _di.severity == "HIGH" else "LOW",
                    sr.stage_name,
                    _di.code,
                    _di.message,
                )
            )
        prev_sr = sr

    if export_dir is not None or stage_docs is not None or pob_xml_text is not None:
        _audit_pillar_4_exports(
            results,
            findings,
            export_dir=export_dir,
            stage_docs=stage_docs,
            pob_xml_text=pob_xml_text,
        )

    sev_counts: dict[str, int] = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "INFO": 0}
    pillar_counts: dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
    for f in findings:
        sev_counts[f.severity] = sev_counts.get(f.severity, 0) + 1
        pillar_counts[f.pillar] = pillar_counts.get(f.pillar, 0) + 1

    locked_counts = {sr.stage_name: int(getattr(sr.optimality_audit, "locked_node_count", 0) or 0) for sr in ordered}
    passed = not any(f.severity in _FAIL_SEVERITIES for f in findings)
    return UnifiedAuditReport(
        passed=passed,
        findings=findings,
        summary={
            "build_id": results.spec.build_id,
            "stages_audited": len(ordered),
            "passed": passed,
            "severity_counts": sev_counts,
            "pillar_counts": pillar_counts,
            "locked_node_counts": locked_counts,
        },
    )
