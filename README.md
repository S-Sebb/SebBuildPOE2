# SebBuildPOE2

> **Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0`

Open-source **Path of Exile 2 (1.0)** discrete-event combat simulators, passive tree & jewel optimizers, two-phase fun & comfort selectors, and 10-stage in-game BuildPlanner (`.build`) + PoB2 XML generators.

Every gem ID, support legality check, rare affix roll, passive node stat, weapon/armour base, and combat formula is validated directly against verbatim PoE2 1.0 datamines (`data/reference/` and `data/poe2db_1.0/`), upstream GGPK tables, and headless PoB2 `v0.26.0` live EHP verification.

## Versioning

SebBuildPOE2 tracks two independent SemVer lines:

- **Project Version** (`VERSION`, currently `v0.1.0`): single-source project version used by packaging (`pyproject.toml`), the shared simulator engine (`src/sebbuild_poe2/core/`), CLI, schemas, and docs.
- **Per-Build Versions** (`builds/<build_id>/manifest.json`): independent SemVer metadata for each 10-stage build pack under `builds/<build_id>/`, with `poe.ninja` links tracked in `pob2/pob_links.json`.

Run `sebbuild --version` to print the project version, or `sebbuild version` to print both the project version and every build's manifest summary.

## Included Builds

| Build | Build ID | Version | Lang | Stages | Principles & Assumptions | Summary (`main @ f466ac6`) |
|---|---|---|---|---|---|---|
| **Invoker Dagger** (`Monk` / `Invoker`, `Monk2`) | `invoker_dagger_en` | `v10.0.0` | `en` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) | Coherent Invoker across all 10 stages; wide `Blade of Night` + `Grasp of Darkness` clearing across all 10 stages (Acts 1–6 + 5-support Early `4.76m` / 4-support 20Q Mid / 5-support Late & Chase `5.17m`); `Shadow Assault` + `Eclipse` bossing; `0` Blink (0-CD Dodge Roll), `0` fake `CoC Comet`, `0` travel flips through Mid. **Late:** `83.3%` boss / `80.4%` clear (`24,562` live PoB2 EHP). **Chase:** `76.9%` boss / `93.3%` clear (`7/7` fun, `24,810` live PoB2 EHP). |
| **Master at Arms Sword** (`Duelist` / `Master at Arms`, `Duelist1`) | `maa_sword_zh_tw` | `v9.0.0` | `zh-TW` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) | Coherent Master at Arms across all 10 stages; Acts 1–4 `Perforate` → Acts 5–6 wide stun-safe `Worldcutter` (`0` gear Spirit); Acts 3–6 `Cyclone` (`Mobility` + `Momentum` + `Pin` / `Combat Frenzy`) → Early & Mid `Cyclone` (`Mobility` + `Momentum` + `Rage III`) → Late & Chase teleporting **`Eviscerate`** (`12.0m` modeled clear-zone cap, WS1 `Ruin` Melee Splash, `Blood Rage` + `Rending Dash` + `Perpetual Charge`); `Vitality II`, `0` Blink (0-CD Dodge Roll), `0` travel flips across all 9 transitions. **Late:** `95.3%` Std / `94.9%` Exp boss / `88.5%` clear (`12,217` live PoB2 EHP). **Chase:** `87.0%` Std / `86.2%` Exp boss / `82.5%` clear (`23,528` live PoB2 EHP). |

Every build subfolder under `builds/<build_id>/` includes `manifest.json`, `PRINCIPLES.md`, `stages/` (10 `.build` files), and `pob2/` (`.xml`, `.pob2.txt`, and `pob_links.json`).

> **Offline Artifacts & `poe.ninja` Links Caution:** Local PoB2 XML (`.xml` / `.pob2.txt`) and Solved Exile `.build` packs in `builds/<build_id>/` are regenerated and verified offline (`sebbuild build all --no-upload`). `pob2/pob_links.json` URLs are only refreshed on an explicit publish run (`sebbuild build <target>` without `--no-upload`) and may lag behind recent offline commits until republished—always import the local `.pob2.txt` or `.xml` when you want the exact committed revision.

## Principles & Modeling Assumptions

Design rules and simulation assumptions are split strictly into **global** vs. **build-specific** documents:

- **[docs/BUILD_PRINCIPLES.md](docs/BUILD_PRINCIPLES.md)** — Global, archetype-agnostic PoE2 1.0 build design & playability principles (playstyle preservation, Blink/clear/channel caution points, live PoB2 `v0.26.0` EHP floors, 10-stage progression, whole-build budget accounting, and export parity).
- **[docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md)** — Global Modeling Assumptions & Rationale Registry auditing two-phase fun & comfort scoring, 3-geometry clear packs, combat mechanics (`Light Stun`, `Blade Vortex` Impale extraction, `Eviscerate` Rage/Frenzy budget), monster/defense/leech baselines, and provisional budget disclosures across `src/sebbuild_poe2/`.
- **[docs/DATAMINE_INDEX.md](docs/DATAMINE_INDEX.md)** — Local PoE2 1.0 datamine, patch note, mod-pool JSON, and result snapshot index.
- **Per-Build `PRINCIPLES.md`:**
  - [builds/invoker_dagger_en/PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) — Invoker Dagger 10-stage progression, Invoker vs. Acolyte of Chayula vs. Martial Artist head-to-head results, confirmed 1.0 mechanics, and player caution points.
  - [builds/maa_sword_zh_tw/PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) — Master at Arms Sword 10-stage progression, `Eviscerate` vs. `Cyclone` vs. `Infernal Step` comparison, confirmed 1.0 mechanics, official `zh-TW` label standards, and player caution points.

## Repository Layout

```text
SebBuildPOE2/
├── VERSION                   # Single-source-of-truth project SemVer (0.1.0)
├── src/sebbuild_poe2/
│   ├── cli.py                # Unified CLI (`sebbuild build|optimize|version`)
│   ├── core/                 # Shared mechanics, fun_comfort, pob_ehp, progression, jewel_engine, validators
│   ├── invoker/              # Invoker Dagger discrete-event sim, items, optimizer, and 10-stage builder
│   └── maa_sword/            # Master at Arms Sword 48-cycle engine, items, optimizer, and 10-stage builder
├── data/
│   ├── reference/            # tree-1.0.0.json, poe2db_tree_1.0_us.json, .build schema, 1.0.0–1.0.0c patch notes
│   ├── poe2db_1.0/           # 522 verbatim PoE2DB 1.0 .txt dumps, 2 market/currency JSONs, 33 mods_json/ tables
│   └── results/              # Audited simulator & optimizer snapshots (invoker_results.json, maa_sword_results.json)
├── builds/
│   ├── invoker_dagger_en/    # Invoker Dagger v10.0.0 (English) — manifest, PRINCIPLES.md, stages/, pob2/
│   └── maa_sword_zh_tw/      # Master at Arms Sword v9.0.0 (Official zh-TW) — manifest, PRINCIPLES.md, stages/, pob2/
├── docs/
│   ├── BUILD_PRINCIPLES.md   # Global, archetype-agnostic PoE2 1.0 build design & playability principles
│   ├── ASSUMPTIONS.md        # Global modeling assumptions & rationale registry
│   └── DATAMINE_INDEX.md     # Local PoE2 1.0 datamine and reference data index
└── tests/                    # Schema, PoE2DB legality, topology, fun-comfort, PoB EHP, and determinism tests
```

## Quick Start

```bash
pip install -e ".[dev]"

# Show project version and all per-build manifest versions
sebbuild version

# Rebuild both 10-stage packs offline (reusing existing pob_links.json)
sebbuild build all --no-upload

# Rebuild and publish fresh PoB2 links to poe.ninja
sebbuild build invoker
sebbuild build maa

# Re-run full discrete-event optimizations
sebbuild optimize invoker
sebbuild optimize maa

# Run verification & regression suite
pytest
```

## License

Licensed under the [Apache License 2.0](LICENSE).
