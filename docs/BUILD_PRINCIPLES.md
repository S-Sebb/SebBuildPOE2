# Path of Exile 2 Build Design Principles

SebBuildPOE2 `v0.1.0` · Path of Exile 2 `1.0`

**Choose the strongest build a player can consistently use.** First check the requested archetype, stage legality (including PoE2 1.0's hard base 9 Skill Gem Slot cap, 90/90 GGPK Lineage `Limit: 1`, and per-skill `gemFamily` exclusion), budget, sustain, and survival. Among qualifying builds, apply the two-phase fun & comfort contract (`>= 75%` of damage-first boss and clear refs separately, `>= 5 / 7` fun criteria) to balance sustained boss damage, pack coverage, movement, and real gameplay feel.

## 1. Preserve the Playstyle

| Build | Core Gameplay Identity | What to Verify |
| --- | --- | --- |
| [Invoker Dagger](../builds/invoker_dagger_en/PRINCIPLES.md) | Coherent Invoker (`Monk2`) daggers across all 10 stages: monotonic `Shroud Lv1`, `<= 8` endgame skill gem slots (`0` Unset Rings), wide `Blade of Night` + `Grasp of Darkness` clearing (`Mana Remnants` + `Blazing Critical`), and streamlined `Shadow Assault` + `Eclipse` bossing (`Whispers of the Damned` omitted: `3` boss buttons Early/Late, `4` Mid/Chase). | Show 60-pack steady-state & Lv68/75 fast-pack `0`-OOM sustain (`>= 50%` clear min mana across all 3 pack layouts and all 3 Shroud reset modes), canonical `swings_per_pack`, and `Shroud <75G → Eclipse(100G,15D) → Shadow Assault` boss cadence. |
| [Master at Arms Sword](../builds/maa_sword_zh_tw/PRINCIPLES.md) | Coherent Master at Arms (`Duelist1`) 2H sword across all 10 stages: `Perforate` → stun-safe `Worldcutter` bossing; `Cyclone` (Acts 3–Mid) → Dash-first teleporting `Eviscerate` (`Rending Dash` restored on Late, `1` `Unset Ring` `潛能之戒` Late & Chase) with rare/boss-only WS3 Dual Greentusk `Engage` and deterministic Set II-only `Cyclone` binding. | Verify `eng_casts == 0` on ordinary trash packs (`3` on `tough_rare`), Set II-only `Cyclone` Combo protection (`Keywords.txt:2594`), `Worldcutter` channel timing/Light Stun safety, `Cyclone` weighted combat MS, and `0` travel flips across all 9 transitions. |

Use legal leveling substitutes until required skills and ascendancy nodes unlock. Keep one coherent ascendancy across Acts 2–Chase rather than forcing mid-pack Trial redos unless a build brief explicitly asks for an ascendancy swap.

- **Keep mapping simple.** Report repeated clearing inputs, boss opener, and recurring boss inputs separately. Distinguish automatic triggers and persistent Spirit reservations from manual presses.
- **Count coverage once & measure movement in combat.** Evaluate pack clear over realistic multi-geometry 60-pack steady-state timelines (Standard / Spread / Wide-Scattered) or chronological multi-scenario replays rather than tight single-point dummies. For channel-while-moving skills like `Cyclone`, weight sustained map movement speed (`0.70 * spin_ms + 0.30 * walk_ms`) instead of crediting boot walking speed alone.

## 2. Caution Points & Playability Principles

1. **Do not force `Blink`:** Never sacrifice `60` Spirit and PoE2's **0-CD Dodge Roll** for a slow or short-distance `Blink` when the build already has fast travel or teleporting skills (`Shadow Assault` / `Blade of Night` / `Batwing Brume`, `Rending Dash`, `Eviscerate`). Only stack `Blink` alongside another travel skill when `Blink` is genuinely snappy (`<= 1.80s` CD). Both shipped builds run `use_blink=False`.
2. **Dash-first ordinary mapping & rare/boss-only WS3 swaps:** Keep ordinary trash-pack mapping snappy and weapon-swap-free (`Rending Dash → Eviscerate`, `eng_casts == 0` on ordinary packs). Reserve close-range weapon-swap `Engage` (WS3 Dual Greentusk for `4.0s` / `3.75s` usable Parried + 3 Frenzy) strictly for tough rares and bosses.
3. **Protect boss Combo with Set II-only `Cyclone`:** On `Eviscerate` endgame bars that pair WS3 `Engage` with `Cyclone → Worldcutter` bossing, bind `Cyclone` deterministically to **Set II only** (`set1="false" set2="true"`) so transitioning out of WS3 into `Cyclone` lands on Set II and never wipes Combo (`Keywords.txt:2594`) before `Worldcutter`.
4. **Protect clear AoE, boss channel safety & minimize `Efficiency II`:** Never socket `Concentrated Area` on your primary clearing skill (`Blade of Night`, `Cyclone`, `Eviscerate`). On channeled boss finishers (`Worldcutter`), pay honest moving-boss AoE coverage and `Light Stun` interrupt costs in the simulator. Keep `Shroud` monotonically at `Lv1` and use `Mana Remnants` so `Efficiency II` is minimized (only where genuinely needed for the `>= 50%` clear min mana floor, e.g., Mid `BoN`, with `0` Efficiency supports on Late Invoker).
5. **Gate flashy/meta trigger credit on real measured impact:** Meta triggers (`CoC`/`CoEA Comet`, `Volatile Shades`, etc.) earn **zero** visual, trigger, or fun credit unless they pass strict measured impact thresholds (`>= 5%` boss DPS share OR `>= 4` clear procs with `>= 5%` clear share for Comet; `>= 4` procs across standard+spread and `>= 8%` clear share for Volatile Shades)—zero unscaled spell gimmicks.
6. **Verify gameplay feel across all 10 stages (per build pack):** Eliminate dead campaign skills and pointless detours (no Act 4 Invoker `Eclipse` detour, no Act 5→6 Ghost Dance whipsaw, Act 1 MAA `Rending Dash` Lv14 mobility, Acts 5–6 MAA `Cyclone` `[Mobility, Momentum, Rage III, Pin]`), enforce `0` travel-attribute flips (`0` across all 9 MAA transitions; `0` `Act 1 → Mid` on Invoker), and bind item-granted skills cleanly in PoB2 XML (`0` headless PoB2 warnings across all 10 stages).

## 3. Qualify Survival and Sustain

Run [`assert_pob_ehp(xml_text)`](../src/sebbuild_poe2/core/pob_ehp.py) on the final 10-stage XML using headless PoB2 **`v0.26.0`**, default **Average** luck (`EHPUnluckyWorstOf=1`), and **Pinnacle** boss settings (`resistancePenalty=-60`, native quest inputs only; both WS2 boss and WS1 clear gated on dual-set MAA).

| Stage | Required Live Unrounded `TotalEHP` |
| --- | --- |
| Early and Mid | No additional numerical floor; keep tier pool/max-hit safeguards. |
| Late (Stage 9) | At least `12,000` (inclusive) |
| Chase (Stage 10) | Strictly above `15,000` (exactly `15,000` fails) |

- **Check landed hits & flasks accurately:** Report static Physical, Elemental, and Chaos Max Hits at `0%` avoidance and `0` temporary buffers (`Guard`, `Overflow`, `Wind Dancer`). Export verbatim PoE2 1.0 GGPK flask lines (`Seething Ultimate Life Flask`: `50% reduced Amount Recovered`, `Instant Recovery`, 20Q). Check resource troughs after skill costs and drains (including `Blood Price` Blood Magic + `Berserk` life drain).
- **Simulate the complete steady-state rotation:** Track Mana/Life, Rage (including `0.50s` ICD and WS3 clamping), Glory (including `Keywords.txt:4444` active-instance lockouts), Frenzy, leech limits (`40K` cap, single active instance, Lv82 Pinnacle leech resistance), and finite flask charges causally across **60-pack steady-state** and **Lv68/75 fast-pack** mapping (`>= 50%` Invoker clear min mana floor across all 3 layouts and all 3 Shroud reset modes) and sustained boss fights. Reject OOM casts and self-kills.
- **Earn conditional damage:** Every ailment, Freeze, Combo, Rage, Parried, Armour Break, or overkill bonus must be generated causally in the timeline; zero credit for untracked conditionals.

## 4. Plan All Ten Stages & Enforce Skill Gem / Lineage Legality

Optimize every act with legal gear, skill bars, quest rewards, passives, and flasks, then recheck each stage on the exact exported choices via [`core/progression.py`](../src/sebbuild_poe2/core/progression.py), [`core/gem_meta.py`](../src/sebbuild_poe2/core/gem_meta.py), [`core/support_families.py`](../src/sebbuild_poe2/core/support_families.py), and [`core/validators.py`](../src/sebbuild_poe2/core/validators.py).

| Transition | Respec Allowance |
| --- | --- |
| `Act 1 → Act 6` | Strictly `0` at every step (`0` removals, `0` travel flips) |
| `Act 6 → Early` and `Early → Mid` | At most `10` total respec points (`removals + travel flips`) |
| `Mid → Late` and `Late → Chase` | No project cap |

- **Hard Base 9 Skill Gem Slots Budget (`BASE_SKILL_GEM_SLOTS = 9`):** Every character starts with `9` Skill Gem slots (`CalcSetup.lua:1026`, `CalcPerform.lua:3946`, `Classes/SkillsTab.lua:1899-1941`). Ascendancy- and item/weapon-granted skills are free (bound via `source="Item:..."` in PoB2 XML), Meta-socketed child gems (such as a Curse inside `Blasphemy`) share 1 slot with their host, each equipped `Unset Ring` grants `+1` (`Data/Bases/ring.lua:97`), and Gemling Legionnaire `Augmented Flesh` grants `+2` (`TreeData/1_0/tree.lua:58488`).
- **90/90 GGPK Lineage `Limit: 1` & Per-Skill `gemFamily` Exclusion:** Every Lineage support in PoE2 1.0 (`90/90` `is_lineage=True` in `core/gem_meta.py`) is limited to `1` copy per distinct Lineage name across the entire character (`Keywords.txt:1924`), and no skill host may socket two supports sharing a GGPK `gemFamily`.
- **Full tree & gear legality:** Apply class `overridePairs` from [`tree-1.0.0.json`](../data/reference/tree-1.0.0.json) before routing. Check connectivity on every active weapon set, jewel-enabled disconnected node costs, zero self-equipping attribute chains, global support attribute caps, resistance penalties, and host-grouped Spirit reservations.

## 5. Price the Gear a Player Will Equip

Published Mid and Late builds target **`6 Div`** and **`25 Div`** respectively for the **entire loadout** (both weapon sets, armour, jewellery, jewels, augments, verified 3-Liquid-Emotion amulet anoints from `economy_snapshot_2026_12_18.json` × `tree-1.0.0.json`, gems, quality, sockets, flasks, charms, and Lineage supports). Always separate **exchange-verified prices**, **modeled jewel estimates**, and **unverified per-slot rare ceilings**, and flag provisional totals honestly.

| Tier | Target Budget | Gear, Gem & Jewel Guidance |
| --- | --- | --- |
| Early (`Lv75`) | Self-found / `<= 5 Div` | Mostly T3/T4 rolls; `Lv17` gems, `0` Lineage supports, `<= 2`-mod rare jewels |
| Mid (`Lv85`) | `<= 6 Div` total | Mostly T2/T3 rolls; `Lv19` gems, `0` Lineage supports, `<= 3`-mod rare jewels |
| Late (`Lv95`) | `<= 25 Div` total | Realistic T2/T3 rolls; `Lv20` base gems, affordable Lineage supports, `<= 3`-mod rares |
| Chase (`Lv98`) | `500+ Div` | Selective high-tier rolls, `Lv21` corrupted gems, premium supports, chase uniques/jewels |

Use identical literal items for simulation and export, enforcing [`core/roll_policy.py`](../src/sebbuild_poe2/core/roll_policy.py), [`core/jewel_engine.py`](../src/sebbuild_poe2/core/jewel_engine.py), and [`core/special_variants.py`](../src/sebbuild_poe2/core/special_variants.py). Act 1 uses `0` jewels; Acts 2–6 allow 1-desired-mod rare jewels on allocated sockets.

## 6. Search, Verify & Export (Including In-Game `.build` Guide Standard)

1. **Challenge the winner honestly:** Screen cheap legality/budget failures first, deduplicate equivalent loadouts, and evaluate finalists under the full discrete-event rotation and two-phase [`core/fun_comfort.py`](../src/sebbuild_poe2/core/fun_comfort.py) contract. Report standard boss, high-resistance Expedition boss, and pack clear separately using [ASSUMPTIONS.md](ASSUMPTIONS.md).
2. **Verify mechanics from Priority-1 datamines:** Consult [DATAMINE_INDEX.md](DATAMINE_INDEX.md), local PoE2DB stat blocks + `1.0.0+` version histories, and GGPK tables before official patch notes or PoB2 calculation scripts.
3. **In-Game `.build` Guide & PoB `<Notes>` Standard:**
   - **Compact top-left `.build` description:** Strictly **`<= 6` short visual lines** (`<= 48–50` Latin cols for English, `<= 45` Latin cols for `zh-TW` counting CJK/full-width = 2; enforced in `tests/test_builds_integrity.py`) so nothing wraps awkwardly or clips inside PoE2's BuildPlanner overlay.
   - **Smart UI-aligned color coding:** **Red = Weapon Set I**, **Green = Weapon Set II**, **Gold = Quest / Spirit / Setup**, **Orange = Boss / Warning** (with Blue/Cyan reserved for Clear in English or Glory/Tips in `zh-TW`), using only valid PoE2 `<rgb(...)>{...}` / `<orange>{...}` markup and zero stray HTML closing tags.
   - **Zero clutter or simulator jargon:** Never dump redundant full-skill lists or internal simulator terms (`median 75%`, `0-OOM`, `earned Grasp`, `unmodeled`) into player-facing `.build` descriptions or tooltips; pair each pack with clean per-stage PoB2 `<Notes>`.
4. **Verify exports before sharing:**
   - **PoB2 XML:** Load all 10 stages in PoB2 `v0.26.0`, verify trees, gear, `<= 9` (+ Unset Ring) Skill Gem Slots, `0` headless PoB2 warnings (item-granted skills bound cleanly), quest choices, travel attributes, weapon sets, jewel bindings, clean `<Notes>`, and live `TotalEHP`.
   - **Solved Exile `.build`:** Validate all 10 files against [`poe2-build.schema.json`](../data/reference/poe2-build.schema.json) with official localized names, legal support links, and compliant `<= 6`-line in-game guides.
   - **Offline reproduction vs. publishing:** Confirm `sebbuild build all --no-upload` reproduces local `.xml`, `.pob2.txt`, and `.build` artifacts deterministically; run an explicit publish (`sebbuild build <target>`) whenever `pob2/pob_links.json` needs fresh `poe.ninja` URLs.
