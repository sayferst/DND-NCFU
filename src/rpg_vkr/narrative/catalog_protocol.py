"""Closed AI action proposals; only Session commits resource changes."""

from rpg_vkr.domain import game_catalog as catalog
from rpg_vkr.domain.attempt_plans import FORMS, public_facts, validate_plan
from rpg_vkr.domain.catalog_actions_v2 import PARAMETERS
from rpg_vkr.domain.contracts import public as public_contracts
from rpg_vkr.domain.unified import level

# Development/state management commands are never part of the model protocol.
COMMANDS = set(PARAMETERS) - {"advance", "check", "raise", "talent", "trade_world", "grab"}
OWNER_PARAMETERS = {
    "death_save": (set(), set()),
    "stabilize": ({"target"}, {"target"}),
    "food_terms": (set(), set()),
    "overcast": (
        {"spell", "payment", "target", "targets", "item", "destination"},
        {"spell", "payment"},
    ),
}


def resolve_action_reference(state, command, text):
    """Resolve a unique reference in a single explicit attempt against the public scene."""
    import re

    if re.search(
        r"\b(?:потом|затем|после этого|если)\b|\bи\s+\w+(?:аю|яю|ую|юсь|ть)\b", text, re.I
    ):
        return None
    if command == "unlock":
        candidates = [
            item for item in state["objects"] if item["available_here"] and item["container"]
        ]
    elif command in {"steal", "take"}:
        candidates = [
            item
            for item in state["objects"]
            if item["available_here"] and (command == "take" or item["owner"] not in {"", "hero"})
        ]
    elif command == "follow":
        candidates = [
            actor for actor in state["conversation_memory"] if actor["id"] in state["actors_here"]
        ]
    else:
        current = state["current"]
        origin = state["place"]
        neighbors = {origin["parent"]} if origin["parent"] else set()
        neighbors.update(place["id"] for place in state["places"] if place["parent"] == current)
        neighbors.update(
            endpoint
            for route in state.get("routes_here", ())
            for endpoint in (route["origin"], route["destination"])
            if endpoint != current
        )
        candidates = [place for place in state["places"] if place["id"] in neighbors]

    def words(value):
        return re.findall(r"[а-яё]+", value.casefold().replace("ё", "е"))

    def stem(word):
        return re.sub(r"(?<=.{4})(?:ами|ями|ом|ем|ой|ью|а|я|е|у|ю|ы|и|ь)$", "", word)

    tokens = {stem(word) for word in words(text)}
    matches = [
        row["id"]
        for row in candidates
        if (name := words(row["name"]))
        and (
            any(stem(word) in tokens for word in name if len(word) > 3)
            if command == "take"
            else stem(name[-1]) in tokens
        )
    ]
    if len(matches) != 1:
        return None
    key = "destination" if command in {"travel", "sneak"} else "target"
    return {"command": command, "args": {key: matches[0]}}


def requested_creation_name(text):
    """Bind an explicit name, never infer one from a description or a role."""
    import re

    quoted = re.search(r'\bпо\s+имени\s+[«"]([^»"\n]{1,80})[»"]', text, re.I)
    if quoted:
        name = quoted[1].strip()
        return name if re.fullmatch(r"[A-Za-zА-Яа-яЁё]+(?:[ -][A-Za-zА-Яа-яЁё]+)*", name) else ""
    match = re.search(r"\bпо\s+имени\s+([A-ZА-ЯЁ][a-zа-яё]*(?:-[A-ZА-ЯЁ][a-zа-яё]*)*)", text)
    if not match or re.match(r"\s+[A-ZА-ЯЁ]", text[match.end() :]):
        return ""
    return match[1]


def creation_messages(state, text, world_brief=""):
    import json

    from rpg_vkr.narrative.object_prompt import OBJECT_CREATION_GUIDE

    known = {
        key: state[key]
        for key in (
            "current",
            "place",
            "actors_here",
            "public_objects",
            "local_economy",
            "category_codes",
        )
        if key in state
    }
    system = (
        "Подготовь предложение создать сущность для настольной RPG. Верни только JSON "
        '{"steps":[],"places":[],"check":"none","queries":[],"catalog":'
        '{"definitions":[],"entities":[],"reason":"Видимое появление"}}. '
        "Добавь тип с полями id,name,kind,properties,categories и экземпляр с полями "
        "id,definition_id,parent_id,state. Идентификаторы новые, латиницей. "
        "Экземпляр размещай в state.current, не у героя. "
        'NPC: kind=actor,categories=["npcs"], properties с hp_max,appearance,occupation,goals. '
        'Животное: kind=actor,categories=["creatures"], свойства hp_max,appearance,goals, '
        'creature_type="beast". goals — список строк. У обычного жителя hp_max обычно 8, '
        "у небольшого животного 4. Если state.hp указан, он равен hp_max. "
        'Обычный предмет: kind=item,categories=["miscellaneous"]. Сюжетный предмет: '
        'kind=item,categories=["quest"], в публичных полях только наблюдаемые признаки. '
        "Не добавляй покупку, магические эффекты, новые пути или предметы в инвентаре героя. "
        "Установленные предметы и персонажей не дублируй. " + OBJECT_CREATION_GUIDE
    )
    system += (
        " Для существа явно задай strength,dexterity,constitution,intelligence,wisdom,charisma "
        "от 1 до 30 с учётом его вида и размера. Обычному животному не назначай "
        "человеческие способности и магию только ради необычного описания."
    )
    if name := requested_creation_name(text):
        system += " Имя задано игроком. Поле name должно быть ровно «" + name + "»."
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": json.dumps(
                {"state": known, "player_message": text, "world_brief": world_brief},
                ensure_ascii=False,
            ),
        },
    ]


def creation_schema(current, *, text=""):
    from rpg_vkr.domain.character import ABILITY_NAMES
    from rpg_vkr.domain.genesis import array, record

    request_text = text
    text, integer = {"type": "string"}, {"type": "integer"}
    hp = integer | {"minimum": 1, "maximum": 100_000}
    actor = {"appearance": text, "hp_max": hp, "goals": array(text, 1, 3)}
    abilities = {name: {"type": "integer", "minimum": 1, "maximum": 30} for name in ABILITY_NAMES}
    item = record(
        {"public_object_type": text, "public_appearance": text},
        {"public_purpose": text, "public_material": text, "portable": {"type": "boolean"}},
    )
    variants = (
        ("actor", ["npcs"], record(actor | {"occupation": text} | abilities, {"class": text})),
        (
            "actor",
            ["creatures"],
            record(actor | {"creature_type": {"enum": ["beast"]}} | abilities),
        ),
        ("item", ["miscellaneous", "quest", "armour", "weapons", "medicine"], item),
        ("material", ["materials"], item),
    )
    catalog = []
    for kind, categories, properties in variants:
        definition = record(
            {
                "id": text,
                "name": {"enum": [name]}
                if (name := requested_creation_name(request_text))
                else text,
                "kind": {"enum": [kind]},
                "categories": array({"enum": categories}, 1, 1),
                "properties": properties,
            },
            {
                "price_cp": {
                    "anyOf": [integer | {"minimum": 0, "maximum": 1_000_000_000}, {"type": "null"}]
                }
            },
        )
        state = (
            record({}, {"hp": hp, "gold_cp": integer | {"minimum": 0, "maximum": 1_000_000_000}})
            if kind == "actor"
            else record({})
        )
        entity = record(
            {"id": text, "definition_id": text, "parent_id": {"enum": [current]}, "state": state}
        )
        catalog.append(
            record(
                {
                    "definitions": array(definition, 1, 1),
                    "entities": array(entity, 1, 1),
                    "reason": text,
                }
            )
        )
    empty = array(text, 0, 0)
    return record(
        {
            "steps": empty,
            "places": empty,
            "queries": empty,
            "check": {"type": "string", "enum": ["none"]},
            "catalog": {"anyOf": catalog},
        }
    )


def explicit_creation(text):
    """Recognize the player's out-of-character request to introduce something new."""
    import re

    from rpg_vkr.narrative.speech import unquoted

    value = unquoted(text)
    if re.search(r"\bwl_[a-z0-9_]+\b|\bиз\s+(?:готового\s+)?(?:каталога|справочника)\b", value):
        return False
    return not re.search(r"\bне\s+(?:добавь|введи|создай|зарегистрируй)\b", value) and bool(
        re.search(
            r"\b(?:добавь|введи|создай|зарегистрируй)\b|\bпусть\b[^.!?]{0,50}\bпоявится\b|"
            r"\bпусть\s+это\s+будет\b[^.!?]{0,35}\b(?:животное|персонаж|предмет)\b",
            value,
        )
    )


def world_plan_schema():
    """Constrain JSON syntax; Session remains responsible for references and effects."""
    from rpg_vkr.domain.challenge import CHALLENGES
    from rpg_vkr.domain.genesis import array, record

    text = {"type": "string"}
    object_value = {"type": "object", "additionalProperties": True}
    nullable_object = {"anyOf": [object_value, {"type": "null"}]}
    optional = {
        "catalog": record(
            {
                "definitions": {"type": "array", "items": object_value},
                "entities": {"type": "array", "items": object_value},
                "reason": text,
            }
        ),
        "queries": array(text | {"minLength": 1, "maxLength": 100}, 0, 5),
        "attempt": nullable_object,
        "memories": array(object_value, 0, 8),
        "trade": nullable_object,
        "reply": text,
        "dialogue_target": text,
        "obstacle": text,
        "assessment": nullable_object,
        "gameplay": nullable_object,
        "library_requests": array(object_value, 0, 2),
        "split_route": object_value,
        "positions": array(object_value, 0, 2),
    }
    return {
        "anyOf": [
            record(
                {
                    "steps": array(object_value, 0 if check else 1, 0 if check else 6),
                    "places": array(object_value, 0, 0 if check else 2),
                    "check": {"enum": ["none", *CHALLENGES] if check else ["none"]},
                },
                optional,
            )
            for check in (True, False)
        ]
    }


def validate_creation(additions, definitions, entities, current, *, text=""):
    reason = additions.get("reason")
    if (
        len(definitions) != 1
        or len(entities) != 1
        or not isinstance(reason, str)
        or not reason.strip()
    ):
        raise ValueError("Для появления нужны один тип, один экземпляр и причина.")
    definition, entity = definitions[0], entities[0]
    if (name := requested_creation_name(text)) and definition.name != name:
        raise ValueError("Сохрани имя, явно заданное игроком: " + name)
    if entity.definition_id != definition.id or entity.parent_id != current or entity.owner_id:
        raise ValueError("Экземпляр нового типа должен появиться в текущем месте.")
    props = definition.properties
    state = entity.state or {}
    if definition.kind == "actor":
        from rpg_vkr.domain.character import ABILITY_NAMES

        if any(
            type(props[key]) is not int or not 1 <= props[key] <= 30
            for key in ABILITY_NAMES
            if key in props
        ):
            raise ValueError("Игровые характеристики существа должны быть от 1 до 30.")
        goals = props.get("goals")
        if (
            not isinstance(goals, list)
            or not goals
            or any(not isinstance(goal, str) or not goal.strip() for goal in goals)
        ):
            raise ValueError("Добавьте собственную цель или привычное поведение существа.")
        required = (
            ("appearance", "occupation") if "npcs" in definition.categories else ("appearance",)
        )
        if state.get("hp", props["hp_max"]) != props["hp_max"]:
            raise ValueError("Начальное здоровье существа должно совпадать с его карточкой.")
        if (
            set(state) - {"hp", "gold_cp"}
            or type(state.get("gold_cp", 0)) is not int
            or not 0 <= state.get("gold_cp", 0) <= 1_000_000_000
        ):
            raise ValueError("Недопустимое начальное состояние нового существа.")
    else:
        if state:
            raise ValueError("Новый предмет не содержит состояния персонажа.")
        required = ("public_object_type", "public_appearance")
    if any(not isinstance(props.get(key), str) or not props[key].strip() for key in required):
        raise ValueError("Заполните наблюдаемый вид и обязательные свойства новой сущности.")


def canonical_creation(definitions, entities):
    """Normalize one new instance before the registration is recorded."""
    from dataclasses import replace

    from rpg_vkr.domain.character import ABILITY_NAMES

    definition, entity = definitions[0], entities[0]
    if entity.id == definition.id:
        entity = replace(entity, id=entity.id[:54] + "_instance")
    if definition.kind != "actor":
        return definitions, (entity,)
    beast = "creatures" in definition.categories
    defaults = dict.fromkeys(ABILITY_NAMES, 10)
    if beast:
        defaults |= {"intelligence": 3, "creature_type": "beast", "weapon": "unarmed"}
    return (
        (replace(definition, properties=defaults | definition.properties),),
        (replace(entity, state={"hp": definition.properties["hp_max"]} | (entity.state or {})),),
    )


def previously_described_accessory(session, query):
    """Propose a physical instance from a prior, unambiguous worn-item description."""
    import hashlib
    import re

    from rpg_vkr.domain.catalog import Definition, Entity
    from rpg_vkr.narrative.story_quality import prose_only
    from rpg_vkr.narrative.turn_brief import mentioned_actors, name_forms

    nouns = ("амулет", "медальон", "кольцо", "браслет")
    normal = query.casefold().replace("ё", "е")
    requested = [noun for noun in nouns if set(re.findall(r"[а-я]+", normal)) & name_forms(noun)]
    if len(requested) != 1:
        return None
    noun = requested[0]
    forms = name_forms(noun)
    scene = session.interaction_state()
    if any(set(re.findall(r"[а-я]+", item.name.casefold())) & forms for item in scene.things):
        return None
    nearby = [
        {"id": actor.id, "name": actor.name}
        for actor in scene.actor_refs
        if actor.present_at(scene.current)
    ]
    owners = set()
    for note in session.narrations[-12:]:
        for sentence in re.split(r"[.!?\n]+", prose_only(note.text).casefold().replace("ё", "е")):
            if not set(re.findall(r"[а-я]+", sentence)) & forms or not re.search(
                r"\b(?:на груди|на шее|на пальце|на запястье|носит|поправил\w*|сжима\w*)\b",
                sentence,
            ):
                continue
            named = mentioned_actors(sentence, nearby)
            if len(named) == 1:
                owners.add(named[0])
    if len(owners) != 1:
        return None
    owner = owners.pop()
    suffix = hashlib.sha256((owner + ":" + noun).encode()).hexdigest()[:16]
    definition = Definition(
        "story_type_" + suffix,
        noun.capitalize(),
        "item",
        ("miscellaneous",),
        {"portable": True},
        origin="generated",
    )
    entity = Entity("story_item_" + suffix, definition.id, owner, owner)
    return definition, entity


def validate_proposal(value, plan, state):
    if (
        not state.get("catalog_actions")
        or not isinstance(value, dict)
        or set(value) != {"command", "args"}
    ):
        raise ValueError("Заявка единой механики недоступна.")
    command, args = value["command"], value["args"]
    actions = state["catalog_actions"] if isinstance(state["catalog_actions"], dict) else {}
    owner = actions.get("owner_rules")
    if command not in COMMANDS | (set(OWNER_PARAMETERS) if owner else set()) or not isinstance(
        args, dict
    ):
        raise ValueError("Неизвестное игровое действие.")
    allowed, required = (OWNER_PARAMETERS if command in OWNER_PARAMETERS else PARAMETERS)[command]
    if not required <= args.keys() <= allowed:
        raise ValueError("Неверные параметры игрового действия.")
    if command == "attack" and "aim" in args:
        raise ValueError("Прицельную атаку определяет заявка игрока.")
    if command == "overcast" and args.get("payment") not in ("hp", "exhaustion"):
        raise ValueError("Нужен явный выбор цены перерасхода.")
    if command == "construct" and (
        not isinstance(args["blueprint"], str)
        or args["blueprint"] not in actions.get("construction", {})
    ):
        raise ValueError("Этот строительный проект недоступен.")
    if command == "attempt":
        if not actions.get("attempt_plans"):
            raise ValueError("Свободные планы не включены для этой кампании.")
        validate_plan(args["plan"])
    if (
        any(
            plan.get(k)
            for k in (
                "steps",
                "places",
                "catalog",
                "queries",
                "attempt",
                "trade",
                "assessment",
                "reply",
                "memories",
                "library_requests",
            )
        )
        or plan.get("check") != "none"
    ):
        raise ValueError("Игровая заявка требует отдельного шага без готового исхода.")
    return {"command": command, "args": args}


@catalog.for_session
def planning_context(session, query=""):
    """Bounded available options, no private NPC wallets, global stocks or hidden events."""
    s = session.gameplay
    lv = level(s["xp"])

    def options(ids):
        from rpg_vkr.domain.catalog_search import ranked

        rows = [catalog.row(k) for k in ids]
        rows = ranked(rows, query, limit=16)
        return [
            {
                k: r[k]
                for k in (
                    "id",
                    "name",
                    "level",
                    "mp",
                    "cost_st",
                    "effects",
                    "ingredients",
                    "outputs",
                    "station",
                    "materials_by_output",
                    "requires_ammunition",
                    "requires_repair_material",
                )
                if k in r
            }
            for r in rows[:16]
        ]

    scene = session.interaction_state()
    destinations = set(scene.neighbors())
    result = {
        "commands": sorted(
            (
                COMMANDS
                if s.get("catalog_revision") == 3
                else COMMANDS
                - {
                    "flee",
                    "first_aid",
                    "contract",
                    "faction",
                    "construct",
                    "unlock",
                    "sneak",
                    "follow",
                }
            )
            - ({"construct"} if scene.spatial is None else set())
            - ({"attempt"} if s.get("free_action_policy") != 1 else set())
            | (set(OWNER_PARAMETERS) if s.get("owner_rules_policy") == 1 else set())
        ),
        "spells": options(s["spells"]),
        **(
            {
                "owner_rules": {
                    "version": 1,
                    "hero_life": s.get("owner_life", {}).get("hero", {}),
                    "overcast": "Только известное заклинание, нехватка1–3MP. Явно выбранная цена: "
                    "2HP/MP (можно до0HP) или ceil(нехватка/2) истощения (6 — смерть). "
                    "Цена сохраняется при провале. Не выбирай способ оплаты за игрока.",
                    "npc_agreement": "Неизвестные полномочия и ограничения сначала уточняются.",
                }
            }
            if s.get("owner_rules_policy") == 1
            else {}
        ),
        "contracts": public_contracts(session) if s.get("catalog_revision") == 3 else [],
        "abilities": options([k for k in s["talents"] if k.startswith("talent_")]),
        "recipes": options(s["known_recipes"]),
        "learn_candidates": options(
            [
                r["id"]
                for kind in ("recipe", "spell")
                for r in catalog.available(kind, lv)
                if r["id"] not in s["known_recipes"] + s["spells"]
                and (kind != "spell" or s["mp_cap"])
            ]
        ),
        "resources": options(
            [r["id"] for r in catalog.available("material", lv) if r["process"] == 0]
        ),
        "destinations": [
            {"id": p.id, "name": p.name} for p in scene.places if p.id in destinations
        ],
        **(
            {
                "attempt_plans": {
                    "physical_items": public_facts(session),
                    "operations": [
                        "transform",
                        "repair",
                        "restore",
                        "use",
                        "magic",
                        "take",
                        "move",
                        "explore",
                    ],
                    "forms": {
                        k: {"name": v.name, "requires": list(v.requires), "tools": list(v.tools)}
                        for k, v in FORMS.items()
                    },
                    "schema": {
                        "operation": "primitive",
                        "goal": "form_or_affordance_or_place_id",
                        "items": ["real_id"],
                        "tool": "real_id_or_empty",
                    },
                }
            }
            if s.get("free_action_policy") == 1
            else {}
        ),
    }
    if "construct" in result["commands"]:
        from rpg_vkr.domain.construction import BLUEPRINTS

        result["construction"] = {
            id: {key: spec[key] for key in ("name", "minutes", "materials")}
            for id, spec in BLUEPRINTS.items()
        }
        result["construction_projects"] = (s.get("living_world") or {}).get("construction", {})
    if session.catalog:
        definitions = {d.id: d for d in session.catalog.definitions}
        things = {t.id: t for t in scene.things}
        items = []
        for entity in session.catalog.entities:
            thing = things.get(entity.id)
            if entity.owner_id != "hero" or thing is None or scene.root_holder(thing) != "hero":
                continue
            definition = definitions[entity.definition_id]
            properties = definition.properties
            command = (
                "library_magic"
                if properties.get("library_magic_rules") or properties.get("library_source_spell")
                else "library_recipe"
                if properties.get("library_recipe_rules")
                else "library_use"
                if properties.get("library_utility_rules")
                else ""
            )
            if command:
                items.append(
                    {
                        "instance_id": entity.id,
                        "name": definition.name,
                        "command": command,
                        "args": {"item": entity.id},
                        "utility": properties.get("library_utility_rules", {}).get("profile", ""),
                        "mp": properties.get(
                            "library_source_spell", properties.get("library_magic_rules", {})
                        ).get("mp", 0),
                    }
                )
            if len(items) == 12:
                break
        if items:
            result["library_items"] = items
    source = s.get("source_rules_v3", {})
    if (
        session.catalog
        and s["battle"]
        and any(
            d.properties.get("library_grapple_rules") or d.properties.get("library_source_spell")
            for d in session.catalog.definitions
        )
    ):
        instant = s["minute"] * 10 + source.get("step", 0)
        active = source.get("conditions", {})
        blind = any(c["kind"] == "blinded" and c["until"] > instant for c in active.get("hero", []))
        allowed = {"hero"} | (
            {a.id for a in scene.actor_refs if a.present_at(scene.current)}
            & set(s["battle"]["order"])
        )
        for actor in list(allowed - {"hero"}):
            if blind or any(
                c["kind"] == "invisible" and c["until"] > instant for c in active.get(actor, [])
            ):
                allowed.discard(actor)
        result["source_geometry"] = {
            "units": "feet",
            "positions": [
                {"id": actor, "point": list(point["point"]), "origin": point["origin"]}
                for actor, point in sorted(source.get("positions", {}).items())
                if actor in allowed and point["place"] == scene.current
            ][:12],
            "default_positions_are_homebrew": True,
        }
    grapples = [
        r for r in s.get("source_rules_v3", {}).get("grapples_v1", []) if r["target"] == "hero"
    ]
    if grapples:
        result["source_grapples"] = [
            {
                "source": r["source"],
                "attack_index": r["index"],
                "command": "source_escape",
                "abilities": ["strength", "dexterity"],
            }
            for r in grapples
        ]
    return result


GUIDE = (
    "Для нестандартных действий при attempt_plans предложи gameplay:"
    "{command:'attempt',args:{version:1,plan:{operation,goal,items,tool}}}. "
    "Это композиция общих операций и реальных ID, не готовый результат. "
    "Не назначай DC, свойства материалов, урон, награды или успешность. "
    "При наличии catalog_actions используй для магии, ремесла, добычи, боя, предметов, "
    "исследования и изучения поле gameplay:{command,args}. command — только из commands; "
    "для строительства используй construct с args:{blueprint} из construction. "
    'ID бери из текущего состояния. Например gameplay:{"command":"cast",'
    '"args":{"spell":"light","target":"hero"}}. '
    "Неизученные техники требуют research:{entry:ID}; "
    "изготовление manufacture:{recipe:ID,result:ID}. "
    "Для repair укажи item; для gather material и quantity. "
    "Для попытки взломать замок контейнера предложи unlock с args:{target:ID контейнера}. "
    "Для скрытного перехода или проникновения предложи sneak с args:{destination:ID места}. "
    "Для слежки за NPC предложи follow с args:{target:ID NPC}. "
    "Используй эти команды только когда они в commands. Не заменяй их обычным move, "
    "общей проверкой, рассказом об уже случившемся или командой открытого нападения. "
    "Не придумывай товары, XP, HP или доступ. "
    'При gameplay: steps:[],places:[],check:"none", остальные действия и reply отсутствуют. '
    "Это только предложение: движок проверит ресурсы и цели и рассчитает квитанцию; "
    "исход заранее не описывай."
    " Если в library_items есть экземпляр, используй его command и item из args. "
    "library_magic применяет формулу с MP, library_recipe расходует материалы, "
    "library_use применяет еду, лекарство, вымышленный яд, книгу или квестовую вещь. "
    "При необходимости добавь target — ID цели из текущей сцены; для еды и чтения target=hero."
    " При source_grapples можно предложить "
    "source_escape:{source:ID,ability:strength|dexterity,attack_index:число}; "
    "position:[x,y,z] — необязательное перемещение после успешного освобождения. "
    "Исход не предрешай."
)


@catalog.for_session
def describe_proposal(session, proposal):
    verbs = {
        "cast": "Применить заклинание",
        "ability": "Применить способность",
        "consume": "Использовать предмет",
        "manufacture": "Изготовить",
        "repair": "Отремонтировать",
        "research": "Изучить",
        "gather": "Добыть сырьё",
        "construct": "Начать строительство",
        "equip": "Изменить снаряжение",
        "rest": "Отдохнуть",
        "wait": "Подождать",
        "encounter": "Начать схватку",
        "attack": "Атаковать",
        "source_escape": "Попытаться освободиться из захвата",
        "recover": "Перевести дух",
        "dodge": "Уклониться",
        "buy": "Купить",
        "sell": "Продать",
        "explore": "Исследовать окрестности",
        "travel": "Отправиться",
        "unlock": "Попытаться открыть замок",
        "sneak": "Попытаться пройти незаметно",
        "follow": "Попытаться проследить",
        "grab": "Попытаться забрать предмет в схватке",
        "flee": "Отступить",
        "first_aid": "Оказать первую помощь",
        "stabilize": "Стабилизировать при0HP",
        "death_save": "Выполнить спасбросок смерти",
        "food_terms": "Уточнить условия распределения",
        "overcast": "Применить магию с опасным перерасходом",
        "contract": "Поручение",
        "faction": "Объединение",
        "library_magic": "Применить формулу из библиотеки",
        "library_recipe": "Выполнить рецепт из библиотеки",
        "library_use": "Использовать предмет из библиотеки",
    }
    names = {r["id"]: r["name"] for r in catalog.load().values()}
    scene = session.interaction_state()
    names.update({t.id: t.name for t in scene.things})
    names.update({a.id: a.name for a in scene.actor_refs})
    names.update({p.id: p.name for p in scene.places})
    names["hero"] = "Герой"
    names.update({q["id"]: q["title"] for q in public_contracts(session)})
    names.update({k: f["name"] for k, f in session.gameplay.get("known_factions", {}).items()})
    if proposal["command"] == "construct":
        from rpg_vkr.domain.construction import BLUEPRINTS

        spec = BLUEPRINTS[proposal["args"]["blueprint"]]
        cargo = ", ".join(f"{names[id]} ×{amount}" for id, amount in spec["materials"].items())
        return f"Начать «{spec['name']}». Материалы · {cargo}. Срок · {spec['minutes']} мин."
    operations = {
        "accept": "принять",
        "complete": "сдать добытое",
        "cancel": "отменить",
        "join": "вступить",
        "leave": "покинуть",
        "donate": "передать взнос",
    }
    if proposal["command"] == "attempt":
        plan = validate_plan(proposal["args"]["plan"])
        labels = {
            "transform": "Переделать",
            "repair": "Отремонтировать",
            "restore": "Восстановить прежнюю форму",
            "use": "Применить",
            "magic": "Попробовать магический эффект",
            "take": "Подобрать",
            "move": "Перейти",
            "explore": "Исследовать",
        }
        goal = FORMS[plan["goal"]].name if plan["goal"] in FORMS else names.get(plan["goal"], "")
        return (
            labels[plan["operation"]]
            + ": "
            + ", ".join(names.get(id, id) for id in plan["items"])
            + (" → " + goal if goal else "")
            + ("; инструмент: " + names.get(plan["tool"], plan["tool"]) if plan["tool"] else "")
            + ". Изменения предметов и затраты сохранятся в мире."
        )
    values = []
    for key, value in proposal["args"].items():
        if key == "operation":
            values.append(operations.get(value, "выбранное действие"))
        elif key == "payment":
            values.append(
                {
                    "hp": "цена2HP за1MP, вплоть до потери сознания",
                    "exhaustion": "цена истощением,6уровней — смерть",
                }.get(value, value)
            )
        elif key == "amount":
            values.append(f"{value} медных")
        elif key in ("quality", "quantity", "minutes"):
            values.append(f"{value} " + ("мин." if key == "minutes" else "ед."))
        elif isinstance(value, str):
            values.append(names.get(value, "выбранная цель"))
        elif isinstance(value, list):
            values.extend(names.get(v, "выбранная цель") for v in value)
    return verbs.get(proposal["command"], "Выполнить действие") + ": " + ", ".join(values)
