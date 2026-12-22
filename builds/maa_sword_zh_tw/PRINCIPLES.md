# Master at Arms Sword (`maa_sword_zh_tw`) — Build Principles & Modeling Summary

> **Build ID:** `maa_sword_zh_tw` · **Build Version:** `v9.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `zh-TW` · **Audited Against:** `origin/main @ 5521a76`

This document summarizes the **Master at Arms Sword** 10-stage architecture, verified `main @ 5521a76` metrics, Dash-first `Eviscerate` mapping paired with rare/boss-only **chronological WS3 Dual `Greentusk` `Engage`**, deterministic **Set II-only `Cyclone`** Combo protection, **`Eviscerate` vs. `Cyclone` vs. `Infernal Step`** & **Carn Dec 21 public-tech** benchmarks, confirmed PoE2 1.0 mechanics, official `zh-TW` export standards, and honest player caution points.

For shared PoE2 1.0 formulas (`BASE_SKILL_GEM_SLOTS = 9`, 90/90 Lineage `Limit: 1`, `fun_comfort`, `Light Stun`, chronological WS3 `Greentusk` & `Eviscerate` replay, live PoB2 `v0.26.0` EHP floors, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Duelist1` Master at Arms Across All 10 Stages)

All 10 stages stay coherently on **Master at Arms (`Duelist1`)** with **`0` travel-attribute flips across all 9 transitions**, **`0/10` respec** on both `Act 6 → Early` (`0` removals, `0` flips, `5` shared→WS2 reassignments) and `Early → Mid` (`0` removals, `0` flips, `3` WS reassignments; `Mid → Late` `60` removals / `0` flips / `24` WS reassignments; `Late → Chase` `46` removals / `0` flips / `17` WS reassignments), and **`0` Blink** (preserving PoE2's 0-CD Dodge Roll).

- **Legal Skill Gem Slots Across All 10 Stages (`6/6/8/9/9/9/9/9/10/10`):** Act 1 runs `6/9` socketed gems + free default `Sword Slash` = `7` active skills (now adding **`Rending Dash`** — unlocks at char Lv14, exported Act 1 gem Lv5 — for early campaign travel), Acts 2–Mid run `6/8/9/9/9/9/9` with **`0` Unset Rings**, and Late & Chase equip **`1` honest `Unset Ring` (`潛能之戒`)** on Ring 2 (`10/10` slots) to fit `Worldcutter`, `Cyclone`, `Sand Scour`, `Rending Dash`, `Infernal Cry`, `Herald of Blood`, `War Banner`, `Eviscerate`, `Engage`, and `Berserk` (Late) / `Sandblast` (Chase).

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, `0` Unset Rings, `0` Gear Spirit)
| Stage | Level / Pts | Clear Skill | Boss Skill | Clear DPS | Boss DPS | Life | Spirit | Slots |
|---|---|---|---|---:|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Charged Slash` (`Light Att`, `Rage I`) + **`Rending Dash`** *(char Lv14 / gem Lv5)* | `Perforate` (`裂地刺穿`: `Conc Area`, `Brutality I`) | `466` | `589` | `550` | `30/30` | `6/9` *(+free `Sword Slash`)* |
| Act 2 | `Lv28` / `36p` | `Charged Slash` (`Rage I`, `Light Att`, `Mag Area I`) + `Rending Dash` | `Perforate` (`Conc Area`, `Rage I`, `Brutality II`) | `1,248` | `2,379` | `764` | `30/30` | `6/9` |
| Act 3 | `Lv44` / `56p` | `Cyclone` (`旋風斬`: `Mobility`, `Momentum`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `CC I`, `Brutality II`) | `3,725` | `5,309` | `1,510` | `60/60` | `8/9` |
| Act 4 | `Lv54` / `70p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `Heavy Swing`, `CC I`, `Brutality II`) | `11,926` | `17,394` | `2,045` | `60/60` | `9/9` |
| Act 5 | `Lv60` / `80p` | `Cyclone` (**`Mobility`, `Momentum`, `Rage III`, `Pin`**; `-15.7%` MS, `27.31` Rage) | **Stun-safe `Worldcutter` (`滅世天切`)**: `Rage III`, `Rageforged I`, `CC II`, `Burgeon II` (`1.84s` ch, `1.29×` AoE) | `17,922` | `19,713` | `2,565` | `90/100` | `9/9` |
| Act 6 | `Lv65` / `89p` | `Cyclone` (**`Mobility`, `Momentum`, `Rage III`, `Pin`**; `-11.9%` MS, `27.67` Rage) | **Stun-safe `Worldcutter`**: `Rage III`, `CC II`, `Rageforged II`, `Burgeon II` (`1.67s` ch, `1.28×` AoE) | `25,652` | `30,244` | `2,702` | `90/100` | `9/9` |

*Campaign playfeel upgrades (PR #92):* Act 1 gains `Rending Dash` (`風切突刺`, char Lv14 unlock / gem Lv5) for immediate campaign mobility; Acts 5–6 `Cyclone` upgrades to `[Mobility, Momentum, Rage III, Pin]` for brisker spin movement (`-15.7% / -11.9%` effective MS) and high steady clear Rage (`27.31 / 27.67`).

### Endgame Stages (`Early` → `Chase`)
| Stage | Lv / Pts | Primary Clear Skill | Clear DPS (Ref %) | Boss 32M-HP Eff DPS Std / Exp (Ref %) | Exp Steady / TTK | Life / Static Phys MH | Live PoB2 EHP (WS2 / WS1) | Spirit / Slots | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---|---|---|---|
| **Early** | `Lv75` / `99p` | `Cyclone` (`Momentum`, `Mobility`, `Eff II`, `Rage III`) | `95,754` | `265,697` / `250,068` | `262.8k` / `127.97s` | `3,003` / `5,364` | `9,767` *(est)* | `70/100` / `9/9` | — | `4.97D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `109p` | `Cyclone` (`Mag Area II`, `Momentum`, `Mobility`, `Rage III`) | `111,552` | `561,780` / `521,127` | `581.8k` / `61.41s` | `2,906` / `5,389` | `10,796` *(est)* | `100/100` / `9/9` | — | `5.97D <= 6D` *(prov)* |
| **Late** | `Lv95` / `119p` | **Dash-first `Eviscerate` (`剔骨`, `10.87m` avg / `12.0m` cap, WS1 `Ruin` Splash)** | **`463,533`** (`100.0%`) | **`1,095,063`** (`82.8%`) / **`1,053,003`** (`82.7%`) | `1.27M` / `30.39s` | `3,130` / `5,736` | **`12,729.4`** / **`12,598.7`** *(live)* | **`97/100`** / **`10/10`** | `149.10` (`6/7`) | **`14.85D <= 15.0D`** known (`24.97D <= 25D` prov) |
| **Chase** | `Lv98` / `122p` | **Dash-first `Eviscerate` (`剔骨`, `9.78m` avg / `12.0m` cap, WS1 `Ruin` Splash)** | **`854,942`** (`79.5%`) | **`2,134,613`** (`77.1%`) / **`2,154,848`** (`76.7%` vs `2.809M` ref) | `2.92M` / **`14.85s`** | `3,146` / `5,612` | **`19,915.6`** / **`19,981.5`** *(live)* | **`97/162`** / **`10/10`** | **`166.53` (`6/7`)** | `574.30D` known *(Chase)* |

- **Verified Liquid-Emotion Anoints, Spirit & Tech Loadouts (`Slicing Winds` removed; `Rending Dash` restored on Late; Set II-only `Cyclone` on Late & Chase):**
  - **Early:** Anoint **`Unbending` (`永不屈服`)** · `70/100` Sp (`Herald of Blood`, `Berserk` + `Precision I`) · `Cloak of Flame` · `9/9` slots (`0` Unset Rings).
  - **Mid:** Anoint **`Barbaric Strength` (`蠻荒之力`)** · `100/100` Sp (`Herald of Blood`, `Berserk` + `Vitality II`) · `Blood Price`, `Cloak of Flame`, `Hinekora's Sight` · `9/9` slots (`0` Unset Rings).
  - **Late:** Anoint **`Combat Prowess` (`精準果斷`)** · **`97/100` Sp** (`Herald of Blood`, `War Banner` + `Daresso's Passion` + `Magnified Area II`, `Berserk` + `Precision I`) · `Blood Price`, `Cloak of Flame`, `Hinekora's Sight`, `Heart of the Well`, **`Unset Ring` (`潛能之戒`)**, WS3 **Dual `Greentusk`** (`Engage`: `Rapid Attacks II`, `Rage III`) · `Worldcutter` (`Combo Finisher II`, `Burgeon II`, `Rageforged II`, `Heavy Swing`, `Concentrated Area`) · Set II-only `Cyclone` (`Brutality II`, `Close Combat II`, `Rage III`, `Ancestral Call II`) · `Sand Scour` (`Rapid Attacks II`, `Brutality II`, `Blazing Critical`, `Heft`) · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Rageforged II`, `Brutality II`, **`Heightened Charges`**) · restored 4-sup `Rending Dash` (`Rapid Attacks II`, `Cooldown Recovery II`, `Rage III`, `Heft`) · `32.9%` clear walk MS (`26.1%` base).
  - **Chase:** Anoint **`Prism Guard` (`稜鏡守護`)** · **`97/162` Sp (`hob_wb_vit2`: `Herald of Blood` + `Vitality II`, `War Banner` + `Daresso's Passion` + `Prolonged Duration I` + `Magnified Area II` — zero `Berserk` life drain!)** · `Blood Price`, `Cloak of Flame`, `Hinekora's Sight`, `Mageblood`, `Cradle of Blood`, `Heart of the Well`, `Prism of Belief`, `Legacy of Trampletoe`, **`Unset Ring` (`潛能之戒`)**, WS3 **Dual `Greentusk`** (`Engage`: `Rapid Attacks II`, `Rage III`) · `Worldcutter` (`Concentrated Area`, **`Rakiata's Flow`**, `Heavy Swing`, `Burgeon II`, `Combo Finisher II`) · Set II-only `Cyclone` (`Vorana's Siege`, `Close Combat II`, `Rapid Attacks II`, `Ancestral Call II`, `Rage III`) · `Sand Scour` (`Rapid Attacks II`, `Brutality II`, `Blazing Critical`, `Heft`, **`Meginord's Pride`**) · `Sandblast` (`Close Combat II`, `Hourglass`, `Rageforged II`, `Concentrated Area`, **`Zerphi's Infamy`**) · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Rageforged II`, `Brutality II`, `Heft`) · 5-sup `Rending Dash` (`Rage III`, `Cooldown Recovery II`, `Rapid Attacks II`, `Brutality II`, `Momentum`) · `36.3%` clear walk MS (`29.6%` base).

---

## 2. Clear-Skill, Archetype & Carn Public-Tech Comparison

Audited directly from `data/results/maa_sword_results.json` (`search_evidence.deep_audit_head_to_head` and `search_meta.public_build_benchmarks`) under identical Late (`<= 15.0D` known / `<= 25D` total) and Chase budgets:

| Tier | Candidate / Archetype | Boss DPS Std / Exp (Min Ref %) | Clear DPS (Ref %) | Life / PoB EHP Est | Fun Criteria | Fun Score | Two-Phase Verdict |
|---|---|---:|---:|---:|---|---:|---|
| **Late**<br>Boss refs: `1.322M` Std / `1.274M` Exp<br>Clear ref: `463.5k` | **Dash-first `Eviscerate` + WS3 `Greentusk` (Shipped Winner, `10/10`)** | **`1,095,063` / `1,053,003`** (`82.7%`) | **`463,533`** (`100.0%`) | `3,130` / `12,816` *(live `12,729.4`)* | **`6/7`** | **`149.10`** | **PASS — Shipped Winner** (`eng_casts == 0` trash) |
| | `Cyclone` (MAA) | `1,288,431` / `1,243,721` (`97.6%`) | `118,025` (`25.5%`) | `3,108` / `12,732` | `3/7` | `80.93` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` (MAA) | `493,465` / `475,963` (`37.4%`) | `32,075` (`6.9%`) | `3,384` / `13,377` | `4/7` | `106.00` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (2H) | `393,027` / `363,800` (`28.6%`) | `86,790` (`18.7%`) | `3,259` / `12,229` | `4/7` | `107.74` | Fails boss/clear floors & `5/7` fun gate |
| | `Carn Dec 21` graft (`AB=0%`) | `789,322` / `764,469` | `167,295` | — / `11,243` | — | — | Fails `12k` EHP (`-758`), `15D` known cap (`34.54D`), sustain |
| **Chase**<br>Boss refs: `2.770M` Std / `2.809M` Exp<br>Clear ref: `1.075M` | **Dash-first `Eviscerate` + WS3 `Greentusk` (Shipped Winner, `10/10`)** | **`2,134,613` / `2,154,848`** (`76.7%`) | **`854,942`** (`79.5%`) | `3,146` / `19,121` *(live `19,915.6`)* | **`6/7`** | **`166.53`** | **PASS — Shipped Winner** *(pre-polish H2H row: `2.107M / 2.134M`, `849.8k`, fun `168.17`)* |
| | `Cyclone` (MAA) | `2,131,839` / `1,933,043` (`69.8%`) | `472,633` (`43.9%`) | `3,368` / `19,781` | `4/7` | `119.94` | Fails boss/clear floors & `5/7` fun gate |
| | `Infernal Step` (MAA) | `2,063,244` / `1,867,880` (`67.4%`) | `111,335` (`10.4%`) | `3,158` / `18,603` | `4/7` | `117.84` | Fails boss/clear floors & `5/7` fun gate |
| | `Knight` (2H) | `1,050,568` / `1,036,222` (`37.4%`) | `136,520` (`12.7%`) | `3,176` / `20,257` | `4/7` | `141.93` | Fails boss/clear floors & `5/7` fun gate |
| | `Carn Dec 21` graft (`AB=0%`) | `1,564,850` / `1,568,166` | `254,188` | — / `14,668` | — | — | Fails `15k` EHP (`-333`) & sustain |

---

## 3. Confirmed 1.0 Mechanics & Official `zh-TW` Standards

1. **Chronological WS3 Dual `Greentusk` `Engage` (Rare & Boss Only, `maa_sword/engine.py:2310-2312,6433-6490,7360-7371,8503,14845`):**
   - Dual `Greentusk` grants **`4.0s` Global `Parried`** (`2.0s` base `Keywords.txt:4144-4152` + `2 × 1.0s` global `parry_duration_ms_+`, **`3.75s` usable** after `0.25s` swap overhead) plus `3` Frenzy Charges (`Engage` Lv21 Late / Lv25 Chase), modeled with separate nonlinear Armour strikes + 3-hit unified leech (`2` strikes + `1` explosion) and strict `<= 1` Rage gain per `0.50s` ICD (clamping to `ws3_max_rage = 30`).
   - **Dash-first ordinary mapping (`eng_casts == 0` on trash):** Chronological 4-scenario `Eviscerate` replay (`maa_sword/engine.py:15385-16620`) keeps `eng_casts == 0` across `dense_packs` (`581.3k` Late / `1.097M` Chase), `multi_pack_chain` (`471.4k` / `804.9k`), and `sparse_packs` (`108.3k` / `212.2k`), reserving WS3 `Engage` strictly for `tough_rare` (**`3` casts**, `756.7k` Late / `1.539M` Chase) and boss openers (`43/48` `Worldcutter` casts Parried-covered in Late).
2. **Deterministic Set II-Only `Cyclone` Binding & `Rageforged II` Fresh-Channel Fallback (`maa_sword/builder.py:5232-5237`, `maa_sword/engine.py:15543-15558,15808-15816`):**
   - Late & Chase bind `Cyclone` exclusively to **Set II** (`set1="false" set2="true"`) so transitioning from WS3 `Engage` into `Cyclone` lands cleanly on Set II (`Weapon Mastery: Malice` `8478`) and builds `8` Combo for `Worldcutter` with **zero weapon-swap Combo wipes** (`Keywords.txt:2594`). Set I (`Weapon Mastery: Ruin` `32805`) handles Dash-first clearing (`Eviscerate`, `Rending Dash`; `Rending Dash` lacks the `Strike` tag per `Rending_Dash.txt:45-57` and never receives `Ruin` Splash).
   - Fallback `Cyclone` uses its real Set II stats (`use_ws1=False`) and, when `Rageforged II` is socketed on `Cyclone`, triggers it on fresh channel starts when `Rage >= 10` (`7.0` expected Rage spend for `1.35×` damage across the channel; neither shipped Cyclone sockets `Rageforged II`).
3. **Carn Dec 21 Public-Tech Findings, Honest `The Taming` & Active-Instance Glory Lockouts:**
   - `Momentum` grants **`0%` more damage** on teleporting `Eviscerate` (`sup_dex.lua:SupportMomentumPlayer`: teleportation does not count toward distance travelled) while paying `120%` cost; `Ancestral Advantage` echoes are blocked on conditional skills (`Eviscerate`, `Worldcutter + Combo Finisher II`, `Keywords.txt:7827-7828`); `Version_1.0.0.txt:808,1130` removed passive-tree Armour Break (`Uruk's Smelting` / `Meginord's Pride` Sundered Armour require real active Armour Break).
   - `The Taming` (`maa_sword/engine.py:6233,14735`) models exact expected distinct ailments `sum(p_i) = 3 * p` with zero hidden Shock (`221.1k` Late / `806.3k` Chase boss).
   - Active-instance Glory lockouts (`Keywords.txt:4444`) govern both `Worldcutter` (`maa_sword/engine.py:6837,7086,8013`) and campaign `Sandblast` (`maa_sword/campaign_opt.py:4320,4467`).
4. **Official `zh-TW` Export Standards:** Stage titles (`萬兵之主雙手劍 第 1 章` .. `頂配`), `<= 6`-line in-game `.build` descriptions (`<= 45` Latin cols counting CJK=2), and PoB2 `<Notes>` use verbatim Traditional Chinese PoE2DB terms (`滅世天切`, `旋風斬`, `剔骨`, `風切突刺`, `綠牙交鋒`, `沙塵斬`, `沙暴`, `浴血之刃`, `裂地刺穿`, `煉獄戰吼`, `狙擊者印記`, `鮮血之捷`, `戰爭之旗`, `狂戰`, `活力 II`, `潛能之戒`, `永不屈服`, `蠻荒之力`, `精準果斷`, `稜鏡守護`, `血之代價`, `血搖籃`, `烈炎之袍`, `悉妮蔻拉之眼`, `魔血`), zero false `擴散` splash claims on `Rending Dash`, and zero English leakage.

---

## 4. Honest Caution Points for Players

- **Boss Weapon-Set Discipline (`WS3 Engage → Set II Cyclone → Worldcutter`):** On Late & Chase bosses, hit once with WS3 Dual Greentusk `Engage` (`Parried` + `3` Frenzy), then press Set II-bound **`Cyclone`** to build `8` Combo → `Sand Scour` → `Infernal Cry` → `Worldcutter` (`勿切武`: never swap back to Set I or WS3 while holding Combo, or Combo resets to `0`). On ordinary map packs, just Dash-first (`Rending Dash → Eviscerate`)—only tap WS3 `Engage` on lone tough rares or bosses.
- **Late `Berserk` Drain vs. Chase Zero-Drain `hob_wb_vit2`:** `Blood Price` activates Blood Magic from Mid onward (`93.16%` Lv82 Pinnacle leech resistance, `40K` per-hit cap). Late still runs `Berserk` (`91.14%` combat Life trough, `-94.5` Life/s idle drain while raging — keep leech active in combat). Chase upgrades to **`hob_wb_vit2`** (`Herald of Blood + War Banner + Vitality II`, **`0` Berserk drain**, `+84.9` Life/s idle net regen, `82.9%` combat trough).
- **`Worldcutter` Channel Timing & Dodge Roll Cancel:** With `Concentrated Area` on Late (`1.66s` channel, `42.4%` Light Stun chance, `0.702` landing mult) and Chase (`1.95s` channel, `77.3%` Light Stun chance, `0.650` landing mult), release `Worldcutter` during boss recovery or `Sand Scour` Heavy Stun windows and cancel immediately with your preserved **0-CD Dodge Roll** if a lethal slam starts.
- **Late Provisional Budget Ceiling (`14.85D <= 15.0D` Known / `24.97D <= 25D` Total):** Late's ledger is **`10.92D` exchange-verified** + **`3.93D` modeled jewels** = **`14.85D` known** + **`10.12D` unverified per-slot rare shopping ceilings** across 7 rare/unpriced slots (`24.97D` provisional total); verify rare 2H Greatsword and `Unset Ring` (`潛能之戒`) prices early in a league.
- **Offline Artifacts vs. `pob_links.json`:** Local `pob2/master_at_arms_sword_10stage.xml`, `.pob2.txt`, `stages/*.build`, and `pob2/pob_links.json` (`https://poe.ninja/poe2/pob/31328`) all reflect `main @ 5521a76`; future offline rebuilds (`--no-upload`) will not refresh `pob_links.json` until republished (`sebbuild build maa`).
