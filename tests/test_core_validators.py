"""Regression tests for `sebbuild_poe2.core.validators` (objective PoE2 1.0 legality & export invariants)."""

from __future__ import annotations

import base64
import zlib

import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import validators as v
from sebbuild_poe2.core.tree_graph import TreeGraph

# ---------------------------------------------------------------------------
# 1. Stage progression (passive budgets, connectivity, respec caps)
# ---------------------------------------------------------------------------


def test_validate_stage_progression_budgets_connectivity_and_respec():
    tg = TreeGraph("Monk", ascendancy_id="Monk2", roots=["44683"])
    root = "44683"
    # Build a small connected chain from Monk root.
    n1 = tg.adj[root][0]
    n2 = next(x for x in tg.adj[n1] if x != root)
    n3 = next(x for x in tg.adj[n2] if x not in (root, n1))
    # Pick a far-away node not adjacent to {root, n1, n2, n3}.
    far = next(nid for nid, dist in tg.root_dist.items() if dist >= 8)

    stages_ok = [
        v.StageTreeSnapshot("Act 5", frozenset({n1, n2}), travel_attrs={n1: "dex"}),
        v.StageTreeSnapshot("Act 6", frozenset({n1, n2, n3}), travel_attrs={n1: "dex"}),
        v.StageTreeSnapshot("Early", frozenset({n1, n2, n3}), travel_attrs={n1: "int"}),  # 1 flip <= 10
    ]
    assert v.validate_stage_progression(stages_ok, tree_graph=tg) == []

    # Build-specific stricter respec override on Act 6 -> Early (cap 0) rejects the 1 travel flip.
    errs_strict = v.validate_stage_progression(stages_ok, tree_graph=tg, respec_cap_overrides={"Act 6 -> Early": 0})
    assert any("override cap 0" in e for e in errs_strict)

    # Act 5 -> Act 6 removal violates global 0-respec limit.
    stages_bad_act = [
        v.StageTreeSnapshot("Act 5", frozenset({n1, n2})),
        v.StageTreeSnapshot("Act 6", frozenset({n1})),
    ]
    assert any("exceeds limit 0" in e for e in v.validate_stage_progression(stages_bad_act, tree_graph=tg))

    # Disconnected node fails unless explicitly listed in disconnected_nodes.
    stages_disc = [v.StageTreeSnapshot("Early", frozenset({n1, far}))]
    assert any("disconnected" in e for e in v.validate_stage_progression(stages_disc, tree_graph=tg))
    stages_disc_ok = [v.StageTreeSnapshot("Early", frozenset({n1, far}), disconnected_nodes=frozenset({far}))]
    assert v.validate_stage_progression(stages_disc_ok, tree_graph=tg) == []

    # Passive budget violation (Early base budget = 98; zero Expedition Boons).
    over_budget = [v.StageTreeSnapshot("Early", frozenset(str(i) for i in range(99)))]
    assert any("exceeds budget 98" in e for e in v.validate_stage_progression(over_budget))
    assert v.validate_stage_progression(over_budget, bonus_asc_passives=1) == []
    # max_passives_override cannot inflate above tier budget.
    override_too_high = [v.StageTreeSnapshot("Early", frozenset({n1}), max_passives_override=99)]
    assert any("zero Expedition Boons" in e for e in v.validate_stage_progression(override_too_high))


# ---------------------------------------------------------------------------
# 2. Attribute requirements (per weapon set, zero self-equip loops, +5/support)
# ---------------------------------------------------------------------------


def test_validate_attribute_requirements_self_equip_and_supports():
    base = v.AttributeTriple(strength=60, dexterity=60, intelligence=60)
    # Single-item self-equip loop: requires 100 Str while granting +50 Str (only 60 without self).
    self_loop = [v.GearAttributeSpec("BodyArmour1", "Heavy Plate", req_str=100, grant_str=50)]
    errs = v.validate_attribute_requirements(base, gear=self_loop, weapon_sets=(1,))
    assert any("cannot self-equip" in e and "Str 60 < 100" in e for e in errs)

    # Two-item circular self-equip loop: neither item can be equipped first from 60 Str.
    mutual_loop = [
        v.GearAttributeSpec("BodyArmour1", "Plate A", req_str=100, grant_str=50),
        v.GearAttributeSpec("Helm1", "Helm B", req_str=100, grant_str=50),
    ]
    errs_loop = v.validate_attribute_requirements(base, gear=mutual_loop, weapon_sets=(1,))
    assert any("circular attribute self-equip loop" in e for e in errs_loop)

    # Valid sequential equipping: Ring (+40 Str, req 0) enables Body (req 100, +30 Str).
    chain_ok = [
        v.GearAttributeSpec("Ring1", "Ruby Ring", req_str=0, grant_str=40),
        v.GearAttributeSpec("BodyArmour1", "Plate", req_str=100, grant_str=30),
    ]
    gems_ok = [v.ActiveGemRequirement("Worldcutter", level=20, req_str=130)]
    sups_ok = [v.SupportGemRequirement(f"RedSup{i}", "R") for i in range(12)]  # 12 * 5 = 60 Str
    assert v.validate_attribute_requirements(base, gear=chain_ok, active_gems=gems_ok, support_gems=sups_ok) == []

    # Weapon Set 2 has lower Dex on tree -> fails Set 2 active gem & +5/support green count.
    base_sets = {1: v.AttributeTriple(100, 120, 80), 2: v.AttributeTriple(100, 50, 80)}
    green_sups = [v.SupportGemRequirement(f"G{i}", "green") for i in range(11)]  # 55 Dex > 50 in Set 2
    set2_gem = [v.ActiveGemRequirement("Sniper's Mark", level=20, req_dex=100, weapon_sets=frozenset({2}))]
    errs_ws = v.validate_attribute_requirements(base_sets, active_gems=set2_gem, support_gems=green_sups)
    assert any("Weapon Set 2" in e and "Sniper's Mark" in e for e in errs_ws)
    assert any("Weapon Set 2" in e and "cumulative support" in e for e in errs_ws)
    assert not any("Weapon Set 1" in e for e in errs_ws)

    # Mixed-sign grants: legal item (+10 Str, -1 Dex) enables a 20 Str requirement from base (10, 10, 10).
    mixed_base = v.AttributeTriple(strength=10, dexterity=10, intelligence=10)
    mixed_ok = [
        v.GearAttributeSpec("Ring1", "Mixed Ring", req_str=0, grant_str=10, grant_dex=-1),
        v.GearAttributeSpec("BodyArmour1", "Str Vest", req_str=20),
    ]
    assert v.validate_attribute_requirements(mixed_base, gear=mixed_ok, weapon_sets=(1,)) == []

    # Two mutually dependent items with negative grants are still rejected as circular.
    mixed_loop = [
        v.GearAttributeSpec("BodyArmour1", "Cursed Plate", req_str=100, grant_str=50, grant_dex=-5),
        v.GearAttributeSpec("Helm1", "Cursed Helm", req_str=100, grant_str=50, grant_dex=-5),
    ]
    errs_mixed_loop = v.validate_attribute_requirements(base, gear=mixed_loop, weapon_sets=(1,))
    assert any("circular attribute self-equip loop" in e for e in errs_mixed_loop)


# ---------------------------------------------------------------------------
# 3. Spirit budget & Lead me through Grace (`CalcSetup.lua:1522-1530`)
# ---------------------------------------------------------------------------


def test_validate_spirit_budget_and_lead_me_through_grace():
    hosts = [
        v.PersistentSpiritHost("Grim Bargain", base_spirit=60),
        v.PersistentSpiritHost("Herald of Ice", base_spirit=30),
        v.PersistentSpiritHost("War Banner", base_spirit=30, inc_eff=20.0),  # 25 Spirit
    ]
    sources_ok = [
        v.SpiritSource("Campaign Acts 1-6", 100, kind="campaign"),
        v.SpiritSource("Against the Darkness (passive area)", 24, kind="passive_area"),
    ]
    assert v.validate_spirit_budget(hosts, spirit_sources=sources_ok, cannot_gain_spirit_from_equipment=True) == []

    # Lead me through Grace blocks BOTH equipment flat Spirit AND jewel-item flat Spirit.
    sources_illegal = [
        v.SpiritSource("Campaign Acts 1-6", 100, kind="campaign"),
        v.SpiritSource("Amulet", 40, kind="equipment"),
        v.SpiritSource("Rare Sapphire Jewel", 15, kind="jewel_item"),
    ]
    errs = v.validate_spirit_budget(hosts, spirit_sources=sources_illegal, cannot_gain_spirit_from_equipment=True)
    assert any("equipment" in e and "Amulet" in e for e in errs)
    assert any("jewel_item" in e and "Rare Sapphire Jewel" in e for e in errs)
    # Excluded illegal sources leave 100 < 115 reserved -> budget shortfall reported too!
    assert any("exceeds available Spirit 100" in e for e in errs)

    # Without Lead me through Grace, equipment & jewel Spirit are legal and cover 115 <= 155.
    assert (
        v.validate_spirit_budget(hosts, spirit_sources=sources_illegal, cannot_gain_spirit_from_equipment=False) == []
    )

    # Passing both spirit_sources and total_spirit raises ValueError to prevent silent double-counting.
    with pytest.raises(ValueError, match="not both"):
        v.validate_spirit_budget(hosts, spirit_sources=sources_ok, total_spirit=100)


# ---------------------------------------------------------------------------
# 4. Resistance floors (CI waiver & CI/Blood Magic keystone legality)
# ---------------------------------------------------------------------------


def test_validate_resistance_floors_ci_and_blood_price():
    res_low_chaos = {"fire": 0.75, "cold": 0.75, "lightning": 0.75, "chaos": -0.20}
    assert v.validate_resistance_floors(res_low_chaos, chaos_inoculation=True) == []
    assert any("chaos" in e for e in v.validate_resistance_floors(res_low_chaos, chaos_inoculation=False))

    # Build-specific floors (e.g. MAA Blood Price 86% Chaos) are supplied via `base_floors`, not hardcoded in core.
    res_bp_80 = {"fire": 0.75, "cold": 0.75, "lightning": 0.75, "chaos": 0.80}
    assert v.validate_resistance_floors(res_bp_80, blood_price=True) == []
    maa_floors = {"fire": 0.75, "cold": 0.75, "lightning": 0.75, "chaos": 0.86}
    assert any("86.0%" in e for e in v.validate_resistance_floors(res_bp_80, base_floors=maa_floors, blood_price=True))

    res_bp_ok = {"fire": 0.75, "cold": 0.75, "lightning": 0.75, "chaos": 0.86}
    assert v.validate_resistance_floors(res_bp_ok, base_floors=maa_floors, blood_price=True) == []

    # Blood Price (grants Blood Magic) + Chaos Inoculation is an objective keystone contradiction.
    assert any(
        "Chaos Inoculation" in e
        for e in v.validate_resistance_floors(res_bp_ok, chaos_inoculation=True, blood_price=True)
    )


# ---------------------------------------------------------------------------
# 5. Gem & support legality
# ---------------------------------------------------------------------------


def test_validate_gem_and_support_legality():
    # Ordinary supports allowed on multiple hosts; single Lineage support allowed.
    ok_hosts = [
        v.SkillHostSpec("Worldcutter", level=20, quality=20, supports=("Heft", "Efficiency II", "Rakiata's Flow")),
        v.SkillHostSpec("Cyclone", level=20, quality=20, supports=("Heft", "Efficiency II", "Momentum")),
        v.SkillHostSpec(
            "Unbound Avatar", level=20, quality=0, is_ascendancy_granted=True, supports=("Prolonged Duration II",)
        ),
    ]
    assert v.validate_gem_and_support_legality(ok_hosts) == []

    # Ascendancy-granted skill > Lv20 or > 0%Q fails.
    bad_asc = [v.SkillHostSpec("Unbound Avatar", level=21, quality=20, is_ascendancy_granted=True)]
    errs_asc = v.validate_gem_and_support_legality(bad_asc)
    assert any("level 21 exceeds Lv20" in e for e in errs_asc)
    assert any("quality 20% must be 0%" in e for e in errs_asc)

    # Duplicate Lineage support across hosts fails by default (max_lineage_count=1); allowed when max_lineage_count=2.
    dup_lineage = [
        v.SkillHostSpec("Worldcutter", supports=("Atalui's Bloodletting", "Oisín's Oath")),
        v.SkillHostSpec("Cyclone", supports=("Atalui's Bloodletting", "Oisin's Oath")),
    ]
    errs_lin = v.validate_gem_and_support_legality(dup_lineage)
    assert sum("Lineage support" in e for e in errs_lin) == 2
    assert v.validate_gem_and_support_legality(dup_lineage, max_lineage_count=2) == []

    # GGPK support family conflicts on one host (tiered AND cross-named / multi-family supports).
    for pair, fam in (
        (("Brutality I", "Brutality II"), "brutality"),
        (("Brutality II", "Pure Brutality"), "brutality"),
        (("Lifetap", "Atalui's Bloodletting"), "lifetap"),
        (("Rage I", "Bloodthirst"), "rage"),
        (("Font of Anger", "Font of Mana"), "font"),
        (("Expanse", "Magnified Area II"), "increasedareaofeffect"),
    ):
        errs_fam = v.validate_gem_and_support_legality([v.SkillHostSpec("Worldcutter", supports=pair)])
        assert any("conflicting support family" in e and fam in e for e in errs_fam), f"{pair} missed {fam}: {errs_fam}"

    # Non-Gemling character claiming Gemling altQualityStats fails; Gemling allows it.
    alt_q_host = [
        v.SkillHostSpec(
            "Worldcutter",
            quality=20,
            claimed_quality_stats=frozenset({"world_cutter_damage_+%_final_per_additional_stage"}),
        )
    ]
    assert any(
        "Gemling-only altQualityStats" in e for e in v.validate_gem_and_support_legality(alt_q_host, is_gemling=False)
    )
    assert v.validate_gem_and_support_legality(alt_q_host, is_gemling=True) == []


# ---------------------------------------------------------------------------
# 6. Limited-to-1 augments & socket-count legality
# ---------------------------------------------------------------------------


def test_validate_limited_augments_and_sockets():
    reg = v.load_limited_augments()
    assert "soul core of ticaba" in reg
    assert "jiquani's soul core of severing" in reg
    assert "farrul's rune of the chase" in reg
    assert "idol of sirrius" in reg
    assert "raven-touched shard" in reg
    assert reg["amanamu's gaze"].limit_group == "Ancient Augment"
    assert reg["legacy of mjolner"].limit_group == "Aldur's Legacy"

    # Non-limited runes may repeat; distinct Limited-to-1 augments are legal.
    ok_items = [
        v.ItemAugmentSpec(
            "Weapon1",
            augments=("Greater Iron Rune (Weapon)", "Greater Iron Rune (Weapon)"),
            item_class="Two Hand Swords",
            max_sockets=2,
            weapon_sets=frozenset({1}),
        ),
        v.ItemAugmentSpec(
            "Weapon2",
            augments=("Perfect Iron Rune (Weapon)", "Jiquani's Soul Core of Severing"),
            item_class="Two Hand Swords",
            max_sockets=2,
            weapon_sets=frozenset({2}),
        ),
        v.ItemAugmentSpec("Boots1", augments=("Farrul's Rune of the Chase",), item_class="Boots", max_sockets=1),
    ]
    assert v.validate_limited_augments(ok_items) == []

    # Duplicate individual Limited-to-1 across active slots fails.
    dup_ind = [
        v.ItemAugmentSpec("BodyArmour1", augments=("Soul Core of Ticaba",), item_class="Body Armours", max_sockets=2),
        v.ItemAugmentSpec("Helm1", augments=("Soul Core of Ticaba",), item_class="Helmets", max_sockets=1),
    ]
    assert any("Limited to 1 augment" in e for e in v.validate_limited_augments(dup_ind))

    # Two DIFFERENT Ancient Augments violate shared `Limited to: 1 Ancient Augment` group!
    dup_ancient = [
        v.ItemAugmentSpec("Helm1", augments=("Amanamu's Gaze",), item_class="Helmets", max_sockets=1),
        v.ItemAugmentSpec("Gloves1", augments=("Tecrod's Gaze",), item_class="Gloves", max_sockets=1),
    ]
    assert any("Ancient Augment" in e for e in v.validate_limited_augments(dup_ancient))

    # Socket count exceeding item max_sockets or PoE2 base socketLimit (singular & plural item classes) fails.
    over_sock = [
        v.ItemAugmentSpec(
            "Helm1",
            augments=("Greater Body Rune", "Greater Body Rune"),
            item_class="Helmets",
            max_sockets=1,
        ),
        v.ItemAugmentSpec("Ring1", augments=("Greater Body Rune",), item_class="Rings"),
        v.ItemAugmentSpec("Weapon1", augments=("Greater Iron Rune",) * 5, item_class="Bow"),
    ]
    errs_sock = v.validate_limited_augments(over_sock)
    assert any("exceed item max_sockets (1)" in e for e in errs_sock)
    assert any("Ring1" in e and "socketLimit 0" in e for e in errs_sock)
    assert any("Weapon1" in e and "socketLimit 4" in e for e in errs_sock)
    assert (
        v.validate_limited_augments(
            [v.ItemAugmentSpec("Weapon1", augments=("Greater Iron Rune",) * 4, item_class="Bow")]
        )
        == []
    )


# ---------------------------------------------------------------------------
# 7. Unified jewel loadout publication (jewel_engine + roll_policy + notable dedup)
# ---------------------------------------------------------------------------


def test_validate_jewel_loadout_publication_and_notable_dedup():
    geom = je.get_default_geometry()
    sock = min(geom.regular_jewel_sockets, key=int)
    notable_nid, notable_node = next(
        (nid, nd)
        for nid, nd in sorted(geom.nodes.items(), key=lambda kv: int(kv[0]))
        if nd.get("isNotable") and nd.get("name")
    )
    notable_name = str(notable_node["name"])
    other_notable = next(
        str(nd["name"])
        for nid, nd in sorted(geom.nodes.items(), key=lambda kv: int(kv[0]))
        if nd.get("isNotable") and nd.get("name") and str(nd["name"]) != notable_name
    )

    # Legal StandardRareJewel (realistic roll) + non-overlapping Anoint -> 0 errors.
    good_rare = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=sock,
            mods=(
                je.RareJewelMod("inc_es", 15.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 14.0, "suffix"),
            ),
        )
    )
    assert (
        v.validate_jewel_loadout_publication(
            [good_rare],
            "late",
            [sock, notable_nid],
            geom,
            anoint_notable=other_notable,
        )
        == []
    )

    # Duplicate notable between Anoint and allocated tree fails.
    errs_anoint = v.validate_jewel_loadout_publication(
        [good_rare],
        "late",
        [sock, notable_nid],
        geom,
        anoint_notable=notable_name,
    )
    assert any("both Anoint and allocated passive tree" in e for e in errs_anoint)

    # Duplicate notable between Megalomaniac and allocated tree + Anoint fails.
    mega = je.MegalomaniacJewel(notables=(notable_name, other_notable), socket_nid=sock)
    errs_mega = v.validate_jewel_loadout_publication(
        [mega],
        "chase",
        [sock, notable_nid],
        geom,
        anoint_notable=other_notable,
    )
    assert any("both Megalomaniac and allocated passive tree" in e for e in errs_mega)
    assert any("both Anoint and Megalomaniac" in e for e in errs_mega)

    # Distinct passive nodes sharing the same display name (`Devastation` 1155 vs 48006) must NOT collide!
    assert (
        v.validate_jewel_loadout_publication(
            [good_rare],
            "late",
            [sock, "1155"],
            geom,
            anoint_notable="48006",
        )
        == []
    )
    # Same node ID (`1155` allocated and `1155` anointed) IS flagged as a duplicate.
    assert any(
        "both Anoint and allocated passive tree" in e
        for e in v.validate_jewel_loadout_publication([good_rare], "late", [sock, "1155"], geom, anoint_notable="1155")
    )

    # Roll realism failure (all-max StandardRareJewel) is surfaced through the unified entry point.
    maxed_rare = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=sock,
            mods=(
                je.RareJewelMod("inc_es", 18.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 18.0, "suffix"),
            ),
        )
    )
    errs_roll = v.validate_jewel_loadout_publication([maxed_rare], "chase", [sock], geom)
    assert any("roll realism" in e and "all-max" in e for e in errs_roll)


# ---------------------------------------------------------------------------
# 7b. Campaign jewel socket & 1-desired-mod jewel legality (Act 1 vs Act 2–6)
# ---------------------------------------------------------------------------


def test_validate_campaign_jewel_socket_legality_and_roll_policy():
    from sebbuild_poe2.core import roll_policy as rp

    assert rp.CAMPAIGN_JEWEL_MIN_ACT == 2
    assert rp.CAMPAIGN_JEWEL_MAX_MODS == 1
    assert v.CAMPAIGN_JEWEL_MIN_ACT == 2
    assert v.CAMPAIGN_JEWEL_MAX_MODS == 1

    geom = je.get_default_geometry()
    sockets = sorted(geom.regular_jewel_sockets, key=int)
    sock_a, sock_b = sockets[0], sockets[1]
    non_socket = next(
        nid for nid, nd in sorted(geom.nodes.items(), key=lambda kv: int(kv[0])) if not nd.get("isJewelSocket")
    )

    # Realistic 1-mod StandardRareJewel (Sapphire inc_es 10..18 -> 14.0 is pos 0.50 <= early cap 0.55)
    one_mod_ok = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=sock_a,
            mods=(je.RareJewelMod("inc_es", 14.0, "prefix"),),
        )
    )
    # Over-rolled 1-mod StandardRareJewel (18.0 -> pos 1.0 > early cap 0.55)
    one_mod_over = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=sock_a,
            mods=(je.RareJewelMod("inc_es", 18.0, "prefix"),),
        )
    )
    # 2-mod StandardRareJewel (even with realistic early rolls, > 1 mod forbidden in campaign!)
    two_mod_rare = je.recompute_standard_rare_jewel(
        je.StandardRareJewel(
            base_type="Sapphire",
            socket_nid=sock_a,
            mods=(
                je.RareJewelMod("inc_es", 13.0, "prefix"),
                je.RareJewelMod("inc_crit_dmg", 13.0, "suffix"),
            ),
        )
    )
    unique_prism = je.PrismOfBeliefJewel(skill_name="Siphoning Strike", level_bonus=2, socket_nid=sock_a)
    unique_hotw = je.HeartOfTheWellJewel(
        prefixes=(je.HeartOfTheWellModRoll("extra_fire", 8.0),),
        suffixes=(je.HeartOfTheWellModRoll("inc_crit_chance", 16.0),),
        socket_nid=sock_a,
    )
    time_lost = je.TimeLostJewel(base_type="Sapphire", socket_nid=sock_a, radius_tier="medium", small_effect_pct=18.0)

    # 1. Act 1: 0 jewel sockets and 0 jewels allowed.
    assert v.validate_campaign_jewel_socket_legality("Act 1", [non_socket], (), geom=geom) == []
    assert v.validate_campaign_jewel_socket_legality(1, [non_socket], (), geom=geom) == []
    errs_act1_sock = v.validate_campaign_jewel_socket_legality("Act 1", [non_socket, sock_a], (), geom=geom)
    assert any("Act 1" in e and "0 jewel sockets" in e and sock_a in e for e in errs_act1_sock)
    errs_act1_jwl = v.validate_campaign_jewel_socket_legality("Act 1", [non_socket, sock_a], [one_mod_ok], geom=geom)
    assert any("0 jewel sockets" in e for e in errs_act1_jwl)
    assert any("0 jewels allowed" in e for e in errs_act1_jwl)
    assert rp.validate_jewel_roll_realism(one_mod_ok, "act1") != []

    # 2. Act 2–6: jewel sockets allowed, 1-mod realistic StandardRareJewel accepted across all Act 2..6 forms.
    for stage in ("Act 2", "Act 3", "Act 4", "Act 5", "Act 6", "act2", "act6", 2, 6):
        assert v.validate_campaign_jewel_socket_legality(stage, [non_socket, sock_a], (), geom=geom) == []
        assert v.validate_campaign_jewel_socket_legality(stage, [non_socket, sock_a], [one_mod_ok], geom=geom) == []

    for tier_lbl in ("campaign", "act2", "act3", "act4", "act5", "act6", "Act 2"):
        assert rp.validate_jewel_roll_realism(one_mod_ok, tier_lbl) == []

    # 3. Act 2–6 rejects 2-mod rare, over-rolled 1-mod rare, Unique jewels, and Time-Lost jewels!
    errs_2mod = v.validate_campaign_jewel_socket_legality("Act 3", [sock_a], [two_mod_rare], geom=geom)
    assert any("2 desired mods exceeds campaign" in e for e in errs_2mod)
    assert any("2 desired mods exceeds campaign" in e for e in rp.validate_jewel_roll_realism(two_mod_rare, "campaign"))

    errs_over = v.validate_campaign_jewel_socket_legality("Act 4", [sock_a], [one_mod_over], geom=geom)
    assert any("early cap 0.55" in e for e in errs_over)
    assert any("early cap 0.55" in e for e in rp.validate_jewel_roll_realism(one_mod_over, "campaign"))

    for forbidden in (unique_prism, unique_hotw, time_lost):
        errs_f = v.validate_campaign_jewel_socket_legality("Act 5", [sock_a], [forbidden], geom=geom)
        assert any("only allows StandardRareJewel" in e for e in errs_f), f"expected rejection for {forbidden.family}"
        errs_rp = rp.validate_jewel_roll_realism(forbidden, "campaign")
        assert any("only allows StandardRareJewel" in e for e in errs_rp), (
            f"expected rp rejection for {forbidden.family}"
        )

    # 4. Socket allocation & duplicate socket checks in Act 2–6.
    errs_unalloc = v.validate_campaign_jewel_socket_legality("Act 2", [sock_b], [one_mod_ok], geom=geom)
    assert any("not in allocated_nodes" in e for e in errs_unalloc)
    errs_dup = v.validate_campaign_jewel_socket_legality("Act 2", [sock_a], [one_mod_ok, one_mod_ok], geom=geom)
    assert any("duplicate jewel socket" in e for e in errs_dup)

    # 5. Invalid campaign stage raises ValueError (and unknown roll_policy tier still raises KeyError).
    with pytest.raises(ValueError):
        v.validate_campaign_jewel_socket_legality("Act 7", [non_socket], (), geom=geom)
    with pytest.raises(ValueError):
        v.validate_campaign_jewel_socket_legality(0, [non_socket], (), geom=geom)
    with pytest.raises(KeyError):
        rp.validate_jewel_roll_realism(one_mod_ok, "nonexistent_tier")


# ---------------------------------------------------------------------------
# 8. PoB2 XML & `.pob2.txt` export validation
# ---------------------------------------------------------------------------


def test_validate_pob_xml_export_weapon_sets_share_code_and_version():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<PathOfBuilding2>\n"
        '  <Skills activeSkillSet="1">\n'
        '    <SkillSet id="1" title="Endgame">\n'
        '      <Skill enabled="true" set1="false" set2="true" label="Worldcutter">\n'
        '        <Gem nameSpec="Worldcutter" level="20" quality="20" enabled="true" />\n'
        "      </Skill>\n"
        '      <Skill enabled="true" set1="true" set2="false" label="Cyclone">\n'
        '        <Gem nameSpec="Cyclone" level="20" quality="20" enabled="true" />\n'
        "      </Skill>\n"
        '      <Skill enabled="true" label="War Banner">\n'
        '        <Gem nameSpec="War Banner" level="20" quality="20" enabled="true" />\n'
        "      </Skill>\n"
        "    </SkillSet>\n"
        "  </Skills>\n"
        "</PathOfBuilding2>\n"
    )
    code = base64.urlsafe_b64encode(zlib.compress(xml.encode("utf-8"), 9)).decode("ascii")
    bindings = {"Worldcutter": {2}, "Cyclone": {1}, "War Banner": {1, 2}}

    assert v.validate_pob_xml_export(xml, pob2_code_path_or_text=code, declared_skill_bindings=bindings) == []

    # Omitted `set3` is disabled when preceding sets are explicitly `"false"` (`SkillsTab.lua:319-321`).
    bindings_3set = {"Worldcutter": {2}, "Cyclone": {1}, "War Banner": {1, 2, 3}}
    assert v.validate_pob_xml_export(xml, declared_skill_bindings=bindings_3set, num_weapon_sets=3) == []
    assert any(
        "weapon sets [2] != declared [2, 3]" in e
        for e in v.validate_pob_xml_export(xml, declared_skill_bindings={"Worldcutter": {2, 3}}, num_weapon_sets=3)
    )

    # Non-canonical casing like set3="True" must be rejected (PoB2 compares literal `"true"` in SkillsTab.lua:315-318).
    bad_case_xml = xml.replace('set2="true" label="Worldcutter"', 'set2="true" set3="True" label="Worldcutter"')
    errs_case = v.validate_pob_xml_export(
        bad_case_xml, declared_skill_bindings={"Worldcutter": {2, 3}}, num_weapon_sets=3
    )
    assert any("invalid set3='True'" in e for e in errs_case)

    # Mismatched weapon-set binding fails.
    bad_bindings = {"Worldcutter": {1}, "Cyclone": {1}}
    assert any(
        "weapon sets [2] != declared [1]" in e
        for e in v.validate_pob_xml_export(xml, declared_skill_bindings=bad_bindings)
    )

    # Non-byte-identical share code fails.
    altered_code = base64.urlsafe_b64encode(zlib.compress((xml + " ").encode("utf-8"), 9)).decode("ascii")
    assert any("not byte-identical" in e for e in v.validate_pob_xml_export(xml, pob2_code_path_or_text=altered_code))

    # Project VERSION check is opt-in (default None skips check); explicit expected_project_version enforces match.
    assert v.validate_pob_xml_export(xml, expected_project_version="0.1.0") == []
    assert any("Project VERSION" in e for e in v.validate_pob_xml_export(xml, expected_project_version="9.9.9"))

    # Verify both committed repository PoB2 exports decode byte-identically and pass VERSION == "0.1.0".
    assert (
        v.validate_pob_xml_export(
            P.INVOKER_POB_DIR / "invoker.xml",
            pob2_code_path_or_text=P.INVOKER_POB_DIR / "invoker.pob2.txt",
            expected_project_version="0.1.0",
        )
        == []
    )
    assert (
        v.validate_pob_xml_export(
            P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml",
            pob2_code_path_or_text=P.MAA_POB_DIR / "master_at_arms_sword_10stage.pob2.txt",
            expected_project_version="0.1.0",
        )
        == []
    )
