# poe_import

Reads a PoB2 XML into one of our builds and simulates it:

```sh
sebbuild import build.xml            # summary
sebbuild import *.xml --json         # everything, with the full state
sebbuild import build.xml --out-dir back/   # also write it back as a PoB2 XML
sebbuild import *.xml --json --no-sim   # only read them, about 30 files a second
```

It reports three lists: what could not be carried over, every line, passive and support our
simulator gives no effect, and which of our stage rules the build breaks. The sheet is compared
with the `PlayerStat` values saved in the file, which include whatever buffs its author had on.

- Rolls, catalysts and weapon sets are read the way PoB2 reads them (`Classes/Item.lua`,
  `Modules/ItemTools.lua`).
- A Mageblood names its legacies without saying what they do. Their effects are added from
  `uniques_1.0.json`, scaled by the belt's own duplicate roll.
- Jewel lines are matched against the text our exporter writes, so a key we can write is a key
  we can read.
- A file does not say which skill is for bosses. Every damage skill is tried on every set it may
  use. Set numbers mean nothing in the game but something in our simulator, so those are tried too.

Not carried over: Charms 4 to 6, a third ring, Limbs, Coins, a second corruption on a jewel, jewels
inside gloves or weapons, and skills that are not in our data. When written back, PoB2 misses the
bonuses of Pale Sovereign's Demand (it counts tags we do not export) and of lines "per Socket
filled" (it counts rune names we do not export).
