"""Schema and invariant tests for Wave 16a compiled PoE2 1.0+ data files."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "poe2db_1.0"
SPECIAL_MODS_PATH = DATA_DIR / "special_mods_1.0.json"
UNIQUE_PRIMS_PATH = DATA_DIR / "unique_primitives_1.0.json"
UNIQUES_10_PATH = DATA_DIR / "uniques_1.0.json"

DNT_RE = re.compile(r"\b(DNT|UNUSED)\b|\[DNT\]|\[UNUSED\]", re.IGNORECASE)

EXPECTED_CANONICAL_PRIMITIVES = [
    "stat_per_stat",
    "stat_conversion_pool",
    "stat_modifier_applies_to",
    "damage_conversion_global",
    "extra_damage_as",
    "damage_taken_as",
    "flat_damage_added",
    "res_override_or_cap",
    "defence_mechanic_override",
    "ailment_interaction",
    "crit_override",
    "skill_cost_and_spirit",
    "leech_and_recoup",
    "keystone_grant",
    "presence_or_enemy_debuff",
    "conditional_state_override",
    "socket_or_equipment_override",
    "weapon_local_override",
    "flask_or_charm_mechanic",
    "rage_or_charge_mechanic",
    "damage_luck_roll",
    "self_damage_or_downside",
]

FORMERLY_EXCLUDED_DOWNSIDE_UNIQUES = {
    "Arvil's Wheel",
    "Aurseize",
    "Coat of Red",
    "Doedre's Tenure",
    "Enfolding Dawn",
    "Gloamgown",
    "Olroth's Resolve",
}


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def test_special_mods_counts_and_schema() -> None:
    data = _load_json(SPECIAL_MODS_PATH)
    assert data["schema_version"] == 1

    desecrated = data["desecrated_mods"]
    assert len(desecrated) == 297
    assert sum(1 for m in desecrated if m["affix"] == "Prefix") == 126
    assert sum(1 for m in desecrated if m["affix"] == "Suffix") == 171
    assert all(isinstance(m["spawnable"], bool) for m in desecrated)

    desecrated_jewels = data["desecrated_jewel_mods"]
    assert len(desecrated_jewels) == 146
    dj_cats = Counter(m.get("category") for m in desecrated_jewels)
    assert dj_cats["watcher_abyss"] == 11
    assert dj_cats["radius_abyss_jewel"] == 12
    assert dj_cats["normal_abyss_jewel"] == 32
    assert all(m.get("node_type") == 2 for m in desecrated_jewels if m.get("category") == "radius_abyss_jewel")
    assert all(isinstance(m["spawnable"], bool) for m in desecrated_jewels)

    corrupted = data["corrupted_implicits"]
    assert len(corrupted) == 127
    c_types = Counter(m["type"] for m in corrupted)
    assert c_types["Corrupted"] == 119
    assert c_types["SpecialCorrupted"] == 8
    assert all(isinstance(m["spawnable"], bool) for m in corrupted)

    upgraded_corrupted = data["upgraded_corrupted_implicits"]
    assert len(upgraded_corrupted) == 111
    assert all(isinstance(m["spawnable"], bool) for m in upgraded_corrupted)

    essences = data["essences"]
    assert len(essences) == 82
    e_tiers = Counter(e["tier_class"] for e in essences)
    assert dict(e_tiers) == {
        "Lesser": 19,
        "Regular": 19,
        "Greater": 19,
        "Perfect": 19,
        "Corrupted": 6,
    }

    flasks = data["flask_mods"]
    assert len(flasks) == 78
    assert sum(1 for m in flasks if m["type"] == "Prefix") == 43
    assert sum(1 for m in flasks if m["type"] == "Suffix") == 35
    assert all(isinstance(m["spawnable"], bool) for m in flasks)

    charms = data["charm_mods"]
    assert len(charms) == 51
    assert sum(1 for m in charms if m["type"] == "Prefix") == 27
    assert sum(1 for m in charms if m["type"] == "Suffix") == 24
    assert all(isinstance(m["spawnable"], bool) for m in charms)

    jewels = data["jewel_mods"]
    assert len(jewels) == 398
    assert sum(1 for m in jewels if m["type"] == "Prefix") == 175
    assert sum(1 for m in jewels if m["type"] == "Suffix") == 223
    for m in jewels:
        assert isinstance(m["is_radius_jewel"], bool)
        assert m["node_type"] is None or isinstance(m["node_type"], int)
        assert isinstance(m["spawnable"], bool)
        assert isinstance(m["tags"], list)

    rules = data["rules"]
    assert "desecrated" in rules["line_flags"]
    assert "Sanctified" in rules["footer_flags"]
    assert "Corrupted" in rules["footer_flags"]
    assert rules["affix_caps"]["rare_gear"] == 6
    assert rules["affix_caps"]["rare_jewel_normal"] == 4
    assert rules["affix_caps"]["rare_jewel_corrupted_abyss"] == 6
    assert rules["affix_caps"]["max_desecrated_per_item"] == 1
    assert rules["quality_rules"]["charms_have_quality"] is False
    assert set(rules["corruptibility"]["non_corruptible_classes"]) == {
        "Flask",
        "Charm",
        "Transcendent Limb",
    }


def test_special_mods_no_dnt_or_unused() -> None:
    data = _load_json(SPECIAL_MODS_PATH)
    for pool in (
        "desecrated_mods",
        "desecrated_jewel_mods",
        "corrupted_implicits",
        "upgraded_corrupted_implicits",
        "essences",
        "flask_mods",
        "charm_mods",
        "jewel_mods",
    ):
        for entry in data[pool]:
            text = " ".join(
                [
                    entry.get("id", ""),
                    entry.get("name", ""),
                    entry.get("group", ""),
                    *entry.get("lines", []),
                ]
            )
            assert not DNT_RE.search(text), f"DNT/UNUSED entry leaked in {pool}: {entry.get('id')}"


def test_unique_primitives_contract_and_fail_closed() -> None:
    data = _load_json(UNIQUE_PRIMS_PATH)
    uniques_10 = _load_json(UNIQUES_10_PATH)["uniques"]

    assert set(data.keys()) == {"schema_version", "canonical_primitives", "uniques"}
    assert data["schema_version"] == 1
    assert data["canonical_primitives"] == EXPECTED_CANONICAL_PRIMITIVES
    assert len(data["canonical_primitives"]) == 22

    canonical_set = set(EXPECTED_CANONICAL_PRIMITIVES)
    uniques = data["uniques"]
    assert len(uniques) >= 240

    # All 7 formerly excluded downside uniques are now modeled WITH explicit downside primitives & downside_lines.
    for ds_name in sorted(FORMERLY_EXCLUDED_DOWNSIDE_UNIQUES):
        assert ds_name in uniques, f"Formerly excluded downside unique missing: {ds_name}"
        rec = uniques[ds_name]
        assert rec["generic_lines_ok"] is True, f"{ds_name} must have generic_lines_ok=True"
        assert rec["downside_lines"], f"{ds_name} must declare explicit downside_lines"
        assert any(p["downside"] for p in rec["primitives"]), f"{ds_name} must carry a downside=True primitive"

    required_entry_keys = {
        "slot",
        "primitives",
        "downside_lines",
        "generic_lines_ok",
        "roll_sensitivity",
        "source_evidence",
    }
    downsides_count = 0
    for name, rec in uniques.items():
        assert name in uniques_10, f"Unique missing from uniques_1.0.json: {name}"
        assert set(rec.keys()) == required_entry_keys, f"Bad keys on {name}: {set(rec.keys())}"
        assert isinstance(rec["slot"], str) and rec["slot"]
        assert isinstance(rec["primitives"], list) and rec["primitives"]
        assert isinstance(rec["downside_lines"], list)
        assert isinstance(rec["generic_lines_ok"], bool)
        assert isinstance(rec["roll_sensitivity"], str)
        assert isinstance(rec["source_evidence"], str) and rec["source_evidence"]
        if rec["downside_lines"]:
            downsides_count += 1
        for prim in rec["primitives"]:
            assert set(prim.keys()) == {"type", "params", "downside"}
            assert prim["type"] in canonical_set, f"Invalid primitive type on {name}: {prim['type']}"
            assert isinstance(prim["params"], dict)
            assert isinstance(prim["downside"], bool)
            if prim["type"] == "conditional_state_override":
                cond = str(prim["params"].get("condition", "")).lower()
                if "on_kill" in cond:
                    assert prim["params"].get("uptime_boss") == 0.0
                    assert prim["params"].get("uptime_clear") == 1.0

    # Sanity checks on known downsides
    assert downsides_count >= 50
    assert any("-10%" in ln for ln in uniques["Adonia's Ego"]["downside_lines"])
    assert any("reduced Cold Damage" in ln for ln in uniques["Candlemaker"]["downside_lines"])
    assert any("Dexterity Requirement" in ln for ln in uniques["Shyaba"]["downside_lines"])

    # PR 4: formerly fail-closed uniques now modeled with explicit downsides preserved
    for fc_name in ("The Bringer of Rain", "Thief's Torment", "Doryani's Prototype", "Bramblejack"):
        assert fc_name in uniques and uniques[fc_name]["generic_lines_ok"] is True, (
            f"{fc_name} must be modeled with generic_lines_ok=True"
        )
        assert uniques[fc_name]["downside_lines"], f"{fc_name} must preserve its downside_lines"
        assert any(p["downside"] for p in uniques[fc_name]["primitives"]), f"{fc_name} must have downside=True prim"

    # Wave 18: 0 raw (lo—hi) range strings in primitive params
    range_re = re.compile(r"\(\s*-?\d+(?:\.\d+)?\s*[—–]\s*-?\d+(?:\.\d+)?\s*\)")

    def _assert_no_raw_ranges(obj: object, where: str) -> None:
        if isinstance(obj, str):
            assert not range_re.search(obj), f"Raw range string left in {where}: {obj!r}"
        elif isinstance(obj, dict):
            for k, v in obj.items():
                _assert_no_raw_ranges(v, f"{where}.{k}")
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                _assert_no_raw_ranges(v, f"{where}[{i}]")

    for name, rec in uniques.items():
        for i, prim in enumerate(rec["primitives"]):
            _assert_no_raw_ranges(prim["params"], f"{name}.primitives[{i}].params")
            if rec["generic_lines_ok"] and prim["type"] == "conditional_state_override":
                assert prim["params"].get("effects") != {}, (
                    f"Empty conditional_state_override effects on safe unique {name}"
                )
