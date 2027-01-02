#!/usr/bin/env python3
"""What do top players use, and what does our simulator make of it?

  python3 -I public_builds.py import --cli SEBBUILD --work DIR CORPUS      reads the PoB2 files
  python3 -I public_builds.py learn  --work DIR                            writes data/reference/public_choices.json
  python3 -I public_builds.py check  --work DIR --cli SEBBUILD --exe POE_EFFECT
                                                  simulates the closest characters, takes them
                                                  apart, and writes WORK/findings.tsv

CORPUS is a checkout of https://github.com/pobredux/corpus-public (CC BY 4.0). Only its newest
Path of Exile 2 league is read. Which characters count for a build comes from the ascendancies
and weapon classes in our finished results (--ours), so nothing here names a build or a choice.
findings.tsv lists popular lines we ignore, popular choices that are worth nothing or a loss, and
popular choices that are worth something but that none of our results uses.
Popularity is a lead, never a proof: `learn` only orders what the search tries, and the file holds
counts only, no characters. The corpus files are untrusted and stay out of this repository. Snapshots
of one character count once, and a character that shares only the ascendancy or only the weapon class
counts for less. The import takes 20 s, the check half an hour the first time.
"""

import argparse
import collections
import glob
import itertools
import json
import os
import re
import statistics
import subprocess
import sys

# The corpus is untrusted, so run this with `python3 -I`, which leaves our folder out.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import CORE, DB, REPO, Runner, read_json, rel
from winner import plain, removals

OURS = sorted(glob.glob(os.path.join(REPO, "builds", "*", "*_unified_results.json")))
OUT = os.path.join(REPO, "data", "reference", "public_choices.json")
CREDIT = {
    "source": "PoB Redux build corpus, https://github.com/pobredux/corpus-public",
    "license": "CC BY 4.0, https://creativecommons.org/licenses/by/4.0/",
    "changes": "Counted over characters by pkg/poe_effect/public_builds.py. No build is stored.",
}
BATCH = 24
# A character that shares only the ascendancy or only the weapon says less about a build.
PARTIAL = 0.35
# Fewer characters than this are one player's idea.
ENOUGH = 4


# --- reading -----------------------------------------------------------------


def newest_league(corpus):
    """Usable builds of the league with the newest dated snapshot, oldest snapshot first."""
    snaps = [
        s
        for s in read_json(corpus, "manifest.json")["snapshots"]
        if s["game"] == "poe2"
    ]
    league = max(snaps, key=lambda s: re.sub(r"^\D.*", "", s["snapshot"]))["league"]

    def age(s):
        m = re.match(r"(hour|day|week)-(\d+)$", s["snapshot"])
        return (
            (0, {"hour": 1, "day": 24, "week": 168}[m[1]] * int(m[2]), "")
            if m
            else (1, 0, s["snapshot"])
        )

    for s in sorted((s for s in snaps if s["league"] == league), key=age):
        for b in read_json(corpus, s["index"])["builds"]:
            if not b["flags"] and not b["duplicateOf"]:
                yield os.path.join(corpus, s["path"], "builds", b["id"] + ".xml")


def scopes(files):
    """Our builds: id, ascendancies, weapon classes and the endgame stages of all their results."""
    out = {}
    for f in files:
        d = read_json(f)
        scope = out.setdefault(
            d["build_id"],
            {
                "id": d["build_id"],
                "ascendancies": d["allowed_ascendancies"],
                "weapons": d["allowed_weapon_classes"],
                "states": [],
            },
        )
        scope["states"] += [v["state"] for k, v in d["stages"].items() if int(k) >= 7]
    return list(out.values())


def same_character(files):
    """{file: character}. Two files that share the id of a unique item are one character."""
    parent = {f: f for f in files}

    def top(x):
        while parent[x] != x:
            x = parent[x]
        return x

    owner = {}
    for f in files:
        with open(f) as h:
            for u in set(re.findall(r"Unique ID: ([0-9a-f]{20,})", h.read())):
                parent[top(f)] = top(owner.setdefault(u, f))
    return {f: top(f) for f in files}


def run_cli(cli, files, out, *more):
    """Runs `sebbuild import` in batches and keeps what is already there."""
    os.makedirs(out, exist_ok=True)
    for i, part in enumerate(itertools.batched(files, BATCH)):
        to = os.path.join(out, f"{i:04}.json")
        if os.path.exists(to):
            continue
        p = subprocess.run(
            [cli, "--repo-root", REPO, "import", *part, "--json", *more],
            capture_output=True,
            text=True,
        )
        if not p.stdout.strip():
            raise SystemExit(p.stderr)
        with open(to + ".part", "w") as f:
            f.write(p.stdout)
        os.replace(to + ".part", to)


def imported(work, kind="import"):
    """Rows of `sebbuild import`, in the order of the snapshots."""
    rows = [
        r
        for f in sorted(glob.glob(os.path.join(work, kind, "*.json")))
        for r in read_json(f)
        if "state" in r
    ]
    who = same_character([r["file"] for r in rows])
    for r in rows:
        r["who"] = who[r["file"]]
    return rows


def weapon_classes(state, classes):
    """Classes held in the two weapon sets that every character has."""
    held = set()
    for n in (1, 2):
        for hand in ("Weapon", "Offhand"):
            it = state["items"].get(f"{hand}{n}")
            if it:
                held.add(classes.get(it["base_name"], ""))
    return held


def fit(row, scope, classes):
    """How much a character says about one of our builds: 1, PARTIAL or 0."""
    same = (row["state"]["ascendancy_id"] in scope["ascendancies"]) + bool(
        weapon_classes(row["state"], classes) & set(scope["weapons"])
    )
    return (0, PARTIAL, 1)[same]


# --- choices -----------------------------------------------------------------


def slot_kind(slot):
    """Left and right ring, or the same weapon in another set, are one place."""
    return re.sub(r"\d+$", "", slot)


def choices(st, tree):
    """Everything a player picked, as tuples. Rare items only count with their base."""
    out = set()
    for field in ("shared_nodes", "ws1_nodes", "ws2_nodes", "ws3_nodes"):
        for n in st[field]:
            t = tree.get(str(n), {})
            if t.get("isKeystone") or t.get("isNotable"):
                # Some ascendancies grant passives that are chosen per weapon set.
                out.add(("ascendancy" if t.get("ascendancyId") else "passive", int(n)))
    out |= {("ascendancy", int(n)) for n in st["asc_nodes"]}
    for slot, it in st["items"].items():
        if not it:
            continue
        kind = slot_kind(slot)
        if it["rarity"] == "Unique":
            out.add(("unique", kind, it["name"]))
        else:
            out.add(("base", kind, it["base_name"]))
        out |= {("augment", kind, a) for a in it.get("augments") or []}
        if it.get("anoint_node"):
            out.add(("anoint", int(it["anoint_node"])))
    for j in (st.get("jewels") or {}).values():
        if not (j.get("family") or "").startswith("rare"):
            out.add(("jewel", j["family"]))
    for s in st["skills"]:
        if not s.get("enabled", True):
            continue
        if not s.get("is_ascendancy_granted") and not s.get("granted_by_item"):
            out.add(("skill", s["name"]))
        out |= {("support", s["name"], x) for x in s["supports"]}
    return out


def shares(people):
    """{choice: weighted share of the characters that ever used it}."""
    total = sum(w for w, _ in people)
    c = collections.Counter()
    for w, loadouts in people:
        for x in set().union(*loadouts):
            c[x] += w
    return {x: n / total for x, n in c.items()}


def combinations(people, share, size=6):
    """Choices made together far more often than chance, grown from each popular choice.

    Starts with one choice and adds the one most of its users also have, as long as that one
    is clearly rarer among everyone else and enough characters hold the whole set at once.
    """
    total = sum(w for w, _ in people)
    builds = [(w, i, l) for i, (w, loadouts) in enumerate(people) for l in loadouts]
    solo = ("base", "ascendancy")
    names = sorted(x for x, s in share.items() if x[0] not in solo and s < 0.95)
    at = {x: {k for k, b in enumerate(builds) if x in b[2]} for x in names}
    whole = {x: len({builds[k][1] for k in at[x]}) for x in names}
    names = [x for x in names if whole[x] >= ENOUGH]

    def weight(ks):
        return sum({builds[k][1]: builds[k][0] for k in ks}.values())

    found = {}
    for first in names:
        have, ks = [first], at[first]
        while len(have) < size:
            base, best = weight(ks), None
            for x in names:
                both = ks & at[x]
                if x in have or len({builds[k][1] for k in both}) < ENOUGH:
                    continue
                p = weight(both) / base
                # A support also needs the skill it belongs to.
                if p < 0.5 or p < 1.4 * share[x]:
                    continue
                if best is None or (p, x) > best[:2]:
                    best = (p, x, both)
            if best is None:
                break
            have.append(best[1])
            ks = best[2]
            # How much likelier than if everyone chose each part on their own.
            expected = 1.0
            for x in have:
                expected *= share[x]
            found[tuple(sorted(have))] = (weight(ks) / total, expected)
    out = [(s, c) for c, (s, e) in found.items() if s > 2 * e]
    out.sort(key=lambda t: (-t[0], -len(t[1]), t[1]))
    # A set inside a larger one that nearly as many use adds nothing.
    kept = []
    for s, c in out:
        # So does a set that shares most of its parts with one already kept.
        if not any(set(c) < set(d) and s < 1.15 * t for t, d in out) and not any(
            len(set(c) & set(d)) > 0.6 * len(set(c) | set(d)) for _, d in kept
        ):
            kept.append((s, c))
    return kept


def gather(rows, scope, classes, tree):
    """[(weight, loadouts)] per character, and how many match fully and partly."""
    by = collections.defaultdict(list)
    for r in rows:
        w = fit(r, scope, classes)
        if w:
            by[r["who"]].append((w, choices(r["state"], tree)))
    people = [(max(w for w, _ in v), [c for _, c in v]) for _, v in sorted(by.items())]
    full, part = sum(w == 1 for w, _ in people), sum(w < 1 for w, _ in people)
    # However many share only one thing, together they never outweigh the exact matches.
    most = min(PARTIAL, full / part) if full and part else PARTIAL
    return [(1 if w == 1 else most, c) for w, c in people], full, part


# --- learn -------------------------------------------------------------------

LIST_MIN = 0.06
LIST_MAX = 60
SETS_MAX = 80


def learn(a):
    tree, classes = tables()
    rows = imported(a.work)
    groups = []
    for scope in scopes(a.ours):
        people, full, part = gather(rows, scope, classes, tree)
        share = shares(people)
        # Only the same ascendancy can choose its passives.
        own = shares(
            [
                p
                for p in people
                if any(
                    is_of(tree, x[1], scope)
                    for c in p[1]
                    for x in c
                    if x[0] == "ascendancy"
                )
            ]
            or people
        )
        for x in [x for x in share if x[0] == "ascendancy"]:
            share.pop(x)
            if is_of(tree, x[1], scope):
                share[x] = own[x]
        single = collections.defaultdict(list)
        for x, s in sorted(share.items(), key=lambda t: (-t[1], t[0])):
            if s >= LIST_MIN and len(single[x[0]]) < LIST_MAX:
                single[x[0]].append([round(s, 3), *x[1:]])
        together = [
            [round(s, 3), [list(x) for x in c]]
            for s, c in combinations(people, share)[:SETS_MAX]
        ]
        groups.append(
            {
                "ascendancies": scope["ascendancies"],
                "weapon_classes": scope["weapons"],
                "characters": full,
                "partly_matching": part,
                "single": dict(sorted(single.items())),
                "together": together,
            }
        )
        print(
            f"{scope['id']}: {full} characters match, {part} partly, {len(together)} combinations"
        )
    write_lines(a.out, {**CREDIT, "groups": groups})
    print(a.out, os.path.getsize(a.out), "bytes")


def is_of(tree, node, scope):
    return tree.get(str(node), {}).get("ascendancyId") in scope["ascendancies"]


def write_lines(path, d):
    """One entry per line, so that a renewed file shows a readable difference."""
    dump = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    out = ["{"]
    for k in CREDIT:
        out.append(f"{dump(k)}:{dump(d[k])},")
    out.append('"groups":[')
    for i, g in enumerate(d["groups"]):
        out.append("{")
        for k in ("ascendancies", "weapon_classes", "characters", "partly_matching"):
            out.append(f"{dump(k)}:{dump(g[k])},")
        out.append('"single":{')
        kinds = list(g["single"].items())
        for j, (k, xs) in enumerate(kinds):
            rows = ",\n".join(dump(x) for x in xs)
            out.append(f"{dump(k)}:[\n{rows}\n]{',' if j + 1 < len(kinds) else ''}")
        out.append('},"together":[')
        out.append(",\n".join(dump(x) for x in g["together"]))
        out.append("]}" + ("," if i + 1 < len(d["groups"]) else ""))
    out.append("]}")
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")


def tables():
    tree = read_json(REPO, "data/reference/tree-1.0.0.json")["nodes"]
    bases = read_json(REPO, DB, "bases_1.0.json")["bases"]
    return tree, {n: b["item_class"] for n, b in bases.items()}


# --- check -------------------------------------------------------------------

# A choice is popular from this share of the characters, and worthless below this change.
POPULAR = 0.15
WORTHLESS = 0.003
MOST_BUILDS = 30


def part_of(kind, name, text, by_name):
    """The choice that a removal of winner.py takes away, or None."""
    if kind in ("passive", "ascendancy"):
        ids = by_name.get(re.sub(r" \(\d+ nodes\)$", "", name), [])
        kinds = ("passive", "ascendancy") if kind == "passive" else (kind,)
        return [(k, n) for k in kinds for n in ids]
    slot, _, rest = name.partition(" ")
    if kind == "item" and text.startswith("Unique"):
        return [("unique", slot_kind(slot), rest)]
    if kind == "augment":
        return [("augment", slot_kind(slot), text)]
    if kind == "support":
        return [("support", name, text)]
    if kind == "gem":
        return [("skill", name)]
    if kind == "jewel":
        return [("jewel", text)]
    return []


def worth(run, tree, rows, only=None):
    """{choice: [largest relative loss of any result without it, one per character]}.

    The short fights have no positions, so area and movement cannot count there. With `only`,
    just these choices are removed, and Clear and Expedition come from the long replays.
    """
    by_name = collections.defaultdict(list)
    for n, t in tree.items():
        if t.get("isNotable") or t.get("isKeystone"):
            by_name[t["name"]].append(int(n))
    out = collections.defaultdict(list)
    for r in rows:
        base = {
            "key": "b",
            "build_id": r["build_id"],
            "stage": r["stage"],
            "state": r["state"],
        }
        cases, parts = [{**base, "mapping": only is not None}], []
        for name, kind, text, patch in removals(r["stage"], r["state"], tree):
            if only is not None and not only & set(part_of(kind, name, text, by_name)):
                continue
            cases.append(
                {"key": str(len(parts)), "base": "b", "ref": "b", "patch": patch}
            )
            parts.append((name, kind, text))
        res = run.run(cases)
        mine = choices(r["state"], tree)
        for i, (name, kind, text) in enumerate(parts):
            d = res.get(str(i), {}).get("d", {})
            loss = {m: -rel(d[m]) for m in CORE if m in d}
            top = max(loss.values(), default=0.0)
            for x in part_of(kind, name, text, by_name):
                if x in mine or kind == "ascendancy":
                    out[x].append((top, loss))
    return out


def stem(line):
    return re.sub(r"[-+]?\d+(\.\d+)?", "#", plain(line))


def check(a):
    tree, classes = tables()
    rows = imported(a.work)
    run = Runner(a.exe, os.path.join(a.work, "effect"), a.threads)
    found = []
    for scope in scopes(a.ours):
        people, full, part = gather(rows, scope, classes, tree)
        share = shares(people)
        latest = {r["who"]: r for r in rows if fit(r, scope, classes)}
        # The closest characters first, then the highest levels.
        near = sorted(
            latest.values(),
            key=lambda r: (-fit(r, scope, classes), -r["level"], r["file"]),
        )
        run_cli(
            a.cli,
            [r["file"] for r in near[:MOST_BUILDS]],
            os.path.join(a.work, "sim-" + scope["id"]),
        )
        mine = [
            r
            for r in imported(a.work, "sim-" + scope["id"])
            if r.get("boss_dps", 0) > 0
        ]
        value = worth(run, tree, mine)
        popular = {x for x, s in share.items() if s >= POPULAR}
        unseen = {
            x
            for x in popular
            if abs(statistics.median([t for t, _ in value.get(x, [(1, 0)])]))
            < WORTHLESS
        }
        value.update(worth(run, tree, mine, unseen))
        held = collections.Counter(x for r in mine for x in choices(r["state"], tree))
        ours = [choices(st, tree) for st in scope["states"]]
        name_of = lambda x: (
            tree.get(str(x[1]), {}).get("name", str(x[1]))
            if x[0] in ("passive", "ascendancy", "anoint")
            else " / ".join(x[1:])
        )
        silent = collections.defaultdict(list)
        # Ignored lines, by character.
        users = collections.defaultdict(float)
        owners, harm = collections.defaultdict(collections.Counter), {}
        for who, r in latest.items():
            w = fit(r, scope, classes)
            for line, owner, kind, bad in {
                (stem(i["line"]), i["owner"], i["kind"], i["drawback"])
                for i in r["ignored"]
            }:
                owners[line][owner] += 1
                harm[line] = bad
                if kind != "support":
                    silent[owner].append(line)
            for line in {stem(i["line"]) for i in r["ignored"]}:
                users[line] += w
        all_w = sum(fit(r, scope, classes) for r in latest.values())
        for line, w in users.items():
            s = w / all_w
            if s >= POPULAR:
                who = ", ".join(n for n, _ in owners[line].most_common(3))
                kind = "drawback not applied" if harm[line] else "ignored line"
                found.append((scope["id"], s, kind, line, "", who))
        for x, s in share.items():
            if s < POPULAR or x[0] in ("base", "anoint"):
                continue
            got = [t for t, _ in value.get(x, [])]
            # Main skills are never removed, so a skill most use as one has no value here.
            if len(got) < 3 or 2 * len(got) < held[x]:
                continue
            mid = statistics.median(got)
            used = any(x in c for c in ours)
            label = name_of(x)
            if abs(mid) < WORTHLESS:
                why = sorted(set(silent.get(label.split(" / ")[-1], [])))[:2]
                cause = (
                    "missing rule: " + "; ".join(why)
                    if why
                    else "modelled, but worth nothing in these builds"
                )
                found.append(
                    (scope["id"], s, f"worthless {x[0]}", label, f"{mid:.3f}", cause)
                )
            elif not used and mid > 0:
                found.append(
                    (
                        scope["id"],
                        s,
                        f"never in ours: {x[0]}",
                        label,
                        f"{mid:.3f}",
                        "price, rule or search",
                    )
                )
            elif mid < -WORTHLESS:
                found.append(
                    (
                        scope["id"],
                        s,
                        f"harmful {x[0]}",
                        label,
                        f"{mid:.3f}",
                        "modelled as a loss",
                    )
                )
        print(
            f"{scope['id']}: {full} characters match, {part} partly, {len(mine)} taken apart"
        )
    # Popularity times what it would be worth if it counted, where that is known.
    found.sort(key=lambda t: (-t[1], t[2], t[3]))
    with open(os.path.join(a.work, "findings.tsv"), "w") as f:
        f.write("build\tshare\tkind\twhat\tworth\tlikely cause or owner\n")
        for b, s, k, what, v, why in found:
            f.write(f"{b}\t{s:.2f}\t{k}\t{what}\t{v}\t{why}\n")
    print(len(found), "findings")


# --- import ------------------------------------------------------------------


def run_import(a):
    tree, classes = tables()
    del tree
    want = scopes(a.ours)
    names = {c for s in want for c in s["weapons"]}
    bases = {b for b, c in classes.items() if c in names}
    files = []
    for f in newest_league(a.corpus):
        with open(f) as h:
            text = h.read()
        asc = re.search(r'ascendClassName="([^"]*)"', text)
        if (asc and any(asc[1] in s["ascendancies"] for s in want)) or any(
            f"\n{b}\n" in text for b in bases
        ):
            files.append(f)
    print(len(files), "files")
    run_cli(a.cli, files, os.path.join(a.work, "import"), "--no-sim")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("what", choices=("import", "learn", "check"))
    ap.add_argument("corpus", nargs="?")
    ap.add_argument("--work", required=True)
    ap.add_argument("--ours", nargs="+", default=OURS, help="finished results")
    ap.add_argument("--cli")
    ap.add_argument("--exe")
    ap.add_argument("--threads", type=int, default=3)
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args()
    {"import": run_import, "learn": learn, "check": check}[a.what](a)


if __name__ == "__main__":
    main()
