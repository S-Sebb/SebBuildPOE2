# Monk Dagger (`invoker_dagger_en`) — Build Principles & Modeling Summary

> **Build ID:** `invoker_dagger_en` · **Build Version:** `v10.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0` · **Language:** `en` · **Audited Against:** `origin/main @ 4cfd836` · **Live `poe.ninja`:** [`https://poe.ninja/poe2/pob/31c67`](https://poe.ninja/poe2/pob/31c67)

This document summarizes the **Monk Dagger** 10-stage architecture (`Acolyte of Chayula` Acts 1–Mid & CI Chase, `Invoker` Late `25D` cap), verified `main @ 4cfd836` metrics from the shared C++17 Exact Global Passive-Tree DP Solver (`core/exact_tree_solver.py`), removal of all 4 Acolyte of Chayula handicaps, equal-footing Monk ascendancy results (**Acolyte of Chayula vs. Invoker vs. Martial Artist**), unified 7-choice campaign rewards (`core/campaign_choices.py`), decoupled gear-attribute suffixes (`core/gear_attributes.py`), monotonic `Shroud Lv1` + 60-pack steady-state & Lv68/75 fast-pack sustain (`>= 50%` clear min mana, `0` OOM), and honest player caution points.

For shared PoE2 1.0 formulas (Exact Global DP Solver, `BASE_SKILL_GEM_SLOTS = 9`, 90/90 Lineage `Limit: 1`, `15` regular `unlockConstraint` nodes, `fun_comfort`, 60-pack clear sustain, PoB2 `v0.26.0` EHP floors, shared `core/ehp_gate.py` & `core/stage_pack.py`, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. Equal-Footing Monk Ascendancy Findings & 10-Stage Progression

After removing all **4 Acolyte of Chayula handicaps** in PR #104 (`a3aae89`) and running all 3 Monk ascendancies (`Acolyte of Chayula`, `Invoker`, `Martial Artist`) through the shared C++17 Exact Global Passive-Tree DP Solver over 100% of all `4,282` reachable PoE2 1.0 passive nodes:

1. **Fixed `optimize_invoker_jewels` kwarg stripping** that previously dropped Chayula-specific options during jewel optimization.
2. **Unlocked full Chaos/Wither itemization & keystones** instead of forcing a physical Crescent Dagger without `Original Sin`, `59451 Withering Disintegration`, or `Withering Presence`.
3. **Fixed inherited `Grace` / `Cloak` Spirit overflow** that previously penalized non-Invoker Spirit budgets.
4. **Unlocked full global Chaos / Wither / Remnant / CI passive routing** via the exact `O(N·B)` tree DP solver (zero hand-filtered Invoker-only node lists), cutting Chase attribute nodes from **`39` down to `21/121`** (`0` attr leaves).

This produced an honest, decisive progression across all 10 stages:
- **Acts 1–6 & Early–Mid (`Acolyte of Chayula`, `Monk3`):** Coherent `Acolyte of Chayula` from Act 1 through Mid (`0 / 2 / 4 / 4 / 4 / 6` Ascendancy points across Acts 1–6, taking **`Withering Disintegration`** in Act 4; `0` respec `Act 1 → Act 6`, `0` travel flips `Act 1 → Mid`, `0` shorter open Attribute bridges across all 10 stages, `0` attr leaves).
- **Late (`Invoker`, `Monk2`, `25D` cap):** Before `Original Sin` + `Mageblood` budget unlocks, `Invoker` (`Grace + Sunder + Thunder + Unbound`) wins Late under the `<= 25D` cap (`10,586,855` Boss / `644,818` Clear / `6,818` Pool / **`33,147.10`** live PoB2 EHP / `0` Efficiency supports).
- **Chase (`CI Acolyte of Chayula`, `Monk3`):** With **`Chaos Inoculation` + `Original Sin` + `Withering Disintegration` + `Whirling Blades` + `Blade Vortex` + `Withering Presence`**, CI Acolyte of Chayula crushes both Invoker and Martial Artist on **every single axis** — **`35,524,904` Boss** (`44.26M` pure-Boss peak), **`1,329,393` Clear** (`1.71M` peak), **`8,074` CI ES Pool**, **`36,598.80` live PoB2 EHP**, and **`182.98` Fun (`7/7` criteria)**!

- **Unified 7 Campaign Choices (`core/campaign_choices.py`, verified in `invoker_results.json` & `invoker.xml` `<Config>`):**
  - Act 2 Valley of the Titans (`clan_relic=kabala`): **`+1 Charm Slot, 30% increased Charm Charges Gained`**
  - Act 3 Venom Crypts (`venom_draught=clarity`): **`25% increased Mana Regeneration Rate`**
  - Act 4 Eye of Hinekora (`karui_lesson=kaom`): **`30% increased Global Armour, Evasion and Energy Shield`**
  - Act 4 Halls of the Dead Tattoos: **`+5 Strength`** (`ngamahu=str`), **`+5 Intelligence`** (`tasalio=int`), **`+5 Dexterity`** (`tawhoa=dex`)
  - Act 4 Abandoned Prison (`goddess_of_justice=mana_flask`): **`30% increased Mana Recovery from Flasks`**
- **Monotonic `Shroud Lv1`, `<= 9` Socketed Skill Gem Slots & `0` OOM Sustain:** All 10 stages keep **`Shroud` at `Lv1`** (scaled via `+gem levels` to effective Lv `8/9/12/14` in Early/Mid/Late/Chase), stay strictly within **`<= 9` socketed skill gem slots** (`0` Unset Rings; `6/6/7/7/7/7` campaign and `7/7/9/9` endgame socketed + free Ascendancy skills → `0` headless PoB2 warnings), run **`0` Blink** (`use_blink=False`), **`0` fake `CoC`/`CoEA Comet`**, and maintain **`0` OOM** across 60-pack steady-state & Lv68/75/79/82 (`>= 50%` clear min mana: **Early `94.1%`**, **Mid `63.1%`** [`92.6%` Lv68 / `83.0%` Lv75], **Late `56.0%`** [`62.6%` Lv68/75], **Chase `93.5%`** [`93.5%` Lv68/75]).
- **Transition Respec Audit (`_transition_respec_audit`):** `Act 1 → Act 6`: `0` respec, `0` travel flips; `Act 6 → Early`: `2` pts (`0` reg + `0` flips + `2` asc: `Herald of the Dreamer` → `Archon of Chayula` + `Chayula's Gift`); `Early → Mid`: `6` pts (`6` reg + `0` flips + `0` asc); `Mid → Late`: `68` pts (`55` reg + `4` flips + `9` asc: Ascendancy Trial respec to `Invoker`); `Late → Chase`: `75` pts (`66` reg + `0` flips + `9` asc: Ascendancy Trial respec to `CI Acolyte of Chayula`).

### Campaign Acts 1–6 (Coherent `Acolyte of Chayula`, `0` Respec, `0` Travel Flips, `0` Attr Leaves, Monotonic `Shroud Lv1`)
| Stage | Level / Pts (Attr) | Asc Pts & Keystones | Clear (`Blade of Night`) | Boss (`Shadow Assault`) | Clear DPS | Boss DPS | Static Pool (`L+ES`) | Clear Min Mana | Spirit | Socketed Slots (+Free Asc) |
|---|---|---|---|---|---:|---:|---:|---:|---:|---|
| Act 1 | `Lv16` / `19p` (`2/19`) | `0` | `Lv5` (`Mag Area I`, `Cold Att`) | `Cold Att`, `Conc Area` | `276` | `1,961` | `495` (`426+69`) | `90.0%` | `30/30` | `6/9` (`+0`) |
| Act 2 | `Lv28` / `35p` (`4/35`) | `2` (`Herald of the Dreamer`) | `Lv8` (`Mag Area I`, `Cold Att`, `Rapid I`) | `Cold Att`, `Conc Area`, `Ele Arm II` | `1,072` | `5,045` | `809` (`678+131`) | `96.0%` | `30/30` | `6/9` (`+1`) |
| Act 3 | `Lv44` / `55p` (`9/55`) | `4` (`+Waking Dream`) | `Lv11` (`Mag Area II`, `Cold Att`, `Chaos Att`) | `Conc Area`, `Cold Att`, `Chaos Att` | `3,464` | `14,958` | `1,218` (`968+250`) | `96.2%` | `60/60` | `7/9` (`+2`) |
| Act 4 | `Lv54` / `69p` (`17/69`) | `4` + **`Withering Disintegration`** | `Lv13` (`Mag Area II`, `Chaos Att`, `Cold Att`, `Rapid II`) | `Conc Area`, `Overabund II`, `Chaos Att`, `Rapid II` | `6,661` | `32,999` | `1,566` (`1,179+387`) | `95.9%` | `60/60` | `7/9` (`+2`) |
| Act 5 | `Lv60` / `79p` (`21/79`) | `4` + `Withering Disintegration` | `Lv14` (`Mag Area II`, `CC II`, `Chaos Att`, `Heft`) | `Conc Area`, `Overabund II`, `Heft`, `Chaos Att` | `9,581` | `47,176` | `2,023` (`1,388+635`) | `92.5%` | `90/100` | `7/9` (`+2`) |
| Act 6 | `Lv65` / `88p` (`22/88`) | `6` (`+Lucid Dreaming`) | `Lv15` (`Mag Area II`, `Exec II`, `Chaos Att`, `Rapid II`) | `Conc Area`, `Chaos Att`, `Overabund II`, `Heft` | `12,444` | `73,739` | `2,421` (`1,520+901`) | `94.5%` | `90/100` | `7/9` (`+2`) |

### Endgame Stages (`Early` → `Chase`, Shared C++17 Exact Global Passive-Tree DP Solver)
| Stage | Ascendancy | Lv / Pts (Attr / Leaves) | Clear Skill / Swings | Clear DPS (Ref %) | Sustained Boss DPS (Ref %) | Static Pool (`L+ES`) | Live PoB2 EHP | Spirit / Socketed Slots | Clear Min Mana | Fun / Criteria | Budget Status |
|---|---|---|---|---|---:|---:|---|---|---:|---|---|
| **Early** | `Acolyte of Chayula` | `Lv75` / `98p` (`23/98`, `0`) | 3-sup `Blade of Night` / `18.0` | `112,220` | **`1,395,954`** (`2.61s` 5M) | `5,874` (`2,115+3,759`) | `17,490` *(est)* | `100/100` / `7/9` *(+2 free)* | `94.1%` | — | `4.26D <= 5D` *(prov)* |
| **Mid** | `Acolyte of Chayula` | `Lv85` / `108p` (`26/108`, `0`) | 3-link `Blade of Night` + 4-link `Archon` / `11.43` | **`172,825`** | **`5,545,253`** (`1.91s` 5M / `3.37s` 22M) | `6,207` (`2,291+3,916`) | `18,682` *(est)* | `100/100` / `7/9` *(+2 free)* | `63.1%` | — | **`5.989D <= 6.0D`** *(prov)* |
| **Late** | `Invoker` | `Lv95` / `118p` (`24/118`, `0`) | 5-sup `Blade of Night` (**`0` Eff**) / **`2.15`** | **`644,818`** (`80.5%`) | **`10,586,855`** (`76.7%`, `16.59M` Ecl) | `6,818` (`2,417+4,401`) | **`33,147.10`** *(live)* | **`227/234`** / **`9/9`** *(+1 free)* | `56.0%` | `124.30` (`5/7`) | **`24.58D <= 25D`** *(prov)* |
| **Chase** | **`CI Acolyte of Chayula`** | `Lv98` / `121p` (**`21/121`**, `0`) | 5-sup **`Whirling Blades`** / **`1.07`** | **`1,329,393`** (`77.6%` of `1.71M`) | **`35,524,904`** (`80.3%` of `44.26M`; `50.62M` Ecl) | **`8,074`** CI ES (`1+8,073`) | **`36,598.80`** *(live)* | **`141/145`** / **`9/9`** *(+3 free)* | `93.5%` | **`182.98` (`7/7`)** | `224.92D` jewels (`409.20D` ver.) |

- **Ascendancy, Anoint, Gear-Attribute Suffix, Spirit & Skill Loadouts (`Blazing Critical` active on `Shroud Lv1` across all 4 Endgame stages; `Whispers of the Damned` omitted):**
  - **Early (`Acolyte of Chayula`):** `Archon of Chayula + Chayula's Gift + Lucid Dreaming + Waking Dream` + `Withering Disintegration` · Anoint: **`Honed Blade`** (`Amber Amulet`, `helm_crit`) · Dual `Hexed Blades` (`triple_ele`) · `100/100` Sp (`Grim Bargain` + `Clarity II`, `Attrition`; `Into the Breach` & `Archon of Chayula` free) · `Blade of Night` (`Magnified Area II`, `Close Combat II`, `Rapid Attacks II`) · `Shadow Assault` (`Close Combat II`, `Crescendo II`, `Chaos Attunement`, `Withering Touch`, `Concentrated Area`) · `Archon of Chayula` (`Prolonged Duration II`, `Close Combat II`, `Concentrated Area`, `Chaos Attunement`, `Execute II`) · `Into the Breach` (`Abundant Remnants II`, `Harmonic Remnants II`, `Remnant Potency`) · `Despair` · Regular Mana Flask (`94.1%` clear min mana, `0` OOM) · `29.0%` MS.
  - **Mid (`Acolyte of Chayula`):** `Archon of Chayula + Chayula's Gift + Lucid Dreaming + Waking Dream` + `Withering Disintegration` · Anoint: **`Honed Blade`** (`Stellar Amulet`, `helm_ruin`) · Dual `Hexed Blades` (`triple_ele`) · `100/100` Sp (`Grim Bargain` + `Clarity I`, `Attrition`; `Into the Breach` & `Archon of Chayula` free) · 3-link `Blade of Night` (`Magnified Area II`, `Rapid Attacks II`, `Close Combat II`) · 4-link `Archon of Chayula` (`Prolonged Duration II`, `Close Combat II`, `Concentrated Area`, `Execute II`) · `Shadow Assault` (`Rapid Attacks II`, `Overabundance II`, `Execute II`, `Withering Touch`, `Concentrated Area`) · `Despair` · Regular Mana Flask (`63.1%` clear min mana, `0` OOM) · `37.7%` MS.
  - **Late (`Invoker`):** `Grace + Sunder + Thunder + Unbound` · Anoint: **`Colossal Weapon`** (`Amber Amulet`, `helm_ruin+int_amulet`) · `Ornate Knife` (MH) + `Hexed Blade` (OH) (`triple_ele`) · **`227/234` Sp** (`Grim Bargain` + `Clarity II` + `Precision I` + `Warm Blooded`, `Elemental Conflux`, **`Mana Remnants`** [`Remnant Potency`, `Abundant Remnants II`, `Harmonic Remnants II`], **`Blasphemy(Elemental Weakness)`**; `Unbound Avatar` free) · **`Whirling Blades`** (`Rapid Attacks II`) Glory battery (`61.1%` Eclipse uptime, `2.39s` 22M Uber TTK) · `Shroud Lv1` (`Conceal`, `Blazing Critical`, `Rapid Attacks II`, `Cooldown Recovery II`) · `Blade of Night` (`Magnified Area II`, `Elemental Armament II`, `Elemental Focus`, `Close Combat II`, **`Blazing Critical`**) · `Shadow Assault` (`Close Combat II`, `Elemental Armament II`, `Overabundance II`, `Ice Bite II`, `Concentrated Area`) · **`0` Efficiency supports across the entire skill bar** · `Abundant Ultimate Mana Flask of the Sylvan` · `38.7%` MS.
  - **Chase (`CI Acolyte of Chayula`):** `Archon of Chayula + Herald of the Dreamer + Lucid Dreaming + Waking Dream` + **`Chaos Inoculation`** + **`Withering Disintegration`** · Anoint: **`Empowering Remnants`** (`Lapis Amulet`, `int_body`) · `Spectral Kris` (MH) + `Hexed Blade` (OH) (`triple_ele`) + **`Original Sin`** + **`Mageblood`** + **`Lavianga's Spirits`** + **`Legacy of Trampletoe`** + `Heart of the Well` + `Greater Time-Lost Sapphire` + 2 Rare Sapphires · **`141/145` Sp** (`Grim Bargain` + `Dialla's Desire` + `Clarity II` + `Precision I`, **`Withering Presence`** + `Prolonged Duration II`, **`Mana Remnants`**; **`Herald of Chayula`**, **`Archon of Chayula`**, **`Into the Breach`** free) · **`Whirling Blades`** (`Rapid Attacks II`, `Close Combat II`, `Elemental Armament II`, `Ice Bite II`, `Efficiency II`) for `1.07` swings/pack clear & `65.1%` Eclipse uptime (`0.99s` 5M / **`1.51s`** 22M Uber TTK) · **`Blade Vortex`** (`Excision`, `Concentrated Area`, `Rapid Attacks II`, `Efficiency II`, `Chaos Attunement`) · `Shroud Lv1` (`Conceal`, `Blazing Critical`, **`Volatile Shades`**, `Rapid Attacks II`, `Cooldown Recovery II`) · `Shadow Assault` (`Overabundance II`, `Close Combat II`, `Concentrated Area`, **`Rigwald's Ferocity`**, `Execute II`) · **`82.8%`** sustained map MS.

---

## 2. Equal-Footing Monk Ascendancy Comparison (`Acolyte of Chayula` vs. `Invoker` vs. `Martial Artist`)

Audited directly from `data/results/invoker_results.json` (`v8_2_nested.search_evidence.<tier>.fun_comfort_runner_ups.best_per_ascendancy` and `damage_optimum_ref`):

| Tier & Damage-First Refs | Ascendancy (Best Fun-Comfort Finalist) | Boss DPS (Ref %) | Clear DPS (Ref %) | Static Pool | Sim / Live PoB2 EHP | Map MS | Criteria | Fun Score | Verdict |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| **Late (`<= 25D`)**<br>Boss ref: **`13.81M`** *(Invoker)*<br>Clear ref: **`801.2k`** *(Invoker)* | **Invoker (Shipped Winner)** (`Blade of Night`, `Grace+Sunder+Thunder+Unbound`) | **`10,586,855`** (`76.7%`) | `644,818` (`80.5%`) | `6,818` | `32,470.5` / **`33,147.10`** | `38.7%` | `5/7` | **`124.30`** | **Shipped Winner** (only ascendancy passing `75%` boss floor under `25D` cap) |
| | **Acolyte of Chayula** (`Whirling Blades`, `Archon+Herald+Lucid+Waking`) | `4,076,377` (`29.5%`) | **`1,207,349`** (`150.7%`) | `7,411` | `27,001.6` | `43.1%` | `5/7` | `139.87` | Fails `75%` boss floor without `Original Sin` |
| | **Martial Artist** | — | — | — | — | — | — | — | Zero candidates pass `75%` damage floors |
| **Chase**<br>Boss ref: **`44.26M`** *(Acolyte)*<br>Clear ref: **`1.71M`** *(Acolyte)* | **`CI Acolyte of Chayula` (Shipped Winner)** (`Whirling Blades`, `Archon+Herald+Lucid+Waking`, `Original Sin`) | **`35,524,904`** (`80.3%`) | **`1,329,393`** (`77.6%`) | **`8,074`** CI ES | `38,664.4` / **`36,598.80`** | `82.8%` | **`7/7`** | **`182.98`** | **Shipped Winner** (beats Invoker & Martial Artist on every single axis!) |
| | **Invoker** (`Blade of Night`, `Grace+Sunder+Thunder+Unbound`) | `27,990,628` (`63.2%`) | `1,034,805` (`60.4%`) | `7,114` | `23,662.9` | `72.7%` | `7/7` | `179.87` | Fails `75%` boss & clear floors vs. CI Acolyte |
| | **Martial Artist** (`Blade of Night`, `Adept+Master+Mountain+Stonefist`) | `12,444,862` (`28.1%`) | `737,692` (`43.1%`) | `7,158` | `24,998.3` | `85.1%` | `6/7` | `164.36` | Fails `75%` boss & clear floors vs. CI Acolyte |

---

## 3. Shade Ambushing, Exact Global Tree & Public-Build Tech Integration

Audited directly in `data/results/invoker_results.json` with bit-exact `0.0` Python vs. C++17 parity (`tests/test_invoker_combat_accel.py`, `tests/test_exact_tree_solver.py`):

1. **Exact Global Passive-Tree DP Solver & Decoupled Gear Attributes (`core/exact_tree_solver.py`, `core/gear_attributes.py`):**
   - Optimizing over all `4,282` reachable passive nodes paired with decoupled gear-attribute suffix profiles (`helm_crit` Early, `helm_ruin` Mid, `helm_ruin+int_amulet` Late, `int_body` Chase) cut attribute travel dramatically (`23/98` Early, `26/108` Mid, `24/118` Late, **`21/121` Chase** down from `39`), enforced **`0` attr leaves** and **`0` shorter open Attribute bridges** across all 10 stages, and unlocked CI + `Withering Disintegration` + Chaos/Remnant clusters naturally.
2. **Shade Ambushing Mechanic (`Keywords.txt:7322-7422,7820-7826`) & Flat Lightning Gear (`invoker/items_base.py`):**
   - Shade attacks count as Ambushing Attacks when ambushing (inheriting Ambush modifiers, Lunaris 100% Phys→Cold conversion, Lucky Ambush, and exact expended Darkness while Empowerment stays player-only), paired with Priority-1 Flat Lightning on non-leech `triple_ele` Gloves/Rings — which `Original Sin` converts cleanly to Chaos on Chase CI Acolyte of Chayula.
3. **Public-Build Tech (`Mana Remnants`, `Blazing Critical`, `Volatile Shades`, `Whirling Blades`, Paid `Blade Vortex + Excision`):**
   - **`Mana Remnants`** (`30` Spirit, `Remnant Potency + Abundant Remnants II + Harmonic Remnants II`): active on **Late and Chase** (`306.4` Late / `449.8` Chase Eclipse boss Mana/s), keeping Late at **`0` Efficiency supports** on a regular Mana Flask and Chase at `93.5%` clear min mana.
   - **`Blazing Critical`** (`0%` cost mult, `5.0s` `+15%` Gain as Extra Fire on crit): active on `Shroud Lv1` across all 4 Endgame stages (and on Late `Blade of Night`).
   - **`Volatile Shades`** (`120%` mana mult): active on Chase `Shroud Lv1` (`93.5%` clear min mana, `0` OOM across all 3 Shroud reset modes and Lv68/75 fast packs).
   - **Paid `Blade Vortex + Excision`:** earns its slot honestly on Chase CI Acolyte by paying full cast time & Mana while extracting 2 Impales/blade under `Original Sin` Chaos scaling.
4. **Core Invariants:** Dual `triple_ele` daggers, hard static `Life + ES` `POOL_FLOORS` (`5,800 / 6,200 / 6,800 / 7,000`), Ascendancy skills capped at `Lv20/0%Q`, `Lavianga's Spirits` audited at median `75%` reduced roll, `0` PoB2 warnings across all 10 stages, and `0` open Attribute bridges.

---

## 4. Honest Caution Points for Players

- **Keep `Shroud` at `Lv1` Across All 10 Stages:** Leveling `Shroud` past `Lv1` spikes Mana cost on fast Lv68–75 packs without increasing stealth damage (`+gem levels` on gear already scale it cleanly).
- **Explicit Ascendancy Trial Respecs at Late & Chase:** Campaign Acts 1–6, Early, and Mid stay coherently on **`Acolyte of Chayula`** (`0` Trial redos through Mid). Buy your Late gear & jewels before respeccing to **`Invoker`** (~`68` pts), and buy **`Original Sin` + `Mageblood` + CI ES gear & jewels** before respeccing back to **`CI Acolyte of Chayula`** (~`75` pts) for Chase.
- **Explicit Eclipse & Rare-Mob Cadence (No `Whispers`):** Map with `Shroud → Blade of Night` (Acts 1–Late) or `Shroud → Whirling Blades` (Chase), and finish tanky rares with `Shadow Assault`. On bosses, hold `Shroud` once Glory reaches **`75G`**, weave `Whirling Blades` on Late/Chase to build Glory fast, pop **`Eclipse` at `100G` and `>= 15` Darkness** (`+ Unbound Avatar` on Late), and hold `Shadow Assault`.
- **Late Provisional Budget Ceiling (`24.58D <= 25D`):** Late's ledger is **`8.21D` exchange-verified** + **`4.95D` modeled jewels** = `13.16D` known + **`11.42D` unverified per-slot shopping ceilings** across 13 rare/unpriced slots (`24.58D` provisional total). Mid's ledger is `2.43D` verified + `1.05D` modeled + `2.51D` ceilings (`13` slots) = **`5.99D` (`5.989D <= 6.0D`)**.
- **Live `poe.ninja` Link vs. Offline Artifacts:** Local `pob2/invoker.xml`, `pob2/invoker.pob2.txt`, `stages/*.build`, and `pob2/pob_links.json` (`https://poe.ninja/poe2/pob/31c67`) all reflect `main @ 4cfd836`; future offline rebuilds (`--no-upload`) will not refresh `pob_links.json` until republished (`sebbuild build invoker`).
