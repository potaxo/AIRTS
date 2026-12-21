#include "kernel.h"
#include <cstdlib>
#include <limits>
#include <vector>

namespace airts {
namespace {
using Cell = int64_t;
struct InvalidFrontier {};
struct Search {
    Cell width, n, size, stop;
    const double* terrain;
    const unsigned char* blocked;
    double *costs, *ranks;
    Cell *next, *heap, *positions;
    double step;
    Cell expanded = 0;

    Cell valid(Cell i) const {
        if (i < 0 || i >= n) throw InvalidFrontier{};
        return i;
    }

    bool before(Cell a, Cell b) const {
        return ranks[a] < ranks[b] || (ranks[a] == ranks[b] && a < b);
    }

    void place(Cell slot, Cell cell) {
        heap[slot] = cell;
        positions[cell] = slot;
    }

    void sift_up(Cell slot, Cell key) {
        while (slot) {
            const Cell parent = (slot - 1) / 2;
            const Cell other = valid(heap[parent]);
            if (before(other, key)) break;
            place(slot, other);
            slot = parent;
        }
        place(slot, key);
    }

    Cell pop() {
        const Cell first = valid(heap[0]);
        if (--size) {
            const Cell last = valid(heap[size]);
            Cell slot = 0;
            // The last leaf usually belongs near the bottom. Descend once,
            // then insert it without comparing against every pair of siblings.
            while (slot * 2 + 1 < size) {
                Cell child = slot * 2 + 1;
                Cell best = valid(heap[child]);
                if (child + 1 < size && before(valid(heap[child + 1]), best))
                    best = heap[++child];
                place(slot, best);
                slot = child;
            }
            sift_up(slot, last);
        }
        positions[first] = -2;
        return first;
    }

    template<bool directed>
    double run() {
        const Cell x = stop % width, y = stop / width;
        auto estimate = [&](Cell i) {
            return step * (std::abs(i % width - x) + std::abs(i / width - y));
        };
        if constexpr (directed) {
            // Consistent Manhattan estimates settle exact costs and deterministic
            // predecessors. Only open cells need new priorities for another start.
            if (positions[stop] == -2) return costs[stop];
            for (Cell slot = 0; slot < size; ++slot) {
                const Cell key = valid(heap[slot]);
                ranks[key] = costs[key] + estimate(key);
                sift_up(slot, key);
            }
        }
        while (size) {
            const Cell current = pop();
            if (++expanded > n) throw InvalidFrontier{};
            // Retain settled cells behind the heap for this entire batch.
            // Reset only discovered cells after extracting the final costs.
            if constexpr (directed) heap[n - expanded] = current;
            const double candidate = costs[current] + terrain[current];
            auto visit = [&](Cell neighbor) {
                if (blocked[neighbor]) return;
                if (candidate >= costs[neighbor]) {
                    if constexpr (directed) {
                        if (candidate == costs[neighbor]) {
                            const Cell old = valid(next[neighbor]);
                            if (costs[current] < costs[old] ||
                                (costs[current] == costs[old] && current < old))
                                next[neighbor] = current;
                        }
                    }
                    return;
                }
                costs[neighbor] = candidate;
                if constexpr (directed) ranks[neighbor] = candidate + estimate(neighbor);
                next[neighbor] = current;
                Cell slot = positions[neighbor];
                if (slot == -1) {
                    if (size >= n || (directed && size >= n - expanded)) throw InvalidFrontier{};
                    slot = size++;
                } else if (slot < 0 || slot >= size) throw InvalidFrontier{};
                sift_up(slot, neighbor);
            };
            const Cell column = current % width;
            if (current >= width) visit(current - width);
            if (column) visit(current - 1);
            if (column + 1 < width) visit(current + 1);
            if (current + width < n) visit(current + width);
            if (current == stop) break;
        }
        return costs[stop];
    }

    void reset() {
        for (Cell j = -expanded; j < size; ++j) {
            const Cell key = valid(heap[j < 0 ? n + j : j]);
            costs[key] = std::numeric_limits<double>::infinity();
            positions[key] = -1;
        }
    }
};
}  // namespace

PyObject* expand_field(PyObject* args) {
    PyObject *grid, *mask, *values, *successors, *queue, *slots, *priorities = Py_None;
    Py_ssize_t size;
    PyObject* stops;
    double step = 0;
    if (!PyArg_ParseTuple(args, "OOOOOOnO|dO", &grid, &mask, &values, &successors,
                          &queue, &slots, &size, &stops, &step, &priorities)) return nullptr;
    Buffer terrain(grid, false), obstacles(mask, false), costs(values, true);
    Buffer following(successors, true), heap(queue, true), positions(slots, true);
    require(terrain.view.ndim == 2, "expected 2D terrain");
    const Cell h = terrain.view.shape[0], w = terrain.view.shape[1];
    require(h > 0 && w > 0 && h <= PY_SSIZE_T_MAX / w / 8, "invalid map dimensions");
    const Cell n = h * w;
    const bool directed = priorities != Py_None;
    require(directed ? size == 1 && step > 0 && PyTuple_Check(stops) && PyTuple_GET_SIZE(stops)
                     : step == 0, "invalid search mode");
    auto index = [n](PyObject* value) {
        const auto key = PyLong_AsSsize_t(value);
        if (PyErr_Occurred()) throw PythonError{};
        require(key >= 0 && key < n, "invalid frontier bounds");
        return key;
    };
    require(size >= 0 && size <= n, "invalid frontier bounds");
    std::vector<Cell> starts;
    if (directed) {
        for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(stops); ++i)
            starts.push_back(index(PyTuple_GET_ITEM(stops, i)));
    }
    const auto stop = directed ? starts.front() : index(stops);
    Buffer ranks(directed ? priorities : values, true);
    Search search{w, n, size, stop, terrain.data<double>({h,w}), obstacles.data<unsigned char>({h,w}),
                  costs.data<double>({n}), ranks.data<double>({n}), following.data<Cell>({n}),
                  heap.data<Cell>({n}), positions.data<Cell>({n}), step};
    double cost = 0;
    std::vector<double> results(starts.size());
    try {
        WithoutGIL release;
        if (directed) {
            for (size_t i = 0; i < starts.size(); ++i) {
                search.stop = starts[i];
                results[i] = search.run<true>();
            }
            search.reset();
        } else cost = search.run<false>();
    } catch (InvalidFrontier&) {
        PyErr_SetString(PyExc_ValueError, "invalid route frontier");
        return nullptr;
    }
    if (directed) {
        auto values_out = own(PyTuple_New(static_cast<Py_ssize_t>(results.size())));
        for (size_t i = 0; i < results.size(); ++i)
            PyTuple_SET_ITEM(values_out.get(), i, own(PyFloat_FromDouble(results[i])).release());
        return Py_BuildValue("nO", static_cast<Py_ssize_t>(search.expanded), values_out.get());
    }
    return Py_BuildValue("nnd", static_cast<Py_ssize_t>(search.size),
                         static_cast<Py_ssize_t>(search.expanded), cost);
}

// Keep cells and centers separate. A path that only reports cells never needs
// intermediate Point objects. Both caches belong to one fixed-size map.
PyObject* path_nodes(PyObject* args) {
    PyObject *indices, *nodes, *points;
    Py_ssize_t width, centers;
    if (!PyArg_ParseTuple(args, "OnO!O!n", &indices, &width, &PyList_Type, &nodes,
                          &PyList_Type, &points, &centers)) return nullptr;
    require(nodes != points && PyList_Size(nodes) == PyList_Size(points), "invalid route caches");
    Buffer route(indices, false);
    require(route.view.ndim == 1 && width > 0, "invalid route dimensions");
    const auto size = route.view.shape[0];
    require(centers >= 0 && (centers == 0 || centers < size), "invalid center count");
    const auto data = route.data<int64_t>({size});
    auto cells = own(PyTuple_New(size));
    auto waypoints = own(PyTuple_New(centers));
    for (Py_ssize_t i = 0; i < size; ++i) {
        const auto index = data[i];
        auto cell = PyList_GetItem(nodes, index);
        if (!cell) throw PythonError{};
        if (cell == Py_None) {
            auto value = own(Py_BuildValue("(nn)", static_cast<Py_ssize_t>(index % width),
                                           static_cast<Py_ssize_t>(index / width)));
            cell = value.get();
            checked(PyList_SetItem(nodes, index, value.release()));
        }
        PyTuple_SET_ITEM(cells.get(), i, Py_NewRef(cell));
        if (i == 0 || i > centers) continue;
        auto center = PyList_GetItem(points, index);
        if (!center) throw PythonError{};
        if (center == Py_None) {
            auto value = own(make_point(index % width + 0.5, index / width + 0.5));
            center = value.get();
            checked(PyList_SetItem(points, index, value.release()));
        }
        PyTuple_SET_ITEM(waypoints.get(), i - 1, Py_NewRef(center));
    }
    return PyTuple_Pack(2, cells.get(), waypoints.get());
}
}  // namespace airts
