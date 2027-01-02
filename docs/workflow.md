# Build optimization and validation goals

Generate ten stages each for MAA Sword and Chayula Dagger. All 20 stages must meet the limits enforced in code (`owner_limits.blood`, `specs.blood`) and the [build principles](BUILD_PRINCIPLES.md). Players should be able to follow the exported instructions and sustain the intended rotations comfortably.

## Requirements

- Follow `$orchestration` and global model rules.
- **Shared pipeline across archetypes:** MAA Sword and Chayula Dagger must reuse the same scripts, combat packs, and pipelines; their only differences should be skill limitations, starting tree location, and ascendancy limitations.
- **Ignore all ascendancy passive nodes other than Master at Arms (MAA) and Acolyte of Chayula accessible ones.**
- Fix gameplay bugs in simulation, scoring, optimization and exports. Check [assumptions](ASSUMPTIONS.md) against the [project's evidence rules](../AGENTS.md). Use earlier Python results for comparison only.
- Let the optimizer search all legal equipment bases, uniques, active skills, supports and Lineage gems for the best build. Avoid hardcoded choices unless essential and justified.
- Investigate unexplained DPS drops across stages or against earlier builds, inflated damage and unusually high EHP paired with low damage.
- Fix root causes, preserve performance and follow project and Blood coding practices.
- **Observe test time and build generation time after every wave.** If either test time or build time regresses after a wave, immediately spin out **5 additional parallel Helium High audit delegates** alongside ongoing work to investigate whether the regression is justified or can be optimized away.
- **Stream fixes immediately—never wait for an entire audit wave to finish.** As soon as bugs or problems come in from any delegate, immediately spin out fix delegates for them rather than stalling until every agent in the wave reports back.
- Periodically review the patterns of bugs and errors that have emerged and why they happened. Refactor components into stricter, better-defined structures closer to how PoE2's internal game engine models them—for example, representing skill gems as structured types/classes with explicit attributes such as gem level, quality, effects, and tags (`Attack`, `Spell`, `Strike`, `Slam`, etc.)—so whole classes of bugs mechanically cannot recur.
- Remove legacy code immediately once replacement rewrites are verified to work. Actively reduce the total number of lines agents must read and edit across the repository while preserving full functionality.
- Generate validation builds separately. Leave committed build packs untouched until a dedicated publishing run.

## Audit cycle

1. Have **40 Helium High** agents independently hunt for bugs across simulation, mechanics, scoring, optimization, and exports—as well as modeling bugs across equipments, modifiers, skill gems, support gems, Lineage support gems, unique equipments, Spirit skill gems, jewels, jewel modifiers, unique jewels, and passive tree nodes (ignoring ascendancy nodes outside Master at Arms and Acolyte of Chayula).
2. Have **25 Helium High** agents fix all confirmed issues. **Dispatch fix delegates immediately as findings arrive rather than waiting for the entire Step 1 wave to finish.** The lead agent coordinates, integrates, and verifies the work.
3. Generate all 20 stages from the updated optimizer, and render both **detailed passive tree graphs** and **per-stage skill choices** (active skills, Spirit skills, links, and weapon-set assignments) for inspection. Compare **test time** and **build generation time** against the previous wave; if either regressed, immediately launch **5 additional parallel Helium High audit delegates** in parallel to determine whether the regression is justified or can be optimized.
4. Run the build and playability audit wave with **26 independent Helium High** agents:
   - **20 stage auditors (1 per stage across all 20 stages):** Review the generated stage alongside its rendered passive tree graph and rendered skill choices. Check whether the passive tree and skill setups look clean and sensible rather than filled with garbage; check playability, build errors, simulation accuracy, and the fairness of scoring and assumptions; and audit whether the build actually feels good to play (for example, if Eviscerate requires Frenzy Charges to pop off, check whether charge generation is needed too frequently, takes too much time, or demands clunky multi-button sequences, and look for techniques to improve play feel).
   - **6 public-build sanity checkers (3 per archetype):** Inspect top public MAA Sword and top public Chayula Dagger builds—covering active skills, Spirit skills, uniques, equipment, supports, passive nodes, and jewels—and sanity-check our generated builds against them. Identify missing techniques, investigate why our optimizer is not picking obviously better choices, and pinpoint the bugs or search-algorithm gaps to fix so the optimizer discovers them automatically.
5. **As soon as findings arrive from Step 4, immediately dispatch delegates to fix them—do not wait for the entire wave to complete.** Correct the mechanics, metrics, pipeline, data structures, or search logic as needed (plus any unjustified test/build-time regressions), and periodically perform structural refactors and legacy cleanup based on recurring bug patterns. Repeat the entire cycle autonomously.

**Finish only when all requirements are met, all 20 stages are validated, test/build-time regressions are resolved or justified, and none of the 66 auditors (40 bug-hunters, 20 per-stage reviewers, and 6 public-build sanity checkers) finds a gameplay-affecting issue or missed optimization gap in the same full round.**
