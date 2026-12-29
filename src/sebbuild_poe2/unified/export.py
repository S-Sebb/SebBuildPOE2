"""Unified PoB2 XML & 10-stage `.build` exporter (EN & `zh_TW`) with 100% state-derived prose.

Guarantees ZERO prose/tooltip drift:
  - Every `.build` stage title, rotation instruction, Weapon Set I/II/III summary, Spirit buff
    list, gear/attribute guidance, and PoB2 note is generated strictly from ``BuildState`` &
    ``SimResult`` (actual equipped skills, actual ``weapon_sets``, actual Spirit buffs, actual
    uniques/anoints/keystones/resistances).
  - Never hardcodes any skill, warcry, mark, banner, or unique that is not present in
    ``state.skills`` / ``state.items``.
  - Reuses ``core.stage_export`` (schema validation, balanced braces, jewel formatting,
    ``build_pob2_xml_with_weapon_sets``, ``sync_pob_links_and_manifest``) and ``core.ehp_gate`` /
    ``core.pob_ehp`` (dual-set WS1 + WS2 live headless PoB2 EHP verification).
"""

from __future__ import annotations

import functools
import json
import logging
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import campaign_choices as cc
from sebbuild_poe2.core import economy as econ
from sebbuild_poe2.core import ehp_gate, pob_ehp
from sebbuild_poe2.core import export_helpers as exp3
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import paths as _paths
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.optimizer import UnifiedBuildResults, UnifiedStageResult
from sebbuild_poe2.unified.specs import BuildSpec, ExportLocale, StageSpec

__all__ = [
    "UnifiedExportSummary",
    "build_stage_build_doc",
    "build_stage_inventory_slots",
    "build_unified_pob2_xml",
    "expected_inventory_slot_keys",
    "export_unified_build",
    "format_unified_pob_item",
    "verify_dual_weapon_set_pob_ehp",
]

_LOG = logging.getLogger(__name__)

# ===========================================================================
# 1. Verified PoE2DB Localization Tables (zh_TW with clean EN fallback)
# ===========================================================================

_EN_STAGE_NAMES: Mapping[str, str] = {
    "Early": "Early Endgame",
    "Mid": "Mid Endgame",
    "Late": "Late Endgame",
    "Chase": "Chase Endgame",
}

_ZH_STAGE_NAMES: Mapping[str, str] = {
    "Act 1": "第一章",
    "Act 2": "第二章",
    "Act 3": "第三章",
    "Act 4": "第四章",
    "Act 5": "第五章",
    "Act 6": "第六章",
    "Early": "終局前期",
    "Mid": "終局中期",
    "Late": "終局後期",
    "Chase": "畢業階段",
}

_ZH_BUILD_TITLES: Mapping[str, str] = {
    "Master at Arms Sword": "萬兵之主劍士",
    "Monk Dagger": "武僧匕首",
    "Invoker Dagger": "祈喚師匕首",
}

_ZH_SKILLS: Mapping[str, str] = {
    "Ancestral Cry": "先祖戰吼",
    "Shock and Awe": "雷霆震懾",
    "Parry": "招架",
    "Raise Shield": "舉盾",
    "Spear Throw": "長矛投擲",
    "Sword Slash": "劍刃斬",
    "Worldcutter": "滅世天切",
    "Cyclone": "旋風斬",
    "Bloodied Blade": "浴血之刃",
    "Charged Slash": "充能斬",
    "Sand Scour": "沙塵斬",
    "Earthrend": "裂地斬",
    "Haemorrhage": "弒血連斬",
    "Blade Plunge": "裂地刃落",
    "Perforate": "裂地刺穿",
    "Rending Dash": "風切突刺",
    "Eviscerate": "剔骨",
    "Skewer": "無情刺穿",
    "Engage": "無畏突刺",
    "Sandblast": "沙暴衝擊",
    "Rain of Steel": "鋼鐵暴雨",
    "Gladiator's Prowess": "角鬥士之威",
    "Blade of Night": "夜刃",
    "Shadow Assault": "潛影突襲",
    "Duplicity": "複影瞬身",
    "Whirling Blades": "迴旋之刃",
    "Viper Strike": "毒蛇打擊",
    "Shroud": "暗影斗篷",
    "Cobra Lash": "毒蛇鞭笞",
    "Lightning Arrow": "閃電箭矢",
    "Infernal Cry": "煉獄戰吼",
    "Sniper's Mark": "狙擊者印記",
    "Freezing Mark": "冰凍印記",
    "War Banner": "戰爭之旗",
    "Dread Banner": "恐懼之旗",
    "Defiance Banner": "反抗之旗",
    "Herald of Blood": "鮮血之捷",
    "Herald of Ice": "冰霜之捷",
    "Herald of Thunder": "閃電之捷",
    "Herald of Ash": "灰燼之捷",
    "Herald of Chayula": "夏烏拉之捷",
    "Wind Dancer": "風魔舞者",
    "Ghost Dance": "鬼魂之舞",
    "Berserk": "狂戰",
    "Attrition": "損耗",
    "Charge Regulation": "充能調節",
    "Combat Frenzy": "戰鬥狂怒",
    "Blood Rage": "鮮血狂怒",
    "Mana Remnants": "魔力痕跡",
    "Withering Presence": "凋零光環",
    "Into the Breach": "遁入裂痕",
    "Archon of Chayula": "夏烏拉統治者",
    "Scavenged Plating": "拾荒者護板",
    "Seething Metal": "狂躁金屬",
    "Jagged Edge": "裂碎刺刃",
    "Blink": "閃現",
    "Blasphemy": "瀆神",
    "Comet": "彗星",
    "Eclipse": "日蝕",
    "Vulnerability": "脆弱",
    "Elemental Weakness": "元素要害",
    "Time of Need": "緊急時刻",
    "Overwhelming Presence": "壓倒性的存在",
    "Alchemist's Boon": "煉金師恩惠",
    "Blood of the Arena": "競技場之血",
    "Heart of Ice": "冰雪之心",
    # Unique-granted skills (v13bug-20)
    "Herald of the Royal Queen": "女皇之捷",
    "Batwing Brume": "蝠翼迷霧",
    "Flamewalker": "焰行者",
    "Arctic Tomb": "極凍之墓",
    "Mountain's Wake": "群山之醒",
    "Valako's Charge": "瓦拉庫的衝鋒",
    "Self Sacrifice": "自我犧牲",
    "Perfect Draw": "完美抽擊",
    "Infernal Step": "煉獄步伐",
    "Power Leylines": "能量地脈",
    "The Stars Answer": "群星回應",
    "Feasting Blade": "饗宴之刃",
    "Purity of Fire": "火焰淨化",
    "Sand Blink": "沙塵閃現",
    "Cast on Block": "格擋時施放",
    "Blessing of Lunaris": "月神祝福",
}

_ZH_SUPPORTS: Mapping[str, str] = {
    "Precision I": "精準 I",
    "Precision II": "精準 II",
    "Clarity I": "清晰 I",
    "Clarity II": "清晰 II",
    "Vitality I": "活力 I",
    "Vitality II": "活力 II",
    "Cannibalism I": "食人 I",
    "Cannibalism II": "食人 II",
    "Herbalism I": "藥草學 I",
    "Herbalism II": "藥草學 II",
    "Backup Plan": "備案",
    "Brutality I": "野性殘暴 I",
    "Brutality II": "野性殘暴 II",
    "Brutality III": "野性殘暴 III",
    "Pure Brutality": "純粹殘暴",
    "Rapid Attacks I": "疾速攻擊 I",
    "Rapid Attacks II": "疾速攻擊 II",
    "Close Combat I": "近身戰 I",
    "Close Combat II": "近身戰 II",
    "Heavy Swing": "沉重揮擊",
    "Heft": "分量",
    "Concentrated Area": "集中範圍",
    "Magnified Area I": "增幅光環 I",
    "Magnified Area II": "增幅光環 II",
    "Efficiency I": "效率 I",
    "Efficiency II": "效率 II",
    "Rage I": "盛怒 I",
    "Rage II": "盛怒 II",
    "Rage III": "盛怒 III",
    "Rageforged I": "盛怒鍛造 I",
    "Rageforged II": "盛怒鍛造 II",
    "Momentum": "氣勢",
    "Burgeon I": "萌發 I",
    "Burgeon II": "萌發 II",
    "Mobility": "機動性",
    "Impale": "穿刺",
    "Impaling Blade I": "穿刺利刃 I",
    "Impaling Blade II": "穿刺利刃 II",
    "Impaling Blade III": "穿刺利刃 III",
    "Combo Finisher I": "連擊終結 I",
    "Combo Finisher II": "連擊終結 II",
    "Ice Bite I": "霜咬 I",
    "Ice Bite II": "霜咬 II",
    "Biting Frost II": "刺骨冰霜 II",
    "Ancestral Call I": "先祖怒嚎 I",
    "Ancestral Call II": "先祖怒嚎 II",
    "Vorana's Siege": "沃拉娜的圍攻",
    "Rakiata's Flow": "萊基亞塔的流動",
    "Rigwald's Ferocity": "瑞佛的狂暴",
    "Atalui's Bloodletting": "阿特路伊的出血",
    "Meginord's Pride": "梅吉諾德的驕傲",
    "Daresso's Passion": "德瑞索的熱情",
    "Lightning Attunement": "閃電同調",
    "Cold Attunement": "冰冷同調",
    "Fire Attunement": "火焰同調",
    "Chaos Attunement": "混沌同調",
    "Elemental Armament I": "元素武裝 I",
    "Elemental Armament II": "元素武裝 II",
    "Elemental Armament III": "元素武裝 III",
    "Primal Armament": "原始武裝",
    "Open Wound": "開放性傷口",
    "Maim": "癱瘓",
    "Pin": "釘身",
    "Prolonged Duration I": "延長持續時間 I",
    "Prolonged Duration II": "延長持續時間 II",
    "Cooldown Recovery I": "冷卻時間恢復 I",
    "Cooldown Recovery II": "冷卻時間恢復 II",
    "Crescendo I": "逐漸增強 I",
    "Crescendo II": "逐漸增強 II",
    "Embitter": "激怒",
    "Execute I": "處刑 I",
    "Execute II": "處刑 II",
    "Execute III": "處刑 III",
    "Lifetap": "活栓",
    "Overabundance I": "過剩 I",
    "Overabundance II": "過剩 II",
    "Overabundance III": "過剩 III",
    "Abundant Remnants I": "充沛痕跡 I",
    "Abundant Remnants II": "充沛痕跡 II",
    "Harmonic Remnants I": "和諧痕跡 I",
    "Harmonic Remnants II": "和諧痕跡 II",
    "Remnant Potency": "痕跡效能",
    "Stomping Ground": "重踏地面",
    "Supercritical": "超暴擊",
    "Uruk's Smelting": "厄羅克的鍛鍊",
}

_ZH_RUNES: Mapping[str, str] = {
    "Iron Rune (Weapon)": "鍛鐵符文（武器）",
    "Greater Iron Rune (Weapon)": "高階鍛鐵符文（武器）",
    "Perfect Iron Rune (Weapon)": "完美鍛鐵符文（武器）",
    "Iron Rune (Armour)": "鍛鐵符文（護甲）",
    "Greater Iron Rune (EV/ES)": "高階鍛鐵符文（閃避／護盾）",
    "Perfect Iron Rune (Armour)": "完美鍛鐵符文（護甲）",
    "Perfect Iron Rune (EV/ES)": "完美鍛鐵符文（閃避／護盾）",
    "Body Rune": "肉體符文",
    "Greater Body Rune": "高階肉體符文",
    "Perfect Body Rune": "完美肉體符文",
    "Desert Rune": "沙漠符文",
    "Greater Desert Rune": "高階沙漠符文",
    "Perfect Desert Rune": "完美沙漠符文",
    "Glacial Rune": "冰川符文",
    "Greater Glacial Rune": "高階冰川符文",
    "Greater Glacial Rune (Weapon)": "高階冰川符文（武器）",
    "Perfect Glacial Rune": "完美冰川符文",
    "Storm Rune": "暴風符文",
    "Greater Storm Rune": "高階暴風符文",
    "Perfect Storm Rune": "完美暴風符文",
    "Soul Core of Tacati": "特卡蒂靈魂核心",
    "Soul Core of Ticaba": "堤卡巴靈魂核心",
    "Idol of Sirrius": "席里斯魔偶",
    "Farrul's Rune of the Chase": "費爾羅的追擊符文",
    "Saqawal's Rune of the Sky": "斯卡沃的天空符文",
    "Fenumus' Rune of Agony": "費努姆斯的苦痛符文",
    "Rune of Renown": "崇敬聲望符文",
}

_ZH_BASES: Mapping[str, str] = {
    "Balanced Longsword": "平衡長劍",
    "Enriched Crimson Amulet": "濃郁赤紅護身符",
    "Arming Longsword": "武裝長劍",
    "Lamellar Mail": "分層鎖甲",
    "Riveted Mitts": "鉚接長手套",
    "Warded Helm": "保衛之盔",
    "Commander Gauntlets": "指揮官護手",
    "Detailed Mitts": "精細長手套",
    "Warlord Cuirass": "總督胸甲",
    "Broad Longsword": "寬刃長劍",
    "Corroded Longsword": "腐蝕長劍",
    "Dread Longsword": "恐懼長劍",
    "Flourished Longsword": "華飾長劍",
    "Holy Longsword": "神聖長劍",
    "Hungering Longsword": "饑渴長劍",
    "Regalia Longsword": "王權長劍",
    "Rippled Longsword": "波紋長劍",
    "Ornate Longsword": "華貴長劍",
    "Ritual Sword": "祭儀長劍",
    "Serrated Longsword": "鋸刃長劍",
    "Soldier's Longsword": "士兵長劍",
    "Twilight Longsword": "暮光長劍",
    "Vampiric Longsword": "吸血長劍",
    "Bastard Sword": "半手劍",
    "Claymore": "雙手大劍",
    "Flamberge": "焰形巨劍",
    "Greatsword": "宏偉巨劍",
    "Montante": "蒙坦特大劍",
    "Tyrant Blade": "暴君重劍",
    "Arced Blade": "弧形彎刀",
    "Runeforged Arced Blade": "符鍛弧形彎刀",
    "Sanctuary Sword": "聖域之劍",
    "Lithe Blade": "輕盈之刃",
    "Saw Blade": "鋸齒大劍",
    "Khanda": "坎達劍",
    "Runeforged Bastard Sword": "符鍛半手劍",
    "Simple Dagger": "簡易匕首",
    "Bloodletting Dagger": "出血匕首",
    "Ritual Dagger": "儀式匕首",
    "Engraved Knife": "紋刻小刀",
    "Obsidian Dagger": "黑曜石匕首",
    "Mail Breaker": "鎖甲破壞者",
    "Crescent Dagger": "新月匕首",
    "Storm Dagger": "風暴匕首",
    "Amber Amulet": "琥珀護身符",
    "Azure Amulet": "蒼藍項鍊",
    "Bloodstone Amulet": "血石項鍊",
    "Crimson Amulet": "赤紅項鍊",
    "Gold Amulet": "黃金護身符",
    "Jade Amulet": "翠玉護身符",
    "Lapis Amulet": "海玉護身符",
    "Lunar Amulet": "月神護身符",
    "Solar Amulet": "日耀項鍊",
    "Stellar Amulet": "恆星項鍊",
    "Ring": "戒指",
    "Iron Ring": "鍛鐵戒指",
    "Golden Hoop": "金環",
    "Kinetic Ring": "動力之戒",
    "Temporal Blade": "時空之刃",
    "Ruby Ring": "紅玉戒指",
    "Sapphire Ring": "藍玉戒指",
    "Topaz Ring": "黃玉戒指",
    "Amethyst Ring": "紫晶戒指",
    "Prismatic Ring": "三相戒指",
    "Unset Ring": "潛能之戒",
    "Rawhide Belt": "生皮腰帶",
    "Heavy Belt": "重革腰帶",
    "Plate Belt": "板甲腰帶",
    "Ornate Belt": "華麗腰帶",
    "Double Belt": "雙層腰帶",
    "Linen Belt": "麻布腰帶",
    "Long Belt": "長腰帶",
    "Utility Belt": "實用腰帶",
    "Fine Belt": "精良腰帶",
    "Mail Belt": "鎖甲腰帶",
    "Runeforged Grasping Mail": "符鍛貪婪鎧甲",
    "Wicker Tiara": "枝條頭冠",
    "Ancestral Tiara": "先祖頭冠",
    "Chain Tiara": "鎖鍊頭冠",
    "Beaded Circlet": "串珠頭環",
    "Twig Circlet": "嫩枝頭環",
    "Vermeil Circlet": "鍍金頭環",
    "Gauze Wraps": "紗布裹手",
    "Adorned Wraps": "裝飾裹手",
    "Cambric Wraps": "棉布裹手",
    "Linen Wraps": "麻布裹手",
    "Secured Wraps": "牢固裹手",
    "Spiral Wraps": "盤繞裹手",
    "Utility Wraps": "實用裹手",
    "Vaal Wraps": "瓦爾裹手",
    "Laced Boots": "飾帶長靴",
    "Imperial Greathelm": "帝國巨盔",
    "Sectioned Bracers": "分段護腕",
    "Polished Bracers": "亮澤護腕",
    "Cinched Boots": "繫帶長靴",
    "Drakeskin Boots": "龍膚長靴",
    "Vanguard Greathelm": "先鋒巨盔",
    "Conqueror Plate": "征服者胸甲",
    "Glorious Plate": "榮耀胸甲",
    "Vaal Cuirass": "瓦爾胸甲",
    "Ornate Plate": "華麗胸甲",
    "Full Plate": "全身鎧甲",
    "Maraketh Cuirass": "馬拉克斯胸甲",
    "Iron Cuirass": "鐵製胸甲",
    "Raider Plate": "突襲者胸甲",
    "Steel Plate": "鋼鐵胸甲",
    "Scale Mail": "鱗片鎖甲",
    "Cloaked Mail": "斗篷鎖甲",
    "Golden Mail": "耀金鎖甲",
    "Thane Mail": "領主鎖甲",
    "Trailblazer Armour": "開拓者護甲",
    "Wanderer Armour": "漫遊者護甲",
    "Anchorite Garb": "隱者裝束",
    "Ascetic Garb": "苦行者裝束",
    "Silk Robe": "絲質之袍",
    "Corsair Coat": "海盜外套",
    "Hawker's Jacket": "飼鷹者外衣",
    "Waxed Jacket": "打蠟外衣",
    "Wayfarer Jacket": "旅人外衣",
    "Fur Plate": "毛皮鎧甲",
    "Champion Cuirass": "勇士胸甲",
    "Sacrificial Mantle": "獻祭法衣",
    "Pyromancer Mantle": "烈焰法師法衣",
    "Sleek Jacket": "光滑夾克",
    "Scalper's Jacket": "投機者外衣",
    "Falconer's Jacket": "訓鷹者夾克",
    "Swiftstalker Coat": "疾行潛伏者大衣",
    "Rusted Cuirass": "生鏽胸甲",
    "Studded Vest": "鑲釘背心",
    "Hermit Garb": "隱士裝束",
    "Furtive Wraps": "隱秘裹手",
    "Austere Garb": "樸素裝束",
    "Marabout Garb": "修士裝束",
    "Death Mail": "死亡鎖甲",
    "Quilted Vest": "絎縫背心",
    "Pathfinder Coat": "追獵者大衣",
    "Shrouded Vest": "隱蔽背心",
    "Rhoahide Coat": "恐喙鳥皮大衣",
    "Armoured Cap": "護甲帽",
    "Rusted Greathelm": "生鏽巨盔",
    "Soldier Greathelm": "士兵巨盔",
    "Wrapped Greathelm": "包覆巨盔",
    "Spired Greathelm": "尖頂巨盔",
    "Elite Greathelm": "菁英巨盔",
    "Warmonger Greathelm": "好戰者巨盔",
    "Brimmed Helm": "寬簷頭盔",
    "Guarded Helm": "守衛頭盔",
    "Visored Helm": "面甲頭盔",
    "Cowled Helm": "斗篷之盔",
    "Shielded Helm": "庇護之盔",
    "Closed Helm": "密閉頭盔",
    "Cassis Helm": "卡賽斯之盔",
    "Gallant Helm": "無畏之盔",
    "Gladiatorial Helm": "衛士之盔",
    "Soldier Helm": "士兵之盔",
    "Champion Helm": "勇士之盔",
    "Cryptic Helm": "隱秘之盔",
    "Feathered Tiara": "羽毛頭冠",
    "Suede Bracers": "麂皮護腕",
    "Firm Bracers": "堅固護腕",
    "Bound Bracers": "束縛護腕",
    "Grand Bracers": "宏偉護腕",
    "Spined Bracers": "棘刺護腕",
    "Rivet Mitts": "鉚釘手套",
    "Stocky Mitts": "厚實手套",
    "Tempered Mitts": "回火手套",
    "Bolstered Mitts": "強化手套",
    "Moulded Mitts": "鑄模長手套",
    "Massive Mitts": "巨型長手套",
    "Ornate Gauntlets": "華麗護手",
    "Blacksteel Gauntlets": "烏鐵護手",
    "Captain Gauntlets": "隊長護手",
    "Cultist Gauntlets": "教徒護手",
    "Doubled Gauntlets": "雙層護手",
    "Layered Gauntlets": "層板護手",
    "Zealot Gauntlets": "狂熱護手",
    "Steelmail Gauntlets": "鋼鎖護手",
    "Rough Greaves": "粗糙護脛",
    "Iron Greaves": "鐵製護脛",
    "Bronze Greaves": "青銅護脛",
    "Trimmed Greaves": "修飾護脛",
    "Stone Greaves": "石製護脛",
    "Bulwark Greaves": "壁壘護脛",
    "Tasalian Greaves": "塔薩里奧脛甲",
    "Bastion Sabatons": "堅堡鎧靴",
    "Blacksteel Sabatons": "烏鋼鎧靴",
    "Bold Sabatons": "醒目鎧靴",
    "Braced Sabatons": "加固鎧靴",
    "Goldwork Sabatons": "金刺繡鎧靴",
    "Stacked Sabatons": "疊層鎧靴",
    "Fortress Sabatons": "要塞鎧靴",
    "Daggerfoot Shoes": "捷足輕鞋",
    "Studded Boots": "鑲釘長靴",
    "Rawhide Boots": "生皮長靴",
    "Embossed Boots": "壓花長靴",
    "Steeltoe Boots": "鋼頭長靴",
    "Lizardscale Boots": "蜥蜴鱗長靴",
    "Frayed Shoes": "磨損輕鞋",
    "Threaded Shoes": "縫紉輕鞋",
    "Hunting Shoes": "狩獵輕鞋",
    "Velour Shoes": "絲絨輕鞋",
    "Bladed Shoes": "片狀輕鞋",
    "Quickslip Shoes": "速行輕鞋",
    "Silverbuckled Shoes": "銀扣輕鞋",
    "Treerunner Shoes": "樹行者輕鞋",
    "Straw Sandals": "草編涼鞋",
    "Wrapped Sandals": "包覆涼鞋",
    "Silk Slippers": "絲綢拖鞋",
    "Feathered Sandals": "羽毛涼鞋",
    "Gargantuan Mana Flask": "巨大魔力藥劑",
    "Biostatic Ring": "恆生之戒",
    "Oneiric Ring": "夢境之戒",
    "Ultimate Life Flask": "終極生命藥劑",
    "Ultimate Mana Flask": "終極魔力藥劑",
    "Thawing Charm": "解凍護符",
    "Staunching Charm": "止血護符",
    "Greater Life Flask": "良質生命藥劑",
    "Giant Life Flask": "巨型生命藥劑",
    "Gargantuan Life Flask": "巨大生命藥劑",
    "Transcendent Life Flask": "卓越生命藥劑",
    "Greater Mana Flask": "良質魔力藥劑",
    "Giant Mana Flask": "巨型魔力藥劑",
    "Transcendent Mana Flask": "卓越魔力藥劑",
    "Noble Sabatons": "高貴鎧靴",
    "Ironclad Vestments": "鐵甲法衣",
    "Seastorm Mantle": "海洋風暴披肩",
    "Warrior Greathelm": "戰士巨盔",
    "Commander Greathelm": "指揮官巨盔",
    "Elegant Mitts": "優雅長手套",
    "Reefsteel Greaves": "礁鋼脛甲",
    "Assassin Garb": "刺客裝束",
    "Emerald Ring": "綠寶石戒指",
    "Smuggler Coat": "走私者外套",
    "Swift Bracers": "迅疾護腕",
    "Sleek Boots": "光滑長靴",
    "Lizardscale Coat": "蜥蜴鱗外套",
    "Engraved Bracers": "紋刻護腕",
    "Embroidered Boots": "刺繡長靴",
    "Featherweight Boots": "羽翼輕鞋",
}

_ZH_ANOINTS: Mapping[str, str] = {
    "Projectile Bulwark": "投射物屏障",
    "Jack of all Trades": "萬事通",
    "Inspiring Leader": "激昂之首",
    "Barrier of Venarius": "維納利斯之障",
    "Frantic Fighter": "瘋狂鬥士",
    "Barbaric Strength": "野蠻力量",
    "Thrill of Battle": "戰鬥亢奮",
    "Crushing Verdict": "毀滅裁決",
    "Devastation": "毀滅",
    "Heartstopping": "懾心",
    "True Strike": "真實打擊",
    "Deadly Force": "致命之力",
    "Killer Instinct": "殺手本能",
    "Blade Catcher": "接刃者",
    "Savage Response": "野蠻反擊",
    "Titanic": "泰坦",
    "Heavy Blade": "重刃",
    "Juggernaut": "勇士",
    "Unbreakable": "堅不可摧",
    "Relentless": "無情",
    "Determined Survivor": "堅毅生還者",
    "Flow Like Water": "行雲流水",
    "Subterfuge Mask": "詭計面具",
    "Spectral Ward": "幽靈結界",
    "Patient Barrier": "耐心屏障",
    "Enhanced Reflexes": "強化反射",
    "Acceleration": "加速",
    "Falcon Technique": "獵鷹技巧",
    "Blur": "模糊",
    "Vengeance": "復仇",
    "Stance Breaker": "破勢者",
    "Deep Cuts": "深層割傷",
    "Guts and Grit": "膽識與毅力",
    "Honed Blade": "砥礪之刃",
    "In Your Face": "面部攻擊",
    "Unyielding": "屹立不搖",
    "Bringer of Order": "秩序使者",
    "Forcewave": "力量震波",
    "Overload": "過載",
    "Soul Meridian": "靈魂經脈",
    "The Soul Meridian": "靈魂經脈",
    "Cooked": "熟透",
    "Careful Consideration": "小心翼翼",
    "Staggering Wounds": "撼敵創傷",
    "Spaghettification": "麵條化",
    "Wild Storm": "狂野風暴",
    "Chakra of Thought": "思維脈輪",
    "Dangerous Blossom": "危險綻放",
    "Deep Trance": "深度恍惚",
    "First Teachings of the Keeper": "守護者的初次教誨",
}

_ZH_CLASS_FALLBACK: Mapping[str, str] = {
    "One Hand Swords": "單手劍",
    "Two Hand Swords": "雙手劍",
    "Daggers": "匕首",
    "Bows": "弓",
    "Quarterstaves": "長杖",
    "Body Armours": "胸甲",
    "Helmets": "頭盔",
    "Gloves": "手套",
    "Boots": "鞋子",
    "Amulets": "護身符",
    "Rings": "戒指",
    "Belts": "腰帶",
    "Shields": "盾牌",
    "Bucklers": "圓盾",
    "Foci": "法器",
    "Mana Flasks": "魔力藥劑",
    "Life Flasks": "生命藥劑",
    "Charms": "護符",
}

_ZH_MASTERIES: Mapping[str, str] = {
    sim.NODE_MASTERY_CONVICTION: "信念",
    "32805": "毀滅",
    sim.NODE_MASTERY_MALICE: "惡意",
    "18262": "深思",
    "49122": "精確",
    "46444": "堅定",
    "18378": "轟擊",
}

_MASTERY_NODE_IDS: frozenset[str] = frozenset(
    {
        "49122",
        "32805",
        "8478",
        "13437",
        "46444",
        "18262",
        "18378",
    }
)

_ZH_UNIQUES: Mapping[str, str] = {
    "Cloak of Flame": "烈炎之袍",
    "Hinekora's Sight": "悉妮蔻拉之眼",
    "Soul Tether": "靈魂束縛",
    "Mageblood": "魔血",
    "Original Sin": "原罪",
    "Kalandra's Touch": "卡蘭德之觸",
    "Lavianga's Spirits": "拉維安加之泉",
    "Cradle of Blood": "鮮血搖籃",
    "Belmund's Bane": "貝爾蒙德之災",
    "Greentusk": "綠獠牙",
    "Valako's Roar": "瓦拉庫之吼",
    "Blood Price": "血之代價",
}

_ZH_ASCENDANCIES: Mapping[str, str] = {
    "Duelist1": "萬兵之主",
    "Duelist2": "騎士",
    "Monk1": "武術家",
    "Monk2": "祈喚師",
    "Monk3": "夏烏拉侍僧",
    "Ranger1": "銳眼",
    "Ranger3": "追獵者",
}

_SLOT_TO_INVENTORY_ID: Mapping[str, tuple[str, int, int]] = {
    "Weapon1": ("Weapon1", 0, 0),
    "Offhand1": ("Weapon1", 1, 0),
    "Weapon2": ("Weapon2", 0, 0),
    "Offhand2": ("Weapon2", 1, 0),
    "BodyArmour1": ("BodyArmour1", 0, 0),
    "Helm1": ("Helm1", 0, 0),
    "Gloves1": ("Gloves1", 0, 0),
    "Boots1": ("Boots1", 0, 0),
    "Amulet1": ("Amulet1", 0, 0),
    "Ring1": ("Ring1", 0, 0),
    "Ring2": ("Ring2", 0, 0),
    "Belt1": ("Belt1", 0, 0),
    "LifeFlask1": ("Flask1", 0, 0),
    "ManaFlask1": ("Flask1", 1, 0),
    "Charm1": ("Charm1", 0, 0),
    "Charm2": ("Charm1", 1, 0),
    "Charm3": ("Charm1", 2, 0),
}

_WS3_ONLY_SLOTS: frozenset[str] = frozenset({"Weapon3", "Offhand3"})

_SLOT_TO_POB_NAME: Mapping[str, str] = {
    "Weapon1": "Weapon 1",
    "Offhand1": "Weapon 2",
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
    "LifeFlask1": "Flask 1",
    "ManaFlask1": "Flask 2",
    "Charm1": "Charm 1",
    "Charm2": "Charm 2",
    "Charm3": "Charm 3",
}

# Baseline flask/charm inventory entries always present in a schema-valid `.build` stage doc.
_BASELINE_INVENTORY_SLOTS: tuple[str, ...] = ("LifeFlask1", "ManaFlask1", "Charm1")


def _extract_state_items(obj: Any) -> Mapping[str, Any]:
    """Accept a BuildState, a stage result, or a plain slot->item mapping."""
    if isinstance(obj, Mapping):
        return obj
    if hasattr(obj, "state") and hasattr(obj.state, "items"):
        return obj.state.items
    if hasattr(obj, "items"):
        return obj.items
    raise TypeError(f"Expected BuildState/stage result/item mapping, got {type(obj).__name__}")


def expected_inventory_slot_keys(st_items: Any) -> set[tuple[str, int, int]]:
    """Return the exact set of ``(inventory_id, slot_x, slot_y)`` keys expected in `.build` inventory."""
    slots = _extract_state_items(st_items)
    keys = {_SLOT_TO_INVENTORY_ID[sl] for sl in slots if sl in _SLOT_TO_INVENTORY_ID}
    for fb_slot in _BASELINE_INVENTORY_SLOTS:
        if fb_slot not in slots:
            keys.add(_SLOT_TO_INVENTORY_ID[fb_slot])
    return keys


def _baseline_inventory_text(slot_name: str, locale: ExportLocale) -> str:
    if locale == "zh_TW":
        if slot_name == "LifeFlask1":
            return "<green>{基準藥劑：}生命藥劑（依階段掉落替換為瞬回生命藥劑）"
        if slot_name == "ManaFlask1":
            return "<green>{基準藥劑：}魔力藥劑（依階段掉落替換為瞬回魔力藥劑）"
        return "<green>{基準護符：}護符（依階段掉落替換為解控護符）"
    if slot_name == "LifeFlask1":
        return "<green>{Baseline Flask:} Life Flask (upgrade from drops to an instant Life Flask)"
    if slot_name == "ManaFlask1":
        return "<green>{Baseline Flask:} Mana Flask (upgrade from drops to an instant Mana Flask)"
    return "<green>{Baseline Charm:} Charm (upgrade from drops to a Freeze/Bleed-clearing Charm)"


_MOD_TMPL_TOKEN_RE = re.compile(r"\(\s*-?\d+(?:\.\d+)?\s*[—–-]\s*-?\d+(?:\.\d+)?\s*\)|-?\d+(?:\.\d+)?")
_MOD_TMPL_PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")

_HIDDEN_DATAMINE_MARKERS: tuple[str, ...] = (
    "(hidden)",
    "replace damage hit effect index",
    "local weapon implicit hidden",
    "local jewel effect base radius",
    "local level requirement override",
)


def _is_hidden_datamine_line(line: str) -> bool:
    """Return True for raw internal/hidden datamine lines that should never be exported."""
    low = line.strip().lower()
    return any(marker in low for marker in _HIDDEN_DATAMINE_MARKERS)


@functools.lru_cache(maxsize=1)
def _load_zh_tw_dictionary() -> dict[str, dict[str, str]]:
    """Load auto-generated PoE2 1.0 ``zh_TW`` dictionary from ``data/poe2db_1.0/zh_tw_dictionary_1.0.json``."""
    sections = (
        "uniques",
        "supports",
        "lineage_supports",
        "bases",
        "augments",
        "notables",
        "keystones",
        "mod_templates",
        "granted_skills",
    )
    empty: dict[str, dict[str, str]] = {k: {} for k in sections}
    dict_path = _paths.POE2DB_DIR / "zh_tw_dictionary_1.0.json"
    if not dict_path.is_file():
        return empty
    try:
        raw = json.loads(dict_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _LOG.warning("Failed to load %s: %s", dict_path, exc)
        return empty
    if not isinstance(raw, Mapping):
        return empty
    out: dict[str, dict[str, str]] = {}
    for sec in sections:
        data = raw.get(sec)
        if isinstance(data, Mapping):
            out[sec] = {str(k): str(v) for k, v in data.items() if k and v}
        else:
            out[sec] = {}
    return out


_WS_RE = re.compile(r"\s+")
_HASH_PCT_RE = re.compile(r"#\s+%")
_PLUS_PLACEHOLDER_RE = re.compile(r"\+\{(\d+)\}")


def _loc_via_mod_templates(line: str) -> str | None:
    """Translate a stat line via canonical ``mod_templates`` in ``zh_tw_dictionary_1.0.json``."""
    templates = _load_zh_tw_dictionary().get("mod_templates")
    if not templates:
        return None
    s = _WS_RE.sub(" ", line).strip()
    if not s:
        return None
    nums = _MOD_TMPL_TOKEN_RE.findall(s)
    en_key = _MOD_TMPL_TOKEN_RE.sub("#", s)
    en_key = _HASH_PCT_RE.sub("#%", en_key)
    en_key = _WS_RE.sub(" ", en_key).strip().lower()

    def _is_neg_tok(tok: str) -> bool:
        t = tok.strip()
        return t.startswith("-") or (t.startswith("(") and t[1:].lstrip().startswith("-"))

    has_negative = any(_is_neg_tok(tok) for tok in nums)
    candidates = [en_key]
    if "+#" in en_key:
        candidates.append(en_key.replace("+#", "#"))
    if en_key.startswith("#"):
        candidates.append("+" + en_key)
    elif " #" in en_key:
        candidates.append(en_key.replace(" #", " +#"))
    for base_c in list(candidates):
        if " use" in base_c:
            if " uses" in base_c:
                candidates.append(base_c.replace(" uses", " use"))
            else:
                candidates.append(base_c.replace(" use", " uses"))
        if " second" in base_c:
            if " seconds" in base_c:
                candidates.append(base_c.replace(" seconds", " second"))
            else:
                candidates.append(base_c.replace(" second", " seconds"))

    tmpl: str | None = None
    for cand in candidates:
        found = templates.get(cand)
        if found is not None:
            tmpl = found
            break
    if tmpl is None:
        return None

    indices = [int(i) for i in _MOD_TMPL_PLACEHOLDER_RE.findall(tmpl)]
    if len(set(indices)) != len(nums):
        return None
    if indices and (min(indices) != 0 or max(indices) >= len(nums)):
        return None
    if has_negative:
        tmpl = _PLUS_PLACEHOLDER_RE.sub(
            lambda m: f"{{{m.group(1)}}}" if _is_neg_tok(nums[int(m.group(1))]) else m.group(0),
            tmpl,
        )
    try:
        return tmpl.format(*nums)
    except (IndexError, ValueError):
        return None


def _loc_skill(name: str, locale: ExportLocale) -> str:
    if locale != "zh_TW":
        return name
    if name in _ZH_SKILLS:
        return _ZH_SKILLS[name]
    return _load_zh_tw_dictionary()["granted_skills"].get(name, name)


def _loc_support(name: str, locale: ExportLocale) -> str:
    if locale != "zh_TW":
        return name
    if name in _ZH_SUPPORTS:
        return _ZH_SUPPORTS[name]
    zh_dict = _load_zh_tw_dictionary()
    if name in zh_dict["supports"]:
        return zh_dict["supports"][name]
    return zh_dict["lineage_supports"].get(name, name)


def _loc_rune(name: str, locale: ExportLocale) -> str:
    if locale != "zh_TW":
        return name
    if name in _ZH_RUNES:
        return _ZH_RUNES[name]
    zh_augs = _load_zh_tw_dictionary()["augments"]
    if name in zh_augs:
        return zh_augs[name]
    base_name = re.sub(r"\s*\([^)]+\)\s*$", "", name).strip()
    if base_name != name:
        if base_name in _ZH_RUNES:
            return _ZH_RUNES[base_name]
        if base_name in zh_augs:
            return zh_augs[base_name]
    return name


def _loc_unique(name: str, locale: ExportLocale) -> str:
    if locale != "zh_TW":
        return name
    if name in _ZH_UNIQUES:
        return _ZH_UNIQUES[name]
    return _load_zh_tw_dictionary()["uniques"].get(name, name)


def _loc_anoint(name: str, locale: ExportLocale) -> str:
    if locale != "zh_TW":
        return name
    if name in _ZH_ANOINTS:
        return _ZH_ANOINTS[name]
    return _load_zh_tw_dictionary()["notables"].get(name, name)


def _loc_keystone(name: str, locale: ExportLocale) -> str:
    if locale != "zh_TW":
        return name
    return _load_zh_tw_dictionary()["keystones"].get(name, name)


def _loc_build_title(display_name: str, locale: ExportLocale) -> str:
    return _ZH_BUILD_TITLES.get(display_name, display_name) if locale == "zh_TW" else display_name


def _loc_base(base_name: str, locale: ExportLocale) -> str:
    if locale != "zh_TW":
        return base_name
    if base_name in _ZH_BASES:
        return _ZH_BASES[base_name]
    zh_bases = _load_zh_tw_dictionary()["bases"]
    if base_name in zh_bases:
        return zh_bases[base_name]
    for en_pref, zh_pref in (("Runeforged ", "符鍛"), ("Runemastered ", "符煉")):
        if base_name.startswith(en_pref):
            stem = base_name[len(en_pref) :]
            stem_zh = _ZH_BASES.get(stem) or zh_bases.get(stem)
            if stem_zh:
                return f"{zh_pref}{stem_zh}"
    _LOG.warning("Missing verified zh_TW base translation for %r; returning English base name", base_name)
    return base_name


def _compute_equip_item_rarity(st: Any, sim_res: Any) -> float:
    """Return total Equipment Item Rarity (%) from ``sim_res`` or fallback min across weapon sets."""
    val = getattr(sim_res, "equip_item_rarity_pct", None)
    if val is not None:
        return float(val)
    items = getattr(st, "items", None) or {}
    if not items:
        return 0.0

    weapon_sets: list[int] = [1, 2]
    if "Weapon3" in items or "Offhand3" in items:
        weapon_sets.append(3)

    ws_totals: list[float] = []
    for ws in weapon_sets:
        active: dict[str, Any] = {}
        for sl_key, it in items.items():
            if sl_key in ("Weapon1", "Offhand1", "Weapon2", "Offhand2", "Weapon3", "Offhand3"):
                if sl_key in (f"Weapon{ws}", f"Offhand{ws}"):
                    active[sl_key] = it
            else:
                active[sl_key] = it

        total = 0.0
        ing_pct = 0.0
        item_names: set[str] = set()
        for it in active.values():
            nm = str(getattr(it, "name", "") or "")
            if nm:
                item_names.add(nm)
            glob = {k: v for k, v in (getattr(it, "computed_global", None) or {}).items() if not str(k).startswith("_")}
            item_iir = float(glob.get("item_rarity", 0.0) or 0.0)
            total += item_iir
            if nm == "Morior Invictus" and item_iir == 0.0:
                per_sock = float(glob.get("item_rarity_per_socket", 0.0) or 0.0)
                if per_sock > 0.0:
                    total += per_sock * len(getattr(it, "augments", ()) or ())
            ing_pct += float(glob.get("ingenuity_ring_eff_pct", 0.0) or 0.0)

        r1 = active.get("Ring1")
        r2 = active.get("Ring2")
        if r1 is not None and r2 is not None:
            r1_glob = {
                k: v for k, v in (getattr(r1, "computed_global", None) or {}).items() if not str(k).startswith("_")
            }
            r2_glob = {
                k: v for k, v in (getattr(r2, "computed_global", None) or {}).items() if not str(k).startswith("_")
            }
            r1_iir = float(r1_glob.get("item_rarity", 0.0) or 0.0)
            r2_iir = float(r2_glob.get("item_rarity", 0.0) or 0.0)
            r1_name = str(getattr(r1, "name", "") or "")
            r2_name = str(getattr(r2, "name", "") or "")
            if r1_name == "Kalandra's Touch" and r2_name != "Kalandra's Touch" and r1_iir == 0.0:
                total += r2_iir
            elif r2_name == "Kalandra's Touch" and r1_name != "Kalandra's Touch" and r2_iir == 0.0:
                total += r1_iir

        if ing_pct > 0.0:
            scale_delta = ing_pct / 100.0
            for ring_it in (r1, r2):
                if ring_it is None:
                    continue
                r_glob = {
                    k: v
                    for k, v in (getattr(ring_it, "computed_global", None) or {}).items()
                    if not str(k).startswith("_")
                }
                total += float(r_glob.get("item_rarity", 0.0) or 0.0) * scale_delta

        if "Fists of Stone" in item_names:
            total = min(20.0, total)
        ws_totals.append(total)

    return min(ws_totals) if ws_totals else 0.0


_MOD_GS_LV_RE = re.compile(r"^Grants Skill:\s*Level\s+(\d+)\s+(.+)$")
_MOD_GS_RE = re.compile(r"^Grants Skill:\s*(.+)$")
_MOD_DUAL_RES_RE = re.compile(r"^\+([0-9.]+)% to (Fire|Cold|Lightning) and (Fire|Cold|Lightning) Resistances$")
_MOD_DUAL_ATTR_RE = re.compile(
    r"^\+([0-9.]+) to (Strength|Dexterity|Intelligence) and (Strength|Dexterity|Intelligence)$"
)
_MOD_EXTRA_DMG_RE = re.compile(
    r"^Gain ([0-9.]+)% of (Physical |Elemental |)?Damage as Extra (Fire|Cold|Lightning|Chaos|Physical) Damage$"
)
_MOD_PATTERNS_ZH: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pat), repl)
    for pat, repl in (
        (
            r"^([0-9.]+)% increased Rarity of Items found per Socket(?:ed Rune or Soul Core| filled)$",
            r"每鑲嵌一顆符文或靈魂核心，物品稀有度提高 \1%",
        ),
        (r"^([0-9.]+)% reduced Rarity of Items found$", r"物品稀有度降低 \1%"),
        (r"^You have no Spirit$", r"你沒有精魂"),
        (r"^([0-9.]+)% of [Mm]aximum Life Converted to Energy Shield$", r"\1% 最大生命轉換為能量護盾"),
        (r"^Lose ([0-9.]+)% of maximum Life per second$", r"每秒失去 \1% 最大生命"),
        (r"^([+-]?[0-9.]+)% to all Maximum Elemental Resistances$", r"全部最大元素抗性 \1%"),
        (r"^\+([0-9.]+) to maximum Life$", r"+\1 最大生命"),
        (r"^\+([0-9.]+) to maximum Mana$", r"+\1 最大魔力"),
        (r"^\+([0-9.]+) to maximum Energy Shield$", r"+\1 最大能量護盾"),
        (r"^\+([0-9.]+) to Spirit$", r"+\1 精魂"),
        (r"^\+([0-9.]+) to Armour$", r"+\1 護甲值"),
        (r"^\+([0-9.]+) to Evasion Rating$", r"+\1 閃避值"),
        (r"^\+([0-9.]+) to Accuracy Rating$", r"+\1 命中值"),
        (r"^\+([0-9.]+) to Strength$", r"+\1 力量"),
        (r"^\+([0-9.]+) to Dexterity$", r"+\1 敏捷"),
        (r"^\+([0-9.]+) to Intelligence$", r"+\1 智慧"),
        (r"^\+([0-9.]+) to all Attributes$", r"+\1 全部能力值"),
        (r"^\+([0-9.]+)% to Fire Resistance$", r"+\1% 火焰抗性"),
        (r"^\+([0-9.]+)% to Cold Resistance$", r"+\1% 冰冷抗性"),
        (r"^\+([0-9.]+)% to Lightning Resistance$", r"+\1% 閃電抗性"),
        (r"^\+([0-9.]+)% to Chaos Resistance$", r"+\1% 混沌抗性"),
        (r"^\+([0-9.]+)% to all Elemental Resistances$", r"+\1% 全部元素抗性"),
        (r"^([0-9.]+)% increased Global Physical Damage$", r"增加 \1% 全域物理傷害"),
        (r"^([0-9.]+)% increased Physical Damage$", r"物理傷害提高 \1%"),
        (r"^([0-9.]+)% increased Armour$", r"護甲值提高 \1%"),
        (r"^([0-9.]+)% increased Evasion Rating$", r"閃避值提高 \1%"),
        (r"^([0-9.]+)% increased Energy Shield$", r"能量護盾提高 \1%"),
        (r"^([0-9.]+)% increased Armour and Evasion$", r"護甲與閃避提高 \1%"),
        (r"^([0-9.]+)% increased Armour and Energy Shield$", r"護甲與能量護盾提高 \1%"),
        (r"^([0-9.]+)% increased Evasion and Energy Shield$", r"閃避與能量護盾提高 \1%"),
        (r"^([0-9.]+)% increased Attack Speed$", r"攻擊速度提高 \1%"),
        (
            r"^([0-9.]+)% increased Attack Speed while a Rare or Unique [Ee]nemy is in your Presence$",
            r"你的存在範圍內有稀有或傳奇敵人時，增加 \1% 攻擊速度",
        ),
        (r"^Minions have ([0-9.]+)% increased Attack and Cast Speed$", r"召喚物增加 \1% 攻擊和施法速度"),
        (r"^([0-9.]+)% increased Skill Speed$", r"技能速度提高 \1%"),
        (r"^([0-9.]+)% increased Movement Speed$", r"移動速度提高 \1%"),
        (r"^([0-9.]+)% increased Cooldown Recovery Rate$", r"冷卻時間恢復率提高 \1%"),
        (r"^([0-9.]+)% increased Mana Regeneration Rate$", r"魔力回復速度提高 \1%"),
        (r"^([0-9.]+)% increased Life Regeneration rate$", r"增加 \1% 生命回復率"),
        (r"^([0-9.]+)% increased Armour from Equipped Body Armour$", r"來自已裝備身體護甲的護甲值增加 \1%"),
        (r"^([0-9.]+)% increased Evasion Rating from Equipped Body Armour$", r"來自已裝備身體護甲的閃避值增加 \1%"),
        (r"^([0-9.]+)% increased Energy Shield from Equipped Body Armour$", r"來自已裝備身體護甲的能量護盾增加 \1%"),
        (r"^Regenerate ([0-9.]+) Life per second$", r"每秒回復 \1 點生命"),
        (r"^([0-9.]+) Life Regeneration per second$", r"每秒回復 \1 點生命"),
        (r"^([0-9.]+)% increased Life Recovery from Flasks$", r"藥劑回復的生命提高 \1%"),
        (r"^([0-9.]+)% of Flask Recovery applied Instantly$", r"藥劑回復的 \1% 立即生效"),
        (r"^Grants ([0-9.]+) additional Skill Slot$", r"獲得 \1 個額外技能欄位"),
        (r"^([0-9.]+)% reduced Charm Charges used$", r"護符充能消耗減少 \1%"),
        (r"^([0-9.]+)% increased Stun Threshold$", r"暈眩門檻提高 \1%"),
        (r"^([0-9.]+)% increased Light Radius$", r"照亮範圍提高 \1%"),
        (r"^([0-9.]+)% increased Rarity of Items found$", r"物品稀有度提高 \1%"),
        (r"^([0-9.]+)% increased Armour, Evasion and Energy Shield$", r"護甲、閃避與能量護盾提高 \1%"),
        (r"^\+?([0-9.]+)% of Armour also applies to Elemental Damage$", r"護甲值的 \1% 亦套用於元素傷害"),
        (
            r"^([0-9.]+)% increased Armour, Evasion and Energy Shield from Equipped Shield$",
            r"增加 \1% 來自裝備盾牌的護甲、閃避與能量護盾",
        ),
        (r"^([0-9.]+)% increased Global (?:Defences|Armour, Evasion and Energy Shield)$", r"全域防禦提高 \1%"),
        (r"^([0-9.]+)% reduced Global (?:Defences|Armour, Evasion and Energy Shield)$", r"全域防禦降低 \1%"),
        (r"^([0-9.]+)% increased Cast Speed$", r"施法速度提高 \1%"),
        (r"^([0-9.]+)% reduced Cast Speed$", r"施法速度降低 \1%"),
        (r"^([0-9.]+)% increased Chance to Block$", r"格擋機率提高 \1%"),
        (r"^\+?([0-9.]+)% to Quality of all Skills$", r"所有技能品質 +\1%"),
        (r"^Your Maximum Resistances are ([0-9.]+)%$", r"你的最大抗性為 \1%"),
        (r"^([0-9.]+)% more maximum Physical Attack Damage$", r"最大物理攻擊傷害提高 \1%（更多）"),
        (r"^([0-9.]+)% less minimum Physical Attack Damage$", r"最小物理攻擊傷害降低 \1%（較少）"),
        (r"^Life Flasks gain ([0-9.]+) charges? per Second$", r"生命藥劑每秒獲得 \1 充能"),
        (r"^Mana Flasks gain ([0-9.]+) charges? per Second$", r"魔力藥劑每秒獲得 \1 充能"),
        (r"^([0-9.]+)% increased Flask Life Recovery rate$", r"藥劑生命回復率提高 \1%"),
        (r"^([0-9.]+)% increased Flask Mana Recovery rate$", r"藥劑魔力回復率提高 \1%"),
        (r"^([0-9.]+)% of Damage Recouped as Life$", r"承受傷害的 \1% 轉化為生命回復"),
        (r"^([0-9.]+)% of Damage Recouped as Mana$", r"承受傷害的 \1% 轉化為魔力回復"),
        (r"^Gain ([0-9.]+) Life per Enemy Killed$", r"擊殺敵人時獲得 \1 點生命"),
        (r"^Gain ([0-9.]+) Mana per Enemy Killed$", r"擊殺敵人時獲得 \1 點魔力"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Physical [Dd]amage to Attacks$", r"攻擊附加 \1 至 \2 物理傷害"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Fire [Dd]amage to Attacks$", r"攻擊附加 \1 至 \2 火焰傷害"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Cold [Dd]amage to Attacks$", r"攻擊附加 \1 至 \2 冰冷傷害"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Lightning [Dd]amage to Attacks$", r"攻擊附加 \1 至 \2 閃電傷害"),
        (r"^([0-9.]+)% increased maximum Energy Shield$", r"最大能量護盾提高 \1%"),
        (r"^([0-9.]+)% increased maximum Life$", r"最大生命提高 \1%"),
        (r"^([0-9.]+)% reduced maximum Life$", r"最大生命降低 \1%"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Physical Damage$", r"附加 \1 至 \2 物理傷害"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Fire Damage$", r"附加 \1 至 \2 火焰傷害"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Cold Damage$", r"附加 \1 至 \2 冰冷傷害"),
        (r"^Adds ([0-9.]+) to ([0-9.]+) Lightning Damage$", r"附加 \1 至 \2 閃電傷害"),
        (r"^Leech ([0-9.]+)% of Physical Attack Damage as Mana$", r"偷取 \1% 物理攻擊傷害為魔力"),
        (r"^Leech ([0-9.]+)% of Physical Attack Damage as Life$", r"偷取 \1% 物理攻擊傷害為生命"),
        (r"^Leeches ([0-9.]+)% of Physical Damage as Life$", r"偷取 \1% 物理傷害為生命"),
        (r"^Leeches ([0-9.]+)% of Physical Damage as Mana$", r"偷取 \1% 物理傷害為魔力"),
        (r"^([0-9.]+)% of Physical Damage taken as Fire Damage$", r"承受的 \1% 物理傷害轉為火焰傷害"),
        (r"^([0-9.]+)% of Elemental Damage Converted to Chaos Damage$", r"\1% 元素傷害轉為混沌傷害"),
        (r"^\+([0-9.]+)% to Critical Hit Chance$", r"+\1% 暴擊率"),
        (r"^\+([0-9.]+)% to Critical Damage Bonus$", r"+\1% 暴擊傷害加成"),
        (r"^([0-9.]+)% increased Critical Hit Chance$", r"暴擊率提高 \1%"),
        (r"^([0-9.]+)% increased Critical Damage Bonus$", r"暴擊傷害加成提高 \1%"),
        (r"^\+([0-9.]+) to Level of all Melee Skills$", r"所有近戰技能等級 +\1"),
        (r"^\+([0-9.]+) to Level of all Corrupted Skill Gems$", r"所有已汙染技能寶石等級 +\1"),
        (r"^\+([0-9.]+) to Maximum Darkness$", r"+\1 最大黑暗值"),
        (r"^([0-9.]+)% increased Melee Strike Range with this weapon$", r"使用此武器時近戰打擊範圍提高 \1%"),
        (r"^Hits have ([0-9.]+)% chance to refresh Bleeding Duration$", r"擊中時有 \1% 機率刷新流血持續時間"),
        (r"^Projectile Attacks Chain an additional time$", r"投射物攻擊額外連鎖 1 次"),
        (r"^Ambushing Strikes are Lunaris Boosted$", r"伏擊打擊獲得月神強化"),
        (r"^Gain ([0-9.]+) Tailwind when you enter Stealth$", r"進入潛行時獲得 \1 層順風"),
        (r"^Regenerate ([0-9.]+)% of maximum Life per second$", r"每秒回復 \1% 最大生命"),
        (r"^Cannot be Blinded$", r"不會被致盲"),
        (r"^Inevitable Attack Critical Hits$", r"絕對暴擊"),
        (r"^Has ([0-9.]+) Charm Slots?$", r"有 \1 個護符欄位"),
        (r"^([0-9.]+)% increased Charm Effect Duration$", r"增加 \1% 護符效果持續時間"),
        (r"^([0-9.]+)% reduced Ignite Duration on you$", r"減少 \1% 你身上的點燃持續時間"),
        (r"^([0-9.]+) to ([0-9.]+) Fire Thorns damage$", r"\1 至 \2 點火焰荊棘傷害"),
        (r"^You lose ([0-9.]+)% of maximum Energy Shield per second$", r"你每秒失去 \1% 最大能量護盾"),
        (
            r"^Excess Life Recovery from Leech is applied to Energy Shield$",
            r"生命偷取的溢出生命回復改為套用於能量護盾",
        ),
        (
            r"^(?:Chaos Resistance of Enemies in your Presence is 0|Enemies in your Presence have 0 Chaos Resistance)$",
            r"你存在範圍內敵人的混沌抗性為 0",
        ),
        (r"^Hits with this Weapon Impale ([0-9.]+) times$", r"此武器擊中時附加 \1 層穿刺"),
        (r"^Engage applies Parried on Hit while in Off-hand$", r"置於副手時，無畏突刺擊中施加招架"),
        (r"^Grants a Frenzy Charge on use$", r"使用時獲得 1 顆狂怒球"),
        (r"^No Mana Recovery$", r"無法回復魔力"),
        (r"^This Flask cannot be Used but applies its Effect constantly$", r"此藥劑無法使用，但會持續套用其效果"),
        (r"^([0-9.]+)% reduced Amount Recovered$", r"減少 \1% 恢復量"),
        (r"^([0-9.]+)% increased maximum Charges$", r"最大充能次數提高 \1%"),
        (r"^([0-9.]+)% increased Amount Recovered$", r"增加 \1% 恢復量"),
        (r"^([0-9.]+)% increased Mana Recovered$", r"增加 \1% 魔力恢復"),
        (r"^([0-9.]+)% increased Life Recovered$", r"增加 \1% 生命恢復"),
        (r"^Removes ([0-9.]+)% of Mana Recovered from Life when used$", r"使用時，會扣除魔力恢復值 \1% 的生命"),
        (r"^Removes ([0-9.]+)% of Life Recovered from Mana when used$", r"使用時，會扣除生命恢復值 \1% 的魔力"),
        (r"^([0-9.]+)% more Recovery if used while on Low Mana$", r"在低魔力狀態使用時，恢復量額外提高 \1%"),
        (r"^([0-9.]+)% more Recovery if used while on Low Life$", r"在低生命狀態使用時，恢復量額外提高 \1%"),
        (r"^([0-9.]+)% of Recovery applied Instantly$", r"恢復量的 \1% 立即生效"),
        (r"^Instant Recovery$", r"立即回復"),
        (r"^Gains ([0-9.]+) Charges per Second$", r"每秒獲得 \1 次充能"),
        (r"^Used when you become Frozen$", r"當你被冰凍時使用"),
        (r"^Used when you become Stunned$", r"當你被暈眩時使用"),
        (r"^Used when you start Bleeding$", r"當你開始流血時使用"),
        (r"^Used when you take Fire damage from a Hit$", r"當你被火焰傷害擊中時使用"),
        (r"^Used when you take Cold damage from a Hit$", r"當你被冰冷傷害擊中時使用"),
        (r"^Used when you take Lightning damage from a Hit$", r"當你被閃電傷害擊中時使用"),
        (r"^Used when you take Chaos damage from a Hit$", r"當你被混沌傷害擊中時使用"),
        (r"^Parried Debuff lasts(?: for)? an? additional \+?([0-9.]+) seconds?$", r"招架減益效果持續時間延長 \1 秒"),
        (r"^([0-9.]+)% increased Parried Debuff Magnitude$", r"招架減益效果強度提高 \1%"),
        (r"^([0-9.]+)% increased Flask Charges gained$", r"藥劑充能獲取提高 \1%"),
        (r"^([0-9.]+)% of Skill Mana Costs Converted to Life Costs$", r"\1% 技能魔力消耗轉換為生命消耗"),
        (
            r"^([0-9.]+)% Life Recovery from Flasks also applies to Runic Ward$",
            r"藥劑的 \1% 生命恢復同時套用至符文保護",
        ),
        (r"^([0-9.]+)% increased Runic Ward Regeneration Rate$", r"符文保護回復率提高 \1%"),
        (r"^\+([0-9.]+) to maximum Runic Ward$", r"+\1 最大符文保護"),
        (r"^Grenade Skills have \+?([0-9.]+) Cooldown Uses?$", r"擲彈技能有 +\1 次冷卻使用次數"),
        (
            r"^Skills used while Readied have ([0-9.]+)% increased Area of Effect$",
            r"蓄勢待發時使用的技能效果範圍提高 \1%",
        ),
        (r"^([0-9.]+)% increased Area of Effect for Attacks$", r"攻擊增加 \1% 範圍效果"),
        (r"^Culling Strike against Unique Enemies$", r"對傳奇敵人具有撲殺效果"),
        (r"^Purifies on Killing Blow$", r"致命一擊時淨化"),
        (r"^Hits against you have ([0-9.]+)% reduced Critical Damage Bonus$", r"對你的擊中減少 \1% 暴擊傷害加成"),
        (r"^([0-9.]+)% reduced Elemental Ailment Duration on you$", r"你身上的元素異常狀態持續時間減少 \1%"),
        (r"^\+([0-9.]+)% to all maximum Resistances$", r"+\1% 所有最大抗性"),
        (r"^\+([0-9.]+)% to maximum Elemental Resistances$", r"+\1% 最大元素抗性"),
        (r"^\+([0-9.]+)% to maximum Fire Resistance$", r"+\1% 最大火焰抗性"),
        (r"^\+([0-9.]+)% to maximum Cold Resistance$", r"+\1% 最大冰冷抗性"),
        (r"^\+([0-9.]+)% to maximum Lightning Resistance$", r"+\1% 最大閃電抗性"),
        (r"^\+([0-9.]+)% to maximum Chaos Resistance$", r"+\1% 最大混沌抗性"),
        (r"^([0-9.]+)% increased Chaos Damage$", r"混沌傷害提高 \1%"),
        (r"^([0-9.]+)% of Physical Damage taken as Cold Damage$", r"承受的 \1% 物理傷害轉為冰冷傷害"),
        (r"^([0-9.]+)% of Physical Damage taken as Lightning Damage$", r"承受的 \1% 物理傷害轉為閃電傷害"),
        (r"^Reflects the effects of your other Ring$", r"複製你另一枚戒指的效果"),
        (r"^Reflects (?:your )?opposite Ring$", r"複製對側戒指效果"),
        (
            r"^All Mage's Legacies have ([0-9.]+)% increased effect per duplicate Mage's Legacy you have$",
            r"每擁有一件重複的魔遺，所有魔遺效果提高 \1%",
        ),
        (
            r"^Mageblood Legacy \(Diamond\): ([0-9.]+)% increased Critical Hit Chance$",
            r"魔血傳承（鑽石）：暴擊率提高 \1%",
        ),
        (
            r"^Mageblood Legacy \(Quicksilver\): ([0-9.]+)% increased Movement Speed$",
            r"魔血傳承（水銀）：移動速度提高 \1%",
        ),
        (
            r"^Mageblood Legacy \(Bismuth\): \+([0-9.]+)% to all Elemental Resistances$",
            r"魔血傳承（鉍金）：+\1% 全部元素抗性",
        ),
        (r"^Corrupted$", r"已汙染"),
        (r"^Sanctified$", r"已聖化"),
        (r"^Desecrated$", r"已褻瀆"),
        (r"^([0-9.]+)% increased Flammability Magnitude$", r"易燃幅度提高 \1%"),
        (r"^([0-9.]+)% increased Freeze Buildup$", r"冰凍累積提高 \1%"),
        (r"^([0-9.]+)% increased Freeze Duration on Enemies$", r"敵人身上的冰凍持續時間提高 \1%"),
        (r"^([0-9.]+)% increased Stun Buildup$", r"暈眩累積提高 \1%"),
        (r"^([0-9.]+)% increased Stun Duration on Enemies$", r"敵人身上的暈眩持續時間提高 \1%"),
        (r"^([0-9.]+)% increased Elemental Ailment Magnitude$", r"元素異常狀態幅度提高 \1%"),
        (r"^([0-9.]+)% increased Magnitude of Ailments you inflict$", r"你施加的異常狀態幅度提高 \1%"),
        (r"^([0-9.]+)% increased Chance to inflict Elemental Ailments$", r"施加元素異常狀態的機率提高 \1%"),
        (r"^([0-9.]+)% increased Flask Effect Duration$", r"藥劑效果持續時間提高 \1%"),
        (r"^([0-9.]+)% reduced Flask Charges used$", r"藥劑充能消耗減少 \1%"),
        (r"^([0-9.]+)% increased Charm Charges gained$", r"護符充能獲取提高 \1%"),
    )
)


_MOD_REDUCED_SURR_RE = re.compile(r"^(-?[0-9.]+)% reduced Attack Damage while Surrounded$")


@functools.lru_cache(maxsize=4096)
def _loc_mod_line(line: str, locale: ExportLocale) -> str:
    """Translate PoE2DB item affix stat line cleanly into zh_TW without leaving raw English stat names."""
    s = line.strip()
    if _is_hidden_datamine_line(s):
        return ""
    if locale != "zh_TW":
        return line
    if m_rsurr := _MOD_REDUCED_SURR_RE.match(s):
        raw_v = m_rsurr.group(1)
        if raw_v.startswith("-"):
            return f"被包圍時，增加{raw_v[1:]}%攻擊傷害"
        return f"被包圍時，減少{raw_v}%攻擊傷害"
    m_gs_lv = _MOD_GS_LV_RE.match(s)
    if m_gs_lv:
        return f"賦予技能：等級 {m_gs_lv.group(1)} {_loc_skill(m_gs_lv.group(2).strip(), locale)}"
    m_gs = _MOD_GS_RE.match(s)
    if m_gs:
        return f"賦予技能：{_loc_skill(m_gs.group(1).strip(), locale)}"
    if m_dual_res := _MOD_DUAL_RES_RE.match(s):
        return f"+{m_dual_res.group(1)}% {_ZH_ELE[m_dual_res.group(2)]}與{_ZH_ELE[m_dual_res.group(3)]}抗性"
    if m_dual_attr := _MOD_DUAL_ATTR_RE.match(s):
        return f"+{m_dual_attr.group(1)} {_ZH_ATTR[m_dual_attr.group(2)]}與{_ZH_ATTR[m_dual_attr.group(3)]}"
    if m_extra := _MOD_EXTRA_DMG_RE.match(s):
        src_prefix = f"{_ZH_ELE[m_extra.group(2).strip()]}" if m_extra.group(2) else ""
        return f"獲得 {m_extra.group(1)}% {src_prefix}傷害的額外{_ZH_ELE[m_extra.group(3)]}傷害"
    for pat, repl in _MOD_PATTERNS_ZH:
        m = pat.match(s)
        if m:
            return m.expand(repl)
    if (via_tmpl := _loc_via_mod_templates(s)) is not None:
        return via_tmpl
    return s


_ZH_JEWEL_EXACT: Mapping[str, str] = {
    "UNIQUE JEWEL:": "傳奇珠寶：",
    "JEWEL:": "珠寶：",
    "Ruby": "紅寶石",
    "Emerald": "翠綠寶石",
    "Sapphire": "藍寶石",
    "Diamond": "鑽石",
    "Time-Lost Diamond": "時光失落鑽石",
    "Time-Lost Ruby": "時光失落紅寶石",
    "Time-Lost Emerald": "時光失落翠綠寶石",
    "Time-Lost Sapphire": "時光失落藍寶石",
    "Rare Ruby": "稀有紅寶石",
    "Rare Emerald": "稀有翠綠寶石",
    "Rare Sapphire": "稀有藍寶石",
    "Prism of Belief": "信仰稜鏡",
    "Against the Darkness": "力抗黑暗",
    "Heart of the Well": "水井之心",
    "From Nothing": "無中生有",
    "Controlled Metamorphosis": "受控變形",
    "Megalomaniac": "妄想症",
    "Flesh Crucible": "血肉熔爐",
    "Grand Spectrum": "巨光譜",
    "The Adorned": "朝氣之靈",
    "Vaal Jewels": "瓦爾珠寶",
    "Upgrades Radius to Medium": "範圍升級為中型",
    "Upgrades Radius to Large": "範圍升級為大型",
    "25% reduced Effect of Small Passive Skills in Radius": "範圍內小型天賦效果減少 25%",
    "Passives in Radius can be Allocated without being connected to your tree": "範圍內的天賦不需連線即可配置",
}
_ZH_ELE = {
    "Fire": "火焰",
    "Cold": "冰冷",
    "Lightning": "閃電",
    "Chaos": "混沌",
    "Physical": "物理",
    "Elemental": "元素",
}
_ZH_DMG_TAG = {
    **_ZH_ELE,
    "Attack": "攻擊",
    "Melee": "近戰",
    "Area": "範圍",
    "Projectile": "投射物",
    "Spell": "法術",
}
_ZH_WGRP = {
    "Swords": "劍類",
    "Daggers": "匕首",
    "Two Handed Weapons": "雙手武器",
    "One Handed Weapons": "單手武器",
    "Maces": "錘類",
    "Axes": "斧類",
    "Bows": "弓類",
    "Quarterstaves": "長杖",
}
_ZH_POOL = {"Life": "生命", "Mana": "魔力", "Energy Shield": "能量護盾"}
_ZH_ATTR = {"Strength": "力量", "Dexterity": "敏捷", "Intelligence": "智慧"}


_JEWEL_PER_ATTR_RE = re.compile(r"^([0-9.]+)% (increased|reduced) (.+) per 10 (Strength|Dexterity|Intelligence)$")
_JEWEL_PER_ATTR_PHRASE_MAP: dict[str, str] = {
    "Spell Damage": "法術傷害",
    "Attack Damage": "攻擊傷害",
    "Melee Damage": "近戰傷害",
    "Projectile Damage": "投射物傷害",
    "Physical Damage": "物理傷害",
    "Elemental Damage": "元素傷害",
    "Fire Damage": "火焰傷害",
    "Cold Damage": "冰冷傷害",
    "Lightning Damage": "閃電傷害",
    "Chaos Damage": "混沌傷害",
    "Area of Effect": "效果範圍",
    "Attack Speed": "攻擊速度",
    "Cast Speed": "施放速度",
    "Evasion Rating": "閃避值",
    "Energy Shield": "能量護盾",
    "Armour": "護甲值",
    "Life": "生命",
    "Mana": "魔力",
    "Spirit": "精魂",
}
_JEWEL_PER_ATTR_WORD_PATS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"\b{re.escape(en_w)}\b"), zh_w)
    for en_w, zh_w in (
        ("Spell", "法術"),
        ("Attack", "攻擊"),
        ("Melee", "近戰"),
        ("Projectile", "投射物"),
        ("Physical", "物理"),
        ("Elemental", "元素"),
        ("Fire", "火焰"),
        ("Cold", "冰冷"),
        ("Lightning", "閃電"),
        ("Chaos", "混沌"),
        ("Damage", "傷害"),
        ("Speed", "速度"),
        ("Area of Effect", "效果範圍"),
        ("Evasion Rating", "閃避值"),
        ("Energy Shield", "能量護盾"),
        ("Armour", "護甲值"),
        ("Life", "生命"),
        ("Mana", "魔力"),
        ("Spirit", "精魂"),
    )
)
_JEWEL_BODY_STAT_ZH: dict[str, str] = {
    "Armour": "護甲值",
    "Evasion Rating": "閃避值",
    "Energy Shield": "能量護盾",
}
_JEWEL_BODY_ARMOUR_RE = re.compile(
    r"^([0-9.]+)% increased (Armour|Evasion Rating|Energy Shield) from Equipped Body Armour$"
)
_JEWEL_LIFE_REGEN_RE = re.compile(r"^([0-9.]+)% increased Life Regeneration rate$")
_JEWEL_PRESENCE_AS_RE = re.compile(
    r"^([0-9.]+)% increased Attack Speed while a Rare or Unique [Ee]nemy is in your Presence$"
)
_JEWEL_MINION_ASCS_RE = re.compile(r"^Minions have ([0-9.]+)% increased Attack and Cast Speed$")
_JEWEL_PLUS_SKILL_LV_RE = re.compile(r"^\+(\d+) to Level of all (.+) Skills$")
_JEWEL_RADIUS_ALSO_GRANT_RE = re.compile(r"^(Small|Notable) Passive Skills in Radius also grant (.+)$")
_JEWEL_RADIUS_EFFECT_RE = re.compile(r"^([0-9.]+)% increased Effect of (Small|Notable) Passive Skills in Radius$")
_JEWEL_ALLOCATES_RE = re.compile(r"^Allocates (.+)$")
_JEWEL_FROM_NOTHING_NAME_RE = re.compile(r"^From Nothing\s*\((.+)\)$")
_JEWEL_ALLOCATED_VIA_FN_RE = re.compile(r"^Allocated via From Nothing\s*\((.+)\)$")
_JEWEL_ALLOCATED_VIA_CM_RE = re.compile(r"^Allocated via Controlled Metamorphosis\s*\((.+?)\s*Ring\)$")
_JEWEL_RING_SIZE_ZH: dict[str, str] = {
    "Very Small": "極小型",
    "Small": "小型",
    "Medium": "中型",
    "Large": "大型",
    "Very Large": "極大型",
    "Massive": "巨大",
}
_JEWEL_PASSIVES_RADIUS_OF_RE = re.compile(
    r"^Passives in [Rr]adius of (.+) can be Allocated without being connected to your tree$"
)
_JEWEL_RAGE_HIT_RE = re.compile(r"^Gain ([0-9.]+) Rage on Melee Hit$")
_JEWEL_EXTRA_DMG_RE = re.compile(r"^Gain ([0-9.]+)% of Damage as Extra (Fire|Cold|Lightning|Chaos|Physical) Damage$")
_JEWEL_INC_DMG_RE = re.compile(
    r"^([0-9.]+)% increased (Attack|Melee|Physical|Elemental|Fire|Cold|Lightning|Chaos|Area|Projectile|Spell) Damage$"
)
_JEWEL_WGRP_RE = re.compile(
    r"^([0-9.]+)% increased (Damage|Attack Speed) with (Swords|Daggers|Two Handed Weapons|One Handed Weapons|Maces|Axes|Bows|Quarterstaves)$"
)
_JEWEL_INC_POOL_RE = re.compile(r"^([0-9.]+)% increased maximum (Life|Mana|Energy Shield)$")
_JEWEL_INC_ATTR_RE = re.compile(r"^([0-9.]+)% increased (Strength|Dexterity|Intelligence)$")
_JEWEL_MAX_RES_RE = re.compile(r"^\+([0-9.]+)% to Maximum (Fire|Cold|Lightning|Chaos) Resistance$")
_JEWEL_RECOVER_KILL_RE = re.compile(r"^Recover ([0-9.]+)% of (Life|Mana|Energy Shield) on Kill$")
_JEWEL_PEN_RES_RE = re.compile(r"^Penetrates ([0-9.]+)% (Fire|Cold|Lightning|Elemental) Resistance$")
_JEWEL_PATTERNS_ZH: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pat), repl)
    for pat, repl in (
        (r"^([0-9.]+)% increased Global Physical Damage$", r"增加 \1% 全域物理傷害"),
        (r"^([0-9.]+)% increased Critical Hit Chance for Attacks$", r"攻擊暴擊率提高 \1%"),
        (r"^([0-9.]+)% increased Critical Damage Bonus for Attacks$", r"攻擊暴擊傷害加成提高 \1%"),
        (r"^([0-9.]+)% increased Area of Effect$", r"效果範圍提高 \1%"),
        (r"^([0-9.]+)% increased Accuracy Rating$", r"命中值提高 \1%"),
        (r"^([0-9.]+)% increased Cooldown Recovery Rate$", r"冷卻時間恢復率提高 \1%"),
        (r"^([0-9.]+)% increased Damage against Rare and Unique Enemies$", r"對稀有與傳奇敵人傷害提高 \1%"),
        (r"^([0-9.]+)% increased Damage with Hits against Rare and Unique Enemies$", r"擊中稀有與傳奇敵人傷害提高 \1%"),
        (r"^([0-9.]+)% increased (?:Magnitude of )?Bleeding(?: you inflict| Magnitude)?$", r"流血幅度提高 \1%"),
        (
            r"^([0-9.]+)% increased Magnitude of Damaging Ailments you inflict with Critical Hits$",
            r"增加 \1% 你以暴擊施加之傷害型異常狀態的幅度",
        ),
        (
            r"^([0-9.]+)% increased Armour, Evasion and Energy Shield from Equipped Shield$",
            r"增加 \1% 來自裝備盾牌的護甲、閃避與能量護盾",
        ),
        (r"^\+?([0-9.]+)% of Armour also applies to Elemental Damage$", r"護甲值的 \1% 亦套用於元素傷害"),
        (r"^([0-9.]+)% increased Freeze Buildup$", r"冰凍累積提高 \1%"),
        (r"^([0-9.]+)% increased Shock Chance$", r"感電機率提高 \1%"),
        (r"^([0-9.]+)% increased Ignite Chance$", r"點燃機率提高 \1%"),
        (r"^([0-9.]+)% increased Stun Buildup$", r"暈眩累積提高 \1%"),
        (r"^([0-9.]+)% increased Presence Area of Effect$", r"存在範圍提高 \1%"),
        (r"^([0-9.]+)% increased Effect of Warcries$", r"戰吼效果提高 \1%"),
        (r"^([0-9.]+)% increased Warcry Speed$", r"戰吼速度提高 \1%"),
        (r"^([0-9.]+)% increased Spirit$", r"精魂提高 \1%"),
        (r"^\+([0-9.]+) to Maximum Rage$", r"最大盛怒 +\1"),
        (
            r"^([0-9.]+)% increased Maximum Life per socketed Grand Spectrum$",
            r"每顆鑲嵌的巨光譜增加 \1% 最大生命",
        ),
        (
            r"^([0-9.]+)% increased Spirit per socketed Grand Spectrum$",
            r"每顆鑲嵌的巨光譜增加 \1% 精魂",
        ),
        (
            r"^\+([0-9.]+)% to all Elemental Resistances per socketed Grand Spectrum$",
            r"每顆鑲嵌的巨光譜 +\1% 全元素抗性",
        ),
        (
            r"^([0-9.]+)% increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels$",
            r"增加 \1% 含有已汙染魔法珠寶的珠寶插槽天賦效果",
        ),
        (
            r"^([0-9.]+)% increased Effect of Jewel Socket Passive Skills containing Corrupted Rare Jewels$",
            r"增加 \1% 含有已汙染稀有珠寶的珠寶插槽天賦效果",
        ),
        (
            r"^([0-9.]+)% increased Effect of Corrupted Magic Jewels$",
            r"已汙染魔法珠寶效果提高 \1%",
        ),
    )
)
# CRITICAL: preserve exact sequential order (e.g. "being" -> "" affects word boundaries of subsequent words).
_JEWEL_FALLBACK_WORD_PATS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"\b{re.escape(en_w)}\b", re.IGNORECASE), zh_w)
    for en_w, zh_w in (
        ("Physical Damage", "物理傷害"),
        ("Elemental Damage", "元素傷害"),
        ("Chaos Damage", "混沌傷害"),
        ("Fire Damage", "火焰傷害"),
        ("Cold Damage", "冰冷傷害"),
        ("Lightning Damage", "閃電傷害"),
        ("Attack Damage", "攻擊傷害"),
        ("Melee Damage", "近戰傷害"),
        ("Attack Speed", "攻擊速度"),
        ("Skill Speed", "技能速度"),
        ("Movement Speed", "移動速度"),
        ("Critical Hit Chance", "暴擊率"),
        ("Critical Damage Bonus", "暴擊傷害加成"),
        ("Energy Shield", "能量護盾"),
        ("Evasion Rating", "閃避值"),
        ("Accuracy Rating", "命中值"),
        ("Area of Effect", "效果範圍"),
        ("Cooldown Recovery Rate", "冷卻回復速度"),
        ("Maximum Life", "最大生命"),
        ("maximum Life", "最大生命"),
        ("Maximum Mana", "最大魔力"),
        ("maximum Mana", "最大魔力"),
        ("Rare and Unique Enemies", "稀有與傳奇敵人"),
        ("Two Handed", "雙手"),
        ("One Handed", "單手"),
        ("Armour", "護甲值"),
        ("Evasion", "閃避"),
        ("Resistances", "抗性"),
        ("Resistance", "抗性"),
        ("Life", "生命"),
        ("Mana", "魔力"),
        ("Spirit", "精魂"),
        ("Rage", "盛怒"),
        ("Bleeding", "流血"),
        ("Ignite", "點燃"),
        ("Freeze", "冰凍"),
        ("Shock", "感電"),
        ("Impale", "穿刺"),
        ("Warcry", "戰吼"),
        ("Warcries", "戰吼"),
        ("Melee", "近戰"),
        ("Attacks", "攻擊"),
        ("Attack", "攻擊"),
        ("Hits", "擊中"),
        ("Hit", "擊中"),
        ("Ailments", "異常狀態"),
        ("Damage", "傷害"),
        ("increased", "提高"),
        ("reduced", "減少"),
        ("more", "更多"),
        ("less", "更少"),
        ("with", "使用"),
        ("from", "來自"),
        ("per", "每"),
        ("against", "對"),
        ("while", "於"),
        ("when", "當"),
        ("Enemies", "敵人"),
        ("Enemy", "敵人"),
        ("Swords", "劍類"),
        ("Daggers", "匕首"),
        ("Weapons", "武器"),
        ("Skills", "技能"),
        ("Skill", "技能"),
        ("Gain", "獲得"),
        ("Chance", "機率"),
        ("Duration", "持續時間"),
        ("Magnitude", "幅度"),
        ("Recovery", "回復"),
        ("Regeneration", "回復"),
        ("Recharge", "充能"),
        ("Rate", "速度"),
        ("Bonus", "加成"),
        ("Effect", "效果"),
        ("Radius", "範圍"),
        ("Strength", "力量"),
        ("Dexterity", "敏捷"),
        ("Intelligence", "智慧"),
        ("Attributes", "能力值"),
        ("Stun", "暈眩"),
        ("Threshold", "門檻"),
        ("Block", "格擋"),
        ("Leech", "偷取"),
        ("Recouped", "轉化回復"),
        ("Flasks", "藥劑"),
        ("Flask", "藥劑"),
        ("Charges", "充能"),
        ("Presence", "存在範圍"),
        ("Equipped", "裝備的"),
        ("Shield", "盾牌"),
        ("Body", "胸甲"),
        ("Helmet", "頭盔"),
        ("Gloves", "手套"),
        ("Boots", "鞋子"),
        ("Surrounded", "被包圍"),
        ("Allocated", "配置"),
        ("Ring", "環"),
        ("Medium", "中型"),
        ("Large", "大型"),
        ("Small", "小型"),
        ("Very", "極"),
        ("Massive", "巨型"),
        ("Only", "僅"),
        ("affects", "影響"),
        ("Passives", "天賦"),
        ("Passive", "天賦"),
        ("Notable", "核心"),
        ("grant", "賦予"),
        ("also", "亦"),
        ("without", "無需"),
        ("being", ""),
        ("connected", "連線"),
        ("your", "你的"),
        ("tree", "天賦樹"),
        ("have", "擁有"),
        ("least", "至少"),
        ("faster", "加快"),
        ("start", "開始"),
        ("delay", "延遲"),
        ("inflict", "施加"),
        ("inflicted", "施加的"),
        ("Break", "破壞"),
        ("Buildup", "累積"),
        ("Cost", "消耗"),
        ("gained", "獲得"),
        ("used", "消耗"),
    )
)


@functools.lru_cache(maxsize=4096)
def _loc_jewel_line(line: str, locale: ExportLocale) -> str:
    """Translate jewel header labels, names, bases, and mod lines cleanly into ``zh_TW``."""
    if locale != "zh_TW":
        return line

    s = line.strip()
    if s in _ZH_JEWEL_EXACT:
        return _ZH_JEWEL_EXACT[s]
    if s.startswith(("Greater ", "Grand ")):
        pref = "進階" if s.startswith("Greater ") else "宏偉"
        rest = s.split(" ", 1)[1]
        return pref + _ZH_JEWEL_EXACT.get(rest, rest)
    if m := _JEWEL_FROM_NOTHING_NAME_RE.match(s):
        return f"無中生有（{_loc_keystone(m.group(1).strip(), locale)}）"
    if m := _JEWEL_ALLOCATED_VIA_FN_RE.match(s):
        return f"透過無中生有（{_loc_keystone(m.group(1).strip(), locale)}）配置"
    if m := _JEWEL_ALLOCATED_VIA_CM_RE.match(s):
        rlbl = m.group(1).strip()
        return f"透過受控變形（{_JEWEL_RING_SIZE_ZH.get(rlbl, rlbl)}環）配置"
    if m := _JEWEL_PASSIVES_RADIUS_OF_RE.match(s):
        return f"{_loc_keystone(m.group(1).strip(), locale)} 範圍內的天賦不需連線即可配置"
    if m := _JEWEL_PER_ATTR_RE.match(s):
        attr_zh = _ZH_ATTR[m.group(4)]
        phrase = m.group(3)
        phrase_zh = _JEWEL_PER_ATTR_PHRASE_MAP.get(phrase)
        if phrase_zh is None:
            phrase_zh = phrase
            for pat_w, zh_w in _JEWEL_PER_ATTR_WORD_PATS:
                phrase_zh = pat_w.sub(zh_w, phrase_zh)
        verb_zh = "提高" if m.group(2) == "increased" else "降低"
        return f"每 10 點{attr_zh}：{phrase_zh}{verb_zh} {m.group(1)}%"
    if m := _JEWEL_BODY_ARMOUR_RE.match(s):
        return f"來自已裝備身體護甲的{_JEWEL_BODY_STAT_ZH[m.group(2)]}增加 {m.group(1)}%"
    if m := _JEWEL_LIFE_REGEN_RE.match(s):
        return f"增加 {m.group(1)}% 生命回復率"
    if m := _JEWEL_PRESENCE_AS_RE.match(s):
        return f"你的存在範圍內有稀有或傳奇敵人時，增加 {m.group(1)}% 攻擊速度"
    if m := _JEWEL_MINION_ASCS_RE.match(s):
        return f"召喚物增加 {m.group(1)}% 攻擊和施法速度"
    mod_tr = _loc_mod_line(s, locale)
    if mod_tr != s:
        return mod_tr
    if m := _JEWEL_PLUS_SKILL_LV_RE.match(s):
        return f"所有{_loc_skill(m.group(2), locale)}技能等級 +{m.group(1)}"
    if m := _JEWEL_RADIUS_ALSO_GRANT_RE.match(s):
        kind = "小型" if m.group(1) == "Small" else "核心"
        return f"範圍內{kind}天賦額外賦予：{_loc_jewel_line(m.group(2), locale)}"
    if m := _JEWEL_RADIUS_EFFECT_RE.match(s):
        kind = "小型" if m.group(2) == "Small" else "核心"
        return f"範圍內{kind}天賦效果提高 {m.group(1)}%"
    if m := _JEWEL_ALLOCATES_RE.match(s):
        nm = m.group(1).strip()
        return f"配置 {_loc_anoint(nm, locale)}"
    if m := _JEWEL_RAGE_HIT_RE.match(s):
        return f"近戰擊中獲得 {m.group(1)} 點盛怒"
    if m := _JEWEL_EXTRA_DMG_RE.match(s):
        return f"獲得 {m.group(1)}% 傷害的額外{_ZH_ELE[m.group(2)]}傷害"
    if m := _JEWEL_INC_DMG_RE.match(s):
        return f"{_ZH_DMG_TAG[m.group(2)]}傷害提高 {m.group(1)}%"
    if m := _JEWEL_WGRP_RE.match(s):
        stat_zh = "傷害" if m.group(2) == "Damage" else "攻擊速度"
        return f"{_ZH_WGRP[m.group(3)]}{stat_zh}提高 {m.group(1)}%"
    if m := _JEWEL_INC_POOL_RE.match(s):
        return f"最大{_ZH_POOL[m.group(2)]}提高 {m.group(1)}%"
    if m := _JEWEL_INC_ATTR_RE.match(s):
        return f"{_ZH_ATTR[m.group(2)]}提高 {m.group(1)}%"
    if m := _JEWEL_MAX_RES_RE.match(s):
        return f"最大{_ZH_ELE[m.group(2)]}抗性 +{m.group(1)}%"
    if m := _JEWEL_RECOVER_KILL_RE.match(s):
        return f"擊殺時回復 {m.group(1)}% {_ZH_POOL[m.group(2)]}"
    if m := _JEWEL_PEN_RES_RE.match(s):
        return f"穿透 {m.group(1)}% {_ZH_ELE[m.group(2)]}抗性"
    for pat, repl in _JEWEL_PATTERNS_ZH:
        m = pat.match(s)
        if m:
            return m.expand(repl)
    # Clean phrase-level fallback so ZERO raw English words leak into zh_TW jewel tooltips
    out = s
    for pat_w, zh_w in _JEWEL_FALLBACK_WORD_PATS:
        out = pat_w.sub(zh_w, out)
    return out


def _loc_mastery(nid: str, locale: ExportLocale) -> str:
    if locale == "zh_TW" and nid in _ZH_MASTERIES:
        return _ZH_MASTERIES[nid]
    nd = tg.load_raw_tree()["nodes"].get(str(nid), {})
    return str(nd.get("name") or nid)


def _loc_stage(stage: StageSpec, locale: ExportLocale) -> str:
    if locale == "zh_TW":
        return _ZH_STAGE_NAMES.get(stage.name, stage.name)
    return _EN_STAGE_NAMES.get(stage.name, stage.name)


def _ascendancy_display_name(asc_id: str, locale: ExportLocale) -> str:
    if not asc_id:
        return ""
    if locale == "zh_TW" and asc_id in _ZH_ASCENDANCIES:
        return _ZH_ASCENDANCIES[asc_id]
    raw = tg.load_raw_tree()
    for cls in raw.get("classes", ()):
        for a in cls.get("ascendancies", ()):
            if str(a.get("id")) == asc_id and a.get("name"):
                return str(a["name"])
    return asc_id


def _class_and_asc_ids(class_name: str, asc_id: str) -> tuple[int, int, str]:
    """Resolve PoB2 ``(class_id, ascend_class_id, ascend_class_name)`` directly from ``tree-1.0.0.json``."""
    raw = tg.load_raw_tree()
    for c_idx, cls in enumerate(raw.get("classes", ())):
        if str(cls.get("name")) == class_name:
            if not asc_id:
                return (c_idx, 0, "None")
            for a_idx, asc in enumerate(cls.get("ascendancies", ()), start=1):
                if str(asc.get("id")) == asc_id:
                    return (c_idx, a_idx, str(asc.get("name") or asc_id))
            return (c_idx, 0, "None")
    return (0, 0, "None")


# ===========================================================================
# 2. Item PoB2 Text Renderer (Zero global `im.BASES` mutation)
# ===========================================================================


def format_unified_pob_item(item: im.LiteralItem) -> str:
    """Format any ``core.item_model.LiteralItem`` as valid PoB2 item text using ``catalog.all_base_items()``."""
    lines: list[str] = [f"Rarity: {item.rarity.upper()}", item.name, item.base_name]
    if item.quality > 0:
        lines.append(f"Quality: {int(item.quality)}")
    sock_count = max(
        len(item.augments),
        int(item.computed_global.get("socket_count", 0) or 0) or int(getattr(item, "socket_count", 0) or 0),
    )
    if sock_count > 0:
        lines.append("Sockets: " + " ".join(["S"] * sock_count))
    lines.append(f"Item Level: {int(item.ilvl)}")

    if item.implicit_lines_override is not None:
        imps = list(item.implicit_lines_override)
    else:
        bdef = cat.all_base_items().get(item.base_name)
        imps = list(bdef.implicit_lines) if (bdef is not None and bdef.implicit_lines) else []
    if item.anoint_name:
        imps.append(f"Allocates {item.anoint_name}")
    for c_imp in getattr(item, "corrupted_implicit_lines", ()) or ():
        c_clean = str(c_imp).strip()
        if c_clean and c_clean not in imps:
            imps.append(c_clean)

    lines.append(f"Implicits: {len(imps)}")
    lines.extend(imps)

    trailing: list[str] = []

    def _emit_explicit_line(raw_ln: str, *, is_desecrated: bool = False) -> None:
        clean = raw_ln.strip()
        if not clean or _is_hidden_datamine_line(clean):
            return
        if clean in ("Corrupted", "Sanctified"):
            if clean not in trailing:
                trailing.append(clean)
            return
        # PoB2 v0.26.0 parses raw stat lines directly and silently ignores `'Mageblood Legacy (...): '` prefixes!
        if clean.startswith("Mageblood Legacy (") and "): " in clean:
            clean = clean.split("): ", 1)[1].strip()
        if is_desecrated and not clean.startswith("{desecrated}"):
            clean = f"{{desecrated}}{clean}"
        lines.append(clean)

    for affix in item.affixes:
        affix_desecrated = bool(getattr(affix, "is_desecrated", False))
        for ln in affix.text.splitlines():
            _emit_explicit_line(ln, is_desecrated=affix_desecrated)
    for ln in item.unique_lines:
        _emit_explicit_line(ln)

    sc_mult = 1.0 + float(item.computed_global.get("soul_core_effect_pct", 0.0) or 0.0) / 100.0
    aug_mult = 1.0 + float(item.computed_global.get("socketed_augment_effect_pct", 0.0) or 0.0) / 100.0
    for aug_name in item.augments:
        aug_def = im._resolve_augment(aug_name)
        if aug_def is not None:
            is_soul_core = ("soul core" in aug_def.name.lower()) or ("soul core" in aug_name.lower())
            eff_mult = (sc_mult * aug_mult) if (is_soul_core and sc_mult != 1.0) else aug_mult
            for aug_line in aug_def.text.splitlines():
                aug_clean = aug_line.strip()
                if aug_clean:
                    if (
                        eff_mult != 1.0
                        and not _is_hidden_datamine_line(aug_clean)
                        and not aug_clean.lower().startswith(("grants ", "only ", "limited "))
                    ):
                        aug_clean = re.sub(
                            r"\d+(?:\.\d+)?",
                            lambda m, _em=eff_mult: str(math.floor(float(m.group(0)) * _em + 1e-9)),
                            aug_clean,
                        )
                    lines.append(f"{{crafted}}{aug_clean}")

    if (getattr(item, "is_corrupted", False) or getattr(item, "corrupted", False)) and "Corrupted" not in trailing:
        trailing.append("Corrupted")
    if getattr(item, "is_sanctified", False) and "Sanctified" not in trailing:
        trailing.append("Sanctified")
    lines.extend(trailing)
    return "\n".join(lines)


# ===========================================================================
# 2b. Duck-Typed Wave 21 Jewel Formatting (Grand Spectrum / The Adorned / Flesh Crucible)
# ===========================================================================

_DUCK_JEWEL_CLASS_NAMES: frozenset[str] = frozenset({"GrandSpectrumJewel", "TheAdornedJewel"})
_GRAND_SPECTRUM_DEFAULT_LINES: Mapping[str, str] = {
    "Ruby": "2% increased Maximum Life per socketed Grand Spectrum",
    "Emerald": "2% increased Spirit per socketed Grand Spectrum",
    "Sapphire": "+6% to all Elemental Resistances per socketed Grand Spectrum",
}
_DUCK_FC_PENALTY_LABELS: Mapping[str, str] = {
    "less_damage": "Damage",
    "less_defences": "Global Defences",
    "less_life": "Maximum Life",
    "less_mana": "Maximum Mana",
    "less_ms": "Movement Speed",
    "less_spirit": "Maximum Spirit",
}


def _fmt_duck_num(val: float) -> str:
    return str(round(val)) if abs(val - round(val)) < 1e-6 else f"{val:g}"


def _format_duck_corrupt_implicit(jw: Any) -> list[str]:
    ci = getattr(jw, "corrupt_implicit", None)
    if ci is None:
        return []
    key = str(getattr(ci, "key", "") or "")
    val = float(getattr(ci, "value", 0.0) or 0.0)
    if not key:
        return []
    tmpl_map = getattr(se, "_CORRUPT_IMPLICIT_TEMPLATES", {})
    tmpl = tmpl_map.get(key) if isinstance(tmpl_map, Mapping) else None
    if tmpl:
        return [tmpl.format(v=_fmt_duck_num(val))]
    return [f"{key}: {_fmt_duck_num(val)}"]


def _format_duck_pob2_jewel(jw: Any) -> str:
    """Format Wave 21 jewels safely via duck-typing so export stays decoupled from parallel jewel edits."""
    cname = type(jw).__name__
    imps = _format_duck_corrupt_implicit(jw)
    if cname == "GrandSpectrumJewel":
        base_raw = str(getattr(jw, "base_type", "") or getattr(jw, "variant", "") or "Ruby").strip()
        base_norm = base_raw.title() if base_raw.lower() in ("ruby", "emerald", "sapphire") else base_raw
        explicit_lines = getattr(jw, "mod_lines", None) or getattr(jw, "lines", None)
        if explicit_lines:
            body = [str(ln).strip() for ln in explicit_lines if str(ln).strip()]
        else:
            mod_line = str(getattr(jw, "mod_line", "") or "").strip()
            if mod_line:
                body = [mod_line]
            else:
                stat_key = str(getattr(jw, "stat_key", "") or "").lower()
                if "life" in stat_key:
                    base_norm = "Ruby"
                elif "spirit" in stat_key:
                    base_norm = "Emerald"
                elif "res" in stat_key:
                    base_norm = "Sapphire"
                body = [_GRAND_SPECTRUM_DEFAULT_LINES.get(base_norm, _GRAND_SPECTRUM_DEFAULT_LINES["Ruby"])]
        lines = [
            "Rarity: UNIQUE",
            "Grand Spectrum",
            base_norm,
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *body,
            "Limited to: 3",
        ]
        if imps or bool(getattr(jw, "corrupted", False)):
            lines.append("Corrupted")
        return "\n".join(lines)

    if cname == "TheAdornedJewel":
        magic_eff = getattr(jw, "magic_effect_pct", None)
        if magic_eff is None:
            magic_eff = getattr(jw, "effect_pct", None)
        if magic_eff is None:
            magic_eff = getattr(jw, "inc_effect_pct", 0.0)
        rare_eff = getattr(jw, "rare_effect_pct", None)
        body = [
            f"{_fmt_duck_num(float(magic_eff or 0.0))}% increased Effect of Jewel Socket Passive Skills containing Corrupted Magic Jewels"
        ]
        if rare_eff is not None and float(rare_eff) > 0.0:
            body.append(
                f"{_fmt_duck_num(float(rare_eff))}% increased Effect of Jewel Socket Passive Skills "
                "containing Corrupted Rare Jewels"
            )
        for extra in getattr(jw, "cultivated_mods", ()) or ():
            s_ex = str(extra).strip()
            if s_ex:
                body.append(s_ex)
        lines = [
            "Rarity: UNIQUE",
            "The Adorned",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            *body,
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    if cname == "FleshCrucibleJewel":
        ks = str(getattr(jw, "keystone_name", "") or "").strip()
        try:
            ks = je.get_default_geometry().canonical_keystone_name(ks)
        except (KeyError, ValueError, AttributeError):
            pass
        pen_type = str(getattr(jw, "penalty_type", "less_mana") or "less_mana")
        pen_pct = float(getattr(jw, "penalty_pct", 10.0) or 10.0)
        pen_lbl = _DUCK_FC_PENALTY_LABELS.get(pen_type, pen_type)
        lines = [
            "Rarity: UNIQUE",
            "Flesh Crucible",
            "Diamond",
            "Item Level: 80",
            f"Implicits: {len(imps)}",
            *imps,
            f"Allocates {ks}",
            f"{_fmt_duck_num(pen_pct)}% less {pen_lbl}",
            "Limited to: 1",
            "Corrupted",
        ]
        return "\n".join(lines)

    return se.format_pob2_jewel(jw)


def _format_duck_build_jewel_note(jw: Any, locale: ExportLocale) -> tuple[str | None, str]:
    pob_lines = _format_duck_pob2_jewel(jw).splitlines()
    rarity = pob_lines[0].replace("Rarity: ", "").strip()
    name = pob_lines[1].strip()
    base = pob_lines[2].strip()
    imp_idx = next(i for i, ln in enumerate(pob_lines) if ln.startswith("Implicits:"))
    body_lines = [ln for ln in pob_lines[imp_idx + 1 :] if not ln.startswith("Limited to:")]
    if locale == "zh_TW":
        body_lines = [_loc_jewel_line(ln, locale) for ln in body_lines]
        disp_name = _loc_jewel_line(name, locale)
        disp_base = _loc_jewel_line(base, locale)
        u_lbl = _loc_jewel_line("UNIQUE JEWEL:", locale)
        r_lbl = _loc_jewel_line("JEWEL:", locale)
    else:
        disp_name, disp_base = name, base
        u_lbl, r_lbl = "UNIQUE JEWEL:", "JEWEL:"
    unique_name = name if rarity == "UNIQUE" else None
    header = (
        f"<orange>{{{u_lbl}}} {disp_name} ({disp_base})"
        if unique_name
        else f"<green>{{{r_lbl}}} {disp_name} ({disp_base})"
    )
    return unique_name, header + ("\n" + "\n".join(body_lines) if body_lines else "")


def _partition_export_jewels(jewels: Any) -> tuple[list[Any], list[Any]]:
    """Split ``st.jewels.values()`` into ``(stage_export_supported, duck_typed_wave21)``."""
    core_j: list[Any] = []
    duck_j: list[Any] = []
    for jw in jewels:
        cname = type(jw).__name__
        if cname in _DUCK_JEWEL_CLASS_NAMES or cname == "FleshCrucibleJewel":
            try:
                se.format_pob2_jewel(jw)
            except (TypeError, AttributeError):
                duck_j.append(jw)
                continue
        core_j.append(jw)
    return core_j, duck_j


def _inject_duck_jewels_into_pob_xml(
    xml_text: str,
    duck_jewels_by_stage: list[list[Any]],
) -> str:
    """Append duck-typed Wave 21 jewels into PoB2 XML ``<Items>`` / ``<ItemSet>`` / ``<Tree><Spec><Sockets>``."""
    if not any(duck_jewels_by_stage):
        return xml_text
    root = ET.fromstring(xml_text)
    items_el = root.find("Items")
    tree_el = root.find("Tree")
    if items_el is None or tree_el is None:
        return xml_text
    item_sets = items_el.findall("ItemSet")
    specs = tree_el.findall("Spec")
    max_id = 0
    for it_el in items_el.findall("Item"):
        try:
            max_id = max(max_id, int(it_el.attrib.get("id") or 0))
        except ValueError:
            continue
    next_id = max_id + 1
    for idx, dj_list in enumerate(duck_jewels_by_stage):
        if not dj_list or idx >= len(item_sets) or idx >= len(specs):
            continue
        iset_el = item_sets[idx]
        spec_el = specs[idx]
        sockets_el = spec_el.find("Sockets")
        if sockets_el is None:
            sockets_el = ET.SubElement(spec_el, "Sockets")
        for jw in sorted(
            dj_list,
            key=lambda x: (
                (0, int(str(getattr(x, "socket_nid", ""))), "")
                if str(getattr(x, "socket_nid", "")).isdigit()
                else (1, 0, str(getattr(x, "socket_nid", "")))
            ),
        ):
            sid = str(getattr(jw, "socket_nid", "")).strip()
            if not sid:
                continue
            item_el = ET.SubElement(items_el, "Item", id=str(next_id))
            item_el.text = "\n" + _format_duck_pob2_jewel(jw) + "\n"
            ET.SubElement(iset_el, "Slot", name=f"Jewel {sid}", itemId=str(next_id))
            ET.SubElement(sockets_el, "Socket", nodeId=sid, itemId=str(next_id))
            next_id += 1
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


# ===========================================================================
# 3. 100% State-Derived Prose & `.build` Stage Document Builder
# ===========================================================================


_RARE_ATTR_RE = re.compile(r"^\+(\d+) to (Strength|Dexterity|Intelligence|all Attributes)$")


def _rare_explicit_attr_totals(items: Mapping[str, im.LiteralItem]) -> tuple[int, int, int]:
    """Sum explicit +Strength/+Dexterity/+Intelligence/+all Attributes lines across Rare items."""
    s_tot = 0
    d_tot = 0
    i_tot = 0
    for it in items.values():
        if it.rarity != "Rare":
            continue
        for ln in it.all_explicit_lines():
            m = _RARE_ATTR_RE.match(ln.strip())
            if not m:
                continue
            val = int(m.group(1))
            kind = m.group(2)
            if kind == "Strength":
                s_tot += val
            elif kind == "Dexterity":
                d_tot += val
            elif kind == "Intelligence":
                i_tot += val
            else:
                s_tot += val
                d_tot += val
                i_tot += val
    return (s_tot, d_tot, i_tot)


def _state_derived_description(sr: UnifiedStageResult, locale: ExportLocale) -> str:
    """Generate concise (<= 8 lines) 100% state-derived `.build` description with zero drift."""
    st = sr.state
    res = sr.sim
    enabled = [eq for eq in st.skills if eq.enabled]

    boss_skills = [eq for eq in enabled if eq.role in ("boss", "both") and 2 in eq.weapon_sets]
    clear_skills = [eq for eq in enabled if eq.role in ("clear", "both") and 1 in eq.weapon_sets]
    if not clear_skills and boss_skills:
        clear_skills = [eq for eq in boss_skills if 1 in eq.weapon_sets]
    if not boss_skills and clear_skills:
        boss_skills = [eq for eq in clear_skills if 2 in eq.weapon_sets]

    util_skills = [eq for eq in enabled if eq.role in ("warcry", "mark", "utility", "banner")]
    spirit_skills = [
        eq
        for eq in enabled
        if cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0
    ]

    ws3_skills = [eq for eq in enabled if 3 in eq.weapon_sets and eq not in spirit_skills]

    uniques = [it for it in st.items.values() if it.rarity == "Unique"]
    am = st.items.get("Amulet1")
    anoint_nm = am.anoint_name if (am is not None and am.anoint_name) else None

    # Order boss rotation faithfully to simulated timeline:
    # non-Glory WS2 openers -> WS2 primary & feeder/extractor attacks -> WS2 Glory/Banner payoffs with >0% Boss uptime!
    def _boss_util_active(eq: sim.EquippedSkill) -> bool:
        if eq.name == "Engage":
            return res.ws3_stats is not None and 3 in eq.weapon_sets
        if 2 not in eq.weapon_sets:
            return False
        if eq.name == "War Banner":
            return res.boss.glory_uptime > 0.0
        if eq.name == "Archon of Chayula":
            return res.boss.archon_uptime > 0.0
        if eq.name == "Freezing Mark":
            return res.boss.freezing_mark_uptime > 0.0
        if eq.name == "Sniper's Mark":
            return res.boss.charge_reg_frenzy_uptime > 0.0 or 2 in eq.weapon_sets
        return True

    ws2_util = [eq for eq in util_skills if _boss_util_active(eq)]
    non_glory_utils = [eq for eq in ws2_util if cat.load_skill_spec(eq.name).glory_cost <= 0.0 and eq.role != "banner"]
    glory_payoffs = [eq for eq in ws2_util if cat.load_skill_spec(eq.name).glory_cost > 0.0 or eq.role == "banner"]
    # Include WS2 secondary/extractor/feeder attacks (e.g., Whirling Blades + Shadow Assault on WS2) in Boss rotation!
    ws2_extra_atks = [
        eq for eq in enabled if 2 in eq.weapon_sets and eq not in boss_skills and sim._is_usable_primary_attack(eq)
    ]

    def _fmt_boss_step(eq: sim.EquippedSkill) -> str:
        nm = _loc_skill(eq.name, locale)
        sp_e = cat.load_skill_spec(eq.name)
        if sp_e.glory_cost > 0.0 or eq.role == "banner":
            g_req = round(sp_e.glory_cost if sp_e.glory_cost > 0.0 else 100.0)
            return f"{nm}（滿 {g_req} 榮耀）" if locale == "zh_TW" else f"{nm} (at {g_req} Glory)"
        return nm

    ws1_all_names = [e.name for e in enabled if 1 in e.weapon_sets]
    ws2_all_names = [e.name for e in enabled if 2 in e.weapon_sets]
    sets_identical = (ws1_all_names == ws2_all_names) and not ws3_skills
    sp_res_diff = (
        abs(res.spirit_ledger.total_reserved - res.spirit_ws2.total_reserved) > 0.5
        or abs(res.spirit_ledger.total_capacity - res.spirit_ws2.total_capacity) > 0.5
    )
    spirit_ws1 = [e for e in spirit_skills if 1 in e.weapon_sets]
    spirit_ws2 = [e for e in spirit_skills if 2 in e.weapon_sets]

    def _spirit_sig(eqs: list[sim.EquippedSkill]) -> list[tuple[str, tuple[str, ...], int]]:
        return [(e.name, tuple(e.supports), int(e.gem_lv)) for e in eqs]

    spirit_lists_same = _spirit_sig(spirit_ws1) == _spirit_sig(spirit_ws2)
    spirit_split = (spirit_ws1 or spirit_ws2) and (not spirit_lists_same or sp_res_diff)

    def _fmt_spirit_part(e: sim.EquippedSkill) -> str:
        ps_sups = [s for s in e.supports if s in cat._support_catalog() and cat.get_support_effect(s).spirit_add > 0]
        if locale == "zh_TW":
            lbl = _loc_skill(e.name, locale)
            if ps_sups:
                lbl += f"（{'＋'.join(_loc_support(s, locale) for s in ps_sups)}）"
            return lbl
        return f"{e.name} ({', '.join(ps_sups)})" if ps_sups else e.name

    lines: list[str] = []
    equip_iir = _compute_equip_item_rarity(st, res)
    show_iir = (float(getattr(st.stage, "min_item_rarity", 0.0) or 0.0) > 0.0) or (equip_iir >= 1.0)
    if locale == "zh_TW":
        sep = "、"
        # Line 1: Anoint + Uniques (only if actually present!)
        head_bits: list[str] = []
        if anoint_nm:
            head_bits.append(f"<rgb(255, 220, 110)>{{塗油：}}{_loc_anoint(anoint_nm, locale)}")
        if uniques:
            u_str = sep.join(_loc_unique(u.name, locale) for u in uniques)
            head_bits.append(f"<orange>{{核心傳奇：}}{u_str}")
        if head_bits:
            lines.append("｜".join(head_bits))

        # Line 2: Clear rotation strictly from equipped skills
        clr_str = sep.join(_loc_skill(e.name, locale) for e in clear_skills) or "主攻"
        lines.append(f"<rgb(255, 105, 105)>{{清怪：}}{clr_str}")

        # Line 3: Boss rotation derived from simulated timeline order (openers -> WS2 attacks -> active Glory payoff)
        boss_seq = [*non_glory_utils, *boss_skills, *ws2_extra_atks, *glory_payoffs]
        boss_str = " → ".join(dict.fromkeys(_fmt_boss_step(e) for e in boss_seq)) or "主攻"
        lines.append(f"<rgb(105, 220, 135)>{{打王：}}{boss_str}")

        # Line 4: Weapon Sets I / II (/ III) strictly matching `weapon_sets` (omit redundant line if Set I == Set II!)
        if not sets_identical:
            ws_bits: list[str] = []
            ws1_disp = [e for e in enabled if 1 in e.weapon_sets]
            ws2_disp = [e for e in enabled if 2 in e.weapon_sets]
            if ws1_disp:
                ws_bits.append(
                    f"<rgb(255, 105, 105)>{{套裝 I：}}{sep.join(_loc_skill(e.name, locale) for e in ws1_disp)}"
                )
            if ws2_disp:
                ws_bits.append(
                    f"<rgb(105, 220, 135)>{{套裝 II：}}{sep.join(_loc_skill(e.name, locale) for e in ws2_disp)}"
                )
            if ws3_skills:
                ws_bits.append(
                    f"<rgb(255, 220, 110)>{{套裝 III：}}{sep.join(_loc_skill(e.name, locale) for e in ws3_skills)}"
                )
            if ws_bits:
                lines.append("｜".join(ws_bits))

        # Line 5: Spirit buffs (strictly from `spirit_skills`; separate Set I | Set II lists when different!)
        if spirit_ws1 or spirit_ws2:
            if spirit_split:
                sp1 = sep.join(_fmt_spirit_part(e) for e in spirit_ws1) or "無"
                sp2 = sep.join(_fmt_spirit_part(e) for e in spirit_ws2) or "無"
                lines.append(
                    f"<rgb(170, 205, 235)>{{精魂：}}套裝 I（{res.spirit_ledger.total_reserved:.0f}/"
                    f"{res.spirit_ledger.total_capacity:.0f}）：{sp1}｜套裝 II（{res.spirit_ws2.total_reserved:.0f}/"
                    f"{res.spirit_ws2.total_capacity:.0f}）：{sp2}"
                )
            else:
                sp_parts = sep.join(_fmt_spirit_part(e) for e in spirit_ws1)
                lines.append(
                    f"<rgb(170, 205, 235)>{{精魂（{res.spirit_ledger.total_reserved:.0f}/"
                    f"{res.spirit_ledger.total_capacity:.0f}）：}}{sp_parts}"
                )

        # Line 6: Attributes & Resistances summary (+ per-act / campaign res & flask/charm guidance)
        ws1 = res.ws1_stats
        d1 = res.defense_ws1
        chaos_zh = (
            "／混 100%（異靈之體）"
            if ws1.chaos_inoculation
            else (
                f"／混 {d1.net_chaos_res_pct:.0f}%" if (not st.stage.is_campaign or d1.net_chaos_res_pct != 0) else ""
            )
        )
        res_note_zh = (
            ""
            if st.stage.require_ele_res_cap
            else "（不含裝備抗性詞綴，請用掉落裝補齊元素抗性；藥劑選瞬回生命與魔力，護符帶解冰凍／解流血）"
        )
        attr_note_zh = ""
        if not st.stage.require_ele_res_cap and st.stage.stage_num >= 3:
            rs, rd, ri = _rare_explicit_attr_totals(st.items)
            if rs + rd + ri > 0:
                parts_zh = [lbl for val, lbl in ((rs, f"力 +{rs}"), (rd, f"敏 +{rd}"), (ri, f"智 +{ri}")) if val > 0]
                attr_note_zh = f"｜裝備屬性詞綴需求：{'／'.join(parts_zh)}"
        iir_zh = f"／稀有度 {equip_iir:.0f}%" if show_iir else ""
        lines.append(
            f"<rgb(200, 220, 255)>{{屬性與抗性：}}力 {ws1.strength}／敏 {ws1.dexterity}／智 {ws1.intelligence}｜"
            f"火 {d1.net_fire_res_pct:.0f}%／冰 {d1.net_cold_res_pct:.0f}%／電 {d1.net_light_res_pct:.0f}%{chaos_zh}{iir_zh}{res_note_zh}{attr_note_zh}"
        )
    else:
        sep = ", "
        head_bits = []
        if anoint_nm:
            head_bits.append(f"<rgb(255, 210, 100)>{{Anoint:}} {anoint_nm}")
        if uniques:
            head_bits.append(f"<orange>{{Uniques:}} {sep.join(u.name for u in uniques)}")
        if head_bits:
            lines.append(" | ".join(head_bits))

        clr_str = sep.join(e.name for e in clear_skills) or "Primary"
        lines.append(f"<rgb(110, 195, 255)>{{Clear:}} {clr_str}")

        boss_seq = [*non_glory_utils, *boss_skills, *ws2_extra_atks, *glory_payoffs]
        boss_str = " -> ".join(dict.fromkeys(_fmt_boss_step(e) for e in boss_seq)) or "Primary"
        lines.append(f"<orange>{{Boss:}} {boss_str}")

        if not sets_identical:
            ws_bits = []
            ws1_disp = [e for e in enabled if 1 in e.weapon_sets]
            ws2_disp = [e for e in enabled if 2 in e.weapon_sets]
            if ws1_disp:
                ws_bits.append(f"<rgb(110, 195, 255)>{{Set I:}} {sep.join(e.name for e in ws1_disp)}")
            if ws2_disp:
                ws_bits.append(f"<orange>{{Set II:}} {sep.join(e.name for e in ws2_disp)}")
            if ws3_skills:
                ws_bits.append(f"<rgb(255, 210, 100)>{{Set III:}} {sep.join(e.name for e in ws3_skills)}")
            if ws_bits:
                lines.append(" | ".join(ws_bits))

        if spirit_ws1 or spirit_ws2:
            if spirit_split:
                sp1 = sep.join(_fmt_spirit_part(e) for e in spirit_ws1) or "None"
                sp2 = sep.join(_fmt_spirit_part(e) for e in spirit_ws2) or "None"
                lines.append(
                    f"<rgb(170, 205, 235)>{{Spirit:}} Set I ({res.spirit_ledger.total_reserved:.0f}/"
                    f"{res.spirit_ledger.total_capacity:.0f}): {sp1} | Set II ({res.spirit_ws2.total_reserved:.0f}/"
                    f"{res.spirit_ws2.total_capacity:.0f}): {sp2}"
                )
            else:
                sp_parts = sep.join(_fmt_spirit_part(e) for e in spirit_ws1)
                lines.append(
                    f"<rgb(170, 205, 235)>{{Spirit ({res.spirit_ledger.total_reserved:.0f}/"
                    f"{res.spirit_ledger.total_capacity:.0f}):}} {sp_parts}"
                )

        ws1 = res.ws1_stats
        d1 = res.defense_ws1
        chaos_en = (
            " / Ch 100% (CI)"
            if ws1.chaos_inoculation
            else (
                f" / Ch {d1.net_chaos_res_pct:.0f}%" if (not st.stage.is_campaign or d1.net_chaos_res_pct != 0) else ""
            )
        )
        res_note_en = (
            ""
            if st.stage.require_ele_res_cap
            else " (Before gear res rolls; cap Ele Res with drops; use instant Life/Mana flasks + Freeze/Bleed charms)"
        )
        attr_note_en = ""
        if not st.stage.require_ele_res_cap and st.stage.stage_num >= 3:
            rs, rd, ri = _rare_explicit_attr_totals(st.items)
            if rs + rd + ri > 0:
                parts_en = [lbl for val, lbl in ((rs, f"+{rs} STR"), (rd, f"+{rd} DEX"), (ri, f"+{ri} INT")) if val > 0]
                attr_note_en = f" | Gear suffix attrs: {' / '.join(parts_en)}"
        iir_en = f" | IIR {equip_iir:.0f}%" if show_iir else ""
        lines.append(
            f"<rgb(200, 220, 255)>{{Stats & Res:}} {ws1.strength} STR / {ws1.dexterity} DEX / {ws1.intelligence} INT | "
            f"F {d1.net_fire_res_pct:.0f}% / C {d1.net_cold_res_pct:.0f}% / L {d1.net_light_res_pct:.0f}%{chaos_en}{iir_en}{res_note_en}{attr_note_en}"
        )

    bd = econ.estimate_build_total_cost_div(st)
    if locale == "zh_TW":
        cap_zh = f"/ {float(bd.budget_cap_div):.1f} " if bd.budget_cap_div is not None else "/ 無上限 "
        snap_zh = econ.MARKET_SNAPSHOT_DATE or "未知"
        lines.append(
            f"<rgb(255, 220, 110)>{{預估總造價：}}{bd.total_div:.1f} {cap_zh}神聖石"
            f"（稀有裝備 {bd.rares_div:.1f} / 傳奇 {bd.uniques_div:.1f} / 特殊詞綴 {bd.special_mods_div:.1f} / "
            f"鑲嵌物 {bd.socketables_div:.1f} / 血脈輔助 {bd.lineage_div:.1f} / 珠寶 {bd.jewels_div:.1f} / "
            f"塗油 {bd.anoint_div:.1f}）［快照：{snap_zh}］"
        )
    else:
        cap_en = f"/ {float(bd.budget_cap_div):.1f} div" if bd.budget_cap_div is not None else "div (Uncapped)"
        snap_en = econ.MARKET_SNAPSHOT_DATE or "unknown"
        lines.append(
            f"<rgb(255, 210, 100)>{{Estimated Build Cost:}} {bd.total_div:.1f} {cap_en} "
            f"(Rares {bd.rares_div:.1f} / Uniques {bd.uniques_div:.1f} / Special Mods {bd.special_mods_div:.1f} / "
            f"Socketables {bd.socketables_div:.1f} / Lineage {bd.lineage_div:.1f} / Jewels {bd.jewels_div:.1f} / "
            f"Anoint {bd.anoint_div:.1f}) [Snapshot: {snap_en}]"
        )

    return "\n".join(lines[:8])


def _skill_tooltip(eq: sim.EquippedSkill, locale: ExportLocale) -> str:
    ws_sorted = sorted(eq.weapon_sets)
    sup_list = [_loc_support(sn, locale) for sn in eq.supports]
    if locale == "zh_TW":
        ws_lbl = "／".join(f"套裝 {'I' * w if w <= 3 else str(w)}" for w in ws_sorted)
        base = f"<rgb(170, 205, 235)>{{{ws_lbl}：}}{_loc_skill(eq.name, locale)}（等級 {eq.gem_lv}）"
        return f"{base}\n輔助：{'、'.join(sup_list)}" if sup_list else base
    ws_lbl = "/".join(f"Set {'I' * w if w <= 3 else str(w)}" for w in ws_sorted)
    base = f"<rgb(170, 205, 235)>{{{ws_lbl}:}} {eq.name} (Lv{eq.gem_lv})"
    return f"{base}\nSupports: {', '.join(sup_list)}" if sup_list else base


def _item_slot_tooltip(it: im.LiteralItem, locale: ExportLocale) -> str:
    # NEVER truncate explicit modifiers — render base implicits (e.g. Hinekora's Sight +6 all Attributes) + ALL affixes!
    if it.implicit_lines_override is not None:
        raw_imps = list(it.implicit_lines_override)
    else:
        bdef = cat.all_base_items().get(it.base_name)
        raw_imps = list(bdef.implicit_lines) if (bdef is not None and bdef.implicit_lines) else []
    for c_imp in getattr(it, "corrupted_implicit_lines", ()) or ():
        c_clean = str(c_imp).strip()
        if c_clean and c_clean not in raw_imps:
            raw_imps.append(c_clean)
    imp_lines = [loc for ln in raw_imps if (loc := _loc_mod_line(ln, locale))]

    trailing: list[str] = []
    lines_exp: list[str] = []

    def _push_exp(raw_ln: str, *, is_desecrated: bool = False) -> None:
        clean = raw_ln.strip()
        if not clean or _is_hidden_datamine_line(clean):
            return
        if clean in ("Corrupted", "Sanctified"):
            if clean not in trailing:
                trailing.append(clean)
            return
        raw_no_tag = clean.removeprefix("{desecrated}").strip() if clean.startswith("{desecrated}") else clean
        if raw_no_tag in ("Corrupted", "Sanctified"):
            if raw_no_tag not in trailing:
                trailing.append(raw_no_tag)
            return
        loc = _loc_mod_line(raw_no_tag, locale)
        if not loc:
            return
        if is_desecrated or clean.startswith("{desecrated}"):
            des_tag = "{瀆神}" if locale == "zh_TW" else "{desecrated}"
            if not loc.startswith(des_tag):
                loc = f"{des_tag}{loc}"
        lines_exp.append(loc)

    for affix in it.affixes:
        aff_des = bool(getattr(affix, "is_desecrated", False))
        for ln in affix.text.splitlines():
            _push_exp(ln, is_desecrated=aff_des)
    for ln in it.unique_lines:
        _push_exp(ln)

    if (getattr(it, "is_corrupted", False) or getattr(it, "corrupted", False)) and "Corrupted" not in trailing:
        trailing.append("Corrupted")
    if getattr(it, "is_sanctified", False) and "Sanctified" not in trailing:
        trailing.append("Sanctified")
    trailing_loc = [loc for t_ln in trailing if (loc := _loc_mod_line(t_ln, locale))]

    aug_str = (
        (("、".join(_loc_rune(a, locale) for a in it.augments)) if locale == "zh_TW" else (", ".join(it.augments)))
        if it.augments
        else ""
    )
    if locale == "zh_TW":
        disp = _loc_unique(it.name, locale) if it.rarity == "Unique" else _loc_base(it.base_name, locale)
        hdr = f"<orange>{{傳奇：}}{disp}" if it.rarity == "Unique" else f"<green>{{基底：}}{disp}（物品等級 {it.ilvl}）"
        parts = [hdr, *imp_lines, *lines_exp]
        if it.anoint_name:
            an_zh = _loc_anoint(
                it.anoint_name,
                locale,
            )
            if an_zh == it.anoint_name and it.anoint_node and it.anoint_node in _ZH_MASTERIES:
                an_zh = _loc_mastery(it.anoint_node, locale)
            parts.append(f"塗油：{an_zh}")
        if aug_str:
            parts.append(f"符文：{aug_str}")
        parts.extend(trailing_loc)
        return "\n".join(parts)
    hdr = (
        f"<orange>{{Unique:}} {it.name} ({it.base_name})"
        if it.rarity == "Unique"
        else f"<green>{{Base:}} {it.base_name} (iLvl {it.ilvl})"
    )
    parts = [hdr, *imp_lines, *lines_exp]
    if it.anoint_name:
        parts.append(f"Anoint: {it.anoint_name}")
    if aug_str:
        parts.append(f"Runes: {aug_str}")
    parts.extend(trailing_loc)
    return "\n".join(parts)


def _resolve_mastery_export_sets(
    state: sim.BuildState,
) -> tuple[str | None, str | None, str | None, list[str], list[tuple[int, int]]]:
    """Resolve explicit Weapon Masteries (`ws1_mastery`/`ws2_mastery`/`ws3_mastery`) & ascendancy variant effects."""
    asc_list = [str(n) for n in state.asc_nodes]
    has_mm = sim.NODE_MANIFOLD_MASTER in set(asc_list)
    ws1_m = str(state.asc_choices["ws1_mastery"]) if (has_mm and state.asc_choices.get("ws1_mastery")) else None
    ws2_m = str(state.asc_choices["ws2_mastery"]) if (has_mm and state.asc_choices.get("ws2_mastery")) else None
    ws3_m = str(state.asc_choices["ws3_mastery"]) if (has_mm and state.asc_choices.get("ws3_mastery")) else None
    # Strip any mastery node IDs from shared `asc_list` so WS1/WS2/WS3 masteries are NEVER granted to both sets!
    clean_asc = [n for n in asc_list if n not in _MASTERY_NODE_IDS]

    extra_me: list[tuple[int, int]] = []
    if state.ascendancy_id in exp3.ASC_VARIANT_EFFECTS:
        asc_set = set(clean_asc)
        for anid, eff_id in exp3.ASC_VARIANT_EFFECTS[state.ascendancy_id]:
            if str(anid) in asc_set:
                extra_me.append((int(anid), int(eff_id)))
    return ws1_m, ws2_m, ws3_m, clean_asc, extra_me


def build_stage_inventory_slots(
    st_items: Any,
    locale: ExportLocale = "en",
) -> list[dict[str, Any]]:
    """Build schema-valid `.build` inventory entries (including WS3 tooltips + baseline flask/charm slots)."""
    slots = _extract_state_items(st_items)
    ws3_blocks: list[str] = []
    for ws3_sl in ("Weapon3", "Offhand3"):
        ws3_it = slots.get(ws3_sl)
        if ws3_it is None:
            continue
        if locale == "zh_TW":
            side = "主手" if ws3_sl == "Weapon3" else "副手"
            hdr = f"<rgb(255, 220, 110)>{{套裝 III（{side}）：}}"
        else:
            side = "Main Hand" if ws3_sl == "Weapon3" else "Off Hand"
            hdr = f"<rgb(255, 220, 110)>{{Weapon Set III ({side}):}}"
        ws3_blocks.append(hdr + "\n" + _item_slot_tooltip(ws3_it, locale))

    inv_entries: list[dict[str, Any]] = []
    for sl_key, it in slots.items():
        if sl_key not in _SLOT_TO_INVENTORY_ID:
            continue
        inv_id, sx, sy = _SLOT_TO_INVENTORY_ID[sl_key]
        tip = _item_slot_tooltip(it, locale)
        if sl_key == "Weapon1" and ws3_blocks:
            tip = tip + "\n" + "\n".join(ws3_blocks)
        inv_entries.append(
            se.make_inventory_slot(
                inv_id,
                tip,
                slot_x=sx,
                slot_y=sy,
                unique_name=it.name if it.rarity == "Unique" else None,
            )
        )
    for fb_slot in _BASELINE_INVENTORY_SLOTS:
        if fb_slot in slots:
            continue
        inv_id, sx, sy = _SLOT_TO_INVENTORY_ID[fb_slot]
        inv_entries.append(
            se.make_inventory_slot(
                inv_id,
                _baseline_inventory_text(fb_slot, locale),
                slot_x=sx,
                slot_y=sy,
            )
        )
    return inv_entries


def build_stage_build_doc(
    sr: UnifiedStageResult,
    *,
    pob_url: str,
    locale: ExportLocale | None = None,
    author: str | None = None,
) -> dict[str, Any]:
    """Assemble a schema-valid, 100% state-derived `.build` JSON document for one stage."""
    st = sr.state
    spec = st.spec
    loc: ExportLocale = locale if locale is not None else spec.locale
    asc_disp = _ascendancy_display_name(st.ascendancy_id, loc)
    st_disp = _loc_stage(st.stage, loc)
    btitle = _loc_build_title(spec.display_name, loc)

    if loc == "zh_TW":
        title = f"{btitle} {st_disp}" + (f"（{asc_disp}）" if asc_disp else "")
        default_author = f"流亡黯道 2 1.0 {btitle} 統一引擎流派包"
        travel_labels = se.DEFAULT_TRAVEL_LABELS_ZH_TW
    else:
        title = f"{st_disp} - {asc_disp or spec.class_name} ({btitle})"
        default_author = f"PoE2 1.0 {btitle} Unified Engine Pack"
        travel_labels = se.DEFAULT_TRAVEL_LABELS_EN

    ws1_m, ws2_m, ws3_m, clean_asc, _ = _resolve_mastery_export_sets(st)
    ws1_pass = list(dict.fromkeys([*st.ws1_nodes, *([ws1_m] if ws1_m else [])]))
    ws2_pass = list(dict.fromkeys([*st.ws2_nodes, *([ws2_m] if ws2_m else [])]))
    # WS3 nodes & WS3 mastery are intentionally NOT merged into shared passives (PoB2 has only Set I/II).
    shared_only = list(dict.fromkeys(st.shared_nodes))
    asc_for_doc = list(dict.fromkeys(clean_asc))

    asc_notes: dict[str, str] = {}
    if ws1_m or ws2_m or ws3_m:
        mm_parts: list[str] = []
        if ws1_m:
            mm_parts.append(
                f"套裝 I：{_loc_mastery(ws1_m, loc)}" if loc == "zh_TW" else f"Set I: {_loc_mastery(ws1_m, loc)}"
            )
        if ws2_m:
            mm_parts.append(
                f"套裝 II：{_loc_mastery(ws2_m, loc)}" if loc == "zh_TW" else f"Set II: {_loc_mastery(ws2_m, loc)}"
            )
        if ws3_m:
            mm_parts.append(
                f"套裝 III：{_loc_mastery(ws3_m, loc)}" if loc == "zh_TW" else f"Set III: {_loc_mastery(ws3_m, loc)}"
            )
        asc_notes[sim.NODE_MANIFOLD_MASTER] = (
            f"<orange>{{武器專精：}}{'｜'.join(mm_parts)}"
            if loc == "zh_TW"
            else f"<orange>{{Weapon Masteries:}} {' | '.join(mm_parts)}"
        )

    geom = je.get_default_geometry()
    core_jewels, duck_jewels = _partition_export_jewels(st.jewels.values())
    passives = se.build_stage_passives_with_jewels(
        shared_only,
        asc_for_doc,
        dict(st.travel_map),
        core_jewels,
        disconnected_nodes=list(st.disconnected_nodes),
        ws1_nodes=ws1_pass,
        ws2_nodes=ws2_pass,
        asc_notes=asc_notes or None,
        travel_labels=travel_labels,
        translator=(lambda txt: _loc_jewel_line(txt, loc)) if loc == "zh_TW" else None,
        geom=geom,
    )
    if duck_jewels:
        passives_by_pid = {str(p.get("id")): p for p in passives if isinstance(p, dict) and p.get("id")}
        raw_nodes = tg.load_raw_tree()["nodes"]
        for dj in duck_jewels:
            sid = str(getattr(dj, "socket_nid", "")).strip()
            if not sid:
                continue
            pid = str(raw_nodes.get(sid, {}).get("id") or "")
            if pid not in passives_by_pid:
                raise ValueError(f"Duck-typed jewel {type(dj).__name__}: socket {sid!r} is not allocated in tree")
            uname, jtxt = _format_duck_build_jewel_note(dj, loc)
            if uname:
                passives_by_pid[pid]["unique_name"] = uname
            passives_by_pid[pid]["additional_text"] = jtxt

    skills_arr: list[dict[str, Any]] = []
    gem_map = gm.load_all_gem_meta()
    for eq in st.skills:
        if not eq.enabled:
            continue
        gmeta = gm.get_gem_meta(eq.name, meta=gem_map)
        sp_e = cat.load_skill_spec(eq.name)
        sk_req_lv = max(1, min(100, int(sp_e.row_at(eq.gem_lv).req_lv or 1)))
        sk_entry: dict[str, Any] = {
            "id": gmeta.metadata_id,
            "level_interval": [sk_req_lv, 100],
            "additional_text": _skill_tooltip(eq, loc),
        }
        if eq.supports:
            sup_entries: list[dict[str, Any]] = []
            for sn in eq.supports:
                smeta = gm.get_gem_meta(sn, meta=gem_map)
                s_tier = smeta.tier or 1
                s_req_lv = max(1, min(100, int(mech.SUPPORT_TIER_MIN_LEVEL.get(s_tier, 1))))
                sup_entries.append(
                    {
                        "id": smeta.metadata_id,
                        "level_interval": [s_req_lv, 100],
                    }
                )
            sk_entry["support_skills"] = sup_entries
        skills_arr.append(sk_entry)

    inv_entries = build_stage_inventory_slots(st.items, loc)

    desc = _state_derived_description(sr, loc)
    return se.assemble_build_stage_doc(
        name=title,
        ascendancy=st.ascendancy_id,
        passives=passives,
        skills=skills_arr,
        inventory_slots=inv_entries,
        description=desc,
        author=author or default_author,
        link=pob_url,
        validate_schema=True,
        check_braces=True,
    )


# ===========================================================================
# 4. PoB2 Multi-Stage XML Builder & Dual-Set Live EHP Verification
# ===========================================================================


def _is_primary_active_skill(eq: sim.EquippedSkill) -> bool:
    if not eq.enabled:
        return False
    sp = cat.load_skill_spec(eq.name)
    if sp.is_persistent or sp.reservation_spirit > 0 or sp.is_banner or sp.is_herald or sp.is_warcry or sp.is_mark:
        return False
    return bool(sp.is_attack or sp.is_spell)


def _build_pob_stage_spec(sr: UnifiedStageResult, *, force_ws: int | None = None) -> se.PobStageSpec:
    st = sr.state
    spec = st.spec
    c_id, a_id, _ = _class_and_asc_ids(spec.class_name, st.ascendancy_id)

    ordered_eq = [eq for eq in st.skills if eq.enabled]
    context = "boss" if force_ws in (None, 2) else "clear"
    pref_role = "boss" if context == "boss" else "clear"
    monster = sim._monster_for_context(st.stage, context)

    def _primary_rank(eq: sim.EquippedSkill) -> tuple[int, float, int, int, str]:
        if force_ws == 2 or (force_ws is None and context == "boss" and 2 in eq.weapon_sets):
            stats_rank = sr.sim.ws2_stats
        else:
            stats_rank = sr.sim.ws1_stats
        try:
            hb = sim.evaluate_skill_hit(stats_rank, eq, monster, context=context)
            dps = float(hb.total_post_mit) / max(0.1, float(hb.attack_time_s))
        except (ValueError, TypeError, KeyError, ZeroDivisionError, AttributeError):
            dps = 0.0
        role_rank = 0 if eq.role in (pref_role, "both") else 1
        return (
            role_rank,
            -dps,
            0 if cat.load_skill_spec(eq.name).is_attack else 1,
            -len(eq.supports),
            eq.name,
        )

    if force_ws is not None:
        ws_primaries = [eq for eq in ordered_eq if force_ws in eq.weapon_sets and _is_primary_active_skill(eq)]
        if not ws_primaries:
            raise ValueError(
                f"Stage {st.stage.name}: no primary active Attack/Spell skill is enabled on Weapon Set {force_ws}!"
            )
        # Rank forced-WS primaries by real simulated DPS (boss on WS2, clear on WS1) with role priority.
        ws_primaries.sort(key=_primary_rank)
        first_primary = ws_primaries[0]
        ordered_eq = [first_primary, *[e for e in ordered_eq if e is not first_primary]]
    else:
        primaries = [eq for eq in ordered_eq if _is_primary_active_skill(eq)]
        if primaries:
            primaries.sort(key=_primary_rank)
            first_primary = primaries[0]
            ordered_eq = [first_primary, *[e for e in ordered_eq if e is not first_primary]]

    pob_skills: list[se.PobSkillSpec] = []
    for idx_sk, eq in enumerate(ordered_eq):
        # When forcing a specific Weapon Set for EHP verification, pin skill #1 exclusively to `force_ws`
        # so PoB2's `GetSocketGroupWeaponSet(1)` deterministically resolves to `force_ws` (not Set 1 by default)!
        if force_ws is not None and idx_sk == 0:
            sk_ws = frozenset({force_ws})
        else:
            # PoB2 XML natively supports Weapon Sets I & II only (`num_weapon_sets=2`).
            sk_ws = frozenset(w for w in eq.weapon_sets if w in (1, 2))
            if not sk_ws:
                continue
        pob_skills.append(
            se.PobSkillSpec(
                name=eq.name,
                level=eq.gem_lv,
                quality=eq.quality,
                supports=tuple(eq.supports),
                enabled=eq.enabled,
                label=eq.name,
                weapon_sets=sk_ws,
            )
        )

    items_pob: dict[str, str] = {}
    for sl_key, it in st.items.items():
        if sl_key in _WS3_ONLY_SLOTS:
            continue
        pob_slot = _SLOT_TO_POB_NAME.get(sl_key)
        if pob_slot:
            items_pob[pob_slot] = format_unified_pob_item(it)
    # Mirror Weapon1/Offhand1 into Swap slots ONLY when explicit Weapon2 ("Weapon 1 Swap") is absent,
    # so an explicit 2H Weapon2 does not inherit an illegal mirrored Offhand1 ("Weapon 2 Swap").
    has_explicit_ws2_main = "Weapon 1 Swap" in items_pob
    if not has_explicit_ws2_main:
        if "Weapon 1" in items_pob:
            items_pob["Weapon 1 Swap"] = items_pob["Weapon 1"]
        if "Weapon 2 Swap" not in items_pob and "Weapon 2" in items_pob:
            items_pob["Weapon 2 Swap"] = items_pob["Weapon 2"]

    ws1_m, ws2_m, _, clean_asc, extra_me = _resolve_mastery_export_sets(st)
    ws1_full = list(dict.fromkeys([*st.ws1_nodes, *([ws1_m] if ws1_m else [])]))
    ws2_full = list(dict.fromkeys([*st.ws2_nodes, *([ws2_m] if ws2_m else [])]))
    all_base_nodes = list(dict.fromkeys([*st.shared_nodes, *clean_asc, *st.disconnected_nodes]))

    # Guarantee ordinary XML NEVER emits `useSecondWeaponSet="false"` with a Set-II-only main skill (or vice versa!)
    if force_ws is not None:
        use_ws2 = force_ws == 2
    else:
        first_ws = pob_skills[0].weapon_sets if pob_skills else frozenset({1, 2})
        if 2 in first_ws and 1 not in first_ws:
            use_ws2 = True
        elif 1 in first_ws and 2 not in first_ws:
            use_ws2 = False
        else:
            use_ws2 = bool(ws2_full or "Weapon2" in st.items)

    title = f"Stage {st.stage.stage_num:02d} {st.stage.name} Lv{st.stage.char_lv}"

    return se.PobStageSpec(
        title=title,
        char_level=st.stage.char_lv,
        class_id=c_id,
        ascend_class_id=a_id,
        nodes=all_base_nodes,
        skills=pob_skills,
        travel_map=dict(st.travel_map),
        extra_mastery_effects=extra_me,
        ws1_nodes=ws1_full,
        ws2_nodes=ws2_full,
        items_by_slot=items_pob,
        jewels=_partition_export_jewels(st.jewels.values())[0],
        use_second_weapon_set=use_ws2,
        point_budget=sim.effective_passive_budget(st.stage, st.asc_nodes),
    )


def build_unified_pob2_xml(
    results: UnifiedBuildResults,
    *,
    force_ws: int | None = None,
    validate: bool = True,
) -> str:
    """Emit a self-validated multi-stage PoB2 XML document for ``results``."""
    ordered = results.ordered_stages()
    if not ordered:
        raise ValueError("Cannot export PoB2 XML: results has 0 stages")

    last_sr = ordered[-1]
    _, _, asc_name = _class_and_asc_ids(results.spec.class_name, last_sr.state.ascendancy_id)
    pob_stages = [_build_pob_stage_spec(sr, force_ws=force_ws) for sr in ordered]

    # State-derived PoB2 notes summarizing every exported stage (including Masteries & WS3 items/passives!)
    note_lines = [f"{results.spec.display_name} — Unified PoE2 1.0+ Engine Export"]
    for sr in ordered:
        s = sr.sim
        st = sr.state
        eq_names = ", ".join(e.name for e in st.skills if e.enabled)
        extra_bits: list[str] = []
        ws1_m, ws2_m, ws3_m, _, _ = _resolve_mastery_export_sets(st)
        if ws1_m or ws2_m or ws3_m:
            m_str = ", ".join(
                f"{k}={_loc_mastery(v, 'en')}" for k, v in (("WS1", ws1_m), ("WS2", ws2_m), ("WS3", ws3_m)) if v
            )
            extra_bits.append(f"Masteries: {m_str}")
        ws3_items = [
            f"{sl}={st.items[sl].name} ({st.items[sl].base_name})" for sl in ("Weapon3", "Offhand3") if sl in st.items
        ]
        if ws3_items:
            extra_bits.append(f"WS3 Gear: {', '.join(ws3_items)}")
        if st.ws3_nodes:
            extra_bits.append(f"WS3 Passives: {','.join(st.ws3_nodes)}")
        ws3_skills = [e.name for e in st.skills if e.enabled and 3 in e.weapon_sets]
        if ws3_skills:
            extra_bits.append(f"WS3 Skills: {', '.join(ws3_skills)}")
        equip_iir = _compute_equip_item_rarity(st, s)
        if float(getattr(st.stage, "min_item_rarity", 0.0) or 0.0) > 0.0 or equip_iir >= 1.0:
            extra_bits.append(f"IIR {equip_iir:.0f}%")
        suffix = f" | {' | '.join(extra_bits)}" if extra_bits else ""
        note_lines.append(
            f"- {sr.stage_name} (Lv{st.stage.char_lv}): Boss {s.boss.dps:,.0f} DPS | Clear {s.clear.dps:,.0f} DPS | "
            f"Est EHP {s.pob_ehp_est:,.0f} | Skills: {eq_names}{suffix}"
        )

    player_stats = {
        "Life": round(last_sr.sim.ws1_stats.max_life),
        "EnergyShield": round(last_sr.sim.ws1_stats.max_es),
        "Mana": round(last_sr.sim.ws1_stats.max_mana),
        "TotalEHP": round(last_sr.sim.pob_ehp_est),
    }

    # PoB2 XML natively supports 2 weapon sets (`num_weapon_sets=2`); Weapon Set III gear & passives
    # are preserved in `.build` JSON and in the PoB2 XML `<Notes>` section above.
    xml_raw = se.build_pob2_xml_with_weapon_sets(
        pob_stages,
        class_name=results.spec.class_name,
        ascend_class_name=asc_name,
        player_stats=player_stats,
        notes="\n".join(note_lines),
        active_stage_index=len(pob_stages),
        resistance_penalty=mech.act_ele_res_penalty_pct(last_sr.state.stage.act_num),
        num_weapon_sets=2,
        validate=validate,
    )
    duck_by_stage = [_partition_export_jewels(sr.state.jewels.values())[1] for sr in ordered]
    if any(duck_by_stage):
        xml_raw = _inject_duck_jewels_into_pob_xml(xml_raw, duck_by_stage)
    # Inject native PoB2 campaign quest rewards (matching `core.campaign_choices` resistance/attribute/life rewards!)
    return cc.inject_pob2_campaign_config_xml(xml_raw, last_sr.state.campaign_choices)


def verify_dual_weapon_set_pob_ehp(
    results: UnifiedBuildResults,
    *,
    measure_fn=None,
    enforce_floors: bool = True,
    default_xml: str | None = None,
) -> dict[str, dict[str, float]]:
    """Verify live headless PoB2 TotalEHP & full import round-trip parity on BOTH Weapon Set I and Weapon Set II.

    For each weapon set (1 and 2):
      - Builds a PoB2 XML whose ``mainSocketGroup="1"`` on EVERY stage is an actual primary active
        Attack/Spell skill enabled on that weapon set (never a persistent buff/banner).
      - Verifies every target stage's XML Skill #1 has ``set{ws_num}="true"`` and matching ``useSecondWeaponSet``.
      - When using live PoB2 (``measure_fn is None``), verifies FULL round-trip parity:
          * ``env.weaponSet == ws_num``
          * Every equipped gear slot in ``BuildState`` is actually populated in PoB2 (0 silently dropped bases!)
          * PoB2 character attributes meet PoB2 item/gem requirements (0 unmet requirements!)
          * PoB2 Fire/Cold/Lightning Res >= 75% when ``stage.require_ele_res_cap`` is True
          * PoB2 Spirit reserved <= Spirit cap
          * PoB2 EHP ``Late >= 12,000`` and ``Chase > 15,000`` on BOTH WS1 and WS2!
    """
    ordered = results.ordered_stages()
    target_srs = [sr for sr in ordered if sr.state.stage.tier in ("late", "chase")]
    present_target_tiers = [sr.state.stage.tier for sr in target_srs]
    if not present_target_tiers:
        return {}
    sr_by_tier = {sr.state.stage.tier: sr for sr in target_srs}

    allow_partial = len(ordered) != 10
    xml_by_ws: dict[int, str] = {}
    for ws_num in (1, 2):
        xml_ws = build_unified_pob2_xml(results, force_ws=ws_num, validate=True)
        # Verify EVERY target stage in the XML has Skill #1 enabled on `ws_num` & matching `useSecondWeaponSet`!
        root = ET.fromstring(xml_ws)
        skill_sets = root.findall("./Skills/SkillSet")
        item_sets = root.findall("./Items/ItemSet")
        for idx_s, sr in enumerate(ordered):
            if sr.state.stage.tier not in ("late", "chase"):
                continue
            ss_el = skill_sets[idx_s]
            is_el = item_sets[idx_s]
            first_sk = ss_el.find("Skill")
            if first_sk is None or first_sk.attrib.get(f"set{ws_num}") != "true":
                raise ValueError(
                    f"Stage {sr.stage_name} WS{ws_num} PoB2 EHP check failed: main skill #1 is not enabled on set{ws_num}!"
                )
            exp_second = "true" if ws_num == 2 else "false"
            if is_el.attrib.get("useSecondWeaponSet") != exp_second:
                raise ValueError(
                    f"Stage {sr.stage_name} WS{ws_num} PoB2 EHP check failed: "
                    f"useSecondWeaponSet={is_el.attrib.get('useSecondWeaponSet')!r} != {exp_second!r}"
                )
        xml_by_ws[ws_num] = xml_ws

    def _measure_one(ws_num: int) -> tuple[int, dict[str, float], dict[str, dict[str, Any]] | None]:
        xml_ws = xml_by_ws[ws_num]
        if measure_fn is not None:
            return ws_num, dict(measure_fn(xml_ws)), None
        detailed_vals = pob_ehp.measure_pob_ehp_detailed(
            xml_ws,
            expected_weapon_set=ws_num,
            allow_partial_pack=allow_partial,
        )
        raw_vals = {t: float(info["total_ehp"]) for t, info in detailed_vals.items()}
        return ws_num, raw_vals, detailed_vals

    measured: dict[int, tuple[dict[str, float], dict[str, dict[str, Any]] | None]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_measure_one, ws_num) for ws_num in (1, 2)]
        for fut in futures:
            ws_num, raw_vals, detailed_vals = fut.result()
            measured[ws_num] = (raw_vals, detailed_vals)

    out: dict[str, dict[str, float]] = {}
    for ws_num in (1, 2):
        raw_vals, detailed_vals = measured[ws_num]
        filtered = {t: float(raw_vals[t]) for t in present_target_tiers if t in raw_vals}
        if enforce_floors:
            for t in present_target_tiers:
                if t not in filtered:
                    raise ValueError(f"WS{ws_num} PoB2 EHP verification missing measured tier {t!r}")
                if not pob_ehp.meets_ehp_floor(t, filtered[t]):
                    req = f">= {pob_ehp.LATE_EHP_FLOOR:g}" if t == "late" else f"> {pob_ehp.CHASE_EHP_FLOOR:g}"
                    raise ValueError(f"WS{ws_num} {t}: TotalEHP={filtered[t]!r} failed floor ({req})")
                if detailed_vals is not None and t in detailed_vals:
                    info = detailed_vals[t]
                    sr_t = sr_by_tier[t]
                    # 1) Every equipped 2-set gear slot in BuildState must actually be populated in PoB2!
                    pop_slots = info.get("populated_slots") or {}
                    for sl_key in sr_t.state.items:
                        if sl_key in _WS3_ONLY_SLOTS:
                            continue
                        pob_sl = _SLOT_TO_POB_NAME.get(sl_key)
                        if pob_sl and pob_sl not in pop_slots:
                            raise ValueError(
                                f"WS{ws_num} {t}: PoB2 silently dropped equipped slot {pob_sl!r} "
                                f"({sr_t.state.items[sl_key].base_name!r})!"
                            )
                    # 2) PoB2 attributes must meet PoB2 item/gem requirements (0 unmet requirements!),
                    # honoring `The Vertex` Variant 0 (`Skill Gems have no Attribute Requirements`) and
                    # Variant 1 (`Equipment has no Attribute Requirements`) if equipped.
                    _ws_items_v = sr_t.state.items.values()
                    _vertex_gems_w = any(
                        it.computed_global.get("vertex_gems_no_attr_req", 0.0) > 0.0 for it in _ws_items_v
                    )
                    _vertex_equip_w = any(
                        it.computed_global.get("vertex_equipment_no_attr_req", 0.0) > 0.0 for it in _ws_items_v
                    )
                    if not (_vertex_gems_w and _vertex_equip_w) and (
                        float(info["str"]) < float(info["req_str"])
                        or float(info["dex"]) < float(info["req_dex"])
                        or float(info["int"]) < float(info["req_int"])
                    ):
                        # When a single-axis Vertex variant is equipped, fall back to sim's exact waived reqs.
                        if _vertex_gems_w or _vertex_equip_w:
                            _wst_v = sim.resolve_character_stats(sr_t.state, weapon_set=ws_num)
                            _req_eq = (
                                (0, 0, 0)
                                if _vertex_equip_w
                                else (_wst_v.loadout.req_str, _wst_v.loadout.req_dex, _wst_v.loadout.req_int)
                            )
                            if (
                                float(info["str"]) < float(_req_eq[0])
                                or float(info["dex"]) < float(_req_eq[1])
                                or float(info["int"]) < float(_req_eq[2])
                            ):
                                raise ValueError(
                                    f"WS{ws_num} {t}: PoB2 unmet equipment attribute requirements (The Vertex): "
                                    f"{info['str']:.0f}/{info['dex']:.0f}/{info['int']:.0f} < "
                                    f"req {_req_eq[0]}/{_req_eq[1]}/{_req_eq[2]}"
                                )
                        else:
                            raise ValueError(
                                f"WS{ws_num} {t}: PoB2 unmet attribute requirements: "
                                f"{info['str']:.0f}/{info['dex']:.0f}/{info['int']:.0f} < "
                                f"req {info['req_str']:.0f}/{info['req_dex']:.0f}/{info['req_int']:.0f}"
                            )
                    # 3) PoB2 Fire/Cold/Lightning Res >= 75% when required
                    if sr_t.state.stage.require_ele_res_cap:
                        for r_lbl, r_k in (("Fire", "fire_res"), ("Cold", "cold_res"), ("Lightning", "light_res")):
                            if float(info[r_k]) < 75.0 - 1e-6:
                                raise ValueError(f"WS{ws_num} {t}: PoB2 {r_lbl} Res {info[r_k]:.1f}% < 75% hard floor")
                    # 4) PoB2 Spirit reserved <= Spirit cap
                    if float(info["spirit_reserved"]) > float(info["spirit"]) + 1e-6:
                        raise ValueError(
                            f"WS{ws_num} {t}: PoB2 Spirit over-reserved "
                            f"({info['spirit_reserved']:.0f} > {info['spirit']:.0f})"
                        )
        out[f"ws{ws_num}"] = filtered

    pob2_ver = ehp_gate.detect_pob2_version("unknown")
    for t, sr_t in sr_by_tier.items():
        if t in out.get("ws1", {}):
            sr_t.pob_ehp_ws1 = float(out["ws1"][t])
        if t in out.get("ws2", {}):
            sr_t.pob_ehp_ws2 = float(out["ws2"][t])
        if sr_t.pob_ehp_ws1 is not None or sr_t.pob_ehp_ws2 is not None:
            sr_t.pob2_version = pob2_ver

    if all(t in out.get(f"ws{n}", {}) for n in (1, 2) for t in ("late", "chase")):
        min_ehp = {t: min(out["ws1"][t], out["ws2"][t]) for t in ("late", "chase")}
        try:
            resolved_default_xml = (
                default_xml if default_xml is not None else build_unified_pob2_xml(results, validate=True)
            )
            rec = ehp_gate.make_pob_ehp_verification_record(
                resolved_default_xml,
                min_ehp,
                pob2_version=pob2_ver,
            )
        except ValueError:
            if enforce_floors:
                raise
            rec = None
        if rec is not None:
            results.pob_ehp_verification = rec
    return out


# ===========================================================================
# 5. Full Pack Exporter
# ===========================================================================


@dataclass
class UnifiedExportSummary:
    """Artifacts and verification metadata returned by ``export_unified_build``."""

    build_id: str
    locale: ExportLocale
    output_dir: Path
    xml_path: Path
    code_path: Path
    links_path: Path
    pob_url: str
    uploaded: bool
    stage_files: dict[int, Path] = field(default_factory=dict)
    stage_docs: dict[int, dict[str, Any]] = field(default_factory=dict)
    pob_ehp_by_ws: dict[str, dict[str, float]] | None = None


def _stage_filename(spec: BuildSpec, stage: StageSpec) -> str:
    slug = spec.display_name.replace(" ", "_")
    st_slug = stage.name.replace(" ", "_")
    if not stage.is_campaign and st_slug in ("Early", "Mid", "Late"):
        st_slug = f"{st_slug}_Endgame"
    return f"{slug}_{st_slug}.build"


def export_unified_build(
    results: UnifiedBuildResults,
    *,
    output_dir: Path | str | None = None,
    locale: ExportLocale | None = None,
    upload: bool = False,
    verify_pob_ehp: bool = False,
    upload_fn=None,
    ehp_measure_fn=None,
) -> UnifiedExportSummary:
    """Export all stages in ``results`` to `.build` JSON files + multi-stage PoB2 XML / `.pob2.txt`."""
    spec = results.spec
    loc: ExportLocale = locale if locale is not None else spec.locale
    out_dir = Path(output_dir) if output_dir is not None else spec.build_dir
    stages_dir = out_dir / "stages"
    pob_dir = out_dir / "pob2"
    stages_dir.mkdir(parents=True, exist_ok=True)
    pob_dir.mkdir(parents=True, exist_ok=True)

    xml_text = build_unified_pob2_xml(results, validate=True)

    pob_ehp_by_ws: dict[str, dict[str, float]] | None = None
    if verify_pob_ehp:
        if ehp_measure_fn is not None or ehp_gate.has_live_pob_ehp_env():
            pob_ehp_by_ws = verify_dual_weapon_set_pob_ehp(results, measure_fn=ehp_measure_fn, default_xml=xml_text)
            if pob_ehp_by_ws and hasattr(results, "save_json"):
                results.save_json(out_dir / f"{spec.build_id}_unified_results.json")
        else:
            # Offline verification uses the gameplay-bound `pob_ehp_verification` record when present.
            ehp_gate.verify_export_pob_ehp_gate(
                xml_text,
                results_doc={"pob_ehp_verification": getattr(results, "pob_ehp_verification", None)},
                upload=upload,
            )

    stem = f"{spec.build_id}_1.0"
    sync_res = se.sync_pob_links_and_manifest(
        xml_text,
        pob_dir=pob_dir,
        stem=stem,
        link_key=spec.build_id,
        upload=upload,
        upload_fn=upload_fn,
    )

    stage_files: dict[int, Path] = {}
    stage_docs: dict[int, dict[str, Any]] = {}
    for sr in results.ordered_stages():
        doc = build_stage_build_doc(sr, pob_url=sync_res.pob_url, locale=loc)
        fpath = stages_dir / _stage_filename(spec, sr.state.stage)
        fpath.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        stage_files[sr.stage_num] = fpath
        stage_docs[sr.stage_num] = doc

    return UnifiedExportSummary(
        build_id=spec.build_id,
        locale=loc,
        output_dir=out_dir,
        xml_path=sync_res.xml_path,
        code_path=sync_res.code_path,
        links_path=sync_res.links_path,
        pob_url=sync_res.pob_url,
        uploaded=sync_res.uploaded,
        stage_files=stage_files,
        stage_docs=stage_docs,
        pob_ehp_by_ws=pob_ehp_by_ws,
    )
