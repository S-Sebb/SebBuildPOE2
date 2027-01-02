# SebBuildPOE2

> **Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0.1` · **Engine:** Pure Blood (`v0.0.28`)

Open-source **Path of Exile 2 (1.0.1)** discrete-event combat simulators, exact global passive-tree & jewel optimizers, unified 3-axis fun & comfort selectors, and 10-stage in-game BuildPlanner (`.build`) + PoB2 XML generators — implemented as a **pure-Blood workspace** under `native/blood/`.

Every gem ID, support legality check (including Lineage `Limit: 1` and per-skill `gemFamily` exclusion), base Skill Gem Slot cap, rare affix roll, passive node stat (across PoE2 `1.0.0`/`1.0.1` `data/reference/tree-1.0.0.json`, `5,631` total nodes), campaign reward, weapon/armour base, flask affix, and combat formula is validated directly against verbatim PoE2 `1.0+` datamines (`data/reference/` and `data/poe2db_1.0/`).

## Versioning

SebBuildPOE2 tracks two independent SemVer lines:

- **Project Version** (`VERSION`, currently `v0.1.0`): single-source project version for the pure-Blood workspace (`native/blood/`), CLI (`pkg/sebbuild_cli`), schemas, and docs.
- **Per-Build Versions** (`builds/<build_id>/manifest.json`): independent SemVer metadata for each 10-stage build pack under `builds/<build_id>/`, with live `poe.ninja` links tracked in `pob2/pob_links.json`.

Run `sebbuild --version` to print the project version, or `sebbuild version [--json]` to print both the project version and every build's manifest summary.

## Included Builds

| Build | Build ID | Version | Lang | Class / Ascendancy | Stages | `poe.ninja` |
|---|---|---|---|---|---|---|
| **Chayula Dagger** | `chayula_dagger_en` | `v1.0.0` | `en` | Monk / Acolyte of Chayula | 10 (`stages/`) | [360af](https://poe.ninja/poe2/pob/360af) |
| **Master at Arms Sword** | `maa_sword_zh_tw` | `v1.0.0` | `zh-TW` | Duelist / Master at Arms | 10 (`stages/`) | [360b0](https://poe.ninja/poe2/pob/360b0) |

Each build directory under `builds/<build_id>/` contains:
- `manifest.json` — build ID, version, game version, language, class/ascendancy, and `pob_link_key`
- `stages/` — 10 Solved Exile `.build` files (Acts 1–6 + Early / Mid / Late / Chase)
- `pob2/` — PoB2 XML (`.xml`), share code (`.pob2.txt`), and `pob_links.json`
- `<pob_link_key>_unified_results.json` — committed unified optimization snapshot evaluated by `sebbuild sim`

## Pure-Blood Architecture (`native/blood/`)

The workspace (`native/blood/workspace.blood`) holds the packages under `native/blood/pkg/` (zero `std.Unsafe`). Core simulation, optimization, `.build`/XML export, and 4-pillar auditing run as a standalone native Blood binary with zero runtime dependencies; optional live PoB2 EHP replay & `compare` require LuaJIT + `SEBBUILD_POB2_SRC`, and optional `poe.ninja` uploads require `curl`:

- **Core Types & Engines:** `poe_types`, `tree_engine`, `combat_sim`, `timeless_engine`, `mmkp_engine`, `gear_engine`
- **Data, Mechanics & Validation:** `poe_mechanics`, `poe_versions`, `poe_tree_data`, `poe_gems`, `poe_import`, `poe_items`, `poe_mods`, `poe_economy`, `poe_jewels`, `poe_validators`, `poe_pob_runner`, `poe_specs`, `poe_uniques`, `poe_catalog`, `poe_gear_synth`, `poe_tree_solver`
- **Simulation, Export & Audit:** `poe_sim_stats`, `poe_sim_hit`, `poe_sim_timeline`, `poe_sim_defense`, `poe_sim`, `poe_export_core`, `poe_export`, `poe_audit_core`, `poe_audit`
- **Unified Optimizer & CLI:** `poe_opt_io`, `poe_opt_tree_rules`, `poe_opt_travel_gems`, `poe_opt_gear_assembly`, `poe_opt_repairs`, `poe_opt_skills_spirit`, `poe_opt_jewels`, `poe_opt_basins`, `poe_optimizer`, `sebbuild_cli`
- **Checks, not part of the program:** `poe_effect` (does every rule change something, and do we agree with PoB2), `poe_pobdiff` (stats against PoB2), `poe_mods_shadow` (game lines without a decision)

## Documentation

- **[docs/BUILD_PRINCIPLES.md](docs/BUILD_PRINCIPLES.md)** — Global, archetype-agnostic PoE2 1.0+ build design & playability principles.
- **[docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md)** — Global modeling assumptions & rationale registry.
- **[docs/DATAMINE_INDEX.md](docs/DATAMINE_INDEX.md)** — Local PoE2 1.0/1.0.1 datamine and reference data index.

## Repository Layout

```text
SebBuildPOE2/
├── VERSION                      # Single-source-of-truth project SemVer (0.1.0)
├── native/blood/
│   ├── workspace.blood          # Blood workspace manifest
│   ├── blood-lint.json          # Lint configuration
│   └── pkg/                     # Blood packages (entry: pkg/sebbuild_cli)
├── data/
│   ├── reference/               # tree-1.0.0.json (5,631 nodes), poe2db_tree_1.0_us.json, poe2-build.schema.json, patch_notes/
│   └── poe2db_1.0/              # Verbatim PoE2DB 1.0/1.0.1 .txt dumps, JSON tables, and mods_json/
├── builds/
│   ├── chayula_dagger_en/       # Chayula Dagger v1.0.0 (en, poe.ninja 360af)
│   └── maa_sword_zh_tw/         # Master at Arms Sword v1.0.0 (zh-TW, poe.ninja 360b0)
├── docs/
│   ├── BUILD_PRINCIPLES.md      # Global PoE2 1.0+ build design principles
│   ├── ASSUMPTIONS.md           # Global modeling assumptions registry
│   └── DATAMINE_INDEX.md        # Datamine & reference data index
└── .github/workflows/ci.yml     # Blood v0.0.28 check, lint, test, release build & CLI smoke test
```

## Quick Start (Blood `v0.0.28`)

### Prerequisites (Linux)

```bash
# Install clang and lld (lld is required for --lto thin on Linux)
sudo apt-get update && sudo apt-get install -y --no-install-recommends clang lld

# Install Blood v0.0.28 into $HOME/.blood
curl -fsSL https://blood-lang.org/install.sh | sh -s -- --version 0.0.28 --root "$HOME/.blood"
export PATH="$HOME/.blood/bin:$PATH"
blood --version
```

### Check, Lint, Test & Build

Run from `native/blood/` (data-backed tests resolve `../../data/` and `../../builds/` relative to `native/blood/`):

```bash
cd native/blood
BLOOD_CC=clang blood check
BLOOD_CC=clang blood lint
BLOOD_CC=clang blood test --release

# Build release CLI executable
BLOOD_CC=clang blood build pkg/sebbuild_cli --release --emit exe --opt 3 --lto thin -o ../../target/sebbuild-cli
cd ../..
```

### CLI Commands (`sebbuild`)

`sebbuild` has five subcommands: `version`, `sim`, `unified`, `compare`, and `import`. It auto-detects the repo root by searching upward for `VERSION` (or override with `--repo-root PATH` / `SEBBUILD_REPO_ROOT`).

```bash
# Print project version and per-build manifest versions
./target/sebbuild-cli --version
./target/sebbuild-cli version
./target/sebbuild-cli version --json

# Evaluate committed *_unified_results.json via poe_sim
./target/sebbuild-cli sim all
./target/sebbuild-cli sim chayula_dagger --stage 10 --json
./target/sebbuild-cli sim chayula_dagger --sustain   # the full pack replays
./target/sebbuild-cli sim chayula_dagger --steady    # does a slightly better build also score better

# Run the unified optimizer, exporter, and 4-pillar auditor
./target/sebbuild-cli unified chayula_dagger --no-upload
./target/sebbuild-cli unified maa_sword --no-upload

# Safe fast check (must pass --out-dir, --no-upload, and --skip-pob-ehp to run 100% offline without overwriting builds/)
./target/sebbuild-cli unified chayula_dagger --fast --no-upload --skip-pob-ehp --out-dir scratch/chayula_fast

# Replay complete public PoB2 XMLs under the local Pinnacle configuration
./target/sebbuild-cli compare "Whirling Blades" chase path/to/build.xml

# Read public PoB2 XMLs, simulate them, and list what has no effect
./target/sebbuild-cli import path/to/build.xml
```

Offline export notes:
- `--export-only --out-dir <dir>` isolates exported `.build`/XML files in `<dir>`. When `--skip-pob-ehp` is omitted with live PoB2 EHP enabled, `--results-json` may be updated with fresh PoB2 EHP metrics unless it lies under protected `builds/` during a partial or `--fast` run (in which case updated results are redirected into `<dir>`); pass a scratch `--results-json` copy to keep input snapshots untouched.
- `--no-upload --out-dir <dir>` writes to an isolated directory without touching committed `builds/` packs.
- Standard `unified` commands without `--out-dir` target the build's directory under `builds/`.
- `--fast` and partial `--stage`/`--stages` runs are blocked from writing into `builds/` or a `SEBBUILD_SCRATCH_DIR` located inside `builds/`.
- `--skip-pob-ehp` is offline-only and cannot bypass the upload verification gate.

## License

Licensed under the [Apache License 2.0](LICENSE).

`data/reference/public_choices.json` is counted from the [PoB Redux build corpus](https://github.com/pobredux/corpus-public), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
