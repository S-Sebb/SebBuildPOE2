# SebBuildPOE2

> **Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0.1`

Open-source **Path of Exile 2 (1.0.1)** discrete-event combat simulators, exact global C++17 passive tree & jewel optimizers, unified 3-axis two-phase fun & comfort selectors, and 10-stage in-game BuildPlanner (`.build`) + PoB2 XML generators.

Every gem ID, support legality check (including 90/90 GGPK `is_lineage=True` character-wide `Limit: 1` and per-skill `gemFamily` exclusion), base 9 Skill Gem Slot cap, rare affix roll, passive node stat (across all `4,341` reachable PoE2 1.0.1 passive nodes out of `5,631` total, including all `15` regular `unlockConstraint` gated nodes), 7-choice campaign reward, weapon/armour base, flask affix, and combat formula is validated directly against verbatim PoE2 1.0.1 datamines (`data/reference/` and `data/poe2db_1.0/`), upstream GGPK tables, and headless PoB2 `v0.26.0` live EHP verification.

## Versioning

SebBuildPOE2 tracks two independent SemVer lines:

- **Project Version** (`VERSION`, currently `v0.1.0`): single-source project version used by packaging (`pyproject.toml`), the shared simulator & exact-solver engine (`src/sebbuild_poe2/core/`), CLI, schemas, and docs.
- **Per-Build Versions** (`builds/<build_id>/manifest.json`): independent SemVer metadata for each 10-stage build pack under `builds/<build_id>/`, with live `poe.ninja` links tracked in `pob2/pob_links.json`.

Run `sebbuild --version` to print the project version, or `sebbuild version` to print both the project version and every build's manifest summary.

## Included Builds

| Build | Build ID | Version | Lang | Stages | Principles & Assumptions | Summary (`main @ 2147308`) |
|---|---|---|---|---|---|---|
| **Monk Dagger** (`Monk` / `Acolyte of Chayula` across all 10 stages) | `invoker_dagger_en` | `v10.0.0` | `en` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) | Live published on [poe.ninja (`31fc0`)](https://poe.ninja/poe2/pob/31fc0); **10/10 coherent `Acolyte of Chayula`** across every single stage (`0` mid-pack Ascendancy respecs), optimized for **PoE2 1.0.1** via the shared C++17 Exact Global Passive-Tree DP Solver over all `4,341` reachable nodes under the unified 3-axis criteria (**Clearing**, **Expedition Clearing** at `4.0×` HP / `1.75×` Armour / `75%` Ele / `50%` Chaos, **Bossing**). `0` respec Acts 1→6, `0` travel flips Act 1→Mid, `0` dead leaves & `0` attr leaves across all 10 stages, monotonic `Shroud Lv1`, `Herald of Chayula` + `Magnified Area II` (+96% pack explosion area), real GGPK Charms (`Thawing` + `Stone` Act 2+, `+ Grounding` 3-slot CI Late & Chase), `<= 9` socketed skill gem slots + free Ascendancy skills, `0` Blink, `0` OOM across 60-pack steady-state & Lv68/75/79/82. **Early:** `1,395,954` Boss / `112,220` Clear / `202,886` Exp Clear / `5,874` Pool (`4.26D <= 5D` prov). **Mid:** `5,545,253` Boss / `172,825` Clear / `431,241` Exp Clear / `6,207` Pool (`5.99D <= 6.0D` prov). **Late (`CI Acolyte of Chayula` + `Original Sin` + `Coward's Legacy` + `Whirling Blades`, `25D` cap):** **`20,156,953`** Boss (`78.1%`) / **`927,668`** Clear (`75.6%`) / **`1,881,975`** Exp Clear (`84.4%`), **`7,062`** CI ES Pool, `140/144` Sp, `9/9` socketed, `26/118` attr (`0` leaves), **`140.81` fun (`5/7`)**, `24.58D <= 25D` prov, **`31,645.80`** live PoB2 EHP. **Chase (`CI Acolyte of Chayula` + `Original Sin` + `Mageblood` + WS2 `Belmund's Bane` `Batwing Brume` + `Whirling Blades` + `Blade Vortex`):** **`34,383,872`** Boss (`76.6%` of `44.87M`, `50.07M` Ecl) / **`1,662,216`** Clear (`98.2%`, `1.00` swings/pack) / **`2,866,926`** Exp Clear (`93.9%`), **`7,370`** CI ES Pool, `111/145` Sp, `8/9` socketed (+3 free Asc), **`21/121` attr** (`0` leaves), **`198.48` fun (`7/7`)**, **`35,573.60`** live PoB2 EHP — decisively beating Invoker and Martial Artist on every axis at both Late and Chase. |
| **Master at Arms Sword** (`Duelist` / `Master at Arms`, `Duelist1`) | `maa_sword_zh_tw` | `v9.0.0` | `zh-TW` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) | Live published on [poe.ninja (`31fc2`)](https://poe.ninja/poe2/pob/31fc2); **10/10 coherent `Master at Arms`** across all 10 stages for **PoE2 1.0.1** via the shared C++17 Exact Global Passive-Tree DP Solver, unified 3-axis criteria (**Clearing**, **Expedition Clearing** at `75%` Ele / `50%` Chaos, **Bossing**), unified 7-choice campaign optimizer, and decoupled DEX+INT gear-attribute profiles; legal skill gem slots (`6/6/8/9/9/9/9/9/10/10`: `0` Unset Rings Acts 1–Mid, `1` honest `Unset Ring` `潛能之戒` Late & Chase); real GGPK Charms (`Thawing` + `Stone` Act 2–Late, `+ Staunching` 3-slot Chase); Acts 1–4 `Perforate` → Acts 5–6 stun-safe `Worldcutter`; Acts 3–Mid `Cyclone` → Late & Chase Dash-first teleporting **`Eviscerate`** (`eng_casts == 0` on ordinary packs, chronological WS3 Dual `Greentusk` `Engage` on tough waves/rares & bosses for `4.0s` / `3.75s` usable Parried, deterministic Set II-only `Cyclone` binding preventing Combo wipes); `0` Blink, `0` dead leaves, `0` attr leaves, `0` travel flips across all 9 transitions. **Early:** `280,933` Boss / `105,374` Clear / `88,731` Exp Clear (`4.97D <= 5D` prov). **Mid:** `660,293` Boss / `137,722` Clear / `146,048` Exp Clear (`5.97D <= 6D` prov). **Late (`10/10` skills with `Rending Dash`):** **`1,035,624`** Boss (`83.2%`) / **`410,726`** Clear (`97.5%`; `475.6k` pack) / **`351,216`** Exp Clear (`85.5%`), `Atziri's Acuity` + `Cloak of Flame`, `Swift Interruption` (`迅速打斷`), `97/100` Sp, `14.91D <= 15.0D` known (`24.99D <= 25D` prov), **`162.28` fun (`6/7`)**, **`12,750.86`** WS2 / **`12,623.65`** WS1 live PoB2 EHP. **Chase (`10/10` skills):** **`2,753,921`** Boss (**`3,834,243`** steady-state) / **`1,075,270`** Clear (`1,189.9k` pack) / **`1,431,612`** Exp Clear, `Lightning Coil` + `Blood Price` + `Mageblood` + `Cradle of Blood` + `Solar Amulet` (`Swift Interruption` `迅速打斷`), `Sand Scour + Perpetual Charge` (zero second 30-Glory lockout), full 3-link `War Banner`, `142/162` Sp (`hob_wb_berserk_vit2` + `Cannibalism I` `食人 I`), `28` WS2 notables, `3` sockets, `0` attr leaves, **`173.35` fun (`6/7`)**, **`23,509.39`** WS2 / **`23,509.39`** WS1 live PoB2 EHP. |

Every build subfolder under `builds/<build_id>/` includes `manifest.json`, `PRINCIPLES.md`, `stages/` (10 `.build` files), and `pob2/` (`.xml`, `.pob2.txt`, and `pob_links.json`).

> **Live `poe.ninja` Links & Offline Artifacts (`main @ 2147308`):** Both live `poe.ninja` links (`https://poe.ninja/poe2/pob/31fc0` and `https://poe.ninja/poe2/pob/31fc2`, `HTTP/2 200` verified in PR #111) match the committed local PoB2 XML (`.xml` / `.pob2.txt`) and Solved Exile `.build` packs at `main @ 2147308`. Future offline rebuilds (`sebbuild build all --no-upload`) regenerate local artifacts without refreshing `pob2/pob_links.json` until an explicit publish run (`sebbuild build <target>` without `--no-upload`).

## Unified Shared Core Architecture (`src/sebbuild_poe2/core/`)

Both builds share a unified, class-agnostic PoE2 `1.0.1` optimization, criteria, and verification core:

- **`core/exact_tree_solver.py` + `core/_exact_tree_dp.cpp`:** Exact C++17 `O(N·B)` Rooted Tree-Knapsack DP over 100% of all `4,341` reachable PoE2 1.0.1 passive nodes + smooth real-simulator log-Jacobian (`compute_smooth_stat_jacobian`) + Pareto spanning-tree sweep + union-subgraph cyclic recombination + exhaustive nonlinear local polish (`exhaustive_local_polish`) — zero manual snake-cutting rules, zero legacy `prune_dead_passive_nodes` post-hoc patching, and zero hand-filtered node lists.
- **`core/fun_comfort.py`:** Unified 3-axis two-phase contract shared identically by Monk and Master at Arms: candidates must reach `>= 75%` (`MIN_DAMAGE_FLOOR_FRAC = 0.75`) of the stage optimum independently across **Bossing** (Lv82 Pinnacle `50%` Ele / `30%` Chaos), **Clearing** (ordinary T15/T16 packs), and **Expedition Clearing** (dense Runic waves: `4.0×` HP, `1.75×` Armour, `75%` Ele Res, `50%` Chaos Res, no bosses), plus `>= 5/7` fun & comfort criteria.
- **`core/campaign_choices.py`:** Unified 7-choice PoE2 1.0+ campaign reward optimization (zero hardcoded campaign bonuses ever), PoB2 `v0.26.0` `<Config>` `<Input>` XML emission, and localized Act 2–4 quest guide formatting (`en` and `zh-TW`).
- **`core/gear_attributes.py`:** Decoupled rare gear-attribute / suffix optimization (`helm_crit`, `helm_crit+int_ring`, `int_body`, combined DEX+INT MAA profiles) and Priority-1 attribute-amulet bases (`Amber`, `Jade`, `Lapis`, `Stellar`) with resistance-safe suffix rebalancing so trees never waste points on attribute snakes when cheap gear suffixes cover requirements.
- **`core/passive_stat_bridge.py`, `core/tree_opt_helpers.py` & `core/tree_graph.py`:** Shared passive stat-key aggregation bridge, enforcement of all `15` regular `unlockConstraint` gated nodes, and 0-shorter-open-Attribute-bridge compression.

## Principles & Modeling Assumptions

Design rules and simulation assumptions are split strictly into **global** vs. **build-specific** documents:

- **[docs/BUILD_PRINCIPLES.md](docs/BUILD_PRINCIPLES.md)** — Global, archetype-agnostic PoE2 1.0.1 build design & playability principles (playstyle preservation, equal-footing ascendancy & exact global tree optimization, unified 3-axis Clearing / Expedition Clearing / Bossing criteria, Blink/Dash-first/rare-boss WS3 swap/Set II Combo-protection principles, 60-pack & fast-pack sustain floors, live PoB2 `v0.26.0` EHP floors, base 9 Skill Gem Slot + Lineage/`gemFamily` legality, 10-stage progression, whole-build budget accounting, and in-game `.build` guide standards).
- **[docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md)** — Global Modeling Assumptions & Rationale Registry auditing the C++17 Exact Global Passive-Tree DP Solver, unified 3-axis `fun_comfort` contract, unified 7-choice campaign rewards, decoupled gear-attribute suffixes, Skill Gem Slot & 90/90 Lineage/`gemFamily` legality, `Seething Ultimate Life Flask` GGPK lines, 60-pack steady-state + Lv68/75 fast-pack sustain, chronological 4-scenario `Eviscerate` + WS3 Dual Greentusk replay, Set II-only `Cyclone`, public-tech gems, PoE2 1.0.1 combat mechanics, monster/defense/leech baselines, and provisional budget disclosures across `src/sebbuild_poe2/`.
- **[docs/DATAMINE_INDEX.md](docs/DATAMINE_INDEX.md)** — Local PoE2 1.0.1 datamine, Priority-1 GGPK coverage (`BASE_SKILL_GEM_SLOTS`, 90/90 `is_lineage=True`, `gemFamily`, `15` regular `unlockConstraint` nodes, `4,341` reachable / `5,631` total passive nodes, public-tech gems, `Seething` flask lines, `Greentusk`/`Engage`, `Version_1.0.1.txt`), patch notes, mod-pool JSON, economy snapshot, and result snapshot index.
- **Per-Build `PRINCIPLES.md`:**
  - [builds/invoker_dagger_en/PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) — Monk Dagger (`invoker_dagger_en` `v10.0.0`, `31fc0`) 10/10 coherent `Acolyte of Chayula` progression, PoE2 1.0.1 & unified 3-axis results, removal of all 4 Acolyte of Chayula handicaps, exact global tree solver & equal-footing Monk ascendancy results, monotonic `Shroud Lv1`, public-tech integration, and player caution points.
  - [builds/maa_sword_zh_tw/PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) — Master at Arms Sword (`maa_sword_zh_tw` `v9.0.0`, `31fc2`) 10-stage progression, PoE2 1.0.1 & unified 3-axis results (`410,726` Late Clear, `2.75M` Chase Boss / `3.83M` steady-state / `1.43M` Exp Clear / `23,509` live PoB2 EHP), Dash-first `Eviscerate` + rare/boss-only WS3 Dual Greentusk `Engage`, deterministic Set II-only `Cyclone` Combo protection, Carn Dec 21 public-tech benchmark, official `zh-TW` label standards, and player caution points.

## Repository Layout

```text
SebBuildPOE2/
├── VERSION                   # Single-source-of-truth project SemVer (0.1.0)
├── src/sebbuild_poe2/
│   ├── cli.py                # Unified CLI (`sebbuild build|optimize|version`)
│   ├── core/                 # Shared exact_tree_solver (+ _exact_tree_dp.cpp), fun_comfort (3-axis), campaign_choices, gear_attributes, passive_stat_bridge, tree_opt_helpers, tree_parser, tree_graph, tree_audit, mechanics, gem_meta, support_families, pob_ehp, ehp_gate, stage_pack, progression, jewel_engine, export_helpers, validators
│   ├── invoker/              # Monk Dagger discrete-event sim (+ C++17 accel), items, equal-footing optimizer, and 10-stage builder
│   └── maa_sword/            # Master at Arms Sword 48-cycle engine (+ C++17 accel), items, optimizer, and 10-stage builder
├── data/
│   ├── reference/            # 1.0.1 tree-1.0.0.json (5,631 nodes), poe2db_tree_1.0_us.json, .build schema, 1.0.0–1.0.1 patch notes
│   ├── poe2db_1.0/           # 539 verbatim PoE2DB 1.0/1.0.1 .txt dumps, 2 market/currency JSONs, 33 mods_json/ tables
│   └── results/              # Audited simulator & optimizer snapshots (invoker_results.json, maa_sword_results.json)
├── builds/
│   ├── invoker_dagger_en/    # Monk Dagger v10.0.0 (English, poe.ninja 31fc0) — manifest, PRINCIPLES.md, stages/, pob2/
│   └── maa_sword_zh_tw/      # Master at Arms Sword v9.0.0 (Official zh-TW, poe.ninja 31fc2) — manifest, PRINCIPLES.md, stages/, pob2/
├── docs/
│   ├── BUILD_PRINCIPLES.md   # Global, archetype-agnostic PoE2 1.0.1 build design & playability principles
│   ├── ASSUMPTIONS.md        # Global modeling assumptions & rationale registry
│   └── DATAMINE_INDEX.md     # Local PoE2 1.0.1 datamine and reference data index
└── tests/                    # Schema, PoE2 1.0.1 datamine, exact tree solver, core unification, PoE2DB legality, 9-slot, Lineage/gemFamily, unlockConstraint, topology, 3-axis fun-comfort, PoB EHP, and determinism tests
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
