"""Regression tests for wave-3 export.py & audit.py fixes (v14)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import audit, sim
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified.specs import StageSpec


def _mk_stage(
    *,
    name: str = "Late",
    tier: str = "late",
    stage_num: int = 9,
    budget_cap_div: float | None = None,
    require_ele_res_cap: bool = False,
) -> StageSpec:
    return StageSpec(
        stage_num=stage_num,
        name=name,
        tier=tier,
        char_lv=85,
        passive_budget=100,
        asc_pts=6,
        ilvl_cap=82,
        max_support_tier=3,
        allow_lineage=True,
        max_links=5,
        budget_cap_div=budget_cap_div,
        require_ele_res_cap=require_ele_res_cap,
        min_pob_ehp=0.0,
        max_respec_from_prev=0,
    )


def _mk_item(
    slot: str,
    name: str,
    base_name: str,
    *,
    rarity: str = "Unique",
    augments: tuple[str, ...] = (),
    unique_lines: tuple[str, ...] = (),
    computed_global: dict[str, float] | None = None,
    ilvl: int = 75,
    corrupted: bool = False,
    notes: str = "",
) -> im.LiteralItem:
    return im.LiteralItem(
        slot=slot,
        rarity=rarity,
        name=name,
        base_name=base_name,
        ilvl=ilvl,
        quality=0,
        affixes=(),
        unique_lines=unique_lines,
        augments=augments,
        computed_local={},
        computed_global=dict(computed_global or {}),
        req_lv=60,
        corrupted=corrupted,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# export.py tests
# ---------------------------------------------------------------------------


def test_multiline_augment_prefixes_every_line_with_crafted() -> None:
    helm = _mk_item(
        "Helm1",
        "Test Helm",
        "Iron Crown",
        rarity="Rare",
        augments=("Legacy of Erian's Cobble (Helmet)",),
        computed_global={"socket_count": 1.0},
    )
    rendered = exp.format_unified_pob_item(helm)
    aug_def = im._resolve_augment("Legacy of Erian's Cobble (Helmet)")
    assert aug_def is not None
    expected_lines = [ln.strip() for ln in aug_def.text.splitlines() if ln.strip()]
    assert len(expected_lines) > 1
    rendered_lines = rendered.splitlines()
    for ln in expected_lines:
        assert f"{{crafted}}{ln}" in rendered_lines


def test_format_unified_pob_item_uses_computed_global_socket_count() -> None:
    morior = _mk_item(
        "BodyArmour1",
        "Morior Invictus",
        "Grand Regalia",
        augments=(),
        computed_global={"socket_count": 4.0},
    )
    rendered = exp.format_unified_pob_item(morior)
    assert "Sockets: S S S S" in rendered


def test_loc_via_mod_templates_no_plus_minus_and_handles_ranges() -> None:
    neg = exp._loc_via_mod_templates("-10 to all attributes")
    assert neg is None or "+-" not in neg

    rng = exp._loc_via_mod_templates("(10-20) to all attributes")
    assert rng is None or ("(10-20)" in rng and "+-" not in rng)

    # Also verify a real range-bearing line maps 1-to-1 when a matching template exists
    pos_rng = exp._loc_via_mod_templates("+(10-20) to all attributes")
    assert pos_rng is not None
    assert "(10-20)" in pos_rng
    assert "+-" not in pos_rng


def test_compute_equip_item_rarity_fallback_mechanics() -> None:
    # Kalandra's Touch mirrors Ring1 rarity; Ingenuity scales both rings' rarity;
    # metadata keys starting with "_" must be ignored; Morior Invictus per-socket rarity;
    # WS1 vs WS2 returns min(ws1, ws2).
    items = {
        "Ring1": _mk_item("Ring1", "Gold Ring", "Gold Ring", rarity="Rare", computed_global={"item_rarity": 20.0}),
        "Ring2": _mk_item(
            "Ring2",
            "Kalandra's Touch",
            "Ring",
            computed_global={"item_rarity": 0.0, "_unique_price_div": 50.0},
        ),
        "Belt1": _mk_item(
            "Belt1",
            "Ingenuity",
            "Utility Belt",
            computed_global={"ingenuity_ring_eff_pct": 50.0, "_unique_price_div": 10.0},
        ),
        "BodyArmour1": _mk_item(
            "BodyArmour1",
            "Morior Invictus",
            "Grand Regalia",
            augments=("Iron Rune", "Iron Rune"),
            computed_global={"item_rarity_per_socket": 10.0, "socket_count": 2.0},
        ),
        "Weapon1": _mk_item("Weapon1", "W1", "Vile Sword", rarity="Rare", computed_global={"item_rarity": 15.0}),
        "Weapon2": _mk_item("Weapon2", "W2", "Vile Sword", rarity="Rare", computed_global={"item_rarity": 5.0}),
    }
    st = SimpleNamespace(items=items)
    sim_res = SimpleNamespace(equip_item_rarity_pct=None)
    # WS1: Ring1(20) + Kalandra mirror(20) + Ingenuity 50% of Ring1(10) + Morior(2*10=20) + W1(15) = 85
    # WS2: same minus 10 from W2(5) = 75 -> min(85, 75) = 75
    assert exp._compute_equip_item_rarity(st, sim_res) == pytest.approx(75.0)

    # Gravebind locks rarity to 20.0; The Wanderer locks rarity to 0.0.
    items_cap = dict(items)
    items_cap["Gloves1"] = _mk_item("Gloves1", "Gravebind", "Rope Cuffs")
    assert exp._compute_equip_item_rarity(SimpleNamespace(items=items_cap), sim_res) == pytest.approx(20.0)
    items_zero = dict(items)
    items_zero["BodyArmour1"] = _mk_item("BodyArmour1", "The Wanderer", "Leather Vest")
    assert exp._compute_equip_item_rarity(SimpleNamespace(items=items_zero), sim_res) == pytest.approx(0.0)


def test_hidden_datamine_lines_filtered_from_export_and_loc_mod_line() -> None:
    item = _mk_item(
        "Weapon1",
        "Test Unique",
        "Broadhead Quiver",
        unique_lines=(
            "+10 to Dexterity",
            "Some stat (Hidden)",
            "Replace damage hit effect index 3",
            "local weapon implicit hidden 1",
            "local jewel effect base radius 12",
            "local level requirement override 40",
        ),
    )
    rendered = exp.format_unified_pob_item(item)
    assert "+10 to Dexterity" in rendered
    assert "(Hidden)" not in rendered
    assert "replace damage hit effect index" not in rendered.lower()
    assert "local weapon implicit hidden" not in rendered.lower()
    assert "local jewel effect base radius" not in rendered.lower()
    assert "local level requirement override" not in rendered.lower()

    assert exp._loc_mod_line("Some stat (Hidden)", "zh_TW") == ""
    assert exp._loc_mod_line("Replace damage hit effect index 3", "en_US") == ""


def test_grants_skill_zh_tw_lookup_covers_v13bug20_skills() -> None:
    for skill in (
        "Herald of the Royal Queen",
        "Batwing Brume",
        "Flamewalker",
        "Arctic Tomb",
        "Mountain's Wake",
        "Valako's Charge",
        "Self Sacrifice",
        "Perfect Draw",
        "Infernal Step",
        "Power Leylines",
        "The Stars Answer",
        "Feasting Blade",
        "Purity of Fire",
        "Sand Blink",
        "Cast on Block",
        "Blessing of Lunaris",
    ):
        translated = exp._loc_mod_line(f"Grants Skill: Level 18 {skill}", "zh_TW")
        assert translated.startswith("賦予技能：等級 18 ")
        assert skill not in translated, f"Expected zh_TW translation for granted skill {skill!r}"


# ---------------------------------------------------------------------------
# audit.py tests
# ---------------------------------------------------------------------------


def _find_bases_by_class(target_class: str) -> str:
    for bname, bdef in cat.all_base_items().items():
        if bdef.item_class == target_class:
            return bname
    raise AssertionError(f"No base found for item_class={target_class!r}")


def _mk_stub_sim() -> SimpleNamespace:
    dsum = SimpleNamespace(net_fire_res_pct=75.0, net_cold_res_pct=75.0, net_light_res_pct=75.0)
    wst = SimpleNamespace(
        strength=100,
        dexterity=100,
        intelligence=100,
        chaos_inoculation=False,
        life_regen_s=10.0,
        life_leech_pct=0.0,
        ghost_dance_es_regen_s=0.0,
    )
    phase = SimpleNamespace(self_drain_ok=True)
    return SimpleNamespace(
        legal=True,
        violations=[],
        ws1_stats=wst,
        ws2_stats=wst,
        ws3_stats=None,
        defense_ws1=dsum,
        defense_ws2=dsum,
        expedition=phase,
        boss=phase,
        clear=phase,
        equip_item_rarity_pct=50.0,
        objective=1.0,
    )


def _mk_stub_sr(
    items: dict[str, im.LiteralItem], skills: tuple[sim.EquippedSkill, ...] = (), *, stage: StageSpec | None = None
) -> SimpleNamespace:
    stg = stage or _mk_stage()
    spec = SimpleNamespace(class_name="Warrior", tree_root="47175", allowed_ascendancies=())
    st = SimpleNamespace(
        stage=stg,
        spec=spec,
        items=items,
        skills=skills,
        jewels={},
        shared_nodes=frozenset(),
        ws1_nodes=frozenset(),
        ws2_nodes=frozenset(),
        ws3_nodes=frozenset(),
        disconnected_nodes=frozenset(),
        asc_nodes=frozenset(),
        asc_choices={},
        ascendancy_id="",
    )
    return SimpleNamespace(state=st)


def test_audit_flags_2h_plus_shield_critical_and_allows_bow_plus_quiver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit.opt, "_calc_required_attrs", lambda _st: (0, 0, 0))
    monkeypatch.setattr(audit.opt, "dead_archetype_node_ids", lambda *a, **k: set())
    two_h_sword = _find_bases_by_class("Two Hand Swords")
    shield = _find_bases_by_class("Shields")
    bow = _find_bases_by_class("Bows")
    quiver = _find_bases_by_class("Quivers")

    bad_items = {
        "Weapon1": _mk_item("Weapon1", "Big Sword", two_h_sword, rarity="Unique"),
        "Offhand1": _mk_item("Offhand1", "Tower", shield, rarity="Unique"),
    }
    findings_bad: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(_mk_stub_sr(bad_items), _mk_stub_sim(), findings_bad)  # type: ignore[arg-type]
    assert any(f.code == "TWO_HAND_WITH_OFFHAND" and f.severity == "CRITICAL" for f in findings_bad)

    good_items = {
        "Weapon1": _mk_item("Weapon1", "Longbow", bow, rarity="Unique"),
        "Offhand1": _mk_item("Offhand1", "Quiver", quiver, rarity="Unique"),
    }
    findings_good: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(_mk_stub_sr(good_items), _mk_stub_sim(), findings_good)  # type: ignore[arg-type]
    assert not any(f.code in ("TWO_HAND_WITH_OFFHAND", "TWO_HAND_IN_OFFHAND") for f in findings_good)


def test_audit_emits_ue_violations_even_when_budget_cap_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from sebbuild_poe2.unified import uniques_engine as ue_mod

    monkeypatch.setattr(
        ue_mod,
        "estimate_build_unique_cost_div",
        lambda items, stage: (123.0, ["Per-slot cap exceeded on Ring1"]),
    )
    items = {"Ring1": _mk_item("Ring1", "Expensive Ring", "Gold Ring", rarity="Unique")}
    stg = _mk_stage(budget_cap_div=None)
    st = _mk_stub_sr(items, stage=stg).state
    findings: list[audit.AuditFinding] = []
    audit._audit_unique_budget_and_variant_policy(st, stg, stg.name, findings)
    assert any(f.severity == "HIGH" and "Per-slot cap exceeded on Ring1" in f.message for f in findings)


def test_audit_flags_duplicate_limit1_augment_atziri_and_empty_innate_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit.opt, "_calc_required_attrs", lambda _st: (0, 0, 0))
    monkeypatch.setattr(audit.opt, "dead_archetype_node_ids", lambda *a, **k: set())
    items = {
        "Helm1": _mk_item("Helm1", "Helm", "Iron Crown", rarity="Unique", augments=("Rabbit Idol",)),
        "Gloves1": _mk_item("Gloves1", "Gloves", "Vaal Gauntlets", rarity="Unique", augments=("Rabbit Idol",)),
        "BodyArmour1": _mk_item(
            "BodyArmour1",
            "Atziri's Splendour",
            "Sacrificial Regalia",
            rarity="Unique",
            augments=("Iron Rune (Armour)",),
            computed_global={"socket_count": 6.0},
        ),
        "Belt1": _mk_item(
            "Belt1",
            "Morior Invictus",
            "Grand Regalia",
            rarity="Unique",
            augments=(),
            computed_global={"socket_count": 4.0},
        ),
    }
    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_1_legality(_mk_stub_sr(items), _mk_stub_sim(), findings)  # type: ignore[arg-type]

    assert any(f.code == "DUPLICATE_LIMITED_AUGMENT" and f.severity == "HIGH" for f in findings)
    assert any(f.code == "ATZIRI_NON_SOULCORE_AUGMENT" and f.severity == "HIGH" for f in findings)
    assert any(
        f.code == "EMPTY_RUNE_SOCKETS" and f.severity == "HIGH" and "Morior Invictus" in f.message for f in findings
    )


def test_audit_lineage_diacritic_min_tier_and_gem_family(monkeypatch: pytest.MonkeyPatch) -> None:
    # Diacritic-safe duplicate check on Mórrigan's Insight vs ASCII Morrigans/Morrigan's Insight
    skills_dup = (
        sim.EquippedSkill(name="SkillA", role="boss", supports=("Mórrigan's Insight",), weapon_sets=(2,)),
        sim.EquippedSkill(name="SkillB", role="clear", supports=("Morrigan's Insight",), weapon_sets=(1,)),
    )
    st_dup = _mk_stub_sr({}, skills=skills_dup, stage=_mk_stage(name="Late", tier="late")).state
    findings_dup: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_dup, "Late", findings_dup, stage=st_dup.stage)
    assert any(f.code == "DUPLICATE_LIMIT1_LINEAGE" and f.severity == "CRITICAL" for f in findings_dup)
    # Mórrigan's Insight has min_tier="chase", so "late" must trigger LINEAGE_TIER_VIOLATION
    assert any(f.code == "LINEAGE_TIER_VIOLATION" and f.severity == "CRITICAL" for f in findings_dup)

    # gem_family conflict across two different skills
    orig_get = cat.get_support_effect

    def _fake_get_support_effect(name: str):
        if name in ("FakeBreachA", "FakeBreachB"):
            return SimpleNamespace(
                name=name,
                is_lineage=True,
                min_tier="late",
                gem_family=("BreachLineage",),
            )
        return orig_get(name)

    # gem_family conflict scoped per-skill per Priority-1 datamine ("within one Skill"):
    # two different skills do NOT conflict; same skill DOES conflict.
    monkeypatch.setattr(cat, "get_support_effect", _fake_get_support_effect)
    skills_fam_diff = (
        sim.EquippedSkill(name="SkillA", role="boss", supports=("FakeBreachA",), weapon_sets=(2,)),
        sim.EquippedSkill(name="SkillB", role="clear", supports=("FakeBreachB",), weapon_sets=(1,)),
    )
    st_fam_diff = _mk_stub_sr({}, skills=skills_fam_diff, stage=_mk_stage(name="Chase", tier="chase")).state
    findings_fam_diff: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_fam_diff, "Chase", findings_fam_diff, stage=st_fam_diff.stage)
    assert not any(f.code == "LINEAGE_FAMILY_CONFLICT" for f in findings_fam_diff)

    skills_fam_same = (
        sim.EquippedSkill(name="SkillA", role="boss", supports=("FakeBreachA", "FakeBreachB"), weapon_sets=(2,)),
    )
    st_fam_same = _mk_stub_sr({}, skills=skills_fam_same, stage=_mk_stage(name="Chase", tier="chase")).state
    findings_fam_same: list[audit.AuditFinding] = []
    audit._audit_lineage_supports(st_fam_same, "Chase", findings_fam_same, stage=st_fam_same.stage)
    assert any(f.code == "LINEAGE_FAMILY_CONFLICT" and f.severity == "CRITICAL" for f in findings_fam_same)
