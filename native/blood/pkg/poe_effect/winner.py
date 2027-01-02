#!/usr/bin/env python3
"""Where do a finished build's numbers come from, and do any of them rest on a broken rule?

  winner.py --exe POE_EFFECT --work DIR [--threads 12] [--rules effects.json]... RESULTS_JSON

Removes every item, item line, augment, anoint, jewel, passive cluster, support and gem
one at a time in every stage, and ranks the contributions to boss, clear and
Expedition DPS and EHP. Writes WORK/contributions.tsv and WORK/flags.txt, and exits
with status 2 when something must be looked at before the numbers are trusted. In flags.txt:
  STOP    a drawback line that costs nothing or helps, or a passive that acts on a weapon set
          without the weapon its text needs
  check   one line, support or augment that gives over 25% of a result, or that rests on a rule
          effect.py flagged
  note    a drawback that cannot matter in this build, or a support that does nothing
"""

import argparse
import collections
import json
import os
import re
import shutil
import sys
import time

import effect
from common import (
    CORE,
    DB,
    NOTHING,
    PRIMARY,
    REPO,
    UNMEASURED,
    Runner,
    altered_root,
    blank,
    changes,
    core,
    intent,
    load_results,
    read_json,
)
from gear import affix
from gems import stat_words

# One line worth more than this share of a result is unusual. A line that lifts a
# result by more than half gives a third of it.
BIG_LINE = 0.25
# A slower or shorter skill that helps by less than this is a matter of rotation.
TIMING = 0.10
PACKS = (
    ("chayula_dagger_en", "chayula_dagger"),
    ("maa_sword_zh_tw", "maa_sword"),
)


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
                                    [NOTHING]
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
        if not s.get("enabled", True):
            continue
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


WEAPONS = {
    "bow": "Bows",
    "crossbow": "Crossbows",
    "mace": "Maces",
    "quarterstaff": "Quarterstaves",
    "quarterstave": "Quarterstaves",
    "spear": "Spears",
    "staff": "Staves",
    "stave": "Staves",
    "wand": "Wands",
    "sceptre": "Sceptres",
    "flail": "Flails",
    "axe": "Axes",
    "sword": "Swords",
    "dagger": "Daggers",
    "claw": "Claws",
    "talisman": "Talismans",
}
NEEDS = re.compile(
    r"\b(?:with|while (?:wielding|holding)) (?:an? |your )?("
    + "|".join(WEAPONS)
    + r")s?\b(?! skill)",
    re.IGNORECASE,
)


def misfit(text, state, classes):
    """Weapon sets (1 and 2) in which a line's weapon condition does not hold."""
    text = plain(text)
    need, dual = (
        NEEDS.search(text),
        re.search(r"while dual wielding", text, re.IGNORECASE),
    )
    if not (need or dual) or " or " in text:
        return []
    out = []
    for n in (1, 2):
        worn = [
            (state["items"].get(f"{s}{n}") or state["items"].get(f"{s}1") or {}).get(
                "base_name"
            )
            for s in ("Weapon", "Offhand")
        ]
        kinds = [classes.get(b, "") for b in worn]
        armed = [
            k for k in kinds if k and not re.search("Shields|Bucklers|Foci|Quivers", k)
        ]
        if (dual and len(armed) < 2) or (
            need and not any(k.endswith(WEAPONS[need.group(1).lower()]) for k in armed)
        ):
            out.append(n)
    return out


def scope_checks(states, raw_tree, classes):
    """(line, new tree text, {stage: weapon sets it does not fit}) for allocated passives."""
    lines = collections.defaultdict(dict)
    for n, st in states.items():
        for field in ("shared_nodes", "ws1_nodes", "ws2_nodes"):
            for nid in st[field]:
                for line in raw_tree["nodes"].get(nid, {}).get("stats", []):
                    bad = [
                        x
                        for x in misfit(line, st, classes)
                        if field != f"ws{3 - x}_nodes"
                    ]
                    if bad:
                        lines[line].setdefault(n, set()).update(bad)
    for line, where in lines.items():

        def edit(line=line):
            d = {
                **raw_tree,
                "nodes": {
                    k: {**v, "stats": [x for x in v.get("stats", []) if x != line]}
                    for k, v in raw_tree["nodes"].items()
                },
            }
            return json.dumps(d)

        yield line, edit, where


def data_drawbacks(states, raw_sup, raw_aug):
    """(part, file, new text, stages, wording, statistic) for each drawback of a worn support or augment."""
    worn, socketed = collections.defaultdict(set), collections.defaultdict(set)
    for n, st in states.items():
        for s in st["skills"]:
            for x in s["supports"]:
                worn[x].add(n)
        for it in st["items"].values():
            for x in (it or {}).get("augments") or []:
                socketed[x].add(n)
    for i, g in enumerate(raw_sup["supports"]):
        for field in ("constant_stats", "ggpk_stats") if g["name"] in worn else ():
            for k, stat in enumerate(g[field]):
                text = stat if isinstance(stat, str) else f"{stat[0]} = {stat[1]:g}"
                words = stat_words(text)
                if intent(words) < 0:

                    def edit(i=i, field=field, k=k):
                        d = json.loads(json.dumps(raw_sup))
                        d["supports"][i][field].pop(k)
                        return json.dumps(d)

                    yield (
                        g["name"],
                        f"{DB}/supports_1.0.1.json",
                        edit,
                        sorted(worn[g["name"]]),
                        words,
                        text.split(" = ")[0],
                    )
    for full, where in socketed.items():
        m = re.match(r"(.*) \((.*)\)$", full)
        lines = (
            raw_aug["augments"]
            .get(m.group(1), {})
            .get("slots", {})
            .get(m.group(2), {})
            .get("lines", [])
            if m
            else []
        )
        for k, line in enumerate(lines):
            if intent(line) < 0:

                def edit(m=m, k=k):
                    d = json.loads(json.dumps(raw_aug))
                    d["augments"][m.group(1)]["slots"][m.group(2)]["lines"][k] = NOTHING
                    return json.dumps(d)

                yield full, f"{DB}/augments_1.0.json", edit, sorted(where), line, ""


def stem(text):
    return re.sub(r"[\d.]+", "#", text).lower().strip()


def known_rules(files):
    """What the lab found: {(owner or "", wording): [rows]}."""
    out = collections.defaultdict(list)
    for rows in files:
        for r in rows:
            word = stat_words(r["rule"]) if r["source"] == "support stat" else r["rule"]
            for owner in {r["owner"], r["owner"].split(" (")[0], ""}:
                out[owner, stem(word)].append(r)
            # An augment is tested whole. Its drawback works if it ever cost anything.
            if r["source"] == "augment" and "-" in r.get("change", ""):
                for line in r["rule"].split(" / "):
                    if intent(line) < 0:
                        out[r["owner"].split(" (")[0], stem(line)].append(r)
    return out


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("results")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--threads", type=int, default=12)
    ap.add_argument(
        "--rules",
        action="append",
        default=[],
        help="effects.json written by effect.py, for its findings on every worn part",
    )
    a = ap.parse_args()
    t = time.time()
    run = Runner(a.exe, a.work, a.threads)
    build, states = load_results(a.results)
    raw_tree = read_json(REPO, "data/reference/tree-1.0.0.json")
    tree = raw_tree["nodes"]
    classes = {
        n: b["item_class"]
        for n, b in read_json(REPO, DB, "bases_1.0.json")["bases"].items()
    }
    raw_sup, raw_aug = (
        read_json(REPO, DB, "supports_1.0.1.json"),
        read_json(REPO, DB, "augments_1.0.json"),
    )
    aug = raw_aug["augments"]
    known = known_rules([read_json(f) for f in a.rules])
    # What the simulator declares about every support stat and item line.
    declared = {
        stat: g["state"]
        for g in read_json(REPO, DB, "support_outcomes_1.0.json")["stats"]
        for stat in g["stats"]
    }
    for line, rule in read_json(REPO, DB, "line_outcomes_1.0.json")["lines"].items():
        declared[line] = rule["state"]

    def silent(owner, text, stat=""):
        """(level, note) for a drawback that changes nothing in this build."""
        seen = {
            r["result"]
            for r in known.get((owner, stem(text))) or known.get(("", stem(text)), [])
        }
        state = declared.get(stat) or declared.get(stem(text), "")
        if state == "harmless":
            return 2, "declared harmless"
        if "effect" in seen:
            return 2, "irrelevant on this host. It works in other contexts"
        if "by_name" in seen:
            return (
                2,
                "drawback costs nothing here. Code keyed by the name may apply it elsewhere",
            )
        if UNMEASURED.search(text):
            return 2, "drawback on something the evaluator does not measure"
        if "cannot be rerolled" in text.lower():
            return 1, "matters only with Lucky or rerolled Critical Hits"
        if "no_effect" not in seen and state in ("modelled", "modelled_cost"):
            return 1, "declared as simulated, but the lab has no context that shows it"
        return 0, "DRAWBACK WITHOUT EFFECT" + (
            " in any context" if "no_effect" in seen else ""
        )

    cases, parts = [], []
    for n, st in states.items():
        cases.append(
            {
                "key": f"{n}",
                "build_id": build,
                "stage": n,
                "state": st,
                "mapping": True,
            }
        )
        for i, (part, kind, text, patch) in enumerate(removals(n, st, tree)):
            key = f"{n}#{i}"
            cases.append({"key": key, "base": f"{n}", "ref": f"{n}", "patch": patch})
            parts.append((n, key, part, kind, text))
    # Drawbacks inside augments and supports: delete only that line from the data.
    hidden, top = [], os.path.join(a.work, "roots")
    shutil.rmtree(top, ignore_errors=True)
    for name, rel, edit, where, text, stat in data_drawbacks(states, raw_sup, raw_aug):
        root = altered_root(top, f"r{len(hidden)}", {rel: edit()})
        for n in where:
            key = f"hidden{len(hidden)}@{n}"
            cases.append({"key": key, "base": f"{n}", "root": root})
            hidden.append((n, key, name, text, stat))
    strays = []
    for line, edit, where in scope_checks(states, raw_tree, classes):
        root = altered_root(
            top, f"t{len(strays)}", {"data/reference/tree-1.0.0.json": edit()}
        )
        for n, sets in where.items():
            key = f"scope{len(strays)}@{n}"
            cases.append({"key": key, "base": f"{n}", "root": root})
            strays.append((n, key, line, sets))
    res = run.run(cases)
    shutil.rmtree(top, ignore_errors=True)

    # Drawbacks that cost nothing here. Test whether they work where they matter.
    quiet = {
        (re.sub(r"^\S+ ", "", part), text)
        for _, key, part, kind, text in parts
        if kind == "line" and intent(text) < 0 and not changes(res[key])
    } | {
        (re.sub(r" \(.*", "", name), text)
        for _, key, name, text, _ in hidden
        if not changes(res[key])
    }
    ask = {name for name, text in quiet if (name, stem(text)) not in known}
    if ask:
        sources = ("supports", "uniques", "flasks", "affixes")
        few = {n for n in states if n in (4, 7, 10)} or set(states)
        # The published packs add damage types and weapons this build may lack.
        packs = [
            (os.path.join(REPO, "builds", d, f"{b}_unified_results.json"), {4, 10})
            for d, b in PACKS
        ]
        # This build again, dealing every type of damage and converting none with gloves.
        every = json.loads(json.dumps(read_json(a.results)))
        for stage in every["stages"].values():
            stage["state"]["items"].update(
                Gloves1=None,
                **{
                    slot: blank(
                        slot,
                        "Gold Ring",
                        affixes=[
                            affix(f"Adds 40 to 60 {x} damage to Attacks") for x in types
                        ],
                    )
                    for slot, types in (
                        ("Ring1", ("Fire", "Cold")),
                        ("Ring2", ("Lightning", "Chaos")),
                    )
                },
            )
            stage["state"]["items"] = {
                k: v for k, v in stage["state"]["items"].items() if v
            }
        mixed = os.path.join(a.work, "every_type.json")
        with open(mixed, "w") as f:
            json.dump(every, f)
        rows = effect.measure(
            run, [(mixed, {max(few)}), (a.results, few), *packs], sources, ask
        )
        for k, v in known_rules([rows]).items():
            known[k] += v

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
        if kind == "line" and intent(text) < 0:
            if not d:
                flag(*silent(name, text))
            elif share and max(share.values()) > 0.03 and min(share.values()) >= -0.005:
                flag(0, f"DRAWBACK THAT HELPS, by up to {max(share.values()):.0%}")
        # A weapon's own damage is always a large share of an attack build.
        own = part.startswith(("Weapon", "Offhand")) and re.search(
            r"Physical Damage|Attack Speed", text
        )
        if (
            kind in ("line", "support", "augment")
            and not own
            and share
            and max(share.values()) > BIG_LINE
        ):
            m = max(share, key=share.get)
            # Without it the skill may simply run dry. That is a cost paid, not damage.
            fight = m.split("_")[0]
            was, now = r["d"].get(f"{fight}.oom") or [0, 0]
            drains = f"{fight}.life_ok" in d or f"{fight}.drain_ok" in d
            hit = d.get(f"{fight}.avg_hit")
            own_share = 1 - hit[1] / hit[0] if hit and hit[0] else 0
            if (now > was or drains) and share[m] - own_share > 0.1:
                flag(
                    1,
                    f"makes the skill payable. Without it {m} falls {share[m]:.0%}"
                    + (
                        f", with {now - was:.0f} uses unpaid"
                        if now > was
                        else ", draining Life"
                    )
                    + f". Its own damage is {own_share:.0%} of a hit",
                )
            else:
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
            rule = "whole gem" if kind == "support" else x
            for r in (
                known.get((owner, stem(rule)))
                or ([] if kind == "support" else known.get(("", stem(rule)), []))
            )[:1]:
                if r["result"] in ("wrong_direction", "out_of_scope"):
                    flag(
                        1,
                        f"rests on a rule flagged {r['result']}: {x or rule} ({r['why'] or r.get('change', '')})",
                    )
                elif r["result"] == "no_effect" and kind == "support":
                    flag(2, "this support has no effect in any context")
    for n, key, line, sets in strays:
        hit = {int(k[0]) for k in res[key]["stored"]} | {
            int(k[2]) for k in changes(res[key]) if re.match(r"ws[12]\.", k)
        }
        if hit & sets:
            share = core(changes(res[key]))
            size = max((abs(x) for x in share.values()), default=0)
            flags.append(
                (
                    0,
                    size,
                    n,
                    "passive",
                    plain(line),
                    f"ACTS WITHOUT ITS WEAPON on set {min(hit & sets)}, worth "
                    + (
                        " ".join(f"{m} {-x:+.1%}" for m, x in share.items())
                        or "no DPS or EHP"
                    ),
                )
            )
    for n, key, name, text, stat in hidden:
        share = {m: x for m, x in core(changes(res[key])).items()}
        if not changes(res[key]):
            level, what = silent(re.sub(r" \(.*", "", name), text, stat)
            # "Cannot break Armour" matters only to a build that would break it.
            level = max(level, 1) if text.startswith("cannot") else level
            flags.append((level, 0, n, name, text, what))
        elif share and min(share.values()) < -0.03 and max(share.values()) <= 0.005:
            # The simulated player uses such skills by fixed rules, so using one less
            # often, or renewing it sooner, can pay off.
            # A long replay ends a pack one use sooner or later, which moves its DPS by
            # several percent either way. The drawback works when hits get bigger without it.
            hits = [
                rel(v)
                for m, v in res[key].get("d", {}).items()
                if m.endswith("avg_hit")
            ]
            timing = -min(share.values()) < TIMING and (
                re.search("cooldown|duration", text)
                or (hits and min(hits) >= 0 and max(hits) > 0.001)
            )
            flags.append(
                (
                    1 if timing else 0,
                    -min(share.values()),
                    n,
                    name,
                    text,
                    f"DRAWBACK THAT HELPS, by up to {-min(share.values()):.0%}"
                    + (" through a changed rotation" if timing else ""),
                )
            )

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


if __name__ == "__main__":
    main()
