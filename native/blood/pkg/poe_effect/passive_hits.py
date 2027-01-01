#!/usr/bin/env python3
"""Compare what each allocated notable, mastery and keystone does to one hit with PoB2.

  passive_hits.py --exe POE_EFFECT --work DIR --xml BUILD_PACK.xml [--moment rage=30] RESULTS_JSON STAGE [SKILL...]

Takes the passives away one at a time, on both sides, with their path kept. Prints those
whose change in average hit, crit or speed differs from PoB2's by more than `--limit`.
Needs the PoB2 environment of hits.py. Anointed passives are left out.
"""

import argparse
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from common import REPO, Runner, altered_root, load_results
from hits import MOMENTS, as_main

TREE = "data/reference/tree-1.0.0.json"
SETS = ("shared_nodes", "ws1_nodes", "ws2_nodes", "ws3_nodes", "asc_nodes")
PARTS = (
    "average hit",
    "before mitigation",
    "crit chance",
    "crit effect",
    "uses per second",
)


def ours(u):
    return (
        u["average_hit"],
        sum(u["pre"]),
        100 * u["crit_chance"],
        u["crit_mult"],
        1 / u["attack_time"],
    )


def theirs(r):
    h = r["main"] or r["output"]
    pre = sum(
        h.get(f"{t}StoredHitAvg", 0)
        for t in ("Physical", "Fire", "Cold", "Lightning", "Chaos")
    )
    return (
        h.get("AverageHit", 0) * h.get("HitChance", 100) / 100,
        pre,
        h.get("CritChance", 0),
        h.get("CritEffect", 0),
        h.get("Speed", 0),
    )


def clean(line):
    return re.sub(r"\[(?:[^\]|]*\|)?([^\]]*)\]", r"\1", line).replace("\n", " ")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("results")
    ap.add_argument("stage", type=int)
    ap.add_argument("skills", nargs="*", help="default: the boss and clear skill")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--xml", required=True)
    ap.add_argument("--moment", default="")
    ap.add_argument("--config", default="{}", help="more PoB2 configuration, as JSON")
    ap.add_argument("--limit", type=float, default=0.03)
    ap.add_argument("--all", action="store_true", help="small passives too")
    ap.add_argument("--threads", type=int, default=6)
    a = ap.parse_args()
    moment = {
        k: float(v) for k, _, v in (x.partition("=") for x in a.moment.split(",") if x)
    }
    config = json.loads(a.config)
    for k, v in moment.items():
        config.update(MOMENTS[k](v))
    at = {k: v if k in ("rage", "frenzy") else bool(v) for k, v in moment.items()}
    build, states = load_results(a.results)
    state = states[a.stage]
    skills = a.skills or list(
        dict.fromkeys((state["primary_boss_skill"], state["primary_clear_skill"]))
    )
    with open(os.path.join(REPO, TREE)) as f:
        tree = json.load(f)
    nodes = tree["nodes"]
    taken = [str(n) for s in SETS for n in state.get(s, [])]
    ids = [
        n
        for n in dict.fromkeys(taken)
        if n in nodes
        and nodes[n].get("stats")
        and (a.all or nodes[n].get("isNotable") or nodes[n].get("isKeystone"))
    ]
    cases = [
        {
            "key": s,
            "build_id": build,
            "stage": a.stage,
            "state": {**state, **as_main(state, s)},
            "hit": at,
        }
        for s in skills
    ]
    run = Runner(a.exe, a.work, 1)
    base = run.run(cases)

    # A class has its own version of some passives.
    twins = {}
    for c in tree["classes"]:
        for n, twin in ((c or {}).get("overridePairs") or {}).items():
            twins.setdefault(str(n), []).append(str(twin))

    def without(n):
        gone = [nodes[n]] + [tree["skillOverrides"][t] for t in twins.get(n, [])]
        saved = [g["stats"] for g in gone]
        for g in gone:
            g["stats"] = []
        text = json.dumps(tree, separators=(",", ":"))
        for g, stats in zip(gone, saved):
            g["stats"] = stats
        return n, text

    def dropped(n):
        # The simulator knows Weapon Masteries by id, not by text, and nothing hangs on one.
        if not nodes[n]["name"].startswith("Weapon Mastery"):
            return cases
        gone = {s: [x for x in state.get(s, []) if str(x) != n] for s in SETS}
        return [{**c, "state": {**c["state"], **gone}} for c in cases]

    def measure(job):
        n, text = job
        name = f"without-{os.getpid()}-{n}"
        top = altered_root(a.work, name, {TREE: text})
        try:
            return n, run.run(dropped(n), top)
        finally:
            subprocess.run(["rm", "-r", top], check=True)

    with ThreadPoolExecutor(a.threads) as pool:
        bare = dict(pool.map(measure, map(without, ids)))
    src = os.environ["SEBBUILD_POB2_SRC"]
    out = os.path.abspath(os.path.join(a.work, f"pob{os.getpid()}.json"))
    lua = os.path.join(REPO, "native/blood/pkg/poe_pobdiff/hits.lua")
    p = subprocess.run(
        [os.environ["SEBBUILD_LUAJIT"], lua, os.path.abspath(a.xml), str(a.stage), out]
        + [json.dumps(config), *skills],
        cwd=src,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "HITS_WITHOUT": ",".join(ids),
            "LUA_PATH": f"{src}/../runtime/lua/?.lua;{src}/../runtime/lua/?/init.lua;{src}/?.lua;;",
        },
    )
    if p.returncode:
        raise SystemExit("\n".join(p.stderr.splitlines()[-8:]))
    with open(out) as f:
        pob = json.load(f)
    os.remove(out)
    for s in skills:
        part = next(
            (r for r in pob if r["skill"] == s and r.get("statSet", 1) == 1), {}
        )
        print(
            f"\n{s}, stage {a.stage}, {a.moment or 'no conditions'}, {len(ids)} passives"
        )
        if "main" not in part or "level" not in base[s]:
            print("  not in this build on both sides")
            continue
        u0, t0 = ours(base[s]), theirs(part)
        print(
            "  whole build, ours / PoB2: "
            + ", ".join(f"{k} {x:.4g} / {y:.4g}" for k, x, y in zip(PARTS, u0, t0))
        )
        same = 0
        for n in ids:
            if n not in part["without"]:
                print(f"  {nodes[n]['name']} [{n}]: not allocated in PoB2")
                continue
            u, t = ours(bare[n][s]), theirs(part["without"][n])
            # What having the passive is worth, as a factor.
            pairs = [
                (k, x0 / x if x else 0, y0 / y if y else 0)
                for k, x0, x, y0, y in zip(PARTS, u0, u, t0, t)
            ]
            off = [(k, x, y) for k, x, y in pairs if y and abs(x / y - 1) > a.limit]
            fight = base[s]["dps"] / bare[n][s]["dps"] - 1 if bare[n][s]["dps"] else 0
            if not off:
                same += 1
                continue
            lines = " / ".join(map(clean, nodes[n]["stats"]))
            print(
                f"  {nodes[n]['name']} [{n}]: "
                + ", ".join(
                    f"{k} {x - 1:+.1%} ours, {y - 1:+.1%} PoB2" for k, x, y in off
                )
                + f", whole fight {fight:+.1%} ours | {lines}"
            )
        print(f"  {same} passives agree within {a.limit:.0%}")


if __name__ == "__main__":
    main()
