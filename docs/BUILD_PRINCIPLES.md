# Path of Exile 2 (1.0.0) — Global Build Design Principles

> **SebBuildPOE2 Project Version:** `v0.1.0` · **Target Game:** Path of Exile 2 `1.0`

An archetype-agnostic playbook for theorycrafting, auditing, optimizing, and exporting Path of Exile 2 **1.0.0** builds. Every rule here applies globally across all classes, weapons, and skills, backed by 1.0.0 GGPK datamines (`data/poe2db_1.0/`), verbatim patch notes (`data/reference/patch_notes/Version_1.0.0.txt`), and PoB2 `v0.25.0` formulas.

- **Global Modeling Assumptions & Rationale:** See [ASSUMPTIONS.md](ASSUMPTIONS.md) for every shared monster benchmark, defense/EHP, hit/evade, leech, curse, and economy assumption used by the simulators.
- **Build-Specific Principles & Assumptions:** Each build pack defines its own scoped mechanics, floors, label standards, and skill/rotation assumptions in `builds/<build_id>/PRINCIPLES.md` (e.g. [builds/invoker_dagger_en/PRINCIPLES.md](../builds/invoker_dagger_en/PRINCIPLES.md), [builds/maa_sword_zh_tw/PRINCIPLES.md](../builds/maa_sword_zh_tw/PRINCIPLES.md)).

---

## 1. Playability Over Paper PoB

1. **Protect Area of Effect & Coverage (`No Hit = 0 DPS`):** Never default to `Concentrated Area` (`50% less AoE` ≈ `71%` radius) on skills that miss moving bosses or feel cramped in maps. Prefer AoE-preserving supports (`Magnified Area I/II`, `Vorana's Siege`) and verify support Category exclusivity before pairing.
2. **Respect Movement Speed & Mobility:** Body Armours (`-3%` EV/ES/EV-ES, `-4%` AR/EV, `-5%` AR) and Shields (`-1.5%`–`-3%`) silently cut Movement Speed. Always track **net** walking MS; if a build lacks `Blink` or a frequent movement skill, prioritize `35%` MS boots, `Farrul's Rune of the Chase`, tree MS, or `Mageblood` `Quicksilver`.
3. **Classes Aren't Locked to Weapons or Skills:** Always compare cross-class ascendancies—defensive, Spirit, resistance-bypass, or crit ascendancies often outperform the "thematic" class.
4. **Usage-Frequency Mana (and Life) Sustain Math:** Never judge sustain by single-cast tooltip cost or peak burst cost alone. Compute **usage-frequency-weighted** spend per second across the real rotation ($\sum_i \text{cost}_i \cdot f_i$, including triggered skill proc costs, channelling attack-speed-scaled costs, and self-drain buffs) and audit it over a discrete-event timeline against actual recovery (`passive regen + single-instance leech + constant flask + on-kill recovery`). Require zero OOM/self-kill events and explicit safety headroom.
   - **Mana Is a Feasibility Constraint, Not an Objective:** Allocate mana nodes, cost-efficiency passives, or `Efficiency I/II` / `Clarity I/II` only when mathematical expected recovery falls short of expected spend—never detour across travel nodes to chase surplus mana once sustain is met.
   - **Hands-Free Mapping Default:** **`Lavianga's Spirits`** (`Gargantuan Mana Flask` — *"cannot be Used but applies its Effect constantly"*, evaluated at median `75%` reduced roll = `27.75` base Mana/s at `20%Q`, `33.3` at max `70%` roll) + `Mana Regen` / `Leech` / `Mana on Kill`.
   - **Heavy Boss Swap (1 Pre-Boss Tap):** **`Melting Maelstrom`** (`Ultimate Mana Flask` — `124 Mana/s` at `20%Q` for `9.0–10.5s`, not removed at full mana), or trim cost with `Efficiency II` / cost-efficiency augments.
5. **Model Real Setup Time:** Light 1–2 button boss openers are strong when the payoff is large, provided you model exact cast/attack times, non-overlapping action windows, activation delays (e.g., Curses), strict buff durations, and recast overhead.
6. **Campaign Progression = Offense First, Pivot Defense Later (Acts 1–5):** Never front-load endgame defensive wheels or scaling Ascendancies that require endgame gear thresholds during Acts 1–5. Rush raw Attack/Weapon/Crit/Speed/Spell damage nodes along one tight corridor and immediate damage Ascendancies first; pivot into endgame defensive layers in Act 6 / Early Maps. Upgrade the weapon base + `2× Iron Runes` (or equivalent flat elemental/caster bases) every Act.
7. **Honest State-Tracked Conditional Evaluation:** Never grant `100%` uptime to conditional modifiers (`against Blinded`, `against Frozen`, `on Low Life`, `while in Stealth`, distance-scaled supports, `Open Weakness`, `Intimidate`, `Shock`, `Withered`, `Critical Weakness`). Either simulate exact state transitions and durations in the discrete-event timeline or compute an explicit expected-value multiplier ($E[\text{mult}] = 1 + p_{\text{active}} \cdot \text{bonus}$), and document **every** assumption and its rationale in [ASSUMPTIONS.md](ASSUMPTIONS.md) or the build's `PRINCIPLES.md`.

---

## 2. Budget Tiers, Literal Item Realism & Price-Evaluated Jewel Gating

| Tier | Gear Standard |
|---|---|
| **League-Start / Early Maps** | Self-found / cheap bases (`req_lv <= 75`), 1-socket weapons, basic Runes (`Greater`/`Perfect` Iron, Res, Body), `Lv17` gems, `0` Lineage Supports, `2×` 2-mod rare jewels. |
| **Mid Endgame (`2–6 Div`)** | Lv80 endgame bases (`req_lv <= 85`), realistic T2/T3 rolls, `Lv19` gems, `0` Lineage Supports, `2×` 3-mod rare jewels, accessible build-enabling uniques. |
| **Late Endgame (`10–25 Div`)** | Lv80 endgame bases (`req_lv <= 92`), T2/T3 rolls, 1-socket rare weapons, `Lv20` base gems, affordable Lineage Supports, `2×` 3-mod rare jewels, standard Augments. |
| **Chase (`500+ Div`)** | True T0 items (`Mageblood` alone is 400+ Div), **`Prism of Belief (+2)`** (`+3` is mirror stretch), **T1-low / T2-mid-high** rolls (e.g., `40%` Mageblood duplicate roll, `36%` Ming's Heart—never all max-rolls), `Lv21` corrupted gems, Chase Lineage Supports, Soul Cores / Ancient Augments / Vaal enchants. |

- **Single-Source Literal Items:** Define every equipped item once with legal **`<=3` Prefixes / `<=3` Suffixes** verified against `data/poe2db_1.0/mods_json/` and derive both simulator inputs and PoB2 XML from those exact items.
- **Exact Minimum `Item Level:`:** Never leave items at `ilvl 99`. Match the real tier requirement (`ilvl 76–82` for endgame weapons/armour/jewelry; `ilvl 82` for T1 `35%` MS boots, T1 `%Phys`, and T1 `41–45%` Res; `ilvl 81` for T1 `24–27%` Chaos Res `of Bameth`).
- **Price-Evaluated Unique & Time-Lost Jewel Tier Gating:** Cap Rare `Emerald`/`Sapphire`/`Ruby` jewels at **3 ideal mods** (2 mods in Early Maps; never 4-mod ideal rares or rolled Rare Diamonds). Gate every Unique and Time-Lost jewel (`Prism of Belief`, `Controlled Metamorphosis`, `From Nothing`, `Flesh Crucible`, Time-Lost radius jewels) strictly by real market tier and **value per Divine** against a realistic rare jewel + socket travel cost. Never slot multi-dozen-Divine Unique or Time-Lost jewels into Early or Mid tiers, and never assume perfect rolls or mirror-tier `+3` Prisms.
- **Use All 7 Augment Sockets:** `2×` 1H (or `2×` 2H) + `2×` Body + `1×` Helm + `1×` Gloves + `1×` Boots—basic Runes are practically free by early maps. Enforce `Limited to: 1` strictly across all equipped items.

---

## 3. Core PoE2 1.0 Damage, Crit, Sustain & Gem Rules

- **5-Type Pipeline (`CalcOffence.lua`):**
  1. **Base Weapon + Global Flat × Skill AD%:** On weapons, socketed `%Phys` Runes are **additive** with local `%Phys`, while **`20% Quality` is multiplicative (`×1.20`)**.
  2. **Conversion Happens Before `% inc`, `% more`, and `Phys as Extra X`:** Converted/Extra damage does **not** double-dip `% increased` from both source and final types in PoE2—it scales only with its **final** type (plus generic modifiers). `Gain % of Physical as Extra X` uses **post-conversion** Physical (`0` if `100%` converted).
  3. **Additive `% increased` → Multiplicative `% more`:** Watch support downsides (e.g., `Brutality II` `50% less Elemental`, `Rakiata's Flow` Empowered-only in 1.0).
  4. **Monster Res & Damage Taken:** `Damage Taken` debuffs (`Withered`, `Intimidate`, `Shock`, `Idol of Egrin`) stack **additively** with each other, never multiplicatively.
- **Accuracy, Crit & 1.0 Tree Reality:**
  - **Almost Zero `% Increased Crit Chance` on the 1.0 Tree:** Passive crit wheels in 1.0 scale `Critical Damage Bonus` almost exclusively. Crit Chance comes from local weapon crit, gear suffixes, `Mageblood` Diamond, ascendancy mechanics (excess hit-to-crit or forced crits), `Hinekora's Sight`, or `Pinpoint Critical`.
  - Raw Hit Chance $= \text{round}\!\left(100 \times \frac{1.25 \cdot \text{Acc}}{\text{Acc} + 0.3 \cdot \text{EnemyEV}}\right)$ — hard-capped at **`125%`** (excess hit chance $\le 25\%$).
  - **`Critical Weakness` (1.0):** `+1%` **total** Crit Chance per stack (max 10 = `+10%`, `8s`, added *after* `% increased Crit`)—only count stacks actually generated by the rotation.
  - **`Inevitable Critical Hits` (1.0 Nerf):** Rerolls missed crits with **`50% less Critical Damage Bonus` per miss** → expected crit multiplier $= 1 + \text{CDB} \cdot \frac{2p}{1+p}$. Still guarantees 100% crit triggers and crit-gated resistance bypass.
- **Sustain, Armour Break & Skill Cost Mechanics (1.0):**
  - **PoE2 1.0 Life / Mana Leech (`Keywords.txt:412-422`):** Recovers over `1.0s`, **caps per-hit leech source at `40,000` total damage** (preserving damage-type ratios), allows only a **single active Leech instance at a time**, ends immediately at Full Life/Mana, and is reduced by Monster Leech Resistance (`~80%` maps, `~90%` Pinnacle Boss).
  - **Channelling Cost Scaling:** Always check channelling skill text for *"Modifiers to Attack speed also affect this skill's cost"*—scale per-second Mana/Life cost by the **full** effective Attack Speed multiplier (gear, tree, supports, temporary speed buffs) before verifying sustain.
  - **Armour Break & `Fully Broken Armour` (`Version_1.0.0.txt:921`, `Keywords.txt:1764`):** Lasts `15s` on monsters, grants **`+25%` increased Physical Damage taken** (or all hit damage with specific ascendancy overrides, plus breaking below 0 capped by enemy base Armour). Track real target Armour pool and cumulative break rather than arbitrary hit counts.
  - **`Open Weakness` (`Keywords.txt:3752-3762`):** Grants `20% more damage` natively (scalable by ascendancy modifiers) while enemy HP lies inside revealed random segments covering `45%` of Maximum Life.
- **Gem Levels, Quality & Triggers:**
  - Respect character-level requirements on unmodified gems: **Lv13 @ 52**, **Lv17 @ 72**, **Lv19 @ 84**, **Lv20 @ 90**, **Lv21** corrupted (`@ 90`). Apply `+Skill Levels` strictly to matching tags (e.g., `+Melee` $\neq$ Curses/Warcries/Spells/Buffs).
  - Always check **`20% Quality`** (often changes core mechanics, AoE, costs, or Reservation Efficiency) and keep Ascendancy-granted skills at `0%Q` unless quality is obtainable.
  - **Triggers (`CoC`, etc.):** Energy gain and cooldowns are tightly bounded; never assume free high-frequency procs or that multi-projectile/AoE triggers all hit a single boss.

---

## 4. Defense, Attributes, Resistances & Spirit

- **Honest Static Max Hits + PoB2 Mixed EHP:**
  - Report **Phys / Ele / Chaos Max Hits** at **`0%` Evade, `0%` Block, `0%` Deflect, `0` temporary Guard/Ward/Overflow stacks** (report temporary Guard, Ward, or Overflow states separately).
  - Report **Mixed EHP (`Normal / Unlucky / Very Unlucky`)** following PoB2 (`not_hit = 0.75 × Evade`, Unlucky `^2`, Very Unlucky `^4`).
  - **Core formulas (`CalcDefence.lua`):** Chaos deals **`2×` damage to ES** ($\text{Pool}_{\text{Chaos}} = \text{Life} + \text{ES}/2$); Armour $\text{PDR} = \min(0.90, \text{AR} / (\text{AR} + 10 \cdot \text{Hit}))$ applies *after* Phys-taken-as-Ele shifting (and *after* Ele Res for Armour-applies-to-Ele); Evasion caps at `95%`; Deflection prevents `40%` base (`+tree`).
- **Real Attributes & Resistances:**
  - Derive `Str / Dex / Int` strictly from class base + allocated tree nodes + literal gear suffixes, asserting every item, active gem, and global support attribute pool (`+5` per matching support color) requirement is met across **every** active Weapon Set.
  - Derive resistances from literal gear + tree minus the real campaign/Atlas penalty (`-45%` entering Early Maps pre-Vorana's Boon; `-40%` Mid/Late/Chase), capped at **`75%`** unless `+Max Res` is explicitly equipped/allocated.
- **Exact Host-Grouped Spirit (`CalcDefence.lua`):**
  $$\text{Spirit} = \text{round}\!\left(\frac{(\text{Base} + \sum\text{LinkedSupportSpirit}) \times \text{ReservationMults}}{1 + \text{TreeResEff} + \text{Gem20QResEff}}\right)$$
  Always sum linked supports that add flat `Additional Reservation` (e.g., `Clarity II` `+20`, `Precision I` `+10`, `Vitality II` `+40`) with their host **before** multiplying only by explicit **`Reservation Multiplier`s** (`Dialla's Desire` `0.90×`, `A Solid Plan` `0.50×`) — ordinary support **`Cost Multiplier`s** (e.g., `Prolonged Duration II`, `Brutality II`, `Heft`, `Magnified Area II`) do **not** scale Spirit reservation in PoE2 1.0. Divide by Reservation Efficiency and round once per host (`floor(x + 0.5)`).

---

## 5. Endgame Monster Benchmarks (1.0.0)

- **Max Pinnacle Tier is Tier 3** (`i am boss of tier [3]` — there is no T4 Pinnacle in 1.0).
- Never judge a build on `0%`-res dummies alone—benchmark all three profiles (full parameters and rationales in [ASSUMPTIONS.md](ASSUMPTIONS.md)):
  1. **Clear / Map Trash:** `8% PDR / 0% Ele / 0% Chaos` (unbuffed map loop, `0%` boss-only modifiers).
  2. **Standard Endgame Boss (`Std 50/30`):** `12% PDR / 50% Ele / 30% Chaos`.
  3. **High-Res / Juiced Expedition (`Exp 75/50`):** `20% PDR / 75% Ele / 50% Chaos`.
- **Curses on Bosses:** Because `Curse.txt` lists differing rarity/unique penalties, state a conservative baseline (`50%` Curse penalty on Pinnacle Bosses) and verify sensitivity across penalty tiers.

---

## 6. Universal 1.0 Uniques & Augments Quick-Ref

- **`Mageblood` (1.0 Utility Belt, Chase Only):** Grants 4 `Mage's Legacies`; `(25–50)%` increased effect **per duplicate Legacy** (only 1 instance of each applies). At a realistic `40%` roll: `2+1+1` = **`1.4×`** on 3 Legacies; `2+2` or `3+1` = **`1.8×`** on 2 Legacies. Standouts: `Silver` (`+30%` Skill Speed), `Diamond` (`+75%` Crit), `Quicksilver` (`+30%` MS), `Jade`/`Granite` (`+2,000` flat EV/AR), `Bismuth`/`Amethyst` (`+45%` All Ele/Chaos Res), `Ruby/Sapphire/Topaz` (`+60%` Res, `+5%` Max Res).
- **`Ming's Heart`:** `30–40%` Extra Chaos (realistic `36%`), `-20%` Max Life (additive with `%Life`), `-30%` Global Defences (additive with `%EV/ES/AR`). Always subtract the replaced ring and show penalized EHP.
- **Universal Augments:**
  - *Early/Mid:* `Greater`/`Perfect Iron Rune` (`+18%`/`+20%` local Phys or AR/EV/ES), `Perfect Desert/Glacial/Storm Rune` (`+22%` Res), `Greater`/`Perfect Body Rune` (`+75`/`+90` Life), `Soul Core of Tacati` (`+13%` Chaos Res).
  - *Late/Chase:* **`Soul Core of Ticaba`** (`50%` reduced enemy Crit Dmg, Body, Limited-1), **`Soul Core of Jiquani`** (`+5%` Life, Body), **`Idol of Sirrius`** (`+8%` AS, Gloves, Limited-1), **`Farrul's Rune of the Chase`** (`+5%` MS, Boots, Limited-1), **`Idol of Egrin`** (`+6%` dmg taken on Cursed, Helm), **`Saqawal's Rune of the Sky`** (`+15%` Extra Ele, Weapon, Limited-1), **`Fenumus' Rune of Agony`** (`+13%` Extra Chaos, Weapon, Limited-1), **`Jiquani's Soul Core of Severing`** (`+1` Strike Gems, Weapon, Limited-1), **`Rune of Renown`** (`+50%` Glory generation, Gloves, Limited-1).

---

## 7. Tree Parsing, Audits, BuildPlanner Standards & Export Checklist

1. **Apply `class.overridePairs`** from `data/reference/tree-1.0.0.json` *before* reading node stats or routing (starting notables differ per class).
2. **Combinatorial Nonlinear Tree Optimization & Legal Jewel Sockets:** Never rely on hand-picked notable lists or linear-weight greedy Steiner heuristics alone—run `sebbuild_poe2.core.tree_graph.PassiveTreeOptimizer` (multi-corridor seeding + exhaustive 1-add, 1-for-1 / 2-for-1 / 1-for-2 cluster swaps, exact backbone re-Steiner compression, small-node polish, and deterministic ILS ruin-and-recreate) directly against the build's real nonlinear DPS/EHP/sustain evaluator. Sort adjacency lists (`key=int`) for 100% determinism; assert **zero `isMastery`** nodes, a single connected component at every stage within legal passive caps (`119` regular + `8` Ascendancy, plus any Ascendancy passive-point grants), and **`>=` equipped Jewel Sockets actually allocated**.
3. **Strict Stat Isolation & Weapon Gating:** Exclude non-player actors (`Minions`, `Totems`, `Allies`, `Companions`, `Traps`) and strictly gate weapon-specific (`Two Handed Melee Weapons`, `One Handed Weapons`, `while Dual Wielding`), slot-scoped (`from Equipped Body Armour`, `from Equipped Helmet`), and conditional stats (`against Unique`, `while Blinded`, `in Stealth`, `on Low Life`) so mismatched weapon stats never leak and boss-only stats never leak into Clear DPS. Carry `Physical as Extra X` separately from all-damage `Extra X`, and verify Keystones for conflicts (e.g., `Resonance`, Darkness vs Rage).
4. **Clean BuildPlanner Labels & No Patronizing UI Tutorials:**
   - **Clean Official Labels:** Every `.build` stage title, skill name, item base, unique name, and passive note must use clean, official PoE2DB terminology in the pack's target language—never leak internal script versions, debug codes, or mixed-language words into user-facing descriptions.
   - **No Patronizing UI Tutorials:** Write concise, actionable gameplay, rotation, gearing, and progression notes only. Never spend tooltip/description lines teaching basic UI mechanics (how to open menus, socket gems, click flasks, or hover tooltips).
   - **No Truncated Gear or Empty Supports:** Emit every resistance/key affix line on rare gear (never slice affix lists with `[:6]` if that drops resistances) and ensure every active skill has legal, non-empty supports where applicable.
5. **Clean Exports (`poe.ninja`, PoB2, Solved Exile `.build` ONLY):**
   - **Exact Singular `Gem/` vs Plural `Gems/` IDs (CRITICAL FOR IN-GAME LOADING):** PoE2's `BaseItemTypes` mixes `Metadata/Items/Gem/` and `Metadata/Items/Gems/` across both Skill Gems and Support Gems. Always extract exact `Metadata/Items/Gem(?:s)?/...` paths programmatically and verbatim from `data/poe2db_1.0/*.txt`—a single wrong `s` causes `Unrecognised skill` in-game load failures.
   - **Executable Modifiers & Per-Spec Choices in PoB2 XML:** Export **intrinsic gem levels & quality** (`Lv17–Lv21`, `20Q`) so PoB2 never double-counts `+Skill`/`+Q` gear or ascendancies; serialize **real executable augment modifier lines** (not `{crafted}Augment: <name>` comments), real per-spec travel attribute / ascendancy choices, Weapon Set II (`Weapon 1 Swap`/`Weapon 2 Swap` + `useSecondWeaponSet="true"` when using Set II), and `<Sockets>` binding every equipped jewel.
   - **Schema & Tier Consistency in `.build` JSON (`data/reference/poe2-build.schema.json`):** Validate with full Draft 2020-12 **`oneOf`** checking. Weapons live in `Weapon1` (Set I) or `Weapon2` (Set II) with `slot_x: 0` and `1` (never `"Offhand"`). Use tier-accurate `level_interval` hints when stage travel attribute selections differ.
   - Share via **`poe.ninja`** (`https://poe.ninja/poe2/pob/api/upload`), local **PoB2** `.xml`/`.pob2.txt`, and **Solved Exile `.build`** — omit `pobb.in`, `maxroll.gg`, and other viewers.
