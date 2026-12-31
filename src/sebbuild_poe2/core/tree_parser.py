"""
Canonical PoE2 1.0 Passive Tree Stat Parser (`data/reference/tree-1.0.0.json`).

Single cached parser covering EVERY passive node in `tree-1.0.0.json` (small passives, `+5` attribute travel nodes,
notables, keystones, jewel sockets, and ascendancy nodes) parameterized by a declarative `BuildArchetypeProfile`.

Design guarantees:
  1. Smart multi-line stat normalization: wrapped lowercase continuations (e.g. `Celestial Concoction`, `Explosive
     Impact`, `Crystalline Resistance`) are rejoined into a single clause while distinct multi-clause keystone lines
     (e.g. `Trusted Kinship`, `Blood Magic`, `Giant's Blood`) are split cleanly.
  2. Strict recipient & polarity classification BEFORE archetype filtering:
       - Defensive self-protection lines (`Immune to Poison`, `reduced Magnitude of Ignite on you`, `Deflected Hits
         cannot inflict ... on you`, `reduced additional Life Loss from Corrupted Blood`) are ALWAYS positive defence
         stats and NEVER falsely excluded as offensive ailment misses or mis-signed as downsides.
       - Enemy-weakening lines (`Enemies Blinded by you have reduced Critical Hit Chance`, `Your Hits cannot be Evaded
         by Heavy Stunned Enemies`) are ALWAYS positive.
       - Player-affecting downsides on minion/companion keystones (`Trusted Kinship` 20% less Reservation Efficiency of
         non-Companion Skills, `Necromantic Talisman` amulet bonuses applied to Minions instead of you, `Lord of the
         Wilds` 50% less Spirit) are tracked as player downsides rather than dropped.
       - Multi-resource lines (`Glazed Flesh`: Life, Mana and Energy Shield recoup) and layer-granting gear-conversion
         notables (`Heavy Armour`, `Leather Bound Gauntlets`) are retained whenever any granted component applies.
  3. Zero generic catch-all fallback keys (`*_stat`): EVERY relevant stat line resolves to a concrete semantic stat
     key in exactly ONE canonical bucket (zero double-counting across Bossing/Clearing/Utility/Offence!). Any line
     that is neither a verified architectural miss nor matched by a semantic rule is recorded in `unparsed_lines` so
     `tree_audit.audit_tree_zero_value` fails loudly.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import MappingProxyType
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

    # Core combat tags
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
    uses_remnants: bool = False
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
    uses_detonators: bool = False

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

    def __hash__(self) -> int:
        cached = self.__dict__.get("_cached_hash")
        if cached is not None:
            return cached
        h = hash(tuple(self.__dict__[k] for k in _PROFILE_HASH_FIELDS))
        object.__setattr__(self, "_cached_hash", h)
        return h


_PROFILE_HASH_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(BuildArchetypeProfile))


#: Canonical reference profile for Invoker Dual-Wield Dagger builds.
#: Physical/Cold/Fire/Light/Chaos melee strikes naturally build Stun as well as elemental ailments.
INVOKER_DAGGER_PROFILE: BuildArchetypeProfile = BuildArchetypeProfile(
    name="invoker_dagger",
    weapon_types=frozenset({"dagger", "one_handed", "dual_wield", "melee", "martial"}),
    damage_types=frozenset({"phys", "cold", "fire", "light", "chaos"}),
    uses_attacks=True,
    uses_spells=False,
    uses_minions=False,
    uses_totems=False,
    uses_projectiles=True,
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
    uses_impale=True,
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
    uses_wither=True,
    uses_crit=True,
    uses_deflection=True,
    uses_leech=True,
    uses_regen=True,
    uses_recoup=True,
    uses_spirit=True,
    uses_mana=True,
    uses_stun=True,
    uses_weapon_swap=False,
    uses_damage_over_time=True,  # Ignite & Decay
    uses_remnants=True,  # Mana Remnants & Flames of Chayula
    uses_archon=True,  # Archon of Chayula
    uses_decay=True,  # Herald of Chayula Decay
)

#: Canonical reference profile for Master at Arms Two-Handed Sword builds.
#: Deals Phys + Fire (Infernal Cry / Burning Strikes) + Extra Ele/Chaos -> Ignite & Bleed & Stun active.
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
    uses_ignite=True,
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
    uses_evasion=True,  # Hinekora's Sight flat EV + Master at Arms Armour & Evasion ascendancy nodes (1276, 45394)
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
    uses_deflection=True,  # Hinekora's Sight flat EV + Deflection layer
    uses_leech=True,
    uses_regen=True,
    uses_recoup=True,
    uses_spirit=True,
    uses_mana=False,  # Blood Magic in Mid/Late/Chase
    uses_stun=True,
    uses_weapon_swap=True,
    uses_damage_over_time=True,  # Bleeding & Ignite DoT
    uses_sand_blood_stance=True,
)


# ===========================================================================
# 2. Text cleaning, Multi-line Clause Normalization & Node Classification
# ===========================================================================

_BRACKET_PIPE_RE = re.compile(r"\[[^|\]]+\|([^\]]+)\]")
_BRACKET_PLAIN_RE = re.compile(r"\[([^\]]+)\]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WRAPPED_CONT_RE = re.compile(r"\n+(?=[a-z])")
_TRAILING_CONT_RE = re.compile(
    r"(?:\b(?:up to|more|less|increased|reduced|by|of|to|for|with|per|than|as|at|in|on|from|into|and|or)|,)\s*$",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")

# Precompiled inline regex patterns (Wave 15 lossless optimization)
_RE_001_BMINIONS_B_BREVIVE_B_BOFFERINGS_B_BS = re.compile(
    r"\bminions?\b|\brevive\b|\bofferings?\b|\bskeletal\b|\bzombies?\b|\bspectres?\b|\bpuppet master\b|\bcommand skill"
)
_RE_002_BCOMPANIONS_B_BTAMED_B = re.compile(r"\bcompanions?\b|\btamed\b")
_RE_003_BALLIES_B_BALLY_B_BPARTY_B = re.compile(r"\ballies\b|\bally\b|\bparty\b")
_RE_004_BTOTEMS_B_BBALLISTA = re.compile(r"\btotems?\b|\bballista")
_RE_005_BTRAPS_B_BHAZARDS_B_BMINES_B = re.compile(r"\btraps?\b|\bhazards?\b|\bmines?\b")
_RE_006_BGRENADES_B = re.compile(r"\bgrenades?\b")
_RE_007_BFRAGMENTS_B = re.compile(r"\bfragments?\b")
_RE_008_BDETONATORS_B = re.compile(r"\bdetonators?\b")
_RE_009_BSTAGS_B = re.compile(r"\bstags?\b")
_RE_010_BCORPSES_B = re.compile(r"\bcorpses?\b")
_RE_011_BARCHON_B = re.compile(r"\barchon\b")
_RE_012_BDECAY_B = re.compile(r"\bdecay\b")
_RE_013_BSHAPESHIFT_BBEAR_FORM_BWOLF_FORM_BW = re.compile(
    r"\bshapeshift|\bbear form|\bwolf form|\bwyvern|\bplant\b|\bplants\b|\bfissure"
)
_RE_014_D_INCREASED_CAST_SPEED_B = re.compile(r"^\d+% increased cast speed\b")
_RE_015_BSPELL_S_B_BCAST_SPEED_B_BCASTING_B = re.compile(
    r"\bspell(?:s)?\b|\bcast speed\b|\bcasting\b|\binvocat|\binfusion|"
    r"\bchannelled spell|\borb skills?\b|\bsealed skills?\b|\bseal gain\b|\bice crystal\b"
)
_RE_016_BINVOCAT = re.compile(r"\binvocat")
_RE_017_BINFUSION = re.compile(r"\binfusion")
_RE_018_BREMNANTS_B = re.compile(r"\bremnants?\b")
_RE_019_BMETA_SKILLS_B_BTRIGGER_ED_A_SKILLS = re.compile(
    r"\bmeta skills?\b|\btrigger(?:ed)? (?:a )?skills?\b|\btrigger(?:ed)? spells?\b|\benergy gained\b|\bgain \d+% increased energy\b"
)
_RE_020_BCURSES_B_BCURSED_B_BHEX_ES_B_BDOOM = re.compile(r"\bcurses?\b|\bcursed\b|\bhex(?:es)?\b|\bdoom\b")
_RE_021_BQUIVERS_B = re.compile(r"\bquivers?\b")
_RE_022_ENERGY_BSHIELDS_B_BBUCKLERS_B_BRAISE = re.compile(
    r"(?<!energy )\bshields?\b|\bbucklers?\b|\braise shield\b|\bshield wall\b"
)
_RE_023_EQUIPPED_FOCUS_BFROM_FOCUS_B_BWITH_A = re.compile(r"equipped focus|\bfrom focus\b|\bwith a focus\b")
_RE_024_BPARRY_BPARRIED_B = re.compile(r"\bparry|\bparried\b")
_RE_025_BBLOCK_ING_ED_B = re.compile(r"\bblock(?:ing|ed)?\b")
_RE_026_BPROJECTILES_B_BPIERCE_BFORK_BRETURN = re.compile(
    r"\bprojectiles?\b|\bpierce|\bfork|\breturn(?:ing)?\b|\bsplit\b"
)
_RE_027_MELEE_AND_PROJECTILE_PROJECTILE_AND = re.compile(r"melee.*and.*projectile|projectile.*and.*melee")
_RE_028_BCHAIN_S_ING_B = re.compile(r"\bchain(?:s|ing)?\b")
_RE_029_BSLAMS_B_BAFTERSHOCKS_B_BJAGGED_GROU = re.compile(r"\bslams?\b|\baftershocks?\b|\bjagged ground\b|\bshockwave")
_RE_030_BWARCR_Y_IES_IED_B = re.compile(r"\bwarcr(?:y|ies|ied)\b")
_RE_031_BBANNERS_B_BVALOUR_B = re.compile(r"\bbanners?\b|\bvalour\b")
_RE_032_BMARKS_B_BMARKED_B = re.compile(r"\bmarks?\b|\bmarked\b")
_RE_033_BHERALDS_B = re.compile(r"\bheralds?\b")
_RE_034_BRAGE_B = re.compile(r"\brage\b")
_RE_035_BBLEED_ING_S_B_BBLOOD_LOSS_B_BAGGRAV = re.compile(r"\bbleed(?:ing|s)?\b|\bblood loss\b|\baggravat")
_RE_036_BIMPALE_BBURIED_BLADE = re.compile(r"\bimpale|\bburied blade")
_RE_037_BBLOOD_STANCE_B_BSAND_STANCE_B_BCHAM = re.compile(
    r"\bblood stance\b|\bsand stance\b|\bchampion of sarn\b|\bchampion of theopolis\b|\bmaster of the arena\b|"
    r"\bsand disks?\b|\bblood ground\b|\bsatiated\b|\breadied\b|\bready stance\b"
)
_RE_038_BPOISON_ED_S_ING_B = re.compile(r"\bpoison(?:ed|s|ing)?\b")
_RE_039_BELECTROCUT = re.compile(r"\belectrocut")
_RE_040_BWITHER_ED_ING_B = re.compile(r"\bwither(?:ed|ing)?\b")
_RE_041_BFREEZE_BFROZEN_B_BCHILL_ED_ING_B_BS = re.compile(r"\bfreeze|\bfrozen\b|\bchill(?:ed|ing)?\b|\bshatter")
_RE_042_BSHOCK_ED_ING_S_B = re.compile(r"\bshock(?:ed|ing|s)?\b")
_RE_043_BIGNITE_BFLAMMABIL_BBURNING_B_BINCIN = re.compile(r"\bignite|\bflammabil|\bburning\b|\bincinerat")
_RE_044_BAILMENTS_B = re.compile(r"\bailments?\b")
_RE_045_BELEMENTAL_AILMENTS_B = re.compile(r"\belemental ailments?\b")
_RE_046_BIMMOBILIS = re.compile(r"\bimmobilis")
_RE_047_BAURA_SKILLS_B = re.compile(r"\baura skills?\b")
_RE_048_BSHADES_B = re.compile(r"\bshades?\b")
_RE_049_BSTEALTH_B_BSURPRISE_BSURPRISED_B = re.compile(r"\bstealth\b|\bsurprise|\bsurprised\b")
_RE_050_BAMBUSH = re.compile(r"\bambush")
_RE_051_BDARKNESS_B_BNIGHTGUARD_B = re.compile(r"\bdarkness\b|\bnightguard\b")
_RE_052_BGLORY_B = re.compile(r"\bglory\b")
_RE_053_BEMPOWERED_B_BEXERTED_B = re.compile(r"\bempowered\b|\bexerted\b")
_RE_054_BARMOUR_BREAK_BBREAK_D_BFULLY_BROKEN = re.compile(
    r"\barmour break|\bbreak \d+%|\bfully broken armour|\bbroken armour"
)
_RE_055_BCHANNELL = re.compile(r"\bchannell")
_RE_056_BTHORNS_B = re.compile(r"\bthorns\b")
_RE_057_BPIN_B_BPINNED_B_BPINNING_B = re.compile(r"\bpin\b|\bpinned\b|\bpinning\b")
_RE_058_BDAZE_BDAZED_B = re.compile(r"\bdaze|\bdazed\b")
_RE_059_BSTUN_BUILDUP_B_BHEAVY_STUN_BSTUNNED = re.compile(
    r"\bstun buildup\b|\bheavy stun|\bstunned enemies\b|\bstun duration\b|\bcrushing blow"
)
_RE_060_BWEAPON_SWAP_B_BSWAPPING_WEAPONS_B_B = re.compile(r"\bweapon swap\b|\bswapping weapons\b|\brecently swapped\b")
_RE_061_BCHARGES_B = re.compile(r"\bcharges?\b")
_RE_062_GAIN_ARMOUR_EQUAL_TO_D_TO_ARMOUR_EVA = re.compile(
    r"^gain armour equal to|^\+\d+ to (?:armour|evasion rating|evasion|maximum energy shield) per "
)
_RE_063_BARMOUR_B = re.compile(r"\barmour\b")
_RE_064_BEVASION_B_BDEFLECT = re.compile(r"\bevasion\b|\bdeflect")
_RE_065_ARMOUR_AND_EVASION_EVASION_AND_ENERG = re.compile(
    r"armour and evasion|evasion and energy shield|armour, evasion"
)
_RE_066_BENERGY_SHIELD_B = re.compile(r"\benergy shield\b")
_RE_067_LIFE_MANA_LIFE_AND_MANA_MANA_AND_LIF = re.compile(
    r"life,? mana|life and mana|mana and life|maximum life|as life\b"
)
_RE_068_BMANA_B = re.compile(r"\bmana\b")
_RE_069_BMANA_FLASK_BMANA_RECOVERY_FROM_FLAS = re.compile(
    r"\bmana flask|\bmana recovery from flasks|\bmana leech|\bas mana\b"
)
_RE_070_BMANA_COST_EFFICIENCY_B = re.compile(r"\bmana cost efficiency\b")
_RE_071_BDAMAGE_OVER_TIME_B_BDAMAGING_AILMEN = re.compile(r"\bdamage over time\b|\bdamaging ailments?\b")
_RE_072_BCHAOS_DAMAGE_B = re.compile(r"\bchaos damage\b")
_RE_073_BCOLD_DAMAGE_B = re.compile(r"\bcold damage\b")
_RE_074_BFIRE_DAMAGE_B = re.compile(r"\bfire damage\b")
_RE_075_BLIGHTNING_DAMAGE_B = re.compile(r"\blightning damage\b")
_RE_076_BPHYSICAL_DAMAGE_B = re.compile(r"\bphysical damage\b")
_RE_077_BFLASKS_B = re.compile(r"\bflasks?\b")
_RE_078_BCHARMS_B = re.compile(r"\bcharms?\b")
_RE_079_D_TO_ANY_ATTRIBUTE = re.compile(r"\+(\d+) to any attribute")
_RE_080_D_D_LESS_RESERVATION_EFFICIENCY_OF_N = re.compile(
    r"(\d+(?:\.\d+)?)% less reservation efficiency of non-(?:companion|minion) skills"
)
_RE_081_D_D_LESS_SPIRIT = re.compile(r"(\d+(?:\.\d+)?)% less spirit")
_RE_082_D_D_REDUCED_SPIRIT = re.compile(r"(\d+(?:\.\d+)?)% reduced spirit")
_RE_083_PER_1_MAXIMUM_ITEM_ENERGY_SHIELD_ON = re.compile(r"per 1 (?:maximum|item) energy shield on equipped helmet")
_RE_084_GAIN_ARMOUR_EQUAL_TO_D_D_OF_TOTAL_ST = re.compile(
    r"gain armour equal to (\d+(?:\.\d+)?)% of total strength requirements"
)
_RE_085_D_D_TO_EVASION_RATING_PER_D_ITEM_ARM = re.compile(
    r"\+(\d+(?:\.\d+)?) to evasion rating per (\d+) item armour on equipped gloves"
)
_RE_086_D_D_TO_ARMOUR_PER_D_ITEM_ENERGY_SHIE = re.compile(
    r"\+(\d+(?:\.\d+)?) to armour per (\d+) item energy shield on equipped boots"
)
_RE_087_D_D_TO_MAXIMUM_ENERGY_SHIELD_PER_D_I = re.compile(
    r"\+(\d+(?:\.\d+)?) to maximum energy shield per (\d+) item armour on equipped helmet"
)
_RE_088_D_D_TO_MAXIMUM_RUNIC_WARD_PER_D_ARMO = re.compile(
    r"\+(\d+(?:\.\d+)?) to maximum runic ward per (\d+) armour and evasion on equipped body armour"
)
_RE_089_D_D_TO_MAXIMUM_RUNIC_WARD_PER_D_ENER = re.compile(
    r"\+(\d+(?:\.\d+)?) to maximum runic ward per (\d+) energy shield on equipped body armour"
)
_RE_090_D_D_TO_SPIRIT_FOR_EVERY_D_ITEM_ENERG = re.compile(
    r"\+(\d+(?:\.\d+)?) to spirit for every (\d+) item energy shield on equipped body armour"
)
_RE_091_D_D_TO_SPIRIT_FOR_EVERY_D_EVASION_RA = re.compile(
    r"\+(\d+(?:\.\d+)?) to spirit for every (\d+) evasion rating on equipped body armour"
)
_RE_092_D_D_TO_MAXIMUM_SPIRIT_PER_D_MAXIMUM = re.compile(r"\+(\d+(?:\.\d+)?) to maximum spirit per (\d+) maximum life")
_RE_093_D_D_TO_SPIRIT_FOR_EACH_OF_YOUR_EMPTY = re.compile(
    r"\+(\d+(?:\.\d+)?) to spirit for each of your empty charm slots"
)
_RE_094_D_D_INCREASED_CRITICAL_DAMAGE_BONUS = re.compile(
    r"(\d+(?:\.\d+)?)% increased critical damage bonus against unique enemies"
)
_RE_095_D_D_INCREASED_DAMAGE_WITH_HITS_AGAIN = re.compile(
    r"(\d+(?:\.\d+)?)% increased damage with hits against rare (?:and|or) unique enemies"
)
_RE_096_D_D_INCREASED_CHANCE_TO_INFLICT_AILM = re.compile(
    r"(\d+(?:\.\d+)?)% increased chance to inflict ailments against rare (?:and|or) unique enemies"
)
_RE_097_SKILLS_GAIN_D_GLORY_EVERY_D_SECONDS = re.compile(
    r"skills gain (\d+) glory every (\d+) seconds for each rare or unique monster in your presence"
)
_RE_098_D_D_INCREASED_CULLING_STRIKE_THRESHO = re.compile(
    r"(\d+(?:\.\d+)?)% increased culling strike threshold against rare (?:and|or) unique enemies"
)
_RE_099_D_D_INCREASED_DAMAGE_WITH_HITS_AGAIN = re.compile(
    r"(\d+(?:\.\d+)?)% increased damage with hits against enemies that are on low life"
)
_RE_100_D_D_INCREASED_CRITICAL_DAMAGE_BONUS = re.compile(
    r"(\d+(?:\.\d+)?)% increased critical damage bonus against enemies that are on low life"
)
_RE_101_D_D_INCREASED_CRITICAL_DAMAGE_BONUS = re.compile(
    r"(\d+(?:\.\d+)?)% increased critical damage bonus against high alert enemies"
)
_RE_102_OPENING_BLOWS_DEAL_D_D_INCREASED_DAM = re.compile(r"opening blows deal (\d+(?:\.\d+)?)% increased damage")
_RE_103_PER_ENEMY_KILLED_RECENTLY_S_UP_TO_A = re.compile(
    r"per enemy killed recently,\s*up to (?:a maximum of )?(\d+(?:\.\d+)?)%"
)
_RE_104_D_D_INCREASED_CULLING_STRIKE_THRESHO = re.compile(r"(\d+(?:\.\d+)?)% increased culling strike threshold")
_RE_105_BIMMUNE_TO_POISON_B = re.compile(r"\bimmune to poison\b")
_RE_106_BIMMUNE_TO_BLEEDING_B_BUNAFFECTED_BY = re.compile(r"\bimmune to bleeding\b|\bunaffected by bleeding\b")
_RE_107_BIMMUNE_TO_HINDER_B = re.compile(r"\bimmune to hinder\b")
_RE_108_BIMMUNE_TO_MAIM_B = re.compile(r"\bimmune to maim\b")
_RE_109_BIMMUNE_TO_EXPOSURE_B = re.compile(r"\bimmune to exposure\b")
_RE_110_BREMOVE_IGNITE_CHILL_SHOCK_BLEEDING = re.compile(
    r"\bremove (?:ignite|chill|shock|bleeding|poison|a curse|corrupted blood|all damaging ailments)\b"
)
_RE_111_D_D_CHANCE_FOR_DAMAGE_OF_ENEMIES_HIT = re.compile(
    r"(\d+(?:\.\d+)?)% chance for damage of enemies hitting you to be unlucky"
)
_RE_112_TAKE_D_D_PHYSICAL_DAMAGE_FROM_HITS = re.compile(r"take -(\d+(?:\.\d+)?) physical damage from hits")
_RE_113_HITS_TAKEN_WHILE_SPRINTING_ONLY_CAUS = re.compile(
    r"hits taken while sprinting only cause (\d+(?:\.\d+)?)% heavy stun buildup"
)
_RE_114_BCANNOT_BE_BLINDED_STUNNED_LIGHT_STU = re.compile(
    r"\bcannot be (?:blinded|stunned|light stunned|heavy stunned|frozen|chilled|ignited|shocked|slowed|hindered|maimed|pinned|cursed|bleeding|poisoned|electrocuted|dazed)\b"
)
_RE_115_BMINIONS_B = re.compile(r"\bminions?\b")
_RE_116_ENEMIES_HAVE_D_D_REDUCED_D_D_REDUCED = re.compile(
    r"enemies .*have (\d+(?:\.\d+)?)% reduced|(\d+(?:\.\d+)?)% reduced critical (?:hit chance|damage bonus).*against you|hits against you have (\d+(?:\.\d+)?)% reduced"
)
_RE_117_REDUCED_CRITICAL_HIT_CHANCE_DAMAGE_B = re.compile(r"reduced critical (?:hit chance|damage bonus)")
_RE_118_REDUCED_MAGNITUDE_EFFECT_DURATION_OF = re.compile(
    r"reduced (?:magnitude|effect|duration) of (?:ignite|chill|shock|curses?|ailments?|bleeding|poison|debuffs?|slowing)|"
    r"reduced (?:freeze|ignite|chill|shock|bleeding|poison|ailments?) duration on you"
)
_RE_119_TAKE_D_D_LESS_REDUCED_DAMAGE_D_D_RED = re.compile(
    r"take (\d+(?:\.\d+)?)% (?:less|reduced) damage|(\d+(?:\.\d+)?)% reduced .*damage taken|(\d+(?:\.\d+)?)% additional physical damage reduction|(\d+(?:\.\d+)?)% of .*damage.*taken as"
)
_RE_120_TAKE_D_D_MORE_INCREASED_DAMAGE_HITS = re.compile(
    r"take (\d+(?:\.\d+)?)% (?:more|increased) damage|hits against you have (\d+(?:\.\d+)?)% more critical"
)
_RE_121_D_D_MORE_MANA_COST_OF_SKILLS = re.compile(r"(\d+(?:\.\d+)?)% more mana cost of skills")
_RE_122_D_D_INCREASED_MANA_COST_OF_SKILLS = re.compile(r"(\d+(?:\.\d+)?)% increased mana cost of skills")
_RE_123_D_D_INCREASED_LIFE_COST_OF_SKILLS = re.compile(r"(\d+(?:\.\d+)?)% increased life cost of skills")
_RE_124_D_D_REDUCED_LESS_SKILL_SPEED_ATTACK = re.compile(
    r"(\d+(?:\.\d+)?)% (reduced|less) (skill speed|attack speed|movement speed|critical hit chance|critical damage bonus|accuracy rating|damage|area of effect|skill effect duration|presence area of effect|freeze duration on enemies|maximum life|maximum mana|maximum energy shield|energy shield recharge rate|armour, evasion and energy shield|armour and evasion rating|armour|evasion rating|life regeneration rate|mana regeneration rate|life recovery from flasks|mana recovery rate|spirit reservation efficiency of skills|attributes|bleeding duration|ignite duration|sand disk travel distance|magnitude of shock you inflict|magnitude of chill you inflict|magnitude of poison you inflict)"
)
_RE_125_A_Z0_9 = re.compile(r"[^a-z0-9]+")
_RE_126_D_D_TO_FIRE_COLD_LIGHTNING_CHAOS_ALL = re.compile(
    r"^-(\d+(?:\.\d+)?)% to (fire|cold|lightning|chaos|all elemental) resistances?"
)
_RE_127_D_D_TO_AMOUNT_OF_DAMAGE_PREVENTED_BY = re.compile(
    r"^-(\d+(?:\.\d+)?)% to amount of damage prevented by deflection"
)
_RE_128_LOSE_D_D_DEFILER = re.compile(r"lose (\d+(?:\.\d+)?) defiler")
_RE_129_LEECH_LIFE_MANA_D_D_LESS_QUICKLY = re.compile(r"leech (life|mana) (\d+(?:\.\d+)?)% less quickly")
_RE_130_LEECH_LIFE_MANA_D_D_SLOWER = re.compile(r"leech (life|mana) (\d+(?:\.\d+)?)% slower")
_RE_131_D_D_FASTER_START_OF_INHERENT_RAGE_LO = re.compile(
    r"(\d+(?:\.\d+)?)% faster start of inherent rage loss|lose (\d+(?:\.\d+)?)% of"
)
_RE_132_D_TO_LEVEL_OF_ALL_COLD_FIRE_LIGHTNIN = re.compile(
    r"\+(\d+) to level of all (cold|fire|lightning|chaos|physical|melee|attack|minion|totem|trap) skills"
)
_RE_133_D_TO_LEVEL_OF_ALL_SKILLS = re.compile(r"\+(\d+) to level of all .+ skills")
_RE_134_D_D_TO_QUALITY_OF_ALL_SKILLS = re.compile(r"\+(\d+(?:\.\d+)?)% to quality of all skills")
_RE_135_D_D_LIFE_PER_D_STRENGTH_DEXTERITY_IN = re.compile(
    r"\+(\d+(?:\.\d+)?) life per (\d+) (strength|dexterity|intelligence)"
)
_RE_136_D_TO_ALL_ATTRIBUTES = re.compile(r"\+(\d+) to all attributes")
_RE_137_D_TO_STRENGTH_AND_DEXTERITY = re.compile(r"\+(\d+) to strength and dexterity")
_RE_138_D_TO_DEXTERITY_AND_INTELLIGENCE = re.compile(r"\+(\d+) to dexterity and intelligence")
_RE_139_D_TO_STRENGTH_AND_INTELLIGENCE = re.compile(r"\+(\d+) to strength and intelligence")
_RE_140_D_TO_STRENGTH_DEXTERITY_INTELLIGENCE = re.compile(r"\+(\d+) to (strength|dexterity|intelligence)")
_RE_141_D_D_INCREASED_ATTRIBUTES_STRENGTH_DE = re.compile(
    r"(\d+(?:\.\d+)?)% increased (attributes|strength|dexterity|intelligence)\b"
)
_RE_142_BWHILE_IGNITED_BLEEDING_SHOCKED_CHIL = re.compile(
    r"\bwhile (ignited|bleeding|shocked|chilled|frozen|poisoned)\b"
)
_RE_143_PER_D_RED_GREEN_BLUE_SUPPORT_GEMS_SO = re.compile(r"per (\d+) (red|green|blue) support gems socketed")
_RE_144_D_D_OF_SKILL_MANA_COSTS_CONVERTED_TO = re.compile(
    r"(\d+(?:\.\d+)?)% of skill mana costs converted to life costs"
)
_RE_145_B_REDUCED_LESS_B = re.compile(r"\b(?:reduced|less)\b")
_RE_146_GRANT_GUARD_FOR_D_D_SECONDS_EQUAL_TO = re.compile(
    r"grant guard for \d+(?:\.\d+)? seconds equal to (\d+(?:\.\d+)?)% of the life recovery"
)
_RE_147_USING_A_MANA_FLASK_GRANTS_GUARD_EQUA = re.compile(
    r"using a mana flask grants guard equal to (\d+(?:\.\d+)?)% of flask's recovery amount"
)
_RE_148_D_D_SECONDS_TO_BASE_CURRENT_ENERGY_S = re.compile(
    r"-(\d+(?:\.\d+)?) seconds? to (?:base |current )?energy shield recharge delay"
)
_RE_149_B_REDUCED_LESS_ENEMIES_B = re.compile(r"\b(?:reduced|less|enemies)\b")
_RE_150_D_D_TO_MAXIMUM_MANA_PER_D_D_MAXIMUM = re.compile(
    r"\+(\d+(?:\.\d+)?) to maximum mana per (\d+(?:\.\d+)?) maximum life"
)
_RE_151_D_D_TO_MAXIMUM_ENERGY_SHIELD_PER_D_D = re.compile(
    r"\+(\d+(?:\.\d+)?) to maximum energy shield per (\d+(?:\.\d+)?) maximum life"
)
_RE_152_B_SHADES_MINIONS_ALLIES_ALLY_COMPANI = re.compile(
    r"\b(?:shades?|minions?|offerings?|allies|ally|companions?|totems?|enemies|their)\b"
)
_RE_153_GAIN_D_D_OF_EVASION_RATING_AS_EXTRA = re.compile(r"gain (\d+(?:\.\d+)?)% of evasion rating as extra armour")
_RE_154_D_D_OF_EVASION_RATING_ALSO_GRANTS_EL = re.compile(
    r"(\d+(?:\.\d+)?)% of evasion rating also grants elemental damage reduction"
)
_RE_155_D_D_CHANCE_TO_DEFEND_WITH_D_D_OF_ARM = re.compile(
    r"(\d+(?:\.\d+)?)% chance to defend with (\d+(?:\.\d+)?)% of armour"
)
_RE_156_DEFEND_WITH_D_D_OF_ARMOUR = re.compile(r"defend with (\d+(?:\.\d+)?)% of armour")
_RE_157_D_D_INCREASED_EVASION_RATING_PER_D_I = re.compile(
    r"(\d+(?:\.\d+)?)% increased evasion rating per (\d+) intelligence"
)
_RE_158_FROM_EQUIPPED_BODY_ARMOUR_HELMET_GLO = re.compile(
    r"from equipped (body armour|helmet|gloves|boots|shield|focus)"
)
_RE_159_WITH_LIGHTNING_COLD_FIRE_CHAOS_ELEME = re.compile(r"with (lightning|cold|fire|chaos|elemental) skills")
_RE_160_OF_PHYSICAL_ELEMENTAL_COLD_FIRE_LIGH = re.compile(
    r"of (?:(physical|elemental|cold|fire|lightning|chaos) )?damage as extra (physical|cold|fire|lightning|chaos) damage"
)
_RE_161_WHILE_ON_SHOCKED_CHILLED_IGNITED_GRO = re.compile(r"while on (shocked|chilled|ignited) ground")
_RE_162_BREAK_D_INCREASED_ARMOUR_BROKEN_ARMO = re.compile(r"break \d+% increased armour|broken armour")
_RE_163_EVERY_D_RAGE_ALSO_GRANTS_D_D_INCREAS = re.compile(
    r"every (\d+) rage also grants (\d+(?:\.\d+)?)% increased physical damage"
)
_RE_164_EVERY_RAGE_ALSO_GRANTS_D_D_INCREASED = re.compile(
    r"every rage also grants (\d+(?:\.\d+)?)% increased fire damage"
)
_RE_DELAYED_HIT_DMG_PCT = re.compile(r"take damage equal to\s+(\d+(?:\.\d+)?)%")
_RE_ON_YOU_WORD = re.compile(r"\bon you\b")
_RE_GAIN_CRIT_CHANCE_INC = re.compile(r"gain\s+(\d+(?:\.\d+)?)%\s+increased\s+critical\s+hit\s+chance")
_RE_EVERY_RAGE_MORE_SPELL_DMG = re.compile(r"every (\d+(?:\.\d+)?) rage also grants (\d+(?:\.\d+)?)% more spell damage")
_RE_165_D_D_TO_MAXIMUM_RAGE = re.compile(r"\+\d+(?:\.\d+)? (?:to )?maximum rage")
_RE_166_ENEMIES_IGNITED_FROZEN_CHILLED_SHOCK = re.compile(
    r"enemies (?:ignited|frozen|chilled|shocked) by you have -(\d+(?:\.\d+)?)% to (fire|cold|lightning) resistance"
)
_RE_167_BMORE_B_BDAMAGE_B = re.compile(r"\bmore\b.*\bdamage\b")
_RE_168_ADDS_D_D_TO_D_D_PHYSICAL_FIRE_COLD_L = re.compile(
    r"adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) (physical|fire|cold|lightning|chaos) damage to attacks"
)
_RE_169_D_D_INCREASED_COLD_FIRE_LIGHTNING_CH = re.compile(
    r"(\d+(?:\.\d+)?)% increased (cold|fire|lightning|chaos|physical) damage while affected by herald of (ice|ash|thunder|plague|blood)"
)
_RE_170_BSPELLS_B = re.compile(r"\bspells?\b")
_RE_171_D_D_INCREASED_DAMAGE = re.compile(r"\d+(?:\.\d+)?% increased damage")
_RE_172_D_D_INCREASED_ATTACK_DAMAGE_WHILE_DU = re.compile(
    r"\d+(?:\.\d+)?% increased (?:attack )?damage(?: while dual wielding| with one handed(?: melee)? weapons)?"
)
_RE_173_B_REDUCED_LESS_ENEMIES_MINIONS_COMPA = re.compile(
    r"\b(?:reduced|less|enemies|minions?|companions?|totems?|offerings?)\b"
)
_RE_174_B_CURSES_SPELLS_MINIONS_OFFERINGS_CO = re.compile(
    r"\b(?:curses?|spells?|minions?|offerings?|companions?|totems?|enemies|traps?|hazards?|grenades?)\b"
)
_RE_175_B_REDUCED_LESS_OFFERINGS_CURSES_POIS = re.compile(
    r"\b(?:reduced|less|offerings?|curses?|poisons?|minions?|companions?|totems?|enemies|traps?|hazards?|grenades?)\b"
)


def clean_stat_text(raw: str) -> str:
    """Strip PoE2 bracket markup (`[Link|Display]`, `[Link]`) and HTML tags into plain stat text."""
    s = _BRACKET_PIPE_RE.sub(r"\1", raw)
    s = _BRACKET_PLAIN_RE.sub(r"\1", s)
    s = _HTML_TAG_RE.sub("", s)
    return " ".join(s.lstrip("•").split()).strip()


def split_stat_clauses(raw: str) -> list[str]:
    """Normalize one `stats[]` entry: rejoin wrapped continuations (lowercase or trailing grammatical connectors), preserve header-scoped bullets, and split."""
    rejoined = _WRAPPED_CONT_RE.sub(" ", str(raw))
    clauses: list[str] = []
    active_header: str | None = None
    for part in rejoined.splitlines():
        stripped = part.strip()
        if not stripped:
            active_header = None
            continue
        is_bullet = stripped.startswith("•")
        c = clean_stat_text(stripped)
        if not c:
            continue
        if c.endswith(":"):
            active_header = c
            continue
        if is_bullet and active_header:
            clauses.append(f"{active_header} {c}")
        elif not is_bullet and clauses and _TRAILING_CONT_RE.search(clauses[-1]):
            clauses[-1] = f"{clauses[-1]} {c}"
        else:
            active_header = None
            clauses.append(c)
    return clauses


def load_tree_data(tree_path: Path = _P.TREE_JSON) -> dict:
    """Cached raw `tree-1.0.0.json` loader (delegates to single cache in `core.tree_graph`)."""
    from sebbuild_poe2.core import tree_graph

    return tree_graph.load_raw_tree(tree_path)


def classify_node_kind(node: Mapping[str, object]) -> NodeKind:
    """Classify a raw `tree-1.0.0.json` node dict into its canonical `NodeKind`."""
    if node.get("ascendancyId"):
        return "ascendancy"
    if node.get("isMastery") or node.get("isOnlyImage"):
        return "empty"
    if node.get("isJewelSocket"):
        return "jewel_socket"
    if (
        node.get("classStartIndex") is not None
        or node.get("isAscendancyStart")
        or not str(node.get("name") or "").strip()
    ):
        return "empty"
    if node.get("isKeystone"):
        return "keystone"
    if node.get("isNotable"):
        return "notable"
    if node.get("isGenericAttribute"):
        return "travel"
    stats = node.get("stats") or ()
    if not stats or not any(str(s).strip() for s in stats):
        return "empty"
    for raw in stats:
        raw_s = str(raw)
        if "attribute" in raw_s.lower() and "+5 to any attribute" in clean_stat_text(raw_s).lower():
            return "travel"
    return "small"


# ===========================================================================
# 3. Recipient-Aware Architectural-Miss Detection
# ===========================================================================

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

#: Lines that are purely defensive self-protection for the player (NEVER excluded by offensive ailment/curse flags!).
_PLAYER_SELF_PROTECTION_RE = re.compile(
    r"\bimmune to\b|\bgain immunity to\b|\bunaffected by\b|\bcannot be inflicted on you\b|"
    r"\bcannot be (?:blinded|frozen|chilled|ignited|shocked|stunned|light stunned|heavy stunned|"
    r"pinned|maimed|hindered|slowed|cursed|bleeding|poisoned|electrocuted|dazed)\b|"
    r"\bremove (?:ignite|chill|shock|bleeding|poison|a curse|corrupted blood|all damaging ailments)\b|"
    r"\bon you\b|\bagainst you\b|\bthreshold\b|\bcorrupted blood\b|\bfrom deflected hits\b|"
    r"\btake -?\d+(?:%| )|\byou take \d+%|\byou are\b|"
    r"\bdamage of enemies hitting you to be unlucky\b|"
    r"(?<!enemies )(?<!enemies you electrocute )(?<!enemies you intimidate )\breduced .*damage taken\b|"
    r"\bdamage taken (?:is )?recouped\b|\bdamage taken from hits\b"
)

#: Lines on summon/companion keystones that directly penalize the PLAYER (must NOT be hidden as minion/companion misses!).
_PLAYER_PENALTY_OVERRIDE_RE = re.compile(r"non-(?:companion|minion) skills|instead of you|^\d+% less spirit$")

#: Lines whose stat recipient is a non-player entity (minions/companions/totems/allies/shades/stags), NEVER player defence/sustain/offence.
_NON_PLAYER_RECIPIENT_RE = re.compile(
    r"\b(?:minions?|offerings?|companions?|totems?|tamed\s+beasts?|allies|shades?|stags?)\s+"
    r"(?:in\s+your\s+presence\s+)?(?:have|gain|recoup|regenerate|recover|take|deal)\b"
)
_TOTEM_OR_COMPANION_COND_RE = re.compile(
    r"\b(?:while you have a totem|per summoned totem|while your companion is in your presence|while you have a companion)\b"
)


@functools.lru_cache(maxsize=65536)
def line_architectural_miss_reason(line_lower: str, profile: BuildArchetypeProfile, node_name: str = "") -> str | None:
    """Return an explicit architectural-miss reason if `line_lower` cannot apply to `profile`, else `None`."""
    s = line_lower
    nl = node_name.lower()

    # 0. Player-affecting penalties on minion/companion keystones ALWAYS affect the player!
    if _PLAYER_PENALTY_OVERRIDE_RE.search(s):
        return None

    # 1. Pure defensive self-protection lines are NEVER excluded by offensive ailment/curse/poison/bleed tags!
    is_self_def = bool(_PLAYER_SELF_PROTECTION_RE.search(s))

    # 2. Minion / Companion / Ally / Totem / Trap / Hazard / Grenade / Fragment / Corpse / Archon / Decay / Shapeshift
    if not profile.uses_minions and _RE_001_BMINIONS_B_BREVIVE_B_BOFFERINGS_B_BS.search(
        s,
    ):
        return "minion_only"
    if not profile.uses_companions and _RE_002_BCOMPANIONS_B_BTAMED_B.search(s):
        return "companion_only"
    if (
        not profile.uses_allies
        and _RE_003_BALLIES_B_BALLY_B_BPARTY_B.search(s)
        and "you and" not in s
        and "or allies" not in s
    ):
        return "ally_only"
    if not profile.uses_totems and _RE_004_BTOTEMS_B_BBALLISTA.search(s):
        return "totem_only"
    if not profile.uses_traps_hazards and _RE_005_BTRAPS_B_BHAZARDS_B_BMINES_B.search(s):
        return "trap_or_hazard_only"
    if not profile.uses_grenades and _RE_006_BGRENADES_B.search(s):
        return "grenade_only"
    if not profile.uses_fragments and _RE_007_BFRAGMENTS_B.search(s):
        return "fragment_only"
    if not profile.uses_detonators and _RE_008_BDETONATORS_B.search(s):
        return "detonator_only"
    if not profile.uses_minions and _RE_009_BSTAGS_B.search(s):
        return "stag_minion_only"
    if not profile.uses_corpses and _RE_010_BCORPSES_B.search(s):
        return "corpse_only"
    if not profile.uses_archon and _RE_011_BARCHON_B.search(s):
        return "archon_only"
    if not profile.uses_decay and _RE_012_BDECAY_B.search(s):
        return "decay_only"
    if not profile.uses_shapeshift and _RE_013_BSHAPESHIFT_BBEAR_FORM_BWOLF_FORM_BW.search(s):
        return "shapeshift_or_druid_only"

    # 3. Spells / Invocations / Infusions / Remnants / Meta-energy / Offensive Curses
    if not profile.uses_spells:
        if "arcane surge" in s and not (
            profile.uses_mana and profile.uses_crit and "when you deal a critical hit" in s
        ):
            return "spell_only"
        if _RE_014_D_INCREASED_CAST_SPEED_B.search(s):
            return "spell_only"
        if (
            _RE_015_BSPELL_S_B_BCAST_SPEED_B_BCASTING_B.search(
                s,
            )
            and "attack and cast" not in s
            and "skill speed" not in s
            and not is_self_def
        ):
            return "spell_only"
        if "mana cost" in s and "cast" in s and "attack" not in s:
            return "spell_only"
    if not profile.uses_invocations and _RE_016_BINVOCAT.search(s):
        return "invocation_only"
    if not profile.uses_infusions and _RE_017_BINFUSION.search(s):
        return "infusion_only"
    if not profile.uses_remnants and not profile.uses_infusions and _RE_018_BREMNANTS_B.search(s):
        return "remnant_only"
    if not profile.uses_meta_skills and _RE_019_BMETA_SKILLS_B_BTRIGGER_ED_A_SKILLS.search(
        s,
    ):
        return "meta_skill_only"
    if not profile.uses_curses and not is_self_def and _RE_020_BCURSES_B_BCURSED_B_BHEX_ES_B_BDOOM.search(s):
        return "curse_only"

    # 4. Weapon-class gates (disjunctions like "with Axes, Maces or Swords" pass if ANY weapon matches)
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
            if mentioned_weapons and (mentioned_weapons & set(profile.weapon_types)):
                continue
            if nl == "giant's blood" and ("sword" in profile.weapon_types or "two_handed" in profile.weapon_types):
                continue
            return reason

    # 5. Quiver / Shield / Focus / Parry / Block
    if not profile.uses_quiver and _RE_021_BQUIVERS_B.search(s):
        return "quiver_only"
    if not profile.uses_shield and _RE_022_ENERGY_BSHIELDS_B_BBUCKLERS_B_BRAISE.search(s):
        return "shield_only"
    if not profile.uses_focus and (_RE_023_EQUIPPED_FOCUS_BFROM_FOCUS_B_BWITH_A.search(s) or "focus" in s.split()):
        return "focus_only"
    if not profile.uses_parry and _RE_024_BPARRY_BPARRIED_B.search(s):
        return "parry_only"
    if not (profile.uses_block or profile.uses_shield) and _RE_025_BBLOCK_ING_ED_B.search(s) and "unblockable" not in s:
        return "block_only"

    # 6. Projectiles / Chaining / Slams / Warcries / Banners / Marks / Heralds
    if (
        not profile.uses_projectiles
        and _RE_026_BPROJECTILES_B_BPIERCE_BFORK_BRETURN.search(s)
        and not _RE_027_MELEE_AND_PROJECTILE_PROJECTILE_AND.search(s)
    ):
        return "projectile_only"
    if not profile.uses_chaining and _RE_028_BCHAIN_S_ING_B.search(s) and "chained" not in s:
        return "chain_only"
    if not profile.uses_slams and _RE_029_BSLAMS_B_BAFTERSHOCKS_B_BJAGGED_GROU.search(s):
        return "slam_only"
    if not profile.uses_warcry and _RE_030_BWARCR_Y_IES_IED_B.search(s):
        return "warcry_only"
    if not profile.uses_banners and _RE_031_BBANNERS_B_BVALOUR_B.search(s):
        return "banner_only"
    if not profile.uses_marks and _RE_032_BMARKS_B_BMARKED_B.search(s):
        return "mark_only"
    if not profile.uses_heralds and _RE_033_BHERALDS_B.search(s):
        return "herald_only"

    # 7. Combat mechanics & offensive ailments (NEVER exclude `is_self_def` defensive self-protection!)
    if not profile.uses_rage and _RE_034_BRAGE_B.search(s):
        return "rage_only"
    if not profile.uses_bleed and not is_self_def and _RE_035_BBLEED_ING_S_B_BBLOOD_LOSS_B_BAGGRAV.search(s):
        return "bleed_only"
    if not profile.uses_impale and _RE_036_BIMPALE_BBURIED_BLADE.search(s):
        return "impale_only"
    if not profile.uses_sand_blood_stance and _RE_037_BBLOOD_STANCE_B_BSAND_STANCE_B_BCHAM.search(
        s,
    ):
        return "sand_blood_stance_only"
    if not profile.uses_poison and not is_self_def and _RE_038_BPOISON_ED_S_ING_B.search(s):
        return "poison_only"
    if not profile.uses_electrocute and not is_self_def and _RE_039_BELECTROCUT.search(s):
        return "electrocute_only"
    if not profile.uses_wither and not is_self_def and _RE_040_BWITHER_ED_ING_B.search(s):
        return "wither_only"
    if not is_self_def:
        _has_fc = bool(_RE_041_BFREEZE_BFROZEN_B_BCHILL_ED_ING_B_BS.search(s))
        _has_sh = bool(_RE_042_BSHOCK_ED_ING_S_B.search(s) and "aftershock" not in s)
        _has_ig = bool(_RE_043_BIGNITE_BFLAMMABIL_BBURNING_B_BINCIN.search(s))
        _n_ail_kinds = int(_has_fc) + int(_has_sh) + int(_has_ig)
        if _n_ail_kinds > 1:
            # Multi-ailment disjunction (e.g. `Duration of Ignite, Shock and Chill on Enemies`): pass if ANY applies!
            if not (
                (_has_fc and profile.uses_freeze_chill)
                or (_has_sh and profile.uses_shock)
                or (_has_ig and profile.uses_ignite)
            ):
                return "ele_ailment_only"
        else:
            if _has_fc and not profile.uses_freeze_chill:
                return "freeze_chill_only"
            if _has_sh and not profile.uses_shock:
                return "shock_only"
            if _has_ig and not profile.uses_ignite:
                return "ignite_only"
    if not profile.uses_any_ailment and not is_self_def and _RE_044_BAILMENTS_B.search(s):
        return "ailment_only"
    if not profile.uses_any_ele_ailment and not is_self_def and _RE_045_BELEMENTAL_AILMENTS_B.search(s):
        return "ele_ailment_only"
    if not (
        profile.uses_freeze_chill or profile.uses_stun or profile.uses_pin or profile.uses_electrocute
    ) and _RE_046_BIMMOBILIS.search(s):
        return "immobilisation_only"
    if not profile.uses_auras and _RE_047_BAURA_SKILLS_B.search(s):
        return "aura_only"
    if not profile.uses_shades and _RE_048_BSHADES_B.search(s):
        return "shade_only"
    if not profile.uses_stealth and _RE_049_BSTEALTH_B_BSURPRISE_BSURPRISED_B.search(s):
        return "stealth_only"
    if not profile.uses_ambush and _RE_050_BAMBUSH.search(s):
        return "ambush_only"
    if not profile.uses_darkness and _RE_051_BDARKNESS_B_BNIGHTGUARD_B.search(s) and nl != "embrace the night":
        return "darkness_only"
    if not profile.uses_glory and _RE_052_BGLORY_B.search(s):
        return "glory_only"
    if not profile.uses_empowered and _RE_053_BEMPOWERED_B_BEXERTED_B.search(s):
        return "empowered_only"
    if (
        not profile.uses_armour_break
        and _RE_054_BARMOUR_BREAK_BBREAK_D_BFULLY_BROKEN.search(s)
        and "your armour" not in s
    ):
        return "armour_break_only"
    if not profile.uses_channelling and _RE_055_BCHANNELL.search(s):
        return "channelling_only"
    if not profile.uses_thorns and _RE_056_BTHORNS_B.search(s):
        return "thorns_only"
    if not profile.uses_pin and not is_self_def and _RE_057_BPIN_B_BPINNED_B_BPINNING_B.search(s):
        return "pin_only"
    if not profile.uses_daze and not is_self_def and _RE_058_BDAZE_BDAZED_B.search(s):
        return "daze_only"
    if not profile.uses_stun and not is_self_def and _RE_059_BSTUN_BUILDUP_B_BHEAVY_STUN_BSTUNNED.search(s):
        return "stun_offence_only"
    if not profile.uses_weapon_swap and _RE_060_BWEAPON_SWAP_B_BSWAPPING_WEAPONS_B_B.search(s):
        return "weapon_swap_only"

    # 8. Charges
    if "endurance, frenzy and power charge" in s:
        if not profile.uses_any_charge:
            return "charge_only"
    else:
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
        and _RE_061_BCHARGES_B.search(s)
        and "flask" not in s
        and "charm" not in s
        and "recharge" not in s
    ):
        return "charge_only"

    # 9. Defence-layer misses: ONLY exclude pure scaling of an unused layer (NOT nodes that GRANT flat Armour/EV from gear!)
    grants_flat_layer = bool(_RE_062_GAIN_ARMOUR_EQUAL_TO_D_TO_ARMOUR_EVA.search(s))
    if (
        not profile.uses_armour
        and not grants_flat_layer
        and _RE_063_BARMOUR_B.search(s)
        and "evasion" not in s
        and "energy shield" not in s
        and "break" not in s
        and "broken" not in s
        and "iron reflexes" not in nl
    ):
        return "armour_only"
    if (
        not profile.uses_evasion
        and not grants_flat_layer
        and _RE_064_BEVASION_B_BDEFLECT.search(s)
        and not _RE_065_ARMOUR_AND_EVASION_EVASION_AND_ENERG.search(s)
        and "iron reflexes" not in nl
        and "blind" not in s
    ):
        return "evasion_or_deflection_only"
    if (
        not profile.uses_es
        and not grants_flat_layer
        and _RE_066_BENERGY_SHIELD_B.search(s)
        and "armour" not in s
        and "evasion" not in s
        and "life" not in s
    ):
        return "es_only"

    # 10. Blood Magic vs pure Mana-only lines (preserve multi-resource Life+Mana+ES lines like Glazed Flesh & cost increases!)
    if profile.uses_blood_magic and not profile.uses_mana:
        has_life_or_es_benefit = bool(
            _RE_067_LIFE_MANA_LIFE_AND_MANA_MANA_AND_LIF.search(s) or (profile.uses_es and "energy shield" in s)
        )
        if (
            _RE_068_BMANA_B.search(s)
            and "cost" not in s
            and "less maximum mana" not in s
            and "blood magic" not in nl
            and "eldritch battery" not in nl
            and "mind over matter" not in nl
            and not has_life_or_es_benefit
        ):
            return "mana_only_under_blood_magic"
        if _RE_069_BMANA_FLASK_BMANA_RECOVERY_FROM_FLAS.search(s) and not has_life_or_es_benefit:
            return "mana_only_under_blood_magic"
        if _RE_070_BMANA_COST_EFFICIENCY_B.search(s) and "life" not in s and "attack" not in s:
            return "mana_only_under_blood_magic"

    # 11. Damage over time & specific damage types when unused
    if (
        not profile.uses_damage_over_time
        and not profile.uses_bleed
        and not profile.uses_poison
        and not profile.uses_ignite
        and not is_self_def
        and _RE_071_BDAMAGE_OVER_TIME_B_BDAMAGING_AILMEN.search(s)
    ):
        return "dot_only"
    if not is_self_def:
        if "chaos" not in profile.damage_types and _RE_072_BCHAOS_DAMAGE_B.search(s) and "resistance" not in s:
            return "chaos_dmg_only"
        if "cold" not in profile.damage_types and _RE_073_BCOLD_DAMAGE_B.search(s) and "resistance" not in s:
            return "cold_dmg_only"
        if "fire" not in profile.damage_types and _RE_074_BFIRE_DAMAGE_B.search(s) and "resistance" not in s:
            return "fire_dmg_only"
        if "light" not in profile.damage_types and _RE_075_BLIGHTNING_DAMAGE_B.search(s) and "resistance" not in s:
            return "light_dmg_only"
        if "phys" not in profile.damage_types and _RE_076_BPHYSICAL_DAMAGE_B.search(s) and "reduction" not in s:
            return "phys_dmg_only"

    if not profile.uses_presence and "presence" in s:
        return "presence_only"
    if not profile.uses_flasks and _RE_077_BFLASKS_B.search(s):
        return "flask_only"
    if not profile.uses_charms and _RE_078_BCHARMS_B.search(s):
        return "charm_only"

    return None


# ===========================================================================
# 4. Parsed Node & Stat Line Data Model
# ===========================================================================


@dataclass(frozen=True)
class ParsedStatLine:
    """One cleaned passive stat clause with its parsed bucket, concrete semantic key, value, or miss reason."""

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
    unparsed_lines: tuple[str, ...] = ()

    @property
    def unmatched_lines(self) -> tuple[str, ...]:
        """Alias for `unparsed_lines`."""
        return self.unparsed_lines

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
# 5. Concrete Semantic Stat Line Parser (ZERO Catch-All Fallback Keys!)
# ===========================================================================


def _add(buckets: dict[str, dict[str, float]], bucket: StatBucket, key: str, value: float) -> None:
    d = buckets[bucket]
    d[key] = d.get(key, 0.0) + float(value)


def _extract_num(text: str) -> float | None:
    """Return the first numeric literal in `text`, or `None` if no number is present (never fabricates a default!)."""
    m = _NUM_RE.search(text)
    return float(m.group(0)) if m else None


def _parse_single_clause(
    clause: str,
    profile: BuildArchetypeProfile,
    node_name: str,
    buckets: dict[str, dict[str, float]],
) -> ParsedStatLine:
    """Parse one normalized stat clause into a concrete semantic key in ONE canonical bucket (zero catch-alls!)."""
    s = clause.strip()
    sl = s.lower()

    # 0. Travel attribute choice (+5 to any Attribute)
    if m := _RE_079_D_TO_ANY_ATTRIBUTE.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "travel_attr_choice", v)
        return ParsedStatLine(s, "attributes", "travel_attr_choice", v)

    # 1. Recipient-aware architectural miss check
    miss = line_architectural_miss_reason(sl, profile, node_name=node_name)
    if miss is not None:
        return ParsedStatLine(s, None, None, 0.0, miss_reason=miss)

    # 2. Player-affecting downsides on minion/companion keystones (checked early!)
    if m := _RE_080_D_D_LESS_RESERVATION_EFFICIENCY_OF_N.search(sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "less_spirit_res_eff", v)
        return ParsedStatLine(s, "downsides", "less_spirit_res_eff", v)
    if "non-minion skills have" in sl and "less reservation efficiency" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "downsides", "less_spirit_res_eff", v)
        return ParsedStatLine(s, "downsides", "less_spirit_res_eff", v)
    if "all bonuses from equipped amulet apply to your minions instead of you" in sl:
        _add(buckets, "downsides", "amulet_disabled_for_player", 1.0)
        return ParsedStatLine(s, "downsides", "amulet_disabled_for_player", 1.0)
    if m := _RE_081_D_D_LESS_SPIRIT.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "less_spirit", v)
        return ParsedStatLine(s, "downsides", "less_spirit", v)
    if m := _RE_082_D_D_REDUCED_SPIRIT.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "reduced_spirit", v)
        return ParsedStatLine(s, "downsides", "reduced_spirit", v)
    if sl == "cannot gain spirit from equipment":
        _add(buckets, "downsides", "no_spirit_from_equipment", 1.0)
        return ParsedStatLine(s, "downsides", "no_spirit_from_equipment", 1.0)

    # 3. Transformative Keystones & Named Structural Mechanics (exact real semantic keys!)
    if sl == "maximum life is 1":
        _add(buckets, "conditionals", "chaos_inoculation_life_1", 1.0)
        return ParsedStatLine(s, "conditionals", "chaos_inoculation_life_1", 1.0)
    if sl == "immune to chaos damage and bleeding":
        _add(buckets, "defence", "chaos_and_bleed_immune", 1.0)
        return ParsedStatLine(s, "defence", "chaos_and_bleed_immune", 1.0)
    if sl == "you have no mana":
        _add(buckets, "conditionals", "blood_magic_no_mana", 1.0)
        return ParsedStatLine(s, "conditionals", "blood_magic_no_mana", 1.0)
    if sl == "skill mana costs converted to life costs":
        _add(buckets, "sustain", "blood_magic_life_costs", 1.0)
        return ParsedStatLine(s, "sustain", "blood_magic_life_costs", 1.0)
    if sl == "all damage is taken from mana before life":
        _add(buckets, "defence", "mom_pct", 100.0)
        return ParsedStatLine(s, "defence", "mom_pct", 100.0)
    if sl == "converts all evasion rating to armour":
        _add(buckets, "defence", "iron_reflexes", 1.0)
        return ParsedStatLine(s, "defence", "iron_reflexes", 1.0)
    if sl == "accuracy rating is doubled":
        _add(buckets, "offence", "resolute_technique_acc", 100.0)
        return ParsedStatLine(s, "offence", "resolute_technique_acc", 100.0)
    if sl == "never deal critical hits":
        _add(buckets, "downsides", "never_crit", 1.0)
        return ParsedStatLine(s, "downsides", "never_crit", 1.0)
    if "convert 100% of maximum energy shield to maximum mana" in sl:
        _add(buckets, "sustain", "eldritch_battery_es_to_mana", 100.0)
        return ParsedStatLine(s, "sustain", "eldritch_battery_es_to_mana", 100.0)
    if sl == "mana costs are doubled":
        _add(buckets, "downsides", "mana_cost_doubled", 100.0)
        return ParsedStatLine(s, "downsides", "mana_cost_doubled", 100.0)
    if sl == "life recharges instead of energy shield":
        _add(buckets, "sustain", "eternal_youth_life_recharge", 1.0)
        return ParsedStatLine(s, "sustain", "eternal_youth_life_recharge", 1.0)
    if sl == "excess life recovery from regeneration is applied to energy shield":
        _add(buckets, "sustain", "zealots_oath_es_regen", 1.0)
        return ParsedStatLine(s, "sustain", "zealots_oath_es_regen", 1.0)
    if sl == "energy shield does not recharge":
        _add(buckets, "downsides", "es_no_recharge", 1.0)
        return ParsedStatLine(s, "downsides", "es_no_recharge", 1.0)
    if "you can wield two-handed axes, maces and swords in one hand" in sl:
        _add(buckets, "offence", "giants_blood_wield", 1.0)
        return ParsedStatLine(s, "offence", "giants_blood_wield", 1.0)
    if "triple attribute requirements of martial weapons" in sl:
        _add(buckets, "downsides", "triple_weapon_attr_req", 200.0)
        return ParsedStatLine(s, "downsides", "triple_weapon_attr_req", 200.0)
    if "inherent life granted by strength is halved" in sl:
        _add(buckets, "downsides", "str_life_halved", 50.0)
        return ParsedStatLine(s, "downsides", "str_life_halved", 50.0)
    if sl == "chance to evade is unlucky":
        _add(buckets, "downsides", "evade_unlucky", 1.0)
        return ParsedStatLine(s, "downsides", "evade_unlucky", 1.0)
    if "chance to deflect" in sl and "is lucky" in sl:
        _add(buckets, "defence", "lucky_deflect", 1.0)
        return ParsedStatLine(s, "defence", "lucky_deflect", 1.0)
    if "75% of damage converted to fire damage" in sl:
        _add(buckets, "offence", "avatar_of_fire_conv", 75.0)
        return ParsedStatLine(s, "offence", "avatar_of_fire_conv", 75.0)
    if sl == "deal no non-fire damage":
        _add(buckets, "downsides", "no_non_fire_dmg", 1.0)
        return ParsedStatLine(s, "downsides", "no_non_fire_dmg", 1.0)
    if sl == "bleeding you inflict is aggravated":
        _add(buckets, "offence", "crimson_assault_aggravate", 1.0)
        return ParsedStatLine(s, "offence", "crimson_assault_aggravate", 1.0)
    if sl == "base bleeding duration is 1 second":
        _add(buckets, "downsides", "short_base_bleed_dur", 1.0)
        return ParsedStatLine(s, "downsides", "short_base_bleed_dur", 1.0)
    if sl == "no rage effect":
        _add(buckets, "downsides", "no_rage_effect", 1.0)
        return ParsedStatLine(s, "downsides", "no_rage_effect", 1.0)
    if sl == "you have no spirit":
        _add(buckets, "downsides", "no_spirit", 1.0)
        return ParsedStatLine(s, "downsides", "no_spirit", 1.0)
    if "nightguard" in sl:
        buckets["defence"]["nightguard_mechanic"] = 1.0
        return ParsedStatLine(s, "defence", "nightguard_mechanic", 1.0)
    if sl == "cannot use charms":
        _add(buckets, "downsides", "cannot_use_charms", 1.0)
        return ParsedStatLine(s, "downsides", "cannot_use_charms", 1.0)
    if sl == "life leech effects are not removed when unreserved life is filled":
        _add(buckets, "sustain", "vaal_pact_overleech", 1.0)
        return ParsedStatLine(s, "sustain", "vaal_pact_overleech", 1.0)
    if "cannot recover life other than from leech" in sl:
        _add(buckets, "downsides", "leech_only_life_recovery", 1.0)
        return ParsedStatLine(s, "downsides", "leech_only_life_recovery", 1.0)
    if "you cannot recover energy shield" in sl:
        _add(buckets, "downsides", "es_recovery_restricted", 1.0)
        return ParsedStatLine(s, "downsides", "es_recovery_restricted", 1.0)
    if (
        "gain power charges instead of frenzy" in sl
        or "gain frenzy charges instead of endurance" in sl
        or "gain endurance charges instead of power" in sl
    ):
        _add(buckets, "utility", "resonance_charge_swap", 1.0)
        return ParsedStatLine(s, "utility", "resonance_charge_swap", 1.0)
    if "dodge roll cannot avoid damage" in sl:
        _add(buckets, "downsides", "dodge_roll_no_avoid", 1.0)
        return ParsedStatLine(s, "downsides", "dodge_roll_no_avoid", 1.0)
    if "modifiers which add a percentage of maximum energy shield to your stun or ailment threshold" in sl:
        _add(buckets, "defence", "indomitable_will_mana_thresh", 1.0)
        return ParsedStatLine(s, "defence", "indomitable_will_mana_thresh", 1.0)
    if "mana regeneration rate also apply to amount of mana recovered by flasks" in sl:
        _add(buckets, "conditionals", "celestial_concoction", 1.0)
        return ParsedStatLine(s, "conditionals", "celestial_concoction", 1.0)
    if "per 12 item evasion on equipped body armour" in sl:
        _add(buckets, "defence", "spectral_ward", 1.0)
        return ParsedStatLine(s, "defence", "spectral_ward", 1.0)
    if _RE_083_PER_1_MAXIMUM_ITEM_ENERGY_SHIELD_ON.search(sl):
        _add(buckets, "defence", "subterfuge_mask", 1.0)
        return ParsedStatLine(s, "defence", "subterfuge_mask", 1.0)
    if m := _RE_084_GAIN_ARMOUR_EQUAL_TO_D_D_OF_TOTAL_ST.search(sl):
        v = float(m.group(1))
        _add(buckets, "defence", "heavy_armour_str_req_pct", v)
        return ParsedStatLine(s, "defence", "heavy_armour_str_req_pct", v)
    if m := _RE_085_D_D_TO_EVASION_RATING_PER_D_ITEM_ARM.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "defence", "ev_per_glove_armour", v)
        return ParsedStatLine(s, "defence", "ev_per_glove_armour", v)
    if m := _RE_086_D_D_TO_ARMOUR_PER_D_ITEM_ENERGY_SHIE.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "defence", "armour_per_boots_es", v)
        return ParsedStatLine(s, "defence", "armour_per_boots_es", v)
    if m := _RE_087_D_D_TO_MAXIMUM_ENERGY_SHIELD_PER_D_I.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "defence", "es_per_helm_armour", v)
        return ParsedStatLine(s, "defence", "es_per_helm_armour", v)
    if m := _RE_088_D_D_TO_MAXIMUM_RUNIC_WARD_PER_D_ARMO.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "defence", "runic_ward_per_body_ar_ev", v)
        return ParsedStatLine(s, "defence", "runic_ward_per_body_ar_ev", v)
    if m := _RE_089_D_D_TO_MAXIMUM_RUNIC_WARD_PER_D_ENER.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "defence", "runic_ward_per_body_es", v)
        return ParsedStatLine(s, "defence", "runic_ward_per_body_es", v)
    if m := _RE_090_D_D_TO_SPIRIT_FOR_EVERY_D_ITEM_ENERG.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "sustain", "spirit_per_body_es", v)
        return ParsedStatLine(s, "sustain", "spirit_per_body_es", v)
    if m := _RE_091_D_D_TO_SPIRIT_FOR_EVERY_D_EVASION_RA.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "sustain", "spirit_per_body_ev", v)
        return ParsedStatLine(s, "sustain", "spirit_per_body_ev", v)
    if m := _RE_092_D_D_TO_MAXIMUM_SPIRIT_PER_D_MAXIMUM.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "sustain", "spirit_per_max_life", v)
        return ParsedStatLine(s, "sustain", "spirit_per_max_life", v)
    if m := _RE_093_D_D_TO_SPIRIT_FOR_EACH_OF_YOUR_EMPTY.search(sl):
        v = float(m.group(1))
        _add(buckets, "sustain", "spirit_per_empty_charm", v)
        return ParsedStatLine(s, "sustain", "spirit_per_empty_charm", v)
    if "body armour grants" in sl and "glory generation" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "glory_gen_inc", v)
        return ParsedStatLine(s, "utility", "glory_gen_inc", v)
    if "body armour grants" in sl and "increased spirit" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "body_armour_spirit_pct", v)
        return ParsedStatLine(s, "conditionals", "body_armour_spirit_pct", v)
    if "body armour sockets" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "extra_body_rune_sockets", v)
        return ParsedStatLine(s, "utility", "extra_body_rune_sockets", v)
    if (
        "for each connected notable passive skill allocated" in sl
        and "armour" in sl
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "defence", "armour_per_connected_notable", v)
        return ParsedStatLine(s, "defence", "armour_per_connected_notable", v)
    if "if equipped helmet has higher armour than evasion rating" in sl and "immune to bleeding" in sl:
        _add(buckets, "conditionals", "helmet_armour_bleed_immune", 1.0)
        return ParsedStatLine(s, "conditionals", "helmet_armour_bleed_immune", 1.0)
    if "if equipped helmet has higher evasion rating than armour" in sl and "immune to poison" in sl:
        _add(buckets, "conditionals", "helmet_ev_poison_immune", 1.0)
        return ParsedStatLine(s, "conditionals", "helmet_ev_poison_immune", 1.0)

    # 4. Boss-only stats (STRICTLY stored ONLY in `boss` — NEVER duplicated in `clear`!)
    if m := _RE_094_D_D_INCREASED_CRITICAL_DAMAGE_BONUS.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "boss", "cm_boss", v)
        return ParsedStatLine(s, "boss", "cm_boss", v)
    if m := _RE_095_D_D_INCREASED_DAMAGE_WITH_HITS_AGAIN.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "boss", "inc_hit_boss", v)
        return ParsedStatLine(s, "boss", "inc_hit_boss", v)
    if m := _RE_096_D_D_INCREASED_CHANCE_TO_INFLICT_AILM.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "boss", "ailment_chance_vs_rare_unique", v)
        return ParsedStatLine(s, "boss", "ailment_chance_vs_rare_unique", v)
    if m := _RE_097_SKILLS_GAIN_D_GLORY_EVERY_D_SECONDS.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "boss", "glory_per_s_rare_unique", v)
        return ParsedStatLine(s, "boss", "glory_per_s_rare_unique", v)
    if m := _RE_098_D_D_INCREASED_CULLING_STRIKE_THRESHO.search(sl):
        v = float(m.group(1))
        _add(buckets, "boss", "culling_threshold_boss", v)
        return ParsedStatLine(s, "boss", "culling_threshold_boss", v)
    if "culling strike against enemies you mark" in sl:
        _add(buckets, "boss", "culling_vs_marked", 1.0)
        return ParsedStatLine(s, "boss", "culling_vs_marked", 1.0)
    if m := _RE_099_D_D_INCREASED_DAMAGE_WITH_HITS_AGAIN.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "boss", "low_life_enemy_hit_dmg", v)
        return ParsedStatLine(s, "boss", "low_life_enemy_hit_dmg", v)
    if m := _RE_100_D_D_INCREASED_CRITICAL_DAMAGE_BONUS.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "boss", "low_life_enemy_crit_dmg", v)
        return ParsedStatLine(s, "boss", "low_life_enemy_crit_dmg", v)
    if m := _RE_101_D_D_INCREASED_CRITICAL_DAMAGE_BONUS.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "boss", "high_alert_enemy_crit_dmg", v)
        return ParsedStatLine(s, "boss", "high_alert_enemy_crit_dmg", v)
    if "rare or unique" in sl or "unique enemies" in sl or "rare and unique" in sl:
        v = nv if (nv := _extract_num(sl)) is not None else 1.0
        if "valour" in sl:
            _add(buckets, "boss", "valour_vs_rare_unique", v)
            return ParsedStatLine(s, "boss", "valour_vs_rare_unique", v)
        if "attack speed" in sl or "skill speed" in sl:
            _add(buckets, "boss", "attack_speed_rare_unique_presence", v)
            return ParsedStatLine(s, "boss", "attack_speed_rare_unique_presence", v)
        if (
            "evasion" in sl
            or "deflect" in sl
            or "armour" in sl
            or "damage taken" in sl
            or "hit" in sl
            and "against you" in sl
        ):
            _add(buckets, "defence", "defence_vs_rare_unique", v)
            return ParsedStatLine(s, "defence", "defence_vs_rare_unique", v)
        if "flask" in sl or "charm" in sl:
            _add(buckets, "sustain", "flask_vs_rare_unique", v)
            return ParsedStatLine(s, "sustain", "flask_vs_rare_unique", v)
        if "reveal" in sl and "weakness" in sl:
            _add(buckets, "boss", "reveal_weakness_rare_unique", v)
            return ParsedStatLine(s, "boss", "reveal_weakness_rare_unique", v)
        if "ancestrally boosted" in sl:
            _add(buckets, "boss", "ancestral_boost_on_boss_stun", 1.0)
            return ParsedStatLine(s, "boss", "ancestral_boost_on_boss_stun", 1.0)
        if "more damage" in sl:
            _add(buckets, "boss", "more_dmg_rare_unique", v)
            return ParsedStatLine(s, "boss", "more_dmg_rare_unique", v)
        if "damage" in sl and (nv := _extract_num(sl)) is not None:
            _add(buckets, "boss", "dmg_vs_rare_unique", nv)
            return ParsedStatLine(s, "boss", "dmg_vs_rare_unique", nv)

    # 5. Clear-only stats (On-Kill, Killed Recently, Opening Blow, Kill Explosions — stored ONCE in `clear`!)
    if m := _RE_102_OPENING_BLOWS_DEAL_D_D_INCREASED_DAM.search(sl):
        v = float(m.group(1))
        _add(buckets, "clear", "opening_blow_dmg", v)
        return ParsedStatLine(s, "clear", "opening_blow_dmg", v)
    if (
        "on kill" in sl
        or "if you've killed" in sl
        or "if you have killed" in sl
        or "when you kill" in sl
        or "enemies you kill" in sl
        or "killed by you" in sl
        or "per enemy killed" in sl
        or "for each enemy killed" in sl
        or "killing " in sl
    ):
        v = nv if (nv := _extract_num(sl)) is not None else 1.0
        if "explode" in sl:
            if "totem" in sl:
                _add(buckets, "conditionals", "totem_on_kill_explode_chance", v)
                return ParsedStatLine(s, "conditionals", "totem_on_kill_explode_chance", v)
            _add(buckets, "clear", "on_kill_explode_chance", v)
            return ParsedStatLine(s, "clear", "on_kill_explode_chance", v)
        if _NON_PLAYER_RECIPIENT_RE.search(sl):
            _add(buckets, "conditionals", "non_player_on_kill_utility", v)
            return ParsedStatLine(s, "conditionals", "non_player_on_kill_utility", v)
        if "attack speed" in sl or "skill speed" in sl:
            if m_cap := _RE_103_PER_ENEMY_KILLED_RECENTLY_S_UP_TO_A.search(sl):
                _add(buckets, "clear", "killed_recently_as_per_kill", v)
                _add(buckets, "clear", "killed_recently_as_cap", float(m_cap.group(1)))
                return ParsedStatLine(s, "clear", "killed_recently_as_per_kill", v)
            _add(buckets, "clear", "killed_recently_as", v)
            return ParsedStatLine(s, "clear", "killed_recently_as", v)
        if "movement speed" in sl:
            _add(buckets, "clear", "killed_recently_ms", v)
            return ParsedStatLine(s, "clear", "killed_recently_ms", v)
        if "area of effect" in sl:
            if m_cap := _RE_103_PER_ENEMY_KILLED_RECENTLY_S_UP_TO_A.search(sl):
                _add(buckets, "clear", "killed_recently_aoe_per_kill", v)
                _add(buckets, "clear", "killed_recently_aoe_cap", float(m_cap.group(1)))
                return ParsedStatLine(s, "clear", "killed_recently_aoe_per_kill", v)
            _add(buckets, "clear", "killed_recently_aoe", v)
            return ParsedStatLine(s, "clear", "killed_recently_aoe", v)
        if "life" in sl and ("recover" in sl or "gain" in sl):
            if "used a life flask" in sl:
                _add(buckets, "conditionals", "life_on_kill_recent_lflask_8s", v)
                return ParsedStatLine(s, "conditionals", "life_on_kill_recent_lflask_8s", v)
            if "recover all life" in sl:
                _add(buckets, "clear", "chance_recover_all_life_on_kill", v)
                return ParsedStatLine(s, "clear", "chance_recover_all_life_on_kill", v)
            if "%" not in sl:
                _add(buckets, "clear", "flat_life_on_kill", v)
                return ParsedStatLine(s, "clear", "flat_life_on_kill", v)
            _add(buckets, "clear", "life_on_kill", v)
            return ParsedStatLine(s, "clear", "life_on_kill", v)
        if "mana" in sl and ("recover" in sl or "gain" in sl):
            if "%" in sl and "maximum mana" in sl:
                _add(buckets, "clear", "mana_on_kill_pct", v)
                return ParsedStatLine(s, "clear", "mana_on_kill_pct", v)
            _add(buckets, "clear", "mana_on_kill", v)
            return ParsedStatLine(s, "clear", "mana_on_kill", v)
        if "energy shield" in sl and ("recover" in sl or "gain" in sl):
            _add(buckets, "clear", "es_on_kill", v)
            return ParsedStatLine(s, "clear", "es_on_kill", v)
        if "rage" in sl:
            _add(buckets, "clear", "rage_on_kill", v)
            return ParsedStatLine(s, "clear", "rage_on_kill", v)
        if "flask charges" in sl:
            k = "flask_charges_on_kill_high_alert" if "high alert" in sl else "flask_charges_on_kill"
            _add(buckets, "clear", k, v)
            return ParsedStatLine(s, "clear", k, v)
        if "charge" in sl:
            _add(buckets, "clear", "charge_on_kill", v)
            return ParsedStatLine(s, "clear", "charge_on_kill", v)
        if "decay" in sl:
            _add(buckets, "clear", "necrolyte_decay_spread", v)
            return ParsedStatLine(s, "clear", "necrolyte_decay_spread", v)
        if "cull" in sl:
            _add(buckets, "clear", "on_cull_bonus", v)
            return ParsedStatLine(s, "clear", "on_cull_bonus", v)
        if "damage" in sl:
            _add(buckets, "clear", "killed_recently_dmg", v)
            return ParsedStatLine(s, "clear", "killed_recently_dmg", v)
        if "trap" in sl and "cooldown use" in sl:
            _add(buckets, "conditionals", "trap_cooldown_use_on_kill", v)
            return ParsedStatLine(s, "conditionals", "trap_cooldown_use_on_kill", v)
        _add(buckets, "clear", "on_kill_utility", v)
        return ParsedStatLine(s, "clear", "on_kill_utility", v)

    # Generic Culling Strike (applies to both boss & clear via shared `offence` bucket — NEVER double-counted!)
    if sl == "culling strike" or "hits have culling strike" in sl or "gain culling strike" in sl:
        _add(buckets, "offence", "culling_strike", 1.0)
        return ParsedStatLine(s, "offence", "culling_strike", 1.0)
    if m := _RE_104_D_D_INCREASED_CULLING_STRIKE_THRESHO.search(sl):
        v = float(m.group(1))
        _add(buckets, "offence", "culling_threshold_inc", v)
        return ParsedStatLine(s, "offence", "culling_threshold_inc", v)

    # 6. Defensive Self-Protection & Enemy-Weakening (ALWAYS POSITIVE — checked BEFORE player downside rules!)
    if _RE_105_BIMMUNE_TO_POISON_B.search(sl):
        _add(buckets, "defence", "poison_immune", 1.0)
        return ParsedStatLine(s, "defence", "poison_immune", 1.0)
    if _RE_106_BIMMUNE_TO_BLEEDING_B_BUNAFFECTED_BY.search(sl):
        if "while affected by an" in sl and "archon" in sl:
            _add(buckets, "conditionals", "bleed_immune_while_archon", 1.0)
            return ParsedStatLine(s, "conditionals", "bleed_immune_while_archon", 1.0)
        _add(buckets, "defence", "bleed_immune", 1.0)
        return ParsedStatLine(s, "defence", "bleed_immune", 1.0)
    if _RE_107_BIMMUNE_TO_HINDER_B.search(sl):
        _add(buckets, "defence", "hinder_immune", 1.0)
        return ParsedStatLine(s, "defence", "hinder_immune", 1.0)
    if _RE_108_BIMMUNE_TO_MAIM_B.search(sl):
        _add(buckets, "defence", "maim_immune", 1.0)
        return ParsedStatLine(s, "defence", "maim_immune", 1.0)
    if _RE_109_BIMMUNE_TO_EXPOSURE_B.search(sl):
        _add(buckets, "defence", "exposure_immune", 1.0)
        return ParsedStatLine(s, "defence", "exposure_immune", 1.0)
    if "gain immunity to an elemental ailment" in sl:
        if "ignite" in sl:
            k = "conditional_ignite_immune"
        elif "shock" in sl:
            k = "conditional_shock_immune"
        elif "chill" in sl:
            k = "conditional_chill_immune"
        else:
            k = "conditional_ele_ailment_immune"
        _add(buckets, "defence", k, 1.0)
        return ParsedStatLine(s, "defence", k, 1.0)
    if "damaging ailments cannot be inflicted on you" in sl:
        _add(buckets, "defence", "damaging_ailment_cap_immunity", 1.0)
        return ParsedStatLine(s, "defence", "damaging_ailment_cap_immunity", 1.0)
    if "unaffected by chill while dodge rolling" in sl:
        _add(buckets, "defence", "chill_immune_while_rolling", 1.0)
        return ParsedStatLine(s, "defence", "chill_immune_while_rolling", 1.0)
    if _RE_110_BREMOVE_IGNITE_CHILL_SHOCK_BLEEDING.search(sl):
        _add(buckets, "defence", "ailment_or_curse_cleanse", 1.0)
        return ParsedStatLine(s, "defence", "ailment_or_curse_cleanse", 1.0)
    if m := _RE_111_D_D_CHANCE_FOR_DAMAGE_OF_ENEMIES_HIT.search(sl):
        v = float(m.group(1))
        _add(buckets, "defence", "enemy_hit_damage_unlucky_chance", v)
        return ParsedStatLine(s, "defence", "enemy_hit_damage_unlucky_chance", v)
    if "enemies you mark cannot deal critical hits" in sl:
        _add(buckets, "defence", "marked_enemies_no_crit", 1.0)
        return ParsedStatLine(s, "defence", "marked_enemies_no_crit", 1.0)
    if "enemies near enemies you mark are blinded" in sl:
        _add(buckets, "defence", "mark_nearby_blind", 1.0)
        return ParsedStatLine(s, "defence", "mark_nearby_blind", 1.0)
    if "warcries debilitate enemies" in sl:
        _add(buckets, "defence", "warcry_debilitate", 1.0)
        return ParsedStatLine(s, "defence", "warcry_debilitate", 1.0)
    if m := _RE_112_TAKE_D_D_PHYSICAL_DAMAGE_FROM_HITS.search(sl):
        v = float(m.group(1))
        _add(buckets, "defence", "flat_phys_dmg_taken_red", v)
        return ParsedStatLine(s, "defence", "flat_phys_dmg_taken_red", v)
    if m := _RE_113_HITS_TAKEN_WHILE_SPRINTING_ONLY_CAUS.search(sl):
        v = max(1.0, 100.0 - float(m.group(1)))
        _add(buckets, "defence", "sprint_stun_buildup_red", v)
        return ParsedStatLine(s, "defence", "sprint_stun_buildup_red", v)
    if "ignore all movement penalties from armour" in sl:
        _add(buckets, "utility", "ignore_armour_ms_penalty", 1.0)
        return ParsedStatLine(s, "utility", "ignore_armour_ms_penalty", 1.0)
    if "heavy stun buildup empties" in sl and (v := _extract_num(sl)) is not None:
        if "parried" in sl:
            _add(buckets, "conditionals", "player_heavy_stun_decay_inc_parry", v)
            return ParsedStatLine(s, "conditionals", "player_heavy_stun_decay_inc_parry", v)
        _add(buckets, "defence", "player_heavy_stun_decay_inc", v)
        return ParsedStatLine(s, "defence", "player_heavy_stun_decay_inc", v)
    if "cannot be light stunned" in sl and "if you've been stunned recently" in sl:
        _add(buckets, "conditionals", "cannot_be_light_stunned_if_stunned_recently", 1.0)
        return ParsedStatLine(s, "conditionals", "cannot_be_light_stunned_if_stunned_recently", 1.0)
    if "cannot be light stunned" in sl and "if you haven't been hit recently" in sl:
        _add(buckets, "conditionals", "cannot_be_light_stunned_if_not_hit_recently", 1.0)
        return ParsedStatLine(s, "conditionals", "cannot_be_light_stunned_if_not_hit_recently", 1.0)
    if _RE_114_BCANNOT_BE_BLINDED_STUNNED_LIGHT_STU.search(
        sl,
    ):
        _add(buckets, "defence", "ailment_or_debuff_immunity", 1.0)
        return ParsedStatLine(s, "defence", "ailment_or_debuff_immunity", 1.0)
    if "deflected hits cannot inflict" in sl or "hits against you cannot" in sl or "enemies cannot" in sl:
        if _TOTEM_OR_COMPANION_COND_RE.search(sl):
            _add(buckets, "conditionals", "enemy_effect_prevention_totem_cond", 1.0)
            return ParsedStatLine(s, "conditionals", "enemy_effect_prevention_totem_cond", 1.0)
        _add(buckets, "defence", "enemy_effect_prevention", 1.0)
        return ParsedStatLine(s, "defence", "enemy_effect_prevention", 1.0)
    if "cannot be evaded" in sl and "heavy stunned enemies" in sl:
        _add(buckets, "conditionals", "hits_cannot_be_evaded_vs_heavy_stunned", 1.0)
        return ParsedStatLine(s, "conditionals", "hits_cannot_be_evaded_vs_heavy_stunned", 1.0)
    if "your hits cannot be evaded" in sl or "attacks cannot be evaded" in sl or "cannot be evaded" in sl:
        _add(buckets, "offence", "hits_cannot_be_evaded", 1.0)
        return ParsedStatLine(s, "offence", "hits_cannot_be_evaded", 1.0)
    if "blind you inflict with hits against enemies is also applied to you" in sl:
        _add(buckets, "downsides", "self_blind_on_blind_hit", 1.0)
        return ParsedStatLine(s, "downsides", "self_blind_on_blind_hit", 1.0)
    if (
        "enemies blinded by you have" in sl
        and "reduced critical hit chance" in sl
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "defence", "blinded_enemy_crit_chance_red", v)
        return ParsedStatLine(s, "defence", "blinded_enemy_crit_chance_red", v)
    if "enemies you mark have" in sl and "reduced accuracy rating" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "marked_enemy_acc_red", v)
        return ParsedStatLine(s, "defence", "marked_enemy_acc_red", v)
    if "reduced life regeneration rate of targets per impale" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "enemy_life_regen_red_per_impale", v)
        return ParsedStatLine(s, "utility", "enemy_life_regen_red_per_impale", v)
    if not _RE_115_BMINIONS_B.search(sl) and (
        m_red := _RE_116_ENEMIES_HAVE_D_D_REDUCED_D_D_REDUCED.search(
            sl,
        )
    ):
        v = float(m_red.group(1) or m_red.group(2) or m_red.group(3))
        if _RE_117_REDUCED_CRITICAL_HIT_CHANCE_DAMAGE_B.search(sl):
            if _TOTEM_OR_COMPANION_COND_RE.search(sl):
                _add(buckets, "conditionals", "reduced_crit_dmg_taken_totem_cond", v)
                return ParsedStatLine(s, "conditionals", "reduced_crit_dmg_taken_totem_cond", v)
            _add(buckets, "defence", "reduced_crit_dmg_taken", v)
            return ParsedStatLine(s, "defence", "reduced_crit_dmg_taken", v)
        _add(buckets, "defence", "enemy_offence_debuff", v)
        return ParsedStatLine(s, "defence", "enemy_offence_debuff", v)
    if ("blood fever" in sl or ("corrupted blood" in sl and "enemies" in sl)) and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "enemy_blood_fever_cb_pct", v)
        return ParsedStatLine(s, "offence", "enemy_blood_fever_cb_pct", v)
    if "reduced armour break taken" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "armour_break_taken_red", v)
        return ParsedStatLine(s, "defence", "armour_break_taken_red", v)
    if (
        (_RE_118_REDUCED_MAGNITUDE_EFFECT_DURATION_OF.search(sl) and "you inflict" not in sl)
        or "reduced slowing potency of debuffs on you" in sl
        or "debuffs on you expire" in sl
        or "corrupted blood" in sl
        or ("reduced effect of" in sl and "on you" in sl)
    ) and (v := _extract_num(sl)) is not None:
        if "ignite" in sl:
            k = "ignite_on_you_red"
        elif "freeze" in sl:
            k = "freeze_on_you_red"
        elif "chill" in sl:
            k = "chill_on_you_red"
        elif "shock" in sl:
            k = "shock_on_you_red"
        elif "curse" in sl:
            k = "curse_on_you_red"
        elif "corrupted blood" in sl:
            k = "corrupted_blood_red"
        elif "slowing" in sl:
            k = "slow_potency_red"
        elif "expire" in sl:
            k = "debuff_expire_faster"
        else:
            k = "ailment_on_you_red"
        if _TOTEM_OR_COMPANION_COND_RE.search(sl):
            _add(buckets, "conditionals", f"{k}_totem_cond", v)
            return ParsedStatLine(s, "conditionals", f"{k}_totem_cond", v)
        _add(buckets, "defence", k, v)
        return ParsedStatLine(s, "defence", k, v)
    if (
        "recoup" not in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and _RE_119_TAKE_D_D_LESS_REDUCED_DAMAGE_D_D_RED.search(
            sl,
        )
        and (v := _extract_num(sl)) is not None
    ):
        if "physical damage reduction" in sl:
            _add(buckets, "defence", "phys_dr_pct", v)
            return ParsedStatLine(s, "defence", "phys_dr_pct", v)
        if "taken as" in sl:
            if "physical damage" in sl and "random element" in sl:
                k = "phys_taken_as_random_ele_pct"
            elif "physical damage" in sl and "taken as fire" in sl:
                k = "phys_taken_as_fire"
            elif "physical damage" in sl and "taken as cold" in sl:
                k = "phys_taken_as_cold"
            elif "physical damage" in sl and "taken as lightning" in sl:
                k = "phys_taken_as_light"
            elif "physical damage" in sl and "taken as chaos" in sl:
                k = "phys_taken_as_chaos"
            else:
                k = "damage_taken_shift_pct"
            _add(buckets, "defence", k, v)
            return ParsedStatLine(s, "defence", k, v)
        if "damage over time" in sl:
            k = "dot_taken_red_pct_recent" if "started taking damage over time" in sl else "dot_taken_red_pct"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "while dodge rolling" in sl:
            _add(buckets, "conditionals", "hit_dmg_taken_less_while_dodge_rolling", v)
            return ParsedStatLine(s, "conditionals", "hit_dmg_taken_less_while_dodge_rolling", v)
        _add(buckets, "defence", "damage_taken_red_pct", v)
        return ParsedStatLine(s, "defence", "damage_taken_red_pct", v)
    if (
        "after being damaged by an enemy hit" in sl
        and "take damage equal to" in sl
        and (m_pf := _RE_DELAYED_HIT_DMG_PCT.search(sl))
    ):
        v_pf = float(m_pf.group(1))
        _add(buckets, "downsides", "delayed_hit_damage_taken_pct", v_pf)
        return ParsedStatLine(s, "downsides", "delayed_hit_damage_taken_pct", v_pf)
    if _RE_120_TAKE_D_D_MORE_INCREASED_DAMAGE_HITS.search(sl) and (v := _extract_num(sl)) is not None:
        if ("enemies" in sl or "enemy" in sl) and "against you" not in sl and "you take" not in sl:
            if "enemies you mark" in sl:
                _add(buckets, "offence", "marked_enemy_dmg_taken_inc", v)
                return ParsedStatLine(s, "offence", "marked_enemy_dmg_taken_inc", v)
            _add(buckets, "offence", "enemy_dmg_taken_inc", v)
            return ParsedStatLine(s, "offence", "enemy_dmg_taken_inc", v)
        if "hits against you have" in sl and "more critical" in sl:
            _add(buckets, "downsides", "enemy_crit_dmg_more_pct", v)
            return ParsedStatLine(s, "downsides", "enemy_crit_dmg_more_pct", v)
        if "damage over time" in sl:
            k = "dot_taken_inc_pct_conditional" if "if you haven't started" in sl else "dot_taken_inc_pct"
            _add(buckets, "downsides", k, v)
            return ParsedStatLine(s, "downsides", k, v)
        _add(buckets, "downsides", "increased_damage_taken", v)
        return ParsedStatLine(s, "downsides", "increased_damage_taken", v)

    # 7. Explicit Player Downsides (Mana/Life Costs, Speed/Crit/Pool/Res/Duration Reductions)
    if "increased movement speed penalty" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "downsides", "ms_penalty_inc", v)
        return ParsedStatLine(s, "downsides", "ms_penalty_inc", v)
    if "sand disk" in sl and "reduced area of effect" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "downsides", "reduced_sand_disk_aoe", v)
        return ParsedStatLine(s, "downsides", "reduced_sand_disk_aoe", v)
    if "slower start of energy shield recharge" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "downsides", "slower_es_recharge_start", v)
        return ParsedStatLine(s, "downsides", "slower_es_recharge_start", v)
    if "damage taken bypasses energy shield" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "downsides", "damage_bypasses_es_pct", v)
        return ParsedStatLine(s, "downsides", "damage_bypasses_es_pct", v)
    if m := _RE_121_D_D_MORE_MANA_COST_OF_SKILLS.search(sl):
        v = float(m.group(1))
        k = "more_mana_cost_no_es" if "no energy shield" in sl else "more_mana_cost"
        _add(buckets, "downsides", k, v)
        return ParsedStatLine(s, "downsides", k, v)
    if m := _RE_122_D_D_INCREASED_MANA_COST_OF_SKILLS.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "mana_cost_inc", v)
        return ParsedStatLine(s, "downsides", "mana_cost_inc", v)
    if m := _RE_123_D_D_INCREASED_LIFE_COST_OF_SKILLS.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "life_cost_inc", v)
        return ParsedStatLine(s, "downsides", "life_cost_inc", v)
    if (
        (
            m := _RE_124_D_D_REDUCED_LESS_SKILL_SPEED_ATTACK.search(
                sl,
            )
        )
        and "penalty" not in sl
        and "cost" not in sl
        and "requirement" not in sl
        and "taken" not in sl
        and not _RE_ON_YOU_WORD.search(sl)
        and "of targets" not in sl
        and "enemies" not in sl.replace("freeze duration on enemies", "")
    ):
        v = float(m.group(1))
        if _NON_PLAYER_RECIPIENT_RE.search(sl):
            _add(buckets, "conditionals", "non_player_downside", v)
            return ParsedStatLine(s, "conditionals", "non_player_downside", v)
        op_kw = m.group(2)
        target_txt = m.group(3)
        k = f"{op_kw}_" + _RE_125_A_Z0_9.sub("_", target_txt).strip("_")
        if target_txt == "mana regeneration rate" and "while stationary" in sl:
            k = f"{op_kw}_mana_regeneration_rate_while_stationary"
        elif target_txt == "mana regeneration rate" and "while moving" in sl:
            k = f"{op_kw}_mana_regeneration_rate_while_moving"
        elif target_txt == "accuracy rating" and "while surrounded" in sl:
            k = f"{op_kw}_accuracy_rating_while_surrounded"
        elif target_txt == "accuracy rating" and "while moving" in sl:
            k = f"{op_kw}_accuracy_rating_while_moving"
        elif target_txt == "evasion rating" and "if you haven't been hit recently" in sl:
            k = f"{op_kw}_evasion_rating_if_not_hit_recently"
        elif target_txt == "evasion rating" and "if you have been hit recently" in sl:
            k = f"{op_kw}_evasion_rating_if_hit_recently"
        _add(buckets, "downsides", k, v)
        return ParsedStatLine(s, "downsides", k, v)
    if m := _RE_126_D_D_TO_FIRE_COLD_LIGHTNING_CHAOS_ALL.search(sl):
        v = float(m.group(1))
        if "per non-idol augment" in sl:
            k_mr = f"minus_{m.group(2).replace(' ', '_')}_res_per_non_idol_augment"
        else:
            k_mr = f"minus_{m.group(2).replace(' ', '_')}_res"
        _add(buckets, "downsides", k_mr, v)
        return ParsedStatLine(s, "downsides", k_mr, v)
    if m := _RE_127_D_D_TO_AMOUNT_OF_DAMAGE_PREVENTED_BY.search(sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "deflect_dr_penalty", v)
        return ParsedStatLine(s, "downsides", "deflect_dr_penalty", v)
    if sl == "you deal no damage over time":
        _add(buckets, "downsides", "no_damage_over_time", 1.0)
        return ParsedStatLine(s, "downsides", "no_damage_over_time", 1.0)
    if "ignites you cause are reflected back to you" in sl:
        _add(buckets, "downsides", "self_ignite_reflect", 1.0)
        return ParsedStatLine(s, "downsides", "self_ignite_reflect", 1.0)
    if sl == "movement speed bonus from sprinting is halved":
        _add(buckets, "downsides", "sprint_ms_halved", 1.0)
        return ParsedStatLine(s, "downsides", "sprint_ms_halved", 1.0)
    if m := _RE_128_LOSE_D_D_DEFILER.search(sl):
        v = float(m.group(1))
        _add(buckets, "downsides", "lose_defiler_on_phys_hit", v)
        return ParsedStatLine(s, "downsides", "lose_defiler_on_phys_hit", v)
    if m := _RE_129_LEECH_LIFE_MANA_D_D_LESS_QUICKLY.search(sl):
        v = float(m.group(2))
        k = f"less_{m.group(1)}_leech_speed_pct"
        _add(buckets, "downsides", k, v)
        return ParsedStatLine(s, "downsides", k, v)
    if m := _RE_130_LEECH_LIFE_MANA_D_D_SLOWER.search(sl):
        v = float(m.group(2))
        k = f"slower_{m.group(1)}_leech_pct"
        _add(buckets, "downsides", k, v)
        return ParsedStatLine(s, "downsides", k, v)
    if m := _RE_131_D_D_FASTER_START_OF_INHERENT_RAGE_LO.search(
        sl,
    ):
        v = _extract_num(sl)
        if v is not None:
            _add(buckets, "downsides", "mechanic_downside", v)
            return ParsedStatLine(s, "downsides", "mechanic_downside", v)

    # 8. Penetration & Exposure (BEFORE resistances so `Penetrates X% of Enemy Elemental Resistances` is ALWAYS offence!)
    if "penetrate" in sl:
        v = _extract_num(sl)
        if v is not None:
            if "requires glory in the past" in sl:
                _add(buckets, "conditionals", "pen_ele_per_glory_skill_6s", v)
                return ParsedStatLine(s, "conditionals", "pen_ele_per_glory_skill_6s", v)
            if "elemental" in sl:
                k = "pen_ele"
            elif "fire" in sl:
                k = "pen_fire"
            elif "cold" in sl:
                k = "pen_cold"
            elif "lightning" in sl:
                k = "pen_light"
            elif "chaos" in sl:
                k = "pen_chaos"
            else:
                k = "pen_ele"
            _add(buckets, "offence", k, v)
            return ParsedStatLine(s, "offence", k, v)
    if "exposure you inflict does not expire" in sl:
        _add(buckets, "offence", "exposure_no_expire", 1.0)
        return ParsedStatLine(s, "offence", "exposure_no_expire", 1.0)
    if "duration of ailments against enemies with exposure" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "ailment_dur_vs_exposed", v)
        return ParsedStatLine(s, "offence", "ailment_dur_vs_exposed", v)
    if "chance to inflict ailments against enemies with exposure" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "ailment_chance_vs_exposed", v)
        return ParsedStatLine(s, "offence", "ailment_chance_vs_exposed", v)
    if "exposure you inflict lowers resistances by an additional" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "exposure_extra_res_red", v)
        return ParsedStatLine(s, "offence", "exposure_extra_res_red", v)
    if "exposure effect" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "exposure_effect", v)
        return ParsedStatLine(s, "offence", "exposure_effect", v)
    if "ignore" in sl and "resistance" in sl:
        _add(buckets, "offence", "ignore_enemy_res", 1.0)
        return ParsedStatLine(s, "offence", "ignore_enemy_res", 1.0)
    if ("resistance values as inverted" in sl or ("treat enemy monster" in sl and "inverted" in sl)) and (
        v := _extract_num(sl)
    ) is not None:
        _add(buckets, "offence", "invert_ele_res_chance", v)
        return ParsedStatLine(s, "offence", "invert_ele_res_chance", v)
    if m := _RE_132_D_TO_LEVEL_OF_ALL_COLD_FIRE_LIGHTNIN.search(sl):
        v = float(m.group(1))
        k = f"{m.group(2)}_skill_level_bonus"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if m := _RE_133_D_TO_LEVEL_OF_ALL_SKILLS.search(sl):
        v = float(m.group(1))
        _add(buckets, "offence", "skill_level_bonus", v)
        return ParsedStatLine(s, "offence", "skill_level_bonus", v)
    if m := _RE_134_D_D_TO_QUALITY_OF_ALL_SKILLS.search(sl):
        v = float(m.group(1))
        _add(buckets, "offence", "skill_quality_bonus", v)
        return ParsedStatLine(s, "offence", "skill_quality_bonus", v)
    if "ready stance" in sl and "echo" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "ready_stance_echo_chance", v)
        return ParsedStatLine(s, "offence", "ready_stance_echo_chance", v)
    if m := _RE_135_D_D_LIFE_PER_D_STRENGTH_DEXTERITY_IN.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "defence", f"life_per_{m.group(3)[:3]}", v)
        return ParsedStatLine(s, "defence", f"life_per_{m.group(3)[:3]}", v)
    if "buffs on you expire" in sl and "slower" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "buff_slower_expiry", v)
        return ParsedStatLine(s, "utility", "buff_slower_expiry", v)

    # 9. Attributes
    if m := _RE_136_D_TO_ALL_ATTRIBUTES.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "str", v)
        _add(buckets, "attributes", "dex", v)
        _add(buckets, "attributes", "int", v)
        return ParsedStatLine(s, "attributes", "all_attributes", v)
    if m := _RE_137_D_TO_STRENGTH_AND_DEXTERITY.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "str", v)
        _add(buckets, "attributes", "dex", v)
        return ParsedStatLine(s, "attributes", "str_dex", v)
    if m := _RE_138_D_TO_DEXTERITY_AND_INTELLIGENCE.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "dex", v)
        _add(buckets, "attributes", "int", v)
        return ParsedStatLine(s, "attributes", "dex_int", v)
    if m := _RE_139_D_TO_STRENGTH_AND_INTELLIGENCE.fullmatch(sl):
        v = float(m.group(1))
        _add(buckets, "attributes", "str", v)
        _add(buckets, "attributes", "int", v)
        return ParsedStatLine(s, "attributes", "str_int", v)
    if m := _RE_140_D_TO_STRENGTH_DEXTERITY_INTELLIGENCE.fullmatch(sl):
        v = float(m.group(1))
        k = m.group(2)[:3]
        _add(buckets, "attributes", k, v)
        return ParsedStatLine(s, "attributes", k, v)
    if m := _RE_141_D_D_INCREASED_ATTRIBUTES_STRENGTH_DE.search(sl):
        v = float(m.group(1))
        k = "pct_attr" if m.group(2) == "attributes" else f"pct_{m.group(2)[:3]}"
        _add(buckets, "attributes", k, v)
        return ParsedStatLine(s, "attributes", k, v)
    if (
        "attribute requirements" in sl
        or "strength requirements" in sl
        or "dexterity requirements" in sl
        or "intelligence requirements" in sl
    ) and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "attr_req_red_pct", v)
        return ParsedStatLine(s, "utility", "attr_req_red_pct", v)

    # 9b. Strictly scoped Archon conditional lines MUST match BEFORE generic Resistances/Sustain/Defences
    # so conditional Archon lines (e.g. 41394 Invigorating Archon "+20% to all Elemental Resistances while
    # you have an Archon buff", 43633 Energising Archon "20% faster start of Energy Shield Recharge while
    # you have an Archon buff") NEVER leak into unconditional fire_res/cold_res/light_res or faster_es_recharge_start.
    if "archon" in sl:
        if "no recovery period" in sl:
            _add(buckets, "utility", "dominion_no_recovery", 1.0)
            return ParsedStatLine(s, "utility", "dominion_no_recovery", 1.0)
        if "less effect of archon buffs" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "downsides", "archon_less_effect", v)
            return ParsedStatLine(s, "downsides", "archon_less_effect", v)
        if "recovery period expires" in sl and (v := _extract_num(sl)) is not None:
            if "slower" in sl:
                _add(buckets, "downsides", "archon_rec_slower", v)
                return ParsedStatLine(s, "downsides", "archon_rec_slower", v)
            _add(buckets, "utility", "archon_rec_faster", v)
            return ParsedStatLine(s, "utility", "archon_rec_faster", v)
        if "effect of archon buffs" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "offence", "archon_effect_inc", v)
            return ParsedStatLine(s, "offence", "archon_effect_inc", v)
        if "archon buff duration" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "utility", "archon_dur_inc", v)
            return ParsedStatLine(s, "utility", "archon_dur_inc", v)
        if "critical damage bonus" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "offence", "archon_crit_multi", v)
            return ParsedStatLine(s, "offence", "archon_crit_multi", v)
        if "elemental resistances" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "defence", "archon_all_res", v)
            return ParsedStatLine(s, "defence", "archon_all_res", v)
        if "movement speed" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "utility", "archon_move_speed", v)
            return ParsedStatLine(s, "utility", "archon_move_speed", v)
        if "energy shield recharge" in sl and "faster" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "defence", "archon_es_start", v)
            return ParsedStatLine(s, "defence", "archon_es_start", v)
        if "immune to" in sl:
            _add(buckets, "defence", "archon_ailment_immune", 1.0)
            return ParsedStatLine(s, "defence", "archon_ailment_immune", 1.0)
        if "gain elemental archon" in sl:
            _add(buckets, "offence", "ele_archon_trigger", 1.0)
            return ParsedStatLine(s, "offence", "ele_archon_trigger", 1.0)

    # 10. Resistances & Max Resistances (check self-ailment & conditional max res BEFORE unconditional max res!)
    if m_self_ail := _RE_142_BWHILE_IGNITED_BLEEDING_SHOCKED_CHIL.search(sl):
        ail = m_self_ail.group(1)
        if (v := _extract_num(sl)) is not None:
            if "maximum" in sl and "resistance" in sl:
                for el, ek in (("fire", "fire"), ("cold", "cold"), ("lightning", "light"), ("chaos", "chaos")):
                    if el in sl:
                        k = f"max_{ek}_res_while_{ail}"
                        _add(buckets, "conditionals", k, v)
                        return ParsedStatLine(s, "conditionals", k, v)
            if "armour" in sl:
                k = f"armour_flat_while_{ail}" if (sl.startswith("+") and "%" not in sl) else f"armour_while_{ail}"
                _add(buckets, "conditionals", k, v)
                return ParsedStatLine(s, "conditionals", k, v)
            if "damage" in sl:
                dmg_el = (
                    "fire"
                    if "fire" in sl
                    else (
                        "cold"
                        if "cold" in sl
                        else (
                            "light"
                            if "lightning" in sl
                            else ("chaos" if "chaos" in sl else ("phys" if "physical" in sl else "generic"))
                        )
                    )
                )
                k = f"inc_{dmg_el}_dmg_while_{ail}"
                _add(buckets, "conditionals", k, v)
                return ParsedStatLine(s, "conditionals", k, v)
            if "mana regeneration" in sl:
                k = f"mana_regen_while_{ail}"
                _add(buckets, "conditionals", k, v)
                return ParsedStatLine(s, "conditionals", k, v)
            if "life regeneration" in sl:
                k = f"life_regen_while_{ail}"
                _add(buckets, "conditionals", k, v)
                return ParsedStatLine(s, "conditionals", k, v)
    if "maximum resistances" in sl and "elemental damage type" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "max_ele_res_if_hit_recently", v)
        return ParsedStatLine(s, "conditionals", "max_ele_res_if_hit_recently", v)
    if (
        "maximum" in sl
        and "resistance" in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        if _RE_143_PER_D_RED_GREEN_BLUE_SUPPORT_GEMS_SO.search(sl):
            for el, ek in (("fire", "fire"), ("cold", "cold"), ("lightning", "light"), ("chaos", "chaos")):
                if el in sl:
                    k = f"max_{ek}_res_per_supports"
                    _add(buckets, "conditionals", k, v)
                    return ParsedStatLine(s, "conditionals", k, v)
        if "if you have at least" in sl and "support gems socketed" in sl:
            if "all" in sl and "elemental" in sl:
                _add(buckets, "conditionals", "max_fire_res_if_supports", v)
                _add(buckets, "conditionals", "max_cold_res_if_supports", v)
                _add(buckets, "conditionals", "max_light_res_if_supports", v)
                return ParsedStatLine(s, "conditionals", "all_max_ele_res_if_supports", v)
            for el, ek in (("fire", "fire"), ("cold", "cold"), ("lightning", "light"), ("chaos", "chaos")):
                if el in sl:
                    k = f"max_{ek}_res_if_supports"
                    _add(buckets, "conditionals", k, v)
                    return ParsedStatLine(s, "conditionals", k, v)
        if "all" in sl and "elemental" in sl:
            _add(buckets, "defence", "max_fire_res", v)
            _add(buckets, "defence", "max_cold_res", v)
            _add(buckets, "defence", "max_light_res", v)
            return ParsedStatLine(s, "defence", "all_max_ele_res", v)
        for el, k in (
            ("fire", "max_fire_res"),
            ("cold", "max_cold_res"),
            ("lightning", "max_light_res"),
            ("chaos", "max_chaos_res"),
        ):
            if el in sl:
                _add(buckets, "defence", k, v)
                return ParsedStatLine(s, "defence", k, v)
    if (
        "resistance" in sl
        and "damage over time" not in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and ("+" in sl or "increased" in sl or "equal to" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        if "banner" in sl or "for affected targets" in sl:
            k = "banner_all_ele_res" if "all elemental" in sl else "banner_res"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if _TOTEM_OR_COMPANION_COND_RE.search(sl):
            _add(buckets, "conditionals", "res_totem_cond", v)
            return ParsedStatLine(s, "conditionals", "res_totem_cond", v)
        if "all elemental" in sl:
            _add(buckets, "defence", "fire_res", v)
            _add(buckets, "defence", "cold_res", v)
            _add(buckets, "defence", "light_res", v)
            return ParsedStatLine(s, "defence", "all_ele_res", v)
        if "fire" in sl:
            _add(buckets, "defence", "fire_res", v)
            return ParsedStatLine(s, "defence", "fire_res", v)
        if "cold" in sl:
            _add(buckets, "defence", "cold_res", v)
            return ParsedStatLine(s, "defence", "cold_res", v)
        if "lightning" in sl:
            _add(buckets, "defence", "light_res", v)
            return ParsedStatLine(s, "defence", "light_res", v)
        if "chaos" in sl:
            _add(buckets, "defence", "chaos_res", v)
            return ParsedStatLine(s, "defence", "chaos_res", v)

    # 10b. Attribute travel-node replacement mechanics (`Traveller's Wisdom` 46454)
    if "attribute passive skills can instead grant" in sl and (v := _extract_num(sl)) is not None:
        if "damage" in sl:
            _add(buckets, "utility", "travel_node_alt_damage_pct", v)
            return ParsedStatLine(s, "utility", "travel_node_alt_damage_pct", v)
        if "cost efficiency" in sl:
            _add(buckets, "utility", "travel_node_alt_cost_eff_pct", v)
            return ParsedStatLine(s, "utility", "travel_node_alt_cost_eff_pct", v)
        _add(buckets, "utility", "travel_node_alt_defences_pct", v)
        return ParsedStatLine(s, "utility", "travel_node_alt_defences_pct", v)

    # 11. Sustain (Recoup, Leech, Regen, ES Recharge, Flasks, Cost Efficiency, Spirit/Reservation)
    if "recoup" in sl and "shade" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "sustain", "shade_dmg_recoup_life", v)
        return ParsedStatLine(s, "sustain", "shade_dmg_recoup_life", v)
    if "recoup" in sl and not _NON_PLAYER_RECIPIENT_RE.search(sl) and (v := _extract_num(sl)) is not None:
        if "speed of recoup" in sl or "recoup effects" in sl:
            _add(buckets, "sustain", "recoup_speed_pct", v)
            return ParsedStatLine(s, "sustain", "recoup_speed_pct", v)
        if "deflected" in sl and "life" in sl:
            _add(buckets, "sustain", "deflected_recoup_life", v)
            return ParsedStatLine(s, "sustain", "deflected_recoup_life", v)
        if "per monster power" in sl and "energy shield" in sl:
            _add(buckets, "conditionals", "phys_prevented_es_recoup_per_power", v)
            return ParsedStatLine(s, "conditionals", "phys_prevented_es_recoup_per_power", v)
        if "while channelling" in sl and "life" in sl:
            _add(buckets, "conditionals", "life_recoup_while_channelling_pct", v)
            return ParsedStatLine(s, "conditionals", "life_recoup_while_channelling_pct", v)
        if "physical damage prevented" in sl and "life" in sl:
            _add(buckets, "sustain", "phys_prevented_life_recoup_pct", v)
            return ParsedStatLine(s, "sustain", "phys_prevented_life_recoup_pct", v)
        if "physical damage taken" in sl and "life" in sl:
            _add(buckets, "sustain", "phys_life_recoup_pct", v)
            return ParsedStatLine(s, "sustain", "phys_life_recoup_pct", v)
        if "elemental damage taken" in sl and "life" in sl and "energy shield" not in sl and "mana" not in sl:
            _add(buckets, "sustain", "ele_life_recoup_pct", v)
            return ParsedStatLine(s, "sustain", "ele_life_recoup_pct", v)
        if (
            profile.uses_es
            and "elemental damage taken" in sl
            and "energy shield" in sl
            and "life" not in sl
            and "mana" not in sl
        ):
            _add(buckets, "sustain", "ele_es_recoup_pct", v)
            return ParsedStatLine(s, "sustain", "ele_es_recoup_pct", v)
        # Multi-resource recoup (e.g., Glazed Flesh: Life, Mana and Energy Shield)
        matched_any = False
        if "life" in sl:
            _add(buckets, "sustain", "life_recoup_pct", v)
            matched_any = True
        if "mana" in sl and profile.uses_mana:
            _add(buckets, "sustain", "mana_recoup_pct", v)
            matched_any = True
        if "energy shield" in sl and profile.uses_es:
            _add(buckets, "sustain", "es_recoup_pct", v)
            matched_any = True
        if matched_any:
            return ParsedStatLine(s, "sustain", "life_recoup_pct" if "life" in sl else "es_recoup_pct", v)
    if (
        "cost efficiency" in sl
        or "reduced mana cost" in sl
        or "reduced life cost" in sl
        or "reduced skill cost" in sl
        or ("cost of skills" in sl and "more " not in sl and "increased " not in sl)
    ) and (v := _extract_num(sl)) is not None:
        if "used by totems" in sl or "totem" in sl:
            k_tot = "totem_mana_cost_eff" if "mana" in sl else "totem_cost_eff"
            _add(buckets, "conditionals", k_tot, v)
            return ParsedStatLine(s, "conditionals", k_tot, v)
        if "of marks" in sl or "mark skills" in sl:
            k = "mark_mana_cost_eff"
        elif "of attacks" in sl or "attack" in sl:
            k = (
                "attack_cost_eff_used_mflask_8s"
                if "used a mana flask in the past 8 seconds" in sl
                else "attack_cost_efficiency"
            )
        elif "mana" in sl:
            if "while on low mana" in sl or "on low mana" in sl:
                _add(buckets, "conditionals", "mana_cost_eff_low_mana", v)
                return ParsedStatLine(s, "conditionals", "mana_cost_eff_low_mana", v)
            k = "mana_cost_eff"
        else:
            k = "cost_efficiency"
        _add(buckets, "sustain", k, v)
        return ParsedStatLine(s, "sustain", k, v)
    if m := _RE_144_D_D_OF_SKILL_MANA_COSTS_CONVERTED_TO.search(sl):
        v = float(m.group(1))
        if "if you've used a life flask" in sl:
            _add(buckets, "conditionals", "mana_cost_converted_to_life_if_life_flask_recent", v)
            return ParsedStatLine(s, "conditionals", "mana_cost_converted_to_life_if_life_flask_recent", v)
        _add(buckets, "sustain", "mana_cost_converted_to_life", v)
        return ParsedStatLine(s, "sustain", "mana_cost_converted_to_life", v)
    if ("reservation efficiency" in sl or "spirit" in sl) and (v := _extract_num(sl)) is not None:
        if "totems reserve" in sl and "spirit" in sl:
            _add(buckets, "downsides", "totem_spirit_reservation_cost", v)
            return ParsedStatLine(s, "downsides", "totem_spirit_reservation_cost", v)
        if _RE_145_B_REDUCED_LESS_B.search(sl) and "reservation efficiency" in sl:
            k_ds = (
                "reduced_minion_res_eff"
                if ("minion" in sl and "non-minion" not in sl)
                else "reduced_spirit_reservation_efficiency_of_skills"
            )
            _add(buckets, "downsides", k_ds, v)
            return ParsedStatLine(s, "downsides", k_ds, v)
        if _RE_145_B_REDUCED_LESS_B.search(sl) and "spirit" in sl:
            k_ds = "less_spirit" if "less" in sl else "reduced_spirit"
            _add(buckets, "downsides", k_ds, v)
            return ParsedStatLine(s, "downsides", k_ds, v)
        if "per idol" in sl and "reservation efficiency" in sl:
            _add(buckets, "conditionals", "spirit_res_eff_per_idol", v)
            return ParsedStatLine(s, "conditionals", "spirit_res_eff_per_idol", v)
        if ("minion skills" in sl or "of minion" in sl) and "non-minion" not in sl and "reservation efficiency" in sl:
            _add(buckets, "conditionals", "minion_res_eff", v)
            return ParsedStatLine(s, "conditionals", "minion_res_eff", v)
        if ("companion skills" in sl or "of companion" in sl) and "reservation efficiency" in sl:
            k_cr = "companion_res_eff_more" if "more " in sl else "companion_res_eff"
            _add(buckets, "conditionals", k_cr, v)
            return ParsedStatLine(s, "conditionals", k_cr, v)
        if "herald" in sl:
            k = "herald_res_eff"
        elif "reservation" in sl:
            k = "spirit_res_eff"
        elif "%" in sl and "increased" in sl:
            k = "inc_spirit"
        elif "spirit" in sl and ("+" in sl or "to maximum spirit" in sl or "to spirit" in sl):
            k = "spirit_flat"
        else:
            k = ""
        if k:
            _add(buckets, "sustain", k, v)
            return ParsedStatLine(s, "sustain", k, v)
    if "chance to gain arcane surge when you deal a critical hit" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "sustain", "arcane_surge_on_crit_chance", v)
        return ParsedStatLine(s, "sustain", "arcane_surge_on_crit_chance", v)
    if "mana flask effects are not removed when unreserved mana is filled" in sl:
        _add(buckets, "sustain", "mana_flask_persists_at_full", 1.0)
        return ParsedStatLine(s, "sustain", "mana_flask_persists_at_full", 1.0)
    if "gain onslaught when you use a flask" in sl:
        _add(buckets, "offence", "onslaught_on_flask", 1.0)
        return ParsedStatLine(s, "offence", "onslaught_on_flask", 1.0)
    if "vampirically boosted after using a life flask" in sl:
        _add(buckets, "offence", "vampiric_boost_on_life_flask", 1.0)
        return ParsedStatLine(s, "offence", "vampiric_boost_on_life_flask", 1.0)
    if "flask" in sl and (
        "recovery" in sl
        or "charges" in sl
        or "duration" in sl
        or "effect of flasks" in sl
        or "flask effect" in sl
        or "recover " in sl
    ):
        if m_g := _RE_146_GRANT_GUARD_FOR_D_D_SECONDS_EQUAL_TO.search(sl):
            gv = float(m_g.group(1))
            _add(buckets, "defence", "life_flask_guard_pct", gv)
            return ParsedStatLine(s, "defence", "life_flask_guard_pct", gv)
        if m_mg := _RE_147_USING_A_MANA_FLASK_GRANTS_GUARD_EQUA.search(sl):
            gv = float(m_mg.group(1))
            _add(buckets, "defence", "mana_flask_guard_pct", gv)
            return ParsedStatLine(s, "defence", "mana_flask_guard_pct", gv)
        v = _extract_num(sl)
        if v is not None:
            if "recover " in sl and "maximum life" in sl and "when you use a mana flask" in sl:
                _add(buckets, "conditionals", "life_recover_pct_on_mana_flask", v)
                return ParsedStatLine(s, "conditionals", "life_recover_pct_on_mana_flask", v)
            if "used a mana flask in the past 8 seconds" in sl and (
                "mana recovery rate" in sl or "mana regeneration rate" in sl
            ):
                _add(buckets, "sustain", "mreg_used_mflask_8s", v)
                return ParsedStatLine(s, "sustain", "mreg_used_mflask_8s", v)
            if "more recovery from flasks" in sl:
                _add(buckets, "sustain", "more_flask_recovery_pct", v)
                return ParsedStatLine(s, "sustain", "more_flask_recovery_pct", v)
            if "applied instantly" in sl and "low life" in sl:
                _add(buckets, "conditionals", "life_flask_instant_low_life_pct", v)
                return ParsedStatLine(s, "conditionals", "life_flask_instant_low_life_pct", v)
            if "of mana recovery from flasks also applies to life" in sl:
                _add(buckets, "sustain", "flask_mana_rec_to_life_pct", v)
                return ParsedStatLine(s, "sustain", "flask_mana_rec_to_life_pct", v)
            if "of life recovery from flasks also applies to mana" in sl:
                _add(buckets, "sustain", "life_flask_rec_to_mana_pct", v)
                return ParsedStatLine(s, "sustain", "life_flask_rec_to_mana_pct", v)
            if "not consume charges" in sl:
                k = "flask_no_consume_chance"
            elif "charges per second" in sl:
                if "less than" in sl and "mana flask" in sl:
                    _add(buckets, "conditionals", "mana_flask_low_charges_per_s", v)
                    return ParsedStatLine(s, "conditionals", "mana_flask_low_charges_per_s", v)
                k = "mana_flask_charges_per_s" if "mana flask" in sl else "life_flask_charges_per_s"
            elif "charges gained" in sl:
                if "mana flask" in sl:
                    k = "mana_flask_charges_gained_inc"
                elif "life flask" in sl:
                    k = "life_flask_charges_gained_inc"
                else:
                    k = "flask_charges_gained_inc"
            elif "charges used" in sl:
                k = "flask_charges_used_red"
            elif "duration" in sl:
                k = "flask_duration_inc"
            elif "while you have an active charm" in sl:
                if "life" in sl:
                    _add(buckets, "conditionals", "flask_life_rec_active_charm", v)
                if "mana" in sl and profile.uses_mana:
                    _add(buckets, "conditionals", "flask_mana_rec_active_charm", v)
                return ParsedStatLine(
                    s,
                    "conditionals",
                    "flask_mana_rec_active_charm"
                    if ("mana" in sl and profile.uses_mana)
                    else "flask_life_rec_active_charm",
                    v,
                )
            elif "used when on low life" in sl and "life" in sl:
                _add(buckets, "conditionals", "flask_life_rec_low_life_inc", v)
                return ParsedStatLine(s, "conditionals", "flask_life_rec_low_life_inc", v)
            elif "life and mana" in sl:
                if "recovery rate" in sl:
                    _add(buckets, "sustain", "flask_life_rec_rate_inc", v)
                    if profile.uses_mana:
                        _add(buckets, "sustain", "flask_mana_rec_rate_inc", v)
                    return ParsedStatLine(s, "sustain", "flask_life_rec_rate_inc", v)
                _add(buckets, "sustain", "flask_life_rec_inc", v)
                if profile.uses_mana:
                    _add(buckets, "sustain", "flask_mana_rec_inc", v)
                return ParsedStatLine(s, "sustain", "flask_life_rec_inc", v)
            elif "require consuming" in sl and "charges" in sl:
                _add(buckets, "conditionals", "grenade_mana_flask_charge_cost", v)
                return ParsedStatLine(s, "conditionals", "grenade_mana_flask_charge_cost", v)
            elif "mana" in sl:
                k = "flask_mana_rec_rate_inc" if "recovery rate" in sl else "flask_mana_rec_inc"
            elif "life" in sl:
                k = "flask_life_rec_rate_inc" if "recovery rate" in sl else "flask_life_rec_inc"
            else:
                k = "flask_recovery_rate_inc" if "recovery rate" in sl else "flask_rec_inc"
            _add(buckets, "sustain", k, v)
            return ParsedStatLine(s, "sustain", k, v)
    if (
        "evasion" in sl
        and "if energy shield recharge has started in the past" in sl
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "evasion_if_es_recharge_2s", v)
        return ParsedStatLine(s, "conditionals", "evasion_if_es_recharge_2s", v)
    if m := _RE_148_D_D_SECONDS_TO_BASE_CURRENT_ENERGY_S.search(sl):
        v = float(m.group(1))
        if "per combo" in sl or "when using skills" in sl:
            _add(buckets, "conditionals", "es_recharge_delay_red_per_combo", v)
            return ParsedStatLine(s, "conditionals", "es_recharge_delay_red_per_combo", v)
        if "when you enter stealth" in sl or "in stealth" in sl:
            _add(buckets, "conditionals", "es_recharge_delay_flat_red_on_stealth", v)
            return ParsedStatLine(s, "conditionals", "es_recharge_delay_flat_red_on_stealth", v)
        _add(buckets, "sustain", "es_recharge_delay_flat_red", v)
        return ParsedStatLine(s, "sustain", "es_recharge_delay_flat_red", v)
    if "energy shield recharge" in sl and (v := _extract_num(sl)) is not None:
        if "faster start" in sl:
            if "stunned recently" in sl:
                _add(buckets, "conditionals", "faster_es_recharge_if_stunned_recently", v)
                return ParsedStatLine(s, "conditionals", "faster_es_recharge_if_stunned_recently", v)
            k = "faster_es_recharge_not_full_life" if "not on full life" in sl else "faster_es_recharge_start"
        elif "while on low" in sl or "low energy shield" in sl:
            _add(buckets, "conditionals", "es_recharge_rate_more_low_es", v)
            return ParsedStatLine(s, "conditionals", "es_recharge_rate_more_low_es", v)
        elif "more" in sl:
            _add(buckets, "conditionals", "es_recharge_rate_more", v)
            return ParsedStatLine(s, "conditionals", "es_recharge_rate_more", v)
        else:
            k = "es_recharge_rate"
        _add(buckets, "sustain", k, v)
        return ParsedStatLine(s, "sustain", k, v)
    if "while leeching" in sl and (v := _extract_num(sl)) is not None:
        if "attack speed" in sl:
            k = "attack_speed_while_leeching"
        elif "armour" in sl and "evasion" in sl:
            k = "ar_ev_while_leeching"
        elif "armour" in sl:
            k = "armour_while_leeching"
        elif "evasion" in sl:
            k = "evasion_while_leeching"
        else:
            k = "inc_dmg_while_leeching"
        _add(buckets, "conditionals", k, v)
        return ParsedStatLine(s, "conditionals", k, v)
    if "leech" in sl and (v := _extract_num(sl)) is not None:
        if "while readied" in sl:
            _add(buckets, "conditionals", "inc_leech_while_readied", v)
            return ParsedStatLine(s, "conditionals", "inc_leech_while_readied", v)
        if "if you've used a life flask" in sl and "life" in sl and "instant" not in sl and "mana" not in sl:
            _add(buckets, "conditionals", "inc_life_leeched_if_life_flask_recent", v)
            return ParsedStatLine(s, "conditionals", "inc_life_leeched_if_life_flask_recent", v)
        if "thorns" in sl:
            _add(buckets, "conditionals", "thorns_life_leech_pct", v)
            return ParsedStatLine(s, "conditionals", "thorns_life_leech_pct", v)
        if "more amount of life leeched" in sl:
            _add(buckets, "sustain", "more_life_leeched_pct", v)
            return ParsedStatLine(s, "sustain", "more_life_leeched_pct", v)
        if "instant" in sl:
            k = "instant_leech_pct"
        elif "faster" in sl:
            k = "mana_leech_speed_pct" if "mana" in sl else "life_leech_speed_pct"
        elif "mana" in sl:
            k = "inc_mana_leeched"
        else:
            k = "inc_life_leeched"
        _add(buckets, "sustain", k, v)
        return ParsedStatLine(s, "sustain", k, v)
    if "regenerate" in sl and "rage" in sl and "spent recently" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "rage_regen_per_4_spent_recently", v)
        return ParsedStatLine(s, "conditionals", "rage_regen_per_4_spent_recently", v)
    if (
        ("regeneration" in sl or "regenerate " in sl)
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and not _RE_149_B_REDUCED_LESS_ENEMIES_B.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        if "collected a remnant recently" in sl:
            if "mana" in sl:
                _add(buckets, "conditionals", "mana_regen_pct_max_if_remnant_recent", v)
                return ParsedStatLine(s, "conditionals", "mana_regen_pct_max_if_remnant_recent", v)
            if "life" in sl:
                _add(buckets, "conditionals", "life_regen_pct_recent_remnant", v)
                return ParsedStatLine(s, "conditionals", "life_regen_pct_recent_remnant", v)
        if "when stunned" in sl and "life" in sl:
            _add(buckets, "conditionals", "life_regen_on_stun_pct", v)
            return ParsedStatLine(s, "conditionals", "life_regen_on_stun_pct", v)
        if "mana" in sl:
            if "in stealth" in sl:
                k = "stealth_mana_regen"
            elif "full life" in sl:
                k = "mreg_on_full_life"
            elif "not on low mana" in sl:
                k = "mreg_not_low_mana"
            elif "shocked an enemy recently" in sl:
                # tree-1.0.0.json 23764. Never fund unconditional sustain with a recent Shock.
                _add(buckets, "conditionals", "mreg_shocked_recently", v)
                return ParsedStatLine(s, "conditionals", "mreg_shocked_recently", v)
            elif "while stationary" in sl:
                _add(buckets, "conditionals", "mana_regen_pct_while_stationary", v)
                return ParsedStatLine(s, "conditionals", "mana_regen_pct_while_stationary", v)
            elif "while moving" in sl:
                _add(buckets, "conditionals", "mana_regen_pct_while_moving", v)
                return ParsedStatLine(s, "conditionals", "mana_regen_pct_while_moving", v)
            elif "per hazard" in sl or "in the past" in sl:
                _add(buckets, "conditionals", "mana_regen_pct_per_hazard_8s", v)
                return ParsedStatLine(s, "conditionals", "mana_regen_pct_per_hazard_8s", v)
            elif "maximum life" in sl and ("of maximum life" in sl or "equal to" in sl):
                _add(buckets, "conditionals", "mana_regen_pct_max_life", v)
                return ParsedStatLine(s, "conditionals", "mana_regen_pct_max_life", v)
            elif "for each minion" in sl or "per minion" in sl:
                _add(buckets, "conditionals", "regen_rate_per_minion", v)
                return ParsedStatLine(s, "conditionals", "regen_rate_per_minion", v)
            else:
                k = "mana_regen_pct"
        elif "energy shield" in sl:
            k = "es_regen_pct"
        elif "rage" in sl:
            if "allies" in sl or "recently" in sl:
                _add(buckets, "conditionals", "allies_rage_regen_cond", v)
                return ParsedStatLine(s, "conditionals", "allies_rage_regen_cond", v)
            k = "rage_regen_s"
        elif "of maximum life per second" in sl:
            if "if you've used a life flask" in sl:
                _add(buckets, "conditionals", "life_regen_pct_if_life_flask_recent", v)
                return ParsedStatLine(s, "conditionals", "life_regen_pct_if_life_flask_recent", v)
            if "while stationary" in sl:
                _add(buckets, "conditionals", "life_regen_pct_while_stationary", v)
                return ParsedStatLine(s, "conditionals", "life_regen_pct_while_stationary", v)
            if "while affected by" in sl:
                _add(buckets, "conditionals", "life_regen_pct_while_ailment", v)
                return ParsedStatLine(s, "conditionals", "life_regen_pct_while_ailment", v)
            if "while surrounded" in sl:
                _add(buckets, "sustain", "life_regen_pct_while_surrounded", v)
                return ParsedStatLine(s, "sustain", "life_regen_pct_while_surrounded", v)
            if "while on low life" in sl:
                _add(buckets, "sustain", "life_regen_pct_while_low_life", v)
                return ParsedStatLine(s, "sustain", "life_regen_pct_while_low_life", v)
            if "if you have been hit recently" in sl or "if you've been hit recently" in sl:
                _add(buckets, "sustain", "life_regen_pct_if_hit_recently", v)
                return ParsedStatLine(s, "sustain", "life_regen_pct_if_hit_recently", v)
            if _TOTEM_OR_COMPANION_COND_RE.search(sl):
                _add(buckets, "conditionals", "life_regen_pct_totem_cond", v)
                return ParsedStatLine(s, "conditionals", "life_regen_pct_totem_cond", v)
            k = "life_regen_pct"
        elif "used a life flask" in sl:
            _add(buckets, "conditionals", "inc_life_regen_rate_if_life_flask_recent", v)
            return ParsedStatLine(s, "conditionals", "inc_life_regen_rate_if_life_flask_recent", v)
        elif "while stationary" in sl:
            _add(buckets, "conditionals", "inc_life_regen_rate_while_stationary", v)
            return ParsedStatLine(s, "conditionals", "inc_life_regen_rate_while_stationary", v)
        elif "while moving" in sl:
            _add(buckets, "conditionals", "inc_life_regen_rate_while_moving", v)
            return ParsedStatLine(s, "conditionals", "inc_life_regen_rate_while_moving", v)
        elif "while on low life" in sl:
            _add(buckets, "conditionals", "inc_life_regen_rate_low_life", v)
            return ParsedStatLine(s, "conditionals", "inc_life_regen_rate_low_life", v)
        elif "per hazard" in sl or "in the past" in sl:
            _add(buckets, "conditionals", "inc_life_regen_rate_per_hazard_8s", v)
            return ParsedStatLine(s, "conditionals", "inc_life_regen_rate_per_hazard_8s", v)
        elif "darkness" in sl:
            _add(buckets, "utility", "darkness_regen_s", v)
            return ParsedStatLine(s, "utility", "darkness_regen_s", v)
        else:
            k = "inc_life_regen_rate"
        _add(buckets, "sustain", k, v)
        return ParsedStatLine(s, "sustain", k, v)
    if (
        "cooldown" not in sl
        and "glory" not in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and not _RE_145_B_REDUCED_LESS_B.search(sl)
        and (
            "recovery rate" in sl
            or "recover " in sl
            or ("on hit" in sl and ("life" in sl or "mana" in sl or "energy shield" in sl))
        )
        and ("life" in sl or "mana" in sl or "energy shield" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        if "when you use a warcry" in sl and "recover " in sl:
            emitted_wc: str | None = None
            if "life" in sl:
                _add(buckets, "conditionals", "life_recover_pct_on_warcry", v)
                emitted_wc = "life_recover_pct_on_warcry"
            if "mana" in sl and profile.uses_mana:
                _add(buckets, "conditionals", "mana_recover_pct_on_warcry", v)
                if emitted_wc is None:
                    emitted_wc = "mana_recover_pct_on_warcry"
            if emitted_wc is not None:
                return ParsedStatLine(s, "conditionals", emitted_wc, v)
        if "when a charm is used" in sl and "mana" in sl and "recover " in sl:
            _add(buckets, "conditionals", "mana_recover_pct_on_charm", v)
            return ParsedStatLine(s, "conditionals", "mana_recover_pct_on_charm", v)
        if "when you heavy stun" in sl and "life" in sl and "recover " in sl:
            _add(buckets, "conditionals", "life_recover_pct_on_heavy_stun", v)
            return ParsedStatLine(s, "conditionals", "life_recover_pct_on_heavy_stun", v)
        if "when you consume a" in sl and "power charge" in sl and "mana" in sl and "recover " in sl:
            _add(buckets, "conditionals", "mana_recover_pct_on_power_charge_consume", v)
            return ParsedStatLine(s, "conditionals", "mana_recover_pct_on_power_charge_consume", v)
        if "when you block" in sl and "recover " in sl:
            if "mana" in sl:
                k = "mana_on_block_flat"
            elif "energy shield" in sl:
                k = "es_on_block_flat"
            else:
                k = "life_on_block_flat"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "recover " in sl and any(tok in sl for tok in ("when ", "for each", "per ", "on ", "if ", "consuming")):
            if "place a banner" in sl:
                k = "mana_recover_pct_on_banner" if "mana" in sl else "life_recover_pct_on_banner"
            elif "endurance charge" in sl and "life" in sl:
                k = "life_recover_pct_on_endurance_consume"
            elif "mana" in sl:
                k = "mana_recover_pct_cond"
            elif "energy shield" in sl:
                k = "es_recover_pct_cond"
            else:
                k = "life_recover_pct_cond"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if any(tok in sl for tok in ("per ", "for each", "missing ", "while ", "recently", "in the past")):
            ck_rec = (
                "mana_recovery_rate_cond"
                if "mana" in sl
                else ("es_recovery_rate_cond" if "energy shield" in sl else "life_recovery_rate_cond")
            )
            _add(buckets, "conditionals", ck_rec, v)
            return ParsedStatLine(s, "conditionals", ck_rec, v)
        if "mana" in sl:
            k = "mana_recovery_inc"
        elif "energy shield" in sl:
            k = "es_recovery_inc"
        else:
            k = "inc_life_recovery_rate"
        _add(buckets, "sustain", k, v)
        return ParsedStatLine(s, "sustain", k, v)
    if "banner" in sl and "recover" in sl and "glory" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "banner_glory_refund_pct", v)
        return ParsedStatLine(s, "utility", "banner_glory_refund_pct", v)

    # 12. Defences (Armour, Evasion, ES, Deflection, Life, Mana, Thresholds, Stun Recovery, Avoidance)
    if "taken from mana before life" in sl and (v := _extract_num(sl)) is not None:
        if "used a mana" in sl and "flask" in sl:
            _add(buckets, "conditionals", "fortified_flask_mom_pct", v)
            return ParsedStatLine(s, "conditionals", "fortified_flask_mom_pct", v)
        _add(buckets, "defence", "mom_pct", v)
        return ParsedStatLine(s, "defence", "mom_pct", v)
    if "armour also applies to" in sl and (v := _extract_num(sl)) is not None:
        if _TOTEM_OR_COMPANION_COND_RE.search(sl):
            _add(buckets, "conditionals", "armour_to_ele_totem_cond", v)
            return ParsedStatLine(s, "conditionals", "armour_to_ele_totem_cond", v)
        k = (
            "armour_to_ele"
            if "elemental" in sl
            else (
                "armour_to_fire"
                if "fire" in sl
                else (
                    "armour_to_cold"
                    if "cold" in sl
                    else ("armour_to_light" if "lightning" in sl else "armour_to_chaos")
                )
            )
        )
        _add(buckets, "defence", k, v)
        return ParsedStatLine(s, "defence", k, v)
    if "deflect" in sl and (v := _extract_num(sl)) is not None:
        if "prevent" in sl and "deflected" in sl:
            k = "deflect_crit_prevent_pct" if "critical" in sl else "deflect_prevent_pct"
            _add(buckets, "defence", k, v)
            return ParsedStatLine(s, "defence", k, v)
        if "equal to" in sl and "armour" in sl and "evasion" not in sl:
            _add(buckets, "defence", "armour_to_deflect", v)
            return ParsedStatLine(s, "defence", "armour_to_deflect", v)
        if "equal to" in sl:
            _add(buckets, "defence", "ev_to_deflect", v)
            return ParsedStatLine(s, "defence", "ev_to_deflect", v)
        if "damage prevented" in sl:
            _add(buckets, "defence", "deflect_dr_inc", v)
            return ParsedStatLine(s, "defence", "deflect_dr_inc", v)
        if "while surrounded" in sl:
            _add(buckets, "conditionals", "deflect_rating_while_surrounded", v)
            return ParsedStatLine(s, "conditionals", "deflect_rating_while_surrounded", v)
        if "while moving" in sl:
            _add(buckets, "conditionals", "deflect_rating_while_moving", v)
            return ParsedStatLine(s, "conditionals", "deflect_rating_while_moving", v)
        if "in the past" in sl and "flask" in sl:
            _add(buckets, "conditionals", "deflect_rating_if_flask_recent", v)
            return ParsedStatLine(s, "conditionals", "deflect_rating_if_flask_recent", v)
        _add(buckets, "defence", "deflect_rating_inc", v)
        return ParsedStatLine(s, "defence", "deflect_rating_inc", v)
    if "gain stun threshold equal to the lowest of evasion and armour on your helmet" in sl:
        _add(buckets, "defence", "helmet_stun_thresh_conversion", 1.0)
        return ParsedStatLine(s, "defence", "helmet_stun_thresh_conversion", 1.0)
    if "gain ailment threshold equal to the lowest of evasion and armour on your boots" in sl:
        _add(buckets, "defence", "boots_ailment_thresh_conversion", 1.0)
        return ParsedStatLine(s, "defence", "boots_ailment_thresh_conversion", 1.0)
    if "threshold" in sl and (v := _extract_num(sl)) is not None:
        if "ailment and stun threshold" in sl and "while surrounded" in sl:
            _add(buckets, "conditionals", "stun_and_ailment_threshold_surrounded", v)
            return ParsedStatLine(s, "conditionals", "stun_and_ailment_threshold_surrounded", v)
        if "stun" in sl:
            if "per strength" in sl:
                _add(buckets, "defence", "stun_threshold_per_str", v)
                return ParsedStatLine(s, "defence", "stun_threshold_per_str", v)
            if "per dexterity" in sl:
                _add(buckets, "defence", "stun_threshold_per_dex", v)
                return ParsedStatLine(s, "defence", "stun_threshold_per_dex", v)
            if "item armour" in sl:
                _add(buckets, "defence", "stun_threshold_pct_item_armour", v)
                return ParsedStatLine(s, "defence", "stun_threshold_pct_item_armour", v)
            if "every rage" in sl:
                _add(buckets, "defence", "stun_threshold_pct_per_rage", v)
                return ParsedStatLine(s, "defence", "stun_threshold_pct_per_rage", v)
            if "while channelling" in sl:
                _add(buckets, "conditionals", "stun_thresh_channelling_pct", v)
                return ParsedStatLine(s, "conditionals", "stun_thresh_channelling_pct", v)
            if "during empowered attacks" in sl:
                _add(buckets, "conditionals", "stun_thresh_empowered_pct", v)
                return ParsedStatLine(s, "conditionals", "stun_thresh_empowered_pct", v)
            if "for each time you've been hit" in sl:
                _add(buckets, "conditionals", "stun_threshold_per_recent_hit", v)
                return ParsedStatLine(s, "conditionals", "stun_threshold_per_recent_hit", v)
            if "for each time you've been stunned recently" in sl:
                _add(buckets, "conditionals", "stun_thresh_per_recent_stun", v)
                return ParsedStatLine(s, "conditionals", "stun_thresh_per_recent_stun", v)
            if "if you've been stunned recently" in sl:
                _add(buckets, "conditionals", "stun_threshold_if_stunned_recently", v)
                return ParsedStatLine(s, "conditionals", "stun_threshold_if_stunned_recently", v)
            if "if you haven't been stunned recently" in sl:
                _add(buckets, "conditionals", "stun_threshold_if_not_stunned_recently", v)
                return ParsedStatLine(s, "conditionals", "stun_threshold_if_not_stunned_recently", v)
            if "energy shield" in sl:
                k = "es_to_stun_threshold"
            elif "full life" in sl:
                k = "stun_thresh_full_life"
            elif sl.startswith("+") and "%" not in sl:
                k = "flat_stun_threshold"
            else:
                k = "stun_threshold_pct"
        elif "freeze" in sl:
            k = "es_to_freeze_threshold" if "energy shield" in sl else "freeze_threshold_pct"
        else:
            if "per dexterity" in sl:
                k = "ailment_threshold_per_dex"
            elif "per strength" in sl:
                k = "ailment_threshold_per_str"
            else:
                k = "es_to_ailment_threshold" if "energy shield" in sl else "ele_ailment_threshold_pct"
        _add(buckets, "defence", k, v)
        return ParsedStatLine(s, "defence", k, v)
    if "stun recovery" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "stun_recovery_pct", v)
        return ParsedStatLine(s, "defence", "stun_recovery_pct", v)
    # Non-player maximum Life & enemy Concentration lines MUST be matched BEFORE generic player `life_pct`!
    if "shade" in sl and "maximum life" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "shade_life_inc", v)
        return ParsedStatLine(s, "utility", "shade_life_inc", v)
    if "concentration" in sl and "more damage" not in sl and (v := _extract_num(sl)) is not None:
        if "break enemy concentration" in sl:
            _add(buckets, "offence", "enemy_concentration_break_pct", v)
            return ParsedStatLine(s, "offence", "enemy_concentration_break_pct", v)
        if "regain" in sl:
            _add(buckets, "utility", "enemy_concentration_regain_pct", v)
            return ParsedStatLine(s, "utility", "enemy_concentration_regain_pct", v)
        if "enemies have maximum concentration" in sl:
            _add(buckets, "utility", "enemy_concentration_max_life_pct", v)
            return ParsedStatLine(s, "utility", "enemy_concentration_max_life_pct", v)
    if "of maximum life converted to energy shield" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "life_to_es_conv_pct", v)
        return ParsedStatLine(s, "defence", "life_to_es_conv_pct", v)
    if m := _RE_150_D_D_TO_MAXIMUM_MANA_PER_D_D_MAXIMUM.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "sustain", "mana_per_max_life", v)
        return ParsedStatLine(s, "sustain", "mana_per_max_life", v)
    if m := _RE_151_D_D_TO_MAXIMUM_ENERGY_SHIELD_PER_D_D.search(sl):
        v = float(m.group(1)) / max(1.0, float(m.group(2)))
        _add(buckets, "defence", "es_per_max_life", v)
        return ParsedStatLine(s, "defence", "es_per_max_life", v)
    if "additional maximum life equal to" in sl and "energy shield" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "body_es_to_max_life_pct", v)
        return ParsedStatLine(s, "defence", "body_es_to_max_life_pct", v)
    if "maximum life, mana and energy shield" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "life_pct", v)
        if profile.uses_mana:
            _add(buckets, "sustain", "mana_pct", v)
        if profile.uses_es:
            _add(buckets, "defence", "es_pct", v)
        return ParsedStatLine(s, "defence", "life_pct", v)
    if (
        "maximum life" in sl
        and "if you have at least" in sl
        and "support gems socketed" in sl
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "life_pct_if_red_supports", v)
        return ParsedStatLine(s, "conditionals", "life_pct_if_red_supports", v)
    if "thorns" in sl and "maximum life" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "thorns_pct_max_life_shapeshifted", v)
        return ParsedStatLine(s, "conditionals", "thorns_pct_max_life_shapeshifted", v)
    if (
        "maximum life" in sl
        and not _RE_152_B_SHADES_MINIONS_ALLIES_ALLY_COMPANI.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        k = "life_more_pct" if ("%" in sl and "more" in sl) else ("life_pct" if "%" in sl else "life_flat")
        _add(buckets, "defence", k, v)
        return ParsedStatLine(s, "defence", k, v)
    if (
        "maximum mana" in sl
        and "if you have at least" in sl
        and "support gems socketed" in sl
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "mana_pct_if_blue_supports", v)
        return ParsedStatLine(s, "conditionals", "mana_pct_if_blue_supports", v)
    if "per 100 maximum mana" in sl and (v := _extract_num(sl)) is not None:
        ck_m100 = "unholy_might_mag_per_100_mana" if "unholy might" in sl else "spell_dmg_per_100_mana"
        _add(buckets, "conditionals", ck_m100, v)
        return ParsedStatLine(s, "conditionals", ck_m100, v)
    if "maximum mana" in sl and (v := _extract_num(sl)) is not None:
        k = "mana_pct" if "%" in sl else "mana_flat"
        _add(buckets, "sustain", k, v)
        return ParsedStatLine(s, "sustain", k, v)
    # Slot-local (`from Equipped ...`), conversion (`as extra`, `also grants`, `added to`), scaling (`per ...`, `every rage`),
    # and conditional (`when on Low Life`, `if you have(n't) been Hit Recently`, `Defend with ...`) defence handlers
    # MUST run BEFORE generic global Armour/Evasion/ES matching!
    if "movement speed" in sl and "while you have energy shield" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "move_speed_while_has_es", v)
        return ParsedStatLine(s, "utility", "move_speed_while_has_es", v)
    if m := _RE_153_GAIN_D_D_OF_EVASION_RATING_AS_EXTRA.search(sl):
        v = float(m.group(1))
        _add(buckets, "defence", "ev_as_extra_armour", v)
        return ParsedStatLine(s, "defence", "ev_as_extra_armour", v)
    if m := _RE_154_D_D_OF_EVASION_RATING_ALSO_GRANTS_EL.search(sl):
        v = float(m.group(1))
        _add(buckets, "defence", "evasion_to_ele_dr_pct", v)
        return ParsedStatLine(s, "defence", "evasion_to_ele_dr_pct", v)
    if "current energy shield is added to your armour" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "es_added_to_armour_pdr_pct", v)
        return ParsedStatLine(s, "defence", "es_added_to_armour_pdr_pct", v)
    if m := _RE_155_D_D_CHANCE_TO_DEFEND_WITH_D_D_OF_ARM.search(sl):
        chance = float(m.group(1))
        mult_pct = float(m.group(2))
        _add(buckets, "defence", "defend_with_armour_chance_pct", chance)
        _add(buckets, "defence", "defend_with_armour_chance_mult_pct", mult_pct)
        return ParsedStatLine(s, "defence", "defend_with_armour_chance_pct", chance)
    if m := _RE_156_DEFEND_WITH_D_D_OF_ARMOUR.search(sl):
        v = float(m.group(1))
        if "while not on low energy shield" in sl:
            _add(buckets, "conditionals", "defend_with_armour_not_low_es_pct", v)
            return ParsedStatLine(s, "conditionals", "defend_with_armour_not_low_es_pct", v)
        if "against critical hits" in sl:
            _add(buckets, "conditionals", "defend_with_armour_vs_crit_pct", v)
            return ParsedStatLine(s, "conditionals", "defend_with_armour_vs_crit_pct", v)
        if "against hits from enemies" in sl or "further than" in sl:
            _add(buckets, "conditionals", "defend_with_armour_vs_far_pct", v)
            return ParsedStatLine(s, "conditionals", "defend_with_armour_vs_far_pct", v)
        _add(buckets, "defence", "defend_with_armour_pct", v)
        return ParsedStatLine(s, "defence", "defend_with_armour_pct", v)
    if "every rage also grants" in sl and (v := _extract_num(sl)) is not None:
        if "evasion" in sl:
            _add(buckets, "defence", "evasion_pct_per_rage", v)
            return ParsedStatLine(s, "defence", "evasion_pct_per_rage", v)
        if "armour" in sl:
            _add(buckets, "defence", "armour_pct_per_rage", v)
            return ParsedStatLine(s, "defence", "armour_pct_per_rage", v)
    if m := _RE_157_D_D_INCREASED_EVASION_RATING_PER_D_I.search(sl):
        v = float(m.group(1))
        _add(buckets, "defence", "evasion_pct_per_10_int", v * 10.0 / max(1.0, float(m.group(2))))
        return ParsedStatLine(s, "defence", "evasion_pct_per_10_int", v * 10.0 / max(1.0, float(m.group(2))))
    if m := _RE_158_FROM_EQUIPPED_BODY_ARMOUR_HELMET_GLO.search(sl):
        slot_prefix = {
            "body armour": "body",
            "helmet": "helm",
            "gloves": "gloves",
            "boots": "boots",
            "shield": "shield",
            "focus": "focus",
        }[m.group(1)]
        pre = sl.split("from equipped", 1)[0]
        if (v := _extract_num(pre)) is not None:
            is_more = "more " in pre
            suffix = "_more_pct" if is_more else "_pct"
            has_ar = "armour" in pre
            has_ev = "evasion" in pre
            has_es = "energy shield" in pre
            if has_ar or has_ev or has_es:
                is_totem_cond = bool(_TOTEM_OR_COMPANION_COND_RE.search(sl))
                b_slot = "conditionals" if is_totem_cond else "defence"
                k_sfx = "_totem_cond" if is_totem_cond else ""
                emitted_key: str | None = None
                if has_ar and profile.uses_armour:
                    emitted_key = f"{slot_prefix}_armour{suffix}{k_sfx}"
                    _add(buckets, b_slot, emitted_key, v)
                if has_ev and profile.uses_evasion:
                    emitted_key = f"{slot_prefix}_ev{suffix}{k_sfx}"
                    _add(buckets, b_slot, emitted_key, v)
                if has_es and profile.uses_es:
                    emitted_key = f"{slot_prefix}_es{suffix}{k_sfx}"
                    _add(buckets, b_slot, emitted_key, v)
                if emitted_key is not None:
                    return ParsedStatLine(s, b_slot, emitted_key, v)
                return ParsedStatLine(s, None, None, 0.0, miss_reason="unused_defence_type")
    if (
        ("when on low life" in sl or "while on low life" in sl)
        and ("armour" in sl or "evasion" in sl or "energy shield" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        if "armour" in sl and "evasion" in sl:
            k = "ar_ev_low_life_pct"
        elif "evasion" in sl:
            k = "evasion_low_life_pct"
        elif "energy shield" in sl:
            k = "es_low_life_pct"
        else:
            k = "armour_low_life_pct"
        _add(buckets, "conditionals", k, v)
        return ParsedStatLine(s, "conditionals", k, v)
    if (
        "evasion" in sl
        and ("if you have hit an enemy recently" in sl or "if you've hit an enemy recently" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "evasion_if_hit_enemy_recently", v)
        return ParsedStatLine(s, "conditionals", "evasion_if_hit_enemy_recently", v)
    if (
        "evasion" in sl
        and ("if you have been hit recently" in sl or "if you haven't been hit recently" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        k = "evasion_if_not_hit_recently" if "haven't been hit" in sl else "evasion_if_hit_recently"
        _add(buckets, "conditionals", k, v)
        return ParsedStatLine(s, "conditionals", k, v)
    if (
        "armour" in sl
        and ("if you have hit an enemy" in sl or "if you've hit an enemy" in sl)
        and "recently" in sl
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "armour_if_melee_hit_recently", v)
        return ParsedStatLine(s, "conditionals", "armour_if_melee_hit_recently", v)
    if (
        "armour" in sl
        and ("if you have been hit recently" in sl or "if you haven't been hit recently" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        k = "armour_if_not_hit_recently" if "haven't been hit" in sl else "armour_if_hit_recently"
        _add(buckets, "defence", k, v)
        return ParsedStatLine(s, "defence", k, v)
    if "evasion" in sl and "if you've dodge rolled recently" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "evasion_if_dodge_rolled_recently", v)
        return ParsedStatLine(s, "conditionals", "evasion_if_dodge_rolled_recently", v)
    if "evasion" in sl and "while sprinting" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "evasion_while_sprinting", v)
        return ParsedStatLine(s, "conditionals", "evasion_while_sprinting", v)
    if "evasion" in sl and "while surrounded" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "evasion_while_surrounded", v)
        return ParsedStatLine(s, "conditionals", "evasion_while_surrounded", v)
    if "evasion" in sl and "while moving" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "evasion_while_moving", v)
        return ParsedStatLine(s, "conditionals", "evasion_while_moving", v)
    if "evasion" in sl and "in the past" in sl and "flask" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "evasion_if_flask_recent", v)
        return ParsedStatLine(s, "conditionals", "evasion_if_flask_recent", v)
    if "armour" in sl and "while stationary" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "armour_while_stationary", v)
        return ParsedStatLine(s, "conditionals", "armour_while_stationary", v)
    if "armour" in sl and "while surrounded" in sl and (v := _extract_num(sl)) is not None:
        k = "ar_ev_while_surrounded" if "evasion" in sl else "armour_while_surrounded"
        _add(buckets, "conditionals", k, v)
        return ParsedStatLine(s, "conditionals", k, v)
    if (
        "armour" in sl
        and ("consumed an endurance charge" in sl or "in the past" in sl or "recently" in sl)
        and "break" not in sl
        and "broken" not in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and not _RE_145_B_REDUCED_LESS_B.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "armour_if_consumed_endurance_8s", v)
        return ParsedStatLine(s, "conditionals", "armour_if_consumed_endurance_8s", v)
    if "gain " in sl and "energy shield" in sl and "when you block" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "es_on_block_flat", v)
        return ParsedStatLine(s, "conditionals", "es_on_block_flat", v)
    if (
        "thorns" in sl
        and ("armour" in sl or "evasion" in sl or "energy shield" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "thorns_mod", v)
        return ParsedStatLine(s, "conditionals", "thorns_mod", v)
    if (
        "attack damage" in sl
        and "per " in sl
        and ("armour" in sl or "evasion" in sl)
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "conditionals", "attack_dmg_per_shield_def", v)
        return ParsedStatLine(s, "conditionals", "attack_dmg_per_shield_def", v)
    if "spell damage" in sl and "energy shield" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "spell_dmg_on_full_es", v)
        return ParsedStatLine(s, "conditionals", "spell_dmg_on_full_es", v)
    if "on equipped armour items" in sl and (v := _extract_num(sl)) is not None:
        if "attack speed" in sl:
            _add(buckets, "conditionals", "unarmed_as_per_item_ev", v)
            return ParsedStatLine(s, "conditionals", "unarmed_as_per_item_ev", v)
        if "critical hit chance" in sl:
            _add(buckets, "conditionals", "unarmed_crit_per_item_es", v)
            return ParsedStatLine(s, "conditionals", "unarmed_crit_per_item_es", v)
        _add(buckets, "conditionals", "unarmed_per_equipped_armour_cond", v)
        return ParsedStatLine(s, "conditionals", "unarmed_per_equipped_armour_cond", v)
    if (
        ("evasion" in sl or "energy shield" in sl or ("armour" in sl and "break" not in sl and "broken" not in sl))
        and "thorns" not in sl
        and "spell damage" not in sl
        and "attack damage" not in sl
        and "on equipped armour items" not in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and not _RE_145_B_REDUCED_LESS_B.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        if _TOTEM_OR_COMPANION_COND_RE.search(sl):
            _add(buckets, "conditionals", "defences_totem_or_companion_cond", v)
            return ParsedStatLine(s, "conditionals", "defences_totem_or_companion_cond", v)
        if "evasion" in sl and "energy shield" in sl and "armour" in sl:
            if "while channelling" in sl:
                _add(buckets, "conditionals", "global_defences_channelling_pct", v)
                return ParsedStatLine(s, "conditionals", "global_defences_channelling_pct", v)
            if profile.uses_armour:
                _add(buckets, "defence", "armour_pct", v)
            if profile.uses_evasion:
                _add(buckets, "defence", "evasion_pct", v)
            if profile.uses_es:
                _add(buckets, "defence", "es_pct", v)
            return ParsedStatLine(s, "defence", "global_defences_pct", v)
        if "evasion" in sl and "energy shield" in sl:
            if "while you have energy shield" in sl:
                _add(buckets, "defence", "evasion_while_has_es", v)
                return ParsedStatLine(s, "defence", "evasion_while_has_es", v)
            if profile.uses_evasion:
                _add(buckets, "defence", "evasion_pct", v)
            if profile.uses_es:
                _add(buckets, "defence", "es_pct", v)
            return ParsedStatLine(s, "defence", "ev_es_pct", v)
        if "armour" in sl and "evasion" in sl:
            if profile.uses_armour:
                _add(buckets, "defence", "armour_pct", v)
            if profile.uses_evasion:
                _add(buckets, "defence", "evasion_pct", v)
            return ParsedStatLine(s, "defence", "ar_ev_pct", v)
        if "armour" in sl and "energy shield" in sl:
            if profile.uses_armour:
                _add(buckets, "defence", "armour_pct", v)
            if profile.uses_es:
                _add(buckets, "defence", "es_pct", v)
            return ParsedStatLine(s, "defence", "ar_es_pct", v)
        if "energy shield" in sl:
            if "recently" in sl or "in the past" in sl or "if you've" in sl:
                _add(buckets, "conditionals", "es_pct_cond", v)
                return ParsedStatLine(s, "conditionals", "es_pct_cond", v)
            k = "es_flat" if (sl.startswith("+") and "%" not in sl) else "es_pct"
            _add(buckets, "defence", k, v)
            return ParsedStatLine(s, "defence", k, v)
        if "evasion" in sl:
            k = (
                "evasion_full_life"
                if "full life" in sl
                else ("evasion_flat" if (sl.startswith("+") and "%" not in sl) else "evasion_pct")
            )
            _add(buckets, "defence", k, v)
            return ParsedStatLine(s, "defence", k, v)
        k = "armour_flat" if (sl.startswith("+") and "%" not in sl) else "armour_pct"
        _add(buckets, "defence", k, v)
        return ParsedStatLine(s, "defence", k, v)
    if ("dodge roll" in sl or "avoid" in sl) and (v := _extract_num(sl)) is not None:
        _add(buckets, "defence", "dodge_or_avoid_bonus", v)
        return ParsedStatLine(s, "defence", "dodge_or_avoid_bonus", v)

    # 13. Shared Offence (Crit, Speed, Damage, Extra, Accuracy, Rage, Ailments, Bleed, Impale, Warcry, Marks, Banners, Heralds, Stun, Armour Break, Blind, Ambush, Empowered, Combo, Stance)
    # 13a. Strictly scoped Projectile, Decay, and Wither lines MUST match BEFORE generic Crit/Damage/Defence/Utility
    # so projectile-only modifiers never leak into melee skills (e.g. Shadow Assault).
    if "decay" in sl and "heavy stun" not in sl:
        if "inflict 20% of their decay on another enemy" in sl or ("enemies you kill inflict" in sl and "decay" in sl):
            v = nv if (nv := _extract_num(sl)) is not None else 20.0
            _add(buckets, "clear", "necrolyte_decay_spread", v)
            return ParsedStatLine(s, "clear", "necrolyte_decay_spread", v)
        if "increased decay inflicted" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "offence", "inc_decay", v)
            return ParsedStatLine(s, "offence", "inc_decay", v)

    if "wither" in sl:
        if "withered you inflict also increases chaos hit damage taken" in sl:
            _add(buckets, "offence", "wither_chaos_hit_taken", 1.0)
            return ParsedStatLine(s, "offence", "wither_chaos_hit_taken", 1.0)
        if "increased withered magnitude" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "offence", "wither_mag_inc", v)
            return ParsedStatLine(s, "offence", "wither_mag_inc", v)
        if "enter your presence" in sl and "withered" in sl:
            _add(buckets, "offence", "wither_presence", 1.0)
            return ParsedStatLine(s, "offence", "wither_presence", 1.0)
        if "chance to wither on hit" in sl and (v := _extract_num(sl)) is not None:
            k = "blighted_blade_wither" if "ambushing" in sl else "wither_on_hit_chance"
            _add(buckets, "offence", k, v)
            return ParsedStatLine(s, "offence", k, v)
        if "reduced damage" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "defence", "wither_enemy_dmg_red", v)
            return ParsedStatLine(s, "defence", "wither_enemy_dmg_red", v)

    if any(w in sl for w in ("projectile", "pierce", "fork")):
        if "double number of projectiles fired" in sl and (v := _extract_num(sl)) is not None:
            k = "dagger_proj_double_chance" if "dagger" in sl else "proj_double_chance"
            _add(buckets, "clear", k, v)
            return ParsedStatLine(s, "clear", k, v)
        if "melee strike range" in sl and "projectile" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "utility", "melee_range_if_proj_hit_8s", v)
            return ParsedStatLine(s, "utility", "melee_range_if_proj_hit_8s", v)
        if "additional projectile" in sl and "forking" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_fork_extra_chance", v)
            return ParsedStatLine(s, "clear", "proj_fork_extra_chance", v)
        if "two additional projectiles while moving" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_add_moving_chance", v)
            return ParsedStatLine(s, "clear", "proj_add_moving_chance", v)
        if "fire an additional projectile" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_add_chance", v)
            return ParsedStatLine(s, "clear", "proj_add_chance", v)
        if "critical damage bonus" in sl and (v := _extract_num(sl)) is not None:
            if "within 2m" in sl:
                _add(buckets, "clear", "proj_cdb_close_2m", v)
                return ParsedStatLine(s, "clear", "proj_cdb_close_2m", v)
            if "further than 6m" in sl:
                _add(buckets, "clear", "proj_cdb_far_6m", v)
                return ParsedStatLine(s, "clear", "proj_cdb_far_6m", v)
            _add(buckets, "clear", "proj_cdb_inc", v)
            return ParsedStatLine(s, "clear", "proj_cdb_inc", v)
        if "for each time they have pierced" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_dmg_per_pierce", v)
            return ParsedStatLine(s, "clear", "proj_dmg_per_pierce", v)
        if "heavy stunned enemies" in sl and "damage" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_dmg_vs_heavy_stunned", v)
            return ParsedStatLine(s, "clear", "proj_dmg_vs_heavy_stunned", v)
        if "within 2m" in sl and "damage" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_dmg_close_2m", v)
            return ParsedStatLine(s, "clear", "proj_dmg_close_2m", v)
        if "further than 6m" in sl and "damage" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_dmg_far_6m", v)
            return ParsedStatLine(s, "clear", "proj_dmg_far_6m", v)
        if "projectile damage" in sl and (v := _extract_num(sl)) is not None:
            if "melee hit" in sl:
                _add(buckets, "clear", "inc_proj_melee_rec", v)
                return ParsedStatLine(s, "clear", "inc_proj_melee_rec", v)
            _add(buckets, "clear", "inc_proj", v)
            return ParsedStatLine(s, "clear", "inc_proj", v)
        if "projectile speed" in sl and (v := _extract_num(sl)) is not None:
            if "reduced" in sl:
                _add(buckets, "downsides", "reduced_proj_speed", v)
                return ParsedStatLine(s, "downsides", "reduced_proj_speed", v)
            _add(buckets, "utility", "proj_speed_inc", v)
            return ParsedStatLine(s, "utility", "proj_speed_inc", v)
        if "pierce enemies with fully broken armour" in sl:
            _add(buckets, "clear", "proj_pierce_broken_armour", 1.0)
            return ParsedStatLine(s, "clear", "proj_pierce_broken_armour", 1.0)
        if "pierce" in sl and (v := _extract_num(sl)) is not None:
            k = "proj_pierce_close_3m" if "within 3m" in sl else "proj_pierce_chance"
            _add(buckets, "clear", k, v)
            return ParsedStatLine(s, "clear", k, v)
        if "chance to fork" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_fork_chance", v)
            return ParsedStatLine(s, "clear", "proj_fork_chance", v)
        if "chain an additional time from terrain" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "clear", "proj_chain_terrain_chance", v)
            return ParsedStatLine(s, "clear", "proj_chain_terrain_chance", v)
        if "ailments with projectiles" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "offence", "proj_ailment_chance_inc", v)
            return ParsedStatLine(s, "offence", "proj_ailment_chance_inc", v)
        if "projectile stun buildup" in sl and (v := _extract_num(sl)) is not None:
            _add(buckets, "offence", "proj_stun_buildup_inc", v)
            return ParsedStatLine(s, "offence", "proj_stun_buildup_inc", v)

    if ("critical damage bonus" in sl or "critical strike multiplier" in sl) and (v := _extract_num(sl)) is not None:
        if "while readied" in sl:
            _add(buckets, "conditionals", "crit_multi_while_readied", v)
            return ParsedStatLine(s, "conditionals", "crit_multi_while_readied", v)
        if "fully broken armour" in sl:
            _add(buckets, "conditionals", "crit_dmg_vs_broken_armour", v)
            return ParsedStatLine(s, "conditionals", "crit_dmg_vs_broken_armour", v)
        if "opening blow" in sl:
            # Preemptive Strike / Ambush Critical Damage nodes: Opening Blows-only, never unconditional crit_multi.
            _add(buckets, "conditionals", "opening_blow_crit_multi", v)
            return ParsedStatLine(s, "conditionals", "opening_blow_crit_multi", v)
        if "power charge" in sl and (
            ("consumed" in sl or "gained" in sl) and ("recently" in sl or "past 8 seconds" in sl)
        ):
            # Consumed/gained a Power Charge Recently (e.g. 3336/30615/36231/58198/27176): conditional only.
            _add(buckets, "conditionals", "inc_crit_dmg_power_charge_recent", v)
            return ParsedStatLine(s, "conditionals", "inc_crit_dmg_power_charge_recent", v)
        if "haven't dealt a critical hit recently" in sl:
            _add(buckets, "conditionals", "crit_multi_no_recent_crit", v)
            return ParsedStatLine(s, "conditionals", "crit_multi_no_recent_crit", v)
        if "exited your presence recently" in sl:
            _add(buckets, "conditionals", "crit_multi_enemy_exited_presence_recently", v)
            return ParsedStatLine(s, "conditionals", "crit_multi_enemy_exited_presence_recently", v)
        if "against bleeding" in sl:
            _add(buckets, "conditionals", "crit_multi_vs_bleeding", v)
            return ParsedStatLine(s, "conditionals", "crit_multi_vs_bleeding", v)
        if "ambushing" in sl:
            _add(buckets, "conditionals", "crit_multi_ambushing", v)
            return ParsedStatLine(s, "conditionals", "crit_multi_ambushing", v)
        if "against stunned" in sl or "against heavy stunned" in sl:
            _add(buckets, "conditionals", "crit_multi_vs_stunned", v)
            return ParsedStatLine(s, "conditionals", "crit_multi_vs_stunned", v)
        if "pinned in the past" in sl or "for each enemy you've pinned" in sl:
            _add(buckets, "conditionals", "crit_multi_per_pinned_8s", v)
            return ParsedStatLine(s, "conditionals", "crit_multi_per_pinned_8s", v)
        if "minion" in sl:
            _add(buckets, "conditionals", "minion_crit_multi", v)
            return ParsedStatLine(s, "conditionals", "minion_crit_multi", v)
        if "ballista" in sl:
            _add(buckets, "conditionals", "ballista_crit_multi", v)
            return ParsedStatLine(s, "conditionals", "ballista_crit_multi", v)
        if "trap" in sl:
            _add(buckets, "conditionals", "trap_crit_multi", v)
            return ParsedStatLine(s, "conditionals", "trap_crit_multi", v)
        if "hazard" in sl:
            _add(buckets, "conditionals", "hazard_crit_multi", v)
            return ParsedStatLine(s, "conditionals", "hazard_crit_multi", v)
        if "thorns" in sl:
            _add(buckets, "conditionals", "thorns_crit_multi", v)
            return ParsedStatLine(s, "conditionals", "thorns_crit_multi", v)
        _add(buckets, "offence", "crit_multi", v)
        return ParsedStatLine(s, "offence", "crit_multi", v)
    if (
        ("bone spells remove" in sl or "if able to gain" in sl)
        and "critical hit chance" in sl
        and (m_bs_c := _RE_GAIN_CRIT_CHANCE_INC.search(sl))
    ):
        v = float(m_bs_c.group(1))
        _add(buckets, "conditionals", "bone_spell_crit_chance_inc", v)
        return ParsedStatLine(s, "conditionals", "bone_spell_crit_chance_inc", v)
    if "critical hit chance of herald skills" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "herald_crit_chance", v)
        return ParsedStatLine(s, "offence", "herald_crit_chance", v)
    if "stun buildup with critical hits" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "stun_buildup_crit_more", v)
        return ParsedStatLine(s, "conditionals", "stun_buildup_crit_more", v)
    if (
        "critical hit chance" in sl
        or "critical strike chance" in sl
        or (
            "critical hits" in sl
            and ("chance" in sl or "lucky" in sl)
            and not any(
                bad in sl
                for bad in (
                    "stun",
                    "buildup",
                    "knockback",
                    "ailment",
                    "freeze",
                    "shock",
                    "ignite",
                    "bleed",
                    "poison",
                    "electrocute",
                    "pin",
                    "daze",
                    "blind",
                    "cull",
                    "bonus",
                )
            )
        )
    ) and (v := _extract_num(sl)) is not None:
        if "per connected blue support" in sl or "connected blue support" in sl:
            _add(buckets, "conditionals", "crit_chance_per_blue_support", v)
            return ParsedStatLine(s, "conditionals", "crit_chance_per_blue_support", v)
        if "thorns" in sl:
            _add(buckets, "conditionals", "thorns_crit_chance", v)
            return ParsedStatLine(s, "conditionals", "thorns_crit_chance", v)
        _add(buckets, "offence", "crit_chance_inc", v)
        return ParsedStatLine(s, "offence", "crit_chance_inc", v)
    if (
        ("attack speed" in sl or "attack and cast speed" in sl)
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        if "minion attack speed" in sl:
            _add(buckets, "conditionals", "minion_as_per_rage" if "rage" in sl else "minion_attack_speed", v)
            return ParsedStatLine(s, "conditionals", "minion_as_per_rage" if "rage" in sl else "minion_attack_speed", v)
        if "ballista" in sl:
            _add(buckets, "conditionals", "ballista_attack_speed", v)
            return ParsedStatLine(s, "conditionals", "ballista_attack_speed", v)
        if "if you've used a flask" in sl or "used a flask in the past" in sl:
            _add(buckets, "conditionals", "as_if_flask_recent", v)
            return ParsedStatLine(s, "conditionals", "as_if_flask_recent", v)
        if "summoned a totem recently" in sl:
            _add(buckets, "conditionals", "as_if_totem_recent", v)
            return ParsedStatLine(s, "conditionals", "as_if_totem_recent", v)
        if "if you've been hit recently" in sl:
            _add(buckets, "conditionals", "as_if_hit_recently", v)
            return ParsedStatLine(s, "conditionals", "as_if_hit_recently", v)
        if "recently" in sl or "in the past" in sl:
            _add(buckets, "conditionals", "as_cond", v)
            return ParsedStatLine(s, "conditionals", "as_cond", v)
        if "per enemy within 2 metres" in sl:
            _add(buckets, "conditionals", "as_per_enemy_within_2m", v)
            return ParsedStatLine(s, "conditionals", "as_per_enemy_within_2m", v)
        if "while surrounded" in sl:
            # Thrill of Battle (25711): conditional surrounded attack speed, never unconditional attack_speed.
            _add(buckets, "conditionals", "inc_as_while_surrounded", v)
            return ParsedStatLine(s, "conditionals", "inc_as_while_surrounded", v)
        if "while not on low mana" in sl:
            _add(buckets, "conditionals", "as_while_not_low_mana", v)
            return ParsedStatLine(s, "conditionals", "as_while_not_low_mana", v)
        if "per 20 dexterity" in sl and "maximum of 12%" in sl:
            _add(buckets, "offence", "as_per_20_dex_cap12", v)
            return ParsedStatLine(s, "offence", "as_per_20_dex_cap12", v)
        if m_sk := _RE_159_WITH_LIGHTNING_COLD_FIRE_CHAOS_ELEME.search(sl):
            el_tag = "ele" if m_sk.group(1) == "elemental" else m_sk.group(1)
            k = f"{el_tag}_skill_speed"
            _add(buckets, "offence", k, v)
            return ParsedStatLine(s, "offence", k, v)
        if _TOTEM_OR_COMPANION_COND_RE.search(sl):
            _add(buckets, "conditionals", "attack_speed_totem_or_companion_cond", v)
            return ParsedStatLine(s, "conditionals", "attack_speed_totem_or_companion_cond", v)
        _add(buckets, "offence", "attack_speed", v)
        return ParsedStatLine(s, "offence", "attack_speed", v)
    if "skill speed" in sl and (v := _extract_num(sl)) is not None:
        if _NON_PLAYER_RECIPIENT_RE.search(sl) or "totem" in sl:
            k_ts = "totem_skill_speed_more" if "more" in sl else "totem_skill_speed"
            _add(buckets, "conditionals", k_ts, v)
            return ParsedStatLine(s, "conditionals", k_ts, v)
        if "per connected green support" in sl or "connected green support" in sl:
            _add(buckets, "conditionals", "skill_speed_per_green_support", v)
            return ParsedStatLine(s, "conditionals", "skill_speed_per_green_support", v)
        if "open weakness" in sl or "while an enemy with" in sl:
            _add(buckets, "conditionals", "skill_speed_open_weakness_presence", v)
            return ParsedStatLine(s, "conditionals", "skill_speed_open_weakness_presence", v)
        if "with channelling skills" in sl:
            _add(buckets, "offence", "channelling_skill_speed", v)
            return ParsedStatLine(s, "offence", "channelling_skill_speed", v)
        k = "frenzy_speed_8s" if "frenzy charge" in sl else "skill_speed"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if "warcry speed" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "warcry_speed", v)
        return ParsedStatLine(s, "offence", "warcry_speed", v)
    if "gain accuracy rating equal to your" in sl:
        k = "acc_equal_to_str" if "strength" in sl else "acc_equal_to_int"
        _add(buckets, "offence", k, 1.0)
        return ParsedStatLine(s, "offence", k, 1.0)
    if "penalty to accuracy" in sl and (v := _extract_num(sl)) is not None:
        if "increased" in sl:
            _add(buckets, "downsides", "acc_range_penalty_inc", v)
            return ParsedStatLine(s, "downsides", "acc_range_penalty_inc", v)
        _add(buckets, "offence", "acc_range_penalty_red", v)
        return ParsedStatLine(s, "offence", "acc_range_penalty_red", v)
    if "accuracy" in sl and (v := _extract_num(sl)) is not None:
        if _NON_PLAYER_RECIPIENT_RE.search(sl):
            _add(buckets, "conditionals", "allies_accuracy_flat", v)
            return ParsedStatLine(s, "conditionals", "allies_accuracy_flat", v)
        if "if you've used a life flask" in sl or "used a life flask in the past" in sl:
            _add(buckets, "conditionals", "acc_pct_if_life_flask_recent", v)
            return ParsedStatLine(s, "conditionals", "acc_pct_if_life_flask_recent", v)
        if "while moving" in sl:
            _add(buckets, "conditionals", "acc_while_moving", v)
            return ParsedStatLine(s, "conditionals", "acc_while_moving", v)
        if "while surrounded" in sl:
            _add(buckets, "offence", "acc_pct_while_surrounded", v)
            return ParsedStatLine(s, "offence", "acc_pct_while_surrounded", v)
        k = "acc_flat" if (sl.startswith("+") and "%" not in sl) else "acc_pct"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if "as extra" in sl and not _NON_PLAYER_RECIPIENT_RE.search(sl) and (v := _extract_num(sl)) is not None:
        _short_el = {
            "cold": "cold",
            "fire": "fire",
            "lightning": "light",
            "chaos": "chaos",
            "physical": "phys",
            "random_ele": "random_ele",
        }
        m_ex = _RE_160_OF_PHYSICAL_ELEMENTAL_COLD_FIRE_LIGH.search(
            sl,
        )
        src_raw = m_ex.group(1) if m_ex else None
        dst_raw = (
            "random_ele"
            if "random element" in sl
            else (
                m_ex.group(2)
                if m_ex
                else (
                    "cold"
                    if "cold" in sl
                    else (
                        "fire"
                        if "fire" in sl
                        else ("lightning" if "lightning" in sl else ("chaos" if "chaos" in sl else "physical"))
                    )
                )
            )
        )
        dst_short = _short_el[dst_raw]
        if dst_raw == "random_ele" and "while shapeshifted" in sl:
            _add(buckets, "conditionals", "extra_random_ele_shapeshift", v)
            return ParsedStatLine(s, "conditionals", "extra_random_ele_shapeshift", v)
        if _TOTEM_OR_COMPANION_COND_RE.search(sl):
            k = f"extra_{dst_short}_totem_cond"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "while readied" in sl:
            k = f"extra_{dst_short}_while_readied"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "consumed a frenzy charge" in sl:
            k = f"extra_{dst_short}_consumed_frenzy"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "consumed an endurance charge" in sl:
            k = f"extra_{dst_short}_consumed_endurance"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "empowered attacks" in sl:
            k = f"emp_extra_phys_{dst_short}" if src_raw == "physical" else f"emp_extra_{dst_short}"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if m_gnd := _RE_161_WHILE_ON_SHOCKED_CHILLED_IGNITED_GRO.search(sl):
            k = f"extra_{dst_short}_on_{m_gnd.group(1)}_ground"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "consuming heat" in sl:
            k = f"extra_{dst_short}_consuming_heat"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if "grenade fired in the past" in sl or "in the past 8 seconds" in sl:
            k = "extra_fire_per_grenade_8s" if "grenade" in sl else f"extra_{dst_short}_cond_8s"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        if src_raw in ("cold", "fire", "lightning", "elemental"):
            src_key = "ele" if src_raw == "elemental" else src_raw
            base_k = f"gain_{src_key}_as_{dst_raw}"
        elif src_raw == "physical":
            base_k = f"extra_phys_{dst_short}"
        else:
            base_k = f"extra_{dst_short}"
        if "against frozen" in sl:
            k = f"{base_k}_frozen"
        elif "against heavy stunned" in sl:
            k = f"{base_k}_vs_heavy_stun"
        elif "against chilled" in sl:
            k = f"{base_k}_vs_chilled"
        elif "against shocked" in sl:
            k = f"{base_k}_vs_shocked"
        elif "against dazed" in sl:
            k = f"{base_k}_vs_dazed"
            _add(buckets, "conditionals", k, v)
            return ParsedStatLine(s, "conditionals", k, v)
        else:
            k = base_k
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if "enemies you fully armour break are maimed" in sl:
        _add(buckets, "offence", "maim_on_full_armour_break", 1.0)
        return ParsedStatLine(s, "offence", "maim_on_full_armour_break", 1.0)
    if "enemies you fully armour break cannot regenerate life" in sl:
        _add(buckets, "offence", "broken_armour_no_enemy_regen", 1.0)
        return ParsedStatLine(s, "offence", "broken_armour_no_enemy_regen", 1.0)
    if "fully broken armour you inflict also increases" in sl and "damage taken" in sl:
        _add(buckets, "offence", "broken_armour_ele_taken", 1.0)
        return ParsedStatLine(s, "offence", "broken_armour_ele_taken", 1.0)
    if "effect of fully broken armour" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "fully_broken_armour_effect_inc", v)
        return ParsedStatLine(s, "offence", "fully_broken_armour_effect_inc", v)
    if "damage against enemies with fully broken armour" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "inc_dmg_vs_broken_armour", v)
        return ParsedStatLine(s, "offence", "inc_dmg_vs_broken_armour", v)
    if "armour break duration" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "armour_break_dur_inc", v)
        return ParsedStatLine(s, "utility", "armour_break_dur_inc", v)
    if ("armour break" in sl or _RE_162_BREAK_D_INCREASED_ARMOUR_BROKEN_ARMO.search(sl)) and (
        v := _extract_num(sl)
    ) is not None:
        _add(buckets, "offence", "armour_break_inc", v)
        return ParsedStatLine(s, "offence", "armour_break_inc", v)
    if "rage" in sl and (v := _extract_num(sl)) is not None:
        if m_rg := _RE_EVERY_RAGE_MORE_SPELL_DMG.search(sl):
            val_pr = float(m_rg.group(2)) / max(1.0, float(m_rg.group(1)))
            _add(buckets, "offence", "more_spell_dmg_pct_per_rage", val_pr)
            return ParsedStatLine(s, "offence", "more_spell_dmg_pct_per_rage", val_pr)
        if m_rg := _RE_163_EVERY_D_RAGE_ALSO_GRANTS_D_D_INCREAS.search(sl):
            val_10 = float(m_rg.group(2)) * 10.0 / max(1.0, float(m_rg.group(1)))
            _add(buckets, "offence", "inc_phys_per_10_rage", val_10)
            return ParsedStatLine(s, "offence", "inc_phys_per_10_rage", val_10)
        if m_rg := _RE_164_EVERY_RAGE_ALSO_GRANTS_D_D_INCREASED.search(sl):
            fv = float(m_rg.group(1))
            _add(buckets, "offence", "fire_dmg_pct_per_rage", fv)
            return ParsedStatLine(s, "offence", "fire_dmg_pct_per_rage", fv)
        if "when you use a life flask" in sl:
            _add(buckets, "conditionals", "rage_on_life_flask", v)
            return ParsedStatLine(s, "conditionals", "rage_on_life_flask", v)
        if "spent a frenzy charge recently" in sl:
            _add(buckets, "conditionals", "rage_on_melee_hit_frenzy_recent", v)
            return ParsedStatLine(s, "conditionals", "rage_on_melee_hit_frenzy_recent", v)
        if "more maximum rage" in sl:
            _add(buckets, "conditionals", "more_max_rage_pct", v)
            return ParsedStatLine(s, "conditionals", "more_max_rage_pct", v)
        if "gain up to your maximum rage" in sl:
            _add(buckets, "offence", "rage_fill_chance_on_hit", v)
            return ParsedStatLine(s, "offence", "rage_fill_chance_on_hit", v)
        if "allies" in sl and "regenerate" in sl:
            _add(buckets, "conditionals", "allies_rage_regen_cond", v)
            return ParsedStatLine(s, "conditionals", "allies_rage_regen_cond", v)
        if "minion" in sl:
            _add(buckets, "conditionals", "minion_dmg_per_rage", v)
            return ParsedStatLine(s, "conditionals", "minion_dmg_per_rage", v)
        if "totem" in sl:
            _add(buckets, "conditionals", "totem_rage_cond", v)
            return ParsedStatLine(s, "conditionals", "totem_rage_cond", v)
        if _RE_165_D_D_TO_MAXIMUM_RAGE.search(sl):
            if "requires glory in the past" in sl:
                _add(buckets, "conditionals", "max_rage_if_glory_skill_20s", v)
                return ParsedStatLine(s, "conditionals", "max_rage_if_glory_skill_20s", v)
            k = "max_rage"
        elif "on melee hit" in sl or "on hit" in sl:
            k = "rage_on_melee_hit"
        else:
            k = "rage_effect_or_gain"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if "aggravate any bleeding on targets" in sl:
        _add(buckets, "offence", "aggravate_old_bleed", 1.0)
        return ParsedStatLine(s, "offence", "aggravate_old_bleed", 1.0)
    if "magnitude of bleeding also apply to blood ground" in sl:
        _add(buckets, "offence", "blood_ground_bleed_scaling", 1.0)
        return ParsedStatLine(s, "offence", "blood_ground_bleed_scaling", 1.0)
    if ("bleed" in sl or "blood loss" in sl or "aggravat" in sl) and (v := _extract_num(sl)) is not None:
        if "more" in sl and "magnitude" in sl:
            k = "more_bleed_mag_pct"
        elif "faster" in sl:
            k = "bleed_faster_pct"
        elif "duration" in sl:
            k = "inc_bleed_dur"
        elif "chance" in sl:
            if "knock back" in sl or "knockback" in sl:
                _add(buckets, "utility", "knockback_vs_bleeding_chance", v)
                return ParsedStatLine(s, "utility", "knockback_vs_bleeding_chance", v)
            if "maim" in sl:
                _add(buckets, "conditionals", "maim_vs_bleeding_chance", v)
                return ParsedStatLine(s, "conditionals", "maim_vs_bleeding_chance", v)
            if "aggravat" in sl:
                _add(buckets, "conditionals", "aggravate_bleed_chance", v)
                return ParsedStatLine(s, "conditionals", "aggravate_bleed_chance", v)
            k = "bleed_chance"
        elif "magnitude" in sl or "damage" in sl or "blood loss" in sl:
            if "against bleeding" in sl:
                _add(buckets, "conditionals", "attack_dmg_vs_bleeding", v)
                return ParsedStatLine(s, "conditionals", "attack_dmg_vs_bleeding", v)
            if "recently" in sl or "consumed bleeding" in sl or "for each time you have hit" in sl:
                _add(buckets, "conditionals", "bleed_mag_cond", v)
                return ParsedStatLine(s, "conditionals", "bleed_mag_cond", v)
            k = "bleed_mag_inc"
        else:
            k = ""
        if k:
            _add(buckets, "offence", k, v)
            return ParsedStatLine(s, "offence", k, v)
    if ("impale" in sl or "buried blade" in sl) and (v := _extract_num(sl)) is not None:
        if "reduced life regeneration rate of targets per impale" in sl:
            _add(buckets, "utility", "enemy_life_regen_red_per_impale", v)
            return ParsedStatLine(s, "utility", "enemy_life_regen_red_per_impale", v)
        if "maximum impales" in sl:
            _add(buckets, "offence", "max_impales_add", v)
            return ParsedStatLine(s, "offence", "max_impales_add", v)
        if "extract an additional impale" in sl:
            _add(buckets, "offence", "impale_extra_extract_chance", v)
            return ParsedStatLine(s, "offence", "impale_extra_extract_chance", v)
        if "per impale you have extracted" in sl:
            _add(buckets, "conditionals", "impale_mag_per_extracted_8s", v)
            return ParsedStatLine(s, "conditionals", "impale_mag_per_extracted_8s", v)
        if "buried blade" in sl and "presence" in sl:
            if "shock" in sl:
                ck = "buried_blade_presence_shock_mag"
            elif "lightning" in sl:
                ck = "buried_blade_presence_light_dmg"
            else:
                ck = "buried_blade_presence_dmg"
            _add(buckets, "conditionals", ck, v)
            return ParsedStatLine(s, "conditionals", ck, v)
        if "poison" in sl and "per impale" in sl:
            _add(buckets, "conditionals", "poison_mag_per_impale", v)
            return ParsedStatLine(s, "conditionals", "poison_mag_per_impale", v)
        if "curse" in sl and "per impale" in sl:
            _add(buckets, "conditionals", "curse_mag_per_impale", v)
            return ParsedStatLine(s, "conditionals", "curse_mag_per_impale", v)
        k = "buried_blade_limit" if "limit" in sl else "impale_effect_inc"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if "blind" in sl and (v := _extract_num(sl)) is not None:
        if "blind effect per darkness spent" in sl:
            _add(buckets, "conditionals", "blind_eff_per_dark_spent_8s", v)
            return ParsedStatLine(s, "conditionals", "blind_eff_per_dark_spent_8s", v)
        if "physical damage per blinded enemy" in sl:
            _add(buckets, "offence", "inc_phys_per_blinded_in_presence", v)
            return ParsedStatLine(s, "offence", "inc_phys_per_blinded_in_presence", v)
        if "damage" in sl:
            k = "inc_hit_vs_blinded"
        elif "chance" in sl:
            k = "blind_chance_on_hit"
        elif "blind effect" in sl:
            k = "blind_effect_inc"
        else:
            k = ""
        if k:
            _add(buckets, "offence", k, v)
            return ParsedStatLine(s, "offence", k, v)
    if "damage with hits is lucky against heavy stunned enemies" in sl:
        _add(buckets, "offence", "lucky_hit_vs_heavy_stun", 1.0)
        return ParsedStatLine(s, "offence", "lucky_hit_vs_heavy_stun", 1.0)
    if "hits that heavy stun enemies have culling strike" in sl:
        _add(buckets, "offence", "culling_on_heavy_stun", 1.0)
        return ParsedStatLine(s, "offence", "culling_on_heavy_stun", 1.0)
    if ("stun buildup" in sl or "immobilisation buildup" in sl or "crushing blow" in sl or "stun duration" in sl) and (
        v := _extract_num(sl)
    ) is not None:
        if "immobilis" in sl and "against constructs" in sl:
            _add(buckets, "conditionals", "immob_buildup_vs_constructs", v)
            return ParsedStatLine(s, "conditionals", "immob_buildup_vs_constructs", v)
        if "minion" in sl:
            _add(buckets, "conditionals", "minion_stun_buildup_inc", v)
            return ParsedStatLine(s, "conditionals", "minion_stun_buildup_inc", v)
        if "parry" in sl and "stun buildup" in sl:
            _add(buckets, "conditionals", "parry_stun_buildup_inc", v)
            return ParsedStatLine(s, "conditionals", "parry_stun_buildup_inc", v)
        if any(tok in sl for tok in ("ballista", "hazard", "ambushing", "trap")):
            ck_bi = "immob_buildup_scoped_cond" if "immobilis" in sl else "stun_buildup_scoped_cond"
            _add(buckets, "conditionals", ck_bi, v)
            return ParsedStatLine(s, "conditionals", ck_bi, v)
        if "within 2 metres" in sl:
            _add(buckets, "conditionals", "stun_buildup_close_range_inc", v)
            return ParsedStatLine(s, "conditionals", "stun_buildup_close_range_inc", v)
        if "recently" in sl or "in the past" in sl or "if you have" in sl or "if you've" in sl:
            _add(buckets, "conditionals", "stun_buildup_cond", v)
            return ParsedStatLine(s, "conditionals", "stun_buildup_cond", v)
        if "immobilis" in sl:
            k = "immob_buildup_more" if "more" in sl else "immob_buildup_inc"
        else:
            k = "stun_buildup_inc"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)

    # 13b. Explicit Elemental Ailment Mechanics (ZERO catch-all fallback to `ailment_chance_inc`!)
    if m := _RE_166_ENEMIES_IGNITED_FROZEN_CHILLED_SHOCK.search(
        sl,
    ):
        v = float(m.group(1))
        k = f"enemy_{m.group(2)}_res_red_on_ailment"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)
    if "enemies ignited by you permanently take" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "ignited_enemy_fire_taken_per_s", v)
        return ParsedStatLine(s, "offence", "ignited_enemy_fire_taken_per_s", v)
    if (
        "enemies standing on" in sl
        and "ground take" in sl
        and "increased" in sl
        and (v := _extract_num(sl)) is not None
    ):
        _add(buckets, "offence", "enemy_ele_dmg_taken_ground", v)
        return ParsedStatLine(s, "offence", "enemy_ele_dmg_taken_ground", v)
    if "for each type of elemental ailment on enemy" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "dmg_per_ele_ailment", v)
        return ParsedStatLine(s, "offence", "dmg_per_ele_ailment", v)
    if "increased area of effect" in sl and "ignited" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "inc_aoe_per_ignited", v)
        return ParsedStatLine(s, "utility", "inc_aoe_per_ignited", v)
    if "shocking hits have a" in sl and "also shock enemies" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "clear", "shock_prolif_chance", v)
        return ParsedStatLine(s, "clear", "shock_prolif_chance", v)
    if "chance on consuming a shock on an enemy to reapply it" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "shock_reapply_chance", v)
        return ParsedStatLine(s, "offence", "shock_reapply_chance", v)
    if "for freeze you inflict to be consumable" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "freeze_consumable_chance", v)
        return ParsedStatLine(s, "offence", "freeze_consumable_chance", v)
    if (
        any(w in sl for w in ("freeze", "frozen", "chill", "shock", "ignite", "flammabil", "burning", "ailment"))
        and (v := _extract_num(sl)) is not None
    ):
        k = ""
        if "frozen by you take" in sl:
            k = "frozen_cold_taken"
        elif "damage" in sl and (
            "affected by" in sl
            or "against" in sl
            or "recently" in sl
            or "while ignited" in sl
            or "while chilled" in sl
            or "while shocked" in sl
        ):
            k = "inc_dmg_with_ailment_cond"
        elif "freeze buildup" in sl:
            k = "freeze_buildup_inc"
        elif "chance to shock" in sl:
            k = "shock_chance_inc"
        elif "flammabil" in sl:
            k = "flammability_mag_inc"
        elif "faster" in sl:
            if "damaging ailments" in sl:
                emitted_k = ""
                if profile.uses_bleed:
                    _add(buckets, "offence", "bleed_faster_pct", v)
                    emitted_k = "bleed_faster_pct"
                if profile.uses_ignite:
                    _add(buckets, "offence", "ignite_faster_pct", v)
                    emitted_k = emitted_k or "ignite_faster_pct"
                if profile.uses_poison:
                    _add(buckets, "offence", "poison_faster_pct", v)
                    emitted_k = emitted_k or "poison_faster_pct"
                if emitted_k:
                    return ParsedStatLine(s, "offence", emitted_k, v)
                return ParsedStatLine(s, None, None, 0.0, miss_reason="damaging_ailment_unused")
            k = "ignite_faster_pct"
        elif "duration" in sl and "skill effect duration" not in sl:
            if "on beasts" in sl:
                _add(buckets, "conditionals", "ailment_dur_on_beasts", v)
                return ParsedStatLine(s, "conditionals", "ailment_dur_on_beasts", v)
            k = "ignite_dur_more" if ("more" in sl and "ignite" in sl) else "ailment_dur_inc"
        elif "magnitude" in sl or "effect of" in sl:
            if _NON_PLAYER_RECIPIENT_RE.search(sl):
                k_np = "non_player_ailment_mag_more" if "more " in sl else "non_player_ailment_mag_inc"
                _add(buckets, "conditionals", k_np, v)
                return ParsedStatLine(s, "conditionals", k_np, v)
            if "ignite magnitude" in sl or "magnitude of ignite" in sl:
                k = "ignite_mag_more" if "more " in sl else "ignite_mag_inc"
            elif "more " in sl:
                k = "ailment_mag_more"
            elif "trap" in sl and "non-damaging ailments" in sl:
                _add(buckets, "conditionals", "trap_ailment_mag_cond", v)
                return ParsedStatLine(s, "conditionals", "trap_ailment_mag_cond", v)
            else:
                k = "ailment_mag_vs_marked" if "against marked" in sl else "ailment_mag_inc"
        elif (
            "chance to inflict ailments" in sl
            or "chance to ignite" in sl
            or "chance to chill" in sl
            or "chance to freeze" in sl
        ):
            k = "ailment_chance_inc"
        if k:
            _add(buckets, "offence", k, v)
            return ParsedStatLine(s, "offence", k, v)

    # 13c. Explicit Offensive Debuffs, Splash, Wither, Stances, Warcries, Marks, Banners, Heralds, Combo (ZERO mixed-unit buckets!)
    if sl == "strikes deal splash damage":
        _add(buckets, "clear", "strike_splash", 1.0)
        return ParsedStatLine(s, "clear", "strike_splash", 1.0)
    if "withered you inflict also increases chaos hit damage taken" in sl:
        _add(buckets, "offence", "wither_chaos_hit_taken", 1.0)
        return ParsedStatLine(s, "offence", "wither_chaos_hit_taken", 1.0)
    if "chance for damage with hits to be lucky" in sl and (v := _extract_num(sl)) is not None:
        if "trap" in sl:
            k_trap = (
                "trap_lucky_hit_dmg_chance_1st"
                if "first trap" in sl
                else (
                    "trap_lucky_hit_dmg_chance_2nd"
                    if "second trap" in sl
                    else ("trap_lucky_hit_dmg_chance_3rd" if "third trap" in sl else "trap_lucky_hit_dmg_chance")
                )
            )
            _add(buckets, "conditionals", k_trap, v)
            return ParsedStatLine(s, "conditionals", k_trap, v)
        _add(buckets, "offence", "lucky_hit_dmg_chance", v)
        return ParsedStatLine(s, "offence", "lucky_hit_dmg_chance", v)
    if "chance to maim on hit" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "maim_chance_on_hit", v)
        return ParsedStatLine(s, "offence", "maim_chance_on_hit", v)
    if "enemies are maimed for" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "maim_on_unpin_dur", v)
        return ParsedStatLine(s, "offence", "maim_on_unpin_dur", v)
    if "enemies are intimidated for" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "intimidate_on_immobilise_dur", v)
        return ParsedStatLine(s, "offence", "intimidate_on_immobilise_dur", v)
    if "chance to intimidate on hit" in sl and (v := _extract_num(sl)) is not None:
        if "boosted skills" in sl:
            _add(buckets, "conditionals", "boosted_intimidate_chance", v)
            return ParsedStatLine(s, "conditionals", "boosted_intimidate_chance", v)
        _add(buckets, "offence", "intimidate_chance", v)
        return ParsedStatLine(s, "offence", "intimidate_chance", v)
    if "effect of intimidate" in sl and (v := _extract_num(sl)) is not None:
        if "boosted skills" in sl:
            _add(buckets, "conditionals", "boosted_intimidate_effect_inc", v)
            return ParsedStatLine(s, "conditionals", "boosted_intimidate_effect_inc", v)
        _add(buckets, "offence", "intimidate_effect_inc", v)
        return ParsedStatLine(s, "offence", "intimidate_effect_inc", v)
    if "hinder duration" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "hinder_dur_inc", v)
        return ParsedStatLine(s, "utility", "hinder_dur_inc", v)
    if "warcries empower an additional attack" in sl:
        _add(buckets, "offence", "warcry_extra_empower", 1.0)
        return ParsedStatLine(s, "offence", "warcry_extra_empower", 1.0)
    if "you have onslaught while at maximum satiated" in sl:
        _add(buckets, "offence", "onslaught_at_max_satiated", 1.0)
        return ParsedStatLine(s, "offence", "onslaught_at_max_satiated", 1.0)
    if "herald skills have" in sl and "area of effect" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "herald_aoe_inc", v)
        return ParsedStatLine(s, "utility", "herald_aoe_inc", v)

    # Split Warcry mechanics by exact unit/mechanic
    if ("warcry" in sl or "warcries" in sl or "warcried" in sl) and (v := _extract_num(sl)) is not None:
        if "cooldown" in sl:
            _add(buckets, "utility", "warcry_cdr", v)
            return ParsedStatLine(s, "utility", "warcry_cdr", v)
        if "area of effect" in sl:
            _add(buckets, "utility", "warcry_aoe_inc", v)
            return ParsedStatLine(s, "utility", "warcry_aoe_inc", v)
        if "duration" in sl:
            _add(buckets, "utility", "warcry_duration_inc", v)
            return ParsedStatLine(s, "utility", "warcry_duration_inc", v)
        if "warcried recently" in sl or "different warcry you've used recently" in sl:
            _add(buckets, "offence", "dmg_per_recent_warcry", v)
            return ParsedStatLine(s, "offence", "dmg_per_recent_warcry", v)
        if "total power counted by warcries" in sl:
            _add(buckets, "offence", "warcry_power_inc", v)
            return ParsedStatLine(s, "offence", "warcry_power_inc", v)
        if "minimum of" in sl and "power" in sl:
            _add(buckets, "offence", "warcry_min_power", v)
            return ParsedStatLine(s, "offence", "warcry_min_power", v)
        if "chance to empower" in sl:
            _add(buckets, "offence", "warcry_empower_chance", v)
            return ParsedStatLine(s, "offence", "warcry_empower_chance", v)
        if "damage with warcries" in sl:
            _add(buckets, "offence", "warcry_dmg_inc", v)
            return ParsedStatLine(s, "offence", "warcry_dmg_inc", v)

    # Split Banner mechanics by exact unit/mechanic
    if "banner" in sl and (v := _extract_num(sl)) is not None:
        if "area of effect" in sl:
            _add(buckets, "utility", "banner_aoe_inc", v)
            return ParsedStatLine(s, "utility", "banner_aoe_inc", v)
        if "duration" in sl:
            _add(buckets, "utility", "banner_duration_inc", v)
            return ParsedStatLine(s, "utility", "banner_duration_inc", v)
        if "aura magnitudes" in sl:
            _add(buckets, "offence", "banner_aura_mag_inc", v)
            return ParsedStatLine(s, "offence", "banner_aura_mag_inc", v)
        if "glory generation" in sl:
            _add(buckets, "utility", "banner_glory_gen_inc", v)
            return ParsedStatLine(s, "utility", "banner_glory_gen_inc", v)
        if "linger" in sl:
            _add(buckets, "utility", "banner_linger_s", v)
            return ParsedStatLine(s, "utility", "banner_linger_s", v)

    # Split Mark mechanics by exact unit/mechanic
    if "mark" in sl and (v := _extract_num(sl)) is not None:
        if "movement speed" in sl:
            _add(buckets, "conditionals", "move_speed_if_mark_recent", v)
            return ParsedStatLine(s, "conditionals", "move_speed_if_mark_recent", v)
        if "duration" in sl:
            _add(buckets, "utility", "mark_duration_inc", v)
            return ParsedStatLine(s, "utility", "mark_duration_inc", v)
        if "use speed" in sl:
            _add(buckets, "utility", "mark_use_speed_inc", v)
            return ParsedStatLine(s, "utility", "mark_use_speed_inc", v)
        if "effect of your mark skills" in sl:
            _add(buckets, "offence", "mark_effect_inc", v)
            return ParsedStatLine(s, "offence", "mark_effect_inc", v)
        if "critical weakness" in sl:
            _add(buckets, "offence", "mark_crit_weakness_stacks", v)
            return ParsedStatLine(s, "offence", "mark_crit_weakness_stacks", v)

    # Split Combo mechanics by exact unit/mechanic
    if "combo" in sl and (v := _extract_num(sl)) is not None:
        if "damage per combo consumed" in sl:
            _add(buckets, "offence", "inc_dmg_per_combo_consumed", v)
            return ParsedStatLine(s, "offence", "inc_dmg_per_combo_consumed", v)
        if "lose combo" in sl and "slower" in sl:
            _add(buckets, "utility", "combo_slower_loss_pct", v)
            return ParsedStatLine(s, "utility", "combo_slower_loss_pct", v)
        if "build an additional combo" in sl:
            _add(buckets, "offence", "combo_extra_gain_chance", v)
            return ParsedStatLine(s, "offence", "combo_extra_gain_chance", v)

    # Split Stance / Satiated / Arena buff mechanics by exact unit/mechanic (ZERO catch-all `else:`!)
    if "satiated each second while standing on blood ground" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "satiated_per_s_blood_ground", v)
        return ParsedStatLine(s, "offence", "satiated_per_s_blood_ground", v)
    if "gain champion of sarn for" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "champion_of_sarn_dur_s", v)
        return ParsedStatLine(s, "offence", "champion_of_sarn_dur_s", v)
    if "gain champion of theopolis for" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "champion_of_theopolis_dur_s", v)
        return ParsedStatLine(s, "offence", "champion_of_theopolis_dur_s", v)
    if "become a master of the arena for" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "offence", "master_of_arena_dur_s", v)
        return ParsedStatLine(s, "offence", "master_of_arena_dur_s", v)

    # 13d. Multiplicative "more" Damage Multipliers (NEVER merged into additive `inc_attack` or `inc_light`!)
    if (
        _RE_167_BMORE_B_BDAMAGE_B.search(sl)
        and "damage taken" not in sl
        and "damage over time" not in sl
        and "critical damage bonus" not in sl
        and (v := _extract_num(sl)) is not None
    ):
        if "heavy stunned" in sl:
            k = "more_dmg_heavy_stun"
        elif "low life" in sl:
            if "when you are hit" in sl:
                _add(buckets, "conditionals", "more_dmg_hit_on_low_life_8s", v)
                return ParsedStatLine(s, "conditionals", "more_dmg_hit_on_low_life_8s", v)
            k = "more_dmg_low_life"
        elif "open weakness" in sl:
            k = "more_dmg_open_weakness"
        elif "blood boils" in sl:
            k = "more_dmg_blood_boils"
        elif "missing concentration" in sl:
            k = "more_dmg_missing_concentration"
        elif "maximum lightning" in sl:
            k = "more_max_light_dmg"
        else:
            if _NON_PLAYER_RECIPIENT_RE.search(sl):
                _add(buckets, "conditionals", "non_player_more_dmg", v)
                return ParsedStatLine(s, "conditionals", "non_player_more_dmg", v)
            k = "more_dmg_conditional"
        _add(buckets, "offence", k, v)
        return ParsedStatLine(s, "offence", k, v)

    # 13e. Flat Added Attack Damage & Explicit Increased Damage Scaling (ONLY additive increased damage!)
    if m_add := _RE_168_ADDS_D_D_TO_D_D_PHYSICAL_FIRE_COLD_L.search(
        sl,
    ):
        lo, hi = float(m_add.group(1)), float(m_add.group(2))
        el_tag = {"physical": "phys", "fire": "fire", "cold": "cold", "lightning": "light", "chaos": "chaos"}[
            m_add.group(3)
        ]
        _add(buckets, "offence", f"flat_atk_{el_tag}_min", lo)
        _add(buckets, "offence", f"flat_atk_{el_tag}_max", hi)
        return ParsedStatLine(s, "offence", f"flat_atk_{el_tag}_min", lo)
    if "chaos damage per darkness spent" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "inc_chaos_per_dark_spent_8s", v)
        return ParsedStatLine(s, "conditionals", "inc_chaos_per_dark_spent_8s", v)
    if m_hd := _RE_169_D_D_INCREASED_COLD_FIRE_LIGHTNING_CH.search(
        sl,
    ):
        v = float(m_hd.group(1))
        dmg_short = {"cold": "cold", "fire": "fire", "lightning": "light", "chaos": "chaos", "physical": "phys"}[
            m_hd.group(2)
        ]
        k = f"inc_{dmg_short}_while_herald_of_{m_hd.group(3)}"
        _add(buckets, "conditionals", k, v)
        return ParsedStatLine(s, "conditionals", k, v)
    if "while affected by a herald" in sl and "damage" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "conditionals", "inc_dmg_while_herald", v)
        return ParsedStatLine(s, "conditionals", "inc_dmg_while_herald", v)
    if (
        "damage" in sl
        and "damage taken" not in sl
        and "damage prevented" not in sl
        and "damage of enemies" not in sl
        and "deal no damage" not in sl
        and "more damage" not in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and not _RE_145_B_REDUCED_LESS_B.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        k = ""
        if "frenzy charge" in sl and "8 seconds" in sl:
            k = "frenzy_dmg_8s"
        elif "attack damage while on full life" in sl:
            k = "inc_atk_full_life"
        elif "attack damage while on low life" in sl:
            k = "inc_atk_low_life"
        elif "damage with shades" in sl:
            k = "shade_dmg_inc"
        elif "per curse on you" in sl:
            k = "inc_dmg_per_curse_on_you"
        elif "against demons" in sl or "against undead" in sl:
            k = "inc_dmg_vs_demons_undead"
        elif "per 15 strength" in sl:
            k = "inc_dmg_per_15_str"
        elif "lowest attribute" in sl:
            k = "inc_dmg_per_5_lowest_attr"
        elif "per glory consumed" in sl:
            k = "inc_atk_per_glory_consumed"
        elif "critical hit in the past 8 seconds" in sl:
            k = "inc_dmg_recent_crit_8s"
        elif "triggered a skill recently" in sl:
            k = "inc_dmg_recent_trigger"
        elif "against immobilised enemies" in sl:
            k = "inc_dmg_vs_immobilised"
        elif "against maimed enemies" in sl:
            k = "inc_dmg_vs_maimed"
        elif "against hindered enemies" in sl:
            k = "inc_dmg_vs_hindered"
        elif "against high alert enemies" in sl:
            k = "inc_dmg_vs_high_alert"
        elif "while surrounded" in sl:
            k = "inc_atk_while_surrounded"
        elif "while moving" in sl:
            k = "inc_atk_while_moving"
        elif "heavy stunned recently" in sl:
            k = "inc_atk_if_heavy_stunned"
        elif "no life flask uses left" in sl:
            k = "inc_atk_no_life_flask"
        elif "used a life flask in the past 8 seconds" in sl:
            k = "inc_dmg_recent_life_flask"
        elif "active charm" in sl:
            k = "inc_dmg_active_charm"
        elif "ready stance recently" in sl:
            k = "inc_dmg_ready_stance"
        elif "ancestrally boosted" in sl or "boosted skills deal" in sl:
            k = "inc_dmg_boosted"
        elif "channelling skills deal" in sl:
            k = "inc_dmg_channelling"
        elif "empowered" in sl:
            k = "inc_empowered"
        elif "ambush" in sl:
            k = "inc_ambush"
        elif "dagger" in sl:
            k = "inc_dagger"
        elif "sword" in sl:
            k = "inc_sword"
        elif "two handed melee" in sl:
            k = "inc_2h_melee"
        elif "two handed" in sl:
            k = "inc_2h"
        elif "chaos damage over time" in sl and "per " in sl and "chaos resistance" in sl:
            k = "chaos_dot_per_capped_chaos_res"
        elif "gain added" in sl and "equal to" in sl:
            if "physical" in sl and "life cost" in sl:
                k = "added_phys_pct_of_life_cost"
            elif "fire" in sl:
                k = "added_fire_equal_to_ratio"
            elif "cold" in sl:
                k = "added_cold_equal_to_ratio"
            elif "lightning" in sl:
                k = "added_light_equal_to_ratio"
            else:
                k = "added_dmg_equal_to_ratio"
        elif "area damage" in sl and not _RE_170_BSPELLS_B.search(sl):
            k = "inc_area"
        elif "physical damage" in sl:
            k = "inc_phys"
        elif "elemental damage with attack" in sl:
            if "if you've used a flask" in sl or "used a flask in the past" in sl:
                _add(buckets, "conditionals", "inc_ele_atk_flask_recent", v)
                return ParsedStatLine(s, "conditionals", "inc_ele_atk_flask_recent", v)
            k = "inc_ele_attack"
        elif "elemental damage" in sl:
            k = "inc_ele"
        elif "lucky" in sl and "lightning" in sl:
            k = "lucky_light_hit_dmg_chance"
        elif "connected red support" in sl:
            _add(buckets, "conditionals", "inc_dmg_per_red_support", v)
            return ParsedStatLine(s, "conditionals", "inc_dmg_per_red_support", v)
        elif "cold damage" in sl and "lucky" not in sl:
            k = "inc_cold"
        elif "fire damage" in sl and "lucky" not in sl:
            if "in the past" in sl or "recently" in sl or "if you've" in sl:
                _add(buckets, "conditionals", "fire_dmg_cond", v)
                return ParsedStatLine(s, "conditionals", "fire_dmg_cond", v)
            k = "inc_fire"
        elif "lightning damage" in sl and "lucky" not in sl:
            k = "inc_light"
        elif "chaos damage" in sl:
            k = "inc_chaos"
        elif "melee damage" in sl:
            if "against heavy stunned" in sl:
                _add(buckets, "conditionals", "inc_melee_vs_heavy_stunned", v)
                return ParsedStatLine(s, "conditionals", "inc_melee_vs_heavy_stunned", v)
            if "if you've dealt a" in sl and "projectile" in sl and "attack" in sl:
                _add(buckets, "conditionals", "inc_melee_if_proj_hit_8s", v)
                return ParsedStatLine(s, "conditionals", "inc_melee_if_proj_hit_8s", v)
            k = "inc_melee"
        elif "herald" in sl:
            k = "herald_dmg_inc"
        elif _RE_171_D_D_INCREASED_DAMAGE.fullmatch(sl):
            k = "inc_generic_dmg"
        elif _RE_172_D_D_INCREASED_ATTACK_DAMAGE_WHILE_DU.fullmatch(
            sl,
        ):
            k = "inc_attack"
        if k:
            _add(buckets, "offence", k, v)
            return ParsedStatLine(s, "offence", k, v)

    # 14. Utility (Movement Speed, AoE — stored ONCE in `utility`!, CDR, Duration, Presence, Charms, Glory, Shades, Darkness, Aura Magnitude, Weapon Swap, Strike Range, Knockback, Rarity, Skill Slots)
    if ("movement speed" in sl or "sprint" in sl) and (v := _extract_num(sl)) is not None:
        if "penalty" in sl:
            if "while readied" in sl:
                _add(buckets, "conditionals", "ms_penalty_red_while_readied", v)
                return ParsedStatLine(s, "conditionals", "ms_penalty_red_while_readied", v)
            if "fire skills" in sl:
                _add(buckets, "utility", "fire_ms_penalty_red", v)
                return ParsedStatLine(s, "utility", "fire_ms_penalty_red", v)
            if "cold skills" in sl:
                _add(buckets, "utility", "cold_ms_penalty_red", v)
                return ParsedStatLine(s, "utility", "cold_ms_penalty_red", v)
            if "lightning skills" in sl:
                _add(buckets, "utility", "light_ms_penalty_red", v)
                return ParsedStatLine(s, "utility", "light_ms_penalty_red", v)
            if "most numerous" in sl or "support gem" in sl:
                _add(buckets, "conditionals", "ms_penalty_red_if_green_supports", v)
                return ParsedStatLine(s, "conditionals", "ms_penalty_red_if_green_supports", v)
            _add(buckets, "utility", "ms_penalty_red", v)
            return ParsedStatLine(s, "utility", "ms_penalty_red", v)
        if not _RE_173_B_REDUCED_LESS_ENEMIES_MINIONS_COMPA.search(sl):
            if _NON_PLAYER_RECIPIENT_RE.search(sl):
                _add(buckets, "conditionals", "non_player_move_speed", v)
                return ParsedStatLine(s, "conditionals", "non_player_move_speed", v)
            if "while sprinting" in sl:
                _add(buckets, "conditionals", "move_speed_while_sprinting", v)
                return ParsedStatLine(s, "conditionals", "move_speed_while_sprinting", v)
            if "while surrounded" in sl:
                _add(buckets, "conditionals", "move_speed_while_surrounded", v)
                return ParsedStatLine(s, "conditionals", "move_speed_while_surrounded", v)
            if "while in stealth" in sl:
                _add(buckets, "conditionals", "move_speed_in_stealth", v)
                return ParsedStatLine(s, "conditionals", "move_speed_in_stealth", v)
            if "active charm" in sl:
                _add(buckets, "conditionals", "move_speed_active_charm", v)
                return ParsedStatLine(s, "conditionals", "move_speed_active_charm", v)
            if "support gems socketed" in sl:
                _add(buckets, "conditionals", "move_speed_if_green_supports", v)
                return ParsedStatLine(s, "conditionals", "move_speed_if_green_supports", v)
            if "while an enemy" in sl or "open weakness" in sl or "in your presence" in sl:
                _add(buckets, "conditionals", "move_speed_cond", v)
                return ParsedStatLine(s, "conditionals", "move_speed_cond", v)
            if "in the past" in sl or "recently" in sl or "for each time you've blocked" in sl:
                _add(buckets, "conditionals", "move_speed_cond", v)
                return ParsedStatLine(s, "conditionals", "move_speed_cond", v)
            _add(buckets, "utility", "move_speed", v)
            return ParsedStatLine(s, "utility", "move_speed", v)
    if "sand disk" in sl and (v := _extract_num(sl)) is not None:
        is_red = _RE_145_B_REDUCED_LESS_B.search(sl) is not None
        if "wind blade" in sl:
            _add(buckets, "offence", "sand_disk_wind_blade", v)
            return ParsedStatLine(s, "offence", "sand_disk_wind_blade", v)
        if "travel distance" in sl:
            if is_red:
                _add(buckets, "downsides", "reduced_sand_disk_travel_distance", v)
                return ParsedStatLine(s, "downsides", "reduced_sand_disk_travel_distance", v)
            _add(buckets, "utility", "sand_disk_travel_distance_inc", v)
            return ParsedStatLine(s, "utility", "sand_disk_travel_distance_inc", v)
        if is_red:
            _add(buckets, "downsides", "reduced_sand_disk_aoe", v)
            return ParsedStatLine(s, "downsides", "reduced_sand_disk_aoe", v)
        _add(buckets, "utility", "sand_disk_aoe_inc", v)
        return ParsedStatLine(s, "utility", "sand_disk_aoe_inc", v)
    if (
        ("area of effect" in sl or "strike range" in sl or "melee range" in sl)
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and not _RE_145_B_REDUCED_LESS_B.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        k = ""
        if "presence" in sl:
            k = "presence_aoe_inc"
        elif "range" in sl:
            k = "melee_range_inc"
        elif "surrounded area of effect" in sl:
            k = "surrounded_aoe_inc"
        elif "boosted skills" in sl or "ancestrally boosted" in sl:
            k = "boosted_aoe_inc"
        elif "ground surfaces" in sl:
            k = "ground_surface_aoe_more"
        elif "while readied" in sl:
            _add(buckets, "conditionals", "aoe_while_readied", v)
            return ParsedStatLine(s, "conditionals", "aoe_while_readied", v)
        elif "stunned an enemy" in sl:
            _add(buckets, "conditionals", "aoe_if_stunned_recently", v)
            return ParsedStatLine(s, "conditionals", "aoe_if_stunned_recently", v)
        elif "trap" in sl or "grenade" in sl or "hazard" in sl:
            _add(buckets, "conditionals", "scoped_aoe_inc", v)
            return ParsedStatLine(s, "conditionals", "scoped_aoe_inc", v)
        elif not _RE_174_B_CURSES_SPELLS_MINIONS_OFFERINGS_CO.search(sl):
            k = "inc_aoe"
        if k:
            _add(buckets, "utility", k, v)
            return ParsedStatLine(s, "utility", k, v)
    if "cooldown" in sl and not _NON_PLAYER_RECIPIENT_RE.search(sl) and (v := _extract_num(sl)) is not None:
        if "cooldown use" in sl:
            if "trap" in sl or "grenade" in sl:
                _add(buckets, "conditionals", "trap_or_grenade_cooldown_uses", v)
                return ParsedStatLine(s, "conditionals", "trap_or_grenade_cooldown_uses", v)
            _add(buckets, "utility", "extra_cooldown_uses", v)
            return ParsedStatLine(s, "utility", "extra_cooldown_uses", v)
        if "trap" in sl or "grenade" in sl or "hazard" in sl:
            _add(buckets, "conditionals", "scoped_cdr_inc", v)
            return ParsedStatLine(s, "conditionals", "scoped_cdr_inc", v)
        k = "warcry_cdr" if "warcry" in sl else "cdr_inc"
        _add(buckets, "utility", k, v)
        return ParsedStatLine(s, "utility", k, v)
    if "collect all remnants in your presence when stealth breaks" in sl:
        _add(buckets, "utility", "collect_remnants_on_stealth_break", 1.0)
        return ParsedStatLine(s, "utility", "collect_remnants_on_stealth_break", 1.0)
    if sl.startswith("grants skill:") and "life remnants" in sl:
        _add(buckets, "utility", "grants_life_remnants", 1.0)
        return ParsedStatLine(s, "utility", "grants_life_remnants", 1.0)
    if ("remnants" in sl or "remnant" in sl) and "reappear once" in sl:
        _add(buckets, "utility", "remnant_reappear_once", 1.0)
        return ParsedStatLine(s, "utility", "remnant_reappear_once", 1.0)
    if ("remnants" in sl or "remnant" in sl) and (v := _extract_num(sl)) is not None:
        if "increased effect" in sl:
            _add(buckets, "utility", "remnant_effect_inc", v)
            return ParsedStatLine(s, "utility", "remnant_effect_inc", v)
        if "additional remnant" in sl:
            _add(buckets, "utility", "extra_remnant_chance", v)
            return ParsedStatLine(s, "utility", "extra_remnant_chance", v)
        if "further away" in sl:
            _add(buckets, "utility", "remnant_pickup_range_inc", v)
            return ParsedStatLine(s, "utility", "remnant_pickup_range_inc", v)
        if "grant their effects twice" in sl:
            _add(buckets, "utility", "remnant_double_chance", v)
            return ParsedStatLine(s, "utility", "remnant_double_chance", v)
    if (
        "duration" in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and (v := _extract_num(sl)) is not None
        and ("hazard" in sl or "trap" in sl or "grenade" in sl)
        and "reduced" not in sl
        and "less" not in sl
    ):
        _add(buckets, "conditionals", "scoped_dur_inc", v)
        return ParsedStatLine(s, "conditionals", "scoped_dur_inc", v)
    if (
        "duration" in sl
        and not _NON_PLAYER_RECIPIENT_RE.search(sl)
        and not _RE_175_B_REDUCED_LESS_OFFERINGS_CURSES_POIS.search(sl)
        and (v := _extract_num(sl)) is not None
    ):
        if "charge duration" in sl:
            k = "charge_duration_inc"
        elif "per enemy you've frozen" in sl:
            k = "skill_dur_per_frozen_recent"
        elif "shade" in sl:
            k = "shade_dur_inc"
        elif "charm" in sl:
            k = "charm_dur_inc"
        else:
            k = "skill_dur_inc"
        _add(buckets, "utility", k, v)
        return ParsedStatLine(s, "utility", k, v)
    if "charm" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "charm_utility", v)
        return ParsedStatLine(s, "utility", "charm_utility", v)
    if "glory" in sl and not _NON_PLAYER_RECIPIENT_RE.search(sl) and (v := _extract_num(sl)) is not None:
        if "not consume glory" in sl:
            _add(buckets, "utility", "glory_no_consume_chance", v)
            return ParsedStatLine(s, "utility", "glory_no_consume_chance", v)
        if "when you use a boosted skill" in sl:
            _add(buckets, "conditionals", "glory_on_boosted_skill_use", v)
            return ParsedStatLine(s, "conditionals", "glory_on_boosted_skill_use", v)
        _add(buckets, "utility", "glory_gen_inc", v)
        return ParsedStatLine(s, "utility", "glory_gen_inc", v)
    # Veil Beyond Death (tree-1.0.0.json:144948-144964), Keywords.txt:7848-7853.
    if "shades are spectral" in sl:
        _add(buckets, "utility", "spectral_shades", 1.0)
        return ParsedStatLine(s, "utility", "spectral_shades", 1.0)
    if "shade" in sl:
        v = nv if (nv := _extract_num(sl)) is not None else 1.0
        k = "shade_limit" if "limit" in sl else "shade_utility"
        _add(buckets, "utility", k, v)
        return ParsedStatLine(s, "utility", k, v)
    if ("darkness" in sl or "stealth" in sl) and (v := _extract_num(sl)) is not None:
        if "trap" in sl and "rearm" in sl:
            _add(buckets, "conditionals", "trap_rearm_chance_cond", v)
            return ParsedStatLine(s, "conditionals", "trap_rearm_chance_cond", v)
        if "first trap" in sl and "damage" in sl:
            _add(buckets, "conditionals", "trap_trigger_dmg_cond", v)
            return ParsedStatLine(s, "conditionals", "trap_trigger_dmg_cond", v)
        k = "max_darkness" if "maximum darkness" in sl else "stealth_or_darkness_utility"
        _add(buckets, "utility", k, v)
        return ParsedStatLine(s, "utility", k, v)
    if "aura skills" in sl and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "aura_magnitude_inc", v)
        return ParsedStatLine(s, "utility", "aura_magnitude_inc", v)
    if "slow magnitude" in sl and (v := _extract_num(sl)) is not None:
        if "hazard" in sl:
            _add(buckets, "conditionals", "hazard_slow_magnitude_inc", v)
            return ParsedStatLine(s, "conditionals", "hazard_slow_magnitude_inc", v)
        _add(buckets, "utility", "slow_magnitude_inc", v)
        return ParsedStatLine(s, "utility", "slow_magnitude_inc", v)
    if ("weapon swap" in sl or "swapping weapons" in sl) and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "weapon_swap_speed", v)
        return ParsedStatLine(s, "utility", "weapon_swap_speed", v)
    if ("knockback" in sl or "knock enemies back" in sl) and (v := _extract_num(sl)) is not None:
        _add(buckets, "utility", "knockback_utility", v)
        return ParsedStatLine(s, "utility", "knockback_utility", v)
    if ("rarity of items" in sl or "gold" in sl or "light radius" in sl or "shrine" in sl) and (
        v := _extract_num(sl)
    ) is not None:
        _add(buckets, "utility", "loot_or_light_utility", v)
        return ParsedStatLine(s, "utility", "loot_or_light_utility", v)
    if "additional skill slots" in sl or "thaumaturgical dynamism" in sl:
        v = nv if (nv := _extract_num(sl)) is not None else 1.0
        k = "extra_skill_slots" if "skill slots" in sl else "thaumaturgical_dynamism"
        _add(buckets, "utility", k, v)
        return ParsedStatLine(s, "utility", k, v)
    if ("presence" in sl or "charge" in sl) and (v := _extract_num(sl)) is not None:
        if "not remove charges" in sl:
            k = "charge_retain_chance_pct"
        elif "instead gain up to maximum" in sl or ("chance" in sl and "gain" in sl):
            k = "charge_gain_to_max_chance"
        elif "gain a frenzy charge to gain an additional frenzy charge" in sl:
            k = "frenzy_extra_gain_chance"
        elif "maximum frenzy charge" in sl:
            k = "max_frenzy_charges"
        elif "maximum power charge" in sl:
            k = "max_power_charges"
        elif "maximum endurance charge" in sl:
            k = "max_endurance_charges"
        else:
            k = "charge_utility" if "charge" in sl else "presence_utility"
        _add(buckets, "utility", k, v)
        return ParsedStatLine(s, "utility", k, v)

    # Unparsed relevant line — strictly surfaced in `unparsed_lines` for the auditor!
    return ParsedStatLine(s, None, None, 0.0, miss_reason=None)


_EMPTY_STAT_MAP: Mapping[str, float] = MappingProxyType({})

_MISS_SPECIAL_NODE_SUBSTRINGS: tuple[str, ...] = (
    "giant's blood",
    "embrace the night",
    "iron reflexes",
    "blood magic",
    "eldritch battery",
    "mind over matter",
)

_NAMED_COND_FLAGS: dict[str, tuple[str, str | None]] = {
    "celestial concoction": ("celestial_concoction", "flasks_and_mana"),
    "harness the elements": ("harness_elements", "uses_any_ele_ailment"),
    "direct approach": ("direct_approach", None),
    "calculated hunter": ("calculated_hunter", None),
    "marked for death": ("marked_for_death", "uses_marks"),
    "price of freedom": ("price_of_freedom", "uses_attacks"),
    "glorious anticipation": ("glorious_anticipation", "uses_glory"),
    "exploit the elements": ("exploit_the_elements", "uses_any_ailment"),
    "deafening cries": ("deafening_cries", "uses_warcry"),
    "the frenzied bear": ("the_frenzied_bear", "uses_frenzy_charges"),
    "frenetic": ("frenetic", "uses_frenzy_charges"),
    "killer instinct": ("killer_instinct", "uses_attacks"),
    "first approach": ("first_approach", None),
    "finish the job": ("finish_the_job", None),
    "dispatch foes": ("dispatch_foes", None),
    "finality": ("finality", None),
    "nurturing nature": ("nurturing_nature", "uses_mana"),
    "high alert": ("high_alert", None),
    "chakra of breathing": ("chakra_of_breathing", "ev_or_es"),
    "mending deflection": ("mending_deflection", "deflect_or_es"),
    "bounty hunter": ("bounty_hunter", None),
    "pitiless killer": ("pitiless_killer", None),
    "honourbound": ("honourbound", "uses_banners"),
    "barbaric strength": ("barbaric_strength", None),
    "sand in the eyes": ("sand_in_the_eyes", None),
}


def _named_cond_active(flag: str | None, profile: BuildArchetypeProfile) -> bool:
    if flag is None:
        return True
    if flag == "flasks_and_mana":
        return profile.uses_flasks and profile.uses_mana
    if flag == "ev_or_es":
        return profile.uses_evasion or profile.uses_es
    if flag == "deflect_or_es":
        return profile.uses_deflection or profile.uses_es
    return bool(getattr(profile, flag))


def _clause_cache_node_name(node_name: str) -> str:
    nl = node_name.lower()
    for sub in _MISS_SPECIAL_NODE_SUBSTRINGS:
        if sub in nl:
            return nl
    return ""


@functools.lru_cache(maxsize=65536)
def _parse_single_clause_cached(
    clause: str,
    profile: BuildArchetypeProfile,
    node_name_key: str,
) -> tuple[ParsedStatLine, tuple[tuple[str, str, float], ...]]:
    """Memoized single-clause parser returning ``(ParsedStatLine, emitted_bucket_deltas)``."""
    local_buckets: dict[str, dict[str, float]] = {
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
    pl = _parse_single_clause(clause, profile, node_name_key, local_buckets)
    deltas: list[tuple[str, str, float]] = []
    for bname, d in local_buckets.items():
        if d:
            for k, v in d.items():
                deltas.append((bname, k, v))
    return pl, tuple(deltas)


@functools.lru_cache(maxsize=65536)
def _parse_single_node_cached(
    node_id: str,
    kind: NodeKind,
    name: str,
    stats: tuple[str, ...],
    profile: BuildArchetypeProfile,
) -> ParsedNodeStats:
    """Memoized immutable `ParsedNodeStats` builder keyed by `(node_id, kind, name, stats, profile)`."""
    if kind in ("empty", "jewel_socket"):
        return ParsedNodeStats(
            node_id=node_id,
            name=name,
            kind=kind,
            is_travel=False,
            boss=_EMPTY_STAT_MAP,
            clear=_EMPTY_STAT_MAP,
            offence=_EMPTY_STAT_MAP,
            defence=_EMPTY_STAT_MAP,
            sustain=_EMPTY_STAT_MAP,
            utility=_EMPTY_STAT_MAP,
            attributes=_EMPTY_STAT_MAP,
            conditionals=_EMPTY_STAT_MAP,
            downsides=_EMPTY_STAT_MAP,
            flat_stats=_EMPTY_STAT_MAP,
        )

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
    unparsed_lines: list[str] = []
    name_key = _clause_cache_node_name(name)

    for raw in stats:
        for clause in split_stat_clauses(raw):
            pl, deltas = _parse_single_clause_cached(clause, profile, name_key)
            for bname, k, v in deltas:
                d = buckets[bname]
                d[k] = d.get(k, 0.0) + v
            parsed_lines.append(pl)
            if pl.miss_reason is not None:
                missed_lines.append((clause, pl.miss_reason))
            elif pl.bucket is None:
                unparsed_lines.append(clause)

    if "delayed_hit_damage_taken_pct" in buckets["downsides"] and "damage_taken_red_pct" in buckets["defence"]:
        buckets["conditionals"]["phased_form_initial_less_dmg_pct"] = buckets["defence"].pop("damage_taken_red_pct")

    # Record canonical named conditional flags (for simulator lookup ONLY; NEVER flat-scored as bonus points!)
    nl = name.lower()
    cond_entry = _NAMED_COND_FLAGS.get(nl)
    if cond_entry is not None:
        ckey, flag = cond_entry
        if _named_cond_active(flag, profile):
            buckets["conditionals"][ckey] = 1.0

    # Merge flat view with ZERO double-counting (each stat exists in ONE canonical bucket)
    flat: dict[str, float] = {}
    for bname in ("boss", "clear", "offence", "defence", "sustain", "utility", "attributes"):
        for k, val in buckets[bname].items():
            flat[k] = flat.get(k, 0.0) + val
    for k, val in buckets["conditionals"].items():
        flat.setdefault(k, val)
    for k, val in buckets["downsides"].items():
        flat[f"downside_{k}"] = flat.get(f"downside_{k}", 0.0) + val

    is_travel = kind == "travel" or ("travel_attr_choice" in buckets["attributes"])
    return ParsedNodeStats(
        node_id=node_id,
        name=name,
        kind=kind,
        is_travel=is_travel,
        boss=MappingProxyType(buckets["boss"]) if buckets["boss"] else _EMPTY_STAT_MAP,
        clear=MappingProxyType(buckets["clear"]) if buckets["clear"] else _EMPTY_STAT_MAP,
        offence=MappingProxyType(buckets["offence"]) if buckets["offence"] else _EMPTY_STAT_MAP,
        defence=MappingProxyType(buckets["defence"]) if buckets["defence"] else _EMPTY_STAT_MAP,
        sustain=MappingProxyType(buckets["sustain"]) if buckets["sustain"] else _EMPTY_STAT_MAP,
        utility=MappingProxyType(buckets["utility"]) if buckets["utility"] else _EMPTY_STAT_MAP,
        attributes=MappingProxyType(buckets["attributes"]) if buckets["attributes"] else _EMPTY_STAT_MAP,
        conditionals=MappingProxyType(buckets["conditionals"]) if buckets["conditionals"] else _EMPTY_STAT_MAP,
        downsides=MappingProxyType(buckets["downsides"]) if buckets["downsides"] else _EMPTY_STAT_MAP,
        flat_stats=MappingProxyType(flat) if flat else _EMPTY_STAT_MAP,
        parsed_lines=tuple(parsed_lines),
        missed_lines=tuple(missed_lines),
        unparsed_lines=tuple(unparsed_lines),
    )


def parse_single_node(
    node_id: str,
    node: Mapping[str, object],
    profile: BuildArchetypeProfile,
) -> ParsedNodeStats:
    """Parse one `tree-1.0.0.json` node into a cached immutable `ParsedNodeStats` record for `profile`."""
    kind = classify_node_kind(node)
    name = str(node.get("name", ""))
    raw_stats = node.get("stats")
    stats_t = tuple(str(r) for r in raw_stats) if raw_stats else ()
    return _parse_single_node_cached(str(node_id), kind, name, stats_t, profile)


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
