from collections.abc import Callable, Sequence

from airts.contracts.spatial import Point
from airts.navigation.collision.neighbor_cache import ContactNeighborRows
from airts.world._numeric import BoolArray, FloatArray, IntArray
from airts.world.entities import Entity, OrderKind, UnitState
from airts.world.map import Cell
from airts.world.units.catalog import EntityKind
from airts.world.units.schema import EntityProfile

def roster(
    entities: dict[str, Entity],
    owned: dict[str, list[Entity]],
    kinds: dict[str, dict[EntityKind, list[Entity]]],
    /,
) -> None: ...
def merge_squads(
    entities: dict[str, Entity],
    rows: list[list[str]],
    capacity: int,
    radius: float,
    /,
) -> None: ...
def recruit(
    entities: dict[str, Entity],
    rows: list[list[str]],
    units: list[Entity],
    capacity: int,
    radius: float,
    clear: Callable[[Entity, float, float], bool] | None,
    /,
) -> list[list[str]]: ...
def force_strength(
    units: Sequence[Entity], weights: dict[EntityKind, tuple[int, int, float]], ticks: int, /
) -> float: ...
def squad_metrics(
    entities: dict[str, Entity],
    rows: list[list[str]],
    weights: dict[EntityKind, tuple[int, int, float]],
    ticks: int,
    /,
) -> list[tuple[list[Entity], float, float, float]]: ...
def dependents(entities: dict[str, Entity], removed: set[str], /) -> list[str]: ...
def lookahead(
    entities: list[Entity],
    blocked: set[str],
    yield_ticks: int,
    patrolling: UnitState,
    pending: Callable[[Entity], bool],
    limit: int,
    radii: FloatArray,
    queries: FloatArray,
    points: FloatArray,
    /,
) -> tuple[list[Entity], int]: ...
def motion(
    entities: list[Entity],
    data: FloatArray,
    yield_ticks: int,
    minimum: float,
    tolerance: float,
    defending: UnitState,
    arrive: Callable[[Entity, bool], None],
    hold: Callable[[int, Entity], Point | None],
    hypot: Callable[[float, float], float],
    /,
) -> bool: ...
def movement_order(
    positions: FloatArray,
    targets: FloatArray,
    goals: FloatArray,
    routed: BoolArray,
    parity: int,
    fronts: FloatArray,
    priority: IntArray,
    /,
) -> tuple[int, int]: ...
def submit(
    entities: list[Entity],
    updated: FloatArray,
    indices: IntArray,
    masks: IntArray,
    point: type[Point],
    move_cell: Callable[[Entity, Point], None],
    effects: Callable[[Entity, int], None],
    wait_ticks: int,
    yield_ticks: int,
    blocked: set[str],
    flags: tuple[int, int, int, int, int, int],
    /,
) -> None: ...
def contacts(
    start: int,
    stop: int,
    positions: FloatArray,
    radii: FloatArray,
    speeds: FloatArray,
    maximum_step: float,
    maximum_radius: float,
    bucket_size: float,
    columns: int,
    rows: int,
    heads: IntArray,
    links: IntArray,
    directions: FloatArray,
    ranges: FloatArray,
    counts: IntArray,
    ids: IntArray,
    geometry: FloatArray,
    /,
) -> None: ...
def predict(
    positions: FloatArray,
    radii: FloatArray,
    order: IntArray,
    rows: ContactNeighborRows,
    walls: tuple[IntArray, FloatArray],
    speeds: FloatArray,
    active: BoolArray,
    preferred: FloatArray,
    driven: BoolArray,
    pressure: BoolArray,
    yielded: BoolArray,
    metrics: IntArray,
    masses: FloatArray,
    strong: BoolArray,
    stationary: BoolArray,
    headings: FloatArray,
    goal_distances: FloatArray,
    relaying: BoolArray,
    parents: IntArray,
    depths: FloatArray,
    minimum_distances: FloatArray,
    coincident: BoolArray,
    demands: BoolArray,
    /,
) -> int: ...
def certify(
    positions: FloatArray,
    radii: FloatArray,
    order: IntArray,
    rows: ContactNeighborRows,
    walls: tuple[IntArray, FloatArray],
    speeds: FloatArray,
    active: BoolArray,
    preferred: FloatArray,
    driven: BoolArray,
    pressure: BoolArray,
    yielded: BoolArray,
    metrics: IntArray,
    seed: FloatArray,
    result: FloatArray,
    /,
) -> int: ...
def spawn_blockers(
    grid: dict[Cell, set[str]],
    entities: dict[str, Entity],
    radii: dict[EntityKind, float],
    choices: tuple[tuple[Cell, tuple[Cell, ...]], ...],
    obstacles: BoolArray,
    radius: float,
    first_only: bool,
    /,
) -> tuple[Cell | None, list[Entity], int]: ...
def combat(
    entities: list[Entity],
    profiles: dict[EntityKind, EntityProfile],
    labels: dict[str, int],
    rows: FloatArray,
    interval: int,
    locks: dict[str, dict[str, tuple[Entity, Point, float]]],
    resolve: Callable[[Entity], tuple[Entity, Point, float] | None],
    stop: Callable[[Entity], None],
    attack: OrderKind,
    cells: Callable[[Entity], frozenset[tuple[int, int]]],
    supporters: dict[str, list[Entity]],
    firing: dict[str, Entity],
    routes: dict[tuple[str, float], list[int]],
    keys: list[str],
    radii: FloatArray,
    /,
) -> bool: ...
