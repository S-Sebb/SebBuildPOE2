# Master at Arms Sword (`maa_sword_zh_tw`) — Build Principles & Modeling Summary

> **Build ID:** `maa_sword_zh_tw` · **Build Version:** `v9.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `zh-TW` · **Audited Against:** `origin/main @ 736a84c`

This document summarizes the **Master at Arms Sword** 10-stage architecture, verified `main @ 736a84c` metrics, **`Eviscerate` vs. `Cyclone` vs. `Infernal Step`** comparison, confirmed PoE2 1.0 mechanics (strict Set I/II Weapon Mastery isolation, chronological 4-scenario `Eviscerate` replay, `Uruk's Smelting` & `Zerphi's Infamy` outcomes, honest `The Taming`, and campaign `Sandblast` Glory lockout), official `zh-TW` export standards, and honest player caution points.

For shared PoE2 1.0 formulas (`BASE_SKILL_GEM_SLOTS = 9`, `fun_comfort`, `Light Stun`, `Eviscerate` Rage/Frenzy budget, live PoB2 `v0.26.0` EHP floors, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Duelist1` Master at Arms Across All 10 Stages)

All 10 stages stay coherently on **Master at Arms (`Duelist1`)** with **`0` travel-attribute flips across all 9 transitions**, **`0/10` respec** on both `Act 6 → Early` (`0` removals, `0` flips, `5` shared→WS2 reassignments) and `Early → Mid` (`0` removals, `0` flips, `4` WS reassignments; `Mid → Late` `59` removals / `0` flips; `Late → Chase` `37` removals / `0` flips), and **`0` Blink** (preserving PoE2's 0-CD Dodge Roll).

- **Legal Skill Gem Slots Across All 10 Stages (`5/7/8/9/9/9/9/9/10/10`):** Acts 1–6 (`5/9` on Act 1 because `Sword Slash` is a free default weapon attack per `core/gem_meta.py:635,2237-2239`) and Early/Mid equip **`0` Unset Rings** (`<= 9` base slots). Late and Chase equip **`1` honest `Unset Ring` (`潛能之戒`)** on Ring 2 (`10/10` slots) to fit `Blood Rage` cleanly with **`0` WS3 Greentusk swap**.

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, `0` Unset Rings, `0` Gear Spirit)
| Stage | Level / Pts | Clear Skill | Boss Skill | Clear DPS | Boss DPS | Life | Spirit | Slots |
|---|---|---|---|---:|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Charged Slash` (`Lightning Att`, `Rage I`) | `Perforate` (`穿刺`: `Conc Area`, `Brutality I`) | `418` | `624` | `550` | `30/30` | `5/9` |
| Act 2 | `Lv28` / `36p` | `Charged Slash` (`Light Att`, `Rage I`, `Ele Arm I`) | `Perforate` (`Conc Area`, `Execute I`, `Brutality II`) | `1,386` | `2,185` | `784` | `30/30` | `7/9` |
| Act 3 | `Lv44` / `56p` | `Cyclone` (`旋風斬`: `Mobility`, `Momentum`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `CC I`, `Brutality II`) | `3,658` | `4,941` | `1,510` | `60/60` | `8/9` |
| Act 4 | `Lv54` / `70p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | `Perforate` (`Conc Area`, `Heavy Swing`, `CC I`, `Brutality II`) | `10,038` | `15,889` | `2,045` | `60/60` | `9/9` |
| Act 5 | `Lv60` / `80p` | `Cyclone` (`Rage III`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | **Stun-safe `Worldcutter` (`滅世天切`)**: `Rage III`, `Rageforged II`, `CC II`, `Burgeon II` (`1.88s` ch, `1.25×` AoE) | `22,833` | `19,164` | `2,565` | `90/100` | `9/9` |
| Act 6 | `Lv65` / `89p` | `Cyclone` (`Mobility`, `Momentum`, `Burgeon II`, `Pin` + `Combat Frenzy`) | **Stun-safe `Worldcutter`**: `Rage III`, `Rageforged II`, `CC II`, `Burgeon II` (`1.70s` ch, `1.27×` AoE) | `25,538` | `26,944` | `2,702` | `100/100` | `9/9` |

### Endgame Stages (`Early` → `Chase`)
| Stage | Lv / Pts | Primary Clear Skill | Clear DPS (Ref %) | Boss 32M-HP Eff DPS Std / Exp (Ref %) | Exp Steady / TTK | Life / Static Phys MH | Live PoB2 EHP | Slots | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---:|---|---|---|
| **Early** | `Lv75` / `99p` | `Cyclone` (`Momentum`, `Mobility`, `Eff II`, `Rage III`) | `95,503` | `261,772` / `248,139` | `263.1k` / `129.0s` | `3,003` / `5,364` | `9,767` *(est)* | `9/9` | — | `4.96D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `109p` | `Cyclone` (`Momentum`, `Mobility`, `Eff II`, `Rage III`) | `115,125` | `506,036` / `471,081` | `511.1k` / `67.9s` | `2,966` / `5,512` | `11,177` *(est)* | `9/9` | — | `5.95D <= 6D` *(prov)* |
| **Late** | `Lv95` / `119p` | **`Eviscerate` (`剔骨`, `10.85m` avg / `12.0m` cap, WS1 `Ruin` Splash)** | **`401,661`** (`78.5%` of `511.4k`) | **`939,699`** (`86.0%`) / **`920,094`** (`85.8%`) | `1.06M` / `34.78s` | `3,119` / `5,717` | **`12,686`** *(live; WS1 `12,559`)* | **`10/10`** | `144.71` (`6/7`) | **`24.99D <= 25D`** *(prov)* |
| **Chase** | `Lv98` / `122p` | **`Eviscerate` (`剔骨`, `10.14m` avg / `12.0m` cap, WS1 `Ruin` Splash)** | **`861,433`** (`76.7%` of `1.123M`) | **`1,936,305`** (`100.0%`) / **`1,971,209`** (`99.7%`) | `2.21M` / **`16.23s`** | `3,051` / `5,704` | **`17,051`** *(live; WS1 `16,823`)* | **`10/10`** | **`147.72` (`6/7`)** | `546.24D` known *(Chase)* |

- **Verified Liquid-Emotion Anoints, Spirit & Tech Loadouts:**
  - **Early:** Anoint **`Unbending` (`永不屈服`)** · `70/100` Sp (`Herald of Blood`, `Berserk` + `Precision I`) · `Cloak of Flame` · `9/9` slots (`0` Unset Rings).
  - **Mid:** Anoint **`Grand Greatsword`** (`Greatsword` / `宏偉巨劍`, node `10048`) · `70/100` Sp (`Herald of Blood`, `Berserk` + `Precision I`) · `Cloak of Flame`, `Hinekora's Sight` · `9/9` slots (`0` Unset Rings).
  - **Late:** Anoint **`Concussive Attack` (`連續攻擊`)** · `100/100` Sp (`Herald of Blood` + `Vitality II`, `Berserk`) · `Blood Price` (Blood Magic online), `Cloak of Flame`, `Hinekora's Sight`, `Heart of the Well`, **`Unset Ring` (`潛能之戒`)** · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Brutality II`, `Perpetual Charge`, `Rage III`) + `Blood Rage` + 2-support `Rending Dash` (`Rapid Attacks II`, `Momentum`) · `32.9%` clear walk MS (`26.1%` base).
  - **Chase:** Anoint **`Stylebender` (`風格轉換`)** · `100/100` Sp (`Herald of Blood` + `Vitality II` + `Maim`, `Berserk` + `Uhtred's Exodus`) · `Blood Price`, `Cloak of Flame`, `Hinekora's Sight`, `Mageblood`, `Heart of the Well`, `Prism of Belief`, **`Unset Ring` (`潛能之戒`)** · `Worldcutter` (`Combo Finisher II`, `Burgeon II`, `Rakiata's Flow`, `Close Combat II`, `Rageforged II`) · `Eviscerate` (`Heavy Swing`, `Close Combat II`, `Brutality II`, `Perpetual Charge`, `Rage III`) + `Blood Rage` + 5-support `Rending Dash` (`Rapid Attacks II`, `Momentum`, `Brutality II`, `Heft`, `Close Combat II`) · `37.7%` clear walk MS (`31.0%` base).

---

## 2. Clear-Skill Comparison: `Eviscerate` vs. `Cyclone` vs. `Infernal Step`

Audited directly from `data/results/maa_sword_results.json` (`search_evidence.deep_audit_head_to_head`) under identical Late (`<= 25D`) and Chase budgets (with chronological 4-scenario `Eviscerate` replay and `<= 9` / `+Unset Ring` slot legality):

| Tier | Clear Skill | Boss DPS Std / Exp (Min Ref %) | Clear DPS (Ref %) | Life / PoB EHP Est | Fun Criteria | Fun Score | Two-Phase Verdict |
|---|---|---:|---:|---:|---|---:|---|
| **Late** | **`Eviscerate` (Winner, `10/10` Unset Ring)** | **`939,699` / `920,094`** (`85.8%`) | **`401,661`** (`78.5%`) | `3,119` / `12,774` *(live `12,686`)* | **`6/7`** | **`144.71`** | **PASS — Winner** (`0` WS3 swap) |
| | `WS3 Greentusk Eviscerate` (9-slot alt) | `927,647` / `908,293` (`84.7%`) | `430,961` (`84.3%`) | `3,119` / `12,774` | `6/7` | `135.79` | PASS — Runner-up (`-8.92` fun, weapon-swap clutter) |
| | `Cyclone` | `1,044,116` / `1,029,139` (`95.6%`) | `214,833` (`42.0%`) | `3,119` / `12,774` | `4/7` | `110.15` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` | `512,773` / `504,924` (`46.9%`) | `36,067` (`7.1%`) | `3,372` / `13,335` | `4/7` | `112.80` | Fails boss/clear floors & `5/7` fun gate |
| **Chase** | **`Eviscerate` (Shipped Refined Winner, `10/10` Unset Ring)** | **`1,936,305` / `1,971,209`** (`99.7%`) | **`861,433`** (`76.7%`) | `3,051` / `17,252` *(live `17,051`)* | **`6/7`** | **`147.72`** | **PASS — Shipped Winner** *(pre-polish H2H row: `1,889,066 / 1,913,747`, fun `146.73`)* |
| | `WS3 Greentusk Eviscerate` (9-slot alt) | `1,646,139` / `1,681,041` (`85.0%`) | `870,304` (`77.5%`) | `3,083` / `17,421` | `6/7` | `136.11` | PASS — Runner-up (`-11.61` fun, `-15%` boss) |
| | `Cyclone` | `1,797,887` / `1,837,060` (`92.9%`) | `535,200` (`47.7%`) | `3,051` / `17,252` | `4/7` | `113.03` | Fails `75%` clear floor & `5/7` fun gate |
| | `Infernal Step` | `1,438,079` / `1,473,598` (`74.3%`) | `129,303` (`11.5%`) | `3,098` / `15,852` | `6/7` | `142.91` | Fails `75%` boss & clear floors |

---

## 3. Confirmed 1.0 Mechanics & Official `zh-TW` Standards

1. **Strict Set I (`Ruin`) / Set II (`Malice`) Weapon Mastery Isolation (`Manifold Master` `50042`):** Shares a single 2H Greatsword across Set I and Set II with zero mid-boss weapon swaps (`boss_all_ws2 = True`). Set I binds clearing (`Eviscerate`, `Rending Dash`, `Blood Rage`) exclusively to `Weapon Mastery: Ruin` (`32805`: Melee Splash on `Eviscerate` Strikes + `+1 Glory on kill`); Set II binds Late & Chase bossing (`Worldcutter`, `Cyclone`, `Sand Scour`, `Infernal Cry`, `Sniper's Mark`; `Bloodied Blade` is disabled in Late & Chase exports) exclusively to `Weapon Mastery: Malice` (`8478` Empowered Impale) with zero cross-set leakage. Per `Rending_Dash.txt:45-57`, `Rending Dash` (`風切突刺`) lacks the `Strike` tag and never receives `Ruin` Melee Splash.
2. **Chronological 4-Scenario `Eviscerate` Clear Replay (`maa_sword/engine.py:14201-15115`):** Replaces static approximations with a cold-start (`0` Frenzy / `0` Rage) chronological replay across `dense_packs` (`631.2k` Late / `1.33M` Chase), `multi_pack_chain` (`450.2k` / `958.4k`), `sparse_packs` (`125.3k` / `221.3k` with real walking time), and `tough_rare` (`318.4k` / `796.2k`): strictly **`0.0` Frenzy gained during `Eviscerate`**, post-CD `Bait and Switch` (`4.0s` Recently ICD + real hit-taken exposure), consistent **`12.0m`** kill-expanded radius cap (`10.85m` Late / `10.14m` Chase average), and proportional boundary kill truncation.
3. **Honest `The Taming`, Campaign `Sandblast` Glory Lockout, & `Uruk's Smelting` / `Zerphi's Infamy` Outcomes:**
   - **`The Taming` (`maa_sword/engine.py:13544-13589`):** Models exact expected distinct elemental ailments `sum(p_i) = 3 * p` (`1.35` at `45%`, `1.20` at `40%`) with **zero hidden Shock**; trails rare rings/Unset Ring (`444.9k` Late / `632.7k` Chase boss).
   - **Campaign `Sandblast` Active-Instance Glory Lockout (`maa_sword/campaign_opt.py:4279,4426`):** Enforces `Keywords.txt:4444` so `Sandblast` cannot gain Glory while an active Sandstorm Disk persists.
   - **`Uruk's Smelting` & `Zerphi's Infamy` (`maa_sword/engine.py:6703,7404-7414`, `core/gem_meta.py:1713-1755`):** Modeled with exact time-integrated `Cyclone` channeling Life costs (`ManaPerMinute` aligned) and `Keywords.txt:4444` active-instance Glory lockouts during `Worldcutter`'s channel + lingering **`1.20s` Sandstorm wind wall** or **`8.0s` Blood Ground** (`Worldcutter.txt:70,80-81`). Under honest sustain and lockouts, neither Lineage support beats the shipped `Worldcutter` / `Eviscerate` support links.
4. **Official `zh-TW` Export Standards:** Stage titles (`萬兵之主雙手劍 第 1 章` .. `頂配`), `<= 6`-line in-game `.build` descriptions (`<= 45–46` Latin cols counting CJK=2), and PoB2 `<Notes>` use verbatim Traditional Chinese PoE2DB terms (`滅世天切`, `旋風斬`, `剔骨`, `風切突刺`, `鮮血狂怒`, `浴血之刃`, `沙塵斬`, `穿刺`, `煉獄戰吼`, `狙擊者印記`, `鮮血之捷`, `狂戰`, `活力 II`, `潛能之戒`, `永不屈服`, `宏偉巨劍`, `連續攻擊`, `風格轉換`, `血之代價`, `烈炎之袍`, `悉妮蔻拉之眼`, `魔血`), zero false `擴散` splash claims on `Rending Dash`, and zero English leakage.

---

## 4. Honest Caution Points for Players

- **`Blood Price` Blood Magic + `Berserk` Life Drain:** `Blood Price` activates Blood Magic in Late & Chase (`10%` Boss Life Reservation, `93.16%` Lv82 Pinnacle leech resistance, `40K` per-hit cap), and `Berserk` drains `0.1%` max Life per Rage/s while not losing Rage (`84.7%` Late / `82.1%` Chase combat Life trough; idle net `-52.5` Life/s Late / `+2.3` Life/s Chase). Maintain active leech in combat and pause/manage Rage between long idle gaps.
- **`Worldcutter` ~`1.69–1.82s` Channel Timing & Dodge Roll Cancel:** Even without `Concentrated Area` and with honest `Light Stun` modeling (`38.1%` Late / `37.2%` Chase interrupt probability; `0.715` Late / `0.798` Chase landing multiplier), `Worldcutter` holds you stationary during its channel. Release after boss telegraphs or during `Sand Scour` Heavy Stun windows, and use your preserved **0-CD Dodge Roll** to cancel immediately if a lethal slam starts.
- **Late 2-Support `Rending Dash` vs. High-DR Maps:** Late `Rending Dash` runs 2 supports (`Rapid Attacks II` + `Momentum`). On heavily delirious maps where `Rending Dash` misses culling/killing blows, `Blood Rage` (usable while moving) + `Bait and Switch` automatic Deflect sustain `Eviscerate` at a reduced cadence (as measured in the `tough_rare` chronological replay: `318.4k` Late / `796.2k` Chase).
- **Late Provisional Budget Ceiling (`24.99D <= 25D`):** Late's ledger is **`9.47D` exchange-verified** + **`5.16D` modeled jewels** + **`10.36D` unverified per-slot rare shopping ceilings** across 7 rare/unpriced slots (`24.99D` provisional total); verify rare 2H Greatsword and `Unset Ring` (`潛能之戒`) prices early in a league.
- **Offline Artifacts vs. `pob_links.json`:** Local `pob2/master_at_arms_sword_10stage.xml`, `.pob2.txt`, and `stages/*.build` reflect `main @ 736a84c`; `pob2/pob_links.json` is only updated on an explicit publish run (`sebbuild build maa`).
