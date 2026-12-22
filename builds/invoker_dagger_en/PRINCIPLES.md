# Invoker Dagger (`invoker_dagger_en`) — Build Principles & Modeling Summary

> **Build ID:** `invoker_dagger_en` · **Build Version:** `v10.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `en` · **Audited Against:** `origin/main @ 5521a76`

This document summarizes the **Invoker Dagger** 10-stage architecture, verified `main @ 5521a76` metrics, monotonic `Shroud Lv1` + 60-pack steady-state & Lv68/75 fast-pack sustain (`>= 50%` clear min mana), public-build tech integration (`Mana Remnants`, `Blazing Critical`, `Ancestral Call II`, `Volatile Shades`), open Monk ascendancy comparison (**Invoker vs. Acolyte of Chayula vs. Martial Artist**), 10-stage playfeel fixes, and honest player caution points.

For shared PoE2 1.0 formulas (`BASE_SKILL_GEM_SLOTS = 9`, 90/90 Lineage `Limit: 1`, `fun_comfort`, 60-pack clear sustain, PoB2 `v0.26.0` EHP floors, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Monk2` Invoker Across All 10 Stages)

All 10 stages stay coherently on **Invoker (`Monk2`)** (zero mid-pack ascendancy Trial redos), keep **`Shroud` monotonically at `Lv1`** (`shroud_raw_lv=1`, `Keep Shroud Lv1` in every stage guide—scaled via `+gem levels` to effective Lv `8/9/12/14` in Early/Mid/Late/Chase), stay strictly within **`<= 8` endgame skill gem slots** (`0` Unset Rings; `6/5/6/7/7/6` campaign and `8/6/8/8` endgame with Ascendancy `Elemental Expression` / `Unbound Avatar` and Chase Set II `Belmund's Bane` `Batwing Brume` bound as free item-granted skills → **`0` headless PoB2 warnings across all 10 stages**), clear with wide **`Blade of Night` + `Grasp of Darkness`** (`5.17m` Early–Late / `5.07m` Chase; canonical 3-layout `45/25/30` `swings_per_pack` Late `2.70` / Chase `1.90`), boss with streamlined **`Shadow Assault` + `Eclipse`** (**`Whispers of the Damned` omitted**, `whispers_cast_mode='never'`: **`3` boss buttons** Early/Late, **`4`** Mid/Chase), run **`0` Blink** (`use_blink=False`, preserving PoE2's 0-CD Dodge Roll), and **`0` fake `CoC`/`CoEA Comet`**.

- **60-Pack Steady-State & Fast-Pack Sustain (`0` OOM, `>= 50%` Clear Min Mana Floor):** Verified with exact O(1) periodic fixed-point acceleration (`invoker/sim.py:12947,15262-15392`) across all 3 pack layouts (`45/25/30`), all 3 Shroud reset modes (`break_on_use`, `non_ambush_only`, `never`), and Lv68 / Lv75 / Lv79 / Lv82 ordinary maps (`tests/test_monk_fun_comfort.py:714-759`): **Early `93.9%`** (`94.5%` Lv68 / `93.9%` Lv75), **Mid `63.8%`** (`89.6%` Lv68 / `63.8%` Lv75), **Late `62.3%`** (`62.3%` Lv68–75, `>= 50%` across all 3 Shroud reset modes), **Chase `85.1%`** (`88.5%` Lv68–75).
- **Transition Respec Audit (`_transition_respec_audit`):** **`0` travel-attribute flips across Acts 1 → Mid** (`Act 1 → Act 6`: `0` respec; `Act 6 → Early`: `7` pts = `5` reg + `2` asc + `0` flips; `Early → Mid`: `9` pts = `5` reg + `4` asc + `0` flips; `Mid → Late`: `41` pts = `36` reg + `1` flip + `4` asc; `Late → Chase`: `63` pts = `59` reg + `2` flips + `2` asc).

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, Monotonic `Shroud Lv1`)
| Stage | Level / Pts | Clear Skill (`Blade of Night`) | Boss Skill (`Shadow Assault`) | Clear DPS | Boss DPS | Static Pool (`L+ES`) | Clear Min Mana | Spirit | Slots |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Lv5` (`Mag Area I`, `Cold Att`) | `Cold Att`, `Conc Area` | `262` | `1,650` | `533` (`464+69`) | `90.4%` | `30/30` | `6/9` |
| Act 2 | `Lv28` / `35p` | `Lv8` (`Mag Area I`, `Ele Arm II`, `Cold Att`) | `Cold Att`, `Conc Area`, `Ele Arm II` | `1,172` | `4,911` | `772` (`676+96`) | `93.8%` | `30/30` | `5/9` |
| Act 3 | `Lv44` / `55p` | `Lv11` (`Mag Area II`, `Ele Arm II`, `Ele Focus`) | `Chaos Att`, `Conc Area`, `Rapid I` | `2,684` | `14,003` | `1,139` (`980+159`) | `92.9%` | `60/60` | `6/9` |
| Act 4 | `Lv54` / `69p` | `Lv13` (`Mag Area II`, `Ele Arm II`, `Chaos Att`, `Ele Focus`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` | `5,631` | `34,453` | `1,456` (`1,153+303`) | `92.7%` | `60/60` | `7/9` |
| Act 5 | `Lv60` / `79p` | `Lv14` (`Mag Area II`, `Ele Focus`, `Ele Arm II`, `CC II`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` | `9,217` | `56,424` | `1,719` (`1,361+358`) | `94.2%` | `90/100` | `7/9` |
| Act 6 | `Lv65` / `88p` | `Lv15` (`Mag Area II`, `Ele Focus`, `Ele Arm II`, `CC II`) | `Conc Area`, `Ele Focus`, `Execute II`, `Ele Arm II` | `11,318` | `63,202` | `2,200` (`1,493+707`) | `93.1%` | `90/100` | `6/9` |

*Campaign playfeel fixes (PR #93):* Act 4 `Eclipse` detour removed (lean `Ele Weakness → Shroud → EK → SA`), Act 5→6 Ghost Dance whipsaw eliminated (`Ele Conflux` continuous Acts 5–6), `rares: SA` callouts across Acts 1–6, and monotonic `Keep Shroud Lv1` across all 10 stages.

### Endgame Stages (`Early` → `Chase`, Dual Triple-Ele `Hexed Blades`)
| Stage | Lv / Pts | Clear (`Blade of Night`) / Swings | Clear DPS (Ref %) | Sustained Boss DPS (Ref %) | Static Pool (`L+ES`) | Live PoB2 EHP | Spirit / Slots | Clear Min Mana | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---|---:|---|---|
| **Early** | `Lv75` / `98p` | 5-sup `20Q` (`5.17m`) / `18.0` | `77,558` | `450,052` (`13.05s` 5M) | `5,844` (`2,019+3,825`) | `17,696` *(est)* | `170/210` / `8/9` | `93.9%` | — | `4.98D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `108p` | **4-sup `20Q`** (`5.17m`, `Eff II`) / `16.85` | **`151,954`** | **`1,798,786`** (`2.68s` 5M) | `6,211` (`2,090+4,121`) | `20,141` *(est)* | `135/161` / `6/9` | `63.8%` | — | **`5.93D <= 6D`** *(prov)* |
| **Late** | `Lv95` / `118p` | 5-sup `0Q` (`5.17m`, **`0` Eff**) / **`2.70`** | **`566,898`** (`75.4%`) | **`4,112,964`** (`79.3%`, `5.56M` Ecl) | `6,834` (`2,365+4,469`) | **`26,155.0`** *(live)* | **`227/234`** / **`8/9`** | `62.3%` | `130.43` (`5/7`) | **`24.38D <= 25D`** *(prov)* |
| **Chase** | `Lv98` / `121p` | 5-sup `20Q` (`5.07m`, `Eff II`) / **`1.90`** | **`689,492`** (`80.6%`) | **`12,515,335`** (`75.1%`, `17.48M` Ecl) | `7,199` (`2,157+5,042`) | **`24,308.9`** *(live)* | **`242/243`** / **`8/9`** | `85.1%` | **`181.68` (`6/7`)** | `143.25D` jewels (`499.61D` ver.) |

- **Ascendancy, Anoint, Spirit & Tech Loadouts (`Blazing Critical` active on `Shroud Lv1` across all 4 Endgame stages; `Whispers of the Damned` omitted):**
  - **Early:** `EE + Grace + Sunder + Thunder` · Anoint: **`Stormkeeper`** (`Amber Amulet`) · `170/210` Sp (`Grim Bargain`, `Ghost Dance` + `Clarity II` + `Precision I`, `Wind Dancer`, `Attrition`; `Elemental Expression` free) · Regular Mana Flask (`0` OOM, `93.9%` clear min mana) · `3` boss buttons.
  - **Mid:** `Blizzard + EE + Sunder + Unbound` · Anoint: **`Direct Approach`** (`Solar Amulet` `+35 Sp` prerequisite) · `135/161` Sp (`Grim Bargain` + `Clarity II` + `Precision I` + `Warm Blooded`, **`Mana Remnants`** `[Remnant Potency, Abundant Remnants II, Harmonic Remnants II]`; `Unbound Avatar` + `Elemental Expression` free) · 4-sup `20Q` `Blade of Night` (`Magnified Area II`, `Rapid Attacks II`, `Efficiency II`, `Elemental Armament II`) · Regular Mana Flask (`63.8%` clear min mana, `89.6%` Lv68) · `4` boss buttons.
  - **Late:** `EE + Grace + Sunder + Thunder` · Anoint: **`Unbound Forces`** (`Amber Amulet`) · **`227/234` Sp** (`Grim Bargain`, `Elemental Conflux`, **`Mana Remnants`**, **`Blasphemy(Elemental Weakness)`**; `Elemental Expression` free) · `Blade of Night` (`Magnified Area II`, `Elemental Armament II`, `Close Combat II`, `Elemental Focus`, `Frozen Spite`) · `Shadow Assault` (`Execute II`, `Elemental Confluence`, `Elemental Focus`, `Overabundance II`, `Concentrated Area`) · **`0` Efficiency supports across the entire skill bar** · `Abundant Ultimate Mana Flask of the Sylvan` · `34.8%` sustained map MS · `3` boss buttons.
  - **Chase:** `Grace + Sunder + Thunder + Unbound` · Anoint: **`Stormbreaker`** (`Amber Amulet`) · **`242/243` Sp** (`Grim Bargain` + `Dialla's Desire` + `Her Declaration`, **`Herald of Thunder`** + `Magnified Area II`, `Elemental Conflux` + `Uhtred's Augury`, **`Mana Remnants`**; `Unbound Avatar` + Set II `Belmund's Bane` **`Batwing Brume`** free) · `Shroud Lv1` (`Conceal`, **`Blazing Critical`**, **`Volatile Shades`** `120%` mana mult, `Rapid Attacks II`, `Cooldown Recovery II`) · `Blade of Night` (`Magnified Area II`, `Elemental Armament II`, `Efficiency II`, `Execute II`, `Close Combat II`) · `Shadow Assault` (`Close Combat II`, `Elemental Armament II`, `Ice Bite II`, `Overabundance II`, `Concentrated Area`) · `Lavianga's Spirits` + `Legacy of Trampletoe` · `75.6%` sustained map MS · `4` boss buttons.

---

## 2. Open Monk Ascendancy Comparison: Invoker vs. Acolyte of Chayula vs. Martial Artist

Both Late and Chase ran full open-ascendancy searches across all three Monk ascendancies (audited in `data/results/invoker_results.json` → `search_evidence.<tier>.fun_comfort_runner_ups.best_per_ascendancy`):

| Tier & Damage-First Refs | Ascendancy (Best Fun-Comfort Finalist) | Boss DPS (Ref %) | Clear DPS (Ref %) | Static Pool | Sim / Live EHP | Map MS | Criteria | Fun Score | Verdict |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| **Late**<br>Boss ref: **`5.18M`** *(Invoker)*<br>Clear ref: **`752.3k`** *(Chayula `Whirling Blades`)* | **Invoker (Shipped Winner)** (`Blade of Night`, `EE+Grace+Sunder+Thunder`) | **`4,112,964`** (`79.3%`) | `566,898` (`75.4%`) | `6,834` | `26,412` / **`26,155.0`** | `34.8%` | `5/7` | **`130.43`** | **Shipped Winner** (highest fun & EHP, `0` Trial redos) |
| | **Acolyte of Chayula** (`Whirling Blades`, `Herald of Dreamer+Lucid+Threads+Waking`) | `3,905,705` (`75.3%`) | **`749,295`** (`99.6%`) | `6,813` | `24,154` | `37.7%` | `5/7` | `129.15` | Runner-up (`-1.28` fun, lower EHP, mid-pack Trial swap) |
| | **Martial Artist** | — | — | — | — | — | — | — | Zero candidates pass `75%` damage floors |
| **Chase**<br>Boss ref: **`16.68M`** *(Invoker)*<br>Clear ref: **`855.4k`** *(Invoker `Blade of Night`)* | **Invoker (Shipped Winner)** (`Blade of Night`, `Grace+Sunder+Thunder+Unbound`) | **`12,515,335`** (`75.1%`) | **`689,492`** (`80.6%`) | `7,199` | `24,671` / **`24,308.9`** | `75.6%` | **`6/7`** | **`181.68`** | **Shipped Winner** (only ascendancy passing `75%` floors) |
| | **Acolyte of Chayula** (`Whirling Blades`, `Herald of Dreamer+Lucid+Sap+Waking`) | `6,577,911` (`39.5%`) | `433,302` (`50.7%`) | `7,224` | `25,068` | `83.3%` | `6/7` | `168.25` | Fails `75%` boss & clear floors |
| | **Martial Artist** (`Blade of Night`, `Adept+Master+Mountain+Stonefist`) | `4,829,791` (`29.0%`) | `408,317` (`47.7%`) | `7,027` | `25,647` | `85.1%` | `6/7` | `166.72` | Fails `75%` boss & clear floors |

**Why Invoker sweeps Late and Chase:** After integrating `Mana Remnants` + `Blazing Critical` + monotonic `Shroud Lv1`, **Invoker** holds the raw Boss DPS reference in both Late (`5.18M`) and Chase (`16.68M`), the Chase Clear DPS reference (`855.4k`), the top Late fun score (`130.43` vs Chayula `129.15`) with `+2,258` higher sim EHP, and is the **only** Monk ascendancy passing the `75%` boss and clear floors in Chase (`181.68` fun, `6/7` criteria, `24,308.9` live PoB2 EHP) while keeping all 10 stages coherently on `Monk2` with zero Trial redos.

---

## 3. Public-Build Tech Benchmark & Confirmed 1.0 Mechanics

Audited directly in `data/results/invoker_results.json` (`ladder_support_benchmark.public_build_comparison`, `deep_skills_head_to_head`) with bit-exact `0.0` Python vs. C++17 parity (`tests/test_invoker_combat_accel.py`):

1. **Public-Build Tech Integration (`Mana Remnants`, `Blazing Critical`, `Ancestral Call II`, `Volatile Shades`):**
   - **`Mana Remnants`** (`30` Spirit, `2s` crit CD vs Ele Ailment + `25%` kill, `1.5×` Mana overflow, `Remnant Potency + Abundant Remnants II + Harmonic Remnants II`): adopted across **Mid, Late, and Chase**, generating `198.8–260.7` boss Mana/s and allowing Mid–Late to drop `Lavianga's Spirits` for charge-limited regular Mana Flasks (Early sustains on a regular Mana Flask alone) while Late runs **`0` Efficiency supports across the entire bar**.
   - **`Blazing Critical`** (`0%` cost mult, `5.0s` `+15%` Gain as Extra Fire on crit, `invoker/sim.py:7334-7340`): adopted on `Shroud Lv1` across **all 4 Endgame stages** (`Early`–`Chase`).
   - **`Ancestral Call II`** (`120%` cost, `3.0s` interval, `50%` echo damage onto up to 2 *other* living enemies with zero single-target boss shotgunning, `invoker/sim.py:1991-1995,14540-14593`): modeled bit-exact and benchmarked against `Maxroll — Eclipse Blade of Night Invoker`; pure AoE/hit links (`Frozen Spite` / `Execute II` / `Close Combat II`) outperform it on Late and Chase `Blade of Night`.
   - **`Volatile Shades`** (`120%` mana mult, `invoker/sim.py:1805-1809`): adopted on Chase `Shroud Lv1` (where `Shroud Lv1` keeps cost low at `69` Mana and `Mana Remnants` + `Lavianga's Spirits` maintain `85.1%` clear min mana).
   - **Minimized `Efficiency II` & Omitted `Whispers of the Damned`:** `Efficiency II` is kept only where genuinely needed for the `>= 50%` clear min mana floor (Early/Mid/Chase `BoN` and Early/Mid `Elemental Expression`, `0` on Late). Omitting `Whispers of the Damned` (`whispers_cast_mode='never'`) cuts boss clutter to **`3` buttons** (Early/Late) and **`4` buttons** (Mid/Chase) with `<= 8` endgame skill gem slots.
2. **`Sunder my Enemies...` (`63713`), `Elemental Weakness` Delay, & Canonical 3-Layout Clear:**
   - `Sunder` zeroes non-negative enemy elemental resistance only (`invoker/sim.py:19530,19832,20188`).
   - Manual `Elemental Weakness` obeys `1.5s` activation delay (`invoker/sim.py:4606,19293`); Late uses **`Blasphemy(Elemental Weakness)`** (1 shared Meta slot) for zero-delay aura uptime.
   - Endgame clear reports canonical 3-layout (`45%` Standard / `25%` Spread / `30%` Wide-Scattered) 60-pack steady-state `swings_per_pack` (`Late 2.70`, `Chase 1.90`) with strict `4.8m` `Shadow Assault` Shade Dash line locking (`Shadow_Assault.txt:16`).
3. **Lineage & Blackflame Outcomes:** `Oisin's Oath` (`core/gem_meta.py:2453`) loses on boss DPS (`Mana Remnants` + flask already guarantee `0` OOM); `Breachlord's Rift` (`core/gem_meta.py:2520`) yields honest partial Armour Break uptime under `Elemental Focus` lockout and trails pure triple-elemental scaling; Chayula `Weaving Fire + Blackflame` drives permanent `10/10` Wither yet trails hit-based Invoker.
4. **Core Invariants:** Dual Triple-Elemental `Hexed Blades` (`Lunaris Boosted` applies to player main strikes only), **`6` Shades** (`Overabundance II` + `Deceptive Coin` `19206` + `Dissimulation` `5207`), hard static `Life + ES` `POOL_FLOORS` (`5,800 / 6,200 / 6,800 / 7,000`), `Unbound Avatar` `Lv19/0%Q` (Mid) / `Lv20/0%Q` (Chase), `Lavianga's Spirits` audited at median `75%` reduced roll, and `Belmund's Bane` `Batwing Brume` bound as item-granted (`invoker/builder.py:3204-3228`, `0` PoB2 warnings).

---

## 4. Honest Caution Points for Players

- **Keep `Shroud` at `Lv1` Across All 10 Stages:** Leveling `Shroud` past `Lv1` spikes Mana cost on fast Lv68–75 packs without increasing stealth damage, causing OOM stalls. Every `.build` stage reminds you: `Keep Shroud Lv1` (`+gem levels` on gear already scale it to effective Lv `8/9/12/14`, so keeping the base gem at `Lv1` avoids unnecessary Mana-cost inflation).
- **Explicit Eclipse & Rare-Mob Cadence (`3–4` Boss Buttons, No `Whispers`):** Map with `Shroud → Blade of Night` and finish tanky rares with `Shadow Assault` (`rares: SA`). On bosses, hold `Shroud` once Glory reaches **`75G`** (`Shroud <75G`), pop **`Eclipse` at `100G` and `>= 15` Darkness** (`+ Unbound Avatar` on Mid/Chase), and hold `Shadow Assault`.
- **Mid `+35 Sp` Solar Amulet Prerequisite:** Mid drops `Lead me through Grace...` (`135/161` Sp on a **`Solar Amulet`**). Equip your `+35` Spirit Amulet **before** respeccing out of `Grace` when transitioning from Early to Mid, or `Grim Bargain + Mana Remnants` will overflow Spirit.
- **Chase `Herald of Thunder` (`30` Sp) Optional Defensive Swap:** Chase runs `Herald of Thunder` (`242/243` Sp, `16.9` 2×-HP thunder bolts). If you prefer extra avoidance over clear lightning chains, swap `Herald of Thunder` → **`Wind Dancer`** for the exact same `30` Spirit (`+30%` more Evasion Rating at 3 stages per `Wind_Dancer.txt`) with zero passive or gear changes.
- **Late Provisional Budget Ceiling (`24.38D <= 25D`):** Late's ledger is **`7.24D` exchange-verified** + **`5.72D` modeled jewels** + **`11.42D` unverified per-slot shopping ceilings** across 13 rare/unpriced slots (`24.38D` provisional total). Early-league prices for Triple-Ele `Hexed Blades` and EV/ES rares can exceed these ceilings—prioritize crit/ele-flat daggers and capped resistances first.
- **Offline Artifacts vs. `pob_links.json`:** Local `pob2/invoker.xml`, `pob2/invoker.pob2.txt`, `stages/*.build`, and `pob2/pob_links.json` (`https://poe.ninja/poe2/pob/31327`) all reflect `main @ 5521a76`; future offline rebuilds (`--no-upload`) will not refresh `pob_links.json` until republished (`sebbuild build invoker`).
