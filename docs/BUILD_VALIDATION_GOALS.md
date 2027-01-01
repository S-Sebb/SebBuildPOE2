# Build optimization and validation goals

Generate ten stages each for MAA Sword and Chayula Dagger. All 20 stages must meet the user's build requirements and the [build principles](BUILD_PRINCIPLES.md). Players should be able to follow the exported instructions and sustain the intended rotations comfortably.

## Requirements

- Fix gameplay bugs in simulation, scoring, optimization and exports. Check [assumptions](ASSUMPTIONS.md) against the [project's evidence rules](../AGENTS.md). Use earlier Python results for comparison only.
- Let the optimizer search all legal equipment bases, uniques, active skills, supports and Lineage gems for the best build. Avoid hardcoded choices unless essential and justified.
- Investigate unexplained DPS drops across stages or against earlier builds, inflated damage and unusually high EHP paired with low damage.
- Require Eviscerate for MAA bossing in Late and Chase. Keep clear options open and evaluate whether sharing Eviscerate and Frenzy generation frees skill slots.
- Fix root causes, preserve performance and follow project and Blood coding practices.
- Generate validation builds separately. Leave committed build packs untouched until a dedicated publishing run.

## Audit cycle

1. Have five Astra agents independently hunt for bugs.
2. Have three to five Astra Medium agents fix all confirmed issues. The lead agent coordinates, integrates and verifies the work.
3. Generate all 20 stages from the updated optimizer.
4. Have six independent Astra agents review the generated builds, three per build. Check playability, build errors, simulation accuracy and the fairness of scoring and assumptions.
5. Correct the mechanics, metrics, pipeline or search logic as needed. Repeat the entire cycle autonomously.

**Finish only when all requirements are met, all 20 stages are validated and none of the eleven auditors finds a gameplay-affecting issue in the same full round.**
