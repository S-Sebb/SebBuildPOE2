#!/usr/bin/env python3
"""Does every rule in the game data change the final numbers of some build?

  effect.py --exe POE_EFFECT --work DIR [--threads 12] [--only supports,...] RESULTS_JSON[:STAGE,...]...

Adds or removes one rule at a time, evaluates, and writes one row per rule to
WORK/effects.tsv plus WORK/summary.txt. One source takes 10 to 60 s. `--only` takes supports,
cards (active and Spirit gems), flasks (and charms), uniques, affixes (also corrupted, desecrated,
implicits, augments) and passives.

The rule is the only difference between two evaluations: a line, gem, item or node is added to a
state, or one statistic is deleted from a copy of the game data, which is then loaded again.
Contexts come from the rule: every skill a support fits, weapon classes and skill kinds its text
names, real links of saved builds. Supports and augments are compared with an inert placebo in the
same socket, because one more link or Rune can matter by itself. Results:
  effect             some result changed, in a plausible direction
  no_effect          nothing changed in any suitable context
  wrong_direction    a bonus only hurt, or a drawback only helped
  out_of_scope       acts with a weapon the text excludes
  unexpected_metric  changed only results the text does not mention
  no_context         no suitable context found. Not a pass
  by_name            code keyed by the gem's or item's name acts, so the line cannot be separated
  fixed_in_code, not_read   a number on a gem card that changes nothing when altered. The first has
                     the same number in code near the gem's name, which is a hint only
  rejected, grants_skill    the evaluator refused the item, or the skill is tested as a gem
`priority` 1 makes builds look stronger than they are, 2 is usable but gains nothing, 3 cannot be
picked by the optimizer. `stored` names values that reached the resolved stats: with no_effect the
rule was lost after the parser, without it before. Direction is judged from the wording alone, and a
gem's Spirit cost is not an effect, so read the line before believing a flag.
"""

import argparse
import collections
import json
import os
import re
import time

import gear
import gems
from common import Runner, intent
from lab import Lab, find_hosts

SOURCES = {
    "supports": gems.supports,
    "cards": gems.cards,
    "flasks": gear.flasks,
    "uniques": gear.uniques,
    "affixes": gear.affixes,
    "passives": gear.passives,
}


def priority(r):
    """1: makes builds look stronger than they are. 2: the optimizer may use it and
    gains nothing. 3: the optimizer cannot pick it, so it is only a missed option."""
    if r["result"] not in (
        "no_effect",
        "wrong_direction",
        "out_of_scope",
        "unexpected_metric",
    ):
        return ""
    if r.get("usable") is False:
        return "3"
    words = (
        gems.stat_words(r["rule"])
        if r["source"] == "support stat"
        else r.get("says") or r["rule"]
    )
    if (
        r["result"] in ("out_of_scope", "wrong_direction")
        or intent(
            words
            if r["rule"] == "whole gem"
            else r["rule"]
            if r["source"] != "support stat"
            else words
        )
        < 0
    ):
        return "1"
    return "2"


def write(lab, out):
    for r in lab.rows:
        r["priority"] = priority(r)
    cols = [
        "priority",
        "result",
        "source",
        "owner",
        "rule",
        "change",
        "size",
        "why",
        "topic",
        "contexts",
        "moved",
        "best",
        "metrics",
        "stored",
        "says",
        "hosts",
        "worn",
    ]
    seen = [c for c in cols if any(c in r for r in lab.rows)]
    with open(os.path.join(out, "effects.tsv"), "w") as f:
        f.write("\t".join(seen) + "\n")
        f.writelines(
            "\t".join(
                re.sub(
                    r"\s+",
                    " ",
                    f"{r.get(c, ''):.4f}"
                    if isinstance(r.get(c), float)
                    else str(r.get(c, "")),
                )
                for c in seen
            )
            + "\n"
            for r in sorted(
                lab.rows,
                key=lambda r: (
                    r["priority"] or "9",
                    r["source"],
                    r["result"],
                    -r.get("size", 0),
                    r["owner"],
                ),
            )
        )
    with open(os.path.join(out, "effects.json"), "w") as f:
        json.dump(lab.rows, f)
    table = collections.Counter((r["source"], r["result"]) for r in lab.rows)
    kinds = sorted({k for _, k in table})
    lines = ["source".ljust(18) + "".join(k.rjust(19) for k in kinds)]
    for s in sorted({s for s, _ in table}):
        lines.append(s.ljust(18) + "".join(str(table[s, k]).rjust(19) for k in kinds))
    text = "\n".join(lines)
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write(text + "\n")
    print(text)


def measure(run, builds, only, names=None):
    """Result rows for some sources, or only for the supports, uniques and augments named."""
    lab = Lab(run, builds)
    lab.names = names
    lab.hosts = find_hosts(lab)
    for name in only:
        SOURCES[name](lab, lab.hosts)
    return lab.rows


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("builds", nargs="+", metavar="RESULTS_JSON[:STAGE,...]")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument("--only", default=",".join(SOURCES))
    a = ap.parse_args()
    builds = []
    for b in a.builds:
        path, _, st = b.partition(":")
        builds.append((path, {int(x) for x in st.split(",")} if st else set()))
    t = time.time()
    lab = Lab(Runner(a.exe, a.work, a.threads), builds)
    hosts = lab.hosts = find_hosts(lab)
    print(
        f"{time.time() - t:5.1f} s  contexts for {sum(map(bool, hosts.values()))} of {len(lab.skills)} skills"
    )
    for name in a.only.split(","):
        SOURCES[name](lab, hosts)
        print(
            f"{time.time() - t:5.1f} s  {name}, {lab.run.evaluated} evaluations so far"
        )
    write(lab, a.work)


if __name__ == "__main__":
    main()
