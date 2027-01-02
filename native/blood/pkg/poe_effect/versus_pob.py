#!/usr/bin/env python3
"""Does a finished build's damage agree with PoB2, and does every part of it?

  versus_pob.py --exe POE_EFFECT --work DIR --xml BUILD_PACK.xml RESULTS_JSON [--stages 7,8,9,10]

Compares one hit of the boss and the clear skill, at two moments of a fight, and one
Poison, Bleeding, Ignite and Shock from it: the whole, then what each item, item line,
augment, anoint, jewel, support and allocated passive adds, by taking them away one at a
time on both sides. How Ailments overlap in the fight is not compared. Exit status 2 when something differs by
more than `--limit` without a known cause. Needs the PoB2 environment of hits.py.
"""

import argparse
import collections
import html
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from common import DB, NOTHING, REPO, Runner, altered_root, load_results, read_json
from hits import MOMENTS, TYPES, as_main, product

TREE = "data/reference/tree-1.0.0.json"
SETS = ("shared_nodes", "ws1_nodes", "ws2_nodes", "ws3_nodes", "asc_nodes")
FIGHT = (
    "rage=30,frenzy=3,full_life,leeching,intimidated,armour_broken,bleeding",
    "",
)
SLOTS = {
    "Weapon1": "Weapon 1",
    "Offhand1": "Weapon 2",
    "Weapon2": "Weapon 1 Swap",
    "Offhand2": "Weapon 2 Swap",
    "BodyArmour1": "Body Armour",
    "Helm1": "Helmet",
    "Gloves1": "Gloves",
    "Boots1": "Boots",
    "Amulet1": "Amulet",
    "Ring1": "Ring 1",
    "Ring2": "Ring 2",
    "Belt1": "Belt",
}
# PoB2's multipliers that we apply elsewhere: (statistic, source) -> why.
ELSEWHERE = {
    ("moreDamage", "Skill:SupportClashPlayer"): (
        "Clash: PoB2 always takes the 20% less. We compare both shares of Life at every hit of the fight."
    ),
    ("moreDamage", "Skill:SupportRageforgedPlayerTwo"): (
        "Rageforged: PoB2 always counts it. Our fight spends the Rage for it at every use."
    ),
    ("moreDamage", "Eviscerate damage per strike"): (
        "Eviscerate with Frenzy Charges: PoB2 averages the Strikes of one use into the hit. Our fight applies the same rule per use."
    ),
    ("speedMore", "Eviscerate Strikes"): (
        "Eviscerate with Frenzy Charges: PoB2 counts Strikes per second, we count uses here and Strikes in the fight."
    ),
}
SUPPORT_SOURCE = {
    "support Clash": "Skill:SupportClashPlayer",
    "support Rageforged II": "Skill:SupportRageforgedPlayerTwo",
}
# Configuration that turns off what PoB2 assumes without being told.
CONFIG = {
    "purpleFlameStacks": (
        0,
        "Into the Breach: PoB2 always counts 10 Purple Flames. Both sides count none here.",
    ),
    "conditionCritRecently": (
        True,
        "Recent Critical Hits: PoB2 assumes none. Both sides have dealt one here. The fight follows the real chance.",
    ),
}
# Jewels PoB2 0.28 cannot calculate: worn by neither side.
LEFT_OUT = {
    "heroic_tragedy": "Heroic Tragedy: PoB2 0.28 does not know the passives it rewrites. Compared without the jewel.",
}
MAGMA = (
    "Magma Barrier: PoB2 0.28 tests its shield against the main hand and never applies it. It needs any shield "
    "(poe2db.tw/us/Magma_Barrier), so PoB2 gets its increased Block chance as a custom modifier here."
)
RESTING = (
    "Persistent buffs of the other weapon set: PoB2 0.28 keeps them active. They are off while this "
    "set is in use (data/poe2db_1.0/Keywords.txt, Weapon Sets), so PoB2 goes without them here."
)
BY_ID = ("Weapon Mastery", "Karui Artefacts", "Blood Magic")
HEIGHTENED = "Heightened Charges: PoB2 counts its extra Strikes of Eviscerate in the hit, our fight adds them to the use."
# Shares of a hit, so small ones can be far apart without meaning anything.
TINY = 1.0
CRESCENDO = (
    "Crescendo: PoB2 gives its attack speed to every Strike, the gem only to those before the Final Strike "
    "(data/poe2db_1.0/Crescendo_II.txt)."
)
LEECHING = (
    "Life Leech that full Life does not end: PoB2 then always counts as Leeching (Modules/CalcPerform.lua:1005). "
    "Our side does so only in the fight, so attack speed without conditions is not compared."
)
INEVITABLE = (
    "Inevitable Critical Hits with two weapons: PoB2 takes the lost Critical Damage Bonus from the main hand, then once "
    "more from the off-hand (Modules/CalcOffence.lua:4197). The off-hand gets the main hand's bonus here."
)
ECHOES = (
    "Ancestral Call: PoB2 does not count the two Echoes of a Strike, each half its damage (data/poe2db_1.0/Keywords.txt, "
    "Ancestral Boost). Our hit holds their share, so PoB2's gets the same."
)
MIXED = (
    "Two different weapons: we hit with their mean, PoB2 with each in turn (poe_gems/skill_parts.blood). Their "
    "lines, the Shock chance and what a part adds to Ailments are not compared on their own, the whole hit is."
)
NEVER_ENDS = "Life Leech effects are not removed when Unreserved Life is Filled"
AUGMENT_SLOTS = {
    "BodyArmour": "body armour",
    "Helm": "helmet",
    "Gloves": "gloves",
    "Boots": "boots",
}


def ours(u):
    out = {"average hit": u["average_hit"]}
    for i, t in enumerate(TYPES):
        out[f"{t} before mitigation"] = u["pre"][i]
    out["crit chance"] = 100 * u["crit_chance"]
    out["crit effect"] = u["crit_mult"]
    out["hit chance"] = 100 * u["hit_chance"]
    out["uses per second"] = 1 / u["attack_time"]
    return out


def our_ailments(u, rate, more):
    """One Ailment of each kind. `rate` is PoB2's hits per second, which decides its chance to
    Ignite, `more` the multiplier only its hit has."""
    out = {"Poison stack limit": u["poison_stacks"]} if u["poison_chance"] else {}
    flammability = 100 * u["flammability"]
    chance = {
        "Poison": 100 * u["poison_chance"],
        "Bleed": 100 * u["bleed_chance"],
        "Ignite": min(100, flammability * more * max(1, 8 * rate)),
        "Shock": min(100, 100 * u["shock_chance"] * more),
    }
    size = {
        "Poison": u["poison_dps"],
        "Bleed": u["bleed_dps"],
        "Ignite": u["ignite_dps"],
        "Shock": 100 * u["shock"],
    }
    for k, c in chance.items():
        out[f"{k} chance"] = c
        if c:
            out[f"{k} size"] = size[k]
            out[f"{k} duration"] = u[f"{k.lower()}_s"]
    return out


def hands(r):
    """PoB2 calculates each weapon that strikes on its own."""
    return [h for h in (r["main"], r.get("off")) if h] or [r["output"]]


def joined(rows):
    """Both weapons as one, like combineStat (PoB2 0.28 Modules/CalcOffence.lua:2848-2900):
    mean values, and the mean time of a use. Ours is the mean hit, so only Bleeding and Poison
    are weighted towards the weapon that inflicts more of them (poe_sim/own_weapon.blood)."""
    if len(rows) == 1:
        return rows[0]
    out = {}
    for k in {k: 0 for row in rows for k in row}:
        xs = [row.get(k, 0) for row in rows]
        # A weapon that cannot inflict an Ailment has no size or duration of it, and one that
        # does so more often counts for more.
        kind = k.split()[0]
        if kind in ("Bleed", "Poison") and k.endswith(("size", "duration")):
            part = [(row[f"{kind} chance"], row[k]) for row in rows if k in row]
            out[k] = sum(c * x for c, x in part) / sum(c for c, _ in part)
            continue
        if k == "uses per second":
            out[k] = len(xs) / sum(1 / x for x in xs) if all(xs) else 0
        else:
            out[k] = sum(xs) / len(xs)
    return out


def pace(r):
    """Uses per second."""
    return joined([{"uses per second": h.get("Speed", 0)} for h in hands(r)])[
        "uses per second"
    ]


def their_ailments(r, more=1.0):
    return joined([hand_ailments(r, h, more) for h in hands(r)])


def source(h, kind):
    """The damage an Ailment of this hand is made from."""
    return sum(h.get(f"{kind}{t}{end}", 0) for t in TYPES for end in ("Min", "Max"))


def lean(h, k):
    """A Critical Hit ignites more often, so PoB2's mean Ignite leans towards those. Ours is
    the mean hit. (PoB2's mean over the hits that inflict it, mean over all hits)"""
    crit, size = h.get("CritChance", 0) / 100, h.get("CritMultiplier", 1)
    ph, pc = h.get(f"{k}ChanceOnHit", 0), h.get(f"{k}ChanceOnCrit", 0)
    chance = ph * (1 - crit) + pc * crit
    return (ph * (1 - crit) + pc * crit * size) / (chance or 1), 1 - crit + crit * size


def hand_ailments(r, h, more):
    top = r["output"]
    crit = h.get("CritChance", 0) / 100
    out = {}
    for k in ("Poison", "Bleed", "Ignite", "Shock"):
        c = (
            h.get(f"{k}ChanceOnHit", 0) * (1 - crit)
            + h.get(f"{k}ChanceOnCrit", 0) * crit
        )
        out[f"{k} chance"] = c
        if not c:
            continue
        if k == "Shock":
            out["Shock size"] = 20 * h.get("ShockEffectMod", 1)
            out["Shock duration"] = h.get("ShockDuration", 0)
            continue
        duration = top.get(f"{k}Duration", 0)
        whole = top.get(f"{k}UnmitigatedDamage", 0) / more
        # PoB2 keeps the one of the hand it calculates last.
        last = hands(r)[-1]
        whole *= lean(h, k)[1] / (lean(last, k)[0] or 1)
        if h is not last and source(last, k):
            whole *= source(h, k) / source(last, k)
        out[f"{k} size"] = whole / duration if duration else 0
        out[f"{k} duration"] = duration
        if k == "Poison":
            out["Poison stack limit"] = top.get("PoisonStacksMax", 1)
    return out


def ailment_gaps(mine, other, limit, base=None):
    """Ailment quantities that differ. `base` holds both sides of the whole build: a
    difference it already has is not reported again for every part."""
    for k in {**mine, **other}:
        x, y = mine.get(k, 0), other.get(k, 0)
        kind = k.split()[0]
        if max(mine.get(f"{kind} chance", 0), other.get(f"{kind} chance", 0)) < TINY:
            continue
        if base and base[0].get(k) and base[1].get(k):
            x *= base[1][k] / base[0][k]
        if k.endswith("chance") and abs(x - y) < TINY:
            continue
        # Of two different weapons, one may be at the limit of 100% and the other not. We
        # take the mean weapon, PoB2 the mean of both chances.
        if k.endswith("chance") and x >= 100 > y > 90:
            continue
        if abs(x - y) > limit * max(abs(x), abs(y)):
            yield k, x, y


def same_bonus(r):
    """See INEVITABLE. True when something had to be put right."""
    main, off = r.get("main"), r.get("off")
    if (
        not (main and off)
        or main.get("CritChance") != 100
        or off.get("CritChance") != 100
    ):
        return False
    here, there = main["CritMultiplier"], off["CritMultiplier"]
    if there >= here:
        return False
    for k in ("AverageHit", "CritEffect", "CritMultiplier"):
        off[k] *= here / there
    # PoB2 keeps the Ailments of the hand it calculates last.
    for k in ("Poison", "Bleed", "Ignite"):
        if r["output"].get(f"{k}UnmitigatedDamage"):
            r["output"][f"{k}UnmitigatedDamage"] *= here / there
    return True


def theirs(r, more=1.0, speed=1.0):
    return joined([hand_hit(h, more, speed) for h in hands(r)])


def hand_hit(h, more, speed):
    out = {"average hit": h.get("AverageHit", 0) * h.get("HitChance", 100) / 100 / more}
    for t in TYPES:
        out[f"{t} before mitigation"] = h.get(f"{t}StoredHitAvg", 0) / more
    out["crit chance"] = h.get("CritChance", 0)
    out["crit effect"] = h.get("CritEffect", 0)
    out["hit chance"] = h.get("HitChance", 100)
    out["uses per second"] = h.get("Speed", 0) / speed
    return out


def clean(line):
    return re.sub(r"\[(?:[^\]|]*\|)?([^\]]*)\]", r"\1", line).replace("\n", " / ")


def without_line(text, line):
    """Item text without one of our lines, which may hold several; None when it is not there."""
    rows = text.split("\n")
    for part in line.split("\n"):
        # PoB2 marks some lines, for example {desecrated}.
        bare = [re.sub(r"^(\{[^}]*\})+", "", r) for r in rows]
        part = part.strip()
        if part not in bare:
            return None
        at = bare.index(part)
        head = next((i for i, r in enumerate(rows) if r.startswith("Implicits: ")), -1)
        count = int(rows[head].split()[1]) if head >= 0 else 0
        if head < at <= head + count:
            rows[head] = f"Implicits: {count - 1}"
        del rows[at]
    return "\n".join(rows)


class Pack:
    """Items of a stage as the exported PoB2 file has them."""

    def __init__(self, xml, stage):
        self.items = {
            m[1]: html.unescape(re.sub(r"<[^>]*>", "", m[0])).strip()
            for m in re.finditer(r'<Item [^>]*?id="(\d+)".*?</Item>', xml, re.DOTALL)
        }
        body = re.search(rf'<ItemSet id="{stage}".*?</ItemSet>', xml, re.DOTALL)[0]
        self.slots = {
            html.unescape(n): i
            for n, i in re.findall(r'<Slot name="([^"]*)" itemId="(\d+)"', body)
        }

    def text(self, slot):
        return self.items.get(self.slots.get(slot))


def weapon_text(state, hand):
    """What the weapon of a hand does, without its name. None when it holds no weapon."""
    it = state["items"].get(f"{hand}1") or state["items"].get(f"{hand}2")
    if not it or not (it.get("local") or it.get("affixes") or it.get("unique_lines")):
        return None
    lines = sorted(
        [a["text"] for a in it.get("affixes") or []] + (it.get("unique_lines") or [])
    )
    return it["base_name"], lines, sorted(it.get("augments") or [])


def parts(state, pack, augments):
    """(label, our patch, PoB2's slot, its new text). A label without a patch: not comparable."""
    for slot, it in state["items"].items():
        if not it or slot not in SLOTS:
            continue
        where, name = SLOTS[slot], f"{slot} {it['name']}"
        text = pack.text(where)
        if text is None:
            yield name, None, where, None
            continue
        twin = slot in ("Weapon1", "Offhand1") and not state["items"].get(
            slot[:-1] + "2"
        )

        def less(twin=twin, slot=slot, it=it, **change):
            return {"items": {slot: {**it, **change}}}, twin

        # Without a weapon there is no attack to compare.
        if not slot.startswith("Weapon"):
            yield name, ({"items": {slot: None}}, twin), where, None
        # A unique is one rule to the simulator, often known by name: judged whole.
        whole = it["rarity"] == "Unique" and not slot.startswith("Weapon")
        for field in (
            "affixes",
            *(() if whole else ("unique_lines", "implicit_lines_override")),
            "corrupted_implicit_lines",
        ):
            lines = it.get(field) or []
            for i, x in enumerate(lines):
                line = x["text"] if field == "affixes" else x
                left = lines[:i] + lines[i + 1 :]
                if field in ("unique_lines", "implicit_lines_override"):
                    left = left or [NOTHING]
                new = without_line(text, line)
                yield (
                    f"{name}: {line}",
                    less(**{field: left}) if new else None,
                    where,
                    new,
                )
        if it.get("anoint_node"):
            new = without_line(text, f"Allocates {it['anoint_name']}")
            patch = less(anoint_node=None, anoint_name=None) if new else None
            yield f"{name}: Allocates {it['anoint_name']}", patch, where, new
        worn = it.get("augments") or []
        rows = text.split("\n")
        made = [i for i, r in enumerate(rows) if r.startswith("{enchant}{rune}")]
        names = [i for i, r in enumerate(rows) if r.startswith("Rune: ")]
        head = next((i for i, r in enumerate(rows) if r.startswith("Implicits: ")), -1)
        sizes = []
        for a in worn:
            # "Iron Rune (weapon)", or only the name when the slot decides.
            m = re.match(r"(.*?)(?: \(([^()]*)\))?$", a)
            kinds = augments.get(m[1], {}).get("slots", {})
            own = AUGMENT_SLOTS.get(slot[:-1], "weapon")
            kind = "body armour" if m[2] == "body" else (m[2] or own).lower()
            data = kinds.get(kind) or kinds.get("armour", {})
            sizes.append(len("\n".join(data.get("lines", [])).split("\n")))
        fits = len(made) == sum(sizes)
        for i, a in enumerate(worn):
            gone = set(made[sum(sizes[:i]) : sum(sizes[: i + 1])])
            left = list(rows)
            # PoB2 makes the effect from the name; the lines are only what it shows.
            left[names[i]] = "Rune: None"
            left[head] = f"Implicits: {int(rows[head].split()[1]) - len(gone)}"
            new = "\n".join(r for k, r in enumerate(left) if k not in gone)
            patch = less(augments=worn[:i] + worn[i + 1 :]) if fits else None
            yield f"{name}: {a}", patch, where, new
    for sock, j in (state.get("jewels") or {}).items():
        name = f"jewel {j.get('name') or j['family']} [{sock}]"
        rest = {k: v for k, v in state["jewels"].items() if k != sock}
        text = pack.text(f"Jewel {sock}")
        yield name, ({"jewels": rest}, False) if text else None, f"Jewel {sock}", None
        mods = j.get("mods") or []
        if not text or len(mods) < 2:
            continue
        rows = text.split("\n")
        head = next(i for i, r in enumerate(rows) if r.startswith("Implicits: "))
        first = head + 1 + int(rows[head].split()[1])
        own = [
            i
            for i in range(first, len(rows))
            if not re.match(r"Limited to|Corrupted$|Historic$|Radius", rows[i])
        ]
        for i, m in enumerate(mods):
            fits = len(own) == len(mods) and f"{abs(m['value']):g}" in rows[own[i]]
            label = rows[own[i]] if fits else f"{m['mod_key']} {m['value']:g}"
            new = "\n".join(rows[: own[i]] + rows[own[i] + 1 :]) if fits else None
            left = {**rest, sock: {**j, "mods": mods[:i] + mods[i + 1 :]}}
            patch = ({"jewels": left}, False) if fits else None
            yield f"{name}: {label}", patch, f"Jewel {sock}", new


class Check:
    def __init__(self, a):
        self.a = a
        self.build, self.states = load_results(a.results)
        self.augments = read_json(REPO, DB, "augments_1.0.json")["augments"]
        self.tree = read_json(REPO, TREE)
        self.run = Runner(a.exe, a.work, 4)
        with open(a.xml) as f:
            self.xml = f.read()
        self.known = {v[1] for v in CONFIG.values()}
        self.extra = {}
        # A class has its own version of some passives.
        self.twins = collections.defaultdict(list)
        for c in self.tree["classes"]:
            for n, twin in ((c or {}).get("overridePairs") or {}).items():
                self.twins[str(n)].append(str(twin))

    def pob(self, tag, stage, moment, skills, xml, items, nodes):
        config = {k: v[0] for k, v in CONFIG.items()}
        config.update(self.extra.get(stage, {}))
        for k, v in moment.items():
            config.update(MOMENTS[k](v))
        if moment.get("rage"):
            # PoB2 drops the Rage of this moment when the part taken away was its only source.
            lines = [config.get("customMods"), "Gain 1 Rage on Melee Hit"]
            config["customMods"] = "\n".join(x for x in lines if x)
        top = os.path.abspath(os.path.join(self.a.work, f"pob{os.getpid()}-{tag}"))
        for end, text in ((".xml", xml), (".items", json.dumps(items))):
            with open(top + end, "w") as f:
                f.write(text)
        src = os.environ["SEBBUILD_POB2_SRC"]
        lua = os.path.join(REPO, "native/blood/pkg/poe_pobdiff/hits.lua")
        p = subprocess.run(
            [os.environ["SEBBUILD_LUAJIT"], lua, top + ".xml", str(stage)]
            + [top + ".json", json.dumps(config), *skills],
            cwd=src,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "HITS_WITHOUT": ",".join(nodes),
                "HITS_ITEMS": top + ".items",
                "LUA_PATH": f"{src}/../runtime/lua/?.lua;{src}/../runtime/lua/?/init.lua;{src}/?.lua;;",
            },
        )
        if p.returncode:
            raise SystemExit("\n".join(p.stderr.splitlines()[-8:]))
        out = read_json(top + ".json")
        for end in (".xml", ".items", ".json"):
            os.remove(top + end)
        return {r["skill"]: r for r in out if r.get("statSet", 1) == 1}

    def passives(self, n, cases):
        """Our hits without the text of one passive, its path kept."""
        nodes, over = self.tree["nodes"], self.tree["skillOverrides"]
        if nodes[n]["name"].startswith(BY_ID):
            # The simulator knows these by id, not by text, and nothing hangs on one.
            cut = [
                {
                    **c,
                    "state": {
                        **c["state"],
                        **{
                            s: [x for x in c["state"].get(s, []) if str(x) != n]
                            for s in SETS
                        },
                    },
                }
                for c in cases
            ]
            return self.run.run(cut)
        text = json.dumps(
            {
                **self.tree,
                "nodes": {**nodes, n: {**nodes[n], "stats": []}},
                "skillOverrides": {
                    **over,
                    **{t: {**over[t], "stats": []} for t in self.twins[n]},
                },
            },
            separators=(",", ":"),
        )
        name = f"without-{os.getpid()}-{cases[0]['stage']}-{n}"
        top = altered_root(self.a.work, name, {TREE: text})
        try:
            return self.run.run(cases, top)
        finally:
            subprocess.run(["rm", "-r", top], check=True)

    def stage(self, stage, pool):
        """Starts the work of a stage. Returns what is needed to judge it."""
        state, xml = self.states[stage], self.xml
        for sock, j in list((state.get("jewels") or {}).items()):
            if j["family"] in LEFT_OUT:
                self.known.add(LEFT_OUT[j["family"]])
                rest = {k: v for k, v in state["jewels"].items() if k != sock}
                state = {**state, "jewels": rest}
                worn = Pack(xml, stage).slots[f"Jewel {sock}"]
                xml = re.sub(rf'<(Socket|Slot) [^>]*itemId="{worn}"[^>]*/>', "", xml)
        skills = list(
            dict.fromkeys((state["primary_boss_skill"], state["primary_clear_skill"]))
        )
        for s in state["skills"]:
            fights = next(x for x in state["skills"] if x["name"] == skills[0])
            if s["name"] == "Magma Barrier" and set(s["weapon_sets"]) >= set(
                fights["weapon_sets"]
            ):
                more = 25 + 0.25 * s["quality"]
                self.extra[stage] = {"customMods": f"{more:g}% increased Block chance"}
                self.known.add(MAGMA)
        nodes = self.tree["nodes"]
        ids = [
            n
            for n in dict.fromkeys(str(n) for s in SETS for n in state.get(s, []))
            if n in nodes and nodes[n].get("stats")
        ]
        todo, skipped, items = {}, [], []
        for label, patch, slot, text in parts(state, Pack(xml, stage), self.augments):
            if patch is None:
                skipped.append(label)
                continue
            key = f"item{len(todo)}"
            todo[key] = (label, patch[0])
            items.append({"key": key, "slot": slot, "twin": patch[1]})
            if text:
                items[-1]["text"] = text
        moments = []
        for m in FIGHT:
            pairs = (x.partition("=") for x in m.split(",") if x)
            moments.append({k: float(v or 1) for k, _, v in pairs})
        cases = []
        for i, m in enumerate(moments):
            at = {k: v if k in ("rage", "frenzy") else bool(v) for k, v in m.items()}
            for s in skills:
                cases.append(
                    {
                        "key": f"{i}|{s}",
                        "build_id": self.build,
                        "stage": stage,
                        "state": {**state, **as_main(state, s)},
                        "hit": at,
                    }
                )
        links = {}
        for s in skills:
            worn = next(x for x in state["skills"] if x["name"] == s)["supports"]
            links[s] = {f"support:{x}": x for x in worn}
        gear = cases + [
            {**c, "key": f"{c['key']}|{k}", "state": None, "base": c["key"], "patch": p}
            for c in cases
            for k, (_, p) in todo.items()
        ]
        for c in cases:
            s = c["key"].split("|")[1]
            for k, x in links[s].items():
                less = [
                    {**g, "supports": [y for y in g["supports"] if y != x]}
                    if g["name"] == s
                    else g
                    for g in c["state"]["skills"]
                ]
                gear.append(
                    {
                        "key": f"{c['key']}|{k}",
                        "base": c["key"],
                        "patch": {"skills": less},
                        "hit": c["hit"],
                    }
                )
        for c in gear:
            if c.get("state", 0) is None:
                del c["state"]
        return {
            "stage": stage,
            "state": state,
            "skills": skills,
            "ids": ids,
            "todo": todo,
            "links": links,
            "skipped": skipped,
            "mixed": weapon_text(state, "Weapon") != weapon_text(state, "Offhand"),
            "leeching": any(
                NEVER_ENDS in (it or {}).get("unique_lines", [])
                for it in state["items"].values()
            ),
            "pob": [
                pool.submit(self.pob, f"{stage}-{i}", stage, m, skills, xml, items, ids)
                for i, m in enumerate(moments)
            ],
            "gear": pool.submit(self.run.run, gear),
            "bare": {n: pool.submit(self.passives, n, cases) for n in ids},
        }

    def judge(self, job):
        """Prints a stage. Returns the number of unexplained differences."""
        limit, bad, nodes = self.a.limit, 0, self.tree["nodes"]
        gear = job["gear"].result()
        bare = {n: f.result() for n, f in job["bare"].items()}
        found, judged = collections.defaultdict(list), 0
        print(f"\nStage {job['stage']}")
        for i, moment in enumerate(FIGHT):
            pob = job["pob"][i].result()
            when = "in a fight" if moment else "no conditions"
            for s in job["skills"]:
                r, base = pob.get(s, {}), gear[f"{i}|{s}"]
                if "main" not in r or "level" not in base:
                    print(f"  FAIL {s}: not in this build on both sides")
                    bad += 1
                    continue
                mended = False
                if any(x["source"] == "Tree:55135" for x in r["mods"]["critBonusMore"]):
                    mended = same_bonus(r)
                    for x in r["without"].values():
                        same_bonus(x)
                    if mended:
                        self.known.add(INEVITABLE)
                factor = collections.Counter(moreDamage=1.0, speedMore=1.0)
                for (kind, source), why in ELSEWHERE.items():
                    for row in r["mods"][kind]:
                        if row["source"] == source:
                            factor[kind] *= 1 + row["value"] / 100
                            self.known.add(why)
                more, speed = factor["moreDamage"], factor["speedMore"]
                u0, t0 = ours(base), theirs(r, more, speed)
                echoes = 1.0
                for key, x in job["links"][s].items():
                    if x.startswith("Ancestral Call"):
                        echoes = (
                            base["average_hit"] / gear[f"{i}|{s}|{key}"]["average_hit"]
                        )
                        self.known.add(ECHOES)
                mixed = bool(r.get("off")) and job["mixed"]
                off = []
                for k, x in u0.items():
                    y = t0[k]
                    if k == "average hit":
                        x /= echoes
                    # A damage type that is a sliver of the hit is judged by the hit.
                    share = max(x, y) / max(sum(base["pre"]), 1e-9)
                    if "before" in k and share < limit:
                        continue
                    # Armour takes more from the smaller hit PoB2 had for the off-hand.
                    room = 2 * limit if mended and k == "average hit" else limit
                    if abs(x - y) <= room * max(abs(y), 1e-9):
                        continue
                    sped = any(
                        "Crescendo" in row["source"] for row in r["mods"]["speedInc"]
                    )
                    if k == "uses per second" and job["leeching"] and not moment:
                        self.known.add(LEECHING)
                        continue
                    if k == "uses per second" and sped and 0.8 < x / y < 1:
                        self.known.add(CRESCENDO)
                        continue
                    off.append(f"{k} {x:.4g} ours, {y:.4g} PoB2")
                if r.get("resting"):
                    self.known.add(RESTING)
                # Both weapons hit in one use.
                hits = 2 if r.get("bothHit") and r.get("off") else 1
                rate = hits * pace(r) * t0["hit chance"] / 100
                ailing = our_ailments(base, rate, more), their_ailments(r, more)
                for k, x, y in ailment_gaps(*ailing, limit):
                    if mixed and k == "Shock chance":
                        self.known.add(MIXED)
                        continue
                    off.append(f"{k} {x:.4g} ours, {y:.4g} PoB2")
                taken = r["output"].get("PoisonEffMult")
                if not moment and taken is not None and base["poison_chance"]:
                    x = base["poison_taken"]
                    if abs(x - taken) > limit * max(x, taken):
                        off.append(f"Poison taken {x:.4g} ours, {taken:.4g} PoB2")
                bad += bool(off)
                print(
                    f"  {'FAIL' if off else 'ok  '} {s}, {when}: average hit {u0['average hit']:.0f} ours, "
                    f"{t0['average hit']:.0f} PoB2{'. ' if off else ''}{'; '.join(off)}"
                )
                things = (
                    [
                        (v[0], gear[f"{i}|{s}|{k}"], r["without"].get(k))
                        for k, v in job["todo"].items()
                    ]
                    + [
                        (
                            f"support {x} of {s}",
                            gear[f"{i}|{s}|{k}"],
                            r["without"].get(k),
                        )
                        for k, x in job["links"][s].items()
                    ]
                    + [
                        (
                            f"passive {nodes[n]['name']} [{n}]: "
                            + " / ".join(map(clean, nodes[n]["stats"])),
                            bare[n][f"{i}|{s}"],
                            r["without"].get(n),
                        )
                        for n in job["ids"]
                    ]
                )
                for label, mine, other in things:
                    judged += 1
                    if other is None or "level" not in mine:
                        found[label].append("not calculated on both sides")
                        continue
                    # Without the support, PoB2 does not have the multiplier either.
                    named = SUPPORT_SOURCE.get(label.partition(" of ")[0])
                    here = product(
                        x for x in r["mods"]["moreDamage"] if x["source"] == named
                    )
                    more_now = more / here
                    u, t = ours(mine), theirs(other, more_now, speed)
                    for k in (
                        "average hit",
                        "crit chance",
                        "crit effect",
                        "uses per second",
                    ):
                        # What having the part is worth, as a factor.
                        x = u0[k] / u[k] if u[k] else 0
                        y = t0[k] / t[k] if t[k] else 0
                        if label.startswith("support Heightened Charges of Eviscerate"):
                            self.known.add(HEIGHTENED)
                            continue
                        if (
                            label.startswith("support Ancestral Call")
                            and k == "average hit"
                        ):
                            continue
                        if k == "uses per second" and job["leeching"] and not moment:
                            self.known.add(LEECHING)
                            continue
                        if label.startswith("support Crescendo") and k[:4] == "uses":
                            self.known.add(CRESCENDO)
                            continue
                        if abs(x - y) <= (2 * limit if mended else limit) * max(
                            y, 1e-9
                        ):
                            continue
                        # Without a weapon a use takes another time, and so the share of Echoes.
                        weapon = (
                            label.startswith(("Weapon", "Offhand"))
                            and k == "average hit"
                        )
                        if weapon and (mixed or echoes > 1):
                            self.known.add(MIXED if mixed else ECHOES)
                        else:
                            found[label].append(
                                f"{s}, {when}: {k} {x - 1:+.1%} ours, {y - 1:+.1%} PoB2"
                            )
                    if label.startswith("support Heightened Charges of Eviscerate"):
                        continue
                    for k, x, y in ailment_gaps(
                        our_ailments(
                            mine,
                            (hits if other.get("off") else 1)
                            * pace(other)
                            * t["hit chance"]
                            / 100,
                            more_now,
                        ),
                        their_ailments(other, more_now),
                        limit,
                        ailing,
                    ):
                        if mixed:
                            self.known.add(MIXED)
                            continue
                        found[label].append(
                            f"{s}, {when}: without it, {k} {x:.4g} ours, {y:.4g} PoB2"
                        )
        for label, rows in found.items():
            print(f"  FAIL {clean(label)}")
            for x in dict.fromkeys(rows):
                print(f"         {x}")
        for label in job["skipped"]:
            print(f"  FAIL {clean(label)}: not found in the PoB2 file")
        count = (
            len(job["todo"]) + len(job["ids"]) + sum(map(len, job["links"].values()))
        )
        print(
            f"  {count - len(found)} of {count} items, lines, augments, jewels, supports and passives agree within {limit:.0%} ({judged} comparisons)"
        )
        return bad + len(found) + len(job["skipped"])


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("results")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--xml", required=True, help="the build pack exported with it")
    ap.add_argument("--stages", default="7,8,9,10")
    ap.add_argument("--limit", type=float, default=0.03)
    ap.add_argument("--threads", type=int, default=8)
    a = ap.parse_args()
    check = Check(a)
    with ThreadPoolExecutor(a.threads) as pool:
        jobs = [check.stage(int(n), pool) for n in a.stages.split(",")]
        bad = sum([check.judge(j) for j in jobs])
    print("\nKnown differences, allowed for above:")
    for why in sorted(check.known):
        print(f"  {why}")
    print(f"\n{'FAIL: ' + str(bad) + ' unexplained differences' if bad else 'PASS'}")
    sys.exit(2 if bad else 0)


if __name__ == "__main__":
    main()
