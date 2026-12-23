# SebBuildPOE2

> **Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0`

Open-source **Path of Exile 2 (1.0)** discrete-event combat simulators, exact global C++17 passive tree & jewel optimizers, two-phase fun & comfort selectors, and 10-stage in-game BuildPlanner (`.build`) + PoB2 XML generators.

Every gem ID, support legality check (including 90/90 GGPK `is_lineage=True` character-wide `Limit: 1` and per-skill `gemFamily` exclusion), base 9 Skill Gem Slot cap, rare affix roll, passive node stat (across all `4,282` reachable PoE2 1.0 passive nodes, including all `15` regular `unlockConstraint` gated nodes), 7-choice campaign reward, weapon/armour base, flask affix, and combat formula is validated directly against verbatim PoE2 1.0 datamines (`data/reference/` and `data/poe2db_1.0/`), upstream GGPK tables, and headless PoB2 `v0.26.0` live EHP verification.

## Versioning

SebBuildPOE2 tracks two independent SemVer lines:

- **Project Version** (`VERSION`, currently `v0.1.0`): single-source project version used by packaging (`pyproject.toml`), the shared simulator & exact-solver engine (`src/sebbuild_poe2/core/`), CLI, schemas, and docs.
- **Per-Build Versions** (`builds/<build_id>/manifest.json`): independent SemVer metadata for each 10-stage build pack under `builds/<build_id>/`, with live `poe.ninja` links tracked in `pob2/pob_links.json`.

Run `sebbuild --version` to print the project version, or `sebbuild version` to print both the project version and every build's manifest summary.

## Included Builds

| Build | Build ID | Version | Lang | Stages | Principles & Assumptions | Summary (`main @ 4cfd836`) |
|---|---|---|---|---|---|---|
| **Monk Dagger** (`Monk`: `Acolyte of Chayula` Acts 1–Mid & Chase, `Invoker` Late) | `invoker_dagger_en` | `v10.0.0` | `en` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) | Live published on [poe.ninja (`31c67`)](https://poe.ninja/poe2/pob/31c67); optimized via the shared C++17 Exact Global Passive-Tree DP Solver over all `4,282` reachable nodes with equal-footing Monk ascendancy search (all 4 Acolyte of Chayula handicaps removed). Coherent `Acolyte of Chayula` Acts 1–6 (`0/2/4/4/4/6` asc pts, `Withering Disintegration` in Act 4, `0` respec Acts 1→6, `0` travel flips Act 1→Mid, `0` shorter open Attribute bridges, `0` attr leaves, monotonic `Shroud Lv1`, `<= 9` socketed skill gem slots + free Ascendancy skills, `0` Blink, `0` OOM across 60-pack steady-state & Lv68/75/79/82). **Early (`Acolyte`):** `1,395,954` boss / `112,220` clear / `5,874` pool (`23/98` attr, `0` leaves, `4.26D <= 5D` prov). **Mid (`Acolyte`):** `5,545,253` boss / `172,825` clear / `6,207` pool, 3-link `Blade of Night` + 4-link `Archon of Chayula` (`26/108` attr, `0` leaves, `5.989D <= 6.0D` prov). **Late (`Invoker`, `25D` cap):** `10,586,855` boss (`76.7%`) / `644,818` clear (`80.5%`), `6,818` pool, `227/234` Sp (`Grim Bargain` + `Ele Conflux` + `Mana Remnants` + `Blasphemy(EW)`), `9/9` socketed, `0` Efficiency supports, `24/118` attr (`0` leaves), `24.58D <= 25D` prov, **`33,147.10`** live PoB2 EHP. **Chase (`CI Acolyte of Chayula` + `Original Sin` + `Withering Disintegration` + `Whirling Blades` + `Blade Vortex`):** **`35,524,904`** boss (`80.3%` of `44.26M` pure-Boss peak) / **`1,329,393`** clear (`77.6%` of `1.71M` peak), **`8,074`** CI ES pool, `141/145` Sp (`Grim Bargain` + `Withering Presence` + `Mana Remnants` + free `Herald/Archon/ItB`), `9/9` socketed, **`21/121` attr** (down from 39, `0` leaves), **`182.98` fun (`7/7`)**, **`36,598.80`** live PoB2 EHP — beating Chase Invoker (`27.99M` / `1.03M` / `179.87`) and Martial Artist (`12.44M` / `738k` / `164.36`) on every axis. |
| **Master at Arms Sword** (`Duelist` / `Master at Arms`, `Duelist1`) | `maa_sword_zh_tw` | `v9.0.0` | `zh-TW` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) | Live published on [poe.ninja (`31c68`)](https://poe.ninja/poe2/pob/31c68); coherent Master at Arms across all 10 stages via the shared C++17 Exact Global Passive-Tree DP Solver, unified 7-choice campaign optimizer, and decoupled DEX+INT gear-attribute profiles; legal skill gem slots (`6/6/8/9/9/9/9/9/10/10`: Act 1 `6/9` socketed + free default `Sword Slash` = `7` skills with `Rending Dash`, `0` Unset Rings Acts 1–Mid, `1` honest `Unset Ring` `潛能之戒` Late & Chase); Acts 1–4 `Perforate` → Acts 5–6 stun-safe `Worldcutter`; Acts 3–Mid `Cyclone` → Late & Chase Dash-first teleporting **`Eviscerate`** (`eng_casts == 0` on ordinary packs, chronological WS3 Dual Greentusk `Engage` on `tough_rare` (`3` casts) & bosses for `4.0s` / `3.75s` usable Parried, deterministic Set II-only `Cyclone` binding preventing Combo wipes); `0` Blink, `0` Attribute bridges across all 10 stages, `0` attr leaves, `0` travel flips across all 9 transitions (`2/10` Act 6→Early, `0/10` Early→Mid). **Late:** `987,355` Std / `964,682` Exp (`78.6%` boss ratio) / `400,498` clear (`76.8%` clear ratio; `463,800` pack clear), `Atziri's Acuity` + `Cloak of Flame`, `97/100` Sp, `10/10` slots, `14.91D <= 15.0D` known (`24.99D <= 25D` prov), **`159.73` fun (`6/7`, +10.27)**, **`12,750.86`** WS2 / **`12,623.65`** WS1 live PoB2 EHP. **Chase:** **`2,144,749`** `std_eff_dps_32m` / **`2,173,146`** `exp_eff_dps_32m` (**`3,198,815`** `exp_steady_state_dps`, +7.0%) / **`887,068`** clear (`981,619` pack clear), `Lightning Coil` + rare `Solar Amulet` (`Tempered Defences` `緩和防禦`), `97/162` Sp (`Herald of Blood + War Banner + Vitality II`, no Berserk drain), `10/10` slots, `29` WS2 notables, `3` sockets, `0` attr leaves, **`175.90` fun (`6/7`)**, **`32,235.98`** WS2 / **`27,745.50`** WS1 live PoB2 EHP. |

Every build subfolder under `builds/<build_id>/` includes `manifest.json`, `PRINCIPLES.md`, `stages/` (10 `.build` files), and `pob2/` (`.xml`, `.pob2.txt`, and `pob_links.json`).

> **Live `poe.ninja` Links & Offline Artifacts (`main @ 4cfd836`):** Both live `poe.ninja` links (`https://poe.ninja/poe2/pob/31c67` and `https://poe.ninja/poe2/pob/31c68`, `HTTP/2 200` verified in PR #105) match the committed local PoB2 XML (`.xml` / `.pob2.txt`) and Solved Exile `.build` packs at `main @ 4cfd836`. Future offline rebuilds (`sebbuild build all --no-upload`) regenerate local artifacts without refreshing `pob2/pob_links.json` until an explicit publish run (`sebbuild build <target>` without `--no-upload`).

## Unified Shared Core Architecture (`src/sebbuild_poe2/core/`)

Since `main @ 4cfd836` (PR #99–#105), both builds run on a unified, class-agnostic optimization and verification core:

- **`core/exact_tree_solver.py` + `core/_exact_tree_dp.cpp`:** Exact C++17 `O(N·B)` Rooted Tree-Knapsack DP over 100% of all `4,282` reachable PoE2 1.0 passive nodes + smooth real-simulator log-Jacobian (`compute_smooth_stat_jacobian`) + Pareto spanning-tree sweep + union-subgraph cyclic recombination + exhaustive nonlinear local polish (`exhaustive_local_polish`) — zero manual snake-cutting rules and zero hand-filtered node lists.
- **`core/campaign_choices.py`:** Unified 7-choice PoE2 1.0 campaign reward optimization (zero hardcoded campaign bonuses ever), PoB2 `v0.26.0` `<Config>` `<Input>` XML emission, and localized Act 2–4 quest guide formatting (`en` and `zh-TW`).
- **`core/gear_attributes.py`:** Decoupled rare gear-attribute / suffix optimization (`helm_crit`, `helm_ruin+int_amulet`, `int_body`, combined DEX+INT MAA profiles) and Priority-1 attribute-amulet bases (`Amber`, `Jade`, `Lapis`, `Stellar`) with resistance-safe suffix rebalancing so trees never waste points on attribute snakes when cheap gear suffixes cover requirements.
- **`core/passive_stat_bridge.py`, `core/tree_opt_helpers.py` & `core/tree_graph.py`:** Shared passive stat-key aggregation bridge, enforcement of all `15` regular `unlockConstraint` gated nodes, and 0-shorter-open-Attribute-bridge compression.

## Principles & Modeling Assumptions

Design rules and simulation assumptions are split strictly into **global** vs. **build-specific** documents:

- **[docs/BUILD_PRINCIPLES.md](docs/BUILD_PRINCIPLES.md)** — Global, archetype-agnostic PoE2 1.0 build design & playability principles (playstyle preservation, equal-footing ascendancy & exact global tree optimization, Blink/Dash-first/rare-boss WS3 swap/Set II Combo-protection principles, 60-pack & fast-pack sustain floors, live PoB2 `v0.26.0` EHP floors, base 9 Skill Gem Slot + Lineage/`gemFamily` legality, 10-stage progression, whole-build budget accounting, and in-game `.build` guide standards).
- **[docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md)** — Global Modeling Assumptions & Rationale Registry auditing the C++17 Exact Global Passive-Tree DP Solver, unified 7-choice campaign rewards, decoupled gear-attribute suffixes, Skill Gem Slot & 90/90 Lineage/`gemFamily` legality, `Seething Ultimate Life Flask` GGPK lines, two-phase fun & comfort scoring, 60-pack steady-state + Lv68/75 fast-pack sustain, chronological 4-scenario `Eviscerate` + WS3 Dual Greentusk replay, Set II-only `Cyclone` + `Rageforged II` fresh-channel fallback, public-tech gems, combat mechanics, monster/defense/leech baselines, and provisional budget disclosures across `src/sebbuild_poe2/`.
- **[docs/DATAMINE_INDEX.md](docs/DATAMINE_INDEX.md)** — Local PoE2 1.0 datamine, Priority-1 GGPK coverage (`BASE_SKILL_GEM_SLOTS`, 90/90 `is_lineage=True`, `gemFamily`, `15` regular `unlockConstraint` nodes, `4,282` reachable passive nodes, public-tech gems, `Seething` flask lines, `Greentusk`/`Engage`), patch notes, mod-pool JSON, economy snapshot, and result snapshot index.
- **Per-Build `PRINCIPLES.md`:**
  - [builds/invoker_dagger_en/PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) — Monk Dagger (`invoker_dagger_en` `v10.0.0`) 10-stage progression (`Acolyte of Chayula` Acts 1–Mid & CI Chase, `Invoker` Late), removal of all 4 Acolyte of Chayula handicaps, exact global tree solver & equal-footing Monk ascendancy results, monotonic `Shroud Lv1`, public-tech integration, and player caution points.
  - [builds/maa_sword_zh_tw/PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) — Master at Arms Sword (`maa_sword_zh_tw` `v9.0.0`) 10-stage progression, exact global tree solver gains (`159.73` Late / `175.90` Chase fun, `32,235.98` Chase WS2 live PoB2 EHP), Dash-first `Eviscerate` + rare/boss-only WS3 Dual Greentusk `Engage`, deterministic Set II-only `Cyclone` Combo protection, Carn Dec 21 public-tech benchmark, official `zh-TW` label standards, and player caution points.

## Repository Layout

```text
SebBuildPOE2/
├── VERSION                   # Single-source-of-truth project SemVer (0.1.0)
├── src/sebbuild_poe2/
│   ├── cli.py                # Unified CLI (`sebbuild build|optimize|version`)
│   ├── core/                 # Shared exact_tree_solver (+ _exact_tree_dp.cpp), campaign_choices, gear_attributes, passive_stat_bridge, tree_opt_helpers, tree_parser, tree_graph, tree_audit, mechanics, gem_meta, support_families, fun_comfort, pob_ehp, ehp_gate, stage_pack, progression, jewel_engine, export_helpers, validators
│   ├── invoker/              # Monk Dagger discrete-event sim (+ C++17 accel), items, equal-footing optimizer, and 10-stage builder
│   └── maa_sword/            # Master at Arms Sword 48-cycle engine (+ C++17 accel), items, optimizer, and 10-stage builder
├── data/
│   ├── reference/            # tree-1.0.0.json, poe2db_tree_1.0_us.json, .build schema, 1.0.0–1.0.0c patch notes
│   ├── poe2db_1.0/           # 522 verbatim PoE2DB 1.0 .txt dumps, 2 market/currency JSONs, 33 mods_json/ tables
│   └── results/              # Audited simulator & optimizer snapshots (invoker_results.json, maa_sword_results.json)
├── builds/
│   ├── invoker_dagger_en/    # Monk Dagger v10.0.0 (English, poe.ninja 31c67) — manifest, PRINCIPLES.md, stages/, pob2/
│   └── maa_sword_zh_tw/      # Master at Arms Sword v9.0.0 (Official zh-TW, poe.ninja 31c68) — manifest, PRINCIPLES.md, stages/, pob2/
├── docs/
│   ├── BUILD_PRINCIPLES.md   # Global, archetype-agnostic PoE2 1.0 build design & playability principles
│   ├── ASSUMPTIONS.md        # Global modeling assumptions & rationale registry
│   └── DATAMINE_INDEX.md     # Local PoE2 1.0 datamine and reference data index
└── tests/                    # Schema, exact tree solver, core unification, PoE2DB legality, 9-slot, Lineage/gemFamily, unlockConstraint, topology, fun-comfort, PoB EHP, and determinism tests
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
