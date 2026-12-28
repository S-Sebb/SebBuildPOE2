// Exact O(N * B) Rooted Tree-Knapsack Dynamic Programming Engine.
//
// Given ANY rooted spanning tree `(order, parent_idx)` over all N reachable
// passive tree nodes (N ~ 4,282), real-valued node weights `weight[0..N-1]`,
// optional required-node mask `req[0..N-1]`, and exact subtree size `budget`
// (counting the root `order[0]`), computes the provably maximum-weight
// connected rooted subtree of size `budget` containing every required node.
//
// Amortized O(N * B) complexity: merging child subtrees of capped size <= B
// counts each pair of nodes at most once at their LCA. Typical runtime for
// N = 4,282 and B = 122 is ~1-5 ms compiled with `-O3 -std=c++17 -march=native`.
//
// FORK-SAFETY: Uses ONLY ephemeral `std::thread` joined before returning (NEVER
// OpenMP / persistent thread pools) so Python `multiprocessing.fork()` is 100% safe.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <thread>
#include <utility>
#include <vector>

namespace {

constexpr double kNegInf = -1e300;
constexpr double kNegInfHalf = -1e299;
constexpr int kMaxBatchThreads = 24;

struct alignas(64) ThreadResultSlot {
    int ok = 0;
};

struct CSRTree {
    int n = 0;
    int root = -1;
    std::vector<int> child_off;
    std::vector<int> child_ids;
};

struct alignas(64) DPWorkspace {
    std::vector<std::vector<double>> dp;
    std::vector<int> sub_sz;
    std::vector<uint8_t> has_req;
    std::vector<double> cur_dp;
    std::vector<double> next_dp;
    std::vector<int16_t> choice_buf;
    std::vector<size_t> edge_off;
    std::vector<int> edge_len;
    std::vector<std::pair<int, int>> stack;

    void ensure_size(int n, int num_edges, int budget) {
        const size_t ns = static_cast<size_t>(n);
        if (dp.size() < ns) dp.resize(ns);
        if (sub_sz.size() < ns) sub_sz.resize(ns);
        if (has_req.size() < ns) has_req.resize(ns);
        const size_t es = static_cast<size_t>(num_edges);
        if (edge_off.size() < es) edge_off.resize(es);
        if (edge_len.size() < es) edge_len.resize(es);
        const size_t bs = static_cast<size_t>(budget + 1);
        if (cur_dp.capacity() < bs) cur_dp.reserve(bs);
        if (next_dp.capacity() < bs) next_dp.reserve(bs);
        if (stack.capacity() < static_cast<size_t>(budget)) stack.reserve(static_cast<size_t>(budget));
    }
};

int solve_single_on_csr(
    const CSRTree& tree,
    const int* order,
    const double* weight,
    const uint8_t* req,
    int budget,
    DPWorkspace& ws,
    int* out_nodes,
    int* out_count,
    double* out_best_val
) {
    const int n = tree.n;
    const int root = tree.root;
    if (n <= 0 || budget <= 0 || budget > n || budget > static_cast<int>(std::numeric_limits<int16_t>::max()) ||
        order == nullptr || weight == nullptr || out_nodes == nullptr ||
        out_count == nullptr || out_best_val == nullptr) {
        if (out_count != nullptr) *out_count = 0;
        if (out_best_val != nullptr) *out_best_val = kNegInf;
        return -1;
    }

    const int num_edges = static_cast<int>(tree.child_ids.size());
    ws.ensure_size(n, num_edges, budget);
    ws.choice_buf.clear();

    const int* child_off = tree.child_off.data();
    const int* child_ids = tree.child_ids.data();

    for (int oi = n - 1; oi >= 0; --oi) {
        const int u = order[oi];
        if (u < 0 || u >= n) {
            *out_count = 0;
            *out_best_val = kNegInf;
            return -1;
        }
        uint8_t u_req = (u == root || (req != nullptr && req[u] != 0)) ? 1 : 0;

        ws.cur_dp.resize(2);
        ws.cur_dp[0] = kNegInf;
        ws.cur_dp[1] = weight[u];
        int cur_sz = 1;

        const int e_beg = child_off[u];
        const int e_end = child_off[u + 1];

        for (int ei = e_beg; ei < e_end; ++ei) {
            const int ch = child_ids[ei];
            const uint8_t ch_req = ws.has_req[static_cast<size_t>(ch)];
            if (ch_req) u_req = 1;

            const auto& ch_dp = ws.dp[static_cast<size_t>(ch)];
            const int ch_sz = std::min(budget - 1, ws.sub_sz[static_cast<size_t>(ch)]);
            const int new_sz = std::min(budget, cur_sz + ch_sz);
            const size_t new_len = static_cast<size_t>(new_sz + 1);

            ws.next_dp.assign(new_len, kNegInf);
            const size_t c_off = ws.choice_buf.size();
            ws.edge_off[static_cast<size_t>(ei)] = c_off;
            ws.edge_len[static_cast<size_t>(ei)] = new_sz + 1;
            ws.choice_buf.resize(c_off + new_len, static_cast<int16_t>(-1));
            int16_t* ch_choice = ws.choice_buf.data() + c_off;

            const int b_min = ch_req ? 1 : 0;
            const double* __restrict__ cur_ptr = ws.cur_dp.data();
            const double* __restrict__ ch_ptr = ch_dp.data();
            double* __restrict__ next_ptr = ws.next_dp.data();
            int16_t* __restrict__ choice_ptr = ch_choice;

            for (int a = 1; a <= cur_sz; ++a) {
                const double da = cur_ptr[a];
                if (da <= kNegInfHalf) continue;
                const int b_hi = std::min(ch_sz, budget - a);
                if (b_min == 0) {
                    // b == 0: skip child subtree
                    if (da > next_ptr[a]) {
                        next_ptr[a] = da;
                        choice_ptr[a] = 0;
                    }
                }
                const int b_start = (b_min == 0) ? 1 : b_min;
                for (int b = b_start; b <= b_hi; ++b) {
                    const double db = ch_ptr[b];
                    if (db <= kNegInfHalf) continue;
                    const double cand = da + db;
                    const int ab = a + b;
                    if (cand > next_ptr[ab]) {
                        next_ptr[ab] = cand;
                        choice_ptr[ab] = static_cast<int16_t>(b);
                    }
                }
            }

            ws.cur_dp.swap(ws.next_dp);
            cur_sz = new_sz;
            // Clear child DP table without freeing capacity so buffers are reused across problems.
            ws.dp[static_cast<size_t>(ch)].clear();
        }

        ws.has_req[static_cast<size_t>(u)] = u_req;
        ws.sub_sz[static_cast<size_t>(u)] = cur_sz;
        ws.dp[static_cast<size_t>(u)].swap(ws.cur_dp);
    }

    const auto& root_dp = ws.dp[static_cast<size_t>(root)];
    if (budget > ws.sub_sz[static_cast<size_t>(root)] || root_dp[static_cast<size_t>(budget)] <= kNegInfHalf) {
        *out_count = 0;
        *out_best_val = kNegInf;
        return -1;
    }

    // Iterative reconstruction (safe for deep trees up to N = 100k+).
    ws.stack.clear();
    ws.stack.emplace_back(root, budget);

    int written = 0;
    while (!ws.stack.empty()) {
        const auto [u, rem_init] = ws.stack.back();
        ws.stack.pop_back();
        if (rem_init <= 0 || written >= budget) {
            *out_count = 0;
            *out_best_val = kNegInf;
            return -1;
        }
        out_nodes[written++] = u;

        const int e_beg = child_off[u];
        const int e_end = child_off[u + 1];
        int rem = rem_init;
        for (int ei = e_end - 1; ei >= e_beg; --ei) {
            if (rem < 0 || rem >= ws.edge_len[static_cast<size_t>(ei)]) {
                *out_count = 0;
                *out_best_val = kNegInf;
                return -1;
            }
            const int b = static_cast<int>(ws.choice_buf[ws.edge_off[static_cast<size_t>(ei)] + static_cast<size_t>(rem)]);
            if (b < 0) {
                *out_count = 0;
                *out_best_val = kNegInf;
                return -1;
            }
            if (b > 0) {
                ws.stack.emplace_back(child_ids[ei], b);
            }
            rem -= b;
        }
        if (rem != 1) {
            *out_count = 0;
            *out_best_val = kNegInf;
            return -1;
        }
    }

    if (written != budget) {
        *out_count = 0;
        *out_best_val = kNegInf;
        return -1;
    }

    *out_count = written;
    *out_best_val = root_dp[static_cast<size_t>(budget)];
    return 0;
}

bool build_csr_from_parent(
    int n,
    const int* order,
    const int* parent_idx,
    CSRTree& out_tree
) {
    if (n <= 0 || order == nullptr || parent_idx == nullptr) return false;
    const int root = order[0];
    if (root < 0 || root >= n || parent_idx[root] != -1) return false;

    std::vector<int> pos(static_cast<size_t>(n), -1);
    std::vector<int> deg(static_cast<size_t>(n), 0);
    for (int oi = 0; oi < n; ++oi) {
        const int u = order[oi];
        if (u < 0 || u >= n || pos[static_cast<size_t>(u)] != -1) return false;
        pos[static_cast<size_t>(u)] = oi;
    }
    for (int oi = 1; oi < n; ++oi) {
        const int u = order[oi];
        const int p = parent_idx[u];
        if (p < 0 || p >= n || pos[static_cast<size_t>(p)] < 0 || pos[static_cast<size_t>(p)] >= oi) {
            return false;
        }
        ++deg[static_cast<size_t>(p)];
    }

    out_tree.n = n;
    out_tree.root = root;
    out_tree.child_off.assign(static_cast<size_t>(n + 1), 0);
    for (int i = 0; i < n; ++i) {
        out_tree.child_off[static_cast<size_t>(i + 1)] = out_tree.child_off[static_cast<size_t>(i)] + deg[static_cast<size_t>(i)];
    }
    out_tree.child_ids.assign(static_cast<size_t>(out_tree.child_off[static_cast<size_t>(n)]), 0);
    std::vector<int> cur(out_tree.child_off.begin(), out_tree.child_off.begin() + n);
    // Preserve exact order[oi] child insertion order.
    for (int oi = 1; oi < n; ++oi) {
        const int u = order[oi];
        const int p = parent_idx[u];
        out_tree.child_ids[static_cast<size_t>(cur[static_cast<size_t>(p)]++)] = u;
    }
    return true;
}

}  // namespace

extern "C" {

int solve_tree_knapsack_exact(
    int n,
    const int* order,
    const int* parent_idx,
    const double* weight,
    const uint8_t* req,
    int budget,
    int* out_nodes,
    int* out_count,
    double* out_best_val
) {
    CSRTree tree;
    if (!build_csr_from_parent(n, order, parent_idx, tree)) {
        if (out_count != nullptr) *out_count = 0;
        if (out_best_val != nullptr) *out_best_val = kNegInf;
        return -1;
    }
    DPWorkspace ws;
    return solve_single_on_csr(tree, order, weight, req, budget, ws, out_nodes, out_count, out_best_val);
}

int solve_tree_knapsack_batch(
    int n,
    const int* order,
    const int* parent_idx,
    int num_problems,
    const double* weights_flat,
    const uint8_t* req,
    int budget,
    int* out_nodes_flat,
    int* out_counts,
    double* out_best_vals
) {
    if (num_problems <= 0 || budget <= 0 || budget > n ||
        budget > static_cast<int>(std::numeric_limits<int16_t>::max()) ||
        weights_flat == nullptr || out_nodes_flat == nullptr || out_counts == nullptr ||
        out_best_vals == nullptr) {
        if (out_counts != nullptr && out_best_vals != nullptr && num_problems > 0) {
            for (int p = 0; p < num_problems; ++p) {
                out_counts[p] = 0;
                out_best_vals[p] = kNegInf;
            }
        }
        return -1;
    }
    CSRTree tree;
    if (!build_csr_from_parent(n, order, parent_idx, tree)) {
        for (int p = 0; p < num_problems; ++p) {
            out_counts[p] = 0;
            out_best_vals[p] = kNegInf;
        }
        return -1;
    }

    auto run_slice = [&](int p_beg, int p_end, int& local_ok) {
        DPWorkspace ws;
        int ok = 0;
        for (int p = p_beg; p < p_end; ++p) {
            const int rc = solve_single_on_csr(
                tree,
                order,
                weights_flat + static_cast<size_t>(p) * static_cast<size_t>(n),
                req,
                budget,
                ws,
                out_nodes_flat + static_cast<size_t>(p) * static_cast<size_t>(budget),
                out_counts + p,
                out_best_vals + p
            );
            if (rc == 0) ++ok;
        }
        local_ok = ok;
    };

    // Ephemeral C++17 std::thread parallelism: join ALL threads before returning so multiprocessing fork() is 100% safe.
    if (num_problems >= 4) {
        const unsigned int hw = std::thread::hardware_concurrency();
        const int hw_cap = (hw > 0U) ? std::min(kMaxBatchThreads, static_cast<int>(hw)) : kMaxBatchThreads;
        const int num_threads = std::max(1, std::min(num_problems, hw_cap));
        std::vector<ThreadResultSlot> ok_per_thread(static_cast<size_t>(num_threads));
        std::vector<std::thread> threads;
        threads.reserve(static_cast<size_t>(num_threads));
        const int chunk = (num_problems + num_threads - 1) / num_threads;
        for (int t = 0; t < num_threads; ++t) {
            const int p_beg = t * chunk;
            const int p_end = std::min(num_problems, p_beg + chunk);
            if (p_beg >= p_end) break;
            threads.emplace_back([&, t, p_beg, p_end]() {
                run_slice(p_beg, p_end, ok_per_thread[static_cast<size_t>(t)].ok);
            });
        }
        for (auto& th : threads) {
            th.join();
        }
        int total_ok = 0;
        for (const auto& slot : ok_per_thread) total_ok += slot.ok;
        return total_ok;
    }

    int ok_count = 0;
    run_slice(0, num_problems, ok_count);
    return ok_count;
}

}  // extern "C"
