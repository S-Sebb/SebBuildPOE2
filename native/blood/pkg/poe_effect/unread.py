#!/usr/bin/env python3
"""List data the simulator produces but never consumes.

  unread.py OUT_DIR

Two scans over the Blood sources, without tests:
  fields   struct fields that are written somewhere and read nowhere
  keys     stat keys that a parser or loader produces and no later code consumes

Field reads are found by name, so a field sharing its name with a read one is missed.
A field named only inside its own struct's constructors, or only when serialized or
copied, does not count as read. Groups:
  lost rule   game data fills it, and nothing that computes results reads it
  harmless    identity, prices, export text, and detail in reports of finished results
  dead code   nothing fills it with anything but its default
"""

import collections
import os
import re
import sys

from common import HERE

PKG = os.path.dirname(HERE)
SKIP = {"poe_effect", "poe_pobdiff", "poe_mods_shadow", "poe_bench"}
PARSERS = {
    "poe_tree_data",
    "poe_items",
    "poe_gems",
    "poe_uniques",
    "poe_types",
    "poe_mods",
    "poe_catalog",
    "poe_jewels",
}
RESULTS = {
    "poe_sim",
    "poe_sim_hit",
    "poe_sim_stats",
    "poe_sim_timeline",
    "poe_sim_defense",
    "combat_sim",
}
HARMLESS = re.compile(
    r"name|zh|locale|text|label|note|desc|source|evidence|count$|version|error|message|reason|path|_id$|^id$|url|slug|"
    r"elapsed|price|cost_div|market|debug|diagnos|provenance|confidence|title|author|icon|tier$|kind$",
    re.IGNORECASE,
)


# Structs that report a finished calculation. An unread field there is only detail.
OUTPUT = re.compile(
    r"(Report|ReportC|Result|ResultC|Evaluation|Summary|Breakdown|Ledger|LedgerState|Criteria|Extras|Validation|"
    r"ProjectileSpeed|CompanionModifiers|PlagueSpread|EvalOutput|Entry|Geometry|CSR|Paths|Meta|Cache|Db|Database)$"
)


def load():
    """{package/file: code without comments and string contents kept apart}"""
    out = {}
    for d in sorted(os.listdir(PKG)):
        if d in SKIP or not os.path.isdir(os.path.join(PKG, d)):
            continue
        for f in sorted(os.listdir(os.path.join(PKG, d))):
            if (
                f.endswith(".blood")
                and "_tests" not in f
                and "_bench" not in f
                and f != "package.blood"
            ):
                with open(os.path.join(PKG, d, f)) as fh:
                    text = fh.read()
                # Drop comments, but not `//` inside a string.
                text = re.sub(
                    r'("(?:[^"\\\n]|\\.)*")|//[^\n]*', lambda m: m.group(1) or "", text
                )
                out[f"{d}/{f}"] = text
    return out


def fields(src):
    structs = []
    for path, text in src.items():
        for m in re.finditer(
            r"^(?:pub |priv )?struct (\w+)(?:<[^{]*>)? \{(.*?)^\}",
            text,
            re.MULTILINE | re.DOTALL,
        ):
            for f in re.finditer(
                r"^\s*(?:pub )?(\w+): ([^=\n]+?)(?:\s*=\s*([^\n]+?))?,?\s*$",
                m.group(2),
                re.MULTILINE,
            ):
                line = text[: m.start(2) + f.start(1)].count("\n") + 1
                structs.append((path, line, m.group(1), f.group(1), f.group(3)))
        for m in re.finditer(
            r"^(?:pub |priv )?struct (\w+) \{ ([^\n]*) \}$", text, re.MULTILINE
        ):
            for f in re.finditer(r"(\w+): ", m.group(2)):
                structs.append(
                    (
                        path,
                        text[: m.start()].count("\n") + 1,
                        m.group(1),
                        f.group(1),
                        None,
                    )
                )
    reads, writes, fills = (
        collections.Counter(),
        collections.defaultdict(list),
        collections.defaultdict(list),
    )
    for path, text in src.items():
        # `.name` is a read unless it is assigned. `x.name = x.name + 1` only feeds itself.
        for m in re.finditer(r"\.(\w+)\b(\s*=(?!=))?", text):
            n = m.group(1)
            start, end = text.rfind("\n", 0, m.start()) + 1, text.find("\n", m.end())
            stmt = text[start:end]
            own = re.match(r"\s*(?:if [^{]*\{\s*)?([\w.\[\]]+)\.(\w+)\s*=(?!=)", stmt)
            if m.group(2):
                writes[n].append(
                    (path, text[:start].count("\n") + 1, text[m.end() : end].strip())
                )
            elif own and own.group(2) == n:
                continue
            else:
                # Copying a field to the same field, or writing it out, is not a use.
                copied = re.search(
                    rf"\b{n}: [\w.\[\]()]*\.{n}(\.clone\(\))?\s*,?", stmt
                )
                saved = re.search(rf'"{n}"', stmt) and re.search(
                    r"field_|push_|write_|num\(|w\.", stmt
                )
                if not copied and not saved:
                    reads[n] += 1
        # Patterns such as `Foo { name, .. }` bind by field name.
        for m in re.finditer(r"\{ ([\w, :]+), \.\. \}", text):
            for n in re.findall(r"\b(\w+)\b", m.group(1)):
                reads[n] += 1
        for m in re.finditer(r"^\s*(\w+): ([^\n]+?),?$", text, re.MULTILINE):
            fills[m.group(1)].append((path, m.group(2)))
    zero = re.compile(
        r"^(0\w*|0\.0|1\.0|1\w*|false|\"\"|\[\]|\.None|Vec\.new.*|-1\w*)$"
    )
    rows = []
    for path, line, struct, name, default in structs:
        if reads[name]:
            continue
        real = [w for w in writes[name] if not zero.match(w[2].rstrip(" }"))]
        real += [
            (p, 0, v)
            for p, v in fills[name]
            if not zero.match(v)
            and f".{name}" not in v
            and not re.match(r"^(f64|i32|u\d+|bool|str|Vec<|\[f64)", v)
        ]
        if HARMLESS.search(name):
            group = "harmless"
        elif not real:
            group = "dead code"
        elif not OUTPUT.search(struct) and path.split("/")[0] in PARSERS | RESULTS:
            group = "lost rule"
        else:
            group = "harmless"
        where = (
            f"{real[0][0]}:{real[0][1]}"
            if real and real[0][1]
            else (real[0][0] if real else "")
        )
        rows.append((group, struct, name, f"{path}:{line}", where))
    return rows, len(structs)


def keys(src):
    table = src["poe_types/stat_keys.blood"]
    consts = dict(
        re.findall(r"^pub const (STAT_\w+): u16 = (\d+)u16", table, re.MULTILINE)
    )
    for path, text in src.items():
        for name, v in re.findall(
            r"^pub const ((?:EX|STAT)_\w+): u16 = (\d+)u16", text, re.MULTILINE
        ):
            consts.setdefault(name, v)
    names = {}
    for i, n in re.findall(r"^\s*(\d+)u16 => \"([^\"]+)\"", table, re.MULTILINE):
        names.setdefault(i, n)
    alias = collections.defaultdict(set)
    for n, i in re.findall(r'"([^"]+)" => \.Some\((\d+)u16\)', table):
        alias[i].add(n)
    for i, n in names.items():
        alias[i].add(n)
    by_id = collections.defaultdict(set)
    for c, i in consts.items():
        by_id[i].add(c)
    made, used = collections.defaultdict(list), collections.defaultdict(list)
    use = re.compile(
        r"\bget\w*\(|\bstat\w*\(|_of\(|==|\bvals\[|=> |\bid in\b|\bhas\(|\bsum\w*\(|\|"
    )
    make = re.compile(r"push|emit|add|set_|StatDelta|\.Some\(|return|id:|\bset\(|=> \(")
    for path, text in src.items():
        if path == "poe_types/stat_keys.blood":
            continue
        pkg = path.split("/")[0]
        for no, line in enumerate(text.split("\n"), 1):
            found = set(re.findall(r"\b(?:STAT|EX)_\w+\b", line))
            for c in found:
                i = consts.get(c)
                if i is None:
                    continue
                if pkg in PARSERS or make.search(line) and not use.search(line):
                    made[i].append(f"{path}:{no}")
                if pkg not in PARSERS and use.search(line):
                    used[i].append(f"{path}:{no}")
            for s in re.findall(r'"([a-z_0-9]+)"', line):
                for i in name_ids.get(s, ()) if (name_ids := keys.index) else ():
                    (made if pkg in PARSERS else used)[i].append(f"{path}:{no}")
    rows = []
    for i in sorted(set(made) | set(names), key=int):
        name = names.get(i, "/".join(sorted(by_id[i])))
        result = [u for u in used[i] if u.split("/")[0] in RESULTS]
        if result:
            continue
        if not made[i]:
            group = "dead code"
        elif HARMLESS.search(name):
            group = "harmless"
        else:
            group = "lost rule"
        rows.append(
            (
                group,
                name,
                i,
                " ".join(sorted(alias[i] - {name}))[:80],
                made[i][0] if made[i] else "",
                used[i][0] if used[i] else "",
            )
        )
    return rows, len(set(made) | set(names))


keys.index = {}


def main():
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    src = load()
    table = src["poe_types/stat_keys.blood"]
    index = collections.defaultdict(set)
    for n, i in re.findall(r'"([^"]+)" => \.Some\((\d+)u16\)', table):
        index[n].add(i)
    for i, n in re.findall(r"^\s*(\d+)u16 => \"([^\"]+)\"", table, re.MULTILINE):
        index[n].add(i)
    keys.index = index
    for name, (rows, total), head in (
        ("fields", fields(src), "group\tstruct\tfield\tdeclared\tfilled at"),
        (
            "keys",
            keys(src),
            "group\tkey\tid\taliases\tproduced at\tused outside the simulator at",
        ),
    ):
        rows.sort()
        with open(os.path.join(out, f"unread-{name}.tsv"), "w") as f:
            f.write(head + "\n" + "".join("\t".join(r) + "\n" for r in rows))
        print(
            f"{name}: {len(rows)} of {total} never read:",
            dict(collections.Counter(r[0] for r in rows)),
        )


if __name__ == "__main__":
    main()
