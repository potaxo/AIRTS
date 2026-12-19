#pragma once
#define NOMINMAX
#include <Python.h>
#include <cstdint>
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

// Resolve slots once per batch on CPython 3.13. Use the descriptor's member
// API, never guessed object offsets. Properties keep normal attribute lookup.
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
                if (def->type == Py_T_OBJECT_EX && !(def->flags & Py_RELATIVE_OFFSET)) member = def;
            }
        }
        return member && Py_IS_TYPE(obj, type);
    }
    Ref operator()(PyObject* obj) const {
        if (slot(obj)) return own(PyMember_GetOne(reinterpret_cast<const char*>(obj), member));
        return own(PyObject_GetAttr(obj, name.get()));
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
        double n = PyFloat_AsDouble((*this)(obj).get());
        if (n == -1 && PyErr_Occurred()) throw PythonError{};
        return n;
    }
};

struct Coordinates {
    Attr x{"x"}, y{"y"};
    void read(PyObject* point, double* out) const {
        out[0] = x.number(point);
        out[1] = y.number(point);
    }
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

PyObject* lookahead(PyObject*);
PyObject* motion(PyObject*);
PyObject* movement_order(PyObject*);
PyObject* submit(PyObject*);
PyObject* contacts(PyObject*);
PyObject* predict(PyObject*);
PyObject* certify(PyObject*);
PyObject* spawn_blockers(PyObject*);
PyObject* combat(PyObject*);
PyObject* roster(PyObject*);
PyObject* merge_squads(PyObject*);
PyObject* recruit(PyObject*);
PyObject* force_strength(PyObject*);
PyObject* squad_metrics(PyObject*);
PyObject* dependents(PyObject*);
}  // namespace airts
