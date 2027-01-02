#!/usr/bin/env python3
"""Generate data/poe2db_1.0/zh_tw_lines_1.0.json: the game's own Traditional Chinese for item lines.

Fills what zh_tw_dictionary_1.0.json lacks. Source: the stat descriptions and skill names of game
version 1.0.1, exported by RePoE (https://repoe-fork.github.io/poe2/, English and "Traditional
Chinese"). Usage:

    python3 -I gen_zh_tw_lines.py DIR [DATA_DIR]

DIR holds en_X.json and tw_X.json for X = stat_descriptions, mods, skills (the .min.json files).
Keys are written like tokenize_mod_template_key in poe_export_core/locale.blood.
"""

import html
import json
import pathlib
import re
import sys

NUM = r"[+-]?\d+(?:\.\d+)?"
RANGE = re.compile(rf"\(\s*{NUM}\s*(?:-|–|—)\s*{NUM}\s*\)|(?<![\w.]){NUM}", re.ASCII)
MARK = re.compile(r"\[(?:[^\[\]|]*\|)?([^\[\]|]*)\]")
SLOT = re.compile(r"\{(\d*)(?::[^{}]*)?\}|(?<![\w.{])\d+(?:\.\d+)?", re.ASCII)


def key_of(line):
    text = " ".join(html.unescape(re.sub(r"<[^>]*>", "", line)).split())
    return (
        RANGE.sub("#", text)
        .replace("# %", "#%")
        .replace("+#", "#")
        .replace("-#", "#")
        .lower()
    )


def same_lines(en, zh):
    """Lines of both texts side by side. The English text wraps long lines: a line that starts with a
    small letter goes on from the one above, and its Chinese is empty."""
    left, right, at = en.split("\n"), [z for z in zh.split("\n") if z.strip()], []
    for l in left:
        if at and l[:1].islower():
            at[-1].append(l)
        else:
            at.append([l])
    if len(left) == len(right):
        yield from zip(left, right)
    elif len(at) == 1:
        right = ["".join(right)]
    if len(at) == len(right) and (
        len(left) > len(at) or len(right) != len(zh.split("\n"))
    ):
        for group, z in zip(at, right):
            yield " ".join(group), z
            yield group[0], z
            for rest in group[1:]:
                yield rest, ""


def pair(en, zh, signed):
    """One line in both languages -> (key, text with {n} for the n-th number of the English line).
    `signed` holds the values the game writes with a plus sign, like "+10 to Strength"."""
    order, seen = {}, [0]

    def slot(m):
        name = m.group(1)
        ident = m.group(0) if name is None else "{" + (name or "0") + "}"
        if ident in order:
            order[""] = (
                0  # the same number twice: which one the Chinese line means is unclear
            )
        order.setdefault(ident, seen[0])
        seen[0] += 1
        return "#"

    key = SLOT.sub(slot, MARK.sub(r"\1", en)).replace("# %", "#%").replace("+#", "#")
    lost = []

    def back(m):
        name = m.group(1)
        ident = m.group(0) if name is None else "{" + (name or "0") + "}"
        if ident not in order:
            lost.append(ident)
            return m.group(0)
        sign = "+" if name is not None and int(name or 0) in signed else ""
        return f"{sign}{{{order[ident]}}}"

    text = SLOT.sub(back, MARK.sub(r"\1", zh))
    if "" in order or any(i.startswith("{") for i in lost):
        return None
    return " ".join(key.split()).lower(), text.strip()


def rolled_pair(en, zh):
    """Like pair(), for a modifier's text, which holds its own numbers: "+(5-8) to Strength"."""
    en, zh = MARK.sub(r"\1", en), MARK.sub(r"\1", zh)
    numbers = [m.group(0).lstrip("+") for m in RANGE.finditer(en)]

    def back(m):
        bare = m.group(0).lstrip("+")
        if bare not in numbers:
            return m.group(0)
        at = numbers.index(bare)
        numbers[at] = None
        return f"{'+' if m.group(0)[0] == '+' else ''}{{{at}}}"

    text = RANGE.sub(back, zh).strip()
    return None if any(numbers) else (key_of(en), text)


def strings(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)
    elif isinstance(node, str):
        yield node


def main():
    src = pathlib.Path(sys.argv[1])
    data = pathlib.Path(
        sys.argv[2] if len(sys.argv) > 2 else pathlib.Path(__file__).parents[2] / "data"
    )
    db = data / "poe2db_1.0"
    read = lambda p: json.loads(p.read_text(encoding="utf-8"))
    files = sorted((db / "mods_json").glob("*.json")) + [
        db / f"{n}_1.0.json"
        for n in (
            "special_mods",
            "genesis_mods",
            "bloodforged_mods",
            "bases",
            "uniques",
            "augments",
            "crafted_mods",
        )
    ]
    wanted, skills = set(), set()
    for f in files:
        if not f.exists():
            continue
        for text in strings(read(f)):
            for line in re.split(r"<br\s*/?>|\n", text):
                line = re.sub(
                    r"^\{[a-z]+(:\d+)?\}|^(Small|Notable) Passive Skills in Radius also grant ",
                    "",
                    line,
                )
                wanted.add(key_of(line))
                m = re.search(r"Grants Skill: (?:Level \(?[\d–—-]+\)? )?(.+)", line)
                if m:
                    skills.add(m.group(1).strip())
    known = read(db / "zh_tw_dictionary_1.0.json")
    have = {k.replace("+#", "#") for k in known["mod_templates"]}
    lines = {}
    en, zh = (
        read(src / "en_stat_descriptions.json"),
        read(src / "tw_stat_descriptions.json"),
    )
    zh_by_id = {tuple(e["ids"]): e["Traditional Chinese"] for e in zh}
    for entry in en:
        other = zh_by_id.get(tuple(entry["ids"]), [])
        if [v["condition"] for v in other] != [
            v["condition"] for v in entry["English"]
        ]:
            continue
        for a, b in zip(entry["English"], other):
            signed = {i for i, f in enumerate(b["format"]) if f.startswith("+")}
            for l, r in same_lines(a["string"], b["string"]):
                got = pair(l, r, signed)
                if got and got[0] in wanted and got[0] not in have:
                    lines.setdefault(*got)
    en, zh = read(src / "en_mods.json"), read(src / "tw_mods.json")
    for ident, mod in en.items():
        for l, r in same_lines(
            mod.get("text") or "", (zh.get(ident) or {}).get("text") or ""
        ):
            got = rolled_pair(l, r)
            if got and got[0] in wanted and got[0] not in have:
                lines.setdefault(*got)
    names = {}
    en, zh = read(src / "en_skills.json"), read(src / "tw_skills.json")
    for ident, skill in en.items():
        name = (skill.get("active_skill") or {}).get("display_name")
        other = ((zh.get(ident) or {}).get("active_skill") or {}).get("display_name")
        if (
            name in skills
            and name not in known["granted_skills"]
            and other
            and other != name
        ):
            names.setdefault(name, other)
    # The exporter writes a line only if it can place every number; a wrapped line's rest is a blank.
    full = lambda k, v: k.count("#") == len(set(re.findall(r"\{\d+\}", v)))
    lines = {k: v or " " for k, v in lines.items() if full(k, v)}
    out = {
        "source": "RePoE export of game version 1.0.1, native/tools/gen_zh_tw_lines.py",
        "granted_skills": dict(sorted(names.items())),
        "mod_templates": dict(sorted(lines.items())),
    }
    (db / "zh_tw_lines_1.0.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    print(len(lines), "lines,", len(names), "skills")


main()
