"""Versioned routes independent of geographic containment."""

import re
from dataclasses import asdict, dataclass, replace

KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
MAX_ROUTE_DISTANCE_M = 20_000_000


def key(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError("Неверный идентификатор маршрута или места.")


@dataclass(frozen=True)
class Route:
    id: str
    origin: str
    destination: str
    distance_m: int | None = None
    bidirectional: bool = True
    replaces: str = ""
    name: str = ""

    def __post_init__(self):
        for value in (self.id, self.origin, self.destination):
            key(value)
        if self.replaces:
            key(self.replaces)
        if (
            self.origin == self.destination
            or self.id == self.replaces
            or not isinstance(self.name, str)
            or self.name != self.name.strip()
            or len(self.name) > 80
            or any(ord(c) < 32 or c in "<>" for c in self.name)
            or type(self.bidirectional) is not bool
            or (
                self.distance_m is not None
                and (
                    type(self.distance_m) is not int
                    or not 1 <= self.distance_m <= MAX_ROUTE_DISTANCE_M
                )
            )
        ):
            raise ValueError("Неверное направление или расстояние маршрута в метрах.")

    def connects(self, origin, destination):
        return (self.origin, self.destination) == (origin, destination) or (
            self.bidirectional and (self.destination, self.origin) == (origin, destination)
        )

    def to_dict(self):
        value = asdict(self)
        if not self.name:
            value.pop("name")
        return value


@dataclass(frozen=True)
class Travel:
    route_id: str
    origin: str
    destination: str

    def __post_init__(self):
        for value in (self.route_id, self.origin, self.destination):
            key(value)


@dataclass(frozen=True)
class Journey:
    route_id: str
    origin: str
    destination: str
    departed: int
    arrives: int

    def __post_init__(self):
        for value in (self.route_id, self.origin, self.destination):
            key(value)
        if (
            self.origin == self.destination
            or type(self.departed) is not int
            or type(self.arrives) is not int
            or not 0 <= self.departed < self.arrives
        ):
            raise ValueError("Неверные границы поездки NPC.")


@dataclass(frozen=True)
class RouteSplit:
    route_id: str
    place: str
    distance_m: int
    first_id: str
    second_id: str

    def __post_init__(self):
        for value in (self.route_id, self.place, self.first_id, self.second_id):
            key(value)
        if self.first_id == self.second_id or type(self.distance_m) is not int:
            raise ValueError("Неверное разделение маршрута.")


@dataclass(frozen=True)
class Survey:
    place: str
    turn: int
    children: tuple[str, ...]

    def __post_init__(self):
        key(self.place)
        if (
            type(self.turn) is not int
            or self.turn < 1
            or len(set(self.children)) != len(self.children)
        ):
            raise ValueError("Неверная запись обследования.")
        for child in self.children:
            key(child)


@dataclass(frozen=True)
class Position:
    place: str
    frame: str
    x_m: int
    y_m: int
    z_m: int
    tolerance_m: int = 0
    size_m: tuple[int, int, int] | None = None

    def __post_init__(self):
        key(self.place)
        key(self.frame)
        if (
            self.place == self.frame
            or any(
                type(value) is not int or abs(value) > 20_000_000
                for value in (self.x_m, self.y_m, self.z_m)
            )
            or type(self.tolerance_m) is not int
            or not 0 <= self.tolerance_m <= 20_000_000
        ):
            raise ValueError("Координаты и допуск должны быть указаны в целых метрах.")
        size = self.size_m
        if size is not None:
            if (
                not isinstance(size, (list, tuple))
                or len(size) != 3
                or any(type(value) is not int or not 1 <= value <= 20_000_000 for value in size)
            ):
                raise ValueError("Размер места требует длину, ширину и высоту в метрах.")
            object.__setattr__(self, "size_m", tuple(size))


@dataclass(frozen=True)
class SpatialMap:
    routes: tuple[Route, ...] = ()
    trail: tuple[Travel, ...] = ()
    surveys: tuple[Survey, ...] = ()
    positions: tuple[Position, ...] = ()
    timed_travel: bool = False

    @property
    def active(self):
        superseded = {r.replaces for r in self.routes if r.replaces}
        return tuple(r for r in self.routes if r.id not in superseded)

    def validate(self, places, current):
        if type(self.timed_travel) is not bool:
            raise ValueError("Неизвестная политика времени поездок.")
        if len(self.routes) > 400 or len(self.trail) > 6 or len(self.surveys) > 40:
            raise ValueError("Слишком большой граф маршрутов.")
        if len({s.place for s in self.surveys}) != len(self.surveys) or any(
            not {s.place, *s.children} <= places for s in self.surveys
        ):
            raise ValueError("Запись обследования не соответствует территориям.")
        by_id = {}
        split = {}
        for route in self.routes:
            if route.id in by_id or not {route.origin, route.destination} <= places:
                raise ValueError("Повтор или неизвестная территория маршрута.")
            if route.replaces:
                if route.replaces not in by_id:
                    raise ValueError("Исходный маршрут отсутствует.")
                split.setdefault(route.replaces, []).append(route)
            by_id[route.id] = route
        for source, parts in split.items():
            old = by_id[source]
            if len(parts) != 2 or any(
                p.bidirectional != old.bidirectional or p.distance_m is None for p in parts
            ):
                raise ValueError("Части маршрута противоречат исходному маршруту.")
            first, second = parts
            if not (
                first.origin == old.origin
                and second.destination == old.destination
                and first.destination == second.origin
                and first.distance_m + second.distance_m == old.distance_m
            ):
                raise ValueError("Разделение не сохраняет географию исходного маршрута.")
        directed = {}
        for route in self.active:
            pair = (route.origin, route.destination)
            directions = {pair, pair[::-1]} if route.bidirectional else {pair}
            for direction in directions:
                names = directed.setdefault(direction, set())
                name = route.name.casefold()
                if names and (not name or "" in names or name in names):
                    raise ValueError("Параллельные пути требуют разных названий.")
                names.add(name)
        for travel in self.trail:
            route = by_id.get(travel.route_id)
            if route is None or not route.connects(travel.origin, travel.destination):
                raise ValueError("Перемещение не соответствует сохранённому пути.")
        if self.trail and (
            self.trail[-1].destination != current
            or any(
                a.destination != b.origin for a, b in zip(self.trail, self.trail[1:], strict=False)
            )
        ):
            raise ValueError("Последовательность перемещений нарушена.")
        if self.positions:
            self.validate_positions(places)

    def validate_positions(self, places):
        positions = {position.place: position for position in self.positions}
        if len(positions) != len(self.positions) or any(
            not {p.place, p.frame} <= places for p in self.positions
        ):
            raise ValueError("Указаны повторные координаты или неизвестная система отсчёта.")
        anchors = {position.frame for position in self.positions}
        absolute = {frame: (frame, 0, 0, 0, 0) for frame in anchors - positions.keys()}
        for place in positions:
            chain, visited = [], set()
            cursor = place
            while cursor not in absolute:
                if cursor in visited:
                    raise ValueError("Цикл между системами координат.")
                visited.add(cursor)
                position = positions[cursor]
                chain.append(position)
                cursor = position.frame
            for position in reversed(chain):
                root, x, y, z, error = absolute[position.frame]
                absolute[position.place] = (
                    root,
                    x + position.x_m,
                    y + position.y_m,
                    z + position.z_m,
                    error + position.tolerance_m,
                )
        for route in self.routes:
            origin, destination = absolute.get(route.origin), absolute.get(route.destination)
            if (
                route.distance_m is None
                or not origin
                or not destination
                or origin[0] != destination[0]
            ):
                continue
            direct_squared = sum(
                (a - b) ** 2 for a, b in zip(origin[1:4], destination[1:4], strict=True)
            )
            reachable_distance = route.distance_m + origin[4] + destination[4]
            if direct_squared > reachable_distance**2:
                raise ValueError("Подтверждённый маршрут короче прямого расстояния.")

    def split(self, operation):
        route = next((r for r in self.active if r.id == operation.route_id), None)
        if (
            route is None
            or route.distance_m is None
            or operation.place in {route.origin, route.destination}
            or not 0 < operation.distance_m < route.distance_m
        ):
            raise ValueError("Точка должна лежать внутри подтверждённого маршрута.")
        segments = (
            Route(
                operation.first_id,
                route.origin,
                operation.place,
                operation.distance_m,
                route.bidirectional,
                route.id,
                route.name,
            ),
            Route(
                operation.second_id,
                operation.place,
                route.destination,
                route.distance_m - operation.distance_m,
                route.bidirectional,
                route.id,
                route.name,
            ),
        )
        return replace(self, routes=self.routes + segments)

    def to_dict(self):
        value = asdict(self)
        value["routes"] = tuple(route.to_dict() for route in self.routes)
        if not self.positions:
            value.pop("positions")
        if not self.timed_travel:
            value.pop("timed_travel")
        return value

    @classmethod
    def from_dict(cls, raw):
        required = {"routes", "trail"}
        optional = {"surveys", "positions", "timed_travel"}
        if not isinstance(raw, dict) or not required <= raw.keys() <= required | optional:
            raise ValueError("Неверный снимок графа.")
        return cls(
            tuple(Route(**r) for r in raw["routes"]),
            tuple(Travel(**t) for t in raw["trail"]),
            tuple(
                Survey(**(s | {"children": tuple(s["children"])})) for s in raw.get("surveys", ())
            ),
            tuple(Position(**p) for p in raw.get("positions", ())),
            raw.get("timed_travel", False),
        )


def committed_travels(turn):
    if turn.interaction and turn.interaction.after.spatial is not None:
        return turn.interaction.after.spatial.trail
    if not turn.gameplay:
        return ()
    return tuple(
        Travel(event["route_id"], event["origin"], event["destination"])
        for event in turn.gameplay.get("result", {}).get("battle_events", ())
        if event["kind"] == "travel" and "route_id" in event
    )
