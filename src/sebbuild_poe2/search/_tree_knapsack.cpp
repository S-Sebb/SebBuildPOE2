// Strictly unseeded randomized-spanning-tree + exact tree-knapsack generator.
// ZERO knowledge of or bias toward any existing/shipped passive tree.
//
// Input format (stdin):
//   n root num_budgets B_1 ... B_m seed reps forbid_jewel_first
//   For each node i in 0..n-1:
//     id attr goal is_notable is_keystone is_jewel locked deg nb_0 ... nb_{deg-1}
//   Followed by:
//     num_feats
//     For each node i in 0..n-1:
//       f_0 f_1 ... f_{num_feats-1}
//
// Output format (stdout):
//   SINGLE mode (m == 1):
//     rep <prior_tag> <id_1> ... <id_{B_1}>
//   NESTED mode (m > 1):
//     rep <prior_tag> | <B_1 ids> | <B_2 ids> | ... | <B_m ids>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <queue>
#include <random>
#include <string>
#include <utility>
#include <vector>

using namespace std;

constexpr double NA = -1e15;

struct Node {
    int id;
    int attr;
    int goal;
    int is_notable;
    int is_keystone;
    int is_jewel;
    int locked;
    vector<int> nb;
    vector<double> feat;
};

struct State {
    double v = NA;
    short j = 0;
    short x = 0;  // 2*p + q
};

using Row = vector<array<State, 2>>;

struct Solver {
    int n;
    int root;
    const vector<Node>& ns;
    vector<vector<int>> kids;
    vector<double> weight;
    vector<char> active;
    vector<char> req_flag;
    vector<vector<Row>> memo;
    vector<int> path;

    Solver(int n_, int root_, const vector<Node>& ns_)
        : n(n_), root(root_), ns(ns_), kids(n_), weight(n_), active(n_, 1), req_flag(n_, 0), memo(n_) {}

    bool solve_dp(int i, int budget) {
        bool required = req_flag[i] != 0;
        auto& M = memo[i];
        M.clear();
        if (budget <= 0) {
            Row empty_r(1);
            if (!required) empty_r[0][0].v = 0.0;
            M.push_back(move(empty_r));
            return required;
        }
        Row cur(2);
        cur[1][ns[i].goal].v = weight[i];
        for (int ch : kids[i]) {
            if (!active[ch]) continue;
            bool take = solve_dp(ch, budget - 1);
            required |= take;
            auto& sub = memo[ch].back();
            int m = static_cast<int>(cur.size()) - 1;
            int sz = static_cast<int>(sub.size()) - 1;
            int lim = min(budget, m + sz);
            Row rr(lim + 1);
            for (int a = 1; a <= m; ++a) {
                for (int p = 0; p <= 1; ++p) {
                    if (cur[a][p].v <= NA / 2) continue;
                    int b_hi = min(budget - a, sz);
                    for (int b = (take ? 1 : 0); b <= b_hi; ++b) {
                        for (int q = 0; q <= 1; ++q) {
                            if (sub[b][q].v <= NA / 2) continue;
                            double sc = cur[a][p].v + sub[b][q].v;
                            State& st = rr[a + b][p | q];
                            if (sc > st.v) {
                                st = {sc, static_cast<short>(b), static_cast<short>(2 * p + q)};
                            }
                        }
                    }
                }
            }
            M.push_back(move(rr));
            cur = M.back();
        }
        if (ns[i].attr) {
            for (auto& pr : cur) pr[0].v = NA;
        }
        if (!required) cur[0][0].v = 0.0;
        if (M.empty()) {
            M.push_back(move(cur));
        } else {
            M.back() = move(cur);
        }
        return required;
    }

    bool pick(int i, int a, int p) {
        if (a <= 0) return true;
        path.push_back(i);
        vector<int> act_kids;
        act_kids.reserve(kids[i].size());
        for (int ch : kids[i]) {
            if (active[ch]) act_kids.push_back(ch);
        }
        if (static_cast<int>(act_kids.size()) == 0) {
            return a == 1;
        }
        if (memo[i].size() < act_kids.size()) return false;
        for (int idx = static_cast<int>(act_kids.size()) - 1; idx >= 0; --idx) {
            if (a < 0 || a >= static_cast<int>(memo[i][idx].size())) return false;
            State s = memo[i][idx][a][p];
            if (s.v <= NA / 2) return false;
            if (!pick(act_kids[idx], s.j, s.x & 1)) return false;
            a -= s.j;
            p = s.x >> 1;
        }
        return a == 1;
    }

    bool extract(int budget_excl_root, vector<int>& out_indices) {
        int K = budget_excl_root + 1;
        solve_dp(root, K);
        if (memo[root].empty()) return false;
        auto& m = memo[root].back();
        if (static_cast<int>(m.size()) <= K) return false;
        int p = (m[K][0].v > m[K][1].v) ? 0 : 1;
        if (m[K][p].v <= NA / 2) return false;
        path.clear();
        if (!pick(root, K, p)) return false;
        if (static_cast<int>(path.size()) != K) return false;
        out_indices.clear();
        out_indices.reserve(budget_excl_root);
        for (int idx : path) {
            if (idx != root) out_indices.push_back(idx);
        }
        return static_cast<int>(out_indices.size()) == budget_excl_root;
    }
};

int main() {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);

    int n, root, num_b, reps, forbid_jewel_first;
    uint64_t seed;
    if (!(cin >> n >> root >> num_b)) return 1;
    vector<int> budgets(num_b);
    for (int i = 0; i < num_b; ++i) cin >> budgets[i];
    cin >> seed >> reps >> forbid_jewel_first;

    vector<Node> ns(n);
    vector<int> notables, keystones, jewels;
    for (int i = 0; i < n; ++i) {
        int deg;
        cin >> ns[i].id >> ns[i].attr >> ns[i].goal >> ns[i].is_notable >> ns[i].is_keystone >> ns[i].is_jewel >>
            ns[i].locked >> deg;
        ns[i].nb.resize(deg);
        for (int j = 0; j < deg; ++j) cin >> ns[i].nb[j];
        if (ns[i].is_notable) notables.push_back(i);
        if (ns[i].is_keystone) keystones.push_back(i);
        if (ns[i].is_jewel) jewels.push_back(i);
    }
    int num_feats;
    cin >> num_feats;
    for (int i = 0; i < n; ++i) {
        ns[i].feat.resize(num_feats);
        for (int f = 0; f < num_feats; ++f) cin >> ns[i].feat[f];
    }

    int max_B = *max_element(budgets.begin(), budgets.end());
    mt19937_64 rng(seed);
    uniform_real_distribution<double> u01(0.0, 1.0);
    normal_distribution<double> n01(0.0, 1.0);

    vector<int> root_hop(n, 1000000000);
    {
        queue<int> q;
        root_hop[root] = 0;
        q.push(root);
        while (!q.empty()) {
            int u = q.front();
            q.pop();
            for (int v : ns[u].nb) {
                if (root_hop[v] > root_hop[u] + 1) {
                    root_hop[v] = root_hop[u] + 1;
                    q.push(v);
                }
            }
        }
    }
    vector<int> reach_notables, reach_keystones, reach_jewels;
    int anchor_max_hop = min(24, max(8, static_cast<int>(max_B * 0.25)));
    for (int x : notables)
        if (root_hop[x] <= anchor_max_hop) reach_notables.push_back(x);
    for (int x : keystones)
        if (root_hop[x] <= anchor_max_hop) reach_keystones.push_back(x);
    for (int x : jewels)
        if (root_hop[x] <= anchor_max_hop) reach_jewels.push_back(x);

    Solver solver(n, root, ns);
    vector<double> fw(num_feats, 0.0);

    for (int rep = 0; rep < reps; ++rep) {
        int mode = rep % 12;
        string tag;
        // Features: [0]=boss_off/heur, [1]=clear_off, [2]=es_ev_def, [3]=life_arm_def, [4]=crit_as, [5]=mana_util
        fill(fw.begin(), fw.end(), 0.0);
        double notable_bonus = 2.0 * u01(rng);
        double jewel_bonus = 20.0 + 120.0 * u01(rng);
        double keystone_bonus = -140.0;
        double attr_pen = -10.0 + 8.0 * u01(rng);
        double noise_sd = 2.0 + 12.0 * u01(rng);
        double edge_jitter = 0.25 + 1.1 * u01(rng);
        bool suppress_keystone_feats = true;

        if (mode == 0) {
            tag = "off_boss";
            fw[0] = 1.4 + 1.6 * u01(rng);
            if (num_feats > 1) fw[1] = 0.2 + 0.6 * u01(rng);
            if (num_feats > 2) fw[2] = 0.1 + 0.6 * u01(rng);
            if (num_feats > 4) fw[4] = 0.4 + 1.2 * u01(rng);
            if (num_feats > 5) fw[5] = 0.3 + 1.0 * u01(rng);
        } else if (mode == 1) {
            tag = "off_clear";
            fw[0] = 0.8 + 1.0 * u01(rng);
            if (num_feats > 1) fw[1] = 1.2 + 1.8 * u01(rng);
            if (num_feats > 2) fw[2] = 0.1 + 0.6 * u01(rng);
            if (num_feats > 4) fw[4] = 0.4 + 1.0 * u01(rng);
            if (num_feats > 5) fw[5] = 0.3 + 1.0 * u01(rng);
        } else if (mode == 2) {
            tag = "balanced";
            fw[0] = 1.0 + 1.2 * u01(rng);
            if (num_feats > 1) fw[1] = 0.3 + 0.8 * u01(rng);
            if (num_feats > 2) fw[2] = 0.2 + 1.2 * u01(rng);
            if (num_feats > 4) fw[4] = 0.3 + 1.0 * u01(rng);
            if (num_feats > 5) fw[5] = 0.5 + 1.5 * u01(rng);
            noise_sd = 0.5 + 6.0 * u01(rng);
            edge_jitter = 0.15 + 0.6 * u01(rng);
        } else if (mode == 3) {
            tag = "es_ev";
            fw[0] = 0.9 + 1.0 * u01(rng);
            if (num_feats > 1) fw[1] = 0.2 + 0.6 * u01(rng);
            if (num_feats > 2) fw[2] = 1.0 + 2.2 * u01(rng);
            if (num_feats > 3) fw[3] = -0.1 + 0.2 * u01(rng);
            if (num_feats > 5) fw[5] = 0.5 + 1.5 * u01(rng);
            noise_sd = 1.0 + 7.0 * u01(rng);
        } else if (mode == 4) {
            tag = "life_arm";
            fw[0] = 0.9 + 1.0 * u01(rng);
            if (num_feats > 1) fw[1] = 0.3 + 0.7 * u01(rng);
            if (num_feats > 2) fw[2] = -0.1 + 0.3 * u01(rng);
            if (num_feats > 3) fw[3] = 1.5 + 3.0 * u01(rng);
            if (num_feats > 5) fw[5] = 0.4 + 1.2 * u01(rng);
        } else if (mode == 5) {
            tag = "hybrid_def";
            fw[0] = 1.0 + 1.0 * u01(rng);
            if (num_feats > 1) fw[1] = 0.2 + 0.6 * u01(rng);
            if (num_feats > 2) fw[2] = 0.5 + 1.4 * u01(rng);
            if (num_feats > 3) fw[3] = 0.6 + 1.5 * u01(rng);
            if (num_feats > 5) fw[5] = 0.6 + 1.8 * u01(rng);
            noise_sd = 1.0 + 8.0 * u01(rng);
        } else if (mode == 6) {
            tag = "crit_speed";
            fw[0] = 1.0 + 1.0 * u01(rng);
            if (num_feats > 2) fw[2] = 0.3 + 1.0 * u01(rng);
            if (num_feats > 4) fw[4] = 1.0 + 2.2 * u01(rng);
            if (num_feats > 5) fw[5] = 0.5 + 1.5 * u01(rng);
            noise_sd = 1.0 + 7.0 * u01(rng);
        } else if (mode == 7) {
            tag = "jewel_stack";
            fw[0] = 1.0 + 1.0 * u01(rng);
            if (num_feats > 2) fw[2] = 0.4 + 1.2 * u01(rng);
            if (num_feats > 5) fw[5] = 0.4 + 1.2 * u01(rng);
            jewel_bonus = 90.0 + 180.0 * u01(rng);
            attr_pen = -6.0 + 6.0 * u01(rng);
            noise_sd = 0.5 + 6.0 * u01(rng);
        } else if (mode == 8) {
            tag = "keystone_anchor";
            fw[0] = 0.8 + 1.0 * u01(rng);
            if (num_feats > 2) fw[2] = 0.3 + 1.0 * u01(rng);
            if (num_feats > 5) fw[5] = 0.4 + 1.2 * u01(rng);
            keystone_bonus = 10.0 + 35.0 * u01(rng);
            suppress_keystone_feats = false;
        } else if (mode == 9) {
            tag = "es_crit_jewel";
            fw[0] = 1.2 + 1.0 * u01(rng);
            if (num_feats > 1) fw[1] = 0.2 + 0.6 * u01(rng);
            if (num_feats > 2) fw[2] = 0.5 + 1.6 * u01(rng);
            if (num_feats > 4) fw[4] = 0.6 + 1.6 * u01(rng);
            if (num_feats > 5) fw[5] = 0.6 + 1.8 * u01(rng);
            jewel_bonus = 70.0 + 150.0 * u01(rng);
            noise_sd = 0.5 + 5.0 * u01(rng);
            edge_jitter = 0.1 + 0.5 * u01(rng);
        } else if (mode == 10) {
            tag = "ci_es";
            fw[0] = 0.8 + 1.0 * u01(rng);
            if (num_feats > 2) fw[2] = 1.8 + 3.2 * u01(rng);
            if (num_feats > 3) fw[3] = -0.5;
            if (num_feats > 5) fw[5] = 0.5 + 1.5 * u01(rng);
            keystone_bonus = 0.0;
            suppress_keystone_feats = false;
        } else {
            tag = "wild_random";
            for (int f = 0; f < num_feats; ++f) fw[f] = -0.2 + 2.2 * u01(rng);
            keystone_bonus = -30.0 + 60.0 * u01(rng);
            noise_sd = 14.0 + 32.0 * u01(rng);
            edge_jitter = 0.8 + 2.5 * u01(rng);
            suppress_keystone_feats = false;
        }

        // Random anchor cluster boosts on 45% of reps (after the first 24 pure-prior reps)
        vector<double> anchor_boost(n, 0.0);
        if (rep >= 24 && u01(rng) < 0.45) {
            int n_anc = 1 + static_cast<int>(rng() % 2);
            for (int a = 0; a < n_anc; ++a) {
                int pick_idx = -1;
                if (mode == 8 && !reach_keystones.empty() && a == 0) {
                    pick_idx = reach_keystones[rng() % reach_keystones.size()];
                } else if (mode == 7 && !reach_jewels.empty() && a == 0) {
                    pick_idx = reach_jewels[rng() % reach_jewels.size()];
                } else if (!reach_notables.empty()) {
                    pick_idx = reach_notables[rng() % reach_notables.size()];
                }
                if (pick_idx >= 0) {
                    anchor_boost[pick_idx] += 25.0 + 65.0 * u01(rng);
                }
            }
        }

        vector<double> cost(n, 1.0);
        for (int i = 0; i < n; ++i) {
            double v = 0.0;
            if (!(ns[i].is_keystone && suppress_keystone_feats)) {
                for (int f = 0; f < num_feats; ++f) v += fw[f] * ns[i].feat[f];
            }
            if (ns[i].is_notable) v += notable_bonus;
            if (ns[i].is_jewel) v += jewel_bonus;
            if (ns[i].is_keystone) v += keystone_bonus;
            if (ns[i].attr) v += attr_pen;
            v += anchor_boost[i] + noise_sd * n01(rng);
            solver.weight[i] = v;
            cost[i] = 0.25 + edge_jitter * u01(rng);
            if (anchor_boost[i] > 0.0) cost[i] *= 0.35;
        }

        vector<double> dist(n, 1e18);
        vector<int> par(n, -1);
        vector<int> dep(n, 0);
        for (int i = 0; i < n; ++i) solver.kids[i].clear();
        using PD = pair<double, int>;
        priority_queue<PD, vector<PD>, greater<PD>> pq;
        dist[root] = 0.0;
        pq.emplace(0.0, root);
        while (!pq.empty()) {
            auto [d, u] = pq.top();
            pq.pop();
            if (d > dist[u] || dep[u] >= max_B) continue;
            for (int v : ns[u].nb) {
                double nd = d + cost[v];
                if (nd < dist[v]) {
                    dist[v] = nd;
                    par[v] = u;
                    dep[v] = dep[u] + 1;
                    pq.emplace(nd, v);
                }
            }
        }
        for (int i = 0; i < n; ++i) {
            if (par[i] >= 0) solver.kids[par[i]].push_back(i);
        }

        fill(solver.active.begin(), solver.active.end(), 1);
        for (int i = 0; i < n; ++i) solver.req_flag[i] = static_cast<char>(ns[i].locked);
        solver.req_flag[root] = 1;

        if (num_b == 1) {
            if (forbid_jewel_first) {
                for (int i = 0; i < n; ++i)
                    if (ns[i].is_jewel) solver.active[i] = 0;
            }
            vector<int> chosen;
            if (!solver.extract(budgets[0], chosen)) continue;
            cout << rep << ' ' << tag;
            for (int idx : chosen) cout << ' ' << ns[idx].id;
            cout << '\n';
        } else {
            bool top_down = (rep % 2 == 0);
            vector<vector<int>> stages(num_b);
            bool ok = true;
            if (top_down) {
                vector<char> cur_act(n, 1);
                for (int k = num_b - 1; k >= 0; --k) {
                    solver.active = cur_act;
                    if (k == 0 && forbid_jewel_first) {
                        for (int i = 0; i < n; ++i)
                            if (ns[i].is_jewel) solver.active[i] = 0;
                    }
                    if (!solver.extract(budgets[k], stages[k])) {
                        ok = false;
                        break;
                    }
                    fill(cur_act.begin(), cur_act.end(), 0);
                    cur_act[root] = 1;
                    for (int idx : stages[k]) cur_act[idx] = 1;
                }
            } else {
                for (int k = 0; k < num_b; ++k) {
                    fill(solver.active.begin(), solver.active.end(), 1);
                    if (k == 0 && forbid_jewel_first) {
                        for (int i = 0; i < n; ++i)
                            if (ns[i].is_jewel) solver.active[i] = 0;
                    }
                    if (!solver.extract(budgets[k], stages[k])) {
                        ok = false;
                        break;
                    }
                    for (int idx : stages[k]) solver.req_flag[idx] = 1;
                }
            }
            if (!ok) continue;
            cout << rep << ' ' << tag;
            for (int k = 0; k < num_b; ++k) {
                cout << " |";
                for (int idx : stages[k]) cout << ' ' << ns[idx].id;
            }
            cout << '\n';
        }
    }
    return 0;
}
