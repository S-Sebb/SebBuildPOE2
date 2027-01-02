#!/usr/bin/env python3
"""Write data/poe2db_1.0/gem_quality_1.0.json: what 1% quality gives each skill gem,
data/poe2db_1.0/skill_parts_1.0.json: the parts of each attack that deal damage,
and data/reference/pob2_gems.json: every gem PoB2 knows, by the end of its game id.

  gen_gem_quality.py POB2_SRC

Reads the GGPK-extracted skill tables of PathOfBuilding-PoE2 (Data/Skills). A gem's
card also shows alternate quality lines, which only Advanced Thaumaturgy (node 14429)
uses. They are left out here.
"""

import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
# How long each strike of a combo takes, in attacks at the skill's own speed. The tables
# of PoB2 leave these parts out. https://poe2db.tw/us/Perforate (1.0.1) shows them as
# "Hidden": the second strike is 150% faster and the final one 15% slower. Dual Wielding,
# the second strike is two such attacks, one with each weapon.
PERFORATE = {
    "strike_times": [1, 0.4, 1.1765],
    "dual_wield_strike_times": [1, 0.8, 1.1765],
}
FILES = ("act_dex.lua", "act_int.lua", "act_str.lua", "other.lua")


def stats(block, key):
    m = re.search(rf"\n\t{key} = \{{\n(.*?)\n\t\}},", block, re.DOTALL)
    found = re.findall(r'\{ "([^"]+)", (-?[\d.]+)', m[1]) if m else []
    return [[s, float(v)] for s, v in found if not s.startswith("dummy_")]


def by_level(text, stat):
    """A stat's value at each gem level. One value if it never changes, none if absent."""
    constant = re.search(rf'"{re.escape(stat)}", (-?[\d.]+) \}}', text)
    if constant:
        return [float(constant[1])]
    names = re.search(r"\n\t\t\tstats = \{\n(.*?)\n\t\t\t\},", text, re.DOTALL)
    names = re.findall(r'"([^"]+)"', names[1]) if names else []
    if stat not in names:
        return []
    at = names.index(stat)
    rows = re.findall(r"\n\t\t\t\t\[\d+\] = \{ ([^\n]*)", text)
    rows = [re.split(r"statInterpolation|actorLevel", r)[0] for r in rows]
    return [float(re.findall(r"-?[\d.]+", r)[at]) for r in rows]


def projectiles(text, description):
    """How an attack's projectiles leave, and what each may hit."""
    out = {"count": by_level(text, "base_number_of_projectiles") or [1.0]}
    chains = by_level(
        text,
        "number_of_additional_chains_to_add_after_hitting_the_first_poisoned_target",
    )
    if chains:
        out["chains_if_poisoned"] = chains
    for key, stat in (
        ("spread", "total_projectile_spread_angle_override"),
        (
            "dual_wield_more",
            "active_skill_projectile_count_+%_final_while_dual_wielding",
        ),
        ("per_darkness", "num_additional_projectiles_per_darkness_consumed"),
    ):
        value = by_level(text, stat)
        if value:
            out[key] = value[0]
    # A blast around the target the projectile is lodged in, in tenths of a metre.
    if "explode" in description:
        out["blast"] = by_level(text, "active_skill_base_area_of_effect_radius")[0]
        out["blast_if_poisoned"] = (
            by_level(text, "pestilent_volley_explosion_radius_+_if_target_poisoned")
            or [0.0]
        )[0]
    if "in a spiral around you" in description:
        out["spread"] = 360.0
    if '"projectiles_can_shotgun"' in text or "can hit the same target" in description:
        out["same_target"] = True
    if '"base_projectiles_cannot_chain"' in text:
        out["cannot_chain"] = True
    if "Spreads that target's" in description:
        out["spreads_poison"] = True
    return out


def parts(block):
    """Each damaging part: does it deal Area Damage, and what changes while Dual Wielding."""
    out = []
    description = (re.search(r'\n\tdescription = "([^"]*)"', block) or ["", ""])[1]
    for text in re.split(r"\n\t\t\[\d+\] = \{\n\t\t\tlabel = ", block)[1:]:
        has = lambda stat, text=text: f'"{stat}"' in text
        amount = lambda stat, text=text: float(
            (re.search(rf'"{re.escape(stat)}", (-?[\d.]+)', text) or [0, 0])[1]
        )
        if has("base_deal_no_damage"):
            continue
        part = {
            "part": re.match(r'"([^"]*)"', text)[1],
            "area_damage": has("is_area_damage"),
        }
        if has("display_skill_hits_with_both_weapons_when_dual_wielding"):
            part["both_weapons_hit"] = True
        for key, stat in (
            ("dual_wield_damage", "active_skill_damage_+%_final_while_dual_wielding"),
            ("move_speed", "movement_speed_+%_final_while_performing_action"),
            ("more_speed", "supplementary_stat_container_attack_speed_+%_final"),
            (
                "dual_wield_speed",
                "active_skill_attack_speed_+%_final_while_dual_wielding",
            ),
            # This one brings the second weapon with it.
            (
                "ambush_dual_wield_damage",
                "active_skill_damage_+%_final_while_dual_wielding_when_ambushing",
            ),
        ):
            if amount(stat):
                part[key] = amount(stat)
        # 23: the second and third strike of the combo.
        steps = amount("display_attack_X_hits_with_both_weapons_while_dual_wielding")
        if steps:
            part["both_weapons_steps"] = str(int(steps))
        extra = amount("display_hits_X_additional_times_while_dual_wielding")
        if extra:
            part["dual_wield_extra_hits"] = int(extra)
        # The stat text of the chains (cobra_lash.lua:35) ends in "Cannot otherwise inflict Poison".
        if has("cannot_poison") or has(
            "number_of_additional_chains_to_add_after_hitting_the_first_poisoned_target"
        ):
            part["cannot_poison"] = True
        # Only daggers throw attacks that these builds can use.
        if not out and '["Dagger"] = true' in block and has("base_is_projectile"):
            part["volley"] = projectiles(text, description)
        out.append(part)
        # The final strike of a combo is a part of its own.
        if has("is_final_strike") and part.get("more_speed"):
            out[0]["strike_times"] = [
                1,
                1,
                round(1 / (1 + part["more_speed"] / 100), 4),
            ]
    # "Hitting targets around you twice", "perform two slashing Strikes"
    if out and re.search(
        r"Hitting targets around you twice|perform two \w+ Strikes", description
    ):
        out[0]["base_hits"] = 2
    return out


def main():
    src = sys.argv[1]
    gems, attacks = {}, {}
    for name in FILES:
        with open(os.path.join(src, "Data", "Skills", name)) as f:
            text = f.read()
        starts = list(re.finditer(r'\nskills\["\w+"\] = \{\n\tname = "([^"]+)"', text))
        for i, m in enumerate(starts):
            end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
            block = text[m.start() : end]
            row = stats(block, "qualityStats")
            # A gem's own entry comes before the skills it triggers.
            if row and m[1] not in gems:
                gems[m[1]] = row
            if m[1] not in attacks and "[SkillType.Attack] = true" in block:
                attacks[m[1]] = parts(block)
                added = re.search(r"additionalAttackTime = ([\d.]+)", block)
                if added and attacks[m[1]]:
                    attacks[m[1]][0]["added_attack_time"] = float(added[1])
            # Two Daggers or Swords have their own, faster default attack.
            twin = re.match(r'\nskills\["Melee(\w+?)\1Player"\]', m[0])
            speed = re.search(r"attackSpeedMultiplier = (\d+)", block)
            if twin and speed and attacks[m[1]]:
                attacks[m[1]][0]["dual_wield_speed"] = float(speed[1])
    attacks["Perforate"][0].update(PERFORATE)
    with open(os.path.join(src, "..", "manifest.xml")) as f:
        version = re.search(r'Version number="([\d.]+)"', f.read())[1]
    lines = ",\n".join(
        f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v)}"
        for k, v in sorted(gems.items())
    )
    out = os.path.join(ROOT, "data", "poe2db_1.0", "gem_quality_1.0.json")
    with open(out, "w") as f:
        f.write(
            f'{{\n"source": "PathOfBuilding-PoE2 {version} GGPK skill tables",\n"gems": {{\n{lines}\n}}\n}}\n'
        )
    lines = ",\n".join(
        f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v)}"
        for k, v in sorted(attacks.items())
        if v
    )
    with open(
        os.path.join(ROOT, "data", "poe2db_1.0", "skill_parts_1.0.json"), "w"
    ) as f:
        f.write(
            f'{{\n"source": "PathOfBuilding-PoE2 {version} GGPK skill tables",\n"skills": {{\n{lines}\n}}\n}}\n'
        )
    with open(os.path.join(src, "Data", "Gems.lua")) as f:
        text = f.read()
    # Keys and gameId lines. Both name the same gem, in an old and a new form.
    ids = set(re.findall(r'(?:\["|gameId = ")Metadata/Items/Gems?/(\w+)"', text))
    with open(os.path.join(ROOT, "data", "reference", "pob2_gems.json"), "w") as f:
        names = ",\n".join(f"  {json.dumps(i)}" for i in sorted(ids))
        f.write(
            f'{{\n"source": "PathOfBuilding-PoE2 {version} Data/Gems.lua",\n"gems": [\n{names}\n]\n}}\n'
        )
    print(len(gems), "gems with quality,", len(ids), "gem ids")


if __name__ == "__main__":
    main()
