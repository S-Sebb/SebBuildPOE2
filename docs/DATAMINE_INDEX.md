# Game Data Index

Where the game data in this repository comes from and what it is for. How to use the sources is in [AGENTS.md](../AGENTS.md).

## Pages of poe2db.tw (`data/poe2db_1.0/*.txt`)

Saved pages of [poe2db.tw](https://poe2db.tw/us/), which is mined from the game files of 1.0 and 1.0.1. Each is named like its page: `Cyclone.txt`, `Greentusk.txt`. Read the stat block **and** the version history at its end. Pages used most often:

- [Keywords.txt](../data/poe2db_1.0/Keywords.txt): what every game term means.
- [Quest_us.txt](../data/poe2db_1.0/Quest_us.txt): campaign rewards.
- [Lineage_Supports.txt](../data/poe2db_1.0/Lineage_Supports.txt), [Rune.txt](../data/poe2db_1.0/Rune.txt), [Soul_Core.txt](../data/poe2db_1.0/Soul_Core.txt), [Idol.txt](../data/poe2db_1.0/Idol.txt).

`Impale_kw.txt` is the page of the keyword, `Impale.txt` that of the support.

## Tables the program loads (`data/poe2db_1.0/`)

| File | Content |
| --- | --- |
| `mods_json/` | Affixes by item class, jewels and desecrated affixes included |
| `bases_1.0.json`, `uniques_1.0.json`, `augments_1.0.json` | Item bases, uniques, runes and other augments |
| `supports_1.0.1.json`, `lineage_supports_1.0.json` | Support gems |
| `gem_quality_1.0.json`, `skill_parts_1.0.json` | Effects of gem quality, and the parts of each attack that deal damage. Made by `native/tools/gen_gem_quality.py` |
| `stat_descriptions_1.0.tsv` | The game's wording of every stat, made by `gen_stat_descriptions.py` |
| `line_tags_1.0.json` | Tags of affix lines, made by `gen_line_tags.py` |
| `crafted_mods_1.0.json`, `genesis_mods_1.0.json`, `bloodforged_mods_1.0.json` | Special affixes, made by `gen_crafted_mods.py`, `gen_genesis_mods.py` and `gen_bloodforged_mods.py` |
| `special_mods_1.0.json` | Desecrated, corrupted, Essence, flask, charm and jewel affixes |
| `timeless_passives_1.0.json` | What the seeds of timeless jewels give |
| `line_outcomes_1.0.json`, `support_outcomes_1.0.json` | Our own record of which lines the simulator counts, and why it leaves others out |
| `market_snapshot_1.0.json`, `special_variant_market_2026-12-16.json` | Prices |
| `zh_tw_dictionary_1.0.json` | Official names in Traditional Chinese |

Two files are for reading only, no program loads them: `special_currencies_1.0.json` (what Vaal cultivation, corruption and Orbs of Sacrifice can add) and `crafting_101_extras.json`.

## Other references (`data/reference/`)

- [tree-1.0.0.json](../data/reference/tree-1.0.0.json): the passive tree of 1.0.1, with anoint recipes and Ascendancies.
- [poe2db_tree_1.0_us.json](../data/reference/poe2db_tree_1.0_us.json): the text IDs of passives, needed for `.build` files.
- [poe2-build.schema.json](../data/reference/poe2-build.schema.json): the format of `.build` files.
- [patch_notes/](../data/reference/patch_notes/): the official notes of 1.0.0, 1.0.0b, 1.0.0c and 1.0.1.
- [pob2_gems.json](../data/reference/pob2_gems.json): every gem PoB2 knows, also written by `gen_gem_quality.py`. A test compares our Lineage supports with it.
- [public_choices.json](../data/reference/public_choices.json): how often public characters use each choice, counted by `native/blood/pkg/poe_effect/public_builds.py`. It only orders what the search tries and is no source for game facts.
