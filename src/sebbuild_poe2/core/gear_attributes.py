"""Shared PoE2 1.0 rare attribute-amulet base definitions and decoupled gear-attribute helpers.

Centralizes:
  1. Priority-1 PoE2 1.0 attribute-amulet base definitions (`Data/Bases/amulet.lua`):
     ``Amber Amulet`` (+10–15 STR), ``Jade Amulet`` (+10–15 DEX), ``Lapis Amulet`` (+10–15 INT),
     and ``Stellar Amulet`` (+5–7 All Attributes), plus registration into ``core.item_model.BASES``.
  2. Decoupled rare gear-attribute suffix tables, profile/spec parsers (`+int_ring`/`+int_gloves` tags and
     comma-separated ``<slot>:<str|dex|int|all>`` specs), and resistance-headroom-aware suffix application.
  3. Resistance-safe rare suffix rebalancing (``rebalance_rare_resists``) for builds mixing uniques and
     attribute suffixes while respecting ``core.roll_policy`` and affix-cap amulet bases.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core.item_model import BaseItemDef, LiteralItem

__all__ = [
    "ATTRIBUTE_AMULET_BASES",
    "ATTRIBUTE_AMULET_BASE_NAMES",
    "ATTRIBUTE_AMULET_MODE_TO_BASE",
    "DEFAULT_PROTECTED_RES_REBALANCE_AMULETS",
    "RARE_ATTR_SUFFIX_BY_TIER",
    "VALID_GEAR_ATTR_SUFFIX_TAGS",
    "AttributeAmuletSpec",
    "apply_decoupled_gear_attr_suffixes",
    "make_attribute_amulet_base_def",
    "parse_gear_attr_suffix_spec",
    "rebalance_rare_resists",
    "register_attribute_amulet_bases",
    "resolve_attribute_amulet_base",
    "split_gear_profile_with_attrs",
]


@dataclass(frozen=True)
class AttributeAmuletSpec:
    """Priority-1 PoE2 1.0 attribute amulet base specification (`Data/Bases/amulet.lua`)."""

    mode: str
    base_name: str
    req_lv: int
    attr_keys: tuple[str, ...]
    roll_range: tuple[int, int]
    default_roll: int

    def implicit_line(self, roll: int | None = None) -> str:
        v = self.default_roll if roll is None else int(roll)
        if len(self.attr_keys) == 3:
            return f"+{v} to all Attributes"
        label = {"str": "Strength", "dex": "Dexterity", "int": "Intelligence"}[self.attr_keys[0]]
        return f"+{v} to {label}"

    def implicit_effects(self, roll: int | None = None) -> dict[str, float]:
        v = float(self.default_roll if roll is None else int(roll))
        return {k: v for k in self.attr_keys}


# Exact Priority-1 PoE2 1.0 attribute amulet bases (`Data/Bases/amulet.lua:10-70`)
ATTRIBUTE_AMULET_BASES: dict[str, AttributeAmuletSpec] = {
    "amber": AttributeAmuletSpec(
        mode="amber",
        base_name="Amber Amulet",
        req_lv=8,
        attr_keys=("str",),
        roll_range=(10, 15),
        default_roll=14,
    ),
    "jade": AttributeAmuletSpec(
        mode="jade",
        base_name="Jade Amulet",
        req_lv=8,
        attr_keys=("dex",),
        roll_range=(10, 15),
        default_roll=14,
    ),
    "lapis": AttributeAmuletSpec(
        mode="lapis",
        base_name="Lapis Amulet",
        req_lv=8,
        attr_keys=("int",),
        roll_range=(10, 15),
        default_roll=14,
    ),
    "stellar": AttributeAmuletSpec(
        mode="stellar",
        base_name="Stellar Amulet",
        req_lv=24,
        attr_keys=("str", "dex", "int"),
        roll_range=(5, 7),
        default_roll=6,
    ),
}

ATTRIBUTE_AMULET_MODE_TO_BASE: dict[str, str] = {k: v.base_name for k, v in ATTRIBUTE_AMULET_BASES.items()}
ATTRIBUTE_AMULET_BASE_NAMES: tuple[str, ...] = tuple(v.base_name for v in ATTRIBUTE_AMULET_BASES.values())
_BASE_NAME_LOWER_TO_CANON: dict[str, str] = {v.base_name.lower(): v.base_name for v in ATTRIBUTE_AMULET_BASES.values()}


def make_attribute_amulet_base_def(
    mode_or_base: str,
    *,
    roll: int | None = None,
    base_cls: type[Any] = BaseItemDef,
) -> Any:
    """Build a ``BaseItemDef`` for ``amber``/``jade``/``lapis``/``stellar`` with an optional representative roll."""
    key = mode_or_base.strip().lower()
    if key in ATTRIBUTE_AMULET_BASES:
        spec = ATTRIBUTE_AMULET_BASES[key]
    else:
        spec = next((v for v in ATTRIBUTE_AMULET_BASES.values() if v.base_name.lower() == key), None)
        if spec is None:
            raise KeyError(f"Unknown attribute amulet base: {mode_or_base!r}")
    eff_roll = spec.default_roll if roll is None else int(roll)
    return base_cls(
        base_name=spec.base_name,
        item_class="Amulets",
        req_lv=spec.req_lv,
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
        implicit_lines=(spec.implicit_line(eff_roll),),
        implicit_effects=spec.implicit_effects(eff_roll),
    )


def register_attribute_amulet_bases(
    bases_map: MutableMapping[str, Any],
    *,
    single_attr_roll: int = 14,
    all_attr_roll: int = 6,
    base_cls: type[Any] = BaseItemDef,
) -> None:
    """Idempotently register all 4 PoE2 1.0 attribute amulet bases into ``bases_map`` (preserving existing entries)."""
    for mode, spec in ATTRIBUTE_AMULET_BASES.items():
        roll = all_attr_roll if len(spec.attr_keys) == 3 else single_attr_roll
        bases_map.setdefault(
            spec.base_name,
            make_attribute_amulet_base_def(mode, roll=roll, base_cls=base_cls),
        )


def resolve_attribute_amulet_base(
    mode_or_base: str | None,
    *,
    default: str = "Amber Amulet",
    allow_solar: bool = False,
) -> str:
    """Resolve an amulet mode (``amber``/``jade``/``lapis``/``stellar``[/``solar``]) or full base name."""
    if not mode_or_base:
        return default
    raw = str(mode_or_base).strip()
    low = raw.lower()
    if low in ATTRIBUTE_AMULET_MODE_TO_BASE:
        return ATTRIBUTE_AMULET_MODE_TO_BASE[low]
    if low in _BASE_NAME_LOWER_TO_CANON:
        return _BASE_NAME_LOWER_TO_CANON[low]
    if allow_solar and low in ("solar", "solar amulet"):
        return "Solar Amulet"
    if low in ("enriched_bloodstone", "enriched bloodstone amulet"):
        return "Bloodstone Amulet"
    if low in ("enriched_crimson", "enriched crimson amulet"):
        return "Crimson Amulet"
    return default


# Register all 4 Priority-1 attribute amulets (including Jade & Lapis Amulet) on `core.item_model.BASES`
register_attribute_amulet_bases(im.BASES, single_attr_roll=14, all_attr_roll=6, base_cls=BaseItemDef)


# ---------------------------------------------------------------------------
# Decoupled Rare Gear-Attribute Suffix Tables & Parsers
# ---------------------------------------------------------------------------

VALID_GEAR_ATTR_SUFFIX_TAGS: frozenset[str] = frozenset(
    {"int_ring", "int_gloves", "int_amulet", "int_body", "dex_gloves", "str_gloves"}
)

RARE_ATTR_SUFFIX_BY_TIER: dict[str, dict[str, tuple[str, tuple[float, ...]]]] = {
    "early": {
        "str": ("of the Goliath", (26.0,)),
        "dex": ("of the Leopard", (26.0,)),
        "int": ("of the Sage", (26.0,)),
        "all": ("of the Universe", (20.0,)),
    },
    "mid": {
        "str": ("of the Leviathan", (29.0,)),
        "dex": ("of the Jaguar", (29.0,)),
        "int": ("of the Savant", (29.0,)),
        "all": ("of the Universe", (20.0,)),
    },
    "late": {
        "str": ("of the Leviathan", (29.0,)),
        "dex": ("of the Jaguar", (29.0,)),
        "int": ("of the Savant", (29.0,)),
        "all": ("of the Universe", (20.0,)),
    },
    "chase": {
        "str": ("of the Titan", (32.0,)),
        "dex": ("of the Phantom", (32.0,)),
        "int": ("of the Virtuoso", (32.0,)),
        "all": ("of the Universe", (20.0,)),
    },
}


def split_gear_profile_with_attrs(
    profile: str,
    *,
    valid_ring_tags: frozenset[str],
    valid_attr_tags: frozenset[str] = VALID_GEAR_ATTR_SUFFIX_TAGS,
) -> tuple[str, str, frozenset[str]]:
    """Separate ``base`` preset, optional ring mana suffix, and orthogonal ``+attr`` suffix modifiers."""
    parts = [p.strip().lower() for p in (profile or "balanced").split("+") if p.strip()]
    if not parts:
        return "balanced", "", frozenset()
    base = parts[0]
    rings = ""
    attrs: set[str] = set()
    for tag in parts[1:]:
        if tag in valid_ring_tags and tag:
            if rings:
                raise ValueError(f"Duplicate ring suffix choice in {profile!r}")
            rings = tag
        elif tag in valid_attr_tags:
            attrs.add(tag)
        else:
            raise ValueError(f"Unknown gear suffix modifier {tag!r} in {profile!r}")
    if "dex_gloves" in attrs and "int_gloves" in attrs:
        raise ValueError(f"Conflicting glove attribute tags in {profile!r}")
    if "str_gloves" in attrs and ("int_gloves" in attrs or "dex_gloves" in attrs):
        raise ValueError(f"Conflicting glove attribute tags in {profile!r}")
    return base, rings, frozenset(attrs)


def parse_gear_attr_suffix_spec(
    spec_str: str,
    *,
    default_slot: str = "ring1",
) -> list[tuple[str, str]]:
    """Parse a comma-separated ``"<slot>:<str|dex|int|all>"`` attribute suffix spec into ``[(slot, attr), ...]``."""
    out: list[tuple[str, str]] = []
    if not spec_str:
        return out
    for tok in (x.strip().lower() for x in spec_str.split(",") if x.strip()):
        if ":" in tok:
            sl_k, at_k = tok.split(":", 1)
        else:
            sl_k, at_k = default_slot, tok
        if at_k in ("str", "dex", "int", "all"):
            out.append((sl_k, at_k))
    return out


DEFAULT_SLOT_ALIAS_MAP: dict[str, tuple[str, str | None]] = {
    "gloves": ("Gloves1", None),
    "boots": ("Boots1", None),
    "belt": ("Belt1", "Belts"),
    "amulet": ("Amulet1", "Amulets"),
}

DEFAULT_PROTECTED_ATTR_SWAP_SUFFIXES: frozenset[str] = frozenset(
    {
        "of the Remora",
        "of the Locust",
        "of the Parched",
        "of Battle",
        "of Dueling",
        "of Ferocity",
        "of Ruin",
        "of Fury",
        "of Skill",
        "of Ease",
        "of Mastery",
        "of Disaster",
        "of Diversion",
        "of Curvation",
    }
)


def apply_decoupled_gear_attr_suffixes(
    by_slot: MutableMapping[str, Any],
    spec_str: str,
    *,
    tier: str,
    load_mod_table_fn: Callable[[str], Mapping[str, Any]],
    build_rare_fn: Callable[..., Any],
    res_totals_fn: Callable[[], tuple[float, float, float, float]],
    slot_alias: Mapping[str, tuple[str, str | None]] = DEFAULT_SLOT_ALIAS_MAP,
    protected_suffixes: frozenset[str] = DEFAULT_PROTECTED_ATTR_SWAP_SUFFIXES,
    attr_affixes_by_tier: Mapping[str, Mapping[str, tuple[str, tuple[float, ...]]]] = RARE_ATTR_SUFFIX_BY_TIER,
    default_boots_table: str = "Boots_str",
) -> dict[str, tuple[str, tuple[float, ...]]]:
    """Apply non-ring decoupled rare attribute suffixes in-place on ``by_slot`` and return ring requests.

    When a rare slot already has 3 suffixes, replaces the non-protected suffix with the largest resistance
    headroom (preferring existing attribute suffixes first, then the most overcapped resistance).
    """
    ring_attr_reqs: dict[str, tuple[str, tuple[float, ...]]] = {}
    if str(tier).strip().lower() in ("campaign", "early", "mid"):
        return ring_attr_reqs
    parsed = parse_gear_attr_suffix_spec(spec_str)
    if not parsed:
        return ring_attr_reqs

    tier_table = attr_affixes_by_tier[tier]
    for sl_k, at_k in parsed:
        aff_nm, aff_vals = tier_table[at_k]
        if sl_k in ("ring1", "ring2"):
            if at_k != "all":
                ring_attr_reqs[sl_k] = (aff_nm, aff_vals)
            continue
        if sl_k not in slot_alias:
            continue
        slot_name, tbl_cls = slot_alias[sl_k]
        cur = by_slot.get(slot_name)
        if cur is None or cur.rarity != "Rare":
            continue
        if tbl_cls is None:
            if cur.affixes:
                tbl_cls = cur.affixes[0].table
            elif sl_k in ("gloves", "boots"):
                prefix_cls = "Gloves" if sl_k == "gloves" else "Boots"
                bdef = im.BASES.get(cur.base_name)
                if bdef is not None:
                    tags = [
                        t
                        for t, v in (("str", bdef.base_armour), ("dex", bdef.base_evasion), ("int", bdef.base_es))
                        if v > 0
                    ]
                    tbl_cls = (
                        f"{prefix_cls}_{'_'.join(tags)}"
                        if tags
                        else ("Gloves_str" if sl_k == "gloves" else default_boots_table)
                    )
                else:
                    tbl_cls = "Gloves_str" if sl_k == "gloves" else default_boots_table
            else:
                tbl_cls = default_boots_table
        tbl_m = load_mod_table_fn(tbl_cls)
        if aff_nm not in tbl_m:
            continue
        cur_affs = list(cur.affixes)
        if any(a.mod_name == aff_nm for a in cur_affs):
            continue
        cur_sufs = [i for i, a in enumerate(cur_affs) if a.gen == "S"]
        rep_specs = [(a.mod_name, tuple(a.values)) for a in cur_affs]
        if len(cur_sufs) < 3:
            rep_specs.append((aff_nm, aff_vals))
        else:
            rf_n, rc_n, rl_n, rch_n = res_totals_fn()
            drop_idx: int | None = None
            best_drop_score = -1e9
            for idx in cur_sufs:
                af = cur_affs[idx]
                if af.mod_name in protected_suffixes:
                    continue
                fams = set(af.families)
                v0 = float(af.values[0]) if af.values else 0.0
                if fams & {"Strength", "Dexterity", "Intelligence", "AllAttributes"}:
                    sc_d = 1000.0
                elif "FireResistance" in fams:
                    sc_d = rf_n - v0
                elif "ColdResistance" in fams:
                    sc_d = rc_n - v0
                elif "LightningResistance" in fams:
                    sc_d = rl_n - v0
                elif "AllResistances" in fams:
                    sc_d = min(rf_n, rc_n, rl_n) - v0 - 5.0
                elif "ChaosResistance" in fams:
                    sc_d = rch_n - v0 - 10.0
                else:
                    sc_d = 50.0
                if sc_d > best_drop_score:
                    best_drop_score = sc_d
                    drop_idx = idx
            if drop_idx is None:
                continue
            rep_specs[drop_idx] = (aff_nm, aff_vals)
        try:
            by_slot[slot_name] = build_rare_fn(
                cur.slot,
                cur.name,
                cur.base_name,
                tbl_cls,
                rep_specs,
                augments=list(cur.augments),
                quality=cur.quality,
                anoint_name=cur.anoint_name,
                tier=tier,
            )
        except ValueError:
            pass
    return ring_attr_reqs


# ---------------------------------------------------------------------------
# Resistance-Safe Rare Suffix Rebalancing
# ---------------------------------------------------------------------------

DEFAULT_PROTECTED_RES_REBALANCE_AMULETS: frozenset[str] = frozenset(
    {"Portent Amulet", "Lament Amulet", "Absent Amulet"}
)


def rebalance_rare_resists(
    items: Sequence[LiteralItem],
    *,
    tier: str,
    is_ci: bool,
    aggregate_fn: Callable[[list[LiteralItem]], Mapping[str, Any]],
    ele_target: float = 125.0,
    chaos_target: float | None = None,
    protected_base_names: frozenset[str] = DEFAULT_PROTECTED_RES_REBALANCE_AMULETS,
    candidate_slots: tuple[str, ...] = ("Boots1", "Helm1", "BodyArmour1", "Belt1", "Ring2", "Ring1", "Gloves1"),
) -> list[LiteralItem]:
    """Legally rebalance Ele/Chaos res suffixes on remaining Rare slots when uniques/attribute swaps drop res.

    Strictly obeys ``core.roll_policy`` (uses T2 40% Ele / 23% Chaos suffixes and T2 All Elemental Resistances
    ``of the Rainbow`` +16% / ``of Variegation`` +14%) and preserves affix-cap amulet bases.
    """
    out = list(items)
    t_low = str(tier).strip().lower()
    if t_low in ("campaign", "early", "mid"):
        return out
    agg = aggregate_fn(out)
    g = dict(agg["global"])
    eff_chaos_target = (0.0 if is_ci else 75.0) if chaos_target is None else chaos_target
    deficits = {
        "fire_res": max(0.0, ele_target - float(g.get("fire_res", 0.0))),
        "cold_res": max(0.0, ele_target - float(g.get("cold_res", 0.0))),
        "light_res": max(0.0, ele_target - float(g.get("light_res", 0.0))),
        "chaos_res": max(0.0, eff_chaos_target - float(g.get("chaos_res", 0.0))),
    }
    if all(v <= 1e-6 for v in deficits.values()):
        return out

    use_t3_early = False
    ele_val = 33.0 if t_low == "early" else (34.0 if t_low == "mid" else (38.0 if t_low == "late" else 40.0))
    ch_val = 18.0 if t_low == "early" else (18.0 if t_low == "mid" else (22.0 if t_low == "late" else 23.0))
    res_meta = (
        {
            "fire_res": ("of the Volcano", "FireResistance", ele_val, f"+{int(ele_val)}% to Fire Resistance"),
            "cold_res": ("of the Polar Bear", "ColdResistance", ele_val, f"+{int(ele_val)}% to Cold Resistance"),
            "light_res": (
                "of the Maelstrom",
                "LightningResistance",
                ele_val,
                f"+{int(ele_val)}% to Lightning Resistance",
            ),
            "chaos_res": ("of Expulsion", "ChaosResistance", ch_val, f"+{int(ch_val)}% to Chaos Resistance"),
        }
        if use_t3_early
        else {
            "fire_res": ("of Magma", "FireResistance", ele_val, f"+{int(ele_val)}% to Fire Resistance"),
            "cold_res": ("of the Ice", "ColdResistance", ele_val, f"+{int(ele_val)}% to Cold Resistance"),
            "light_res": (
                "of the Lightning",
                "LightningResistance",
                ele_val,
                f"+{int(ele_val)}% to Lightning Resistance",
            ),
            "chaos_res": ("of Exile", "ChaosResistance", ch_val, f"+{int(ch_val)}% to Chaos Resistance"),
        }
    )
    fallback_affix_tier = 3 if use_t3_early else 2
    fallback_affix_lv = 60 if use_t3_early else 72

    def _is_multi_ele_deficit() -> bool:
        return sum(1 for rk in ("fire_res", "cold_res", "light_res") if deficits[rk] > 1e-6) >= 2

    def _ring_mirror_mult(slot_name: str) -> float:
        if slot_name not in ("Ring1", "Ring2"):
            return 1.0
        opp = "Ring2" if slot_name == "Ring1" else "Ring1"
        if any(cand.slot == opp and cand.name == "Kalandra's Touch" for cand in out):
            return 2.0
        return 1.0

    def _clamp_res_val(table_name: str, af_name: str, af_val: float) -> float:
        try:
            tbl_m = im.load_mod_table(table_name)
            entry = tbl_m.get(af_name)
            if entry is not None:
                clamped = rp.clamp_rare_affix_values(entry.get("str", ""), (af_val,), t_low)
                if clamped:
                    return float(clamped[0])
        except (KeyError, ValueError, FileNotFoundError):
            pass
        return af_val

    def _swap_affix_to_all_res(idx: int, ai: int, af_name: str, af_val: float, af_line: str) -> None:
        it_cur = out[idx]
        mirror_mult = _ring_mirror_mult(it_cur.slot)
        affs = list(it_cur.affixes)
        old_af = affs[ai]
        eff_val = _clamp_res_val(old_af.table, af_name, af_val)
        glob = dict(it_cur.computed_global)
        rm_loc: dict[str, float] = {}
        rm_glob: dict[str, float] = {}
        im.parse_mod_line(old_af.text, False, False, rm_loc, rm_glob)
        for k_rm, v_rm in rm_glob.items():
            glob[k_rm] = glob.get(k_rm, 0.0) - v_rm
            if k_rm in g:
                g[k_rm] = float(g.get(k_rm, 0.0)) - v_rm * mirror_mult
        try:
            new_af = im.make_affix(old_af.table, af_name, (eff_val,))
        except (KeyError, ValueError):
            af_text = af_line if eff_val == af_val else f"+{int(eff_val)}% to all Elemental Resistances"
            new_af = im.ValidatedAffix(
                table=old_af.table,
                mod_name=af_name,
                gen="S",
                level=fallback_affix_lv,
                families=("AllResistances",),
                values=(eff_val,),
                text=af_text,
                affix_tier=fallback_affix_tier,
                tags=im.resolve_affix_tags(old_af.table, af_name, af_text, mod_families=("AllResistances",)),
            )
        affs[ai] = new_af
        for rk in ("fire_res", "cold_res", "light_res"):
            glob[rk] = glob.get(rk, 0.0) + eff_val
            g[rk] = float(g.get(rk, 0.0)) + eff_val * mirror_mult
            deficits[rk] = max(0.0, deficits[rk] - eff_val * mirror_mult)
        out[idx] = dataclasses.replace(it_cur, affixes=affs, computed_global=glob)

    # Pass 1: When >=2 elemental resistances are short, use T2 All Elemental Resistances on Amulet/Rings first
    # so we preserve Intelligence/Strength/Dexterity suffixes for tree & gem requirements.
    nirvana_slots = [
        it.slot for it in out if it.rarity == "Rare" and any("mana regeneration" in a.text.lower() for a in it.affixes)
    ]
    can_drop_one_nirvana = len(nirvana_slots) >= 2
    all_res_candidates = (
        (
            ("Amulet1", "of Variegation", 13.0, "+13% to all Elemental Resistances"),
            ("Ring1", "of the Kaleidoscope", 10.0, "+10% to all Elemental Resistances"),
            ("Ring2", "of the Kaleidoscope", 10.0, "+10% to all Elemental Resistances"),
        )
        if use_t3_early
        else (
            (
                "Amulet1",
                "of the Rainbow",
                16.0 if t_low == "chase" else 15.0,
                f"+{16 if t_low == 'chase' else 15}% to all Elemental Resistances",
            ),
            (
                "Ring1",
                "of Variegation",
                14.0 if t_low == "chase" else 13.0,
                f"+{14 if t_low == 'chase' else 13}% to all Elemental Resistances",
            ),
            (
                "Ring2",
                "of Variegation",
                14.0 if t_low == "chase" else 13.0,
                f"+{14 if t_low == 'chase' else 13}% to all Elemental Resistances",
            ),
        )
    )
    for slot_name, ar_name, ar_val, ar_line in all_res_candidates:
        if not _is_multi_ele_deficit():
            break
        idx = next((i for i, it in enumerate(out) if it.slot == slot_name), None)
        if idx is None:
            continue
        it = out[idx]
        if it.rarity != "Rare" or it.base_name in protected_base_names:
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

    # Pass 2: Patch any remaining single-element or Chaos deficit: Pass 2a swaps surplus resistance suffixes FIRST,
    # then Pass 2b falls back to non-core attribute/mana suffixes only if needed.
    for surplus_only in (True, False):
        for slot_name in candidate_slots:
            if all(v <= 1e-6 for v in deficits.values()):
                break
            idx = next((i for i, it in enumerate(out) if it.slot == slot_name), None)
            if idx is None:
                continue
            it = out[idx]
            if it.rarity != "Rare" or it.base_name in protected_base_names:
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
                    mirror_mult = _ring_mirror_mult(it.slot)
                    surplus = float(g.get(cur_res_k, 0.0)) - (
                        eff_chaos_target if cur_res_k == "chaos_res" else ele_target
                    )
                    if surplus < cur_res_v * mirror_mult - 1e-6:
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
                mirror_mult = _ring_mirror_mult(it.slot)
                af_name, af_fam, af_val_raw, af_line = res_meta[pick_k]
                af_val = _clamp_res_val(af.table, af_name, af_val_raw)
                if cur_res_k is not None:
                    glob[cur_res_k] = glob.get(cur_res_k, 0.0) - cur_res_v
                    g[cur_res_k] = float(g.get(cur_res_k, 0.0)) - cur_res_v * mirror_mult
                else:
                    rm_loc = {}
                    rm_glob = {}
                    im.parse_mod_line(af.text, False, False, rm_loc, rm_glob)
                    for k_rm, v_rm in rm_glob.items():
                        glob[k_rm] = glob.get(k_rm, 0.0) - v_rm
                        if k_rm in g:
                            g[k_rm] = float(g.get(k_rm, 0.0)) - v_rm * mirror_mult
                try:
                    new_af = im.make_affix(af.table, af_name, (af_val,))
                except (KeyError, ValueError):
                    res_lbl = {
                        "fire_res": "Fire Resistance",
                        "cold_res": "Cold Resistance",
                        "light_res": "Lightning Resistance",
                        "chaos_res": "Chaos Resistance",
                    }[pick_k]
                    af_text = af_line if af_val == af_val_raw else f"+{int(af_val)}% to {res_lbl}"
                    new_af = im.ValidatedAffix(
                        table=af.table,
                        mod_name=af_name,
                        gen="S",
                        level=fallback_affix_lv,
                        families=(af_fam,),
                        values=(af_val,),
                        text=af_text,
                        affix_tier=fallback_affix_tier,
                        tags=im.resolve_affix_tags(af.table, af_name, af_text, mod_families=(af_fam,)),
                    )
                affs[ai] = new_af
                glob[pick_k] = glob.get(pick_k, 0.0) + af_val
                g[pick_k] = float(g.get(pick_k, 0.0)) + af_val * mirror_mult
                deficits[pick_k] = max(0.0, deficits[pick_k] - af_val * mirror_mult)
                changed = True
            if changed:
                out[idx] = dataclasses.replace(it, affixes=affs, computed_global=glob)
    return out
