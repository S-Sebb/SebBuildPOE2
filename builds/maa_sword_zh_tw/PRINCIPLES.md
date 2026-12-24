# Master at Arms Sword (`maa_sword_zh_tw`) — Build Principles & Modeling Summary

> **Build ID:** `maa_sword_zh_tw` · **Build Version:** `v9.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0.1` · **Language:** `zh-TW` · **Audited Against:** `origin/main @ 2147308` · **Live `poe.ninja`:** [`https://poe.ninja/poe2/pob/31fc2`](https://poe.ninja/poe2/pob/31fc2)

This document summarizes the **Master at Arms Sword** 10-stage PoE2 `1.0.1` architecture, verified `main @ 2147308` metrics from the shared C++17 Exact Global Passive-Tree DP Solver (`core/exact_tree_solver.py`), unified **3-axis criteria** (**Clearing**, **Expedition Clearing** at `4.0×` HP / `1.75×` Armour / `75%` Ele / `50%` Chaos, **Bossing**), unified 7-choice campaign rewards (`core/campaign_choices.py`), decoupled DEX+INT gear-attribute profiles (`core/gear_attributes.py`), Dash-first `Eviscerate` mapping paired with rare/tough-wave/boss **chronological WS3 Dual `Greentusk` `Engage`**, deterministic **Set II-only `Cyclone`** Combo protection, **`Swift Interruption` (`迅速打斷`)** Late & Chase anoints, **`Lightning Coil` (`雷語`)** Chase survivability (**`23,509.39`** WS2 & WS1 live PoB2 EHP), **`Eviscerate` vs. `Cyclone` vs. `Infernal Step`** & **Carn Dec 21 public-tech** benchmarks, confirmed PoE2 1.0.1 mechanics, official `zh-TW` export standards, and honest player caution points.

For shared PoE2 1.0.1 formulas (Exact Global DP Solver, unified 3-axis `fun_comfort`, `BASE_SKILL_GEM_SLOTS = 9`, 90/90 Lineage `Limit: 1`, `15` regular `unlockConstraint` nodes, `Light Stun`, chronological WS3 `Greentusk` & `Eviscerate` replay, live PoB2 `v0.26.0` EHP floors, shared `core/ehp_gate.py` & `core/stage_pack.py`, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Duelist1` Master at Arms Across All 10 Stages)

All 10 stages stay coherently on **Master at Arms (`Duelist1`)** with **`0` open Attribute bridges across all 10 stages**, **`0` dead leaves and `0` attr leaves across all 10 stages** (verified via manual 10-stage XML audit), **`0` travel-attribute flips across all 9 transitions**, **`0` respec** across `Act 1 → Act 6`, **`2/10` respec** on `Act 6 → Early`, **`0/10` respec** on `Early → Mid` (`Mid → Late` `66` removals / `0` flips / `1` asc respec / `19` WS reassignments; `Late → Chase` `63` removals / `0` flips / `0` asc respec / `19` WS reassignments), and **`0` Blink** (preserving PoE2's 0-CD Dodge Roll).

- **Unified 7 Campaign Choices (`core/campaign_choices.py`, verified in `maa_sword_results.json` & `master_at_arms_sword_10stage.xml` `<Config>`):**
  - Act 2 Valley of the Titans (`clan_relic=kabala`): **`+1 Charm Slot, 30% increased Charm Charges Gained`**
  - Act 3 Venom Crypts (`venom_draught=stone`): **`25% increased Stun Threshold`**
  - Act 4 Eye of Hinekora (`karui_lesson=kaom`): **`30% increased Global Armour, Evasion and Energy Shield`**
  - Act 4 Halls of the Dead Tattoos: **`+5% Fire Resistance`** (`ngamahu=fire_res`), **`+5% Cold Resistance`** (`tasalio=cold_res`), **`+5% Lightning Resistance`** (`tawhoa=light_res`)
  - Act 4 Abandoned Prison (`goddess_of_justice=life_flask`): **`30% increased Life Recovery from Flasks`**
- **Legal Skill Gem Slots Across All 10 Stages (`6/6/8/9/9/9/9/9/10/10`):** Act 1 runs `6/9` socketed gems + free default `Sword Slash` = `7` active skills (with **`Rending Dash`** — unlocks at char Lv14, exported Act 1 gem Lv5 — for early campaign travel), Acts 2–Mid run `6/8/9/9/9/9/9` with **`0` Unset Rings**, and Late & Chase equip **`1` honest `Unset Ring` (`潛能之戒`)** on Ring 2 (**`10/10` slots**) to fit `Worldcutter`, `Cyclone`, `Sand Scour`, `Rending Dash`, `Infernal Cry`, `Herald of Blood`, `War Banner`, `Eviscerate`, `Engage`, and `Berserk`.

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, `0` Attribute Bridges, `0` Unset Rings, `0` Gear Spirit)
| Stage | Level / Pts | Clear Skill | Boss Skill | Clear DPS | Boss DPS | Life | Spirit | Slots |
|---|---|---|---|---:|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Charged Slash` (`Light Att`, `Rage I`) + **`Rending Dash`** *(char Lv14 / gem Lv5)* | `Perforate` (`裂地刺穿`: `Conc Area`, `Brutality I`) | `466` | `589` | `550` | `30/30` | `6/9` *(+free `Sword Slash`)* |
| Act 2 | `Lv28` / `36p` | `Charged Slash` (`Rage I`, `Light Att`, `Mag Area I`) + `Rending Dash` | `Perforate` (`Conc Area`, `Rage I`, `Brutality II`) | `1,248` | `2,379` | `764` | `30/30` | `6/9` |
| Act 3 | `Lv44` / `56p` | `Cyclone` (`旋風斬`: `Mobility`, `Momentum`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `CC I`, `Brutality II`) | `3,725` | `5,309` | `1,510` | `60/60` | `8/9` |
| Act 4 | `Lv54` / `70p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `Heavy Swing`, `CC I`, `Brutality II`) | `11,926` | `17,394` | `2,045` | `60/60` | `9/9` |
| Act 5 | `Lv60` / `80p` | `Cyclone` (**`Mobility`, `Momentum`, `Rage III`, `Pin`**) | **Stun-safe `Worldcutter` (`滅世天切`)**: `Rage III`, `Rageforged I`, `CC II`, `Burgeon II` | `17,922` | `19,713` | `2,565` | `90/100` | `9/9` |
| Act 6 | `Lv65` / `89p` | `Cyclone` (**`Mobility`, `Momentum`, `Rage III`, `Pin`**) | **Stun-safe `Worldcutter`**: `Rage III`, `CC II`, `Rageforged II`, `Burgeon II` | `25,252` | `32,840` | `2,702` | `90/100` | `9/9` |

### Endgame Stages (`Early` → `Chase`, PoE2 1.0.1 + Unified 3-Axis + Exact Global DP Solver)
| Stage | Lv / Pts (WS2 Notables / Sockets / Attr Leaves) | Primary Clear Skill | Clear DPS (Ref %) | Exp Clear DPS (Ref %) | Boss 32M-HP Eff DPS (Ref %) | Steady / 32M TTK | Life / Static Phys MH | Live PoB2 EHP (WS2 / WS1) | Spirit / Slots | Fun / Criteria | Budget Status |
|---|---|---|---:|---:|---:|---:|---:|---|---|---|---|
| **Early** | `Lv75` / `99p` (`19` / `1` / `0`) | `Cyclone` (`Momentum`, `Mobility`, `Eff II`, `Rage III`) | `105,374` | `88,731` | `280,933` | `296.6k` / `113.91s` | `3,003` / `5,364` | `9,767` *(est)* | `70/100` / `9/9` | — | `4.97D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `109p` (`21` / `1` / `0`) | `Cyclone` (`Mag Area II`, `Momentum`, `Mobility`, `Rage III`) | `137,722` | `146,048` | **`660,293`** | `748.7k` / `48.46s` | `2,906` / `5,389` | `10,796` *(est)* | `100/100` / `9/9` | — | `5.97D <= 6D` *(prov)* |
| **Late** | `Lv95` / `119p` (`24` / `3` / `0`) | **Dash-first `Eviscerate` (`剔骨`, WS1 `Ruin` Splash)** | **`410,726`** (`97.5%`; `475.6k` pack) | **`351,216`** (`85.5%`) | **`1,035,624`** (`83.2%`) | `1.22M` / `30.90s` | `3,123` / `5,676` | **`12,750.86`** / **`12,623.65`** *(live)* | **`97/100`** / **`10/10`** | **`162.28` (`6/7`)** | **`14.91D <= 15.0D`** known (`24.99D <= 25D` prov) |
| **Chase** | `Lv98` / `122p` (**`28`** / **`3`** / **`0`**) | **Dash-first `Eviscerate` (`剔骨`, WS1 `Ruin` Splash)** | **`1,075,270`** (`79.3%`; `1,189.9k` pack) | **`1,431,612`** (`92.3%`) | **`2,753,921`** (`89.7%`) | **`3,834,243`** / **`11.62s`** | `3,112` / `5,653` | **`23,509.39`** / **`23,509.39`** *(live)* | **`142/162`** / **`10/10`** | **`173.35` (`6/7`)** | `571.81D` known *(Chase)* |

- **Verified Liquid-Emotion Anoints, Spirit & Tech Loadouts (`Rending Dash` restored across Late & Chase `10/10` bars; Set II-only `Cyclone` on Late & Chase):**
  - **Early:** Anoint **`Unbending` (`永不屈服`)** · `70/100` Sp (`Herald of Blood`, `Berserk` + `Precision I`) · `Cloak of Flame` · `9/9` slots (`0` Unset Rings).
  - **Mid:** Anoint **`Barbaric Strength` (`蠻荒之力`)** · `100/100` Sp (`Herald of Blood`, `Berserk` + `Vitality II`) · `Blood Price`, `Cloak of Flame`, `Hinekora's Sight` · `9/9` slots (`0` Unset Rings).
  - **Late:** Anoint **`Swift Interruption` (`迅速打斷`)** · **`97/100` Sp** (`hob_wb_berserk_prec1`: `Herald of Blood` + `Maim`, `War Banner` + `Daresso's Passion` + `Magnified Area II`, `Berserk` + `Precision I`) · `Blood Price`, `Cloak of Flame`, **`Atziri's Acuity`**, `Hinekora's Sight`, **`Unset Ring` (`潛能之戒`)**, WS3 **Dual `Greentusk`** (`Engage`: `Rapid Attacks II`, `Rage III`) · `Worldcutter` (`Combo Finisher II`, `Burgeon II`, `Rageforged II`, `Heavy Swing`, `Concentrated Area`) · Set II-only `Cyclone` (`Ancestral Call II`, `Rapid Attacks II`, `Rage III`, `Pure Brutality`) · `Sand Scour` (`Blazing Critical`, `Brutality II`, `Efficiency II`, `Rapid Attacks II`) · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Heft`, `Brutality II`, **`Heightened Charges`**) · `Rending Dash` (`Rapid Attacks II`, `Cooldown Recovery II`, `Rage III`, `Brutality II`) · `38.7%` clear walk MS (`31.9%` base) · Fun **`162.28` (`6/7`)**!
  - **Chase:** Anoint **`Swift Interruption` (`迅速打斷`)** on a rare **`Solar Amulet`** · **`142/162` Sp (`hob_wb_berserk_vit2` + `Cannibalism I` `食人 I`: `Herald of Blood` + `Vitality II`, `War Banner` + `Daresso's Passion` + `Prolonged Duration II` + `Magnified Area II`, `Berserk` + `Cannibalism I`)** · `Blood Price`, **`Lightning Coil` (`雷語`)**, `Mageblood`, `Cradle of Blood`, `Heart of the Well`, `Prism of Belief`, **`Unset Ring` (`潛能之戒`)**, WS3 **Dual `Greentusk`** (`Engage`: `Rapid Attacks II`, `Rage III`, `Heavy Swing`) · `Worldcutter` (`Heavy Swing`, `Burgeon II`, `Rageforged II`, `Concentrated Area`, `Combo Finisher II`) · Set II-only `Cyclone` (**`Vorana's Siege`**, `Close Combat II`, `Rapid Attacks II`, `Ancestral Call II`, `Rage III`) · `Sand Scour` (`Rapid Attacks II`, `Brutality II`, `Blazing Critical`, `Heft`, **`Perpetual Charge`** — zero second 30-Glory lockout!) · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Rageforged II`, **`Atalui's Bloodletting`**, **`Heightened Charges`**) · `Rending Dash` (`Close Combat II`, `Cooldown Recovery II`, `Rage III`, `Rapid Attacks II`, `Momentum`) · `35.4%` walk MS · **`3,834,243`** steady-state Boss DPS · **`23,509.39`** WS2 & WS1 live PoB2 EHP · Charms: `Thawing` + `Stone` + `Staunching` (`解凍` + `岩石` + `止血`)!

---

## 2. Clear-Skill, Archetype & Carn Public-Tech Comparison

Audited directly from `data/results/maa_sword_results.json` (`search_evidence.deep_audit_head_to_head`, `damage_optimum_ref`, and `search_meta.public_build_benchmarks`) under identical Late (`<= 15.0D` known / `<= 25D` total) and Chase budgets on the unified 3-axis criteria:

| Tier | Candidate / Archetype | Boss 32M Eff DPS (Ref %) | Clear DPS (Ref %) | Life / PoB EHP Est | Fun Criteria | Fun Score | Two-Phase Verdict |
|---|---|---:|---:|---:|---|---:|---|
| **Late**<br>Boss ref: `1.245M`<br>Clear ref: `421.1k` · Exp Clear ref: `410.7k` | **Dash-first `Eviscerate` + WS3 `Greentusk` (Shipped Winner, `10/10`)** | **`1,035,624`** (`83.2%`) | **`410,726`** (`97.5%`; `85.5%` Exp) | `3,123` / `12,867` *(live **`12,750.86`**)* | **`6/7`** | **`162.28`** | **PASS — Shipped Winner** (`eng_casts == 0` trash; H2H row `1.046M`, `410.7k`, fun `162.00`) |
| | `Cyclone` (MAA) | `1,226,870` (`98.5%`) | `150,413` (`35.7%`) | `3,052` / `12,678` | `3/7` | `83.87` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` (MAA) | `977,841` (`78.5%`) | `87,682` (`20.8%`) | `2,907` / `12,019` | `6/7` | `139.46` | Fails `75%` clear floor |
| | `Knight` (2H) | `376,616` (`30.2%`) | `24,970` (`5.9%`) | `3,052` / `14,315` | `4/7` | `130.37` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (Honourbound) | `191,794` (`15.4%`) | `17,569` (`4.2%`) | `3,052` / `14,916` | `4/7` | `140.11` | Fails boss/clear floors & `5/7` fun gate |
| | `The Taming` variant | `190,329` (`15.3%`) | `42,330` (`10.1%`) | `3,323` / `12,826` | `4/7` | `107.64` | Fails boss/clear floors & `5/7` fun gate |
| **Chase**<br>Boss ref: `3.070M`<br>Clear ref: `1.356M` · Exp Clear ref: `1.551M` | **Dash-first `Eviscerate` + WS3 `Greentusk` (Shipped Winner, `10/10`)** | **`2,753,921`** (`89.7%`) | **`1,075,270`** (`79.3%`; `92.3%` Exp) | `3,112` / `23,800` *(live **`23,509.39`**)* | **`6/7`** | **`173.35`** | **PASS — Shipped Winner** *(pre-DP H2H row: `2.461M`, `1.264M`, fun `176.42`)* |
| | `Cyclone` (MAA) | `2,376,474` (`77.4%`) | `857,418` (`63.3%`) | `3,051` / `17,612` | `4/7` | `112.52` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` (MAA) | `1,783,934` (`58.1%`) | `120,214` (`8.9%`) | `3,177` / `23,318` | `4/7` | `122.95` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (2H) | `1,087,138` (`35.4%`) | `209,076` (`15.4%`) | `3,263` / `22,820` | `4/7` | `143.83` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (Honourbound) | `895,671` (`29.2%`) | `252,002` (`18.6%`) | `3,121` / `17,651` | `5/7` | `138.40` | Fails boss & clear floors |

---

## 3. Confirmed PoE2 1.0.1 Mechanics & Official `zh-TW` Standards

1. **Chronological WS3 Dual `Greentusk` `Engage` (Tough Rares, Expedition Waves & Bosses Only):**
   - Dual `Greentusk` (`Greentusk.txt`) grants **`4.0s` Global `Parried`** (`2.0s` base `Keywords.txt:4144-4152` + `2 × 1.0s` global `parry_duration_ms_+`, **`3.75s` usable** after `0.25s` swap overhead, scaled to **`5.35s`** on Late by allocated `+40%` Parried Duration `Full Counter` + `Parry Debuff Duration`) plus `3` Frenzy Charges, modeled with separate nonlinear Armour strikes + 3-hit unified leech and strict `<= 1` Rage gain per `0.50s` ICD (clamping to `ws3_max_rage = 30`).
   - **Dash-first ordinary mapping (`eng_casts == 0` on trash):** Ordinary trash packs stay weapon-swap-free (`Rending Dash → Eviscerate`), while equipped WS3 Dual `Greentusk` `Engage` is allowed on `rarity == "rare" or mob_hp_mult > 1.5` (tough rares, `4.0×` HP / `75%` Ele / `50%` Chaos Expedition waves, and bosses) — lifting Late MAA Clear to **`410,726`** (`97.5%` opt) and restoring `Rending Dash` (`10/10` skills).
2. **Deterministic Set II-Only `Cyclone` Binding:**
   - Late & Chase bind `Cyclone` exclusively to **Set II** (`set1="false" set2="true"`) so transitioning from WS3 `Engage` into `Cyclone` lands cleanly on Set II (`Weapon Mastery: Malice` `8478`) and builds `8` Combo for `Worldcutter` with **zero weapon-swap Combo wipes** (`Keywords.txt:2594`). Set I (`Weapon Mastery: Ruin` `32805`) handles Dash-first clearing (`Eviscerate`, `Rending Dash`; `Rending Dash` lacks the `Strike` tag per `Rending_Dash.txt:45-57` and never receives `Ruin` Splash).
3. **Carn Dec 21 Public-Tech Findings, Honest `The Taming` & Active-Instance Glory Lockouts:**
   - `Momentum` grants **`0%` more damage** on teleporting `Eviscerate` (`sup_dex.lua:SupportMomentumPlayer`) while paying `120%` cost; `Ancestral Advantage` echoes are blocked on conditional skills (`Eviscerate`, `Worldcutter + Combo Finisher II`, `Keywords.txt:7827-7828`); `Version_1.0.0.txt:808,1130` removed passive-tree Armour Break (`Uruk's Smelting` / `Meginord's Pride` Sundered Armour require real active Armour Break).
   - `The Taming` models exact expected distinct ailments `sum(p_i) = 3 * p` with zero hidden Shock; active-instance Glory lockouts (`Keywords.txt:4444`) govern both `Worldcutter` and campaign `Sandblast`.
4. **Official `zh-TW` Export Standards:** Stage titles (`萬兵之主雙手劍 第 1 章` .. `頂配`), in-game `.build` descriptions, and PoB2 `<Notes>` use verbatim Traditional Chinese PoE2DB terms (`滅世天切`, `旋風斬`, `剔骨`, `風切突刺`, `綠牙交鋒`, `沙塵斬`, `沙暴衝擊`, `浴血之刃`, `裂地刺穿`, `煉獄戰吼`, `狙擊者印記`, `鮮血之捷`, `戰爭之旗`, `狂戰`, `活力 II`, `潛能之戒`, `永不屈服`, `蠻荒之力`, `迅速打斷`, `瘋狂鬥士`, `血之代價`, `血搖籃`, `烈炎之袍`, `雷語`, `悉妮蔻拉之眼`, `魔血`), zero false `擴散` splash claims on `Rending Dash`, and zero English leakage.

---

## 4. Honest Caution Points for Players

- **Boss Weapon-Set Discipline (`WS3 Engage → Set II Cyclone → Worldcutter`):** On Late & Chase bosses, hit once with WS3 Dual Greentusk `Engage` (`Parried` + `3` Frenzy), then press Set II-bound **`Cyclone`** to build `8` Combo → `Sand Scour` → `Infernal Cry` (→ `Cradle of Blood` on Chase) → `Worldcutter` (`勿切武`: never swap back to Set I or WS3 while holding Combo, or Combo resets to `0`). On ordinary map packs, just Dash-first (`Rending Dash → Eviscerate`)—only tap WS3 `Engage` on lone tough rares, tough Expedition waves, or bosses.
- **`Blood Price` + `Berserk` Drain Discipline:** `Blood Price` activates Blood Magic from Mid onward (`93.16%` Lv82 Pinnacle leech resistance, `40K` per-hit cap), and both Late (`hob_wb_berserk_prec1`) and Chase (`hob_wb_berserk_vit2`, `85.6%` combat Life trough, `-3.5` Life/s net idle drain while raging) run `Berserk` — keep leech active in combat and watch Rage drain between packs.
- **`Worldcutter` Channel Timing & Dodge Roll Cancel:** With `Concentrated Area` on Late (`1.74s` channel, `40.6%` Light Stun chance, `0.705` landing mult) and Chase (`1.91s` channel, `32.1%` Light Stun chance, `0.809` landing mult), release `Worldcutter` during boss recovery or `Sand Scour` Heavy Stun windows and cancel immediately with your preserved **0-CD Dodge Roll** if a lethal slam starts.
- **Late Provisional Budget Ceiling (`14.91D <= 15.0D` Known / `24.99D <= 25D` Total):** Late's ledger is **`10.98D` exchange-verified** + **`3.93D` modeled jewels** = **`14.91D` known** + **`10.08D` unverified per-slot rare shopping ceilings** across 6 rare/unpriced slots (`24.99D` provisional total); verify rare 2H Greatsword and `Unset Ring` (`潛能之戒`) prices early in a league.
- **Live `poe.ninja` Link vs. Offline Artifacts:** Local `pob2/master_at_arms_sword_10stage.xml`, `.pob2.txt`, `stages/*.build`, and `pob2/pob_links.json` (`https://poe.ninja/poe2/pob/31fc2`) all reflect `main @ 2147308`; future offline rebuilds (`--no-upload`) will not refresh `pob_links.json` until republished (`sebbuild build maa`).
