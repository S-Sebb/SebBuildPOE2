#!/usr/bin/env python3
"""Where do a finished build's numbers come from, and do any of them rest on a broken rule?

  winner.py --exe POE_EFFECT --work DIR [--threads 12] [--rules effects.json]... RESULTS_JSON

Removes every item, item line, augment, anoint, jewel, passive cluster, support and gem
one at a time in every stage, and ranks the contributions to boss, clear and
Expedition DPS and EHP. Writes WORK/contributions.tsv and WORK/flags.txt, and exits
with status 2 when something must be looked at before the numbers are trusted.
"""

import argparse
import collections
import os
import re
import sys
import time

from common import (
    CORE,
    DB,
    PRIMARY,
    REPO,
    Runner,
    changes,
    core,
    intent,
    load_results,
    read_json,
)

# One line worth more than this share of a result is unusual. A line that lifts a
# result by more than half gives a third of it.
BIG_LINE = 0.25
NOTHING = ["Effect check"]


def plain(line):
    return re.sub(r"\[([^\]|]*\|)?([^\]]*)\]", r"\2", line).replace("\n", " ")


def clusters(tree, nodes):
    """Allocated notables and keystones, each with the small nodes only it needs."""
    nodes = list(nodes)
    have = set(nodes)
    near = {
        n: [x for x in tree[n].get("out", []) + tree[n].get("in", []) if x in have]
        for n in nodes
        if n in tree
    }
    out = []
    for n in nodes:
        if n not in near or not (tree[n].get("isNotable") or tree[n].get("isKeystone")):
            continue
        group, grown = [n], True
        # Walk outwards through small nodes with no other branch.
        while grown:
            grown = False
            for m in list(group):
                for x in near[m]:
                    small = not (
                        tree[x].get("isNotable")
                        or tree[x].get("isKeystone")
                        or tree[x].get("isJewelSocket")
                    )
                    if (
                        x not in group
                        and small
                        and not tree[x].get("isGenericAttribute")
                        and len([y for y in near.get(x, []) if y not in group]) <= 1
                    ):
                        group.append(x)
                        grown = True
        out.append((tree[n]["name"], group))
    return out


def removals(stage, st, tree):
    """(part, kind, text, patch without it)."""
    for slot, it in st["items"].items():
        if not it:
            continue
        name = f"{slot} {it['name']}"
        yield name, "item", f"{it['rarity']} {it['base_name']}", {"items": {slot: None}}
        for field in (
            "unique_lines",
            "implicit_lines_override",
            "corrupted_implicit_lines",
        ):
            lines = it.get(field) or []
            for i, line in enumerate(lines):
                left = lines[:i] + lines[i + 1 :]
                yield (
                    name,
                    "line",
                    line,
                    {
                        "items": {
                            slot: {
                                **it,
                                field: left
                                or (
                                    NOTHING
                                    if field != "corrupted_implicit_lines"
                                    else []
                                ),
                            }
                        }
                    },
                )
        for i, a in enumerate(it.get("affixes") or []):
            yield (
                name,
                "line",
                a["text"],
                {
                    "items": {
                        slot: {
                            **it,
                            "affixes": it["affixes"][:i] + it["affixes"][i + 1 :],
                        }
                    }
                },
            )
        for i, a in enumerate(it.get("augments") or []):
            yield (
                name,
                "augment",
                a,
                {
                    "items": {
                        slot: {
                            **it,
                            "augments": it["augments"][:i] + it["augments"][i + 1 :],
                        }
                    }
                },
            )
        if it.get("anoint_node"):
            yield (
                name,
                "anoint",
                it.get("anoint_name") or str(it["anoint_node"]),
                {"items": {slot: {**it, "anoint_node": None, "anoint_name": None}}},
            )
    for sock, j in (st.get("jewels") or {}).items():
        name = f"jewel {j.get('name') or j.get('family')} [{sock}]"
        rest = {k: v for k, v in st["jewels"].items() if k != sock}
        yield name, "jewel", j.get("family", ""), {"jewels": rest}
        for i, m in enumerate(j.get("mods") or []):
            less = {**j, "mods": j["mods"][:i] + j["mods"][i + 1 :]}
            yield (
                name,
                "line",
                f"{m.get('mod_key') or m.get('stat_key')} {m.get('value')}",
                {"jewels": {**rest, sock: less}},
            )
    for i, s in enumerate(st["skills"]):
        rest = st["skills"][:i] + st["skills"][i + 1 :]
        if s["role"] not in PRIMARY:
            yield s["name"], "gem", s["role"], {"skills": rest}
        if s["quality"]:
            yield (
                s["name"],
                "quality",
                f"{s['quality']}% quality",
                {
                    "skills": st["skills"][:i]
                    + [{**s, "quality": 0}]
                    + st["skills"][i + 1 :]
                },
            )
        for k, sup in enumerate(s["supports"]):
            less = {**s, "supports": s["supports"][:k] + s["supports"][k + 1 :]}
            yield (
                s["name"],
                "support",
                sup,
                {"skills": st["skills"][:i] + [less] + st["skills"][i + 1 :]},
            )
    for field in ("shared_nodes", "ws1_nodes", "ws2_nodes", "ws3_nodes", "asc_nodes"):
        for name, group in clusters(tree, st[field]):
            gone = set(group)
            what = "ascendancy" if field == "asc_nodes" else "passive"
            lines = " / ".join(
                plain(x) for n in group for x in tree[n].get("stats", [])
            )
            yield (
                f"{name} ({len(group)} nodes)",
                what,
                lines,
                {field: [n for n in st[field] if n not in gone]},
            )


def drawbacks(part, kind, text, sup, prims):
    """Drawback lines of a part, as the game words them."""
    if kind == "line":
        return [text] if intent(text) < 0 else []
    if kind == "support":
        return [x for x in sup.get(text, {}).get("explicits", []) if intent(x) < 0]
    return []


def stem(text):
    return re.sub(r"[\d.]+", "#", text).lower().strip()


def known_faults(files):
    """{(owner, wording)} and {owner} whose rules failed effect.py."""
    bad = {}
    for f in files:
        for r in read_json(f):
            if r["result"] in ("no_effect", "wrong_direction", "out_of_scope"):
                bad.setdefault((r["owner"], stem(r["rule"])), r)
                if r["rule"] == "whole gem":
                    bad.setdefault((r["owner"], ""), r)
                bad.setdefault(("", stem(r["rule"])), r)
    return bad


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("results")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument(
        "--rules", action="append", default=[], help="effects.json written by effect.py"
    )
    a = ap.parse_args()
    t = time.time()
    run = Runner(a.exe, a.work, a.threads)
    build, states = load_results(a.results)
    tree = read_json(REPO, "data/reference/tree-1.0.0.json")["nodes"]
    sup = {s["name"]: s for s in read_json(REPO, DB, "supports_1.0.1.json")["supports"]}
    aug = read_json(REPO, DB, "augments_1.0.json")["augments"]
    bad = known_faults(a.rules)

    cases, parts = [], []
    for n, st in states.items():
        cases.append({"key": f"{n}", "build_id": build, "stage": n, "state": st})
        for i, (part, kind, text, patch) in enumerate(removals(n, st, tree)):
            key = f"{n}#{i}"
            cases.append({"key": key, "base": f"{n}", "ref": f"{n}", "patch": patch})
            parts.append((n, key, part, kind, text))
    res = run.run(cases)

    rows, flags = [], []
    for n, key, part, kind, text in parts:
        r = res[key]
        d = changes(r)
        # Share of today's result lost without the part. Negative: better without it.
        share = {m: -x for m, x in core(d).items()}
        rows.append((n, part, kind, text, share, bool(d)))
        name = (
            part.split(" ", 1)[1]
            if kind in ("line", "augment", "item") and " " in part
            else part
        )

        def flag(level, what, n=n, part=part, text=text, share=share):
            flags.append(
                (
                    level,
                    max((abs(x) for x in share.values()), default=0),
                    n,
                    part,
                    text,
                    what,
                )
            )

        lines = [text]
        if kind == "augment":
            m = re.match(r"(.*) \((.*)\)$", text)
            lines = (
                aug.get(m.group(1), {})
                .get("slots", {})
                .get(m.group(2), {})
                .get("lines", [])
                if m
                else []
            )
            for x in lines:
                if intent(x) < 0:
                    flag(1, f"drawback not separable from its augment: {x}")
        for x in drawbacks(part, kind, text, sup, None):
            if kind == "line" and not d:
                flag(0, "DRAWBACK WITHOUT EFFECT")
            elif (
                kind == "line"
                and share
                and max(share.values()) > 0.005
                and min(share.values()) >= -0.005
            ):
                flag(0, "DRAWBACK THAT HELPS")
        if (
            kind in ("line", "support", "augment")
            and share
            and max(share.values()) > BIG_LINE
        ):
            m = max(share, key=share.get)
            flag(1, f"gives {share[m]:.0%} of {m}")
        for x in (
            lines
            if kind in ("line", "augment")
            else [""]
            if kind == "support"
            else text.split(" / ")
            if kind in ("passive", "ascendancy")
            else []
        ):
            owner = text if kind == "support" else name
            r = bad.get((owner, stem(x))) or (
                bad.get(("", stem(x))) if x and kind != "support" else None
            )
            if r and r["result"] != "no_effect":
                flag(
                    1,
                    f"rests on a rule flagged {r['result']}: {x or r['rule']} ({r['why'] or r.get('change', '')})",
                )
            elif r and kind == "support":
                flag(2, "this support has no effect in any context")
        if kind == "support":
            for (owner, rule), r in bad.items():
                if (
                    owner == text
                    and rule
                    and r["source"] == "support stat"
                    and r["result"] == "no_effect"
                    and intent(stat_sentence(r["rule"])) < 0
                ):
                    flag(0, f"DRAWBACK WITHOUT EFFECT: {r['rule']}")

    os.makedirs(a.work, exist_ok=True)
    rows.sort(key=lambda r: (r[0], -max((abs(x) for x in r[4].values()), default=0)))
    with open(os.path.join(a.work, "contributions.tsv"), "w") as f:
        f.write("stage\tpart\tkind\ttext\t" + "\t".join(CORE) + "\n")
        for n, part, kind, text, share, _ in rows:
            f.write(
                "\t".join(
                    [
                        str(n),
                        part,
                        kind,
                        plain(text),
                        *(f"{share.get(m, 0):.4f}" for m in CORE),
                    ]
                )
                + "\n"
            )
    # The same finding in several stages is one line, led by the largest share.
    merged = collections.OrderedDict()
    for f in sorted(flags, key=lambda f: (f[0], -f[1])):
        merged.setdefault((f[0], f[3], f[4], re.sub(r"[\d.]+%", "%", f[5])), []).append(
            f
        )
    out = []
    for (level, part, text, _), fs in merged.items():
        out.append(
            f"{('STOP', 'check', 'note')[level]:6}stages {','.join(str(x) for x in sorted({f[2] for f in fs}))}  {part} | {plain(text)[:110]} | {fs[0][5]}"
        )
    with open(os.path.join(a.work, "flags.txt"), "w") as f:
        f.write("\n".join(out) + "\n")
    last = max(states)
    print(
        f"{build}: {len(parts)} removals in {len(states)} stages, {time.time() - t:.1f} s"
    )
    print(f"largest contributions in stage {last}:")
    for n, part, kind, text, share, _ in [r for r in rows if r[0] == last][:12]:
        print(
            f"  {part[:40]:40} {kind:10} {plain(text)[:46]:46} "
            + " ".join(
                f"{m.split('_')[0]} {share.get(m, 0):+.0%}"
                for m in ("boss_dps", "clear_dps", "exp_dps", "ehp2")
            )
        )
    print("\n".join(out))
    sys.exit(2 if any(f[0] == 0 for f in flags) else 0)


def stat_sentence(stat):
    from gems import stat_words

    return stat_words(stat)


if __name__ == "__main__":
    main()
