#include "kernel.h"
#include <algorithm>
#include <cmath>

namespace airts {
using Size = Py_ssize_t;

PyObject* mobile_rows(PyObject* args) {
    PyObject *ordered, *profiles, *radii, *speeds, *masses;
    double seconds;
    if (!PyArg_ParseTuple(args, "O!O!dOOO", &PyList_Type, &ordered, &PyDict_Type, &profiles,
                          &seconds, &radii, &speeds, &masses)) return nullptr;
    const Size n = PyList_Size(ordered);
    Buffer r(radii, true), v(speeds, true), m(masses, true);
    auto radius = r.data<double>({n});
    auto speed = v.data<double>({n});
    auto mass = m.data<double>({n});
    require(n <= INT32_MAX, "too many mobile bodies");
    auto bodies = own(PyList_New(0)), returns = own(PyList_New(0));
    Attr kind{"kind"}, goal{"formation_goal"};
    Size row = 0;
    for (Size i = 0; i < n; ++i) {
        auto body = own(PyList_GetItemRef(ordered, i));
        auto type = kind(body.get());
        PyObject* profile = nullptr;
        if (!checked(PyDict_GetItemRef(profiles, type.get(), &profile))) continue;
        Ref entry(profile);
        require(PyTuple_Check(profile) && PyTuple_GET_SIZE(profile) == 3, "invalid motion profile");
        radius[row] = PyFloat_AsDouble(PyTuple_GET_ITEM(profile, 0));
        speed[row] = PyFloat_AsDouble(PyTuple_GET_ITEM(profile, 1)) * seconds;
        mass[row] = PyFloat_AsDouble(PyTuple_GET_ITEM(profile, 2));
        if (PyErr_Occurred()) throw PythonError{};
        checked(PyList_Append(bodies.get(), body.get()));
        counters(body.get()).motion_index = static_cast<int32_t>(row);
        if (goal(body.get()).get() != Py_None) checked(PyList_Append(returns.get(), body.get()));
        ++row;
    }
    return PyTuple_Pack(2, bodies.get(), returns.get());
}

PyObject* lookahead(PyObject* args) {
    PyObject *bodies, *blocked, *patrolling, *pending, *radii, *queries, *points;
    Size limit;
    long yield_ticks;
    if (!PyArg_ParseTuple(args, "O!OlOOnOOO", &PyList_Type, &bodies, &blocked, &yield_ticks,
                          &patrolling, &pending, &limit, &radii, &queries, &points)) return nullptr;
    const Size n = PyList_Size(bodies);
    require(limit > 0 && n <= PY_SSIZE_T_MAX / limit, "invalid waypoint window");
    Buffer r(radii, false), q(queries, true), p(points, true);
    auto radius = r.data<double>({n});
    auto query = q.data<double>({n, 7});
    auto xy = p.data<double>({n * limit, 2});
    Attr path{"path"}, state{"state"}, position{"position"}, target{"move_target"};
    Attr id{"entity_id"};
    auto eligible = own(PyList_New(0));
    Size stop = 0;
    for (Size i = 0; i < n; ++i) {
        auto body = own(PyList_GetItemRef(bodies, i));
        auto route = path(body.get());
        const Size length = PyList_Size(route.get());
        if (length < 0) throw PythonError{};
        if (length < 2) continue;
        if (length == 2 && state(body.get()).get() == patrolling &&
            checked(PyObject_IsTrue(own(PyObject_CallOneArg(pending, body.get())).get()))) continue;

        read_point(position(body.get()).get(), query);
        query[2] = (counters(body.get()).no_progress_ticks >= yield_ticks ||
                    checked(PySet_Contains(blocked, id(body.get()).get()))) ? radius[i] : 0;
        query[3] = static_cast<double>(stop);
        for (Size j = 1; j <= std::min(limit, length - 1); ++j) {
            // Read immediately under the GIL, with no callback between the
            // checked list access and the inline point copy.
            auto waypoint = PyList_GetItem(route.get(), j);
            if (!waypoint) throw PythonError{};
            read_point(waypoint, xy + 2 * stop++);
        }
        query[4] = static_cast<double>(stop);
        auto goal = target(body.get());
        if (goal.get() == Py_None) goal = own(PyList_GetItemRef(route.get(), length - 1));
        read_point(goal.get(), query + 5);
        checked(PyList_Append(eligible.get(), body.get()));
        query += 7;
    }
    return Py_BuildValue("On", eligible.get(), stop);
}

struct Progress {
    Attr target{"progress_target"};

    double sample(PyObject* body, PyObject* next, const double* row, double minimum,
                  PyObject* hypot) const {
        auto& state = entity_state(body);
        state.row->route_ticks = increment(state.row->route_ticks);
        // Axis-aligned legs need no callback. Preserve math.hypot rounding on diagonals.
        const double x = row[2] - row[0], y = row[3] - row[1];
        double current;
        if (x == 0 || y == 0) {
            current = std::abs(x == 0 ? y : x);
        } else {
            auto dx = own(PyFloat_FromDouble(x)), dy = own(PyFloat_FromDouble(y));
            PyObject* args[] = {dx.get(), dy.get()};
            auto value = own(PyObject_Vectorcall(hypot, args, 2, nullptr));
            current = PyFloat_AsDouble(value.get());
            if (PyErr_Occurred()) throw PythonError{};
        }
        auto old = target(body);
        const bool same = old.get() == next || (old.get() != Py_None &&
            checked(PyObject_RichCompareBool(old.get(), next, Py_EQ)));
        long long stalled = 1;
        bool improved = true;
        if (!same) {
            target.set(body, next);
        } else {
            improved = !state.row->has_progress || current < state.row->progress_distance - minimum;
            stalled = improved ? 0 : increment(state.row->no_progress_ticks);
        }
        if (improved) {
            state.row->progress_distance = current;
            state.row->has_progress = true;
        }
        state.row->no_progress_ticks = stalled;
        return current;
    }
};

PyObject* trim_waypoints(PyObject* args) {
    PyObject *bodies, *indices;
    if (!PyArg_ParseTuple(args, "O!O", &PyList_Type, &bodies, &indices)) return nullptr;
    const Size n = PyList_GET_SIZE(bodies);
    Buffer data(indices, false);
    const auto skips = data.data<int64_t>({n});
    Attr path{"path"};
    for (Size i = 0; i < n; ++i) {
        const auto skip = skips[i];
        if (!skip) continue;
        auto body = own(PyList_GetItemRef(bodies, i));
        auto route = path(body.get());
        require(PyList_Check(route.get()) && skip > 0 && skip < PyList_GET_SIZE(route.get()),
                "invalid visible waypoint");
        checked(PyList_SetSlice(route.get(), 0, skip, nullptr));
    }
    Py_RETURN_NONE;
}

PyObject* motion(PyObject* args) {
    PyObject *bodies, *records, *defending, *arrive, *hold, *hypot;
    double minimum, tolerance;
    long yield_ticks;
    if (!PyArg_ParseTuple(args, "O!OlddOOOO", &PyList_Type, &bodies, &records, &yield_ticks,
                          &minimum, &tolerance, &defending, &arrive, &hold, &hypot)) return nullptr;
    const Size n = PyList_Size(bodies);
    Buffer data(records, true);
    auto row = data.data<double>({n, 21});
    Attr formation{"formation_group"}, position{"position"};
    Attr path{"path"}, anchor{"hold_anchor"}, stationed{"defend_arrived"}, state{"state"};
    Attr request{"recovery_request_tick"}, released{"recovery_released"}, recovery{"recovery_path"};
    Attr goal{"move_target"};
    Progress progress;
    bool grouped = false;
    for (Size i = 0; i < n; ++i, row += 21) {
        auto entity = own(PyList_GetItemRef(bodies, i));
        auto body = entity.get();
        grouped = grouped || !formation.is(body, Py_None);
        auto& numeric = entity_state(body);
        if (numeric.row->contact_wait_ticks > 0) --numeric.row->contact_wait_ticks;
        auto point = position(body);
        read_point(point.get(), row);
        auto route = path(body);
        Size length = PyList_Size(route.get());
        if (length < 0) throw PythonError{};
        if (length) {
            auto next = own(PyList_GetItemRef(route.get(), 0));
            read_point(next.get(), row + 2);
            double d = progress.sample(body, next.get(), row, minimum, hypot);
            if (d <= 1e-9 || (length == 1 && d <= tolerance)) {
                own(PyObject_CallFunctionObjArgs(arrive, body, d <= 1e-9 ? Py_True : Py_False, nullptr));
                length = PyList_Size(route.get());
                if (length) read_point(own(PyList_GetItemRef(route.get(), 0)).get(), row + 2);
            }
        }
        if (!length) std::copy_n(row, 2, row + 2);
        if (!anchor.is(body, Py_None) ||
            (stationed.is(body, Py_True) && state.is(body, defending))) {
            // Hold / defense policy remains in movement.py, in the same submission order.
            auto index = own(PyLong_FromSsize_t(i));
            auto track = own(PyObject_CallFunctionObjArgs(hold, index.get(), body, nullptr));
            if (track.get() != Py_None) {
                double sample[4] = {row[0], row[1]};
                read_point(track.get(), sample + 2);
                progress.sample(body, track.get(), sample, minimum, hypot);
            }
            continue;
        }
        if (!request.is(body, Py_None) || released.is(body, Py_True)) {
            request.set(body, Py_None);
            released.set(body, Py_False);
        }
        if (!length) {
            auto path = recovery(body);
            if (checked(PyObject_IsTrue(path.get())))
                checked(PyList_SetSlice(path.get(), 0, PY_SSIZE_T_MAX, nullptr));
        }
        auto end = goal(body);
        if (end.get() == Py_None && length) end = own(PyList_GetItemRef(route.get(), length - 1));
        if (end.get() == Py_None) std::copy_n(row, 2, row + 4);
        else read_point(end.get(), row + 4);
        row[6] = length != 0;
        row[7] = length && numeric.row->no_progress_ticks >= yield_ticks;
        row[8] = static_cast<double>(numeric.row->collision_pressure);
        row[9] = 0;
    }
    return PyBool_FromLong(grouped);
}

namespace {
// Preserve the compensated sums of routed headings in ascending ID order.
struct Sum {
    double total = 0, correction = 0;
    void add(double x) {
        const double next = total + x;
        correction += std::abs(total) >= std::abs(x) ? (total - next) + x : (x - next) + total;
        total = next;
    }
    double value() const { return total + correction; }
};

struct Rank {
    uint64_t front;
    uint32_t group, index;
};

// Transform IEEE doubles into unsigned keys. Both signs of zero must tie.
uint64_t front_key(double value) {
    uint64_t bits;
    std::memcpy(&bits, &value, sizeof(bits));
    constexpr auto sign = uint64_t{1} << 63;
    if (value == 0) return sign;
    return bits & sign ? ~bits : bits ^ sign;
}

void order_fronts(Rank* rows, Size n) {
    if (n < 256) {
        std::stable_sort(rows, rows + n, [](const Rank& a, const Rank& b) {
            return a.group == b.group ? a.front < b.front : a.group < b.group;
        });
        return;
    }
    // Six stable 11-bit passes cover the front and the primary direction bit.
    // The unused upper bits of the last digit carry the direction. Equal ranks
    // retain original entity ID order, including stationary units.
    std::unique_ptr<Rank[]> scratch(new Rank[n]);
    auto output = scratch.get();
    for (int shift = 0; shift < 64; shift += 11) {
        uint32_t offsets[2048]{};
        auto digit = [shift](const Rank& r) {
            return ((r.front >> shift) & 2047) | (shift == 55 ? r.group << 9 : 0);
        };
        for (Size i = 0; i < n; ++i) ++offsets[digit(rows[i])];
        uint32_t start = 0;
        for (auto& count : offsets) {
            auto size = count;
            count = start;
            start += size;
        }
        for (Size i = 0; i < n; ++i) output[offsets[digit(rows[i])]++] = rows[i];
        std::swap(rows, output);
    }
}
}

PyObject* movement_order(PyObject* args) {
    PyObject *positions, *targets, *goals, *routed, *order;
    int parity;
    if (!PyArg_ParseTuple(args, "OOOOiO", &positions, &targets, &goals, &routed,
                          &parity, &order)) return nullptr;
    Buffer pos(positions, false), target(targets, false), goal(goals, false), routes(routed, false);
    Buffer sorted(order, true);
    require(routes.view.ndim == 1 && (parity == 0 || parity == 1), "invalid route flags or parity");
    const Size n = routes.view.shape[0];
    require(n <= INT32_MAX, "too many movement ranks");
    const auto xy = pos.data<double>({n, 2});
    const auto next = target.data<double>({n, 2});
    const auto end = goal.data<double>({n, 2});
    const auto active = routes.data<unsigned char>({n});
    auto indices = sorted.data<int64_t>({n});
    Size count = 0;
    int axis;
    {
        WithoutGIL release;
        std::unique_ptr<Rank[]> ranks(new Rank[n]);
        Sum magnitude[2], heading[2];
        for (Size i = 0; i < n; ++i) {
            if (!active[i]) continue;
            ++count;
            const auto p = 2 * i;
            const double gx = end[p] - xy[p], gy = end[p+1] - xy[p+1];
            const double length = std::max(std::hypot(gx, gy), 1e-9);
            const double hx = gx / length, hy = gy / length;
            heading[0].add(hx);
            heading[1].add(hy);
            magnitude[0].add(std::abs(hx));
            magnitude[1].add(std::abs(hy));
            ranks[i].group = (hx >= 0) | ((hy >= 0) << 1);
            // Turns are ordered by the segment being submitted, not the remote goal.
            const double dx = next[p] - xy[p], dy = next[p+1] - xy[p+1];
            ranks[i].front = front_key(-(xy[p] * dx + xy[p+1] * dy) / std::max(std::hypot(dx, dy), 1e-9));
        }
        axis = magnitude[1].value() > magnitude[0].value();
        const bool forward = heading[axis].value() >= 0;
        for (Size i = 0; i < n; ++i) {
            auto& rank = ranks[i];
            if (!active[i]) rank.front = front_key((forward ? -1.0 : 1.0) * xy[2 * i + axis]);
            rank.group = (active[i] ? ((rank.group >> axis) & 1) : forward) ^ parity;
            rank.index = static_cast<uint32_t>(i);
        }
        order_fronts(ranks.get(), n);
        for (Size i = 0; i < n; ++i) indices[i] = ranks[i].index;
    }
    return Py_BuildValue("in", axis, count);
}

namespace {
// Keep both occupancy directions and the position in the same ordered pass.
// A row number is a hint only. The body must still occupy that exact slot.
struct Crossings {
    PyObject *grid, *live, *bodies;
    Ref cells, by_unit;
    long width, height;
    Attr id{"entity_id"};

    Crossings(PyObject* grid, PyObject* live, PyObject* bodies)
        : grid(grid), live(live), bodies(bodies),
          cells(own(PyObject_GetAttrString(grid, "_cells"))),
          by_unit(own(PyObject_GetAttrString(grid, "_entity_cells"))) {
        require(PyDict_Check(cells.get()) && PyDict_Check(by_unit.get()), "invalid occupancy grid");
        width = PyLong_AsLong(own(PyObject_GetAttrString(grid, "width")).get());
        if (PyErr_Occurred()) throw PythonError{};
        height = PyLong_AsLong(own(PyObject_GetAttrString(grid, "height")).get());
        if (PyErr_Occurred()) throw PythonError{};
    }

    bool mobile(PyObject* key) const {
        auto unit = PyDict_GetItemWithError(live, key);
        if (!unit) {
            if (PyErr_Occurred()) throw PythonError{};
            return false;
        }
        const auto i = counters(unit).motion_index;
        return i >= 0 && i < PyList_GET_SIZE(bodies) && PyList_GET_ITEM(bodies, i) == unit;
    }

    bool shareable(PyObject* group) const {
        if (PyUnicode_Check(group)) return mobile(group);
        require(PySet_Check(group), "invalid occupancy group");
        auto occupants = own(PyObject_GetIter(group));
        while (auto item = PyIter_Next(occupants.get())) {
            Ref key(item);
            if (!mobile(key.get())) return false;
        }
        if (PyErr_Occurred()) throw PythonError{};
        return true;
    }

    void move(PyObject* body, PyObject* point) const {
        auto key = id(body);
        auto before = PyDict_GetItemWithError(by_unit.get(), key.get());
        if (!before && PyErr_Occurred()) throw PythonError{};
        const auto& p = as_point(point);
        // General footprints and detailed validation errors belong to the grid.
        auto general = [&]() {
            own(PyObject_CallMethod(grid, "_move_footprint", "OOO", body, point, bodies));
        };
        if (!before || !PyLong_Check(before) ||
            !(p.x >= 0 && p.y >= 0 && p.x < width && p.y < height)) return general();
        auto index = static_cast<long long>(p.y) * width + static_cast<long long>(p.x);
        auto dest = own(PyLong_FromLongLong(index));
        if (checked(PyObject_RichCompareBool(before, dest.get(), Py_EQ))) return;
        auto next = PyDict_GetItemWithError(cells.get(), dest.get());
        if (!next && PyErr_Occurred()) throw PythonError{};
        if (next && !shareable(next)) return general();
        auto old = own(PyObject_GetItem(cells.get(), before));
        if (PyUnicode_Check(old.get())) {
            require(checked(PyObject_RichCompareBool(old.get(), key.get(), Py_EQ)),
                    "inconsistent occupancy origin");
        } else {
            require(PySet_Check(old.get()) && PySet_Size(old.get()) >= 2 &&
                    checked(PySet_Contains(old.get(), key.get())), "invalid occupancy origin");
        }
        if (!next) {
            checked(PyDict_SetItem(cells.get(), dest.get(), key.get()));
        } else if (PyUnicode_Check(next)) {
            auto group = own(PySet_New(nullptr));
            checked(PySet_Add(group.get(), next));
            checked(PySet_Add(group.get(), key.get()));
            checked(PyDict_SetItem(cells.get(), dest.get(), group.get()));
        } else {
            checked(PySet_Add(next, key.get()));
        }
        if (PyUnicode_Check(old.get())) {
            checked(PyDict_DelItem(cells.get(), before));
        } else {
            checked(PySet_Discard(old.get(), key.get()));
            if (PySet_Size(old.get()) == 1) {
                auto last = own(PySet_Pop(old.get()));
                checked(PyDict_SetItem(cells.get(), before, last.get()));
            }
        }
        checked(PyDict_SetItem(by_unit.get(), key.get(), dest.get()));
    }
};
}

PyObject* submit(PyObject* args) {
    PyObject *bodies, *updated, *indices, *masks, *grid, *live, *effects, *wait_ticks;
    long yield_ticks;
    PyObject* blocked;
    int changed, cell_changed, pressed, pressure_changed, progressed, special;
    if (!PyArg_ParseTuple(args, "O!OOOOO!OOlO!(iiiiii)", &PyList_Type, &bodies, &updated, &indices,
                          &masks, &grid, &PyDict_Type, &live, &effects, &wait_ticks, &yield_ticks,
                          &PySet_Type, &blocked, &changed, &cell_changed, &pressed,
                          &pressure_changed, &progressed, &special))
        return nullptr;
    Buffer pos(updated, false), ids(indices, false), flags(masks, false);
    require(ids.view.ndim == 1, "expected submission indices");
    const Size count = ids.view.shape[0], n = PyList_Size(bodies);
    const auto xy = pos.data<double>({n, 2});
    const auto keys = ids.data<int64_t>({count});
    const auto feedback = flags.data<int64_t>({count});
    Crossings crossings(grid, live, bodies);
    Attr position{"position"}, id{"entity_id"};
    const auto wait = PyLong_AsLongLong(wait_ticks);
    if (PyErr_Occurred()) throw PythonError{};
    require(yield_ticks > 0, "invalid yield interval");
    for (Size k = 0; k < count; ++k) {
        const auto i = keys[k], mask = feedback[k];
        require(i >= 0 && i < n, "invalid movement submission index");
        auto entity = own(PyList_GetItemRef(bodies, i));
        auto body = entity.get();
        auto& numeric = entity_state(body);
        if (mask & pressure_changed) numeric.row->collision_pressure = bool(mask & pressed);
        if (mask & changed) {
            auto candidate = own(make_point(xy[2 * i], xy[2 * i + 1]));
            if (mask & cell_changed) crossings.move(body, candidate.get());
            position.set(body, candidate.get());
        }
        if (mask & pressed) numeric.row->contact_wait_ticks = wait;
        // A continuing jam needs no Python set insertion on every tick.
        // Preserve the first diagnostic, waypoint effects and periodic replans.
        const auto stalled = numeric.row->no_progress_ticks;
        if (stalled > yield_ticks && (mask & pressed) && !(mask & special) &&
            numeric.row->route_ticks % yield_ticks != 0) {
            checked(PySet_Add(blocked, id(body).get()));
            continue;
        }
        if ((mask & special) || (stalled >= yield_ticks &&
                                ((mask & pressed) || numeric.row->route_ticks % yield_ticks == 0))) {
            auto value = own(PyLong_FromLongLong(mask));
            own(PyObject_CallFunctionObjArgs(effects, body, value.get(), nullptr));
        } else if ((mask & progressed) && PySet_GET_SIZE(blocked)) {
            checked(PySet_Discard(blocked, id(body).get()));
        }
    }
    Py_RETURN_NONE;
}
}  // namespace airts
