"""Permanent full-tree parser & combat-attribution invariant gate for `sebbuild_poe2.core`.

Scans ALL 5,593 nodes in `data/reference/tree-1.0.0.json` under both `INVOKER_DAGGER_PROFILE` and
`MAA_2H_SWORD_PROFILE` to prevent:
  1. Non-player subject stat leaks (`Shades`, `Minions`, `Allies`, `Companions`, `Totems`, `Enemies`)
     into player defence/offence/sustain/utility pools (e.g. `Dissimulation`, `Substitution`, `Shade Life`,
     `Witchbane`).
  2. Sign flips where `reduced`/`less`/penalty lines emit positive player buff stats (e.g. `Vastiri Storm`,
     `Convalescence`, `Reduced Spirit`, `Strike Twice`, `Heavy Snows`, `Bone Armour`, `Heavy Buffer`,
     `Patient Barrier`).
  3. Phantom equipment-local, conversion, per-stat scaling, and conditional defensive leaks (`Beastial Skin`,
     `General's Bindings`, `Immaterial`, `Polish That Gear`, `Trained Deflection`, `Sustainable Practices`,
     `Subterfuge Mask`, `Tolerant Equipment`, `Grace of the Ancestors`, `The Winter Owl`,
     `Target: Cadigan's Forge`, `Lead me through Grace...`, `Defiance`, `Escape Strategy`,
     `Careful Consideration`, `Dekhara Swiftness`, `Barrier of Venarius`, `Blade Catcher`).
  4. Unconditional keystone/multiplier conflation (`Primal Hunger`, `Sudden Infuriation`, `Fleshcrafting`,
     `Enhanced Barrier`, while preserving `Mysterious Lineage` `life_pct=15.0`).
  5. Profile capability regressions (`MAA_2H_SWORD_PROFILE` Evasion parsing on nodes `1276` & `45394`).
  6. `Ice Bite` freeze source-skill provenance, positional `AilmentTracker` compatibility, `dataclasses.replace()`,
     and `pickle` round-trip invariants in `core.sustain_combat`.
"""

from __future__ import annotations

import dataclasses
import pickle
import re

import pytest

from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core import tree_parser as tp

PROFILES: tuple[tp.BuildArchetypeProfile, ...] = (
    tp.INVOKER_DAGGER_PROFILE,
    tp.MAA_2H_SWORD_PROFILE,
)

SHADE_LIFE_NODE_EXPECTED: dict[str, float] = {
    "5207": 25.0,  # Dissimulation
    "44322": 25.0,  # Substitution
    "11556": 15.0,  # Shade Life
    "44896": 15.0,  # Shade Life
    "46442": 15.0,  # Shade Life
    "52533": 15.0,  # Shade Life
    "13864": 15.0,  # Shade Life
    "18255": 15.0,  # Shade Life
    "14715": 15.0,  # Shade Life
    "31840": 15.0,  # Shade Life
    "60377": 20.0,  # Shade Life (ascendancy)
}

PLAYER_CORE_STAT_KEYS: frozenset[str] = frozenset(
    {
        "life_pct",
        "life_flat",
        "es_pct",
        "es_flat",
        "evasion_pct",
        "evasion_flat",
        "armour_pct",
        "armour_flat",
        "inc_attack",
        "inc_melee",
        "inc_phys",
        "inc_ele",
        "inc_cold",
        "inc_fire",
        "inc_light",
        "inc_chaos",
        "inc_area",
        "attack_speed",
        "skill_speed",
        "crit_chance_inc",
        "crit_multi",
        "fire_res",
        "cold_res",
        "light_res",
        "chaos_res",
        "max_fire_res",
        "max_cold_res",
        "max_light_res",
        "max_chaos_res",
        "move_speed",
        "life_regen_pct",
        "life_recoup_pct",
        "spirit_flat",
        "inc_aoe",
    }
)

NON_PLAYER_SUBJECT_RE = re.compile(
    r"^(?:shades?|minions?|allies|companions?|totems?)\s+(?:have|gain|deal|regenerate|recover|take)\b|"
    r"\b(?:shades?|minions?|allies|companions?|totems?)\s+have\b|"
    r"\benemies\s+have\b.*\bof\s+their\s+maximum\s+life\b|"
    r"\btheir\s+maximum\s+life\b|"
    r"\bdamage\s+taken\s+by\s+your\s+(?:shades?|minions?|companions?|totems?)\b",
    re.IGNORECASE,
)

# Clauses that are genuinely beneficial reductions on player costs/penalties/requirements/damage-taken/debuffs-on-you
_BENEFICIAL_REDUCTION_RE = re.compile(
    r"requirement|penalt|cost|charges?\s+used|damage\s+taken|take\s+\d+%\s+less\s+damage|"
    r"taken\s+from|on\s+you|against\s+you|armour\s+break\s+taken|corrupted\s+blood|"
    r"enemies\s+.*have\s+\d+%\s+reduced|enemies\s+within\s+\d+.*have\s+\d+%\s+reduced|"
    r"less\s+than\s+\d+\s+charges",
    re.IGNORECASE,
)

POSITIVE_PLAYER_BUFF_KEYS: frozenset[str] = frozenset(
    {
        "inc_aoe",
        "es_recharge_rate",
        "spirit_flat",
        "ailment_mag_inc",
        "ailment_dur_inc",
        "armour_break_inc",
        "inc_phys",
        "life_pct",
        "life_flat",
        "evasion_pct",
        "armour_pct",
        "es_pct",
        "attack_speed",
        "skill_speed",
        "move_speed",
        "crit_chance_inc",
        "crit_multi",
        "inc_attack",
    }
)


def test_shade_life_and_substitution_never_leak_to_player_life() -> None:
    """Dissimulation (5207), Substitution (44322), and all 9 Shade Life nodes emit 0.0 player life_pct."""
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    for nid, expected_shade_life in SHADE_LIFE_NODE_EXPECTED.items():
        pn_inv = inv_map[nid]
        assert pn_inv.defence.get("life_pct", 0.0) == 0.0, f"Invoker {nid} ({pn_inv.name}) leaked player life_pct"
        assert "life_pct" not in pn_inv.flat_stats
        assert pn_inv.utility.get("shade_life_inc") == expected_shade_life

        pn_maa = maa_map[nid]
        assert pn_maa.defence.get("life_pct", 0.0) == 0.0, f"MAA {nid} ({pn_maa.name}) leaked player life_pct"
        assert "life_pct" not in pn_maa.flat_stats
        assert "shade_life_inc" not in pn_maa.flat_stats

    # Substitution (44322): "You Recoup 10% of damage taken by your Shades as Life" must NOT leak into player life_recoup_pct
    sub_inv = inv_map["44322"]
    assert sub_inv.sustain.get("life_recoup_pct", 0.0) == 0.0
    assert sub_inv.sustain.get("shade_dmg_recoup_life") == 10.0

    # Aggregating ALL 11 Shade Life nodes yields 0.0 player life_pct and exact sum in utility.shade_life_inc
    agg = tp.aggregate_allocated_nodes(list(SHADE_LIFE_NODE_EXPECTED), {}, tp.INVOKER_DAGGER_PROFILE)
    assert agg.defence.get("life_pct", 0.0) == 0.0
    assert agg.flat.get("life_pct", 0.0) == 0.0
    assert agg.utility.get("shade_life_inc") == pytest.approx(sum(SHADE_LIFE_NODE_EXPECTED.values()))


@pytest.mark.parametrize("profile", PROFILES, ids=["invoker", "maa"])
def test_witchbane_enemy_concentration_never_leaks_to_player_life(profile: tp.BuildArchetypeProfile) -> None:
    """Witchbane (3704) routes enemy Concentration to non-player keys and emits 0.0 player life_pct."""
    pmap = tp.parse_tree_nodes(profile)
    wb = pmap["3704"]
    assert wb.name == "Witchbane"
    assert wb.defence.get("life_pct", 0.0) == 0.0
    assert "life_pct" not in wb.flat_stats
    assert wb.utility.get("enemy_concentration_max_life_pct") == 30.0
    assert wb.offence.get("enemy_concentration_break_pct") == 100.0
    assert wb.utility.get("enemy_concentration_regain_pct") == 10.0
    assert wb.unparsed_lines == ()

    # No Mercy (46535) must remain unaffected and keep its multiplicative damage key
    nm = pmap["46535"]
    assert nm.name == "No Mercy"
    assert nm.offence.get("more_dmg_missing_concentration") == 40.0


@pytest.mark.parametrize("profile", PROFILES, ids=["invoker", "maa"])
def test_full_tree_zero_non_player_subject_leaks(profile: tp.BuildArchetypeProfile) -> None:
    """Scan ALL 5,614 nodes in tree-1.0.0.json: ZERO non-player-subject clauses may land on player core stat keys."""
    raw_nodes = tp.load_tree_data()["nodes"]
    assert len(raw_nodes) == 5631
    parsed = tp.parse_tree_nodes(profile)
    assert len(parsed) == 5631

    leaks: list[str] = []
    for nid, pn in parsed.items():
        for pl in pn.parsed_lines:
            if pl.bucket is None or pl.key is None:
                continue
            if not NON_PLAYER_SUBJECT_RE.search(pl.raw_line):
                continue
            if pl.key in PLAYER_CORE_STAT_KEYS:
                leaks.append(f"{nid} ({pn.name}): {pl.raw_line!r} -> {pl.bucket}.{pl.key}={pl.value}")

    assert not leaks, f"{profile.name} had {len(leaks)} non-player subject stat leaks:\n" + "\n".join(leaks)


@pytest.mark.parametrize("profile", PROFILES, ids=["invoker", "maa"])
def test_full_tree_zero_reduced_less_positive_buff_flips(profile: tp.BuildArchetypeProfile) -> None:
    """Scan ALL 5,593 nodes: ZERO reduced/less penalty lines may emit a positive player buff stat key."""
    parsed = tp.parse_tree_nodes(profile)
    flips: list[str] = []
    for nid, pn in parsed.items():
        for pl in pn.parsed_lines:
            if pl.bucket is None or pl.bucket == "downsides" or pl.key is None:
                continue
            sl = pl.raw_line.lower()
            if not re.search(r"\b(?:reduced|less)\b", sl):
                continue
            if _BENEFICIAL_REDUCTION_RE.search(sl):
                continue
            if pl.key in POSITIVE_PLAYER_BUFF_KEYS:
                flips.append(f"{nid} ({pn.name}): {pl.raw_line!r} -> {pl.bucket}.{pl.key}={pl.value}")

    assert not flips, f"{profile.name} had {len(flips)} reduced/less sign-flip leaks:\n" + "\n".join(flips)

    # Explicit regression checks on downside & defensive self-protection nodes
    assert parsed["36623"].downsides.get("reduced_energy_shield_recharge_rate") == 10.0  # Convalescence
    assert "es_recharge_rate" not in parsed["36623"].sustain
    # Reduced Spirit (42017): additive reduced_spirit stays distinct from multiplicative less_spirit!
    assert parsed["42017"].downsides.get("reduced_spirit") == 25.0
    assert "less_spirit" not in parsed["42017"].downsides
    assert "spirit_flat" not in parsed["42017"].sustain
    assert parsed["33229"].downsides.get("lose_defiler_on_phys_hit") == 1.0  # Bone Armour
    assert "inc_phys" not in parsed["33229"].offence
    assert parsed["27491"].downsides.get("damage_bypasses_es_pct") == 5.0  # Heavy Buffer
    assert parsed["27491"].defence.get("es_pct") == 40.0
    assert parsed["62230"].downsides.get("slower_es_recharge_start") == 20.0  # Patient Barrier
    assert "es_recharge_rate" not in parsed["62230"].sustain
    assert parsed["35618"].defence.get("freeze_on_you_red") == 25.0  # Cold Coat
    assert "ailment_dur_inc" not in parsed["35618"].offence
    assert parsed["60464"].defence.get("ignite_on_you_red") == 25.0  # Fan the Flames
    assert "ailment_dur_inc" not in parsed["60464"].offence
    assert parsed["9968"].defence.get("shock_on_you_red") == 25.0  # Feel the Earth
    assert "ailment_dur_inc" not in parsed["9968"].offence
    assert parsed["21164"].defence.get("life_to_es_conv_pct") == 4.0  # Fleshcrafting
    assert "life_pct" not in parsed["21164"].defence
    assert parsed["44299"].defence.get("life_to_es_conv_pct") == 5.0  # Enhanced Barrier
    assert "life_pct" not in parsed["44299"].defence
    # Mysterious Lineage (12000): preserve player life contribution (`life_pct=15.0`)
    assert parsed["12000"].defence.get("life_pct") == 15.0


@pytest.mark.parametrize("profile", PROFILES, ids=["invoker", "maa"])
def test_phantom_defensive_equipment_local_and_conditional_mappings(profile: tp.BuildArchetypeProfile) -> None:
    """Zero phantom global Armour/Evasion/ES/Deflection/Recharge/Spirit leaks on equipment-local, conversion & conditional nodes."""
    pmap = tp.parse_tree_nodes(profile)

    # 59720 Beastial Skin: 100% inc EV from Equipped Body Armour -> body_ev_pct=100 ONLY (never global armour_pct/evasion_pct!)
    bs = pmap["59720"]
    assert bs.defence.get("body_ev_pct") == 100.0
    assert "armour_pct" not in bs.defence
    assert "evasion_pct" not in bs.defence

    # 5728 Ancient Aegis, 1823 Illuminated Crown: slot-local, never global armour_pct/es_pct!
    assert pmap["5728"].defence.get("body_es_pct") == 60.0
    assert "armour_pct" not in pmap["5728"].defence
    assert "es_pct" not in pmap["5728"].defence
    assert pmap["1823"].defence.get("helm_es_pct") == 70.0
    assert "es_pct" not in pmap["1823"].defence

    # 17150 General's Bindings: Gain 8% of Evasion Rating as extra Armour -> conversion key ONLY!
    gb = pmap["17150"]
    assert gb.defence.get("ev_as_extra_armour") == 8.0
    assert "armour_pct" not in gb.defence
    assert "evasion_pct" not in gb.defence

    # 19156 Immaterial: conditional EV after ES Recharge start -> conditionals, NEVER sustain.es_recharge_rate!
    imm = pmap["19156"]
    assert imm.conditionals.get("evasion_if_es_recharge_2s") == 50.0
    assert "es_recharge_rate" not in imm.sustain
    assert imm.defence.get("evasion_while_has_es") == 30.0

    # 52180 Trained Deflection, 42103 Enduring Deflection, 63541 Brush Off: prevent damage from deflected hits, NEVER deflect_rating_inc!
    assert pmap["52180"].defence.get("deflect_prevent_pct") == 6.0
    assert "deflect_rating_inc" not in pmap["52180"].defence
    assert pmap["42103"].defence.get("deflect_prevent_pct") == 3.0
    assert "deflect_rating_inc" not in pmap["42103"].defence
    assert pmap["63541"].defence.get("deflect_crit_prevent_pct") == 15.0
    assert "deflect_rating_inc" not in pmap["63541"].defence

    # 40 Sustainable Practices: 60% of Evasion Rating also grants Elemental DR -> dedicated key, NEVER evasion_pct=60!
    assert pmap["40"].defence.get("evasion_to_ele_dr_pct") == 60.0
    assert "evasion_pct" not in pmap["40"].defence

    # 55193 Subterfuge Mask: +1 EV per 1 Item ES on Equipped Helmet -> subterfuge_mask=1.0, NEVER ev_es_pct!
    assert pmap["55193"].defence.get("subterfuge_mask") == 1.0
    assert "evasion_pct" not in pmap["55193"].defence
    assert "es_pct" not in pmap["55193"].defence

    # 2843 Tolerant Equipment: helmet-conditional immunities in conditionals, unconditional 15% in defence
    assert pmap["2843"].conditionals.get("helmet_armour_bleed_immune") == 1.0
    assert pmap["2843"].conditionals.get("helmet_ev_poison_immune") == 1.0
    assert "bleed_immune" not in pmap["2843"].defence
    assert "poison_immune" not in pmap["2843"].defence
    assert pmap["2843"].defence.get("evasion_pct") == 15.0

    # 53185 The Winter Owl: 3% EV per 10 Int -> evasion_pct_per_10_int, NEVER flat evasion_pct=3.0!
    assert pmap["53185"].defence.get("evasion_pct_per_10_int") == pytest.approx(3.0)
    assert "evasion_pct" not in pmap["53185"].defence

    # 15622 Target: Cadigan's Forge & 8143 Lead me through Grace...: per-body-item scaling, NEVER global ar/ev/es/spirit_flat!
    assert pmap["15622"].defence.get("runic_ward_per_body_ar_ev") == pytest.approx(0.2)
    assert pmap["15622"].defence.get("runic_ward_per_body_es") == pytest.approx(0.4)
    assert "armour_pct" not in pmap["15622"].defence
    assert "evasion_pct" not in pmap["15622"].defence
    assert "es_pct" not in pmap["15622"].defence
    assert pmap["8143"].sustain.get("spirit_per_body_es") == pytest.approx(1.0 / 8.0)
    assert pmap["8143"].sustain.get("spirit_per_body_ev") == pytest.approx(1.0 / 20.0)
    assert pmap["8143"].downsides.get("no_spirit_from_equipment") == 1.0
    assert "spirit_flat" not in pmap["8143"].sustain

    # 32354 Defiance: 80% Low Life line routed to conditionals; ONLY unconditional 20% in defence!
    df = pmap["32354"]
    assert df.conditionals.get("ar_ev_low_life_pct") == 80.0
    assert df.defence.get("evasion_pct") == 20.0
    if profile.uses_armour:
        assert df.defence.get("armour_pct") == 20.0

    # 5227 Escape Strategy & 17955 Careful Consideration: conditional Hit Recently EV routed to conditionals!
    assert pmap["5227"].conditionals.get("evasion_if_hit_recently") == 100.0
    assert "evasion_pct" not in pmap["5227"].defence
    assert pmap["17955"].conditionals.get("evasion_if_not_hit_recently") == 100.0
    assert "evasion_pct" not in pmap["17955"].defence

    # 50062 Barrier of Venarius, 17029 Blade Catcher, 65023 Impenetrable Shell, 32637 Stay Light, Use Cover, 21453 Breakage
    assert pmap["50062"].conditionals.get("defend_with_armour_not_low_es_pct") == 120.0
    assert "defend_with_armour_pct" not in pmap["50062"].defence
    assert pmap["50062"].defence.get("es_pct") == 20.0
    assert "armour_pct" not in pmap["50062"].defence
    if profile.uses_armour:
        assert pmap["17029"].conditionals.get("defend_with_armour_vs_crit_pct") == 200.0
        assert "defend_with_armour_pct" not in pmap["17029"].defence
        assert pmap["65023"].conditionals.get("defend_with_armour_vs_far_pct") == 150.0
        assert "defend_with_armour_pct" not in pmap["65023"].defence
        assert pmap["21453"].defence.get("defend_with_armour_chance_pct") == 10.0
        assert pmap["21453"].defence.get("defend_with_armour_chance_mult_pct") == 200.0
        assert "defend_with_armour_pct" not in pmap["21453"].defence
        assert pmap["32637"].defence.get("defend_with_armour_pct") == 200.0

    # 20831 Catlike Agility, 8896 Agile Sprinter, 19546 Favourable Odds, 32976 Gem Enthusiast
    assert pmap["20831"].defence.get("evasion_pct") == 25.0
    assert pmap["20831"].conditionals.get("evasion_if_dodge_rolled_recently") == 40.0
    assert "evasion_pct" not in pmap["8896"].defence
    assert pmap["8896"].conditionals.get("evasion_while_sprinting") == 100.0
    assert "deflect_rating_inc" not in pmap["19546"].defence
    assert pmap["19546"].conditionals.get("deflect_rating_while_surrounded") == 10.0
    assert "life_pct" not in pmap["32976"].defence
    assert pmap["32976"].conditionals.get("life_pct_if_red_supports") == 5.0

    # 41751 Martial Adept vs 46091 The Fourth Teaching: per-Combo recharge delay stays separate from flat delay reduction
    assert "es_recharge_delay_flat_red" not in pmap["41751"].sustain
    assert pmap["41751"].conditionals.get("es_recharge_delay_red_per_combo") == pytest.approx(0.2)
    assert pmap["46091"].sustain.get("es_recharge_delay_flat_red") == pytest.approx(1.0)


def test_maa_profile_evasion_and_armour_conversion_nodes() -> None:
    """MAA_2H_SWORD_PROFILE parses Evasion on 1276 & 45394, plus Polish That Gear (44371) & Grace of the Ancestors (27704)."""
    assert tp.MAA_2H_SWORD_PROFILE.uses_evasion is True
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    for nid in ("1276", "45394"):
        pn = maa_map[nid]
        assert pn.defence.get("armour_pct") == 15.0, f"MAA node {nid} missing armour_pct=15.0"
        assert pn.defence.get("evasion_pct") == 15.0, f"MAA node {nid} missing evasion_pct=15.0"
        assert pn.unparsed_lines == ()

    # 44371 Polish That Gear: Gain Deflection Rating equal to 20% of Armour -> armour_to_deflect=20.0, NEVER ev_to_deflect!
    ptg = maa_map["44371"]
    assert ptg.defence.get("armour_to_deflect") == 20.0
    assert "ev_to_deflect" not in ptg.defence

    # 27704 Grace of the Ancestors: Every Rage also grants 1% inc EV -> evasion_pct_per_rage=1.0, NEVER flat evasion_pct!
    gota = maa_map["27704"]
    assert gota.defence.get("evasion_pct_per_rage") == 1.0
    assert "evasion_pct" not in gota.defence
    assert gota.offence.get("attack_speed") == 10.0

    # 32416 Sturdy Metal & 22626 Irreparable
    assert maa_map["32416"].defence.get("body_armour_pct") == 80.0
    assert "armour_pct" not in maa_map["32416"].defence
    assert maa_map["22626"].utility.get("armour_break_dur_inc") == 100.0
    assert "armour_break_inc" not in maa_map["22626"].offence


def test_primal_hunger_vastiri_storm_and_dekhara_swiftness_invariants() -> None:
    """Primal Hunger (37484), Vastiri Storm (40904), and Dekhara Swiftness (24387) preserve exact polarity & scope."""
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)

    # Primal Hunger (37484): 100% more Max Rage & per-4-Rage-spent regen in conditionals + No Rage effect downside!
    ph = maa_map["37484"]
    assert ph.name == "Primal Hunger"
    assert "max_rage" not in ph.offence
    assert "max_rage" not in ph.flat_stats
    assert "rage_regen_s" not in ph.sustain
    assert ph.conditionals.get("more_max_rage_pct") == 100.0
    assert ph.conditionals.get("rage_regen_per_4_spent_recently") == 1.0
    assert ph.downsides.get("no_rage_effect") == 1.0
    from sebbuild_poe2.core import tree_audit as ta

    assert ta.score_node_boss_clear(ph, tp.MAA_2H_SWORD_PROFILE).defence_score == 0.0
    brk_def = ta.score_node_boss_clear(maa_map["21453"], tp.MAA_2H_SWORD_PROFILE).defence_score
    uncond_def = ta.score_node_boss_clear(maa_map["32637"], tp.MAA_2H_SWORD_PROFILE).defence_score
    assert 0.0 < brk_def < uncond_def

    # Sudden Infuriation (29372): 4% chance to fill to max Rage -> NOT +4 flat max_rage!
    si = maa_map["29372"]
    assert si.name == "Sudden Infuriation"
    assert "max_rage" not in si.offence
    assert si.offence.get("rage_fill_chance_on_hit") == 4.0

    # Vastiri Storm (40904): "30% reduced Sand Disk Travel Distance" MUST be a downside, NEVER positive +30% inc_aoe!
    vs_maa = maa_map["40904"]
    assert vs_maa.name == "Vastiri Storm"
    assert "inc_aoe" not in vs_maa.utility
    assert "inc_aoe" not in vs_maa.flat_stats
    assert vs_maa.utility.get("sand_disk_aoe_inc") == 20.0
    assert vs_maa.downsides.get("reduced_sand_disk_travel_distance") == 30.0
    assert vs_maa.offence.get("inc_phys") == 10.0

    # Dekhara Swiftness (24387): "Sand Disks have 20% reduced Area of Effect" -> reduced_sand_disk_aoe (NEVER global reduced_area_of_effect!)
    ds_maa = maa_map["24387"]
    assert ds_maa.name == "Dekhara Swiftness"
    assert ds_maa.downsides.get("reduced_sand_disk_aoe") == 20.0
    assert "reduced_area_of_effect" not in ds_maa.downsides
    assert ds_maa.utility.get("sand_disk_travel_distance_inc") == 20.0
    assert ds_maa.offence.get("attack_speed") == 3.0

    # Invoker does not use Sand/Blood Stance -> zero Sand Disk leakage on Invoker!
    vs_inv = inv_map["40904"]
    assert "inc_aoe" not in vs_inv.flat_stats
    assert "sand_disk_aoe_inc" not in vs_inv.flat_stats
    assert vs_inv.offence.get("inc_phys") == 10.0
    assert inv_map["24387"].downsides == {}

    # Unbreakable (13489) & Sanguinic Corruption (55958) bucket precision on MAA
    assert maa_map["13489"].defence.get("armour_break_taken_red") == 50.0
    assert "armour_break_inc" not in maa_map["13489"].offence
    assert maa_map["55958"].offence.get("enemy_blood_fever_cb_pct") == 2.0
    assert "corrupted_blood_red" not in maa_map["55958"].defence


def test_ice_bite_freeze_source_skill_provenance_and_compatibility() -> None:
    """Ice Bite II (`Ice_Bite_II.txt:65-88`, `Shade.txt:252`, `Shadow_Assault.txt:40-49`) provenance & API compatibility."""
    # 0. Positional AilmentTracker construction never shifts (`ice_bite_source_skill` is kw_only=True),
    #    and dataclasses.replace() + pickle round-trip work cleanly on both AilmentTracker & HitSourceFlags!
    tr_pos = sc.AilmentTracker(
        71_303.0,
        236_905.0,
        2.0,
        1.0,
        1.0,
        1.0,
        1.0,
        1.0,
        0.20,
        1.0,
        0.0,
        1.0,
        1.0,
        1.0,
        False,
        0.0,
        0.0,
        1.0,
        4.0,
        True,  # use_unbound
        True,  # has_ice_bite2
        True,  # has_harness (MUST remain at its original positional index!)
        False,  # track_echoing
        False,  # track_crit_8s
    )
    assert tr_pos.use_unbound is True
    assert tr_pos.has_ice_bite2 is True
    assert tr_pos.has_harness is True
    assert tr_pos.track_echoing is False
    assert tr_pos.track_crit_8s is False
    assert tr_pos.ice_bite_source_skill is None

    tr_rep = dataclasses.replace(tr_pos, ice_bite_source_skill="shadow_assault")
    assert tr_rep.ice_bite_source_skill == "shadow_assault"
    assert tr_rep.has_harness is True
    tr_unpickled = pickle.loads(pickle.dumps(tr_rep))
    assert tr_unpickled.ice_bite_source_skill == "shadow_assault"
    assert tr_unpickled.has_harness is True

    shade_sa_flags = dataclasses.replace(sc.SHADE_HIT_FLAGS, source_skill="shadow_assault")
    assert shade_sa_flags.is_shade is True
    assert shade_sa_flags.is_player is False
    assert shade_sa_flags.can_grant_unbound_fury is False
    assert shade_sa_flags.source_skill == "shadow_assault"
    assert pickle.loads(pickle.dumps(shade_sa_flags)) == shade_sa_flags
    assert sc.SHADE_HIT_FLAGS.source_skill is None

    # 1. Unrelated triggered skill (Elemental Expression) freezes -> MUST NOT activate Ice Bite when gated!
    tr_ee = sc.AilmentTracker(
        ailment_threshold=71_303.0,
        poise_threshold=236_905.0,
        has_ice_bite2=True,
        ice_bite_source_skill="shadow_assault",
    )
    tr_ee.freeze_buildup = 0.99
    tr_ee.on_elemental_expression_hit(1.0, cold_dmg=500_000.0, in_steady=True)
    assert tr_ee.freeze_until_t == pytest.approx(5.0)
    assert tr_ee.ss_freezes == 1
    assert tr_ee.ice_bite_until_t == -1.0

    # 2. Unrelated skill / unattributed Shade / unattributed player hit -> MUST NOT activate Ice Bite when gated!
    for label, call_fn in (
        (
            "other_skill",
            lambda tr: tr.on_hit_group(
                2.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0, source_skill="whirling_slash"
            ),
        ),
        (
            "unattributed_shade",
            lambda tr: tr.on_hit_group(
                2.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0, flags=sc.SHADE_HIT_FLAGS
            ),
        ),
        (
            "other_skill_shade",
            lambda tr: tr.on_hits(
                2.0,
                player_group=(0, 0.0, 0.0, 0.0, 0.0),
                shade_group=(2, 500_000.0, 500_000.0, 0.0, 0.0),
                player_source_skill="shadow_assault",
                shade_source_skill="unrelated_shade_skill",
            ),
        ),
        (
            "unattributed_player",
            lambda tr: tr.on_hit_group(2.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0),
        ),
    ):
        tr = sc.AilmentTracker(
            ailment_threshold=71_303.0,
            poise_threshold=236_905.0,
            has_ice_bite2=True,
            ice_bite_source_skill="shadow_assault",
        )
        tr.freeze_buildup = 0.99
        call_fn(tr)
        assert tr.freeze_until_t == pytest.approx(6.0), f"{label} should still freeze target"
        assert tr.ice_bite_until_t == -1.0, f"{label} must NOT trigger Ice Bite gated on shadow_assault"

    # 3. Matching supported skill (player hit OR Shade Dash/Echo from the same skill!) DOES activate Ice Bite (9.0s vs Unique)!
    for label, call_fn, exp_unb_fury in (
        (
            "kwarg_source_skill",
            lambda tr: tr.on_hit_group(
                1.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0, source_skill="shadow_assault"
            ),
            6.0,
        ),
        (
            "flags_source_skill",
            lambda tr: tr.on_hit_group(
                1.0,
                n_hits=1,
                total_dmg=500_000.0,
                cold_dmg=500_000.0,
                flags=sc.HitSourceFlags(source_skill="shadow_assault"),
            ),
            6.0,
        ),
        (
            "shade_flags_with_originating_skill",
            lambda tr: tr.on_hit_group(
                1.0,
                n_hits=2,
                total_dmg=500_000.0,
                cold_dmg=500_000.0,
                flags=dataclasses.replace(sc.SHADE_HIT_FLAGS, source_skill="shadow_assault"),
            ),
            0.0,  # Shade hit: actor is_shade=True / is_player=False -> 0 Unbound Fury, yet Ice Bite triggers!
        ),
        (
            "on_hits_shade_inherits_originating_skill",
            lambda tr: tr.on_hits(
                1.0,
                player_group=(1, 10_000.0, 10_000.0, 0.0, 0.0),
                shade_group=(2, 500_000.0, 500_000.0, 0.0, 0.0),
                player_source_skill="shadow_assault",
            ),
            0.0,  # Shade Dash crosses Freeze threshold -> inherits shadow_assault provenance, 0 Unbound Fury!
        ),
    ):
        tr = sc.AilmentTracker(
            ailment_threshold=71_303.0,
            poise_threshold=236_905.0,
            use_unbound=True,
            has_ice_bite2=True,
            ice_bite_source_skill="shadow_assault",
        )
        tr.freeze_buildup = 0.99
        call_fn(tr)
        assert tr.freeze_until_t == pytest.approx(5.0)
        assert tr.ice_bite_until_t == pytest.approx(10.0), f"{label} MUST activate Ice Bite for 9.0s"
        if exp_unb_fury == 0.0:
            assert tr.unb_fury == 0.0, f"{label} Shade freeze must NOT award player Unbound Fury"
        else:
            assert tr.unb_fury >= exp_unb_fury

    # 4. Backward compatibility: when ice_bite_source_skill is None (default), any freeze activates Ice Bite
    tr_legacy = sc.AilmentTracker(
        ailment_threshold=71_303.0,
        poise_threshold=236_905.0,
        has_ice_bite2=True,
    )
    tr_legacy.freeze_buildup = 0.99
    tr_legacy.on_elemental_expression_hit(1.0, cold_dmg=500_000.0)
    assert tr_legacy.ice_bite_until_t == pytest.approx(10.0)


@pytest.mark.parametrize("profile", PROFILES, ids=["invoker", "maa"])
def test_heuristic_scope_leak_regressions_preserve_context(profile: tp.BuildArchetypeProfile) -> None:
    """Verify common heuristic parser scope leaks preserve real context and never emit unconditional globals.

    Covers Sniper (11526), Coming Calamity (28044), Agonising Calamity (43088), Molten Carapace (51868),
    Marked Agility (44756), Cacophony (6514), General Electric (27875), Unfettered (10169),
    Rare/Unique-in-Presence Attack Speed (41171, 37767, 6596), plus sibling scope-leak nodes
    (Doomsayer 57190, Apocalypse 38398, Battle Dance 3608, Adaptive Skin 43250, Bloodthirsty 10772,
    Voracious 46060, Marathon Runner 64050).
    """
    from sebbuild_poe2.core import tree_audit as ta

    pmap = tp.parse_tree_nodes(profile)

    # 1. Sniper (11526): wrapped continuation `up to\n50%` stays joined to `Arrows` -> bow_only miss, 0 crit_multi!
    sniper = pmap["11526"]
    assert sniper.name == "Sniper"
    assert not sniper.has_relevant_stats
    assert "crit_multi" not in sniper.flat_stats
    assert ta.classify_node_relevance(sniper, profile).status == "ARCHITECTURAL_MISS"
    assert ta.score_node_boss_clear(sniper, profile).total_score == 0.0

    # 2. Coming Calamity (28044) & Agonising Calamity (43088): Herald-specific conditionals, NEVER unconditional inc_*!
    cc = pmap["28044"]
    assert cc.name == "Coming Calamity"
    assert cc.offence == {}
    assert cc.conditionals.get("inc_cold_while_herald_of_ice") == 40.0
    assert cc.conditionals.get("inc_fire_while_herald_of_ash") == 40.0
    assert cc.conditionals.get("inc_light_while_herald_of_thunder") == 40.0
    for k in ("inc_cold", "inc_fire", "inc_light"):
        assert k not in cc.flat_stats

    ac = pmap["43088"]
    assert ac.name == "Agonising Calamity"
    assert ac.offence == {}
    assert ac.conditionals.get("inc_chaos_while_herald_of_plague") == 40.0
    assert ac.conditionals.get("inc_phys_while_herald_of_blood") == 40.0
    for k in ("inc_chaos", "inc_phys"):
        assert k not in ac.flat_stats

    # 3. Molten Carapace (51868): self-Ignited conditionals preserved in `conditionals`, NEVER unconditional armour/max_fire_res!
    mc = pmap["51868"]
    assert mc.name == "Molten Carapace"
    assert "armour_pct" not in mc.defence and "max_fire_res" not in mc.defence
    assert "inc_dmg_with_ailment_cond" not in mc.offence and "inc_fire" not in mc.offence
    assert mc.conditionals.get("max_fire_res_while_ignited") == 2.0
    assert mc.conditionals.get("inc_fire_dmg_while_ignited") == 50.0
    if profile.uses_armour:
        assert mc.conditionals.get("armour_while_ignited") == 50.0

    # 4. Marked Agility (44756): Mark-scoped cost efficiency & recent-Mark MS, NEVER global mana_cost_eff or move_speed!
    ma = pmap["44756"]
    assert ma.name == "Marked Agility"
    assert "mana_cost_eff" not in ma.sustain and "mana_cost_eff" not in ma.flat_stats
    assert "move_speed" not in ma.utility and "move_speed" not in ma.flat_stats
    assert ma.conditionals.get("move_speed_if_mark_recent") == 4.0
    if profile.uses_mana:
        assert ma.sustain.get("mark_mana_cost_eff") == 60.0

    # 5. Cacophony (6514): Warcry AoE routed to warcry_aoe_inc (NEVER global inc_aoe)
    cac = pmap["6514"]
    assert cac.name == "Cacophony"
    assert "inc_aoe" not in cac.utility and "inc_aoe" not in cac.flat_stats
    if profile.uses_warcry:
        assert cac.offence.get("warcry_dmg_inc") == 40.0
        assert cac.utility.get("warcry_aoe_inc") == 25.0
    else:
        assert not cac.has_relevant_stats

    # 6. General Electric (27875): Lightning-skill-scoped speed, NEVER global attack_speed!
    ge = pmap["27875"]
    assert ge.name == "General Electric"
    assert "attack_speed" not in ge.offence and "attack_speed" not in ge.flat_stats
    assert ge.offence.get("lightning_skill_speed") == 5.0

    # 7. Unfettered (10169): keeps unconditional bleed_immune, routes while-Bleeding armour & while-Sprinting MS to conditionals!
    unf = pmap["10169"]
    assert unf.name == "Unfettered"
    assert unf.defence.get("bleed_immune") == 1.0
    assert "armour_pct" not in unf.defence and "move_speed" not in unf.utility
    assert unf.conditionals.get("move_speed_while_sprinting") == 10.0
    if profile.uses_armour and profile.uses_bleed:
        assert unf.conditionals.get("armour_while_bleeding") == 50.0

    # 8. Rare/Unique in Presence Attack Speed (41171, 37767, 6596): boss-only bucket, ZERO offence.attack_speed & ZERO clear_score!
    for nid in ("41171", "37767", "6596"):
        pn = pmap[nid]
        assert pn.boss.get("attack_speed_rare_unique_presence") == 4.0
        assert "attack_speed" not in pn.offence and "attack_speed" not in pn.flat_stats
        bd = ta.score_node_boss_clear(pn, profile)
        assert bd.boss_score > 0.0 and bd.clear_score == 0.0

    # 9. Sibling structural leak regressions across the tree
    assert pmap["57190"].utility.get("herald_aoe_inc") == 25.0 and "inc_aoe" not in pmap["57190"].utility  # Doomsayer
    assert pmap["38398"].offence.get("herald_crit_chance") == 8.0 and "crit_chance_inc" not in pmap["38398"].offence
    assert pmap["3608"].downsides.get("ms_penalty_inc") == 5.0 and "ms_penalty_red" not in pmap["3608"].utility
    assert (
        pmap["43250"].conditionals.get("max_ele_res_if_hit_recently") == 2.0 and "inc_ele" not in pmap["43250"].offence
    )
    assert pmap["10772"].conditionals.get("ar_ev_while_leeching") == 30.0
    assert pmap["10772"].conditionals.get("inc_dmg_while_leeching") == 15.0
    assert pmap["10772"].sustain.get("inc_life_leeched") == 20.0  # genuine 20% only (NOT 20+15+30=65%!)
    assert pmap["46060"].conditionals.get("attack_speed_while_leeching") == 15.0
    assert "inc_life_leeched" not in pmap["46060"].sustain
    assert (
        pmap["64050"].conditionals.get("move_speed_while_sprinting") == 12.0
        and "move_speed" not in pmap["64050"].utility
    )
