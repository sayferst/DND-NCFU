"""Generic possessions, containers and adjacent places, changed by checked transactions."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace

from rpg_vkr.domain.character import AbilityCheck, resolve_ability_check
from rpg_vkr.domain.combat import ACTORS
from rpg_vkr.domain.dice import D20Roll
from rpg_vkr.domain.spatial import Journey, Position, Route, RouteSplit, SpatialMap, Survey, Travel
from rpg_vkr.domain.world import LOCATIONS


class PlanConfirmationRequired(ValueError):
    """Unfamiliar wording can be confirmed instead of requiring a fixed command."""


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value):
        raise ValueError("Неверный идентификатор объекта мира.")


def label(value, limit=240):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or any(ord(c) < 32 for c in value)
        or re.search(r"[<>]|https?://", value)
    ):
        raise ValueError("Неверное описание объекта мира.")


@dataclass(frozen=True)
class Place:
    id: str
    name: str
    parent: str
    anchor: str
    description: str = ""

    def __post_init__(self):
        identifier(self.id)
        label(self.name, 80)
        if self.anchor not in LOCATIONS or (self.parent and self.parent == self.id):
            raise ValueError("Неверная связь мест.")
        if self.parent:
            identifier(self.parent)
        if self.description:
            label(self.description, 400)


@dataclass(frozen=True)
class Thing:
    id: str
    name: str
    holder: str
    owner: str
    quantity: int
    container: bool = False
    resource: str = ""

    def __post_init__(self):
        for value in (self.id, self.holder):
            identifier(value)
        if self.owner:
            identifier(self.owner)
        label(self.name, 80)
        if type(self.quantity) is not int or not 1 <= self.quantity <= 1000000:
            raise ValueError("Неверное количество предметов.")
        if type(self.container) is not bool or (self.container and self.quantity != 1):
            raise ValueError("Неверный контейнер.")
        if self.resource not in {"", "gold", "bandages"} or self.resource and self.container:
            raise ValueError("Неверный ресурс предмета.")


@dataclass(frozen=True)
class ActorRef:
    id: str
    name: str
    place: str
    journey: Journey | None = None

    def __post_init__(self):
        identifier(self.id)
        identifier(self.place)
        label(self.name, 100)
        if self.journey is not None and (
            not isinstance(self.journey, Journey) or self.journey.origin != self.place
        ):
            raise ValueError("Последнее место NPC не совпадает с началом поездки.")

    def present_at(self, place):
        return self.journey is None and self.place == place

    def to_dict(self):
        value = asdict(self)
        if self.journey is None:
            value.pop("journey")
        return value

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise ValueError("Неверный снимок местоположения NPC.")
        if "journey" in value:
            value = value | {"journey": Journey(**value["journey"])}
        return cls(**value)


@dataclass(frozen=True)
class InteractiveWorld:
    current: str
    places: tuple[Place, ...]
    things: tuple[Thing, ...]
    version: str = "interactive-world-1"
    actors: tuple[ActorRef, ...] = ()
    spatial: SpatialMap | None = None

    @property
    def actor_refs(self):
        return (
            self.actors
            if self.version in {"interactive-world-2", "interactive-world-3", "interactive-world-4"}
            else tuple(ActorRef(key, spec[0], spec[1]) for key, spec in ACTORS.items())
        )

    def __post_init__(self):
        if (
            self.version
            not in {
                "interactive-world-1",
                "interactive-world-2",
                "interactive-world-3",
                "interactive-world-4",
            }
            or not (1 if self.version == "interactive-world-4" else 3) <= len(self.places) <= 40
            or len(self.things) > (80 if self.version == "interactive-world-1" else 2000)
        ):
            raise ValueError("Мир превышает поддерживаемые пределы.")
        places = {p.id: p for p in self.places}
        if self.spatial is not None:
            if self.version != "interactive-world-4":
                raise ValueError("Граф требует современный формат мира.")
            names = {(p.parent, " ".join(p.name.casefold().split())) for p in self.places}
            if len(names) != len(self.places):
                raise ValueError("В одной территории уже есть место с таким названием.")
            self.spatial.validate(set(places), self.current)
        things = {t.id: t for t in self.things}
        actors = {a.id: a for a in self.actor_refs}
        if len(actors) != len(self.actor_refs) or any(
            a.place not in places for a in actors.values()
        ):
            raise ValueError("Неверное размещение существ.")
        journeys = [a.journey for a in actors.values() if a.journey is not None]
        if journeys:
            routes = (
                {r.id: r for r in self.spatial.routes}
                if self.spatial and self.spatial.timed_travel
                else {}
            )
            if any(
                journey.route_id not in routes
                or not routes[journey.route_id].connects(journey.origin, journey.destination)
                for journey in journeys
            ):
                raise ValueError("Поездка NPC не соответствует сохранённому маршруту.")
        if len(places) != len(self.places) or len(things) != len(self.things):
            raise ValueError("Повторный идентификатор объекта.")
        if set(places) & (set(things) | set(actors) | {"hero"}) or set(things) & (
            set(actors) | {"hero"}
        ):
            raise ValueError("Пересечение идентификаторов мира.")
        if self.current not in places or (
            self.version != "interactive-world-4" and not set(LOCATIONS) <= set(places)
        ):
            raise ValueError("Неизвестное текущее место.")
        for p in self.places:
            seen, cursor = set(), p
            while cursor.parent:
                if cursor.id in seen or cursor.parent not in places:
                    raise ValueError("Цикл или отсутствующее место.")
                seen.add(cursor.id)
                cursor = places[cursor.parent]
        for thing in self.things:
            if thing.resource and self.version not in {
                "interactive-world-3",
                "interactive-world-4",
            }:
                raise ValueError("Физические ресурсы требуют новую версию мира.")
            if self.version == "interactive-world-1" and thing.quantity > 100:
                raise ValueError("Количество превышает предел старой версии мира.")
            cursor, seen = thing, set()
            while cursor.holder in things:
                if cursor.id in seen or not things[cursor.holder].container:
                    raise ValueError("Цикл или неверный контейнер.")
                seen.add(cursor.id)
                cursor = things[cursor.holder]
            if cursor.holder not in {*places, *actors, "hero"} or thing.owner not in {
                *actors,
                "hero",
                *(set() if self.version == "interactive-world-1" else {""}),
            }:
                raise ValueError("Неизвестный держатель или собственник.")

    @classmethod
    def initial(cls, location):
        return cls(
            location,
            (
                Place("gate", LOCATIONS["gate"], "", "gate"),
                Place("road", LOCATIONS["road"], "gate", "road"),
                Place("market", LOCATIONS["market"], "gate", "market"),
            ),
            (
                Thing("produce_basket", "Плетёная корзина", "villager", "villager", 1, True),
                Thing("apples", "Яблоки", "produce_basket", "villager", 12),
            ),
        )

    def place(self, id=None):
        return next(p for p in self.places if p.id == (id or self.current))

    def root_holder(self, thing):
        things = {t.id: t for t in self.things}
        while thing.holder in things:
            thing = things[thing.holder]
        return thing.holder

    def here(self, thing):
        holder = self.root_holder(thing)
        return (
            holder == "hero"
            or holder == self.current
            or any(a.id == holder and a.present_at(self.current) for a in self.actor_refs)
        )

    def carried(self):
        return tuple(t for t in self.things if self.root_holder(t) == "hero")

    def inventory(self):
        items = self.carried()
        return "; ".join(f"{t.name} ×{t.quantity}" for t in items) or "нет дополнительных предметов"

    def neighbors(self, origin=None):
        place = self.place(origin)
        if self.spatial is None:
            return sorted(p.id for p in self.places if p.parent == place.id or place.parent == p.id)
        return sorted(
            {
                r.destination if r.origin == place.id else r.origin
                for r in self.spatial.active
                if r.origin == place.id or (r.bidirectional and r.destination == place.id)
            }
        )

    def move_to(self, destination, *, append=False, route_id=""):
        if not isinstance(route_id, str):
            raise ValueError("Неверный путь перехода.")
        if destination == self.current:
            if route_id:
                raise ValueError("Маршрут должен вести в другое место.")
            return self
        if destination not in self.neighbors():
            raise ValueError("Нужен связный путь: нельзя перескочить через неизвестное место.")
        if self.spatial is None:
            if route_id:
                raise ValueError("Путь по ID доступен в пространственном мире.")
            return replace(self, current=destination)
        candidates = [
            route for route in self.spatial.active if route.connects(self.current, destination)
        ]
        if route_id:
            candidates = [route for route in candidates if route.id == route_id]
        if not candidates:
            raise ValueError("Указанный путь сюда не ведёт или больше недоступен.")
        if len(candidates) > 1:
            raise ValueError(
                "Уточните путь: " + ", ".join(route.name for route in candidates) + "."
            )
        route = candidates[0]
        trail = self.spatial.trail if append else ()
        return replace(
            self,
            current=destination,
            spatial=replace(
                self.spatial, trail=trail + (Travel(route.id, self.current, destination),)
            ),
        )

    def with_discovered_places(self, new_places, split=None, positions=(), *, constructed=False):
        graph = self.spatial
        if (split is not None or positions) and graph is None:
            raise ValueError("Разделение и координаты требуют пространственного мира.")
        if graph is not None:
            surveyed = {s.place for s in graph.surveys}
            if not constructed and any(p.parent in surveyed for p in new_places):
                raise ValueError("Обследованная территория не допускает заднего числа.")
            edges = tuple(
                Route(
                    "route_" + hashlib.sha256(f"{p.parent}/{p.id}".encode()).hexdigest()[:24],
                    p.parent,
                    p.id,
                )
                for p in new_places
                if split is None or p.id != split.place
            )
            graph = replace(
                graph, routes=graph.routes + edges, trail=(), positions=graph.positions + positions
            )
            if split is not None:
                graph = graph.split(split)
        return replace(self, places=self.places + tuple(new_places), spatial=graph)

    def survey(self, turn_index):
        if self.spatial is None:
            raise ValueError("Обследование требует пространственного мира.")
        if any(row.place == self.current for row in self.spatial.surveys):
            return self
        children = tuple(sorted(p.id for p in self.places if p.parent == self.current))
        note = Survey(self.current, turn_index, children)
        return replace(self, spatial=replace(self.spatial, surveys=self.spatial.surveys + (note,)))

    def context(self):
        data = {
            "current": self.current,
            "place": asdict(self.place()),
            "places": [asdict(p) for p in self.places],
            "objects": [self.thing_dict(t) | {"available_here": self.here(t)} for t in self.things],
            "actors_here": [a.id for a in self.actor_refs if a.present_at(self.current)],
        }
        if self.spatial is not None:
            reachable = set(self.neighbors())
            data["routes_here"] = [
                route.to_dict()
                for route in self.spatial.active
                if any(route.connects(self.current, p) for p in reachable)
            ]
            data["survey_here"] = next(
                (asdict(note) for note in self.spatial.surveys if note.place == self.current),
                None,
            )
            if self.spatial.positions:
                data["positions"] = [asdict(position) for position in self.spatial.positions]
        return data

    def to_dict(self):
        value = asdict(self)
        value["things"] = [self.thing_dict(t) for t in self.things]
        if self.version == "interactive-world-1":
            value.pop("actors")
        else:
            value["actors"] = tuple(actor.to_dict() for actor in self.actors)
        if self.spatial is None:
            value.pop("spatial")
        else:
            value["spatial"] = self.spatial.to_dict()
        return value

    def thing_dict(self, thing):
        value = asdict(thing)
        if self.version not in {"interactive-world-3", "interactive-world-4"}:
            value.pop("resource")
        return value

    @classmethod
    def from_dict(cls, data):
        fields = set(cls.__dataclass_fields__) - {"spatial"}
        if isinstance(data, dict) and data.get("version") == "interactive-world-1":
            fields.discard("actors")
        if not isinstance(data, dict) or set(data) not in (fields, fields | {"spatial"}):
            raise ValueError("Неверное состояние предметов мира.")
        return cls(
            data["current"],
            tuple(Place(**p) for p in data["places"]),
            tuple(Thing(**t) for t in data["things"]),
            data["version"],
            tuple(ActorRef.from_dict(a) for a in data.get("actors", ())),
            SpatialMap.from_dict(data["spatial"]) if "spatial" in data else None,
        )


@dataclass(frozen=True)
class Step:
    op: str
    target: str
    quantity: int = 1
    destination: str = ""
    route_id: str = ""

    def __post_init__(self):
        if self.op not in {"take", "drop", "put", "give", "move", "look", "inventory", "survey"}:
            raise ValueError("Эта операция мира пока не поддержана.")
        if self.target:
            identifier(self.target)
        if self.destination:
            identifier(self.destination)
        if not isinstance(self.route_id, str):
            raise ValueError("Неверный путь перехода.")
        if self.route_id:
            identifier(self.route_id)
            if self.op != "move":
                raise ValueError("Путь можно указывать только для перехода.")
        if type(self.quantity) is not int or not 0 <= self.quantity <= 1000000:
            raise ValueError("Неверное количество в действии.")


@dataclass(frozen=True)
class WorldPlan:
    steps: tuple[Step, ...]
    places: tuple[Place, ...] = ()
    split_route: RouteSplit | None = None
    positions: tuple[Position, ...] = ()
    unresisting: tuple[str, ...] = ()

    def __post_init__(self):
        if any(not isinstance(actor, str) for actor in self.unresisting) or (
            tuple(sorted(set(self.unresisting))) != self.unresisting
        ):
            raise ValueError("Неверный список NPC без возможности сопротивляться.")
        for actor in self.unresisting:
            identifier(actor)
        if len(self.steps) > 6 or len(self.places) > 2:
            raise ValueError("Разделите длинную цепочку действий на несколько сообщений.")
        if self.places and not self.steps:
            raise ValueError("Новое место требует подтверждённого перехода.")
        new = {p.id for p in self.places}
        if self.split_route is not None and self.split_route.place not in new:
            raise ValueError("Разделение маршрута требует нового места.")
        if len(self.positions) > len(new) or any(
            p.place not in new or p.frame in new for p in self.positions
        ):
            raise ValueError("Координаты нового места требуют уже известную систему отсчёта.")

    def to_dict(self):
        data = asdict(self)
        for step in data["steps"]:
            if not step["route_id"]:
                step.pop("route_id")
        if self.split_route is None:
            data.pop("split_route")
        if not self.positions:
            data.pop("positions")
        if not self.unresisting:
            data.pop("unresisting")
        return data

    def prefix(self, count):
        steps = self.steps[:count]
        visited = {step.target for step in steps if step.op == "move"}
        return WorldPlan(
            steps,
            tuple(p for p in self.places if p.id in visited),
            self.split_route if self.split_route and self.split_route.place in visited else None,
            tuple(p for p in self.positions if p.place in visited),
            self.unresisting,
        )

    @classmethod
    def from_dict(cls, data):
        required = {"steps", "places"}
        optional = {"split_route", "positions", "unresisting"}
        if not isinstance(data, dict) or not required <= data.keys() <= required | optional:
            raise ValueError("Неверный план действий мира.")
        if not isinstance(data["steps"], (tuple, list)) or not isinstance(
            data["places"], (tuple, list)
        ):
            raise ValueError("Неверный список действий.")
        if not isinstance(data.get("unresisting", ()), (tuple, list)):
            raise ValueError("Неверный список NPC без возможности сопротивляться.")
        return cls(
            tuple(Step(**s) for s in data["steps"]),
            tuple(Place(**p) for p in data["places"]),
            RouteSplit(**data["split_route"]) if "split_route" in data else None,
            tuple(Position(**p) for p in data.get("positions", ())),
            tuple(data.get("unresisting", ())),
        )


def nonexecuting(text, roots=None):
    """Bind negation to an action, rather than banning every occurrence of 'не'."""
    from rpg_vkr.narrative.speech import unquoted

    value = unquoted(text).casefold().replace("ё", "е")
    value = re.sub(r"\b(?:ничего не говоря|не говоря ни слова)\b", "молча", value)
    if not value.strip():
        return True
    if re.match(r"\s*(?:если|можно ли|могу ли)\b", value):
        return True
    if re.match(r"\s*(?:я\s+)?(?:цитирую|говорю|сказал|спрашиваю)\b", value) and not re.search(
        r"\bи\s+(?:затем\s+)?(?:иду|пойду|беру|возьму|отдаю|ухожу|бегу|лечу|атакую)\b", value
    ):
        return True
    if "?" in text and not re.search(r"[.;]\s*(?:затем |потом )?", value):
        return True
    action = roots or (
        r"(?:брать|бер|взя|взять|возьм|забир|забер|идти|иду|пой|ухо|уй|бег|отда|даю|"
        r"брос|выки|клад|подним|прыга|уби|атак|леч|колд|переда|обследу)"
    )
    return bool(re.search(r"\bне\s+(?:(?:хочу|буду|собираюсь|стану)\s+)?" + action + r"\w*", value))


def bind_plan(text, plan, *, confirmed=False):
    from rpg_vkr.narrative.speech import unquoted

    value = re.sub(r"\b(?:ничего не говоря|не говоря ни слова)\b", "молча", unquoted(text))
    changes_world = any(s.op not in {"look", "inventory"} for s in plan.steps)
    if changes_world and nonexecuting(text):
        raise ValueError("Вопрос, отрицание или речь не подтверждают изменение мира.")
    if changes_world and re.search(r"\bесли\b", value) and not confirmed:
        raise PlanConfirmationRequired(
            "Условие не имеет отдельной проверяемой механики. "
            "Подтвердите выполнение показанных шагов с текущими ограничениями мира."
        )
    cues = {
        "take": r"бер|взя|взять|возьм|забир|забер|прихват|утащ|хват|крад|укра|содержим",
        "drop": r"брос|выбрас|выкин|выкид|остав|выки[нд]",
        "put": r"клад|кладу|лож|переклад|убира|помещ",
        "give": r"даю|отда|возвращ|верн|переда|вруча|дарю",
        "move": r"ид[ту]|пой[дт]|бег|убеж|ухож|уй[дт]|направ|дви[гж]|отправ|глуб|прочь|верн",
        "survey": r"обслед|тщательно\s+исслед",
    }
    for step in plan.steps:
        if step.op in cues and not re.search(cues[step.op], value) and not confirmed:
            raise PlanConfirmationRequired("Подтвердите, как мастер понял вашу формулировку.")


def requests_physical_change(text):
    """A guard against narrating a clear transfer/travel request without an executed plan."""
    from rpg_vkr.narrative.speech import unquoted

    value = re.sub(
        r"\b(?:ничего не говоря|не говоря ни слова)\b", "молча", unquoted(text).casefold()
    )
    if nonexecuting(text):
        return False
    return bool(
        re.search(
            r"\b(?:беру|взять|возьму|забира\w*|заберу|прихва\w*|утащ\w*|краду|украду|"
            r"выбрас\w*|выкид\w*|выкин\w*|выбро\w*|переклад\w*|переда\w*|отда\w*|"
            r"возвращаю\w*|возвращусь|вернусь|убег\w*|убеж\w*|ухожу|уйду|пойду|иду|"
            r"перехожу|направляюсь|отправл\w*)\b",
            value,
        )
    )


def covert_intention(text):
    """Map explicit attempts to the required operation without choosing the target."""
    from rpg_vkr.narrative.speech import unquoted

    value = unquoted(text).casefold().replace("ё", "е")
    choices = (
        ("steal", r"(?:украсть|украду|краду|ворую|похищаю)\w*", r"\S"),
        (
            "unlock",
            r"(?:взлом|взлам|вскры|отпер|отпира)\w*",
            r"\b(?:зам(?:ок|к\w*)|сундук\w*|ларец|ларц\w*|шкатул\w*)\b",
        ),
        ("follow", r"(?:слежу|следить|слежк|прослеж|прослед|выслед|выслеж)\w*", r"\bза\b"),
        (
            "sneak",
            r"(?:пробира|проник|прокрад|проскольз)\w*",
            r"\b(?:в|во|на|через|к|ко|за|мимо)\b",
        ),
    )
    for command, root, scope in choices:
        if (
            re.search(r"\b" + root, value)
            and re.search(scope, value)
            and not nonexecuting(text, root)
        ):
            return command
    return ""


def apply_plan(before, plan, *, check_succeeded=True, turn_index=1):
    """Pure, all-or-nothing validation. No object creation, money or free teleportation."""
    places = list(before.places)
    for new in plan.places:
        if any(p.id == new.id for p in places) or new.parent not in {p.id for p in places}:
            raise ValueError("Новое место должно примыкать к известному и иметь новый ID.")
        if new.anchor != next(p.anchor for p in places if p.id == new.parent):
            raise ValueError("Новое место не может менять регион скрытым переходом.")
        places.append(new)
    state = before.with_discovered_places(plan.places, plan.split_route, plan.positions)
    witnesses, messages, risky = set(), [], False
    stopped_state = stopped_messages = stopped_witnesses = None
    stopped_index = None
    witnesses_in_world = tuple(a for a in state.actor_refs if a.id not in plan.unresisting)
    for index, step in enumerate(plan.steps):
        current_things = {t.id: t for t in state.things}
        if step.op == "survey":
            if step.target not in ("", state.current):
                raise ValueError("Обследовать можно только текущее место.")
            state = state.survey(turn_index)
            children = [p.name for p in state.places if p.parent == state.current]
            messages.append(
                f"Обследовано: {state.place().name}. Подтверждённые места: "
                + (", ".join(children) if children else "нет")
                + "."
            )
            continue
        if step.op in {"look", "inventory"}:
            if step.op == "inventory":
                if step.target not in {"", "hero"}:
                    raise ValueError("Этот запрос не открывает чужой инвентарь.")
                messages.append(state.inventory())
            elif step.target:
                if step.target not in current_things or not state.here(current_things[step.target]):
                    raise ValueError("Нельзя осмотреть отсутствующий предмет.")
                item = current_things[step.target]
                contents = "; ".join(
                    f"{t.name} ×{t.quantity}" for t in state.things if t.holder == item.id
                )
                messages.append(
                    item.name
                    + (
                        ". Содержит: " + (contents or "пусто")
                        if item.container
                        else f" ×{item.quantity}"
                    )
                )
            else:
                messages.append(state.place().name)
            continue
        if step.op == "move":
            if step.target not in {p.id for p in state.places}:
                raise ValueError("Такое место ещё не зарегистрировано.")
            target = state.place(step.target)
            state = state.move_to(target.id, append=True, route_id=step.route_id)
            messages.append("Вы переместились: " + target.name + ".")
            continue
        if step.target not in current_things:
            raise ValueError("Такого предмета нет в известном состоянии мира.")
        item = current_things[step.target]
        quantity = item.quantity if step.quantity == 0 else step.quantity
        if not state.here(item) or quantity > item.quantity:
            raise ValueError("Предмет недоступен здесь или его меньше, чем указано.")
        held = state.root_holder(item)
        if step.op == "take":
            if item.holder == "hero":
                messages.append(item.name + " уже при вас.")
                continue
            guarded = any(a.id == held for a in witnesses_in_world) or any(
                a.id in {item.owner, "guard"} and a.present_at(state.current)
                for a in witnesses_in_world
            )
            if held != "hero" and item.owner and item.owner != "hero" and guarded:
                if not risky:
                    stopped_state, stopped_messages, stopped_index = state, tuple(messages), index
                    stopped_witnesses = tuple(
                        a.id for a in witnesses_in_world if a.present_at(state.current)
                    )
                risky = True
                witnesses.update(a.id for a in witnesses_in_world if a.present_at(state.current))
            destination = "hero"
        else:
            if held != "hero":
                raise ValueError("Нельзя выбросить или переложить предмет, которого у вас нет.")
            destination = state.current if step.op == "drop" else step.destination
            if step.op == "give" and (
                not any(
                    a.id == destination and a.present_at(state.current) for a in state.actor_refs
                )
            ):
                raise ValueError("Получателя здесь нет.")
            if step.op == "put" and (
                destination not in current_things
                or not current_things[destination].container
                or not state.here(current_things[destination])
                or destination == item.id
            ):
                raise ValueError("Контейнер недоступен или не подходит.")
        updated = list(state.things)
        updated.remove(item)
        moved = replace(item, holder=destination, quantity=quantity)
        if step.op == "give" and item.owner == "hero":
            moved = replace(moved, owner=destination)
        if quantity < item.quantity:
            updated.append(replace(item, quantity=item.quantity - quantity))
            moved = replace(moved, id=f"split_{turn_index}_{index}")
        updated.append(moved)
        state = replace(state, things=tuple(updated))
        verb = {
            "take": "Взято",
            "drop": "Оставлено на месте",
            "put": "Переложено",
            "give": "Передано",
        }[step.op]
        messages.append(f"{verb}: {item.name} ×{quantity}.")
    visited = {s.target for s in plan.steps if s.op == "move"}
    if any(p.id not in visited for p in plan.places):
        raise ValueError("Нельзя создавать места, к которым герой не направлялся.")
    if risky and not check_succeeded:
        if before.version == "interactive-world-4":
            visited_prefix = {s.target for s in plan.steps[:stopped_index] if s.op == "move"}
            keep = {old.id for old in before.places} | visited_prefix
            graph = stopped_state.spatial
            if graph is not None:
                graph = replace(
                    graph,
                    routes=tuple(r for r in graph.routes if {r.origin, r.destination} <= keep),
                    surveys=tuple(
                        replace(s, children=tuple(c for c in s.children if c in keep))
                        for s in graph.surveys
                        if s.place in keep
                    ),
                )
            state = replace(
                stopped_state,
                places=tuple(p for p in stopped_state.places if p.id in keep),
                spatial=graph,
            )
            witnesses = set(stopped_witnesses)
            messages = [
                *stopped_messages,
                (
                    "Завладеть чужим предметом не удалось. Предыдущие шаги выполнены; "
                    "последующие не выполнялись."
                ),
            ]
        else:
            state = before
            messages = [
                "Забрать чужой предмет и выполнить цепочку не удалось. Вещи остались на месте."
            ]
    return state, risky, tuple(sorted(witnesses)), tuple(messages)


@dataclass(frozen=True)
class Interaction:
    before: InteractiveWorld
    plan: WorldPlan
    after: InteractiveWorld
    witnesses: tuple[str, ...]
    summary: str
    roll: D20Roll | None = None
    check: AbilityCheck | None = None
    version: str = "interaction-homebrew-1"

    def to_dict(self):
        return asdict(self) | {
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "plan": self.plan.to_dict(),
        }

    @classmethod
    def restore(cls, data, dice, turn_index):
        if not isinstance(data, dict) or set(data) != set(cls.__dataclass_fields__):
            raise ValueError("Неверная запись изменения мира.")
        before, plan = InteractiveWorld.from_dict(data["before"]), WorldPlan.from_dict(data["plan"])
        roll = check = None
        if data["roll"] is not None:
            roll = dice.roll_d20()
            if asdict(roll) != data["roll"]:
                raise ValueError("Изменена последовательность кубиков мира.")
            check = resolve_ability_check("dexterity", data["check"]["score"], roll.value, 15)
            if asdict(check) != data["check"]:
                raise ValueError("Неверная проверка завладения предметом.")
        after, risky, witnesses, messages = apply_plan(
            before,
            plan,
            check_succeeded=check.succeeded if check else True,
            turn_index=turn_index,
        )
        if risky != (check is not None) or data["check"] is not None and check is None:
            raise ValueError("Не хватает проверки рискованного действия.")
        record = cls(
            before,
            plan,
            after,
            witnesses,
            "\n".join(messages),
            roll,
            check,
            "interaction-homebrew-2"
            if before.version == "interactive-world-4"
            else "interaction-homebrew-1",
        )
        if json.loads(json.dumps(record.to_dict())) != json.loads(json.dumps(data)):
            raise ValueError("Изменения мира не соответствуют проверенному плану.")
        return record
