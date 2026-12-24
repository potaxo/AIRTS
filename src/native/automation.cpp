#include "kernel.h"
#include <algorithm>
#include <cmath>

namespace airts {
namespace {
bool within(const Point& a, const Point& b, double radius) {
    const double x = a.x - b.x, y = a.y - b.y;
    const double d2 = x*x + y*y, r2 = radius*radius;
    if (std::abs(d2-r2) > 1e-12 * std::max(1.0, r2)) return d2 < r2;
    // Retain the public Point distance rounding at inclusive boundaries.
    auto distance = own(PyObject_CallMethod((PyObject*)&a, "distance_to", "O", &b));
    const double value = PyFloat_AsDouble(distance.get());
    if (PyErr_Occurred()) throw PythonError{};
    return value <= radius;
}

// Cross the diagonal of the current lane, rather than a shared corner point.
// The incoming edge chooses the forward axis even on reversed closed lines.
bool turned(const Point& p, PyObject* points, int i, double radius) {
    const auto& a = as_point(PyTuple_GET_ITEM(points, i));
    if (!within(p, a, radius)) return false;
    const auto& b = as_point(PyTuple_GET_ITEM(points, (i+3)%4));
    const auto& c = as_point(PyTuple_GET_ITEM(points, (i+2)%4));
    const double x = (p.x-a.x) * (a.x > c.x ? 1 : -1);
    const double y = (p.y-a.y) * (a.y > c.y ? 1 : -1);
    const double forward = b.y == a.y ? x : y, side = b.y == a.y ? y : x;
    return forward >= std::max(0.5, side-0.8) && side >= -1.0;
}
}  // namespace

// Only interrupted members, builders and potential combatants need the Python
// reaction pass. It still runs before any route admission, in stable ID order.
PyObject* patrol_roster(PyObject* args) {
    PyObject *entities, *ids, *radii, *builders, *patrolling;
    int enemies;
    if (!PyArg_ParseTuple(args, "O!O!O!O!Op", &PyDict_Type, &entities, &PyList_Type, &ids,
                          &PyDict_Type, &radii, &PyFrozenSet_Type, &builders, &patrolling,
                          &enemies)) return nullptr;
    Attr kind("kind"), state("state"), pursuit("pursue_target"), repair("repair_target_id");
    auto responses = own(PyList_New(0));
    double radius = 0;
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(ids); ++i) {
        auto key = own(PyList_GetItemRef(ids, i));
        auto unit = own(PyObject_GetItem(entities, key.get()));
        auto type = kind(unit.get());
        auto value = own(PyObject_GetItem(radii, type.get()));
        radius = std::max(radius, PyFloat_AsDouble(value.get()));
        if (PyErr_Occurred()) throw PythonError{};
        if (enemies || !state.is(unit.get(), patrolling) || pursuit.is(unit.get(), Py_True) ||
            !repair.is(unit.get(), Py_None) || checked(PySet_Contains(builders, type.get())))
            checked(PyList_Append(responses.get(), key.get()));
    }
    checked(PyList_Sort(responses.get()));
    return Py_BuildValue("dO", radius, responses.get());
}

// Return only arrivals, stalls and members waiting for dispatch. Do not
// advance cursors here: a deferred request must keep the same leg.
PyObject* patrol_turns(PyObject* args) {
    PyObject *entities, *ids, *points, *indices;
    double radius;
    int stall;
    if (!PyArg_ParseTuple(args, "O!O!O!O!di", &PyDict_Type, &entities, &PyTuple_Type, &ids,
                          &PyTuple_Type, &points, &PyDict_Type, &indices, &radius, &stall))
        return nullptr;
    const bool loop = PyTuple_GET_SIZE(points) == 4;
    require(loop || PyTuple_GET_SIZE(points) == 2, "expected a shuttle or four corners");
    Attr position("position"), goal("move_target"), path("path");
    auto pending = own(PyList_New(0)), arrivals = own(PySet_New(nullptr));
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(ids); ++i) {
        auto key = PyTuple_GET_ITEM(ids, i);
        auto unit = own(PyObject_GetItem(entities, key));
        if (path.nonempty(unit.get())) {
            auto target = goal(unit.get()), point = position(unit.get());
            bool arrived = false;
            if (target.get() != Py_None) {
                auto& p = as_point(point.get());
                arrived = within(p, as_point(target.get()), 0.85);
                if (!arrived && loop) {
                    auto cursor = own(PyObject_GetItem(indices, key));
                    const long index = PyLong_AsLong(cursor.get());
                    if (PyErr_Occurred()) throw PythonError{};
                    require(index >= 0 && index < 4, "invalid patrol cursor");
                    arrived = turned(p, points, (index+3)%4, radius);
                }
            }
            if (arrived) checked(PySet_Add(arrivals.get(), key));
            else if (counters(unit.get()).no_progress_ticks < stall) continue;
        }
        checked(PyList_Append(pending.get(), key));
    }
    return PyTuple_Pack(2, pending.get(), arrivals.get());
}

// Keep *all* responding stations and recent victims, even when settled.
// Only route and state transitions require sorting by station distance.
PyObject* defense_rows(PyObject* args) {
    PyObject *entities, *assignments, *ids, *job, *stations, *defending;
    double response, tolerance;
    if (!PyArg_ParseTuple(args, "O!O!O!OO!Odd", &PyDict_Type, &entities,
                          &PyDict_Type, &assignments, &PyList_Type, &ids, &job,
                          &PyDict_Type, &stations, &defending, &response, &tolerance))
        return nullptr;
    auto ready = own(PyList_New(0)), hit = own(PyList_New(0)), pending = own(PySet_New(nullptr));
    double left = 0, top = 0, right = 0, bottom = 0;
    Attr position("position"), enemy("last_attacker_id"), pursuit("pursue_target");
    Attr path("path"), arrived("defend_arrived"), state("state");
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(ids); ++i) {
        auto key = own(PyList_GetItemRef(ids, i));
        PyObject* owner = nullptr;
        if (!checked(PyDict_GetItemRef(assignments, key.get(), &owner))) continue;
        Ref assignment(owner);
        if (!checked(PyObject_RichCompareBool(owner, job, Py_EQ))) continue;
        auto unit = own(PyObject_GetItem(entities, key.get()));
        auto point = position(unit.get()), goal = own(PyObject_GetItem(stations, key.get()));
        const auto& p = as_point(point.get());
        const auto& station = as_point(goal.get());
        if (within(p, station, response)) {
            if (!PyList_GET_SIZE(ready.get())) {
                left = right = station.x;
                top = bottom = station.y;
            } else {
                left = std::min(left, station.x);
                top = std::min(top, station.y);
                right = std::max(right, station.x);
                bottom = std::max(bottom, station.y);
            }
            checked(PyList_Append(ready.get(), key.get()));
        }
        if (!enemy.is(unit.get(), Py_None)) checked(PyList_Append(hit.get(), key.get()));
        if (pursuit.is(unit.get(), Py_True) ||
            (!path.nonempty(unit.get()) && (!arrived.is(unit.get(), Py_True) ||
             !state.is(unit.get(), defending) || !within(p, station, tolerance))))
            checked(PySet_Add(pending.get(), key.get()));
    }
    return Py_BuildValue("OOO(dddd)", ready.get(), hit.get(), pending.get(),
                         left, top, right, bottom);
}
}  // namespace airts
