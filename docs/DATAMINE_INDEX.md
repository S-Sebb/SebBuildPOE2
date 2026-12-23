# PoE2 1.0 Local Datamine & Reference Data Index

> **SebBuildPOE2 Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Inventory Audited Against:** `origin/main @ 4cfd836`

Index of all verbatim Path of Exile 2 `1.0` datamines, Priority-1 GGPK coverage in `core/gem_meta.py` / `core/support_families.py` / `core/campaign_choices.py` / `core/gear_attributes.py` / `core/export_helpers.py`, passive tree JSONs (`4,282` reachable regular nodes & `15` regular `unlockConstraint` gated nodes), patch notes, mod-pool tables, economy snapshots, `.build` schema, audited result snapshots, and shared Python/C++17 tooling in this repository.

---

## 1. Project & Build Documentation
- [README.md](../README.md) — Project overview, finalized `main @ 4cfd836` 10-stage build summaries (`invoker_dagger_en` [`31c67`](https://poe.ninja/poe2/pob/31c67) + `maa_sword_zh_tw` [`31c68`](https://poe.ninja/poe2/pob/31c68)), unified shared core architecture, CLI usage, and live/offline publishing note.
- [BUILD_PRINCIPLES.md](BUILD_PRINCIPLES.md) — Global PoE2 1.0 build design, equal-footing ascendancy & exact global tree optimization, Dash-first/rare-boss WS3 swap & Set II Combo-protection principles, 60-pack & fast-pack sustain floors, live PoB2 `v0.26.0` EHP floors, base 9 Skill Gem Slot + 90/90 Lineage/`gemFamily` legality, 10-stage progression, whole-build budget standards, and in-game `.build` guide rules.
- [ASSUMPTIONS.md](ASSUMPTIONS.md) — Global modeling assumptions registry (C++17 Exact Global Passive-Tree DP Solver, unified 7-choice campaign rewards, decoupled gear-attribute suffixes, `15` regular `unlockConstraint` nodes, `BASE_SKILL_GEM_SLOTS = 9`, 90/90 `is_lineage=True`, `gemFamily`, `Seething Ultimate Life Flask` GGPK lines, `fun_comfort`, 60-pack steady-state + Lv68/75 fast-pack sustain, chronological 4-scenario `Eviscerate` + WS3 Dual Greentusk replay, Set II-only `Cyclone` + `Rageforged II` fresh-channel fallback, public-tech gems, monster/leech baselines, verified 3-Liquid-Emotion anoint pricing, and provisional budget disclosures).
- [Monk Dagger PRINCIPLES.md](../builds/invoker_dagger_en/PRINCIPLES.md) — `invoker_dagger_en` (`v10.0.0`, `en`, `poe.ninja/poe2/pob/31c67`) finalized 10-stage build notes, equal-footing Monk ascendancy results (`Acolyte of Chayula` Acts 1–Mid & CI Chase, `Invoker` Late), removal of all 4 Acolyte handicaps, monotonic `Shroud Lv1`, public-tech integration, and caution points.
- [Master at Arms Sword PRINCIPLES.md](../builds/maa_sword_zh_tw/PRINCIPLES.md) — `maa_sword_zh_tw` (`v9.0.0`, `zh-TW`, `poe.ninja/poe2/pob/31c68`) finalized 10-stage build notes, exact global tree solver gains, Dash-first `Eviscerate` + rare/boss-only WS3 Dual Greentusk `Engage`, deterministic Set II-only `Cyclone` binding, Carn Dec 21 public-tech benchmark, clear-skill comparisons, and caution points.

---

## 2. Reference Trees, Patch Notes, Economy Snapshot & Schema
- [tree-1.0.0.json](../data/reference/tree-1.0.0.json) (`5.1 MB`) — Full PoE2 `1.0.0` passive tree with coordinates, `nodes` (`4,282` reachable regular nodes for Monk/Duelist; `15` regular non-ascendancy `unlockConstraint` gated nodes), `groups`, `classes`, `overridePairs`, `skillOverrides`, exact 3-Liquid-Emotion notable `recipe` lists, and all 1.0 Ascendancies (`Monk` / `Invoker` / `Acolyte of Chayula` / `Martial Artist`, `Duelist` / `Master at Arms` / `Knight`, etc.).
- [poe2db_tree_1.0_us.json](../data/reference/poe2db_tree_1.0_us.json) (`5.3 MB`) — PoE2DB `1.0.0` node-hash-to-string-ID mapping used to generate `.build` passive IDs and verify PoE2DB binary tree URLs.
- [poe2-build.schema.json](../data/reference/poe2-build.schema.json) (`8.6 KB`) — Draft 2020-12 JSON schema for validating official PoE2 in-game `.build` files.
- [economy_snapshot_2026_12_18.json](../src/sebbuild_poe2/invoker/economy_snapshot_2026_12_18.json) — Committed `Conquerors of Wraeclast` (`2026-12-18`) exchange snapshot paired with `tree-1.0.0.json` for verified 3-Liquid-Emotion Amulet Anoint pricing (`invoker/budget.py:41,208-212`), uncut gems, augments, and Lineage supports.
- **Official PoE2 `1.0` Patch Notes (`data/reference/patch_notes/` — 3 files):**
  - [Version_1.0.0.txt](../data/reference/patch_notes/Version_1.0.0.txt) (`1.0.0` release notes; includes passive-tree Armour Break removal at `L808,1130`)
  - [Version_1.0.0b.txt](../data/reference/patch_notes/Version_1.0.0b.txt) (`1.0.0b` hotfix/patch notes)
  - [Version_1.0.0c.txt](../data/reference/patch_notes/Version_1.0.0c.txt) (`1.0.0c` patch notes)

---

## 3. Verbatim PoE2DB 1.0 Dumps (`data/poe2db_1.0/`) & Priority-1 GGPK Tables

Inventory at `main @ 4cfd836`: **`522` `.txt` datamine pages** + **`2` JSON market/currency tables** + **`33` raw mod-pool JSON tables** in `data/poe2db_1.0/mods_json/`.

- **Priority-1 GGPK Coverage Embedded in `src/sebbuild_poe2/core/`:**
  - **7-Choice Campaign Quest Rewards (`Data/QuestRewards.lua`) & Attribute Amulets (`Data/Bases/amulet.lua`):** `core/campaign_choices.py:55-74,219,302` emits exact PoB2 `v0.26.0` `<Config>` `<Input>` quest lines; `core/gear_attributes.py:42,105` defines Priority-1 `Amber`, `Jade`, `Lapis`, and `Stellar` Amulet bases.
  - **15 Regular `unlockConstraint` Gated Passive Nodes & Full `4,282`-Node Graph:** `core/tree_graph.py:48-73,127-143`, `core/exact_tree_solver.py:1-23,1130`, `core/_exact_tree_dp.cpp:1-273`, and `core/passive_stat_bridge.py` cover 100% of reachable regular nodes with strict `unlockConstraint` prerequisite enforcement.
  - **Base 9 Skill Gem Slots (`BASE_SKILL_GEM_SLOTS = 9`):** `core/gem_meta.py:457,3184-3247`, `core/validators.py:1504` (`CalcSetup.lua:1026`, `CalcPerform.lua:3946`, `Classes/SkillsTab.lua:1899-1941`; `Unset Ring` `+1` `Data/Bases/ring.lua:97`; Gemling `Augmented Flesh` `+2` `TreeData/1_0/tree.lua:58488`; item-granted XML binding `invoker/builder.py:3159-3278`).
  - **Complete 90/90 GGPK `is_lineage=True` Table & Per-Skill `gemFamily` Exclusion:** `_GGPK_LINEAGE_SUPPORTS` (`core/gem_meta.py:158,1151,2571-2669`, covering all 90 PoE2 1.0 Lineage supports including those missing a PoE2DB `Lineage` header tag such as `Bhatair's Vengeance`, `Zarokh's Revolt`, and `Lundara's Gale`) enforcing character-wide `Limit: 1` per distinct Lineage name (`core/validators.py:689,736-737,801`), paired with GGPK per-skill `gemFamily` mutual exclusion (`core/support_families.py:5-6`, `core/validators.py:715,738,791`).
  - **Public-Tech & Lineage Gem Metadata / Skill-Type Rules:**
    - `Mana Remnants` (`core/gem_meta.py:1661`, plus all 17+3 GGPK remnant/utility support rules), `Blazing Critical` (`core/gem_meta.py:2155`, `sup_int.lua`), `Meginord's Pride` (`core/gem_meta.py:2254`), `Heightened Charges` (`core/gem_meta.py:2286`), `Ancestral Call II` (`core/gem_meta.py:2340`, `sup_str.lua`, `50%` echo damage to up to 2 other enemies).
    - `Oisin's Oath` (`core/gem_meta.py:2453`, `Gems.lua:637-653`, `sup_int.lua:7442-7471`), `Zerphi's Infamy` (`core/gem_meta.py:2475`, `sup_str.lua:8916-8959`), `Uruk's Smelting` (`core/gem_meta.py:2499`, `sup_str.lua:8418-8454`, unrestricted type rules), `Breachlord's Rift` (`core/gem_meta.py:2520`, `other.lua:2998-3040`, requires `Hit`), and `Blood Rage` level/CD/Life tables (`act_str.lua` `BloodRagePlayer`).
  - **`Greentusk` / `Engage` & `Seething Ultimate Life Flask` GGPK Lines:**
    - Dual `Greentusk` (`maa_sword/items_v4.py`, `maa_sword/engine.py:7056-7171`, `Engage.txt`) — `4.0s` Global `Parried` (`2.0s` base `Keywords.txt:4144-4152` + `2 × 1.0s` global `parry_duration_ms_+`, `3.75s` usable after `0.25s` swap overhead).
    - `Seething Ultimate Life Flask` (`core/export_helpers.py:561-565,892`, `maa_sword/builder.py:5480`) — verbatim GGPK prefix lines `50% reduced Amount Recovered` + `Instant Recovery` (20Q).
- **Raw Mod-Pool JSON Tables (`data/poe2db_1.0/mods_json/` — 33 files):**
  - Weapons & Jewelry: `Daggers.json`, `One_Hand_Swords.json`, `Two_Hand_Swords.json`, `Amulets.json`, `Rings.json`, `Belts.json`.
  - Armour: `Body_Armours_{dex,dex_int,str,str_dex,str_int}.json`, `Helmets_{int,str,str_dex}.json`, `Gloves_{dex,dex_int,str,str_dex}.json`, `Boots_{dex,dex_int,str,str_dex}.json`.
  - Jewels: `Ruby.json`, `Emerald.json`, `Sapphire.json`, plus base + desecrated `Time-Lost_{Diamond,Emerald,Ruby,Sapphire}.json` and `Time-Lost_*_desecrated.json`.
- **Market & Special Currency Tables (`data/poe2db_1.0/` — 2 JSON files):**
  - [special_currencies_1.0.json](../data/poe2db_1.0/special_currencies_1.0.json) — PoE2 1.0 special currency / Vaal / desecration metadata.
  - [special_variant_market_2026-12-16.json](../data/poe2db_1.0/special_variant_market_2026-12-16.json) — Dated special-variant market price snapshot (includes `Greentusk` and chase uniques).
- **Selected High-Traffic `.txt` Reference Pages (`data/poe2db_1.0/` — 522 files total):**
  - **Core Mechanics & Keywords:** [Keywords.txt](../data/poe2db_1.0/Keywords.txt) (`Light Stun`, `Leech`, `Limit: 1` `L1924`, `Combo` swap wipe `L2594`, `Parried` `L4144-4152`, `Glory` active-instance lockout `L4444`, `Ancestrally Boosted` `L1827-1834`, `Low Life`, `Overflow`, `Shade`, `Small Passive`), [Rage.txt](../data/poe2db_1.0/Rage.txt), [Lineage_Supports.txt](../data/poe2db_1.0/Lineage_Supports.txt).
  - **Bases & Augments:** [Daggers.txt](../data/poe2db_1.0/Daggers.txt), [Two_Hand_Swords.txt](../data/poe2db_1.0/Two_Hand_Swords.txt), [Body_Armours.txt](../data/poe2db_1.0/Body_Armours.txt), [Helmets.txt](../data/poe2db_1.0/Helmets.txt), [Gloves.txt](../data/poe2db_1.0/Gloves.txt), [Boots.txt](../data/poe2db_1.0/Boots.txt), [Rings.txt](../data/poe2db_1.0/Rings.txt), [Belts.txt](../data/poe2db_1.0/Belts.txt), [Rune.txt](../data/poe2db_1.0/Rune.txt), [Soul_Core.txt](../data/poe2db_1.0/Soul_Core.txt), [Idol.txt](../data/poe2db_1.0/Idol.txt), [Ancient_Augment.txt](../data/poe2db_1.0/Ancient_Augment.txt).
  - **Key Uniques & Jewels:** [Laviangas_Spirits.txt](../data/poe2db_1.0/Laviangas_Spirits.txt), [Hinekoras_Sight.txt](../data/poe2db_1.0/Hinekoras_Sight.txt), [Blood_Price.txt](../data/poe2db_1.0/Blood_Price.txt), [Cloak_of_Flame.txt](../data/poe2db_1.0/Cloak_of_Flame.txt), [Mageblood.txt](../data/poe2db_1.0/Mageblood.txt), [Prism_of_Belief.txt](../data/poe2db_1.0/Prism_of_Belief.txt), [Controlled_Metamorphosis.txt](../data/poe2db_1.0/Controlled_Metamorphosis.txt).
  - **Monk / Dagger Skills & Supports:** [Shadow_Assault.txt](../data/poe2db_1.0/Shadow_Assault.txt), [Blade_of_Night.txt](../data/poe2db_1.0/Blade_of_Night.txt), [Blade_Vortex.txt](../data/poe2db_1.0/Blade_Vortex.txt), [Excision.txt](../data/poe2db_1.0/Excision.txt), [Shroud.txt](../data/poe2db_1.0/Shroud.txt), [Eclipse.txt](../data/poe2db_1.0/Eclipse.txt), [Grim_Bargain.txt](../data/poe2db_1.0/Grim_Bargain.txt), [Volatile_Shades.txt](../data/poe2db_1.0/Volatile_Shades.txt), [Breachlords_Rift.txt](../data/poe2db_1.0/Breachlords_Rift.txt).
  - **Duelist / Sword Skills & Supports:** [Worldcutter.txt](../data/poe2db_1.0/Worldcutter.txt), [Cyclone.txt](../data/poe2db_1.0/Cyclone.txt), [Eviscerate.txt](../data/poe2db_1.0/Eviscerate.txt), [Rending_Dash.txt](../data/poe2db_1.0/Rending_Dash.txt), [Engage.txt](../data/poe2db_1.0/Engage.txt), [Bloodied_Blade.txt](../data/poe2db_1.0/Bloodied_Blade.txt), [Perforate.txt](../data/poe2db_1.0/Perforate.txt), [Seething_Metal.txt](../data/poe2db_1.0/Seething_Metal.txt), [Herald_of_Blood.txt](../data/poe2db_1.0/Herald_of_Blood.txt), [Meginords_Pride.txt](../data/poe2db_1.0/Meginords_Pride.txt), [Heightened_Charges.txt](../data/poe2db_1.0/Heightened_Charges.txt), [Uruks_Smelting.txt](../data/poe2db_1.0/Uruks_Smelting.txt).

---

## 4. Audited Optimizer Results (`data/results/`)
- [invoker_results.json](../data/results/invoker_results.json) — Full 10-stage Monk Dagger optimization snapshot (`v8_2_nested`) from the shared C++17 Exact Global Passive-Tree DP Solver & equal-footing Monk ascendancy search, `campaign_choices`, ascendancy head-to-head evidence, 60-pack + Lv68/75 fast-pack sustain & Shroud reset audits, whole-build budget ledgers, `_transition_respec_audit`, and live PoB2 `v0.26.0` EHP verification (`pob_ehp_verification`: Late `33,147.10`, Chase `36,598.80`).
- [maa_sword_results.json](../data/results/maa_sword_results.json) — Full 10-stage Master at Arms Sword optimization snapshot (`early`–`chase`, `campaign_stages`, `campaign_choices`, `progression_audit`, `deep_audit_head_to_head`, Carn Dec 21 public-tech benchmark `search_meta.public_build_benchmarks`, chronological 4-scenario `Eviscerate` + WS3 Dual Greentusk replay, whole-build budget ledgers, and dual-set `pob2_verified_ehp`: Late `12,750.86` / `12,623.65`, Chase `32,235.98` / `27,745.50`).
- [maa_sword_v3_baseline.json](../data/results/maa_sword_v3_baseline.json) — Historical baseline reference for regression comparisons.

---

## 5. Core Python & C++17 Modules (`src/sebbuild_poe2/`)
- [`core/`](../src/sebbuild_poe2/core/) — Shared `exact_tree_solver.py` + `_exact_tree_dp.cpp`, `campaign_choices.py`, `gear_attributes.py`, `passive_stat_bridge.py`, `tree_opt_helpers.py`, `tree_parser.py`, `tree_graph.py`, `tree_audit.py`, `mechanics.py`, `gem_meta.py`, `support_families.py`, `fun_comfort.py`, `pob_ehp.py`, `ehp_gate.py`, `stage_pack.py`, `progression.py`, `jewel_engine.py`, `roll_policy.py`, `special_variants.py`, `export_helpers.py`, `stage_export.py`, and `validators.py`.
- [`invoker/`](../src/sebbuild_poe2/invoker/) — Monk Dagger discrete-event simulator (`sim.py`, `sim_base.py` + `_combat_accel.cpp`), economy/budget pricing (`budget.py`, `economy_snapshot_2026_12_18.json`), item/jewel definitions, equal-footing multi-stage optimizer (`optimizer.py`, `fun_comfort_select.py`), and 10-stage `.build`/PoB2 XML exporter (`builder.py`).
- [`maa_sword/`](../src/sebbuild_poe2/maa_sword/) — Master at Arms Sword 48-cycle engine (`engine.py` + `_impale_stream_accel.cpp`), campaign optimizer (`campaign_opt.py`), item/jewel definitions (`items_v4.py`), multi-stage optimizer (`optimizer.py`), and 10-stage official `zh-TW` `.build`/PoB2 XML exporter (`builder.py`).
