"""Resumable, cached, broad-coverage search engine for Master at Arms Sword (all 10 stages)."""

from __future__ import annotations

import copy
import itertools
import logging
import math
import multiprocessing as mp
import random
import re
import statistics
import time
from collections import deque
from collections.abc import Mapping
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from sebbuild_poe2.core import progression as prog
from sebbuild_poe2.core import stage_export
from sebbuild_poe2.core import tree_audit as ta
from sebbuild_poe2.core import tree_opt_helpers as toh
from sebbuild_poe2.maa_sword import builder as maa_b
from sebbuild_poe2.maa_sword import campaign_opt as maa_co
from sebbuild_poe2.maa_sword import optimizer as maa_opt
from sebbuild_poe2.maa_sword import passive_search as maa_ps
from sebbuild_poe2.search.cache import EvalCache, canonical_signature
from sebbuild_poe2.search.coverage import CoverageTracker
from sebbuild_poe2.search.generators import (
    crossover_trees,
    generate_fresh_trees,
    large_neighborhood_moves,
    ranked_branch_exchanges,
    select_diverse_starts,
)
from sebbuild_poe2.search.metrics import (
    MAA_CAMP_BUDGETS,
    MAA_END_BUDGETS,
    TIERS,
    load_checkpoint,
    load_maa_baselines,
    save_checkpoint,
    sword_dmg_equiv_ratio,
)

_ATTR_SHORT_RE = re.compile(r"attr shortfall\s+(\d+)/(\d+)/(\d+)\s+vs\s+(\d+)/(\d+)/(\d+)")
_EXPECTED_LEGALITY_ASSERT_SUBSTRS: tuple[str, ...] = (
    "uncapped res",
    "blood price raw chaos",
    "spell-only notable",
    "disconnected asc",
    "expected 8 paid asc",
    "budget",
    "point",
)
_LIFE_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+maximum\s+Life", re.IGNORECASE)
_LIFE_FLAT_RE = re.compile(r"\+(\d+)\s+to\s+maximum\s+Life", re.IGNORECASE)
_STR_FLAT_RE = re.compile(
    r"\+(\d+)\s+to\s+(?:\[Strength(?:\|Strength)?\]|Strength|all\s+Attributes|\[Attributes\|all\s+Attributes\])",
    re.IGNORECASE,
)
_STR_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)%\s+increased\s+(?:\[Strength(?:\|Strength)?\]|Strength)", re.IGNORECASE)
_LOG = logging.getLogger(__name__)
_EVAL_ERRS = (ValueError, RuntimeError, ZeroDivisionError)
_CTX: dict[str, Any] = {}


def _build_features(tg: Any, root: str, is_endgame: bool) -> tuple[dict[str, set[str]], dict[str, list[float]]]:
    D = tg.eff_nodes
    prof, parsed = maa_opt._maa_tree_parsed(is_endgame)
    good = {
        i
        for i, d in D.items()
        if (d.get("stats") or maa_opt._is_attr_node(i, D) or d.get("isJewelSocket"))
        and not d.get("ascendancyName")
        and not d.get("isMastery")
    } | {root}
    adj = {i: set(tg.adj.get(i, ())) & good for i in good}
    feats: dict[str, list[float]] = {}
    for i in good:
        if i == root:
            feats[i] = [0.0] * 6
            continue
        if maa_opt._is_attr_node(i, D):
            # Each flex travel node yields +5 STR = +10 base life in PoE2 1.0 when allocated to Strength
            feats[i] = [0.0, 0.0, 0.0, 22.0, 0.0, 14.0]
            continue
        p = parsed.get(i)
        if p is None:
            feats[i] = [0.0] * 6
            continue
        bd = ta.score_node_boss_clear(p, prof)
        off = getattr(p, "offence", None)
        df = getattr(p, "defence", None)
        boss_f = float(bd.boss_score)
        clr_f = float(bd.clear_score)
        life_f = float(bd.defence_score)
        # Parse raw PoE2 1.0 stat lines directly for % max Life, flat Life, and Strength (which gives +2 life/STR)
        stat_txt = " | ".join(str(x) for x in (D.get(i, {}).get("stats") or ()))
        for m in _LIFE_PCT_RE.finditer(stat_txt):
            life_f += float(m.group(1)) * 28.0
        for m in _LIFE_FLAT_RE.finditer(stat_txt):
            life_f += float(m.group(1)) * 0.9
        for m in _STR_FLAT_RE.finditer(stat_txt):
            life_f += float(m.group(1)) * 2.2
        for m in _STR_PCT_RE.finditer(stat_txt):
            life_f += float(m.group(1)) * 12.0
        es_ev_f = 0.0
        crit_as_f = 0.0
        mana_f = 0.0
        if off is not None:
            crit_as_f = (
                0.5 * float(getattr(off, "crit_chance", 0.0))
                + 0.7 * float(getattr(off, "crit_bonus", 0.0))
                + 1.8 * float(getattr(off, "attack_speed", 0.0))
            )
            clr_f += 0.6 * float(getattr(off, "aoe", 0.0))
        if df is not None:
            es_ev_f = 0.5 * float(getattr(df, "energy_shield", 0.0)) + 0.4 * float(getattr(df, "evasion", 0.0))
            life_f += (
                0.8 * float(getattr(df, "life", 0.0))
                + 0.08 * float(getattr(df, "flat_life", 0.0))
                + 0.35 * float(getattr(df, "armour", 0.0))
            )
            mana_f = 0.3 * float(getattr(df, "mana", 0.0)) + 0.4 * float(getattr(df, "mana_regen", 0.0))
        feats[i] = [boss_f, clr_f, es_ev_f, life_f, crit_as_f, mana_f]
    return adj, feats


def _init_context(cache_path: Path | None = None) -> dict[str, Any]:
    if _CTX and (cache_path is None or _CTX.get("cache_path") == str(cache_path)):
        return _CTX
    root = str(maa_b.DUELIST_ROOT)
    tg = maa_b.TreeGraph("Duelist", ascendancy_id="Duelist1", asc_nodes=maa_b.ASC_STAGES[8], roots=[root])
    D = tg.eff_nodes
    adj_end, feats_end = _build_features(tg, root, True)
    adj_camp, feats_camp = _build_features(tg, root, False)
    attr_nodes = {n for n in adj_end if maa_opt._is_attr_node(n, D)}
    jewel_nodes = {n for n in adj_end if D.get(n, {}).get("isJewelSocket")}
    targets = {
        n for n in adj_end if n != root and (D[n].get("isNotable") or D[n].get("isKeystone") or n in jewel_nodes)
    }
    hop: dict[str, int] = {root: 0}
    q: deque[str] = deque([root])
    while q:
        u = q.popleft()
        for nb in adj_end.get(u, ()):
            if nb not in hop:
                hop[nb] = hop[u] + 1
                q.append(nb)

    shared_w_end = dict(maa_ps._node_weights_for_mode(adj_end, D, mode="shared", has_bm=True))
    ws1_w_end = dict(maa_ps._node_weights_for_mode(adj_end, D, mode="ws1", has_bm=True))
    ws2_w_end = dict(maa_ps._node_weights_for_mode(adj_end, D, mode="ws2", has_bm=True))
    shared_w_camp = dict(maa_ps._node_weights_for_mode(adj_camp, D, mode="shared", has_bm=False))
    for wdict in (shared_w_end, shared_w_camp):
        for n in list(wdict):
            if D.get(n, {}).get("isKeystone"):
                wdict[n] = -5.0
            elif n in jewel_nodes:
                wdict[n] = 45.0
    # Defensive life/armour/str weight vector for climbing to MAA_SURVIVABILITY_FLOORS when unqualified
    def_w_end = {
        n: (0.0 if D.get(n, {}).get("isKeystone") else feats_end[n][3] * 4.0 + feats_end[n][5] * 0.4)
        + (50.0 if n in jewel_nodes else 0.0)
        for n in adj_end
        if n != root
    }
    steiner_cands_end = sorted(
        [n for n in targets if n in adj_end and hop.get(n, 999) <= 26],
        key=lambda n: -(shared_w_end.get(n, 0.0) + 0.6 * def_w_end.get(n, 0.0)),
    )[:180]
    steiner_cands_camp = sorted(
        [n for n in targets if n in adj_camp and hop.get(n, 999) <= 24],
        key=lambda n: -(shared_w_camp.get(n, 0.0) + 0.4 * feats_camp[n][3]),
    )[:160]

    pack, base = load_maa_baselines()
    _CTX.clear()
    _CTX.update(
        root=root,
        tg=tg,
        eff_nodes=D,
        raw_nodes=maa_b.RAW_NODES,
        adj_end=adj_end,
        feats_end=feats_end,
        adj_camp=adj_camp,
        feats_camp=feats_camp,
        attr_nodes=attr_nodes,
        jewel_nodes=jewel_nodes,
        targets=targets,
        hop=hop,
        shared_w_end=shared_w_end,
        def_w_end=def_w_end,
        steiner_cands_end=steiner_cands_end,
        steiner_cands_camp=steiner_cands_camp,
        ws1_w_end=ws1_w_end,
        ws2_w_end=ws2_w_end,
        shared_w_camp=shared_w_camp,
        node_names={n: str(D[n].get("name", n)) for n in adj_end},
        pack=pack,
        base=base,
        lesson=pack["early"]["karui_lesson"],
        cache_path=str(cache_path) if cache_path is not None else "",
    )
    return _CTX


def _reachable_sets(budget: int, ctx: dict[str, Any]) -> tuple[list[str], list[str]]:
    hop = ctx["hop"]
    D = ctx["eff_nodes"]
    nots = [n for n, d in hop.items() if 0 < d <= budget and D[n].get("isNotable")]
    kss = [n for n, d in hop.items() if 0 < d <= budget and D[n].get("isKeystone")]
    return nots, kss


def _normalize_squire_skills(row: Mapping[str, Any]) -> list[str]:
    """Return sorted effective Summon Squire skills matching replay defaults (empty without Knight `52006`)."""
    asc_nodes = row.get("asc_nodes") or ()
    asc_id = maa_opt.v4.resolve_duelist_asc_meta(asc_nodes, row)[0]
    if asc_id != "Duelist2" or "52006" not in {str(n) for n in asc_nodes}:
        return []
    if "squire_skills" in row and row["squire_skills"] is not None:
        raw = row["squire_skills"]
    else:
        ap = maa_opt._MAA_ASC_PRESETS.get(str(row.get("asc_preset") or ""))
        raw = ap.get("squire_skills") if ap else ()
    return sorted({str(s) for s in (raw or ())})


def _asc_budget(tier: str, asc_key: str) -> tuple[int, int]:
    """Return `(total_passive_budget, max_weapon_set_pts)` derived from `asc_key`'s actual ascendancy nodes."""
    preset = maa_opt._MAA_ASC_PRESETS.get(asc_key)
    if preset:
        asc_nodes = preset.get("nodes") or ()
        asc_id = str(preset.get("asc_id") or maa_opt.v4.resolve_duelist_asc_meta(asc_nodes, preset)[0])
    else:
        asc_nodes = ()
        asc_id = "Duelist1"
    extra_pts = maa_opt.v4.compute_asc_extra_passive_pts(asc_nodes, asc_id)
    tot_b = int(maa_opt.M.stage_passive_budget(tier, extra_pts))
    has_manifold = asc_id == "Duelist1" and (not preset or "50042" in {str(n) for n in asc_nodes})
    return tot_b, (30 if has_manifold else 24)


def _maa_sig(tier: str, row: Mapping[str, Any], impale_states: int) -> str:
    extra_sups = {
        str(k): list(v) if isinstance(v, (list, tuple)) else v
        for k, v in sorted(row.items())
        if str(k).endswith("_supports") and k != "searched_supports"
    }
    gs = row.get("gear_spec") or {}
    rot_f = (row.get("manual_actions") or {}).get("rotation_flags") or {}
    payload = {
        "b": "maa",
        "t": tier,
        "is": impale_states,
        "n": sorted(row["alloc_nodes"], key=int),
        "w1": sorted(row.get("weapon_set_1_nodes") or (), key=int),
        "w2": sorted(row.get("weapon_set_2_nodes") or (), key=int),
        "d": sorted(row.get("disconnected_nodes") or (), key=int),
        "tm": sorted((str(k), str(v)) for k, v in (row.get("travel_allocs") or {}).items()),
        "a": sorted(row.get("asc_nodes") or (), key=int),
        "aid": maa_opt.v4.resolve_duelist_asc_meta(row.get("asc_nodes"), row)[0],
        "ap": str(row.get("asc_preset") or ""),
        "arch": str(row.get("arch_id") or ""),
        "gb": bool(row.get("giants_blood", gs.get("giants_blood", False))),
        "wm": str(row.get("weapon_mode") or ""),
        "lav": bool(row.get("use_laviangas", gs.get("use_laviangas", False))),
        "cb": bool(row.get("use_cradle_of_blood", gs.get("use_cradle_of_blood", False))),
        "csm": str(row.get("clear_skill_mode") or "cyclone").strip().lower(),
        "ws1s": str(row.get("ws1_sword_base") or gs.get("ws1_sword_base") or ""),
        "wb": str(row.get("warband_choice") or "").strip().lower(),
        "blasp": bool(row.get("use_blasphemy", rot_f.get("use_blasphemy", False))),
        "bcurse": str(row.get("blasphemy_curse") or rot_f.get("blasphemy_curse") or ""),
        "coc": bool(
            row.get(
                "use_coc_comet", rot_f.get("use_coc_comet", False) or str(gs.get("amulet_mode", "")) == "absent_coc"
            )
        ),
        "vfl": bool(row.get("vaal_fire_leech", rot_f.get("vaal_fire_leech", False))),
        "ks": str(row.get("knight_standard") or "none"),
        "kcm": str(row.get("knight_crusade_mode") or "boss_dmg"),
        "sq": _normalize_squire_skills(row),
        "sp": str(row.get("spirit_preset") or ""),
        "kl": str(row.get("karui_lesson") or "kaom"),
        "at": bool(row.get("chase_use_atalui", False)),
        "lio": row.get("literal_items_override"),
        "cc1": bool(row.get("clear_cyclone_ws1", False)),
        "msm": str(row.get("map_stance_mode") or ""),
        "mcr": str(row.get("map_charge_route") or ""),
        "fy": str(row.get("formative_years") or ""),
        "ds": str(row.get("defensive_style") or ""),
        "an": str(row.get("anoint_name") or ""),
        "gs": gs,
        "ss": row.get("searched_supports") or {},
        "es": extra_sups,
        "hr": list(maa_opt.resolve_replay_heralds(row)),
        "jw": (row.get("jewel_summary") or {}).get("jewels") or [],
        "ma": row.get("manual_actions") or {},
    }
    return canonical_signature(payload)


def _baseline_ruby(sn: str, tier: str) -> dict | None:
    pref = ("inc_phys", "inc_armour") if tier in ("late", "chase") else ("inc_phys",)
    suf = ("inc_as", "inc_crit_dmg") if tier != "early" else ("inc_as",)
    j = toh._build_realistic_standard_rare("Ruby", sn, pref, suf, tier)
    return stage_export.serialize_jewel(j) if j is not None else None


def _dim_dict(ctx: dict[str, Any], row: Mapping[str, Any]) -> dict[str, str]:
    D = ctx["eff_nodes"]
    ns = set(row["alloc_nodes"])
    w1 = set(row.get("weapon_set_1_nodes") or ())
    w2 = set(row.get("weapon_set_2_nodes") or ())
    kss = sorted(n for n in ns if D.get(n, {}).get("isKeystone"))
    socks = sorted(n for n in (ns - w2) if n in ctx["jewel_nodes"])
    jf = sorted(str(j.get("family")) for j in ((row.get("jewel_summary") or {}).get("jewels") or ()))
    tm = row.get("travel_allocs") or {}
    tc = (
        sum(1 for v in tm.values() if v == "str"),
        sum(1 for v in tm.values() if v == "dex"),
        sum(1 for v in tm.values() if v == "int"),
    )
    gs = row.get("gear_spec") or {}
    rot_f = (row.get("manual_actions") or {}).get("rotation_flags") or {}
    map_cr = (
        row.get("map_charge_route")
        or ((row.get("manual_actions") or {}).get("mapping") or {}).get("map_charge_route")
        or rot_f.get("map_charge_route")
        or "none"
    )
    use_blasp = bool(row.get("use_blasphemy", rot_f.get("use_blasphemy", False)))
    blasp_curse = str(row.get("blasphemy_curse") or rot_f.get("blasphemy_curse") or "")
    use_coc = bool(
        row.get("use_coc_comet", rot_f.get("use_coc_comet", False) or str(gs.get("amulet_mode", "")) == "absent_coc")
    )
    use_vfl = bool(row.get("vaal_fire_leech", rot_f.get("vaal_fire_leech", False)))
    return {
        "jewel_sockets_and_choices": f"{','.join(socks)}:{','.join(jf)}",
        "attribute_travel": f"{tc[0]}/{tc[1]}/{tc[2]}",
        "weapon_set_split": f"{len(w1)}/{len(w2)}",
        "gear_bases_affixes_runes_anoints": (
            f"{gs.get('sword_base')}|ws1={gs.get('ws1_sword_base') or ''}|"
            f"am={gs.get('amulet_mode')}|bt={gs.get('boots_mode')}|"
            f"cb={int(bool(gs.get('use_cradle_of_blood')))}|"
            f"{gs.get('weapon_runes')}|{row.get('anoint_name')}"
        ),
        "support_links": str(
            sorted(
                (k, tuple(v))
                for k, v in (row.get("searched_supports") or {}).items()
                if k in ("Cyclone", "Worldcutter", "Eviscerate", "Infernal Step", "Sniper's Mark")
            )
        ),
        "main_secondary_skill": (
            f"{row.get('clear_skill_mode') or 'cyclone'}+WC|mark={map_cr}|"
            f"coc={int(use_coc)}|blasp={int(use_blasp)}:{blasp_curse}"
        ),
        "herald_grasp_clear": ",".join(row.get("heralds") or ()),
        "keystones": ",".join(kss) or "none",
        "ascendancy_paths": (
            f"{row.get('asc_preset') or ','.join(sorted(row.get('asc_nodes') or ()))}|"
            f"wb={row.get('warband_choice') or 'none'}"
        ),
        "defense_type": f"{row.get('defensive_style')}|{gs.get('sustain_mode')}|vfl={int(use_vfl)}",
    }


def _eval_and_repair(
    ctx: dict[str, Any],
    cache: EvalCache | None,
    stage_idx: int,
    tier: str,
    row: dict,
    *,
    impale_states: int = 160,
    cov: CoverageTracker | None = None,
    archetype: str = "unknown",
) -> tuple[dict, dict[str, Any] | None]:
    cur_row = row
    for _ in range(2):
        sig = _maa_sig(tier, cur_row, impale_states)
        if cache is not None:
            hit, val = cache.get(sig)
            if hit:
                if cov is not None and impale_states >= 160:
                    cov.record_cache_hit(
                        sig,
                        nodes=cur_row["alloc_nodes"],
                        archetype=archetype,
                        dimensions=_dim_dict(ctx, cur_row),
                        region_sig=f"ws={len(cur_row.get('weapon_set_1_nodes') or ())}",
                    )
                return cur_row, val
        try:
            e = maa_opt._replay_tier(tier, cur_row, impale_max_states=impale_states)[0]
        except AssertionError as exc:
            msg = str(exc)
            m = _ATTR_SHORT_RE.search(msg)
            if not m:
                msg_low = msg.lower()
                if any(sub in msg_low for sub in _EXPECTED_LEGALITY_ASSERT_SUBSTRS):
                    return cur_row, None
                raise
            cs, cd, ci, rs, rd, ri = (int(x) for x in m.groups())
            ds, dd, di = rs - cs, rd - cd, ri - ci
            tmap = dict(cur_row["travel_allocs"])
            ws2 = set(cur_row.get("weapon_set_2_nodes") or ())
            flex = sorted([n for n in tmap if n not in ws2], key=int)
            cur_s = sum(1 for n in flex if tmap[n] == "str")
            cur_d = sum(1 for n in flex if tmap[n] == "dex")
            cur_i = sum(1 for n in flex if tmap[n] == "int")
            need_s = max(0, cur_s + math.ceil(ds / 5.0))
            need_d = max(0, cur_d + math.ceil(dd / 5.0))
            need_i = max(0, cur_i + math.ceil(di / 5.0))
            if need_s + need_d + need_i > len(flex):
                return cur_row, None
            need_s += len(flex) - (need_s + need_d + need_i)
            for n, a in zip(flex, ["str"] * need_s + ["dex"] * need_d + ["int"] * need_i, strict=True):
                tmap[n] = a
            cur_row = dict(cur_row, travel_allocs=tmap)
            continue
        except (ValueError, RuntimeError):
            return cur_row, None

        sp = e.get("spirit") or {}
        attrs = e.get("attributes") or {}
        legal = bool(
            maa_opt.meets_all_tier_gates(e, tier, use_search_margin=False)
            and e["bossing"]["sustain_ok"]
            and e["clearing"]["clear_sustain_ok"]
            and all(attrs[k] >= attrs["req_" + k] for k in ("str", "dex", "int"))
            and float(sp.get("used", 0.0)) <= float(sp.get("total", 0.0))
        )
        ehp = float(e["defenses"].get("pob_total_ehp_est", 0.0))
        cl = e["clearing"]
        map_ehp = ehp * cl["clear_life"] / max(1.0, e["defenses"]["life"])
        ok = bool(legal and maa_opt.meets_pob_ehp_threshold(tier, map_ehp))
        val = {
            "ok": ok,
            "legal": legal,
            "def": 0.0
            if ok
            else float(maa_opt._tier_gate_deficit(e, tier))
            + max(0.0, (15000.0 if tier == "chase" else (12000.0 if tier == "late" else 0.0)) - map_ehp) / 1000.0,
            "score": float(maa_opt._maa_loadout_objective(e)),
            "boss": int(e["bossing"]["std_eff_dps_32m"]),
            "clear": int(cl["clear_dps"]),
            "ehp": round(ehp, 2),
            "map_ehp": round(map_ehp, 2),
        }
        if cache is not None:
            cache.put(sig, "maa", stage_idx, f"is{impale_states}", val)
        if cov is not None:
            if impale_states >= 160:
                cov.record_full_sim(
                    cur_row["alloc_nodes"],
                    archetype=archetype,
                    dimensions=_dim_dict(ctx, cur_row),
                    region_sig=f"ws={len(cur_row.get('weapon_set_1_nodes') or ())}",
                    sig=sig,
                )
            else:
                cov.prescreen_evals += 1
        return cur_row, val
    return cur_row, None


def _rkey(s: dict[str, Any] | None) -> tuple[int, float, float]:
    if s is None:
        return (0, -1e9, -1e9)
    return (int(s["ok"]), -float(s["def"]), float(s["score"]))


def _check_budget(tier: str, row: dict, *, impale_states: int = 160) -> bool:
    if tier == "chase":
        return True
    try:
        res, _, items, *_ = maa_opt._replay_tier(tier, row, impale_max_states=impale_states)
        summary = res.get("jewel_summary") or {"total_price_div": 0.0, "jewels": []}
        # Merge freshly replayed `res` over `row` so spirit gems, heralds, and clearing setup are current (never stale shipped fields)
        fresh_row = {**row, **res, "jewel_summary": summary, "attributes": res["attributes"]}
        audit = maa_opt.build_maa_whole_build_cost_ledger(
            tier,
            fresh_row,
            items,
            (row.get("gear_spec") or {}).get("special_variants", ()),
            anoint_name=str(row.get("anoint_name") or ""),
        )
        return bool(audit.get("within_known_budget_gate", False))
    except _EVAL_ERRS:
        return False


def _make_fresh_ws(ctx: dict[str, Any], shared: set[str], ws_sz: int, rng: random.Random) -> tuple[set[str], set[str]]:
    if ws_sz <= 0:
        return set(), set()

    def grow(weights: dict[str, float], forbid: set[str]) -> set[str]:
        cur: set[str] = set()
        anchor = shared | {ctx["root"]}
        while len(cur) < ws_sz:
            active = anchor | cur
            frontier = sorted(
                {
                    nb
                    for u in active
                    for nb in ctx["adj_end"].get(u, ())
                    if nb not in active and nb not in forbid and nb not in ctx["jewel_nodes"]
                },
                key=int,
            )
            if not frontier:
                break
            pick = max(
                frontier,
                key=lambda n: (
                    weights.get(n, 0.0) - (6.0 if n in ctx["attr_nodes"] else 0.0) + rng.uniform(-2.0, 2.0),
                    -int(n),
                ),
            )
            cur.add(pick)
        # Peel dead-end attribute leaves introduced in the weapon-set branch and refill with non-attr leaves
        for _ in range(ws_sz):
            hyg = maa_opt.audit_attribute_node_hygiene(shared | cur, ctx["tg"].adj, ctx["raw_nodes"], root=ctx["root"])
            if hyg.is_clean:
                break
            bad = [
                n
                for n in sorted(cur, key=int)
                if n in hyg.dead_end_attrs or n in hyg.redundant_attrs or n in hyg.zero_notable_sub_attrs
            ]
            if not bad:
                break
            removed = False
            for b in bad:
                if prog.verify_connected(shared | (cur - {b}), ctx["root"], ctx["adj_end"]):
                    cur.remove(b)
                    removed = True
                    break
            if not removed:
                break
            active = anchor | cur
            refill = sorted(
                {
                    nb
                    for u in active
                    for nb in ctx["adj_end"].get(u, ())
                    if nb not in active
                    and nb not in forbid
                    and nb not in ctx["attr_nodes"]
                    and nb not in ctx["jewel_nodes"]
                },
                key=int,
            )
            if not refill:
                break
            cur.add(max(refill, key=lambda n: (weights.get(n, 0.0), -int(n))))
        return cur

    w1 = grow(ctx["ws1_w_end"], set())
    w2 = grow(ctx["ws2_w_end"], w1)
    if len(w1) != ws_sz or len(w2) != ws_sz:
        return set(), set()
    return w1, w2


def _fresh_row(
    ctx: dict[str, Any],
    tier: str,
    shared: set[str],
    w1: set[str],
    w2: set[str],
    asc_key: str,
    *,
    rng: random.Random | None = None,
) -> dict:
    tpl = copy.deepcopy(ctx["pack"][tier])
    tpl["alloc_nodes"] = sorted(shared | w2, key=int)
    tpl["weapon_set_1_nodes"] = sorted(w1, key=int)
    tpl["weapon_set_2_nodes"] = sorted(w2, key=int)
    tpl["disconnected_nodes"] = []
    tpl["search_evidence"] = {}
    tmap = {n: "str" for n in (shared | w1 | w2) if n in ctx["attr_nodes"]}
    flex = sorted([n for n in tmap if n not in w2], key=int)
    nd = min(len(flex), max(4, len(flex) // 3))
    ni = min(len(flex) - nd, max(2, len(flex) // 6))
    for k in range(nd):
        tmap[flex[k]] = "dex"
    for k in range(nd, nd + ni):
        tmap[flex[k]] = "int"
    tpl["travel_allocs"] = tmap
    socks = sorted(shared & ctx["jewel_nodes"], key=int)
    jws = [j for sn in socks if (j := _baseline_ruby(sn, tier)) is not None]
    tpl["jewel_summary"] = {"jewels": jws, "total_price_div": 0.0, "per_jewel_prices": [0.0] * len(jws)}
    preset = maa_opt._MAA_ASC_PRESETS.get(asc_key)
    if preset:
        tpl["asc_nodes"] = list(preset["nodes"])
        tpl["asc_preset"] = asc_key
        tpl["asc_id"] = str(preset.get("asc_id", "Duelist1"))
        tpl["asc_name"] = str(preset.get("asc_name", "Master at Arms"))
        tpl["defensive_style"] = preset.get("defensive_style", tpl.get("defensive_style", "bait_and_switch"))
        if "knight_standard" in preset:
            tpl["knight_standard"] = str(preset["knight_standard"])
        if "knight_crusade_mode" in preset:
            tpl["knight_crusade_mode"] = str(preset["knight_crusade_mode"])
        if "warband_choice" in preset:
            tpl["warband_choice"] = str(preset["warband_choice"])
        tpl["squire_skills"] = list(preset.get("squire_skills") or ())
    # Match sustain_mode to Blood Magic (51749) allocation so non-BM late/chase trees stay sustainable
    gs = dict(tpl.get("gear_spec") or {})
    if rng is not None and rng.random() < 0.35:
        gs["helm_mode"] = rng.choice(("blood_price", "rare_crit", "rare_crit_lightning"))
        gs["body_mode"] = (
            rng.choice(
                ("cloak_of_flame", "rare_armour", "edyrns_tusks", "lightning_coil", "warlord_cuirass", "temporalis")
            )
            if tier == "chase"
            else rng.choice(("cloak_of_flame", "rare_armour", "edyrns_tusks", "lightning_coil"))
        )
        gs["amulet_mode"] = (
            rng.choice(
                (
                    "hinekora",
                    "rare_melee_spirit",
                    "rare_melee_spirit_attr",
                    "rare_melee_crit",
                    "beacon_of_azis",
                    "choir_of_the_storm",
                    "portent_blink",
                    "lament_hob",
                    "absent_coc",
                )
            )
            if tier == "chase"
            else (
                rng.choice(
                    (
                        "hinekora",
                        "rare_melee_spirit",
                        "rare_melee_spirit_attr",
                        "rare_melee_crit",
                        "beacon_of_azis",
                        "choir_of_the_storm",
                    )
                )
                if tier != "early"
                else rng.choice(("rare_melee_spirit", "rare_melee_crit", "hinekora"))
            )
        )
        gs["belt_mode"] = (
            rng.choice(
                (
                    "rare_heavy",
                    "ryslatha",
                    "soul_tether",
                    "headhunter",
                    "meginords_girdle",
                    "mageblood_speed_res",
                    "mageblood_crit_res",
                    "mageblood_crit_jade_res",
                )
            )
            if tier == "chase"
            else rng.choice(("rare_heavy", "rare_heavy_armour_str", "ryslatha", "soul_tether", "meginords_girdle"))
        )
        if tier in ("mid", "late", "chase"):
            gs["ring2_mode"] = rng.choice(("rare", "bereks_grip", "venopuncture", "bereks_respite"))
            gs["boots_mode"] = rng.choice(("armour", "evasion_deflect", "trampletoe", "birth_of_fury"))
            gs["gloves_mode"] = (
                rng.choice(("rare", "atziris_acuity", "masters_reach")) if tier in ("late", "chase") else "rare"
            )
        if tier in ("late", "chase"):
            gs["use_cradle_of_blood"] = rng.random() < 0.35
            tpl["use_cradle_of_blood"] = gs["use_cradle_of_blood"]
            clr_m = rng.choice(("cyclone", "cyclone", "eviscerate", "infernal_step"))
            tpl["clear_skill_mode"] = clr_m
            if clr_m == "infernal_step":
                gs["ws1_sword_base"] = "Oro's Sacrifice"
                tpl["ws1_sword_base"] = "Oro's Sacrifice"
        gs["sword_base"] = rng.choice(
            (
                "Greatsword",
                "Flamberge",
                "Holy Longsword",
                "Balanced Longsword",
                "Hungering Longsword",
                "Khanda",
                "Sable Edge",
            )
        )
        gs["weapon_runes"] = rng.choice(("iron_iron", "fenumus_iron", "saqawal_iron", "jiquani_iron", "ancient_iron"))
        gs["sustain_mode"] = rng.choice(("blood_magic", "mana"))
        _has_gb_node = maa_opt.v4.GIANTS_BLOOD_NODE in shared
        if tier in ("late", "chase") and _has_gb_node and rng.random() < 0.50:
            gs["giants_blood"] = True
            gs["offhand_mode"] = rng.choice(("same_2h", "rare_2h", "redblade_banner"))
        else:
            gs["giants_blood"] = False
            gs["offhand_mode"] = "none"
    if "51749" in (shared | w2):
        gs["sustain_mode"] = "passive_bm"
    elif gs.get("sustain_mode") == "passive_bm":
        gs["sustain_mode"] = "blood_magic"
    if maa_opt.v4.GIANTS_BLOOD_NODE not in shared:
        gs["giants_blood"] = False
        if gs.get("offhand_mode") not in (None, "", "none"):
            gs["offhand_mode"] = "none"
    _eff_gb = bool(gs.get("giants_blood", False))
    _eff_om = str(gs.get("offhand_mode") or "none").strip().lower()
    tpl["giants_blood"] = _eff_gb
    tpl["weapon_mode"] = (
        "crit_dw_2h" if (_eff_gb and _eff_om in ("same_2h", "rare_2h", "agnar", "sable_edge", "oro")) else "crit_2h"
    )
    tpl["gear_spec"] = gs
    return tpl


def _screen_worker(job: tuple) -> tuple | None:
    rep, tag, tier, stage_idx, shared_list, ws_sz, seed, cache_path, screen_states = job
    ctx = _init_context(Path(cache_path) if cache_path else None)
    shared = set(shared_list)
    if len(shared & ctx["attr_nodes"]) < 28:
        return None
    rng = random.Random(seed)
    asc_keys = list(maa_opt._MAA_ASC_PRESETS.keys())
    in_tot = len(shared) + ws_sz
    exact_asc = [k for k in asc_keys if _asc_budget(tier, k)[0] == in_tot and ws_sz <= _asc_budget(tier, k)[1]]
    pool_asc = exact_asc or [k for k in asc_keys if ws_sz <= _asc_budget(tier, k)[1]] or asc_keys
    asc_key = pool_asc[0] if rng.random() < 0.5 else rng.choice(pool_asc)
    tot_b, max_ws = _asc_budget(tier, asc_key)
    eff_ws_sz = min(ws_sz, max_ws)
    while len(shared) + eff_ws_sz > tot_b:
        leaves = [
            n
            for n in sorted(shared, key=int)
            if n not in ctx["attr_nodes"]
            and n not in ctx["jewel_nodes"]
            and prog.verify_connected(shared - {n}, ctx["root"], ctx["adj_end"])
        ]
        if not leaves:
            return None
        shared.remove(leaves[0])
    w1, w2 = _make_fresh_ws(ctx, shared, eff_ws_sz, rng)
    if eff_ws_sz > 0 and not w1:
        return None
    if not maa_ps._is_valid_endgame_split(shared, w1, w2, ctx["root"], ctx["tg"].adj, ctx["raw_nodes"]):
        return None
    row = _fresh_row(ctx, tier, shared, w1, w2, asc_key, rng=rng)
    row, sr = _eval_and_repair(ctx, None, stage_idx, tier, row, impale_states=screen_states)
    if sr is None:
        return None
    sval = sr["score"] if sr["ok"] else (sr["score"] - 10.0 - sr["def"])
    return (
        sval,
        sr["ok"],
        tag,
        rep,
        sorted(shared, key=int),
        sorted(w1, key=int),
        sorted(w2, key=int),
        asc_key,
        row["travel_allocs"],
        copy.deepcopy(dict(row.get("gear_spec") or {})),
    )


def _grow_maa_steiner_endgame_worker(job: tuple) -> tuple | None:
    """Grow a strictly unseeded randomized-temperature Steiner tree from Duelist Start (zero shipped-tree reads)."""
    rep, tier, stage_idx, ws_sz, seed, screen_states = job
    ctx = _init_context(None)
    rng = random.Random(seed)
    root = ctx["root"]
    adj = ctx["adj_end"]
    allowed = set(adj.keys())
    asc_keys = list(maa_opt._MAA_ASC_PRESETS.keys())
    asc_key = asc_keys[0] if rng.random() < 0.65 else rng.choice(asc_keys)
    tot_b, max_ws = _asc_budget(tier, asc_key)
    ws_sz = min(ws_sz, max_ws)
    sh_b = tot_b - ws_sz
    is_slow = tier in ("early", "late")
    want_bm = (tier in ("late", "chase") and rng.random() < 0.70) or (tier == "mid" and rng.random() < 0.25)
    target_socks = rng.choice({"early": (1, 2), "mid": (1, 2), "late": (1, 2, 3), "chase": (2, 3, 4)}[tier])
    temp = 0.0 if (rep % 5 == 0) else rng.uniform(0.05, 0.22)
    tag = f"steiner_ws{ws_sz}_{'bm' if want_bm else 'bp'}"

    alloc: set[str] = set()
    if want_bm and "51749" in adj:
        p_bm = prog.path_within_allowed(alloc | {root}, "51749", allowed, adj, include_src=False)
        if p_bm and len(p_bm) <= sh_b - 25:
            alloc.update(p_bm)
    if target_socks > 0:
        reach_s = [n for n in sorted(ctx["jewel_nodes"], key=int) if n in adj and ctx["hop"].get(n, 999) <= 22]
        for _ in range(target_socks):
            best_sp, best_sk = None, 1e9
            for sn in reach_s:
                if sn in alloc:
                    continue
                p = prog.path_within_allowed(alloc | {root}, sn, allowed, adj, include_src=False)
                if not p or len(alloc) + len(p) > sh_b - 20:
                    continue
                sk = len(p) + rng.uniform(0.0, 5.0)
                if sk < best_sk:
                    best_sk, best_sp = sk, p
            if best_sp is None:
                break
            alloc.update(best_sp)

    sw = ctx["shared_w_end"]
    dw = ctx["def_w_end"]
    cands_all = ctx["steiner_cands_end"]
    def_bias = rng.uniform(1.1, 2.4)

    # First grow heuristically (favoring life/def + attr highway) until enough attributes (~32) to equip gear
    sim_start_len = sh_b - (18 if is_slow else 40)
    s_adj = prog.as_sorted_adj(adj)
    while len(alloc) < sh_b:
        rem = sh_b - len(alloc)
        need_attr = len(alloc & ctx["attr_nodes"]) < 34
        scored: list[tuple[float, list[str]]] = []
        hop_lim = min(rem, 12 if need_attr else 8)
        bfs_prev, bfs_dist = prog.multi_source_shortest_paths_within(alloc | {root}, allowed, s_adj, max_hops=hop_lim)
        for tgt in cands_all:
            if tgt in alloc or tgt == root or tgt not in bfs_prev:
                continue
            d_t = bfs_dist[tgt]
            if d_t <= 0 or d_t > hop_lim:
                continue
            p = prog.extract_bfs_path(bfs_prev, tgt)
            if need_attr:
                na = sum(1 for x in p if x in ctx["attr_nodes"])
                hw = 30.0 * (na / len(p)) + sum(sw.get(x, 0.0) + def_bias * dw.get(x, 0.0) for x in p) / (len(p) * 10.0)
            else:
                hw = sum(sw.get(x, 0.0) + def_bias * dw.get(x, 0.0) for x in p) / len(p)
            scored.append((hw + rng.uniform(-1.5, 1.5), p))
        if not scored:
            break
        scored.sort(key=lambda x: -x[0])
        if need_attr or len(alloc) < sim_start_len:
            pick_p = rng.choice(scored[:3])[1] if temp >= 0.02 and len(scored) >= 3 else scored[0][1]
            alloc.update(pick_p)
            continue
        evals: list[tuple[tuple[int, float, float], list[str]]] = []
        for _, p in scored[: (8 if is_slow else 12)]:
            cand = alloc | set(p)
            r_try = _fresh_row(ctx, tier, cand, set(), set(), asc_key)
            _, sr = _eval_and_repair(ctx, None, stage_idx, tier, r_try, impale_states=screen_states)
            if sr is not None:
                evals.append((_rkey(sr), p))
        if not evals:
            alloc.update(scored[0][1])
            continue
        evals.sort(key=lambda x: x[0], reverse=True)
        pick_p = rng.choice(evals[:3])[1] if temp >= 0.02 and len(evals) >= 3 else evals[0][1]
        alloc.update(pick_p)

    # Top up remaining 1-2 nodes cleanly
    while len(alloc) < sh_b:
        fb = [
            v
            for u in alloc | {root}
            for v in adj.get(u, ())
            if v not in alloc and v != root and v not in ctx["attr_nodes"]
        ]
        if not fb:
            return None
        alloc.add(max(fb, key=lambda n: sw.get(n, 0.0) + def_bias * dw.get(n, 0.0) + rng.uniform(-1.0, 1.0)))
    if len(alloc) != sh_b:
        return None
    w1, w2 = _make_fresh_ws(ctx, alloc, ws_sz, rng)
    if ws_sz > 0 and not w1:
        return None
    if not maa_ps._is_valid_endgame_split(alloc, w1, w2, root, ctx["tg"].adj, ctx["raw_nodes"]):
        return None
    row = _fresh_row(ctx, tier, alloc, w1, w2, asc_key)
    row, sr = _eval_and_repair(ctx, None, stage_idx, tier, row, impale_states=screen_states)
    if sr is None:
        return None
    sval = sr["score"] if sr["ok"] else (sr["score"] - 10.0 - sr["def"])
    return (
        sval,
        sr["ok"],
        tag,
        100000 + rep,
        sorted(alloc, key=int),
        sorted(w1, key=int),
        sorted(w2, key=int),
        asc_key,
        row["travel_allocs"],
        copy.deepcopy(dict(row.get("gear_spec") or {})),
    )


def _polish_endgame_worker(job: tuple) -> dict[str, Any]:
    if len(job) >= 15:
        (
            idx,
            tier,
            stage_idx,
            sh_l,
            w1_l,
            w2_l,
            tag,
            rep,
            asc_key,
            init_tm,
            seed,
            cache_path,
            screen_states,
            lns_rounds,
            init_gs,
        ) = job[:15]
    else:
        (
            idx,
            tier,
            stage_idx,
            sh_l,
            w1_l,
            w2_l,
            tag,
            rep,
            asc_key,
            init_tm,
            seed,
            cache_path,
            screen_states,
            lns_rounds,
        ) = job
        init_gs = None
    t0 = time.perf_counter()
    ctx = _init_context(Path(cache_path) if cache_path else None)
    bgt, _ = _asc_budget(tier, asc_key)
    binfo = ctx["base"][stage_idx]
    shipped_set = set(binfo["nodes"])
    init_set = set(sh_l) | set(w2_l)
    nots, kss = _reachable_sets(bgt, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])
    rng = random.Random(seed)
    is_slow = tier in ("early", "late")

    row = _fresh_row(ctx, tier, set(sh_l), set(w1_l), set(w2_l), asc_key)
    row["travel_allocs"] = dict(init_tm)
    if isinstance(init_gs, Mapping) and init_gs:
        gs_preserved = copy.deepcopy(dict(init_gs))
        if "51749" in (set(sh_l) | set(w2_l)):
            gs_preserved["sustain_mode"] = "passive_bm"
        elif gs_preserved.get("sustain_mode") == "passive_bm":
            gs_preserved["sustain_mode"] = "blood_magic"
        row["gear_spec"] = gs_preserved
        row["giants_blood"] = bool(gs_preserved.get("giants_blood", False))
        if gs_preserved.get("weapon_mode"):
            row["weapon_mode"] = gs_preserved["weapon_mode"]

    with EvalCache(Path(cache_path) if cache_path else None) as cache:
        row, cur_s = _eval_and_repair(
            ctx, cache, stage_idx, tier, row, impale_states=screen_states, cov=cov, archetype=tag
        )
        cur_k = _rkey(cur_s)

        # Step 1: Shared-tree branch exchanges + LNS
        max_chk = 24 if is_slow else 50
        stalls = 0
        for rnd in range(lns_rounds):
            w1 = set(row["weapon_set_1_nodes"])
            w2 = set(row["weapon_set_2_nodes"])
            shared = set(row["alloc_nodes"]) - w2
            ws_anchors = {nb for u in (w1 | w2) for nb in ctx["tg"].adj.get(u, ()) if nb in shared}
            sub_adj = {
                u: set(ctx["adj_end"].get(u, ())) - w1 - w2 for u in ctx["adj_end"] if u not in w1 and u not in w2
            }
            sub_targets = {t for t in ctx["targets"] if t in sub_adj}
            need_def = cur_s is None or not cur_s.get("ok", False)
            base_w = ctx["def_w_end"] if need_def else ctx["shared_w_end"]
            if rnd % 3 == 2:
                cands = large_neighborhood_moves(
                    shared,
                    root=ctx["root"],
                    adj=sub_adj,
                    targets=sub_targets,
                    attr_nodes=ctx["attr_nodes"],
                    node_weight=base_w,
                    protected=ws_anchors,
                    rng=rng,
                    max_hops=14,
                    width=12,
                    limit=max_chk,
                )
            else:
                w_use = base_w if rnd % 3 == 0 else {n: base_w.get(n, 0.0) * rng.uniform(0.7, 1.3) for n in sub_adj}
                cands = ranked_branch_exchanges(
                    shared,
                    root=ctx["root"],
                    adj=sub_adj,
                    targets=sub_targets,
                    node_weight=w_use,
                    protected=ws_anchors,
                    max_hops=10,
                    width=10,
                    limit=max_chk,
                    rng=rng,
                )
            best_row, best_s, best_k = row, cur_s, cur_k
            for cs in cands:
                if len(cs) != len(shared) or not ws_anchors.issubset(cs):
                    continue
                if not maa_ps._is_valid_endgame_split(cs, w1, w2, ctx["root"], ctx["tg"].adj, ctx["raw_nodes"]):
                    continue
                tr = dict(row, alloc_nodes=sorted(cs | w2, key=int), search_evidence={})
                gs_tr = dict(tr.get("gear_spec") or {})
                if "51749" in (cs | w2):
                    gs_tr["sustain_mode"] = "passive_bm"
                elif gs_tr.get("sustain_mode") == "passive_bm":
                    gs_tr["sustain_mode"] = "blood_magic"
                tr["gear_spec"] = gs_tr
                tr["travel_allocs"] = maa_ps._complete_travel_map(cs | w1 | w2, row["travel_allocs"], ctx["eff_nodes"])
                new_socks = sorted(cs & ctx["jewel_nodes"], key=int)
                kept = [j for j in row["jewel_summary"]["jewels"] if str(j.get("socket_nid")) in set(new_socks)]
                kept_s = {str(j.get("socket_nid")) for j in kept}
                for sn in new_socks:
                    if sn not in kept_s:
                        jb = _baseline_ruby(sn, tier)
                        if jb:
                            kept.append(jb)
                tr["jewel_summary"] = {"jewels": kept, "total_price_div": 0.0, "per_jewel_prices": [0.0] * len(kept)}
                tr, sr = _eval_and_repair(
                    ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
                )
                if _rkey(sr) > best_k:
                    best_row, best_s, best_k = tr, sr, _rkey(sr)
            if best_k > cur_k:
                row, cur_s, cur_k = best_row, best_s, best_k
                stalls = 0
            else:
                stalls += 1
                if stalls >= 2:
                    break

        # Step 2: Ascendancy & defense style presets (never drop Knight presets when `is_slow=True`)
        all_asc_keys = list(maa_opt._MAA_ASC_PRESETS.keys())
        asc_list = all_asc_keys
        for ak in asc_list:
            if ak == row.get("asc_preset"):
                continue
            pr = maa_opt._MAA_ASC_PRESETS[ak]
            tot_b, max_ws = _asc_budget(tier, ak)
            tr_alloc = list(row["alloc_nodes"])
            tr_ws1 = list(row.get("weapon_set_1_nodes") or ())
            tr_ws2 = list(row.get("weapon_set_2_nodes") or ())
            if len(tr_ws1) > max_ws or len(tr_ws2) > max_ws:
                tr_ws1 = []
                tr_ws2 = []
            if len(tr_alloc) > tot_b:
                _keep_ak = {
                    str(n)
                    for n in tr_alloc
                    if ctx["tg"].eff_nodes.get(str(n), {}).get("isJewelSocket")
                    or ctx["tg"].eff_nodes.get(str(n), {}).get("isKeystone")
                } | {str(n) for n in tr_ws2}
                try:
                    tr_alloc = maa_opt.prune_tree_monotonically(
                        tr_alloc, tot_b, str(maa_b.DUELIST_ROOT), ctx["tg"], _keep_ak
                    )
                except (AssertionError, ValueError):
                    continue
            _tr_alloc_set = set(tr_alloc)
            tr_tmap = {k: v for k, v in (row.get("travel_allocs") or {}).items() if k in _tr_alloc_set}
            tr = dict(
                row,
                alloc_nodes=tr_alloc,
                travel_allocs=tr_tmap,
                weapon_set_1_nodes=tr_ws1,
                weapon_set_2_nodes=tr_ws2,
                asc_nodes=list(pr["nodes"]),
                asc_preset=ak,
                asc_id=str(pr.get("asc_id", "Duelist1")),
                asc_name=str(pr.get("asc_name", "Master at Arms")),
                defensive_style=pr.get("defensive_style", row.get("defensive_style")),
                knight_standard=str(pr.get("knight_standard", "none")),
                knight_crusade_mode=str(pr.get("knight_crusade_mode", "boss_dmg")),
                squire_skills=list(pr.get("squire_skills") or ()),
                search_evidence={},
            )
            tr, sr = _eval_and_repair(
                ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
            )
            if _rkey(sr) > cur_k and _check_budget(tier, tr, impale_states=screen_states):
                row, cur_s, cur_k = tr, sr, _rkey(sr)

        # Step 3: Weapon-set branch swaps
        if (not is_slow) and (row["weapon_set_1_nodes"] or row["weapon_set_2_nodes"]):
            try:
                for _ in range(2):
                    swaps = maa_ps._weapon_branch_swaps(row, ctx["tg"], width=10, depth=4)
                    improved = False
                    for *_, tr_ws in itertools.islice(swaps, 20):
                        tr_ws = dict(tr_ws, search_evidence={})
                        tr_ws, sr = _eval_and_repair(
                            ctx, cache, stage_idx, tier, tr_ws, impale_states=screen_states, cov=cov, archetype=tag
                        )
                        if _rkey(sr) > cur_k and _check_budget(tier, tr_ws, impale_states=screen_states):
                            row, cur_s, cur_k = tr_ws, sr, _rkey(sr)
                            improved = True
                    if not improved:
                        break
            except _EVAL_ERRS as exc:
                _LOG.debug("MAA optional polish skipped: %s", exc)

        # Step 4: Anoint, weapon-rune, sustain-mode, and herald sweep (joint Phase B dimensions)
        anoints = list(dict.fromkeys(["", *getattr(maa_opt, "_MAA_CURATED_ANOINTS", ()), "Quick Sand"]))[
            : (8 if is_slow else 20)
        ]
        for an in anoints:
            if an == row.get("anoint_name"):
                continue
            tr = dict(row, anoint_name=an, search_evidence={})
            tr, sr = _eval_and_repair(
                ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
            )
            if _rkey(sr) > cur_k and _check_budget(tier, tr, impale_states=screen_states):
                row, cur_s, cur_k = tr, sr, _rkey(sr)

        gs_cur = dict(row.get("gear_spec") or {})
        rune_opts = ("iron_iron", "fenumus_iron", "saqawal_iron", "jiquani_iron")[: (2 if is_slow else 4)]
        for wr in rune_opts:
            if wr == gs_cur.get("weapon_runes"):
                continue
            tr = dict(row, gear_spec=dict(gs_cur, weapon_runes=wr), search_evidence={})
            tr, sr = _eval_and_repair(
                ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
            )
            if _rkey(sr) > cur_k and _check_budget(tier, tr, impale_states=screen_states):
                row, cur_s, cur_k = tr, sr, _rkey(sr)
                gs_cur = dict(row.get("gear_spec") or {})

        has_bm_node = "51749" in set(row.get("alloc_nodes") or ())
        for sm in ("blood_magic", "passive_bm", "mana"):
            if sm == gs_cur.get("sustain_mode"):
                continue
            if sm == "passive_bm" and not has_bm_node:
                continue
            if has_bm_node and sm == "mana":
                continue
            tr = dict(row, gear_spec=dict(gs_cur, sustain_mode=sm), search_evidence={})
            tr, sr = _eval_and_repair(
                ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
            )
            if _rkey(sr) > cur_k and _check_budget(tier, tr, impale_states=screen_states):
                row, cur_s, cur_k = tr, sr, _rkey(sr)
                gs_cur = dict(row.get("gear_spec") or {})

        for hr in (["Herald of Blood"], ["Herald of Blood", "Herald of Ash"], []):
            if list(row.get("heralds") or ()) == hr:
                continue
            tr = dict(row, heralds=list(hr), search_evidence={})
            tr, sr = _eval_and_repair(
                ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
            )
            if _rkey(sr) > cur_k and _check_budget(tier, tr, impale_states=screen_states):
                row, cur_s, cur_k = tr, sr, _rkey(sr)

        for kl in ("kaom", "rakiata"):
            if str(row.get("karui_lesson") or "kaom") == kl:
                continue
            tr = dict(row, karui_lesson=kl, search_evidence={})
            tr, sr = _eval_and_repair(
                ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
            )
            if _rkey(sr) > cur_k and _check_budget(tier, tr, impale_states=screen_states):
                row, cur_s, cur_k = tr, sr, _rkey(sr)

        # Step 5: Sniper's Mark refinement on a freshly replayed copy (never mutate stale `row` in-place)
        try:
            rm_res = maa_opt._replay_tier(tier, row, impale_max_states=screen_states)[0]
            rm_row = copy.deepcopy(row)
            for mk in ("bossing", "clearing", "offense", "defenses", "mobility"):
                if mk in rm_res:
                    rm_row[mk] = rm_res[mk]
            rm_row["search_evidence"] = {
                "exported_utility_links": dict(
                    (rm_row.get("search_evidence") or {}).get("exported_utility_links") or {}
                )
            }
            prev_ss = copy.deepcopy(row.get("searched_supports"))
            maa_ps.refine_mark(tier, rm_row)
            if rm_row.get("searched_supports") != prev_ss:
                rm_cand = dict(row, searched_supports=rm_row["searched_supports"], search_evidence={})
                if "smark_supports" in rm_row:
                    rm_cand["smark_supports"] = rm_row["smark_supports"]
                rm_cand, sr = _eval_and_repair(
                    ctx, cache, stage_idx, tier, rm_cand, impale_states=screen_states, cov=cov, archetype=tag
                )
                if _rkey(sr) > cur_k and _check_budget(tier, rm_cand, impale_states=screen_states):
                    row, cur_s, cur_k = rm_cand, sr, _rkey(sr)
        except _EVAL_ERRS as exc:
            _LOG.debug("MAA optional polish skipped: %s", exc)

        # Step 6: Full jewel optimization (no arbitrary >4 socket cutoff)
        socks = sorted((set(row["alloc_nodes"]) - set(row["weapon_set_2_nodes"])) & ctx["jewel_nodes"], key=int)
        if socks and (not is_slow or (cur_k[0] == 1 and cur_k[2] > binfo["score"] - 0.15)):
            try:
                cur_res, bp, items, *_ = maa_opt._replay_tier(tier, row, impale_max_states=screen_states)
                rem_j_cap: float | None = None
                if tier != "chase":
                    _pre_j = {**row, **cur_res, "jewel_summary": {"total_price_div": 0.0, "jewels": []}}
                    _pre_led = maa_opt.build_maa_whole_build_cost_ledger(
                        tier,
                        _pre_j,
                        items,
                        (row.get("gear_spec") or {}).get("special_variants", ()),
                        anoint_name=str(row.get("anoint_name") or ""),
                    )
                    rem_j_cap = maa_opt.compute_maa_remaining_budget_div(
                        tier, float(_pre_led["verified_snapshot_div"]), reserve_margin_div=0.05
                    )
                jw_res = maa_opt.optimize_maa_jewels(
                    tier,
                    bp,
                    row["alloc_nodes"],
                    items_override=items,
                    ws1_nodes=row["weapon_set_1_nodes"],
                    ws2_nodes=row["weapon_set_2_nodes"],
                    amulet_anoint=row.get("anoint_name"),
                    max_total_jewel_price_div=rem_j_cap,
                    beam_width_per_socket=3,
                    max_evals=12 if is_slow else 18,
                )
                if jw_res is not None and jw_res.winning_jewels is not None:
                    jw_sum = {
                        "jewels": [
                            j if isinstance(j, dict) else stage_export.serialize_jewel(j) for j in jw_res.winning_jewels
                        ],
                        "total_price_div": float(jw_res.total_price_div or 0.0),
                        "per_jewel_prices": [float(p) for p in (jw_res.per_jewel_prices or ())],
                    }
                    disc_list = list(jw_res.disconnected_nodes or ())
                    new_alloc = (
                        list(jw_res.trimmed_alloc_nodes)
                        if getattr(jw_res, "trimmed_alloc_nodes", None)
                        else list(row["alloc_nodes"])
                    )
                    all_nodes_j = (
                        set(new_alloc)
                        | set(row["weapon_set_1_nodes"])
                        | set(row["weapon_set_2_nodes"])
                        | set(disc_list)
                    )
                    tr = dict(
                        row,
                        alloc_nodes=new_alloc,
                        travel_allocs=maa_ps._complete_travel_map(all_nodes_j, row["travel_allocs"], ctx["eff_nodes"]),
                        jewel_summary=jw_sum,
                        disconnected_nodes=disc_list,
                        search_evidence={},
                    )
                    tr, sr = _eval_and_repair(
                        ctx, cache, stage_idx, tier, tr, impale_states=screen_states, cov=cov, archetype=tag
                    )
                    if _rkey(sr) > cur_k and _check_budget(tier, tr, impale_states=screen_states):
                        row, cur_s, cur_k = tr, sr, _rkey(sr)
            except _EVAL_ERRS as exc:
                _LOG.debug("MAA optional polish skipped: %s", exc)

        # Step 7: Exact full-sim verification (impale_max_states=160) + budget check/repair
        row, full_s = _eval_and_repair(ctx, cache, stage_idx, tier, row, impale_states=160, cov=cov, archetype=tag)
        budget_ok = _check_budget(tier, row) if (full_s and full_s["ok"]) else False
        if tier != "chase" and full_s and full_s["ok"] and not budget_ok:
            for fallback_an in ("", "Quick Sand"):
                tr = dict(row, anoint_name=fallback_an, search_evidence={})
                if _check_budget(tier, tr):
                    tr, sr = _eval_and_repair(
                        ctx, cache, stage_idx, tier, tr, impale_states=160, cov=cov, archetype=tag
                    )
                    if sr and sr["ok"]:
                        row, full_s, budget_ok = tr, sr, True
                        break
            if not budget_ok:
                gs_fb = dict(row.get("gear_spec") or {}, weapon_runes="iron_iron")
                tr = dict(row, anoint_name="", gear_spec=gs_fb, search_evidence={})
                jws_cur = list((tr.get("jewel_summary") or {}).get("jewels") or ())
                while jws_cur and not _check_budget(tier, tr):
                    jws_cur.pop()
                    tr = dict(
                        tr,
                        jewel_summary={
                            "jewels": jws_cur,
                            "total_price_div": 0.0,
                            "per_jewel_prices": [0.0] * len(jws_cur),
                        },
                        disconnected_nodes=[],
                    )
                if _check_budget(tier, tr):
                    tr, sr = _eval_and_repair(
                        ctx, cache, stage_idx, tier, tr, impale_states=160, cov=cov, archetype=tag
                    )
                    if sr and sr["ok"]:
                        row, full_s, budget_ok = tr, sr, True
        qualified = bool(full_s and full_s["ok"] and budget_ok)

    score = float(full_s["score"]) if full_s else -1.0
    boss_dps = float(full_s["boss"]) if full_s else 0.0
    clear_dps = float(full_s["clear"]) if full_s else 0.0
    dmg_ratio = sword_dmg_equiv_ratio(stage_idx, binfo["score"], score) if qualified else 0.0
    final_set = set(row["alloc_nodes"])
    return {
        "start_idx": idx,
        "rep": rep,
        "tag": tag,
        "tier": tier,
        "qualified": qualified,
        "budget_ok": budget_ok,
        "score": round(score, 6),
        "boss_dps": round(boss_dps, 1),
        "clear_dps": round(clear_dps, 1),
        "dmg_equiv_pct": round(dmg_ratio * 100.0, 2),
        "init_sym_diff": len(init_set ^ shipped_set),
        "final_sym_diff": len(final_set ^ shipped_set),
        "ws_size": len(row["weapon_set_1_nodes"]),
        "n_jewels": len(row["jewel_summary"]["jewels"]),
        "asc_preset": row.get("asc_preset"),
        "defense_type": row.get("defensive_style"),
        "anoint": row.get("anoint_name"),
        "gear_spec": copy.deepcopy(dict(row.get("gear_spec") or {})),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "nodes": sorted(final_set, key=int),
        "coverage": cov.to_dict(),
        "row": row if (qualified and score > binfo["score"]) else None,
    }


def search_maa_endgame_tier(
    tier: str,
    *,
    workers: int,
    n_starts: int,
    seed: int,
    cache_path: Path,
    checkpoint_path: Path,
    resume: bool,
    screen_reps: int | None = None,
    lns_rounds: int | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    stage_idx = 7 + TIERS.index(tier)
    ctx = _init_context(cache_path)
    tot_b = MAA_END_BUDGETS[tier]
    binfo = ctx["base"][stage_idx]
    nots, kss = _reachable_sets(tot_b, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])
    is_slow = tier in ("early", "late")
    screen_states = 24 if is_slow else 160
    default_lns = 4 if is_slow else 10
    eff_lns_rounds = min(default_lns, max(0, int(lns_rounds))) if lns_rounds is not None else default_lns
    default_reps = 220 if is_slow else 450
    reps_per_ws = min(default_reps, max(1, int(screen_reps))) if screen_reps is not None else default_reps
    eff_w = min(18, workers) if is_slow else workers

    run_cfg_digest = canonical_signature(
        {
            "b": "maa_end",
            "tier": tier,
            "n_starts": n_starts,
            "reps_per_ws": reps_per_ws,
            "lns_rounds": eff_lns_rounds,
            "seed": seed,
            "inc_nodes": binfo["nodes"],
            "inc_score": round(float(binfo["score"]), 6),
        }
    )[:20]
    results: list[dict[str, Any]] = []
    done_idxs: set[int] = set()
    chosen_meta: list[list[Any]] | None = None
    if resume:
        ck = load_checkpoint(checkpoint_path, expected_run_config_digest=run_cfg_digest)
        if ck and ck.get("tier") == tier:
            results = list(ck.get("results") or ())
            done_idxs = {int(r["start_idx"]) for r in results}
            chosen_meta = ck.get("chosen_meta")
            if ck.get("coverage"):
                cov.merge(ck["coverage"])

    mp_ctx = mp.get_context("fork")
    if chosen_meta is None:
        ws_sizes = (0, 10, 16) if tier == "early" else ((0, 12, 20, 24) if tier in ("mid", "late") else (0, 14, 22, 28))
        asc_budget_pairs = sorted({_asc_budget(tier, k) for k in maa_opt._MAA_ASC_PRESETS} or {(tot_b, 30)})
        jobs = []
        seen: set[tuple[int, frozenset[str]]] = set()
        for wi, ws_sz in enumerate(ws_sizes):
            valid_tot_bs = sorted({tb for tb, mws in asc_budget_pairs if ws_sz <= mws and tb > ws_sz}) or [tot_b]
            reps_b = max(1, reps_per_ws // len(valid_tot_bs))
            for bi, cand_tot_b in enumerate(valid_tot_bs):
                raw = generate_fresh_trees(
                    ctx["root"],
                    ctx["adj_end"],
                    ctx["feats_end"],
                    ctx["eff_nodes"],
                    ctx["attr_nodes"],
                    ctx["jewel_nodes"],
                    (cand_tot_b - ws_sz,),
                    seed=seed + 131 * stage_idx + 17 * wi + 7 * bi,
                    reps=reps_b,
                    cache_dir=cache_path.parent,
                )
                for rep, tag, st_list in raw:
                    key = (ws_sz, frozenset(st_list[0]))
                    if key in seen:
                        continue
                    seen.add(key)
                    jobs.append(
                        (
                            rep,
                            tag,
                            tier,
                            stage_idx,
                            st_list[0],
                            ws_sz,
                            seed + 503 * stage_idx + 31 * wi + 11 * bi + rep,
                            str(cache_path),
                            screen_states,
                        )
                    )
        with ProcessPoolExecutor(max_workers=eff_w, mp_context=mp_ctx) as ex:
            screened = [x for x in ex.map(_screen_worker, jobs, chunksize=1 if is_slow else 4) if x is not None]
        cov.prescreen_evals += len(screened)
        # Also grow strictly unseeded randomized-temperature Steiner starts from Duelist Start
        n_st = (
            min(14 if is_slow else 18, max(2, int(screen_reps))) if screen_reps is not None else (14 if is_slow else 18)
        )
        st_jobs = [
            (i, tier, stage_idx, ws_sizes[i % len(ws_sizes)], seed + 31337 * stage_idx + i, screen_states)
            for i in range(n_st)
        ]
        with ProcessPoolExecutor(max_workers=min(eff_w, len(st_jobs)), mp_context=mp_ctx) as ex:
            st_screened = [x for x in ex.map(_grow_maa_steiner_endgame_worker, st_jobs, chunksize=1) if x is not None]
        cov.prescreen_evals += len(st_screened)
        all_scr = st_screened + screened
        cands_div = [(x[0], x[2], frozenset(x[4]) | frozenset(x[6]), x) for x in all_scr]
        k_use = n_starts
        chosen = select_diverse_starts(cands_div, k=k_use, min_sym_diff=14, per_tag_quota=1)
        chosen_meta = [list(item[3]) for item in chosen]
        print(
            f"[MAA {tier}] unique={len(jobs)} screened={len(screened)} steiner={len(st_screened)} qual_scr={sum(1 for x in all_scr if x[1])} chosen={len(chosen_meta)} ({time.perf_counter() - t0:.1f}s)",
            flush=True,
        )
        save_checkpoint(
            checkpoint_path,
            {"tier": tier, "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
            run_config_digest=run_cfg_digest,
        )

    pjobs = []
    for idx, m in enumerate(chosen_meta):
        if idx in done_idxs:
            continue
        _, _, tag, rep, sh_l, w1_l, w2_l, asc_key, init_tm = m[:9]
        init_gs = m[9] if len(m) >= 10 else None
        pjobs.append(
            (
                idx,
                tier,
                stage_idx,
                sh_l,
                w1_l,
                w2_l,
                tag,
                rep,
                asc_key,
                init_tm,
                seed + 4001 * stage_idx + idx,
                str(cache_path),
                screen_states,
                eff_lns_rounds,
                init_gs,
            )
        )

    if pjobs:
        with ProcessPoolExecutor(max_workers=min(eff_w, len(pjobs)), mp_context=mp_ctx) as ex:
            futs = [ex.submit(_polish_endgame_worker, pj) for pj in pjobs]
            for fut in as_completed(futs):
                r = fut.result()
                cdict = r.pop("coverage", None)
                if cdict:
                    cov.merge(cdict)
                results.append(r)
                if len(results) % 6 == 0 or len(results) == len(chosen_meta):
                    save_checkpoint(
                        checkpoint_path,
                        {"tier": tier, "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
                        run_config_digest=run_cfg_digest,
                    )
                    qn = [x for x in results if x["qualified"]]
                    bn = max((x["score"] for x in qn), default=0.0)
                    print(
                        f"  [MAA {tier}] {len(results)}/{len(chosen_meta)} qual={len(qn)} best={bn:.5f} vs shipped={binfo['score']:.5f}",
                        flush=True,
                    )

    indep_qual = sorted([x for x in results if x["qualified"] and x["tag"] != "xover"], key=lambda x: -x["score"])
    # Crossover between top distinct qualified independent MAA finalists (zero shipped-tree parents!)
    if len(indep_qual) >= 2 and not any(x.get("tag") == "xover" for x in results):
        rng_x = random.Random(seed + 99991 * stage_idx)
        x_jobs = []
        top_p = indep_qual[: min(5, len(indep_qual))]
        next_idx = len(chosen_meta)
        for i in range(len(top_p)):
            for j in range(i + 1, len(top_p)):
                pa, pb = set(top_p[i]["nodes"]), set(top_p[j]["nodes"])
                if len(pa ^ pb) < 10:
                    continue
                kids = crossover_trees(
                    pa,
                    pb,
                    root=ctx["root"],
                    adj=ctx["adj_end"],
                    attr_nodes=ctx["attr_nodes"],
                    targets=ctx["targets"],
                    budget=tot_b,
                    node_weight=ctx["shared_w_end"],
                    rng=rng_x,
                    n_children=2,
                )
                for kd in kids:
                    tm = {n: "str" for n in kd if n in ctx["attr_nodes"]}
                    x_jobs.append(
                        (
                            next_idx,
                            tier,
                            stage_idx,
                            sorted(kd, key=int),
                            [],
                            [],
                            "xover",
                            next_idx,
                            top_p[i]["asc_preset"] or "malice_pinpoint_karui_bs",
                            tm,
                            seed + 77777 + next_idx,
                            str(cache_path),
                            screen_states,
                            max(3, eff_lns_rounds // 2),
                            copy.deepcopy(dict(top_p[i].get("gear_spec") or {})),
                        )
                    )
                    next_idx += 1
                if len(x_jobs) >= (4 if is_slow else 8):
                    break
            if len(x_jobs) >= (4 if is_slow else 8):
                break
        if x_jobs:
            with ProcessPoolExecutor(max_workers=min(eff_w, len(x_jobs)), mp_context=mp_ctx) as ex:
                for r in ex.map(_polish_endgame_worker, x_jobs, chunksize=1):
                    cdict = r.pop("coverage", None)
                    if cdict:
                        cov.merge(cdict)
                    results.append(r)
            save_checkpoint(
                checkpoint_path,
                {"tier": tier, "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
                run_config_digest=run_cfg_digest,
            )

    indep_qual = sorted([x for x in results if x["qualified"] and x["tag"] != "xover"], key=lambda x: -x["score"])
    all_qual = sorted([x for x in results if x["qualified"]], key=lambda x: -x["score"])
    scores = [x["score"] for x in indep_qual]
    ratios = [x["dmg_equiv_pct"] for x in indep_qual]
    summary = {
        "build": "maa",
        "stage": stage_idx,
        "tier": tier,
        "name": tier.capitalize(),
        "shipped": binfo,
        "n_starts": len(chosen_meta),
        "n_total_with_xover": len(results),
        "n_qualified": len(indep_qual),
        "n_qualified_all": len(all_qual),
        "best_score": all_qual[0]["score"] if all_qual else None,
        "best_dmg_equiv_pct": all_qual[0]["dmg_equiv_pct"] if all_qual else None,
        "median_score": round(statistics.median(scores), 6) if scores else None,
        "median_dmg_equiv_pct": round(statistics.median(ratios), 2) if ratios else None,
        "count_within_10pct": sum(1 for r in ratios if r >= 90.0),
        "count_beats_shipped": sum(1 for x in all_qual if x["score"] > binfo["score"] + 1e-6),
        "count_beats_3pct": sum(1 for x in all_qual if x["dmg_equiv_pct"] > 103.0),
        "coverage": cov.summary(),
        "results": results,
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }
    print(
        f"==> [MAA {tier}] DONE qual={len(indep_qual)}/{len(chosen_meta)} best={summary['best_score']} ({summary['best_dmg_equiv_pct']}%) med={summary['median_score']} ({summary['median_dmg_equiv_pct']}%) within10%={summary['count_within_10pct']} unseen_not={summary['coverage']['never_evaluated_notable_frac'] * 100:.1f}% ({summary['elapsed_s']}s)",
        flush=True,
    )
    return summary


# --- MAA Campaign progression (Acts 1..6, strictly 0-refund nested) ---


def _screen_camp_worker(job: tuple) -> tuple | None:
    rep, tag, stages, _seed, cache_path = job
    ctx = _init_context(Path(cache_path) if cache_path else None)
    for k, ns in enumerate(stages):
        s = set(ns)
        if len(s) != MAA_CAMP_BUDGETS[k] or (k == 0 and (s & ctx["jewel_nodes"])):
            return None
        if k > 0 and not set(stages[k - 1]).issubset(s):
            return None
        if not maa_opt.audit_attribute_node_hygiene(s, ctx["tg"].adj, ctx["raw_nodes"], root=ctx["root"]).is_clean:
            return None
    a6_attrs = sorted(set(stages[5]) & ctx["attr_nodes"], key=lambda n: (ctx["hop"].get(n, 999), int(n)))
    # Try multiple interleaved str/dex/int travel splits so Acts 1-6 each get a balanced attribute ratio
    best_pair: tuple[int, float, dict[str, str]] = (-1, -1e18, {})
    for pat in (
        ("str", "dex", "str", "str", "int", "str", "dex", "str"),
        ("dex", "str", "str", "int", "dex", "str"),
        ("str", "str", "dex", "str", "int", "str"),
        ("dex", "int", "str", "str", "dex", "str", "int", "str"),
        ("int", "str", "dex", "int", "str", "str"),
        ("str", "int", "dex", "str", "int", "str"),
        ("int", "int", "str", "dex", "str", "int", "str", "str"),
    ):
        tmap = {n: pat[i % len(pat)] for i, n in enumerate(a6_attrs)}
        tot = 0.0
        n_ok = 0
        for s in range(1, 7):
            raw = ctx["pack"]["campaign_stages"]["acts"][f"act_{s}"]
            ids = stages[s - 1]
            r = maa_co.evaluate_campaign_act(
                s,
                ids,
                raw["weapon_base"],
                raw["gear_profile"],
                raw["skill_setup"],
                raw["asc_nodes"],
                travel_map_override={n: tmap[n] for n in ids if n in tmap},
                clear_nodes=ids,
                jewel_loadout=maa_b.build_campaign_jewels(s, ids),
                karui_lesson=ctx["lesson"],
            )
            if r and r.get("legal"):
                tot += float(r["objective"])
                n_ok += 1
            else:
                tot += (float(r["objective"]) - 5.0) if (r and r.get("objective") is not None) else -20.0
        if (n_ok, tot) > (best_pair[0], best_pair[1]):
            best_pair = (n_ok, tot, tmap)
        if n_ok == 6:
            break
    return (best_pair[0], best_pair[1], tag, rep, stages, best_pair[2])


def _polish_camp_worker(job: tuple) -> dict[str, Any]:
    idx, tag, rep, stages, init_tm, _seed, cache_path = job
    t0 = time.perf_counter()
    ctx = _init_context(Path(cache_path) if cache_path else None)
    nots, kss = _reachable_sets(89, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])
    shipped_a6 = set(ctx["base"][6]["nodes"])
    init_a6 = set(stages[5])
    pack = copy.deepcopy(ctx["pack"])
    acts = pack["campaign_stages"]["acts"]
    for s in range(1, 7):
        a = acts[f"act_{s}"]
        ids = sorted(stages[s - 1], key=int)
        a["alloc_nodes"] = ids
        a["travel_allocs"] = {n: init_tm.get(n, "str") for n in ids if n in ctx["attr_nodes"]}
        if "mapping_search" in a:
            a["mapping_search"] = dict(a["mapping_search"], ws1=[], ws2=[])

    for fn in (
        lambda: maa_ps.refine_campaign_loadouts(pack, workers=1),
        lambda: maa_ps.retime_campaign(pack, workers=1, both_sets=False),
    ):
        try:
            fn()
        except _EVAL_ERRS as exc:
            _LOG.debug("MAA optional polish skipped: %s", exc)

    # Local Act 6 branch exchange preserving Act 5 subset
    try:
        a5_set = set(acts["act_5"]["alloc_nodes"])
        a6_set = set(acts["act_6"]["alloc_nodes"])
        a6_row = acts["act_6"]
        a6_tm = dict(a6_row["travel_allocs"])
        r_cur = maa_co.evaluate_campaign_act(
            6,
            sorted(a6_set, key=int),
            a6_row["weapon_base"],
            a6_row["gear_profile"],
            a6_row["skill_setup"],
            a6_row["asc_nodes"],
            travel_map_override=a6_tm,
            clear_nodes=sorted(a6_set, key=int),
            jewel_loadout=maa_b.build_campaign_jewels(6, sorted(a6_set, key=int)),
            karui_lesson=ctx["lesson"],
        )
        cur_obj = float(r_cur["objective"]) if (r_cur and r_cur.get("legal")) else -1e9
        rng_c = random.Random(_seed)
        for _ in range(3):
            cands = ranked_branch_exchanges(
                a6_set,
                root=ctx["root"],
                adj=ctx["adj_camp"],
                targets=ctx["targets"],
                node_weight=ctx["shared_w_camp"],
                protected=a5_set,
                max_hops=10,
                width=8,
                limit=35,
                rng=rng_c,
            )
            best_c, best_obj, best_tm = None, cur_obj, a6_tm
            for cs in cands:
                if len(cs) != MAA_CAMP_BUDGETS[5] or not a5_set.issubset(cs):
                    continue
                if not maa_opt.audit_attribute_node_hygiene(
                    cs, ctx["tg"].adj, ctx["raw_nodes"], root=ctx["root"]
                ).is_clean:
                    continue
                tm_try = maa_ps._complete_travel_map(cs, a6_tm, ctx["eff_nodes"])
                ids_try = sorted(cs, key=int)
                rr = maa_co.evaluate_campaign_act(
                    6,
                    ids_try,
                    a6_row["weapon_base"],
                    a6_row["gear_profile"],
                    a6_row["skill_setup"],
                    a6_row["asc_nodes"],
                    travel_map_override=tm_try,
                    clear_nodes=ids_try,
                    jewel_loadout=maa_b.build_campaign_jewels(6, ids_try),
                    karui_lesson=ctx["lesson"],
                )
                cov.record_full_sim(
                    cs,
                    archetype=tag,
                    dimensions={
                        "weapon_set_split": "campaign",
                        "gear_bases_affixes_runes_anoints": f"{a6_row.get('weapon_base')}|{a6_row.get('gear_profile')}",
                        "support_links": str(a6_row.get("skill_setup")),
                        "ascendancy_paths": ",".join(sorted(a6_row.get("asc_nodes") or ())),
                    },
                    region_sig="a6_polish",
                    sig=canonical_signature(
                        {"b": "maa_camp", "s": 6, "n": sorted(cs, key=int), "tm": sorted(tm_try.items())}
                    ),
                )
                if rr and rr.get("legal") and float(rr["objective"]) > best_obj + 1e-5:
                    best_c, best_obj, best_tm = cs, float(rr["objective"]), tm_try
            if best_c is not None:
                a6_set, cur_obj, a6_tm = best_c, best_obj, best_tm
                a6_row["alloc_nodes"] = sorted(a6_set, key=int)
                a6_row["travel_allocs"] = a6_tm
            else:
                break
    except _EVAL_ERRS as exc:
        _LOG.debug("MAA campaign Act 6 polish skipped: %s", exc)

    all_ok = True
    per_act: dict[str, dict[str, Any]] = {}
    tot_score = 0.0
    a6_tm = dict(acts["act_6"]["travel_allocs"])
    for s in range(1, 7):
        a = acts[f"act_{s}"]
        ids = sorted(a["alloc_nodes"], key=int)
        ns = set(ids)
        if len(ns) != MAA_CAMP_BUDGETS[s - 1] or (s == 1 and (ns & ctx["jewel_nodes"])):
            all_ok = False
            break
        if s > 1 and not set(acts[f"act_{s - 1}"]["alloc_nodes"]).issubset(ns):
            all_ok = False
            break
        if not maa_opt.audit_attribute_node_hygiene(ns, ctx["tg"].adj, ctx["raw_nodes"], root=ctx["root"]).is_clean:
            all_ok = False
            break
        r = maa_co.evaluate_campaign_act(
            s,
            ids,
            a["weapon_base"],
            a["gear_profile"],
            a["skill_setup"],
            a["asc_nodes"],
            travel_map_override={n: a6_tm.get(n, "str") for n in ids if n in ctx["attr_nodes"]},
            clear_nodes=ids,
            jewel_loadout=maa_b.build_campaign_jewels(s, ids),
            karui_lesson=ctx["lesson"],
        )
        if not r or not r.get("legal"):
            all_ok = False
            break
        cov.record_full_sim(
            ns,
            archetype=tag,
            dimensions={
                "weapon_set_split": "campaign",
                "gear_bases_affixes_runes_anoints": f"{a.get('weapon_base')}|{a.get('gear_profile')}",
                "support_links": str(a.get("skill_setup")),
                "ascendancy_paths": ",".join(sorted(a.get("asc_nodes") or ())),
            },
            region_sig=f"a{s}",
            sig=canonical_signature(
                {
                    "b": "maa_camp",
                    "s": s,
                    "n": ids,
                    "tm": sorted((n, a6_tm.get(n, "str")) for n in ids if n in ctx["attr_nodes"]),
                }
            ),
        )
        binfo = ctx["base"][s]
        sc = float(r["objective"])
        dmg_r = sword_dmg_equiv_ratio(s, binfo["score"], sc)
        per_act[str(s)] = {
            "score": round(sc, 5),
            "boss_dps": round(float(r["boss_dps"]), 1),
            "clear_dps": round(float(r["clear_dps"]), 1),
            "dmg_equiv_pct": round(dmg_r * 100.0, 2),
        }
        tot_score += sc

    final_a6 = set(acts["act_6"]["alloc_nodes"])
    return {
        "start_idx": idx,
        "rep": rep,
        "tag": tag,
        "qualified": all_ok,
        "total_score": round(tot_score, 5) if all_ok else None,
        "per_act": per_act,
        "init_a6_sym_diff": len(init_a6 ^ shipped_a6),
        "final_a6_sym_diff": len(final_a6 ^ shipped_a6),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "act_nodes": {str(s): acts[f"act_{s}"]["alloc_nodes"] for s in range(1, 7)} if all_ok else None,
        "coverage": cov.to_dict(),
    }


def search_maa_campaign(
    *,
    workers: int,
    n_starts: int,
    camp_reps: int,
    seed: int,
    cache_path: Path,
    checkpoint_path: Path,
    resume: bool,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ctx = _init_context(cache_path)
    nots, kss = _reachable_sets(89, ctx)
    cov = CoverageTracker(nots, kss, ctx["node_names"])

    run_cfg_digest = canonical_signature(
        {
            "b": "maa_camp",
            "n_starts": n_starts,
            "camp_reps": camp_reps,
            "seed": seed,
            "inc": {s: round(float(ctx["base"][s]["score"]), 6) for s in range(1, 7)},
        }
    )[:20]
    results: list[dict[str, Any]] = []
    done_idxs: set[int] = set()
    chosen_meta: list[list[Any]] | None = None
    if resume:
        ck = load_checkpoint(checkpoint_path, expected_run_config_digest=run_cfg_digest)
        if ck and ck.get("stage") == "campaign":
            results = list(ck.get("results") or ())
            done_idxs = {int(r["start_idx"]) for r in results}
            chosen_meta = ck.get("chosen_meta")
            if ck.get("coverage"):
                cov.merge(ck["coverage"])

    mp_ctx = mp.get_context("fork")
    if chosen_meta is None:
        raw = generate_fresh_trees(
            ctx["root"],
            ctx["adj_camp"],
            ctx["feats_camp"],
            ctx["eff_nodes"],
            ctx["attr_nodes"],
            ctx["jewel_nodes"],
            MAA_CAMP_BUDGETS,
            seed=seed + 5555,
            reps=camp_reps,
            cache_dir=cache_path.parent,
            forbid_jewel_first=True,
        )
        seen: set[frozenset[str]] = set()
        jobs = []
        for rep, tag, stages in raw:
            key = frozenset(stages[5])
            if key in seen:
                continue
            seen.add(key)
            jobs.append((rep, tag, stages, seed + 6666 + rep, str(cache_path)))
        with ProcessPoolExecutor(max_workers=workers, mp_context=mp_ctx) as ex:
            screened = [x for x in ex.map(_screen_camp_worker, jobs, chunksize=4) if x is not None]
        cov.prescreen_evals += len(screened)
        cands_div = [(x[0] * 100.0 + x[1], x[2], frozenset(x[4][5]), x) for x in screened]
        chosen = select_diverse_starts(cands_div, k=n_starts, min_sym_diff=16, per_tag_quota=1)
        chosen_meta = [list(item[3]) for item in chosen]
        print(
            f"[MAA CAMP] fresh={len(raw)} unique_a6={len(jobs)} screened={len(screened)} chosen={len(chosen_meta)} ({time.perf_counter() - t0:.1f}s)",
            flush=True,
        )
        save_checkpoint(
            checkpoint_path,
            {"stage": "campaign", "chosen_meta": chosen_meta, "results": results, "coverage": cov.to_dict()},
            run_config_digest=run_cfg_digest,
        )

    pjobs = []
    for idx, m in enumerate(chosen_meta):
        if idx in done_idxs:
            continue
        _, _, tag, rep, stages, init_tm = m
        pjobs.append((idx, tag, rep, stages, init_tm, seed + 7771 + idx, str(cache_path)))

    if pjobs:
        with ProcessPoolExecutor(max_workers=min(workers, len(pjobs)), mp_context=mp_ctx) as ex:
            futs = [ex.submit(_polish_camp_worker, pj) for pj in pjobs]
            for fut in as_completed(futs):
                r = fut.result()
                cdict = r.pop("coverage", None)
                if cdict:
                    cov.merge(cdict)
                results.append(r)
                if len(results) % 6 == 0 or len(results) == len(chosen_meta):
                    save_checkpoint(
                        checkpoint_path,
                        {
                            "stage": "campaign",
                            "chosen_meta": chosen_meta,
                            "results": results,
                            "coverage": cov.to_dict(),
                        },
                        run_config_digest=run_cfg_digest,
                    )
                    qn = [x for x in results if x["qualified"]]
                    bt = max((x["total_score"] for x in qn), default=0.0)
                    print(
                        f"  [MAA CAMP] {len(results)}/{len(chosen_meta)} qual={len(qn)} best_tot={bt:.5f}", flush=True
                    )

    qual = [x for x in results if x["qualified"]]
    per_act_summary: dict[str, dict[str, Any]] = {}
    for s in range(1, 7):
        sk = str(s)
        binfo = ctx["base"][s]
        scs = sorted([x["per_act"][sk]["score"] for x in qual], reverse=True)
        rats = sorted([x["per_act"][sk]["dmg_equiv_pct"] for x in qual], reverse=True)
        per_act_summary[sk] = {
            "build": "maa",
            "stage": s,
            "name": f"Act {s}",
            "shipped": binfo,
            "n_starts": len(chosen_meta),
            "n_qualified": len(qual),
            "best_score": scs[0] if scs else None,
            "best_dmg_equiv_pct": rats[0] if rats else None,
            "median_score": round(statistics.median(scs), 5) if scs else None,
            "median_dmg_equiv_pct": round(statistics.median(rats), 2) if rats else None,
            "count_within_10pct": sum(1 for r in rats if r >= 90.0),
            "count_beats_shipped": sum(1 for sc in scs if sc > binfo["score"] + 1e-6),
            "count_beats_3pct": sum(1 for r in rats if r > 103.0),
        }
        print(
            f"==> [MAA Act {s}] qual={len(qual)}/{len(chosen_meta)} best={per_act_summary[sk]['best_score']} ({per_act_summary[sk]['best_dmg_equiv_pct']}%) med={per_act_summary[sk]['median_score']} ({per_act_summary[sk]['median_dmg_equiv_pct']}%) within10%={per_act_summary[sk]['count_within_10pct']}",
            flush=True,
        )
    return {
        "build": "maa",
        "stage": "campaign",
        "n_starts": len(chosen_meta),
        "n_qualified": len(qual),
        "per_act": per_act_summary,
        "coverage": cov.summary(),
        "results": results,
        "elapsed_s": round(time.perf_counter() - t0, 1),
    }


def calibrate_maa_prescreen(n_per_tier: int = 16, screen_states: int = 24, seed: int = 4343) -> dict[str, Any]:
    """Compare reduced-state Impale pre-screen against full impale_max_states=160 on Early and Late."""
    ctx = _init_context()
    rng = random.Random(seed)
    report: dict[str, Any] = {}
    for tier in ("early", "late"):
        stage_idx = 7 + TIERS.index(tier)
        row0 = dict(ctx["pack"][tier], search_evidence={})
        w1 = set(row0["weapon_set_1_nodes"])
        w2 = set(row0["weapon_set_2_nodes"])
        shared = set(row0["alloc_nodes"]) - w2
        anchors = {nb for u in (w1 | w2) for nb in ctx["tg"].adj.get(u, ()) if nb in shared}
        sub_adj = {u: set(ctx["adj_end"].get(u, ())) - w1 - w2 for u in ctx["adj_end"] if u not in w1 and u not in w2}
        cands = [shared] + large_neighborhood_moves(
            shared,
            root=ctx["root"],
            adj=sub_adj,
            targets=ctx["targets"] & set(sub_adj),
            attr_nodes=ctx["attr_nodes"],
            node_weight=ctx["shared_w_end"],
            protected=anchors,
            rng=rng,
            max_hops=8,
            width=6,
            limit=n_per_tier - 1,
        )
        pairs = []
        for cs in cands[:n_per_tier]:
            if len(cs) != len(shared) or not maa_ps._is_valid_endgame_split(
                cs, w1, w2, ctx["root"], ctx["tg"].adj, ctx["raw_nodes"]
            ):
                continue
            tr = dict(row0, alloc_nodes=sorted(cs | w2, key=int))
            tr["travel_allocs"] = maa_ps._complete_travel_map(cs | w1 | w2, row0["travel_allocs"], ctx["eff_nodes"])
            _, ss = _eval_and_repair(ctx, None, stage_idx, tier, tr, impale_states=screen_states)
            _, sf = _eval_and_repair(ctx, None, stage_idx, tier, tr, impale_states=160)
            if ss and sf:
                pairs.append((ss, sf))
        if not pairs:
            continue
        diffs = [abs(sf["score"] - ss["score"]) for ss, sf in pairs]
        full_ord = sorted(range(len(pairs)), key=lambda i: -pairs[i][1]["score"])
        top_q = {i for i in full_ord[: max(1, len(pairs) // 4)] if pairs[i][1]["ok"]}
        scr_ord = sorted(range(len(pairs)), key=lambda i: -pairs[i][0]["score"])
        keep_half = set(scr_ord[: max(1, len(pairs) // 2)])
        fn = len(top_q - keep_half)
        report[tier] = {
            "screen_states": screen_states,
            "n_compared": len(pairs),
            "mean_abs_score_diff": round(statistics.mean(diffs), 6),
            "max_abs_score_diff": round(max(diffs), 6),
            "top_quartile_qual": len(top_q),
            "dropped_by_screen_top50": fn,
            "false_negative_rate": round(fn / max(1, len(top_q)), 4),
        }
    return report
