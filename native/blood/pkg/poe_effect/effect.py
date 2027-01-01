#!/usr/bin/env python3
"""Does every rule in the game data change the final numbers of some build?

  effect.py --exe POE_EFFECT --work DIR [--threads 12] [--only supports,...] RESULTS_JSON[:STAGE,...]...

Adds or removes one rule at a time, evaluates, and writes one row per rule to
WORK/effects.tsv plus WORK/summary.txt. See README.md for the method and results.
"""

import argparse
import collections
import concurrent.futures
import json
import os
import re
import shutil
import time

from common import (
    DB,
    PRIMARY,
    REPO,
    UNMEASURED,
    Runner,
    altered_root,
    blank,
    changes,
    clone,
    core,
    groups,
    intent,
    load_results,
    metric_group,
    read_json,
    skill,
)

ROOTS_AT_ONCE = 240  # altered data folders kept on disk at a time


class Lab:
    """The evaluator, the game data and the build states rules are tested in."""

    def __init__(self, runner, builds, root=REPO):
        self.run, self.root, self.work = runner, root, runner.work
        cat = runner.catalog()
        self.skills = {x["name"]: x for x in cat if x["kind"] == "skill"}
        self.bases = {x["name"]: x for x in cat if x["kind"] == "base"}
        self.affixes = [x for x in cat if x["kind"] == "affix"]
        self.states, self.defs = {}, []
        for path, stages in builds:
            build, all_states = load_results(path)
            tag = f"{build}{len(self.states)}"
            for n, st in all_states.items():
                if stages and n not in stages:
                    continue
                key = f"{tag}-{n}"
                self.states[key] = st
                self.defs.append(
                    {"key": key, "build_id": build, "stage": n, "state": st}
                )
        self.rows = []

    def data(self, name):
        return read_json(self.root, DB, name)

    def eval(self, cases, root=None):
        return self.run.run(self.defs + cases, root)

    def eval_altered(self, jobs, root=None):
        """jobs: [(name, {file: text} or function returning it, [case])] -> {key: result}"""
        out = {}
        top = os.path.join(self.work, "roots")
        for i in range(0, len(jobs), ROOTS_AT_ONCE):
            part = jobs[i : i + ROOTS_AT_ONCE]
            shutil.rmtree(top, ignore_errors=True)

            def make(j):
                files = j[1]() if callable(j[1]) else j[1]
                return altered_root(top, j[0], files, self.root)

            with concurrent.futures.ThreadPoolExecutor(8) as ex:
                paths = list(ex.map(make, part))
            cases = [{**c, "root": p} for p, j in zip(paths, part) for c in j[2]]
            out.update(self.eval(cases, root))
        shutil.rmtree(top, ignore_errors=True)
        return out

    def add(self, source, owner, rule, result, **more):
        self.rows.append(
            {"source": source, "owner": owner, "rule": rule, "result": result, **more}
        )


# --- results ------------------------------------------------------------------


def judge(
    lab,
    source,
    owner,
    rule,
    tests,
    text=None,
    removed=False,
    missing="",
    want=None,
    **more,
):
    """One row from [(context, result)] of adding (or removing) exactly this rule."""
    text = rule if text is None else text
    tests = [(c, r) for c, r in tests if "d" in r]
    if not tests:
        lab.add(
            source, owner, rule, "no_context", why=missing or "no legal context", **more
        )
        return "no_context"
    moved = []
    for c, r in tests:
        d = {m: (v[::-1] if removed else v) for m, v in changes(r).items()}
        if d:
            moved.append((c, d))
    info = {"contexts": len(tests), "moved": len(moved), **more}
    stored = collections.Counter(
        k.split(":", 1)[1] for _, r in tests for k in r.get("stored", {})
    )
    info["stored"] = " ".join(k for k, _ in stored.most_common(4))
    if not moved:
        why = missing or (
            "only price, requirements or legality changed"
            if any(r["d"] or r["new_errors"] or r["old_errors"] for _, r in tests)
            else ""
        )
        hit = UNMEASURED.search(text)
        info["topic"] = hit.group(0).strip().lower() if hit else ""
        result = "no_context" if missing else "no_effect"
        lab.add(source, owner, rule, result, why=why, **info)
        return result
    # The context with the largest change in a result players see.
    best = max(
        moved,
        key=lambda cd: (
            max((abs(x) for x in core(cd[1]).values()), default=0),
            len(cd[1]),
        ),
    )
    cores = {
        m: [core(d)[m] for _, d in moved if m in core(d)]
        for m in ("boss_dps", "clear_dps", "exp_dps", "ehp1", "ehp2")
    }
    info["best"] = best[0]
    info["change"] = " ".join(f"{m}{x:+.1%}" for m, x in core(best[1]).items())
    info["size"] = max((abs(x) for x in core(best[1]).values()), default=0)
    info["metrics"] = " ".join(
        sorted(
            {re.sub(r"^(boss|clear|exp|def\d|ws\d|ally\.\d)\.", "", m) for m in best[1]}
        )[:12]
    )
    want = intent(text) if want is None else want
    # Short fights are lumpy, so one context can move the wrong way by chance or
    # because a dearer skill runs out of mana. Never moving the right way is a fault.
    ups = [x for v in cores.values() for x in v if x > 0.005]
    downs = [x for v in cores.values() for x in v if x < -0.005]
    result = "effect"
    if want > 0 and downs and not ups or want < 0 and ups and not downs:
        result = "wrong_direction"
    about = groups(text)
    if result == "effect" and len(about) == 1:
        touched = {metric_group(m) for _, d in moved for m in d} - {"other"}
        # Life, mana and defences legitimately feed damage in some builds, so a
        # defence rule is suspicious only when no defence moved at all.
        if (
            about == {"offence"}
            and "defence" in touched
            and "offence" not in touched
            or about == {"defence"}
            and touched == {"offence"}
        ):
            result = "unexpected_metric"
    lab.add(source, owner, rule, result, why=missing, **info)
    return result


# --- contexts for gems --------------------------------------------------------

WEAPONS = (
    "Daggers",
    "One Hand Swords",
    "Two Hand Swords",
    "Claws",
    "Quarterstaves",
    "Spears",
    "One Hand Axes",
    "Two Hand Axes",
    "One Hand Maces",
    "Two Hand Maces",
    "Flails",
    "Bows",
    "Crossbows",
    "Wands",
    "Staves",
    "Sceptres",
    "Talismans",
)
TWO_HANDED = re.compile(r"Two Hand|Quarterstaves|Bows|Staves|Talismans")


def weapon_patch(lab, cls, level):
    best = max(
        (b for b in lab.bases.values() if b["class"] == cls and b["level"] <= level),
        key=lambda b: b["level"],
        default=None,
    )
    if best is None:
        return None
    p = {"Weapon1": blank("Weapon1", best["name"]), "Weapon2": None, "Offhand2": None}
    p["Offhand1"] = None if TWO_HANDED.search(cls) else blank("Offhand1", best["name"])
    return p


def host_patch(lab, state, name, role, supports=(), q=0, lv=20):
    """The state's skills with `name` as the only main skill, or as one more skill."""
    info = lab.skills[name]
    rest = [s for s in state["skills"] if s["name"] != name]
    if role == "main":
        rest = [s for s in rest if s["role"] not in PRIMARY]
        return {
            "skills": [skill(name, supports, "both", lv=lv, q=q)] + rest,
            "primary_boss_skill": name,
            "primary_clear_skill": name,
        }
    kind = (
        "herald"
        if info["herald"]
        else "banner"
        if info["banner"]
        else "spirit"
        if info["spirit"]
        else "utility"
    )
    return {"skills": rest + [skill(name, supports, kind, lv=lv, q=q)]}


def find_hosts(lab):
    """{skill: [(context key, base key, role, item patch)]}, each with a weapon the skill can use."""
    cases, plan = [], {}
    for base, st in lab.states.items():
        level = 60 if int(base.rsplit("-", 1)[1]) < 7 else 78
        for name in lab.skills:
            for role in ("main", "extra"):
                for cls in ("",) + WEAPONS:
                    items = weapon_patch(lab, cls, level) if cls else {}
                    if items is None or (cls and role == "extra"):
                        continue
                    key = f"{base}|{name}|{role}|{cls}"
                    patch = host_patch(lab, st, name, role)
                    if items:
                        patch["items"] = items
                    plan[key] = (base, name, role, items)
                    cases.append({"key": key, "base": base, "patch": patch})
    res = lab.eval(cases)
    hosts = collections.defaultdict(list)
    for base in lab.states:
        for name in lab.skills:
            for role in ("main", "extra"):
                good = []
                for cls in ("",) + WEAPONS:
                    key = f"{base}|{name}|{role}|{cls}"
                    r = res.get(key)
                    if not r or any(
                        f"skill {name} incompatible" in e
                        or f"Primary skill {name} cannot" in e
                        for e in r["errors"]
                    ):
                        continue
                    if role == "main" and r["m"]["boss_dps"] + r["m"]["clear_dps"] <= 0:
                        continue
                    good.append(
                        (key, *plan[key][:1], role, plan[key][3], r["m"]["boss_dps"])
                    )
                # The worn weapon, and otherwise the two classes that suit the skill best.
                worn = [g for g in good if g[0].endswith("|")]
                hosts[name] += worn or sorted(good, key=lambda g: -g[4])[:2]
    return hosts


# --- support gems -------------------------------------------------------------

# Inert gems added to the test data. Comparing a gem with one of these in the same
# link leaves only its rules, not the effect of one more link.
PLACEBOS = [
    "Effect Check Placebo A",
    "Effect Check Placebo B",
    "Effect Check Placebo C",
]
NO_COST = {
    "cost_multiplier_pct": 100,
    "reservation_multiplier_pct": None,
    "reservation_spirit": 0,
    "additional_reservation_spirit": 0,
    "cooldown_s": None,
}


def support_data(lab):
    """The support data with placebos, and with every cost multiplier neutral.
    Costs are tested as rules of their own: otherwise a dearer gem in a build short
    of mana looks like a drawback of whatever its text says."""
    data = lab.data("supports_1.0.1.json")
    plain = next(s for s in data["supports"] if s["name"] == "Brutality II")
    for i, name in enumerate(PLACEBOS):
        data["supports"].append(
            {
                **plain,
                **NO_COST,
                "name": name,
                "slug": name.replace(" ", "_"),
                "gem_families": [name],
                "metadata_id": f"Placebo{i}",
                "all_metadata_ids": [f"Placebo{i}"],
                "constant_stats": [],
                "ggpk_stats": [],
                "explicits": [],
                "require_skill_types": [],
                "exclude_skill_types": [],
                "add_skill_types": [],
                "support_req_str": 0,
                "support_req_dex": 0,
                "support_req_int": 0,
            }
        )
    costs = {s["name"]: s["cost_multiplier_pct"] for s in data["supports"]}
    for s in data["supports"]:
        s["cost_multiplier_pct"] = 100
    return data, costs


def supports(lab, hosts):
    data, costs = support_data(lab)
    raw = json.dumps(data)
    gems = [
        s
        for s in data["supports"]
        if s["obtainable_in_101"] and s["name"] not in PLACEBOS
    ]
    fits = collections.defaultdict(list)
    for k in lab.skills.values():
        for s in k["supports"]:
            fits[s].append(k["name"])
    worn = {s["name"] for st in lab.states.values() for s in st["skills"]}
    cases, tests = {}, collections.defaultdict(list)

    def add(name, base, arena, patch, links):
        """Compare `name` with a placebo as the last of `links` + 1 supports."""
        ref = f"{arena}|{'+'.join(links)}"
        if ref not in cases:
            cases[ref] = {
                "key": ref,
                "base": base,
                "patch": patch(links + PLACEBOS[2:]),
            }
        case = {
            "key": f"{ref}>{name}",
            "base": base,
            "ref": ref,
            "patch": patch(links + [name]),
        }
        cases[case["key"]] = case
        tests[name].append(case)

    for g in gems:
        name = g["name"]
        order = sorted(fits[name], key=lambda n: (n not in worn, n))
        # Every skill once, then the remaining states, up to a fixed number.
        seen, first, later = set(), [], []
        for n in order:
            for h in hosts[n]:
                (later if (n, h[2]) in seen else first).append((h, n))
                seen.add((n, h[2]))
        for h, n in (first + later)[:48]:
            for extra in (0, 1, 2) if g["is_lineage"] else (0,):

                def patch(sup, h=h, n=n):
                    p = host_patch(lab, lab.states[h[1]], n, h[2], sup)
                    return {**p, "items": h[3]} if h[3] else p

                add(name, h[1], h[0], patch, PLACEBOS[:extra])
    # Real links: swap the last support of each worn skill.
    for base, st in lab.states.items():
        for i, sk in enumerate(st["skills"]):
            if not sk["supports"] or sk["name"] not in lab.skills:
                continue

            def patch(sup, st=st, i=i):
                sks = clone(st["skills"])
                sks[i]["supports"] = sup
                return {"skills": sks}

            for name in lab.skills[sk["name"]]["supports"]:
                if name not in sk["supports"][:-1]:
                    add(name, base, f"{base}|{sk['name']}", patch, sk["supports"][:-1])
    top = os.path.join(lab.work, "placebo")
    shutil.rmtree(top, ignore_errors=True)
    root = altered_root(
        lab.work, "placebo", {f"{DB}/supports_1.0.1.json": raw}, lab.root
    )
    res = lab.eval(list(cases.values()), root)

    def legal(name, r):
        return "d" in r and not any(
            name in e and ("nvalid supports" in e or "exceeds max" in e)
            for e in r["new_errors"]
        )

    # Each statistic on its own: delete it from the data, keep the gem linked.
    # A gem that no test state uses only acts in its own cases. One altered folder
    # can therefore drop one statistic from each of these at once.
    index = {s["name"]: i for i, s in enumerate(data["supports"])}
    shared = {
        x for st in lab.states.values() for s in st["skills"] for x in s["supports"]
    }
    parts, batches, nth = (
        collections.defaultdict(list),
        collections.defaultdict(lambda: ([], [])),
        collections.Counter(),
    )

    def edited(edits):
        def make():
            d = json.loads(raw)
            for name, change in edits:
                change(d["supports"][index[name]])
            return {f"{DB}/supports_1.0.1.json": json.dumps(d)}

        return make

    for g in gems:
        name = g["name"]
        tests[name] = ok = [c for c in tests[name] if legal(name, res[c["key"]])]
        if not ok:
            continue

        # Contexts where the gem matters most first, each on another skill, then any other.
        def weight(c):
            r = res[c["key"]]
            return -max(
                [abs(x) for x in core(r["d"]).values()] + [1e-9 * len(changes(r))]
            )

        seen, pick = set(), []
        for c in sorted(ok, key=weight):
            host = c["key"].split("|")[1]
            if host not in seen:
                seen.add(host)
                pick.append(c)
        pick = pick[:14]

        def part(label, tag, change, name=name, pick=pick):
            nth[name] += 1
            edits, todo = batches[(name, tag) if name in shared else nth[name]]
            edits.append((name, change))
            todo.extend(
                {
                    "key": f"{name}#{tag}#{c['key']}",
                    "base": c["base"],
                    "patch": c["patch"],
                }
                for c in pick
            )
            parts[name].append(
                (label, [(c["key"], f"{name}#{tag}#{c['key']}") for c in pick])
            )

        for i, (stat, val) in enumerate(g["constant_stats"]):
            part(
                f"{stat} = {val:g}", f"c{i}", lambda d, i=i: d["constant_stats"].pop(i)
            )
        for i, stat in enumerate(g["ggpk_stats"]):
            part(stat, f"g{i}", lambda d, i=i: d["ggpk_stats"].pop(i))
        if costs[name] not in (None, 100):
            part(
                f"cost multiplier {costs[name]}%",
                "cost",
                lambda d, name=name: d.update(cost_multiplier_pct=costs[name]),
            )
        for field in (
            "reservation_multiplier_pct",
            "reservation_spirit",
            "additional_reservation_spirit",
            "cooldown_s",
        ):
            if g[field] not in (None, 0, 100):
                part(
                    f"{field} {g[field]}",
                    field,
                    lambda d, field=field: d.update({field: NO_COST[field]}),
                )
        part(
            "",
            "empty",
            lambda d: d.update(NO_COST, constant_stats=[], ggpk_stats=[], explicits=[]),
        )
    alt = lab.eval_altered(
        [(f"s{i}", edited(e), todo) for i, (e, todo) in enumerate(batches.values())],
        root,
    )
    shutil.rmtree(top)

    for g in gems:
        name = g["name"]
        text = " / ".join(g["explicits"])
        extra = {
            "says": text,
            "hosts": len(fits[name]),
            "worn": sum(h in worn for h in fits[name]),
            "key": g["metadata_id"],
        }
        if not fits[name]:
            lab.add(
                "support",
                name,
                "whole gem",
                "no_context",
                why="no compatible skill in the evaluator",
                **extra,
            )
            continue
        # Several lines: only judge the direction when they agree.
        says = {intent(x) for x in g["explicits"]}
        whole = judge(
            lab,
            "support",
            name,
            "whole gem",
            [(c["key"], res[c["key"]]) for c in tests[name]],
            text=text,
            want=says.pop() if len(says) == 1 else 0,
            **extra,
        )
        # Does the gem still act once its statistics are gone? Then code keyed by its name does it.
        by_name = False
        for label, keys in parts[name]:
            if label:
                continue
            for k, key in keys:
                gone = alt[key].get("d", {})
                for m, (a, b) in changes(res[k]).items():
                    if abs(gone.get(m, (b, b))[1] - a) > 1e-6 * (1 + abs(a)):
                        by_name = True
        for label, keys in parts[name]:
            if not label:
                continue
            tested = [(k, alt[key]) for k, key in keys]
            is_cost = label.startswith("cost multiplier")
            if by_name and not any(changes(r) for _, r in tested) and not is_cost:
                lab.add(
                    "support stat",
                    name,
                    label,
                    "by_name",
                    why="code keyed by the gem's name acts, so this statistic cannot be separated",
                    contexts=len(tested),
                    **extra,
                )
            else:
                source = (
                    "support cost"
                    if is_cost
                    or not re.search("_", label.split(" ")[0])
                    or label.split(" ")[0] in NO_COST
                    else "support stat"
                )
                judge(
                    lab,
                    source,
                    name,
                    label,
                    tested,
                    text=label if source == "support cost" else stat_words(label),
                    removed=not is_cost,
                    **extra,
                )


def stat_words(stat):
    """A statistic id as a sentence `intent` and `groups` understand."""
    name, _, val = stat.partition(" = ")
    neg = val.startswith("-")
    t = name.replace("_", " ").replace("+%", "increased").replace("%", "")
    if neg:
        t = t.replace("increased", "reduced") if "increased" in t else "-1 " + t
    return t


SOURCES = {"supports": supports}


def write(lab, out):
    cols = [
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
                key=lambda r: (r["source"], r["result"], -r.get("size", 0), r["owner"]),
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
    hosts = find_hosts(lab)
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
