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

    p_compare = sub.add_parser(
        "compare", help="Replay complete public PoB2 XMLs under the local Pinnacle configuration"
    )
    p_compare.add_argument(
        "skill", choices=["Shadow Assault", "Blade of Night", "Whirling Blades", "Cyclone", "Worldcutter", "Eviscerate"]
    )
    p_compare.add_argument("tier", choices=["late", "chase"])
    p_compare.add_argument("xml", type=Path, nargs="+")

    p_ver = sub.add_parser("version", help="Print project version and per-build manifest versions")
    p_ver.add_argument("--json", action="store_true", help="Output version metadata as JSON")

    p_uni = sub.add_parser("unified", help="Run the unified PoE2 1.0+ optimizer, exporter, and 4-pillar auditor")
    from sebbuild_poe2.unified import specs as _uspecs

    p_uni.add_argument("target", choices=[*_uspecs.BUILD_SPECS.keys(), "all"])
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
    p_uni.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Max worker processes for optimization (default: auto up to 36 within RAM cap)",
    )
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

    if args.command == "version":
        _print_versions(as_json=args.json)
        return 0

    if args.command == "unified":
        if args.workers is not None and args.workers < 1:
            parser.error("--workers must be positive")
        from sebbuild_poe2.unified import (
            OptimizerConfig,
            UnifiedBuildResults,
            audit_unified_results,
            export_unified_build,
            get_build_spec,
            optimize_build,
        )

        targets = list(_uspecs.BUILD_SPECS.keys()) if args.target == "all" else [args.target]
        stage_list = [s.strip() for s in args.stages.split(",") if s.strip()] if args.stages is not None else None
        if args.stages is not None and not stage_list:
            parser.error("--stages must contain at least one stage name")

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

        cfg = OptimizerConfig.fast() if args.fast else OptimizerConfig.full(max_workers=args.workers)
        all_ok = True
        if len(targets) > 1 and not args.audit_only and not args.fast:
            import subprocess
            import threading

            per_w = min(32, max(1, (args.workers or os.cpu_count() or 8) // len(targets)))
            procs: list[tuple[str, subprocess.Popen[str]]] = []
            print_lock = threading.Lock()
            threads: list[threading.Thread] = []

            def _stream_proc(label: str, proc: subprocess.Popen[str]) -> None:
                if proc.stdout is None:
                    return
                for line in proc.stdout:
                    with print_lock:
                        print(f"[{label}] {line}", end="", flush=True)

            for bid in targets:
                cmd = [sys.executable, "-m", "sebbuild_poe2.cli", "unified", bid, "--workers", str(per_w)]
                if args.stages:
                    cmd.extend(["--stages", str(args.stages)])
                if args.output_dir is not None:
                    cmd.extend(["--output-dir", str(args.output_dir / bid)])
                if args.results_json is not None:
                    cmd.extend(["--results-json", str(args.results_json.with_name(f"{bid}_{args.results_json.name}"))])
                if args.no_upload:
                    cmd.append("--no-upload")
                if args.skip_pob_ehp:
                    cmd.append("--skip-pob-ehp")
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                procs.append((bid, proc))
                t = threading.Thread(target=_stream_proc, args=(bid, proc), daemon=True)
                t.start()
                threads.append(t)
            for t in threads:
                t.join()
            for _, proc in procs:
                proc.wait()
                if proc.returncode != 0:
                    all_ok = False
            return 0 if all_ok else 1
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
                    export_dir=out_dir,
                )
            else:
                _show_prog = os.environ.get("SEBBUILD_PROGRESS", "").strip().lower() in ("1", "true", "yes")
                results = optimize_build(spec, stages=stage_list, config=cfg)
                results.save_json(res_path)
                if _show_prog:
                    print(f"[{bid}] Exporting builds + live PoB2 dual-set EHP verification...", flush=True)
                # Always export OFFLINE first and run 4-pillar audit BEFORE any poe.ninja upload!
                exp_summary = export_unified_build(
                    results,
                    output_dir=out_dir,
                    upload=False,
                    verify_pob_ehp=not args.skip_pob_ehp,
                )
                if _show_prog:
                    print(f"[{bid}] Running 4-pillar audit...", flush=True)
                report = audit_unified_results(
                    results,
                    export_dir=exp_summary.output_dir,
                    stage_docs=exp_summary.stage_docs,
                )
                if report.passed and not args.no_upload:
                    if not args.skip_pob_ehp and results.pob_ehp_verification:
                        _default_res_path = (out_dir / f"{spec.build_id}_unified_results.json").resolve()
                        if res_path.resolve() != _default_res_path:
                            results.save_json(res_path)
                    export_unified_build(
                        results,
                        output_dir=out_dir,
                        upload=True,
                        verify_pob_ehp=False,
                    )
                elif not args.skip_pob_ehp and results.pob_ehp_verification:
                    _default_res_path = (out_dir / f"{spec.build_id}_unified_results.json").resolve()
                    if res_path.resolve() != _default_res_path:
                        results.save_json(res_path)
                else:
                    results.save_json(res_path)
            print(json.dumps(report.summary, indent=2))
            if not report.passed:
                all_ok = False
                for f in report.findings:
                    if f.severity in ("CRITICAL", "HIGH"):
                        print(f"[{f.severity}] P{f.pillar} {f.stage} {f.code}: {f.message}", file=sys.stderr)
        return 0 if all_ok else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
