#include "kernel.h"
#include <algorithm>
#include <cmath>
#include <deque>
#include <vector>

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

PyObject* contacts(PyObject* args) {
    PyObject *positions, *radii, *speeds, *heads, *links, *directions;
    PyObject *ranges, *counts, *ids, *geometry;
    Py_ssize_t start, stop, cols, rows;
    double max_step, max_radius, step;
    if (!PyArg_ParseTuple(args, "nnOOOdddnnOOOOOOO", &start, &stop, &positions, &radii, &speeds,
                          &max_step, &max_radius, &step, &cols, &rows, &heads, &links, &directions,
                          &ranges, &counts, &ids, &geometry)) return nullptr;
    Buffer pos(positions, false), rad(radii, false), speed(speeds, false);
    Buffer grid(heads, false), next(links, false), axis(directions, false);
    Buffer range(ranges, true), count(counts, true), id(ids, true), geo(geometry, true);
    require(pos.view.ndim == 2 && id.view.ndim == 2, "expected contact matrices");
    const Index n = pos.view.shape[0], width = id.view.shape[1];
    require(0 <= start && start <= stop && stop <= n && cols > 0 && rows > 0 &&
            cols <= PY_SSIZE_T_MAX / rows && step > 0 && width > 0, "invalid contact grid");
    const auto xy = pos.data<double>({n, 2});
    const auto radii_in = rad.data<double>({n});
    const auto speeds_in = speed.data<double>({n});
    const auto first = grid.data<Index>({rows * cols});
    const auto link = next.data<Index>({n});
    const auto direction = axis.data<double>({n, 2});
    auto bounds = range.data<double>({n});
    auto sizes = count.data<Index>({n});
    auto neighbors = id.data<Index>({n, width});
    auto normals = geo.data<double>({n, width, 4});

    const Grid index{cols, rows, step, first, link, xy, direction, n};
    bool valid = true;
    Py_BEGIN_ALLOW_THREADS
    for (Index i = start; i < stop && valid; ++i) {
        const double base = radii_in[i] + max_radius, speed_i = speeds_in[i];
        // Enclose both associations used by prediction and certification.
        const double radius = std::max(base + speed_i + max_step, base + (speed_i + max_step));
        bounds[i] = radius;
        auto row = neighbors + i * width;
        const Index used = index.gather(i, radius, row, width);
        sizes[i] = used;
        valid = used != -2;
        for (Index k = 0; k < used; ++k)
            index.normal(i, row[k], normals + (i * width + k) * 4);
    }
    Py_END_ALLOW_THREADS
    require(valid, "invalid contact bucket chain");
    Py_RETURN_NONE;
}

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

static Step project(double vx, double vy, double limit, std::vector<Plane>& planes) {
    Step r{vx, vy, true};
    const double length = norm(vx, vy);
    if (length > limit) {
        r.x = vx * limit / length;
        r.y = vy * limit / length;
    }
    for (auto& p : planes) {
        if (p.x * r.x + p.y * r.y >= p.gap - 1e-10) continue;
        if (!p.clip(planes.data(), limit)) return {0, 0, false};
        const double along = std::min(p.hi, std::max(p.lo, -p.y * vx + p.x * vy));
        r.x = p.x * p.gap - p.y * along;
        r.y = p.y * p.gap + p.x * along;
    }
    return r;
}

static PyObject* item(PyObject* tuple, Index index) {
    auto obj = PyTuple_GetItem(tuple, index);
    if (!obj) throw PythonError{};
    return obj;
}

// Keep views pinned until the serial pass has finished, even on allocation failure.
struct Invalid {};
struct Batch {
    std::deque<Buffer> buffers;
    Grid grid{};
    Index n, width;
    double max_step, max_radius;
    const Index *order, *offsets, *counts, *ids, *cells;
    const double *walls, *ranges, *geometry, *speeds, *radii;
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

    explicit Batch(PyObject* args) {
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

        auto& neighbors = buffers.emplace_back(item(cache, 3), false);
        require(neighbors.view.ndim == 2, "expected contact rows");
        width = neighbors.view.shape[1];
        const Index cached = width ? n : 0;
        ids = neighbors.data<Index>({cached, width});
        ranges = array<double>(item(cache, 1), {cached});
        counts = array<Index>(item(cache, 2), {cached});
        geometry = array<double>(item(cache, 4), {cached, width, 4});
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
                visit(j, pair);
            }
            return;
        }
        const Index count = counts[i];
        if (count > width) throw Invalid{};
        const bool filter = radius < ranges[i];
        Index left = 0, right = 0, top = 0, bottom = 0;
        if (filter) {
            const double x = g.xy[2*i], y = g.xy[2*i+1];
            left = cell(x - radius, g.step, g.cols);
            right = cell(x + radius, g.step, g.cols);
            top = cell(y - radius, g.step, g.rows);
            bottom = cell(y + radius, g.step, g.rows);
        }
        for (Index k = i * width; k < i * width + count; ++k) {
            const Index j = ids[k];
            if (j == i) continue;
            if (j < 0 || j >= n) throw Invalid{};
            auto pair = geometry + 4*k;
            if (filter && (pair[0] > radius * radius || cells[2*j] < left ||
                           cells[2*j] > right || cells[2*j+1] < top || cells[2*j+1] > bottom))
                continue;
            ++candidates;
            visit(j, pair);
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

    explicit Prediction(PyObject* args) : Batch(args), glancing(n) {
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
        driven[i] = yielded[i] = pressure[i] = true;
    }

    void pair(Index i, Index j, const double* geo, bool second) {
        // Pathless endpoints own mixed edges. Only the first sweep discovers resting overlaps.
        if ((stationary[i] == stationary[j] && j <= i) || (active[i] && stationary[j]) ||
            (second && !driven[i] && !driven[j])) return;
        ++checks;
        const double nx = geo[1], ny = geo[2], length = geo[3];
        const double gap = radii[i] + radii[j] - length;
        if (gap > 1e-8) {
            if (!second) overlap(i, j, gap, length);
            pressure[i] = pressure[j] = true;
            return;  // Joint release owns the entire overlap correction.
        }
        const bool weighted = masses[i] != masses[j] && (strong[i] || strong[j]);
        if ((!driven[i] && !driven[j] && gap <= 1e-9) || gap < -speeds[i] - speeds[j] ||
            (gap < 0 && active[i] && active[j] && !weighted)) return;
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
            Step r{x, y, true};
            if (offsets[k] == offsets[k+1]) {
                const double length = norm(x, y);
                if (length > speed) r = {x * speed / length, y * speed / length, true};
            } else {
                boundaries(k);
                r = project(x, y, speed, planes);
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
        bool moving = false;
        for (Index i = 0; i < n; ++i) {
            if (active[i] || preferred[2*i] != 0 || preferred[2*i+1] != 0) {
                moving = true;
                break;
            }
        }
        for (int sweep = 0; sweep < 2; ++sweep) {
            changed = false;
            for (Index k = n; k > 0; --k) {
                const Index i = order[k-1];
                if (i < 0 || i >= n) throw Invalid{};
                double radius = radii[i] + max_radius;
                if (stationary[i] && moving) radius += speeds[i] + max_step;
                query(i, radius, [&](Index j, const double* geo) { pair(i, j, geo, sweep != 0); });
            }
            if (!changed) break;
        }
        metrics[2] += checks;
    }
};

struct Certification : Batch {
    const double* seed;
    double* result;

    explicit Certification(PyObject* args) : Batch(args) {
        seed = array<double>(item(args, 12), {n, 2});
        result = array<double>(item(args, 13), {n, 2}, true);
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
            query(i, radii[i] + max_radius + speed + max_step, [&](Index j, const double* geo) {
                ++checks;
                const double nx = geo[1], ny = geo[2];
                double gap = std::min(0.0, radii[i] + radii[j] - geo[3]);
                gap += nx * (result[2*j] - grid.xy[2*j]) + ny * (result[2*j+1] - grid.xy[2*j+1]);
                if (gap > -speed - 1e-8) planes.push_back({nx, ny, gap});
            });
            Step best = project(vx, vy, speed, planes);
            if (best.feasible && step > 1e-9 &&
                best.x * vx + best.y * vy < 0.9 * (vx * vx + vy * vy)) {
                auto score = [&](Step r) {
                    return (r.x * vx + r.y * vy) / step + norm(r.x, r.y) * 0.25;
                };
                double value = score(best);
                auto trial = [&](double x, double y) {
                    const auto r = project(x, y, speed, planes);
                    if (!r.feasible) return;
                    const double candidate = score(r);
                    if (candidate > value + 1e-9) {
                        best = r;
                        value = candidate;
                    }
                };
                trial((vx - vy) * 0.707106781, (vx + vy) * 0.707106781);
                trial((vx + vy) * 0.707106781, (vy - vx) * 0.707106781);
                trial(-vy, vx);
                trial(vy, -vx);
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

struct WithoutGIL {
    PyThreadState* state = PyEval_SaveThread();
    ~WithoutGIL() { PyEval_RestoreThread(state); }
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

PyObject* predict(PyObject* args) { return solve<Prediction>(args, 23); }
PyObject* certify(PyObject* args) { return solve<Certification>(args, 14); }
}  // namespace airts
