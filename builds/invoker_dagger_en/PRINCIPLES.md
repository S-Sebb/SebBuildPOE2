# Invoker Dagger (`invoker_dagger_en`) — Build Principles & Modeling Summary

> **Build ID:** `invoker_dagger_en` · **Build Version:** `v10.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `en` · **Audited Against:** `origin/main @ f466ac6`

This document summarizes the **Invoker Dagger** 10-stage architecture, verified `main @ f466ac6` metrics, open Monk ascendancy comparison (**Invoker vs. Acolyte of Chayula vs. Martial Artist**), build-specific modeling rules, and honest player caution points.

For shared PoE2 1.0 formulas (`fun_comfort`, 3-geometry clear packs, PoB2 `v0.26.0` EHP floors, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Monk2` Invoker Across All 10 Stages)

All 10 stages stay coherently on **Invoker (`Monk2`)** (zero mid-pack ascendancy Trial redos), clear with wide **`Blade of Night` + `Grasp of Darkness`** across every act and endgame tier (`4.76m–5.17m` effective radius in Endgame; campaign uses separate scaling), boss with **`Shadow Assault` + `Eclipse`** (from Act 4 onward), run **`0` Blink** (preserving PoE2's 0-CD Dodge Roll), **`0` fake `CoC`/`CoEA Comet`**, and **`0` travel-attribute flips through Mid** (`0` respec Acts 1–6; `6` pts `Act 6 → Early` = `4` reg + `2` asc; `4` pts `Early → Mid` = `2` reg + `2` asc).

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips)
| Stage | Level / Pts | Clear Skill (`Blade of Night`) | Boss Skill (`Shadow Assault`) | Clear DPS | Boss DPS | Static Pool | Spirit |
|---|---|---|---|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Lv5` (`Magnified Area I`, `Cold Attunement`) | `Cold Attunement`, `Concentrated Area` | `262` | `1,637` | `553` | `30/30` |
| Act 2 | `Lv28` / `35p` | `Lv8` (`Mag Area I`, `Ele Arm II`, `Cold Att`) | `Cold Att`, `Conc Area`, `Ele Arm II` | `737` | `5,489` | `797` | `30/30` |
| Act 3 | `Lv44` / `55p` | `Lv11` (`Mag Area II`, `Ele Arm II`, `Ele Focus`) | `Chaos Att`, `Conc Area`, `Rapid Atk I` | `1,931` | `13,670` | `1,113` | `60/60` |
| Act 4 | `Lv54` / `69p` | `Lv13` (`Mag Area II`, `Ele Arm II`, `CC I`, `Ice Bite II`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` (+ `Eclipse` unlocked) | `4,330` | `31,532` | `1,404` | `60/60` |
| Act 5 | `Lv60` / `79p` | `Lv14` (`Mag Area II`, `Ele Arm II`, `CC II`, `Ele Focus`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` | `7,387` | `63,603` | `1,635` | `90/100` |
| Act 6 | `Lv65` / `88p` | `Lv15` (`Mag Area II`, `Ele Focus`, `Ele Arm II`, `CC II`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` | `9,470` | `65,235` | `2,149` | `90/100` |

### Endgame Stages (`Early` → `Chase`, Dual Triple-Ele `Hexed Blades`)
| Stage | Lv / Pts | Clear Setup (`Blade of Night`) | Clear DPS (Ref %) | Sustained Boss DPS (Ref %) | Static Pool (`L+ES`) | Live PoB2 EHP | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---|---|
| **Early** | `Lv75` / `98p` | 5-support `20Q` (`4.76m`) | `54,055` | `530,305` (`7.43s` 5M) | `5,851` (`2,040+3,811`) | `16,949` *(est)* | — | `4.84D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `108p` | **4-support `20Q`** (`5.17m`) | **`118,462`** | **`1,080,551`** (`4.18s` 5M) | `6,249` (`2,111+4,138`) | `18,081` *(est)* | — | **`5.69D <= 6D`** *(prov)* |
| **Late** | `Lv95` / `118p` | 5-support `20Q` (`5.17m`) | **`472,748`** (`80.4%`) | **`3,527,938`** (`83.3%`, `5.29M` Ecl burst) | `6,855` (`2,386+4,469`) | **`24,562`** *(live)* | `124.34` (`5/7`) | **`24.79D <= 25D`** *(prov)* |
| **Chase** | `Lv98` / `121p` | 5-support `20Q` (`5.17m`) | **`733,781`** (`93.3%`) | **`7,546,148`** (`76.9%`, `9.90M` Ecl burst) | `7,028` (`2,125+4,903`) | **`24,810`** *(live)* | **`191.27` (`7/7`)** | `250.2D` jewels *(Chase)* |

- **Ascendancy Loadouts:** Early `Grace + Sunder + Thunder + Unbound` (`203/210` Sp); Mid `EE + Sunder + Thunder + Unbound` (`Solar Amulet`, `159/161` Sp); Late `Grace + Sunder + Thunder + Unbound` (`Amber Amulet` / `Crushing Verdict`, `Elemental Conflux`, `200/234` Sp); Chase `EE + Grace + Sunder + Thunder` (`Amber Amulet` / `Celestial Concoction`, `Elemental Conflux`, `Legacy of Trampletoe`, `Belmund's Bane`, `75.6%` sustained map MS, `202/243` Sp).
- **Mid 4-Support 20Q `Blade of Night`:** Uses `Magnified Area II` + `Rapid Attacks II` + `Elemental Focus` + `Efficiency II` (`5.17m` effective radius, `10.0` earned `Grasp of Darkness` explosions/pack, `19.8%` clear min Mana cushion, `0` OOM, `5.69D` provisional whole-build ceiling).

---

## 2. Open Monk Ascendancy Comparison: Invoker vs. Acolyte of Chayula vs. Martial Artist

Both Late and Chase ran full open-ascendancy searches across all three Monk ascendancies (`39,492` legal Chase candidates across `Invoker`, `Acolyte of Chayula`, and `Martial Artist`, audited in `data/results/invoker_results.json`):

| Tier & Damage-First Refs | Ascendancy (Best Fun-Comfort Finalist) | Boss DPS (Ref %) | Clear DPS (Ref %) | Static Pool | Sim / Live EHP | Map MS | Criteria | Fun Score | Verdict |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| **Late**<br>Boss ref: `4.23M` *(Invoker)*<br>Clear ref: **`588.2k`** *(Chayula `Whirling Blades`)* | **Invoker** (`Blade of Night`, `Grace+Sunder+Thunder+Unbound`) | **`3,527,938`** (`83.3%`) | `472,748` (`80.4%`) | `6,855` | `24,803` / **`24,562`** | `34.8%` | `5/7` | **`124.34`** | **Winner** |
| | **Acolyte of Chayula** (`Whirling Blades`, `Herald of Dreamer+Threads+Waking`) | `3,187,240` (`75.3%`) | **`490,657`** (`83.4%`) | `6,870` | `23,304` | `37.7%` | `5/7` | `122.24` | Runner-up (`-2.10` fun, `-9.7%` boss) |
| | **Martial Artist** (`Shadow Assault`, `Adept+Hollow Form+Master+Mountain`) | `926,734` (`21.9%`) | `126,811` (`21.6%`) | `6,865` | `24,880` | `34.8%` | `6/7` | `129.12` | Fails `75%` boss & clear floors |
| **Chase**<br>Boss ref: **`9.82M`** *(Chayula)*<br>Clear ref: `786.2k` *(Invoker `Blade of Night`)* | **Invoker (Shipped Winner)** (`Blade of Night`, `EE+Grace+Sunder+Thunder`) | `7,546,148` (`76.9%`) | **`733,781`** (`93.3%`) | `7,028` | `25,008` / **`24,810`** | `75.6%` | **`7/7`** | **`191.27`** | **Winner** (`7/7` criteria, highest clear & EHP) |
| | **Acolyte of Chayula** (`Blade of Night`, `Lucid+Sap+Void Illusion+Waking`) | `7,507,022` (`76.5%`) | `611,232` (`77.7%`) | `7,195` | `23,927` | `83.3%` | `6/7` | `168.64` | Runner-up (`-22.63` fun, `-16.7%` clear) |
| | **Martial Artist** (`Blade of Night`, `Adept+Master+Mountain+Stonefist`) | `6,549,045` (`66.7%`) | `635,512` (`80.8%`) | `7,120` | `24,154` | `90.0%` | `5/7` | `110.60` | Fails `75%` boss floor |

**Why Invoker won overall:** Acolyte of Chayula legitimately holds the raw single-axis damage-first references for **Chase Boss DPS (`9,815,195`)** and **Late Clear DPS (`588,189`)**, and its top Chase finalist matches Invoker's boss DPS (`7.51M`). However, **Invoker** wins cleanly on the full two-phase contract in both Late and Chase: in Late it delivers `+10.7%` higher boss DPS, higher EHP (`24,562` live), higher fun score (`124.34` vs `122.24`), and **zero mid-pack ascendancy Trial redos**; in Chase it is the only Monk ascendancy hitting **`7/7` fun criteria** (`191.27` vs `168.64`) with **`93.3%`** clear (`733.8k` vs `611.2k`) via `Elemental Expression` + `Grasp of Darkness` + `Legacy of Trampletoe` + `Batwing Brume` + `6` Shades.

---

## 3. Confirmed 1.0 Mechanics & Key Invoker Modeling Rules

1. **`Lunaris Boosted` Applies to Player Main Strike Only:** `Crescent Dagger` converts/empowers only the player's own Ambushing Strike, not Shade Dash echoes (`data/poe2db_1.0/Lunaris_Boosted.txt`). Because Shades carry ~80% of boss damage, all four endgame tiers run dual **Triple-Elemental `Hexed Blades`** (`17.5%` base Crit, `1.80` APS) scaling cleanly with `Sunder my Enemies...`, `I am the Thunder...`, `Elemental Conflux`, `Unbound Avatar`, and `Elemental Expression`.
2. **Darkness (`30` Base), `6` Shades & Strict Shade Dash Lock:** Base Max Darkness is `30`; base Shade Limit is `3`, raised to **`6` Shades** (`Overabundance II` + `Deceptive Coin` `19206` + `Dissimulation` `5207`). Shade Dash echoes lock strictly onto the player's Final Strike target/line (`Shadow_Assault.txt:16`, `invoker/sim.py:12960-12972`) with no straggler re-aiming, which is why wide **`Blade of Night`** (`4.76m–5.17m`) outperforms `Shadow Assault` across all 3 pack geometries (`45%` Standard / `25%` Spread / `30%` Wide-Scattered endgame; `50/25/25` campaign).
3. **Hard Static Defense Pool Floors (`POOL_FLOORS`):** Static `Life + ES` (`0%` Evade, `0` Overflow, `0` MoM inflation) is hard-gated at `5,800` Early / `6,200` Mid / `6,800` Late / `7,000` Chase (`invoker/sim.py:109`). `Unbound Avatar` is capped at `Lv20 / 0%Q`; `Lavianga's Spirits` (20Q) is audited at median `75%` reduced roll with `0` OOM across 30-cycle boss traces and all 3 clear pack layouts.
4. **Honest Trigger & Extraction Gates:** `CoC`/`CoEA Comet` requires positive trigger rate (`meta_comet_triggers_s > 0`) AND (`>= 5%` boss DPS share OR `>= 4` clear procs at `>= 5%` clear share) (`invoker/sim.py:1631-1633,13781-13785`); `Blade Vortex` extracts 1 Impale by default (optional `Excision` adds 1 additional extraction) and pays attack-speed-scaled channeled Mana/s (GGPK `act_int.lua` `BladeVortexPlayer`, `invoker/sim.py:8383-8412,11044`). Neither gimmick wins on the shipped Invoker build.

---

## 4. Honest Caution Points for Players

- **2-Button `Shroud → Blade of Night` Mapping Rhythm:** Wide `Blade of Night` clearing requires entering `Shroud` stealth before swinging to trigger Ambush damage and `Grasp of Darkness` explosions—it is a snappy 2-button rhythm, not a 1-button hold skill.
- **Late Provisional Budget Ceiling (`24.79D <= 25D`):** Late's budget ledger consists of **`9.71D` exchange-verified** items + **`3.66D` modeled jewels** + **`11.42D` unverified per-slot shopping ceilings** across 13 rare/unpriced slots (`24.79D` provisional total). Early-league prices for high-DPS Triple-Ele `Hexed Blades` and EV/ES rares can swing above these ceilings—prioritize crit/ele-flat daggers and capped resistances first.
- **3-Button Boss Burst Window:** Peak boss DPS comes from lining up `Whispers of the Damned → Eclipse → hold Shadow Assault` once at `100` Glory and `>= 15` Darkness. Hold `Shroud` when Glory is `>= 75` so you do not spend Darkness immediately before entering `Eclipse`.
- **Offline Artifacts vs. `pob_links.json`:** Local `pob2/invoker.xml`, `pob2/invoker.pob2.txt`, and `stages/*.build` reflect `main @ f466ac6`; `pob2/pob_links.json` is only updated on an explicit publish run (`sebbuild build invoker`).
