# SebBuildPOE2

> **Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0`

Open-source **Path of Exile 2 (1.0)** discrete-event combat simulators, passive tree & jewel optimizers, two-phase fun & comfort selectors, and 10-stage in-game BuildPlanner (`.build`) + PoB2 XML generators.

Every gem ID, support legality check (including 90/90 GGPK `is_lineage=True` character-wide `Limit: 1` and per-skill `gemFamily` exclusion), base 9 Skill Gem Slot cap, rare affix roll, passive node stat, weapon/armour base, flask affix, and combat formula is validated directly against verbatim PoE2 1.0 datamines (`data/reference/` and `data/poe2db_1.0/`), upstream GGPK tables, and headless PoB2 `v0.26.0` live EHP verification.

## Versioning

SebBuildPOE2 tracks two independent SemVer lines:

- **Project Version** (`VERSION`, currently `v0.1.0`): single-source project version used by packaging (`pyproject.toml`), the shared simulator engine (`src/sebbuild_poe2/core/`), CLI, schemas, and docs.
- **Per-Build Versions** (`builds/<build_id>/manifest.json`): independent SemVer metadata for each 10-stage build pack under `builds/<build_id>/`, with `poe.ninja` links tracked in `pob2/pob_links.json`.

Run `sebbuild --version` to print the project version, or `sebbuild version` to print both the project version and every build's manifest summary.

## Included Builds

| Build | Build ID | Version | Lang | Stages | Principles & Assumptions | Summary (`main @ 3975888`) |
|---|---|---|---|---|---|---|
| **Invoker Dagger** (`Monk` / `Invoker`, `Monk2`) | `invoker_dagger_en` | `v10.0.0` | `en` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) | Coherent Invoker across all 10 stages ([poe.ninja](https://poe.ninja/poe2/pob/317b9)); Shade Ambushing mechanic modeled bit-exact (Python == C++17) + Priority-1 Flat Lightning on non-leech `triple_ele` Gloves/Rings; monotonic **`Shroud Lv1`** across all 10 stages; `<= 9` endgame skill gem slots (`6/5/7/7/7/6` campaign, `8/6/9/9` endgame, `0` Unset Rings; Ascendancy & `Belmund's Bane` item-granted `Batwing Brume` free, `0` headless PoB2 warnings); wide `Blade of Night` + `Grasp of Darkness` (Late `2.55` / Chase `1.60` `swings_per_pack`; Late adopts `Ancestral Call II`); `Shadow Assault` + `Eclipse` + `Whirling Blades` Glory battery (`60.4%` Late / `59.2%` Chase Eclipse uptime; `3` boss buttons Early, `4` Mid/Late/Chase); `Mana Remnants` + `Blazing Critical` + `Volatile Shades` with `0` OOM across 60-pack steady-state & Lv68/75/79/82 (`>= 50%` clear min mana: Early `64.6%`, Mid `60.0%`, Late `62.8%`, Chase `88.6%`); `0` Blink, `0` fake `CoC Comet`, `0` Attribute bridges across all 10 stages, `0` travel flips Acts 1–Mid. **Mid:** `2.96M` boss / `182.4k` clear (`5.93D <= 6D` prov). **Late:** `8,704,038` boss (`76.5%`) / `610,844` clear (`85.7%`), `227/234` Sp (`Grim Bargain` + `Ele Conflux` + `Mana Remnants` + `Blasphemy(EW)`), `9/9` slots, `0` Efficiency supports, `24.69D <= 25D` prov, `24,641.7` live PoB2 EHP. **Chase:** `23,734,795` boss (`76.2%`) / `759,426` clear (`82.4%`), `242/243` Sp (`Grim Bargain` + `Herald of Thunder` + `Ele Conflux` + `Mana Remnants`), `9/9` slots, `6/7` fun (`178.25`), `24,308.9` live PoB2 EHP. |
| **Master at Arms Sword** (`Duelist` / `Master at Arms`, `Duelist1`) | `maa_sword_zh_tw` | `v9.0.0` | `zh-TW` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) | Coherent Master at Arms across all 10 stages ([poe.ninja](https://poe.ninja/poe2/pob/317c9)); legal skill gem slots (`6/6/8/9/9/9/9/9/10/10`: Act 1 `6/9` socketed + free default `Sword Slash` = `7` skills with `Rending Dash` (char Lv14 / gem Lv5), `0` Unset Rings Acts 1–Mid, `1` honest `Unset Ring` `潛能之戒` Late & Chase); Acts 1–4 `Perforate` → Acts 5–6 stun-safe `Worldcutter` (`Cyclone` `[Mobility, Momentum, Rage III, Pin]` in Acts 5–6); Acts 3–Mid `Cyclone` → Late & Chase Dash-first teleporting **`Eviscerate`** (`eng_casts == 0` on ordinary packs, chronological WS3 Dual Greentusk `Engage` on tough rares (`3` casts) & bosses for `4.0s` / `3.75s` usable Parried, deterministic Set II-only `Cyclone` binding preventing Combo wipes); `0` Blink, `0` Attribute bridges across all 10 stages, `0` travel flips across all 9 transitions (`2/10` Act 6→Early, `0/10` Early→Mid). **Late:** `1,095,063` Std (`82.8%`) / `1,053,003` Exp (`82.7%`) boss / `463,533` clear (`94.4%`), `97/100` Sp, `10/10` slots, `14.85D <= 15.0D` known (`24.97D <= 25D` prov), `12,729.4` WS2 / `12,598.7` WS1 live PoB2 EHP. **Chase:** `2,114,947` Std (`77.1%`) / `2,145,541` Exp (`75.6%`) boss / `846,813` clear (`79.0%`), `Lightning Coil` + `Tempered Defences` (`緩和防禦`), `97/162` Sp (`Herald of Blood + War Banner + Vitality II`, no Berserk drain), `10/10` slots, `6/7` fun (`169.37`), `26,903.2` WS2 / `24,332.0` WS1 live PoB2 EHP. |

Every build subfolder under `builds/<build_id>/` includes `manifest.json`, `PRINCIPLES.md`, `stages/` (10 `.build` files), and `pob2/` (`.xml`, `.pob2.txt`, and `pob_links.json`).

> **Offline Artifacts & `poe.ninja` Links Caution:** Local PoB2 XML (`.xml` / `.pob2.txt`) and Solved Exile `.build` packs in `builds/<build_id>/` are regenerated and verified offline (`sebbuild build all --no-upload`). `pob2/pob_links.json` URLs are only refreshed on an explicit publish run (`sebbuild build <target>` without `--no-upload`) and may lag behind recent offline commits until republished—always import the local `.pob2.txt` or `.xml` when you want the exact committed revision.

## Principles & Modeling Assumptions

Design rules and simulation assumptions are split strictly into **global** vs. **build-specific** documents:

- **[docs/BUILD_PRINCIPLES.md](docs/BUILD_PRINCIPLES.md)** — Global, archetype-agnostic PoE2 1.0 build design & playability principles (playstyle preservation, Blink/Dash-first/rare-boss WS3 swap/Set II Combo-protection principles, 60-pack & fast-pack sustain floors, live PoB2 `v0.26.0` EHP floors, base 9 Skill Gem Slot + Lineage/`gemFamily` legality, 10-stage progression, whole-build budget accounting, and in-game `.build` guide standards).
- **[docs/ASSUMPTIONS.md](docs/ASSUMPTIONS.md)** — Global Modeling Assumptions & Rationale Registry auditing Skill Gem Slot & 90/90 Lineage/`gemFamily` legality, `Seething Ultimate Life Flask` GGPK lines, two-phase fun & comfort scoring, 60-pack steady-state + Lv68/75 fast-pack sustain, chronological 4-scenario `Eviscerate` + WS3 Dual Greentusk replay, Set II-only `Cyclone` + `Rageforged II` fresh-channel fallback, public-tech gems (`Mana Remnants`, `Blazing Critical`, `Ancestral Call II`, `Volatile Shades`), combat mechanics, monster/defense/leech baselines, and provisional budget disclosures across `src/sebbuild_poe2/`.
- **[docs/DATAMINE_INDEX.md](docs/DATAMINE_INDEX.md)** — Local PoE2 1.0 datamine, Priority-1 GGPK coverage (`BASE_SKILL_GEM_SLOTS`, 90/90 `is_lineage=True`, `gemFamily`, public-tech gems, `Seething` flask lines, `Greentusk`/`Engage`), patch notes, mod-pool JSON, economy snapshot, and result snapshot index.
- **Per-Build `PRINCIPLES.md`:**
  - [builds/invoker_dagger_en/PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) — Invoker Dagger 10-stage progression, monotonic `Shroud Lv1`, `Mana Remnants` / `Blazing Critical` / `Ancestral Call II` / `Volatile Shades` public-tech benchmarks, Invoker vs. Acolyte of Chayula vs. Martial Artist head-to-head results, 10-stage playfeel fixes, and player caution points.
  - [builds/maa_sword_zh_tw/PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) — Master at Arms Sword 10-stage progression, Dash-first `Eviscerate` + rare/boss-only WS3 Dual Greentusk `Engage`, deterministic Set II-only `Cyclone` Combo protection, Carn Dec 21 public-tech benchmark, `Eviscerate` vs. `Cyclone` vs. `Infernal Step` comparison, official `zh-TW` label standards, and player caution points.

## Repository Layout

```text
SebBuildPOE2/
├── VERSION                   # Single-source-of-truth project SemVer (0.1.0)
├── src/sebbuild_poe2/
│   ├── cli.py                # Unified CLI (`sebbuild build|optimize|version`)
│   ├── core/                 # Shared mechanics, gem_meta, support_families, fun_comfort, pob_ehp, ehp_gate, stage_pack, progression, tree_audit, tree_opt_helpers, jewel_engine, export_helpers, validators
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
└── tests/                    # Schema, PoE2DB legality, 9-slot, Lineage/gemFamily, topology, fun-comfort, PoB EHP, and determinism tests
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
