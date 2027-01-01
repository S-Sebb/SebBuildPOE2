"""Flasks, charms, uniques, affixes, implicits, augments and passive nodes."""

import collections
import json
import re

from common import DB, blank, changes
from lab import contexts, judge, merged, unmet

SLOT_OF = {
    "Body Armours": "BodyArmour1",
    "Helmets": "Helm1",
    "Gloves": "Gloves1",
    "Boots": "Boots1",
    "Belts": "Belt1",
    "Amulets": "Amulet1",
    "Rings": "Ring1",
    "Shields": "Offhand1",
    "Bucklers": "Offhand1",
    "Foci": "Offhand1",
    "Quivers": "Offhand1",
    "Life Flasks": "LifeFlask1",
    "Mana Flasks": "ManaFlask1",
    "Charms": "Charm1",
}
RANGE = re.compile(r"(-?)\((-?\d[\d.]*)\s*[—–-]\s*(-?\d[\d.]*)\)")


def rolled(line):
    """A data line at its last listed roll, without markup."""
    line = re.sub(r"\[([^\]|]*\|)?([^\]]*)\]", r"\2", line)
    return RANGE.sub(lambda m: m.group(1) + m.group(3), line).replace("\n", " ")


def shape(line):
    return re.sub(r"[\d.]+", "#", line)


def affix(
    line, name="EffectCheck", table="", prefix=True, family="EffectCheck", values=()
):
    return {
        "table": table,
        "mod_name": name,
        "gen": "P" if prefix else "S",
        "level": 1,
        "families": [family],
        "values": list(values)
        or [float(x) for x in re.findall(r"\d+(?:\.\d+)?", line)],
        "text": line,
        "affix_tier": 1,
    }


class Bench:
    """Collects with/without item pairs and evaluates them in one go."""

    def __init__(self, lab):
        self.lab, self.cases, self.rules = lab, {}, []

    def rule(
        self, source, owner, rule, slot, without, with_, text=None, base=None, **more
    ):
        """`base` names the item both sides share, so contexts reuse its reference."""
        ctxs, missing = contexts(self.lab, text or rule)
        tests = []
        for key, state, patch in ctxs:
            ref = f"{key}|{slot}|{base or json.dumps(without, sort_keys=True)}"
            if ref not in self.cases:
                self.cases[ref] = {
                    "key": ref,
                    "base": state,
                    "patch": merged(patch, {slot: without}),
                }
            k = f"{key}|{source}|{owner}|{rule}|{slot}"
            self.cases[k] = {
                "key": k,
                "base": state,
                "ref": ref,
                "patch": merged(patch, {slot: with_}),
            }
            tests.append((key, k, ref))
        self.rules.append((source, owner, rule, tests, missing, text, more))

    def finish(self, files=None):
        cases = list(self.cases.values())
        res = self.lab.eval_bare(cases, files) if files else self.lab.eval(cases)
        for source, owner, rule, tests, missing, text, more in self.rules:
            refs = [res[r] for _, _, r in tests]
            rejected = {
                e
                for _, k, _ in tests
                for e in res[k].get("new_errors", [])
                if e.startswith("Item ")
                and "requires level" not in e
                and "ilvl" not in e
            }
            if rejected and not any(changes(res[k]) for _, k, _ in tests):
                self.lab.add(
                    source,
                    owner,
                    rule,
                    "rejected",
                    why=min(rejected)[:160],
                    contexts=len(tests),
                    **more,
                )
                continue
            lack = ", ".join(x for x in (missing, unmet(text or rule, refs)) if x)
            judge(
                self.lab,
                source,
                owner,
                rule,
                [(c, res[k]) for c, k, _ in tests],
                text=text,
                missing=lack,
                **more,
            )
        return res


def spawns(mod, tags):
    for k, v in zip(mod["weight_key"], mod["weight_val"]):
        if k in tags:
            return v > 0
    return False


def best_base(lab, tags_of, want=None, cls=None, level=82):
    pick = [
        b
        for n, b in lab.bases.items()
        if b["level"] <= level
        and (cls is None or b["class"] == cls)
        and (want is None or want(tags_of.get(n, [])))
    ]
    return max(pick, key=lambda b: (b["level"], b["name"]), default=None)


def flasks(lab, hosts):
    tags = {n: b["tags"] for n, b in lab.data("bases_1.0.json")["bases"].items()}
    mods = lab.data("special_mods_1.0.json")
    bench = Bench(lab)
    for cls in ("Life Flasks", "Mana Flasks", "Charms"):
        slot, kind = SLOT_OF[cls], "charm" if cls == "Charms" else "flask"
        for b in lab.bases.values():
            if b["class"] == cls:
                said = (
                    " / ".join(
                        lab.data("bases_1.0.json")["bases"][b["name"]]["implicit_lines"]
                    )
                    or b["name"]
                )
                bench.rule(
                    f"{kind} base",
                    b["name"],
                    "whole item",
                    slot,
                    None,
                    blank(slot, b["name"], "Magic"),
                    text=said,
                    base="none",
                    says=said,
                )
        base = best_base(lab, tags, cls=cls)["name"]
        # Highest tier of each group and line wording.
        best = {}
        for m in mods["charm_mods" if kind == "charm" else "flask_mods"]:
            if m["spawnable"] and spawns(m, tags[base]):
                best[m["group"], shape(rolled(" ".join(m["lines"])))] = m
        for m in best.values():
            plain = blank(slot, base, "Magic")
            lines = [rolled(x) for x in m["lines"]]
            whole = {
                **plain,
                "affixes": [
                    affix(
                        "\n".join(lines), m["id"], "", m["type"] == "Prefix", m["group"]
                    )
                ],
            }
            bench.rule(
                f"{kind} affix",
                cls,
                " / ".join(lines),
                slot,
                plain,
                whole,
                base="blank",
                says=m["id"],
            )
    bench.finish()
    uniques(lab, hosts, only=("LifeFlask1", "ManaFlask1", "Charm1"))


def words(x):
    stop = {
        "the",
        "you",
        "your",
        "with",
        "and",
        "for",
        "per",
        "when",
        "from",
        "have",
        "has",
        "are",
        "active",
        "true",
        "kind",
        "value",
        "params",
        "effect",
        "type",
        "pct",
        "stat",
    }
    return {w[:5] for w in re.findall(r"[a-z]{3,}", str(x).lower())} - stop


def uniques(lab, hosts, only=None):
    data = lab.data("uniques_1.0.json")["uniques"]
    prims = lab.data("unique_primitives_1.0.json")
    worn = {i["name"] for st in lab.states.values() for i in st["items"].values()}
    cases, plan = {}, []
    hollow, batches = [], collections.defaultdict(lambda: ([], []))
    for name, u in data.items():
        slot = {"Weapon1": "Weapon1", "Offhand1": "Offhand1"}.get(u["slot"], u["slot"])
        if (
            slot == "Jewel"
            or (only and slot not in only)
            or (not only and slot in ("LifeFlask1", "ManaFlask1", "Charm1"))
        ):
            continue
        b = lab.bases.get(u["base_name"])
        if b is None:
            lab.add(
                "unique line",
                name,
                "whole item",
                "no_context",
                why=f"unknown base {u['base_name']}",
            )
            continue
        lines = [rolled(x) for x in u["explicit_lines"]]
        item = blank(
            slot,
            u["base_name"],
            "Unique",
            name=name,
            unique_lines=lines,
            implicit_lines_override=[rolled(x) for x in u["implicit_lines"]],
        )
        if slot in ("LifeFlask1", "ManaFlask1", "Charm1"):
            item["quality"] = 0
        ctxs, missing = contexts(
            lab, " ".join(lines + u["implicit_lines"]) + " " + b["class"]
        )
        ctxs = ctxs[:9]
        mine = prims["uniques"].get(name, {}).get("primitives", [])
        per_line, per_prim = [], []
        for c, state, patch in ctxs:
            full = f"{c}|{name}"
            cases[full] = {
                "key": full,
                "base": state,
                "patch": merged(patch, {slot: item}),
            }
            for where, src in (
                ("unique_lines", lines),
                ("implicit_lines_override", item["implicit_lines_override"]),
            ):
                for i, line in enumerate(src):
                    less = {**item, where: src[:i] + src[i + 1 :] or ["Effect check"]}
                    k = f"{full}|{where}{i}"
                    cases[k] = {
                        "key": k,
                        "base": state,
                        "ref": full,
                        "patch": merged(patch, {slot: less}),
                    }
                    per_line.append((where, i, line, c, k, full))
            for i in range(len(mine)):
                edits, todo = batches[(name, i) if name in worn else i]
                if not edits or edits[-1] != (name, i):
                    edits.append((name, i))
                k = f"{full}|prim{i}"
                todo.append(
                    {"key": k, "base": state, "patch": merged(patch, {slot: item})}
                )
                per_prim.append((i, c, k))
            # The same item without its rules, under its own name and under no known name.
            bare = {
                **item,
                "unique_lines": ["Effect check"],
                "implicit_lines_override": ["Effect check"],
            }
            hollow.append(
                {
                    "key": full + "|anon",
                    "base": state,
                    "patch": merged(patch, {slot: {**bare, "name": "Effect Check"}}),
                }
            )
            hollow.append(
                {
                    "key": full + "|named",
                    "base": state,
                    "ref": full + "|anon",
                    "patch": merged(patch, {slot: bare}),
                }
            )
        plan.append((name, u, mine, ctxs, missing, per_line, per_prim))
    res = lab.eval(list(cases.values()))
    raw = json.dumps(prims)

    def without(edits):
        def make():
            d = json.loads(raw)
            for name, i in edits:
                d["uniques"][name]["primitives"].pop(i)
            return {f"{DB}/unique_primitives_1.0.json": json.dumps(d)}

        return make

    none = json.loads(raw)
    for v in none["uniques"].values():
        v["primitives"] = []
    alt = lab.eval_altered(
        [(f"u{i}", without(e), t) for i, (e, t) in enumerate(batches.values())]
    )
    bare = lab.eval_bare(hollow, {f"{DB}/unique_primitives_1.0.json": json.dumps(none)})

    kind = "flask/charm unique" if only else "unique"
    for name, u, mine, ctxs, missing, per_line, per_prim in plan:
        more = {"worn": int(name in worn), "usable": f"unique:{name}" in lab.modelled}
        by_name = any(changes(bare[f"{c}|{name}|named"]) for c, _, _ in ctxs)
        refs = [res[f"{c}|{name}"] for c, _, _ in ctxs]
        texts = list(dict.fromkeys((w, i, line) for w, i, line, _, _, _ in per_line))
        prim_tests = {}
        for i, p in enumerate(mine):
            tests = [(c, alt[k]) for n, c, k in per_prim if n == i]
            about = words(p["type"]) | words(json.dumps(p["params"]))
            score = {t: len(words(t[2]) & about) for t in texts}
            line = max(score, key=score.get) if score and max(score.values()) else None
            prim_tests.setdefault(line, []).append(tests)
            text = line[2] if line else p["type"]
            judge(
                lab,
                kind + " primitive",
                name,
                f"{p['type']} {json.dumps(p['params'])}",
                tests,
                text=text,
                removed=True,
                want=-1 if p.get("downside") else None,
                downside=bool(p.get("downside")),
                missing=unmet(text, refs),
                says=text,
                **more,
            )
        for t in texts:
            where, i, line = t
            if line.startswith("Grants Skill"):
                lab.add(
                    kind + " line",
                    name,
                    line,
                    "grants_skill",
                    why="tested as a skill gem",
                    **more,
                )
                continue
            tests = [
                (c, res[k]) for w, n, _, c, k, _ in per_line if (w, n) == (where, i)
            ]
            through = [
                x for x in prim_tests.get(t, []) if any(changes(r) for _, r in x)
            ]
            if not any(changes(r) for _, r in tests) and through:
                tests = through[0]
            if not any(changes(r) for _, r in tests) and by_name:
                lab.add(
                    kind + " line",
                    name,
                    line,
                    "by_name",
                    why="code keyed by the item's name acts, so this line cannot be separated",
                    contexts=len(tests),
                    **more,
                )
                continue
            judge(
                lab,
                kind + " line",
                name,
                line,
                tests,
                removed=True,
                missing=", ".join(
                    x
                    for x in (
                        missing if re.search(missing or "$^", line.lower()) else "",
                        unmet(line, refs),
                    )
                    if x
                ),
                **more,
            )


AUGMENT_SLOTS = {
    "helmet": "Helmets",
    "body armour": "Body Armours",
    "gloves": "Gloves",
    "boots": "Boots",
    "armour": "Helmets",
    "buckler": "Bucklers",
    "targe": "Shields",
    "crest shield": "Shields",
    "tower shield": "Shields",
    "focus": "Foci",
    "weapon": "One Hand Swords",
    "caster": "Wands",
    "wand": "Wands",
    "staff": "Staves",
    "sceptre": "Sceptres",
    "one hand mace": "One Hand Maces",
    "two hand mace": "Two Hand Maces",
    "bow": "Bows",
    "crossbow": "Crossbows",
    "quarterstaff": "Quarterstaves",
    "spear": "Spears",
    "talisman": "Talismans",
    "dagger": "Daggers",
    "sword": "One Hand Swords",
    "one hand sword": "One Hand Swords",
    "two hand sword": "Two Hand Swords",
}


def affixes(lab, hosts):
    """Rare affixes, corrupted and desecrated modifiers, essences, base implicits and augments."""
    raw = lab.data("bases_1.0.json")["bases"]
    tags = {n: b["tags"] for n, b in raw.items()}
    bench, done = Bench(lab), set()

    def slot_for(cls):
        return SLOT_OF.get(cls, "Weapon1")

    def group(cls):
        return cls if cls in SLOT_OF else "weapon"

    tops = {}  # best base per class and affix table set
    for b in lab.bases.values():
        if (
            b["tables"]
            and b["level"] <= 78
            and b["class"] not in ("Jewels", "Life Flasks", "Mana Flasks", "Charms")
        ):
            k = (b["class"], tuple(b["tables"]))
            if k not in tops or b["level"] > tops[k]["level"]:
                tops[k] = b
    best = {}
    for a in lab.affixes:
        if "text" in a and a["rolled_family"] == "+".join(a["families"]):
            k = (a["table"], a["rolled_family"], a["prefix"])
            if k not in best or a["level"] > best[k]["level"]:
                best[k] = a
    for (cls, tables), b in tops.items():
        slot, plain = slot_for(cls), blank(slot_for(cls), b["name"])
        for a in best.values():
            if a["table"] not in tables or (group(cls), shape(a["text"])) in done:
                continue
            done.add((group(cls), shape(a["text"])))
            with_ = {
                **plain,
                "affixes": [
                    affix(
                        a["text"],
                        a["mod_name"],
                        a["table"],
                        a["prefix"],
                        a["families"][0],
                        a["values"],
                    )
                ],
            }
            with_["affixes"][0]["families"] = a["families"]
            bench.rule(
                "affix",
                cls,
                a["text"].replace("\n", " / "),
                slot,
                plain,
                with_,
                text=a["text"],
                cls=cls if group(cls) == "weapon" else "",
                base=b["name"],
            )
    special = lab.data("special_mods_1.0.json")
    by_class = {cls: b for (cls, _), b in tops.items()}
    for kind in (
        "corrupted_implicits",
        "upgraded_corrupted_implicits",
        "desecrated_mods",
    ):
        for m in (
            special[kind] if isinstance(special[kind], list) else special[kind].values()
        ):
            if not m.get("spawnable", True) or "weight_key" not in m:
                continue
            for cls, b in by_class.items():
                text = " / ".join(rolled(x) for x in m["lines"])
                if (
                    not spawns(m, tags[b["name"]])
                    or (group(cls), kind, shape(text)) in done
                ):
                    continue
                done.add((group(cls), kind, shape(text)))
                slot, plain = slot_for(cls), blank(slot_for(cls), b["name"])
                if kind != "desecrated_mods":
                    plain.update(corrupted=True, is_corrupted=True)
                if kind == "desecrated_mods":
                    with_ = {
                        **plain,
                        "affixes": [
                            affix(
                                "\n".join(rolled(x) for x in m["lines"]),
                                m["name"],
                                "",
                                m["affix"] == "Prefix",
                                m["group"],
                            )
                        ],
                    }
                else:
                    with_ = {
                        **plain,
                        "corrupted_implicit_lines": [rolled(x) for x in m["lines"]],
                    }
                bench.rule(
                    kind.replace("_", " ").rstrip("s"),
                    cls,
                    text,
                    slot,
                    plain,
                    with_,
                    text=text,
                    cls=cls if group(cls) == "weapon" else "",
                    base=b["name"] + kind,
                    says=m["id"],
                )
    # Base implicits, one base per wording.
    for n, b in raw.items():
        cls = b["item_class"]
        for line in b["implicit_lines"]:
            if (
                cls in ("Jewels", "Life Flasks", "Mana Flasks", "Charms")
                or n not in lab.bases
                or line.startswith("{variant")
            ):
                continue
            text = rolled(line)
            if (group(cls), "implicit", shape(text)) in done:
                continue
            done.add((group(cls), "implicit", shape(text)))
            if text.startswith("Grants Skill"):
                lab.add(
                    "implicit", n, text, "grants_skill", why="tested as a skill gem"
                )
                continue
            slot = slot_for(cls)
            keep = [rolled(x) for x in b["implicit_lines"]]
            with_ = blank(slot, n, implicit_lines_override=keep)
            less = [x for x in keep if x != text] or ["Effect check"]
            bench.rule(
                "implicit",
                n,
                text,
                slot,
                blank(slot, n, implicit_lines_override=less),
                with_,
                text=text,
                cls=cls if group(cls) == "weapon" else "",
            )
    seen = set()
    for name, a in lab.data("augments_1.0.json")["augments"].items():
        for where, s in a["slots"].items():
            cls = AUGMENT_SLOTS.get(where)
            b = by_class.get(cls)
            text = " / ".join(rolled(x) for x in s["lines"])
            if (where, shape(text)) in seen or not text:
                continue
            seen.add((where, shape(text)))
            if where in ("targe", "crest shield", "tower shield"):
                word = {
                    "targe": "Targe",
                    "crest shield": "Crest Shield",
                    "tower shield": "Tower Shield",
                }[where]
                b = max(
                    (
                        x
                        for x in lab.bases.values()
                        if x["class"] == "Shields"
                        and x["level"] <= 78
                        and word in x["name"]
                    ),
                    key=lambda x: x["level"],
                    default=None,
                )
            if b is None:
                lab.add("augment", name, text, "no_context", why=f"no {where} base")
                continue
            slot = slot_for(b["class"])
            plain = blank(slot, b["name"], socket_count=1)
            bench.rule(
                "augment",
                f"{name} ({where})",
                text,
                slot,
                {**plain, "augments": [f"{INERT} {s['type']} ({where})"]},
                {**plain, "augments": [f"{name} ({where})"]},
                text=text,
                cls=cls if group(cls) == "weapon" else "",
                base=f"{b['name']}+{s['type']} {where}",
            )
    # Some builds gain per socketed Rune, so compare with an inert augment of the same type.
    data = lab.data("augments_1.0.json")
    some = next(iter(data["augments"].values()))
    form = next(iter(some["slots"].values()))
    for kind in sorted(
        {s["type"] for a in data["augments"].values() for s in a["slots"].values()}
    ):
        name = f"{INERT} {kind}"
        data["augments"][name] = {
            **some,
            "name": name,
            "slots": {
                w: {
                    **form,
                    "type": kind,
                    "limit": None,
                    "limit_id": None,
                    "local_mod": False,
                    "level_req": 1,
                    "lines": ["Effect check"],
                    "bonded_lines": [],
                }
                for w in AUGMENT_SLOTS
            },
        }
    bench.finish({f"{DB}/augments_1.0.json": json.dumps(data)})


INERT = "Effect Check Placebo"


def paths(tree, state):
    """{node: shortest list of nodes to allocate before it}, from the state's own tree."""
    have = set(state["shared_nodes"]) | set(state["asc_nodes"])
    used = have | {n for k in ("ws1_nodes", "ws2_nodes", "ws3_nodes") for n in state[k]}
    before, queue = {n: None for n in have}, collections.deque(sorted(have))
    while queue:
        cur = queue.popleft()
        n = tree["nodes"].get(cur, {})
        for nb in n.get("out", []) + n.get("in", []):
            m = tree["nodes"].get(nb)
            if m is None or nb == "root" or nb in before or nb in used:
                continue
            if (
                m.get("isMastery")
                or m.get("isOnlyImage")
                or m.get("unlockConstraint")
                or m.get("classStartIndex") is not None
                or m.get("isAscendancyStart")
            ):
                continue
            # The ordinary tree and an ascendancy are never connected.
            if m.get("ascendancyId") != n.get("ascendancyId"):
                continue
            before[nb] = cur
            queue.append(nb)
    out = {}
    for n in before:
        if n in have:
            continue
        way, cur = [], before[n]
        while cur not in have:
            way.append(cur)
            cur = before[cur]
        out[n] = way
    return out


def passives(lab, hosts):
    tree = lab.root and json.loads(
        open(f"{lab.root}/data/reference/tree-1.0.0.json").read()
    )
    taken = {
        n
        for st in lab.states.values()
        for k in ("shared_nodes", "ws1_nodes", "ws2_nodes", "asc_nodes")
        for n in st[k]
    }
    plain = lambda x: re.sub(r"\[([^\]|]*\|)?([^\]]*)\]", r"\2", x).replace("\n", " ")
    ways = {k: paths(tree, st) for k, st in lab.states.items()}
    # One node per wording: reachable, with nothing else on it, and close to a build.
    pick = {}
    for nid, n in tree["nodes"].items():
        if (
            nid == "root"
            or nid in taken
            or n.get("isMastery")
            or n.get("isOnlyImage")
            or n.get("isJewelSocket")
            or n.get("isGenericAttribute")
            or n.get("isAscendancyStart")
        ):
            continue
        far = min((len(w[nid]) for w in ways.values() if nid in w), default=99)
        for i, line in enumerate(n.get("stats", [])):
            k = (bool(n.get("ascendancyId")), shape(plain(line)))
            score = (far < 99, len(n["stats"]) == 1, not n.get("isKeystone"), -far)
            if k not in pick or score > pick[k][0]:
                pick[k] = (score, nid, i, plain(line))
    cases, plan = {}, []
    batches = collections.defaultdict(lambda: ([], []))
    empty = []
    for _, nid, i, line in pick.values():
        n = tree["nodes"][nid]
        where = "asc_nodes" if n.get("ascendancyId") else "shared_nodes"
        ctxs, missing = contexts(lab, line)
        ctxs = [c for c in ctxs if nid in ways[c[1]]]
        if not ctxs:
            missing = missing or (
                "another ascendancy"
                if n.get("ascendancyId")
                else "not reachable from either class"
            )
        keys = []
        for c, state, patch in ctxs[:9]:
            way = lab.states[state][where] + ways[state][nid]
            ref = f"{c}|{nid}|path"
            cases.setdefault(
                ref, {"key": ref, "base": state, "patch": {**patch, where: way}}
            )
            p = {**patch, where: way + [nid]}
            k = f"{c}|{nid}"
            cases[k] = {"key": k, "base": state, "ref": ref, "patch": p}
            if len(n["stats"]) > 1:
                edits, todo = batches[i]
                edits.append((nid, i))
                todo.append({"key": f"{k}|{i}", "base": state, "patch": p})
            empty.append(
                {"key": f"{k}|{i}|none", "base": state, "ref": ref, "patch": p}
            )
            keys.append((c, k, f"{k}|{i}", ref))
        plan.append((n, nid, i, line, keys, missing))
    res = lab.eval(list(cases.values()))

    def without(edits):
        def make():
            d = json.loads(json.dumps(tree))
            for nid, i in set(edits):
                d["nodes"][nid]["stats"].pop(i)
            return {"data/reference/tree-1.0.0.json": json.dumps(d)}

        return make

    alt = lab.eval_altered(
        [(f"n{i}", without(e), t) for i, (e, t) in enumerate(batches.values())]
    )
    bare = json.loads(json.dumps(tree))
    for _, nid, _, _ in pick.values():
        bare["nodes"][nid]["stats"] = []
    none = lab.eval_bare(
        [c for c in cases.values() if "ref" not in c] + empty,
        {"data/reference/tree-1.0.0.json": json.dumps(bare)},
    )
    for n, nid, i, line, keys, missing in plan:
        kind = (
            "keystone"
            if n.get("isKeystone")
            else "ascendancy"
            if n.get("ascendancyId")
            else "passive"
        )
        single = len(n["stats"]) == 1
        tests = [(c, res[k] if single else alt[a]) for c, k, a, _ in keys]
        owner = f"{n['name']} [{nid}]"
        more = {"usable": bool(keys)}
        if line.startswith("Grants Skill"):
            lab.add(
                kind, owner, line, "grants_skill", why="tested as a skill gem", **more
            )
            continue
        moved = any(changes(r) for _, r in tests)
        if not moved and any(changes(none[f"{k}|{i}|none"]) for _, k, _, _ in keys):
            lab.add(
                kind,
                owner,
                line,
                "by_name",
                why="code keyed by the node acts, so this line cannot be separated",
                contexts=len(tests),
                **more,
            )
            continue
        judge(
            lab,
            kind,
            owner,
            line,
            tests,
            removed=not single,
            missing=", ".join(
                x for x in (missing, unmet(line, [res[r] for *_, r in keys])) if x
            ),
            **more,
        )
