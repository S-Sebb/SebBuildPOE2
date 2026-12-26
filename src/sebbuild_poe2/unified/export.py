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

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import ehp_gate
from sebbuild_poe2.core import gem_meta as gm
from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.core import jewel_engine as je
from sebbuild_poe2.core import stage_export as se
from sebbuild_poe2.core import tree_graph as tg
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import sim
from sebbuild_poe2.unified.optimizer import UnifiedBuildResults, UnifiedStageResult
from sebbuild_poe2.unified.specs import BuildSpec, ExportLocale, StageSpec

__all__ = [
    "UnifiedExportSummary",
    "build_stage_build_doc",
    "build_unified_pob2_xml",
    "export_unified_build",
    "format_unified_pob_item",
    "verify_dual_weapon_set_pob_ehp",
]

# ===========================================================================
# 1. Verified PoE2DB Localization Tables (zh_TW with clean EN fallback)
# ===========================================================================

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

_ZH_SKILLS: Mapping[str, str] = {
    "Worldcutter": "滅世天切",
    "Cyclone": "旋風斬",
    "Bloodied Blade": "浴血之刃",
    "Charged Slash": "蓄能斬擊",
    "Sand Scour": "沙塵斬",
    "Earthrend": "裂地斬",
    "Haemorrhage": "大出血",
    "Blade Plunge": "劍刃突刺",
    "Perforate": "穿刺",
    "Rending Dash": "風切突刺",
    "Eviscerate": "剔骨",
    "Skewer": "貫穿",
    "Engage": "交鋒",
    "Sandblast": "沙暴衝擊",
    "Gladiator's Prowess": "角鬥士之威",
    "Blade of Night": "夜之刃",
    "Shadow Assault": "暗影突襲",
    "Whirling Blades": "迴旋之刃",
    "Viper Strike": "毒蛇打擊",
    "Shroud": "幽影覆體",
    "Cobra Lash": "眼鏡蛇鞭擊",
    "Infernal Cry": "煉獄戰吼",
    "Sniper's Mark": "狙擊者印記",
    "Freezing Mark": "冰凍印記",
    "War Banner": "戰爭之旗",
    "Herald of Blood": "鮮血之捷",
    "Herald of Ice": "寒冰之捷",
    "Herald of Thunder": "閃電之捷",
    "Herald of Ash": "灰燼之捷",
    "Herald of Chayula": "夏烏拉之捷",
    "Wind Dancer": "風舞者",
    "Ghost Dance": "鬼舞",
    "Berserk": "狂戰",
    "Attrition": "消耗戰",
    "Charge Regulation": "充能調節",
    "Mana Remnants": "魔力殘留",
    "Withering Presence": "凋零光環",
    "Into the Breach": "深入裂痕",
    "Archon of Chayula": "夏烏拉執政官",
    "Scavenged Plating": "拾荒護甲",
    "Seething Metal": "沸騰之鐵",
    "Jagged Edge": "鋸齒利刃",
}

_ZH_UNIQUES: Mapping[str, str] = {
    "Cloak of Flame": "烈炎之袍",
    "Hinekora's Sight": "悉妮蔻拉之眼",
    "Soul Tether": "靈魂羈絆",
    "Mageblood": "魔血",
    "Original Sin": "原罪",
    "Kalandra's Touch": "卡蘭德之觸",
    "Lavianga's Spirits": "拉維安加之泉",
    "Cradle of Blood": "鮮血搖籃",
    "Belmund's Bane": "貝爾蒙德之禍",
    "Greentusk": "綠牙",
    "Valako's Roar": "瓦拉庫的咆哮",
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
    "ManaFlask1": ("Flask1", 1, 0),
    "Charm1": ("Charm1", 0, 0),
}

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
    "ManaFlask1": "Flask 2",
    "Charm1": "Charm 1",
}


def _loc_skill(name: str, locale: ExportLocale) -> str:
    return _ZH_SKILLS.get(name, name) if locale == "zh_TW" else name


def _loc_unique(name: str, locale: ExportLocale) -> str:
    return _ZH_UNIQUES.get(name, name) if locale == "zh_TW" else name


def _loc_stage(stage: StageSpec, locale: ExportLocale) -> str:
    return _ZH_STAGE_NAMES.get(stage.name, stage.name) if locale == "zh_TW" else stage.name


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
    if item.augments:
        lines.append("Sockets: " + " ".join(["S"] * len(item.augments)))
    lines.append(f"Item Level: {int(item.ilvl)}")

    if item.implicit_lines_override is not None:
        imps = list(item.implicit_lines_override)
    else:
        bdef = cat.all_base_items().get(item.base_name)
        imps = list(bdef.implicit_lines) if (bdef is not None and bdef.implicit_lines) else []
    if item.anoint_name:
        imps.append(f"Allocates {item.anoint_name}")

    lines.append(f"Implicits: {len(imps)}")
    lines.extend(imps)

    trailing: list[str] = []
    for ln in item.all_explicit_lines():
        clean = ln.strip()
        if clean in ("Corrupted", "Sanctified"):
            if clean not in trailing:
                trailing.append(clean)
            continue
        lines.append(ln)

    for aug_name in item.augments:
        aug_def = im.AUGMENTS.get(aug_name)
        if aug_def is not None:
            lines.append(f"{{crafted}}{aug_def.text}")

    lines.extend(trailing)
    return "\n".join(lines)


# ===========================================================================
# 3. 100% State-Derived Prose & `.build` Stage Document Builder
# ===========================================================================


def _state_derived_description(sr: UnifiedStageResult, locale: ExportLocale) -> str:
    """Generate concise (<= 8 lines) 100% state-derived `.build` description with zero drift."""
    st = sr.state
    res = sr.sim
    enabled = [eq for eq in st.skills if eq.enabled]

    boss_skills = [eq for eq in enabled if eq.role == "boss"]
    clear_skills = [eq for eq in enabled if eq.role == "clear"]
    if not clear_skills and boss_skills:
        clear_skills = list(boss_skills)
    if not boss_skills and clear_skills:
        boss_skills = list(clear_skills)

    util_skills = [eq for eq in enabled if eq.role in ("warcry", "mark", "utility", "banner")]
    spirit_skills = [
        eq
        for eq in enabled
        if cat.load_skill_spec(eq.name).is_persistent or cat.load_skill_spec(eq.name).reservation_spirit > 0
    ]

    ws1_skills = [eq for eq in enabled if 1 in eq.weapon_sets and eq not in spirit_skills]
    ws2_skills = [eq for eq in enabled if 2 in eq.weapon_sets and eq not in spirit_skills]
    ws3_skills = [eq for eq in enabled if 3 in eq.weapon_sets and eq not in spirit_skills]

    uniques = [it for it in st.items.values() if it.rarity == "Unique"]
    am = st.items.get("Amulet1")
    anoint_nm = am.anoint_name if (am is not None and am.anoint_name) else None

    lines: list[str] = []
    if locale == "zh_TW":
        sep = "、"
        # Line 1: Anoint + Uniques (only if actually present!)
        head_bits: list[str] = []
        if anoint_nm:
            head_bits.append(f"<rgb(255, 220, 110)>{{塗油：}}{anoint_nm}")
        if uniques:
            u_str = sep.join(_loc_unique(u.name, locale) for u in uniques)
            head_bits.append(f"<orange>{{核心傳奇：}}{u_str}")
        if head_bits:
            lines.append("｜".join(head_bits))

        # Line 2: Clear rotation strictly from equipped skills
        clr_str = sep.join(_loc_skill(e.name, locale) for e in clear_skills) or "主攻"
        lines.append(f"<rgb(255, 105, 105)>{{清怪：}}{clr_str}")

        # Line 3: Boss rotation strictly from equipped utility + boss skills
        boss_seq = [*util_skills, *boss_skills]
        boss_str = " → ".join(dict.fromkeys(_loc_skill(e.name, locale) for e in boss_seq)) or "主攻"
        lines.append(f"<rgb(105, 220, 135)>{{打王：}}{boss_str}")

        # Line 4: Weapon Sets I / II (/ III) strictly matching `weapon_sets`
        ws_bits: list[str] = []
        if ws1_skills:
            ws_bits.append(
                f"<rgb(255, 105, 105)>{{套裝 I：}}{sep.join(_loc_skill(e.name, locale) for e in ws1_skills)}"
            )
        if ws2_skills:
            ws_bits.append(
                f"<rgb(105, 220, 135)>{{套裝 II：}}{sep.join(_loc_skill(e.name, locale) for e in ws2_skills)}"
            )
        if ws3_skills:
            ws_bits.append(
                f"<rgb(255, 220, 110)>{{套裝 III：}}{sep.join(_loc_skill(e.name, locale) for e in ws3_skills)}"
            )
        if ws_bits:
            lines.append("｜".join(ws_bits))

        # Line 5: Spirit buffs (strictly from `spirit_skills`)
        if spirit_skills:
            sp_parts = []
            for e in spirit_skills:
                ps_sups = [
                    s for s in e.supports if s in cat._support_catalog() and cat.get_support_effect(s).spirit_add > 0
                ]
                lbl = _loc_skill(e.name, locale)
                if ps_sups:
                    lbl += f"（{'+'.join(ps_sups)}）"
                sp_parts.append(lbl)
            lines.append(
                f"<rgb(170, 205, 235)>{{精魂（{res.spirit_ledger.total_reserved:.0f}/{res.spirit_ledger.total_capacity:.0f}）：}}{sep.join(sp_parts)}"
            )

        # Line 6: Attributes & Resistances summary
        ws1 = res.ws1_stats
        d1 = res.defense_ws1
        lines.append(
            f"<rgb(200, 220, 255)>{{屬性與抗性：}}力 {ws1.strength}／敏 {ws1.dexterity}／智 {ws1.intelligence}｜"
            f"火 {d1.net_fire_res_pct:.0f}%／冰 {d1.net_cold_res_pct:.0f}%／電 {d1.net_light_res_pct:.0f}%"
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

        boss_seq = [*util_skills, *boss_skills]
        boss_str = " -> ".join(dict.fromkeys(e.name for e in boss_seq)) or "Primary"
        lines.append(f"<orange>{{Boss:}} {boss_str}")

        ws_bits = []
        if ws1_skills:
            ws_bits.append(f"<rgb(110, 195, 255)>{{Set I:}} {sep.join(e.name for e in ws1_skills)}")
        if ws2_skills:
            ws_bits.append(f"<orange>{{Set II:}} {sep.join(e.name for e in ws2_skills)}")
        if ws3_skills:
            ws_bits.append(f"<rgb(255, 210, 100)>{{Set III:}} {sep.join(e.name for e in ws3_skills)}")
        if ws_bits:
            lines.append(" | ".join(ws_bits))

        if spirit_skills:
            sp_parts = []
            for e in spirit_skills:
                ps_sups = [
                    s for s in e.supports if s in cat._support_catalog() and cat.get_support_effect(s).spirit_add > 0
                ]
                lbl = f"{e.name} ({', '.join(ps_sups)})" if ps_sups else e.name
                sp_parts.append(lbl)
            lines.append(
                f"<rgb(170, 205, 235)>{{Spirit ({res.spirit_ledger.total_reserved:.0f}/{res.spirit_ledger.total_capacity:.0f}):}} {sep.join(sp_parts)}"
            )

        ws1 = res.ws1_stats
        d1 = res.defense_ws1
        lines.append(
            f"<rgb(200, 220, 255)>{{Stats & Res:}} {ws1.strength} STR / {ws1.dexterity} DEX / {ws1.intelligence} INT | "
            f"F {d1.net_fire_res_pct:.0f}% / C {d1.net_cold_res_pct:.0f}% / L {d1.net_light_res_pct:.0f}%"
        )

    return "\n".join(lines[:8])


def _skill_tooltip(eq: sim.EquippedSkill, locale: ExportLocale) -> str:
    ws_sorted = sorted(eq.weapon_sets)
    if locale == "zh_TW":
        ws_lbl = "／".join(f"套裝 {'I' * w if w <= 3 else str(w)}" for w in ws_sorted)
        return f"<rgb(170, 205, 235)>{{{ws_lbl}：}}{_loc_skill(eq.name, locale)}（Lv{eq.gem_lv}）"
    ws_lbl = "/".join(f"Set {'I' * w if w <= 3 else str(w)}" for w in ws_sorted)
    return f"<rgb(170, 205, 235)>{{{ws_lbl}:}} {eq.name} (Lv{eq.gem_lv})"


def _item_slot_tooltip(it: im.LiteralItem, locale: ExportLocale) -> str:
    lines_exp = it.all_explicit_lines()[:4]
    aug_str = (", ".join(it.augments)) if it.augments else ""
    if locale == "zh_TW":
        disp = _loc_unique(it.name, locale) if it.rarity == "Unique" else it.base_name
        hdr = f"<orange>{{傳奇：}}{disp}" if it.rarity == "Unique" else f"<green>{{基底：}}{disp}（iLvl {it.ilvl}）"
        parts = [hdr, *lines_exp]
        if it.anoint_name:
            parts.append(f"塗油：{it.anoint_name}")
        if aug_str:
            parts.append(f"符文：{aug_str}")
        return "\n".join(parts)
    hdr = (
        f"<orange>{{Unique:}} {it.name} ({it.base_name})"
        if it.rarity == "Unique"
        else f"<green>{{Base:}} {it.base_name} (iLvl {it.ilvl})"
    )
    parts = [hdr, *lines_exp]
    if it.anoint_name:
        parts.append(f"Anoint: {it.anoint_name}")
    if aug_str:
        parts.append(f"Runes: {aug_str}")
    return "\n".join(parts)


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

    if loc == "zh_TW":
        title = f"{spec.display_name} {st_disp}" + (f"（{asc_disp}）" if asc_disp else "")
        default_author = f"流亡黯道 2 1.0 {spec.display_name} 統一引擎流派包"
        travel_labels = se.DEFAULT_TRAVEL_LABELS_ZH_TW
    else:
        title = f"{st_disp} - {asc_disp or spec.class_name} ({spec.display_name})"
        default_author = f"PoE2 1.0 {spec.display_name} Unified Engine Pack"
        travel_labels = se.DEFAULT_TRAVEL_LABELS_EN

    geom = je.get_default_geometry()
    passives = se.build_stage_passives_with_jewels(
        list(st.shared_nodes),
        list(st.asc_nodes),
        dict(st.travel_map),
        list(st.jewels.values()),
        disconnected_nodes=list(st.disconnected_nodes),
        ws1_nodes=list(st.ws1_nodes),
        ws2_nodes=list(st.ws2_nodes),
        travel_labels=travel_labels,
        geom=geom,
    )

    skills_arr: list[dict[str, Any]] = []
    gem_map = gm.load_all_gem_meta()
    for eq in st.skills:
        if not eq.enabled:
            continue
        gmeta = gm.get_gem_meta(eq.name, meta=gem_map)
        sk_entry: dict[str, Any] = {
            "id": gmeta.metadata_id,
            "level_interval": [1, 100],
            "additional_text": _skill_tooltip(eq, loc),
        }
        if eq.supports:
            sk_entry["support_skills"] = [
                {
                    "id": gm.get_gem_meta(sn, meta=gem_map).metadata_id,
                    "level_interval": [1, 100],
                }
                for sn in eq.supports
            ]
        skills_arr.append(sk_entry)

    inv_entries: list[dict[str, Any]] = []
    for sl_key, it in st.items.items():
        if sl_key not in _SLOT_TO_INVENTORY_ID:
            continue
        inv_id, sx, sy = _SLOT_TO_INVENTORY_ID[sl_key]
        inv_entries.append(
            se.make_inventory_slot(
                inv_id,
                _item_slot_tooltip(it, loc),
                slot_x=sx,
                slot_y=sy,
                unique_name=it.name if it.rarity == "Unique" else None,
            )
        )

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


def _build_pob_stage_spec(sr: UnifiedStageResult, *, force_ws: int | None = None) -> se.PobStageSpec:
    st = sr.state
    spec = st.spec
    c_id, a_id, _ = _class_and_asc_ids(spec.class_name, st.ascendancy_id)

    pob_skills: list[se.PobSkillSpec] = []
    # Put the active skill for `force_ws` (or boss primary) first so mainSocketGroup="1" hits it!
    ordered_eq = [eq for eq in st.skills if eq.enabled]
    if force_ws is not None:
        ordered_eq.sort(
            key=lambda e: (
                0 if (force_ws in e.weapon_sets and e.role in ("boss", "clear")) else 1,
                0 if force_ws in e.weapon_sets else 1,
            )
        )
    else:
        ordered_eq.sort(key=lambda e: 0 if e.role == "boss" else (1 if e.role == "clear" else 2))

    for eq in ordered_eq:
        pob_skills.append(
            se.PobSkillSpec(
                name=eq.name,
                level=eq.gem_lv,
                quality=eq.quality,
                supports=tuple(eq.supports),
                enabled=eq.enabled,
                label=eq.name,
                weapon_sets=eq.weapon_sets,
            )
        )

    items_pob: dict[str, str] = {}
    for sl_key, it in st.items.items():
        pob_slot = _SLOT_TO_POB_NAME.get(sl_key)
        if pob_slot:
            items_pob[pob_slot] = format_unified_pob_item(it)
    # Mirror Weapon1/Offhand1 into Swap slots if explicit Weapon2/Offhand2 absent so WS2 has real weapons!
    if "Weapon 1 Swap" not in items_pob and "Weapon 1" in items_pob:
        items_pob["Weapon 1 Swap"] = items_pob["Weapon 1"]
    if "Weapon 2 Swap" not in items_pob and "Weapon 2" in items_pob:
        items_pob["Weapon 2 Swap"] = items_pob["Weapon 2"]

    all_base_nodes = list(dict.fromkeys([*st.shared_nodes, *st.asc_nodes, *st.disconnected_nodes]))
    use_ws2 = (force_ws == 2) if force_ws is not None else bool(st.ws2_nodes or "Weapon2" in st.items)
    title = f"Stage {st.stage.stage_num:02d} {st.stage.name} Lv{st.stage.char_lv}"

    return se.PobStageSpec(
        title=title,
        char_level=st.stage.char_lv,
        class_id=c_id,
        ascend_class_id=a_id,
        nodes=all_base_nodes,
        skills=pob_skills,
        travel_map=dict(st.travel_map),
        ws1_nodes=list(st.ws1_nodes),
        ws2_nodes=list(st.ws2_nodes),
        items_by_slot=items_pob,
        jewels=list(st.jewels.values()),
        use_second_weapon_set=use_ws2,
        point_budget=st.stage.passive_budget,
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

    # State-derived PoB2 notes summarizing every exported stage
    note_lines = [f"{results.spec.display_name} — Unified PoE2 1.0+ Engine Export"]
    for sr in ordered:
        s = sr.sim
        eq_names = ", ".join(e.name for e in sr.state.skills if e.enabled)
        note_lines.append(
            f"- {sr.stage_name} (Lv{sr.state.stage.char_lv}): Boss {s.boss.dps:,.0f} DPS | Clear {s.clear.dps:,.0f} DPS | "
            f"Est EHP {s.pob_ehp_est:,.0f} | Skills: {eq_names}"
        )

    player_stats = {
        "Life": round(last_sr.sim.ws1_stats.max_life),
        "EnergyShield": round(last_sr.sim.ws1_stats.max_es),
        "Mana": round(last_sr.sim.ws1_stats.max_mana),
        "TotalEHP": round(last_sr.sim.pob_ehp_est),
    }

    return se.build_pob2_xml_with_weapon_sets(
        pob_stages,
        class_name=results.spec.class_name,
        ascend_class_name=asc_name,
        player_stats=player_stats,
        notes="\n".join(note_lines),
        active_stage_index=len(pob_stages),
        resistance_penalty=-60,
        num_weapon_sets=2,
        validate=validate,
    )


def verify_dual_weapon_set_pob_ehp(
    results: UnifiedBuildResults,
    *,
    measure_fn=None,
) -> dict[str, dict[str, float]]:
    """Verify live headless PoB2 TotalEHP on BOTH Weapon Set I and Weapon Set II.

    For each weapon set (1 and 2), builds a PoB2 XML whose ``mainSocketGroup="1"`` is an active
    skill enabled on that weapon set and whose ``useSecondWeaponSet`` matches that weapon set,
    then verifies ``Late >= 12,000`` and ``Chase > 15,000`` via ``core.ehp_gate``.
    """
    meas = measure_fn if measure_fn is not None else ehp_gate.assert_pob_ehp
    out: dict[str, dict[str, float]] = {}
    for ws_num in (1, 2):
        xml_ws = build_unified_pob2_xml(results, force_ws=ws_num, validate=True)
        # Confirm XML skill #1 in active SkillSet is actually enabled on `ws_num`
        root = ET.fromstring(xml_ws)
        active_ss_id = root.find("./Skills").attrib["activeSkillSet"]  # type: ignore[union-attr]
        ss_el = next(el for el in root.findall("./Skills/SkillSet") if el.attrib.get("id") == active_ss_id)
        first_sk = ss_el.find("Skill")
        if first_sk is not None and first_sk.attrib.get(f"set{ws_num}") != "true":
            raise ValueError(f"WS{ws_num} PoB2 EHP check failed: main skill #1 is not enabled on set{ws_num}!")
        out[f"ws{ws_num}"] = dict(ehp_gate.assert_pob_ehp_values(meas(xml_ws)))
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
            pob_ehp_by_ws = verify_dual_weapon_set_pob_ehp(results, measure_fn=ehp_measure_fn)
        else:
            raise RuntimeError(
                "verify_pob_ehp=True requires live PoB2 environment (SEBBUILD_POB2_SRC & SEBBUILD_LUAJIT) "
                "or an explicit ehp_measure_fn."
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
