"""Versioned routes independent of geographic containment."""

import re
from dataclasses import asdict, dataclass, replace

KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")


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

    def __post_init__(self):
        for value in (self.id, self.origin, self.destination):
            key(value)
        if self.replaces:
            key(self.replaces)
        if (
            self.origin == self.destination
            or self.id == self.replaces
            or type(self.bidirectional) is not bool
            or (
                self.distance_m is not None
                and (type(self.distance_m) is not int or not 1 <= self.distance_m <= 20_000_000)
            )
        ):
            raise ValueError("Неверное направление или расстояние маршрута в метрах.")

    def connects(self, origin, destination):
        return (self.origin, self.destination) == (origin, destination) or (
            self.bidirectional and (self.destination, self.origin) == (origin, destination)
        )


@dataclass(frozen=True)
class Travel:
    route_id: str
    origin: str
    destination: str

    def __post_init__(self):
        for value in (self.route_id, self.origin, self.destination):
            key(value)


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
class SpatialMap:
    routes: tuple[Route, ...] = ()
    trail: tuple[Travel, ...] = ()
    surveys: tuple[Survey, ...] = ()

    @property
    def active(self):
        superseded = {r.replaces for r in self.routes if r.replaces}
        return tuple(r for r in self.routes if r.id not in superseded)

    def validate(self, places, current):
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
        directed = set()
        for route in self.active:
            pair = (route.origin, route.destination)
            directions = {pair, pair[::-1]} if route.bidirectional else {pair}
            if directions & directed:
                raise ValueError("Дублируется направление между территориями.")
            directed.update(directions)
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
            ),
            Route(
                operation.second_id,
                operation.place,
                route.destination,
                route.distance_m - operation.distance_m,
                route.bidirectional,
                route.id,
            ),
        )
        return replace(self, routes=self.routes + segments)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, raw):
        if not isinstance(raw, dict) or raw.keys() not in (
            {"routes", "trail"},
            {"routes", "trail", "surveys"},
        ):
            raise ValueError("Неверный снимок графа.")
        return cls(
            tuple(Route(**r) for r in raw["routes"]),
            tuple(Travel(**t) for t in raw["trail"]),
            tuple(
                Survey(**(s | {"children": tuple(s["children"])})) for s in raw.get("surveys", ())
            ),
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
