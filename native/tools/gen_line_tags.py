#!/usr/bin/env python3
"""The game's tags of every modifier line -> data/poe2db_1.0/line_tags_1.0.json

  gen_line_tags.py POB2_SRC OUT_JSON

Reads `fossil_no` in data/poe2db_1.0/mods_json, `mod_tags` in special_mods_1.0.json and the
tables PoB2 generates from the game files (Data/Mod*.lua, implicitModTypes in Data/Bases).
A line is stored with # for its numbers. Where the same words are a local modifier of a
weapon with other tags ("increased Critical Hit Chance"), `weapon` holds those.
"""

import collections
import glob
import html
import json
import os
import re
import sys

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../data/poe2db_1.0")
TABLES = ("ModItem", "ModItemExclusive", "ModCorrupted", "ModVeiled", "ModBloodmarked", "ModJewel", "ModFlask", "ModCharm")  # fmt: skip
# Where a modifier comes from or what it may not roll with, not what it does.
ORIGIN = re.compile(
    r"^(unveiled_mod|upgraded_corruption_mod|mutatedunique_\w+|soul_entrapment_soul|unmutatable|\w+_herring"
    r"|(amanamu|kurgal|ulaman|conquerors_\w+)_mod|heart_unique_jewel_\w+|\w+_abyss_(suffix|special_prefix)|historic_abyss_\w+)$"
)
WEAPONS = re.compile(
    r"^(Bows|Claws|Crossbows|Daggers|Flails|One_Hand|Quarterstaves|Sceptres|Spears|Staves|Talismans|Two_Hand|Wands)"
)
NUMBER = re.compile(
    r"[+-]?\([+-]?\d+(?:\.\d+)?-[+-]?\d+(?:\.\d+)?\)|[+-]?\d+(?:\.\d+)?"
)
STRING = r'"((?:[^"\\]|\\.)*)"'


def template(text):
    """Same as `template` in pkg/poe_items/mod_tags.blood."""
    text = re.sub(r"\[(?:[^\]|]*\|)?([^\]]*)\]", r"\1", text)
    text = NUMBER.sub("#", text.replace("—", "-").replace("–", "-").lower())
    return "\n".join(" ".join(x.split()) for x in text.split("\n") if x.strip())


def plain(markup):
    return html.unescape(re.sub(r"<[^>]*>", "", re.sub(r"<br\s*/?>", "\n", markup)))


def rows(o):
    if isinstance(o, dict):
        if "fossil_no" in o and "ModFamilyList" in o:
            yield o
        else:
            for v in o.values():
                yield from rows(v)
    elif isinstance(o, list):
        for v in o:
            yield from rows(v)


def unquote(s):
    return s.replace('\\"', '"').replace("\\n", "\n")


def on_weapon(name, tags):
    """Local modifiers of armour are named so too, but never concern Attacks."""
    return "Local" in name and "attack" in tags


def sources(src):
    """(text, tags, local modifier of a weapon)."""
    for path in sorted(glob.glob(f"{DB}/mods_json/*.json")):
        weapon = bool(WEAPONS.match(os.path.basename(path)))
        with open(path) as f:
            for r in rows(json.load(f)):
                yield plain(r["str"]), r["fossil_no"], weapon
    with open(f"{DB}/special_mods_1.0.json") as f:
        for part in json.load(f).values():
            for m in part if isinstance(part, list) else ():
                if "mod_tags" in m:
                    yield (
                        "\n".join(m["lines"]),
                        m["mod_tags"],
                        on_weapon(m["id"], m["mod_tags"]),
                    )
    for name in TABLES:
        with open(f"{src}/Data/{name}.lua") as f:
            for line in f:
                m = re.match(r'\s*\["([^"]+)"\] = \{(.*)', line)
                tags = m and re.search(r"modTags = \{([^}]*)\}", m[2])
                if not tags:
                    continue
                head = re.sub(rf"\w+ = {STRING},", "", m[2].split("statOrder")[0])
                lines = [unquote(x) for x in re.findall(STRING, head)]
                tags = re.findall(r'"([^"]+)"', tags[1])
                # EssenceDisplay rows only word the tooltip of an Essence.
                if lines and not m[1].startswith("EssenceDisplay"):
                    yield "\n".join(lines), tags, on_weapon(m[1], tags)
    for path in sorted(glob.glob(f"{src}/Data/Bases/*.lua")):
        with open(path) as f:
            text = f.read()
        for m in re.finditer(
            rf"\timplicit = {STRING},\n\timplicitModTypes = \{{(.*)\}},\n", text
        ):
            lines = unquote(m[1]).split("\n")
            tags = [
                re.findall(r'"([^"]+)"', x) for x in re.findall(r"\{([^}]*)\}", m[2])
            ]
            for x, t in zip(lines, tags):
                yield x, t, False


def main():
    src, out = sys.argv[1:]
    seen = {False: collections.defaultdict(collections.Counter)}
    seen[True] = collections.defaultdict(collections.Counter)
    parts = {False: collections.defaultdict(collections.Counter)}
    parts[True] = collections.defaultdict(collections.Counter)
    for text, tags, weapon in sources(src):
        tags = " ".join(sorted({t for t in tags if not ORIGIN.match(t)}))
        t = template(text)
        seen[weapon][t][tags] += 1
        for line in t.split("\n") if "\n" in t else ():
            parts[weapon][line][tags] += 1
    # Words that only occur as one line of a longer modifier carry the tags of that modifier.
    for weapon, found in parts.items():
        for line, tags in found.items():
            if line not in seen[False] and line not in seen[True]:
                seen[weapon][line] = tags

    def best(c):
        return min(c, key=lambda t: (-c[t], t))

    tags = {
        t: best(seen[False][t] or seen[True][t]) for t in {*seen[False], *seen[True]}
    }
    weapon = {t: best(c) for t, c in seen[True].items() if c and best(c) != tags[t]}
    data = {
        "source": "data/poe2db_1.0/mods_json, special_mods_1.0.json and PathOfBuilding-PoE2 0.28.0 generated "
        "Data/Mod*.lua, Data/Bases/*.lua. Made by native/tools/gen_line_tags.py",
        "tags": {t: v for t, v in sorted(tags.items()) if v},
        "weapon": dict(sorted(weapon.items())),
    }
    with open(out, "w") as f:
        json.dump(data, f, indent=0, ensure_ascii=False)
        f.write("\n")
    print(len(data["tags"]), "lines,", len(weapon), "other on weapons")


if __name__ == "__main__":
    main()
