"""Thin Invoker Dagger v7/v10 item variants (Sorrowshroud / Fidelio / Hinekora's Sight) wired to ``core.item_model``.

Enforces PoE2 1.0 tier levels (Early=75, Mid=85, Late=95, Chase=98), Zero Expedition Boons (``-45%`` net Ele Res
-> ``>=120%`` raw Ele Res & ``>=75%`` Chaos Res; Early Chaos ``>=70%``), and ``core.roll_policy`` on every item.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import special_variants as sv
from sebbuild_poe2.core.item_model import BaseItemDef, LiteralItem
from sebbuild_poe2.invoker import items_base as dit

__all__ = [
    "CHASE_SPIRIT_GRANT_AMULET_MODES",
    "DEFAULT_FISTS_OF_STONE_PRESET",
    "FISTS_OF_STONE_PRESETS",
    "VALID_AMULET_MODES",
    "VALID_BELT_MODES",
    "VALID_BODY_MODES",
    "VALID_BOOTS_MODES",
    "BaseItemDef",
    "LiteralItem",
    "apply_invoker_special_variant_to_loadout",
    "build_special_variant_audit_pair",
    "build_v7_dagger_loadout",
    "make_belmunds_bane",
    "make_chase_spirit_grant_amulet",
    "make_choir_of_the_storm",
    "make_coming_calamity",
    "make_cowards_legacy",
    "make_eventide_petals",
    "make_everlasting_gaze",
    "make_fidelio",
    "make_fists_of_stone",
    "make_gloomform",
    "make_headhunter",
    "make_nightwalker",
    "make_original_sin",
    "make_queen_of_the_forest",
    "make_rare_garb_spirit",
    "make_rare_legacy_trampletoe_boots",
    "make_reckoner_jacket",
    "make_seven_league_step",
    "make_sorrowshroud",
    "make_temporalis",
    "make_trampletoe",
    "resolve_effective_fists_preset",
]

# Register Priority-1 PoE2 1.0 base types for new Monk meta uniques (`Heroic Armour`, `Waxed Jacket`, `Veridical Chain`)
# into `core.item_model.BASES` without touching `core/` (0 diff in `core/`).
im.BASES.setdefault(
    "Heroic Armour",
    BaseItemDef(
        base_name="Heroic Armour",
        item_class="Body Armours",
        req_lv=61,
        req_str=62,
        req_dex=62,
        req_int=0,
        base_armour=257.0,
        base_evasion=234.0,
        base_es=0.0,
        base_block=0.0,
        base_ms_pen=-4.0,
        phys_min=0.0,
        phys_max=0.0,
        base_crit=0.0,
        base_aps=0.0,
        implicit_lines=(),
        implicit_effects={},
    ),
)
im.BASES.setdefault(
    "Waxed Jacket",
    BaseItemDef(
        base_name="Waxed Jacket",
        item_class="Body Armours",
        req_lv=11,
        req_str=0,
        req_dex=13,
        req_int=13,
        base_armour=0.0,
        base_evasion=53.0,
        base_es=25.0,
        base_block=0.0,
        base_ms_pen=-3.0,
        phys_min=0.0,
        phys_max=0.0,
        base_crit=0.0,
        base_aps=0.0,
        implicit_lines=(),
        implicit_effects={},
    ),
)
im.BASES.setdefault(
    "Veridical Chain",
    BaseItemDef(
        base_name="Veridical Chain",
        item_class="Amulets",
        req_lv=18,
        req_str=0,
        req_dex=0,
        req_int=0,
        base_armour=0.0,
        base_evasion=0.0,
        base_es=0.0,
        base_block=0.0,
        base_ms_pen=0.0,
        phys_min=0.0,
        phys_max=0.0,
        base_crit=0.0,
        base_aps=0.0,
        implicit_lines=(),
        implicit_effects={},
    ),
)

VALID_BODY_MODES: tuple[str, ...] = (
    "rare_garb",
    "sorrowshroud",
    "rare_garb_spirit",
    "reckoner_jacket",
    "queen_of_the_forest",
    "temporalis",
    "coming_calamity",
    "gloomform",
)
VALID_BOOTS_MODES: tuple[str, ...] = (
    "rare",
    "nightwalker",
    "trampletoe",
    "seven_league_step",
    "rare_legacy_trampletoe",
)
VALID_BELT_MODES: tuple[str, ...] = ("default", "cowards_legacy", "headhunter")
CHASE_SPIRIT_GRANT_AMULET_MODES: tuple[str, ...] = (
    "portent_blink",
    "lament_herald",
    "absent_coea",
    "absent_coc",
)
VALID_AMULET_MODES: tuple[str, ...] = (
    "hinekora",
    "solar",
    "amber",
    "lapis",
    "stellar",
    "choir_of_the_storm",
    "everlasting_gaze",
    "eventide_petals",
    *CHASE_SPIRIT_GRANT_AMULET_MODES,
)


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


def make_cowards_legacy(tier: str = "late", *, slot: str = "Belt1") -> LiteralItem:
    """PoE2 1.0 ``Coward's Legacy`` (``data/poe2db_1.0/Cowards_Legacy.txt``, Mail Belt, Req Lv 40).

    1.0.0 rework: ``5% increased Movement Speed``, ``(-20..-10) to Strength``, ``+(20..30) to Dexterity``,
    ``(30..40)% increased Life and Mana Recovery from Flasks``, ``You are Cursed with Despair``,
    ``You count as on Low Life``. Implicit: ``(10..15)% reduced Flask Charges used``.
    """
    t = tier.strip().lower()
    str_roll = {"early": -15, "mid": -14, "late": -13, "chase": -12}[t]  # [-20..-10]
    dex_roll = {"early": 25, "mid": 26, "late": 27, "chase": 28}[t]  # [20..30]
    flask_rec = {"early": 35, "mid": 36, "late": 37, "chase": 38}[t]  # [30..40]
    flask_red = {"early": 12, "mid": 13, "late": 13, "chase": 14}[t]  # [10..15]
    errs = rp.validate_unique_rolls(
        "Coward's Legacy",
        [
            rp.UniqueRoll("strength", float(str_roll), -20.0, -10.0),
            rp.UniqueRoll("dexterity", float(dex_roll), 20.0, 30.0),
            rp.UniqueRoll("flask_recovery", float(flask_rec), 30.0, 40.0),
            rp.UniqueRoll("flask_charges_reduced", float(flask_red), 10.0, 15.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    unique_lines = [
        "5% increased Movement Speed",
        f"{str_roll} to Strength",
        f"+{dex_roll} to Dexterity",
        f"{flask_rec}% increased Life and Mana Recovery from Flasks",
        "You are Cursed with Despair",
        "You count as on Low Life",
    ]
    glob: dict[str, float] = {
        "inc_ms": 5.0,
        "str": float(str_roll),
        "dex": float(dex_roll),
        "flask_mana_rec_inc": float(flask_rec),
        "cowards_legacy": 1.0,
        "always_low_life": 1.0,
        "cursed_with_despair": 1.0,
    }
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Coward's Legacy",
        base_name="Mail Belt",
        ilvl=50,
        quality=0,
        unique_lines=unique_lines,
        computed_local={},
        computed_global=glob,
        req_lv=40,
        implicit_lines_override=(
            "Has 2 Charm Slots",
            f"{flask_red}% reduced Flask Charges used",
        ),
        implicit_effects_override={},
        notes=(
            "Priority-1 Coward's Legacy (1.0.0 rework, Mail Belt, Req Lv 40): permanent Low Life "
            "(enables Execute III +30% more player-Low-Life hits & Fists of Stone Low-Life DR); "
            "cursed with Despair (-49% Chaos Res on Hybrid; ignored by Chaos Inoculation)."
        ),
    )


FISTS_OF_STONE_PRESETS: tuple[str, ...] = (
    "fists_triple_extra_onslaught_crit",
    "fists_extra_qual_res",
    "fists_lowlife_dr_crit",
)
DEFAULT_FISTS_OF_STONE_PRESET: str = FISTS_OF_STONE_PRESETS[0]


def resolve_effective_fists_preset(
    fists_preset: str | None,
    *,
    asc_nodes: Sequence[str] | None = None,
    asc_overrides: Mapping[str, object] | None = None,
    has_stonefist: bool | None = None,
) -> str | None:
    """Resolve the effective Fists of Stone preset consistently across sim, budget, and export.

    When Way of the Stonefist (node ``39595``) is allocated and no explicit preset is supplied,
    all three paths share ``DEFAULT_FISTS_OF_STONE_PRESET``; otherwise returns ``None``.
    """
    if has_stonefist is None:
        node_set = {str(n) for n in (asc_nodes or ())}
        stonefist = ("39595" in node_set) if node_set else bool((asc_overrides or {}).get("martial_stonefist"))
    else:
        stonefist = bool(has_stonefist)
    if not stonefist:
        return None
    return str(fists_preset) if fists_preset else DEFAULT_FISTS_OF_STONE_PRESET


_TIER_CHAR_LEVELS: dict[str, int] = {"early": 75, "mid": 85, "late": 95, "chase": 98}


def make_fists_of_stone(
    tier: str = "late",
    preset: str = "fists_triple_extra_onslaught_crit",
    *,
    slot: str = "Gloves1",
    level: int | None = None,
    use_rune_of_renown: bool | None = None,
    is_ci: bool = False,
) -> LiteralItem:
    """PoE2 1.0 ``Fists of Stone`` transformed rare gloves (``Way of the Stonefist``, node ``39595``).

    Verified against ``data/poe2db_1.0/Fists_of_Stone.txt``:
    - Base: ``+3`` EV / ``+1`` ES per 2 player levels, Req Lv 1, ignores attribute requirements.
    - Flat Added Damage prefix -> ``Attacks Gain X% of Damage as Extra [Element/Phys]``
      (T5 13% Early, T3 17% Mid, T2 19% Late, T1 22% Chase).
    - AS suffix -> ``(14..30)% chance to gain Onslaught for 4 seconds on Hit``.
    - Crit Damage Bonus suffix -> ``+(0.9..2.0)% to Critical Hit Chance`` (flat base crit).
    - ``+2 Melee Skills`` -> ``+1 Melee Skills + +(10..12)% to Quality of all Skills``
      (``+1 Melee`` -> ``+(10..12)% to Quality of all Skills``).
    - Life prefix -> ``(10..13)% less damage taken while on Low Life``.
    - T1/T2 Res suffix -> ``+(2..3)% to Maximum Resistance + +(30..40)% Resistance``.
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    p = preset.strip().lower()
    if p not in FISTS_OF_STONE_PRESETS:
        raise ValueError(f"Unknown Fists of Stone preset {preset!r} (expected one of {FISTS_OF_STONE_PRESETS})")

    lv = int(level if level is not None else _TIER_CHAR_LEVELS[t])
    quality = 20
    q_mult = 1.0 + quality / 100.0
    base_ev = float((lv // 2) * 3) * q_mult
    base_es = float((lv // 2) * 1) * q_mult

    # Tier-appropriate mod rolls (avoid perfect mirror gear in Early/Mid)
    extra_pct = {"early": 13.0, "mid": 17.0, "late": 19.0, "chase": 22.0}[t]
    onslaught_pct = {"early": 14.0, "mid": 18.0, "late": 22.0, "chase": 28.0}[t]
    flat_crit = {"early": 0.9, "mid": 1.2, "late": 1.5, "chase": 1.8}[t]
    melee_lv = 1 if t in ("late", "chase") else 0
    all_qual = {"early": 10.0, "mid": 10.0, "late": 11.0, "chase": 12.0}[t]
    ll_dr_pct = {"early": 10.0, "mid": 11.0, "late": 12.0, "chase": 13.0}[t]
    max_res = 3.0 if t in ("late", "chase") else 2.0
    res_val = {"early": 28.0, "mid": 33.0, "late": 37.0, "chase": 39.0}[t]

    glob: dict[str, float] = {"fists_of_stone": 1.0}
    lines: list[str] = []

    if p == "fists_triple_extra_onslaught_crit":
        glob["extra_cold_all"] = extra_pct
        glob["extra_fire_all"] = extra_pct
        glob["extra_light_all"] = extra_pct
        glob["fists_onslaught_chance"] = onslaught_pct
        glob["flat_base_crit"] = flat_crit
        glob["melee_gem_lv"] = float(melee_lv)
        glob["fists_all_skill_qual"] = all_qual
        lines.extend(
            [
                f"Attacks Gain {int(extra_pct)}% of Damage as Extra Cold Damage",
                f"Attacks Gain {int(extra_pct)}% of Damage as Extra Fire Damage",
                f"Attacks Gain {int(extra_pct)}% of Damage as Extra Lightning Damage",
                f"{int(onslaught_pct)}% chance to gain Onslaught for 4 seconds on Hit",
                f"+{flat_crit:.1f}% to Critical Hit Chance",
                *(["+1 to Level of all Melee Skills"] if melee_lv else []),
                f"+{int(all_qual)}% to Quality of all Skills",
            ]
        )
        nm = "Stonefist Stormgrip"
    elif p == "fists_extra_qual_res":
        glob["extra_cold_all"] = extra_pct
        glob["extra_light_all"] = extra_pct
        glob["less_dmg_taken_low_life_pct"] = ll_dr_pct
        glob["melee_gem_lv"] = float(melee_lv)
        glob["fists_all_skill_qual"] = all_qual
        glob["max_fire_res"] = max_res
        glob["fire_res"] = res_val
        glob["max_cold_res"] = max_res
        glob["cold_res"] = res_val
        lines.extend(
            [
                f"Attacks Gain {int(extra_pct)}% of Damage as Extra Cold Damage",
                f"Attacks Gain {int(extra_pct)}% of Damage as Extra Lightning Damage",
                f"{int(ll_dr_pct)}% less damage taken while on Low Life",
                *(["+1 to Level of all Melee Skills"] if melee_lv else []),
                f"+{int(all_qual)}% to Quality of all Skills",
                f"+{int(max_res)}% to Maximum Fire Resistance",
                f"+{int(res_val)}% to Fire Resistance",
                f"+{int(max_res)}% to Maximum Cold Resistance",
                f"+{int(res_val)}% to Cold Resistance",
            ]
        )
        nm = "Stonefist Wardgrip"
    else:  # fists_lowlife_dr_crit
        glob["extra_phys_all"] = extra_pct
        glob["extra_cold_all"] = extra_pct
        glob["less_dmg_taken_low_life_pct"] = ll_dr_pct
        glob["flat_base_crit"] = flat_crit
        glob["fists_onslaught_chance"] = onslaught_pct
        glob["max_light_res"] = max_res
        glob["light_res"] = res_val
        lines.extend(
            [
                f"Attacks Gain {int(extra_pct)}% of Damage as Extra Physical Damage",
                f"Attacks Gain {int(extra_pct)}% of Damage as Extra Cold Damage",
                f"{int(ll_dr_pct)}% less damage taken while on Low Life",
                f"+{flat_crit:.1f}% to Critical Hit Chance",
                f"{int(onslaught_pct)}% chance to gain Onslaught for 4 seconds on Hit",
                f"+{int(max_res)}% to Maximum Lightning Resistance",
                f"+{int(res_val)}% to Lightning Resistance",
            ]
        )
        nm = "Stonefist Dreadgrip"

    if use_rune_of_renown is True or (use_rune_of_renown is None and t != "early"):
        aug_name = "Rune of Renown"
        glob["inc_glory_gen"] = glob.get("inc_glory_gen", 0.0) + 50.0
    elif is_ci:
        aug_name = "Greater Iron Rune (EV/ES)" if t == "early" else "Perfect Iron Rune (EV/ES)"
        pct = 0.18 if t == "early" else 0.20
        base_ev += float((lv // 2) * 3) * pct * q_mult
        base_es += float((lv // 2) * 1) * pct * q_mult
    else:
        aug_name = "Greater Body Rune" if t == "early" else "Perfect Body Rune"
        glob["flat_life"] = glob.get("flat_life", 0.0) + (75.0 if t == "early" else 90.0)

    return LiteralItem(
        slot=slot,
        rarity="Rare",
        name=nm,
        base_name="Fists of Stone",
        ilvl={"early": 75, "mid": 81, "late": 82, "chase": 82}[t],
        quality=quality,
        augments=[aug_name],
        unique_lines=lines,
        computed_local={"evasion": round(base_ev, 1), "es": round(base_es, 1)},
        computed_global=glob,
        req_lv=1,
        req_str=0,
        req_dex=0,
        req_int=0,
        implicit_lines_override=(
            "Has +3 to Evasion Rating per 2 player levels",
            "Has +1 to maximum Energy Shield per 2 player levels",
        ),
        implicit_effects_override={},
        notes=f"Transformed via Way of the Stonefist (39595), preset={p}, tier={t}.",
    )


def _add_tattoo_rune(item: LiteralItem, rune_name: str, *, count: int = 1) -> LiteralItem:
    """Append ``count`` Runic Meridians (39552) tattooed rune sockets and their exact stats to ``item``."""
    aug_def = im.AUGMENTS.get(rune_name)
    if aug_def is None:
        raise ValueError(f"Unknown Runic Meridians rune {rune_name!r}")
    new_augs = [*item.augments, *([rune_name] * count)]
    new_glob = dict(item.computed_global)
    new_loc = dict(item.computed_local)
    q_mult = 1.0 + float(item.quality) / 100.0
    base_def = im.BASES.get(item.base_name)
    for _ in range(count):
        for k, v in aug_def.effects.items():
            if k == "local_ev_pct":
                if base_def is not None and base_def.base_evasion > 0:
                    new_loc["evasion"] = round(
                        new_loc.get("evasion", 0.0) + base_def.base_evasion * (v / 100.0) * q_mult, 1
                    )
            elif k == "local_es_pct":
                if base_def is not None and base_def.base_es > 0:
                    new_loc["es"] = round(new_loc.get("es", 0.0) + base_def.base_es * (v / 100.0) * q_mult, 1)
            elif k == "local_ar_pct":
                if base_def is not None and base_def.base_armour > 0:
                    new_loc["armour"] = round(
                        new_loc.get("armour", 0.0) + base_def.base_armour * (v / 100.0) * q_mult, 1
                    )
            else:
                new_glob[k] = new_glob.get(k, 0.0) + float(v)
    return dataclasses.replace(item, augments=new_augs, computed_local=new_loc, computed_global=new_glob)


def _apply_glove_rune_of_renown(item: LiteralItem, *, tier: str, is_ci: bool, enable: bool) -> LiteralItem:
    """Explicitly toggle ``Rune of Renown`` (+50% Glory generation) on ``Gloves1``."""
    augs = list(item.augments)
    has_renown = any("Rune of Renown" in a for a in augs)
    if enable and not has_renown:
        old_aug = augs[0] if augs else None
        new_glob = dict(item.computed_global)
        new_loc = dict(item.computed_local)
        if old_aug and old_aug in im.AUGMENTS:
            q_mult = 1.0 + float(item.quality) / 100.0
            base_def = im.BASES.get(item.base_name)
            for k, v in im.AUGMENTS[old_aug].effects.items():
                if k == "local_ev_pct" and base_def is not None:
                    new_loc["evasion"] = max(
                        0.0, round(new_loc.get("evasion", 0.0) - base_def.base_evasion * (v / 100.0) * q_mult, 1)
                    )
                elif k == "local_es_pct" and base_def is not None:
                    new_loc["es"] = max(0.0, round(new_loc.get("es", 0.0) - base_def.base_es * (v / 100.0) * q_mult, 1))
                elif k not in ("local_ar_pct", "local_ev_pct", "local_es_pct"):
                    new_glob[k] = new_glob.get(k, 0.0) - float(v)
        new_glob["inc_glory_gen"] = new_glob.get("inc_glory_gen", 0.0) + 50.0
        new_augs = ["Rune of Renown", *augs[1:]] if augs else ["Rune of Renown"]
        return dataclasses.replace(item, augments=new_augs, computed_local=new_loc, computed_global=new_glob)
    if (not enable) and has_renown:
        repl = (
            ("Greater Iron Rune (EV/ES)" if tier == "early" else "Perfect Iron Rune (EV/ES)")
            if is_ci
            else ("Greater Body Rune" if tier == "early" else "Perfect Body Rune")
        )
        new_glob = dict(item.computed_global)
        new_glob["inc_glory_gen"] = new_glob.get("inc_glory_gen", 0.0) - 50.0
        new_augs = [repl if "Rune of Renown" in a else a for a in augs]
        updated = dataclasses.replace(item, augments=new_augs, computed_global=new_glob)
        return _add_tattoo_rune(
            dataclasses.replace(updated, augments=[a for a in augs if "Rune of Renown" not in a]), repl, count=1
        )
    return item


def make_nightwalker(tier: str = "late", *, slot: str = "Boots1") -> LiteralItem:
    """PoE2 1.0 ``Nightwalker`` (``data/poe2db_1.0/Nightwalker.txt``, Frayed Shoes, Req Lv 5, 7 Dex, 7 Int).

    Priority-1 stats: ``10% increased Movement Speed``, ``+23 to Evasion Rating``, ``+22 to maximum Energy Shield``,
    ``+2 to Shade Limit``, ``10% increased Movement Speed while in Stealth``.
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    aug = ["Farrul's Rune of the Chase"] if t != "early" else ["Greater Body Rune"]
    ms_bonus = 5.0 if t != "early" else 0.0
    life_bonus = 0.0 if t != "early" else 35.0
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Nightwalker",
        base_name="Frayed Shoes",
        ilvl=5,
        quality=20,
        augments=aug,
        unique_lines=[
            "10% increased Movement Speed",
            "+23 to Evasion Rating",
            "+22 to maximum Energy Shield",
            "+2 to Shade Limit",
            "10% increased Movement Speed while in Stealth",
        ],
        computed_local={"evasion": 45.6, "es": 38.4},
        computed_global={
            "inc_ms": 10.0 + ms_bonus,
            "stealth_ms_bonus": 10.0,
            "shade_limit": 2.0,
            "nightwalker": 1.0,
            **({"flat_life": life_bonus} if life_bonus > 0.0 else {}),
        },
        req_lv=5,
        req_dex=7,
        req_int=7,
        notes="Priority-1 Nightwalker (Frayed Shoes): +2 Shade Limit (6 -> 8 Shades) + 10% MS (+10% in Stealth).",
    )


def make_trampletoe(tier: str = "late", *, slot: str = "Boots1") -> LiteralItem:
    """PoE2 1.0 ``Trampletoe`` (``data/poe2db_1.0/Trampletoe.txt``, Trimmed Greaves, Req Lv 27, 86 Str w/ +50% req).

    Priority-1 stats: ``20% increased Movement Speed``, ``(50-100)% increased Armour``,
    ``50% increased Attribute Requirements``, ``Deal 30% of Overkill damage to enemies within 2 metres of the enemy killed``.
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    ar_inc = {"early": 70, "mid": 75, "late": 80, "chase": 88}[t]  # [50..100]
    errs = rp.validate_unique_rolls("Trampletoe", [rp.UniqueRoll("armour_pct", float(ar_inc), 50.0, 100.0)], t)
    if errs:
        raise ValueError("; ".join(errs))
    ar_local = round(201.0 + (268.0 - 201.0) * ((ar_inc - 50.0) / 50.0), 1)
    aug = ["Farrul's Rune of the Chase"] if t != "early" else []
    ms_bonus = 5.0 if t != "early" else 0.0
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Trampletoe",
        base_name="Trimmed Greaves",
        ilvl=27,
        quality=20,
        augments=aug,
        unique_lines=[
            "20% increased Movement Speed",
            f"{ar_inc}% increased Armour",
            "50% increased Attribute Requirements",
            "Deal 30% of Overkill damage to enemies within 2 metres of the enemy killed",
        ],
        computed_local={"armour": ar_local},
        computed_global={
            "inc_ms": 20.0 + ms_bonus,
            "trampletoe_overkill_frac": 0.30,
            "trampletoe": 1.0,
        },
        req_lv=27,
        req_str=57,  # Trampletoe.txt already prints final post-+50% req: 57 Str (38 base * 1.50)
        notes="Priority-1 Trampletoe (Trimmed Greaves): 30% Overkill within 2.0m + 20% MS (57 Str post-+50% req).",
    )


def make_seven_league_step(*, slot: str = "Boots1") -> LiteralItem:
    """PoE2 1.0 ``Seven-League Step`` (Featherweight Boots, Socketless, Req Lv 1, 40% increased Movement Speed)."""
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Seven-League Step",
        base_name="Featherweight Boots",
        ilvl=1,
        quality=20,
        augments=[],
        unique_lines=["40% increased Movement Speed"],
        computed_local={},
        computed_global={"inc_ms": 40.0, "seven_league_step": 1.0},
        req_lv=1,
        notes="Priority-1 Seven-League Step (Featherweight Boots, 0 sockets, Req Lv 1): 40% MS.",
    )


def make_rare_legacy_trampletoe_boots(base_boots: LiteralItem) -> LiteralItem:
    """Socket ``Legacy of Trampletoe`` (``Aldur's Legacy``, 10% Overkill within 2m) into rare EV/ES boots (Chase)."""
    glob = dict(base_boots.computed_global)
    for old_aug in base_boots.augments:
        if "Farrul's Rune of the Chase" in old_aug:
            glob["inc_ms"] = max(0.0, glob.get("inc_ms", 0.0) - 5.0)
        elif "Perfect Body Rune" in old_aug:
            glob["flat_life"] = max(0.0, glob.get("flat_life", 0.0) - 40.0)
    glob["trampletoe_overkill_frac"] = 0.10
    glob["legacy_of_trampletoe"] = 1.0
    return dataclasses.replace(
        base_boots,
        augments=["Legacy of Trampletoe"],
        computed_global=glob,
        notes=(
            f"{base_boots.notes} [Legacy of Trampletoe: 10% Overkill within 2.0m via Aldur's Legacy]".strip()
            if base_boots.notes
            else "[Legacy of Trampletoe: 10% Overkill within 2.0m via Aldur's Legacy]"
        ),
    )


def make_rare_garb_spirit(tier: str = "late", *, slot: str = "BodyArmour1", is_ci: bool = False) -> LiteralItem:
    """Rare EV/ES Body Armour with Priority-1 Body Armour Spirit prefix (``ModItem.lua`` IncreasedSpirit5-8).

    Strictly incompatible with ``Lead me through Grace`` (which strips equipment Spirit).
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    spirit_val = {"early": 44.0, "mid": 54.0, "late": 59.0, "chase": 60.0}[t]
    spirit_mod = (
        ("Marchioness'", (spirit_val,))
        if t == "early"
        else (("Princess'", (spirit_val,)) if t == "mid" else ("Queen's", (spirit_val,)))
    )
    b_base = "Assassin Garb"
    if t == "early":
        specs = [
            spirit_mod,
            ("Unreal", (85.0,)),
            ("Phantom's", (25.0, 9.0, 29.0)),
            ("of the Volcano", (35.0,)),
            ("of the Polar Bear", (35.0,)),
            ("of Exile", (22.0,)),
        ]
        augs = ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
    elif t == "mid":
        specs = [
            spirit_mod,
            ("Illusory", (95.0,)),
            ("Phantom's", (28.0, 10.0, 31.0)),
            ("of Magma", (40.0,)),
            ("of the Ice", (40.0,)),
            ("of Exile", (22.0,)),
        ]
        augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    elif t == "late":
        specs = [
            spirit_mod,
            ("Illusory", (98.0,)),
            ("Rogue's", (35.0, 12.0, 36.0)),
            ("of Magma", (40.0,)),
            ("of the Ice", (40.0,)),
            ("of Exile", (23.0,)),
        ]
        augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    else:
        specs = [
            spirit_mod,
            ("Incorporeal", (107.0,)),
            ("Rogue's", (38.0, 12.0, 38.0)),
            ("of Magma", (40.0,)),
            ("of the Ice", (40.0,)),
            ("of Exile", (23.0,)),
        ]
        augs = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    if is_ci:
        specs = [
            (("of the Lightning", (38.0 if t == "early" else 40.0,)) if nm == "of Exile" else (nm, vals))
            for nm, vals in specs
        ]
    item = dit.build_rare_dagger_item(
        slot,
        "Spiritweave Garb",
        b_base,
        "Body_Armours_dex_int",
        specs,
        augs,
        tier=t,
    )
    return dataclasses.replace(
        item,
        notes=f"Priority-1 Body Armour Spirit prefix (+{int(spirit_val)} Spirit, ModItem.lua IncreasedSpirit8).",
    )


def make_reckoner_jacket(tier: str = "late", *, slot: str = "BodyArmour1", is_ci: bool = False) -> LiteralItem:
    """PoE2 1.0 Rare ``Reckoner Jacket`` (EV 234, ES 72, Req Lv 61, 62 Dex, 62 Int, ``Gain 1 Tailwind when you enter Stealth``)."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    _ = is_ci
    if t in ("early", "mid"):
        specs = [
            ("Apparition's", (130.0, 40.0)),
            ("Illusory", (95.0,)),
            ("Phantom's", (28.0, 10.0, 31.0)),
            ("of Tzteosh", (43.0,)),
            ("of the Ice", (40.0,)),
            ("of Exile", (22.0,)),
        ]
    elif t == "late":
        specs = [
            ("Banshee's", (150.0, 45.0)),
            ("Illusory", (98.0,)),
            ("Rogue's", (35.0, 12.0, 36.0)),
            ("of Magma", (40.0,)),
            ("of the Ice", (40.0,)),
            ("of Exile", (23.0,)),
        ]
    else:
        specs = [
            ("Banshee's", (156.0, 47.0)),
            ("Incorporeal", (107.0,)),
            ("Rogue's", (38.0, 12.0, 38.0)),
            ("of Magma", (40.0,)),
            ("of the Ice", (40.0,)),
            ("of Exile", (23.0,)),
        ]
    augs = (
        ["Greater Iron Rune (EV/ES)", "Greater Iron Rune (EV/ES)"]
        if t == "early"
        else ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    )
    item = dit.build_rare_dagger_item(
        slot,
        "Gale Reckoner",
        "Reckoner Jacket",
        "Body_Armours_dex_int",
        specs,
        augs,
        tier=t,
    )
    glob = dict(item.computed_global)
    glob["reckoner_tailwind_on_stealth"] = 1.0
    return dataclasses.replace(
        item,
        computed_global=glob,
        implicit_lines_override=("Gain 1 Tailwind when you enter Stealth",),
        notes="Priority-1 Reckoner Jacket (Reckoner_Jacket.txt): EV 234 / ES 72, Gain 1 Tailwind when entering Stealth.",
    )


def make_queen_of_the_forest(tier: str = "late", *, slot: str = "BodyArmour1") -> LiteralItem:
    """PoE2 1.0 ``Queen of the Forest`` (``data/poe2db_1.0/Queen_of_the_Forest.txt``, Smuggler Coat, Req Lv 51, 82 Dex)."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    ev_inc = {"early": 265, "mid": 270, "late": 275, "chase": 285}[t]  # [250..300]
    f_res = {"early": -13, "mid": -13, "late": -12, "chase": -11}[t]  # [-15..-10]
    c_res = {"early": 26, "mid": 27, "late": 28, "chase": 29}[t]  # [25..30]
    l_res = {"early": 12, "mid": 12, "late": 13, "chase": 14}[t]  # [10..15]
    errs = rp.validate_unique_rolls(
        "Queen of the Forest",
        [
            rp.UniqueRoll("evasion_pct", float(ev_inc), 250.0, 300.0),
            rp.UniqueRoll("fire_res", float(f_res), -15.0, -10.0),
            rp.UniqueRoll("cold_res", float(c_res), 25.0, 30.0),
            rp.UniqueRoll("light_res", float(l_res), 10.0, 15.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    base_ev = 1507.0 + (1723.0 - 1507.0) * ((ev_inc - 250.0) / 50.0)
    aug = ["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"]
    ev_local = round(base_ev * (100.0 + ev_inc + 40.0) / (100.0 + ev_inc), 1)
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Queen of the Forest",
        base_name="Smuggler Coat",
        ilvl=51,
        quality=20,
        augments=aug,
        unique_lines=[
            f"{ev_inc}% increased Evasion Rating",
            f"{f_res}% to Fire Resistance",
            f"+{c_res}% to Cold Resistance",
            f"+{l_res}% to Lightning Resistance",
            "Increases Movement Speed by 25%, plus 1% per 600 Evasion Rating, up to a maximum of 75%",
            "Other Modifiers to Movement Speed except for Sprinting do not apply",
        ],
        computed_local={"evasion": ev_local},
        computed_global={
            "fire_res": float(f_res),
            "cold_res": float(c_res),
            "light_res": float(l_res),
            "queen_of_the_forest": 1.0,
        },
        req_lv=51,
        req_dex=82,
        notes="Priority-1 Queen of the Forest: +25% + 1%/600 EV MS up to +75% (overrides non-Sprint MS).",
    )


def make_temporalis(tier: str = "chase", *, slot: str = "BodyArmour1") -> LiteralItem:
    """PoE2 1.0 ``Temporalis`` (``data/poe2db_1.0/Temporalis.txt``, Silk Robe, Req Lv 64, 37 Int).

    Uses conservative median ``-1.50s`` flat Skill CD (pooled-roll caveat flagged in ``budget.py``).
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    flat_es = 125.0 if t != "chase" else 135.0  # [100..150]
    all_res = 15.0 if t != "chase" else 17.0  # [10..20]
    recoup = 17.0 if t != "chase" else 20.0  # [5..30]
    flat_cd = -1.50  # Conservative median of [-2.0..-1.0]s; pooled-roll caveat noted in budget.py!
    es_local = round((63.0 + flat_es) * 1.20 * 1.40, 1)
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Temporalis",
        base_name="Silk Robe",
        ilvl=64,
        quality=20,
        augments=["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"],
        unique_lines=[
            f"+{int(flat_es)} to maximum Energy Shield",
            f"+{int(all_res)}% to all Elemental Resistances",
            f"{int(recoup)}% of Damage taken Recouped as Life",
            f"{int(recoup)}% of Damage taken Recouped as Mana",
            f"Skills have {flat_cd:.2f} seconds to Cooldown",
        ],
        computed_local={"es": es_local},
        computed_global={
            "fire_res": all_res,
            "cold_res": all_res,
            "light_res": all_res,
            "life_recoup_pct": recoup,
            "mana_recoup_pct": recoup,
            "flat_skill_cd_s": flat_cd,
            "temporalis": 1.0,
        },
        req_lv=64,
        req_int=37,
        notes="Priority-1 Temporalis (Silk Robe, pooled-roll caveat): -1.50s median flat Skill CD (min 100ms).",
    )


def make_coming_calamity(tier: str = "late", *, slot: str = "BodyArmour1") -> LiteralItem:
    """PoE2 1.0 ``The Coming Calamity`` (live ``poe2db.tw/us/The_Coming_Calamity``, Heroic Armour, Req Lv 61, 62 Str/Dex).

    Grants Level 14 Herald of Ash, Level 14 Herald of Ice, and Level 14 Herald of Thunder with normal
    30-Spirit reservation (PoE2 1.0 has NO 'Herald Skills have no Reservation' line), plus
    'Enemies in your Presence have no Elemental Resistances'.
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    all_res = {"early": 33, "mid": 34, "late": 36, "chase": 38}[t]  # [30..40]
    herald_inc = {"early": 65, "mid": 70, "late": 75, "chase": 90}[t]  # [50..100]
    errs = rp.validate_unique_rolls(
        "The Coming Calamity",
        [
            rp.UniqueRoll("all_ele_res", float(all_res), 30.0, 40.0),
            rp.UniqueRoll("herald_inc_dmg", float(herald_inc), 50.0, 100.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    # Heroic Armour base: Armour=257, Evasion=234, MovementPenalty=0.04 (20Q + 2x Perfect Iron Rune -> +40% local AR/EV).
    ar_local = round(257.0 * 1.20 * 1.40, 1)
    ev_local = round(234.0 * 1.20 * 1.40, 1)
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="The Coming Calamity",
        base_name="Heroic Armour",
        ilvl=61,
        quality=20,
        augments=["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"],
        implicit_lines_override=[
            "Grants Skill: Level 14 Herald of Ash",
            "Grants Skill: Level 14 Herald of Ice",
            "Grants Skill: Level 14 Herald of Thunder",
            "Banner Skills have 16% increased Aura Magnitudes",
        ],
        unique_lines=[
            f"+{all_res}% to all Elemental Resistances",
            f"Herald Skills deal {herald_inc}% increased Damage",
            "Enemies in your Presence have no Elemental Resistances",
        ],
        computed_local={"armour": ar_local, "evasion": ev_local},
        computed_global={
            "fire_res": float(all_res),
            "cold_res": float(all_res),
            "light_res": float(all_res),
            "herald_inc_dmg": float(herald_inc),
            "coming_calamity": 1.0,
            "ms_pen": -4.0,
        },
        req_lv=61,
        req_str=62,
        req_dex=62,
        notes="Priority-1 The Coming Calamity (live poe2db.tw): Grants Lv14 Ash/Ice/Thunder (normal 30 Spirit each) + 0% Enemy Ele Res in Presence.",
    )


def make_gloomform(tier: str = "late", *, slot: str = "BodyArmour1") -> LiteralItem:
    """PoE2 1.0 reworked ``Gloomform`` (``data/poe2db_1.0/Gloomform.txt:60-65``, Waxed Jacket, 1.0.0 rework)."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    ev_es_inc = {"early": 115, "mid": 120, "late": 125, "chase": 140}[t]  # [100..150]
    dex_v = {"early": 13, "mid": 14, "late": 15, "chase": 18}[t]  # [10..20]
    f_res = {"early": 13, "mid": 14, "late": 15, "chase": 18}[t]  # [10..20]
    errs = rp.validate_unique_rolls(
        "Gloomform",
        [
            rp.UniqueRoll("ev_es_pct", float(ev_es_inc), 100.0, 150.0),
            rp.UniqueRoll("dex", float(dex_v), 10.0, 20.0),
            rp.UniqueRoll("fire_res", float(f_res), 10.0, 20.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    # Waxed Jacket base: Evasion=53, EnergyShield=25, MovementPenalty=0.03 (+20Q + 2x Perfect Iron Rune +40%).
    mult_loc = 1.20 * (1.0 + (ev_es_inc + 40.0) / 100.0)
    ev_local = round(53.0 * mult_loc, 1)
    es_local = round(25.0 * mult_loc, 1)
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Gloomform",
        base_name="Waxed Jacket",
        ilvl=11,
        quality=20,
        augments=["Perfect Iron Rune (EV/ES)", "Perfect Iron Rune (EV/ES)"],
        unique_lines=[
            f"{ev_es_inc}% increased Evasion and Energy Shield",
            f"+{dex_v} to Dexterity",
            f"+{f_res}% to Fire Resistance",
            "20% reduced Light Radius",
            "Enemies in your Presence are Blinded",
            "Double Evasion Rating while Sprinting",
            "Grants Skill: Level 20 Shadow Illusion",
        ],
        computed_local={"evasion": ev_local, "es": es_local},
        computed_global={
            "dex": float(dex_v),
            "fire_res": float(f_res),
            "gloomform_presence_blind": 1.0,
            "gloomform_shadow_illusion": 1.0,
            "ms_pen": -3.0,
        },
        req_lv=11,
        req_dex=13,
        req_int=13,
        notes="Priority-1 1.0.0 reworked Gloomform: Presence Blind + Double Sprint EV + Shadow Illusion.",
    )


def make_eventide_petals(
    tier: str = "late", *, slot: str = "Amulet1", anoint_name: str = "Celestial Concoction"
) -> LiteralItem:
    """PoE2 1.0 ``Eventide Petals`` (live ``poe2db.tw/us/Eventide_Petals``, Veridical Chain, Req Lv 55)."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    ward_v = {"early": 33, "mid": 34, "late": 35, "chase": 38}[t]  # [30..40]
    crit_inc = {"early": 36, "mid": 38, "late": 40, "chase": 46}[t]  # [30..50]
    int_v = {"early": 28, "mid": 29, "late": 30, "chase": 33}[t]  # [25..35]
    errs = rp.validate_unique_rolls(
        "Eventide Petals",
        [
            rp.UniqueRoll("runic_ward", float(ward_v), 30.0, 40.0),
            rp.UniqueRoll("crit_chance_pct", float(crit_inc), 30.0, 50.0),
            rp.UniqueRoll("int", float(int_v), 25.0, 35.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Eventide Petals",
        base_name="Veridical Chain",
        ilvl=55,
        quality=0,
        implicit_lines_override=[
            "Grants Skill: Level 20 Midnight Zenith",
            f"+{ward_v} to maximum Runic Ward",
        ],
        unique_lines=[
            f"{crit_inc}% increased Critical Hit Chance",
            f"+{int_v} to Intelligence",
            f"{crit_inc}% increased Light Radius",
            "Ice Crystals have 0% reduced maximum Life per 5% Cold Resistance you have",
        ],
        anoint_name=anoint_name,
        computed_global={
            "runic_ward": float(ward_v),
            "inc_crit": float(crit_inc),
            "int": float(int_v),
            "eventide_petals": 1.0,
        },
        req_lv=55,
        notes="Priority-1 Eventide Petals (Veridical Chain): Grants Lv20 Midnight Zenith auto-Ice Crystals on Crit.",
    )


def _apply_dagger_legacy_winters_bite(weapon_item: LiteralItem) -> LiteralItem:
    """Socket Aldur's Legacy ``Legacy of Winter's Bite`` (Limit: 1 ``AldursLegacyLimit1``) into Weapon1."""
    kept_augs = list(weapon_item.augments)[1:] if weapon_item.augments else []
    new_augs = ["Legacy of Winter's Bite", *kept_augs]
    # Re-finalize the weapon with the replaced rune removed so local weapon damage (e.g. Greater Glacial Rune
    # 9-15 Cold, Greater Iron Rune 18% local Physical pre-finalization, Perfect Iron Rune 25% local Physical)
    # and global rune bonuses (e.g. Saqawal 5% extra ele) are deducted with 100% GGPK/item_model fidelity.
    is_extra_base = weapon_item.base_name in dit.EXTRA_DAGGER_BASES
    tmp_item = dataclasses.replace(
        weapon_item,
        base_name="Honed Dagger" if is_extra_base else weapon_item.base_name,
        augments=kept_augs,
        computed_local={},
        computed_global={},
    )
    im.finalize_item(tmp_item, req_lv_override=weapon_item.req_lv)
    cg = dict(tmp_item.computed_global)
    if is_extra_base:
        eb = dit.EXTRA_DAGGER_BASES[weapon_item.base_name]
        cl = dit._recompute_extra_dagger_local(tmp_item, eb)
        # Preserve any extra-dagger base implicit global flags (e.g. lucky_ambush).
        for k, v in weapon_item.computed_global.items():
            if k not in cg and k in ("lucky_ambush", "impale_electrified"):
                cg[k] = float(v)
    else:
        cl = dict(tmp_item.computed_local)
    cg["legacy_winters_bite"] = 1.0
    cg["freeze_buildup_inc"] = float(cg.get("freeze_buildup_inc", 0.0)) + 40.0
    return LiteralItem(
        slot=weapon_item.slot,
        rarity=weapon_item.rarity,
        name=weapon_item.name,
        base_name=weapon_item.base_name,
        ilvl=weapon_item.ilvl,
        quality=weapon_item.quality,
        augments=new_augs,
        affixes=list(weapon_item.affixes),
        unique_lines=list(weapon_item.unique_lines),
        anoint_node=weapon_item.anoint_node,
        anoint_name=weapon_item.anoint_name,
        implicit_lines_override=list(weapon_item.implicit_lines_override)
        if weapon_item.implicit_lines_override is not None
        else None,
        implicit_effects_override=dict(weapon_item.implicit_effects_override)
        if weapon_item.implicit_effects_override is not None
        else None,
        computed_local=cl,
        computed_global=cg,
        req_lv=weapon_item.req_lv,
        req_str=weapon_item.req_str,
        req_dex=weapon_item.req_dex,
        req_int=weapon_item.req_int,
        notes=(
            (weapon_item.notes + " | " if weapon_item.notes else "")
            + "Socketed Legacy of Winter's Bite (Limit: 1 AldursLegacyLimit1: Cold counts as Phys for Impale, +40% Freeze Buildup)."
        ),
    )


def make_choir_of_the_storm(
    tier: str = "late", *, slot: str = "Amulet1", anoint_name: str = "Celestial Concoction"
) -> LiteralItem:
    """PoE2 1.0 ``Choir of the Storm`` (``data/poe2db_1.0/Choir_of_the_Storm.txt``, Jade Amulet, Req Lv 55)."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    dex = {"early": 12, "mid": 13, "late": 13, "chase": 14}[t]  # [10..15]
    l_res = {"early": 70, "mid": 75, "late": 80, "chase": 88}[t]  # [50..100]
    errs = rp.validate_unique_rolls(
        "Choir of the Storm",
        [
            rp.UniqueRoll("dex", float(dex), 10.0, 15.0),
            rp.UniqueRoll("light_res", float(l_res), 50.0, 100.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Choir of the Storm",
        base_name="Jade Amulet",
        ilvl=78 if t in ("late", "chase") else 55,
        quality=0,
        anoint_name=anoint_name,
        unique_lines=[
            "Grants Skill: Level 13 Lightning Bolt",
            f"+{l_res}% to Lightning Resistance",
            "Critical Hits Ignore Enemy Monster Lightning Resistance",
            "Trigger Lightning Bolt Skill on Critical Hit",
        ],
        computed_local={},
        computed_global={
            "dex": float(dex),
            "light_res": float(l_res),
            "crit_ignores_light_res": 1.0,
            "choir_of_the_storm": 1.0,
        },
        req_lv=55,
        implicit_lines_override=(f"+{dex} to Dexterity",),
        implicit_effects_override={"dex": float(dex)},
        notes="Priority-1 Choir of the Storm (Jade Amulet): 0-Sp/0-Mana auto Lv13 Lightning Bolt (12-221, avg 116.5, 0.5s CD) on Crit + Crits Ignore Lightning Res.",
    )


def make_everlasting_gaze(
    tier: str = "late", *, slot: str = "Amulet1", anoint_name: str = "Celestial Concoction"
) -> LiteralItem:
    """PoE2 1.0 ``The Everlasting Gaze`` (1.0 rework, Azure Amulet, Req Lv 1, Blessing of Lunaris + Zealot's Oath)."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    imp_mreg = {"early": 25, "mid": 25, "late": 26, "chase": 28}[t]  # [20..30]
    mana = {"early": 50, "mid": 52, "late": 54, "chase": 56}[t]  # [40..60]
    life_reg = {"early": 5, "mid": 5, "late": 5, "chase": 6}[t]  # [4..6]
    exp_mreg = {"early": 50, "mid": 52, "late": 54, "chase": 56}[t]  # [40..60]
    mana_es = {"early": 5, "mid": 5, "late": 5, "chase": 6}[t]  # [4..6]
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="The Everlasting Gaze",
        base_name="Azure Amulet",
        ilvl=78 if t in ("late", "chase") else 50,
        quality=0,
        anoint_name=anoint_name,
        unique_lines=[
            "Grants Skill: Level 1 Blessing of Lunaris",
            f"+{mana} to maximum Mana",
            f"{life_reg} Life Regeneration per second",
            f"{exp_mreg}% increased Mana Regeneration Rate",
            f"Gain {mana_es}% of maximum Mana as Extra maximum Energy Shield",
            "Zealot's Oath",
        ],
        computed_local={},
        computed_global={
            "flat_mana": float(mana),
            "mana_regen_pct": float(imp_mreg + exp_mreg),
            "life_regen_flat": float(life_reg),
            "mana_as_extra_es_pct": float(mana_es),
            "zealots_oath": 1.0,
            "everlasting_gaze": 1.0,
        },
        req_lv=1,
        implicit_lines_override=(f"{imp_mreg}% increased Mana Regeneration Rate",),
        implicit_effects_override={"mana_regen_pct": float(imp_mreg)},
        notes="Priority-1 The Everlasting Gaze (1.0 rework): Blessing of Lunaris Moonbeams on Cold Spell Hits + Zealot's Oath.",
    )


def make_chase_spirit_grant_amulet(
    grant_mode: str,
    *,
    anoint_name: str = "Celestial Concoction",
    slot: str = "Amulet1",
    herald_mode: str = "ice",
) -> LiteralItem:
    """Chase-only PoE2 1.0 ``Portent`` / ``Lament`` / ``Absent Amulet`` granting 0-Spirit skills with strict affix caps.

    Priority-1 affix caps (GGPK ``Bases/amulet.lua:122-160``):
    - ``Portent Amulet`` (``portent_blink``): Grants Skill Level 20 Blink (0 Spirit, 0% Q), ``-1 Suffix`` -> max 3P / 2S.
    - ``Lament Amulet`` (``lament_herald``): Grants Skill Level 20 Herald of Ice/Ash/Thunder/Blood (0 Spirit, 0% Q), ``-1 Prefix`` -> max 2P / 3S.
    - ``Absent Amulet`` (``absent_coea`` / ``absent_coc``): Grants Skill Level 20 CoEA/CoC (0 Spirit, 0% Q), ``-1 Prefix, -1 Suffix`` -> max 2P / 2S.
    """
    gm_key = grant_mode.strip().lower()
    if gm_key == "portent_blink":
        base_name = "Portent Amulet"
        name = "Portent Blink Pendant"
        req_lv = 42
        max_p, max_s = 3, 2
        grant_line = "Grants Skill: Level 18 Blink"
        affix_cap_lines = ("-1 Suffix Modifier allowed",)
        specs = [
            ("Virile", (138.0,)),
            ("Scintillating", (78.0,)),
            ("Indomitable", (44.0,)),
            ("of Battle", ()),
            ("of Ruin", (34.0,)),
        ]
        grant_flag = "grant_portent_blink"
    elif gm_key == "lament_herald":
        base_name = "Lament Amulet"
        hm_key = (herald_mode or "ice").strip().lower()
        her_skill = {
            "ice": "Herald of Ice",
            "ash": "Herald of Ash",
            "thunder": "Herald of Thunder",
            "blood": "Herald of Blood",
        }.get(hm_key, "Herald of Ice")
        name = f"Lament {her_skill} Pendant"
        req_lv = 42
        max_p, max_s = 2, 3
        grant_line = f"Grants Skill: Level 18 {her_skill}"
        affix_cap_lines = ("-1 Prefix Modifier allowed",)
        specs = [
            ("Scintillating", (78.0,)),
            ("Indomitable", (44.0,)),
            ("of Battle", ()),
            ("of Ruin", (34.0,)),
            ("of Ferocity", (34.0,)),
        ]
        grant_flag = "grant_lament_herald"
    elif gm_key in ("absent_coea", "absent_coc"):
        base_name = "Absent Amulet"
        sk_lbl = "Cast on Elemental Ailment" if gm_key == "absent_coea" else "Cast on Critical"
        name = f"Absent {sk_lbl} Pendant"
        req_lv = 50
        max_p, max_s = 2, 2
        grant_line = f"Grants Skill: Level 14 {sk_lbl}"
        affix_cap_lines = ("-1 Prefix Modifier allowed", "-1 Suffix Modifier allowed")
        specs = [
            ("Scintillating", (78.0,)),
            ("Indomitable", (44.0,)),
            ("of Battle", ()),
            ("of Ruin", (34.0,)),
        ]
        grant_flag = f"grant_{gm_key}"
    else:
        raise ValueError(f"Unknown chase spirit-grant amulet mode {grant_mode!r}")

    built = dit.build_rare_dagger_item(
        slot,
        name,
        "Amber Amulet",
        "Amulets",
        specs,
        [],
        quality=0,
        anoint_name=anoint_name,
        tier="chase",
    )
    n_pref = sum(1 for a in built.affixes if a.gen == "P")
    n_suff = sum(1 for a in built.affixes if a.gen == "S")
    if n_pref > max_p or n_suff > max_s:
        raise AssertionError(f"{base_name} affix cap violated: got {n_pref}P/{n_suff}S (max {max_p}P/{max_s}S)")
    glob = dict(built.computed_global)
    glob["str"] = max(0.0, glob.get("str", 0.0) - 14.0)
    glob[grant_flag] = 1.0
    glob["chase_spirit_grant_amulet"] = 1.0
    return dataclasses.replace(
        built,
        base_name=base_name,
        req_lv=req_lv,
        computed_global=glob,
        implicit_lines_override=(grant_line, *affix_cap_lines),
        implicit_effects_override={},
        notes=f"Priority-1 Chase-only {base_name} ({grant_line}, {', '.join(affix_cap_lines)}; unpriced chase base).",
    )


def make_original_sin(tier: str = "late", *, slot: str = "Ring2") -> LiteralItem:
    """PoE2 1.0 ``Original Sin`` (1.0 rework, Amethyst Ring, Req Lv 20, 100% Ele->Chaos + Enemy Chaos Res is 0)."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    imp_ch = {"early": 10, "mid": 10, "late": 11, "chase": 11}[t]  # [7..13] (11 = 0.667 <= 0.80 chase cap)
    exp_ch = {"early": 20, "mid": 20, "late": 21, "chase": 21}[t]  # [17..23] (21 = 0.667 <= 0.80 chase cap)
    errs = rp.validate_unique_rolls(
        "Original Sin",
        [
            rp.UniqueRoll("implicit_chaos_res", float(imp_ch), 7.0, 13.0),
            rp.UniqueRoll("explicit_chaos_res", float(exp_ch), 17.0, 23.0),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Original Sin",
        base_name="Amethyst Ring",
        ilvl=20,
        quality=0,
        unique_lines=[
            "100% of Elemental Damage Converted to Chaos Damage",
            f"+{exp_ch}% to Chaos Resistance",
            "Chaos Resistance of Enemies in your Presence is 0",
        ],
        computed_local={},
        computed_global={
            "chaos_res": float(imp_ch + exp_ch),
            "ele_to_chaos_conv_pct": 100.0,
            "enemy_chaos_res_zero": 1.0,
            "original_sin": 1.0,
        },
        req_lv=20,
        implicit_lines_override=(f"+{imp_ch}% to Chaos Resistance",),
        implicit_effects_override={"chaos_res": float(imp_ch)},
        notes="Priority-1 Original Sin (1.0 rework): 100% Ele->Chaos + Enemy Chaos Res in Presence is 0.",
    )


def make_blackflame(tier: str = "late", *, slot: str = "Ring2") -> LiteralItem:
    """PoE2 1.0 ``Blackflame`` (1.0.0 rework, Amethyst Ring, Req Lv 20, Chaos Ignite + Wither non-expiration).

    Priority-1 verified against ``data/poe2db_1.0/Withered.txt`` and PoB2 ``Data/Uniques/ring.lua:50-64``:
    - Implicit: ``+(7-13)%`` Chaos Resistance (mid-roll ``+10%``)
    - Explicit: ``(15-30)%`` Mana Regeneration Rate (mid-roll ``22%``), ``Ignite you inflict deals Chaos Damage
      instead of Fire Damage``, ``(80-100)%`` increased Ignite Magnitude (mid-roll ``90%``), ``(60-75)%`` reduced
      Ignite Duration on Enemies (mid-roll ``68%`` -> ``1.60s`` from PoE2 1.0 ``5.0s`` base Ignite duration),
      ``Withered you inflict also increases Fire Hit Damage Taken``, ``Withered does not expire on Enemies Ignited by you``.
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    imp_ch = 10  # [7..13] -> pos 0.50 <= 0.55 early cap
    mreg = 22  # [15..30] -> pos 0.467 <= 0.55 early cap
    ign_mag = 90  # [80..100] -> pos 0.50 <= 0.55 early cap
    red_dur = 68  # [60..75] (lower is better) -> pos (75-68)/15 = 0.467 <= 0.55 early cap
    errs = rp.validate_unique_rolls(
        "Blackflame",
        [
            rp.UniqueRoll("implicit_chaos_res", float(imp_ch), 7.0, 13.0),
            rp.UniqueRoll("mana_regen_pct", float(mreg), 15.0, 30.0),
            rp.UniqueRoll("ignite_mag_inc", float(ign_mag), 80.0, 100.0),
            rp.UniqueRoll("reduced_ignite_dur", float(red_dur), 60.0, 75.0, higher_is_better=False),
        ],
        t,
    )
    if errs:
        raise ValueError("; ".join(errs))
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Blackflame",
        base_name="Amethyst Ring",
        ilvl=20,
        quality=0,
        unique_lines=[
            "Ignite you inflict deals Chaos Damage instead of Fire Damage",
            f"{mreg}% increased Mana Regeneration Rate",
            f"{ign_mag}% increased Ignite Magnitude",
            f"{red_dur}% reduced Ignite Duration on Enemies",
            "Withered you inflict also increases Fire Hit Damage Taken",
            "Withered does not expire on Enemies Ignited by you",
        ],
        computed_local={},
        computed_global={
            "chaos_res": float(imp_ch),
            "mana_regen_pct": float(mreg),
            "ignite_mag_inc": float(ign_mag),
            "reduced_ignite_dur": float(red_dur),
            "blackflame": 1.0,
            "ignite_deals_chaos": 1.0,
            "wither_fire_hit_taken": 1.0,
            "wither_no_expire_ignited": 1.0,
        },
        req_lv=20,
        implicit_lines_override=(f"+{imp_ch}% to Chaos Resistance",),
        implicit_effects_override={"chaos_res": float(imp_ch)},
        notes=(
            "Priority-1 Blackflame (1.0.0 rework, Withered.txt): Chaos Ignite, +90% Ignite Mag, "
            "68% reduced Ignite Dur (1.60s), Withered also increases Fire Hit Taken & does not expire on Ignited enemies."
        ),
    )


def make_headhunter(tier: str = "chase", *, slot: str = "Belt1") -> LiteralItem:
    """PoE2 1.0 ``Headhunter`` (``data/poe2db_1.0/Headhunter.txt``, 1.0 rework, Heavy Belt, Req Lv 50).

    Priority-1 1.0 rework: ``+(40-60)`` Life, ``+(10-20)`` Str, ``+(10-20)`` Dex, ``(20-30)%`` Stun Threshold,
    2 Charm slots. Zero Boss Arena stolen mods!
    """
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    life = 55.0 if t == "chase" else 50.0  # [40..60]
    str_v = 18.0 if t == "chase" else 15.0  # [10..20]
    dex_v = 18.0 if t == "chase" else 15.0  # [10..20]
    stun = 25.0  # [20..30]
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Headhunter",
        base_name="Heavy Belt",
        ilvl=50,
        quality=0,
        unique_lines=[
            f"+{int(life)} to maximum Life",
            f"+{int(str_v)} to Strength",
            f"+{int(dex_v)} to Dexterity",
            "When you kill a Rare monster, you gain its Modifiers for 60 seconds",
        ],
        computed_local={},
        computed_global={
            "flat_life": life,
            "str": str_v,
            "dex": dex_v,
            "stun_thresh_pct": stun,
            "headhunter": 1.0,
        },
        req_lv=50,
        implicit_lines_override=(
            "Has 2 Charm Slots",
            f"{int(stun)}% increased Stun Threshold",
        ),
        implicit_effects_override={"stun_thresh_pct": stun},
        notes="Priority-1 Headhunter (1.0 rework, Heavy Belt): visible rare-mod mapping spectacle, ZERO Boss Arena mods.",
    )


def make_belmunds_bane(*, slot: str = "Weapon2") -> LiteralItem:
    """PoE2 1.0 ``Belmund's Bane`` (``data/poe2db_1.0/Belmunds_Bane.txt``, Winged Dagger, Req Lv 61, 69 Dex, 49 Int).

    Equipped on Weapon Set II (strictly Dagger-only on both WS1 & WS2) to grant 0-Spirit Level 18 ``Batwing Brume``
    (12.0m teleport + Bat Swarm).
    """
    p_min = round(23.0 * 3.60 * 1.20, 1)
    p_max = round(69.0 * 3.60 * 1.20, 1)
    return LiteralItem(
        slot=slot,
        rarity="Unique",
        name="Belmund's Bane",
        base_name="Winged Dagger",
        ilvl=61,
        quality=20,
        augments=[],
        unique_lines=[
            "Grants Skill: Level 18 Batwing Brume",
            "260% increased Physical Damage",
            "+6.51% to Critical Hit Chance",
            "Hits with this Weapon Impale 5 times",
            "Extracting Impales causes you to recover 1% of Extracted damage as Life over 4 seconds",
            "Targets you have Extracted Impale from cannot ever recover Life",
        ],
        computed_local={"phys_min": p_min, "phys_max": p_max, "aps": 1.4, "crit_chance": 21.51},
        computed_global={"belmunds_bane": 1.0, "grants_batwing_brume": 1.0},
        req_lv=61,
        req_dex=69,
        req_int=49,
        implicit_lines_override=("Projectile Attacks Chain an additional time",),
        implicit_effects_override={},
        notes="Priority-1 Belmund's Bane (WS2 Winged Dagger): 0-Spirit 12.0m Batwing Brume teleport + Bat Swarm.",
    )


def _apply_helm_quipolatl_flow(helm: LiteralItem) -> LiteralItem:
    """Replace Helm1's rune socket with ``Quipolatl's Soul Core of Flow`` (+8% CDR, +8% Skill Effect Duration)."""
    # Strip replaced armour runes via `item_model.finalize_item` so local ES/EV/AR drops by the exact
    # additive local % bonus of the removed Iron Rune rather than leaving stale local ES untouched.
    stripped = im.finalize_item(dataclasses.replace(helm, augments=[]))
    glob = dict(stripped.computed_global)
    loc = dict(stripped.computed_local)
    glob["cdr_inc"] = glob.get("cdr_inc", 0.0) + 8.0
    glob["skill_dur_inc"] = glob.get("skill_dur_inc", 0.0) + 8.0
    glob["quipolatl_flow"] = 1.0
    return dataclasses.replace(
        stripped,
        augments=["Quipolatl's Soul Core of Flow"],
        computed_local=loc,
        computed_global=glob,
    )


def _rebalance_rare_resists_for_uniques(items: list[LiteralItem], *, tier: str, is_ci: bool) -> list[LiteralItem]:
    """Legally rebalance Ele/Chaos res suffixes on remaining Rare slots when unique boots/body/belt/amulet drop res.

    Strictly obeys ``core.roll_policy`` (uses T2 40% Ele / 23% Chaos suffixes) and preserves chase-amulet affix caps.
    """
    agg = dit.aggregate_dagger_loadout(items, lead_me_through_grace=False)
    g = agg["global"]
    ele_target = 125.0
    chaos_target = 0.0 if is_ci else (70.0 if tier == "early" else 75.0)
    deficits = {
        "fire_res": max(0.0, ele_target - float(g.get("fire_res", 0.0))),
        "cold_res": max(0.0, ele_target - float(g.get("cold_res", 0.0))),
        "light_res": max(0.0, ele_target - float(g.get("light_res", 0.0))),
        "chaos_res": max(0.0, chaos_target - float(g.get("chaos_res", 0.0))),
    }
    if all(v <= 1e-6 for v in deficits.values()):
        return items

    res_meta = {
        "fire_res": ("of Magma", "FireResistance", 40.0, "+40% to Fire Resistance"),
        "cold_res": ("of the Ice", "ColdResistance", 40.0, "+40% to Cold Resistance"),
        "light_res": ("of the Lightning", "LightningResistance", 40.0, "+40% to Lightning Resistance"),
        "chaos_res": ("of Exile", "ChaosResistance", 23.0, "+23% to Chaos Resistance"),
    }
    out = list(items)

    def _is_multi_ele_deficit() -> bool:
        return sum(1 for rk in ("fire_res", "cold_res", "light_res") if deficits[rk] > 1e-6) >= 2

    def _swap_affix_to_all_res(idx: int, ai: int, af_name: str, af_val: float, af_line: str) -> None:
        it_cur = out[idx]
        affs = list(it_cur.affixes)
        old_af = affs[ai]
        glob = dict(it_cur.computed_global)
        rm_loc: dict[str, float] = {}
        rm_glob: dict[str, float] = {}
        im.parse_mod_line(old_af.text, False, False, rm_loc, rm_glob)
        for k_rm, v_rm in rm_glob.items():
            glob[k_rm] = glob.get(k_rm, 0.0) - v_rm
            if k_rm in g:
                g[k_rm] = float(g.get(k_rm, 0.0)) - v_rm
        try:
            new_af = im.make_affix(old_af.table, af_name, (af_val,))
        except (KeyError, ValueError):
            new_af = im.ValidatedAffix(
                table=old_af.table,
                mod_name=af_name,
                gen="S",
                level=72,
                families=("AllResistances",),
                values=(af_val,),
                text=af_line,
                affix_tier=2,
            )
        affs[ai] = new_af
        for rk in ("fire_res", "cold_res", "light_res"):
            glob[rk] = glob.get(rk, 0.0) + af_val
            g[rk] = float(g.get(rk, 0.0)) + af_val
            deficits[rk] = max(0.0, deficits[rk] - af_val)
        out[idx] = dataclasses.replace(it_cur, affixes=affs, computed_global=glob)

    # Pass 1: When >=2 elemental resistances are short, use T2 All Elemental Resistances on Rings (`of Variegation`
    # +14% All Ele = +42% total!) and Rare Amulet (`of the Rainbow` +16% All Ele = +48% total!) first so we preserve
    # Intelligence/Strength/Dexterity suffixes for tree & gem requirements!
    nirvana_slots = [
        it.slot for it in out if it.rarity == "Rare" and any("mana regeneration" in a.text.lower() for a in it.affixes)
    ]
    can_drop_one_nirvana = len(nirvana_slots) >= 2
    for slot_name, ar_name, ar_val, ar_line in (
        ("Amulet1", "of the Rainbow", 16.0, "+16% to all Elemental Resistances"),
        ("Ring1", "of Variegation", 14.0, "+14% to all Elemental Resistances"),
        ("Ring2", "of Variegation", 14.0, "+14% to all Elemental Resistances"),
    ):
        if not _is_multi_ele_deficit():
            break
        idx = next((i for i, it in enumerate(out) if it.slot == slot_name), None)
        if idx is None:
            continue
        it = out[idx]
        if it.rarity != "Rare" or it.base_name in ("Portent Amulet", "Lament Amulet", "Absent Amulet"):
            continue
        if any("all elemental resistances" in a.text.lower() for a in it.affixes):
            continue
        pick_ai: int | None = None
        for prio in ("crit_or_dex", "mana_dup", "str_or_int"):
            for ai, af in enumerate(it.affixes):
                if af.gen != "S":
                    continue
                ll = af.text.lower()
                if "melee" in ll or "attack speed" in ll or "all skills" in ll or "leech" in ll:
                    continue
                if prio == "mana_dup" and can_drop_one_nirvana and "mana regeneration" in ll:
                    pick_ai = ai
                    can_drop_one_nirvana = False
                    break
                if prio == "crit_or_dex" and ("dexterity" in ll or "critical" in ll):
                    pick_ai = ai
                    break
                if prio == "str_or_int" and ("strength" in ll or "intelligence" in ll):
                    pick_ai = ai
                    break
            if pick_ai is not None:
                break
        if pick_ai is not None:
            _swap_affix_to_all_res(idx, pick_ai, ar_name, ar_val, ar_line)

    if all(v <= 1e-6 for v in deficits.values()):
        return out

    # Pass 2: Patch any remaining single-element or Chaos deficit: Pass 2a swaps surplus resistance suffixes FIRST
    # (preserving Ring1/Ring2 Str/Dex/Int suffixes for high-req uniques like Coming Calamity!), then Pass 2b falls
    # back to non-core attribute/mana suffixes only if needed.
    candidate_slots = ("Boots1", "Helm1", "BodyArmour1", "Belt1", "Ring2", "Ring1", "Gloves1")
    for surplus_only in (True, False):
        for slot_name in candidate_slots:
            if all(v <= 1e-6 for v in deficits.values()):
                break
            idx = next((i for i, it in enumerate(out) if it.slot == slot_name), None)
            if idx is None:
                continue
            it = out[idx]
            if it.rarity != "Rare" or it.base_name in ("Portent Amulet", "Lament Amulet", "Absent Amulet"):
                continue
            affs = list(it.affixes)
            glob = dict(it.computed_global)
            changed = False
            for ai, af in enumerate(affs):
                if af.gen != "S":
                    continue
                if all(v <= 1e-6 for v in deficits.values()):
                    break
                line_l = af.text.lower()
                if any(
                    k in line_l
                    for k in (
                        "melee",
                        "attack speed",
                        "all skills",
                        "all elemental resistances",
                        "critical",
                        "leech",
                        "life",
                        "spirit",
                    )
                ):
                    continue
                cur_res_k: str | None = None
                cur_res_v = 0.0
                for rk, lbl in (
                    ("fire_res", "fire resistance"),
                    ("cold_res", "cold resistance"),
                    ("light_res", "lightning resistance"),
                    ("chaos_res", "chaos resistance"),
                ):
                    if lbl in line_l and "maximum" not in line_l:
                        cur_res_k = rk
                        cur_res_v = float(af.values[0]) if af.values else 40.0
                        break
                if surplus_only and cur_res_k is None:
                    continue
                if cur_res_k is not None:
                    surplus = float(g.get(cur_res_k, 0.0)) - (chaos_target if cur_res_k == "chaos_res" else ele_target)
                    if surplus < cur_res_v - 1e-6:
                        continue
                if "mana regeneration" in line_l:
                    if not can_drop_one_nirvana:
                        continue
                    can_drop_one_nirvana = False
                existing_res_lines = {s.text.lower() for s in affs if s.gen == "S"}
                pick_k = None
                for rk in sorted(deficits, key=lambda k: deficits[k], reverse=True):
                    if deficits[rk] <= 1e-6:
                        continue
                    lbl = rk.replace("_res", " resistance").replace("light ", "lightning ")
                    if any(lbl in ln and "maximum" not in ln for ln in existing_res_lines):
                        continue
                    pick_k = rk
                    break
                if pick_k is None:
                    continue
                af_name, af_fam, af_val, af_line = res_meta[pick_k]
                if cur_res_k is not None:
                    glob[cur_res_k] = glob.get(cur_res_k, 0.0) - cur_res_v
                    g[cur_res_k] = float(g.get(cur_res_k, 0.0)) - cur_res_v
                else:
                    rm_loc: dict[str, float] = {}
                    rm_glob: dict[str, float] = {}
                    im.parse_mod_line(af.text, False, False, rm_loc, rm_glob)
                    for k_rm, v_rm in rm_glob.items():
                        glob[k_rm] = glob.get(k_rm, 0.0) - v_rm
                try:
                    new_af = im.make_affix(af.table, af_name, (af_val,))
                except (KeyError, ValueError):
                    new_af = im.ValidatedAffix(
                        table=af.table,
                        mod_name=af_name,
                        gen="S",
                        level=72,
                        families=(af_fam,),
                        values=(af_val,),
                        text=af_line,
                        affix_tier=2,
                    )
                affs[ai] = new_af
                glob[pick_k] = glob.get(pick_k, 0.0) + af_val
                g[pick_k] = float(g.get(pick_k, 0.0)) + af_val
                deficits[pick_k] = max(0.0, deficits[pick_k] - af_val)
                changed = True
            if changed:
                out[idx] = dataclasses.replace(it, affixes=affs, computed_global=glob)
    return out


def _apply_monk_loadout_overrides(
    items: list[LiteralItem],
    *,
    tier: str,
    is_ci: bool = False,
    belt_cowards_legacy: bool = False,
    fists_preset: str | None = None,
    use_rune_of_renown: bool | None = None,
    runic_meridians: bool = False,
    body_mode: str = "rare_garb",
    boots_mode: str = "rare",
    belt_mode: str = "default",
    amulet_mode: str | None = None,
    ring_original_sin: bool = False,
    ring_blackflame: bool = False,
    use_belmunds_bane: bool = False,
    rune_profile: str = "default",
    anoint_name: str = "Celestial Concoction",
    herald_mode: str = "ice",
) -> list[LiteralItem]:
    """Apply optional Monk open-ascendancy & flashy/speed overrides cleanly (no-op when all defaults are off)."""
    eff_body = (body_mode or "rare_garb").strip().lower()
    eff_boots = (boots_mode or "rare").strip().lower()
    eff_belt = "cowards_legacy" if belt_cowards_legacy else (belt_mode or "default").strip().lower()
    eff_am = (amulet_mode or "").strip().lower()
    has_custom_am = eff_am in (
        "choir_of_the_storm",
        "everlasting_gaze",
        "eventide_petals",
        *CHASE_SPIRIT_GRANT_AMULET_MODES,
    )
    has_custom_body = eff_body in (
        "rare_garb_spirit",
        "reckoner_jacket",
        "queen_of_the_forest",
        "temporalis",
        "coming_calamity",
        "gloomform",
    )
    if not (
        belt_cowards_legacy
        or fists_preset
        or use_rune_of_renown is not None
        or runic_meridians
        or has_custom_body
        or eff_boots != "rare"
        or eff_belt != "default"
        or has_custom_am
        or ring_original_sin
        or ring_blackflame
        or use_belmunds_bane
        or rune_profile in ("flow", "legacy_winters_bite")
    ):
        return items
    if rune_profile == "legacy_winters_bite" and eff_boots == "rare_legacy_trampletoe":
        raise ValueError(
            "AldursLegacyLimit1 conflict: cannot socket both Legacy of Winter's Bite and Legacy of Trampletoe"
        )
    t = tier.strip().lower()
    needs_res_rebalance = False
    out: list[LiteralItem] = []
    for it in items:
        cur = it
        if cur.slot == "BodyArmour1":
            if eff_body == "rare_garb_spirit":
                cur = make_rare_garb_spirit(t, slot="BodyArmour1", is_ci=is_ci)
            elif eff_body == "reckoner_jacket":
                cur = make_reckoner_jacket(t, slot="BodyArmour1", is_ci=is_ci)
            elif eff_body == "queen_of_the_forest":
                cur = make_queen_of_the_forest(t, slot="BodyArmour1")
                needs_res_rebalance = True
            elif eff_body == "temporalis":
                cur = make_temporalis(t, slot="BodyArmour1")
                needs_res_rebalance = True
            elif eff_body == "coming_calamity":
                cur = make_coming_calamity(t, slot="BodyArmour1")
                needs_res_rebalance = True
            elif eff_body == "gloomform":
                cur = make_gloomform(t, slot="BodyArmour1")
                needs_res_rebalance = True
        elif cur.slot in ("Weapon1", "Weapon2") and rune_profile == "legacy_winters_bite":
            cur = _apply_dagger_legacy_winters_bite(cur)
        elif cur.slot == "Boots1":
            if eff_boots == "nightwalker":
                cur = make_nightwalker(t, slot="Boots1")
                needs_res_rebalance = True
            elif eff_boots == "trampletoe":
                cur = make_trampletoe(t, slot="Boots1")
                needs_res_rebalance = True
            elif eff_boots == "seven_league_step":
                cur = make_seven_league_step(slot="Boots1")
                needs_res_rebalance = True
            elif eff_boots == "rare_legacy_trampletoe":
                cur = make_rare_legacy_trampletoe_boots(cur)
        elif cur.slot == "Belt1":
            if eff_belt == "cowards_legacy":
                cur = make_cowards_legacy(t, slot="Belt1")
            elif eff_belt == "headhunter":
                cur = make_headhunter(t, slot="Belt1")
                needs_res_rebalance = True
        elif cur.slot == "Amulet1":
            if eff_am == "choir_of_the_storm":
                cur = make_choir_of_the_storm(t, slot="Amulet1", anoint_name=anoint_name)
                needs_res_rebalance = True
            elif eff_am == "everlasting_gaze":
                cur = make_everlasting_gaze(t, slot="Amulet1", anoint_name=anoint_name)
                needs_res_rebalance = True
            elif eff_am == "eventide_petals":
                cur = make_eventide_petals(t, slot="Amulet1", anoint_name=anoint_name)
                needs_res_rebalance = True
            elif eff_am in CHASE_SPIRIT_GRANT_AMULET_MODES:
                if t != "chase":
                    raise ValueError(f"{eff_am!r} is strictly Chase-only (got tier={t!r})")
                cur = make_chase_spirit_grant_amulet(
                    eff_am, anoint_name=anoint_name, slot="Amulet1", herald_mode=herald_mode
                )
        elif cur.slot == "Ring2" and ring_original_sin:
            cur = make_original_sin(t, slot="Ring2")
            needs_res_rebalance = True
        elif cur.slot == "Ring2" and ring_blackflame:
            cur = make_blackflame(t, slot="Ring2")
            needs_res_rebalance = True
        elif cur.slot == "Helm1" and rune_profile == "flow" and cur.rarity == "Rare":
            cur = _apply_helm_quipolatl_flow(cur)
        elif cur.slot == "Gloves1" and fists_preset:
            cur = make_fists_of_stone(
                t,
                fists_preset,
                slot="Gloves1",
                use_rune_of_renown=use_rune_of_renown,
                is_ci=is_ci,
            )
        elif cur.slot == "Gloves1" and use_rune_of_renown is not None:
            cur = _apply_glove_rune_of_renown(cur, tier=t, is_ci=is_ci, enable=bool(use_rune_of_renown))
        out.append(cur)

    if use_belmunds_bane:
        out = [x for x in out if x.slot != "Weapon2"]
        out.append(make_belmunds_bane(slot="Weapon2"))

    if needs_res_rebalance:
        out = _rebalance_rare_resists_for_uniques(out, tier=t, is_ci=is_ci)

    if runic_meridians:
        # Runic Meridians (39552): +5 Rune-only tattooed sockets: 1 Helm, 2 Body, 1 Gloves, 1 Boots.
        iron = "Greater Iron Rune (EV/ES)" if t == "early" else "Perfect Iron Rune (EV/ES)"
        body_r = "Greater Body Rune" if t == "early" else "Perfect Body Rune"
        boot_r = body_r if t == "early" else "Farrul's Rune of the Chase"
        final: list[LiteralItem] = []
        for it in out:
            if it.slot == "Helm1":
                final.append(_add_tattoo_rune(it, iron, count=1))
            elif it.slot == "BodyArmour1":
                final.append(_add_tattoo_rune(it, iron, count=2))
            elif it.slot == "Gloves1":
                has_ren = any("Rune of Renown" in a for a in it.augments)
                gl_r = (iron if is_ci else body_r) if (has_ren or use_rune_of_renown is False) else "Rune of Renown"
                final.append(_add_tattoo_rune(it, gl_r, count=1))
            elif it.slot == "Boots1":
                if eff_boots == "seven_league_step":
                    final.append(it)
                else:
                    has_chase = any("Farrul's Rune of the Chase" in a for a in it.augments)
                    b_r = (iron if is_ci else body_r) if has_chase else boot_r
                    final.append(_add_tattoo_rune(it, b_r, count=1))
            else:
                final.append(it)
        return final
    return out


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
    had_lwb = "Legacy of Winter's Bite" in (item.augments or ())
    had_ltt = "Legacy of Trampletoe" in (item.augments or ())
    work = dataclasses.replace(item, base_name="Honed Dagger") if is_extra_dag else item
    if had_lwb or had_ltt:
        # Temporarily replace Aldur's Legacy custom augment names with standard placeholders for core.item_model validation,
        # then restore the Aldur's Legacy augment onto the finalized variant item below.
        clean_augs = [
            (
                "Saqawal's Rune of the Sky"
                if a == "Legacy of Winter's Bite"
                else ("Farrul's Rune of the Chase" if a == "Legacy of Trampletoe" else a)
            )
            for a in (work.augments or ())
        ]
        work = dataclasses.replace(work, augments=clean_augs)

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
    if had_lwb:
        out = _apply_dagger_legacy_winters_bite(out)
    elif had_ltt:
        out = make_rare_legacy_trampletoe_boots(out)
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
    ring_original_sin: bool = False,
    ring_blackflame: bool = False,
    amulet_mode: str | None = None,
    boots_mode: str = "rare",
    belt_mode: str = "default",
    use_belmunds_bane: bool = False,
    rune_profile: str = "default",
    mageblood_preset: str = "crit_res",
    use_weapon_set_2: bool | None = None,
    special_variant: str | None = None,
    special_variant_removed_affix_index: int | None = None,
    belt_cowards_legacy: bool = False,
    fists_preset: str | None = None,
    use_rune_of_renown: bool | None = None,
    runic_meridians: bool = False,
    herald_mode: str = "ice",
) -> list[LiteralItem]:
    """Build a PoE2 1.0 Invoker Dagger loadout across Early/Mid/Late/Chase with full flashy/speed unique support."""
    t = tier.strip().lower()
    if t not in rp.TIERS:
        raise ValueError(f"Unknown tier {tier!r}")
    eff_body = (body_mode or "rare_garb").strip().lower()
    if eff_body not in VALID_BODY_MODES:
        raise ValueError(f"Unknown body_mode {body_mode!r}")
    if helm_mode not in ("rare_tiara", "fidelio"):
        raise ValueError(f"Unknown helm_mode {helm_mode!r}")
    eff_boots = (boots_mode or "rare").strip().lower()
    if eff_boots not in VALID_BOOTS_MODES:
        raise ValueError(f"Unknown boots_mode {boots_mode!r}")
    eff_belt = (belt_mode or "default").strip().lower()
    if eff_belt not in VALID_BELT_MODES:
        raise ValueError(f"Unknown belt_mode {belt_mode!r}")
    if sum(bool(x) for x in (ring_polcirkeln, ring_original_sin, ring_blackflame)) > 1:
        raise ValueError(
            "Cannot equip multiple unique Ring2 items simultaneously (Polcirkeln / Original Sin / Blackflame)"
        )
    if amulet_mode is not None and amulet_mode.strip().lower() not in VALID_AMULET_MODES:
        raise ValueError(f"Unknown amulet_mode {amulet_mode!r}")
    dit_am_mode = (
        amulet_mode
        if (amulet_mode is None or amulet_mode.strip().lower() in ("hinekora", "solar", "amber", "lapis", "stellar"))
        else "amber"
    )
    dit_rune_profile = "default" if rune_profile == "legacy_winters_bite" else rune_profile
    eff_ws2 = False if use_belmunds_bane else use_weapon_set_2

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
            amulet_mode=dit_am_mode,
            rune_profile=dit_rune_profile,
            mageblood_preset=mageblood_preset,
            use_weapon_set_2=eff_ws2,
        )
        if ring_polcirkeln:
            early_items = [make_polcirkeln("early", slot="Ring2") if it.slot == "Ring2" else it for it in early_items]
        early_items = _apply_monk_loadout_overrides(
            early_items,
            tier="early",
            is_ci=is_ci,
            belt_cowards_legacy=belt_cowards_legacy,
            fists_preset=fists_preset,
            use_rune_of_renown=use_rune_of_renown,
            runic_meridians=runic_meridians,
            body_mode=eff_body,
            boots_mode=eff_boots,
            belt_mode=eff_belt,
            amulet_mode=amulet_mode,
            ring_original_sin=ring_original_sin,
            ring_blackflame=ring_blackflame,
            use_belmunds_bane=use_belmunds_bane,
            rune_profile=rune_profile,
            anoint_name=anoint_name,
            herald_mode=herald_mode,
        )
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
        amulet_mode=dit_am_mode,
        rune_profile=dit_rune_profile,
        mageblood_preset=mageblood_preset,
        use_weapon_set_2=eff_ws2,
    )
    if eff_body != "sorrowshroud" and helm_mode == "rare_tiara":
        if ring_polcirkeln:
            items = [make_polcirkeln(t, slot="Ring2") if it.slot == "Ring2" else it for it in items]
        items = _apply_monk_loadout_overrides(
            items,
            tier=t,
            is_ci=is_ci,
            belt_cowards_legacy=belt_cowards_legacy,
            fists_preset=fists_preset,
            use_rune_of_renown=use_rune_of_renown,
            runic_meridians=runic_meridians,
            body_mode=eff_body,
            boots_mode=eff_boots,
            belt_mode=eff_belt,
            amulet_mode=amulet_mode,
            ring_original_sin=ring_original_sin,
            ring_blackflame=ring_blackflame,
            use_belmunds_bane=use_belmunds_bane,
            rune_profile=rune_profile,
            anoint_name=anoint_name,
            herald_mode=herald_mode,
        )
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
    final_items = _apply_monk_loadout_overrides(
        [by_slot[it.slot] for it in items],
        tier=t,
        is_ci=is_ci,
        belt_cowards_legacy=belt_cowards_legacy,
        fists_preset=fists_preset,
        use_rune_of_renown=use_rune_of_renown,
        runic_meridians=runic_meridians,
        body_mode=eff_body,
        boots_mode=eff_boots,
        belt_mode=eff_belt,
        amulet_mode=amulet_mode,
        ring_original_sin=ring_original_sin,
        ring_blackflame=ring_blackflame,
        use_belmunds_bane=use_belmunds_bane,
        rune_profile=rune_profile,
        anoint_name=anoint_name,
    )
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
