"""Regression tests for the deterministic jewel obtainability policy.

An exact-notable-combination Megalomaniac (drops Corrupted & identified; 958 anointable notables ->
C(958, 2) = 458,403 pairs, C(958, 3) = 146,077,756 triples) is unobtainable and must never be
generated, selected, or published unless verified market listing evidence exists for that exact
combination (``core.jewel_engine.VERIFIED_JEWEL_MARKET_EVIDENCE`` is currently empty).
"""

from __future__ import annotations

import json

import pytest

from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import paths as P
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.core import validators as val
from sebbuild_poe2.invoker import budget as inv_budget
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.maa_sword import engine as maa_eng
from sebbuild_poe2.maa_sword import optimizer as maa_opt


def _sample_socket(geom: je.PassiveTreeGeometry) -> str:
    return next(nid for nid in sorted(geom.nodes, key=int) if geom.is_regular_jewel_socket(nid))


def test_megalomaniac_blocked_without_market_evidence_and_allowed_with_it():
    geom = je.get_default_geometry()
    sid = _sample_socket(geom)
    assert dict(je.VERIFIED_JEWEL_MARKET_EVIDENCE) == {}

    pair = je.MegalomaniacJewel(("Blazing Arms", "Unexpected Finesse"), sid)
    swapped = je.MegalomaniacJewel(("Unexpected Finesse", "Blazing Arms"), sid)
    triple = je.MegalomaniacJewel(("Grace of the Ancestors", "Acceleration", "Battle Fever"), sid)

    # Canonical key is order-independent and matches node IDs.
    k_pair = je.jewel_exact_roll_key(pair, geom=geom)
    assert k_pair is not None and k_pair[0] == "megalomaniac" and len(k_pair[1]) == 2
    assert je.jewel_exact_roll_key(swapped, geom=geom) == k_pair
    by_id = je.MegalomaniacJewel(k_pair[1], sid)
    assert je.jewel_exact_roll_key(by_id, geom=geom) == k_pair

    # Without market evidence, all tiers & validators reject exact-combo Megalomaniacs.
    for jw in (pair, swapped, by_id, triple):
        errs = je.validate_jewel_obtainability(jw, geom=geom)
        assert errs and "unobtainable" in errs[0].lower()
        assert not je.is_jewel_obtainable(jw, geom=geom)
        for tier in ("early", "mid", "late", "chase"):
            assert not je.is_jewel_legal_for_tier(jw, tier, geom=geom)

    rep = je.validate_jewel_loadout([pair], "chase", [sid], geom)
    assert not rep.valid and any("unobtainable" in e.lower() for e in rep.errors)

    pub_errs = val.validate_jewel_loadout_publication([pair], "chase", [sid], geom=geom)
    assert any("unobtainable" in e.lower() for e in pub_errs)

    # Zero-listing evidence still rejects; >=1 listing evidence unlocks only the matching canonical combo.
    zero_ev = {k_pair: je.ExactRollMarketEvidence(listing_count=0)}
    assert not je.is_jewel_obtainable(pair, geom=geom, market_evidence=zero_ev)

    live_ev = {k_pair: je.ExactRollMarketEvidence(listing_count=2, price_div=5.0, snapshot_date="2026-12-18")}
    for jw in (pair, swapped, by_id):
        assert je.is_jewel_obtainable(jw, geom=geom, market_evidence=live_ev)
        assert je.is_jewel_legal_for_tier(jw, "chase", geom=geom, market_evidence=live_ev)
    assert not je.is_jewel_obtainable(triple, geom=geom, market_evidence=live_ev)

    rep_ok = je.validate_jewel_loadout([swapped], "chase", [sid], geom, market_evidence=live_ev)
    assert rep_ok.valid


def test_audited_obtainable_jewel_families_pass_obtainability():
    geom = je.get_default_geometry()
    sid = _sample_socket(geom)
    obtainable = [
        je.FromNothingJewel("Resonance", sid),
        je.ControlledMetamorphosisJewel("large", sid, all_ele_res_penalty=-12.0),
        je.FleshCrucibleJewel("Mind Over Matter", "less_ms", 14.0, sid),
        je.AgainstTheDarknessJewel(
            sid,
            (
                je.AgainstTheDarknessModRoll("notable_extra_cold", 3.0),
                je.AgainstTheDarknessModRoll("notable_extra_lightning", 3.0),
            ),
        ),
        je.PrismOfBeliefJewel("Shadow Assault", 3, sid),
        je.HeartOfTheWellJewel(
            sid,
            prefixes=(je.HeartOfTheWellModRoll("extra_cold", 13.0), je.HeartOfTheWellModRoll("extra_lightning", 13.0)),
            suffixes=(
                je.HeartOfTheWellModRoll("crit_damage_bonus", 10.0),
                je.HeartOfTheWellModRoll("crit_chance", 7.0),
            ),
        ),
        je.TimeLostJewel("Sapphire", sid, radius_tier="medium", notable_effect_pct=20.0),
        je.StandardRareJewel("Sapphire", sid, (je.RareJewelMod("inc_es", 15.0, "prefix", 0.5),)),
    ]
    for jw in obtainable:
        assert je.validate_jewel_obtainability(jw, geom=geom) == []
        assert je.is_jewel_obtainable(jw, geom=geom)


def test_generators_optimizer_and_compete_megalomaniac_never_emit_unverified_megalomaniac():
    geom = je.get_default_geometry()
    sid = _sample_socket(geom)

    # Core generator
    spec = toh.JewelProfileSpec(
        rare_base_types=("Sapphire",),
        rare_prefix_keys=("inc_es",),
        megalomaniac_notable_tuples=(("Blazing Arms", "Unexpected Finesse"), ("Patient Barrier", "Silent Steps")),
    )
    gen = toh.generate_jewel_candidates("chase", [sid], spec, geom=geom)
    assert all(not isinstance(j, je.MegalomaniacJewel) for j in gen[sid])

    # Core optimizer refuses unverified Megalomaniac even if it scores higher
    rare = gen[sid][0]
    mega = je.MegalomaniacJewel(("Blazing Arms", "Unexpected Finesse"), sid)
    res = toh.optimize_jewel_loadout(
        {sid: [mega, rare]},
        "chase",
        [sid],
        eval_fn=lambda combo: 9999.0 if isinstance(combo[0], je.MegalomaniacJewel) else 10.0,
        geom=geom,
    )
    assert res.jewels == (rare,)

    # compete_megalomaniac short-circuits without calling evaluate when evidence is empty
    called = False

    def _fail_eval(opts):
        nonlocal called
        called = True
        return [1.0 for _ in opts]

    ranked, count = toh.compete_megalomaniac(mega, (), _fail_eval, lambda _: 2.0, 100.0)
    assert ranked == [] and count == 0 and not called

    # Both build-specific candidate generators omit Megalomaniac across all 4 tiers
    inv_res = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    for tier in ("early", "mid", "late", "chase"):
        nodes = inv_res[tier]["nodes"]
        sock = next((n for n in nodes if geom.is_regular_jewel_socket(n)), "25809")
        cands = inv_opt._generate_socket_jewel_candidates(tier, sock, nodes, geom=geom)
        assert all(not isinstance(j, je.MegalomaniacJewel) for j, _ in cands), f"Invoker {tier} emitted Megalomaniac"

    maa_res = json.loads(P.MAA_RESULTS_JSON.read_text())
    for tier in ("early", "mid", "late", "chase"):
        row = maa_res[tier]
        nodes = set(row["alloc_nodes"])
        sock = next(n for n in sorted(nodes, key=int) if geom.is_regular_jewel_socket(n))
        cands = maa_opt._generate_maa_socket_candidates(
            tier,
            sock,
            nodes,
            maa_eng.RAW_NODES,
            geom,
            has_blood_magic=True,
            amulet_anoint_nid=None,
            raw_ele_margin=50.0,
            allow_disconnected=False,
            max_disconnected_picks=0,
            max_droppable_leaves=0,
            beam_width=12,
        )
        assert all(not isinstance(c.jewel, je.MegalomaniacJewel) for c in cands), f"MAA {tier} emitted Megalomaniac"


@pytest.mark.parametrize("tier", ("late", "chase"))
def test_invoker_budget_audit_fails_closed_on_unobtainable_megalomaniac(tier):
    geom = je.get_default_geometry()
    sid = _sample_socket(geom)
    mega = je.MegalomaniacJewel(("Blazing Arms", "Unexpected Finesse"), sid)
    audit = inv_budget.audit_stage_whole_build_budget(
        tier,
        items=(),
        jewels=(mega,),
        sbar=(),
        skill_levels={},
        skill_qualities={},
        amulet_anoint=None,
        use_lavianga=False,
    )
    assert not audit["passes_whole_build_budget_gate"]
    assert audit["whole_build_verification_status"] == "unobtainable_jewel"
    assert audit["unobtainable_jewels"]


def test_committed_results_contain_no_unobtainable_jewels():
    geom = je.get_default_geometry()
    inv_res = json.loads(P.INVOKER_RESULTS_JSON.read_text())["v8_2_nested"]
    for tier in ("early", "mid", "late", "chase"):
        for raw in inv_res[tier].get("jewel_loadout") or ():
            jw = se.deserialize_jewel(raw)
            assert je.is_jewel_obtainable(jw, geom=geom), f"Invoker {tier} contains unobtainable jewel: {raw}"

    maa_res = json.loads(P.MAA_RESULTS_JSON.read_text())
    for tier in ("early", "mid", "late", "chase"):
        for raw in (maa_res[tier].get("jewel_summary") or {}).get("jewels") or ():
            jw = se.deserialize_jewel(raw)
            assert je.is_jewel_obtainable(jw, geom=geom), f"MAA {tier} contains unobtainable jewel: {raw}"


def test_verified_exact_roll_price_overrides_generic_estimate():
    """A verified listing price for an exact combination is what the budget gates see, not the generic estimate."""
    geom = je.get_default_geometry()
    sid = _sample_socket(geom)
    pair = je.MegalomaniacJewel(("Acceleration", "Battle Fever"), sid)
    key = je.jewel_exact_roll_key(pair, geom=geom)
    assert key is not None
    pricey = {key: je.ExactRollMarketEvidence(listing_count=1, price_div=999.0, snapshot_date="2026-12-18")}
    assert je.verified_exact_roll_price_div(pair, geom=geom, market_evidence=pricey) == 999.0
    assert je.is_jewel_obtainable(pair, geom=geom, market_evidence=pricey)
    assert not je.is_jewel_legal_for_tier(pair, "early", geom=geom, market_evidence=pricey)
    rep = je.validate_jewel_loadout([pair], "early", [sid], geom, market_evidence=pricey)
    assert not rep.valid and rep.total_price_div >= 999.0


def test_maa_cost_ledger_fails_closed_on_unparseable_jewel():
    """A saved jewel the ledger cannot deserialize must count as unobtainable, never silently pass."""
    import copy

    doc = json.loads(P.MAA_RESULTS_JSON.read_text(encoding="utf-8"))
    rec = copy.deepcopy(doc["chase"])
    js = rec.setdefault("jewel_summary", {})
    js["jewels"] = [{"family": "megalomaniac", "notables": ["Acceleration", "Battle Fever"]}]  # no socket_nid
    ledger = maa_opt.build_maa_whole_build_cost_ledger("chase", rec, ())
    assert ledger["unobtainable_uniques"], ledger.get("unobtainable_uniques")
