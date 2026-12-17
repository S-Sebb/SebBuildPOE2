"""Replay published endgame loadouts against support alternatives, without a tree search."""

from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from sebbuild_poe2.core import paths

_TIERS = ("early", "mid", "late", "chase")
_FILES = {"maa": paths.MAA_RESULTS_JSON, "invoker": paths.INVOKER_RESULTS_JSON}


def _refresh(job: tuple[str, str, dict, int | None]) -> tuple[dict, str]:
    build, tier, record, mid_support_count = job
    if build == "maa":
        from sebbuild_poe2.maa_sword import optimizer as opt

        opt.refresh_final_benchmarks(tier, record)
        ev = record["search_evidence"]
        bench = ev["ladder_support_benchmark"]
        rows = bench["alternatives"] + [
            row
            for row in ev["cyclone_aoe_dps_frontier"].values()
            if isinstance(row, dict) and "within_known_budget_gate" in row
        ]
        passed = sum(row["legal"] for row in rows)
        score = bench["winner_summary"]["obj"]
    else:
        from sebbuild_poe2.invoker import builder
        from sebbuild_poe2.invoker import optimizer as inv

        audit = builder.audit_stage_budget_from_record(tier, record, travel_map=record.get("travel_map"))
        if not audit["passes_whole_build_budget_gate"]:
            raise ValueError(f"{tier} Invoker failed budget: {audit['budget_gate_reason']}")
        bench = inv.evaluate_stage_ladder_support_benchmark(
            tier, record, travel_map=record.get("travel_map"), mid_support_count=mid_support_count
        )
        if abs(bench["winner_score"] - record["score"]) > 0.001:
            raise ValueError(f"{tier} Invoker replay drifted. Reoptimize before benchmarking.")
        rows = bench["candidates"]
        eligible = [row for row in rows if row.get("eligible_for_selection")]
        for row in eligible:
            if row["score_delta"] > 0.001:
                raise ValueError(f"{tier} eligible benchmark {row['name']} beats Invoker by {row['score_delta']}")
        clear_comp = inv.evaluate_stage_clear_architecture_comparison(tier, record, travel_map=record.get("travel_map"))
        if abs(clear_comp["winner_score"] - record["score"]) > 0.001:
            raise ValueError(f"{tier} Invoker clear-architecture replay drifted. Reoptimize before benchmarking.")
        best_cl = clear_comp.get("best_eligible_overall")
        if best_cl is not None and float(best_cl.get("score_delta", 0.0)) > 0.001:
            raise ValueError(
                f"{tier} eligible clear architecture {best_cl['architecture']} beats Invoker by "
                f"{best_cl['score_delta']} (bon={best_cl.get('bon_supports')}, Q={best_cl.get('bon_quality')}, "
                f"sa={best_cl.get('sa_supports')})"
            )
        passed, score = len(eligible), bench["winner_score"]
        # Measure poor opener rolls separately from the expected-damage
        # score. Require a damaging secondary effect even on failed freezes.
        sensitivity = {}
        profile = (record.get("freeze_profile") or {}).get("ambush") or {}
        if (
            record.get("herald_mode") == "ice"
            and profile.get("cold_share") == 1.0
            and record["offense"]["hit_pct"] == 100
            and not record["offense"]["inev_crit"]
            and "Ice Bite II" not in record["bon_supports"]
        ):
            # Reserve independent rolls for validation after ranking Ice routes.
            from sebbuild_poe2.invoker.passive_search import ICE_SELECTION_TRIALS

            rerun = inv._eval_endgame_record_on_tmap(
                record, tier, record["travel_map"], ambush_trials=1000, ambush_trial_offset=ICE_SELECTION_TRIALS
            )
            if not rerun or abs(rerun["score"] - record["score"]) > 0.001:
                raise ValueError(f"{tier} changed during the Ambush sensitivity replay")
            sensitivity = rerun["freeze_profile"]["ambush_roll_sensitivity"]
            for scenario, counts in sensitivity.items():
                if scenario.startswith(("hp2_", "hp3_")) and (
                    counts["grasp_or_ice_damage"] < counts["packs"] or counts["oom_events"]
                ):
                    raise ValueError(f"{tier} failed Grasp and Ice coverage in {scenario}: {counts}")
        record = {
            "ambush_roll_sensitivity": sensitivity,
            "ladder_support_benchmark": bench,
            "clear_architecture_comparison": clear_comp,
            "whole_build_budget_audit": audit,
        }
    return record, f"{build:7} {tier:5} score {score:10.5f}  eligible probes {passed}/{len(rows)}"


def run(target: str, workers: int, write: bool) -> int:
    """Compare fresh evidence with disk and delay all writes until every replay passes."""
    sources = {k: p.read_text(encoding="utf-8") for k, p in _FILES.items() if target in (k, "all")}
    packs = {k: json.loads(text) for k, text in sources.items()}
    stages = {k: pack if k == "maa" else pack["v8_2_nested"] for k, pack in packs.items()}
    jobs = [
        (k, t, data[t], len(data["mid"]["supports_list"]) if k == "invoker" else None)
        for k, data in stages.items()
        for t in _TIERS
    ]
    with ProcessPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
        for (build, tier, _, _), (result, line) in zip(jobs, pool.map(_refresh, jobs), strict=True):
            print(line, flush=True)
            if build == "maa":
                stages[build][tier] = result
            else:
                stages[build]["search_evidence"][tier].update(result)
    changes: dict[Path, str] = {}
    for build, pack in packs.items():
        if json.loads(json.dumps(pack)) != json.loads(sources[build]):
            path = _FILES[build]
            if path.read_text(encoding="utf-8") != sources[build]:
                raise RuntimeError(f"{path} changed during replay")
            changes[path] = json.dumps(pack, indent=2) + ("\n" if sources[build].endswith("\n") else "")
    for path, text in changes.items():
        if write:
            import os

            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            try:
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
        print("Refreshed" if write else "Stale benchmark evidence in", path)
    return int(bool(changes) and not write)
