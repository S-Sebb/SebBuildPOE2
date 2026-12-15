# SebBuildPOE2

> **Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0`

Open-source **Path of Exile 2 (1.0)** discrete-event combat simulators, passive tree optimizers, and 10-stage in-game BuildPlanner + PoB2 XML generators.

Every gem ID, support legality check, rare affix roll, passive node stat, and weapon/armour base is validated directly against verbatim PoE2 1.0 reference data (`data/reference/` and `data/poe2db_1.0/`).

## Versioning

SebBuildPOE2 tracks two independent SemVer lines:

- **Project Version** (`VERSION`, currently `v0.1.0`): single-source project version used by packaging (`pyproject.toml`), the shared simulator engine, passive tree optimizer, CLI, schemas, and docs.
- **Per-Build Versions** (`builds/<build_id>/manifest.json`): independent SemVer metadata for each build pack under `builds/<build_id>/`, with live PoB2 links resolved dynamically from `pob2/pob_links.json`.

Run `sebbuild --version` to print the project version, or `sebbuild version` to print both the project version and every build's version and manifest summary.

## Included Builds

| Build | Build ID | Version | Language | Stages | Folder | Principles & Assumptions | Progression |
|---|---|---|---|---|---|---|---|
| **Invoker Dagger** (`Monk` / `Invoker`) | `invoker_dagger_en` | `v10.0.0` | `en` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | `builds/invoker_dagger_en/` | [PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) | 0-respec campaign (`19 → 88` pts, Act 2–6 1-mod jewels), `<=10`-pt Early/Mid respec, `121`-pt Chase Triple-Ele Hexed Blades (6 Shades) |
| **Master at Arms Sword** (`Duelist` / `Master at Arms`) | `maa_sword_zh_tw` | `v9.0.0` | `zh-TW` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | `builds/maa_sword_zh_tw/` | [PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) | 0-respec `Act 1 → Act 6` (`<=10` respec `Act 6 → Mid`), Cloak of Flame + Malice Impale + Pinpoint/Malice Weapon-Lock Set I/II |

Every build subfolder under `builds/<build_id>/` includes `manifest.json`, `PRINCIPLES.md`, `stages/`, and `pob2/` (alongside any build-specific top-level exports).

## Principles & Modeling Assumptions

Design rules and simulation assumptions are split strictly into **global** vs. **build-specific** documents:

- **[docs/BUILD_PRINCIPLES.md](docs/BUILD_PRINCIPLES.md)** — Global, archetype-agnostic PoE2 1.0 build design principles (playability, usage-frequency Mana math, budget/jewel tier gating, core 1.0 mechanics, static Max Hit / EHP rules, and clean BuildPlanner export standards).
- **[docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md)** — Global Modeling Assumptions & Rationale Registry auditing every shared monster benchmark, hit/evade, defense/EHP, curse penalty, leech resistance, campaign bonus, economy, and optimizer assumption across `src/sebbuild_poe2/`.
- **Per-Build `PRINCIPLES.md` (`builds/<build_id>/PRINCIPLES.md`):**
  - [builds/invoker_dagger_en/PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) — Invoker Dagger confirmed 1.0 mechanics, Defense Pool floors, 0-respec nested tree rules, and complete Invoker modeling assumptions table.
  - [builds/maa_sword_zh_tw/PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) — Master at Arms Sword confirmed 1.0 mechanics (Weapon Lock, `Rending Dash` / `Ruin`, `Blood Price`, `Cloak of Flame`, `Bloodied Blade`), official `zh-TW` label rules, and complete MAA modeling assumptions table.

## Repository Layout

```text
SebBuildPOE2/
├── VERSION                   # Single-source-of-truth project SemVer (0.1.0)
├── src/sebbuild_poe2/
│   ├── cli.py                # Unified CLI (`sebbuild build|optimize|version`)
│   ├── core/                 # Shared paths, versions/manifests, passive tree graph, PoB2/BuildPlanner helpers
│   ├── invoker/              # Invoker Dagger simulator, items, nested optimizer, and 10-stage builder
│   └── maa_sword/            # Master at Arms Sword 48-cycle engine, items, optimizer, and 10-stage builder
├── data/
│   ├── reference/            # PoE2 1.0 passive tree JSON, BuildPlanner Draft 2020-12 schema, patch notes
│   ├── poe2db_1.0/           # Verbatim PoE2DB 1.0 gem, keyword, rune, unique, and mods_json dumps
│   └── results/              # Audited simulator & optimizer snapshots
├── builds/
│   ├── invoker_dagger_en/    # Invoker Dagger v10.0.0 (English)
│   │   ├── manifest.json     # Build SemVer (10.0.0), game version (1.0), stage count, and PoB2 link key
│   │   ├── PRINCIPLES.md     # Invoker Dagger–specific principles, 1.0 mechanics & modeling assumptions
│   │   ├── stages/           # 10-stage .build pack
│   │   └── pob2/             # PoB2 XML, share code, and poe.ninja links
│   └── maa_sword_zh_tw/      # Master at Arms Sword v9.0.0 (Official zh-TW)
│       ├── manifest.json     # Build SemVer (9.0.0), game version (1.0), stage count, and PoB2 link key
│       ├── PRINCIPLES.md     # Master at Arms–specific principles, 1.0 mechanics & modeling assumptions
│       ├── stages/           # 10-stage .build pack
│       └── pob2/             # PoB2 XML, share code, and poe.ninja links
├── docs/
│   ├── BUILD_PRINCIPLES.md   # Global, archetype-agnostic PoE2 1.0 build design principles
│   ├── ASSUMPTIONS.md        # Global modeling assumptions & rationale registry
│   └── DATAMINE_INDEX.md     # Local PoE2 1.0 datamine and reference data index
└── tests/                    # Schema, PoE2DB legality, topology, versioning, and offline determinism tests
```

## Quick Start

```bash
pip install -e ".[dev]"

# Show project version and all per-build manifest versions
sebbuild version

# Rebuild both 10-stage packs offline (reusing existing poe.ninja links)
sebbuild build all --no-upload

# Rebuild and publish fresh PoB2 links to poe.ninja
sebbuild build invoker
sebbuild build maa

# Re-run full discrete-event optimizations
sebbuild optimize invoker
sebbuild optimize maa

# Run full verification & regression suite
pytest
```

## License

Licensed under the [Apache License 2.0](LICENSE).
