#!/usr/bin/env python3
"""Generate data/poe2db_1.0/stat_descriptions_1.0.tsv from PoB2's GGPK exports.

    python3 native/tools/gen_stat_descriptions.py <PathOfBuilding-PoE2>/src/Data [--check]

Inputs are only files whose header says "automatically generated": the game's
stat description tables, and the Mod*.lua exports, whose `statOrder` records which
description produced each line. That is an independent check of the matcher and
the proof of which item classes use the `local_` twin of an identical line.
Only descriptions that our own datamine lines or those mods can show are kept. A
wording is dropped when at least five exported mods show that exact line and none
of them uses it (mostly `virtual_` totals the game derives but never grants).
The program never reads PoB at run time.

Rows (tab separated):
  D  table  stat ids                        table: s item/common, p passive, g gem
  V  key    slots  limits  line/lines       one displayed line of one wording
  R  local stat    item groups that use it  W weapon, A armour, O other
slots: `=5` a literal number, `0:60:0` stat 0 with raw = shown*60+0, `0:?` unknown.
"""

import collections
import glob
import html
import json
import os
import re
import sys

NUM = re.compile(
    r"[+-]?\(\s*[+-]?\d+(?:\.\d+)?\s*-\s*[+-]?\d+(?:\.\d+)?\s*\)|(?<![\w.])[+-]?\d+(?:\.\d+)?|(?<=[a-z(])\d+(?:\.\d+)?"
)
PLACE = re.compile(r"\{(\d?)(?::[+-]?d?)?\}")
TOKEN = re.compile(
    r"""\s+|--[^\n]*|(?P<s>"(?:\\.|[^"\\])*")|(?P<n>-?(?:\d+\.?\d*(?:[eE][+-]?\d+)?))|(?P<i>[A-Za-z_][\w.]*)|(?P<p>[{}\[\]=,;()])""",
    re.DOTALL,
)
# raw = shown * m + a
SCALE = {
    "negate": (-1, 0),
    "double": (0.5, 0),
    "negate_and_double": (-0.5, 0),
    "times_twenty": (0.05, 0),
    "plus_two_hundred": (1, -200),
    "add_one": (1, -1),
    "subtract_one": (1, 1),
    "divide_by_one_hundred_and_negate": (-100, 0),
    "divide_by_twenty_then_double": (10, 0),
}
FAMILY = {
    "per_minute_to_per_second": 60,
    "milliseconds_to_seconds": 1000,
    "deciseconds_to_seconds": 10,
    "divide_by_one_hundred": 100,
    "divide_by_ten": 10,
    "divide_by_two": 2,
    "divide_by_three": 3,
    "divide_by_four": 4,
    "divide_by_five": 5,
    "divide_by_fifteen": 15,
    "divide_by_fifty": 50,
}
IGNORED = {"canonical_line", "canonical_stat", "reminderstring"}
WEAPON = {
    "mace",
    "axe",
    "sword",
    "spear",
    "flail",
    "crossbow",
    "bow",
    "claw",
    "dagger",
    "warstaff",
    "staff",
    "wand",
    "sceptre",
    "talisman",
    "weapon",
    "one_hand_weapon",
    "two_hand_weapon",
    "ranged",
    "caster",
    "quarterstaff",
    "one hand mace",
    "two hand mace",
}
ARMOUR = {
    "shield",
    "focus",
    "helmet",
    "gloves",
    "boots",
    "buckler",
    "targe",
    "body armour",
    "tower shield",
    "crest shield",
}


def lua(path):
    """Read the single table literal a generated Lua data file returns."""
    text = open(path, encoding="utf-8").read()
    assert "automatically generated" in text[:200], f"{path} is not a generated export"
    i = re.search(r"^return\b", text, re.MULTILINE).end()
    toks = []
    while i < len(text):
        m = TOKEN.match(text, i)
        i = m.end()
        if m.lastgroup == "s":
            toks.append(
                (
                    "v",
                    re.sub(
                        r"\\(.)", lambda q: "\n" if q[1] == "n" else q[1], m["s"][1:-1]
                    ),
                )
            )
        elif m.lastgroup == "n":
            toks.append(
                ("v", float(m["n"]) if re.search("[.eE]", m["n"]) else int(m["n"]))
            )
        elif m.lastgroup:
            toks.append((m.lastgroup, m[m.lastgroup]))

    def value(i):
        kind, v = toks[i]
        if kind != "p":
            return (
                {"true": True, "false": False}.get(v, v) if kind == "i" else v
            ), i + 1
        out, n, i = {}, 1, i + 1
        while toks[i] != ("p", "}"):
            if toks[i] == ("p", "["):
                key, i = value(i + 1)
                out[key], i = value(i + 2)
            elif toks[i][0] == "i" and toks[i + 1] == ("p", "="):
                key = toks[i][1]
                out[key], i = value(i + 2)
            else:
                out[n], i = value(i)
                n += 1
            if toks[i] == ("p", ","):
                i += 1
        return out, i + 1

    return value(0)[0]


def clean(s):
    s = re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", html.unescape(s)))
    s = re.sub(r"\[([^\[\]|]*\|)?([^\[\]]*)\]", r"\2", s)
    for a, b in ("\u2014-", "\u2013-", "\u2212-", "\u2019'"):
        s = s.replace(a, b)
    return s


def fold(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def number(t):
    m = re.match(r"([+-]?)\(\s*([+-]?[\d.]+)\s*-\s*([+-]?[\d.]+)\s*\)$", t)
    if not m:
        return float(t), float(t)
    sign = -1 if m[1] == "-" else 1
    return sign * float(m[2]), sign * float(m[3])


def line_key(line):
    vals = []
    return NUM.sub(lambda m: vals.append(number(m[0])) or "#", fold(clean(line))), vals


def affine(fx, i):
    m, a = 1, 0
    for k, arg in reversed(fx):
        if arg != i + 1 or k in IGNORED:
            continue
        base = re.sub(r"_(\ddp)(_if_required)?$", "", k)
        if k in SCALE or base in SCALE:
            dm, da = SCALE.get(k) or SCALE[base]
        elif base in FAMILY:
            dm, da = FAMILY[base], 0
        else:
            return None
        m, a = m * dm, a * dm + da
    return m, a


def descriptions(path, table):
    src, out, order = lua(path), [], 0
    for i in range(1, max(k for k in src if isinstance(k, int)) + 1):
        d = src[i]
        if 1 not in d:
            continue
        order += 1
        rows = []
        for j in sorted(d[1]):
            v = d[1][j]
            limits = [
                (v["limit"][q][1], v["limit"][q][2])
                for q in range(1, len(v["limit"]) + 1)
            ]
            fx = [
                (v[q]["k"], v[q]["v"])
                for q in sorted(k for k in v if isinstance(k, int))
            ]
            lines = [
                t
                for t in (
                    fold(clean(x.replace("%%", "%")))
                    for x in re.split(r"\\n|\n", v["text"])
                )
                if t
            ]
            for li, t in enumerate(lines):
                slots = []
                t = PLACE.sub(lambda m: "\x01%s\x02" % (m[1] or "0"), t)

                def slot(m):
                    # "-{0}%" prints its own minus, which a shown number includes.
                    ab = m[1] is not None and affine(fx, int(m[1]))
                    if ab and m[0].startswith("-"):
                        ab = (-ab[0], ab[1])
                    slots.append(
                        ("s", int(m[1]), ab)
                        if m[1] is not None
                        else ("l", number(m[0])[0])
                    )
                    return "#"

                key = re.sub(r"[+-]?\x01(\d)\x02|" + NUM.pattern, slot, t)
                rows.append((key, slots, limits, li, len(lines)))
        out.append(
            dict(stats=list(d["stats"].values()), order=order, table=table, rows=rows)
        )
    return out


def within(limit, x):
    lo, hi = limit
    if lo == "!":
        return x != hi
    return (lo == "#" or x >= lo - 1e-6) and (hi == "#" or x <= hi + 1e-6)


def match(index, line):
    key, vals = line_key(line)
    out = []
    for d, (_, slots, limits, _, _) in index.get(key, ()):
        ok = len(slots) == len(vals)
        for s, ab in zip(slots, vals):
            if s[0] == "l":
                ok &= s[1] == ab[0] == ab[1]
            elif s[2] and s[1] < len(limits):
                ok &= any(within(limits[s[1]], x * s[2][0] + s[2][1]) for x in ab)
        if ok:
            out.append(d)
    return out


def pob_lines(data):
    for f in (
        "ModItem",
        "ModItemExclusive",
        "ModJewel",
        "ModCorrupted",
        "ModFlask",
        "ModCharm",
        "ModVeiled",
    ):
        for name, m in lua(f"{data}/{f}.lua").items():
            tags = [
                t for i, t in m.get("weightKey", {}).items() if m["weightVal"].get(i)
            ]
            for i, order in m.get("statOrder", {}).items():
                if i in m:
                    yield (
                        f,
                        name,
                        tags if f in ("ModItem", "ModCorrupted", "ModVeiled") else [],
                        m[i],
                        int(order),
                    )
    for name, slots in lua(f"{data}/ModRunes.lua").items():
        for slot, m in slots.items():
            for i, order in m.get("statOrder", {}).items():
                if i in m:
                    yield "ModRunes", name, [slot], m[i], int(order)


def our_lines(data):
    p = f"{data}/poe2db_1.0/"

    def strings(x):
        if isinstance(x, str):
            yield x
        elif isinstance(x, dict):
            for v in x.values():
                yield from strings(v)
        elif isinstance(x, list):
            for v in x:
                yield from strings(v)

    for f in (
        "bases_1.0",
        "uniques_1.0",
        "augments_1.0",
        "special_mods_1.0",
        "genesis_mods_1.0",
        "bloodforged_mods_1.0",
    ):
        yield from strings(json.load(open(p + f + ".json")))
    for f in glob.glob(p + "mods_json/*.json"):
        for m in json.load(open(f)):
            yield m["str"]
    tree = json.load(open(f"{data}/reference/tree-1.0.0.json"))
    for part in ("nodes", "skillOverrides"):
        for n in tree[part].values():
            yield from n.get("stats") or []


def main():
    pob = sys.argv[1]
    data = os.path.normpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../data")
    )
    stat = descriptions(f"{pob}/StatDescriptions/stat_descriptions.lua", "s")
    passive = descriptions(
        f"{pob}/StatDescriptions/passive_skill_stat_descriptions.lua", "p"
    )
    gem = descriptions(f"{pob}/StatDescriptions/gem_stat_descriptions.lua", "g")
    index = collections.defaultdict(list)
    for d in stat:
        [index[r[0]].append((d, r)) for r in d["rows"]]
    pindex = collections.defaultdict(list)
    for d in passive:
        [pindex[r[0]].append((d, r)) for r in d["rows"]]

    keep, seen, local = (
        set(),
        collections.Counter(),
        collections.defaultdict(lambda: collections.defaultdict(set)),
    )
    truth = collections.defaultdict(collections.Counter)
    for source, name, tags, line, order in pob_lines(pob):
        hits = match(index, line)
        orders = {d["order"] for d in hits}
        seen[
            "exact"
            if orders == {order}
            else "among several"
            if order in orders
            else "none"
            if not orders
            else "wrong"
        ] += 1
        keep.update(id(d) for d in hits)
        truth[line_key(line)[0]][order] += 1
        twins = [d for d in hits if d["stats"][0].startswith("local_")]
        if twins and len(twins) < len(hits):
            for t in tags:
                group = (
                    "W" if t in WEAPON else "A" if t in ARMOUR or "armour" in t else "O"
                )
                for d in twins:
                    local[d["stats"][0]][group].add(d["order"] == order)
    print("statOrder check:", dict(seen), file=sys.stderr)
    total = sum(seen.values())
    assert seen["wrong"] <= 1 and seen["none"] <= 0.002 * total, (
        "description matcher regressed"
    )

    radius = re.compile(
        r"^(notable|small) passive skills in radius also grant ", re.IGNORECASE
    )
    for raw in our_lines(data):
        text = clean(raw)
        for line in text.split("\n") + [text.replace("\n", " ")]:
            line = radius.sub("", line.strip())
            keep.update(id(d) for ix in (index, pindex) for d in match(ix, line))
    ids = set()
    for s in json.load(open(f"{data}/poe2db_1.0/supports_1.0.1.json"))["supports"]:
        ids.update(s["ggpk_stats"])
        ids.update(
            x[0] if isinstance(x, list) else x
            for x in s["constant_stats"] + s["quality_stats"]
            if isinstance(x, (str, list))
        )
    # Lines we declare by their stat, whose item may not be in our lists yet.
    shown = {s for d in stat + passive + gem if id(d) in keep for s in d["stats"]}
    declared = json.load(open(f"{data}/poe2db_1.0/line_outcomes_1.0.json"))["lines"]
    for line in declared.values():
        if line["state"] == "modelled":
            for s in line.get("stat_ids", []):
                ids.update({s} - shown if isinstance(s, str) else set(s) - shown)
    for table in (gem, stat):  # the gem table overrides its parent
        for d in table:
            if ids & set(d["stats"]):
                keep.add(id(d))
                ids -= set(d["stats"])

    version = re.search(r'number="([\d.]+)"', open(f"{pob}/../../manifest.xml").read())[
        1
    ]
    num = lambda x: repr(round(x, 9)).removesuffix(".0")
    out = [
        f"# Generated by native/tools/gen_stat_descriptions.py from PathOfBuilding-PoE2 {version} GGPK exports. Do not edit."
    ]
    for d in stat + passive + gem:
        if id(d) not in keep:
            continue
        out.append("D\t%s\t%s" % (d["table"], " ".join(d["stats"])))
        for key, slots, limits, li, n in d["rows"]:
            uses = truth.get(key, {}) if d["table"] == "s" else {}
            if sum(uses.values()) >= 5 and d["order"] not in uses:
                continue
            sl = " ".join(
                "=" + num(s[1])
                if s[0] == "l"
                else "%d:?" % s[1]
                if s[2] is None
                else "%d:%s:%s" % (s[1], num(s[2][0]), num(s[2][1]))
                for s in slots
            )
            lm = " ".join("%s|%s" % tuple(l) for l in limits)
            out.append(f"V\t{key}\t{sl}\t{lm}\t{li}/{n}")
    for s, groups in sorted(local.items()):
        proven = "".join(g for g in "WAO" if groups.get(g) == {True})
        mixed = "".join(g for g in "WAO" if groups.get(g) == {True, False})
        out.append(f"R\t{s}\t{proven or '-'}\t{mixed or '-'}")
    path = f"{data}/poe2db_1.0/stat_descriptions_1.0.tsv"
    text = "\n".join(out) + "\n"
    if "--check" in sys.argv:
        sys.exit(
            text != open(path, encoding="utf-8").read()
            and "stat_descriptions_1.0.tsv is stale"
        )
    open(path, "w", encoding="utf-8").write(text)
    print(
        path,
        len(text),
        "bytes",
        sum(l[0] == "D" for l in out),
        "descriptions",
        sum(l[0] == "V" for l in out),
        "lines",
        file=sys.stderr,
    )


main()
