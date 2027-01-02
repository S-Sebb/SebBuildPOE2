#!/usr/bin/env python3
"""Genesis Tree affixes -> data/poe2db_1.0/genesis_mods_1.0.json

  gen_genesis_mods.py POB2_SRC OUT_JSON

Reads PoB2's generated game tables (Data/ModVeiled.lua, Data/ModItem.lua). The same rows
are on poe2db.tw/us/The_Genesis_Tree, as Otherworldly, Caster and Minion Modifiers.
"""

import json
import re
import sys

ROW = re.compile(
    r'^\s*\["(?P<id>[^"]+)"\] = \{ type = "(?P<type>\w+)", affix = "(?P<affix>[^"]*)", '
    r'(?P<lines>.*?), statOrder = .*?level = (?P<level>\d+), group = "(?P<group>[^"]+)", '
    r"weightKey = \{(?P<keys>[^}]*)\}, weightVal = \{(?P<vals>[^}]*)\}"
)
CLASSES = {"ring": "Rings", "belt": "Belts", "amulet": "Amulets"}


def rows(path, word):
    with open(path) as f:
        for line in f:
            if word not in line:
                continue
            m = ROW.match(line)
            if not m:
                raise SystemExit(f"unread row: {line[:120]}")
            keys = re.findall(r'"([^"]+)"', m["keys"])
            vals = [int(v) for v in re.findall(r"\d+", m["vals"])]
            yield m, list(zip(keys, vals))


def weight(pairs, tags):
    """The first tag of the list that the item has decides, as in the game."""
    return next((v for k, v in pairs if k in tags), 0)


def entry(m, slot, **more):
    return {
        "id": m["id"],
        "affix": m["type"],
        "name": m["affix"],
        "level": int(m["level"]),
        "group": m["group"],
        "tag": slot,
        "weight_key": [slot, "default"],
        "weight_val": [1, 0],
        "lines": re.findall(r'"([^"]*)"', m["lines"]),
        "spawnable": True,
        **more,
    }


def main():
    src, out = sys.argv[1:3]
    other, birthed = [], []
    for m, pairs in rows(f"{src}/Data/ModVeiled.lua", "breach_desecration"):
        for slot in CLASSES:
            if weight(pairs, {slot, "breach_desecration", "default"}):
                other.append(entry(m, slot))
    for m, pairs in rows(f"{src}/Data/ModItem.lua", "genesis_tree_"):
        for pool in ("caster", "minion"):
            for slot in ("ring", "belt"):
                plain = {slot, "default"}
                # Affixes every such item can roll are in mods_json already.
                if weight(pairs, plain) or not weight(
                    pairs, plain | {f"genesis_tree_{pool}"}
                ):
                    continue
                birthed.append(entry(m, slot, type=pool))
    for e in birthed:
        levels = {
            x["level"]
            for x in birthed
            if (x["group"], x["tag"], x["type"], x["affix"])
            == (e["group"], e["tag"], e["type"], e["affix"])
        }
        e["tier"] = 1 + sum(v > e["level"] for v in levels)
    with open(out, "w") as f:
        json.dump(
            {
                "source": "PathOfBuilding-PoE2 0.28.0 generated Data/ModVeiled.lua and Data/ModItem.lua; "
                "poe2db.tw/us/The_Genesis_Tree",
                "otherworldly_mods": other,
                "birthed_mods": birthed,
            },
            f,
            indent=1,
            ensure_ascii=False,
        )
        f.write("\n")
    print(len(other), "otherworldly,", len(birthed), "birthed")


if __name__ == "__main__":
    main()
