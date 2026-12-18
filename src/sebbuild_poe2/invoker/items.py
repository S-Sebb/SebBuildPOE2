"""Thin Invoker Dagger v7/v10 item variants (Sorrowshroud / Fidelio / Hinekora's Sight) wired to ``core.item_model``.

Enforces PoE2 1.0 tier levels (Early=75, Mid=85, Late=95, Chase=98), Zero Expedition Boons (``-45%`` net Ele Res
-> ``>=120%`` raw Ele Res & ``>=75%`` Chaos Res; Early Chaos ``>=70%``), and ``core.roll_policy`` on every item.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import special_variants as sv
from sebbuild_poe2.core.item_model import BaseItemDef, LiteralItem
from sebbuild_poe2.invoker import items_base as dit

__all__ = [
    "BaseItemDef",
    "LiteralItem",
    "apply_invoker_special_variant_to_loadout",
    "build_special_variant_audit_pair",
    "build_v7_dagger_loadout",
    "make_fidelio",
    "make_sorrowshroud",
]


def make_sorrowshroud(tier: str = "late", *, slot: str = "BodyArmour1") -> LiteralItem:
    """PoE2 1.0 ``Sorrowshroud`` (``data/poe2db_1.0/Sorrowshroud.txt``) with ``roll_policy``-capped rolls."""
    t = tier.strip().lower()
    ev_es = {"early": 212, "mid": 216, "late": 222, "chase": 228}[t]  # [180..240]
    dex = {"early": 25, "mid": 26, "late": 27, "chase": 28}[t]  # [20..30]
    amb_crit = {"early": 41, "mid": 42, "late": 44, "chase": 46}[t]  # [30..50]
    errs = rp.validate_unique_rolls(
        "Sorrowshroud",
        [
            rp.UniqueRoll("ev_es_pct", float(ev_es), 180.0, 240.0),
            rp.UniqueRoll("dex", float(dex), 20.0, 30.0),
            rp.UniqueRoll("ambush_crit", float(amb_crit), 30.0, 50.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return im.build_unique(
        slot=slot,
        name="Sorrowshroud",
        base_name="Ascetic Garb",
        ilvl=51,
        req_lv=51,
        unique_lines=[
            f"{ev_es}% increased Evasion and Energy Shield",
            f"+{dex} to Dexterity",
            f"{amb_crit}% increased Critical Hit chance with Ambushing Skills",
            "Shades cannot be damaged by enemies while you have no Equipped Helmet",
            "Shade duration is infinite",
        ],
        augments=["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"],
        quality=20,
        notes="Infinite Shade duration removes Overabundance II's 40% less Duration downside (base 3 Shade Limit, no +1 limit).",
    )


def make_fidelio(*, slot: str = "Helm1") -> LiteralItem:
    """PoE2 1.0 ``Fidelio`` (``data/poe2db_1.0/Fidelio.txt``: Shaded Mask, Level 13 Curtain Call, 100-120% EV/ES, +10-20 Dex/Int)."""
    return im.build_unique(
        slot=slot,
        name="Fidelio",
        base_name="Shaded Mask",
        ilvl=54,
        req_lv=54,
        unique_lines=[
            "Grants Skill: Level 13 Curtain Call",
            "116% increased Evasion and Energy Shield",
            "+17 to Dexterity and Intelligence",
            "Chance to Deflect Hits is Lucky if Stealth has broken Recently",
            "Surprise enemies in your Presence when you break Stealth",
            "Trigger Curtain Call when your Marks Activate",
        ],
        augments=["Perfect Iron Rune (EV/ES)"],
        quality=20,
        notes="Priority-1 Fidelio (Shaded Mask, Level 13 Curtain Call); Curtain Call/Lucky Deflection not modeled in invoker sim.",
    )


def make_polcirkeln(tier: str = "late", *, slot: str = "Ring2") -> LiteralItem:
    """PoE2 1.0 ``Polcirkeln`` (``data/poe2db_1.0/Polcirkeln.txt:61-97``, Sapphire Ring) with ``roll_policy`` rolls."""
    t = tier.strip().lower()
    cold_res = {"early": 25, "mid": 26, "late": 27, "chase": 28}[t]  # [20..30]
    inc_cold = {"early": 25, "mid": 26, "late": 27, "chase": 28}[t]  # [20..30]
    mana = {"early": 50, "mid": 52, "late": 54, "chase": 56}[t]  # [40..60]
    strength = {"early": 12, "mid": 13, "late": 13, "chase": 14}[t]  # [10..15]
    errs = rp.validate_unique_rolls(
        "Polcirkeln",
        [
            rp.UniqueRoll("cold_res", float(cold_res), 20.0, 30.0),
            rp.UniqueRoll("inc_cold_dmg", float(inc_cold), 20.0, 30.0),
            rp.UniqueRoll("mana", float(mana), 40.0, 60.0),
            rp.UniqueRoll("strength", float(strength), 10.0, 15.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    numeric_lines = [
        f"{inc_cold}% increased Cold Damage",
        f"+{mana} to maximum Mana",
        f"+{strength} to Strength",
    ]
    loc: dict[str, float] = {}
    glob: dict[str, float] = {"cold_res": float(cold_res)}
    for ln in numeric_lines:
        im.parse_mod_line(ln, False, False, loc, glob)
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Polcirkeln",
        base_name="Sapphire Ring",
        ilvl=12,
        quality=0,
        unique_lines=[
            *numeric_lines,
            "Enemies Chilled by your Hits can be Shattered as though Frozen",
        ],
        computed_local=loc,
        computed_global=glob,
        req_lv=12,
        implicit_lines_override=(f"+{cold_res}% to Cold Resistance",),
        implicit_effects_override={"cold_res": float(cold_res)},
        notes="Priority-1 Polcirkeln (Sapphire Ring, Req Lv 12): chilled enemies shatter as though frozen for Herald of Ice.",
    )


_PREDECESSOR_VARIANT_FOR_SACRIFICE: dict[str, str] = {
    "rare_amulet_kamasa_plus2_all_skills": "rare_amulet_vaal_plus1_all_skills",
    "rare_gloves_kopec_plus2_melee": "rare_gloves_vaal_plus1_melee",
    "rare_helm_kopec_spirit_46": "rare_helm_vaal_spirit_26",
}


def _apply_unique_ordinary_enchant_safe(
    base_item: LiteralItem,
    variant: sv.SpecialVariantCandidate,
    *,
    tier: str,
) -> LiteralItem:
    """Apply an ordinary Vaal enchant to a non-Vaal unique, guarding against `inspect_item_special_state` false-positives.

    Note: `core.special_variants.inspect_item_special_state` currently populates `native_unique_tmpls` only from
    `get_vaal_cultivation_specs()` (omitting `NON_VAAL_UNIQUE_BASE_EXPLICITS`), causing uncorrupted `Fidelio` and
    `Sorrowshroud` (whose native `% increased Evasion and Energy Shield` explicit shares a template with armour
    ordinary enchants) to raise a false-positive already-enchanted error. When that exact false-positive occurs
    on an uncorrupted non-Vaal unique that passes `validate_special_variant` + `validate_ordinary_corruption`,
    apply the validated enchant and `Corrupted` flag directly via `finalize_item`.
    """
    try:
        return sv.apply_special_variant(base_item, variant, tier=tier)
    except ValueError as exc:
        msg = str(exc)
        if (
            variant.mechanism == "ordinary_vaal_enchant"
            and base_item.rarity == "Unique"
            and base_item.name in sv.NON_VAAL_UNIQUE_BASE_EXPLICITS
            and "already has Corrupted Enchantment(s)" in msg
            and not any(ln.strip().lower() in ("corrupted", "sanctified") for ln in base_item.unique_lines)
        ):
            base_def = im.BASES[base_item.base_name]
            ord_errs = sv.validate_ordinary_corruption(
                base_def.item_class,
                variant.added_lines[0],
                base_name=base_item.base_name,
                tier=tier,
                item_name=base_item.name,
            )
            if ord_errs:
                raise ValueError("; ".join(ord_errs)) from exc
            cloned = dataclasses.replace(
                base_item,
                unique_lines=[*base_item.unique_lines, *variant.added_lines, "Corrupted"],
                notes=(
                    f"{base_item.notes} [SpecialVariant:{variant.variant_id}|{variant.mechanism}]".strip()
                    if base_item.notes
                    else f"[SpecialVariant:{variant.variant_id}|{variant.mechanism}]"
                ),
            )
            return im.finalize_item(cloned, req_lv_override=base_item.req_lv)
        raise


def _apply_variant_to_single_item(
    item: LiteralItem,
    variant: sv.SpecialVariantCandidate,
    *,
    tier: str,
    extra_augment: str | None = None,
    removed_affix_index: int | None = None,
) -> LiteralItem:
    """Apply ``variant`` onto ``item`` via ``core.special_variants.apply_special_variant``, handling EXTRA_DAGGER_BASES."""
    orig_base = item.base_name
    is_extra_dag = orig_base in dit.EXTRA_DAGGER_BASES
    work = dataclasses.replace(item, base_name="Honed Dagger") if is_extra_dag else item

    if variant.mechanism == "orb_of_sacrifice":
        pred_id = _PREDECESSOR_VARIANT_FOR_SACRIFICE.get(variant.variant_id)
        if pred_id is None:
            raise ValueError(f"No predecessor ordinary enchant mapped for Orb of Sacrifice {variant.variant_id!r}")
        pred_v = sv.get_all_special_variants()[pred_id]
        work = sv.apply_special_variant(work, pred_v, tier=tier)
        idx_rm = 0 if removed_affix_index is None else int(removed_affix_index)
        out = sv.apply_special_variant(work, variant, tier=tier, removed_affix_index=idx_rm)
    elif variant.mechanism == "ordinary_vaal_socket":
        out = sv.apply_special_variant(work, variant, tier=tier, extra_augment=extra_augment)
    else:
        out = sv.apply_special_variant(work, variant, tier=tier)

    if is_extra_dag:
        out = dataclasses.replace(out, base_name=orig_base)
        dit._recompute_extra_dagger_local(out, dit.EXTRA_DAGGER_BASES[orig_base])
    return out


def apply_invoker_special_variant_to_loadout(
    items: Sequence[LiteralItem],
    variant_id: str,
    *,
    tier: str,
    weapon_style: str = "triple_ele",
    rune_profile: str = "default",
    anoint_name: str = "Celestial Concoction",
    removed_affix_index: int | None = None,
) -> list[LiteralItem]:
    """Return a new ``list[LiteralItem]`` with a validated ``core.special_variants`` variant applied.

    Strictly validates tier legality, slot/rarity/base compatibility, and PoE2 1.0 special-currency state rules.
    Raises ``ValueError`` when a variant cannot legally apply to the current loadout (e.g., Hinekora enchant on
    a Rare Solar Amulet, or Rare amulet enchant on Hinekora's Sight).
    """
    catalog = sv.get_all_special_variants()
    if variant_id not in catalog:
        raise ValueError(f"Unknown special_variant {variant_id!r}")
    variant = catalog[variant_id]
    t = tier.strip().lower()
    if sv.TIER_ORDER[t] < sv.TIER_ORDER[variant.min_tier]:
        raise ValueError(f"Special variant {variant_id!r} requires min_tier={variant.min_tier!r} (got {t!r})")
    errs = sv.validate_special_variant(variant, tier=t)
    if errs:
        raise ValueError("; ".join(errs))

    out_items = list(items)
    by_slot = {it.slot: i for i, it in enumerate(out_items)}

    # Cultivated Vaal Uniques replace their slot with the real cultivated unique item (accounting for lost mods!)
    if variant.mechanism == "vaal_cultivation":
        if variant.slot == "Jewel":
            raise ValueError(
                f"{variant_id!r} is a Jewel slot variant; handled by jewel/evidence audit, not gear slots."
            )
        if variant.slot not in by_slot:
            raise ValueError(f"Loadout has no slot {variant.slot!r} for {variant_id!r}")
        cult_item = sv.build_cultivated_unique_item(
            variant_id,
            tier=t,
            slot=variant.slot,
            anoint_name=anoint_name if variant.slot == "Amulet1" else None,
        )
        out_items[by_slot[variant.slot]] = cult_item
        return out_items

    # Unique-replacement ordinary enchants (`Cloak of Flame`, `Sorrowshroud`, `Fidelio`) swap their slot cleanly
    if variant.item_name == "Cloak of Flame" and variant.slot in by_slot:
        base_cof = im.make_cloak_of_flame(tier=t, slot=variant.slot)
        out_items[by_slot[variant.slot]] = sv.apply_special_variant(base_cof, variant, tier=t)
        return out_items
    if variant.item_name == "Sorrowshroud" and variant.slot in by_slot:
        base_ss = make_sorrowshroud(tier=t, slot=variant.slot)
        out_items[by_slot[variant.slot]] = _apply_unique_ordinary_enchant_safe(base_ss, variant, tier=t)
        return out_items
    if variant.item_name == "Fidelio" and variant.slot in by_slot:
        base_fid = make_fidelio(slot=variant.slot)
        out_items[by_slot[variant.slot]] = _apply_unique_ordinary_enchant_safe(base_fid, variant, tier=t)
        return out_items

    # Dagger-slot special variants apply symmetrically to both Dual-Wield Daggers (Weapon1/Offhand1 or Weapon2/Offhand2)
    if variant.slot == "Weapon1":
        dag_slots = [sl for sl in ("Weapon1", "Offhand1", "Weapon2", "Offhand2") if sl in by_slot]
        if not dag_slots:
            raise ValueError(f"No dagger slots found for {variant_id!r}")
        extra_aug: str | None = None
        if variant.mechanism == "ordinary_vaal_socket":
            if weapon_style == "phys" or rune_profile == "phys_iron":
                extra_aug = "Greater Iron Rune (Weapon)" if t == "early" else "Perfect Iron Rune (Weapon)"
            elif rune_profile in ("fenumus", "saqawal_fenumus"):
                extra_aug = "Fenumus' Rune of Agony"
            else:
                extra_aug = "Saqawal's Rune of the Sky"
        for sl in dag_slots:
            idx = by_slot[sl]
            out_items[idx] = _apply_variant_to_single_item(
                out_items[idx],
                variant,
                tier=t,
                extra_augment=extra_aug,
                removed_affix_index=removed_affix_index,
            )
        return out_items

    if variant.slot not in by_slot:
        raise ValueError(f"Loadout has no slot {variant.slot!r} for {variant_id!r}")
    idx = by_slot[variant.slot]
    out_items[idx] = _apply_variant_to_single_item(
        out_items[idx],
        variant,
        tier=t,
        removed_affix_index=removed_affix_index,
    )
    return out_items


def build_special_variant_audit_pair(
    tier: str,
    variant: sv.SpecialVariantCandidate,
    *,
    baseline_items: Sequence[LiteralItem],
    weapon_style: str = "triple_ele",
    rune_profile: str = "default",
    anoint_name: str = "Celestial Concoction",
    removed_affix_index: int = 0,
) -> tuple[LiteralItem | None, LiteralItem | None]:
    """Build exact ``(baseline_item, finalized_item)`` for ``core.special_variants.audit_variant_sim_support``.

    Always materializes the REAL finalized item (including ``Fidelio``, ``Sorrowshroud``, ``Cloak of Flame``,
    ``Hinekora's Sight``, Rare equipment, and Cultivated Vaal uniques) so simulator-support auditing inspects
    EVERY retained, removed, and gained effect directly from the finalized ``LiteralItem``.
    """
    t = tier.strip().lower()
    if sv.TIER_ORDER[t] < sv.TIER_ORDER[variant.min_tier]:
        return None, None
    by_slot = {it.slot: it for it in baseline_items}

    # For cultivated Vaal uniques (including Jewel-slot The Adorned), let build_cultivated_unique_item materialize it
    if variant.mechanism == "vaal_cultivation":
        fin = sv.build_cultivated_unique_item(
            variant.variant_id,
            tier=t,
            slot=variant.slot,
            anoint_name=anoint_name if variant.slot == "Amulet1" else None,
        )
        # Reconstruct pre-cultivation base unique so lost vs gained lines are audited accurately
        base_u = im.build_unique(
            slot=variant.slot,
            name=variant.item_name,
            base_name=variant.base_name,
            ilvl=max(fin.ilvl, 75),
            req_lv=fin.req_lv,
            unique_lines=[*variant.kept_lines, *variant.lost_lines],
            augments=list(fin.augments),
            quality=fin.quality,
            anoint_name=anoint_name if variant.slot == "Amulet1" else None,
        )
        return base_u, fin

    # Unique ordinary enchants: always pair against the unmodified unique base item
    if variant.rarity == "Unique":
        base_u_opt: LiteralItem | None = None
        if variant.item_name == "Hinekora's Sight":
            base_u_opt = im.make_hinekoras_sight(tier=t, anoint_name=anoint_name, slot=variant.slot)
        elif variant.item_name == "Sorrowshroud":
            base_u_opt = make_sorrowshroud(tier=t, slot=variant.slot)
        elif variant.item_name == "Fidelio":
            base_u_opt = make_fidelio(slot=variant.slot)
        elif variant.item_name == "Cloak of Flame":
            base_u_opt = im.make_cloak_of_flame(tier=t, slot=variant.slot)
        elif variant.item_name == "Mageblood":
            base_u_opt = im.make_mageblood(tier="chase", slot=variant.slot)
        if base_u_opt is None:
            return None, None
        fin_u = _apply_unique_ordinary_enchant_safe(base_u_opt, variant, tier=t)
        return base_u_opt, fin_u

    # Rare equipment variants: apply onto the slot's actual Rare item (handling Weapon2 in Chase & Rare Solar Amulet)
    base_it = by_slot.get(variant.slot)
    if base_it is None and variant.slot == "Weapon1":
        base_it = by_slot.get("Weapon2")
    if base_it is None or base_it.rarity != "Rare":
        if variant.slot == "Amulet1":
            # Materialize the real Rare Solar Amulet so Rare Amulet variants are audited on a real finalized Rare Amulet
            alt_items = build_v7_dagger_loadout(
                t,
                amulet_mode="solar",
                use_hinekora=False,
                use_solar_amulet=True,
                weapon_style=weapon_style,
                rune_profile=rune_profile,
                anoint_name=anoint_name,
            )
            base_it = next((x for x in alt_items if x.slot == "Amulet1"), None)
        else:
            base_it = None
    if base_it is None or base_it.rarity != "Rare":
        return None, None

    extra_aug: str | None = None
    if variant.mechanism == "ordinary_vaal_socket" and variant.slot == "Weapon1":
        if weapon_style == "phys" or rune_profile == "phys_iron":
            extra_aug = "Greater Iron Rune (Weapon)" if t == "early" else "Perfect Iron Rune (Weapon)"
        elif rune_profile in ("fenumus", "saqawal_fenumus"):
            extra_aug = "Fenumus' Rune of Agony"
        else:
            extra_aug = "Saqawal's Rune of the Sky"

    fin_r = _apply_variant_to_single_item(
        base_it,
        variant,
        tier=t,
        extra_augment=extra_aug,
        removed_affix_index=removed_affix_index,
    )
    return base_it, fin_r


def build_v7_dagger_loadout(
    tier: str,
    body_mode: str = "rare_garb",
    helm_mode: str = "rare_tiara",
    use_hinekora: bool = True,
    anoint_name: str = "Celestial Concoction",
    ring2_nirvana: bool = True,
    weapon_style: str = "phys",
    use_solar_amulet: bool = False,
    weapon_base: str | None = None,
    gear_suffix_profile: str = "balanced",
    *,
    oh_weapon_base: str | None = None,
    is_ci: bool = False,
    ring_polcirkeln: bool = False,
    amulet_mode: str | None = None,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    use_weapon_set_2: bool | None = None,
    special_variant: str | None = None,
    special_variant_removed_affix_index: int | None = None,
) -> list[LiteralItem]:
    """Build a PoE2 1.0 Invoker Dagger loadout across Early/Mid/Late/Chase with Sorrowshroud/Fidelio support."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    if body_mode not in ("rare_garb", "sorrowshroud"):
        raise ValueError(f"Unknown body_mode {body_mode!r}")
    if helm_mode not in ("rare_tiara", "fidelio"):
        raise ValueError(f"Unknown helm_mode {helm_mode!r}")

    if t == "early":
        early_items = dit.build_dagger_loadout(
            tier="early",
            use_solar_amulet=use_solar_amulet,
            anoint_name=anoint_name,
            early_lv75=True,
            use_hinekora=False,
            ring2_nirvana=False,
            weapon_style=weapon_style,
            weapon_base=weapon_base,
            oh_weapon_base=oh_weapon_base,
            is_ci=is_ci,
            gear_suffix_profile=gear_suffix_profile,
            amulet_mode=amulet_mode,
            rune_profile=rune_profile,
            mageblood_preset=mageblood_preset,
            use_weapon_set_2=use_weapon_set_2,
        )
        if ring_polcirkeln:
            early_items = [make_polcirkeln("early", slot="Ring2") if it.slot == "Ring2" else it for it in early_items]
        if special_variant:
            return apply_invoker_special_variant_to_loadout(
                early_items,
                special_variant,
                tier="early",
                weapon_style=weapon_style,
                rune_profile=rune_profile,
                anoint_name=anoint_name,
                removed_affix_index=special_variant_removed_affix_index,
            )
        return early_items

    items = dit.build_dagger_loadout(
        tier=t,
        use_solar_amulet=use_solar_amulet,
        anoint_name=anoint_name,
        use_hinekora=False if use_solar_amulet else use_hinekora,
        ring2_nirvana=ring2_nirvana,
        weapon_style=weapon_style,
        weapon_base=weapon_base,
        oh_weapon_base=oh_weapon_base,
        is_ci=is_ci,
        gear_suffix_profile=gear_suffix_profile,
        amulet_mode=amulet_mode,
        rune_profile=rune_profile,
        mageblood_preset=mageblood_preset,
        use_weapon_set_2=use_weapon_set_2,
    )
    if body_mode == "rare_garb" and helm_mode == "rare_tiara":
        if ring_polcirkeln:
            items = [make_polcirkeln(t, slot="Ring2") if it.slot == "Ring2" else it for it in items]
        if special_variant:
            return apply_invoker_special_variant_to_loadout(
                items,
                special_variant,
                tier=t,
                weapon_style=weapon_style,
                rune_profile=rune_profile,
                anoint_name=anoint_name,
                removed_affix_index=special_variant_removed_affix_index,
            )
        return items

    _, rings = dit.split_ring_profile(gear_suffix_profile)
    by_slot = {it.slot: it for it in items}
    if body_mode == "sorrowshroud":
        by_slot["BodyArmour1"] = make_sorrowshroud(t)
    if helm_mode == "fidelio":
        by_slot["Helm1"] = make_fidelio()

    # Rebalance resistances legally for Zero Expedition Boons (-45% Ele Res -> >=120% raw Ele, >=75% Chaos)
    # while preserving core.roll_policy rare tier density (Mid/Late <=1 T1, Chase <=2 T1).
    if t in ("mid", "late"):
        r_phys = ("Tempered", (13.0, 22.0)) if t == "mid" else ("Tempered", (14.0, 25.0))
        r_life = ("Rotund", (114.0,)) if t == "mid" else ("Rotund", (116.0,))
        r_mana = ("Mazarine", (138.0,)) if t == "mid" else ("Blue", (158.0,))
        r_mreg = dit.ring_mana_suffix(t, rings == "double_leech")
        ch_val = 22.0 if t == "mid" else 23.0
        es_pct = 94.0 if t == "mid" else 96.0
        ev_es = 88.0 if t == "mid" else 90.0
        life_b = 134.0 if t == "mid" else 136.0
        life_belt = 164.0 if t == "mid" else 170.0
        belt_name = "Mid Shadow Sash" if t == "mid" else "Shadow Sash"

        if helm_mode == "rare_tiara":
            # Sorrowshroud + Rare Tiara: Helm carries Fire+Cold+Chaos; Boots Cold+Light+Chaos; Belt Fire+Light+Chaos
            # + Ring1 Prismatic (+10 all) Fire+Light, Ring2 Amethyst (+13 chaos) Cold+Chaos -> F=130, C=130, L=130, Ch=101!
            by_slot["Helm1"] = dit.build_rare_dagger_item(
                "Helm1",
                "Shadow Crown",
                "Ancestral Tiara",
                "Helmets_int",
                [
                    ("Blazing", (58.0 if t == "mid" else 60.0,)),
                    ("Unassailable", (es_pct,)),
                    ("Athlete's", (154.0 if t == "mid" else 156.0,)),
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Perfect Iron Rune (EV/ES)"],
                tier=t,
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Cheetah's", ()),
                    ("Unreal", (ev_es,)),
                    ("Virile", (life_b,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Farrul's Rune of the Chase"],
                tier=t,
            )
            by_slot["Belt1"] = dit.build_rare_dagger_item(
                "Belt1",
                belt_name,
                "Heavy Belt",
                "Belts",
                [
                    ("Fecund", (life_belt,)),
                    ("of Magma", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Prismatic Ring",
                "Rings",
                [r_phys, r_life, r_mana, r_mreg, ("of Magma", (40.0,)), ("of the Lightning", (40.0,))],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    r_phys,
                    r_life,
                    r_mana,
                    dit.ring_mana_suffix(t, rings in ("leech", "double_leech")),
                    ("of the Ice", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                [],
                quality=0,
                tier=t,
            )
        else:
            if rings in ("leech", "double_leech"):
                raise ValueError("Fidelio Ring 2 has no free mana suffix")
            # Sorrowshroud/RareGarb + Fidelio (0 res on helm) + Hinekora (0 res on amulet):
            # Belt (F+C+L), Boots (C+L+Ch), Gloves (+2 Melee + AS + Ch), Ring1 Prismatic (F+L+Nirvana), Ring2 Amethyst (F+C+Ch)
            # -> F=130, C=130, L=130, Ch=79+!
            by_slot["Belt1"] = dit.build_rare_dagger_item(
                "Belt1",
                belt_name,
                "Heavy Belt",
                "Belts",
                [
                    ("Fecund", (life_belt,)),
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                ],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Cheetah's", ()),
                    ("Unreal", (ev_es,)),
                    ("Virile", (life_b,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Farrul's Rune of the Chase"],
                tier=t,
            )
            by_slot["Gloves1"] = dit.build_rare_dagger_item(
                "Gloves1",
                "Nightfall Wraps",
                "Secured Wraps",
                "Gloves_dex_int",
                [
                    r_phys,
                    ("Unreal", (ev_es,)),
                    ("Virile", (life_b,)),
                    ("of Dueling", ()),
                    ("of Mastery", (13.0,)),
                    ("of Exile", (ch_val,)),
                ],
                ["Rune of Renown"],
                tier=t,
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Prismatic Ring",
                "Rings",
                [r_phys, r_life, r_mana, r_mreg, ("of Magma", (40.0,)), ("of the Lightning", (40.0,))],
                [],
                quality=0,
                tier=t,
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [r_phys, r_life, r_mana, ("of Magma", (40.0,)), ("of the Ice", (40.0,)), ("of Exile", (ch_val,))],
                [],
                quality=0,
                tier=t,
            )
    else:
        # Chase (Mageblood ev_es Bismuth gives +49% All Ele Res -> need >=71% more Ele Res and >=75% Chaos Res)
        if helm_mode == "rare_tiara":
            by_slot["Helm1"] = dit.build_rare_dagger_item(
                "Helm1",
                "Shadow Crown",
                "Ancestral Tiara",
                "Helmets_int",
                [
                    ("Dazzling", (70.0,)),  # T1 (#1)
                    ("Unassailable", (98.0,)),  # T1 (#2)
                    ("Exarch's", (37.0, 40.0)),  # T2
                    ("of Magma", (40.0,)),
                    ("of the Virtuoso", (33.0,)),
                    ("of Exile", (23.0,)),
                ],
                ["Perfect Iron Rune (EV/ES)"],
                tier="chase",
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Hellion's", ()),  # T1 (#1)
                    ("Unreal", (90.0,)),
                    ("Virile", (138.0,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Bameth", (26.0,)),  # T1 (#2)
                ],
                ["Farrul's Rune of the Chase"],
                tier="chase",
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    dit.ring_mana_suffix(t, rings == "double_leech"),
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    dit.ring_mana_suffix(t, rings in ("leech", "double_leech")),
                    ("of the Lightning", (40.0,)),
                    ("of Exile", (23.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
        else:
            # Chase + Fidelio: Gloves +2 Melee + AS + Chaos, Boots Cold+Light+Chaos + Tacati (+13 Chaos), Ring1/2 Amethyst
            # -> F=49+40+40=129, C=49+40+40=129, L=49+40+40=129, Ch=11+11+23+26+13=84!
            by_slot["Gloves1"] = dit.build_rare_dagger_item(
                "Gloves1",
                "Nightfall Wraps",
                "Secured Wraps",
                "Gloves_dex_int",
                [
                    ("Tempered", (15.0, 26.0)),
                    ("Unreal", (90.0,)),
                    ("Virile", (138.0,)),
                    ("of Dueling", ()),  # T1 (#1)
                    ("of Renown", (16.0,)),  # T1 (#2)
                    ("of Exile", (23.0,)),
                ],
                ["Soul Core of Tacati"],
                tier="chase",
            )
            by_slot["Boots1"] = dit.build_rare_dagger_item(
                "Boots1",
                "Phantom Stride",
                "Daggerfoot Shoes",
                "Boots_dex_int",
                [
                    ("Hellion's", ()),  # T1 (#1)
                    ("Unreal", (90.0,)),
                    ("Virile", (138.0,)),
                    ("of the Ice", (40.0,)),
                    ("of the Lightning", (40.0,)),
                    ("of Bameth", (26.0,)),  # T1 (#2)
                ],
                ["Farrul's Rune of the Chase"],
                tier="chase",
            )
            by_slot["Ring1"] = dit.build_rare_dagger_item(
                "Ring1",
                "Gale Loop",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    dit.ring_mana_suffix(t, rings == "double_leech"),
                    ("of Magma", (40.0,)),
                    ("of the Ice", (40.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )
            by_slot["Ring2"] = dit.build_rare_dagger_item(
                "Ring2",
                "Void Band",
                "Amethyst Ring",
                "Rings",
                [
                    ("Flaring", (17.0, 29.0)),  # T1 (#1)
                    ("Rotund", (118.0,)),
                    ("Blue", (162.0,)),
                    dit.ring_mana_suffix(t, rings in ("leech", "double_leech")),
                    ("of Magma", (40.0,)),
                    ("of the Lightning", (40.0,)),
                ],
                [],
                quality=0,
                tier="chase",
            )

    if ring_polcirkeln:
        by_slot["Ring2"] = make_polcirkeln(t, slot="Ring2")
    final_items = [by_slot[it.slot] for it in items]
    if special_variant:
        return apply_invoker_special_variant_to_loadout(
            final_items,
            special_variant,
            tier=t,
            weapon_style=weapon_style,
            rune_profile=rune_profile,
            anoint_name=anoint_name,
            removed_affix_index=special_variant_removed_affix_index,
        )
    return final_items
