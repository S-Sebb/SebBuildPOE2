"""Wave 21 Batch 1 tests: PoB2 combat probe, duck-typed jewel/WS3 export, zh_TW dict, and Original Sin audit guard."""

from __future__ import annotations

import copy
import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from sebbuild_poe2.core import ehp_gate, pob_ehp
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import audit, catalog, export, optimizer, sim, specs

_WT_ROOT = Path(__file__).resolve().parent.parent
_ZH_DICT_PATH = _WT_ROOT / "data" / "poe2db_1.0" / "zh_tw_dictionary_1.0.json"

_WAVE21_SKILLS = (
    "Eclipse",
    "Vulnerability",
    "Despair",
    "Elemental Weakness",
    "Assassin's Mark",
    "Eye of Winter",
    "Engage",
    "Blasphemy",
    "Cast on Critical",
    "Cast on Elemental Ailment",
)

_WAVE21_SUPPORTS = (
    "Ferocity",
    "Dismember I",
    "Dismember II",
    "Fist of War I",
    "Fist of War II",
    "Fist of War III",
    "Aftershock I",
    "Aftershock II",
    "Elemental Focus",
    "Pinpoint Critical",
    "Window of Opportunity I",
    "Window of Opportunity II",
    "Rising Tempest",
    "Culmination I",
    "Culmination II",
    "Bloodlust",
    "Deep Cuts I",
    "Deep Cuts II",
    "Armour Break I",
    "Armour Break II",
    "Armour Break III",
    "Armour Explosion",
    "Behead I",
    "Behead II",
    "Upheaval",
    "Charge Profusion II",
    "Biting Frost I",
    "Open Wound II",
)

_WAVE21_UNIQUES = (
    "The Fall of the Axe",
    "Alpha's Howl",
    "Bursting Decay",
    "Svalinn",
    "Chernobog's Pillar",
    "Agnar",
    "Sable Edge",
    "Makoto",
    "Sine Aequo",
    "Grand Spectrum",
    "The Adorned",
)


def _make_grand_spectrum(variant: str, socket_nid: str):
    if hasattr(je, "GrandSpectrumJewel"):
        return je.GrandSpectrumJewel(variant=variant, socket_nid=socket_nid)
    return _MockGrandSpectrumJewel(base_type=variant.title(), socket_nid=socket_nid)


def _make_the_adorned(effect_pct: float, socket_nid: str):
    if hasattr(je, "TheAdornedJewel"):
        return je.TheAdornedJewel(effect_pct=effect_pct, socket_nid=socket_nid)
    return _MockTheAdornedJewel(magic_effect_pct=effect_pct, socket_nid=socket_nid)


@dataclass(frozen=True)
class _MockGrandSpectrumJewel:
    base_type: str
    socket_nid: str
    family: str = "grand_spectrum"
    unique_limit: int = 3
    corrupt_implicit: je.CorruptImplicit | None = None


_MockGrandSpectrumJewel.__name__ = "GrandSpectrumJewel"
_MockGrandSpectrumJewel.__qualname__ = "GrandSpectrumJewel"


@dataclass(frozen=True)
class _MockTheAdornedJewel:
    magic_effect_pct: float
    socket_nid: str
    family: str = "the_adorned"
    unique_limit: int = 1
    rare_effect_pct: float = 0.0
    corrupt_implicit: je.CorruptImplicit | None = None


_MockTheAdornedJewel.__name__ = "TheAdornedJewel"
_MockTheAdornedJewel.__qualname__ = "TheAdornedJewel"


def _make_monk_late_state(*, locale: specs.ExportLocale = "en") -> sim.BuildState:
    spec = (
        specs.MONK_DAGGER_SPEC
        if locale == "en"
        else specs.BuildSpec(
            build_id=specs.MONK_DAGGER_SPEC.build_id,
            display_name=specs.MONK_DAGGER_SPEC.display_name,
            class_name=specs.MONK_DAGGER_SPEC.class_name,
            tree_root=specs.MONK_DAGGER_SPEC.tree_root,
            allowed_ascendancies=specs.MONK_DAGGER_SPEC.allowed_ascendancies,
            archetype=specs.MONK_DAGGER_SPEC.archetype,
            locale="zh_TW",
            results_path=specs.MONK_DAGGER_SPEC.results_path,
            build_dir=specs.MONK_DAGGER_SPEC.build_dir,
            stages=specs.MONK_DAGGER_SPEC.stages,
        )
    )
    stage = spec.stage("Late")
    st, graph, _, _ = optimizer._make_seed_state(spec, stage, None, optimizer.OptimizerConfig.fast())
    geom = je.get_default_geometry()
    # Collect the first 2 jewel sockets reachable from tree_root via non-ascendancy edges
    sockets: list[str] = []
    paths_to_sockets: dict[str, list[str]] = {}
    parent: dict[str, str | None] = {spec.tree_root: None}
    bfs_queue = [spec.tree_root]
    while bfs_queue and len(sockets) < 2:
        cur = bfs_queue.pop(0)
        if cur in geom.regular_jewel_sockets and cur not in sockets:
            sockets.append(cur)
            p_nodes: list[str] = []
            node_c: str | None = cur
            while node_c is not None:
                p_nodes.append(node_c)
                node_c = parent[node_c]
            paths_to_sockets[cur] = list(reversed(p_nodes))
        for nb in graph.adj.get(cur, ()):
            if nb not in parent and not graph.eff_nodes.get(nb, {}).get("ascendancyId"):
                parent[nb] = cur
                bfs_queue.append(nb)
    shared: list[str] = [spec.tree_root]
    for target in sockets:
        for nid in paths_to_sockets[target]:
            if nid not in shared:
                shared.append(nid)
    st = copy.copy(st)
    st.shared_nodes = tuple(shared)
    st.items = optimizer._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=True,
        weapon_style="tri_ele_crit",
        ci_es_mode=False,
    )
    st.skills = (
        sim.EquippedSkill(
            "Shadow Assault", ("Close Combat II", "Rapid Attacks II"), 16, 20, frozenset({1, 2}), "boss", True
        ),
        sim.EquippedSkill("Blade of Night", ("Elemental Armament II",), 16, 20, frozenset({1, 2}), "clear", True),
        sim.EquippedSkill("Herald of Ice", (), 16, 20, frozenset({1, 2}), "herald", True),
        sim.EquippedSkill("Wind Dancer", (), 16, 20, frozenset({1, 2}), "spirit", True),
    )
    return st


def _find_two_sockets(st: sim.BuildState) -> tuple[str, str]:
    geom = je.get_default_geometry()
    found = [str(n) for n in st.shared_nodes if str(n) in geom.regular_jewel_sockets]
    assert len(found) >= 2, f"Expected >=2 jewel sockets in test state, got {found}"
    return found[0], found[1]


# ===========================================================================
# 1. zh_TW dictionary coverage & zero-ASCII checks
# ===========================================================================


def test_zh_tw_dictionary_contains_all_wave21_entries() -> None:
    d = json.loads(_ZH_DICT_PATH.read_text(encoding="utf-8"))
    for sk in _WAVE21_SKILLS:
        tr = export._loc_skill(sk, "zh_TW")
        assert tr and tr != sk, f"Missing zh_TW skill translation for {sk!r}"
        assert not any(c.isascii() and c.isalpha() for c in tr), f"ASCII leaked in skill {sk!r} -> {tr!r}"
        assert sk in d["granted_skills"]

    for sup in _WAVE21_SUPPORTS:
        tr = export._loc_support(sup, "zh_TW")
        assert tr and tr != sup, f"Missing zh_TW support translation for {sup!r}"
        # Allow Roman numerals I/II/III suffix only
        stripped = tr.removesuffix(" III").removesuffix(" II").removesuffix(" I")
        assert not any(c.isascii() and c.isalpha() for c in stripped), f"ASCII leaked in support {sup!r} -> {tr!r}"
        assert sup in d["supports"]

    for uq in _WAVE21_UNIQUES:
        tr = export._loc_unique(uq, "zh_TW")
        assert tr and tr != uq, f"Missing zh_TW unique translation for {uq!r}"
        assert not any(c.isascii() and c.isalpha() for c in tr), f"ASCII leaked in unique {uq!r} -> {tr!r}"
        assert uq in d["uniques"]


def test_zh_tw_jewel_lines_for_grand_spectrum_and_the_adorned() -> None:
    lines = (
        "Grand Spectrum",
        "The Adorned",
        "2% increased Maximum Life per socketed Grand Spectrum",
        "2% increased Spirit per socketed Grand Spectrum",
        "+6% to all Elemental Resistances per socketed Grand Spectrum",
        "95% increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels",
        "18% increased Effect of Jewel Socket Passive Skills containing Corrupted Rare Jewels",
    )
    for ln in lines:
        tr = export._loc_jewel_line(ln, "zh_TW")
        assert tr != ln, f"Untranslated jewel line: {ln!r}"
        assert not any(c.isascii() and c.isalpha() for c in tr), f"ASCII leaked in jewel line {ln!r} -> {tr!r}"


# ===========================================================================
# 2. ORIGINAL_SIN_CONVERSION_MISSING Pillar 1 CRITICAL guard
# ===========================================================================


def test_audit_flags_original_sin_conversion_missing_on_ws1_and_ws2() -> None:
    st = _make_monk_late_state()
    os_ring = (
        catalog.make_original_sin(slot="Ring1")
        if hasattr(catalog, "make_original_sin")
        else SimpleNamespace(
            name="Original Sin",
            base_name="Amethyst Ring",
            rarity="Unique",
            ilvl=75,
            req_lv=16,
            quality=0,
            affixes=(),
            augments=(),
            unique_lines=("100% of Elemental Damage Converted to Chaos Damage",),
            implicit_lines_override=None,
            all_explicit_lines=lambda: ("100% of Elemental Damage Converted to Chaos Damage",),
            computed_global={"ele_to_chaos_100": 1.0},
        )
    )
    st = copy.copy(st)
    st.items = {**st.items, "Ring1": os_ring}

    base_sim = sim.evaluate_build_state(st)
    broken_ws2 = copy.copy(base_sim.ws2_stats)
    broken_ws2.ele_to_chaos_100 = False
    broken_sim = copy.copy(base_sim)
    broken_sim.ws2_stats = broken_ws2

    sr = optimizer.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, broken_sim)
    pk = optimizer.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})

    orig_eval = sim.evaluate_build_state
    try:
        sim.evaluate_build_state = lambda _s: broken_sim  # type: ignore[assignment]
        rep = audit.audit_unified_results(pk, recheck_optimality=False)
    finally:
        sim.evaluate_build_state = orig_eval  # type: ignore[assignment]

    hits = rep.findings_with_code("ORIGINAL_SIN_CONVERSION_MISSING")
    assert len(hits) == 1
    assert hits[0].pillar == 1
    assert hits[0].severity == "CRITICAL"
    assert hits[0].details["missing_weapon_sets"] == ["WS2"]
    assert not rep.passed


def test_audit_passes_original_sin_guard_when_conversion_active() -> None:
    st = _make_monk_late_state()
    os_ring = (
        catalog.make_original_sin(slot="Ring1")
        if hasattr(catalog, "make_original_sin")
        else SimpleNamespace(
            name="Original Sin",
            base_name="Amethyst Ring",
            rarity="Unique",
            ilvl=75,
            req_lv=16,
            quality=0,
            affixes=(),
            augments=(),
            unique_lines=("100% of Elemental Damage Converted to Chaos Damage",),
            implicit_lines_override=None,
            all_explicit_lines=lambda: ("100% of Elemental Damage Converted to Chaos Damage",),
            computed_global={"ele_to_chaos_100": 1.0},
        )
    )
    st = copy.copy(st)
    st.items = {**st.items, "Ring1": os_ring}
    ok_sim = sim.evaluate_build_state(st)
    ws1_ok = copy.copy(ok_sim.ws1_stats)
    ws1_ok.ele_to_chaos_100 = True
    ws2_ok = copy.copy(ok_sim.ws2_stats)
    ws2_ok.ele_to_chaos_100 = True
    ok_sim = copy.copy(ok_sim)
    ok_sim.ws1_stats = ws1_ok
    ok_sim.ws2_stats = ws2_ok

    sr = optimizer.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, ok_sim)
    pk = optimizer.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})

    orig_eval = sim.evaluate_build_state
    try:
        sim.evaluate_build_state = lambda _s: ok_sim  # type: ignore[assignment]
        rep = audit.audit_unified_results(pk, recheck_optimality=False)
    finally:
        sim.evaluate_build_state = orig_eval  # type: ignore[assignment]

    assert rep.findings_with_code("ORIGINAL_SIN_CONVERSION_MISSING") == []


# ===========================================================================
# 3. Duck-typed GrandSpectrumJewel / TheAdornedJewel export & audit
# ===========================================================================


def test_export_duck_typed_grand_spectrum_and_the_adorned_en_and_zh_tw() -> None:
    st_en = _make_monk_late_state(locale="en")
    s1, s2 = _find_two_sockets(st_en)
    gs = _make_grand_spectrum("sapphire", s1)
    ad = _make_the_adorned(95.0, s2)
    st_en = copy.copy(st_en)
    st_en.jewels = {s1: gs, s2: ad}

    sr_en = optimizer.UnifiedStageResult(
        st_en.stage.stage_num, st_en.stage.name, st_en, sim.evaluate_build_state(st_en)
    )
    pk_en = optimizer.UnifiedBuildResults(st_en.spec, {st_en.stage.stage_num: sr_en})

    doc_en = export.build_stage_build_doc(sr_en, pob_url="https://pobb.in/test", locale="en")
    blob_en = json.dumps(doc_en["passives"])
    assert "Grand Spectrum" in blob_en
    assert "+6% to all Elemental Resistances per socketed Grand Spectrum" in blob_en
    assert "The Adorned" in blob_en
    assert "95% increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels" in blob_en

    xml_en = export.build_unified_pob2_xml(pk_en, validate=True)
    root = ET.fromstring(xml_en)
    slot_names = {sl.attrib.get("name") for sl in root.findall("./Items/ItemSet/Slot")}
    assert f"Jewel {s1}" in slot_names
    assert f"Jewel {s2}" in slot_names
    item_texts = "\n".join(el.text or "" for el in root.findall("./Items/Item"))
    assert "Grand Spectrum" in item_texts
    assert "The Adorned" in item_texts

    # zh_TW export must translate Grand Spectrum & The Adorned cleanly with ZERO ASCII leak in jewel notes
    doc_zh = export.build_stage_build_doc(sr_en, pob_url="https://pobb.in/test", locale="zh_TW")
    raw_nodes = tg.load_raw_tree()["nodes"]
    p1_id = str(raw_nodes[s1]["id"])
    p2_id = str(raw_nodes[s2]["id"])
    p_map = {str(p["id"]): p for p in doc_zh["passives"]}
    for pid in (p1_id, p2_id):
        txt = str(p_map[pid]["additional_text"])
        cleaned = txt.replace("<orange>", "").replace("{", "").replace("}", "")
        assert not any(c.isascii() and c.isalpha() for c in cleaned), f"ASCII leak in zh_TW jewel tooltip: {txt!r}"


def test_audit_duck_typed_jewels_and_limit_checks() -> None:
    st = _make_monk_late_state()
    s1, s2 = _find_two_sockets(st)
    st = copy.copy(st)
    st.jewels = {
        s1: _make_grand_spectrum("ruby", s1),
        s2: _make_the_adorned(80.0, s2),
    }
    sr = optimizer.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = optimizer.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})
    rep = audit.audit_unified_results(pk, recheck_optimality=False)
    assert rep.findings_with_code("JEWEL_LOADOUT_ILLEGAL") == []

    # Exceeding The Adorned Limit: 1 must fail loud
    st_dup = copy.copy(st)
    st_dup.jewels = {
        s1: _make_the_adorned(80.0, s1),
        s2: _make_the_adorned(90.0, s2),
    }
    sr_dup = optimizer.UnifiedStageResult(
        st_dup.stage.stage_num, st_dup.stage.name, st_dup, sim.evaluate_build_state(st_dup)
    )
    pk_dup = optimizer.UnifiedBuildResults(st_dup.spec, {st_dup.stage.stage_num: sr_dup})
    rep_dup = audit.audit_unified_results(pk_dup, recheck_optimality=False)
    errs = rep_dup.findings_with_code("JEWEL_LOADOUT_ILLEGAL")
    assert any("the_adorned" in e.message or "The Adorned" in e.message for e in errs)


# ===========================================================================
# 4. PoB2 combat config probe (mocked + live smoke test when PoB2 available)
# ===========================================================================


def test_probe_pob2_combat_dps_uses_verified_config_inputs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    st = _make_monk_late_state()
    sr = optimizer.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = optimizer.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})
    xml_txt = export.build_unified_pob2_xml(pk, validate=True)

    captured_cfg: dict[str, object] = {}

    def _fake_run(cmd, **_kw):
        cfg_file = Path(cmd[3])
        out_file = Path(cmd[4])
        captured_cfg.update(json.loads(cfg_file.read_text(encoding="utf-8")))
        out_file.write_text(
            json.dumps(
                {
                    "ok": True,
                    "configApplied": {
                        "multiplierRage": 30,
                        "useFrenzyCharges": True,
                        "overrideFrenzyCharges": 3,
                        "usePowerCharges": True,
                        "overridePowerCharges": 3,
                        "conditionSurrounded": True,
                        "conditionEnemyShocked": True,
                        "conditionShockEffect": 20,
                        "multiplierWitheredStackCount": 10,
                    },
                    "weaponSet": 1,
                    "totalEHP": 16000.0,
                    "mainSkill": {
                        "name": "Shadow Assault",
                        "socketGroupLabel": "Shadow Assault",
                        "isMain": True,
                        "isSubSkill": False,
                        "dps": 50000.0,
                        "combinedDPS": 50000.0,
                        "totalDPS": 50000.0,
                        "averageDamage": 25000.0,
                        "speed": 2.0,
                        "emptyBaseFlags": False,
                        "appliedSupports": ["Brutality I"],
                        "droppedSupports": [],
                    },
                    "skills": [
                        {
                            "name": "Shade Dash",
                            "socketGroupLabel": "Shadow Assault",
                            "isMain": False,
                            "isSubSkill": True,
                            "dps": 12000.0,
                            "combinedDPS": 12000.0,
                            "totalDPS": 12000.0,
                            "averageDamage": 12000.0,
                            "speed": 1.0,
                            "emptyBaseFlags": True,
                            "appliedSupports": [],
                            "droppedSupports": ["Brutality I"],
                        }
                    ],
                    "subSkills": [
                        {
                            "name": "Shade Dash",
                            "socketGroupLabel": "Shadow Assault",
                            "isMain": False,
                            "isSubSkill": True,
                            "dps": 12000.0,
                            "combinedDPS": 12000.0,
                            "totalDPS": 12000.0,
                            "averageDamage": 12000.0,
                            "speed": 1.0,
                            "emptyBaseFlags": True,
                            "appliedSupports": [],
                            "droppedSupports": ["Brutality I"],
                        }
                    ],
                    "emptyBaseFlagsSkills": ["Shade Dash"],
                    "droppedSupportsBySkill": {"Shade Dash": ["Brutality I"]},
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(pob_ehp, "_resolve_pob2_runtime", lambda: (tmp_path, Path("/usr/bin/true")))
    monkeypatch.setattr(pob_ehp, "_resolve_scratch_root", lambda: tmp_path)
    monkeypatch.setattr(pob_ehp.subprocess, "run", _fake_run)

    res = pob_ehp.probe_pob2_combat_dps(
        xml_txt,
        active_skill_names=("Shadow Assault", "Shade Dash"),
        rage=30,
        frenzy=3,
        power=3,
        surrounded=True,
        shock_effect=20,
        wither_stacks=10,
    )
    assert res["ok"] is True
    assert captured_cfg["rage"] == 30
    assert captured_cfg["frenzy"] == 3
    assert captured_cfg["power"] == 3
    assert captured_cfg["surrounded"] is True
    assert captured_cfg["shockEffect"] == 20
    assert captured_cfg["witherStacks"] == 10
    assert res["config_applied"]["multiplierRage"] == 30
    assert res["config_applied"]["useFrenzyCharges"] is True
    assert res["config_applied"]["overrideFrenzyCharges"] == 3
    assert res["config_applied"]["usePowerCharges"] is True
    assert res["config_applied"]["overridePowerCharges"] == 3
    assert res["config_applied"]["conditionSurrounded"] is True
    assert res["config_applied"]["conditionEnemyShocked"] is True
    assert res["config_applied"]["conditionShockEffect"] == 20
    assert res["config_applied"]["multiplierWitheredStackCount"] == 10
    assert res["empty_base_flags_skills"] == ["Shade Dash"]
    assert res["dropped_supports_by_skill"] == {"Shade Dash": ["Brutality I"]}


def test_probe_pob2_combat_dps_live_smoke() -> None:
    if not ehp_gate.has_live_pob_ehp_env():
        pytest.skip("Headless PoB2 v0.26.0 env not configured")
    st = _make_monk_late_state()
    sr = optimizer.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = optimizer.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})
    xml_txt = export.build_unified_pob2_xml(pk, validate=True)

    # Confirm bare EHP XML validation rejects combat toggles (strictly bare!)
    dirty_xml = xml_txt.replace(
        "</Config>",
        '  <Input name="conditionSurrounded" boolean="true"/>\n</Config>',
    )
    if "<Config" in xml_txt and "</Config>" in xml_txt:
        with pytest.raises(ValueError):
            pob_ehp._parse_and_validate_xml(dirty_xml, allow_partial_pack=True)

    res = pob_ehp.probe_pob2_combat_dps(
        xml_txt,
        active_skill_names=("Shadow Assault", "Shade Dash", "Blade of Night", "Grasp of Darkness"),
        rage=10,
        frenzy=1,
        surrounded=True,
    )
    assert res["ok"] is True
    assert res["main_skill"] is not None
    assert res["main_skill"]["dps"] > 0.0
    assert res["config_applied"]["multiplierRage"] == 10
    assert res["config_applied"]["useFrenzyCharges"] is True
    assert res["config_applied"]["overrideFrenzyCharges"] == 1
    assert res["config_applied"]["conditionSurrounded"] is True
    by_name = {s["name"]: s for s in res["skills"]}
    assert "Shade Dash" in by_name
    assert "Grasp of Darkness" in by_name
    assert by_name["Shade Dash"]["empty_base_flags"] is True
    assert by_name["Grasp of Darkness"]["empty_base_flags"] is True
    assert by_name["Shadow Assault"]["dps"] != by_name["Blade of Night"]["dps"]
