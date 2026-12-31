"""Unified PoE2 1.0 gem metadata loader, requirement calculator, and skill-bar legality validator.

Single cached source of truth reading verbatim PoE2 1.0 datamine dumps from ``data/poe2db_1.0/``
and wiring ``core.support_families``, ``core.mechanics``, and ``core.validators`` so Invoker,
Master at Arms, and future builds never duplicate gem tables or legality gates.
"""

from __future__ import annotations

import functools
import json
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import validators as _V
from sebbuild_poe2.core.support_families import SUPPORT_GEM_FAMILIES as _RAW_SUPPORT_GEM_FAMILIES

# ---------------------------------------------------------------------------
# Standard PoE2 1.0 gem requirement curves (verified against data/poe2db_1.0/)
# ---------------------------------------------------------------------------

GEM_REQ_LV: dict[int, int] = {
    1: 1,
    2: 3,
    3: 6,
    4: 10,
    5: 14,
    6: 18,
    7: 22,
    8: 26,
    9: 31,
    10: 36,
    11: 41,
    12: 46,
    13: 52,
    14: 58,
    15: 64,
    16: 66,
    17: 72,
    18: 78,
    19: 84,
    20: 90,
    21: 90,
}

GEM_SINGLE_ATTR: dict[int, int] = {
    1: 4,
    2: 7,
    3: 14,
    4: 21,
    5: 28,
    6: 35,
    7: 41,
    8: 48,
    9: 57,
    10: 65,
    11: 74,
    12: 82,
    13: 92,
    14: 103,
    15: 113,
    16: 116,
    17: 126,
    18: 137,
    19: 147,
    20: 157,
    21: 157,
}

GEM_DUAL_ATTR: dict[int, int] = {
    1: 4,
    2: 7,
    3: 9,
    4: 13,
    5: 17,
    6: 20,
    7: 24,
    8: 28,
    9: 32,
    10: 37,
    11: 41,
    12: 46,
    13: 51,
    14: 57,
    15: 62,
    16: 64,
    17: 70,
    18: 75,
    19: 80,
    20: 86,
    21: 86,
}

_GEM_META_ID_RE = re.compile(r"Metadata/Items/Gems?/(?:Skill|Support)[A-Za-z0-9_]+")
_BASETYPE_RE = re.compile(r"BaseType\s*\n\s*([^\n]+)")
_CLASS_RE = re.compile(r"Class\s*\n\s*([^\n]+)")
_ITEMTYPE_RE = re.compile(r"ItemType\s*\n?\s*(Metadata/Items/Gems?/[A-Za-z0-9_]+)")
_TIER_RE = re.compile(r"Tier:\s*(\d+)")
_REQ_LV_RE = re.compile(r"Requires:\s*Level\s*(?:\(\s*)?(\d+)")
_RES_RE = re.compile(r"(?<!Additional )Reservation:\s*(\d+)\s*Spirit")
_ADD_RES_RE = re.compile(r"Additional Reservation:\s*(\d+)\s*Spirit")
_COST_MULT_RE = re.compile(r"Cost Multiplier:\s*(\d+)\s*%")
_CATEGORY_RE = re.compile(r"Category\s*:\s*([^\n]+)")
_SUP_REQ_RE = re.compile(r"Support Requirements\s*:\s*([^\n]+)")
_SKILL_TYPES_RE = re.compile(r"(?:^|\n)Type\s*\n\s*([A-Z][A-Za-z0-9_]*(?:\s*,\s*[A-Z][A-Za-z0-9_]*)*)\s*(?:\n|$)")
_SUP_BY_TIER_RE = re.compile(r"^(.+?)\s+Tier:\s*\d+")
_SUP_BY_INLINE_RE = re.compile(r"^([A-Z][^.:]{1,55}?)\s+Supports\b")

# Duplicate alias dump files that should yield to canonical filenames when both exist.
_DEPRIORITIZED_DUMPS: frozenset[str] = frozenset({"Sand_and_Blood.txt", "Sniper_Mark.txt"})

# Known default metadata ID overrides for multi-ID innate weapon skill dumps.
_INNATE_PREFERRED_IDS: dict[str, str] = {
    "Dagger Stab": "Metadata/Items/Gem/SkillGemPlayerDefaultDaggerDagger",
    "Sword Slash": "Metadata/Items/Gem/SkillGemPlayerDefault2HSword",
}


@functools.lru_cache(maxsize=4096)
def norm_key(text: str) -> str:
    s = str(text)
    if s.isascii():
        sl = s.strip().lower()
        if (
            "  " not in sl
            and "\t" not in sl
            and "\n" not in sl
            and "\r" not in sl
            and "\v" not in sl
            and "\f" not in sl
        ):
            return sl
        return " ".join(sl.split())
    folded = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return " ".join(folded.strip().lower().split())


_norm_key = norm_key


class _DiacriticFoldedFamilyDict(dict[str, tuple[str, ...]]):
    """Read-compatible ``SUPPORT_GEM_FAMILIES`` view that folds diacritics and case on lookup."""

    def __getitem__(self, key: str) -> tuple[str, ...]:
        if super().__contains__(key):
            return super().__getitem__(key)
        return super().__getitem__(_norm_key(key))

    def __contains__(self, key: object) -> bool:
        if super().__contains__(key):
            return True
        if isinstance(key, str):
            return super().__contains__(_norm_key(key))
        return False

    def get(self, key: str, default: object = None) -> object:  # type: ignore[override]
        if super().__contains__(key):
            return super().__getitem__(key)
        return super().get(_norm_key(key), default)


SUPPORT_GEM_FAMILIES: dict[str, tuple[str, ...]] = _DiacriticFoldedFamilyDict(_RAW_SUPPORT_GEM_FAMILIES)


def get_support_gem_families(name: str) -> tuple[str, ...]:
    """Return GGPK support gem family tuple(s) using diacritic-folded lowercase lookup."""
    return SUPPORT_GEM_FAMILIES.get(_norm_key(name), ())


@dataclass(frozen=True)
class GemLevelReq:
    """Character-level and Str/Dex/Int requirements for an active skill gem at one intrinsic level."""

    level: int
    req_level: int
    req_str: int = 0
    req_dex: int = 0
    req_int: int = 0


@dataclass(frozen=True)
class GemMeta:
    """Verbatim PoE2 1.0 gem metadata parsed from ``data/poe2db_1.0/``."""

    name: str
    metadata_id: str
    all_metadata_ids: tuple[str, ...]
    is_support: bool
    gem_class: str
    source_file: str
    tier: int | None = None
    min_level: int = 1
    req_level: int | None = None
    reservation_spirit: int = 0
    additional_reservation_spirit: int = 0
    cost_multiplier_pct: int | None = None
    categories: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    skill_types: tuple[str, ...] = ()
    is_lineage: bool = False
    support_req_str: int = 0
    support_req_dex: int = 0
    support_req_int: int = 0
    support_require_skill_types: tuple[str, ...] = ()
    support_exclude_skill_types: tuple[str, ...] = ()
    support_add_skill_types: tuple[str, ...] = ()
    level_table: Mapping[int, GemLevelReq] = None  # type: ignore[assignment]
    quality_effects: tuple[str, ...] = ()
    supported_by: frozenset[str] = frozenset()
    norm_name: str = ""
    lower_skill_types: frozenset[str] = frozenset()
    reservation_multiplier_pct: int | None = None
    obtainable_in_101: bool = True
    support_supported_hosts: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.level_table is None:
            object.__setattr__(self, "level_table", {})
        if not self.norm_name and self.name:
            object.__setattr__(self, "norm_name", _norm_key(self.name))
        if not self.lower_skill_types and self.skill_types:
            object.__setattr__(self, "lower_skill_types", frozenset(t.strip().lower() for t in self.skill_types))

    @property
    def support_colors(self) -> tuple[str, ...]:
        """Attribute colours required by this support gem (e.g. ``('str',)`` for +5 Str)."""
        cols: list[str] = []
        for _ in range(self.support_req_str // _V.SUPPORT_ATTR_REQ_PER_GEM):
            cols.append("str")
        for _ in range(self.support_req_dex // _V.SUPPORT_ATTR_REQ_PER_GEM):
            cols.append("dex")
        for _ in range(self.support_req_int // _V.SUPPORT_ATTR_REQ_PER_GEM):
            cols.append("int")
        return tuple(cols)

    @property
    def attr_profile(self) -> tuple[int, str, str, str]:
        """Return ``(min_level, str_mode, dex_mode, int_mode)`` matching legacy builder profiles."""
        if not self.level_table:
            return (self.min_level, "none", "none", "none")
        ref_lv = 20 if 20 in self.level_table else max(self.level_table)
        ref = self.level_table[ref_lv]
        active_attrs = int(ref.req_str > 0) + int(ref.req_dex > 0) + int(ref.req_int > 0)
        mode = "single" if active_attrs == 1 else ("dual" if active_attrs >= 2 else "none")
        return (
            self.min_level,
            mode if ref.req_str > 0 else "none",
            mode if ref.req_dex > 0 else "none",
            mode if ref.req_int > 0 else "none",
        )

    def req_at_level(self, level: int) -> GemLevelReq:
        """Return exact PoE2DB requirements at intrinsic gem ``level`` (Lv21+ inherits Lv20 reqs).

        Raises ``ValueError`` if ``level < self.min_level`` (e.g. Worldcutter Lv1 when min level is 11).
        """
        if isinstance(level, bool) or not isinstance(level, int):
            raise TypeError(f"Gem {self.name!r} level must be int, not {type(level).__name__}")
        lv = level
        if lv < self.min_level:
            raise ValueError(f"Gem {self.name!r} level {lv} is below minimum gem level {self.min_level}")
        if lv in self.level_table:
            return self.level_table[lv]
        if lv >= 21 and 20 in self.level_table:
            r20 = self.level_table[20]
            return GemLevelReq(lv, r20.req_level, r20.req_str, r20.req_dex, r20.req_int)
        _, ms, md, mi = self.attr_profile
        clamped = min(max(lv, 1), 21)
        req_lv = GEM_REQ_LV.get(clamped, GEM_REQ_LV[20])
        rs = (
            GEM_SINGLE_ATTR.get(clamped, 157)
            if ms == "single"
            else (GEM_DUAL_ATTR.get(clamped, 86) if ms == "dual" else 0)
        )
        rd = (
            GEM_SINGLE_ATTR.get(clamped, 157)
            if md == "single"
            else (GEM_DUAL_ATTR.get(clamped, 86) if md == "dual" else 0)
        )
        ri = (
            GEM_SINGLE_ATTR.get(clamped, 157)
            if mi == "single"
            else (GEM_DUAL_ATTR.get(clamped, 86) if mi == "dual" else 0)
        )
        return GemLevelReq(lv, req_lv, rs, rd, ri)

    def to_legacy_dict(self) -> dict[str, object]:
        """Return a dict matching the legacy ``GEM_META`` shape used in Invoker/MAA builders."""
        return {
            "id": self.metadata_id,
            "tier": self.tier,
            "rlv": self.req_level,
            "res": self.reservation_spirit,
            "add_res": self.additional_reservation_spirit,
            "cats": list(self.categories),
            "req_s": self.support_req_str,
            "req_d": self.support_req_dex,
            "req_i": self.support_req_int,
            "is_support": self.is_support,
            "is_lineage": self.is_lineage,
        }


# Active Curse skill gems that may be socketed directly inside the `Blasphemy` Meta Skill Gem
# (`Blasphemy.txt:68-78,115`: "Turn socketed Curse skills into vile Auras"; droppable Uncut Curse gems in
# GGPK `Data/Skills/act_int.lua` — excludes granted skills such as `Dominate` and `Repulsion`).
BLASPHEMY_SOCKETABLE_CURSES: frozenset[str] = frozenset(
    {
        "Despair",
        "Elemental Weakness",
        "Enfeeble",
        "Temporal Chains",
        "Vulnerability",
    }
)

# Persistent Meta trigger hosts that socket triggerable Spell gems (GGPK act_int.lua:
# SupportMetaCastOnCritPlayer / SupportMetaCastOnElementalAilmentPlayer / SupportReapersInvocationPlayer
# require SkillType.Spell + SkillType.Triggerable and exclude SkillType.InbuiltTrigger).
TRIGGER_SPELL_META_HOSTS: frozenset[str] = frozenset(
    {"Cast on Critical", "Cast on Elemental Ailment", "Reaper's Invocation"}
)
_NON_TRIGGERABLE_SPELL_TAGS: frozenset[str] = frozenset(
    {"meta", "persistent", "buff", "aura", "channelling", "conditional", "trigger"}
)

# Complete GGPK PoE2 1.0 set of Support Gems whose `excludeSkillTypes` excludes `SkillType.Triggered`
# (extracted verbatim from PathOfBuilding-PoE2 v0.26.0 `Data/Skills/sup_*.lua`, normalized via `_norm_key`).
TRIGGERED_EXCLUDED_SUPPORTS: frozenset[str] = frozenset(
    {
        "abiding hex",
        "aftershock i",
        "aftershock ii",
        "ahuana's aid",
        "ambrosia i",
        "ambrosia ii",
        "ancestral aid",
        "ancestral call i",
        "ancestral call ii",
        "ancestral inferno",
        "arcane surge",
        "atziri's allure",
        "atziri's impatience",
        "avowed inexorable critical",
        "blade eruption",
        "blazing critical",
        "breachlord's amalgam",
        "burgeon i",
        "burgeon ii",
        "cadence",
        "combo finisher i",
        "combo finisher ii",
        "concoct i",
        "concoct ii",
        "considered casting",
        "crater",
        "dauntless",
        "deadly resolve",
        "defy i",
        "defy ii",
        "derange",
        "dismember i",
        "dismember ii",
        "excise",
        "execrate",
        "expand",
        "expanse",
        "extraction",
        "ferocity",
        "fist of kalguur",
        "fist of war i",
        "fist of war ii",
        "fist of war iii",
        "flame pillar",
        "garukhan's resolve",
        "gouge",
        "haemocrystals",
        "hayoxi's fulmination",
        "hit and run",
        "holy descent",
        "hourglass",
        "imminent doom",
        "impaling blade i",
        "impaling blade ii",
        "impaling blade iii",
        "impending doom",
        "inexorable critical",
        "mana flare",
        "medved's felling",
        "meginord's pride",
        "minion pact i",
        "minion pact ii",
        "momentum",
        "ngamahu's fire",
        "overextend",
        "pervasive profanity",
        "profanity",
        "prototype seventeen",
        "relentless rage",
        "reprieve",
        "retaliate i",
        "retaliate ii",
        "runeforged blades",
        "salvo",
        "second wind i",
        "second wind ii",
        "second wind iii",
        "shocking leap",
        "silas' hunger",
        "solerai's spite",
        "spectral staggershot",
        "spectral twinshot",
        "spectral volley",
        "spell echo",
        "steadfast i",
        "steadfast ii",
        "stoicism i",
        "stoicism ii",
        "syzygy",
        "tectonic slams",
        "thrill of the kill i",
        "thrill of the kill ii",
        "trickster's shard",
        "tul's avalanche",
        "uhtred's constellation",
        "unerring power",
        "unleash",
        "untouchable",
        "vampirism",
        "verglas",
        "volatility",
        "volcanic eruption",
        "volt",
        "xibaqua's rending",
        "zarokh's refrain",
        "zarokh's revolt",
        "zerphi's infamy",
    }
)

# GGPK PoE2 1.0 Support Gems with genuinely unrestricted skill-type compatibility
# (empty `requireSkillTypes` AND empty `excludeSkillTypes` AND "Supports any Skill")
# that PoE2DB omits from per-skill reverse `Supported By` tables (`CalcTools.lua:132`):
# - `Uruk's Smelting` (`Data/Skills/sup_str.lua:8418-8454`, `Uruks_Smelting.txt:42`)
# (`Dialla's Desire` requires leveled skills; `Breachlord's Rift` requires `Hit` per
# `Breachlords_Rift.txt:91-92` & `other.lua:3000`.)
_GGPK_UNRESTRICTED_SUPPORTS: frozenset[str] = frozenset(
    {
        "uruk's smelting",
    }
)


def _eval_skill_type_expr(expr: Sequence[str], host_types: set[str] | frozenset[str]) -> bool:
    """Evaluate a GGPK postfix ``requireSkillTypes`` / ``excludeSkillTypes`` expression (``CalcTools.lua:81-105``).

    Operators ``"OR"``, ``"AND"``, and ``"NOT"`` (case-insensitive) manipulate the evaluation stack; any remaining
    truthy entries on the stack are OR'd together (matching PoB2 ``calcLib.doesTypeExpressionMatch``).
    """
    stack: list[bool] = []
    for raw_tok in expr:
        tok = raw_tok.strip().lower()
        if tok == "or":
            if len(stack) < 2:
                raise ValueError(f"Malformed GGPK skill type expression (OR underflow): {expr!r}")
            other = stack.pop()
            stack[-1] = stack[-1] or other
        elif tok == "and":
            if len(stack) < 2:
                raise ValueError(f"Malformed GGPK skill type expression (AND underflow): {expr!r}")
            other = stack.pop()
            stack[-1] = stack[-1] and other
        elif tok == "not":
            if not stack:
                raise ValueError(f"Malformed GGPK skill type expression (NOT underflow): {expr!r}")
            stack[-1] = not stack[-1]
        else:
            stack.append(tok in host_types)
    return any(stack)


def _support_matches_host_skill_types(
    host: GemMeta,
    sup: GemMeta,
    *,
    host_types: set[str] | frozenset[str] | None = None,
) -> bool | None:
    """Evaluate explicit GGPK ``support_require_skill_types`` / ``support_exclude_skill_types`` against ``host``."""
    if not sup.support_require_skill_types and not sup.support_exclude_skill_types:
        return None
    eff_types = host_types if host_types is not None else {t.strip().lower() for t in host.skill_types}
    if not eff_types:
        return None
    if sup.support_exclude_skill_types and _eval_skill_type_expr(sup.support_exclude_skill_types, eff_types):
        return False
    return not sup.support_require_skill_types or _eval_skill_type_expr(sup.support_require_skill_types, eff_types)


def is_triggerable_spell_gem(gm: GemMeta) -> bool:
    """Return True iff ``gm`` is a socketable, non-innate PoE2 1.0 Spell gem with GGPK ``Triggerable`` type."""
    if gm.is_support or gm.tier is None or gm.reservation_spirit > 0:
        return False
    if gm.skill_types:
        st = {t.strip().lower() for t in gm.skill_types}
        return "spell" in st and "triggerable" in st and "inbuilttrigger" not in st
    norm_tags = {t.strip().lower() for t in gm.tags}
    return "spell" in norm_tags and not (norm_tags & _NON_TRIGGERABLE_SPELL_TAGS)


# ---------------------------------------------------------------------------
# PoE2 1.0 Skill Gem Slot budget (CalcSetup.lua:1026, CalcPerform.lua:3946, SkillsTab.lua:1899-1941)
# ---------------------------------------------------------------------------

#: PoE2 1.0 base character Skill Gem slot limit (`CalcSetup.lua:1026`: `modDB:NewMod("SkillSlots", "BASE", 9, "Base")`,
#: enforced in `CalcPerform.lua:3946` and counted per enabled non-granted socket group in `SkillsTab.lua:1899-1941`).
#: Verified Priority-1 bonus sources: `Unset Ring` (`Data/Bases/ring.lua:97`: `+1`), Gemling Legionnaire
#: `Augmented Flesh` (`TreeData/1_0/tree.lua:58488`: `+2`).
BASE_SKILL_GEM_SLOTS: int = 9

# Priority-1 Ascendancy / passive-tree granted skills (`TreeData/1_0/tree.lua` `Grants Skill:` +
# `SkillGemAscendancyCommandSquire*` sub-skills in `data/poe2db_1.0/`). All are `Tier = 0` in GGPK
# `Data/Gems.lua` (zero overlap with droppable `Tier >= 1` Skill/Spirit Gems) and do NOT consume a Skill Gem slot.
ASCENDANCY_GRANTED_FREE_SKILLS: frozenset[str] = frozenset(
    {
        "abyssal apparition",
        "acidic concoction",
        "align fate",
        "ancestral spirits",
        "apocalypse",
        "archon of chayula",
        "assassin's mark",
        "blades of the blackguard",
        "bleeding concoction",
        "blood boil",
        "blood of the arena",
        "blood reservoir",
        "bloodstalker",
        "bolstered bulwark",
        "cadigan's masterwork",
        "called shots",
        "conductive runes",
        "conduit of the stormy seas",
        "covenant of beidat",
        "covenant of ghorr",
        "covenant of k'tash",
        "dart traps",
        "demon form",
        "demon magus",
        "dominate",
        "dreamer's path",
        "elemental expression",
        "elemental storm",
        "elemental surge",
        "encase in jade",
        "explosive concoction",
        "exsanguinate",
        "ezomyte standard",
        "fervent cry",
        "fire spell on hit",
        "forge of the molten one",
        "fragments of the past",
        "fulminating concoction",
        "herald of chayula",
        "hollow focus",
        "hollow form",
        "hollow resonance",
        "honourbound blade",
        "inevitable agony",
        "into the breach",
        "into the shadows",
        "izaro's prototype",
        "kalguuran standard",
        "karui standard",
        "keeper of the flame",
        "kelari's deception",
        "kelari's judgement",
        "kelari's malediction",
        "kelari, the tainted sands",
        "leylines",
        "liberator's chariot",
        "life remnants",
        "manifest weapon",
        "maraketh standard",
        "meditate",
        "mirage deadeye",
        "moment of vulnerability",
        "navira's fracturing",
        "navira's oasis",
        "navira's well",
        "navira, the last mirage",
        "primal bounty",
        "pyromantic pact",
        "queen's procession",
        "rapid reposition",
        "remnants of kalguur",
        "ritual sacrifice",
        "ruzhan's fury",
        "ruzhan's gambit",
        "ruzhan's reckoning",
        "ruzhan, the blazing sword",
        "sand of the dunes",
        "scapegoat",
        "shattering concoction",
        "sorcery ward",
        "summon infernal hound",
        "summon squire",
        "supporting fire",
        "temper weapon",
        "tempest of the snowy peaks",
        "temporal rift",
        "time freeze",
        "time snap",
        "unbound avatar",
        "vaal standard",
        "virtuous barrier",
        "vivid stampede",
        "void illusion",
        "wild protector",
    }
)

# Priority-1 item/weapon-only granted skills & `SkillGemPlayerDefault*` weapon default attacks (`Data/Gems.lua` `Tier = 0`,
# `Data/Skills/*.lua` `fromItem = true`, `Data/Bases/*.lua`, and `data/poe2db_1.0/`). Excludes dual-source droppable
# gems (`Ember Fusillade`, `Skeletal Sniper`, `Spark`) and support names (`Unleash`) — those require explicit
# `source="Item:..."` when granted by equipment.
ITEM_GRANTED_FREE_SKILLS: frozenset[str] = frozenset(
    {
        "abyssal pact",
        "azmerian swarms",
        "azmerian wolf",
        "basic bolt",
        "batwing brume",
        "black powder blitz",
        "bloodbarrier",
        "bone blast",
        "bow shot",
        "burning effigy",
        "bursting fen toad",
        "cast on block",
        "cast on charm use",
        "cast on melee kill",
        "cast on melee stun",
        "chaos bolt",
        "chaotic surge",
        "coiling bolts",
        "compose requiem",
        "conduit",
        "consecrate",
        "crackling palm",
        "crossbow shot",
        "crushing earth",
        "crushing fear",
        "curse on block",
        "curtain call",
        "dagger stab",
        "dark pact",
        "decompose",
        "discipline",
        "embrace the fall",
        "enervating nova",
        "fangs of agnar",
        "feast of flesh",
        "firebolt",
        "flamewalker",
        "freezing shards",
        "fulmination",
        "future-past",
        "galvanic field",
        "gelid palm",
        "gemini surge",
        "grenade",
        "grisly pyre",
        "harbinger of madness",
        "heart of ice",
        "herald of the royal queen",
        "his foul emergence",
        "his scattering calamity",
        "his vile intrusion",
        "his winnowing flame",
        "ice fragments",
        "icestorm",
        "idle hands",
        "impurity",
        "infernal step",
        "lightning bolt",
        "mace strike",
        "malice",
        "mana drain",
        "maul",
        "midnight zenith",
        "mirror of refraction",
        "mist raven",
        "molten crash",
        "molten shower",
        "parry",
        "phantasmal arrow",
        "pinnacle of power",
        "power siphon",
        "purity of fire",
        "purity of ice",
        "purity of lightning",
        "quarterstaff strike",
        "raise shield",
        "reap",
        "release toxins",
        "requiem",
        "righteous descent",
        "rite of restoration",
        "runic tempering",
        "sanguine revelry",
        "shard of winter",
        "shattering spite",
        "shrapnel trap",
        "shred",
        "sigil of power",
        "skeletal warrior minion",
        "smash to smithereens",
        "soaring midnight",
        "solar orb",
        "soulrend",
        "spear stab",
        "spear throw",
        "spellslinger",
        "spiralling conspiracy",
        "spirit vessel",
        "starborn onslaught",
        "starfall",
        "sword slash",
        "the stars answer",
        "thundergod's wrath",
        "transience",
        "valako's charge",
        "volatile dead",
        "wildwood's gifts",
        "wither",
    }
)

_GRANTED_SOURCE_PREFIXES: tuple[str, ...] = ("item:", "tree:", "ascendancy:")
_GRANTED_SOURCE_EXACT: frozenset[str] = frozenset({"item", "tree", "ascendancy"})
# Removed/legacy dumps in `data/poe2db_1.0/` that lack a `Tier:` line but are NOT granted free skills.
_EXCLUDED_TIERLESS_NON_GRANTED: frozenset[str] = frozenset({"flammability"})


@dataclass(frozen=True)
class SkillBarEntry:
    """Structured skill-bar entry consumed by ``validate_skill_bar_legality``."""

    name: str
    supports: tuple[str, ...] = ()
    level: int | None = None
    quality: int = 0
    enabled: bool = True
    is_ascendancy_granted: bool = False
    source: str = ""
    uses_gemling_alt_quality: bool = False
    claimed_quality_stats: frozenset[str] = frozenset()
    weapon_sets: frozenset[int] = frozenset({1, 2})
    spirit_reservation_override: int | None = None
    spirit_res_mult: float = 1.0
    spirit_inc_res: float = 0.0
    spirit_more_res: float = 1.0
    spirit_inc_eff: float = 0.0
    spirit_more_eff: float = 1.0
    no_reservation_grant: bool = False
    support_level_overrides: Mapping[str, int] | None = None
    support_quality_overrides: Mapping[str, int] | None = None
    note: str = ""


def _parse_level_table(txt: str) -> dict[int, GemLevelReq]:
    """Parse exact per-level ``(req_level, req_str, req_dex, req_int)`` from PoE2DB ``Level Effect``.

    Handles variable-width trailing stat columns (e.g. ``Bloodied_Blade.txt`` where an optional stat column
    disappears at Lv8) by matching leading requirement columns ``(Level, Requires Level, Str?, Dex?, Int?)``
    independently of trailing columns across intrinsic levels 1..20.
    """
    idx = txt.find("Level Effect /")
    if idx == -1:
        return {}
    chunk = txt[idx : idx + 28000]
    lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
    if len(lines) < 3:
        return {}

    # Handle pipe-delimited Markdown Level Effect tables (e.g., `Defiance_Banner.txt`, `Dread_Banner.txt`).
    if lines[1].startswith("|"):
        hdr_cells = [c.strip() for c in lines[1].strip("|").split("|")]
        if len(hdr_cells) < 2 or hdr_cells[0] != "Level" or hdr_cells[1] != "Requires Level":
            return {}
        pipe_attr_indices: dict[str, int] = {
            c.lower(): ci for ci, c in enumerate(hdr_cells[:7]) if c in ("Str", "Dex", "Int")
        }
        out_pipe: dict[int, GemLevelReq] = {}
        prev_req = 0
        prev_attrs = (0, 0, 0)
        for raw_ln in lines[2:]:
            if not raw_ln.startswith("|"):
                break
            cells = [c.strip() for c in raw_ln.strip("|").split("|")]
            if len(cells) < 2 or not cells[0].isdigit():
                continue
            lv = int(cells[0])
            if not (1 <= lv <= 20):
                continue
            if not cells[1].isdigit():
                continue
            req_lv = int(cells[1])
            exp_req = GEM_REQ_LV.get(lv)
            if lv == 1:
                if req_lv not in (0, 1):
                    continue
            elif exp_req is not None:
                if req_lv != exp_req:
                    continue
            elif not (prev_req <= req_lv <= 95):
                continue
            if req_lv < prev_req:
                continue
            vals = {"str": 0, "dex": 0, "int": 0}
            ok_row = True
            for aname, ci in pipe_attr_indices.items():
                if ci >= len(cells) or not cells[ci].isdigit():
                    ok_row = False
                    break
                v_int = int(cells[ci])
                if not (0 <= v_int <= 220):
                    ok_row = False
                    break
                vals[aname] = v_int
            if not ok_row:
                continue
            ps, pd, pi = prev_attrs
            if vals["str"] < ps or vals["dex"] < pd or vals["int"] < pi:
                continue
            out_pipe[lv] = GemLevelReq(lv, req_lv, vals["str"], vals["dex"], vals["int"])
            prev_req = req_lv
            prev_attrs = (vals["str"], vals["dex"], vals["int"])
        return out_pipe

    if len(lines) < 5 or lines[1] != "Level":
        return {}

    # Extract leading header columns (Level, Requires Level, Str?, Dex?, Int?)
    attr_indices: dict[str, int] = {}
    for ci, cname in enumerate(lines[1:7]):
        if cname in ("Str", "Dex", "Int"):
            attr_indices[cname.lower()] = ci
    min_row_len = max([2] + [ci + 1 for ci in attr_indices.values()])

    def _valid_row_at(
        pos: int, expected_lv: int, prev_req: int, prev_attrs: tuple[int, int, int]
    ) -> GemLevelReq | None:
        if pos + min_row_len > len(lines):
            return None
        if lines[pos] != str(expected_lv) or not lines[pos + 1].isdigit():
            return None
        req_lv = int(lines[pos + 1])
        # PoE2 Lv1 gems may list Requires Level 0 or 1; all other levels match GEM_REQ_LV (<= 95, non-decreasing)
        exp_req = GEM_REQ_LV.get(expected_lv)
        if expected_lv == 1:
            if req_lv not in (0, 1):
                return None
        elif exp_req is not None:
            if req_lv != exp_req:
                return None
        elif not (prev_req <= req_lv <= 95):
            return None
        if req_lv < prev_req:
            return None

        vals = {"str": 0, "dex": 0, "int": 0}
        for aname, ci in attr_indices.items():
            tok = lines[pos + ci]
            if not tok.isdigit():
                return None
            v_int = int(tok)
            if not (0 <= v_int <= 220):
                return None
            vals[aname] = v_int
        ps, pd, pi = prev_attrs
        if vals["str"] < ps or vals["dex"] < pd or vals["int"] < pi:
            return None
        return GemLevelReq(expected_lv, req_lv, vals["str"], vals["dex"], vals["int"])

    # Locate the first valid data row (lv0 in 1..20) confirmed by lv0+1 (and lv0+2 if <=20)
    start_pos: int | None = None
    first_req: GemLevelReq | None = None
    first_stride: int = min_row_len
    max_header_scan = min(len(lines) - min_row_len, 90)
    for pos in range(2, max_header_scan):
        ln = lines[pos]
        if not ln.isdigit():
            continue
        lv0 = int(ln)
        if not (1 <= lv0 <= 20):
            continue
        r0 = _valid_row_at(pos, lv0, 0, (0, 0, 0))
        if r0 is None:
            continue
        if lv0 == 20:
            start_pos = pos
            first_req = r0
            break
        # Find next row lv0+1 within plausible column stride
        found_next = False
        for k in range(min_row_len, min(30, len(lines) - pos - min_row_len + 1)):
            r1 = _valid_row_at(pos + k, lv0 + 1, r0.req_level, (r0.req_str, r0.req_dex, r0.req_int))
            if r1 is None:
                continue
            if lv0 + 1 == 20:
                found_next = True
                first_stride = k
                break
            # Confirm lv0+2 exists within +/- 4 columns of stride k (handles variable-width rows!)
            for k2 in range(max(min_row_len, k - 4), min(30, len(lines) - (pos + k) - min_row_len + 1)):
                r2 = _valid_row_at(pos + k + k2, lv0 + 2, r1.req_level, (r1.req_str, r1.req_dex, r1.req_int))
                if r2 is not None:
                    found_next = True
                    first_stride = k
                    break
            if found_next:
                break
        if found_next:
            start_pos = pos
            first_req = r0
            break

    if start_pos is None or first_req is None:
        return {}

    table: dict[int, GemLevelReq] = {first_req.level: first_req}
    cur = start_pos
    prev = first_req
    cur_stride = first_stride

    for exp_lv in range(first_req.level + 1, 21):
        # Search starting at expected stride first (exact match when width is constant), then nearby widths
        candidate_offsets = [cur_stride] + [
            off
            for delta in range(1, 22)
            for off in (cur_stride - delta, cur_stride + delta)
            if min_row_len <= off <= 30
        ]
        matched_pos: int | None = None
        matched_req: GemLevelReq | None = None
        for off in candidate_offsets:
            cand_pos = cur + off
            r = _valid_row_at(cand_pos, exp_lv, prev.req_level, (prev.req_str, prev.req_dex, prev.req_int))
            if r is not None:
                matched_pos = cand_pos
                matched_req = r
                break
        if matched_pos is None or matched_req is None:
            break
        cur_stride = matched_pos - cur
        cur = matched_pos
        prev = matched_req
        table[exp_lv] = matched_req

    return table


_ZERO_BOUND_RANGE_RE = re.compile(r"[+-]?\(\s*(?:0\s*[—–-]\s*\d+(?:\.\d+)?|-\d+(?:\.\d+)?\s*[—–-]\s*0)\s*\)")
_ANY_RANGE_RE = re.compile(r"[+-]?\(\s*-?\d+(?:\.\d+)?\s*[—–-]\s*-?\d+(?:\.\d+)?\s*\)")


def _clean_joined_quality_text(tokens: Sequence[str]) -> str:
    text = " ".join(tokens)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    text = re.sub(r"\s*([—–])\s*", " — ", text)
    text = re.sub(r"\)\s*%", ")%", text)
    text = re.sub(r"\s+([,.:])", r"\1", text)
    return " ".join(text.split())


def _parse_quality_effects(head: str) -> tuple[str, ...]:
    """Extract clean, rejoined quality effect lines under ``Additional Effects From Quality:``."""
    marker = "Additional Effects From Quality:"
    idx = head.find(marker)
    if idx == -1:
        return ()
    tail = head[idx + len(marker) :]
    raw_lines: list[str] = []
    for raw in tail.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith(("Skills can be managed", "Place into a Skill", "Show hidden stats")):
            break
        raw_lines.append(s)

    if not raw_lines:
        return ()

    is_wrapped = any(
        ln in ("—", "–", "(0", "+(0", "-(0")
        or (ln.startswith("(") and ")" not in ln)
        or (ln.startswith("(-") and ")" not in ln)
        or ln.startswith("%")
        for ln in raw_lines[:15]
    )

    if not is_wrapped:
        out: list[str] = []
        for s in raw_lines:
            if out and re.fullmatch(r"[A-Z][A-Za-z -]{2,30}", s) and "%" not in s and not any(ch.isdigit() for ch in s):
                break
            out.append(s)
        return tuple(out)

    # Multi-line HTML dump: coalesce range triples ("(0", "—", "20)") first
    merged_tokens: list[str] = []
    i = 0
    while i < len(raw_lines):
        tok = raw_lines[i]
        if (
            i + 2 < len(raw_lines)
            and ("(" in tok and ")" not in tok)
            and raw_lines[i + 1] in ("—", "–", "-")
            and ")" in raw_lines[i + 2]
        ):
            merged_tokens.append(f"{tok} — {raw_lines[i + 2]}")
            i += 3
        else:
            merged_tokens.append(tok)
            i += 1

    # Walk tokens into complete quality effect statements, stopping before any sub-skill section
    effects: list[str] = []
    cur_buf: list[str] = []
    cur_has_zero_range = False
    subskill_markers = ("Critical Hit", "Attack Damage:", "Attack Time:", "Cast Time:", "Cost:", "Mana")

    for idx_t, tok in enumerate(merged_tokens):
        if any(tok.startswith(sm) for sm in subskill_markers):
            # Drop any trailing sub-skill title already buffered after the last completed effect
            if cur_buf and not cur_has_zero_range:
                cur_buf.clear()
            break

        has_any_range = bool(_ANY_RANGE_RE.search(tok))
        has_zero_range = bool(_ZERO_BOUND_RANGE_RE.search(tok))
        # A non-zero-anchored range (e.g. "(41 — 47)") or bare numeric stat right after a title indicates a sub-skill
        if has_any_range and not has_zero_range:
            if cur_buf and not cur_has_zero_range:
                cur_buf.clear()
            elif cur_buf and cur_has_zero_range:
                while (
                    len(cur_buf) > 1
                    and not _ZERO_BOUND_RANGE_RE.search(cur_buf[-1])
                    and cur_buf[-1] in ("have", "Supported", "Curses", "Curse", "deal", "deals", "gains", "grants")
                ):
                    cur_buf.pop()
            break

        # Detect sub-skill header: after finishing a zero-range effect, a capitalized header followed by a bare
        # number (e.g. "Ambushing", "40", "% more") or sub-skill stat header marks the end of Quality effects
        if cur_has_zero_range and idx_t + 1 < len(merged_tokens):
            nxt = merged_tokens[idx_t + 1]
            if (
                re.fullmatch(r"[A-Z][A-Za-z -]{2,30}", tok)
                and not tok.startswith(("Buff", "Grants", "Gains", "Marked", "Supported", "Consumes", "Explosion"))
                and (
                    re.fullmatch(r"[+-]?\d+(?:\.\d+)?%?", nxt)
                    or any(nxt.startswith(sm) for sm in subskill_markers)
                    or (bool(_ANY_RANGE_RE.search(nxt)) and not bool(_ZERO_BOUND_RANGE_RE.search(nxt)))
                )
            ):
                effects.append(_clean_joined_quality_text(cur_buf))
                cur_buf = []
                cur_has_zero_range = False
                break

        # Start a new quality effect when current buffer already completed a zero-anchored range and a new
        # effect opener appears (another zero-anchored range, or a capitalized clause starter when next tokens
        # contain another zero-anchored range)
        if cur_has_zero_range:
            starts_new_range = has_zero_range
            starts_new_clause = (
                bool(re.match(r"^[A-Z]", tok))
                and tok
                not in (
                    "Cold",
                    "Fire",
                    "Lightning",
                    "Chaos",
                    "Physical",
                    "Elemental",
                    "Attack",
                    "Spell",
                    "Melee",
                    "Projectile",
                    "Area",
                    "Life",
                    "Mana",
                    "Energy",
                    "Shield",
                    "Evasion",
                    "Armour",
                    "Spirit",
                    "Flask",
                    "Charge",
                    "Frenzy",
                    "Power",
                    "Endurance",
                    "Blood",
                    "Corrupted",
                    "Heavy",
                    "Stun",
                    "Shock",
                    "Freeze",
                    "Chill",
                    "Ignite",
                    "Poison",
                    "Bleed",
                    "Bleeding",
                    "Reservation",
                    "Efficiency",
                    "Speed",
                    "Damage",
                    "Duration",
                    "Chance",
                    "Critical",
                    "Hit",
                    "Hits",
                    "Effect",
                    "Curse",
                    "Curses",
                )
                and any(_ZERO_BOUND_RANGE_RE.search(t) for t in merged_tokens[idx_t + 1 : idx_t + 7])
            )
            if starts_new_range or starts_new_clause:
                effects.append(_clean_joined_quality_text(cur_buf))
                cur_buf = [tok]
                cur_has_zero_range = has_zero_range
                continue

        cur_buf.append(tok)
        if has_zero_range:
            cur_has_zero_range = True

    if cur_buf and cur_has_zero_range:
        effects.append(_clean_joined_quality_text(cur_buf))

    return tuple(effects)


def _parse_header_tags(head: str, name: str) -> tuple[str, ...]:
    """Extract gem tag line(s) right after the gem title in the PoE2DB stat card."""
    header_prefixes = (
        "Tier:",
        "Level:",
        "Cost",
        "Category",
        "Requires:",
        "Reservation:",
        "Support Requirements",
    )
    lines = [ln.strip() for ln in head.splitlines() if ln.strip()]
    tags: list[str] = []
    start_idx = -1
    fallback_idx = -1
    name_norm = _norm_key(name)
    for i in range(1, len(lines)):
        if _norm_key(lines[i]) != name_norm:
            continue
        if fallback_idx == -1:
            fallback_idx = i + 1
        has_header_field = False
        for ln in lines[i + 1 : i + 25]:
            if any(ln.startswith(p) for p in header_prefixes):
                has_header_field = True
                break
            if ln.endswith(".") or ln == "Show hidden stats":
                break
        if has_header_field:
            start_idx = i + 1
            break
    if start_idx == -1:
        start_idx = fallback_idx
    if start_idx == -1:
        return ()
    for ln in lines[start_idx : start_idx + 24]:
        if any(ln.startswith(p) for p in header_prefixes):
            break
        if ln.endswith(".") or len(ln) > 120:
            break
        if '">' in ln:
            tags.clear()
            continue
        if _norm_key(ln) == name_norm:
            continue
        for part in ln.split(","):
            tok = part.strip()
            if tok and tok not in tags:
                tags.append(tok)
    return tuple(tags)


def _parse_supported_by(txt: str, bt_end: int | None = None) -> frozenset[str]:
    """Extract normalized lowercase support gem names listed under the primary variant's PoE2DB ``Supported By /N``."""
    if bt_end is None:
        m_bt = _BASETYPE_RE.search(txt)
        bt_end = m_bt.end() if m_bt else -1
    idx = txt.find("Supported By /", bt_end) if bt_end >= 0 else -1
    if idx == -1:
        idx = txt.rfind("Supported By /")
    if idx == -1:
        return frozenset()
    sec = txt[idx:]
    stop_positions = []
    for marker in (
        "\nCommunity Wiki",
        "\nEdit\n",
        "\nWikis Content",
        "\nPrivacy Policy",
        "\nShow hidden stats",
        "\nLevel Effect /",
        "\nBaseType\n",
        "\nSupported By /",
        "\nVersion history /",
    ):
        pos = sec.find(marker, 1)
        if pos != -1:
            stop_positions.append(pos)
    for pat in (r"\n[^\n]+Monster\s*/\d+", r"\nLevel:\s*\(?\d+", r"\n[^\n]*Ref\s*/\d+"):
        if (
            (pat.startswith(r"\n[^\n]+Monster") and "Monster" not in sec)
            or (pat.startswith(r"\nLevel:") and "\nLevel:" not in sec)
            or (pat.startswith(r"\n[^\n]*Ref") and "Ref" not in sec)
        ):
            continue
        m_stop = re.search(pat, sec[1:])
        if m_stop:
            stop_positions.append(m_stop.start() + 1)
    if stop_positions:
        sec = sec[: min(stop_positions)]

    lines = [ln.strip() for ln in sec.splitlines()[1:] if ln.strip()]
    out: set[str] = set()
    for i, ln in enumerate(lines):
        if "Tier:" in ln:
            m1 = _SUP_BY_TIER_RE.match(ln)
            if m1:
                out.add(_norm_key(m1.group(1)))
                continue
        if "Supports" in ln and not ln.startswith("Supports"):
            m2 = _SUP_BY_INLINE_RE.match(ln)
            if m2:
                out.add(_norm_key(m2.group(1)))
                continue
        norm_ln = _norm_key(ln)
        if norm_ln in SUPPORT_GEM_FAMILIES:
            out.add(norm_ln)
            continue
        if i + 1 < len(lines) and not ln.startswith(("Supports", "Tier:", "Requires:", "Cannot ")):
            nxt = lines[i + 1]
            if nxt.startswith(("Tier:", "Supports")) and len(ln) <= 55 and not ln.endswith((".", ",")):
                out.add(norm_ln)
    return frozenset(out)


def _parse_gem_file(fp: Path, lineage_set: frozenset[str]) -> GemMeta | None:
    if fp.stem.endswith(("_kw", "_tw")):
        return None
    txt = fp.read_text(encoding="utf-8", errors="ignore")
    all_ids = tuple(sorted({m for m in _GEM_META_ID_RE.findall(txt) if "Unique" not in m}))
    if not all_ids:
        return None

    first_bt = _BASETYPE_RE.search(txt)
    if not first_bt:
        return None
    gem_bt_matches = [
        m
        for m in _BASETYPE_RE.finditer(txt)
        if (mc := _CLASS_RE.search(txt, m.end(), m.end() + 120))
        and mc.group(1).strip() in ("Skill Gems", "Support Gems")
    ]
    m_bt = gem_bt_matches[0] if gem_bt_matches else first_bt
    name = m_bt.group(1).strip()
    has_preceding_item_block = m_bt.start() > first_bt.start()

    m_cls = _CLASS_RE.search(txt, m_bt.end()) if has_preceding_item_block else _CLASS_RE.search(txt)
    gem_class = m_cls.group(1).strip() if m_cls else ("Support Gems" if "Support" in all_ids[0] else "Skill Gems")
    is_support = gem_class == "Support Gems" or "Support" in all_ids[0].split("/")[-1]

    if name in _INNATE_PREFERRED_IDS and _INNATE_PREFERRED_IDS[name] in all_ids:
        primary_id = _INNATE_PREFERRED_IDS[name]
    else:
        m_it = _ITEMTYPE_RE.search(txt, m_bt.end()) if has_preceding_item_block else _ITEMTYPE_RE.search(txt)
        primary_id = m_it.group(1) if (m_it and m_it.group(1) in all_ids) else all_ids[0]

    gem_txt = txt[first_bt.end() :] if has_preceding_item_block else txt
    head = gem_txt.split("Show hidden stats", 1)[0]
    m_tier = _TIER_RE.search(head)
    m_rlv = _REQ_LV_RE.search(head)
    m_res = _RES_RE.search(head)
    m_ares = _ADD_RES_RE.search(head)
    m_cm = _COST_MULT_RE.search(head)
    m_cat = _CATEGORY_RE.search(head)
    m_sreq = _SUP_REQ_RE.search(head)

    rs = rd = ri = 0
    if m_sreq:
        s_txt = m_sreq.group(1)
        rs = sum(int(x) for x in re.findall(r"\+(\d+)\s*Str", s_txt))
        rd = sum(int(x) for x in re.findall(r"\+(\d+)\s*Dex", s_txt))
        ri = sum(int(x) for x in re.findall(r"\+(\d+)\s*Int", s_txt))

    cats = tuple(c.strip() for c in m_cat.group(1).split(",") if c.strip()) if m_cat else ()
    tags = _parse_header_tags(head, name)
    is_lineage = is_support and (
        ("Lineage" in tags) or bool(re.search(r"(?:^|\n)Lineage(?:\n|$)", head)) or (_norm_key(name) in lineage_set)
    )
    level_table = {} if is_support else _parse_level_table(txt)
    min_lv = min(level_table) if level_table else 1
    req_lv = int(m_rlv.group(1)) if m_rlv else (level_table[min_lv].req_level if level_table else None)
    quality_effects = _parse_quality_effects(head)
    supported_by = frozenset() if is_support else _parse_supported_by(txt, bt_end=m_bt.end())
    m_st = (
        (_SKILL_TYPES_RE.search(txt, m_bt.end()) if has_preceding_item_block else _SKILL_TYPES_RE.search(txt))
        if not is_support
        else None
    )
    skill_types = tuple(t.strip() for t in m_st.group(1).split(",") if t.strip()) if m_st else ()

    return GemMeta(
        name=name,
        metadata_id=primary_id,
        all_metadata_ids=all_ids,
        is_support=is_support,
        gem_class=gem_class,
        source_file=fp.name,
        tier=int(m_tier.group(1)) if m_tier else None,
        min_level=min_lv,
        req_level=req_lv,
        reservation_spirit=int(m_res.group(1)) if m_res else 0,
        additional_reservation_spirit=int(m_ares.group(1)) if m_ares else 0,
        cost_multiplier_pct=int(m_cm.group(1)) if m_cm else None,
        categories=cats,
        tags=tags,
        skill_types=skill_types,
        is_lineage=is_lineage,
        support_req_str=rs,
        support_req_dex=rd,
        support_req_int=ri,
        level_table=level_table,
        quality_effects=quality_effects,
        supported_by=supported_by,
    )


# GGPK-extracted PoE2 1.0 gems absent as standalone `.txt` dumps in `data/poe2db_1.0/`
# (Priority 1 verified via upstream `PathOfBuilding-PoE2` `Data/Gems.lua` + `Data/Skills/sup_*.lua`
# and cross-checked in `data/poe2db_1.0/Shadow_Assault.txt:487`).
_GGPK_SUPPLEMENTAL_GEMS: tuple[GemMeta, ...] = (
    GemMeta(
        name="Enfeeble",
        metadata_id="Metadata/Items/Gems/SkillGemEnfeeble",
        all_metadata_ids=(
            "Metadata/Items/Gems/SkillGemEnfeeble",
            "Metadata/Items/Gem/SkillGemEnfeeble",
        ),
        is_support=False,
        gem_class="Skill Gems",
        source_file="GGPK:Gems.lua:947-961,act_int.lua:6896-6931",
        tier=3,
        min_level=3,
        req_level=6,
        tags=("Spell", "AoE", "Duration", "Curse", "Repeatable"),
        skill_types=(
            "Spell",
            "Area",
            "Duration",
            "Totemable",
            "Multicastable",
            "Triggerable",
            "Cascadable",
            "AppliesCurse",
            "Unleashable",
            "AreaSpell",
            "UsableWhileMoving",
            "Necrotic",
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=0,
                req_int=GEM_SINGLE_ATTR[lv],
            )
            for lv in range(3, 21)
        },
    ),
    GemMeta(
        name="Temporal Chains",
        metadata_id="Metadata/Items/Gems/SkillGemTemporalChains",
        all_metadata_ids=(
            "Metadata/Items/Gems/SkillGemTemporalChains",
            "Metadata/Items/Gem/SkillGemTemporalChains",
        ),
        is_support=False,
        gem_class="Skill Gems",
        source_file="GGPK:Gems.lua:917-946,act_int.lua:22408-22443",
        tier=7,
        min_level=7,
        req_level=22,
        tags=("Spell", "AoE", "Duration", "Curse", "Repeatable"),
        skill_types=(
            "Spell",
            "Area",
            "Duration",
            "Totemable",
            "Multicastable",
            "Triggerable",
            "Cascadable",
            "AppliesCurse",
            "Unleashable",
            "AreaSpell",
            "UsableWhileMoving",
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=0,
                req_int=GEM_SINGLE_ATTR[lv],
            )
            for lv in range(7, 21)
        },
    ),
    GemMeta(
        name="Elemental Confluence",
        metadata_id="Metadata/Items/Gems/SupportGemPrimalArmamentThree",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemPrimalArmamentThree",
            "Metadata/Items/Gems/SkillGemElementalArmamentSupportThree",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:12232-12248,sup_str.lua:3198-3228",
        tier=5,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=120,
        categories=("Elemental Armament",),
        tags=("Support", "Attack"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Attrition",
        metadata_id="Metadata/Items/Gem/SkillGemAttrition",
        all_metadata_ids=(
            "Metadata/Items/Gem/SkillGemAttrition",
            "Metadata/Items/Gems/SkillGemAttrition",
        ),
        is_support=False,
        gem_class="Skill Gems",
        source_file="GGPK:Gems.lua:12542-12561,act_str.lua:1185-1230",
        tier=4,
        min_level=4,
        req_level=10,
        reservation_spirit=30,
        tags=("Persistent", "Buff"),
        skill_types=("OngoingSkill", "HasReservation", "Buff", "Persistent", "AttackInPlace"),
        supported_by=frozenset(
            {
                "arbiter's reach",
                "atmospheric mana",
                "atziri's communion",
                "cannibalism i",
                "cannibalism ii",
                "clarity i",
                "clarity ii",
                "cool headed",
                "dialla's desire",
                "direstrike i",
                "direstrike ii",
                "healing runes",
                "her declaration",
                "herbalism i",
                "herbalism ii",
                "mysticism i",
                "mysticism ii",
                "precision i",
                "precision ii",
                "puppet master i",
                "puppet master ii",
                "seraph's heart",
                "strong hearted",
                "thornskin i",
                "thornskin ii",
                "uhtred's augury",
                "uhtred's exodus",
                "uhtred's omen",
                "upwelling i",
                "upwelling ii",
                "uruk's smelting",
                "vitality i",
                "vitality ii",
                "warm blooded",
            }
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=GEM_DUAL_ATTR[lv],
                req_dex=GEM_DUAL_ATTR[lv],
                req_int=0,
            )
            for lv in range(4, 22)
        },
    ),
    GemMeta(
        name="Blood Rage",
        metadata_id="Metadata/Items/Gems/SkillGemBloodRage",
        all_metadata_ids=("Metadata/Items/Gems/SkillGemBloodRage",),
        is_support=False,
        gem_class="Skill Gems",
        source_file="GGPK:Gems.lua:24696-24714,act_str.lua:BloodRagePlayer",
        tier=7,
        min_level=7,
        req_level=22,
        reservation_spirit=0,
        tags=("Buff", "Cooldown"),
        skill_types=(
            "OngoingSkill",
            "Buff",
            "UsableWhileMoving",
            "HasUsageCondition",
            "GeneratesCharges",
            "Cooldown",
        ),
        supported_by=frozenset(
            {
                "atalui's bloodletting",
                "atziri's impatience",
                "charge profusion i",
                "charge profusion ii",
                "cooldown recovery i",
                "cooldown recovery ii",
                "delayed gratification",
                "dialla's desire",
                "efficiency i",
                "efficiency ii",
                "greatwolf's bane",
                "lifetap",
                "mobility",
                "reprieve",
                "second wind i",
                "second wind ii",
                "second wind iii",
                "uhtred's augury",
                "uhtred's constellation",
                "uhtred's exodus",
                "uhtred's omen",
                "uhtred's rite",
                "uruk's smelting",
            }
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=GEM_DUAL_ATTR[lv],
                req_dex=GEM_DUAL_ATTR[lv],
                req_int=0,
            )
            for lv in range(7, 22)
        },
    ),
    GemMeta(
        name="Cast on Critical",
        metadata_id="Metadata/Items/Gems/SkillGemCastOnCritical",
        all_metadata_ids=(
            "Metadata/Items/Gems/SkillGemCastOnCritical",
            "Metadata/Items/Gems/SkillGemCastOnCriticalStrike",
        ),
        is_support=False,
        gem_class="Meta Skill Gem",
        source_file="GGPK:Gems.lua,act_int.lua:MetaCastOnCritPlayer",
        tier=14,
        min_level=14,
        req_level=58,
        reservation_spirit=100,
        tags=("Buff", "Persistent", "Trigger", "Meta"),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=0,
                req_int=GEM_SINGLE_ATTR[lv],
            )
            for lv in range(14, 22)
        },
    ),
    GemMeta(
        name="Cast on Elemental Ailment",
        metadata_id="Metadata/Items/Gems/SkillGemCastOnElementalAilment",
        all_metadata_ids=("Metadata/Items/Gems/SkillGemCastOnElementalAilment",),
        is_support=False,
        gem_class="Meta Skill Gem",
        source_file="GGPK:Gems.lua,act_int.lua:MetaCastOnElementalAilmentPlayer",
        tier=14,
        min_level=14,
        req_level=58,
        reservation_spirit=100,
        tags=("Buff", "Persistent", "Trigger", "Lightning", "Cold", "Fire", "Meta"),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=0,
                req_int=GEM_SINGLE_ATTR[lv],
            )
            for lv in range(14, 22)
        },
    ),
    GemMeta(
        name="Comet",
        metadata_id="Metadata/Items/Gems/SkillGemComet",
        all_metadata_ids=("Metadata/Items/Gems/SkillGemComet",),
        is_support=False,
        gem_class="Skill Gems",
        source_file="GGPK:Gems.lua,act_int.lua:CometPlayer",
        tier=11,
        min_level=11,
        req_level=41,
        reservation_spirit=0,
        tags=("Spell", "AoE", "Cold", "Repeatable"),
        skill_types=("Spell", "Hit", "Area", "Triggerable", "Cold", "Cascadable", "AreaSpell", "Invokable"),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=0,
                req_int=GEM_SINGLE_ATTR[lv],
            )
            for lv in range(11, 22)
        },
    ),
    GemMeta(
        name="Reaper's Invocation",
        metadata_id="Metadata/Items/Gem/SkillGemReapersInvocation",
        all_metadata_ids=("Metadata/Items/Gem/SkillGemReapersInvocation",),
        is_support=False,
        gem_class="Meta Skill Gem",
        source_file="GGPK:Gems.lua,act_int.lua:MetaReapersInvocationPlayer",
        tier=14,
        min_level=14,
        req_level=58,
        reservation_spirit=30,
        tags=("Buff", "Persistent", "Trigger", "Invocation", "Meta"),
        skill_types=(
            "HasReservation",
            "OngoingSkill",
            "Meta",
            "Persistent",
            "Buff",
            "Invocation",
            "TriggersOtherSkill",
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=GEM_DUAL_ATTR[lv],
                req_int=GEM_DUAL_ATTR[lv],
            )
            for lv in range(14, 22)
        },
    ),
    GemMeta(
        name="Frozen Spite",
        metadata_id="Metadata/Items/Gem/SupportGemFrozenSpite",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemFrozenSpite",
            "Metadata/Items/Gems/SkillGemFrozenSpiteSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:SupportFrozenSpitePlayer",
        tier=2,
        min_level=1,
        req_level=None,
        categories=("Frozen Spite",),
        tags=("Support", "Trigger", "Projectile", "AoE", "Cold", "Fragment"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=5,
        support_req_int=0,
    ),
    GemMeta(
        name="Inner Rage",
        metadata_id="Metadata/Items/Gems/SupportGemInnerRage",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemInnerRage",
            "Metadata/Items/Gems/SkillGemDeathsFurySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:26546-26561,sup_str.lua:10327-10356",
        tier=5,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=110,
        categories=("Inner Rage",),
        tags=("Support",),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Stoicism I",
        metadata_id="Metadata/Items/Gem/SupportGemStoicism",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemStoicism",
            "Metadata/Items/Gems/SkillGemStoicismSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:SupportStoicismPlayer",
        tier=3,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=None,
        categories=("Stoicism",),
        tags=("Support",),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Rageforged I",
        metadata_id="Metadata/Items/Gem/SupportGemRageforged",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemRageforged",
            "Metadata/Items/Gems/SkillGemRageforgedSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:SupportRageforgedPlayer",
        tier=4,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=None,
        categories=("Rageforged",),
        tags=("Support",),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Impaling Blade II",
        metadata_id="Metadata/Items/Gems/SupportGemImpalingBladeTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemImpalingBladeTwo",
            "Metadata/Items/Gems/SkillGemImpalingBladeSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:24832-24855,sup_dex.lua:7267-7410",
        tier=3,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=110,
        categories=("Impaling Blade",),
        tags=("Support", "Attack", "Trigger", "Melee", "Strike", "AoE"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=5,
        support_req_int=0,
    ),
    GemMeta(
        name="Execute I",
        metadata_id="Metadata/Items/Gems/SupportGemExecute",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemExecute",
            "Metadata/Items/Gems/SkillGemExecuteSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:SupportExecutePlayer",
        tier=1,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=110,
        categories=("Execute",),
        tags=("Support",),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Lifetap",
        metadata_id="Metadata/Items/Gems/SupportGemLifetap",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemLifetap",
            "Metadata/Items/Gems/SkillGemBloodMagicSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:SupportBloodMagicPlayer",
        tier=2,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=None,
        categories=("Lifetap",),
        tags=("Support",),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Stomping Ground",
        metadata_id="Metadata/Items/Gem/SupportGemStompingGround",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemStompingGround",
            "Metadata/Items/Gems/SkillGemStompingGroundSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:10970,sup_str.lua:SupportStompingGroundPlayer",
        tier=1,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=None,
        categories=("Stomping Ground",),
        tags=("Attack", "Trigger", "AoE"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Abundant Remnants I",
        metadata_id="Metadata/Items/Gems/SupportGemAdditionalRemnant",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemAdditionalRemnant",
            "Metadata/Items/Gems/SkillGemAdditionalRemnantSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:23481-23498,sup_int.lua:SupportAdditionalRemnantPlayer",
        tier=2,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Abundant Remnants",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Abundant Remnants II",
        metadata_id="Metadata/Items/Gems/SupportGemAdditionalRemnantTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemAdditionalRemnantTwo",
            "Metadata/Items/Gems/SkillGemAdditionalRemnantTwoSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:23499-23516,sup_int.lua:SupportAdditionalRemnantTwoPlayer",
        tier=4,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Abundant Remnants",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Harmonic Remnants I",
        metadata_id="Metadata/Items/Gem/SupportGemDissipate",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemDissipate",
            "Metadata/Items/Gems/SkillGemFleetingRemnantsSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:14334-14351,sup_int.lua:SupportFleetingRemnantsPlayer",
        tier=2,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Harmonic Remnants",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Harmonic Remnants II",
        metadata_id="Metadata/Items/Gem/SupportGemDissipateTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemDissipateTwo",
            "Metadata/Items/Gems/SkillGemFleetingRemnantsSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:14352-14369,sup_int.lua:SupportFleetingRemnantsPlayerTwo",
        tier=3,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Harmonic Remnants",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Remnant Potency",
        metadata_id="Metadata/Items/Gem/SupportGemInterlude",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemInterlude",
            "Metadata/Items/Gems/SkillGemRemnantPotencySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15280-15297,sup_str.lua:SupportInterludePlayer",
        tier=3,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Remnant Potency",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Remnant Resonance",
        metadata_id="Metadata/Items/Gem/SupportGemInterludeTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemInterludeTwo",
            "Metadata/Items/Gems/SkillGemRemnantPotencySupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15298-15315,sup_str.lua:SupportInterludePlayerTwo",
        tier=5,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Remnant Potency",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Mana Remnants",
        metadata_id="Metadata/Items/Gem/SkillGemManaRemnants",
        all_metadata_ids=(
            "Metadata/Items/Gem/SkillGemManaRemnants",
            "Metadata/Items/Gems/SkillGemManaRemnants",
        ),
        is_support=False,
        gem_class="Spirit Gems",
        source_file="GGPK:Gems.lua:7089-7109,act_int.lua:ManaRemnantsPlayer",
        tier=4,
        min_level=4,
        req_level=10,
        reservation_spirit=30,
        tags=("Buff", "Persistent", "Remnant"),
        skill_types=(
            "Buff",
            "HasReservation",
            "TotemCastsAlone",
            "OngoingSkill",
            "Persistent",
            "GeneratesRemnants",
            "AttackInPlace",
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=0,
                req_int=GEM_SINGLE_ATTR[lv],
            )
            for lv in range(4, 22)
        },
        quality_effects=("+(0 — 40) to Mana gained per Remnant (+2 per 1% Quality)",),
        supported_by=frozenset(
            {
                "abundant remnants i",
                "abundant remnants ii",
                "arbiter's reach",
                "atmospheric mana",
                "atziri's communion",
                "cannibalism i",
                "cannibalism ii",
                "clarity i",
                "clarity ii",
                "cool headed",
                "direstrike i",
                "direstrike ii",
                "harmonic remnants i",
                "harmonic remnants ii",
                "healing runes",
                "her declaration",
                "herbalism i",
                "herbalism ii",
                "khatal's rejuvenation",
                "magnetic remnants",
                "mysticism i",
                "mysticism ii",
                "precision i",
                "precision ii",
                "puppet master i",
                "puppet master ii",
                "remnant potency",
                "remnant potency iii",
                "remnant resonance",
                "selfless remnants",
                "seraph's heart",
                "strong hearted",
                "thornskin i",
                "thornskin ii",
                "uhtred's augury",
                "uhtred's exodus",
                "uhtred's omen",
                "upwelling i",
                "upwelling ii",
                "vitality i",
                "vitality ii",
                "warm blooded",
            }
        ),
    ),
    GemMeta(
        name="Magnetic Remnants",
        metadata_id="Metadata/Items/Gem/SupportGemMagnetism",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemMagnetism",
            "Metadata/Items/Gems/SkillGemMagneticRemnantsSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15809-15825,sup_int.lua:SupportMagneticRemnantsPlayer",
        tier=None,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=110,
        categories=("Magnetism",),
        tags=("Support",),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Atmospheric Mana",
        metadata_id="Metadata/Items/Gems/SupportGemAtmosphericMana",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemAtmosphericMana",
            "Metadata/Items/Gems/SkillGemAtmosphericManaSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:23564-23582,sup_int.lua:SupportAtmosphericManaPlayer",
        tier=5,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=30,
        cost_multiplier_pct=100,
        categories=("Atmospheric Mana",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Direstrike I",
        metadata_id="Metadata/Items/Gem/SupportGemDireStrike",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemDireStrike",
            "Metadata/Items/Gems/SkillGemDirestrikeSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16120-16138,sup_str.lua:SupportDirestrikePlayer",
        tier=2,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=20,
        cost_multiplier_pct=100,
        categories=("Direstrike",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Direstrike II",
        metadata_id="Metadata/Items/Gem/SupportGemDireStrikeTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemDireStrikeTwo",
            "Metadata/Items/Gems/SkillGemDirestrikeSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16139-16157,sup_str.lua:SupportDirestrikePlayerTwo",
        tier=4,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=40,
        cost_multiplier_pct=100,
        categories=("Direstrike",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Healing Runes",
        metadata_id="Metadata/Items/Gems/SupportGemHealingRunes",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemHealingRunes",
            "Metadata/Items/Gems/SkillGemHealingRunesSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:22482-22500,other.lua:SupportHealingRunesPlayer",
        tier=None,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=10,
        cost_multiplier_pct=100,
        categories=("Healing Runes",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Khatal's Rejuvenation",
        metadata_id="Metadata/Items/Gem/SupportGemKhatalsRejuvenation",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemKhatalsRejuvenation",
            "Metadata/Items/Gems/SkillGemKhatalsRejuvenationSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:19251-19269,sup_int.lua:SupportKhatalsRejuvenationPlayer",
        tier=None,
        min_level=1,
        req_level=65,
        cost_multiplier_pct=120,
        categories=("Khatal's Rejuvenation",),
        tags=("Support", "Lineage", "Remnant"),
        is_lineage=True,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Mysticism I",
        metadata_id="Metadata/Items/Gem/SupportGemMysticism",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemMysticism",
            "Metadata/Items/Gems/SkillGemMysticismSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16082-16100,sup_int.lua:SupportMysticismPlayer",
        tier=2,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=15,
        cost_multiplier_pct=100,
        categories=("Mysticism",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Mysticism II",
        metadata_id="Metadata/Items/Gem/SupportGemMysticismTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemMysticismTwo",
            "Metadata/Items/Gems/SkillGemMysticismSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16101-16119,sup_int.lua:SupportMysticismPlayerTwo",
        tier=4,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=30,
        cost_multiplier_pct=100,
        categories=("Mysticism",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Puppet Master I",
        metadata_id="Metadata/Items/Gems/SupportGemPuppetMaster",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemPuppetMaster",
            "Metadata/Items/Gems/SkillGemPuppetMasterSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:23907-23925,sup_int.lua:SupportPuppetMasterPlayer",
        tier=2,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=15,
        cost_multiplier_pct=100,
        categories=("Puppet Master",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Puppet Master II",
        metadata_id="Metadata/Items/Gems/SupportGemPuppetMasterTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemPuppetMasterTwo",
            "Metadata/Items/Gems/SkillGemPuppetMasterTwoSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:23926-23944,sup_int.lua:SupportPuppetMasterTwoPlayer",
        tier=4,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=30,
        cost_multiplier_pct=100,
        categories=("Puppet Master",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Remnant Potency III",
        metadata_id="Metadata/Items/Gem/SupportGemInterludeThree",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemInterludeThree",
            "Metadata/Items/Gems/SkillGemRemnantPotencySupportThree",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15316-15333,sup_str.lua:SupportInterludePlayerThree",
        tier=None,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Remnant Potency",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("GeneratesRemnants",),
    ),
    GemMeta(
        name="Selfless Remnants",
        metadata_id="Metadata/Items/Gem/SupportGemFigurehead",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemFigurehead",
            "Metadata/Items/Gems/SkillGemSelflessRemnantsSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15262-15279,sup_str.lua:SupportSelflessRemnantsPlayer",
        tier=5,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Selfless Remnants",),
        tags=("Support", "Remnant"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("GeneratesRemnants",),
        support_exclude_skill_types=("RemnantCannotBeShared",),
    ),
    GemMeta(
        name="Seraph's Heart",
        metadata_id="Metadata/Items/Gem/SupportGemSeraphsHeart",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemSeraphsHeart",
            "Metadata/Items/Gems/SkillGemSeraphsHeartSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:21126-21145,other.lua:SupportSeraphsHeartPlayer",
        tier=None,
        min_level=1,
        req_level=65,
        additional_reservation_spirit=45,
        cost_multiplier_pct=100,
        categories=("Seraph's Heart",),
        tags=("Support", "Lineage", "Buff", "Persistent"),
        is_lineage=True,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Strong Hearted",
        metadata_id="Metadata/Items/Gem/SupportGemStrongHearted",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemStrongHearted",
            "Metadata/Items/Gems/SkillGemStrongHeartedSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16234-16252,sup_int.lua:SupportStrongHeartedPlayer",
        tier=3,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=15,
        cost_multiplier_pct=100,
        categories=("Strong Hearted",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Thornskin I",
        metadata_id="Metadata/Items/Gem/SupportGemThornskin",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemThornskin",
            "Metadata/Items/Gems/SkillGemThornskinSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16044-16062,sup_str.lua:SupportThornskinPlayer",
        tier=2,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=20,
        cost_multiplier_pct=100,
        categories=("Thornskin",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Thornskin II",
        metadata_id="Metadata/Items/Gem/SupportGemThornskinTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemThornskinTwo",
            "Metadata/Items/Gems/SkillGemThornskinSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16063-16081,sup_str.lua:SupportThornskinPlayerTwo",
        tier=4,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=40,
        cost_multiplier_pct=100,
        categories=("Thornskin",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Upwelling I",
        metadata_id="Metadata/Items/Gem/SupportGemUpwelling",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemUpwelling",
            "Metadata/Items/Gems/SkillGemUpwellingSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16158-16176,sup_int.lua:SupportUpwellingPlayer",
        tier=None,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=15,
        cost_multiplier_pct=100,
        categories=("Upwellling",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Upwelling II",
        metadata_id="Metadata/Items/Gem/SupportGemUpwellingTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemUpwellingTwo",
            "Metadata/Items/Gems/SkillGemUpwellingSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16177-16195,sup_int.lua:SupportUpwellingPlayerTwo",
        tier=None,
        min_level=1,
        req_level=None,
        additional_reservation_spirit=30,
        cost_multiplier_pct=100,
        categories=("Upwellling",),
        tags=("Support", "Buff", "Persistent"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Persistent", "Buff", "AND"),
    ),
    GemMeta(
        name="Blazing Critical",
        metadata_id="Metadata/Items/Gems/SupportGemBlazingCritical",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemBlazingCritical",
            "Metadata/Items/Gems/SkillGemBlazingCriticalSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:20520-20539,sup_int.lua:SupportBlazingCriticalPlayer",
        tier=4,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Blazing Critical",),
        tags=("Support", "Attack", "Fire", "Duration"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Hit",),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
        support_add_skill_types=("Duration",),
    ),
    GemMeta(
        name="Vampirism",
        metadata_id="Metadata/Items/Gems/SupportGemVampirism",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemVampirism",
            "Metadata/Items/Gems/SkillGemVampirismSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:23341-23360,sup_dex.lua:SupportVampirismPlayer",
        tier=1,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=120,
        categories=("Boosted Strike",),
        tags=("Support", "Attack", "Melee", "Strike"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=5,
        support_req_int=0,
        support_require_skill_types=("Strike",),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
    ),
    GemMeta(
        name="Ancestral Advantage",
        metadata_id="Metadata/Items/Gems/SupportGemAncestralAdvantage",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemAncestralAdvantage",
            "Metadata/Items/Gems/SkillGemAncestralAdvantageSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:23445-23463,sup_str.lua:SupportAncestralAdvantagePlayer",
        tier=3,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=100,
        categories=("Ancestral Advantage",),
        tags=("Support", "Attack", "Melee"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("SkillConsumesParried",),
    ),
    GemMeta(
        name="Echoing Cry",
        metadata_id="Metadata/Items/Gems/SupportGemEchoingCry",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemEchoingCry",
            "Metadata/Items/Gems/SkillGemEchoingCrySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:20319-20338,sup_str.lua:SupportEchoingCryPlayer",
        tier=4,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=150,
        categories=("Echoing Cry",),
        tags=("Support", "Warcry", "AoE", "Conditional"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Warcry",),
        support_exclude_skill_types=(
            "HasUsageCondition",
            "SupportedByEchoingCry",
            "NOT",
            "AND",
            "CannotHaveUsageCondition",
        ),
        support_add_skill_types=("HasUsageCondition", "SupportedByEchoingCry"),
    ),
    GemMeta(
        name="Meginord's Pride",
        metadata_id="Metadata/Items/Gem/SupportGemMeginordsPride",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemMeginordsPride",
            "Metadata/Items/Gems/SkillGemMeginordsPrideSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:12156-12175,sup_str.lua:SupportMeginordsPridePlayer",
        tier=None,
        min_level=1,
        req_level=65,
        cost_multiplier_pct=100,
        categories=("Meginord's Pride",),
        tags=("Support", "Lineage", "Attack", "Melee"),
        is_lineage=True,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Melee", "Attack", "AND"),
        support_exclude_skill_types=(
            "UsedByProxy",
            "Triggered",
            "Persistent",
            "CanGainGlory",
            "SupportedByMeginordLineage",
            "NOT",
            "AND",
        ),
        support_add_skill_types=("CanGainGlory", "SupportedByMeginordLineage"),
    ),
    GemMeta(
        name="Heightened Charges",
        metadata_id="Metadata/Items/Gem/SupportGemTwofold",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemTwofold",
            "Metadata/Items/Gems/SkillGemHeightenedChargesSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:16543-16559,sup_dex.lua:SupportHeightenedChargesPlayer",
        tier=2,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=115,
        categories=("Heightened Charges",),
        tags=("Support",),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=5,
        support_req_int=0,
        support_require_skill_types=("ConsumesCharges",),
    ),
    GemMeta(
        name="Ancestral Call I",
        metadata_id="Metadata/Items/Gem/SupportGemAncestralCall",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemAncestralCall",
            "Metadata/Items/Gems/SkillGemAncestralCallSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15826-15845,sup_str.lua:SupportAncestralCallPlayer",
        tier=4,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=120,
        categories=("Boosted Strike",),
        tags=("Support", "Attack", "Melee", "Strike"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Strike", "SpecialAncestralBoost"),
        support_exclude_skill_types=(
            "CannotSpiritStrike",
            "UsedByProxy",
            "Triggered",
            "Persistent",
            "HasUsageCondition",
            "IsTempestBell",
            "NOT",
            "AND",
        ),
    ),
    GemMeta(
        name="Ancestral Call II",
        metadata_id="Metadata/Items/Gem/SupportGemAncestralCallTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemAncestralCallTwo",
            "Metadata/Items/Gems/SkillGemAncestralCallSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15846-15865,sup_str.lua:SupportAncestralCallPlayerTwo",
        tier=5,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=120,
        categories=("Boosted Strike",),
        tags=("Support", "Attack", "Melee", "Strike"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Strike", "SpecialAncestralBoost"),
        support_exclude_skill_types=(
            "CannotSpiritStrike",
            "UsedByProxy",
            "Triggered",
            "Persistent",
            "HasUsageCondition",
            "IsTempestBell",
            "NOT",
            "AND",
        ),
    ),
    GemMeta(
        name="Withering Presence",
        metadata_id="Metadata/Items/Gem/SkillGemWitheringPresence",
        all_metadata_ids=(
            "Metadata/Items/Gem/SkillGemWitheringPresence",
            "Metadata/Items/Gems/SkillGemWitheringPresence",
        ),
        is_support=False,
        gem_class="Spirit Gems",
        source_file="GGPK:Gems.lua,act_int.lua:WitheringPresencePlayer",
        tier=4,
        min_level=4,
        req_level=10,
        reservation_spirit=30,
        tags=("Buff", "Persistent", "Aura", "Chaos", "Duration"),
        skill_types=(
            "Buff",
            "HasReservation",
            "Aura",
            "OngoingSkill",
            "Persistent",
            "AffectsPresence",
            "Chaos",
            "Duration",
            "AttackInPlace",
        ),
        supported_by=frozenset(
            {
                "arbiter's reach",
                "atmospheric mana",
                "atziri's communion",
                "cannibalism i",
                "cannibalism ii",
                "chaos mastery",
                "clarity i",
                "clarity ii",
                "cool headed",
                "dialla's desire",
                "direstrike i",
                "direstrike ii",
                "healing runes",
                "her declaration",
                "herbalism i",
                "herbalism ii",
                "mysticism i",
                "mysticism ii",
                "precision i",
                "precision ii",
                "prolonged duration i",
                "prolonged duration ii",
                "puppet master i",
                "puppet master ii",
                "seraph's heart",
                "strong hearted",
                "thornskin i",
                "thornskin ii",
                "uhtred's augury",
                "uhtred's exodus",
                "uhtred's omen",
                "upwelling i",
                "upwelling ii",
                "uruk's smelting",
                "vitality i",
                "vitality ii",
                "warm blooded",
            }
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=0,
                req_dex=0,
                req_int=GEM_SINGLE_ATTR[lv],
            )
            for lv in range(4, 22)
        },
        quality_effects=("+1.0s to Withered duration at 20% Quality (+50ms per 1% Quality)",),
    ),
    GemMeta(
        name="Magma Barrier",
        metadata_id="Metadata/Items/Gem/SkillGemMagmaBarrier",
        all_metadata_ids=("Metadata/Items/Gem/SkillGemMagmaBarrier",),
        is_support=False,
        gem_class="Spirit Gems",
        source_file="GGPK:Gems.lua,act_str.lua:MagmaBarrierPlayer",
        tier=4,
        min_level=4,
        req_level=10,
        reservation_spirit=30,
        tags=("Attack", "Buff", "Persistent", "Trigger", "Melee", "AoE", "Fire"),
        skill_types=(
            "Buff",
            "OngoingSkill",
            "HasReservation",
            "Fire",
            "Persistent",
            "Shield",
        ),
        supported_by=frozenset(
            {
                "arbiter's reach",
                "atmospheric mana",
                "atziri's communion",
                "cannibalism i",
                "cannibalism ii",
                "clarity i",
                "clarity ii",
                "cool headed",
                "dialla's desire",
                "direstrike i",
                "direstrike ii",
                "fire mastery",
                "healing runes",
                "her declaration",
                "herbalism i",
                "herbalism ii",
                "mysticism i",
                "mysticism ii",
                "precision i",
                "precision ii",
                "puppet master i",
                "puppet master ii",
                "seraph's heart",
                "strong hearted",
                "thornskin i",
                "thornskin ii",
                "uhtred's augury",
                "uhtred's exodus",
                "uhtred's omen",
                "upwelling i",
                "upwelling ii",
                "vitality i",
                "vitality ii",
                "warm blooded",
            }
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=GEM_SINGLE_ATTR[lv],
                req_dex=0,
                req_int=0,
            )
            for lv in range(4, 22)
        },
        quality_effects=("+(0-5)% increased Block Chance at 20% Quality (+0.25% per 1% Quality)",),
    ),
    GemMeta(
        name="Barkskin",
        metadata_id="Metadata/Items/Gem/SkillGemBarkskin",
        all_metadata_ids=("Metadata/Items/Gem/SkillGemBarkskin",),
        is_support=False,
        gem_class="Spirit Gems",
        source_file="GGPK:Gems.lua,act_str.lua:BarkskinPlayer",
        tier=8,
        min_level=8,
        req_level=26,
        reservation_spirit=30,
        tags=("Buff", "Persistent", "Duration"),
        skill_types=(
            "OngoingSkill",
            "HasReservation",
            "Buff",
            "Persistent",
            "Duration",
            "AttackInPlace",
        ),
        supported_by=frozenset(
            {
                "arbiter's reach",
                "atmospheric mana",
                "atziri's communion",
                "cannibalism i",
                "cannibalism ii",
                "clarity i",
                "clarity ii",
                "cool headed",
                "dialla's desire",
                "direstrike i",
                "direstrike ii",
                "healing runes",
                "her declaration",
                "herbalism i",
                "herbalism ii",
                "mysticism i",
                "mysticism ii",
                "precision i",
                "precision ii",
                "prolonged duration i",
                "prolonged duration ii",
                "puppet master i",
                "puppet master ii",
                "seraph's heart",
                "strong hearted",
                "thornskin i",
                "thornskin ii",
                "uhtred's augury",
                "uhtred's exodus",
                "uhtred's omen",
                "upwelling i",
                "upwelling ii",
                "vitality i",
                "vitality ii",
                "warm blooded",
            }
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=GEM_DUAL_ATTR[lv],
                req_dex=0,
                req_int=GEM_DUAL_ATTR[lv],
            )
            for lv in range(8, 22)
        },
        quality_effects=("+(0-15)% of Energy Shield lost as Armour at 20% Quality (+0.75% per 1% Quality)",),
    ),
    GemMeta(
        name="Eternal Rage",
        metadata_id="Metadata/Items/Gems/SkillGemEternalRage",
        all_metadata_ids=("Metadata/Items/Gems/SkillGemEternalRage",),
        is_support=False,
        gem_class="Spirit Gems",
        source_file="GGPK:Gems.lua,act_str.lua:EternalRagePlayer",
        tier=14,
        min_level=14,
        req_level=58,
        reservation_spirit=100,
        tags=("Buff", "Persistent"),
        skill_types=(
            "Buff",
            "OngoingSkill",
            "HasReservation",
            "Persistent",
            "ReserveInAllSets",
        ),
        supported_by=frozenset(
            {
                "arbiter's reach",
                "atmospheric mana",
                "atziri's communion",
                "cannibalism i",
                "cannibalism ii",
                "clarity i",
                "clarity ii",
                "cool headed",
                "dialla's desire",
                "direstrike i",
                "direstrike ii",
                "healing runes",
                "her declaration",
                "herbalism i",
                "herbalism ii",
                "mysticism i",
                "mysticism ii",
                "precision i",
                "precision ii",
                "puppet master i",
                "puppet master ii",
                "seraph's heart",
                "strong hearted",
                "thornskin i",
                "thornskin ii",
                "uhtred's augury",
                "uhtred's exodus",
                "uhtred's omen",
                "upwelling i",
                "upwelling ii",
                "vitality i",
                "vitality ii",
                "warm blooded",
            }
        ),
        is_lineage=False,
        level_table={
            lv: GemLevelReq(
                level=lv,
                req_level=GEM_REQ_LV[lv],
                req_str=GEM_SINGLE_ATTR[lv],
                req_dex=0,
                req_int=0,
            )
            for lv in range(14, 22)
        },
        quality_effects=("+(0-30) Rage regenerated per minute at 20% Quality (+1.5/min per 1% Quality)",),
    ),
    GemMeta(
        name="Withering Touch",
        metadata_id="Metadata/Items/Gems/SupportGemWitheringTouch",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemWitheringTouch",
            "Metadata/Items/Gems/SkillGemWitheringTouchSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_int.lua:SupportWitheringTouchPlayer",
        tier=1,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=None,
        categories=("Withering Touch",),
        tags=("Support", "Chaos", "Duration"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
    ),
    GemMeta(
        name="Volatility",
        metadata_id="Metadata/Items/Gem/SupportGemVolatility",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemVolatility",
            "Metadata/Items/Gems/SkillGemVolatilitySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_int.lua:SupportVolatilityPlayer",
        tier=None,
        min_level=1,
        req_level=None,
        cost_multiplier_pct=None,
        categories=("Volatility",),
        tags=("Support", "Physical", "Chaos"),
        is_lineage=False,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
    ),
    GemMeta(
        name="Defy I",
        metadata_id="Metadata/Items/Gem/SupportGemDefy",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemDefy",
            "Metadata/Items/Gems/SkillGemDefySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15631-15648,sup_str.lua:2738-2765",
        tier=2,
        min_level=1,
        req_level=16,
        cost_multiplier_pct=100,
        categories=("Defy",),
        tags=("Support", "Attack"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Attack", "Hit", "AND"),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
    ),
    GemMeta(
        name="Defy II",
        metadata_id="Metadata/Items/Gem/SupportGemDefyTwo",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemDefyTwo",
            "Metadata/Items/Gems/SkillGemDefySupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:15649-15666,sup_str.lua:2767-2795",
        tier=5,
        min_level=1,
        req_level=55,
        cost_multiplier_pct=100,
        categories=("Defy",),
        tags=("Support", "Attack"),
        is_lineage=False,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Attack",),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
    ),
    GemMeta(
        name="Oisin's Oath",
        metadata_id="Metadata/Items/Gems/SupportGemOisinsOath",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemOisinsOath",
            "Metadata/Items/Gems/SkillGemOisinsOathSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:637-653,sup_int.lua:7442-7471",
        tier=None,
        min_level=1,
        req_level=65,
        cost_multiplier_pct=100,
        categories=("Mana Leech",),
        tags=("Support", "Lineage"),
        is_lineage=True,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=5,
        support_require_skill_types=("Hit",),
    ),
    GemMeta(
        name="Zerphi's Infamy",
        metadata_id="Metadata/Items/Gem/SupportGemZerphisLegacy",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemZerphisLegacy",
            "Metadata/Items/Gems/SkillGemZerphisLegacySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:12137-12155,sup_str.lua:8916-8959",
        tier=None,
        min_level=1,
        req_level=65,
        cost_multiplier_pct=100,
        categories=("Zerphi's Legacy",),
        tags=("Support", "Lineage", "Warcry"),
        is_lineage=True,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Attack", "Warcry"),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
        support_add_skill_types=("CanGainGlory",),
    ),
    GemMeta(
        name="Uruk's Smelting",
        metadata_id="Metadata/Items/Gems/SupportGemUruksSmelting",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemUruksSmelting",
            "Metadata/Items/Gems/SkillGemUruksSmeltingSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:9473-9489,sup_str.lua:8418-8454",
        tier=None,
        min_level=1,
        req_level=65,
        cost_multiplier_pct=100,
        categories=("Armour Demolisher",),
        tags=("Support", "Lineage", "Physical"),
        is_lineage=True,
        support_req_str=5,
        support_req_dex=0,
        support_req_int=0,
    ),
    GemMeta(
        name="Breachlord's Rift",
        metadata_id="Metadata/Items/Gem/SupportGemBreachlordsRift",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemBreachlordsRift",
            "Metadata/Items/Gems/SkillGemBreachlordsRiftSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua:21498-21516,other.lua:2998-3040",
        tier=None,
        min_level=1,
        req_level=65,
        cost_multiplier_pct=100,
        categories=("Armour Break",),
        tags=("Support", "Lineage", "Lightning", "Cold"),
        is_lineage=True,
        support_req_str=0,
        support_req_dex=0,
        support_req_int=0,
        support_require_skill_types=("Hit",),
    ),
    # Wave 21 Batch 1: GGPK-extracted active skill `Eye of Winter` (act_int.lua:7478, Gems.lua)
    # Note: In PoE2 1.0 (`eye_of_winter_new`), Eye of Winter does NOT inflict Critical Weakness.
    GemMeta(
        name="Eye of Winter",
        metadata_id="Metadata/Items/Gems/SkillGemEyeOfWinter",
        all_metadata_ids=("Metadata/Items/Gems/SkillGemEyeOfWinter",),
        is_support=False,
        gem_class="Skill Gems",
        source_file="GGPK:Gems.lua,act_int.lua:7478",
        tier=13,
        min_level=13,
        req_level=52,
        tags=("Spell", "Projectile", "Cold"),
        skill_types=(
            "Spell",
            "Hit",
            "Projectile",
            "ProjectileSpiral",
            "SingleMainProjectile",
            "Cold",
            "Totemable",
            "Triggerable",
            "UsableWhileMoving",
            "InteractsWithElementalGround",
        ),
        level_table={lv: GemLevelReq(lv, GEM_REQ_LV[lv], 0, 0, GEM_SINGLE_ATTR[lv]) for lv in range(13, 21)},
        quality_effects=("+(0—30)% increased Projectile Speed",),
        supported_by=frozenset(
            {
                "admixture",
                "amanamu's tithe",
                "ambrosia i",
                "ambrosia ii",
                "amplification",
                "arakaali's lust",
                "arbiter's ignition",
                "arcane surge",
                "armour break",
                "armour break ii",
                "armour break iii",
                "armour demolisher i",
                "armour demolisher ii",
                "arms length",
                "atalui's bloodletting",
                "avowed inexorable critical",
                "biting frost i",
                "biting frost ii",
                "blazing critical",
                "bleed i",
                "bleed ii",
                "bleed iii",
                "bleed iv",
                "blinding potency",
                "blindside",
                "bone shrapnel",
                "bounty",
                "bounty ii",
                "breaking pin",
                "brittle armour",
                "bursting plague",
                "catalysing elements",
                "chaos attunement",
                "charm bounty",
                "cold attunement",
                "cold exposure",
                "cold mastery",
                "commiserate",
                "compound fracture",
                "concoct i",
                "concoct ii",
                "concussive spells",
                "considered casting",
                "controlled destruction",
                "corrosion",
                "coursing current",
                "darktongue's reproach",
                "dauntless",
                "deadly poison i",
                "deadly poison ii",
                "deep cuts i",
                "deep cuts ii",
                "deep freeze",
                "deliberation",
                "dialla's desire",
                "efficiency i",
                "efficiency ii",
                "electrocute",
                "electromagnetism",
                "elemental discharge",
                "elemental focus",
                "elemental penetration",
                "embitter",
                "enduring impact i",
                "enduring impact ii",
                "eonyr's thunder",
                "escalating poison",
                "esh's radiance",
                "eternal flame i",
                "eternal flame ii",
                "excise",
                "execrate",
                "execute i",
                "execute ii",
                "execute iii",
                "exploit weakness",
                "extraction",
                "ferocity",
                "fiery death",
                "find weakness",
                "fire attunement",
                "fire exposure",
                "fire penetration ii",
                "flame pillar",
                "fork",
                "freeze",
                "frost nexus",
                "frostfire",
                "frozen spite",
                "gambleshot",
                "heft",
                "ice bite i",
                "ice bite ii",
                "ignite i",
                "ignite ii",
                "ignite iii",
                "inexorable critical",
                "inferno",
                "innervate",
                "innocence's ambition",
                "knockback",
                "lasting shock",
                "life bounty",
                "life drain",
                "lifetap",
                "lightning attunement",
                "lightning exposure",
                "living lightning i",
                "living lightning ii",
                "lockdown",
                "malady",
                "mana bounty",
                "mana burst",
                "mana flare",
                "mobility",
                "momentum",
                "neural overload",
                "oisin's oath",
                "overamplification",
                "overpowering fury",
                "pervasive profanity",
                "pierce i",
                "pierce ii",
                "pierce iii",
                "pin",
                "pin ii",
                "pin iii",
                "pinned",
                "pinpoint critical",
                "poison i",
                "poison ii",
                "poison iii",
                "practical magic",
                "practical magic ii",
                "profanity",
                "prolonged electrocution",
                "rakiata's flow",
                "rapid casting i",
                "rapid casting ii",
                "relentless rage",
                "relentless stun",
                "reprieve",
                "retreat i",
                "retreat ii",
                "retreat iii",
                "ricochet i",
                "ricochet ii",
                "rising tempest",
                "rusted spikes",
                "searing flame i",
                "searing flame ii",
                "searing flame iii",
                "sevira's malice",
                "shifting rapid casting",
                "shock",
                "shock conduction i",
                "shock siphon",
                "sin's lament",
                "sione's temper",
                "sitting duck",
                "soul drain",
                "static shocks",
                "stormfire",
                "stun i",
                "stun ii",
                "supercritical",
                "surprise attack",
                "tacati's ire",
                "thrill of the kill i",
                "thrill of the kill ii",
                "tul's stillness",
                "uhtred's augury",
                "uhtred's exodus",
                "uhtred's omen",
                "uruk's smelting",
                "uul-netol's embrace",
                "verglas",
                "vilenta's propulsion",
                "volatility",
                "wildfire",
                "wildshards i",
                "wildshards ii",
                "wind wave",
                "withering touch",
                "xoph's pyre",
            }
        ),
    ),
    # Wave 21 Batch 1: 18 missing GGPK regular supports (Gems.lua + sup_{str,dex,int}.lua)
    GemMeta(
        name="Ferocity",
        metadata_id="Metadata/Items/Gem/SupportGemFerocity",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemFerocity",
            "Metadata/Items/Gems/SkillGemFerocitySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:2235",
        tier=None,
        min_level=1,
        req_level=1,
        cost_multiplier_pct=100,
        categories=("Ferocity",),
        tags=("Support",),
        support_req_dex=5,
        support_require_skill_types=("Hit",),
        support_exclude_skill_types=(
            "SkillConsumesFrenzyChargesOnUse",
            "SupportedByFerocity",
            "NOT",
            "AND",
            "UsedByProxy",
            "Triggered",
            "Persistent",
        ),
        support_add_skill_types=("ConsumesCharges", "SupportedByFerocity", "SkillConsumesFrenzyChargesOnUse"),
    ),
    GemMeta(
        name="Dismember I",
        metadata_id="Metadata/Items/Gems/SupportGemDismember",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemDismember",
            "Metadata/Items/Gems/SkillGemDismemberSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:6598",
        tier=1,
        min_level=1,
        req_level=1,
        cost_multiplier_pct=100,
        categories=("Dismember",),
        tags=("Support", "Attack", "Trigger", "Projectile", "AoE", "Physical", "Fragment"),
        support_req_dex=5,
        support_require_skill_types=("Attack", "Hit", "AND"),
        support_exclude_skill_types=("Persistent", "Triggered", "UsedByProxy"),
    ),
    GemMeta(
        name="Dismember II",
        metadata_id="Metadata/Items/Gems/SupportGemDismemberTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemDismemberTwo",
            "Metadata/Items/Gems/SkillGemDismemberSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:6751",
        tier=3,
        min_level=1,
        req_level=33,
        cost_multiplier_pct=100,
        categories=("Dismember",),
        tags=("Support", "Attack", "Trigger", "Projectile", "AoE", "Physical", "Fragment"),
        support_req_dex=5,
        support_require_skill_types=("Attack", "Hit", "AND"),
        support_exclude_skill_types=("Persistent", "Triggered", "UsedByProxy"),
    ),
    GemMeta(
        name="Fist of War I",
        metadata_id="Metadata/Items/Gems/SupportGemFistOfWar",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemFistOfWar",
            "Metadata/Items/Gems/SkillGemFistOfWarSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:4048",
        tier=1,
        min_level=1,
        req_level=1,
        cost_multiplier_pct=150,
        categories=("Fist of War",),
        tags=("Support", "Attack", "Melee", "Slam"),
        support_req_str=5,
        support_require_skill_types=("Slam",),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
    ),
    GemMeta(
        name="Fist of War II",
        metadata_id="Metadata/Items/Gems/SupportGemFistOfWarTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemFistOfWarTwo",
            "Metadata/Items/Gems/SkillGemFistOfWarSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:4080",
        tier=3,
        min_level=1,
        req_level=33,
        cost_multiplier_pct=150,
        categories=("Fist of War",),
        tags=("Support", "Attack", "Melee", "Slam"),
        support_req_str=5,
        support_require_skill_types=("Slam",),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
    ),
    GemMeta(
        name="Fist of War III",
        metadata_id="Metadata/Items/Gems/SupportGemFistOfWarThree",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemFistOfWarThree",
            "Metadata/Items/Gems/SkillGemFistOfWarSupportThree",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:4112",
        tier=5,
        min_level=1,
        req_level=55,
        cost_multiplier_pct=200,
        categories=("Fist of War",),
        tags=("Support", "Attack", "Melee", "Slam"),
        support_req_str=5,
        support_require_skill_types=("Slam",),
        support_exclude_skill_types=("UsedByProxy", "Triggered", "Persistent"),
    ),
    GemMeta(
        name="Window of Opportunity I",
        metadata_id="Metadata/Items/Gems/SupportGemWindowOfOpportunity",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemWindowOfOpportunity",
            "Metadata/Items/Gems/SkillGemWindowOfOpportunitySupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:5818",
        tier=1,
        min_level=1,
        req_level=1,
        cost_multiplier_pct=100,
        categories=("Window of Opportunity",),
        tags=("Support", "Channelling"),
        support_req_dex=5,
        support_require_skill_types=("PerfectTiming",),
    ),
    GemMeta(
        name="Window of Opportunity II",
        metadata_id="Metadata/Items/Gems/SupportGemWindowOfOpportunityTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemWindowOfOpportunityTwo",
            "Metadata/Items/Gems/SkillGemWindowOfOpportunitySupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:5854",
        tier=5,
        min_level=1,
        req_level=55,
        cost_multiplier_pct=100,
        categories=("Window of Opportunity",),
        tags=("Support", "Channelling"),
        support_req_dex=5,
        support_require_skill_types=("PerfectTiming",),
    ),
    GemMeta(
        name="Rising Tempest",
        metadata_id="Metadata/Items/Gems/SupportGemRisingTempest",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemRisingTempest",
            "Metadata/Items/Gems/SkillGemTempestuousTempoSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_int.lua:7859",
        tier=2,
        min_level=1,
        req_level=16,
        cost_multiplier_pct=120,
        categories=("Rising Tempest",),
        tags=("Support",),
        support_req_int=5,
        support_require_skill_types=("Hit",),
    ),
    GemMeta(
        name="Culmination I",
        metadata_id="Metadata/Items/Gem/SupportGemCulmination",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemCulmination",
            "Metadata/Items/Gems/SkillGemCulminationSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:1669",
        tier=3,
        min_level=1,
        req_level=33,
        cost_multiplier_pct=100,
        categories=("Culmination",),
        tags=("Support", "Attack", "Melee", "Conditional"),
        support_req_dex=5,
        support_require_skill_types=("Melee", "Hit", "AND"),
        support_exclude_skill_types=(
            "UsedByProxy",
            "HasUsageCondition",
            "SupportedByComboMastery",
            "NOT",
            "AND",
            "CannotHaveUsageCondition",
        ),
        support_add_skill_types=("ComboStacking", "SupportedByComboMastery", "HasUsageCondition"),
    ),
    GemMeta(
        name="Deep Cuts I",
        metadata_id="Metadata/Items/Gems/SupportGemDeepCuts",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemDeepCuts",
            "Metadata/Items/Gems/SkillGemDeepCutsSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:2661",
        tier=3,
        min_level=1,
        req_level=33,
        cost_multiplier_pct=100,
        categories=("Deep Cuts",),
        tags=("Support", "Physical"),
        support_req_str=5,
        support_require_skill_types=("Hit",),
    ),
    GemMeta(
        name="Deep Cuts II",
        metadata_id="Metadata/Items/Gems/SupportGemDeepCutsTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemDeepCutsTwo",
            "Metadata/Items/Gems/SkillGemDeepCutsSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:2700",
        tier=5,
        min_level=1,
        req_level=55,
        cost_multiplier_pct=100,
        categories=("Deep Cuts",),
        tags=("Support", "Physical"),
        support_req_str=5,
        support_require_skill_types=("Hit",),
    ),
    GemMeta(
        name="Armour Break",
        metadata_id="Metadata/Items/Gems/SupportGemSplinter",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemSplinter",
            "Metadata/Items/Gems/SkillGemArmourBreakSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:199",
        tier=None,
        min_level=1,
        req_level=1,
        cost_multiplier_pct=100,
        categories=("Break Endurance",),
        tags=("Support", "Physical"),
        support_req_str=5,
        support_require_skill_types=("Hit",),
        support_add_skill_types=("GeneratesCharges",),
    ),
    GemMeta(
        name="Behead I",
        metadata_id="Metadata/Items/Gems/SupportGemBehead",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemBehead",
            "Metadata/Items/Gems/SkillGemBeheadSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:957",
        tier=2,
        min_level=1,
        req_level=16,
        cost_multiplier_pct=100,
        categories=("Behead",),
        tags=("Support", "Attack", "Melee", "Strike"),
        support_req_str=5,
        support_require_skill_types=("Strike",),
    ),
    GemMeta(
        name="Upheaval",
        metadata_id="Metadata/Items/Gem/SupportGemUpheaval",
        all_metadata_ids=(
            "Metadata/Items/Gem/SupportGemUpheaval",
            "Metadata/Items/Gems/SkillGemUpheavalSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:8247",
        tier=1,
        min_level=1,
        req_level=1,
        cost_multiplier_pct=100,
        categories=("Fissures",),
        tags=("Support",),
        support_req_str=5,
        support_require_skill_types=("CreatesFissure",),
    ),
    GemMeta(
        name="Charge Profusion II",
        metadata_id="Metadata/Items/Gems/SupportGemProfusionTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemProfusionTwo",
            "Metadata/Items/Gems/SkillGemChargeProfusionSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_dex.lua:1020",
        tier=5,
        min_level=1,
        req_level=55,
        cost_multiplier_pct=120,
        categories=("Charge Profusion",),
        tags=("Support",),
        support_req_dex=5,
        support_require_skill_types=("GeneratesCharges",),
    ),
    GemMeta(
        name="Biting Frost I",
        metadata_id="Metadata/Items/Gems/SupportGemBitingFrost",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemBitingFrost",
            "Metadata/Items/Gems/SkillGemBitingFrostSupport",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_int.lua:848",
        tier=3,
        min_level=1,
        req_level=33,
        cost_multiplier_pct=120,
        categories=("Biting Frost",),
        tags=("Support", "Cold", "Payoff"),
        support_req_int=5,
        support_require_skill_types=("Hit",),
        support_exclude_skill_types=("SkillConsumesFreeze", "SupportedByBitingFrost", "NOT", "AND"),
        support_add_skill_types=("SkillConsumesFreeze", "SupportedByBitingFrost"),
    ),
    GemMeta(
        name="Open Wound II",
        metadata_id="Metadata/Items/Gems/SupportGemOpenWoundTwo",
        all_metadata_ids=(
            "Metadata/Items/Gems/SupportGemOpenWoundTwo",
            "Metadata/Items/Gems/SkillGemOpenWoundSupportTwo",
        ),
        is_support=True,
        gem_class="Support Gems",
        source_file="GGPK:Gems.lua,sup_str.lua:10426",
        tier=5,
        min_level=1,
        req_level=55,
        cost_multiplier_pct=120,
        categories=("Open Wound",),
        tags=("Support", "Physical"),
        support_req_str=5,
        support_require_skill_types=("Attack", "Hit", "AND"),
    ),
)

# Priority-1 GGPK (`Data/Skills/{sup_str,sup_dex,sup_int,other}.lua`) skill-type rules
# `(requireSkillTypes, excludeSkillTypes, addSkillTypes)` for pre-existing `.txt`-parsed Support Gems.
_GGPK_SUPPORT_SKILL_TYPE_RULES: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "Aftershock I": (("Slam",), ("UsedByProxy", "Triggered", "Persistent"), ()),
    "Aftershock II": (("Slam",), ("UsedByProxy", "Triggered", "Persistent"), ()),
    "Armour Break II": (("Hit",), (), ("GeneratesCharges",)),
    "Armour Break III": (("Hit",), (), ("GeneratesCharges",)),
    "Armour Explosion": (("Attack", "Warcry", "OR", "Hit", "AND"), (), ()),
    "Behead II": (("Strike",), (), ()),
    "Bloodlust": (("Melee", "Hit", "AND"), (), ()),
    "Culmination II": (
        ("Melee", "Hit", "AND"),
        ("UsedByProxy", "HasUsageCondition", "SupportedByComboMastery", "NOT", "AND", "CannotHaveUsageCondition"),
        ("ComboStacking", "SupportedByComboMastery", "HasUsageCondition"),
    ),
    "Elemental Focus": (("Hit",), (), ()),
    "Pinpoint Critical": (("Hit",), (), ()),
    "Atziri's Communion": (("Persistent",), ("CreatesMinion",), ()),
    "Arbiter's Ignition": (("Spell", "Hit", "AND"), (), ()),
    "Arbiter's Reach": (("Persistent", "Buff", "AND"), (), ("Duration",)),
    "Atziri's Allure": (("AppliesCurse",), ("UsedByProxy", "Triggered", "Persistent"), ()),
    "Daresso's Passion": (("Banner",), (), ()),
    "Dominus' Grasp": (("Chains", "Projectile"), ("CannotChain", "ProjectileNoCollision"), ()),
    "Her Declaration": (("Persistent", "Buff", "AND"), (), ()),
    "Hyrri's Draw": (
        ("Projectile", "ProjectileNumber", "OR", "Attack", "AND"),
        ("ProjectilesNumberModifiersNotApplied",),
        (),
    ),
    "Medved's Felling": (("Melee",), ("UsedByProxy", "Triggered", "Persistent"), ()),
    "Meginord's Pride": (
        ("Melee", "Attack", "AND"),
        ("UsedByProxy", "Triggered", "Persistent", "CanGainGlory", "SupportedByMeginordLineage", "NOT", "AND"),
        ("CanGainGlory", "SupportedByMeginordLineage"),
    ),
    "Ngamahu's Fire": (("Hit", "Spell", "Fire", "AND", "AND"), ("UsedByProxy", "Triggered", "Persistent"), ()),
    "Paquate's Pact": (("Warcry",), (), ("DamageOverTime", "Duration")),
    "Rigwald's Ferocity": (("Attack",), ("NoAttackOrCastTime", "Instant"), ()),
    "Seraph's Heart": (("Persistent", "Buff", "AND"), (), ()),
    "Styrn's Ferocity": (("Attack", "Hit", "OR", "ShieldSkill", "AND"), (), ()),
    "Uruk's Smelting": ((), (), ()),
    "Zarokh's Refrain": (
        ("Cascadable",),
        (
            "Cooldown",
            "SupportedByZarokh",
            "NOT",
            "AND",
            "UsedByProxy",
            "Triggered",
            "Persistent",
            "Channel",
            "Attack",
            "CannotHaveCooldown",
        ),
        ("Cooldown", "SupportedByZarokh"),
    ),
    "Zarokh's Revolt": (
        ("Unleashable", "Spell", "AND"),
        (
            "UsedByProxy",
            "Triggered",
            "Persistent",
            "Instant",
            "Channel",
            "ComboStacking",
            "HasSeals",
            "SupportedByUnleash",
            "NOT",
            "AND",
            "CannotHaveCooldown",
        ),
        ("HasSeals", "SupportedByUnleash", "Cooldown"),
    ),
    "Cool Headed": (("Persistent", "Buff", "AND"), (), ()),
    "Warm Blooded": (("Persistent", "Buff", "AND"), (), ()),
    "Cannibalism I": (("Persistent", "Buff", "AND"), (), ()),
    "Cannibalism II": (("Persistent", "Buff", "AND"), (), ()),
    "Clarity I": (("Persistent", "Buff", "AND"), (), ()),
    "Clarity II": (("Persistent", "Buff", "AND"), (), ()),
    "Herbalism I": (("Persistent", "Buff", "AND"), (), ()),
    "Herbalism II": (("Persistent", "Buff", "AND"), (), ()),
    "Precision I": (("Persistent", "Buff", "AND"), (), ()),
    "Precision II": (("Persistent", "Buff", "AND"), (), ()),
    "Vitality I": (("Persistent", "Buff", "AND"), (), ()),
    "Vitality II": (("Persistent", "Buff", "AND"), (), ()),
    "Uhtred's Augury": ((), ("SingleLevelSkill",), ()),
    "Uhtred's Exodus": ((), ("SingleLevelSkill",), ()),
    "Uhtred's Omen": ((), ("SingleLevelSkill",), ()),
}


# Complete GGPK PoE2 1.0 set of Lineage Support Gems (`isLineage = true` in upstream
# `PathOfBuilding-PoE2` v0.26.0 `Data/Skills/{sup_str,sup_dex,sup_int,other}.lua`, normalized via `_norm_key`).
# Covers Lineage supports whose PoE2DB card omits the `Lineage` header tag (e.g. `Bhatair's Vengeance`,
# `Zarokh's Revolt`, `Lundara's Gale`).
_GGPK_LINEAGE_SUPPORTS: frozenset[str] = frozenset(
    {
        "ahn's citadel",
        "ailith's chimes",
        "amanamu's tithe",
        "arakaali's lust",
        "arbiter's ignition",
        "arbiter's reach",
        "arjun's medal",
        "atalui's bloodletting",
        "atziri's allure",
        "atziri's communion",
        "atziri's impatience",
        "bhatair's vengeance",
        "breachlord's amalgam",
        "breachlord's rift",
        "brutus' brain",
        "catha's brilliance",
        "cirel's cultivation",
        "daresso's passion",
        "darktongue's reproach",
        "dialla's desire",
        "doedre's undoing",
        "dominus' grasp",
        "einhar's beastrite",
        "eonyr's thunder",
        "esh's prowess",
        "esh's radiance",
        "garukhan's resolve",
        "greatwolf's bane",
        "guatelitzi's ablation",
        "hayoxi's fulmination",
        "helbrym's hide",
        "her declaration",
        "hyrri's draw",
        "innocence's ambition",
        "ixchel's torment",
        "kalisa's crescendo",
        "kaom's madness",
        "khatal's rejuvenation",
        "kulemak's dominion",
        "kurgal's leash",
        "lundara's gale",
        "medved's felling",
        "meginord's pride",
        "morgana's tempest",
        "morrigan's insight",
        "ngamahu's fire",
        "oisin's oath",
        "olroth's conviction",
        "olroth's hubris",
        "paquate's pact",
        "prototype seventeen",
        "rakiata's flow",
        "ratha's assault",
        "rigwald's ferocity",
        "romira's requital",
        "seraph's heart",
        "sevira's devotion",
        "sevira's malice",
        "silas' hunger",
        "sin's lament",
        "sione's temper",
        "solerai's spite",
        "styrn's ferocity",
        "styrn's mountain",
        "tacati's ire",
        "tangmazu's thurible",
        "tasalio's rhythm",
        "tawhoa's tending",
        "tecrod's revenge",
        "trickster's shard",
        "tul's avalanche",
        "tul's stillness",
        "uhtred's augury",
        "uhtred's constellation",
        "uhtred's exodus",
        "uhtred's omen",
        "uhtred's rite",
        "uruk's smelting",
        "uul-netol's embrace",
        "varashta's blessing",
        "vilenta's propulsion",
        "viridi's lead",
        "vorana's siege",
        "vruun's aftermath",
        "vruun's inevitability",
        "xibaqua's rending",
        "xoph's pyre",
        "zarokh's refrain",
        "zarokh's revolt",
        "zerphi's infamy",
    }
)


# Active PoE2 1.0+ Lineage Support Gems explicitly marked unobtainable in 1.0.0 version history.
UNOBTAINABLE_LINEAGE_1_0: frozenset[str] = _V.UNOBTAINABLE_LINEAGE_1_0

_LINEAGE_JSON_NAME: str = "lineage_supports_1.0.json"
_SUPPORTS_101_JSON_NAME: str = "supports_1.0.1.json"

# Verified PoE2 1.0+ Lineage Support metadata fallback
# `(name_en, slug_id, req_level, cost_multiplier_pct, spirit_cost_flat, tags, (str, dex, int), gem_family)`.
# Used to populate all 90 active Lineage supports (including the 32 absent from individual PoE2DB `.txt` dumps
# and missing req_level/cost_multiplier/tags fields) even when `lineage_supports_1.0.json` is not present.
# When `data/poe2db_1.0/lineage_supports_1.0.json` exists, its entries override these defaults per normalized name.
_LINEAGE_FALLBACK_META: tuple[
    tuple[str, str, int, int, int, tuple[str, ...], tuple[int, int, int], tuple[str, ...]],
    ...,
] = (
    ("Ahn's Citadel", "AhnsCitadel", 65, 100, 0, ("Support", "Lineage"), (0, 0, 5), ("Fortress",)),
    ("Ailith's Chimes", "AilithsChimes", 65, 100, 0, ("Support", "Lineage"), (0, 5, 0), ("AilithLineage",)),
    ("Amanamu's Tithe", "AmanamusTithe", 65, 100, 0, ("Support", "Lineage"), (5, 0, 0), ("AmanamusTithe",)),
    ("Arakaali's Lust", "ArakaalisLust", 65, 100, 0, ("Support", "Lineage"), (0, 5, 0), ("ArakaaliLineage",)),
    (
        "Arbiter's Ignition",
        "ArbitersIgnition",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Fire"),
        (0, 0, 5),
        ("ArbiterLineage",),
    ),
    (
        "Arbiter's Reach",
        "ArbitersReach",
        65,
        100,
        30,
        ("Support", "Lineage", "Buff", "Persistent", "Duration"),
        (0, 0, 0),
        ("ArbitersReach",),
    ),
    (
        "Arjun's Medal",
        "ArjunsMedal",
        65,
        100,
        0,
        ("Support", "Lineage", "Ammunition", "Projectile"),
        (0, 5, 0),
        ("AmmoConservation",),
    ),
    (
        "Atalui's Bloodletting",
        "AtaluisBloodletting",
        65,
        100,
        0,
        ("Support", "Lineage", "Physical"),
        (5, 0, 0),
        ("Lifetap",),
    ),
    (
        "Atziri's Allure",
        "AtzirisAllure",
        65,
        100,
        0,
        ("Support", "Lineage", "Curse"),
        (0, 0, 5),
        ("AtziriAllureLineage",),
    ),
    (
        "Atziri's Communion",
        "AtzirisCommunion",
        65,
        100,
        0,
        ("Support", "Lineage", "Persistent"),
        (0, 0, 5),
        ("AtziriCommunionLineage",),
    ),
    ("Atziri's Impatience", "AtzirisImpatience", 65, 100, 0, ("Support", "Lineage"), (0, 5, 0), ("CooldownRecovery",)),
    (
        "Bhatair's Vengeance",
        "BhatairsVengeance",
        65,
        110,
        0,
        ("Support", "Lineage", "Attack", "Warcry", "Cold", "Duration"),
        (0, 0, 5),
        ("IceBite",),
    ),
    (
        "Breachlord's Amalgam",
        "BreachlordsAmalgam",
        65,
        100,
        0,
        ("Support", "Lineage", "Projectile", "Lightning", "Cold"),
        (0, 0, 0),
        ("GrantsCooldown",),
    ),
    (
        "Breachlord's Rift",
        "BreachlordsRift",
        65,
        100,
        0,
        ("Support", "Lineage", "Lightning", "Cold"),
        (0, 0, 0),
        ("ArmourBreak",),
    ),
    ("Brutus' Brain", "BrutusBrain", 65, 100, 0, ("Support", "Lineage", "Minion"), (5, 0, 0), ("MeatShield",)),
    (
        "Catha's Brilliance",
        "CathasBrilliance",
        65,
        100,
        0,
        ("Support", "Lineage", "Minion", "AoE", "Fire"),
        (0, 0, 0),
        ("InfernalLegion",),
    ),
    (
        "Cirel's Cultivation",
        "CirelsCultivation",
        65,
        115,
        0,
        ("Support", "Lineage", "Totem"),
        (5, 0, 0),
        ("TotemicControl",),
    ),
    (
        "Daresso's Passion",
        "DaressosPassion",
        65,
        100,
        0,
        ("Support", "Banner", "Lineage"),
        (5, 0, 0),
        ("DaressoLineage",),
    ),
    (
        "Darktongue's Reproach",
        "DarktonguesReproach",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Trigger", "AoE", "Physical"),
        (0, 0, 5),
        ("DarktonguesReproach",),
    ),
    ("Dialla's Desire", "DiallasDesire", 65, 90, 0, ("Support", "Lineage"), (0, 0, 5), ("DiallasDesire",)),
    (
        "Doedre's Undoing",
        "DoedresUndoing",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Trigger", "AoE", "Chaos", "Curse"),
        (0, 0, 5),
        ("CursedGround",),
    ),
    (
        "Dominus' Grasp",
        "DominusGrasp",
        65,
        100,
        0,
        ("Support", "Lineage", "Projectile", "Chaining"),
        (0, 5, 0),
        ("Mercy",),
    ),
    (
        "Einhar's Beastrite",
        "EinharsBeastrite",
        65,
        100,
        0,
        ("Support", "Lineage", "Attack", "Melee", "Strike"),
        (5, 0, 0),
        ("Behead",),
    ),
    (
        "Eonyr's Thunder",
        "EonyrsThunder",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Trigger", "AoE", "Lightning"),
        (0, 5, 0),
        (),
    ),
    ("Esh's Prowess", "EshsProwess", 65, 100, 0, ("Support", "Lineage", "Lightning"), (0, 0, 0), ()),
    ("Esh's Radiance", "EshsRadiance", 65, 120, 0, ("Support", "Lineage", "Lightning", "Chaos"), (0, 0, 5), ()),
    (
        "Garukhan's Resolve",
        "GarukhansResolve",
        65,
        100,
        0,
        ("Support", "Lineage", "Attack", "Conditional"),
        (0, 5, 0),
        (),
    ),
    (
        "Greatwolf's Bane",
        "GreatwolfsBane",
        65,
        120,
        0,
        ("Support", "Lineage", "Attack", "Trigger", "AoE", "Physical"),
        (5, 0, 0),
        (),
    ),
    ("Guatelitzi's Ablation", "GuatelitzisAblation", 65, 100, 0, ("Support", "Lineage"), (0, 0, 5), ()),
    (
        "Hayoxi's Fulmination",
        "HayoxisFulmination",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Trigger", "AoE", "Physical", "Lightning", "Cold", "Fire", "Chaos", "Curse"),
        (0, 0, 5),
        (),
    ),
    ("Helbrym's Hide", "HelbrymsHide", 65, 130, 0, ("Support", "Lineage", "Shapeshift", "Buff"), (5, 0, 0), ()),
    ("Her Declaration", "HerDeclaration", 65, 100, 30, ("Support", "Lineage", "Buff", "Persistent"), (0, 0, 0), ()),
    ("Hyrri's Draw", "HyrrisDraw", 65, 100, 0, ("Support", "Lineage", "Projectile"), (0, 5, 0), ()),
    (
        "Innocence's Ambition",
        "InnocencesAmbition",
        65,
        100,
        0,
        ("Support", "Lineage", "Projectile", "Fire"),
        (5, 0, 0),
        (),
    ),
    ("Ixchel's Torment", "IxchelsTorment", 65, 120, 0, ("Support", "Lineage", "Trigger"), (0, 0, 5), ()),
    ("Kalisa's Crescendo", "KalisasCrescendo", 65, 100, 0, ("Support", "Lineage"), (0, 0, 5), ()),
    ("Kaom's Madness", "KaomsMadness", 65, 100, 0, ("Support", "Lineage", "Attack", "Melee"), (5, 0, 0), ()),
    ("Khatal's Rejuvenation", "KhatalsRejuvenation", 65, 120, 0, ("Support", "Lineage", "Remnant"), (0, 0, 5), ()),
    ("Kulemak's Dominion", "KulemaksDominion", 25, 130, 0, ("Support", "Lineage"), (0, 0, 5), ()),
    ("Kurgal's Leash", "KurgalsLeash", 25, 120, 0, ("Support", "Lineage", "Minion", "Chaos"), (0, 0, 5), ()),
    (
        "Lundara's Gale",
        "LundarasGale",
        65,
        140,
        0,
        ("Support", "Lineage", "Spell", "Trigger", "Projectile", "AoE", "Physical", "Duration", "Wind", "Storm"),
        (0, 0, 5),
        (),
    ),
    ("Medved's Felling", "MedvedsFelling", 65, 100, 0, ("Support", "Lineage", "Attack", "Melee"), (0, 0, 0), ()),
    ("Meginord's Pride", "MeginordsPride", 65, 100, 0, ("Support", "Lineage", "Attack", "Melee"), (5, 0, 0), ()),
    ("Morgana's Tempest", "MorganasTempest", 65, 100, 0, ("Support", "Lineage", "Storm"), (0, 0, 5), ()),
    (
        "Mórrigan's Insight",
        "MorrigansInsight",
        65,
        100,
        0,
        ("Support", "Lineage", "Trigger", "Cold", "Duration", "Payoff"),
        (0, 0, 0),
        (),
    ),
    ("Ngamahu's Fire", "NgamahusFire", 65, 100, 0, ("Support", "Lineage", "Spell", "Fire"), (0, 0, 0), ()),
    ("Oisín's Oath", "OisinsOath", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ()),
    ("Olroth's Conviction", "OlrothsConviction", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ()),
    ("Olroth's Hubris", "OlrothsHubris", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ()),
    (
        "Paquate's Pact",
        "PaquatesPact",
        65,
        100,
        0,
        ("Support", "Lineage", "Warcry", "Trigger", "Duration"),
        (0, 0, 0),
        (),
    ),
    ("Prototype Seventeen", "PrototypeSeventeen", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ()),
    ("Rakiata's Flow", "RakiatasFlow", 65, 120, 0, ("Support", "Lineage"), (0, 0, 0), ()),
    ("Ratha's Assault", "RathasAssault", 65, 110, 0, ("Support", "Lineage", "Ammunition", "Projectile"), (0, 0, 0), ()),
    ("Rigwald's Ferocity", "RigwaldsFerocity", 65, 100, 0, ("Support", "Lineage", "Attack"), (0, 0, 0), ()),
    ("Romira's Requital", "RomirasRequital", 65, 100, 0, ("Support", "Lineage", "Minion"), (0, 0, 0), ()),
    ("Seraph's Heart", "SeraphsHeart", 65, 100, 45, ("Support", "Lineage", "Buff", "Persistent"), (0, 0, 0), ()),
    (
        "Sevira's Devotion",
        "SevirasDevotion",
        65,
        100,
        0,
        ("Support", "Lineage", "Attack", "Trigger", "AoE", "Physical", "Duration"),
        (0, 0, 0),
        (),
    ),
    ("Sevira's Malice", "SevirasMalice", 65, 100, 0, ("Support", "Lineage", "Payoff"), (0, 0, 0), ()),
    ("Silas' Hunger", "SilasHunger", 65, 120, 0, ("Support", "Lineage", "Attack", "Melee", "Strike"), (0, 0, 0), ()),
    ("Sin's Lament", "SinsLament", 65, 100, 0, ("Support", "Lineage", "Projectile", "Cold"), (0, 0, 0), ()),
    ("Sione's Temper", "SionesTemper", 65, 100, 0, ("Support", "Lineage", "Spell", "Projectile"), (0, 0, 0), ()),
    (
        "Solerai's Spite",
        "SoleraisSpite",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Trigger", "AoE", "Fire", "Duration"),
        (0, 0, 0),
        (),
    ),
    ("Styrn's Ferocity", "StyrnsFerocity", 65, 100, 0, ("Support", "Lineage", "Physical"), (0, 0, 0), ()),
    ("Styrn's Mountain", "StyrnsMountain", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ()),
    ("Tacati's Ire", "TacatisIre", 65, 100, 0, ("Support", "Lineage", "Chaos"), (0, 0, 0), ()),
    (
        "Tangmazu's Thurible",
        "TangmazusThurible",
        65,
        100,
        30,
        ("Support", "Lineage", "Minion", "Persistent"),
        (0, 0, 0),
        (),
    ),
    ("Tasalio's Rhythm", "TasaliosRhythm", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ()),
    (
        "Tawhoa's Tending",
        "TawhoasTending",
        65,
        110,
        0,
        ("Support", "Lineage", "Totem", "Trigger", "AoE", "Physical"),
        (0, 0, 0),
        (),
    ),
    (
        "Tecrod's Revenge",
        "TecrodsRevenge",
        65,
        100,
        0,
        ("Support", "Lineage", "Minion", "Persistent", "Duration"),
        (0, 0, 0),
        ("LastGasp",),
    ),
    (
        "Trickster's Shard",
        "TrickstersShard",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Trigger", "AoE", "Duration"),
        (0, 0, 0),
        ("SpellEcho",),
    ),
    (
        "Tul's Avalanche",
        "TulsAvalanche",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "AoE"),
        (0, 0, 0),
        ("Seal", "SpellEcho"),
    ),
    (
        "Tul's Stillness",
        "TulsStillness",
        65,
        120,
        0,
        ("Support", "Lineage", "Cold", "Chaos"),
        (0, 0, 0),
        ("BreachLineage",),
    ),
    ("Uhtred's Augury", "UhtredsAugury", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ("UhtredLineage",)),
    ("Uhtred's Constellation", "UhtredsConstellation", 65, 150, 0, ("Support", "Lineage"), (0, 0, 0), ("SecondWind",)),
    ("Uhtred's Exodus", "UhtredsExodus", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ("UhtredLineage",)),
    ("Uhtred's Omen", "UhtredsOmen", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ("UhtredLineage",)),
    ("Uhtred's Rite", "UhtredsRite", 65, 100, 0, ("Support", "Lineage", "Duration"), (0, 0, 0), ("UhtredChalice",)),
    (
        "Uruk's Smelting",
        "UruksSmelting",
        65,
        100,
        0,
        ("Support", "Lineage", "Physical"),
        (0, 0, 0),
        ("ArmourDemolisher",),
    ),
    (
        "Uul-Netol's Embrace",
        "UulNetolsEmbrace",
        65,
        120,
        0,
        ("Support", "Lineage", "Physical", "Chaos"),
        (0, 0, 0),
        ("BreachLineage",),
    ),
    ("Varashta's Blessing", "VarashtasBlessing", 65, 120, 0, ("Support", "Lineage"), (0, 0, 0), ("VarashtasBlessing",)),
    (
        "Vilenta's Propulsion",
        "VilentasPropulsion",
        65,
        100,
        0,
        ("Support", "Lineage", "Spell", "Projectile"),
        (0, 0, 0),
        ("ProjectileSpeed",),
    ),
    ("Viridi's Lead", "ViridisLead", 65, 100, 0, ("Support", "Lineage"), (0, 0, 0), ("ViridisLead",)),
    (
        "Vorana's Siege",
        "VoranasSiege",
        65,
        100,
        0,
        ("Support", "Lineage", "AoE"),
        (0, 0, 0),
        ("ConcentratedEffect", "IncreasedAreaOfEffect"),
    ),
    (
        "Vruun's Aftermath",
        "VruunsAftermath",
        65,
        100,
        0,
        ("Support", "Lineage", "Warcry"),
        (0, 0, 0),
        ("VruunsAftermath",),
    ),
    (
        "Vruun's Inevitability",
        "VruunsInevitability",
        65,
        100,
        0,
        ("Support", "Lineage", "Attack", "Melee", "Conditional"),
        (0, 0, 0),
        ("IncreasedAreaOfEffect",),
    ),
    (
        "Xibaqua's Rending",
        "XibaquasRending",
        65,
        115,
        0,
        ("Support", "Lineage", "Trigger", "AoE", "Fire"),
        (0, 0, 0),
        ("XibaquasRending",),
    ),
    ("Xoph's Pyre", "XophsPyre", 65, 120, 0, ("Support", "Lineage", "Fire", "Chaos"), (0, 0, 0), ("BreachLineage",)),
    (
        "Zarokh's Refrain",
        "ZarokhsRefrain",
        65,
        130,
        0,
        ("Support", "Lineage", "Spell", "AoE"),
        (0, 0, 0),
        ("SpellEcho",),
    ),
    ("Zarokh's Revolt", "ZarokhsRevolt", 65, 200, 0, ("Support", "Lineage", "Spell"), (0, 0, 0), ("Seal",)),
    ("Zerphi's Infamy", "ZerphisInfamy", 65, 100, 0, ("Support", "Lineage", "Warcry"), (0, 0, 0), ("Zerphi",)),
)


def _load_lineage_records(poe2db_dir: Path) -> list[dict[str, object]]:
    """Return normalized PoE2 1.0+ Lineage records, overlaying ``lineage_supports_1.0.json`` when present."""
    by_norm: dict[str, dict[str, object]] = {}
    for name_en, slug_id, req_lv, cm_pct, spirit_flat, tags, attr_req, gem_family in _LINEAGE_FALLBACK_META:
        by_norm[_norm_key(name_en)] = {
            "name_en": name_en,
            "slug_id": slug_id,
            "req_level": req_lv,
            "cost_multiplier_pct": cm_pct,
            "spirit_cost_flat": spirit_flat,
            "tags": tags,
            "attr_req": attr_req,
            "gem_family": gem_family,
            "source_file": "lineage_fallback_1.0",
        }
    json_fp = poe2db_dir / _LINEAGE_JSON_NAME
    if json_fp.is_file():
        payload = json.loads(json_fp.read_text(encoding="utf-8"))
        if isinstance(payload, Mapping):
            raw_entries = payload.get("lineage_supports")
            if isinstance(raw_entries, Mapping):
                entries = list(raw_entries.values())
            elif isinstance(raw_entries, list):
                entries = raw_entries
            else:
                entries = payload.get("entries", payload.get("supports", []))
        elif isinstance(payload, list):
            entries = payload
        else:
            entries = []
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            raw_name = str(entry.get("name_en") or entry.get("name") or "").strip()
            if not raw_name:
                continue
            nk = _norm_key(raw_name)
            cr = entry.get("compatibility_rules") if isinstance(entry.get("compatibility_rules"), Mapping) else {}
            attr_map = cr.get("attr_req") if isinstance(cr.get("attr_req"), Mapping) else {}
            raw_tags = list(entry.get("tags") or ())
            if "Support" not in raw_tags:
                raw_tags.insert(0, "Support")
            if "Lineage" not in raw_tags:
                raw_tags.insert(1, "Lineage")
            raw_cm = entry.get("cost_mult")
            if raw_cm is not None:
                cm_pct = round(float(raw_cm) * 100)
            elif entry.get("cost_multiplier_pct") is not None:
                cm_pct = int(entry["cost_multiplier_pct"])
            else:
                cm_pct = 100
            raw_rlv = entry.get("req_lv") or entry.get("req_level")
            slug_id = re.sub(r"[^A-Za-z0-9]", "", str(entry.get("slug") or raw_name))
            raw_fam = cr.get("gem_family") or ()
            prev_rec = by_norm.get(nk, {})
            by_norm[nk] = {
                "name_en": raw_name,
                "slug_id": slug_id or str(prev_rec.get("slug_id") or ""),
                "req_level": int(raw_rlv) if raw_rlv else int(prev_rec.get("req_level") or 65),
                "cost_multiplier_pct": cm_pct,
                "spirit_cost_flat": int(entry.get("spirit_cost_flat") or 0),
                "tags": tuple(raw_tags),
                "attr_req": (
                    int(attr_map.get("str") or 0),
                    int(attr_map.get("dex") or 0),
                    int(attr_map.get("int") or 0),
                )
                if attr_map
                else tuple(prev_rec.get("attr_req") or (0, 0, 0)),
                "gem_family": tuple(str(x) for x in raw_fam) if raw_fam else tuple(prev_rec.get("gem_family") or ()),
                "source_file": _LINEAGE_JSON_NAME,
            }
    return list(by_norm.values())


@functools.lru_cache(maxsize=4)
def _load_all_gem_meta_cached(poe2db_dir: Path) -> dict[str, GemMeta]:
    lineage_set = _V.load_lineage_supports(poe2db_dir) | _GGPK_LINEAGE_SUPPORTS
    files = sorted(poe2db_dir.glob("*.txt"))
    parsed = [_parse_gem_file(p, lineage_set) for p in files]

    out: dict[str, GemMeta] = {}
    for entry in parsed:
        if entry is None:
            continue
        if _norm_key(entry.name) in _V._EXCLUDED_DNT_LINEAGE:
            continue
        prev = out.get(entry.name)
        if prev is None or (prev.source_file in _DEPRIORITIZED_DUMPS and entry.source_file not in _DEPRIORITIZED_DUMPS):
            out[entry.name] = entry
    for extra in _GGPK_SUPPLEMENTAL_GEMS:
        prev = out.get(extra.name)
        if prev is None:
            out[extra.name] = extra
        elif prev.is_support and extra.is_support:
            missing_reqs = (
                prev.support_req_str == 0
                and prev.support_req_dex == 0
                and prev.support_req_int == 0
                and (extra.support_req_str > 0 or extra.support_req_dex > 0 or extra.support_req_int > 0)
            )
            missing_ids = any(mid not in prev.all_metadata_ids for mid in extra.all_metadata_ids)
            missing_type_rules = (
                (not prev.support_require_skill_types and bool(extra.support_require_skill_types))
                or (not prev.support_exclude_skill_types and bool(extra.support_exclude_skill_types))
                or (not prev.support_add_skill_types and bool(extra.support_add_skill_types))
            )
            if (
                prev.tier is None
                or prev.req_level is None
                or prev.cost_multiplier_pct is None
                or (not prev.is_lineage and extra.is_lineage)
                or missing_reqs
                or missing_ids
                or missing_type_rules
            ):
                out[extra.name] = replace(
                    prev,
                    all_metadata_ids=(
                        tuple(dict.fromkeys((*prev.all_metadata_ids, *extra.all_metadata_ids)))
                        if missing_ids
                        else prev.all_metadata_ids
                    ),
                    tier=prev.tier if prev.tier is not None else extra.tier,
                    req_level=prev.req_level if prev.req_level is not None else extra.req_level,
                    cost_multiplier_pct=(
                        prev.cost_multiplier_pct if prev.cost_multiplier_pct is not None else extra.cost_multiplier_pct
                    ),
                    is_lineage=prev.is_lineage or extra.is_lineage,
                    support_req_str=prev.support_req_str if not missing_reqs else extra.support_req_str,
                    support_req_dex=prev.support_req_dex if not missing_reqs else extra.support_req_dex,
                    support_req_int=prev.support_req_int if not missing_reqs else extra.support_req_int,
                    support_require_skill_types=prev.support_require_skill_types or extra.support_require_skill_types,
                    support_exclude_skill_types=prev.support_exclude_skill_types or extra.support_exclude_skill_types,
                    support_add_skill_types=prev.support_add_skill_types or extra.support_add_skill_types,
                    categories=prev.categories or extra.categories,
                    tags=prev.tags or extra.tags,
                )
    norm_to_key: dict[str, str] = {_norm_key(k): k for k in out}
    for rec in _load_lineage_records(poe2db_dir):
        rec_name = str(rec["name_en"])
        nk = _norm_key(rec_name)
        existing_key = norm_to_key.get(nk)
        rec_tags = tuple(str(t) for t in rec["tags"])  # type: ignore[union-attr]
        rec_rlv = int(rec["req_level"])  # type: ignore[arg-type]
        rec_cm = int(rec["cost_multiplier_pct"])  # type: ignore[arg-type]
        rec_spirit = int(rec["spirit_cost_flat"])  # type: ignore[arg-type]
        rec_s, rec_d, rec_i = rec["attr_req"]  # type: ignore[misc]
        rec_fam = tuple(str(f) for f in rec["gem_family"])  # type: ignore[union-attr]
        if existing_key is None:
            meta_id = f"Metadata/Items/Gems/SupportGem{rec['slug_id']}"
            out[rec_name] = GemMeta(
                name=rec_name,
                metadata_id=meta_id,
                all_metadata_ids=(meta_id,),
                is_support=True,
                gem_class="Support Gems",
                source_file=str(rec["source_file"]),
                tier=None,
                min_level=1,
                req_level=rec_rlv,
                reservation_spirit=0,
                additional_reservation_spirit=rec_spirit,
                cost_multiplier_pct=rec_cm,
                categories=rec_fam,
                tags=rec_tags,
                is_lineage=True,
                support_req_str=int(rec_s),
                support_req_dex=int(rec_d),
                support_req_int=int(rec_i),
            )
            norm_to_key[nk] = rec_name
        else:
            prev = out[existing_key]
            missing_reqs = (
                prev.support_req_str == 0
                and prev.support_req_dex == 0
                and prev.support_req_int == 0
                and (int(rec_s) > 0 or int(rec_d) > 0 or int(rec_i) > 0)
            )
            eff_tags = prev.tags if (prev.tags and "Lineage" in prev.tags) else rec_tags
            out[existing_key] = replace(
                prev,
                req_level=prev.req_level if prev.req_level is not None else rec_rlv,
                cost_multiplier_pct=prev.cost_multiplier_pct if prev.cost_multiplier_pct is not None else rec_cm,
                reservation_spirit=0,
                additional_reservation_spirit=(
                    prev.additional_reservation_spirit if prev.additional_reservation_spirit > 0 else rec_spirit
                ),
                categories=prev.categories or rec_fam,
                tags=eff_tags,
                is_lineage=True,
                support_req_str=prev.support_req_str if not missing_reqs else int(rec_s),
                support_req_dex=prev.support_req_dex if not missing_reqs else int(rec_d),
                support_req_int=prev.support_req_int if not missing_reqs else int(rec_i),
            )
    supports_101_fp = poe2db_dir / _SUPPORTS_101_JSON_NAME
    reverse_host_supports: dict[str, set[str]] = {}
    if supports_101_fp.is_file():
        sup_payload = json.loads(supports_101_fp.read_text(encoding="utf-8"))
        sup_entries = sup_payload.get("supports", []) if isinstance(sup_payload, Mapping) else sup_payload
        for rec in sup_entries:
            if not isinstance(rec, Mapping):
                continue
            rec_name = str(rec.get("name") or "").strip()
            if not rec_name:
                continue
            nk = _norm_key(rec_name)
            rec_tier = int(rec["tier"]) if rec.get("tier") is not None else None
            rec_rlv = int(rec["req_level"]) if rec.get("req_level") is not None else None
            rec_cm = int(rec["cost_multiplier_pct"]) if rec.get("cost_multiplier_pct") is not None else None
            rec_res_mult = (
                int(rec["reservation_multiplier_pct"]) if rec.get("reservation_multiplier_pct") is not None else None
            )
            rec_add_sp = int(rec.get("additional_reservation_spirit") or 0)
            rec_s = int(rec.get("support_req_str") or 0)
            rec_d = int(rec.get("support_req_dex") or 0)
            rec_i = int(rec.get("support_req_int") or 0)
            rec_is_lin = bool(rec.get("is_lineage", False))
            rec_ob = bool(rec.get("obtainable_in_101", True))
            rec_req_st = tuple(str(x) for x in (rec.get("require_skill_types") or ()))
            rec_exc_st = tuple(str(x) for x in (rec.get("exclude_skill_types") or ()))
            rec_add_st = tuple(str(x) for x in (rec.get("add_skill_types") or ()))
            rec_cats = tuple(str(x) for x in (rec.get("categories") or ()))
            rec_tags = tuple(str(x) for x in (rec.get("tags") or ()))
            if "Support" not in rec_tags:
                rec_tags = ("Support", *rec_tags)
            rec_all_ids = tuple(str(x) for x in (rec.get("all_metadata_ids") or ()) if str(x))
            rec_mid = str(rec.get("metadata_id") or (rec_all_ids[0] if rec_all_ids else ""))
            if rec_mid and rec_mid not in rec_all_ids:
                rec_all_ids = (rec_mid, *rec_all_ids)
            rec_sup_hosts = frozenset(_norm_key(str(h)) for h in (rec.get("supported_skills") or ()) if str(h).strip())
            for hk in rec_sup_hosts:
                reverse_host_supports.setdefault(hk, set()).add(nk)

            existing_key = norm_to_key.get(nk)
            if existing_key is None:
                out[rec_name] = GemMeta(
                    name=rec_name,
                    metadata_id=rec_mid,
                    all_metadata_ids=rec_all_ids,
                    is_support=True,
                    gem_class="Support Gems",
                    source_file=_SUPPORTS_101_JSON_NAME,
                    tier=rec_tier,
                    min_level=1,
                    req_level=rec_rlv,
                    reservation_spirit=0,
                    additional_reservation_spirit=rec_add_sp,
                    cost_multiplier_pct=rec_cm,
                    categories=rec_cats,
                    tags=rec_tags,
                    is_lineage=rec_is_lin,
                    support_req_str=rec_s,
                    support_req_dex=rec_d,
                    support_req_int=rec_i,
                    support_require_skill_types=rec_req_st,
                    support_exclude_skill_types=rec_exc_st,
                    support_add_skill_types=rec_add_st,
                    reservation_multiplier_pct=rec_res_mult,
                    obtainable_in_101=rec_ob,
                    support_supported_hosts=rec_sup_hosts,
                )
                norm_to_key[nk] = rec_name
            else:
                prev = out[existing_key]
                if not prev.is_support:
                    continue
                missing_reqs = (
                    prev.support_req_str == 0
                    and prev.support_req_dex == 0
                    and prev.support_req_int == 0
                    and (rec_s > 0 or rec_d > 0 or rec_i > 0)
                )
                merged_ids = (
                    tuple(dict.fromkeys((*prev.all_metadata_ids, *rec_all_ids)))
                    if rec_all_ids
                    else prev.all_metadata_ids
                )
                out[existing_key] = replace(
                    prev,
                    all_metadata_ids=merged_ids,
                    tier=prev.tier if prev.tier is not None else rec_tier,
                    req_level=prev.req_level if prev.req_level is not None else rec_rlv,
                    cost_multiplier_pct=prev.cost_multiplier_pct if prev.cost_multiplier_pct is not None else rec_cm,
                    additional_reservation_spirit=(
                        prev.additional_reservation_spirit if prev.additional_reservation_spirit > 0 else rec_add_sp
                    ),
                    categories=prev.categories or rec_cats,
                    tags=prev.tags or rec_tags,
                    is_lineage=prev.is_lineage or rec_is_lin,
                    support_req_str=prev.support_req_str if not missing_reqs else rec_s,
                    support_req_dex=prev.support_req_dex if not missing_reqs else rec_d,
                    support_req_int=prev.support_req_int if not missing_reqs else rec_i,
                    support_require_skill_types=prev.support_require_skill_types or rec_req_st,
                    support_exclude_skill_types=prev.support_exclude_skill_types or rec_exc_st,
                    support_add_skill_types=prev.support_add_skill_types or rec_add_st,
                    reservation_multiplier_pct=(
                        rec_res_mult if rec_res_mult is not None else prev.reservation_multiplier_pct
                    ),
                    obtainable_in_101=prev.obtainable_in_101 and rec_ob,
                    support_supported_hosts=prev.support_supported_hosts | rec_sup_hosts,
                )
        for hk, sup_nks in reverse_host_supports.items():
            host_key = norm_to_key.get(hk)
            if host_key is not None and not out[host_key].is_support:
                prev_host = out[host_key]
                out[host_key] = replace(prev_host, supported_by=prev_host.supported_by | sup_nks)

    unob_lin_norms = {_norm_key(x) for x in UNOBTAINABLE_LINEAGE_1_0}
    for k, gm_item in list(out.items()):
        if gm_item.is_support and gm_item.norm_name in unob_lin_norms and gm_item.obtainable_in_101:
            out[k] = replace(gm_item, obtainable_in_101=False)

    for sup_name, (req_st, exc_st, add_st) in _GGPK_SUPPORT_SKILL_TYPE_RULES.items():
        cur = out.get(sup_name)
        if cur is not None and cur.is_support:
            out[sup_name] = replace(
                cur,
                support_require_skill_types=cur.support_require_skill_types or req_st,
                support_exclude_skill_types=cur.support_exclude_skill_types or exc_st,
                support_add_skill_types=cur.support_add_skill_types or add_st,
            )
    return out


@functools.lru_cache(maxsize=16)
def _resolve_dir_cached(poe2db_dir: Path) -> Path:
    return poe2db_dir.resolve()


@functools.lru_cache(maxsize=8)
def load_all_gem_meta(poe2db_dir: Path = _P.POE2DB_DIR) -> Mapping[str, GemMeta]:
    """Load and cache immutable metadata for all active, meta, and support gems in ``data/poe2db_1.0/``."""
    return MappingProxyType(_load_all_gem_meta_cached(_resolve_dir_cached(poe2db_dir)))


@functools.lru_cache(maxsize=4)
def _norm_gem_index_cached(poe2db_dir: Path) -> Mapping[str, str]:
    return MappingProxyType({norm_key(name): name for name in _load_all_gem_meta_cached(poe2db_dir)})


def _norm_gem_index(poe2db_dir: Path = _P.POE2DB_DIR) -> Mapping[str, str]:
    return _norm_gem_index_cached(_resolve_dir_cached(poe2db_dir))


def get_gem_meta(
    name: str,
    *,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> GemMeta:
    """Resolve a gem name (exact or diacritic-folded case-insensitive) to its ``GemMeta``."""
    if meta is not None:
        if name in meta:
            return meta[name]
        if meta is load_all_gem_meta(poe2db_dir):
            canon = _norm_gem_index(poe2db_dir).get(_norm_key(name))
            if canon is None:
                raise KeyError(f"Unknown PoE2 1.0 gem: {name!r}")
            return meta[canon]
        nk = _norm_key(name)
        for k, v in meta.items():
            if _norm_key(k) == nk:
                return v
        raise KeyError(f"Unknown PoE2 1.0 gem: {name!r}")
    all_meta = load_all_gem_meta(poe2db_dir)
    if name in all_meta:
        return all_meta[name]
    canon = _norm_gem_index(poe2db_dir).get(_norm_key(name))
    if canon is None:
        raise KeyError(f"Unknown PoE2 1.0 gem: {name!r}")
    return all_meta[canon]


# ---------------------------------------------------------------------------
# Gem level & support attribute requirement calculators
# ---------------------------------------------------------------------------


def max_legal_gem_lv(
    gem_name: str,
    char_lv: int,
    tot_s: int,
    tot_d: int,
    tot_i: int,
    *,
    cap_override: int | None = None,
    allow_corrupt_21: bool = False,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> int:
    """Return the highest intrinsic gem level legal for ``char_lv`` and ``(tot_s, tot_d, tot_i)``."""
    for _arg_nm, _arg_val in (("char_lv", char_lv), ("tot_s", tot_s), ("tot_d", tot_d), ("tot_i", tot_i)):
        if isinstance(_arg_val, bool) or not isinstance(_arg_val, int):
            raise TypeError(f"{_arg_nm} must be int, not {type(_arg_val).__name__}")
    gm = get_gem_meta(gem_name, meta=meta, poe2db_dir=poe2db_dir)
    if gm.is_support:
        raise ValueError(f"{gem_name!r} is a Support Gem and has no active skill level curve")
    if cap_override is not None:
        if isinstance(cap_override, bool) or not isinstance(cap_override, int):
            raise TypeError(f"cap_override must be int or None, not {type(cap_override).__name__}")
        cap_lv = min(cap_override, 21 if allow_corrupt_21 else 20)
    else:
        cap_lv = 21 if allow_corrupt_21 else 20
    best: int | None = None
    for glv in range(gm.min_level, cap_lv + 1):
        req = gm.req_at_level(glv)
        if req.req_level > char_lv:
            break
        if tot_s >= req.req_str and tot_d >= req.req_dex and tot_i >= req.req_int:
            best = glv
    if best is None:
        raise ValueError(
            f"No legal gem level for {gm.name!r} (min Lv{gm.min_level}) at char_lv={char_lv}, "
            f"attrs={tot_s}S/{tot_d}D/{tot_i}I"
        )
    return best


def _iter_skill_bar(
    skill_bar: Sequence[SkillBarEntry | tuple[str, Sequence[str]] | tuple[str, Sequence[str], str]],
) -> list[SkillBarEntry]:
    entries: list[SkillBarEntry] = []
    for item in skill_bar:
        if isinstance(item, SkillBarEntry):
            entries.append(item)
        elif len(item) == 2:
            sk, sups = item
            entries.append(SkillBarEntry(name=str(sk), supports=tuple(str(s) for s in sups)))
        elif len(item) == 3:
            sk, sups, note = item
            entries.append(SkillBarEntry(name=str(sk), supports=tuple(str(s) for s in sups), note=str(note)))
        else:
            raise TypeError(f"Unsupported skill bar entry: {item!r}")
    return entries


@functools.lru_cache(maxsize=4096)
def _calc_global_support_reqs_cached(supports_key: tuple[str, ...], poe2db_dir: Path) -> tuple[int, int, int]:
    ts = td = ti = 0
    for sn in supports_key:
        sm = get_gem_meta(sn, poe2db_dir=poe2db_dir)
        ts += sm.support_req_str
        td += sm.support_req_dex
        ti += sm.support_req_int
    return ts, td, ti


def calc_global_support_reqs(
    skill_bar: Sequence[SkillBarEntry | tuple[str, Sequence[str]] | tuple[str, Sequence[str], str]],
    *,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
    weapon_set: int | None = None,
    exclude_skills: Iterable[str] = (),
) -> tuple[int, int, int]:
    """PoE2 cumulative +5/support global attribute pool across enabled skills (optional weapon-set filter)."""
    excl = {_norm_key(s) for s in exclude_skills}
    supports_list: list[str] = []
    for entry in _iter_skill_bar(skill_bar):
        if not entry.enabled or (excl and _norm_key(entry.name) in excl):
            continue
        if weapon_set is not None and weapon_set not in entry.weapon_sets:
            continue
        supports_list.extend(entry.supports)
    supports_key = tuple(supports_list)
    poe2db_dir_res = _resolve_dir_cached(poe2db_dir)
    if meta is None or meta is load_all_gem_meta(poe2db_dir_res):
        return _calc_global_support_reqs_cached(supports_key, poe2db_dir_res)
    ts = td = ti = 0
    for sn in supports_key:
        sm = get_gem_meta(sn, meta=meta, poe2db_dir=poe2db_dir)
        ts += sm.support_req_str
        td += sm.support_req_dex
        ti += sm.support_req_int
    return ts, td, ti


_PerSkillReqEntryKey = tuple[str, int | None, int | None, tuple[str, ...], tuple[tuple[str, int], ...] | None]


def _calc_per_skill_support_reqs_impl(
    entries_key: tuple[_PerSkillReqEntryKey, ...],
    char_lv: int,
    *,
    meta: Mapping[str, GemMeta] | None,
    poe2db_dir: Path,
) -> tuple[int, int, int]:
    ms_out = md_out = mi_out = 0
    for entry_name, entry_level, cap_lv, supports, lv_ov_key in entries_key:
        gm = get_gem_meta(entry_name, meta=meta, poe2db_dir=poe2db_dir)
        if entry_level is not None:
            glv = entry_level
        else:
            assert cap_lv is not None
            glv = gm.min_level
            for cand_lv in range(gm.min_level, cap_lv + 1):
                if gm.req_at_level(cand_lv).req_level <= char_lv:
                    glv = cand_lv
        req = gm.req_at_level(glv)
        gs, gd, gi = req.req_str, req.req_dex, req.req_int
        norm_lv_ov = dict(lv_ov_key) if lv_ov_key is not None else {}
        resolved_supports = [(sn, get_gem_meta(sn, meta=meta, poe2db_dir=poe2db_dir)) for sn in supports]
        # Pass 1 (order-independent): take max intrinsic Str/Dex/Int across host + socketed active spells/curses.
        for sn, sm in resolved_supports:
            if sm.is_support:
                continue
            if (gm.name in TRIGGER_SPELL_META_HOSTS and is_triggerable_spell_gem(sm)) or (
                gm.name == "Blasphemy" and sm.name in BLASPHEMY_SOCKETABLE_CURSES
            ):
                ov_lv = norm_lv_ov.get(_norm_key(sn), norm_lv_ov.get(_norm_key(sm.name)))
                default_lv = (sm.min_level or 1) if gm.name == "Blasphemy" else max(sm.min_level, glv)
                s_lv = ov_lv if ov_lv is not None else default_lv
                s_req = sm.req_at_level(max(sm.min_level, s_lv))
                gs = max(gs, s_req.req_str)
                gd = max(gd, s_req.req_dex)
                gi = max(gi, s_req.req_int)
        # Pass 2: add +5 attribute costs for actual support gems after max intrinsic reqs are settled.
        for _sn, sm in resolved_supports:
            if sm.is_support:
                gs += sm.support_req_str
                gd += sm.support_req_dex
                gi += sm.support_req_int
        ms_out = max(ms_out, gs)
        md_out = max(md_out, gd)
        mi_out = max(mi_out, gi)
    return ms_out, md_out, mi_out


@functools.lru_cache(maxsize=4096)
def _calc_per_skill_support_reqs_cached(
    entries_key: tuple[_PerSkillReqEntryKey, ...],
    char_lv: int,
    poe2db_dir: Path,
) -> tuple[int, int, int]:
    return _calc_per_skill_support_reqs_impl(entries_key, char_lv, meta=None, poe2db_dir=poe2db_dir)


def calc_per_skill_support_reqs(
    skill_bar: Sequence[SkillBarEntry | tuple[str, Sequence[str]] | tuple[str, Sequence[str], str]],
    char_lv: int,
    *,
    level_caps: Mapping[str, int] | None = None,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
    weapon_set: int | None = None,
) -> tuple[int, int, int]:
    """Stricter per-skill additive reading: ``max_skill(skill_req(lv) + sum(socketed_supports_req))``."""
    caps: dict[str, int] = {}
    for k, v in (level_caps or {}).items():
        if isinstance(v, bool) or not isinstance(v, int):
            raise TypeError(f"level_caps[{k!r}] must be int, not {type(v).__name__}")
        caps[_norm_key(k)] = v
    key_items: list[_PerSkillReqEntryKey] = []
    for entry in _iter_skill_bar(skill_bar):
        if not entry.enabled:
            continue
        if weapon_set is not None and weapon_set not in entry.weapon_sets:
            continue
        cap_lv = None if entry.level is not None else min(caps.get(_norm_key(entry.name), 20), 20)
        lv_ov_key: tuple[tuple[str, int], ...] | None = None
        if entry.support_level_overrides:
            ov_dict: dict[str, int] = {}
            for lk, lv_ov in entry.support_level_overrides.items():
                if isinstance(lv_ov, bool) or not isinstance(lv_ov, int) or lv_ov < 1:
                    continue
                ov_dict[_norm_key(lk)] = lv_ov
            if ov_dict:
                lv_ov_key = tuple(sorted(ov_dict.items()))
        key_items.append((entry.name, entry.level, cap_lv, tuple(entry.supports), lv_ov_key))
    entries_key = tuple(key_items)
    poe2db_dir_res = _resolve_dir_cached(poe2db_dir)
    if meta is None or meta is load_all_gem_meta(poe2db_dir_res):
        return _calc_per_skill_support_reqs_cached(entries_key, char_lv, poe2db_dir_res)
    return _calc_per_skill_support_reqs_impl(entries_key, char_lv, meta=meta, poe2db_dir=poe2db_dir)


# ---------------------------------------------------------------------------
# Skill Gem Slot Budget (PoE2 1.0: 9 base slots + Unset Rings / Gemling)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=4)
def _meta_id_index_cached(poe2db_dir: Path) -> Mapping[str, str]:
    idx: dict[str, str] = {}
    for name, gm in _load_all_gem_meta_cached(poe2db_dir).items():
        for mid in (gm.metadata_id, *gm.all_metadata_ids):
            if mid:
                idx[mid.lower()] = name
                tail = mid.rsplit("/", 1)[-1].lower()
                if tail:
                    idx.setdefault(tail, name)
    return MappingProxyType(idx)


def _meta_id_index(poe2db_dir: Path = _P.POE2DB_DIR) -> Mapping[str, str]:
    return _meta_id_index_cached(poe2db_dir.resolve())


def _try_get_gem_meta(
    name: str,
    *,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> GemMeta | None:
    try:
        return get_gem_meta(name, meta=meta, poe2db_dir=poe2db_dir)
    except KeyError:
        return None


_SUPPORT_GEM_ID_RE = re.compile(r"(?:/SupportGem|Support(?:One|Two|Three|Four|Five)?$)")
_SUPPORT_SKILL_ID_RE = re.compile(r"(?:^Support[A-Z]|Support(?:Player)?(?:One|Two|Three|Four|Five)?$)")
_SKILL_ID_SUFFIX_RE = re.compile(r"Player(?:One|Two|Three|Four|Five)?$")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _name_from_skill_or_gem_id(raw_id: str) -> str:
    """Derive a readable fallback name from a PoB2 ``skillId`` or ``gemId`` (e.g. ``SparkPlayer`` -> ``Spark``)."""
    token = raw_id.strip().rsplit("/", 1)[-1]
    for prefix in ("SkillGemAscendancy", "SkillGemPlayerDefault", "SkillGem", "SupportGem"):
        if token.startswith(prefix) and len(token) > len(prefix):
            token = token[len(prefix) :]
            break
    token = _SKILL_ID_SUFFIX_RE.sub("", token)
    return _CAMEL_BOUNDARY_RE.sub(" ", token).strip()


def resolve_xml_gem_for_slot_count(
    *,
    name_spec: str = "",
    gem_id: str = "",
    skill_id: str = "",
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> tuple[str | None, bool]:
    """Resolve a PoB2 XML ``<Gem>`` element to ``(resolved_name, is_support)`` for Skill Gem slot counting.

    Returns ``(None, False)`` when all identifiers are empty, ``(name, True)`` for any Support Gem
    (matching ``GemMeta.is_support``, ``SUPPORT_GEM_FAMILIES``, or GGPK Support ID conventions), and
    ``(name, False)`` for any active/spirit/meta gem including ID-only ``<Gem skillId=.../>`` entries.
    """
    ns = name_spec.strip()
    gid = gem_id.strip()
    sid = skill_id.strip()
    if not ns and not gid and not sid:
        return (None, False)

    gm_obj: GemMeta | None = _try_get_gem_meta(ns, meta=meta, poe2db_dir=poe2db_dir) if ns else None
    if gm_obj is None and gid:
        all_meta = load_all_gem_meta(poe2db_dir) if meta is None else meta
        if meta is None:
            id_idx = _meta_id_index(poe2db_dir)
            canon = id_idx.get(gid.lower()) or id_idx.get(gid.rsplit("/", 1)[-1].lower())
            if canon is not None:
                gm_obj = all_meta.get(canon)
        else:
            gid_low = gid.lower()
            gid_tail = gid_low.rsplit("/", 1)[-1]
            for cand in all_meta.values():
                ids = (cand.metadata_id, *cand.all_metadata_ids)
                if any(m.lower() == gid_low or m.rsplit("/", 1)[-1].lower() == gid_tail for m in ids):
                    gm_obj = cand
                    break
    if gm_obj is None and sid:
        derived_sid = _name_from_skill_or_gem_id(sid)
        if derived_sid:
            gm_obj = _try_get_gem_meta(derived_sid, meta=meta, poe2db_dir=poe2db_dir)

    if gm_obj is not None:
        return (gm_obj.name, gm_obj.is_support)

    if ns:
        if _norm_key(ns) in SUPPORT_GEM_FAMILIES:
            return (ns, True)
        if gid and _SUPPORT_GEM_ID_RE.search(gid):
            return (ns, True)
        if sid and _SUPPORT_SKILL_ID_RE.search(sid):
            return (ns, True)
        return (ns, False)

    # ID-only <Gem> (no nameSpec): detect support IDs, otherwise derive/preserve non-empty active skill name.
    if gid and _SUPPORT_GEM_ID_RE.search(gid):
        return (_name_from_skill_or_gem_id(gid) or gid, True)
    if sid and _SUPPORT_SKILL_ID_RE.search(sid):
        return (_name_from_skill_or_gem_id(sid) or sid, True)

    derived = _name_from_skill_or_gem_id(sid or gid)
    if derived and _norm_key(derived) in SUPPORT_GEM_FAMILIES:
        return (derived, True)
    return (derived or sid or gid, False)


def _parse_bool_flag(val: object, *, default: bool) -> bool:
    """Parse bool or string flag (``"false"``/``"0"``/``"no"`` -> ``False``, ``"true"``/``"1"``/``"yes"`` -> ``True``)."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        low = val.strip().lower()
        if not low:
            return default
        if low in ("false", "0", "no", "off", "n"):
            return False
        if low in ("true", "1", "yes", "on", "y"):
            return True
        raise ValueError(f"Invalid boolean flag string: {val!r}")
    return bool(val)


def is_granted_free_skill(
    skill_name: str,
    *,
    source: str = "",
    is_ascendancy_granted: bool = False,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> bool:
    """Return True iff ``skill_name`` is granted free (Ascendancy, equipped item/weapon, or default attack).

    Matches PoE2 1.0 & PoB2 ``Classes/SkillsTab.lua:1911-1913`` (``fromItem`` / ``fromTree``):
    granted skills do NOT consume one of the character's 9 base Skill Gem slots (``CalcSetup.lua:1026``).
    Ordinary Uncut Skill/Spirit/Meta Gems return ``False`` unless explicitly tagged via
    ``source="Item:..."`` / ``source="Tree:..."`` / ``is_ascendancy_granted=True``.
    """
    if is_ascendancy_granted:
        return True
    src = str(source or "").strip().lower()
    if src and (src in _GRANTED_SOURCE_EXACT or src.startswith(_GRANTED_SOURCE_PREFIXES)):
        return True

    nk = _norm_key(skill_name)
    if not nk:
        return False
    if nk in ASCENDANCY_GRANTED_FREE_SKILLS or nk in ITEM_GRANTED_FREE_SKILLS:
        return True

    gm = _try_get_gem_meta(skill_name, meta=meta, poe2db_dir=poe2db_dir)
    if gm is not None:
        if gm.is_support:
            return False
        return gm.tier is None and nk not in _EXCLUDED_TIERLESS_NON_GRANTED
    return False


def _unpack_slot_entry(
    item: SkillBarEntry
    | _V.SkillHostSpec
    | str
    | tuple[str, Sequence[str]]
    | tuple[str, Sequence[str], str]
    | Mapping[str, object],
) -> tuple[str, bool, str, bool]:
    """Extract ``(name, enabled, source, is_ascendancy_granted)`` from a skill-bar entry."""
    if isinstance(item, SkillBarEntry):
        return (item.name, bool(item.enabled), item.source, bool(item.is_ascendancy_granted))
    if isinstance(item, _V.SkillHostSpec):
        return (item.name, bool(item.enabled), item.source, bool(item.is_ascendancy_granted))
    if isinstance(item, str):
        return (item, True, "", False)
    if isinstance(item, Mapping):
        raw_name = item.get("name") or item.get("skill") or ""
        return (
            str(raw_name),
            _parse_bool_flag(item.get("enabled", True), default=True),
            str(item.get("source", "") or ""),
            _parse_bool_flag(item.get("is_ascendancy_granted", False), default=False),
        )
    if isinstance(item, tuple) and len(item) in (2, 3):
        return (str(item[0]), True, "", False)
    raise TypeError(f"Unsupported skill slot entry: {item!r}")


def count_skill_gem_slots(
    skills: Sequence[
        SkillBarEntry
        | _V.SkillHostSpec
        | str
        | tuple[str, Sequence[str]]
        | tuple[str, Sequence[str], str]
        | Mapping[str, object]
    ],
    *,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
    include_disabled: bool = False,
) -> tuple[int, list[str], list[str]]:
    """Count PoE2 1.0 socketed Skill Gem slots used by ``skills``.

    Returns ``(used_slots, socketed_gem_skills, granted_free_skills)`` where:
    - Each enabled non-granted active/spirit/meta socket group consumes 1 Skill Gem slot (matching PoB2
      ``Classes/SkillsTab.lua:1899-1941``; socketed child gems inside a Meta host such as a Curse inside
      ``Blasphemy`` or a Spell inside ``Cast on Critical`` share the host's single Skill Gem slot).
    - Ascendancy-granted, item/weapon-granted, default weapon attack, and ``source="Item:..."`` /
      ``source="Tree:..."`` skills are placed in ``granted_free_skills`` and consume 0 slots.
    - Skill Gem slots are character-global across Weapon Set 1 and Weapon Set 2 (never per weapon set).
    """
    if isinstance(skills, (str, bytes)):
        raise TypeError("skills must be a sequence of skill entries, not a bare str/bytes")

    socketed: list[str] = []
    granted_free: list[str] = []
    for item in skills:
        name, enabled, source, is_asc = _unpack_slot_entry(item)
        if not include_disabled and not enabled:
            continue
        if is_granted_free_skill(
            name,
            source=source,
            is_ascendancy_granted=is_asc,
            meta=meta,
            poe2db_dir=poe2db_dir,
        ):
            granted_free.append(name)
        else:
            socketed.append(name)
    return (len(socketed), socketed, granted_free)


#: Convenience alias matching ``validate_skill_gem_slot_budget``.
count_socketed_skill_gem_slots = count_skill_gem_slots


def validate_skill_gem_slot_budget(
    skills: Sequence[
        SkillBarEntry
        | _V.SkillHostSpec
        | str
        | tuple[str, Sequence[str]]
        | tuple[str, Sequence[str], str]
        | Mapping[str, object]
    ],
    *,
    max_skill_slots: int | None = None,
    extra_skill_slots: int = 0,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> list[str]:
    """Validate that ``skills`` stays within PoE2 1.0's Skill Gem slot budget.

    Default budget is ``BASE_SKILL_GEM_SLOTS + extra_skill_slots`` (``9`` base per ``CalcSetup.lua:1026``,
    ``+1`` per equipped Unset Ring, ``+2`` for Gemling Legionnaire ``Augmented Flesh``). Pass explicit
    ``max_skill_slots`` to override the total cap directly (mutually exclusive with non-zero
    ``extra_skill_slots``).
    """
    if isinstance(extra_skill_slots, bool) or not isinstance(extra_skill_slots, int) or extra_skill_slots < 0:
        raise ValueError(f"extra_skill_slots must be a non-negative int (got {extra_skill_slots!r})")
    if max_skill_slots is not None:
        if isinstance(max_skill_slots, bool) or not isinstance(max_skill_slots, int) or max_skill_slots < 0:
            raise ValueError(f"max_skill_slots must be a non-negative int (got {max_skill_slots!r})")
        if extra_skill_slots != 0:
            raise ValueError("Specify either max_skill_slots or extra_skill_slots, not both")
        allowed_slots = max_skill_slots
    else:
        allowed_slots = BASE_SKILL_GEM_SLOTS + extra_skill_slots

    used_slots, socketed, granted_free = count_skill_gem_slots(skills, meta=meta, poe2db_dir=poe2db_dir)
    if used_slots > allowed_slots:
        budget_desc = (
            f"allowed={allowed_slots}"
            if max_skill_slots is not None
            else f"allowed={allowed_slots} (base {BASE_SKILL_GEM_SLOTS} + {extra_skill_slots} extra)"
        )
        free_note = f"; granted_free={len(granted_free)} ({', '.join(granted_free)})" if granted_free else ""
        msg = (
            f"Skill Gem slot budget exceeded: used={used_slots} > {budget_desc} "
            f"(socketed: {', '.join(socketed)}{free_note})"
        )
        return [msg]
    return []


# ---------------------------------------------------------------------------
# Unified Skill-Bar Legality Validator
# ---------------------------------------------------------------------------


def is_support_compatible_with_host(
    gm: GemMeta,
    sm: GemMeta,
    *,
    base_host_types: frozenset[str] | None = None,
    effective_host_types: frozenset[str] | set[str] | None = None,
    meta_socketed_spells: Sequence[GemMeta] = (),
    check_poe2db_compatibility: bool = True,
) -> tuple[bool, str | None]:
    """Shared GGPK + PoE2DB compatibility check for a single ``(host_gem, support_gem)`` pair.

    Uses ``_norm_key`` (diacritic-folded lowercase) and honors GGPK unrestricted/special supports
    (``Dialla's Desire``, ``Uruk's Smelting``, ``Breachlord's Rift``, ``Magnetic Remnants``) as well as
    ``support_add_skill_types`` propagated via ``effective_host_types``.
    """
    if not sm.is_support:
        return False, f"Skill {gm.name!r}: {sm.name!r} is not a Support Gem"
    base_types = gm.lower_skill_types if base_host_types is None else base_host_types
    eff_types = base_types if effective_host_types is None else effective_host_types

    # PoE2DB omits GGPK supports with empty requireSkillTypes & excludeSkillTypes from reverse
    # Supported By lists (`Dialla's Desire` sup_int.lua:3018-3020, `Uruk's Smelting` sup_str.lua:8423-8425,
    # `Breachlord's Rift` other.lua:3003-3005).
    norm_sm = sm.norm_name
    supports_leveled_skill = sm.name == "Dialla's Desire" and len(gm.level_table) > 1
    supports_unrestricted_ggpk = norm_sm in _GGPK_UNRESTRICTED_SUPPORTS
    base_type_rule_ok = _support_matches_host_skill_types(gm, sm, host_types=base_types)
    if eff_types is base_types or len(eff_types) == len(base_types):
        type_rule_ok = base_type_rule_ok
        has_added_types = False
    else:
        type_rule_ok = _support_matches_host_skill_types(gm, sm, host_types=eff_types)
        has_added_types = len(eff_types) > len(base_types)
    supports_via_added_type = bool(has_added_types and base_type_rule_ok is False and type_rule_ok is True)
    supports_breachlords_rift = norm_sm == "breachlord's rift" and (
        type_rule_ok is True or (gm.supported_by and "brittle armour" in gm.supported_by)
    )
    supports_magnetic_remnants = norm_sm == "magnetic remnants" and (
        type_rule_ok is True or (gm.supported_by and "remnant potency" in gm.supported_by)
    )
    supports_via_reverse_host = bool(sm.support_supported_hosts and gm.norm_name in sm.support_supported_hosts)
    supports_meta_host = bool(
        supports_leveled_skill
        or supports_unrestricted_ggpk
        or supports_breachlords_rift
        or supports_magnetic_remnants
        or supports_via_added_type
        or supports_via_reverse_host
        or (gm.supported_by and norm_sm in gm.supported_by)
    )
    if check_poe2db_compatibility and not sm.obtainable_in_101:
        return False, f"Skill {gm.name!r}: support {sm.name!r} is unobtainable in PoE2 1.0.1"
    if gm.name in TRIGGER_SPELL_META_HOSTS and not supports_meta_host:
        if norm_sm in TRIGGERED_EXCLUDED_SUPPORTS:
            return (
                False,
                (
                    f"Skill {gm.name!r}: support {sm.name!r} cannot support Triggered skills "
                    "(GGPK excludes SkillType.Triggered)"
                ),
            )
        compat_with_meta_spell = bool(
            any(
                (sp.supported_by and norm_sm in sp.supported_by)
                or (
                    norm_sm == "breachlord's rift"
                    and (
                        _support_matches_host_skill_types(sp, sm) is True
                        or (sp.supported_by and "brittle armour" in sp.supported_by)
                    )
                )
                for sp in meta_socketed_spells
            )
        )
        if check_poe2db_compatibility and gm.supported_by and not compat_with_meta_spell:
            return False, f"Skill {gm.name!r}: support {sm.name!r} is not compatible per PoE2DB Supported By table"
        return True, None
    if check_poe2db_compatibility:
        if (
            sm.support_supported_hosts
            and not supports_via_reverse_host
            and not sm.support_require_skill_types
            and not supports_unrestricted_ggpk
        ):
            return False, f"Skill {gm.name!r}: support {sm.name!r} is not compatible per PoE2DB Supported Gem table"
        if type_rule_ok is False and (not supports_meta_host or (has_added_types and base_type_rule_ok is not False)):
            return False, f"Skill {gm.name!r}: support {sm.name!r} is not compatible per GGPK skill type rules"
        # Host-level structural requirements (Persistent, Banner, Aura, AppliesCurse) cannot be satisfied
        # by hidden triggered sub-skills; never allow a stale PoE2DB Supported By entry to override a failure.
        if type_rule_ok is False and any(
            t.lower() in {"persistent", "banner", "aura", "appliescurse"} for t in sm.support_require_skill_types
        ):
            return (
                False,
                f"Skill {gm.name!r}: support {sm.name!r} is not compatible per GGPK host-level skill type rules",
            )
        if gm.supported_by and not supports_meta_host:
            return False, f"Skill {gm.name!r}: support {sm.name!r} is not compatible per PoE2DB Supported By table"
        if not gm.supported_by and type_rule_ok is None and not supports_meta_host:
            return (
                False,
                (
                    f"Skill {gm.name!r}: support {sm.name!r} compatibility cannot be verified "
                    "(missing Supported By and GGPK type rules)"
                ),
            )
    return True, None


def validate_skill_bar_legality(
    skill_bar: Sequence[SkillBarEntry | tuple[str, Sequence[str]] | tuple[str, Sequence[str], str]],
    *,
    char_lv: int | None = None,
    attrs: _V.AttributeTriple | Mapping[int, _V.AttributeTriple] | tuple[int, int, int] | None = None,
    gear: Sequence[_V.GearAttributeSpec] = (),
    total_spirit: float | None = None,
    spirit_sources: Sequence[_V.SpiritSource] | None = None,
    cannot_gain_spirit_from_equipment: bool = False,
    weapon_sets: Sequence[int] = (1, 2),
    is_gemling: bool = False,
    max_supports_per_host: int = _V.MAX_SUPPORT_SOCKETS_PER_HOST,
    max_lineage_count: int = 1,
    max_skill_slots: int | None = None,
    check_poe2db_compatibility: bool = True,
    meta: Mapping[str, GemMeta] | None = None,
    poe2db_dir: Path = _P.POE2DB_DIR,
) -> list[str]:
    """Validate an entire skill bar against PoE2 1.0 objective rules.

    Wires ``core.support_families`` + ``core.validators`` + ``data/poe2db_1.0/`` to verify:
      1. Lineage uniqueness (<= ``max_lineage_count`` per character) & GGPK support-family mutual exclusion.
      2. Ascendancy-granted skill Lv20/0%Q cap, non-Gemling alt-quality rejection, and <=5 supports/host.
      3. PoE2DB ``Supported By`` skill-support compatibility (when present in the skill's datamine dump).
      4. Active gem character-level & intrinsic Str/Dex/Int reqs + cumulative ``+5``/support colour reqs.
      5. Spirit reservation budget (base skill Spirit + support ``Additional Reservation``).
      6. Optional Skill Gem slot budget (``max_skill_slots``, e.g. ``BASE_SKILL_GEM_SLOTS + extra_skill_slots``).
    """
    if char_lv is not None and (isinstance(char_lv, bool) or not isinstance(char_lv, int)):
        raise TypeError(f"char_lv must be int or None, not {type(char_lv).__name__}")
    if isinstance(max_supports_per_host, bool) or not isinstance(max_supports_per_host, int):
        raise TypeError(f"max_supports_per_host must be int, not {type(max_supports_per_host).__name__}")
    entries = _iter_skill_bar(skill_bar)
    errors: list[str] = []

    if max_skill_slots is not None:
        errors.extend(
            validate_skill_gem_slot_budget(
                entries,
                max_skill_slots=max_skill_slots,
                meta=meta,
                poe2db_dir=poe2db_dir,
            )
        )

    host_specs: list[_V.SkillHostSpec] = []
    active_reqs: list[_V.ActiveGemRequirement] = []
    support_reqs: list[_V.SupportGemRequirement] = []
    spirit_hosts: list[_V.PersistentSpiritHost] = []

    for entry in entries:
        if not entry.enabled:
            continue
        try:
            gm = get_gem_meta(entry.name, meta=meta, poe2db_dir=poe2db_dir)
        except KeyError as exc:
            errors.append(str(exc))
            continue

        if gm.is_support:
            errors.append(f"Skill host {entry.name!r} is a Support Gem, not an active/spirit skill")
            continue

        resolved_lv = entry.level
        if resolved_lv is None:
            if char_lv is not None:
                resolved_lv = gm.min_level
                for cand in range(gm.min_level, 21):
                    if gm.req_at_level(cand).req_level <= char_lv:
                        resolved_lv = cand
            else:
                resolved_lv = max(gm.min_level, 20)
        elif isinstance(resolved_lv, bool) or not isinstance(resolved_lv, int) or resolved_lv < 1:
            errors.append(f"Skill {gm.name!r}: invalid level={resolved_lv!r} (must be int in [1, 21])")
            resolved_lv = gm.min_level
        elif resolved_lv > 21:
            errors.append(f"Skill {gm.name!r}: invalid level={resolved_lv!r} (must be int in [1, 21])")
            resolved_lv = 21

        if resolved_lv < gm.min_level:
            errors.append(f"Skill {gm.name!r} Lv{resolved_lv} is below minimum gem level Lv{gm.min_level}")
            lv_req = gm.req_at_level(gm.min_level)
        else:
            lv_req = gm.req_at_level(resolved_lv)

        if char_lv is not None and lv_req.req_level > char_lv:
            errors.append(f"Skill {gm.name!r} Lv{resolved_lv} requires character Lv{lv_req.req_level} > Lv{char_lv}")

        safe_quality = entry.quality
        if safe_quality is not None and (
            isinstance(safe_quality, bool) or not isinstance(safe_quality, int) or not (0 <= safe_quality <= 30)
        ):
            errors.append(f"Skill {gm.name!r}: invalid quality={safe_quality!r} (must be int in [0, 30])")
            safe_quality = 0

        active_reqs.append(
            _V.ActiveGemRequirement(
                name=gm.name,
                level=resolved_lv,
                req_str=lv_req.req_str,
                req_dex=lv_req.req_dex,
                req_int=lv_req.req_int,
                weapon_sets=entry.weapon_sets,
            )
        )

        sup_specs: list[_V.SupportGemSpec] = []
        extra_spirit = 0
        blasphemy_curse_count = 0
        blasphemy_seen_curses: set[str] = set()
        norm_lv_ov: dict[str, int] = {}
        if entry.support_level_overrides:
            for lk, lv_ov in entry.support_level_overrides.items():
                if isinstance(lv_ov, bool) or not isinstance(lv_ov, int) or not (1 <= lv_ov <= 21):
                    errors.append(
                        f"Skill {gm.name!r}: invalid support_level_overrides[{lk!r}]={lv_ov!r} (must be int in [1, 21])"
                    )
                    continue
                norm_lv_ov[_norm_key(lk)] = lv_ov
        if entry.support_quality_overrides:
            for qk, qv in entry.support_quality_overrides.items():
                if isinstance(qv, bool) or not isinstance(qv, int) or not (0 <= qv <= 30):
                    errors.append(
                        f"Skill {gm.name!r}: invalid support_quality_overrides[{qk!r}]={qv!r} (must be int in [0, 30])"
                    )
        base_host_types: frozenset[str] = frozenset(t.strip().lower() for t in gm.skill_types)
        resolved_supports: list[GemMeta] = []
        meta_socketed_spells: list[GemMeta] = []
        _is_meta_host = gm.name in TRIGGER_SPELL_META_HOSTS

        for sn in entry.supports:
            try:
                sm = get_gem_meta(sn, meta=meta, poe2db_dir=poe2db_dir)
            except KeyError:
                # Still pass through to validators so family/lineage checks catch unknown-dump supports cleanly
                sup_specs.append(_V.SupportGemSpec(sn))
                errors.append(f"Skill {gm.name!r}: unknown PoE2 1.0 support gem {sn!r}")
                continue
            if sm.is_support and not sm.obtainable_in_101:
                # Reported once by `is_support_compatible_with_host` unless skipped (e.g. non-support or meta host).
                pass
            if _is_meta_host and not sm.is_support and is_triggerable_spell_gem(sm):
                meta_socketed_spells.append(sm)

            if not sm.is_support:
                if gm.name == "Blasphemy" and sm.name in BLASPHEMY_SOCKETABLE_CURSES:
                    if sm.name in blasphemy_seen_curses:
                        errors.append(f"Skill {gm.name!r}: duplicate socketed curse gem {sm.name!r}")
                        continue
                    blasphemy_seen_curses.add(sm.name)
                    blasphemy_curse_count += 1
                    ov_c_lv = norm_lv_ov.get(_norm_key(sn), norm_lv_ov.get(_norm_key(sm.name)))
                    c_lv = ov_c_lv if ov_c_lv is not None else (sm.min_level or 1)
                    if sm.level_table:
                        if c_lv < sm.min_level:
                            errors.append(
                                f"Skill {gm.name!r}: socketed curse {sm.name!r} Lv{c_lv} is below minimum gem level Lv{sm.min_level}"
                            )
                            c_req = sm.req_at_level(sm.min_level)
                        else:
                            c_req = sm.req_at_level(c_lv)
                        if char_lv is not None and c_req.req_level > char_lv:
                            errors.append(
                                f"Skill {gm.name!r}: socketed curse {sm.name!r} Lv{c_lv} requires Lv{c_req.req_level} > character Lv{char_lv}"
                            )
                        active_reqs.append(
                            _V.ActiveGemRequirement(
                                name=sm.name,
                                level=c_lv,
                                req_str=c_req.req_str,
                                req_dex=c_req.req_dex,
                                req_int=c_req.req_int,
                                weapon_sets=entry.weapon_sets,
                            )
                        )
                    elif char_lv is not None and sm.req_level is not None and sm.req_level > char_lv:
                        errors.append(
                            f"Skill {gm.name!r}: socketed curse {sm.name!r} requires Lv{sm.req_level} > character Lv{char_lv}"
                        )
                    continue
                if gm.name in TRIGGER_SPELL_META_HOSTS and is_triggerable_spell_gem(sm):
                    ov_s_lv = norm_lv_ov.get(_norm_key(sn), norm_lv_ov.get(_norm_key(sm.name)))
                    s_lv = ov_s_lv if ov_s_lv is not None else max(sm.min_level, resolved_lv)
                    if s_lv < sm.min_level:
                        errors.append(
                            f"Skill {gm.name!r}: socketed spell {sm.name!r} Lv{s_lv} is below minimum gem level Lv{sm.min_level}"
                        )
                        s_req = sm.req_at_level(sm.min_level)
                    else:
                        s_req = sm.req_at_level(s_lv)
                    if char_lv is not None and s_req.req_level > char_lv:
                        errors.append(
                            f"Skill {gm.name!r}: socketed spell {sm.name!r} Lv{s_lv} requires Lv{s_req.req_level} > character Lv{char_lv}"
                        )
                    active_reqs.append(
                        _V.ActiveGemRequirement(
                            name=sm.name,
                            level=s_lv,
                            req_str=s_req.req_str,
                            req_dex=s_req.req_dex,
                            req_int=s_req.req_int,
                            weapon_sets=entry.weapon_sets,
                        )
                    )
                    continue
                errors.append(f"Skill {gm.name!r}: {sn!r} is not a Support Gem")
                continue

            if char_lv is not None and sm.req_level is not None and sm.req_level > char_lv:
                errors.append(
                    f"Skill {gm.name!r}: support {sm.name!r} requires Lv{sm.req_level} > character Lv{char_lv}"
                )
            resolved_supports.append(sm)

        # Fixed-point pre-pass over `support_add_skill_types` so support legality is strictly order-independent.
        compat_indices: set[int] = set()
        fixed_host_types: set[str] = set(base_host_types)
        changed = True
        while changed:
            changed = False
            for idx_s, sm in enumerate(resolved_supports):
                if idx_s in compat_indices:
                    continue
                ok_s, _ = is_support_compatible_with_host(
                    gm,
                    sm,
                    base_host_types=base_host_types,
                    effective_host_types=fixed_host_types,
                    meta_socketed_spells=meta_socketed_spells,
                    check_poe2db_compatibility=check_poe2db_compatibility,
                )
                if ok_s:
                    compat_indices.add(idx_s)
                    if sm.support_add_skill_types:
                        before = len(fixed_host_types)
                        fixed_host_types.update(t.strip().lower() for t in sm.support_add_skill_types)
                        if len(fixed_host_types) > before:
                            changed = True

        for idx_s, sm in enumerate(resolved_supports):
            other_host_types: set[str] = set(base_host_types)
            for j_idx in compat_indices:
                if j_idx != idx_s and resolved_supports[j_idx].support_add_skill_types:
                    other_host_types.update(t.strip().lower() for t in resolved_supports[j_idx].support_add_skill_types)
            ok_s, err_s = is_support_compatible_with_host(
                gm,
                sm,
                base_host_types=base_host_types,
                effective_host_types=other_host_types,
                meta_socketed_spells=meta_socketed_spells,
                check_poe2db_compatibility=check_poe2db_compatibility,
            )
            if not ok_s and err_s:
                errors.append(err_s)

            sup_specs.append(_V.SupportGemSpec(sm.name, is_lineage=sm.is_lineage))
            extra_spirit += sm.additional_reservation_spirit
            for col in sm.support_colors:
                support_reqs.append(_V.SupportGemRequirement(name=sm.name, color=col, weapon_sets=entry.weapon_sets))

        host_specs.append(
            _V.SkillHostSpec(
                name=gm.name,
                level=resolved_lv,
                quality=safe_quality,
                supports=tuple(sup_specs),
                is_ascendancy_granted=entry.is_ascendancy_granted,
                enabled=entry.enabled,
                uses_gemling_alt_quality=entry.uses_gemling_alt_quality,
                claimed_quality_stats=entry.claimed_quality_stats,
            )
        )

        if gm.name == "Blasphemy" and blasphemy_curse_count > 0:
            total_blas_sockets = len(sup_specs) + blasphemy_curse_count
            if total_blas_sockets > max_supports_per_host:
                errors.append(
                    f"Skill {gm.name!r}: {total_blas_sockets} socketed gems "
                    f"({blasphemy_curse_count} curse(s) + {len(sup_specs)} support(s)) "
                    f"exceeds max {max_supports_per_host}"
                )

        if gm.name in TRIGGER_SPELL_META_HOSTS and meta_socketed_spells:
            total_meta_sockets = len(sup_specs) + len(meta_socketed_spells)
            if total_meta_sockets > max_supports_per_host:
                errors.append(
                    f"Skill {gm.name!r}: {total_meta_sockets} socketed gems "
                    f"({len(meta_socketed_spells)} spell(s) + {len(sup_specs)} support(s)) "
                    f"exceeds max {max_supports_per_host}"
                )

        natural_base_sp = 60 * blasphemy_curse_count if gm.name == "Blasphemy" else gm.reservation_spirit
        _ov_raw = entry.spirit_reservation_override
        _ov_bad = _ov_raw is not None and (
            isinstance(_ov_raw, bool)
            or not isinstance(_ov_raw, (int, float))
            or not math.isfinite(_ov_raw)
            or _ov_raw < 0
        )
        if _ov_bad:
            errors.append(f"Skill {gm.name!r}: invalid spirit_reservation_override ({_ov_raw!r})")
        if entry.no_reservation_grant:
            base_sp = 0 if (_ov_raw is None or _ov_bad) else max(0, _ov_raw)
            eff_res_mult = 0.0 if base_sp == 0 else entry.spirit_res_mult
        elif _ov_bad:
            base_sp = natural_base_sp
            eff_res_mult = entry.spirit_res_mult
        elif _ov_raw is not None:
            base_sp = _ov_raw
            eff_res_mult = entry.spirit_res_mult
        else:
            base_sp = natural_base_sp
            eff_res_mult = entry.spirit_res_mult

        _sp_fields_ok = True
        for _sp_fn, _sp_fv in (
            ("spirit_res_mult", entry.spirit_res_mult),
            ("spirit_more_res", entry.spirit_more_res),
            ("spirit_inc_res", entry.spirit_inc_res),
            ("spirit_inc_eff", entry.spirit_inc_eff),
            ("spirit_more_eff", entry.spirit_more_eff),
        ):
            if isinstance(_sp_fv, bool) or not isinstance(_sp_fv, (int, float)):
                errors.append(f"Skill {gm.name!r}: invalid {_sp_fn} ({_sp_fv!r})")
                _sp_fields_ok = False

        if (
            natural_base_sp > 0
            and not entry.no_reservation_grant
            and _ov_raw is not None
            and not _ov_bad
            and _ov_raw <= 0
        ):
            errors.append(
                f"Skill {gm.name!r}: zero/negative spirit_reservation_override ({_ov_raw}) "
                f"requires no_reservation_grant=True (natural reservation {natural_base_sp} Spirit)"
            )
        if _sp_fields_ok and (
            (natural_base_sp > 0 and not entry.no_reservation_grant) or base_sp > 0 or extra_spirit > 0
        ):
            _sp_need_grant = natural_base_sp > 0 and not entry.no_reservation_grant
            if not math.isfinite(entry.spirit_res_mult) or entry.spirit_res_mult <= 0.0:
                errors.append(
                    f"Skill {gm.name!r}: non-positive spirit_res_mult ({entry.spirit_res_mult!r}) "
                    + (
                        f"requires no_reservation_grant=True (natural reservation {natural_base_sp} Spirit)"
                        if _sp_need_grant
                        else "is invalid"
                    )
                )
                _sp_fields_ok = False
            if not math.isfinite(entry.spirit_more_res) or entry.spirit_more_res <= 0.0:
                errors.append(
                    f"Skill {gm.name!r}: non-positive spirit_more_res ({entry.spirit_more_res!r}) "
                    + (
                        f"requires no_reservation_grant=True (natural reservation {natural_base_sp} Spirit)"
                        if _sp_need_grant
                        else "is invalid"
                    )
                )
                _sp_fields_ok = False
            if not math.isfinite(entry.spirit_inc_res) or (1.0 + entry.spirit_inc_res / 100.0) <= 0.0:
                errors.append(
                    f"Skill {gm.name!r}: spirit_inc_res ({entry.spirit_inc_res!r}) zeroes reservation"
                    + (
                        f" and requires no_reservation_grant=True (natural reservation {natural_base_sp} Spirit)"
                        if _sp_need_grant
                        else ""
                    )
                )
                _sp_fields_ok = False
            if not math.isfinite(entry.spirit_inc_eff) or (1.0 + entry.spirit_inc_eff / 100.0) <= 0.0:
                errors.append(f"Skill {gm.name!r}: invalid spirit_inc_eff ({entry.spirit_inc_eff!r})")
                _sp_fields_ok = False
            if not math.isfinite(entry.spirit_more_eff) or entry.spirit_more_eff <= 0.0:
                errors.append(f"Skill {gm.name!r}: non-positive spirit_more_eff ({entry.spirit_more_eff!r}) is invalid")
                _sp_fields_ok = False

        if _sp_fields_ok and (base_sp > 0 or extra_spirit > 0):
            spirit_hosts.append(
                _V.PersistentSpiritHost(
                    name=gm.name,
                    base_spirit=float(base_sp),
                    extra_spirit=float(extra_spirit),
                    res_mult=eff_res_mult,
                    inc_res=entry.spirit_inc_res,
                    more_res=entry.spirit_more_res,
                    inc_eff=entry.spirit_inc_eff,
                    more_eff=entry.spirit_more_eff,
                    weapon_sets=entry.weapon_sets,
                )
            )

    # 1. Core gem & support family / Lineage / Ascendancy / socket-count legality
    errors.extend(
        _V.validate_gem_and_support_legality(
            host_specs,
            is_gemling=is_gemling,
            max_supports_per_host=max_supports_per_host,
            max_lineage_count=max_lineage_count,
        )
    )

    # 2. Attribute requirements (active gems + cumulative +5/support totals + optional gear self-equip)
    if attrs is not None:
        if isinstance(attrs, tuple):
            attr_input: _V.AttributeTriple | Mapping[int, _V.AttributeTriple] = _V.AttributeTriple(
                int(attrs[0]), int(attrs[1]), int(attrs[2])
            )
        else:
            attr_input = attrs
        errors.extend(
            _V.validate_attribute_requirements(
                attr_input,
                gear=gear,
                active_gems=active_reqs,
                support_gems=support_reqs,
                weapon_sets=weapon_sets,
            )
        )

    # 3. Spirit budget
    if total_spirit is not None or spirit_sources is not None:
        errors.extend(
            _V.validate_spirit_budget(
                spirit_hosts,
                spirit_sources=spirit_sources,
                total_spirit=total_spirit,
                cannot_gain_spirit_from_equipment=cannot_gain_spirit_from_equipment,
                weapon_sets=weapon_sets,
            )
        )

    return errors
