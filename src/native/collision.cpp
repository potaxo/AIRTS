#include "kernel.h"
#include <algorithm>
#include <cmath>
#include <deque>
#include <vector>
#ifdef _MSC_VER
#include <intrin.h>
#endif

namespace airts {
using Index = int64_t;

static Index cell(double x, double step, Index extent) {
    // Clamp before conversion, including bounds past either map edge.
    const double value = x / step;
    if (!(value > 0)) return 0;
    return value >= extent ? extent - 1 : static_cast<Index>(value);
}

using Flag = unsigned char;

struct Grid {
    Index cols, rows;
    double step;
    const Index *first, *link;
    const double *xy, *direction;
    Index n;

    // Overflow is a request for an unbounded query, never a truncated contact set.
    Index gather(Index i, double radius, Index* row, Index capacity) const {
        const double x = xy[i * 2], y = xy[i * 2 + 1];
        const Index left = cell(x - radius, step, cols), right = cell(x + radius, step, cols);
        const Index top = cell(y - radius, step, rows), bottom = cell(y + radius, step, rows);
        Index used = 0;
        for (Index by = top; by <= bottom; ++by) {
            for (Index bx = left; bx <= right; ++bx) {
                Index previous = n;
                for (Index j = first[by * cols + bx]; j != -1; j = link[j]) {
                    if (j < 0 || j >= previous) return -2;
                    previous = j;
                    const double dx = x - xy[j * 2], dy = y - xy[j * 2 + 1];
                    if (dx * dx + dy * dy > radius * radius) continue;
                    if (used == capacity) return -1;
                    row[used++] = j;
                }
            }
        }
        std::sort(row, row + used);
        return used;
    }

    void normal(Index i, Index j, double* out) const {
        double dx = xy[i * 2] - xy[j * 2], dy = xy[i * 2 + 1] - xy[j * 2 + 1];
        out[0] = dx * dx + dy * dy;
        if (i == j) return;
        double length;
        if (out[0] > 1e-18) {
            length = out[3] = std::sqrt(out[0]);
        } else {
            dx = direction[i * 2] - direction[j * 2];
            dy = direction[i * 2 + 1] - direction[j * 2 + 1];
            length = _hypot(dx, dy);
            out[3] = 0;
        }
        out[1] = dx / length;
        out[2] = dy / length;
    }
};

// A violated plane clips the speed circle to an interval along its tangent.
// Its endpoints depend only on earlier planes, so the four sidestep trials
// can reuse the same interval as the direct trial.
struct Plane {
    double x, y, gap;
    double lo, hi;
    bool ready;

    bool clip(const Plane* begin, double limit) {
        if (ready) return true;
        const double disc = limit * limit - gap * gap;
        if (disc < -1e-10) return false;
        hi = std::sqrt(std::max(0.0, disc));
        lo = -hi;
        const double bx = x * gap, by = y * gap;
        for (auto p = begin; p != this; ++p) {
            const double slope = p->x * -y + p->y * x;
            const double intercept = p->gap - p->x * bx - p->y * by;
            if (std::abs(slope) <= 1e-12) {
                if (intercept > 1e-9) return false;
            } else if (slope > 0) {
                lo = std::max(lo, intercept / slope);
            } else {
                hi = std::min(hi, intercept / slope);
            }
            if (lo > hi + 1e-9) return false;
        }
        ready = true;
        return true;
    }
};

// Step vectors are bounded by map dimensions and unit speeds. Their
// squared lengths fit in a double and need no rescaling.
static double norm(double x, double y) {
    return std::sqrt(x*x + y*y);
}

struct Step {
    double x, y;
    bool feasible;
};

static Step capped(double x, double y, double limit, double length) {
    if (length > limit) return {x * limit / length, y * limit / length, true};
    return {x, y, true};
}

// The four sidestep candidates share the same ordered clipping planes.
// Read each plane once and retain the original scoring order on ties.
template<size_t Count>
static void project(const Step (&intent)[Count], Step (&result)[Count],
                    double limit, std::vector<Plane>& planes) {
    for (auto& p : planes) {
        for (size_t k = 0; k < Count; ++k) {
            auto& r = result[k];
            if (!r.feasible || p.x * r.x + p.y * r.y >= p.gap - 1e-10) continue;
            if (!p.clip(planes.data(), limit)) {
                r = {0, 0, false};
                if constexpr (Count == 1) return;
                continue;
            }
            const double along = std::min(p.hi, std::max(p.lo,
                -p.y * intent[k].x + p.x * intent[k].y));
            r.x = p.x * p.gap - p.y * along;
            r.y = p.y * p.gap + p.x * along;
        }
    }
}

static Step direct(double x, double y, double limit, double length, std::vector<Plane>& planes) {
    const Step intent[] = {{x, y, true}};
    Step result[] = {capped(x, y, limit, length)};
    project(intent, result, limit, planes);
    return result[0];
}

static PyObject* item(PyObject* tuple, Index index) {
    auto obj = PyTuple_GetItem(tuple, index);
    if (!obj) throw PythonError{};
    return obj;
}

// Keep views pinned until the serial pass has finished, even on allocation failure.
struct Invalid {};
// Each cached row has at most 32 slots. Keep per-pass masks in stable
// neighbor order and the original broad-phase counts for diagnostics.
constexpr Index screen_width = 7;
struct Batch {
    std::deque<Buffer> buffers;
    Grid grid{};
    Index n, width;
    double max_step, max_radius;
    const Index *order, *offsets, *cells;
    Index *counts, *ids;
    const double *walls, *speeds, *radii;
    double *ranges, *geometry;
    const Flag* active;
    double* preferred;
    Flag *driven, *pressure, *yielded;
    Index *metrics;
    Index candidates = 0, checks = 0;
    std::vector<Index> scratch;
    std::vector<Plane> planes;

    template<class T>
    T* array(PyObject* obj, std::initializer_list<Index> shape, bool write = false) {
        return buffers.emplace_back(obj, write).data<T>(shape);
    }

    explicit Batch(PyObject* args, bool fill = false) {
        auto& pos = buffers.emplace_back(item(args, 0), false);
        require(pos.view.ndim == 2, "expected contact positions");
        grid.n = n = pos.view.shape[0];
        grid.xy = pos.data<double>({n, 2});
        radii = array<double>(item(args, 1), {n});
        order = array<Index>(item(args, 2), {n});
        auto cache = item(args, 3);
        auto spatial = item(cache, 0);
        PyObject *heads, *links, *body_cells, *axis;
        if (!PyArg_ParseTuple(spatial, "dddnnOOOO", &max_step, &max_radius, &grid.step,
                              &grid.cols, &grid.rows, &heads, &links, &body_cells, &axis))
            throw PythonError{};
        require(grid.cols > 0 && grid.rows > 0 && grid.cols <= PY_SSIZE_T_MAX / grid.rows &&
                grid.step > 0, "invalid solver grid");
        grid.first = array<Index>(heads, {grid.rows * grid.cols});
        grid.link = array<Index>(links, {n});
        cells = array<Index>(body_cells, {n, 2});
        grid.direction = array<double>(axis, {n, 2});

        auto& neighbors = buffers.emplace_back(item(cache, 3), fill);
        require(neighbors.view.ndim == 2, "expected contact rows");
        width = neighbors.view.shape[1];
        const Index cached = width ? n : 0;
        ids = neighbors.data<Index>({cached, width});
        ranges = array<double>(item(cache, 1), {cached}, fill);
        counts = array<Index>(item(cache, 2), {cached}, fill);
        geometry = array<double>(item(cache, 4), {cached, width, 4}, fill);
        auto boundary = item(args, 4);
        offsets = array<Index>(item(boundary, 0), {n + 1});
        walls = array<double>(item(boundary, 1), {offsets[n], 3});
        speeds = array<double>(item(args, 5), {n});
        active = array<Flag>(item(args, 6), {n});
        preferred = array<double>(item(args, 7), {n, 2}, true);
        driven = array<Flag>(item(args, 8), {n}, true);
        pressure = array<Flag>(item(args, 9), {n}, true);
        yielded = array<Flag>(item(args, 10), {n}, true);
        metrics = array<Index>(item(args, 11), {4}, true);
        planes.reserve(16);
    }

    double limit(Index i) const { return active[i] ? speeds[i] : speeds[i] * 0.5; }

    void boundaries(Index i) {
        planes.clear();
        const Index begin = offsets[i], end = offsets[i + 1];
        if (begin < 0 || end < begin || end > offsets[n]) throw Invalid{};
        for (Index k = begin; k < end; ++k)
            planes.push_back({walls[3*k], walls[3*k+1], walls[3*k+2]});
    }

    template<class Visit>
    void masked(Index i, Index bits, Visit visit) {
        uint32_t mask = static_cast<uint32_t>(bits);
        while (mask) {
#ifdef _MSC_VER
            unsigned long column;
            _BitScanForward(&column, mask);
#else
            const auto column = __builtin_ctz(mask);
#endif
            if (column >= width || column >= counts[i]) throw Invalid{};
            const Index slot = i * width + column, j = ids[slot];
            if (j < 0 || j >= n) throw Invalid{};
            visit(j, geometry + slot * 4, slot);
            mask &= mask - 1;
        }
    }

    struct Window {
        double squared;
        Index left, right, top, bottom;

        bool contains(double distance2, const Index* cell) const {
            return distance2 <= squared && cell[0] >= left && cell[0] <= right &&
                   cell[1] >= top && cell[1] <= bottom;
        }
    };

    Window window(Index i, double radius) const {
        const double x = grid.xy[2*i], y = grid.xy[2*i+1];
        return {radius * radius, cell(x - radius, grid.step, grid.cols),
                cell(x + radius, grid.step, grid.cols), cell(y - radius, grid.step, grid.rows),
                cell(y + radius, grid.step, grid.rows)};
    }

    template<class Visit>
    void query(Index i, double radius, Visit visit) {
        const auto& g = grid;
        if (!width || counts[i] < 0 || radius > ranges[i]) {
            if (scratch.empty()) scratch.resize(n);
            const Index count = g.gather(i, radius, scratch.data(), n);
            if (count < 0) throw Invalid{};
            for (Index k = 0; k < count; ++k) {
                const Index j = scratch[k];
                if (i == j) continue;
                ++candidates;
                double pair[4];
                g.normal(i, j, pair);
                visit(j, pair, -1);
            }
            return;
        }
        const Index count = counts[i];
        if (count > width) throw Invalid{};
        const auto bounds = window(i, radius);
        for (Index k = i * width; k < i * width + count; ++k) {
            const Index j = ids[k];
            if (j == i) continue;
            if (j < 0 || j >= n) throw Invalid{};
            auto pair = geometry + 4*k;
            if (!bounds.contains(pair[0], cells + 2*j)) continue;
            ++candidates;
            visit(j, pair, k);
        }
    }
};

struct Prediction : Batch {
    const double *masses, *headings, *distance;
    const Flag *strong, *stationary;
    Flag *relaying, *coincident, *demands;
    Index* parents;
    double *depths, *minimum;
    std::vector<Flag> glancing;
    bool changed = false;
    // Sorted row offsets for contacts whose relative velocity can change.
    // Negative entries defer a whole row (overflow, uncached or initially at rest).
    std::vector<Index> retry;
    std::vector<Flag> awakened;
    Index* screened = nullptr;

    explicit Prediction(PyObject* args, bool fill = false) : Batch(args, fill) {
        masses = array<double>(item(args, 12), {n});
        strong = array<Flag>(item(args, 13), {n});
        stationary = array<Flag>(item(args, 14), {n});
        headings = array<double>(item(args, 15), {n, 2});
        distance = array<double>(item(args, 16), {n});
        relaying = array<Flag>(item(args, 17), {n}, true);
        parents = array<Index>(item(args, 18), {n}, true);
        depths = array<double>(item(args, 19), {n}, true);
        minimum = array<double>(item(args, 20), {n}, true);
        coincident = array<Flag>(item(args, 21), {n}, true);
        demands = array<Flag>(item(args, 22), {n}, true);
        if (item(args, 23) != Py_None) {
            require(width > 0 && width <= 32, "unexpected prediction mask width");
            screened = array<Index>(item(args, 23), {n, screen_width}, true);
        }
    }

    Index root(Index i) {
        while (parents[i] != i) {
            const Index next = parents[i];
            if (next < 0 || next >= i || parents[next] < 0 || parents[next] > next) throw Invalid{};
            parents[i] = parents[next];
            i = parents[i];
        }
        return i;
    }

    void overlap(Index i, Index j, double gap, double length) {
        const Index a = root(i), b = root(j), r = std::min(a, b);
        parents[std::max(a, b)] = r;
        depths[r] = std::max({depths[a], depths[b], gap});
        minimum[r] = std::min({minimum[a], minimum[b], length > 1e-9 ? length : 1e30});
        coincident[r] = coincident[a] || coincident[b] || length <= 1e-9;
        demands[r] = demands[a] || demands[b];
    }

    // Yielding is the only transition to driven during prediction. Wake every
    // bucket that could own a contact with i, including uncached overflow.
    void wake_neighbors(Index i) {
        const auto bounds = window(i, radii[i] + max_radius + speeds[i] + max_step + 1e-4);
        for (Index y = bounds.top; y <= bounds.bottom; ++y)
            for (Index x = bounds.left; x <= bounds.right; ++x)
                awakened[y * grid.cols + x] = true;
    }

    bool asleep(Index i) const {
        if (screened[screen_width*i + 6]) return false;
        const Index x = cells[2*i], y = cells[2*i+1];
        if (x < 0 || x >= grid.cols || y < 0 || y >= grid.rows) throw Invalid{};
        return !awakened[y * grid.cols + x];
    }

    void yield_to(Index i, Index j) {
        if (!stationary[i] || yielded[i] ||
            !(active[j] || (driven[j] && (!driven[i] || distance[j] > distance[i] + radii[i]))))
            return;
        auto v = preferred + 2*i;
        v[0] = v[1] = 0;
        if (strong[j]) {
            // A centered impact uses stable ID parity to pick the yielding side.
            const double hx = headings[2*j], hy = headings[2*j+1];
            const double side = (grid.xy[2*i+1] - grid.xy[2*j+1]) * hx -
                                (grid.xy[2*i] - grid.xy[2*j]) * hy;
            double kick = speeds[i] * 0.4;
            if (side < -1e-9 || (std::abs(side) <= 1e-9 && i % 2)) kick = -kick;
            v[0] = -hy * kick;
            v[1] = hx * kick;
            if (masses[j] < masses[i] && !glancing[j]) {
                const double x = preferred[2*j], y = preferred[2*j+1];
                const double turn = kick < 0 ? 0.707106781 : -0.707106781;
                preferred[2*j] = x * 0.707106781 - y * turn;
                preferred[2*j+1] = y * 0.707106781 + x * turn;
                glancing[j] = true;
            }
        }
        if (screened && !driven[i]) wake_neighbors(i);
        driven[i] = yielded[i] = pressure[i] = true;
    }

    // Only immutable inputs enter this test. Keep live pressure, overlap unions
    // and velocity corrections in sweep order, including passive-passive edges.
    bool eligible(Index i, Index j, const double* geo, bool second) {
        if ((stationary[i] == stationary[j] && j <= i) || (active[i] && stationary[j]) ||
            (second && !driven[i] && !driven[j])) return false;
        ++checks;
        const double gap = radii[i] + radii[j] - geo[3];
        if (gap >= 0) return true;
        if (gap < -speeds[i] - speeds[j]) return false;
        return !active[i] || !active[j] || (masses[i] != masses[j] && (strong[i] || strong[j]));
    }

    double reach(Index i, bool moving) const {
        double radius = radii[i] + max_radius;
        if (stationary[i] && moving) radius += speeds[i] + max_step;
        return radius;
    }

    void screen(Index start, Index stop, bool moving, double fringe_step, const double* original) {
        for (Index i = start; i < stop; ++i) {
            const double base = radii[i] + max_radius;
            const double radius = reach(i, moving);
            // Joint opening restores speed and passive status together, so
            // a leader's displacement cap stays the same after recovery.
            const double speed = limit(i);
            const double envelope = base + speed + max_step;
            const double fringe = base + (speeds[i] + fringe_step) * 0.25;
            auto out = screened + i * screen_width;
            // Gather once with the full pre-recovery speed cap. The row is
            // private to this lane until all normals and masks are committed.
            const double cap = original[i];
            ranges[i] = std::max(base + cap + max_step, base + (cap + max_step));
            counts[i] = grid.gather(i, ranges[i], ids + i * width, width);
            if (counts[i] == -2) throw Invalid{};
            if (counts[i] < 0) {
                out[0] = out[3] = out[5] = -1;
                continue;
            }
            if (std::max({radius, envelope, fringe}) > ranges[i]) throw Invalid{};
            const auto predict = window(i, radius), certify = window(i, envelope);
            const auto release = window(i, fringe);
            bool ready = driven[i];
            Index mask = 0, certificate = 0, nearby = 0, tested = 0;
            candidates = checks = 0;
            for (Index k = 0; k < counts[i]; ++k) {
                const Index slot = i * width + k, j = ids[slot];
                auto geo = geometry + 4*slot;
                grid.normal(i, j, geo);
                if (j == i) continue;
                const auto location = cells + 2*j;
                const Index bit = Index{1} << k;
                if (predict.contains(geo[0], location)) {
                    ++candidates;
                    if (eligible(i, j, geo, false)) {
                        mask |= bit;
                        // Preserve even sub-overlap corrections in pair().
                        ready = ready || driven[j] || radii[i] + radii[j] - geo[3] > 1e-9;
                    }
                }
                if (certify.contains(geo[0], location)) {
                    ++tested;
                    // Retain all planes reachable at both speed caps, with a
                    // margin larger than the circle solver's rounding tolerance.
                    if (geo[3] <= radii[i] + radii[j] + speed + limit(j) + 1e-4)
                        certificate |= bit;
                }
                if (release.contains(geo[0], location)) nearby |= bit;
            }
            out[0] = mask;
            out[1] = candidates;
            out[2] = checks;
            out[3] = certificate;
            out[4] = tested;
            out[5] = nearby;
            out[6] = ready;
        }
    }

    void pair(Index i, Index j, const double* geo, Index slot, bool second) {
        const double length = geo[3];
        const double gap = radii[i] + radii[j] - length;
        if (gap > 1e-8) {
            if (!second) overlap(i, j, gap, length);
            pressure[i] = pressure[j] = true;
            return;  // Joint release owns the entire overlap correction.
        }
        const bool weighted = masses[i] != masses[j] && (strong[i] || strong[j]);
        // Even two currently resting bodies may start yielding later in this sweep.
        if (!second && slot >= 0) retry.push_back(slot);
        if (!driven[i] && !driven[j] && gap <= 1e-9) return;
        correct_pair(i, j, geo, weighted);
    }

    void correct_pair(Index i, Index j, const double* geo, bool weighted) {
        const double nx = geo[1], ny = geo[2], gap = radii[i] + radii[j] - geo[3];
        const double required = std::min(gap + 1e-8, (speeds[i] + speeds[j]) * 0.25);
        auto deficit = [&]() {
            return required - (nx * (preferred[2*i] - preferred[2*j]) +
                               ny * (preferred[2*i+1] - preferred[2*j+1]));
        };
        if (deficit() <= 1e-9) return;
        if (stationary[i] && stationary[j] && (yielded[i] || yielded[j]))
            relaying[i] = relaying[j] = true;
        yield_to(i, j);
        yield_to(j, i);
        const double needed = deficit();
        if (needed <= 1e-9) return;

        auto weight = [&](Index k) {
            if (active[k] || yielded[k] || !driven[k]) pressure[k] = true;
            const double w = driven[k] && !yielded[k] ? 0.15 : 1.0;
            return weighted ? w / masses[k] : w;
        };
        const double a = weight(i), b = weight(j), fraction = a / (a + b);
        double remaining = needed;
        auto correct = [&](Index k, double sign, double amount) {
            auto v = preferred + 2*k;
            const double x = v[0] + nx * amount * sign, y = v[1] + ny * amount * sign;
            const double speed = limit(k);
            const double length = norm(x, y);
            Step r;
            if (offsets[k] == offsets[k+1]) r = capped(x, y, speed, length);
            else {
                boundaries(k);
                r = direct(x, y, speed, length, planes);
            }
            if (!r.feasible) return;
            remaining -= sign * (nx * (r.x - v[0]) + ny * (r.y - v[1]));
            v[0] = r.x;
            v[1] = r.y;
            changed = true;
        };
        correct(i, 1, needed * fraction);
        correct(j, -1, weighted ? remaining : needed * (1 - fraction));
        if (weighted && remaining > 1e-9) {
            // Transfer only the correction the wall or speed circle prevented.
            ++checks;
            correct(i, 1, remaining);
            if (remaining > 1e-9) correct(j, -1, remaining);
        }
    }

    void run() {
        glancing.resize(n);
        if (screened) awakened.resize(grid.cols * grid.rows);
        bool moving = false;
        for (Index i = 0; i < n; ++i) {
            // Initialize every live row, including previously inactive capacity.
            yielded[i] = relaying[i] = coincident[i] = false;
            parents[i] = i;
            depths[i] = 0;
            minimum[i] = 1e30;
            moving = moving || active[i] || preferred[2*i] != 0 || preferred[2*i+1] != 0;
        }
        auto scan = [&](Index i, bool second) {
            const auto radius = reach(i, moving);
            if (!second && (!width || counts[i] < 0 || radius > ranges[i]))
                retry.push_back(-1 - i);
            query(i, radius, [&](Index j, const double* geo, Index slot) {
                if (eligible(i, j, geo, second)) pair(i, j, geo, slot, second);
            });
        };
        retry.reserve(n);
        for (Index k = n; k > 0; --k) {
            const Index i = order[k-1];
            if (i < 0 || i >= n) throw Invalid{};
            if (!screened || screened[screen_width*i] < 0) {
                scan(i, false);
                continue;
            }
            const auto row = screened + screen_width*i;
            if (row[1] < 0 || row[1] > width || row[2] < 0 || row[2] > row[1]) throw Invalid{};
            candidates += row[1];
            checks += row[2];
            if (!row[0]) continue;
            if (asleep(i)) {
                retry.push_back(-1 - i);
                continue;
            }
            masked(i, row[0], [&](Index j, const double* geo, Index slot) {
                pair(i, j, geo, slot, false);
            });
        }
        if (changed) {
            // Replay in the original sweep order. Ownership, overlap membership
            // and reach are invariant. Velocity, yielding and pressure are live.
            auto replay = [&](Index i, Index j, const double* geo) {
                ++candidates;
                if (!driven[i] && !driven[j]) return;
                ++checks;
                correct_pair(i, j, geo, masses[i] != masses[j] && (strong[i] || strong[j]));
            };
            for (const Index slot : retry) {
                if (slot >= 0) {
                    replay(slot / width, ids[slot], geometry + 4*slot);
                    continue;
                }
                const Index i = -1 - slot;
                if (!screened || screened[screen_width*i] < 0) {
                    scan(i, true);
                } else if (!asleep(i)) {
                    // A deferred row had no overlaps. Its original mask is
                    // exactly the set the first sweep would have queued.
                    masked(i, screened[screen_width*i], [&](Index j, const double* geo, Index) {
                        replay(i, j, geo);
                    });
                }
            }
        }
        metrics[2] += checks;
    }
};

struct Certification : Batch {
    const Index* screened = nullptr;
    const double* seed;
    double* result;

    explicit Certification(PyObject* args) : Batch(args) {
        seed = array<double>(item(args, 12), {n, 2});
        result = array<double>(item(args, 13), {n, 2}, true);
        if (item(args, 14) != Py_None)
            screened = array<Index>(item(args, 14), {n, screen_width});
    }

    void run() {
        for (Index k = 0; k < n; ++k) {
            const Index i = order[k];
            if (i < 0 || i >= n) throw Invalid{};
            double vx = preferred[2*i], vy = preferred[2*i+1];
            const double sx = seed[2*i], sy = seed[2*i+1];
            const double release = (sx == 0 && sy == 0) ? 0 : norm(sx, sy);
            double step = norm(vx, vy);
            if (step <= 1e-12 && release <= 1e-12) {
                if (active[i]) pressure[i] = true;
                continue;
            }
            const double speed = limit(i);
            boundaries(i);
            if (release > 1e-12) {
                // Preserve the certified joint release even when travel intent changes.
                planes.push_back({sx / release, sy / release, release});
                vx = active[i] ? vx + sx : sx;
                vy = active[i] ? vy + sy : sy;
                step = norm(vx, vy);
            }
            // Read the latest certified displacement of each neighbor. A common
            // original normal bounds the entire relative trajectory, including t=0.
            auto constrain = [&](Index j, const double* geo, Index) {
                const double nx = geo[1], ny = geo[2];
                double gap = std::min(0.0, radii[i] + radii[j] - geo[3]);
                gap += nx * (result[2*j] - grid.xy[2*j]) + ny * (result[2*j+1] - grid.xy[2*j+1]);
                if (gap > -speed - 1e-8) planes.push_back({nx, ny, gap});
            };
            if (screened && screened[i * screen_width + 3] >= 0) {
                const auto row = screened + i * screen_width;
                if (row[4] < 0 || row[4] > width) throw Invalid{};
                candidates += row[4];
                checks += row[4];
                masked(i, row[3], constrain);
            } else {
                const auto before = candidates;
                query(i, radii[i] + max_radius + speed + max_step, constrain);
                checks += candidates - before;
            }
            Step best = direct(vx, vy, speed, step, planes);
            if (best.feasible && step > 1e-9 &&
                best.x * vx + best.y * vy < 0.9 * (vx * vx + vy * vy)) {
                auto score = [&](Step r) {
                    return (r.x * vx + r.y * vy) / step + norm(r.x, r.y) * 0.25;
                };
                double value = score(best);
                const double a = (vx - vy) * 0.707106781, b = (vx + vy) * 0.707106781;
                const Step intent[] = {{a, b, true}, {b, -a, true},
                                       {-vy, vx, true}, {vy, -vx, true}};
                const double diagonal = norm(a, b);
                Step trials[] = {capped(a, b, speed, diagonal), capped(b, -a, speed, diagonal),
                                 capped(-vy, vx, speed, step), capped(vy, -vx, speed, step)};
                project(intent, trials, speed, planes);
                for (const auto& r : trials) {
                    if (!r.feasible) continue;
                    const double candidate = score(r);
                    if (candidate > value + 1e-9) {
                        best = r;
                        value = candidate;
                    }
                }
            }
            if (best.feasible) {
                result[2*i] = grid.xy[2*i] + best.x;
                result[2*i+1] = grid.xy[2*i+1] + best.y;
            }
            if ((active[i] || yielded[i] || !driven[i]) &&
                (!best.feasible || norm(best.x, best.y) < 1e-8)) pressure[i] = true;
        }
    }
};

template<class Pass>
static PyObject* solve(PyObject* args, Index expected) {
    require(PyTuple_Size(args) == expected, "unexpected contact arguments");
    Pass pass(args);
    try {
        WithoutGIL release;
        pass.run();
        pass.metrics[0] += pass.candidates;
    } catch (Invalid&) {
        require(false, "invalid contact row, component or movement order");
    }
    return PyLong_FromLongLong(pass.checks);
}

PyObject* screen_contacts(PyObject* args) {
    PyObject *inputs, *original;
    Py_ssize_t start, stop;
    int moving;
    double fringe_step;
    if (!PyArg_ParseTuple(args, "O!nnpdO", &PyTuple_Type, &inputs, &start, &stop,
                          &moving, &fringe_step, &original))
        return nullptr;
    require(PyTuple_Size(inputs) == 24, "unexpected prediction arguments");
    Prediction pass(inputs, true);
    const auto caps = pass.array<double>(original, {pass.n});
    require(pass.screened && start >= 0 && start <= stop && stop <= pass.n, "invalid screen rows");
    try {
        WithoutGIL release;
        pass.screen(start, stop, moving, fringe_step, caps);
    } catch (Invalid&) {
        require(false, "invalid contact row");
    }
    Py_RETURN_NONE;
}

PyObject* predict(PyObject* args) { return solve<Prediction>(args, 24); }
PyObject* certify(PyObject* args) { return solve<Certification>(args, 15); }
}  // namespace airts
