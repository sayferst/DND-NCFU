"""Validated, resumable world generation for the V2 account profile."""

from dataclasses import replace

from rpg_vkr.domain.campaign import plain
from rpg_vkr.domain.interactions import Place, identifier
from rpg_vkr.domain.spatial import Position, Route, SpatialMap

REVISION = 1
STAGE_ATTEMPTS = 2
STAGES = (
    "Проверка анкет",
    "Законы и история мира",
    "География мира",
    "Государства и фракции",
    "Население, ресурсы и экономика",
    "Конфликты и сюжетные зацепки",
    "Стартовый регион и маршруты",
    "Начальная сцена",
    "Проверка и сохранение мира",
)
PLACE_SCHEMA = '{"id":"land","name":"Название","parent":"","description":"Описание"}'
ROUTE_SCHEMA = (
    '{"id":"path","origin":"land","destination":"coast","distance_m":null,"bidirectional":true}'
)
GEOMETRY_GUIDE = (
    ' Допустимо добавить positions:[{"place":"coast","frame":"land","x_m":200,'
    '"y_m":0,"z_m":0,"tolerance_m":50,"size_m":[20,30,5]}]. '
    "position задаёт смещение в метрах относительно существующего места-начала отсчёта. "
    "Размер необязателен. Приблизительным координатам укажи допуск. "
    "Прямое расстояние с учётом допуска не должно превышать длину проложенного пути."
    " Если два пути соединяют те же места, дай каждому уникальное краткое поле name."
)
SCHEMAS = {
    2: '{"title":"Название мира","laws":["Закон"],"history":["Событие"]}',
    3: '{"places":[' + PLACE_SCHEMA + '],"routes":[' + ROUTE_SCHEMA + "]}",
    4: (
        '{"factions":[{"id":"guild","name":"Имя","territory":"land","goal":"Цель"}],'
        '"relations":[{"source":"guild","target":"council","kind":"rivalry"}]}'
    ),
    5: (
        '{"economy":[{"territory":"land","inhabitants":"Кто живёт",'
        '"livelihood":"Чем живут","resources":["Ресурс"]}]}'
    ),
    6: (
        '{"conflicts":[{"id":"dispute","factions":["guild","council"],'
        '"territory":"land","cause":"Причина","developments":["Возможное развитие"]}],'
        '"hooks":["Зацепка"],"private_plot":"Замысел"}'
    ),
    7: (
        '{"territory":"land","start":"harbor","places":['
        + PLACE_SCHEMA
        + '],"routes":['
        + ROUTE_SCHEMA
        + "]}"
    ),
    8: (
        '{"opening":"Вступление","definitions":[{"id":"innkeeper_type","name":"Имя",'
        '"kind":"actor","categories":["npcs"],"properties":{"hp_max":10,'
        '"class":"merchant","appearance":"Внешность","goals":["Цель"]}}],'
        '"entities":[{"id":"innkeeper","definition_id":"innkeeper_type",'
        '"parent_id":"harbor","state":{"hp":10,"gold_cp":100}}]}'
    ),
}
RULES = {
    2: "До шести законов и шести событий. Учти магию, эпоху, технологии и прошлое героя.",
    3: (
        "От двух до восьми территорий, связанных маршрутами, одна корневая территория. "
        "Вложенность и маршруты независимы. Дистанция в целых метрах или null, если неизвестна."
    ),
    4: (
        "От двух до восьми фракций на известных территориях. "
        "Типы связей alliance, rivalry, trade, neutral. Ссылайся на созданные ID фракций."
    ),
    5: "По одной записи для каждой территории. Укажи занятия, население и доступные ресурсы.",
    6: (
        "От одного до четырёх конфликтов. Для каждого укажи минимум две стороны "
        "и два-три возможных развития. Учти прошлое героя, оставь ему свободу действий."
    ),
    7: (
        "Выбери одну существующую глобальную территорию. От двух до восьми новых мест, "
        "одно корневое. Не повторяй глобальные ID. Из start должны быть доступны все местные "
        "места. Для маршрутов укажи целые метры или null для неизвестного расстояния."
    ),
    8: (
        "Первая сцена происходит в start. Напиши вступление на русском и создай хотя бы одного "
        "NPC в start. Добавляй только необходимые предметы и NPC. Для существующих вещей можно "
        "использовать type_bandage/type_book/type_torch/type_blanket/type_apple. Для товара укажи "
        "price_cp, 100 медных составляют золотую. Латинские ID должны быть уникальны. "
        "Сведения из private_plot скрыты от героя. Действия героя решает игрок."
    ),
}


def output_schema(step):
    """Constrain model syntax while the engine checks references and game rules."""
    text = {"type": "string"}
    identifier_schema = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,63}$"}
    integer = {"type": "integer"}

    def record(required, optional=None):
        return {
            "type": "object",
            "properties": required | (optional or {}),
            "required": list(required),
            "additionalProperties": False,
        }

    def array(entries, minimum, maximum):
        return {"type": "array", "items": entries, "minItems": minimum, "maxItems": maximum}

    place = record({"id": identifier_schema, "name": text, "parent": text, "description": text})
    route = record(
        {
            "id": identifier_schema,
            "origin": identifier_schema,
            "destination": identifier_schema,
            "distance_m": {"anyOf": [integer, {"type": "null"}]},
            "bidirectional": {"type": "boolean"},
        },
        {"name": text},
    )
    position = record(
        {
            "place": identifier_schema,
            "frame": identifier_schema,
            "x_m": integer,
            "y_m": integer,
            "z_m": integer,
        },
        {"tolerance_m": integer, "size_m": array(integer, 3, 3)},
    )
    geography_fields = {"places": array(place, 2, 8), "routes": array(route, 1, 24)}
    coordinates = {"positions": array(position, 0, 8)}
    faction = record(
        {"id": identifier_schema, "name": text, "territory": identifier_schema, "goal": text}
    )
    relation = record(
        {
            "source": identifier_schema,
            "target": identifier_schema,
            "kind": {"type": "string", "enum": ["alliance", "rivalry", "trade", "neutral"]},
        }
    )
    economy = record(
        {
            "territory": identifier_schema,
            "inhabitants": text,
            "livelihood": text,
            "resources": array(text, 1, 6),
        }
    )
    conflict = record(
        {
            "id": identifier_schema,
            "factions": array(identifier_schema, 2, 5),
            "territory": identifier_schema,
            "cause": text,
            "developments": array(text, 2, 3),
        }
    )
    catalog_record = {"type": "object", "additionalProperties": True}
    return {
        2: record({"title": text, "laws": array(text, 1, 6), "history": array(text, 1, 6)}),
        3: record(geography_fields, coordinates),
        4: record({"factions": array(faction, 2, 8), "relations": array(relation, 1, 20)}),
        5: record({"economy": array(economy, 2, 8)}),
        6: record(
            {"conflicts": array(conflict, 1, 4), "hooks": array(text, 1, 6), "private_plot": text}
        ),
        7: record(
            geography_fields | {"territory": identifier_schema, "start": identifier_schema},
            coordinates,
        ),
        8: record(
            {
                "opening": text,
                "definitions": array(catalog_record, 0, 30),
                "entities": array(catalog_record, 1, 60),
            }
        ),
    }[step]


def profile(session):
    campaign = session.campaign
    class_id = (
        session.gameplay["identity"]["class_id"]
        if getattr(session, "is_unified", False)
        else session.progress.class_id
    )
    return {
        "hero": plain(session.character.name, 100),
        "class": plain(class_id, 80),
        "hero_description": plain(campaign.raw_player_description, 6000, empty=True),
        "world_brief": plain(campaign.world_brief, 3000, empty=True),
        "variation": campaign.world_id,
    }


def fields(value, keys, *, optional=""):
    required = set(keys.split())
    allowed = required | set(optional.split())
    if not isinstance(value, dict) or not required <= value.keys() <= allowed:
        raise ValueError("Этап вернул неожиданные поля.")


def items(value, minimum, maximum):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError("Этап вернул неверное число элементов.")
    return value


def texts(value, minimum, maximum, limit):
    for text in items(value, minimum, maximum):
        plain(text, limit)


def reference(value, ids):
    identifier(value)
    if value not in ids:
        raise ValueError("Этап ссылается на неизвестную сущность.")


def indexed(rows, keys, minimum, maximum):
    ids = set()
    for row in items(rows, minimum, maximum):
        fields(row, keys)
        identifier(row["id"])
        if row["id"] in ids:
            raise ValueError("Этап повторяет идентификатор сущности.")
        ids.add(row["id"])
    return ids


def geography(value, *, local):
    places = value["places"]
    ids = indexed(places, "id name parent description", 2, 8)
    paths = {row["id"]: row["parent"] for row in places}
    for row in places:
        plain(row["description"], 400)
        Place(**row, anchor="gate")
        if row["id"] in {"gate", "hero"} or not isinstance(row["parent"], str):
            raise ValueError("Зарезервированный идентификатор или неверное подчинение места.")
        visited = set()
        cursor = row["id"]
        while paths[cursor]:
            visited.add(cursor)
            cursor = paths[cursor]
            reference(cursor, ids)
            if cursor in visited:
                raise ValueError("Цикл во вложенности мест.")
    roots = [key for key, parent in paths.items() if not parent]
    if len(roots) != 1:
        raise ValueError("Нужно ровно одно корневое место.")
    start = value["start"] if local else roots[0]
    reference(start, ids)
    routes = []
    for row in items(value["routes"], 1, 24):
        fields(row, "id origin destination distance_m bidirectional", optional="name")
        routes.append(Route(**row))
    positions = tuple(Position(**row) for row in items(value.get("positions", []), 0, len(ids)))
    SpatialMap(tuple(routes), positions=positions).validate(ids, start)
    reachable = {start}
    for _ in ids:
        for route in routes:
            if route.origin in reachable:
                reachable.add(route.destination)
            if (route.bidirectional or not local) and route.destination in reachable:
                reachable.add(route.origin)
    if reachable != ids:
        raise ValueError("Некоторые места недоступны по маршрутам.")


def validate_stage(step, value, prior, session=None):
    """Check a single result against the preceding approved stages."""
    if step == 1:
        if value != profile(session):
            raise ValueError("Контрольная точка относится к другой анкете.")
        return
    if step == 2:
        fields(value, "title laws history")
        plain(value["title"], 100)
        texts(value["laws"], 1, 6, 240)
        texts(value["history"], 1, 6, 240)
        return
    if step == 3:
        fields(value, "places routes", optional="positions")
        geography(value, local=False)
        return
    territories = {row["id"] for row in prior[2]["places"]}
    if step == 4:
        fields(value, "factions relations")
        factions = indexed(value["factions"], "id name territory goal", 2, 8)
        for row in value["factions"]:
            plain(row["name"], 80)
            plain(row["goal"], 300)
            reference(row["territory"], territories)
        pairs = set()
        for row in items(value["relations"], 1, 20):
            fields(row, "source target kind")
            source, target = row["source"], row["target"]
            reference(source, factions)
            reference(target, factions)
            pair = tuple(sorted((source, target)))
            if (
                source == target
                or pair in pairs
                or row["kind"] not in ("alliance", "rivalry", "trade", "neutral")
            ):
                raise ValueError("Неверная или повторная связь фракций.")
            pairs.add(pair)
    elif step == 5:
        fields(value, "economy")
        included = set()
        for row in items(value["economy"], len(territories), len(territories)):
            fields(row, "territory inhabitants livelihood resources")
            reference(row["territory"], territories)
            included.add(row["territory"])
            plain(row["inhabitants"], 200)
            plain(row["livelihood"], 250)
            texts(row["resources"], 1, 6, 80)
        if included != territories:
            raise ValueError("Нужна отдельная запись экономики для каждой территории.")
    elif step == 6:
        fields(value, "conflicts hooks private_plot")
        indexed(value["conflicts"], "id factions territory cause developments", 1, 4)
        factions = {row["id"] for row in prior[3]["factions"]}
        for row in value["conflicts"]:
            reference(row["territory"], territories)
            for side in items(row["factions"], 2, 5):
                reference(side, factions)
            if len(set(row["factions"])) != len(row["factions"]):
                raise ValueError("Сторона конфликта повторяется.")
            plain(row["cause"], 400)
            texts(row["developments"], 2, 3, 250)
        texts(value["hooks"], 1, 6, 500)
        plain(value["private_plot"], 3500)
    elif step == 7:
        fields(value, "territory start places routes", optional="positions")
        reference(value["territory"], territories)
        geography(value, local=True)
        if territories.intersection(row["id"] for row in value["places"]):
            raise ValueError("Местный идентификатор совпадает с глобальным.")
    elif step == 8:
        assemble_seed(session, prior, value)
    else:
        raise ValueError("Неизвестный этап генерации.")


def validate_canon(canon):
    fields(canon, "revision stages")
    if type(canon["revision"]) is not int or canon["revision"] != REVISION:
        raise ValueError("Неизвестная редакция канона.")
    stages = items(canon["stages"], 6, 6)
    for step, value in enumerate(stages, start=2):
        validate_stage(step, value, [None, *stages])


def assemble_seed(session, prior, last):
    from rpg_vkr.domain.adventure import build_world

    fields(last, "model scene")
    scene = last["scene"]
    fields(scene, "opening definitions entities")
    items(scene["definitions"], 0, 30)
    items(scene["entities"], 1, 60)
    region, plot = prior[6], prior[5]
    seed = build_world(
        scene
        | {key: region[key] for key in ("start", "places", "routes", "positions") if key in region}
        | {key: plot[key] for key in ("private_plot", "hooks")}
        | {"title": prior[1]["title"]},
        session,
        last["model"],
        spatial=True,
    )
    if not any(actor.place == seed.scene.current for actor in seed.scene.actors):
        raise ValueError("В начальной локации нужен собеседник.")
    return replace(seed, version=3, canon={"revision": REVISION, "stages": list(prior[1:7])})
