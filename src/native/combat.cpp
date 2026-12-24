#include "kernel.h"
#include <unordered_map>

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

// Validation, override events, FIFO tails and formation ownership stay with
// the command and casualty handlers. Batch the common path reset and retarget.
PyObject* set_attack(PyObject* args) {
    PyObject *units, *target, *center, *mobile, *state;
    if (!PyArg_ParseTuple(args, "O!OOO!O", &PyList_Type, &units, &target, &center,
                          &PyFrozenSet_Type, &mobile, &state)) return nullptr;
    Attr kind("kind"), route("path"), goal("move_target"), progress("progress_target");
    Attr lock("attack_target_id"), gather("attack_gather_point");
    Attr pursue("pursue_target"), status("state"), formation("formation_group");
    bool grouped = false;
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(units); ++i) {
        auto unit = own(PyList_GetItemRef(units, i));
        auto body = unit.get();
        auto& row = counters(body);
        const bool moving = target != Py_None && checked(PySet_Contains(mobile, kind(body).get()));
        auto path = route(body);
        checked(PyList_SetSlice(path.get(), 0, PY_SSIZE_T_MAX, nullptr));
        goal.set(body, Py_None);
        progress.set(body, Py_None);
        row.has_progress = false;
        row.no_progress_ticks = row.route_ticks = row.collision_pressure = 0;
        lock.set(body, target);
        gather.set(body, moving ? center : Py_None);
        pursue.set(body, moving ? Py_True : Py_False);
        status.set(body, state);
        grouped = grouped || !formation.is(body, Py_None);
    }
    return PyBool_FromLong(grouped);
}

PyObject* combat(PyObject* args) {
    PyObject *bodies, *profiles, *labels, *rows, *locks, *resolve, *stop, *attack, *cells;
    PyObject *supporters, *firing, *routes, *keys, *radii, *groups, *assignments;
    PyObject *support_before, *standby, *arrived;
    long interval;
    if (!PyArg_ParseTuple(args, "O!O!O!OlOOOOOOOOOOOO!OOO", &PyList_Type, &bodies,
                          &PyDict_Type, &profiles, &PyDict_Type, &labels,
                          &rows, &interval, &locks, &resolve, &stop, &attack, &cells,
                          &supporters, &firing, &routes, &keys, &radii, &groups,
                          &PyDict_Type, &assignments, &support_before, &standby, &arrived)) return nullptr;
    const auto n = PyList_Size(bodies);
    Buffer centers(rows, true), query_ranges(radii, true);
    auto ranges = query_ranges.data<double>({n});
    Buffer owners(groups, true), assistance(supporters, true);
    auto support_owner = assistance.data<int64_t>({n});
    auto group = owners.data<int64_t>({n});
    bool pending = false;
    Attr orders{"order_queue"}, order_kind{"kind"};
    auto row = centers.data<double>({n, 3});
    Attr id{"entity_id"}, owner_id{"owner_id"}, kind{"kind"}, position{"position"};
    Attr selection{"selection_position"}, speed{"movement_speed"}, vision{"vision_range"};
    Attr damage{"attack_damage"}, range{"attack_range"}, support{"combat_support"};
    Attr construction{"construction_progress"};
    Attr target{"attack_target_id"}, pursue{"pursue_target"}, gather{"attack_gather_point"};
    Attr state{"state"}, leg{"formation_leg"}, path{"path"}, goal{"move_target"};
    Attr hold{"hold_anchor"}, control{"last_player_control_tick"};
    Attr repair{"repair_target_id"}, reclaim{"reclaim_target_id"};
    // Resolve the immutable catalog once per batch. Enum keys are singletons,
    // retained by the snapshot even while callbacks submit changes to entities.
    struct Weapon {
        double sight, reach;
        bool mobile, armed, assists;
        Ref range;
    };
    auto catalog = own(PyDict_Items(profiles));
    std::unordered_map<PyObject*, Weapon> weapons;
    weapons.reserve(PyList_GET_SIZE(catalog.get()));
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(catalog.get()); ++i) {
        auto entry = PyList_GET_ITEM(catalog.get(), i);
        auto profile = PyTuple_GET_ITEM(entry, 1);
        weapons.emplace(PyTuple_GET_ITEM(entry, 0), Weapon{
            vision.number(profile), range.number(profile), speed(profile).get() != Py_None,
            damage.number(profile) > 0, support(profile).get() == Py_True, range(profile)});
    }
    for (Py_ssize_t i = 0; i < n; ++i, row += 3) {
        auto entity = own(PyList_GetItemRef(bodies, i));
        auto body = entity.get();
        auto key = id(body);
        checked(PyList_Append(keys, key.get()));
        ranges[i] = -1;
        support_owner[i] = -1;
        auto owner = owner_id(body);
        auto type = kind(body);
        const auto found = weapons.find(type.get());
        require(found != weapons.end(), "missing combat profile");
        const auto& weapon = found->second;
        auto point = weapon.mobile ? position(body) : selection(body);
        read_point(point.get(), row);
        row[2] = weapon.sight;
        auto label = PyDict_GetItemWithError(labels, owner.get());
        if (!label && PyErr_Occurred()) throw PythonError{};
        require(label != nullptr, "missing combat owner");
        group[i] = PyLong_AsLong(label);
        if (PyErr_Occurred()) throw PythonError{};
        if (!weapon.armed || !construction.is(body, Py_None)) continue;

        auto& numeric = entity_state(body);
        if (numeric.row->attack_cooldown > 0) --numeric.row->attack_cooldown;
        auto target_id = target(body);
        bool pursuing = pursue.is(body, Py_True);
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
        // Only pursuers can be rerouted before support recruitment. For all
        // others, reject protected work here while the row is still hot.
        const bool on_path = path.nonempty(body);
        // A last-position approach is independent of incidental weapon locks.
        // Test range in this existing packed pass, even when the enemy is gone.
        bool advancing = !pursuing && !gather.is(body, Py_None);
        if (advancing) {
            auto destination = gather(body);
            double aim[2];
            read_point(destination.get(), aim);
            const double reach = weapon.reach * weapon.reach;
            if (squared(row, aim) <= reach) {
                own(PyObject_CallOneArg(arrived, body));
            } else {
                bool reroute = !on_path;
                if (on_path) {
                    double end[2];
                    auto route = path(body);
                    auto length = PyList_Size(route.get());
                    if (length < 0) throw PythonError{};
                    require(length > 0, "missing approach waypoint");
                    read_point(PyList_GET_ITEM(route.get(), length - 1), end);
                    reroute = squared(end, aim) > reach;
                    if (reroute) own(PyObject_CallOneArg(stop, body));
                }
                if (reroute) {
                    auto group_key = own(PyTuple_Pack(2, destination.get(), weapon.range.get()));
                    append(routes, group_key.get(), own(PyLong_FromSsize_t(i)).get());
                }
            }
        }
        if (!pursuing && !advancing && weapon.assists && !state.is(body, standby) && leg.is(body, Py_None) && hold.is(body, Py_None) &&
            (control.is(body, Py_None) ||
             checked(PyObject_RichCompareBool(control(body).get(), support_before, Py_LE)))) {
            const bool idle = !on_path && goal.is(body, Py_None) && !orders.nonempty(body)
                && repair.is(body, Py_None) && reclaim.is(body, Py_None);
            if (idle || checked(PyDict_Contains(assignments, key.get())))
                support_owner[i] = group[i];
        }

        auto awaiting = [&]() {
            if (on_path || !orders.nonempty(body)) return false;
            auto queue = orders(body);
            auto first = own(PyList_GetItemRef(queue.get(), 0));
            return order_kind(first.get()).get() == attack;
        };
        if (lock) {
            require(PyTuple_Check(lock.get()) && PyTuple_Size(lock.get()) == 3, "invalid lock");
            auto enemy = PyTuple_GET_ITEM(lock.get(), 0);
            auto center = PyTuple_GET_ITEM(lock.get(), 1);
            if (pursuing && !gather.is(body, Py_None) && !gather.is(body, center))
                gather.set(body, center);
            double aim[2];
            read_point(center, aim);
            const double reach = weapon.reach * weapon.reach;
            const double separation = squared(row, aim);
            if (separation <= reach) {
                if (pursuing && leg.is(body, Py_None))
                    own(PyObject_CallOneArg(stop, body));
                if (!numeric.row->attack_cooldown && (pursuing || !awaiting()))
                    checked(PyDict_SetItem(firing, key.get(), enemy));
                continue;
            }
            if (!pursuing) {
                target.set(body, Py_None);
            } else if (leg.is(body, Py_None)) {
                bool reroute = !on_path;
                if (!reroute && numeric.row->route_ticks >= interval) {
                    auto end = goal(body);
                    if (end.get() != Py_None) {
                        double destination[2];
                        read_point(end.get(), destination);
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
                        auto key = own(PyTuple_Pack(2, target_id.get(), weapon.range.get()));
                        append(routes, key.get(), own(PyLong_FromSsize_t(i)).get());
                    }
                }
            }
        }
        if (pursuing ? numeric.row->attack_cooldown != 0 : awaiting()) continue;
        ranges[i] = weapon.reach;
        pending = true;
    }
    return PyBool_FromLong(pending);
}
}  // namespace airts
