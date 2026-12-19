#include "kernel.h"
#include <algorithm>
#include <cmath>
#include <vector>

namespace airts {
namespace {
// Match the compensated sum used for Python float sequences. Recruitment
// decisions near the radius boundary depend on the center after each change.
struct Sum {
    double high = 0, low = 0;
    void add(double x) {
        const double total = high + x;
        low += std::abs(high) >= std::abs(x) ? (high - total) + x : (x - total) + high;
        high = total;
    }
    double value() const { return high + low; }
};

struct Members {
    Attr position{"position"};
    Coordinates coords;
    void add(PyObject* unit, Sum& x, Sum& y) {
        auto point = position(unit);
        x.add(coords.x.number(point.get()));
        y.add(coords.y.number(point.get()));
    }
};

struct Group {
    Ref ids;
    Sum x, y;
    Py_ssize_t size = 0;
    explicit Group(PyObject* members) : ids(own(Py_NewRef(members))) {
        require(PyList_Check(members), "expected a squad ID list");
    }
    void refresh(PyObject* entities, Members& read) {
        x = y = {};
        size = PyList_GET_SIZE(ids.get());
        for (Py_ssize_t i = 0; i < size; ++i) {
            auto unit = own(PyObject_GetItem(entities, PyList_GET_ITEM(ids.get(), i)));
            read.add(unit.get(), x, y);
        }
    }
    double cx() const { return x.value() / size; }
    double cy() const { return y.value() / size; }
    bool nearby(double px, double py, double radius) const {
        return std::hypot(px - cx(), py - cy()) <= radius;
    }
};

std::vector<Group> groups(PyObject* rows, PyObject* entities, Members& read) {
    std::vector<Group> result;
    result.reserve(PyList_GET_SIZE(rows));
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(rows); ++i) {
        auto& group = result.emplace_back(PyList_GET_ITEM(rows, i));
        group.refresh(entities, read);
        require(group.size > 0, "empty candidate squad");
    }
    return result;
}
}  // namespace

// The caller partitions by field army, mission and phase. Each bucket
// retains the original order. A partial transfer can move both centers.
PyObject* merge_squads(PyObject* args) {
    PyObject *entities, *rows;
    Py_ssize_t capacity;
    double radius;
    if (!PyArg_ParseTuple(args, "O!O!nd", &PyDict_Type, &entities, &PyList_Type, &rows,
                          &capacity, &radius)) return nullptr;
    require(capacity > 0, "invalid squad capacity");
    Members read;
    auto candidates = groups(rows, entities, read);
    for (auto it = candidates.begin(); it != candidates.end(); ++it) {
        if (!it->size) continue;
        for (auto next = it + 1; it->size < capacity && next != candidates.end(); ++next) {
            if (!next->size || !it->nearby(next->cx(), next->cy(), radius)) continue;
            const auto count = std::min(capacity - it->size, next->size);
            auto moved = own(PyList_GetSlice(next->ids.get(), 0, count));
            checked(PyList_Extend(it->ids.get(), moved.get()));
            checked(PyList_SetSlice(next->ids.get(), 0, count, nullptr));
            it->refresh(entities, read);
            next->refresh(entities, read);
        }
    }
    Py_RETURN_NONE;
}

PyObject* recruit(PyObject* args) {
    PyObject *entities, *rows, *units, *clear;
    Py_ssize_t capacity;
    double radius;
    if (!PyArg_ParseTuple(args, "O!O!O!ndO", &PyDict_Type, &entities, &PyList_Type, &rows,
                          &PyList_Type, &units, &capacity, &radius, &clear)) return nullptr;
    require(capacity > 0, "invalid squad capacity");
    Members read;
    Attr id("entity_id");
    auto candidates = groups(rows, entities, read);
    auto created = own(PyList_New(0));
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(units); ++i) {
        auto unit = own(Py_NewRef(PyList_GET_ITEM(units, i)));
        double point[2];
        read.coords.read(read.position(unit.get()).get(), point);
        auto chosen = candidates.begin();
        for (; chosen != candidates.end(); ++chosen) {
            if (chosen->size >= capacity || !chosen->nearby(point[0], point[1], radius))
                continue;
            if (clear != Py_None) {
                auto ok = own(PyObject_CallFunction(
                    clear, "Odd", unit.get(), chosen->cx(), chosen->cy()));
                if (!checked(PyObject_IsTrue(ok.get()))) continue;
            }
            break;
        }
        if (chosen == candidates.end()) {
            auto ids = own(PyList_New(0));
            checked(PyList_Append(created.get(), ids.get()));
            candidates.emplace_back(ids.get());
            chosen = candidates.end() - 1;
        }
        checked(PyList_Append(chosen->ids.get(), id(unit.get()).get()));
        chosen->x.add(point[0]);
        chosen->y.add(point[1]);
        if (++chosen->size >= capacity) candidates.erase(chosen);
    }
    return created.release();
}

namespace {
struct Firepower {
    PyObject* weights;
    double ticks;
    Attr progress{"construction_progress"}, kind{"kind"}, health{"health"};

    double operator()(PyObject* unit) const {
        if (progress(unit).get() != Py_None) return 0;
        auto factors = own(PyObject_GetItem(weights, kind(unit).get()));
        double damage, interval, range;
        if (!PyArg_ParseTuple(factors.get(), "ddd", &damage, &interval, &range)) throw PythonError{};
        return (damage * ticks / interval) * std::sqrt(std::max(0.0, health.number(unit))) * range;
    }
};
}  // namespace

PyObject* force_strength(PyObject* args) {
    PyObject *units, *weights;
    double ticks;
    if (!PyArg_ParseTuple(args, "OO!d", &units, &PyDict_Type, &weights, &ticks)) return nullptr;
    auto members = own(PySequence_Fast(units, "expected a sequence of units"));
    Firepower power{weights, ticks};
    Sum strength;
    for (Py_ssize_t i = 0; i < PySequence_Fast_GET_SIZE(members.get()); ++i)
        strength.add(power(PySequence_Fast_GET_ITEM(members.get(), i)));
    return PyFloat_FromDouble(strength.value());
}

// Only mobile units belong to a squad, so selection centers are positions.
// Resolve each ID once for organization, base rescue and the campaign view.
PyObject* squad_metrics(PyObject* args) {
    PyObject *entities, *rows, *weights;
    double ticks;
    if (!PyArg_ParseTuple(args, "O!O!O!d", &PyDict_Type, &entities, &PyList_Type, &rows,
                          &PyDict_Type, &weights, &ticks)) return nullptr;
    Members read;
    Firepower power{weights, ticks};
    auto result = own(PyList_New(0));
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(rows); ++i) {
        auto ids = PyList_GET_ITEM(rows, i);
        require(PyList_Check(ids), "expected a squad ID list");
        auto members = own(PyList_New(0));
        Sum x, y, strength;
        for (Py_ssize_t j = 0; j < PyList_GET_SIZE(ids); ++j) {
            auto unit = own(PyObject_GetItem(entities, PyList_GET_ITEM(ids, j)));
            read.add(unit.get(), x, y);
            strength.add(power(unit.get()));
            checked(PyList_Append(members.get(), unit.get()));
        }
        auto row = own(Py_BuildValue("Oddd", members.get(), x.value(), y.value(), strength.value()));
        checked(PyList_Append(result.get(), row.get()));
    }
    return result.release();
}
}  // namespace airts
