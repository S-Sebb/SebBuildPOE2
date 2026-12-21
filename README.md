# SebBuildPOE2

> **Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0`

Open-source **Path of Exile 2 (1.0)** discrete-event combat simulators, passive tree & jewel optimizers, two-phase fun & comfort selectors, and 10-stage in-game BuildPlanner (`.build`) + PoB2 XML generators.

Every gem ID, support legality check, base 9 Skill Gem Slot cap, rare affix roll, passive node stat, weapon/armour base, and combat formula is validated directly against verbatim PoE2 1.0 datamines (`data/reference/` and `data/poe2db_1.0/`), upstream GGPK tables, and headless PoB2 `v0.26.0` live EHP verification.

## Versioning

SebBuildPOE2 tracks two independent SemVer lines:

- **Project Version** (`VERSION`, currently `v0.1.0`): single-source project version used by packaging (`pyproject.toml`), the shared simulator engine (`src/sebbuild_poe2/core/`), CLI, schemas, and docs.
- **Per-Build Versions** (`builds/<build_id>/manifest.json`): independent SemVer metadata for each 10-stage build pack under `builds/<build_id>/`, with `poe.ninja` links tracked in `pob2/pob_links.json`.

Run `sebbuild --version` to print the project version, or `sebbuild version` to print both the project version and every build's manifest summary.

## Included Builds

| Build | Build ID | Version | Lang | Stages | Principles & Assumptions | Summary (`main @ 736a84c`) |
|---|---|---|---|---|---|---|
| **Invoker Dagger** (`Monk` / `Invoker`, `Monk2`) | `invoker_dagger_en` | `v10.0.0` | `en` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) | Coherent Invoker across all 10 stages; strict `<= 9` skill gem slots (`5/6/7/6/7/6` campaign, `9/8/9/9` endgame, `0` Unset Rings); wide `Blade of Night` + `Grasp of Darkness` (`5.17m` Mid–Chase, canonical 3-layout `45/25/30` `swings_per_pack` Late `3.25` / Chase `1.60`); `Shadow Assault` + `Eclipse` bossing; `0` Blink (0-CD Dodge Roll), `0` fake `CoC Comet`, `0` travel flips Acts 1–Mid. **Mid:** `1.22M` boss / `122.2k` clear. **Late:** `3.41M` boss (`80.5%`) / `476.1k` clear (`80.9%`), `227/234` Sp (`Wind Dancer` + `Blasphemy(EW)`), `9/9` slots, `25,375` live PoB2 EHP. **Chase:** `7.72M` boss (`78.6%`) / `757.6k` clear (`81.3%`), `240/243` Sp (`Herald of Ash` + `Blasphemy(EW)`), `9/9` slots, `6/7` fun (`191.42`), `25,267` live PoB2 EHP. |
| **Master at Arms Sword** (`Duelist` / `Master at Arms`, `Duelist1`) | `maa_sword_zh_tw` | `v9.0.0` | `zh-TW` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) | Coherent Master at Arms across all 10 stages; legal skill gem slots (`5/7/8/9/9/9/9/9/10/10`: Act 1 `5/9` with free default `Sword Slash`, `0` Unset Rings Acts 1–Mid, `1` honest `Unset Ring` `潛能之戒` Late & Chase fitting `Blood Rage` with `0` WS3 Greentusk swap); Acts 1–4 `Perforate` → Acts 5–6 stun-safe `Worldcutter`; Acts 3–Mid `Cyclone` → Late & Chase teleporting **`Eviscerate`** (chronological 4-scenario replay, consistent `12.0m` cap, WS1 `Ruin` Melee Splash, `Blood Rage` + `Rending Dash` + `Perpetual Charge`); `0` Blink, `0` travel flips across all 9 transitions (`0/10` respec Act 6→Early & Early→Mid). **Late:** `939.7k` Std (`86.0%`) / `920.1k` Exp (`85.8%`) boss / `401.7k` clear (`78.5%` of `511.4k`), `12,686` live PoB2 EHP. **Chase:** `1.936M` Std (`100.0%`) / `1.971M` Exp (`99.7%`, `16.23s` TTK) boss / `861.4k` clear (`76.7%` of `1.123M`), `17,051` live PoB2 EHP. |

Every build subfolder under `builds/<build_id>/` includes `manifest.json`, `PRINCIPLES.md`, `stages/` (10 `.build` files), and `pob2/` (`.xml`, `.pob2.txt`, and `pob_links.json`).

> **Offline Artifacts & `poe.ninja` Links Caution:** Local PoB2 XML (`.xml` / `.pob2.txt`) and Solved Exile `.build` packs in `builds/<build_id>/` are regenerated and verified offline (`sebbuild build all --no-upload`). `pob2/pob_links.json` URLs are only refreshed on an explicit publish run (`sebbuild build <target>` without `--no-upload`) and may lag behind recent offline commits until republished—always import the local `.pob2.txt` or `.xml` when you want the exact committed revision.

## Principles & Modeling Assumptions

Design rules and simulation assumptions are split strictly into **global** vs. **build-specific** documents:

- **[docs/BUILD_PRINCIPLES.md](docs/BUILD_PRINCIPLES.md)** — Global, archetype-agnostic PoE2 1.0 build design & playability principles (playstyle preservation, Blink/clear/channel caution points, live PoB2 `v0.26.0` EHP floors, 9-slot Skill Gem budget, 10-stage progression, whole-build budget accounting, and in-game `.build` guide standards).
- **[docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md)** — Global Modeling Assumptions & Rationale Registry auditing Skill Gem Slot legality, two-phase fun & comfort scoring, 3-geometry clear packs, chronological 4-scenario `Eviscerate` replay, combat mechanics (`Light Stun`, `Blade Vortex`, curse delay, active-instance Glory lockouts, honest `The Taming`), monster/defense/leech baselines, and provisional budget disclosures across `src/sebbuild_poe2/`.
- **[docs/DATAMINE_INDEX.md](docs/DATAMINE_INDEX.md)** — Local PoE2 1.0 datamine, GGPK coverage (`BASE_SKILL_GEM_SLOTS`, Lineage supports), patch notes, mod-pool JSON, economy snapshot, and result snapshot index.
- **Per-Build `PRINCIPLES.md`:**
  - [builds/invoker_dagger_en/PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) — Invoker Dagger 10-stage progression, Invoker vs. Acolyte of Chayula vs. Martial Artist head-to-head results, confirmed 1.0 mechanics, Lineage/Blackflame benchmarks, and player caution points.
  - [builds/maa_sword_zh_tw/PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) — Master at Arms Sword 10-stage progression, `Eviscerate` vs. `Cyclone` vs. `Infernal Step` comparison, confirmed 1.0 mechanics, `Uruk's Smelting` / `Zerphi's Infamy` outcomes, official `zh-TW` label standards, and player caution points.

## Repository Layout

```text
SebBuildPOE2/
├── VERSION                   # Single-source-of-truth project SemVer (0.1.0)
├── src/sebbuild_poe2/
│   ├── cli.py                # Unified CLI (`sebbuild build|optimize|version`)
│   ├── core/                 # Shared mechanics, gem_meta, fun_comfort, pob_ehp, progression, jewel_engine, validators
│   ├── invoker/              # Invoker Dagger discrete-event sim (+ C++17 accel), items, optimizer, and 10-stage builder
│   └── maa_sword/            # Master at Arms Sword 48-cycle engine (+ C++17 accel), items, optimizer, and 10-stage builder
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
└── tests/                    # Schema, PoE2DB legality, 9-slot, topology, fun-comfort, PoB EHP, and determinism tests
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
