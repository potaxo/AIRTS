"""Worker-owned OpenGL compute for dense combat and visibility batches."""

import sys
from collections.abc import Callable
from functools import partial
from importlib import import_module
from typing import Any

import numpy as np

from airts.world._numeric import FloatArray, IntArray, WordArray

# One source per invocation. The second pass reads a completed linked grid.
# Keep FP64 products separate, matching CPU radius boundaries and stable ID ties.
COMPUTE_EXTENSIONS = (
    "GL_ARB_compute_shader",
    "GL_ARB_shader_storage_buffer_object",
    "GL_ARB_gpu_shader_fp64",
    "GL_ARB_shader_image_load_store",
    "GL_ARB_shading_language_420pack",
    "GL_ARB_gpu_shader5",
)
_COMMON = (
    "#version 330\n"
    + "".join(f"#extension {extension} : require\n" for extension in COMPUTE_EXTENSIONS)
    + """
layout(local_size_x=64) in;
layout(std430,binding=0) readonly buffer Sources { double rows[]; };
layout(std430,binding=1) readonly buffer Labels { int owners[]; };
layout(std430,binding=2) readonly buffer Weapons { double radii[]; };
layout(std430,binding=3) readonly buffer Enemies { int hostile[]; };
layout(std430,binding=4) buffer Grid { int heads[]; };
layout(std430,binding=5) buffer Links { int links[]; };
layout(std430,binding=6) buffer Output { uint result[]; };
uniform int count;
uniform ivec2 grid;
const double bucket=2.5;
int cell(int group, ivec2 p) {
    return (group * grid.y + p.y) * grid.x + p.x;
}
"""
)

# Clear only live storage on the GPU. Allocated buffers may be much larger
# after a previous battle. Even inactive shooters need a fresh no-hit value.
_RESET = (
    _COMMON
    + """
uniform int cells;
void main() {
    int step=int(gl_NumWorkGroups.x)*64;
    for (int i=int(gl_GlobalInvocationID.x);i<max(cells,count);i+=step) {
        if (i<cells) heads[i]=-1;
        if (i<count) result[i]=0u;
    }
}
"""
)

_INDEX = (
    _COMMON
    + """
uniform ivec2 extent;
uniform int stride;
void main() {
    int i=int(gl_GlobalInvocationID.x);
    if (i>=count) return;
    double x=rows[3*i], y=rows[3*i+1], radius=rows[3*i+2];
    int group=owners[i];
    ivec2 p=clamp(ivec2(x/bucket,y/bucket),ivec2(0),grid-1);
    links[i]=atomicExchange(heads[cell(group,p)],i);
    int end=min(extent.y-1,int(ceil(y+radius)));
    for (int j=max(0,int(y-radius));j<=end;j++) {
        double dy=y-(double(j)+0.5);
        precise double remaining=radius*radius-dy*dy;
        if (remaining<0.0) continue;
        double reach=sqrt(remaining);
        int left=max(0,int(ceil(x-reach-0.5)));
        int right=min(extent.x-1,int(floor(x+reach-0.5)));
        if (left>right) continue;
        int base=count+(group*extent.y+j)*stride;
        for (int k=left/32;k<=right/32;k++) {
            uint mask=(0xffffffffu<<max(0,left-k*32)) & (0xffffffffu>>max(0,k*32+31-right));
            atomicOr(result[base+k],mask);
        }
    }
}
"""
)

_NEAREST = (
    _COMMON
    + """
uniform int groups;
void main() {
    int i=int(gl_GlobalInvocationID.x);
    if (i>=count) return;
    double radius=radii[i];
    if (radius<0.0) return;
    dvec2 p=dvec2(rows[3*i],rows[3*i+1]);
    ivec2 lo=max(ivec2(0),ivec2(floor((p-radius)/bucket)));
    ivec2 hi=min(grid-1,ivec2(floor((p+radius)/bucket)));
    double best=radius*radius;
    int winner=-1;
    for (int group=0;group<groups;group++) {
        if (hostile[owners[i]*groups+group]==0) continue;
        for (int y=lo.y;y<=hi.y;y++) for (int x=lo.x;x<=hi.x;x++) {
            for (int k=heads[cell(group,ivec2(x,y))];k>=0;k=links[k]) {
                dvec2 d=p-dvec2(rows[3*k],rows[3*k+1]);
                precise double dist=d.x*d.x+d.y*d.y;
                if (dist<best || (dist==best && (winner<0 || k<winner))) {
                    winner=k;
                    best=dist;
                }
            }
        }
    }
    result[i]=uint(winner+1);
}
"""
)


class BattleCompute:
    """Construct, dispatch and release on the tick thread with its own context."""

    def __init__(self) -> None:
        self._flush: Callable[[], None] | None = None
        if sys.platform == "win32":
            from ctypes import WinDLL

            # On WGL a standalone context has no buffer swap to submit work.
            flush = WinDLL("opengl32.dll").glFlush
            flush.argtypes = ()
            flush.restype = None
            self._flush = flush
        self.context: Any = import_module("moderngl").create_standalone_context(require=330)
        self._pending: tuple[int, int, int, int] | None = None
        self.programs: list[Any] = []
        self.buffers: list[Any] = []
        try:
            for source in (_RESET, _INDEX, _NEAREST):
                self.programs.append(self.context.compute_shader(source))
            # Drivers can defer compilation until the first dispatch.
            self(1, 1, np.zeros((1, 3)), np.zeros(1, dtype=np.int64), np.zeros(1), [[False]])()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for resource in (*self.buffers, *self.programs):
            resource.release()
        self._pending = None
        self.buffers.clear()
        self.programs.clear()
        if self.context is not None:
            self.context.release()
            self.context = None

    def __call__(
        self,
        width: int,
        height: int,
        rows: FloatArray,
        labels: IntArray,
        radii: FloatArray,
        enemies: list[list[bool]],
    ) -> Callable[[], tuple[IntArray, WordArray]]:
        if self._pending is not None:
            raise RuntimeError("battle results have not been collected")
        n, groups = len(rows), len(enemies)
        grid = ((2 * width + 4) // 5, (2 * height + 4) // 5)
        stride = 2 * ((width + 63) // 64)
        words = groups * height * stride
        inputs = (rows, labels.astype(np.int32), radii, np.asarray(enemies, dtype=np.int32))
        sizes = [a.nbytes for a in inputs] + [
            4 * groups * grid[0] * grid[1],
            4 * n,
            4 * (n + words),
        ]
        for i, size in enumerate(sizes):
            if i == len(self.buffers):
                self.buffers.append(self.context.buffer(reserve=size))
            buffer = self.buffers[i]
            if buffer.size < size:
                buffer.orphan(max(size, 2 * buffer.size))
            buffer.bind_to_storage_buffer(i)
        for i, data in enumerate(inputs):
            self.buffers[i].write(data)
        reset, index, nearest = self.programs
        cells = sizes[4] // 4
        reset["cells"].value = cells
        reset["count"].value = n + words
        reset.run(min(65535, (max(cells, n + words) + 63) // 64))
        self.context.memory_barrier()
        index["extent"].value = width, height
        index["stride"].value = stride
        nearest["groups"].value = groups
        for program in (index, nearest):
            program["grid"].value = grid
            program["count"].value = n
            program.run((n + 63) // 64)
            self.context.memory_barrier()
        if self._flush is not None:
            self._flush()
        self._pending = n, groups, height, sizes[-1]
        return partial(self.finish, self._pending)

    def finish(self, batch: tuple[int, int, int, int]) -> tuple[IntArray, WordArray]:
        if batch is not self._pending:
            raise RuntimeError("stale battle result")
        n, groups, height, size = batch
        raw = self.buffers[6].read(size=size)
        self._pending = None
        targets = np.frombuffer(raw, dtype=np.int32, count=n).astype(np.int64) - 1
        masks = np.frombuffer(raw, dtype=np.uint64, offset=4 * n).reshape(groups, height, -1)
        return targets, masks
