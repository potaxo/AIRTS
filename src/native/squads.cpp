#include "kernel.h"
#include <algorithm>
#include <cmath>
#include <vector>
#include <unordered_map>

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
    void add(PyObject* unit, Sum& x, Sum& y) {
        auto point = position(unit);
        auto& center = as_point(point.get());
        x.add(center.x);
        y.add(center.y);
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

// Reserve and field squads consume IDs in order. Rebuild only changed lists.
PyObject* squad_pool(PyObject* args) {
    PyObject *groups, *assignments, *squads;
    if (!PyArg_ParseTuple(args, "O!O!O!", &PyList_Type, &groups, &PyDict_Type, &assignments,
                          &PyList_Type, &squads)) return nullptr;
    auto army = own(PyDict_New());
    Attr id("entity_id"), ids("entity_ids");
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(groups); ++i) {
        auto members = PyList_GET_ITEM(groups, i);
        require(PyList_Check(members), "expected an army group");
        for (Py_ssize_t j = 0; j < PyList_GET_SIZE(members); ++j) {
            auto unit = PyList_GET_ITEM(members, j);
            auto key = id(unit);
            if (!checked(PyDict_Contains(assignments, key.get())))
                checked(PyDict_SetItem(army.get(), key.get(), unit));
        }
    }
    auto count = PyDict_Size(army.get());
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(squads); ++i) {
        auto squad = PyList_GET_ITEM(squads, i);
        auto members = ids(squad);
        require(PyList_Check(members.get()), "expected a squad ID list");
        Ref retained;
        for (Py_ssize_t j = 0; j < PyList_GET_SIZE(members.get()); ++j) {
            auto key = PyList_GET_ITEM(members.get(), j);
            if (!checked(PyDict_Pop(army.get(), key, nullptr))) {
                if (!retained) retained = own(PyList_GetSlice(members.get(), 0, j));
            } else if (retained) checked(PyList_Append(retained.get(), key));
        }
        if (retained) ids.set(squad, retained.get());
    }
    auto available = own(PyDict_Values(army.get()));
    return Py_BuildValue("nO", count, available.get());
}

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
        read_point(read.position(unit.get()).get(), point);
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
// Cache immutable profile values for this decision, never health or membership.
struct CombatProfile {
    double damage, interval, range, intercept_cost, flank, support_radius;
};
struct Firepower {
    std::unordered_map<PyObject*, CombatProfile> profiles;
    double ticks;
    Attr progress{"construction_progress"}, kind{"kind"};

    Firepower(PyObject* weights, double ticks) : ticks(ticks) {
        Py_ssize_t pos = 0;
        PyObject *type, *values;
        while (PyDict_Next(weights, &pos, &type, &values)) {
            CombatProfile p;
            if (!PyArg_ParseTuple(values, "dddddd", &p.damage, &p.interval, &p.range,
                                  &p.intercept_cost, &p.flank, &p.support_radius)) throw PythonError{};
            require(p.interval > 0, "invalid attack interval");
            profiles.emplace(type, p);
        }
    }
    const CombatProfile& profile(PyObject* unit) const {
        auto it = profiles.find(kind(unit).get());
        require(it != profiles.end(), "missing squad profile");
        return it->second;
    }
    double strength(PyObject* unit, const CombatProfile& p) const {
        if (!progress.is(unit, Py_None)) return 0;
        return (p.damage * ticks / p.interval) * std::sqrt(std::max(0.0, double(counters(unit).health))) * p.range;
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
    for (Py_ssize_t i = 0; i < PySequence_Fast_GET_SIZE(members.get()); ++i) {
        auto unit = PySequence_Fast_GET_ITEM(members.get(), i);
        strength.add(power.strength(unit, power.profile(unit)));
    }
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
        double intercept = 0, flank = 0, support = 0;
        for (Py_ssize_t j = 0; j < PyList_GET_SIZE(ids); ++j) {
            auto unit = own(PyObject_GetItem(entities, PyList_GET_ITEM(ids, j)));
            read.add(unit.get(), x, y);
            const auto& p = power.profile(unit.get());
            strength.add(power.strength(unit.get(), p));
            intercept += p.intercept_cost;
            flank += p.flank;
            support += p.support_radius;
            checked(PyList_Append(members.get(), unit.get()));
        }
        const double count = double(std::max<Py_ssize_t>(1, PyList_GET_SIZE(ids)));
        auto row = own(Py_BuildValue("Odddddd", members.get(), x.value(), y.value(), strength.value(),
                                     intercept / count, flank / count, support / count));
        checked(PyList_Append(result.get(), row.get()));
    }
    return result.release();
}
}  // namespace airts
