from collections.abc import Callable, Mapping, Sequence
from typing import overload

from airts.navigation.collision.neighbor_cache import ContactNeighborRows
from airts.simulation import Simulation
from airts.systems.combat import BattleQuery
from airts.world._numeric import BoolArray, FloatArray, IntArray
from airts.world.entities import Entity, OrderKind, UnitState
from airts.world.map import Cell, OccupancyGrid
from airts.world.opponents import Squad
from airts.world.units.catalog import EntityKind
from airts.world.units.schema import EntityProfile

class WorldState: ...

class EntityState:
    @property
    def _motion_index(self) -> int: ...
    health: int
    progress_distance: float | None
    attack_cooldown: int
    no_progress_ticks: int
    collision_pressure: int
    route_ticks: int
    contact_wait_ticks: int

class Point:
    def __init__(self, x: float, y: float) -> None: ...
    @property
    def x(self) -> float: ...
    @property
    def y(self) -> float: ...
    def distance_to(self, other: Point, /) -> float: ...

def entity_instances(
    entities: dict[str, Entity],
    subset: tuple[str, ...] | None,
    selected: set[str],
    inspected: str | None,
    previous: Mapping[str, Point],
    pose: Callable[[str], object],
    progress: Callable[[Entity], tuple[float, ...]],
    teams: Mapping[str, Mapping[EntityKind, object]],
    player: Mapping[EntityKind, object],
    enemy: Mapping[EntityKind, object],
    /,
) -> tuple[bytes, int, int, int, bool]: ...
def bind_worker() -> None: ...
@overload
def expand_field(
    terrain: FloatArray,
    blocked: BoolArray,
    costs: FloatArray,
    following: IntArray,
    heap: IntArray,
    positions: IntArray,
    size: int,
    stop: int,
    /,
) -> tuple[int, int, float]: ...
@overload
def expand_field(
    terrain: FloatArray,
    blocked: BoolArray,
    costs: FloatArray,
    following: IntArray,
    heap: IntArray,
    positions: IntArray,
    size: int,
    starts: tuple[int, ...],
    step: float,
    ranks: FloatArray,
    settled: int = 0,
    /,
) -> tuple[int, int, tuple[float, ...]]: ...
def path_nodes(
    indices: IntArray,
    width: int,
    cells: list[Cell | None],
    centers_by_cell: list[Point | None],
    centers: int,
    /,
) -> tuple[tuple[Cell, ...], tuple[Point, ...]]: ...
def enemy_rows(
    enemies: list[Entity],
    mobile: frozenset[EntityKind],
    armed: frozenset[EntityKind],
    positions: FloatArray,
    armed_positions: FloatArray,
    /,
) -> tuple[tuple[str, ...], list[Entity]]: ...
def mobile_rows(
    ordered: list[Entity],
    profiles: dict[EntityKind, tuple[float, float, float]],
    tick_seconds: float,
    radii: FloatArray,
    speeds: FloatArray,
    masses: FloatArray,
    /,
) -> tuple[list[Entity], list[Entity]]: ...
def advance(
    world: WorldState,
    ticks: int,
    simulation: Simulation,
    begin: Callable[[], dict[str, Entity] | None],
    move: Callable[[Simulation, list[Entity]], None],
    impact: Callable[[Simulation], None],
    finish: Callable[
        [
            list[Entity],
            set[str],
            list[Entity],
            list[Entity],
            list[Entity],
            set[str],
            BattleQuery | None,
        ],
        None,
    ],
    query: BattleQuery | None,
    hub: EntityKind,
    max_health: dict[EntityKind, int],
    /,
) -> None: ...
def pending_upgrades(
    entities: dict[str, Entity], eligible: frozenset[EntityKind], /
) -> list[Entity]: ...
def queued_units(entities: dict[str, Entity], /) -> list[Entity]: ...
def observe(
    world: WorldState, entities: dict[str, Entity], /
) -> tuple[dict[str, list[Entity]], dict[str, dict[EntityKind, list[Entity]]]]: ...
def point_coordinates(points: Sequence[Point], out: FloatArray) -> None: ...
def gathering_slots(
    previous: tuple[Point, ...],
    candidates: FloatArray,
    center: Point,
    inner: float,
    outer: float,
    /,
) -> tuple[Point, ...]: ...
def squad_pool(
    groups: list[list[Entity]], assignments: dict[str, str], squads: list[Squad], /
) -> tuple[int, list[Entity]]: ...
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
    units: Sequence[Entity],
    weights: dict[EntityKind, tuple[int, int, float, float, float, float]],
    ticks: int,
    /,
) -> float: ...
def squad_metrics(
    entities: dict[str, Entity],
    rows: list[list[str]],
    weights: dict[EntityKind, tuple[int, int, float, float, float, float]],
    ticks: int,
    /,
) -> list[tuple[list[Entity], float, float, float, float, float, float]]: ...
def dependents(
    entities: dict[str, Entity],
    removed: dict[str, Point],
    assignments: dict[str, str],
    moving: UnitState,
    /,
) -> list[str]: ...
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
def trim_waypoints(bodies: list[Entity], skips: IntArray, /) -> None: ...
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
    order: IntArray,
    /,
) -> tuple[int, int]: ...
def submit(
    entities: list[Entity],
    updated: FloatArray,
    indices: IntArray,
    masks: IntArray,
    grid: OccupancyGrid,
    live: dict[str, Entity],
    effects: Callable[[Entity, int], None],
    wait_ticks: int,
    yield_ticks: int,
    blocked: set[str],
    flags: tuple[int, int, int, int, int, int],
    /,
) -> None: ...
def screen_contacts(
    inputs: tuple[object, ...],
    start: int,
    stop: int,
    moving: bool,
    fringe_step: float,
    speeds: FloatArray,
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
    screened: IntArray | None,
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
    screened: IntArray | None,
    /,
) -> int: ...
def patrol_roster(
    entities: dict[str, Entity],
    ids: list[str],
    radii: dict[EntityKind, float],
    builders: frozenset[EntityKind],
    patrolling: UnitState,
    enemies: bool,
    /,
) -> tuple[float, list[str]]: ...
def patrol_turns(
    entities: dict[str, Entity],
    ids: tuple[str, ...],
    points: tuple[Point, ...],
    indices: dict[str, int],
    radius: float,
    stall: int,
    /,
) -> tuple[list[str], set[str]]: ...
def defense_rows(
    entities: dict[str, Entity],
    assignments: dict[str, str],
    ids: list[str],
    job: str,
    stations: dict[str, Point],
    defending: UnitState,
    response: float,
    tolerance: float,
    /,
) -> tuple[list[str], list[str], set[str], tuple[float, float, float, float]]: ...
def occupants_in(
    grid: dict[int, str | set[str]],
    width: int,
    height: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    /,
) -> set[str]: ...
def spawn_blockers(
    grid: dict[int, str | set[str]],
    entities: dict[str, Entity],
    radii: dict[EntityKind, float],
    choices: tuple[Cell, ...],
    obstacles: BoolArray,
    radius: float,
    reach: float,
    first_only: bool,
    /,
) -> tuple[Cell | None, list[Entity], int]: ...
def set_attack(
    units: list[Entity],
    target: str | None,
    center: Point | None,
    mobile: frozenset[EntityKind],
    state: UnitState,
    /,
) -> bool: ...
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
    supporters: IntArray,
    firing: dict[str, Entity],
    routes: dict[tuple[str | Point, float], list[int]],
    keys: list[str],
    radii: FloatArray,
    group_numbers: IntArray,
    assignments: dict[str, str],
    support_before: int,
    standby: UnitState,
    arrived: Callable[[Entity], None],
    /,
) -> bool: ...
