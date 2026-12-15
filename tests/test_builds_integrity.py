"""End-to-end build integrity, PoE2DB legality, topology, and offline reproducibility tests."""

from __future__ import annotations

import functools
import hashlib
import json
import re
import shutil
from collections import defaultdict, deque
from pathlib import Path

import jsonschema
import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P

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
    for fp in P.POE2DB_DIR.glob("*.txt"):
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
    return id_to_sup_name, id_to_skill_file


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
    expected_pts = [19, 35, 55, 69, 79, 88, 98, 108, 115, 119]
    asc_set = {
        "9994",
        "25434",
        "23587",
        "44357",
        "63713",
        "17268",
        "7621",
        "23415",
        "8143",
        "29133",
        "64031",
        "27686",
        "12876",
    }
    monk_start = "44683"
    id_to_sup_name, id_to_skill_file = _load_poe2db_maps()

    prev_reg: set[str] = set()
    prev_travel: dict[str, str] = {}
    for idx, fn in enumerate(stages):
        fp = P.INVOKER_STAGES_DIR / fn
        assert fp.exists(), f"Missing {fp}"
        doc = json.loads(fp.read_text())
        jsonschema.validate(doc, SCHEMA)
        assert doc["description"].count("{") == doc["description"].count("}")

        cur_travel = {
            ID2NID[x["id"]]: x["additional_text"]
            for x in doc["passives"]
            if (x.get("additional_text") or "").startswith("Select ")
        }
        if idx > 0:
            flips = [nid for nid, lbl in prev_travel.items() if nid in cur_travel and cur_travel[nid] != lbl]
            if idx == 6:
                # Act 6 -> Early: exact mathematical minimum 4 Str->Int travel swaps once Heavy Belt + Amber Amulet cover Str
                assert len(flips) == 4, f"{fn} expected exactly 4 travel flips from Act 6, got {len(flips)}: {flips}"
                for nid in flips:
                    assert prev_travel[nid] == "Select Strength (+5 Str)", (
                        f"{fn} flip on {nid} started as {prev_travel[nid]!r}, expected Strength"
                    )
                    assert cur_travel[nid] == "Select Intelligence (+5 Int)", (
                        f"{fn} flip on {nid} ended as {cur_travel[nid]!r}, expected Intelligence"
                    )
            else:
                assert not flips, f"{fn} has non-monotonic travel attribute flips: {flips}"
        prev_travel = cur_travel

        reg_nids = [ID2NID[x["id"]] for x in doc["passives"] if ID2NID[x["id"]] not in asc_set]
        assert len(reg_nids) == expected_pts[idx], f"{fn}: {len(reg_nids)} != {expected_pts[idx]}"
        assert prev_reg < set(reg_nids), f"{fn} is not a strict superset of previous stage"
        prev_reg = set(reg_nids)

        # Connected base tree must have Cycles == 0; any disconnected nodes must be legally unlocked
        # by an equipped From Nothing or Controlled Metamorphosis jewel in this stage's passives!
        reg_set = set(reg_nids)
        conn_nset: set[str] = {monk_start}
        dq: deque[str] = deque([monk_start])
        while dq:
            u = dq.popleft()
            for v in ADJ[u]:
                if v in reg_set and v not in conn_nset:
                    conn_nset.add(v)
                    dq.append(v)
        edges = sum(1 for u in conn_nset for v in ADJ[u] if v in conn_nset and int(u) < int(v))
        assert edges - len(conn_nset) + 1 == 0, f"{fn} has passive tree cycle(s)"

        disc_nids = sorted(reg_set - (conn_nset - {monk_start}), key=int)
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
            sfile = (
                P.POE2DB_DIR / "Dagger_Stab.txt"
                if sid == "Metadata/Items/Gem/SkillGemPlayerDefaultDaggerDagger"
                else id_to_skill_file[sid]
            )
            stxt = sfile.read_text(errors="ignore")
            for sup in sk["support_skills"]:
                uid = sup["id"]
                if "Dialla" in uid:
                    continue
                assert id_to_sup_name[uid] in stxt, f"Illegal support {uid} on {sid} in {fn}"

    # Verify Chase Body Armour & Helmet include ALL resistance lines (no [:6] truncation!)
    chase = json.loads((P.INVOKER_STAGES_DIR / "Invoker_Dagger_Chase.build").read_text())
    body = next(s["additional_text"] for s in chase["inventory_slots"] if s["inventory_id"] == "BodyArmour1")
    helm = next(s["additional_text"] for s in chase["inventory_slots"] if s["inventory_id"] == "Helm1")
    assert "Fire Resistance" in body and "Cold Resistance" in body and "Chaos Resistance" in body
    assert "Chaos Resistance" in helm


def test_maa_pack_schema_zh_clean_and_legality():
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

    for fn in stages:
        fp = P.MAA_STAGES_DIR / fn
        assert fp.exists(), f"Missing {fp}"
        raw = fp.read_text()
        doc = json.loads(raw)
        jsonschema.validate(doc, SCHEMA)
        assert doc["description"].count("{") == doc["description"].count("}")
        assert "擴散" not in raw, f"False Ruin splash claim in {fn}"

        plain = re.sub(r"<[^>]+>", "", doc["description"])
        leaked = [w for w in re.findall(r"[A-Za-z]+", plain) if w not in ("I", "II", "III")]
        assert not leaked, f"English leakage in {fn} description: {leaked}"

        for sk in doc["skills"]:
            sid = sk["id"]
            if sid == "Metadata/Items/Gem/SkillGemPlayerDefault2HSword":
                sfile = P.POE2DB_DIR / "Sword_Slash.txt"
            else:
                sfile = id_to_skill_file[sid]
            stxt = sfile.read_text(errors="ignore")
            for sup in sk["support_skills"]:
                uid = sup["id"]
                if "Dialla" in uid:
                    continue
                assert id_to_sup_name[uid] in stxt, f"Illegal support {uid} on {sid} in {fn}"


def test_offline_rebuilds_are_deterministic_maa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sebbuild_poe2.cli import main as cli_main
<<<<<<< HEAD
    from sebbuild_poe2.maa_sword import builder as maa_builder

    committed_maa_stages = sorted(P.MAA_STAGES_DIR.glob("*.build"))
    assert len(committed_maa_stages) == 10
=======
    from sebbuild_poe2.invoker import builder as inv_builder

    committed_inv_stages = sorted(P.INVOKER_STAGES_DIR.glob("*.build"))
    assert len(committed_inv_stages) == 10
>>>>>>> 3b250b3 (Refactor MAA sword engine onto centralized core/ with PoE2 1.0 mechanics fixes and Boss/Clear split)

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


def test_offline_rebuild_invoker_runs_and_validates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Invoker offline rebuild itself MUST succeed cleanly, pass Draft 2020-12 schema, balanced braces & XML gate."""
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


@pytest.mark.xfail(strict=True, reason="Pending PR #22 Invoker v10.0.0 rebuild (hash parity vs committed v9.0.0)")
def test_offline_rebuilds_are_deterministic_invoker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    committed_inv_stages = sorted(P.INVOKER_STAGES_DIR.glob("*.build"))
    tmp_inv_root, tmp_inv_stages, tmp_inv_pob = _run_invoker_offline_rebuild(tmp_path, monkeypatch)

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


@pytest.mark.xfail(strict=True, reason="Pending PR #23 MAA v9.0.0 rebuild")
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
