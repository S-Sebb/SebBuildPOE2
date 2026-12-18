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
        std::memcpy(a.data(), src, n * sizeof(std::pair<uint64_t, double>));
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
        std::memcpy(chunks[cidx].get() + off, p, len * sizeof(std::pair<double, double>));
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
    if (buf_len <= 0) return;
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
    if (cap <= 0) return;
    auto* t = static_cast<Tracker*>(ptr);
    int n = std::min(cap, static_cast<int>(t->states.entries.size()));
    for (int i = 0; i < n; ++i) {
        out_keys[i] = t->states.entries[i].first;
        out_probs[i] = t->states.entries[i].second;
    }
}

}  // extern "C"
