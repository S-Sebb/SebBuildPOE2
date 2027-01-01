"""The evaluator, the contexts rules are tested in, and how a change is judged."""

import collections
import concurrent.futures
import os
import re
import shutil

from common import (
    DB,
    PRIMARY,
    REPO,
    UNMEASURED,
    altered_root,
    blank,
    changes,
    core,
    groups,
    intent,
    load_results,
    metric_group,
    read_json,
    skill,
)

ROOTS_AT_ONCE = 240  # altered data folders kept on disk at a time


class Lab:
    """The evaluator, the game data and the build states rules are tested in."""

    def __init__(self, runner, builds, root=REPO):
        self.run, self.root, self.work = runner, root, runner.work
        # Altered data folders left by an interrupted or `--questions` run.
        for e in os.listdir(self.work):
            if re.fullmatch(r"roots\d+|bare\d+|placebo", e):
                shutil.rmtree(os.path.join(self.work, e))
        cat = runner.catalog()
        self.skills = {x["name"]: x for x in cat if x["kind"] == "skill"}
        self.bases = {x["name"]: x for x in cat if x["kind"] == "base"}
        self.affixes = [x for x in cat if x["kind"] == "affix"]
        self.modelled = {n for x in cat if x["kind"] == "modelled" for n in x["names"]}
        self.trees = {
            x["class"]: {str(n) for n in x["nodes"]} for x in cat if x["kind"] == "tree"
        }
        self.states, self.defs, self.classes = {}, [], {}
        for path, stages in builds:
            build, all_states = load_results(path)
            tag = f"{build}{len(self.states)}"
            for n, st in all_states.items():
                if stages and n not in stages:
                    continue
                key = f"{tag}-{n}"
                self.states[key] = st
                self.classes[key] = (
                    "Monk" if st["ascendancy_id"].startswith("Monk") else "Duelist"
                )
                self.defs.append(
                    {"key": key, "build_id": build, "stage": n, "state": st}
                )
        self.rows = []
        self.names = None  # only these supports, uniques and augments
        self.origin = {}  # key: (case, data folder it was compared with)
        self.keep = False  # keep altered data folders, for second_opinion.py
        self.words = {}
        self.altered = 0
        self.armed = collections.defaultdict(list)

    def wanted(self, name):
        return self.names is None or name in self.names

    def card(self, name):
        """(path, text) of a skill's poe2db card, or ("", "")."""
        stem = re.sub(r"[^A-Za-z0-9 -]", "", name).replace(" ", "_")
        rel = f"{DB}/{stem}.txt"
        if not os.path.exists(os.path.join(self.root, rel)):
            return "", ""
        with open(os.path.join(self.root, rel)) as f:
            return rel, f.read()

    def data(self, name):
        return read_json(self.root, DB, name)

    def eval(self, cases, root=None):
        for c in self.defs + cases:
            self.origin[c["key"]] = (c, root)
        return self.run.run(self.defs + cases, root)

    def eval_altered(self, jobs, root=None):
        """jobs: [(name, {file: text} or function returning it, [case])] -> {key: result}"""
        out = {}
        self.altered += 1
        top = os.path.join(self.work, f"roots{self.altered}")
        for i in range(0, len(jobs), ROOTS_AT_ONCE):
            part = jobs[i : i + ROOTS_AT_ONCE]
            if not self.keep:
                shutil.rmtree(top, ignore_errors=True)

            def make(j):
                files = j[1]() if callable(j[1]) else j[1]
                return altered_root(top, j[0], files, self.root)

            with concurrent.futures.ThreadPoolExecutor(8) as ex:
                paths = list(ex.map(make, part))
            cases = [{**c, "root": p} for p, j in zip(paths, part) for c in j[2]]
            out.update(self.eval(cases, root))
        if not self.keep:
            shutil.rmtree(top, ignore_errors=True)
        return out

    def eval_bare(self, cases, files):
        """Evaluate with one altered data folder as the only data."""
        self.altered += 1
        root = altered_root(self.work, f"bare{self.altered}", files, self.root)
        out = self.eval(cases, root)
        if not self.keep:
            shutil.rmtree(root)
        return out

    def state(self, key):
        """(build, data folder, full state) of an evaluated case."""
        c, root = self.origin[key]
        if "state" in c:
            return c["build_id"], root or self.root, c["state"]
        build, _, st = self.state(c["base"])
        p = c.get("patch", {})
        st = {**st, **{k: v for k, v in p.items() if k != "items"}}
        items = {**st["items"], **p.get("items", {})}
        st["items"] = {k: v for k, v in items.items() if v}
        return build, c.get("root") or root or self.root, st

    def questions(self, results):
        """For rules with these results: the same comparisons, as full states."""
        out = []
        for r in self.rows:
            pairs = []
            for key in r.get("keys", []) if r["result"] in results else []:
                c, root = self.origin[key]
                build, folder, st = self.state(key)
                if "ref" in c:
                    _, before, old = self.state(c["ref"])
                else:
                    before, old = root or self.root, st
                pairs.append(
                    {"build": build, "without": [before, old], "with": [folder, st]}
                )
            if pairs:
                out.append(
                    {
                        "source": r["source"],
                        "owner": r["owner"],
                        "rule": r["rule"],
                        "pairs": pairs,
                    }
                )
        return out

    def add(self, source, owner, rule, result, **more):
        self.rows.append(
            {"source": source, "owner": owner, "rule": rule, "result": result, **more}
        )


# --- results ------------------------------------------------------------------


def judge(
    lab,
    source,
    owner,
    rule,
    tests,
    text=None,
    removed=False,
    missing="",
    want=None,
    ignore=None,
    **more,
):
    """One row from [(context, result)] of adding (or removing) exactly this rule."""
    text = rule if text is None else text
    tests = [(c, r) for c, r in tests if "d" in r]
    if not tests:
        lab.add(
            source, owner, rule, "no_context", why=missing or "no legal context", **more
        )
        return "no_context"
    moved = []
    for c, r in tests:
        d = {m: (v[::-1] if removed else v) for m, v in changes(r).items()}
        if ignore:
            d = {m: v for m, v in d.items() if not re.search(ignore, m)}
        if d:
            moved.append((c, d))
    info = {"contexts": len(tests), "moved": len(moved), **more}
    info["keys"] = [r["key"] for _, r in tests[:3]]
    stored = collections.Counter(
        k.split(":", 1)[1] for _, r in tests for k in r.get("stored", {})
    )
    info["stored"] = " ".join(k for k, _ in stored.most_common(4))
    if not moved:
        why = missing or (
            "only price, requirements or legality changed"
            if any(r["d"] or r["new_errors"] or r["old_errors"] for _, r in tests)
            else ""
        )
        hit = UNMEASURED.search(text)
        info["topic"] = hit.group(0).strip().lower() if hit else ""
        result = "no_context" if missing else "no_effect"
        lab.add(source, owner, rule, result, why=why, **info)
        return result
    # The context with the largest change in a result players see.
    best = max(
        moved,
        key=lambda cd: (
            max((abs(x) for x in core(cd[1]).values()), default=0),
            len(cd[1]),
        ),
    )
    cores = {
        m: [core(d)[m] for _, d in moved if m in core(d)]
        for m in ("boss_dps", "clear_dps", "exp_dps", "ehp1", "ehp2")
    }
    info["best"] = best[0]
    info["change"] = " ".join(f"{m}{x:+.1%}" for m, x in core(best[1]).items())
    info["size"] = max((abs(x) for x in core(best[1]).values()), default=0)
    info["metrics"] = " ".join(
        sorted(
            {re.sub(r"^(boss|clear|exp|def\d|ws\d|ally\.\d)\.", "", m) for m in best[1]}
        )[:12]
    )
    want = intent(text) if want is None else want
    # Short fights are lumpy, so one context can move the wrong way by chance or
    # because a dearer skill runs out of mana. Never moving the right way is a fault.
    ups = [x for v in cores.values() for x in v if x > 0.005]
    downs = [x for v in cores.values() for x in v if x < -0.005]
    result = "effect"
    if want > 0 and downs and not ups or want < 0 and ups and not downs:
        result = "wrong_direction"
    about = groups(text)
    if result == "effect" and len(about) == 1:
        touched = {metric_group(m) for _, d in moved for m in d} - {"other"}
        # Life, mana and defences legitimately feed damage in some builds, so a
        # defence rule is suspicious only when no defence moved at all.
        if (
            about == {"offence"}
            and "defence" in touched
            and "offence" not in touched
            or about == {"defence"}
            and touched == {"offence"}
        ):
            result = "unexpected_metric"
    stray = out_of_scope(lab, text, tests)
    if stray:
        result, missing = "out_of_scope", f"also acts with another weapon: {stray[0]}"
    lab.add(source, owner, rule, result, why=missing, **info)
    return result


# --- contexts for gems --------------------------------------------------------

WEAPONS = (
    "Daggers",
    "One Hand Swords",
    "Two Hand Swords",
    "Claws",
    "Quarterstaves",
    "Spears",
    "One Hand Axes",
    "Two Hand Axes",
    "One Hand Maces",
    "Two Hand Maces",
    "Flails",
    "Bows",
    "Crossbows",
    "Wands",
    "Staves",
    "Sceptres",
    "Talismans",
)
TWO_HANDED = re.compile(r"Two Hand|Quarterstaves|Bows|Staves|Talismans")


def weapon_patch(lab, cls, level):
    best = max(
        (b for b in lab.bases.values() if b["class"] == cls and b["level"] <= level),
        key=lambda b: b["level"],
        default=None,
    )
    if best is None:
        return None
    p = {"Weapon1": blank("Weapon1", best["name"]), "Weapon2": None, "Offhand2": None}
    p["Offhand1"] = None if TWO_HANDED.search(cls) else blank("Offhand1", best["name"])
    return p


def host_patch(lab, state, name, role, supports=(), q=0, lv=20):
    """The state's skills with `name` as the only main skill, or as one more skill."""
    info = lab.skills[name]
    rest = [s for s in state["skills"] if s["name"] != name]
    if role == "main":
        rest = [s for s in rest if s["role"] not in PRIMARY]
        return {
            "skills": [skill(name, supports, "both", lv=lv, q=q)] + rest,
            "primary_boss_skill": name,
            "primary_clear_skill": name,
        }
    kind = (
        "herald"
        if info["herald"]
        else "banner"
        if info["banner"]
        else "spirit"
        if info["spirit"]
        else "utility"
    )
    return {"skills": rest + [skill(name, supports, kind, lv=lv, q=q)]}


def find_hosts(lab):
    """{skill: [(context key, base key, role, item patch, boss DPS)]}, each with a
    weapon the skill can use. Also fills `lab.armed` {weapon class: [the same]}."""
    cases, plan = [], {}
    for base, st in lab.states.items():
        level = 60 if int(base.rsplit("-", 1)[1]) < 7 else 78
        for name in lab.skills:
            for role in ("main", "extra"):
                for cls in ("",) + WEAPONS:
                    items = weapon_patch(lab, cls, level) if cls else {}
                    if items is None or (cls and role == "extra"):
                        continue
                    key = f"{base}|{name}|{role}|{cls}"
                    patch = host_patch(lab, st, name, role)
                    if items:
                        patch["items"] = items
                    plan[key] = (base, name, role, items)
                    cases.append({"key": key, "base": base, "patch": patch})
    res = lab.eval(cases)
    hosts = collections.defaultdict(list)
    for base in lab.states:
        for name in lab.skills:
            for role in ("main", "extra"):
                good = []
                for cls in ("",) + WEAPONS:
                    key = f"{base}|{name}|{role}|{cls}"
                    r = res.get(key)
                    if not r or any(
                        f"skill {name} incompatible" in e
                        or f"Primary skill {name} cannot" in e
                        for e in r["errors"]
                    ):
                        continue
                    if role == "main" and r["m"]["boss_dps"] + r["m"]["clear_dps"] <= 0:
                        continue
                    good.append(
                        (key, *plan[key][:1], role, plan[key][3], r["m"]["boss_dps"])
                    )
                for g in good:
                    lab.armed[g[0].rsplit("|", 1)[1]].append((*g, name))
                # The worn weapon, and otherwise the two classes that suit the skill best.
                worn = [g for g in good if g[0].endswith("|")]
                hosts[name] += worn or sorted(good, key=lambda g: -g[4])[:2]
    return hosts


# --- contexts for everything else ---------------------------------------------

WIELD = {
    r"\bcrossbow": ["Crossbows"],
    r"\bbows?\b|arrow|quiver": ["Bows"],
    r"\bmace": ["One Hand Maces", "Two Hand Maces"],
    r"quarterstaff|quarterstaves": ["Quarterstaves"],
    r"\bspear": ["Spears"],
    r"\b(staff|staves)\b": ["Staves"],
    r"\bwand": ["Wands"],
    r"sceptre": ["Sceptres"],
    r"\bflail": ["Flails"],
    r"\baxe": ["One Hand Axes", "Two Hand Axes"],
    r"\bsword": ["One Hand Swords", "Two Hand Swords"],
    r"\bdagger": ["Daggers"],
    r"\bclaw": ["Claws"],
    r"talisman|shapeshift": ["Talismans"],
    r"two.hand": ["Two Hand Swords", "Two Hand Maces"],
    r"one.hand": ["One Hand Swords", "Daggers"],
    r"dual wield": ["Daggers", "One Hand Swords"],
}
NOUNS = (
    "minion",
    "companion",
    "totem",
    "ballista",
    "grenade",
    "trap",
    "hazard",
    "warcr",
    "offering",
    "meta gem",
    "mark",
    "curse",
    "herald",
    "banner",
    "remnant",
    "channel",
    "plant",
    "command",
    "invocation",
    "parr",
    "wall",
    "corpse",
    "spell",
    "projectile",
    "slam",
    "strike",
    "combo",
    "persistent",
    "shade",
    "infusion",
    "ready stance",
    "detonat",
    "reload",
)
STATES = {
    r"shocked": "shock",
    r"frozen|freez": "freeze",
    r"ignited": "ignite",
    r"bleeding": "bleed",
    r"blinded": "blind",
}


def skill_words(lab, name):
    if name not in lab.words:
        t = lab.card(name)[1]
        i, j = t.find("\nLevel:"), t.find("Skills can be managed")
        lab.words[name] = (
            t[max(0, i - 400) : j if j > i else i + 1500] if i >= 0 else name
        ).lower()
    return lab.words[name]


def contexts(lab, text):
    """([(key, base, patch)], what the text needs that no context has)."""
    low = text.lower()
    out = [(k, k, {}) for k in lab.states]
    missing = []
    for rx, classes in WIELD.items():
        if re.search(rx, low):
            found = [
                max(lab.armed[c], key=lambda g: g[4])
                for c in classes
                if lab.armed.get(c)
            ]
            out += [
                (
                    g[0],
                    g[1],
                    {**host_patch(lab, lab.states[g[1]], g[5], g[2]), "items": g[3]},
                )
                for g in found
            ]
            if not found:
                missing.append(rx)
    for noun in NOUNS:
        if noun not in low:
            continue
        have = [n for n in lab.skills if noun in skill_words(lab, n) and lab.hosts[n]]
        if not have:
            missing.append(noun)
        for n in have[:3]:
            g = lab.hosts[n][0]
            p = host_patch(lab, lab.states[g[1]], n, g[2])
            out.append((g[0], g[1], {**p, "items": g[3]} if g[3] else p))
    return list({c[0]: c for c in out}.values()), ", ".join(missing)


def out_of_scope(lab, text, tests):
    """Contexts whose weapon the text excludes, although the rule acted there."""
    m = re.search(
        r"\b(?:with|while wielding|while holding) (?:an? |your )?(\w[\w -]{2,24}?)(?: attacks| skills| weapons)?(?:$|[,.]| and | or )",
        text.lower(),
    )
    if not m or " or " in text.lower():
        return []
    want = {
        c
        for rx, cs in WIELD.items()
        if re.search(rx, m.group(1))
        and rx not in (r"one.hand", r"two.hand", r"dual wield")
        for c in cs
    }
    if not want:
        return []
    return [
        c
        for c, r in tests
        if c in lab.states and changes(r) and not want & worn_classes(lab, c)
    ]


def worn_classes(lab, state):
    return {
        lab.bases[i["base_name"]]["class"]
        for s, i in lab.states[state]["items"].items()
        if i and i["base_name"] in lab.bases and s.startswith(("Weapon", "Offhand"))
    }


def unmet(text, refs):
    """Conditions in the text that held in none of the reference fights."""
    low, out = text.lower(), []
    for rx, metric in STATES.items():
        if re.search(rx, low) and not any(
            r["m"].get(f"{f}.{metric}", 0) > 0
            for r in refs
            for f in ("boss", "clear", "exp")
        ):
            out.append(metric)
    if "low life" in low and not any(
        r["m"].get(f"{f}.min_life_pct", 100) <= 35
        for r in refs
        for f in ("boss", "clear", "exp")
    ):
        out.append("low life")
    res = [
        k
        for k in ("fire", "cold", "light", "chaos")
        if re.search(rf"\+.*{k}.*resistance|\+.*all.*resistance", low)
    ]
    if res and all(
        r["m"].get(f"ws{w}.{k}_res", 0) >= 75 for r in refs for w in (1, 2) for k in res
    ):
        out.append("a resistance below its cap")
    return ", ".join(out)


def merged(patch, items):
    return {**patch, "items": {**patch.get("items", {}), **items}}
