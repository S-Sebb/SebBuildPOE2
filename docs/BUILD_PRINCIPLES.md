# Path of Exile 2 Build Design Principles

**Choose the strongest build a player can consistently use.** First check legality at the stage, budget, sustain and survival. Among the builds that pass, balance boss damage, map clear, Expedition clear and how the build feels to play.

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

Keep all ten stages on one Ascendancy when it is the best for the campaign and the endgame.

- **Never handicap rival ascendancies:** Every candidate ascendancy in an open search must receive its own full jewel optimization, weapon/unique conversions (for example `Original Sin` with the Chaos passives of Acolyte of Chayula), Spirit allocation, and exact global passive-tree solve.
- **Keep mapping simple.** Report repeated clearing inputs, boss opener, and recurring boss inputs separately. Distinguish automatic triggers and persistent Spirit reservations from manual presses.
- **One pipeline for every build.** All builds share the same search steps, simulator, packs, benchmarks, legality rules, audit, and export. They may differ only in their skill limits, starting location on the passive tree, and ascendancy limits, plus the weapon classes, language, and file names that identify the build. These differences live in the build's settings (`native/blood/pkg/poe_specs/specs.blood`). Code must never branch on a build's name.
- **Skill limits name only the main skill.** The Dagger clears with `Blade of Night` in Acts 1–6. The Sword clears with `Cyclone` from Act 2 to Mid, and with `Eviscerate` (or `Infernal Step`) in Late and Chase. Every other slot is open: helper attacks such as `Engage`, travel skills, warcries, banners, marks, and Spirit skills may be used wherever they help.
- **Measure every build on the same enemies.** Clear, Expedition and boss enemies are listed in [ASSUMPTIONS.md](ASSUMPTIONS.md) (`G-CLR-01`, `G-MON-01`).

## 2. Caution Points & Playability Principles

1. **Do not force `Blink`:** Never sacrifice `60` Spirit and PoE2's **0-CD Dodge Roll** for a slow or short-distance `Blink` when the build already has fast travel or teleporting skills (`Shadow Assault` / `Blade of Night` / `Whirling Blades`, `Rending Dash`, `Eviscerate`). Only stack `Blink` alongside another travel skill when `Blink` is genuinely snappy (`<= 1.80s` CD).
2. **`Engage` is allowed on every pack:** Use `Engage` (WS3 Dual `Greentusk`) for Frenzy Charges wherever it makes the build clear faster or last longer: ordinary packs, rares, Expedition waves, and bosses. The game swaps weapon sets by itself when a skill needs the other set (`Keywords.txt:4485`), so it costs one button and no swap key. Do not ban or penalise it beyond its real attack time, movement, cost, and cooldown.
3. **Protect Combo:** Changing weapon sets wipes Combo (`Keywords.txt:2594`). When a boss finisher needs it, the skill that builds it belongs to the same weapon set.
4. **Protect clear AoE, boss channel safety & sustain:** Count the smaller area of `Concentrated Area` honestly wherever it is used. A long channel (`Worldcutter`) can be interrupted, which the simulator does not count (`G-MECH-01`).
5. **Gate flashy/meta trigger credit on real measured impact:** A trigger counts for comfort only when it contributes measurable damage (`G-FUN-06`).
6. **Keep trees tidy:** no passive without use at the end of a branch, no longer way where a shorter one is open, and no change of travel attributes in the acts.

## 3. Qualify Survival and Sustain

Every exported stage is loaded in headless PoB2 `v0.28.0` (`G-DEF-01`), in both weapon sets, and must reach the minimum EHP of section 0.

- **Check landed hits & flasks accurately:** Report static Physical, Elemental, and Chaos Max Hits at `0%` avoidance and `0` temporary buffers (`Guard`, `Overflow`, `Wind Dancer`). Check resource troughs after skill costs and drains (including `Blood Price` Blood Magic + `Berserk` life drain).
- **Simulate the whole rotation:** Mana, Life, Rage, Glory, Frenzy, Leech and flask charges are earned and spent in the replays of packs, Expedition waves and boss fights. A missed cast or killing yourself is illegal.
- **Earn conditional damage:** Every ailment, Wither stack, Freeze, Combo, Rage, Parried, Armour Break, or overkill bonus must be generated causally in the timeline; zero credit for untracked conditionals.

## 4. Plan All Ten Stages & Enforce Skill Gem / Lineage Legality

Optimize every act with legal gear, skills, quest rewards, passives and flasks, and check each stage on the exact exported choices. The respec limits are in section 0 and enforced in [`progression.blood`](../native/blood/pkg/poe_validators/progression.blood).

- **Nine skill gem slots**, plus one per `Unset Ring`. Skills from items and the Ascendancy are free (`G-PROG-05`).
- **One copy of each Lineage support** per character (`Keywords.txt:1924`), and no two supports of one `gemFamily` on a skill (`G-PROG-04`).
- **Full tree & gear legality:** Apply class `overridePairs` from [`tree-1.0.0.json`](../data/reference/tree-1.0.0.json) before routing. Enforce passives with an `unlockConstraint`, connectivity on every active weapon set, jewel-enabled disconnected node costs, zero self-equipping attribute chains, global support attribute caps, resistance penalties, and host-grouped Spirit reservations.

## 5. Price the Gear a Player Will Equip

The budget of section 0 covers everything the build wears or sockets: both weapon sets, jewels, augments, anoint, gems, quality, flasks, charms and Lineage supports. Keep market prices, estimates and rare items without a market price apart, and say so (`G-BUD-01`).

| Tier | Target Budget | Gear, Gem & Jewel Guidance |
| --- | --- | --- |
| Early (`Lv75`) | Self-found / `<= 5 Div` | Mostly T3/T4 rolls; `Lv17` gems, affordable Lineage supports, `<= 2`-mod rare jewels |
| Mid (`Lv85`) | `<= 6 Div` total | Mostly T2/T3 rolls; `Lv19` gems, affordable Lineage supports, `<= 3`-mod rare jewels |
| Late (`Lv95`) | `<= 25 Div` total | Realistic T2/T3 rolls; `Lv20` base gems, affordable Lineage supports, `<= 3`-mod rares |
| Chase (`Lv98`) | `<= 1` Mirror of Kalandra (`2,648 Div`) total | Selective high-tier rolls, `Lv21` corrupted gems, premium supports, chase uniques/jewels |

The simulator and the export use the same literal items. The rules for rolls are in [`roll_policy.blood`](../native/blood/pkg/poe_items/roll_policy.blood), those for jewels in [`validate.blood`](../native/blood/pkg/poe_jewels/validate.blood).

## 6. Search, Verify & Export (Including In-Game `.build` Guide Standard)

1. **Challenge the winner honestly:** Screen legality and budget first, skip builds that are the same, and judge finalists in the full replays. Report boss, Clear and Expedition damage separately.
2. **Verify mechanics from Priority-1 datamines:** Consult [DATAMINE_INDEX.md](DATAMINE_INDEX.md), local PoE2DB stat blocks + `1.0.0+`/`1.0.1` version histories, and GGPK tables before official patch notes or PoB2 calculation scripts.
3. **In-game guide and PoB notes:** The `description` of every `.build` stage tells players only what the BuildPlanner does not show elsewhere, in the build's language. It is written in [`play_guide.blood`](../native/blood/pkg/poe_export/play_guide.blood) and [`exporter.blood`](../native/blood/pkg/poe_export/exporter.blood).
   - **Rows, each only when it applies:** quest reward (Acts 2 to 4, the exact in-game text), anoint and free weapon masteries, respec and what to buy or equip first, clear, boss, one row per weapon set with every skill on the bar, and caution.
   - **Leave out:** lists of auras and Spirit, rewards without a choice, weapon rows with a single set, item stats, stray tags, and simulator words such as `OOM` or `median 75%`.
4. **Verify exports before sharing:**
   - **PoB2 XML:** Load all ten stages in PoB2 `v0.28.0`. Trees, gear, skill slots, quest choices, attributes, weapon sets, jewels and notes must match, without warnings.
   - **Solved Exile `.build`:** Follow [`poe2-build.schema.json`](../data/reference/poe2-build.schema.json), with official names in the build's language and legal support links.
   - **Publishing:** `sebbuild unified <build> --no-upload` writes the files without uploading. Uploading needs the full check, live PoB2 EHP included.
