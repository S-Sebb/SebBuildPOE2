"""Unified CLI entrypoint for SebBuildPOE2."""

from __future__ import annotations

import argparse
import json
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
        help="Persist winning Invoker optimization results to data/results/invoker_results.json",
    )
    p_opt.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Max worker processes for Invoker optimization (default: min(24, cpu_count))",
    )

    p_compare = sub.add_parser(
        "compare", help="Replay complete public PoB2 XMLs under the local Pinnacle configuration"
    )
    p_compare.add_argument("skill", choices=["Shadow Assault", "Blade of Night", "Cyclone", "Worldcutter"])
    p_compare.add_argument("tier", choices=["late", "chase"])
    p_compare.add_argument("xml", type=Path, nargs="+")

    p_bench = sub.add_parser("benchmark", help="Replay final support comparisons and detect stale evidence")
    p_bench.add_argument("target", choices=["invoker", "maa", "all"])
    p_bench.add_argument("--write", action="store_true", help="Refresh benchmark evidence in saved results")
    p_bench.add_argument("--workers", type=int, default=4)

    p_ver = sub.add_parser("version", help="Print project version and per-build manifest versions")
    p_ver.add_argument("--json", action="store_true", help="Output version metadata as JSON")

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

            inv_opt.main(max_workers=args.workers, write_results=args.write)
        if args.target in ("maa", "all"):
            from sebbuild_poe2.maa_sword import optimizer as maa_opt

            maa_opt.main()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
