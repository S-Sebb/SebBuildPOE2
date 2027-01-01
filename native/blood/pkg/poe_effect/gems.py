"""Support gems, active gems, Spirit gems and auras."""

import collections
import json
import os
import re
import shutil

from common import DB, HERE, PRIMARY, altered_root, changes, clone, core, intent
from lab import host_patch, judge, merged

# --- support gems -------------------------------------------------------------

# Inert gems added to the test data. Comparing a gem with one of these in the same
# link leaves only its rules, not the effect of one more link.
PLACEBOS = [
    "Effect Check Placebo A",
    "Effect Check Placebo B",
    "Effect Check Placebo C",
]
NO_COST = {
    "cost_multiplier_pct": 100,
    "reservation_multiplier_pct": None,
    "reservation_spirit": 0,
    "additional_reservation_spirit": 0,
    "cooldown_s": None,
}


def support_data(lab):
    """The support data with placebos, and with every cost multiplier neutral.
    Costs are tested as rules of their own: otherwise a dearer gem in a build short
    of mana looks like a drawback of whatever its text says."""
    data = lab.data("supports_1.0.1.json")
    plain = next(s for s in data["supports"] if s["name"] == "Brutality II")
    for i, name in enumerate(PLACEBOS):
        data["supports"].append(
            {
                **plain,
                **NO_COST,
                "name": name,
                "slug": name.replace(" ", "_"),
                "gem_families": [name],
                "metadata_id": f"Placebo{i}",
                "all_metadata_ids": [f"Placebo{i}"],
                "constant_stats": [],
                "ggpk_stats": [],
                "explicits": [],
                "require_skill_types": [],
                "exclude_skill_types": [],
                "add_skill_types": [],
                "support_req_str": 0,
                "support_req_dex": 0,
                "support_req_int": 0,
            }
        )
    costs = {s["name"]: s["cost_multiplier_pct"] for s in data["supports"]}
    for s in data["supports"]:
        s["cost_multiplier_pct"] = 100
    return data, costs


def supports(lab, hosts):
    data, costs = support_data(lab)
    raw = json.dumps(data)
    gems = [
        s
        for s in data["supports"]
        if s["obtainable_in_101"]
        and s["name"] not in PLACEBOS
        and lab.wanted(s["name"])
    ]
    fits = collections.defaultdict(list)
    for k in lab.skills.values():
        for s in k["supports"]:
            fits[s].append(k["name"])
    worn = {s["name"] for st in lab.states.values() for s in st["skills"]}
    cases, tests = {}, collections.defaultdict(list)

    def add(name, base, arena, patch, links):
        """Compare `name` with a placebo as the last of `links` + 1 supports."""
        ref = f"{arena}|{'+'.join(links)}"
        if ref not in cases:
            cases[ref] = {
                "key": ref,
                "base": base,
                "patch": patch(links + PLACEBOS[2:]),
            }
        case = {
            "key": f"{ref}>{name}",
            "base": base,
            "ref": ref,
            "patch": patch(links + [name]),
        }
        cases[case["key"]] = case
        tests[name].append(case)

    for g in gems:
        name = g["name"]
        order = sorted(fits[name], key=lambda n: (n not in worn, n))
        # Every skill once, then the remaining states, up to a fixed number.
        seen, first, later = set(), [], []
        for n in order:
            for h in hosts[n]:
                (later if (n, h[2]) in seen else first).append((h, n))
                seen.add((n, h[2]))
        for h, n in (first + later)[:48]:
            for extra in (0, 1, 2) if g["is_lineage"] else (0,):

                def patch(sup, h=h, n=n):
                    p = host_patch(lab, lab.states[h[1]], n, h[2], sup)
                    return {**p, "items": h[3]} if h[3] else p

                add(name, h[1], h[0], patch, PLACEBOS[:extra])
    # Real links: swap the last support of each worn skill.
    for base, st in lab.states.items():
        for i, sk in enumerate(st["skills"]):
            if not sk["supports"] or sk["name"] not in lab.skills:
                continue

            def patch(sup, st=st, i=i):
                sks = clone(st["skills"])
                sks[i]["supports"] = sup
                return {"skills": sks}

            for name in lab.skills[sk["name"]]["supports"]:
                if name not in sk["supports"][:-1] and lab.wanted(name):
                    add(name, base, f"{base}|{sk['name']}", patch, sk["supports"][:-1])
    top = os.path.join(lab.work, "placebo")
    shutil.rmtree(top, ignore_errors=True)
    root = altered_root(
        lab.work, "placebo", {f"{DB}/supports_1.0.1.json": raw}, lab.root
    )
    res = lab.eval(list(cases.values()), root)

    def legal(name, r):
        return "d" in r and not any(
            name in e and ("nvalid supports" in e or "exceeds max" in e)
            for e in r["new_errors"]
        )

    # Some rules need a partner, such as more damage to Bleeding enemies. Retry each gem
    # that stayed silent next to every other usable support, on the skills builds use.
    # Unobtainable gems serve too: plain Bleed and Poison chance exist only on those.
    retired = [
        s["name"]
        for s in data["supports"]
        if not s["obtainable_in_101"] and s["constant_stats"]
    ]
    pairs = {}
    for g in gems:
        name = g["name"]
        if any(
            changes(res[c["key"]]) for c in tests[name] if legal(name, res[c["key"]])
        ):
            continue
        mine = [n for n in sorted(fits[name]) if n in worn] or sorted(fits[name])
        mine = [(n, h) for n in mine for h in hosts[n] if h[2] == "main"][
            :: max(1, len(mine) // 3)
        ][:4]
        for n, h in mine:
            for mate in lab.skills[n]["supports"] + retired:
                if mate == name or (
                    mate not in retired and f"support:{mate}" not in lab.modelled
                ):
                    continue
                p = lambda sup: (lambda q: {**q, "items": h[3]} if h[3] else q)(
                    host_patch(lab, lab.states[h[1]], n, h[2], sup)
                )
                ref = f"{h[0]}|{mate}"
                pairs[ref] = {"key": ref, "base": h[1], "patch": p([mate, PLACEBOS[2]])}
                key = f"{ref}>{name}"
                pairs[key] = {
                    "key": key,
                    "base": h[1],
                    "ref": ref,
                    "patch": p([mate, name]),
                }
                tests[name].append(pairs[key])
    res.update(lab.eval(list(pairs.values()), root))
    # Keep a partner test only where it made the gem act.
    for name in tests:
        tests[name] = [
            c for c in tests[name] if c["key"] not in pairs or changes(res[c["key"]])
        ]
    used = {
        x
        for name in tests
        for c in tests[name]
        if c["key"] in pairs
        for x in (name, c["key"].split("|")[-1].split(">")[0])
    }

    # Each statistic on its own: delete it from the data, keep the gem linked.
    # A gem that no test state uses only acts in its own cases. One altered folder
    # can therefore drop one statistic from each of these at once.
    index = {s["name"]: i for i, s in enumerate(data["supports"])}
    shared = {
        x for st in lab.states.values() for s in st["skills"] for x in s["supports"]
    } | used
    parts, batches, nth = (
        collections.defaultdict(list),
        collections.defaultdict(lambda: ([], [])),
        collections.Counter(),
    )

    def edited(edits):
        def make():
            d = json.loads(raw)
            for name, change in edits:
                change(d["supports"][index[name]])
            return {f"{DB}/supports_1.0.1.json": json.dumps(d)}

        return make

    for g in gems:
        name = g["name"]
        tests[name] = ok = [c for c in tests[name] if legal(name, res[c["key"]])]
        if not ok:
            continue

        # Contexts where the gem matters most first, each on another skill, then any other.
        def weight(c):
            r = res[c["key"]]
            return -max(
                [abs(x) for x in core(r["d"]).values()] + [1e-9 * len(changes(r))]
            )

        seen, pick = set(), []
        for c in sorted(ok, key=weight):
            host = c["key"].split("|")[1]
            if host not in seen:
                seen.add(host)
                pick.append(c)
        # A drawback shows where the whole gem helps least.
        net = lambda c: sum(core(res[c["key"]]["d"]).values())
        # Asked about a few gems only, try every skill they fit.
        if lab.names is None:
            pick = pick[:9] + sorted(pick[9:], key=net)[:5]

        def part(label, tag, change, name=name, pick=pick):
            nth[name] += 1
            edits, todo = batches[(name, tag) if name in shared else nth[name]]
            edits.append((name, change))
            todo.extend(
                {
                    "key": f"{name}#{tag}#{c['key']}",
                    "base": c["base"],
                    "patch": c["patch"],
                }
                for c in pick
            )
            parts[name].append(
                (label, [(c["key"], f"{name}#{tag}#{c['key']}") for c in pick])
            )

        for i, (stat, val) in enumerate(g["constant_stats"]):
            part(
                f"{stat} = {val:g}", f"c{i}", lambda d, i=i: d["constant_stats"].pop(i)
            )
        for i, stat in enumerate(g["ggpk_stats"]):
            part(stat, f"g{i}", lambda d, i=i: d["ggpk_stats"].pop(i))
        if costs[name] not in (None, 100):
            part(
                f"cost multiplier {costs[name]}%",
                "cost",
                lambda d, name=name: d.update(cost_multiplier_pct=costs[name]),
            )
        for field in (
            "reservation_multiplier_pct",
            "reservation_spirit",
            "additional_reservation_spirit",
            "cooldown_s",
        ):
            if g[field] not in (None, 0, 100):
                part(
                    f"{field} {g[field]}",
                    field,
                    lambda d, field=field: d.update({field: NO_COST[field]}),
                )
        part(
            "",
            "empty",
            lambda d: d.update(NO_COST, constant_stats=[], ggpk_stats=[], explicits=[]),
        )
    alt = lab.eval_altered(
        [(f"s{i}", edited(e), todo) for i, (e, todo) in enumerate(batches.values())],
        root,
    )
    if not lab.keep:
        shutil.rmtree(top)

    for g in gems:
        name = g["name"]
        text = " / ".join(g["explicits"])
        extra = {
            "says": text,
            "hosts": len(fits[name]),
            "worn": sum(h in worn for h in fits[name]),
            "usable": f"support:{name}" in lab.modelled,
        }
        if not fits[name]:
            lab.add(
                "support",
                name,
                "whole gem",
                "no_context",
                why="no compatible skill in the evaluator",
                **extra,
            )
            continue
        # Several lines: only judge the direction when they agree.
        says = {intent(x) for x in g["explicits"]}
        whole = judge(
            lab,
            "support",
            name,
            "whole gem",
            [(c["key"], res[c["key"]]) for c in tests[name]],
            text=text,
            want=says.pop() if len(says) == 1 else 0,
            **extra,
        )
        # Does the gem still act once its statistics are gone? Then code keyed by its name does it.
        by_name = False
        for label, keys in parts[name]:
            if label:
                continue
            for k, key in keys:
                gone = alt[key].get("d", {})
                for m, (a, b) in changes(res[k]).items():
                    if abs(gone.get(m, (b, b))[1] - a) > 1e-6 * (1 + abs(a)):
                        by_name = True
        for label, keys in parts[name]:
            if not label:
                continue
            tested = [(k, alt[key]) for k, key in keys]
            is_cost = label.startswith("cost multiplier")
            if by_name and not any(changes(r) for _, r in tested) and not is_cost:
                lab.add(
                    "support stat",
                    name,
                    label,
                    "by_name",
                    why="code keyed by the gem's name acts, so this statistic cannot be separated",
                    contexts=len(tested),
                    **extra,
                )
            else:
                source = (
                    "support cost"
                    if is_cost
                    or not re.search("_", label.split(" ")[0])
                    or label.split(" ")[0] in NO_COST
                    else "support stat"
                )
                judge(
                    lab,
                    source,
                    name,
                    label,
                    tested,
                    text=label if source == "support cost" else stat_words(label),
                    removed=not is_cost,
                    **extra,
                )


def stat_words(stat):
    """A statistic id as a sentence `intent` and `groups` understand."""
    name, _, val = stat.partition(" = ")
    neg = val.startswith("-")
    t = name.replace("_", " ").replace("+%", "increased").replace("%", "")
    if neg:
        t = t.replace("increased", "reduced") if "increased" in t else "-1 " + t
    return t


# --- active gems, Spirit gems and auras ---------------------------------------

NUMBER = re.compile(r"\((\d[\d.]*)\s*—\s*(\d[\d.]*)\s*\)|\d+(?:\.\d+)?")


def card_numbers(text):
    """[(start, end, sentence, is quality)] for every number in a card's rules."""
    a, b = text.find("\nLevel:"), text.find("Skills can be managed")
    if a < 0 or b < a:
        return []
    a = text.index("\n", a + 1)
    need = text.find("Requires:", a, b)
    quality = text.find("Additional Effects From Quality:", a, b)
    rest = quality + text[quality:b].find("\n\n") if quality >= 0 else b
    flat = lambda s: re.sub(r"\s+", " ", s)
    out = []
    for m in NUMBER.finditer(text, a, b):
        line = text[text.rfind("\n", 0, m.start()) + 1 : m.end()]
        around = (
            flat(text[max(a, m.start() - 70) : m.start()]),
            flat(text[m.end() : min(b, m.end() + 60)]),
        )
        if (
            need >= 0
            and need <= m.start() < need + 90
            and re.search(
                r"(Level|,)\s*\(?$|Requires:\s*$|Level \(?$",
                around[0] + " " * line.startswith("("),
            )
            is not None
        ):
            continue  # level and attribute requirements
        if re.match(r"\s*(Str|Dex|Int)\b", around[1]):
            continue
        out.append(
            (
                m.start(),
                m.end(),
                f"…{around[0][-60:]}«{flat(m.group(0))}»{around[1][:50]}",
                0 <= quality < m.start() <= rest
                or quality >= 0
                and m.start() > quality,
            )
        )
    return out


def enlarge(token):
    def up(x):
        v = float(x) * 1.5
        return f"{v:g}" if "." in x else str(int(v) + 1)

    return re.sub(r"\d+(?:\.\d+)?", lambda m: up(m.group(0)), token)


def literal_near(lab, name, token, sources):
    """Places where code that names the gem also contains this number. A hint that a
    value is written in code instead of read from the data, not proof that it is used."""
    vals = set()
    for x in re.findall(r"\d+(?:\.\d+)?", token):
        v = float(x)
        vals |= {v, v / 100, 1 + v / 100, 1 - v / 100}
    vals -= {0.0, 1.0}
    for path, lines in sources:
        for i, line in enumerate(lines):
            if f'"{name}"' in line or f'"{name.lower()}"' in line:
                for j in range(i, min(len(lines), i + 25)):
                    for n in re.findall(
                        r"(?<![\w.])\d+(?:\.\d+)?", lines[j].split("//")[0]
                    ):
                        if any(abs(float(n) - v) < 1e-9 for v in vals):
                            return f"{path}:{j + 1}"
    return ""


def simulator_source():
    top = os.path.join(os.path.dirname(HERE))
    out = []
    for d in (
        "poe_gems",
        "poe_sim",
        "poe_sim_hit",
        "poe_sim_stats",
        "poe_sim_timeline",
        "poe_sim_defense",
        "combat_sim",
        "poe_catalog",
    ):
        for f in sorted(os.listdir(os.path.join(top, d))):
            if f.endswith(".blood") and "_tests" not in f:
                with open(os.path.join(top, d, f)) as fh:
                    out.append((f"{d}/{f}", fh.read().split("\n")))
    return out


def cards(lab, hosts):
    """Whole persistent gems, gem quality, and every number on a gem's card."""
    source = simulator_source()
    worn = {s["name"] for st in lab.states.values() for s in st["skills"]}
    cases, plan = [], []
    for name, info in lab.skills.items():
        if not hosts[name]:
            lab.add(
                "skill gem",
                name,
                "whole gem",
                "no_context",
                why="cannot be used in any test state",
            )
            continue
        picked = [h for r in ("main", "extra") for h in hosts[name] if h[2] == r][
            :3
        ] + [h for h in hosts[name] if h[2] == "extra"][:3]
        picked = list({h[0]: h for h in picked}.values())
        whole, quality = [], []

        def arena(h, lv, q):
            p = host_patch(lab, lab.states[h[1]], name, h[2], (), q, lv)
            return merged(p, h[3]) if h[3] else p

        for h in picked:
            ref = f"{h[0]}"
            cases.append({"key": ref, "base": h[1], "patch": arena(h, 20, 0)})
            cases.append(
                {"key": ref + "+q", "base": h[1], "ref": ref, "patch": arena(h, 20, 20)}
            )
            quality.append(ref + "+q")
            if h[2] == "extra" and not any(x[2] == "main" for x in hosts[name]):
                off = ref + "-off"
                rest = [s for s in lab.states[h[1]]["skills"] if s["name"] != name]
                cases.append({"key": off, "base": h[1], "patch": {"skills": rest}})
                cases.append(
                    {
                        "key": ref + "+on",
                        "base": h[1],
                        "ref": off,
                        "patch": arena(h, 20, 0),
                    }
                )
                whole.append(ref + "+on")
        plan.append((name, info, picked, whole, quality))
    res = lab.eval(cases)

    # Numbers: make one 1.5 times as large in the card and load it again. The skill bar
    # holds only this gem and, if it is no main skill, the state's main skills. So one
    # altered folder can change one number on every other gem's card.
    mains = {
        s["name"]
        for st in lab.states.values()
        for s in st["skills"]
        if s["role"] in PRIMARY
    }

    def small(h, name, q):
        p = host_patch(lab, lab.states[h[1]], name, h[2], (), q, 20)
        p["skills"] = [
            s for s in p["skills"] if s["name"] == name or s["role"] in PRIMARY
        ]
        return merged(p, h[3]) if h[3] else p

    batches = collections.defaultdict(lambda: ({}, []))
    numbers = {}
    for name, info, picked, _, _ in plan:
        path, text = lab.card(name)
        numbers[name] = []
        for i, (a, b, words, q) in enumerate(card_numbers(text)):
            files, todo = batches[(name, i) if name in mains else i]
            files[path] = text[:a] + enlarge(text[a:b]) + text[b:]
            keys = []
            for h in picked[:4]:
                key = f"{name}#{i}#{h[0]}"
                todo.append(
                    {"key": key, "base": h[1], "patch": small(h, name, 20 if q else 0)}
                )
                keys.append((h[0], key))
            numbers[name].append((words, q, text[a:b], keys))
    alt = lab.eval_altered(
        [(f"k{i}", f, t) for i, (f, t) in enumerate(batches.values())]
    )

    for name, info, picked, whole, quality in plan:
        kind = "Spirit gem" if info["spirit"] else "skill gem"
        more = {"worn": int(name in worn), "usable": info["obtainable"]}
        text = lab.card(name)[1]
        about = re.sub(
            r"\s+",
            " ",
            text[text.find("\nRequires:") : text.find("Skills can be managed")],
        )[-700:]
        if whole:
            judge(
                lab,
                kind,
                name,
                "whole gem",
                [(k, res[k]) for k in whole],
                text=about,
                want=0,
                ignore=r"^reserved\d$",  # its price, not its effect
                says=about[:300],
                **more,
            )
        q = text.find("Additional Effects From Quality:")
        if q >= 0:
            words = re.sub(
                r"\s+", " ", text[q + 32 : text.find("Skills can be managed", q)]
            ).strip()[:260]
            judge(
                lab,
                kind + " quality",
                name,
                "20% quality",
                [(k, res[k]) for k in quality],
                text=words,
                want=0,
                says=words,
                **more,
            )
        elif text:
            lab.add(
                kind + " quality",
                name,
                "20% quality",
                "no_context",
                why="card lists no quality effect",
                **more,
            )
        for words, is_q, token, keys in numbers[name]:
            tested = [(k, alt[key]) for k, key in keys]
            src = f"{kind} {'quality ' if is_q else ''}value"
            if any(changes(r) for _, r in tested):
                lab.add(src, name, words, "effect", contexts=len(tested), **more)
            else:
                near = literal_near(lab, name, token, source)
                lab.add(
                    src,
                    name,
                    words,
                    "fixed_in_code" if near else "not_read",
                    why=near,
                    contexts=len(tested),
                    **more,
                )
