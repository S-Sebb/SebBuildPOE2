# Invoker Dagger (`invoker_dagger_en`) — Build Principles & Modeling Summary

> **Build ID:** `invoker_dagger_en` · **Build Version:** `v10.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `en` · **Audited Against:** `origin/main @ 3975888`

This document summarizes the **Invoker Dagger** 10-stage architecture, verified `main @ 3975888` metrics, **Shade Ambushing** + **Flat Lightning Gloves/Rings** breakthroughs, monotonic `Shroud Lv1` + 60-pack steady-state & Lv68/75 fast-pack sustain (`>= 50%` clear min mana), public-build tech integration (`Mana Remnants`, `Blazing Critical`, `Ancestral Call II`, `Volatile Shades`, `Whirling Blades` Glory battery), open Monk ascendancy comparison (**Invoker vs. Acolyte of Chayula vs. Martial Artist**), and honest player caution points.

For shared PoE2 1.0 formulas (`BASE_SKILL_GEM_SLOTS = 9`, 90/90 Lineage `Limit: 1`, `fun_comfort`, 60-pack clear sustain, PoB2 `v0.26.0` EHP floors, shared `core/ehp_gate.py` & `core/stage_pack.py`, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10-Stage Coherent Progression (`Monk2` Invoker Across All 10 Stages)

All 10 stages stay coherently on **Invoker (`Monk2`)** (zero mid-pack ascendancy Trial redos), keep **`Shroud` monotonically at `Lv1`** (`shroud_raw_lv=1`, `Keep Shroud at Lv1` in every stage guide—scaled via `+gem levels` to effective Lv `8/9/12/14` in Early/Mid/Late/Chase), stay strictly within **`<= 9` skill gem slots** (`0` Unset Rings; `6/5/7/7/7/6` campaign and `8/6/9/9` endgame with Ascendancy `Elemental Expression` / `Unbound Avatar` and Chase Set II `Belmund's Bane` `Batwing Brume` bound as free item-granted skills → **`0` headless PoB2 warnings across all 10 stages**), clear with wide **`Blade of Night` + `Grasp of Darkness`** (canonical 3-layout `45/25/30` `swings_per_pack` Late `2.55` / Chase `1.60`, Late adopting `Ancestral Call II`), boss with **`Shadow Assault` + `Eclipse` + `Whirling Blades` Glory battery** (`60.4%` Late / `59.2%` Chase Eclipse uptime; `Whispers of the Damned` omitted: `3` boss buttons Early, `4` Mid/Late/Chase), run **`0` Blink** (`use_blink=False`, preserving PoE2's 0-CD Dodge Roll), and **`0` fake `CoC`/`CoEA Comet`**.

- **60-Pack Steady-State & Fast-Pack Sustain (`0` OOM, `>= 50%` Clear Min Mana Floor):** Verified bit-exact (Python == C++17) across all 3 pack layouts (`45/25/30`), all 3 Shroud reset modes (`break_on_use`, `non_ambush_only`, `never`), and Lv68 / Lv75 / Lv79 / Lv82 ordinary maps: **Early `64.6%`** (`91.3%` Lv68 / `64.6%` Lv75), **Mid `60.0%`** (`63.3%` Lv68 / `60.0%` Lv75), **Late `62.8%`** (`62.8%` Lv68–75), **Chase `88.6%`** (`88.6%` Lv68–75).
- **Transition Respec & Tree Hygiene Audit (`_transition_respec_audit` + `core/stage_pack.py`):** **`0` open Attribute bridges across all 10 stages** and **`0` travel-attribute flips across Acts 1 → Mid** (`Act 1 → Act 6`: `0` respec; `Act 6 → Early`: `10` pts = `8` reg + `2` asc + `0` flips; `Early → Mid`: `10` pts = `8` reg + `2` asc + `0` flips; `Mid → Late`: `40` pts = `36` reg + `2` flips + `2` asc; `Late → Chase`: `57` pts = `57` reg + `0` flips + `0` asc).

### Campaign Acts 1–6 (`0` Respec, `0` Travel Flips, `0` Attribute Bridges, Monotonic `Shroud Lv1`)
| Stage | Level / Pts | Clear Skill (`Blade of Night`) | Boss Skill (`Shadow Assault`) | Clear DPS | Boss DPS | Static Pool (`L+ES`) | Clear Min Mana | Spirit | Slots |
|---|---|---|---|---:|---:|---:|---:|---:|---:|
| Act 1 | `Lv16` / `19p` | `Lv5` (`Mag Area I`, `Cold Att`) | `Cold Att`, `Conc Area` | `264` | `2,071` | `533` (`464+69`) | `88.3%` | `30/30` | `6/9` |
| Act 2 | `Lv28` / `35p` | `Lv8` (`Mag Area I`, `Ele Arm II`, `Cold Att`) | `Cold Att`, `Conc Area`, `Ele Arm II` | `1,172` | `6,497` | `772` (`676+96`) | `94.3%` | `30/30` | `5/9` |
| Act 3 | `Lv44` / `55p` | `Lv11` (`Mag Area II`, `Cold Att`, `Ele Focus`) | `Cold Att`, `Ele Arm II`, `Conc Area` | `3,037` | `20,704` | `1,139` (`980+159`) | `94.9%` | `60/60` | `7/9` |
| Act 4 | `Lv54` / `69p` | `Lv13` (`Mag Area II`, `Ele Arm II`, `CC I`, `Ice Bite II`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` | `6,644` | `44,991` | `1,435` (`1,165+270`) | `93.1%` | `60/60` | `7/9` |
| Act 5 | `Lv60` / `79p` | `Lv14` (`Mag Area II`, `Ele Arm II`, `CC II`, `Ice Bite II`) | `Conc Area`, `Ele Focus`, `Rapid II`, `Ele Arm II` | `10,914` | `75,109` | `1,698` (`1,373+325`) | `93.8%` | `90/100` | `7/9` |
| Act 6 | `Lv65` / `88p` | `Lv15` (`Mag Area II`, `Ele Focus`, `Ele Arm II`, `CC II`) | `Ele Arm II`, `Ele Focus`, `Overabundance II`, `Conc Area` | `14,618` | `93,088` | `1,877` (`1,506+371`) | `94.2%` | `90/100` | `6/9` |

### Endgame Stages (`Early` → `Chase`, Dual Triple-Ele `Hexed Blades` + Flat Lightning Gloves & Rings)
| Stage | Lv / Pts | Clear (`Blade of Night`) / Swings | Clear DPS (Ref %) | Sustained Boss DPS (Ref %) | Static Pool (`L+ES`) | Live PoB2 EHP | Spirit / Slots | Clear Min Mana | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---|---:|---|---|
| **Early** | `Lv75` / `98p` | 5-sup `20Q` / `18.0` | `96,164` | `625,771` (`5.88s` 5M) | `5,844` (`2,019+3,825`) | `17,696` *(est)* | `185/210` / `8/9` | `64.6%` | — | `5.00D <= 5D` *(prov)* |
| **Mid** | `Lv85` / `108p` | **4-sup `20Q`** (`Blaz Crit`) / `12.75` | **`182,427`** | **`2,957,917`** (`2.08s` 5M) | `6,211` (`2,090+4,121`) | `20,141` *(est)* | `135/161` / `6/9` | `60.0%` | — | **`5.93D <= 6D`** *(prov)* |
| **Late** | `Lv95` / `118p` | 5-sup `20Q` (`Anc Call II`, **`0` Eff**) / **`2.55`** | **`610,844`** (`85.7%`) | **`8,704,038`** (`76.5%`, `13.77M` Ecl) | `6,877` (`2,386+4,491`) | **`24,641.7`** *(live)* | **`227/234`** / **`9/9`** | `62.8%` | `119.22` (`5/7`) | **`24.69D <= 25D`** *(prov)* |
| **Chase** | `Lv98` / `121p` | 5-sup `20Q` (`Eff II`) / **`1.60`** | **`759,426`** (`82.4%`) | **`23,734,795`** (`76.2%`, `38.18M` Ecl) | `7,199` (`2,157+5,042`) | **`24,308.9`** *(live)* | **`242/243`** / **`9/9`** | `88.6%` | **`178.25` (`6/7`)** | `143.29D` jewels (`502.73D` ver.) |

- **Ascendancy, Anoint, Spirit & Tech Loadouts (`Blazing Critical` active on `Shroud Lv1` across all 4 Endgame stages; Flat Lightning Gloves/Rings on all 4 Endgame stages; `Whispers of the Damned` omitted):**
  - **Early:** `EE + Grace + Sunder + Thunder` · Anoint: **`Stormkeeper`** (`Amber Amulet`) · `185/210` Sp (`Grim Bargain`, `Ghost Dance` + `Clarity II` + `Precision I`, `Attrition`, **`Mana Remnants`**; `Elemental Expression` free) · `Blade of Night` (`Magnified Area II`, `Elemental Armament II`, `Rapid Attacks II`, `Elemental Focus`, `Efficiency II`) · `Shadow Assault` (`Concentrated Area`, `Close Combat II`, `Elemental Armament II`, `Overabundance II`) · Regular Mana Flask (`0` OOM, `64.6%` clear min mana) · `3` boss buttons.
  - **Mid:** `EE + Sunder + Thunder + Unbound` · Anoint: **`Direct Approach`** (`Solar Amulet` `+35 Sp` prerequisite) · `135/161` Sp (`Grim Bargain` + `Clarity II` + `Precision I` + `Warm Blooded`, **`Mana Remnants`**; `Unbound Avatar` + `Elemental Expression` free) · 4-sup `20Q` `Blade of Night` (`Magnified Area II`, `Rapid Attacks II`, `Blazing Critical`, `Elemental Armament II`) · `Shadow Assault` (`Close Combat II`, `Elemental Armament II`, `Overabundance II`, `Concentrated Area`) · Regular Mana Flask (`60.0%` clear min mana, `63.3%` Lv68) · `4` boss buttons.
  - **Late:** `Grace + Sunder + Thunder + Unbound` · Anoint: **`All For One`** (`Amber Amulet`) · **`227/234` Sp** (`Grim Bargain`, `Elemental Conflux`, **`Mana Remnants`**, **`Blasphemy(Elemental Weakness)`**; `Unbound Avatar` free) · **`Whirling Blades`** (`Rapid Attacks II`) Glory battery (`60.4%` Eclipse uptime, `2.65s` 22M Uber TTK!) · `Shroud Lv1` (`Conceal`, **`Blazing Critical`**, **`Volatile Shades`**, `Rapid Attacks II`, `Cooldown Recovery II`) · `Blade of Night` (`Magnified Area II`, `Elemental Armament II`, `Elemental Focus`, `Close Combat II`, **`Ancestral Call II`**) · `Shadow Assault` (`Close Combat II`, `Elemental Armament II`, `Overabundance II`, `Ice Bite II`, `Concentrated Area`) · **`0` Efficiency supports across the entire skill bar** · `Abundant Ultimate Mana Flask of the Sylvan` · `34.8%` sustained map MS.
  - **Chase:** `Grace + Sunder + Thunder + Unbound` · Anoint: **`Stormbreaker`** (`Amber Amulet`) · **`242/243` Sp** (`Grim Bargain` + `Dialla's Desire` + `Her Declaration`, **`Herald of Thunder`** `Lv12` + `Magnified Area II`, `Elemental Conflux` + `Uhtred's Augury`, **`Mana Remnants`**; `Unbound Avatar` + Set II `Belmund's Bane` **`Batwing Brume`** free) · **`Whirling Blades`** (`Rapid Attacks II`) Glory battery (`59.2%` Eclipse uptime, **`1.76s`** 22M Uber TTK!) · `Shroud Lv1` (`Conceal`, **`Blazing Critical`**, **`Volatile Shades`**, `Rapid Attacks II`, `Cooldown Recovery II`) · `Blade of Night` (`Magnified Area II`, `Elemental Armament II`, `Efficiency II`, `Execute II`, `Close Combat II`) · `Shadow Assault` (`Close Combat II`, `Elemental Armament II`, `Ice Bite II`, **`Execute II`**, `Concentrated Area`) · `Lavianga's Spirits` + `Legacy of Trampletoe` · `75.6%` sustained map MS.

---

## 2. Open Monk Ascendancy Comparison: Invoker vs. Acolyte of Chayula vs. Martial Artist

Both Late and Chase ran full open-ascendancy searches across all three Monk ascendancies (audited in `data/results/invoker_results.json` → `search_evidence.<tier>.fun_comfort_runner_ups.best_per_ascendancy`):

| Tier & Damage-First Refs | Ascendancy (Best Fun-Comfort Finalist) | Boss DPS (Ref %) | Clear DPS (Ref %) | Static Pool | Sim / Live EHP | Map MS | Criteria | Fun Score | Verdict |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| **Late**<br>Boss ref: **`11.39M`** *(Invoker)*<br>Clear ref: **`713.2k`** | **Invoker (Shipped Winner)** (`Blade of Night`, `Grace+Sunder+Thunder+Unbound`) | **`8,704,038`** (`76.5%`) | `610,844` (`85.7%`) | `6,877` | `24,879` / **`24,641.7`** | `34.8%` | `5/7` | **`119.22`** | **Shipped Winner** (highest boss DPS, coherent `Monk2` across all 10 stages, `0` Trial redos) |
| | **Acolyte of Chayula** (`Whirling Blades`, `Archon+Herald+Lucid+Waking`) | `8,603,922` (`75.6%`) | **`820,308`** (`115.0%`) | `6,865` | `26,915` | `37.7%` | `5/7` | `134.58` | Runner-up (mid-pack Trial swap from Invoker required) |
| | **Martial Artist** | — | — | — | — | — | — | — | Zero candidates pass `75%` damage floors |
| **Chase**<br>Boss ref: **`31.16M`** *(Invoker)*<br>Clear ref: **`921.7k`** *(Invoker)* | **Invoker (Shipped Winner)** (`Blade of Night`, `Grace+Sunder+Thunder+Unbound`) | **`23,734,795`** (`76.2%`) | **`759,426`** (`82.4%`) | `7,199` | `24,671` / **`24,308.9`** | `75.6%` | **`6/7`** | **`178.25`** | **Shipped Winner** (only ascendancy passing `75%` floors) |
| | **Acolyte of Chayula** (`Whirling Blades`, `Herald+Lucid+Sap+Waking`) | `6,881,421` (`22.1%`) | `262,475` (`28.5%`) | `7,138` | `23,639` | `75.6%` | `6/7` | `167.70` | Fails `75%` boss & clear floors |
| | **Martial Artist** (`Shadow Assault`, `Adept+Master+Mountain+Stonefist`) | `13,485,563` (`43.3%`) | `157,950` (`17.1%`) | `7,099` | `26,038` | `85.1%` | `6/7` | `160.37` | Fails `75%` boss & clear floors |

---

## 3. Shade Ambushing, Flat Lightning Gear & Public-Build Tech Integration

Audited directly in `data/results/invoker_results.json` with bit-exact `0.0` Python vs. C++17 parity (`tests/test_invoker_combat_accel.py`):

1. **Shade Ambushing Mechanic (`Keywords.txt:7322-7422,7820-7826`) & Flat Lightning Gear (`invoker/items_base.py`):**
   - Shade attacks count as Ambushing Attacks when ambushing (inheriting Ambush damage/crit, Lunaris 100% Phys→Cold conversion, Lucky Ambush, and exact expended Darkness while Empowerment stays player-only). Together with switching non-leech `triple_ele` Gloves/Ring 1/Ring 2 from flat Physical to same-tier Priority-1 **Flat Lightning** (`Shocking`/`Discharging`/`Electrocuting`), sustained Boss DPS more than doubled in Late (`4.11M → 8.70M`) and nearly doubled in Chase (`12.52M → 23.73M`).
   - Because Eclipse burst multiplied ~3×, both Late and Chase naturally adopted **`Whirling Blades`** (`Rapid Attacks II`) to impale bosses and feed `Grim Bargain` Glory (`60.4%` Late / `59.2%` Chase Eclipse uptime), and Chase `Shadow Assault` upgraded `Overabundance II → Execute II` (preserving full Shade duration for massive `38.18M` Eclipse bursts).
2. **Public-Build Tech (`Mana Remnants`, `Blazing Critical`, `Ancestral Call II`, `Volatile Shades`):**
   - **`Mana Remnants`** (`30` Spirit, `Remnant Potency + Abundant Remnants II + Harmonic Remnants II`): adopted across **all 4 Endgame stages** (`Early`–`Chase`), generating `192.2–260.7` boss Mana/s and allowing Early–Late to run charge-limited regular Mana Flasks with `0` Efficiency supports on Late.
   - **`Blazing Critical`** (`0%` cost mult, `5.0s` `+15%` Gain as Extra Fire on crit): adopted on `Shroud Lv1` across all 4 Endgame stages (and on Mid `Blade of Night`).
   - **`Ancestral Call II`** (`120%` cost, `3.0s` interval, `50%` echo damage onto up to 2 *other* living enemies with zero single-target boss shotgunning): adopted on **Late `Blade of Night`**, pushing Late clear to `610.8k` (`2.55` swings/pack).
   - **`Volatile Shades`** (`120%` mana mult): adopted on both **Late and Chase `Shroud Lv1`** (`62.8%` Late / `88.6%` Chase clear min mana, `0` OOM across all 3 Shroud reset modes and Lv68/75 fast packs).
3. **Core Invariants:** Dual Triple-Elemental `Hexed Blades`, hard static `Life + ES` `POOL_FLOORS` (`5,800 / 6,200 / 6,800 / 7,000`), `Unbound Avatar` `Lv19/0%Q` (Mid) / `Lv20/0%Q` (Late & Chase), `Lavianga's Spirits` audited at median `75%` reduced roll, `Belmund's Bane` `Batwing Brume` bound as item-granted (`0` PoB2 warnings), and `0` open Attribute bridges across all 10 stages.

---

## 4. Honest Caution Points for Players

- **Keep `Shroud` at `Lv1` Across All 10 Stages:** Leveling `Shroud` past `Lv1` spikes Mana cost on fast Lv68–75 packs without increasing stealth damage, causing OOM stalls (`+gem levels` on gear already scale it cleanly).
- **Explicit Eclipse & Rare-Mob Cadence (No `Whispers`):** Map with `Shroud → Blade of Night` and finish tanky rares with `Shadow Assault`. On bosses, hold `Shroud` once Glory reaches **`75G`**, weave `Whirling Blades` on Late/Chase to build Glory fast, pop **`Eclipse` at `100G` and `>= 15` Darkness** (`+ Unbound Avatar`), and hold `Shadow Assault`.
- **Mid `+35 Sp` Solar Amulet Prerequisite:** Mid drops `Lead me through Grace...` (`135/161` Sp on a **`Solar Amulet`**). Equip your `+35` Spirit Amulet **before** respeccing out of `Grace` when transitioning from Early to Mid.
- **Chase `Herald of Thunder` (`30` Sp) Optional Defensive Swap:** Chase runs `Herald of Thunder` (`Lv12`, `242/243` Sp). Swap `Herald of Thunder` → **`Wind Dancer`** for the exact same `30` Spirit if you prefer extra Evasion with zero passive or gear changes.
- **Late Provisional Budget Ceiling (`24.69D <= 25D`):** Late's ledger is **`10.64D` exchange-verified** + **`2.63D` modeled jewels** + **`11.42D` unverified per-slot shopping ceilings** across 13 rare/unpriced slots (`24.69D` provisional total). Prioritize Flat Lightning + Crit/Attack Speed on Gloves/Rings and Triple-Ele `Hexed Blades`.
- **Offline Artifacts vs. `pob_links.json`:** Local `pob2/invoker.xml`, `pob2/invoker.pob2.txt`, `stages/*.build`, and `pob2/pob_links.json` (`https://poe.ninja/poe2/pob/317b9`) all reflect `main @ 3975888`; future offline rebuilds (`--no-upload`) will not refresh `pob_links.json` until republished (`sebbuild build invoker`).
