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

EXCLUDED_FAIL_CLOSED_UNIQUES = {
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
    assert len(desecrated) == 352
    assert sum(1 for m in desecrated if m["affix"] == "Prefix") == 161
    assert sum(1 for m in desecrated if m["affix"] == "Suffix") == 191

    desecrated_jewels = data["desecrated_jewel_mods"]
    assert len(desecrated_jewels) == 91

    corrupted = data["corrupted_implicits"]
    assert len(corrupted) == 127
    c_types = Counter(m["type"] for m in corrupted)
    assert c_types["Corrupted"] == 119
    assert c_types["SpecialCorrupted"] == 8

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

    charms = data["charm_mods"]
    assert len(charms) == 51
    assert sum(1 for m in charms if m["type"] == "Prefix") == 27
    assert sum(1 for m in charms if m["type"] == "Suffix") == 24

    jewels = data["jewel_mods"]
    assert len(jewels) == 398
    assert sum(1 for m in jewels if m["type"] == "Prefix") == 175
    assert sum(1 for m in jewels if m["type"] == "Suffix") == 223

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

    # Zero overlap with the 7 excluded fail-closed uniques
    overlap = set(uniques.keys()) & EXCLUDED_FAIL_CLOSED_UNIQUES
    assert not overlap, f"Excluded fail-closed uniques leaked: {sorted(overlap)}"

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
