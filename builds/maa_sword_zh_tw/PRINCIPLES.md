# Master at Arms Sword (`maa_sword_zh_tw`) — Build Principles & Modeling Summary

> **Build ID:** `maa_sword_zh_tw` · **Build Version:** `v9.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `zh-TW` · **Audited Against:** `origin/main @ f466ac6`

This document summarizes the **Master at Arms Sword** 10-stage architecture, verified `main @ f466ac6` metrics, **`Eviscerate` vs. `Cyclone` vs. `Infernal Step`** comparison, confirmed PoE2 1.0 mechanics, official `zh-TW` export standards, and honest player caution points.

For shared PoE2 1.0 formulas (`fun_comfort`, `Light Stun`, `Eviscerate` Rage/Frenzy budget, live PoB2 `v0.26.0` EHP floors, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Duelist1` Master at Arms Across All 10 Stages)

All 10 stages stay coherently on **Master at Arms (`Duelist1`)** with **`0` travel-attribute flips across all 9 transitions** (`0` respec `Act 1 → Early`; `1` node removal + `3` WS2→shared reassignments `Early → Mid`), **`Vitality II` (`活力 II`)** active across Endgame, and **`0` Blink** (keeping PoE2's 0-CD Dodge Roll—Chase dropped Lv8 Blink after PR #75 gated Blink travel combo bonuses at `<= 1.80s` CD).

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, `0` Gear Spirit in Acts 5–6)
| Stage | Level / Pts | Clear Skill | Boss Skill | Clear DPS | Boss DPS | Life | Spirit |
|---|---|---|---|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Charged Slash` (`Lightning Att`, `Rage I`) | `Perforate` (`穿刺`: `Conc Area`, `Brutality I`) | `466` | `589` | `550` | `30/30` |
| Act 2 | `Lv28` / `36p` | `Charged Slash` (+ `Mag Area I`) | `Perforate` (`Conc Area`, `Execute I`, `Brutality II`) | `1,266` | `2,256` | `764` | `30/30` |
| Act 3 | `Lv44` / `56p` | `Cyclone` (`旋風斬`: `Mobility`, `Momentum`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `CC I`, `Brutality II`) | `3,621` | `4,893` | `1,510` | `60/60` |
| Act 4 | `Lv54` / `70p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `Heavy Swing`, `CC I`, `Brutality II`) | `10,207` | `15,734` | `2,045` | `60/60` |
| Act 5 | `Lv60` / `80p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | **Wide stun-safe `Worldcutter` (`滅世天切`)**: `Rage III`, `Rageforged II`, `CC II`, `Burgeon II` (`1.88s` ch, `1.32×` AoE) | `20,033` | `20,696` | `2,565` | **`100/100`** (`0` gear Sp) |
| Act 6 | `Lv65` / `89p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | **Wide stun-safe `Worldcutter`**: `Rage III`, `Rageforged II`, `CC II`, `Burgeon II` (`1.88s` ch, `1.34×` AoE) | `25,607` | `25,609` | `2,768` | **`100/100`** (`0` gear Sp) |

### Endgame Stages (`Early` → `Chase`)
| Stage | Lv / Pts | Primary Clear Skill | Clear DPS (Ref %) | Boss 32M-HP Eff DPS Std / Exp (Ref %) | Exp Steady / TTK | Life / Static Phys MH | Live PoB2 EHP | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---:|---|---|
| **Early** | `Lv75` / `99p` | `Cyclone` (`Mobility`, `Momentum`, `Eff II`, `Rage III`) | `81,386` | `288,171` / `277,879` | `339.4k` / `115.2s` | `2,921` / `5,227` | `9,515` *(est)* | — | `4.98D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `109p` | `Cyclone` (`Mag Area II`, `Momentum`, `Mobility`, `Rage III`) | `110,726` | `574,929` / `533,242` | `612.5k` / `60.0s` | `2,906` / `5,389` | `10,796` *(est)* | — | `5.97D <= 6D` *(prov)* |
| **Late** | `Lv95` / `119p` | **`Eviscerate` (`剔骨`, `12.0m` clear-zone cap, WS1 `Ruin` Splash)** | **`1,093,308`** (`88.5%`) | **`1,163,592`** (`95.3%`) / **`1,134,590`** (`94.9%`) | `1.38M` / `28.2s` | `3,056` / `5,511` | **`12,217`** *(live)* | `143.94` (`6/7`) | `24.97D <= 25D` *(prov)* |
| **Chase** | `Lv98` / `122p` | **`Eviscerate` (`剔骨`, `12.0m` clear-zone cap, WS1 `Ruin` Splash)** | **`1,943,172`** (`82.5%`) | **`1,607,822`** (`87.0%`) / **`1,603,662`** (`86.2%`) | `3.13M` / `19.82s` | `3,124` / `5,885` | **`23,528`** *(live)* | **`170.07` (`6/7`)** | `615.51D` known *(Chase)* |

- **Spirit & Tech Loadouts:**
  - **Early:** `Herald of Blood` + `Attrition` + `Vitality II` (`100/100` Sp); zero-flask Mana sustain (`0.0` Flask Mana/s).
  - **Mid:** `Blood Price` Blood Magic online; `Herald of Blood` + `Berserk` + `Vitality II` (`100/100` Sp); `Barbaric Strength` anoint.
  - **Late:** `Herald of Blood` + `War Banner` (`Daresso's Passion` + `Prolonged Duration II` + `Magnified Area II`) + `Vitality II` (`97/100` Sp); `Temporal Mastery` anoint; `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Heft`, `Brutality II`, `Perpetual Charge`) + `Blood Rage` + 2-support `Rending Dash` (`Rapid Attacks II`, `Momentum`).
  - **Chase:** `Herald of Blood` + `Seething Metal` + `Attrition` + `Vitality II` (`130/162` Sp) + `Slicing Winds` + `Legacy of Trampletoe` + `Cradle of Blood`; `Champion of Sarn` anoint; `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Brutality II`, `Perpetual Charge`, `Rage III`) + `Blood Rage` + 5-support `Rending Dash` (`Rapid Attacks II`, `Momentum`, `Brutality II`, `Heft`, `Close Combat II`); `31.0%` sustained map MS.

---

## 2. Clear-Skill Comparison: `Eviscerate` vs. `Cyclone` vs. `Infernal Step`

Audited directly from `data/results/maa_sword_results.json` (`search_evidence.deep_audit_head_to_head`) under identical Late (`<= 25D`) and Chase budgets:

| Tier | Clear Skill | Boss DPS Std / Exp (Min Ref %) | Clear DPS (Ref %) | Life / PoB EHP Est | Fun Criteria | Fun Score | Two-Phase Verdict |
|---|---|---:|---:|---:|---|---:|---|
| **Late** | **`Eviscerate` (Winner)** | **`1,163,592` / `1,134,590`** (`94.9%`) | **`1,093,308`** (`88.5%`) | `3,056` / `12,306` *(live `12,217`)* | **`6/7`** | **`143.94`** | **PASS — Winner** |
| | `Cyclone` | `1,153,989` / `1,129,196` (`94.4%`) | `316,806` (`25.7%`) | `3,132` / `12,599` | `4/7` | `108.86` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` | `521,884` / `511,621` (`42.8%`) | `49,695` (`4.0%`) | `3,339` / `12,655` | `4/7` | `109.11` | Fails boss/clear floors & `5/7` fun gate |
| **Chase** | **`Eviscerate` (Winner)** | **`1,607,822` / `1,603,662`** (`86.2%`) | **`1,943,172`** (`82.5%`) | `3,124` / `23,515` *(live `23,528`)* | **`6/7`** | **`170.07`** | **PASS — Winner** |
| | `Cyclone` | `1,804,972` / `1,816,915` (`97.7%`) | `742,362` (`31.5%`) | `3,072` / `19,272` | `4/7` | `124.99` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` | `1,285,485` / `1,352,402` (`69.6%`) | `89,159` (`3.8%`) | `3,209` / `21,727` | `6/7` | `147.46` | Fails `75%` boss & clear floors |

**Why `Eviscerate` wins Late & Chase:** With WS1 `Weapon Mastery: Ruin` Melee Splash (`Eviscerate` carries the `Strike` tag, unlike `Rending Dash`), a **`12.0m` modeled effective clear-zone radius cap** (`maa_sword/engine.py:13502-13508`, reflecting `17` chained teleport-flickers per 3-Frenzy cast rather than a literal single-hit splash or teleport distance), `Perpetual Charge` (`25%` chance not to consume Frenzy), `Blood Rage`, and `Rending Dash` pack-kill Frenzy, `Eviscerate` delivers `2.6–3.5×` the clear DPS of `Cyclone` at full `31.0%` walking map speed without giving up `Worldcutter` bossing.

---

## 3. Confirmed 1.0 Mechanics & Official `zh-TW` Standards

1. **Weapon Lock (`Manifold Master` `50042`):** Shares a single 2H Greatsword across Set I and Set II with **zero mid-boss weapon swaps** (`boss_all_ws2 = True`). Set I binds clearing (`Eviscerate` / `Rending Dash` / `Blood Rage` with `Weapon Mastery: Ruin` `32805`: Melee Splash for `Eviscerate` Strikes + `+1 Glory on kill`); Set II binds bossing (`Worldcutter`, `Cyclone`, `Bloodied Blade`, `Sand Scour`, `Infernal Cry`, `Sandblast`, `Sniper's Mark` with `Weapon Mastery: Malice` `8478` Empowered Impale). Both sets are verified for connectivity and zero self-equipping attributes.
2. **`Rending Dash` Is NOT a Strike:** Per `data/poe2db_1.0/Rending_Dash.txt:45-57`, `Rending Dash` (`風切突刺`) lacks the `Strike` tag and never receives Melee Splash from `Ruin` (enforced by `tests/test_builds_integrity.py`); `Eviscerate` (`剔骨`) *is* a `Strike` and legally splashes via `Ruin`.
3. **Blood Magic (`Blood Price`), `Cloak of Flame` & 48-Cycle Causal Simulation:** Mid/Late/Chase use `Blood Price` (`10%` Boss Life Reservation, Blood Magic, `93.16%` Lv82 Pinnacle leech resistance, `40K` per-hit cap, expiry-split leech replay requiring `min_life >= 60%` and `end_life >= 85%` — Late `88.8%` / `100%`, Chase `77.9%` / `100%`) and `Cloak of Flame` (`50%` Phys taken as Fire, `-3%` MS penalty). `JointTirelessImpaleTracker` models exact `Tireless` + `Malice` Impale correlation across `Worldcutter`, `Bloodied Blade`, `Cyclone`, `Sand Scour`, and `Sandblast`.
4. **Official `zh-TW` Export Standards:** Stage titles (`萬兵之主雙手劍 第 1 章` .. `頂配`) and tooltips use verbatim Traditional Chinese PoE2DB terms (`滅世天切`, `旋風斬`, `剔骨`, `風切突刺`, `鮮血狂怒`, `浴血之刃`, `沙塵斬`, `穿刺`, `煉獄戰吼`, `沙暴衝擊`, `狙擊者印記`, `鮮血之捷`, `戰爭之旗`, `活力 II`, `血之代價`, `烈炎之袍`, `悉妮蔻拉之眼`, `魔血`), `按住` wording on `Bloodied Blade`, zero false `擴散` splash claims on `Rending Dash`, and zero English leakage (verified by `tests/test_builds_integrity.py` and `tests/test_maa_batch1_fixes.py`).

---

## 4. Honest Caution Points for Players

- **`Worldcutter` ~`1.86–2.02s` Channel Timing & Dodge Roll Cancel:** Even without `Concentrated Area` and with honest `Light Stun` modeling (`38.7%` Late / `39.2%` Chase interrupt probability; `0.704` Late / `0.787` Chase landing multiplier), `Worldcutter` holds you stationary for `~1.86s` (Late) to `~2.02s` (Chase). Release `Worldcutter` after boss telegraphs or during `Sand Scour` Heavy Stun windows, and use your preserved **0-CD Dodge Roll** to cancel immediately if a lethal slam starts.
- **Late 2-Support `Rending Dash` vs. Heavily Delirious T16 Maps:** `Rending Dash` pack-kill Frenzy (`1.4/cast`, per `Rending_Dash.txt:125-136`) assumes killing blows or culling pre-damaged packs (per `Keywords.txt:214-217`, Culling Strike checks **before** damage at `<= 35%` Life on Normal, `20%` Magic, `10%` Rare, `5%` Unique). On heavily delirious or high-DR Late maps where 2-support `Rending Dash` (`Rapid Attacks II` + `Momentum`) does not reliably score kills, the zero-kill backup (`Blood Rage` usable while moving + `Bait and Switch` automatic Deflect) produces `~0.514` Frenzy/s in Late (`~0.532/s` in Chase), sustaining `Eviscerate` at a **reduced cadence** rather than the full `0.966/s` (Late) / `0.891/s` (Chase) 3-Frenzy rate.
- **Late Provisional Budget Ceiling (`24.97D <= 25D`):** Late's ledger is `11.80D` exchange-verified + `2.88D` modeled jewels + `10.29D` unverified rare-slot shopping ceilings (`24.97D` provisional total); check rare 2H Greatsword and Chaos-res accessory prices before committing early in a league.
- **Offline Artifacts vs. `pob_links.json`:** Local `pob2/master_at_arms_sword_10stage.xml`, `.pob2.txt`, and `stages/*.build` reflect `main @ f466ac6`; `pob2/pob_links.json` is only updated on an explicit publish run (`sebbuild build maa`).
