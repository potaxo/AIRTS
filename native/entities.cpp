#include "kernel.h"

namespace airts {

// AI consumes one ID-ordered population, partitioned by player and kind.
// Never retain it across commands, births or removals.
PyObject* roster(PyObject* args) {
    PyObject *entities, *owned, *kinds;
    if (!PyArg_ParseTuple(args, "O!OO", &PyDict_Type, &entities, &owned, &kinds)) return nullptr;
    auto keys = own(PyDict_Keys(entities));
    checked(PyList_Sort(keys.get()));
    Attr owner("owner_id"), kind("kind");
    for (Py_ssize_t i = 0; i < PyList_Size(keys.get()); ++i) {
        auto unit = own(PyObject_GetItem(entities, PyList_GET_ITEM(keys.get(), i)));
        auto player = owner(unit.get());
        auto army = own(PyObject_GetItem(owned, player.get()));
        auto groups = own(PyObject_GetItem(kinds, player.get()));
        auto group = own(PyObject_GetItem(groups.get(), kind(unit.get()).get()));
        checked(PyList_Append(army.get(), unit.get()));
        checked(PyList_Append(group.get(), unit.get()));
    }
    Py_RETURN_NONE;
}

PyObject* dependents(PyObject* args) {
    PyObject *entities, *removed;
    if (!PyArg_ParseTuple(args, "O!O!", &PyDict_Type, &entities, &PySet_Type, &removed))
        return nullptr;
    auto affected = own(PyList_New(0));
    Attr attack("attack_target_id"), repair("repair_target_id"), reclaim("reclaim_target_id");
    Attr last("last_attacker_id"), orders("order_queue"), target("target_entity_id");
    auto lost = [&](const Attr& field, PyObject* obj) {
        auto key = field(obj);
        return key.get() != Py_None && checked(PySet_Contains(removed, key.get()));
    };
    Py_ssize_t pos = 0;
    PyObject *id, *unit;
    while (PyDict_Next(entities, &pos, &id, &unit)) {
        bool hit = lost(attack, unit) || lost(repair, unit) || lost(reclaim, unit) || lost(last, unit);
        if (!hit) {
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
