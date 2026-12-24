# Monk Dagger (`invoker_dagger_en`) — Build Principles & Modeling Summary

> **Build ID:** `invoker_dagger_en` · **Build Version:** `v10.0.0` · **SebBuildPOE2:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0.1` · **Language:** `en` · **Audited Against:** `origin/main @ 2147308` · **Live `poe.ninja`:** [`https://poe.ninja/poe2/pob/31fc0`](https://poe.ninja/poe2/pob/31fc0)

This document summarizes the **10/10 coherent `Acolyte of Chayula` Monk Dagger** architecture (`0` mid-pack Ascendancy respecs across all 10 stages!), verified `main @ 2147308` PoE2 `1.0.1` metrics from the shared C++17 Exact Global Passive-Tree DP Solver (`core/exact_tree_solver.py`), unified 3-axis criteria (**Clearing**, **Expedition Clearing** at `4.0×` HP / `1.75×` Armour / `75%` Ele / `50%` Chaos, **Bossing**), removal of all 4 Acolyte of Chayula handicaps, equal-footing Monk ascendancy results (**Acolyte of Chayula vs. Invoker vs. Martial Artist**), unified 7-choice campaign rewards (`core/campaign_choices.py`), decoupled gear-attribute suffixes (`core/gear_attributes.py`), monotonic `Shroud Lv1` + 60-pack steady-state & Lv68/75 fast-pack sustain (`>= 50%` clear min mana, `0` OOM), and honest player caution points.

For shared PoE2 1.0.1 formulas (Exact Global DP Solver, unified 3-axis `fun_comfort`, `BASE_SKILL_GEM_SLOTS = 9`, 90/90 Lineage `Limit: 1`, `15` regular `unlockConstraint` nodes, 60-pack clear sustain, PoB2 `v0.26.0` EHP floors, shared `core/ehp_gate.py` & `core/stage_pack.py`, leech/jewel geometry, and provisional budget policy), see [docs/BUILD_PRINCIPLES.md](../../docs/BUILD_PRINCIPLES.md) and [docs/ASSUMPTIONS.md](../../docs/ASSUMPTIONS.md).

---

## 1. 10/10 Coherent `Acolyte of Chayula` Progression & Equal-Footing Ascendancy Findings

After removing all **4 Acolyte of Chayula handicaps** and running all 3 Monk ascendancies (`Acolyte of Chayula`, `Invoker`, `Martial Artist`) through the shared C++17 Exact Global Passive-Tree DP Solver over 100% of all `4,341` reachable PoE2 `1.0.1` passive nodes under the unified 3-axis criteria:

1. **Fixed `optimize_invoker_jewels` kwarg stripping** that previously dropped Chayula-specific options during jewel optimization.
2. **Unlocked full Chaos/Wither itemization & keystones** (`Original Sin`, `Coward's Legacy` on Late, `59451 Withering Disintegration`, `Withering Presence`, `Herald of Chayula` Decay scaling, and Original Sin `Whirling Blades` support modeling).
3. **Fixed inherited `Grace` / `Cloak` Spirit overflow** that previously penalized non-Invoker Spirit budgets.
4. **Unlocked full global Chaos / Wither / Remnant / CI passive routing** via the exact `O(N·B)` tree DP solver (zero hand-filtered node lists, zero legacy `prune_dead_passive_nodes` patching), yielding **`0` dead leaves and `0` attr leaves across all 10 stages**.

Result: **`Acolyte of Chayula` (`Monk3`) wins cleanly across ALL 10 stages** (`Act 1` through `Chase` — **zero Ascendancy Trial respecs**!):
- **Acts 1–6 & Early–Mid (`Acolyte of Chayula`):** `0 / 2 / 4 / 4 / 4 / 6` Ascendancy points across Acts 1–6 (`Withering Disintegration` in Act 4), `0` respec `Act 1 → Act 6`, `0` travel flips `Act 1 → Mid`, `0` shorter open Attribute bridges across all 10 stages, `0` dead leaves, `0` attr leaves.
- **Late (`CI Acolyte of Chayula`, `25D` cap):** With `Chaos Inoculation` + `Original Sin` + `Coward's Legacy` + `Whirling Blades` + `Blade Vortex` + `Withering Presence` + `Mana Remnants` + `Lavianga's Spirits` (`Beastial Skin` anoint), CI Acolyte of Chayula crushes Late Invoker (`8.42M` Boss / `429k` Clear) with **`20,156,953` Boss** (`78.1%`), **`927,668` Clear** (`75.6%`), **`1,881,975` Expedition Clear** (`84.4%`), **`7,062` CI ES Pool**, **`31,645.80` live PoB2 EHP**, and **`140.81` Fun (`5/7`)** — inside the `25D` provisional budget (`24.58D <= 25D`) and only `~33` passive pts respec from Mid!
- **Chase (`CI Acolyte of Chayula`):** Upgrading to **`Mageblood` + WS2 `Belmund's Bane` (`Batwing Brume`) + `Volatile Shades` + `Spiral into Insanity` anoint**, Chase reaches **`34,383,872` Boss** (`76.6%` of `44.87M`, `50.07M` Eclipse, `0.87s` 5M / `1.47s` 22M), **`1,662,216` Clear** (`98.2%` of `1.69M`, **`1.00` swings/pack**), **`2,866,926` Expedition Clear** (`93.9%` of `3.05M`), **`7,370` CI ES Pool**, **`35,573.60` live PoB2 EHP**, **`21/121` attr** (`0` leaves), and **`198.48` Fun (`7/7` criteria)** — beating both Invoker and Martial Artist by nearly `2×–3×` on every single axis!

- **Unified 7 Campaign Choices (`core/campaign_choices.py`, verified in `invoker_results.json` & `invoker.xml` `<Config>`):**
  - Act 2 Valley of the Titans (`clan_relic=kabala`): **`+1 Charm Slot, 30% increased Charm Charges Gained`**
  - Act 3 Venom Crypts (`venom_draught=clarity`): **`25% increased Mana Regeneration Rate`**
  - Act 4 Eye of Hinekora (`karui_lesson=kaom`): **`30% increased Global Armour, Evasion and Energy Shield`**
  - Act 4 Halls of the Dead Tattoos: **`+5 Strength`** (`ngamahu=str`), **`+5 Intelligence`** (`tasalio=int`), **`+5 Dexterity`** (`tawhoa=dex`)
  - Act 4 Abandoned Prison (`goddess_of_justice=mana_flask`): **`30% increased Mana Recovery from Flasks`**
- **Monotonic `Shroud Lv1`, `<= 9` Socketed Skill Gem Slots & `0` OOM Sustain:** All 10 stages keep **`Shroud` at `Lv1`**, stay strictly within **`<= 9` socketed skill gem slots** (`0` Unset Rings; `6/6/7/7/7/7` campaign and `7/7/9/8` endgame socketed + free Ascendancy/item skills → `0` headless PoB2 warnings), run **`0` Blink** (`use_blink=False`), **`0` fake `CoC`/`CoEA Comet`**, and maintain **`0` OOM** across 60-pack steady-state, Expedition waves, & Lv68/75/79/82 (`>= 50%` clear min mana: **Early `94.1%`**, **Mid `63.1%`**, **Late `93.5%`**, **Chase `93.1%`**).
- **Manual 10-Stage XML Audit:** Verified `0/10` dead leaves (Stage 9 Late's 3 `Decay` nodes `42064 → 56176 → 33104` scale `Herald of the Dreamer` → `Herald of Chayula` `+51% Decay inflicted`, worth `+171k` Boss / `+154k` Clear / `+322k` Expedition Clear), `0/10` dangling attribute leaves, and `0/10` unmet `unlockConstraint`.

### Campaign Acts 1–6 (Coherent `Acolyte of Chayula`, `0` Respec, `0` Travel Flips, `0` Attr Leaves, Monotonic `Shroud Lv1`)
| Stage | Level / Pts (Attr) | Asc Pts & Keystones | Clear (`Blade of Night`) | Boss (`Shadow Assault`) | Clear DPS | Boss DPS | Static Pool (`L+ES`) | Clear Min Mana | Spirit | Socketed Slots (+Free Asc) |
|---|---|---|---|---|---:|---:|---:|---:|---:|---|
| Act 1 | `Lv16` / `19p` (`2/19`) | `0` | `Lv5` (`Mag Area I`, `Cold Att`) | `Cold Att`, `Conc Area` | `276` | `1,961` | `495` (`426+69`) | `90.0%` | `30/30` | `6/9` (`+0`) |
| Act 2 | `Lv28` / `35p` (`4/35`) | `2` (`Herald of the Dreamer`) | `Lv8` (`Mag Area I`, `Cold Att`, `Rapid I`) | `Cold Att`, `Conc Area`, `Ele Arm II` | `1,072` | `5,045` | `809` (`678+131`) | `96.0%` | `30/30` | `6/9` (`+1`) |
| Act 3 | `Lv44` / `55p` (`9/55`) | `4` (`+Waking Dream`) | `Lv11` (`Mag Area II`, `Cold Att`, `Chaos Att`) | `Conc Area`, `Cold Att`, `Chaos Att` | `3,464` | `14,958` | `1,218` (`968+250`) | `96.2%` | `60/60` | `7/9` (`+2`) |
| Act 4 | `Lv54` / `69p` (`17/69`) | `4` + **`Withering Disintegration`** | `Lv13` (`Mag Area II`, `Chaos Att`, `Cold Att`, `Rapid II`) | `Conc Area`, `Overabund II`, `Chaos Att`, `Rapid II` | `6,661` | `32,999` | `1,566` (`1,179+387`) | `95.9%` | `60/60` | `7/9` (`+2`) |
| Act 5 | `Lv60` / `79p` (`21/79`) | `4` + `Withering Disintegration` | `Lv14` (`Mag Area II`, `CC II`, `Chaos Att`, `Heft`) | `Conc Area`, `Overabund II`, `Heft`, `Chaos Att` | `9,581` | `47,176` | `2,023` (`1,388+635`) | `92.5%` | `90/100` | `7/9` (`+2`) |
| Act 6 | `Lv65` / `88p` (`22/88`) | `6` (`+Lucid Dreaming`) | `Lv15` (`Mag Area II`, `Exec II`, `Chaos Att`, `Rapid II`) | `Conc Area`, `Chaos Att`, `Overabund II`, `Heft` | `12,444` | `73,739` | `2,421` (`1,520+901`) | `94.5%` | `90/100` | `7/9` (`+2`) |

### Endgame Stages (`Early` → `Chase`, 10/10 Coherent `Acolyte of Chayula`, PoE2 1.0.1 + Unified 3-Axis)
| Stage | Ascendancy | Lv / Pts (Attr / Leaves) | Clear Skill / Swings | Clear DPS (Ref %) | Exp Clear DPS (Ref %) | Sustained Boss DPS (Ref %) | Static Pool (`L+ES`) | Live PoB2 EHP | Spirit / Socketed Slots | Clear Min Mana | Fun / Criteria | Budget Status |
|---|---|---|---|---:|---:|---:|---:|---|---|---:|---|---|
| **Early** | `Acolyte of Chayula` | `Lv75` / `98p` (`23/98`, `0`) | 3-sup `Blade of Night` / `18.0` | `112,220` | `202,886` | **`1,395,954`** (`2.61s` 5M) | `5,874` (`2,115+3,759`) | `17,490` *(est)* | `100/100` / `7/9` *(+2 free)* | `94.1%` | — | `4.26D <= 5D` *(prov)* |
| **Mid** | `Acolyte of Chayula` | `Lv85` / `108p` (`26/108`, `0`) | 3-link `Blade of Night` + 4-link `Archon` / `11.43` | `172,825` | `431,241` | **`5,545,253`** (`1.91s` 5M / `3.37s` 22M) | `6,207` (`2,291+3,916`) | `18,682` *(est)* | `100/100` / `7/9` *(+2 free)* | `63.1%` | — | **`5.99D <= 6.0D`** *(prov)* |
| **Late** | **`CI Acolyte of Chayula`** | `Lv95` / `118p` (`26/118`, `0`) | 5-sup **`Whirling Blades`** / **`1.55`** | **`927,668`** (`75.6%`) | **`1,881,975`** (`84.4%`) | **`20,156,953`** (`78.1%`; `28.62M` Ecl) | **`7,062`** CI ES (`1+7,061`) | **`31,645.80`** *(live)* | **`140/144`** / **`9/9`** *(+3 free)* | `93.5%` | **`140.81` (`5/7`)** | **`24.58D <= 25D`** *(prov)* |
| **Chase** | **`CI Acolyte of Chayula`** | `Lv98` / `121p` (**`21/121`**, `0`) | 5-sup **`Whirling Blades`** / **`1.00`** | **`1,662,216`** (`98.2%`) | **`2,866,926`** (`93.9%`) | **`34,383,872`** (`76.6%`; `50.07M` Ecl) | **`7,370`** CI ES (`1+7,369`) | **`35,573.60`** *(live)* | **`111/145`** / **`8/9`** *(+3 free Asc + WS2)* | `93.1%` | **`198.48` (`7/7`)** | `224.92D` jewels (`409.20D` ver.) |

- **Ascendancy, Anoint, Gear-Attribute Suffix, Spirit & Skill Loadouts (`Blazing Critical` active on `Shroud Lv1` across all 4 Endgame stages; `Whispers of the Damned` omitted):**
  - **Early (`Acolyte of Chayula`):** `Archon of Chayula + Chayula's Gift + Lucid Dreaming + Waking Dream` + `Withering Disintegration` · Anoint: **`Honed Blade`** (`Amber Amulet`, `helm_crit`) · Dual `Hexed Blades` (`triple_ele`) · `100/100` Sp (`Grim Bargain` + `Clarity II`, `Attrition`; `Into the Breach` & `Archon of Chayula` free) · `Blade of Night` + `Shadow Assault` + `Despair` · Regular Mana Flask (`94.1%` clear min mana, `0` OOM) · `29.0%` MS.
  - **Mid (`Acolyte of Chayula`):** `Archon of Chayula + Chayula's Gift + Lucid Dreaming + Waking Dream` + `Withering Disintegration` · Anoint: **`Honed Blade`** (`Stellar Amulet`, `helm_ruin`) · Dual `Hexed Blades` (`triple_ele`) · `100/100` Sp (`Grim Bargain` + `Clarity I`, `Attrition`; `Into the Breach` & `Archon of Chayula` free) · 3-link `Blade of Night` + 4-link `Archon of Chayula` + `Shadow Assault` + `Despair` · Regular Mana Flask (`63.1%` clear min mana, `0` OOM) · `37.7%` MS.
  - **Late (`CI Acolyte of Chayula`, `25D` cap):** `Archon of Chayula + Herald of the Dreamer + Lucid Dreaming + Waking Dream` + **`Chaos Inoculation`** + **`Withering Disintegration`** · Anoint: **`Beastial Skin`** (`Lapis Amulet`, `helm_crit+int_ring`) · `Ornate Knife` (MH) + `Spectral Kris` (OH) (`triple_ele`) + **`Original Sin`** + **`Coward's Legacy`** + **`Lavianga's Spirits`** · **`140/144` Sp** (`Grim Bargain` + `Clarity I` + `Precision I`, **`Withering Presence`**, **`Mana Remnants`** [`Remnant Potency`, `Abundant Remnants II`, `Harmonic Remnants II`]; **`Herald of Chayula`**, **`Archon of Chayula`**, **`Into the Breach`** free) · **`Whirling Blades`** (`1.55` swings/pack, `64.1%` Eclipse uptime, `0.97s` 5M / `1.90s` 22M Uber TTK) · **`Blade Vortex`** · `Shroud Lv1` (`Conceal`, `Blazing Critical`, `Rapid Attacks II`, `Cooldown Recovery II`) · `Shadow Assault` · `44.0%` MS.
  - **Chase (`CI Acolyte of Chayula`):** `Archon of Chayula + Herald of the Dreamer + Lucid Dreaming + Waking Dream` + **`Chaos Inoculation`** + **`Withering Disintegration`** · Anoint: **`Spiral into Insanity`** (`Lapis Amulet`, `int_body`) · Dual `Hexed Blades` (`triple_ele`) + **WS2 `Belmund's Bane` (`Batwing Brume`: `Cooldown Recovery II`, `Magnified Area II`)** + **`Original Sin`** + **`Mageblood`** + **`Lavianga's Spirits`** + `Heart of the Well` + `Prism of Belief` + `Time-Lost` / Rare Sapphires · **`111/145` Sp** (`Grim Bargain` + `Dialla's Desire` + `Clarity II` + `Precision I`, **`Mana Remnants`**; **`Herald of Chayula`** [`Magnified Area II` +96% explosion area], **`Archon of Chayula`**, **`Into the Breach`** free) · **`Whirling Blades`** (**`1.00` swings/pack** clear & `63.5%` Eclipse uptime, `0.87s` 5M / **`1.47s`** 22M Uber TTK) · **`Blade Vortex`** (`Excision`) · `Shroud Lv1` (`Conceal`, `Blazing Critical`, **`Volatile Shades`**, `Rapid Attacks II`, `Cooldown Recovery II`) · `Shadow Assault` (`Overabundance II`, `Close Combat II`, `Concentrated Area`, `Rapid Attacks II`, `Execute II`) · **`82.4%`** sustained map MS · Charms: `Thawing` + `Stone` + `Grounding`.

---

## 2. Equal-Footing Monk Ascendancy Comparison (`Acolyte of Chayula` vs. `Invoker` vs. `Martial Artist`)

Audited directly from `data/results/invoker_results.json` (`search_evidence.<tier>.fun_comfort_runner_ups.best_per_ascendancy` and `damage_optimum_ref`):

| Tier & Unified 3-Axis Refs | Ascendancy (Best Fun-Comfort Finalist) | Boss DPS | Clear DPS | Static Pool | Sim / Live PoB2 EHP | Map MS | Criteria | Fun Score | Verdict |
|---|---|---:|---:|---:|---:|---:|---|---|---|
| **Late (`<= 25D`)**<br>Boss ref: **`25.80M`** · Clear ref: **`1.23M`**<br>Exp Clear ref: **`2.23M`** | **`CI Acolyte of Chayula` (Shipped Winner)** (`Whirling Blades`, `Original Sin`, `Coward's Legacy`) | **`20,156,953`** (`78.1%`) | **`927,668`** (`75.6%`) | **`7,062`** CI ES | `31,654.8` / **`31,645.80`** | `44.0%` | **`5/7`** | **`140.81`** | **Shipped Winner** (`84.4%` Exp Clear, passes all 3 axes!) |
| | **Invoker** (`Whirling Blades`) | `8,420,858` (`32.6%`) | `429,306` (`35.0%`) | `6,832` | `26,539.8` | `44.0%` | `5/7` | `122.39` | Fails `75%` boss & clear floors vs. CI Acolyte |
| | **Martial Artist** (`Whirling Blades`) | `5,108,744` (`19.8%`) | `267,653` (`21.8%`) | `6,841` | `34,468.9` | `53.2%` | `4/7` | `112.78` | Fails `75%` damage floors & `5/7` fun gate |
| **Chase**<br>Boss ref: **`44.87M`** · Clear ref: **`1.69M`**<br>Exp Clear ref: **`3.05M`** | **`CI Acolyte of Chayula` (Shipped Winner)** (`Whirling Blades`, `Original Sin`, WS2 `Belmund's Bane`) | **`34,383,872`** (`76.6%`) | **`1,662,216`** (`98.2%`) | **`7,370`** CI ES | `36,004.4` / **`35,573.60`** | `82.4%` | **`7/7`** | **`198.48`** | **Shipped Winner** (`93.9%` Exp Clear, crushes all rivals!) |
| | **Invoker** (`Whirling Blades`) | `18,589,394` (`41.4%`) | `594,388` (`35.1%`) | `7,370` | `35,293.1` | `82.4%` | `6/7` | `164.32` | Fails `75%` boss & clear floors vs. CI Acolyte |
| | **Martial Artist** (`Whirling Blades`) | `14,529,025` (`32.4%`) | `560,685` (`33.1%`) | `7,420` | `36,069.7` | `96.7%` | `6/7` | `167.83` | Fails `75%` boss & clear floors vs. CI Acolyte |

---

## 3. Shade Ambushing, Exact Global Tree & Public-Build Tech Integration

Audited directly in `data/results/invoker_results.json` with bit-exact `0.0` Python vs. C++17 parity (`tests/test_invoker_combat_accel.py`, `tests/test_exact_tree_solver.py`):

1. **Exact Global Passive-Tree DP Solver & Decoupled Gear Attributes (`core/exact_tree_solver.py`, `core/gear_attributes.py`):**
   - Optimizing over all `4,341` reachable PoE2 1.0.1 passive nodes paired with decoupled gear-attribute suffix profiles (`helm_crit` Early, `helm_ruin` Mid, `helm_crit+int_ring` Late, `int_body` Chase) kept attribute travel lean (`23/98` Early, `26/108` Mid, `26/118` Late, **`21/121` Chase**), enforced **`0` dead leaves**, **`0` attr leaves**, and **`0` shorter open Attribute bridges** across all 10 stages, and unlocked CI + `Withering Disintegration` + Chaos/Decay/Remnant clusters naturally.
2. **Shade Ambushing Mechanic (`Keywords.txt:7322-7422,7820-7826`) & `Original Sin` Chaos Conversion:**
   - Shade attacks count as Ambushing Attacks when ambushing (inheriting Ambush modifiers, Lunaris 100% Phys→Cold conversion, Lucky Ambush, and exact expended Darkness while Empowerment stays player-only), paired with `Original Sin` converting all elemental damage to Chaos across both `Shadow Assault` and `Whirling Blades` — bypassing high `75%` Ele Res Expedition waves (`1.88M` Late / `2.87M` Chase Expedition Clear!).
3. **Public-Build Tech (`Mana Remnants`, `Blazing Critical`, `Volatile Shades`, `Whirling Blades`, Paid `Blade Vortex + Excision`, WS2 `Belmund's Bane`):**
   - **`Mana Remnants`** (`30` Spirit, `Remnant Potency + Abundant Remnants II + Harmonic Remnants II`): active on **Late and Chase** alongside `Lavianga's Spirits` (audited at median `75%` reduced roll), sustaining `93.5%` Late / `93.1%` Chase clear min mana (`0` OOM).
   - **`Blazing Critical`** (`0%` cost mult, `5.0s` `+15%` Gain as Extra Fire on crit, converted to Chaos by `Original Sin`): active on `Shroud Lv1` across all 4 Endgame stages.
   - **`Volatile Shades`** (`120%` mana mult) + **WS2 `Belmund's Bane` (`Batwing Brume`)**: active on Chase (`1.00` swings/pack clear, `0` OOM across all 3 Shroud reset modes and Lv68/75 fast packs).
   - **Paid `Blade Vortex + Excision`:** earns its slot honestly on Late & Chase CI Acolyte by paying full cast time & Mana while extracting 2 Impales/blade under `Original Sin` Chaos scaling.

---

## 4. Honest Caution Points for Players

- **Keep `Shroud` at `Lv1` Across All 10 Stages:** Leveling `Shroud` past `Lv1` spikes Mana cost on fast Lv68–75 packs without increasing stealth damage (`+gem levels` on gear already scale it cleanly).
- **Zero Mid-Pack Ascendancy Respecs (`Acolyte of Chayula` All 10 Stages):** Buy your Late CI gear (`Original Sin`, `Coward's Legacy`, high-ES CI base items, `Lavianga's Spirits`, & jewels) before switching to `Chaos Inoculation` (~`33` passive pts respec), and buy **`Mageblood` + `Belmund's Bane` + Chase jewels** before transitioning to Chase (~`45` passive pts respec).
- **Explicit Boss & Rare-Mob Cadence (No `Whispers`):** Map with `Shroud → Blade of Night` (Acts 1–Mid) or `Shroud → Whirling Blades` (Late–Chase), and finish tanky rares with `Shadow Assault`. On bosses, open with `Batwing Brume` on Set II (Chase), hold `Shroud` once Glory reaches **`75G`**, weave `Whirling Blades` to build Glory fast, pop **`Eclipse` at `100G` and `>= 15` Darkness**, and hold `Shadow Assault`.
- **Late Provisional Budget Ceiling (`24.58D <= 25D`):** Late's ledger is **`8.21D` exchange-verified** + **`4.95D` modeled jewels** = `13.16D` known + **`11.42D` unverified per-slot shopping ceilings** across 13 rare/unpriced slots (`24.58D` provisional total). Mid's ledger is `2.43D` verified + `1.05D` modeled + `2.51D` ceilings (`13` slots) = **`5.99D` (`5.989D <= 6.0D`)**.
- **Live `poe.ninja` Link vs. Offline Artifacts:** Local `pob2/invoker.xml`, `pob2/invoker.pob2.txt`, `stages/*.build`, and `pob2/pob_links.json` (`https://poe.ninja/poe2/pob/31fc0`) all reflect `main @ 2147308`; future offline rebuilds (`--no-upload`) will not refresh `pob_links.json` until republished (`sebbuild build invoker`).
