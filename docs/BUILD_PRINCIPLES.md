# Path of Exile 2 (1.0.0) — General Build Design Principles

> **SebBuildPOE2 Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0.0`

A concise, archetype-agnostic playbook for theorycrafting, auditing, and exporting PoE2 **1.0.0** builds. Every rule is backed by 1.0.0 GGPK datamines (`data/poe2db_1.0/`), verbatim patch notes (`Version_1.0.0.txt`), and PoB2 `v0.25.0` formulas.

---

## 1. Playability Over Paper PoB

1. **Protect Area of Effect & Coverage (`No Hit = 0 DPS`):** Never default to `Concentrated Area` (`50% less AoE` ≈ `71%` radius) on skills that miss moving bosses or feel bad in maps. Prefer AoE-preserving supports (`Magnified Area I/II`, `Vorana's Siege`) and verify support Category exclusivity before pairing.
2. **Respect Movement Speed & Mobility:** Body Armours (`-3%` EV/ES/EV-ES, `-4%` AR/EV, `-5%` AR) and Shields (`-1.5%`–`-3%`) silently cut Movement Speed. Always track **net** walking MS; if a build lacks `Blink` or a frequent movement skill, prioritize `35%` MS boots, `Farrul's Rune of the Chase`, tree MS, or `Mageblood` `Quicksilver`.
3. **Classes Aren't Locked to Weapons or Skills:** Always compare cross-class ascendancies—defensive, Spirit, resistance-bypass, or crit ascendancies often outperform the "thematic" class.
4. **Hands-Free Mana Sustain Matters:** Audit real per-second Mana burn during boss bursts (especially when `100%` Phys→Ele conversion zeroes Physical Mana Leech, or triggers add cost).
   - **Mapping / Zero-Button Default:** **`Lavianga's Spirits`** (`Gargantuan Mana Flask` — *"cannot be Used but applies its Effect constantly"*, `+33.3 Mana/s` at `20%Q` / `70%` roll) + `Mana Regen` / `Leech` / `Mana on Kill`.
   - **Heavy Boss Swap (1 Pre-Boss Tap):** **`Melting Maelstrom`** (`Ultimate Mana Flask` — `124 Mana/s` at `20%Q` for `9.0–10.5s`, not removed at full mana), or trim cost with `Efficiency II` / cost-efficiency augments.
5. **Model Real Setup Time:** Light 1–2 button boss openers are great when the payoff is large, provided you model exact cast/attack times, activation delays (e.g. Curses), strict buff durations, and recast overhead.
6. **Campaign Progression = Pure Offense First, Mana by Math Only (Acts 1–5):** Never front-load endgame ES/EV/Stealth/Spirit-from-ES defense wheels or zero-DPS Ascendancies (like `Lead me through Grace...` before you wear a `300+ ES` chest) during Acts 1–5. Rush raw Attack/Weapon/Crit/Speed damage nodes along ONE tight corridor and damage Ascendancies first; pivot into endgame defensive layers in Act 6 / Early Maps. **Mana is a feasibility constraint, never an objective to maximize:** only allocate mana nodes (or `Efficiency I` / `Clarity I`) when mathematical expected mana recovery (`regen + leech + mana-on-kill + flask`) falls short of expected mana spend—never detour across travel nodes to chase extra mana wheels once sustain is met. Upgrade your weapon base + `2× Iron Runes` every Act.

---

## 2. Budget Tiers & Literal Item Realism

| Tier | Gear Standard |
|---|---|
| **League-Start / Early Maps** | Self-found / cheap bases, 1-socket weapons, basic Runes (`Greater`/`Perfect` Iron, Res, Body), `Lv17–19` gems. |
| **Late Endgame (`10–25 Div`)** | Lv80 endgame bases, realistic T2/T3 rolls, 1-socket rare weapons, `Lv20` base gems, accessible uniques & standard Augments. |
| **Chase (`500+ Div`)** | True T0 items (`Mageblood` alone is 400+ Div), **`Prism of Belief (+2)`** (`+3` is mirror stretch), **T1-low / T2-mid-high** rolls (e.g., `40%` Mageblood dup roll, `36%` Ming's Heart—never all max-rolls!), `Lv21` corrupted gems, Chase Soul Cores / Ancient Augments. |

- **Single-Source Literal Items:** Define every equipped item once with legal **`<=3` Prefixes / `<=3` Suffixes** verified against `data/poe2db_1.0/mods_json/` and derive both simulator inputs and PoB2 XML from those exact items.
- **Exact Minimum `Item Level:`:** Never leave items at `ilvl 99`. Match the real tier requirement (`ilvl 76–82` for endgame weapons/armour/jewelry; `ilvl 82` for T1 `35%` MS boots, T1 `%Phys`, and T1 `41–45%` Res; `ilvl 81` for T1 `24–27%` Chaos Res `of Bameth`).
- **Jewel Realism:** Cap Rare `Emerald`/`Sapphire`/`Ruby` jewels at **3 ideal mods** (never 4-mod ideal rares or rolled Rare Diamonds). Consider **`Controlled Metamorphosis`** (detached ring passives for `-5%` to `-20%` all Ele Res) as a strong mid/high option; price `From Nothing` / `Flesh Crucible` by target node.
- **Use All 7 Augment Sockets:** `2×` 1H (or `2×` 2H) + `2×` Body + `1×` Helm + `1×` Gloves + `1×` Boots—basic Runes are practically free by early maps.

---

## 3. Core PoE2 1.0 Damage, Crit & Gem Rules

- **5-Type Pipeline (`CalcOffence.lua`):**
  1. **Base Weapon + Global Flat × Skill AD%:** On weapons, socketed `%Phys` Runes are **additive** with local `%Phys`, while **`20% Quality` is multiplicative (`×1.20`)**.
  2. **Conversion Happens Before `% inc`, `% more`, and `Phys as Extra X`:** Converted/Extra damage does **not** double-dip `% increased` from both source and final types in PoE2—it scales only with its **final** type (plus generic modifiers). `Gain % of Physical as Extra X` uses **post-conversion** Physical (`0` if `100%` converted).
  3. **Additive `% increased` → Multiplicative `% more`:** Watch support downsides (e.g., `Brutality II` `50% less Elemental`, `Rakiata's Flow` Empowered-only in 1.0).
  4. **Monster Res & Damage Taken:** `Damage Taken` debuffs (`Withered`, `Intimidate`, `Shock`, `Idol of Egrin`) stack **additively** with each other, never multiplicatively.
- **Accuracy, Crit & 1.0 Tree Reality:**
  - **Almost Zero `% Increased Crit Chance` on the 1.0 Tree:** Passive crit wheels in 1.0 scale `Critical Damage Bonus` almost exclusively. Crit Chance comes from local weapon crit, gear suffixes, `Mageblood` Diamond, `Amazon Critical Strike`, `Oracle Forced Outcome`, `Hinekora's Sight`, or `Pinpoint Critical`.
  - Raw Hit Chance `= round(100 × 1.25 × Acc / (Acc + 0.3 × EnemyEV))` — hard-capped at **`125%`** (excess hit chance ≤ `25%`).
  - **`Critical Weakness` (1.0):** `+1%` **total** Crit Chance per stack (max 10 = `+10%`, `8s`, added *after* `% increased Crit`)—only count stacks you actually generate.
  - **`Inevitable Critical Hits` (1.0 Nerf):** Rerolls missed crits with **`50% less Critical Damage Bonus` per miss** → expected crit mult $= 1 + (M-1)\frac{2p}{1+p}$. Still guarantees 100% Crit triggers/res-ignore.
- **Sustain, Armour Break & Skill-Specific Cost Quirks (1.0):**
  - **PoE2 1.0 Life Leech (`Keywords.txt:412`):** Recovers over `1.0s`, **caps per-hit leech source at `40,000` total damage** (preserving damage-type ratios), allows only a **single active Life Leech instance at a time**, ends at Full Life, and is reduced by Monster Leech Resistance (`~80%` maps, `~90%` Pinnacle Boss).
  - **Channelling Cost Scaling (`Cyclone`):** Always check skill text for `"Modifiers to Attack speed also affect this skill's cost"`—scale per-second Mana/Life cost by the **full** effective Attack Speed multiplier (including gear, tree, supports, `Rage III` below max Rage, and `War Banner`) before verifying Blood Magic / Mana sustain.
  - **Armour Break & `Fully Broken Armour` (`Version_1.0.0.txt:921`, `Keywords.txt:1764`):** Lasts `15s`, grants **`+25%` increased Physical Damage taken** (or **ALL Hit Damage taken** on Warbringer `Imploding Impacts`, plus breaking below 0 capped by enemy base Armour). Always track real target Armour pool + cumulative break rather than arbitrary hit thresholds.
  - **`Open Weakness` (`Keywords.txt:3752`):** Grants `20% more damage` natively (`+25% more` from `Predatory Instinct`) while boss HP is inside revealed random segments covering `45%` of max Life.
- **Gem Levels, Quality & Triggers:**
  - Respect character-level requirements on unmodified gems: **Lv13 @ 55**, **Lv17 @ 75**, **Lv19 @ 88** (**Lv20 requires Lv90!**), **Lv21** corrupted. Apply `+Skill Levels` strictly to matching tags (e.g., `+Melee` ≠ Curses/Warcries/Spells/Buffs).
  - Always check **`20% Quality`** (often changes core mechanics, costs, or Reservation Efficiency) and keep Ascendancy-granted skills at `0Q` unless quality is obtainable.
  - **Triggers (`CoC` etc.):** `Cast on Critical` energy gain is heavily nerfed; never assume free high-frequency procs or that multi-projectile/AoE triggers all hit one boss.

---

## 4. Defense, Attributes, Resistances & Spirit

- **Honest Static Max Hits + PoB2 Mixed EHP:**
  - Report **Phys / Ele / Chaos Max Hits** at **`0%` Evade, `0%` Deflect, `0` temporary Guard/Ward/stacks** (report temporary Guard/Ward separately).
  - Report **Mixed EHP (`Normal / Unlucky / Very Unlucky`)** like PoB2 (`not_hit = 0.75 × Evade`, Unlucky `^2`, Very Unlucky `^4`).
  - **Core formulas (`CalcDefence.lua`):** Chaos deals **`2×` damage to ES** (`Pool_Chaos = Life + ES/2`); Armour `PDR = min(0.90, AR / (AR + 10 × Hit))` applies *after* Phys-taken-as-Ele shifting; Evasion caps at `95%`; Deflection prevents `40%` base (`+tree`).
- **Real Attributes & Resistances:**
  - Derive `Str / Dex / Int` strictly from class base + allocated tree nodes + literal gear suffixes, asserting every item and gem requirement is met.
  - Derive resistances from literal gear minus **`-40%` campaign penalty**, capped at **`75%`** unless `+Max Res` is explicitly equipped/allocated.
- **Exact Host-Grouped Spirit (`CalcDefence.lua`):**
  $$\text{Spirit} = \text{round}\!\left(\frac{(\text{Base} + \sum\text{LinkedSupportSpirit}) \times \text{ReservationMults}}{1 + \text{TreeResEff} + \text{Gem20QResEff}}\right)$$
  Always sum linked supports that add flat `Additional Reservation` (e.g. `Clarity II` `+20`) with their host **before** multiplying only by explicit **`Reservation Multiplier`s** (`Dialla's Desire` `0.90×`, `A Solid Plan` `0.50×`) — ordinary support **`Cost Multiplier`s** (e.g. `Prolonged Duration II`, `Brutality II`, `Heft`, `Magnified Area II`) do **not** scale Spirit reservation in PoE2 1.0 (`War Banner` `20Q` + `Prolonged Duration II` = `round(30 / 1.10) = 27`, not `33`). Divide by Reservation Efficiency and round once per host.

---

## 5. Endgame Monster Benchmarks (1.0.0)

- **Max Pinnacle Tier is Tier 3** (`i am boss of tier [3]` — there is no T4 Xesht in 1.0).
- Never judge a build on `0%`-res dummies alone—benchmark all three profiles:
  1. **Clear / Map Trash:** `8% PDR / 0% Ele / 0% Chaos`
  2. **Standard Endgame Boss (`Std 50/30`):** `12% PDR / 50% Ele / 30% Chaos`
  3. **High-Res / Juiced Expedition (`Exp 75/50`):** `20% PDR / 75% Ele / 50% Chaos`
- **Curses on Bosses:** Because `Curse.txt` lists differing rarity/unique penalties, state a conservative baseline (e.g., `50%` penalty) and verify sensitivity across penalty tiers.

---

## 6. Universal 1.0 Uniques & Augments Quick-Ref

- **`Mageblood` (1.0 Utility Belt):** Grants 4 `Mage's Legacies`; `(25–50)%` increased effect **per duplicate Legacy** (only 1 instance of each applies). At a realistic `40%` roll: `2+1+1` = **`1.4×`** on 3 Legacies; `2+2` or `3+1` = **`1.8×`** on 2 Legacies. Standouts: `Silver` (`+30%` Skill Speed), `Diamond` (`+75%` Crit), `Quicksilver` (`+30%` MS), `Jade`/`Granite` (`+2,000` flat EV/AR), `Bismuth`/`Amethyst` (`+45%` All Ele/Chaos Res), `Ruby/Sapphire/Topaz` (`+60%` Res, `+5%` Max Res).
- **`Ming's Heart`:** `30–40%` Extra Chaos (realistic `36%`), `-20%` Max Life (additive with `%Life`), `-30%` Global Defences (additive with `%EV/ES/AR`). Always subtract the replaced ring and show penalized EHP.
- **Universal Augments:**
  - *Early/Mid:* `Perfect Iron Rune` (`+20%` local Phys / AR-EV-ES), `Perfect Desert/Glacial/Storm Rune` (`+22%` Res), `Perfect Body Rune` (`+90` Life), `Soul Core of Tacati` (`+13%` Chaos Res).
  - *Late/Chase:* **`Soul Core of Ticaba`** (`50%` reduced enemy Crit Dmg, Body, not Limit-1), **`Soul Core of Jiquani`** (`+5%` Life, Body), **`Idol of Sirrius`** (`+8%` AS, Gloves), **`Farrul's Rune of the Chase`** (`+5%` MS, Boots), **`Idol of Egrin`** (`+6%` dmg taken on Cursed, Helm), **`Saqawal's Rune of the Sky`** (`+15%` Extra Ele, Weapon), **`Fenumus' Rune of Agony`** (`+13%` Extra Chaos, Weapon), **`Jiquani's Soul Core of Severing`** (`+1` Strike Gems, Weapon).

---

## 7. Tree Parsing, Audits & Export Checklist

1. **Apply `class.overridePairs`** from `tree-1.0.0.json` *before* reading node stats or routing (starting notables differ per class).
2. **Combinatorial Nonlinear Tree Optimization & Legal Jewel Sockets:** Never rely on hand-picked notable lists or linear-weight greedy Steiner heuristics alone—run `tools/poe2_tree_optimizer.py` (multi-corridor seeding + exhaustive 1-add, 1-for-1 / 2-for-1 / 1-for-2 cluster swaps, exact backbone re-Steiner compression, small-node polish, and deterministic ILS ruin-and-recreate) directly against the build's real nonlinear DPS/EHP/sustain evaluator. Sort adjacency lists (`key=int`) for 100% determinism; assert **zero `isMastery`** nodes, a single connected component at every level `1..100` within legal passive caps (`119` regular + `8` Ascendancy), and **`>=` equipped Jewel Sockets actually allocated** (prefer highway-adjacent sockets).
3. **Strict Stat Isolation & Weapon Gating:** Exclude non-player actors (`Minions`, `Totems`, `Allies`, `Companions`, `Traps`, `Shades`) and strictly gate weapon-specific (`Two Handed Melee Weapons`, `One Handed Weapons`, `while Dual Wielding`) and conditional stats (`against Unique`, `while Blinded`, `in Stealth`, `on low life`) so 2H stats never leak into Dual-Wield builds and boss-only stats never leak into Clear DPS. Carry `Physical as Extra X` separately from all-damage `Extra X`, and check Keystones for conflicts (`Resonance`, Darkness vs Rage).
4. **Clean Exports (`poe.ninja`, PoB2, Solved Exile `.build` ONLY):**
   - **Exact Singular `Gem/` vs Plural `Gems/` IDs (CRITICAL FOR IN-GAME LOADING):** PoE2's `BaseItemTypes` mixes `Metadata/Items/Gem/` (e.g. `SkillGemShadowAssault`, `SupportGemConceal`, `SkillGemCyclone`, `SkillGemWarBanner`, `SkillGemBerserk`, `SupportGemRakiatasFlow`, `SupportGemRigwaldsFerocity`, `SupportGemVoranasSiege`, `SupportGemBurgeonTwo`, `SupportGemHeft`) and `Metadata/Items/Gems/`. Always extract exact `Metadata/Items/Gem(?:s)?/...` paths verbatim from PoE2DB `.txt` files—a single wrong `s` causes `Unrecognised skill` in-game load failures!
   - **Executable Modifiers & Per-Spec Choices in PoB2 XML:** Export **intrinsic gem levels & quality** (`Lv20`/`Lv21`, `20Q`) so PoB2 never double-counts `+Skill`/`+Q` gear/ascendancies; serialize **real executable augment modifier lines** (not `{crafted}Augment: <name>` comments!), real per-spec travel attribute / ascendancy choices, Weapon Set II (`Weapon 1 Swap`/`Weapon 2 Swap` + `useSecondWeaponSet="true"` when using Set II), and `<Sockets>` binding every equipped jewel.
   - **Schema & Tier Consistency in `.build` JSON (`poe2-build.schema.json`):** Validate with full Draft 2020-12 **`oneOf`** checking. Weapons live in `Weapon1` (Set I) or `Weapon2` (Set II) with `slot_x: 0` and `1` (never `"Offhand"`). Use tier-accurate `level_interval` hints when Late and Chase travel attribute selections differ.
   - Share via **`poe.ninja`** (`https://poe.ninja/poe2/pob/api/upload`), local **PoB2** `.xml`/`.pob2.txt`, and **Solved Exile `.build`** — omit `pobb.in`, `maxroll.gg`, and other viewers.
