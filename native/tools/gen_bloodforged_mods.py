#!/usr/bin/env python3
"""Bloodforged Modifiers -> data/poe2db_1.0/bloodforged_mods_1.0.json

  gen_bloodforged_mods.py POB2_SRC OUT_JSON

Reads PoB2's generated game table Data/ModBloodmarked.lua. The same modifiers are on
poe2db.tw/us/Bloodmarks. A Bloodvial puts a Bloodmark in place of a suffix, and reforging
turns it into one of the modifiers of that vial which the item can have. The tag of a
modifier names its vial. Prices are the Currency Exchange values shown on each vial's page.
"""

import json
import re
import sys

ROW = re.compile(
    r'^\s*\["(?P<id>[^"]+)"\] = \{ type = "(?P<type>\w+)", affix = "(?P<affix>[^"]*)", '
    r'(?P<lines>.*?), statOrder = .*?level = (?P<level>\d+), group = "(?P<group>[^"]+)", '
    r"weightKey = \{(?P<keys>[^}]*)\}, weightVal = \{(?P<vals>[^}]*)\}, modTags = \{(?P<tags>[^}]*)\}"
)
# Modifier tag: vial, price in Divine Orbs on 2027-01-02.
VIALS = {
    "conquerors_karui_mod": ("Bloodvial of Komaki", 1.08),
    "conquerors_ezomyte_mod": ("Bloodvial of Eldra", 1.37),
    "conquerors_maraketh_mod": ("Bloodvial of Rithva", 0.0552),  # 18.1 for 1 Divine Orb
    "conquerors_vampire_mod": ("Bloodvial of Sevira", 0.2532),  # 3.95 for 1 Divine Orb
}


def main():
    src, out = sys.argv[1:3]
    mods = []
    with open(f"{src}/Data/ModBloodmarked.lua") as f:
        for line in f:
            if not line.startswith("\t["):
                continue
            m = ROW.match(line)
            if not m:
                raise SystemExit(f"unread row: {line[:120]}")
            tags = re.findall(r'"([^"]+)"', m["tags"])
            vials = [VIALS[t][0] for t in tags if t in VIALS]
            if not vials:
                raise SystemExit(f"no vial: {m['id']}")
            mods.append(
                {
                    "id": m["id"],
                    "affix": m["type"],
                    "name": m["affix"],
                    "level": int(m["level"]),
                    "group": m["group"],
                    "weight_key": re.findall(r'"([^"]+)"', m["keys"]),
                    "weight_val": [int(v) for v in re.findall(r"\d+", m["vals"])],
                    "lines": re.findall(r'"([^"]*)"', m["lines"]),
                    "vials": vials,
                    "spawnable": True,
                }
            )
    with open(out, "w") as f:
        json.dump(
            {
                "source": "PathOfBuilding-PoE2 0.28.0 generated Data/ModBloodmarked.lua; poe2db.tw/us/Bloodmarks",
                "price_source": "Currency Exchange values on poe2db.tw/us/Bloodvial_of_Komaki, _Eldra, _Rithva and _Sevira, 2027-01-02",
                "vial_prices_div": dict(VIALS.values()),
                "bloodforged_mods": mods,
            },
            f,
            indent=1,
            ensure_ascii=False,
        )
        f.write("\n")
    print(len(mods), "modifiers")


if __name__ == "__main__":
    main()
