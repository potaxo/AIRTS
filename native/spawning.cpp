#include "kernel.h"

namespace airts {

// Read terrain, buildings and current occupancy on each call so a unit
// spawned earlier in this tick can close the exit.
PyObject* spawn_blockers(PyObject* args) {
    PyObject *grid, *entities, *radii, *choices, *obstacles;
    double radius;
    int first_only;
    if (!PyArg_ParseTuple(args, "O!O!O!O!Odp", &PyDict_Type, &grid, &PyDict_Type, &entities,
                          &PyDict_Type, &radii, &PyTuple_Type, &choices, &obstacles,
                          &radius, &first_only)) return nullptr;
    Buffer mask(obstacles, false);
    require(mask.view.ndim == 2, "expected terrain grid");
    const auto height = mask.view.shape[0], width = mask.view.shape[1];
    const auto walls = mask.data<unsigned char>({height, width});
    Attr kind("kind"), position("position");
    Coordinates coords;
    Py_ssize_t checks = 0;
    auto blocked = own(PyList_New(0));
    for (Py_ssize_t k = 0; k < PyTuple_Size(choices); ++k) {
        PyObject *cell, *neighbors;
        if (!PyArg_ParseTuple(PyTuple_GET_ITEM(choices, k), "OO!", &cell, &PyTuple_Type, &neighbors))
            return nullptr;
        long x, y;
        if (!PyArg_ParseTuple(cell, "ll", &x, &y)) return nullptr;
        if (x < 0 || x >= width || y < 0 || y >= height || walls[y * width + x]) continue;
        bool clear = true;
        auto nearby = own(PySet_New(nullptr));
        for (Py_ssize_t i = 0; i < PyTuple_Size(neighbors); ++i) {
            PyObject* bucket = nullptr;
            if (!checked(PyDict_GetItemRef(grid, PyTuple_GET_ITEM(neighbors, i), &bucket))) continue;
            Ref occupants(bucket);
            auto iterator = own(PyObject_GetIter(bucket));
            while (auto item = PyIter_Next(iterator.get())) {
                Ref key(item);
                checked(PySet_Add(nearby.get(), item));
            }
            if (PyErr_Occurred()) throw PythonError{};
        }
        auto ids = own(PySequence_List(nearby.get()));
        checked(PyList_Sort(ids.get()));
        for (Py_ssize_t i = 0; i < PyList_Size(ids.get()); ++i) {
            auto entity = own(PyObject_GetItem(entities, PyList_GET_ITEM(ids.get(), i)));
            PyObject* value = nullptr;
            if (!checked(PyDict_GetItemRef(radii, kind(entity.get()).get(), &value))) continue;
            Ref other_radius(value);
            double point[2];
            coords.read(position(entity.get()).get(), point);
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
