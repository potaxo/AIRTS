#include "kernel.h"
#ifdef _WIN32
#include <windows.h>
#include <vector>
#endif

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

// Called only by game-owned worker initializers. Leave the renderer and
// embedding application's affinity alone. Symmetric caches have no preference.
PyObject* bind_worker(PyObject*) {
#ifdef _WIN32
    if (GetActiveProcessorGroupCount() != 1) Py_RETURN_NONE;
    DWORD_PTR allowed, system;
    if (!GetProcessAffinityMask(GetCurrentProcess(), &allowed, &system))
        return PyErr_SetFromWindowsErr(0);
    DWORD bytes = 0;
    if (!GetLogicalProcessorInformation(nullptr, &bytes) && GetLastError() != ERROR_INSUFFICIENT_BUFFER)
        return PyErr_SetFromWindowsErr(0);
    std::vector<SYSTEM_LOGICAL_PROCESSOR_INFORMATION> entries(bytes / sizeof(SYSTEM_LOGICAL_PROCESSOR_INFORMATION));
    if (!GetLogicalProcessorInformation(entries.data(), &bytes)) return PyErr_SetFromWindowsErr(0);
    DWORD largest = 0, next = 0;
    DWORD_PTR mask = 0;
    for (const auto& entry : entries) {
        if (entry.Relationship != RelationCache || entry.Cache.Level != 3) continue;
        const DWORD size = entry.Cache.Size;
        if (size > largest) {
            next = largest;
            largest = size;
            mask = entry.ProcessorMask;
        } else if (size > next) next = size;
    }
    if (next && largest > next && (mask & allowed) == mask) {
        if (!SetThreadAffinityMask(GetCurrentThread(), mask)) return PyErr_SetFromWindowsErr(0);
    }
#endif
    Py_RETURN_NONE;
}

PyMethodDef methods[] = {
    {"bind_worker", invoke<bind_worker>, METH_NOARGS, "Prefer a unique larger shared L3 for this worker."},
    {"entity_instances", invoke<airts::entity_instances>, METH_VARARGS, "Pack GPU entity attributes."},
    {"expand_field", invoke<airts::expand_field>, METH_VARARGS, "Expand a Dijkstra or A* frontier."},
    {"path_nodes", invoke<airts::path_nodes>, METH_VARARGS, "Expand a grid route to cells and intermediate centers."},
    {"enemy_rows", invoke<airts::enemy_rows>, METH_VARARGS, "Pack a decision's live enemy centers and armed rows."},
    {"mobile_rows", invoke<airts::mobile_rows>, METH_VARARGS, "Pack mobile members and physical limits in ID order."},
    {"advance", invoke<airts::advance>, METH_VARARGS, "Advance ordered simulation phases."},
    {"pending_upgrades", invoke<airts::pending_upgrades>, METH_VARARGS, "Select active and queued upgrades."},
    {"queued_units", invoke<airts::queued_units>, METH_VARARGS, "Find units with nonempty FIFO queues."},
    {"observe", invoke<airts::observe>, METH_VARARGS, "Group the live roster in ID order."},
    {"point_coordinates", invoke<airts::point_coordinates>, METH_VARARGS, "Pack point coordinates in input order."},
    {"gathering_slots", invoke<airts::gathering_slots>, METH_VARARGS, "Extend ranked station candidates."},
    {"squad_pool", invoke<airts::squad_pool>, METH_VARARGS, "Consume eligible members once, reserve first."},
    {"merge_squads", invoke<airts::merge_squads>, METH_VARARGS, "Merge compatible nearby squads."},
    {"recruit", invoke<airts::recruit>, METH_VARARGS, "Recruit in rally order with live centers."},
    {"squad_metrics", invoke<airts::squad_metrics>, METH_VARARGS, "Read squad members, totals and strength."},
    {"force_strength", invoke<airts::force_strength>, METH_VARARGS, "Sum health-weighted firepower."},
    {"dependents", invoke<airts::dependents>, METH_VARARGS, "Release ordinary pursuers and find remaining casualty references."},
    {"lookahead", invoke<airts::lookahead>, METH_VARARGS, "Pack live waypoint windows."},
    {"trim_waypoints", invoke<airts::trim_waypoints>, METH_VARARGS, "Commit visible route prefixes."},
    {"motion", invoke<airts::motion>, METH_VARARGS, "Sample progress and pack mobile intents."},
    {"movement_order", invoke<airts::movement_order>, METH_VARARGS, "Order motion by front and tick parity."},
    {"submit", invoke<airts::submit>, METH_VARARGS, "Submit certified positions in ID order."},
    {"screen_contacts", invoke<airts::screen_contacts>, METH_VARARGS, "Gather and screen independent contact rows."},
    {"predict", invoke<airts::predict>, METH_VARARGS, "Predict contact pressure in two ordered sweeps."},
    {"certify", invoke<airts::certify>, METH_VARARGS, "Refine motion from a certified joint trajectory."},
    {"patrol_roster", invoke<airts::patrol_roster>, METH_VARARGS, "Find patrol reaction candidates."},
    {"patrol_turns", invoke<airts::patrol_turns>, METH_VARARGS, "Screen patrol turns and stalls."},
    {"defense_rows", invoke<airts::defense_rows>, METH_VARARGS, "Screen responding and displaced defenders."},
    {"occupants_in", invoke<airts::occupants_in>, METH_VARARGS, "Collect live IDs inside a cell rectangle."},
    {"spawn_blockers", invoke<airts::spawn_blockers>, METH_VARARGS, "Check a spawn against live discs."},
    {"combat", invoke<airts::combat>, METH_VARARGS, "Classify weapons and pack vision sources."},
    {"set_attack", invoke<airts::set_attack>, METH_VARARGS, "Set or release validated attack intents."},
    {nullptr, nullptr, 0, nullptr},
};
PyModuleDef module = {PyModuleDef_HEAD_INIT, "_native", nullptr, -1, methods};
}

PyMODINIT_FUNC PyInit__native() {
    airts::Ref result(PyModule_Create(&module));
    if (!result || airts::register_point(result.get()) < 0 ||
        airts::register_world(result.get()) < 0) return nullptr;
    return result.release();
}
