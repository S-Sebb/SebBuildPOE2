"""Damage-equivalent score conversions, baseline loaders, and checkpoint I/O."""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

from sebbuild_poe2.core import paths as P
from sebbuild_poe2.invoker import builder as inv_b
from sebbuild_poe2.invoker import optimizer as inv_opt
from sebbuild_poe2.invoker import sim as inv_sim
from sebbuild_poe2.maa_sword import builder as maa_b
from sebbuild_poe2.maa_sword import campaign_opt as maa_co
from sebbuild_poe2.maa_sword import optimizer as maa_opt

TIERS: tuple[str, ...] = ("early", "mid", "late", "chase")
INV_CAMP_BUDGETS: tuple[int, ...] = (19, 35, 55, 69, 79, 88)
INV_CAMP_LEVELS: tuple[int, ...] = (16, 30, 46, 58, 66, 72)
INV_END_BUDGETS: dict[str, int] = {"early": 98, "mid": 108, "late": 118, "chase": 121}

MAA_CAMP_BUDGETS: tuple[int, ...] = (19, 36, 56, 70, 80, 89)
MAA_END_BUDGETS: dict[str, int] = {"early": 99, "mid": 109, "late": 119, "chase": 122}


def invoker_dmg_equiv_ratio(
    stage: int,
    base_score: float,
    base_boss: float,
    base_clear: float,
    cand_score: float,
    *,
    clear_mult_qol: float = 1.0,
) -> float:
    """Return multiplier ``k`` scaling boss and clear damage together so ``base_score`` matches ``cand_score``."""
    diff = cand_score - base_score
    if abs(diff) < 1e-12:
        return 1.0
    if stage <= 6:
        lv = INV_CAMP_LEVELS[stage - 1]
        if hasattr(inv_sim, "CAMPAIGN_STAGE_CONFIG") and stage in inv_sim.CAMPAIGN_STAGE_CONFIG:
            lv = int(inv_sim.CAMPAIGN_STAGE_CONFIG[stage].get("level", lv))
        dps_ref = max(100.0, 200.0 * (1.11**lv))
        clr_ref = max(60.0, 0.35 * dps_ref)
        w_b, w_c = 145.0, 115.0
        b0, c0 = max(0.0, base_boss), max(0.0, base_clear)
    else:
        dps_ref, clr_ref = 100_000.0, 100_000.0
        w_b, w_c = 100.0, 65.0
        b0, c0 = max(0.0, base_boss), max(0.0, base_clear * clear_mult_qol)

    f0 = w_b * math.log1p(b0 / dps_ref) + w_c * math.log1p(c0 / clr_ref)
    target = f0 + diff
    if target <= 0.0:
        return 0.0
    lo, hi = (1.0, 2.0) if diff > 0 else (0.0, 1.0)
    if diff > 0:
        while w_b * math.log1p(b0 * hi / dps_ref) + w_c * math.log1p(c0 * hi / clr_ref) < target and hi < 1e6:
            hi *= 2.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if w_b * math.log1p(b0 * mid / dps_ref) + w_c * math.log1p(c0 * mid / clr_ref) < target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def sword_dmg_equiv_ratio(stage: int, base_score: float, cand_score: float) -> float:
    """Return damage-equivalent ratio ``cand / base`` for MAA Sword (0.90 campaign, 1.22 endgame)."""
    w = 0.90 if stage <= 6 else 1.22
    return math.exp((cand_score - base_score) / w)


def load_invoker_baselines(
    results_path: Path | None = None,
) -> tuple[dict[str, Any], dict[int, dict[str, str]], dict[int, dict[str, Any]]]:
    inv = inv_opt.load_incumbent_snapshot(results_path or P.INVOKER_RESULTS_JSON)
    tmaps = inv_b.plan_10stage_travel_maps_for_results(inv)
    lesson = inv["early"]["karui_lesson"]
    out: dict[int, dict[str, Any]] = {}
    for s in range(1, 7):
        row = inv["campaign_stage_meta"][str(s)]
        nodes = inv["campaign_nodes"][str(s)]
        res = inv_opt.replay_campaign_clear(s, row, nodes, tmaps[s], lesson)
        if res is None:
            raise RuntimeError(f"Invoker Act {s} failed baseline replay")
        out[s] = {
            "stage": s,
            "name": f"Act {s}",
            "score": float(res["score"]),
            "boss_dps": float(res["boss_dps"]),
            "clear_dps": float(res["clear_dps"]),
            "nodes": sorted(set(nodes), key=int),
            "level": int(res["level"]),
            "herald": row.get("herald_mode"),
        }
    for i, tier in enumerate(TIERS, 7):
        row = inv[tier]
        nodes = row["jewel_base_nodes"]
        res = inv_opt._eval_endgame_record_on_tmap(row, tier, tmaps[i], detailed=True, skip_diagnostics=True)
        if res is None or not inv_opt.passes_endgame_acceptance(res, tier):
            raise RuntimeError(f"Invoker {tier} failed baseline replay")
        cl_dps = float(res["offense"]["clear_uncond_dps"])
        cl_sc = float(res["clearing"]["clear_score"])
        qol = (math.expm1(cl_sc / 65.0) * 100_000.0 / max(1e-9, cl_dps)) if cl_dps > 0 else 1.0
        out[i] = {
            "stage": i,
            "name": tier.capitalize(),
            "tier": tier,
            "score": float(res["score"]),
            "boss_dps": float(res["offense"]["sustained_boss_dps"]),
            "clear_dps": cl_dps,
            "clear_mult_qol": qol,
            "nodes": sorted(set(nodes), key=int),
            "herald": row.get("herald_mode"),
        }
    return inv, tmaps, out


def load_maa_baselines(results_path: Path | None = None) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    maa = json.loads((results_path or P.MAA_RESULTS_JSON).read_text())
    lesson = maa["early"]["karui_lesson"]
    out: dict[int, dict[str, Any]] = {}
    for s in range(1, 7):
        raw = maa["campaign_stages"]["acts"][f"act_{s}"]
        ws1 = set(raw.get("mapping_search", {}).get("ws1", ()))
        ws2 = set(raw.get("mapping_search", {}).get("ws2", ()))
        ids = raw["alloc_nodes"]
        res = maa_co.evaluate_campaign_act(
            s,
            ids,
            raw["weapon_base"],
            raw["gear_profile"],
            raw["skill_setup"],
            raw["asc_nodes"],
            travel_map_override=raw["travel_allocs"],
            clear_nodes=sorted((set(ids) - ws2) | ws1, key=int),
            jewel_loadout=maa_b.build_campaign_jewels(s, ids),
            karui_lesson=lesson,
        )
        if not res or not res.get("legal"):
            raise RuntimeError(f"MAA Act {s} failed baseline replay")
        out[s] = {
            "stage": s,
            "name": f"Act {s}",
            "score": float(res["objective"]),
            "boss_dps": float(res["boss_dps"]),
            "clear_dps": float(res["clear_dps"]),
            "nodes": sorted(set(ids), key=int),
            "ws1": sorted(ws1, key=int),
            "ws2": sorted(ws2, key=int),
        }
    for i, tier in enumerate(TIERS, 7):
        row = dict(maa[tier], search_evidence={})
        ids = row["alloc_nodes"]
        res = maa_opt._eval_endgame_passive_candidate(row, tier=tier, ehp_tie_weight=0.0)
        if not res or not res["legal"]:
            raise RuntimeError(f"MAA {tier} failed baseline replay")
        out[i] = {
            "stage": i,
            "name": tier.capitalize(),
            "tier": tier,
            "score": float(res["objective"]),
            "boss_dps": float(res["boss_dps"]),
            "clear_dps": float(res["clear_dps"]),
            "nodes": sorted(set(ids), key=int),
            "ws1": sorted(set(row["weapon_set_1_nodes"]), key=int),
            "ws2": sorted(set(row["weapon_set_2_nodes"]), key=int),
        }
    return maa, out


def save_checkpoint(
    path: Path, data: Mapping[str, Any] | dict[str, Any], *, run_config_digest: str | None = None
) -> None:
    from sebbuild_poe2.search.cache import code_version_hash

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    payload.setdefault("code_version", code_version_hash())
    if run_config_digest is not None:
        payload["run_config_digest"] = run_config_digest
    serialized = json.dumps(payload, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.flush()
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_checkpoint(
    path: Path,
    *,
    check_version: bool = True,
    expected_run_config_digest: str | None = None,
) -> dict[str, Any] | None:
    from sebbuild_poe2.search.cache import code_version_hash

    if not path.is_file():
        return None
    try:
        ck = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        _LOG.warning("Ignoring malformed/unreadable checkpoint %s: %s", path, exc)
        return None
    if not isinstance(ck, dict):
        _LOG.warning("Ignoring non-object checkpoint %s (got %s)", path, type(ck).__name__)
        return None
    if check_version and ck.get("code_version") != code_version_hash():
        return None
    if expected_run_config_digest is not None and ck.get("run_config_digest") != expected_run_config_digest:
        return None
    return ck
