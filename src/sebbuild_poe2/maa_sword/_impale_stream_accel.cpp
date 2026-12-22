// C++17 accelerator for JointTirelessImpaleTracker.
// Compiled on demand with -O3 -std=c++17 -shared -fPIC -ffp-contract=off.
#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <utility>
#include <vector>

namespace {

constexpr int META_BITS = 26;
constexpr uint64_t META_MASK = (1ULL << META_BITS) - 1ULL;
constexpr int CHARGE_SHIFT = 18;
constexpr uint64_t CHARGE_MASK = 0xFFULL << CHARGE_SHIFT;
constexpr uint64_t CHARGE_UNIT = 1ULL << CHARGE_SHIFT;
constexpr uint64_t INIT_META = (1ULL << 0) | (1ULL << 3) | (1ULL << 6) | (1ULL << 9) | (1ULL << 12);

inline uint64_t dbl_bits(double v) {
    // Normalize -0.0 to +0.0 just like Python float hash/equality.
    if (v == 0.0) v = 0.0;
    uint64_t u = 0;
    std::memcpy(&u, &v, sizeof(u));
    return u;
}

// Match host Python builtin sum(): Neumaier compensated summation on 3.12+,
// naive left-to-right summation on 3.11.
template <typename It, typename Fn>
inline double float_sum(It first, It last, Fn&& fn, bool compensated) noexcept {
    if (!compensated) {
        double s = 0.0;
        for (; first != last; ++first) {
            s += fn(*first);
        }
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

using Queue = std::vector<std::pair<double, double>>;

struct QSlice {
    uint32_t chunk;
    uint32_t off;
    uint32_t len;
    uint64_t hash;
};

static inline size_t mix_u64(uint64_t k) noexcept {
    k ^= k >> 33;
    k *= 0xff51afd7ed558ccdULL;
    k ^= k >> 33;
    k *= 0xc4ceb9fe1a85ec53ULL;
    k ^= k >> 33;
    return static_cast<size_t>(k);
}

inline uint64_t hash_queue(const std::pair<double, double>* p, size_t n) noexcept {
    uint64_t h = 1469598103934665603ULL;
    for (size_t i = 0; i < n; ++i) {
        h ^= dbl_bits(p[i].first);
        h *= 1099511628211ULL;
        h ^= dbl_bits(p[i].second);
        h *= 1099511628211ULL;
    }
    return static_cast<uint64_t>(mix_u64(h));
}

struct ExtRes {
    bool valid = false;
    uint64_t qid_new_sh = 0;
    double pre_d = 0.0;
    double ew = 0.0;
    double s0 = -1.0;
    double w0 = 0.0;
    uint32_t ext_off = 0;
    uint32_t ext_len = 0;
};



// Insertion-order-preserving flat map for small-to-medium state distributions.
// Uses generation tags so clear() is O(1) without touching the slot array.
struct OrderedStateMap {
    struct Bucket {
        int32_t pos;
        uint32_t gen;
    };
    std::vector<std::pair<uint64_t, double>> entries;
    std::vector<Bucket> slots;
    size_t mask = 0;
    uint32_t cur_gen = 1;

    explicit OrderedStateMap(size_t init_cap = 256) {
        slots.assign(init_cap, {0, 0});
        mask = init_cap - 1;
        entries.reserve(init_cap / 2);
    }

    void clear() noexcept {
        entries.clear();
        if (++cur_gen == 0) {
            std::memset(slots.data(), 0, slots.size() * sizeof(Bucket));
            cur_gen = 1;
        }
    }

    void rehash(size_t new_cap) {
        slots.assign(new_cap, {0, 0});
        mask = new_cap - 1;
        cur_gen = 1;
        for (int32_t i = 0; i < static_cast<int32_t>(entries.size()); ++i) {
            size_t idx = mix_u64(entries[i].first) & mask;
            while (slots[idx].gen == cur_gen) idx = (idx + 1) & mask;
            slots[idx] = {i, cur_gen};
        }
    }

    inline void add(uint64_t k, double v) {
        if ((entries.size() + 1) * 10 >= slots.size() * 6) {
            rehash(slots.size() * 2);
        }
        size_t idx = mix_u64(k) & mask;
        const uint32_t g = cur_gen;
        while (true) {
            if (slots[idx].gen != g) {
                slots[idx] = {static_cast<int32_t>(entries.size()), g};
                entries.emplace_back(k, v);
                return;
            }
            int32_t pos = slots[idx].pos;
            if (entries[pos].first == k) {
                entries[pos].second += v;
                return;
            }
            idx = (idx + 1) & mask;
        }
    }

    void swap(OrderedStateMap& other) noexcept {
        entries.swap(other.entries);
        slots.swap(other.slots);
        std::swap(mask, other.mask);
        std::swap(cur_gen, other.cur_gen);
    }
};

// Generation-cleared flat open-addressed map uint64_t -> uint64_t (zero per-entry heap nodes).
struct FlatU64Map {
    struct Slot {
        uint64_t key;
        uint64_t val;
        uint32_t gen;
    };
    std::vector<Slot> slots;
    size_t mask = 0;
    size_t count = 0;
    uint32_t cur_gen = 1;

    explicit FlatU64Map(size_t init_cap = 256) {
        slots.assign(init_cap, {0, 0, 0});
        mask = init_cap - 1;
    }

    void clear() noexcept {
        count = 0;
        if (++cur_gen == 0) {
            std::memset(slots.data(), 0, slots.size() * sizeof(Slot));
            cur_gen = 1;
        }
    }

    void rehash(size_t new_cap) {
        std::vector<Slot> next(new_cap, {0, 0, 0});
        size_t nmask = new_cap - 1;
        const uint32_t g = cur_gen;
        for (const auto& s : slots) {
            if (s.gen == g) {
                size_t idx = mix_u64(s.key) & nmask;
                while (next[idx].gen == 1) idx = (idx + 1) & nmask;
                next[idx] = {s.key, s.val, 1};
            }
        }
        slots.swap(next);
        mask = nmask;
        cur_gen = 1;
    }

    inline bool find(uint64_t k, uint64_t& out) const noexcept {
        size_t idx = mix_u64(k) & mask;
        const uint32_t g = cur_gen;
        while (true) {
            const Slot& s = slots[idx];
            if (s.gen != g) return false;
            if (s.key == k) {
                out = s.val;
                return true;
            }
            idx = (idx + 1) & mask;
        }
    }

    inline void emplace(uint64_t k, uint64_t v) {
        if ((count + 1) * 10 >= slots.size() * 6) {
            rehash(slots.size() * 2);
        }
        size_t idx = mix_u64(k) & mask;
        const uint32_t g = cur_gen;
        while (slots[idx].gen == g) {
            if (slots[idx].key == k) {
                slots[idx].val = v;
                return;
            }
            idx = (idx + 1) & mask;
        }
        slots[idx] = {k, v, g};
        ++count;
    }
};

// Allocation-free bottom-up stable merge sort descending on pair.second.
inline void stable_sort_desc_second(
    std::vector<std::pair<uint64_t, double>>& a,
    std::vector<std::pair<uint64_t, double>>& buf
) {
    const size_t n = a.size();
    if (n <= 1) return;
    if (n <= 32) {
        for (size_t i = 1; i < n; ++i) {
            auto cur = a[i];
            size_t j = i;
            while (j > 0 && cur.second > a[j - 1].second) {
                a[j] = a[j - 1];
                --j;
            }
            a[j] = cur;
        }
        return;
    }
    if (buf.size() < n) buf.resize(n);
    auto* src = a.data();
    auto* dst = buf.data();
    for (size_t width = 1; width < n; width <<= 1) {
        for (size_t lo = 0; lo < n; lo += (width << 1)) {
            size_t mid = std::min(lo + width, n);
            size_t hi = std::min(lo + (width << 1), n);
            size_t i = lo, j = mid, k = lo;
            while (i < mid && j < hi) {
                if (src[j].second > src[i].second) {
                    dst[k++] = src[j++];
                } else {
                    dst[k++] = src[i++];
                }
            }
            while (i < mid) dst[k++] = src[i++];
            while (j < hi) dst[k++] = src[j++];
        }
        std::swap(src, dst);
    }
    if (src != a.data()) {
        std::copy_n(src, n, a.data());
    }
}

// Fixed-block arena for queue pairs: zero reallocation/copying on growth, stable pointers per chunk.
struct ChunkedPairArena {
    static constexpr size_t CHUNK_CAP = 65536;
    std::vector<std::unique_ptr<std::pair<double, double>[]>> chunks;
    size_t cur_cap = 0;
    size_t cur_used = 0;

    inline std::pair<uint32_t, uint32_t> append(const std::pair<double, double>* p, size_t len) {
        if (len == 0) return {0, 0};
        if (chunks.empty() || cur_used + len > cur_cap) {
            size_t cap = std::max(CHUNK_CAP, len);
            chunks.push_back(std::make_unique<std::pair<double, double>[]>(cap));
            cur_cap = cap;
            cur_used = 0;
        }
        uint32_t cidx = static_cast<uint32_t>(chunks.size() - 1);
        uint32_t off = static_cast<uint32_t>(cur_used);
        std::copy_n(p, len, chunks[cidx].get() + off);
        cur_used += len;
        return {cidx, off};
    }

    inline const std::pair<double, double>* ptr(uint32_t chunk, uint32_t off) const noexcept {
        return chunks.empty() ? nullptr : (chunks[chunk].get() + off);
    }
};

// Open-addressed table mapping queue contents (stored in QueuePool::arena) -> qid.
// Rehashes using integer offsets so arena growth never invalidates entries.
struct QueuePool {
    double max_stacks;
    double max_st_m;
    bool compensated_sum;
    ChunkedPairArena arena;
    std::vector<QSlice> q_slices;
    std::vector<double> q_weights;
    std::vector<uint8_t> q_exact;
    std::vector<double> q_full_tail;
    std::vector<int32_t> q_buckets;
    size_t q_mask = 0;
    std::vector<int32_t> ext1_idx;
    std::vector<ExtRes> ext1_entries;
    std::vector<std::pair<double, double>> ext_arena;
    FlatU64Map val_to_id{256};
    uint64_t next_val_id = 0;
    FlatU64Map push_cache{8192};
    FlatU64Map round_cache{256};
    Queue scratch_q;
    Queue scratch_ext;

    explicit QueuePool(double max_st, bool comp_sum)
        : max_stacks(max_st), max_st_m(max_st - 1e-12), compensated_sum(comp_sum) {
        ext_arena.reserve(1024);
        q_slices.reserve(8192);
        q_weights.reserve(8192);
        q_exact.reserve(8192);
        q_full_tail.reserve(8192);
        ext1_idx.reserve(8192);
        ext1_entries.reserve(2048);
        q_buckets.assign(16384, -1);
        q_mask = 16383;
        uint64_t h0 = hash_queue(nullptr, 0);
        q_slices.push_back({0, 0, 0, h0});
        q_buckets[static_cast<size_t>(h0) & q_mask] = 0;
        q_weights.push_back(0.0);
        q_exact.push_back(std::fabs(max_st - std::nearbyint(max_st)) <= 1e-12 ? 1 : 0);
        q_full_tail.push_back(-1.0);
        ext1_idx.push_back(-1);
    }

    inline const std::pair<double, double>* q_data(uint64_t qid) const noexcept {
        const QSlice& sl = q_slices[qid];
        return arena.ptr(sl.chunk, sl.off);
    }
    inline uint32_t q_len(uint64_t qid) const noexcept {
        return q_slices[qid].len;
    }

    void rehash_q(size_t new_cap) {
        q_buckets.assign(new_cap, -1);
        q_mask = new_cap - 1;
        for (int32_t i = 0; i < static_cast<int32_t>(q_slices.size()); ++i) {
            size_t idx = static_cast<size_t>(q_slices[i].hash) & q_mask;
            while (q_buckets[idx] != -1) idx = (idx + 1) & q_mask;
            q_buckets[idx] = i;
        }
    }

    uint64_t intern_q_buf(const std::pair<double, double>* p, size_t len, double weight, bool exact) {
        uint64_t h = hash_queue(p, len);
        if ((q_slices.size() + 1) * 10 >= q_buckets.size() * 6) {
            rehash_q(q_buckets.size() * 2);
        }
        size_t idx = static_cast<size_t>(h) & q_mask;
        while (true) {
            int32_t pos = q_buckets[idx];
            if (pos == -1) {
                uint64_t qid = static_cast<uint64_t>(q_slices.size());
                auto [cidx, off] = arena.append(p, len);
                double ft = -1.0;
                if (len > 0 && weight >= max_st_m) {
                    ft = exact ? (p[len - 1].first + 1e-9) : (p[len - 1].first - 1e-9);
                }
                q_slices.push_back({cidx, off, static_cast<uint32_t>(len), h});
                q_weights.push_back(weight);
                q_exact.push_back(exact ? 1 : 0);
                ext1_idx.push_back(-1);
                q_full_tail.push_back(ft);
                q_buckets[idx] = static_cast<int32_t>(qid);
                return qid;
            }
            const QSlice& sl = q_slices[pos];
            if (sl.hash == h && sl.len == len) {
                bool eq = true;
                const auto* ep = arena.ptr(sl.chunk, sl.off);
                for (size_t i = 0; i < len; ++i) {
                    if (ep[i].first != p[i].first || ep[i].second != p[i].second) {
                        eq = false;
                        break;
                    }
                }
                if (eq) {
                    uint64_t qid = static_cast<uint64_t>(pos);
                    if (weight >= 0.0 && q_weights[qid] < 0.0) {
                        q_weights[qid] = weight;
                        if (exact) q_exact[qid] = 1;
                        if (len > 0 && weight >= max_st_m) {
                            q_full_tail[qid] = q_exact[qid] ? (p[len - 1].first + 1e-9) : (p[len - 1].first - 1e-9);
                        }
                    }
                    return qid;
                }
            }
            idx = (idx + 1) & q_mask;
        }
    }

    inline double push_1_exact_into(uint64_t qid, double val, double old_w, Queue& out) const {
        out.clear();
        const size_t n = q_len(qid);
        if (n == 0) {
            out.emplace_back(val, 1.0);
            return 1.0;
        }
        const auto* q = q_data(qid);
        if (old_w < max_stacks) {
            for (size_t idx = 0; idx < n; ++idx) {
                double s = q[idx].first;
                double sw = q[idx].second;
                double diff = s - val;
                if (diff <= 1e-9) {
                    if (diff >= -1e-9) {
                        out.insert(out.end(), q, q + idx);
                        out.emplace_back(s, sw + 1.0);
                        out.insert(out.end(), q + idx + 1, q + n);
                        return old_w + 1.0;
                    }
                    out.insert(out.end(), q, q + idx);
                    out.emplace_back(val, 1.0);
                    out.insert(out.end(), q + idx, q + n);
                    return old_w + 1.0;
                }
            }
            out.insert(out.end(), q, q + n);
            out.emplace_back(val, 1.0);
            return old_w + 1.0;
        }
        double ls = q[n - 1].first;
        double lw = q[n - 1].second;
        if (val <= ls + 1e-9) {
            out.insert(out.end(), q, q + n);
            return max_stacks;
        }
        const size_t n_m1 = n - 1;
        bool has_tail = lw > 1.0;
        for (size_t idx = 0; idx < n_m1; ++idx) {
            double s = q[idx].first;
            double sw = q[idx].second;
            double diff = s - val;
            if (diff <= 1e-9) {
                if (diff >= -1e-9) {
                    out.insert(out.end(), q, q + idx);
                    out.emplace_back(s, sw + 1.0);
                    out.insert(out.end(), q + idx + 1, q + n_m1);
                    if (has_tail) out.emplace_back(ls, lw - 1.0);
                    return max_stacks;
                }
                out.insert(out.end(), q, q + idx);
                out.emplace_back(val, 1.0);
                out.insert(out.end(), q + idx, q + n_m1);
                if (has_tail) out.emplace_back(ls, lw - 1.0);
                return max_stacks;
            }
        }
        out.insert(out.end(), q, q + n_m1);
        out.emplace_back(val, 1.0);
        if (has_tail) out.emplace_back(ls, lw - 1.0);
        return max_stacks;
    }

    inline double push_w_into(uint64_t qid, double val, double w, double old_w, Queue& out) const {
        out.clear();
        const size_t n = q_len(qid);
        const auto* q = q_data(qid);
        if (val <= 1e-9 || w <= 1e-12) {
            if (n > 0) out.insert(out.end(), q, q + n);
            return old_w;
        }
        if (n == 0 && w <= max_stacks + 1e-12) {
            out.emplace_back(val, w);
            return w;
        }
        if (old_w >= max_st_m && n > 0 && val < q[n - 1].first - 1e-9) {
            out.insert(out.end(), q, q + n);
            return old_w;
        }
        if (old_w >= 0.0 && old_w + w <= max_stacks - 1e-6) {
            for (size_t idx = 0; idx < n; ++idx) {
                double s = q[idx].first;
                double sw = q[idx].second;
                double diff = s - val;
                if (-1e-9 <= diff && diff <= 1e-9) {
                    out.insert(out.end(), q, q + idx);
                    out.emplace_back(s, sw + w);
                    out.insert(out.end(), q + idx + 1, q + n);
                    return old_w + w;
                }
                if (diff < -1e-9) {
                    out.insert(out.end(), q, q + idx);
                    out.emplace_back(val, w);
                    out.insert(out.end(), q + idx, q + n);
                    return old_w + w;
                }
            }
            if (n > 0) out.insert(out.end(), q, q + n);
            out.emplace_back(val, w);
            return old_w + w;
        }
        if (n > 0) out.insert(out.end(), q, q + n);
        bool merged = false;
        size_t insert_idx = out.size();
        for (size_t idx = 0; idx < out.size(); ++idx) {
            double s = out[idx].first;
            double sw = out[idx].second;
            double diff = s - val;
            if (-1e-9 <= diff && diff <= 1e-9) {
                out[idx] = {s, sw + w};
                merged = true;
                break;
            }
            if (diff < -1e-9) {
                insert_idx = idx;
                break;
            }
        }
        if (!merged) {
            out.insert(out.begin() + insert_idx, {val, w});
        }
        double tot_w = float_sum(out.begin(), out.end(), [](const auto& kv) { return kv.second; }, compensated_sum);
        while (tot_w > max_stacks + 1e-12 && !out.empty()) {
            double excess = tot_w - max_stacks;
            double ls = out.back().first;
            double lw = out.back().second;
            if (lw <= excess + 1e-12) {
                tot_w -= lw;
                out.pop_back();
            } else {
                out.back() = {ls, lw - excess};
                tot_w = max_stacks;
            }
        }
        return tot_w;
    }

    inline const ExtRes& get_ext1(uint64_t qid) {
        int32_t eid = ext1_idx[qid];
        if (eid >= 0) return ext1_entries[static_cast<size_t>(eid)];
        const size_t n = q_len(qid);
        const auto* q = q_data(qid);
        scratch_q.clear();
        scratch_ext.clear();
        double pre_d = 0.0;
        double ew = 0.0;
        if (n > 0) {
            double s0 = q[0].first;
            double sw0 = q[0].second;
            if (sw0 > 1.0 + 1e-12) {
                scratch_q.emplace_back(s0, sw0 - 1.0);
                if (n > 1) scratch_q.insert(scratch_q.end(), q + 1, q + n);
                pre_d = s0;
                ew = 1.0;
                scratch_ext.emplace_back(s0, 1.0);
            } else if (sw0 >= 1.0 - 1e-12) {
                if (n > 1) scratch_q.insert(scratch_q.end(), q + 1, q + n);
                pre_d = s0 * sw0;
                ew = sw0;
                scratch_ext.emplace_back(s0, sw0);
            } else {
                double rem = 1.0;
                size_t idx = 0;
                while (idx < n && rem > 1e-12) {
                    double s = q[idx].first;
                    double sw = q[idx].second;
                    if (sw <= rem + 1e-12) {
                        pre_d += s * sw;
                        ew += sw;
                        scratch_ext.emplace_back(s, sw);
                        rem -= sw;
                        ++idx;
                    } else {
                        pre_d += s * rem;
                        ew += rem;
                        scratch_ext.emplace_back(s, rem);
                        scratch_q.emplace_back(s, sw - rem);
                        rem = 0.0;
                        ++idx;
                        break;
                    }
                }
                if (idx < n) scratch_q.insert(scratch_q.end(), q + idx, q + n);
            }
        }
        bool is_ex = q_exact[qid] != 0;
        double old_w = q_weights[qid];
        double nw = (old_w >= 0.0) ? (old_w - ew) : -1.0;
        uint64_t qid_new = intern_q_buf(scratch_q.data(), scratch_q.size(), nw, is_ex);
        int32_t new_eid = static_cast<int32_t>(ext1_entries.size());
        ext1_idx[qid] = new_eid;
        ext1_entries.emplace_back();
        ExtRes& er = ext1_entries[static_cast<size_t>(new_eid)];
        er.valid = true;
        er.qid_new_sh = qid_new << META_BITS;
        er.pre_d = pre_d;
        er.ew = ew;
        if (scratch_ext.size() == 1) {
            er.s0 = scratch_ext[0].first;
            er.w0 = scratch_ext[0].second;
            er.ext_off = 0;
            er.ext_len = 0;
        } else {
            er.s0 = -1.0;
            er.w0 = 0.0;
            er.ext_off = static_cast<uint32_t>(ext_arena.size());
            er.ext_len = static_cast<uint32_t>(scratch_ext.size());
            ext_arena.insert(ext_arena.end(), scratch_ext.begin(), scratch_ext.end());
        }
        return er;
    }

    inline uint64_t get_val_id_hi(double v) {
        uint64_t bits = dbl_bits(v);
        uint64_t vid = 0;
        if (val_to_id.find(bits, vid)) return vid;
        vid = next_val_id++ << 32;
        val_to_id.emplace(bits, vid);
        return vid;
    }

    inline double round2(double v) {
        uint64_t bits = dbl_bits(v);
        uint64_t cached = 0;
        if (round_cache.find(bits, cached)) {
            double rv = 0.0;
            std::memcpy(&rv, &cached, sizeof(rv));
            return rv;
        }
        double rv = v;
        if (std::isfinite(v) && std::fabs(v) < 4503599627370496.0) {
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
        }
        uint64_t rv_bits = 0;
        std::memcpy(&rv_bits, &rv, sizeof(rv_bits));
        round_cache.emplace(bits, rv_bits);
        return rv;
    }
};

struct Tracker {
    double p_mit_imp;
    int max_emp_charges;
    double p_tireless_keep;
    double max_stacks;
    double max_st_m;
    int max_states;
    double impale_store_frac;
    double fully_broken_inc;
    std::shared_ptr<QueuePool> pool;
    OrderedStateMap states{512};
    OrderedStateMap nxt{512};
    OrderedStateMap prune_out{512};
    // Reusable scratch buffers for prune_and_store_nxt (zero per-hit heap allocations).
    std::vector<std::pair<uint64_t, double>> sort_buf;
    std::vector<uint64_t> bk_order;
    std::vector<int32_t> bk_head;
    std::vector<int32_t> bk_tail;
    FlatU64Map bk_idx{128};
    std::vector<std::pair<uint64_t, double>> tail_items;
    std::vector<int32_t> tail_next;
    OrderedStateMap prune_acc{128};
    std::vector<std::pair<double, double>> prune_m_items;
    double stored_total = 0.0;
    double extracted_total = 0.0;
    double peak_stacks = 0.0;
    int max_state_count = 1;
    double tail_merged_mass_max_step = 0.0;
    int tail_merge_steps = 0;
    double last_capped_phys = 0.0;

    Tracker(
        double p_mit, int max_ec, double p_tk, double max_st, int max_s, double store_f, double fb_inc,
        bool comp_sum, Tracker* shared
    )
        : p_mit_imp(p_mit),
          max_emp_charges(max_ec),
          p_tireless_keep(p_tk),
          max_stacks(max_st),
          max_st_m(max_st - 1e-12),
          max_states(max_s),
          impale_store_frac(store_f),
          fully_broken_inc(fb_inc) {
        if (shared && std::fabs(shared->max_stacks - max_st) <= 1e-12 && shared->pool->compensated_sum == comp_sum) {
            pool = shared->pool;
        } else {
            pool = std::make_shared<QueuePool>(max_st, comp_sum);
        }
        states.add(INIT_META, 1.0);
    }

    double total_weight() {
        double tot = 0.0;
        auto& qw = pool->q_weights;
        for (const auto& kv : states.entries) {
            uint64_t qid = kv.first >> META_BITS;
            if (qid) {
                double w = qw[qid];
                if (w < 0.0) {
                    w = 0.0;
                    const auto* p = pool->q_data(qid);
                    uint32_t n = pool->q_len(qid);
                    w = float_sum(p, p + n, [](const auto& item) { return item.second; }, pool->compensated_sum);
                    qw[qid] = w;
                }
                tot += kv.second * w;
            }
        }
        return tot;
    }

    void prune_and_store_nxt() {
        if (max_states > 0 && static_cast<int>(nxt.entries.size()) > max_states) {
            auto& ranked = nxt.entries;
            stable_sort_desc_second(ranked, sort_buf);
            const size_t keep_n = std::min(ranked.size(), static_cast<size_t>(std::max(16, max_states - 32)));
            prune_out.clear();
            for (size_t i = 0; i < keep_n; ++i) {
                prune_out.add(ranked[i].first, ranked[i].second);
            }
            // Preserve tail_groups insertion order just like Python dict.
            bk_order.clear();
            bk_head.clear();
            bk_tail.clear();
            bk_idx.clear();
            tail_items.clear();
            tail_next.clear();
            double step_merged_p = 0.0;
            for (size_t i = keep_n; i < ranked.size(); ++i) {
                uint64_t sk = ranked[i].first;
                double prob = ranked[i].second;
                uint64_t bk = sk & META_MASK;
                int32_t node_i = static_cast<int32_t>(tail_items.size());
                tail_items.emplace_back(sk >> META_BITS, prob);
                tail_next.push_back(-1);
                uint64_t gi = 0;
                if (!bk_idx.find(bk, gi)) {
                    gi = static_cast<uint64_t>(bk_order.size());
                    bk_idx.emplace(bk, gi);
                    bk_order.push_back(bk);
                    bk_head.push_back(node_i);
                    bk_tail.push_back(node_i);
                } else {
                    tail_next[bk_tail[gi]] = node_i;
                    bk_tail[gi] = node_i;
                }
            }
            const bool comp_sum = pool->compensated_sum;
            for (size_t gi = 0; gi < bk_order.size(); ++gi) {
                uint64_t bk = bk_order[gi];
                double grp_p = 0.0;
                if (!comp_sum) {
                    for (int32_t ni = bk_head[gi]; ni != -1; ni = tail_next[ni]) {
                        grp_p += tail_items[ni].second;
                    }
                } else {
                    double s = 0.0;
                    double c = 0.0;
                    for (int32_t ni = bk_head[gi]; ni != -1; ni = tail_next[ni]) {
                        double x = tail_items[ni].second;
                        double t = s + x;
                        if (std::fabs(s) >= std::fabs(x)) {
                            c += (s - t) + x;
                        } else {
                            c += (x - t) + s;
                        }
                        s = t;
                    }
                    grp_p = s + c;
                }
                if (grp_p <= 0.0) continue;
                step_merged_p += grp_p;
                prune_acc.clear();
                for (int32_t ni = bk_head[gi]; ni != -1; ni = tail_next[ni]) {
                    const auto& ip = tail_items[ni];
                    uint64_t qid = ip.first;
                    if (!qid) continue;
                    double w_scale = ip.second / grp_p;
                    const auto* qp = pool->q_data(qid);
                    uint32_t qn = pool->q_len(qid);
                    for (uint32_t qi = 0; qi < qn; ++qi) {
                        double rv = pool->round2(qp[qi].first);
                        double w_add = qp[qi].second * w_scale;
                        if (rv > 1e-9 && w_add > 1e-12) {
                            prune_acc.add(dbl_bits(rv), w_add);
                        }
                    }
                }
                uint64_t merged_qid = 0;
                if (!prune_acc.entries.empty()) {
                    prune_m_items.clear();
                    for (const auto& akv : prune_acc.entries) {
                        double rv = 0.0;
                        std::memcpy(&rv, &akv.first, sizeof(rv));
                        prune_m_items.emplace_back(rv, akv.second);
                    }
                    std::sort(prune_m_items.begin(), prune_m_items.end(), [](const auto& a, const auto& b) {
                        if (a.first != b.first) return a.first > b.first;
                        return a.second > b.second;
                    });
                    double tot_w = float_sum(
                        prune_m_items.begin(), prune_m_items.end(), [](const auto& mi) { return mi.second; }, comp_sum
                    );
                    while (tot_w > max_stacks + 1e-12 && !prune_m_items.empty()) {
                        double excess = tot_w - max_stacks;
                        double ls = prune_m_items.back().first;
                        double lw = prune_m_items.back().second;
                        if (lw <= excess + 1e-12) {
                            tot_w -= lw;
                            prune_m_items.pop_back();
                        } else {
                            prune_m_items.back() = {ls, lw - excess};
                            tot_w = max_stacks;
                        }
                    }
                    merged_qid = pool->intern_q_buf(prune_m_items.data(), prune_m_items.size(), -1.0, false);
                }
                prune_out.add((merged_qid << META_BITS) | bk, grp_p);
            }
            if (step_merged_p > 0.0) {
                if (step_merged_p > tail_merged_mass_max_step) tail_merged_mass_max_step = step_merged_p;
                ++tail_merge_steps;
            }
            states.swap(prune_out);
        } else {
            states.swap(nxt);
        }
        int sz = static_cast<int>(states.entries.size());
        if (sz > max_state_count) max_state_count = sz;
    }
};

}  // namespace

extern "C" {

void* impale_tracker_new(
    double p_mit_imp,
    int max_emp_charges,
    double p_tireless_keep,
    double max_stacks,
    int max_states,
    double impale_store_frac,
    double fully_broken_inc,
    int compensated_sum,
    void* shared_pool_tracker
) {
    return new Tracker(
        p_mit_imp, max_emp_charges, p_tireless_keep, max_stacks, max_states, impale_store_frac, fully_broken_inc,
        compensated_sum != 0, static_cast<Tracker*>(shared_pool_tracker)
    );
}

void impale_tracker_free(void* ptr) {
    delete static_cast<Tracker*>(ptr);
}

void impale_tracker_reset_charges(void* ptr, int target_c) {
    auto* t = static_cast<Tracker*>(ptr);
    uint64_t target_bits = static_cast<uint64_t>(target_c) << CHARGE_SHIFT;
    uint64_t clear_c = ~CHARGE_MASK;
    t->nxt.clear();
    for (const auto& kv : t->states.entries) {
        t->nxt.add((kv.first & clear_c) | target_bits, kv.second);
    }
    t->prune_and_store_nxt();
}

void impale_tracker_clear_stance(void* ptr, int stance_ch) {
    auto* t = static_cast<Tracker*>(ptr);
    uint64_t st_clear = ~(1ULL << (15 + stance_ch));
    t->nxt.clear();
    for (const auto& kv : t->states.entries) {
        t->nxt.add(kv.first & st_clear, kv.second);
    }
    t->prune_and_store_nxt();
}

double impale_tracker_start_cast(
    void* ptr,
    int slot,
    double pu,
    double ps,
    int record_stance,
    int record_secondary_stance,
    int inherit_secondary_stance
) {
    auto* t = static_cast<Tracker*>(ptr);
    double pk = t->p_tireless_keep;
    t->nxt.clear();
    double p_emp_num = 0.0;

    int slot_shift = slot * 3;
    uint64_t slot_clear = ~(7ULL << slot_shift);
    uint64_t fl_un_on = 1ULL << slot_shift;
    uint64_t fl_emp_on = 2ULL << slot_shift;
    uint64_t fl_un_off = 3ULL << slot_shift;
    uint64_t fl_emp_off = 4ULL << slot_shift;

    uint64_t rec_st_bit = (record_stance >= 0) ? (1ULL << (15 + record_stance)) : 0ULL;
    uint64_t rec_st_clear = ~rec_st_bit;
    uint64_t rec_sec_bit = (record_secondary_stance >= 0) ? (1ULL << (15 + record_secondary_stance)) : 0ULL;
    uint64_t rec_sec_clear = ~rec_sec_bit;
    uint64_t inh_sec_bit = (inherit_secondary_stance >= 0) ? (1ULL << (15 + inherit_secondary_stance)) : 0ULL;

    bool has_skip = pu < 1.0 - 1e-12;
    bool has_use = pu > 1e-12;
    double p_skip_f = 1.0 - pu;
    bool has_pk = pk > 1e-12;
    double p_n_pk = 1.0 - pk;
    bool has_n_pk = p_n_pk > 1e-12;
    bool has_ps = ps > 1e-12;
    double p_n_ps = 1.0 - ps;
    bool has_n_ps = p_n_ps > 1e-12;

    if (inh_sec_bit) {
        for (const auto& kv : t->states.entries) {
            uint64_t sk = kv.first;
            double prob = kv.second;
            if (has_skip) {
                t->nxt.add((sk & slot_clear) & rec_st_clear, prob * p_skip_f);
            }
            if (has_use) {
                double p_use = prob * pu;
                uint64_t base = (sk | rec_st_bit) & slot_clear;
                uint64_t c = (sk >> CHARGE_SHIFT) & 0xFFULL;
                if (base & inh_sec_bit) {
                    uint64_t base_sec = base | rec_sec_bit;
                    if (c == 0) {
                        t->nxt.add(base_sec | fl_un_on, p_use);
                    } else {
                        p_emp_num += p_use;
                        uint64_t k_keep = base_sec | fl_emp_on;
                        if (has_pk) t->nxt.add(k_keep, p_use * pk);
                        if (has_n_pk) t->nxt.add(k_keep - CHARGE_UNIT, p_use * p_n_pk);
                    }
                } else {
                    uint64_t base_sec = base & rec_sec_clear;
                    if (c == 0) {
                        t->nxt.add(base_sec | fl_un_off, p_use);
                    } else {
                        p_emp_num += p_use;
                        uint64_t k_keep = base_sec | fl_emp_off;
                        if (has_pk) t->nxt.add(k_keep, p_use * pk);
                        if (has_n_pk) t->nxt.add(k_keep - CHARGE_UNIT, p_use * p_n_pk);
                    }
                }
            }
        }
    } else {
        for (const auto& kv : t->states.entries) {
            uint64_t sk = kv.first;
            double prob = kv.second;
            if (has_skip) {
                t->nxt.add((sk & slot_clear) & rec_st_clear, prob * p_skip_f);
            }
            if (has_use) {
                double p_use = prob * pu;
                uint64_t base = (sk | rec_st_bit) & slot_clear;
                uint64_t c = (sk >> CHARGE_SHIFT) & 0xFFULL;
                if (c == 0) {
                    if (has_ps) t->nxt.add((base | rec_sec_bit) | fl_un_on, p_use * ps);
                    if (has_n_ps) t->nxt.add((base & rec_sec_clear) | fl_un_off, p_use * p_n_ps);
                } else {
                    p_emp_num += p_use;
                    if (has_pk) {
                        double pm = p_use * pk;
                        if (has_ps) t->nxt.add((base | rec_sec_bit) | fl_emp_on, pm * ps);
                        if (has_n_ps) t->nxt.add((base & rec_sec_clear) | fl_emp_off, pm * p_n_ps);
                    }
                    if (has_n_pk) {
                        double pm = p_use * p_n_pk;
                        uint64_t base_dec = base - CHARGE_UNIT;
                        if (has_ps) t->nxt.add((base_dec | rec_sec_bit) | fl_emp_on, pm * ps);
                        if (has_n_ps) t->nxt.add((base_dec & rec_sec_clear) | fl_emp_off, pm * p_n_ps);
                    }
                }
            }
        }
    }
    t->prune_and_store_nxt();
    return has_use ? (p_emp_num / pu) : 0.0;
}

void impale_tracker_finish_cast(void* ptr, int slot, int clear_stance) {
    auto* t = static_cast<Tracker*>(ptr);
    int slot_shift = slot * 3;
    uint64_t clear_mask = ~(7ULL << slot_shift);
    if (clear_stance >= 0) clear_mask &= ~(1ULL << (15 + clear_stance));
    uint64_t slot_zero = 1ULL << slot_shift;
    t->nxt.clear();
    for (const auto& kv : t->states.entries) {
        t->nxt.add((kv.first & clear_mask) | slot_zero, kv.second);
    }
    t->prune_and_store_nxt();
}

void impale_tracker_process_hit(
    void* ptr,
    int slot,
    double hp,
    double emp_pre_mit_phys,
    int can_push_emp,
    int use_slot_skip,
    int require_secondary,
    int has_base_extract,
    double base_extract_phys_hit,
    int has_base_emp,
    double base_emp_phys_hit,
    double boss_armour,
    int fully_broken_armour,
    int return_combined_phys,
    double phys_taken_mult,
    double leech_hit_cap,
    double nonphys_emp_hit,
    double nonphys_extract_hit,
    double* out_val1,
    double* out_val2,
    double* out_last_capped
) {
    auto* t = static_cast<Tracker*>(ptr);
    if (hp <= 1e-9) {
        t->last_capped_phys = 0.0;
        *out_val1 = 0.0;
        *out_val2 = 0.0;
        *out_last_capped = 0.0;
        return;
    }
    double emp_val = (can_push_emp && emp_pre_mit_phys > 1e-6) ? (t->impale_store_frac * emp_pre_mit_phys) : 0.0;
    bool can_push = emp_val > 1e-9;
    int push_code = can_push ? 1 : 3;
    int code_by_raw[8] = {0, 0, 0, 0, 0, 0, 0, 0};
    if (require_secondary) {
        code_by_raw[0] = 0; code_by_raw[1] = 2; code_by_raw[2] = push_code; code_by_raw[3] = 0; code_by_raw[4] = 0;
    } else if (use_slot_skip) {
        code_by_raw[0] = 0; code_by_raw[1] = 2; code_by_raw[2] = push_code; code_by_raw[3] = 2; code_by_raw[4] = push_code;
    } else {
        code_by_raw[0] = push_code; code_by_raw[1] = 2; code_by_raw[2] = push_code; code_by_raw[3] = 2; code_by_raw[4] = push_code;
    }

    double ar = boss_armour;
    double broken_m = (fully_broken_armour ? (1.0 + t->fully_broken_inc) : 1.0) * phys_taken_mult;
    bool use_nl_ar = has_base_extract && (ar > 0.0) && !fully_broken_armour;
    bool use_broken_scale = has_base_extract || return_combined_phys;
    double cap_leech = leech_hit_cap;
    bool track_leech = cap_leech > 0.0;
    double np_e_hit = nonphys_emp_hit > 0.0 ? nonphys_emp_hit : 0.0;
    double np_u_hit = nonphys_extract_hit > 0.0 ? nonphys_extract_hit : 0.0;
    double out_scale = (use_broken_scale ? broken_m : 1.0) * t->p_mit_imp;
    double h_unemp = (has_base_extract && base_extract_phys_hit > 0.0) ? base_extract_phys_hit : 0.0;
    double h_emp = has_base_emp ? (base_emp_phys_hit > 0.0 ? base_emp_phys_hit : 0.0) : h_unemp;

    double mit_u_pre = h_unemp;
    double mit_e_pre = h_emp;
    if (use_nl_ar) {
        if (h_unemp > 0.0) {
            double dr_u = ar / (ar + 10.0 * h_unemp);
            if (dr_u > 0.75) dr_u = 0.75;
            mit_u_pre = h_unemp * (1.0 - dr_u);
        } else {
            mit_u_pre = 0.0;
        }
        if (return_combined_phys && h_emp > 0.0) {
            double dr_e = ar / (ar + 10.0 * h_emp);
            if (dr_e > 0.75) dr_e = 0.75;
            mit_e_pre = h_emp * (1.0 - dr_e);
        } else {
            mit_e_pre = 0.0;
        }
    }
    double cap_e_pre = 0.0;
    double cap_u_pre = 0.0;
    if (track_leech) {
        double p_e_s = mit_e_pre * out_scale;
        double t_e_s = p_e_s + np_e_hit;
        cap_e_pre = (t_e_s <= cap_leech) ? p_e_s : (cap_leech * (p_e_s / t_e_s));
        double p_u_s = mit_u_pre * out_scale;
        double t_u_s = p_u_s + np_u_hit;
        cap_u_pre = (t_u_s <= cap_leech) ? p_u_s : (cap_leech * (p_u_s / t_u_s));
    }

    bool full_hp = hp >= 1.0 - 1e-12;
    double miss_hp = 1.0 - hp;
    int slot_shift = slot * 3;
    QueuePool* pool = t->pool.get();
    uint64_t val_id_hi = can_push ? pool->get_val_id_hi(emp_val) : 0ULL;

    t->nxt.clear();
    double exp_pre = 0.0;
    double exp_base_phys = 0.0;
    double exp_capped_phys = 0.0;
    double exp_ext_w = 0.0;
    double exp_push_w = 0.0;

    for (const auto& kv : t->states.entries) {
        uint64_t sk = kv.first;
        double prob = kv.second;
        int code = code_by_raw[(sk >> slot_shift) & 7];
        double p_hit = full_hp ? prob : (prob * hp);
        if (code == 0) {
            t->nxt.add(sk, prob);
        } else if (code == 3) {
            if (return_combined_phys) exp_base_phys += p_hit * mit_e_pre;
            if (track_leech) exp_capped_phys += p_hit * cap_e_pre;
            t->nxt.add(sk, prob);
        } else if (code == 1) {
            if (return_combined_phys) exp_base_phys += p_hit * mit_e_pre;
            if (track_leech) exp_capped_phys += p_hit * cap_e_pre;
            uint64_t qid = sk >> META_BITS;
            if (emp_val < pool->q_full_tail[qid]) {
                t->nxt.add(sk, p_hit);
                if (!full_hp) t->nxt.add(sk, prob * miss_hp);
            } else {
                uint64_t pkey = val_id_hi | qid;
                uint64_t qid_sh = 0;
                if (!pool->push_cache.find(pkey, qid_sh)) {
                    bool is_ex = pool->q_exact[qid] != 0;
                    double new_w = is_ex
                        ? pool->push_1_exact_into(qid, emp_val, pool->q_weights[qid], pool->scratch_q)
                        : pool->push_w_into(qid, emp_val, 1.0, pool->q_weights[qid], pool->scratch_q);
                    uint64_t qid_hit = pool->intern_q_buf(pool->scratch_q.data(), pool->scratch_q.size(), new_w, is_ex);
                    qid_sh = qid_hit << META_BITS;
                    pool->push_cache.emplace(pkey, qid_sh);
                }
                uint64_t kh = qid_sh | (sk & META_MASK);
                t->nxt.add(kh, p_hit);
                if (!full_hp) t->nxt.add(sk, prob * miss_hp);
            }
            exp_push_w += p_hit;
        } else {
            // code == 2
            if (return_combined_phys) exp_base_phys += p_hit * mit_u_pre;
            uint64_t qid = sk >> META_BITS;
            if (!qid) {
                if (track_leech) exp_capped_phys += p_hit * cap_u_pre;
                t->nxt.add(sk, prob);
            } else {
                const ExtRes& er = pool->get_ext1(qid);
                uint64_t kh = er.qid_new_sh | (sk & META_MASK);
                t->nxt.add(kh, p_hit);
                if (!full_hp) t->nxt.add(sk, prob * miss_hp);
                if (use_nl_ar) {
                    if (er.s0 >= 0.0) {
                        double comb = h_unemp + er.s0;
                        double dr_c = ar / (ar + 10.0 * comb);
                        if (dr_c > 0.75) dr_c = 0.75;
                        double mit_c = comb * (1.0 - dr_c);
                        exp_pre += p_hit * er.w0 * (mit_c - mit_u_pre);
                        if (track_leech) {
                            double p_c_s = mit_c * out_scale;
                            double t_c_s = p_c_s + np_u_hit;
                            double c_c_s = (t_c_s <= cap_leech) ? p_c_s : (cap_leech * (p_c_s / t_c_s));
                            exp_capped_phys += p_hit * (er.w0 * c_c_s + (1.0 - er.w0) * cap_u_pre);
                        }
                    } else {
                        double delta_d = 0.0;
                        double cap_acc = 0.0;
                        const auto* ep = pool->ext_arena.data() + er.ext_off;
                        for (uint32_t ei_i = 0; ei_i < er.ext_len; ++ei_i) {
                            const auto& ei = ep[ei_i];
                            double comb = h_unemp + ei.first;
                            double dr_c = ar / (ar + 10.0 * comb);
                            if (dr_c > 0.75) dr_c = 0.75;
                            double mit_c = comb * (1.0 - dr_c);
                            delta_d += ei.second * (mit_c - mit_u_pre);
                            if (track_leech) {
                                double p_c_s = mit_c * out_scale;
                                double t_c_s = p_c_s + np_u_hit;
                                double c_c_s = (t_c_s <= cap_leech) ? p_c_s : (cap_leech * (p_c_s / t_c_s));
                                cap_acc += ei.second * c_c_s;
                            }
                        }
                        exp_pre += p_hit * delta_d;
                        if (track_leech) {
                            double rem_w = 1.0 - er.ew;
                            if (rem_w < 0.0) rem_w = 0.0;
                            exp_capped_phys += p_hit * (cap_acc + rem_w * cap_u_pre);
                        }
                    }
                } else {
                    exp_pre += p_hit * er.pre_d;
                    if (track_leech) {
                        if (er.s0 >= 0.0) {
                            double p_c_s = (h_unemp + er.s0) * out_scale;
                            double t_c_s = p_c_s + np_u_hit;
                            double c_c_s = (t_c_s <= cap_leech) ? p_c_s : (cap_leech * (p_c_s / t_c_s));
                            exp_capped_phys += p_hit * (er.w0 * c_c_s + (1.0 - er.w0) * cap_u_pre);
                        } else {
                            double cap_acc = 0.0;
                            const auto* ep = pool->ext_arena.data() + er.ext_off;
                            for (uint32_t ei_i = 0; ei_i < er.ext_len; ++ei_i) {
                                const auto& ei = ep[ei_i];
                                double p_c_s = (h_unemp + ei.first) * out_scale;
                                double t_c_s = p_c_s + np_u_hit;
                                double c_c_s = (t_c_s <= cap_leech) ? p_c_s : (cap_leech * (p_c_s / t_c_s));
                                cap_acc += ei.second * c_c_s;
                            }
                            double rem_w = 1.0 - er.ew;
                            if (rem_w < 0.0) rem_w = 0.0;
                            exp_capped_phys += p_hit * (cap_acc + rem_w * cap_u_pre);
                        }
                    }
                }
                exp_ext_w += p_hit * er.ew;
            }
        }
    }

    t->prune_and_store_nxt();
    if (exp_push_w > 1e-12) {
        t->stored_total += exp_push_w;
        if (t->peak_stacks < t->max_st_m) {
            double tw = t->total_weight();
            if (tw > t->peak_stacks) t->peak_stacks = tw;
        }
    }
    if (exp_ext_w > 1e-12) {
        t->extracted_total += exp_ext_w;
    }
    t->last_capped_phys = exp_capped_phys;
    *out_last_capped = exp_capped_phys;
    double imp_delta_out = exp_pre * out_scale;
    if (return_combined_phys) {
        *out_val1 = (exp_base_phys + exp_pre) * out_scale;
        *out_val2 = imp_delta_out;
    } else {
        *out_val1 = imp_delta_out;
        *out_val2 = 0.0;
    }
}

double impale_tracker_total_weight(void* ptr) {
    return static_cast<Tracker*>(ptr)->total_weight();
}

void impale_tracker_charge_dist(void* ptr, double* out_buf, int buf_len) {
    if (!ptr || !out_buf || buf_len <= 0) return;
    auto* t = static_cast<Tracker*>(ptr);
    std::memset(out_buf, 0, sizeof(double) * static_cast<size_t>(buf_len));
    for (const auto& kv : t->states.entries) {
        int c = static_cast<int>((kv.first >> CHARGE_SHIFT) & 0xFFULL);
        if (c >= 0 && c < buf_len) out_buf[c] += kv.second;
    }
}

void impale_tracker_get_stats(
    void* ptr,
    double* out_stored,
    double* out_extracted,
    double* out_peak,
    int* out_max_states,
    double* out_tail_max,
    int* out_tail_steps,
    double* out_last_capped
) {
    auto* t = static_cast<Tracker*>(ptr);
    *out_stored = t->stored_total;
    *out_extracted = t->extracted_total;
    *out_peak = t->peak_stacks;
    *out_max_states = t->max_state_count;
    *out_tail_max = t->tail_merged_mass_max_step;
    *out_tail_steps = t->tail_merge_steps;
    *out_last_capped = t->last_capped_phys;
}

int impale_tracker_state_count(void* ptr) {
    return static_cast<int>(static_cast<Tracker*>(ptr)->states.entries.size());
}

void impale_tracker_get_states(void* ptr, uint64_t* out_keys, double* out_probs, int cap) {
    if (!ptr || !out_keys || !out_probs || cap <= 0) return;
    auto* t = static_cast<Tracker*>(ptr);
    int n = std::min(cap, static_cast<int>(t->states.entries.size()));
    for (int i = 0; i < n; ++i) {
        out_keys[i] = t->states.entries[i].first;
        out_probs[i] = t->states.entries[i].second;
    }
}

// ---------------------------------------------------------------------------
// Whole-pass MAA event loop accelerator (`maa_sword/engine.py::_run_event_pass`).
// Eliminates per-hit ctypes calls while reusing the exact same Tracker state.
// ---------------------------------------------------------------------------

enum EventKind : int32_t {
    EK_OTHER = 0,
    EK_COST_ICRY = 1,
    EK_COST_WC = 2,
    EK_COST_SB = 3,
    EK_COST_BB = 4,
    EK_WC_STRIKE = 5,
    EK_WC_SAND_EMP = 6,
    EK_WC_SAND_UN = 7,
    EK_CYC_HIT = 8,
    EK_CYC_WAVE = 9,
    EK_BC_HIT = 10,
    EK_SS_HIT = 11,
    EK_SS_DISK = 12,
    EK_BB_HIT = 13,
    EK_BB_EXPL = 14,
    EK_SB_HIT = 15,
    EK_ENG_HIT = 16,
};

enum HitKey : int {
    HK_WC_ST_E = 0,
    HK_WC_ST_U = 1,
    HK_WC_SN_E = 2,
    HK_WC_SN_U = 3,
    HK_CYC_E = 4,
    HK_CYC_U = 5,
    HK_CYC_E_EL = 6,
    HK_CYC_U_EL = 7,
    HK_CYC_E_OH = 8,
    HK_CYC_U_OH = 9,
    HK_CYC_E_EL_OH = 10,
    HK_CYC_U_EL_OH = 11,
    HK_BC_U = 12,
    HK_BW_E = 13,
    HK_BW_U = 14,
    HK_BW_E_EL = 15,
    HK_BW_U_EL = 16,
    HK_SS_E = 17,
    HK_SS_U = 18,
    HK_SSD_E = 19,
    HK_SSD_U = 20,
    HK_BBS_E = 21,
    HK_BBS_U = 22,
    HK_BBE_E = 23,
    HK_BBE_U = 24,
    HK_SB_E = 25,
    HK_SB_U = 26,
    HK_ENG_S_U = 27,
    HK_ENG_E_U = 28,
    HK_COUNT = 29,
};

struct EventPassInput {
    int32_t n_ev;
    int32_t n_cyc;
    int32_t n_bc_wins;
    int32_t phase_mode;  // 0=high, 1=low, 2=causal_ttk

    int32_t track_leech_pass;
    int32_t disable_ele_shock;
    int32_t any_impale_active;
    int32_t eff_malice_impale;
    int32_t wc_has_impale;
    int32_t sb_has_impale;
    int32_t use_imp_cache;
    int32_t rec_imp_cache;
    int32_t has_cached_leech_f;
    int32_t use_imp_s_cache;
    int32_t rec_imp_s_cache;
    int32_t cold_leech_enabled;
    int32_t has_mixed_dw_ll;
    int32_t has_mixed_dw_ml;
    int32_t is_dw;
    int32_t has_bereks_grip;
    int32_t is_sand_wc_blood_cyc;
    int32_t enemy_fully_broken_armour;
    int32_t use_ws1_ruin;
    int32_t has_timed_inc;
    int32_t wc_has_combo_finisher;
    int32_t wc_has_culmination;
    int32_t cyc_has_mom;
    int32_t cyc_has_burg;
    int32_t can_bleed_phys;
    int32_t bleed_crimson_assault;
    int32_t max_emp_charges;
    int32_t hi_hb_diff;
    int32_t hi_h0s_diff;
    int32_t hi_hbs_diff;
    int32_t lo_hb_diff;
    int32_t lo_h0s_diff;
    int32_t lo_hbs_diff;
    int32_t releases_cap;

    double tot_sched_t;
    double boss_eff_hp;
    double low_life_dmg_threshold;
    double eff_boss_armour;
    double broken_phys_m;
    double leech_cap_v;
    double alt_ll_ratio_life;
    double alt_ll_ratio_mana;
    double mh_ll_ratio;
    double mh_ml_ratio;
    double oh_ll_ratio;
    double oh_ml_ratio;
    double mark_cond_inc_frac;
    double mark_cond_inc_frac_ll;
    double mark_cond_inc_frac_ws1;
    double mark_cond_inc_frac_ws1_ll;
    double hit_chance;
    double hit_chance_ws1;
    double t_2m;
    double bleed_dur_s;
    double bleed_base_mag_mult;
    double bleed_aggravate_chance;
    double bleed_chance_frac_ws1;
    double bleed_chance_frac_ws2;
    double bb_20q_bleed_more;
    double init_imp_dmg_f;
    double init_imp_dmg_s;

    void* imp_f;
    void* imp_s;

    // Event arrays (length n_ev)
    const double* ev_t;
    const int32_t* ev_k;
    const double* ev_v;
    const uint8_t* ev_ws1;
    const int32_t* ev_ci;
    const double* ev_buff_mults;
    const double* ev_hc_mults;
    const double* ev_mark_cons;
    const double* ev_emp_probs;
    const double* ev_bleed_probs;
    const double* ev_ow_probs;
    const double* ev_timed_inc;
    const uint8_t* ev_is_last_cid;

    // Cycle arrays (length n_cyc)
    const double* cyc_p_blood;
    const double* cyc_p_sand;
    const uint8_t* cyc_combo_ready;
    const int32_t* cyc_combo_stacks;
    const double* cyc_wc_burgeon_m;
    const double* cyc_wc_rf2_m;
    const double* cyc_wc_swing_t;
    const double* cyc_t_cyc_start;
    const uint8_t* cyc_cyc_ac_boosted;
    const double* cyc_cyc_rf2_m;

    // BC ground windows (length n_bc_wins)
    const double* bc_ws;
    const double* bc_we;

    // Hit tables: [4 * HK_COUNT * 3] each (0=h0, 1=hb, 2=h0_s, 3=hb_s)
    const double* hits_hi;
    const double* hits_lo;
    // Cold fractions: [HK_COUNT] each; < 0 means None/absent
    const double* cf_hi;
    const double* cf_lo;

    // Optional cache / output arrays (length n_ev, nullable when unused)
    double* cached_phys_f;
    double* cached_leech_f;
    double* cached_phys_s;
    double* ev_leech_phys;
    double* ev_leech_life;
    double* ev_leech_mana;

    // Optional releases output (length releases_cap)
    double* rel_t;
    double* rel_swing;
    double* rel_dmg;

    // Attrition (`act_str.lua:AttritionPlayer`): Hit-only ramp + Unique Cull
    int32_t use_attrition;
    double attr_max_pct;
    double attr_cull_s;

    // Causal per-event Blazing Critical (`sup_int.lua:SupportBlazingCriticalPlayer`, nullable when inactive)
    const double* ev_bc_probs;
    const double* bc_delta_hi;
    const double* bc_delta_lo;

    // Chronological Parried debuff Attack-damage-taken multiplier (`Keywords.txt:4144-4152`, nullable when inactive)
    const double* ev_parried_mults;
};

struct EventPassOutput {
    double imp_dmg_f;
    double imp_dmg_s;
    double cum_d;
    double cum_ds;
    double tail_d;
    double tail_ds;
    double tail_hit_base;
    double tail_hit_base_s;
    double tail_bleed_d;
    double ttk_v;
    double wc_tot;
    double sec_tot;
    double sb_tot;
    double bleed_dps;
    double imp_f_prob_sum;
    int32_t shock_ev_hit_cnt;
    int32_t shock_ev_tot_cnt;
    int32_t cyc_el_hits_pass;
    int32_t cyc_tot_hits_pass;
    int32_t n_releases;
};

static inline void interp_triple_cpp(
    const double* tbl,
    const double* bctbl,
    int32_t hb_diff,
    int32_t h0s_diff,
    int32_t hbs_diff,
    int key,
    double p_bl,
    double ti_frac,
    double p_bc,
    double& a0,
    double& b0,
    double& c0
) noexcept {
    constexpr int STRIDE = HK_COUNT * 3;
    const double* p0 = tbl + key * 3;
    a0 = p0[0];
    b0 = p0[1];
    c0 = p0[2];
    if (p_bl > 1e-12 && hb_diff) {
        const double* p1 = tbl + STRIDE + key * 3;
        a0 += p_bl * (p1[0] - a0);
        b0 += p_bl * (p1[1] - b0);
        c0 += p_bl * (p1[2] - c0);
    }
    if (ti_frac > 1e-12 && h0s_diff) {
        const double* ps0 = tbl + 2 * STRIDE + key * 3;
        double as0 = ps0[0];
        double bs0 = ps0[1];
        double cs0 = ps0[2];
        if (p_bl > 1e-12 && hbs_diff) {
            const double* ps1 = tbl + 3 * STRIDE + key * 3;
            as0 += p_bl * (ps1[0] - as0);
            bs0 += p_bl * (ps1[1] - bs0);
            cs0 += p_bl * (ps1[2] - cs0);
        }
        a0 += ti_frac * (as0 - a0);
        b0 += ti_frac * (bs0 - b0);
        c0 += ti_frac * (cs0 - c0);
    }
    if (p_bc > 1e-12 && bctbl) {
        double bd0 = bctbl[key];
        if (p_bl > 1e-12 && hb_diff) {
            bd0 += p_bl * (bctbl[HK_COUNT + key] - bd0);
        }
        if (ti_frac > 1e-12 && h0s_diff) {
            double bds0 = bctbl[2 * HK_COUNT + key];
            if (p_bl > 1e-12 && hbs_diff) {
                bds0 += p_bl * (bctbl[3 * HK_COUNT + key] - bds0);
            }
            bd0 += ti_frac * (bds0 - bd0);
        }
        a0 += p_bc * bd0;
    }
}

static inline double enemy_armour_red_cpp(double eff_ar, double scaled_hit, int32_t fully_broken) noexcept {
    if (eff_ar <= 0.0 || scaled_hit <= 0.0) return 0.0;
    if (fully_broken && eff_ar >= 0.0) return 0.0;
    double pct = eff_ar / (eff_ar + scaled_hit * 10.0) * 100.0;
    double dr = pct / 100.0;
    return dr < 0.75 ? dr : 0.75;
}

struct BleedInst {
    double expiry;
    double p_inf;
    double base_dps;
    double p_agg;
};

struct BleedSurvEv {
    double r;
    double f_new;
    double f_old;
};

static double expected_max_bleed_dps_cpp(
    const std::vector<BleedInst>& bl,
    std::vector<std::pair<double, double>>& pairs_buf,
    std::vector<BleedSurvEv>& ev_buf
) {
    size_t n_b = bl.size();
    if (n_b == 0) return 0.0;
    if (n_b == 1) {
        return bl[0].p_inf * bl[0].base_dps * (1.0 + bl[0].p_agg);
    }
    bool all_binary_agg = true;
    for (size_t i = 0; i < n_b; ++i) {
        double pa = bl[i].p_agg;
        if (pa > 1e-9 && pa < 1.0 - 1e-9) {
            all_binary_agg = false;
            break;
        }
    }
    if (all_binary_agg) {
        pairs_buf.resize(n_b);
        for (size_t i = 0; i < n_b; ++i) {
            pairs_buf[i] = {(bl[i].p_agg >= 0.5) ? (2.0 * bl[i].base_dps) : bl[i].base_dps, bl[i].p_inf};
        }
        std::stable_sort(pairs_buf.begin(), pairs_buf.end(), [](const auto& a, const auto& b) {
            return (-a.first) < (-b.first);
        });
        double exp_d = 0.0;
        double q_higher = 1.0;
        for (size_t i = 0; i < n_b; ++i) {
            exp_d += q_higher * pairs_buf[i].second * pairs_buf[i].first;
            q_higher *= 1.0 - pairs_buf[i].second;
            if (q_higher <= 1e-9) break;
        }
        return exp_d;
    }
    ev_buf.clear();
    ev_buf.reserve(n_b * 2);
    for (size_t i = 0; i < n_b; ++i) {
        double p_i = bl[i].p_inf;
        double d_i = bl[i].base_dps;
        double pa_i = bl[i].p_agg;
        double q_agg = 1.0 - p_i * pa_i;
        double q_base = 1.0 - p_i;
        if (pa_i > 1e-9) {
            ev_buf.push_back({2.0 * d_i, q_agg, 1.0});
            ev_buf.push_back({d_i, q_base, q_agg});
        } else {
            ev_buf.push_back({d_i, q_base, 1.0});
        }
    }
    std::stable_sort(ev_buf.begin(), ev_buf.end(), [](const auto& a, const auto& b) {
        return (-a.r) < (-b.r);
    });
    double exp_d = 0.0;
    double p_all_below = 1.0;
    int zero_cnt = 0;
    double prev_r = ev_buf[0].r;
    for (const auto& ev : ev_buf) {
        if (ev.r < prev_r) {
            double surv = (zero_cnt > 0) ? 1.0 : (1.0 - p_all_below);
            exp_d += (prev_r - ev.r) * surv;
            prev_r = ev.r;
            if (zero_cnt > 0 || p_all_below <= 1e-9) {
                exp_d += prev_r;
                return exp_d;
            }
        }
        if (ev.f_old <= 1e-12) {
            --zero_cnt;
        } else {
            p_all_below /= ev.f_old;
        }
        if (ev.f_new <= 1e-12) {
            ++zero_cnt;
        } else {
            p_all_below *= ev.f_new;
        }
    }
    if (prev_r > 0.0) {
        double surv = (zero_cnt > 0) ? 1.0 : (1.0 - p_all_below);
        exp_d += prev_r * surv;
    }
    return exp_d;
}

void impale_run_event_pass(const EventPassInput* in, EventPassOutput* out) {
    if (!in || !out) return;
    std::memset(out, 0, sizeof(*out));
    out->ttk_v = -1.0;
    out->imp_f_prob_sum = 1.0;
    const int32_t n_ev = in->n_ev > 0 ? in->n_ev : 0;
    int32_t n_cyc = in->n_cyc > 0 ? in->n_cyc : 0;
    int32_t n_bc_wins = in->n_bc_wins > 0 ? in->n_bc_wins : 0;
    const bool track_leech_pass = in->track_leech_pass != 0;
    const bool track_life_leech = track_leech_pass && (in->cold_leech_enabled || in->has_mixed_dw_ll);
    const bool track_mana_leech = track_leech_pass && in->has_mixed_dw_ml;
    const bool any_impale = in->any_impale_active != 0;
    const bool use_imp_cache = in->use_imp_cache != 0;
    const bool rec_imp_cache = in->rec_imp_cache != 0;
    const bool use_imp_s_cache = in->use_imp_s_cache != 0;
    const bool rec_imp_s_cache = in->rec_imp_s_cache != 0;
    const bool cold_leech = in->cold_leech_enabled != 0;
    const bool disable_shock = in->disable_ele_shock != 0;

    if (n_ev > 0) {
        if (!in->ev_t || !in->ev_k || !in->ev_v || !in->ev_ws1 || !in->ev_ci || !in->ev_buff_mults || !in->ev_hc_mults
            || !in->ev_mark_cons || !in->ev_emp_probs || !in->ev_bleed_probs || !in->ev_ow_probs || !in->ev_timed_inc
            || !in->ev_is_last_cid || !in->hits_hi || !in->hits_lo || !in->cf_hi || !in->cf_lo) {
            return;
        }
        if ((track_leech_pass && !in->ev_leech_phys) || (track_life_leech && !in->ev_leech_life)
            || (track_mana_leech && !in->ev_leech_mana)) {
            return;
        }
        if (any_impale) {
            if ((!use_imp_cache && !in->imp_f) || (!use_imp_s_cache && !in->imp_s)) return;
            if ((use_imp_cache || rec_imp_cache) && !in->cached_phys_f) return;
            if ((use_imp_s_cache || rec_imp_s_cache) && !in->cached_phys_s) return;
            if (in->has_cached_leech_f && !in->cached_leech_f) return;
        }
    }
    if (n_cyc > 0
        && (!in->cyc_p_blood || !in->cyc_p_sand || !in->cyc_combo_ready || !in->cyc_combo_stacks
            || !in->cyc_wc_burgeon_m || !in->cyc_wc_rf2_m || !in->cyc_wc_swing_t || !in->cyc_t_cyc_start
            || !in->cyc_cyc_ac_boosted || !in->cyc_cyc_rf2_m)) {
        n_cyc = 0;
    }
    if (n_bc_wins > 0 && (!in->bc_ws || !in->bc_we)) {
        n_bc_wins = 0;
    }

    if (track_leech_pass && in->ev_leech_phys && n_ev > 0) {
        std::memset(in->ev_leech_phys, 0, sizeof(double) * static_cast<size_t>(n_ev));
    }
    if (track_life_leech && in->ev_leech_life && n_ev > 0) {
        std::memset(in->ev_leech_life, 0, sizeof(double) * static_cast<size_t>(n_ev));
    }
    if (track_mana_leech && in->ev_leech_mana && n_ev > 0) {
        std::memset(in->ev_leech_mana, 0, sizeof(double) * static_cast<size_t>(n_ev));
    }
    if (any_impale && rec_imp_cache && !use_imp_cache && in->cached_phys_f && n_ev > 0) {
        std::memset(in->cached_phys_f, 0, sizeof(double) * static_cast<size_t>(n_ev));
    }
    if (any_impale && rec_imp_cache && !use_imp_cache && track_leech_pass && in->cached_leech_f && n_ev > 0) {
        std::memset(in->cached_leech_f, 0, sizeof(double) * static_cast<size_t>(n_ev));
    }
    if (any_impale && rec_imp_s_cache && !use_imp_s_cache && in->cached_phys_s && n_ev > 0) {
        std::memset(in->cached_phys_s, 0, sizeof(double) * static_cast<size_t>(n_ev));
    }

    double imp_dmg_f = in->init_imp_dmg_f;
    double imp_dmg_s = in->init_imp_dmg_s;
    double cum_d = 0.0;
    double cum_ds = 0.0;
    double cum_d_mid = 0.0;
    double cum_ds_mid = 0.0;
    double cum_hit_base = 0.0;
    double cum_hit_base_s = 0.0;
    double cum_hit_base_mid = 0.0;
    double cum_hit_base_s_mid = 0.0;
    double bleed_dmg_tot = 0.0;
    double bleed_dmg_mid = 0.0;
    const bool use_attrition = in->use_attrition != 0;
    const double attr_max_pct = in->attr_max_pct;
    const double attr_cull_s = in->attr_cull_s;
    double cur_attr_hit_m = 1.0;
    double cached_bdps = 0.0;
    bool bdps_dirty = false;
    const double t_mid_s = 0.5 * in->tot_sched_t;
    bool mid_rec = false;
    double ttk_v = -1.0;
    double t_prev = 0.0;
    double wc_tot = 0.0;
    double sec_tot = 0.0;
    double sb_tot = 0.0;
    int32_t cyc_started_ci = -1;
    double shock_until_t = -1.0;
    int32_t shock_ev_hit_cnt = 0;
    int32_t shock_ev_tot_cnt = 0;
    int32_t cyc_el_hits_pass = 0;
    int32_t cyc_tot_hits_pass = 0;
    int32_t n_releases = 0;

    std::vector<BleedInst> active_bleeds;
    active_bleeds.reserve(32);
    std::vector<std::pair<double, double>> pairs_buf;
    std::vector<BleedSurvEv> surv_buf;

    auto advance_bleed_to = [&](double t_to) {
        if (t_to <= t_prev + 1e-12) {
            t_prev = t_to;
            return;
        }
        if (active_bleeds.empty()) {
            if (!mid_rec && t_to >= t_mid_s - 1e-12) {
                cum_d_mid = cum_d;
                cum_ds_mid = cum_ds;
                cum_hit_base_mid = cum_hit_base;
                cum_hit_base_s_mid = cum_hit_base_s;
                bleed_dmg_mid = bleed_dmg_tot;
                mid_rec = true;
            }
            t_prev = t_to;
            return;
        }
        double tp = t_prev;
        double t_to_m = t_to - 1e-12;
        while (tp < t_to_m) {
            double tp_eps = tp + 1e-9;
            if (!active_bleeds.empty() && active_bleeds[0].expiry <= tp_eps) {
                size_t w = 0;
                for (size_t r = 0; r < active_bleeds.size(); ++r) {
                    if (active_bleeds[r].expiry > tp_eps) {
                        if (w != r) active_bleeds[w] = active_bleeds[r];
                        ++w;
                    }
                }
                active_bleeds.resize(w);
                bdps_dirty = true;
            }
            double tn = t_to;
            if (!mid_rec && tp < t_mid_s && t_mid_s < tn) {
                tn = t_mid_s;
            }
            if (!active_bleeds.empty()) {
                double ex0 = active_bleeds[0].expiry;
                if (ex0 > tp_eps && ex0 < t_to_m && ex0 < tn) {
                    tn = ex0;
                }
            }
            if (bdps_dirty) {
                cached_bdps = expected_max_bleed_dps_cpp(active_bleeds, pairs_buf, surv_buf);
                bdps_dirty = false;
            }
            if (cached_bdps > 0.0) {
                double seg_b = cached_bdps * (tn - tp);
                if (ttk_v < 0.0 && cum_d + seg_b >= in->boss_eff_hp) {
                    ttk_v = tp + (in->boss_eff_hp - cum_d) / cached_bdps;
                }
                bleed_dmg_tot += seg_b;
                cum_d += seg_b;
                cum_ds += seg_b;
            }
            if (!mid_rec && tn >= t_mid_s - 1e-12) {
                cum_d_mid = cum_d;
                cum_ds_mid = cum_ds;
                cum_hit_base_mid = cum_hit_base;
                cum_hit_base_s_mid = cum_hit_base_s;
                bleed_dmg_mid = bleed_dmg_tot;
                mid_rec = true;
            }
            tp = tn;
        }
        t_prev = t_to;
    };

    auto aggravate_active_bleeds = [&](double hit_prob_ev) {
        if (in->bleed_crimson_assault || in->bleed_aggravate_chance <= 1e-9 || active_bleeds.empty()) return;
        double hp_c = std::clamp(hit_prob_ev, 0.0, 1.0);
        double p_agg_h = std::min(1.0, in->bleed_aggravate_chance * hp_c);
        if (p_agg_h <= 1e-9) return;
        double keep_u = 1.0 - p_agg_h;
        bool changed = false;
        for (auto& item : active_bleeds) {
            if (item.p_agg < 1.0 - 1e-9) {
                item.p_agg = 1.0 - (1.0 - item.p_agg) * keep_u;
                changed = true;
            }
        }
        if (changed) bdps_dirty = true;
    };

    auto maybe_inflict_bleed = [&](double ev_t, double pre_mit_phys, double chance, double extra_bleed_more) {
        if (in->can_bleed_phys && pre_mit_phys > 1e-6 && chance > 1e-9) {
            double p_inf = std::clamp(chance, 0.0, 1.0);
            double base_rate = pre_mit_phys * in->bleed_base_mag_mult * extra_bleed_more;
            if (base_rate > 1e-6) {
                double ex_new = ev_t + in->bleed_dur_s;
                double p_agg_init = in->bleed_crimson_assault ? 1.0 : 0.0;
                if (p_inf >= 1.0 - 1e-9 && !active_bleeds.empty()) {
                    size_t w = 0;
                    for (size_t r = 0; r < active_bleeds.size(); ++r) {
                        const auto& x = active_bleeds[r];
                        if (!(x.expiry <= ex_new && x.base_dps <= base_rate && x.p_agg <= p_agg_init + 1e-9)) {
                            if (w != r) active_bleeds[w] = x;
                            ++w;
                        }
                    }
                    active_bleeds.resize(w);
                }
                for (const auto& x : active_bleeds) {
                    if (x.p_inf >= 1.0 - 1e-9 && x.expiry >= ex_new && x.base_dps >= base_rate && x.p_agg >= p_agg_init) {
                        return;
                    }
                }
                active_bleeds.push_back({ex_new, p_inf, base_rate, p_agg_init});
                bdps_dirty = true;
            }
        }
    };

    auto resolve_hit_with_armour = [&](
        double e_np, double pre_hc, double pre_hit, double mult,
        double hc_mult, double phys_taken_m, double nonphys_taken_m,
        double& out_tot, double& out_phys
    ) {
        if (mult <= 1e-12 || hc_mult <= 1e-12) {
            out_tot = 0.0;
            out_phys = 0.0;
            return;
        }
        double scaled_hit = pre_hit * mult;
        double ar_dr = enemy_armour_red_cpp(in->eff_boss_armour, scaled_hit, in->enemy_fully_broken_armour);
        double phys_post = pre_hc * mult * (1.0 - ar_dr) * in->broken_phys_m * phys_taken_m * hc_mult;
        out_tot = e_np * mult * nonphys_taken_m * hc_mult + phys_post;
        out_phys = phys_post;
    };

    auto is_boss_shocked = [&](double t_q) -> bool {
        if (disable_shock) return false;
        if (t_q <= shock_until_t + 1e-9) return true;
        for (int32_t i = 0; i < n_bc_wins; ++i) {
            if (in->bc_ws[i] <= t_q && t_q <= in->bc_we[i] + 1e-9) return true;
        }
        return false;
    };

    auto in_bc_ground = [&](double t_q) -> bool {
        for (int32_t i = 0; i < n_bc_wins; ++i) {
            if (in->bc_ws[i] - 1e-9 <= t_q && t_q <= in->bc_we[i] + 1e-9) return true;
        }
        return false;
    };

    const double def_llm = in->has_mixed_dw_ll ? in->alt_ll_ratio_life : 1.0;
    const double def_mlm = in->has_mixed_dw_ml ? in->alt_ll_ratio_mana : 1.0;

    auto resolve_ev = [&](
        int32_t idx_e,
        const double* cf_tbl,
        int slot_id,
        double en_e_, double ph_e_, double hit_e_,
        double en_u_, double ph_u_, double hit_u_,
        double sc_m, double p_e_, double hc_ev_, double hc_eff_, double hc_base_v,
        double phys_taken_m, double nonphys_taken_m,
        double ev_mult_v, double imp_hit_prob,
        int can_push_f, int can_push_s, int use_skip, int req_sec,
        int cf_key_e, int cf_key_u,  // < 0 means None (use default cyc_e/cyc_u)
        double llm, double mlm,
        double& out_f, double& out_s
    ) {
        if (ev_mult_v <= 1e-9 || sc_m <= 1e-12 || hc_eff_ <= 1e-12) {
            out_f = 0.0;
            out_s = 0.0;
            return;
        }
        double cf_e = 0.0;
        double cf_u = 0.0;
        if (cold_leech && track_leech_pass && cf_tbl) {
            double ve = (cf_key_e >= 0) ? cf_tbl[cf_key_e] : -1.0;
            double vu = (cf_key_u >= 0) ? cf_tbl[cf_key_u] : -1.0;
            if (ve < 0.0) {
                double de = cf_tbl[HK_CYC_E];
                cf_e = (de >= 0.0) ? de : 0.0;
            } else {
                cf_e = ve;
            }
            if (vu < 0.0) {
                double du = cf_tbl[HK_CYC_U];
                cf_u = (du >= 0.0) ? du : 0.0;
            } else {
                cf_u = vu;
            }
        }
        if (any_impale) {
            int eff_cpf = in->eff_malice_impale ? can_push_f : ((in->wc_has_impale && slot_id == 0) || (in->sb_has_impale && slot_id == 4));
            int eff_cps = in->eff_malice_impale ? can_push_s : ((in->wc_has_impale && slot_id == 0) || (in->sb_has_impale && slot_id == 4));
            double nonphys_ev = ev_mult_v * (p_e_ * en_e_ + (1.0 - p_e_) * en_u_) * sc_m * nonphys_taken_m * hc_ev_;
            double phys_f = 0.0;
            double last_cap_f = 0.0;
            if (use_imp_cache) {
                phys_f = in->cached_phys_f[idx_e];
                if (track_leech_pass && in->has_cached_leech_f) {
                    last_cap_f = in->cached_leech_f[idx_e];
                    in->ev_leech_phys[idx_e] = last_cap_f;
                    if (cold_leech) {
                        double cold_ev_i = nonphys_ev * (p_e_ * cf_e + (1.0 - p_e_) * cf_u);
                        if (cold_ev_i <= 1e-12) {
                            in->ev_leech_life[idx_e] = last_cap_f * llm;
                        } else {
                            double inv_hce_i = 1.0 / std::max(1e-6, ev_mult_v * hc_eff_);
                            double t_1_i = (phys_f + nonphys_ev) * inv_hce_i;
                            double elig_1_i = (phys_f + cold_ev_i) * inv_hce_i;
                            double c_life_i = (t_1_i <= in->leech_cap_v) ? elig_1_i : ((t_1_i > 1e-9) ? (in->leech_cap_v * elig_1_i / t_1_i) : 0.0);
                            in->ev_leech_life[idx_e] = ev_mult_v * hc_eff_ * c_life_i * llm;
                        }
                    } else if (in->has_mixed_dw_ll) {
                        in->ev_leech_life[idx_e] = last_cap_f * llm;
                    }
                    if (track_mana_leech) {
                        in->ev_leech_mana[idx_e] = last_cap_f * mlm;
                    }
                }
            } else {
                double inv_hcb = 1.0 / std::max(1e-6, hc_base_v);
                double np_e_single = en_e_ * inv_hcb * sc_m * nonphys_taken_m;
                double np_u_single = en_u_ * inv_hcb * sc_m * nonphys_taken_m;
                double hp_c = std::clamp(imp_hit_prob, 0.0, 1.0);
                double ex_f = 0.0;
                impale_tracker_process_hit(
                    in->imp_f, slot_id, hp_c, hit_e_ * sc_m,
                    eff_cpf, use_skip, req_sec,
                    1, hit_u_ * sc_m, 1, hit_e_ * sc_m,
                    in->eff_boss_armour, in->enemy_fully_broken_armour, 1,
                    phys_taken_m, in->leech_cap_v, np_e_single, np_u_single,
                    &phys_f, &ex_f, &last_cap_f
                );
                imp_dmg_f += ex_f;
                if (track_leech_pass) {
                    in->ev_leech_phys[idx_e] = last_cap_f;
                    if (cold_leech) {
                        double cold_ev_i = nonphys_ev * (p_e_ * cf_e + (1.0 - p_e_) * cf_u);
                        if (cold_ev_i <= 1e-12) {
                            in->ev_leech_life[idx_e] = last_cap_f * llm;
                        } else {
                            double inv_hce_i = 1.0 / std::max(1e-6, ev_mult_v * hc_eff_);
                            double t_1_i = (phys_f + nonphys_ev) * inv_hce_i;
                            double elig_1_i = (phys_f + cold_ev_i) * inv_hce_i;
                            double c_life_i = (t_1_i <= in->leech_cap_v) ? elig_1_i : ((t_1_i > 1e-9) ? (in->leech_cap_v * elig_1_i / t_1_i) : 0.0);
                            in->ev_leech_life[idx_e] = ev_mult_v * hc_eff_ * c_life_i * llm;
                        }
                    } else if (in->has_mixed_dw_ll) {
                        in->ev_leech_life[idx_e] = last_cap_f * llm;
                    }
                    if (track_mana_leech) {
                        in->ev_leech_mana[idx_e] = last_cap_f * mlm;
                    }
                }
                if (rec_imp_cache) {
                    in->cached_phys_f[idx_e] = phys_f;
                    if (track_leech_pass && in->cached_leech_f) {
                        in->cached_leech_f[idx_e] = last_cap_f;
                    }
                }
            }
            double phys_s = 0.0;
            if (use_imp_s_cache) {
                phys_s = in->cached_phys_s[idx_e];
            } else {
                double hp_c = std::clamp(imp_hit_prob, 0.0, 1.0);
                double ex_s = 0.0;
                double dummy_cap = 0.0;
                impale_tracker_process_hit(
                    in->imp_s, slot_id, hp_c, hit_e_ * sc_m,
                    eff_cps, use_skip, req_sec,
                    1, hit_u_ * sc_m, 1, hit_e_ * sc_m,
                    in->eff_boss_armour, in->enemy_fully_broken_armour, 1,
                    phys_taken_m, 0.0, 0.0, 0.0,
                    &phys_s, &ex_s, &dummy_cap
                );
                imp_dmg_s += ex_s;
                if (rec_imp_s_cache) {
                    in->cached_phys_s[idx_e] = phys_s;
                }
            }
            out_f = (nonphys_ev + phys_f) * cur_attr_hit_m;
            out_s = (nonphys_ev + phys_s) * cur_attr_hit_m;
            return;
        }
        double tot_e_, p_e_out, tot_u_, p_u_out;
        resolve_hit_with_armour(en_e_, ph_e_, hit_e_, sc_m, hc_ev_, phys_taken_m, nonphys_taken_m, tot_e_, p_e_out);
        resolve_hit_with_armour(en_u_, ph_u_, hit_u_, sc_m, hc_ev_, phys_taken_m, nonphys_taken_m, tot_u_, p_u_out);
        if (track_leech_pass) {
            double inv_hce = 1.0 / std::max(1e-6, hc_eff_);
            double t_e_1 = tot_e_ * inv_hce;
            double p_e_1 = p_e_out * inv_hce;
            double c_e_1 = (t_e_1 <= in->leech_cap_v) ? p_e_1 : ((t_e_1 > 1e-9) ? (in->leech_cap_v * (p_e_1 / t_e_1)) : 0.0);
            double t_u_1 = tot_u_ * inv_hce;
            double p_u_1 = p_u_out * inv_hce;
            double c_u_1 = (t_u_1 <= in->leech_cap_v) ? p_u_1 : ((t_u_1 > 1e-9) ? (in->leech_cap_v * (p_u_1 / t_u_1)) : 0.0);
            double lp = ev_mult_v * hc_eff_ * (p_e_ * c_e_1 + (1.0 - p_e_) * c_u_1);
            in->ev_leech_phys[idx_e] = lp;
            if (cold_leech) {
                double np_e_1 = en_e_ * sc_m * nonphys_taken_m * hc_ev_ * inv_hce;
                double np_u_1 = en_u_ * sc_m * nonphys_taken_m * hc_ev_ * inv_hce;
                double el_e_1 = p_e_1 + np_e_1 * cf_e;
                double el_u_1 = p_u_1 + np_u_1 * cf_u;
                double cl_e_1 = (t_e_1 <= in->leech_cap_v) ? el_e_1 : ((t_e_1 > 1e-9) ? (in->leech_cap_v * el_e_1 / t_e_1) : 0.0);
                double cl_u_1 = (t_u_1 <= in->leech_cap_v) ? el_u_1 : ((t_u_1 > 1e-9) ? (in->leech_cap_v * el_u_1 / t_u_1) : 0.0);
                in->ev_leech_life[idx_e] = ev_mult_v * hc_eff_ * (p_e_ * cl_e_1 + (1.0 - p_e_) * cl_u_1) * llm;
            } else if (in->has_mixed_dw_ll) {
                in->ev_leech_life[idx_e] = lp * llm;
            }
            if (track_mana_leech) {
                in->ev_leech_mana[idx_e] = lp * mlm;
            }
        }
        double d_no_imp = ev_mult_v * (p_e_ * tot_e_ + (1.0 - p_e_) * tot_u_) * cur_attr_hit_m;
        out_f = d_no_imp;
        out_s = d_no_imp;
    };

    for (int32_t idx_e = 0; idx_e < n_ev; ++idx_e) {
        const double ev_t = in->ev_t[idx_e];
        const int32_t ev_k = in->ev_k[idx_e];
        const double ev_v = in->ev_v[idx_e];
        const bool ev_ws1 = in->ev_ws1[idx_e] != 0;
        const int32_t raw_ci = in->ev_ci[idx_e];
        const int32_t ev_ci = (n_cyc > 0) ? std::clamp(raw_ci, 0, n_cyc - 1) : 0;
        cur_attr_hit_m = use_attrition
            ? (1.0 + std::min(attr_max_pct, static_cast<double>(static_cast<int64_t>(std::floor(ev_t / 2.0)))) / 100.0)
            : 1.0;

        advance_bleed_to(ev_t);

        if (any_impale && (!use_imp_cache || !use_imp_s_cache)) {
            if (ev_k == EK_COST_ICRY) {
                if (!use_imp_cache) impale_tracker_reset_charges(in->imp_f, in->max_emp_charges);
                if (!use_imp_s_cache) impale_tracker_reset_charges(in->imp_s, in->max_emp_charges);
            } else if (ev_k == EK_COST_WC) {
                int s_ch = (ev_ci & 1) ? 2 : 1;
                if (!use_imp_cache) impale_tracker_start_cast(in->imp_f, 0, 1.0, 1.0, -1, -1, s_ch);
                if (!use_imp_s_cache) impale_tracker_start_cast(in->imp_s, 0, 1.0, 1.0, -1, -1, s_ch);
            } else if (ev_k == EK_COST_SB) {
                if (!use_imp_cache) impale_tracker_start_cast(in->imp_f, 4, 1.0, 1.0, -1, -1, -1);
                if (!use_imp_s_cache) impale_tracker_start_cast(in->imp_s, 4, 1.0, 1.0, -1, -1, -1);
            } else if (ev_k == EK_COST_BB) {
                double pb_c = (n_cyc > 0) ? std::clamp(in->cyc_p_blood[ev_ci], 0.0, 1.0) : 0.0;
                if (!use_imp_cache) impale_tracker_start_cast(in->imp_f, 1, pb_c, 1.0, 0, -1, -1);
                if (!use_imp_s_cache) impale_tracker_start_cast(in->imp_s, 1, pb_c, 1.0, 0, -1, -1);
            } else if ((ev_k == EK_CYC_HIT || ev_k == EK_CYC_WAVE) && raw_ci != cyc_started_ci) {
                cyc_started_ci = raw_ci;
                if (in->is_sand_wc_blood_cyc) {
                    if (!use_imp_cache) impale_tracker_start_cast(in->imp_f, 2, 1.0, 1.0, -1, -1, 0);
                    if (!use_imp_s_cache) impale_tracker_start_cast(in->imp_s, 2, 1.0, 1.0, -1, -1, 0);
                } else {
                    if (!use_imp_cache) impale_tracker_start_cast(in->imp_f, 2, 1.0, 0.0, -1, -1, -1);
                    if (!use_imp_s_cache) impale_tracker_start_cast(in->imp_s, 2, 1.0, 0.0, -1, -1, -1);
                }
            } else if (ev_k == EK_SS_HIT) {
                double ps_c = (n_cyc > 0) ? std::clamp(in->cyc_p_sand[ev_ci], 0.0, 1.0) : 0.0;
                int s_ch = (ev_ci & 1) ? 2 : 1;
                if (!use_imp_cache) impale_tracker_start_cast(in->imp_f, 3, 1.0, ps_c, -1, s_ch, -1);
                if (!use_imp_s_cache) impale_tracker_start_cast(in->imp_s, 3, 1.0, ps_c, -1, s_ch, -1);
            }
        }

        const bool in_ll = (in->phase_mode == 1) || (in->phase_mode == 2 && cum_d >= in->low_life_dmg_threshold);
        const double* htbl = in_ll ? in->hits_lo : in->hits_hi;
        const double* bctbl = in_ll ? in->bc_delta_lo : in->bc_delta_hi;
        const double p_bc = (in->ev_bc_probs && bctbl) ? in->ev_bc_probs[idx_e] : 0.0;
        const int32_t hb_diff = in_ll ? in->lo_hb_diff : in->hi_hb_diff;
        const int32_t h0s_diff = in_ll ? in->lo_h0s_diff : in->hi_h0s_diff;
        const int32_t hbs_diff = in_ll ? in->lo_hbs_diff : in->hi_hbs_diff;
        const double* cf_tbl = in_ll ? in->cf_lo : in->cf_hi;
        const double m_cf = in_ll ? in->mark_cond_inc_frac_ll : in->mark_cond_inc_frac;
        const double m_cf_w1 = in_ll ? in->mark_cond_inc_frac_ws1_ll : in->mark_cond_inc_frac_ws1;

        const double bm_ev = in->ev_buff_mults[idx_e];
        const double hc_ev = in->ev_hc_mults[idx_e];
        const double hc_base_ev = (ev_ws1 && in->use_ws1_ruin) ? in->hit_chance_ws1 : in->hit_chance;
        const double hc_eff = std::min(1.0, hc_base_ev * hc_ev);
        const double mc_ev = in->ev_mark_cons[idx_e];
        const double p_e = in->ev_emp_probs[idx_e];
        const double p_bl = in->ev_bleed_probs[idx_e];
        const bool shock_on_ev = is_boss_shocked(ev_t);
        const double shock_inc_ev = shock_on_ev ? 0.20 : 0.0;
        const double parry_m_ev = in->ev_parried_mults ? in->ev_parried_mults[idx_e] : 1.0;
        const double shock_m_ev = (1.0 + shock_inc_ev) * parry_m_ev;
        const double ow_phys_m = (1.0 + 0.15 * in->ev_ow_probs[idx_e] + shock_inc_ev) * parry_m_ev;
        if (ev_k >= EK_WC_STRIKE && ev_k <= EK_ENG_HIT) {
            ++shock_ev_tot_cnt;
            if (shock_on_ev) ++shock_ev_hit_cnt;
        }
        const double ti_frac = in->has_timed_inc ? (in->ev_timed_inc[idx_e] * 0.01) : 0.0;
        double wc_combo_m = 1.0;
        if (n_cyc > 0) {
            if (in->wc_has_combo_finisher) {
                wc_combo_m = in->cyc_combo_ready[ev_ci] ? 1.50 : 1.0;
            } else if (in->wc_has_culmination) {
                wc_combo_m = 1.0 + 0.04 * std::min(10, static_cast<int>(in->cyc_combo_stacks[ev_ci]));
            }
        }
        const double cr_wc_burg = (n_cyc > 0) ? in->cyc_wc_burgeon_m[ev_ci] : 1.0;
        const double cr_wc_rf2 = (n_cyc > 0) ? in->cyc_wc_rf2_m[ev_ci] : 1.0;
        const double cr_wc_swing = (n_cyc > 0) ? in->cyc_wc_swing_t[ev_ci] : 0.0;
        const double cr_t_cyc_start = (n_cyc > 0) ? in->cyc_t_cyc_start[ev_ci] : 0.0;
        const bool cr_cyc_ac = (n_cyc > 0) && (in->cyc_cyc_ac_boosted[ev_ci] != 0);
        const double cr_cyc_rf2 = (n_cyc > 0) ? in->cyc_cyc_rf2_m[ev_ci] : 1.0;

        double ev_dmg = 0.0;
        double ev_dmg_st = 0.0;
        int done_slot = -1;

        if (ev_k == EK_WC_STRIKE) {
            done_slot = 0;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_WC_ST_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_WC_ST_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double m_mark = 1.0 + mc_ev * m_cf;
            double sc_wc = wc_combo_m * cr_wc_burg * cr_wc_rf2 * 1.0 * bm_ev * m_mark;
            resolve_ev(
                idx_e, cf_tbl, 0, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                sc_wc, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                1.0, hc_eff, 1, 1, 0, 0,
                cold_leech ? HK_WC_ST_E : -1, cold_leech ? HK_WC_ST_U : -1,
                def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * sc_wc, in->bleed_chance_frac_ws2 * hc_eff, 1.0);
            if (in->phase_mode == 0 && n_releases < in->releases_cap && in->rel_t && in->rel_swing && in->rel_dmg) {
                in->rel_t[n_releases] = ev_t;
                in->rel_swing[n_releases] = cr_wc_swing;
                in->rel_dmg[n_releases] = ev_dmg;
                ++n_releases;
            }
            wc_tot += ev_dmg;
        } else if (ev_k == EK_WC_SAND_EMP || ev_k == EK_WC_SAND_UN) {
            done_slot = 0;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_WC_SN_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_WC_SN_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double m_mark = ev_v + mc_ev * m_cf;
            double per_hit_m = wc_combo_m * cr_wc_burg * cr_wc_rf2 * bm_ev * (m_mark / std::max(1e-9, ev_v));
            resolve_ev(
                idx_e, cf_tbl, 0, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                per_hit_m, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                ev_v, hc_eff, 1, 0, 0, 1,
                -1, -1, def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(ev_v * hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * wc_combo_m * cr_wc_burg * bm_ev, in->bleed_chance_frac_ws2 * ev_v * hc_eff, 1.0);
            wc_tot += ev_dmg;
        } else if (ev_k == EK_CYC_HIT) {
            done_slot = 2;
            bool is_cyc_el = (in->has_bereks_grip != 0) || in_bc_ground(ev_t);
            if (is_cyc_el) ++cyc_el_hits_pass;
            ++cyc_tot_hits_pass;
            int ke = is_cyc_el ? HK_CYC_E_EL : HK_CYC_E;
            int ku = is_cyc_el ? HK_CYC_U_EL : HK_CYC_U;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, ke, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, ku, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double el_c = std::max(0.0, ev_t - cr_t_cyc_start);
            double c_ac_m = (cr_cyc_ac && el_c <= 1.0 + 1e-9) ? 1.50 : 1.0;
            double c_mb = ((in->cyc_has_mom && el_c >= in->t_2m) ? 1.40 : 1.0)
                        * (in->cyc_has_burg ? (1.0 + std::min(0.40, 0.20 * el_c)) : 1.0)
                        * cr_cyc_rf2
                        * c_ac_m;
            double m_mark = 1.0 + mc_ev * m_cf_w1;
            double sc_cyc = c_mb * bm_ev * m_mark;
            resolve_ev(
                idx_e, cf_tbl, 2, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                sc_cyc, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                1.0, hc_eff, 1, 0, 0, 0,
                cold_leech ? ke : -1, cold_leech ? ku : -1,
                in->mh_ll_ratio, in->mh_ml_ratio, ev_dmg, ev_dmg_st
            );
            if (in->is_dw) {
                double lp_mh = track_leech_pass ? in->ev_leech_phys[idx_e] : 0.0;
                double ll_mh = track_life_leech ? in->ev_leech_life[idx_e] : 0.0;
                double lm_mh = track_mana_leech ? in->ev_leech_mana[idx_e] : 0.0;
                int keo = is_cyc_el ? HK_CYC_E_EL_OH : HK_CYC_E_OH;
                int kuo = is_cyc_el ? HK_CYC_U_EL_OH : HK_CYC_U_OH;
                double en_eo, ph_eo, hit_eo, en_uo, ph_uo, hit_uo;
                interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, keo, p_bl, ti_frac, p_bc, en_eo, ph_eo, hit_eo);
                interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, kuo, p_bl, ti_frac, p_bc, en_uo, ph_uo, hit_uo);
                double ev_dmg_oh = 0.0, ev_dmg_st_oh = 0.0;
                resolve_ev(
                    idx_e, cf_tbl, 2, en_eo, ph_eo, hit_eo, en_uo, ph_uo, hit_uo,
                    sc_cyc, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                    1.0, hc_eff, 1, 0, 0, 0,
                    cold_leech ? keo : -1, cold_leech ? kuo : -1,
                    in->oh_ll_ratio, in->oh_ml_ratio, ev_dmg_oh, ev_dmg_st_oh
                );
                ev_dmg += ev_dmg_oh;
                ev_dmg_st += ev_dmg_st_oh;
                if (track_leech_pass) {
                    in->ev_leech_phys[idx_e] += lp_mh;
                    if (track_life_leech) in->ev_leech_life[idx_e] += ll_mh;
                    if (track_mana_leech) in->ev_leech_mana[idx_e] += lm_mh;
                }
            }
            if (is_cyc_el && !disable_shock) {
                shock_until_t = std::max(shock_until_t, ev_t + 8.0);
            }
            aggravate_active_bleeds(hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * c_mb * bm_ev, in->bleed_chance_frac_ws1 * hc_eff, 1.0);
        } else if (ev_k == EK_BC_HIT) {
            double en_b, ph_b, hit_b;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_BC_U, p_bl, ti_frac, p_bc, en_b, ph_b, hit_b);
            double tot_bc_, dummy_p;
            resolve_hit_with_armour(en_b, ph_b, hit_b, bm_ev, hc_ev, ow_phys_m, shock_m_ev, tot_bc_, dummy_p);
            ev_dmg = tot_bc_ * cur_attr_hit_m;
            ev_dmg_st = tot_bc_ * cur_attr_hit_m;
            sec_tot += ev_dmg;
        } else if (ev_k == EK_ENG_HIT) {
            // Dual Greentusk Engage (`Engage.txt:52-57`): 2 separate weapon strikes (each 65% dmg) + 1 explosion,
            // each mitigated individually through nonlinear Armour, plus per-hit capped Phys/Life/Mana leech!
            double en_gs, ph_gs, hit_gs, en_ge, ph_ge, hit_ge;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_ENG_S_U, p_bl, ti_frac, p_bc, en_gs, ph_gs, hit_gs);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_ENG_E_U, p_bl, ti_frac, p_bc, en_ge, ph_ge, hit_ge);
            double tot_gs_, p_gs_out, tot_ge_, p_ge_out;
            resolve_hit_with_armour(en_gs, ph_gs, hit_gs, bm_ev, hc_ev, ow_phys_m, shock_m_ev, tot_gs_, p_gs_out);
            resolve_hit_with_armour(en_ge, ph_ge, hit_ge, bm_ev, hc_ev, ow_phys_m, shock_m_ev, tot_ge_, p_ge_out);
            if (track_leech_pass) {
                double inv_hce = 1.0 / std::max(1e-6, hc_eff);
                double t_s_1 = tot_gs_ * inv_hce;
                double p_s_1 = p_gs_out * inv_hce;
                double c_s_1 = (t_s_1 <= in->leech_cap_v) ? p_s_1 : ((t_s_1 > 1e-9) ? (in->leech_cap_v * (p_s_1 / t_s_1)) : 0.0);
                double t_e_1 = tot_ge_ * inv_hce;
                double p_e_1 = p_ge_out * inv_hce;
                double c_e_1 = (t_e_1 <= in->leech_cap_v) ? p_e_1 : ((t_e_1 > 1e-9) ? (in->leech_cap_v * (p_e_1 / t_e_1)) : 0.0);
                double lp_g = hc_eff * (2.0 * c_s_1 + c_e_1);
                in->ev_leech_phys[idx_e] = lp_g;
                if (cold_leech || in->has_mixed_dw_ll) {
                    in->ev_leech_life[idx_e] = lp_g;
                }
                if (track_mana_leech) {
                    in->ev_leech_mana[idx_e] = lp_g;
                }
            }
            double tot_g_ = 2.0 * tot_gs_ + tot_ge_;
            ev_dmg = tot_g_ * cur_attr_hit_m;
            ev_dmg_st = tot_g_ * cur_attr_hit_m;
            sec_tot += ev_dmg;
        } else if (ev_k == EK_CYC_WAVE) {
            done_slot = 2;
            bool is_bw_el = (in->has_bereks_grip != 0) || in_bc_ground(ev_t);
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, is_bw_el ? HK_BW_E_EL : HK_BW_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, is_bw_el ? HK_BW_U_EL : HK_BW_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double el_c = std::max(0.0, ev_t - cr_t_cyc_start);
            double c_mb = ((in->cyc_has_mom && el_c >= in->t_2m) ? 1.40 : 1.0)
                        * (in->cyc_has_burg ? (1.0 + std::min(0.40, 0.20 * el_c)) : 1.0)
                        * cr_cyc_rf2;
            double m_mark = ev_v + mc_ev * m_cf_w1;
            double per_hit_m = c_mb * bm_ev * (m_mark / std::max(1e-9, ev_v));
            resolve_ev(
                idx_e, cf_tbl, 2, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                per_hit_m, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                ev_v, 0.65 * hc_eff, 1, 0, 0, 1,
                -1, -1, def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(ev_v * hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * c_mb * bm_ev, ev_v * hc_eff, 1.0);
            sec_tot += ev_dmg;
        } else if (ev_k == EK_SS_HIT) {
            done_slot = 3;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_SS_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_SS_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double m_mark = 1.0 + mc_ev * m_cf;
            double sc_ss = bm_ev * m_mark;
            resolve_ev(
                idx_e, cf_tbl, 3, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                sc_ss, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                1.0, hc_eff, 1, 1, 0, 0,
                cold_leech ? HK_WC_ST_E : -1, cold_leech ? HK_WC_ST_U : -1,
                def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev, in->bleed_chance_frac_ws2 * hc_eff, 1.0);
            sec_tot += ev_dmg;
        } else if (ev_k == EK_SS_DISK) {
            done_slot = 3;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_SSD_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_SSD_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double m_mark = ev_v + mc_ev * m_cf;
            double per_hit_m = bm_ev * (m_mark / std::max(1e-9, ev_v));
            resolve_ev(
                idx_e, cf_tbl, 3, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                per_hit_m, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                ev_v, hc_eff, 1, 0, 0, 1,
                -1, -1, def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(ev_v * hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev, in->bleed_chance_frac_ws2 * ev_v * hc_eff, 1.0);
            sec_tot += ev_dmg;
        } else if (ev_k == EK_BB_HIT) {
            done_slot = 1;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_BBS_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_BBS_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double m_mark = ev_v + mc_ev * m_cf;
            double per_hit_m = bm_ev * (m_mark / std::max(1e-9, ev_v));
            resolve_ev(
                idx_e, cf_tbl, 1, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                per_hit_m, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                ev_v, hc_eff, 1, 1, 1, 0,
                -1, -1, def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(ev_v * hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev, in->bleed_chance_frac_ws2 * ev_v * hc_eff, in->bb_20q_bleed_more);
            sec_tot += ev_dmg;
        } else if (ev_k == EK_BB_EXPL) {
            done_slot = 1;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_BBE_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_BBE_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double m_mark = ev_v + mc_ev * m_cf;
            double per_hit_m = bm_ev * (m_mark / std::max(1e-9, ev_v));
            resolve_ev(
                idx_e, cf_tbl, 1, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                per_hit_m, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                ev_v, hc_eff, 1, 1, 1, 0,
                -1, -1, def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(ev_v * hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * bm_ev, ev_v * hc_eff, in->bb_20q_bleed_more);
            sec_tot += ev_dmg;
        } else if (ev_k == EK_SB_HIT) {
            done_slot = 4;
            double en_e, ph_e, hit_e, en_u, ph_u, hit_u;
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_SB_E, p_bl, ti_frac, p_bc, en_e, ph_e, hit_e);
            interp_triple_cpp(htbl, bctbl, hb_diff, h0s_diff, hbs_diff, HK_SB_U, p_bl, ti_frac, p_bc, en_u, ph_u, hit_u);
            double m_mark = 1.0 + mc_ev * m_cf;
            double sb_rf2_m = (ev_v > 0.5) ? ev_v : 1.0;
            double sc_sb = bm_ev * m_mark * sb_rf2_m;
            resolve_ev(
                idx_e, cf_tbl, 4, en_e, ph_e, hit_e, en_u, ph_u, hit_u,
                sc_sb, p_e, hc_ev, hc_eff, hc_base_ev, ow_phys_m, shock_m_ev,
                1.0, hc_eff, 1, 1, 0, 0,
                cold_leech ? HK_WC_ST_E : -1, cold_leech ? HK_WC_ST_U : -1,
                def_llm, def_mlm, ev_dmg, ev_dmg_st
            );
            aggravate_active_bleeds(hc_eff);
            maybe_inflict_bleed(ev_t, (p_e * hit_e + (1.0 - p_e) * hit_u) * sc_sb, in->bleed_chance_frac_ws2 * hc_eff, 1.0);
            sb_tot += ev_dmg;
            sec_tot += ev_dmg;
        }

        if (any_impale && (!use_imp_cache || !use_imp_s_cache) && done_slot >= 0 && in->ev_is_last_cid[idx_e]) {
            int clr_st = -1;
            if (done_slot == 2) {
                clr_st = 0;
            } else if (done_slot == 0) {
                clr_st = (ev_ci & 1) ? 2 : 1;
            }
            if (!use_imp_cache) impale_tracker_finish_cast(in->imp_f, done_slot, clr_st);
            if (!use_imp_s_cache) impale_tracker_finish_cast(in->imp_s, done_slot, clr_st);
        }

        cum_d += ev_dmg;
        cum_ds += ev_dmg_st;
        if (ev_dmg > 0.0) {
            cum_hit_base += ev_dmg / cur_attr_hit_m;
            cum_hit_base_s += ev_dmg_st / cur_attr_hit_m;
        }
        const double kill_hp_now = (use_attrition && ev_t >= attr_cull_s && ev_dmg > 0.0)
            ? (0.95 * in->boss_eff_hp)
            : in->boss_eff_hp;
        if (ttk_v < 0.0 && cum_d >= kill_hp_now) {
            ttk_v = ev_t;
        }
    }

    advance_bleed_to(in->tot_sched_t);
    if (!mid_rec) {
        cum_d_mid = 0.5 * cum_d;
        cum_ds_mid = 0.5 * cum_ds;
        cum_hit_base_mid = 0.5 * cum_hit_base;
        cum_hit_base_s_mid = 0.5 * cum_hit_base_s;
        bleed_dmg_mid = 0.5 * bleed_dmg_tot;
    }

    double imp_f_prob_sum = 1.0;
    if (any_impale && !use_imp_cache && in->imp_f) {
        auto* tf = static_cast<Tracker*>(in->imp_f);
        imp_f_prob_sum = float_sum(
            tf->states.entries.begin(), tf->states.entries.end(),
            [](const auto& kv) { return kv.second; },
            tf->pool->compensated_sum
        );
    }

    const double tail_dt = std::max(0.01, in->tot_sched_t - t_mid_s);
    out->imp_dmg_f = imp_dmg_f;
    out->imp_dmg_s = imp_dmg_s;
    out->cum_d = cum_d;
    out->cum_ds = cum_ds;
    out->tail_d = std::max(1.0, (cum_d - cum_d_mid) / tail_dt);
    out->tail_ds = std::max(1.0, (cum_ds - cum_ds_mid) / tail_dt);
    out->tail_hit_base = std::max(0.0, (cum_hit_base - cum_hit_base_mid) / tail_dt);
    out->tail_hit_base_s = std::max(0.0, (cum_hit_base_s - cum_hit_base_s_mid) / tail_dt);
    out->tail_bleed_d = std::max(0.0, (bleed_dmg_tot - bleed_dmg_mid) / tail_dt);
    out->ttk_v = ttk_v;
    out->wc_tot = wc_tot;
    out->sec_tot = sec_tot;
    out->sb_tot = sb_tot;
    out->bleed_dps = bleed_dmg_tot / std::max(0.01, in->tot_sched_t);
    out->imp_f_prob_sum = imp_f_prob_sum;
    out->shock_ev_hit_cnt = shock_ev_hit_cnt;
    out->shock_ev_tot_cnt = shock_ev_tot_cnt;
    out->cyc_el_hits_pass = cyc_el_hits_pass;
    out->cyc_tot_hits_pass = cyc_tot_hits_pass;
    out->n_releases = n_releases;
}

}  // extern "C"
