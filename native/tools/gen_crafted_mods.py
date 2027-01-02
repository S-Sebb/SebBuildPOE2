#!/usr/bin/env python3
"""Alloys and the newest essences -> data/poe2db_1.0/crafted_mods_1.0.json

  gen_crafted_mods.py POB2_SRC PAGES_DIR SPECIAL_MODS_JSON OUT_JSON

PAGES_DIR holds the poe2db.tw/us/<name> pages below, saved as <name>.html. They give the
item classes and the exchange rate. PoB2's generated Data/ModItem.lua gives the modifier's
level, group and tags, also for the essences special_mods_1.0.json already has.
"""

import html
import json
import re
import sys

ALLOYS = [
    "Runic",
    "Adaptive",
    "Protective",
    "Expansive",
    "Swift",
    "Cyclonic",
    "Prismatic",
    "Mystic",
    "Sovereign",
    "Celestial",
    "Transcendent",
    "The_Runebinders",
    "The_Runefathers",
]
ESSENCES = ["Bloodbound_Essence", "Essence_of_the_Sanguar"]
SLOT = {
    "Helmets": "Helmet", "Body Armours": "Body Armour", "Gloves": "Gloves", "Boots": "Boots",
    "Rings": "Ring", "Amulets": "Amulet", "Belts": "Belt", "Quivers": "Quiver", "Foci": "Focus",
    "Tower Shields": "TowerShield", "Bucklers": "Buckler", "Targes": "Targe",
    "Crest Shields": "CrestShield", "Quarterstaves": "Warstaff", "Staves": "Staff",
    "Traps": "TrapTool",
}  # fmt: skip
ROW = re.compile(
    r'^\s*\["(?P<id>[^"]+)"\] = \{ type = "(?P<type>\w+)", affix = "[^"]*", (?P<lines>.*?), '
    r'statOrder = .*?level = (?P<level>\d+), group = "(?P<group>[^"]+)".*?modTags = \{(?P<tags>[^}]*)\}'
)


def plain(fragment):
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).replace("—", "-").strip()


def upwards(line):
    """One row of the pages writes its range from high to low."""
    return re.sub(
        r"\((\d+)-(\d+)\)",
        lambda m: "({}-{})".format(*sorted(map(int, m.groups()))),
        line,
    )


def main():
    src, pages, special, out = sys.argv[1:5]
    mods = {}
    for line in open(f"{src}/Data/ModItem.lua", encoding="utf8"):
        if m := ROW.match(line):
            mods[m["id"]] = {
                "affix": m["type"],
                "level": int(m["level"]),
                "group": m["group"],
                "lines": re.findall(r'"([^"]*)"', m["lines"]),
                "tags": re.findall(r'"([^"]+)"', m["tags"]),
            }
    by_text = {
        (v["affix"], " ".join(v["lines"])): k
        for k, v in mods.items()
        if re.match("Alloy|EssenceVampire", k)
    }
    crafts = []
    for page in [f"{a}_Alloy" for a in ALLOYS] + ESSENCES:
        text = open(f"{pages}/{page}.html", encoding="utf8").read()
        name = plain(re.search(r"<title>(.*?)(?: - |</title>)", text, re.DOTALL)[1])
        drop = int(
            re.search(r'DropLevel .*?<div class="value">(\d+)<', text, re.DOTALL)[1]
        )
        rate = re.search(rf"([\d.,]+) Divine Orb +([\d.,]+) +{name}", plain(text))
        price = float(rate[1]) / float(rate[2])
        slots = []
        table = text[text.index("<th>Pre/Suf</th>") :]
        for tr in re.findall(
            r"<tr>(.*?)</tr>", table[: table.index("</table>")], re.DOTALL
        ):
            cells = re.findall(r"<td>(.*?)</td>", tr, re.DOTALL)
            if len(cells) != 4:
                continue
            cls, affix, need = plain(cells[0]), plain(cells[2]), int(plain(cells[3]))
            lines = [upwards(plain(x)) for x in re.split(r"<br\s*/?>", cells[1])]
            mod_id = by_text.get((affix, " ".join(lines)))
            # A row PoB2 lacks gets its level from the level it needs, which is 80% of it.
            row = mods.get(mod_id) or {
                "level": -(-need * 5 // 4),
                "group": name + lines[0],
                "lines": lines,
                "tags": [],
            }
            if need != row["level"] * 4 // 5:
                raise SystemExit(f"{name}, {cls}: level {row['level']} needs {need}")
            if mod_id is None:
                print("not in PoB2:", name, cls, affix, lines)
            # Word wrap is no line break of the game.
            if "inflict" in row["lines"][0]:
                row = {**row, "lines": [" ".join(row["lines"])]}
            slot = SLOT.get(cls) or cls.removesuffix("s")
            slots.append(
                {
                    "slot": slot,
                    "mod_id": mod_id or f"{name} {cls}",
                    "affix": affix,
                    **row,
                    "resolved": True,
                }
            )
        crafts.append({
            "id": page, "name": name, "essence_type": "", "tier_class": "Alloy" if page.endswith("Alloy") else "Corrupted",
            "tier_level": drop, "price_div": round(price, 4), "slot_mods": slots,
        })  # fmt: skip
    ids = {
        s["mod_id"]
        for e in json.load(open(special))["essences"]
        for s in e["slot_mods"]
    }
    # Perfect Essence of the Infinite gives one of three attributes.
    infinite = [
        f"EssencePercent{a}1" for a in ("Strength", "Dexterity", "Intelligence")
    ]
    crafts.append({
        "id": "PerfectInfinite", "name": "Perfect Essence of the Infinite", "essence_type": "", "tier_class": "Perfect",
        "tier_level": 72, "slot_mods": [{"slot": "Amulet", "mod_id": i, **mods[i], "resolved": True} for i in infinite],
    })  # fmt: skip
    with open(out, "w", encoding="utf8") as f:
        json.dump(
            {
                "source": "PathOfBuilding-PoE2 0.28.0 generated Data/ModItem.lua; item classes and exchange "
                "rates from poe2db.tw/us/<name>, read 2027-01-02",
                "crafts": crafts,
                "essence_mods": {
                    i: {"level": mods[i]["level"], "tags": mods[i]["tags"]}
                    for i in sorted(ids)
                    if i in mods
                },
            },
            f,
            indent=1,
            ensure_ascii=False,
        )
        f.write("\n")
    for c in crafts:
        print(c["name"], c.get("price_div"), len(c["slot_mods"]))


if __name__ == "__main__":
    main()
