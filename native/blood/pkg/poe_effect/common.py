"""Shared by effect.py and winner.py: build loading, running poe_effect, judging changes."""

import copy
import json
import os
import re
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
DB = "data/poe2db_1.0"

# The results a player sees. Everything else explains them.
CORE = ("boss_dps", "clear_dps", "exp_dps", "ehp1", "ehp2")
HIGHER_IS_WORSE = re.compile(r"reserved|\.oom$|\.req_|duration_s|pack_s")
# Not results of a rule: item price and attribute requirements.
IGNORE = re.compile(r"^(cost|fun)$|\.req_")


def read_json(*path):
    with open(os.path.join(*path)) as f:
        return json.load(f)


def load_results(path):
    d = read_json(path)
    return d["build_id"], {int(k): s["state"] for k, s in d["stages"].items()}


class Runner:
    """Runs the evaluator on batches of cases, on at most `threads` threads."""

    def __init__(self, exe, work, threads=12, root=REPO):
        self.exe, self.work, self.root = exe, work, root
        os.makedirs(work, exist_ok=True)
        self.env = {**os.environ, "BLOOD_THREADS": str(threads)}
        self.evaluated = 0

    def _call(self, cases, out, root=None):
        p = subprocess.run(
            [self.exe, root or self.root, cases, out],
            stderr=subprocess.PIPE,
            text=True,
            env=self.env,
        )
        if p.returncode:
            raise SystemExit(p.stderr.strip() or f"poe_effect failed: {p.returncode}")

    def catalog(self):
        out = os.path.join(self.work, "catalog.jsonl")
        self._call("list", out)
        with open(out) as f:
            return [json.loads(x) for x in f]

    def run(self, cases, root=None):
        """{key: result}. Results keep only what changed for cases with ref or root."""
        d = tempfile.mkdtemp(dir=self.work)
        try:
            src, out = os.path.join(d, "in"), os.path.join(d, "out")
            with open(src, "w") as f:
                f.writelines(json.dumps(c, separators=(",", ":")) + "\n" for c in cases)
            self._call(src, out, root)
            self.evaluated += len(cases)
            res = {}
            with open(out) as f:
                for x in f:
                    r = json.loads(x)
                    res[r["key"]] = r
            return res
        finally:
            shutil.rmtree(d)


def altered_root(parent, name, files, root=REPO):
    """A data folder equal to `root` except for `files` {relative path: new text}."""
    top = os.path.join(parent, name)
    db = os.path.join(top, DB)
    os.makedirs(db)
    os.makedirs(os.path.join(top, "data/reference"))
    for sub in (DB, "data/reference"):
        for e in os.scandir(os.path.join(root, sub)):
            if f"{sub}/{e.name}" not in files:
                os.symlink(e.path, os.path.join(top, sub, e.name))
    for rel, text in files.items():
        with open(os.path.join(top, rel), "w") as f:
            f.write(text)
    return top


def skill(name, supports=(), role="utility", sets=(1, 2), lv=20, q=0):
    return {
        "name": name,
        "supports": list(supports),
        "gem_lv": lv,
        "quality": q,
        "weapon_sets": list(sets),
        "role": role,
        "enabled": True,
    }


PRIMARY = ("boss", "clear", "both")


def blank(slot, base, rarity="Rare", **more):
    it = {
        "slot": slot,
        "rarity": rarity,
        "name": "Probe " + base,
        "base_name": base,
        "ilvl": 82,
        "quality": 20,
        "affixes": [],
    }
    if rarity == "Magic":
        it["name"], it["quality"] = base, 0
    it.update(more)
    return it


def changes(r):
    """Result metrics that moved, without price and requirements."""
    return {m: v for m, v in r.get("d", {}).items() if not IGNORE.search(m)}


def rel(v):
    a, b = v
    return (b - a) / max(abs(a), 1e-9) if a else (1.0 if b > 0 else -1.0)


def core(d):
    return {m: rel(d[m]) for m in CORE if m in d and abs(rel(d[m])) > 1e-6}


# --- what a line says it does -------------------------------------------------

GROUPS = {
    "offence": r"damage(?! taken)|critical|attack speed|cast speed|skill speed|penetrat|pierc|chain|fork|"
    r"projectile|accuracy|impale|ailment|bleed|poison|ignite|shock|freez|chill|wither|area of effect|"
    r"cooldown|level of|exposure|rage|frenzy|power charge|strike|aftershock|echo|hits? ",
    "defence": r"maximum life|armour|evasion|energy shield|resist|block|deflect|"
    r"damage taken|less damage|stun|guard|endurance|runic ward|avoid",
    # Sustain can show up anywhere: a build that stops running dry also hits more.
    "sustain": r"mana|leech|recover|recoup|regenerat|on kill|cost|flask",
}
# Results the evaluator has no number for. A rule about one cannot show an effect.
# Stands in for a deleted line. It has to be a real one: an unknown line counts as an
# unsupported drawback, and the simulator then refuses the whole item.
NOTHING = "10% increased Light Radius"
UNMEASURED = re.compile(
    r"light radius|knock|stun|thorns|presence|experience|pin(ned|s)? |daze|hinder|maim|"
    r"blind|slow|flammab|immobilis|taunt|curse duration|gold |invisible|size",
    re.IGNORECASE,
)
BAD_NOUN = re.compile(
    r"damage taken|\bcosts?\b(?! (efficiency|attack|thorns|converted))|reserv(?!ation efficiency)|requirement|"
    r"\bdelay|penalty|\bself\b|taken from|charges (per use|used)|used? per|(increased|reduced) cooldown(?! rec)|"
    r"against you|(effect|duration|magnitude|potency)\b[^/]* on you|armour break taken",
    re.IGNORECASE,
)
DRAWBACK = re.compile(
    r"\byou (have|deal|gain|regenerate) no\b|\bcannot\b|\bcan't\b|\blose\b|sacrifices? (%|\d|.*\b(life|mana)\b)|"
    r"\bmaximum life is 1\b|\bno (critical|spirit|life|mana|energy)|deal no",
    re.IGNORECASE,
)
# "Cannot be Frozen" protects, and a rule about enemies may cut either way.
SHIELDED = re.compile(
    r"enem|target|monster|minions? .*cannot|cannot be (\w+ )?(frozen|chilled|shocked|ignited|stunned|poisoned|cursed|knocked|"
    r"electrocuted|blinded|maimed|pinned|slowed|broken|critically|evaded|inflicted)|cannot inflict \w+ on you|cannot bypass|"
    r"no .*penalty|lose combo|cannot avoid",
    re.IGNORECASE,
)


def intent(text):
    """+1 a bonus, -1 a drawback, 0 unclear. Wording only."""
    t = text.lower()
    if DRAWBACK.search(t):
        return 0 if SHIELDED.search(t) else -1
    more = re.search(r"\b(more|increased|faster|additional|gain)\b|(^|\s)\+\(?\d", t)
    less = re.search(r"\b(less|reduced|slower|fewer)\b|(^|\s)[-−]\(?\d", t)
    if bool(more) == bool(less):
        return 0
    sign = 1 if more else -1
    if re.search(r"enem|monster|target|minion|while bleeding|pinned", t) and re.search(
        r"taken|duration|life", t
    ):
        return 0
    if re.search(r"enem|monster|target", t) and not re.search(r"damage|against", t):
        return 0
    return -sign if BAD_NOUN.search(t) else sign


def groups(text):
    return {g for g, rx in GROUPS.items() if re.search(rx, text, re.IGNORECASE)}


def metric_group(m):
    if re.match(r"(boss|clear|exp)(_dps|\.(avg_hit|hits_per_s|dps))$", m):
        return "offence"
    if re.match(
        r"ehp|def\d|ws\d\.(life|mana|es|armour|evasion|block|deflect|\w+_res)$", m
    ):
        return "defence"
    return "other"


def clone(x):
    return copy.deepcopy(x)
