# Build Principles

Only what code cannot check. The limits the owner confirmed are in [`owner_limits.blood`](../native/blood/pkg/poe_types/owner_limits.blood), which search, simulator and audits read. Nobody adds, changes or removes one without asking the owner. What it does not forbid is allowed.

- **The optimizer decides.** Nobody picks skills, supports, passives, gear, mods, jewels, runes or anoints for a build. Look at finished builds to find problems, fix the cause in the search, the simulator or the data, and let the optimizer find the better build. A name in search code may describe a game rule, but never decide what is tried, preferred, kept or skipped.
- **One pipeline for every build.** Builds differ only in their skill limits, start on the passive tree, ascendancy limits, weapon classes, language and file names, all in `poe_specs/specs.blood`. Code never branches on a build's name.
- **No fixed reserve of any resource.** Judge a build by how it works. What the simulator does not cover must be reported, never assumed fine.
- **Judge a finished build like its player.** Look for damage that drops from one stage to the next, very high EHP with low damage, many buttons, and gear nobody can buy.
- **A guide tells players only what the build planner does not show**, in the build's language and without simulator words.
- **`builds/` changes only in a run meant for publishing.**
