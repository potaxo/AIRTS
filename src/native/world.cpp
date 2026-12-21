#include "kernel.h"
#include <new>

namespace airts {
// Pages never relocate. Entity handles keep the arena alive, but the arena
// doesn't own any Python entities, even when a removed unit is still referenced.
constexpr size_t page_size = 512;
struct Page {
    Page* previous;
    Row rows[page_size];
};
struct WorldState {
    PyObject_HEAD
    Page* pages;
    Row* free;
    size_t used;

    Row* acquire() {
        if (free) {
            auto row = free;
            free = row->next;
            return row;
        }
        if (!pages || used == page_size) {
            auto page = new Page;
            page->previous = pages;
            pages = page;
            used = 0;
        }
        return &pages->rows[used++];
    }
};

PyTypeObject world_type = {PyVarObject_HEAD_INIT(nullptr, 0)};
PyTypeObject entity_type = {PyVarObject_HEAD_INIT(nullptr, 0)};

static void destroy_world(PyObject* obj) {
    auto world = reinterpret_cast<WorldState*>(obj);
    while (world->pages) {
        auto page = world->pages;
        world->pages = page->previous;
        delete page;
    }
    Py_TYPE(obj)->tp_free(obj);
}

static PyObject* create_entity(PyTypeObject* type, PyObject*, PyObject*) {
    // Map loading, copies and direct Python construction precede world admission.
    std::unique_ptr<Row> row(new (std::nothrow) Row{});
    if (!row) return PyErr_NoMemory();
    auto obj = type->tp_alloc(type, 0);
    if (obj) reinterpret_cast<EntityState*>(obj)->row = row.release();
    return obj;
}

static void release_row(EntityState& state) {
    if (auto world = state.world) {
        state.row->next = world->free;
        world->free = state.row;
        Py_DECREF(world);
    } else {
        delete state.row;
    }
}

static void destroy_entity(PyObject* obj) {
    release_row(*reinterpret_cast<EntityState*>(obj));
    Py_TYPE(obj)->tp_free(obj);
}

static Row& admit(WorldState* world, PyObject* obj) {
    auto& state = entity_state(obj);
    if (state.world == world) return *state.row;
    Row* row = world->acquire();
    *row = *state.row;
    release_row(state);
    Py_INCREF(world);
    state.world = world;
    state.row = row;
    return *row;
}

// IDs are dictionary keys. Sort strings directly, without invoking a Python
// key function per unit. Admission occurs after all spawns for this phase.
Ref ordered_entities(WorldState* world, PyObject* entities) {
    auto result = own(PyDict_Keys(entities));
    checked(PyList_Sort(result.get()));
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(result.get()); ++i) {
        auto key = PyList_GET_ITEM(result.get(), i);
        auto unit = PyDict_GetItemWithError(entities, key);
        if (!unit) {
            if (!PyErr_Occurred()) PyErr_SetObject(PyExc_KeyError, key);
            throw PythonError{};
        }
        admit(world, unit).survived = false;
        checked(PyList_SetItem(result.get(), i, Py_NewRef(unit)));
    }
    return result;
}

template<long long Row::*field>
static PyObject* get_field(PyObject* obj, void*) {
    return PyLong_FromLongLong(reinterpret_cast<EntityState*>(obj)->row->*field);
}

template<long long Row::*field>
static int set_field(PyObject* obj, PyObject* value, void*) {
    if (!value) {
        PyErr_SetString(PyExc_TypeError, "cannot delete an entity field");
        return -1;
    }
    auto n = PyLong_AsLongLong(value);
    if (n == -1 && PyErr_Occurred()) return -1;
    reinterpret_cast<EntityState*>(obj)->row->*field = n;
    return 0;
}

static PyObject* get_progress_distance(PyObject* obj, void*) {
    const auto& row = *reinterpret_cast<EntityState*>(obj)->row;
    if (!row.has_progress) Py_RETURN_NONE;
    return PyFloat_FromDouble(row.progress_distance);
}

static int set_progress_distance(PyObject* obj, PyObject* value, void*) {
    if (!value) {
        PyErr_SetString(PyExc_TypeError, "cannot delete an entity field");
        return -1;
    }
    if (value == Py_None) {
        reinterpret_cast<EntityState*>(obj)->row->has_progress = false;
        return 0;
    }
    const double distance = PyFloat_AsDouble(value);
    if (PyErr_Occurred()) return -1;
    auto& row = *reinterpret_cast<EntityState*>(obj)->row;
    row.progress_distance = distance;
    row.has_progress = true;
    return 0;
}

static PyObject* motion_index(PyObject* obj, void*) {
    return PyLong_FromLong(reinterpret_cast<EntityState*>(obj)->row->motion_index);
}

int register_world(PyObject* module) {
    world_type.tp_name = "airts._native.WorldState";
    world_type.tp_basicsize = sizeof(WorldState);
    world_type.tp_flags = Py_TPFLAGS_DEFAULT;
    world_type.tp_new = PyType_GenericNew;
    world_type.tp_dealloc = destroy_world;
    if (PyModule_AddType(module, &world_type) < 0) return -1;
    if (!PyType_HasFeature(&entity_type, Py_TPFLAGS_READY)) {
#define FIELD(name) {#name, get_field<&Row::name>, set_field<&Row::name>, nullptr, nullptr}
        static PyGetSetDef fields[] = {
            {"_motion_index", motion_index, nullptr, nullptr, nullptr},
            {"progress_distance", get_progress_distance, set_progress_distance, nullptr, nullptr},
            FIELD(health), FIELD(attack_cooldown), FIELD(no_progress_ticks),
            FIELD(collision_pressure), FIELD(route_ticks), FIELD(contact_wait_ticks),
            {nullptr, nullptr, nullptr, nullptr, nullptr},
        };
#undef FIELD
        // dataclass(slots=True) must not shadow these descriptors.
        Ref slots(PyTuple_New(sizeof(fields) / sizeof(fields[0]) - 2));
        if (!slots) return -1;
        // Skip the derived read-only index when copying or pickling entities.
        for (Py_ssize_t i = 1; fields[i].name; ++i) {
            PyObject* name = PyUnicode_FromString(fields[i].name);
            if (!name) return -1;
            PyTuple_SET_ITEM(slots.get(), i - 1, name);
        }
        entity_type.tp_dict = Py_BuildValue("{s:O}", "__slots__", slots.get());
        if (!entity_type.tp_dict) return -1;
        entity_type.tp_name = "airts._native.EntityState";
        entity_type.tp_basicsize = sizeof(EntityState);
        entity_type.tp_flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_BASETYPE;
        entity_type.tp_new = create_entity;
        entity_type.tp_dealloc = destroy_entity;
        entity_type.tp_getset = fields;
        if (PyType_Ready(&entity_type) < 0) return -1;
    }
    return PyModule_AddType(module, &entity_type);
}
}  // namespace airts
