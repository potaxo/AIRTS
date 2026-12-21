#include "kernel.h"
#include <cstddef>
#include <algorithm>
#include <vector>
#include <tuple>

namespace airts {
PyTypeObject point_type = {PyVarObject_HEAD_INIT(nullptr, 0)};

PyObject* make_point(double x, double y) {
    Point* point = PyObject_New(Point, &point_type);
    if (!point) return nullptr;
    point->x = x;
    point->y = y;
    return reinterpret_cast<PyObject*>(point);
}

namespace {
// The immutable Point type retains the callable for the life of its methods.
// Resolve it once rather than importing math for every distance comparison.
PyObject* hypot_function = nullptr;

PyObject* distance_value(double x, double y) {
    Ref dx(PyFloat_FromDouble(x)), dy(PyFloat_FromDouble(y));
    if (!dx || !dy) return nullptr;
    PyObject* args[] = {dx.get(), dy.get()};
    return PyObject_Vectorcall(hypot_function, args, 2, nullptr);
}

PyObject* create(PyTypeObject*, PyObject* args, PyObject* kwargs) {
    static const char* names[] = {"x", "y", nullptr};
    double x, y;
    if (!PyArg_ParseTupleAndKeywords(args, kwargs, "dd:Point", names, &x, &y)) return nullptr;
    return make_point(x, y);
}

PyObject* compare(PyObject* left, PyObject* right, int op) {
    if ((op != Py_EQ && op != Py_NE) || !Py_IS_TYPE(right, &point_type))
        Py_RETURN_NOTIMPLEMENTED;
    const auto& a = as_point(left);
    const auto& b = as_point(right);
    const bool equal = a.x == b.x && a.y == b.y;
    return PyBool_FromLong(op == Py_EQ ? equal : !equal);
}

Py_hash_t hash_point(PyObject* self) {
    // Keep the former frozen value's tuple hash, including signed zero.
    const auto& p = as_point(self);
    Ref pair(Py_BuildValue("(dd)", p.x, p.y));
    return pair ? PyObject_Hash(pair.get()) : -1;
}

PyObject* distance(PyObject* self, PyObject* other) {
    if (!Py_IS_TYPE(other, &point_type)) {
        PyErr_SetString(PyExc_TypeError, "distance_to expects a Point");
        return nullptr;
    }
    const auto& a = as_point(self);
    const auto& b = as_point(other);
    return distance_value(b.x - a.x, b.y - a.y);
}

PyObject* describe(PyObject* self) {
    const auto& p = as_point(self);
    Ref x(PyFloat_FromDouble(p.x)), y(PyFloat_FromDouble(p.y));
    if (!x || !y) return nullptr;
    return PyUnicode_FromFormat("Point(x=%R, y=%R)", x.get(), y.get());
}

PyObject* reduce(PyObject* self, PyObject*) {
    const auto& p = as_point(self);
    return Py_BuildValue("(O(dd))", &point_type, p.x, p.y);
}

PyMethodDef methods[] = {
    {"distance_to", distance, METH_O, "Euclidean distance to another point."},
    {"__reduce__", reduce, METH_NOARGS, nullptr},
    {nullptr, nullptr, 0, nullptr},
};
PyMemberDef fields[] = {
    {"x", Py_T_DOUBLE, offsetof(Point, x), Py_READONLY, nullptr},
    {"y", Py_T_DOUBLE, offsetof(Point, y), Py_READONLY, nullptr},
    {nullptr, 0, 0, 0, nullptr},
};
}  // namespace

int register_point(PyObject* module) {
    Ref math(PyImport_ImportModule("math"));
    if (!math) return -1;
    if (hypot_function)
        return PyModule_AddType(module, &point_type);
    point_type.tp_name = "airts._native.Point";
    point_type.tp_doc = "An immutable position in continuous map coordinates.";
    point_type.tp_basicsize = sizeof(Point);
    point_type.tp_flags = Py_TPFLAGS_DEFAULT;
    point_type.tp_new = create;
    point_type.tp_members = fields;
    point_type.tp_methods = methods;
    point_type.tp_repr = describe;
    point_type.tp_richcompare = compare;
    point_type.tp_hash = hash_point;
    if (PyType_Ready(&point_type) < 0) return -1;
    Ref hypot(PyObject_GetAttrString(math.get(), "hypot"));
    if (!hypot || PyDict_SetItemString(point_type.tp_dict, "_hypot", hypot.get()) < 0) return -1;
    hypot_function = hypot.get();
    return PyModule_AddType(module, &point_type);
}

// Read inline doubles in a single pass. Sequence and buffer stay owned under the GIL.
PyObject* point_coordinates(PyObject* args) {
    PyObject *points, *out;
    if (!PyArg_ParseTuple(args, "OO", &points, &out)) return nullptr;
    Buffer rows(out, true);
    auto items = own(PySequence_Fast(points, "expected a sequence of points"));
    const auto n = PySequence_Fast_GET_SIZE(items.get());
    auto xy = rows.data<double>({n, 2});
    for (Py_ssize_t i = 0; i < n; ++i)
        read_point(PySequence_Fast_GET_ITEM(items.get(), i), xy + 2*i);
    Py_RETURN_NONE;
}

// Retain exact math.hypot ties at the annulus boundaries. Only materialize
// accepted points, and reuse their distances when ordering the prefix.
PyObject* gathering_slots(PyObject* args) {
    PyObject *previous, *candidates, *origin;
    double inner, outer;
    if (!PyArg_ParseTuple(args, "O!OOdd", &PyTuple_Type, &previous, &candidates,
                          &origin, &inner, &outer)) return nullptr;
    const auto& center = as_point(origin);
    Buffer rows(candidates, false);
    require(rows.view.ndim == 2, "expected gathering coordinates");
    const auto n = rows.view.shape[0];
    auto xy = rows.data<double>({n, 2});
    struct Slot {
        double distance, y, x;
        PyObject* existing;
    };
    std::vector<Slot> slots;
    slots.reserve(PyTuple_GET_SIZE(previous) + n);
    auto add = [&](double x, double y, PyObject* existing) {
        auto value = own(distance_value(x - center.x, y - center.y));
        double d = PyFloat_AsDouble(value.get());
        if (PyErr_Occurred()) throw PythonError{};
        if (existing || (inner < d && d <= outer)) slots.push_back({d, y, x, existing});
    };
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(previous); ++i) {
        auto point = PyTuple_GET_ITEM(previous, i);
        auto& p = as_point(point);
        add(p.x, p.y, point);
    }
    for (Py_ssize_t i = 0; i < n; ++i) add(xy[2*i], xy[2*i+1], nullptr);
    std::sort(slots.begin(), slots.end(), [](const Slot& a, const Slot& b) {
        return std::tie(a.distance, a.y, a.x) < std::tie(b.distance, b.y, b.x);
    });
    auto result = own(PyTuple_New(slots.size()));
    Py_ssize_t index = 0;
    for (auto& slot : slots) {
        auto point = slot.existing ? Py_NewRef(slot.existing) : make_point(slot.x, slot.y);
        if (!point) throw PythonError{};
        PyTuple_SET_ITEM(result.get(), index++, point);
    }
    return result.release();
}
}  // namespace airts
