"""Unified CLI entrypoint for SebBuildPOE2."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from sebbuild_poe2.core.versions import get_project_version, list_build_manifests


def _print_versions(*, as_json: bool = False) -> None:
    project_version = get_project_version()
    manifests = list_build_manifests()

    if as_json:
        payload = {
            "project_version": project_version,
            "builds": [m.to_dict() for m in manifests],
        }
        print(json.dumps(payload, indent=2))
        return

    print(f"SebBuildPOE2 v{project_version}")
    if not manifests:
        return

    print()
    print("Builds:")
    id_width = max(len(m.id) for m in manifests)
    ver_width = max(len(m.version) + 1 for m in manifests)
    meta_strings = [f"(PoE2 {m.game_version}, {m.language})" for m in manifests]
    meta_width = max(len(s) for s in meta_strings)
    for manifest, meta in zip(manifests, meta_strings):
        print(
            f"  {manifest.id:<{id_width}}  {f'v{manifest.version}':<{ver_width}}  "
            f"{meta:<{meta_width}}  {manifest.rel_path}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sebbuild",
        description="PoE2 1.0 discrete-event combat simulators, tree optimizers, and 10-stage BuildPlanner generators.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {get_project_version()}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Generate 10-stage .build packs and PoB2 XML exports")
    p_build.add_argument("target", choices=["invoker", "maa", "all"])
    p_build.add_argument("--no-upload", action="store_true", help="Skip poe.ninja upload and reuse existing link")

    p_opt = sub.add_parser("optimize", help="Run full discrete-event passive tree optimization")
    p_opt.add_argument("target", choices=["invoker", "maa", "all"])
    p_opt.add_argument(
        "--write",
        action="store_true",
        help=(
            "Persist winning Invoker optimization results to data/results/invoker_results.json "
            "(MAA always writes data/results/maa_sword_results.json)"
        ),
    )
    p_opt.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Max worker processes for optimization (default: auto up to 48 within RAM cap)",
    )
    p_opt.add_argument(
        "--checkpoint-dir",
        type=Path,
        default=None,
        help="Optional directory to persist per-phase checkpoints so interrupted runs resume",
    )

    p_compare = sub.add_parser(
        "compare", help="Replay complete public PoB2 XMLs under the local Pinnacle configuration"
    )
    p_compare.add_argument(
        "skill", choices=["Shadow Assault", "Blade of Night", "Cyclone", "Worldcutter", "Eviscerate"]
    )
    p_compare.add_argument("tier", choices=["late", "chase"])
    p_compare.add_argument("xml", type=Path, nargs="+")

    p_bench = sub.add_parser("benchmark", help="Replay final support comparisons and detect stale evidence")
    p_bench.add_argument("target", choices=["invoker", "maa", "all"])
    p_bench.add_argument("--write", action="store_true", help="Refresh benchmark evidence in saved results")
    p_bench.add_argument("--workers", type=int, default=4)

    p_ver = sub.add_parser("version", help="Print project version and per-build manifest versions")
    p_ver.add_argument("--json", action="store_true", help="Output version metadata as JSON")

    p_search = sub.add_parser("search", help="Run resumable, cached, broad-coverage independent challenger search")
    p_search.add_argument("build", choices=["invoker", "maa"])
    p_search.add_argument(
        "--stage",
        choices=["all", "campaign", "endgame", "early", "mid", "late", "chase"],
        default="all",
    )
    p_search.add_argument("--resume", action="store_true", help="Resume from existing stage checkpoints")
    p_search.add_argument("--calibrate", action="store_true", help="Calibrate pre-screen against full sim and exit")
    p_search.add_argument(
        "--workers", type=int, default=None, help="Max worker processes (default: auto up to 48 within RAM cap)"
    )
    p_search.add_argument("--starts", type=int, default=26, help="Number of diverse independent starts per stage")
    p_search.add_argument("--reps", type=int, default=2400, help="Fresh unseeded trees generated per Invoker tier")
    p_search.add_argument("--camp-reps", type=int, default=1200, help="Fresh nested campaign trees generated")
    p_search.add_argument("--lns-rounds", type=int, default=14, help="Branch-exchange / LNS rounds per Invoker start")
    p_search.add_argument("--round", type=int, default=1, help="Challenger round index")
    p_search.add_argument("--seed", type=int, default=20261218, help="Base RNG seed")
    p_search.add_argument("--cache", type=str, default=None, help="Path to shared SQLite eval cache")
    p_search.add_argument("--out-dir", type=str, default=None, help="Directory for checkpoints and reports")

    p_uni = sub.add_parser("unified", help="Run the unified PoE2 1.0+ optimizer, exporter, and 4-pillar auditor")
    p_uni.add_argument("target", choices=["monk_dagger", "maa_sword", "all"])
    p_uni.add_argument(
        "--stages",
        type=str,
        default=None,
        help="Comma-separated stages to run (e.g. act1,act2,act6,early,late; default: all 10)",
    )
    p_uni.add_argument(
        "--output-dir", type=Path, default=None, help="Output directory for exported .build & PoB2 files"
    )
    p_uni.add_argument("--fast", action="store_true", help="Use fast deterministic optimizer mode (smoke/tests)")
    p_uni.add_argument("--no-upload", action="store_true", help="Offline export without poe.ninja upload")
    p_uni.add_argument("--skip-pob-ehp", action="store_true", help="Skip live headless PoB2 dual-set EHP gate")
    p_uni.add_argument(
        "--audit-only",
        action="store_true",
        help="Skip optimization/export and audit an existing --results-json file",
    )
    p_uni.add_argument("--results-json", type=Path, default=None, help="Path to save or load unified results JSON")

    args = parser.parse_args(argv)

    if args.command == "compare":
        from sebbuild_poe2.pob_compare import compare

        print(json.dumps(compare(args.skill, args.tier, args.xml), indent=2))
        return 0

    if args.command == "benchmark":
        from sebbuild_poe2.benchmark import run

        if args.workers < 1:
            parser.error("--workers must be positive")
        return run(args.target, args.workers, args.write)

    if args.command == "version":
        _print_versions(as_json=args.json)
        return 0

    if args.command == "search":
        from sebbuild_poe2.search.runner import run_search_cli

        return run_search_cli(args)

    if args.command == "unified":
        from sebbuild_poe2.unified import (
            OptimizerConfig,
            UnifiedBuildResults,
            audit_unified_results,
            export_unified_build,
            get_build_spec,
            optimize_build,
        )

        targets = ["monk_dagger", "maa_sword"] if args.target == "all" else [args.target]
        stage_list = [s.strip() for s in args.stages.split(",") if s.strip()] if args.stages else None

        # CLI Safety: NEVER overwrite live builds/ or upload to poe.ninja when --fast is passed!
        if args.fast and not args.audit_only:
            if args.output_dir is None:
                print(
                    "Error: --fast requires an explicit --output-dir so live builds/ are never overwritten.",
                    file=sys.stderr,
                )
                return 2
            if not args.no_upload:
                print(
                    "Error: --fast builds cannot be uploaded to poe.ninja (pass --no-upload).",
                    file=sys.stderr,
                )
                return 2

        cfg = OptimizerConfig.fast() if args.fast else OptimizerConfig.full()
        all_ok = True
        for bid in targets:
            spec = get_build_spec(bid)
            out_dir = (
                (args.output_dir / bid if (args.output_dir and len(targets) > 1) else args.output_dir)
                if args.output_dir is not None
                else spec.build_dir
            )
            res_path = (
                (
                    args.results_json.with_name(f"{bid}_{args.results_json.name}")
                    if len(targets) > 1
                    else args.results_json
                )
                if args.results_json is not None
                else (out_dir / f"{bid}_unified_results.json")
            )
            if args.audit_only:
                if not res_path.is_file():
                    print(f"Error: results JSON not found for --audit-only: {res_path}", file=sys.stderr)
                    return 2
                results = UnifiedBuildResults.load_json(res_path, spec=spec)
                report = audit_unified_results(
                    results,
                    export_dir=out_dir if (out_dir / "stages").is_dir() else None,
                )
            else:
                results = optimize_build(spec, stages=stage_list, config=cfg)
                results.save_json(res_path)
                # Always export OFFLINE first and run 4-pillar audit BEFORE any poe.ninja upload!
                exp_summary = export_unified_build(
                    results,
                    output_dir=out_dir,
                    upload=False,
                    verify_pob_ehp=not args.skip_pob_ehp,
                )
                report = audit_unified_results(
                    results,
                    export_dir=exp_summary.output_dir,
                    stage_docs=exp_summary.stage_docs,
                )
                if report.passed and not args.no_upload:
                    export_unified_build(
                        results,
                        output_dir=out_dir,
                        upload=True,
                        verify_pob_ehp=False,
                    )
            print(json.dumps(report.summary, indent=2))
            if not report.passed:
                all_ok = False
                for f in report.findings:
                    if f.severity in ("CRITICAL", "HIGH"):
                        print(f"[{f.severity}] P{f.pillar} {f.stage} {f.code}: {f.message}", file=sys.stderr)
        return 0 if all_ok else 1

    if args.command == "build":
        orig_argv = list(sys.argv)
        try:
            sys.argv = ["sebbuild"] + (["--no-upload"] if args.no_upload else [])
            if args.target in ("invoker", "all"):
                from sebbuild_poe2.invoker import builder as inv_builder

                inv_builder.main()
            if args.target in ("maa", "all"):
                from sebbuild_poe2.maa_sword import builder as maa_builder

                maa_builder.main()
        finally:
            sys.argv = orig_argv
        return 0

    if args.command == "optimize":
        if args.target in ("invoker", "all"):
            from sebbuild_poe2.invoker import optimizer as inv_opt

            inv_kwargs: dict = {"max_workers": args.workers, "write_results": args.write}
            if args.checkpoint_dir is not None:
                inv_kwargs["checkpoint_dir"] = args.checkpoint_dir
            inv_opt.main(**inv_kwargs)
        if args.target in ("maa", "all"):
            from sebbuild_poe2.maa_sword import optimizer as maa_opt

            if args.workers is not None:
                os.environ["MAA_WORKERS"] = str(args.workers)
            if args.checkpoint_dir is not None:
                os.environ["MAA_TIER_CACHE_DIR"] = str(args.checkpoint_dir)
            if args.target == "maa" and args.write:
                print(
                    "Note: 'maa' optimizer always writes data/results/maa_sword_results.json (--write is implied).",
                    file=sys.stderr,
                )
            maa_opt.main()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
