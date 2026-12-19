"""Build fresh test maps through the real map loader."""

from airts.world.map import GameMap, load_map_data


def placement(
    entity_id: str, kind: str, x: float, y: float, *, owner: str = "player"
) -> dict[str, object]:
    return {"id": entity_id, "kind": kind, "position": [x, y], "owner": owner}


def scenario_map(
    map_id: str,
    name: str,
    size: tuple[int, int],
    entities: list[dict[str, object]],
    *,
    terrain: dict[str, object] | None = None,
) -> GameMap:
    width, height = size
    return load_map_data(
        {
            "id": map_id,
            "name": name,
            "width": width,
            "height": height,
            "terrain": {"default": "grass"} if terrain is None else terrain,
            "entities": entities,
        }
    )
