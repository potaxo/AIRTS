#include "kernel.h"
#include <algorithm>
#include <cmath>

namespace airts {

// Both production and automation need the same live, clipped rectangle.
// Buildings may occupy multiple cells. Collapse those IDs before the narrow phase.
static Ref occupants(PyObject* grid, Py_ssize_t width, Py_ssize_t height, Py_ssize_t left,
                     Py_ssize_t top, Py_ssize_t right, Py_ssize_t bottom) {
    require(height > 0 && width > 0 && width <= PY_SSIZE_T_MAX / height, "invalid grid size");
    auto result = own(PySet_New(nullptr));
    left = std::max<Py_ssize_t>(0, left);
    right = std::min(width, right);
    bottom = std::min(height, bottom);
    for (auto y = std::max<Py_ssize_t>(0, top); y < bottom; ++y) {
        for (auto x = left; x < right; ++x) {
            auto index = own(PyLong_FromSsize_t(y * width + x));
            PyObject* bucket = nullptr;
            if (!checked(PyDict_GetItemRef(grid, index.get(), &bucket))) continue;
            Ref group(bucket);
            if (PyUnicode_Check(bucket)) {
                checked(PySet_Add(result.get(), bucket));
            } else {
                auto it = own(PyObject_GetIter(bucket));
                while (auto item = PyIter_Next(it.get())) {
                    Ref key(item);
                    checked(PySet_Add(result.get(), item));
                }
                if (PyErr_Occurred()) throw PythonError{};
            }
        }
    }
    return result;
}

PyObject* occupants_in(PyObject* args) {
    PyObject* grid;
    Py_ssize_t width, height, l, t, r, b;
    if (!PyArg_ParseTuple(args, "O!nnnnnn", &PyDict_Type, &grid, &width, &height,
                          &l, &t, &r, &b)) return nullptr;
    return occupants(grid, width, height, l, t, r, b).release();
}

// Read terrain, buildings and current occupancy on each call so a unit
// spawned earlier in this tick can close the exit.
PyObject* spawn_blockers(PyObject* args) {
    PyObject *grid, *entities, *radii, *choices, *obstacles;
    double radius, reach;
    int first_only;
    if (!PyArg_ParseTuple(args, "O!O!O!O!Oddp", &PyDict_Type, &grid, &PyDict_Type, &entities,
                          &PyDict_Type, &radii, &PyTuple_Type, &choices, &obstacles,
                          &radius, &reach, &first_only)) return nullptr;
    Buffer mask(obstacles, false);
    require(mask.view.ndim == 2, "expected terrain grid");
    const auto height = mask.view.shape[0], width = mask.view.shape[1];
    const auto walls = mask.data<unsigned char>({height, width});
    Attr kind("kind"), position("position");
    Py_ssize_t checks = 0;
    auto blocked = own(PyList_New(0));
    for (Py_ssize_t k = 0; k < PyTuple_Size(choices); ++k) {
        auto cell = PyTuple_GET_ITEM(choices, k);
        long x, y;
        if (!PyArg_ParseTuple(cell, "ll", &x, &y)) return nullptr;
        if (x < 0 || x >= width || y < 0 || y >= height || walls[y * width + x]) continue;
        bool clear = true;
        require(reach >= 0 && reach < INT32_MAX, "invalid spawn radius");
        auto nearby = occupants(grid, width, height,
            static_cast<Py_ssize_t>(std::floor(x + 0.5 - reach)),
            static_cast<Py_ssize_t>(std::floor(y + 0.5 - reach)),
            static_cast<Py_ssize_t>(std::floor(x + 0.5 + reach)) + 1,
            static_cast<Py_ssize_t>(std::floor(y + 0.5 + reach)) + 1);
        auto ids = own(PySequence_List(nearby.get()));
        checked(PyList_Sort(ids.get()));
        for (Py_ssize_t i = 0; i < PyList_Size(ids.get()); ++i) {
            auto entity = own(PyObject_GetItem(entities, PyList_GET_ITEM(ids.get(), i)));
            PyObject* value = nullptr;
            if (!checked(PyDict_GetItemRef(radii, kind(entity.get()).get(), &value))) continue;
            Ref other_radius(value);
            double point[2];
            read_point(position(entity.get()).get(), point);
            const double dx = x + 0.5 - point[0], dy = y + 0.5 - point[1];
            const double contact = radius + PyFloat_AsDouble(value);
            if (PyErr_Occurred()) throw PythonError{};
            ++checks;
            if (dx * dx + dy * dy < contact * contact - 1e-12) {
                clear = false;
                if (first_only) break;
                checked(PyList_Append(blocked.get(), entity.get()));
            }
        }
        if (clear || !first_only) return Py_BuildValue("OOn", cell, blocked.get(), checks);
    }
    return Py_BuildValue("OOn", Py_None, blocked.get(), checks);
}
}  // namespace airts
