# SebBuildPOE2 Project Rules

## Game Information & Mechanics Verification (Mandatory)

1. **Never use model memory for Path of Exile 2 (PoE2 1.0+) game facts.** Do not guess or rely on prior training knowledge for item mods, unique reworks, skill scaling, quality vs. Gemling alternate quality, passive nodes, quest rewards, monster tables, or combat formulas.
2. **Always cross-verify across multiple trusted, up-to-date primary sources:**
   - **Local PoE2 1.0 datamine (`data/poe2db_1.0/` and `data/tree-1.0.0.json`):** Check **both** the main stat block **and** the `Version history` (`1.0.0`+) section of `.txt` files. A page's top card can lag behind a 1.0.0 rework recorded in its version history (for example, `Hinekoras_Sight.txt:52-55`).
   - **Upstream `PathOfBuildingCommunity/PathOfBuilding-PoE2` (`dev` branch):** Trusted for **combat formulas, calculation ordering, monster tables (`Misc.lua`), GGPK-extracted skill/gem data (`Data/Skills/*.lua`), and `TreeData/1_0/`**. Do **not** trust hand-maintained `Data/Uniques/*.lua` in isolation — always cross-check uniques against `data/poe2db_1.0/` and live PoE2DB.
   - **Live primary web sources (`poe2db.tw`, official `pathofexile.com` 1.0+ patch notes, `poe2wiki.net`):** Required tie-breaker whenever local datamines and PoB2 disagree, or whenever an item, skill, or mechanic was added or reworked in 1.0+.
3. **Conflict resolution rule:** Whenever two sources disagree — or before removing, overriding, or disputing an existing item/skill mechanic in the codebase — **verify against at least one additional primary source** (live `poe2db.tw` or official patch notes) and cite exact file/line or URL evidence before making changes or reporting findings.
4. **Code vs. documentation split:** Keep objective PoE2 1.0 mechanics, formulas, tables, and hard legality invariants in deterministic Python modules (`src/sebbuild_poe2/core/`) and tests; keep creative buildcraft judgment, trade-offs, and strategy in documentation without over-constraining exploration.
