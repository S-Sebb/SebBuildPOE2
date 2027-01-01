# poe_pobdiff

Developer tool. Applies one change at a time to a saved stage, evaluates each
variant with our simulator and with headless PoB2, and lists where they differ.
It changes nothing in the optimizer and is not part of the CLI or test suite.

Each variant is judged by its change from a reference, so one baseline offset is
reported once:

| Variation | Compared with |
| --- | --- |
| uniques, flask and charm bases | the saved stage |
| rare affixes (top tier, max roll), augments | an empty item in the same slot |
| Spirit gems, their quality and reservation supports | the stage without Spirit skills |
| passive nodes (notables within 3 steps, keystones within 7) | the path before that node |

Affixes and augments whose text differs only in numbers are tested once per item group.

```sh
# Needs the PoB2 environment used by exports: SEBBUILD_POB2_SRC, SEBBUILD_LUAJIT,
# LD_LIBRARY_PATH, LUA_CPATH and SEBBUILD_SCRATCH_DIR. Keep PoB2's src on a local
# disk. Loading it from the NAS takes about 40 s per process.
cd native/blood
blood build pkg/poe_pobdiff --release --emit exe -o "$OUT/pobdiff"
"$OUT/pobdiff" "$REPO" results.json 10 "$OUT/run" 0 1 base      # baseline only
seq 0 7 | xargs -P 8 -I{} "$OUT/pobdiff" "$REPO" results.json 10 "$OUT/run" {} 8
python3 pkg/poe_pobdiff/report.py "$OUT/run"
```

After a simulator change, give the earlier run instead of `base`. PoB2 is skipped
for every build whose export did not change, so a stage takes seconds:

```sh
seq 0 7 | xargs -P 8 -I{} "$OUT/pobdiff" "$REPO" results.json 10 "$OUT/after" {} 8 "$OUT/run"
```

One stage is about 1,000 to 1,300 variants. Finished PoB2 batches are kept, so
rerunning the same command resumes. Use a new output directory after changing code.
Outputs: `summary.txt`, `mismatches.tsv`, `legality.tsv` and `skipped.txt`.

Reading the results:

- `favourable = YES` means our simulator is kinder than PoB2.
- `pob_unparsed` lists lines PoB2 did not understand. Its value is then no evidence.
- PoB2 is not authoritative. Settle each difference with the 1.0 datamine (`AGENTS.md`).
- PoB2 always uses a level 82 Pinnacle boss. Our campaign EHP uses the stage level,
  so absolute campaign EHP differs by definition.
- `Req*` shows PoB2's highest requirement over all gems and both weapon sets, ours
  per set. `legality.tsv` is the better comparison.
- Rotation DPS is deliberately not compared.
- `POBDIFF_FULL=1` turns off the PoB2 shortcuts, to confirm they change nothing.
