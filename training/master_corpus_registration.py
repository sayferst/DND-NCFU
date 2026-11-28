"""Author compact catalog planner labels and commit each proposal in the game."""

import json

from rpg_vkr.domain.catalog import CATEGORIES, Definition, Entity
from rpg_vkr.domain.receipts import receipt
from rpg_vkr.narrative.catalog_protocol import canonical_creation, validate_creation

SCENES = (
    (
        "train",
        "river-dyes",
        "Красильный причал",
        "Мара",
        "Красильщица",
        "синие пальцы и шерстяная косынка",
        "добиться ремонта причала",
        "Выдра",
        "мокрая шкура и белый подбородок",
        "ищет раков под сходнями",
        "Черпак",
        "деревянный ковш",
        "вытянутая ручка с трещиной",
        "переливать краску",
        "Пломба",
        "овальная свинцовая пломба",
        "три точки рядом с круглой печатью",
    ),
    (
        "train",
        "tumble-mill",
        "Мокрая мельница",
        "Борис",
        "Смотритель шлюза",
        "суконный жилет и вытертые перчатки",
        "отвести паводок от сада",
        "Коза",
        "рыжая шерсть и короткие рога",
        "достаёт листья вдоль стены",
        "Клин",
        "дубовый клин",
        "светлая боковина со сколом",
        "закрепить ставню",
        "Шнур с биркой",
        "узелковая бирка",
        "два узла на выгоревшей тесьме",
    ),
    (
        "train",
        "tin-roofs",
        "Оловянные крыши",
        "Нинель",
        "Паяльщица",
        "короткие седые волосы под платком",
        "помирить соседей из-за общей трубы",
        "Воробей",
        "щербатый клюв и рыжий затылок",
        "собирает сухие нитки для гнезда",
        "Форма",
        "оловянная формочка",
        "зубчатый край и кривой угол",
        "выдавливать фигурки из теста",
        "Крышка",
        "крышка футляра",
        "на внутреннем крае выгравирована корона",
    ),
    (
        "val",
        "winter-ferry",
        "Зимняя переправа",
        "Ари",
        "Перевозчица",
        "синий кафтан и кожаная рукавица",
        "найти сменщика до метели",
        "Куница",
        "тёмная спина и светлая грудка",
        "ищет сухое укрытие",
        "Кочерга",
        "железная кочерга",
        "крюк с белым налётом",
        "поправлять поленья в печи",
        "Костяная табличка",
        "старый жетон",
        "короткая косая черта на ребре",
    ),
    (
        "test",
        "orchid-walls",
        "Стеклянный сад",
        "Тамир",
        "Садовник",
        "плетёная шляпа и земля на коленях",
        "вернуть ночным цветам прежнюю грядку",
        "Черепаха",
        "плоский панцирь и бледное пятно у носа",
        "ползёт к тёплым камням",
        "Лейка",
        "садовая лейка",
        "жестяной носик с круглой решёткой",
        "поливать клумбы",
        "Фрагмент плитки",
        "резной обломок плитки",
        "на изломе видна половина буквы",
    ),
    (
        "ood",
        "dawn-glaciers",
        "Город под ледником",
        "Ильва",
        "Смотрительница труб",
        "льняная шапка и толстый шарф",
        "узнать, почему одна труба каждое утро тёплая",
        "Олень",
        "три светлых отметины между рогами",
        "объедает мох вдоль камней",
        "Мат",
        "войлочный коврик",
        "бугристая кайма серого цвета",
        "защищать сапоги от сырости",
        "Глиняный круг",
        "кусок глиняного диска",
        "четыре неглубокие царапины вокруг отверстия",
    ),
)


def validate_reply(text, current):
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) != {
        "steps",
        "places",
        "check",
        "queries",
        "catalog",
    }:
        raise ValueError("Expected the catalog creation response envelope")
    if (data["steps"], data["places"], data["check"], data["queries"]) != ([], [], "none", []):
        raise ValueError("Separate new catalog data from acting in the world")
    additions = data["catalog"]
    if not isinstance(additions, dict) or set(additions) != {"definitions", "entities", "reason"}:
        raise ValueError("Expected definitions, entities and reason in catalog")
    definitions = tuple(Definition.from_dict(row) for row in additions["definitions"])
    entities = tuple(Entity.from_dict(row) for row in additions["entities"])
    validate_creation(additions, definitions, entities, current)
    return additions, definitions, entities


def examples(policy, scenes=SCENES):
    from training.master_corpus_engine import world

    for row in scenes:
        (
            split,
            group,
            place,
            face,
            job,
            look,
            motive,
            animal,
            fur,
            habit,
            item,
            tool,
            shape,
            use,
            quest,
            kind,
            mark,
        ) = row
        session = world(41, place, "Переулок", "Закрытый ларь", "Местный житель")
        scene = session.interaction_state()
        cases = (
            (
                "npc",
                face,
                "actor",
                "npcs",
                {"hp_max": 8, "appearance": look, "occupation": job, "goals": [motive]},
                f"Введи NPC по имени {face} в текущую сцену. Профессия: {job}. "
                f"Видны {look}. Личная цель — {motive}.",
            ),
            (
                "animal",
                animal,
                "actor",
                "creatures",
                {"hp_max": 4, "appearance": fur, "creature_type": "beast", "goals": [habit]},
                f"Добавь новое животное в сцену: {animal}. Внешние признаки — {fur}. "
                f"Поведение: {habit}.",
            ),
            (
                "item",
                item,
                "item",
                "miscellaneous",
                {
                    "portable": True,
                    "public_object_type": tool,
                    "public_appearance": shape,
                    "public_purpose": use,
                },
                f"Введи обычный предмет «{item}». Это {tool}, заметна деталь: {shape}. "
                f"Предмет нужен, чтобы {use}.",
            ),
            (
                "quest",
                quest,
                "item",
                "quest",
                {"portable": True, "public_object_type": kind, "public_appearance": mark},
                f"Создай сюжетный предмет «{quest}». Снаружи это {kind}; видны {mark}. "
                "Пока не раскрывай его скрытый смысл.",
            ),
        )
        for tag, name, purpose, category, props, player in cases:
            definition = Definition(f"new_{tag}_type", name, purpose, (category,), props)
            entity = Entity(
                f"new_{tag}",
                definition.id,
                scene.current,
                state={"hp": props["hp_max"]} if purpose == "actor" else {},
            )
            result = {
                "steps": [],
                "places": [],
                "check": "none",
                "queries": [],
                "catalog": {
                    "definitions": [
                        {
                            key: definition.to_dict()[key]
                            for key in ("id", "name", "kind", "categories", "properties")
                        }
                    ],
                    "entities": [
                        {
                            key: entity.to_dict()[key]
                            for key in ("id", "definition_id", "parent_id", "state")
                        }
                    ],
                    "reason": "Новая сущность становится видна в этой сцене.",
                },
            }
            answer = json.dumps(result, ensure_ascii=False)
            validate_reply(answer, scene.current)
            definitions, entities = canonical_creation((definition,), (entity,))
            session.register_catalog(
                player,
                definitions,
                entities,
                result["catalog"]["reason"],
                "authored-master-corpus",
            )
            outcome = receipt(session)
            assert entity.id in {e.id for e in session.catalog.entities}
            yield {
                "schema_version": policy,
                "task": "catalog_creation",
                "sample_id": f"registration-{group}-{tag}",
                "group_id": f"registration-{group}",
                "split": split,
                "topic": f"registration_{tag}",
                "approval_status": "authored_reference",
                "public_context": {
                    "current": scene.current,
                    "place": scene.context()["place"],
                    "actors_here": scene.context()["actors_here"],
                    "category_codes": CATEGORIES,
                },
                "engine_receipt": {
                    **outcome,
                    "source": "engine_replay",
                    "public_summary": outcome["summary"],
                },
                "player_message": player,
                "assistant_reply": answer,
            }
