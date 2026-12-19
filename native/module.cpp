#include "kernel.h"

namespace {
template<PyObject* (*kernel)(PyObject*)>
PyObject* invoke(PyObject*, PyObject* args) {
    try {
        return kernel(args);
    } catch (airts::PythonError&) {
        return nullptr;
    } catch (std::bad_alloc&) {
        return PyErr_NoMemory();
    } catch (...) {
        PyErr_SetString(PyExc_RuntimeError, "unexpected exception in AIRTS native kernel");
        return nullptr;
    }
}

PyMethodDef methods[] = {
    {"roster", invoke<airts::roster>, METH_VARARGS, "Group a fresh ID-ordered decision roster."},
    {"merge_squads", invoke<airts::merge_squads>, METH_VARARGS, "Merge compatible nearby squads."},
    {"recruit", invoke<airts::recruit>, METH_VARARGS, "Recruit in rally order with live centers."},
    {"squad_metrics", invoke<airts::squad_metrics>, METH_VARARGS, "Read squad members, totals and strength."},
    {"force_strength", invoke<airts::force_strength>, METH_VARARGS, "Sum health-weighted firepower."},
    {"dependents", invoke<airts::dependents>, METH_VARARGS, "Find live references to casualties."},
    {"lookahead", invoke<airts::lookahead>, METH_VARARGS, "Pack live waypoint windows."},
    {"motion", invoke<airts::motion>, METH_VARARGS, "Sample progress and pack mobile intents."},
    {"movement_order", invoke<airts::movement_order>, METH_VARARGS, "Order motion by front and tick parity."},
    {"submit", invoke<airts::submit>, METH_VARARGS, "Submit certified positions in ID order."},
    {"contacts", invoke<airts::contacts>, METH_VARARGS, "Prepare dense disc neighborhoods."},
    {"predict", invoke<airts::predict>, METH_VARARGS, "Predict contact pressure in two ordered sweeps."},
    {"certify", invoke<airts::certify>, METH_VARARGS, "Refine motion from a certified joint trajectory."},
    {"spawn_blockers", invoke<airts::spawn_blockers>, METH_VARARGS, "Check a spawn against live discs."},
    {"combat", invoke<airts::combat>, METH_VARARGS, "Classify weapons and pack vision sources."},
    {nullptr, nullptr, 0, nullptr},
};
PyModuleDef module = {PyModuleDef_HEAD_INIT, "_native", nullptr, -1, methods};
}

PyMODINIT_FUNC PyInit__native() { return PyModule_Create(&module); }
