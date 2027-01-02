#!/usr/bin/env python3
"""Join our and PoB2's side of a poe_pobdiff run and list the disagreements.

  report.py RUN_DIR...        writes mismatches.tsv and summary.txt in each

A variant is judged by its change from its reference, so a baseline offset is
reported once. Favourable means our simulator is kinder than PoB2. `pob_unparsed` lists lines PoB2
did not understand, whose value is no evidence. PoB2 always uses a level 82 Pinnacle boss and ours
the stage's level, so the EHP of the acts differs by definition. `Req*` shows PoB2's highest
requirement over all gems and both weapon sets, ours per set, so legality.tsv compares better.
Rotation DPS is left out on purpose.
"""

import collections
import glob
import json
import os
import sys

METRICS = [
    "Str",
    "Dex",
    "Int",
    "ReqStr",
    "ReqDex",
    "ReqInt",
    "Life",
    "Mana",
    "EnergyShield",
    "Armour",
    "Evasion",
    "BlockChance",
    "DeflectChance",
    "FireResist",
    "ColdResist",
    "LightningResist",
    "ChaosResist",
    "FireResistTotal",
    "ColdResistTotal",
    "LightningResistTotal",
    "FireResistMax",
    "ColdResistMax",
    "LightningResistMax",
    "ChaosResistMax",
    "MovementSpeed",
    "Spirit",
    "SpiritReserved",
    "TotalEHP",
]
LOWER_IS_BETTER = {"ReqStr", "ReqDex", "ReqInt", "SpiritReserved"}
REL = {
    "TotalEHP": 0.01,
    "Armour": 0.002,
    "Evasion": 0.002,
    "Life": 0.001,
    "Mana": 0.001,
    "EnergyShield": 0.002,
}


def pob_value(out, m):
    if m == "MovementSpeed":
        return (out.get("MovementSpeedMod", 1) - 1) * 100
    if m == "SpiritReserved":  # PoB2 displays at most the total. Undo that cap.
        return out.get("Spirit", 0) - out.get("SpiritUnreserved", 0)
    return float(out.get(m, 0) or 0)


def load(run):
    rows = {}
    for path in glob.glob(run + "/shard*/ours.jsonl"):
        batches = {}
        for line in open(path):
            r = json.loads(line)
            r["pob"], r["warn"], r["unparsed"], r["pob_error"] = (
                {},
                {},
                [],
                r.get("export_error") or "",
            )
            for ws in ("ws1", "ws2"):
                at = r.pop("pob_" + ws, None)
                if at is None:
                    continue
                b, i = map(int, at.split(":"))
                out = r.pop("dir_" + ws, os.path.dirname(path)) + f"/pob{b}.json"
                if not os.path.exists(out):
                    r["pob_error"] = "PoB2 batch missing"
                    continue
                if out not in batches:
                    batches[out] = json.load(open(out))["results"]
                res = batches[out][i]
                if not res.get("ok"):
                    r["pob_error"] = res.get("error", "?")
                    continue
                st = next(iter(res["stages"].values()))
                r["pob"][ws] = {m: pob_value(st["out"], m) for m in METRICS}
                r["warn"][ws] = [w for w in st["warningText"].split("\n") if w]
                r["unparsed"] = st["unparsed"] or []
            rows[r["key"]] = r
    return rows


# PoB2 rounds or floors these, once in the variant and once in its reference.
ROUNDED = {"Armour", "Evasion", "Life", "Mana", "EnergyShield"}


def tol(m, *vals):
    return max(
        1.05 if m in ROUNDED else 0.51, REL.get(m, 0) * max(abs(v) for v in vals)
    )


def main(run):
    rows = load(run)
    bad, base_bad, legal, failed = [], [], [], []
    ran, rejected = collections.Counter(), 0
    for r in rows.values():
        if not r["pob"] or r["pob_error"]:
            failed.append((r["kind"], r["key"], r["pob_error"]))
            continue
        ran[r["kind"]] += 1
        ref = rows.get(r["ref"])
        if r["ref"] and (ref is None or not set(r["pob"]) & set(ref["pob"])):
            failed.append(
                (r["kind"], r["key"], "reference " + r["ref"] + " unavailable")
            )
            continue
        # A pairing we already refuse, such as a quiver without a bow.
        if any(e.startswith("Incompatible equipment slots") for e in r["errors"]):
            rejected += 1
            continue
        for m in METRICS:
            hits = []
            for ws in r["pob"]:
                if ref and ws not in ref["pob"]:
                    continue
                o, p = r[ws][m], r["pob"][ws][m]
                do, dp = (o - ref[ws][m], p - ref["pob"][ws][m]) if ref else (o, p)
                if abs(do - dp) > tol(m, o, p):
                    hits.append((ws, do, dp, o, p))
            if hits:
                ws = "+".join(h[0] for h in hits)
                _, do, dp, o, p = hits[0]
                good = (do > dp) != (m in LOWER_IS_BETTER)
                (bad if ref else base_bad).append((r, m, ws, do, dp, o, p, good))
        warn = sorted(set(sum(r["warn"].values(), [])))
        rwarn = (
            sorted(set(sum((ref["warn"].get(ws, []) for ws in r["warn"]), [])))
            if ref
            else []
        )
        new_w = [w for w in warn if w not in rwarn]
        new_e = [e for e in r["errors"] if not ref or e not in ref["errors"]]
        if new_w or new_e:
            legal.append((r, new_w, new_e))
    with open(run + "/mismatches.tsv", "w") as f:
        f.write(
            "favourable\tmetric\tkind\tslot\tlabel\tws\tour_change\tpob_change\tours\tpob\tkey\tlines\tpob_unparsed\n"
        )
        for r, m, ws, do, dp, o, p, good in sorted(
            base_bad + bad, key=lambda b: (not b[7], b[1], b[0]["key"])
        ):
            own = [
                u.split(" :: ")[1]
                for u in r["unparsed"]
                if any(u.split(" :: ")[1][:20] in l for l in r["lines"])
            ]
            f.write(
                "\t".join(
                    [
                        "YES" if good else "no",
                        m,
                        r["kind"],
                        r["slot"],
                        r["label"],
                        ws,
                        *(f"{x:.2f}" for x in (do, dp, o, p)),
                        r["key"],
                        " / ".join(r["lines"]).replace("\n", " "),
                        " / ".join(own),
                    ]
                )
                + "\n"
            )
    with open(run + "/legality.tsv", "w") as f:
        f.write("kind\tlabel\tslot\tpob_warnings\tour_errors\tkey\n")
        for r, w, e in legal:
            f.write(
                "\t".join(
                    [
                        r["kind"],
                        r["label"],
                        r["slot"],
                        " | ".join(w),
                        " | ".join(e),
                        r["key"],
                    ]
                )
                + "\n"
            )
    with open(run + "/summary.txt", "w") as f:
        print("compared:", dict(ran), file=f)
        print("skipped, pairing already illegal for us:", rejected, file=f)
        print("failed:", len(failed), file=f)
        for x in failed:
            print("  ", *x, file=f)
        print("baseline disagreements:", file=f)
        for r, m, ws, do, dp, o, p, good in base_bad:
            print(f"   {m} {ws}: ours {o:.2f}, PoB {p:.2f}", file=f)
        print(
            "mismatching (variant, metric) pairs:",
            len(bad),
            "favourable:",
            sum(b[7] for b in bad),
            file=f,
        )
        for (m, k), n in collections.Counter(
            (b[1], b[0]["kind"]) for b in bad
        ).most_common():
            print(f"   {n:4} {m} {k}", file=f)
    print(run)
    print(open(run + "/summary.txt").read())


for d in sys.argv[1:]:
    main(d.rstrip("/"))
