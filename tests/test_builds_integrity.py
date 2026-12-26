"""End-to-end build integrity, PoE2DB legality, topology, and offline reproducibility tests."""

from __future__ import annotations

import functools
import hashlib
import json
import re
import shutil
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from pathlib import Path

import jsonschema
import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import validators as val

SCHEMA = json.loads(P.BUILD_SCHEMA_JSON.read_text())
TREE = json.loads(P.TREE_JSON.read_text())
NODES = {str(k): v for k, v in TREE["nodes"].items() if str(k).isdigit()}
ID2NID = {v["id"]: k for k, v in NODES.items() if "id" in v}

ADJ: dict[str, set[str]] = defaultdict(set)
for _nid, _nd in NODES.items():
    for _o in (_nd.get("in") or []) + (_nd.get("out") or []):
        _o = str(_o)
        if _o in NODES:
            ADJ[_nid].add(_o)
            ADJ[_o].add(_nid)


@functools.lru_cache(maxsize=1)
def _load_poe2db_maps() -> tuple[dict[str, str], dict[str, Path]]:
    id_to_sup_name: dict[str, str] = {}
    id_to_skill_file: dict[str, Path] = {}
    for fp in sorted(P.POE2DB_DIR.glob("*.txt")):
        if fp.stem.endswith("_tw"):
            continue
        txt = fp.read_text(errors="ignore")
        for mid in sorted(set(re.findall(r"Metadata/Items/Gems?/(?:Skill|Support)[A-Za-z0-9_]+", txt))):
            if "Unique" in mid:
                continue
            if "Support" in mid.split("/")[-1]:
                nm = (
                    fp.stem.replace("_", " ")
                    .replace("Voranas", "Vorana's")
                    .replace("Rigwalds", "Rigwald's")
                    .replace("Diallas", "Dialla's")
                    .replace("Ataluis", "Atalui's")
                    .replace("Rakitas", "Rakiata's")
                    .replace("Rakiatas", "Rakiata's")
                )
                id_to_sup_name[mid] = nm
            else:
                id_to_skill_file[mid] = fp
    from sebbuild_poe2.core import gem_meta as _gm

    for _meta in _gm._GGPK_SUPPLEMENTAL_GEMS:
        if _meta.is_support:
            for _mid in _meta.all_metadata_ids:
                id_to_sup_name.setdefault(_mid, _meta.name)
    return id_to_sup_name, id_to_skill_file


@pytest.mark.parametrize(
    ("stem", "guides", "xml"),
    [
        ("Invoker_Dagger", P.INVOKER_STAGES_DIR, P.INVOKER_POB_DIR / "invoker.xml"),
        ("Master_at_Arms_Sword", P.MAA_STAGES_DIR, P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml"),
    ],
)
def test_gemcutting_recommendations_match_enabled_pob_links(stem: str, guides: Path, xml: Path):
    """Check the actual game IDs and the host of every link, including tier transitions."""
    stages = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]
    for suffix, skills in zip(stages, ET.parse(xml).findall("Skills/SkillSet"), strict=True):
        path = guides / f"{stem}_{suffix}.build"
        guide = json.loads(path.read_text())
        groups = [g for g in skills if len(g) and g.get("enabled") != "false"]
        expected = {
            g[0].attrib["gemId"]: [s.attrib["gemId"] for s in g[1:] if s.get("enabled") != "false"] for g in groups
        }
        actual = {g["id"]: [s["id"] for s in g["support_skills"]] for g in guide["skills"]}
        assert len(actual) == len(guide["skills"]) == len(groups), path
        assert actual == expected, path
        for group in guide["skills"]:
            for gem in [group, *group["support_skills"]]:
                assert gem["level_interval"] == [1, 100], (path, gem["id"])
        if stem == "Invoker_Dagger":
            tier_map = {"Early_Endgame": "early", "Mid_Endgame": "mid", "Late_Endgame": "late", "Chase": "chase"}
            inv_doc = json.loads(P.INVOKER_RESULTS_JSON.read_text(encoding="utf-8"))["v8_2_nested"]
            if suffix in tier_map:
                c_rec = inv_doc[tier_map[suffix]]
            else:
                c_rec = inv_doc["campaign_stage_meta"][suffix.removeprefix("Act_")]
            c_mode = str(c_rec.get("clear_skill_mode") or "blade_of_night").strip().lower()
            if c_mode == "blade_of_night":
                assert actual["Metadata/Items/Gems/SkillGemBladeOfNight"], path
                assert "Blade of Night" in guide["description"], path
            assert actual["Metadata/Items/Gem/SkillGemShadowAssault"], path
            if suffix == "Chase":
                wh_mode = str((c_rec.get("utility_supports") or {}).get("whispers_cast_mode", "eclipse_only")).lower()
                if wh_mode == "never":
                    assert "Metadata/Items/Gems/SkillGemWhispersOfTheDamned" not in actual, path
                else:
                    whispers = actual["Metadata/Items/Gems/SkillGemWhispersOfTheDamned"]
                    tireless = bool((c_rec.get("utility_supports") or {}).get("whispers_tireless"))
                    assert ("Metadata/Items/Gem/SupportGemTireless" in whispers) == tireless, path
        elif suffix != "Act_1":
            has_cyc = "Metadata/Items/Gem/SkillGemCyclone" in actual
            has_cs = (
                "Metadata/Items/Gems/SkillGemChargedSlash" in actual
                or "Metadata/Items/Gem/SkillGemChargedSlash" in actual
            )
            if suffix == "Act_2":
                assert has_cyc or has_cs, path
            else:
                assert has_cyc, path
            mark_id = "Metadata/Items/Gems/SkillGemSnipersMark"
            has_mark = mark_id in actual
            if suffix.startswith("Act_") and has_mark:
                level = next(g[0].attrib["level"] for g in groups if g[0].get("gemId") == mark_id)
                mark = next(g for g in guide["skills"] if g["id"] == mark_id)
                assert f"上限 {level} 級" in mark["additional_text"], path
            if suffix == "Chase":
                belt = next(g for g in guide["inventory_slots"] if g["inventory_id"] == "Belt1")
                assert "雙鑽石" in belt["additional_text"], path


def test_invoker_pack_schema_topology_and_legality():
    stages = [
        "Invoker_Dagger_Act_1.build",
        "Invoker_Dagger_Act_2.build",
        "Invoker_Dagger_Act_3.build",
        "Invoker_Dagger_Act_4.build",
        "Invoker_Dagger_Act_5.build",
        "Invoker_Dagger_Act_6.build",
        "Invoker_Dagger_Early_Endgame.build",
        "Invoker_Dagger_Mid_Endgame.build",
        "Invoker_Dagger_Late_Endgame.build",
        "Invoker_Dagger_Chase.build",
    ]
    expected_pts = [19, 35, 55, 69, 79, 88, 98, 108, 118, 121]
    expected_asc_points = [0, 2, 4, 4, 4, 6, 8, 8, 8, 8]
    skill_sets = ET.parse(P.INVOKER_POB_DIR / "invoker.xml").findall("./Skills/SkillSet")

    def check_guide(doc: dict, filename: str, skill_set: ET.Element) -> None:
        guide = doc["description"]
        lines = [ln for ln in guide.splitlines() if ln.strip()]
        assert 3 <= len(lines) <= 9, f"{filename}: expected 3..9 guide lines, got {len(lines)}"
        # Must include Clear, Boss, and dedicated Caution row; never redundant Spirit/Auras rows!
        assert any(ln.startswith("<rgb(110, 195, 255)>{Clear:} ") for ln in lines), filename
        assert any(ln.startswith("<orange>{Boss:} ") for ln in lines), filename
        assert any("{Caution:} " in ln for ln in lines), f"{filename}: missing dedicated Caution row"
        assert not any("{Spirit:}" in ln or "{Auras:}" in ln for ln in lines), (
            f"{filename}: redundant Spirit/Auras row must not appear in top-left guide"
        )
        # Quest row ONLY on Acts 2, 3, 4 (pickable permanent choices only — zero non-choice rewards!)
        has_quest_line = any(ln.startswith("<rgb(255, 210, 100)>{Quest:} ") for ln in lines)
        expect_quest = any(tag in filename for tag in ("Act_2", "Act_3", "Act_4"))
        assert has_quest_line == expect_quest, (
            f"{filename}: Quest row mismatch (has_quest_line={has_quest_line}, expect_quest={expect_quest})"
        )
        # Weapon Set rows ONLY on multi-set stages (never on single-set stages!)
        has_set2_only = any(
            skill.get("set2") == "true" and skill.get("set1") != "true" and skill.get("enabled") != "false"
            for skill in skill_set.findall("Skill")
        )
        has_set1_line = any("{Set I" in ln for ln in lines)
        has_set2_line = any("{Set II" in ln for ln in lines)
        assert has_set1_line == has_set2_only and has_set2_line == has_set2_only, (
            f"{filename}: Weapon-set line mismatch (has_set1={has_set1_line}, has_set2={has_set2_line}, multi_set={has_set2_only})"
        )
        all_texts = [
            guide,
            *(str(sk.get("additional_text") or "") for sk in doc.get("skills") or ()),
            *(str(sl.get("additional_text") or "") for sl in doc.get("inventory_slots") or ()),
        ]
        blob = "\n".join(all_texts)
        for bad_tag in ("</rgb>", "</green>", "</orange>"):
            assert bad_tag not in blob, f"{filename}: stray closing tag {bad_tag!r}"
        for jargon in (
            "unmodeled",
            "ordinary 20Q",
            "median 75%",
            "0-OOM",
            "full 5-type weapon",
            "expected Ele multiplier",
            "earned Grasp",
            "cuts cast time +20%",
        ):
            assert jargon.lower() not in blob.lower(), f"{filename}: forbidden simulator jargon {jargon!r}"

    # Enforce PoE2 1.0 base 9 Skill Gem Slots on ALL 10 Monk PoB2 SkillSets!
    slot_errs = val.validate_pob_xml_export(P.INVOKER_POB_DIR / "invoker.xml", max_skill_slots=9)
    assert not slot_errs, f"Invoker invoker.xml failed <=9 Skill Gem Slots check: {slot_errs}"

    stage_canon = [
        "Act 1",
        "Act 2",
        "Act 3",
        "Act 4",
        "Act 5",
        "Act 6",
        "Early",
        "Mid",
        "Late",
        "Chase",
    ]
    asc_set = {nid for nid, nd in NODES.items() if str(nd.get("id") or "").startswith("Ascendancy")}
    monk_start = "44683"
    id_to_sup_name, id_to_skill_file = _load_poe2db_maps()

    lbl2attr = {
        "Select Strength (+5 Str)": "str",
        "Select Dexterity (+5 Dex)": "dex",
        "Select Intelligence (+5 Int)": "int",
    }
    stage_nodes_map: dict[str, list[str]] = {}
    stage_ws1_map: dict[str, list[str]] = {}
    stage_ws2_map: dict[str, list[str]] = {}
    stage_travel_map: dict[str, dict[str, str]] = {}
    for idx, fn in enumerate(stages):
        fp = P.INVOKER_STAGES_DIR / fn
        assert fp.exists(), f"Missing {fp}"
        doc = json.loads(fp.read_text())
        jsonschema.validate(doc, SCHEMA)
        assert doc["description"].count("{") == doc["description"].count("}")
        check_guide(doc, fn, skill_sets[idx])
        paid_asc = {
            nid
            for entry in doc["passives"]
            if (nid := ID2NID[entry["id"]]) in asc_set and not NODES[nid].get("isAscendancyStart")
        }
        assert len(paid_asc) == expected_asc_points[idx], f"{fn}: unexpected ascendancy allocations {paid_asc}"

        cur_travel = {
            ID2NID[x["id"]]: lbl2attr[x["additional_text"]]
            for x in doc["passives"]
            if x.get("additional_text") in lbl2attr
        }
        reg_entries = [x for x in doc["passives"] if ID2NID[x["id"]] not in asc_set]
        ws1_nids = [ID2NID[x["id"]] for x in reg_entries if x.get("weapon_set") == 1]
        ws2_nids = [ID2NID[x["id"]] for x in reg_entries if x.get("weapon_set") == 2]
        shared_nids = [ID2NID[x["id"]] for x in reg_entries if x.get("weapon_set") not in (1, 2)]
        assert len(ws1_nids) == len(ws2_nids), f"{fn}: unbalanced WS1 ({len(ws1_nids)}) vs WS2 ({len(ws2_nids)})"
        assert len(shared_nids) + len(ws1_nids) == expected_pts[idx], (
            f"{fn}: Set I count {len(shared_nids) + len(ws1_nids)} != {expected_pts[idx]}"
        )
        assert len(shared_nids) + len(ws2_nids) == expected_pts[idx], (
            f"{fn}: Set II count {len(shared_nids) + len(ws2_nids)} != {expected_pts[idx]}"
        )
        # Canonical Set II (Boss) + shared nodes for stage snapshot; WS1 & WS2 tracked explicitly below
        reg_nids = shared_nids + ws2_nids
        stage_nodes_map[stage_canon[idx]] = reg_nids
        stage_ws1_map[stage_canon[idx]] = ws1_nids
        stage_ws2_map[stage_canon[idx]] = ws2_nids
        stage_travel_map[stage_canon[idx]] = cur_travel

        # Verify connectivity on BOTH active Weapon Sets (Set I = shared | ws1, Set II = shared | ws2).
        # Any disconnected nodes must be legally unlocked by an equipped From Nothing / Controlled Metamorphosis jewel!
        active_sets_to_check = (
            (set(shared_nids) | set(ws1_nids), set(shared_nids) | set(ws2_nids)) if ws1_nids else (set(reg_nids),)
        )
        for active_reg_set in active_sets_to_check:
            conn_nset: set[str] = {monk_start}
            dq: deque[str] = deque([monk_start])
            while dq:
                u = dq.popleft()
                for v in ADJ[u]:
                    if v in active_reg_set and v not in conn_nset:
                        conn_nset.add(v)
                        dq.append(v)

            disc_nids = sorted(active_reg_set - (conn_nset - {monk_start}), key=int)
            if disc_nids:
                geom = je.get_default_geometry()
                unlocked: set[str] = set()
                ring_by_lbl = {
                    "Very Small": "very_small",
                    "Small": "small",
                    "Medium-Small": "medium_small",
                    "Medium": "medium",
                    "Medium-Large": "medium_large",
                    "Large": "large",
                    "Very Large": "very_large",
                    "Massive": "massive",
                }
                for p_entry in doc["passives"]:
                    pnid = ID2NID[p_entry["id"]]
                    if pnid not in conn_nset or not geom.is_regular_jewel_socket(pnid):
                        continue
                    uname = p_entry.get("unique_name")
                    atxt = p_entry.get("additional_text") or ""
                    if uname == "From Nothing":
                        m = re.search(r"Passives in Radius of (.+?) can be Allocated", atxt)
                        assert m, f"{fn}: From Nothing socket {pnid} missing keystone line"
                        unlocked |= geom.from_nothing_allocatable(m.group(1).strip())
                    elif uname == "Controlled Metamorphosis":
                        m = re.search(r"Only affects Passives in (.+?) Ring", atxt)
                        assert m and m.group(1).strip() in ring_by_lbl, (
                            f"{fn}: Controlled Metamorphosis socket {pnid} missing ring line"
                        )
                        unlocked |= geom.controlled_metamorphosis_allocatable(pnid, ring_by_lbl[m.group(1).strip()])
                illegal_disc = [n for n in disc_nids if n not in unlocked]
                assert not illegal_disc, f"{fn} has illegally disconnected passive(s): {illegal_disc}"

        for sk in doc["skills"]:
            sid = sk["id"]
            if not sk["support_skills"] and sid == "Metadata/Items/Gem/SkillGemAttrition":
                continue
            if sid == "Metadata/Items/Gem/SkillGemManaRemnants":
                from sebbuild_poe2.core import gem_meta as _gm
                from sebbuild_poe2.invoker import sim as _v7sim

                _meta_by_id = {
                    mid: gm_entry.name
                    for gm_entry in _gm.load_all_gem_meta().values()
                    for mid in gm_entry.all_metadata_ids
                }
                for sup in sk["support_skills"]:
                    sup_nm = _meta_by_id.get(sup["id"], id_to_sup_name.get(sup["id"], ""))
                    assert sup_nm in _v7sim.MANA_REMNANTS_ALLOWED_SUPPORTS, (
                        f"Illegal support {sup['id']} ({sup_nm}) on {sid} in {fn}"
                    )
                continue
            if sid == "Metadata/Items/Gem/SkillGemWitheringPresence":
                from sebbuild_poe2.core import gem_meta as _gm

                _wp_allowed = {
                    "Prolonged Duration I",
                    "Prolonged Duration II",
                    "Clarity I",
                    "Clarity II",
                    "Vitality I",
                    "Vitality II",
                    "Precision I",
                    "Precision II",
                    "Cannibalism I",
                    "Cannibalism II",
                    "Herbalism I",
                    "Herbalism II",
                }
                _meta_by_id = {
                    mid: gm_entry.name
                    for gm_entry in _gm.load_all_gem_meta().values()
                    for mid in gm_entry.all_metadata_ids
                }
                for sup in sk["support_skills"]:
                    sup_nm = _meta_by_id.get(sup["id"], id_to_sup_name.get(sup["id"], ""))
                    assert sup_nm in _wp_allowed, f"Illegal support {sup['id']} ({sup_nm}) on {sid} in {fn}"
                continue
            sfile = (
                P.POE2DB_DIR / "Dagger_Stab.txt"
                if sid == "Metadata/Items/Gem/SkillGemPlayerDefaultDaggerDagger"
                else id_to_skill_file[sid]
            )
            stxt = sfile.read_text(errors="ignore")
            meta_socketed_txts: list[str] = []
            if sid in (
                "Metadata/Items/Gems/SkillGemCastOnCritical",
                "Metadata/Items/Gems/SkillGemCastOnElementalAilment",
            ):
                for sup in sk["support_skills"]:
                    if sup["id"] in id_to_skill_file:
                        meta_socketed_txts.append(id_to_skill_file[sup["id"]].read_text(errors="ignore"))
            for sup in sk["support_skills"]:
                uid = sup["id"]
                if "Dialla" in uid:
                    continue
                if uid == "Metadata/Items/Gems/SupportGemOisinsOath":
                    # GGPK sup_int.lua:7442-7450: requireSkillTypes = { SkillType.Hit }, excludeSkillTypes = {}
                    assert any(tag in stxt for tag in ("Attack", "Spell", "Strike", "Melee")), (
                        f"Illegal support {uid} on non-Hit skill {sid} in {fn}"
                    )
                    continue
                if sid == "Metadata/Items/Gems/SkillGemBlasphemy" and uid in id_to_skill_file:
                    from sebbuild_poe2.core import gem_meta as _gm

                    curse_stem = id_to_skill_file[uid].stem.replace("_", " ")
                    assert curse_stem in _gm.BLASPHEMY_SOCKETABLE_CURSES, (
                        f"Unsupported Blasphemy socketed gem {uid} ({curse_stem}) in {fn}"
                    )
                    continue
                if meta_socketed_txts and uid in id_to_skill_file:
                    spell_txt = id_to_skill_file[uid].read_text(errors="ignore")
                    assert "Spell" in spell_txt, f"Meta trigger {sid} socketed non-Spell gem {uid} in {fn}"
                    continue
                from sebbuild_poe2.core import gem_meta as _gm

                _meta_by_id = {
                    mid: gm_entry.name
                    for gm_entry in _gm.load_all_gem_meta().values()
                    for mid in gm_entry.all_metadata_ids
                }
                sup_nm = _meta_by_id.get(uid, id_to_sup_name[uid]).replace("'", "")
                valid_in_host = sup_nm in stxt.replace("'", "")
                valid_in_triggered = any(sup_nm in mt.replace("'", "") for mt in meta_socketed_txts)
                assert valid_in_host or valid_in_triggered, f"Illegal support {uid} on {sid} in {fn}"

    from sebbuild_poe2.invoker import sim_base as v10

    snaps = [
        val.StageTreeSnapshot(
            stage=st_name,
            allocated_nodes=frozenset(stage_nodes_map[st_name]),
            travel_attrs=stage_travel_map[st_name],
            ws1_nodes=frozenset(stage_ws1_map[st_name]) if stage_ws1_map[st_name] else None,
            ws2_nodes=frozenset(stage_ws2_map[st_name]) if stage_ws2_map[st_name] else None,
        )
        for st_name in stage_canon
    ]
    prog_errs = val.validate_stage_progression(snaps, tree_graph=v10.TREE_GRAPH, allow_disconnected_nodes=True)
    assert not prog_errs, f"Invoker stage progression/respec violation: {prog_errs}"

    summary = P.INVOKER_BUILD_ROOT / "Invoker_ShadowAssault_Eclipse_1.0.build"
    check_guide(json.loads(summary.read_text()), summary.name, skill_sets[8])

    # Verify Chase Body Armour, Helmet & Boots emit concise, scannable summaries (full exact rolls live in PoB2 XML)
    chase = json.loads((P.INVOKER_STAGES_DIR / "Invoker_Dagger_Chase.build").read_text())
    body = next(s["additional_text"] for s in chase["inventory_slots"] if s["inventory_id"] == "BodyArmour1")
    helm = next(s["additional_text"] for s in chase["inventory_slots"] if s["inventory_id"] == "Helm1")
    boots = next(s["additional_text"] for s in chase["inventory_slots"] if s["inventory_id"] == "Boots1")
    charm = next(s["additional_text"] for s in chase["inventory_slots"] if s["inventory_id"] == "Charm1")
    assert len(body) <= 220 and "Res" in body
    assert len(helm) <= 220 and "Res" in helm
    assert len(boots) <= 220 and "Movement Speed" in boots
    assert "3 Slots" in charm and "Mageblood" in charm and "Kabala" in charm


def test_invoker_campaign_jewel_socket_legality():
    """Act 1 allocates 0 jewel sockets/jewels; Acts 2-6 obey validate_campaign_jewel_socket_legality (<=1-mod standard jewel)."""
    from sebbuild_poe2.invoker import sim as v7sim

    geom = je.get_default_geometry()
    v8 = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    camp_jewels_raw = v8.get("campaign_jewels") or {}
    asc_set = {nid for nid, nd in NODES.items() if str(nd.get("id") or "").startswith("Ascendancy")}

    for act in range(1, 7):
        fp = P.INVOKER_STAGES_DIR / f"Invoker_Dagger_Act_{act}.build"
        doc = json.loads(fp.read_text())
        reg_nids = [ID2NID[x["id"]] for x in doc["passives"] if ID2NID[x["id"]] not in asc_set]
        jws = [v7sim.deserialize_jewel(d) for d in camp_jewels_raw.get(str(act), ())]
        errs = val.validate_campaign_jewel_socket_legality(f"Act {act}", reg_nids, jws, geom=geom)
        assert not errs, f"Invoker Act {act} campaign jewel legality failed: {errs}"
        alloc_socks = sorted((n for n in reg_nids if geom.is_regular_jewel_socket(n)), key=int)
        if act == 1:
            assert alloc_socks == [] and jws == []
        else:
            assert sorted((j.socket_nid for j in jws), key=int) == alloc_socks
            by_nid = {ID2NID[x["id"]]: x for x in doc["passives"]}
            for jw in jws:
                assert isinstance(jw, je.StandardRareJewel) and len(jw.mods) == 1
                assert jw.socket_nid in by_nid and by_nid[jw.socket_nid].get("additional_text")


def test_maa_pack_schema_zh_clean_and_legality():
    import unicodedata

    from sebbuild_poe2.core import gem_meta as GM
    from sebbuild_poe2.core import validators as val

    stages = [
        "Master_at_Arms_Sword_Act_1.build",
        "Master_at_Arms_Sword_Act_2.build",
        "Master_at_Arms_Sword_Act_3.build",
        "Master_at_Arms_Sword_Act_4.build",
        "Master_at_Arms_Sword_Act_5.build",
        "Master_at_Arms_Sword_Act_6.build",
        "Master_at_Arms_Sword_Early_Endgame.build",
        "Master_at_Arms_Sword_Mid_Endgame.build",
        "Master_at_Arms_Sword_Late_Endgame.build",
        "Master_at_Arms_Sword_Chase.build",
    ]
    id_to_sup_name, id_to_skill_file = _load_poe2db_maps()
    id_to_sup_name = {
        **id_to_sup_name,
        # Priority-1 `data/poe2db_1.0/Ancestral_Boost_sup.txt:38` (`Ancestral Call II SupportGemAncestralCallTwo`)
        "Metadata/Items/Gem/SupportGemAncestralCall": "Ancestral Call I",
        "Metadata/Items/Gem/SupportGemAncestralCallTwo": "Ancestral Call II",
    }

    def _vis_cols(ln: str) -> int:
        plain_ln = re.sub(r"<[^>]+>", "", ln).replace("{", "").replace("}", "")
        return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1 for ch in plain_ln)

    def _wrapped_lines(txt: str, width: int = 50) -> int:
        return sum(1 if _vis_cols(ln) == 0 else ((_vis_cols(ln) + width - 1) // width) for ln in txt.splitlines())

    # Hard PoE2 1.0 <= 9 (+ equipped Unset Ring) Skill Gem Slots gate across ALL 10 exported PoB2 SkillSets!
    maa_xml_path = P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml"
    assert maa_xml_path.is_file(), f"Missing {maa_xml_path}"
    import xml.etree.ElementTree as _ET

    _maa_root = _ET.fromstring(maa_xml_path.read_text(encoding="utf-8"))
    _item_by_id = {str(it.attrib.get("id", "")): (it.text or "") for it in _maa_root.findall("./Items/Item")}
    _slot_caps: dict[str, int] = {}
    for _iset in _maa_root.findall("./Items/ItemSet"):
        _sid = str(_iset.attrib.get("id", ""))
        _unset_n = sum(
            1
            for _sl in _iset.findall("Slot")
            if _sl.attrib.get("name", "").startswith("Ring ")
            and "Unset Ring" in _item_by_id.get(str(_sl.attrib.get("itemId", "")), "")
        )
        # Campaign Acts 1-6 + Early/Mid keep 0 Unset Rings (strict <= 9); Late/Chase allow <= 9 + equipped Unset Rings
        if _sid.isdigit() and int(_sid) <= 8:
            assert _unset_n == 0, f"Stage {_sid} unexpectedly equips Unset Ring"
        _slot_caps[_sid] = GM.BASE_SKILL_GEM_SLOTS + _unset_n
    xml_slot_errs = val.validate_pob_xml_export(maa_xml_path, max_skill_slots=_slot_caps)
    assert not xml_slot_errs, f"Duelist PoB2 XML failed <=9 (+Unset Ring) Skill Gem Slots validation: {xml_slot_errs}"

    for fn in stages:
        fp = P.MAA_STAGES_DIR / fn
        assert fp.exists(), f"Missing {fp}"
        raw = fp.read_text()
        doc = json.loads(raw)
        jsonschema.validate(doc, SCHEMA)
        assert doc["description"].count("{") == doc["description"].count("}")
        assert "擴散" not in raw, f"False Ruin splash claim in {fn}"
        assert "沙盤與血池" not in raw, f"Inaccurate Slumborn Blood Pool claim in {fn}"
        assert not re.search(r"核心天賦節點\s*#\d+", raw), f"Raw notable placeholder leaked in {fn}"
        assert "獲得：；" not in raw, f"Double punctuation '獲得：；' in {fn}"
        assert "符文：無" not in raw, f"Empty rune filler '符文：無' in {fn}"
        for filler in ("通用建議", "不限基底", "優先順序", "數值不強求滿頂", "最佳化輔助組合", "依傳承唯一規則"):
            assert filler not in raw, f"Repetitive filler/jargon {filler!r} leaked in {fn}"

        desc = doc["description"]
        desc_lines = [ln for ln in desc.splitlines() if ln.strip()]
        assert 3 <= len(desc_lines) <= 9, f"{fn} description has {len(desc_lines)} lines: {desc_lines}"
        assert "{清怪：}" in desc and "{打王：}" in desc and "{注意：}" in desc, (
            f"{fn} missing required 清怪/打王/注意 row:\n{desc}"
        )
        assert "{精魂" not in desc, f"Redundant 精魂 row leaked in {fn}:\n{desc}"
        # Quest row ONLY on Acts 2, 3, 4 (pickable permanent choices only!)
        expect_q_zh = any(tag in fn for tag in ("Act_2", "Act_3", "Act_4"))
        assert ("{任務：}" in desc) == expect_q_zh, f"{fn}: 任務 row mismatch (expect={expect_q_zh}):\n{desc}"
        # Weapon Set rows ONLY on multi-set stages (omitted on Act 1 single-set!)
        expect_ws_zh = "Act_1" not in fn
        assert ("{套裝 I" in desc) == expect_ws_zh, f"{fn}: 套裝 row mismatch (expect={expect_ws_zh}):\n{desc}"
        # Consistent PoE2 Weapon Set color palette: Red Clear / Green Boss
        assert "<rgb(255, 105, 105)>" in desc, f"Missing Red Set I color tag in {fn} description"
        assert "<rgb(105, 220, 135)>" in desc, f"Missing Green Set II color tag in {fn} description"

        skill_ids = {sk["id"] for sk in doc["skills"]}
        wc_sups = {
            sup["id"]
            for sk in doc["skills"]
            if sk["id"] == "Metadata/Items/Gems/SkillGemWorldcutter"
            for sup in sk["support_skills"]
        }
        wc_has_cf2 = "Metadata/Items/Gems/SupportGemComboFinisherTwo" in wc_sups
        if fn.split("_")[-2] == "Act" and int(fn.split("_")[-1][0]) >= 3:
            assert not wc_has_cf2, f"Campaign Worldcutter links Combo Finisher II in {fn}"
        if "Metadata/Items/Gems/SkillGemEviscerate" in skill_ids:
            assert "風切突刺＋旋風斬" not in raw, f"Stale Cyclone Weapon1 hint when Eviscerate clears in {fn}"
            wep1_txt = next(
                (s["additional_text"] for s in doc["inventory_slots"] if s["inventory_id"] == "Weapon1"), ""
            )
            assert "旋風斬" not in wep1_txt, f"Stale Cyclone mention in Weapon1 when Eviscerate clears in {fn}"
        if wc_has_cf2:
            # Combo Finisher II (`Combo_Finisher_II.txt:45-47`) requires 8 Combo (built by Cyclone/strikes), not Frenzy.
            # When Sniper's Mark or Engage is on the bar, enforce its weapon-set binding.
            sm_sk = next((sk for sk in doc["skills"] if sk["id"] == "Metadata/Items/Gems/SkillGemSnipersMark"), None)
            eng_sk = next((sk for sk in doc["skills"] if sk["id"] == "Metadata/Items/Gems/SkillGemEngage"), None)
            if sm_sk is not None:
                assert "【套裝 II】" in sm_sk["additional_text"], (
                    f"Sniper's Mark must bind Set II before Cyclone builds Combo in {fn}"
                )
            elif eng_sk is not None:
                assert "【套裝 III】" in eng_sk["additional_text"], (
                    f"Engage must bind Set III when present before Combo in {fn}"
                )

        is_general_stage = fn not in ("Master_at_Arms_Sword_Late_Endgame.build", "Master_at_Arms_Sword_Chase.build")
        if is_general_stage:
            for slot in doc["inventory_slots"]:
                if slot["inventory_id"] in ("Flask1", "Charm1"):
                    continue
                atxt = slot["additional_text"]
                for bad_base in ("護盾頭盔", "瓦爾長手套", "巨型長手套", "鋸齒巨劍", "塔薩里奧脛甲", "波紋長劍"):
                    assert bad_base not in atxt, f"Hyper-specific rare base {bad_base!r} in general stage {fn}: {atxt}"
                assert not re.search(r"物理傷害提高\s*\d+%", atxt), (
                    f"Hyper-specific rolled number in general stage {fn}: {atxt}"
                )
        else:
            wep2 = next(s["additional_text"] for s in doc["inventory_slots"] if s["inventory_id"] == "Weapon2")
            assert "符文：" in wep2 and "物理傷害提高" in wep2, f"Missing specific endgame weapon details in {fn}"

        plain = re.sub(r"<[^>]+>", "", doc["description"])
        leaked = [w for w in re.findall(r"[A-Za-z]+", plain) if w not in ("I", "II", "III")]
        assert not leaked, f"English leakage in {fn} description: {leaked}"

        _ggpk_persistent_util_sups = {
            "Precision I",
            "Precision II",
            "Clarity I",
            "Vitality I",
            "Vitality II",
            "Cannibalism I",
            "Herbalism I",
        }
        for sk in doc["skills"]:
            sid = sk["id"]
            if sid in ("Metadata/Items/Gem/SkillGemAttrition", "Metadata/Items/Gems/SkillGemAttrition"):
                for sup in sk["support_skills"]:
                    sup_nm = id_to_sup_name[sup["id"]]
                    assert sup_nm in _ggpk_persistent_util_sups, f"Illegal support {sup['id']} on {sid} in {fn}"
                continue
            if sid in ("Metadata/Items/Gems/SkillGemBloodRage", "Metadata/Items/Gem/SkillGemBloodRage"):
                assert not sk["support_skills"] or all(
                    id_to_sup_name[s["id"]]
                    in {"Prolonged Duration I", "Prolonged Duration II", "Efficiency I", "Efficiency II"}
                    for s in sk["support_skills"]
                ), f"Illegal support on {sid} in {fn}"
                continue
            if sid == "Metadata/Items/Gem/SkillGemPlayerDefault2HSword":
                sfile = P.POE2DB_DIR / "Sword_Slash.txt"
            else:
                sfile = id_to_skill_file[sid]
            stxt = sfile.read_text(errors="ignore")
            for sup in sk["support_skills"]:
                uid = sup["id"]
                if "Dialla" in uid:
                    continue
                sup_nm = id_to_sup_name[uid]
                stxt_norm = stxt.replace("'", "").replace("\u2019", "")
                assert sup_nm in stxt or sup_nm.replace("'", "") in stxt_norm, f"Illegal support {uid} on {sid} in {fn}"


def _run_invoker_offline_rebuild(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    from sebbuild_poe2.cli import main as cli_main
    from sebbuild_poe2.invoker import builder as inv_builder

    tmp_inv_root = tmp_path / "invoker_dagger_en"
    tmp_inv_stages = tmp_inv_root / "stages"
    tmp_inv_pob = tmp_inv_root / "pob2"
    tmp_inv_pob.mkdir(parents=True, exist_ok=True)
    shutil.copy2(P.INVOKER_POB_DIR / "pob_links.json", tmp_inv_pob / "pob_links.json")

    monkeypatch.setattr(inv_builder, "OUT_ROOT", tmp_inv_root)
    monkeypatch.setattr(inv_builder, "STAGES_DIR", tmp_inv_stages)
    monkeypatch.setattr(inv_builder, "POB_DIR", tmp_inv_pob)
    monkeypatch.setattr(P, "INVOKER_POB_DIR", tmp_inv_pob)

    assert cli_main(["build", "invoker", "--no-upload"]) == 0
    return tmp_inv_root, tmp_inv_stages, tmp_inv_pob


def test_offline_rebuild_invoker_validates_and_is_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Invoker offline rebuild MUST succeed cleanly, pass Draft 2020-12 schema, balanced braces, XML gate, and match committed bytes."""
    from sebbuild_poe2.core import validators as val

    committed_inv_stages = sorted(P.INVOKER_STAGES_DIR.glob("*.build"))
    assert len(committed_inv_stages) == 10

    tmp_inv_root, tmp_inv_stages, tmp_inv_pob = _run_invoker_offline_rebuild(tmp_path, monkeypatch)
    assert sorted(p.name for p in tmp_inv_stages.glob("*.build")) == [p.name for p in committed_inv_stages]

    for fp in sorted(tmp_inv_stages.glob("*.build")):
        doc = json.loads(fp.read_text())
        jsonschema.validate(doc, SCHEMA)
        assert doc["description"].count("{") == doc["description"].count("}"), f"Unbalanced braces in {fp.name}"

    master_doc = json.loads((tmp_inv_root / "Invoker_ShadowAssault_Eclipse_1.0.build").read_text())
    jsonschema.validate(master_doc, SCHEMA)
    assert master_doc["description"].count("{") == master_doc["description"].count("}")

    xml_path = tmp_inv_pob / "invoker.xml"
    assert xml_path.is_file()
    xml_errs = val.validate_pob_xml_export(xml_path.read_text())
    assert not xml_errs, f"Rebuilt Invoker PoB2 XML failed validation: {xml_errs}"
    assert (tmp_inv_pob / "invoker.pob2.txt").is_file()

    targets: list[tuple[Path, Path]] = [
        *((src, tmp_inv_stages / src.name) for src in committed_inv_stages),
        (
            P.INVOKER_BUILD_ROOT / "Invoker_ShadowAssault_Eclipse_1.0.build",
            tmp_inv_root / "Invoker_ShadowAssault_Eclipse_1.0.build",
        ),
        (P.INVOKER_POB_DIR / "invoker.xml", tmp_inv_pob / "invoker.xml"),
        (P.INVOKER_POB_DIR / "invoker.pob2.txt", tmp_inv_pob / "invoker.pob2.txt"),
    ]

    for committed, rebuilt in targets:
        assert rebuilt.is_file(), f"Offline rebuild did not generate {rebuilt.name}"
        h0 = hashlib.sha256(committed.read_bytes()).hexdigest()
        h1 = hashlib.sha256(rebuilt.read_bytes()).hexdigest()
        assert h1 == h0, f"Offline rebuild changed {committed.relative_to(P.REPO_ROOT)}"


def test_maa_offline_rebuild_is_deterministic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sebbuild_poe2.cli import main as cli_main
    from sebbuild_poe2.maa_sword import builder as maa_builder

    committed_maa_stages = sorted(P.MAA_STAGES_DIR.glob("*.build"))
    assert len(committed_maa_stages) == 10

    tmp_maa_root = tmp_path / "maa_sword_zh_tw"
    tmp_maa_stages = tmp_maa_root / "stages"
    tmp_maa_pob = tmp_maa_root / "pob2"
    tmp_maa_pob.mkdir(parents=True, exist_ok=True)
    shutil.copy2(P.MAA_POB_DIR / "pob_links.json", tmp_maa_pob / "pob_links.json")

    targets: list[tuple[Path, Path]] = [
        *((src, tmp_maa_stages / src.name) for src in committed_maa_stages),
        (P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml", tmp_maa_pob / "master_at_arms_sword_10stage.xml"),
        (
            P.MAA_POB_DIR / "master_at_arms_sword_10stage.pob2.txt",
            tmp_maa_pob / "master_at_arms_sword_10stage.pob2.txt",
        ),
    ]

    monkeypatch.setattr(maa_builder, "OUT_ROOT", tmp_maa_root)
    monkeypatch.setattr(maa_builder, "OUT_STAGES", tmp_maa_stages)
    monkeypatch.setattr(maa_builder, "POB_DIR", tmp_maa_pob)
    monkeypatch.setattr(P, "MAA_POB_DIR", tmp_maa_pob)

    assert cli_main(["build", "maa", "--no-upload"]) == 0
    assert sorted(p.name for p in tmp_maa_stages.glob("*.build")) == [p.name for p in committed_maa_stages]

    for committed, rebuilt in targets:
        assert rebuilt.is_file(), f"Offline rebuild did not generate {rebuilt.name}"
        h0 = hashlib.sha256(committed.read_bytes()).hexdigest()
        h1 = hashlib.sha256(rebuilt.read_bytes()).hexdigest()
        assert h1 == h0, f"Offline rebuild changed {committed.relative_to(P.REPO_ROOT)}"


def test_every_exported_attribute_connects_a_target_on_each_active_weapon_set():
    """Removing any travel point must disconnect a notable, keystone or socket in this stage."""
    nodes = NODES
    labels = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]
    for folder, prefix, root in (
        (P.INVOKER_STAGES_DIR, "Invoker_Dagger", "44683"),
        (P.MAA_STAGES_DIR, "Master_at_Arms_Sword", "50986"),
    ):
        specs = ET.parse(next((folder.parent / "pob2").glob("*.xml"))).findall("Tree/Spec")
        for label, spec in zip(labels, specs, strict=True):
            guide = json.loads((folder / f"{prefix}_{label}.build").read_text())
            allocated = set(spec.get("nodes").split(","))
            assert {p["id"] for p in guide["passives"]} == {nodes[i]["id"] for i in allocated}
            for weapon in (1, 2):
                other = spec.find(f"WeaponSet{3 - weapon}")
                inactive = set(other.get("nodes").split(",")) if other is not None else set()
                assert {p["id"] for p in guide["passives"] if p.get("weapon_set") == 3 - weapon} == {
                    nodes[i]["id"] for i in inactive if i
                }
                active = (allocated - inactive) | {root}
                adj = {i: active & ADJ[i] for i in active}

                def reachable(excluded=None, adj=adj, root=root):
                    seen = {root}
                    queue = [root]
                    for u in queue:
                        for v in adj[u]:
                            if v != excluded and v not in seen:
                                seen.add(v)
                                queue.append(v)
                    return seen

                connected = reachable()
                targets = {
                    i for i in connected if any(nodes[i].get(k) for k in ("isNotable", "isKeystone", "isJewelSocket"))
                }
                for i in active:
                    if nodes[i].get("isGenericAttribute") or nodes[i].get("name") == "Attribute":
                        assert i in connected and targets - reachable(i), (prefix, label, weapon, i)


def test_all_20_xml_stages_ascendancy_graph_connected():
    """Global invariant: EVERY ascendancy node across ALL 20 XML stages (Monk & Duelist) must form a single
    connected subgraph rooted at its class's `isAscendancyStart` node strictly within ascendancy nodes."""
    asc_set = {
        nid
        for nid, nd in NODES.items()
        if str(nd.get("id") or "").startswith("Ascendancy") or bool(nd.get("isAscendancyStart"))
    }
    labels = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]
    total_checked = 0
    for xml_path in (
        P.INVOKER_POB_DIR / "invoker.xml",
        P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml",
    ):
        specs = ET.parse(xml_path).findall("Tree/Spec")
        assert len(specs) == 10, f"Expected 10 Tree/Spec stages in {xml_path}, got {len(specs)}"
        for label, spec in zip(labels, specs, strict=True):
            total_checked += 1
            allocated = {n for n in (spec.get("nodes") or "").split(",") if n}
            asc_alloc = allocated & asc_set
            if not asc_alloc:
                continue
            starts = [n for n in asc_alloc if NODES[n].get("isAscendancyStart")]
            assert len(starts) == 1, f"{xml_path.name} {label}: expected 1 isAscendancyStart, got {starts}"
            start = starts[0]
            vis: set[str] = {start}
            q: deque[str] = deque([start])
            while q:
                u = q.popleft()
                for v in ADJ[u]:
                    if v in asc_alloc and v not in vis:
                        vis.add(v)
                        q.append(v)
            disconnected = sorted(asc_alloc - vis, key=int)
            assert not disconnected, (
                f"{xml_path.name} {label}: disconnected ascendancy node(s) {disconnected} "
                f"from start {start} ({NODES[start].get('name')})"
            )
    assert total_checked == 20


def test_all_20_stages_zero_shorter_open_attribute_bridges():
    """No shipped stage may contain a strictly-shorter open 1..4-node Attribute bridge (dual-WS safe)."""
    from sebbuild_poe2.core import export_helpers as EH
    from sebbuild_poe2.core import tree_opt_helpers as toh

    id_to_hash = {v: str(k) for k, v in EH.HASH_TO_ID.items()}
    attr_nodes = {
        nid
        for nid, nd in NODES.items()
        if nd.get("isAttribute")
        or nd.get("name") == "Attribute"
        or any("+5 to any" in s for s in (nd.get("stats") or ()))
    }
    asc_set = {
        nid
        for nid, nd in NODES.items()
        if str(nd.get("id") or "").startswith("Ascendancy") or bool(nd.get("isAscendancyStart"))
    }
    non_asc_adj = {nid: [nb for nb in nbs if nb not in asc_set] for nid, nbs in ADJ.items() if nid not in asc_set}
    labels = [*(f"Act_{i}" for i in range(1, 7)), "Early_Endgame", "Mid_Endgame", "Late_Endgame", "Chase"]

    for stage_dir, prefix, root in (
        (P.INVOKER_STAGES_DIR, "Invoker_Dagger", "44683"),
        (P.MAA_STAGES_DIR, "Master_at_Arms_Sword", "50986"),
    ):
        for label in labels:
            doc = json.loads((stage_dir / f"{prefix}_{label}.build").read_text())
            ws: dict[str, int] = {}
            for entry in doc["passives"]:
                h = id_to_hash.get(entry["id"])
                if h and h not in asc_set and h != root:
                    ws[h] = int(entry.get("weapon_set", 0))
            shared = {h for h, w in ws.items() if w == 0}
            w1_only = {h for h, w in ws.items() if w == 1}
            w2_only = {h for h, w in ws.items() if w == 2}
            if w1_only or w2_only:
                violations = toh.audit_open_attribute_bridges(
                    shared, root, non_asc_adj, attr_nodes, max_k=4, dual_sets=(shared | w1_only, shared | w2_only)
                )
            else:
                violations = toh.audit_open_attribute_bridges(shared, root, non_asc_adj, attr_nodes, max_k=4)
            assert not violations, f"{prefix}_{label}: strictly shorter open Attribute bridge(s): {violations[:3]}"


def test_audit_regression_invariants_across_all_20_stages():
    """Targeted regression tests for the multi-model audit findings across both 10-stage packs."""
    # 1. Zero dead Parry cluster nodes (41770, 9441, 5077, 33400) on MAA stages without Parry/Greentusk
    parry_dead = {"41770", "9441", "5077", "33400"}
    maa_doc = json.loads(P.MAA_RESULTS_JSON.read_text())
    for act_i in range(1, 7):
        an = {str(n) for n in maa_doc["campaign_stages"]["acts"][f"act_{act_i}"]["alloc_nodes"]}
        assert not (an & parry_dead), f"MAA Act {act_i} allocated dead Parry nodes: {sorted(an & parry_dead)}"
    for tk in ("early", "mid", "late", "chase"):
        an = {str(n) for n in maa_doc[tk]["alloc_nodes"]}
        use_gt = bool((maa_doc[tk].get("gear_spec") or {}).get("use_ws3_greentusk"))
        if not use_gt:
            assert not (an & parry_dead), f"MAA {tk} allocated dead Parry nodes: {sorted(an & parry_dead)}"

    # 2. Monk XML: tree-granted ascendancy skills emit source="Tree:...", Despair campaign level matches cap,
    #    and every exported Ornate Knife has Item Level >= 77 (base req_lv).
    inv_root = ET.parse(P.INVOKER_POB_DIR / "invoker.xml").getroot()
    despair_caps = {3: 9, 4: 11, 5: 12, 6: 13}
    skill_sets = inv_root.findall("./Skills/SkillSet")
    assert len(skill_sets) == 10
    for idx, sks in enumerate(skill_sets, start=1):
        for sk in sks.findall("Skill"):
            for g in sk.findall("Gem"):
                nm = g.attrib.get("nameSpec", "")
                if nm == "Herald of Chayula":
                    assert sk.attrib.get("source") == "Tree:34817", (
                        f"Stage {idx} Herald of Chayula missing source=Tree:34817"
                    )
                elif nm == "Archon of Chayula":
                    assert sk.attrib.get("source") == "Tree:34567", (
                        f"Stage {idx} Archon of Chayula missing source=Tree:34567"
                    )
                elif nm == "Despair" and idx in despair_caps:
                    assert int(g.attrib["level"]) <= despair_caps[idx], (
                        f"Stage {idx} Despair Lv{g.attrib['level']} exceeds cap {despair_caps[idx]}"
                    )
    for it in inv_root.findall("./Items/Item"):
        txt = it.text or ""
        if "Ornate Knife" in txt:
            ilvl_lines = [ln.strip() for ln in txt.splitlines() if ln.strip().startswith("Item Level:")]
            assert ilvl_lines, "Ornate Knife missing Item Level line"
            ilvl = int(ilvl_lines[0].split(":")[1].strip())
            assert ilvl >= 77, f"Ornate Knife illegal ilvl {ilvl} < req_lv 77"


def test_unified_rare_policy_and_campaign_act_area_level_gating():
    """Enforce realistic rare-gear caps, PoE2 1.0 Act max area-level gating & `mods_json` ilvl/<=0.50 roll legality across BOTH Monk and MAA."""
    from sebbuild_poe2.core import item_model as im
    from sebbuild_poe2.core import roll_policy as rp
    from sebbuild_poe2.invoker import items_base as inv_ib
    from sebbuild_poe2.maa_sword import campaign_opt as maa_co
    from sebbuild_poe2.maa_sword import items_v4 as maa_v4

    def _clean_mod_html(raw: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", str(raw or ""))).strip()

    def _line_matches_mod_legal(
        tables: tuple[str, ...], line: str, *, max_ilvl: int, max_roll_frac: float = 0.50
    ) -> tuple[bool, list[tuple[str, int, str, float]]]:
        """Return `(ok, candidate_matches)` verifying `line` exists in `mods_json` at `Level <= max_ilvl` and `roll <= max_roll_frac`."""
        s = line.strip()
        seen_matches: list[tuple[str, int, str, float]] = []
        for tbl_name in tables:
            tbl = im.load_mod_table(tbl_name)
            for mod_name, entry in tbl.items():
                tmpl = _clean_mod_html(entry.get("str", ""))
                parts = re.split(r"\((\d+(?:\.\d+)?)[—–-](\d+(?:\.\d+)?)\)", tmpl)
                rx = "^"
                ranges: list[tuple[float, float]] = []
                for i, p in enumerate(parts):
                    if i % 3 == 0:
                        rx += re.escape(p)
                    elif i % 3 == 1:
                        ranges.append((float(p), float(parts[i + 1])))
                        rx += r"(\d+(?:\.\d+)?)"
                rx += "$"
                m = re.fullmatch(rx, s)
                if not m:
                    continue
                vals = [float(g) for g in m.groups()]
                if not all(lo - 1e-9 <= v <= hi + 1e-9 for (lo, hi), v in zip(ranges, vals, strict=True)):
                    continue
                positions: list[float] = []
                for (lo, hi), v in zip(ranges, vals, strict=True):
                    if hi > lo + 1e-9:
                        step = rp._infer_roll_step(lo, hi, v)
                        if round((hi - lo) / step) + 1 > 2:
                            positions.append((v - lo) / (hi - lo))
                max_pos = max(positions) if positions else 0.0
                req_lv = int(entry.get("Level", 999))
                seen_matches.append((tbl_name, req_lv, mod_name, round(max_pos, 4)))
                if req_lv <= max_ilvl and max_pos <= max_roll_frac + 1e-6:
                    return True, seen_matches
        return False, seen_matches

    _SLOT_MOD_TABLES: dict[str, tuple[str, ...]] = {
        "Weapon1": ("Daggers",),
        "Offhand1": ("Daggers",),
        "Weapon2": ("Two_Hand_Swords",),
        "BodyArmour1": ("Body_Armours_dex_int", "Body_Armours_str", "Body_Armours_str_dex", "Body_Armours_dex"),
        "Body Armour": ("Body_Armours_dex_int", "Body_Armours_str", "Body_Armours_str_dex", "Body_Armours_dex"),
        "Helm1": ("Body_Armours_dex_int", "Helmets_int", "Helmets_str", "Helmets_str_dex"),
        "Helmet": ("Body_Armours_dex_int", "Helmets_int", "Helmets_str", "Helmets_str_dex"),
        "Gloves1": ("Gloves_dex_int", "Gloves_str", "Gloves_str_dex", "Gloves_dex"),
        "Gloves": ("Gloves_dex_int", "Gloves_str", "Gloves_str_dex", "Gloves_dex"),
        "Boots1": ("Boots_dex_int", "Boots_str", "Boots_str_dex", "Boots_dex"),
        "Boots": ("Boots_dex_int", "Boots_str", "Boots_str_dex", "Boots_dex"),
        "Amulet1": ("Amulets",),
        "Amulet": ("Amulets",),
        "Ring1": ("Rings",),
        "Ring2": ("Rings",),
        "Ring 1": ("Rings",),
        "Ring 2": ("Rings",),
        "Belt1": ("Belts",),
        "Belt": ("Belts",),
    }
    _XML_WEAPON_TABLES: dict[str, tuple[str, ...]] = {
        "Monk XML": ("Daggers",),
        "MAA XML": ("Two_Hand_Swords",),
    }

    def _check_rare(it, tier_name: str, label: str, *, act_cap: int | None = None) -> None:
        if it.rarity != "Rare" or str(it.slot).startswith("Jewel"):
            return
        # Inspect BOTH `it.affixes` AND `it.unique_lines` (`all_explicit_lines()`) so synthetic lines never bypass checks!
        expl = list(it.all_explicit_lines())
        tiers = [int(af.affix_tier) for af in it.affixes if af.affix_tier is not None]
        aff_count = len(it.affixes) + len(it.unique_lines)
        errs = rp.validate_rare_item_policy(
            tier_name,
            slot=it.slot,
            item_name=it.name,
            explicit_lines=expl,
            affix_tiers=tiers,
            affix_mod_count=aff_count,
        )
        assert not errs, f"{label} {it.slot} ({it.name}) rare policy errors: {errs}"
        if tier_name == "campaign":
            assert act_cap is not None
            assert int(it.ilvl) <= act_cap, f"{label} {it.slot} ({it.name}) ilvl={it.ilvl} > Act cap {act_cap}"
            eff_max_ilvl = min(int(it.ilvl), int(act_cap))
            tables = _SLOT_MOD_TABLES[it.slot]
            for ln in expl:
                ok_m, cands_m = _line_matches_mod_legal(tables, ln, max_ilvl=eff_max_ilvl, max_roll_frac=0.50)
                assert ok_m, (
                    f"{label} {it.slot} ({it.name}, ilvl={it.ilvl}, cap={act_cap}) illegal campaign affix line "
                    f"{ln!r} (must satisfy mods_json Level <= {eff_max_ilvl} and roll <= 0.50; matches={cands_m})"
                )

    # 1. Campaign Acts 1-6: every modeled weapon, armour, jewelry, and flask base MUST satisfy
    #    req_lv <= CAMPAIGN_ACT_MAX_AREA_LEVEL[act], ilvl <= act_cap, and mods_json Level/<=0.50 roll legality!
    for act in range(1, 7):
        cap = rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act]
        # Monk campaign (all weapon styles and all legal accessory profiles)
        for ws in ("ele", "phys"):
            for prof in inv_ib.CAMPAIGN_ACCESSORY_PROFILES:
                inv_items, inv_fl = inv_ib.build_campaign_dagger_loadout(act, weapon_style=ws, accessory_profile=prof)
                for it in inv_items:
                    assert it.req_lv <= cap, (
                        f"Monk Act {act} {it.slot} ({it.base_name}) req_lv={it.req_lv} > Act cap {cap}"
                    )
                    _check_rare(it, "campaign", f"Monk Act {act} ({ws}/{prof})", act_cap=cap)
                assert inv_fl["flask"]["req_lv"] <= cap, f"Monk Act {act} flask req_lv exceeds cap {cap}"

        # MAA campaign
        spec = maa_co.CAMPAIGN_STAGE_SPECS[act]
        fl_m = maa_co.CAMPAIGN_FLASKS_BY_ACT[act]
        assert fl_m["life"]["req_lv"] <= cap and fl_m["mana"]["req_lv"] <= cap, f"MAA Act {act} flask exceeds cap {cap}"
        for wb in spec["weapon_candidates"]:
            maa_items = maa_co.build_campaign_gear_set(act, wb, spec["gear_profiles"][0])
            for it in maa_items:
                assert it.req_lv <= cap, f"MAA Act {act} {it.slot} ({it.base_name}) req_lv={it.req_lv} > Act cap {cap}"
                _check_rare(it, "campaign", f"MAA Act {act} ({wb})", act_cap=cap)

    # 1b. Exported PoB2 XML campaign items (Acts 1-6 ItemSets — including ALL jewels, flasks, charms, and rares!)
    #     MUST satisfy ilvl <= act_cap, and every exported campaign rare MUST satisfy mods_json Level & roll <= 0.50!
    for build_lbl, xml_path in (
        ("Monk XML", P.INVOKER_POB_DIR / "invoker.xml"),
        ("MAA XML", P.MAA_POB_DIR / "master_at_arms_sword_10stage.xml"),
    ):
        root_xml = ET.parse(xml_path).getroot()
        item_map = {el.attrib["id"]: (el.text or "") for el in root_xml.findall("./Items/Item")}
        isets = root_xml.findall("./Items/ItemSet")
        for act in range(1, 7):
            cap = rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act]
            iset = isets[act - 1]
            for sl in iset.findall("Slot"):
                sl_name = sl.attrib["name"]
                raw_txt = item_map.get(sl.attrib["itemId"], "")
                lines = [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]
                if not lines:
                    continue
                ilvl_line = next((ln for ln in lines if ln.startswith("Item Level:")), None)
                if ilvl_line is not None:
                    item_ilvl = int(ilvl_line.split(":", 1)[1].strip())
                    assert item_ilvl <= cap, f"{build_lbl} Act {act} {sl_name} ilvl={item_ilvl} > Act cap {cap}"
                if sl_name in ("Weapon 1", "Weapon 2", "Weapon 1 Swap", "Weapon 2 Swap"):
                    slot_tables = _XML_WEAPON_TABLES[build_lbl]
                elif sl_name in _SLOT_MOD_TABLES:
                    slot_tables = _SLOT_MOD_TABLES[sl_name]
                else:
                    continue
                if lines[0] != "Rarity: RARE":
                    continue
                assert ilvl_line is not None, f"{build_lbl} Act {act} {sl_name} missing Item Level line"
                item_ilvl = int(ilvl_line.split(":", 1)[1].strip())
                imp_idx = next((idx for idx, ln in enumerate(lines) if ln.startswith("Implicits:")), None)
                assert imp_idx is not None, f"{build_lbl} Act {act} {sl_name} missing Implicits line"
                n_imps = int(lines[imp_idx].split(":", 1)[1].strip())
                expl_lines = [
                    ln
                    for ln in lines[imp_idx + 1 + n_imps :]
                    if not ln.startswith("{crafted}") and ln not in ("Corrupted", "Sanctified")
                ]
                eff_max_ilvl = min(item_ilvl, cap)
                for ln in expl_lines:
                    ok_m, cands_m = _line_matches_mod_legal(slot_tables, ln, max_ilvl=eff_max_ilvl, max_roll_frac=0.50)
                    assert ok_m, (
                        f"{build_lbl} Act {act} {sl_name} (ilvl={item_ilvl}, cap={cap}) illegal exported campaign mod "
                        f"{ln!r} (requires mods_json Level <= {eff_max_ilvl} and roll <= 0.50; matches={cands_m})"
                    )

    # 2. Early, Mid & Late Endgame rares obey core.roll_policy identically for Monk and MAA
    for tier in ("early", "mid", "late"):
        inv_e = inv_ib.build_dagger_loadout(tier)
        for it in inv_e:
            _check_rare(it, tier, f"Monk {tier}")

        maa_e = maa_v4.build_maa_architecture_items(tier, maa_v4.MaaGearSpec())
        for it in maa_e:
            _check_rare(it, tier, f"MAA {tier}")
