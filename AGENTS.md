# SebBuildPOE2 Project Rules

## Game Information & Mechanics Verification (Mandatory)

1. **Never use model memory for Path of Exile 2 (PoE2 1.0+) game facts.** Do not guess or rely on prior training knowledge for item mods, unique reworks, skill scaling, quality vs. Gemling alternate quality, passive nodes, quest rewards, monster tables, or combat formulas.
2. **Follow strict source priority — consult a lower-priority source only after confirming higher-priority sources do not provide the needed information:**
   - **Priority 1 — Direct Game File Datamine (PoE2 1.0+):**
     - Local PoE2 1.0 datamine dumps (`data/poe2db_1.0/`, `data/tree-1.0.0.json`) and live `poe2db.tw` (direct datamine of PoE2 1.0+ game files for items, mods, skill/support gems, passives, quests, and keywords). In local `.txt` files, always read **both** the main stat block **and** the `Version history` (`1.0.0`+) section (a cached card can lag behind a 1.0.0 rework recorded in version history, e.g. `Hinekoras_Sight.txt:52-55`), and verify against live `poe2db.tw` if a local file is incomplete or ambiguous.
     - GGPK-extracted tables in upstream `PathOfBuilding-PoE2` (`dev`: `Data/Misc.lua`, `Data/Skills/*.lua`, `Data/Bases/*.lua`, `Data/ModItem.lua`, `Data/ModRunes.lua`, `Data/ModCharm.lua`, `TreeData/1_0/tree.lua`) when a raw table is absent from `data/poe2db_1.0/`. Hand-maintained `Data/Uniques/*.lua` is **not** a Priority 1 datamine source.
   - **Priority 2 — Official PoE2 1.0+ Patch Notes (`pathofexile.com`) & PoB2 `dev` Calculation Engine (`Modules/Calc*.lua`):**
     - Use only after confirming Priority 1 datamine files do not specify exact runtime formulas, calculation ordering, rounding rules (`CalcOffence.lua`, `CalcDefence.lua`, `CalcPerform.lua`, `CalcSetup.lua`, `CalcTools.lua`), or official 1.0+ rework wording. Never let hand-maintained `Data/Uniques/*.lua` override Priority 1 or official patch notes.
   - **Priority 3 — `poe2wiki.net`:**
     - Use **only** after confirming Priorities 1 and 2 do not contain the needed information (e.g., undocumented mechanical edge cases verified by in-game testing).
3. **Conflict resolution rule:** When sources disagree, the **higher-priority up-to-date PoE2 1.0+ source wins**. Before removing, overriding, or disputing an existing item/skill mechanic in the codebase, verify against Priority 1 (including `1.0.0`+ version history and live `poe2db.tw` if needed) and cite exact file/line or URL evidence.
4. **Code vs. documentation split:** Keep objective PoE2 1.0 mechanics, formulas, tables, and hard legality invariants in deterministic Python modules (`src/sebbuild_poe2/core/`) and tests; keep creative buildcraft judgment, trade-offs, and strategy in documentation without over-constraining exploration.
