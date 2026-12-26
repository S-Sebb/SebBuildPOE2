// C++17 whole-loop combat accelerator for Invoker (`invoker/sim.py`).
// Compiled on demand with -O3 -std=c++17 -shared -fPIC -ffp-contract=off -fno-fast-math -fno-builtin-pow.
// Bit-exact with Python reference implementations (same operation order,
// std::to_chars/from_chars round-half-to-even, host Python sum() & math.hypot() semantics).
#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <utility>
#include <vector>

namespace {

inline double round2_py(double v) noexcept {
    if (!std::isfinite(v) || std::fabs(v) >= 4503599627370496.0) return v;
    double rv = v;
    char buf[64];
#if defined(__cpp_lib_to_chars) && __cpp_lib_to_chars >= 201611L
    auto r1 = std::to_chars(buf, buf + sizeof(buf), v, std::chars_format::fixed, 2);
    if (r1.ec == std::errc()) {
        std::from_chars(buf, r1.ptr, rv);
    }
#else
    int n = std::snprintf(buf, sizeof(buf), "%.2f", v);
    if (n > 0 && static_cast<size_t>(n) < sizeof(buf)) {
        rv = std::strtod(buf, nullptr);
    }
#endif
    return rv;
}

template <typename It, typename Fn>
inline double float_sum(It first, It last, Fn&& fn, bool compensated) noexcept {
    if (!compensated) {
        double s = 0.0;
        for (; first != last; ++first) s += fn(*first);
        return s;
    }
    double s = 0.0;
    double c = 0.0;
    for (; first != last; ++first) {
        double x = fn(*first);
        double t = s + x;
        if (std::fabs(s) >= std::fabs(x)) {
            c += (s - t) + x;
        } else {
            c += (x - t) + s;
        }
        s = t;
    }
    return s + c;
}

// Always call libm pow (compiled with -fno-builtin-pow) to match CPython float_pow bit-for-bit
// (e.g. 0.9477 ** 2 == 0.8981352899999999 via libm pow vs 0.89813529 via x * x).
inline double pow_small_int(double x, int n) noexcept {
    return std::pow(x, static_cast<double>(n));
}

inline void two_prod_dd(double a, double b, double& hi, double& lo) noexcept {
    constexpr double SPLIT = 134217729.0;  // 2^27 + 1 (Veltkamp split; exact with -ffp-contract=off)
    double ca = SPLIT * a;
    double a_hi = ca - (ca - a);
    double a_lo = a - a_hi;
    double cb = SPLIT * b;
    double b_hi = cb - (cb - b);
    double b_lo = b - b_hi;
    hi = a * b;
    lo = ((a_hi * b_hi - hi) + a_hi * b_lo + a_lo * b_hi) + a_lo * b_lo;
}

inline void two_sum_dd(double a, double b, double& s, double& e) noexcept {
    s = a + b;
    double v = s - a;
    e = (a - (s - v)) + (b - v);
}

// Bit-exact replacement for std::hypot matching CPython 3.8+ `math.hypot(x, y)` (correctly-rounded
// double-double Euclidean norm, independent of glibc/libm `hypot` 1-ULP differences across runners).
inline double hypot_py(double x, double y) noexcept {
    x = std::fabs(x);
    y = std::fabs(y);
    if (std::isinf(x) || std::isinf(y)) return INFINITY;
    if (std::isnan(x) || std::isnan(y)) return NAN;
    if (x < y) std::swap(x, y);
    if (x == 0.0 || y == 0.0) return x;
    int exp = 0;
    double sx = std::frexp(x, &exp);
    double sy = std::ldexp(y, -exp);
    if (sy <= sx * 1e-17) return x;
    double xx_hi, xx_lo, yy_hi, yy_lo;
    two_prod_dd(sx, sx, xx_hi, xx_lo);
    two_prod_dd(sy, sy, yy_hi, yy_lo);
    double s_hi, s_lo;
    two_sum_dd(xx_hi, yy_hi, s_hi, s_lo);
    s_lo += xx_lo + yy_lo;
    double t_hi, t_lo;
    two_sum_dd(s_hi, s_lo, t_hi, t_lo);
    double r = std::sqrt(t_hi);
    double r2_hi, r2_lo;
    two_prod_dd(r, r, r2_hi, r2_lo);
    double rem = (t_hi - r2_hi) + (t_lo - r2_lo);
    double dr = rem / (2.0 * r);
    return std::ldexp(r + dr, exp);
}

inline double enemy_armour_red_cpp(double armour, double raw_hit, double max_dr = 0.75) noexcept {
    if (armour == 0.0 && raw_hit == 0.0) return 0.0;
    double pct;
    if (armour < 0.0) {
        double a = -armour;
        pct = -(a / (a + raw_hit * 10.0) * 100.0);
    } else {
        pct = armour / (armour + raw_hit * 10.0) * 100.0;
    }
    double dr = pct / 100.0;
    return dr < max_dr ? dr : max_dr;
}

// FIFO queue backed by std::vector with lazy compaction; preserves exact element order.
template <typename T>
struct EvQueue {
    std::vector<T> buf;
    size_t head = 0;

    bool empty() const noexcept { return head >= buf.size(); }
    size_t size() const noexcept { return buf.size() - head; }
    const T* data() const noexcept { return buf.data() + head; }
    T* data() noexcept { return buf.data() + head; }
    const T& front() const noexcept { return buf[head]; }
    const T& back() const noexcept { return buf.back(); }
    T& back() noexcept { return buf.back(); }
    const T& operator[](size_t i) const noexcept { return buf[head + i]; }

    void clear() noexcept {
        buf.clear();
        head = 0;
    }

    void push_back(const T& v) {
        buf.push_back(v);
    }

    void drop_front(size_t k) noexcept {
        head += k;
        if (head >= buf.size()) {
            buf.clear();
            head = 0;
        } else if (head >= 64 && head * 2 >= buf.size()) {
            size_t rem = buf.size() - head;
            std::memmove(buf.data(), buf.data() + head, rem * sizeof(T));
            buf.resize(rem);
            head = 0;
        }
    }

    template <typename Pred>
    void filter_in_place(Pred&& keep) noexcept {
        size_t n = size();
        if (n == 0) return;
        size_t w = 0;
        for (size_t i = 0; i < n; ++i) {
            if (keep(buf[head + i])) {
                if (w != i) buf[head + w] = buf[head + i];
                ++w;
            }
        }
        buf.resize(head + w);
        if (w == 0) {
            buf.clear();
            head = 0;
        }
    }
};

struct TimeVal {
    double t;
    double v;
};

// Shade entry: remaining duration, ready-at time, its Volatile Shades explosion hit (0.0 unless its CREATOR skill
// is linked to Volatile Shades; `Volatile_Shades.txt:13,18-20`: only Shades created by the supported Skill explode,
// and the explosion copies the creator skill gem's level), and whether the Shade is physically at the current pack
// (`Shroud.txt:48-51` spawns Shades at your previous location and carried-over Shades stay at Pack N-1 until a Final
// Strike's Shade Dash teleports them onto Pack N per `Shadow_Assault.txt:16`).
struct ShadeEntry {
    double t;
    double v;
    double vol_hit;
    bool at_pack = true;
};

struct BleedEv {
    double ex;
    double q;
    double dps;
};

struct PartialSeg {
    double st;
    double ex;
    double q;
};

struct HitSourceFlagsCpp {
    bool can_chill;
    bool can_freeze;
    bool can_shock;
    bool can_ignite;
    bool can_bleed;
    bool can_blind;
    bool can_grant_unbound_fury;
    bool is_player;
    bool is_shade;
    int32_t source_skill;
};

struct AilmentConsts {
    double freeze_dmg_scale;
    double chill_eff_frac;
    double chill_min_mag;
    double shock_chance_mult;
    double ignite_chance_mult;
    double flam_dur_s;
    double bleed_base_dps_frac;
    double bleed_dur_monster_s;
    double bleed_aggravated_mult;
    double blind_less_ev_acc_frac;
};

struct AilmentTrackerCpp {
    double ailment_threshold = 71303.0;
    double poise_threshold = 236905.0;
    double boss_poise_mult = 56.28;
    double freeze_buildup_mult = 1.0;
    double freeze_dur_mult = 1.0;
    double chill_dur_mult = 1.0;
    double chill_mag_mult = 1.0;
    double shock_chance_mult = 1.0;
    double shock_val = 0.20;
    double shock_dur_mult = 1.0;
    double shock_val_crit = 0.20;
    double ignite_chance_mult = 1.0;
    double bleed_chance = 0.0;
    double bleed_mag_mult = 1.0;
    double bleed_dur_mult = 1.0;
    double bleed_faster_mult = 1.0;
    bool bleed_aggravated = false;
    double frozen_cold_taken_add = 0.0;
    double blind_chance_on_hit = 0.0;
    double blind_effect_mult = 1.0;
    double blind_dur = 4.0;
    bool use_unbound = false;
    bool has_ice_bite2 = false;
    bool has_harness = false;
    double harness_inc_per_ailment = 20.0;
    bool track_echoing = true;
    bool track_crit_8s = true;
    bool create_chilled_ground_on_freeze = false;
    bool create_shocked_ground_on_shock = false;
    int32_t ice_bite_source_skill = -1;  // -1 = None

    AilmentConsts c{};

    // Dynamic state
    double unb_fury = 0.0;
    double freeze_buildup = 0.0;
    int32_t freeze_count = 0;
    int32_t ss_freezes = 0;
    double last_freeze_t = -100.0;
    double freeze_start_t = -100.0;
    bool frozen_by_player = false;
    double chill_until_t = -1.0;
    double chilled_ground_until_t = -1.0;
    double freeze_until_t = -1.0;
    double ice_bite_until_t = -1.0;
    double last_player_chill_t = -1e9;
    double last_player_shock_t = -1e9;
    double last_player_ignite_t = -1e9;
    double last_crit_t = -1e9;
    double last_hit_t = -1e9;
    double shroud_blind_start_t = -1e9;
    double shroud_blind_until_t = -1.0;

    std::vector<TimeVal> chill_windows;
    std::vector<TimeVal> chilled_ground_windows;
    std::vector<TimeVal> freeze_windows;
    std::vector<TimeVal> player_freeze_windows;

    EvQueue<TimeVal> shock_events;
    EvQueue<double> shock_qs;
    bool shock_monotonic = true;
    double shock_last_ex = -1e18;
    EvQueue<TimeVal> shock_crit_events;
    EvQueue<TimeVal> shocked_ground_events;

    EvQueue<TimeVal> flam_events;
    double flam_sum = 0.0;

    EvQueue<TimeVal> ignite_events;
    EvQueue<BleedEv> bleed_events;
    EvQueue<TimeVal> player_shock_rec_events;
    EvQueue<TimeVal> player_ignite_rec_events;
    EvQueue<TimeVal> crit_8s_events;
    EvQueue<TimeVal> blind_events;

    double last_pruned_t = -1e18;

    // Reusable scratch for integration
    mutable std::vector<PartialSeg> scr_partial;
    mutable std::vector<double> scr_cuts;
    mutable std::vector<TimeVal> scr_wins;
    mutable std::vector<TimeVal> scr_bleed_q;

    void prune_tv(EvQueue<TimeVal>& q, double cutoff) noexcept {
        if (!q.empty() && q.front().t <= cutoff) {
            if (q.back().t <= cutoff) {
                q.clear();
                return;
            }
            size_t i = 1;
            size_t n = q.size();
            const TimeVal* d = q.data();
            while (i < n && d[i].t <= cutoff) ++i;
            q.drop_front(i);
        }
    }

    void prune(double now_t) noexcept {
        if (now_t == last_pruned_t) return;
        last_pruned_t = now_t;
        double cutoff = now_t + 1e-9;

        if (!shock_events.empty() && shock_events.front().t <= cutoff) {
            if (shock_monotonic && shock_events.back().t <= cutoff) {
                shock_events.clear();
                shock_qs.clear();
                shock_last_ex = -1e18;
            } else if (shock_monotonic) {
                size_t i = 1;
                size_t n = shock_events.size();
                const TimeVal* d = shock_events.data();
                while (i < n && d[i].t <= cutoff) ++i;
                shock_events.drop_front(i);
                shock_qs.drop_front(i);
            } else {
                shock_events.filter_in_place([cutoff](const TimeVal& e) { return e.t > cutoff; });
                shock_qs.clear();
            }
        }
        prune_tv(shock_crit_events, cutoff);
        prune_tv(shocked_ground_events, cutoff);

        if (!flam_events.empty() && flam_events.front().t <= cutoff) {
            if (flam_events.back().t <= cutoff) {
                flam_events.clear();
                flam_sum = 0.0;
            } else {
                size_t i = 1;
                size_t n = flam_events.size();
                const TimeVal* d = flam_events.data();
                while (i < n && d[i].t <= cutoff) ++i;
                double sub = 0.0;
                for (size_t j = 0; j < i; ++j) sub += d[j].v;
                flam_events.drop_front(i);
                flam_sum -= sub;
                if (flam_sum < 1.5) {
                    double s = 0.0;
                    const TimeVal* d2 = flam_events.data();
                    size_t n2 = flam_events.size();
                    for (size_t j = 0; j < n2; ++j) s += d2[j].v;
                    flam_sum = s;
                }
            }
        }

        prune_tv(ignite_events, cutoff);
        if (!bleed_events.empty() && bleed_events.front().ex <= cutoff) {
            if (bleed_events.back().ex <= cutoff) {
                bleed_events.clear();
            } else {
                size_t i = 1;
                size_t n = bleed_events.size();
                const BleedEv* d = bleed_events.data();
                while (i < n && d[i].ex <= cutoff) ++i;
                bleed_events.drop_front(i);
            }
        }
        prune_tv(player_shock_rec_events, cutoff);
        prune_tv(player_ignite_rec_events, cutoff);
        prune_tv(crit_8s_events, cutoff);
        prune_tv(blind_events, cutoff);
    }

    void on_shroud_cast(double now_t, bool applies_blind, bool hits_target) noexcept {
        if (hits_target && now_t > last_hit_t) last_hit_t = now_t;
        if (applies_blind) {
            shroud_blind_start_t = now_t;
            double end_t = now_t + blind_dur;
            if (end_t > shroud_blind_until_t) shroud_blind_until_t = end_t;
        }
    }

    static inline void push_or_mul(EvQueue<TimeVal>& q, double ex, double qv) {
        if (!q.empty() && q.back().t == ex) {
            q.back().v *= qv;
        } else {
            q.push_back({ex, qv});
        }
    }

    void on_hit_group_pos(
        double now_t,
        int n_h,
        double total_dmg,
        double cold_dmg,
        double fire_dmg,
        double light_dmg,
        double phys_pre_mit_dmg,
        const HitSourceFlagsCpp& flags,
        bool unb_on,
        bool in_steady,
        double p_hit_crit,
        double bleed_chance_override,  // < 0 means None
        bool enemy_moving,
        int32_t source_skill  // -2 means use flags.source_skill
    ) {
        prune(now_t);
        if (n_h <= 0 || total_dmg <= 0.0) return;

        bool is_player = flags.is_player;
        if (is_player) {
            if (now_t > last_hit_t) last_hit_t = now_t;
            if (p_hit_crit > 0.0) {
                if (now_t > last_crit_t) last_crit_t = now_t;
                if (track_crit_8s) {
                    double q_nc = pow_small_int(1.0 - std::min(1.0, p_hit_crit), n_h);
                    push_or_mul(crit_8s_events, now_t + 8.0, q_nc);
                }
            }
        }

        double dn = static_cast<double>(n_h);
        double per_tot = total_dmg / dn;
        double per_cold = unb_on ? per_tot : (cold_dmg > 0.0 ? cold_dmg / dn : 0.0);
        double per_fire = unb_on ? per_tot : (fire_dmg > 0.0 ? fire_dmg / dn : 0.0);
        double per_light = unb_on ? per_tot : (light_dmg > 0.0 ? light_dmg / dn : 0.0);
        double per_phys = phys_pre_mit_dmg > 0.0 ? phys_pre_mit_dmg / dn : 0.0;

        if (flags.can_freeze && now_t >= freeze_until_t && per_cold > 0.0) {
            if (now_t - last_freeze_t > 30.0) freeze_count = 0;
            double diminish = std::pow(1.5, static_cast<double>(freeze_count));
            if (diminish > 4.0) diminish = 4.0;
            double eff_th = std::floor(poise_threshold * (boss_poise_mult * diminish));
            double step_frac = (eff_th > 0.0) ? (c.freeze_dmg_scale * (per_cold * dn) * freeze_buildup_mult / eff_th) : 0.0;
            if (step_frac > 0.0) {
                freeze_buildup += step_frac;
                if (freeze_buildup >= 1.0) {
                    freeze_buildup = 0.0;
                    ++freeze_count;
                    if (in_steady) ++ss_freezes;
                    last_freeze_t = now_t;
                    freeze_start_t = now_t;
                    double f_dur = std::max(0.1, freeze_dur_mult);
                    double f_end = now_t + 4.0 * f_dur;
                    freeze_until_t = f_end;
                    freeze_windows.push_back({now_t, f_end});
                    frozen_by_player = is_player;
                    if (is_player) player_freeze_windows.push_back({now_t, f_end});
                    if (create_chilled_ground_on_freeze) {
                        double cg_end = now_t + 6.0;
                        if (cg_end > chilled_ground_until_t) chilled_ground_until_t = cg_end;
                        if (!chilled_ground_windows.empty() && chilled_ground_windows.back().t <= now_t && now_t <= chilled_ground_windows.back().v) {
                            if (cg_end > chilled_ground_windows.back().v) chilled_ground_windows.back().v = cg_end;
                        } else {
                            chilled_ground_windows.push_back({now_t, cg_end});
                        }
                    }
                    if (has_ice_bite2) {
                        int32_t eff_src = (source_skill != -2) ? source_skill : flags.source_skill;
                        if (ice_bite_source_skill == -1 || eff_src == ice_bite_source_skill) {
                            double ib_end = now_t + 9.0;
                            if (ib_end > ice_bite_until_t) ice_bite_until_t = ib_end;
                        }
                    }
                    if (is_player && flags.can_grant_unbound_fury && use_unbound && !unb_on) {
                        double uf = unb_fury + 6.0;
                        unb_fury = (uf < 100.0) ? uf : 100.0;
                    }
                }
            }
        }

        double ail_th = ailment_threshold;
        bool did_chill = false;
        if (flags.can_chill && per_cold > 0.0 && ail_th > 0.0) {
            double cmag = c.chill_eff_frac * (per_cold / ail_th) * chill_mag_mult;
            if (cmag >= c.chill_min_mag) {
                did_chill = true;
                double c_dur = std::max(0.1, chill_dur_mult);
                double c_end = now_t + 8.0 * c_dur;
                if (c_end > chill_until_t) chill_until_t = c_end;
                if (!chill_windows.empty() && chill_windows.back().t <= now_t && now_t <= chill_windows.back().v) {
                    if (c_end > chill_windows.back().v) chill_windows.back().v = c_end;
                } else {
                    chill_windows.push_back({now_t, c_end});
                }
                if (is_player && now_t > last_player_chill_t) last_player_chill_t = now_t;
            }
        }

        double p_sh_1 = 0.0;
        if (flags.can_shock && per_light > 0.0 && ail_th > 0.0) {
            p_sh_1 = c.shock_chance_mult * (per_light / ail_th) * shock_chance_mult;
            if (p_sh_1 > 1.0) p_sh_1 = 1.0;
            if (p_sh_1 > 0.0) {
                double sh_dur = 8.0 * std::max(0.1, shock_dur_mult);
                double q_sh = pow_small_int(1.0 - p_sh_1, n_h);
                double ex_sh = now_t + sh_dur;
                if (!shock_events.empty() && shock_events.back().t == ex_sh) {
                    double nq = shock_events.back().v * q_sh;
                    shock_events.back().v = nq;
                    if (!shock_qs.empty()) shock_qs.back() = nq;
                } else {
                    if (ex_sh < shock_last_ex) {
                        shock_monotonic = false;
                    } else {
                        shock_last_ex = ex_sh;
                    }
                    shock_events.push_back({ex_sh, q_sh});
                    if (shock_monotonic) shock_qs.push_back(q_sh);
                }
                if (create_shocked_ground_on_shock) {
                    double p_sg_1 = 0.25 * p_sh_1;
                    if (p_sg_1 > 0.0) {
                        double q_sg = pow_small_int(1.0 - p_sg_1, n_h);
                        push_or_mul(shocked_ground_events, now_t + 6.0, q_sg);
                    }
                }
                if (is_player) {
                    if (shock_val_crit > shock_val + 1e-12 && p_hit_crit > 0.0) {
                        double p_cr_sh = std::clamp(p_hit_crit, 0.0, 1.0) * p_sh_1;
                        if (p_cr_sh > 0.0) {
                            double q_cr_sh = pow_small_int(1.0 - p_cr_sh, n_h);
                            push_or_mul(shock_crit_events, ex_sh, q_cr_sh);
                        }
                    }
                    if (now_t > last_player_shock_t) last_player_shock_t = now_t;
                    if (track_echoing) {
                        push_or_mul(player_shock_rec_events, now_t + 4.0, q_sh);
                    }
                }
            }
        }

        double sum_p_ig = 0.0;
        if (flags.can_ignite && per_fire > 0.0 && ail_th > 0.0) {
            double cur_flam = flam_sum;
            double flam_1 = c.ignite_chance_mult * (per_fire / ail_th) * ignite_chance_mult;
            if (flam_1 > 0.0) {
                double q_ig;
                if (cur_flam >= 1.0) {
                    q_ig = 0.0;
                    sum_p_ig = dn;
                } else {
                    q_ig = 1.0;
                    for (int k = 0; k < n_h; ++k) {
                        cur_flam += flam_1;
                        double p_ig_k = (cur_flam < 1.0) ? cur_flam : 1.0;
                        q_ig *= 1.0 - p_ig_k;
                        sum_p_ig += p_ig_k;
                    }
                }
                double ex_fl = now_t + c.flam_dur_s;
                double fl_add = dn * flam_1;
                if (!flam_events.empty() && flam_events.back().t == ex_fl) {
                    flam_events.back().v += fl_add;
                } else {
                    flam_events.push_back({ex_fl, fl_add});
                }
                flam_sum += fl_add;
                if (q_ig < 1.0 - 1e-12) {
                    push_or_mul(ignite_events, now_t + 5.0, q_ig);
                    if (is_player) {
                        if (now_t > last_player_ignite_t) last_player_ignite_t = now_t;
                        if (track_echoing) {
                            push_or_mul(player_ignite_rec_events, now_t + 4.0, q_ig);
                        }
                    }
                }
            }
        }

        double p_bleed = (bleed_chance_override < 0.0) ? bleed_chance : bleed_chance_override;
        if (flags.can_bleed && p_bleed > 0.0 && per_phys > 0.0) {
            double p_b = std::clamp(p_bleed, 0.0, 1.0);
            double q_b = pow_small_int(1.0 - p_b, n_h);
            double agg_mult = (bleed_aggravated || enemy_moving) ? c.bleed_aggravated_mult : 1.0;
            double b_dps = per_phys * c.bleed_base_dps_frac * bleed_mag_mult * bleed_faster_mult * agg_mult;
            double b_dur = c.bleed_dur_monster_s * std::max(0.1, bleed_dur_mult) / std::max(0.1, bleed_faster_mult);
            bleed_events.push_back({now_t + b_dur, q_b, b_dps});
        }

        if (flags.can_blind && blind_chance_on_hit > 0.0) {
            double q_bl = pow_small_int(1.0 - std::min(1.0, blind_chance_on_hit), n_h);
            push_or_mul(blind_events, now_t + blind_dur, q_bl);
        }

        if (is_player && flags.can_grant_unbound_fury && use_unbound && !unb_on) {
            double fury_gain = (did_chill ? dn : 0.0) + (dn * p_sh_1) + sum_p_ig;
            double uf = unb_fury + fury_gain;
            unb_fury = (uf < 100.0) ? uf : 100.0;
        }
    }

    static inline double queue_prob(const TimeVal* d, size_t n, double now_t, double dur) noexcept {
        if (n == 0) return 0.0;
        double q_tot = 1.0;
        for (size_t i = n; i-- > 0;) {
            double ex = d[i].t;
            if ((ex - dur) - 1e-9 <= now_t && now_t < ex - 1e-9) {
                double q = d[i].v;
                if (q == 0.0) return 1.0;
                q_tot *= q;
                if (q_tot == 0.0) return 1.0;
            }
        }
        return 1.0 - q_tot;
    }

    inline double shock_prob_fast(double now_t) const noexcept {
        size_t n = shock_events.size();
        double p_sh = 0.0;
        if (n > 0) {
            double sh_dur = 8.0 * std::max(0.1, shock_dur_mult);
            if (shock_monotonic && shock_qs.size() == n && shock_events.front().t - 1e-9 > now_t && (shock_events.back().t - sh_dur) - 1e-9 <= now_t) {
                const double* qs = shock_qs.data();
                double prod = 1.0;
                for (size_t i = 0; i < n; ++i) prod *= qs[i];
                p_sh = 1.0 - prod;
            } else {
                p_sh = queue_prob(shock_events.data(), n, now_t, sh_dur);
            }
        }
        if (!shocked_ground_events.empty()) {
            double p_sg = queue_prob(shocked_ground_events.data(), shocked_ground_events.size(), now_t, 6.0);
            if (p_sg > 0.0) p_sh = 1.0 - (1.0 - p_sh) * (1.0 - p_sg);
        }
        return p_sh;
    }

    inline double shock_crit_prob(double now_t) const noexcept {
        if (shock_crit_events.empty()) return 0.0;
        double sh_dur = 8.0 * std::max(0.1, shock_dur_mult);
        return queue_prob(shock_crit_events.data(), shock_crit_events.size(), now_t, sh_dur);
    }

    inline double bleed_prob(double now_t) const noexcept {
        size_t n = bleed_events.size();
        if (n == 0) return 0.0;
        double b_dur = c.bleed_dur_monster_s * std::max(0.1, bleed_dur_mult) / std::max(0.1, bleed_faster_mult);
        double q_tot = 1.0;
        const BleedEv* d = bleed_events.data();
        for (size_t i = 0; i < n; ++i) {
            if ((d[i].ex - b_dur) - 1e-9 <= now_t && now_t < d[i].ex - 1e-9) {
                q_tot *= d[i].q;
                if (q_tot == 0.0) return 1.0;
            }
        }
        return 1.0 - q_tot;
    }

    static inline bool in_any_window(const std::vector<TimeVal>& ws, double now_t) noexcept {
        for (size_t i = ws.size(); i-- > 0;) {
            if (ws[i].t - 1e-9 <= now_t && now_t < ws[i].v - 1e-9) return true;
        }
        return false;
    }

    inline bool is_frozen_by_player(double now_t) const noexcept {
        if (!player_freeze_windows.empty()) return in_any_window(player_freeze_windows, now_t);
        return frozen_by_player && freeze_start_t <= now_t && now_t < freeze_until_t - 1e-9;
    }

    inline double cold_taken_add(double now_t) const noexcept {
        return is_frozen_by_player(now_t) ? frozen_cold_taken_add : 0.0;
    }

    inline double p_any_ailment(double now_t) const noexcept {
        if (in_any_window(chill_windows, now_t) || in_any_window(chilled_ground_windows, now_t) || in_any_window(freeze_windows, now_t)) {
            return 1.0;
        }
        double p_sh = shock_prob_fast(now_t);
        double p_ig = queue_prob(ignite_events.data(), ignite_events.size(), now_t, 5.0);
        double p_bl = bleed_prob(now_t);
        return 1.0 - (1.0 - p_sh) * (1.0 - p_ig) * (1.0 - p_bl);
    }

    inline double p_ele_ailment(double now_t) const noexcept {
        if (in_any_window(chill_windows, now_t) || in_any_window(chilled_ground_windows, now_t) || in_any_window(freeze_windows, now_t)) {
            return 1.0;
        }
        double p_sh = shock_prob_fast(now_t);
        double p_ig = queue_prob(ignite_events.data(), ignite_events.size(), now_t, 5.0);
        return 1.0 - (1.0 - p_sh) * (1.0 - p_ig);
    }

    inline double p_crit_8s(double now_t) const noexcept {
        size_t n = crit_8s_events.size();
        if (n == 0) return 0.0;
        const TimeVal& last = crit_8s_events.back();
        if (last.v == 0.0 && (last.t - 8.0) - 1e-9 <= now_t && now_t < last.t - 1e-9) return 1.0;
        return queue_prob(crit_8s_events.data(), n, now_t, 8.0);
    }

    inline void echoing_probs(double now_t, double& p_ch, double& p_sh, double& p_ig) const noexcept {
        p_ch = (last_player_chill_t <= now_t && (now_t - last_player_chill_t) <= 4.0 + 1e-9) ? 1.0 : 0.0;
        p_sh = queue_prob(player_shock_rec_events.data(), player_shock_rec_events.size(), now_t, 4.0);
        p_ig = queue_prob(player_ignite_rec_events.data(), player_ignite_rec_events.size(), now_t, 4.0);
    }

    inline double blind_prob_total(double now_t) const noexcept {
        double p_on_hit = queue_prob(blind_events.data(), blind_events.size(), now_t, blind_dur);
        double p_shroud = (shroud_blind_start_t <= now_t && now_t < shroud_blind_until_t - 1e-9) ? 1.0 : 0.0;
        return (p_shroud >= 1.0) ? 1.0 : p_on_hit;
    }

    inline double p_ignite_now(double now_t) const noexcept {
        size_t n_ig = ignite_events.size();
        if (n_ig == 0) return 0.0;
        const TimeVal& last = ignite_events.back();
        if (last.v == 0.0 && (last.t - 5.0) - 1e-9 <= now_t && now_t < last.t - 1e-9) return 1.0;
        return queue_prob(ignite_events.data(), n_ig, now_t, 5.0);
    }

    inline bool is_chilled_now(double now_t) const noexcept {
        if (!chill_windows.empty()) {
            const auto& last = chill_windows.back();
            if (last.t - 1e-9 <= now_t && now_t < last.v - 1e-9) return true;
            if (chill_windows.size() > 1 && in_any_window(chill_windows, now_t)) return true;
        }
        if (!chilled_ground_windows.empty()) {
            const auto& last = chilled_ground_windows.back();
            if (last.t - 1e-9 <= now_t && now_t < last.v - 1e-9) return true;
            if (chilled_ground_windows.size() > 1 && in_any_window(chilled_ground_windows, now_t)) return true;
        }
        return false;
    }

    inline bool is_frozen_now(double now_t) const noexcept {
        if (freeze_windows.empty()) return false;
        const auto& last = freeze_windows.back();
        if (last.t - 1e-9 <= now_t && now_t < last.v - 1e-9) return true;
        if (now_t >= freeze_until_t - 1e-9) return false;
        return freeze_windows.size() > 1 && in_any_window(freeze_windows, now_t);
    }

    inline void taken_and_harness(double now_t, double& taken, double& harness_add, double& exp_ail) const noexcept {
        double p_sh = shock_prob_fast(now_t);
        if (shock_val_crit > shock_val + 1e-12) {
            double p_sh_cr = std::min(p_sh, shock_crit_prob(now_t));
            taken = 1.0 + p_sh * shock_val + p_sh_cr * (shock_val_crit - shock_val);
        } else {
            taken = 1.0 + p_sh * shock_val;
        }
        double p_ig;
        size_t n_ig = ignite_events.size();
        if (n_ig == 0) {
            p_ig = 0.0;
        } else {
            const TimeVal& last = ignite_events.back();
            if (last.v == 0.0 && (last.t - 5.0) - 1e-9 <= now_t && now_t < last.t - 1e-9) {
                p_ig = 1.0;
            } else {
                p_ig = queue_prob(ignite_events.data(), n_ig, now_t, 5.0);
            }
        }
        bool chill_on = false;
        if (!chill_windows.empty()) {
            const auto& last = chill_windows.back();
            if (last.t - 1e-9 <= now_t && now_t < last.v - 1e-9) {
                chill_on = true;
            } else if (now_t >= last.v - 1e-9 && chill_windows.size() == 1) {
                chill_on = false;
            } else {
                chill_on = chill_windows.size() > 1 && in_any_window(chill_windows, now_t);
            }
        }
        if (!chill_on && !chilled_ground_windows.empty()) {
            const auto& last = chilled_ground_windows.back();
            if (last.t - 1e-9 <= now_t && now_t < last.v - 1e-9) {
                chill_on = true;
            } else if (now_t >= chilled_ground_until_t - 1e-9) {
                chill_on = false;
            } else {
                chill_on = chilled_ground_windows.size() > 1 && in_any_window(chilled_ground_windows, now_t);
            }
        }
        bool frz_on = false;
        if (!freeze_windows.empty()) {
            const auto& last = freeze_windows.back();
            if (last.t - 1e-9 <= now_t && now_t < last.v - 1e-9) {
                frz_on = true;
            } else if (now_t >= freeze_until_t - 1e-9) {
                frz_on = false;
            } else {
                frz_on = freeze_windows.size() > 1 && in_any_window(freeze_windows, now_t);
            }
        }
        exp_ail = (chill_on ? 1.0 : 0.0) + (frz_on ? 1.0 : 0.0) + p_sh + p_ig;
        harness_add = has_harness ? (harness_inc_per_ailment * exp_ail) : 0.0;
    }

    double integrate_queue(const TimeVal* d, size_t n, double dur, double t_start, double t_end) const {
        double dt = t_end - t_start;
        if (dt <= 1e-12 || n == 0) return 0.0;
        double lo_ex = t_start + 5e-10;
        double hi_st = t_end + 2e-9;
        double full_st = t_start - 2e-9;
        double full_ex = t_end + 2e-9;
        if (d[n - 1].v == 0.0 && d[n - 1].t >= full_ex && (d[n - 1].t - dur) <= full_st) return dt;
        double cut_lo = t_start + 1e-12;
        double cut_hi = t_end - 1e-12;
        double base_q = 1.0;
        scr_partial.clear();
        scr_cuts.clear();
        bool has_cuts = false;
        for (size_t i = 0; i < n; ++i) {
            double ex = d[i].t;
            double q = d[i].v;
            if (ex <= lo_ex) continue;
            double st = ex - dur;
            if (st >= hi_st) continue;
            if (st <= full_st && ex >= full_ex) {
                base_q *= q;
                if (base_q == 0.0) return dt;
            } else {
                scr_partial.push_back({st, ex, q});
                if (st > cut_lo && st < cut_hi) {
                    if (!has_cuts) { scr_cuts.push_back(t_start); scr_cuts.push_back(t_end); has_cuts = true; }
                    scr_cuts.push_back(st);
                }
                if (ex > cut_lo && ex < cut_hi) {
                    if (!has_cuts) { scr_cuts.push_back(t_start); scr_cuts.push_back(t_end); has_cuts = true; }
                    scr_cuts.push_back(ex);
                }
            }
        }
        if (scr_partial.empty()) return dt * (1.0 - base_q);
        if (!has_cuts) {
            double m = 0.5 * (t_start + t_end);
            double q_tot = base_q;
            for (const auto& ps : scr_partial) {
                if (ps.st - 1e-9 <= m && m < ps.ex - 1e-9) q_tot *= ps.q;
            }
            return dt * (1.0 - q_tot);
        }
        std::sort(scr_cuts.begin(), scr_cuts.end());
        double total = 0.0;
        double prev = scr_cuts[0];
        for (size_t i = 1; i < scr_cuts.size(); ++i) {
            double cur = scr_cuts[i];
            double w = cur - prev;
            if (w > 1e-12) {
                double m = 0.5 * (prev + cur);
                double q_tot = base_q;
                for (const auto& ps : scr_partial) {
                    if (ps.st - 1e-9 <= m && m < ps.ex - 1e-9) q_tot *= ps.q;
                }
                total += w * (1.0 - q_tot);
            }
            prev = cur;
        }
        return total;
    }

    static double window_strict(double a, double b, double t_start, double t_end, double dt) noexcept {
        if (b <= t_start - 2e-9 || a >= t_end + 2e-9) return 0.0;
        if (a <= t_start - 2e-9 && b >= t_end + 2e-9) return dt;
        double cut_lo = t_start + 1e-12;
        double cut_hi = t_end - 1e-12;
        double pts[4];
        int np = 0;
        pts[np++] = t_start;
        if (a > cut_lo && a < cut_hi) pts[np++] = a;
        if (b > cut_lo && b < cut_hi) pts[np++] = b;
        pts[np++] = t_end;
        if (np == 4 && pts[1] > pts[2]) std::swap(pts[1], pts[2]);
        double tot = 0.0;
        for (int i = 0; i < np - 1; ++i) {
            double u = pts[i], v = pts[i + 1], w = v - u;
            if (w > 1e-12 && a <= 0.5 * (u + v) && 0.5 * (u + v) < b - 1e-9) tot += w;
        }
        return tot;
    }

    static double window_recent(double a, double t_start, double t_end, double dt) noexcept {
        double b = a + 4.0;
        if (b <= t_start - 2e-9 || a >= t_end + 2e-9) return 0.0;
        if (a <= t_start - 2e-9 && b >= t_end + 2e-9) return dt;
        double cut_lo = t_start + 1e-12;
        double cut_hi = t_end - 1e-12;
        double pts[4];
        int np = 0;
        pts[np++] = t_start;
        if (a > cut_lo && a < cut_hi) pts[np++] = a;
        if (b > cut_lo && b < cut_hi) pts[np++] = b;
        pts[np++] = t_end;
        double tot = 0.0;
        for (int i = 0; i < np - 1; ++i) {
            double u = pts[i], v = pts[i + 1], w = v - u;
            double m = 0.5 * (u + v);
            if (w > 1e-12 && a <= m && (m - a) <= 4.0 + 1e-9) tot += w;
        }
        return tot;
    }

    double integrate_windows_union(const std::vector<TimeVal>& ws, double t_start, double t_end) const {
        if (ws.empty() || t_end <= t_start + 1e-12) return 0.0;
        scr_wins.clear();
        for (const auto& tv : ws) {
            if (tv.v > t_start + 1e-12 && tv.t < t_end - 1e-12) {
                scr_wins.push_back({std::max(t_start, tv.t), std::min(t_end, tv.v)});
            }
        }
        if (scr_wins.empty()) return 0.0;
        std::sort(scr_wins.begin(), scr_wins.end(), [](const TimeVal& x, const TimeVal& y) {
            return (x.t != y.t) ? (x.t < y.t) : (x.v < y.v);
        });
        double tot = 0.0;
        double cur_a = scr_wins[0].t, cur_b = scr_wins[0].v;
        for (size_t i = 1; i < scr_wins.size(); ++i) {
            if (scr_wins[i].t <= cur_b + 1e-12) {
                if (scr_wins[i].v > cur_b) cur_b = scr_wins[i].v;
            } else {
                tot += std::max(0.0, cur_b - cur_a);
                cur_a = scr_wins[i].t;
                cur_b = scr_wins[i].v;
            }
        }
        tot += std::max(0.0, cur_b - cur_a);
        return tot;
    }

    double integrate_joint_union(
        const TimeVal* q1, size_t n1, double d1,
        const TimeVal* q2, size_t n2, double d2,
        const TimeVal* q3, size_t n3, double d3,
        double t_start, double t_end
    ) const {
        double dt = t_end - t_start;
        if (dt <= 1e-12) return 0.0;
        double lo_ex = t_start + 5e-10;
        double hi_st = t_end + 2e-9;
        double full_st = t_start - 2e-9;
        double full_ex = t_end + 2e-9;
        double cut_lo = t_start + 1e-12;
        double cut_hi = t_end - 1e-12;
        scr_wins.clear();
        scr_partial.clear();
        scr_cuts.clear();
        bool has_cuts = false;

        auto add_cut = [&](double x) {
            if (x > cut_lo && x < cut_hi) {
                if (!has_cuts) { scr_cuts.push_back(t_start); scr_cuts.push_back(t_end); has_cuts = true; }
                scr_cuts.push_back(x);
            }
        };

        const std::vector<TimeVal>* win_lists[3] = {&chill_windows, &chilled_ground_windows, &freeze_windows};
        for (int wl = 0; wl < 3; ++wl) {
            for (const auto& tv : *win_lists[wl]) {
                if (tv.v <= lo_ex || tv.t >= hi_st) continue;
                if (tv.t <= full_st && tv.v >= full_ex) return dt;
                scr_wins.push_back(tv);
                add_cut(tv.t);
                add_cut(tv.v);
            }
        }

        const TimeVal* qs[3] = {q1, q2, q3};
        size_t ns[3] = {n1, n2, n3};
        double ds[3] = {d1, d2, d3};
        for (int qi = 0; qi < 3; ++qi) {
            size_t n = ns[qi];
            if (n == 0) continue;
            const TimeVal* d = qs[qi];
            double dur = ds[qi];
            if (d[n - 1].v == 0.0 && d[n - 1].t >= full_ex && (d[n - 1].t - dur) <= full_st) return dt;
            for (size_t i = 0; i < n; ++i) {
                double ex = d[i].t;
                double q = d[i].v;
                if (ex <= lo_ex) continue;
                double st = ex - dur;
                if (st >= hi_st) continue;
                if (q == 0.0 && st <= full_st && ex >= full_ex) return dt;
                scr_partial.push_back({st, ex, q});
                if (!(st <= full_st && ex >= full_ex)) {
                    add_cut(st);
                    add_cut(ex);
                }
            }
        }

        if (scr_wins.empty() && scr_partial.empty()) return 0.0;
        if (!has_cuts) {
            double m = 0.5 * (t_start + t_end);
            for (const auto& tv : scr_wins) {
                if (tv.t - 1e-9 <= m && m < tv.v - 1e-9) return dt;
            }
            double q_tot = 1.0;
            for (const auto& ps : scr_partial) {
                if (ps.st - 1e-9 <= m && m < ps.ex - 1e-9) {
                    q_tot *= ps.q;
                    if (q_tot == 0.0) return dt;
                }
            }
            return dt * (1.0 - q_tot);
        }
        std::sort(scr_cuts.begin(), scr_cuts.end());
        double total = 0.0;
        double prev = scr_cuts[0];
        for (size_t i = 1; i < scr_cuts.size(); ++i) {
            double cur = scr_cuts[i];
            double w = cur - prev;
            if (w > 1e-12) {
                double m = 0.5 * (prev + cur);
                bool hit_w = false;
                for (const auto& tv : scr_wins) {
                    if (tv.t - 1e-9 <= m && m < tv.v - 1e-9) { hit_w = true; break; }
                }
                if (hit_w) {
                    total += w;
                } else {
                    double q_tot = 1.0;
                    for (const auto& ps : scr_partial) {
                        if (ps.st - 1e-9 <= m && m < ps.ex - 1e-9) {
                            q_tot *= ps.q;
                            if (q_tot == 0.0) break;
                        }
                    }
                    total += w * (1.0 - q_tot);
                }
            }
            prev = cur;
        }
        return total;
    }

    void integrate_combat_uptimes(double t_start, double t_end, double& agile_rec, double& blind_total) const {
        double dt = t_end - t_start;
        if (dt <= 1e-12) { agile_rec = 0.0; blind_total = 0.0; return; }
        agile_rec = (last_hit_t > -1e8) ? window_recent(last_hit_t, t_start, t_end, dt) : 0.0;
        double sh_a = shroud_blind_start_t, sh_b = shroud_blind_until_t;
        bool has_sh = sh_a > -1e8 && sh_b > sh_a;
        if (blind_events.empty()) {
            blind_total = has_sh ? window_strict(sh_a, sh_b, t_start, t_end, dt) : 0.0;
        } else {
            double blind_on_hit = integrate_queue(blind_events.data(), blind_events.size(), blind_dur, t_start, t_end);
            if (!has_sh || sh_b <= t_start - 2e-9 || sh_a >= t_end + 2e-9) {
                blind_total = blind_on_hit;
            } else if (sh_a <= t_start - 2e-9 && sh_b >= t_end + 2e-9) {
                blind_total = dt;
            } else {
                double cut_lo = t_start + 1e-12, cut_hi = t_end - 1e-12;
                double pts[4];
                int np = 0;
                pts[np++] = t_start;
                if (sh_a > cut_lo && sh_a < cut_hi) pts[np++] = sh_a;
                if (sh_b > cut_lo && sh_b < cut_hi) pts[np++] = sh_b;
                pts[np++] = t_end;
                blind_total = 0.0;
                for (int i = 0; i < np - 1; ++i) {
                    double u = pts[i], v = pts[i + 1], w = v - u;
                    if (w > 1e-12) {
                        if (sh_a <= 0.5 * (u + v) && 0.5 * (u + v) < sh_b - 1e-9) {
                            blind_total += w;
                        } else {
                            blind_total += integrate_queue(blind_events.data(), blind_events.size(), blind_dur, u, v);
                        }
                    }
                }
            }
        }
    }

    void add_uptimes(double t_start, double t_end, bool skip_diagnostics, double up_acc[11]) const {
        if (skip_diagnostics) {
            double ag, bl;
            integrate_combat_uptimes(t_start, t_end, ag, bl);
            up_acc[1] += ag;
            up_acc[7] += bl;
            return;
        }
        double dt = t_end - t_start;
        if (dt <= 1e-12) return;
        double biting_frost = !player_freeze_windows.empty()
            ? integrate_windows_union(player_freeze_windows, t_start, t_end)
            : (frozen_by_player ? window_strict(freeze_start_t, freeze_until_t, t_start, t_end, dt) : 0.0);
        double agile_rec = (last_hit_t > -1e8) ? window_recent(last_hit_t, t_start, t_end, dt) : 0.0;
        double echoing_frost = (last_player_chill_t > -1e8) ? window_recent(last_player_chill_t, t_start, t_end, dt) : 0.0;
        double crashing_wave = integrate_queue(crit_8s_events.data(), crit_8s_events.size(), 8.0, t_start, t_end);
        double echoing_thunder = integrate_queue(player_shock_rec_events.data(), player_shock_rec_events.size(), 4.0, t_start, t_end);
        double echoing_flames = integrate_queue(player_ignite_rec_events.data(), player_ignite_rec_events.size(), 4.0, t_start, t_end);
        double b_dur = c.bleed_dur_monster_s * std::max(0.1, bleed_dur_mult) / std::max(0.1, bleed_faster_mult);
        scr_bleed_q.resize(bleed_events.size());
        const BleedEv* bd = bleed_events.data();
        for (size_t i = 0; i < bleed_events.size(); ++i) scr_bleed_q[i] = {bd[i].ex, bd[i].q};
        double bleed_u = integrate_queue(scr_bleed_q.data(), scr_bleed_q.size(), b_dur, t_start, t_end);
        double sh_dur = 8.0 * std::max(0.1, shock_dur_mult);
        double vile_wounds = integrate_joint_union(
            shock_events.data(), shock_events.size(), sh_dur,
            ignite_events.data(), ignite_events.size(), 5.0,
            scr_bleed_q.data(), scr_bleed_q.size(), b_dur,
            t_start, t_end
        );
        double sh_a = shroud_blind_start_t, sh_b = shroud_blind_until_t;
        bool has_sh = sh_a > -1e8 && sh_b > sh_a;
        double blind_shroud = has_sh ? window_strict(sh_a, sh_b, t_start, t_end, dt) : 0.0;
        double blind_on_hit = 0.0;
        double blind_total = blind_shroud;
        if (!blind_events.empty()) {
            blind_on_hit = integrate_queue(blind_events.data(), blind_events.size(), blind_dur, t_start, t_end);
            if (!has_sh || sh_b <= t_start - 2e-9 || sh_a >= t_end + 2e-9) {
                blind_total = blind_on_hit;
            } else if (sh_a <= t_start - 2e-9 && sh_b >= t_end + 2e-9) {
                blind_total = dt;
            } else {
                double cut_lo = t_start + 1e-12, cut_hi = t_end - 1e-12;
                double pts[4];
                int np = 0;
                pts[np++] = t_start;
                if (sh_a > cut_lo && sh_a < cut_hi) pts[np++] = sh_a;
                if (sh_b > cut_lo && sh_b < cut_hi) pts[np++] = sh_b;
                pts[np++] = t_end;
                blind_total = 0.0;
                for (int i = 0; i < np - 1; ++i) {
                    double u = pts[i], v = pts[i + 1], w = v - u;
                    if (w > 1e-12) {
                        if (sh_a <= 0.5 * (u + v) && 0.5 * (u + v) < sh_b - 1e-9) {
                            blind_total += w;
                        } else {
                            blind_total += integrate_queue(blind_events.data(), blind_events.size(), blind_dur, u, v);
                        }
                    }
                }
            }
        }
        up_acc[0] += biting_frost;
        up_acc[1] += agile_rec;
        up_acc[2] += crashing_wave;
        up_acc[3] += vile_wounds;
        up_acc[4] += echoing_frost;
        up_acc[5] += echoing_thunder;
        up_acc[6] += echoing_flames;
        up_acc[7] += blind_total;
        up_acc[8] += blind_on_hit;
        up_acc[9] += blind_shroud;
        up_acc[10] += bleed_u;
    }
};

struct LeechLedgerCpp {
    double pool_max = 100.0;
    double cur = 100.0;
    double start_pool = 100.0;
    double min_pool = 100.0;
    double now_t = 0.0;
    int32_t oom_events = 0;

    double flat_regen_s = 0.0;
    double pct_regen_per_s = 0.0;
    double regen_rate_mult = 1.0;
    double recovery_rate_mult = 1.0;
    double drain_s = 0.0;
    double flask_rate_s = 0.0;

    double leech_pct = 0.0;
    double leech_amount_mult = 1.0;
    double instant_leech_frac = 0.0;
    double leech_hit_cap = 40000.0;
    double leech_res_mod = 0.0684;
    bool vaal_pact = false;

    std::vector<TimeVal> leeches;
    std::vector<TimeVal> recoups;

    double total_spent = 0.0;
    double total_drain_deficit = 0.0;
    double total_regen_effective = 0.0;
    double total_leech_effective = 0.0;
    double total_instant_leech = 0.0;
    double total_recoup_effective = 0.0;
    double total_on_hit_effective = 0.0;
    double total_flask_effective = 0.0;

    void advance_to(double target_t) {
        double t_p = now_t;
        if (target_t <= t_p + 1e-12) return;
        double pm = pool_max;
        double pm_m = pm - 1e-9;
        double c = cur;
        double mp = min_pool;
        double ds = drain_s;
        double base_comb = flat_regen_s + pm * (pct_regen_per_s / 100.0);
        double reg_s = base_comb * regen_rate_mult * recovery_rate_mult;
        if (reg_s < 0.0) reg_s = 0.0;
        double flk_s = flask_rate_s;

        if (leeches.empty() && recoups.empty()) {
            double seg = target_t - t_p;
            double inflow_s = reg_s + flk_s;
            double net_s = inflow_s - ds;
            if (c < pm_m && net_s > 1e-9 && c + net_s * seg >= pm_m) {
                double t_fill = (pm - c) / net_s;
                if (t_fill < 0.0) t_fill = 0.0;
                else if (t_fill > seg) t_fill = seg;
                total_spent += ds * t_fill;
                total_regen_effective += reg_s * t_fill;
                total_flask_effective += flk_s * t_fill;
                c = pm;
                double rem_after = (t_fill > 1e-12) ? (seg - t_fill) : 0.0;
                if (rem_after > 1e-12) {
                    total_spent += ds * rem_after;
                    if (inflow_s > 1e-12) {
                        double frac = (ds * rem_after) / (inflow_s * rem_after);
                        if (frac > 1.0) frac = 1.0;
                        total_regen_effective += reg_s * rem_after * frac;
                        total_flask_effective += flk_s * rem_after * frac;
                    }
                }
            } else if (net_s < -1e-9 && c + net_s * seg < -1e-9) {
                double rem;
                if (c > 1e-9) {
                    double t_empty = c / (-net_s);
                    if (t_empty > seg) t_empty = seg;
                    total_spent += ds * t_empty;
                    total_regen_effective += reg_s * t_empty;
                    total_flask_effective += flk_s * t_empty;
                    c = 0.0;
                    mp = 0.0;
                    rem = seg - t_empty;
                } else {
                    rem = seg;
                }
                if (rem > 1e-12) {
                    total_spent += ds * rem;
                    total_drain_deficit += (-net_s) * rem;
                    total_regen_effective += reg_s * rem;
                    total_flask_effective += flk_s * rem;
                    c = 0.0;
                    mp = 0.0;
                    ++oom_events;
                }
            } else {
                total_spent += ds * seg;
                if (c + net_s * seg >= pm_m) {
                    double eff_needed = ds * seg + (pm > c ? pm - c : 0.0);
                    if (inflow_s > 1e-12) {
                        double frac = eff_needed / (inflow_s * seg);
                        if (frac > 1.0) frac = 1.0;
                        total_regen_effective += reg_s * seg * frac;
                        total_flask_effective += flk_s * seg * frac;
                    }
                    c = pm;
                } else {
                    total_regen_effective += reg_s * seg;
                    total_flask_effective += flk_s * seg;
                    c = c + net_s * seg;
                    if (c < 0.0) c = 0.0;
                    if (c < mp) mp = c;
                }
            }
            cur = c;
            min_pool = mp;
            now_t = target_t;
            return;
        }

        double target_m = target_t - 1e-12;
        while (t_p < target_m) {
            double t_p_eps = t_p + 1e-9;
            if (!leeches.empty() && leeches[0].t <= t_p_eps) {
                size_t w = 0;
                for (size_t r = 0; r < leeches.size(); ++r) {
                    if (leeches[r].t > t_p_eps) { if (w != r) leeches[w] = leeches[r]; ++w; }
                }
                leeches.resize(w);
            }
            if (!recoups.empty() && recoups[0].t <= t_p_eps) {
                size_t w = 0;
                for (size_t r = 0; r < recoups.size(); ++r) {
                    if (recoups[r].t > t_p_eps) { if (w != r) recoups[w] = recoups[r]; ++w; }
                }
                recoups.resize(w);
            }

            double t_nxt = target_t;
            for (const auto& x : leeches) {
                if (x.t > t_p_eps && x.t < target_m && x.t < t_nxt) t_nxt = x.t;
            }
            for (const auto& x : recoups) {
                if (x.t > t_p_eps && x.t < target_m && x.t < t_nxt) t_nxt = x.t;
            }
            double seg = t_nxt - t_p;

            double leech_s = 0.0;
            if (!leeches.empty() && (c < pm_m || vaal_pact)) {
                for (const auto& x : leeches) {
                    if (x.v > leech_s) leech_s = x.v;
                }
            }
            double recoup_s = 0.0;
            for (const auto& x : recoups) recoup_s += x.v;
            double inflow_s = reg_s + flk_s + leech_s + recoup_s;
            double net_s = inflow_s - ds;

            if (c < pm_m && net_s > 1e-9 && c + net_s * seg >= pm_m) {
                double t_fill = (pm - c) / net_s;
                if (t_fill < 0.0) t_fill = 0.0;
                else if (t_fill > seg) t_fill = seg;
                total_spent += ds * t_fill;
                total_regen_effective += reg_s * t_fill;
                total_flask_effective += flk_s * t_fill;
                total_leech_effective += leech_s * t_fill;
                total_recoup_effective += recoup_s * t_fill;
                c = pm;
                if (!vaal_pact) leeches.clear();
                t_p += (t_fill > 1e-12) ? t_fill : seg;
                continue;
            }
            if (net_s < -1e-9 && c + net_s * seg < -1e-9) {
                double rem;
                if (c > 1e-9) {
                    double t_empty = c / (-net_s);
                    if (t_empty > seg) t_empty = seg;
                    total_spent += ds * t_empty;
                    total_regen_effective += reg_s * t_empty;
                    total_flask_effective += flk_s * t_empty;
                    total_leech_effective += leech_s * t_empty;
                    total_recoup_effective += recoup_s * t_empty;
                    c = 0.0;
                    mp = 0.0;
                    rem = seg - t_empty;
                } else {
                    rem = seg;
                }
                if (rem > 1e-12) {
                    total_spent += ds * rem;
                    total_drain_deficit += (-net_s) * rem;
                    total_regen_effective += reg_s * rem;
                    total_flask_effective += flk_s * rem;
                    total_leech_effective += leech_s * rem;
                    total_recoup_effective += recoup_s * rem;
                    c = 0.0;
                    mp = 0.0;
                    ++oom_events;
                }
                t_p = t_nxt;
                continue;
            }
            total_spent += ds * seg;
            if (c + net_s * seg >= pm_m) {
                double eff_needed = ds * seg + (pm > c ? pm - c : 0.0);
                if (inflow_s > 1e-12) {
                    double frac = eff_needed / (inflow_s * seg);
                    if (frac > 1.0) frac = 1.0;
                    total_regen_effective += reg_s * seg * frac;
                    total_flask_effective += flk_s * seg * frac;
                    total_leech_effective += leech_s * seg * frac;
                    total_recoup_effective += recoup_s * seg * frac;
                }
                c = pm;
                if (!vaal_pact) leeches.clear();
            } else {
                total_regen_effective += reg_s * seg;
                total_flask_effective += flk_s * seg;
                total_leech_effective += leech_s * seg;
                total_recoup_effective += recoup_s * seg;
                c = c + net_s * seg;
                if (c < 0.0) c = 0.0;
                if (c < mp) mp = c;
            }
            t_p = t_nxt;
        }
        cur = c;
        min_pool = mp;
        now_t = target_t;
    }

    bool raw_spend(double t, double cost) {
        advance_to(t);
        double c = (cost > 0.0) ? cost : 0.0;
        total_spent += c;
        bool ok = cur >= c - 1e-9;
        if (!ok) {
            ++oom_events;
            double def = c - cur;
            if (def > 0.0) total_drain_deficit += def;
        }
        cur = cur - c;
        if (cur < 0.0) cur = 0.0;
        if (cur < min_pool) min_pool = cur;
        return ok;
    }

    double on_hit(double t, double total_hit, double eligible_hit, double leech_pct_override) {
        advance_to(t);
        double lp = (leech_pct_override < 0.0) ? leech_pct : leech_pct_override;
        double raw_leech = 0.0;
        if (total_hit > 0.0 && eligible_hit > 0.0 && lp > 0.0) {
            double share = std::min(1.0, eligible_hit / total_hit);
            double leechable = std::min(leech_hit_cap, total_hit) * share;
            raw_leech = leechable * lp * std::max(leech_amount_mult, 0.0) * leech_res_mod;
        }
        double inst_applied = 0.0;
        if (raw_leech > 0.0 && instant_leech_frac > 0.0 && cur < pool_max - 1e-9) {
            double inst_raw = raw_leech * instant_leech_frac;
            inst_applied = std::min(pool_max - cur, inst_raw);
            cur += inst_applied;
            total_instant_leech += inst_applied;
            total_leech_effective += inst_applied;
            if (cur >= pool_max - 1e-9) {
                cur = pool_max;
                if (!vaal_pact) leeches.clear();
            }
        }
        double rem_rate = raw_leech * (1.0 - instant_leech_frac) * recovery_rate_mult;
        if (rem_rate > 0.0 && (cur < pool_max - 1e-9 || vaal_pact)) {
            leeches.push_back({t + 1.0, rem_rate});
        }
        return inst_applied;
    }
};

struct SaSlot {
    int32_t valid;
    int32_t is_lucky;
    double p_min, p_max;
    double f_min, f_max;
    double c_min, c_max;
    double l_min, l_max;
    double ch_min, ch_max;
    double mf_p, mf_f, mf_c, mf_l, mf_ch;
    double p_crit;
    double g_more, g_fl, g_c;
    double ib_p, ib_f, ib_c, ib_l, ib_ch;
    double enemy_ar, unmit_f, cr_hm, cr_sf;
};

struct SaSlotCache {
    bool valid = false;
    double last_inc = 0.0;
    double last_ele = 0.0;
    double avg_p = 0.0;
    double out_p = 0.0, out_p_fb = 0.0, out_f = 0.0, out_f_unmit = 0.0;
    double out_c = 0.0, out_l = 0.0, out_ch = 0.0, p_crit = 0.0;
};

struct EeBranch {
    double weight;
    double ad_mult;
    double base_inc_c;
    double r_min[5];  // phys, fire, cold, light, chaos
    double r_max[5];
};

struct EeCacheEntry {
    bool valid = false;
    double last_inc = 0.0;
    double last_ele = 0.0;
    double s_p = 0.0, s_p_fb = 0.0, s_f = 0.0, s_f_unmit = 0.0, s_c = 0.0, s_l = 0.0, s_ch = 0.0, p_c = 0.0;
    int n_p_br = 0;
    double p_br_avg[3] = {0.0, 0.0, 0.0};
    double p_br_wmf[3] = {0.0, 0.0, 0.0};
};

struct ActiveIgniteCpp { double exp_t; double base_dps; double prob_w; };

inline void eval_active_ignites_step_cpp(
    std::vector<ActiveIgniteCpp>& active_ignites,
    double t_start,
    double dt_s,
    double& out_ignited_dt,
    double& out_ign_energy
) noexcept {
    if (!active_ignites.empty()) {
        size_t w = 0;
        for (size_t r = 0; r < active_ignites.size(); ++r) {
            if (active_ignites[r].exp_t > t_start + 1e-9) {
                if (w != r) active_ignites[w] = active_ignites[r];
                ++w;
            }
        }
        active_ignites.resize(w);
    }
    if (active_ignites.empty() || dt_s <= 0.0) {
        out_ignited_dt = 0.0;
        out_ign_energy = 0.0;
        return;
    }
    double t_end = t_start + dt_s;
    double cuts[24];
    int n_cuts = 0;
    cuts[n_cuts++] = t_start;
    cuts[n_cuts++] = t_end;
    for (const auto& ig : active_ignites) {
        if (ig.exp_t > t_start + 1e-9 && ig.exp_t < t_end - 1e-9 && n_cuts < 24) {
            cuts[n_cuts++] = ig.exp_t;
        }
    }
    std::sort(cuts, cuts + n_cuts);
    double ignited_dt = 0.0;
    double ign_energy = 0.0;
    double prev_t = cuts[0];
    for (int ci = 1; ci < n_cuts; ++ci) {
        double next_t = cuts[ci];
        double sub_dt = next_t - prev_t;
        if (sub_dt <= 1e-9) continue;
        double rem_p = 1.0;
        double sub_dps = 0.0;
        for (const auto& ig : active_ignites) {
            if (ig.exp_t < next_t - 1e-9) continue;
            sub_dps += rem_p * ig.prob_w * ig.base_dps;
            rem_p *= (1.0 - ig.prob_w);
            if (rem_p <= 1e-9) break;
        }
        ignited_dt += (1.0 - rem_p) * sub_dt;
        ign_energy += sub_dps * sub_dt;
        prev_t = next_t;
    }
    out_ignited_dt = ignited_dt;
    out_ign_energy = ign_energy;
}

inline void advance_eclipse_stepped(
    double& dark_cur, double& ecl_active_t, bool& in_ecl,
    double dt_s, double max_dark, double dark_regen_in_ecl_s, double grace_s, double base_drain_s
) noexcept {
    if (dt_s <= 0.0) {
        in_ecl = dark_cur > 1e-9;
        return;
    }
    double t = ecl_active_t;
    double t_end = t + dt_s;
    double dark = dark_cur;
    while (t < t_end - 1e-12) {
        if (t < grace_s - 1e-12) {
            double seg = std::min(t_end, grace_s) - t;
            dark = std::min(max_dark, dark + dark_regen_in_ecl_s * seg);
            t += seg;
            if (dark <= 1e-9 && t >= grace_s - 1e-12) {
                dark_cur = 0.0;
                ecl_active_t = 0.0;
                in_ecl = false;
                return;
            }
            continue;
        }
        double u = std::max(0.0, t - grace_s);
        double step_k = std::floor(u + 1e-12);
        double next_bound = grace_s + (step_k + 1.0);
        double seg = std::min(t_end, next_bound) - t;
        double net_drain = base_drain_s * (1.0 + step_k) - dark_regen_in_ecl_s;
        if (net_drain <= 0.0) {
            dark = std::min(max_dark, dark - net_drain * seg);
            t += seg;
        } else {
            if (dark <= net_drain * seg + 1e-12) {
                dark_cur = 0.0;
                ecl_active_t = 0.0;
                in_ecl = false;
                return;
            }
            dark -= net_drain * seg;
            t += seg;
        }
    }
    dark_cur = dark;
    ecl_active_t = t;
    in_ecl = dark > 1e-9;
}

inline void sa_combo_step_cpp(int combo_step, bool is_ambush, bool has_crescendo2, bool& is_final, int& n_hits, int& next_step) noexcept {
    if (is_ambush) {
        is_final = true;
        n_hits = 2;
        next_step = 0;
        return;
    }
    int combo_len = has_crescendo2 ? 4 : 3;
    int step = combo_step % combo_len;
    if (step == 0) { is_final = false; n_hits = 2; next_step = 1; }
    else if (step == 1) { is_final = false; n_hits = 1; next_step = 2; }
    else if (step == 2) { is_final = true; n_hits = 2; next_step = has_crescendo2 ? 3 : 0; }
    else { is_final = true; n_hits = 2; next_step = 0; }
}

inline double compute_laviangas_cpp(
    double base_mps, double flask_rec_inc, double mana_regen_inc, bool has_celestial, double rec_rate_mult
) noexcept {
    if (base_mps <= 0.0) return 0.0;
    double mreg_add = has_celestial ? mana_regen_inc : 0.0;
    double inc_mult = std::max(0.0, 1.0 + (flask_rec_inc + mreg_add) / 100.0);
    return base_mps * inc_mult * std::max(0.0, rec_rate_mult);
}

}  // namespace

extern "C" {

struct BossLoopInput {
    // Mechanics constants
    double freeze_dmg_scale;
    double chill_eff_frac;
    double chill_min_mag;
    double shock_chance_mult_c;
    double ignite_chance_mult_c;
    double flam_dur_s;
    double bleed_base_dps_frac;
    double bleed_dur_monster_s;
    double bleed_aggravated_mult;
    double blind_less_ev_acc_frac;
    double leech_hit_cap;
    double leech_res_mod;
    double scenario_hp_arbiter;
    double scenario_hp_uber;
    double despair_apply_delay_s;
    double unbound_more_ele;
    double base_mana_regen_pct_per_s;

    // AilmentTracker config
    double ailment_threshold;
    double poise_threshold;
    double boss_poise_mult;
    double freeze_buildup_mult;
    double freeze_dur_mult;
    double chill_dur_mult;
    double chill_mag_mult;
    double shock_chance_mult;
    double shock_val;
    double frozen_cold_taken_add;
    double blind_chance_on_hit;
    double blind_effect_mult;
    double harness_inc_per_ailment;
    int32_t use_unbound;
    int32_t has_ice_bite2;
    int32_t has_harness;
    int32_t track_echoing;
    int32_t track_crit_8s;
    int32_t sa_can_ailment;

    // Mana ledger config
    double mana_max;
    double tot_mreg_pct;
    double tot_mreg_pct_base;
    double mreg_not_low_extra;
    double mreg_shock_extra;
    double regen_mult_high;
    double regen_mult_low;
    double flask_rate_high;
    double flask_rate_low;
    double lav_base_mps;
    double flask_rec_inc_tot;
    double keystone_mana_rec_mult;
    double leech_frac;
    double leech_amount_mult;
    double instant_leech_frac;
    int32_t has_celestial;

    // Sim parameters
    double sim_dur;
    double steady_start;
    int32_t empty_start;
    int32_t skip_uptimes;
    int32_t skip_diagnostics;
    int32_t ttk_22m_only;
    int32_t compensated_sum;

    // Skill / rotation parameters
    double max_dark;
    double eff_dark;
    double dark_more;
    double glory_gen_mult;
    double ecl_grace_s;
    double ecl_drain_base_s;
    double ecl_cost;
    double t_ecl_cast;
    int32_t ecl_retain_pct_int;
    int32_t has_glorious_ant;
    int32_t has_dark_torture;

    int32_t whisp_emp_per_cast;
    double whisp_charge_step;
    double whisp_cost;
    double t_whisp_cast;
    double whisp_cd_s;
    int32_t whisp_on_cooldown;

    double shroud_cost;
    double shroud_cd;
    double shroud_shade_dur;
    int32_t shroud_rapid_attacks;
    int32_t shroud_blinds;
    int32_t shroud_in_hit_range;
    double shroud_volatile_hit;  // Volatile Shades boss explosion hit for Shroud Shades (0.0 if unsupported)
    double sa_volatile_hit;      // ... for Shadow Assault Final-Strike Shades (0.0 if unsupported)

    int32_t use_despair;
    int32_t despair_active_lv;
    double despair_cost;
    double despair_cast_dt;
    double despair_dur_s;

    int32_t chayula_grasp_of_void;
    double void_ill_cd;
    int32_t her_decl_active;
    int32_t inf_shades;
    int32_t shades_total;
    double shade_dur;

    double unb_dur;
    double unb_cd_s;

    int32_t has_crescendo2;
    int32_t has_anc_crescendo;
    int32_t sa_heavy_swing;
    int32_t sa_ele_confl;
    int32_t sa_execute2;
    int32_t sa_execute3;
    int32_t sa_tul_stillness;
    int32_t has_aof_ks;
    int32_t has_frozen_gft;
    int32_t sa_has_ib2;
    int32_t chayula_sap_of_nightmares;
    double sa_cost;
    double base_sa_aps;
    double inc_as_base;
    double inc_as_base_sup;
    double as_not_low_mana;
    double attack_speed_boss;
    double sa_as_more_mult;
    double archon_avg_more_pc;
    double sa_execute2_ss_mult;
    double sa_execute3_ss_mult;
    double sa_execute3_player_mult;
    double ll_hit_m;
    double ll_crit_m;
    double ll_hit_ss_mult;
    double ll_crit_ss_mult;

    double cond_inc_static;
    double w_crit8;
    double w_ail;
    double w_blind;
    int32_t need_echoing;
    double w_ech_ch;
    double w_ech_sh;
    double w_ech_ig;
    double hit_chance;
    double blind_hit_ratio;

    int32_t use_attrition;
    double attrition_max_pct;
    double attrition_cull_s;

    int32_t hr_active;
    double hr_cd_s;

    double toc_c;
    double toc_f;
    double toc_l;

    // Elemental Expression
    int32_t use_ee;
    int32_t ee_no_ailments;
    double ee_cd_s;
    double ee_cost;
    double ee_life_cost;
    double ee_more_ele_base;  // ee_prof["more_ele"] * _conflux_ele_more
    double ee_g_more_boss;    // ee_prof["more_atk_melee"] * ee_prof["low_life_more"] * flesh_less_mults["less_damage"]
    double ee_enemy_ar;
    double ee_p_c;
    double ee_mf_p, ee_mf_f, ee_mf_c, ee_mf_l, ee_mf_ch;
    double ee_mf_p_emp, ee_mf_f_emp, ee_mf_c_emp, ee_mf_l_emp, ee_mf_ch_emp;
    double ee_unmit_f, ee_cr_hm, ee_cr_sf;
    double agg_inc_phys, agg_inc_fire_all, agg_inc_cold_all, agg_inc_light_all, agg_inc_chaos;
    int32_t n_ee_branches;
    int32_t n_ee_branches_emp;

    const SaSlot* sa_slots;       // length 128
    const EeBranch* ee_branches;  // length n_ee_branches (<= 3)
    const EeBranch* ee_branches_emp;  // length n_ee_branches_emp (<= 3)

    // P0/P1 Deep Skills & Ascendancy Extensions
    int32_t boss_skill_mode;          // 0=shadow_assault, 1=chayula_decay_bv_wb
    int32_t stealth_blocked_by_minion;
    int32_t use_wb_glory_battery;
    int32_t use_blade_vortex;
    int32_t use_ethereal_knives;
    int32_t use_shadow_extraction;
    int32_t use_hollow_form;
    int32_t fidelio_curtain_call;
    int32_t gloomform_presence_blind;
    int32_t ho_chayula_active;
    double hoc_decay_per_hit;
    double hoc_dmg_per_decay_boss;
    double wrath_cycle_s;
    double bon_boss_dt;
    double bon_boss_cost;
    double bon_boss_hit;
    double wb_boss_dt;
    double wb_boss_cost;
    int32_t wb_boss_hits_norm;
    int32_t wb_boss_hits_amb;
    double wb_boss_hit_1;
    double wb_impale_stored_1;
    int32_t wb_impales_per_hit;
    double bv_extract_dt;
    double bv_extract_mana;
    double bv_max_hits_boss;
    double bv_extract_hit;
    double bv_blade_hit;
    double bv_blade_hit_spectral;
    double ek_dt;
    double ek_cost;
    int32_t ek_boss_hits;
    double ek_spectral_stored_1;
    double se_dt;
    double se_cost;
    double se_spin_hit;
    double se_backstab_hit;
    double se_grasp_hit;
    double impale_phys_mit_factor;
    double impale_chaos_mit_factor;
    int32_t sa_impales_per_hit;
    double sa_impale_stored_1;

    // CoEA / CoC Meta Comet discrete boss loop fields
    int32_t meta_mode_id;
    double meta_boss_power;
    double meta_energy_mult;
    double meta_comet_single_cost;
    double meta_comet_boss_hit;
    double meta_ignite_unmit_mult;
    double meta_coc_crit_ratio_norm;
    double meta_coc_crit_ratio_amb;
    int32_t meta_sa_can_ail;

    // Oisin's Oath, Breachlord's Rift, Weaving Fire + Blackflame
    int32_t sa_oisins_oath;
    int32_t sa_breachlords_rift;
    double fully_broken_dur_s;
    double fully_broken_taken_inc;
    int32_t ring_blackflame;
    int32_t ignite_dot_on;
    double eff_ignite_dur_s;
    double ignite_mag_mult;
    double ignite_res_mult;
    double rm_ch_boss_dot;
    double hoc_rm_boss;
    double wp_freq_s;
    double wp_dur_s;
    double wither_rate_s;

    // Mana Remnants, charge-limited Ultimate Mana Flask, and Blazing Critical
    int32_t mr_active;
    double mr_gain_per_spawn;
    double mr_crit_cd_s;
    double mr_overflow_mult;
    int32_t reg_flask_active;
    double reg_flask_max_charges;
    double reg_flask_use_charges;
    double reg_flask_dur_s;
    double reg_flask_passive_cps;
    double reg_flask_mps;
    int32_t shroud_blazing_crit;
    double shroud_crit_p;
    int32_t n_ee_branches_blaz;
    int32_t n_ee_branches_emp_blaz;
    const EeBranch* ee_branches_blaz;
    const EeBranch* ee_branches_emp_blaz;
    double shock_dur_mult;
    double shock_val_crit;
    double boss_open_norm_m;
    double boss_open_amb_m;
    double boss_open_ss_norm_m;
    double boss_open_ss_amb_m;
    int32_t create_chilled_ground_on_freeze;
    int32_t create_shocked_ground_on_shock;
    double ignite_chance_mult;
    double w_chilled;
    double w_shocked;
    double w_frozen;
    double w_ignited;
    double p_lucky_other;
    double p_lucky_light;
};

struct BossLoopOutput {
    double ss_dmg_tot;
    double ss_dmg_player;
    double ss_dmg_shades;
    double ss_dmg_player_ecl;
    double ss_dmg_shades_ecl;
    double ss_dmg_player_norm;
    double ss_dmg_shades_norm;
    double ss_dmg_ecl;
    double ss_dmg_norm;
    double ss_dmg_ee;
    double ss_dmg_vol_shades;
    int32_t ss_vol_shades_procs;
    int32_t ss_player_swings;
    int32_t ss_final_strikes;
    int32_t ss_shade_dash_echoes;
    int32_t ss_shade_hits;
    double ss_active_shades_w;
    double ss_time_ecl;
    double ss_time_norm;
    double ss_time_unb;
    double ss_chakra_time;
    double ss_chakra_ecl_time;
    double ss_chakra_norm_time;
    double ss_shock_rec_time;
    double ss_mana_spend_ecl;
    double ss_mana_spend_norm;
    double ss_ee_life_spend;
    double ss_aps_sum;
    double ss_aps_w;
    int32_t ss_whisp_casts;
    double ss_whisp_emp_attacks;
    double ss_whisp_emp_ee_triggers;
    double ss_hr_triggers;
    double ss_leech_0;
    double ss_leech_1;

    double cum_dmg_from_0;
    double ttk_5m;   // -1.0 means None
    double ttk_22m;  // -1.0 means None
    double opener_ecl_dmg;
    double opener_ecl_t;
    int32_t ecl_cycle_count;
    int32_t ail_ss_freezes;

    int32_t paid_casts[7];
    int32_t failed_casts[7];
    double mana_spend_by_skill[7];
    uint32_t spend_touched_mask;
    double up_acc[11];

    // Mana ledger final state for report()
    double ml_pool_max;
    double ml_cur;
    double ml_start_pool;
    double ml_min_pool;
    int32_t ml_oom_events;
    double ml_total_spent;
    double ml_total_drain_deficit;
    double ml_total_regen_effective;
    double ml_total_leech_effective;
    double ml_total_instant_leech;
    double ml_total_recoup_effective;
    double ml_total_on_hit_effective;
    double ml_total_flask_effective;

    // P0/P1 Deep Skill Boss Outputs
    double ss_dmg_wrath;
    double ss_dmg_wb;
    double ss_dmg_bv;
    double ss_dmg_ek_se;
    int32_t ss_wrath_procs;
    double ss_boss_decay_detonated;
    double ss_impale_dark_gained;
    double ss_bv_avg_blades_w;

    // CoEA / CoC Meta Comet discrete boss outputs
    int32_t ss_meta_comet_triggers;
    double ss_dmg_meta_comet;
    int32_t paid_meta_comet;
    int32_t failed_meta_comet;
    double spend_meta_comet;

    // Breachlord's Rift & Weaving Fire + Blackflame boss outputs
    double ss_dmg_ignite;
    double ss_fb_time;
    int32_t ss_ab_procs;
    int32_t ss_fb_procs;
    double ss_wither_stacks_w;
    double ss_ignite_time_w;

    // Mana Remnants & Blazing Critical boss outputs
    double ss_remnant_raw_0;
    double ss_remnant_raw_1;
    double ss_remnant_eff_0;
    double ss_remnant_eff_1;
    double ss_blazing_time;
};

void inv_run_boss_loop(const BossLoopInput* in, BossLoopOutput* out) {
    if (!in || !out) return;
    std::memset(out, 0, sizeof(*out));
    out->ttk_5m = -1.0;
    out->ttk_22m = -1.0;
    if (!in->sa_slots) return;

    AilmentTrackerCpp ail;
    ail.ailment_threshold = in->ailment_threshold;
    ail.poise_threshold = in->poise_threshold;
    ail.boss_poise_mult = in->boss_poise_mult;
    ail.freeze_buildup_mult = in->freeze_buildup_mult;
    ail.freeze_dur_mult = in->freeze_dur_mult;
    ail.chill_dur_mult = in->chill_dur_mult;
    ail.chill_mag_mult = in->chill_mag_mult;
    ail.shock_chance_mult = in->shock_chance_mult;
    ail.shock_val = in->shock_val;
    ail.shock_dur_mult = (in->shock_dur_mult > 0.0) ? in->shock_dur_mult : 1.0;
    ail.shock_val_crit = (in->shock_val_crit > 0.0) ? in->shock_val_crit : in->shock_val;
    ail.ignite_chance_mult = (in->ignite_chance_mult >= 0.0) ? in->ignite_chance_mult : 1.0;
    ail.create_chilled_ground_on_freeze = in->create_chilled_ground_on_freeze != 0;
    ail.create_shocked_ground_on_shock = in->create_shocked_ground_on_shock != 0;
    ail.frozen_cold_taken_add = in->frozen_cold_taken_add;
    ail.blind_chance_on_hit = in->blind_chance_on_hit;
    ail.blind_effect_mult = in->blind_effect_mult;
    ail.use_unbound = in->use_unbound != 0;
    ail.has_ice_bite2 = in->has_ice_bite2 != 0;
    ail.has_harness = in->has_harness != 0;
    ail.harness_inc_per_ailment = in->harness_inc_per_ailment;
    ail.track_echoing = in->track_echoing != 0;
    ail.track_crit_8s = in->track_crit_8s != 0;
    ail.ice_bite_source_skill = 0;  // "shadow_assault"
    ail.c = {
        in->freeze_dmg_scale,
        in->chill_eff_frac,
        in->chill_min_mag,
        in->shock_chance_mult_c,
        in->ignite_chance_mult_c,
        in->flam_dur_s,
        in->bleed_base_dps_frac,
        in->bleed_dur_monster_s,
        in->bleed_aggravated_mult,
        in->blind_less_ev_acc_frac,
    };
    if (ail.use_unbound && !in->empty_start) ail.unb_fury = 100.0;

    LeechLedgerCpp ml;
    ml.pool_max = std::max(1.0, in->mana_max);
    ml.cur = ml.pool_max;
    ml.start_pool = ml.pool_max;
    ml.min_pool = ml.pool_max;
    ml.pct_regen_per_s = in->base_mana_regen_pct_per_s;
    ml.regen_rate_mult = std::max(0.0, in->regen_mult_high);
    ml.recovery_rate_mult = std::max(0.0, in->keystone_mana_rec_mult);
    ml.flask_rate_s = compute_laviangas_cpp(
        in->lav_base_mps, in->flask_rec_inc_tot, in->tot_mreg_pct, in->has_celestial != 0, ml.recovery_rate_mult
    );
    ml.leech_pct = std::max(0.0, in->leech_frac);
    ml.leech_amount_mult = std::max(0.0, in->leech_amount_mult);
    ml.instant_leech_frac = std::clamp(in->instant_leech_frac, 0.0, 1.0);
    ml.leech_hit_cap = in->leech_hit_cap;
    ml.leech_res_mod = in->leech_res_mod;

    const double mana_low_thresh = 0.35 * in->mana_max;
    const bool has_mana_leech = in->leech_frac > 0.0;
    const bool need_cold_taken = ail.frozen_cold_taken_add != 0.0;
    const bool skip_uptimes = in->skip_uptimes != 0;
    const bool skip_diag = in->skip_diagnostics != 0;
    const bool comp_sum = in->compensated_sum != 0;
    const bool sa_can_ail = in->sa_can_ailment != 0;

    const HitSourceFlagsCpp player_flags = {sa_can_ail, sa_can_ail, sa_can_ail, sa_can_ail, true, true, true, true, false, 0};
    const HitSourceFlagsCpp shade_flags = {sa_can_ail, sa_can_ail, sa_can_ail, sa_can_ail, true, true, false, false, true, 0};
    const HitSourceFlagsCpp tul_flags = {false, sa_can_ail, false, false, true, true, false, true, false, 0};
    const HitSourceFlagsCpp tul_shade_flags = {false, sa_can_ail, false, false, true, true, false, false, true, 0};
    const HitSourceFlagsCpp ee_flags = {true, true, true, true, false, true, true, true, false, 1};

    SaSlotCache sa_cache[256];
    EeCacheEntry ee_cache[16];

    auto compute_sa_hit = [&](
        bool is_ambush, bool is_shade, bool unb_on, bool ice_bite_on,
        double cond_inc_add, double cond_ele_add, double taken_mult, double cold_taken_add,
        bool whisp_emp, bool is_frozen, double extra_more_mult, bool is_anc_boosted,
        double light_taken_add, double fire_taken_add, double phys_taken_add, double armour_broken_frac,
        bool blazing_on,
        double& o_tot, double& o_c, double& o_f, double& o_l, double& o_p, double& p_crit, double& o_ch, double& o_f_unmit
    ) {
        int ib_eff = (ice_bite_on && in->sa_has_ib2) ? 1 : 0;
        int wh_eff = (whisp_emp && !is_shade) ? 1 : 0;
        int em_eff = ((whisp_emp || is_anc_boosted) && !is_shade) ? 1 : 0;
        int fr_eff = (is_frozen && in->has_frozen_gft) ? 1 : 0;
        int bl_eff = (blazing_on && in->shroud_blazing_crit) ? 1 : 0;
        int mask = (is_ambush ? 1 : 0) | ((is_shade ? 1 : 0) << 1) | ((unb_on ? 1 : 0) << 2)
                 | (ib_eff << 3) | (wh_eff << 4) | (em_eff << 5) | (fr_eff << 6) | (bl_eff << 7);
        const SaSlot& sl = in->sa_slots[mask];
        SaSlotCache& sc = sa_cache[mask];
        if (!sc.valid || sc.last_inc != cond_inc_add || sc.last_ele != cond_ele_add) {
            double w_min = sl.is_lucky ? (1.0 / 3.0) : (0.5 - in->p_lucky_other / 6.0);
            double w_max = sl.is_lucky ? (2.0 / 3.0) : (0.5 + in->p_lucky_other / 6.0);
            double w_min_l = sl.is_lucky ? (1.0 / 3.0) : (0.5 - in->p_lucky_light / 6.0);
            double w_max_l = sl.is_lucky ? (2.0 / 3.0) : (0.5 + in->p_lucky_light / 6.0);
            double avg_p = 0.0, out_p = 0.0, out_p_fb = 0.0, out_f = 0.0, out_f_unmit = 0.0, out_c = 0.0, out_l = 0.0, out_ch = 0.0;
            if (sl.p_min != 0.0 || sl.p_max != 0.0) {
                double inc_p = 1.0 + (sl.ib_p + cond_inc_add) / 100.0;
                if (inc_p > 0.0) {
                    double g_phys = sl.g_more * (in->sa_heavy_swing ? 1.35 : 1.0) * in->archon_avg_more_pc;
                    avg_p = std::trunc(sl.p_min * inc_p * g_phys + 0.5) * w_min
                          + std::trunc(sl.p_max * inc_p * g_phys + 0.5) * w_max;
                    double pm_nc = 1.0 - enemy_armour_red_cpp(sl.enemy_ar, std::max(1.0, avg_p));
                    double pm_cr = 1.0 - enemy_armour_red_cpp(sl.enemy_ar, std::max(1.0, avg_p * sl.cr_hm));
                    double eff_pm = (1.0 - sl.cr_sf) * pm_nc + sl.cr_sf * pm_cr;
                    out_p_fb = avg_p * sl.mf_p;
                    out_p = out_p_fb * eff_pm;
                }
            }
            if (sl.f_min != 0.0 || sl.f_max != 0.0) {
                double inc_f = 1.0 + (sl.ib_f + cond_inc_add + cond_ele_add) / 100.0;
                if (inc_f > 0.0) {
                    double raw_f = std::trunc(sl.f_min * inc_f * sl.g_fl + 0.5) * w_min
                                 + std::trunc(sl.f_max * inc_f * sl.g_fl + 0.5) * w_max;
                    out_f = raw_f * sl.mf_f;
                    out_f_unmit = raw_f * sl.unmit_f;
                }
            }
            if (sl.c_min != 0.0 || sl.c_max != 0.0) {
                double inc_c = 1.0 + (sl.ib_c + cond_inc_add + cond_ele_add) / 100.0;
                if (inc_c > 0.0) {
                    out_c = (std::trunc(sl.c_min * inc_c * sl.g_c + 0.5) * w_min
                           + std::trunc(sl.c_max * inc_c * sl.g_c + 0.5) * w_max) * sl.mf_c;
                }
            }
            if (sl.l_min != 0.0 || sl.l_max != 0.0) {
                double inc_l = 1.0 + (sl.ib_l + cond_inc_add + cond_ele_add) / 100.0;
                if (inc_l > 0.0) {
                    out_l = (std::trunc(sl.l_min * inc_l * sl.g_fl + 0.5) * w_min_l
                           + std::trunc(sl.l_max * inc_l * sl.g_fl + 0.5) * w_max_l) * sl.mf_l;
                }
            }
            if (sl.ch_min != 0.0 || sl.ch_max != 0.0) {
                double inc_ch = 1.0 + (sl.ib_ch + cond_inc_add) / 100.0;
                if (inc_ch > 0.0) {
                    double g_ch = sl.g_more * in->archon_avg_more_pc;
                    out_ch = (std::trunc(sl.ch_min * inc_ch * g_ch + 0.5) * w_min
                            + std::trunc(sl.ch_max * inc_ch * g_ch + 0.5) * w_max) * sl.mf_ch;
                }
            }
            sc.valid = true;
            sc.last_inc = cond_inc_add;
            sc.last_ele = cond_ele_add;
            sc.avg_p = avg_p;
            sc.out_p = out_p;
            sc.out_p_fb = out_p_fb;
            sc.out_f = out_f;
            sc.out_f_unmit = out_f_unmit;
            sc.out_c = out_c;
            sc.out_l = out_l;
            sc.out_ch = out_ch;
            sc.p_crit = sl.p_crit;
        }
        double tm = taken_mult * extra_more_mult;
        if (armour_broken_frac >= 1.0 - 1e-9) {
            o_p = sc.out_p_fb * ((taken_mult + phys_taken_add) * extra_more_mult);
        } else if (armour_broken_frac > 0.0 && sc.out_p_fb > 0.0) {
            double rem_ar = sl.enemy_ar * (1.0 - armour_broken_frac);
            double pm_nc_p = 1.0 - enemy_armour_red_cpp(rem_ar, std::max(1.0, sc.avg_p));
            double pm_cr_p = 1.0 - enemy_armour_red_cpp(rem_ar, std::max(1.0, sc.avg_p * sl.cr_hm));
            double p_part = sc.out_p_fb * ((1.0 - sl.cr_sf) * pm_nc_p + sl.cr_sf * pm_cr_p);
            o_p = (phys_taken_add != 0.0) ? (p_part * ((taken_mult + phys_taken_add) * extra_more_mult)) : (p_part * tm);
        } else {
            o_p = (phys_taken_add != 0.0) ? (sc.out_p * ((taken_mult + phys_taken_add) * extra_more_mult)) : (sc.out_p * tm);
        }
        o_f = (fire_taken_add != 0.0) ? (sc.out_f * ((taken_mult + fire_taken_add) * extra_more_mult)) : (sc.out_f * tm);
        o_f_unmit = sc.out_f_unmit * extra_more_mult;
        o_c = sc.out_c * ((taken_mult + cold_taken_add) * extra_more_mult);
        o_l = (light_taken_add != 0.0) ? (sc.out_l * ((taken_mult + light_taken_add) * extra_more_mult)) : (sc.out_l * tm);
        o_ch = sc.out_ch * tm;
        p_crit = sc.p_crit;
        o_tot = o_p + o_f + o_c + o_l + o_ch;
    };

    auto compute_ee_hit = [&](
        bool unb_on, double cond_inc_add, double cond_ele_add, double taken_mult, double cold_taken_add, bool whisp_emp,
        double light_taken_add, double fire_taken_add, double phys_taken_add, double armour_broken_frac, bool blazing_on,
        double& o_tot, double& o_c, double& o_f, double& o_l, double& o_pc, double& o_f_pre
    ) {
        if (!in->use_ee) { o_tot = o_c = o_f = o_l = o_pc = o_f_pre = 0.0; return; }
        bool eff_emp = whisp_emp && (in->n_ee_branches_emp > 0) && (in->ee_branches_emp != nullptr);
        bool eff_blaz = blazing_on && (eff_emp
            ? ((in->n_ee_branches_emp_blaz > 0) && (in->ee_branches_emp_blaz != nullptr))
            : ((in->n_ee_branches_blaz > 0) && (in->ee_branches_blaz != nullptr)));
        int idx = (eff_blaz ? 8 : 0) | (unb_on ? 4 : 0) | (eff_emp ? 2 : 0) | (whisp_emp ? 1 : 0);
        EeCacheEntry& ec = ee_cache[idx];
        if (!ec.valid || ec.last_inc != cond_inc_add || ec.last_ele != cond_ele_add) {
            double ee_ele_more = in->ee_more_ele_base * (unb_on ? in->unbound_more_ele : 1.0);
            double ee_g_more = in->ee_g_more_boss;
            double mf_p = whisp_emp ? in->ee_mf_p_emp : in->ee_mf_p;
            double mf_f = whisp_emp ? in->ee_mf_f_emp : in->ee_mf_f;
            double mf_c = whisp_emp ? in->ee_mf_c_emp : in->ee_mf_c;
            double mf_l = whisp_emp ? in->ee_mf_l_emp : in->ee_mf_l;
            double mf_ch = whisp_emp ? in->ee_mf_ch_emp : in->ee_mf_ch;
            double s_p = 0.0, s_p_fb = 0.0, s_f = 0.0, s_f_unmit = 0.0, s_c = 0.0, s_l = 0.0, s_ch = 0.0;
            int n_p_br = 0;
            double p_br_avg[3] = {0.0, 0.0, 0.0};
            double p_br_wmf[3] = {0.0, 0.0, 0.0};
            const EeBranch* brs = eff_emp
                ? (eff_blaz ? in->ee_branches_emp_blaz : in->ee_branches_emp)
                : (eff_blaz ? in->ee_branches_blaz : in->ee_branches);
            int nbr_raw = eff_emp
                ? (eff_blaz ? in->n_ee_branches_emp_blaz : in->n_ee_branches_emp)
                : (eff_blaz ? in->n_ee_branches_blaz : in->n_ee_branches);
            int nbr = brs ? std::clamp(nbr_raw, 0, 3) : 0;
            for (int bi = 0; bi < nbr; ++bi) {
                const EeBranch& br = brs[bi];
                double inc_c = br.base_inc_c + cond_inc_add;
                double g_m = br.ad_mult * ee_g_more;
                if (g_m < 0.0) g_m = 0.0;
                double g_ele = g_m * ee_ele_more;
                if (!in->has_aof_ks && (br.r_min[0] != 0.0 || br.r_max[0] != 0.0)) {
                    double inc_p = 1.0 + (inc_c + in->agg_inc_phys) / 100.0;
                    if (inc_p > 0.0) {
                        double sc_p = inc_p * g_m;
                        double avg_p = (std::floor(br.r_min[0] * sc_p + 0.5) + std::floor(br.r_max[0] * sc_p + 0.5)) * 0.5;
                        double pm_nc = 1.0 - enemy_armour_red_cpp(in->ee_enemy_ar, std::max(1.0, avg_p));
                        double pm_cr = 1.0 - enemy_armour_red_cpp(in->ee_enemy_ar, std::max(1.0, avg_p * in->ee_cr_hm));
                        double wmf_p = br.weight * avg_p * mf_p;
                        if (n_p_br < 3) {
                            p_br_avg[n_p_br] = avg_p;
                            p_br_wmf[n_p_br] = wmf_p;
                            ++n_p_br;
                        }
                        s_p_fb += wmf_p;
                        s_p += wmf_p * ((1.0 - in->ee_cr_sf) * pm_nc + in->ee_cr_sf * pm_cr);
                    }
                }
                if (br.r_min[1] != 0.0 || br.r_max[1] != 0.0) {
                    double inc_f = 1.0 + (inc_c + in->agg_inc_fire_all + cond_ele_add) / 100.0;
                    if (inc_f > 0.0) {
                        double sc_f = inc_f * g_ele;
                        double raw_f = (std::floor(br.r_min[1] * sc_f + 0.5) + std::floor(br.r_max[1] * sc_f + 0.5)) * 0.5;
                        s_f += br.weight * raw_f * mf_f;
                        s_f_unmit += br.weight * raw_f * in->ee_unmit_f;
                    }
                }
                if (!in->has_aof_ks && (br.r_min[2] != 0.0 || br.r_max[2] != 0.0)) {
                    double inc_co = 1.0 + (inc_c + in->agg_inc_cold_all + cond_ele_add) / 100.0;
                    if (inc_co > 0.0) {
                        double sc_co = inc_co * g_ele;
                        s_c += br.weight * ((std::floor(br.r_min[2] * sc_co + 0.5) + std::floor(br.r_max[2] * sc_co + 0.5)) * 0.5) * mf_c;
                    }
                }
                if (!in->has_aof_ks && (br.r_min[3] != 0.0 || br.r_max[3] != 0.0)) {
                    double inc_l = 1.0 + (inc_c + in->agg_inc_light_all + cond_ele_add) / 100.0;
                    if (inc_l > 0.0) {
                        double sc_l = inc_l * g_ele;
                        s_l += br.weight * ((std::floor(br.r_min[3] * sc_l + 0.5) + std::floor(br.r_max[3] * sc_l + 0.5)) * 0.5) * mf_l;
                    }
                }
                if (!in->has_aof_ks && (br.r_min[4] != 0.0 || br.r_max[4] != 0.0)) {
                    double inc_ch = 1.0 + (inc_c + in->agg_inc_chaos) / 100.0;
                    if (inc_ch > 0.0) {
                        double sc_ch = inc_ch * g_m;
                        s_ch += br.weight * ((std::floor(br.r_min[4] * sc_ch + 0.5) + std::floor(br.r_max[4] * sc_ch + 0.5)) * 0.5) * mf_ch;
                    }
                }
            }
            ec.valid = true;
            ec.last_inc = cond_inc_add;
            ec.last_ele = cond_ele_add;
            ec.s_p = s_p; ec.s_p_fb = s_p_fb; ec.s_f = s_f; ec.s_f_unmit = s_f_unmit;
            ec.s_c = s_c; ec.s_l = s_l; ec.s_ch = s_ch; ec.p_c = in->ee_p_c;
            ec.n_p_br = n_p_br;
            for (int k = 0; k < 3; ++k) { ec.p_br_avg[k] = p_br_avg[k]; ec.p_br_wmf[k] = p_br_wmf[k]; }
        }
        double tot_p = 0.0;
        if (armour_broken_frac >= 1.0 - 1e-9) {
            tot_p = ec.s_p_fb * (taken_mult + phys_taken_add);
        } else if (armour_broken_frac > 0.0 && ec.n_p_br > 0) {
            double rem_ar = in->ee_enemy_ar * (1.0 - armour_broken_frac);
            double s_p_part = 0.0;
            for (int k = 0; k < ec.n_p_br; ++k) {
                double pm_nc_b = 1.0 - enemy_armour_red_cpp(rem_ar, std::max(1.0, ec.p_br_avg[k]));
                double pm_cr_b = 1.0 - enemy_armour_red_cpp(rem_ar, std::max(1.0, ec.p_br_avg[k] * in->ee_cr_hm));
                s_p_part += ec.p_br_wmf[k] * ((1.0 - in->ee_cr_sf) * pm_nc_b + in->ee_cr_sf * pm_cr_b);
            }
            tot_p = (phys_taken_add != 0.0) ? (s_p_part * (taken_mult + phys_taken_add)) : (s_p_part * taken_mult);
        } else {
            tot_p = (phys_taken_add != 0.0) ? (ec.s_p * (taken_mult + phys_taken_add)) : (ec.s_p * taken_mult);
        }
        o_f = (fire_taken_add != 0.0) ? (ec.s_f * (taken_mult + fire_taken_add)) : (ec.s_f * taken_mult);
        o_c = ec.s_c * (taken_mult + cold_taken_add);
        o_l = (light_taken_add != 0.0) ? (ec.s_l * (taken_mult + light_taken_add)) : (ec.s_l * taken_mult);
        double tot_ch = ec.s_ch * taken_mult;
        o_tot = tot_p + o_f + o_c + o_l + tot_ch;
        o_pc = ec.p_c;
        o_f_pre = ec.s_f_unmit;
    };

    double boss_mana_overflow = 0.0;
    double boss_reg_flask_charges = in->reg_flask_active ? in->reg_flask_max_charges : 0.0;
    double boss_reg_flask_until_t = -1.0;
    std::vector<TimeVal> boss_mr_cd_events;
    double ss_remnant_raw[2] = {0.0, 0.0};
    double ss_remnant_eff[2] = {0.0, 0.0};
    EvQueue<TimeVal> boss_blazing_events;

    auto p_boss_blazing = [&](double now_t) -> double {
        while (!boss_blazing_events.empty() && boss_blazing_events.front().t <= now_t + 1e-9) {
            boss_blazing_events.drop_front(1);
        }
        if (boss_blazing_events.empty()) return 0.0;
        double p_none = 1.0;
        const TimeVal* d = boss_blazing_events.data();
        size_t n = boss_blazing_events.size();
        for (size_t i = 0; i < n; ++i) {
            if (d[i].t > now_t + 1e-9) p_none *= (1.0 - d[i].v);
        }
        return std::clamp(1.0 - p_none, 0.0, 1.0);
    };

    auto ledger_advance = [&](double t_s) {
        if (t_s <= ml.now_t + 1e-12) return;
        while (ml.now_t < t_s - 1e-12) {
            double t_seg = t_s;
            if (in->reg_flask_active && boss_reg_flask_until_t > ml.now_t + 1e-12 && boss_reg_flask_until_t < t_seg) {
                t_seg = boss_reg_flask_until_t;
            }
            double dt_seg = t_seg - ml.now_t;
            double tot_m_now = ml.cur + boss_mana_overflow;
            if (in->mreg_shock_extra != 0.0) {
                double p_ch, p_sh_rec, p_ig;
                ail.echoing_probs(ml.now_t, p_ch, p_sh_rec, p_ig);
                double cur_mreg = in->tot_mreg_pct_base
                                + (tot_m_now > mana_low_thresh ? in->mreg_not_low_extra : 0.0)
                                + p_sh_rec * in->mreg_shock_extra;
                ml.regen_rate_mult = std::max(0.1, 1.0 + cur_mreg / 100.0);
                if (!in->reg_flask_active) {
                    ml.flask_rate_s = compute_laviangas_cpp(
                        in->lav_base_mps, in->flask_rec_inc_tot, cur_mreg, in->has_celestial != 0, in->keystone_mana_rec_mult
                    );
                }
            } else if (in->mreg_not_low_extra != 0.0) {
                if (tot_m_now > mana_low_thresh) {
                    ml.regen_rate_mult = in->regen_mult_high;
                    if (!in->reg_flask_active) ml.flask_rate_s = in->flask_rate_high;
                } else {
                    ml.regen_rate_mult = in->regen_mult_low;
                    if (!in->reg_flask_active) ml.flask_rate_s = in->flask_rate_low;
                }
            }
            if (in->reg_flask_active) {
                bool flk_on = (boss_reg_flask_until_t > ml.now_t + 1e-12)
                           && (ml.cur < ml.pool_max - 1e-9)
                           && (boss_mana_overflow <= 1e-9);
                ml.flask_rate_s = flk_on ? in->reg_flask_mps : 0.0;
                boss_reg_flask_charges = std::min(in->reg_flask_max_charges, boss_reg_flask_charges + in->reg_flask_passive_cps * dt_seg);
            }
            ml.advance_to(t_seg);
            if (in->reg_flask_active && ml.cur >= ml.pool_max - 1e-9) {
                boss_reg_flask_until_t = -1.0;
            }
        }
    };

    auto maybe_drink_boss_reg_flask = [&](double t_s, double pending_cost) {
        if (!in->reg_flask_active) return;
        if (boss_reg_flask_until_t > t_s + 1e-9) return;
        if (boss_reg_flask_charges < in->reg_flask_use_charges - 1e-9) return;
        double tot_m = ml.cur + boss_mana_overflow;
        if (tot_m < 0.65 * ml.pool_max || (pending_cost > 0.0 && tot_m < pending_cost + 0.15 * ml.pool_max)) {
            boss_reg_flask_charges -= in->reg_flask_use_charges;
            boss_reg_flask_until_t = t_s + in->reg_flask_dur_s;
        }
    };

    auto gain_boss_mana_remnant = [&](double t_s, double gain) -> double {
        if (gain <= 0.0) return 0.0;
        ledger_advance(t_s);
        double pmax = ml.pool_max;
        double to_base = std::min(std::max(0.0, pmax - ml.cur), gain);
        ml.cur += to_base;
        if (ml.cur >= pmax - 1e-9) {
            ml.cur = pmax;
            boss_reg_flask_until_t = -1.0;
            if (!ml.vaal_pact) ml.leeches.clear();
        }
        double rem = gain - to_base;
        double ovf_cap = (in->mr_overflow_mult - 1.0) * pmax;
        double ovf_add = std::min(std::max(0.0, ovf_cap - boss_mana_overflow), rem);
        boss_mana_overflow += ovf_add;
        return to_base + ovf_add;
    };

    auto ledger_spend = [&](double t_s, double cost) -> bool {
        ledger_advance(t_s);
        double c = (cost > 0.0) ? cost : 0.0;
        double tot_avail = ml.cur + boss_mana_overflow;
        if (tot_avail < c - 1e-9) {
            maybe_drink_boss_reg_flask(t_s, c);
            ++ml.oom_events;
            double def = c - tot_avail;
            if (def > 0.0) ml.total_drain_deficit += def;
            if (ml.cur < ml.min_pool) ml.min_pool = ml.cur;
            return false;
        }
        double used_ovf = std::min(boss_mana_overflow, c);
        boss_mana_overflow -= used_ovf;
        double rem = c - used_ovf;
        bool ok = true;
        if (rem > 1e-12) {
            ml.total_spent += used_ovf;
            ok = ml.raw_spend(t_s, rem);
        } else {
            ml.total_spent += used_ovf;
            if (ml.cur < ml.min_pool) ml.min_pool = ml.cur;
            ok = true;
        }
        maybe_drink_boss_reg_flask(t_s, 0.0);
        return ok;
    };

    double ss_leech[2] = {0.0, 0.0};
    double meta_energy = 0.0;
    auto add_boss_meta_energy = [&](int n_h, double tot_d, double l_d, double f_d_pre, double p_cr, double cr_ratio,
                                    bool can_sh, bool can_ig, bool did_player_freeze, bool unb_on_now, double prev_flam) {
        if (in->meta_mode_id == 0 || n_h <= 0 || tot_d <= 0.0) return;
        const double ail_th = in->ailment_threshold;
        const double bp = in->meta_boss_power;
        const double em = in->meta_energy_mult;
        if (in->meta_mode_id == 1) {
            if (did_player_freeze) {
                meta_energy += 10.0 * bp * em;
            }
            const double dn = static_cast<double>(n_h);
            const double per_tot = tot_d / dn;
            const double per_l = unb_on_now ? per_tot : (l_d > 0.0 ? l_d / dn : 0.0);
            if (can_sh && per_l > 0.0 && ail_th > 0.0) {
                double p_sh_1 = in->shock_chance_mult_c * (per_l / ail_th) * in->shock_chance_mult;
                if (p_sh_1 > 1.0) p_sh_1 = 1.0;
                meta_energy += (dn * p_sh_1) * bp * em;
            }
            const double per_f = unb_on_now ? per_tot : (f_d_pre > 0.0 ? f_d_pre / dn : 0.0);
            if (can_ig && per_f > 0.0 && ail_th > 0.0) {
                const double flam_1 = in->ignite_chance_mult_c * (per_f / ail_th) * ail.ignite_chance_mult;
                double sum_p_ig = 0.0;
                if (flam_1 > 0.0) {
                    double cf = prev_flam;
                    if (cf >= 1.0) {
                        sum_p_ig = dn;
                    } else {
                        for (int k = 0; k < n_h; ++k) {
                            cf += flam_1;
                            sum_p_ig += (cf < 1.0) ? cf : 1.0;
                        }
                    }
                }
                const double ign_e = std::min(bp * (per_f * in->meta_ignite_unmit_mult) / ail_th, bp);
                meta_energy += sum_p_ig * ign_e * em;
            }
        } else if (in->meta_mode_id == 2) {
            if (p_cr > 0.0 && ail_th > 0.0) {
                const double dn = static_cast<double>(n_h);
                const double per_cr = (tot_d / dn) * cr_ratio;
                const double cr_e = std::min(bp * per_cr / ail_th, bp);
                meta_energy += (dn * p_cr) * cr_e * em;
            }
        }
    };
    auto finish_leech_step = [&](double end_time, bool eclipse) {
        double before = ml.total_leech_effective;
        ledger_advance(end_time);
        ss_leech[eclipse ? 1 : 0] += ml.total_leech_effective - before;
    };

    double t_now = 0.0;
    double whisp_emp_charges = 0.0;
    double next_whisp_ready = 0.0;
    double unb_cd_ready_t = 0.0;
    bool in_ecl = false;
    double ecl_active_t = 0.0;
    int32_t ecl_cycle_count = 0;
    double dark_cur = in->empty_start ? 0.0 : in->max_dark;
    double glory_cur = in->empty_start ? 0.0 : 100.0;

    EvQueue<TimeVal> recent_no_crit;
    if (!in->empty_start) recent_no_crit.push_back({0.0, 0.0});
    double her_decl_until = in->her_decl_active ? 4.0 : -1.0;
    std::vector<ShadeEntry> active_shades;  // [rem_dur_s, ready_at_t, vol_hit_boss]
    active_shades.reserve(8);
    // Live boss multiplier for Volatile Shades explosions (taken x Attrition x Blind accuracy) of the latest step.
    double vol_dyn_m = 1.0;
    double void_ill_next_t = 0.0;
    double despair_expires_t = -1.0;
    const double hr_max_uses = 3.0;
    double hr_charges = in->empty_start ? 0.0 : hr_max_uses;
    double hr_last_t = 0.0;
    const double dark_eff_factor = in->eff_dark / std::max(1.0, in->max_dark);
    const double dark_tort_dmg_scale = in->has_dark_torture ? 0.70 : 1.0;

    auto p_recent_crit = [&](double now_t) -> double {
        double cutoff = now_t - 4.0 - 1e-9;
        if (!recent_no_crit.empty() && recent_no_crit.front().t < cutoff) {
            size_t i = 1;
            size_t n = recent_no_crit.size();
            const TimeVal* d = recent_no_crit.data();
            while (i < n && d[i].t < cutoff) ++i;
            recent_no_crit.drop_front(i);
        }
        double p_none = 1.0;
        const TimeVal* d = recent_no_crit.data();
        size_t n = recent_no_crit.size();
        for (size_t i = 0; i < n; ++i) {
            p_none *= d[i].v;
            if (p_none <= 1e-12) return 1.0;
        }
        return std::clamp(1.0 - p_none, 0.0, 1.0);
    };

    auto advance_dark_and_glory = [&](double dt_s) {
        if (dt_s <= 0.0) return;
        double base_regen = 3.0 * p_recent_crit(t_now);
        if (in_ecl) {
            advance_eclipse_stepped(dark_cur, ecl_active_t, in_ecl, dt_s, in->max_dark, base_regen * 0.20, in->ecl_grace_s, in->ecl_drain_base_s);
        } else {
            double raw_gain = base_regen * dt_s;
            double new_dark = std::min(in->max_dark, dark_cur + raw_gain);
            double act_gain = std::max(0.0, new_dark - dark_cur);
            dark_cur = new_dark;
            double g_gain = act_gain * in->glory_gen_mult + (in->has_glorious_ant ? (0.5 * in->glory_gen_mult * dt_s) : 0.0);
            glory_cur = std::min(100.0, glory_cur + g_gain);
        }
    };

    // Volatile Shades (`Volatile_Shades.txt:13`): an expiring/evicted Shade of a supported creator explodes on the boss.
    auto volatile_shade_explodes = [&](double vol_hit) {
        if (vol_hit <= 0.0) return;
        double vol_dmg = vol_hit * vol_dyn_m;
        out->cum_dmg_from_0 += vol_dmg;
        if (t_now >= in->steady_start - 1e-9) {
            out->ss_dmg_tot += vol_dmg;
            out->ss_dmg_vol_shades += vol_dmg;
            ++out->ss_vol_shades_procs;
            if (in_ecl) out->ss_dmg_ecl += vol_dmg;
            else out->ss_dmg_norm += vol_dmg;
        }
    };

    auto advance_shades = [&](double dt_s, bool frozen_dur) {
        if (active_shades.empty() || frozen_dur || in->inf_shades) return;
        size_t w = 0;
        for (size_t i = 0; i < active_shades.size(); ++i) {
            double rem = active_shades[i].t - dt_s;
            if (rem > 1e-9) {
                active_shades[w] = {rem, active_shades[i].v, active_shades[i].vol_hit};
                ++w;
            } else {
                volatile_shade_explodes(active_shades[i].vol_hit);
            }
        }
        active_shades.resize(w);
    };

    auto spawn_shade = [&](double dur_s, double now_t, double vol_hit) {
        if (in->shades_total <= 0) return;
        if (static_cast<int32_t>(active_shades.size()) >= in->shades_total) {
            double evicted = active_shades.front().vol_hit;
            active_shades.erase(active_shades.begin());
            volatile_shade_explodes(evicted);
        }
        active_shades.push_back({dur_s, now_t, vol_hit});
    };

    auto rec_spend = [&](int sk, double amt) {
        out->mana_spend_by_skill[sk] += amt;
        out->spend_touched_mask |= (1u << sk);
    };

    if (!in->empty_start) {
        if (in->whisp_emp_per_cast > 0) {
            if (ledger_spend(t_now, in->whisp_cost)) {
                whisp_emp_charges = static_cast<double>(in->whisp_emp_per_cast) / in->whisp_charge_step;
                ++out->paid_casts[0];
                rec_spend(0, in->whisp_cost);
                t_now += in->t_whisp_cast;
                next_whisp_ready = t_now + in->whisp_cd_s;
            } else {
                ++out->failed_casts[0];
            }
        }
        if (glory_cur >= 100.0 - 1e-9 && dark_cur > 1e-9) {
            if (ledger_spend(t_now, in->ecl_cost)) {
                ++out->paid_casts[1];
                rec_spend(1, in->ecl_cost);
                t_now += in->t_ecl_cast;
                in_ecl = true;
                ecl_active_t = 0.0;
                ++ecl_cycle_count;
                bool retained = (ecl_cycle_count * in->ecl_retain_pct_int) / 100 > ((ecl_cycle_count - 1) * in->ecl_retain_pct_int) / 100;
                glory_cur = retained ? 40.0 : 0.0;
            } else {
                ++out->failed_casts[1];
            }
        }
    }

    double unb_active_until = -1.0;
    double next_shroud_t = t_now;
    std::vector<TimeVal> ee_cd_events;
    ee_cd_events.reserve(16);
    bool shroud_ambush_pending = false;

    // P0/P1 Deep Skill State (Impale pool, Engulfed in Darkness, Blade Vortex, Dreamer's Wrath, Fidelio)
    double boss_engulfed_until_t = -1.0;
    int32_t boss_engulfed_consumes_rem = 0;
    double impale_stored[20] = {};
    int32_t impale_spec[20] = {};
    int32_t impale_n = 0;
    double imp_dark_win_t = 0.0;
    double imp_dark_win_used = 0.0;
    double boss_decay_cur = 0.0;
    double next_wrath_t = in->wrath_cycle_s > 0.0 ? in->wrath_cycle_s : 3.0;
    double bv_blades = 0.0;
    double bv_dur_total = 0.0;
    double bv_spectral_blades = 0.0;
    double bv_last_created_t = -1e9;
    double next_fidelio_t = 0.0;

    auto push_impales = [&](double t_ev, int32_t k, double stored_1, int32_t is_spec, bool in_ss_now) {
        if (k <= 0) return;
        if (stored_1 > 0.0) {
            int32_t add_k = std::min(k, 20);
            for (int32_t ii = 0; ii < add_k; ++ii) {
                if (impale_n < 20) {
                    impale_stored[impale_n] = stored_1;
                    impale_spec[impale_n] = is_spec;
                    ++impale_n;
                } else {
                    int32_t min_i = 0;
                    for (int32_t j = 1; j < 20; ++j) {
                        if (impale_stored[j] < impale_stored[min_i]) min_i = j;
                    }
                    if (stored_1 > impale_stored[min_i]) {
                        impale_stored[min_i] = stored_1;
                        impale_spec[min_i] = is_spec;
                    }
                }
            }
        }
        // Keywords.txt:7448-7449, Misc.lua:216-217: Impaling an Engulfed target grants 1 Darkness up to 50/s!
        if (t_ev < boss_engulfed_until_t - 1e-9) {
            if (t_ev >= imp_dark_win_t + 1.0 - 1e-9) {
                imp_dark_win_t = t_ev;
                imp_dark_win_used = 0.0;
            }
            double gain = std::min(static_cast<double>(k), std::max(0.0, 50.0 - imp_dark_win_used));
            if (gain > 0.0) {
                imp_dark_win_used += gain;
                if (in_ecl) {
                    dark_cur = std::min(in->max_dark, dark_cur + gain * 0.20);
                    if (in_ss_now) out->ss_impale_dark_gained += gain * 0.20;
                } else {
                    dark_cur = std::min(in->max_dark, dark_cur + gain);
                    glory_cur = std::min(100.0, glory_cur + gain * in->glory_gen_mult);
                    if (in_ss_now) out->ss_impale_dark_gained += gain;
                }
            }
        }
    };

    auto pop_impales = [&](int32_t max_n, double tm_now, double em_now, int32_t& out_spec_n) -> double {
        out_spec_n = 0;
        if (impale_n <= 0 || max_n <= 0) return 0.0;
        double tot = 0.0;
        int32_t cnt = std::min(max_n, impale_n);
        for (int32_t c = 0; c < cnt; ++c) {
            int32_t best_i = 0;
            for (int32_t j = 1; j < impale_n; ++j) {
                if (impale_stored[j] > impale_stored[best_i]) best_i = j;
            }
            double sv = impale_stored[best_i];
            int32_t sp_f = impale_spec[best_i];
            impale_stored[best_i] = impale_stored[impale_n - 1];
            impale_spec[best_i] = impale_spec[impale_n - 1];
            --impale_n;
            if (sp_f) {
                ++out_spec_n;
                tot += 1.60 * sv * in->impale_chaos_mit_factor * tm_now * em_now;
            } else {
                tot += sv * in->impale_phys_mit_factor * tm_now * em_now;
            }
        }
        return tot;
    };

    auto tick_bv = [&](double dt_s, bool in_ss_now, double tm_now, double em_now) -> double {
        if (!in->use_blade_vortex || bv_blades <= 1e-9 || dt_s <= 0.0) return 0.0;
        if (t_now - bv_last_created_t > 30.0) {
            bv_blades = 0.0; bv_dur_total = 0.0; bv_spectral_blades = 0.0;
            return 0.0;
        }
        double hits = 1.50 * bv_blades * dt_s;
        double spec_frac = std::clamp(bv_spectral_blades / std::max(1e-9, bv_blades), 0.0, 1.0);
        double hit1 = (1.0 - spec_frac) * in->bv_blade_hit + spec_frac * in->bv_blade_hit_spectral;
        double dmg = hits * hit1 * tm_now * em_now;
        if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) {
            boss_decay_cur += hits * in->hoc_decay_per_hit;
        }
        bv_dur_total = std::max(0.0, bv_dur_total - hits);
        double old_b = bv_blades;
        bv_blades = std::min(bv_blades, bv_dur_total / std::max(1.0, in->bv_max_hits_boss));
        if (old_b > 1e-9) bv_spectral_blades *= (bv_blades / old_b);
        if (in_ss_now) {
            out->ss_bv_avg_blades_w += bv_blades * dt_s;
        }
        return dmg;
    };

    struct WitherEntryCpp { double rem_d; double amt; };
    double ab_frac = 0.0;
    double ab_until_t = -1.0;
    double fb_until_t = -1.0;
    bool fb_ele_cl = false;
    std::vector<ActiveIgniteCpp> active_ignites;
    active_ignites.reserve(24);
    std::vector<WitherEntryCpp> wither_q;
    wither_q.reserve(32);
    double wp_timer = 0.0;
    double cur_wither_stacks = 0.0;
    const bool ignite_dot_on = in->ignite_dot_on != 0;
    const bool ring_blackflame_on = in->ring_blackflame != 0;

    auto on_rift_proc = [&](double now_t, bool in_ss_flag) {
        if (now_t < fb_until_t - 1e-9) return;
        if (ab_frac > 0.0 && now_t >= ab_until_t - 1e-9) ab_frac = 0.0;
        ab_frac += 0.50;
        if (in_ss_flag) ++out->ss_ab_procs;
        if (ab_frac >= 1.0 - 1e-9) {
            ab_frac = 0.0;
            ab_until_t = -1.0;
            fb_until_t = now_t + in->fully_broken_dur_s;
            fb_ele_cl = true;
            if (in_ss_flag) ++out->ss_fb_procs;
        } else {
            ab_until_t = now_t + in->fully_broken_dur_s;
        }
    };

    auto push_ignite_dot = [&](double now_t, int32_t n_h, double contrib_landed_1, double hit_prob, double prev_flam) {
        if (!ignite_dot_on || n_h <= 0 || contrib_landed_1 <= 0.0 || hit_prob <= 1e-9) return;
        double ail_th = ail.ailment_threshold;
        if (ail_th <= 0.0) return;
        double flam_1 = in->ignite_chance_mult_c * (contrib_landed_1 * hit_prob / ail_th) * ail.ignite_chance_mult;
        if (flam_1 <= 0.0) return;
        double cf = prev_flam;
        double q_no = 1.0;
        for (int32_t i = 0; i < n_h; ++i) {
            cf += flam_1;
            double p_k = std::min(1.0, cf) * hit_prob;
            q_no *= (1.0 - p_k);
        }
        double p_inf = 1.0 - q_no;
        if (p_inf <= 1e-9) return;
        double b_dps = 0.20 * contrib_landed_1 * in->ignite_mag_mult;
        double exp_t = now_t + in->eff_ignite_dur_s;
        std::vector<ActiveIgniteCpp> kept;
        kept.reserve(active_ignites.size() + 1);
        for (const auto& ig : active_ignites) {
            if (ig.exp_t <= now_t + 1e-9) continue;
            if (p_inf >= 0.999 && ig.exp_t <= exp_t + 1e-9 && ig.base_dps <= b_dps + 1e-9) continue;
            kept.push_back(ig);
        }
        kept.push_back({exp_t, b_dps, p_inf});
        std::stable_sort(kept.begin(), kept.end(), [](const ActiveIgniteCpp& a, const ActiveIgniteCpp& b) {
            return a.base_dps > b.base_dps;
        });
        if (kept.size() > 16) kept.resize(16);
        active_ignites.swap(kept);
    };

    auto advance_boss_dot_and_fb = [&](double t_start, double dt_s, bool in_ss_flag) {
        if (dt_s <= 0.0) return;
        double t_end = t_start + dt_s;
        if (in_ss_flag && fb_until_t > t_start + 1e-9) {
            out->ss_fb_time += std::max(0.0, std::min(t_end, fb_until_t) - t_start);
        }
        double ignited_dt = 0.0, ign_energy = 0.0;
        if (ignite_dot_on) {
            eval_active_ignites_step_cpp(active_ignites, t_start, dt_s, ignited_dt, ign_energy);
            if (ign_energy > 0.0) {
                ail.prune(t_start);
                double tm_dot = 1.0, h_d = 0.0, e_d = 0.0;
                ail.taken_and_harness(t_start, tm_dot, h_d, e_d);
                if (in->her_decl_active && t_start < her_decl_until - 1e-9) tm_dot += 0.10;
                double dot_tm = tm_dot + 0.05 * cur_wither_stacks;
                double ign_dmg = ign_energy * in->ignite_res_mult * dot_tm;
                if (ign_dmg > 0.0) {
                    out->cum_dmg_from_0 += ign_dmg;
                    if (out->ttk_5m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_arbiter) {
                        out->ttk_5m = round2_py(t_end);
                    }
                    if (out->ttk_22m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_uber) {
                        out->ttk_22m = round2_py(t_end);
                    }
                    if (!in->empty_start && in_ecl && ecl_cycle_count == 1) {
                        out->opener_ecl_dmg += ign_dmg;
                    }
                    if (in_ss_flag) {
                        out->ss_dmg_ignite += ign_dmg;
                        out->ss_dmg_tot += ign_dmg;
                        if (in_ecl) out->ss_dmg_ecl += ign_dmg;
                        else out->ss_dmg_norm += ign_dmg;
                    }
                }
            }
        }
        if (in_ss_flag) {
            out->ss_wither_stacks_w += cur_wither_stacks * dt_s;
            out->ss_ignite_time_w += ignited_dt;
        }
        double decay_dt = ring_blackflame_on ? std::max(0.0, dt_s - ignited_dt) : dt_s;
        if (!wither_q.empty() && decay_dt > 0.0) {
            size_t w = 0;
            for (size_t r = 0; r < wither_q.size(); ++r) {
                double nd = wither_q[r].rem_d - decay_dt;
                if (nd > 1e-9) {
                    wither_q[w] = {nd, wither_q[r].amt};
                    ++w;
                }
            }
            wither_q.resize(w);
        }
        if (in->wp_freq_s > 0.0) {
            wp_timer += dt_s;
            while (wp_timer >= in->wp_freq_s - 1e-9) {
                wp_timer -= in->wp_freq_s;
                wither_q.push_back({in->wp_dur_s, 1.0});
            }
        }
        if (in->wither_rate_s > 0.0) {
            wither_q.push_back({4.0, in->wither_rate_s * dt_s});
        }
        if (!wither_q.empty()) {
            std::stable_sort(wither_q.begin(), wither_q.end(), [](const WitherEntryCpp& a, const WitherEntryCpp& b) {
                return a.rem_d > b.rem_d;
            });
            double tot_w = 0.0;
            size_t w = 0;
            for (size_t r = 0; r < wither_q.size(); ++r) {
                if (tot_w >= 10.0 - 1e-9) break;
                double take_w = std::min(wither_q[r].amt, 10.0 - tot_w);
                wither_q[w] = {wither_q[r].rem_d, take_w};
                ++w;
                tot_w += take_w;
            }
            wither_q.resize(w);
            cur_wither_stacks = std::min(10.0, tot_w);
        } else {
            cur_wither_stacks = 0.0;
        }
    };

    auto record_extra_step = [&](double dt_s, double dmg_tot, double dmg_wb, double dmg_bv, double dmg_wrath, double dmg_ek_se, bool in_ss_now, double cost_paid, bool not_low_m) {
        out->cum_dmg_from_0 += dmg_tot;
        if (out->ttk_5m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_arbiter) {
            out->ttk_5m = round2_py(t_now + dt_s);
        }
        if (out->ttk_22m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_uber) {
            out->ttk_22m = round2_py(t_now + dt_s);
        }
        if (!in->empty_start && in_ecl && ecl_cycle_count == 1) {
            out->opener_ecl_dmg += dmg_tot;
            out->opener_ecl_t += dt_s;
        }
        double t_next = t_now + dt_s;
        advance_shades(dt_s, in_ecl);
        advance_dark_and_glory(dt_s);
        advance_boss_dot_and_fb(t_now, dt_s, in_ss_now);
        if (in_ss_now) {
            out->ss_dmg_tot += dmg_tot;
            out->ss_dmg_player += dmg_tot;
            out->ss_dmg_wb += dmg_wb;
            out->ss_dmg_bv += dmg_bv;
            out->ss_dmg_wrath += dmg_wrath;
            out->ss_dmg_ek_se += dmg_ek_se;
            if (in_ecl) {
                out->ss_dmg_ecl += dmg_tot;
                out->ss_dmg_player_ecl += dmg_tot;
                out->ss_time_ecl += dt_s;
                out->ss_mana_spend_ecl += cost_paid;
                if (not_low_m) out->ss_chakra_ecl_time += dt_s;
            } else {
                out->ss_dmg_norm += dmg_tot;
                out->ss_dmg_player_norm += dmg_tot;
                out->ss_time_norm += dt_s;
                out->ss_mana_spend_norm += cost_paid;
                if (not_low_m) out->ss_chakra_norm_time += dt_s;
            }
            if (not_low_m) out->ss_chakra_time += dt_s;
            if (!skip_uptimes) ail.add_uptimes(t_now, t_next, skip_diag, out->up_acc);
        }
        if (has_mana_leech && in_ss_now) finish_leech_step(t_next, in_ecl);
        t_now = t_next;
    };

    auto pause_cd_if_stealth = [&](double dt_s) {
        if (shroud_ambush_pending && dt_s > 0.0) {
            next_shroud_t += dt_s;
            next_whisp_ready += dt_s;
            unb_cd_ready_t += dt_s;
        }
    };

    int strike_idx = 0;
    const double sim_dur = in->sim_dur;
    const double steady_start = in->steady_start;

    while (t_now < sim_dur - 1e-9) {
        bool in_ss = t_now >= steady_start - 1e-9;

        if (!in_ecl && glory_cur >= 100.0 - 1e-9 && dark_cur >= std::min(in->max_dark, 15.0) - 1e-9) {
            if (in->whisp_emp_per_cast > 0 && whisp_emp_charges <= 1e-9 && t_now >= next_whisp_ready - 1e-9) {
                ledger_advance(t_now);
                bool w_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
                if (ledger_spend(t_now, in->whisp_cost)) {
                    whisp_emp_charges = static_cast<double>(in->whisp_emp_per_cast) / in->whisp_charge_step;
                    ++out->paid_casts[0];
                    rec_spend(0, in->whisp_cost);
                    double w_dt = std::min(in->t_whisp_cast, sim_dur - t_now);
                    double t_after_w = t_now + w_dt;
                    pause_cd_if_stealth(w_dt);
                    next_whisp_ready = t_after_w + in->whisp_cd_s;
                    advance_shades(w_dt, false);
                    advance_dark_and_glory(w_dt);
                    advance_boss_dot_and_fb(t_now, w_dt, in_ss);
                    if (in_ss) {
                        out->ss_mana_spend_norm += in->whisp_cost;
                        out->ss_time_norm += w_dt;
                        ++out->ss_whisp_casts;
                        if (w_not_low) {
                            out->ss_chakra_time += w_dt;
                            out->ss_chakra_norm_time += w_dt;
                        }
                        if (!skip_uptimes) ail.add_uptimes(t_now, t_after_w, skip_diag, out->up_acc);
                    }
                    if (has_mana_leech && in_ss) finish_leech_step(t_after_w, in_ecl);
                    t_now = t_after_w;
                    if (t_now >= sim_dur - 1e-9) break;
                    in_ss = t_now >= steady_start - 1e-9;
                } else {
                    ++out->failed_casts[0];
                }
            }
            ledger_advance(t_now);
            bool e_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
            if (ledger_spend(t_now, in->ecl_cost)) {
                ++out->paid_casts[1];
                rec_spend(1, in->ecl_cost);
                double e_dt = std::min(in->t_ecl_cast, sim_dur - t_now);
                double t_after_e = t_now + e_dt;
                pause_cd_if_stealth(e_dt);
                advance_shades(e_dt, false);
                advance_dark_and_glory(e_dt);
                advance_boss_dot_and_fb(t_now, e_dt, in_ss);
                if (in_ss) {
                    out->ss_mana_spend_ecl += in->ecl_cost;
                    out->ss_time_ecl += e_dt;
                    if (e_not_low) {
                        out->ss_chakra_time += e_dt;
                        out->ss_chakra_ecl_time += e_dt;
                    }
                    if (!skip_uptimes) ail.add_uptimes(t_now, t_after_e, skip_diag, out->up_acc);
                }
                if (has_mana_leech && in_ss) finish_leech_step(t_after_e, true);
                t_now = t_after_e;
                if (t_now >= sim_dur - 1e-9) break;
                in_ss = t_now >= steady_start - 1e-9;
                in_ecl = true;
                ecl_active_t = 0.0;
                ++ecl_cycle_count;
                bool retained = (ecl_cycle_count * in->ecl_retain_pct_int) / 100 > ((ecl_cycle_count - 1) * in->ecl_retain_pct_int) / 100;
                glory_cur = retained ? 40.0 : 0.0;
            } else {
                ++out->failed_casts[1];
            }
        }

        if (in->whisp_on_cooldown && in->whisp_emp_per_cast > 0 && whisp_emp_charges <= 1e-9 && t_now >= next_whisp_ready - 1e-9) {
            ledger_advance(t_now);
            bool w_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
            if (ledger_spend(t_now, in->whisp_cost)) {
                whisp_emp_charges = static_cast<double>(in->whisp_emp_per_cast) / in->whisp_charge_step;
                ++out->paid_casts[0];
                rec_spend(0, in->whisp_cost);
                double w_dt = std::min(in->t_whisp_cast, sim_dur - t_now);
                double t_after_w = t_now + w_dt;
                pause_cd_if_stealth(w_dt);
                next_whisp_ready = t_after_w + in->whisp_cd_s;
                advance_shades(w_dt, in_ecl);
                advance_dark_and_glory(w_dt);
                advance_boss_dot_and_fb(t_now, w_dt, in_ss);
                if (in_ss) {
                    if (in_ecl) { out->ss_mana_spend_ecl += in->whisp_cost; out->ss_time_ecl += w_dt; }
                    else { out->ss_mana_spend_norm += in->whisp_cost; out->ss_time_norm += w_dt; }
                    ++out->ss_whisp_casts;
                    if (w_not_low) {
                        out->ss_chakra_time += w_dt;
                        if (in_ecl) out->ss_chakra_ecl_time += w_dt;
                        else out->ss_chakra_norm_time += w_dt;
                    }
                    if (!skip_uptimes) ail.add_uptimes(t_now, t_after_w, skip_diag, out->up_acc);
                }
                if (has_mana_leech && in_ss) finish_leech_step(t_after_w, in_ecl);
                t_now = t_after_w;
                if (t_now >= sim_dur - 1e-9) break;
                in_ss = t_now >= steady_start - 1e-9;
            } else {
                ++out->failed_casts[0];
            }
        }

        if (!in->stealth_blocked_by_minion && !in_ecl && t_now >= next_shroud_t - 1e-9 && (glory_cur < 75.0 || dark_cur >= in->max_dark - 2.0)) {
            ledger_advance(t_now);
            bool sh_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
            if (ledger_spend(t_now, in->shroud_cost)) {
                ++out->paid_casts[2];
                rec_spend(2, in->shroud_cost);
                double sh_as_inc = in->inc_as_base + (sh_not_low ? in->as_not_low_mana : 0.0) + (in->shroud_rapid_attacks ? 20.0 : 0.0);
                double sh_aps = std::max(0.5, in->base_sa_aps * std::max(0.2, 1.0 + sh_as_inc * 0.01) * 0.80);
                double sh_dt = std::min(1.0 / sh_aps, sim_dur - t_now);
                double t_after_sh = t_now + sh_dt;
                pause_cd_if_stealth(sh_dt);
                advance_shades(sh_dt, false);
                spawn_shade(in->shroud_shade_dur, t_after_sh, in->shroud_volatile_hit);
                double new_dark_sh = std::min(in->max_dark, dark_cur + 10.0);
                double act_dark_sh = std::max(0.0, new_dark_sh - dark_cur);
                dark_cur = new_dark_sh;
                glory_cur = std::min(100.0, glory_cur + act_dark_sh * in->glory_gen_mult);
                advance_dark_and_glory(sh_dt);
                advance_boss_dot_and_fb(t_now, sh_dt, in_ss);
                if (in_ss) {
                    out->ss_mana_spend_norm += in->shroud_cost;
                    out->ss_time_norm += sh_dt;
                    if (sh_not_low) {
                        out->ss_chakra_time += sh_dt;
                        out->ss_chakra_norm_time += sh_dt;
                    }
                    if (!skip_uptimes) ail.add_uptimes(t_now, t_after_sh, skip_diag, out->up_acc);
                }
                ail.on_shroud_cast(t_now, in->shroud_blinds != 0, in->shroud_in_hit_range != 0);
                if (in->shroud_blazing_crit && in->shroud_in_hit_range && in->shroud_crit_p > 0.0) {
                    boss_blazing_events.push_back({t_now + 5.0, in->shroud_crit_p});
                }
                shroud_ambush_pending = true;
                next_shroud_t = t_after_sh + in->shroud_cd;
                if (has_mana_leech && in_ss) finish_leech_step(t_after_sh, false);
                t_now = t_after_sh;
                if (t_now >= sim_dur - 1e-9) break;
                in_ss = t_now >= steady_start - 1e-9;
            } else {
                ++out->failed_casts[2];
            }
        }

        if (in->use_despair && in->despair_active_lv > 0 && t_now >= despair_expires_t - 1e-9) {
            ledger_advance(t_now);
            bool d_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
            if (ledger_spend(t_now, in->despair_cost)) {
                ++out->paid_casts[3];
                rec_spend(3, in->despair_cost);
                double d_dt = std::min(in->despair_cast_dt, sim_dur - t_now);
                double t_after_d = t_now + d_dt;
                pause_cd_if_stealth(d_dt);
                advance_shades(d_dt, in_ecl);
                advance_dark_and_glory(d_dt);
                advance_boss_dot_and_fb(t_now, d_dt, in_ss);
                despair_expires_t = t_after_d + in->despair_apply_delay_s + in->despair_dur_s;
                if (in_ss) {
                    if (in_ecl) { out->ss_mana_spend_ecl += in->despair_cost; out->ss_time_ecl += d_dt; }
                    else { out->ss_mana_spend_norm += in->despair_cost; out->ss_time_norm += d_dt; }
                    if (d_not_low) {
                        out->ss_chakra_time += d_dt;
                        if (in_ecl) out->ss_chakra_ecl_time += d_dt;
                        else out->ss_chakra_norm_time += d_dt;
                    }
                    if (!skip_uptimes) ail.add_uptimes(t_now, t_after_d, skip_diag, out->up_acc);
                }
                if (has_mana_leech && in_ss) finish_leech_step(t_after_d, in_ecl);
                t_now = t_after_d;
                if (t_now >= sim_dur - 1e-9) break;
                in_ss = t_now >= steady_start - 1e-9;
            } else {
                ++out->failed_casts[3];
            }
        }

        if (in->chayula_grasp_of_void && t_now >= void_ill_next_t - 1e-9 && static_cast<int32_t>(active_shades.size()) < in->shades_total) {
            spawn_shade(in->inf_shades ? 999.0 : 2.0, t_now, 0.0);
            void_ill_next_t = t_now + std::max(6.0, in->void_ill_cd);
        }

        if (in->fidelio_curtain_call && t_now >= next_fidelio_t - 1e-9) {
            if (static_cast<int32_t>(active_shades.size()) < in->shades_total) {
                spawn_shade(in->inf_shades ? 999.0 : in->shade_dur, t_now, 0.0);
            }
            ail.on_shroud_cast(t_now, true, true);
            next_fidelio_t = t_now + 2.5;
        }
        if (in->gloomform_presence_blind) {
            ail.on_shroud_cast(t_now, true, true);
        }

        // Dreamer's Wrath living-boss Decay detonation (`HeraldOfChayulaActivePlayer`, `other.lua:27643-27780`: 0.50s / as_mult, 0 Mana).
        if (in->ho_chayula_active && in->hoc_dmg_per_decay_boss > 0.0 && boss_decay_cur > 1e-9 && t_now >= next_wrath_t - 1e-9) {
            ledger_advance(t_now);
            bool wr_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
            double wr_as = std::max(0.2, 1.0 + (in->inc_as_base + (wr_not_low ? in->as_not_low_mana : 0.0)) * 0.01);
            double wr_dt = std::min(0.50 / wr_as, sim_dur - t_now);
            double wr_tm = 1.0;
            {
                double h_dummy = 0.0, e_dummy = 0.0;
                ail.prune(t_now);
                ail.taken_and_harness(t_now, wr_tm, h_dummy, e_dummy);
                if (in->her_decl_active && t_now < her_decl_until - 1e-9) wr_tm += 0.10;
            }
            double wr_em = 1.0;
            if (in->use_attrition) {
                double at_s = (in_ss && out->ttk_22m >= 0.0) ? std::min(in->attrition_max_pct, 0.5 * std::max(2.0, out->ttk_22m)) : std::min(in->attrition_max_pct, std::max(0.0, t_now));
                wr_em *= 1.0 + at_s / 100.0;
            }
            double wr_dmg = boss_decay_cur * in->hoc_dmg_per_decay_boss * wr_tm * wr_em;
            if (ignite_dot_on && in->toc_f > 0.0 && wr_dmg > 0.0) {
                ail.prune(t_now);
                double prev_flam_wr = ail.flam_sum;
                double wr_pre_ch = wr_dmg / std::max(1e-9, wr_tm * in->hoc_rm_boss);
                ail.on_hit_group_pos(t_now, 1, wr_dmg, 0.0, in->toc_f * wr_pre_ch, 0.0, 0.0, player_flags, false, in_ss, 0.0, -1.0, false, -2);
                push_ignite_dot(t_now, 1, in->toc_f * wr_pre_ch, 1.0, prev_flam_wr);
            }
            double bv_d = tick_bv(wr_dt, in_ss, wr_tm, wr_em);
            if (in_ss) {
                ++out->ss_wrath_procs;
                out->ss_boss_decay_detonated += boss_decay_cur;
            }
            boss_decay_cur = 0.0;
            next_wrath_t = t_now + wr_dt + (in->wrath_cycle_s > 0.0 ? in->wrath_cycle_s : 3.0);
            record_extra_step(wr_dt, wr_dmg + bv_d, 0.0, bv_d, wr_dmg, 0.0, in_ss, 0.0, wr_not_low);
            if (in->ttk_22m_only && out->ttk_22m >= 0.0) break;
            continue;
        }

        // Perma-Eclipse Glory Battery (Blade of Night -> Whirling Blades Impale-on-Engulfed Darkness 50/s)
        // OR Acolyte of Decay primary boss rotation (`boss_skill_mode == 1`: BoN + EK + WB + Blade Vortex + Dreamer's Wrath)
        bool run_battery = (in->boss_skill_mode == 0 && in->use_wb_glory_battery && !in_ecl && glory_cur < 100.0 - 1e-9);
        if (in->boss_skill_mode == 1 || run_battery) {
            ledger_advance(t_now);
            bool ex_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
            double ex_tm = 1.0;
            {
                double h_dummy = 0.0, e_dummy = 0.0;
                ail.prune(t_now);
                ail.taken_and_harness(t_now, ex_tm, h_dummy, e_dummy);
                if (in->her_decl_active && t_now < her_decl_until - 1e-9) ex_tm += 0.10;
            }
            double ex_em = 1.0;
            if (in->use_attrition) {
                double at_s = (in_ss && out->ttk_22m >= 0.0) ? std::min(in->attrition_max_pct, 0.5 * std::max(2.0, out->ttk_22m)) : std::min(in->attrition_max_pct, std::max(0.0, t_now));
                ex_em *= 1.0 + at_s / 100.0;
            }
            if (t_now >= boss_engulfed_until_t - 0.5) {
                double dt_s = std::min(in->bon_boss_dt, sim_dur - t_now);
                double paid_c = 0.0;
                double d_hit = 0.0;
                if (ledger_spend(t_now, in->bon_boss_cost)) {
                    paid_c = in->bon_boss_cost;
                    d_hit = in->bon_boss_hit * ex_tm * ex_em;
                    boss_engulfed_until_t = t_now + dt_s + 6.0;
                    boss_engulfed_consumes_rem = 3;
                    ail.on_shroud_cast(t_now, true, true);
                    if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) boss_decay_cur += in->hoc_decay_per_hit;
                    if (in->sa_impales_per_hit > 0) push_impales(t_now, in->sa_impales_per_hit, in->sa_impale_stored_1, 0, in_ss);
                    if (d_hit > 0.0) {
                        ail.on_hit_group_pos(t_now, 1, d_hit, d_hit * 0.35, d_hit * 0.15, d_hit * 0.35, 0.0, player_flags, false, in_ss, 0.5, -1.0, false, -2);
                    }
                }
                double bv_d = tick_bv(dt_s, in_ss, ex_tm, ex_em);
                record_extra_step(dt_s, d_hit + bv_d, d_hit, bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low);
                if (in->ttk_22m_only && out->ttk_22m >= 0.0) break;
                continue;
            } else if (in->boss_skill_mode == 1 && in->use_ethereal_knives && shroud_ambush_pending && impale_n < 12) {
                double dt_s = std::min(in->ek_dt, sim_dur - t_now);
                double paid_c = 0.0;
                if (ledger_spend(t_now, in->ek_cost)) {
                    paid_c = in->ek_cost;
                    push_impales(t_now, in->ek_boss_hits, in->ek_spectral_stored_1, 1, in_ss);
                    if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) boss_decay_cur += static_cast<double>(in->ek_boss_hits) * in->hoc_decay_per_hit;
                }
                double bv_d = tick_bv(dt_s, in_ss, ex_tm, ex_em);
                record_extra_step(dt_s, bv_d, 0.0, bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low);
                if (in->ttk_22m_only && out->ttk_22m >= 0.0) break;
                continue;
            } else if (in->boss_skill_mode == 1 && impale_n >= 2 && bv_blades < 49.0 && !(!in_ecl && glory_cur < 100.0 - 1e-9)) {
                double dt_s = std::min(in->bv_extract_dt, sim_dur - t_now);
                double paid_c = 0.0;
                double d_ext = 0.0;
                if (ledger_spend(t_now, in->bv_extract_mana)) {
                    paid_c = in->bv_extract_mana;
                    int32_t n_spec = 0;
                    double imp_d = pop_impales(2, ex_tm, ex_em, n_spec);
                    d_ext = in->bv_extract_hit * ex_tm * ex_em + imp_d;
                    if (bv_blades < 50.0) {
                        double add_b = std::min(1.0, 50.0 - bv_blades);
                        bv_blades += add_b;
                        bv_dur_total = std::min(50.0 * in->bv_max_hits_boss, bv_dur_total + add_b * in->bv_max_hits_boss);
                        if (n_spec > 0) bv_spectral_blades = std::min(bv_blades, bv_spectral_blades + add_b);
                    }
                    bv_last_created_t = t_now;
                    if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) boss_decay_cur += in->hoc_decay_per_hit;
                }
                double bv_d = tick_bv(dt_s, in_ss, ex_tm, ex_em);
                record_extra_step(dt_s, d_ext + bv_d, 0.0, d_ext + bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low);
                if (in->ttk_22m_only && out->ttk_22m >= 0.0) break;
                continue;
            } else {
                double dt_s = std::min(in->wb_boss_dt, sim_dur - t_now);
                double paid_c = 0.0;
                double d_wb = 0.0;
                bool wb_amb = in_ecl || shroud_ambush_pending;
                double amb_m = 1.0;
                if (ledger_spend(t_now, in->wb_boss_cost)) {
                    paid_c = in->wb_boss_cost;
                    if (!in_ecl && shroud_ambush_pending) {
                        double exp_d = dark_cur;
                        dark_cur = 0.0;
                        shroud_ambush_pending = false;
                        if (in->her_decl_active) her_decl_until = t_now + 4.0;
                        amb_m = 1.0 + 0.02 * (exp_d * dark_eff_factor) * dark_tort_dmg_scale;
                    } else if (in_ecl) {
                        amb_m = in->dark_more;
                    }
                    int32_t wb_hits = wb_amb ? in->wb_boss_hits_amb : in->wb_boss_hits_norm;
                    d_wb = static_cast<double>(wb_hits) * in->wb_boss_hit_1 * amb_m * ex_tm * ex_em;
                    push_impales(t_now, wb_hits * in->wb_impales_per_hit, in->wb_impale_stored_1, 0, in_ss);
                    if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) {
                        boss_decay_cur += static_cast<double>(wb_hits) * in->hoc_decay_per_hit;
                    }
                    if (d_wb > 0.0) {
                        ail.on_hit_group_pos(t_now, wb_hits, d_wb, d_wb * 0.35, d_wb * 0.15, d_wb * 0.35, 0.0, player_flags, false, in_ss, 0.5, -1.0, false, -2);
                    }
                }
                double bv_d = tick_bv(dt_s, in_ss, ex_tm, ex_em);
                record_extra_step(dt_s, d_wb + bv_d, d_wb, bv_d, 0.0, 0.0, in_ss, paid_c, ex_not_low);
                if (in->ttk_22m_only && out->ttk_22m >= 0.0) break;
                continue;
            }
        }

        if (in->boss_skill_mode == 0 && in->use_shadow_extraction && boss_engulfed_consumes_rem > 0 && t_now < boss_engulfed_until_t - 1e-9 && static_cast<int32_t>(active_shades.size()) < in->shades_total) {
            ledger_advance(t_now);
            bool se_not_low = (ml.cur + boss_mana_overflow) > mana_low_thresh;
            double dt_s = std::min(in->se_dt, sim_dur - t_now);
            if (ledger_spend(t_now, in->se_cost)) {
                --boss_engulfed_consumes_rem;
                double se_d = in->se_spin_hit + in->se_backstab_hit + in->se_grasp_hit;
                spawn_shade(in->inf_shades ? 999.0 : in->shade_dur, t_now + dt_s, 0.0);
                if (in_ecl) dark_cur = std::min(in->max_dark, dark_cur + 3.0 * 0.20);
                else {
                    dark_cur = std::min(in->max_dark, dark_cur + 3.0);
                    glory_cur = std::min(100.0, glory_cur + 3.0 * in->glory_gen_mult);
                }
                if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) boss_decay_cur += 5.0 * in->hoc_decay_per_hit;
                double bv_d = tick_bv(dt_s, in_ss, 1.0, 1.0);
                record_extra_step(dt_s, se_d + bv_d, 0.0, bv_d, 0.0, se_d, in_ss, in->se_cost, se_not_low);
                if (in->ttk_22m_only && out->ttk_22m >= 0.0) break;
                continue;
            }
        }

        if (ail.use_unbound && in_ecl && t_now >= unb_active_until - 1e-9 && t_now >= unb_cd_ready_t - 1e-9 && ail.unb_fury >= 100.0 - 1e-9) {
            ail.unb_fury = 0.0;
            unb_active_until = t_now + in->unb_dur;
            unb_cd_ready_t = t_now + in->unb_cd_s;
            ++out->paid_casts[4];
        }
        bool unb_on = ail.use_unbound && t_now < unb_active_until - 1e-9;

        bool dark_tort_amb = in->has_dark_torture && !in_ecl && !shroud_ambush_pending && dark_cur >= 30.0 - 1e-9;
        bool is_amb = in_ecl || shroud_ambush_pending || dark_tort_amb;
        bool is_final_strike = false;
        int n_player_hits = 0;
        int next_combo_step = 0;
        sa_combo_step_cpp(strike_idx, is_amb, in->has_crescendo2 != 0, is_final_strike, n_player_hits, next_combo_step);

        ledger_advance(t_now);
        bool not_low_mana = (ml.cur + boss_mana_overflow) > mana_low_thresh;
        double cresc_as_inc = (in->has_crescendo2 && !is_final_strike) ? 25.0 : 0.0;
        double stealth_pres_pen = shroud_ambush_pending ? in->attack_speed_boss : 0.0;
        double cur_as_inc = in->inc_as_base_sup - stealth_pres_pen + (not_low_mana ? in->as_not_low_mana : 0.0) + cresc_as_inc;
        double as_mult = std::max(0.2, 1.0 + cur_as_inc * 0.01) * in->sa_as_more_mult;
        double cur_aps = std::max(0.5, in->base_sa_aps * as_mult * 1.10);
        double shade_dash_as_mult = std::max(0.2, 1.0 + (in->inc_as_base_sup - stealth_pres_pen + (not_low_mana ? in->as_not_low_mana : 0.0)) * 0.01) * in->sa_as_more_mult;
        double shade_dash_dt = 1.0 / std::max(0.5, in->base_sa_aps * shade_dash_as_mult * 0.90);
        double inv_aps = 1.0 / cur_aps;
        double rem_sim = sim_dur - t_now;
        double dt_step = std::min(rem_sim, inv_aps);

        if (!ledger_spend(t_now, in->sa_cost)) {
            ++out->failed_casts[5];
            strike_idx = 0;
            double t_next = t_now + dt_step;
            pause_cd_if_stealth(dt_step);
            advance_shades(dt_step, in_ecl);
            advance_dark_and_glory(dt_step);
            advance_boss_dot_and_fb(t_now, dt_step, in_ss);
            if (in_ss) {
                if (in_ecl) out->ss_time_ecl += dt_step;
                else out->ss_time_norm += dt_step;
                if (unb_on) out->ss_time_unb += dt_step;
                out->ss_aps_sum += cur_aps * dt_step;
                out->ss_aps_w += dt_step;
                if (!skip_uptimes) ail.add_uptimes(t_now, t_next, skip_diag, out->up_acc);
            }
            if (has_mana_leech && in_ss) finish_leech_step(t_next, in_ecl);
            t_now = t_next;
            continue;
        }

        ++out->paid_casts[5];
        rec_spend(5, in->sa_cost);
        if (in_ss) {
            if (in_ecl) out->ss_mana_spend_ecl += in->sa_cost;
            else out->ss_mana_spend_norm += in->sa_cost;
        }

        double amb_dark_ratio = 1.0;
        if (!in_ecl && shroud_ambush_pending) {
            double expended = dark_cur;
            dark_cur = 0.0;
            shroud_ambush_pending = false;
            if (in->her_decl_active) her_decl_until = t_now + 4.0;
            double actual_dark_more = 1.0 + 0.02 * (expended * dark_eff_factor) * dark_tort_dmg_scale;
            amb_dark_ratio = actual_dark_more / std::max(1e-9, in->dark_more);
        } else if (dark_tort_amb) {
            double expended = std::min(30.0, dark_cur);
            dark_cur = std::max(0.0, dark_cur - 30.0);
            double actual_dark_more = 1.0 + 0.02 * (expended * dark_eff_factor) * dark_tort_dmg_scale;
            amb_dark_ratio = actual_dark_more / std::max(1e-9, in->dark_more);
        }
        strike_idx = next_combo_step;

        ail.prune(t_now);
        double taken_m, h_generic_add, exp_ail_cnt;
        ail.taken_and_harness(t_now, taken_m, h_generic_add, exp_ail_cnt);
        if (in->her_decl_active && t_now < her_decl_until - 1e-9) taken_m += 0.10;
        double cold_t_add = need_cold_taken ? ail.cold_taken_add(t_now) : 0.0;
        bool is_fully_broken_now = t_now < fb_until_t - 1e-9;
        double cur_ab_frac = is_fully_broken_now ? 1.0 : ((ab_frac > 0.0 && t_now < ab_until_t - 1e-9) ? ab_frac : 0.0);
        double fb_phys_add = is_fully_broken_now ? in->fully_broken_taken_inc : 0.0;
        double fb_cl_add = (is_fully_broken_now && fb_ele_cl) ? in->fully_broken_taken_inc : 0.0;
        if (fb_cl_add != 0.0) cold_t_add += fb_cl_add;
        double light_t_add = fb_cl_add;
        double fire_t_add = ring_blackflame_on ? (0.05 * cur_wither_stacks) : 0.0;
        double cond_inc_add = in->cond_inc_static + h_generic_add;
        if (in->w_crit8 != 0.0) cond_inc_add += ail.p_crit_8s(t_now) * in->w_crit8;
        if (in->w_ail != 0.0) cond_inc_add += ail.p_any_ailment(t_now) * in->w_ail;
        if (in->w_chilled != 0.0 && ail.is_chilled_now(t_now)) cond_inc_add += in->w_chilled;
        if (in->w_shocked != 0.0) cond_inc_add += ail.shock_prob_fast(t_now) * in->w_shocked;
        if (in->w_frozen != 0.0 && ail.is_frozen_now(t_now)) cond_inc_add += in->w_frozen;
        if (in->w_ignited != 0.0) cond_inc_add += ail.p_ignite_now(t_now) * in->w_ignited;
        double p_blind_now = ail.blind_prob_total(t_now);
        if (in->w_blind != 0.0) cond_inc_add += p_blind_now * in->w_blind;
        double cond_ele_add = 0.0;
        if (in->need_echoing) {
            double p_ch_r, p_sh_r, p_ig_r;
            ail.echoing_probs(t_now, p_ch_r, p_sh_r, p_ig_r);
            cond_ele_add += p_ch_r * in->w_ech_ch + p_sh_r * in->w_ech_sh + p_ig_r * in->w_ech_ig;
        }
        bool ice_bite_on = t_now < ail.ice_bite_until_t - 1e-9;
        bool is_boss_frozen = t_now < ail.freeze_until_t - 1e-9;

        double extra_more_now = 1.0;
        if (in->use_attrition) {
            double attr_stacks = (in_ss && out->ttk_22m >= 0.0)
                ? std::min(in->attrition_max_pct, 0.5 * std::max(2.0, out->ttk_22m))
                : std::min(in->attrition_max_pct, std::max(0.0, t_now));
            extra_more_now *= 1.0 + attr_stacks / 100.0;
        }
        double sa_confl_mult = (in->sa_ele_confl && exp_ail_cnt > 0.0) ? (1.0 + 0.05 * exp_ail_cnt) : 1.0;
        double blind_acc_mult = 1.0 + p_blind_now * (in->blind_hit_ratio - 1.0);
        vol_dyn_m = taken_m * extra_more_now * blind_acc_mult;
        double exec2_m = in_ss ? in->sa_execute2_ss_mult
                               : ((in->sa_execute2 && out->cum_dmg_from_0 >= 0.65 * in->scenario_hp_uber) ? 1.50 : 1.0);
        double exec3_m = in_ss ? in->sa_execute3_ss_mult
                               : (in->sa_execute3_player_mult * ((in->sa_execute3 && out->cum_dmg_from_0 >= 0.65 * in->scenario_hp_uber) ? 1.30 : 1.0));
        bool is_boss_ll = out->cum_dmg_from_0 >= 0.65 * in->scenario_hp_uber;
        double ll_pass_m = in_ss ? (in->ll_hit_ss_mult * in->ll_crit_ss_mult)
                                 : (is_boss_ll ? (in->ll_hit_m * in->ll_crit_m) : 1.0);
        const double b_op_norm = (in->boss_open_norm_m > 0.0) ? in->boss_open_norm_m : 1.0;
        const double b_op_amb = (in->boss_open_amb_m > 0.0) ? in->boss_open_amb_m : 1.0;
        const double b_op_ss_norm = (in->boss_open_ss_norm_m > 0.0) ? in->boss_open_ss_norm_m : 1.0;
        const double b_op_ss_amb = (in->boss_open_ss_amb_m > 0.0) ? in->boss_open_ss_amb_m : 1.0;
        bool is_boss_open = out->cum_dmg_from_0 < 0.05 * in->scenario_hp_uber;
        double boss_open_m = in_ss ? (is_amb ? b_op_ss_amb : b_op_ss_norm)
                                   : (is_boss_open ? (is_amb ? b_op_amb : b_op_norm) : 1.0);
        double extra_more_eff = extra_more_now * sa_confl_mult * blind_acc_mult * exec2_m * exec3_m * ll_pass_m * boss_open_m;

        if (in->use_attrition && t_now >= in->attrition_cull_s) {
            if (out->ttk_5m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_arbiter * 0.95) {
                out->ttk_5m = round2_py(t_now);
            }
            if (out->ttk_22m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_uber * 0.95) {
                out->ttk_22m = round2_py(t_now);
                if (in->ttk_22m_only) break;
            }
        }

        bool is_anc_boost_now = in->has_anc_crescendo && is_final_strike;
        double emp_prob = std::clamp(whisp_emp_charges, 0.0, 1.0);
        if (emp_prob > 1e-9) {
            whisp_emp_charges = std::max(0.0, whisp_emp_charges - 1.0);
            if (in_ss) out->ss_whisp_emp_attacks += emp_prob;
        }
        double p_blaz_now = in->shroud_blazing_crit ? p_boss_blazing(t_now) : 0.0;
        auto eval_sa_blaz = [&](
            bool is_sh_arg, bool wh_arg, bool anc_arg, double extra_m_arg,
            double& o_tot, double& o_c, double& o_f, double& o_l, double& o_p, double& o_pc, double& o_ch, double& o_fp
        ) {
            bool amb_a = is_amb;
            if (p_blaz_now <= 1e-9) {
                compute_sa_hit(amb_a, is_sh_arg, unb_on, ice_bite_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_arg, is_boss_frozen, extra_m_arg, anc_arg,
                               light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, false,
                               o_tot, o_c, o_f, o_l, o_p, o_pc, o_ch, o_fp);
            } else if (p_blaz_now >= 1.0 - 1e-9) {
                compute_sa_hit(amb_a, is_sh_arg, unb_on, ice_bite_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_arg, is_boss_frozen, extra_m_arg, anc_arg,
                               light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, true,
                               o_tot, o_c, o_f, o_l, o_p, o_pc, o_ch, o_fp);
            } else {
                double t0, c0, f0, l0, p0, pc0, ch0, fp0;
                double t1, c1, f1, l1, p1, pc1, ch1, fp1;
                compute_sa_hit(amb_a, is_sh_arg, unb_on, ice_bite_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_arg, is_boss_frozen, extra_m_arg, anc_arg,
                               light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, false,
                               t0, c0, f0, l0, p0, pc0, ch0, fp0);
                compute_sa_hit(amb_a, is_sh_arg, unb_on, ice_bite_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_arg, is_boss_frozen, extra_m_arg, anc_arg,
                               light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, true,
                               t1, c1, f1, l1, p1, pc1, ch1, fp1);
                double wb0 = 1.0 - p_blaz_now;
                o_tot = wb0 * t0 + p_blaz_now * t1;
                o_c = wb0 * c0 + p_blaz_now * c1;
                o_f = wb0 * f0 + p_blaz_now * f1;
                o_l = wb0 * l0 + p_blaz_now * l1;
                o_p = wb0 * p0 + p_blaz_now * p1;
                o_pc = wb0 * pc0 + p_blaz_now * pc1;
                o_ch = wb0 * ch0 + p_blaz_now * ch1;
                o_fp = wb0 * fp0 + p_blaz_now * fp1;
            }
        };

        double p1_tot, p1_c, p1_f, p1_l, p1_phys, p_crit, p1_ch, p1_f_pre;
        double p_em = extra_more_eff * amb_dark_ratio;
        if (emp_prob >= 1.0 - 1e-9) {
            eval_sa_blaz(false, true, is_anc_boost_now, p_em, p1_tot, p1_c, p1_f, p1_l, p1_phys, p_crit, p1_ch, p1_f_pre);
        } else if (emp_prob <= 1e-9) {
            eval_sa_blaz(false, false, is_anc_boost_now, p_em, p1_tot, p1_c, p1_f, p1_l, p1_phys, p_crit, p1_ch, p1_f_pre);
        } else {
            double et, ec, ef, el, ep, epc, ech, efp;
            double nt, nc, nf, nl, np, npc, nch, nfp;
            eval_sa_blaz(false, true, is_anc_boost_now, p_em, et, ec, ef, el, ep, epc, ech, efp);
            eval_sa_blaz(false, false, is_anc_boost_now, p_em, nt, nc, nf, nl, np, npc, nch, nfp);
            double wn = 1.0 - emp_prob;
            p1_tot = emp_prob * et + wn * nt;
            p1_c = emp_prob * ec + wn * nc;
            p1_f = emp_prob * ef + wn * nf;
            p1_l = emp_prob * el + wn * nl;
            p1_phys = emp_prob * ep + wn * np;
            p_crit = emp_prob * epc + wn * npc;
            p1_ch = emp_prob * ech + wn * nch;
            p1_f_pre = emp_prob * efp + wn * nfp;
        }
        (void)p1_f;
        double dnp = static_cast<double>(n_player_hits);
        double p_tot = dnp * p1_tot;
        double p_c = dnp * p1_c;
        double p_l = dnp * p1_l;
        double p_ch = dnp * p1_ch;
        double p_f_pre = dnp * p1_f_pre;

        double eff_hit_now = std::min(1.0, in->hit_chance * blind_acc_mult);
        double p_hit_and_crit = eff_hit_now * p_crit;
        double p_no_crit_swing = pow_small_int(1.0 - p_hit_and_crit, n_player_hits);
        double p_any_crit_swing = 1.0 - p_no_crit_swing;
        recent_no_crit.push_back({t_now, p_no_crit_swing});
        if (in->hr_active) {
            double hr_dt = std::max(0.0, t_now - hr_last_t);
            if (hr_dt > 0.0) {
                hr_charges = std::min(hr_max_uses, hr_charges + hr_dt / in->hr_cd_s);
                hr_last_t = t_now;
            }
            double hr_trig = std::min(hr_charges, dnp * p_hit_and_crit);
            hr_charges -= hr_trig;
            if (in_ss) out->ss_hr_triggers += hr_trig;
        }

        int n_shades_act = 0;
        if (is_final_strike && !in->use_hollow_form) {
            spawn_shade(in->shade_dur, t_now, in->sa_volatile_hit);
            for (auto& se : active_shades) {
                if (se.v <= t_now + 1e-9) {
                    ++n_shades_act;
                    se.v = t_now + shade_dash_dt;
                }
            }
        }
        int n_shade_hits = 0;
        double shades_tot = 0.0, s_c = 0.0, s_l = 0.0, s_ch = 0.0, s_f_pre = 0.0;
        if (n_shades_act > 0) {
            double s1t, s1c, s1f, s1l, s1p, s1pc, s1ch, s1fp;
            eval_sa_blaz(true, false, false, extra_more_eff * amb_dark_ratio, s1t, s1c, s1f, s1l, s1p, s1pc, s1ch, s1fp);
            (void)s1f; (void)s1p; (void)s1pc;
            n_shade_hits = 2 * n_shades_act;
            double dns = static_cast<double>(n_shade_hits);
            shades_tot = dns * s1t;
            s_c = dns * s1c;
            s_l = dns * s1l;
            s_ch = dns * s1ch;
            s_f_pre = dns * s1fp;
        }

        if (n_player_hits > 0 && p_tot > 0.0) {
            int32_t _prev_frz = ail.freeze_count;
            double _prev_flam = 0.0;
            if (in->meta_mode_id == 1 || ignite_dot_on) {
                ail.prune(t_now);
                _prev_flam = ail.flam_sum;
            }
            double p_ch_pre = (ignite_dot_on && in->toc_f > 0.0) ? (p_ch / std::max(1e-9, taken_m * in->rm_ch_boss_dot)) : p_ch;
            ail.on_hit_group_pos(t_now, n_player_hits, p_tot, p_c + in->toc_c * p_ch, p_f_pre + in->toc_f * p_ch_pre, p_l + in->toc_l * p_ch, 0.0,
                                 player_flags, unb_on, in_ss, p_crit, -1.0, false, -2);
            if (in->sa_tul_stillness && !unb_on && p_ch > 0.0) {
                ail.on_hit_group_pos(t_now, n_player_hits, p_ch, p_ch, 0.0, 0.0, 0.0, tul_flags, false, in_ss, 0.0, -1.0, false, -2);
            }
            if (in->sa_breachlords_rift && ail.freeze_count > _prev_frz) {
                on_rift_proc(t_now, in_ss);
            }
            if (ignite_dot_on && sa_can_ail && eff_hit_now > 1e-9) {
                double p1_ch_pre = (in->toc_f > 0.0) ? (p1_ch / std::max(1e-9, taken_m * in->rm_ch_boss_dot)) : 0.0;
                double p1_contrib_landed = (p1_f_pre + in->toc_f * p1_ch_pre) / eff_hit_now;
                if (p1_contrib_landed > 0.0) {
                    push_ignite_dot(t_now, n_player_hits, p1_contrib_landed, eff_hit_now, _prev_flam);
                }
            }
            if (in->meta_mode_id != 0) {
                bool _did_frz = (ail.freeze_count > _prev_frz) && ail.frozen_by_player;
                double _cr_rat = is_amb ? in->meta_coc_crit_ratio_amb : in->meta_coc_crit_ratio_norm;
                add_boss_meta_energy(
                    n_player_hits, p_tot, p_l + in->toc_l * p_ch, p_f_pre + in->toc_f * p_ch_pre,
                    eff_hit_now * p_crit, _cr_rat,
                    in->meta_sa_can_ail != 0, in->meta_sa_can_ail != 0,
                    _did_frz, unb_on, _prev_flam
                );
            }
        }
        if (n_shade_hits > 0 && shades_tot > 0.0) {
            int32_t _prev_frz_sh = ail.freeze_count;
            double _prev_flam_sh = 0.0;
            if (ignite_dot_on) {
                ail.prune(t_now);
                _prev_flam_sh = ail.flam_sum;
            }
            double s_ch_pre = (ignite_dot_on && in->toc_f > 0.0) ? (s_ch / std::max(1e-9, taken_m * in->rm_ch_boss_dot)) : s_ch;
            ail.on_hit_group_pos(t_now, n_shade_hits, shades_tot, s_c + in->toc_c * s_ch, s_f_pre + in->toc_f * s_ch_pre, s_l + in->toc_l * s_ch, 0.0,
                                 shade_flags, unb_on, in_ss, 0.0, -1.0, false, -2);
            if (in->sa_tul_stillness && !unb_on && s_ch > 0.0) {
                ail.on_hit_group_pos(t_now, n_shade_hits, s_ch, s_ch, 0.0, 0.0, 0.0, tul_shade_flags, false, in_ss, 0.0, -1.0, false, -2);
            }
            if (in->sa_breachlords_rift && ail.freeze_count > _prev_frz_sh) {
                on_rift_proc(t_now, in_ss);
            }
            if (ignite_dot_on && sa_can_ail && eff_hit_now > 1e-9) {
                double s1_ch_pre = (in->toc_f > 0.0) ? (s_ch_pre / static_cast<double>(n_shade_hits)) : 0.0;
                double s1_contrib_landed = ((s_f_pre / static_cast<double>(n_shade_hits)) + in->toc_f * s1_ch_pre) / eff_hit_now;
                if (s1_contrib_landed > 0.0) {
                    push_ignite_dot(t_now, n_shade_hits, s1_contrib_landed, eff_hit_now, _prev_flam_sh);
                }
            }
        }

        if (in->mr_active && in->mr_gain_per_spawn > 0.0 && p_any_crit_swing > 1e-9) {
            double p_ele_ail_boss = ail.p_ele_ailment(t_now);
            if (p_ele_ail_boss > 1e-9) {
                if (!boss_mr_cd_events.empty()) {
                    double cutoff = t_now + 1e-9;
                    size_t w = 0;
                    for (size_t r = 0; r < boss_mr_cd_events.size(); ++r) {
                        if (boss_mr_cd_events[r].t > cutoff) {
                            if (w != r) boss_mr_cd_events[w] = boss_mr_cd_events[r];
                            ++w;
                        }
                    }
                    boss_mr_cd_events.resize(w);
                }
                double p_busy_mr = float_sum(
                    boss_mr_cd_events.begin(), boss_mr_cd_events.end(), [](const TimeVal& x) { return x.v; }, comp_sum
                );
                double p_ready_mr = std::max(0.0, 1.0 - p_busy_mr);
                double p_mr_trig = p_ready_mr * std::clamp(p_ele_ail_boss * p_any_crit_swing, 0.0, 1.0);
                if (p_mr_trig > 0.0) {
                    boss_mr_cd_events.push_back({t_now + in->mr_crit_cd_s, p_mr_trig});
                    double mr_raw_gain = in->mr_gain_per_spawn * p_mr_trig;
                    double mr_eff_gain = gain_boss_mana_remnant(t_now, mr_raw_gain);
                    if (in_ss) {
                        ss_remnant_raw[in_ecl ? 1 : 0] += mr_raw_gain;
                        ss_remnant_eff[in_ecl ? 1 : 0] += mr_eff_gain;
                    }
                }
            }
        }

        double leech_base_1 = in->sa_oisins_oath ? (p1_f + p1_c + p1_l) : p1_phys;
        double leech_elig_1 = leech_base_1 + (in->chayula_sap_of_nightmares ? p1_ch : 0.0);
        if (has_mana_leech && leech_elig_1 > 0.0 && eff_hit_now > 1e-9) {
            double landed_tot_1 = p1_tot / eff_hit_now;
            double landed_elig_1 = leech_elig_1 / eff_hit_now;
            double eff_lp = in->leech_frac * eff_hit_now;
            for (int hi = 0; hi < n_player_hits; ++hi) {
                double ig = ml.on_hit(t_now, landed_tot_1, landed_elig_1, eff_lp);
                if (in_ss) ss_leech[in_ecl ? 1 : 0] += ig;
            }
        }

        double ee_step_dmg = 0.0;
        if (in->use_ee && p_any_crit_swing > 0.0) {
            ledger_advance(t_now);
            if (in->ee_cost <= 0.0 || (ml.cur + boss_mana_overflow) >= in->ee_cost - 1e-9) {
                if (!ee_cd_events.empty()) {
                    double cutoff = t_now + 1e-9;
                    size_t w = 0;
                    for (size_t r = 0; r < ee_cd_events.size(); ++r) {
                        if (ee_cd_events[r].t > cutoff) {
                            if (w != r) ee_cd_events[w] = ee_cd_events[r];
                            ++w;
                        }
                    }
                    ee_cd_events.resize(w);
                }
                double p_busy = float_sum(ee_cd_events.begin(), ee_cd_events.end(), [](const TimeVal& x) { return x.v; }, comp_sum);
                double p_ready = std::max(0.0, 1.0 - p_busy);
                double p_ee_trig = p_ready * std::clamp(p_any_crit_swing, 0.0, 1.0);
                if (p_ee_trig > 0.0) ee_cd_events.push_back({t_now + in->ee_cd_s, p_ee_trig});
                if (p_ee_trig > 0.0) {
                    bool ee_paid = true;
                    if (in->ee_cost > 0.0) {
                        ee_paid = ledger_spend(t_now, p_ee_trig * in->ee_cost);
                        if (ee_paid) {
                            rec_spend(6, p_ee_trig * in->ee_cost);
                            if (in_ss) {
                                if (in_ecl) out->ss_mana_spend_ecl += p_ee_trig * in->ee_cost;
                                else out->ss_mana_spend_norm += p_ee_trig * in->ee_cost;
                            }
                        }
                    }
                    if (ee_paid) {
                        ++out->paid_casts[6];
                        double ee_emp_prob = std::clamp(whisp_emp_charges, 0.0, 1.0);
                        if (ee_emp_prob > 1e-9 && p_ee_trig > 1e-9) {
                            double ee_emp_consume = std::min(whisp_emp_charges, p_ee_trig * ee_emp_prob);
                            whisp_emp_charges = std::max(0.0, whisp_emp_charges - ee_emp_consume);
                            if (in_ss) {
                                out->ss_whisp_emp_attacks += ee_emp_consume;
                                out->ss_whisp_emp_ee_triggers += ee_emp_consume;
                            }
                        }
                        auto eval_ee_emp_blaz = [&](
                            bool wh_emp_arg,
                            double& o_t, double& o_c, double& o_f, double& o_l, double& o_pc, double& o_fp
                        ) {
                            if (p_blaz_now <= 1e-9) {
                                compute_ee_hit(unb_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_emp_arg, light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, false, o_t, o_c, o_f, o_l, o_pc, o_fp);
                            } else if (p_blaz_now >= 1.0 - 1e-9) {
                                compute_ee_hit(unb_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_emp_arg, light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, true, o_t, o_c, o_f, o_l, o_pc, o_fp);
                            } else {
                                double b0t, b0c, b0f, b0l, b0pc, b0fp;
                                double b1t, b1c, b1f, b1l, b1pc, b1fp;
                                compute_ee_hit(unb_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_emp_arg, light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, false, b0t, b0c, b0f, b0l, b0pc, b0fp);
                                compute_ee_hit(unb_on, cond_inc_add, cond_ele_add, taken_m, cold_t_add, wh_emp_arg, light_t_add, fire_t_add, fb_phys_add, cur_ab_frac, true, b1t, b1c, b1f, b1l, b1pc, b1fp);
                                double wb0 = 1.0 - p_blaz_now;
                                o_t = wb0 * b0t + p_blaz_now * b1t;
                                o_c = wb0 * b0c + p_blaz_now * b1c;
                                o_f = wb0 * b0f + p_blaz_now * b1f;
                                o_l = wb0 * b0l + p_blaz_now * b1l;
                                o_pc = wb0 * b0pc + p_blaz_now * b1pc;
                                o_fp = wb0 * b0fp + p_blaz_now * b1fp;
                            }
                        };
                        double ee_tot, ee_c, ee_f, ee_l, ee_pc, ee_f_pre;
                        if (ee_emp_prob >= 1.0 - 1e-9) {
                            eval_ee_emp_blaz(true, ee_tot, ee_c, ee_f, ee_l, ee_pc, ee_f_pre);
                        } else if (ee_emp_prob <= 1e-9) {
                            eval_ee_emp_blaz(false, ee_tot, ee_c, ee_f, ee_l, ee_pc, ee_f_pre);
                        } else {
                            double e0t, e0c, e0f, e0l, e0pc, e0fp;
                            double e1t, e1c, e1f, e1l, e1pc, e1fp;
                            eval_ee_emp_blaz(false, e0t, e0c, e0f, e0l, e0pc, e0fp);
                            eval_ee_emp_blaz(true, e1t, e1c, e1f, e1l, e1pc, e1fp);
                            double ew0 = 1.0 - ee_emp_prob;
                            ee_tot = ew0 * e0t + ee_emp_prob * e1t;
                            ee_c = ew0 * e0c + ee_emp_prob * e1c;
                            ee_f = ew0 * e0f + ee_emp_prob * e1f;
                            ee_l = ew0 * e0l + ee_emp_prob * e1l;
                            ee_pc = ew0 * e0pc + ee_emp_prob * e1pc;
                            ee_f_pre = ew0 * e0fp + ee_emp_prob * e1fp;
                        }
                        (void)ee_f;
                        double ee_more_eff = extra_more_now * blind_acc_mult;
                        ee_step_dmg = p_ee_trig * ee_tot * ee_more_eff;
                        if (in->ee_life_cost > 0.0 && in_ss) out->ss_ee_life_spend += p_ee_trig * in->ee_life_cost;
                        if (!in->ee_no_ailments) {
                            double ec_d = p_ee_trig * ee_c * ee_more_eff;
                            double ef_d = p_ee_trig * ee_f_pre * ee_more_eff;
                            double el_d = p_ee_trig * ee_l * ee_more_eff;
                            double etot_d = std::max(0.0, ec_d) + std::max(0.0, ef_d) + std::max(0.0, el_d);
                            int32_t _prev_frz_ee = ail.freeze_count;
                            double _prev_flam_ee = 0.0;
                            if (in->meta_mode_id == 1) {
                                ail.prune(t_now);
                                _prev_flam_ee = ail.flam_sum;
                            }
                            ail.on_hit_group_pos(t_now, 1, etot_d, ec_d, ef_d, el_d, 0.0, ee_flags, unb_on, in_ss, p_ee_trig * ee_pc, -1.0, false, -2);
                            if (in->meta_mode_id == 1) {
                                bool _did_frz_ee = (ail.freeze_count > _prev_frz_ee) && ail.frozen_by_player;
                                add_boss_meta_energy(1, etot_d, el_d, ef_d, 0.0, 1.0, true, true, _did_frz_ee, unb_on, _prev_flam_ee);
                            }
                        }
                    } else {
                        ++out->failed_casts[6];
                    }
                }
            } else {
                ++out->failed_casts[6];
                ++ml.oom_events;
                if (ml.cur < ml.min_pool) ml.min_pool = ml.cur;
            }
        }

        double meta_step_dmg = 0.0;
        if (in->meta_mode_id != 0 && meta_energy >= 240.0 - 1e-9 && in->meta_comet_boss_hit > 0.0) {
            ledger_advance(t_now);
            if (in->meta_comet_single_cost <= 0.0 || (ml.cur + boss_mana_overflow) >= in->meta_comet_single_cost - 1e-9) {
                bool mc_paid = true;
                if (in->meta_comet_single_cost > 0.0) {
                    mc_paid = ledger_spend(t_now, in->meta_comet_single_cost);
                    if (mc_paid) {
                        out->spend_meta_comet += in->meta_comet_single_cost;
                        if (in_ss) {
                            if (in_ecl) out->ss_mana_spend_ecl += in->meta_comet_single_cost;
                            else out->ss_mana_spend_norm += in->meta_comet_single_cost;
                        }
                    }
                }
                if (mc_paid) {
                    meta_energy = 0.0;
                    ++out->paid_meta_comet;
                    meta_step_dmg = in->meta_comet_boss_hit * extra_more_now;
                    if (in_ss) {
                        ++out->ss_meta_comet_triggers;
                        out->ss_dmg_meta_comet += meta_step_dmg;
                    }
                } else {
                    ++out->failed_meta_comet;
                    meta_energy = 240.0;
                }
            } else {
                ++out->failed_meta_comet;
                ++ml.oom_events;
                if (ml.cur < ml.min_pool) ml.min_pool = ml.cur;
                meta_energy = 240.0;
            }
        }

        double step_dmg = p_tot + shades_tot + ee_step_dmg + meta_step_dmg;
        if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) {
            boss_decay_cur += static_cast<double>(n_player_hits + n_shade_hits) * in->hoc_decay_per_hit;
        }
        if (impale_n > 0) {
            int32_t _sp_dummy = 0;
            double imp_d_sa = pop_impales(n_player_hits, taken_m, extra_more_now, _sp_dummy);
            p_tot += imp_d_sa;
            step_dmg += imp_d_sa;
        }
        if (in->sa_impales_per_hit > 0) {
            push_impales(t_now, n_player_hits * in->sa_impales_per_hit, in->sa_impale_stored_1, 0, in_ss);
        }
        if (in->use_blade_vortex) {
            double bv_d_sa = tick_bv(dt_step, in_ss, taken_m, extra_more_now);
            p_tot += bv_d_sa;
            step_dmg += bv_d_sa;
            if (in_ss) out->ss_dmg_bv += bv_d_sa;
        }
        out->cum_dmg_from_0 += step_dmg;
        if (out->ttk_5m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_arbiter) {
            out->ttk_5m = round2_py(t_now + dt_step);
        }
        if (out->ttk_22m < 0.0 && out->cum_dmg_from_0 >= in->scenario_hp_uber) {
            out->ttk_22m = round2_py(t_now + dt_step);
            if (in->ttk_22m_only) break;
        }
        if (!in->empty_start && in_ecl && ecl_cycle_count == 1) {
            out->opener_ecl_dmg += step_dmg;
            out->opener_ecl_t += dt_step;
        }

        double t_next = t_now + dt_step;
        advance_shades(dt_step, in_ecl);
        advance_dark_and_glory(dt_step);
        advance_boss_dot_and_fb(t_now, dt_step, in_ss);
        if (in->ttk_22m_only && out->ttk_22m >= 0.0) break;
        if (in_ss) {
            out->ss_dmg_tot += step_dmg;
            out->ss_dmg_player += p_tot;
            out->ss_dmg_shades += shades_tot;
            out->ss_dmg_ee += ee_step_dmg;
            ++out->ss_player_swings;
            if (is_final_strike) ++out->ss_final_strikes;
            out->ss_shade_dash_echoes += n_shades_act;
            out->ss_shade_hits += n_shade_hits;
            out->ss_active_shades_w += static_cast<double>(active_shades.size()) * dt_step;
            if (in_ecl) {
                out->ss_dmg_ecl += step_dmg;
                out->ss_dmg_player_ecl += p_tot;
                out->ss_dmg_shades_ecl += shades_tot;
                out->ss_time_ecl += dt_step;
                if (not_low_mana) out->ss_chakra_ecl_time += dt_step;
            } else {
                out->ss_dmg_norm += step_dmg;
                out->ss_dmg_player_norm += p_tot;
                out->ss_dmg_shades_norm += shades_tot;
                out->ss_time_norm += dt_step;
                if (not_low_mana) out->ss_chakra_norm_time += dt_step;
            }
            if (unb_on) out->ss_time_unb += dt_step;
            if (not_low_mana) out->ss_chakra_time += dt_step;
            if (p_blaz_now > 0.0) out->ss_blazing_time += dt_step * p_blaz_now;
            if (in->mreg_shock_extra != 0.0) {
                double p_ch, p_sh_rec, p_ig;
                ail.echoing_probs(t_now, p_ch, p_sh_rec, p_ig);
                out->ss_shock_rec_time += dt_step * p_sh_rec;
            }
            out->ss_aps_sum += cur_aps * dt_step;
            out->ss_aps_w += dt_step;
            if (!skip_uptimes) ail.add_uptimes(t_now, t_next, skip_diag, out->up_acc);
        }
        if (has_mana_leech && in_ss) finish_leech_step(t_next, in_ecl);
        t_now = t_next;
    }

    ledger_advance(sim_dur);
    out->ss_leech_0 = ss_leech[0];
    out->ss_leech_1 = ss_leech[1];
    out->ss_remnant_raw_0 = ss_remnant_raw[0];
    out->ss_remnant_raw_1 = ss_remnant_raw[1];
    out->ss_remnant_eff_0 = ss_remnant_eff[0];
    out->ss_remnant_eff_1 = ss_remnant_eff[1];
    out->ecl_cycle_count = ecl_cycle_count;
    out->ail_ss_freezes = ail.ss_freezes;
    out->ml_pool_max = ml.pool_max;
    out->ml_cur = ml.cur;
    out->ml_start_pool = ml.start_pool;
    out->ml_min_pool = ml.min_pool;
    out->ml_oom_events = ml.oom_events;
    out->ml_total_spent = ml.total_spent;
    out->ml_total_drain_deficit = ml.total_drain_deficit;
    out->ml_total_regen_effective = ml.total_regen_effective;
    out->ml_total_leech_effective = ml.total_leech_effective;
    out->ml_total_instant_leech = ml.total_instant_leech;
    out->ml_total_recoup_effective = ml.total_recoup_effective;
    out->ml_total_on_hit_effective = ml.total_on_hit_effective;
    out->ml_total_flask_effective = ml.total_flask_effective;
}

// ---------------------------------------------------------------------------
// Shared helpers for campaign timelines and pack clear simulators.
// ---------------------------------------------------------------------------

}  // extern "C"

namespace {

inline int64_t round_int_py(double v) noexcept {
    // Round half to even matching Python builtin round(x).
    double f = std::floor(v);
    double diff = v - f;
    if (diff < 0.5) return static_cast<int64_t>(f);
    if (diff > 0.5) return static_cast<int64_t>(f + 1.0);
    int64_t fi = static_cast<int64_t>(f);
    return (fi & 1LL) ? (fi + 1LL) : fi;
}

inline double freeze_buildup_frac_cpp(double cold_dmg, double poise_thresh, double buildup_mult, double freeze_dmg_scale) noexcept {
    double eff = std::floor(poise_thresh * 1.0);
    if (eff <= 0.0) return 0.0;
    return freeze_dmg_scale * cold_dmg * buildup_mult / eff;
}

inline double chill_mag_cpp(double cold_dmg, double ele_thresh, double effect_mult, double chill_eff_frac, double chill_min_mag) noexcept {
    if (ele_thresh <= 0.0 || cold_dmg <= 0.0) return 0.0;
    double mag = chill_eff_frac * (cold_dmg / ele_thresh) * effect_mult;
    if (mag < chill_min_mag) return 0.0;
    return std::min(0.50, mag);
}

inline double shock_chance_cpp(double light_dmg, double ele_thresh, double chance_mult, double shock_chance_mult_c) noexcept {
    if (ele_thresh <= 0.0 || light_dmg <= 0.0) return 0.0;
    return std::min(1.0, shock_chance_mult_c * (light_dmg / ele_thresh) * chance_mult);
}

inline bool can_reset_shroud_cpp(int shroud_uses, bool in_stealth, int reset_mode, bool is_ambush_swing) noexcept {
    if (shroud_uses != 0 || in_stealth || reset_mode == 2) return false;
    return !(reset_mode == 1 && is_ambush_swing);
}

double ignite_dmg_interval_cpp(const std::vector<TimeVal>& ignites, double start, double end, bool comp_sum) {
    if (end <= start || ignites.empty()) return 0.0;
    struct Span { double a, b, base; };
    std::vector<Span> spans;
    spans.reserve(ignites.size());
    std::vector<double> times;
    times.reserve(ignites.size() * 2);
    for (const auto& ig : ignites) {
        if (ig.t < end && ig.t + 5.0 > start) {
            double a = std::max(start, ig.t);
            double b = std::min(end, ig.t + 5.0);
            spans.push_back({a, b, ig.v});
            times.push_back(a);
            times.push_back(b);
        }
    }
    if (spans.empty()) return 0.0;
    std::sort(times.begin(), times.end());
    times.erase(std::unique(times.begin(), times.end()), times.end());
    std::vector<double> segs;
    segs.reserve(times.size() > 0 ? times.size() - 1 : 0);
    for (size_t i = 0; i + 1 < times.size(); ++i) {
        double left = times[i], right = times[i + 1];
        double mx = 0.0;
        for (const auto& sp : spans) {
            if (sp.a <= left && left < sp.b && sp.base > mx) mx = sp.base;
        }
        segs.push_back((right - left) * mx);
    }
    return 0.20 * float_sum(segs.begin(), segs.end(), [](double x) { return x; }, comp_sum);
}

double advance_mana_leech_cpp(
    std::vector<TimeVal>& active, double start, double end, double missing,
    double regen, double flask_end, double flask_rate
) {
    double gain = 0.0;
    double now = start;
    while (!active.empty() && now < end) {
        if (missing <= 1e-9) {
            active.clear();
            break;
        }
        size_t w = 0;
        for (size_t r = 0; r < active.size(); ++r) {
            if (active[r].t > now) { if (w != r) active[w] = active[r]; ++w; }
        }
        active.resize(w);
        if (active.empty()) break;
        size_t best_i = 0;
        for (size_t i = 1; i < active.size(); ++i) {
            if (active[i].v > active[best_i].v) best_i = i;
        }
        double expiry = active[best_i].t;
        double rate = active[best_i].v;
        double fl_lim = (flask_end > now) ? flask_end : end;
        double until = std::min(expiry, std::min(end, fl_lim));
        double total = rate + regen + ((flask_end > now) ? flask_rate : 0.0);
        double duration = std::min(until - now, missing / total);
        gain += duration * rate;
        missing -= duration * total;
        now = until;
    }
    if (!active.empty()) {
        if (missing <= 1e-9) {
            active.clear();
        } else {
            size_t w = 0;
            for (size_t r = 0; r < active.size(); ++r) {
                if (active[r].t > end) { if (w != r) active[w] = active[r]; ++w; }
            }
            active.resize(w);
        }
    }
    return gain;
}

inline void camp_leech_push(
    std::vector<TimeVal>& instances, double now, double total, double physical, double chance,
    double leech_frac, double leech_amt_m, double leech_hit_cap, double leech_res_mod
) {
    if (leech_frac > 0.0 && physical > 0.0 && chance > 0.0) {
        double th = total / chance;
        double eh = physical / chance;
        if (th > 0.0 && eh > 0.0) {
            double share = std::min(1.0, eh / th);
            double leechable = std::min(leech_hit_cap, th) * share;
            double amount = leechable * leech_frac * std::max(leech_amt_m, 0.0) * leech_res_mod;
            if (amount > 0.0) instances.push_back({now + 1.0, amount * chance});
        }
    }
}

struct CampHitSlot {
    int32_t valid;
    int32_t has_dt[5];  // phys, fire, cold, light, chaos
    double d_nc_pre_dark[5];
    double rm_nc[5];
    double rm_cr[5];
    double hit_ch;
    double nc_w;
    double cr_w;
    double cr_m;
    double ce_dmg_mult;
    double chaos_mit;
    double target_ar;
};

static inline void dash_capsule_end_cpp(
    double x0, double y0, double tx, double ty, double ext_m, double max_len_m, double& bx, double& by
) {
    double dx = tx - x0;
    double dy = ty - y0;
    double d = hypot_py(dx, dy);
    if (d > 1e-9) {
        double dash_len = std::min(max_len_m, d + ext_m);
        double inv_d = dash_len / d;
        bx = x0 + dx * inv_d;
        by = y0 + dy * inv_d;
    } else {
        bx = x0;
        by = y0 + std::min(max_len_m, ext_m);
    }
}

static inline double point_to_segment_dist_cpp(
    double px, double py, double ax, double ay, double bx, double by
) {
    double vx = bx - ax;
    double vy = by - ay;
    double len2 = vx * vx + vy * vy;
    if (len2 <= 1e-12) return hypot_py(px - ax, py - ay);
    double t = ((px - ax) * vx + (py - ay) * vy) / len2;
    if (t < 0.0) t = 0.0;
    else if (t > 1.0) t = 1.0;
    return hypot_py(px - (ax + t * vx), py - (ay + t * vy));
}

struct CampEnemy {
    int32_t rarity;  // 0=white, 1=magic, 2=rare
    double max_hp;
    double hp;
    double ail_th;
    double poise_th;
    double x;
    double y;
    bool engulfed;
    bool grasp_exploded;
    double cum_cold;
    double freeze_buildup;
    bool frozen;
    double freeze_until_t;
    bool chilled;
    double chill_until_t;
    int32_t killed_by;  // 0=none, 1=primary, 2=shade, 3=grasp, 4=herald, 5=ee, 6=ignite, 7=extra
    double shock_prob;
    double shock_crit_prob;
    std::vector<TimeVal> shock_events;
    std::vector<TimeVal> shock_crit_events;
    double bleed_prob;
    double blood_loss;
    bool herald_processed;
    bool chayula_herald_processed;
    bool trampletoe_processed;
    bool frozen_spite_processed;
    bool herald_damaged;
    bool grasp_damaged;
    double decay;
    double overkill;
    int32_t impales;
    std::vector<TimeVal> ignites;
    double armour_broken_frac;
    double armour_break_until_t;
    bool fully_broken_cl;
    double fully_broken_until_t;
};

struct EnemyTemplate {
    int32_t rarity;
    double hp_m;
    double ail_m;
    double px;
    double py;
};

inline void eval_camp_hit_slot(
    const CampHitSlot& sl, int dark_stacks, bool is_ambush, int max_dark, double gb_dark_pot,
    double& tot, double& p_land, double& c_land, double& l_land
) noexcept {
    int eff_dark = is_ambush ? std::min(max_dark, std::max(0, dark_stacks)) : 0;
    double dark_m = is_ambush ? (1.0 + 0.02 * static_cast<double>(eff_dark) * gb_dark_pot) : 1.0;
    tot = p_land = c_land = l_land = 0.0;
    if (sl.has_dt[0]) {
        double d_nc = sl.d_nc_pre_dark[0] * dark_m;
        double d_cr = d_nc * sl.cr_m;
        double rm_nc = 1.0 - enemy_armour_red_cpp(sl.target_ar, std::max(1.0, d_nc));
        double rm_cr = 1.0 - enemy_armour_red_cpp(sl.target_ar, std::max(1.0, d_cr));
        double dmg = sl.hit_ch * (sl.nc_w * d_nc * rm_nc + sl.cr_w * d_cr * rm_cr);
        p_land += dmg;
        tot += dmg;
    }
    for (int k = 1; k <= 3; ++k) {
        if (!sl.has_dt[k]) continue;
        double d_nc = sl.d_nc_pre_dark[k] * dark_m;
        double d_cr = d_nc * sl.cr_m;
        double dmg = sl.hit_ch * (sl.nc_w * d_nc * sl.rm_nc[k] + sl.cr_w * d_cr * sl.rm_cr[k]);
        if (k == 2) c_land += dmg;
        else if (k == 3) l_land += dmg;
        tot += dmg;
    }
    if (sl.has_dt[4]) {
        double d_nc = sl.d_nc_pre_dark[4] * dark_m;
        tot += sl.hit_ch * d_nc * sl.ce_dmg_mult * sl.chaos_mit;
    }
}

}  // namespace

extern "C" {

// --- 1. Campaign boss timeline (`_run_camp_boss_timeline`) ---
struct CampBossInput {
    AilmentConsts ac;
    double leech_hit_cap;
    double leech_res_mod;

    double ail_thresh;
    double poise_thresh;
    double boss_poise_mult;
    double camp_frz_mult;
    int32_t use_unbound;
    int32_t has_ib2;
    int32_t has_ele_focus;

    double mana;
    double mreg_full_s;
    double mreg_low_s;
    double flask_dur_s;
    double flask_mps;
    int32_t flask_cap;  // < 0 means None
    double leech_frac;
    double leech_amt_m;

    double window_s;
    double burst_T;
    double boss_T_bench;
    int32_t prebuilt_opener;

    int32_t max_dark;
    int32_t shades_lim;
    double shade_dur_sa_s;
    double shade_dur_shroud_s;
    int32_t shroud_max_uses;
    double shroud_cd_s;
    double shroud_cost;
    double shroud_dt_boss;

    int32_t has_eclipse;
    double ecl_cost;
    double t_ecl_cast_s;
    double ecl_drain_base_s;

    int32_t has_whispers;
    double whisp_cost;
    double whisp_emp_per_cast;
    double t_whisp_cast_s;
    double whisp_cd_s;

    double unb_dur_s;
    double unb_cd_s;

    int32_t has_cresc_any;
    int32_t has_cresc2;
    int32_t has_lunaris;
    double sa_cost;
    double dt_boss_final;
    double dt_boss_nonfinal;
    double shade_dash_dt_boss;
    double hit_ch_boss;
    double ce_boss_eff_crit;

    int32_t use_ee;
    double ee_cost;
    double ee_cd_s;
    double ee_dmg[2];      // [unb_on]
    double shade_dmg[4];   // [(unb_on << 1) | ib_on]
    const CampHitSlot* p_slots;  // 16: (is_amb << 3) | (unb << 2) | (whisp << 1) | ib
    int32_t has_ek;
    double ek_cost;
    double ek_dt_boss;
    int32_t ek_impales_per_cast;
    double ek_spec_impale_extract_dmg;
    int32_t sa_ext_per_hit;
    int32_t shade_ext_per_hit;
    int32_t je_max_shards;
    double je_sa_dmg_per_shard;
    double je_sh_dmg_per_shard;
    int32_t has_gb;
    double gb_dark_pot;
    double ambush_cb_frac;
    int32_t debuff_idx;  // -1=none, 7=elemental_weakness, 8=despair, 9=freezing_mark, 10=snipers_mark
    double debuff_cast_cost;
    double debuff_cast_dt;
    double debuff_recast_s;
    double fm_frz_more;
    int32_t ho_chayula_active;
    double hoc_decay_per_hit;
    double camp_hoc_dmg_per_decay_boss;
    double wrath_dt_s;
    double eff_leech_chaos_frac;
    int32_t has_bv;
    double bv_cost_s_c;
    double bv_blades_per_s;
    double bv_max_hits_boss;
    double bv_hit_boss_c;
    int32_t extra_impale_extract;
    int32_t bv_impales_per_blade;
    int32_t has_ew_window;
    double ew_apply_delay_s;
    double ew_dur_s;
    const CampHitSlot* p_slots_ew;
    double shade_dmg_ew[4];
    double ee_dmg_ew[2];
    double je_sa_dmg_per_shard_ew;
    double je_sh_dmg_per_shard_ew;
    double bv_hit_boss_c_ew;
    const CampHitSlot* s_slots;     // 8: (is_amb << 2) | (unb << 1) | ib
    const CampHitSlot* s_slots_ew;  // 8: (is_amb << 2) | (unb << 1) | ib
};

struct CampBossOutput {
    double boss_dps;
    double boss_dps_25s;
    double boss_dps_120s;
    double min_mana_pct;
    int32_t oom;
    int32_t oom_60s;
    int32_t paid[13];   // eclipse, unbound_avatar, whispers, shroud, shadow_assault, elemental_expression, ethereal_knives, elemental_weakness, despair, freezing_mark, snipers_mark, dreamers_wrath, blade_vortex
    int32_t failed[13];
    double spend_tot;
    double rec_tot;
    double leech_tot;
    int32_t flask_uses;
};

void inv_run_camp_boss_timeline(const CampBossInput* in, CampBossOutput* out) {
    if (!in || !out) return;
    std::memset(out, 0, sizeof(*out));
    if (!in->p_slots) return;

    AilmentTrackerCpp ail;
    ail.ailment_threshold = in->ail_thresh;
    ail.poise_threshold = in->poise_thresh;
    ail.boss_poise_mult = in->boss_poise_mult;
    ail.freeze_buildup_mult = in->camp_frz_mult;
    ail.use_unbound = in->use_unbound != 0;
    ail.has_ice_bite2 = in->has_ib2 != 0;
    ail.ice_bite_source_skill = 0;
    ail.track_echoing = false;
    ail.track_crit_8s = false;
    ail.c = in->ac;

    bool can_ail = !in->has_ele_focus;
    HitSourceFlagsCpp sa_flags = {can_ail, can_ail, can_ail, can_ail, true, true, true, true, false, 0};

    double boss_T = in->window_s;
    double t_b = 0.0;
    double m_cur = in->mana;
    double min_m = m_cur;
    int32_t b_oom = 0;
    int32_t b_oom_60s = -1;
    double b_dmg = 0.0;
    double b_dmg_25s = -1.0;
    double b_dmg_60s = -1.0;
    double b_spend = 0.0, b_leech = 0.0, b_rec = 0.0;
    int32_t fl_uses = 0;
    double fl_end = -1.0;
    std::vector<TimeVal> l_insts;
    int32_t shroud_uses = in->shroud_max_uses;
    double shroud_rech_t = 0.0;
    double whisp_ready = 0.0, unb_ready = 0.0, unb_end = -1.0, ee_ready = 0.0;
    std::vector<TimeVal> active_shades;
    bool in_ecl = false;
    double ecl_act_t = 0.0;
    double dark_b = in->prebuilt_opener ? static_cast<double>(in->max_dark) : 0.0;
    double glory_b = in->prebuilt_opener ? 100.0 : 0.0;
    bool shroud_amb_pending = false;
    bool ek_done_this_stealth = false;
    int32_t boss_spec_impales = 0;
    int32_t je_shards = 0;
    double je_expire_t = -1.0;
    double debuff_ready_t = 0.0;
    double ew_active_end = -1.0;
    double ew_pend_start = 1e18;
    double ew_pend_end = -1.0;
    auto ew_is_active = [&](double now_t) -> bool {
        if (!in->has_ew_window) return false;
        return (now_t < ew_active_end - 1e-9) || (now_t >= ew_pend_start - 1e-9 && now_t < ew_pend_end - 1e-9);
    };
    double crit_recently_until = -1.0;
    double whisp_emp = 0.0;
    double boss_decay_cur = 0.0;
    double wrath_ready_t = 2.8;
    double bv_ready_t = 0.0;
    std::vector<TimeVal> bv_blades_active;  // {rem_hits, next_tick_t}
    int32_t boss_impales_cur = 0;

    auto extract_spec_impales = [&](double now_t, int32_t n_extract_slots) {
        if (n_extract_slots <= 0) return;
        if (boss_spec_impales > 0) {
            int32_t n_ext = std::min(boss_spec_impales, n_extract_slots);
            boss_spec_impales -= n_ext;
            b_dmg += static_cast<double>(n_ext) * in->ek_spec_impale_extract_dmg;
            if (in->je_max_shards > 0) {
                int32_t cur_sh = (now_t <= je_expire_t + 1e-9) ? je_shards : 0;
                je_shards = std::min(in->je_max_shards, cur_sh + n_ext);
                je_expire_t = now_t + 8.0;
            }
        }
        if (boss_impales_cur > 0) {
            boss_impales_cur = std::max(0, boss_impales_cur - n_extract_slots);
        }
    };
    int c_idx = 0;

    auto spawn_sh = [&](double now_t, bool from_sa) {
        active_shades.push_back({from_sa ? in->shade_dur_sa_s : in->shade_dur_shroud_s, now_t});
        if (static_cast<int32_t>(active_shades.size()) > in->shades_lim) {
            std::stable_sort(active_shades.begin(), active_shades.end(), [](const TimeVal& a, const TimeVal& b) {
                return a.t < b.t;
            });
            int drop = static_cast<int>(active_shades.size()) - std::max(0, in->shades_lim);
            active_shades.erase(active_shades.begin(), active_shades.begin() + drop);
        }
    };

    auto adv_time = [&](double dt_s) {
        if (dt_s <= 0.0) return;
        if (m_cur < 0.70 * in->mana && t_b >= fl_end && (in->flask_cap < 0 || fl_uses < in->flask_cap)) {
            fl_end = t_b + in->flask_dur_s;
            ++fl_uses;
        }
        double fl_dt = std::max(0.0, std::min(t_b + dt_s, fl_end) - t_b);
        double reg_r = (m_cur > 0.35 * in->mana) ? in->mreg_full_s : in->mreg_low_s;
        double l_g = l_insts.empty() ? 0.0 : advance_mana_leech_cpp(l_insts, t_b, t_b + dt_s, in->mana - m_cur, reg_r, fl_end, in->flask_mps);
        double r_g = reg_r * dt_s + in->flask_mps * fl_dt + l_g;
        m_cur = std::min(in->mana, m_cur + r_g);
        if (m_cur < min_m) min_m = m_cur;
        b_rec += r_g;
        b_leech += l_g;
        if (shroud_uses < in->shroud_max_uses && !shroud_amb_pending) {
            shroud_rech_t += dt_s;
            while (shroud_uses < in->shroud_max_uses && shroud_rech_t >= in->shroud_cd_s - 1e-9) {
                shroud_rech_t -= in->shroud_cd_s;
                ++shroud_uses;
            }
            if (shroud_uses >= in->shroud_max_uses) shroud_rech_t = 0.0;
        }
        if (!in_ecl && !active_shades.empty()) {
            size_t w = 0;
            for (size_t i = 0; i < active_shades.size(); ++i) {
                double rem = active_shades[i].t - dt_s;
                if (rem > 1e-9) { active_shades[w] = {rem, active_shades[i].v}; ++w; }
            }
            active_shades.resize(w);
        }
        double gb_regen_s = (in->has_gb && t_b <= crit_recently_until + 1e-9) ? 3.0 : 0.0;
        if (gb_regen_s > 0.0 && !in_ecl) {
            double new_db = std::min(static_cast<double>(in->max_dark), dark_b + gb_regen_s * dt_s);
            double act_dg = std::max(0.0, new_db - dark_b);
            dark_b = new_db;
            glory_b = std::min(100.0, glory_b + act_dg);
        }
        if (in_ecl) {
            advance_eclipse_stepped(dark_b, ecl_act_t, in_ecl, dt_s, static_cast<double>(in->max_dark), gb_regen_s * 0.20, 3.0, in->ecl_drain_base_s);
        }
        if (!bv_blades_active.empty() && in->bv_hit_boss_c > 0.0) {
            double end_t = t_b + dt_s;
            size_t bw = 0;
            for (size_t bi = 0; bi < bv_blades_active.size(); ++bi) {
                double rem_h = bv_blades_active[bi].t;
                double nxt_t = bv_blades_active[bi].v;
                while (rem_h > 0.0 && nxt_t <= end_t + 1e-9) {
                    b_dmg += ew_is_active(nxt_t) ? in->bv_hit_boss_c_ew : in->bv_hit_boss_c;
                    if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) {
                        boss_decay_cur += in->hoc_decay_per_hit;
                    }
                    rem_h -= 1.0;
                    nxt_t += 1.0 / 1.50;
                }
                if (rem_h > 0.0) {
                    bv_blades_active[bw] = {rem_h, nxt_t};
                    ++bw;
                }
            }
            bv_blades_active.resize(bw);
        }
        if (boss_decay_cur > 0.0) {
            boss_decay_cur *= std::exp(-dt_s / 8.0);
        }
        t_b += dt_s;
    };

    auto try_cast_eclipse = [&]() -> bool {
        if (in->has_eclipse && !in_ecl && glory_b >= 100.0 - 1e-9 && dark_b > 1e-9) {
            if (m_cur >= in->ecl_cost) {
                m_cur -= in->ecl_cost;
                if (m_cur < min_m) min_m = m_cur;
                b_spend += in->ecl_cost;
                ++out->paid[0];
                glory_b = 0.0;
                adv_time(std::min(in->t_ecl_cast_s, boss_T - t_b));
                in_ecl = true;
                ecl_act_t = 0.0;
                return true;
            }
            ++b_oom;
            ++out->failed[0];
        }
        return false;
    };

    while (t_b < boss_T - 1e-9) {
        if (in->use_unbound && t_b >= unb_ready && t_b >= unb_end && ail.unb_fury >= 100.0 - 1e-9) {
            ail.unb_fury = 0.0;
            unb_end = t_b + in->unb_dur_s;
            unb_ready = unb_end + in->unb_cd_s;
            ++out->paid[1];
        }
        bool unb_on = in->use_unbound && t_b < unb_end - 1e-9;

        if (in->has_whispers && t_b >= whisp_ready - 1e-9 && whisp_emp <= 1e-9) {
            if (m_cur >= in->whisp_cost) {
                m_cur -= in->whisp_cost;
                if (m_cur < min_m) min_m = m_cur;
                b_spend += in->whisp_cost;
                ++out->paid[2];
                whisp_emp = in->whisp_emp_per_cast;
                adv_time(std::min(in->t_whisp_cast_s, boss_T - t_b));
                whisp_ready = t_b + in->whisp_cd_s;
                if (t_b >= boss_T - 1e-9) break;
            } else {
                ++b_oom;
                ++out->failed[2];
                whisp_ready = t_b + 1.0;
            }
        }

        if (in->debuff_idx >= 7 && in->debuff_idx < 11 && t_b >= debuff_ready_t - 1e-9) {
            if (m_cur >= in->debuff_cast_cost) {
                m_cur -= in->debuff_cast_cost;
                if (m_cur < min_m) min_m = m_cur;
                b_spend += in->debuff_cast_cost;
                ++out->paid[in->debuff_idx];
                adv_time(std::min(in->debuff_cast_dt, boss_T - t_b));
                if (in->has_ew_window && in->debuff_idx == 7) {
                    if (t_b >= ew_pend_start - 1e-9 && ew_pend_end > ew_active_end) {
                        ew_active_end = ew_pend_end;
                    }
                    ew_pend_start = t_b + in->ew_apply_delay_s;
                    ew_pend_end = ew_pend_start + in->ew_dur_s;
                }
                debuff_ready_t = t_b + in->debuff_recast_s;
                if (t_b >= boss_T - 1e-9) break;
            } else {
                ++b_oom;
                ++out->failed[in->debuff_idx];
                debuff_ready_t = t_b + 1.5;
            }
        }

        if (try_cast_eclipse() && t_b >= boss_T - 1e-9) break;

        if (!in_ecl && !shroud_amb_pending && shroud_uses >= 1) {
            if (m_cur >= in->shroud_cost) {
                m_cur -= in->shroud_cost;
                if (m_cur < min_m) min_m = m_cur;
                b_spend += in->shroud_cost;
                ++out->paid[3];
                --shroud_uses;
                adv_time(std::min(in->shroud_dt_boss, boss_T - t_b));
                spawn_sh(t_b, false);
                double new_d = std::min(static_cast<double>(in->max_dark), dark_b + 10.0);
                double act_g = std::max(0.0, new_d - dark_b);
                dark_b = new_d;
                glory_b = std::min(100.0, glory_b + act_g);
                shroud_amb_pending = true;
                ek_done_this_stealth = false;
                if (t_b >= boss_T - 1e-9) break;
                if (try_cast_eclipse() && t_b >= boss_T - 1e-9) break;
            } else {
                ++b_oom;
                ++out->failed[3];
            }
        }

        if (in->has_ek && shroud_amb_pending && !ek_done_this_stealth && m_cur >= in->ek_cost) {
            m_cur -= in->ek_cost;
            if (m_cur < min_m) min_m = m_cur;
            b_spend += in->ek_cost;
            ++out->paid[6];
            ek_done_this_stealth = true;
            boss_spec_impales = std::min(20, boss_spec_impales + in->ek_impales_per_cast);
            boss_impales_cur = std::min(20, boss_impales_cur + in->ek_impales_per_cast);
            adv_time(std::min(in->ek_dt_boss, boss_T - t_b));
            if (t_b >= boss_T - 1e-9) break;
        }

        if (in->ho_chayula_active && boss_decay_cur >= 2.0 * in->hoc_decay_per_hit && t_b >= wrath_ready_t - 1e-9) {
            b_dmg += boss_decay_cur * in->camp_hoc_dmg_per_decay_boss;
            boss_decay_cur = 0.0;
            ++out->paid[11];
            adv_time(std::min(in->wrath_dt_s, boss_T - t_b));
            wrath_ready_t = t_b + 2.8;
            if (t_b >= boss_T - 1e-9) break;
        }

        if (in->has_bv && !shroud_amb_pending && t_b >= bv_ready_t - 1e-9 && static_cast<int32_t>(bv_blades_active.size()) < 12) {
            int32_t imp_per_bl = in->bv_impales_per_blade;
            int32_t max_from_imp = (imp_per_bl > 0) ? (boss_impales_cur / imp_per_bl) : 0;
            int32_t max_from_cap = 50 - static_cast<int32_t>(bv_blades_active.size());
            int32_t n_new_bl = std::min(10, std::min(static_cast<int32_t>(in->bv_blades_per_s * 0.50), std::min(max_from_imp, max_from_cap)));
            if (n_new_bl >= 1) {
                double bv_pulse_dt = std::min(0.50, static_cast<double>(n_new_bl) / std::max(1e-6, in->bv_blades_per_s));
                double bv_pulse_cost = in->bv_cost_s_c * bv_pulse_dt;
                if (m_cur >= bv_pulse_cost) {
                    m_cur -= bv_pulse_cost;
                    if (m_cur < min_m) min_m = m_cur;
                    b_spend += bv_pulse_cost;
                    ++out->paid[12];
                    for (int32_t bi = 0; bi < n_new_bl; ++bi) {
                        if (static_cast<int32_t>(bv_blades_active.size()) < 50) {
                            bv_blades_active.push_back({in->bv_max_hits_boss, t_b + 0.15 + 0.05 * static_cast<double>(bi)});
                        }
                    }
                    extract_spec_impales(t_b, n_new_bl * imp_per_bl);
                    crit_recently_until = std::max(crit_recently_until, t_b + 4.0);
                    adv_time(std::min(bv_pulse_dt, boss_T - t_b));
                    bv_ready_t = t_b + 3.5;
                    if (t_b >= boss_T - 1e-9) break;
                }
            }
        }

        bool ambush_now = in_ecl || shroud_amb_pending;
        bool is_final_b = false;
        int n_hits = 0, next_c = 0;
        sa_combo_step_cpp(c_idx, ambush_now, in->has_cresc_any != 0, is_final_b, n_hits, next_c);
        double dt_strike_b = (in->has_cresc2 && !is_final_b) ? in->dt_boss_nonfinal : in->dt_boss_final;
        if (m_cur >= in->sa_cost) {
            m_cur -= in->sa_cost;
            if (m_cur < min_m) min_m = m_cur;
            b_spend += in->sa_cost;
            ++out->paid[4];
            c_idx = next_c;
            int exp_dark = 0;
            if (in_ecl) {
                exp_dark = in->max_dark;
                shroud_amb_pending = false;
            } else if (shroud_amb_pending) {
                exp_dark = static_cast<int>(round_int_py(dark_b));
                dark_b = 0.0;
                shroud_amb_pending = false;
            }
            bool whisp_on = whisp_emp > 0.0;
            if (whisp_on) whisp_emp = std::max(0.0, whisp_emp - 1.0);
            bool ib_on_b = in->has_ib2 && !in->has_ele_focus && t_b < ail.ice_bite_until_t - 1e-9;
            bool ew_on_b = ew_is_active(t_b);
            const CampHitSlot* cur_p_slots = (ew_on_b && in->p_slots_ew) ? in->p_slots_ew : in->p_slots;
            int pmask = (ambush_now ? 8 : 0) | (unb_on ? 4 : 0) | (whisp_on ? 2 : 0) | (ib_on_b ? 1 : 0);
            double p1_dmg, p1_phys, p1_cold, p1_light;
            eval_camp_hit_slot(cur_p_slots[pmask], exp_dark, ambush_now, in->max_dark, in->gb_dark_pot, p1_dmg, p1_phys, p1_cold, p1_light);
            b_dmg += static_cast<double>(n_hits) * p1_dmg;
            if (in->je_max_shards > 0 && je_shards > 0 && t_b <= je_expire_t + 1e-9) {
                double je_dm = ambush_now ? (1.0 + 0.02 * static_cast<double>(std::min(in->max_dark, std::max(0, exp_dark))) * in->gb_dark_pot) : 1.0;
                double je_sa_sh = ew_on_b ? in->je_sa_dmg_per_shard_ew : in->je_sa_dmg_per_shard;
                b_dmg += static_cast<double>(n_hits) * static_cast<double>(je_shards) * je_sa_sh * je_dm;
            }
            extract_spec_impales(t_b, n_hits * in->sa_ext_per_hit);
            if (ambush_now && in->ambush_cb_frac > 0.0) {
                b_dmg += p1_dmg * in->ambush_cb_frac * 0.65;
            }
            if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) {
                boss_decay_cur += static_cast<double>(n_hits) * in->hoc_decay_per_hit;
            }
            if (in->ce_boss_eff_crit > 0.0) {
                crit_recently_until = std::max(crit_recently_until, t_b + 4.0);
            }
            if (p1_dmg > 0.0 && (in->use_unbound || (in->has_ib2 && !in->has_ele_focus))) {
                ail.freeze_buildup_mult = (in->camp_frz_mult + ((in->has_lunaris && ambush_now) ? 1.0 : 0.0)) * in->fm_frz_more;
                ail.on_hit_group_pos(
                    t_b, n_hits, static_cast<double>(n_hits) * p1_dmg,
                    static_cast<double>(n_hits) * p1_cold, 0.0, static_cast<double>(n_hits) * p1_light, 0.0,
                    sa_flags, unb_on, true, in->ce_boss_eff_crit, -1.0, false, 0
                );
                ail.freeze_buildup_mult = in->camp_frz_mult;
            }
            camp_leech_push(l_insts, t_b, p1_dmg, p1_phys, in->hit_ch_boss, in->leech_frac, in->leech_amt_m, in->leech_hit_cap, in->leech_res_mod);
            if (in->eff_leech_chaos_frac > 0.0 && p1_dmg > 0.0) {
                l_insts.push_back({t_b + 1.0, p1_dmg * 0.25 * in->eff_leech_chaos_frac});
            }
            if (is_final_b) {
                spawn_sh(t_b, true);
                int n_sh_act = 0;
                for (auto& se : active_shades) {
                    if (se.v <= t_b + 1e-9) { ++n_sh_act; se.v = t_b + in->shade_dash_dt_boss; }
                }
                if (n_sh_act > 0) {
                    double sh_d = 0.0;
                    const CampHitSlot* s_arr = ew_on_b ? in->s_slots_ew : in->s_slots;
                    if (s_arr) {
                        int smask = (ambush_now ? 4 : 0) | (unb_on ? 2 : 0) | (ib_on_b ? 1 : 0);
                        double _sp, _sc, _sl;
                        eval_camp_hit_slot(s_arr[smask], exp_dark, ambush_now, in->max_dark, in->gb_dark_pot, sh_d, _sp, _sc, _sl);
                    } else {
                        int smask = (unb_on ? 2 : 0) | (ib_on_b ? 1 : 0);
                        sh_d = ew_on_b ? in->shade_dmg_ew[smask] : in->shade_dmg[smask];
                    }
                    b_dmg += static_cast<double>(2 * n_sh_act) * sh_d;
                    if (in->je_max_shards > 0 && je_shards > 0 && t_b <= je_expire_t + 1e-9) {
                        double je_dm_sh = ambush_now ? (1.0 + 0.02 * static_cast<double>(std::min(in->max_dark, std::max(0, exp_dark))) * in->gb_dark_pot) : 1.0;
                        double je_sh_sh = ew_on_b ? in->je_sh_dmg_per_shard_ew : in->je_sh_dmg_per_shard;
                        b_dmg += static_cast<double>(2 * n_sh_act) * static_cast<double>(je_shards) * je_sh_sh * je_dm_sh;
                    }
                    extract_spec_impales(t_b, (2 * n_sh_act) * in->shade_ext_per_hit);
                    if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) {
                        boss_decay_cur += static_cast<double>(2 * n_sh_act) * in->hoc_decay_per_hit;
                    }
                }
            }
            if (in->use_ee && t_b >= ee_ready) {
                double p_any_crit = 1.0 - pow_small_int(1.0 - in->ce_boss_eff_crit, n_hits);
                if (p_any_crit > 0.0) {
                    double exp_ee_cost = in->ee_cost * p_any_crit;
                    if (m_cur >= in->ee_cost) {
                        m_cur -= exp_ee_cost;
                        if (m_cur < min_m) min_m = m_cur;
                        b_spend += exp_ee_cost;
                        ++out->paid[5];
                        double ee_d = ew_on_b ? in->ee_dmg_ew[unb_on ? 1 : 0] : in->ee_dmg[unb_on ? 1 : 0];
                        b_dmg += p_any_crit * ee_d;
                        ee_ready = t_b + in->ee_cd_s;
                    } else {
                        ++b_oom;
                        ++out->failed[5];
                    }
                }
            }
        } else {
            ++b_oom;
            ++out->failed[4];
            c_idx = 0;
        }
        adv_time(std::min(dt_strike_b, boss_T - t_b));
        if (b_dmg_25s < 0.0 && t_b >= in->burst_T - 1e-9) b_dmg_25s = b_dmg;
        if (b_dmg_60s < 0.0 && t_b >= in->boss_T_bench - 1e-9) {
            b_dmg_60s = b_dmg;
            b_oom_60s = b_oom;
        }
    }

    out->boss_dps = ((b_dmg_60s >= 0.0) ? b_dmg_60s : b_dmg) / std::min(boss_T, in->boss_T_bench);
    out->boss_dps_25s = ((b_dmg_25s >= 0.0) ? b_dmg_25s : b_dmg) / std::min(boss_T, in->burst_T);
    out->boss_dps_120s = b_dmg / boss_T;
    out->min_mana_pct = 100.0 * min_m / std::max(1.0, in->mana);
    out->oom = b_oom;
    out->oom_60s = (b_oom_60s >= 0) ? b_oom_60s : b_oom;
    out->spend_tot = b_spend;
    out->rec_tot = b_rec;
    out->leech_tot = b_leech;
    out->flask_uses = fl_uses;
}

// --- 2. Campaign pack clear sim (`_run_camp_pack_sim`) ---
struct CampPackInput {
    int32_t n_tmpl;
    int32_t tmpl_cap;
    int32_t n_pk;
    int32_t max_swings;
    int32_t clear_mode;   // 0=sa, 1=bon
    int32_t herald_mode;  // 0=none, 1=ice, 2=ash, 3=thunder, 4=blood
    int32_t reset_mode;   // 0=break_on_use, 1=non_ambush_only, 2=never
    int32_t ho_chayula_active;
    int32_t compensated_sum;

    double entry_dist_m;
    double freeze_threshold_scale;
    double hp_scale;
    double t_travel;
    double camp_move_mps;
    double mon_life;
    double mon_ail_thr;
    double mon_poise_thr;
    double mon_res_clear;
    double camp_frz_mult;
    double shock_chance_mult;
    double freeze_dmg_scale;
    double shock_chance_mult_c;
    double leech_hit_cap;
    double leech_res_mod;

    double mana;
    double mreg_full_s;
    double mreg_low_s;
    double flask_dur_s;
    double flask_mps;
    int32_t flask_max_uses;
    double leech_frac;
    double leech_amt_m;
    double hit_ch_clear;

    int32_t max_dark;
    int32_t shades_lim;
    double shade_dur_sa_s;
    double shade_dur_shroud_s;
    int32_t shroud_max_uses;
    double shroud_cd_s;
    double shroud_cost;
    double shroud_dt_clear;

    int32_t has_lunaris;
    int32_t has_ib2;
    int32_t has_ele_focus;
    int32_t has_cresc_any;
    int32_t has_cresc2;
    int32_t bon_can_ail;
    int32_t bon_has_ib2;
    int32_t bon_has_exec2;
    int32_t bon_has_momentum;
    double bon_frz_more_c;
    double bon_cost;
    double bon_dt_amb_c;
    double bon_dt_norm_c;
    double r_bon_amb_c_m;
    double r_bon_norm_c_m;
    double r_grasp_c_m;
    double bon_amb_1w, bon_amb_1w_ib, bon_amb_phys, bon_amb_phys_ib, bon_amb_cold, bon_amb_cold_ib, bon_amb_light;
    double bon_norm_1w, bon_norm_1w_ib, bon_norm_phys, bon_norm_phys_ib, bon_norm_cold, bon_norm_cold_ib, bon_norm_light;
    double grasp_hit_c, grasp_hit_c_ib, grasp_cold_c, grasp_cold_c_ib;

    double sa_cost;
    double dt_clear_final;
    double dt_clear_nonfinal;
    double shade_dash_dt_clear;
    double r_sa_c_m;
    double w_sa_dash_c_m;
    double cl_p_amb, cl_p_amb_ib, cl_p_phys, cl_p_phys_ib, cl_p_cold, cl_p_cold_ib, cl_p_light;
    double cl_p_norm, cl_p_norm_ib, cl_pn_phys, cl_pn_phys_ib, cl_pn_cold, cl_pn_cold_ib, cl_pn_light;
    double cl_sh_dmg, cl_sh_dmg_ib, cl_sh_cold, cl_sh_cold_ib;

    int32_t use_ee;
    double ee_cost;
    double ee_cd_s;
    double cl_ee_hit;
    double r_ee_c_m;
    double ce_bon_clear_crit;
    double ce_clear_crit;

    double camp_hoi_hit, r_hoi_c_m;
    double camp_hoa_overkill_frac, r_hoa_c_m;
    double camp_hot_hit;
    double hoc_decay_per_hit, camp_hoc_dmg_per_decay, r_hoc_c_m;

    const EnemyTemplate* tmpl;
    double cl_sh_amb, cl_sh_amb_ib, cl_sh_amb_cold, cl_sh_amb_cold_ib;
};

struct CampPackOutput {
    double time_s;
    double dps;
    double min_mana_pct;
    int32_t oom;
    double spend;
    double leech_tot;
    int32_t paid[4];    // shroud_clear, blade_of_night_clear, shadow_assault_clear, ee_clear
    int32_t failed[4];
    int32_t earned_grasps;
    int32_t grasp_packs;
    int32_t secondary_packs;
    int32_t packs_failed;
    int32_t shroud_resets;
    int32_t momentum_procs;
    int32_t shatters;
    int32_t white_shatters;
    int32_t magic_shatters;
    int32_t packs_with_non_rare_shatter;
    int32_t damaging_ice_explosions;
    int32_t ice_hits;
    int32_t ash_overkills;
    int32_t damaging_ash_explosions;
    int32_t ash_hits;
    int32_t packs_with_herald_damage;
    double thunder_bolts;
    int32_t chayula_explosions;
    int32_t damaging_chayula_explosions;
    int32_t chayula_hits;
    double chayula_decay_consumed;
    int32_t packs_with_chayula_damage;
};

void inv_run_camp_pack_sim(const CampPackInput* in, CampPackOutput* out) {
    if (!in || !out) return;
    std::memset(out, 0, sizeof(*out));
    const int tmpl_cap = (in->tmpl && in->tmpl_cap > 0) ? in->tmpl_cap : 0;
    const int n_tmpl = (in->n_tmpl > 0) ? std::min(in->n_tmpl, tmpl_cap) : 0;
    const int n_pk = std::max(0, in->n_pk);
    const bool comp_sum = in->compensated_sum != 0;

    double t_p = 0.0;
    double m_p = in->mana;
    double min_m_p = m_p;
    int32_t oom_p = 0;
    double spend_p = 0.0, leech_tot_p = 0.0;
    double fl_end_p = -1.0;
    int32_t fl_uses_p = 0;
    std::vector<TimeVal> leech_p;
    double ib_until_p = -1.0, ee_ready_p = 0.0;
    std::vector<TimeVal> shades_p;
    double dark_p = 0.0;
    int prev_rem_p = 0;
    int hot_bolts_p = 0;
    bool in_stealth_p = false;
    int shroud_uses_p = in->shroud_max_uses;
    double shroud_rech_p = 0.0;

    double hm_sum = (n_tmpl > 0)
        ? float_sum(in->tmpl, in->tmpl + n_tmpl, [](const EnemyTemplate& e) { return e.hp_m; }, comp_sum)
        : 0.0;
    double tot_hp_all = static_cast<double>(n_pk) * hm_sum * in->mon_life * in->hp_scale;

    auto spawn_sh_p = [&](double now_t, bool from_sa) {
        shades_p.push_back({from_sa ? in->shade_dur_sa_s : in->shade_dur_shroud_s, now_t});
        if (static_cast<int32_t>(shades_p.size()) > in->shades_lim) {
            std::stable_sort(shades_p.begin(), shades_p.end(), [](const TimeVal& a, const TimeVal& b) { return a.t < b.t; });
            int drop = static_cast<int>(shades_p.size()) - std::max(0, in->shades_lim);
            shades_p.erase(shades_p.begin(), shades_p.begin() + drop);
        }
    };

    auto adv_p = [&](double dt_s, std::vector<CampEnemy>* enemies_ref) {
        if (dt_s <= 0.0) return;
        if (m_p < 0.70 * in->mana && t_p >= fl_end_p && (in->flask_max_uses < 0 || fl_uses_p < in->flask_max_uses)) {
            fl_end_p = t_p + in->flask_dur_s;
            ++fl_uses_p;
        }
        double fl_dt = std::max(0.0, std::min(t_p + dt_s, fl_end_p) - t_p);
        double reg_r = (m_p > 0.35 * in->mana) ? in->mreg_full_s : in->mreg_low_s;
        double lg = leech_p.empty() ? 0.0 : advance_mana_leech_cpp(leech_p, t_p, t_p + dt_s, in->mana - m_p, reg_r, fl_end_p, in->flask_mps);
        m_p = std::min(in->mana, m_p + reg_r * dt_s + in->flask_mps * fl_dt + lg);
        if (m_p < min_m_p) min_m_p = m_p;
        leech_tot_p += lg;
        if (!in_stealth_p && shroud_uses_p < in->shroud_max_uses) {
            shroud_rech_p += dt_s;
            while (shroud_uses_p < in->shroud_max_uses && shroud_rech_p >= in->shroud_cd_s - 1e-9) {
                shroud_rech_p -= in->shroud_cd_s;
                ++shroud_uses_p;
            }
            if (shroud_uses_p >= in->shroud_max_uses) shroud_rech_p = 0.0;
        }
        if (enemies_ref) {
            for (auto& e : *enemies_ref) {
                if (e.hp > 1e-9 && !e.ignites.empty()) {
                    double tick = ignite_dmg_interval_cpp(e.ignites, t_p, t_p + dt_s, comp_sum);
                    if (tick > 0.0) e.herald_damaged = true;
                    e.hp -= tick;
                    if (e.hp <= 1e-9) {
                        e.hp = 0.0;
                        e.overkill = 0.0;
                        e.killed_by = 6;
                        e.herald_processed = true;
                    }
                }
            }
        }
        if (!shades_p.empty()) {
            size_t w = 0;
            for (size_t i = 0; i < shades_p.size(); ++i) {
                double rem = shades_p[i].t - dt_s;
                if (rem > 1e-9) { shades_p[w] = {rem, shades_p[i].v}; ++w; }
            }
            shades_p.resize(w);
        }
        t_p += dt_s;
    };

    std::vector<CampEnemy> enemies;
    std::vector<int> gq, newly_dead, in_r;
    enemies.reserve(n_tmpl);
    gq.reserve(n_tmpl);
    newly_dead.reserve(n_tmpl);
    in_r.reserve(n_tmpl);

    for (int pk = 0; pk < n_pk; ++pk) {
        if (in->freeze_threshold_scale > in->hp_scale) ib_until_p = -1.0;
        if (in->clear_mode == 1 && prev_rem_p > 0) {
            double rem_c = std::min(2.0, 0.50 * static_cast<double>(prev_rem_p));
            dark_p = std::min(static_cast<double>(in->max_dark), dark_p + 3.0 * rem_c);
        }
        adv_p(in->t_travel, nullptr);
        enemies.resize(n_tmpl);
        for (int i = 0; i < n_tmpl; ++i) {
            const auto& tm = in->tmpl[i];
            CampEnemy& e = enemies[i];
            e.rarity = tm.rarity;
            e.max_hp = tm.hp_m * in->mon_life * in->hp_scale;
            e.hp = e.max_hp;
            e.ail_th = tm.ail_m * in->mon_ail_thr;
            e.poise_th = tm.ail_m * in->mon_poise_thr * in->freeze_threshold_scale;
            e.x = tm.px; e.y = tm.py;
            e.engulfed = e.grasp_exploded = e.frozen = e.chilled = false;
            e.herald_processed = e.chayula_herald_processed = e.herald_damaged = e.grasp_damaged = false;
            e.killed_by = 0;
            e.cum_cold = e.freeze_buildup = e.shock_prob = e.bleed_prob = e.blood_loss = e.decay = e.overkill = 0.0;
            e.impales = 0;
            e.ignites.clear();
            e.armour_broken_frac = 0.0;
            e.armour_break_until_t = -1.0;
            e.fully_broken_cl = false;
            e.fully_broken_until_t = -1.0;
        }
        int pack_remnants = 0;
        if (!in_stealth_p && shroud_uses_p >= 1) {
            if (m_p >= in->shroud_cost) {
                m_p -= in->shroud_cost;
                if (m_p < min_m_p) min_m_p = m_p;
                spend_p += in->shroud_cost;
                ++out->paid[0];
                --shroud_uses_p;
                adv_p(in->shroud_dt_clear, &enemies);
                if (in->clear_mode != 1) spawn_sh_p(t_p, false);
                dark_p = std::min(static_cast<double>(in->max_dark), dark_p + 10.0);
                in_stealth_p = true;
            } else {
                ++oom_p;
                ++out->failed[0];
            }
        }

        auto apply_dmg = [&](CampEnemy& e, double dmg, int src, double cold_part, double frz_mult, double now_t = -1.0) {
            if (dmg <= 0.0 || e.hp <= 1e-9) return;
            if (src == 4) e.herald_damaged = true;
            else if (src == 3) e.grasp_damaged = true;
            double applied = std::min(e.hp, dmg);
            e.hp -= applied;
            if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0 && (src == 1 || src == 2 || src == 3)) {
                e.decay += in->hoc_decay_per_hit;
            }
            if (cold_part > 0.0 && src != 4) {
                e.freeze_buildup += freeze_buildup_frac_cpp(cold_part, e.poise_th, frz_mult, in->freeze_dmg_scale);
                if (e.freeze_buildup >= 1.0 - 1e-9) e.frozen = true;
            }
            if (e.hp <= 1e-9) {
                e.hp = 0.0;
                double ok = dmg - applied;
                if (ok > e.overkill) e.overkill = ok;
                e.killed_by = src;
                if (src == 4) { e.herald_processed = true; e.chayula_herald_processed = true; }
            }
        };

        auto resolve_gh = [&](double now_t) {
            if (in->clear_mode == 1) {
                gq.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    auto& e = enemies[i];
                    if (e.engulfed && !e.grasp_exploded) {
                        bool is_d = e.hp <= 1e-9;
                        bool is_f = in->bon_can_ail && e.frozen;
                        if (is_f && in->bon_has_ib2) ib_until_p = std::max(ib_until_p, now_t + 6.0);
                        if (is_d || is_f) { e.grasp_exploded = true; gq.push_back(i); }
                    }
                }
                for (size_t qi = 0; qi < gq.size(); ++qi) {
                    int si = gq[qi];
                    ++pack_remnants;
                    ++out->earned_grasps;
                    bool buf = in->bon_has_ib2 && now_t <= ib_until_p;
                    double g_h = buf ? in->grasp_hit_c_ib : in->grasp_hit_c;
                    double g_c = buf ? in->grasp_cold_c_ib : in->grasp_cold_c;
                    for (int oi = 0; oi < n_tmpl; ++oi) {
                        if (oi == si || enemies[oi].hp <= 1e-9) continue;
                        auto& o = enemies[oi];
                        if (hypot_py(o.x - enemies[si].x, o.y - enemies[si].y) <= in->r_grasp_c_m + 1e-9) {
                            double eff_gh = (in->bon_has_exec2 && o.hp <= 0.35 * o.max_hp + 1e-9) ? (g_h * 1.50) : g_h;
                            apply_dmg(o, eff_gh, 3, in->bon_can_ail ? (g_c * eff_gh / std::max(1e-9, g_h)) : 0.0, in->camp_frz_mult * in->bon_frz_more_c);
                            if (o.engulfed && !o.grasp_exploded) {
                                bool od = o.hp <= 1e-9;
                                bool of = in->bon_can_ail && o.frozen;
                                if (of && in->bon_has_ib2) ib_until_p = std::max(ib_until_p, now_t + 6.0);
                                if (od || of) { o.grasp_exploded = true; gq.push_back(oi); }
                            }
                        }
                    }
                }
            }
            if (in->herald_mode != 0) {
                newly_dead.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    const auto& e = enemies[i];
                    if (e.hp <= 1e-9 && !e.herald_processed && (e.killed_by == 1 || e.killed_by == 2 || e.killed_by == 3)) {
                        newly_dead.push_back(i);
                    }
                }
                for (int di : newly_dead) {
                    auto& de = enemies[di];
                    de.herald_processed = true;
                    if (in->herald_mode == 1 && in->camp_hoi_hit > 0.0) {
                        if (de.frozen) {
                            ++out->shatters;
                            if (de.rarity == 0) ++out->white_shatters;
                            else if (de.rarity == 1) ++out->magic_shatters;
                            bool hit_any = false;
                            for (int oi = 0; oi < n_tmpl; ++oi) {
                                auto& o = enemies[oi];
                                if (o.hp <= 1e-9) continue;
                                if (hypot_py(o.x - de.x, o.y - de.y) <= in->r_hoi_c_m + 1e-9) {
                                    ++out->ice_hits;
                                    if (!hit_any) { ++out->damaging_ice_explosions; hit_any = true; }
                                    apply_dmg(o, in->camp_hoi_hit, 4, 0.0, in->camp_frz_mult);
                                }
                            }
                        }
                    } else if (in->herald_mode == 2 && in->camp_hoa_overkill_frac > 0.0 && de.overkill >= 0.20 * de.max_hp - 1e-9) {
                        ++out->ash_overkills;
                        double fire_base = de.overkill * in->camp_hoa_overkill_frac * (1.0 - in->mon_res_clear);
                        bool hit_any = false;
                        for (int oi = 0; oi < n_tmpl; ++oi) {
                            auto& o = enemies[oi];
                            if (o.hp <= 1e-9) continue;
                            if (hypot_py(o.x - de.x, o.y - de.y) <= in->r_hoa_c_m + 1e-9) {
                                ++out->ash_hits;
                                if (!hit_any) { ++out->damaging_ash_explosions; hit_any = true; }
                                o.ignites.push_back({now_t, fire_base});
                            }
                        }
                    } else if (in->herald_mode == 3 && de.shock_prob > 0.0) {
                        int rb = static_cast<int>(round_int_py(3.0 * de.shock_prob));
                        if (rb > hot_bolts_p) hot_bolts_p = rb;
                    }
                }
            }
            if (in->ho_chayula_active && in->camp_hoc_dmg_per_decay > 0.0) {
                int hoc_chains = 0;
                while (hoc_chains < 20) {
                    newly_dead.clear();
                    for (int i = 0; i < n_tmpl; ++i) {
                        const auto& e = enemies[i];
                        if (e.hp <= 1e-9 && !e.chayula_herald_processed && e.decay > 1e-9) {
                            newly_dead.push_back(i);
                        }
                    }
                    if (newly_dead.empty()) break;
                    for (int di : newly_dead) {
                        if (hoc_chains >= 20) break;
                        auto& de = enemies[di];
                        de.chayula_herald_processed = true;
                        double cc = de.decay;
                        if (cc <= 1e-9) continue;
                        de.decay = 0.0;
                        ++hoc_chains;
                        ++out->chayula_explosions;
                        out->chayula_decay_consumed += cc;
                        double hd = cc * in->camp_hoc_dmg_per_decay;
                        bool hit_any = false;
                        for (int oi = 0; oi < n_tmpl; ++oi) {
                            auto& o = enemies[oi];
                            if (o.hp <= 1e-9) continue;
                            if (hypot_py(o.x - de.x, o.y - de.y) <= in->r_hoc_c_m + 1e-9) {
                                ++out->chayula_hits;
                                if (!hit_any) { ++out->damaging_chayula_explosions; hit_any = true; }
                                apply_dmg(o, hd, 4, 0.0, in->camp_frz_mult);
                            }
                        }
                    }
                }
            }
        };

        auto find_max_hp = [&](bool use_dist, double px, double py) -> int {
            int best = -1;
            double best_hp = -1.0, best_nd = -1e30;
            for (int i = 0; i < n_tmpl; ++i) {
                if (enemies[i].hp <= 1e-9) continue;
                double nd = use_dist ? -hypot_py(enemies[i].x - px, enemies[i].y - py) : 0.0;
                if (best < 0 || enemies[i].hp > best_hp || (use_dist && enemies[i].hp == best_hp && nd > best_nd)) {
                    best = i; best_hp = enemies[i].hp; best_nd = nd;
                }
            }
            return best;
        };

        int c_idx_p = 0;
        double px_p = 0.0, py_p = -std::max(0.0, in->entry_dist_m);
        std::vector<uint8_t> was_living(n_tmpl, 0);
        for (int sw = 0; sw < in->max_swings; ++sw) {
            int ti = find_max_hp(true, px_p, py_p);
            if (ti < 0) break;
            for (int i = 0; i < n_tmpl; ++i) was_living[i] = (enemies[i].hp > 1e-9) ? 1 : 0;
            double dist_to_tgt = hypot_py(enemies[ti].x - px_p, enemies[ti].y - py_p);
            if (!in_stealth_p && shroud_uses_p >= 1 && enemies[ti].hp > 2.0 * in->mon_life &&
                m_p >= in->shroud_cost + (in->clear_mode == 1 ? in->bon_cost : in->sa_cost)) {
                m_p -= in->shroud_cost;
                if (m_p < min_m_p) min_m_p = m_p;
                spend_p += in->shroud_cost;
                ++out->paid[0];
                --shroud_uses_p;
                adv_p(in->shroud_dt_clear, &enemies);
                if (in->clear_mode != 1) spawn_sh_p(t_p, false);
                dark_p = std::min(static_cast<double>(in->max_dark), dark_p + 10.0);
                in_stealth_p = true;
            }
            if (!in_stealth_p && dist_to_tgt > 1.25 && in->camp_move_mps > 1e-6) {
                double step_dt = std::max(0.02, (dist_to_tgt - 0.90) / in->camp_move_mps);
                double step_frac = (dist_to_tgt - 0.90) / dist_to_tgt;
                px_p = px_p + (enemies[ti].x - px_p) * step_frac;
                py_p = py_p + (enemies[ti].y - py_p) * step_frac;
                adv_p(step_dt, &enemies);
                if (enemies[ti].hp <= 1e-9) {
                    int ti2 = find_max_hp(true, px_p, py_p);
                    if (ti2 < 0) break;
                    ti = ti2;
                    dist_to_tgt = hypot_py(enemies[ti].x - px_p, enemies[ti].y - py_p);
                } else {
                    dist_to_tgt = hypot_py(enemies[ti].x - px_p, enemies[ti].y - py_p);
                }
                for (int i = 0; i < n_tmpl; ++i) was_living[i] = (enemies[i].hp > 1e-9) ? 1 : 0;
            }
            int alive_before = 0;
            for (int i = 0; i < n_tmpl; ++i) if (enemies[i].hp > 1e-9) ++alive_before;

            if (in->clear_mode == 1) {
                bool is_amb_p = in_stealth_p;
                double bon_dash = is_amb_p ? std::min(7.8, std::max(0.0, dist_to_tgt - 0.4)) : 0.0;
                px_p = enemies[ti].x; py_p = enemies[ti].y;
                double dt_sw = is_amb_p ? in->bon_dt_amb_c : in->bon_dt_norm_c;
                if (m_p >= in->bon_cost) {
                    m_p -= in->bon_cost;
                    if (m_p < min_m_p) min_m_p = m_p;
                    spend_p += in->bon_cost;
                    ++out->paid[1];
                    in_stealth_p = false;
                    bool ib_on = in->bon_has_ib2 && in->bon_can_ail && t_p < ib_until_p - 1e-9;
                    int n_h_p;
                    double h_b, p_b, c_b, l_b, rad_p;
                    if (is_amb_p) {
                        double mom = (in->bon_has_momentum && bon_dash >= 2.0 - 1e-9) ? 1.40 : 1.0;
                        if (mom > 1.0) ++out->momentum_procs;
                        double dm = (1.0 + 0.02 * dark_p) * mom;
                        dark_p = 0.0;
                        n_h_p = 2;
                        h_b = (ib_on ? in->bon_amb_1w_ib : in->bon_amb_1w) * dm;
                        p_b = (ib_on ? in->bon_amb_phys_ib : in->bon_amb_phys) * dm;
                        c_b = (ib_on ? in->bon_amb_cold_ib : in->bon_amb_cold) * dm;
                        l_b = in->bon_amb_light * dm;
                        rad_p = in->r_bon_amb_c_m;
                    } else {
                        n_h_p = 1;
                        h_b = ib_on ? in->bon_norm_1w_ib : in->bon_norm_1w;
                        p_b = ib_on ? in->bon_norm_phys_ib : in->bon_norm_phys;
                        c_b = ib_on ? in->bon_norm_cold_ib : in->bon_norm_cold;
                        l_b = in->bon_norm_light;
                        rad_p = in->r_bon_norm_c_m;
                    }
                    in_r.clear();
                    for (int i = 0; i < n_tmpl; ++i) {
                        if (was_living[i] && hypot_py(enemies[i].x - px_p, enemies[i].y - py_p) <= rad_p + 1e-9) {
                            in_r.push_back(i);
                        }
                    }
                    if (in_r.empty()) in_r.push_back(ti);
                    double sw_frz = (in->camp_frz_mult + ((is_amb_p && in->has_lunaris) ? 1.0 : 0.0)) * in->bon_frz_more_c;
                    double strongest = 0.0;
                    for (int ei : in_r) {
                        auto& e = enemies[ei];
                        e.engulfed = true;
                        for (int hi = 0; hi < n_h_p; ++hi) {
                            if (e.hp <= 1e-9) break;
                            double h_eff = (in->bon_has_exec2 && e.hp <= 0.35 * e.max_hp + 1e-9) ? (h_b * 1.50) : h_b;
                            if (h_eff > strongest) strongest = h_eff;
                            apply_dmg(e, h_eff, 1, in->bon_can_ail ? (c_b * h_eff / std::max(1e-9, h_b)) : 0.0, sw_frz);
                            if (in->bon_can_ail && l_b > 0.0) {
                                double p_sh = shock_chance_cpp(l_b, e.ail_th, in->shock_chance_mult, in->shock_chance_mult_c);
                                e.shock_prob = 1.0 - (1.0 - e.shock_prob) * (1.0 - p_sh);
                            }
                            if (in->bon_can_ail && in->bon_has_ib2 && e.frozen) ib_until_p = std::max(ib_until_p, t_p + 6.0);
                        }
                    }
                    if (in->herald_mode == 3 && hot_bolts_p > 0 && in->camp_hot_hit > 0.0) {
                        int bf = std::min(hot_bolts_p, n_h_p);
                        hot_bolts_p -= bf;
                        for (int bi = 0; bi < bf; ++bi) {
                            int hi = find_max_hp(false, 0.0, 0.0);
                            if (hi < 0) break;
                            out->thunder_bolts += 1.0;
                            apply_dmg(enemies[hi], in->camp_hot_hit, 4, 0.0, in->camp_frz_mult);
                        }
                    }
                    if (in->use_ee && in->cl_ee_hit > 0.0 && t_p >= ee_ready_p - 1e-9) {
                        double p_cr = 1.0 - pow_small_int(1.0 - in->ce_bon_clear_crit, n_h_p);
                        if (p_cr > 0.0) {
                            if (m_p >= in->ee_cost) {
                                m_p -= in->ee_cost * p_cr;
                                if (m_p < min_m_p) min_m_p = m_p;
                                spend_p += in->ee_cost * p_cr;
                                ++out->paid[3];
                                ee_ready_p = t_p + in->ee_cd_s;
                                for (int i = 0; i < n_tmpl; ++i) {
                                    if (enemies[i].hp > 1e-9 && hypot_py(enemies[i].x - px_p, enemies[i].y - py_p) <= in->r_ee_c_m + 1e-9) {
                                        apply_dmg(enemies[i], p_cr * in->cl_ee_hit, 5, 0.0, in->camp_frz_mult);
                                    }
                                }
                            } else {
                                ++oom_p;
                                ++out->failed[3];
                            }
                        }
                    }
                    if (in->leech_frac > 0.0) {
                        double phys = p_b * strongest / std::max(1e-9, h_b);
                        camp_leech_push(leech_p, t_p, strongest, phys, in->hit_ch_clear, in->leech_frac, in->leech_amt_m, in->leech_hit_cap, in->leech_res_mod);
                    }
                    resolve_gh(t_p);
                } else {
                    ++oom_p;
                    ++out->failed[1];
                }
                adv_p(dt_sw, &enemies);
                int alive_after = 0;
                for (int i = 0; i < n_tmpl; ++i) if (enemies[i].hp > 1e-9) ++alive_after;
                if (alive_after < alive_before && can_reset_shroud_cpp(shroud_uses_p, in_stealth_p, in->reset_mode, is_amb_p)) {
                    shroud_uses_p = 1; shroud_rech_p = 0.0; ++out->shroud_resets;
                }
                if (alive_after == 0) break;
            } else {
                double orig_x_p = px_p, orig_y_p = py_p;
                px_p = enemies[ti].x; py_p = enemies[ti].y;
                bool is_amb_p = in_stealth_p;
                bool is_f_p = false;
                int n_h_p = 0, next_c = 0;
                sa_combo_step_cpp(c_idx_p, is_amb_p, in->has_cresc_any != 0, is_f_p, n_h_p, next_c);
                double dt_sw = (in->has_cresc2 && !is_f_p) ? in->dt_clear_nonfinal : in->dt_clear_final;
                if (m_p >= in->sa_cost) {
                    m_p -= in->sa_cost;
                    if (m_p < min_m_p) min_m_p = m_p;
                    spend_p += in->sa_cost;
                    ++out->paid[2];
                    c_idx_p = next_c;
                    bool ib_on = in->has_ib2 && !in->has_ele_focus && t_p < ib_until_p - 1e-9;
                    double h_b, p_b, c_b, l_b, sh_d, sh_c;
                    if (is_amb_p) {
                        double ds = (1.0 + 0.02 * dark_p) / 1.20;
                        dark_p = 0.0;
                        in_stealth_p = false;
                        h_b = (ib_on ? in->cl_p_amb_ib : in->cl_p_amb) * ds;
                        p_b = (ib_on ? in->cl_p_phys_ib : in->cl_p_phys) * ds;
                        c_b = (ib_on ? in->cl_p_cold_ib : in->cl_p_cold) * ds;
                        l_b = in->cl_p_light * ds;
                        sh_d = (ib_on ? in->cl_sh_amb_ib : in->cl_sh_amb) * ds;
                        sh_c = (ib_on ? in->cl_sh_amb_cold_ib : in->cl_sh_amb_cold) * ds;
                    } else {
                        h_b = ib_on ? in->cl_p_norm_ib : in->cl_p_norm;
                        p_b = ib_on ? in->cl_pn_phys_ib : in->cl_pn_phys;
                        c_b = ib_on ? in->cl_pn_cold_ib : in->cl_pn_cold;
                        l_b = in->cl_pn_light;
                        sh_d = ib_on ? in->cl_sh_dmg_ib : in->cl_sh_dmg;
                        sh_c = ib_on ? in->cl_sh_cold_ib : in->cl_sh_cold;
                    }
                    in_r.clear();
                    if (is_amb_p) {
                        double bx = 0.0, by = 0.0;
                        dash_capsule_end_cpp(orig_x_p, orig_y_p, px_p, py_p, 1.2, 6.8, bx, by);
                        double w_lim = in->w_sa_dash_c_m + 1e-9;
                        for (int i = 0; i < n_tmpl; ++i) {
                            if (was_living[i] && point_to_segment_dist_cpp(enemies[i].x, enemies[i].y, orig_x_p, orig_y_p, bx, by) <= w_lim) {
                                in_r.push_back(i);
                            }
                        }
                    } else {
                        for (int i = 0; i < n_tmpl; ++i) {
                            if (was_living[i] && hypot_py(enemies[i].x - px_p, enemies[i].y - py_p) <= in->r_sa_c_m + 1e-9) {
                                in_r.push_back(i);
                            }
                        }
                    }
                    if (in_r.empty()) in_r.push_back(ti);
                    double sw_frz = in->camp_frz_mult + ((is_amb_p && in->has_lunaris) ? 1.0 : 0.0);
                    for (int ei : in_r) {
                        auto& e = enemies[ei];
                        for (int hi = 0; hi < n_h_p; ++hi) {
                            if (e.hp <= 1e-9) break;
                            apply_dmg(e, h_b, 1, (!in->has_ele_focus) ? c_b : 0.0, sw_frz);
                            if (!in->has_ele_focus && l_b > 0.0) {
                                double p_sh = shock_chance_cpp(l_b, e.ail_th, in->shock_chance_mult, in->shock_chance_mult_c);
                                e.shock_prob = 1.0 - (1.0 - e.shock_prob) * (1.0 - p_sh);
                            }
                            if (!in->has_ele_focus && in->has_ib2 && e.frozen) ib_until_p = std::max(ib_until_p, t_p + 6.0);
                        }
                    }
                    if (is_f_p) {
                        spawn_sh_p(t_p, true);
                        // Priority-1 `Shadow_Assault.txt:16`: lock all Shades triggered by a Final Strike onto
                        // the player's Final Strike target and dash line (no per-shade re-aiming at stragglers!).
                        double sh_dx_p = px_p - orig_x_p;
                        double sh_dy_p = py_p - orig_y_p;
                        double sh_dist_p = hypot_py(sh_dx_p, sh_dy_p);
                        double sh_sx_p = orig_x_p, sh_sy_p = orig_y_p;
                        if (sh_dist_p > 4.8) {
                            double sh_sc_p = 4.8 / sh_dist_p;
                            sh_sx_p = px_p - sh_dx_p * sh_sc_p;
                            sh_sy_p = py_p - sh_dy_p * sh_sc_p;
                        }
                        double sbx = 0.0, sby = 0.0;
                        dash_capsule_end_cpp(sh_sx_p, sh_sy_p, px_p, py_p, 1.2, 6.0, sbx, sby);
                        double w_lim = in->w_sa_dash_c_m + 1e-9;
                        for (auto& se : shades_p) {
                            if (se.v <= t_p + 1e-9) {
                                in_r.clear();
                                for (int i = 0; i < n_tmpl; ++i) {
                                    if (enemies[i].hp > 1e-9 && point_to_segment_dist_cpp(enemies[i].x, enemies[i].y, sh_sx_p, sh_sy_p, sbx, sby) <= w_lim) {
                                        in_r.push_back(i);
                                    }
                                }
                                if (in_r.empty()) break;
                                se.v = t_p + in->shade_dash_dt_clear;
                                for (int ei : in_r) {
                                    auto& e = enemies[ei];
                                    for (int hi = 0; hi < 2; ++hi) {
                                        if (e.hp <= 1e-9) break;
                                        apply_dmg(e, sh_d, 2, (!in->has_ele_focus) ? sh_c : 0.0, sw_frz);
                                    }
                                }
                            }
                        }
                    }
                    if (in->herald_mode == 3 && hot_bolts_p > 0 && in->camp_hot_hit > 0.0) {
                        int bf = std::min(hot_bolts_p, n_h_p);
                        hot_bolts_p -= bf;
                        for (int bi = 0; bi < bf; ++bi) {
                            int hi = find_max_hp(false, 0.0, 0.0);
                            if (hi < 0) break;
                            out->thunder_bolts += 1.0;
                            apply_dmg(enemies[hi], in->camp_hot_hit, 4, 0.0, in->camp_frz_mult);
                        }
                    }
                    if (in->use_ee && in->cl_ee_hit > 0.0 && t_p >= ee_ready_p - 1e-9) {
                        double p_cr = 1.0 - pow_small_int(1.0 - in->ce_clear_crit, n_h_p);
                        if (p_cr > 0.0) {
                            if (m_p >= in->ee_cost) {
                                m_p -= in->ee_cost * p_cr;
                                if (m_p < min_m_p) min_m_p = m_p;
                                spend_p += in->ee_cost * p_cr;
                                ++out->paid[3];
                                ee_ready_p = t_p + in->ee_cd_s;
                                for (int i = 0; i < n_tmpl; ++i) {
                                    if (enemies[i].hp > 1e-9 && hypot_py(enemies[i].x - px_p, enemies[i].y - py_p) <= in->r_ee_c_m + 1e-9) {
                                        apply_dmg(enemies[i], p_cr * in->cl_ee_hit, 5, 0.0, in->camp_frz_mult);
                                    }
                                }
                            } else {
                                ++oom_p;
                                ++out->failed[3];
                            }
                        }
                    }
                    camp_leech_push(leech_p, t_p, h_b, p_b, in->hit_ch_clear, in->leech_frac, in->leech_amt_m, in->leech_hit_cap, in->leech_res_mod);
                    resolve_gh(t_p);
                } else {
                    ++oom_p;
                    ++out->failed[2];
                    c_idx_p = 0;
                }
                adv_p(dt_sw, &enemies);
                int alive_after = 0;
                for (int i = 0; i < n_tmpl; ++i) if (enemies[i].hp > 1e-9) ++alive_after;
                if (alive_after < alive_before && can_reset_shroud_cpp(shroud_uses_p, in_stealth_p, in->reset_mode, is_amb_p)) {
                    shroud_uses_p = 1; shroud_rech_p = 0.0; ++out->shroud_resets;
                }
                if (alive_after == 0) break;
            }
        }

        bool any_her = false, any_nr_sh = false, any_gr = false, any_sec = false, any_fail = false;
        for (int i = 0; i < n_tmpl; ++i) {
            const auto& e = enemies[i];
            if (e.herald_damaged) any_her = true;
            if ((e.rarity == 0 || e.rarity == 1) && e.frozen && (e.killed_by == 1 || e.killed_by == 2 || e.killed_by == 3)) any_nr_sh = true;
            if (e.grasp_damaged) any_gr = true;
            if (e.grasp_damaged || e.herald_damaged) any_sec = true;
            if (e.hp > 1e-6) any_fail = true;
        }
        if (any_her) ++out->packs_with_herald_damage;
        if (any_nr_sh) ++out->packs_with_non_rare_shatter;
        if (any_gr) ++out->grasp_packs;
        if (any_sec) ++out->secondary_packs;
        if (any_fail) ++out->packs_failed;
        prev_rem_p = pack_remnants;
    }

    out->time_s = t_p;
    out->dps = tot_hp_all / std::max(0.5, t_p);
    out->min_mana_pct = 100.0 * min_m_p / std::max(1.0, in->mana);
    out->oom = oom_p;
    out->spend = spend_p;
    out->leech_tot = leech_tot_p;
}

// --- 3. Endgame pack-TTK clear sim (`_run_pack_ttk_clear_sim`, roll_rng=None) ---
struct PackClearInput {
    int32_t n_tmpl;
    int32_t tmpl_cap;
    int32_t max_pack_swings;
    int32_t clear_mode;   // 0=sa, 1=bon
    int32_t herald_mode;  // 0=none, 1=ice, 2=ash, 3=thunder, 4=blood
    int32_t reset_mode;   // 0=break_on_use, 1=non_ambush_only, 2=never
    int32_t record_shared_ledgers;
    int32_t ho_chayula_active;
    int32_t ring_polcirkeln;
    int32_t has_wither_disint;
    int32_t compensated_sum;

    double coord_scale;
    double entry_dist_m;
    double hp_scale;
    double freeze_threshold_scale;
    double pack_total_hp;
    double cl_mon_life;
    double cl_ail_th;
    double cl_poise_th;
    double melee_reach_m;
    double player_base_move_mps;
    double shade_echo_delay_s;
    double remnant_max_collect;
    double remnant_pickup_rate;
    double clear_travel_dt;
    double clear_shroud_dt;

    // Mechanics constants
    double freeze_dmg_scale;
    double chill_eff_frac;
    double chill_min_mag;
    double shock_chance_mult_c;
    double leech_hit_cap;
    double leech_res_mod;
    double base_mana_regen_pct_per_s;
    double chill_mag_mult;
    double shock_chance_mult;
    double cl_frz_mult_base;
    double conflux_ele_more;
    double fire_res_mult_clear;
    double clear_hit_chance;

    // Ledger
    double mana_max;
    double mreg_not_low_extra;
    double regen_mult_high;
    double regen_mult_low;
    double flask_rate_high;
    double flask_rate_low;
    double lav_base_mps;
    double flask_rec_inc_tot;
    double tot_mreg_pct;
    double keystone_mana_rec_mult;
    double leech_frac;
    double leech_amount_mult;
    double instant_leech_frac;
    int32_t has_celestial;

    double max_dark;
    double dark_eff_factor;
    double dark_more;
    double dark_tort_dmg_scale;
    int32_t shades_total;
    double shade_dur;
    double shroud_shade_dur;
    int32_t shroud_max_uses_cl;
    double shroud_cd;
    double shroud_cost;

    int32_t sa_has_lunaris;
    int32_t sa_can_ailment;
    int32_t has_crescendo2;
    int32_t player_low_life;
    int32_t bon_present;
    int32_t bon_can_ail;
    int32_t bon_has_ice_bite2;
    int32_t bon_has_execute2;
    int32_t bon_has_execute3;
    int32_t bon_has_momentum;
    double bon_frz_more;
    double bon_cost;
    double bon_dt_amb;
    double bon_dt_norm;
    double r_bon_amb_m;
    double r_bon_norm_m;
    double r_grasp_m;
    double bon_amb_1w_base, bon_amb_1w_ib_base, bon_amb_c_base, bon_amb_c_ib_base, bon_amb_p_base, bon_amb_l_base;
    double bon_norm_1, bon_norm_1_ib, bon_norm_c, bon_norm_c_ib, bon_norm_p, bon_norm_l;
    double bon_pc_amb, bon_pc_norm;
    double cl_grasp_hit_val, cl_grasp_hit_ib_val, cl_grasp_cold_val, cl_grasp_cold_ib_val;

    double sa_cost;
    double clear_sa_dt_nonfinal;
    double clear_sa_dt_final;
    double clear_shade_dt;
    double r_sa_m;
    double w_sa_dash_m;
    double anc_clear_mult;
    double clear_hit_amb, clear_phys_amb, clear_l_amb, clear_c_amb, clear_pc_amb;
    double clear_hit_norm, clear_phys_norm, clear_l_norm, clear_c_norm, clear_pc_norm;
    double clear_shade_hit, clear_shade_c;

    double base_bleed_chance;
    int32_t ambush_bleed_hands;

    int32_t use_ee;
    double ee_cost;
    double ee_cd_s;
    double ee_clear_hit;
    double r_ee_m;

    double herald_ice_hit, r_hoi_m;
    double hoa_overkill_frac_cl, r_hoa_m;
    double herald_thunder_hit, hot_bolts_per_kill;
    double herald_blood_base_hit, hob_blood_loss_frac, r_hob_m;
    double hoc_decay_per_hit, hoc_dmg_per_decay, r_hoc_m;

    double trampletoe_overkill_frac, trampletoe_radius_m;
    double shroud_volatile_hit, sa_volatile_hit, volatile_shades_radius_m;
    double frozen_spite_hit_frac, frozen_spite_radius_m;
    int32_t shroud_shades_volatile, sa_shades_volatile;

    const EnemyTemplate* tmpl;

    // P0/P1 Deep Skill & Public-Meta Clear Extensions
    int32_t stealth_blocked_by_minion;
    double wb_clear_cost;
    double wb_clear_dt;
    int32_t wb_clear_n_proj_norm;
    int32_t wb_clear_n_proj_amb;
    double wb_clear_hit_1;
    double r_wb_m;
    int32_t use_blade_vortex;
    double bv_clear_hit_1;
    double r_bv_m;
    double hoc_wrath_clear_dt;
    double necrolyte_decay_spread;
    int32_t coming_calamity_tri;
    double midnight_zenith_hit;
    double midnight_zenith_r_m;

    // CoEA / CoC Meta Comet clear fields
    int32_t meta_mode_id;
    double meta_energy_mult;
    double meta_comet_single_cost;
    double meta_comet_clear_hit;
    double meta_comet_radius_m;
    double meta_ignite_unmit_mult;
    double meta_clear_crit_chance;
    double meta_coc_crit_ratio;
    double meta_clear_light_frac;
    double meta_clear_fire_frac;
    double ignite_chance_mult_c;
    double ignite_chance_mult_cl;

    // Honest paid Blade Vortex clear channeling & Impale extraction parameters
    double bv_extract_dt;
    double bv_mana_per_s;
    double bv_max_hits;
    double r_bv_ext_m;
    int32_t bv_impales_per_blade;
    int32_t wb_impales_per_hit;

    // Oisin's Oath & Breachlord's Rift clear fields
    int32_t sa_oisins_oath;
    int32_t bon_oisins_oath;
    int32_t sa_breachlords_rift;
    int32_t bon_breachlords_rift;
    double fully_broken_dur_s;
    double fully_broken_taken_inc;
    double clear_ele_amb;
    double clear_ele_norm;
    double bon_amb_ele_base;
    double bon_amb_ele_ib_base;
    double bon_norm_ele;
    double bon_norm_ele_ib;
    double bon_amb_p_half_base;
    double bon_amb_p_unmit_base;
    double bon_norm_p_half;
    double bon_norm_p_unmit;
    double clear_phys_amb_half;
    double clear_phys_amb_unmit;
    double clear_phys_norm_half;
    double clear_phys_norm_unmit;
    double clear_shade_phys;
    double clear_shade_phys_half;
    double clear_shade_phys_unmit;
    double clear_shade_l;

    // Mana Remnants, charge-limited Ultimate Mana Flask, Mana on Kill, Blazing Critical, Ancestral Call II
    int32_t mr_active;
    double mr_gain_per_spawn;
    double mr_crit_cd_s;
    double mr_kill_chance;
    double mr_overflow_mult;
    int32_t reg_flask_active;
    double reg_flask_max_charges;
    double reg_flask_use_charges;
    double reg_flask_dur_s;
    double reg_flask_passive_cps;
    double reg_flask_mps;
    double flask_ch_gain_mult;
    double mana_on_kill_pct;
    int32_t shroud_blazing_crit;
    int32_t bon_blazing_crit;
    double shroud_crit_p;
    double blaz_tot_mult_amb;
    double blaz_cold_mult_amb;
    double blaz_tot_mult_norm;
    double blaz_cold_mult_norm;
    int32_t bon_has_ancestral_call2;
    double cl_grasp_hit_blaz_val;
    double cl_grasp_hit_ib_blaz_val;
    double cl_grasp_cold_blaz_val;
    double cl_grasp_cold_ib_blaz_val;
    double ee_clear_hit_blaz;
    double cl_freeze_dur_s;
    double cl_chill_dur_s;
    double cl_shock_dur_s;
    int32_t n_packs;
    double clear_shroud_dt_lo;
    double bon_dt_amb_lo;
    double bon_dt_norm_lo;
    double clear_sa_dt_nonfinal_lo;
    double clear_sa_dt_final_lo;
    double clear_shade_dt_lo;
    double wb_clear_dt_lo;
    double hoc_wrath_clear_dt_lo;
    double bon_2m_mult_amb;
    double bon_2m_mult_norm;
    double sa_2m_mult_amb;
    double sa_2m_mult_norm;
    double sa_2m_mult_shade;
    double bon_open_mult_amb;
    double bon_open_mult_norm;
    double grasp_open_mult;
    double sa_open_mult_amb;
    double sa_open_mult_norm;
    double sa_open_mult_shade;
    double hoi_open_mult;
    double hot_open_mult;
    double hob_open_mult;
    double ee_open_mult;
    double cl_shock_val_base;
    double cl_shock_val_crit;
    int32_t disable_fixed_point_exit;
    double clear_shade_amb_hit;
    double clear_shade_amb_c;
    double clear_shade_amb_l;
    double clear_shade_amb_phys;
    double clear_shade_amb_phys_half;
    double clear_shade_amb_phys_unmit;
    double sa_2m_mult_shade_amb;
    double sa_open_mult_shade_amb;
};

struct PackClearOutput {
    double t_end;
    double eff_dur;
    double act_dur;
    double cap_primary, cap_shade, cap_grasp, cap_herald, cap_ee, cap_extra, cap_vol_shades;
    double raw_primary, raw_shade, raw_grasp, raw_herald, raw_ee, raw_extra;
    double m_mana_spend;
    double m_surviving_hp_frac_sum;
    double m_remnants_collected_sum;
    double ambush_dmg_sample;
    double ambush_dark_sample;
    double least_ambush_mult;  // -1.0 if inf
    int32_t m_packs_cleared;
    int32_t m_whites_killed;
    int32_t m_magics_killed;
    int32_t m_rares_killed;
    int32_t m_swings_sum;
    int32_t m_earned_grasp_sum;
    int32_t m_grasp_overlap_hits_sum;
    int32_t m_shade_echoes_fired;
    int32_t m_shade_echoes_skipped_dead;
    int32_t m_shroud_casts;
    int32_t m_shroud_resets;
    int32_t m_momentum_procs;
    int32_t packs_with_secondary_damage;
    int32_t trampletoe_procs;
    int32_t volatile_shades_procs;
    int32_t frozen_spite_procs;

    // ice_events
    int32_t freezes_before_kill;
    int32_t freezes_on_kill;
    int32_t non_herald_shatters;
    int32_t packs_with_non_rare_shatter;
    int32_t white_shatters;
    int32_t magic_shatters;
    int32_t rare_shatters;
    int32_t damaging_ice_explosions;
    int32_t ice_hits;
    int32_t ash_overkills;
    int32_t damaging_ash_explosions;
    int32_t ash_explosions;
    int32_t ash_hits;
    int32_t packs_with_herald_damage;
    double thunder_bolts;
    int32_t blood_explosions;
    int32_t damaging_blood_explosions;
    int32_t blood_hits;
    int32_t chayula_explosions;
    int32_t damaging_chayula_explosions;
    int32_t chayula_hits;
    double chayula_decay_consumed;
    int32_t packs_with_chayula_damage;

    // Shared ledger deltas (when record_shared_ledgers=1)
    int32_t paid_delta[4];    // shroud_clear, blade_of_night_clear, shadow_assault_clear, elemental_expression_clear
    int32_t failed_delta[4];
    double spend_delta[4];
    uint32_t spend_touched;

    // Final ledger state
    double ml_pool_max, ml_cur, ml_start_pool, ml_min_pool;
    int32_t ml_oom_events;
    double ml_total_spent, ml_total_drain_deficit, ml_total_regen_effective;
    double ml_total_leech_effective, ml_total_instant_leech, ml_total_recoup_effective;
    double ml_total_on_hit_effective, ml_total_flask_effective;
    int32_t meta_comet_clear_procs;
    double cap_meta_comet;
    int32_t bv_blades_created;
    double cap_bv_clear;
    double m_chakra_time;
    double m_chakra_tot_time;
};

void inv_run_pack_clear_sim(const PackClearInput* in, PackClearOutput* out) {
    if (!in || !out) return;
    std::memset(out, 0, sizeof(*out));
    const int tmpl_cap = (in->tmpl && in->tmpl_cap > 0) ? in->tmpl_cap : 0;
    const int n_tmpl = (in->n_tmpl > 0) ? std::min(in->n_tmpl, tmpl_cap) : 0;
    const bool comp_sum = in->compensated_sum != 0;
    const bool has_mana_leech = in->leech_frac > 0.0;
    const double mana_low_thresh = 0.35 * in->mana_max;

    LeechLedgerCpp ml;
    ml.pool_max = std::max(1.0, in->mana_max);
    ml.cur = ml.pool_max;
    ml.start_pool = ml.pool_max;
    ml.min_pool = ml.pool_max;
    ml.pct_regen_per_s = in->base_mana_regen_pct_per_s;
    ml.regen_rate_mult = std::max(0.0, in->regen_mult_high);
    ml.recovery_rate_mult = std::max(0.0, in->keystone_mana_rec_mult);
    ml.flask_rate_s = compute_laviangas_cpp(
        in->lav_base_mps, in->flask_rec_inc_tot, in->tot_mreg_pct, in->has_celestial != 0, ml.recovery_rate_mult
    );
    ml.leech_pct = std::max(0.0, in->leech_frac);
    ml.leech_amount_mult = std::max(0.0, in->leech_amount_mult);
    ml.instant_leech_frac = std::clamp(in->instant_leech_frac, 0.0, 1.0);
    ml.leech_hit_cap = in->leech_hit_cap;
    ml.leech_res_mod = in->leech_res_mod;

    double cl_mana_overflow = 0.0;
    double cl_reg_flask_charges = in->reg_flask_active ? in->reg_flask_max_charges : 0.0;
    double cl_reg_flask_until_t = -1.0;
    std::vector<TimeVal> cl_mr_cd_events;
    EvQueue<TimeVal> cl_blazing_events;
    double bon_ancestral_ready_t = 0.0;
    const bool has_blazing_crit_clear = (in->shroud_blazing_crit != 0) || (in->bon_blazing_crit != 0);
    const int n_packs_run = (in->n_packs > 0) ? in->n_packs : 60;
    const double cl_shock_val_base = (in->cl_shock_val_base > 0.0) ? in->cl_shock_val_base : 0.20;
    const double cl_shock_val_crit = (in->cl_shock_val_crit > 0.0) ? in->cl_shock_val_crit : cl_shock_val_base;
    const double clear_shroud_dt_lo = (in->clear_shroud_dt_lo > 0.0) ? in->clear_shroud_dt_lo : in->clear_shroud_dt;
    const double bon_dt_amb_lo = (in->bon_dt_amb_lo > 0.0) ? in->bon_dt_amb_lo : in->bon_dt_amb;
    const double bon_dt_norm_lo = (in->bon_dt_norm_lo > 0.0) ? in->bon_dt_norm_lo : in->bon_dt_norm;
    const double clear_sa_dt_nonfinal_lo = (in->clear_sa_dt_nonfinal_lo > 0.0) ? in->clear_sa_dt_nonfinal_lo : in->clear_sa_dt_nonfinal;
    const double clear_sa_dt_final_lo = (in->clear_sa_dt_final_lo > 0.0) ? in->clear_sa_dt_final_lo : in->clear_sa_dt_final;
    const double clear_shade_dt_lo = (in->clear_shade_dt_lo > 0.0) ? in->clear_shade_dt_lo : in->clear_shade_dt;
    const double wb_clear_dt_lo = (in->wb_clear_dt_lo > 0.0) ? in->wb_clear_dt_lo : in->wb_clear_dt;
    const double hoc_wrath_clear_dt_lo = (in->hoc_wrath_clear_dt_lo > 0.0) ? in->hoc_wrath_clear_dt_lo : in->hoc_wrath_clear_dt;
    const double bon_2m_mult_amb = (in->bon_2m_mult_amb > 0.0) ? in->bon_2m_mult_amb : 1.0;
    const double bon_2m_mult_norm = (in->bon_2m_mult_norm > 0.0) ? in->bon_2m_mult_norm : 1.0;
    const double sa_2m_mult_amb = (in->sa_2m_mult_amb > 0.0) ? in->sa_2m_mult_amb : 1.0;
    const double sa_2m_mult_norm = (in->sa_2m_mult_norm > 0.0) ? in->sa_2m_mult_norm : 1.0;
    const double sa_2m_mult_shade = (in->sa_2m_mult_shade > 0.0) ? in->sa_2m_mult_shade : 1.0;
    const double sa_2m_mult_shade_amb = (in->sa_2m_mult_shade_amb > 0.0) ? in->sa_2m_mult_shade_amb : 1.0;
    const double bon_open_mult_amb = (in->bon_open_mult_amb > 0.0) ? in->bon_open_mult_amb : 1.0;
    const double bon_open_mult_norm = (in->bon_open_mult_norm > 0.0) ? in->bon_open_mult_norm : 1.0;
    const double grasp_open_mult = (in->grasp_open_mult > 0.0) ? in->grasp_open_mult : 1.0;
    const double sa_open_mult_amb = (in->sa_open_mult_amb > 0.0) ? in->sa_open_mult_amb : 1.0;
    const double sa_open_mult_norm = (in->sa_open_mult_norm > 0.0) ? in->sa_open_mult_norm : 1.0;
    const double sa_open_mult_shade = (in->sa_open_mult_shade > 0.0) ? in->sa_open_mult_shade : 1.0;
    const double sa_open_mult_shade_amb = (in->sa_open_mult_shade_amb > 0.0) ? in->sa_open_mult_shade_amb : 1.0;
    const double hoi_open_mult = (in->hoi_open_mult > 0.0) ? in->hoi_open_mult : 1.0;
    const double hot_open_mult = (in->hot_open_mult > 0.0) ? in->hot_open_mult : 1.0;
    const double hob_open_mult = (in->hob_open_mult > 0.0) ? in->hob_open_mult : 1.0;
    const double ee_open_mult = (in->ee_open_mult > 0.0) ? in->ee_open_mult : 1.0;

    auto is_opening_blow = [](const CampEnemy& e) -> bool {
        double thr = (e.rarity == 2) ? 0.90 : ((e.rarity == 1) ? 0.80 : ((e.rarity == 3) ? 0.95 : 0.65));
        return e.hp >= thr * e.max_hp - 1e-9;
    };
    auto cl_not_low_mana = [&]() -> bool {
        return (ml.cur + cl_mana_overflow) > mana_low_thresh;
    };
    auto step_cl_mr_cd = [&](double now_t, double p_trig_in) -> double {
        if (!cl_mr_cd_events.empty()) {
            double cutoff = now_t + 1e-9;
            size_t w = 0;
            for (size_t r = 0; r < cl_mr_cd_events.size(); ++r) {
                if (cl_mr_cd_events[r].t > cutoff) {
                    if (w != r) cl_mr_cd_events[w] = cl_mr_cd_events[r];
                    ++w;
                }
            }
            cl_mr_cd_events.resize(w);
        }
        double p_busy = float_sum(
            cl_mr_cd_events.begin(), cl_mr_cd_events.end(), [](const TimeVal& x) { return x.v; }, comp_sum
        );
        double p_ready = std::max(0.0, 1.0 - p_busy);
        double p_trig = p_ready * std::clamp(p_trig_in, 0.0, 1.0);
        if (p_trig > 0.0) {
            cl_mr_cd_events.push_back({now_t + in->mr_crit_cd_s, p_trig});
        }
        return p_trig;
    };

    auto p_cl_blazing = [&](double now_t) -> double {
        while (!cl_blazing_events.empty() && cl_blazing_events.front().t <= now_t + 1e-9) {
            cl_blazing_events.drop_front(1);
        }
        if (cl_blazing_events.empty()) return 0.0;
        double p_none = 1.0;
        const TimeVal* d = cl_blazing_events.data();
        size_t n = cl_blazing_events.size();
        for (size_t i = 0; i < n; ++i) {
            if (d[i].t > now_t + 1e-9) p_none *= (1.0 - d[i].v);
        }
        return std::clamp(1.0 - p_none, 0.0, 1.0);
    };

    auto adv_m = [&](double t_s) {
        if (t_s <= ml.now_t + 1e-12) return;
        while (ml.now_t < t_s - 1e-12) {
            double t_seg = t_s;
            if (in->reg_flask_active && cl_reg_flask_until_t > ml.now_t + 1e-12 && cl_reg_flask_until_t < t_seg) {
                t_seg = cl_reg_flask_until_t;
            }
            double dt_seg = t_seg - ml.now_t;
            double tot_m_cl = ml.cur + cl_mana_overflow;
            if (in->mreg_not_low_extra != 0.0) {
                if (tot_m_cl > mana_low_thresh) {
                    ml.regen_rate_mult = in->regen_mult_high;
                    if (!in->reg_flask_active) ml.flask_rate_s = in->flask_rate_high;
                } else {
                    ml.regen_rate_mult = in->regen_mult_low;
                    if (!in->reg_flask_active) ml.flask_rate_s = in->flask_rate_low;
                }
            }
            if (in->reg_flask_active) {
                bool flk_on = (cl_reg_flask_until_t > ml.now_t + 1e-12)
                           && (ml.cur < ml.pool_max - 1e-9)
                           && (cl_mana_overflow <= 1e-9);
                ml.flask_rate_s = flk_on ? in->reg_flask_mps : 0.0;
                cl_reg_flask_charges = std::min(in->reg_flask_max_charges, cl_reg_flask_charges + in->reg_flask_passive_cps * dt_seg);
            }
            ml.advance_to(t_seg);
            if (in->reg_flask_active && ml.cur >= ml.pool_max - 1e-9) {
                cl_reg_flask_until_t = -1.0;
            }
        }
    };
    auto maybe_drink_cl_flask = [&](double t_s, double pending_cost) {
        if (!in->reg_flask_active) return;
        if (cl_reg_flask_until_t > t_s + 1e-9) return;
        if (cl_reg_flask_charges < in->reg_flask_use_charges - 1e-9) return;
        double tot_m = ml.cur + cl_mana_overflow;
        if (tot_m < 0.65 * ml.pool_max || (pending_cost > 0.0 && tot_m < pending_cost + 0.15 * ml.pool_max)) {
            cl_reg_flask_charges -= in->reg_flask_use_charges;
            cl_reg_flask_until_t = t_s + in->reg_flask_dur_s;
        }
    };
    auto gain_cl_mana_remnant = [&](double t_s, double gain) {
        if (gain <= 0.0) return;
        adv_m(t_s);
        double pmax = ml.pool_max;
        double to_base = std::min(std::max(0.0, pmax - ml.cur), gain);
        ml.cur += to_base;
        if (ml.cur >= pmax - 1e-9) {
            ml.cur = pmax;
            cl_reg_flask_until_t = -1.0;
            if (!ml.vaal_pact) ml.leeches.clear();
        }
        double rem = gain - to_base;
        double ovf_cap = (in->mr_overflow_mult - 1.0) * pmax;
        cl_mana_overflow = std::min(ovf_cap, cl_mana_overflow + rem);
    };
    auto gain_cl_mana_on_kill = [&](double t_s, double gain) {
        if (gain <= 0.0) return;
        adv_m(t_s);
        double pmax = ml.pool_max;
        double to_base = std::min(std::max(0.0, pmax - ml.cur), gain);
        ml.cur += to_base;
        if (ml.cur >= pmax - 1e-9) {
            ml.cur = pmax;
            cl_reg_flask_until_t = -1.0;
            if (!ml.vaal_pact) ml.leeches.clear();
        }
    };
    auto spend_m = [&](double t_s, double cost) -> bool {
        adv_m(t_s);
        double c = std::max(0.0, cost);
        double tot_avail = ml.cur + cl_mana_overflow;
        if (tot_avail < c - 1e-9) {
            maybe_drink_cl_flask(t_s, c);
            ++ml.oom_events;
            ml.total_drain_deficit += std::max(0.0, c - tot_avail);
            if (ml.cur < ml.min_pool) ml.min_pool = ml.cur;
            return false;
        }
        double used_ovf = std::min(cl_mana_overflow, c);
        cl_mana_overflow -= used_ovf;
        double rem = c - used_ovf;
        bool ok = true;
        if (rem > 1e-12) {
            ml.total_spent += used_ovf;
            ok = ml.raw_spend(t_s, rem);
        } else {
            ml.total_spent += used_ovf;
            if (ml.cur < ml.min_pool) ml.min_pool = ml.cur;
            ok = true;
        }
        maybe_drink_cl_flask(t_s, 0.0);
        return ok;
    };

    double t_cur = 0.0;
    double dark_cur = in->max_dark;
    std::vector<ShadeEntry> shades_cur;
    std::vector<double> bv_blades_dur;
    double bv_last_created_t = -1e9;
    std::vector<TimeVal> ee_ev_cur;
    EvQueue<TimeVal> rec_nc;
    rec_nc.push_back({0.0, 0.0});
    double hot_bolts_rem = 0.0;
    double ib_until_t = -1.0;
    int prev_remnants = 0;
    int shroud_uses_cl = in->shroud_max_uses_cl;
    double shroud_rech_cl = 0.0;
    bool in_stealth_cl = false;
    double clear_meta_energy = 0.0;
    double m_cap_herald_chayula = 0.0;
    double ambush_dmg_sample = 0.0;
    double ambush_dark_sample = in->dark_more;
    double least_ambush_mult = INFINITY;

    auto adv_shroud_cd = [&](double dt_s) {
        if (dt_s <= 0.0 || in_stealth_cl || shroud_uses_cl >= in->shroud_max_uses_cl) return;
        shroud_rech_cl += dt_s;
        while (shroud_uses_cl < in->shroud_max_uses_cl && shroud_rech_cl >= in->shroud_cd - 1e-9) {
            shroud_rech_cl -= in->shroud_cd;
            ++shroud_uses_cl;
        }
        if (shroud_uses_cl >= in->shroud_max_uses_cl) shroud_rech_cl = 0.0;
    };
    auto maybe_reset_shroud = [&](bool is_amb, bool meas) {
        if (!can_reset_shroud_cpp(shroud_uses_cl, in_stealth_cl, in->reset_mode, is_amb)) return;
        shroud_uses_cl = 1; shroud_rech_cl = 0.0;
        if (meas) ++out->m_shroud_resets;
    };
    auto p_rc = [&](double now_t) -> double {
        double cutoff = now_t - 4.0 - 1e-9;
        if (!rec_nc.empty() && rec_nc.front().t < cutoff) {
            size_t i = 1, n = rec_nc.size();
            const TimeVal* d = rec_nc.data();
            while (i < n && d[i].t < cutoff) ++i;
            rec_nc.drop_front(i);
        }
        double p_none = 1.0;
        const TimeVal* d = rec_nc.data();
        size_t n = rec_nc.size();
        for (size_t i = 0; i < n; ++i) {
            p_none *= d[i].v;
            if (p_none <= 1e-12) return 1.0;
        }
        return std::clamp(1.0 - p_none, 0.0, 1.0);
    };
    // Decays Shades by `dt_s`, appending explosion hits of expired on-pack volatile Shades (in list order) to `expired`.
    auto decay_shades_into = [&](double dt_s, std::vector<double>& expired) {
        if (shades_cur.empty()) return;
        size_t w = 0;
        for (size_t i = 0; i < shades_cur.size(); ++i) {
            double rem = shades_cur[i].t - dt_s;
            if (rem > 1e-9) { shades_cur[w] = {rem, shades_cur[i].v, shades_cur[i].vol_hit, shades_cur[i].at_pack}; ++w; }
            else if (shades_cur[i].vol_hit > 0.0 && shades_cur[i].at_pack) { expired.push_back(shades_cur[i].vol_hit); }
        }
        shades_cur.resize(w);
    };
    std::vector<double> vol_scratch;
    auto decay_shades = [&](double dt_s) {
        vol_scratch.clear();
        decay_shades_into(dt_s, vol_scratch);
    };

    std::vector<CampEnemy> enemies(n_tmpl);
    std::vector<int> gq, newly_dead, in_r;
    double m_actual_time = 0.0, m_eff_time = 0.0;

    // Exact O(1) steady-state fixed-point early-exit (period P in 1..4 for pack_i >= 9, well past meas packs 2..5).
    // When all cross-pack state (relative to t_cur) matches an earlier post-pack snapshot within 1e-11 and oom_events
    // did not change, every remaining full period is mathematically identical and is extrapolated in O(1).
    struct PackFpSnap {
        int pack_i = -1;
        double t_cur = 0.0;
        double ml_cur = 0.0;
        double ml_lag = 0.0;
        double ml_regen_mult = 0.0;
        double ml_flask_rate = 0.0;
        double cl_mana_overflow = 0.0;
        double cl_reg_flask_charges = 0.0;
        double cl_reg_flask_rem = -1.0;
        double dark_cur = 0.0;
        int shroud_uses_cl = 0;
        double shroud_rech_cl = 0.0;
        bool in_stealth_cl = false;
        int prev_remnants = 0;
        double hot_bolts_rem = 0.0;
        double ib_rem = -1.0;
        double anc_rem = -1.0;
        double clear_meta_energy = 0.0;
        double bv_age = 100.0;
        std::vector<TimeVal> leeches_rel;
        std::vector<ShadeEntry> shades_rel;
        std::vector<double> bv_blades_dur;
        std::vector<TimeVal> ee_rel;
        std::vector<TimeVal> mr_rel;
        std::vector<TimeVal> blaz_rel;
        std::vector<TimeVal> rec_nc_rel;
        // Cumulative outputs for exact period-delta extrapolation
        int32_t oom_events = 0;
        double m_chakra_time = 0.0;
        double m_chakra_tot_time = 0.0;
        double m_mana_spend = 0.0;
        int32_t meta_comet_clear_procs = 0;
        int32_t bv_blades_created = 0;
        double ml_total_spent = 0.0;
        double ml_total_drain_deficit = 0.0;
        double ml_total_regen_effective = 0.0;
        double ml_total_leech_effective = 0.0;
        double ml_total_instant_leech = 0.0;
        double ml_total_recoup_effective = 0.0;
        double ml_total_on_hit_effective = 0.0;
        double ml_total_flask_effective = 0.0;
        int32_t paid_delta[4] = {0, 0, 0, 0};
        int32_t failed_delta[4] = {0, 0, 0, 0};
        double spend_delta[4] = {0.0, 0.0, 0.0, 0.0};
    };
    auto fp_eq_d = [](double a, double b) -> bool { return std::fabs(a - b) <= 1e-11; };
    auto fp_eq_tv = [&](const std::vector<TimeVal>& a, const std::vector<TimeVal>& b) -> bool {
        if (a.size() != b.size()) return false;
        for (size_t i = 0; i < a.size(); ++i) {
            if (!fp_eq_d(a[i].t, b[i].t) || !fp_eq_d(a[i].v, b[i].v)) return false;
        }
        return true;
    };
    auto fp_state_eq = [&](const PackFpSnap& a, const PackFpSnap& b) -> bool {
        if (a.shroud_uses_cl != b.shroud_uses_cl || a.in_stealth_cl != b.in_stealth_cl || a.prev_remnants != b.prev_remnants)
            return false;
        if (!fp_eq_d(a.ml_cur, b.ml_cur) || !fp_eq_d(a.ml_lag, b.ml_lag)
            || !fp_eq_d(a.ml_regen_mult, b.ml_regen_mult) || !fp_eq_d(a.ml_flask_rate, b.ml_flask_rate)
            || !fp_eq_d(a.cl_mana_overflow, b.cl_mana_overflow) || !fp_eq_d(a.cl_reg_flask_charges, b.cl_reg_flask_charges)
            || !fp_eq_d(a.cl_reg_flask_rem, b.cl_reg_flask_rem) || !fp_eq_d(a.dark_cur, b.dark_cur)
            || !fp_eq_d(a.shroud_rech_cl, b.shroud_rech_cl) || !fp_eq_d(a.hot_bolts_rem, b.hot_bolts_rem)
            || !fp_eq_d(a.ib_rem, b.ib_rem) || !fp_eq_d(a.anc_rem, b.anc_rem)
            || !fp_eq_d(a.clear_meta_energy, b.clear_meta_energy) || !fp_eq_d(a.bv_age, b.bv_age))
            return false;
        if (a.shades_rel.size() != b.shades_rel.size() || a.bv_blades_dur.size() != b.bv_blades_dur.size()) return false;
        for (size_t i = 0; i < a.shades_rel.size(); ++i) {
            if (!fp_eq_d(a.shades_rel[i].t, b.shades_rel[i].t)
                || !fp_eq_d(a.shades_rel[i].v, b.shades_rel[i].v)
                || !fp_eq_d(a.shades_rel[i].vol_hit, b.shades_rel[i].vol_hit)
                || a.shades_rel[i].at_pack != b.shades_rel[i].at_pack)
                return false;
        }
        for (size_t i = 0; i < a.bv_blades_dur.size(); ++i) {
            if (!fp_eq_d(a.bv_blades_dur[i], b.bv_blades_dur[i])) return false;
        }
        return fp_eq_tv(a.leeches_rel, b.leeches_rel) && fp_eq_tv(a.ee_rel, b.ee_rel)
            && fp_eq_tv(a.mr_rel, b.mr_rel) && fp_eq_tv(a.blaz_rel, b.blaz_rel)
            && fp_eq_tv(a.rec_nc_rel, b.rec_nc_rel);
    };
    std::vector<PackFpSnap> fp_snaps;
    fp_snaps.reserve(5);

    for (int pack_i = 0; pack_i < n_packs_run; ++pack_i) {
        if (in->freeze_threshold_scale > in->hp_scale) ib_until_t = -1.0;
        bool meas = (pack_i >= 2 && pack_i < 6);
        double herald_before = out->cap_herald;
        double hoc_before = m_cap_herald_chayula;
        double grasp_before = out->cap_grasp;
        double extra_before = out->cap_extra;
        double pack_start_t = t_cur;

        double rem_col = (in->clear_mode == 1 && prev_remnants > 0)
            ? std::min(in->remnant_max_collect, in->remnant_pickup_rate * static_cast<double>(prev_remnants))
            : 0.0;
        if (meas) out->m_remnants_collected_sum += rem_col;
        dark_cur = std::min(in->max_dark, dark_cur + 3.0 * rem_col + 3.0 * p_rc(t_cur) * in->clear_travel_dt);
        t_cur += in->clear_travel_dt;
        adv_m(t_cur);
        adv_shroud_cd(in->clear_travel_dt);
        decay_shades(in->clear_travel_dt);
        // Carried-over Shades remain at Pack N-1 until a Final Strike's Shade Dash teleports them onto Pack N.
        for (auto& se : shades_cur) se.at_pack = false;

        for (int i = 0; i < n_tmpl; ++i) {
            const auto& tm = in->tmpl[i];
            CampEnemy& e = enemies[i];
            e.rarity = tm.rarity;
            e.max_hp = tm.hp_m * in->cl_mon_life * in->hp_scale;
            e.hp = e.max_hp;
            e.ail_th = tm.ail_m * in->cl_ail_th;
            e.poise_th = tm.ail_m * in->cl_poise_th * in->freeze_threshold_scale;
            e.x = tm.px * in->coord_scale;
            e.y = tm.py * in->coord_scale;
            e.engulfed = e.grasp_exploded = e.frozen = e.chilled = false;
            e.freeze_until_t = e.chill_until_t = -1.0;
            e.shock_events.clear();
            e.shock_crit_events.clear();
            e.herald_processed = e.chayula_herald_processed = false;
            e.trampletoe_processed = e.frozen_spite_processed = false;
            e.killed_by = 0;
            e.cum_cold = e.freeze_buildup = e.shock_prob = e.shock_crit_prob = e.bleed_prob = e.blood_loss = e.decay = e.overkill = 0.0;
            e.impales = 0;
            e.ignites.clear();
            e.armour_broken_frac = 0.0;
            e.armour_break_until_t = -1.0;
            e.fully_broken_cl = false;
            e.fully_broken_until_t = -1.0;
        }

        double px_cur = 0.0, py_cur = -std::max(0.0, in->entry_dist_m);
        std::vector<double> pending_vol_shades;
        if (!in->stealth_blocked_by_minion && !in_stealth_cl && shroud_uses_cl >= 1) {
            bool sh_not_low = cl_not_low_mana();
            double sh_dt_cur = sh_not_low ? in->clear_shroud_dt : clear_shroud_dt_lo;
            if (spend_m(t_cur, in->shroud_cost)) {
                if (in->record_shared_ledgers) { ++out->paid_delta[0]; out->spend_delta[0] += in->shroud_cost; out->spend_touched |= 1u; }
                out->m_chakra_tot_time += sh_dt_cur;
                if (sh_not_low) out->m_chakra_time += sh_dt_cur;
                if (meas) {
                    out->m_mana_spend += in->shroud_cost;
                    ++out->m_shroud_casts;
                }
                --shroud_uses_cl;
                dark_cur = std::min(in->max_dark, dark_cur + 10.0 + 3.0 * p_rc(t_cur) * sh_dt_cur);
                t_cur += sh_dt_cur;
                adv_m(t_cur);
                adv_shroud_cd(sh_dt_cur);
                decay_shades_into(sh_dt_cur, pending_vol_shades);
                if ((in->clear_mode != 1 || in->shroud_shades_volatile) && in->shades_total > 0) {
                    if (static_cast<int32_t>(shades_cur.size()) >= in->shades_total) {
                        const auto ev = shades_cur.front();
                        shades_cur.erase(shades_cur.begin());
                        if (ev.vol_hit > 0.0 && ev.at_pack) pending_vol_shades.push_back(ev.vol_hit);
                    }
                    // `Shroud.txt:48-51`: Shroud creates the Shade at your previous location (off-pack, `at_pack = false`).
                    shades_cur.push_back({in->shroud_shade_dur, t_cur, in->shroud_shades_volatile ? in->shroud_volatile_hit : 0.0, false});
                }
                // `Shroud.txt:47-82`: Shroud creates its damaging Shade (2.5m radius) at your PREVIOUS location
                // (`shadow smoke bomb travel distance [45]` = 4.5m -> `(px_cur, py_cur - 4.5)`), NOT at dash destination!
                if (in->shroud_blazing_crit && in->shroud_crit_p > 0.0) {
                    bool hit_any_sh = false;
                    for (int oi = 0; oi < n_tmpl; ++oi) {
                        if (enemies[oi].hp > 1e-9 && hypot_py(enemies[oi].x - px_cur, enemies[oi].y - (py_cur - 4.5)) <= 2.5 + 1e-9) {
                            hit_any_sh = true;
                            break;
                        }
                    }
                    if (hit_any_sh) cl_blazing_events.push_back({t_cur + 5.0, in->shroud_crit_p});
                }
                in_stealth_cl = true;
            } else if (in->record_shared_ledgers) {
                ++out->failed_delta[0];
            }
        } else if (in->stealth_blocked_by_minion && in->clear_mode != 2) {
            const double close_dt = (in->stealth_blocked_by_minion >= 2)
                ? in->clear_shroud_dt
                : (3.0 / in->player_base_move_mps);
            dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * close_dt);
            t_cur += close_dt;
            adv_m(t_cur);
            adv_shroud_cd(close_dt);
            decay_shades_into(close_dt, pending_vol_shades);
        }

        int pack_remnants_dropped = 0, pack_swings = 0, combo_step = 0;

        auto expire_cl_ailments = [](CampEnemy& e, double now_t) {
            if (e.frozen && now_t >= e.freeze_until_t - 1e-9) {
                e.frozen = false;
                e.freeze_until_t = -1.0;
            }
            if (e.chilled && now_t >= e.chill_until_t - 1e-9) {
                e.chilled = false;
                e.chill_until_t = -1.0;
            }
            if (!e.shock_events.empty()) {
                size_t w = 0;
                double p_no_sh = 1.0;
                for (size_t i = 0; i < e.shock_events.size(); ++i) {
                    if (e.shock_events[i].t > now_t + 1e-9) {
                        if (w != i) e.shock_events[w] = e.shock_events[i];
                        p_no_sh *= (1.0 - e.shock_events[w].v);
                        ++w;
                    }
                }
                e.shock_events.resize(w);
                e.shock_prob = (w > 0) ? (1.0 - p_no_sh) : 0.0;
            }
            if (!e.shock_crit_events.empty()) {
                size_t wc = 0;
                double p_no_cr = 1.0;
                for (size_t i = 0; i < e.shock_crit_events.size(); ++i) {
                    if (e.shock_crit_events[i].t > now_t + 1e-9) {
                        if (wc != i) e.shock_crit_events[wc] = e.shock_crit_events[i];
                        p_no_cr *= (1.0 - e.shock_crit_events[wc].v);
                        ++wc;
                    }
                }
                e.shock_crit_events.resize(wc);
                e.shock_crit_prob = (wc > 0) ? (1.0 - p_no_cr) : 0.0;
            }
        };
        auto enemy_live_ele_ail_prob = [](const CampEnemy& e, double now_t) -> double {
            if ((e.frozen && now_t < e.freeze_until_t - 1e-9) || (e.chilled && now_t < e.chill_until_t - 1e-9)) {
                return 1.0;
            }
            for (const auto& ig : e.ignites) {
                if (ig.t + 5.0 > now_t + 1e-9) return 1.0;
            }
            if (!e.shock_events.empty()) {
                double p_no_sh = 1.0;
                bool any_sh = false;
                for (const auto& se : e.shock_events) {
                    if (se.t > now_t + 1e-9) {
                        p_no_sh *= (1.0 - se.v);
                        any_sh = true;
                    }
                }
                if (any_sh) return std::clamp(1.0 - p_no_sh, 0.0, 1.0);
            }
            return 0.0;
        };

        auto apply_dmg = [&](CampEnemy& e, double dmg, int src, double cold_part, double frz_mult, double now_t = -1.0) {
            if (dmg <= 0.0 || e.hp <= 1e-9) return;
            double t_ev = (now_t > ml.now_t) ? now_t : ml.now_t;
            expire_cl_ailments(e, t_ev);
            if (e.shock_prob > 0.0) {
                double sh_taken = 1.0
                    + e.shock_crit_prob * cl_shock_val_crit
                    + std::max(0.0, e.shock_prob - e.shock_crit_prob) * cl_shock_val_base;
                dmg *= sh_taken;
                if (cold_part > 0.0) cold_part *= sh_taken;
            }
            double applied = std::min(e.hp, dmg);
            e.hp -= applied;
            if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0 && (src == 1 || src == 2 || src == 3)) {
                e.decay += in->hoc_decay_per_hit;
            }
            bool was_frozen = e.frozen;
            if (cold_part > 0.0 && src != 4 && src != 7) {
                e.cum_cold += cold_part;
                e.freeze_buildup += freeze_buildup_frac_cpp(cold_part, e.poise_th, frz_mult, in->freeze_dmg_scale);
                if (!e.frozen && e.freeze_buildup >= 1.0 - 1e-9) {
                    if (meas) {
                        if (e.hp > 1e-9) ++out->freezes_before_kill;
                        else ++out->freezes_on_kill;
                    }
                    e.frozen = true;
                    e.freeze_until_t = t_ev + in->cl_freeze_dur_s;
                    e.freeze_buildup = 0.0;
                    bool clear_has_rift = (in->clear_mode == 1)
                        ? (in->bon_breachlords_rift != 0)
                        : ((in->clear_mode == 0) ? (in->sa_breachlords_rift != 0) : false);
                    if (clear_has_rift && (src == 1 || src == 2)) {
                        bool e_fb_now = e.fully_broken_cl && (t_ev < e.fully_broken_until_t - 1e-9);
                        if (!e_fb_now) {
                            if (e.fully_broken_cl) {
                                e.fully_broken_cl = false;
                                e.fully_broken_until_t = -1.0;
                            }
                            if (e.armour_broken_frac > 0.0 && t_ev >= e.armour_break_until_t - 1e-9) {
                                e.armour_broken_frac = 0.0;
                                e.armour_break_until_t = -1.0;
                            }
                            double rar_ab_m = (e.rarity == 0) ? 3.0 : ((e.rarity == 1) ? 2.0 : 1.0);
                            e.armour_broken_frac += 0.50 * rar_ab_m;
                            if (e.armour_broken_frac >= 1.0 - 1e-9) {
                                e.armour_broken_frac = 0.0;
                                e.armour_break_until_t = -1.0;
                                e.fully_broken_cl = true;
                                e.fully_broken_until_t = t_ev + in->fully_broken_dur_s;
                            } else {
                                e.armour_break_until_t = t_ev + in->fully_broken_dur_s;
                            }
                        }
                    }
                }
                if (chill_mag_cpp(cold_part, e.ail_th * in->freeze_threshold_scale, in->chill_mag_mult, in->chill_eff_frac, in->chill_min_mag) > 0.0) {
                    e.chilled = true;
                    e.chill_until_t = std::max(e.chill_until_t, t_ev + in->cl_chill_dur_s);
                }
            }
            if (in->meta_mode_id != 0 && (src == 1 || src == 5)) {
                const double e_pow = (e.rarity == 2) ? 5.0 : ((e.rarity == 1) ? 2.0 : 1.0);
                const bool can_ail_cl = (src == 5) ? true : ((in->clear_mode == 1) ? (in->bon_can_ail != 0) : (in->sa_can_ailment != 0));
                if (in->meta_mode_id == 1) {
                    if (!was_frozen && e.frozen) {
                        clear_meta_energy += 10.0 * e_pow * in->meta_energy_mult;
                    }
                    if (can_ail_cl && in->meta_clear_light_frac > 0.0 && e.ail_th > 0.0) {
                        const double l_h = dmg * in->meta_clear_light_frac;
                        const double p_sh = shock_chance_cpp(l_h, e.ail_th, in->shock_chance_mult, in->shock_chance_mult_c);
                        clear_meta_energy += p_sh * e_pow * in->meta_energy_mult;
                    }
                    if (can_ail_cl && in->meta_clear_fire_frac > 0.0 && e.ail_th > 0.0) {
                        const double f_h = dmg * in->meta_clear_fire_frac;
                        const double p_ig = std::min(1.0, in->ignite_chance_mult_c * (f_h / e.ail_th) * in->ignite_chance_mult_cl);
                        const double ign_e = std::min(e_pow * (f_h * in->meta_ignite_unmit_mult) / e.ail_th, e_pow);
                        clear_meta_energy += p_ig * ign_e * in->meta_energy_mult;
                    }
                } else if (in->meta_mode_id == 2 && e.ail_th > 0.0 && in->meta_clear_crit_chance > 0.0) {
                    const double cr_e = std::min(e_pow * (dmg * in->meta_coc_crit_ratio) / e.ail_th, e_pow);
                    clear_meta_energy += in->meta_clear_crit_chance * cr_e * in->meta_energy_mult;
                }
            }
            if (meas) {
                if (src == 1) { out->cap_primary += applied; out->raw_primary += dmg; }
                else if (src == 2) { out->cap_shade += applied; out->raw_shade += dmg; }
                else if (src == 3) { out->cap_grasp += applied; out->raw_grasp += dmg; }
                else if (src == 4) { out->cap_herald += applied; out->raw_herald += dmg; }
                else if (src == 5) { out->cap_ee += applied; out->raw_ee += dmg; }
                else if (src == 7) { out->cap_extra += applied; out->raw_extra += dmg; }
            }
            if (e.hp <= 1e-9) {
                e.hp = 0.0;
                double ok = dmg - applied;
                if (ok > e.overkill) e.overkill = ok;
                e.killed_by = src;
                if (src == 4) { e.herald_processed = true; e.chayula_herald_processed = true; }
                double t_kill = t_ev;
                if (in->mana_on_kill_pct > 0.0) {
                    gain_cl_mana_on_kill(t_kill, in->mana_max * (in->mana_on_kill_pct / 100.0));
                }
                if (in->mr_active && in->mr_gain_per_spawn > 0.0) {
                    double p_ele_dead = enemy_live_ele_ail_prob(e, t_kill);
                    if (p_ele_dead > 1e-9) {
                        gain_cl_mana_remnant(t_kill, in->mr_kill_chance * p_ele_dead * in->mr_gain_per_spawn);
                    }
                }
                if (in->reg_flask_active) {
                    double ch_kill = (e.rarity == 2) ? 10.0 : ((e.rarity == 1) ? 2.0 : 0.5);
                    cl_reg_flask_charges = std::min(in->reg_flask_max_charges, cl_reg_flask_charges + ch_kill * in->flask_ch_gain_mult);
                }
            }
        };

        auto trigger_vol_shade = [&](double v_hit) {
            if (v_hit <= 0.0) return;
            {
                bool hit_any = false;
                for (int oi = 0; oi < n_tmpl; ++oi) {
                    auto& o = enemies[oi];
                    if (o.hp <= 1e-9) continue;
                    if (hypot_py(o.x - px_cur, o.y - py_cur) <= in->volatile_shades_radius_m + 1e-9) {
                        if (!hit_any) {
                            if (meas) ++out->volatile_shades_procs;
                            hit_any = true;
                        }
                        double before_hp = o.hp;
                        apply_dmg(o, v_hit, 7, 0.0, in->cl_frz_mult_base);
                        if (meas) out->cap_vol_shades += (before_hp - o.hp);
                    }
                }
            }
        };
        auto trigger_vol_shades = [&](const std::vector<double>& hits) {
            for (double v_hit : hits) trigger_vol_shade(v_hit);
        };
        auto decay_and_trigger = [&](double dt_s) {
            vol_scratch.clear();
            decay_shades_into(dt_s, vol_scratch);
            trigger_vol_shades(vol_scratch);
        };
        if (!pending_vol_shades.empty()) {
            trigger_vol_shades(pending_vol_shades);
            pending_vol_shades.clear();
        }

        struct PendingFS {
            double det_t;
            double x;
            double y;
            double dmg;
        };
        std::vector<PendingFS> pending_fs;
        pending_fs.reserve(n_tmpl);

        auto tick_ash = [&](double st, double en) {
            if (in->herald_mode == 2 && !in->has_wither_disint) {
                for (int i = 0; i < n_tmpl; ++i) {
                    if (enemies[i].hp > 1e-9 && !enemies[i].ignites.empty()) {
                        apply_dmg(enemies[i], ignite_dmg_interval_cpp(enemies[i].ignites, st, en, comp_sum), 4, 0.0, in->cl_frz_mult_base);
                    }
                }
            }
            if (!pending_fs.empty()) {
                // Frozen_Spite.txt:48-55: 3 Ice Fragments detonate after 1.5s delay in 1.5m radius (cannot Freeze).
                size_t keep_n = 0;
                for (size_t fi = 0; fi < pending_fs.size(); ++fi) {
                    const PendingFS pf = pending_fs[fi];
                    if (pf.det_t <= en + 1e-9) {
                        int frags_hit = 0;
                        for (int oi = 0; oi < n_tmpl && frags_hit < 3; ++oi) {
                            auto& o = enemies[oi];
                            if (o.hp <= 1e-9) continue;
                            if (hypot_py(o.x - pf.x, o.y - pf.y) <= in->frozen_spite_radius_m + 1e-9) {
                                if (frags_hit == 0 && meas) ++out->frozen_spite_procs;
                                ++frags_hit;
                                apply_dmg(o, pf.dmg, 7, 0.0, in->cl_frz_mult_base);
                            }
                        }
                    } else {
                        pending_fs[keep_n++] = pf;
                    }
                }
                pending_fs.resize(keep_n);
            }
        };

        auto resolve_gh = [&](double now_t) {
            if (in->clear_mode == 1) {
                gq.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    auto& e = enemies[i];
                    if (e.engulfed && !e.grasp_exploded) {
                        bool is_d = e.hp <= 1e-9;
                        bool is_f = in->bon_can_ail && e.frozen && (is_d || now_t < e.freeze_until_t - 1e-9);
                        if (is_f && in->bon_has_ice_bite2) ib_until_t = std::max(ib_until_t, now_t + 6.0);
                        if (is_d || is_f) { e.grasp_exploded = true; gq.push_back(i); }
                    }
                }
                for (size_t qi = 0; qi < gq.size(); ++qi) {
                    int si = gq[qi];
                    ++pack_remnants_dropped;
                    if (meas) ++out->m_earned_grasp_sum;
                    bool buffed = in->bon_has_ice_bite2 && now_t <= ib_until_t;
                    double g_hit = buffed ? in->cl_grasp_hit_ib_val : in->cl_grasp_hit_val;
                    double g_cold = buffed ? in->cl_grasp_cold_ib_val : in->cl_grasp_cold_val;
                    if (has_blazing_crit_clear) {
                        double pb_g = p_cl_blazing(now_t);
                        if (pb_g > 1e-9) {
                            double gh_b = buffed ? in->cl_grasp_hit_ib_blaz_val : in->cl_grasp_hit_blaz_val;
                            double gc_b = buffed ? in->cl_grasp_cold_ib_blaz_val : in->cl_grasp_cold_blaz_val;
                            g_hit = (1.0 - pb_g) * g_hit + pb_g * gh_b;
                            g_cold = (1.0 - pb_g) * g_cold + pb_g * gc_b;
                        }
                    }
                    if (in->freeze_threshold_scale > 1.0 && in->herald_mode == 1) {
                        g_hit -= g_cold - g_cold / in->conflux_ele_more;
                        g_cold /= in->conflux_ele_more;
                    }
                    for (int oi = 0; oi < n_tmpl; ++oi) {
                        if (oi == si || enemies[oi].hp <= 1e-9) continue;
                        auto& o = enemies[oi];
                        if (hypot_py(o.x - enemies[si].x, o.y - enemies[si].y) <= in->r_grasp_m + 1e-9) {
                            double g_ex3 = ((in->bon_has_execute3 && in->player_low_life) ? 1.30 : 1.0)
                                         * ((in->bon_has_execute3 && o.hp <= 0.35 * o.max_hp + 1e-9) ? 1.30 : 1.0);
                            double g_ob = is_opening_blow(o) ? grasp_open_mult : 1.0;
                            double eff_g = ((in->bon_has_execute2 && o.hp <= 0.35 * o.max_hp + 1e-9) ? (g_hit * 1.50) : (g_hit * g_ex3)) * g_ob;
                            if (meas) ++out->m_grasp_overlap_hits_sum;
                            apply_dmg(o, eff_g, 3, in->bon_can_ail ? (g_cold * eff_g / std::max(1e-9, g_hit)) : 0.0, in->cl_frz_mult_base * in->bon_frz_more, now_t);
                            if (o.engulfed && !o.grasp_exploded) {
                                bool od = o.hp <= 1e-9;
                                bool of = in->bon_can_ail && o.frozen && (od || now_t < o.freeze_until_t - 1e-9);
                                if (of && in->bon_has_ice_bite2) ib_until_t = std::max(ib_until_t, now_t + 6.0);
                                if (od || of) { o.grasp_exploded = true; gq.push_back(oi); }
                            }
                        }
                    }
                }
            }
            if (in->herald_mode != 0 || in->coming_calamity_tri) {
                newly_dead.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    const auto& e = enemies[i];
                    if (e.hp <= 1e-9 && !e.herald_processed && e.killed_by != 4) newly_dead.push_back(i);
                }
                for (int di : newly_dead) {
                    auto& de = enemies[di];
                    de.herald_processed = true;
                    if ((in->herald_mode == 1 || in->coming_calamity_tri) && in->herald_ice_hit > 0.0) {
                        if (de.frozen || (in->ring_polcirkeln && de.chilled)) {
                            bool hit_any = false;
                            for (int oi = 0; oi < n_tmpl; ++oi) {
                                auto& o = enemies[oi];
                                if (o.hp <= 1e-9) continue;
                                if (hypot_py(o.x - de.x, o.y - de.y) <= in->r_hoi_m + 1e-9) {
                                    if (meas) {
                                        ++out->ice_hits;
                                        if (!hit_any) { ++out->damaging_ice_explosions; hit_any = true; }
                                    }
                                    apply_dmg(o, in->herald_ice_hit * (is_opening_blow(o) ? hoi_open_mult : 1.0), 4, 0.0, in->cl_frz_mult_base);
                                }
                            }
                        }
                    }
                    if ((in->herald_mode == 2 || in->coming_calamity_tri) && in->hoa_overkill_frac_cl > 0.0 && de.overkill >= 0.20 * de.max_hp - 1e-9) {
                        if (meas) ++out->ash_overkills;
                        double fire_base = de.overkill * in->hoa_overkill_frac_cl * in->fire_res_mult_clear;
                        bool hit_any = false;
                        for (int oi = 0; oi < n_tmpl; ++oi) {
                            auto& o = enemies[oi];
                            if (o.hp <= 1e-9) continue;
                            if (hypot_py(o.x - de.x, o.y - de.y) <= in->r_hoa_m + 1e-9) {
                                if (meas) {
                                    ++out->ash_hits;
                                    if (!hit_any) { ++out->damaging_ash_explosions; ++out->ash_explosions; hit_any = true; }
                                }
                                o.ignites.push_back({now_t, fire_base});
                            }
                        }
                    }
                    if ((in->herald_mode == 3 || in->coming_calamity_tri) && de.shock_prob > 0.0) {
                        double nb = in->hot_bolts_per_kill * de.shock_prob;
                        if (nb > hot_bolts_rem) hot_bolts_rem = nb;
                    }
                    if (in->herald_mode == 4 && de.bleed_prob > 0.0 && in->herald_blood_base_hit > 0.0) {
                        double hb_dmg = in->herald_blood_base_hit * de.bleed_prob + in->hob_blood_loss_frac * de.blood_loss;
                        bool hit_any = false;
                        for (int oi = 0; oi < n_tmpl; ++oi) {
                            auto& o = enemies[oi];
                            if (o.hp <= 1e-9) continue;
                            if (hypot_py(o.x - de.x, o.y - de.y) <= in->r_hob_m + 1e-9) {
                                if (meas) {
                                    ++out->blood_hits;
                                    if (!hit_any) { ++out->damaging_blood_explosions; ++out->blood_explosions; hit_any = true; }
                                }
                                apply_dmg(o, hb_dmg * (is_opening_blow(o) ? hob_open_mult : 1.0), 4, 0.0, in->cl_frz_mult_base);
                            }
                        }
                    }
                }
            }
            if (in->ho_chayula_active && in->hoc_dmg_per_decay > 0.0) {
                newly_dead.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    const auto& e = enemies[i];
                    if (e.hp <= 1e-9 && !e.chayula_herald_processed && (e.killed_by == 1 || e.killed_by == 2 || e.killed_by == 3)) {
                        newly_dead.push_back(i);
                    }
                }
                for (int di : newly_dead) {
                    auto& de = enemies[di];
                    de.chayula_herald_processed = true;
                    if (de.decay <= 1e-9) continue;
                    double cd = de.decay;
                    de.decay = 0.0;
                    if (in->necrolyte_decay_spread > 0.0) {
                        int best_n = -1;
                        double best_d = 3.0 + 1e-9;
                        for (int oi = 0; oi < n_tmpl; ++oi) {
                            if (enemies[oi].hp <= 1e-9) continue;
                            double d = hypot_py(enemies[oi].x - de.x, enemies[oi].y - de.y);
                            if (d <= best_d) { best_d = d; best_n = oi; }
                        }
                        if (best_n >= 0) enemies[best_n].decay += cd * in->necrolyte_decay_spread;
                    }
                    double hd = cd * in->hoc_dmg_per_decay;
                    if (meas) { ++out->chayula_explosions; out->chayula_decay_consumed += cd; }
                    bool hit_any = false;
                    for (int oi = 0; oi < n_tmpl; ++oi) {
                        auto& o = enemies[oi];
                        if (o.hp <= 1e-9) continue;
                        if (hypot_py(o.x - de.x, o.y - de.y) <= in->r_hoc_m + 1e-9) {
                            if (meas) {
                                ++out->chayula_hits;
                                if (!hit_any) { ++out->damaging_chayula_explosions; hit_any = true; }
                            }
                            double before_h = out->cap_herald;
                            apply_dmg(o, hd, 4, 0.0, in->cl_frz_mult_base);
                            if (meas) m_cap_herald_chayula += out->cap_herald - before_h;
                        }
                    }
                }
            }
            if (in->trampletoe_overkill_frac > 0.0) {
                newly_dead.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    const auto& e = enemies[i];
                    if (e.hp <= 1e-9 && !e.trampletoe_processed && e.overkill > 1e-9 && e.killed_by != 7) {
                        newly_dead.push_back(i);
                    }
                }
                for (int di : newly_dead) {
                    auto& de = enemies[di];
                    de.trampletoe_processed = true;
                    double ok_dmg = de.overkill * in->trampletoe_overkill_frac;
                    bool hit_any = false;
                    for (int oi = 0; oi < n_tmpl; ++oi) {
                        auto& o = enemies[oi];
                        if (o.hp <= 1e-9) continue;
                        if (hypot_py(o.x - de.x, o.y - de.y) <= in->trampletoe_radius_m + 1e-9) {
                            if (!hit_any) {
                                if (meas) ++out->trampletoe_procs;
                                hit_any = true;
                            }
                            apply_dmg(o, ok_dmg, 7, 0.0, in->cl_frz_mult_base);
                        }
                    }
                }
            }
            if (in->frozen_spite_hit_frac > 0.0) {
                newly_dead.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    const auto& e = enemies[i];
                    if (e.hp <= 1e-9 && !e.frozen_spite_processed && e.frozen && (e.killed_by == 1 || e.killed_by == 2 || e.killed_by == 3)) {
                        newly_dead.push_back(i);
                    }
                }
                for (int di : newly_dead) {
                    auto& de = enemies[di];
                    de.frozen_spite_processed = true;
                    // Frozen_Spite.txt:51-55: schedule 3 fragments to detonate after 1.5s delay in 1.5m radius.
                    pending_fs.push_back({now_t + 1.50, de.x, de.y, de.max_hp * in->frozen_spite_hit_frac});
                }
            }
        };

        auto find_max_hp = [&](bool use_dist, double px, double py) -> int {
            int best = -1;
            double best_hp = -1.0, best_nd = -1e30;
            for (int i = 0; i < n_tmpl; ++i) {
                if (enemies[i].hp <= 1e-9) continue;
                double nd = use_dist ? -hypot_py(enemies[i].x - px, enemies[i].y - py) : 0.0;
                if (best < 0 || enemies[i].hp > best_hp || (use_dist && enemies[i].hp == best_hp && nd > best_nd)) {
                    best = i; best_hp = enemies[i].hp; best_nd = nd;
                }
            }
            return best;
        };

        auto fire_hot_bolts = [&](int n_hits) {
            if (in->herald_mode == 3 && hot_bolts_rem > 1e-9 && in->herald_thunder_hit > 0.0) {
                if (find_max_hp(false, 0.0, 0.0) >= 0) {
                    double bf = std::min(hot_bolts_rem, static_cast<double>(n_hits));
                    hot_bolts_rem = std::max(0.0, hot_bolts_rem - bf);
                    double rem_b = bf;
                    while (rem_b > 1e-9) {
                        int hi = find_max_hp(false, 0.0, 0.0);
                        if (hi < 0) break;
                        double sb = std::min(1.0, rem_b);
                        rem_b -= sb;
                        if (meas) out->thunder_bolts += sb;
                        apply_dmg(enemies[hi], in->herald_thunder_hit * sb * (is_opening_blow(enemies[hi]) ? hot_open_mult : 1.0), 4, 0.0, in->cl_frz_mult_base);
                    }
                }
            }
        };

        auto fire_ee = [&](double p_sw_pc, int n_hits) {
            if (!in->use_ee) return;
            double p_any_c = 1.0 - pow_small_int(1.0 - in->clear_hit_chance * p_sw_pc, n_hits);
            adv_m(t_cur);
            if (in->ee_cost <= 0.0 || (ml.cur + cl_mana_overflow) >= in->ee_cost - 1e-9) {
                if (!ee_ev_cur.empty()) {
                    double cutoff = t_cur + 1e-9;
                    size_t w = 0;
                    for (size_t r = 0; r < ee_ev_cur.size(); ++r) {
                        if (ee_ev_cur[r].t > cutoff) { if (w != r) ee_ev_cur[w] = ee_ev_cur[r]; ++w; }
                    }
                    ee_ev_cur.resize(w);
                }
                double p_busy = float_sum(ee_ev_cur.begin(), ee_ev_cur.end(), [](const TimeVal& x) { return x.v; }, comp_sum);
                double p_ready = std::max(0.0, 1.0 - p_busy);
                double p_ee = p_ready * std::clamp(p_any_c, 0.0, 1.0);
                if (p_ee > 0.0) ee_ev_cur.push_back({t_cur + in->ee_cd_s, p_ee});
                if (p_ee > 0.0) {
                    bool paid = true;
                    if (in->ee_cost > 0.0) {
                        paid = spend_m(t_cur, p_ee * in->ee_cost);
                        if (paid) {
                            if (in->record_shared_ledgers) { out->spend_delta[3] += p_ee * in->ee_cost; out->spend_touched |= 8u; }
                            if (meas) out->m_mana_spend += p_ee * in->ee_cost;
                        }
                    }
                    if (paid) {
                        if (in->record_shared_ledgers) ++out->paid_delta[3];
                        double ee_cl_h = in->ee_clear_hit;
                        if (has_blazing_crit_clear) {
                            double pb_ee = p_cl_blazing(t_cur);
                            if (pb_ee > 1e-9) {
                                ee_cl_h = (1.0 - pb_ee) * in->ee_clear_hit + pb_ee * in->ee_clear_hit_blaz;
                            }
                        }
                        double ee_dmg_e = p_ee * ee_cl_h;
                        for (int i = 0; i < n_tmpl; ++i) {
                            if (enemies[i].hp > 1e-9 && hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= in->r_ee_m + 1e-9) {
                                apply_dmg(enemies[i], ee_dmg_e * (is_opening_blow(enemies[i]) ? ee_open_mult : 1.0), 5, 0.0, in->cl_frz_mult_base, t_cur);
                            }
                        }
                    } else if (in->record_shared_ledgers) {
                        ++out->failed_delta[3];
                    }
                }
            } else {
                if (in->record_shared_ledgers) ++out->failed_delta[3];
                ++ml.oom_events;
                if (ml.cur < ml.min_pool) ml.min_pool = ml.cur;
            }
        };

        auto try_trigger_clear_comet = [&](double now_t) {
            if (in->meta_mode_id != 0 && clear_meta_energy >= 240.0 - 1e-9 && in->meta_comet_clear_hit > 0.0) {
                int cti = -1;
                double best_d = 1e18;
                for (int i = 0; i < n_tmpl; ++i) {
                    if (enemies[i].hp > 1e-9) {
                        double dd = hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur);
                        if (dd < best_d) { best_d = dd; cti = i; }
                    }
                }
                if (cti < 0) {
                    clear_meta_energy = 240.0;
                    return;
                }
                if (spend_m(now_t, in->meta_comet_single_cost)) {
                    clear_meta_energy = 0.0;
                    if (meas) {
                        ++out->meta_comet_clear_procs;
                        out->m_mana_spend += in->meta_comet_single_cost;
                    }
                    double cx = enemies[cti].x, cy = enemies[cti].y;
                    for (int oi = 0; oi < n_tmpl; ++oi) {
                        if (enemies[oi].hp > 1e-9 && hypot_py(enemies[oi].x - cx, enemies[oi].y - cy) <= in->meta_comet_radius_m + 1e-9) {
                            double before_hp = enemies[oi].hp;
                            apply_dmg(enemies[oi], in->meta_comet_clear_hit, 7, 0.0, in->cl_frz_mult_base);
                            if (meas) out->cap_meta_comet += before_hp - enemies[oi].hp;
                        }
                    }
                    resolve_gh(now_t);
                } else {
                    clear_meta_energy = 240.0;
                }
            }
        };

        int attempts = 0;
        while (attempts < in->max_pack_swings) {
            int ti = find_max_hp(true, px_cur, py_cur);
            if (ti < 0) break;
            double dist_to_tgt = hypot_py(enemies[ti].x - px_cur, enemies[ti].y - py_cur);
            if (!in_stealth_cl && dist_to_tgt > in->melee_reach_m) {
                double step_dt = std::max(0.02, (dist_to_tgt - 0.90) / in->player_base_move_mps);
                tick_ash(t_cur, t_cur + step_dt);
                t_cur += step_dt;
                adv_m(t_cur);
                adv_shroud_cd(step_dt);
                dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * step_dt);
                decay_shades(step_dt);
                if (find_max_hp(false, 0.0, 0.0) < 0) break;
                if (enemies[ti].hp <= 1e-9) continue;
            }
            ++attempts;
            int alive_before = 0;
            for (int i = 0; i < n_tmpl; ++i) if (enemies[i].hp > 1e-9) ++alive_before;

            if (in->clear_mode == 2) {
                bool is_amb = in_stealth_cl;
                px_cur = enemies[ti].x; py_cur = enemies[ti].y;
                bool wb_not_low = cl_not_low_mana();
                double strike_dt = wb_not_low ? in->wb_clear_dt : wb_clear_dt_lo;
                if (!spend_m(t_cur, in->wb_clear_cost)) {
                    if (in->record_shared_ledgers) ++out->failed_delta[2];
                    tick_ash(t_cur, t_cur + strike_dt);
                    t_cur += strike_dt;
                    adv_shroud_cd(strike_dt);
                    dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * strike_dt);
                    continue;
                }
                ++pack_swings;
                if (in->record_shared_ledgers) { ++out->paid_delta[2]; out->spend_delta[2] += in->wb_clear_cost; out->spend_touched |= 4u; }
                out->m_chakra_tot_time += strike_dt;
                if (wb_not_low) out->m_chakra_time += strike_dt;
                if (meas) {
                    out->m_mana_spend += in->wb_clear_cost;
                }
                in_stealth_cl = false;
                double amb_dm = 1.0;
                if (is_amb) {
                    amb_dm = 1.0 + 0.02 * (dark_cur * in->dark_eff_factor);
                    if (meas && amb_dm < least_ambush_mult) least_ambush_mult = amb_dm;
                    dark_cur = 0.0;
                }
                int n_proj = is_amb ? in->wb_clear_n_proj_amb : in->wb_clear_n_proj_norm;
                int in_rad = 0;
                for (int i = 0; i < n_tmpl; ++i) {
                    if (enemies[i].hp > 1e-9 && hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= in->r_wb_m + 1e-9) ++in_rad;
                }
                double geo_per_mob = std::max(1.0, 0.075 * static_cast<double>(n_proj));
                double cons_per_mob = std::max(1.0, static_cast<double>(n_proj) / std::max(1, in_rad));
                double hits_per_mob = std::max(1.0, std::min(is_amb ? 4.0 : 2.5, std::min(geo_per_mob, cons_per_mob)));
                int32_t wb_hits_int = static_cast<int32_t>(std::floor(hits_per_mob + 1e-9));
                double h_tot = hits_per_mob * in->wb_clear_hit_1 * amb_dm;
                if (pack_i == 2 && is_amb) { ambush_dmg_sample = h_tot; ambush_dark_sample = amb_dm; }
                for (int i = 0; i < n_tmpl; ++i) {
                    if (enemies[i].hp <= 1e-9) continue;
                    if (hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= in->r_wb_m + 1e-9) {
                        if (in->wb_impales_per_hit > 0) {
                            enemies[i].impales = std::min(20, enemies[i].impales + wb_hits_int * in->wb_impales_per_hit);
                        }
                        if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0 && hits_per_mob > 1.0) {
                            enemies[i].decay += (hits_per_mob - 1.0) * in->hoc_decay_per_hit;
                        }
                        apply_dmg(enemies[i], h_tot, 1, 0.0, in->cl_frz_mult_base);
                    }
                }
                if (in->use_blade_vortex && in->bv_clear_hit_1 > 0.0) {
                    if (!bv_blades_dur.empty() && (t_cur - bv_last_created_t) >= 30.0 - 1e-9) {
                        bv_blades_dur.clear();
                    }
                    if (!bv_blades_dur.empty()) {
                        double bv_hits = 1.50 * static_cast<double>(bv_blades_dur.size()) * strike_dt;
                        double wear_per_blade = 0.0;
                        for (int i = 0; i < n_tmpl; ++i) {
                            if (enemies[i].hp <= 1e-9) continue;
                            if (hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= in->r_bv_m + 1e-9) {
                                if (in->ho_chayula_active && in->hoc_decay_per_hit > 0.0) {
                                    enemies[i].decay += bv_hits * in->hoc_decay_per_hit;
                                }
                                double before_hp_bv = enemies[i].hp;
                                apply_dmg(enemies[i], bv_hits * in->bv_clear_hit_1, 1, 0.0, in->cl_frz_mult_base);
                                if (meas) out->cap_bv_clear += (before_hp_bv - enemies[i].hp);
                                // PoE2 1.0.1 (`Blade_Vortex.txt`): Blades disintegrate 85% slower against Normal & Magic enemies (0.15x wear).
                                wear_per_blade += 1.50 * strike_dt * (enemies[i].rarity == 2 ? 1.0 : 0.15);
                            }
                        }
                        if (wear_per_blade > 0.0) {
                            size_t w_bl = 0;
                            for (size_t bi = 0; bi < bv_blades_dur.size(); ++bi) {
                                double rem_d = bv_blades_dur[bi] - wear_per_blade;
                                if (rem_d > 1e-9) bv_blades_dur[w_bl++] = rem_d;
                            }
                            bv_blades_dur.resize(w_bl);
                        }
                    }
                }
                if (in->midnight_zenith_hit > 0.0) {
                    for (int i = 0; i < n_tmpl; ++i) {
                        if (enemies[i].hp > 1e-9 && hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= in->midnight_zenith_r_m + 1e-9) {
                            apply_dmg(enemies[i], in->midnight_zenith_hit, 7, 0.0, in->cl_frz_mult_base);
                        }
                    }
                }
                resolve_gh(t_cur);
                try_trigger_clear_comet(t_cur);
                if (in->ho_chayula_active && in->hoc_dmg_per_decay > 0.0 && in->hoc_wrath_clear_dt > 0.0) {
                    int n_dec = 0;
                    for (int i = 0; i < n_tmpl; ++i) if (enemies[i].hp > 1e-9 && enemies[i].decay > 1e-9) ++n_dec;
                    if (n_dec >= 2) {
                        bool wr_not_low = cl_not_low_mana();
                        double wr_dt_cur = wr_not_low ? in->hoc_wrath_clear_dt : hoc_wrath_clear_dt_lo;
                        out->m_chakra_tot_time += wr_dt_cur;
                        if (wr_not_low) out->m_chakra_time += wr_dt_cur;
                        t_cur += wr_dt_cur;
                        adv_m(t_cur);
                        int chain_cnt = 0;
                        for (int i = 0; i < n_tmpl && chain_cnt < 20; ++i) {
                            if (enemies[i].hp <= 1e-9 || enemies[i].decay <= 1e-9) continue;
                            double cd = enemies[i].decay;
                            enemies[i].decay = 0.0;
                            double hd = cd * in->hoc_dmg_per_decay;
                            ++chain_cnt;
                            if (meas) { ++out->chayula_explosions; out->chayula_decay_consumed += cd; }
                            bool hit_any = false;
                            for (int oi = 0; oi < n_tmpl; ++oi) {
                                if (enemies[oi].hp <= 1e-9) continue;
                                if (hypot_py(enemies[oi].x - enemies[i].x, enemies[oi].y - enemies[i].y) <= in->r_hoc_m + 1e-9) {
                                    if (meas) {
                                        ++out->chayula_hits;
                                        if (!hit_any) { ++out->damaging_chayula_explosions; hit_any = true; }
                                    }
                                    double before_h = out->cap_herald;
                                    apply_dmg(enemies[oi], hd, 4, 0.0, in->cl_frz_mult_base);
                                    if (meas) m_cap_herald_chayula += out->cap_herald - before_h;
                                }
                            }
                        }
                    }
                }
                tick_ash(t_cur, t_cur + strike_dt);
                t_cur += strike_dt;
                adv_m(t_cur);
                adv_shroud_cd(strike_dt);
                dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * strike_dt);
                decay_and_trigger(strike_dt);
                // Paid Blade Vortex channeling pulse: extracts real Impales per individual enemy/corpse
                // within `r_bv_ext_m` (6m * sqrt(AoE), `Blade_Vortex.txt:19,26`), paying real time & mana.
                if (in->use_blade_vortex && in->bv_clear_hit_1 > 0.0 && in->bv_extract_dt > 0.0 && in->bv_impales_per_blade > 0 && static_cast<int32_t>(bv_blades_dur.size()) < 12) {
                    int32_t max_from_imp = 0;
                    for (int i = 0; i < n_tmpl; ++i) {
                        if (enemies[i].impales >= in->bv_impales_per_blade && hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= in->r_bv_ext_m + 1e-9) {
                            max_from_imp += enemies[i].impales / in->bv_impales_per_blade;
                        }
                    }
                    int32_t max_from_cap = std::min(50, 12) - static_cast<int32_t>(bv_blades_dur.size());
                    int32_t max_chan = std::max(1, static_cast<int32_t>(std::floor(0.35 / in->bv_extract_dt + 1e-9)));
                    int32_t n_chan = std::min(max_from_imp, std::min(max_from_cap, max_chan));
                    if (n_chan > 0) {
                        double pulse_dt = static_cast<double>(n_chan) * in->bv_extract_dt;
                        double pulse_cost = in->bv_mana_per_s * pulse_dt;
                        if (spend_m(t_cur, pulse_cost)) {
                            int32_t rem_blades = n_chan;
                            for (int i = 0; i < n_tmpl && rem_blades > 0; ++i) {
                                if (enemies[i].impales >= in->bv_impales_per_blade && hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= in->r_bv_ext_m + 1e-9) {
                                    int32_t take_bl = std::min(rem_blades, enemies[i].impales / in->bv_impales_per_blade);
                                    enemies[i].impales -= take_bl * in->bv_impales_per_blade;
                                    rem_blades -= take_bl;
                                }
                            }
                            for (int32_t bi = 0; bi < n_chan; ++bi) bv_blades_dur.push_back(in->bv_max_hits);
                            bv_last_created_t = t_cur;
                            if (meas) {
                                out->bv_blades_created += n_chan;
                                out->m_mana_spend += pulse_cost;
                            }
                            tick_ash(t_cur, t_cur + pulse_dt);
                            t_cur += pulse_dt;
                            adv_m(t_cur);
                            adv_shroud_cd(pulse_dt);
                            dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * pulse_dt);
                            decay_and_trigger(pulse_dt);
                        }
                    }
                }
                continue;
            } else if (in->clear_mode == 1 && in->bon_present) {
                bool is_amb = in_stealth_cl;
                double bon_dash = is_amb ? std::min(7.8, std::max(0.0, dist_to_tgt - 0.4)) : 0.0;
                px_cur = enemies[ti].x; py_cur = enemies[ti].y;
                bool bon_not_low = cl_not_low_mana();
                double strike_dt = is_amb
                    ? (bon_not_low ? in->bon_dt_amb : bon_dt_amb_lo)
                    : (bon_not_low ? in->bon_dt_norm : bon_dt_norm_lo);
                if (!spend_m(t_cur, in->bon_cost)) {
                    if (in->record_shared_ledgers) ++out->failed_delta[1];
                    tick_ash(t_cur, t_cur + strike_dt);
                    t_cur += strike_dt;
                    adv_shroud_cd(strike_dt);
                    dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * strike_dt);
                    continue;
                }
                ++pack_swings;
                if (in->record_shared_ledgers) { ++out->paid_delta[1]; out->spend_delta[1] += in->bon_cost; out->spend_touched |= 2u; }
                out->m_chakra_tot_time += strike_dt;
                if (bon_not_low) out->m_chakra_time += strike_dt;
                if (meas) {
                    out->m_mana_spend += in->bon_cost;
                }
                in_stealth_cl = false;
                bool ib_on = in->bon_has_ice_bite2 && (t_cur <= ib_until_t);
                int n_hits;
                double h_base, c_base, p_base, p_half, p_unmit, ele_base, l_base, p_sw_pc, hit_rad;
                if (is_amb) {
                    double mom = (in->bon_has_momentum && bon_dash >= 2.0 - 1e-9) ? 1.40 : 1.0;
                    if (mom > 1.0 && meas) ++out->m_momentum_procs;
                    double amb_dm_base = 1.0 + 0.02 * (dark_cur * in->dark_eff_factor);
                    double amb_dm = amb_dm_base * mom;
                    if (meas && amb_dm < least_ambush_mult) least_ambush_mult = amb_dm;
                    dark_cur = 0.0;
                    n_hits = 2;
                    h_base = (ib_on ? in->bon_amb_1w_ib_base : in->bon_amb_1w_base) * amb_dm;
                    c_base = (ib_on ? in->bon_amb_c_ib_base : in->bon_amb_c_base) * amb_dm;
                    p_base = in->bon_amb_p_base * amb_dm;
                    p_half = in->bon_amb_p_half_base * amb_dm;
                    p_unmit = in->bon_amb_p_unmit_base * amb_dm;
                    ele_base = (ib_on ? in->bon_amb_ele_ib_base : in->bon_amb_ele_base) * amb_dm;
                    l_base = in->bon_amb_l_base * amb_dm;
                    p_sw_pc = in->bon_pc_amb;
                    hit_rad = in->r_bon_amb_m;
                    if (pack_i == 2) { ambush_dmg_sample = 2.0 * h_base; ambush_dark_sample = amb_dm_base; }
                } else {
                    n_hits = 1;
                    h_base = ib_on ? in->bon_norm_1_ib : in->bon_norm_1;
                    c_base = ib_on ? in->bon_norm_c_ib : in->bon_norm_c;
                    p_base = in->bon_norm_p;
                    p_half = in->bon_norm_p_half;
                    p_unmit = in->bon_norm_p_unmit;
                    ele_base = ib_on ? in->bon_norm_ele_ib : in->bon_norm_ele;
                    l_base = in->bon_norm_l;
                    p_sw_pc = in->bon_pc_norm;
                    hit_rad = in->r_bon_norm_m;
                }
                if (in->freeze_threshold_scale > 1.0 && in->herald_mode == 1) {
                    h_base -= c_base - c_base / in->conflux_ele_more;
                    c_base /= in->conflux_ele_more;
                }
                if (has_blazing_crit_clear) {
                    double pb_bon = p_cl_blazing(t_cur);
                    if (pb_bon > 1e-9) {
                        double bm_t = is_amb ? in->blaz_tot_mult_amb : in->blaz_tot_mult_norm;
                        double bm_c = is_amb ? in->blaz_cold_mult_amb : in->blaz_cold_mult_norm;
                        h_base *= 1.0 + pb_bon * (bm_t - 1.0);
                        c_base *= 1.0 + pb_bon * (bm_c - 1.0);
                    }
                }
                in_r.clear();
                for (int i = 0; i < n_tmpl; ++i) {
                    if (enemies[i].hp > 1e-9 && hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= hit_rad + 1e-9) {
                        in_r.push_back(i);
                    }
                }
                if (in_r.empty()) in_r.push_back(ti);
                std::vector<std::pair<int, bool>> anc_r;
                if (in->bon_has_ancestral_call2 && t_cur >= bon_ancestral_ready_t - 1e-9) {
                    std::vector<bool> in_r_mask(n_tmpl, false);
                    for (int ei : in_r) in_r_mask[ei] = true;
                    std::vector<int> others;
                    for (int i = 0; i < n_tmpl; ++i) {
                        if (i != ti && enemies[i].hp > 1e-9) others.push_back(i);
                    }
                    std::stable_sort(others.begin(), others.end(), [&](int a, int b) {
                        int oa = in_r_mask[a] ? 1 : 0;
                        int ob = in_r_mask[b] ? 1 : 0;
                        if (oa != ob) return oa < ob;
                        return hypot_py(enemies[a].x - px_cur, enemies[a].y - py_cur)
                             < hypot_py(enemies[b].x - px_cur, enemies[b].y - py_cur);
                    });
                    std::vector<int> picked_anc;
                    for (int oi : others) {
                        if (hypot_py(enemies[oi].x - px_cur, enemies[oi].y - py_cur) <= hit_rad + 2.5 + 1e-9) {
                            picked_anc.push_back(oi);
                            if (picked_anc.size() >= 2) break;
                        }
                    }
                    if (!picked_anc.empty()) {
                        bon_ancestral_ready_t = t_cur + 3.0;
                        std::vector<bool> seen_anc(n_tmpl, false);
                        for (int ai : picked_anc) {
                            for (int oi = 0; oi < n_tmpl; ++oi) {
                                if (oi == ti || enemies[oi].hp <= 1e-9 || seen_anc[oi]) continue;
                                double d_ae = hypot_py(enemies[oi].x - enemies[ai].x, enemies[oi].y - enemies[ai].y);
                                if (d_ae <= hit_rad + 1e-9) {
                                    seen_anc[oi] = true;
                                    anc_r.push_back({oi, d_ae <= 2.0 + 1e-9});
                                }
                            }
                        }
                    }
                }
                double sw_frz = (in->cl_frz_mult_base + ((is_amb && in->sa_has_lunaris) ? 1.0 : 0.0)) * in->bon_frz_more;
                // Priority-1 `Keywords.txt:7822-7825` (`Echoing Skills`): Ancestral Spirit Echoes deal 50% less damage!
                double bon_2m_m = is_amb ? bon_2m_mult_amb : bon_2m_mult_norm;
                double bon_ob_m = is_amb ? bon_open_mult_amb : bon_open_mult_norm;
                auto apply_bon_target = [&](int ei, double echo_m, bool in_2m) {
                    auto& e = enemies[ei];
                    e.engulfed = true;
                    double base_scale = echo_m * (in_2m ? bon_2m_m : 1.0);
                    double p_base_e = p_base * base_scale;
                    double p_half_e = p_half * base_scale;
                    double p_unmit_e = p_unmit * base_scale;
                    double l_base_e = l_base * base_scale;
                    double ele_base_e = ele_base * base_scale;
                    for (int hi = 0; hi < n_hits; ++hi) {
                        if (e.hp <= 1e-9) break;
                        double ob_m = is_opening_blow(e) ? bon_ob_m : 1.0;
                        double h_e = h_base * base_scale * ob_m;
                        double c_e = c_base * base_scale * ob_m;
                        double p_b_h = p_base_e * ob_m;
                        double p_h_h = p_half_e * ob_m;
                        double p_u_h = p_unmit_e * ob_m;
                        double l_b_h = l_base_e * ob_m;
                        double ele_b_h = ele_base_e * ob_m;
                        double b_ex3 = ((in->bon_has_execute3 && in->player_low_life) ? 1.30 : 1.0)
                                     * ((in->bon_has_execute3 && e.hp <= 0.35 * e.max_hp + 1e-9) ? 1.30 : 1.0);
                        double exec = (in->bon_has_execute2 && e.hp <= 0.35 * e.max_hp + 1e-9) ? 1.50 : b_ex3;
                        bool e_fb_act = e.fully_broken_cl && (t_cur < e.fully_broken_until_t - 1e-9);
                        double e_ab_act = e_fb_act ? 1.0 : ((e.armour_broken_frac > 0.0 && t_cur < e.armour_break_until_t - 1e-9) ? e.armour_broken_frac : 0.0);
                        double p_eff_b = e_fb_act ? p_u_h : ((e_ab_act > 0.0) ? p_h_h : p_b_h);
                        double p_delta_b = (e_fb_act || e_ab_act > 0.0) ? (p_eff_b - p_b_h) : 0.0;
                        double bon_fb_bonus = e_fb_act ? (in->fully_broken_taken_inc * (c_e + l_b_h + p_eff_b)) : 0.0;
                        double bon_hit_eff = (h_e + p_delta_b + bon_fb_bonus) * exec;
                        double bon_leech_base = in->bon_oisins_oath ? ele_b_h : p_eff_b;
                        if (has_mana_leech && bon_leech_base > 0.0 && in->clear_hit_chance > 1e-9) {
                            double bon_l_elig = (in->bon_oisins_oath && e_fb_act)
                                ? (bon_leech_base + in->fully_broken_taken_inc * (c_e + l_b_h))
                                : ((!in->bon_oisins_oath && e_fb_act)
                                    ? (bon_leech_base * (1.0 + in->fully_broken_taken_inc))
                                    : bon_leech_base);
                            ml.on_hit(t_cur, bon_hit_eff / in->clear_hit_chance, bon_l_elig * exec / in->clear_hit_chance, in->leech_frac * in->clear_hit_chance);
                        }
                        double bon_cold_eff = (e_fb_act ? (c_e * (1.0 + in->fully_broken_taken_inc)) : c_e) * exec;
                        apply_dmg(e, bon_hit_eff, 1, in->bon_can_ail ? bon_cold_eff : 0.0, sw_frz, t_cur);
                        if (in->bon_can_ail && l_b_h > 0.0) {
                            expire_cl_ailments(e, t_cur);
                            double p_sh = shock_chance_cpp(l_b_h, e.ail_th, in->shock_chance_mult, in->shock_chance_mult_c);
                            if (p_sh > 0.0) {
                                e.shock_events.push_back({t_cur + in->cl_shock_dur_s, p_sh});
                                double p_no_sh = 1.0;
                                for (const auto& se : e.shock_events) p_no_sh *= (1.0 - se.v);
                                e.shock_prob = 1.0 - p_no_sh;
                                double p_sh_cr = std::clamp(p_sw_pc, 0.0, 1.0) * p_sh;
                                if (p_sh_cr > 0.0) {
                                    e.shock_crit_events.push_back({t_cur + in->cl_shock_dur_s, p_sh_cr});
                                    double p_no_cr = 1.0;
                                    for (const auto& se : e.shock_crit_events) p_no_cr *= (1.0 - se.v);
                                    e.shock_crit_prob = 1.0 - p_no_cr;
                                }
                            }
                        }
                        if (in->herald_mode == 4 && !in->has_wither_disint && p_eff_b > 0.0) {
                            double amb_bl = (is_amb && in->ambush_bleed_hands > 0) ? (0.5 * static_cast<double>(in->ambush_bleed_hands)) : 0.0;
                            double bl_ch = std::min(1.0, std::max(in->base_bleed_chance, amb_bl));
                            if (bl_ch > 0.0) {
                                e.bleed_prob = 1.0 - (1.0 - e.bleed_prob) * (1.0 - bl_ch);
                                double p_bl_b = e_fb_act ? (p_eff_b * (1.0 + in->fully_broken_taken_inc)) : p_eff_b;
                                e.blood_loss += p_bl_b * exec * 0.15 * bl_ch;
                            }
                        }
                        if (in->bon_can_ail && in->bon_has_ice_bite2 && e.frozen && t_cur < e.freeze_until_t - 1e-9) {
                            ib_until_t = std::max(ib_until_t, t_cur + 6.0);
                        }
                    }
                };
                for (int ei : in_r) apply_bon_target(ei, 1.0, hypot_py(enemies[ei].x - px_cur, enemies[ei].y - py_cur) <= 2.0 + 1e-9);
                for (const auto& ap : anc_r) apply_bon_target(ap.first, 0.50, ap.second);
                fire_hot_bolts(n_hits);
                double p_any_c_bon = 1.0 - pow_small_int(1.0 - in->clear_hit_chance * p_sw_pc, n_hits);
                rec_nc.push_back({t_cur, pow_small_int(1.0 - in->clear_hit_chance * p_sw_pc, n_hits)});
                if (in->bon_blazing_crit && p_any_c_bon > 1e-9) {
                    cl_blazing_events.push_back({t_cur + 5.0, p_any_c_bon});
                }
                if (in->mr_active && in->mr_gain_per_spawn > 0.0 && p_any_c_bon > 1e-9) {
                    double p_ail_cl = 0.0;
                    for (int ei : in_r) {
                        double pe = enemy_live_ele_ail_prob(enemies[ei], t_cur);
                        if (pe > p_ail_cl) p_ail_cl = pe;
                    }
                    for (const auto& ap : anc_r) {
                        double pe = enemy_live_ele_ail_prob(enemies[ap.first], t_cur);
                        if (pe > p_ail_cl) p_ail_cl = pe;
                    }
                    if (p_ail_cl > 1e-9) {
                        double p_mr_cl = step_cl_mr_cd(t_cur, p_ail_cl * p_any_c_bon);
                        if (p_mr_cl > 0.0) {
                            gain_cl_mana_remnant(t_cur, in->mr_gain_per_spawn * p_mr_cl);
                        }
                    }
                }
                fire_ee(p_sw_pc, n_hits);
                resolve_gh(t_cur);
                try_trigger_clear_comet(t_cur);
                tick_ash(t_cur, t_cur + strike_dt);
                int alive_after = 0;
                for (int i = 0; i < n_tmpl; ++i) if (enemies[i].hp > 1e-9) ++alive_after;
                if (alive_after < alive_before) maybe_reset_shroud(is_amb, meas);
                t_cur += strike_dt;
                adv_shroud_cd(strike_dt);
                dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * strike_dt);
                if (!shades_cur.empty()) decay_and_trigger(strike_dt);
                if (alive_after == 0) break;
            } else {
                double orig_x = px_cur, orig_y = py_cur;
                px_cur = enemies[ti].x; py_cur = enemies[ti].y;
                bool is_amb = in_stealth_cl;
                bool is_final = false;
                int n_hits = 0, next_step = 0;
                sa_combo_step_cpp(combo_step, is_amb, in->has_crescendo2 != 0, is_final, n_hits, next_step);
                bool sa_not_low = cl_not_low_mana();
                double strike_dt = (in->has_crescendo2 && !is_final)
                    ? (sa_not_low ? in->clear_sa_dt_nonfinal : clear_sa_dt_nonfinal_lo)
                    : (sa_not_low ? in->clear_sa_dt_final : clear_sa_dt_final_lo);
                if (!spend_m(t_cur, in->sa_cost)) {
                    if (in->record_shared_ledgers) ++out->failed_delta[2];
                    combo_step = 0;
                    tick_ash(t_cur, t_cur + strike_dt);
                    t_cur += strike_dt;
                    adv_shroud_cd(strike_dt);
                    dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * strike_dt);
                    decay_and_trigger(strike_dt);
                    continue;
                }
                ++pack_swings;
                if (in->record_shared_ledgers) { ++out->paid_delta[2]; out->spend_delta[2] += in->sa_cost; out->spend_touched |= 4u; }
                out->m_chakra_tot_time += strike_dt;
                if (sa_not_low) out->m_chakra_time += strike_dt;
                if (meas) {
                    out->m_mana_spend += in->sa_cost;
                }
                in_stealth_cl = false;
                combo_step = next_step;
                double h_base, p_base, p_half_sa, p_unmit_sa, ele_base_sa, l_base, c_base, p_sw_pc;
                double amb_ratio = 1.0;
                if (is_amb) {
                    amb_ratio = (1.0 + 0.02 * (dark_cur * in->dark_eff_factor) * in->dark_tort_dmg_scale) / std::max(1e-9, in->dark_more);
                    if (meas && amb_ratio * in->dark_more < least_ambush_mult) least_ambush_mult = amb_ratio * in->dark_more;
                    dark_cur = 0.0;
                    h_base = in->clear_hit_amb * amb_ratio * in->anc_clear_mult;
                    p_base = in->clear_phys_amb * amb_ratio * in->anc_clear_mult;
                    p_half_sa = in->clear_phys_amb_half * amb_ratio * in->anc_clear_mult;
                    p_unmit_sa = in->clear_phys_amb_unmit * amb_ratio * in->anc_clear_mult;
                    ele_base_sa = in->clear_ele_amb * amb_ratio * in->anc_clear_mult;
                    l_base = in->clear_l_amb * amb_ratio * in->anc_clear_mult;
                    c_base = in->clear_c_amb * amb_ratio * in->anc_clear_mult;
                    p_sw_pc = in->clear_pc_amb;
                    if (pack_i == 2) ambush_dmg_sample = static_cast<double>(n_hits) * h_base;
                } else {
                    double f_m = is_final ? in->anc_clear_mult : 1.0;
                    h_base = in->clear_hit_norm * f_m;
                    p_base = in->clear_phys_norm * f_m;
                    p_half_sa = in->clear_phys_norm_half * f_m;
                    p_unmit_sa = in->clear_phys_norm_unmit * f_m;
                    ele_base_sa = in->clear_ele_norm * f_m;
                    l_base = in->clear_l_norm * f_m;
                    c_base = in->clear_c_norm * f_m;
                    p_sw_pc = in->clear_pc_norm;
                }
                if (in->freeze_threshold_scale > 1.0 && in->herald_mode == 1) {
                    h_base -= c_base - c_base / in->conflux_ele_more;
                    c_base /= in->conflux_ele_more;
                }
                if (has_blazing_crit_clear) {
                    double pb_sa = p_cl_blazing(t_cur);
                    if (pb_sa > 1e-9) {
                        double bm_t = is_amb ? in->blaz_tot_mult_amb : in->blaz_tot_mult_norm;
                        double bm_c = is_amb ? in->blaz_cold_mult_amb : in->blaz_cold_mult_norm;
                        h_base *= 1.0 + pb_sa * (bm_t - 1.0);
                        c_base *= 1.0 + pb_sa * (bm_c - 1.0);
                    }
                }
                in_r.clear();
                double bx = 0.0, by = 0.0;
                if (is_amb) {
                    dash_capsule_end_cpp(orig_x, orig_y, px_cur, py_cur, 1.2, 6.8, bx, by);
                    double w_lim = in->w_sa_dash_m + 1e-9;
                    for (int i = 0; i < n_tmpl; ++i) {
                        if (enemies[i].hp > 1e-9 && point_to_segment_dist_cpp(enemies[i].x, enemies[i].y, orig_x, orig_y, bx, by) <= w_lim) {
                            in_r.push_back(i);
                        }
                    }
                } else {
                    double r_lim = in->r_sa_m + 1e-9;
                    for (int i = 0; i < n_tmpl; ++i) {
                        if (enemies[i].hp > 1e-9 && std::fabs(enemies[i].x - px_cur) <= r_lim && std::fabs(enemies[i].y - py_cur) <= r_lim
                            && hypot_py(enemies[i].x - px_cur, enemies[i].y - py_cur) <= r_lim) {
                            in_r.push_back(i);
                        }
                    }
                }
                if (in_r.empty()) in_r.push_back(ti);
                double sa_cl_leech_base = in->sa_oisins_oath ? ele_base_sa : p_base;
                if (has_mana_leech && sa_cl_leech_base > 0.0 && in->clear_hit_chance > 1e-9) {
                    double cl_lt = h_base / in->clear_hit_chance;
                    double cl_le = sa_cl_leech_base / in->clear_hit_chance;
                    double cl_eff = in->leech_frac * in->clear_hit_chance;
                    for (int hi = 0; hi < n_hits; ++hi) ml.on_hit(t_cur, cl_lt, cl_le, cl_eff);
                }
                double sa_frz = in->cl_frz_mult_base + ((is_amb && in->sa_has_lunaris) ? 1.0 : 0.0);
                double sa_2m_m = is_amb ? sa_2m_mult_amb : sa_2m_mult_norm;
                double sa_ob_m = is_amb ? sa_open_mult_amb : sa_open_mult_norm;
                for (int ei : in_r) {
                    auto& e = enemies[ei];
                    bool sa_in_2m = is_amb
                        ? (point_to_segment_dist_cpp(e.x, e.y, orig_x, orig_y, bx, by) <= 2.0 + 1e-9)
                        : (hypot_py(e.x - px_cur, e.y - py_cur) <= 2.0 + 1e-9);
                    double sa_dm = sa_in_2m ? sa_2m_m : 1.0;
                    for (int hi = 0; hi < n_hits; ++hi) {
                        if (e.hp <= 1e-9) break;
                        double sa_hm = sa_dm * (is_opening_blow(e) ? sa_ob_m : 1.0);
                        bool e_fb_act = e.fully_broken_cl && (t_cur < e.fully_broken_until_t - 1e-9);
                        double e_ab_act = e_fb_act ? 1.0 : ((e.armour_broken_frac > 0.0 && t_cur < e.armour_break_until_t - 1e-9) ? e.armour_broken_frac : 0.0);
                        double p_eff_s = (e_fb_act ? p_unmit_sa : ((e_ab_act > 0.0) ? p_half_sa : p_base)) * sa_hm;
                        double p_base_s_h = p_base * sa_hm;
                        double c_base_s_h = c_base * sa_hm;
                        double l_base_s_h = l_base * sa_hm;
                        double h_base_s_h = h_base * sa_hm;
                        double p_delta_s = (e_fb_act || e_ab_act > 0.0) ? (p_eff_s - p_base_s_h) : 0.0;
                        double sa_fb_b = e_fb_act ? (in->fully_broken_taken_inc * (c_base_s_h + l_base_s_h + p_eff_s)) : 0.0;
                        double sa_cold_eff = e_fb_act ? (c_base_s_h * (1.0 + in->fully_broken_taken_inc)) : c_base_s_h;
                        apply_dmg(e, h_base_s_h + p_delta_s + sa_fb_b, 1, in->sa_can_ailment ? sa_cold_eff : 0.0, sa_frz, t_cur);
                        if (in->sa_can_ailment && l_base_s_h > 0.0) {
                            expire_cl_ailments(e, t_cur);
                            double p_sh = shock_chance_cpp(l_base_s_h, e.ail_th, in->shock_chance_mult, in->shock_chance_mult_c);
                            if (p_sh > 0.0) {
                                e.shock_events.push_back({t_cur + in->cl_shock_dur_s, p_sh});
                                double p_no_sh = 1.0;
                                for (const auto& se : e.shock_events) p_no_sh *= (1.0 - se.v);
                                e.shock_prob = 1.0 - p_no_sh;
                                double p_sh_cr = std::clamp(p_sw_pc, 0.0, 1.0) * p_sh;
                                if (p_sh_cr > 0.0) {
                                    e.shock_crit_events.push_back({t_cur + in->cl_shock_dur_s, p_sh_cr});
                                    double p_no_cr = 1.0;
                                    for (const auto& se : e.shock_crit_events) p_no_cr *= (1.0 - se.v);
                                    e.shock_crit_prob = 1.0 - p_no_cr;
                                }
                            }
                        }
                        if (in->herald_mode == 4 && !in->has_wither_disint && p_eff_s > 0.0) {
                            double amb_bl = (is_amb && in->ambush_bleed_hands > 0) ? (0.5 * static_cast<double>(in->ambush_bleed_hands)) : 0.0;
                            double bl_ch = std::min(1.0, std::max(in->base_bleed_chance, amb_bl));
                            if (bl_ch > 0.0) {
                                e.bleed_prob = 1.0 - (1.0 - e.bleed_prob) * (1.0 - bl_ch);
                                double p_bl_s = e_fb_act ? (p_eff_s * (1.0 + in->fully_broken_taken_inc)) : p_eff_s;
                                e.blood_loss += p_bl_s * 0.15 * bl_ch;
                            }
                        }
                    }
                }
                fire_hot_bolts(n_hits);
                double p_any_c_sa = 1.0 - pow_small_int(1.0 - in->clear_hit_chance * p_sw_pc, n_hits);
                rec_nc.push_back({t_cur, pow_small_int(1.0 - in->clear_hit_chance * p_sw_pc, n_hits)});
                if (in->mr_active && in->mr_gain_per_spawn > 0.0 && p_any_c_sa > 1e-9) {
                    double p_ail_sa = 0.0;
                    for (int ei : in_r) {
                        double pe = enemy_live_ele_ail_prob(enemies[ei], t_cur);
                        if (pe > p_ail_sa) p_ail_sa = pe;
                    }
                    if (p_ail_sa > 1e-9) {
                        double p_mr_sa = step_cl_mr_cd(t_cur, p_ail_sa * p_any_c_sa);
                        if (p_mr_sa > 0.0) {
                            gain_cl_mana_remnant(t_cur, in->mr_gain_per_spawn * p_mr_sa);
                        }
                    }
                }
                fire_ee(p_sw_pc, n_hits);
                resolve_gh(t_cur);
                try_trigger_clear_comet(t_cur);

                double echo_delay = std::min(in->shade_echo_delay_s, 0.5 * strike_dt);
                double tick_from = t_cur;
                if (is_final && in->shades_total > 0) {
                    if (static_cast<int32_t>(shades_cur.size()) >= in->shades_total) {
                        const auto ev = shades_cur.front();
                        shades_cur.erase(shades_cur.begin());
                        if (ev.vol_hit > 0.0 && ev.at_pack) trigger_vol_shade(ev.vol_hit);
                    }
                    // Final Strike creates a new Shade right on Pack N (`at_pack = true`).
                    shades_cur.push_back({in->shade_dur, t_cur, in->sa_shades_volatile ? in->sa_volatile_hit : 0.0, true});
                    if (find_max_hp(false, 0.0, 0.0) < 0) {
                        if (meas) ++out->m_shade_echoes_skipped_dead;
                        if (alive_before > 0) maybe_reset_shroud(is_amb, meas);
                        t_cur += strike_dt;
                        adv_shroud_cd(strike_dt);
                        dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * strike_dt);
                        decay_shades(strike_dt);
                        break;
                    }
                    double t_echo = t_cur + echo_delay;
                    tick_ash(t_cur, t_echo);
                    tick_from = t_echo;
                    // Priority-1 `Shadow_Assault.txt:16`: lock all Shades triggered by a Final Strike onto
                    // the player's Final Strike target (`tgt`) and dash line (no per-shade re-aiming at stragglers!).
                    double sh_dx = px_cur - orig_x;
                    double sh_dy = py_cur - orig_y;
                    double sh_dist = hypot_py(sh_dx, sh_dy);
                    double sh_sx = orig_x, sh_sy = orig_y;
                    if (sh_dist > 4.8) {
                        double sh_sc = 4.8 / sh_dist;
                        sh_sx = px_cur - sh_dx * sh_sc;
                        sh_sy = py_cur - sh_dy * sh_sc;
                    }
                    double sbx = 0.0, sby = 0.0;
                    dash_capsule_end_cpp(sh_sx, sh_sy, px_cur, py_cur, 1.2, 6.0, sbx, sby);
                    double w_lim = in->w_sa_dash_m + 1e-9;
                    const double sh_base_hit = is_amb ? (in->clear_shade_amb_hit * amb_ratio) : in->clear_shade_hit;
                    const double sh_base_c = is_amb ? (in->clear_shade_amb_c * amb_ratio) : in->clear_shade_c;
                    const double sh_base_l = is_amb ? (in->clear_shade_amb_l * amb_ratio) : in->clear_shade_l;
                    const double sh_base_phys = is_amb ? (in->clear_shade_amb_phys * amb_ratio) : in->clear_shade_phys;
                    const double sh_base_phys_half = is_amb ? (in->clear_shade_amb_phys_half * amb_ratio) : in->clear_shade_phys_half;
                    const double sh_base_phys_unmit = is_amb ? (in->clear_shade_amb_phys_unmit * amb_ratio) : in->clear_shade_phys_unmit;
                    const double sh_2m_m = is_amb ? sa_2m_mult_shade_amb : sa_2m_mult_shade;
                    const double sh_open_m = is_amb ? sa_open_mult_shade_amb : sa_open_mult_shade;
                    const double sh_frz_m = is_amb ? sa_frz : in->cl_frz_mult_base;
                    for (auto& se : shades_cur) {
                        if (se.v <= t_cur + 1e-9) {
                            in_r.clear();
                            for (int i = 0; i < n_tmpl; ++i) {
                                if (enemies[i].hp > 1e-9 && point_to_segment_dist_cpp(enemies[i].x, enemies[i].y, sh_sx, sh_sy, sbx, sby) <= w_lim) {
                                    in_r.push_back(i);
                                }
                            }
                            if (in_r.empty()) break;
                            se.v = t_echo + (sa_not_low ? in->clear_shade_dt : clear_shade_dt_lo);
                            // `Shadow_Assault.txt:16`: Shade Dash teleports the Shade onto Pack N (`at_pack = true`).
                            se.at_pack = true;
                            if (meas) ++out->m_shade_echoes_fired;
                            for (int ei : in_r) {
                                auto& e = enemies[ei];
                                bool sh_in_2m = point_to_segment_dist_cpp(e.x, e.y, sh_sx, sh_sy, sbx, sby) <= 2.0 + 1e-9;
                                double sh_dm = sh_in_2m ? sh_2m_m : 1.0;
                                for (int hi = 0; hi < 2; ++hi) {
                                    if (e.hp <= 1e-9) break;
                                    double sh_hm = sh_dm * (is_opening_blow(e) ? sh_open_m : 1.0);
                                    bool e_fb_sh = e.fully_broken_cl && (t_echo < e.fully_broken_until_t - 1e-9);
                                    double e_ab_sh = e_fb_sh ? 1.0 : ((e.armour_broken_frac > 0.0 && t_echo < e.armour_break_until_t - 1e-9) ? e.armour_broken_frac : 0.0);
                                    double sh_p_eff = (e_fb_sh ? sh_base_phys_unmit : ((e_ab_sh > 0.0) ? sh_base_phys_half : sh_base_phys)) * sh_hm;
                                    double sh_p_base_h = sh_base_phys * sh_hm;
                                    double sh_c_h = sh_base_c * sh_hm;
                                    double sh_l_h = sh_base_l * sh_hm;
                                    double sh_hit_h = sh_base_hit * sh_hm;
                                    double sh_p_delta = (e_fb_sh || e_ab_sh > 0.0) ? (sh_p_eff - sh_p_base_h) : 0.0;
                                    double sh_fb_b = e_fb_sh ? (in->fully_broken_taken_inc * (sh_c_h + sh_l_h + sh_p_eff)) : 0.0;
                                    double sh_cold_eff = e_fb_sh ? (sh_c_h * (1.0 + in->fully_broken_taken_inc)) : sh_c_h;
                                    apply_dmg(e, sh_hit_h + sh_p_delta + sh_fb_b, 2, in->sa_can_ailment ? sh_cold_eff : 0.0, sh_frz_m, t_echo);
                                }
                            }
                        }
                    }
                    resolve_gh(t_echo);
                    if (find_max_hp(false, 0.0, 0.0) < 0) {
                        double finish_dt = std::max(strike_dt, echo_delay);
                        if (alive_before > 0) maybe_reset_shroud(is_amb, meas);
                        t_cur += finish_dt;
                        adv_shroud_cd(finish_dt);
                        dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * finish_dt);
                        decay_shades(finish_dt);
                        break;
                    }
                }
                tick_ash(tick_from, t_cur + strike_dt);
                int alive_after = 0;
                for (int i = 0; i < n_tmpl; ++i) if (enemies[i].hp > 1e-9) ++alive_after;
                if (alive_after < alive_before) maybe_reset_shroud(is_amb, meas);
                t_cur += strike_dt;
                adv_shroud_cd(strike_dt);
                dark_cur = std::min(in->max_dark, dark_cur + 3.0 * p_rc(t_cur) * strike_dt);
                decay_and_trigger(strike_dt);
                if (alive_after == 0) break;
            }
        }

        prev_remnants = pack_remnants_dropped;
        double rem_hp = float_sum(enemies.begin(), enemies.end(), [](const CampEnemy& e) { return e.hp; }, comp_sum);
        double cleared_hp_frac = std::clamp(1.0 - rem_hp / std::max(1.0, in->pack_total_hp * in->hp_scale), 0.0, 1.0);
        bool pack_cleared = rem_hp <= 1e-6;
        double pack_actual_t = std::max(1e-6, t_cur - pack_start_t);
        double pack_eff_t = pack_cleared ? pack_actual_t : (pack_actual_t / std::max(0.05, cleared_hp_frac));
        if (meas) {
            double her_delta = out->cap_herald - herald_before;
            double hoc_delta = m_cap_herald_chayula - hoc_before;
            if (in->ho_chayula_active && hoc_delta > 1e-9) ++out->packs_with_chayula_damage;
            bool prim_her = (in->herald_mode != 0) ? (her_delta - hoc_delta > 1e-9) : (hoc_delta > 1e-9);
            if (prim_her) ++out->packs_with_herald_damage;
            if (her_delta > 1e-9 || out->cap_grasp > grasp_before || out->cap_extra > extra_before) ++out->packs_with_secondary_damage;
            bool any_nr_sh = false;
            for (int i = 0; i < n_tmpl; ++i) {
                const auto& e = enemies[i];
                bool kb_nh = (e.killed_by == 1 || e.killed_by == 2 || e.killed_by == 3 || e.killed_by == 5);
                bool fr_ch = e.frozen || (in->ring_polcirkeln && e.chilled);
                if (e.rarity != 2 && fr_ch && kb_nh) any_nr_sh = true;
                if (fr_ch && kb_nh) {
                    ++out->non_herald_shatters;
                    if (e.rarity == 0) ++out->white_shatters;
                    else if (e.rarity == 1) ++out->magic_shatters;
                    else if (e.rarity == 2) ++out->rare_shatters;
                }
                if (e.hp <= 1e-9) {
                    if (e.rarity == 0) ++out->m_whites_killed;
                    else if (e.rarity == 1) ++out->m_magics_killed;
                    else if (e.rarity == 2) ++out->m_rares_killed;
                }
            }
            if (any_nr_sh) ++out->packs_with_non_rare_shatter;
            m_actual_time += pack_actual_t;
            m_eff_time += pack_eff_t;
            out->m_swings_sum += pack_swings;
            if (pack_cleared) ++out->m_packs_cleared;
            out->m_surviving_hp_frac_sum += 1.0 - cleared_hp_frac;
        }

        // Exact O(1) steady-state fixed-point early-exit after pack_i >= 8 (well past meas packs 2..5)
        if (!in->disable_fixed_point_exit && pack_i >= 8 && pack_i < n_packs_run - 1 && ml.recoups.empty()) {
            PackFpSnap cur_s;
            cur_s.pack_i = pack_i;
            cur_s.t_cur = t_cur;
            cur_s.ml_cur = ml.cur;
            cur_s.ml_lag = t_cur - ml.now_t;
            cur_s.ml_regen_mult = ml.regen_rate_mult;
            cur_s.ml_flask_rate = ml.flask_rate_s;
            cur_s.cl_mana_overflow = cl_mana_overflow;
            cur_s.cl_reg_flask_charges = cl_reg_flask_charges;
            cur_s.cl_reg_flask_rem = (cl_reg_flask_until_t > t_cur + 1e-9) ? (cl_reg_flask_until_t - t_cur) : -1.0;
            cur_s.dark_cur = dark_cur;
            cur_s.shroud_uses_cl = shroud_uses_cl;
            cur_s.shroud_rech_cl = shroud_rech_cl;
            cur_s.in_stealth_cl = in_stealth_cl;
            cur_s.prev_remnants = prev_remnants;
            cur_s.hot_bolts_rem = hot_bolts_rem;
            cur_s.ib_rem = (ib_until_t > t_cur + 1e-9) ? (ib_until_t - t_cur) : -1.0;
            cur_s.anc_rem = (bon_ancestral_ready_t > t_cur + 1e-9) ? (bon_ancestral_ready_t - t_cur) : -1.0;
            cur_s.clear_meta_energy = clear_meta_energy;
            cur_s.bv_age = in->use_blade_vortex ? std::min(100.0, t_cur - bv_last_created_t) : 100.0;
            for (const auto& lv : ml.leeches) {
                if (lv.t > ml.now_t + 1e-12) cur_s.leeches_rel.push_back({lv.t - t_cur, lv.v});
            }
            for (const auto& se : shades_cur) {
                cur_s.shades_rel.push_back({se.t, std::max(0.0, se.v - t_cur), se.vol_hit, se.at_pack});
            }
            cur_s.bv_blades_dur = bv_blades_dur;
            for (const auto& ev : ee_ev_cur) {
                if (ev.t > t_cur + 1e-9) cur_s.ee_rel.push_back({ev.t - t_cur, ev.v});
            }
            for (const auto& ev : cl_mr_cd_events) {
                if (ev.t > t_cur + 1e-9) cur_s.mr_rel.push_back({ev.t - t_cur, ev.v});
            }
            {
                const TimeVal* bd = cl_blazing_events.data();
                size_t bn = cl_blazing_events.size();
                for (size_t bi = 0; bi < bn; ++bi) {
                    if (bd[bi].t > t_cur + 1e-9) cur_s.blaz_rel.push_back({bd[bi].t - t_cur, bd[bi].v});
                }
            }
            {
                const TimeVal* rd = rec_nc.data();
                size_t rn = rec_nc.size();
                double r_cut = t_cur - 4.0 - 1e-9;
                for (size_t ri = 0; ri < rn; ++ri) {
                    if (rd[ri].t >= r_cut) cur_s.rec_nc_rel.push_back({rd[ri].t - t_cur, rd[ri].v});
                }
            }
            cur_s.oom_events = ml.oom_events;
            cur_s.m_chakra_time = out->m_chakra_time;
            cur_s.m_chakra_tot_time = out->m_chakra_tot_time;
            cur_s.m_mana_spend = out->m_mana_spend;
            cur_s.meta_comet_clear_procs = out->meta_comet_clear_procs;
            cur_s.bv_blades_created = out->bv_blades_created;
            cur_s.ml_total_spent = ml.total_spent;
            cur_s.ml_total_drain_deficit = ml.total_drain_deficit;
            cur_s.ml_total_regen_effective = ml.total_regen_effective;
            cur_s.ml_total_leech_effective = ml.total_leech_effective;
            cur_s.ml_total_instant_leech = ml.total_instant_leech;
            cur_s.ml_total_recoup_effective = ml.total_recoup_effective;
            cur_s.ml_total_on_hit_effective = ml.total_on_hit_effective;
            cur_s.ml_total_flask_effective = ml.total_flask_effective;
            for (int si = 0; si < 4; ++si) {
                cur_s.paid_delta[si] = out->paid_delta[si];
                cur_s.failed_delta[si] = out->failed_delta[si];
                cur_s.spend_delta[si] = out->spend_delta[si];
            }

            bool jumped = false;
            for (int si = static_cast<int>(fp_snaps.size()) - 1; si >= 0; --si) {
                const auto& prev_s = fp_snaps[static_cast<size_t>(si)];
                if (cur_s.oom_events == prev_s.oom_events && fp_state_eq(cur_s, prev_s)) {
                    int period = pack_i - prev_s.pack_i;
                    int rem_packs = (n_packs_run - 1) - pack_i;
                    int k_full = (period > 0) ? (rem_packs / period) : 0;
                    if (k_full >= 1) {
                        double shift_t = static_cast<double>(k_full) * (t_cur - prev_s.t_cur);
                        double dk = static_cast<double>(k_full);
                        t_cur += shift_t;
                        ml.now_t += shift_t;
                        for (auto& lv : ml.leeches) lv.t += shift_t;
                        if (cl_reg_flask_until_t > 0.0) cl_reg_flask_until_t += shift_t;
                        if (ib_until_t > 0.0) ib_until_t += shift_t;
                        if (bon_ancestral_ready_t > 0.0) bon_ancestral_ready_t += shift_t;
                        if (bv_last_created_t > -1e8) bv_last_created_t += shift_t;
                        for (auto& se : shades_cur) se.v += shift_t;
                        for (auto& ev : ee_ev_cur) ev.t += shift_t;
                        for (auto& ev : cl_mr_cd_events) ev.t += shift_t;
                        {
                            // Shift EvQueue entries by rebuilding with shifted timestamps
                            EvQueue<TimeVal> nb;
                            const TimeVal* bd = cl_blazing_events.data();
                            for (size_t bi = 0; bi < cl_blazing_events.size(); ++bi) {
                                nb.push_back({bd[bi].t + shift_t, bd[bi].v});
                            }
                            cl_blazing_events = std::move(nb);
                        }
                        {
                            EvQueue<TimeVal> nr;
                            const TimeVal* rd = rec_nc.data();
                            for (size_t ri = 0; ri < rec_nc.size(); ++ri) {
                                nr.push_back({rd[ri].t + shift_t, rd[ri].v});
                            }
                            rec_nc = std::move(nr);
                        }
                        out->m_chakra_time += dk * (cur_s.m_chakra_time - prev_s.m_chakra_time);
                        out->m_chakra_tot_time += dk * (cur_s.m_chakra_tot_time - prev_s.m_chakra_tot_time);
                        out->m_mana_spend += dk * (cur_s.m_mana_spend - prev_s.m_mana_spend);
                        out->meta_comet_clear_procs += k_full * (cur_s.meta_comet_clear_procs - prev_s.meta_comet_clear_procs);
                        out->bv_blades_created += k_full * (cur_s.bv_blades_created - prev_s.bv_blades_created);
                        ml.total_spent += dk * (cur_s.ml_total_spent - prev_s.ml_total_spent);
                        ml.total_drain_deficit += dk * (cur_s.ml_total_drain_deficit - prev_s.ml_total_drain_deficit);
                        ml.total_regen_effective += dk * (cur_s.ml_total_regen_effective - prev_s.ml_total_regen_effective);
                        ml.total_leech_effective += dk * (cur_s.ml_total_leech_effective - prev_s.ml_total_leech_effective);
                        ml.total_instant_leech += dk * (cur_s.ml_total_instant_leech - prev_s.ml_total_instant_leech);
                        ml.total_recoup_effective += dk * (cur_s.ml_total_recoup_effective - prev_s.ml_total_recoup_effective);
                        ml.total_on_hit_effective += dk * (cur_s.ml_total_on_hit_effective - prev_s.ml_total_on_hit_effective);
                        ml.total_flask_effective += dk * (cur_s.ml_total_flask_effective - prev_s.ml_total_flask_effective);
                        if (in->record_shared_ledgers) {
                            for (int jj = 0; jj < 4; ++jj) {
                                out->paid_delta[jj] += k_full * (cur_s.paid_delta[jj] - prev_s.paid_delta[jj]);
                                out->failed_delta[jj] += k_full * (cur_s.failed_delta[jj] - prev_s.failed_delta[jj]);
                                out->spend_delta[jj] += dk * (cur_s.spend_delta[jj] - prev_s.spend_delta[jj]);
                            }
                        }
                        pack_i += k_full * period;
                        fp_snaps.clear();
                        jumped = true;
                        break;
                    }
                }
            }
            if (!jumped) {
                if (fp_snaps.size() >= 4) fp_snaps.erase(fp_snaps.begin());
                fp_snaps.push_back(std::move(cur_s));
            }
        }
    }

    adv_m(t_cur);
    out->t_end = t_cur;
    out->eff_dur = std::max(1e-6, m_eff_time);
    out->act_dur = std::max(1e-6, m_actual_time);
    out->ambush_dmg_sample = ambush_dmg_sample;
    out->ambush_dark_sample = ambush_dark_sample;
    out->least_ambush_mult = std::isfinite(least_ambush_mult) ? least_ambush_mult : -1.0;
    out->ml_pool_max = ml.pool_max;
    out->ml_cur = ml.cur;
    out->ml_start_pool = ml.start_pool;
    out->ml_min_pool = ml.min_pool;
    out->ml_oom_events = ml.oom_events;
    out->ml_total_spent = ml.total_spent;
    out->ml_total_drain_deficit = ml.total_drain_deficit;
    out->ml_total_regen_effective = ml.total_regen_effective;
    out->ml_total_leech_effective = ml.total_leech_effective;
    out->ml_total_instant_leech = ml.total_instant_leech;
    out->ml_total_recoup_effective = ml.total_recoup_effective;
    out->ml_total_on_hit_effective = ml.total_on_hit_effective;
    out->ml_total_flask_effective = ml.total_flask_effective;
}

void inv_eval_active_ignites_step(
    int32_t n_ignites,
    const double* exp_t,
    const double* base_dps,
    const double* prob_w,
    double t_start,
    double dt_s,
    double* out_ignited_dt,
    double* out_ign_energy
) {
    std::vector<ActiveIgniteCpp> igs;
    if (n_ignites > 0 && exp_t && base_dps && prob_w) {
        igs.reserve(static_cast<size_t>(n_ignites));
        for (int32_t i = 0; i < n_ignites; ++i) {
            igs.push_back({exp_t[i], base_dps[i], prob_w[i]});
        }
    }
    double idt = 0.0, ien = 0.0;
    eval_active_ignites_step_cpp(igs, t_start, dt_s, idt, ien);
    if (out_ignited_dt) *out_ignited_dt = idt;
    if (out_ign_energy) *out_ign_energy = ien;
}

}  // extern "C"
