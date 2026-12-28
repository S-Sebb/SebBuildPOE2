"""Wave 15 lossless performance & parity tests for item_model, roll_policy, validators, gem_meta, skill_search."""

from __future__ import annotations

import unicodedata

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import skill_search as sks
from sebbuild_poe2.core import validators as val


def _ref_norm_key(text: str) -> str:
    folded = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii")
    return " ".join(folded.strip().lower().split())


@pytest.mark.parametrize(
    "raw",
    [
        "Iron Rune",
        "  Iron Rune  ",
        "Mjölner",
        "Oisín's Oath",
        "Atalui's\tBloodletting",
        "Cast  on\nCritical\r\nStrike",
        "Foo\vBar\fBaz",
        "",
        "   \t\n  ",
        "Brutality II",
        "Ailith's Chimes (Weapon)",
        "Catha's Brilliance",
    ],
)
def test_norm_key_parity(raw: str) -> None:
    expected = _ref_norm_key(raw)
    assert gm._norm_key(raw) == expected
    assert val._norm_key(raw) == expected


def test_parse_mod_line_additive_overwrite_max_error_and_mutability() -> None:
    # Additive stacking + mutability safety across cached calls
    loc1, glob1 = {}, {}
    im.parse_mod_line("155% increased Physical Damage", True, False, loc1, glob1)
    im.parse_mod_line("20% increased Physical Damage", True, False, loc1, glob1)
    assert loc1["phys_pct"] == 175.0

    loc2, glob2 = {}, {}
    im.parse_mod_line("155% increased Physical Damage", True, False, loc2, glob2)
    loc2["phys_pct"] = 999.0
    assert loc1["phys_pct"] == 175.0

    # Hybrid armour local line
    aloc, aglob = {}, {}
    im.parse_mod_line("140% increased Armour and Evasion Rating", False, True, aloc, aglob)
    assert aloc == {"ar_pct": 140.0, "ev_pct": 140.0}
    assert aglob == {}

    # Overwrite semantics
    _, g_ov = {}, {"flask_reduced_amount_pct": 50.0, "blood_price_pct": 5.0, "augment_socket_override": 2.0}
    im.parse_mod_line("75% reduced Amount Recovered", False, False, {}, g_ov)
    im.parse_mod_line("Attacks gain added Physical damage equal to 18% of their Life Cost", False, False, {}, g_ov)
    im.parse_mod_line("Has 6 Augment Sockets (Hidden)", False, False, {}, g_ov)
    assert g_ov["flask_reduced_amount_pct"] == 75.0
    assert g_ov["blood_price_pct"] == 18.0
    assert g_ov["augment_socket_override"] == 6.0

    # Max semantics (boss_life_reserved_pct)
    g_max_keep = {"boss_life_reserved_pct": 15.0}
    im.parse_mod_line("Enemies in your Presence have at least 10% of Life Reserved", False, False, {}, g_max_keep)
    assert g_max_keep["boss_life_reserved_pct"] == 15.0

    g_max_raise: dict[str, float] = {}
    im.parse_mod_line("Enemies in your Presence have at least 10% of Life Reserved", False, False, {}, g_max_raise)
    assert g_max_raise["boss_life_reserved_pct"] == 10.0

    # Recursive Mageblood Legacy line
    g_mb: dict[str, float] = {}
    im.parse_mod_line("Mageblood Legacy (Bismuth): +45% to all Elemental Resistances", False, False, {}, g_mb)
    assert g_mb["fire_res"] == 45.0
    assert g_mb["cold_res"] == 45.0
    assert g_mb["light_res"] == 45.0

    # ValueError parity on unknown lines (twice to ensure cache doesn't swallow exception)
    for _ in range(2):
        with pytest.raises(ValueError, match="Unrecognized affix line"):
            im.parse_mod_line("This is definitely not a PoE2 affix line 12345", False, False, {}, {})

    # Empty / whitespace no-op
    e_loc, e_glob = {}, {}
    im.parse_mod_line("   ", True, True, e_loc, e_glob)
    assert e_loc == {} and e_glob == {}


def test_aggregate_loadout_kalandra_morior_atziri_and_limited_augments() -> None:
    ring1 = im.build_unique(
        slot="Ring1",
        name="Test Ring",
        base_name="Prismatic Ring",
        ilvl=70,
        unique_lines=["+60 to maximum Life", "+20% to Fire Resistance"],
        quality=0,
    )
    kalandra = im.make_kalandras_touch(slot="Ring2")
    assert kalandra.computed_global == {"kalandras_touch": 1.0}

    body_atziri = im.build_unique(
        slot="BodyArmour1",
        name="Atziri's Splendour",
        base_name="Sacrificial Regalia",
        ilvl=80,
        unique_lines=[
            "Has 6 Augment Sockets (Hidden)",
            "+20 to Spirit",
        ],
        augments=[
            "Greater Body Rune",
            "Greater Body Rune",
            "Greater Body Rune",
            "Greater Body Rune",
            "Greater Body Rune",
            "Greater Body Rune",
        ],
        quality=20,
    )
    agg = im.aggregate_loadout([ring1, kalandra, body_atziri], weapon_set=1)
    # Opposite ring reflected into Kalandra's Touch without mutating the source item
    assert kalandra.computed_global == {"kalandras_touch": 1.0}
    assert agg.global_stats["flat_life"] == pytest.approx(60.0 * 2 + 75.0 * 6)
    assert agg.global_stats["fire_res"] == pytest.approx((9.0 + 20.0) * 2)
    assert agg.equipment_spirit == pytest.approx(20.0)

    # Morior Invictus 4-socket override
    morior = im.build_unique(
        slot="BodyArmour1",
        name="Morior Invictus",
        base_name="Sacrificial Regalia",
        ilvl=80,
        unique_lines=["+10% to all Elemental Resistances per Socket filled"],
        augments=["Greater Body Rune"] * 4,
        quality=20,
    )
    agg_m = im.aggregate_loadout([ring1, morior], weapon_set=1, lead_me_through_grace=True)
    assert agg_m.global_stats["fire_res"] >= 49.0

    # Lead me through Grace strips equipment Spirit
    agg_lmg = im.aggregate_loadout([ring1, kalandra, body_atziri], weapon_set=1, lead_me_through_grace=True)
    assert agg_lmg.equipment_spirit == 0.0
    assert agg_lmg.stripped_equipment_spirit == pytest.approx(20.0)


def test_gem_meta_derived_fields_and_get_gem_meta_fast_path() -> None:
    cat = gm.load_all_gem_meta()
    assert len(cat) > 300
    for name, meta in cat.items():
        assert meta.norm_name == _ref_norm_key(meta.name)
        assert meta.lower_skill_types == frozenset(t.strip().lower() for t in meta.skill_types)
        # Verify fast path when passing `meta=cat`
        if name.isascii():
            assert gm.get_gem_meta(name.upper(), meta=cat) is meta
    # Diacritic lookup via cached index
    with pytest.raises(KeyError):
        gm.get_gem_meta("Definitely Not A Real Gem 12345", meta=cat)


def test_is_support_compatible_with_host_full_cartesian_product() -> None:
    cat = gm.load_all_gem_meta()
    actives = [m for m in cat.values() if not m.is_support]
    supports = [m for m in cat.values() if m.is_support]
    assert actives and supports

    # Check every active x support pair with default args AND with added skill types
    for host in actives:
        explicit_base = frozenset(t.strip().lower() for t in host.skill_types)
        expanded = frozenset(explicit_base | {"duration", "canganglory"})
        for sup in supports:
            # Default (uses gm.lower_skill_types & sm.norm_name & single-eval path)
            r_fast = gm.is_support_compatible_with_host(host, sup)
            r_explicit = gm.is_support_compatible_with_host(
                host,
                sup,
                base_host_types=explicit_base,
                effective_host_types=set(explicit_base),
            )
            assert r_fast == r_explicit, (host.name, sup.name, r_fast, r_explicit)

            # With added skill types (tests len(eff_types) > len(base_types) branch)
            r_added = gm.is_support_compatible_with_host(
                host,
                sup,
                base_host_types=explicit_base,
                effective_host_types=expanded,
            )
            assert isinstance(r_added[0], bool)


def test_datamined_legal_supports_parity_and_fresh_list() -> None:
    cat = gm.load_all_gem_meta()
    sample_skills = [m.name for m in cat.values() if not m.is_support and m.supported_by][:5]
    assert sample_skills

    for sk in sample_skills:
        p1 = sks.datamined_legal_supports(sk, char_lv=95, max_support_tier=5, allow_lineage=True)
        # Mutating returned list must not affect cached state
        p1_copy = list(p1)
        p1.append("__MUTATION_TEST__")
        p2 = sks.datamined_legal_supports(sk, char_lv=95, max_support_tier=5, allow_lineage=True)
        assert p2 == p1_copy

        # With tier gate, forbidden supports, and other_skills_supports
        p_mid = sks.datamined_legal_supports(sk, char_lv=85, max_support_tier=3, allow_lineage=True, tier="mid")
        assert set(p_mid).issubset(set(p2))

        if p2:
            forb = [p2[0]]
            p_forb = sks.datamined_legal_supports(
                sk, char_lv=95, max_support_tier=5, allow_lineage=True, forbidden_supports=forb
            )
            assert p2[0] not in p_forb

        # With candidate_pool
        sub_pool = p2[:10]
        p_sub = sks.datamined_legal_supports(
            sk, char_lv=95, max_support_tier=5, allow_lineage=True, candidate_pool=sub_pool
        )
        assert set(p_sub).issubset(set(sub_pool))


def test_validators_and_roll_policy_parity() -> None:
    # get_augment_socket_caps
    assert val.get_augment_socket_caps("Body Armours") == (2, 3, 4)
    assert val.get_augment_socket_caps("Two Hand Swords") == (2, 3, 4)
    assert val.get_augment_socket_caps("Daggers") == (1, 2, 3)
    assert val.get_augment_socket_caps("Rings") == (0, 0, 0)
    assert val.get_augment_socket_caps("Body Armours", explicit_socket_override=6) == (6, 6, 6)
    assert val.get_augment_socket_caps("Helmets", explicit_socket_override=2) == (2, 3, 3)
    assert val.get_augment_socket_caps("Daggers", explicit_socket_override=2) == (2, 3, 3)

    # is_obtainable_lineage_support cached default dir
    assert val.is_obtainable_lineage_support("Brutus' Brain") is False
    assert val.is_obtainable_lineage_support("Catha's Brilliance") is False
    assert val.is_obtainable_lineage_support("Atalui's Bloodletting") is True

    # validate_limited_augments
    reg = {"test rune": val.AugmentLimitEntry("Test Rune", limit=1)}
    items = [
        val.ItemAugmentSpec(
            slot="Weapon1", augments=("Test Rune (Weapon)",), item_class="Daggers", weapon_sets=frozenset({1})
        ),
        val.ItemAugmentSpec(
            slot="BodyArmour1", augments=("Test Rune",), item_class="Body Armours", weapon_sets=frozenset({1, 2})
        ),
    ]
    errs = val.validate_limited_augments(items, weapon_sets=(1, 2), limited_registry=reg)
    assert len(errs) == 1
    assert "Weapon Set 1" in errs[0]

    # count_rare_explicit_attr_points
    s, d, i, tot = rp.count_rare_explicit_attr_points(
        ["+15 to Strength", "+10 to all Attributes", "+12 to Dexterity and Intelligence\n+50 to maximum Life"]
    )
    assert (s, d, i, tot) == (25, 22, 22, 69)

    # validate_rare_item_policy forbidden pre-check preserves multi-tag order
    policy_errs = rp.validate_rare_item_policy(
        "early",
        slot="Helm1",
        item_name="Test Helm",
        explicit_lines=["+30% to Fire Resistance\n+50 to maximum Life"],
        affix_tiers=[3, 3],
        affix_mod_count=2,
        stage_num=7,
    )
    assert any("forbidden build-specific rare mod (resistance)" in e for e in policy_errs)

    # validate_unique_variant_policy
    uv_errs = rp.validate_unique_variant_policy(
        "late",
        name="Test Unique",
        price_div=5.0,
        combo_synergy_count=3,
        roll_positions=(0.5, 0.9),
    )
    assert any("3-mod combo is chase-only" in e for e in uv_errs)
    assert any("exceeds late cap" in e for e in uv_errs)
