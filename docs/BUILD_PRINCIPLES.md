# Path of Exile 2 Build Design Principles

SebBuildPOE2 `v0.1.0` · Path of Exile 2 `1.0.1` · Audited against `main @ 2147308`

**Choose the strongest build a player can consistently use.** First check the requested archetype, stage legality (including PoE2 1.0+'s hard base 9 Skill Gem Slot cap, 90/90 GGPK Lineage `Limit: 1`, per-skill `gemFamily` exclusion, and all `15` regular `unlockConstraint` gated passive nodes), budget, sustain, and survival. Optimize every passive tree globally across all `4,341` reachable PoE2 1.0.1 nodes via [`core/exact_tree_solver.py`](../src/sebbuild_poe2/core/exact_tree_solver.py) (`O(N·B)` C++17 DP + smooth real-simulator log-Jacobian + cyclic union recombination + exhaustive nonlinear local polish — with legacy `prune_dead_passive_nodes` removed), optimize all 7 PoE2 1.0+ campaign rewards via [`core/campaign_choices.py`](../src/sebbuild_poe2/core/campaign_choices.py), and solve attribute requirements via [`core/gear_attributes.py`](../src/sebbuild_poe2/core/gear_attributes.py) before spending passive points on attribute travel. Among qualifying builds, apply the unified **3-axis** two-phase fun & comfort contract (`>= 75%` of stage optimum independently across **Bossing**, **Clearing**, and **Expedition Clearing**, plus `>= 5 / 7` fun criteria) to balance sustained boss damage, map clear, tough Expedition wave clear, movement, and real gameplay feel.

## Core Principle: The Optimizer Decides

Nobody picks skills, supports, passives, gear, mods, jewels, runes, or anoints for a build. Look at finished builds to find problems, fix the cause in the search, simulator, or data, and let the optimizer find the better build. Candidates come from the game data and are judged by what they do in the simulator. A name in search code may describe a game rule, but it may not decide what is tried, preferred, kept, or skipped. Only the limits below may name a choice, and they live in the build's settings.

## 0. Limits the Project Owner Confirmed (2027-01-02)

These are the only project limits on top of the game's own rules. Do not add another limit without asking the owner, and do not treat a rule elsewhere in the docs or code as the owner's decision when it is missing here.

| Limit | Decision |
| --- | --- |
| Main clear skill | Dagger: `Blade of Night` in Acts 1–6, then free except `Dagger Stab` and `Shadow Assault`. Sword: `Cyclone` from Act 2 to Mid, `Eviscerate` or `Infernal Step` in Late and Chase. Helper skills are always free. |
| Weapons | Dagger: two daggers in every stage, never a shield, focus, or empty off hand. Sword: free choice of one sword, two swords, or a sword with a shield. |
| Main boss skill | Sword: `Eviscerate` in Late and Chase. Otherwise free. |
| `Shadow Assault` for clear | Not as the main clear skill. Its area is long and narrow, so its reach looks better than the number of enemies it hits. |
| Respec | None in Acts 1–6. Free from Act 6 to Early and from Late to Chase. At most `10` points from Early to Mid and from Mid to Late. Changing the anoint counts as a respec. |
| Flasks | A life or mana flask may never have to be pressed. `Lavianga's Spirits` is fine, because it needs no press. |
| Budget | Whole build, with no extra cap per slot or for jewels: Acts 1–6 `0.5`, Early `5`, Mid `6`, Late `25` Divine, Chase `1` Mirror of Kalandra (`2,648` Divine in the market snapshot of 2026-12-28; owner, 2027-01-02). |
| Uniques, jewels, keystones | No label for the earliest stage. Budget, level, attributes and the effect on the build decide, also in the acts, where unique and Time-Lost jewels and corrupted items are allowed. |
| Quality | At most `20%` on every piece of equipment, Catalysts on rings and amulets included (owner, 2027-01-02). |
| Rolls | Uniques get middling rolls in earlier stages, some special jewel values are capped before Chase, sanctified items only at Chase, stronger Essences unlock by stage. |
| Rare items | Plain up to Mid: few mods, middling rolls, and weapons with only added damage and increased Physical Damage. Late: up to `5` mods, none top-tier. Chase: open, with up to `2` top-tier mods per item. |
| Lineage supports | From Early on, when the budget allows. Level `21` gems only at Chase. |
| Minimum EHP | Early `6,000`, Mid `9,000`, Late `15,000`, Chase `20,000`. |
| Largest Physical hit | Checked next to EHP, because EHP also counts avoided hits (owner, 2027-01-02). Both weapon sets survive at least `2,000` at Early, `2,500` at Mid, `4,500` at Late and `6,500` at Chase. No minimum in the acts. |
| Elemental resistance | No target up to Mid: resistance counts only through the EHP it gives. At Late and Chase every element reaches its `75%` cap. |
| Worst second | When costs, drains or damage to itself lower the pools for a moment, EHP stays at or above half of the stage minimum. The acts use a fixed value per act. |
| Chaos resistance | At least `30%` at Late and `50%` at Chase. No minimum with `Chaos Inoculation`. |
| Item rarity | At least `30%` at Late and `100%` at Chase. |
| Movement speed on boots | At least `10%` from Act 3 and `20%` from Late, aiming for `30%` from Late. |
| Comfort | At least `5` of the `7` checks at Late and Chase. |
| Balance | Boss, clear, and Expedition damage each reach at least `75%` of the best found for the stage. |
| Mana, Life, and other costs | No fixed reserve for any resource. Judge each build by how it works: a resource that only pays for skills must never run out or keep falling, and a resource that also absorbs hits (Life, Energy Shield, or Mana with `Mind Over Matter` and similar rules) counts towards EHP only with what is left during the fight. Killing yourself is never legal. A combination the simulator does not cover must be reported, never assumed fine. |
| `Concentrated Area` | Allowed everywhere. The smaller area has to count against it in the replay. |
| `Shroud` level | Free. It should still end at level 1, because levels mostly add Mana cost. Any other result points to a bug. |
| `Loreweave` | Never used. |
| `Ventor's Gamble` | Never used (owner, 2027-01-02). |
| `Unwavering Stance` | Never used, in either build, from the tree or from an item (owner, 2027-01-02). It halves the Movement Speed bonus from Sprinting. |
| Test maps | Clear and Expedition are scored against monsters of level `74` at Early, `79` at Mid, `80` at Late and `82` at Chase. |
| Expedition monsters | `4×` Life, `1.75×` Armour, `75%` Elemental and `50%` Chaos Resistance: an estimate kept on purpose as the harsh case. |
| Boss | `0%` Chaos Resistance, like PoB2's Pinnacle boss. |

## 1. Preserve the Playstyle & Evaluate Ascendancies on Equal Footing

| Build | Core Gameplay Identity | What to Verify |
| --- | --- | --- |
| [Monk Dagger](../builds/invoker_dagger_en/PRINCIPLES.md) ([poe.ninja `31fc0`](https://poe.ninja/poe2/pob/31fc0)) | **10/10 coherent `Acolyte of Chayula`** across all 10 stages (`0` mid-pack Ascendancy respecs): `Blade of Night` + `Shadow Assault` + `Withering Disintegration` (Act 4+) + `Archon of Chayula` through Mid; **`CI Acolyte of Chayula`** Late (`25D` cap: `Original Sin` + `Coward's Legacy` + `Whirling Blades` + `Blade Vortex` + `Withering Presence` + `Mana Remnants`, `140.81` fun `5/7`, `31,645.80` live PoB2 EHP) and Chase (`Original Sin` + `Mageblood` + WS2 `Belmund's Bane` `Batwing Brume` + `Whirling Blades` + `Blade Vortex` + `Volatile Shades`, `198.48` fun `7/7`, `35,573.60` live PoB2 EHP); monotonic `Shroud Lv1` and `<= 9` socketed skill gem slots (`0` Unset Rings) across all 10 stages. | Verify 60-pack steady-state, Expedition wave (`4.0×` HP / `1.75×` Armour / `75%` Ele / `50%` Chaos), and Lv68/75 fast-pack `0`-OOM sustain (no missed casts across all 3 pack layouts and all 3 Shroud reset modes), bit-exact Shade Ambushing parity, zero Acolyte handicaps, `0` dead leaves, and `0` attr leaves. |
| [Master at Arms Sword](../builds/maa_sword_zh_tw/PRINCIPLES.md) ([poe.ninja `31fc2`](https://poe.ninja/poe2/pob/31fc2)) | **10/10 coherent `Master at Arms` (`Duelist1`)** 2H sword across all 10 stages: `Perforate` → stun-safe `Worldcutter` bossing; `Cyclone` (Acts 3–Mid) → Dash-first teleporting `Eviscerate` (`1` `Unset Ring` `潛能之戒` Late & Chase, `10/10` skills with `Rending Dash`) with rare/tough-wave/boss WS3 Dual `Greentusk` `Engage` and deterministic Set II-only `Cyclone` binding. | Verify `Engage` is used wherever it helps, ordinary packs included (§2.2), Set II-only `Cyclone` Combo protection (`Keywords.txt:2594`), `Worldcutter` channel timing/Light Stun safety, `Cyclone` weighted combat MS, `0` dead leaves, `0` attr leaves, and `0` travel flips across all 9 transitions. |

Keep all 10 stages coherent on the winning ascendancy (`0` mid-pack Trial respecs when equal-footing global optimization produces a clean single-ascendancy champion across campaign and endgame).

- **Never handicap rival ascendancies:** Every candidate ascendancy in an open search must receive its own full jewel optimization, weapon/unique conversions (e.g., `Original Sin` + `Coward's Legacy` + `Withering Disintegration` + `Withering Presence` for Acolyte of Chayula), Spirit allocation, and exact global passive-tree solve.
- **Keep mapping simple.** Report repeated clearing inputs, boss opener, and recurring boss inputs separately. Distinguish automatic triggers and persistent Spirit reservations from manual presses.
- **One pipeline for every build.** All builds share the same search steps, simulator, packs, benchmarks, legality rules, audit, and export. They may differ only in their skill limits, starting location on the passive tree, and ascendancy limits, plus the weapon classes, language, and file names that identify the build. These differences live in the build's settings (`native/blood/pkg/poe_specs/specs.blood`). Code must never branch on a build's name.
- **Skill limits name only the main skill.** The Dagger clears with `Blade of Night` in Acts 1–6. The Sword clears with `Cyclone` from Act 2 to Mid, and with `Eviscerate` (or `Infernal Step`) in Late and Chase. Every other slot is open: helper attacks such as `Engage`, travel skills, warcries, banners, marks, and Spirit skills may be used wherever they help.
- **Use identical 3-axis benchmarks across builds.** Both Monk and Master at Arms evaluate **Clearing** (the same packs of walking enemies, at monster level `74` / `79` / `80` / `82` for Early / Mid / Late / Chase), **Expedition Clearing** (dense Runic waves: `4.0×` HP, `1.75×` Armour, `75%` Ele Res, `50%` Chaos Res, no bosses, at the same monster levels), and **Bossing** (Pinnacle boss, `50%` Ele / `0%` Chaos) with the exact same `>= 75%` stage-optimum floor per axis. For channel-while-moving skills like `Cyclone`, weight sustained map movement speed (`0.70 * spin_ms + 0.30 * walk_ms`) instead of crediting boot walking speed alone.

## 2. Caution Points & Playability Principles

1. **Do not force `Blink`:** Never sacrifice `60` Spirit and PoE2's **0-CD Dodge Roll** for a slow or short-distance `Blink` when the build already has fast travel or teleporting skills (`Shadow Assault` / `Blade of Night` / `Whirling Blades`, `Rending Dash`, `Eviscerate`). Only stack `Blink` alongside another travel skill when `Blink` is genuinely snappy (`<= 1.80s` CD). Both shipped builds run `use_blink=False`.
2. **`Engage` is allowed on every pack:** Use `Engage` (WS3 Dual `Greentusk`) for Frenzy Charges wherever it makes the build clear faster or last longer: ordinary packs, rares, Expedition waves, and bosses. The game swaps weapon sets by itself when a skill needs the other set (`Keywords.txt:4485`), so it costs one button and no swap key. Do not ban or penalise it beyond its real attack time, movement, cost, and cooldown.
3. **Protect boss Combo with Set II-only `Cyclone`:** On `Eviscerate` endgame bars that pair WS3 `Engage` with `Cyclone → Worldcutter` bossing, bind `Cyclone` deterministically to **Set II only** (`set1="false" set2="true"`) so transitioning out of WS3 into `Cyclone` lands on Set II and never wipes Combo (`Keywords.txt:2594`) before `Worldcutter`.
4. **Protect clear AoE, boss channel safety & sustain:** Count the smaller area of `Concentrated Area` honestly wherever it is used. On channeled boss finishers (`Worldcutter`), pay honest moving-boss AoE coverage and `Light Stun` interrupt costs in the simulator. Pair `Mana Remnants` / `Into the Breach` with `Lavianga's Spirits` on CI Late & Chase.
5. **Gate flashy/meta trigger credit on real measured impact:** Meta triggers (`CoC`/`CoEA Comet`, `Volatile Shades`, etc.) earn **zero** visual, trigger, or fun credit unless they pass strict measured impact thresholds (`>= 5%` boss DPS share OR `>= 4` clear procs with `>= 5%` clear share for Comet; `>= 4` procs across standard+spread and `>= 8%` clear share for Volatile Shades)—zero unscaled spell gimmicks.
6. **Verify gameplay feel & tree hygiene across all 10 stages (per build pack):** Rely on the exact global C++17 DP tree solver (no post-hoc dead-leaf pruner) and verify `0` dead leaves, `0` attr leaves, `0` shorter open Attribute bridges across all 20 stages, `0` travel flips across all 9 MAA transitions and `Act 1 → Mid` on Monk, decoupled rare gear suffixes (`core/gear_attributes.py`), and `0` headless PoB2 warnings across all 10 stages.

## 3. Qualify Survival and Sustain

Run [`assert_pob_ehp(xml_text)`](../src/sebbuild_poe2/core/pob_ehp.py) on the final 10-stage XML using headless PoB2 **`v0.28.0`**, default **Average** luck (`EHPUnluckyWorstOf=1`), and **Pinnacle** boss settings (`resistancePenalty=-60`, native quest rewards from `core/campaign_choices.py` only; both WS2 boss and WS1 clear gated on dual-set MAA).

| Stage | Required Live Unrounded `TotalEHP` |
| --- | --- |
| Early (Stage 7) | At least `6,000` |
| Mid (Stage 8) | At least `9,000` |
| Late (Stage 9) | At least `15,000` |
| Chase (Stage 10) | At least `20,000` |

- **Check landed hits & flasks accurately:** Report static Physical, Elemental, and Chaos Max Hits at `0%` avoidance and `0` temporary buffers (`Guard`, `Overflow`, `Wind Dancer`). Export verbatim PoE2 1.0+ GGPK flask lines (`Seething Ultimate Life Flask`: `50% reduced Amount Recovered`, `Instant Recovery`, 20Q). Check resource troughs after skill costs and drains (including `Blood Price` Blood Magic + `Berserk` life drain).
- **Simulate the complete steady-state rotation:** Track Mana/Life, Rage (including `0.50s` ICD and WS3 clamping), Glory (including `Keywords.txt:4444` active-instance lockouts), Frenzy, leech limits (`40K` cap, single active instance, Lv82 Pinnacle leech resistance), and finite flask charges causally across **60-pack steady-state**, **Expedition Runic waves**, and **Lv68/75 fast-pack** mapping (no missed casts) and sustained boss fights. Reject OOM casts and self-kills.
- **Earn conditional damage:** Every ailment, Wither stack, Freeze, Combo, Rage, Parried, Armour Break, or overkill bonus must be generated causally in the timeline; zero credit for untracked conditionals.

## 4. Plan All Ten Stages & Enforce Skill Gem / Lineage Legality

Optimize every act with legal gear, skill bars, 7-choice quest rewards (`core/campaign_choices.py`), exact global passive trees (`core/exact_tree_solver.py`), and flasks, then recheck each stage on the exact exported choices via [`core/progression.py`](../src/sebbuild_poe2/core/progression.py), [`core/gem_meta.py`](../src/sebbuild_poe2/core/gem_meta.py), [`core/support_families.py`](../src/sebbuild_poe2/core/support_families.py), and [`core/validators.py`](../src/sebbuild_poe2/core/validators.py).

| Transition | Respec Allowance |
| --- | --- |
| `Act 1 → Act 6` | Strictly `0` at every step (`0` removals, `0` travel flips) |
| `Act 6 → Early` and `Late → Chase` | Free |
| `Early → Mid` and `Mid → Late` | At most `10` total respec points (`removals + travel flips`, anoint included) |

- **Hard Base 9 Skill Gem Slots Budget (`BASE_SKILL_GEM_SLOTS = 9`):** Every character starts with `9` Skill Gem slots (`CalcSetup.lua:1026`, `CalcPerform.lua:3946`, `Classes/SkillsTab.lua:1899-1941`). Ascendancy- and item/weapon-granted skills are free (bound via `source="Item:..."` when item-granted in PoB2 XML), Meta-socketed child gems share 1 slot with their host, each equipped `Unset Ring` grants `+1` (`Data/Bases/ring.lua:97`), and Gemling Legionnaire `Augmented Flesh` grants `+2` (`TreeData/1_0/tree.lua:58488`).
- **90/90 GGPK Lineage `Limit: 1` & Per-Skill `gemFamily` Exclusion:** Every Lineage support in PoE2 1.0+ (`90/90` `is_lineage=True` in `core/gem_meta.py`) is limited to `1` copy per distinct Lineage name across the entire character (`Keywords.txt:1924`), and no skill host may socket two supports sharing a GGPK `gemFamily`.
- **Full tree & gear legality:** Apply class `overridePairs` from [`tree-1.0.0.json`](../data/reference/tree-1.0.0.json) before routing. Enforce all `15` regular `unlockConstraint` gated nodes (`TreeGraph.unlock_prereqs`), connectivity on every active weapon set, jewel-enabled disconnected node costs, zero self-equipping attribute chains, global support attribute caps, resistance penalties, and host-grouped Spirit reservations.

## 5. Price the Gear a Player Will Equip

Published Mid and Late builds target **`6 Div`** and **`25 Div`** respectively for the **entire loadout** (both weapon sets, armour, jewellery, jewels, augments, verified 3-Liquid-Emotion amulet anoints from `economy_snapshot_2026_12_18.json` × `tree-1.0.0.json`, gems, quality, sockets, flasks, charms, and Lineage supports). Always separate **exchange-verified prices**, **modeled jewel estimates**, and **unverified per-slot rare ceilings**, and flag provisional totals honestly.

| Tier | Target Budget | Gear, Gem & Jewel Guidance |
| --- | --- | --- |
| Early (`Lv75`) | Self-found / `<= 5 Div` | Mostly T3/T4 rolls; `Lv17` gems, affordable Lineage supports, `<= 2`-mod rare jewels |
| Mid (`Lv85`) | `<= 6 Div` total | Mostly T2/T3 rolls; `Lv19` gems, affordable Lineage supports, `<= 3`-mod rare jewels |
| Late (`Lv95`) | `<= 25 Div` total | Realistic T2/T3 rolls; `Lv20` base gems, affordable Lineage supports, `<= 3`-mod rares |
| Chase (`Lv98`) | `<= 1` Mirror of Kalandra (`2,648 Div`) total | Selective high-tier rolls, `Lv21` corrupted gems, premium supports, chase uniques/jewels |

Use identical literal items for simulation and export, enforcing [`core/roll_policy.py`](../src/sebbuild_poe2/core/roll_policy.py), [`core/gear_attributes.py`](../src/sebbuild_poe2/core/gear_attributes.py), [`core/jewel_engine.py`](../src/sebbuild_poe2/core/jewel_engine.py), and [`core/special_variants.py`](../src/sebbuild_poe2/core/special_variants.py). Act 1 uses `0` jewels; Acts 2–6 allow 1-desired-mod rare jewels on allocated sockets.

## 6. Search, Verify & Export (Including In-Game `.build` Guide Standard)

1. **Challenge the winner honestly:** Screen cheap legality/budget failures first, solve passive trees globally over all `4,341` reachable PoE2 1.0.1 nodes via `core/exact_tree_solver.py`, deduplicate equivalent loadouts, and evaluate finalists under the full discrete-event rotation and unified 3-axis [`core/fun_comfort.py`](../src/sebbuild_poe2/core/fun_comfort.py) contract. Report Bossing, Clearing, and Expedition Clearing separately using [ASSUMPTIONS.md](ASSUMPTIONS.md).
2. **Verify mechanics from Priority-1 datamines:** Consult [DATAMINE_INDEX.md](DATAMINE_INDEX.md), local PoE2DB stat blocks + `1.0.0+`/`1.0.1` version histories, and GGPK tables before official patch notes or PoB2 calculation scripts.
3. **In-Game `.build` Top-Left Guide & PoB `<Notes>` Standard:**
   Every `.build` stage `description` MUST follow this structured row layout (validated in `tests/test_builds_integrity.py`) so players see only high-signal guidance that the BuildPlanner UI does not already display elsewhere:
   - **Row order (show optional rows ONLY when relevant to that stage):**
     1. **`Quest:` / `任務：`** *(Gold — **Acts 2, 3, 4 ONLY**, where permanent pickable quest choices exist; generated directly by `core/campaign_choices.py`)*: Write the **complete verbatim in-game bonus text only** (zero quest/zone names, zero non-choice rewards such as `+30/+40 Spirit`, `+20 Life`, `+5% Life`, `+10% Res`, or Ascendancy points). Omit entirely on Acts 1, 5, 6 and Endgame.
     2. **`Anoint:` / `塗油：`** *(Gold — **Endgame ONLY**)*: Amulet anoint notable name (plus Weapon Mastery I/II on dual-mastery archetypes).
     3. **`Transition:` / `轉型：`** *(Gold — **Jump stages ONLY**)*: Prerequisites to buy/equip before swapping or respeccing (with approximate point count).
     4. **`Clear:` / `清怪：`** *(Light Blue EN / Red zh-TW)*: Mapping loop + how to finish tanky rares.
     5. **`Boss:` / `打王：`** *(Orange EN / Green zh-TW)*: Boss rotation + exact Glory / Darkness / Combo burst thresholds.
     6. **`Set I:` / `Set II:` / `Set III:` / `Set I+II:`** *(Red / Green / Gold / Light Blue — **Multi-set stages ONLY**)*: Weapon in each set + **complete, unambiguous assignment of every skill on the bar** so ticking Skills-panel checkboxes has zero guesswork. Omit completely on single-weapon-set stages.
     7. **`Caution:` / `注意：`** *(Dedicated warning row, Orange/Red)*: Build-breaking pitfalls (e.g., `Keep Shroud at Lv1`, `Never weapon-swap while holding 8 Combo`, `Berserk idle life drain`, `Roll-cancel Worldcutter during slams`).
   - **Always exclude:** `Spirit:` / `Auras:` / `精魂` reservation lists (already shown in the Skills/Spirit Gems panel), non-choice campaign rewards, single-set weapon lines, gear stat lists (already on item hover tooltips), stray HTML closing tags, and internal simulator jargon (`median 75%`, `0-OOM`, `earned Grasp`, `unmodeled`).
   - **Canonical examples (EN & zh-TW from committed `main @ 2147308` `.build` packs):**
     ```text
     # Single-set endgame stage (Monk Late — CI Acolyte of Chayula, EN)
     Anoint: Beastial Skin
     Transition: Buy Late gear & jewels before respeccing (~33 pts)
     Clear: Shroud -> Whirling Blades; switch to Shadow Assault on tanky rares
     Boss: Blade of Night -> Shroud (<75G) -> Eclipse (100G, 15+D) -> Shadow Assault
     Caution: Keep Shroud at Lv1

     # Multi-set endgame stage (Monk Chase — CI Acolyte of Chayula + WS2 Belmund's Bane, EN)
     Anoint: Spiral into Insanity
     Transition: Buy Chase gear & jewels before respeccing (~45 pts)
     Clear: Shroud -> Whirling Blades; switch to Shadow Assault on tanky rares
     Boss: Batwing Brume (Set II) -> Blade of Night -> Shroud (<75G) -> Eclipse (100G, 15+D) -> Shadow Assault
     Set I (Hexed Blades): Shadow Assault, Blade of Night, Whirling Blades, Blade Vortex
     Set II (Belmund's Bane): Batwing Brume
     Set I+II: Into the Breach, Herald of Chayula, Archon of Chayula, Eclipse, Shroud, Grim Bargain, Mana Remnants
     Caution: Keep Shroud at Lv1

     # Multi-set endgame stage (Master at Arms Late, zh-TW)
     塗油：迅速打斷｜武器專精：I 毀滅／II 惡意
     轉型：備妥雙綠牙、潛能之戒與滿抗再洗點轉入後期
     清怪：有狂怒球放剔骨，無球用風切突刺補球；難打精英再按套裝 III 綠牙交鋒
     打王：套裝 III 綠牙交鋒命中 → 切套裝 II 旋風斬滿 8 連擊 → 沙塵斬 → 煉獄戰吼 → 滅世天切
     套裝 I（雙手劍）：風切突刺、剔骨
     套裝 II（雙手劍）：滅世天切、旋風斬、沙塵斬、煉獄戰吼
     套裝 III（雙綠牙）：交鋒｜全套裝：鮮血之捷、戰爭之旗、狂戰
     注意：集滿連擊後嚴禁切換武器（切武連擊歸零）；滿 50 榮耀放戰旗；狂戰盛怒未流失時會持續扣血
     ```
4. **Verify exports before sharing:**
   - **PoB2 XML:** Load all 10 stages in PoB2 `v0.28.0`, verify trees, gear, `<= 9` (+ Unset Ring) Skill Gem Slots, `0` headless PoB2 warnings, all 7 quest choices on the tree, travel attributes, weapon sets, jewel bindings, clean `<Notes>`, and live `TotalEHP`.
   - **Solved Exile `.build`:** Validate all 10 files against [`poe2-build.schema.json`](../data/reference/poe2-build.schema.json) with official localized names, legal support links, compliant in-game guides, and shared [`core/stage_pack.py`](../src/sebbuild_poe2/core/stage_pack.py) cross-pack invariant audits.
   - **Offline reproduction vs. publishing:** Confirm `sebbuild build all --no-upload` reproduces local `.xml`, `.pob2.txt`, and `.build` artifacts deterministically; run an explicit publish (`sebbuild build <target>`) whenever `pob2/pob_links.json` needs fresh `poe.ninja` URLs (`main @ 2147308` is published live at `31fc0` and `31fc2`).
