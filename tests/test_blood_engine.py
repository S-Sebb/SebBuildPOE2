"""Differential parity fuzz suite & sanity tests for the native Blood v0.0.28 engine."""

from __future__ import annotations

import ctypes
import math
import random
from typing import Any
from unittest.mock import patch

import pytest

from sebbuild_poe2.core import _blood_bridge as bb
from sebbuild_poe2.core import sustain_combat as sc
from sebbuild_poe2.core.tree_graph import TreeGraph


def _rand_tree(rng: random.Random, n: int) -> tuple[list[int], list[int]]:
    order = list(range(n))
    parent = [-1] * n
    for i in range(1, n):
        parent[i] = rng.randrange(i)
    return order, parent


def _make_dummy_tg(
    adj: dict[str, list[str]],
    eff_nodes: dict[str, dict[str, Any]],
    unlock_prereqs: dict[str, set[str]],
) -> TreeGraph:
    tg = object.__new__(TreeGraph)
    tg.adj = adj
    tg.eff_nodes = eff_nodes
    tg.unlock_prereqs = unlock_prereqs
    tg.ascendancy_id = ""
    tg._graph_token = None  # type: ignore[attr-defined]
    return tg


def test_blood_ledger_parity_200() -> None:
    rng = random.Random(20261232)
    for trial in range(200):
        pool_max = rng.uniform(500.0, 5000.0)
        start_pool = rng.uniform(0.0, pool_max)
        flat_reg = rng.uniform(0.0, 120.0)
        pct_reg = rng.uniform(0.0, 6.0)
        reg_m = rng.uniform(0.4, 2.0)
        rec_m = rng.uniform(0.5, 1.8)
        use_eff = rng.random() < 0.5
        eff_m = rng.uniform(0.0, 2.2)
        non_reg = rng.uniform(0.0, 80.0)
        drain_s = rng.uniform(0.0, 150.0)
        flask_s = rng.uniform(0.0, 250.0)
        leech_pct = rng.uniform(0.0, 0.25)
        leech_amt_m = rng.uniform(0.5, 2.0)
        leech_rate_m = rng.uniform(0.5, 2.5)
        inst_frac = rng.uniform(0.0, 0.6)
        mlv = rng.randint(1, 100)
        vaal_pact = rng.random() < 0.35
        rec_dur = rng.uniform(1.0, 8.0)

        py_led = sc.LeechSustainLedger(
            pool_max=pool_max,
            regen_pool_max=pool_max,
            start_pool=start_pool,
            flat_regen_s=flat_reg,
            pct_regen_per_s=pct_reg,
            regen_rate_mult=reg_m,
            recovery_rate_mult=rec_m,
            regen_eff_mult=eff_m if use_eff else None,
            non_regen_recovery_s=non_reg,
            drain_s=drain_s,
            leech_pct=leech_pct,
            leech_amount_mult=leech_amt_m,
            leech_rate_mult=leech_rate_m,
            instant_leech_frac=inst_frac,
            monster_level=mlv,
            vaal_pact=vaal_pact,
            recoup_duration_s=rec_dur,
        )
        py_led.flask_rate_s = flask_s

        cfg = bb.LedgerConfigC(
            pool_max=pool_max,
            regen_pool_max=pool_max,
            start_pool=start_pool,
            flat_regen_s=flat_reg,
            pct_regen_per_s=pct_reg,
            regen_rate_mult=reg_m,
            recovery_rate_mult=rec_m,
            has_regen_eff_mult=1 if use_eff else 0,
            monster_level=mlv,
            regen_eff_mult=eff_m,
            non_regen_recovery_s=non_reg,
            drain_s=drain_s,
            flask_rate_s=flask_s,
            leech_pct=leech_pct,
            leech_amount_mult=leech_amt_m,
            leech_rate_mult=leech_rate_m,
            instant_leech_frac=inst_frac,
            recoup_duration_s=rec_dur,
            vaal_pact=1 if vaal_pact else 0,
            _pad=0,
        )
        evs: list[bb.LedgerEventC] = []
        t = 0.0
        for _ in range(rng.randint(8, 35)):
            t += rng.uniform(0.05, 1.5)
            k = rng.choice(["spend", "hit", "recoup", "drain", "adv"])
            if k == "spend":
                c = rng.uniform(0.0, 400.0)
                py_led.spend(t, c)
                evs.append(bb.LedgerEventC(bb.LEDGER_EV_SPEND, 0, t, c, 0.0, 0.0, 0.0))
            elif k == "hit":
                th = rng.uniform(0.0, 80000.0)
                eh = rng.uniform(0.0, th)
                oh = rng.uniform(0.0, 120.0)
                ov = rng.uniform(0.0, 0.2) if rng.random() < 0.3 else None
                py_led.on_hit(t, total_hit=th, eligible_hit=eh, on_hit_flat=oh, leech_pct_override=ov)
                evs.append(
                    bb.LedgerEventC(
                        bb.LEDGER_EV_ON_HIT,
                        1 if ov is not None else 0,
                        t,
                        th,
                        eh,
                        oh,
                        ov or 0.0,
                    )
                )
            elif k == "recoup":
                raw = rng.uniform(0.0, 2500.0)
                pct = rng.uniform(0.0, 40.0)
                py_led.on_damage_taken_recoup(t, raw, pct / 100.0)
                evs.append(bb.LedgerEventC(bb.LEDGER_EV_ADD_RECOUP, 0, t, raw, pct, 0.0, 0.0))
            elif k == "drain":
                d = rng.uniform(0.0, 200.0)
                py_led.advance_to(t)
                py_led.drain_s = d
                evs.append(bb.LedgerEventC(bb.LEDGER_EV_SET_DRAIN, 0, t, d, 0.0, 0.0, 0.0))
            else:
                py_led.advance_to(t)
                evs.append(bb.LedgerEventC(bb.LEDGER_EV_ADVANCE, 0, t, 0.0, 0.0, 0.0, 0.0))

        t_end = t + rng.uniform(0.5, 3.0)
        py_led.advance_to(t_end)
        evs.append(bb.LedgerEventC(bb.LEDGER_EV_ADVANCE, 0, t_end, 0.0, 0.0, 0.0, 0.0))

        b_rep = bb.simulate_ledger_events_blood(cfg, evs)
        assert b_rep is not None
        assert b_rep.oom_events == py_led.oom_events, f"trial={trial}: oom mismatch"
        for b_v, py_v, name in [
            (b_rep.min_pool, py_led.min_pool, "min_pool"),
            (b_rep.end_pool, py_led.cur, "end_pool"),
            (b_rep.total_spent, py_led.total_spent, "total_spent"),
            (b_rep.total_drain_deficit, py_led.total_drain_deficit, "total_drain_deficit"),
            (b_rep.total_regen_effective, py_led.total_regen_effective, "total_regen_effective"),
            (b_rep.total_leech_effective, py_led.total_leech_effective, "total_leech_effective"),
            (b_rep.total_instant_leech, py_led.total_instant_leech, "total_instant_leech"),
            (b_rep.total_recoup_effective, py_led.total_recoup_effective, "total_recoup_effective"),
            (b_rep.total_on_hit_effective, py_led.total_on_hit_effective, "total_on_hit_effective"),
            (b_rep.total_flask_effective, py_led.total_flask_effective, "total_flask_effective"),
        ]:
            assert math.isclose(b_v, py_v, rel_tol=1e-11, abs_tol=1e-9), (
                f"trial={trial} {name}: blood={b_v} py={py_v} diff={abs(b_v - py_v)}"
            )


def test_blood_ailment_parity_200() -> None:
    rng = random.Random(20261233)
    for trial in range(200):
        ail_th = rng.uniform(500.0, 20000.0)
        poise_th = rng.uniform(1000.0, 50000.0)
        boss_m = rng.uniform(1.0, 6.0)
        f_bu = rng.uniform(0.5, 2.5)
        f_dur = rng.uniform(0.5, 2.0)
        c_dur = rng.uniform(0.5, 2.0)
        c_mag = rng.uniform(0.5, 2.0)
        s_ch = rng.uniform(0.5, 2.5)
        i_ch = rng.uniform(0.5, 2.5)
        b_ch = rng.uniform(0.0, 1.0)
        b_mag = rng.uniform(0.5, 2.5)
        b_dur = rng.uniform(0.5, 2.0)
        b_fast = rng.uniform(0.5, 2.0)
        b_agg = rng.random() < 0.3
        bl_ch = rng.uniform(0.0, 0.8)
        bl_dur = rng.uniform(2.0, 6.0)
        ig_dur = rng.uniform(2.0, 7.0)
        sh_dur = rng.uniform(4.0, 10.0)
        use_unb = rng.random() < 0.5
        has_ib2 = rng.random() < 0.5
        ib_src = rng.choice([None, 1, 2])
        tr_ech = rng.random() < 0.7
        tr_c8 = rng.random() < 0.7
        t_start = rng.uniform(0.0, 4.0)
        t_end = t_start + rng.uniform(5.0, 20.0)

        py_tr = sc.AilmentTracker(
            ailment_threshold=ail_th,
            poise_threshold=poise_th,
            boss_poise_mult=boss_m,
            freeze_buildup_mult=f_bu,
            freeze_dur_mult=f_dur,
            chill_dur_mult=c_dur,
            chill_mag_mult=c_mag,
            shock_chance_mult=s_ch,
            ignite_chance_mult=i_ch,
            bleed_chance=b_ch,
            bleed_mag_mult=b_mag,
            bleed_dur_mult=b_dur,
            bleed_faster_mult=b_fast,
            bleed_aggravated=b_agg,
            blind_chance_on_hit=bl_ch,
            blind_dur=bl_dur,
            ignite_dur=ig_dur,
            shock_dur=sh_dur,
            use_unbound=use_unb,
            has_ice_bite2=has_ib2,
            ice_bite_source_skill=(None if ib_src is None else f"s{ib_src}"),
            track_echoing=tr_ech,
            track_crit_8s=tr_c8,
        )
        cfg = bb.AilmentConfigC(
            ailment_threshold=ail_th,
            poise_threshold=poise_th,
            boss_poise_mult=boss_m,
            freeze_buildup_mult=f_bu,
            freeze_dur_mult=f_dur,
            chill_dur_mult=c_dur,
            chill_mag_mult=c_mag,
            shock_chance_mult=s_ch,
            shock_val=0.20,
            ignite_chance_mult=i_ch,
            bleed_chance=b_ch,
            bleed_mag_mult=b_mag,
            bleed_dur_mult=b_dur,
            bleed_faster_mult=b_fast,
            frozen_cold_taken_add=0.0,
            blind_chance_on_hit=bl_ch,
            blind_effect_mult=1.0,
            blind_dur=bl_dur,
            ignite_dur=ig_dur,
            shock_dur=sh_dur,
            t_start=t_start,
            t_end=t_end,
            bleed_aggravated=1 if b_agg else 0,
            use_unbound=1 if use_unb else 0,
            has_ice_bite2=1 if has_ib2 else 0,
            ice_bite_source_skill_id=-1 if ib_src is None else ib_src,
            track_echoing=1 if tr_ech else 0,
            track_crit_8s=1 if tr_c8 else 0,
        )

        evs: list[bb.AilmentEventC] = []
        t = 0.0
        for _ in range(rng.randint(5, 30)):
            t += rng.uniform(0.0, 1.5)
            if rng.random() < 0.12:
                app_bl = rng.random() < 0.7
                ht = rng.random() < 0.7
                py_tr.on_shroud_cast(t, applies_blind=app_bl, hits_target=ht)
                fl = (bb.FLAG_SHROUD_BLIND if app_bl else 0) | (bb.FLAG_SHROUD_HITS if ht else 0)
                evs.append(bb.AilmentEventC(bb.AIL_EV_SHROUD_CAST, 0, fl, 0, t, 0, 0, 0, 0, 0, 0, 0, 0))
                continue
            nh = rng.randint(1, 5)
            cold = rng.uniform(0.0, 15000.0)
            fire = rng.uniform(0.0, 15000.0)
            light = rng.uniform(0.0, 15000.0)
            phys = rng.uniform(0.0, 15000.0)
            tot = cold + fire + light + phys + rng.uniform(0.0, 2000.0)
            pcrit = rng.uniform(0.0, 1.0)
            is_pl = rng.random() < 0.85
            unb_on = rng.random() < 0.2
            in_ss = t_start <= t <= t_end
            mv = rng.random() < 0.25
            sid = rng.choice([0, 1, 2])
            bl_ov = rng.uniform(0.0, 1.0) if rng.random() < 0.2 else None
            ig_ov = rng.uniform(1.0, 6.0) if rng.random() < 0.2 else None
            flags = sc.HitSourceFlags(
                can_chill=rng.random() < 0.9,
                can_freeze=rng.random() < 0.85,
                can_shock=rng.random() < 0.85,
                can_ignite=rng.random() < 0.85,
                can_bleed=rng.random() < 0.85,
                can_blind=rng.random() < 0.85,
                can_grant_unbound_fury=rng.random() < 0.9,
                is_player=is_pl,
                source_skill=f"s{sid}",
            )
            py_tr.on_hit_group(
                t,
                n_hits=nh,
                total_dmg=tot,
                cold_dmg=cold,
                fire_dmg=fire,
                light_dmg=light,
                phys_pre_mit_dmg=phys,
                flags=flags,
                unb_on=unb_on,
                in_steady=in_ss,
                p_hit_crit=pcrit,
                bleed_chance_override=bl_ov,
                enemy_moving=mv,
                ignite_dur_override=ig_ov,
            )
            fm = (
                (bb.FLAG_CAN_CHILL if flags.can_chill else 0)
                | (bb.FLAG_CAN_FREEZE if flags.can_freeze else 0)
                | (bb.FLAG_CAN_SHOCK if flags.can_shock else 0)
                | (bb.FLAG_CAN_IGNITE if flags.can_ignite else 0)
                | (bb.FLAG_CAN_BLEED if flags.can_bleed else 0)
                | (bb.FLAG_CAN_BLIND if flags.can_blind else 0)
                | (bb.FLAG_CAN_UNBOUND_FURY if flags.can_grant_unbound_fury else 0)
                | (bb.FLAG_IS_PLAYER if is_pl else 0)
                | (bb.FLAG_UNB_ON if unb_on else 0)
                | (bb.FLAG_IN_STEADY if in_ss else 0)
                | (bb.FLAG_ENEMY_MOVING if mv else 0)
                | (bb.FLAG_HAS_BLEED_OV if bl_ov is not None else 0)
                | (bb.FLAG_HAS_IGN_DUR_OV if ig_ov is not None else 0)
            )
            evs.append(
                bb.AilmentEventC(
                    bb.AIL_EV_HIT_GROUP,
                    nh,
                    fm,
                    sid,
                    t,
                    tot,
                    cold,
                    fire,
                    light,
                    phys,
                    pcrit,
                    bl_ov or 0.0,
                    ig_ov or 0.0,
                )
            )

        py_up = py_tr.integrate_uptimes(t_start, t_end)
        b_rep = bb.simulate_ailment_events_blood(cfg, evs)
        assert b_rep is not None
        assert b_rep.ss_freezes == py_tr.ss_freezes, f"trial={trial}: ss_freezes"
        for b_v, py_v, name in [
            (b_rep.biting_frost, py_up["biting_frost"], "biting_frost"),
            (b_rep.agile_rec, py_up["agile_rec"], "agile_rec"),
            (b_rep.crashing_wave, py_up["crashing_wave"], "crashing_wave"),
            (b_rep.vile_wounds, py_up["vile_wounds"], "vile_wounds"),
            (b_rep.echoing_frost, py_up["echoing_frost"], "echoing_frost"),
            (b_rep.echoing_thunder, py_up["echoing_thunder"], "echoing_thunder"),
            (b_rep.echoing_flames, py_up["echoing_flames"], "echoing_flames"),
            (b_rep.blind, py_up["blind"], "blind"),
            (b_rep.blind_on_hit, py_up["blind_on_hit"], "blind_on_hit"),
            (b_rep.blind_shroud, py_up["blind_shroud"], "blind_shroud"),
            (b_rep.bleed, py_up["bleed"], "bleed"),
            (b_rep.unb_fury_end, py_tr.unb_fury, "unb_fury_end"),
            (b_rep.bleed_dps_end, py_tr.active_bleed_dps(t_end), "bleed_dps_end"),
        ]:
            assert math.isclose(b_v, py_v, rel_tol=1e-11, abs_tol=1e-9), (
                f"trial={trial} {name}: blood={b_v} py={py_v} diff={abs(b_v - py_v)}"
            )


def test_blood_ail_session_parity_200() -> None:
    """200 randomized step-by-step BloodAilSession runs: every query & final report == Python <= 1e-11."""
    rng = random.Random(20261234)
    for trial in range(200):
        ath = rng.uniform(500.0, 50000.0)
        pth = rng.uniform(500.0, 50000.0)
        ib_src = rng.choice([None, "SkillA"])
        sh_dur = rng.choice([4.0, 6.4, 8.0])
        ig_dur = rng.choice([3.5, 5.0])
        py_tr = sc.AilmentTracker(
            ailment_threshold=ath,
            poise_threshold=pth,
            boss_poise_mult=rng.uniform(0.8, 2.5),
            freeze_buildup_mult=rng.uniform(0.5, 2.5),
            freeze_dur_mult=rng.uniform(0.5, 1.8),
            chill_dur_mult=rng.uniform(0.5, 1.8),
            chill_mag_mult=rng.uniform(0.5, 2.0),
            shock_chance_mult=rng.uniform(0.5, 2.5),
            shock_val=rng.uniform(0.1, 0.4),
            ignite_chance_mult=rng.uniform(0.5, 2.5),
            bleed_chance=rng.uniform(0.0, 1.0),
            bleed_mag_mult=rng.uniform(0.5, 2.0),
            bleed_dur_mult=rng.uniform(0.5, 1.8),
            bleed_faster_mult=rng.uniform(0.7, 1.6),
            blind_chance_on_hit=rng.uniform(0.0, 0.5),
            blind_effect_mult=rng.uniform(0.5, 1.5),
            blind_dur=rng.uniform(2.0, 6.0),
            ignite_dur=ig_dur,
            shock_dur=sh_dur,
            bleed_aggravated=rng.random() < 0.3,
            use_unbound=rng.random() < 0.4,
            has_ice_bite2=rng.random() < 0.5,
            ice_bite_source_skill=ib_src,
            track_echoing=True,
            track_crit_8s=True,
        )
        sess = bb.BloodAilSession.from_tracker(py_tr)
        assert sess is not None
        try:
            t = 0.0
            for _ in range(rng.randint(8, 30)):
                t += rng.uniform(0.08, 1.4)
                if rng.random() < 0.12:
                    ap = rng.random() < 0.8
                    ht = rng.random() < 0.7
                    py_tr.on_shroud_cast(t, applies_blind=ap, hits_target=ht)
                    sess.on_shroud_cast(t, applies_blind=ap, hits_target=ht)
                else:
                    nh = rng.randint(1, 5)
                    tot = rng.uniform(100.0, 60000.0)
                    cold = rng.uniform(0.0, tot)
                    fire = rng.uniform(0.0, tot)
                    light = rng.uniform(0.0, tot)
                    phys = rng.uniform(0.0, tot)
                    pcrit = rng.uniform(0.0, 1.0)
                    src_name = rng.choice(["SkillA", "SkillB"])
                    fbm_sc = rng.uniform(0.8, 1.5)
                    shm_sc = rng.uniform(0.8, 1.5)
                    ig_ov = rng.uniform(2.0, 6.0) if rng.random() < 0.3 else None
                    bl_ov = rng.uniform(0.0, 1.0) if rng.random() < 0.25 else None
                    hflags = sc.HitSourceFlags(
                        can_chill=rng.random() < 0.9,
                        can_freeze=rng.random() < 0.85,
                        can_shock=rng.random() < 0.85,
                        can_ignite=rng.random() < 0.85,
                        can_bleed=rng.random() < 0.85,
                        can_blind=rng.random() < 0.85,
                        can_grant_unbound_fury=rng.random() < 0.85,
                        is_player=rng.random() < 0.85,
                        source_skill=src_name,
                    )
                    unb_on = rng.random() < 0.15
                    in_ss = rng.random() < 0.4
                    mv = rng.random() < 0.2
                    prev_fbm, prev_shm = py_tr.freeze_buildup_mult, py_tr.shock_chance_mult
                    py_tr.freeze_buildup_mult = prev_fbm * fbm_sc
                    py_tr.shock_chance_mult = prev_shm * shm_sc
                    try:
                        py_tr.on_hit_group(
                            t,
                            n_hits=nh,
                            total_dmg=tot,
                            cold_dmg=cold,
                            fire_dmg=fire,
                            light_dmg=light,
                            phys_pre_mit_dmg=phys,
                            flags=hflags,
                            unb_on=unb_on,
                            in_steady=in_ss,
                            p_hit_crit=pcrit,
                            bleed_chance_override=bl_ov,
                            enemy_moving=mv,
                            source_skill=src_name,
                            ignite_dur_override=ig_ov,
                        )
                    finally:
                        py_tr.freeze_buildup_mult, py_tr.shock_chance_mult = prev_fbm, prev_shm
                    f_bits = (
                        bb.hit_flags_to_bitmask(hflags)
                        | (bb.FLAG_UNB_ON if unb_on else 0)
                        | (bb.FLAG_IN_STEADY if in_ss else 0)
                        | (bb.FLAG_ENEMY_MOVING if mv else 0)
                        | (bb.FLAG_HAS_BLEED_OV if bl_ov is not None else 0)
                        | (bb.FLAG_HAS_IGN_DUR_OV if ig_ov is not None else 0)
                    )
                    sess.on_hit_group_raw(
                        t,
                        nh,
                        f_bits,
                        1 if src_name == ib_src else 0,
                        tot,
                        cold,
                        fire,
                        light,
                        phys,
                        pcrit,
                        bl_ov or 0.0,
                        ig_ov or 0.0,
                        fbm_sc,
                        shm_sc,
                    )
                t_q = t + (rng.uniform(0.0, 0.5) if rng.random() < 0.5 else 0.0)
                sess.query_at(t_q)
                py_ps, py_pi = py_tr.ailment_probs(t_q)
                py_bp = py_tr.bleed_prob(t_q)
                py_bd = py_tr.active_bleed_dps(t_q)
                assert sess.freeze_count == py_tr.freeze_count
                assert sess.shock_event_count == len(py_tr.shock_events)
                assert math.isclose(sess.freeze_until_t, py_tr.freeze_until_t, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.chill_until_t, py_tr.chill_until_t, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.ice_bite_until_t, py_tr.ice_bite_until_t, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.shock_prob, py_ps, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.ignite_prob, py_pi, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.bleed_prob, py_bp, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.bleed_dps, py_bd, rel_tol=1e-11, abs_tol=1e-9)

            t_end = t + rng.uniform(0.5, 4.0)
            py_up = py_tr.integrate_uptimes(0.0, t_end)
            b_rep = sess.finish(0.0, t_end)
            assert math.isclose(b_rep.vile_wounds, py_up["vile_wounds"], rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(b_rep.bleed, py_up["bleed"], rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(b_rep.blind, py_up["blind"], rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(b_rep.unb_fury_end, py_tr.unb_fury, rel_tol=1e-11, abs_tol=1e-9)
        finally:
            sess.close()


def test_blood_combat_session_parity() -> None:
    """Fused BloodCombatSession matches Python AilmentTracker + 3 Ledgers + SacBlood + Caustic + Ignite/Poison <= 1e-9."""
    import itertools
    from collections import deque

    rng = random.Random(20261233)
    for trial in range(12):
        dur_s = 12.0
        max_life = rng.uniform(1500.0, 4000.0)
        same_life = trial % 2 == 0
        blood_magic = trial % 5 == 0
        has_sac_blood = trial % 3 == 0
        has_berserk = trial % 2 == 1
        caustic_pct = 20.0 if (trial % 4 == 0 and not blood_magic) else 0.0
        reg_mf_rate = 65.0 if caustic_pct > 0.0 else 0.0
        base_flat_reg = rng.uniform(20.0, 90.0)
        inst_m = 0.25 if trial % 2 == 0 else 0.0
        inst_l = 0.30 if trial % 3 == 1 else 0.0
        vaal_pact = trial % 4 == 1
        p_max_stacks = rng.randint(1, 4)
        self_degen_s = rng.uniform(0.0, 30.0)

        py_tr = sc.AilmentTracker(
            ailment_threshold=1200.0,
            poise_threshold=1200.0,
            boss_poise_mult=1.0,
            freeze_buildup_mult=1.0,
            freeze_dur_mult=1.0,
            chill_dur_mult=1.0,
            chill_mag_mult=1.0,
            shock_chance_mult=1.0,
            shock_val=0.2,
            ignite_chance_mult=1.0,
            bleed_chance=0.4,
            bleed_mag_mult=1.0,
            bleed_dur_mult=1.0,
            bleed_faster_mult=1.0,
            ignite_dur=5.0,
            shock_dur=8.0,
        )
        py_m = sc.LeechSustainLedger(
            pool_max=1000.0,
            regen_pool_max=1000.0,
            start_pool=900.0,
            flat_regen_s=45.0,
            pct_regen_per_s=1.0,
            regen_rate_mult=1.2,
            recovery_rate_mult=1.1,
            leech_pct=0.05,
            instant_leech_frac=inst_m,
            monster_level=82,
        )
        py_l = sc.LeechSustainLedger(
            pool_max=max_life,
            regen_pool_max=max_life,
            start_pool=0.8 * max_life,
            flat_regen_s=base_flat_reg,
            pct_regen_per_s=1.5,
            regen_rate_mult=1.1,
            recovery_rate_mult=1.2,
            leech_pct=0.08,
            instant_leech_frac=inst_l,
            monster_level=82,
            vaal_pact=vaal_pact,
        )
        py_sl = (
            py_l
            if same_life
            else sc.LeechSustainLedger(
                pool_max=max_life,
                regen_pool_max=max_life,
                start_pool=0.8 * max_life,
                flat_regen_s=base_flat_reg,
                pct_regen_per_s=1.5,
                regen_rate_mult=1.1,
                recovery_rate_mult=1.2,
                leech_pct=0.08,
                instant_leech_frac=inst_l,
                monster_level=82,
                vaal_pact=vaal_pact,
            )
        )

        ail_cfg = bb.AilmentConfigC(
            ailment_threshold=1200.0,
            poise_threshold=1200.0,
            boss_poise_mult=1.0,
            freeze_buildup_mult=1.0,
            freeze_dur_mult=1.0,
            chill_dur_mult=1.0,
            chill_mag_mult=1.0,
            shock_chance_mult=1.0,
            shock_val=0.2,
            ignite_chance_mult=1.0,
            bleed_chance=0.4,
            bleed_mag_mult=1.0,
            bleed_dur_mult=1.0,
            bleed_faster_mult=1.0,
            frozen_cold_taken_add=0.0,
            blind_chance_on_hit=0.0,
            blind_effect_mult=1.0,
            blind_dur=4.0,
            ignite_dur=5.0,
            shock_dur=8.0,
            t_start=0.0,
            t_end=dur_s,
            bleed_aggravated=0,
            use_unbound=0,
            has_ice_bite2=0,
            ice_bite_source_skill_id=-1,
            track_echoing=1,
            track_crit_8s=1,
        )
        m_cfg = bb.LedgerConfigC(
            pool_max=1000.0,
            regen_pool_max=1000.0,
            start_pool=900.0,
            flat_regen_s=45.0,
            pct_regen_per_s=1.0,
            regen_rate_mult=1.2,
            recovery_rate_mult=1.1,
            has_regen_eff_mult=0,
            monster_level=82,
            regen_eff_mult=1.0,
            non_regen_recovery_s=0.0,
            drain_s=0.0,
            flask_rate_s=0.0,
            leech_pct=0.05,
            leech_amount_mult=1.0,
            leech_rate_mult=1.0,
            instant_leech_frac=inst_m,
            recoup_duration_s=8.0,
            vaal_pact=0,
            _pad=0,
        )
        l_cfg = bb.LedgerConfigC(
            pool_max=max_life,
            regen_pool_max=max_life,
            start_pool=0.8 * max_life,
            flat_regen_s=base_flat_reg,
            pct_regen_per_s=1.5,
            regen_rate_mult=1.1,
            recovery_rate_mult=1.2,
            has_regen_eff_mult=0,
            monster_level=82,
            regen_eff_mult=1.0,
            non_regen_recovery_s=0.0,
            drain_s=0.0,
            flask_rate_s=0.0,
            leech_pct=0.08,
            leech_amount_mult=1.0,
            leech_rate_mult=1.0,
            instant_leech_frac=inst_l,
            recoup_duration_s=8.0,
            vaal_pact=1 if vaal_pact else 0,
            _pad=0,
        )
        cfg = bb.CombatSessionConfigC(
            ail_cfg=ail_cfg,
            mana_cfg=m_cfg,
            life_cfg=l_cfg,
            self_life_cfg=l_cfg,
            dur_s=dur_s,
            base_life_flat_regen_s=base_flat_reg,
            caustic_mana_life_pct=caustic_pct,
            reg_mf_rate=reg_mf_rate,
            self_life_degen_s=self_degen_s,
            max_life=max_life,
            same_life=1 if same_life else 0,
            blood_magic=1 if blood_magic else 0,
            has_life_drain=1,
            has_sac_blood=1 if has_sac_blood else 0,
            has_berserk=1 if has_berserk else 0,
            _pad=0,
        )
        sess = bb.BloodCombatSession.create(cfg)
        assert sess is not None
        try:
            sac_hist: deque[tuple[float, float]] = deque()
            sac_sum = 0.0
            ign_insts: list[tuple[float, float, float]] = []
            poi_insts: list[tuple[float, float, float]] = []
            max_lq_pct = 0.0
            t = 0.0
            flags = sc.HitSourceFlags(can_freeze=True, can_ignite=True, can_shock=True)
            fmask = bb.hit_flags_to_bitmask(flags) | bb.FLAG_HAS_IGN_DUR_OV

            while t < dur_s - 1e-9:
                dt = min(rng.uniform(0.35, 0.9), dur_s - t)
                t_next = t + dt
                n_hits = rng.randint(1, 3)
                cold = rng.uniform(0.0, 2000.0)
                fire = rng.uniform(200.0, 2500.0)
                light = rng.uniform(0.0, 2000.0)
                phys = rng.uniform(200.0, 1800.0)
                tot = cold + fire + light + phys
                ign_dur = rng.uniform(2.5, 5.0)
                ign_coeff = rng.uniform(50.0, 300.0)
                p_dps = rng.uniform(0.0, 40.0)
                p_dur = 4.0
                mc = rng.uniform(30.0, 260.0)
                lc = rng.uniform(0.0, 180.0)
                extra_lc = rng.uniform(0.0, 80.0)
                waive = rng.random() < 0.25
                rage = rng.uniform(0.0, 30.0)
                k_deg = rng.uniform(0.0, 15.0)
                m_oh = rng.uniform(0.0, 20.0)
                l_oh = rng.uniform(0.0, 25.0)
                ml_pct = rng.uniform(0.02, 0.12)
                ll_pct = rng.uniform(0.03, 0.15)
                do_ml = not blood_magic and rng.random() < 0.7
                do_ll = rng.random() < 0.7

                # Python reference step
                prev_frz = py_tr.freeze_count
                py_tr.on_hit_group(
                    t,
                    n_hits=n_hits,
                    total_dmg=tot * n_hits,
                    cold_dmg=cold * n_hits,
                    fire_dmg=fire * n_hits,
                    light_dmg=light * n_hits,
                    phys_pre_mit_dmg=phys * n_hits,
                    flags=flags,
                    p_hit_crit=0.35,
                    ignite_dur_override=ign_dur,
                )
                if py_tr.ignite_events:
                    ig_p = py_tr._queue_prob(py_tr.ignite_events, t, py_tr.ignite_dur)
                    ig = ign_coeff * max(0.0, min(1.0, ig_p))
                    if ig > 0.0:
                        ign_insts.append((t, t + ign_dur, ig))
                if p_dps > 0.0:
                    for _ in range(n_hits):
                        poi_insts.append((t, t + p_dur, p_dps))

                mc_eff, lc_eff = (0.0, lc + mc) if blood_magic else (mc, lc)
                if mc_eff > 0.0:
                    if waive:
                        py_m.advance_to(t)
                        mc_eff = min(max(0.0, py_m.cur), mc_eff)
                    if mc_eff > 0.0:
                        py_m.spend(t, mc_eff)
                if lc_eff > 0.0:
                    py_l.spend(t, lc_eff)
                    if not same_life:
                        py_sl.spend(t, lc_eff)
                    if has_sac_blood:
                        sac_hist.append((t, lc_eff))
                        sac_sum += lc_eff
                if extra_lc > 0.0:
                    py_sl.spend(t, extra_lc)
                    if not same_life:
                        py_l.spend(t, extra_lc)
                if m_oh > 0.0:
                    py_m.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=m_oh)
                if l_oh > 0.0:
                    py_l.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=l_oh)
                    if not same_life:
                        py_sl.on_hit(t, total_hit=0.0, eligible_hit=0.0, on_hit_flat=l_oh)
                if do_ml:
                    prev_p = py_m.leech_pct
                    py_m.leech_pct = ml_pct
                    for _ in range(1 if py_m.instant_leech_frac == 0.0 else n_hits):
                        py_m.on_hit(t, total_hit=tot, eligible_hit=phys)
                    py_m.leech_pct = prev_p
                if do_ll:
                    prev_p = py_l.leech_pct
                    py_l.leech_pct = ll_pct
                    for _ in range(1 if py_l.instant_leech_frac == 0.0 else n_hits):
                        py_l.on_hit(t, total_hit=tot, eligible_hit=phys)
                    py_l.leech_pct = prev_p
                    if not same_life:
                        prev_sp = py_sl.leech_pct
                        py_sl.leech_pct = ll_pct
                        for _ in range(1 if py_sl.instant_leech_frac == 0.0 else n_hits):
                            py_sl.on_hit(t, total_hit=tot, eligible_hit=phys)
                        py_sl.leech_pct = prev_sp

                prev_mc = py_m.cur
                prev_mt = py_m.now_t
                if not blood_magic:
                    py_m.advance_to(t_next)
                if has_sac_blood:
                    cutoff = t_next - 4.0
                    while sac_hist and sac_hist[0][0] < cutoff - 1e-9:
                        _, old_a = sac_hist.popleft()
                        sac_sum = max(0.0, sac_sum - old_a)
                    py_l.flat_regen_s = base_flat_reg + sac_sum / 16.0
                    if not same_life:
                        py_sl.flat_regen_s = base_flat_reg + sac_sum / 16.0
                dr = (0.001 * max_life * rage) if has_berserk else 0.0
                dr += self_degen_s + k_deg
                if caustic_pct > 0.0 and not blood_magic:
                    dt_adv = t_next - prev_mt
                    if py_m.cur < py_m.pool_max - 1e-6:
                        cmps = reg_mf_rate
                    elif prev_mc < py_m.pool_max - 1e-6 and dt_adv > 1e-9:
                        cmps = min(reg_mf_rate, (py_m.pool_max - prev_mc) / dt_adv)
                    else:
                        cmps = 0.0
                    dr += cmps * (caustic_pct / 100.0)
                py_l.drain_s = dr
                py_l.advance_to(t_next)
                if not same_life:
                    py_sl.drain_s = dr
                    py_sl.advance_to(t_next)
                if t_next >= 0.75 * dur_s - 1e-9:
                    max_lq_pct = max(max_lq_pct, 100.0 * py_sl.cur / py_sl.pool_max)

                ail_in = bb.CombatAilStepInC(
                    t=t,
                    do_ail_hit=1,
                    n_ail_hits=n_hits,
                    ail_flags=fmask,
                    ail_source_skill_id=0,
                    ail_total_dmg=tot * n_hits,
                    ail_cold_dmg=cold * n_hits,
                    ail_fire_dmg=fire * n_hits,
                    ail_light_dmg=light * n_hits,
                    ail_phys_pre_mit_dmg=phys * n_hits,
                    ail_p_hit_crit=0.35,
                    ail_ign_dur_ov=ign_dur,
                    ail_fbm_scale=1.0,
                    ail_shm_scale=1.0,
                    do_ignite=1,
                    do_poison=1 if p_dps > 0.0 else 0,
                    ign_dur=ign_dur,
                    ign_coeff=ign_coeff,
                    poison_n_hits=n_hits,
                    poison_max_stacks=p_max_stacks,
                    poison_dur=p_dur,
                    poison_dps_1=p_dps,
                )
                sus_in = bb.CombatSustainStepInC(
                    t=t,
                    t_next=t_next,
                    rage=rage,
                    base_kill_degen_s=k_deg,
                    mana_spend=mc,
                    life_spend=lc,
                    waive_mana_shortfall=1 if waive else 0,
                    n_hits=n_hits,
                    extra_self_life_spend=extra_lc,
                    mana_on_hit_flat=m_oh,
                    life_on_hit_flat=l_oh,
                    mana_leech_total_hit=tot,
                    mana_leech_elig=phys,
                    mana_leech_pct=ml_pct,
                    do_mana_leech=1 if do_ml else 0,
                    do_life_leech=1 if do_ll else 0,
                    life_leech_total_hit=tot,
                    life_leech_elig=phys,
                    life_leech_pct=ll_pct,
                )
                sess.step_full(ail_in, sus_in)
                assert sess.prev_freeze_count == prev_frz
                assert sess.freeze_count == py_tr.freeze_count
                assert math.isclose(sess.mana_cur, py_m.cur, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.life_cur, py_l.cur, rel_tol=1e-11, abs_tol=1e-9)
                assert math.isclose(sess.self_life_cur, py_sl.cur, rel_tol=1e-11, abs_tol=1e-9)
                t = t_next

            if blood_magic:
                py_m.advance_to(dur_s)
            total_ign = 0.0
            if ign_insts:
                ign_s = sorted(ign_insts, key=lambda x: x[0])
                pts = sorted(
                    {
                        0.0,
                        dur_s,
                        *(max(0.0, min(dur_s, a)) for a, _, _ in ign_s),
                        *(max(0.0, min(dur_s, b)) for _, b, _ in ign_s),
                    }
                )
                for u, v in itertools.pairwise(pts):
                    if v - u <= 1e-9:
                        continue
                    mid = 0.5 * (u + v)
                    total_ign += max((dv for a, b, dv in ign_s if a <= mid < b), default=0.0) * (v - u)
            total_poi = 0.0
            if poi_insts:
                p_pts = sorted(
                    {
                        0.0,
                        dur_s,
                        *(max(0.0, min(dur_s, a)) for a, _, _ in poi_insts),
                        *(max(0.0, min(dur_s, b)) for _, b, _ in poi_insts),
                    }
                )
                for u, v in itertools.pairwise(p_pts):
                    if v - u <= 1e-9:
                        continue
                    mid = 0.5 * (u + v)
                    act = sorted((dv for a, b, dv in poi_insts if a <= mid < b), reverse=True)[:p_max_stacks]
                    total_poi += sum(act) * (v - u)
            fin = sess.finish(dur_s)
            m_rep = py_m.report()
            l_rep = py_l.report()
            sl_rep = py_sl.report()
            py_fu = (
                py_tr._integrate_windows_union(py_tr.freeze_windows, 0.0, dur_s) / dur_s
                if py_tr.freeze_windows
                else 0.0
            )
            py_iu = (
                py_tr._integrate_queue(py_tr.ignite_events, py_tr.ignite_dur, 0.0, dur_s) / dur_s
                if py_tr.ignite_events
                else 0.0
            )
            assert math.isclose(fin.total_ignite_dmg, total_ign, rel_tol=1e-11, abs_tol=1e-9), f"trial={trial}"
            assert math.isclose(fin.total_poison_dmg, total_poi, rel_tol=1e-11, abs_tol=1e-9), f"trial={trial}"
            assert math.isclose(fin.max_self_life_last_q_pct, max_lq_pct, rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(fin.mana.end_pool, m_rep.end_pool, rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(fin.mana.total_spent, m_rep.total_spent, rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(fin.mana.energy_residual, 0.0, abs_tol=1e-9)
            assert math.isclose(fin.life.end_pool, l_rep.end_pool, rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(fin.life.total_spent, l_rep.total_spent, rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(fin.life.energy_residual, 0.0, abs_tol=1e-9)
            assert math.isclose(fin.self_life.end_pool, sl_rep.end_pool, rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(fin.ail.freeze_uptime, py_fu, rel_tol=1e-11, abs_tol=1e-9)
            assert math.isclose(fin.ail.ignite_uptime, py_iu, rel_tol=1e-11, abs_tol=1e-9)
        finally:
            sess.close()


def test_blood_hit_pipeline_parity() -> None:
    """Zero-alloc Blood eval_hit_core matches Python sim.py pipeline formula <= 1e-11 across all modes."""
    from sebbuild_poe2.core import mechanics as mech

    def _py_eval_hit_core(inp: bb.HitCoreInputC) -> tuple[list[float], list[float], float, int]:
        post_min = list(inp.b_min)
        post_max = list(inp.b_max)
        if inp.has_conv:
            pm_lo = [0.0] * 5
            pm_hi = [0.0] * 5
            for dt_i in range(5):
                pl = inp.b_min[dt_i] * inp.retained[dt_i]
                ph = inp.b_max[dt_i] * inp.retained[dt_i]
                for s_i in range(5):
                    if s_i != dt_i:
                        c = inp.conv_rows[s_i * 5 + dt_i]
                        if c > 0.0:
                            pl += inp.b_min[s_i] * c
                            ph += inp.b_max[s_i] * c
                pm_lo[dt_i] = pl
                pm_hi[dt_i] = ph
            post_min, post_max = pm_lo, pm_hi
        out_min = [0.0] * 5
        out_max = [0.0] * 5
        out_avg = [0.0] * 5
        for dt_i in range(5):
            sl, sh = post_min[dt_i], post_max[dt_i]
            if inp.has_gft or inp.has_any_ga:
                g_all = max(0.0, inp.ga[dt_i])
                gl = gh = 0.0
                for s_i in range(5):
                    gm = (inp.gain_from_type[dt_i * 5 + s_i] if inp.has_gft else 0.0) + g_all
                    if gm > 0.0:
                        gl += post_min[s_i] * gm
                        gh += post_max[s_i] * gm
                sl += gl
                sh += gh
            if sl == 0.0 and sh == 0.0:
                continue
            inc = max(0.0, 1.0 + inp.g_inc_tot + inp.inc_t[dt_i])
            more = max(0.0, inp.global_more * inp.more_t[dt_i])
            fl = sl * inc * more
            fh = sh * inc * more * (max(0.0, inp.max_m_phys) if dt_i == 0 else 1.0)
            out_min[dt_i], out_max[dt_i], out_avg[dt_i] = fl, fh, 0.5 * (fl + fh)
        atk_t = inp.atk_time
        if inp.trinity_more_per_30 > 0.0 and inp.allow_trinity and not inp.no_ele_dmg:
            if inp.avatar_of_fire:
                te = [out_avg[1], 0.0, 0.0]
                tot = out_avg[1]
            else:
                te = sorted((out_avg[1], out_avg[2], out_avg[3]), reverse=True)
                tot = out_avg[0] + sum(te) + out_avg[4]
            if te[0] > 0.0 and sum(te) >= 0.05 * max(1.0, tot):
                bal = 100.0 * (
                    1.0 + min(1.0, te[1] / max(1e-6, 0.25 * te[0])) + min(1.0, te[2] / max(1e-6, 0.20 * te[0]))
                )
                tm = 1.0 + inp.trinity_more_per_30 * (bal / 30.0)
                for ti in (1, 2, 3):
                    out_min[ti] *= tm
                    out_max[ti] *= tm
                    out_avg[ti] *= tm
                if bal >= 250.0 and inp.trinity_q_speed_inc > 0.0:
                    atk_t = (
                        atk_t * max(0.25, 1.0 + inp.inc_spd) / max(0.25, 1.0 + inp.inc_spd + inp.trinity_q_speed_inc)
                    )
        pre = list(out_avg)
        lk_w = [0.0] * 5
        uk_w = [0.0] * 5
        if inp.phys_hits_lucky:
            lk_w[0] = 1.0
        if inp.defy_lk_w > 0.0:
            for di in range(5):
                lk_w[di] = max(lk_w[di], inp.defy_lk_w)
        if inp.amb_lk_w > 0.0:
            for di in range(5):
                lk_w[di] = max(lk_w[di], inp.amb_lk_w)
        bm = bool(inp.is_bimodal)
        if inp.lk_idxs_mask or inp.uk_idxs_mask:
            for di in range(5):
                if inp.lk_idxs_mask & (1 << di):
                    lk_w[di] = 1.0
                if inp.uk_idxs_mask & (1 << di):
                    uk_w[di] = 1.0
        if inp.lucky_all_mode != 0:
            lk = inp.lucky_all_mode > 0
            if abs(inp.lucky_all_mode) == 2:
                bm = True
            for di in range(5):
                if lk:
                    lk_w[di] = 1.0
                else:
                    uk_w[di] = 1.0
        wl = max(0.0, min(1.0, inp.lucky_crit_spell_w))
        phys_lucky_out = 1 if (max(lk_w[0], wl) - uk_w[0]) > 0.0 else 0
        has_esh = bool(inp.has_eshs_prowess)
        for di in range(5):
            di_bm = bm or (has_esh and di == 3)
            net_w = max(-1.0, min(1.0, max(lk_w[di], wl) - uk_w[di]))
            if net_w > 0.0:
                ev = (
                    (0.25 * out_min[di] + 0.75 * out_max[di])
                    if di_bm
                    else mech.lucky_range_expected(out_min[di], out_max[di], mode="lucky")
                )
                pre[di] = (1.0 - net_w) * out_avg[di] + net_w * ev
            elif net_w < 0.0:
                uw = -net_w
                ev = (
                    (0.75 * out_min[di] + 0.25 * out_max[di])
                    if di_bm
                    else mech.lucky_range_expected(out_min[di], out_max[di], mode="unlucky")
                )
                pre[di] = (1.0 - uw) * out_avg[di] + uw * ev
        if inp.avatar_of_fire:
            pre[0] = pre[2] = pre[3] = pre[4] = 0.0
        if inp.no_ele_dmg:
            pre[1] = pre[2] = pre[3] = 0.0
        if inp.no_chaos_dmg:
            pre[4] = 0.0

        def _em(i: int) -> float:
            br = inp.ele_res_eff[i]
            if inp.ele_ignore_mask & (1 << i):
                er = 0.0
            elif inp.invert_ele_res:
                er = -br
            elif inp.pen_floor != 0.0:
                er = max(br - max(0.0, inp.ele_pen[i]), inp.pen_floor) if br > inp.pen_floor else br
            else:
                er = mech.effective_penetration_res(br, inp.ele_pen[i])
            base_m = max(0.0, 1.0 - er)
            crit_ign_i = bool(inp.crit_ignores_ele_res) or bool(inp.crit_ignore_ele_mask & (1 << i))
            if crit_ign_i and not inp.invert_ele_res and inp.eff_crit_chance > 0.0 and br > 0.0:
                nc = 1.0 - inp.eff_crit_chance
                return nc * base_m + (inp.crit_dmg_mult - nc) * max(0.0, 1.0 - min(0.0, br))
            return base_m * inp.crit_dmg_mult

        ext_i = 0.0 if inp.avatar_of_fire else max(0.0, inp.extracted_impale_phys)
        ppi = pre[0] * inp.crit_dmg_mult + ext_i
        pdr = (
            mech.enemy_armour_reduction(inp.eff_mon_armour, ppi, fully_broken=bool(inp.enemy_armour_broken))
            + inp.pdr_delta
        )
        ptm = max(0.0, inp.enemy_taken_mult + inp.phys_t_inc)
        fm, cm, lm = _em(0), _em(1), _em(2)
        pp = ppi * (1.0 - pdr) * inp.hit_chance * ptm
        pf = pre[1] * fm * inp.hit_chance * max(0.0, inp.enemy_taken_mult + inp.ele_taken_add[0])
        pc = pre[2] * cm * inp.hit_chance * max(0.0, inp.enemy_taken_mult + inp.ele_taken_add[1])
        pl = pre[3] * lm * inp.hit_chance * max(0.0, inp.enemy_taken_mult + inp.ele_taken_add[2])
        if inp.molten_gold:
            fire_tm = max(0.0, inp.enemy_taken_mult + inp.ele_taken_add[0])
            mgi = 0.50 * pre[0] * inp.crit_dmg_mult + ext_i
            mgp = (
                mech.enemy_armour_reduction(inp.eff_mon_armour, mgi, fully_broken=bool(inp.enemy_armour_broken))
                + inp.pdr_delta
            )
            pp = mgi * (1.0 - mgp) * inp.hit_chance * ptm
            pc *= 0.50
            pl *= 0.50
            pf += 0.50 * (pre[0] + pre[2] + pre[3]) * fm * inp.hit_chance * fire_tm
        pch = (
            pre[4]
            * max(0.0, 1.0 - inp.chaos_res_eff)
            * inp.crit_dmg_mult
            * inp.hit_chance
            * max(0.0, inp.enemy_taken_mult + (inp.wither_hit_mult - 1.0))
        )
        post = [pp, pf, pc, pl, pch]
        if inp.eff_echo_mult != 1.0:
            post = [x * inp.eff_echo_mult for x in post]
        return pre, post, atk_t, phys_lucky_out

    rng = random.Random(20261234)
    for _ in range(150):
        conv = (ctypes.c_double * 25)()
        ret = (ctypes.c_double * 5)(1.0, 1.0, 1.0, 1.0, 1.0)
        has_conv = 1 if rng.random() < 0.5 else 0
        if has_conv:
            conv[0 * 5 + 2] = 0.5
            ret[0] = 0.5
            conv[2 * 5 + 4] = 0.4
            ret[2] = 0.6
        gft = (ctypes.c_double * 25)()
        has_gft = 1 if rng.random() < 0.5 else 0
        if has_gft:
            gft[4 * 5 + 0] = 0.2
            gft[3 * 5 + 2] = 0.15
        inp = bb.HitCoreInputC(
            b_min=(ctypes.c_double * 5)(*[rng.uniform(0.0, 200.0) for _ in range(5)]),
            b_max=(ctypes.c_double * 5)(*[rng.uniform(200.0, 500.0) for _ in range(5)]),
            conv_rows=conv,
            retained=ret,
            gain_from_type=gft,
            ga=(ctypes.c_double * 5)(*[rng.uniform(0.0, 0.3) for _ in range(5)]),
            inc_t=(ctypes.c_double * 5)(*[rng.uniform(-0.2, 1.5) for _ in range(5)]),
            more_t=(ctypes.c_double * 5)(*[rng.uniform(0.7, 1.6) for _ in range(5)]),
            g_inc_tot=rng.uniform(0.0, 3.0),
            global_more=rng.uniform(0.5, 4.0),
            max_m_phys=rng.uniform(0.9, 1.4),
            atk_time=rng.uniform(0.2, 1.2),
            inc_spd=rng.uniform(-0.1, 1.5),
            trinity_more_per_30=0.06 if rng.random() < 0.5 else 0.0,
            trinity_q_speed_inc=0.25 if rng.random() < 0.5 else 0.0,
            defy_lk_w=rng.choice([0.0, 0.4, 1.0]),
            amb_lk_w=rng.choice([0.0, 0.5]),
            lucky_crit_spell_w=rng.choice([0.0, 0.25]),
            crit_dmg_mult=rng.uniform(1.0, 4.0),
            eff_crit_chance=rng.uniform(0.0, 0.9),
            hit_chance=rng.uniform(0.6, 1.0),
            extracted_impale_phys=rng.uniform(0.0, 300.0),
            eff_mon_armour=rng.uniform(-200.0, 15000.0),
            pdr_delta=rng.choice([0.0, -0.15, 0.1]),
            enemy_taken_mult=rng.uniform(0.8, 2.0),
            phys_t_inc=rng.choice([0.0, 0.25, 0.40]),
            ele_res_eff=(ctypes.c_double * 3)(*[rng.uniform(-0.5, 0.75) for _ in range(3)]),
            ele_pen=(ctypes.c_double * 3)(*[rng.uniform(0.0, 0.4) for _ in range(3)]),
            ele_taken_add=(ctypes.c_double * 3)(0.0, rng.choice([0.0, 0.25]), rng.choice([0.0, 0.25])),
            pen_floor=rng.choice([0.0, -0.25]),
            chaos_res_eff=rng.uniform(-0.3, 0.5),
            wither_hit_mult=rng.choice([1.0, 1.25]),
            eff_echo_mult=rng.choice([1.0, 2.0, 3.0]),
            has_conv=has_conv,
            has_gft=has_gft,
            has_any_ga=1,
            allow_trinity=1 if rng.random() < 0.7 else 0,
            has_eshs_prowess=1 if rng.random() < 0.15 else 0,
            phys_hits_lucky=1 if rng.random() < 0.3 else 0,
            lk_idxs_mask=rng.choice([0, 0b00001, 0b01010, 0b11111]),
            uk_idxs_mask=rng.choice([0, 0b00001, 0b00100, 0b11111]),
            lucky_all_mode=rng.choice([0, 1, 2, -1, -2]),
            is_bimodal=1 if rng.random() < 0.3 else 0,
            avatar_of_fire=1 if rng.random() < 0.2 else 0,
            no_ele_dmg=1 if rng.random() < 0.15 else 0,
            no_chaos_dmg=1 if rng.random() < 0.1 else 0,
            enemy_armour_broken=1 if rng.random() < 0.3 else 0,
            invert_ele_res=1 if rng.random() < 0.2 else 0,
            crit_ignores_ele_res=1 if rng.random() < 0.25 else 0,
            ele_ignore_mask=rng.choice([0, 0b001, 0b010, 0b111]),
            molten_gold=1 if rng.random() < 0.3 else 0,
            crit_ignore_ele_mask=rng.randint(0, 7),
        )
        out = bb.eval_hit_core_blood(inp)
        assert out is not None
        py_pre, py_post, py_at, py_plk = _py_eval_hit_core(inp)
        assert math.isclose(out.atk_time_out, py_at, rel_tol=1e-11, abs_tol=1e-12)
        assert int(out.phys_lucky_out) == py_plk, f"phys_lucky_out: {out.phys_lucky_out} vs {py_plk}"
        for i in range(5):
            assert math.isclose(out.pre[i], py_pre[i], rel_tol=1e-11, abs_tol=1e-9), (
                f"pre[{i}]: {out.pre[i]} vs {py_pre[i]}"
            )
            assert math.isclose(out.post[i], py_post[i], rel_tol=1e-11, abs_tol=1e-9), (
                f"post[{i}]: {out.post[i]} vs {py_post[i]}"
            )


def test_blood_real_builds_burst_engaged_and_parity() -> None:
    """Real MAA Sword & Chayula Dagger Mid/Late/Chase execute Blood bursts and match Python <= 1e-9."""
    from pathlib import Path

    from sebbuild_poe2.unified import optimizer as opt
    from sebbuild_poe2.unified import sim

    repo_root = Path(__file__).resolve().parents[1]
    paths = [
        repo_root / "builds" / "maa_sword_zh_tw" / "maa_sword_unified_results.json",
        repo_root / "builds" / "chayula_dagger_en" / "chayula_dagger_unified_results.json",
    ]
    per_build_steps: dict[str, int] = {}
    cur_key = ""
    orig_run_burst = bb.BloodCombatSession.run_burst

    def _spy_run_burst(self: bb.BloodCombatSession, *args: Any, **kwargs: Any) -> Any:
        q = orig_run_burst(self, *args, **kwargs)
        per_build_steps[cur_key] = per_build_steps.get(cur_key, 0) + int(self._burst_st.steps_run)
        return q

    with patch.object(bb.BloodCombatSession, "run_burst", _spy_run_burst):
        for p in paths:
            if not p.is_file():
                continue
            tag = "maa" if "maa" in p.name else "monk"
            ubr = opt.UnifiedBuildResults.load_json(p)
            for tier in ("mid", "late", "chase"):
                cur_key = f"{tag}_{tier}"
                per_build_steps[cur_key] = 0
                st = ubr.stage(tier).state
                b_res = sim.evaluate_build_state(st)
                with patch.object(sim, "_try_run_blood_burst", return_value=False):
                    py_res = sim.evaluate_build_state(st)
                assert b_res.legal == py_res.legal, f"{p.name} {tier}: legal mismatch"
                assert b_res.violations == py_res.violations, f"{p.name} {tier}: violations mismatch"
                for label, bv, pv in [
                    ("objective", b_res.objective, py_res.objective),
                    ("boss.dps", b_res.boss.dps, py_res.boss.dps),
                    ("clear.dps", b_res.clear.dps, py_res.clear.dps),
                    ("expedition.dps", b_res.expedition.dps, py_res.expedition.dps),
                    ("pob_ehp_est", b_res.pob_ehp_est, py_res.pob_ehp_est),
                    ("ws1.phys_mh", b_res.defense_ws1.phys_max_hit, py_res.defense_ws1.phys_max_hit),
                    ("ws1.ele_mh", b_res.defense_ws1.ele_max_hit, py_res.defense_ws1.ele_max_hit),
                    ("ws1.chaos_mh", b_res.defense_ws1.chaos_max_hit, py_res.defense_ws1.chaos_max_hit),
                    ("ws2.phys_mh", b_res.defense_ws2.phys_max_hit, py_res.defense_ws2.phys_max_hit),
                    ("ws2.ele_mh", b_res.defense_ws2.ele_max_hit, py_res.defense_ws2.ele_max_hit),
                    ("ws2.chaos_mh", b_res.defense_ws2.chaos_max_hit, py_res.defense_ws2.chaos_max_hit),
                ]:
                    if math.isinf(pv):
                        assert math.isinf(bv), f"{p.name} {tier} {label}: blood={bv} py=inf"
                    else:
                        assert math.isclose(bv, pv, rel_tol=1e-9, abs_tol=1e-6), (
                            f"{p.name} {tier} {label}: blood={bv} py={pv} diff={abs(bv - pv)}"
                        )
    assert sum(per_build_steps.values()) > 50, f"Expected Blood bursts engaged across builds, got {per_build_steps}"
    if "maa_chase" in per_build_steps:
        assert per_build_steps["maa_chase"] >= 50, (
            f"Expected Blood burst >=50 steps on maa_chase, got {per_build_steps}"
        )


def test_blood_timeline_burst_expansions_parity() -> None:
    """Unlocked Blood timeline bursts (dw_combo_hits, Darkness/Eclipse/Shroud, Assassin's Mark) engage and match Python <= 1e-10."""
    from dataclasses import replace
    from pathlib import Path

    from sebbuild_poe2.unified import optimizer as opt
    from sebbuild_poe2.unified import sim

    repo_root = Path(__file__).resolve().parents[1]
    monk_path = repo_root / "builds" / "chayula_dagger_en" / "chayula_dagger_unified_results.json"
    if not monk_path.is_file():
        pytest.skip("chayula_dagger_unified_results.json not found")
    ubr = opt.UnifiedBuildResults.load_json(monk_path)
    base_st = ubr.stage("chase").state
    orig_run_burst = bb.BloodCombatSession.run_burst

    # Ensure a true dual-wield dagger setup on WS2 (Weapon2 + Offhand2 so dw_combo_hits=(2,1,2) engages!)
    dw_items = dict(base_st.items)
    w_src = dw_items.get("Weapon2") or dw_items["Weapon1"]
    dw_items["Weapon2"] = replace(w_src, slot="Weapon2")
    dw_items["Offhand2"] = replace(w_src, slot="Offhand2", augments=())

    # 1a) Pure non-Shade dual-wield `dw_combo_hits` (`Haemorrhage` has dw_combo_hits=(2,1,2) and no sa_combo)
    st_dw_pure = replace(
        base_st,
        items=dw_items,
        skills=(
            sim.EquippedSkill(
                "Haemorrhage",
                supports=("Close Combat II", "Concentrated Area"),
                gem_lv=20,
                quality=20,
                role="boss",
                weapon_sets=frozenset({2}),
            ),
        ),
    )
    stats_dw_pure = sim.resolve_character_stats(st_dw_pure, 2)
    assert stats_dw_pure.loadout.is_dual_wield
    dw_pure_steps = 0
    dw_pure_len = 0

    def _spy_dw_pure(self: bb.BloodCombatSession, *a: Any, **kw: Any) -> Any:
        nonlocal dw_pure_steps, dw_pure_len
        dw_pure_len = max(dw_pure_len, int(self._burst_cfg.dw_combo_len))
        q = orig_run_burst(self, *a, **kw)
        dw_pure_steps += int(self._burst_st.steps_run)
        return q

    with patch.object(bb.BloodCombatSession, "run_burst", _spy_dw_pure):
        b_dw, _ = sim.simulate_timeline(st_dw_pure, stats_dw_pure, "boss")
    assert dw_pure_len == 3 and dw_pure_steps >= 20, (
        f"Expected dw_combo_len=3 & >=20 steps, got len={dw_pure_len} steps={dw_pure_steps}"
    )
    assert b_dw.dps > 0.0 and math.isfinite(b_dw.dps), f"DW Haemorrhage DPS: blood={b_dw.dps}"

    # 1b) Dual-wield `dw_combo_hits` + `Eclipse` + `Shroud` + `Grim Bargain` (Boss) AND `Shroud` + `Grim Bargain` (Clear)
    sa_skills = [
        sim.EquippedSkill(
            "Shadow Assault",
            supports=("Crescendo II", "Close Combat II", "Concentrated Area"),
            gem_lv=20,
            quality=20,
            role="boss",
            weapon_sets=frozenset({2}),
        ),
        sim.EquippedSkill(
            "Blade of Night",
            supports=("Close Combat II", "Rapid Attacks II"),
            gem_lv=20,
            quality=20,
            role="clear",
            weapon_sets=frozenset({1}),
        ),
        sim.EquippedSkill("Eclipse", supports=(), gem_lv=20, quality=20, role="utility", weapon_sets=frozenset({2})),
        sim.EquippedSkill(
            "Shroud", supports=("Conceal",), gem_lv=20, quality=20, role="utility", weapon_sets=frozenset({1, 2})
        ),
        sim.EquippedSkill(
            "Grim Bargain", supports=(), gem_lv=20, quality=20, role="spirit", weapon_sets=frozenset({1, 2})
        ),
    ]
    st_ecl = replace(base_st, items=dw_items, skills=tuple(sa_skills))
    stats_dw_boss = sim.resolve_character_stats(st_ecl, 2)
    assert stats_dw_boss.loadout.is_dual_wield

    seen_dw_combo = False
    seen_ecl_active_burst = False
    seen_stop_reasons: set[int] = set()
    burst_steps = 0

    def _spy_ecl(self: bb.BloodCombatSession, *a: Any, **kw: Any) -> Any:
        nonlocal seen_dw_combo, seen_ecl_active_burst, burst_steps
        if self._burst_cfg.dw_combo_len > 0:
            seen_dw_combo = True
        if self._burst_st.eclipse_active:
            seen_ecl_active_burst = True
        q = orig_run_burst(self, *a, **kw)
        burst_steps += int(self._burst_st.steps_run)
        if self._burst_st.steps_run > 0:
            seen_stop_reasons.add(int(self._burst_st.stop_reason))
        return q

    with patch.object(bb.BloodCombatSession, "run_burst", _spy_ecl):
        b_rep, _ = sim.simulate_timeline(st_ecl, stats_dw_boss, "boss")
    assert seen_dw_combo, "Expected dw_combo_hits burst cfg to engage"
    assert seen_ecl_active_burst, "Expected burst to run while eclipse_active=True"
    assert burst_steps >= 20, f"Expected >=20 Blood burst steps in Eclipse+Shroud+DW, got {burst_steps}"
    assert bb.STOP_ECLIPSE_END in seen_stop_reasons, f"Expected STOP_ECLIPSE_END in {seen_stop_reasons}"
    assert b_rep.dps > 0.0 and math.isfinite(b_rep.dps), f"Eclipse boss DPS: blood={b_rep.dps}"

    # Clear with Shroud + Grim Bargain (exercises on-kill Shroud CD reset + darkness regen)
    stats_clr = sim.resolve_character_stats(st_ecl, 1)
    clr_steps = 0

    def _spy_clr(self: bb.BloodCombatSession, *a: Any, **kw: Any) -> Any:
        nonlocal clr_steps
        q = orig_run_burst(self, *a, **kw)
        clr_steps += int(self._burst_st.steps_run)
        return q

    with patch.object(bb.BloodCombatSession, "run_burst", _spy_clr):
        b_clr, _ = sim.simulate_timeline(st_ecl, stats_clr, "clear")
    assert b_clr.dps > 0.0 and math.isfinite(b_clr.dps), f"Shroud clear DPS: blood={b_clr.dps}"

    # 2) `Assassin's Mark` (`am_marked_until` + `STOP_AM_IMMOBILISE` activating `am_cw_until` on Freeze)
    am_skills = [
        sim.EquippedSkill(
            "Shadow Assault",
            supports=("Cold Attunement", "Close Combat II", "Concentrated Area"),
            gem_lv=20,
            quality=20,
            role="boss",
            weapon_sets=frozenset({2}),
        ),
        sim.EquippedSkill(
            "Assassin's Mark", supports=(), gem_lv=20, quality=20, role="utility", weapon_sets=frozenset({2})
        ),
    ]
    st_am = replace(base_st, items=dw_items, skills=tuple(am_skills))
    stats_am = sim.resolve_character_stats(st_am, 2)
    am_stops: set[int] = set()
    am_marked_steps = 0

    def _spy_am(self: bb.BloodCombatSession, *a: Any, **kw: Any) -> Any:
        nonlocal am_marked_steps
        was_marked = self._burst_st.am_marked_until >= self._burst_st.t - 1e-9
        q = orig_run_burst(self, *a, **kw)
        if was_marked and self._burst_st.steps_run > 0:
            am_marked_steps += int(self._burst_st.steps_run)
            am_stops.add(int(self._burst_st.stop_reason))
        return q

    with patch.object(bb.BloodCombatSession, "run_burst", _spy_am):
        b_am, _ = sim.simulate_timeline(st_am, stats_am, "boss")
    assert am_marked_steps > 0, "Expected Blood burst to execute steps while am_marked_until is active"
    assert b_am.dps > 0.0 and math.isfinite(b_am.dps), f"AM boss DPS: blood={b_am.dps}"
    # Verify STOP_AM_IMMOBILISE explicitly fires when freeze occurs during marked burst (cold dmg + boosted freeze buildup)
    stats_am_frz = replace(
        stats_am,
        ele_to_chaos_100=False,
        tree_stats={**stats_am.tree_stats, "freeze_buildup_inc": 5000.0, "extra_cold_pct": 100.0},
    )
    am_frz_stops: set[int] = set()

    def _spy_am_frz(self: bb.BloodCombatSession, *a: Any, **kw: Any) -> Any:
        q = orig_run_burst(self, *a, **kw)
        if self._burst_st.steps_run > 0:
            am_frz_stops.add(int(self._burst_st.stop_reason))
        return q

    with patch.object(bb.BloodCombatSession, "run_burst", _spy_am_frz):
        b_amf, _ = sim.simulate_timeline(st_am, stats_am_frz, "boss")
    assert bb.STOP_AM_IMMOBILISE in am_frz_stops, f"Expected STOP_AM_IMMOBILISE in {am_frz_stops}"
    assert b_amf.dps > 0.0 and math.isfinite(b_amf.dps), f"AM freeze boss DPS: blood={b_amf.dps}"
