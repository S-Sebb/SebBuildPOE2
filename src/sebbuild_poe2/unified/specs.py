"""Declarative build and stage specifications for the unified PoE2 1.0+ engine.

Every build (Monk Dagger, Master at Arms Two-Handed Sword, or any future class/weapon) shares the
EXACT SAME simulator, catalog, and validation rules; only these declarative constraints vary:
``(class_name, tree_root, allowed_ascendancies, allowed_weapon_classes, export_locale, output_paths)``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from sebbuild_poe2.core import ehp_gate as _ehp
from sebbuild_poe2.core import fun_comfort as _fc
from sebbuild_poe2.core import mechanics as mech
from sebbuild_poe2.core import passive_stat_bridge as psb
from sebbuild_poe2.core import paths as _P
from sebbuild_poe2.core import roll_policy as rp

StageTier = Literal["campaign", "early", "mid", "late", "chase"]
ExportLocale = Literal["en", "zh_TW"]

__all__ = [
    "BUILD_SPECS",
    "DEFAULT_STAGES",
    "MAA_SWORD_SPEC",
    "MONK_DAGGER_SPEC",
    "BuildSpec",
    "ExportLocale",
    "StageSpec",
    "StageTier",
    "get_build_spec",
    "make_custom_build_spec",
    "make_default_stages",
]


@dataclass(frozen=True)
class StageSpec:
    """Immutable specification of one progression stage (Acts 1–6 or Early/Mid/Late/Chase)."""

    stage_num: int
    name: str
    tier: StageTier
    char_lv: int
    passive_budget: int
    asc_pts: int
    ilvl_cap: int
    max_support_tier: int
    allow_lineage: bool
    max_links: int
    budget_cap_div: float | None
    require_ele_res_cap: bool
    min_pob_ehp: float
    max_respec_from_prev: int | None
    # Appended optional policy targets (defaults preserve positional construction compatibility).
    target_pob_ehp: float | None = None
    min_fun_criteria: int = 0
    require_full_runes: bool = False
    min_item_rarity: float = 0.0
    allowed_clear_skills: tuple[str, ...] = ()
    banned_clear_skills: tuple[str, ...] = ()
    allowed_boss_skills: tuple[str, ...] = ()
    banned_boss_skills: tuple[str, ...] = ()

    @property
    def is_campaign(self) -> bool:
        return self.tier == "campaign"

    @property
    def act_num(self) -> int | None:
        return self.stage_num if 1 <= self.stage_num <= 6 else None


def make_default_stages(*, early_asc_pts: int = 8) -> tuple[StageSpec, ...]:
    """Construct the canonical 10-stage PoE2 1.0 progression ladder shared by all builds.

    Campaign ilvl caps come directly from ``core.roll_policy.CAMPAIGN_ACT_MAX_AREA_LEVEL``.
    Endgame passive budgets come directly from ``core.mechanics.stage_passive_budget``.
    """
    camp_rows: tuple[tuple[int, int, int, int, int, int], ...] = (
        # (act, char_lv, passive_budget, asc_pts, max_sup_tier, max_links)
        (1, 16, 19, 0, 1, 3),
        (2, 28, 36, 2, 2, 3),
        (3, 44, 56, 4, 3, 4),
        (4, 54, 70, 4, 4, 4),
        (5, 60, 80, 4, 5, 4),
        (6, 65, 89, 6, 5, 5),
    )
    end_rows: tuple[tuple[int, str, StageTier, int, int, bool, int, float | None, bool, float], ...] = (
        # (num, name, tier, asc_pts, ilvl_cap, lineage, max_links, budget_div, ele_cap, min_ehp)
        (7, "Early", "early", int(early_asc_pts), 75, False, 5, 5.0, False, 0.0),
        (8, "Mid", "mid", 8, 82, True, 5, 10.0, False, 0.0),
        (9, "Late", "late", 8, 82, True, 6, 40.0, True, 12000.0),
        (10, "Chase", "chase", 8, 82, True, 6, None, True, 15000.0),
    )
    names = [f"Act {act}" for act, *_ in camp_rows] + [row[1] for row in end_rows]

    def _respec_for(idx: int) -> int | None:
        if idx == 0:
            return None
        return mech.STAGE_RESPEC_LIMITS[mech.stage_transition_name(names[idx - 1], names[idx])]

    def _fun_criteria(tier: StageTier) -> int:
        return _fc.MIN_FUN_CRITERIA_MET if tier in ("late", "chase") else 0

    stages: list[StageSpec] = [
        StageSpec(
            stage_num=act,
            name=f"Act {act}",
            tier="campaign",
            char_lv=lv,
            passive_budget=pbud,
            asc_pts=apts,
            ilvl_cap=rp.CAMPAIGN_ACT_MAX_AREA_LEVEL[act],
            max_support_tier=stier,
            allow_lineage=False,
            max_links=mlinks,
            budget_cap_div=None,
            require_ele_res_cap=False,
            min_pob_ehp=0.0,
            max_respec_from_prev=_respec_for(act - 1),
            target_pob_ehp=None,
            min_fun_criteria=_fun_criteria("campaign"),
            require_full_runes=(act >= 2),
        )
        for act, lv, pbud, apts, stier, mlinks in camp_rows
    ]
    target_ehp_by_tier: dict[str, float] = {
        **_ehp.DEF_EHP_TARGETS,
        "late": 20000.0,
        "chase": 24000.0,
    }
    stages.extend(
        StageSpec(
            stage_num=num,
            name=name,
            tier=tier,
            char_lv=mech.TIER_LEVELS[name],
            passive_budget=mech.stage_passive_budget(name),
            asc_pts=apts,
            ilvl_cap=icap,
            max_support_tier=5,
            allow_lineage=lin,
            max_links=mlinks,
            budget_cap_div=bdiv,
            require_ele_res_cap=ele_cap,
            min_pob_ehp=min_ehp,
            max_respec_from_prev=_respec_for(num - 1),
            target_pob_ehp=float(target_ehp_by_tier[tier]),
            min_fun_criteria=_fun_criteria(tier),
            require_full_runes=True,
            min_item_rarity=(30.0 if tier == "late" else (100.0 if tier == "chase" else 0.0)),
        )
        for num, name, tier, apts, icap, lin, mlinks, bdiv, ele_cap, min_ehp in end_rows
    )
    return tuple(stages)


DEFAULT_STAGES: tuple[StageSpec, ...] = make_default_stages()


@dataclass(frozen=True)
class BuildSpec:
    """Declarative constraints defining a build family for the unified PoE2 1.0+ engine."""

    build_id: str
    display_name: str
    class_name: str
    tree_root: str
    allowed_ascendancies: tuple[str, ...]
    allowed_weapon_classes: tuple[str, ...]
    dual_wield_allowed: bool
    default_armour_archetypes: tuple[str, ...]
    locale: ExportLocale
    results_path: Path
    build_dir: Path
    stages: tuple[StageSpec, ...] = DEFAULT_STAGES

    def stage(self, key: int | str) -> StageSpec:
        """Look up a ``StageSpec`` by stage number (1..10) or case-insensitive name/tier."""
        if isinstance(key, int):
            for st in self.stages:
                if st.stage_num == key:
                    return st
            raise KeyError(f"Unknown stage_num={key} for build {self.build_id!r}")
        norm = str(key).strip().lower()
        for st in self.stages:
            if st.name.lower() == norm or st.tier.lower() == norm:
                return st
        raise KeyError(f"Unknown stage {key!r} for build {self.build_id!r}")


_MONK_DAGGER_STAGES: tuple[StageSpec, ...] = tuple(
    replace(st, banned_clear_skills=("Shadow Assault",)) for st in DEFAULT_STAGES
)

_MAA_SWORD_STAGES: tuple[StageSpec, ...] = tuple(
    replace(st, allowed_clear_skills=("Cyclone",))
    if 2 <= st.stage_num <= 8
    else (
        replace(
            st,
            allowed_clear_skills=("Eviscerate", "Infernal Step"),
            allowed_boss_skills=("Worldcutter",),
        )
        if st.stage_num in (9, 10)
        else st
    )
    for st in DEFAULT_STAGES
)

MONK_DAGGER_SPEC: BuildSpec = BuildSpec(
    build_id="monk_dagger",
    display_name="Monk Dagger",
    class_name="Monk",
    tree_root=psb.CLASS_START_NODE["Monk"],
    allowed_ascendancies=("Monk1", "Monk2", "Monk3"),
    allowed_weapon_classes=("Daggers",),
    dual_wield_allowed=True,
    default_armour_archetypes=("ev_es", "ev", "es"),
    locale="en",
    results_path=_P.RESULTS_DIR / "unified_monk_dagger_results.json",
    build_dir=_P.BUILDS_DIR / "unified_monk_dagger_en",
    stages=_MONK_DAGGER_STAGES,
)

MAA_SWORD_SPEC: BuildSpec = BuildSpec(
    build_id="maa_sword",
    display_name="Master at Arms Sword",
    class_name="Duelist",
    tree_root=psb.CLASS_START_NODE["Duelist"],
    allowed_ascendancies=("Duelist1", "Duelist2"),
    allowed_weapon_classes=("Two Hand Swords", "One Hand Swords"),
    dual_wield_allowed=True,
    default_armour_archetypes=("ar", "ar_ev", "ar_es"),
    locale="zh_TW",
    results_path=_P.RESULTS_DIR / "unified_maa_sword_results.json",
    build_dir=_P.BUILDS_DIR / "unified_maa_sword_zh_tw",
    stages=_MAA_SWORD_STAGES,
)

BUILD_SPECS: dict[str, BuildSpec] = {
    MONK_DAGGER_SPEC.build_id: MONK_DAGGER_SPEC,
    MAA_SWORD_SPEC.build_id: MAA_SWORD_SPEC,
}


def get_build_spec(build_id: str) -> BuildSpec:
    """Return a registered canonical ``BuildSpec`` by ``build_id``."""
    key = str(build_id).strip().lower()
    if key not in BUILD_SPECS:
        raise KeyError(f"Unknown build_id {build_id!r}; registered: {sorted(BUILD_SPECS)}")
    return BUILD_SPECS[key]


def make_custom_build_spec(
    *,
    build_id: str,
    display_name: str,
    class_name: str,
    allowed_ascendancies: Sequence[str],
    allowed_weapon_classes: Sequence[str],
    dual_wield_allowed: bool = True,
    default_armour_archetypes: Sequence[str] = ("ar", "ev", "es"),
    locale: ExportLocale = "en",
    results_path: Path | None = None,
    build_dir: Path | None = None,
    tree_root: str | None = None,
    stages: tuple[StageSpec, ...] = DEFAULT_STAGES,
) -> BuildSpec:
    """Create a declarative ``BuildSpec`` for any PoE2 1.0+ class and weapon family."""
    root = str(tree_root) if tree_root is not None else psb.CLASS_START_NODE[class_name]
    slug = str(build_id).strip().lower().replace(" ", "_")
    return BuildSpec(
        build_id=slug,
        display_name=display_name,
        class_name=class_name,
        tree_root=root,
        allowed_ascendancies=tuple(allowed_ascendancies),
        allowed_weapon_classes=tuple(allowed_weapon_classes),
        dual_wield_allowed=bool(dual_wield_allowed),
        default_armour_archetypes=tuple(default_armour_archetypes),
        locale=locale,
        results_path=results_path or (_P.RESULTS_DIR / f"{slug}_results.json"),
        build_dir=build_dir or (_P.BUILDS_DIR / f"{slug}_{locale.lower()}"),
        stages=stages,
    )
