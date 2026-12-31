"""Focused regression tests for v12 unified optimizer, export, and audit fixes."""

from __future__ import annotations

import copy
from dataclasses import replace
from xml.etree import ElementTree as ET

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.unified import audit, sim, specs
from sebbuild_poe2.unified import export as exp
from sebbuild_poe2.unified import optimizer as opt


def _make_monk_late_state() -> sim.BuildState:
    spec = specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage("Late")
    st, graph, _, _ = opt._make_seed_state(spec, stage, None, opt.OptimizerConfig.fast())
    root = spec.tree_root
    nbs = list(graph.adj[root])
    st = copy.copy(st)
    st.shared_nodes = (nbs[0],)
    st.items = opt._assemble_stage_items(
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


# ---------------------------------------------------------------------------
# 1. Joint attribute budget feasibility
# ---------------------------------------------------------------------------


def test_rank_weapon_bases_and_max_gem_lv_enforce_joint_attr_budget() -> None:
    b_ok = im.BaseItemDef("Single Stat Blade", "Dagger", 50, 0, 100, 0, 10.0, 20.0, 1.5, 5.0)
    b_hyb = im.BaseItemDef("Hybrid Blade", "Dagger", 50, 0, 95, 95, 30.0, 60.0, 1.8, 10.0)
    ranked = opt._rank_weapon_bases(
        [b_ok, b_hyb],
        fit_attrs=(70, 100, 100),
        joint_attr_budget=(50, 80, 80, 20),
        limit=5,
    )
    assert [b.base_name for b in ranked] == ["Single Stat Blade"]

    gm = opt.gm
    stage = specs.CHAYULA_DAGGER_SPEC.stage("Late")
    lv_per_axis = opt._max_attr_fitting_gem_lv("Shadow Assault", stage, 200, 200, 200)
    req_s, req_d, req_i = gm.calc_per_skill_support_reqs(
        [gm.SkillBarEntry("Shadow Assault", (), lv_per_axis, 20, True, False, weapon_sets=frozenset({1, 2}))],
        stage.char_lv,
        weapon_set=1,
    )
    assert req_d > 20 and req_i > 20
    lv_joint = opt._max_attr_fitting_gem_lv(
        "Shadow Assault",
        stage,
        req_s + 25,
        req_d + 5,
        req_i + 5,
        joint_attr_budget=(req_s, req_d - 20, req_i - 20, 25),
    )
    assert lv_joint < lv_per_axis


# ---------------------------------------------------------------------------
# 2. _apply_stage_runes: pre-seed limited from non-Rare & deepcopy before mutating
# ---------------------------------------------------------------------------


def test_apply_stage_runes_preseeds_limited_from_uniques_and_does_not_mutate_in_place() -> None:
    spec = specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage("Chase")
    items = opt._assemble_stage_items(
        spec,
        stage,
        archetype="ev_es",
        weapon_base="Hexed Blade",
        dual_wield=False,
        weapon_style="phys_crit",
    )
    limited_reg = val.load_limited_augments()
    lim_gloves = opt._IS
    lim_entry = limited_reg.get(opt._canonical_aug_key(lim_gloves))
    assert lim_entry is not None
    u_helm = copy.deepcopy(items["Helm1"])
    u_helm.rarity = "Unique"
    u_helm.augments = [lim_gloves]
    items["Helm1"] = u_helm

    orig_gloves = copy.deepcopy(items["Gloves1"])
    orig_gloves.augments = []
    items["Gloves1"] = orig_gloves

    opt._apply_stage_runes(
        items,
        stage,
        spec,
        archetype="ev_es",
        rune_profile="balanced",
        weapon_style="phys_crit",
        ci_es_mode=False,
    )
    assert items["Gloves1"] is not orig_gloves
    assert orig_gloves.augments == []
    assert lim_gloves not in items["Gloves1"].augments


# ---------------------------------------------------------------------------
# 3. FromNothingJewel budget-aware disconnected notable allocation
# ---------------------------------------------------------------------------


def test_from_nothing_jewel_allocates_disconnected_notables_and_preserves_budget_and_hygiene() -> None:
    spec = specs.CHAYULA_DAGGER_SPEC
    stage = spec.stage("Chase")
    geom = je.get_default_geometry()
    graph = tg.TreeGraph(class_name=spec.class_name, ascendancy_id="", roots=[spec.tree_root])

    root = spec.tree_root
    parent: dict[str, str | None] = {root: None}
    q = [root]
    target_sock: str | None = None
    while q and target_sock is None:
        u = q.pop(0)
        for nb in graph.adj.get(u, ()):
            if nb not in parent:
                parent[nb] = u
                if nb in geom.regular_jewel_sockets:
                    target_sock = nb
                    break
                q.append(nb)
    assert target_sock is not None

    path_nodes: list[str] = []
    cur: str | None = target_sock
    while cur is not None and cur != root:
        path_nodes.append(cur)
        cur = parent[cur]

    sh_set = set(path_nodes)
    for _ in range(12):
        fr = [
            nb
            for u in (sh_set | {root})
            for nb in graph.adj.get(u, ())
            if nb != root
            and nb not in sh_set
            and not ta.is_attribute_node(nb, graph.eff_nodes)
            and not graph.eff_nodes.get(nb, {}).get("isJewelSocket")
            and not graph.eff_nodes.get(nb, {}).get("isKeystone")
        ]
        if not fr:
            break
        sh_set.add(fr[0])

    tight_stage = replace(stage, passive_budget=len(sh_set))
    st = _make_monk_late_state()
    st = copy.copy(st)
    st.stage = tight_stage
    st.shared_nodes = tuple(sorted(sh_set, key=int))
    st.ws1_nodes = ()
    st.ws2_nodes = ()
    st.ws3_nodes = ()
    st.disconnected_nodes = ()
    st.jewels = {}

    cfg = opt.OptimizerConfig.fast()
    plans: dict[tuple[str, str], list[tuple[str, ...]]] = {}
    unique_cands = opt._build_unique_jewel_candidates(
        st, target_sock, tight_stage.tier, 0.85, set(), cfg, from_nothing_plans=plans
    )
    fn_cands = [j for j in unique_cands if isinstance(j, je.FromNothingJewel)]
    assert fn_cands, "Expected at least one legal FromNothingJewel candidate"
    fnj = fn_cands[0]
    planned_lists = plans.get((target_sock, fnj.keystone_name))
    assert planned_lists and planned_lists[0], "Expected paired disconnected notable plan for FromNothingJewel"
    disc_choice = planned_lists[0]

    ev = opt._eval_jewel_for_socket(fnj, st, target_sock, set(st.shared_nodes), geom, disconnected_nodes=disc_choice)
    assert ev is not None
    _, _, tr = ev
    assert tr.jewels[target_sock] == fnj
    assert set(tr.disconnected_nodes) == set(disc_choice)
    assert len(tr.shared_nodes) + len(tr.disconnected_nodes) == tight_stage.passive_budget
    assert target_sock in tr.shared_nodes
    assert prog.verify_connected(set(tr.shared_nodes), root, graph.adj)
    rep = geom.validate_disconnected_allocations(set(tr.shared_nodes), tr.disconnected_nodes, list(tr.jewels.values()))
    assert rep.valid, f"Disconnected allocation invalid: {rep.errors}"
    h_before = ta.audit_attribute_node_hygiene(set(st.shared_nodes), graph.adj, graph.eff_nodes, root=root)
    h_after = ta.audit_attribute_node_hygiene(set(tr.shared_nodes), graph.adj, graph.eff_nodes, root=root)
    def_before = len(h_before.dead_end_attrs) + len(h_before.redundant_attrs) + len(h_before.zero_notable_sub_attrs)
    def_after = len(h_after.dead_end_attrs) + len(h_after.redundant_attrs) + len(h_after.zero_notable_sub_attrs)
    assert def_after <= def_before


# ---------------------------------------------------------------------------
# 4. export.py: WS3 excluded from 2-set PoB2 XML & parity, preserved in .build JSON & <Notes>
# ---------------------------------------------------------------------------


def test_export_excludes_ws3_from_pob2_xml_and_parity_but_preserves_in_notes_and_build_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sebbuild_poe2.core import pob_ehp

    st = _make_monk_late_state()
    st = copy.copy(st)
    w3 = copy.deepcopy(st.items["Weapon1"])
    w3.slot = "Weapon3"
    w3.name = "WS3 Parry Sword"
    oh3 = copy.deepcopy(st.items["Offhand1"])
    oh3.slot = "Offhand3"
    oh3.name = "WS3 Buckler"
    st.items = {**st.items, "Weapon3": w3, "Offhand3": oh3}
    sr = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = opt.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})

    xml_txt = exp.build_unified_pob2_xml(pk, validate=True)
    root = ET.fromstring(xml_txt)
    slot_names = {sl.attrib.get("name") for sl in root.findall("./Items/ItemSet/Slot")}
    assert "Weapon 1 Set 3" not in slot_names
    assert "Weapon 2 Set 3" not in slot_names
    notes_txt = root.findtext("./Notes") or ""
    assert "Weapon3=WS3 Parry Sword" in notes_txt
    assert "Offhand3=WS3 Buckler" in notes_txt

    inv = exp.build_stage_inventory_slots(st.items, locale="en")
    inv_blob = "\n".join(str(x.get("additional_text") or "") for x in inv)
    assert "Weapon Set III (Main Hand):" in inv_blob
    assert "Weapon Set III (Off Hand):" in inv_blob

    pob_2set_slots = {exp._SLOT_TO_POB_NAME[k]: True for k in st.items if k in exp._SLOT_TO_POB_NAME}
    monkeypatch.setattr(
        pob_ehp,
        "measure_pob_ehp_detailed",
        lambda *a, **kw: {
            "late": {
                "total_ehp": 16000.0,
                "populated_slots": pob_2set_slots,
                "str": 200.0,
                "req_str": 100.0,
                "dex": 200.0,
                "req_dex": 100.0,
                "int": 200.0,
                "req_int": 100.0,
                "fire_res": 75.0,
                "cold_res": 75.0,
                "light_res": 75.0,
                "spirit_reserved": 60.0,
                "spirit": 100.0,
            }
        },
    )
    out = exp.verify_dual_weapon_set_pob_ehp(pk, enforce_floors=True)
    assert out["ws1"]["late"] == 16000.0
    assert out["ws2"]["late"] == 16000.0


# ---------------------------------------------------------------------------
# 5. export.py: WS2 offhand mirror only when Weapon 1 Swap not explicitly set
# ---------------------------------------------------------------------------


def test_export_ws2_offhand_not_mirrored_when_explicit_weapon2_present() -> None:
    st = _make_monk_late_state()
    assert "Weapon1" in st.items and "Offhand1" in st.items and "Weapon2" not in st.items

    sr_a = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    spec_a = exp._build_pob_stage_spec(sr_a)
    assert "Weapon 1 Swap" in spec_a.items_by_slot
    assert "Weapon 2 Swap" in spec_a.items_by_slot

    st_b = copy.copy(st)
    w2 = copy.deepcopy(st.items["Weapon1"])
    w2.slot = "Weapon2"
    w2.name = "Explicit WS2 Weapon"
    st_b.items = {k: v for k, v in st.items.items() if k != "Offhand2"}
    st_b.items["Weapon2"] = w2
    sr_b = opt.UnifiedStageResult(st_b.stage.stage_num, st_b.stage.name, st_b, sim.evaluate_build_state(st_b))
    spec_b = exp._build_pob_stage_spec(sr_b)
    assert "Weapon 1 Swap" in spec_b.items_by_slot
    assert "Explicit WS2 Weapon" in spec_b.items_by_slot["Weapon 1 Swap"]
    assert "Weapon 2 Swap" not in spec_b.items_by_slot


# ---------------------------------------------------------------------------
# 6. audit.py: XML WeaponSet1/WeaponSet2 tags & skill matching
# ---------------------------------------------------------------------------


def test_audit_xml_reads_weaponset1_and_weaponset2_tags() -> None:
    st = _make_monk_late_state()
    graph = tg.TreeGraph(class_name=st.spec.class_name, ascendancy_id="", roots=[st.spec.tree_root])
    n0 = st.shared_nodes[0]
    nbs = [nb for nb in graph.adj.get(n0, ()) if nb != st.spec.tree_root]
    assert len(nbs) >= 2
    st = copy.copy(st)
    st.ws1_nodes = (nbs[0],)
    st.ws2_nodes = (nbs[1],)

    sr = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = opt.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})
    xml_txt = exp.build_unified_pob2_xml(pk, validate=True)

    root = ET.fromstring(xml_txt)
    spec_el = root.find("./Tree/Spec")
    assert spec_el is not None
    assert spec_el.find("./WeaponSet1") is not None
    assert spec_el.find("./WeaponSet2") is not None
    base_only = [n for n in (spec_el.attrib.get("nodes") or "").split(",") if n and n not in {nbs[0], nbs[1]}]
    spec_el.attrib["nodes"] = ",".join(base_only)
    modified_xml = ET.tostring(root, encoding="unicode")

    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_4_exports(pk, findings, pob_xml_text=modified_xml)
    codes = {f.code for f in findings}
    assert "XML_PASSIVES_MISMATCH" not in codes
    assert "XML_EXTRA_PASSIVE" not in codes


def test_audit_xml_skill_matching_prefers_exact_sets_before_fallback() -> None:
    st = _make_monk_late_state()
    st = copy.copy(st)
    st.skills = (
        sim.EquippedSkill("Shadow Assault", ("Close Combat II",), 16, 20, frozenset({1}), "clear", True),
        sim.EquippedSkill("Shadow Assault", ("Close Combat II",), 16, 20, frozenset({2}), "boss", True),
    )
    sr = opt.UnifiedStageResult(st.stage.stage_num, st.stage.name, st, sim.evaluate_build_state(st))
    pk = opt.UnifiedBuildResults(st.spec, {st.stage.stage_num: sr})
    xml_txt = exp.build_unified_pob2_xml(pk, validate=True)

    root = ET.fromstring(xml_txt)
    ss_el = root.find("./Skills/SkillSet")
    assert ss_el is not None
    sk_els = list(ss_el.findall("Skill"))
    assert len(sk_els) == 2
    for el in sk_els:
        ss_el.remove(el)
    for el in reversed(sk_els):
        ss_el.append(el)
    reordered_xml = ET.tostring(root, encoding="unicode")

    findings: list[audit.AuditFinding] = []
    audit._audit_pillar_4_exports(pk, findings, pob_xml_text=reordered_xml)
    codes = {f.code for f in findings}
    assert "XML_WEAPON_SET_MISMATCH" not in codes
    assert "XML_SKILLS_MISMATCH" not in codes
    assert "XML_SUPPORTS_MISMATCH" not in codes
