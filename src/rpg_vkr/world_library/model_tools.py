"""Read-only catalog tools for the model runtime."""

import sqlite3
from contextlib import closing
from pathlib import Path

from rpg_vkr.model_runtime.lmstudio import RuntimeFailure
from rpg_vkr.model_runtime.tools import ReadTool
from rpg_vkr.world_library.model import normalized
from rpg_vkr.world_library.store import Library

EQUIPMENT = "reference.source_equipment"
EQUIPMENT_ALIASES = {
    "походный рюкзак": ("рюкзак",),
    "полуторный меч": ("длинный меч",),
    "масляный фонарь": ("фонарь, закрытый", "фонарь, направленный"),
}


def _card_name(record):
    return normalized(record["name"]).rsplit(" · ", 1)[0]


def _lookup_name(library, query, category, limit):
    term = normalized(query)
    aliases = EQUIPMENT_ALIASES.get(term)
    if aliases and (not category or EQUIPMENT == category or EQUIPMENT.startswith(category + ".")):
        candidates = []
        for name in aliases:
            candidates.extend(
                record
                for record in library.search(name, EQUIPMENT, limit, prefer_name=True)
                if _card_name(record) == name
            )
        if candidates:
            return candidates, len(candidates) > 1
    records = library.search(query, category, limit, prefer_name=True)
    exact_names = [record for record in records if _card_name(record) == term]
    return records, len(exact_names or records) > 1


def catalog_tools(path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"

    def card(library, record, revision=None):
        return {
            "id": record["id"],
            "revision": library.revision(record["id"]) if revision is None else revision,
            "category": record["category"],
            "name": record["name"],
        }

    def lookup(args):
        query = args.get("query")
        category = args.get("category", "")
        limit = args.get("limit", 5)
        if (
            args.keys() - {"query", "category", "limit"}
            or not isinstance(query, str)
            or not 1 <= len(query.strip()) <= 180
            or not isinstance(category, str)
            or len(category) > 100
            or type(limit) is not int
            or not 1 <= limit <= 10
        ):
            raise RuntimeFailure("invalid_tool_arguments")
        try:
            with closing(Library(sqlite3.connect(uri, uri=True, timeout=0.15))) as library:
                # One snapshot for search results and their revisions.
                library.execute("PRAGMA query_only=ON")
                library.execute("BEGIN")
                try:
                    exact = library.get(query.strip())
                except KeyError:
                    exact = None
                if exact is not None:
                    exact_category = exact["category"]
                    records = (
                        [exact]
                        if not category
                        or exact_category == category
                        or exact_category.startswith(category + ".")
                        else []
                    )
                    ambiguous = False
                else:
                    records, ambiguous = _lookup_name(library, query, category, max(limit, 2))
                matches = [card(library, record) for record in records[:limit]]
        except sqlite3.Error as exc:
            raise RuntimeFailure("catalog_unavailable") from exc
        status = "ambiguous" if ambiguous else "matches" if matches else "no_match"
        return {"status": status, "matches": matches}

    def get(args):
        identifier = args.get("id")
        revision = args.get("revision")
        if (
            args.keys() - {"id", "revision"}
            or not isinstance(identifier, str)
            or not 1 <= len(identifier) <= 180
            or ("revision" in args and (type(revision) is not int or not 1 <= revision < 2**63))
        ):
            raise RuntimeFailure("invalid_tool_arguments")
        try:
            with closing(Library(sqlite3.connect(uri, uri=True, timeout=0.15))) as library:
                library.execute("PRAGMA query_only=ON")
                library.execute("BEGIN")
                record = library.get(identifier, revision)
                result = card(library, record, revision)
        except KeyError:
            return {"status": "no_match"}
        except sqlite3.Error as exc:
            raise RuntimeFailure("catalog_unavailable") from exc
        attributes = record["attributes"]
        facts = attributes.get("facts", [])
        if not isinstance(facts, list):
            facts = []
        result["facts"] = [
            {"field": fact["field"], "value": fact["value"]}
            for fact in facts[:16]
            if isinstance(fact, dict)
            and isinstance(fact.get("field"), str)
            and len(fact["field"]) <= 100
            and isinstance(fact.get("value"), str)
            and len(fact["value"]) <= 300
        ]
        for key in ("source_name", "source_url", "source_asset_sha256"):
            value = attributes.get(key)
            if isinstance(value, str) and value:
                result[key] = value
        return {"status": "match", "record": result}

    return {
        "catalog_lookup": ReadTool(
            "Ищет действующие шаблоны каталога по ID, названию или псевдониму.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 180},
                    "category": {"type": "string", "maxLength": 100},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            lookup,
        ),
        "catalog_get": ReadTool(
            "Читает точную версию карточки по ID, её исходные поля и происхождение.",
            {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 180},
                    "revision": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1},
                },
                "required": ["id"],
                "additionalProperties": False,
            },
            get,
        ),
    }
