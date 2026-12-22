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

| Build | Build ID | Version | Lang | Stages | Principles & Assumptions | Summary (`main @ 5521a76`) |
|---|---|---|---|---|---|---|
| **Invoker Dagger** (`Monk` / `Invoker`, `Monk2`) | `invoker_dagger_en` | `v10.0.0` | `en` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/invoker_dagger_en/PRINCIPLES.md) | Coherent Invoker across all 10 stages ([poe.ninja](https://poe.ninja/poe2/pob/31327)); monotonic **`Shroud Lv1`** across all 10 stages; `<= 8` endgame skill gem slots (`6/5/6/7/7/6` campaign, `8/6/8/8` endgame, `0` Unset Rings; Ascendancy & `Belmund's Bane` item-granted `Batwing Brume` free, `0` headless PoB2 warnings); wide `Blade of Night` + `Grasp of Darkness` (`5.17m` Early–Late / `5.07m` Chase, canonical 3-layout `45/25/30` `swings_per_pack` Late `2.70` / Chase `1.90`); `Shadow Assault` + `Eclipse` bossing (`Whispers of the Damned` omitted: `3` boss buttons Early/Late, `4` Mid/Chase); `Mana Remnants` + `Blazing Critical` with `0` OOM across 60-pack steady-state & Lv68/75/79/82 (`>= 50%` clear min mana: Early `93.9%`, Mid `63.8%`, Late `62.3%`, Chase `85.1%`); `0` Blink (0-CD Dodge Roll), `0` fake `CoC Comet`, `0` travel flips Acts 1–Mid. **Mid:** `1.80M` boss / `152.0k` clear (`5.93D <= 6D` prov). **Late:** `4,112,964` boss (`79.3%`) / `566,898` clear (`75.4%`), `227/234` Sp (`Grim Bargain` + `Ele Conflux` + `Mana Remnants` + `Blasphemy(EW)`), `8/9` slots, `0` Efficiency supports, `24.38D <= 25D` prov, `26,155.0` live PoB2 EHP. **Chase:** `12,515,335` boss (`75.1%`) / `689,492` clear (`80.6%`), `242/243` Sp (`Grim Bargain` + `Herald of Thunder` + `Ele Conflux` + `Mana Remnants`), `8/9` slots, `6/7` fun (`181.68`), `24,308.9` live PoB2 EHP. |
| **Master at Arms Sword** (`Duelist` / `Master at Arms`, `Duelist1`) | `maa_sword_zh_tw` | `v9.0.0` | `zh-TW` | 10 (Acts 1–6 + Early / Mid / Late / Chase) | [PRINCIPLES.md](builds/maa_sword_zh_tw/PRINCIPLES.md) | Coherent Master at Arms across all 10 stages ([poe.ninja](https://poe.ninja/poe2/pob/31328)); legal skill gem slots (`6/6/8/9/9/9/9/9/10/10`: Act 1 `6/9` socketed + free default `Sword Slash` = `7` skills with `Rending Dash` (unlocks at char Lv14, exported Act 1 gem Lv5), `0` Unset Rings Acts 1–Mid, `1` honest `Unset Ring` `潛能之戒` Late & Chase); Acts 1–4 `Perforate` → Acts 5–6 stun-safe `Worldcutter` (`Cyclone` `[Mobility, Momentum, Rage III, Pin]` in Acts 5–6); Acts 3–Mid `Cyclone` → Late & Chase Dash-first teleporting **`Eviscerate`** (`Rending Dash` restored on Late, `Slicing Winds` removed, `eng_casts == 0` on ordinary packs, chronological WS3 Dual Greentusk `Engage` on tough rares (`3` casts) & bosses for `4.0s` / `3.75s` usable Parried, deterministic Set II-only `Cyclone` binding preventing Combo wipes); `0` Blink, `0` travel flips across all 9 transitions (`0/10` respec Act 6→Early & Early→Mid). **Late:** `1,095,063` Std (`82.8%`) / `1,053,003` Exp (`82.7%`) boss / `463,533` clear (`100.0%`), `97/100` Sp, `10/10` slots, `14.85D <= 15.0D` known (`24.97D <= 25D` prov), `12,729.4` WS2 / `12,598.7` WS1 live PoB2 EHP. **Chase:** `2,134,613` Std (`77.1%`) / `2,154,848` Exp (`76.7%`) boss / `854,942` clear (`79.5%`), `97/162` Sp (`Herald of Blood + War Banner + Vitality II`, no Berserk drain), `10/10` slots, `6/7` fun (`166.53`), `19,915.6` WS2 / `19,981.5` WS1 live PoB2 EHP. |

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
│   ├── core/                 # Shared mechanics, gem_meta, support_families, fun_comfort, pob_ehp, progression, jewel_engine, export_helpers, validators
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
