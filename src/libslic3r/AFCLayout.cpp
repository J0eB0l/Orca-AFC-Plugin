#include "AFCLayout.hpp"

#include <algorithm>
#include <cstddef>
#include <functional>
#include <limits>
#include <map>
#include <numeric>
#include <set>
#include <utility>

namespace Slic3r::AFCLayout {

Changes count_changes(const std::vector<std::vector<unsigned int>>& layer_filaments, const std::vector<int>& toolhead_of)
{
    Changes out;
    out.loads.assign(toolhead_of.size(), 0);
    std::map<int, int> last; // per toolhead, the filament it holds
    for (size_t layer = 0; layer < layer_filaments.size(); ++layer) {
        std::map<int, std::set<int>> on_head;
        for (unsigned int filament : layer_filaments[layer])
            if (filament < toolhead_of.size() && toolhead_of[filament] >= 0)
                on_head[toolhead_of[filament]].insert(int(filament));
        std::set<int> next;
        if (layer + 1 < layer_filaments.size())
            next.insert(layer_filaments[layer + 1].begin(), layer_filaments[layer + 1].end());
        for (const auto& [head, filaments] : on_head) {
            const auto held  = last.find(head);
            const int  start = held != last.end() && filaments.count(held->second) ? held->second : -1;
            int        end   = -1;
            bool       holding = held != last.end();
            for (int filament : filaments) {
                if (filament == start)
                    continue;
                if (holding) {
                    ++out.loads[filament];
                    ++out.lane_changes;
                }
                holding = true;
                if (end < 0 || next.count(filament))
                    end = filament;
            }
            last[head] = end >= 0 ? end : start;
        }
    }
    return out;
}

double Times::flush_seconds(int toolhead, int from, int to) const
{
    if (toolhead < 0 || from < 0 || to < 0 || size_t(toolhead) >= flush.size() || size_t(from) >= flush[toolhead].size() ||
        size_t(to) >= flush[toolhead][from].size())
        return 0.;
    return flush[toolhead][from][to];
}

namespace {

// Where a walk of a print's layers is between two of them.
struct WalkState
{
    std::map<int, int> loaded; // per toolhead once it loaded, the filament in it, -1 when it was taken out
    std::map<int, int> nozzle; // per toolhead, the filament it last printed
    std::map<int, int> holder; // per inlet, the filament loaded through it
    std::map<int, int> where;  // per filament loaded, the toolhead it is in
    int                active = -1;

    bool operator==(const WalkState& other) const
    {
        return active == other.active && loaded == other.loaded && nozzle == other.nozzle && holder == other.holder &&
               where == other.where;
    }
};

// Walks one layer of run() on from `state`, each filament on the toolhead head_of(layer, filament) (-1 not
// printed), and adds what it spends to `out`, the loads of the filaments `out.loads` has.
template<class HeadOf>
void walk_layer(const std::vector<std::vector<unsigned int>>& layer_filaments, size_t layer, const HeadOf& head_of,
                const std::vector<int>& inlet_of, const Times& times, WalkState& state, Run& out)
{
    std::map<int, int>& loaded = state.loaded;
    std::map<int, int>& nozzle = state.nozzle;
    std::map<int, int>& holder = state.holder;
    std::map<int, int>& where  = state.where;
    int&                active = state.active;
    auto inlet = [&inlet_of](int filament) { return size_t(filament) < inlet_of.size() ? inlet_of[filament] : -1; };
    // Takes a filament out of the toolhead it is in: 1 when it was in one.
    auto take_out = [&](int filament) {
        const auto in = where.find(filament);
        if (in == where.end())
            return 0;
        loaded[in->second] = -1;
        where.erase(in);
        return 1;
    };
    auto print = [&](int head, int filament) {
        if (active >= 0 && active != head) {
            ++out.tool_changes;
            out.seconds += times.tool_change;
        }
        active          = head;
        const auto held = loaded.find(head);
        if (held != loaded.end() && held->second == filament)
            return;
        // A load counts the filaments it takes out: the one in its toolhead, the one its inlet holds and, for
        // a lane the switch sends to another toolhead than the one it is in, itself out of that one.
        int unloads = 0;
        if (held != loaded.end() && held->second >= 0) {
            ++unloads;
            holder.erase(inlet(held->second));
            where.erase(held->second);
        }
        unloads += take_out(filament);
        if (const int in = inlet(filament); in >= 0) {
            if (const auto other = holder.find(in); other != holder.end() && other->second != filament)
                unloads += take_out(other->second);
            holder[in] = filament;
        }
        if (size_t(filament) < out.loads.size())
            out.loads[filament] += unloads;
        out.lane_changes += unloads;
        loaded[head]    = filament;
        where[filament] = head;
        if (const auto last = nozzle.find(head); last != nozzle.end() && last->second != filament) {
            ++out.flushes;
            out.seconds += times.flush_seconds(head, last->second, filament);
        } else if (last != nozzle.end())
            out.seconds += times.reload;
        nozzle[head] = filament;
    };
    std::map<int, std::set<int>> on_head;
    for (unsigned int filament : layer_filaments[layer])
        if (const int head = head_of(layer, filament); head >= 0)
            on_head[head].insert(int(filament));
    std::map<int, int> next; // the next layer's filaments on their toolheads
    std::set<int>      next_heads;
    if (layer + 1 < layer_filaments.size())
        for (unsigned int filament : layer_filaments[layer + 1]) {
            const int head      = head_of(layer + 1, filament);
            next[int(filament)] = head;
            if (head >= 0)
                next_heads.insert(head);
        }
    auto next_on = [&next](int filament, int head) {
        const auto it = next.find(filament);
        return it != next.end() && it->second == head;
    };
    // The toolhead the layer starts on first, the ones the next layer uses last.
    std::vector<int> heads;
    for (const auto& [head, filaments] : on_head)
        heads.push_back(head);
    auto rank = [&](int head) { return head == active ? 0 : next_heads.count(head) ? 2 : 1; };
    std::stable_sort(heads.begin(), heads.end(), [&rank](int a, int b) { return rank(a) < rank(b); });
    for (int head : heads) {
        const std::set<int>& filaments = on_head[head];
        const auto           held      = loaded.find(head);
        const int            start     = held != loaded.end() && filaments.count(held->second) ? held->second : -1;
        int                  end       = -1;
        for (int filament : filaments)
            if (filament != start && (end < 0 || next_on(filament, head)))
                end = filament;
        if (start >= 0)
            print(head, start);
        for (int filament : filaments)
            if (filament != start && filament != end)
                print(head, filament);
        if (end >= 0)
            print(head, end);
    }
}

template<class HeadOf>
Run walk(const std::vector<std::vector<unsigned int>>& layer_filaments, size_t filaments, const HeadOf& head_of,
         const std::vector<int>& inlet_of, const Times& times)
{
    Run out;
    out.loads.assign(filaments, 0);
    WalkState state;
    for (size_t layer = 0; layer < layer_filaments.size(); ++layer)
        walk_layer(layer_filaments, layer, head_of, inlet_of, times, state, out);
    return out;
}

} // namespace

Run run(const std::vector<std::vector<unsigned int>>& layer_filaments, const std::vector<int>& toolhead_of,
        const std::vector<int>& inlet_of, const Times& times)
{
    return walk(
        layer_filaments, toolhead_of.size(),
        [&toolhead_of](size_t, unsigned int filament) { return filament < toolhead_of.size() ? toolhead_of[filament] : -1; },
        inlet_of, times);
}

Run run(const std::vector<std::vector<unsigned int>>& layer_filaments, const std::vector<std::vector<int>>& layer_toolheads,
        const std::vector<int>& inlet_of, const Times& times)
{
    size_t filaments = 0;
    for (const std::vector<int>& toolheads : layer_toolheads)
        filaments = std::max(filaments, toolheads.size());
    return walk(
        layer_filaments, filaments,
        [&layer_toolheads](size_t layer, unsigned int filament) {
            return layer < layer_toolheads.size() && filament < layer_toolheads[layer].size() ? layer_toolheads[layer][filament] : -1;
        },
        inlet_of, times);
}

std::vector<int> switch_in_place(const std::vector<std::vector<unsigned int>>& layer_filaments, const std::vector<int>& toolhead_of,
                                 const std::vector<int>& other_of, const std::vector<int>& inlet_of, const Times& times,
                                 double lane_seconds)
{
    auto cost = [&](const std::vector<int>& heads) {
        const Run walked = run(layer_filaments, heads, inlet_of, times);
        return walked.seconds + walked.lane_changes * lane_seconds;
    };
    std::vector<int> best      = toolhead_of;
    double           best_cost = cost(best);
    for (bool better = true; better;) {
        better = false;
        for (size_t f = 0; f < best.size() && f < other_of.size(); ++f) {
            if (toolhead_of[f] < 0 || other_of[f] < 0 || other_of[f] == toolhead_of[f])
                continue;
            std::vector<int> candidate = best;
            candidate[f]               = best[f] == toolhead_of[f] ? other_of[f] : toolhead_of[f];
            if (const double c = cost(candidate); c < best_cost - 1e-6) {
                best      = std::move(candidate);
                best_cost = c;
                better    = true;
            }
        }
    }
    return best;
}

std::vector<std::vector<int>> switch_by_layer(const std::vector<std::vector<unsigned int>>& layer_filaments,
                                              const std::vector<int>& toolhead_of, const std::vector<int>& other_of,
                                              const std::vector<int>& inlet_of, const Times& times, double lane_seconds)
{
    const std::vector<int>        start  = switch_in_place(layer_filaments, toolhead_of, other_of, inlet_of, times, lane_seconds);
    const size_t                  layers = layer_filaments.size();
    std::vector<std::vector<int>> plan(layers, start);
    auto head_of = [&plan](size_t layer, unsigned int filament) { return filament < plan[layer].size() ? plan[layer][filament] : -1; };
    auto cost    = [lane_seconds](const Run& walked) { return walked.seconds + walked.lane_changes * lane_seconds; };
    // The walk of the plan: where it is before each layer and what each layer costs. A change to some layers is
    // walked again from the layer before them, which ends on a filament the next layer prints, until the walk is
    // where it was before a layer after them: from there on it costs what it did.
    std::vector<WalkState> before(layers + 1);
    std::vector<double>    spent(layers);
    for (size_t layer = 0; layer < layers; ++layer) {
        Run walked;
        before[layer + 1] = before[layer];
        walk_layer(layer_filaments, layer, head_of, inlet_of, times, before[layer + 1], walked);
        spent[layer] = cost(walked);
    }
    // Each layer walked again spends one; a print with very many runs stops improving once they are spent.
    size_t budget = 2000000;
    // The runs of layers that print the same filaments, [first, last).
    std::vector<std::set<unsigned int>>    sets;
    std::vector<std::pair<size_t, size_t>> runs;
    for (size_t layer = 0; layer < layers; ++layer) {
        std::set<unsigned int> filaments(layer_filaments[layer].begin(), layer_filaments[layer].end());
        if (!sets.empty() && sets.back() == filaments)
            runs.back().second = layer + 1;
        else {
            sets.push_back(std::move(filaments));
            runs.emplace_back(layer, layer + 1);
        }
    }
    std::vector<WalkState> walked_before;
    std::vector<double>    walked_spent;
    for (bool better = true; better && budget > 0;) {
        better = false;
        for (size_t f = 0; f < start.size() && f < other_of.size(); ++f) {
            if (toolhead_of[f] < 0 || other_of[f] < 0 || other_of[f] == toolhead_of[f])
                continue;
            for (size_t r = 0; r < runs.size() && budget > 0; ++r) {
                if (!sets[r].count((unsigned int) f))
                    continue;
                const auto [first, last] = runs[r];
                const int from           = plan[first][f];
                const int to             = from == toolhead_of[f] ? other_of[f] : toolhead_of[f];
                for (size_t layer = first; layer < last; ++layer)
                    plan[layer][f] = to;
                const size_t begin = first > 0 ? first - 1 : 0;
                WalkState    state = before[begin];
                double       saved = 0.;
                walked_before.clear();
                walked_spent.clear();
                for (size_t layer = begin; layer < layers; ++layer) {
                    Run walked;
                    walk_layer(layer_filaments, layer, head_of, inlet_of, times, state, walked);
                    walked_spent.push_back(cost(walked));
                    saved += spent[layer] - walked_spent.back();
                    walked_before.push_back(state);
                    budget -= std::min<size_t>(budget, 1);
                    if (layer + 1 >= last && state == before[layer + 1])
                        break;
                }
                if (saved > 1e-6) {
                    for (size_t i = 0; i < walked_spent.size(); ++i) {
                        spent[begin + i]      = walked_spent[i];
                        before[begin + i + 1] = std::move(walked_before[i]);
                    }
                    better = true;
                } else
                    for (size_t layer = first; layer < last; ++layer)
                        plan[layer][f] = from;
            }
        }
    }
    // A layer that does not print a filament keeps it where it last printed, and before its first print where
    // that is, so the first layer's toolheads are where each filament starts.
    for (size_t f = 0; f < start.size(); ++f) {
        int head = -1;
        for (size_t layer = 0; layer < plan.size() && head < 0; ++layer)
            if (std::find(layer_filaments[layer].begin(), layer_filaments[layer].end(), (unsigned int) f) != layer_filaments[layer].end())
                head = plan[layer][f];
        if (head < 0)
            continue;
        for (size_t layer = 0; layer < plan.size(); ++layer) {
            if (std::find(layer_filaments[layer].begin(), layer_filaments[layer].end(), (unsigned int) f) != layer_filaments[layer].end())
                head = plan[layer][f];
            else
                plan[layer][f] = head;
        }
    }
    return plan;
}

std::vector<double> rank_units(const std::vector<std::string>& units, const std::vector<double>& seconds,
                               const std::vector<std::string>& preferred)
{
    auto rank_of = [&preferred](const std::string& unit) {
        return size_t(std::find(preferred.begin(), preferred.end(), unit) - preferred.begin());
    };
    std::vector<size_t> order(units.size());
    std::iota(order.begin(), order.end(), 0);
    std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) {
        const size_t ra = rank_of(units[a]), rb = rank_of(units[b]);
        return ra != rb ? ra < rb : seconds[a] < seconds[b];
    });
    std::vector<double> sorted = seconds;
    std::sort(sorted.begin(), sorted.end());
    std::vector<double> out(units.size());
    for (size_t i = 0; i < order.size(); ++i)
        out[order[i]] = sorted[i];
    return out;
}

// The cheapest assignment of each row to its own column (rows <= columns), by the Hungarian method.
static std::vector<int> assign(const std::vector<std::vector<double>>& cost)
{
    const size_t n = cost.size(), m = n ? cost.front().size() : 0;
    const double inf = std::numeric_limits<double>::infinity();
    // 1-based, column 0 the free start: p[j] the row column j holds, way[] the path to augment.
    std::vector<double> u(n + 1, 0.), v(m + 1, 0.);
    std::vector<size_t> p(m + 1, 0), way(m + 1, 0);
    for (size_t i = 1; i <= n; ++i) {
        p[0]                = i;
        size_t              j0 = 0;
        std::vector<double> minv(m + 1, inf);
        std::vector<bool>   used(m + 1, false);
        do {
            used[j0]      = true;
            const size_t i0    = p[j0];
            double       delta = inf;
            size_t       j1    = 0;
            for (size_t j = 1; j <= m; ++j)
                if (!used[j]) {
                    const double cur = cost[i0 - 1][j - 1] - u[i0] - v[j];
                    if (cur < minv[j]) {
                        minv[j] = cur;
                        way[j]  = j0;
                    }
                    if (minv[j] < delta) {
                        delta = minv[j];
                        j1    = j;
                    }
                }
            for (size_t j = 0; j <= m; ++j)
                if (used[j]) {
                    u[p[j]] += delta;
                    v[j] -= delta;
                } else
                    minv[j] -= delta;
            j0 = j1;
        } while (p[j0] != 0);
        do {
            const size_t j1 = way[j0];
            p[j0]           = p[j1];
            j0              = j1;
        } while (j0 != 0);
    }
    std::vector<int> out(n, -1);
    for (size_t j = 1; j <= m; ++j)
        if (p[j] != 0)
            out[p[j] - 1] = int(j - 1);
    return out;
}

namespace {

// The lane each filament's spool is in now, -1 none.
std::vector<int> current_lanes(const std::vector<Lane>& lanes, size_t filaments)
{
    std::vector<int> current(filaments, -1);
    for (size_t l = 0; l < lanes.size(); ++l)
        if (lanes[l].loaded && lanes[l].filament >= 0 && size_t(lanes[l].filament) < current.size() && current[lanes[l].filament] < 0)
            current[lanes[l].filament] = int(l);
    return current;
}

bool printed(const std::vector<int>& toolhead_of, int filament)
{
    return filament >= 0 && size_t(filament) < toolhead_of.size() && toolhead_of[filament] >= 0;
}

// The filaments of `group` on toolhead_of, loaded most first, in the lanes of toolhead `head`: each
// filament's lane (-1 none, for the least loaded when the toolhead has too few lanes) and the cost.
std::pair<std::vector<std::pair<int, int>>, double> fill_toolhead(const std::vector<Lane>& lanes, const std::vector<int>& toolhead_of,
                                                                  const std::vector<int>& current, const std::vector<int>& loads,
                                                                  double move_seconds, int group, int head)
{
    std::vector<int> rows, columns;
    for (size_t f = 0; f < toolhead_of.size(); ++f)
        if (toolhead_of[f] == group)
            rows.push_back(int(f));
    for (size_t l = 0; l < lanes.size(); ++l)
        if (lanes[l].toolhead == head)
            columns.push_back(int(l));
    std::stable_sort(rows.begin(), rows.end(), [&loads](int a, int b) { return loads[a] > loads[b]; });
    std::vector<std::pair<int, int>> lane_of;
    // More filaments than lanes: the ones loaded least get none, which no layout should choose.
    double total = rows.size() > columns.size() ? 1e9 * double(rows.size() - columns.size()) : 0.;
    for (size_t r = columns.size(); r < rows.size(); ++r)
        lane_of.emplace_back(rows[r], -1);
    rows.resize(std::min(rows.size(), columns.size()));
    std::vector<std::vector<double>> cost(rows.size(), std::vector<double>(columns.size()));
    for (size_t r = 0; r < rows.size(); ++r)
        for (size_t c = 0; c < columns.size(); ++c) {
            const Lane& lane     = lanes[columns[c]];
            const bool  in_place = current[rows[r]] == columns[c];
            // A spool the print does not use has to make way.
            const bool clears = lane.loaded && !in_place && !printed(toolhead_of, lane.filament);
            cost[r][c]        = (in_place ? 0. : move_seconds) + (clears ? move_seconds : 0.) +
                         (rows[r] < int(loads.size()) ? loads[rows[r]] : 0) * lane.seconds;
        }
    const std::vector<int> column_of = assign(cost);
    for (size_t r = 0; r < rows.size(); ++r)
        if (column_of[r] >= 0) {
            lane_of.emplace_back(rows[r], columns[column_of[r]]);
            total += cost[r][column_of[r]];
        }
    return {lane_of, total};
}

// The lanes with each one behind a filament switch on the toolhead its spool prints on.
std::vector<Lane> serve(std::vector<Lane> lanes, const std::vector<int>& toolhead_of)
{
    const std::vector<int> current = current_lanes(lanes, toolhead_of.size());
    for (size_t f = 0; f < current.size(); ++f)
        if (current[f] >= 0 && toolhead_of[f] >= 0 && lanes[current[f]].other_toolhead == toolhead_of[f])
            std::swap(lanes[current[f]].toolhead, lanes[current[f]].other_toolhead);
    return lanes;
}

// The switch inlet of each filament's lane (lane_of), -1 none.
std::vector<int> inlets_of(const std::vector<Lane>& lanes, const std::vector<int>& lane_of)
{
    std::vector<int> inlets(lane_of.size(), -1);
    for (size_t f = 0; f < lane_of.size(); ++f)
        if (lane_of[f] >= 0)
            inlets[f] = lanes[lane_of[f]].inlet;
    return inlets;
}

// toolhead_of with one printed filament on another toolhead, or two on different toolheads swapped, while
// that lowers `cost`.
std::vector<int> improve_by(const std::vector<int>& toolhead_of, int heads, const std::function<double(const std::vector<int>&)>& cost)
{
    std::vector<int> best      = toolhead_of;
    double           best_cost = cost(best);
    std::vector<int> printed_filaments;
    for (size_t f = 0; f < best.size(); ++f)
        if (best[f] >= 0)
            printed_filaments.push_back(int(f));
    for (bool better = true; better;) {
        better = false;
        auto try_it = [&](std::vector<int>& candidate) {
            const double c = cost(candidate);
            if (c < best_cost - 1e-6) {
                best      = candidate;
                best_cost = c;
                better    = true;
            }
        };
        for (int f : printed_filaments)
            for (int head = 0; head < heads; ++head)
                if (head != best[f]) {
                    std::vector<int> candidate = best;
                    candidate[f]               = head;
                    try_it(candidate);
                }
        for (size_t a = 0; a < printed_filaments.size(); ++a)
            for (size_t b = a + 1; b < printed_filaments.size(); ++b)
                if (best[printed_filaments[a]] != best[printed_filaments[b]]) {
                    std::vector<int> candidate = best;
                    std::swap(candidate[printed_filaments[a]], candidate[printed_filaments[b]]);
                    try_it(candidate);
                }
    }
    return best;
}

} // namespace

std::vector<int> fit_toolheads(const std::vector<Lane>& lanes, const std::vector<int>& toolhead_of, const std::vector<int>& loads,
                               double move_seconds, int heads)
{
    if (heads < 2)
        return toolhead_of;
    const std::vector<int>           current = current_lanes(lanes, toolhead_of.size());
    std::vector<std::vector<double>> cost(heads, std::vector<double>(heads));
    for (int group = 0; group < heads; ++group)
        for (int head = 0; head < heads; ++head)
            cost[group][head] = fill_toolhead(lanes, toolhead_of, current, loads, move_seconds, group, head).second;
    const std::vector<int> head_of = assign(cost);
    std::vector<int>       out     = toolhead_of;
    for (int& head : out)
        if (head >= 0 && head < heads)
            head = head_of[head];
    return out;
}

Plan place(const std::vector<Lane>& lanes, const std::vector<int>& toolhead_of, const std::vector<int>& loads, double move_seconds)
{
    Plan plan;
    plan.lane_of.assign(toolhead_of.size(), -1);
    const std::vector<int> current = current_lanes(lanes, toolhead_of.size());
    std::set<int>          heads(toolhead_of.begin(), toolhead_of.end());
    heads.erase(-1);
    for (int head : heads) {
        const auto [lane_of, cost] = fill_toolhead(lanes, toolhead_of, current, loads, move_seconds, head, head);
        for (const auto& [filament, lane] : lane_of)
            plan.lane_of[filament] = lane;
        plan.cost += cost;
    }

    std::vector<bool> taken(lanes.size(), false);
    for (int lane : plan.lane_of)
        if (lane >= 0)
            taken[lane] = true;
    // The lanes a cleared spool can go to: the ones the moved spools leave, then the empty ones.
    std::vector<int> free_lanes;
    for (size_t f = 0; f < plan.lane_of.size(); ++f)
        if (plan.lane_of[f] >= 0 && current[f] >= 0 && current[f] != plan.lane_of[f] && !taken[current[f]])
            free_lanes.push_back(current[f]);
    for (size_t l = 0; l < lanes.size(); ++l)
        if (!lanes[l].loaded && !taken[l])
            free_lanes.push_back(int(l));
    for (size_t f = 0; f < plan.lane_of.size(); ++f) {
        const int to = plan.lane_of[f];
        if (to < 0 || current[f] == to)
            continue;
        plan.moves.push_back({int(f), current[f], to});
        if (!lanes[to].loaded || printed(toolhead_of, lanes[to].filament))
            continue;
        // The spool there swaps into the lane this one left when it can.
        auto spot = std::find(free_lanes.begin(), free_lanes.end(), current[f]);
        if (spot == free_lanes.end())
            spot = free_lanes.begin();
        const int place_to = spot == free_lanes.end() ? -1 : *spot;
        if (spot != free_lanes.end())
            free_lanes.erase(spot);
        plan.moves.push_back({lanes[to].filament, to, place_to});
    }
    return plan;
}

std::vector<int> improve(const std::vector<Lane>& lanes, const std::vector<std::vector<unsigned int>>& layer_filaments,
                         const std::vector<int>& toolhead_of, double move_seconds, int heads)
{
    return improve_by(toolhead_of, heads, [&](const std::vector<int>& heads_of) {
        return place(lanes, heads_of, count_changes(layer_filaments, heads_of).loads, move_seconds).cost;
    });
}

Routed route(const std::vector<Lane>& lanes, const std::vector<std::vector<unsigned int>>& layer_filaments,
             const std::vector<int>& toolhead_of, double move_seconds, const Times& times)
{
    const std::vector<Lane> served = serve(lanes, toolhead_of);
    const Run before = run(layer_filaments, toolhead_of, inlets_of(served, current_lanes(served, toolhead_of.size())), times);
    Routed    out;
    out.plan = place(served, toolhead_of, before.loads, move_seconds);
    out.run  = run(layer_filaments, toolhead_of, inlets_of(served, out.plan.lane_of), times);
    out.plan.cost += out.run.seconds;
    for (size_t f = 0; f < out.plan.lane_of.size(); ++f)
        if (out.plan.lane_of[f] >= 0)
            out.plan.cost += (out.run.loads[f] - before.loads[f]) * served[out.plan.lane_of[f]].seconds;
    return out;
}

std::vector<int> improve(const std::vector<Lane>& lanes, const std::vector<std::vector<unsigned int>>& layer_filaments,
                         const std::vector<int>& toolhead_of, double move_seconds, int heads, const Times& times)
{
    return improve_by(toolhead_of, heads, [&](const std::vector<int>& heads_of) {
        return route(lanes, layer_filaments, heads_of, move_seconds, times).plan.cost;
    });
}

} // namespace Slic3r::AFCLayout
