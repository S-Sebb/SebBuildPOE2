# PoB2 0.27+ drops quest rewards saved by 0.26

PoB2 0.27.0 moved quest rewards from Config inputs to passive tree nodes (upstream PR #2970).
Nothing converts the old inputs, so a build saved by 0.26 or older silently loses them:
fixed rewards, which 0.26 switched on by default, and every chosen reward.
Checked on 0.28.0 and on `dev` at `fcd1c1804309` (2027-01-01). Not reported upstream.

Our exports are not affected: each `<Spec>` allocates the quest nodes and picks every
choice with a `<VariantOverride>`. Without that override a choice node has no stats.

Minimal case, loaded headless as a level 60 Monk with no gear or passives:

| PoB2 | Fire / Cold / Lightning | Spirit | Life |
|---|---|---|---|
| 0.26.0 | -50 / -45 / -50 | 100 | 809 |
| 0.28.0 | -60 / -60 / -60 | 0 | 750 |
| `dev` | -60 / -60 / -60 | 0 | 750 |

```xml
<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
	<Build level="60" targetVersion="0_1" className="Monk" ascendClassName="None" mainSocketGroup="1" viewMode="TREE"/>
	<Tree activeSpec="1"><Spec title="Default" treeVersion="1_0" classInternalId="10" ascendancyInternalId="" nodes=""/></Tree>
	<Items activeItemSet="1"><ItemSet id="1"/></Items>
	<Skills activeSkillSet="1"><SkillSet id="1"/></Skills>
	<Config activeConfigSet="1"><ConfigSet id="1" title="Default">
		<Input name="questAct 4Halls Of The DeadTasalio's Test" string="+5% to Cold Resistance"/>
		<Input name="questAct 4Eye of HinekoraTribal Medicine" string="30% increased Global Armour, Evasion and Energy Shield"/>
	</ConfigSet></Config>
</PathOfBuilding2>
```
