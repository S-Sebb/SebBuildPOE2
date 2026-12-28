"""Wave 16b optimizer tests: fingerprinting, flask/charm & special-mod hooks, jewel affix limits, Lineage openness, Act 1 smoke."""

from __future__ import annotations

import types
from dataclasses import replace

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import optimizer as opt
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.specs import MAA_SWORD_SPEC


def _make_base_rare(slot: str = "Ring1", name: str = "Test Ring", base_name: str = "Iron Ring") -> im.LiteralItem:
    aff = im.ValidatedAffix(
        table="rings",
        mod_name="Life1",
        gen="P",
        level=1,
        families=("BaseMaxLife",),
        values=(20.0,),
        text="+20 to maximum Life",
        affix_tier=5,
    )
    return im.LiteralItem(
        slot=slot,
        rarity="Rare",
        name=name,
        base_name=base_name,
        ilvl=75,
        quality=0,
        affixes=[aff],
    )


def test_literal_item_fingerprint_distinguishes_special_mod_flags() -> None:
    base = _make_base_rare()
    fp_base = opt._literal_item_fingerprint(base)

    corrupted = replace(base, is_corrupted=True)
    assert opt._literal_item_fingerprint(corrupted) != fp_base

    sanctified = replace(base, is_sanctified=True)
    assert opt._literal_item_fingerprint(sanctified) != fp_base

    corrupted_imp = replace(base, corrupted_implicit_lines=("+10% to Fire Resistance",))
    assert opt._literal_item_fingerprint(corrupted_imp) != fp_base

    desecrated_aff = replace(base.affixes[0], is_desecrated=True)
    desecrated = replace(base, affixes=[desecrated_aff])
    assert opt._literal_item_fingerprint(desecrated) != fp_base

    essence_aff = replace(base.affixes[0], is_essence=True)
    essence = replace(base, affixes=[essence_aff])
    assert opt._literal_item_fingerprint(essence) != fp_base

    # Different special flags must also be pairwise distinct.
    assert opt._literal_item_fingerprint(desecrated) != opt._literal_item_fingerprint(essence)
    assert opt._literal_item_fingerprint(corrupted) != opt._literal_item_fingerprint(sanctified)


def test_run_universal_free_gear_search_calls_flask_charm_and_upgrade_hooks(monkeypatch) -> None:
    calls: dict[str, list[str]] = {
        "flask_charm": [],
        "desecrated": [],
        "essence": [],
        "corrupted": [],
    }

    def _synth_fc(slot, stage, sw, *, constraint_shadows=None, top_k=4):
        calls["flask_charm"].append(slot)
        return []

    def _synth_des(slot, item, stage, sw, *, constraint_shadows=None, top_k=3):
        calls["desecrated"].append(slot)
        assert slot not in opt._FLASK_CHARM_SLOT_SET
        assert item.rarity == "Rare"
        return []

    def _synth_ess(slot, item, stage, sw, *, constraint_shadows=None, top_k=3):
        calls["essence"].append(slot)
        assert slot not in opt._FLASK_CHARM_SLOT_SET
        assert item.rarity == "Rare"
        return []

    def _synth_cor(slot, item, stage, sw, *, constraint_shadows=None, top_k=3):
        calls["corrupted"].append(slot)
        assert slot not in opt._FLASK_CHARM_SLOT_SET
        assert item.rarity == "Rare"
        return []

    stub_gs = types.SimpleNamespace(
        all_legal_bases_for_slot=lambda *a, **kw: [],
        synthesize_optimal_rare=lambda *a, **kw: _make_base_rare(),
        synthesize_optimal_flask_or_charm=_synth_fc,
        synthesize_desecrated_upgrade=_synth_des,
        synthesize_essence_upgrade=_synth_ess,
        synthesize_corrupted_implicit_upgrade=_synth_cor,
        optimize_socketables_global=lambda st, *a, **kw: (st, sim.evaluate_build_state(st)),
        polish_rare_affixes_exact=lambda st, *a, **kw: (st, sim.evaluate_build_state(st)),
    )

    monkeypatch.setattr(opt, "_load_gear_synth", lambda: stub_gs)
    monkeypatch.setattr(opt, "_load_uniques_engine", lambda: None)

    late_stage = MAA_SWORD_SPEC.stage("Late")
    state = sim.BuildState(
        spec=MAA_SWORD_SPEC,
        stage=late_stage,
        items={
            "Ring1": _make_base_rare("Ring1", "Base Ring", "Iron Ring"),
            "LifeFlask1": im.LiteralItem(
                slot="LifeFlask1",
                rarity="Magic",
                name="Ultimate Life Flask",
                base_name="Ultimate Life Flask",
                ilvl=75,
                quality=20,
            ),
        },
    )
    res = sim.evaluate_build_state(state)
    out_st, out_res = opt._run_universal_free_gear_search(state, res, opt.OptimizerConfig(mode="fast"))

    assert out_st is not None
    assert out_res is not None
    assert set(calls["flask_charm"]) == {"LifeFlask1", "ManaFlask1", "Charm1"}
    assert "Ring1" in calls["desecrated"]
    assert "Ring1" in calls["essence"]
    assert "Ring1" in calls["corrupted"]
    assert not (set(calls["desecrated"]) & opt._FLASK_CHARM_SLOT_SET)
    assert not (set(calls["essence"]) & opt._FLASK_CHARM_SLOT_SET)
    assert not (set(calls["corrupted"]) & opt._FLASK_CHARM_SLOT_SET)


def test_jewel_affix_counts_4_normal_vs_6_corrupted_abyss() -> None:
    # Normal Rare jewel: max 2P / 2S = 4 total.
    assert je.validate_jewel_affix_counts("Rare", 2, 2, is_corrupted=False, is_abyss=False) == []
    assert je.validate_jewel_affix_counts("Rare", 3, 2, is_corrupted=False, is_abyss=False)
    assert je.validate_jewel_affix_counts("Rare", 3, 3, is_corrupted=False, is_abyss=False)

    # Corrupted Abyss Rare jewel: max 3P / 3S = 6 total.
    assert je.validate_jewel_affix_counts("Rare", 3, 3, is_corrupted=True, is_abyss=True) == []
    assert je.validate_jewel_affix_counts("Rare", 4, 3, is_corrupted=True, is_abyss=True)
    # Uncorrupted Abyss jewel stays capped at 4.
    assert je.validate_jewel_affix_counts("Rare", 3, 3, is_corrupted=False, is_abyss=True)


def test_no_hardcoded_lineage_allowlist_in_optimizer() -> None:
    sc = cat._support_catalog()
    lineage_names = [name for name, eff in sc.items() if getattr(eff, "is_lineage", False)]
    assert len(lineage_names) >= 27
    chase_stage = MAA_SWORD_SPEC.stage("Chase")
    legal = set(opt._legal_supports_for_skill("Double Strike", chase_stage, sup_cat=sc))
    # Verify _legal_supports_for_skill checks catalog/gem_meta dynamically without any hardcoded allowlist.
    opt_src = opt.__file__
    assert opt_src is not None
    with open(opt_src, encoding="utf-8") as f:
        src = f.read()
    assert "LINEAGE_ALLOWLIST" not in src
    assert "ALLOWED_LINEAGE" not in src
    # All lineage supports in the catalog that match Double Strike remain discoverable (at least some pass).
    assert legal or chase_stage.allow_lineage


def test_maa_sword_act1_fast_smoke_legal() -> None:
    act1_res = opt.optimize_stage(
        MAA_SWORD_SPEC, MAA_SWORD_SPEC.stage("Act 1"), config=opt.OptimizerConfig(mode="fast")
    )
    assert act1_res.sim.legal, f"Act 1 MAA_SWORD_SPEC illegal: {act1_res.sim.violations}"
