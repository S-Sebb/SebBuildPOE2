"""
Unified PoE2 1.0 Build Economy & Market-Cost Valuation Engine.

Provides deterministic, cached pricing for:
  * Rare items (generic campaign/early/mid, mod-combo synergy pricer for late/chase,
    plus desecrated, essence, and Vaal corruption surcharges)
  * Unique items (with corruption surcharge without double-counting)
  * Socketables (Runes, Soul Cores, Idols, Abyssal Eyes, Congealed Mist)
  * Lineage Supports (flagship, pinnacle/boss, standard/global)
  * Jewels (StandardRare, PrismOfBelief, AgainstTheDarkness, HeartOfTheWell, TimeLost, uniques)
  * Amulet Anointments
  * Full build aggregation (`BuildCostBreakdown`) checked against `roll_policy` caps.
"""

from __future__ import annotations

import functools
import json
import math
import re
import statistics
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp

# ===========================================================================
# 1. Public Data Structure
# ===========================================================================


@dataclass(frozen=True)
class BuildCostBreakdown:
    """Itemized Divine Orb valuation of a complete build stage."""

    rares_div: float
    uniques_div: float
    special_mods_div: float
    socketables_div: float
    lineage_div: float
    jewels_div: float
    anoint_div: float
    total_div: float
    budget_cap_div: float | None
    per_slot_cap_div: float | None
    per_slot_div: dict[str, float]
    itemized_notes: tuple[str, ...]
    violations: tuple[str, ...]


# ===========================================================================
# 2. Constants & Regexes
# ===========================================================================

_NUM_RE = re.compile(r"\(\s*\d+(?:\.\d+)?\s*[-–—]\s*\d+(?:\.\d+)?\s*\)|[+-]?\d+(?:\.\d+)?")
_WS_RE = re.compile(r"\s+")
_SLOT_SUFFIX_RE = re.compile(r"\s*\([^)]*\)\s*$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HIGH_VALUE_CORRUPT_RE = re.compile(
    r"(?i)additional\s+socket|level\s+of\s+all|\bspirit\b|maximum\s+.*\bresistance|critical"
)

# Rare affix classification patterns
_SKILL_LEVEL_RE = re.compile(r"(?i)\+\s*\d+\s+to\s+level\s+of\s+all\b|level\s+of\s+all\s+.*\bskills\b")
_SPIRIT_RE = re.compile(r"(?i)\bto\s+spirit\b|\bspirit\b")
_MS_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*%\s+increased\s+movement\s+speed")
_RARITY_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*%\s+increased\s+rarity\s+of\s+items\s+found")
_LOCAL_PHYS_PCT_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*%\s+increased\s+physical\s+damage")
_ACCURACY_RE = re.compile(r"(?i)\baccuracy\s+rating\b")
_CRIT_CHANCE_RE = re.compile(r"(?i)\bcritical\s+hit\s+chance\b")
_CRIT_BONUS_RE = re.compile(r"(?i)\bcritical\s+damage\s+bonus\b")
_ALL_ELE_RES_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*%\s+to\s+all\s+elemental\s+resistances")
_CHARM_SLOT_RE = re.compile(r"(?i)\badditional\s+charm\s+slot\b")
_FLAT_DMG_RE = re.compile(
    r"(?i)\badds\s+\d+(?:\.\d+)?\s+to\s+\d+(?:\.\d+)?\s+(?:physical|fire|cold|lightning|chaos)\s+damage\b"
)
_SPEED_RE = re.compile(r"(?i)\bincreased\s+(?:attack|cast|skill)\s+speed\b")
_LIFE_ES_RE = re.compile(r"(?i)\bmaximum\s+(?:life|energy\s+shield)\b")
_DEF_CORE_RE = re.compile(
    r"(?i)\bmaximum\s+(?:life|energy\s+shield)\b|"
    r"\b(?:armour|evasion(?:\s+rating)?|energy\s+shield)\b"
)
_CHAOS_RES_RE = re.compile(r"(?i)\bto\s+chaos\s+resistance\b")
_MANA_REGEN_RE = re.compile(r"(?i)\bmana\s+regeneration\b")
_LEECH_RE = re.compile(r"(?i)\bleech(?:es)?\b.*\bas\s+(?:life|mana)\b")
_ALL_ATTR_RE = re.compile(r"(?i)\bto\s+all\s+attributes\b")
_BLOCK_RE = re.compile(r"(?i)\bblock\s+chance\b")
_GEM_QUAL_AOE_RE = re.compile(r"(?i)\bquality\s+of\s+.*\bgems\b|\barea\s+of\s+effect\b")
_SINGLE_ELE_RES_RE = re.compile(r"(?i)\bto\s+(?:fire|cold|lightning)\s+resistance\b")
_SINGLE_ATTR_RE = re.compile(
    r"(?i)\bto\s+(?:strength|dexterity|intelligence)(?:\s+and\s+(?:strength|dexterity|intelligence))?\b"
)
_STANDARD_HINT_RE = re.compile(
    r"(?i)\blife\s+regeneration\b|\bstun\s+threshold\b|\blight\s+radius\b|"
    r"\breduced\s+attribute\s+requirements\b|\bmana\s+per\s+enemy\s+killed\b|\bthorns\b"
)

_PREMIUM_PTS: dict[int, float] = {1: 2.6, 2: 1.5, 3: 0.75}
_CORE_PTS: dict[int, float] = {1: 1.5, 2: 0.85, 3: 0.40}
_STANDARD_PTS: dict[int, float] = {1: 0.55, 2: 0.30, 3: 0.14}
_SYNERGY_MULT: dict[int, float] = {0: 1.0, 1: 1.0, 2: 1.25, 3: 1.75, 4: 2.75, 5: 4.6, 6: 7.5}
_T1_MULT: dict[int, float] = {0: 1.0, 1: 1.85, 2: 3.4}

_ITEM_CLASS_TO_WEIGHT_KEYS: dict[str, tuple[str, ...]] = {
    "Body Armours": ("body_armour", "armour"),
    "Helmets": ("helmet", "armour"),
    "Gloves": ("gloves", "armour"),
    "Boots": ("boots", "armour"),
    "Shields": ("shield", "armour"),
    "Tower Shields": ("shield", "armour"),
    "Targes": ("shield", "armour"),
    "Crest Shields": ("shield", "armour"),
    "Bucklers": ("buckler", "shield", "armour"),
    "Foci": ("focus", "armour"),
    "Amulets": ("amulet",),
    "Rings": ("ring",),
    "Belts": ("belt",),
    "Quivers": ("quiver",),
    "Bows": ("bow", "two_hand_weapon", "weapon"),
    "Crossbows": ("crossbow", "two_hand_weapon", "weapon"),
    "Quarterstaves": ("warstaff", "two_hand_weapon", "weapon"),
    "Staves": ("staff", "two_hand_weapon", "weapon"),
    "Wands": ("wand", "one_hand_weapon", "weapon"),
    "Sceptres": ("sceptre", "one_hand_weapon", "weapon"),
    "Daggers": ("dagger", "one_hand_weapon", "weapon"),
    "Claws": ("claw", "one_hand_weapon", "weapon"),
    "Flails": ("flail", "one_hand_weapon", "weapon"),
    "Spears": ("spear", "one_hand_weapon", "weapon"),
    "Talismans": ("talisman", "two_hand_weapon", "weapon"),
    "One Hand Swords": ("sword", "one_hand_weapon", "weapon"),
    "Two Hand Swords": ("sword", "two_hand_weapon", "weapon"),
    "One Hand Axes": ("axe", "one_hand_weapon", "weapon"),
    "Two Hand Axes": ("axe", "two_hand_weapon", "weapon"),
    "One Hand Maces": ("mace", "one_hand_weapon", "weapon"),
    "Two Hand Maces": ("mace", "two_hand_weapon", "weapon"),
    "Jewels": ("jewel",),
}

_FLASK_CHARM_CLASSES: frozenset[str] = frozenset({"Life Flasks", "Mana Flasks", "Utility Flasks", "Charms", "Flasks"})

_HIGH_SOUL_CORES: frozenset[str] = frozenset(
    {
        "soul core of citaqualotl",
        "soul core of tacati",
        "soul core of jiquani",
        "soul core of ticaba",
        "soul core of zalatl",
    }
)

_FLAGSHIP_LINEAGE_RAW: tuple[str, ...] = (
    "Rakiata's Flow",
    "Atalui's Bloodletting",
    "Dialla's Desire",
    "Uhtred's Augury",
    "Uhtred's Exodus",
    "Uhtred's Omen",
    "Uhtred's Constellation",
    "Uhtred's Rite",
    "Zarokh's Refrain",
    "Zarokh's Revolt",
    "Atziri's Allure",
    "Atziri's Impatience",
    "Atziri's Communion",
    "Arbiter's Ignition",
    "Vilenta's Propulsion",
)

_BOSS_DROP_SOURCES: tuple[str, ...] = (
    "xesht",
    "olroth",
    "king in the mists",
    "simulacrum",
    "atziri",
    "arbiter",
    "zarokh",
    "breach",
)

_CHASE_ANOINT_NAMES: frozenset[str] = frozenset(
    {
        "whisper of doom",
        "whispers of doom",
        "charisma",
        "sovereignty",
        "overcharge",
        "pure power",
        "heartseeker",
        "throatseeker",
        "fatal blade",
        "assassination",
        "wild storm",
        "tempestuous",
        "crushing verdict",
        "titanic",
        "jack of all trades",
    }
)


# ===========================================================================
# 3. Text Normalization & Tier Helpers
# ===========================================================================


_FAST_TIERS: dict[str, str] = {
    "campaign": "campaign",
    "early": "early",
    "mid": "mid",
    "late": "late",
    "chase": "chase",
}
_NO_LINEAGE_TIERS: frozenset[str] = frozenset({"campaign", "early"})


def _normalize_tier(tier: str | None) -> str:
    if isinstance(tier, str):
        fast = _FAST_TIERS.get(tier)
        if fast is not None:
            return fast
    t = str(tier or "mid").strip().lower()
    fast = _FAST_TIERS.get(t)
    if fast is not None:
        return fast
    if t in {"act1", "act2", "act3", "act4", "act5", "act6"} or t.startswith("act"):
        return "campaign"
    return "mid"


@functools.lru_cache(maxsize=4096)
def _fold_name(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _WS_RE.sub(" ", ascii_only.replace("\u2019", "'").replace("\u2018", "'")).strip().lower()


def _normalize_mod_line(line: str) -> str:
    clean = _HTML_TAG_RE.sub("", line or "")
    clean = clean.replace("\u2014", "-").replace("\u2013", "-")
    clean = _NUM_RE.sub("#", clean)
    clean = clean.replace("+", "").strip().lower()
    return _WS_RE.sub(" ", clean)


def _normalize_augment_name(name: str) -> str:
    return _fold_name(_SLOT_SUFFIX_RE.sub("", name or ""))


@functools.lru_cache(maxsize=2048)
def _item_class_for_key(base_name: str, slot: str) -> str:
    bdef = im.BASES.get(base_name)
    if bdef is not None:
        return bdef.item_class
    s = slot.strip()
    if s.startswith(("Weapon", "MainHand", "OffHand")):
        return "One Hand Swords"
    if s.startswith("Body"):
        return "Body Armours"
    if s.startswith("Helm"):
        return "Helmets"
    if s.startswith("Glove"):
        return "Gloves"
    if s.startswith("Boot"):
        return "Boots"
    if s.startswith("Amulet"):
        return "Amulets"
    if s.startswith("Ring"):
        return "Rings"
    if s.startswith("Belt"):
        return "Belts"
    if s.startswith("Quiver"):
        return "Quivers"
    if s.startswith(("LifeFlask", "ManaFlask", "Flask")):
        return "Life Flasks"
    if s.startswith("Charm"):
        return "Charms"
    if s.startswith(("Jewel", "Socket")):
        return "Jewels"
    return ""


def _item_class_for(item: im.LiteralItem) -> str:
    return _item_class_for_key(item.base_name, item.slot or "")


def _weight_keys_for_item_class(item_class: str) -> tuple[str, ...]:
    if item_class in _ITEM_CLASS_TO_WEIGHT_KEYS:
        return _ITEM_CLASS_TO_WEIGHT_KEYS[item_class]
    ic = (item_class or "").strip().lower().replace(" ", "_")
    if ic in {
        "body_armour",
        "helmet",
        "gloves",
        "boots",
        "shield",
        "buckler",
        "focus",
        "amulet",
        "ring",
        "belt",
        "quiver",
        "bow",
        "crossbow",
        "warstaff",
        "staff",
        "wand",
        "sceptre",
        "dagger",
        "claw",
        "flail",
        "spear",
        "talisman",
        "sword",
        "axe",
        "mace",
        "one_hand_weapon",
        "two_hand_weapon",
        "weapon",
        "armour",
        "jewel",
    }:
        return (ic,)
    return ()


# ===========================================================================
# 4. Cached Data Loaders (Priority-1 Datamine JSONs)
# ===========================================================================

_FLAGSHIP_LINEAGE: frozenset[str] = frozenset(_fold_name(n) for n in _FLAGSHIP_LINEAGE_RAW)


@functools.lru_cache(maxsize=1)
def load_market_snapshot() -> dict[str, Any]:
    """Load the live PoE2 1.0 market snapshot JSON if present; fail loudly on corrupt JSON."""
    path = _P.POE2DB_DIR / "market_snapshot_1.0.json"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def clear_caches() -> None:
    """Clear all memoized economy/snapshot loaders (for tests or snapshot refreshes)."""
    for fn in (
        _fold_name,
        _item_class_for_key,
        load_market_snapshot,
        _load_market_lineage_prices,
        _load_market_socketable_prices,
        _load_market_essence_prices,
        _load_market_desecrated_anchors,
        _load_market_unique_prices,
        _load_market_unique_jewel_prices,
        _load_market_anoint_prices,
        _load_node_id_to_name,
        _load_corrupted_implicits,
        _load_unique_prices,
        _load_augment_types,
        _load_lineage_prices,
        _load_drop_chance_lookup,
        _corrupted_item_cost_cached,
        _rare_item_cost_cached,
        _unique_item_cost_cached,
        _single_augment_cost,
        _augments_tuple_cost_cached,
        _single_lineage_cost,
        _lineage_tuple_cost_cached,
        _jewel_cost_cached,
        _typed_jewel_cost_cached,
        estimate_anoint_cost_div,
    ):
        if hasattr(fn, "cache_clear"):
            fn.cache_clear()


MARKET_SNAPSHOT_DATE: str = str(load_market_snapshot().get("snapshot_date") or "")


def _is_valid_pos_price(p: Any) -> bool:
    return isinstance(p, (int, float)) and not isinstance(p, bool) and math.isfinite(float(p)) and float(p) > 0.0


@functools.lru_cache(maxsize=1)
def _load_market_lineage_prices() -> dict[str, float]:
    snap = load_market_snapshot()
    raw = snap.get("lineage_supports") or {}
    out: dict[str, float] = {}
    if isinstance(raw, Mapping):
        for name, info in raw.items():
            if not isinstance(info, Mapping):
                continue
            p = info.get("price_div")
            if _is_valid_pos_price(p):
                fk = _fold_name(str(name))
                out[fk] = float(p)
                if fk.endswith(" support"):
                    out[fk[: -len(" support")].strip()] = float(p)
    return out


@functools.lru_cache(maxsize=1)
def _load_market_socketable_prices() -> dict[str, float]:
    snap = load_market_snapshot()
    out: dict[str, float] = {}
    for cat in ("runes", "soul_cores", "idols", "abyss"):
        raw = snap.get(cat) or {}
        if not isinstance(raw, Mapping):
            continue
        for name, info in raw.items():
            if not isinstance(info, Mapping):
                continue
            p = info.get("price_div")
            if _is_valid_pos_price(p):
                out[_fold_name(str(name))] = float(p)
    return out


_SPECIAL_CORRUPT_ESSENCES: frozenset[str] = frozenset(
    {
        "bloodbound essence",
        "essence of delirium",
        "essence of horror",
        "essence of hysteria",
        "essence of insanity",
        "essence of the abyss",
    }
)


@functools.lru_cache(maxsize=1)
def _load_market_essence_prices() -> tuple[dict[str, float], dict[str, float]]:
    snap = load_market_snapshot()
    raw = snap.get("essences") or {}
    exact: dict[str, float] = {}
    by_tier: dict[str, list[float]] = {
        "lesser": [],
        "regular": [],
        "greater": [],
        "perfect": [],
        "corrupt": [],
    }
    if isinstance(raw, Mapping):
        for name, info in raw.items():
            if not isinstance(info, Mapping):
                continue
            p = info.get("price_div")
            if not _is_valid_pos_price(p):
                continue
            fp = float(p)
            fk = _fold_name(str(name))
            exact[fk] = fp
            if fk.startswith("lesser "):
                by_tier["lesser"].append(fp)
            elif fk.startswith("greater "):
                by_tier["greater"].append(fp)
            elif fk.startswith("perfect "):
                by_tier["perfect"].append(fp)
            elif fk in _SPECIAL_CORRUPT_ESSENCES or "corrupt" in fk:
                by_tier["corrupt"].append(fp)
            elif fk.startswith("essence of "):
                by_tier["regular"].append(fp)
    medians = {t: float(statistics.median(vals)) for t, vals in by_tier.items() if vals}
    return exact, medians


@functools.lru_cache(maxsize=1)
def _load_market_desecrated_anchors() -> tuple[float, float]:
    """
    Derive (core_surcharge, premium_surcharge) in Div from live Abyss bones & Omen.

    Formula:
      * preserved_median = median(Preserved Jawbone, Preserved Collarbone, Preserved Rib)
      * ancient_median   = median(Ancient Jawbone, Ancient Collarbone, Ancient Rib)
      * omen_echoes      = Omen of Abyssal Echoes (from snapshot["omens"])
      * core_surcharge   = clamp(preserved_median + 0.5 * ancient_median, 1.0, 2.5)
      * premium_surcharge = clamp(ancient_median + omen_echoes, 3.5, 6.5)
    Falls back to (1.5, 3.5) when live data is absent.
    """
    snap = load_market_snapshot()
    abyss = snap.get("abyss") or {}
    omens = snap.get("omens") or {}
    if not isinstance(abyss, Mapping) or not abyss:
        return (1.5, 3.5)

    def _get_price(tbl: Mapping[str, Any], key: str) -> float | None:
        info = tbl.get(key)
        if isinstance(info, Mapping):
            p = info.get("price_div")
            if _is_valid_pos_price(p):
                return float(p)
        return None

    preserved = [
        p
        for name in ("Preserved Jawbone", "Preserved Collarbone", "Preserved Rib")
        if (p := _get_price(abyss, name)) is not None
    ]
    ancient = [
        p
        for name in ("Ancient Jawbone", "Ancient Collarbone", "Ancient Rib")
        if (p := _get_price(abyss, name)) is not None
    ]
    if not preserved and not ancient:
        return (1.5, 3.5)

    preserved_med = float(statistics.median(preserved)) if preserved else 0.05
    ancient_med = float(statistics.median(ancient)) if ancient else 2.0
    omen_echoes = (_get_price(omens, "Omen of Abyssal Echoes") if isinstance(omens, Mapping) else None) or 2.0

    core = max(1.0, min(2.5, preserved_med + 0.5 * ancient_med))
    premium = max(3.5, min(6.5, ancient_med + omen_echoes))
    return (round(core, 4), round(premium, 4))


@functools.lru_cache(maxsize=1)
def _load_market_unique_prices() -> dict[str, float]:
    snap = load_market_snapshot()
    raw = snap.get("uniques") or {}
    out: dict[str, float] = {}
    if isinstance(raw, Mapping):
        for name, info in raw.items():
            if isinstance(info, Mapping):
                p = info.get("price_div")
                if _is_valid_pos_price(p):
                    out[_fold_name(str(name))] = float(p)
    return out


@functools.lru_cache(maxsize=1)
def _load_market_unique_jewel_prices() -> dict[str, float]:
    snap = load_market_snapshot()
    out: dict[str, float] = {}
    raw = snap.get("unique_jewels") or {}
    if isinstance(raw, Mapping):
        for name, info in raw.items():
            if isinstance(info, Mapping):
                p = info.get("price_div")
                if _is_valid_pos_price(p):
                    out[_fold_name(str(name))] = float(p)
    return out


@functools.lru_cache(maxsize=1)
def _load_market_anoint_prices() -> dict[str, float]:
    snap = load_market_snapshot()
    raw = snap.get("anoint_recipes_div") or {}
    out: dict[str, float] = {}
    if isinstance(raw, Mapping):
        for name, p in raw.items():
            if _is_valid_pos_price(p):
                out[_fold_name(str(name))] = float(p)
    return out


@functools.lru_cache(maxsize=1)
def _load_node_id_to_name() -> dict[str, str]:
    """Load passive tree `node_id -> node_name` mapping for resolving anoint_node IDs."""
    from sebbuild_poe2.core import tree_graph

    raw = tree_graph.load_raw_tree()
    nodes = raw.get("nodes") or {}
    if not isinstance(nodes, Mapping):
        return {}
    out: dict[str, str] = {}
    for nid, nd in nodes.items():
        if isinstance(nd, Mapping):
            name = nd.get("name")
            if name:
                out[str(nid)] = str(name)
    return out


@functools.lru_cache(maxsize=1)
def _load_corrupted_implicits() -> tuple[dict[str, Any], ...]:
    path = _P.POE2DB_DIR / "special_mods_1.0.json"
    if not path.exists():
        return ()
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    entries = raw.get("corrupted_implicits", ())
    out: list[dict[str, Any]] = []
    for e in entries:
        wkeys = tuple(str(k).strip().lower() for k in (e.get("weight_key") or ()))
        wvals = tuple(float(v) for v in (e.get("weight_val") or ()))
        norm_lines = frozenset(_normalize_mod_line(ln) for ln in (e.get("lines") or ()) if ln)
        out.append({"weight_key": wkeys, "weight_val": wvals, "norm_lines": norm_lines})
    return tuple(out)


@functools.lru_cache(maxsize=1)
def _load_unique_prices() -> dict[str, float]:
    prices: dict[str, float] = {}
    sv_path = _P.SPECIAL_VARIANT_MARKET_SNAPSHOT_JSON
    if sv_path.exists():
        with sv_path.open(encoding="utf-8") as f:
            sv = json.load(f)
        base_uniques = sv.get("base_uniques") or {}
        if isinstance(base_uniques, Mapping):
            for name, info in base_uniques.items():
                if isinstance(info, Mapping):
                    p = info.get("price_div")
                elif isinstance(info, (int, float)):
                    p = info
                else:
                    p = None
                if _is_valid_pos_price(p):
                    prices[_fold_name(str(name))] = float(p)
        elif isinstance(base_uniques, Sequence):
            for info in base_uniques:
                if isinstance(info, Mapping) and info.get("name"):
                    p = info.get("price_div")
                    if _is_valid_pos_price(p):
                        prices[_fold_name(str(info["name"]))] = float(p)

    uq_path = _P.POE2DB_DIR / "uniques_1.0.json"
    if uq_path.exists():
        with uq_path.open(encoding="utf-8") as f:
            uq = json.load(f)
        uniques = uq.get("uniques") or {}
        if isinstance(uniques, Mapping):
            for name, info in uniques.items():
                if isinstance(info, Mapping):
                    p = info.get("market_price_div")
                    if _is_valid_pos_price(p):
                        prices[_fold_name(str(name))] = float(p)
        elif isinstance(uniques, Sequence):
            for info in uniques:
                if isinstance(info, Mapping) and info.get("name"):
                    p = info.get("market_price_div")
                    if _is_valid_pos_price(p):
                        prices[_fold_name(str(info["name"]))] = float(p)
    return prices


@functools.lru_cache(maxsize=1)
def _load_augment_types() -> dict[str, str]:
    path = _P.POE2DB_DIR / "augments_1.0.json"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    out: dict[str, str] = {}
    for name, entry in (raw.get("augments") or {}).items():
        if not isinstance(entry, Mapping):
            continue
        aug_type = ""
        for slot_info in (entry.get("slots") or {}).values():
            if isinstance(slot_info, Mapping) and slot_info.get("type"):
                aug_type = str(slot_info["type"])
                break
        if aug_type:
            out[_normalize_augment_name(str(name))] = aug_type
    return out


@functools.lru_cache(maxsize=1)
def _load_lineage_prices() -> dict[str, tuple[bool, bool]]:
    """Map folded lineage support name -> (is_flagship, is_boss_drop)."""
    path = _P.POE2DB_DIR / "lineage_supports_1.0.json"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    out: dict[str, tuple[bool, bool]] = {}
    lss = raw.get("lineage_supports") or {}
    items_iter = lss.items() if isinstance(lss, Mapping) else ((str(e.get("name_en", "")), e) for e in lss)
    for key, info in items_iter:
        if not isinstance(info, Mapping):
            continue
        folded_key = _fold_name(str(key))
        folded_en = _fold_name(str(info.get("name_en") or key))
        drop_src = str(info.get("drop_source") or "").lower()
        is_flagship = folded_key in _FLAGSHIP_LINEAGE or folded_en in _FLAGSHIP_LINEAGE
        is_boss = any(tok in drop_src for tok in _BOSS_DROP_SOURCES)
        out[folded_key] = (is_flagship, is_boss)
        if folded_en:
            out[folded_en] = (is_flagship, is_boss)
        # Also allow optional " support" suffix lookup
        if folded_en.endswith(" support"):
            out[folded_en[: -len(" support")].strip()] = (is_flagship, is_boss)
    return out


@functools.lru_cache(maxsize=1)
def _load_drop_chance_lookup() -> tuple[dict[tuple[str, str], float], dict[str, bool]]:
    """
    Load real DropChance values from `data/poe2db_1.0/mods_json/*.json`.

    CRITICAL: 42 of 61 tables contain placeholder `DropChance == 1` or missing.
    A table is marked `is_real_table[table_stem] = True` ONLY when `max(DropChance) > 10`.
    """
    lookup: dict[tuple[str, str], float] = {}
    is_real_table: dict[str, bool] = {}
    if not _P.MODS_DIR.exists():
        return lookup, is_real_table
    for path in sorted(_P.MODS_DIR.glob("*.json")):
        table_stem = path.stem
        try:
            with path.open(encoding="utf-8") as f:
                rows = json.load(f)
        except FileNotFoundError:
            continue
        if not isinstance(rows, list):
            continue
        parsed_rows: list[tuple[str, float]] = []
        max_dc = 0.0
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            dc_raw = row.get("DropChance")
            dc: float | None = None
            if isinstance(dc_raw, (int, float)):
                dc = float(dc_raw)
            elif isinstance(dc_raw, str):
                s = dc_raw.strip()
                if s.replace(".", "", 1).isdigit():
                    dc = float(s)
            if dc is not None and dc > max_dc:
                max_dc = dc
            name = str(row.get("Name") or "").strip().lower()
            if name and dc is not None:
                parsed_rows.append((name, dc))
        real = max_dc > 10.0
        is_real_table[table_stem] = real
        is_real_table[table_stem.lower()] = real
        if real:
            for name, dc in parsed_rows:
                key = (table_stem.lower(), name)
                if key not in lookup or dc < lookup[key]:
                    lookup[key] = dc
    return lookup, is_real_table


def _get_real_drop_chance(table: str, mod_name: str) -> float | None:
    if not table or not mod_name:
        return None
    lookup, is_real = _load_drop_chance_lookup()
    tkey = table[:-5].lower() if table.lower().endswith(".json") else table.lower()
    if not is_real.get(tkey, False):
        return None
    return lookup.get((tkey, mod_name.strip().lower()))


# ===========================================================================
# 5. Vaal Corruption Pricing
# ===========================================================================


@functools.lru_cache(maxsize=4096)
def _corrupted_item_cost_cached(
    base_price_div: float,
    item_class: str,
    lines: tuple[str, ...],
) -> tuple[float, float]:
    base = max(0.0, float(base_price_div))
    if not lines:
        return (round(base, 4), 0.0)

    wkeys = set(_weight_keys_for_item_class(item_class))
    implicits = _load_corrupted_implicits()
    norm_inputs = {_normalize_mod_line(ln) for ln in lines}

    pool_weight_sum = 0.0
    pool_entry_count = 0
    target_weight = 0.0
    matched_target = False

    for entry in implicits:
        ekeys = entry["weight_key"]
        evals = entry["weight_val"]
        entry_w = 0.0
        in_pool = False
        for k, v in zip(ekeys, evals, strict=False):
            if k in wkeys and v > 0.0:
                entry_w = max(entry_w, v)
                in_pool = True
        if in_pool:
            pool_weight_sum += entry_w
            pool_entry_count += 1
            if entry["norm_lines"] & norm_inputs:
                target_weight = max(target_weight, entry_w)
                matched_target = True

    if not wkeys or pool_weight_sum <= 0.0 or not matched_target or target_weight <= 0.0:
        corrupt_mult = 1.45
    else:
        expected_odds = max(4.0, 4.0 * (pool_weight_sum / target_weight))
        corrupt_mult = max(1.35, min(2.0, 1.2 + 0.01 * expected_odds))
    if any(_HIGH_VALUE_CORRUPT_RE.search(ln) for ln in lines):
        corrupt_mult = min(2.4, corrupt_mult * 1.2)
        min_floor = 2.0
    else:
        min_floor = 1.5

    total = max(base * corrupt_mult, base + min_floor)
    return (round(total, 4), round(total - base, 4))


def estimate_corrupted_item_cost_div(
    base_price_div: float,
    item_class: str,
    corrupted_implicit_lines: Sequence[str],
) -> tuple[float, float]:
    """Return `(total_corrupted_price_div, added_corruption_cost_div)`."""
    if isinstance(base_price_div, bool) or not isinstance(base_price_div, (int, float)):
        return (0.0, 0.0)
    bp = float(base_price_div)
    if not math.isfinite(bp):
        return (0.0, 0.0)
    bp = max(0.0, bp)
    clean_lines = tuple(str(ln).strip() for ln in (corrupted_implicit_lines or ()) if str(ln).strip())
    if not clean_lines:
        return (round(bp, 4), 0.0)
    return _corrupted_item_cost_cached(round(bp, 6), str(item_class or ""), clean_lines)


# ===========================================================================
# 6. Rare Item Pricing (Generic + Mod-Combo Synergy Pricer)
# ===========================================================================


def _regex_sum(pattern: re.Pattern[str], text: str) -> float:
    return sum(float(m.group(1)) for m in pattern.finditer(text))


def _classify_rare_affix(
    text: str,
    table: str,
    mod_name: str,
    is_weapon: bool,
) -> tuple[str, bool]:
    """
    Classify a single rare affix into `("premium" | "core" | "standard", is_local_weapon_dps)`.
    """
    flat_text = " ".join(ln.strip() for ln in (text or "").splitlines() if ln.strip())
    low = flat_text.lower()

    is_skill = bool(_SKILL_LEVEL_RE.search(flat_text))
    is_spirit = bool(_SPIRIT_RE.search(flat_text))
    has_local_phys_pct = bool(_LOCAL_PHYS_PCT_RE.search(flat_text))
    has_acc = bool(_ACCURACY_RE.search(flat_text))
    has_crit_chance = bool(_CRIT_CHANCE_RE.search(flat_text))
    has_crit_bonus = bool(_CRIT_BONUS_RE.search(flat_text))
    has_flat_dmg = bool(_FLAT_DMG_RE.search(flat_text))
    has_speed = bool(_SPEED_RE.search(flat_text))

    is_local_dps = is_weapon and (has_local_phys_pct or has_flat_dmg or has_speed or has_crit_chance or is_skill)

    # Premium checks (sum across all lines so stacked multi-line mods aren't stopped at the first match)
    if is_skill or is_spirit or _CHARM_SLOT_RE.search(flat_text):
        return ("premium", is_local_dps)

    if _regex_sum(_MS_RE, flat_text) >= 25.0:
        return ("premium", is_local_dps)

    if _regex_sum(_RARITY_RE, flat_text) >= 18.0:
        return ("premium", is_local_dps)

    if is_weapon:
        if has_local_phys_pct and has_acc:
            return ("premium", True)
        if has_local_phys_pct and _regex_sum(_LOCAL_PHYS_PCT_RE, flat_text) >= 130.0:
            return ("premium", True)
        if has_crit_chance:
            return ("premium", True)

    if _regex_sum(_ALL_ELE_RES_RE, flat_text) >= 12.0:
        return ("premium", is_local_dps)

    # Real DropChance <= 200 scarcity signal (ONLY on tables with max_dc > 10!)
    dc = _get_real_drop_chance(table, mod_name)
    if dc is not None and dc <= 200.0:
        return ("premium", is_local_dps)

    # Core checks
    if (
        has_flat_dmg
        or has_speed
        or has_crit_bonus
        or has_crit_chance
        or has_acc
        or has_local_phys_pct
        or _DEF_CORE_RE.search(flat_text)
        or _CHAOS_RES_RE.search(flat_text)
        or _MANA_REGEN_RE.search(flat_text)
        or _LEECH_RE.search(flat_text)
        or _ALL_ATTR_RE.search(flat_text)
        or _BLOCK_RE.search(flat_text)
        or _GEM_QUAL_AOE_RE.search(flat_text)
    ):
        return ("core", is_local_dps)

    if _SINGLE_ELE_RES_RE.search(flat_text) or _SINGLE_ATTR_RE.search(flat_text) or _STANDARD_HINT_RE.search(low):
        return ("standard", False)

    return ("standard", False)


def _essence_tier_cost(mod_name: str, level: int, tier: str) -> tuple[float, bool]:
    """Return `(essence_price_div, is_high_tier_for_preservation_overhead)`."""
    low = _fold_name(mod_name or "")
    exact, medians = _load_market_essence_prices()
    is_high = False
    if "corrupt" in low or low in _SPECIAL_CORRUPT_ESSENCES:
        tier_key = "corrupt"
        is_high = True
    elif "perfect" in low:
        tier_key = "perfect"
        is_high = True
    elif "greater" in low:
        tier_key = "greater"
        is_high = True
    elif "lesser" in low:
        tier_key = "lesser"
    elif "regular" in low or low.startswith("essence of "):
        tier_key = "regular"
    else:
        tier_key = "perfect" if (tier == "chase" or level >= 75) else ("greater" if level >= 55 else "regular")
        is_high = tier_key in ("perfect", "greater")

    if low and low in exact:
        return (exact[low], is_high)
    if tier_key in medians:
        return (medians[tier_key], is_high)

    # Fallback when live snapshot is absent
    fallback = {
        "corrupt": 4.5,
        "perfect": 2.5,
        "greater": 0.75,
        "lesser": 0.05,
        "regular": 0.15,
    }
    return (fallback[tier_key], is_high)


def _affix_pts(bucket: str, affix_tier: int) -> float:
    at = int(affix_tier)
    if bucket == "premium":
        return _PREMIUM_PTS.get(at, 0.35)
    if bucket == "core":
        return _CORE_PTS.get(at, 0.18)
    return _STANDARD_PTS.get(at, 0.06)


@functools.lru_cache(maxsize=4096)
def _rare_item_cost_cached(
    tier: str,
    slot: str,
    rarity: str,
    item_class: str,
    is_corrupted: bool,
    corrupted_lines: tuple[str, ...],
    affixes_fp: tuple[tuple[str, str, int, int, str, bool, bool], ...],
) -> tuple[float, float]:
    if tier == "campaign" or rarity == "Normal":
        return (0.0, 0.0)

    is_flask_or_charm = item_class in _FLASK_CHARM_CLASSES or slot.startswith(
        ("LifeFlask", "ManaFlask", "Charm", "Flask")
    )
    if is_flask_or_charm and rarity == "Magic":
        n_fc = len(affixes_fp)
        if n_fc == 0:
            val = 0.0
        elif n_fc == 1:
            val = {"early": 0.005, "mid": 0.015, "late": 0.05, "chase": 0.125}[tier]
        else:
            val = {"early": 0.01, "mid": 0.03, "late": 0.10, "chase": 0.25}[tier]
        return (val, 0.0)

    is_weapon = item_class in im.WEAPON_CLASSES
    is_amulet = item_class == "Amulets" or slot.startswith("Amulet")
    is_boots = item_class == "Boots" or slot.startswith("Boot")

    # Special-mod surcharges apply in all non-campaign tiers
    des_core, des_prem = _load_market_desecrated_anchors()
    has_live_ess = bool(_load_market_essence_prices()[1])
    pres_overhead = 0.35 if has_live_ess else 1.0
    des_cost = 0.0
    ess_cost = 0.0
    has_high_ess = False
    total_syn_incl_special = 0

    if tier in {"early", "mid"}:
        n_aff = 0
        n_t2 = 0
        for table, mod_name, affix_tier, level, text, is_des, is_ess in affixes_fp:
            bucket, _ = _classify_rare_affix(text, table, mod_name, is_weapon)
            if bucket in {"premium", "core"}:
                total_syn_incl_special += 1
            if is_des:
                des_cost += des_prem if bucket == "premium" else des_core
            if is_ess:
                ec, is_hi = _essence_tier_cost(mod_name, level, tier)
                ess_cost += ec
                if is_hi:
                    has_high_ess = True
            if not is_des and not is_ess:
                n_aff += 1
                if affix_tier <= 2:
                    n_t2 += 1
        if tier == "early":
            base_natural = 0.02 + 0.015 * n_aff + 0.025 * n_t2
        else:
            base_natural = 0.04 + 0.025 * n_aff + 0.04 * n_t2
        if ess_cost > 0.0 and has_high_ess and total_syn_incl_special >= 4:
            ess_cost += pres_overhead
    else:
        # Late / Chase mod-combo synergy pricer.
        # Intentionally includes Desecrated and Essence affixes alongside natural mods in synergy,
        # T1, and archetype combo multipliers on top of their crafting surcharge (see v19 tests).
        base_pts_sum = 0.0
        n_syn_all = 0
        n_t1_all = 0
        local_dps_count = 0
        has_amu_skills = False
        has_amu_partner = False
        has_boots_ms = False
        has_boots_life_es = False
        has_boots_rarity = False
        n_core_all = 0

        for table, mod_name, affix_tier, level, text, is_des, is_ess in affixes_fp:
            bucket, is_local_dps = _classify_rare_affix(text, table, mod_name, is_weapon)
            if bucket in {"premium", "core"}:
                total_syn_incl_special += 1

            if is_des:
                des_cost += des_prem if bucket == "premium" else des_core
            if is_ess:
                ec, is_hi = _essence_tier_cost(mod_name, level, tier)
                ess_cost += ec
                if is_hi:
                    has_high_ess = True

            base_pts_sum += _affix_pts(bucket, affix_tier)
            if bucket in {"premium", "core"}:
                n_syn_all += 1
            if bucket == "core":
                n_core_all += 1
            if affix_tier <= 1:
                n_t1_all += 1
            if is_local_dps:
                local_dps_count += 1

            if is_amulet:
                if _SKILL_LEVEL_RE.search(text):
                    has_amu_skills = True
                if (
                    _SPIRIT_RE.search(text)
                    or _CRIT_CHANCE_RE.search(text)
                    or _CRIT_BONUS_RE.search(text)
                    or _regex_sum(_RARITY_RE, text) >= 18.0
                ):
                    has_amu_partner = True

            if is_boots:
                if _regex_sum(_MS_RE, text) >= 25.0:
                    has_boots_ms = True
                if _LIFE_ES_RE.search(text):
                    has_boots_life_es = True
                if _regex_sum(_RARITY_RE, text) >= 18.0:
                    has_boots_rarity = True

        if ess_cost > 0.0 and has_high_ess and total_syn_incl_special >= 4:
            ess_cost += pres_overhead

        syn_mult = _SYNERGY_MULT.get(min(6, n_syn_all), 7.5)
        archetype_mult = 1.0
        if is_weapon:
            if local_dps_count >= 4:
                archetype_mult = 1.85
            elif local_dps_count >= 3:
                archetype_mult = 1.35
        elif is_amulet and has_amu_skills and has_amu_partner:
            archetype_mult = 1.5
        elif is_boots and has_boots_ms and has_boots_life_es and (has_boots_rarity or n_core_all >= 2):
            archetype_mult = 1.35

        t1_mult = _T1_MULT.get(n_t1_all, 6.0)
        base_natural = max(0.15, 0.18 * base_pts_sum * syn_mult * archetype_mult * t1_mult)

    special_surcharge = des_cost + ess_cost
    subtotal = base_natural + special_surcharge

    if is_corrupted and corrupted_lines:
        corr_total, corr_added = _corrupted_item_cost_cached(
            round(max(0.0, subtotal), 6),
            item_class,
            corrupted_lines,
        )
        return (round(corr_total, 4), round(special_surcharge + corr_added, 4))

    return (round(subtotal, 4), round(special_surcharge, 4))


_LITERAL_ITEM = im.LiteralItem
_FAST_TIERS_GET = _FAST_TIERS.get


def estimate_rare_item_cost_div(item: im.LiteralItem, tier: str) -> tuple[float, float]:
    """Return `(total_rare_div, special_mod_surcharge_div)`."""
    t = _FAST_TIERS_GET(tier) or _normalize_tier(tier)
    if t == "campaign":
        return (0.0, 0.0)
    if type(item) is _LITERAL_ITEM:
        slot = item.slot
        ic = _item_class_for_key(item.base_name, slot or "")
        is_corr = item.is_corrupted or item.corrupted
        raw_cl = item.corrupted_implicit_lines
        corr_lines = tuple([s for ln in raw_cl if (s := str(ln).strip())]) if raw_cl else ()
        affs = item.affixes
        if affs:
            affixes_fp = tuple(
                [(a.table, a.mod_name, a.affix_tier, a.level, a.text, a.is_desecrated, a.is_essence) for a in affs]
            )
        else:
            affixes_fp = ()
        return _rare_item_cost_cached(
            t,
            slot or "",
            item.rarity or "Rare",
            ic,
            is_corr,
            corr_lines,
            affixes_fp,
        )
    ic = _item_class_for_key(item.base_name, item.slot or "")
    is_corr = bool(getattr(item, "is_corrupted", False) or getattr(item, "corrupted", False))
    corr_lines = tuple(
        str(ln).strip() for ln in (getattr(item, "corrupted_implicit_lines", ()) or ()) if str(ln).strip()
    )
    affixes_fp = tuple(
        [
            (
                str(a.table),
                str(a.mod_name),
                int(getattr(a, "affix_tier", 3)),
                int(getattr(a, "level", 0)),
                str(a.text),
                bool(getattr(a, "is_desecrated", False)),
                bool(getattr(a, "is_essence", False)),
            )
            for a in (item.affixes or ())
        ]
    )
    return _rare_item_cost_cached(
        t,
        str(item.slot or ""),
        str(item.rarity or "Rare"),
        ic,
        is_corr,
        corr_lines,
        affixes_fp,
    )


# ===========================================================================
# 7. Unique Item Pricing
# ===========================================================================


@functools.lru_cache(maxsize=4096)
def _unique_item_cost_cached(
    name: str,
    item_class: str,
    explicit_price: float | None,
    includes_corrupt: bool,
    explicit_base_price: float | None,
    is_corrupted: bool,
    corrupted_lines: tuple[str, ...],
) -> tuple[float, float]:
    if explicit_price is not None:
        base = max(0.0, float(explicit_price))
    else:
        fk = _fold_name(name)
        live_price = _load_market_unique_prices().get(fk)
        if live_price is not None and live_price > 0.0:
            base = float(live_price)
        else:
            prices = _load_unique_prices()
            base = max(0.0, float(prices.get(fk, 0.0)))

    if is_corrupted and corrupted_lines:
        if includes_corrupt:
            if explicit_base_price is not None:
                corr_surcharge = max(0.0, base - max(0.0, float(explicit_base_price)))
            else:
                corr_surcharge = 0.0
            return (round(base, 4), round(corr_surcharge, 4))
        total_corr, added_corr = _corrupted_item_cost_cached(round(base, 6), item_class, corrupted_lines)
        return (round(total_corr, 4), round(added_corr, 4))

    return (round(base, 4), 0.0)


def estimate_unique_item_cost_div(item: im.LiteralItem, tier: str) -> tuple[float, float]:
    """Return `(total_unique_div, corruption_surcharge_div)`."""
    t = _FAST_TIERS_GET(tier) or _normalize_tier(tier)
    if t == "campaign":
        return (0.0, 0.0)
    if type(item) is _LITERAL_ITEM:
        cg = item.computed_global
        if cg:
            exp_raw = cg.get("_unique_price_div")
            explicit_price = (
                float(exp_raw)
                if isinstance(exp_raw, (int, float)) and not isinstance(exp_raw, bool) and math.isfinite(float(exp_raw))
                else None
            )
            inc_c_raw = cg.get("_unique_price_includes_corrupt")
            includes_corrupt = (
                bool(inc_c_raw)
                if isinstance(inc_c_raw, bool)
                else (
                    isinstance(inc_c_raw, (int, float)) and math.isfinite(float(inc_c_raw)) and float(inc_c_raw) > 0.0
                )
            )
            exp_base_raw = cg.get("_unique_base_price_div")
            explicit_base = (
                float(exp_base_raw)
                if isinstance(exp_base_raw, (int, float))
                and not isinstance(exp_base_raw, bool)
                and math.isfinite(float(exp_base_raw))
                else None
            )
        else:
            explicit_price = None
            includes_corrupt = False
            explicit_base = None
        is_corr = item.is_corrupted or item.corrupted
        raw_cl = item.corrupted_implicit_lines
        corr_lines = tuple([s for ln in raw_cl if (s := str(ln).strip())]) if raw_cl else ()
        return _unique_item_cost_cached(
            item.name or "",
            _item_class_for_key(item.base_name, item.slot or ""),
            explicit_price,
            includes_corrupt,
            explicit_base,
            is_corr,
            corr_lines,
        )
    cg = item.computed_global or {}
    exp_raw = cg.get("_unique_price_div")
    explicit_price = (
        float(exp_raw)
        if isinstance(exp_raw, (int, float)) and not isinstance(exp_raw, bool) and math.isfinite(float(exp_raw))
        else None
    )
    inc_c_raw = cg.get("_unique_price_includes_corrupt")
    includes_corrupt = (
        bool(inc_c_raw)
        if isinstance(inc_c_raw, bool)
        else (isinstance(inc_c_raw, (int, float)) and math.isfinite(float(inc_c_raw)) and float(inc_c_raw) > 0.0)
    )
    exp_base_raw = cg.get("_unique_base_price_div")
    explicit_base = (
        float(exp_base_raw)
        if isinstance(exp_base_raw, (int, float))
        and not isinstance(exp_base_raw, bool)
        and math.isfinite(float(exp_base_raw))
        else None
    )
    is_corr = bool(getattr(item, "is_corrupted", False) or getattr(item, "corrupted", False))
    corr_lines = tuple(
        str(ln).strip() for ln in (getattr(item, "corrupted_implicit_lines", ()) or ()) if str(ln).strip()
    )
    return _unique_item_cost_cached(
        str(item.name or ""),
        _item_class_for(item),
        explicit_price,
        includes_corrupt,
        explicit_base,
        is_corr,
        corr_lines,
    )


# ===========================================================================
# 8. Socketables, Lineage Supports, Jewels & Anointments
# ===========================================================================


@functools.lru_cache(maxsize=2048)
def _single_augment_cost(aug_name: str) -> float:
    norm = _normalize_augment_name(aug_name)
    if not norm:
        return 0.0
    live = _load_market_socketable_prices().get(norm)
    if live is not None:
        return live
    aug_types = _load_augment_types()
    atype = aug_types.get(norm, "")
    # Check Idol / Erian / Rabbit before Rune (Legacy of Erian's Cobble has type "Rune" in augments_1.0.json)
    if atype == "Idol" or "idol" in norm or "erian" in norm or "rabbit" in norm:
        if "rarity" in norm or "rabbit" in norm or "erian" in norm:
            return 1.5
        return 0.6
    if atype == "Rune" or "rune" in norm:
        return 0.03
    if atype == "SoulCore" or "soul core" in norm:
        if "azcapa" in norm:
            return 1.2
        if norm in _HIGH_SOUL_CORES or any(k in norm for k in ("citaqualotl", "tacati", "jiquani", "ticaba", "zalatl")):
            return 0.8
        return 0.35
    if atype in {"AbyssalEye", "CongealedMist"} or "abyssal eye" in norm or "congealed mist" in norm:
        return 1.0
    return 0.0


@functools.lru_cache(maxsize=4096)
def _augments_tuple_cost_cached(augments: tuple[str, ...], tier: str) -> float:
    if tier == "campaign" or not augments:
        return 0.0
    total = 0.0
    for aug in augments:
        total += _single_augment_cost(aug if type(aug) is str else str(aug))
    return total


def estimate_socketables_cost_div(items: Mapping[str, im.LiteralItem], tier: str) -> float:
    """Total Divine Orb cost of socketed Runes, Soul Cores, Idols, Abyssal Eyes, and Congealed Mist."""
    t = _FAST_TIERS.get(tier) or _normalize_tier(tier)
    if t == "campaign" or not items:
        return 0.0
    total = 0.0
    for item in items.values():
        augs = item.augments if type(item) is im.LiteralItem else getattr(item, "augments", None)
        if augs:
            total += _augments_tuple_cost_cached(augs if type(augs) is tuple else tuple(augs), t)
    return round(total, 4)


@functools.lru_cache(maxsize=2048)
def _single_lineage_cost(support_name: str, tier: str) -> float:
    norm = _fold_name(support_name)
    if not norm:
        return 0.0
    live_map = _load_market_lineage_prices()
    live = live_map.get(norm)
    if live is None and norm.endswith(" support"):
        live = live_map.get(norm[: -len(" support")].strip())
    if live is not None:
        return live
    table = _load_lineage_prices()
    entry = table.get(norm)
    if entry is None and norm.endswith(" support"):
        entry = table.get(norm[: -len(" support")].strip())
    if entry is None:
        return 0.0
    is_flagship, is_boss = entry
    if is_flagship:
        return 4.5 if tier == "chase" else 3.5
    if is_boss:
        return 1.5
    return 0.6


@functools.lru_cache(maxsize=4096)
def _lineage_tuple_cost_cached(supports: tuple[str, ...], tier: str) -> float:
    if not supports:
        return 0.0
    total = 0.0
    for sup in supports:
        total += _single_lineage_cost(sup if type(sup) is str else str(sup), tier)
    return total


def estimate_lineage_supports_cost_div(skills: Sequence[Any], tier: str) -> float:
    """Total Divine Orb cost of socketed Lineage Support gems."""
    t = _FAST_TIERS_GET(tier) or _normalize_tier(tier)
    if not skills or t == "campaign":
        return 0.0
    total = 0.0
    for entry in skills:
        et = type(entry)
        if et is str:
            total += _single_lineage_cost(entry, t)
        elif et is dict or isinstance(entry, Mapping):
            sups = entry.get("supports")
            if sups:
                total += _lineage_tuple_cost_cached(sups if type(sups) is tuple else tuple(sups), t)
        else:
            supports = getattr(entry, "supports", None)
            if supports:
                total += _lineage_tuple_cost_cached(supports if type(supports) is tuple else tuple(supports), t)
    return round(total, 4)


@functools.lru_cache(maxsize=4096)
def _jewel_cost_cached(
    low_cls: str,
    tier: str,
    n_mods: int,
    level_bonus: int,
    n_small: int,
    n_notable: int,
    has_des: bool,
    lookup_name: str,
) -> float:
    if "standardrare" in low_cls:
        if n_mods <= 0:
            return 0.0
        if n_mods == 1:
            return 0.05
        if n_mods == 2:
            return 0.25
        if n_mods == 3:
            return 1.2
        if n_mods == 4:
            return 4.0
        return 12.0

    if "prismofbelief" in low_cls:
        live_base = _load_market_unique_jewel_prices().get("prism of belief") or _load_market_unique_prices().get(
            "prism of belief", 0.0
        )
        if level_bonus >= 3:
            return max(live_base * 4.0, 25.0)
        if level_bonus == 2:
            return max(live_base * 1.0, 6.0)
        return max(live_base * 0.35, 1.5)

    if "againstthedarkness" in low_cls:
        live = _load_market_unique_jewel_prices().get("against the darkness") or _load_market_unique_prices().get(
            "against the darkness"
        )
        if live is not None and live > 0.0:
            return live
        return 10.0 if tier == "chase" else 4.0

    if "heartofthewell" in low_cls:
        live = _load_market_unique_jewel_prices().get("heart of the well") or _load_market_unique_prices().get(
            "heart of the well"
        )
        if live is not None and live > 0.0:
            return live
        return 10.0 if tier == "chase" else 4.0

    if "timelost" in low_cls:
        return 1.5 + 1.0 * (n_small + n_notable) + (1.5 if has_des else 0.0)

    # Other unique jewels: ControlledMetamorphosis, FleshCrucible, FromNothing, Megalomaniac, etc.
    eff_name = lookup_name
    if not eff_name:
        if "controlledmetamorphosis" in low_cls:
            eff_name = "Controlled Metamorphosis"
        elif "fleshcrucible" in low_cls:
            eff_name = "Flesh Crucible"
        elif "fromnothing" in low_cls:
            eff_name = "From Nothing"
        elif "megalomaniac" in low_cls:
            eff_name = "Megalomaniac"
        elif "grandspectrum" in low_cls:
            eff_name = "Grand Spectrum"
        elif "theadorned" in low_cls:
            eff_name = "The Adorned"
        elif "heroictragedy" in low_cls:
            eff_name = "Heroic Tragedy"
        elif "undyinghate" in low_cls:
            eff_name = "Undying Hate"
        elif "voices" in low_cls:
            eff_name = "Voices"
        elif "splitpersonality" in low_cls:
            eff_name = "Split Personality"
        elif "palesovereignsdemand" in low_cls:
            eff_name = "Pale Sovereign's Demand"
    if eff_name:
        fk = _fold_name(eff_name)
        live = _load_market_unique_jewel_prices().get(fk) or _load_market_unique_prices().get(fk)
        if live is not None and live > 0.0:
            return live
        p = _load_unique_prices().get(fk, 0.0)
        if p > 0.0:
            return p
    return 5.0 if tier == "chase" else 3.5


_DELEGATED_JEWEL_TYPES: frozenset[str] = frozenset(
    {
        "FromNothingJewel",
        "ControlledMetamorphosisJewel",
        "AgainstTheDarknessJewel",
        "HeartOfTheWellJewel",
        "TimeLostJewel",
        "FleshCrucibleJewel",
        "PrismOfBeliefJewel",
        "MegalomaniacJewel",
        "HeroicTragedyJewel",
        "UndyingHateJewel",
        "SplitPersonalityJewel",
        "GrandSpectrumJewel",
        "TheAdornedJewel",
        "VoicesJewel",
        "PaleSovereignsDemandJewel",
    }
)

_JEWEL_DICT_DELEGATED_FAMILIES: frozenset[str] = frozenset(
    {
        "from_nothing",
        "controlled_metamorphosis",
        "against_the_darkness",
        "heart_of_the_well",
        "time_lost",
        "flesh_crucible",
        "prism_of_belief",
        "megalomaniac",
        "heroic_tragedy",
        "undying_hate",
        "split_personality",
        "grand_spectrum",
        "the_adorned",
        "voices",
        "pale_sovereigns_demand",
        "standard_rare",
    }
)

_JEWEL_VARIANT_MIN_ANCHOR: dict[str, float] = {
    "VoicesJewel": 65.0,
    "PaleSovereignsDemandJewel": 9.0,
    "GrandSpectrumJewel": 1.5,
}

_JEWEL_CLASS_TO_MARKET_NAME: dict[str, str] = {
    "FromNothingJewel": "from nothing",
    "ControlledMetamorphosisJewel": "controlled metamorphosis",
    "AgainstTheDarknessJewel": "against the darkness",
    "HeartOfTheWellJewel": "heart of the well",
    "FleshCrucibleJewel": "flesh crucible",
    "PrismOfBeliefJewel": "prism of belief",
    "MegalomaniacJewel": "megalomaniac",
    "HeroicTragedyJewel": "heroic tragedy",
    "UndyingHateJewel": "undying hate",
    "SplitPersonalityJewel": "split personality",
    "GrandSpectrumJewel": "grand spectrum",
    "TheAdornedJewel": "the adorned",
    "VoicesJewel": "voices",
    "PaleSovereignsDemandJewel": "pale sovereign's demand",
}


@functools.lru_cache(maxsize=2048)
def _typed_jewel_cost_cached(jewel: Any) -> float:
    from sebbuild_poe2.core import jewel_engine as je

    cls_name = type(jewel).__name__
    est = float(je.estimate_jewel_price_div(jewel))
    mname = _JEWEL_CLASS_TO_MARKET_NAME.get(cls_name)
    if mname:
        floor = _load_market_unique_jewel_prices().get(mname) or _load_market_unique_prices().get(mname, 0.0)
        if floor:
            anchor = _JEWEL_VARIANT_MIN_ANCHOR.get(cls_name)
            if anchor is not None and floor > anchor and est > 0.0:
                est = max(est, float(floor) * (est / anchor))
            elif floor > est:
                est = float(floor)
    return round(est, 4)


def _single_jewel_cost(jewel: Any, tier: str) -> float:
    if jewel is None:
        return 0.0

    cls_name = type(jewel).__name__
    if cls_name == "StandardRareJewel":
        if not jewel.mods and jewel.corrupt_implicit is None:
            return 0.0
        return _typed_jewel_cost_cached(jewel)
    if cls_name in _DELEGATED_JEWEL_TYPES:
        return _typed_jewel_cost_cached(jewel)

    if type(jewel) is dict or isinstance(jewel, Mapping):
        family = str(jewel.get("family", "") or "")
        if family in _JEWEL_DICT_DELEGATED_FAMILIES:
            try:
                from sebbuild_poe2.core import jewel_engine as je

                typed_j = je.deserialize_jewel_dict(jewel)
                if type(typed_j).__name__ in _DELEGATED_JEWEL_TYPES:
                    return _typed_jewel_cost_cached(typed_j)
            except (KeyError, TypeError, ValueError):
                pass
        eff_cls = family or cls_name
        low_cls = eff_cls.lower().replace("_", "").replace("-", "").replace(" ", "")
        if "standardrare" in low_cls:
            if not (jewel.get("mods", ()) or ()) and jewel.get("corrupt_implicit") is None:
                return 0.0
            try:
                from sebbuild_poe2.core import jewel_engine as je

                typed_sr = je.deserialize_jewel_dict(jewel)
                return _typed_jewel_cost_cached(typed_sr)
            except (KeyError, TypeError, ValueError):
                return _jewel_cost_cached(low_cls, tier, len(jewel.get("mods", ()) or ()), 1, 0, 0, False, "")
        if "prismofbelief" in low_cls:
            return _jewel_cost_cached(low_cls, tier, 0, int(jewel.get("level_bonus", 1) or 1), 0, 0, False, "")
        if "againstthedarkness" in low_cls or "heartofthewell" in low_cls:
            return _jewel_cost_cached(low_cls, tier, 0, 1, 0, 0, False, "")
        if "timelost" in low_cls:
            return _jewel_cost_cached(
                low_cls,
                tier,
                0,
                1,
                len(jewel.get("small_grants", ()) or ()),
                len(jewel.get("notable_grants", ()) or ()),
                bool(jewel.get("desecrated_mod")),
                "",
            )
        return _jewel_cost_cached(low_cls, tier, 0, 1, 0, 0, False, str(jewel.get("name", "") or ""))

    family = str(getattr(jewel, "family", "") or "")
    eff_cls = family or cls_name
    low_cls = eff_cls.lower().replace("_", "").replace("-", "").replace(" ", "")
    if "standardrare" in low_cls:
        return _jewel_cost_cached(low_cls, tier, len(getattr(jewel, "mods", ()) or ()), 1, 0, 0, False, "")
    if "prismofbelief" in low_cls:
        return _jewel_cost_cached(low_cls, tier, 0, int(getattr(jewel, "level_bonus", 1) or 1), 0, 0, False, "")
    if "againstthedarkness" in low_cls or "heartofthewell" in low_cls:
        return _jewel_cost_cached(low_cls, tier, 0, 1, 0, 0, False, "")
    if "timelost" in low_cls:
        return _jewel_cost_cached(
            low_cls,
            tier,
            0,
            1,
            len(getattr(jewel, "small_grants", ()) or ()),
            len(getattr(jewel, "notable_grants", ()) or ()),
            bool(getattr(jewel, "desecrated_mod", None)),
            "",
        )
    return _jewel_cost_cached(low_cls, tier, 0, 1, 0, 0, False, str(getattr(jewel, "name", "") or ""))


def estimate_jewels_cost_div(jewels: Sequence[Any] | Mapping[str, Any] | None, tier: str) -> float:
    """Total Divine Orb cost of socketed passive-tree jewels."""
    t = _FAST_TIERS_GET(tier) or _normalize_tier(tier)
    if t == "campaign" or not jewels:
        return 0.0
    seq = jewels.values() if (type(jewels) is dict or isinstance(jewels, Mapping)) else jewels
    total = 0.0
    for j in seq:
        total += _single_jewel_cost(j, t)
    return round(total, 4)


@functools.lru_cache(maxsize=4096)
def estimate_anoint_cost_div(anoint_node: str | None, anoint_name: str | None, tier: str) -> float:
    """Divine Orb cost of amulet anointment distilled emotions."""
    t = _FAST_TIERS.get(tier) or _normalize_tier(tier)
    if t == "campaign" or (not anoint_node and not anoint_name):
        return 0.0
    eff_name = anoint_name
    if not eff_name and anoint_node:
        eff_name = _load_node_id_to_name().get(str(anoint_node))
    if eff_name:
        live = _load_market_anoint_prices().get(_fold_name(eff_name))
        if live is not None:
            return round(live, 4)
    has_live_delirium = bool(load_market_snapshot().get("delirium"))
    if has_live_delirium:
        if t == "early":
            return 0.05
        if t == "mid":
            return 0.15
        return 0.5
    if t == "early":
        return 0.1
    if t == "mid":
        return 0.25
    if eff_name and _fold_name(eff_name) in _CHASE_ANOINT_NAMES:
        return 1.5
    return 0.5


# ===========================================================================
# 9. Full Build Aggregation
# ===========================================================================


def _extract_stage_tier(stage: Any) -> str:
    if stage is None:
        return "mid"
    if isinstance(stage, str):
        return _normalize_tier(stage)
    raw = getattr(stage, "tier", None)
    if raw is not None:
        return _normalize_tier(str(raw))
    if isinstance(stage, Mapping) and stage.get("tier") is not None:
        return _normalize_tier(str(stage["tier"]))
    return "mid"


def estimate_build_total_cost_div(
    state_or_items: Any,
    stage: Any = None,
    *,
    skills: Sequence[Any] = (),
    jewels: Any = None,
    anoint_node: str | None = None,
    anoint_name: str | None = None,
) -> BuildCostBreakdown:
    """
    Estimate total build Divine Orb cost and validate against tier budget caps.

    Accepts either a `BuildState` (with `.items` and `.stage`) or `(items_mapping, stage)`.
    """
    if hasattr(state_or_items, "items") and hasattr(state_or_items, "stage"):
        items: Mapping[str, im.LiteralItem] = state_or_items.items
        eff_stage = state_or_items.stage if stage is None else stage
        eff_skills = skills if skills else getattr(state_or_items, "skills", ())
        eff_jewels = jewels if jewels is not None else getattr(state_or_items, "jewels", None)
        eff_anoint_node = anoint_node if anoint_node is not None else getattr(state_or_items, "anoint_node", None)
        eff_anoint_name = anoint_name if anoint_name is not None else getattr(state_or_items, "anoint_name", None)
    else:
        items = state_or_items
        eff_stage = stage
        eff_skills = skills
        eff_jewels = jewels
        eff_anoint_node = anoint_node
        eff_anoint_name = anoint_name

    tier = _extract_stage_tier(eff_stage)

    rares_div = 0.0
    uniques_div = 0.0
    special_mods_div = 0.0
    socketables_raw = 0.0
    per_slot_div: dict[str, float] = {}
    notes: list[str] = []

    is_campaign = tier == "campaign"
    lit_cls = _LITERAL_ITEM
    aug_cached = _augments_tuple_cost_cached
    rare_fn = estimate_rare_item_cost_div
    uniq_fn = estimate_unique_item_cost_div
    notes_append = notes.append
    for slot, item in items.items():
        if item is None:
            continue
        is_lit = type(item) is lit_cls
        augs = item.augments if is_lit else getattr(item, "augments", None)
        if not is_campaign and augs:
            slot_sock_div = aug_cached(augs if type(augs) is tuple else tuple(augs), tier)
            socketables_raw += slot_sock_div
        else:
            slot_sock_div = 0.0

        if item.rarity == "Unique":
            u_total, u_corr = uniq_fn(item, tier)
            u_base = u_total - u_corr if u_total > u_corr else 0.0
            uniques_div += u_base
            special_mods_div += u_corr
            per_slot_div[slot] = round(u_total + slot_sock_div, 4) if slot_sock_div else u_total
            if u_corr > 0.0:
                notes_append(f"{slot} ({item.name}): {u_base:.2f} + {u_corr:.2f} corrupt = {u_total:.2f} Div")
        else:
            r_total, r_spec = rare_fn(item, tier)
            r_base = r_total - r_spec if r_total > r_spec else 0.0
            rares_div += r_base
            special_mods_div += r_spec
            per_slot_div[slot] = round(r_total + slot_sock_div, 4) if slot_sock_div else r_total
            if r_spec > 0.0:
                notes_append(f"{slot} ({item.name}): {r_base:.2f} + {r_spec:.2f} special = {r_total:.2f} Div")

    socketables_div = round(socketables_raw, 4) if socketables_raw else 0.0
    lineage_div = estimate_lineage_supports_cost_div(eff_skills, tier)
    jewels_div = estimate_jewels_cost_div(eff_jewels, tier)

    if not eff_anoint_name and not eff_anoint_node:
        amulet_item = (
            (items.get("Amulet1") or items.get("Amulet"))
            if (type(items) is dict or isinstance(items, Mapping))
            else None
        )
        if amulet_item is not None:
            is_amu_lit = type(amulet_item) is lit_cls
            if not eff_anoint_name:
                eff_anoint_name = amulet_item.anoint_name if is_amu_lit else getattr(amulet_item, "anoint_name", None)
            if not eff_anoint_node:
                eff_anoint_node = amulet_item.anoint_node if is_amu_lit else getattr(amulet_item, "anoint_node", None)
    if not eff_anoint_name and eff_anoint_node:
        eff_anoint_name = _load_node_id_to_name().get(str(eff_anoint_node))
    anoint_div = estimate_anoint_cost_div(eff_anoint_node, eff_anoint_name, tier)

    rares_r = round(rares_div, 4)
    uniques_r = round(uniques_div, 4)
    special_r = round(special_mods_div, 4)
    total_div = round(
        rares_r + uniques_r + special_r + socketables_div + lineage_div + jewels_div + anoint_div,
        4,
    )

    stage_cap = (
        (
            eff_stage.get("budget_cap_div")
            if isinstance(eff_stage, Mapping)
            else getattr(eff_stage, "budget_cap_div", None)
        )
        if eff_stage is not None
        else None
    )
    if stage_cap is None and tier != "chase":
        budget_cap_div = rp.TIER_TOTAL_BUILD_DIV_CAP.get(tier)
    elif stage_cap is not None:
        if isinstance(stage_cap, bool) or not isinstance(stage_cap, (int, float)):
            raise TypeError(f"stage.budget_cap_div must be a finite number, not {type(stage_cap).__name__}")
        cap_f = float(stage_cap)
        if not math.isfinite(cap_f) or cap_f < 0.0:
            raise ValueError(f"stage.budget_cap_div must be finite and >= 0, got {stage_cap!r}")
        budget_cap_div = cap_f
    else:
        budget_cap_div = None

    per_slot_cap_div = None if tier == "chase" else rp.TIER_PER_SLOT_DIV_CAP.get(tier)

    violations: list[str] = []
    if per_slot_cap_div is not None and tier != "chase":
        for slot, slot_cost in per_slot_div.items():
            if slot_cost > float(per_slot_cap_div) + 1e-6:
                violations.append(
                    f"slot {slot} cost {slot_cost:.2f} Div exceeds {tier} per-slot cap {per_slot_cap_div:.2f} Div"
                )
    if budget_cap_div is not None and total_div > float(budget_cap_div) + 1e-6:
        violations.append(f"total build cost {total_div:.2f} Div exceeds {tier} budget cap {budget_cap_div:.2f} Div")

    return BuildCostBreakdown(
        rares_div=rares_r,
        uniques_div=uniques_r,
        special_mods_div=special_r,
        socketables_div=socketables_div,
        lineage_div=lineage_div,
        jewels_div=jewels_div,
        anoint_div=anoint_div,
        total_div=total_div,
        budget_cap_div=budget_cap_div,
        per_slot_cap_div=per_slot_cap_div,
        per_slot_div=per_slot_div,
        itemized_notes=tuple(notes),
        violations=tuple(violations),
    )


# ---------------------------------------------------------------------------
# Wave 23: Pricing Realism, Lineage/Crystallisation Omens, Flux, & Craft Recipes
# ---------------------------------------------------------------------------

LINEAGE_DESECRATION_OMENS: dict[str, str] = {
    "kurgal": "Omen of the Blackblooded",
    "amanamu": "Omen of the Liege",
    "ulaman": "Omen of the Sovereign",
}


def reforge_3to1_recovery_cost_div(base_cost_div: float) -> float:
    """Expected net base recovery cost of 3-to-1 Reforging Bench recycling (``base_cost * 2 / 3``)."""
    if isinstance(base_cost_div, bool) or not isinstance(base_cost_div, (int, float)):
        raise TypeError(f"base_cost_div must be a real number, not {type(base_cost_div).__name__}")
    val = float(base_cost_div)
    if not math.isfinite(val):
        raise ValueError(f"base_cost_div must be finite, got {base_cost_div!r}")
    return round(max(0.0, val) * (2.0 / 3.0), 4)


def _snapshot_item_price_div(category: str, name: str, default: float = 0.0) -> float:
    snap = load_market_snapshot()
    tbl = snap.get(category)
    if isinstance(tbl, Mapping):
        info = tbl.get(name)
        if isinstance(info, Mapping):
            p = info.get("price_div")
            if _is_valid_pos_price(p):
                return float(p)
    return float(default)


def estimate_flux_swap_cost_div(flux_name: str) -> float:
    """Price one Expedition Flux resistance swap from ``market_snapshot_1.0.json['expedition']``."""
    return round(_snapshot_item_price_div("expedition", flux_name, default=0.05), 4)


def estimate_sanctification_cost_div() -> float:
    """Live price of ``Omen of Sanctification`` + Divine Orb for Chase sanctification."""
    op = _snapshot_item_price_div("omens", "Omen of Sanctification", default=5.0)
    return round(op + 1.0, 4)
