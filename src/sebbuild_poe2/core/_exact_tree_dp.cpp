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
// N = 4,282 and B = 122 is ~2-10 ms compiled with `-O3 -std=c++17`.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <utility>
#include <vector>

namespace {

constexpr double kNegInf = -1e300;
constexpr double kNegInfHalf = -1e299;

int solve_single_on_children(
    int n,
    int root,
    const int* order,
    const std::vector<std::vector<int>>& children,
    const double* weight,
    const uint8_t* req,
    int budget,
    int* out_nodes,
    int* out_count,
    double* out_best_val
) {
    if (n <= 0 || budget <= 0 || budget > n || budget > static_cast<int>(std::numeric_limits<int16_t>::max()) ||
        order == nullptr || weight == nullptr || out_nodes == nullptr ||
        out_count == nullptr || out_best_val == nullptr) {
        if (out_count != nullptr) *out_count = 0;
        if (out_best_val != nullptr) *out_best_val = kNegInf;
        return -1;
    }

    std::vector<std::vector<double>> dp(static_cast<size_t>(n));
    std::vector<std::vector<std::vector<int16_t>>> choices(static_cast<size_t>(n));
    std::vector<int> sub_sz(static_cast<size_t>(n), 0);
    std::vector<uint8_t> has_req(static_cast<size_t>(n), 0);

    for (int oi = n - 1; oi >= 0; --oi) {
        const int u = order[oi];
        if (u < 0 || u >= n) {
            *out_count = 0;
            *out_best_val = kNegInf;
            return -1;
        }
        uint8_t u_req = (u == root || (req != nullptr && req[u] != 0)) ? 1 : 0;

        std::vector<double> cur_dp(2, kNegInf);
        cur_dp[1] = weight[u];
        int cur_sz = 1;

        const auto& kids = children[static_cast<size_t>(u)];
        auto& u_choices = choices[static_cast<size_t>(u)];
        u_choices.reserve(kids.size());

        for (const int ch : kids) {
            const uint8_t ch_req = has_req[static_cast<size_t>(ch)];
            if (ch_req) u_req = 1;

            const auto& ch_dp = dp[static_cast<size_t>(ch)];
            const int ch_sz = std::min(budget - 1, sub_sz[static_cast<size_t>(ch)]);
            const int new_sz = std::min(budget, cur_sz + ch_sz);

            std::vector<double> next_dp(static_cast<size_t>(new_sz + 1), kNegInf);
            std::vector<int16_t> ch_choice(static_cast<size_t>(new_sz + 1), -1);

            const int b_min = ch_req ? 1 : 0;
            for (int a = 1; a <= cur_sz; ++a) {
                const double da = cur_dp[static_cast<size_t>(a)];
                if (da <= kNegInfHalf) continue;
                const int b_hi = std::min(ch_sz, budget - a);
                if (b_min == 0) {
                    // b == 0: skip child subtree
                    if (da > next_dp[static_cast<size_t>(a)]) {
                        next_dp[static_cast<size_t>(a)] = da;
                        ch_choice[static_cast<size_t>(a)] = 0;
                    }
                }
                const int b_start = (b_min == 0) ? 1 : b_min;
                for (int b = b_start; b <= b_hi; ++b) {
                    const double db = ch_dp[static_cast<size_t>(b)];
                    if (db <= kNegInfHalf) continue;
                    const double cand = da + db;
                    const int ab = a + b;
                    if (cand > next_dp[static_cast<size_t>(ab)]) {
                        next_dp[static_cast<size_t>(ab)] = cand;
                        ch_choice[static_cast<size_t>(ab)] = static_cast<int16_t>(b);
                    }
                }
            }

            cur_dp = std::move(next_dp);
            cur_sz = new_sz;
            u_choices.push_back(std::move(ch_choice));
            // Free child DP table immediately once merged into parent to keep peak memory tiny.
            dp[static_cast<size_t>(ch)].clear();
            dp[static_cast<size_t>(ch)].shrink_to_fit();
        }

        has_req[static_cast<size_t>(u)] = u_req;
        sub_sz[static_cast<size_t>(u)] = cur_sz;
        dp[static_cast<size_t>(u)] = std::move(cur_dp);
    }

    if (budget > sub_sz[static_cast<size_t>(root)] || dp[static_cast<size_t>(root)][static_cast<size_t>(budget)] <= kNegInfHalf) {
        *out_count = 0;
        *out_best_val = kNegInf;
        return -1;
    }

    // Iterative reconstruction (safe for deep trees up to N = 100k+).
    std::vector<std::pair<int, int>> stack;
    stack.reserve(static_cast<size_t>(budget));
    stack.emplace_back(root, budget);

    int written = 0;
    while (!stack.empty()) {
        const auto [u, rem_init] = stack.back();
        stack.pop_back();
        if (rem_init <= 0 || written >= budget) {
            *out_count = 0;
            *out_best_val = kNegInf;
            return -1;
        }
        out_nodes[written++] = u;

        const auto& kids = children[static_cast<size_t>(u)];
        const auto& u_choices = choices[static_cast<size_t>(u)];
        int rem = rem_init;
        for (int idx = static_cast<int>(kids.size()) - 1; idx >= 0; --idx) {
            if (rem < 0 || rem >= static_cast<int>(u_choices[static_cast<size_t>(idx)].size())) {
                *out_count = 0;
                *out_best_val = kNegInf;
                return -1;
            }
            const int b = static_cast<int>(u_choices[static_cast<size_t>(idx)][static_cast<size_t>(rem)]);
            if (b < 0) {
                *out_count = 0;
                *out_best_val = kNegInf;
                return -1;
            }
            if (b > 0) {
                stack.emplace_back(kids[static_cast<size_t>(idx)], b);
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
    *out_best_val = dp[static_cast<size_t>(root)][static_cast<size_t>(budget)];
    return 0;
}

bool build_children_from_parent(
    int n,
    const int* order,
    const int* parent_idx,
    int& out_root,
    std::vector<std::vector<int>>& children
) {
    if (n <= 0 || order == nullptr || parent_idx == nullptr) return false;
    out_root = order[0];
    if (out_root < 0 || out_root >= n || parent_idx[out_root] != -1) return false;

    children.assign(static_cast<size_t>(n), {});
    std::vector<int> pos(static_cast<size_t>(n), -1);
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
        children[static_cast<size_t>(p)].push_back(u);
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
    int root = -1;
    std::vector<std::vector<int>> children;
    if (!build_children_from_parent(n, order, parent_idx, root, children)) {
        if (out_count != nullptr) *out_count = 0;
        if (out_best_val != nullptr) *out_best_val = kNegInf;
        return -1;
    }
    return solve_single_on_children(n, root, order, children, weight, req, budget, out_nodes, out_count, out_best_val);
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
    int root = -1;
    std::vector<std::vector<int>> children;
    if (!build_children_from_parent(n, order, parent_idx, root, children)) {
        for (int p = 0; p < num_problems; ++p) {
            out_counts[p] = 0;
            out_best_vals[p] = kNegInf;
        }
        return -1;
    }
    int ok_count = 0;
    for (int p = 0; p < num_problems; ++p) {
        const int rc = solve_single_on_children(
            n,
            root,
            order,
            children,
            weights_flat + static_cast<size_t>(p) * static_cast<size_t>(n),
            req,
            budget,
            out_nodes_flat + static_cast<size_t>(p) * static_cast<size_t>(budget),
            out_counts + p,
            out_best_vals + p
        );
        if (rc == 0) ++ok_count;
    }
    return ok_count;
}

}  // extern "C"
