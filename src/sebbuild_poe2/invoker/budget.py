"""Offline whole-build cost audit and budget gating for Invoker Dagger.

Strictly separates:
1. **Verified market prices** from committed ``Conquerors of Wraeclast`` (2026-12-16) ``poe.ninja`` snapshots:
   - ``economy_snapshot_2026_12_16.json`` (Currency, Runes, SoulCores, Delirium Liquid Emotions,
     Uncut Skill/Spirit/Support Gems, Lineage Support Gems)
   - ``data/poe2db_1.0/special_variant_market_2026-12-16.json`` (Unique items & corrupted/cultivated variants)
2. **Modeled prices** from ``sebbuild_poe2.core.jewel_engine.estimate_jewel_price_div`` (Jewels).
3. **Unpriced / unverified slots** (Rare equipment pieces, Magic flasks/charms, Lv<=17 uncut gems) —
   NEVER treated as zero and NEVER invented as verified prices. Instead, gated stages assign explicit
   per-slot shopping ceilings (``price_status="unverified_shopping_ceiling"``) that must fit inside the
   remaining budget below the stage target (Early: 5.0 Div monotonic progression ceiling; Mid: 6.0 Div;
   Late: 25.0 Div), and explicitly distinguish ``provisional_subtotal_with_unpriced_shopping_ceilings``
   from a true ``verified_whole_build_pass`` (which requires zero unpriced slots).
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import special_variants as sv
from sebbuild_poe2.core.item_model import LiteralItem
from sebbuild_poe2.invoker import sim
from sebbuild_poe2.invoker import sim_base as v10

__all__ = [
    "DEFAULT_UNPRICED_SLOT_SHOPPING_CEILINGS_DIV",
    "WHOLE_BUILD_BUDGET_TARGETS_DIV",
    "audit_stage_whole_build_budget",
    "load_economy_snapshot",
    "verified_anoint_cost_div",
]

ECONOMY_SNAPSHOT_PATH = Path(__file__).resolve().with_name("economy_snapshot_2026_12_18.json")

# User-approved whole-build targets (Mid: 6 Div, Late: 25 Div; Early: <= 5 Div monotonic progression below Mid).
WHOLE_BUILD_BUDGET_TARGETS_DIV: dict[str, float | None] = {
    "early": 5.0,
    "mid": 6.0,
    "late": 25.0,
    "chase": None,
}

# Explicit per-slot shopping ceilings (in Div) for unpriced slots lacking exchange/unique market quotes.
# Every entry is explicitly labeled `price_status="unverified_shopping_ceiling"` — never treated as verified or 0 Div.
DEFAULT_UNPRICED_SLOT_SHOPPING_CEILINGS_DIV: dict[str, dict[str, float]] = {
    "early": {
        "Weapon1": 0.15,
        "Offhand1": 0.15,
        "BodyArmour1": 0.15,
        "Helm1": 0.12,
        "Gloves1": 0.12,
        "Boots1": 0.12,
        "Amulet1": 0.10,
        "Ring1": 0.10,
        "Ring2": 0.10,
        "Belt1": 0.10,
        "LifeFlask": 0.01,
        "ManaFlask": 0.01,
        "Charms": 0.01,
        "LowLevelGem": 0.02,  # per Lv<=17 uncut skill/spirit gem (campaign/early map drop)
    },
    "mid": {
        "Weapon1": 0.35,
        "Offhand1": 0.35,
        "BodyArmour1": 0.35,
        "Helm1": 0.30,
        "Gloves1": 0.30,
        "Boots1": 0.25,
        "Amulet1": 0.20,
        "Ring1": 0.15,
        "Ring2": 0.15,
        "Belt1": 0.08,
        "LifeFlask": 0.01,
        "ManaFlask": 0.01,
        "Charms": 0.01,
        "LowLevelGem": 0.02,
    },
    "late": {
        "Weapon1": 1.80,
        "Offhand1": 1.80,
        "BodyArmour1": 1.60,
        "Helm1": 1.20,
        "Gloves1": 1.10,
        "Boots1": 1.10,
        "Amulet1": 0.90,
        "Ring1": 0.75,
        "Ring2": 0.75,
        "Belt1": 0.35,
        "LifeFlask": 0.02,
        "ManaFlask": 0.02,
        "Charms": 0.03,
        "LowLevelGem": 0.02,
    },
}

_ASCENDANCY_INNATE_SKILLS = frozenset(
    {
        "Elemental Expression",
        "Unbound Avatar",
        "Into the Breach",
        "Herald of Chayula",
        "Dreamer's Wrath",
        "Archon of Chayula",
        "Void Illusion",
        "Keeper of the Flame",
        "Dreamer's Path",
        "Hollow Focus",
        "Hollow Resonance",
        "Hollow Form",
        "Batwing Brume",
        "Lightning Bolt",
        "Blessing of Lunaris",
        "Curtain Call",
        "Midnight Zenith",
        "Shadow Illusion",
    }
)
_SPIRIT_RESERVATION_SKILLS = frozenset(
    {
        "Grim Bargain",
        "Ghost Dance",
        "Wind Dancer",
        "Herald of Ice",
        "Herald of Thunder",
        "Herald of Ash",
        "Herald of Blood",
        "Elemental Conflux",
        "Attrition",
        "Cloak of Darkness",
        "Jagged Edge",
        "Withering Presence",
        "Blink",
        "Blasphemy",
        "Mana Remnants",
        "Cast on Elemental Ailment",
        "Cast on Critical",
        "Reaper's Invocation",
    }
)
_AUGMENT_PRICE_ALIASES: dict[str, str] = {
    "Legacy of Trampletoe": "Aldur's Legacy",
    "Legacy of Foxshade": "Aldur's Legacy",
    "Legacy of Winter's Bite": "Aldur's Legacy",
}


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


def _ceiling_slot_key(slot: str) -> str:
    if slot == "Weapon2":
        return "Weapon1"
    if slot == "Offhand2":
        return "Offhand1"
    return slot


def jewel_cost(jewel: je.Jewel) -> float:
    """Use the same market assumptions as the combat simulator's loadout validation."""
    return je.estimate_jewel_price_div(
        jewel,
        meta_skills=sim.INVOKER_META_SKILLS,
        good_notables=sim.INVOKER_GOOD_NOTABLES,
        build_dump_stats=sim.INVOKER_BUILD_DUMP_STATS,
    )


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
    charm_count: int | None = None,
    shopping_ceilings_override: Mapping[str, float] | None = None,
) -> dict:
    """Compute a complete, zero-double-count whole-build budget audit separating verified, modeled, and unpriced slots.

    Explicitly distinguishes ``verified_whole_build_pass`` (0 unpriced slots) from
    ``provisional_subtotal_with_unpriced_shopping_ceilings`` (verified + modeled + explicit unverified per-slot
    shopping ceilings <= target). Never treats missing costs as zero or fabricates verified market quotes.
    """
    t = tier.strip().lower()
    prices = _flat_verified_prices()
    lineage_prices = _lineage_support_prices()
    sv_catalog = sv.get_all_special_variants()
    sv_obj = sv_catalog.get(special_variant_id) if special_variant_id else None
    ceilings_map: Mapping[str, float] = (
        shopping_ceilings_override
        if shopping_ceilings_override is not None
        else DEFAULT_UNPRICED_SLOT_SHOPPING_CEILINGS_DIV.get(t, {})
    )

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
                "price_status": "verified_market_snapshot",
                "source": source,
            }
        )

    def _add_unk(category: str, slot_key: str, name: str, reason: str) -> None:
        c_div = ceilings_map.get(_ceiling_slot_key(slot_key))
        unknown_items.append(
            {
                "category": category,
                "slot": slot_key,
                "name": name,
                "price_status": "unverified_shopping_ceiling" if c_div is not None else "unknown_unpriced",
                "shopping_ceiling_div": round(float(c_div), 4) if c_div is not None else None,
                "reason": reason,
            }
        )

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
                        it.slot,
                        f"{it.slot}: {sv_obj.display_name}",
                        "unpriced_what_if in market snapshot",
                    )
                sv_counted = True
            elif it.rarity == "Rare":
                _add_unk(
                    "gear_rare",
                    it.slot,
                    f"{it.slot}: Rare {it.base_name} (ilvl {it.ilvl})",
                    "rare equipment not priced in exchange/unique snapshots",
                )
        elif it.rarity == "Unique":
            hit = prices.get(it.name)
            if hit is not None:
                _add_ver("gear_unique", f"{it.slot}: {it.name}", hit[0], hit[1])
            else:
                _add_unk(
                    "gear_unique", it.slot, f"{it.slot}: {it.name}", "unique missing from committed market snapshot"
                )
            if it.name == "Temporalis":
                uncertainty_notes.append(
                    "Temporalis market price (699.4 Div) is a pooled-roll quote across (-2 to -1)s flat Skill CD; "
                    "sim uses conservative median -1.50s roll."
                )
        else:
            if it.base_name in ("Portent Amulet", "Lament Amulet", "Absent Amulet"):
                _add_unk(
                    "gear_rare",
                    it.slot,
                    f"{it.slot}: Rare {it.base_name} (ilvl {it.ilvl})",
                    f"unpriced Chase spirit-grant base ({it.base_name}); strictly Chase-only with reduced affix cap",
                )
                uncertainty_notes.append(
                    f"{it.base_name} is an unpriced Chase-only spirit-grant amulet base (no_reservation_grant=True, affix cap enforced)."
                )
            else:
                _add_unk(
                    "gear_rare",
                    it.slot,
                    f"{it.slot}: Rare {it.base_name} (ilvl {it.ilvl})",
                    "rare equipment not priced in exchange/unique snapshots",
                )

        for aug in it.augments:
            anm = _clean_augment_name(aug)
            lookup_nm = _AUGMENT_PRICE_ALIASES.get(anm, anm)
            hit = prices.get(lookup_nm)
            if hit is not None:
                label = f"{it.slot}: {anm} ({lookup_nm})" if lookup_nm != anm else f"{it.slot}: {anm}"
                _add_ver("augment", label, hit[0], hit[1])
            else:
                _add_unk("augment", f"Augment:{it.slot}", f"{it.slot}: {anm}", "augment missing from exchange snapshot")

    # 2. Amulet Anoint (exact 3-emotion recipe counted once)
    if amulet_anoint:
        an_div, an_parts = verified_anoint_cost_div(amulet_anoint)
        if an_div is not None:
            recipe_desc = " + ".join(f"{nm}({p:.3f}D)" for nm, p in an_parts)
            _add_ver("anoint", f"{amulet_anoint} [{recipe_desc}]", an_div, "poe.ninja:Delirium + tree-1.0.0.json")
        else:
            _add_unk("anoint", "Anoint", amulet_anoint, "anoint recipe or Liquid Emotion price missing")

    # 3. Flasks & Charms (no double counting)
    _add_unk("flask", "LifeFlask", "Ultimate Life Flask (Magic)", "magic flask not priced in exchange/unique snapshots")
    if use_lavianga:
        lav_hit = prices.get("Lavianga's Spirits")
        if lav_hit is not None:
            _add_ver("flask", "Lavianga's Spirits (20% Quality)", lav_hit[0], lav_hit[1])
        else:
            _add_unk("flask", "ManaFlask", "Lavianga's Spirits", "missing from unique snapshot")
    else:
        _add_unk(
            "flask",
            "ManaFlask",
            "Ultimate Mana Flask (Magic, Abundant of the Sylvan)",
            "magic flask not priced in exchange/unique snapshots",
        )
    if charm_count is None:
        belt_it = next((it for it in items if it.slot == "Belt1"), None)
        belt_charm_slots = 1
        if belt_it is not None:
            belt_blob = "\n".join(
                list(belt_it.implicit_lines_override or ()) + list(belt_it.all_explicit_lines())
            ).lower()
            if "has 3 charm slots" in belt_blob:
                belt_charm_slots = 3
            elif "has 2 charm slots" in belt_blob or belt_it.name in ("Mageblood", "Headhunter"):
                belt_charm_slots = 2
        # Act 2 Kabala Clan Relic grants +1 Charm Slot (PoE2 caps total Charm Slots at 3).
        eff_charm_count = min(3, belt_charm_slots + 1)
    else:
        eff_charm_count = int(charm_count)
    charm_desc = (
        f"{eff_charm_count}x Magic Charms (Thawing + Staunching + Grounding)"
        if eff_charm_count >= 3
        else f"{eff_charm_count}x Magic Charms (Thawing + Staunching/Grounding)"
    )
    _add_unk(
        "charm",
        "Charms",
        charm_desc,
        "magic charms not priced in exchange/unique snapshots",
    )

    # 4. Jewels (modeled via core.jewel_engine — clearly separated from verified market totals)
    unobtainable_jewels: list[str] = []
    for jw in jewels:
        obt_errs = je.validate_jewel_obtainability(jw)
        if obt_errs:
            unobtainable_jewels.extend(obt_errs)
        c = jewel_cost(jw)
        modeled_items.append(
            {
                "category": "jewel_modeled",
                "socket_nid": str(jw.socket_nid),
                "family": type(jw).__name__,
                "total_div": round(c, 4),
                "price_status": "unobtainable_no_market_evidence" if obt_errs else "modeled_jewel_engine",
                "source": "core.jewel_engine.estimate_jewel_price_div",
            }
        )

    # 5. Exported Skills, Supports, Sockets & Quality (exact exported gem levels/qualities/links)
    # Identify skills granted directly by Chase Portent / Lament / Absent Amulet (0 uncut gem cost).
    item_granted_skills: set[str] = set()
    for it in items:
        if it.base_name == "Portent Amulet":
            item_granted_skills.add("Blink")
        elif it.base_name == "Lament Amulet":
            item_granted_skills.update({"Herald of Ice", "Herald of Ash", "Herald of Thunder", "Herald of Blood"})
        elif it.base_name == "Absent Amulet":
            item_granted_skills.update({"Cast on Elemental Ailment", "Cast on Critical"})

    _all_gm_meta = gm.load_all_gem_meta()
    gcp_total = 0
    reg_sup_count = 0

    def _price_uncut_gem(gem_name: str, gem_lv: int, gem_qual: int, *, is_spirit_gem: bool, host_ctx: str = "") -> None:
        nonlocal gcp_total
        clamped_lv = max(1, min(gem_lv, 20))
        uk = f"Uncut {'Spirit' if is_spirit_gem else 'Skill'} Gem (Level {clamped_lv})"
        ctx_suf = f" in {host_ctx}" if host_ctx else ""
        hit = prices.get(uk)
        if hit is not None:
            _add_ver("gem_host", f"{gem_name} (Lv{gem_lv}/{gem_qual}Q{ctx_suf} -> {uk})", hit[0], hit[1])
        else:
            _add_unk(
                "gem_host", "LowLevelGem", f"{gem_name} (Lv{gem_lv}{ctx_suf})", "uncut gem level missing from snapshot"
            )
        if gem_lv >= 21:
            uncertainty_notes.append(
                f"{gem_name} is Vaal-corrupted Lv{gem_lv} (priced at Lv20 Uncut base; corruption premium unpriced)."
            )
        if gem_qual > 0:
            gcp_total += (gem_qual + 4) // 5  # PoE2 1.0: +5% quality per Gemcutter's Prism

    for sk_name, sups, _ in sbar:
        lv = int(skill_levels.get(sk_name, 1))
        qual = int(skill_qualities.get(sk_name, 0))
        is_innate = sk_name in _ASCENDANCY_INNATE_SKILLS or sk_name in item_granted_skills
        is_spirit = sk_name in _SPIRIT_RESERVATION_SKILLS
        if not is_innate:
            _price_uncut_gem(sk_name, lv, qual, is_spirit_gem=is_spirit)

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

        for sn in sups:
            if sk_name == "Blasphemy" and sn in gm.BLASPHEMY_SOCKETABLE_CURSES:
                # Socketed active curse gem inside Blasphemy: price as Uncut Skill Gem (not Support Gem) + its GCPs.
                _price_uncut_gem(
                    sn,
                    int(skill_levels.get(sn, 1)),
                    int(skill_qualities.get(sn, 0)),
                    is_spirit_gem=False,
                    host_ctx="Blasphemy",
                )
                continue
            if sk_name in gm.TRIGGER_SPELL_META_HOSTS:
                sn_meta = _all_gm_meta.get(sn)
                if sn_meta is not None and gm.is_triggerable_spell_gem(sn_meta):
                    # Socketed triggerable Spell inside CoEA/CoC/Reaper's Invocation: price as Uncut Skill Gem + GCPs!
                    _price_uncut_gem(
                        sn,
                        int(skill_levels.get(sn, 1)),
                        int(skill_qualities.get(sn, 0)),
                        is_spirit_gem=False,
                        host_ctx=sk_name,
                    )
                    continue
            if sn in lineage_prices:
                lh = lineage_prices[sn]
                _add_ver("gem_lineage_support", f"{sn} (on {sk_name})", lh[0], lh[1])
            elif (sn_meta := _all_gm_meta.get(sn)) is not None and sn_meta.is_lineage:
                _add_unk(
                    "gem_lineage_support",
                    "UnpricedLineageSupport",
                    f"{sn} (on {sk_name})",
                    "Lineage support missing from committed market snapshot (never 0D on Late; Chase-only)",
                )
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

    all_unknown_have_ceilings = all(x["shopping_ceiling_div"] is not None for x in unknown_items)
    ceiling_total = (
        round(sum(float(x["shopping_ceiling_div"]) for x in unknown_items), 4)
        if all_unknown_have_ceilings and unknown_items
        else (0.0 if not unknown_items else None)
    )
    provisional_total = round(known_total + ceiling_total, 4) if ceiling_total is not None else None

    target_div = WHOLE_BUILD_BUDGET_TARGETS_DIV.get(t)
    remaining_headroom = round(target_div - known_total, 4) if target_div is not None else None

    if unobtainable_jewels:
        verification_status = "unobtainable_jewel"
        passes_gate = False
        gate_reason = f"FAIL: {'; '.join(unobtainable_jewels)}"
    elif target_div is None:
        verification_status = "unconstrained_tier"
        passes_gate = True
        gate_reason = f"no hard whole-build cap configured for {t}"
    elif not unknown_items:
        if known_total <= target_div + 1e-9:
            verification_status = "verified_whole_build_pass"
            passes_gate = True
            gate_reason = (
                f"VERIFIED WHOLE-BUILD PASS: {known_total:.2f} Div <= {target_div:.2f} Div with 0 unpriced slots"
            )
        else:
            verification_status = "exceeds_whole_build_target"
            passes_gate = False
            gate_reason = f"FAIL: {known_total:.2f} Div > {target_div:.2f} Div target"
    elif provisional_total is None:
        verification_status = "exceeds_whole_build_target"
        passes_gate = False
        gate_reason = f"FAIL: {len(unknown_items)} unpriced slots lack explicit per-slot shopping ceilings for {t} ({target_div:.0f} Div target)"
    elif provisional_total <= target_div + 1e-9:
        verification_status = "provisional_subtotal_with_unpriced_shopping_ceilings"
        passes_gate = True
        gate_reason = (
            f"PROVISIONAL PASS (NOT verified whole-build): known subtotal {known_total:.2f} Div "
            f"({verified_total:.2f} verified + {modeled_total:.2f} modeled) + {ceiling_total:.2f} Div "
            f"unverified per-slot shopping ceilings across {len(unknown_items)} unpriced slots = "
            f"{provisional_total:.2f} Div <= {target_div:.0f} Div target"
        )
    else:
        verification_status = "exceeds_whole_build_target"
        passes_gate = False
        gate_reason = (
            f"FAIL: known subtotal {known_total:.2f} Div + {ceiling_total:.2f} Div per-slot shopping ceilings "
            f"across {len(unknown_items)} unpriced slots = {provisional_total:.2f} Div > {target_div:.0f} Div target"
        )

    if unknown_items:
        uncertainty_notes.append(
            f"PROVISIONAL ONLY (not a verified whole-build market pass): {len(unknown_items)} slots lack verified "
            f"exchange/unique quotes and are bounded only by explicit unverified per-slot shopping ceilings"
            + (
                f" totaling {ceiling_total:.2f} Div."
                if ceiling_total is not None
                else " (unbounded on unconstrained tier)."
            )
        )

    return {
        "tier": t,
        "snapshot_league": load_economy_snapshot()["league"],
        "snapshot_date": load_economy_snapshot()["snapshot_date"],
        "target_whole_build_div": target_div,
        "whole_build_verification_status": verification_status,
        "is_verified_whole_build_pass": verification_status == "verified_whole_build_pass",
        "verified_total_div": verified_total,
        "modeled_total_div": modeled_total,
        "known_total_div": known_total,
        "unpriced_shopping_ceiling_total_div": ceiling_total,
        "provisional_whole_build_ceiling_div": provisional_total,
        "remaining_headroom_for_unknown_div": remaining_headroom,
        "unknown_slot_count": len(unknown_items),
        "passes_whole_build_budget_gate": passes_gate,
        "unobtainable_jewels": unobtainable_jewels,
        "budget_gate_reason": gate_reason,
        "uncertainty_notes": uncertainty_notes,
        "verified_items": verified_items,
        "modeled_items": modeled_items,
        "unknown_items": unknown_items,
    }
