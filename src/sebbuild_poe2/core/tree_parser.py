"""
Canonical PoE2 1.0 Passive Tree Stat Parser (`data/reference/tree-1.0.0.json`).

Single cached parser covering EVERY passive node in `tree-1.0.0.json` (small passives, `+5` attribute travel nodes,
notables, keystones, jewel sockets, and ascendancy nodes) parameterized by a declarative `BuildArchetypeProfile`.

Design guarantees:
  1. Strict separation of Bossing, Clearing, Shared Offence, Defence, Sustain, Utility, Attributes, Conditionals,
     and Downsides — boss-only bonuses never leak into clear, clear-only bonuses never leak into bossing, and
     downsides (e.g. `Overzealous` +15% Mana Cost, `Barbaric Strength` +10% Mana Cost, `Raw Mana` +10% Mana Cost,
     `Sand in the Eyes` self-Blind) are always tracked explicitly.
  2. Every relevant small passive, travel node, notable, and keystone is parsed with zero silent drops; only
     verified architectural misses for the given `BuildArchetypeProfile` are excluded.
  3. Fast `functools.lru_cache` per `(tree_path, profile)` node table caching and pure deterministic aggregation
     (`aggregate_allocated_nodes`).
"""

from __future__ import annotations

import functools
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import paths as _P

NodeKind = Literal["small", "travel", "notable", "keystone", "jewel_socket", "ascendancy", "empty"]
StatBucket = Literal[
    "boss",
    "clear",
    "offence",
    "defence",
    "sustain",
    "utility",
    "attributes",
    "conditionals",
    "downsides",
]

# ===========================================================================
# 1. Build Archetype Profile
# ===========================================================================


@dataclass(frozen=True)
class BuildArchetypeProfile:
    """Declarative tag profile describing any PoE2 1.0 build for tree parsing & auditing.

    Every field is hashable so `parse_tree_nodes(profile)` caches cleanly with `functools.lru_cache`.
    """

    name: str = "custom"
    weapon_types: frozenset[str] = frozenset({"melee"})
    damage_types: frozenset[str] = frozenset({"phys", "cold", "fire", "light", "chaos"})

    # Core combat tags (exact prompt specification)
    uses_attacks: bool = True
    uses_spells: bool = False
    uses_minions: bool = False
    uses_totems: bool = False
    uses_projectiles: bool = False
    uses_aoe: bool = True
    uses_chaining: bool = False
    uses_strikes: bool = False
    uses_slams: bool = False
    uses_warcry: bool = False
    uses_marks: bool = False
    uses_curses: bool = False
    uses_banners: bool = False
    uses_heralds: bool = False
    uses_presence: bool = True
    uses_rage: bool = False
    uses_bleed: bool = False
    uses_impale: bool = False
    uses_poison: bool = False
    uses_freeze_chill: bool = False
    uses_shock: bool = False
    uses_ignite: bool = False
    uses_glory: bool = False
    uses_darkness: bool = False
    uses_flasks: bool = True
    uses_charms: bool = True
    uses_blood_magic: bool = False
    uses_ci: bool = False
    uses_mom: bool = False
    uses_shield: bool = False
    uses_focus: bool = False
    uses_armour: bool = False
    uses_evasion: bool = False
    uses_es: bool = False

    # Extended PoE2 1.0 mechanic tags
    uses_shades: bool = False
    uses_stealth: bool = False
    uses_ambush: bool = False
    uses_empowered: bool = False
    uses_armour_break: bool = False
    uses_channelling: bool = False
    uses_frenzy_charges: bool = False
    uses_power_charges: bool = False
    uses_endurance_charges: bool = False
    uses_shapeshift: bool = False
    uses_companions: bool = False
    uses_allies: bool = False
    uses_traps_hazards: bool = False
    uses_grenades: bool = False
    uses_thorns: bool = False
    uses_parry: bool = False
    uses_block: bool = False
    uses_stun: bool = False
    uses_pin: bool = False
    uses_daze: bool = False
    uses_blind: bool = False
    uses_wither: bool = False
    uses_electrocute: bool = False
    uses_crit: bool = True
    uses_meta_skills: bool = False
    uses_weapon_swap: bool = False
    uses_deflection: bool = False
    uses_leech: bool = True
    uses_regen: bool = True
    uses_recoup: bool = True
    uses_spirit: bool = True
    uses_mana: bool = True
    uses_damage_over_time: bool = False
    uses_infusions: bool = False
    uses_invocations: bool = False
    uses_offering: bool = False
    uses_quiver: bool = False
    uses_unarmed: bool = False
    uses_sceptre: bool = False
    uses_talisman: bool = False
    uses_sand_blood_stance: bool = False
    uses_auras: bool = True
    uses_archon: bool = False
    uses_corpses: bool = False
    uses_decay: bool = False
    uses_fragments: bool = False

    @property
    def uses_elemental(self) -> bool:
        return bool(self.damage_types & {"fire", "cold", "light"})

    @property
    def uses_any_charge(self) -> bool:
        return self.uses_frenzy_charges or self.uses_power_charges or self.uses_endurance_charges

    @property
    def uses_any_ele_ailment(self) -> bool:
        return self.uses_freeze_chill or self.uses_shock or self.uses_ignite

    @property
    def uses_any_ailment(self) -> bool:
        return self.uses_any_ele_ailment or self.uses_bleed or self.uses_poison or self.uses_electrocute


#: Canonical reference profile for Invoker Dual-Wield Dagger builds.
INVOKER_DAGGER_PROFILE: BuildArchetypeProfile = BuildArchetypeProfile(
    name="invoker_dagger",
    weapon_types=frozenset({"dagger", "one_handed", "dual_wield", "melee", "martial"}),
    damage_types=frozenset({"phys", "cold", "fire", "light", "chaos"}),
    uses_attacks=True,
    uses_spells=False,
    uses_minions=False,
    uses_totems=False,
    uses_projectiles=False,
    uses_aoe=True,
    uses_chaining=False,
    uses_strikes=True,
    uses_slams=False,
    uses_warcry=False,
    uses_marks=True,
    uses_curses=False,
    uses_banners=False,
    uses_heralds=True,
    uses_presence=True,
    uses_rage=False,
    uses_bleed=False,
    uses_impale=False,
    uses_poison=False,
    uses_freeze_chill=True,
    uses_shock=True,
    uses_ignite=True,
    uses_glory=True,
    uses_darkness=True,
    uses_flasks=True,
    uses_charms=True,
    uses_blood_magic=False,
    uses_ci=False,
    uses_mom=True,
    uses_shield=False,
    uses_focus=False,
    uses_armour=False,
    uses_evasion=True,
    uses_es=True,
    uses_shades=True,
    uses_stealth=True,
    uses_ambush=True,
    uses_empowered=False,
    uses_armour_break=False,
    uses_channelling=False,
    uses_frenzy_charges=False,
    uses_power_charges=False,
    uses_endurance_charges=False,
    uses_blind=True,
    uses_crit=True,
    uses_deflection=True,
    uses_leech=True,
    uses_regen=True,
    uses_recoup=True,
    uses_spirit=True,
    uses_mana=True,
    uses_stun=False,
    uses_weapon_swap=False,
)

#: Canonical reference profile for Master at Arms Two-Handed Sword builds.
MAA_2H_SWORD_PROFILE: BuildArchetypeProfile = BuildArchetypeProfile(
    name="maa_2h_sword",
    weapon_types=frozenset({"sword", "two_handed", "melee", "martial"}),
    damage_types=frozenset({"phys", "fire", "cold", "light", "chaos"}),
    uses_attacks=True,
    uses_spells=False,
    uses_minions=False,
    uses_totems=False,
    uses_projectiles=False,
    uses_aoe=True,
    uses_chaining=False,
    uses_strikes=True,
    uses_slams=False,
    uses_warcry=True,
    uses_marks=True,
    uses_curses=False,
    uses_banners=True,
    uses_heralds=True,
    uses_presence=True,
    uses_rage=True,
    uses_bleed=True,
    uses_impale=True,
    uses_poison=False,
    uses_freeze_chill=False,
    uses_shock=False,
    uses_ignite=False,
    uses_glory=True,
    uses_darkness=False,
    uses_flasks=True,
    uses_charms=True,
    uses_blood_magic=True,
    uses_ci=False,
    uses_mom=False,
    uses_shield=False,
    uses_focus=False,
    uses_armour=True,
    uses_evasion=False,
    uses_es=True,  # Cloak of Flame / Soul Tether hybrid ES
    uses_shades=False,
    uses_stealth=False,
    uses_ambush=False,
    uses_empowered=True,
    uses_armour_break=True,
    uses_channelling=True,
    uses_frenzy_charges=True,
    uses_power_charges=False,
    uses_endurance_charges=False,
    uses_blind=False,
    uses_crit=True,
    uses_deflection=False,
    uses_leech=True,
    uses_regen=True,
    uses_recoup=True,
    uses_spirit=True,
    uses_mana=False,  # Blood Magic in Mid/Late/Chase
    uses_stun=True,
    uses_weapon_swap=True,
    uses_damage_over_time=True,  # Bleeding DoT
    uses_sand_blood_stance=True,
)


# ===========================================================================
# 2. Text cleaning, Tree loading & Node classification
# ===========================================================================

_BRACKET_PIPE_RE = re.compile(r"\[[^|\]]+\|([^\]]+)\]")
_BRACKET_PLAIN_RE = re.compile(r"\[([^\]]+)\]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")


def clean_stat_text(raw: str) -> str:
    """Strip PoE2 bracket markup (`[Link|Display]`, `[Link]`) and HTML tags into plain stat text."""
    s = _BRACKET_PIPE_RE.sub(r"\1", raw)
    s = _BRACKET_PLAIN_RE.sub(r"\1", s)
    s = _HTML_TAG_RE.sub("", s)
    return " ".join(s.split()).strip()


@functools.lru_cache(maxsize=4)
def load_tree_data(tree_path: Path = _P.TREE_JSON) -> dict:
    """Cached raw `tree-1.0.0.json` loader."""
    return json.loads(Path(tree_path).read_text(encoding="utf-8"))


def classify_node_kind(node: Mapping[str, object]) -> NodeKind:
    """Classify a raw `tree-1.0.0.json` node dict into its canonical `NodeKind`."""
    if node.get("ascendancyId"):
        return "ascendancy"
    if node.get("isMastery") or node.get("isOnlyImage"):
        return "empty"
    if node.get("isJewelSocket"):
        return "jewel_socket"
    if node.get("classStartIndex") is not None or node.get("isAscendancyStart") or not node.get("name"):
        return "empty"
    if node.get("isKeystone"):
        return "keystone"
    if node.get("isNotable"):
        return "notable"
    if node.get("isGenericAttribute"):
        return "travel"
    stats = node.get("stats") or ()
    if not stats:
        return "empty"
    for raw in stats:
        if "+5 to any attribute" in clean_stat_text(str(raw)).lower():
            return "travel"
    return "small"


# ===========================================================================
# 3. Architectural-miss detection (strictly tied to BuildArchetypeProfile)
# ===========================================================================

# Weapon-specific substrings -> required key in `profile.weapon_types`
_WEAPON_GATES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\bbows?\b|\barrows?\b"), "bow", "bow_only"),
    (re.compile(r"\bcrossbows?\b|\bbolts?\b|\breload"), "crossbow", "crossbow_only"),
    (re.compile(r"\bmaces?\b"), "mace", "mace_only"),
    (re.compile(r"\baxes?\b"), "axe", "axe_only"),
    (re.compile(r"\bswords?\b"), "sword", "sword_only"),
    (re.compile(r"\bdaggers?\b"), "dagger", "dagger_only"),
    (re.compile(r"\bclaws?\b"), "claw", "claw_only"),
    (re.compile(r"\bspears?\b"), "spear", "spear_only"),
    (re.compile(r"\bquartersta(?:ff|ves)\b"), "quarterstaff", "quarterstaff_only"),
    (re.compile(r"\bflails?\b"), "flail", "flail_only"),
    (re.compile(r"\bwands?\b"), "wand", "wand_only"),
    (re.compile(r"(?<!quarter)\bstaves\b|(?<!quarter)\bstaff\b"), "staff", "staff_only"),
    (re.compile(r"\b(?:two[\s-]?handed|2h)\b"), "two_handed", "two_handed_only"),
    (re.compile(r"\b(?:one[\s-]?handed|1h)\b"), "one_handed", "one_handed_only"),
    (re.compile(r"\bdual wield"), "dual_wield", "dual_wield_only"),
)

# Standalone weapon-class words inside compound phrases like "with Maces or Swords"
_MULTI_WEAPON_TOKENS: dict[str, str] = {
    "bow": "bow",
    "bows": "bow",
    "crossbow": "crossbow",
    "crossbows": "crossbow",
    "mace": "mace",
    "maces": "mace",
    "axe": "axe",
    "axes": "axe",
    "sword": "sword",
    "swords": "sword",
    "dagger": "dagger",
    "daggers": "dagger",
    "claw": "claw",
    "claws": "claw",
    "spear": "spear",
    "spears": "spear",
    "quarterstaff": "quarterstaff",
    "quarterstaves": "quarterstaff",
    "flail": "flail",
    "flails": "flail",
    "wand": "wand",
    "wands": "wand",
    "staff": "staff",
    "staves": "staff",
    "talisman": "talisman",
    "talismans": "talisman",
    "sceptre": "sceptre",
    "sceptres": "sceptre",
    "unarmed": "unarmed",
}
_MULTI_WEAPON_RE = re.compile(r"\b(" + "|".join(sorted(_MULTI_WEAPON_TOKENS, key=len, reverse=True)) + r")\b")


def line_architectural_miss_reason(line_lower: str, profile: BuildArchetypeProfile, node_name: str = "") -> str | None:
    """Return an explicit architectural-miss reason if `line_lower` cannot apply to `profile`, else `None`.

    Note: lines referencing a weapon disjunction like "with Axes, Maces or Swords" are accepted if ANY listed
    weapon is present in `profile.weapon_types`.
    """
    s = line_lower
    nl = node_name.lower()

    # Minion / Companion / Ally / Totem / Trap / Hazard / Grenade / Offering / Shapeshift / Command / Corpse / Archon / Fragment
    if not profile.uses_minions and re.search(
        r"\bminions?\b|\brevive\b|\bofferings?\b|\bskeletal\b|\bzombies?\b|\bspectres?\b|\bpuppet master\b|\bcommand skill",
        s,
    ):
        return "minion_only"
    if not profile.uses_companions and re.search(r"\bcompanions?\b|\btamed\b", s):
        return "companion_only"
    if (
        not profile.uses_allies
        and re.search(r"\ballies\b|\bally\b|\bparty\b", s)
        and "you and" not in s
        and "or allies" not in s
    ):
        return "ally_only"
    if not profile.uses_totems and re.search(r"\btotems?\b|\bballista", s):
        return "totem_only"
    if not profile.uses_traps_hazards and re.search(r"\btraps?\b|\bhazards?\b|\bmines?\b", s):
        return "trap_or_hazard_only"
    if not profile.uses_grenades and re.search(r"\bgrenades?\b", s):
        return "grenade_only"
    if not profile.uses_fragments and re.search(r"\bfragments?\b", s):
        return "fragment_only"
    if not profile.uses_corpses and re.search(r"\bcorpses?\b", s):
        return "corpse_only"
    if not profile.uses_archon and re.search(r"\barchon\b", s):
        return "archon_only"
    if not profile.uses_decay and re.search(r"\bdecay\b", s):
        return "decay_only"
    if not profile.uses_shapeshift and re.search(
        r"\bshapeshift|\bbear form|\bwolf form|\bwyvern|\bplant\b|\bplants\b|\bfissure", s
    ):
        return "shapeshift_or_druid_only"

    # Spell / Cast / Invocation / Infusion / Meta-energy / Storm / Plant / Curse / Orb / Seal / Ice Crystal
    if not profile.uses_spells:
        if (
            re.search(
                r"\bspell(?:s)?\b|\bcast speed\b|\bcasting\b|\binvocat|\binfusion|\bremnants?\b|\barcane surge\b|"
                r"\bchannelled spell|\borb skills?\b|\bsealed skills?\b|\bseal gain\b|\bice crystal\b",
                s,
            )
            and "attack" not in s
            and "skill speed" not in s
        ):
            return "spell_only"
        if "mana cost" in s and "cast" in s and "attack" not in s:
            return "spell_only"
    if not profile.uses_invocations and re.search(r"\binvocat", s):
        return "invocation_only"
    if not profile.uses_infusions and re.search(r"\binfusion|\bremnants?\b", s):
        return "infusion_only"
    if not profile.uses_meta_skills and re.search(
        r"\bmeta skills?\b|\btrigger(?:ed)? skills?\b|\btrigger(?:ed)? spells?\b|\benergy gained\b|\bgain \d+% increased energy\b",
        s,
    ):
        return "meta_skill_only"
    if (
        not profile.uses_curses
        and re.search(r"\bcurses?\b|\bcursed\b|\bhex(?:es)?\b|\bdoom\b", s)
        and not re.search(r"\bon you\b", s)
    ):
        return "curse_only"

    # Weapon-type checks (support disjunctions such as "Axes, Maces and Swords")
    mentioned_weapons = {_MULTI_WEAPON_TOKENS[m.group(1)] for m in _MULTI_WEAPON_RE.finditer(s)}
    if mentioned_weapons:
        active_weapons = set(profile.weapon_types)
        if profile.uses_unarmed:
            active_weapons.add("unarmed")
        if profile.uses_sceptre:
            active_weapons.add("sceptre")
        if profile.uses_talisman:
            active_weapons.add("talisman")
        if not (mentioned_weapons & active_weapons):
            return f"weapon_only:{','.join(sorted(mentioned_weapons))}"

    for pat, req_tag, reason in _WEAPON_GATES:
        if pat.search(s) and req_tag not in profile.weapon_types:
            # Don't reject disjunctions that matched an active weapon above
            if mentioned_weapons and (mentioned_weapons & set(profile.weapon_types)):
                continue
            # "wielding a Two Handed Weapon" vs Giant's Blood keystone
            if nl == "giant's blood" and ("sword" in profile.weapon_types or "two_handed" in profile.weapon_types):
                continue
            return reason

    # Quiver / Shield / Focus / Parry / Block
    if not profile.uses_quiver and re.search(r"\bquivers?\b", s):
        return "quiver_only"
    if not profile.uses_shield and re.search(
        r"(?<!energy )\bshields?\b|\bbucklers?\b|\braise shield\b|\bshield wall\b", s
    ):
        return "shield_only"
    if not profile.uses_focus and re.search(r"\bfocus\b|\bfoci\b", s) and "focus" in s.split():
        return "focus_only"
    if not profile.uses_focus and re.search(r"equipped focus|\bfrom focus\b|\bwith a focus\b", s):
        return "focus_only"
    if not profile.uses_parry and re.search(r"\bparry|\bparried\b", s):
        return "parry_only"
    if (
        not (profile.uses_block or profile.uses_shield)
        and re.search(r"\bblock(?:ing|ed)?\b", s)
        and "unblockable" not in s
    ):
        return "block_only"

    # Projectiles / Chaining / Slams / Warcries / Banners / Marks / Heralds
    if (
        not profile.uses_projectiles
        and re.search(r"\bprojectiles?\b|\bpierce|\bfork|\breturn(?:ing)?\b|\bsplit\b", s)
        and "melee" not in s
    ):
        return "projectile_only"
    if not profile.uses_chaining and re.search(r"\bchain(?:s|ing)?\b", s) and "chained" not in s:
        return "chain_only"
    if not profile.uses_slams and re.search(r"\bslams?\b|\baftershocks?\b|\bjagged ground\b|\bshockwave", s):
        return "slam_only"
    if not profile.uses_warcry and re.search(r"\bwarcr(?:y|ies|ied)\b", s):
        return "warcry_only"
    if not profile.uses_banners and re.search(r"\bbanners?\b|\bvalour\b", s):
        return "banner_only"
    if not profile.uses_marks and re.search(r"\bmarks?\b|\bmarked\b", s):
        return "mark_only"
    if not profile.uses_heralds and re.search(r"\bheralds?\b", s):
        return "herald_only"

    # Build-specific combat mechanics (Rage, Bleed, Impale, Poison, Ailments, Shades, Stealth, Ambush, Stance, etc.)
    on_you = bool(re.search(r"\bon you\b|\bagainst you\b|\byou are\b", s))
    if not profile.uses_rage and re.search(r"\brage\b", s):
        return "rage_only"
    if (
        not profile.uses_bleed
        and re.search(r"\bbleed(?:ing|s)?\b|\bblood loss\b|\baggravat", s)
        and not on_you
        and "immune to" not in s
    ):
        return "bleed_only"
    if not profile.uses_impale and re.search(r"\bimpale|\bburied blade", s):
        return "impale_only"
    if not profile.uses_sand_blood_stance and re.search(
        r"\bblood stance\b|\bsand stance\b|\bchampion of sarn\b|\bchampion of theopolis\b|\bmaster of the arena\b|"
        r"\bsand disk\b|\bblood ground\b|\bsatiated\b",
        s,
    ):
        return "sand_blood_stance_only"
    if not profile.uses_poison and re.search(r"\bpoison(?:ed|s|ing)?\b", s) and not on_you:
        return "poison_only"
    if not profile.uses_electrocute and re.search(r"\belectrocut", s) and not on_you:
        return "electrocute_only"
    if not profile.uses_wither and re.search(r"\bwither(?:ed|ing)?\b", s) and not on_you:
        return "wither_only"
    if (
        not profile.uses_freeze_chill
        and re.search(r"\bfreeze|\bfrozen\b|\bchill(?:ed|ing)?\b|\bshatter", s)
        and not on_you
        and "threshold" not in s
    ):
        return "freeze_chill_only"
    if (
        not profile.uses_shock
        and re.search(r"\bshock(?:ed|ing|s)?\b", s)
        and not on_you
        and "aftershock" not in s
        and "threshold" not in s
    ):
        return "shock_only"
    if (
        not profile.uses_ignite
        and re.search(r"\bignite|\bflammabil|\bburning\b|\bincinerat", s)
        and not on_you
        and "threshold" not in s
    ):
        return "ignite_only"
    if not profile.uses_any_ailment and re.search(r"\bailments?\b", s) and "threshold" not in s and not on_you:
        return "ailment_only"
    if (
        not profile.uses_any_ele_ailment
        and re.search(r"\belemental ailments?\b", s)
        and "threshold" not in s
        and not on_you
    ):
        return "ele_ailment_only"
    if not (
        profile.uses_freeze_chill or profile.uses_stun or profile.uses_pin or profile.uses_electrocute
    ) and re.search(r"\bimmobilis", s):
        return "immobilisation_only"
    if not profile.uses_auras and re.search(r"\baura skills?\b", s):
        return "aura_only"
    if not profile.uses_shades and re.search(r"\bshades?\b", s):
        return "shade_only"
    if not profile.uses_stealth and re.search(r"\bstealth\b|\bsurprise|\bsurprised\b", s):
        return "stealth_only"
    if not profile.uses_ambush and re.search(r"\bambush", s):
        return "ambush_only"
    if not profile.uses_darkness and re.search(r"\bdarkness\b|\bnightguard\b", s) and nl != "embrace the night":
        return "darkness_only"
    if not profile.uses_glory and re.search(r"\bglory\b", s):
        return "glory_only"
    if not profile.uses_empowered and re.search(r"\bempowered\b|\bexerted\b", s):
        return "empowered_only"
    if (
        not profile.uses_armour_break
        and re.search(r"\barmour break|\bbreak \d+%|\bfully broken armour|\bbroken armour", s)
        and "your armour" not in s
    ):
        return "armour_break_only"
    if not profile.uses_channelling and re.search(r"\bchannell", s):
        return "channelling_only"
    if not profile.uses_thorns and re.search(r"\bthorns\b", s):
        return "thorns_only"
    if not profile.uses_pin and re.search(r"\bpin\b|\bpinned\b|\bpinning\b", s) and not on_you:
        return "pin_only"
    if not profile.uses_daze and re.search(r"\bdaze|\bdazed\b", s) and not on_you:
        return "daze_only"
    if (
        not profile.uses_stun
        and re.search(r"\bstun buildup\b|\bheavy stun|\bstunned enemies\b|\bstun duration\b|\bcrushing blow", s)
        and "threshold" not in s
        and not on_you
        and "cannot be" not in s
    ):
        return "stun_offence_only"
    if not profile.uses_weapon_swap and re.search(r"\bweapon swap\b|\bswapping weapons\b|\brecently swapped\b", s):
        return "weapon_swap_only"

    # Charges (only miss if the specific charge type is unused; generic "Charge" checks uses_any_charge)
    if (
        not profile.uses_frenzy_charges
        and "frenzy charge" in s
        and "power charge" not in s
        and "endurance charge" not in s
    ):
        return "frenzy_charge_only"
    if (
        not profile.uses_power_charges
        and "power charge" in s
        and "frenzy charge" not in s
        and "endurance charge" not in s
    ):
        return "power_charge_only"
    if (
        not profile.uses_endurance_charges
        and "endurance charge" in s
        and "frenzy charge" not in s
        and "power charge" not in s
    ):
        return "endurance_charge_only"
    if (
        not profile.uses_any_charge
        and re.search(r"\bcharges?\b", s)
        and "flask" not in s
        and "charm" not in s
        and "recharge" not in s
    ):
        return "charge_only"

    # Defence-layer misses (strictly ONLY pure single-defence lines!)
    if (
        not profile.uses_armour
        and re.search(r"\barmour\b", s)
        and "evasion" not in s
        and "energy shield" not in s
        and "break" not in s
        and "broken" not in s
        and "iron reflexes" not in nl
    ):
        return "armour_only"
    if (
        not profile.uses_evasion
        and re.search(r"\bevasion\b|\bdeflect", s)
        and not re.search(r"armour and evasion|evasion and energy shield|armour, evasion", s)
        and "iron reflexes" not in nl
        and "blind" not in s
    ):
        return "evasion_or_deflection_only"
    if (
        not profile.uses_es
        and re.search(r"\benergy shield\b", s)
        and "armour" not in s
        and "evasion" not in s
        and "life" not in s
    ):
        return "es_only"

    # Blood Magic vs pure Mana-only lines (cost increases still apply to Blood Magic via conversion!)
    if profile.uses_blood_magic and not profile.uses_mana:
        if (
            re.search(r"\bmana\b", s)
            and "cost" not in s
            and "blood magic" not in nl
            and "eldritch battery" not in nl
            and "mind over matter" not in nl
            and not re.search(r"life and mana|mana and life|maximum life", s)
        ):
            return "mana_only_under_blood_magic"
        if re.search(r"\bmana flask|\bmana recovery from flasks|\bmana leech|\bas mana\b", s) and not re.search(
            r"life and mana|mana and life", s
        ):
            return "mana_only_under_blood_magic"
        if re.search(r"\bmana cost efficiency\b", s) and "life" not in s and "attack" not in s:
            return "mana_only_under_blood_magic"

    # Damage over time when unused
    if (
        not profile.uses_damage_over_time
        and not profile.uses_bleed
        and not profile.uses_poison
        and not profile.uses_ignite
        and re.search(r"\bdamage over time\b|\bdamaging ailments?\b", s)
        and "taken" not in s
        and "take " not in s
    ):
        return "dot_only"

    # Specific damage-type misses when not in profile.damage_types
    if (
        "chaos" not in profile.damage_types
        and re.search(r"\bchaos damage\b", s)
        and "taken" not in s
        and "resistance" not in s
        and "immune" not in s
    ):
        return "chaos_dmg_only"
    if (
        "cold" not in profile.damage_types
        and re.search(r"\bcold damage\b", s)
        and "taken" not in s
        and "resistance" not in s
    ):
        return "cold_dmg_only"
    if (
        "fire" not in profile.damage_types
        and re.search(r"\bfire damage\b", s)
        and "taken" not in s
        and "resistance" not in s
    ):
        return "fire_dmg_only"
    if (
        "light" not in profile.damage_types
        and re.search(r"\blightning damage\b", s)
        and "taken" not in s
        and "resistance" not in s
    ):
        return "light_dmg_only"
    if (
        "phys" not in profile.damage_types
        and re.search(r"\bphysical damage\b", s)
        and "taken" not in s
        and "reduction" not in s
    ):
        return "phys_dmg_only"

    # Presence-only when unused
    if not profile.uses_presence and "presence" in s:
        return "presence_only"
    # Flask/Charm misses when unused
    if not profile.uses_flasks and re.search(r"\bflasks?\b", s):
        return "flask_only"
    if not profile.uses_charms and re.search(r"\bcharms?\b", s):
        return "charm_only"

    return None


# ===========================================================================
# 4. Parsed Node & Stat Line Data Model
# ===========================================================================


@dataclass(frozen=True)
class ParsedStatLine:
    """One cleaned passive stat line with its parsed bucket, canonical key, value, and optional miss reason."""

    raw_line: str
    bucket: StatBucket | None
    key: str | None
    value: float
    miss_reason: str | None = None


@dataclass(frozen=True)
class ParsedNodeStats:
    """Complete structured parse result for one passive tree node under a `BuildArchetypeProfile`."""

    node_id: str
    name: str
    kind: NodeKind
    is_travel: bool
    boss: Mapping[str, float] = field(default_factory=dict)
    clear: Mapping[str, float] = field(default_factory=dict)
    offence: Mapping[str, float] = field(default_factory=dict)
    defence: Mapping[str, float] = field(default_factory=dict)
    sustain: Mapping[str, float] = field(default_factory=dict)
    utility: Mapping[str, float] = field(default_factory=dict)
    attributes: Mapping[str, float] = field(default_factory=dict)
    conditionals: Mapping[str, float] = field(default_factory=dict)
    downsides: Mapping[str, float] = field(default_factory=dict)
    flat_stats: Mapping[str, float] = field(default_factory=dict)
    parsed_lines: tuple[ParsedStatLine, ...] = ()
    missed_lines: tuple[tuple[str, str], ...] = ()
    unmatched_lines: tuple[str, ...] = ()

    @property
    def has_relevant_stats(self) -> bool:
        return bool(
            self.is_travel
            or self.boss
            or self.clear
            or self.offence
            or self.defence
            or self.sustain
            or self.utility
            or self.attributes
            or self.conditionals
            or self.downsides
        )


# ===========================================================================
# 5. Exact & Structured Stat Line Parser
# ===========================================================================


def _add(buckets: dict[str, dict[str, float]], bucket: StatBucket, key: str, value: float) -> None:
    d = buckets[bucket]
    d[key] = d.get(key, 0.0) + float(value)


def _first_number(text: str, default: float = 1.0) -> float:
    m = _NUM_RE.search(text)
    return float(m.group(0)) if m else default


def _parse_single_stat_line(
    line: str,
    profile: BuildArchetypeProfile,
    node_name: str,
    buckets: dict[str, dict[str, float]],
) -> ParsedStatLine:
    """Parse one cleaned stat line into its exact domain bucket(s) or architectural miss."""
    s = line.strip()
    sl = s.lower()

    # 0. Travel attribute choice node (+5 to any Attribute)
    if re.fullmatch(r"\+(\d+) to any attribute", sl):
        v = float(_first_number(sl, 5.0))
        _add(buckets, "attributes", "travel_attr_choice", v)
        return ParsedStatLine(s, "attributes", "travel_attr_choice", v)

    # 1. Architectural-miss check BEFORE generic pattern matching
    miss = line_architectural_miss_reason(sl, profile, node_name=node_name)
    if miss is not None:
        return ParsedStatLine(s, None, None, 0.0, miss_reason=miss)

    # 2. Named / high-precision special mechanics & bossing/clearing/sustain notables
    # --- Bossing / Rare-Unique / Culling / Low-Life Enemy / Opening Blow / High Alert ---
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased critical damage bonus against unique enemies", sl):
        v = float(m.group(1))
        _add(buckets, "boss", "cm_boss", v)
        return ParsedStatLine(s, "boss", "cm_boss", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased damage with hits against rare (?:and|or) unique enemies", sl):
        v = float(m.group(1))
        _add(buckets, "boss", "inc_hit_boss", v)
        return ParsedStatLine(s, "boss", "inc_hit_boss", v)

    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% increased chance to inflict ailments against rare (?:and|or) unique enemies", sl
    ):
        v = float(m.group(1))
        _add(buckets, "boss", "ailment_chance_vs_rare_unique", v)
        return ParsedStatLine(s, "boss", "ailment_chance_vs_rare_unique", v)

    if m := re.search(
        r"skills gain (\d+) glory every (\d+) seconds for each rare or unique monster in your presence", sl
    ):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "boss", "glory_per_s_rare_unique", v)
        _add(buckets, "conditionals", "glorious_anticipation", 1.0)
        return ParsedStatLine(s, "boss", "glory_per_s_rare_unique", v)

    if "culling strike against enemies you mark" in sl:
        _add(buckets, "boss", "culling_vs_marked", 1.0)
        _add(buckets, "conditionals", "marked_for_death", 1.0)
        return ParsedStatLine(s, "boss", "culling_vs_marked", 1.0)

    if sl == "culling strike" or "hits have culling strike" in sl:
        _add(buckets, "boss", "culling_strike", 1.0)
        _add(buckets, "clear", "culling_strike", 1.0)
        return ParsedStatLine(s, "boss", "culling_strike", 1.0)

    if m := re.search(r"(\d+(?:\.\d+)?)% increased culling strike threshold", sl):
        v = float(m.group(1))
        _add(buckets, "boss", "culling_threshold_inc", v)
        _add(buckets, "clear", "culling_threshold_inc", v)
        return ParsedStatLine(s, "boss", "culling_threshold_inc", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased damage with hits against enemies that are on low life", sl):
        v = float(m.group(1))
        _add(buckets, "boss", "low_life_enemy_hit_dmg", v)
        return ParsedStatLine(s, "boss", "low_life_enemy_hit_dmg", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased critical damage bonus against enemies that are on low life", sl):
        v = float(m.group(1))
        _add(buckets, "boss", "low_life_enemy_crit_dmg", v)
        return ParsedStatLine(s, "boss", "low_life_enemy_crit_dmg", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased critical damage bonus against high alert enemies", sl):
        v = float(m.group(1))
        _add(buckets, "boss", "high_alert_enemy_crit_dmg", v)
        return ParsedStatLine(s, "boss", "high_alert_enemy_crit_dmg", v)

    if m := re.search(r"opening blows deal (\d+(?:\.\d+)?)% increased damage", sl):
        v = float(m.group(1))
        _add(buckets, "clear", "opening_blow_dmg", v)
        _add(buckets, "boss", "opening_blow_dmg", v * 0.15)
        return ParsedStatLine(s, "clear", "opening_blow_dmg", v)

    if "rare or unique" in sl or "unique enemies" in sl or "rare and unique" in sl:
        v = _first_number(sl, 1.0)
        _add(buckets, "boss", "boss_conditional_bonus", v)
        return ParsedStatLine(s, "boss", "boss_conditional_bonus", v)

    # --- Special named sustain/defence/conditional notables ---
    if "mana regeneration rate also" in sl and "flask" in sl:
        _add(buckets, "sustain", "celestial_concoction", 1.0)
        _add(buckets, "conditionals", "celestial_concoction", 1.0)
        return ParsedStatLine(s, "sustain", "celestial_concoction", 1.0)

    if "per 12 item evasion on equipped body armour" in sl:
        _add(buckets, "defence", "spectral_ward", 1.0)
        _add(buckets, "conditionals", "spectral_ward", 1.0)
        return ParsedStatLine(s, "defence", "spectral_ward", 1.0)

    if "per 1 maximum energy shield on equipped helmet" in sl:
        _add(buckets, "defence", "subterfuge_mask", 1.0)
        _add(buckets, "conditionals", "subterfuge_mask", 1.0)
        return ParsedStatLine(s, "defence", "subterfuge_mask", 1.0)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased cost efficiency of attacks", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "attack_cost_efficiency", v)
        return ParsedStatLine(s, "sustain", "attack_cost_efficiency", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of skill mana costs converted to life costs", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "mana_cost_converted_to_life", v)
        return ParsedStatLine(s, "sustain", "mana_cost_converted_to_life", v)

    if "blind you inflict with hits against enemies is also applied to you" in sl:
        _add(buckets, "downsides", "self_blind_on_blind_hit", 1.0)
        _add(buckets, "conditionals", "sand_in_the_eyes", 1.0)
        return ParsedStatLine(s, "downsides", "self_blind_on_blind_hit", 1.0)

    if "cannot be blinded while on full life" in sl:
        _add(buckets, "defence", "cannot_be_blinded_full_life", 1.0)
        return ParsedStatLine(s, "defence", "cannot_be_blinded_full_life", 1.0)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased mana regeneration rate while on full life", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "mreg_on_full_life", v)
        return ParsedStatLine(s, "sustain", "mreg_on_full_life", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased evasion rating (?:when|while) on full life", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "evasion_full_life", v)
        return ParsedStatLine(s, "defence", "evasion_full_life", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased stun threshold (?:when|while) on full life", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "stun_thresh_full_life", v)
        return ParsedStatLine(s, "defence", "stun_thresh_full_life", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% faster start of energy shield recharge when not on full life", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "faster_es_recharge_not_full_life", v)
        return ParsedStatLine(s, "sustain", "faster_es_recharge_not_full_life", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased evasion rating while you have energy shield", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "evasion_while_has_es", v)
        return ParsedStatLine(s, "defence", "evasion_while_has_es", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of damage taken from deflected hits recouped as life", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "deflected_recoup_life", v)
        return ParsedStatLine(s, "sustain", "deflected_recoup_life", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased attack damage while on full life", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "inc_atk_full_life", v)
        return ParsedStatLine(s, "offence", "inc_atk_full_life", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased attack damage while on low life", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "inc_atk_low_life", v)
        return ParsedStatLine(s, "offence", "inc_atk_low_life", v)

    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% increased damage if you've consumed a frenzy charge in the past 8 seconds", sl
    ):
        v = float(m.group(1))
        _add(buckets, "offence", "frenzy_dmg_8s", v)
        return ParsedStatLine(s, "offence", "frenzy_dmg_8s", v)

    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% increased skill speed if you've consumed a frenzy charge in the past 8 seconds", sl
    ):
        v = float(m.group(1))
        _add(buckets, "offence", "frenzy_speed_8s", v)
        return ParsedStatLine(s, "offence", "frenzy_speed_8s", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased warcry cooldown recovery rate", sl):
        v = float(m.group(1))
        _add(buckets, "utility", "warcry_cdr", v)
        return ParsedStatLine(s, "utility", "warcry_cdr", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased damage for each time you've warcried recently", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "dmg_per_recent_warcry", v)
        return ParsedStatLine(s, "offence", "dmg_per_recent_warcry", v)

    # --- Explicit Downsides (Mana/Life Cost Increases & Player Reductions) ---
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased mana cost of skills", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "mana_cost_inc", v)
        return ParsedStatLine(s, "downsides", "mana_cost_inc", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased life cost of skills", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "life_cost_inc", v)
        return ParsedStatLine(s, "downsides", "life_cost_inc", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced skill speed", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_skill_speed", v)
        return ParsedStatLine(s, "downsides", "reduced_skill_speed", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced attack speed", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_attack_speed", v)
        return ParsedStatLine(s, "downsides", "reduced_attack_speed", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced movement speed", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_move_speed", v)
        return ParsedStatLine(s, "downsides", "reduced_move_speed", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced critical hit chance", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_crit_chance", v)
        return ParsedStatLine(s, "downsides", "reduced_crit_chance", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced armour, evasion and energy shield", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_global_defences", v)
        return ParsedStatLine(s, "downsides", "reduced_global_defences", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced maximum mana", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_max_mana", v)
        return ParsedStatLine(s, "downsides", "reduced_max_mana", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced maximum life", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_max_life", v)
        return ParsedStatLine(s, "downsides", "reduced_max_life", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced spirit reservation efficiency of skills", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_spirit_res_eff", v)
        return ParsedStatLine(s, "downsides", "reduced_spirit_res_eff", v)

    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% reduced freeze duration on enemies", sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_freeze_dur", v)
        return ParsedStatLine(s, "downsides", "reduced_freeze_dur", v)

    # --- Clear-only On-Kill / Killed Recently ---
    if (
        "on kill" in sl
        or "if you've killed" in sl
        or "when you kill" in sl
        or "per enemy killed" in sl
        or "for each enemy killed" in sl
    ):
        v = _first_number(sl, 1.0)
        if "attack speed" in sl:
            _add(buckets, "clear", "killed_recently_as", v)
            return ParsedStatLine(s, "clear", "killed_recently_as", v)
        if "movement speed" in sl:
            _add(buckets, "clear", "killed_recently_ms", v)
            return ParsedStatLine(s, "clear", "killed_recently_ms", v)
        if "area of effect" in sl:
            _add(buckets, "clear", "killed_recently_aoe", v)
            return ParsedStatLine(s, "clear", "killed_recently_aoe", v)
        if "life" in sl and ("recover" in sl or "gain" in sl):
            _add(buckets, "clear", "life_on_kill", v)
            return ParsedStatLine(s, "clear", "life_on_kill", v)
        if "mana" in sl and ("recover" in sl or "gain" in sl):
            _add(buckets, "clear", "mana_on_kill", v)
            return ParsedStatLine(s, "clear", "mana_on_kill", v)
        if "damage" in sl:
            _add(buckets, "clear", "killed_recently_dmg", v)
            return ParsedStatLine(s, "clear", "killed_recently_dmg", v)
        _add(buckets, "clear", "on_kill_bonus", v)
        return ParsedStatLine(s, "clear", "on_kill_bonus", v)

    # --- Attributes ---
    if m := re.fullmatch(r"\+(\d+) to all attributes", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "str", v)
        _add(buckets, "attributes", "dex", v)
        _add(buckets, "attributes", "int", v)
        return ParsedStatLine(s, "attributes", "all_attributes", v)
    if m := re.fullmatch(r"\+(\d+) to strength and dexterity", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "str", v)
        _add(buckets, "attributes", "dex", v)
        return ParsedStatLine(s, "attributes", "str_dex", v)
    if m := re.fullmatch(r"\+(\d+) to dexterity and intelligence", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "dex", v)
        _add(buckets, "attributes", "int", v)
        return ParsedStatLine(s, "attributes", "dex_int", v)
    if m := re.fullmatch(r"\+(\d+) to strength and intelligence", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "str", v)
        _add(buckets, "attributes", "int", v)
        return ParsedStatLine(s, "attributes", "str_int", v)
    if m := re.fullmatch(r"\+(\d+) to strength", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "str", v)
        return ParsedStatLine(s, "attributes", "str", v)
    if m := re.fullmatch(r"\+(\d+) to dexterity", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "dex", v)
        return ParsedStatLine(s, "attributes", "dex", v)
    if m := re.fullmatch(r"\+(\d+) to intelligence", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "int", v)
        return ParsedStatLine(s, "attributes", "int", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased attributes", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "pct_attr", v)
        return ParsedStatLine(s, "attributes", "pct_attr", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased strength", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "pct_str", v)
        return ParsedStatLine(s, "attributes", "pct_str", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased dexterity", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "pct_dex", v)
        return ParsedStatLine(s, "attributes", "pct_dex", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased intelligence", sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "pct_int", v)
        return ParsedStatLine(s, "attributes", "pct_int", v)

    # --- Exact Sustain & Recovery ---
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased mana cost efficiency", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "mana_cost_eff", v)
        return ParsedStatLine(s, "sustain", "mana_cost_eff", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased cost efficiency", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "cost_efficiency", v)
        return ParsedStatLine(s, "sustain", "cost_efficiency", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased mana regeneration rate", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "mana_regen_pct", v)
        return ParsedStatLine(s, "sustain", "mana_regen_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased mana regeneration rate while in stealth", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "stealth_mana_regen", v)
        return ParsedStatLine(s, "sustain", "stealth_mana_regen", v)
    if m := re.fullmatch(r"regenerate (\d+(?:\.\d+)?)% of maximum life per second", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "life_regen_pct", v)
        return ParsedStatLine(s, "sustain", "life_regen_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased life regeneration rate", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "inc_life_regen_rate", v)
        return ParsedStatLine(s, "sustain", "inc_life_regen_rate", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased life recovery rate", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "inc_life_recovery_rate", v)
        return ParsedStatLine(s, "sustain", "inc_life_recovery_rate", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased amount of life leeched", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "inc_life_leeched", v)
        return ParsedStatLine(s, "sustain", "inc_life_leeched", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of damage taken recouped as life", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "life_recoup_pct", v)
        return ParsedStatLine(s, "sustain", "life_recoup_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of damage taken recouped as mana", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "mana_recoup_pct", v)
        return ParsedStatLine(s, "sustain", "mana_recoup_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% faster start of energy shield recharge", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "faster_es_recharge_start", v)
        return ParsedStatLine(s, "sustain", "faster_es_recharge_start", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased energy shield recharge rate", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "es_recharge_rate", v)
        return ParsedStatLine(s, "sustain", "es_recharge_rate", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased (?:life and )?mana recovery from flasks", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "flask_mana_rec_inc", v)
        return ParsedStatLine(s, "sustain", "flask_mana_rec_inc", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased life recovery from flasks", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "flask_life_rec_inc", v)
        return ParsedStatLine(s, "sustain", "flask_life_rec_inc", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% chance for flasks you use to not consume charges", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "flask_no_consume_chance", v)
        return ParsedStatLine(s, "sustain", "flask_no_consume_chance", v)

    # --- Exact Defence & Resistances ---
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% of damage is taken from mana before life", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "mom_pct", v)
        return ParsedStatLine(s, "defence", "mom_pct", v)
    if m := re.fullmatch(r"gain deflection rating equal to (\d+(?:\.\d+)?)% of evasion rating", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "ev_to_deflect", v)
        return ParsedStatLine(s, "defence", "ev_to_deflect", v)
    if m := re.fullmatch(r"\+(\d+(?:\.\d+)?)% of armour also applies to elemental damage", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "armour_to_ele", v)
        return ParsedStatLine(s, "defence", "armour_to_ele", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased evasion rating and energy shield", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "evasion_pct", v)
        _add(buckets, "defence", "es_pct", v)
        return ParsedStatLine(s, "defence", "ev_es_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased armour and evasion rating", sl):
        v = float(m.group(1))
        if profile.uses_armour:
            _add(buckets, "defence", "armour_pct", v)
        if profile.uses_evasion:
            _add(buckets, "defence", "evasion_pct", v)
        if not profile.uses_armour and not profile.uses_evasion:
            return ParsedStatLine(s, None, None, 0.0, miss_reason="armour_evasion_only")
        return ParsedStatLine(s, "defence", "ar_ev_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased armour and energy shield", sl):
        v = float(m.group(1))
        if profile.uses_armour:
            _add(buckets, "defence", "armour_pct", v)
        if profile.uses_es:
            _add(buckets, "defence", "es_pct", v)
        if not profile.uses_armour and not profile.uses_es:
            return ParsedStatLine(s, None, None, 0.0, miss_reason="armour_es_only")
        return ParsedStatLine(s, "defence", "ar_es_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased evasion rating", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "evasion_pct", v)
        return ParsedStatLine(s, "defence", "evasion_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased maximum energy shield", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "es_pct", v)
        return ParsedStatLine(s, "defence", "es_pct", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased armour", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "armour_pct", v)
        return ParsedStatLine(s, "defence", "armour_pct", v)
    if m := re.fullmatch(r"\+(\d+) to maximum life", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "life_flat", v)
        return ParsedStatLine(s, "defence", "life_flat", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased maximum life", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "life_pct", v)
        return ParsedStatLine(s, "defence", "life_pct", v)
    if m := re.fullmatch(r"\+(\d+) to maximum mana", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "mana_flat", v)
        return ParsedStatLine(s, "sustain", "mana_flat", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased maximum mana", sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "mana_pct", v)
        return ParsedStatLine(s, "sustain", "mana_pct", v)
    if m := re.fullmatch(r"\+(\d+)% to all elemental resistances", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "fire_res", v)
        _add(buckets, "defence", "cold_res", v)
        _add(buckets, "defence", "light_res", v)
        return ParsedStatLine(s, "defence", "all_ele_res", v)
    if m := re.fullmatch(r"\+(\d+)% to fire resistance", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "fire_res", v)
        return ParsedStatLine(s, "defence", "fire_res", v)
    if m := re.fullmatch(r"\+(\d+)% to cold resistance", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "cold_res", v)
        return ParsedStatLine(s, "defence", "cold_res", v)
    if m := re.fullmatch(r"\+(\d+)% to lightning resistance", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "light_res", v)
        return ParsedStatLine(s, "defence", "light_res", v)
    if m := re.fullmatch(r"\+(\d+)% to chaos resistance", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "chaos_res", v)
        return ParsedStatLine(s, "defence", "chaos_res", v)
    if m := re.fullmatch(r"\+(\d+)% to all maximum elemental resistances", sl):
        v = float(m.group(1))
        _add(buckets, "defence", "max_fire_res", v)
        _add(buckets, "defence", "max_cold_res", v)
        _add(buckets, "defence", "max_light_res", v)
        return ParsedStatLine(s, "defence", "all_max_ele_res", v)
    if m := re.fullmatch(r"\+(\d+)% to maximum (fire|cold|lightning|chaos) resistance", sl):
        v = float(m.group(1))
        k = f"max_{'light' if m.group(2) == 'lightning' else m.group(2)}_res"
        _add(buckets, "defence", k, v)
        return ParsedStatLine(s, "defence", k, v)

    # --- Exact Offence (Crit, Speed, Damage, Extra, Pen, Accuracy, Rage, Ailments, Bleed) ---
    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% increased critical hit chance(?: with (?:attacks|melee|daggers|swords|one handed(?: melee)? weapons|two handed(?: melee)? weapons))?",
        sl,
    ):
        v = float(m.group(1))
        _add(buckets, "offence", "crit_chance_inc", v)
        return ParsedStatLine(s, "offence", "crit_chance_inc", v)
    if m := re.fullmatch(
        r"(?:\+)?(\d+(?:\.\d+)?)% (?:increased|to) critical damage bonus(?: (?:with|for) (?:attacks|attack damage|melee|daggers|swords|one handed(?: melee)? weapons|two handed(?: melee)? weapons))?",
        sl,
    ):
        v = float(m.group(1))
        _add(buckets, "offence", "crit_multi", v)
        return ParsedStatLine(s, "offence", "crit_multi", v)
    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% increased attack speed(?: (?:with (?:daggers|swords|one handed(?: melee)? weapons|two handed(?: melee)? weapons|melee|attacks)|while dual wielding))?",
        sl,
    ):
        v = float(m.group(1))
        _add(buckets, "offence", "attack_speed", v)
        return ParsedStatLine(s, "offence", "attack_speed", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased skill speed", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "skill_speed", v)
        return ParsedStatLine(s, "offence", "skill_speed", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased movement speed", sl):
        v = float(m.group(1))
        _add(buckets, "utility", "move_speed", v)
        return ParsedStatLine(s, "utility", "move_speed", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased accuracy rating", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "acc_pct", v)
        return ParsedStatLine(s, "offence", "acc_pct", v)
    if m := re.fullmatch(r"\+(\d+) to accuracy rating", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "acc_flat", v)
        return ParsedStatLine(s, "offence", "acc_flat", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased physical damage", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "inc_phys", v)
        return ParsedStatLine(s, "offence", "inc_phys", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased elemental damage(?: with attacks)?", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "inc_ele", v)
        return ParsedStatLine(s, "offence", "inc_ele", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased (cold|fire|lightning|chaos) damage", sl):
        v = float(m.group(1))
        k = f"inc_{'light' if m.group(2) == 'lightning' else m.group(2)}"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% increased (?:attack |melee )?damage(?: with (?:daggers|swords|one handed(?: melee)? weapons|two handed(?: melee)? weapons)| while dual wielding)?",
        sl,
    ):
        v = float(m.group(1))
        if "dagger" in sl:
            k = "inc_dagger"
        elif "sword" in sl:
            k = "inc_sword"
        elif "two handed" in sl:
            k = "inc_2h"
        elif "melee" in sl:
            k = "inc_melee"
        else:
            k = "inc_attack"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if m := re.fullmatch(r"damage penetrates (\d+(?:\.\d+)?)% (fire|cold|lightning|elemental) resistance", sl):
        v = float(m.group(1))
        k = f"pen_{'light' if m.group(2) == 'lightning' else m.group(2)}"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if m := re.fullmatch(
        r"(?:attacks )?gain (\d+(?:\.\d+)?)% of (?:(physical) )?damage as extra (cold|fire|lightning|chaos) damage", sl
    ):
        v = float(m.group(1))
        el = "light" if m.group(3) == "lightning" else m.group(3)
        k = f"extra_phys_{el}" if m.group(2) else f"extra_{el}"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased area of effect(?: (?:for|of) attacks)?", sl):
        v = float(m.group(1))
        _add(buckets, "clear", "inc_aoe", v)
        _add(buckets, "utility", "inc_aoe", v)
        return ParsedStatLine(s, "clear", "inc_aoe", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased (?:attack )?area damage", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "inc_area", v)
        return ParsedStatLine(s, "offence", "inc_area", v)
    if m := re.fullmatch(r"gain (\d+) rage on melee hit", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "rage_on_melee_hit", v)
        return ParsedStatLine(s, "offence", "rage_on_melee_hit", v)
    if m := re.fullmatch(r"\+(\d+) to maximum rage", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "max_rage", v)
        return ParsedStatLine(s, "offence", "max_rage", v)
    if m := re.fullmatch(
        r"(\d+(?:\.\d+)?)% increased (?:freeze buildup|chance to shock|flammability magnitude|magnitude of shock you inflict|magnitude of chill you inflict|ignite magnitude|chill duration on enemies|freeze duration on enemies)",
        sl,
    ):
        v = float(m.group(1))
        _add(buckets, "offence", "ailment_scaling", v)
        return ParsedStatLine(s, "offence", "ailment_scaling", v)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)% increased (?:bleeding duration|magnitude of bleeding you inflict)", sl):
        v = float(m.group(1))
        _add(buckets, "offence", "bleed_scaling", v)
        return ParsedStatLine(s, "offence", "bleed_scaling", v)

    # 3. Structured Semantic Domain Classifier (zero silent drops on relevant smalls/notables/keystones!)
    v = _first_number(sl, 1.0)
    is_negative = bool(
        re.search(r"\breduced\b|\bless\b|\bcannot\b|\bnever\b|\bhalved\b|\bdoubled\b|\blose\b|\bno\b", sl)
        and not re.search(
            r"reduced.*(?:penalty|cost|requirement|slowing|effect of|damage taken|critical damage bonus|duration on you|ignite duration on you|chill|shock|curse|bleed|poison|delay|charges used|attribute)|"
            r"less.*(?:damage taken|damage from hits|slow|cost|penalty|delay)|"
            r"cannot be (?:blinded|stunned|light stunned|frozen|chilled|ignited|shocked|slowed|hindered|maimed|pinned|cursed|bleeding|poisoned)",
            sl,
        )
    )

    # Check keystones / binary transformative lines explicitly first
    if node_name and re.search(
        r"maximum life is 1|you have no mana|convert 100% of maximum energy shield|converts all evasion rating to armour|"
        r"accuracy rating is doubled|all damage is taken from mana before life|excess life recovery from regeneration|"
        r"life recharges instead of energy shield|bleeding you inflict is aggravated|you can wield two-handed|"
        r"chance to evade is unlucky|nightguard|no rage effect|life leech effects are not removed|"
        r"gain power charges instead of|take 50% less damage over time|energy shield does not recharge|"
        r"cannot use charms|cannot be light stunned|dodge roll cannot avoid",
        sl,
    ):
        key = re.sub(r"[^a-z0-9]+", "_", node_name.lower()).strip("_") or "keystone_effect"
        _add(buckets, "conditionals", key, 1.0)
        return ParsedStatLine(s, "conditionals", key, 1.0)

    # Route remaining relevant lines cleanly by domain semantics
    if is_negative and not re.search(r"on enemies|against enemies|enemies in your presence|enemies you", sl):
        _add(buckets, "downsides", "other_downside", v)
        return ParsedStatLine(s, "downsides", "other_downside", v)

    # Sustain keywords
    if re.search(
        r"\bleech|\bregen|\brecoup|\brecovery\b|\brecover\b|\bflask|\bmana\b|\bcost efficiency|\breduced.*cost|\bspirit\b|\breservation|\brecharge\b|\bconvert.*cost|\blife on hit|\bmana on hit",
        sl,
    ):
        _add(buckets, "sustain", "sustain_stat", v)
        return ParsedStatLine(s, "sustain", "sustain_stat", v)

    # Defence keywords
    if re.search(
        r"\barmour\b|\bevasion\b|\benergy shield\b|\bdeflect|\bmaximum life\b|\bresistance|\bthreshold\b|\bslowing potency|"
        r"\bdamage taken\b|\bphysical damage reduction\b|\bavoid|\bimmune\b|\bdebuffs? on you\b|\bblind\b|\bstealth\b|"
        r"\bcannot be |\bdodge roll|\bguard\b|\bhits against you|\bprevented\b|\bblock\b|\bchaos\b.*(?:taken|immune|res)",
        sl,
    ):
        _add(buckets, "defence", "defence_stat", v)
        return ParsedStatLine(s, "defence", "defence_stat", v)

    # Attributes
    if re.search(r"\bstrength\b|\bdexterity\b|\bintelligence\b|\battributes?\b", sl) and "requirement" not in sl:
        _add(buckets, "attributes", "attr_stat", v)
        return ParsedStatLine(s, "attributes", "attr_stat", v)

    # Utility keywords
    if re.search(
        r"\bmovement speed|\bcooldown|\bduration\b|\bpresence\b|\bcharm|\brequirement|\blight radius|\brarity of items|\bgold\b|"
        r"\bshrine|\bweapon swap|\bsprint|\bglory\b|\bshades?\b|\bdarkness\b|\bknockback|\bstrike range|\bmelee range|\barea of effect|"
        r"\baura skills?\b|\bskill slots?\b|\bthaumaturgical|\bsand disk|\bslow magnitude\b",
        sl,
    ):
        _add(buckets, "utility", "utility_stat", v)
        return ParsedStatLine(s, "utility", "utility_stat", v)

    # Shared Offence keywords
    if re.search(
        r"\bdamage\b|\bcritical\b|\battack\b|\bspeed\b|\baccuracy\b|\bpenetrat|\bexposure\b|\bailment|\bchill|\bfreeze|"
        r"\bshock|\bignite|\bflammab|\bbleed|\bimpale|\bburied blade|\brage\b|\bwarcry|\bmark|\bherald|\bbanner|\bambush|\bempower|"
        r"\barmour break|\bstun|\bculll?ing|\bcharge|\bfrenzy|\bpower\b|\bendurance|\bintimidat|\bcurse|\bhit|\bblind|"
        r"\bmaim|\bhinder|\bdouble damage|\blucky\b|\belemental\b|\bphysical\b|\bcold\b|\bfire\b|\blightning\b|\bchaos\b|"
        r"\bmelee\b|\bsword|\bdagger|\bstrike|\bimmobilis|\bblood stance\b|\bsand stance\b|\bchampion of |\bmaster of the arena|"
        r"\bsatiated\b|\bonslaught\b",
        sl,
    ):
        _add(buckets, "offence", "offence_stat", v)
        return ParsedStatLine(s, "offence", "offence_stat", v)

    # Fallback: truly unknown line (flagged in unmatched_lines for auditor visibility!)
    return ParsedStatLine(s, None, None, 0.0, miss_reason=None)


def parse_single_node(
    node_id: str,
    node: Mapping[str, object],
    profile: BuildArchetypeProfile,
) -> ParsedNodeStats:
    """Parse one `tree-1.0.0.json` node into a `ParsedNodeStats` record for `profile`."""
    kind = classify_node_kind(node)
    name = str(node.get("name", ""))
    if kind in ("empty", "jewel_socket"):
        return ParsedNodeStats(node_id=str(node_id), name=name, kind=kind, is_travel=False)

    buckets: dict[str, dict[str, float]] = {
        "boss": {},
        "clear": {},
        "offence": {},
        "defence": {},
        "sustain": {},
        "utility": {},
        "attributes": {},
        "conditionals": {},
        "downsides": {},
    }
    parsed_lines: list[ParsedStatLine] = []
    missed_lines: list[tuple[str, str]] = []
    unmatched_lines: list[str] = []

    for raw in node.get("stats", []) or ():
        for sub in str(raw).splitlines():
            cleaned = clean_stat_text(sub)
            if not cleaned:
                continue
            pl = _parse_single_stat_line(cleaned, profile, name, buckets)
            parsed_lines.append(pl)
            if pl.miss_reason is not None:
                missed_lines.append((cleaned, pl.miss_reason))
            elif pl.bucket is None:
                unmatched_lines.append(cleaned)

    # Named notable flags whose mechanical impact spans multiple lines / external systems
    nl = name.lower()
    if nl == "harness the elements" and profile.uses_any_ele_ailment:
        _add(buckets, "conditionals", "harness_elements", 1.0)
    elif nl == "celestial concoction" and profile.uses_flasks and profile.uses_mana:
        _add(buckets, "conditionals", "celestial_concoction", 1.0)
        _add(buckets, "sustain", "celestial_concoction", 1.0)
    elif nl == "direct approach":
        _add(buckets, "conditionals", "direct_approach", 1.0)
    elif nl == "calculated hunter":
        _add(buckets, "conditionals", "calculated_hunter", 1.0)
    elif nl == "price of freedom" and profile.uses_attacks:
        _add(buckets, "conditionals", "price_of_freedom", 1.0)
    elif nl == "glorious anticipation" and profile.uses_glory:
        _add(buckets, "conditionals", "glorious_anticipation", 1.0)
    elif nl == "exploit the elements" and profile.uses_any_ele_ailment:
        _add(buckets, "conditionals", "exploit_the_elements", 1.0)
    elif nl == "deafening cries" and profile.uses_warcry:
        _add(buckets, "conditionals", "deafening_cries", 1.0)
    elif nl == "the frenzied bear" and profile.uses_frenzy_charges:
        _add(buckets, "conditionals", "the_frenzied_bear", 1.0)
    elif nl == "frenetic" and profile.uses_frenzy_charges:
        _add(buckets, "conditionals", "frenetic", 1.0)
    elif nl == "killer instinct" and profile.uses_attacks:
        _add(buckets, "conditionals", "killer_instinct", 1.0)
    elif nl == "first approach":
        _add(buckets, "conditionals", "first_approach", 1.0)
    elif nl == "finish the job":
        _add(buckets, "conditionals", "finish_the_job", 1.0)
    elif nl == "dispatch foes":
        _add(buckets, "conditionals", "dispatch_foes", 1.0)
    elif nl == "finality":
        _add(buckets, "conditionals", "finality", 1.0)
    elif nl == "nurturing nature" and profile.uses_mana:
        _add(buckets, "conditionals", "nurturing_nature", 1.0)
    elif nl == "high alert" and (profile.uses_evasion or profile.uses_armour or profile.uses_es):
        _add(buckets, "conditionals", "high_alert", 1.0)
    elif nl == "chakra of breathing" and (profile.uses_evasion or profile.uses_es):
        _add(buckets, "conditionals", "chakra_of_breathing", 1.0)
    elif nl == "mending deflection" and (profile.uses_deflection or profile.uses_es):
        _add(buckets, "conditionals", "mending_deflection", 1.0)
    elif nl == "bounty hunter":
        _add(buckets, "conditionals", "bounty_hunter", 1.0)
    elif nl == "pitiless killer":
        _add(buckets, "conditionals", "pitiless_killer", 1.0)
    elif nl == "honourbound" and profile.uses_banners:
        _add(buckets, "conditionals", "honourbound", 1.0)
    elif nl == "barbaric strength":
        _add(buckets, "conditionals", "barbaric_strength", 1.0)
    elif nl == "overzealous" and (profile.uses_spells or profile.uses_mana or profile.uses_blood_magic):
        _add(buckets, "conditionals", "overzealous", 1.0)
    elif nl == "raw mana" and (profile.uses_mana or profile.uses_blood_magic):
        _add(buckets, "conditionals", "raw_mana", 1.0)
    elif nl == "lay siege" and (profile.uses_block or profile.uses_shield):
        _add(buckets, "conditionals", "lay_siege", 1.0)

    # Merge flat view for fast aggregation (downsides stored with negative sign under `downside_<k>` AND preserved)
    flat: dict[str, float] = {}
    for bname in ("boss", "clear", "offence", "defence", "sustain", "utility", "attributes", "conditionals"):
        for k, val in buckets[bname].items():
            flat[k] = flat.get(k, 0.0) + val
    for k, val in buckets["downsides"].items():
        flat[f"downside_{k}"] = flat.get(f"downside_{k}", 0.0) + val

    is_travel = kind == "travel" or ("travel_attr_choice" in buckets["attributes"])
    return ParsedNodeStats(
        node_id=str(node_id),
        name=name,
        kind=kind,
        is_travel=is_travel,
        boss=buckets["boss"],
        clear=buckets["clear"],
        offence=buckets["offence"],
        defence=buckets["defence"],
        sustain=buckets["sustain"],
        utility=buckets["utility"],
        attributes=buckets["attributes"],
        conditionals=buckets["conditionals"],
        downsides=buckets["downsides"],
        flat_stats=flat,
        parsed_lines=tuple(parsed_lines),
        missed_lines=tuple(missed_lines),
        unmatched_lines=tuple(unmatched_lines),
    )


# ===========================================================================
# 6. Cached Full-Tree Parser & Allocated Node Aggregator
# ===========================================================================


@functools.lru_cache(maxsize=32)
def parse_tree_nodes(
    profile: BuildArchetypeProfile,
    tree_path: Path = _P.TREE_JSON,
) -> dict[str, ParsedNodeStats]:
    """Parse and cache EVERY node in `data/reference/tree-1.0.0.json` for `profile`."""
    raw = load_tree_data(tree_path)
    nodes = raw["nodes"]
    return {str(nid): parse_single_node(str(nid), ndata, profile) for nid, ndata in nodes.items()}


@dataclass(frozen=True)
class AggregatedTreeStats:
    """Bucketed & flat totals aggregated across an allocated passive tree + travel choices + optional jewel deltas."""

    node_count: int
    travel_nodes: tuple[str, ...]
    boss: dict[str, float]
    clear: dict[str, float]
    offence: dict[str, float]
    defence: dict[str, float]
    sustain: dict[str, float]
    utility: dict[str, float]
    attributes: dict[str, float]
    conditionals: dict[str, float]
    downsides: dict[str, float]
    flat: dict[str, float]


def aggregate_allocated_nodes(
    alloc_nodes: Iterable[str | int],
    travel_map: Mapping[str | int, str] | None,
    profile: BuildArchetypeProfile,
    jewel_deltas: Mapping[str, float] | None = None,
    *,
    anoint_node: str | int | None = None,
    hulking_form: bool = False,
    tree_path: Path = _P.TREE_JSON,
) -> AggregatedTreeStats:
    """Aggregate parsed stats across `alloc_nodes` (+ optional `anoint_node`, `travel_map`, `jewel_deltas`).

    * `travel_map` resolves `+5 to any Attribute` travel nodes into `"str"` / `"dex"` / `"int"` (never scaled by
      `hulking_form` per `Keywords.txt:2708`).
    * `hulking_form=True` applies `1.5x` strictly to small passive nodes (non-notable, non-keystone, non-travel,
      non-ascendancy, non-anoint).
    * `jewel_deltas` (e.g. from `core.jewel_engine`) are added cleanly into `flat` (and matching bucket if present).
    """
    parsed_map = parse_tree_nodes(profile, tree_path)
    tmap = {str(k): str(v).strip().lower() for k, v in (travel_map or {}).items()}
    anoint_s = str(anoint_node) if anoint_node is not None else None

    seen: set[str] = set()
    ordered_ids: list[str] = []
    for nid in alloc_nodes:
        s = str(nid)
        if s not in seen:
            seen.add(s)
            ordered_ids.append(s)
    if anoint_s and anoint_s not in seen and anoint_s in parsed_map:
        seen.add(anoint_s)
        ordered_ids.append(anoint_s)

    buckets: dict[str, dict[str, float]] = {
        "boss": {},
        "clear": {},
        "offence": {},
        "defence": {},
        "sustain": {},
        "utility": {},
        "attributes": {},
        "conditionals": {},
        "downsides": {},
    }
    travel_list: list[str] = []

    for nid in ordered_ids:
        pn = parsed_map.get(nid)
        if pn is None:
            continue
        if pn.is_travel:
            travel_list.append(nid)
            choice = tmap.get(nid)
            val = pn.attributes.get("travel_attr_choice", 5.0)
            if choice in ("str", "dex", "int"):
                buckets["attributes"][choice] = buckets["attributes"].get(choice, 0.0) + val
            else:
                buckets["attributes"]["travel_attr_choice"] = buckets["attributes"].get("travel_attr_choice", 0.0) + val
            continue

        sm = 1.5 if (hulking_form and pn.kind == "small" and nid != anoint_s) else 1.0
        for bname in ("boss", "clear", "offence", "defence", "sustain", "utility", "attributes", "downsides"):
            src = getattr(pn, bname)
            dst = buckets[bname]
            for k, v in src.items():
                if bname == "attributes" and k in ("str", "dex", "int"):
                    dst[k] = dst.get(k, 0.0) + float(math.floor(v * sm))
                else:
                    dst[k] = dst.get(k, 0.0) + v * sm
        for k, v in pn.conditionals.items():
            buckets["conditionals"][k] = max(buckets["conditionals"].get(k, 0.0), v)

    flat: dict[str, float] = {}
    for bname in ("boss", "clear", "offence", "defence", "sustain", "utility", "attributes", "conditionals"):
        for k, v in buckets[bname].items():
            flat[k] = flat.get(k, 0.0) + v
    for k, v in buckets["downsides"].items():
        flat[f"downside_{k}"] = flat.get(f"downside_{k}", 0.0) + v

    if jewel_deltas:
        for k, v in jewel_deltas.items():
            fv = float(v)
            if fv == 0.0:
                continue
            flat[k] = flat.get(k, 0.0) + fv
            if k in ("str", "dex", "int", "pct_str", "pct_dex", "pct_int", "pct_attr"):
                buckets["attributes"][k] = buckets["attributes"].get(k, 0.0) + fv

    return AggregatedTreeStats(
        node_count=len(ordered_ids),
        travel_nodes=tuple(travel_list),
        boss=buckets["boss"],
        clear=buckets["clear"],
        offence=buckets["offence"],
        defence=buckets["defence"],
        sustain=buckets["sustain"],
        utility=buckets["utility"],
        attributes=buckets["attributes"],
        conditionals=buckets["conditionals"],
        downsides=buckets["downsides"],
        flat=flat,
    )
