# Master at Arms Sword (`maa_sword_zh_tw`) — Build Principles & Modeling Summary

> **Build ID:** `maa_sword_zh_tw` · **Build Version:** `v9.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `zh-TW` · **Audited Against:** `origin/main @ 4cfd836` · **Live `poe.ninja`:** [`https://poe.ninja/poe2/pob/31c68`](https://poe.ninja/poe2/pob/31c68)

This document summarizes the **Master at Arms Sword** 10-stage architecture, verified `main @ 4cfd836` metrics from the shared C++17 Exact Global Passive-Tree DP Solver (`core/exact_tree_solver.py`), unified 7-choice campaign rewards (`core/campaign_choices.py`), decoupled DEX+INT gear-attribute profiles (`core/gear_attributes.py`), Dash-first `Eviscerate` mapping paired with rare/boss-only **chronological WS3 Dual `Greentusk` `Engage`**, deterministic **Set II-only `Cyclone`** Combo protection, **`Lightning Coil` + `Tempered Defences` (`緩和防禦`)** Chase survivability (**`32,235.98`** WS2 / **`27,745.50`** WS1 live PoB2 EHP), **`Eviscerate` vs. `Cyclone` vs. `Infernal Step`** & **Carn Dec 21 public-tech** benchmarks, confirmed PoE2 1.0 mechanics, official `zh-TW` export standards, and honest player caution points.

For shared PoE2 1.0 formulas (Exact Global DP Solver, `BASE_SKILL_GEM_SLOTS = 9`, 90/90 Lineage `Limit: 1`, `15` regular `unlockConstraint` nodes, `fun_comfort`, `Light Stun`, chronological WS3 `Greentusk` & `Eviscerate` replay, live PoB2 `v0.26.0` EHP floors, shared `core/ehp_gate.py` & `core/stage_pack.py`, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Duelist1` Master at Arms Across All 10 Stages)

All 10 stages stay coherently on **Master at Arms (`Duelist1`)** with **`0` open Attribute bridges across all 10 stages**, **`0` attr leaves across all endgame stages**, **`0` travel-attribute flips across all 9 transitions**, **`0` respec** across `Act 1 → Act 6`, **`2/10` respec** on `Act 6 → Early` (`2` removals, `0` flips, `5` shared→WS2 reassignments), **`0/10` respec** on `Early → Mid` (`0` removals, `0` flips, `3` WS reassignments; `Mid → Late` `68` removals / `0` flips / `1` asc respec / `17` WS reassignments; `Late → Chase` `68` removals / `0` flips / `0` asc respec / `17` WS reassignments), and **`0` Blink** (preserving PoE2's 0-CD Dodge Roll).

- **Unified 7 Campaign Choices (`core/campaign_choices.py`, verified in `maa_sword_results.json` & `master_at_arms_sword_10stage.xml` `<Config>`):**
  - Act 2 Valley of the Titans (`clan_relic=kabala`): **`+1 Charm Slot, 30% increased Charm Charges Gained`**
  - Act 3 Venom Crypts (`venom_draught=stone`): **`25% increased Stun Threshold`**
  - Act 4 Eye of Hinekora (`karui_lesson=kaom`): **`30% increased Global Armour, Evasion and Energy Shield`**
  - Act 4 Halls of the Dead Tattoos: **`+5% Fire Resistance`** (`ngamahu=fire_res`), **`+5% Cold Resistance`** (`tasalio=cold_res`), **`+5% Lightning Resistance`** (`tawhoa=light_res`)
  - Act 4 Abandoned Prison (`goddess_of_justice=life_flask`): **`30% increased Life Recovery from Flasks`**
- **Legal Skill Gem Slots Across All 10 Stages (`6/6/8/9/9/9/9/9/10/10`):** Act 1 runs `6/9` socketed gems + free default `Sword Slash` = `7` active skills (with **`Rending Dash`** — unlocks at char Lv14, exported Act 1 gem Lv5 — for early campaign travel), Acts 2–Mid run `6/8/9/9/9/9/9` with **`0` Unset Rings**, and Late & Chase equip **`1` honest `Unset Ring` (`潛能之戒`)** on Ring 2 (`10/10` slots) to fit `Worldcutter`, `Cyclone`, `Sand Scour`, `Rending Dash`, `Infernal Cry`, `Herald of Blood`, `War Banner`, `Eviscerate`, `Engage`, and `Berserk` (Late) / `Sandblast` (Chase).

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, `0` Attribute Bridges, `0` Unset Rings, `0` Gear Spirit)
| Stage | Level / Pts | Clear Skill | Boss Skill | Clear DPS | Boss DPS | Life | Spirit | Slots |
|---|---|---|---|---:|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Charged Slash` (`Light Att`, `Rage I`) + **`Rending Dash`** *(char Lv14 / gem Lv5)* | `Perforate` (`裂地刺穿`: `Conc Area`, `Brutality I`) | `466` | `589` | `550` | `30/30` | `6/9` *(+free `Sword Slash`)* |
| Act 2 | `Lv28` / `36p` | `Charged Slash` (`Rage I`, `Light Att`, `Mag Area I`) + `Rending Dash` | `Perforate` (`Conc Area`, `Rage I`, `Brutality II`) | `1,248` | `2,379` | `764` | `30/30` | `6/9` |
| Act 3 | `Lv44` / `56p` | `Cyclone` (`旋風斬`: `Mobility`, `Momentum`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `CC I`, `Brutality II`) | `3,725` | `5,309` | `1,510` | `60/60` | `8/9` |
| Act 4 | `Lv54` / `70p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `Heavy Swing`, `CC I`, `Brutality II`) | `11,926` | `17,394` | `2,045` | `60/60` | `9/9` |
| Act 5 | `Lv60` / `80p` | `Cyclone` (**`Mobility`, `Momentum`, `Rage III`, `Pin`**) | **Stun-safe `Worldcutter` (`滅世天切`)**: `Rage III`, `Rageforged I`, `CC II`, `Burgeon II` | `17,922` | `19,713` | `2,565` | `90/100` | `9/9` |
| Act 6 | `Lv65` / `89p` | `Cyclone` (**`Mobility`, `Momentum`, `Rage III`, `Pin`**) | **Stun-safe `Worldcutter`**: `Rage III`, `CC II`, `Rageforged II`, `Burgeon II` | `25,252` | `32,840` | `2,702` | `90/100` | `9/9` |

### Endgame Stages (`Early` → `Chase`, Shared C++17 Exact Global Passive-Tree DP Solver)
| Stage | Lv / Pts (WS2 Notables / Sockets / Attr Leaves) | Primary Clear Skill | Clear DPS (Ref %) | Boss 32M-HP Eff DPS Std / Exp (Ref %) | Exp Steady / TTK | Life / Static Phys MH | Live PoB2 EHP (WS2 / WS1) | Spirit / Slots | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---|---|---|---|
| **Early** | `Lv75` / `99p` (`19` / `1` / `0`) | `Cyclone` (`Momentum`, `Mobility`, `Eff II`, `Rage III`) | `95,754` | `265,697` / `250,068` | `262.8k` / `127.97s` | `3,003` / `5,364` | `9,767` *(est)* | `70/100` / `9/9` | — | `4.97D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `109p` (`21` / `1` / `0`) | `Cyclone` (`Mag Area II`, `Momentum`, `Mobility`, `Rage III`) | `111,552` | **`595,009`** / **`528,322`** | `616.1k` / `60.57s` | `2,906` / `5,389` | `10,796` *(est)* | `100/100` / `9/9` | — | `5.97D <= 6D` *(prov)* |
| **Late** | `Lv95` / `119p` (`24` / `3` / `0`) | **Dash-first `Eviscerate` (`剔骨`, `10.65m` avg / `12.0m` cap, WS1 `Ruin` Splash)** | **`400,498`** (`76.8%`; `463.8k` pack) | **`987,355`** / **`964,682`** (`78.6%` boss ratio) | `1.13M` / `33.17s` | `3,123` / `5,676` | **`12,750.86`** / **`12,623.65`** *(live)* | **`97/100`** / **`10/10`** | **`159.73` (`6/7`)** | **`14.91D <= 15.0D`** known (`24.99D <= 25D` prov) |
| **Chase** | `Lv98` / `122p` (**`29`** / **`3`** / **`0`**) | **Dash-first `Eviscerate` (`剔骨`, `8.83m` avg / `12.0m` cap, WS1 `Ruin` Splash)** | **`887,068`** (`75.2%`; `981.6k` pack) | **`2,144,749`** / **`2,173,146`** (`75.9%` boss ratio) | **`3,198,815`** / **`14.73s`** | `3,123` / `5,942` | **`32,235.98`** / **`27,745.50`** *(live)* | **`97/162`** / **`10/10`** | **`175.90` (`6/7`)** | `585.31D` known *(Chase)* |

- **Verified Liquid-Emotion Anoints, Spirit & Tech Loadouts (`Slicing Winds` removed; `Rending Dash` restored on Late; Set II-only `Cyclone` on Late & Chase):**
  - **Early:** Anoint **`Unbending` (`永不屈服`)** · `70/100` Sp (`Herald of Blood`, `Berserk` + `Precision I`) · `Cloak of Flame` · `9/9` slots (`0` Unset Rings).
  - **Mid:** Anoint **`Barbaric Strength` (`蠻荒之力`)** · `100/100` Sp (`Herald of Blood`, `Berserk` + `Vitality II`) · `Blood Price`, `Cloak of Flame`, `Hinekora's Sight` · `9/9` slots (`0` Unset Rings).
  - **Late:** Anoint **`Combat Prowess` (`精準果斷`)** · **`97/100` Sp** (`Herald of Blood`, `War Banner` + `Daresso's Passion` + `Magnified Area II` + `Prolonged Duration I`, `Berserk` + `Precision I`) · `Blood Price`, `Cloak of Flame`, **`Atziri's Acuity`**, `Hinekora's Sight`, **`Unset Ring` (`潛能之戒`)**, WS3 **Dual `Greentusk`** (`Engage`: `Rapid Attacks II`, `Rage III`) · `Worldcutter` (`Combo Finisher II`, `Burgeon II`, `Rageforged II`, `Heavy Swing`, `Concentrated Area`) · Set II-only `Cyclone` (`Close Combat II`, `Rapid Attacks II`, `Rage III`, `Ancestral Call II`) · `Sand Scour` (`Rapid Attacks II`, `Brutality II`, `Efficiency II`, `Heft`) · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Rageforged II`, `Brutality II`, **`Heightened Charges`**) · restored 4-sup `Rending Dash` (`Rapid Attacks II`, `Cooldown Recovery II`, `Rage III`, `Heft`) · `32.9%` clear walk MS (`26.1%` base) · Fun **`159.73`** (+10.27 from exact global tree optimization!).
  - **Chase:** Anoint **`Tempered Defences` (`緩和防禦`)** on a rare **`Solar Amulet`** (`+49 Spirit`, `+3 Melee`, `+20 All Attrs`) · **`97/162` Sp (`hob_wb_vit2`: `Herald of Blood` + `Vitality II`, `War Banner` + `Daresso's Passion` + `Prolonged Duration I` — zero `Berserk` life drain!)** · `Blood Price`, **`Lightning Coil` (`雷語`)**, `Mageblood`, `Cradle of Blood`, `Time-Lost Emerald`, `Heart of the Well`, `Prism of Belief`, `Legacy of Trampletoe`, **`Unset Ring` (`潛能之戒`)**, WS3 **Dual `Greentusk`** (`Engage`: `Rapid Attacks II`, `Rage III`) · `Worldcutter` (`Concentrated Area`, **`Rakiata's Flow`**, `Rageforged II`, `Burgeon II`, `Combo Finisher II`) · Set II-only `Cyclone` (**`Rageforged II`**, `Close Combat II`, `Rapid Attacks II`, `Ancestral Call II`, `Rage III`) · `Sand Scour` (`Rapid Attacks II`, `Brutality II`, `Blazing Critical`, `Heft`, **`Meginord's Pride`**) · `Sandblast` (`Close Combat II`, `Hourglass`, `Rageforged II`, `Concentrated Area`, **`Zerphi's Infamy`**) · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Heft`, **`Atalui's Bloodletting`**, **`Heightened Charges`**) · 5-sup `Rending Dash` (`Rapid Attacks II`, `Cooldown Recovery II`, `Rage III`, `Close Combat II`, `Momentum`) · `29.6%` walk MS · **`3,198,815`** `exp_steady_state_dps` (+7.0%) · **`32,235.98`** WS2 / **`27,745.50`** WS1 live PoB2 EHP!

---

## 2. Clear-Skill, Archetype & Carn Public-Tech Comparison

Audited directly from `data/results/maa_sword_results.json` (`search_evidence.deep_audit_head_to_head`, `damage_optimum_ref`, and `search_meta.public_build_benchmarks`) under identical Late (`<= 15.0D` known / `<= 25D` total) and Chase budgets:

| Tier | Candidate / Archetype | Boss DPS Std / Exp (Min Ref %) | Clear DPS (Ref %) | Life / PoB EHP Est | Fun Criteria | Fun Score | Two-Phase Verdict |
|---|---|---:|---:|---:|---|---:|---|
| **Late**<br>Boss refs: `1.280M` Std / `1.222M` Exp<br>Clear ref: `521.4k` | **Dash-first `Eviscerate` + WS3 `Greentusk` (Shipped Winner, `10/10`)** | **`987,355` / `964,682`** (`78.6%`) | **`400,498`** (`76.8%`) | `3,123` / `12,867` *(live **`12,750.86`**)* | **`6/7`** | **`159.73`** | **PASS — Shipped Winner** (`eng_casts == 0` trash; pre-polish H2H row `993k/963k`, fun `159.51`) |
| | `Cyclone` (MAA) | `1,186,921` / `1,166,619` (`95.4%`) | `159,018` (`30.5%`) | `3,130` / `12,816` | `3/7` | `76.07` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` (MAA) | `565,489` / `561,935` (`46.0%`) | `36,156` (`6.9%`) | `3,384` / `12,913` | `4/7` | `122.24` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (2H) | `491,807` / `460,181` (`37.6%`) | `39,923` (`7.7%`) | `3,059` / `14,156` | `1/7` | `92.51` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (Honourbound) | `235,588` / `224,705` (`18.4%`) | `28,055` (`5.4%`) | `3,059` / `14,674` | `4/7` | `128.14` | Fails boss/clear floors & `5/7` fun gate |
| | `Carn Dec 21` graft (`AB=0%`) | `644,286` / `606,318` | `153,708` | — / `11,137` | — | — | Fails `12k` EHP (`-863`), `15D` known cap (`34.60D`), sustain |
| **Chase**<br>Boss refs: `2.784M` Std / `2.837M` Exp<br>Clear ref: `1.175M` | **Dash-first `Eviscerate` + WS3 `Greentusk` (Shipped Winner, `10/10`)** | **`2,144,749` / `2,173,146`** (`75.9%`) | **`887,068`** (`75.2%`) | `3,123` / `30,755` *(live **`32,235.98`**)* | **`6/7`** | **`175.90`** | **PASS — Shipped Winner** *(pre-polish H2H row: `2.126M / 2.153M`, `906.5k`, fun `173.07`)* |
| | `Cyclone` (MAA) | `2,175,966` / `2,314,171` (`78.2%`) | `493,905` (`42.0%`) | `3,366` / `25,357` | `3/7` | `113.62` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` (MAA) | `1,819,850` / `1,819,850` (`65.4%`) | `118,416` (`10.1%`) | `3,156` / `23,846` | `6/7` | `151.44` | Fails boss & clear floors |
| | `Knight` (2H) | `1,020,963` / `1,020,963` (`36.7%`) | `128,288` (`10.9%`) | `3,274` / `23,294` | `4/7` | `142.78` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (Honourbound) | `713,831` / `732,889` (`25.6%`) | `190,841` (`16.2%`) | `3,110` / `17,592` | `5/7` | `139.30` | Fails boss & clear floors |

---

## 3. Confirmed 1.0 Mechanics & Official `zh-TW` Standards

1. **Chronological WS3 Dual `Greentusk` `Engage` (Rare & Boss Only):**
   - Dual `Greentusk` grants **`4.0s` Global `Parried`** (`2.0s` base `Keywords.txt:4144-4152` + `2 × 1.0s` global `parry_duration_ms_+`, **`3.75s` usable** after `0.25s` swap overhead) plus `3` Frenzy Charges (`Engage` Lv19 Late / Lv20 Chase), modeled with separate nonlinear Armour strikes + 3-hit unified leech (`2` strikes + `1` explosion) and strict `<= 1` Rage gain per `0.50s` ICD (clamping to `ws3_max_rage = 30`).
   - **Dash-first ordinary mapping (`eng_casts == 0` on trash):** Chronological 4-scenario `Eviscerate` replay keeps `eng_casts == 0` across `dense_packs` (`507.7k` Late / `1.201M` Chase), `multi_pack_chain` (`408.7k` / `806.5k`), and `sparse_packs` (`74.3k` / `131.4k`), reserving WS3 `Engage` strictly for `tough_rare` (**`3` casts**, `668.0k` Late / `1.717M` Chase) and boss openers.
2. **Deterministic Set II-Only `Cyclone` Binding & `Rageforged II` Fresh-Channel Fallback:**
   - Late & Chase bind `Cyclone` exclusively to **Set II** (`set1="false" set2="true"`) so transitioning from WS3 `Engage` into `Cyclone` lands cleanly on Set II (`Weapon Mastery: Malice` `8478`) and builds `8` Combo for `Worldcutter` with **zero weapon-swap Combo wipes** (`Keywords.txt:2594`). Set I (`Weapon Mastery: Ruin` `32805`) handles Dash-first clearing (`Eviscerate`, `Rending Dash`; `Rending Dash` lacks the `Strike` tag per `Rending_Dash.txt:45-57` and never receives `Ruin` Splash).
   - Fallback `Cyclone` uses its real Set II stats (`use_ws1=False`) and, on Chase where `Cyclone` sockets `Rageforged II`, spends `7.0` expected Rage on fresh channel starts when `Rage >= 10` for `1.35×` damage across the channel until broken by another skill.
3. **Carn Dec 21 Public-Tech Findings, Honest `The Taming` & Active-Instance Glory Lockouts:**
   - `Momentum` grants **`0%` more damage** on teleporting `Eviscerate` (`sup_dex.lua:SupportMomentumPlayer`) while paying `120%` cost; `Ancestral Advantage` echoes are blocked on conditional skills (`Eviscerate`, `Worldcutter + Combo Finisher II`, `Keywords.txt:7827-7828`); `Version_1.0.0.txt:808,1130` removed passive-tree Armour Break (`Uruk's Smelting` / `Meginord's Pride` Sundered Armour require real active Armour Break).
   - `The Taming` models exact expected distinct ailments `sum(p_i) = 3 * p` with zero hidden Shock (`264.2k` Late / `499.2k` Chase Std boss).
   - Active-instance Glory lockouts (`Keywords.txt:4444`) govern both `Worldcutter` and campaign `Sandblast`.
4. **Official `zh-TW` Export Standards:** Stage titles (`萬兵之主雙手劍 第 1 章` .. `頂配`), in-game `.build` descriptions, and PoB2 `<Notes>` use verbatim Traditional Chinese PoE2DB terms (`滅世天切`, `旋風斬`, `剔骨`, `風切突刺`, `綠牙交鋒`, `沙塵斬`, `沙暴衝擊`, `浴血之刃`, `裂地刺穿`, `煉獄戰吼`, `狙擊者印記`, `鮮血之捷`, `戰爭之旗`, `狂戰`, `活力 II`, `潛能之戒`, `永不屈服`, `蠻荒之力`, `精準果斷`, `緩和防禦`, `血之代價`, `血搖籃`, `烈炎之袍`, `雷語`, `悉妮蔻拉之眼`, `魔血`), zero false `擴散` splash claims on `Rending Dash`, and zero English leakage.

---

## 4. Honest Caution Points for Players

- **Boss Weapon-Set Discipline (`WS3 Engage → Set II Cyclone → Worldcutter`):** On Late & Chase bosses, hit once with WS3 Dual Greentusk `Engage` (`Parried` + `3` Frenzy), then press Set II-bound **`Cyclone`** to build `8` Combo → `Sand Scour` → `Infernal Cry` → `Worldcutter` (`勿切武`: never swap back to Set I or WS3 while holding Combo, or Combo resets to `0`). On ordinary map packs, just Dash-first (`Rending Dash → Eviscerate`)—only tap WS3 `Engage` on lone tough rares or bosses.
- **Late `Berserk` Drain vs. Chase Zero-Drain `hob_wb_vit2`:** `Blood Price` activates Blood Magic from Mid onward (`93.16%` Lv82 Pinnacle leech resistance, `40K` per-hit cap). Late still runs `Berserk` (`92.8%` combat Life trough — keep leech active in combat). Chase upgrades to **`hob_wb_vit2`** (`Herald of Blood + War Banner + Vitality II`, **`0` Berserk drain**, `82.8%` combat trough) paired with **`Lightning Coil` (`雷語`) + `Tempered Defences` (`緩和防禦`)** for **`32,235.98` WS2 / `27,745.50` WS1 live PoB2 EHP**.
- **`Worldcutter` Channel Timing & Dodge Roll Cancel:** With `Concentrated Area` on Late (`1.60s` channel, `40.6%` Light Stun chance, `0.725` landing mult) and Chase (`1.95s` channel, `56.8%` Light Stun chance, `0.650` landing mult), release `Worldcutter` during boss recovery or `Sand Scour` Heavy Stun windows and cancel immediately with your preserved **0-CD Dodge Roll** if a lethal slam starts.
- **Late Provisional Budget Ceiling (`14.91D <= 15.0D` Known / `24.99D <= 25D` Total):** Late's ledger is **`10.98D` exchange-verified** + **`3.93D` modeled jewels** = **`14.91D` known** + **`10.08D` unverified per-slot rare shopping ceilings** across 6 rare/unpriced slots (`24.99D` provisional total); verify rare 2H Greatsword and `Unset Ring` (`潛能之戒`) prices early in a league.
- **Live `poe.ninja` Link vs. Offline Artifacts:** Local `pob2/master_at_arms_sword_10stage.xml`, `.pob2.txt`, `stages/*.build`, and `pob2/pob_links.json` (`https://poe.ninja/poe2/pob/31c68`) all reflect `main @ 4cfd836`; future offline rebuilds (`--no-upload`) will not refresh `pob_links.json` until republished (`sebbuild build maa`).
