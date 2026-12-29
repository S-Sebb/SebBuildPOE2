"""Regression checks for reconciled PoE2 1.0.1 single-source catalogs and support gating."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import support_families as sf
from sebbuild_poe2.core import support_search as ss
from sebbuild_poe2.unified import audit, sim
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import gear_synth as gs

REPO_ROOT = Path(__file__).resolve().parents[1]
POE2DB_DIR = REPO_ROOT / "data" / "poe2db_1.0"
PATCH_NOTES_101 = REPO_ROOT / "data" / "reference" / "patch_notes" / "Version_1.0.1.txt"


def test_patch_notes_101_include_hotfixes_1_to_6() -> None:
    text = PATCH_NOTES_101.read_text(encoding="utf-8")
    assert "1.0.1 Hotfix" in text
    for n in range(2, 7):
        assert f"1.0.1 Hotfix {n}" in text


def test_bases_10_reconciled_units_classes_reqs_and_elemental_weapons() -> None:
    bases = json.loads((POE2DB_DIR / "bases_1.0.json").read_text(encoding="utf-8"))["bases"]

    # Unit & shield-class parity wherever curated item_model.BASES overlaps bases_1.0.json.
    for name, curated in im.BASES.items():
        if name not in bases:
            continue
        rec = bases[name]
        assert rec["base_ms_pen"] == curated.base_ms_pen, (
            f"{name}: base_ms_pen {rec['base_ms_pen']} != {curated.base_ms_pen}"
        )
        assert rec["item_class"] == curated.item_class, (
            f"{name}: item_class {rec['item_class']!r} != {curated.item_class!r}"
        )

    # Newly added PoE2 1.0.1 equippable bases.
    for added in (
        "Enriched Bloodstone Amulet",
        "Enriched Crimson Amulet",
        "Runeforged Piercing Crossbow",
        "Runeforged Glass Shank",
    ):
        assert added in bases

    # Verified 1.0.1 high-tier body armour requirement reductions (JSON + runtime catalog + gear_synth).
    assert bases["Conqueror Plate"]["req_str"] == 116
    assert bases["Glorious Plate"]["req_str"] == 105
    assert bases["Corvus Mantle"]["req_str"] == 65
    assert bases["Heroic Armour"]["req_str"] == 58
    assert bases["Enriched Bloodstone Amulet"]["req_lv"] == 65
    assert bases["Enriched Crimson Amulet"]["req_lv"] == 65

    rt_cat = cat.all_base_items()
    rt_gs = gs._merged_bases_cached()
    for rt_map in (rt_cat, rt_gs):
        assert rt_map["Conqueror Plate"].req_str == 116
        assert rt_map["Runeforged Conqueror Plate"].req_str == 116
        assert rt_map["Glorious Plate"].req_str == 105
        assert rt_map["Exquisite Vest"].req_dex == 105
        rev = rt_map["Runeforged Exquisite Vest"]
        assert (rev.req_dex, rev.req_int, rev.base_evasion, rev.base_es) == (105, 0, 340.0, 0.0)
        assert (rt_map["Corvus Mantle"].req_str, rt_map["Corvus Mantle"].req_int) == (65, 65)
        assert (rt_map["Heroic Armour"].req_str, rt_map["Heroic Armour"].req_dex) == (58, 58)
        assert (rt_map["Reckoner Jacket"].req_dex, rt_map["Reckoner Jacket"].req_int) == (58, 58)
        assert rt_map["Enriched Bloodstone Amulet"].req_lv == 65
        assert rt_map["Enriched Crimson Amulet"].req_lv == 65

    # All 12 zero-phys weapon bases carry verified non-zero elemental or chaos base damage.
    elem_weapons = (
        ("Ember Greataxe", "fire_min", "fire_max", 53.0, 141.0),
        ("Icicle Flail", "cold_min", "cold_max", 24.0, 55.0),
        ("Runeforged Crescent Quarterstaff", "cold_min", "cold_max", 38.0, 79.5),
        ("Runeforged Crescent Quarterstaff", "lightning_min", "lightning_max", 38.0, 79.5),
        ("Runeforged Crude Bow", "chaos_min", "chaos_max", 42.0, 62.0),
        ("Runeforged Gothic Quarterstaff", "fire_min", "fire_max", 72.0, 120.0),
        ("Runeforged Morning Star", "fire_min", "fire_max", 98.0, 147.0),
        ("Runeforged Winged Spear", "lightning_min", "lightning_max", 0.0, 133.0),
        ("Runemastered Gothic Quarterstaff", "fire_min", "fire_max", 98.0, 163.0),
        ("Runemastered Long Quarterstaff", "cold_min", "cold_max", 37.0, 76.0),
        ("Runemastered Torment Club", "cold_min", "cold_max", 44.0, 209.0),
        ("Runemastered Vampiric Longsword", "cold_min", "cold_max", 91.0, 152.0),
        ("Runeforged Glass Shank", "cold_min", "cold_max", 30.0, 56.0),
    )
    for name, k_min, k_max, lo, hi in elem_weapons:
        rec = bases[name]
        assert rec[k_min] == lo and rec[k_max] == hi, f"{name}: expected {k_min}={lo}, {k_max}={hi}"

    # Verify zh_TW localization covers new 1.0.1 bases and every base in bases_1.0.json.
    for bname in (
        "Enriched Crimson Amulet",
        "Runeforged Shortsword",
        "Runeforged Piercing Crossbow",
        "Runemastered Chieftain Cuirass",
    ):
        assert exp._loc_base(bname, "zh_TW") != bname
    for bname in bases:
        zh = exp._loc_base(bname, "zh_TW")
        assert not zh.isascii(), f"{bname}: zh_TW base stayed ASCII ({zh!r})"


def test_uniques_10_reconciled_101_fixes_and_jewel_metadata() -> None:
    uniques = json.loads((POE2DB_DIR / "uniques_1.0.json").read_text(encoding="utf-8"))["uniques"]
    assert len(uniques) == 501
    assert sum(1 for u in uniques.values() if u.get("classification") == "fail_closed_unmodeled") == 0
    assert all(not u.get("fail_closed_reasons") for u in uniques.values())

    # 1.0.0 VH card corrections.
    rp_lines = "\n".join(uniques["Rathpith Globe"]["explicit_lines"])
    assert "additional 7% of your maximum Life" in rp_lines
    assert "1% increased Spell Critical Hit Chance per 100 maximum Life" in rp_lines
    assert "7% increased Spell Damage per 100 maximum Life" in rp_lines

    # Priority-1 live poe2db.tw/us/Stone_of_Lazhwar GGPK stat: `mana % gained on block -10 — -10 Global`.
    sl_lines = "\n".join(uniques["Stone of Lazhwar"]["explicit_lines"])
    assert "Lose 10% of your maximum Mana when you Block" in sl_lines

    # Grand Spectrum Emerald/Sapphire swap fix.
    gs = uniques["Grand Spectrum"]
    assert gs["limited_to"] == 3
    gs_lines = gs["bespoke_spec"]["variant_explicit_lines"]
    assert "Maximum Life" in gs_lines["Ruby"]
    assert "Spirit" in gs_lines["Emerald"]
    assert "all Elemental Resistances" in gs_lines["Sapphire"]
    variant_ids = {v["variant_id"] for v in gs["tier_variants"]}
    assert variant_ids == {"ruby_life_2pct", "emerald_spirit_2pct", "sapphire_ele_res_6pct"}

    # Structured 1.0.1 metadata on unique jewels.
    psd = uniques["Pale Sovereign's Demand"]
    assert len(psd["affinities_ggpk"]) == 97
    assert (
        psd["affinities_ggpk"]["moderate monument affinity"]["bonuses"][2]
        == "6% increased Attack Speed while you have a Totem"
    )
    assert psd.get("patch_101_hotfix_rules")

    ht = uniques["Heroic Tragedy"]
    assert ht["base_radius"] == 1500
    assert ht["limited_to_group"] == "Historic"
    assert len(ht["leaders"]) == 3

    uh = uniques["Undying Hate"]
    assert uh["base_radius"] == 1500
    assert uh["limited_to_group"] == "Historic"
    assert len(uh["leaders"]) == 5
    assert len(uh["desecrated_modifiers"]) == 18

    assert len(uniques["Split Personality"]["starting_classes"]) == 6
    assert uniques["Voices"]["sinister_socket_variants"] == [2, 3, 4]
    assert uniques["The Adorned"]["roll_range_magic_pct"] == [13, 127]
    assert uniques["The Adorned"]["cultivated_roll_range_rare_pct"] == [3, 29]

    # 1.0.1 drop-enabled uniques and secondary variant metadata.
    for nm in ("Goldshaper", "Gatecrasher", "Zalatl's Ire"):
        assert uniques[nm]["drop_enabled_in_101"] is True
    for nm, expected_n in (
        ("The Fallen Formation", 3),
        ("The Auspex", 2),
        ("The Vertex", 2),
        ("Byrnabas", 2),
        ("Grip of Kulemak", 5),
        ("Caged Mammoth", 2),
    ):
        assert len(uniques[nm]["variant_cards"]) == expected_n


def test_supports_101_catalog_gem_meta_and_search_gating() -> None:
    supports_data = json.loads((POE2DB_DIR / "supports_1.0.1.json").read_text(encoding="utf-8"))["supports"]
    assert len(supports_data) == 662

    for s in supports_data:
        for line in s.get("explicits", []):
            assert "[DNT" not in line, f"{s['name']}: DNT leak {line!r}"
            assert not re.search(r"\[-?\d+(?:\.\d+)?\]", line), f"{s['name']}: raw stat leak {line!r}"

    ixchel = next(s for s in supports_data if s["name"] == "Ixchel's Torment")
    assert any("between 0% and 20%" in line for line in ixchel["explicits"])

    meta = gm.load_all_gem_meta()

    # Added missing GGPK families.
    for k in ("break endurance", "escalating totems", "ricochet iii", "runeforged blades"):
        assert k in sf.SUPPORT_GEM_FAMILIES

    # All 9 reservation multipliers survive merge onto GemMeta.
    expected_res_mults = {
        s["name"]: int(s["reservation_multiplier_pct"])
        for s in supports_data
        if s.get("reservation_multiplier_pct") is not None
    }
    assert len(expected_res_mults) == 9
    assert expected_res_mults["Dialla's Desire"] == 90
    assert expected_res_mults["Heightened Curse"] == 140
    assert expected_res_mults["Hulking Minions"] == 130
    for nm, val in expected_res_mults.items():
        assert meta[nm].reservation_multiplier_pct == val, f"{nm}: {meta[nm].reservation_multiplier_pct} != {val}"

    # 1.0.1 Toxic Residue works on real loaded Pestilent Volley and fails closed on Cyclone.
    assert gm.is_support_compatible_with_host(meta["Pestilent Volley"], meta["Toxic Residue"])[0] is True
    assert ss.legal_support_pool_for_skill("Pestilent Volley", ["Toxic Residue"]) == ["Toxic Residue"]
    assert gm.is_support_compatible_with_host(meta["Cyclone"], meta["Toxic Residue"])[0] is False
    assert ss.legal_support_pool_for_skill("Cyclone", ["Toxic Residue"]) == []

    # 1.0.1 Scattered Fragments carries all 7 PoE2DB hosts, matches Escape Shot, and fails closed on Cyclone.
    scat = meta["Scattered Fragments"]
    expected_sf_hosts = {
        "escape shot",
        "ice-tipped arrows",
        "shard of winter",
        "shred",
        "fragments of the past",
        "bloodmoon crystals",
        "freezing trap",
    }
    assert expected_sf_hosts.issubset(scat.support_supported_hosts)
    synthetic_escape_shot = gm.GemMeta(
        name="Escape Shot",
        metadata_id="Metadata/Items/Gems/SkillGemEscapeShot",
        all_metadata_ids=("Metadata/Items/Gems/SkillGemEscapeShot",),
        is_support=False,
        gem_class="Skill Gems",
        source_file="synthetic_test",
    )
    assert gm.is_support_compatible_with_host(synthetic_escape_shot, scat)[0] is True
    assert gm.is_support_compatible_with_host(meta["Cyclone"], scat)[0] is False
    assert ss.legal_support_pool_for_skill("Cyclone", ["Scattered Fragments"]) == []

    # All unobtainable supports are flagged and rejected by default in support_search.
    unobtainable = [s["name"] for s in supports_data if not s.get("obtainable_in_101", True)]
    assert len(unobtainable) >= 45
    for nm in unobtainable:
        assert meta[nm].obtainable_in_101 is False, f"{nm} should be unobtainable"
    for nm in (
        "Alignment I",
        "Alignment II",
        "Alignment III",
        "Ricochet III",
        "Infernal Legion III",
        "Overextend",
        "Shock Conduction II",
        "Pinpoint Critical",
        "Armour Break",
        "Armour Break II",
        "Armour Break III",
        "Barbs III",
        "Brutus' Brain",
        "Catha's Brilliance",
    ):
        assert meta[nm].obtainable_in_101 is False, f"{nm} must be unobtainable"
    assert (
        ss.legal_support_pool_for_skill(
            "Lightning Arrow", ["Alignment I", "Alignment II", "Alignment III", "Ricochet III"]
        )
        == []
    )
    assert ss.legal_support_pool_for_skill("Cyclone", unobtainable) == []
    assert ss._is_combo_legal("Cyclone", ("Armour Break III",)) is False
    assert ss._is_combo_legal("Cyclone", ("Barbs III",)) is False
    assert ss._is_combo_legal("Cyclone", ("Armour Break III",), allow_unobtainable=True) is True

    # Support search repairs/replaces unobtainable initial supports by default (Astra M3).
    def _eval_unob(sups: tuple[str, ...]) -> tuple[float, dict[str, object]]:
        if "Pinpoint Critical" in sups:
            return (999.0, {})
        if "Close Combat II" in sups:
            return (10.0, {})
        return (1.0, {})

    res_repaired = ss.optimize_skill_supports_2swap(
        "Cyclone",
        ("Pinpoint Critical",),
        ["Pinpoint Critical", "Close Combat II"],
        _eval_unob,
        max_sockets=1,
    )
    assert res_repaired.supports == ("Close Combat II",)
    assert res_repaired.converged is True

    # Locked unobtainable support raises ValueError instead of silently unlocking (Terra Round 3).
    with pytest.raises(ValueError, match="locked_supports contains unobtainable"):
        ss.optimize_skill_supports_2swap(
            "Cyclone",
            ("Pinpoint Critical",),
            [],
            lambda _sups: (1.0, {}),
            min_sockets=1,
            locked_supports=("Pinpoint Critical",),
        )

    # Unlocked unobtainable support below min_sockets with empty pool never reports converged=True (Terra Round 3).
    res_under_min = ss.optimize_skill_supports_2swap(
        "Cyclone",
        ("Pinpoint Critical",),
        [],
        lambda _sups: (1.0, {}),
        min_sockets=1,
    )
    assert res_under_min.supports == ()
    assert res_under_min.converged is False

    # Rejected stripped and original starts still search and adopt a valid replacement (Terra Round 3).
    def _eval_only_cc2(sups: tuple[str, ...]) -> tuple[float, dict[str, object]] | None:
        if sups == ("Close Combat II",):
            return (10.0, {})
        return None

    res_found = ss.optimize_skill_supports_2swap(
        "Cyclone",
        ("Pinpoint Critical",),
        ["Close Combat II"],
        _eval_only_cc2,
        max_sockets=1,
    )
    assert res_found.supports == ("Close Combat II",)
    assert res_found.converged is True

    # Below-min_sockets progression prefers reaching min_sockets over oscillating on 1-slot replacements (Terra Round 4).
    def _eval_min2(sups: tuple[str, ...]) -> tuple[float, dict[str, object]]:
        if len(sups) == 1:
            return (100.0, {})
        return (1.0, {})

    res_min2 = ss.optimize_skill_supports_2swap(
        "Cyclone",
        ("Pinpoint Critical",),
        ["Close Combat II", "Maim"],
        _eval_min2,
        min_sockets=2,
        max_sockets=2,
    )
    assert set(res_min2.supports) == {"Close Combat II", "Maim"}
    assert res_min2.score == 1.0
    assert res_min2.converged is True

    # Auditor flags unobtainable non-Lineage supports as CRITICAL (Opus M2).
    fake_st = type(
        "_FakeState",
        (),
        {"skills": (sim.EquippedSkill("Cyclone", ("Pinpoint Critical",), 20, 0, frozenset({1, 2}), "boss", True),)},
    )()
    audit_findings: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(fake_st, "Late", audit_findings)
    assert any(
        f.severity == "CRITICAL"
        and f.code == "UNOBTAINABLE_SUPPORT_101"
        and f.details.get("support") == "Pinpoint Critical"
        for f in audit_findings
    )

    # Flat Spirit reservation lives strictly in additional_reservation_spirit on ALL supports (Astra L4).
    for nm, gm_sup in meta.items():
        if gm_sup.is_support:
            assert gm_sup.reservation_spirit == 0, f"{nm}: reservation_spirit={gm_sup.reservation_spirit}"
    assert meta["Arbiter's Reach"].additional_reservation_spirit == 30
    assert meta["Her Declaration"].additional_reservation_spirit == 30
    assert meta["Seraph's Heart"].additional_reservation_spirit == 45
    assert meta["Tangmazu's Thurible"].additional_reservation_spirit == 30

    # Family exclusivity test uses two supports that are EACH individually legal on the same host.
    assert ss._is_support_legal_for_skill("Shadow Assault", "Close Combat I") is True
    assert ss._is_support_legal_for_skill("Shadow Assault", "Close Combat II") is True
    assert ss._is_combo_legal("Shadow Assault", ("Close Combat I", "Close Combat II")) is False
