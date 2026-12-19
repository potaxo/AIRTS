#include "kernel.h"

namespace airts {
namespace {
void append(PyObject* groups, PyObject* key, PyObject* item) {
    auto list = own(PyObject_GetItem(groups, key));
    checked(PyList_Append(list.get(), item));
}

double squared(const double* a, const double* b) {
    double x = a[0] - b[0], y = a[1] - b[1];
    return x * x + y * y;
}
}  // namespace

PyObject* combat(PyObject* args) {
    PyObject *bodies, *profiles, *labels, *rows, *locks, *resolve, *stop, *attack, *cells;
    PyObject *supporters, *firing, *routes, *keys, *radii;
    long interval;
    if (!PyArg_ParseTuple(args, "O!OOOlOOOOOOOOOO", &PyList_Type, &bodies, &profiles, &labels,
                          &rows, &interval, &locks, &resolve, &stop, &attack, &cells,
                          &supporters, &firing, &routes, &keys, &radii)) return nullptr;
    const auto n = PyList_Size(bodies);
    Buffer centers(rows, true), query_ranges(radii, true);
    auto ranges = query_ranges.data<double>({n});
    bool pending = false;
    Attr orders{"order_queue"}, order_kind{"kind"};
    auto row = centers.data<double>({n, 4});
    Attr id{"entity_id"}, owner_id{"owner_id"}, kind{"kind"}, position{"position"};
    Attr selection{"selection_position"}, speed{"movement_speed"}, vision{"vision_range"};
    Attr damage{"attack_damage"}, range{"attack_range"}, support{"combat_support"};
    Attr construction{"construction_progress"}, cooldown{"attack_cooldown"};
    Attr target{"attack_target_id"}, pursue{"pursue_target"}, gather{"attack_gather_point"};
    Attr leg{"formation_leg"}, path{"path"}, elapsed{"route_ticks"}, goal{"move_target"};
    Coordinates coords;
    for (Py_ssize_t i = 0; i < n; ++i, row += 4) {
        auto entity = own(PyList_GetItemRef(bodies, i));
        auto body = entity.get();
        checked(PyList_Append(keys, id(body).get()));
        ranges[i] = -1;
        auto owner = owner_id(body);
        auto profile = own(PyObject_GetItem(profiles, kind(body).get()));
        auto point = speed(profile.get()).get() == Py_None ? selection(body) : position(body);
        coords.read(point.get(), row);
        row[2] = vision.number(profile.get());
        row[3] = PyFloat_AsDouble(own(PyObject_GetItem(labels, owner.get())).get());
        if (PyErr_Occurred()) throw PythonError{};
        if (damage.number(profile.get()) <= 0 || construction(body).get() != Py_None) continue;

        long remaining = cooldown.integer(body);
        if (remaining > 0) cooldown.set(body, own(PyLong_FromLong(--remaining)).get());
        auto target_id = target(body);
        bool pursuing = pursue(body).get() == Py_True;
        Ref lock;
        if (target_id.get() != Py_None) {
            auto by_owner = own(PyObject_GetItem(locks, owner.get()));
            PyObject* pair = nullptr;
            if (checked(PyDict_GetItemRef(by_owner.get(), target_id.get(), &pair))) {
                lock.reset(pair);
            } else {
                lock = own(PyObject_CallOneArg(resolve, body));
                if (lock.get() == Py_None) lock.reset();
            }
        }
        if (pursuing && !lock) {
            pursue.set(body, Py_False);
            pursuing = false;
        }
        if (!pursuing && support(profile.get()).get() == Py_True)
            append(supporters, owner.get(), body);

        auto attack_range = range(profile.get());
        auto awaiting = [&]() {
            if (checked(PyObject_IsTrue(path(body).get()))) return false;
            auto queue = orders(body);
            if (!checked(PyObject_IsTrue(queue.get()))) return false;
            auto first = own(PyList_GetItemRef(queue.get(), 0));
            return order_kind(first.get()).get() == attack;
        };
        if (lock) {
            require(PyTuple_Check(lock.get()) && PyTuple_Size(lock.get()) == 3, "invalid lock");
            auto enemy = PyTuple_GET_ITEM(lock.get(), 0);
            auto center = PyTuple_GET_ITEM(lock.get(), 1);
            if (gather(body).get() != Py_None) gather.set(body, center);
            double aim[2];
            coords.read(center, aim);
            double distance = PyFloat_AsDouble(attack_range.get());
            if (PyErr_Occurred()) throw PythonError{};
            double reach = distance * distance;
            const double separation = squared(row, aim);
            if (separation <= reach) {
                if (pursuing && leg(body).get() == Py_None)
                    own(PyObject_CallOneArg(stop, body));
                if (!remaining && (pursuing || !awaiting()))
                    checked(PyDict_SetItem(firing, id(body).get(), enemy));
                continue;
            }
            if (!pursuing) {
                target.set(body, Py_None);
            } else if (leg(body).get() == Py_None) {
                bool reroute = !checked(PyObject_IsTrue(path(body).get()));
                if (!reroute && elapsed.integer(body) >= interval) {
                    auto end = goal(body);
                    if (end.get() != Py_None) {
                        double destination[2];
                        coords.read(end.get(), destination);
                        reroute = squared(destination, aim) > reach;
                    }
                }
                if (reroute) {
                    // Most pursuers are nowhere near the target perimeter. Only
                    // request the exact passable cell set inside its outer bound.
                    double bound = PyFloat_AsDouble(PyTuple_GET_ITEM(lock.get(), 2));
                    if (PyErr_Occurred()) throw PythonError{};
                    bool adjacent = false;
                    if (separation <= bound) {
                        auto allowed = own(PyObject_CallOneArg(cells, enemy));
                        auto x = own(PyLong_FromDouble(row[0]));
                        auto y = own(PyLong_FromDouble(row[1]));
                        auto cell = own(PyTuple_Pack(2, x.get(), y.get()));
                        adjacent = checked(PySet_Contains(allowed.get(), cell.get()));
                    }
                    if (!adjacent) {
                        auto key = own(PyTuple_Pack(2, target_id.get(), attack_range.get()));
                        append(routes, key.get(), own(PyLong_FromSsize_t(i)).get());
                    }
                }
            }
        }
        if (pursuing ? remaining != 0 : awaiting()) continue;
        ranges[i] = PyFloat_AsDouble(attack_range.get());
        if (PyErr_Occurred()) throw PythonError{};
        pending = true;
    }
    return PyBool_FromLong(pending);
}
}  // namespace airts
