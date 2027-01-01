#!/usr/bin/env python3
"""Compare one hit of a skill with PoB2, step by step, at the same moment of a fight.

  hits.py --exe POE_EFFECT --work DIR --xml BUILD_PACK.xml RESULTS_JSON STAGE SKILL...

PoB2 comes from the environment used by exports (SEBBUILD_POB2_SRC, SEBBUILD_LUAJIT,
LUA_CPATH, LD_LIBRARY_PATH). `--moment rage=30,frenzy=3` sets the state of the fight on
both sides. Uptime and rotation are left out: both sides see one hit at that moment.
"""

import argparse
import json
import os
import subprocess

from common import PRIMARY, REPO, Runner, load_results

TYPES = ("Physical", "Fire", "Cold", "Lightning", "Chaos")
# state of the fight -> PoB2 configuration inputs
MOMENTS = {
    "rage": lambda v: {"multiplierRage": v},
    "frenzy": lambda v: {"useFrenzyCharges": v > 0, "overrideFrenzyCharges": v},
    "surrounded": lambda v: {"conditionSurrounded": bool(v)},
    "armour_broken": lambda v: {"conditionEnemyArmourBroken": bool(v)},
    "intimidated": lambda v: {"conditionEnemyIntimidated": bool(v)},
    "bleeding": lambda v: {"conditionEnemyBleeding": bool(v)},
    "maimed": lambda v: {"conditionEnemyMaimed": bool(v)},
    "enemy_low_life": lambda v: {"conditionEnemyLowLife": bool(v)},
    "full_life": lambda v: {"conditionFullLife": bool(v)},
    "low_life": lambda v: {"conditionLowLife": bool(v)},
    "leeching": lambda v: {"conditionLeeching": bool(v)},
}


def as_main(state, name):
    """The state with one of its own skills as the boss skill."""
    skills = []
    for s in state["skills"]:
        if s["name"] == name:
            s = {**s, "role": "boss"}
        elif s["role"] in PRIMARY:
            s = {**s, "role": "utility"}
        skills.append(s)
    return {"skills": skills, "primary_boss_skill": name}


def product(rows):
    out = 1.0
    for r in rows:
        out *= 1 + r["value"] / 100
    return out


def total(rows):
    return sum(r["value"] for r in rows)


def steps(us, pob):
    """(step, ours, PoB2's)."""
    hand = pob["main"] or pob["output"]
    mods = pob["mods"]
    yield "gem level", us["level"], pob["level"]
    yield "quality", us["quality"], pob["quality"]
    for i, t in enumerate(TYPES):
        # Base damage before gains and conversion, which each side may fold in earlier.
        low, high = hand.get(f"{t}MinBase", 0), hand.get(f"{t}MaxBase", 0)
        yield f"base {t}", (us["base_min"][i] + us["base_max"][i]) / 2, (low + high) / 2
    for i, t in enumerate(TYPES):
        named = ("Damage", f"{t}Damage") + (
            ("ElementalDamage",) if i in (1, 2, 3) else ()
        )
        pick = lambda rows, named=named: [r for r in rows if r["name"] in named]
        if us["base_max"][i] or hand.get(f"{t}MaxBase") or us["pre"][i]:
            yield (
                f"increased {t}",
                100 * (us["inc_all"] + us["inc_type"][i]),
                total(pick(mods["incDamage"])),
            )
            yield (
                f"more {t}",
                us["more_all"] * us["more_type"][i],
                product(pick(mods["moreDamage"])),
            )
    # Atalui's Bloodletting: its share follows from the Life this use costs.
    paid = min(
        40, 100 * us["atalui_rate"] * ((us["life_cost"] - us["life_lost"]) // 20)
    )
    yield (
        "gained as extra",
        100 * (sum(us["gain_all"]) + sum(us["gain_from"])) + paid,
        total(mods["baseMulti"]),
    )
    for i, t in enumerate(TYPES):
        yield f"{t} before mitigation", us["pre"][i], hand.get(f"{t}StoredHitAvg", 0)
    yield "crit chance", 100 * us["crit_chance"], hand.get("CritChance")
    yield "crit multiplier", 1 + us["crit_bonus"], hand.get("CritMultiplier")
    yield "hit chance", 100 * us["hit_chance"], hand.get("HitChance")
    yield "crit effect", us["crit_mult"], hand.get("CritEffect")
    for i, t in enumerate(TYPES):
        yield (
            f"{t} dealt",
            us["post"][i],
            (
                hand.get(f"{t}HitAverage", 0) * (1 - hand.get("CritChance", 0) / 100)
                + hand.get(f"{t}CritAverage", 0) * hand.get("CritChance", 0) / 100
            ),
        )
    yield "average hit", us["average_hit"], hand.get("AverageHit")
    yield "uses per second", 1 / us["attack_time"], hand.get("Speed")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("results")
    ap.add_argument("stage", type=int)
    ap.add_argument("skills", nargs="+")
    ap.add_argument("--exe", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--xml", required=True)
    ap.add_argument("--moment", default="")
    ap.add_argument(
        "--config", default="{}", help="more PoB2 configuration inputs, as JSON"
    )
    ap.add_argument(
        "--set", type=int, default=1, help="which part of the skill PoB2 shows"
    )
    ap.add_argument(
        "--mods", action="store_true", help="list PoB2's modifiers and sources"
    )
    a = ap.parse_args()
    moment = {
        k: float(v) for k, _, v in (x.partition("=") for x in a.moment.split(",") if x)
    }
    config = json.loads(a.config)
    for k, v in moment.items():
        config.update(MOMENTS[k](v))
    numbers = ("rage", "frenzy")
    at = {k: v if k in numbers else bool(v) for k, v in moment.items()}
    build, states = load_results(a.results)
    state = states[a.stage]
    cases = [
        {
            "key": n,
            "build_id": build,
            "stage": a.stage,
            "state": {**state, **as_main(state, n)},
            "hit": at,
        }
        for n in a.skills
    ]
    ours = Runner(a.exe, a.work, 4).run(cases)
    src = os.environ["SEBBUILD_POB2_SRC"]
    out = os.path.abspath(os.path.join(a.work, f"pob{os.getpid()}.json"))
    lua = os.path.join(REPO, "native/blood/pkg/poe_pobdiff/hits.lua")
    p = subprocess.run(
        [
            os.environ["SEBBUILD_LUAJIT"],
            lua,
            os.path.abspath(a.xml),
            str(a.stage),
            out,
            json.dumps(config),
            *a.skills,
        ],
        cwd=src,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "LUA_PATH": f"{src}/../runtime/lua/?.lua;{src}/../runtime/lua/?/init.lua;{src}/?.lua;;",
        },
    )
    if p.returncode:
        raise SystemExit("\n".join(p.stderr.splitlines()[-8:]))
    with open(out) as f:
        pob = json.load(f)
    os.remove(out)
    for name in a.skills:
        parts = [r for r in pob if r["skill"] == name and r.get("statSet", 1) == a.set]
        print(f"\n{name}, stage {a.stage}, {a.moment or 'no conditions'}")
        if not parts or parts[0].get("missing") or "level" not in ours[name]:
            print("  not in this build on both sides")
            continue
        for step, us, them in steps(ours[name], parts[0]):
            them = them or 0
            if not us and not them:
                continue
            gap = us / them - 1 if them else float("inf")
            print(
                f"  {step:28} {us:14.4f} {them:14.4f} {gap:+8.1%}{'  <<<' if abs(gap) > 0.03 else ''}"
            )
        u = ours[name]
        print(
            f"  in the fight: {u['dps']:.0f} DPS = {u['avg_hit_in_fight']:.0f} x {u['hits_per_s']:.2f}/s; cost {u['mana_cost']:.1f} Mana {u['life_cost']:.1f} Life"
        )
        if a.mods:
            for k, rows in parts[0]["mods"].items():
                if rows:
                    print(
                        f"  {k}: "
                        + ", ".join(
                            f"{r['name']} {r['value']:g} [{r['source']}]" for r in rows
                        )
                    )


if __name__ == "__main__":
    main()
