# Path of Exile 2 build design principles

SebBuildPOE2 `v0.1.0` · Path of Exile 2 `1.0`

**Choose the strongest build a player can consistently use.** First check the requested playstyle, stage legality, budget, sustain and survival. Among qualifying builds, compare sustained boss damage, pack coverage and movement. Prefer extra durability when it costs little performance or materially improves survival against a specific threat.

## 1. Preserve the playstyle

| Build | Required gameplay | What to check |
| --- | --- | --- |
| [Invoker Dagger](../builds/invoker_dagger_en/PRINCIPLES.md) | Use daggers and Shadow Assault with actual Shroud stealth. | Show where the player enters and exits stealth. Track Eclipse separately. |
| [Master at Arms Sword](../builds/maa_sword_zh_tw/PRINCIPLES.md) | Use a two-handed sword with Cyclone and Worldcutter on Master at Arms. | Show the Cyclone clearing loop and how the player builds Combo and releases Worldcutter. |

Use legal leveling substitutes until the required skills and ascendancy become available. Explore other classes or weapons only when the build brief leaves those choices open.

- **Keep mapping simple.** Describe the repeated inputs for clearing, the boss opener and recurring boss actions separately. Count manual refreshes, flasks, stance changes and weapon swaps. Distinguish automatic triggers and persistent reservations from buttons the player presses. Favor a short core loop and a light one- or two-button opener. Show the performance of the simple rotation before crediting optional setup.
- **Protect clear coverage.** Compare Shadow Assault's effective area and Cyclone's radius on the actual clearing set. Prefer coverage-preserving supports such as Magnified Area or Vorana's Siege where legal. Check [support categories](../src/sebbuild_poe2/core/support_families.py) before combining them. Test Concentrated Area against a wider alternative on the same gear. Consider missed targets in packs and against moving bosses before choosing it as the default.
- **Maximize Cyclone's sustained radius while keeping damage competitive.** Compare the widest viable setup with the highest-damage setup at each tier. Report main spin radius, sustained Cyclone DPS, Worldcutter boss DPS and movement speed together. Separate temporary on-kill bonuses and secondary effects from normal reach. Benchmark damage against strong public Cyclone builds at comparable cost when their mechanics can be reproduced. Otherwise, use the previous build and the strongest legal alternatives and label the public comparison inconclusive.
- **Count coverage once.** If pack damage already accounts for reach, avoid penalizing the same area reduction again in the score. Apply a support's effect only to affected skills. Label assumptions about pack density or hit frequency and show how they affect the choice.
- **Measure movement in combat.** Report net walking speed and speed while clearing, including equipment penalties, skill slowdowns and realistic buff uptime. Include travel between packs. Identify any result that requires changing gear or gems between mapping and bossing.

## 2. Qualify survival and sustain

Run [`assert_pob_ehp(xml_text)`](../src/sebbuild_poe2/core/pob_ehp.py) on the final ten-stage XML using headless PoB2 **v0.26.0**, default **Average** luck and **Pinnacle** boss settings. Compare the live, unrounded `TotalEHP` for each selected loadout.

| Stage | Required Total EHP |
| --- | --- |
| Early and Mid | No additional numerical floor. Keep existing stage safeguards. |
| Late (stage 9) | At least 12,000 |
| Chase (stage 10) | Strictly above 15,000. Exactly 15,000 fails. |

Use estimates to screen candidates. A stored XML stat or an estimate cannot qualify a release. Offline replay may reuse a successful live measurement only when the gameplay inputs match the verified export. Recheck live after gameplay changes.

- **Check landed hits separately.** Preserve build-specific minimum pools and maximum-hit requirements. Report physical, elemental and chaos maximum hits without avoidance or temporary protection. Check the low point after skill costs and drains. Flag dangerous repeated hits or unavoidable attacks even when average EHP is high.
- **Simulate the complete rotation.** Track resource balances over consecutive packs and sustained boss fights. Include triggered and channelling costs, drains, recovery timing, leech limits, finite flask charges and actual opportunities for kills. Check affordability before each action. Reject missed casts from insufficient resources and self-kills. Report remaining headroom.
- **Earn conditional damage.** Account for setup time, cooldowns, thresholds and expiration. A freeze buff needs a freeze, a finisher needs its Combo, and an overkill effect needs enough overkill. When a trigger rate is uncertain, compare against a conservative case without the benefit. Avoid spending extra points on surplus sustain once the rotation is reliable.

## 3. Plan all ten stages

Optimize each act with its own legal gear, skill bar, quest rewards, passives and flasks. Favor useful early damage without sacrificing survival or sustain. Recheck each stage with the exact choices exported for that stage.

| Transition | Respec allowance |
| --- | --- |
| Act 1 through Act 6 | Zero at every step |
| Act 6 → Early and Early → Mid | At most 10 points for each transition |
| Mid → Late and Late → Chase | No project cap |

Count regular and ascendancy removals and changes to travel attributes. Audit transfers between shared and weapon-specific allocations separately. Until their refund cost is verified, plan for zero transfers during the acts and check the capped transitions conservatively with transfers included. Avoid counting the same changed node twice.

Use [stage budgets and progression checks](../src/sebbuild_poe2/core/progression.py). Apply class overrides from the [passive tree](../data/reference/tree-1.0.0.json) before routing. Check connectivity on each active weapon set, including the eligibility and point cost of jewel-enabled disconnected nodes. Exclude invalid mastery allocations. Verify that gear can be equipped without circular attribute dependencies, then check all item, gem and support requirements, resistance penalties and host-grouped Spirit reservations.

## 4. Price the gear a player will equip

The published Mid and Late builds target **6 Div and 25 Div respectively for the entire loadout**. Count each required purchase once, including both weapon sets, armour, jewellery, jewels, augments, anoints, skill and support gems, flasks and charms. Include the full purchase cost of items carried over from earlier stages. Show incremental upgrade costs separately.

Jewel and item limits apply within the stage total. For example, spending 5.48 Div on Late jewels leaves 19.52 Div for everything else. Keep more expensive alternatives out of the default loadout and show their extra cost and performance separately.

Report market observations, modeled estimates and unpriced slots separately. If prices are missing or the estimated range crosses the target, flag the uncertainty and look for cheaper substitutes before claiming the build fits.

| Tier | Gear target | Gem and jewel guidance |
| --- | --- | --- |
| Early, level 75 | Self-found or cheap bases, mostly T3/T4 rolls | Level 17 gems, no Lineage supports, up to two desired mods per rare jewel |
| Mid, level 85 | Up to 6 Div total, mostly T2/T3 rolls | Level 19 gems, no Lineage supports, up to three desired mods per rare jewel |
| Late, level 95 | Up to 25 Div total, realistic T2/T3 rolls | Level 20 base gems, affordable Lineage supports, up to three desired mods per rare jewel |
| Chase, level 98 | 500+ Div, selective high-tier rolls | Price corrupted level 21 gems, premium supports and exceptional items individually |

- Use the same literal items for simulation and export. Verify base and affix levels, prefix and suffix limits, sockets, augment restrictions and [roll realism](../src/sebbuild_poe2/core/roll_policy.py). Fill legal sockets with useful, affordable augments. Avoid perfect items and placeholder item levels.
- Compare different jewel counts, including zero, against the passives spent reaching sockets. Act 1 uses no jewels. From Act 2 through Act 6, use standard rare jewels with at most one desired mod. Check the [per-jewel and combined limits](../src/sebbuild_poe2/core/jewel_engine.py) and compare unique and Time-Lost jewels against realistic rares.
- For [special variants](../src/sebbuild_poe2/core/special_variants.py), distinguish the purchase price from the incremental cost of replacing an item. Record the market date, sample size and minimum useful roll. A pooled price may include rolls that fail the build's requirements. Price the usable outcome and account for lost modifiers.
- Keep unpriced, overbudget and unsupported alternatives separate from verified upgrades. An affordable item still has to pass the build's gameplay and survival checks.

## 5. Search efficiently and challenge the winner

1. Screen cheap legality and budget failures first. Explore distinct trees, gear, ascendancy choices, support groups and jewel layouts. Use deterministic tie-breaking and evaluate finalists with the complete rotation.
2. Preserve the best qualifying candidate through each refinement. Deduplicate equivalent loadouts and replace duplicate finalists with distinct alternatives. Reuse results only when the relevant code, data, search settings and preceding stage choices still match.
3. Recheck supports, anoints, jewels and gear on the final tree. Include any better legal benchmark candidate in selection. After progression repairs, rerun affected stages and verify that the exported build still earns its reported score.
4. Compare the previous release and the new build under the same mechanics, budgets and encounter settings. Report standard boss, high-resistance Expedition and pack results separately using the [shared assumptions](ASSUMPTIONS.md). Distinguish sustained rotation DPS, burst, pack damage and PoB sheet DPS. Label any reconstructed baseline.
5. For public comparisons, preserve defining items, skills and interactions while matching budgets. Check active sets, attributes, Spirit, configuration and unparsed modifiers. A support swap or identical-gear test isolates one question. It cannot establish a ranking of complete builds. Disclose missing mechanics and the source population.

## 6. Verify mechanics and exports

Keep formulas and legality checks in [shared code](../src/sebbuild_poe2/core/) and tests. Consult the [datamine index](DATAMINE_INDEX.md), skill and item stat blocks, and version histories first. Resolve incomplete records against current PoE2DB or extracted game tables. Use official notes and upstream PoB2 calculations for remaining runtime questions. Record assumptions and uncertainty alongside the affected comparison.

Before publication, verify the following on the exact revision being shared.

- **Simulation parity.** Check damage types, conversion, accuracy, critical strikes, costs and reservations against the exported loadout. Isolate player, weapon-set, skill and conditional modifiers. Investigate material differences with PoB2 and disclose unsupported effects.
- **PoB2 import.** Load all ten stages. Verify the active tree, gear, skills, config, quest choices, travel attributes, weapon sets and jewel bindings. Export intrinsic gem levels and quality, exact metadata paths and executable augment modifiers. Check that PoB2 recognizes the intended effects.
- **Solved Exile.** Validate every `.build` against the [schema](../data/reference/poe2-build.schema.json), including `oneOf`, weapon slots and stage intervals. Preserve key affixes and legal support links. Use official names in the pack's language and concise rotation, gearing and progression notes. Omit internal identifiers and basic UI tutorials.
- **Reproduction.** Confirm an offline rebuild reproduces the published artifacts. Verify that the poe.ninja share decodes to the committed PoB2 XML. Deliver the share, local `.xml` and `.pob2.txt` files, and Solved Exile `.build` files.
