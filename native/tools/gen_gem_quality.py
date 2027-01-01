#!/usr/bin/env python3
"""Write data/poe2db_1.0/gem_quality_1.0.json: what 1% quality gives each skill gem,
and data/reference/pob2_gems.json: every gem PoB2 knows, by the end of its game id.

  gen_gem_quality.py POB2_SRC

Reads the GGPK-extracted skill tables of PathOfBuilding-PoE2 (Data/Skills). A gem's
card also shows alternate quality lines, which only Advanced Thaumaturgy (node 14429)
uses. They are left out here.
"""

import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
FILES = ("act_dex.lua", "act_int.lua", "act_str.lua", "other.lua")


def stats(block, key):
    m = re.search(rf"\n\t{key} = \{{\n(.*?)\n\t\}},", block, re.DOTALL)
    found = re.findall(r'\{ "([^"]+)", (-?[\d.]+)', m[1]) if m else []
    return [[s, float(v)] for s, v in found if not s.startswith("dummy_")]


def main():
    src = sys.argv[1]
    gems = {}
    for name in FILES:
        with open(os.path.join(src, "Data", "Skills", name)) as f:
            text = f.read()
        starts = list(re.finditer(r'\nskills\["\w+"\] = \{\n\tname = "([^"]+)"', text))
        for i, m in enumerate(starts):
            end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
            block = text[m.start() : end]
            row = stats(block, "qualityStats")
            # A gem's own entry comes before the skills it triggers.
            if row and m[1] not in gems:
                gems[m[1]] = row
    with open(os.path.join(src, "..", "manifest.xml")) as f:
        version = re.search(r'Version number="([\d.]+)"', f.read())[1]
    lines = ",\n".join(
        f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v)}"
        for k, v in sorted(gems.items())
    )
    out = os.path.join(ROOT, "data", "poe2db_1.0", "gem_quality_1.0.json")
    with open(out, "w") as f:
        f.write(
            f'{{\n"source": "PathOfBuilding-PoE2 {version} GGPK skill tables",\n"gems": {{\n{lines}\n}}\n}}\n'
        )
    with open(os.path.join(src, "Data", "Gems.lua")) as f:
        text = f.read()
    # Keys and gameId lines. Both name the same gem, in an old and a new form.
    ids = set(re.findall(r'(?:\["|gameId = ")Metadata/Items/Gems?/(\w+)"', text))
    with open(os.path.join(ROOT, "data", "reference", "pob2_gems.json"), "w") as f:
        names = ",\n".join(f"  {json.dumps(i)}" for i in sorted(ids))
        f.write(
            f'{{\n"source": "PathOfBuilding-PoE2 {version} Data/Gems.lua",\n"gems": [\n{names}\n]\n}}\n'
        )
    print(len(gems), "gems with quality,", len(ids), "gem ids")


if __name__ == "__main__":
    main()
