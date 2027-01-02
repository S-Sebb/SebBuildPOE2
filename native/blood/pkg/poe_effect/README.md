# poe_effect

Developer tool. Checks that every rule in the game data changes the final numbers of
a build, through the public evaluator only. It knows nothing about parsers or the
simulator, so it works unchanged when their insides change. It is not part of the
CLI and costs normal evaluation nothing.

```sh
cd native/blood
blood build pkg/poe_effect --release --emit exe -o "$OUT/poe_effect"
# 1. Rules. One source takes 10 to 60 s, so run them side by side.
python3 pkg/poe_effect/effect.py --exe "$OUT/poe_effect" --work "$OUT/rules" --only supports results.json:7,10
# 2. A finished build. About 3 s for 10 stages. Exit status 2 means do not trust its DPS yet.
python3 pkg/poe_effect/winner.py --exe "$OUT/poe_effect" --work "$OUT/win" --rules "$OUT/rules/effects.json" results.json
# 3. One hit against PoB2, step by step, at the same moment of a fight.
python3 pkg/poe_effect/hits.py --exe "$OUT/poe_effect" --work "$OUT/hits" --xml pack.xml --moment rage=30 results.json 10 Eviscerate
# 4. Every item, line, augment, jewel and passive of a finished build against PoB2. About a minute for
# stages 7 to 10. Exit status 2 means an unexplained difference.
python3 pkg/poe_effect/versus_pob.py --exe "$OUT/poe_effect" --work "$OUT/versus" --xml pack.xml results.json
# 5. Data that is produced but never read.
python3 pkg/poe_effect/unread.py "$OUT/unread"
# 6. What top players use, and what the simulator makes of it. Needs the `sebbuild` CLI and a checkout
# of the public corpus. The import takes 20 s, the check half an hour the first time.
python3 -I pkg/poe_effect/public_builds.py import --cli "$OUT/sebbuild" --work "$OUT/public" corpus/
python3 -I pkg/poe_effect/public_builds.py learn --work "$OUT/public"
python3 -I pkg/poe_effect/public_builds.py check --work "$OUT/public" --cli "$OUT/sebbuild" --exe "$OUT/poe_effect" --ours results.json
```

`--only` takes `supports`, `cards` (active and Spirit gems), `flasks` (and charms),
`uniques`, `affixes` (also corrupted, desecrated, implicits, augments), `passives`.

## How a rule is tested

The rule is the only difference between two evaluations: a line, gem, item or node is
added to a state, or one statistic is deleted from a copy of the game data, which is
then loaded again. Contexts come from the rule: every skill a support fits, weapon
classes and skill kinds its text names, real links of saved builds. Supports and
augments are compared with an inert placebo in the same socket, because one more link
or Rune can matter by itself. Mana multipliers are tested as their own rules.

| Result | Meaning |
| --- | --- |
| `effect` | some result changed, in a plausible direction |
| `no_effect` | nothing changed in any suitable context |
| `wrong_direction` | a bonus only hurt, or a drawback only helped |
| `out_of_scope` | acts with a weapon the text excludes |
| `unexpected_metric` | changed only results the text does not mention |
| `no_context` | no suitable context found. Not a pass |
| `by_name` | code keyed by the gem's or item's name acts, so the line cannot be separated |
| `fixed_in_code`, `not_read` | a number on a gem card that changes nothing when altered. The first has the same number in code near the gem's name, which is a hint only |
| `rejected`, `grants_skill` | the evaluator refused the item; or the skill is tested as a gem |

`priority` 1 makes builds look stronger than they are, 2 is usable but gains nothing,
3 cannot be picked by the optimizer. `stored` names values that reached the resolved
stats: with `no_effect` the rule was lost after the parser, without it before.
Direction is judged from wording alone, and a gem's Spirit cost is not an effect. Read the line before believing a flag.

## What the winner check reports

It removes every item, line, augment, anoint, jewel, passive cluster, support and gem
in every stage and writes each one's share of boss, clear, Expedition and EHP to
`contributions.tsv`. `flags.txt` lists:

- `STOP`: a drawback line that costs nothing or helps, or a passive that acts on a
  weapon set without the weapon its text needs.
- `check`: one line, support or augment that gives over 25% of a result, or that rests
  on a rule `effect.py` flagged. Pass every `effects.json` with its own `--rules`.
- `note`: a drawback that cannot matter in this build, or a support that does nothing.

## Second opinions

Both are leads. The 1.0 datamine decides (`AGENTS.md`).

- The original Python evaluator: add `--questions q.json` to `effect.py`, then run
  `second_opinion.py`. A rule it applied and Blood does not was probably lost in the rewrite.
- PoB2: `pkg/poe_pobdiff` covers items, passives and Spirit gems, without DPS.

`versus_pob.py` takes the parts of a build away one at a time, linked supports included, and compares what each does to one hit, and to one Poison, Bleeding, Ignite and Shock from it, with PoB2. How Ailments overlap during the fight is not compared. Known differences on PoB2's side are listed at the top of the file, each with its reason, and printed when they apply.

## Public builds

The corpus is the [PoB Redux build corpus](https://github.com/pobredux/corpus-public), licensed
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Its files are untrusted and stay out of this
repository. Snapshots of one character count once, and a character that shares only the ascendancy
or only the weapon class counts for less.

- `learn` writes `data/reference/public_choices.json`: how often each passive, support, unique,
  augment and so on is used, and which are used together. It holds counts only, no characters. The
  search takes its order and some extra candidates from it (`poe_optimizer/public_ideas.blood`). The
  simulator alone decides whether one stays. Without the file the search does nothing extra.
- `check` simulates the 30 closest characters of each build, takes them apart like the winner check,
  and writes `findings.tsv`: popular lines we ignore, popular choices that are worth nothing or a
  loss, and popular choices that are worth something but that none of our results uses. Popularity
  is a lead, not a proof: a choice can be popular for reasons the simulator leaves out on purpose.
