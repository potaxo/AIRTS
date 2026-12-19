#include "kernel.h"
#include <algorithm>
#include <cmath>

namespace airts {
using Size = Py_ssize_t;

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
    Attr id{"entity_id"}, ticks{"no_progress_ticks"};
    Coordinates coords;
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

        coords.read(position(body.get()).get(), query);
        query[2] = (ticks.integer(body.get()) >= yield_ticks ||
                    checked(PySet_Contains(blocked, id(body.get()).get()))) ? radius[i] : 0;
        query[3] = static_cast<double>(stop);
        for (Size j = 1; j <= std::min(limit, length - 1); ++j) {
            auto waypoint = own(PyList_GetItemRef(route.get(), j));
            coords.read(waypoint.get(), xy + 2 * stop++);
        }
        query[4] = static_cast<double>(stop);
        auto goal = target(body.get());
        if (goal.get() == Py_None) goal = own(PyList_GetItemRef(route.get(), length - 1));
        coords.read(goal.get(), query + 5);
        checked(PyList_Append(eligible.get(), body.get()));
        query += 7;
    }
    return Py_BuildValue("On", eligible.get(), stop);
}

struct Progress {
    Attr target{"progress_target"}, distance{"progress_distance"}, ticks{"no_progress_ticks"};
    Attr elapsed{"route_ticks"};

    double sample(PyObject* body, PyObject* next, const double* row, double minimum,
                  PyObject* hypot) const {
        elapsed.set(body, own(PyLong_FromLongLong(elapsed.integer(body) + 1LL)).get());
        // Use the game's math.hypot for the serialized progress sample too.
        auto dx = own(PyFloat_FromDouble(row[2] - row[0]));
        auto dy = own(PyFloat_FromDouble(row[3] - row[1]));
        auto value = own(PyObject_CallFunctionObjArgs(hypot, dx.get(), dy.get(), nullptr));
        double current = PyFloat_AsDouble(value.get());
        if (PyErr_Occurred()) throw PythonError{};
        auto old = target(body);
        long long stalled = 1;
        if (!checked(PyObject_RichCompareBool(old.get(), next, Py_EQ))) {
            target.set(body, next);
            distance.set(body, value.get());
        } else {
            auto best = distance(body);
            if (best.get() == Py_None || current < PyFloat_AsDouble(best.get()) - minimum) {
                distance.set(body, value.get());
                stalled = 0;
            } else {
                stalled = ticks.integer(body) + 1LL;
            }
            if (PyErr_Occurred()) throw PythonError{};
        }
        ticks.set(body, own(PyLong_FromLongLong(stalled)).get());
        return current;
    }
};

PyObject* motion(PyObject* args) {
    PyObject *bodies, *records, *defending, *arrive, *hold, *hypot;
    double minimum, tolerance;
    long yield_ticks;
    if (!PyArg_ParseTuple(args, "O!OlddOOOO", &PyList_Type, &bodies, &records, &yield_ticks,
                          &minimum, &tolerance, &defending, &arrive, &hold, &hypot)) return nullptr;
    const Size n = PyList_Size(bodies);
    Buffer data(records, true);
    auto row = data.data<double>({n, 21});
    Attr formation{"formation_group"}, wait{"contact_wait_ticks"}, position{"position"};
    Attr path{"path"}, anchor{"hold_anchor"}, stationed{"defend_arrived"}, state{"state"};
    Attr request{"recovery_request_tick"}, released{"recovery_released"}, recovery{"recovery_path"};
    Attr goal{"move_target"}, pressure{"collision_pressure"};
    Coordinates coords;
    Progress progress;
    bool grouped = false;
    for (Size i = 0; i < n; ++i, row += 21) {
        auto entity = own(PyList_GetItemRef(bodies, i));
        auto body = entity.get();
        grouped = grouped || formation(body).get() != Py_None;
        long remaining = wait.integer(body);
        if (remaining) wait.set(body, own(PyLong_FromLongLong(remaining - 1LL)).get());
        auto point = position(body);
        coords.read(point.get(), row);
        auto route = path(body);
        Size length = PyList_Size(route.get());
        if (length < 0) throw PythonError{};
        if (length) {
            auto next = own(PyList_GetItemRef(route.get(), 0));
            coords.read(next.get(), row + 2);
            double d = progress.sample(body, next.get(), row, minimum, hypot);
            if (d <= 1e-9 || (length == 1 && d <= tolerance)) {
                own(PyObject_CallFunctionObjArgs(arrive, body, d <= 1e-9 ? Py_True : Py_False, nullptr));
                length = PyList_Size(route.get());
                if (length) coords.read(own(PyList_GetItemRef(route.get(), 0)).get(), row + 2);
            }
        }
        if (!length) std::copy_n(row, 2, row + 2);
        if (anchor(body).get() != Py_None ||
            (stationed(body).get() == Py_True && state(body).get() == defending)) {
            // Hold / defense policy remains in movement.py, in the same submission order.
            auto index = own(PyLong_FromSsize_t(i));
            auto track = own(PyObject_CallFunctionObjArgs(hold, index.get(), body, nullptr));
            if (track.get() != Py_None) {
                double sample[4] = {row[0], row[1]};
                coords.read(track.get(), sample + 2);
                progress.sample(body, track.get(), sample, minimum, hypot);
            }
            continue;
        }
        if (request(body).get() != Py_None || released(body).get() == Py_True) {
            request.set(body, Py_None);
            released.set(body, Py_False);
        }
        if (!length) checked(PyList_SetSlice(recovery(body).get(), 0, PY_SSIZE_T_MAX, nullptr));
        auto end = goal(body);
        if (end.get() == Py_None && length) end = own(PyList_GetItemRef(route.get(), length - 1));
        coords.read(end.get() == Py_None ? point.get() : end.get(), row + 4);
        row[6] = length != 0;
        row[7] = length && progress.ticks.integer(body) >= yield_ticks;
        row[8] = pressure.number(body);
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
}

PyObject* movement_order(PyObject* args) {
    PyObject *positions, *targets, *goals, *routed, *fronts, *priority;
    int parity;
    if (!PyArg_ParseTuple(args, "OOOOiOO", &positions, &targets, &goals, &routed,
                          &parity, &fronts, &priority)) return nullptr;
    Buffer pos(positions, false), target(targets, false), goal(goals, false), routes(routed, false);
    Buffer front(fronts, true), groups(priority, true);
    require(routes.view.ndim == 1, "expected route flags");
    const Size n = routes.view.shape[0];
    const auto xy = pos.data<double>({n, 2});
    const auto next = target.data<double>({n, 2});
    const auto end = goal.data<double>({n, 2});
    const auto active = routes.data<unsigned char>({n});
    auto distances = front.data<double>({n});
    auto keys = groups.data<int64_t>({n});
    Size count = 0;
    int axis;
    Py_BEGIN_ALLOW_THREADS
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
        keys[i] = (hx >= 0) | ((hy >= 0) << 1);
        // Turns are ordered by the segment being submitted, not the remote goal.
        const double dx = next[p] - xy[p], dy = next[p+1] - xy[p+1];
        distances[i] = -(xy[p] * dx + xy[p+1] * dy) / std::max(std::hypot(dx, dy), 1e-9);
    }
    axis = magnitude[1].value() > magnitude[0].value();
    const bool forward = heading[axis].value() >= 0;
    for (Size i = 0; i < n; ++i) {
        if (!active[i]) distances[i] = (forward ? -1.0 : 1.0) * xy[2 * i + axis];
        keys[i] = (active[i] ? ((keys[i] >> axis) & 1) : forward) ^ parity;
    }
    Py_END_ALLOW_THREADS
    return Py_BuildValue("in", axis, count);
}

PyObject* submit(PyObject* args) {
    PyObject *bodies, *updated, *indices, *masks, *point, *move_cell, *effects, *wait_ticks;
    long yield_ticks;
    PyObject* blocked;
    int changed, cell_changed, pressed, pressure_changed, progressed, special;
    if (!PyArg_ParseTuple(args, "O!OOOOOOOlO!(iiiiii)", &PyList_Type, &bodies, &updated, &indices,
                          &masks, &point, &move_cell, &effects, &wait_ticks, &yield_ticks,
                          &PySet_Type, &blocked, &changed, &cell_changed, &pressed,
                          &pressure_changed, &progressed, &special))
        return nullptr;
    Buffer pos(updated, false), ids(indices, false), flags(masks, false);
    require(ids.view.ndim == 1, "expected submission indices");
    const Size count = ids.view.shape[0], n = PyList_Size(bodies);
    const auto xy = pos.data<double>({n, 2});
    const auto keys = ids.data<int64_t>({count});
    const auto feedback = flags.data<int64_t>({count});
    Attr pressure{"collision_pressure"}, wait{"contact_wait_ticks"}, position{"position"};
    Attr ticks{"no_progress_ticks"}, elapsed{"route_ticks"}, id{"entity_id"};
    // Point is a frozen, two-slot value. Initialize both slots on a fresh
    // instance before publishing it. Existing positions may still be shared.
    auto allocate = own(PyObject_GetAttrString(point, "__new__"));
    Coordinates coords;
    require(yield_ticks > 0, "invalid yield interval");
    for (Size k = 0; k < count; ++k) {
        const auto i = keys[k], mask = feedback[k];
        require(i >= 0 && i < n, "invalid movement submission index");
        auto entity = own(PyList_GetItemRef(bodies, i));
        auto body = entity.get();
        if (mask & pressure_changed)
            pressure.set(body, own(PyLong_FromLong(bool(mask & pressed))).get());
        if (mask & changed) {
            auto x = own(PyFloat_FromDouble(xy[2 * i]));
            auto y = own(PyFloat_FromDouble(xy[2 * i + 1]));
            auto candidate = own(PyObject_CallOneArg(allocate.get(), point));
            coords.x.set(candidate.get(), x.get());
            coords.y.set(candidate.get(), y.get());
            if (mask & cell_changed)
                own(PyObject_CallFunctionObjArgs(move_cell, body, candidate.get(), nullptr));
            position.set(body, candidate.get());
        }
        if (mask & pressed) wait.set(body, wait_ticks);
        if ((mask & special) || (ticks.integer(body) >= yield_ticks &&
                                ((mask & pressed) || elapsed.integer(body) % yield_ticks == 0))) {
            auto value = own(PyLong_FromLongLong(mask));
            own(PyObject_CallFunctionObjArgs(effects, body, value.get(), nullptr));
        } else if (mask & progressed) {
            checked(PySet_Discard(blocked, id(body).get()));
        }
    }
    Py_RETURN_NONE;
}
}  // namespace airts
