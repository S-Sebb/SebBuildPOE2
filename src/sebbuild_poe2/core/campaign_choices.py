"""Unified PoE2 1.0 7-choice campaign reward layer shared across all builds.

Centralizes:
  1. ``normalize_campaign_choices`` / ``resolve_pack_campaign_choices`` / ``campaign_choices_to_dict`` —
     deterministic validation, default resolution, and JSON serialization of ``core.mechanics.CampaignChoices``.
  2. ``format_campaign_choices_pob2_inputs`` / ``restore_pob2_quest_multiline_entities`` /
     ``inject_pob2_campaign_config_xml`` — Priority-1 PoB2 v0.26.0 ``Data/QuestRewards.lua`` `<Config>` XML
     `<Input>` emission for all 7 selectable campaign choices with multiline entity restoration.
  3. ``format_campaign_quest_guide_line`` — localized Act 2–4 bonus guide formatting (``en`` and ``zh-TW``).
  4. ``iter_campaign_choice_candidates`` / ``optimize_campaign_choices`` — generic deterministic joint
     search over any subset of the 7 campaign choices.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core.mechanics import CampaignChoices

__all__ = [
    "CLAN_RELIC_OPTIONS",
    "GODDESS_OF_JUSTICE_OPTIONS",
    "INVOKER_DEFAULT_CAMPAIGN_CHOICES",
    "KARUI_LESSON_OPTIONS",
    "MAA_DEFAULT_CAMPAIGN_CHOICES",
    "PERMANENT_CAMPAIGN_FIELDS",
    "PERMANENT_QUEST_UNLOCK_ACT",
    "SWAPPABLE_CAMPAIGN_FIELDS",
    "TATTOO_NGAMAHU_OPTIONS",
    "TATTOO_TASALIO_OPTIONS",
    "TATTOO_TAWHOA_OPTIONS",
    "VENOM_DRAUGHT_OPTIONS",
    "CampaignChoices",
    "audit_permanent_campaign_consistency",
    "campaign_choices_to_dict",
    "campaign_tattoo_attribute_bonuses",
    "format_campaign_choices_pob2_inputs",
    "format_campaign_quest_guide_line",
    "inject_pob2_campaign_config_xml",
    "iter_campaign_choice_candidates",
    "locked_campaign_fields_for_stage",
    "normalize_campaign_choices",
    "optimize_campaign_choices",
    "resolve_pack_campaign_choices",
    "restore_pob2_quest_multiline_entities",
]

# Priority-1/2 PoE2 1.0+ permanence contract (`Quest_us.txt:90-275`, `QuestRewards.lua:55-260`):
# Act 3 Venom Draught + Act 4 Karui Lesson & Halls of the Dead tattoos are one-time permanent choices;
# Act 2 Valley of the Titans (Clan Relic) and Act 4 Abandoned Prison (Goddess of Justice) are swappable at altars.
PERMANENT_QUEST_UNLOCK_ACT: dict[str, int] = {
    "venom_draught": 3,
    "karui_lesson": 4,
    "tattoo_ngamahu": 4,
    "tattoo_tasalio": 4,
    "tattoo_tawhoa": 4,
}
PERMANENT_CAMPAIGN_FIELDS: frozenset[str] = frozenset(PERMANENT_QUEST_UNLOCK_ACT.keys())
SWAPPABLE_CAMPAIGN_FIELDS: frozenset[str] = frozenset({"clan_relic", "goddess_of_justice"})


def locked_campaign_fields_for_stage(stage_num: int, prev_stage_num: int | None) -> frozenset[str]:
    """Return permanent campaign fields that MUST remain identical to ``prev_stage_num`` at ``stage_num``."""
    if prev_stage_num is None:
        return frozenset()
    return frozenset(
        fname
        for fname, unlock_act in PERMANENT_QUEST_UNLOCK_ACT.items()
        if prev_stage_num >= unlock_act and stage_num >= unlock_act
    )


def audit_permanent_campaign_consistency(
    stage_choices: Sequence[tuple[int, CampaignChoices]],
) -> list[str]:
    """Return violation messages if any permanent campaign choice mutates after its unlock act."""
    ordered = sorted(stage_choices, key=lambda pair: int(pair[0]))
    seen: dict[str, tuple[int, str]] = {}
    errors: list[str] = []
    for snum, cc in ordered:
        for fname, unlock_act in sorted(PERMANENT_QUEST_UNLOCK_ACT.items()):
            if int(snum) < unlock_act:
                continue
            val = str(getattr(cc, fname))
            if fname not in seen:
                seen[fname] = (int(snum), val)
            else:
                first_snum, first_val = seen[fname]
                if val != first_val:
                    errors.append(
                        f"Permanent campaign choice {fname!r} drifted from {first_val!r} (stage {first_snum}) "
                        f"to {val!r} (stage {snum})"
                    )
    return errors


CLAN_RELIC_OPTIONS: tuple[Literal["kabala", "sun"], ...] = ("kabala", "sun")
VENOM_DRAUGHT_OPTIONS: tuple[Literal["stone", "veil", "clarity"], ...] = ("stone", "veil", "clarity")
KARUI_LESSON_OPTIONS: tuple[Literal["kaom", "rakiata"], ...] = ("kaom", "rakiata")
TATTOO_NGAMAHU_OPTIONS: tuple[Literal["fire_res", "str"], ...] = ("fire_res", "str")
TATTOO_TASALIO_OPTIONS: tuple[Literal["cold_res", "int"], ...] = ("cold_res", "int")
TATTOO_TAWHOA_OPTIONS: tuple[Literal["light_res", "dex"], ...] = ("light_res", "dex")
GODDESS_OF_JUSTICE_OPTIONS: tuple[Literal["life_flask", "mana_flask"], ...] = ("life_flask", "mana_flask")

MAA_DEFAULT_CAMPAIGN_CHOICES = CampaignChoices(
    clan_relic="kabala",
    venom_draught="stone",
    karui_lesson="kaom",
    tattoo_ngamahu="fire_res",
    tattoo_tasalio="cold_res",
    tattoo_tawhoa="light_res",
    goddess_of_justice="life_flask",
)

INVOKER_DEFAULT_CAMPAIGN_CHOICES = CampaignChoices(
    clan_relic="kabala",
    venom_draught="clarity",
    karui_lesson="kaom",
    tattoo_ngamahu="fire_res",
    tattoo_tasalio="cold_res",
    tattoo_tawhoa="light_res",
    goddess_of_justice="mana_flask",
)

_QUEST_INPUT_ATTR_RE = re.compile(
    r'(<Input\b[^>]*\bname="quest[^"]*"[^>]*\bstring=")([^"]*)(")',
)


def normalize_campaign_choices(
    raw_or_choices: CampaignChoices | Mapping[str, object] | None = None,
    *,
    karui_lesson: str | None = None,
    defaults: CampaignChoices | None = None,
    override_karui_on_instance: bool = False,
) -> CampaignChoices:
    """Resolve a ``CampaignChoices``, persisted JSON dict (or wrapper dict), or legacy ``karui_lesson`` string.

    Args:
        raw_or_choices: Existing ``CampaignChoices``, plain dict of 7 choices, outer record dict containing
            ``"campaign_choices"``, or ``None``.
        karui_lesson: Optional Act 4 Karui Lesson fallback/override (``"kaom"`` or ``"rakiata"``).
        defaults: Fallback values when a field is omitted. Defaults to ``CampaignChoices()``.
        override_karui_on_instance: When ``True`` and ``raw_or_choices`` is already a ``CampaignChoices``,
            apply an explicit valid ``karui_lesson`` override if it differs.
    """
    base = defaults if defaults is not None else CampaignChoices()
    norm_kl = str(karui_lesson).strip().lower() if karui_lesson is not None else ""
    if isinstance(raw_or_choices, CampaignChoices):
        if override_karui_on_instance and norm_kl in ("kaom", "rakiata") and raw_or_choices.karui_lesson != norm_kl:
            return CampaignChoices(
                clan_relic=raw_or_choices.clan_relic,
                venom_draught=raw_or_choices.venom_draught,
                karui_lesson=norm_kl,  # type: ignore[arg-type]
                tattoo_ngamahu=raw_or_choices.tattoo_ngamahu,
                tattoo_tasalio=raw_or_choices.tattoo_tasalio,
                tattoo_tawhoa=raw_or_choices.tattoo_tawhoa,
                goddess_of_justice=raw_or_choices.goddess_of_justice,
            )
        return raw_or_choices

    src: Mapping[str, object] = raw_or_choices if isinstance(raw_or_choices, Mapping) else {}
    outer_kl = src.get("karui_lesson")
    if "campaign_choices" in src and isinstance(src["campaign_choices"], Mapping):
        src = src["campaign_choices"]

    raw_kl = src.get("karui_lesson")
    if raw_kl is not None and str(raw_kl).strip():
        eff_kl = str(raw_kl).strip().lower()
    elif outer_kl is not None and str(outer_kl).strip():
        eff_kl = str(outer_kl).strip().lower()
    elif norm_kl:
        eff_kl = norm_kl
    else:
        eff_kl = base.karui_lesson
    if override_karui_on_instance and norm_kl in ("kaom", "rakiata"):
        eff_kl = norm_kl
    if eff_kl not in ("kaom", "rakiata"):
        eff_kl = base.karui_lesson

    if not src:
        return CampaignChoices(
            clan_relic=base.clan_relic,
            venom_draught=base.venom_draught,
            karui_lesson=eff_kl,  # type: ignore[arg-type]
            tattoo_ngamahu=base.tattoo_ngamahu,
            tattoo_tasalio=base.tattoo_tasalio,
            tattoo_tawhoa=base.tattoo_tawhoa,
            goddess_of_justice=base.goddess_of_justice,
        )

    def _pick(field: str, default_val: str) -> str:
        val = src.get(field)
        s = str(val).strip().lower() if val is not None else ""
        return s or default_val

    return CampaignChoices(
        clan_relic=_pick("clan_relic", base.clan_relic),  # type: ignore[arg-type]
        venom_draught=_pick("venom_draught", base.venom_draught),  # type: ignore[arg-type]
        karui_lesson=eff_kl,  # type: ignore[arg-type]
        tattoo_ngamahu=_pick("tattoo_ngamahu", base.tattoo_ngamahu),  # type: ignore[arg-type]
        tattoo_tasalio=_pick("tattoo_tasalio", base.tattoo_tasalio),  # type: ignore[arg-type]
        tattoo_tawhoa=_pick("tattoo_tawhoa", base.tattoo_tawhoa),  # type: ignore[arg-type]
        goddess_of_justice=_pick("goddess_of_justice", base.goddess_of_justice),  # type: ignore[arg-type]
    )


def resolve_pack_campaign_choices(
    pack_or_rec: Mapping[str, object] | None = None,
    *,
    karui_lesson: str | None = None,
    defaults: CampaignChoices | None = None,
    tier_order: Sequence[str] = ("chase", "late", "mid", "early"),
) -> CampaignChoices:
    """Resolve the single character-wide 7-choice campaign reward config from a tier pack or stage record."""
    raw: Mapping[str, object] | None = None
    eff_kl: str | None = karui_lesson
    if isinstance(pack_or_rec, Mapping):
        if isinstance(pack_or_rec.get("campaign_choices"), Mapping):
            raw = pack_or_rec["campaign_choices"]
        else:
            for tk in tier_order:
                sub = pack_or_rec.get(tk)
                if isinstance(sub, Mapping) and isinstance(sub.get("campaign_choices"), Mapping):
                    raw = sub["campaign_choices"]
                    break
        if pack_or_rec.get("karui_lesson"):
            eff_kl = str(pack_or_rec["karui_lesson"])
        elif isinstance(pack_or_rec.get("early"), Mapping) and pack_or_rec["early"].get("karui_lesson"):
            eff_kl = str(pack_or_rec["early"]["karui_lesson"])
        elif isinstance(pack_or_rec.get("chase"), Mapping) and pack_or_rec["chase"].get("karui_lesson"):
            eff_kl = str(pack_or_rec["chase"]["karui_lesson"])
    return normalize_campaign_choices(raw, karui_lesson=eff_kl, defaults=defaults)


def campaign_choices_to_dict(choices: CampaignChoices) -> dict[str, str]:
    """Serialize all 7 PoE2 1.0 campaign choices into a deterministic JSON-safe dictionary."""
    return {
        "clan_relic": choices.clan_relic,
        "venom_draught": choices.venom_draught,
        "karui_lesson": choices.karui_lesson,
        "tattoo_ngamahu": choices.tattoo_ngamahu,
        "tattoo_tasalio": choices.tattoo_tasalio,
        "tattoo_tawhoa": choices.tattoo_tawhoa,
        "goddess_of_justice": choices.goddess_of_justice,
    }


def campaign_tattoo_attribute_bonuses(
    cc: CampaignChoices,
    *,
    stage_num: int | None = None,
) -> tuple[int, int, int]:
    """Return ``(str_bonus, dex_bonus, int_bonus)`` from Act 4 Halls of the Dead tattoos.

    When ``stage_num`` is provided and ``< 4``, returns ``(0, 0, 0)`` because Act 4 tattoos unlock in Act 4.
    """
    if stage_num is not None and stage_num < 4:
        return (0, 0, 0)
    return (
        5 if cc.tattoo_ngamahu == "str" else 0,
        5 if cc.tattoo_tawhoa == "dex" else 0,
        5 if cc.tattoo_tasalio == "int" else 0,
    )


def format_campaign_choices_pob2_inputs(
    cc: CampaignChoices,
    *,
    tattoo_order: tuple[str, str, str] = ("ngamahu", "tasalio", "tawhoa"),
) -> list[tuple[str, str]]:
    """Map all 7 selectable PoE2 1.0 campaign rewards to exact Priority-1 PoB2 ``Data/QuestRewards.lua`` `<Input>` pairs.

    PoB2 (`ConfigOptions.lua:75-105`, `Data/QuestRewards.lua`) already enables fixed campaign rewards by default
    (Beira +10% Cold, Garukhan +10% Light, Blackjaw +10% Fire, Candlemass +20 Life, Silent Hall +5% Mana,
    Molten Shrine +5% Life, +100 Spirit). Emitting all 7 selectable campaign choices via native PoB2
    `<Input name="quest..." string="..." />` applies every choice exactly once with zero double-counting.
    """
    medallion_str = (
        "30% increased Charm Effect Duration\n\t+1 Charm Slot"
        if cc.clan_relic == "sun"
        else "30% increased Charm Charges Gained\n\t+1 Charm Slot"
    )
    venom_str = {
        "stone": "25% increased Stun Threshold",
        "veil": "30% increased Elemental Ailment Threshold",
        "clarity": "25% increased Mana Regeneration Rate",
    }[cc.venom_draught]
    tribal_med_str = (
        "+15% of Armour also applies to Elemental Damage\n"
        "\tGain Deflection Rating equal to 12% of Evasion Rating\n"
        "\t12% faster start of Energy Shield Recharge"
        if cc.karui_lesson == "rakiata"
        else "30% increased Global Armour, Evasion and Energy Shield"
    )
    tattoo_entries: dict[str, tuple[str, str]] = {
        "ngamahu": (
            "questAct 4Halls Of The DeadNgamahu's Test",
            "+5 to Strength" if cc.tattoo_ngamahu == "str" else "+5% to Fire Resistance",
        ),
        "tasalio": (
            "questAct 4Halls Of The DeadTasalio's Test",
            "+5 to Intelligence" if cc.tattoo_tasalio == "int" else "+5% to Cold Resistance",
        ),
        "tawhoa": (
            "questAct 4Halls Of The DeadTawhoa's Test",
            "+5 to Dexterity" if cc.tattoo_tawhoa == "dex" else "+5% to Lightning Resistance",
        ),
    }
    goddess_str = (
        "30% increased Life Recovery from Flasks"
        if cc.goddess_of_justice == "life_flask"
        else "30% increased Mana Recovery from Flasks"
    )
    out: list[tuple[str, str]] = [
        ("questAct 2Valley of the TitansMedallion", medallion_str),
        ("questAct 3Venom CryptsVenom Draught", venom_str),
        ("questAct 4Eye of HinekoraTribal Medicine", tribal_med_str),
    ]
    for tk in tattoo_order:
        out.append(tattoo_entries[tk])
    out.append(("questAct 4Abandoned PrisonGoddess of Justice", goddess_str))
    return out


# Exact PoB2 v0.27+/0.28.1 `isQuestReward=true` tree node IDs matching `Data/QuestRewards.lua`.
# Keeps `Uhtred's/Vorana's/Medved's Boon` out so parity with core PoE2 campaign rewards stays exact.
_POB2_FIXED_QUEST_NODES_BY_ACT: dict[int, tuple[str, ...]] = {
    1: ("14354", "17386", "34570"),  # Gemrot Skull (+30 Spirit), Candlemass (+20 Life), Winter Wolf (+10% Cold)
    2: ("49308",),  # Sisters of Garukhan (+10% Light)
    3: ("46213", "49123"),  # Gembloom Skull (+30 Spirit), The Flame Core (+10% Fire)
    4: ("9654",),  # Eye of Hinekora (+5% Mana)
    5: ("48343", "55625"),  # Mysterious Vial (+5% Life), Gemcrust Skull (+40 Spirit)
}


def pob2_quest_reward_nodes_and_overrides(
    act_num: int | None,
    cc: CampaignChoices,
) -> tuple[list[str], dict[str, int]]:
    """Return ``(quest_node_ids, variant_overrides)`` for PoB2 v0.27+/0.28.1 XML `<Spec>`."""
    act = 6 if act_num is None else max(1, int(act_num))
    q_nodes: list[str] = []
    q_vars: dict[str, int] = {}
    for a in range(1, min(act, 6) + 1):
        q_nodes.extend(_POB2_FIXED_QUEST_NODES_BY_ACT.get(a, ()))
    if act >= 2:
        q_nodes.append("22820")  # Clan Relics
        q_vars["22820"] = 53229 if cc.clan_relic == "sun" else 59392
    if act >= 3:
        q_nodes.append("52660")  # Venom Draught
        q_vars["52660"] = {"stone": 51539, "veil": 1322, "clarity": 23584}[cc.venom_draught]
    if act >= 4:
        q_nodes.extend(("7855", "30762", "61559", "61963", "64768"))
        q_vars["7855"] = 28411 if cc.tattoo_ngamahu == "str" else 47471
        q_vars["30762"] = 27836 if cc.tattoo_tawhoa == "dex" else 24890
        q_vars["61559"] = 29191 if cc.tattoo_tasalio == "int" else 37405
        q_vars["61963"] = 28333 if cc.karui_lesson == "rakiata" else 53541
        q_vars["64768"] = 37114 if cc.goddess_of_justice == "life_flask" else 57480
    return q_nodes, q_vars


def restore_pob2_quest_multiline_entities(xml_text: str) -> str:
    """Restore literal newline/tab characters inside multiline PoB2 quest `<Input>` attributes.

    PoB2's `runtime/lua/xml.lua:9-15` strips numeric XML entities (`&#10;`, `&#09;`, `&#9;`) to empty
    strings when decoding attributes, breaking multiline `Data/QuestRewards.lua` option matching
    (e.g., Act 2 Medallion and Act 4 Tribal Medicine / Rakiata's Lesson). Applying this narrowly after
    final `ET.tostring` emits the exact literal `\\n\\t` strings expected by `ctrl.list`.
    """

    def _repl(match: re.Match[str]) -> str:
        val = (
            match.group(2)
            .replace("&#10;", "\n")
            .replace("&#x0A;", "\n")
            .replace("&#x0a;", "\n")
            .replace("&#09;", "\t")
            .replace("&#9;", "\t")
            .replace("&#x09;", "\t")
        )
        return f"{match.group(1)}{val}{match.group(3)}"

    return _QUEST_INPUT_ATTR_RE.sub(_repl, xml_text)


def inject_pob2_campaign_config_xml(
    pob_xml: str,
    cc: CampaignChoices,
    *,
    tattoo_order: tuple[str, str, str] = ("ngamahu", "tasalio", "tawhoa"),
    overwrite_existing: bool = False,
    indent_space: str | None = None,
) -> str:
    """Inject all 7 native PoB2 quest `<Input>` elements into `./Config/ConfigSet` and restore multiline entities."""
    quest_inputs = format_campaign_choices_pob2_inputs(cc, tattoo_order=tattoo_order)
    root = ET.fromstring(pob_xml)
    cfg_set = root.find("./Config/ConfigSet")
    if cfg_set is not None:
        existing_inputs = {el.attrib.get("name"): el for el in cfg_set.findall("Input")}
        for q_name, q_val in quest_inputs:
            if q_name in existing_inputs:
                if overwrite_existing:
                    existing_inputs[q_name].attrib["string"] = q_val
            else:
                ET.SubElement(cfg_set, "Input", name=q_name, string=q_val)
    if indent_space is not None:
        ET.indent(root, space=indent_space)
    return restore_pob2_quest_multiline_entities(ET.tostring(root, encoding="unicode"))


def format_campaign_quest_guide_line(
    stage: int,
    cc: CampaignChoices,
    *,
    locale: Literal["en", "zh-TW"] = "en",
) -> str | None:
    """Format verbatim Act 2–4 quest bonus text for `.build` top-left guides (`en` or `zh-TW`)."""
    if locale == "zh-TW":
        if stage == 2:
            return (
                "+1 護符欄位、增加 30% 護符充能獲取"
                if cc.clan_relic == "kabala"
                else "+1 護符欄位、增加 30% 護符效果持續時間"
            )
        if stage == 3:
            return {
                "stone": "增加 25% 暈眩門檻",
                "veil": "增加 30% 元素異常狀態門檻",
                "clarity": "增加 25% 魔力回復率",
            }[cc.venom_draught]
        if stage == 4:
            karui_b_zh = (
                "增加 30% 全域護甲、閃避和能量護盾"
                if cc.karui_lesson == "kaom"
                else "+15% 護甲套用至元素傷、12% 閃避偏斜、護盾充能加快 12%"
            )
            res_tats_zh: list[str] = []
            attr_tats_zh: list[str] = []
            if cc.tattoo_ngamahu == "fire_res":
                res_tats_zh.append("火焰")
            else:
                attr_tats_zh.append("+5 力量")
            if cc.tattoo_tasalio == "cold_res":
                res_tats_zh.append("冰冷")
            else:
                attr_tats_zh.append("+5 智慧")
            if cc.tattoo_tawhoa == "light_res":
                res_tats_zh.append("閃電")
            else:
                attr_tats_zh.append("+5 敏捷")
            tat_parts_zh: list[str] = []
            if res_tats_zh:
                tat_parts_zh.append(f"+5% {'、'.join(res_tats_zh)}抗性")
            tat_parts_zh.extend(attr_tats_zh)
            god_zh = "增加 30% 藥劑的生命恢復" if cc.goddess_of_justice == "life_flask" else "增加 30% 藥劑的魔力恢復"
            return f"{karui_b_zh}｜{'、'.join(tat_parts_zh)}｜{god_zh}"
        return None

    # Default: English (`en`)
    if stage == 2:
        return (
            "+1 Charm Slot, 30% increased Charm Effect Duration"
            if cc.clan_relic == "sun"
            else "+1 Charm Slot, 30% increased Charm Charges gained"
        )
    if stage == 3:
        return {
            "stone": "25% increased Stun Threshold",
            "veil": "30% increased Elemental Ailment Threshold",
            "clarity": "25% increased Mana Regeneration Rate",
        }[cc.venom_draught]
    if stage == 4:
        karui_bonus = (
            "15% Armour to Ele, 12% EV Deflection, 12% faster ES Recharge"
            if cc.karui_lesson == "rakiata"
            else "30% increased Armour, Evasion and Energy Shield"
        )
        res_tats: list[str] = []
        attr_tats: list[str] = []
        if cc.tattoo_ngamahu == "fire_res":
            res_tats.append("Fire")
        else:
            attr_tats.append("+5 Strength")
        if cc.tattoo_tasalio == "cold_res":
            res_tats.append("Cold")
        else:
            attr_tats.append("+5 Intelligence")
        if cc.tattoo_tawhoa == "light_res":
            res_tats.append("Lightning")
        else:
            attr_tats.append("+5 Dexterity")
        tat_parts: list[str] = []
        if res_tats:
            if len(res_tats) == 3:
                tat_parts.append("+5% Fire, Cold & Lightning Resistance")
            elif len(res_tats) == 2:
                tat_parts.append(f"+5% {res_tats[0]} & {res_tats[1]} Resistance")
            else:
                tat_parts.append(f"+5% {res_tats[0]} Resistance")
        tat_parts.extend(attr_tats)
        goddess_bonus = (
            "30% increased Life Recovery from Flasks"
            if cc.goddess_of_justice == "life_flask"
            else "30% increased Mana Recovery from Flasks"
        )
        return f"{karui_bonus} | {', '.join(tat_parts)} | {goddess_bonus}"
    return None


def iter_campaign_choice_candidates(
    *,
    karui_lessons: Sequence[str] = KARUI_LESSON_OPTIONS,
    tattoo_ngamahu: Sequence[str] = TATTOO_NGAMAHU_OPTIONS,
    tattoo_tasalio: Sequence[str] = TATTOO_TASALIO_OPTIONS,
    tattoo_tawhoa: Sequence[str] = TATTOO_TAWHOA_OPTIONS,
    venom_draughts: Sequence[str] = VENOM_DRAUGHT_OPTIONS,
    goddess_choices: Sequence[str] = GODDESS_OF_JUSTICE_OPTIONS,
    clan_relics: Sequence[str] = CLAN_RELIC_OPTIONS,
) -> list[CampaignChoices]:
    """Enumerate valid ``CampaignChoices`` combinations in deterministic cartesian order."""
    out: list[CampaignChoices] = []
    for kl in karui_lessons:
        for t_ng in tattoo_ngamahu:
            for t_ta in tattoo_tasalio:
                for t_tw in tattoo_tawhoa:
                    for vd in venom_draughts:
                        for gj in goddess_choices:
                            for cr in clan_relics:
                                out.append(
                                    CampaignChoices(
                                        clan_relic=cr,  # type: ignore[arg-type]
                                        venom_draught=vd,  # type: ignore[arg-type]
                                        karui_lesson=kl,  # type: ignore[arg-type]
                                        tattoo_ngamahu=t_ng,  # type: ignore[arg-type]
                                        tattoo_tasalio=t_ta,  # type: ignore[arg-type]
                                        tattoo_tawhoa=t_tw,  # type: ignore[arg-type]
                                        goddess_of_justice=gj,  # type: ignore[arg-type]
                                    )
                                )
    return out


def optimize_campaign_choices(
    candidates: Sequence[CampaignChoices],
    evaluate_fn: Callable[[CampaignChoices], Any],
    *,
    initial_best: CampaignChoices | None = None,
    return_all: bool = False,
) -> tuple[CampaignChoices, Any] | tuple[CampaignChoices, Any, list[tuple[Any, CampaignChoices]]]:
    """Deterministically evaluate ``candidates`` via ``evaluate_fn`` and pick the highest-ranked choice.

    ``evaluate_fn(cc)`` must return a comparable rank key (e.g. a tuple ``(n_ok, score, tiebreak)``)
    or a tuple ``(rank_key, payload)`` if the caller unpacks it externally (any comparable object works
    because Python compares tuples lexicographically; to pass non-comparable payloads alongside a rank key,
    compare on ``key_fn`` or attach payload in closure). Uses strict ``>`` so earlier candidates win exact ties.
    """
    if not candidates:
        if initial_best is not None:
            rk0 = evaluate_fn(initial_best)
            return (initial_best, rk0, [(rk0, initial_best)]) if return_all else (initial_best, rk0)
        fallback = CampaignChoices()
        return (fallback, None, []) if return_all else (fallback, None)

    scored: list[tuple[Any, CampaignChoices]] = []
    if initial_best is not None:
        best_cc = initial_best
        best_key: Any = evaluate_fn(initial_best)
        scored.append((best_key, initial_best))
    else:
        best_cc = candidates[0]
        best_key = None
    for cc in candidates:
        if initial_best is not None and cc == initial_best:
            continue
        rk = evaluate_fn(cc)
        scored.append((rk, cc))
        if best_key is None or rk > best_key:
            best_key = rk
            best_cc = cc
    if return_all:
        return best_cc, best_key, scored
    return best_cc, best_key


def resolve_campaign_rewards(choices: CampaignChoices | None = None) -> mech.CampaignRewards:
    """Convenience pass-through to ``core.mechanics.resolve_campaign_rewards``."""
    return mech.resolve_campaign_rewards(choices)
