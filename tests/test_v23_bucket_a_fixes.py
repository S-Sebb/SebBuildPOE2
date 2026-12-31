"""Wave 23 Bucket A regression tests: mod families, sanctification, zh-TW tags, 1.0.1 data & PoB2 0.28.1."""

from __future__ import annotations

import functools
import re

from sebbuild_poe2.core import campaign_choices as cc_mod
from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import roll_policy as rp
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import get_build_spec


def _mk_affix(
    name: str,
    gen: str,
    families: tuple[str, ...],
    text: str,
    *,
    values: tuple[float, ...] = (20.0,),
    is_desecrated: bool = False,
    is_essence: bool = False,
) -> im.ValidatedAffix:
    return im.ValidatedAffix(
        table="test",
        mod_name=name,
        gen=gen,
        level=75,
        families=families,
        values=values,
        text=text,
        affix_tier=1,
        is_desecrated=is_desecrated,
        is_essence=is_essence,
        tags=(),
    )


def test_canonical_mod_family_collision_and_zero_false_positives() -> None:
    # Illegal: natural IncreasedAttackSpeed + Essence LocalIncreasedAttackSpeed on same side.
    dup_as = [
        _mk_affix("ofInfamy", "suffix", ("IncreasedAttackSpeed",), "24% increased Attack Speed", values=(24.0,)),
        _mk_affix(
            "LocalIncreasedAttackSpeed7",
            "suffix",
            ("LocalIncreasedAttackSpeed",),
            "24% increased Attack Speed",
            values=(24.0,),
            is_essence=True,
        ),
    ]
    errs_as = rp.validate_affix_family_exclusivity(dup_as)
    assert errs_as, "Expected collision between IncreasedAttackSpeed and LocalIncreasedAttackSpeed"

    # Illegal: Amulet +3 Melee Skills + Ulaman +1 all Skills (both IncreaseSocketedGemLevel).
    dup_gem = [
        _mk_affix(
            "ofBattle", "suffix", ("IncreaseSocketedGemLevel",), "+3 to Level of all Melee Skills", values=(3.0,)
        ),
        _mk_affix(
            "AbyssModAmuletUlamanSuffixGlobalLevelOfSkillGems",
            "suffix",
            ("GlobalSkillGemLevel",),
            "+1 to Level of all Skills",
            values=(1.0,),
            is_desecrated=True,
        ),
    ]
    errs_gem = rp.validate_affix_family_exclusivity(dup_gem)
    assert errs_gem, "Expected collision between IncreaseSocketedGemLevel and GlobalSkillGemLevel"

    # Allowed: Prefix + Suffix IIR (distinct PoE2 1.0 ModFamilyList names) must NOT collide.
    iir_both_sides = [
        _mk_affix("Dragons", "prefix", ("ItemFoundRarityIncreasePrefix",), "25% increased Rarity of Items found"),
        _mk_affix("ofExcavation", "suffix", ("ItemFoundRarityIncrease",), "22% increased Rarity of Items found"),
    ]
    assert rp.validate_affix_family_exclusivity(iir_both_sides) == []


def test_gear_synth_respects_is_sanctified_guards() -> None:
    spec = get_build_spec("maa_sword")
    chase = next(s for s in spec.stages if s.tier == "chase")
    bdef = cat.get_base_def("Honed Dagger")
    base_it = gs.synthesize_optimal_rare(
        "Weapon1",
        bdef,
        chase,
        {"pdps": 1.0, "inc_as": 1.0},
        constraint_shadows={},
    )
    assert base_it is not None
    base_it.is_sanctified = True
    assert gs.synthesize_desecrated_upgrade("Weapon1", base_it, chase, {"pdps": 1.0}) == []
    assert gs.synthesize_essence_upgrade("Weapon1", base_it, chase, {"pdps": 1.0}) == []
    assert gs.synthesize_combined_special_upgrades("Weapon1", base_it, chase, {"pdps": 1.0}) == []


def test_zh_tw_travel_labels_have_pob2_rgb_tags_and_strip_cleanly() -> None:
    for attr in ("str", "dex", "int"):
        lbl = se.DEFAULT_TRAVEL_LABELS_ZH_TW[attr]
        assert "<rgb(" in lbl and ")>{" in lbl, f"Missing PoB2 <rgb(...)> tag in {lbl!r}"
        stripped = re.sub(r"<[^>]+>", "", lbl)
        assert stripped.strip()


def test_grand_spectrum_over_limit_produces_violation() -> None:
    spec = get_build_spec("maa_sword")
    chase = next(s for s in spec.stages if s.tier == "chase")
    geom = je.get_default_geometry()
    sockets = sorted(geom.regular_jewel_sockets - je.ALL_SINISTER_JEWEL_SOCKET_IDS)[:4]
    st = sim.BuildState(
        spec=spec,
        stage=chase,
        ascendancy_id=spec.allowed_ascendancies[0],
        shared_nodes=tuple(sockets),
        jewels={sid: je.GrandSpectrumJewel(socket_nid=sid, variant="ruby") for sid in sockets},
    )
    res = sim.evaluate_build_state(st, relax_attrs=True)
    assert any("Grand Spectrum" in v or "grand spectrum" in v.lower() for v in res.violations)


def test_economy_clear_caches_clears_all_lru_caches() -> None:
    # Touch several cached helpers so their currsize > 0, then verify clear_caches resets ALL lru_cache functions.
    econ.load_market_snapshot()
    econ._load_market_unique_prices()
    econ._load_market_unique_jewel_prices()
    econ._load_market_essence_prices()
    econ.clear_caches()
    lru_fns = [obj for obj in vars(econ).values() if isinstance(obj, functools._lru_cache_wrapper)]
    assert len(lru_fns) >= 20
    for fn in lru_fns:
        assert fn.cache_info().currsize == 0, f"{fn.__name__} was not cleared by economy.clear_caches()"


def test_poe2_101_tree_deltas_and_baryanic_leylines() -> None:
    nodes = tg.load_raw_tree()["nodes"]
    s37778 = " ".join(nodes["37778"].get("stats") or ()).lower().replace("[", "").replace("]", "")
    assert "increased spirit reservation efficiency" in s37778
    s4367 = " ".join(nodes["4367"].get("stats") or ()).lower()
    assert "2 owl feathers" in s4367
    assert "11184" in nodes
    assert "11184" in je.ALL_SINISTER_JEWEL_SOCKET_IDS
    assert je.BARYANIC_LEYLINES_TIME_LOST_BASE_RADII["large"][1] > je.CIRCLE_BASE_RADII["large"][1]


def test_pob2_0281_quest_reward_nodes_and_overrides() -> None:
    cc = mech.CampaignChoices()
    q_nodes_end, q_vars_end = cc_mod.pob2_quest_reward_nodes_and_overrides(None, cc)
    q_nodes_a6, q_vars_a6 = cc_mod.pob2_quest_reward_nodes_and_overrides(6, cc)
    assert q_nodes_end == q_nodes_a6
    assert q_vars_end == q_vars_a6
    assert len(q_nodes_end) == 16
    assert len(q_vars_end) == 7
    # Ensure all 16 quest reward nodes exist in tree-1.0.0.json.
    raw_nodes = tg.load_raw_tree()["nodes"]
    for nid in q_nodes_end:
        assert str(nid) in raw_nodes, f"Quest reward node {nid} missing from tree-1.0.0.json"
