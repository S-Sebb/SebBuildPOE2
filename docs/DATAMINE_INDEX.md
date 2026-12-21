# PoE2 1.0 Local Datamine & Reference Data Index

> **SebBuildPOE2 Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Inventory Audited Against:** `origin/main @ 736a84c`

Index of all verbatim Path of Exile 2 `1.0` datamines, Priority-1 GGPK coverage in `core/gem_meta.py`, passive tree JSONs, patch notes, mod-pool tables, economy snapshots, `.build` schema, audited result snapshots, and shared Python tooling in this repository.

---

## 1. Project & Build Documentation
- [README.md](../README.md) — Project overview, 10-stage build summary (`invoker_dagger_en` + `maa_sword_zh_tw`), CLI usage, and offline/`poe.ninja` publishing note.
- [BUILD_PRINCIPLES.md](BUILD_PRINCIPLES.md) — Global PoE2 1.0 build design, playability caution points, live PoB2 `v0.26.0` EHP floors, base 9 Skill Gem Slot cap, 10-stage progression, whole-build budget standards, and in-game `.build` guide formatting rules.
- [ASSUMPTIONS.md](ASSUMPTIONS.md) — Global modeling assumptions registry (`BASE_SKILL_GEM_SLOTS = 9`, `fun_comfort`, 3-geometry clear packs, chronological 4-scenario `Eviscerate` replay, `Light Stun`, `Blade Vortex`, curse delay, active-instance Glory lockouts, honest `The Taming`, monster/leech baselines, verified 3-Liquid-Emotion anoint pricing, and provisional budget disclosures).
- [Invoker Dagger PRINCIPLES.md](../builds/invoker_dagger_en/PRINCIPLES.md) — `invoker_dagger_en` (`v10.0.0`, `en`) 10-stage build notes, ascendancy comparisons, Lineage/Blackflame benchmarks, and caution points.
- [Master at Arms Sword PRINCIPLES.md](../builds/maa_sword_zh_tw/PRINCIPLES.md) — `maa_sword_zh_tw` (`v9.0.0`, `zh-TW`) 10-stage build notes, clear-skill comparisons, `Uruk's Smelting` / `Zerphi's Infamy` outcomes, and caution points.

---

## 2. Reference Trees, Patch Notes, Economy Snapshot & Schema
- [tree-1.0.0.json](../data/reference/tree-1.0.0.json) (`5.1 MB`) — Full PoE2 `1.0.0` passive tree with coordinates, `nodes`, `groups`, `classes`, `overridePairs`, `skillOverrides`, exact 3-Liquid-Emotion notable `recipe` lists, and all 1.0 Ascendancies (`Monk` / `Invoker` / `Acolyte of Chayula` / `Martial Artist`, `Duelist` / `Master at Arms` / `Knight`, etc.).
- [poe2db_tree_1.0_us.json](../data/reference/poe2db_tree_1.0_us.json) (`5.3 MB`) — PoE2DB `1.0.0` node-hash-to-string-ID mapping used to generate `.build` passive IDs and verify PoE2DB binary tree URLs.
- [poe2-build.schema.json](../data/reference/poe2-build.schema.json) (`8.6 KB`) — Draft 2020-12 JSON schema for validating official PoE2 in-game `.build` files.
- [economy_snapshot_2026_12_18.json](../src/sebbuild_poe2/invoker/economy_snapshot_2026_12_18.json) — Committed `Conquerors of Wraeclast` (`2026-12-18`) exchange snapshot paired with `tree-1.0.0.json` for verified 3-Liquid-Emotion Amulet Anoint pricing (`core` / `invoker/budget.py:41,207-214`), uncut gems, augments, and Lineage supports.
- **Official PoE2 `1.0` Patch Notes (`data/reference/patch_notes/` — 3 files):**
  - [Version_1.0.0.txt](../data/reference/patch_notes/Version_1.0.0.txt) (`1.0.0` release notes)
  - [Version_1.0.0b.txt](../data/reference/patch_notes/Version_1.0.0b.txt) (`1.0.0b` hotfix/patch notes)
  - [Version_1.0.0c.txt](../data/reference/patch_notes/Version_1.0.0c.txt) (`1.0.0c` patch notes)

---

## 3. Verbatim PoE2DB 1.0 Dumps (`data/poe2db_1.0/`) & Priority-1 GGPK Tables

Inventory at `main @ 736a84c`: **`522` `.txt` datamine pages** + **`2` JSON market/currency tables** + **`33` raw mod-pool JSON tables** in `data/poe2db_1.0/mods_json/`.

- **Priority-1 GGPK Coverage Embedded in [`core/gem_meta.py`](../src/sebbuild_poe2/core/gem_meta.py) & [`core/validators.py`](../src/sebbuild_poe2/core/validators.py):**
  - **Base 9 Skill Gem Slots (`BASE_SKILL_GEM_SLOTS = 9`):** `CalcSetup.lua:1026`, `CalcPerform.lua:3946`, `Classes/SkillsTab.lua:1899-1941` (Ascendancy/item-granted skills free; Meta-socketed child gems share 1 slot); `Unset Ring` `+1` (`Data/Bases/ring.lua:97`); Gemling `Augmented Flesh` `+2` (`TreeData/1_0/tree.lua:58488`).
  - **Lineage Support Gem Metadata & Legality:** `Oisin's Oath` (`Gems.lua:637-653`, `sup_int.lua:7442-7471`), `Zerphi's Infamy` (`sup_str.lua:8916-8959`), `Uruk's Smelting` (`sup_str.lua:8418-8454`, unrestricted type rules), and `Breachlord's Rift` (`other.lua:2998-3040`, requires `Hit`), plus `Blood Rage` level/CD/Life tables (`act_str.lua` `BloodRagePlayer`).
- **Raw Mod-Pool JSON Tables (`data/poe2db_1.0/mods_json/` — 33 files):**
  - Weapons & Jewelry: `Daggers.json`, `One_Hand_Swords.json`, `Two_Hand_Swords.json`, `Amulets.json`, `Rings.json`, `Belts.json`.
  - Armour: `Body_Armours_{dex,dex_int,str,str_dex,str_int}.json`, `Helmets_{int,str,str_dex}.json`, `Gloves_{dex,dex_int,str,str_dex}.json`, `Boots_{dex,dex_int,str,str_dex}.json`.
  - Jewels: `Ruby.json`, `Emerald.json`, `Sapphire.json`, plus base + desecrated `Time-Lost_{Diamond,Emerald,Ruby,Sapphire}.json` and `Time-Lost_*_desecrated.json`.
- **Market & Special Currency Tables (`data/poe2db_1.0/` — 2 JSON files):**
  - [special_currencies_1.0.json](../data/poe2db_1.0/special_currencies_1.0.json) — PoE2 1.0 special currency / Vaal / desecration metadata.
  - [special_variant_market_2026-12-16.json](../data/poe2db_1.0/special_variant_market_2026-12-16.json) — Dated special-variant market price snapshot.
- **Selected High-Traffic `.txt` Reference Pages (`data/poe2db_1.0/` — 522 files total):**
  - **Core Mechanics & Keywords:** [Keywords.txt](../data/poe2db_1.0/Keywords.txt) (`Light Stun`, `Leech`, `Glory` active-instance lockout `L4444`, `Low Life`, `Overflow`, `Shade`, `Small Passive`), [Rage.txt](../data/poe2db_1.0/Rage.txt).
  - **Bases & Augments:** [Daggers.txt](../data/poe2db_1.0/Daggers.txt), [Two_Hand_Swords.txt](../data/poe2db_1.0/Two_Hand_Swords.txt), [Body_Armours.txt](../data/poe2db_1.0/Body_Armours.txt), [Helmets.txt](../data/poe2db_1.0/Helmets.txt), [Gloves.txt](../data/poe2db_1.0/Gloves.txt), [Boots.txt](../data/poe2db_1.0/Boots.txt), [Rings.txt](../data/poe2db_1.0/Rings.txt), [Belts.txt](../data/poe2db_1.0/Belts.txt), [Rune.txt](../data/poe2db_1.0/Rune.txt), [Soul_Core.txt](../data/poe2db_1.0/Soul_Core.txt), [Idol.txt](../data/poe2db_1.0/Idol.txt), [Ancient_Augment.txt](../data/poe2db_1.0/Ancient_Augment.txt).
  - **Key Uniques & Jewels:** [Laviangas_Spirits.txt](../data/poe2db_1.0/Laviangas_Spirits.txt), [Hinekoras_Sight.txt](../data/poe2db_1.0/Hinekoras_Sight.txt), [Blood_Price.txt](../data/poe2db_1.0/Blood_Price.txt), [Cloak_of_Flame.txt](../data/poe2db_1.0/Cloak_of_Flame.txt), [Mageblood.txt](../data/poe2db_1.0/Mageblood.txt), [Prism_of_Belief.txt](../data/poe2db_1.0/Prism_of_Belief.txt), [Controlled_Metamorphosis.txt](../data/poe2db_1.0/Controlled_Metamorphosis.txt).
  - **Monk / Dagger Skills:** [Shadow_Assault.txt](../data/poe2db_1.0/Shadow_Assault.txt), [Blade_of_Night.txt](../data/poe2db_1.0/Blade_of_Night.txt), [Shroud.txt](../data/poe2db_1.0/Shroud.txt), [Eclipse.txt](../data/poe2db_1.0/Eclipse.txt), [Grim_Bargain.txt](../data/poe2db_1.0/Grim_Bargain.txt).
  - **Duelist / Sword Skills:** [Worldcutter.txt](../data/poe2db_1.0/Worldcutter.txt), [Cyclone.txt](../data/poe2db_1.0/Cyclone.txt), [Eviscerate.txt](../data/poe2db_1.0/Eviscerate.txt), [Rending_Dash.txt](../data/poe2db_1.0/Rending_Dash.txt), [Bloodied_Blade.txt](../data/poe2db_1.0/Bloodied_Blade.txt), [Perforate.txt](../data/poe2db_1.0/Perforate.txt), [Seething_Metal.txt](../data/poe2db_1.0/Seething_Metal.txt), [Herald_of_Blood.txt](../data/poe2db_1.0/Herald_of_Blood.txt).

---

## 4. Audited Optimizer Results (`data/results/`)
- [invoker_results.json](../data/results/invoker_results.json) — Full 10-stage Invoker Dagger optimization snapshot (`v8_2_nested`), ascendancy head-to-head evidence, whole-build budget ledgers, transition respec audit, and live PoB2 `v0.26.0` EHP verification (`pob_ehp_verification`).
- [maa_sword_results.json](../data/results/maa_sword_results.json) — Full 10-stage Master at Arms Sword optimization snapshot (`early`–`chase`, `campaign_stages`, `progression_audit`, `deep_audit_head_to_head`, chronological 4-scenario `Eviscerate` replay, whole-build budget ledgers, and `pob2_verified_ehp`).
- [maa_sword_v3_baseline.json](../data/results/maa_sword_v3_baseline.json) — Historical baseline reference for regression comparisons.

---

## 5. Core Python Modules (`src/sebbuild_poe2/`)
- [`core/`](../src/sebbuild_poe2/core/) — Shared `mechanics.py`, `gem_meta.py`, `fun_comfort.py`, `pob_ehp.py`, `progression.py`, `jewel_engine.py`, `tree_graph.py`, `roll_policy.py`, `special_variants.py`, `support_families.py`, and `validators.py`.
- [`invoker/`](../src/sebbuild_poe2/invoker/) — Invoker Dagger discrete-event simulator (`sim.py` + `_combat_accel.cpp`), economy/budget pricing (`budget.py`, `economy_snapshot_2026_12_18.json`), item/jewel definitions, multi-stage optimizer (`optimizer.py`, `fun_comfort_select.py`), and 10-stage `.build`/PoB2 XML exporter (`builder.py`).
- [`maa_sword/`](../src/sebbuild_poe2/maa_sword/) — Master at Arms Sword 48-cycle engine (`engine.py` + `_impale_stream_accel.cpp`), campaign optimizer (`campaign_opt.py`), item/jewel definitions, multi-stage optimizer (`optimizer.py`), and 10-stage official `zh-TW` `.build`/PoB2 XML exporter (`builder.py`).
