#include "kernel.h"

namespace airts {
// Three vec4 attributes per instance. Only the presentation layer chooses
// styles and work progress. The shader expands this data into visible geometry.
PyObject* entity_instances(PyObject* args) {
    PyObject *entities, *subset, *selected, *inspected, *previous, *pose, *progress;
    PyObject *teams, *player, *enemy;
    if (!PyArg_ParseTuple(args, "O!OOOOOOO!OO", &PyDict_Type, &entities, &subset,
                          &selected, &inspected, &previous, &pose, &progress,
                          &PyDict_Type, &teams, &player, &enemy)) return nullptr;
    using Row = float[12];
    const bool all = subset == Py_None;
    const auto n = all ? PyDict_Size(entities) : PyTuple_Size(subset);
    const auto selection = PySet_Size(selected);
    if (n < 0 || selection < 0) return nullptr;
    require(n <= PY_SSIZE_T_MAX / static_cast<Py_ssize_t>(sizeof(Row)), "too many GPU instances");
    auto result = own(PyBytes_FromStringAndSize(nullptr, n * sizeof(Row)));
    char* output = PyBytes_AS_STRING(result.get());
    Attr owner("owner_id"), kind("kind"), position("position"), center("selection_position");
    Attr movable("movable"), code("code"), base("base_health");
    Attr upgrade("upgrade"), tier("tier"), profile("profile"), maximum("max_health");
    Attr from_body("previous_body"), body("body"), from_weapon("previous_weapon"), weapon("weapon");
    auto human = own(PyUnicode_FromString("player"));
    bool motion = false;
    Py_ssize_t units = 0, highlighted = 0, cursor = 0;
    for (Py_ssize_t i = 0; i < n; ++i) {
        PyObject *key, *value;
        if (all) {
            require(PyDict_Next(entities, &cursor, &key, &value), "entity batch changed");
        } else {
            key = PyTuple_GET_ITEM(subset, i);
            value = PyDict_GetItemWithError(entities, key);
            if (!value) {
                if (!PyErr_Occurred()) PyErr_SetObject(PyExc_KeyError, key);
                return nullptr;
            }
        }
        Ref id(Py_NewRef(key)), unit(Py_NewRef(value));
        auto side = owner(value);
        auto styles = PyDict_Size(teams) ? own(PyObject_GetItem(teams, side.get()))
            : Ref(Py_NewRef(checked(PyObject_RichCompareBool(side.get(), human.get(), Py_EQ)) ? player : enemy));
        auto style = own(PyObject_GetItem(styles.get(), kind(value).get()));
        const bool mobile = movable(style.get()).get() == Py_True;
        const int chosen = checked(PySet_Contains(selected, key));
        const int focus = checked(PyObject_RichCompareBool(key, inspected, Py_EQ));
        units += mobile;
        highlighted += mobile && chosen;
        const auto display = code.integer(style.get()) + (selection > 128 ? 4 : 0) + 2 * chosen + focus;
        auto current = mobile ? position(value) : center(value);
        PyObject* last = nullptr;
        if (mobile) checked(PyMapping_GetOptionalItem(previous, key, &last));
        Ref prior(last);
        const auto& p = as_point(current.get());
        const auto& q = last ? as_point(last) : p;
        auto facing = own(PyObject_CallOneArg(pose, key));
        const double b0 = from_body.number(facing.get()), b1 = body.number(facing.get());
        const double w0 = from_weapon.number(facing.get()), w1 = weapon.number(facing.get());
        motion = motion || p.x != q.x || p.y != q.y || b0 != b1 || w0 != w1;
        const double limit = tier.integer(upgrade(value).get()) == 1
            ? base.number(style.get()) : maximum.number(profile(value).get());
        require(limit > 0, "invalid maximum health");
        Row row = {float(p.x), float(p.y), float(q.x), float(q.y), float(b0), float(b1),
                   float(w0), float(w1), float(counters(value).health / limit), -1, -1, float(display)};
        if (!mobile) {
            auto tracks = own(PyObject_CallOneArg(progress, value));
            const auto count = PyTuple_Size(tracks.get());
            if (count < 0) return nullptr;
            require(count <= 2, "unexpected building progress tracks");
            for (Py_ssize_t k = 0; k < count; ++k) {
                row[9+k] = float(PyFloat_AsDouble(PyTuple_GET_ITEM(tracks.get(), k)));
                if (PyErr_Occurred()) return nullptr;
            }
        }
        std::memcpy(output + i * sizeof(Row), row, sizeof(Row));
    }
    return Py_BuildValue("OnnnO", result.get(), units, n - units, highlighted, motion ? Py_True : Py_False);
}
}  // namespace airts
