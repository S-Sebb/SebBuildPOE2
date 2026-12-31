"""Parity & aliasing-safety tests for Wave 15 gear_synth / uniques_engine / catalog optimizations."""

from __future__ import annotations

import types

from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified import specs
from sebbuild_poe2.unified import uniques_engine as ue

_LATE = specs.DEFAULT_STAGES[8]
_CHASE = specs.DEFAULT_STAGES[9]

_SAMPLE_WEIGHTS = {
    "flat_life": 1.0,
    "flat_es": 1.2,
    "flat_ev": 0.4,
    "flat_ar": 0.4,
    "fire_res": 1.0,
    "cold_res": 1.0,
    "light_res": 1.0,
    "chaos_res": 0.6,
    "dps": 1.5,
    "inc_as": 1.2,
    "inc_crit": 1.1,
    "inc_ms": 1.5,
    "spirit": 2.0,
}


def _dummy_eval_fn(state: object) -> tuple[int, float, float]:
    items = state.items  # type: ignore[attr-defined]
    score = 0.0
    for it in items.values():
        score += float(it.computed_global.get("flat_life", 0.0))
        score += float(it.computed_global.get("fire_res", 0.0))
        score += float(it.computed_global.get("cold_res", 0.0))
        score += float(it.computed_global.get("light_res", 0.0))
        score += float(it.computed_global.get("chaos_res", 0.0))
        score += float(it.computed_global.get("inc_ms", 0.0)) * 2.0
        score += float(it.computed_local.get("es_flat", 0.0)) * 0.5
        score += float(len(it.augments)) * 0.1
    return (1, 0.0, score)


def test_synthesize_polish_and_socketables_atziri_limit_1() -> None:
    ring_base = gs.all_legal_bases_for_slot("Ring1", _LATE)[0]
    boots_base = gs.all_legal_bases_for_slot("Boots", _LATE)[0]
    ring = gs.synthesize_optimal_rare("Ring1", ring_base, _LATE, _SAMPLE_WEIGHTS)
    boots = gs.synthesize_optimal_rare("Boots", boots_base, _LATE, _SAMPLE_WEIGHTS)

    # Atziri's Splendour 6-socket body armour
    atz_vars = ue.synthesize_unique_variants("Atziri's Splendour", "BodyArmour", _CHASE, _SAMPLE_WEIGHTS)
    assert atz_vars
    atz_item = atz_vars[0][0]
    assert int(atz_item.computed_global.get("socket_count", 0)) == 6

    state = types.SimpleNamespace(items={"BodyArmour": atz_item, "Boots": boots, "Ring1": ring})

    # Socket optimization with hoisted augments & Limit: 1 enforcement
    sock_state, sock_res = gs.optimize_socketables_global(
        state,
        _CHASE,
        _dummy_eval_fn,
        stat_weights=_SAMPLE_WEIGHTS,
        max_rounds=2,
        top_k_per_socket=8,
    )
    assert sock_res[0] == 1
    assert len(sock_state.items["BodyArmour"].augments) == 6
    # Verify no Limit: 1 augment appears more than once across the whole build.
    lim_idx = gs._augment_limit_ids_by_name()
    seen_limits: set[str] = set()
    for it in sock_state.items.values():
        for aug in it.augments:
            base_name = gs._AUG_SUFFIX_RE.sub("", aug).strip()
            if base_name in lim_idx:
                overlap = lim_idx[base_name] & seen_limits
                assert not overlap, f"Duplicate Limit: 1 augment {aug}: {overlap}"
                seen_limits.update(lim_idx[base_name])

    # Exact coordinate polish
    pol_state, pol_res = gs.polish_rare_affixes_exact(
        sock_state,
        _LATE,
        _dummy_eval_fn,
        stat_weights=_SAMPLE_WEIGHTS,
        slots=("Ring1", "Boots"),
        max_cands_per_slot=10,
        max_rounds=1,
    )
    assert pol_res[0] == 1
    assert pol_res >= sock_res
    assert pol_state.items["Ring1"].rarity == "Rare"
    assert pol_state.items["Boots"].rarity == "Rare"
