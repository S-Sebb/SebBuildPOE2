#!/usr/bin/env python3
"""Ask the original Python evaluator about the rules effect.py flagged.

  second_opinion.py --repo PY_REPO --out OUT_JSON [--threads 12] QUESTIONS_JSON...

Run with an interpreter that has the old evaluator's dependencies. PY_REPO holds its
`src/` and `native/`. The questions come from `effect.py --questions`: per rule,
pairs of states and data folders with and without it. The old evaluator must take its
data folder from EFFECT_ROOT (set DATA_DIR in its core/paths.py). The answer is a lead, not truth: the old
evaluator was neither complete nor always right.
"""

import argparse
import json
import multiprocessing
import os
import sys

METRICS = ("boss", "clear", "expedition")


def evaluate(args):
    build, state = args
    from sebbuild_poe2.unified import optimizer, sim, specs

    # Saved jewels use another format, and it has no placebo gems or augments.
    state = {**state, "jewels": {}}
    state["items"] = {
        k: {**i, "augments": [], "socket_count": 0}
        for k, i in state["items"].items()
        if i
    }
    state["skills"] = [
        {**s, "supports": [x for x in s["supports"] if "Placebo" not in x]}
        for s in state["skills"]
    ]
    try:
        r = sim.evaluate_build_state(
            optimizer.deserialize_build_state(state, specs.get_build_spec(build))
        )
    except Exception as e:
        return f"{type(e).__name__}: {e}"[:160]
    out = {f"{m}_dps": getattr(r, m).dps for m in METRICS}
    for i, (s, d) in enumerate(
        ((r.ws1_stats, r.defense_ws1), (r.ws2_stats, r.defense_ws2)), 1
    ):
        for src, pre in ((s, f"ws{i}."), (d, f"def{i}.")):
            for k, v in vars(src).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out[pre + k] = float(v)
    return out


def one_root(args):
    """All states that use one data folder. Each folder gets a fresh process, because
    the old evaluator loads its data once."""
    repo, root, jobs = args
    sys.path.insert(0, os.path.join(repo, "src"))
    os.environ["EFFECT_ROOT"] = root
    return [evaluate(j) for j in jobs]


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("cases", nargs="+", help="files written by effect.py --questions")
    ap.add_argument("--out", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--threads", type=int, default=12)
    a = ap.parse_args()
    rules = []
    for c in a.cases:
        with open(c) as f:
            rules += json.load(f)
    todo, place = {}, {}
    # Augments are left out of the old states, so it cannot answer for them.
    rules = [r for r in rules if r["source"] != "augment"]
    for r in rules:
        for pair in r["pairs"]:
            for side in ("without", "with"):
                root, st = pair[side]
                k = root + json.dumps(st, sort_keys=True)
                if k not in place:
                    jobs = todo.setdefault(root, [])
                    place[k] = (root, len(jobs))
                    jobs.append((pair["build"], st))
                pair[side] = place[k]
    parts = [
        (a.repo, root, jobs[i : i + 400], i)
        for root, jobs in todo.items()
        for i in range(0, len(jobs), 400)
    ]
    res = {}
    with multiprocessing.Pool(a.threads, maxtasksperchild=1) as pool:
        for (_, root, _, i), got in zip(
            parts, pool.imap(one_root, [p[:3] for p in parts], chunksize=1)
        ):
            for n, x in enumerate(got):
                res[root, i + n] = x
    out = []
    for r in rules:
        answer, best, why = "no change", {}, ""
        for pair in r["pairs"]:
            x, y = (res[pair[k]] for k in ("without", "with"))
            if isinstance(x, str) or isinstance(y, str):
                why = y if isinstance(y, str) else x
                continue
            d = {
                m: [x[m], y[m]]
                for m in x
                if m in y and abs(x[m] - y[m]) > 1e-9 * (1 + abs(x[m]))
            }
            if d:
                answer = "changes"
                if len(d) > len(best):
                    best = d
        if answer == "no change" and why:
            answer = "cannot run"
        out.append(
            {
                **{k: r[k] for k in ("source", "owner", "rule")},
                "python": answer,
                "why": why,
                "d": best,
            }
        )
    with open(a.out, "w") as f:
        json.dump(out, f)
    print(
        len(res),
        "evaluations",
        {
            k: sum(o["python"] == k for o in out)
            for k in ("changes", "no change", "cannot run")
        },
    )


if __name__ == "__main__":
    main()
