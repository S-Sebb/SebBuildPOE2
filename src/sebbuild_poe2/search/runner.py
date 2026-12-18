"""CLI runner and standard per-stage report writer for ``sebbuild search``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from sebbuild_poe2.search import invoker_search, maa_search
from sebbuild_poe2.search.cache import EvalCache, code_version_hash, default_cache_path
from sebbuild_poe2.search.generators import get_last_generator_meta
from sebbuild_poe2.search.metrics import TIERS

ALL_STAGE_CHOICES: tuple[str, ...] = ("all", "campaign", "endgame", *TIERS)


def format_stage_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Search report: {report['build']} (round {report['round']}, code `{report['code_version']}`)",
        "",
        "| Stage | Shipped | Best (dmg-eq %) | Median (dmg-eq %) | Qual / Starts | Within 10% | Beats >3% | Unseen notables | Varied dims |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    rows: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    camp = report.get("campaign")
    if camp:
        ccov = camp.get("coverage") or {}
        for s in range(1, 7):
            pa = camp["per_act"][str(s)]
            rows.append((f"Act {s}", pa, ccov))
    for tier in TIERS:
        ed = (report.get("endgame") or {}).get(tier)
        if ed:
            rows.append((tier.capitalize(), ed, ed.get("coverage") or {}))
    for label, st, cov in rows:
        sh = st["shipped"]["score"]
        bs = st.get("best_score")
        br = st.get("best_dmg_equiv_pct")
        ms = st.get("median_score")
        mr = st.get("median_dmg_equiv_pct")
        nq = st.get("n_qualified_indep", st.get("n_qualified", 0))
        ns = st.get("n_starts", 0)
        w10 = st.get("count_within_10pct", 0)
        b3 = st.get("count_beats_3pct", 0)
        unseen = f"{cov.get('never_evaluated_notable_frac', 0.0) * 100:.1f}%" if cov else "n/a"
        vdims = len(cov.get("varied_dimensions") or ()) if cov else 0
        b_str = f"{bs} ({br}%)" if bs is not None else "none"
        m_str = f"{ms} ({mr}%)" if ms is not None else "none"
        lines.append(f"| {label} | {sh:.4f} | {b_str} | {m_str} | {nq}/{ns} | {w10} | {b3} | {unseen} | {vdims}/10 |")
    return "\n".join(lines) + "\n"


def run_search_cli(args: Any) -> int:
    cache_path = Path(args.cache) if args.cache else default_cache_path()
    out_dir = Path(args.out_dir) if args.out_dir else cache_path.parent / f"run_{args.build}_r{args.round}"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Initialize SQLite WAL schema in the parent process before workers fork.
    with EvalCache(cache_path):
        pass
    workers = args.workers if args.workers is not None else min(22, os.cpu_count() or 4)
    workers = max(1, min(workers, 22))

    if args.calibrate:
        if args.build == "invoker":
            rep = invoker_search.calibrate_invoker_prescreen(seed=args.seed)
        else:
            rep = maa_search.calibrate_maa_prescreen(seed=args.seed)
        print(json.dumps({"build": args.build, "code_version": code_version_hash(), "calibration": rep}, indent=2))
        (out_dir / f"calibration_{args.build}.json").write_text(json.dumps(rep, indent=2))
        return 0

    stage = args.stage
    want_camp = stage in ("all", "campaign")
    want_tiers = list(TIERS) if stage in ("all", "endgame") else ([stage] if stage in TIERS else [])

    report: dict[str, Any] = {
        "build": args.build,
        "round": args.round,
        "seed": args.seed,
        "workers": workers,
        "starts": args.starts,
        "code_version": code_version_hash(),
        "cache_path": str(cache_path),
        "endgame": {},
    }

    if args.build == "invoker":
        for tier in want_tiers:
            ck = out_dir / f"ckpt_inv_{tier}.json"
            report["endgame"][tier] = invoker_search.search_invoker_endgame_tier(
                tier,
                workers=workers,
                n_starts=args.starts,
                screen_reps=args.reps,
                lns_rounds=args.lns_rounds,
                seed=args.seed + 10000 * args.round,
                cache_path=cache_path,
                checkpoint_path=ck,
                resume=args.resume,
            )
        if want_camp:
            ck = out_dir / "ckpt_inv_campaign.json"
            report["campaign"] = invoker_search.search_invoker_campaign(
                workers=workers,
                n_starts=args.starts,
                camp_reps=args.camp_reps,
                seed=args.seed + 10000 * args.round,
                cache_path=cache_path,
                checkpoint_path=ck,
                resume=args.resume,
            )
    else:
        for tier in want_tiers:
            ck = out_dir / f"ckpt_maa_{tier}.json"
            report["endgame"][tier] = maa_search.search_maa_endgame_tier(
                tier,
                workers=workers,
                n_starts=args.starts,
                screen_reps=args.reps,
                lns_rounds=args.lns_rounds,
                seed=args.seed + 10000 * args.round,
                cache_path=cache_path,
                checkpoint_path=ck,
                resume=args.resume,
            )
        if want_camp:
            ck = out_dir / "ckpt_maa_campaign.json"
            report["campaign"] = maa_search.search_maa_campaign(
                workers=workers,
                n_starts=args.starts,
                camp_reps=args.camp_reps,
                seed=args.seed + 10000 * args.round,
                cache_path=cache_path,
                checkpoint_path=ck,
                resume=args.resume,
            )

    stage_coverage: dict[str, Any] = {}
    tot_distinct = 0
    tot_full = 0
    tot_pre = 0
    tot_hits = 0
    if report.get("campaign") and isinstance(report["campaign"].get("coverage"), dict):
        cc = report["campaign"]["coverage"]
        stage_coverage["campaign"] = {
            "distinct_evaluated": int(cc.get("distinct_evaluated", cc.get("full_sim_evals", 0))),
            "full_sim_evals": int(cc.get("full_sim_evals", 0)),
            "prescreen_evals": int(cc.get("prescreen_evals", 0)),
            "cache_hits": int(cc.get("cache_hits", 0)),
            "evaluated_notables": int(cc.get("evaluated_notables", 0)),
            "reachable_notables": int(cc.get("reachable_notables", 0)),
            "varied_dimensions": list(cc.get("varied_dimensions") or ()),
        }
        tot_distinct += stage_coverage["campaign"]["distinct_evaluated"]
        tot_full += stage_coverage["campaign"]["full_sim_evals"]
        tot_pre += stage_coverage["campaign"]["prescreen_evals"]
        tot_hits += stage_coverage["campaign"]["cache_hits"]
    for tier in TIERS:
        ed = (report.get("endgame") or {}).get(tier)
        if ed and isinstance(ed.get("coverage"), dict):
            ec = ed["coverage"]
            stage_coverage[tier] = {
                "distinct_evaluated": int(ec.get("distinct_evaluated", ec.get("full_sim_evals", 0))),
                "full_sim_evals": int(ec.get("full_sim_evals", 0)),
                "prescreen_evals": int(ec.get("prescreen_evals", 0)),
                "cache_hits": int(ec.get("cache_hits", 0)),
                "evaluated_notables": int(ec.get("evaluated_notables", 0)),
                "reachable_notables": int(ec.get("reachable_notables", 0)),
                "varied_dimensions": list(ec.get("varied_dimensions") or ()),
            }
            tot_distinct += stage_coverage[tier]["distinct_evaluated"]
            tot_full += stage_coverage[tier]["full_sim_evals"]
            tot_pre += stage_coverage[tier]["prescreen_evals"]
            tot_hits += stage_coverage[tier]["cache_hits"]
    report["summary"] = {
        "distinct_evaluated": tot_distinct,
        "full_sim_evals": tot_full,
        "prescreen_evals": tot_pre,
        "cache_hits": tot_hits,
        "stage_coverage": stage_coverage,
        "generator": get_last_generator_meta() or None,
    }

    rep_json = out_dir / f"report_{args.build}_r{args.round}.json"
    rep_md = out_dir / f"report_{args.build}_r{args.round}.md"
    rep_json.write_text(json.dumps(report, indent=2))
    md_text = format_stage_markdown(report)
    rep_md.write_text(md_text)
    print("\n" + md_text, flush=True)
    return 0
