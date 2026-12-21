#pragma once
#define NOMINMAX
#include <Python.h>
#include <cstdint>
#include <cstring>
#include <memory>
#include <initializer_list>
#include <type_traits>

namespace airts {
struct PythonError {};

inline void require(bool ok, const char* reason) {
    if (!ok) {
        PyErr_SetString(PyExc_ValueError, reason);
        throw PythonError{};
    }
}

inline int checked(int result) {
    if (result < 0) throw PythonError{};
    return result;
}

struct Release {
    void operator()(PyObject* obj) const { Py_DECREF(obj); }
};
using Ref = std::unique_ptr<PyObject, Release>;
inline Ref own(PyObject* obj) {
    if (!obj) throw PythonError{};
    return Ref(obj);
}

// Resolve slots once per batch on CPython 3.13. Only ordinary object slots
// owned by the exact type qualify. Properties and audited reads go through Python.
struct Attr {
    Ref name;
    mutable Ref descriptor;
    mutable PyMemberDef* member = nullptr;
    mutable PyTypeObject* type = nullptr;
    explicit Attr(const char* field) : name(own(PyUnicode_InternFromString(field))) {}
    bool slot(PyObject* obj) const {
        if (!type) {
            type = Py_TYPE(obj);
            descriptor = own(PyObject_GetAttr(reinterpret_cast<PyObject*>(type), name.get()));
            if (Py_IS_TYPE(descriptor.get(), &PyMemberDescr_Type) &&
                PyDescr_TYPE(descriptor.get()) == type) {
                auto def = reinterpret_cast<PyMemberDescrObject*>(descriptor.get())->d_member;
                if (def->type == Py_T_OBJECT_EX && def->flags == 0 &&
                    def->offset >= static_cast<Py_ssize_t>(sizeof(PyObject)) &&
                    def->offset <= type->tp_basicsize - static_cast<Py_ssize_t>(sizeof(PyObject*)))
                    member = def;
            }
        }
        return member && Py_IS_TYPE(obj, type);
    }
    PyObject* borrowed_slot(PyObject* obj) const {
#ifndef Py_GIL_DISABLED
        if (slot(obj) && type->tp_getattro == PyObject_GenericGetAttr) {
            // Consume immediately under the GIL. Use the live descriptor's
            // byte offset, never a compiled copy of a Python class layout.
            PyObject* value;
            std::memcpy(&value, reinterpret_cast<const char*>(obj) + member->offset, sizeof(value));
            return value;
        }
#endif
        return nullptr;
    }
    Ref operator()(PyObject* obj) const {
        if (auto value = borrowed_slot(obj)) return Ref(Py_NewRef(value));
        return own(PyObject_GetAttr(obj, name.get()));
    }
    bool is(PyObject* obj, PyObject* expected) const {
        if (auto raw = borrowed_slot(obj)) return raw == expected;
        return (*this)(obj).get() == expected;
    }
    bool nonempty(PyObject* obj) const {
        if (auto raw = borrowed_slot(obj); raw && PyList_CheckExact(raw))
            return PyList_GET_SIZE(raw) != 0;
        return checked(PyObject_IsTrue((*this)(obj).get())) != 0;
    }
    void set(PyObject* obj, PyObject* value) const {
        if (slot(obj)) checked(PyMember_SetOne(reinterpret_cast<char*>(obj), member, value));
        else checked(PyObject_SetAttr(obj, name.get(), value));
    }
    long integer(PyObject* obj) const {
        long n = PyLong_AsLong((*this)(obj).get());
        if (n == -1 && PyErr_Occurred()) throw PythonError{};
        return n;
    }
    double number(PyObject* obj) const {
        auto raw = borrowed_slot(obj);
        if (raw && PyFloat_CheckExact(raw)) return PyFloat_AS_DOUBLE(raw);
        auto value = raw ? Ref(Py_NewRef(raw)) : own(PyObject_GetAttr(obj, name.get()));
        double n = PyFloat_AsDouble(value.get());
        if (n == -1 && PyErr_Occurred()) throw PythonError{};
        return n;
    }
};

struct Row {
    long long health, attack_cooldown, no_progress_ticks, collision_pressure, route_ticks, contact_wait_ticks;
    // The free list uses this storage only after the last entity reference dies.
    union {
        double progress_distance;
        Row* next;
    };
    int32_t motion_index;
    bool survived, has_progress;
};
struct WorldState;
struct EntityState {
    PyObject_HEAD
    WorldState* world;
    Row* row;
};
extern PyTypeObject entity_type, world_type;
int register_world(PyObject* module);
Ref ordered_entities(WorldState* world, PyObject* entities);

inline EntityState& entity_state(PyObject* obj) {
    if (!PyObject_TypeCheck(obj, &entity_type)) {
        PyErr_SetString(PyExc_TypeError, "expected a native entity");
        throw PythonError{};
    }
    return *reinterpret_cast<EntityState*>(obj);
}
inline Row& counters(PyObject* obj) { return *entity_state(obj).row; }

inline long long increment(long long value) {
    if (value == INT64_MAX) {
        PyErr_SetString(PyExc_OverflowError, "entity tick counter overflow");
        throw PythonError{};
    }
    return value + 1;
}

// Immutable leaf values contain no Python references, so CPython can release
// them at the last DECREF without putting them in a cyclic collector generation.
struct Point {
    PyObject_HEAD
    double x, y;
};
extern PyTypeObject point_type;
int register_point(PyObject* module);
PyObject* make_point(double x, double y);

inline const Point& as_point(PyObject* value) {
    if (!Py_IS_TYPE(value, &point_type)) {
        PyErr_SetString(PyExc_TypeError, "expected a Point");
        throw PythonError{};
    }
    return *reinterpret_cast<Point*>(value);
}

inline void read_point(PyObject* value, double* out) {
    auto& point = as_point(value);
    out[0] = point.x;
    out[1] = point.y;
}

struct WithoutGIL {
    PyThreadState* state = PyEval_SaveThread();
    ~WithoutGIL() { PyEval_RestoreThread(state); }
};

struct Buffer {
    Py_buffer view{};
    Buffer(PyObject* obj, bool writable) {
        checked(PyObject_GetBuffer(obj, &view, PyBUF_C_CONTIGUOUS | PyBUF_FORMAT |
                                    (writable ? PyBUF_WRITABLE : 0)));
    }
    Buffer(const Buffer&) = delete;
    ~Buffer() { PyBuffer_Release(&view); }

    template<class T>
    T* data(std::initializer_list<Py_ssize_t> shape) const {
        const char code = std::is_same_v<T, double> ? 'd' :
                          std::is_same_v<T, unsigned char> ? '?' : 'q';
        require(view.itemsize == sizeof(T) && view.format && view.format[0] == code &&
                !view.format[1] && reinterpret_cast<uintptr_t>(view.buf) % alignof(T) == 0 &&
                view.ndim == static_cast<int>(shape.size()), "unexpected native buffer layout");
        int i = 0;
        for (auto size : shape) {
            require(view.shape[i++] == size, "unexpected native buffer shape");
        }
        return static_cast<T*>(view.buf);
    }
};

PyObject* point_coordinates(PyObject*);
PyObject* entity_instances(PyObject*);
PyObject* expand_field(PyObject*);
PyObject* path_nodes(PyObject*);
PyObject* enemy_rows(PyObject*);
PyObject* mobile_rows(PyObject*);
PyObject* lookahead(PyObject*);
PyObject* trim_waypoints(PyObject*);
PyObject* motion(PyObject*);
PyObject* movement_order(PyObject*);
PyObject* submit(PyObject*);
PyObject* screen_contacts(PyObject*);
PyObject* predict(PyObject*);
PyObject* certify(PyObject*);
PyObject* patrol_roster(PyObject*);
PyObject* patrol_turns(PyObject*);
PyObject* defense_rows(PyObject*);
PyObject* occupants_in(PyObject*);
PyObject* spawn_blockers(PyObject*);
PyObject* combat(PyObject*);
PyObject* set_attack(PyObject*);
PyObject* advance(PyObject*);
PyObject* pending_upgrades(PyObject*);
PyObject* queued_units(PyObject*);
PyObject* observe(PyObject*);
PyObject* gathering_slots(PyObject*);
PyObject* squad_pool(PyObject*);
PyObject* merge_squads(PyObject*);
PyObject* recruit(PyObject*);
PyObject* force_strength(PyObject*);
PyObject* squad_metrics(PyObject*);
PyObject* dependents(PyObject*);
}  // namespace airts
