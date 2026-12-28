"""
PoE2 1.0.0 Sword Pack v3 Exporter (Top 5 Blood & Sand / Ice / Elemental Expression Builds).

Single-source-of-truth exporter reading strictly from duelist_v3_results.json:
1. Programmatically resolves EVERY gem ID (exact singular Gem/ vs plural Gems/) directly
   from cached PoE2DB 1.0 .txt dumps — zero hand-typed IDs!
2. Enforces Lineage Support uniqueness (<= 1 per character for Rakiata's Flow, Rigwald's
   Ferocity, Vorana's Siege, Atalui's Bloodletting) via explicit assert.
3. Validates every `.build` file against poe2-build.schema.json (full Draft 2020-12).
4. Emits 1-to-1 PoB2 v0.25.0+ XML & `.pob2.txt` (Main Skill = Socket Group #1,
   Weapon Set II, executable {crafted} augments & Mageblood flasks, exact per-spec
   masteryEffects & Jewel <Sockets>, zero pre-added +levels/+quality).
5. Uploads every build to live `poe.ninja/poe2/pob/` (HTTP 200 verified).
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.parse
import urllib.request
import xml.sax.saxutils as sx
import zlib

from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core.item_model import AUGMENTS, BASES

REF_DIR = _P.REF_DIR
RESULTS_PATH = _P.MAA_V3_BASELINE_JSON
OUT_DIR = _P.MAA_BUILD_ROOT
POB_DIR = OUT_DIR / "pob2"

POE2DB_DIRS = [
    _P.POE2DB_DIR,
    _P.POE2DB_DIR,
    REF_DIR / "poe2db_1.0",
]

RAW_TREE = json.loads((REF_DIR / "tree-1.0.0.json").read_text())
RAW_NODES = RAW_TREE["nodes"]
POE2DB_TREE = json.loads((REF_DIR / "poe2db_tree_1.0_us.json").read_text())
SCHEMA = json.loads((REF_DIR / "poe2-build.schema.json").read_text())

HASH_TO_ID: dict[str, str] = {}
for nid, n in RAW_NODES.items():
    if isinstance(n, dict) and n.get("id"):
        HASH_TO_ID[str(nid)] = str(n["id"])
if isinstance(POE2DB_TREE, dict) and "nodes" in POE2DB_TREE:
    for nid, n in POE2DB_TREE["nodes"].items():
        if isinstance(n, dict) and n.get("id"):
            HASH_TO_ID.setdefault(str(nid), str(n["id"]))

CLASS_ASC_IDS: dict[str, tuple[int, int]] = {
    "Monk2": (10, 2),  # Monk -> Invoker
    "Duelist1": (3, 1),  # Duelist -> Master at Arms
    "Warrior1": (6, 1),  # Warrior -> Titan
    "Warrior2": (6, 2),  # Warrior -> Warbringer
    "Ranger3": (2, 3),  # Ranger -> Pathfinder
    "Mercenary1": (9, 1),  # Mercenary -> Tactician
    "Huntress1": (8, 1),  # Huntress -> Amazon
}

GEM_FILE_MAP: dict[str, str] = {
    "Worldcutter": "Worldcutter.txt",
    "Cyclone": "Cyclone.txt",
    "Sand Scour": "Sand_Scour.txt",
    "Bloodied Blade": "Bloodied_Blade.txt",
    "Gladiator's Prowess": "Gladiators_Prowess.txt",
    "Earthrend": "Earthrend.txt",
    "Charged Slash": "Charged_Slash.txt",
    "Perforate": "Perforate.txt",
    "Rending Dash": "Rending_Dash.txt",
    "Sandblast": "Sandblast.txt",
    "Sniper's Mark": "Snipers_Mark.txt",
    "Infernal Cry": "Infernal_Cry.txt",
    "Herald of Ice": "Herald_of_Ice.txt",
    "Herald of Blood": "Herald_of_Blood.txt",
    "Herald of Ash": "Herald_of_Ash.txt",
    "Ghost Dance": "Ghost_Dance.txt",
    "War Banner": "War_Banner.txt",
    "Seething Metal": "Seething_Metal.txt",
    "Berserk": "Berserk.txt",
    "Elemental Expression": "Elemental_Expression.txt",
    "Unbound Avatar": "Unbound_Avatar.txt",
    # Supports
    "Rakiata's Flow": "Rakiatas_Flow.txt",
    "Rigwald's Ferocity": "Rigwalds_Ferocity.txt",
    "Vorana's Siege": "Voranas_Siege.txt",
    "Atalui's Bloodletting": "Ataluis_Bloodletting.txt",
    "Combo Finisher II": "Combo_Finisher_II.txt",
    "Burgeon I": "Burgeon_I.txt",
    "Burgeon II": "Burgeon_II.txt",
    "Close Combat I": "Close_Combat_I.txt",
    "Close Combat II": "Close_Combat_II.txt",
    "Efficiency I": "Efficiency_I.txt",
    "Efficiency II": "Efficiency_II.txt",
    "Magnified Area I": "Magnified_Area_I.txt",
    "Magnified Area II": "Magnified_Area_II.txt",
    "Momentum": "Momentum.txt",
    "Elemental Armament I": "Elemental_Armament_I.txt",
    "Elemental Armament II": "Elemental_Armament_II.txt",
    "Cooldown Recovery II": "Cooldown_Recovery_II.txt",
    "Prolonged Duration II": "Prolonged_Duration_II.txt",
    "Vitality II": "Vitality_II.txt",
    "Rapid Attacks I": "Rapid_Attacks_I.txt",
    "Rapid Attacks II": "Rapid_Attacks_II.txt",
    "Brutality I": "Brutality_I.txt",
    "Brutality II": "Brutality_II.txt",
    "Cold Attunement": "Cold_Attunement.txt",
    "Fire Attunement": "Fire_Attunement.txt",
    "Lightning Attunement": "Lightning_Attunement.txt",
    "Rage I": "Rage_I.txt",
    "Biting Frost II": "Biting_Frost_II.txt",
    "Multishot II": "Multishot_II.txt",
    "Heft": "Heft.txt",
    "Heavy Swing": "Heavy_Swing.txt",
    "Blade Eruption": "Blade_Eruption.txt",
    "Armour Explosion": "Armour_Explosion.txt",
    "Second Wind II": "Second_Wind_II.txt",
    "Rage III": "Rage_III.txt",
}

LINEAGE_SUPPORTS: set[str] = {
    "Rakiata's Flow",
    "Rigwald's Ferocity",
    "Vorana's Siege",
    "Atalui's Bloodletting",
}

TRAVEL_EFFECT_ID: dict[str, int] = {
    "str": 26297,
    "dex": 14927,
    "int": 57022,
    "dmg": 46793,
}

ASC_VARIANT_EFFECTS: dict[str, list[tuple[int, int]]] = {
    "Ranger3": [(16433, 57253)],
    "Duelist1": [(30726, 49529), (57008, 25284)],
    "Monk3": [(52395, 664)],
}

TOP5_META = [
    ("master_at_arms_blood_sand_sword", "Master at Arms Sword", "MasterAtArms_Sword_BloodSand_1.0"),
    ("invoker_thunder_blizzard_sword", "Invoker Sword", "Invoker_Sword_IceBlood_EE_1.0"),
    ("titan_blood_sand_crit_sword", "Titan Sword", "Titan_Sword_BloodSand_1.0"),
    ("warbringer_blood_sand_crit_sword", "Warbringer Sword", "Warbringer_Sword_BloodSand_1.0"),
    ("pathfinder_dw_blood_sand_cyclone", "Pathfinder Sword", "Pathfinder_Sword_DW_Cyclone_1.0"),
]


def load_verbatim_gem_ids() -> dict[str, str]:
    out: dict[str, str] = {}
    for gname, fname in GEM_FILE_MAP.items():
        found_id = None
        for d in POE2DB_DIRS:
            p = d / fname
            if p.exists():
                txt = p.read_text(errors="ignore")
                m = re.search(r"ItemType\s+(Metadata/Items/Gems?/[A-Za-z0-9_]+)", txt)
                if not m:
                    m = re.search(r"(Metadata/Items/Gems?/(?:Skill|Support)Gem[A-Za-z0-9_]+)", txt)
                if m:
                    found_id = m.group(1)
                    break
        assert found_id, f"Failed to resolve verbatim PoE2DB ID for '{gname}' ({fname})!"
        out[gname] = found_id
    return out


GEM_META: dict[str, str] = load_verbatim_gem_ids()


def build_v3_skill_bar(
    r: dict,
    smark_lv_override: int | None = None,
    str_gem_lv_override: int | None = None,
    show_exact_sustain: bool = True,
    stage_num: int | None = None,
) -> list[tuple[str, list[str], str]]:
    """Construct exact gameplay-ordered skill bar matching duelist_v3_sim.py 1-to-1!"""
    is_wc = r["archetype"] == "worldcutter"
    is_maa_dual = r.get("key") == "master_at_arms_blood_sand_sword"
    # Stage-realistic MAA progression:
    #   Stage 7 (Early Lv75, ~30-50 ex): 0 Lineage, NO Blood Price (Mana-based!), NO Berserk drain yet!
    #   Stage 8 (Mid Lv85, ~2-6 Div):    0 Lineage, unlocks Blood Price (Blood Magic!) + Hinekora + Berserk!
    #   Stage 9 (Late Lv92, ~10-20 Div): Vorana's Siege (~1.9 Div) ONLY — NO Rakiata, NO Rigwald, NO Atalui!
    #   Stage 10 (Chase Lv96, 100+ Div): Unlocks Atalui's Bloodletting + Rakiata's Flow + Rigwald's Ferocity!
    is_maa_early = is_maa_dual and stage_num == 7
    is_maa_mid = is_maa_dual and stage_num == 8
    is_maa_late = is_maa_dual and (stage_num == 9 or (stage_num is None and r.get("tier") == "late"))
    is_bm = (r["armor_mode"] == "armour_bp") and (not is_maa_early)
    is_inv = r["asc_id"] == "Monk2"
    is_wb = r["asc_id"] == "Warrior2"
    sp_gems = set(r["active_spirit_gems"])
    if is_maa_early:
        sp_gems.discard("Berserk")

    bar: list[tuple[str, list[str], str]] = []
    if is_wc:
        if is_maa_early:
            wc_sups = ["Efficiency II", "Combo Finisher II", "Burgeon II", "Close Combat II", "Heft"]
            cyc_sups = ["Magnified Area II", "Momentum", "Efficiency II", "Rage III"]
        elif is_maa_mid:
            wc_sups = ["Combo Finisher II", "Burgeon II", "Close Combat II", "Heavy Swing", "Heft"]
            cyc_sups = ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft"]
        elif is_maa_late:
            wc_sups = ["Combo Finisher II", "Burgeon II", "Close Combat II", "Vorana's Siege", "Heft"]
            cyc_sups = ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft"]
        elif is_bm:
            wc_sups = [
                "Atalui's Bloodletting",
                "Rakiata's Flow",
                "Rigwald's Ferocity",
                "Combo Finisher II",
                "Burgeon II",
            ]
            cyc_sups = (
                ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Blade Eruption"]
                if "Seething Metal" in sp_gems
                else ["Magnified Area II", "Momentum", "Burgeon II", "Rage III", "Heft"]
            )
        else:
            wc_sups = ["Rakiata's Flow", "Rigwald's Ferocity", "Vorana's Siege", "Combo Finisher II", "Burgeon II"]
            cyc_sups = (
                ["Magnified Area II", "Momentum", "Burgeon II", "Efficiency II", "Rage III"]
                if "Berserk" in sp_gems
                else ["Magnified Area II", "Momentum", "Burgeon II", "Efficiency II", "Elemental Armament II"]
            )
        if is_maa_dual:
            if is_maa_early:
                wc_set_lbl = "終局前期 5 輔助（含效率 II 與分量）"
            elif is_maa_mid:
                wc_set_lbl = "祭血術版：沉重揮擊＋分量"
            elif is_maa_late:
                wc_set_lbl = "沃拉娜的圍攻＋分量"
            else:
                wc_set_lbl = "21 等／20% 品質：3 血脈輔助"
            bar.append(
                (
                    "Worldcutter",
                    wc_sups,
                    f"<orange>{{打王終結技（{wc_set_lbl}）：}}旋風斬約 1 秒（8 連擊）→ 沙塵斬（沙戮姿態）→ 煉獄戰吼 → 狙擊者印記 → 滅世天切蓄滿釋放。",
                )
            )
            vaaled_cyc = "（21 等／20% 品質）" if stage_num == 10 else ""
            cyc_extra = "終局中期換上血之代價後，將效率 II 換成分量並補上萌發 II。" if is_maa_early else ""
            bar.append(
                (
                    "Cyclone",
                    cyc_sups,
                    f"<green>{{清怪與打王疊連擊{vaaled_cyc}：}}每 6 秒補浴血之刃 → 按住旋風斬，由套裝 I「毀滅」擴散與血浪觸發鮮血之捷。{cyc_extra}",
                )
            )
            bar.append(
                (
                    "Bloodied Blade",
                    ["Rapid Attacks II"] if is_bm else ["Rapid Attacks II", "Efficiency II"],
                    "<orange>{血腥姿態"
                    + ("" if is_bm else "（維持 1 等）")
                    + "：}消耗狂怒球按住進入血腥姿態，讓旋風斬發射血浪。",
                )
            )
            bar.append(
                (
                    "Sand Scour",
                    ["Rapid Attacks II", "Heft"] if is_bm else ["Rapid Attacks II", "Efficiency II"],
                    "<rgb(110, 195, 255)>{沙戮姿態"
                    + ("" if is_bm else "（維持 1 等）")
                    + "：}滅世天切蓄力前按住進入沙戮姿態。",
                )
            )
            bar.append(
                (
                    "Infernal Cry",
                    ["Cooldown Recovery II", "Prolonged Duration II"],
                    "<orange>{打王增傷：}套裝 I「毀滅」額外賦能 1 次攻擊。於沙塵斬後、滅世天切前施放（不破沙戮姿態）。",
                )
            )
        else:
            wc_set_lbl = "Weapon Set II"
            bar.append(
                (
                    "Worldcutter",
                    wc_sups,
                    f"<orange>{{BOSS FINISHER ({wc_set_lbl}):}} Spin Cyclone ~1s (8 Combo) -> hold Sand Scour (Sand Stance) -> Infernal Cry -> Sniper's Mark -> hold Worldcutter to full charge (Stage 3) and release.",
                )
            )
            bar.append(
                (
                    "Cyclone",
                    cyc_sups,
                    "<green>{MAP CLEAR & BOSS COMBO:} Refresh Bloodied Blade every 6s -> hold Cyclone so Set I's Ruin Melee Splash and Blood Waves trigger Herald of Blood.",
                )
            )
            bar.append(
                (
                    "Bloodied Blade",
                    ["Rapid Attacks II"] if is_bm else ["Rapid Attacks II", "Efficiency II"],
                    "<orange>{BLOOD STANCE"
                    + ("" if is_bm else " — KEEP AT LV1")
                    + ":} Hold with a Frenzy Charge to enter Blood Stance so Cyclone sends out Blood Waves.",
                )
            )
            bar.append(
                (
                    "Sand Scour",
                    ["Rapid Attacks II", "Heft"] if is_bm else ["Rapid Attacks II", "Efficiency II"],
                    "<rgb(110, 195, 255)>{SAND STANCE"
                    + ("" if is_bm else " — KEEP AT LV1")
                    + ":} Hold to enter Sand Stance right before charging Worldcutter.",
                )
            )
            str_glv = str_gem_lv_override if str_gem_lv_override is not None else (16 if is_inv else 20)
            _icry_ef_map = {16: 55, 17: 56, 18: 57, 19: 58, 20: 59}
            has_authority = "20397" in set(r.get("alloc_nodes", []))
            icry_cd_label = "5.3s cooldown" if has_authority else "5.7s cooldown"
            bar.append(
                (
                    "Infernal Cry",
                    ["Prolonged Duration II"] if is_wb else ["Cooldown Recovery II", "Prolonged Duration II"],
                    f"<orange>{{BOSS BUFF (Lv{str_glv}, {icry_cd_label}):}} +{_icry_ef_map.get(str_glv, 59)}% Extra Fire (20% Quality) + Ruin (+1 Empowered Attack). Cast right before Worldcutter — does not break Sand Stance.",
                )
            )
    else:
        # Pure Dual-Wield Cyclone (Gladiator's Prowess!) — Close Combat II + Vorana's Siege (zero Increased AoE category clash!)
        cyc_sups = (
            ["Close Combat II", "Momentum", "Burgeon II", "Rigwald's Ferocity", "Vorana's Siege"]
            if is_bm
            else ["Magnified Area II", "Momentum", "Burgeon II", "Rigwald's Ferocity", "Efficiency II"]
        )
        bar.append(
            (
                "Cyclone",
                cyc_sups,
                (
                    "<green>{PRIMARY 1-BUTTON SKILL (Dual Temporal Blades, Weapon Set II):} Trigger Gladiator's Prowess every 6s "
                    "to spin with BOTH Blood-Enhanced 2.5m crimson Blood Waves AND Sand-Enhanced expanding Sand Disks simultaneously!"
                ),
            )
        )
        bar.append(
            (
                "Gladiator's Prowess",
                ["Rapid Attacks II", "Magnified Area II", "Rage III"],
                (
                    "<orange>{DUAL-STANCE TRIGGER (1 Frenzy Charge):} Unleashes Blood explosions + Sand Disks, builds Rage on Hit, and grants BOTH "
                    "Blood & Sand Stance for Cyclone (+ triggers Master of the Arena buff)!"
                ),
            )
        )

    sb_sups = (
        ["Magnified Area II", "Close Combat II", "Elemental Armament II"]
        if is_inv
        else (
            ["Magnified Area II", "Close Combat II", "Heft", "Rage III"]
            if not is_wc
            else ["Magnified Area II", "Close Combat II", "Heft"]
        )
    )
    bar.append(
        (
            "Sandblast",
            sb_sups,
            "<orange>{100 榮耀技能：}召喚 4 公尺環繞沙暴盤（搭配沙塵斬最長延長至 26 秒）。"
            if is_maa_dual
            else "<orange>{BOSS GLORY SKILL (100 Glory):} Summons a 4m orbiting Sandstorm Disk (13s base, extends up to 26s via Sand Scour).",
        )
    )
    sm_lv_show = smark_lv_override if smark_lv_override is not None else (20 if is_inv else 12)
    _sm_cdb_map = {12: 68, 17: 83, 19: 89, 20: 92}
    _sm_dex_map = {12: 82, 17: 126, 19: 147, 20: 157}
    sm_tag = f"CAP AT LV{sm_lv_show} ({_sm_dex_map.get(sm_lv_show, 157)} Dex)"
    bar.append(
        (
            "Sniper's Mark",
            ["Cooldown Recovery II"],
            f"<rgb(110, 195, 255)>{{打王印記（上限 {sm_lv_show} 等，{_sm_dex_map.get(sm_lv_show, 157)} 敏捷）：}}滅世天切前施放，暴擊獲得 +{_sm_cdb_map.get(sm_lv_show, 92)}% 暴擊傷害加成與 3 顆狂怒球（不破姿態）。"
            if is_maa_dual
            else f"<rgb(110, 195, 255)>{{BOSS MARK ({sm_tag}):}} Cast right before Worldcutter for +{_sm_cdb_map.get(sm_lv_show, 92)}% Critical Damage Bonus and 3 Frenzy Charges on boss crits (does not break Stance).",
        )
    )

    if is_inv:
        bar.append(
            (
                "Elemental Expression",
                ["Cooldown Recovery II", "Elemental Armament II", "Efficiency II"],
                (
                    "<orange>{ASCENDANCY ATTACK TRIGGER (0.156s CD w/ 20Q + 40% CDR II):} Fires screen-wide 296%-AD Fiery Explosions, "
                    "265%-AD 7-Chain Arcing Lightning Bolts (applies Shock!), and 234%-AD 3-Projectile Piercing Icy Waves scaled off your 2H Greatsword!"
                ),
            )
        )
        if "64031" in r["asc_nodes"]:
            bar.append(
                (
                    "Unbound Avatar",
                    ["Prolonged Duration II", "Cooldown Recovery II"],
                    (
                        "<orange>{4th ASCENDANCY SUPER-SAIYAN BURST (...and I Shall Rage):} Hit 100 Unbound Fury via Freeze/Shock/Chill/Ignite -> "
                        "pop for 14.7s of +50% MORE Elemental Damage & ALL Damage Shocks, Freezes, Chills & Ignites bosses!"
                    ),
                )
            )

    if "Herald of Ice" in sp_gems:
        bar.append(
            (
                "Herald of Ice",
                ["Magnified Area II", "Elemental Armament II", "Cold Attunement"],
                "<blue>{BLUE SHATTER EXPLOSIONS (30 Spirit):} Frozen enemies explode in screen-wide icy nova shatters alongside Herald of Blood!",
            )
        )
    if "Herald of Blood" in sp_gems:
        hob_sups = ["Magnified Area II", "Brutality II", "Heft"]
        bar.append(
            (
                "Herald of Blood",
                hob_sups,
                "<orange>{30 精魂：}引爆競技場之血與血腥姿態旋風斬造成的失血爆炸。"
                if is_maa_dual
                else "<orange>{30 SPIRIT:} Detonates Blood Loss from Blood of the Arena and Blood Stance Cyclone across packs.",
            )
        )
    if "Seething Metal" in sp_gems:
        bar.append(
            (
                "Seething Metal",
                ["Multishot II", "Heft"],
                (
                    "<blue>{11 FLOATING METALLIC SWORDS (30 Spirit):} Liquefies Buried Blades (generated by Blade Eruption on Cyclone!) "
                    "into up to 11 orbiting metallic swords firing 327%+ AD projectiles on Ready/Sand Stance attacks!"
                ),
            )
        )
    if "Ghost Dance" in sp_gems:
        bar.append(
            (
                "Ghost Dance",
                [],
                "<blue>{ES RECOVERY LAYER (30 Spirit):} Stores Ghost Shrouds that instantly restore huge Energy Shield when hit.",
            )
        )
    if "War Banner" in sp_gems:
        bar.append(
            (
                "War Banner",
                ["Prolonged Duration II"],
                "<rgb(110, 195, 255)>{27 精魂（20% 品質）：}滿 100 榮耀插旗，+25% 更多攻擊傷害與攻擊速度。"
                if is_maa_dual
                else "<rgb(110, 195, 255)>{27 SPIRIT (20% Quality):} Drop at 100 Glory for +25% more Attack Damage and +25% Attack Speed.",
            )
        )
    if "Berserk" in sp_gems:
        str_glv = str_gem_lv_override if str_gem_lv_override is not None else (16 if is_inv else 20)
        _str_req_map = {16: 116, 17: 126, 18: 137, 19: 147, 20: 157}
        _rage_eff_map = {16: 65, 17: 66, 18: 67, 19: 68, 20: 69}
        bar.append(
            (
                "Berserk",
                [],
                f"<orange>{{30 精魂（{str_glv} 等）：}}+{_rage_eff_map.get(str_glv, 69)}% 盛怒效果與 +5 盛怒上限（20% 品質），生命流失靠物理生命偷取補足。"
                if is_maa_dual
                else f"<orange>{{30 SPIRIT (Lv{str_glv}, {_str_req_map.get(str_glv, 157)} Str):}} +{_rage_eff_map.get(str_glv, 69)}% Rage Effect and +5 Maximum Rage (20% Quality); Life drain is covered by Physical Life Leech.",
            )
        )

    # Strict Lineage Support uniqueness + Increased AoE category conflict assertions!
    used_lineage: set[str] = set()
    for sk, sups, _ in bar:
        assert sk in GEM_META, f"Missing GEM_META for {sk}"
        assert not ("Magnified Area II" in sups and "Vorana's Siege" in sups), f"Category clash on {r['key']}:{sk}!"
        assert not (sk == "Ghost Dance" and "Second Wind II" in sups), "Invalid Second Wind II on Ghost Dance!"
        for sn in sups:
            assert sn in GEM_META, f"Missing GEM_META for {sn}"
            if sn in LINEAGE_SUPPORTS:
                assert sn not in used_lineage, f"Duplicate Lineage Support '{sn}' on {r['key']}!"
                used_lineage.add(sn)
    return bar


def item_summary_to_pob_text(it: dict) -> str:
    rar = it["rarity"].upper()
    lines = [f"Rarity: {rar}", it["name"], it["base"]]
    if it.get("quality", 0) > 0:
        lines.append(f"Quality: {it['quality']}")
    if it.get("augments"):
        lines.append("Sockets: " + " ".join(["S"] * len(it["augments"])))
    lines.append(f"Item Level: {it['ilvl']}")
    if str(it.get("base", "")).startswith("Time-Lost "):
        # Upstream PathOfBuilding-PoE2 (src/Classes/Item.lua & CalcSetup.lua) requires Radius: Small before Implicits:
        # to initialize jewelRadiusIndex on Time-Lost jewels (Greater/Grand then apply Upgrades Radius to Medium/Large).
        lines.append("Radius: Small")
    base_def = BASES.get(it["base"])
    imps = list(base_def.implicit_lines) if base_def else []
    if it.get("anoint_name"):
        imps.append(f"Allocates {it['anoint_name']}")
    lines.append(f"Implicits: {len(imps)}")
    lines.extend(imps)
    for ln in it["lines"]:
        if ln.startswith("Mageblood "):
            eff = ln.split(":", 1)[1].strip() if ":" in ln else ln
            if eff.startswith("+") and "increased" in eff:
                eff = eff[1:]
            lines.append(eff)
        else:
            lines.append(ln)
    for aug_key in it.get("augments", []):
        aug_def = AUGMENTS.get(aug_key)
        if aug_def is not None:
            lines.append(f"{{crafted}}{aug_def.text}")
    return "\n".join(lines)


def build_pob2_xml(L: dict, C: dict, short_title: str) -> str:
    cls_id, asc_id = CLASS_ASC_IDS[L["asc_id"]]
    slot_map_pob = {
        "Weapon2": "Weapon 1 Swap",
        "Offhand2": "Weapon 2 Swap",
        "BodyArmour1": "Body Armour",
        "Helm1": "Helmet",
        "Gloves1": "Gloves",
        "Boots1": "Boots",
        "Amulet1": "Amulet",
        "Ring1": "Ring 1",
        "Ring2": "Ring 2",
        "Belt1": "Belt",
    }
    items_xml: list[str] = []
    itemsets_xml: list[str] = []
    late_smap: dict[str, int] = {}
    chase_smap: dict[str, int] = {}
    next_id = 1

    for is_id, is_title, r, smap in [
        (1, f"Late Endgame (10-25 Div, Lv{L['char_lv']}, Weapon Set II)", L, late_smap),
        (2, f"Chase Endgame (500+ Div: Mageblood + Prism +2, Lv{C['char_lv']}, Weapon Set II)", C, chase_smap),
    ]:
        is_bm_cur = r["armor_mode"] == "armour_bp"
        srefs: list[str] = []
        jewels = [it for it in r["gear_summary"] if it["slot"].startswith("Jewel")]
        equip = [it for it in r["gear_summary"] if not it["slot"].startswith("Jewel")]
        assert len(r["alloc_jewel_sockets"]) >= len(jewels)
        for it in equip:
            items_xml.append(f'\t\t<Item id="{next_id}">\n{sx.escape(item_summary_to_pob_text(it))}\n\t\t</Item>')
            srefs.append(f'\t\t\t<Slot name="{slot_map_pob[it["slot"]]}" itemId="{next_id}"/>')
            next_id += 1
        flasks = [
            (
                "MAGIC",
                "Seething Ultimate Life Flask",
                "Ultimate Life Flask",
                ["Quality: 20", "Item Level: 78", "Implicits: 0", "50% reduced Amount Recovered", "Instant Recovery"],
            ),
            (
                "NORMAL",
                "Unused Mana Flask (Blood Magic)",
                "Ultimate Mana Flask",
                ["Quality: 0", "Item Level: 75", "Implicits: 0"],
            )
            if is_bm_cur
            else (
                "UNIQUE",
                "Lavianga's Spirits",
                "Gargantuan Mana Flask",
                [
                    "Quality: 20",
                    "Item Level: 62",
                    "Implicits: 0",
                    "This Flask cannot be Used but applies its Effect constantly",
                    "70% reduced Amount Recovered",
                ],
            ),
        ]
        for fidx, (frar, fname, fbase, fmods) in enumerate(flasks, start=1):
            ftxt = "\n".join([f"Rarity: {frar}", fname, fbase] + fmods)
            items_xml.append(f'\t\t<Item id="{next_id}">\n{sx.escape(ftxt)}\n\t\t</Item>')
            srefs.append(f'\t\t\t<Slot name="Flask {fidx}" itemId="{next_id}"/>')
            next_id += 1
        for jw, nid in zip(jewels, r["alloc_jewel_sockets"]):
            items_xml.append(f'\t\t<Item id="{next_id}">\n{sx.escape(item_summary_to_pob_text(jw))}\n\t\t</Item>')
            srefs.append(f'\t\t\t<Slot name="Jewel {nid}" itemId="{next_id}"/>')
            smap[nid] = next_id
            next_id += 1
        itemsets_xml.append(
            f'\t\t<ItemSet id="{is_id}" title="{sx.escape(is_title)}" useSecondWeaponSet="true">\n'
            + "\n".join(srefs)
            + "\n\t\t</ItemSet>"
        )

    spec_xmls: list[str] = []
    for base_title, r, smap in [("Late Endgame", L, late_smap), ("Chase Endgame", C, chase_smap)]:
        all_nodes = sorted(set(r["alloc_nodes"] + r["asc_nodes"]), key=int)
        me_pairs = [
            f"{{{tnid},{TRAVEL_EFFECT_ID[tc]}}}"
            for tnid, tc in sorted(r["travel_allocs"].items(), key=lambda kv: int(kv[0]))
        ]
        for anid, eff_id in ASC_VARIANT_EFFECTS.get(r["asc_id"], []):
            if str(anid) in r["asc_nodes"]:
                me_pairs.append(f"{{{anid},{eff_id}}}")
        me_attr = f' masteryEffects="{",".join(me_pairs)}"' if me_pairs else ""
        slines = "\n".join(
            f'\t\t\t\t<Socket nodeId="{nid}" itemId="{iid}"/>'
            for nid, iid in sorted(smap.items(), key=lambda x: int(x[0]))
        )
        ws2_list = sorted(
            set(r.get("weapon_set_2_nodes", []))
            | ({"13437"} if (r["asc_id"] == "Duelist1" and "13437" in r["asc_nodes"]) else set()),
            key=int,
        )
        ws2_xml = f'\n\t\t\t<WeaponSet2 nodes="{",".join(ws2_list)}"/>' if ws2_list else ""
        title = f"{base_title} (Lv{r['char_lv']}, {r['points_spent']}/{r['point_budget']} pts)"
        spec_xmls.append(
            f'\t\t<Spec title="{sx.escape(title)}" treeVersion="1_0" classId="{cls_id}" ascendClassId="{asc_id}" nodes="{",".join(all_nodes)}"{me_attr}>\n'
            f"\t\t\t<Sockets>\n{slines}\n\t\t\t</Sockets>{ws2_xml}\n\t\t</Spec>"
        )

    skillset_xmls: list[str] = []
    for ss_id, ss_title, r, base_lv in [
        (1, "Late Endgame (Intrinsic Lv20 / 20Q — Weapon Set II)", L, 20),
        (2, "Chase Endgame (Intrinsic Lv21 / 20Q — Weapon Set II)", C, 21),
    ]:
        sblocks: list[str] = []
        for sk_name, sups, _ in build_v3_skill_bar(r):
            if sk_name in ("Worldcutter", "Cyclone"):
                glv = base_lv
            elif sk_name in ("Sand Scour", "Bloodied Blade") and r["armor_mode"] != "armour_bp":
                glv = 1  # Keep utility stance-taps at intrinsic Lv1 (+melee_plus -> Lv7/8) for low Mana cost!
            elif sk_name in ("Infernal Cry", "Berserk") and r["asc_id"] == "Monk2":
                glv = 16  # Req 116 Str (exact max legal level for Invoker's 117+ Str!)
            elif sk_name == "Sniper's Mark" and r["asc_id"] != "Monk2":
                glv = 12  # Req 82 Dex (fits non-Invoker's 86+ Dex!)
            else:
                glv = 20
            gxml = [
                f'\t\t\t\t<Gem nameSpec="{sx.escape(sk_name)}" gemId="{GEM_META[sk_name]}" level="{glv}" quality="20" enabled="true"/>'
            ]
            for sn in sups:
                gxml.append(
                    f'\t\t\t\t<Gem nameSpec="{sx.escape(sn)}" gemId="{GEM_META[sn]}" level="1" quality="0" enabled="true"/>'
                )
            sblocks.append(
                f'\t\t\t<Skill mainActiveSkill="1" enabled="true" label="{sx.escape(sk_name)}">\n'
                + "\n".join(gxml)
                + "\n\t\t\t</Skill>"
            )
        skillset_xmls.append(
            f'\t\t<SkillSet id="{ss_id}" title="{sx.escape(ss_title)}">\n' + "\n".join(sblocks) + "\n\t\t</SkillSet>"
        )

    Lo, Co = L["offense"], C["offense"]
    Ld, Cd = L["defenses"], C["defenses"]
    Lm, Cm = L["mobility"], C["mobility"]
    notes = (
        f"PoE2 1.0.0 Sword Pack v3 — {short_title}\n"
        f"Flashy On-Screen Visuals ({C['flashy_score']}/10): " + " | ".join(C["flashy_effects"]) + "\n"
        f"Boss Lockdown: {C['boss_lockdown']}\n\n"
        f"=== LATE ENDGAME (10-25 Div, Lv{L['char_lv']}, {L['points_spent']}/{L['point_budget']} pts) ===\n"
        f"- Boss DPS (Std 50/30 | Exp 75/50): {Lo['std']['eff_dps_32m'] / 1e6:.2f}M | {Lo['exp']['eff_dps_32m'] / 1e6:.2f}M (TTK {Lo['exp']['ttk_s']:.1f}s)\n"
        f"- Clear DPS: {Lo['clear_dps'] / 1e6:.2f}M | Cyclone Radius: {Lo['cyc_radius_m']}m (+{Lo['cyc_inc_aoe']:.0f}% inc / +20% more)\n"
        f"- Life/ES: {Ld['life']}/{Ld['es']} | Armour: {Ld['armour']:,} | Evasion: {Ld['evasion']:,} | PhysMH: {Ld['static_phys_mh']:,} | EleMH: {Ld['static_ele_mh']:,} | EHP: {Ld['ehp_norm'] / 1e3:.1f}K\n"
        f"- Walk/Cyclone MS: {Lm['walk_ms_pct']:+.0f}% / {Lm['cyclone_ms_pct']:+.0f}% | Spirit: {L['spirit']['used']}/{L['spirit']['total']} | Sustain: {Lo['sustain_type']} ({Lo['cost_per_s']:.0f}/{Lo['recovery_s']:.0f})\n\n"
        f"=== CHASE ENDGAME (500+ Div, Lv{C['char_lv']}, {C['points_spent']}/{C['point_budget']} pts) ===\n"
        f"- Boss DPS (Std 50/30 | Exp 75/50): {Co['std']['eff_dps_32m'] / 1e6:.2f}M | {Co['exp']['eff_dps_32m'] / 1e6:.2f}M (TTK {Co['exp']['ttk_s']:.1f}s)\n"
        f"- Clear DPS: {Co['clear_dps'] / 1e6:.2f}M | Cyclone Radius: {Co['cyc_radius_m']}m (+{Co['cyc_inc_aoe']:.0f}% inc / +20% more)\n"
        f"- Life/ES: {Cd['life']}/{Cd['es']} | Armour: {Cd['armour']:,} | Evasion: {Cd['evasion']:,} | PhysMH: {Cd['static_phys_mh']:,} | EleMH: {Cd['static_ele_mh']:,} | EHP: {Cd['ehp_norm'] / 1e3:.1f}K\n"
        f"- Walk/Cyclone MS: {Cm['walk_ms_pct']:+.0f}% / {Cm['cyclone_ms_pct']:+.0f}% | Spirit: {C['spirit']['used']}/{C['spirit']['total']} | Sustain: {Co['sustain_type']} ({Co['cost_per_s']:.0f}/{Co['recovery_s']:.0f})\n"
    )
    L_res = [int(x) for x in Ld["res"].split("/")]
    chaos_res_pct = L_res[3]
    if Ld.get("static_chaos_mh") is not None:
        chaos_mh_val: int | float = Ld["static_chaos_mh"]
    elif chaos_res_pct >= 100:
        chaos_mh_val = 9999999
    else:
        # PoE2 1.0: Chaos hits deal 2x damage to Energy Shield (`pool = life + es / 2`).
        chaos_pool = float(Ld["life"]) + float(Ld["es"]) / 2.0
        chaos_mh_val = round(chaos_pool / max(0.05, 1.0 - chaos_res_pct / 100.0))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<PathOfBuilding2>
\t<Build level="{L["char_lv"]}" targetVersion="0_1" mainSocketGroup="1" viewMode="TREE" className="{L["class_name"]}" ascendClassName="{L["asc_name"]}">
\t\t<PlayerStat stat="TotalDPS" value="{Lo["exp"]["eff_dps_32m"]}"/>
\t\t<PlayerStat stat="CombinedDPS" value="{Lo["exp"]["eff_dps_32m"]}"/>
\t\t<PlayerStat stat="FullDPS" value="{Lo["exp"]["eff_dps_32m"]}"/>
\t\t<PlayerStat stat="Life" value="{Ld["life"]}"/>
\t\t<PlayerStat stat="EnergyShield" value="{Ld["es"]}"/>
\t\t<PlayerStat stat="Evasion" value="{Ld["evasion"]}"/>
\t\t<PlayerStat stat="Armour" value="{Ld["armour"]}"/>
\t\t<PlayerStat stat="TotalEHP" value="{Ld["ehp_norm"]}"/>
\t\t<PlayerStat stat="PhysicalMaximumHitTaken" value="{Ld["static_phys_mh"]}"/>
\t\t<PlayerStat stat="FireMaximumHitTaken" value="{Ld["static_ele_mh"]}"/>
\t\t<PlayerStat stat="ColdMaximumHitTaken" value="{Ld["static_ele_mh"]}"/>
\t\t<PlayerStat stat="LightningMaximumHitTaken" value="{Ld["static_ele_mh"]}"/>
\t\t<PlayerStat stat="ChaosMaximumHitTaken" value="{chaos_mh_val}"/>
\t\t<PlayerStat stat="FireResist" value="{L_res[0]}"/>
\t\t<PlayerStat stat="ColdResist" value="{L_res[1]}"/>
\t\t<PlayerStat stat="LightningResist" value="{L_res[2]}"/>
\t\t<PlayerStat stat="ChaosResist" value="{L_res[3]}"/>
\t</Build>
\t<Tree activeSpec="1">
{chr(10).join(spec_xmls)}
\t</Tree>
\t<Skills activeSkillSet="1">
{chr(10).join(skillset_xmls)}
\t</Skills>
\t<Items activeItemSet="1" useSecondWeaponSet="true">
{chr(10).join(items_xml)}
{chr(10).join(itemsets_xml)}
\t</Items>
\t<Notes>{sx.escape(notes)}</Notes>
</PathOfBuilding2>
"""


def encode_pob_code(xml_str: str) -> str:
    return base64.urlsafe_b64encode(zlib.compress(xml_str.encode("utf-8"), 9)).decode("ascii")


def upload_poe_ninja(code: str) -> str:
    data = urllib.parse.urlencode({"code": code}).encode("utf-8")
    req = urllib.request.Request(
        "https://poe.ninja/poe2/pob/api/upload",
        data=data,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": "https://poe.ninja",
            "Referer": "https://poe.ninja/poe2/pob",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        assert resp.status == 200, f"poe.ninja HTTP {resp.status}"
        body = resp.read().decode("utf-8", "ignore").strip()
    try:
        j = json.loads(body)
        pid = j.get("id") or j.get("url") or j.get("code")
        url = str(pid) if str(pid).startswith("http") else f"https://poe.ninja/poe2/pob/{pid}"
    except (json.JSONDecodeError, TypeError, AttributeError, ValueError):
        stripped_body = body.strip('"')
        url = body if body.startswith("http") else f"https://poe.ninja/poe2/pob/{stripped_body}"
    vreq = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(vreq, timeout=20) as vresp:
        assert vresp.status == 200, f"poe.ninja verify failed: {vresp.status}"
    return url


def build_solved_exile_json(L: dict, C: dict, short_title: str, poeninja_url: str) -> dict:
    Lo, Co = L["offense"], C["offense"]
    Cm = C["mobility"]
    is_bm = L["armor_mode"] == "armour_bp"

    jewels_l = [it for it in L["gear_summary"] if it["slot"].startswith("Jewel")]
    jewels_c = [it for it in C["gear_summary"] if it["slot"].startswith("Jewel")]
    js_map_l = {nid: jw for nid, jw in zip(L["alloc_jewel_sockets"], jewels_l)}
    js_map_c = {nid: jw for nid, jw in zip(C["alloc_jewel_sockets"], jewels_c)}
    travel_label = {
        "str": "Select Strength (+5 Str)",
        "dex": "Select Dexterity (+5 Dex)",
        "int": "Select Intelligence (+5 Int)",
        "dmg": "Traveller's Wisdom: +5% increased Damage",
    }

    passives: list[dict] = []
    seen_ids = set()
    late_set, chase_set = set(L["alloc_nodes"]), set(C["alloc_nodes"])
    ws2_late, ws2_chase = set(L.get("weapon_set_2_nodes", [])), set(C.get("weapon_set_2_nodes", []))
    asc_late, asc_chase = set(L["asc_nodes"]), set(C["asc_nodes"])
    asc_set = asc_late | asc_chase
    all_asc_nodes = sorted(asc_set, key=int)

    for nid in sorted(late_set | chase_set, key=int) + all_asc_nodes:
        pid = HASH_TO_ID.get(str(nid))
        if not pid or pid in seen_ids:
            continue
        seen_ids.add(pid)
        in_late = (nid in late_set) or (nid in asc_late)
        in_chase = (nid in chase_set) or (nid in asc_chase)
        if in_late and in_chase:
            if (nid in ws2_late) != (nid in ws2_chase):
                for iv_sub, is_ws2 in (([1, 92], nid in ws2_late), ([93, 100], nid in ws2_chase)):
                    sub_e: dict = {"id": pid, "level_interval": iv_sub}
                    if is_ws2:
                        sub_e["weapon_set"] = 2
                        sub_e["additional_text"] = (
                            "<green>{Manifold Master Set II:} Allocate with Weapon Set II Skill Point"
                        )
                    passives.append(sub_e)
                continue
            iv = [1, 100]
            is_ws2_node = (nid in ws2_late) or (nid in ws2_chase) or (C["asc_id"] == "Duelist1" and nid == "13437")
        elif in_late:
            iv, is_ws2_node = [1, 92], (nid in ws2_late)
        else:
            iv, is_ws2_node = [93, 100], (nid in ws2_chase)

        entry: dict = {"id": pid, "level_interval": iv}
        if is_ws2_node:
            entry["weapon_set"] = 2
        if nid in L["travel_allocs"] or nid in C["travel_allocs"]:
            tl, tc = L["travel_allocs"].get(nid), C["travel_allocs"].get(nid)
            entry["additional_text"] = (
                f"Late: {travel_label[tl]} | Chase: {travel_label[tc]}"
                if (tl and tc and tl != tc)
                else travel_label[tc or tl]
            )
        elif nid in js_map_c or nid in js_map_l:
            jw_l, jw_c = js_map_l.get(nid), js_map_c.get(nid)
            if jw_c and not jw_l:
                entry["level_interval"] = [93, 100]
                if jw_c["rarity"] == "Unique":
                    entry["unique_name"] = jw_c["name"]
                entry["additional_text"] = (
                    f"<green>{{CHASE ONLY:}} {jw_c['name']} ({jw_c['base']}, ilvl {jw_c['ilvl']})\n"
                    + "\n".join(jw_c["lines"])
                )
            elif jw_c and jw_l:
                entry["additional_text"] = (
                    f"<orange>{{LATE:}} {jw_l['name']} ({'; '.join(jw_l['lines'])})\n<green>{{CHASE:}} {jw_c['name']} ({'; '.join(jw_c['lines'])})"
                )
            elif jw_l:
                entry["level_interval"] = [1, 92]
                entry["additional_text"] = f"<orange>{{LATE:}} {jw_l['name']} ({'; '.join(jw_l['lines'])})"
        elif nid in asc_set:
            if C["asc_id"] == "Duelist1" and nid == "13437":
                entry["additional_text"] = (
                    "<green>{Weapon Set II Mastery (FREE):} Select Conviction (Lucky Physical Hits!)"
                )
            else:
                for ck, cv in C["asc_choices"].items():
                    if f"({nid})" in ck:
                        entry["additional_text"] = f"<green>{{Choice:}} {cv}"
                        break
        elif is_ws2_node:
            entry["additional_text"] = "<green>{Manifold Master Set II:} Allocate with Weapon Set II Skill Point"
        passives.append(entry)

    skills: list[dict] = []
    for sk_name, sups, note in build_v3_skill_bar(C):
        skills.append(
            {
                "id": GEM_META[sk_name],
                "level_interval": [1, 100],
                "additional_text": note,
                "support_skills": [{"id": GEM_META[sn], "level_interval": [1, 100]} for sn in sups],
            }
        )

    late_by_slot = {it["slot"]: it for it in L["gear_summary"]}
    chase_by_slot = {it["slot"]: it for it in C["gear_summary"]}
    inv_map = [
        ("Weapon2", "Weapon2", 0, 0),
        ("Offhand2", "Weapon2", 1, 0),
        ("Helm1", "Helm1", 0, 0),
        ("BodyArmour1", "BodyArmour1", 0, 0),
        ("Gloves1", "Gloves1", 0, 0),
        ("Boots1", "Boots1", 0, 0),
        ("Amulet1", "Amulet1", 0, 0),
        ("Ring1", "Ring1", 0, 0),
        ("Ring2", "Ring2", 0, 0),
        ("Belt1", "Belt1", 0, 0),
    ]
    inv_slots: list[dict] = []
    for skey, inv_id, sx_i, sy_i in inv_map:
        lit, cit = late_by_slot.get(skey), chase_by_slot.get(skey)
        if not lit or not cit:
            continue
        anoint_txt = f"\nAnoint: {cit['anoint_name']}" if cit.get("anoint_name") else ""
        aug_l = ", ".join(lit["augments"]) if lit["augments"] else "None"
        aug_c = ", ".join(cit["augments"]) if cit["augments"] else "None"
        txt = (
            f"<orange>{{LATE (ilvl {lit['ilvl']}):}} {lit['name']} ({lit['base']}) | Aug: {aug_l}\n"
            + " ; ".join(lit["lines"])
            + "\n"
            + f"<green>{{CHASE (ilvl {cit['ilvl']}):}} {cit['name']} ({cit['base']}) | Aug: {aug_c}\n"
            + " ; ".join(cit["lines"])
            + anoint_txt
        )
        entry = {
            "inventory_id": inv_id,
            "slot_x": sx_i,
            "slot_y": sy_i,
            "level_interval": [1, 100],
            "additional_text": txt,
        }
        if cit["rarity"] == "Unique":
            entry["unique_name"] = cit["name"]
        inv_slots.append(entry)

    inv_slots.append(
        {
            "inventory_id": "Flask1",
            "slot_x": 0,
            "slot_y": 0,
            "level_interval": [1, 100],
            "additional_text": "<green>{LIFE FLASK:} Seething Ultimate Life Flask (50% reduced Amount Recovered, Instant Recovery, 20Q).",
        }
    )
    inv_slots.append(
        {
            "inventory_id": "Flask1",
            "slot_x": 1,
            "slot_y": 0,
            "level_interval": [1, 100],
            "additional_text": (
                "<blue>{MANA FLASK:} Unused (Blood Magic 0-button Life Leech sustain — zero mana issues ever!)."
                if is_bm
                else "<blue>{0-BUTTON AUTO MANA:} Lavianga's Spirits (20Q, 33.3 Mana/s passive regen) + Ring of the Arid (6.5% Phys Mana Leech)!"
            ),
            **({} if is_bm else {"unique_name": "Lavianga's Spirits"}),
        }
    )
    inv_slots.append(
        {
            "inventory_id": "Charm1",
            "slot_x": 0,
            "slot_y": 0,
            "level_interval": [1, 100],
            "additional_text": "<blue>{CHARMS:} Freeze / Stun / Bleeding Immunity Charms.",
        }
    )

    is_wc = C["archetype"] == "worldcutter"
    sp_list = " + ".join(C["active_spirit_gems"])
    if is_wc:
        desc = (
            f"<green>{{CLEARING:}} Tap Bloodied Blade (Blood Stance) -> hold {Co['cyc_radius_m']}m Blood-Wave Cyclone "
            f"({Co['clear_dps'] / 1e6:.2f}M Clear DPS) to trigger {' & '.join(C['heralds'])} explosions!\n"
            f"<orange>{{BOSSING:}} Bloodied Blade -> Cyclone (~1s -> 8 Combo & 30 Rage) -> Sand Scour (Sand Stance + Stun) -> "
            f"Infernal Cry -> Sniper's Mark -> Stage 3 Worldcutter ({Lo['exp']['eff_dps_32m'] / 1e6:.2f}M Late / {Co['exp']['eff_dps_32m'] / 1e6:.2f}M Chase Exp DPS, {Co['exp']['ttk_s']:.1f}s Arbiter)! "
            f"Drop War Banner & Sandblast at 100 Glory.\n"
            f"<blue>{{MISC:}} Keep 2H Sword permanently in Weapon Set II (zero swapping). Toggle {sp_list} ({C['spirit']['used']}/{C['spirit']['total']} Spirit). "
            f"Marks do not break Sand Stance; 0-button sustain ({Co['cost_per_s']:.0f}/{Co['recovery_s']:.0f})."
        )
    else:
        desc = (
            f"<green>{{CLEARING:}} Tap Gladiator's Prowess every 6s -> hold {Co['cyc_radius_m']}m Dual-Stance Cyclone "
            f"(+{Cm['cyclone_ms_pct']:.0f}% spinning MS, {Co['clear_dps'] / 1e6:.2f}M Clear DPS) with Blood Waves, Sand Disks & Herald of Blood pops!\n"
            f"<orange>{{BOSSING:}} Keep Sniper's Mark (Lv12) up for Frenzy Charges -> refresh Gladiator's Prowess every 6s & hold Cyclone continuously "
            f"({Lo['exp']['eff_dps_32m'] / 1e6:.2f}M Late / {Co['exp']['eff_dps_32m'] / 1e6:.2f}M Chase Exp DPS, {Co['exp']['ttk_s']:.1f}s Arbiter)! Pop 20s Sandblast & War Banner at 100 Glory.\n"
            f"<blue>{{MISC:}} Keep Dual Temporal Blades in Weapon Set II. Toggle {sp_list} ({C['spirit']['used']}/{C['spirit']['total']} Spirit). "
            f"0-button Blood Magic sustain ({Co['cost_per_s']:.0f}/{Co['recovery_s']:.0f} Life/s)."
        )
    return {
        "name": short_title,
        "author": "PoE2 1.0 Sword Pack (v3)",
        "link": poeninja_url,
        "description": desc,
        "ascendancy": C["asc_id"],
        "passives": passives,
        "skills": skills,
        "inventory_slots": inv_slots,
    }


def validate_schema(doc: dict, label: str) -> None:
    import jsonschema

    v = jsonschema.Draft202012Validator(SCHEMA)
    errs = list(v.iter_errors(doc))
    assert not errs, f"Schema validation failed for {label}: {[e.message for e in errs[:5]]}"


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    POB_DIR.mkdir(parents=True, exist_ok=True)
    # Remove only Top-5 pack outputs owned by TOP5_META (never wipe active 10-stage pob2/ files!)
    for _, _, slug in TOP5_META:
        for old in (OUT_DIR / f"{slug}.build", POB_DIR / f"{slug}.xml", POB_DIR / f"{slug}.pob2.txt"):
            if old.exists():
                old.unlink()

    res = json.loads(RESULTS_PATH.read_text())
    links_path = POB_DIR / "pob_links.json"
    links: dict[str, str] = {}
    if links_path.is_file():
        existing = json.loads(links_path.read_text(encoding="utf-8"))
        if isinstance(existing, dict):
            links = {str(k): str(v) for k, v in existing.items()}
    rows: list[str] = []

    for key, short_name, slug in TOP5_META:
        L, C = res[key]["late"], res[key]["chase"]
        xml_str = build_pob2_xml(L, C, short_name)
        code = encode_pob_code(xml_str)
        (POB_DIR / f"{slug}.xml").write_text(xml_str)
        (POB_DIR / f"{slug}.pob2.txt").write_text(code)
        url = upload_poe_ninja(code)
        links[key] = url
        time.sleep(0.4)

        bdoc = build_solved_exile_json(L, C, short_name, url)
        validate_schema(bdoc, slug)
        (OUT_DIR / f"{slug}.build").write_text(json.dumps(bdoc, indent=2))
        print(f"OK {slug:38s} | {url}")

        Lo, Co = L["offense"], C["offense"]
        Cd = C["defenses"]
        Cm = C["mobility"]
        le_c = f"{Cd['life']}/{Cd['es']}" if Cd["es"] > 0 else f"{Cd['life']}"
        rows.append(
            f"| **{short_name}** | {C['flashy_score']}/10 | "
            f"{Lo['exp']['eff_dps_32m'] / 1e6:.2f}M / **{Co['exp']['eff_dps_32m'] / 1e6:.2f}M** ({Co['exp']['ttk_s']:.1f}s) | "
            f"{Lo['clear_dps'] / 1e6:.2f}M / **{Co['clear_dps'] / 1e6:.2f}M** | "
            f"{le_c} | **{Cd['static_phys_mh']:,}** / {Cd['ehp_norm'] / 1e3:.1f}K | "
            f"**{Co['cyc_radius_m']}m** | {Cm['walk_ms_pct']:+.0f}% / {Cm['cyclone_ms_pct']:+.0f}% | "
            f"{Co['cost_per_s']:.0f}/{Co['recovery_s']:.0f} | [poe.ninja]({url}) |"
        )

    inv_c = res["master_at_arms_blood_sand_sword"]["chase"]
    inv_co, inv_cd = inv_c["offense"], inv_c["defenses"]
    links_path.write_text(json.dumps(links, indent=2) + "\n", encoding="utf-8")
    readme = (
        "# PoE2 1.0.0 Top 5 Sword Builds (v3 — Blood & Sand Stances, Heralds & Flashy Visuals)\n\n"
        f"> **Selected #1 Build (10-Stage Progression Pack):** **Master at Arms Sword (Duelist → Master at Arms)** — "
        f"Giant **`{inv_co['cyc_radius_m']}m`** Blood-Enhanced Cyclone (spiraling crimson Blood Waves + `Herald of Blood` gore explosions), "
        f"Sand-Enhanced 5.0x `Combo Finisher II` `Worldcutter` (`{inv_co['exp']['eff_dps_32m'] / 1e6:.2f}M` Chase Exp DPS, `{inv_co['exp']['ttk_s']:.1f}s` Arbiter TTK!), "
        f"`Conviction` (Lucky Physical Hits!) + `Karui Artefacts` (+200 Life + 15% Life Cost as Added Phys) + `Blood Price` Blood Magic (`{inv_co['cost_per_s']:.0f}/{inv_co['recovery_s']:.0f}` Life/s incl. Berserk drain — zero mana issues ever!), "
        f"Auto-Deflect + Free Frenzy Charge every 4s (`Defensive Styles`), `Herald of Blood` + `War Banner` + `Berserk` (`90/100` Spirit), `Burning Strikes` Anoint (+12% Phys as Extra Fire), and `{inv_cd['static_phys_mh']:,}` PhysMH / `{inv_cd['ehp_norm'] / 1e3:.1f}K` EHP. "
        f"Complete 10-stage pack in `master_at_arms_sword_stages/`!\n\n"
        "| Build | Flash | Exp DPS (Late / Chase) | Clear DPS (L / C) | Life/ES (Chase) | PhysMH / EHP | Cyclone AoE | Walk / Cyc MS | Sustain (Cost/Rec) | PoB2 (`poe.ninja`) |\n"
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|\n" + "\n".join(rows) + "\n"
    )
    (OUT_DIR / "README.md").write_text(readme)
    print(f"\nExported Top 5 Sword v3 pack cleanly to {OUT_DIR}!")


if __name__ == "__main__":
    main()
