#include "kernel.h"

namespace airts {
// Only the phase boundaries live here. Systems own their gameplay rules.
PyObject* advance(PyObject* args) {
    WorldState* world;
    Py_ssize_t ticks;
    PyObject *simulation, *begin, *move, *impact, *finish, *query, *hub, *limits;
    if (!PyArg_ParseTuple(args, "O!nOOOOOOOO!", &world_type, &world, &ticks,
                          &simulation, &begin, &move, &impact, &finish, &query, &hub,
                          &PyDict_Type, &limits)) return nullptr;
    require(ticks >= 0, "tick count cannot be negative");
    Attr owner("owner_id"), pursue("pursue_target"), kind("kind");
    Attr construction("construction_progress"), reclaim("reclaim_target_id");
    Attr control("last_player_control_tick"), leg("formation_leg");
    for (Py_ssize_t tick = 0; tick < ticks; ++tick) {
        auto current = own(PyObject_CallNoArgs(begin));
        if (current.get() == Py_None) break;
        auto entities = current.get();
        require(PyDict_Check(entities), "expected an entity dictionary");
        auto ordered = ordered_entities(world, entities);
        own(PyObject_CallFunctionObjArgs(move, simulation, ordered.get(), nullptr));
        own(PyObject_CallOneArg(impact, simulation));

        // Impact may remove entities but cannot spawn them. Preserve insertion
        // order for repair and pursuit, and global ID order for weapon ties.
        auto owners = own(PySet_New(nullptr)), pursuers = own(PyList_New(0));
        auto hubs = own(PyList_New(0)), damaged = own(PyList_New(0)), excluded = own(PySet_New(nullptr));
        Py_ssize_t pos = 0;
        PyObject* unit;
        while (PyDict_Next(entities, &pos, nullptr, &unit)) {
            checked(PySet_Add(owners.get(), owner(unit).get()));
            // Only formation legs and player priority need a Python routing prepass.
            // Ordinary pursuit is already resolved in the packed combat scan.
            if (pursue.is(unit, Py_True) && (!leg.is(unit, Py_None) || !control.is(unit, Py_None)))
                checked(PyList_Append(pursuers.get(), unit));
            auto type = kind(unit);
            const bool building = !construction.is(unit, Py_None);
            if (type.get() == hub && !building) checked(PyList_Append(hubs.get(), unit));
            auto maximum = PyDict_GetItemWithError(limits, type.get());
            if (!maximum) {
                if (!PyErr_Occurred()) PyErr_SetObject(PyExc_KeyError, type.get());
                return nullptr;
            }
            auto limit = PyLong_AsLongLong(maximum);
            if (limit == -1 && PyErr_Occurred()) return nullptr;
            auto& row = counters(unit);
            row.survived = true;
            if (building || row.health < limit)
                checked(PyList_Append(damaged.get(), unit));
            auto target = reclaim(unit);
            if (target.get() != Py_None) checked(PySet_Add(excluded.get(), target.get()));
        }
        if (PyList_GET_SIZE(ordered.get()) != PyDict_Size(entities)) {
            auto alive = own(PyList_New(0));
            for (Py_ssize_t i = 0; i < PyList_GET_SIZE(ordered.get()); ++i) {
                auto body = PyList_GET_ITEM(ordered.get(), i);
                if (counters(body).survived)
                    checked(PyList_Append(alive.get(), body));
            }
            ordered = std::move(alive);
        }
        own(PyObject_CallFunctionObjArgs(finish, ordered.get(), owners.get(), pursuers.get(),
            hubs.get(), damaged.get(), excluded.get(), query, nullptr));
    }
    Py_RETURN_NONE;
}

PyObject* pending_upgrades(PyObject* args) {
    PyObject *entities, *eligible;
    if (!PyArg_ParseTuple(args, "O!O!", &PyDict_Type, &entities, &PyFrozenSet_Type, &eligible))
        return nullptr;
    auto pending = own(PyList_New(0));
    Attr kind("kind"), progress("construction_progress"), upgrade("upgrade");
    Attr remaining("remaining_ticks"), queued("queued_count");
    Py_ssize_t pos = 0;
    PyObject* unit;
    while (PyDict_Next(entities, &pos, nullptr, &unit)) {
        if (!checked(PySet_Contains(eligible, kind(unit).get())) || progress(unit).get() != Py_None)
            continue;
        auto state = upgrade(unit);
        if (checked(PyObject_IsTrue(remaining(state.get()).get())) ||
            checked(PyObject_IsTrue(queued(state.get()).get())))
            checked(PyList_Append(pending.get(), unit));
    }
    return pending.release();
}

// Keep FIFO policy in unit_orders. Cross into Python only for nonempty queues.
PyObject* queued_units(PyObject* args) {
    PyObject* entities;
    if (!PyArg_ParseTuple(args, "O!", &PyDict_Type, &entities)) return nullptr;
    auto pending = own(PyList_New(0));
    Attr orders("order_queue");
    Py_ssize_t pos = 0;
    PyObject* unit;
    while (PyDict_Next(entities, &pos, nullptr, &unit)) {
        auto queue = orders(unit);
        auto count = PyList_Size(queue.get());
        if (count < 0) throw PythonError{};
        if (count) checked(PyList_Append(pending.get(), unit));
    }
    return pending.release();
}

static PyObject* bucket(PyObject* groups, PyObject* key, bool nested = false) {
    auto value = PyDict_GetItemWithError(groups, key);
    if (value) return value;
    if (PyErr_Occurred()) throw PythonError{};
    auto created = own(nested ? PyDict_New() : PyList_New(0));
    checked(PyDict_SetItem(groups, key, created.get()));
    return created.get();
}

// A single ID-ordered traversal gives both first-seen group order and sorted
// members. No retained references to casualties or stale owner/kind snapshots.
PyObject* observe(PyObject* args) {
    WorldState* world;
    PyObject* entities;
    if (!PyArg_ParseTuple(args, "O!O!", &world_type, &world, &PyDict_Type, &entities))
        return nullptr;
    auto ordered = ordered_entities(world, entities);
    auto owned = own(PyDict_New()), kinds = own(PyDict_New());
    Attr owner("owner_id"), kind("kind");
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(ordered.get()); ++i) {
        auto unit = PyList_GET_ITEM(ordered.get(), i);
        auto player = owner(unit), type = kind(unit);
        auto groups = bucket(kinds.get(), player.get(), true);
        checked(PyList_Append(bucket(owned.get(), player.get()), unit));
        checked(PyList_Append(bucket(groups, type.get()), unit));
    }
    return PyTuple_Pack(2, owned.get(), kinds.get());
}

// One observation for nearest-enemy queries, local threats and siege targets.
// Sorted input supplies the tie order to both spatial queries and AI policy.
PyObject* enemy_rows(PyObject* args) {
    PyObject *units, *mobile, *armed, *positions, *weapons;
    if (!PyArg_ParseTuple(args, "O!O!O!OO", &PyList_Type, &units, &PyFrozenSet_Type, &mobile,
                          &PyFrozenSet_Type, &armed, &positions, &weapons)) return nullptr;
    const auto n = PyList_GET_SIZE(units);
    Buffer centers(positions, true), threats(weapons, true);
    auto xy = centers.data<double>({n, 2});
    auto active = threats.data<double>({n, 2});
    auto ids = own(PyList_New(0)), buildings = own(PyList_New(0));
    Attr id("entity_id"), kind("kind"), progress("construction_progress");
    Attr position("position"), selection("selection_position");
    for (Py_ssize_t i = 0; i < n; ++i, xy += 2) {
        auto unit = own(PyList_GetItemRef(units, i));
        auto type = kind(unit.get());
        const bool moving = checked(PySet_Contains(mobile, type.get()));
        auto point = moving ? position(unit.get()) : selection(unit.get());
        read_point(point.get(), xy);
        if (!moving) checked(PyList_Append(buildings.get(), unit.get()));
        if (checked(PySet_Contains(armed, type.get())) && progress(unit.get()).get() == Py_None) {
            checked(PyList_Append(ids.get(), id(unit.get()).get()));
            *active++ = xy[0];
            *active++ = xy[1];
        }
    }
    auto keys = own(PyList_AsTuple(ids.get()));
    return PyTuple_Pack(2, keys.get(), buildings.get());
}

PyObject* dependents(PyObject* args) {
    PyObject *entities, *removed, *assignments, *moving;
    if (!PyArg_ParseTuple(args, "O!O!O!O", &PyDict_Type, &entities, &PyDict_Type, &removed,
                          &PyDict_Type, &assignments, &moving))
        return nullptr;
    auto affected = own(PyList_New(0));
    Attr attack("attack_target_id"), repair("repair_target_id"), reclaim("reclaim_target_id");
    Attr last("last_attacker_id"), orders("order_queue"), target("target_entity_id");
    Attr gather("attack_gather_point"), pursue("pursue_target"), leg("formation_leg"), state("state");
    auto lost = [&](const Attr& field, PyObject* obj) {
        auto key = field(obj);
        return key.get() != Py_None && checked(PyDict_Contains(removed, key.get()));
    };
    Py_ssize_t pos = 0;
    PyObject *id, *unit;
    while (PyDict_Next(entities, &pos, &id, &unit)) {
        // Ordinary pursuit becomes travel to an immutable point. Keep live
        // waypoints and counters. FIFO, assignments and formations need policy.
        auto lock = attack(unit);
        auto point = lock.get() == Py_None ? nullptr : PyDict_GetItemWithError(removed, lock.get());
        if (!point && PyErr_Occurred()) throw PythonError{};
        if (point && pursue.is(unit, Py_True) && !gather.is(unit, Py_None) &&
            leg.is(unit, Py_None) && !orders.nonempty(unit) && !checked(PyDict_Contains(assignments, id))) {
            gather.set(unit, point);
            attack.set(unit, Py_None);
            pursue.set(unit, Py_False);
            state.set(unit, moving);
            point = nullptr;
        }
        bool hit = point || lost(repair, unit) || lost(reclaim, unit) || lost(last, unit);
        if (!hit && orders.nonempty(unit)) {
            auto queue = orders(unit);
            const Py_ssize_t n = PyList_Size(queue.get());
            if (n < 0) throw PythonError{};
            for (Py_ssize_t i = 0; i < n && !hit; ++i)
                hit = lost(target, PyList_GET_ITEM(queue.get(), i));
        }
        if (hit) checked(PyList_Append(affected.get(), id));
    }
    return affected.release();
}
}  // namespace airts
