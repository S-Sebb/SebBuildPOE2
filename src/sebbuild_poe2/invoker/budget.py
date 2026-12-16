"""Offline whole-build cost audit and budget gating for Invoker Dagger.

Strictly separates:
1. **Verified market prices** from committed ``Conquerors of Wraeclast`` (2026-12-16) ``poe.ninja`` snapshots:
   - ``economy_snapshot_2026_12_16.json`` (Currency, Runes, SoulCores, Delirium Liquid Emotions,
     Uncut Skill/Spirit/Support Gems, Lineage Support Gems)
   - ``data/poe2db_1.0/special_variant_market_2026-12-16.json`` (Unique items & corrupted/cultivated variants)
2. **Modeled prices** from ``sebbuild_poe2.core.jewel_engine.estimate_jewel_price_div`` (Jewels).
3. **Unknown / unpriced items** (Rare equipment pieces, Magic flasks/charms, unquoted items) —
   NEVER treated as zero and NEVER invented. Whole-build gates require reserving explicit headroom
   for unknown slots underneath the target budget (Mid: 6 Div whole build; Late: 25 Div whole build).
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import special_variants as sv
from sebbuild_poe2.core.item_model import LiteralItem
from sebbuild_poe2.invoker import sim_base as v10

__all__ = [
    "WHOLE_BUILD_BUDGET_TARGETS_DIV",
    "WHOLE_BUILD_MIN_UNKNOWN_HEADROOM_DIV",
    "audit_stage_whole_build_budget",
    "load_economy_snapshot",
    "verified_anoint_cost_div",
]

ECONOMY_SNAPSHOT_PATH = Path(__file__).resolve().with_name("economy_snapshot_2026_12_16.json")

# User-approved whole-build targets (supersedes separate jewel allowances for published Mid & Late picks).
WHOLE_BUILD_BUDGET_TARGETS_DIV: dict[str, float | None] = {
    "early": None,
    "mid": 6.0,
    "late": 25.0,
    "chase": None,
}

# Explicit minimum headroom reserved for unpriced rare gear + magic flasks/charms so missing costs
# are NEVER treated as zero when gating whole-build targets.
WHOLE_BUILD_MIN_UNKNOWN_HEADROOM_DIV: dict[str, float] = {
    "mid": 1.50,  # >= 1.50 Div reserved for 10 Mid rare items + magic flasks/charms -> known <= 4.50 Div
    "late": 10.00,  # >= 10.00 Div reserved for 10 Late rare items + magic flask/charms -> known <= 15.00 Div
}

_ASCENDANCY_INNATE_SKILLS = frozenset({"Elemental Expression", "Unbound Avatar"})
_SPIRIT_RESERVATION_SKILLS = frozenset(
    {
        "Grim Bargain",
        "Ghost Dance",
        "Wind Dancer",
        "Herald of Ice",
        "Herald of Thunder",
        "Herald of Ash",
        "Elemental Conflux",
        "Attrition",
        "Cloak of Darkness",
    }
)


@functools.lru_cache(maxsize=1)
def load_economy_snapshot() -> dict:
    return json.loads(ECONOMY_SNAPSHOT_PATH.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def _flat_verified_prices() -> dict[str, tuple[float, str]]:
    """Return ``{item_name: (price_div, source_tag)}`` across exchange + base unique snapshots."""
    snap = load_economy_snapshot()
    out: dict[str, tuple[float, str]] = {}
    for cat, entries in snap.get("categories", {}).items():
        for nm, info in entries.items():
            out[nm] = (float(info["price_div"]), f"poe.ninja:{cat} ({snap['snapshot_date']})")
    sv_path = P.POE2DB_DIR / "special_variant_market_2026-12-16.json"
    if sv_path.exists():
        sv_doc = json.loads(sv_path.read_text(encoding="utf-8"))
        sdate = str(sv_doc.get("snapshot_date", "2026-12-16"))
        for nm, info in sv_doc.get("base_uniques", {}).items():
            out.setdefault(nm, (float(info["price_div"]), f"poe.ninja:UniqueOverview ({sdate})"))
    return out


@functools.lru_cache(maxsize=1)
def _lineage_support_prices() -> dict[str, tuple[float, str]]:
    snap = load_economy_snapshot()
    sdate = str(snap.get("snapshot_date", "2026-12-16"))
    return {
        nm: (float(info["price_div"]), f"poe.ninja:LineageSupportGems ({sdate})")
        for nm, info in snap.get("categories", {}).get("LineageSupportGems", {}).items()
    }


@functools.lru_cache(maxsize=1)
def _delirium_emotion_map() -> dict[str, tuple[str, float]]:
    snap = load_economy_snapshot()
    out: dict[str, tuple[str, float]] = {}
    for nm, info in snap.get("categories", {}).get("Delirium", {}).items():
        if not nm.startswith("Ancient "):
            out[nm.replace(" ", "")] = (nm, float(info["price_div"]))
    return out


@functools.lru_cache(maxsize=1)
def _notable_recipe_by_name() -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for node in v10.RAW_NODES.values():
        nm = node.get("name")
        rec = node.get("recipe")
        if nm and rec:
            out[str(nm)] = tuple(str(x) for x in rec)
    return out


def verified_anoint_cost_div(anoint_name: str | None) -> tuple[float | None, list[tuple[str, float]]]:
    """Return exact verified Liquid Emotion recipe cost in Div for a notable anoint."""
    if not anoint_name:
        return None, []
    rec = _notable_recipe_by_name().get(anoint_name)
    if not rec:
        return None, []
    del_map = _delirium_emotion_map()
    parts: list[tuple[str, float]] = []
    tot = 0.0
    for oil in rec:
        hit = del_map.get(oil.replace(" ", ""))
        if hit is None:
            return None, []
        parts.append(hit)
        tot += hit[1]
    return round(tot, 6), parts


def _clean_augment_name(aug: str) -> str:
    return re.sub(r"\s*\([^)]*\)$", "", aug).strip()


def audit_stage_whole_build_budget(
    tier: str,
    *,
    items: Sequence[LiteralItem],
    jewels: Sequence[je.Jewel],
    sbar: Sequence[tuple[str, Sequence[str], str]],
    skill_levels: Mapping[str, int],
    skill_qualities: Mapping[str, int],
    amulet_anoint: str | None,
    use_lavianga: bool,
    special_variant_id: str | None = None,
    charm_count: int = 2,
) -> dict:
    """Compute a complete, zero-double-count whole-build budget audit separating verified, modeled, and unknown costs."""
    t = tier.strip().lower()
    prices = _flat_verified_prices()
    lineage_prices = _lineage_support_prices()
    sv_catalog = sv.get_all_special_variants()
    sv_obj = sv_catalog.get(special_variant_id) if special_variant_id else None

    verified_items: list[dict] = []
    modeled_items: list[dict] = []
    unknown_items: list[dict] = []
    uncertainty_notes: list[str] = []

    def _add_ver(category: str, name: str, price_div: float, source: str, qty: int = 1) -> None:
        verified_items.append(
            {
                "category": category,
                "name": name,
                "qty": qty,
                "unit_div": round(price_div, 6),
                "total_div": round(price_div * qty, 6),
                "source": source,
            }
        )

    def _add_unk(category: str, name: str, reason: str) -> None:
        unknown_items.append({"category": category, "name": name, "reason": reason})

    # 1. Equipped Gear (10 non-jewel slots) & Augments (each counted exactly once)
    sv_handled_slot: str | None = sv_obj.slot if sv_obj is not None else None
    sv_counted = False
    for it in items:
        if it.slot.startswith("Jewel"):
            continue
        is_sv_slot = sv_handled_slot is not None and (
            it.slot == sv_handled_slot
            or (sv_handled_slot == "Weapon1" and it.slot in ("Weapon1", "Offhand1", "Weapon2", "Offhand2"))
        )
        if is_sv_slot and sv_obj is not None:
            if not sv_counted:
                if sv_obj.pricing.is_verified_priced and sv_obj.pricing.price_div is not None:
                    _add_ver(
                        "gear_special_variant",
                        f"{it.slot}: {sv_obj.display_name}",
                        float(sv_obj.pricing.price_div),
                        sv_obj.pricing.source,
                    )
                else:
                    _add_unk(
                        "gear_special_variant",
                        f"{it.slot}: {sv_obj.display_name}",
                        "unpriced_what_if in market snapshot",
                    )
                sv_counted = True
            elif it.rarity == "Rare":
                _add_unk(
                    "gear_rare",
                    f"{it.slot}: Rare {it.base_name} (ilvl {it.ilvl})",
                    "rare equipment not priced in exchange/unique snapshots",
                )
        elif it.rarity == "Unique":
            hit = prices.get(it.name)
            if hit is not None:
                _add_ver("gear_unique", f"{it.slot}: {it.name}", hit[0], hit[1])
            else:
                _add_unk("gear_unique", f"{it.slot}: {it.name}", "unique missing from committed market snapshot")
        else:
            _add_unk(
                "gear_rare",
                f"{it.slot}: Rare {it.base_name} (ilvl {it.ilvl})",
                "rare equipment not priced in exchange/unique snapshots",
            )

        for aug in it.augments:
            anm = _clean_augment_name(aug)
            hit = prices.get(anm)
            if hit is not None:
                _add_ver("augment", f"{it.slot}: {anm}", hit[0], hit[1])
            else:
                _add_unk("augment", f"{it.slot}: {anm}", "augment missing from exchange snapshot")

    # 2. Amulet Anoint (exact 3-emotion recipe counted once)
    if amulet_anoint:
        an_div, an_parts = verified_anoint_cost_div(amulet_anoint)
        if an_div is not None:
            recipe_desc = " + ".join(f"{nm}({p:.3f}D)" for nm, p in an_parts)
            _add_ver("anoint", f"{amulet_anoint} [{recipe_desc}]", an_div, "poe.ninja:Delirium + tree-1.0.0.json")
        else:
            _add_unk("anoint", amulet_anoint, "anoint recipe or Liquid Emotion price missing")

    # 3. Flasks & Charms (no double counting)
    _add_unk("flask", "Ultimate Life Flask (Magic)", "magic flask not priced in exchange/unique snapshots")
    if use_lavianga:
        lav_hit = prices.get("Lavianga's Spirits")
        if lav_hit is not None:
            _add_ver("flask", "Lavianga's Spirits (20% Quality)", lav_hit[0], lav_hit[1])
        else:
            _add_unk("flask", "Lavianga's Spirits", "missing from unique snapshot")
    else:
        _add_unk("flask", "Gargantuan Mana Flask (Magic)", "magic flask not priced in exchange/unique snapshots")
    _add_unk(
        "charm",
        f"{charm_count}x Magic Charms (Thawing + Staunching/Grounding)",
        "magic charms not priced in exchange/unique snapshots",
    )

    # 4. Jewels (modeled via core.jewel_engine — clearly separated from verified market totals)
    for jw in jewels:
        c = float(je.estimate_jewel_price_div(jw))
        modeled_items.append(
            {
                "category": "jewel_modeled",
                "socket_nid": str(jw.socket_nid),
                "family": type(jw).__name__,
                "total_div": round(c, 4),
                "source": "core.jewel_engine.estimate_jewel_price_div",
            }
        )

    # 5. Exported Skills, Supports, Sockets & Quality (exact exported gem levels/qualities/links)
    gcp_total = 0
    reg_sup_count = 0
    for sk_name, sups, _ in sbar:
        lv = int(skill_levels.get(sk_name, 1))
        qual = int(skill_qualities.get(sk_name, 0))
        is_asc = sk_name in _ASCENDANCY_INNATE_SKILLS
        is_spirit = sk_name in _SPIRIT_RESERVATION_SKILLS
        if not is_asc:
            if lv >= 18:
                uk = f"Uncut {'Spirit' if is_spirit else 'Skill'} Gem (Level {min(lv, 20)})"
                hit = prices.get(uk)
                if hit is not None:
                    _add_ver("gem_host", f"{sk_name} (Lv{lv}/{qual}Q -> {uk})", hit[0], hit[1])
                else:
                    _add_unk("gem_host", f"{sk_name} (Lv{lv})", "uncut gem level missing from snapshot")
                if lv >= 21:
                    uncertainty_notes.append(
                        f"{sk_name} is Vaal-corrupted Lv{lv} (priced at Lv20 Uncut base; corruption premium unpriced)."
                    )
            else:
                _add_unk(
                    "gem_host",
                    f"{sk_name} (Lv{lv})",
                    "Lv<=17 campaign/early uncut gem not tracked in Lv18-20 exchange overview",
                )

            n_s = len(sups)
            if n_s >= 5:
                jh = prices["Perfect Jeweller's Orb"]
                _add_ver("gem_sockets", f"Perfect Jeweller's Orb ({sk_name}, 5 supports)", jh[0], jh[1])
            elif n_s == 4:
                jh = prices["Greater Jeweller's Orb"]
                _add_ver("gem_sockets", f"Greater Jeweller's Orb ({sk_name}, 4 supports)", jh[0], jh[1])
            elif n_s == 3:
                jh = prices["Lesser Jeweller's Orb"]
                _add_ver("gem_sockets", f"Lesser Jeweller's Orb ({sk_name}, 3 supports)", jh[0], jh[1])

            if qual > 0:
                gcp_total += (qual + 4) // 5  # PoE2 1.0: +5% quality per Gemcutter's Prism

        for sn in sups:
            if sn in lineage_prices:
                lh = lineage_prices[sn]
                _add_ver("gem_lineage_support", f"{sn} (on {sk_name})", lh[0], lh[1])
            else:
                reg_sup_count += 1

    if reg_sup_count > 0:
        sh = prices["Uncut Support Gem (Level 5)"]
        _add_ver("gem_support", "Uncut Support Gem (Level 5)", sh[0], sh[1], qty=reg_sup_count)
    if gcp_total > 0:
        gh = prices["Gemcutter's Prism"]
        _add_ver("gem_quality", "Gemcutter's Prism (5% Quality each)", gh[0], gh[1], qty=gcp_total)

    verified_total = round(sum(float(x["total_div"]) for x in verified_items), 4)
    modeled_total = round(sum(float(x["total_div"]) for x in modeled_items), 4)
    known_total = round(verified_total + modeled_total, 4)

    target_div = WHOLE_BUILD_BUDGET_TARGETS_DIV.get(t)
    min_headroom = WHOLE_BUILD_MIN_UNKNOWN_HEADROOM_DIV.get(t, 0.0)
    remaining_headroom = round(target_div - known_total, 4) if target_div is not None else None
    if target_div is None:
        passes_gate = True
        gate_reason = f"no hard whole-build cap configured for {t}"
    elif remaining_headroom is not None and remaining_headroom >= min_headroom - 1e-9:
        passes_gate = True
        gate_reason = (
            f"PASS: known ({known_total:.2f} Div = {verified_total:.2f} verified + {modeled_total:.2f} modeled) "
            f"leaves {remaining_headroom:.2f} Div headroom (>= {min_headroom:.2f} Div reserve) "
            f"for {len(unknown_items)} unpriced slots inside {target_div:.0f} Div target"
        )
    else:
        passes_gate = False
        gate_reason = (
            f"FAIL: known ({known_total:.2f} Div = {verified_total:.2f} verified + {modeled_total:.2f} modeled) "
            f"leaves only {remaining_headroom:.2f} Div (< {min_headroom:.2f} Div minimum reserve) "
            f"for {len(unknown_items)} unpriced slots inside {target_div:.0f} Div target"
        )

    uncertainty_notes.append(
        f"{len(unknown_items)} equipped slots/items have no verified exchange/unique market quote "
        f"(rare equipment pieces, magic flasks, charms) and are NOT treated as 0 Div."
    )

    return {
        "tier": t,
        "snapshot_league": load_economy_snapshot()["league"],
        "snapshot_date": load_economy_snapshot()["snapshot_date"],
        "target_whole_build_div": target_div,
        "min_unknown_headroom_div": min_headroom if target_div is not None else None,
        "verified_total_div": verified_total,
        "modeled_total_div": modeled_total,
        "known_total_div": known_total,
        "remaining_headroom_for_unknown_div": remaining_headroom,
        "unknown_slot_count": len(unknown_items),
        "passes_whole_build_budget_gate": passes_gate,
        "budget_gate_reason": gate_reason,
        "uncertainty_notes": uncertainty_notes,
        "verified_items": verified_items,
        "modeled_items": modeled_items,
        "unknown_items": unknown_items,
    }
