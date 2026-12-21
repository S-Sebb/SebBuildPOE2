# Invoker Dagger (`invoker_dagger_en`) — Build Principles & Modeling Summary

> **Build ID:** `invoker_dagger_en` · **Build Version:** `v10.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `en` · **Audited Against:** `origin/main @ 736a84c`

This document summarizes the **Invoker Dagger** 10-stage architecture, verified `main @ 736a84c` metrics, open Monk ascendancy comparison (**Invoker vs. Acolyte of Chayula vs. Martial Artist**), build-specific modeling rules (including `Oisin's Oath`, `Breachlord's Rift`, and Chayula `Weaving Fire + Blackflame` head-to-head outcomes), and honest player caution points.

For shared PoE2 1.0 formulas (`BASE_SKILL_GEM_SLOTS = 9`, `fun_comfort`, 3-geometry clear packs, PoB2 `v0.26.0` EHP floors, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Monk2` Invoker Across All 10 Stages)

All 10 stages stay coherently on **Invoker (`Monk2`)** (zero mid-pack ascendancy Trial redos), obey PoE2 1.0's hard **`<= 9` base Skill Gem Slots** cap (`0` Unset Rings; `5/6/7/6/7/6` campaign and `9/8/9/9` endgame with Ascendancy/weapon-granted skills free), clear with wide **`Blade of Night` + `Grasp of Darkness`** (`4.76m–5.17m` effective radius in Endgame; canonical 3-layout `45/25/30` `swings_per_pack` Late `3.25` / Chase `1.60`), boss with **`Shadow Assault`** (+ **`Eclipse`** in Endgame after pruning dead campaign `Blade Vortex`/`Eclipse`), run **`0` Blink** (preserving PoE2's 0-CD Dodge Roll), and **`0` fake `CoC`/`CoEA Comet`**.

- **Transition Respec Audit (`_transition_respec_audit`):** **`0` travel-attribute flips across Acts 1 → Mid** (`Act 1 → Act 6`: `0` respec; `Act 6 → Early`: `2` pts = `0` reg + `2` asc + `0` flips; `Early → Mid`: `7` pts = `2` reg + `5` asc + `0` flips; `Mid → Late`: `40` pts = `32` reg + `3` flips + `5` asc; `Late → Chase`: `62` pts = `59` reg + `1` flip + `2` asc).

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, Dead `Blade Vortex`/`Eclipse` Pruned)
| Stage | Level / Pts | Clear Skill (`Blade of Night`) | Boss Skill (`Shadow Assault`) | Clear DPS | Boss DPS | Static Pool | Spirit | Slots |
|---|---|---|---|---:|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Lv5` (`Magnified Area I`, `Cold Attunement`) | `Cold Attunement`, `Concentrated Area` | `257` | `1,534` | `553` | `30/30` | `5/9` |
| Act 2 | `Lv28` / `35p` | `Lv8` (`Mag Area I`, `Ele Arm II`, `Cold Att`) | `Cold Att`, `Conc Area`, `Ele Arm II` | `749` | `4,814` | `797` | `30/30` | `6/9` |
| Act 3 | `Lv44` / `55p` | `Lv11` (`Mag Area II`, `Ele Focus`, `Ele Arm II`) | `Ele Arm II`, `Conc Area`, `Ele Focus` | `1,886` | `13,312` | `1,099` | `60/60` | `7/9` |
| Act 4 | `Lv54` / `69p` | `Lv13` (`Mag Area II`, `Ele Focus`, `Ele Arm II`, `Execute II`) | `Conc Area`, `Execute II`, `Ele Focus`, `Ele Arm II` | `4,169` | `30,586` | `1,361` | `60/60` | `6/9` |
| Act 5 | `Lv60` / `79p` | `Lv14` (`Mag Area II`, `Ice Bite II`, `CC II`, `Ele Arm II`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` | `7,255` | `60,414` | `1,737` | `90/100` | `7/9` |
| Act 6 | `Lv65` / `88p` | `Lv15` (`Mag Area II`, `Ele Focus`, `Ele Arm II`, `CC II`) | `Conc Area`, `Ele Focus`, `Execute II`, `Ele Arm II` | `9,776` | `67,946` | `2,003` | `90/100` | `6/9` |

### Endgame Stages (`Early` → `Chase`, Dual Triple-Ele `Hexed Blades`)
| Stage | Lv / Pts | Clear (`Blade of Night`) / Swings | Clear DPS (Ref %) | Sustained Boss DPS (Ref %) | Static Pool (`L+ES`) | Live PoB2 EHP | Spirit / Slots | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---|---|---|
| **Early** | `Lv75` / `98p` | 5-sup `20Q` (`4.76m`) / `18.0` | `57,237` | `523,366` (`7.72s` 5M) | `5,883` (`2,072+3,811`) | `17,046` *(est)* | `203/210` / `9/9` | — | `4.96D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `108p` | **4-sup `20Q`** (`5.17m`) / `17.1` | **`122,233`** | **`1,217,066`** (`4.18s` 5M) | `6,249` (`2,111+4,138`) | `18,081` *(est)* | `159/161` / `8/9` | — | **`5.83D <= 6D`** *(prov)* |
| **Late** | `Lv95` / `118p` | 5-sup `20Q` (`5.17m`) / **`3.25`** | **`476,148`** (`80.9%`) | **`3,408,112`** (`80.5%`, `5.24M` Ecl) | `6,855` (`2,386+4,469`) | **`25,375`** *(live)* | **`227/234`** / **`9/9`** | `116.08` (`5/7`) | **`24.95D <= 25D`** *(prov)* |
| **Chase** | `Lv98` / `121p` | 5-sup `20Q` (`5.17m`) / **`1.60`** | **`757,591`** (`81.3%`) | **`7,718,664`** (`78.6%`, `10.56M` Ecl) | `7,150` (`2,125+5,025`) | **`25,267`** *(live)* | **`240/243`** / **`9/9`** | **`191.42` (`6/7`)** | `250.2D` jewels (`452.2D` ver.) |

- **Ascendancy, Anoint & Spirit Loadouts:**
  - **Early:** `Grace + Sunder + Thunder + Unbound` · Anoint: **`Barbaric Strength`** (`Amber Amulet`) · `203/210` Sp (`Grim Bargain`, `Ghost Dance`, `Wind Dancer`, `Attrition`; `Unbound Avatar` free).
  - **Mid:** `Blizzard + EE + Sunder + Unbound` · Anoint: **`Locked On`** (`Solar Amulet` Spirit prerequisite) · `159/161` Sp (`Grim Bargain`, `Ghost Dance`, `Attrition`; `Unbound Avatar` + `Elemental Expression` free) · 4-support `20Q` `Blade of Night` (`Magnified Area II`, `Rapid Attacks II`, `Elemental Focus`, `Efficiency II`; `30.4%` clear min Mana cushion, `0` OOM).
  - **Late:** `Grace + Sunder + Thunder + Unbound` · Anoint: **`Crushing Verdict`** (`Amber Amulet`) · **`227/234` Sp** (`Grim Bargain`, **`Wind Dancer`**, `Elemental Conflux`, **`Blasphemy(Elemental Weakness)`**; `Unbound Avatar` free) · `37.7%` sustained map MS.
  - **Chase:** `EE + Grace + Sunder + Thunder` · Anoint: **`Celestial Concoction`** (`Amber Amulet`) · **`240/243` Sp** (`Grim Bargain`, **`Herald of Ash`**, `Elemental Conflux`, **`Blasphemy(Elemental Weakness)`**; `Elemental Expression` + Set II `Belmund's Bane` `Batwing Brume` free) · `Legacy of Trampletoe` · `75.6%` sustained map MS.

---

## 2. Open Monk Ascendancy Comparison: Invoker vs. Acolyte of Chayula vs. Martial Artist

Both Late and Chase ran full open-ascendancy searches across all three Monk ascendancies (audited in `data/results/invoker_results.json` → `fun_comfort_runner_ups.best_per_ascendancy`):

| Tier & Damage-First Refs | Ascendancy (Best Fun-Comfort Finalist) | Boss DPS (Ref %) | Clear DPS (Ref %) | Static Pool | Sim / Live EHP | Map MS | Criteria | Fun Score | Verdict |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| **Late**<br>Boss ref: `4.23M` *(Invoker)*<br>Clear ref: **`588.2k`** *(Chayula `Whirling Blades`)* | **Invoker (Coherent Winner)** (`Blade of Night`, `Grace+Sunder+Thunder+Unbound`) | **`3,408,112`** (`80.5%`) | `476,148` (`80.9%`) | `6,855` | `24,803` / **`25,375`** | `37.7%` | `5/7` | `116.08` | **Shipped** (higher EHP, coherent `0` Trial redos) |
| | **Acolyte of Chayula** (`Whirling Blades`, `Herald of Dreamer+Lucid+Threads+Waking`) | **`3,544,777`** (`83.7%`) | **`495,562`** (`84.3%`) | `6,847` | `23,886` | `40.6%` | `5/7` | **`134.12`** | Runner-up (requires mid-pack Trial swap, lower EHP) |
| | **Martial Artist** (`Blade of Night`, `Adept+Hollow Form+Master+Mountain`) | `1,385,382` (`32.7%`) | `142,599` (`24.2%`) | `6,815` | `24,826` | `34.8%` | `5/7` | `118.29` | Fails `75%` boss & clear floors |
| **Chase**<br>Boss ref: **`9.82M`** *(Chayula)*<br>Clear ref: **`931.5k`** *(Invoker `Blade of Night`)* | **Invoker (Shipped Winner)** (`Blade of Night`, `EE+Grace+Sunder+Thunder`) | **`7,718,664`** (`78.6%`) | **`757,591`** (`81.3%`) | `7,150` | `25,436` / **`25,267`** | `75.6%` | **`6/7`** | **`191.42`** | **Winner** (`+40.0` fun, highest clear & EHP among `75%`-passing ascendancies) |
| | **Acolyte of Chayula** (`Blade of Night`, `Lucid+Sap+Void Illusion+Waking`) | `7,641,271` (`77.9%`) | `702,861` (`75.5%`) | `7,195` | `23,927` | `83.3%` | `5/7` | `151.39` | Runner-up (`-40.0` fun, lower clear & EHP) |
| | **Martial Artist** (`Shadow Assault`, `Adept+Master+Mountain+Runic Meridians`) | `2,189,798` (`22.3%`) | `155,223` (`16.7%`) | `7,047` | `25,696` | `77.5%` | `6/7` | `151.71` | Fails `75%` boss & clear floors |

**Why Invoker wins the 10-stage pack:** While Acolyte of Chayula posts a higher single-stage Late fun score on `Whirling Blades` (`134.12` vs `116.08`) and holds the raw Chase Boss DPS reference (`9.82M`), **Invoker** keeps the entire 10-stage pack coherent with zero mid-pack ascendancy Trial redos, holds the highest EHP among `75%`-floor-passing Monk ascendancies in both Late (`25,375` live) and Chase (`25,267` live; Martial Artist's `25,696` sim EHP fails the `75%` boss floor), and dominates Chase decisively (`191.42` vs `151.39`, `6/7` vs `5/7` criteria, `757.6k` vs `702.9k` clear) via `Elemental Expression` + `Grasp of Darkness` + `Herald of Ash` + `Legacy of Trampletoe` + `Batwing Brume` + `6` Shades.

---

## 3. Confirmed 1.0 Mechanics & Head-to-Head Outcomes

1. **`Sunder my Enemies...` (`tree-1.0.0.json` `63713`) Ignores Non-Negative Res Only:** Verbatim 1.0 wording (*"Critical Hits ignore non-negative Enemy Monster Elemental Resistances"*) means `Sunder` zeroes positive resistance on crits without double-dipping negative resistance pushed below `0%` (`invoker/sim.py:7096,17797`).
2. **`Elemental Weakness` `1.5s` Activation Delay (Bit-Exact Python/C++17):** Manual `Elemental Weakness` obeys PoE2 1.0's `1.5s` application delay (`ELEMENTAL_WEAKNESS_APPLY_DELAY_S = 1.5`, `invoker/sim.py:4490-4494`) with `0.0` Python vs. C++17 delta (`tests/test_invoker_combat_accel.py:1086-1208`). Endgame Late & Chase run **`Blasphemy(Elemental Weakness)`** (1 shared Meta slot) for zero-delay aura uptime.
3. **Canonical 3-Layout (`45/25/30`) Clear & Dead Campaign Skill Pruning:** Endgame clear reports canonical 3-layout (`45%` Standard / `25%` Spread / `30%` Wide-Scattered) `swings_per_pack` (`Late 3.25`, `Chase 1.60`) alongside strict `Shadow Assault` Shade Dash line locking (`Shadow_Assault.txt:16`, `4.8m` cap). Dead campaign `Blade Vortex` and unused campaign `Eclipse` slots are pruned from Acts 1–6 so campaign bars stay lean (`5–7` slots).
4. **Lineage & Blackflame Head-to-Head Outcomes (Bit-Exact C++17 Parity):**
   - **`Oisin's Oath`** (Elemental Mana Leech, `core/gem_meta.py:1691`): modeled honestly on both `Shadow Assault` and `Blade of Night`, finishing **`-1.28%`** on Chase boss DPS behind the shipped 5-support link (`Lavianga's Spirits` + `Efficiency II` already achieve `0` OOM without spending a damage support slot).
   - **`Breachlord's Rift`** (dynamic `50% → 100%` Armour Break on Freeze/Electrocute, `core/gem_meta.py:1757`): achieves realistic **`31.6%–45.2%` Late Fully Broken Armour uptime** on cold-capable attacks (never permanent `100%`) and respects `Elemental Focus` lockout; loses to pure triple-elemental scaling on `Hexed Blades`.
   - **Chayula `Weaving Fire (63530) + Blackflame`:** accurately drives Chaos Ignite and pauses Wither expiration while Ignited for permanent **`10/10` Wither** uptime (`invoker/sim.py:5971,8986-8987`), yet trailed both hit-based Acolyte of Chayula and Invoker on sustained DPS and clear.
5. **Core Invoker Invariants:** `Lunaris Boosted` applies to player main strikes only (not Shade Dash echoes), so Endgame runs dual Triple-Elemental `Hexed Blades`. Base Max Darkness = `30`, raised to **`6` Shades** (`Overabundance II` + `Deceptive Coin` `19206` + `Dissimulation` `5207`). Hard static `Life + ES` `POOL_FLOORS` (`5,800 / 6,200 / 6,800 / 7,000`), `Unbound Avatar` `Lv20/0%Q`, `Lavianga's Spirits` audited at median `75%` reduced roll, and honest `CoC`/`CoEA Comet` & `Blade Vortex` gates all remain enforced.

---

## 4. Honest Caution Points for Players

- **Chase Optional `Herald of Ash` → `Wind Dancer` Swap (`30` Spirit):** Chase ships `Herald of Ash` (`240/243` Sp) for its `24` damaging overkill pops on 2×-HP packs (`0` damaging pops on 1×-HP packs because `Blade of Night` + `Grasp of Darkness` already one-shot normal packs). If you prefer extra defensive avoidance over 2×-HP overkill explosions, swap `Herald of Ash` → **`Wind Dancer`** for the exact same `30` Spirit to gain **`+30%` more Evasion Rating at 3 stages** (`Wind_Dancer.txt`: 3 maximum stages × `10%` more Evasion Rating per stage) with zero passive or gear changes.
- **Mid Spirit Amulet Prerequisite:** Mid drops `Lead me through Grace...` (`159/161` Sp on a **`Solar Amulet`**). Equip your Spirit Amulet **before** respeccing out of `Grace` when transitioning from Early to Mid, or your Spirit reservation will overflow.
- **Late Provisional Budget Ceiling (`24.95D <= 25D`):** Late's ledger is **`9.87D` exchange-verified** + **`3.66D` modeled jewels** + **`11.42D` unverified per-slot shopping ceilings** across 13 rare/unpriced slots (`24.95D` provisional total). Early-league prices for high-DPS Triple-Ele `Hexed Blades` and EV/ES rares can exceed these ceilings—prioritize crit/ele-flat daggers and capped resistances first.
- **2-Button Clear & 3-Button Boss Cadence:** Mapping uses a snappy 2-button `Shroud → Blade of Night` rhythm (not a 1-button hold skill); bossing lines up `Whispers of the Damned → Eclipse → hold Shadow Assault` at `100` Glory and `>= 15` Darkness (hold `Shroud` once Glory `>= 75`).
- **Offline Artifacts vs. `pob_links.json`:** Local `pob2/invoker.xml`, `pob2/invoker.pob2.txt`, and `stages/*.build` reflect `main @ 736a84c`; `pob2/pob_links.json` is only updated on an explicit publish run (`sebbuild build invoker`).
