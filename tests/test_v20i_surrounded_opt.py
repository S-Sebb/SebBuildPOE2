"""Tests for Wave v20i-3: Surrounded gear_synth, optimizer Step 2d basin probe, and PoB2 export."""

from __future__ import annotations

import inspect
import os
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import pob_ehp
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import export, specs
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import optimizer as opt

_HAS_LIVE_POB2 = bool(os.environ.get(pob_ehp.ENV_POB2_SRC, "").strip())


def test_gear_synth_surrounded_canonical_weights_and_bucket_champions() -> None:
    assert gs._PROBE_TO_CANONICAL_WEIGHTS["inc_atk_while_surrounded"] == (
        "inc_attack_dmg_surrounded",
        "inc_atk_while_surrounded",
    )
    assert gs._PROBE_TO_CANONICAL_WEIGHTS["inc_as_while_surrounded"] == ("inc_as_while_surrounded",)
    assert "inc_attack_dmg_surrounded" in gs._STAT_BUCKET_CHAMPION_KEYS
    assert "inc_atk_while_surrounded" in gs._STAT_BUCKET_CHAMPION_KEYS
    assert "inc_as_while_surrounded" in gs._STAT_BUCKET_CHAMPION_KEYS

    proj = gs._project_stat_weights({"inc_atk_while_surrounded": 0.04, "inc_as_while_surrounded": 0.03})
    assert proj["inc_attack_dmg_surrounded"] == pytest.approx(0.04)
    assert proj["inc_atk_while_surrounded"] == pytest.approx(0.04)
    assert proj["inc_as_while_surrounded"] == pytest.approx(0.03)


def test_gear_synth_amanamu_desecrated_sword_mod_synthesized() -> None:
    stage = specs.MAA_SWORD_SPEC.stage("Chase")
    weaps = cat.legal_weapon_bases(
        specs.MAA_SWORD_SPEC.allowed_weapon_classes,
        min(stage.ilvl_cap, stage.char_lv),
        stage=stage,
    )
    sword_base = next(w.base_name for w in weaps if w.item_class == "Two Hand Swords")
    base_sword = opt._build_stage_rare_item("Weapon1", sword_base, stage, "ar", weapon_style="phys_crit")
    upgrades = gs.synthesize_desecrated_upgrade(
        "Weapon1",
        base_sword,
        stage,
        stat_weights={"inc_atk_while_surrounded": 0.25},
        top_k=5,
    )
    assert upgrades, "Expected Amanamu desecrated sword upgrade when inc_atk_while_surrounded has gradient"
    assert any(
        "increased Attack Damage while Surrounded" in aff.text and getattr(aff, "is_desecrated", False)
        for it in upgrades
        for aff in it.affixes
    )


def test_optimizer_probe_deltas_support_rank_and_no_hardcoded_worldcutter() -> None:
    deltas = dict(opt._STAT_PROBE_DELTAS)
    assert deltas["inc_atk_while_surrounded"] == pytest.approx(40.0)
    assert deltas["inc_as_while_surrounded"] == pytest.approx(15.0)

    src_active = inspect.getsource(opt._optimize_active_skills)
    assert '"Worldcutter"' not in src_active
    assert "'Worldcutter'" not in src_active

    # Verify _sup_static_rank rewards Defy I / Defy II flags cleanly (independent of catalog timing).
    fake_cat = {
        "Defy I": cat.SupportEffect(
            name="Defy I",
            tier=1,
            extra_fields={"lucky_hits_while_surrounded": True},
        ),
        "Defy II": cat.SupportEffect(
            name="Defy II",
            tier=2,
            extra_fields={
                "lucky_hits_while_surrounded": True,
                "usable_without_mana_while_surrounded": True,
            },
        ),
    }
    r1_off = opt._sup_static_rank(fake_cat, "Defy I", surrounded_active=False, mana_tight=False)
    r2_off = opt._sup_static_rank(fake_cat, "Defy II", surrounded_active=False, mana_tight=False)
    r1_on = opt._sup_static_rank(fake_cat, "Defy I", surrounded_active=True, mana_tight=False)
    r2_on = opt._sup_static_rank(fake_cat, "Defy II", surrounded_active=True, mana_tight=False)
    r2_tight = opt._sup_static_rank(fake_cat, "Defy II", surrounded_active=True, mana_tight=True)
    assert r2_off > r1_off > 0.0
    assert r1_on > r1_off
    assert r2_on > r1_on
    assert r2_tight > r2_on


def test_optimize_anoint_includes_surrounded_priority_keys() -> None:
    src_anoint = inspect.getsource(opt._optimize_anoint)
    for key in (
        "inc_atk_while_surrounded",
        "inc_as_while_surrounded",
        "move_speed_while_surrounded",
        "life_regen_pct_while_surrounded",
    ):
        assert f'"{key}"' in src_anoint


def test_step_2d_safe_when_constricting_command_unavailable_or_only_3_fewer() -> None:
    spec = specs.MAA_SWORD_SPEC
    stage = spec.stage("Late")
    cfg = opt.OptimizerConfig.fast()
    _st, _g, _ns, _arch = opt._make_seed_state(spec, stage, None, cfg)
    helm_3 = im.LiteralItem(
        slot="Helm1",
        name="Constricting Command",
        base_name="Viper Cap",
        rarity="Unique",
        ilvl=75,
        quality=20,
        computed_global={"surrounded_fewer_enemies": 3.0},
    )

    class _FakeUE:
        @staticmethod
        def prescreen_uniques_for_slot(*args, **kwargs):
            return []

        @staticmethod
        def synthesize_unique_variants(*args, **kwargs):
            return [(helm_3, 5.0, {"variant_id": "base_3fewer"})]

    # When uniques_engine returns only -3 (or empty), Step 2d must not crash and keeps the incumbent intact.
    with patch.object(opt, "_load_uniques_engine", return_value=_FakeUE()):
        res = opt.optimize_stage(spec, stage, config=cfg)
        assert res.sim.legal or res.state.items.get("Helm1") is not None
        cur_helm = res.state.items.get("Helm1")
        assert cur_helm is None or cur_helm.name != "Constricting Command"

    with patch.object(opt, "_load_uniques_engine", return_value=None):
        res_none = opt.optimize_stage(spec, stage, config=cfg)
        assert res_none.state.items.get("Helm1") is not None

    # Verify Step 2d source guards exist and enforce strict adoption & Helm1 pinning.
    src_opt_stage = inspect.getsource(opt.optimize_stage)
    assert "2d. Surrounded Basin Probe" in src_opt_stage
    assert "pinned_slots=_pin_helm_2d" in src_opt_stage
    assert "surrounded_fewer_enemies" in src_opt_stage
    assert "_whole_build_cost_within_budget(s_st, stage)" in src_opt_stage
    assert "_respec_exceeded(s_st)" in src_opt_stage


def test_export_zh_tw_surrounded_and_defy_formatting() -> None:
    export._load_zh_tw_dictionary.cache_clear()
    assert export._loc_unique("Constricting Command", "zh_TW") == "限制之令"
    assert export._loc_support("Defy I", "zh_TW") == "違抗 I"
    assert export._loc_support("Defy II", "zh_TW") == "違抗 II"
    assert (
        export._loc_mod_line("Require 4 fewer enemies to be Surrounded", "zh_TW") == "視為被包圍的敵人需求數量減少4個"
    )
    assert export._loc_mod_line("24% increased Attack Damage while Surrounded", "zh_TW") == "被包圍時，增加24%攻擊傷害"
    assert export._loc_mod_line("-24% reduced Attack Damage while Surrounded", "zh_TW") == "被包圍時，增加24%攻擊傷害"
    assert export._loc_mod_line("24% reduced Attack Damage while Surrounded", "zh_TW") == "被包圍時，減少24%攻擊傷害"
    assert (
        export._loc_mod_line("Regenerate 1.5% of maximum Life per second while Surrounded", "zh_TW")
        == "被包圍時，每秒回復1.5%生命"
    )
    assert export._loc_mod_line("40% increased Surrounded Area of Effect", "zh_TW") == "增加40%被包圍的範圍效果"


def _build_surrounded_test_xml(fewer_n: int, *, with_defy_ii: bool = True, anoint_name: str = "Frantic Fighter") -> str:
    helm_txt = "\n".join(
        [
            "Rarity: UNIQUE",
            "Constricting Command",
            "Viper Cap",
            "Quality: 20",
            "Sockets: S",
            "Item Level: 80",
            "+100 to maximum Life",
            "+12 to all Attributes",
            "10 Life Regeneration per second",
            f"Require {fewer_n} fewer enemies to be Surrounded",
        ]
    )
    weap_txt = "Rarity: RARE\nTest Blade\nFlamberge\nQuality: 20\nItem Level: 80\n120% increased Physical Damage"
    amu_txt = "\n".join(
        [
            "Rarity: RARE",
            "Test Amulet",
            "Gold Amulet",
            "Item Level: 80",
            f"Allocates {anoint_name}",
            "+60 to maximum Life",
            "+80 to Strength",
            "+80 to Dexterity",
        ]
    )
    stage_spec = se.PobStageSpec(
        title="Surrounded Test",
        char_level=85,
        class_id=4,
        ascend_class_id=1,
        nodes=["50986"],
        skills=[
            se.PobSkillSpec(
                name="Cyclone",
                level=18,
                supports=("Defy II",) if with_defy_ii else (),
                weapon_sets=frozenset({1, 2}),
                enabled=True,
            )
        ],
        items_by_slot={"Weapon 1": weap_txt, "Helmet": helm_txt, "Amulet": amu_txt},
    )
    return se.build_pob2_xml_with_weapon_sets(
        [stage_spec],
        class_name="Duelist",
        ascend_class_name="Master at Arms",
        resistance_penalty=-60,
        validate=False,
    )


@pytest.mark.skipif(not _HAS_LIVE_POB2, reason=f"{pob_ehp.ENV_POB2_SRC} not set")
def test_live_pob2_surrounded_4_fewer_activates_and_3_fewer_does_not(tmp_path: Path) -> None:
    pob_src, luajit_path = pob_ehp._resolve_pob2_runtime()
    xml_4 = tmp_path / "surr_4.xml"
    xml_3 = tmp_path / "surr_3.xml"
    xml_4.write_text(_build_surrounded_test_xml(4, with_defy_ii=True), encoding="utf-8")
    xml_3.write_text(_build_surrounded_test_xml(3, with_defy_ii=True), encoding="utf-8")

    probe_lua = tmp_path / "probe_surr.lua"
    probe_lua.write_text(
        textwrap.dedent(
            """
            local xmlPath = assert(arg[1], "missing xmlPath")
            dofile("HeadlessWrapper.lua")
            local fh = assert(io.open(xmlPath, "r"))
            local xmlText = fh:read("*a")
            fh:close()
            loadBuildFromXML(xmlText, "surr_probe")
            runCallback("OnFrame")
            local env = build.calcsTab.mainEnv
            local out = build.calcsTab.mainOutput
            local cond = env.player.modDB.conditions["Surrounded"]
            local dps = tonumber(out.CombinedDPS or out.TotalDPS or 0) or 0
            local smin = tonumber(env.player.modDB:Sum("BASE", nil, "SurroundedMinimum") or 0) or 0
            local srad = tonumber(out.SurroundedRadius or 0) or 0
            local edist = tonumber(env.player.modDB:Sum("BASE", nil, "Multiplier:enemyDistance") or 0) or 0
            print(string.format("SURROUNDED=%s DPS=%.2f SMIN=%.1f SRAD=%.1f EDIST=%.1f", tostring(cond == true), dps, smin, srad, edist))
            """
        ).strip()
        + "\n",
        encoding="utf-8",
    )

    def _run_probe(xml_p: Path) -> tuple[bool, float]:
        proc = subprocess.run(
            [str(luajit_path), str(probe_lua), str(xml_p)],
            cwd=str(pob_src),
            env=pob_ehp._build_lua_env(pob_src),
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        for ln in proc.stdout.splitlines():
            if ln.startswith("SURROUNDED="):
                parts = dict(tok.split("=", 1) for tok in ln.split())
                return parts["SURROUNDED"] == "true", float(parts["DPS"])
        raise AssertionError(f"Missing SURROUNDED output:\nSTDOUT={proc.stdout}\nSTDERR={proc.stderr}")

    s4, dps4 = _run_probe(xml_4)
    s3, dps3 = _run_probe(xml_3)
    assert s4 is True, f"Expected Require 4 fewer enemies to activate Condition:Surrounded, got s4={s4}"
    assert s3 is False, f"Expected Require 3 fewer enemies NOT to activate Condition:Surrounded, got s3={s3}"
    assert dps4 > dps3, f"Expected Surrounded -4 DPS ({dps4}) > -3 DPS ({dps3})"
