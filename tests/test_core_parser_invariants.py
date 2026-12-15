"""Permanent full-tree parser & combat-attribution invariant gate for `sebbuild_poe2.core`.

Scans ALL 5,593 nodes in `data/reference/tree-1.0.0.json` under both `INVOKER_DAGGER_PROFILE` and
`MAA_2H_SWORD_PROFILE` to prevent:
  1. Non-player subject stat leaks (`Shades`, `Minions`, `Allies`, `Companions`, `Totems`, `Enemies`)
     into player defence/offence/sustain/utility pools (e.g. `Dissimulation`, `Substitution`, `Shade Life`,
     `Witchbane`).
  2. Sign flips where `reduced`/`less`/penalty lines emit positive player buff stats (e.g. `Vastiri Storm`,
     `Convalescence`, `Reduced Spirit`, `Strike Twice`, `Heavy Snows`, `Bone Armour`).
  3. Unconditional keystone/multiplier conflation (e.g. `Primal Hunger` `100% more Maximum Rage` + `No Rage effect`,
     `Sudden Infuriation`, `Fleshcrafting`, `Enhanced Barrier`).
  4. Profile capability regressions (`MAA_2H_SWORD_PROFILE` Evasion parsing on nodes `1276` & `45394`).
  5. `Ice Bite` freeze source-skill misattribution in `core.sustain_combat.AilmentTracker`.
"""

from __future__ import annotations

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
    """Scan ALL 5,593 nodes in tree-1.0.0.json: ZERO non-player-subject clauses may land on player core stat keys."""
    raw_nodes = tp.load_tree_data()["nodes"]
    assert len(raw_nodes) == 5593
    parsed = tp.parse_tree_nodes(profile)
    assert len(parsed) == 5593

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

    # Explicit regression checks on newly caught nodes
    assert parsed["36623"].downsides.get("reduced_energy_shield_recharge_rate") == 10.0  # Convalescence
    assert "es_recharge_rate" not in parsed["36623"].sustain
    assert parsed["42017"].downsides.get("less_spirit") == 25.0  # Reduced Spirit
    assert "spirit_flat" not in parsed["42017"].sustain
    assert parsed["33229"].downsides.get("lose_defiler_on_phys_hit") == 1.0  # Bone Armour
    assert "inc_phys" not in parsed["33229"].offence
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


def test_maa_profile_evasion_parsing_on_ascendancy_nodes() -> None:
    """MAA_2H_SWORD_PROFILE enables Evasion parsing so nodes 1276 & 45394 emit armour_pct=15 and evasion_pct=15."""
    assert tp.MAA_2H_SWORD_PROFILE.uses_evasion is True
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)

    for nid in ("1276", "45394"):
        pn = maa_map[nid]
        assert pn.defence.get("armour_pct") == 15.0, f"MAA node {nid} missing armour_pct=15.0"
        assert pn.defence.get("evasion_pct") == 15.0, f"MAA node {nid} missing evasion_pct=15.0"
        assert pn.unparsed_lines == ()


def test_primal_hunger_and_vastiri_storm_invariants() -> None:
    """Primal Hunger (37484) must not grant unconditional +100 max_rage; Vastiri Storm (40904) must not flip 30% reduced."""
    maa_map = tp.parse_tree_nodes(tp.MAA_2H_SWORD_PROFILE)
    inv_map = tp.parse_tree_nodes(tp.INVOKER_DAGGER_PROFILE)

    # Primal Hunger (37484): 100% more Maximum Rage + No Rage effect -> NO unconditional flat max_rage=100!
    ph = maa_map["37484"]
    assert ph.name == "Primal Hunger"
    assert "max_rage" not in ph.offence
    assert "max_rage" not in ph.flat_stats
    assert ph.conditionals.get("more_max_rage_pct") == 100.0
    assert ph.downsides.get("no_rage_effect") == 1.0
    assert ph.sustain.get("rage_regen_s") == 1.0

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

    # Invoker does not use Sand/Blood Stance -> zero Sand Disk leakage on Invoker!
    vs_inv = inv_map["40904"]
    assert "inc_aoe" not in vs_inv.flat_stats
    assert "sand_disk_aoe_inc" not in vs_inv.flat_stats
    assert vs_inv.offence.get("inc_phys") == 10.0

    # Unbreakable (13489) & Sanguinic Corruption (55958) bucket precision on MAA
    assert maa_map["13489"].defence.get("armour_break_taken_red") == 50.0
    assert "armour_break_inc" not in maa_map["13489"].offence
    assert maa_map["55958"].offence.get("enemy_blood_fever_cb_pct") == 2.0
    assert "corrupted_blood_red" not in maa_map["55958"].defence


def test_ice_bite_freeze_source_skill_gating() -> None:
    """Ice Bite II (`data/poe2db_1.0/Ice_Bite_II.txt:65-88`) activates ONLY when the supported skill freezes."""
    # 1. Unrelated triggered skill (Elemental Expression) freezes -> MUST NOT activate Ice Bite when gated!
    tr_ee = sc.AilmentTracker(
        ailment_threshold=71_303.0,
        poise_threshold=236_905.0,
        has_ice_bite2=True,
        ice_bite_source_skill="twirling_assault",
    )
    tr_ee.freeze_buildup = 0.99
    tr_ee.on_elemental_expression_hit(1.0, cold_dmg=500_000.0, in_steady=True)
    assert tr_ee.freeze_until_t == pytest.approx(5.0)
    assert tr_ee.ss_freezes == 1
    assert tr_ee.ice_bite_until_t == -1.0

    # 2. Unrelated skill via on_hit_group / Shade / unattributed hit -> MUST NOT activate Ice Bite when gated!
    for label, call_fn in (
        (
            "other_skill",
            lambda tr: tr.on_hit_group(
                2.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0, source_skill="whirling_slash"
            ),
        ),
        (
            "shade",
            lambda tr: tr.on_hit_group(
                2.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0, flags=sc.SHADE_HIT_FLAGS
            ),
        ),
        (
            "unattributed",
            lambda tr: tr.on_hit_group(2.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0),
        ),
    ):
        tr = sc.AilmentTracker(
            ailment_threshold=71_303.0,
            poise_threshold=236_905.0,
            has_ice_bite2=True,
            ice_bite_source_skill="twirling_assault",
        )
        tr.freeze_buildup = 0.99
        call_fn(tr)
        assert tr.freeze_until_t == pytest.approx(6.0), f"{label} should still freeze target"
        assert tr.ice_bite_until_t == -1.0, f"{label} must NOT trigger Ice Bite gated on twirling_assault"

    # 3. Matching supported skill DOES activate Ice Bite (9.0s vs Unique = 6.0s * 1.5)!
    for label, call_fn in (
        (
            "kwarg_source_skill",
            lambda tr: tr.on_hit_group(
                1.0, n_hits=1, total_dmg=500_000.0, cold_dmg=500_000.0, source_skill="twirling_assault"
            ),
        ),
        (
            "flags_source_skill",
            lambda tr: tr.on_hit_group(
                1.0,
                n_hits=1,
                total_dmg=500_000.0,
                cold_dmg=500_000.0,
                flags=sc.HitSourceFlags(source_skill="twirling_assault"),
            ),
        ),
        (
            "on_hits_player_source_skill",
            lambda tr: tr.on_hits(
                1.0,
                player_group=(1, 500_000.0, 500_000.0, 0.0, 0.0),
                player_source_skill="twirling_assault",
            ),
        ),
    ):
        tr = sc.AilmentTracker(
            ailment_threshold=71_303.0,
            poise_threshold=236_905.0,
            has_ice_bite2=True,
            ice_bite_source_skill="twirling_assault",
        )
        tr.freeze_buildup = 0.99
        call_fn(tr)
        assert tr.freeze_until_t == pytest.approx(5.0)
        assert tr.ice_bite_until_t == pytest.approx(10.0), f"{label} MUST activate Ice Bite for 9.0s"

    # 4. Backward compatibility: when ice_bite_source_skill is None (default), any freeze activates Ice Bite
    tr_legacy = sc.AilmentTracker(
        ailment_threshold=71_303.0,
        poise_threshold=236_905.0,
        has_ice_bite2=True,
    )
    tr_legacy.freeze_buildup = 0.99
    tr_legacy.on_elemental_expression_hit(1.0, cold_dmg=500_000.0)
    assert tr_legacy.ice_bite_until_t == pytest.approx(10.0)
