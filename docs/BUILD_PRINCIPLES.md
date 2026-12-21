# Path of Exile 2 Build Design Principles

SebBuildPOE2 `v0.1.0` · Path of Exile 2 `1.0`

**Choose the strongest build a player can consistently use.** First check the requested archetype, stage legality, budget, sustain, and survival. Among qualifying builds, apply the two-phase fun & comfort contract (`>= 75%` of damage-first boss and clear refs separately, `>= 5 / 7` fun criteria) to balance sustained boss damage, pack coverage, movement, and real gameplay feel.

## 1. Preserve the Playstyle

| Build | Core Gameplay Identity | What to Verify |
| --- | --- | --- |
| [Invoker Dagger](../builds/invoker_dagger_en/PRINCIPLES.md) | Coherent Invoker (`Monk2`) daggers across all 10 stages: wide `Blade of Night` + `Grasp of Darkness` clearing and `Shadow Assault` + `Eclipse` bossing with real `Shroud` stealth. | Show `Shroud → Blade of Night` clear geometry across 3 pack layouts and `Whispers → Eclipse → Shadow Assault` boss cadence. |
| [Master at Arms Sword](../builds/maa_sword_zh_tw/PRINCIPLES.md) | Coherent Master at Arms (`Duelist1`) 2H sword across all 10 stages: `Perforate` → stun-safe `Worldcutter` bossing; `Cyclone` (Acts 3–Mid) → teleporting `Eviscerate` (`12.0m` modeled clear-zone cap, WS1 `Ruin` Melee Splash, Late & Chase) clearing. | Verify `Worldcutter` channel timing/Light Stun safety, `Cyclone` weighted combat MS, and `Eviscerate` Frenzy/Rage sustain without weapon-swap clutter. |

Use legal leveling substitutes until required skills and ascendancy nodes unlock. Keep one coherent ascendancy across Acts 2–Chase rather than forcing mid-pack Trial redos unless a build brief explicitly asks for an ascendancy swap.

- **Keep mapping simple.** Report repeated clearing inputs, boss opener, and recurring boss inputs separately. Distinguish automatic triggers and persistent Spirit reservations from manual presses.
- **Count coverage once & measure movement in combat.** Evaluate pack clear over realistic multi-geometry packs (Standard / Spread / Wide-Scattered) rather than tight single-point dummies. For channel-while-moving skills like `Cyclone`, weight sustained map movement speed (`0.70 * spin_ms + 0.30 * walk_ms`) instead of crediting boot walking speed alone.

## 2. Caution Points & Playability Principles

1. **Do not force `Blink`:** Never sacrifice `60` Spirit and PoE2's **0-CD Dodge Roll** for a slow or short-distance `Blink` when the build already has fast travel or teleporting skills (`Shadow Assault` / `Blade of Night`, `Rending Dash`, `Eviscerate`). Only stack `Blink` alongside another travel skill when `Blink` is genuinely snappy (`<= 1.80s` CD).
2. **Keep Frenzy and resource generation fast and comfortable:** Avoid frequent close-range weapon-swap loops during ordinary map clearing. When pack Frenzy generation relies on killing/culling (`Rending Dash`), pair it with a zero-swap, non-kill backup (`Blood Rage` usable while moving + `Bait and Switch`) for high-DR or heavily delirious maps.
3. **Protect primary clear AoE and boss channel safety:** Never socket `Concentrated Area` on your primary clearing skill (`Blade of Night`, `Cyclone`, `Eviscerate`). On long channeled boss finishers (`Worldcutter` ~`1.86–2.02s`), verify moving-boss AoE coverage and `Light Stun` interrupt probability rather than chasing paper DPS with `Concentrated Area` or fragile Stun Threshold.
4. **Gate flashy/meta trigger credit on real measured impact:** Meta triggers (`CoC`/`CoEA Comet`, `Volatile Shades`, etc.) earn **zero** visual, trigger, or fun credit unless they pass strict measured impact thresholds (`>= 5%` boss DPS share OR `>= 4` clear procs with `>= 5%` clear share for Comet; `>= 4` procs across standard+spread and `>= 8%` clear share for Volatile Shades)—zero unscaled spell gimmicks.
5. **Verify gameplay feel across all 10 stages (per build pack):** Never ship 2-link clear downgrades, mid-pack ascendancy Trial redos, or needless travel-attribute flips (`0` flips across all 9 MAA transitions; `0` flips `Act 1 → Mid` on Invoker).

## 3. Qualify Survival and Sustain

Run [`assert_pob_ehp(xml_text)`](../src/sebbuild_poe2/core/pob_ehp.py) on the final 10-stage XML using headless PoB2 **`v0.26.0`**, default **Average** luck (`EHPUnluckyWorstOf=1`), and **Pinnacle** boss settings (`resistancePenalty=-60`, native quest inputs only).

| Stage | Required Live Unrounded `TotalEHP` |
| --- | --- |
| Early and Mid | No additional numerical floor; keep tier pool/max-hit safeguards. |
| Late (Stage 9) | At least `12,000` (inclusive) |
| Chase (Stage 10) | Strictly above `15,000` (exactly `15,000` fails) |

- **Check landed hits separately:** Report static Physical, Elemental, and Chaos Max Hits at `0%` avoidance and `0` temporary buffers (`Guard`, `Overflow`, `Wind Dancer`). Check resource troughs after skill costs and drains.
- **Simulate the complete rotation:** Track Mana/Life, Rage, Glory, Frenzy, leech limits (`40K` cap, single active instance, Lv82 Pinnacle leech resistance), and finite flask charges causally across consecutive packs and sustained boss fights. Reject OOM casts and self-kills.
- **Earn conditional damage:** Every ailment, Freeze, Combo, Rage, or overkill bonus must be generated causally in the timeline; zero credit for untracked conditionals.

## 4. Plan All Ten Stages

Optimize every act with legal gear, skill bars, quest rewards, passives, and flasks, then recheck each stage on the exact exported choices via [`core/progression.py`](../src/sebbuild_poe2/core/progression.py).

| Transition | Respec Allowance |
| --- | --- |
| `Act 1 → Act 6` | Strictly `0` at every step (`0` removals, `0` travel flips) |
| `Act 6 → Early` and `Early → Mid` | At most `10` total respec points (`removals + travel flips`) |
| `Mid → Late` and `Late → Chase` | No project cap |

Apply class `overridePairs` from [`tree-1.0.0.json`](../data/reference/tree-1.0.0.json) before routing. Check connectivity on every active weapon set, jewel-enabled disconnected node costs, zero self-equipping attribute chains, global support attribute caps, resistance penalties, and host-grouped Spirit reservations.

## 5. Price the Gear a Player Will Equip

Published Mid and Late builds target **`6 Div`** and **`25 Div`** respectively for the **entire loadout** (both weapon sets, armour, jewellery, jewels, augments, anoints, gems, quality, flasks, charms, and Lineage supports). Always separate **exchange-verified prices**, **modeled jewel estimates**, and **unverified per-slot rare ceilings**, and flag provisional totals honestly.

| Tier | Target Budget | Gear, Gem & Jewel Guidance |
| --- | --- | --- |
| Early (`Lv75`) | Self-found / `<= 5 Div` | Mostly T3/T4 rolls; `Lv17` gems, `0` Lineage supports, `<= 2`-mod rare jewels |
| Mid (`Lv85`) | `<= 6 Div` total | Mostly T2/T3 rolls; `Lv19` gems, `0` Lineage supports, `<= 3`-mod rare jewels |
| Late (`Lv95`) | `<= 25 Div` total | Realistic T2/T3 rolls; `Lv20` base gems, affordable Lineage supports, `<= 3`-mod rares |
| Chase (`Lv98`) | `500+ Div` | Selective high-tier rolls, `Lv21` corrupted gems, premium supports, chase uniques/jewels |

Use identical literal items for simulation and export, enforcing [`core/roll_policy.py`](../src/sebbuild_poe2/core/roll_policy.py), [`core/jewel_engine.py`](../src/sebbuild_poe2/core/jewel_engine.py), and [`core/special_variants.py`](../src/sebbuild_poe2/core/special_variants.py). Act 1 uses `0` jewels; Acts 2–6 allow 1-desired-mod rare jewels on allocated sockets.

## 6. Search, Verify & Export

1. **Challenge the winner honestly:** Screen cheap legality/budget failures first, deduplicate equivalent loadouts, and evaluate finalists under the full discrete-event rotation and two-phase [`core/fun_comfort.py`](../src/sebbuild_poe2/core/fun_comfort.py) contract. Report standard boss, high-resistance Expedition boss, and pack clear separately using [ASSUMPTIONS.md](ASSUMPTIONS.md).
2. **Verify mechanics from Priority-1 datamines:** Consult [DATAMINE_INDEX.md](DATAMINE_INDEX.md), local PoE2DB stat blocks + `1.0.0+` version histories, and GGPK tables before official patch notes or PoB2 calculation scripts.
3. **Verify exports before sharing:**
   - **PoB2 XML:** Load all 10 stages in PoB2 `v0.26.0`, verify trees, gear, skills, quest choices, travel attributes, weapon sets, jewel bindings, and live `TotalEHP`.
   - **Solved Exile `.build`:** Validate all 10 files against [`poe2-build.schema.json`](../data/reference/poe2-build.schema.json) with official localized names, legal support links, and concise play/progression notes.
   - **Offline reproduction vs. publishing:** Confirm `sebbuild build all --no-upload` reproduces local `.xml`, `.pob2.txt`, and `.build` artifacts deterministically; run an explicit publish (`sebbuild build <target>`) whenever `pob2/pob_links.json` needs fresh `poe.ninja` URLs.
