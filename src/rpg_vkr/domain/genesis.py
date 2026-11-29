"""Validated, resumable world generation for the V2 account profile."""

from dataclasses import replace

from rpg_vkr.domain.campaign import plain
from rpg_vkr.domain.interactions import Place, identifier
from rpg_vkr.domain.spatial import MAX_ROUTE_DISTANCE_M, Position, Route, SpatialMap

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
SCHEMAS = {
    2: '{"title":"Название мира","laws":["Закон"],"history":["Событие"]}',
    3: (
        '{"center":{"name":"Название центра","description":"Описание"},'
        '"neighbors":[{"name":"Побережье","description":"Описание",'
        '"distance_m":20000,"bidirectional":true}]}'
    ),
    4: (
        '{"factions":[{"id":"guild","name":"Имя","territory":"land","goal":"Цель"}],'
        '"relations":[{"source":"guild","target":"council","kind":"rivalry"}]}'
    ),
    5: (
        '{"economy":[{"territory":"land","inhabitants":"Кто живёт",'
        '"livelihood":"Чем живут","resources":["Местный ресурс"],'
        '"imports":["Что ввозят"],"exports":["Что вывозят"]}]}'
    ),
    6: (
        '{"conflicts":[{"id":"dispute","factions":["guild","council"],'
        '"territory":"land","cause":"Причина","developments":["Возможное развитие"]}],'
        '"hooks":["Зацепка"],"private_plot":"Замысел"}'
    ),
    7: (
        '{"territory":"region_land","center":{"name":"Пристань","description":"Описание"},'
        '"neighbors":[{"name":"Переправа","description":"Описание",'
        '"distance_m":500,"bidirectional":true}]}'
    ),
    8: (
        '{"opening":"Вступление","resident":{"name":"Имя","appearance":"Внешность",'
        '"goal":"Цель","occupation":"Профессия","workplace":"site_1"},'
        '"objects":[{"name":"Фонарь","description":"Внешний вид","purpose":"Назначение"}]}'
    ),
}
RULES = {
    2: "До шести законов и шести событий. Учти магию, эпоху, технологии и прошлое героя.",
    3: (
        "Опиши центральную территорию и от одной до пяти соседних областей. "
        "У каждой области есть путь из центра. "
        "Дистанция от 1 до 20000000 целых метров или null, если неизвестна."
    ),
    4: (
        "От двух до восьми фракций на известных территориях. "
        "Типы связей alliance, rivalry, trade, neutral. Ссылайся на созданные ID фракций."
    ),
    5: (
        "По одной записи для каждой территории. Укажи население, занятия и местные ресурсы. "
        "В imports и exports отдельно укажи ввоз и вывоз, если они известны. "
        "Учитывай географию, установленные ограничения мира и связи между территориями."
    ),
    6: (
        "От одного до четырёх конфликтов. Для каждого укажи минимум две стороны "
        "и два-три возможных развития. Учти прошлое героя, оставь ему свободу действий."
    ),
    7: (
        "Выбери существующую глобальную территорию. Опиши стартовое место center и от одного "
        "до пяти разных соседних мест с проходимым путём из center. "
        "Для путей укажи от 1 до 20000000 целых метров. Для неизвестного расстояния укажи null."
    ),
    8: (
        "Первая сцена происходит в start. Напиши вступление на русском и создай хотя бы одного "
        "NPC через resident. Добавь только нужные для первой сцены видимые объекты. "
        "Укажи workplace из подтверждённых мест, если NPC работает вне стартовой сцены. "
        "Если NPC действительно носит шлем с защитой шеи, укажи его название в neck_helmet. "
        "У объекта можно указать mass_g и volume_ml целыми числами. Пропусти неизвестные значения. "
        "Не помещай в карманы, сумку или руки героя незарегистрированные вещи. "
        "Сюжетные документы сначала создай как доступные объекты сцены. "
        "Сведения из private_plot скрыты от героя. Действия героя решает игрок."
    ),
}


def record(required, optional=None):
    return {
        "type": "object",
        "properties": required | (optional or {}),
        "required": list(required),
        "additionalProperties": False,
    }


def array(entries, minimum, maximum):
    return {"type": "array", "items": entries, "minItems": minimum, "maxItems": maximum}


def output_schema(step, prior):
    """Constrain model syntax while the engine checks references and game rules."""
    text = {"type": "string"}
    identifier_schema = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,63}$"}
    integer = {"type": "integer"}
    territories = (
        {"type": "string", "enum": [row["id"] for row in prior[2]["places"]]}
        if step >= 4
        else identifier_schema
    )
    faction_id = (
        {"type": "string", "enum": [row["id"] for row in prior[3]["factions"]]}
        if step >= 6
        else identifier_schema
    )
    workplaces = (
        {"type": "string", "enum": eligible_workplaces(prior[6])}
        if step == 8
        else identifier_schema
    )

    geography_fields = {
        "center": record({"name": text, "description": text}),
        "neighbors": array(
            record(
                {
                    "name": text,
                    "description": text,
                    "distance_m": {
                        "anyOf": [
                            integer | {"minimum": 1, "maximum": MAX_ROUTE_DISTANCE_M},
                            {"type": "null"},
                        ]
                    },
                    "bidirectional": {"type": "boolean"},
                }
            ),
            1,
            5,
        ),
    }
    faction = record(
        {"id": identifier_schema, "name": text, "territory": territories, "goal": text}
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
            "territory": territories,
            "inhabitants": text,
            "livelihood": text,
            "resources": array(text, 1, 6),
        },
        {"imports": array(text, 0, 6), "exports": array(text, 0, 6)},
    )
    conflict = record(
        {
            "id": identifier_schema,
            "factions": array(faction_id, 2, 5),
            "territory": territories,
            "cause": text,
            "developments": array(text, 2, 3),
        }
    )
    return {
        2: record({"title": text, "laws": array(text, 1, 6), "history": array(text, 1, 6)}),
        3: record(geography_fields),
        4: record({"factions": array(faction, 2, 8), "relations": array(relation, 1, 20)}),
        5: record({"economy": array(economy, 2, 8)}),
        6: record(
            {"conflicts": array(conflict, 1, 4), "hooks": array(text, 1, 6), "private_plot": text}
        ),
        7: record(geography_fields | {"territory": territories}),
        8: record(
            {
                "opening": text,
                "resident": record(
                    {"name": text, "appearance": text, "goal": text, "occupation": text},
                    {"workplace": workplaces, "neck_helmet": text},
                ),
                "objects": array(
                    record(
                        {"name": text, "description": text, "purpose": text},
                        {"mass_g": integer, "volume_ml": integer},
                    ),
                    0,
                    6,
                ),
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
            fields(row, "territory inhabitants livelihood resources", optional="imports exports")
            reference(row["territory"], territories)
            included.add(row["territory"])
            plain(row["inhabitants"], 200)
            plain(row["livelihood"], 250)
            texts(row["resources"], 1, 6, 80)
            for key in ("imports", "exports"):
                if key in row:
                    texts(row[key], 0, 6, 80)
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


def compile_geography(step, value, prior):
    """Assign place and path IDs while keeping the writer's geography and distances."""
    local = step == 7
    fields(value, "territory center neighbors" if local else "center neighbors")
    center = value["center"]
    fields(center, "name description")
    reserved = {row["id"] for row in prior[2]["places"]} if local else set()
    prefix = "site_" if local else "region_"
    while any(id.startswith(prefix) for id in reserved):
        prefix += "local_"
    start = prefix + "0"
    places = [center | {"id": start, "parent": ""}]
    routes = []
    for index, row in enumerate(items(value["neighbors"], 1, 5), start=1):
        fields(row, "name description distance_m bidirectional")
        target = prefix + str(index)
        distance = row["distance_m"]
        if type(distance) is int and not 1 <= distance <= MAX_ROUTE_DISTANCE_M:
            distance = None
        places.append(
            {"id": target, "parent": start, "name": row["name"], "description": row["description"]}
        )
        routes.append(
            {
                "id": f"{prefix}route_{index}",
                "origin": start,
                "destination": target,
                "distance_m": distance,
                "bidirectional": row["bidirectional"],
            }
        )
    result = {"places": places, "routes": routes}
    if local:
        result.update(territory=value["territory"], start=start)
    return result


def eligible_workplaces(region):
    """A daily commute needs a confirmed way back to the start."""
    reachable = {region["start"]}
    for _ in region["places"]:
        for route in region["routes"]:
            if route["destination"] in reachable:
                reachable.add(route["origin"])
            if route["bidirectional"] and route["origin"] in reachable:
                reachable.add(route["destination"])
    return sorted(reachable)


def assemble_seed(session, prior, last):
    from rpg_vkr.domain.adventure import build_world

    fields(last, "model scene")
    scene = last["scene"]
    region, plot = prior[6], prior[5]
    if isinstance(scene, dict) and "objects" in scene:
        fields(scene, "opening resident objects")
        definitions, entities = [], []
        reserved = {row["id"] for row in region["places"]}
        prefix = "local_prop_"
        while any(id.startswith(prefix) for id in reserved):
            prefix += "new_"
        for index, row in enumerate(items(scene["objects"], 0, 6), start=1):
            fields(row, "name description purpose", optional="mass_g volume_ml")
            type_id = f"{prefix}type_{index}"
            definitions.append(
                {
                    "id": type_id,
                    "name": plain(row["name"], 80),
                    "kind": "item",
                    "categories": ["miscellaneous"],
                    "properties": {
                        "public_appearance": plain(row["description"], 400),
                        "public_purpose": plain(row["purpose"], 240),
                    }
                    | {key: row[key] for key in ("mass_g", "volume_ml") if key in row},
                }
            )
            entities.append(
                {
                    "id": f"{prefix}{index}",
                    "definition_id": type_id,
                    "parent_id": region["start"],
                }
            )
        scene = {
            "opening": scene["opening"],
            "resident": scene["resident"],
            "definitions": definitions,
            "entities": entities,
        }
    fields(scene, "opening definitions entities", optional="resident")
    items(scene["definitions"], 0, 30)
    items(scene["entities"], 0, 60)
    if "resident" in scene:
        resident = scene["resident"]
        fields(resident, "name appearance goal occupation", optional="workplace neck_helmet")
        workplace = resident.get("workplace", region["start"])
        reference(workplace, eligible_workplaces(region))
        reserved = {
            row["id"]
            for row in (*scene["definitions"], *scene["entities"], *region["places"])
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        }
        number = 1
        prefixes = ("local_resident", "local_resident_type")
        if "neck_helmet" in resident:
            prefixes += ("local_helmet", "local_helmet_type")
        while any(f"{prefix}_{number}" in reserved for prefix in prefixes):
            number += 1
        type_id = f"local_resident_type_{number}"
        definition = {
            "id": type_id,
            "name": plain(resident["name"], 80),
            "kind": "actor",
            "categories": ["npcs"],
            "properties": {
                "hp_max": 8,
                "class": "resident",
                "appearance": plain(resident["appearance"], 400),
                "goals": [plain(resident["goal"], 240)],
                "occupation": plain(resident["occupation"], 80),
                **({"workplace": workplace} if "workplace" in resident else {}),
            },
        }
        actor = {
            "id": f"local_resident_{number}",
            "definition_id": type_id,
            "parent_id": region["start"],
            "state": {"hp": 8},
        }
        scene = {
            "opening": scene["opening"],
            "definitions": [*scene["definitions"], definition],
            "entities": [*scene["entities"], actor],
        }
        if "neck_helmet" in resident:
            helmet_id = f"local_helmet_{number}"
            helmet_type = f"local_helmet_type_{number}"
            actor["state"]["neck_guard"] = helmet_id
            scene["definitions"].append(
                {
                    "id": helmet_type,
                    "name": plain(resident["neck_helmet"], 80),
                    "kind": "item",
                    "categories": ["armour"],
                    "properties": {"portable": True, "protects_neck": True},
                }
            )
            scene["entities"].append(
                {
                    "id": helmet_id,
                    "definition_id": helmet_type,
                    "parent_id": actor["id"],
                    "owner_id": actor["id"],
                }
            )
    seed = build_world(
        scene
        | {key: region[key] for key in ("start", "places", "routes", "positions") if key in region}
        | {key: plot[key] for key in ("private_plot", "hooks")}
        | {"title": prior[1]["title"]},
        session,
        last["model"],
        spatial=True,
        timed_travel=True,
    )
    from rpg_vkr.domain.document_grounding import validate_document_possession

    validate_document_possession(seed.opening, seed.scene.inventory())

    if not any(actor.place == seed.scene.current for actor in seed.scene.actors):
        raise ValueError("В начальной локации нужен собеседник.")
    return replace(seed, version=3, canon={"revision": REVISION, "stages": list(prior[1:7])})
