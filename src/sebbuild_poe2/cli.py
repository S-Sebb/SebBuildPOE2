"""Unified CLI entrypoint for SebBuildPOE2."""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sebbuild",
        description="PoE2 1.0 discrete-event combat simulators, tree optimizers, and 10-stage BuildPlanner generators.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Generate 10-stage .build packs and PoB2 XML exports")
    p_build.add_argument("target", choices=["invoker", "maa", "all"])
    p_build.add_argument("--no-upload", action="store_true", help="Skip poe.ninja upload and reuse existing link")

    p_opt = sub.add_parser("optimize", help="Run full discrete-event passive tree optimization")
    p_opt.add_argument("target", choices=["invoker", "maa"])

    args = parser.parse_args(argv)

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
        if args.target == "invoker":
            import runpy

            runpy.run_module("sebbuild_poe2.invoker.optimizer", run_name="__main__")
        else:
            from sebbuild_poe2.maa_sword import optimizer as maa_opt

            maa_opt.main()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
