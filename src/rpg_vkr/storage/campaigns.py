"""Durable per-campaign snapshots and indexed, bounded recall without replaying prose."""

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from rpg_vkr.domain.spatial import committed_travels
from rpg_vkr.storage.catalog import live_records

APPLICATION_ID = 1145980237


@dataclass(frozen=True)
class CampaignListing:
    id: str
    hero: str
    title: str
    updated_at: str
    place: str
    turns: int | None
    world_minute: int | None
    generated: bool


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class CampaignRepository:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            with self.path.open("xb"):
                created = True
        except FileExistsError:
            pass
        with closing(sqlite3.connect(self.path)) as db, db:
            if not created and db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                raise ValueError("По пути памяти находится другая база; файл не изменён.")
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS model_calls(
                    id TEXT PRIMARY KEY, campaign TEXT NOT NULL, event_type TEXT NOT NULL,
                    outcome TEXT NOT NULL, code TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS model_calls_campaign ON model_calls(campaign);
                CREATE TABLE IF NOT EXISTS campaigns(
                    id TEXT PRIMARY KEY, hero TEXT NOT NULL, title TEXT NOT NULL,
                    revision INTEGER NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL, schema_version INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS campaign_browser(
                    campaign TEXT PRIMARY KEY REFERENCES campaigns(id),
                    custom_title TEXT NOT NULL DEFAULT '',
                    archived INTEGER NOT NULL DEFAULT 0 CHECK(archived IN (0,1)),
                    place TEXT NOT NULL DEFAULT '', turns INTEGER, world_minute INTEGER,
                    generated INTEGER CHECK(generated IN (0,1)));
                CREATE TABLE IF NOT EXISTS events(
                    id TEXT PRIMARY KEY, campaign TEXT NOT NULL, turn INTEGER NOT NULL,
                    action TEXT NOT NULL, result TEXT NOT NULL, source TEXT NOT NULL,
                    payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS current_events(
                    campaign TEXT NOT NULL, turn INTEGER NOT NULL, event TEXT NOT NULL,
                    PRIMARY KEY(campaign,turn));
                CREATE TABLE IF NOT EXISTS facts(
                    id TEXT PRIMARY KEY, campaign TEXT NOT NULL, subject TEXT NOT NULL,
                    kind TEXT NOT NULL, text TEXT NOT NULL, search_text TEXT NOT NULL,
                    importance INTEGER NOT NULL, private INTEGER NOT NULL, turn INTEGER NOT NULL,
                    source TEXT NOT NULL, active INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS facts_recall
                    ON facts(campaign,active,private,importance);
                CREATE INDEX IF NOT EXISTS facts_subject ON facts(campaign,subject,active);
                CREATE TABLE IF NOT EXISTS diary(
                    campaign TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
                    text TEXT NOT NULL,
                    place TEXT NOT NULL, turn INTEGER NOT NULL, pinned INTEGER NOT NULL,
                    search_text TEXT NOT NULL,
                    PRIMARY KEY(campaign,id));
                CREATE TABLE IF NOT EXISTS entity_cards(
                    campaign TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
                    place TEXT NOT NULL, payload TEXT NOT NULL, search_text TEXT NOT NULL,
                    PRIMARY KEY(campaign,id));
                CREATE INDEX IF NOT EXISTS cards_place ON entity_cards(campaign,place);
                CREATE TABLE IF NOT EXISTS transcripts(
                    campaign TEXT NOT NULL, ordinal INTEGER NOT NULL, turn INTEGER NOT NULL,
                    text TEXT NOT NULL, search_text TEXT NOT NULL,
                    PRIMARY KEY(campaign,ordinal));
                CREATE INDEX IF NOT EXISTS transcripts_turn ON transcripts(campaign,turn);
                CREATE TABLE IF NOT EXISTS geography(
                    campaign TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS travel_events(
                    campaign TEXT NOT NULL, turn INTEGER NOT NULL, ordinal INTEGER NOT NULL,
                    route TEXT NOT NULL, origin TEXT NOT NULL, destination TEXT NOT NULL,
                    PRIMARY KEY(campaign,turn,ordinal));
                CREATE TABLE IF NOT EXISTS generation_checkpoints(
                    campaign TEXT PRIMARY KEY, input_signature TEXT NOT NULL,
                    payload_digest TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS generation_stages(
                    campaign TEXT NOT NULL, input_signature TEXT NOT NULL,
                    revision INTEGER NOT NULL, stage INTEGER NOT NULL CHECK(stage BETWEEN 1 AND 8),
                    payload_digest TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(campaign,input_signature,revision,stage));
            """)
        self._last_token = None
        self._retained = None

    @staticmethod
    def identity(session):
        return session.campaign.world_id + ":" + session.campaign.hero_id

    def record_model_call(self, session, event):
        # Store only an explicit safe projection, never arbitrary client payloads.
        fields = {
            "id",
            "turn_id",
            "timestamp_utc",
            "event_type",
            "stage",
            "attempt",
            "model",
            "elapsed_ms",
            "outcome",
            "code",
            "reason",
            "finish_reason",
            "usage",
            "tool_calls_completed",
            "context_trace",
            "warnings",
            "world_committed",
        }
        value = {k: v for k, v in event.items() if k in fields}
        if value.get("event_type") not in {"model_response", "prose_validation"}:
            raise ValueError("Unknown model metric")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO model_calls VALUES (?,?,?,?,?,?)",
                (
                    value["id"],
                    self.identity(session),
                    value["event_type"],
                    value["outcome"],
                    value.get("code", ""),
                    dump(value),
                ),
            )

    def model_stats(self, session):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT event_type,outcome,code,COUNT(*) FROM model_calls "
                "WHERE campaign=? GROUP BY event_type,outcome,code",
                (self.identity(session),),
            ).fetchall()
        return [{"event_type": t, "outcome": o, "code": c, "count": n} for t, o, c, n in rows]

    def model_context_traces(self, session):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT payload FROM model_calls WHERE campaign=? AND event_type='model_response' "
                "AND json_type(payload,'$.context_trace')='object' ORDER BY rowid DESC LIMIT 12",
                (self.identity(session),),
            ).fetchall()
        fields = (
            "turn_id",
            "stage",
            "model",
            "outcome",
            "usage",
            "context_trace",
            "tool_calls_completed",
        )
        return [
            {key: row.get(key) for key in fields} for (raw,) in rows if (row := json.loads(raw))
        ]

    def checkpoint_seed(self, session, seed):
        from rpg_vkr.domain.adventure import input_signature

        expected = input_signature(session.campaign, session.progress.class_id)
        if session.generated_world or seed.signature != expected:
            raise ValueError("Контрольная точка относится к другой анкете.")
        payload = dump(seed.to_dict())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO generation_checkpoints VALUES(?,?,?,?)",
                (
                    self.identity(session),
                    expected,
                    hashlib.sha256(payload.encode()).hexdigest(),
                    payload,
                ),
            )

    def generation_seed(self, session):
        from rpg_vkr.domain.adventure import WorldSeed, input_signature

        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT input_signature,payload_digest,payload FROM generation_checkpoints "
                "WHERE campaign=?",
                (self.identity(session),),
            ).fetchone()
        if not row or row[0] != input_signature(session.campaign, session.progress.class_id):
            return None
        raw = row[2].encode()
        if len(raw) > 4 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != row[1]:
            raise ValueError("Контрольная точка мира повреждена.")
        seed = WorldSeed.from_dict(json.loads(raw))
        if seed.signature != row[0]:
            raise ValueError("Контрольная точка мира не соответствует анкете.")
        return seed

    def generation_stages(self, session):
        if session.generated_world:
            return []
        with closing(sqlite3.connect(self.path)) as db:
            return self._read_generation_stages(db, session, self._generation_key(session))

    def _generation_key(self, session):
        from rpg_vkr.domain.genesis import REVISION, profile

        signature = hashlib.sha256(dump(profile(session)).encode()).hexdigest()
        return self.identity(session), signature, REVISION

    def _read_generation_stages(self, db, session, key):
        from rpg_vkr.domain.genesis import validate_stage

        rows = db.execute(
            "SELECT stage,payload_digest,payload FROM generation_stages "
            "WHERE campaign=? AND input_signature=? AND revision=? ORDER BY stage",
            key,
        )
        stages = []
        for step, digest, raw in rows:
            body = raw.encode()
            if (
                step != len(stages) + 1
                or len(body) > 256 * 1024
                or hashlib.sha256(body).hexdigest() != digest
            ):
                raise ValueError("Повреждена контрольная точка этапа генерации.")
            value = json.loads(body)
            validate_stage(step, value, stages, session)
            stages.append(value)
        return stages

    def checkpoint_stage(self, session, step, value):
        from rpg_vkr.domain.genesis import validate_stage

        raw = dump(value)
        body = raw.encode()
        if session.generated_world or len(body) > 256 * 1024:
            raise ValueError("Этап слишком велик или мир уже создан.")
        key = self._generation_key(session)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            stages = self._read_generation_stages(db, session, key)
            if 1 <= step <= len(stages) and stages[step - 1] == value:
                return
            if step != len(stages) + 1:
                raise ValueError("Этот этап уже записан или пропущен предыдущий этап.")
            validate_stage(step, value, stages, session)
            db.execute(
                "INSERT INTO generation_stages VALUES(?,?,?,?,?,?)",
                (*key, step, hashlib.sha256(body).hexdigest(), raw),
            )

    def sync(self, session):
        token = (
            id(session),
            len(session.turns),
            len(session.narrations),
            id(session.world),
            id(session.character),
            id(session.catalog),
            id(session.interactive_world),
            id(session.chronicle),
            session._d20_progress,
        )
        if token == self._last_token:
            return
        payload = dump(session.to_dict())
        if len(payload.encode()) > 32 * 1024 * 1024:
            raise ValueError("Снимок кампании превысил 32 МБ; сохраните отдельный архив.")
        digest = hashlib.sha256(payload.encode()).hexdigest()
        campaign = self.identity(session)
        title = (
            session.chronicle.seed.title
            if session.generated_world
            else "Мир ещё не создан"
            if session.progress.enabled
            else "Учебная кампания"
        )
        types, entities = live_records(session)
        with closing(sqlite3.connect(self.path)) as db, db:
            previous = db.execute(
                "SELECT revision,digest FROM campaigns WHERE id=?", (campaign,)
            ).fetchone()
            if previous and previous[1] == digest:
                db.execute("UPDATE campaigns SET title=? WHERE id=?", (title, campaign))
                self._index_campaign(db, session, campaign)
                self._last_token = token
                self._retained = (
                    session,
                    session.world,
                    session.character,
                    session.catalog,
                    session.interactive_world,
                    session.chronicle,
                )
                return
            revision = previous[0] + 1 if previous else 1
            db.execute(
                "INSERT INTO campaigns VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET hero=excluded.hero,title=excluded.title,"
                "revision=excluded.revision,digest=excluded.digest,payload=excluded.payload,"
                "updated_at=excluded.updated_at,schema_version=excluded.schema_version",
                (
                    campaign,
                    session.character.name,
                    title,
                    revision,
                    digest,
                    payload,
                    datetime.now(UTC).isoformat(),
                    session.schema_version,
                ),
            )
            self._index_campaign(db, session, campaign)
            db.execute("DELETE FROM current_events WHERE campaign=?", (campaign,))
            db.execute("DELETE FROM transcripts WHERE campaign=?", (campaign,))
            if session.generated_world:
                db.execute("DELETE FROM generation_checkpoints WHERE campaign=?", (campaign,))
                db.execute("DELETE FROM generation_stages WHERE campaign=?", (campaign,))
            state = session.interactive_world
            if state and state.spatial is not None:
                db.execute(
                    "INSERT OR REPLACE INTO geography VALUES(?,?,?)",
                    (
                        campaign,
                        revision,
                        dump(
                            {
                                "places": [asdict(p) for p in state.places],
                                "routes": [route.to_dict() for route in state.spatial.routes],
                                "current": state.current,
                                "visited": sorted(session.visited_places),
                                "surveys": [asdict(s) for s in state.spatial.surveys],
                                **(
                                    {"positions": [asdict(p) for p in state.spatial.positions]}
                                    if state.spatial.positions
                                    else {}
                                ),
                            }
                        ),
                    ),
                )
                db.execute("DELETE FROM travel_events WHERE campaign=?", (campaign,))
                db.executemany(
                    "INSERT INTO travel_events VALUES(?,?,?,?,?,?)",
                    [
                        (campaign, index, ordinal, move.route_id, move.origin, move.destination)
                        for index, turn in enumerate(session.turns, 1)
                        for ordinal, move in enumerate(committed_travels(turn), 1)
                    ],
                )
            else:
                db.execute("DELETE FROM geography WHERE campaign=?", (campaign,))
                db.execute("DELETE FROM travel_events WHERE campaign=?", (campaign,))
            db.executemany(
                "INSERT INTO transcripts VALUES (?,?,?,?,?)",
                [
                    (campaign, i, n.turn_index, n.text, n.text.casefold())
                    for i, n in enumerate(session.narrations)
                ],
            )
            chain = campaign
            for i, turn in enumerate(session._plain_dict()["turns"], 1):
                raw = dump(turn)
                chain = hashlib.sha256((chain + raw).encode()).hexdigest()
                db.execute(
                    "INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?)",
                    (
                        chain,
                        campaign,
                        i,
                        turn["action"],
                        turn["text"],
                        "story" if turn["scene"] else "engine",
                        raw,
                    ),
                )
                db.execute("INSERT INTO current_events VALUES (?,?,?)", (campaign, i, chain))
            db.execute("UPDATE facts SET active=0 WHERE campaign=?", (campaign,))
            for note in session.chronicle.memories if session.chronicle else ():
                fact_id = hashlib.sha256((campaign + dump(asdict(note))).encode()).hexdigest()
                db.execute(
                    "INSERT OR REPLACE INTO facts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        fact_id,
                        campaign,
                        note.subject,
                        note.kind,
                        note.text,
                        (note.subject + " " + note.text).casefold(),
                        note.importance,
                        int(note.private),
                        note.turn,
                        note.source,
                        1,
                    ),
                )
            db.execute("DELETE FROM diary WHERE campaign=?", (campaign,))
            for entry in session.chronicle.entries if session.chronicle else ():
                db.execute(
                    "INSERT INTO diary VALUES (?,?,?,?,?,?,?,?)",
                    (
                        campaign,
                        entry.id,
                        entry.title,
                        entry.text,
                        entry.place,
                        entry.turn,
                        int(entry.pinned),
                        (entry.title + " " + entry.text + " " + entry.place).casefold(),
                    ),
                )
            db.execute("DELETE FROM entity_cards WHERE campaign=?", (campaign,))
            db.executemany(
                "INSERT INTO entity_cards VALUES (?,?,?,?,?,?)",
                [
                    (
                        campaign,
                        e["id"],
                        types[e["definition_id"]]["kind"],
                        e["parent_id"],
                        dump({"definition": types[e["definition_id"]], "entity": e}),
                        (
                            e["id"]
                            + " "
                            + types[e["definition_id"]]["name"]
                            + " "
                            + str(e["state"].get("life", ""))
                        ).casefold(),
                    )
                    for e in entities.values()
                ],
            )
        self._last_token = token
        self._retained = (
            session,
            session.world,
            session.character,
            session.catalog,
            session.interactive_world,
            session.chronicle,
        )

    def recall(self, session, text, *, private=False, budget=10000):
        if (
            not isinstance(text, str)
            or len(text) > 6000
            or type(budget) is not int
            or not 1000 <= budget <= 16000
        ):
            raise ValueError("Неверный запрос памяти.")
        self.sync(session)
        campaign = self.identity(session)
        tokens = list(dict.fromkeys(re.findall(r"[a-zа-яё0-9_]{3,}", text.casefold())))[:10]
        terms = " OR ".join("search_text LIKE ?" for _ in tokens) or "0"
        parameters = ["%" + t + "%" for t in tokens]
        with closing(sqlite3.connect(self.path)) as db:
            facts = db.execute(
                "SELECT subject,kind,text,importance,turn,source FROM facts "
                "WHERE campaign=? AND active=1 AND (? OR private=0) AND "
                f"(importance>=4 OR {terms}) ORDER BY importance DESC,turn DESC LIMIT 12",
                (campaign, int(private), *parameters),
            ).fetchall()
            diary = db.execute(
                "SELECT title,text,place,turn FROM diary WHERE campaign=? "
                f"AND (pinned=1 OR {terms}) "
                "ORDER BY pinned DESC,turn DESC LIMIT 5",
                (campaign, *parameters),
            ).fetchall()
            cards = db.execute(
                "SELECT payload,place FROM entity_cards WHERE campaign=? AND "
                f"(place=? OR {terms}) ORDER BY (place=?) DESC LIMIT 8",
                (campaign, session.current_place_id, *parameters, session.current_place_id),
            ).fetchall()
            recent = db.execute(
                "SELECT e.action,e.result,e.source FROM current_events c JOIN "
                "events e ON e.id=c.event "
                "WHERE c.campaign=? ORDER BY c.turn DESC LIMIT 3",
                (campaign,),
            ).fetchall()
            conversations = db.execute(
                "SELECT turn,text FROM transcripts WHERE campaign=? AND "
                f"({terms}) ORDER BY turn DESC LIMIT 3",
                (campaign, *parameters),
            ).fetchall()
        result = {
            "entity_states": [],
            "past_conversations": [
                {"turn": t, "text": s[:700], "source": "recorded-narration"}
                for t, s in conversations
            ],
            "facts": [
                dict(
                    zip(("subject", "kind", "text", "importance", "turn", "source"), r, strict=True)
                )
                for r in facts
            ],
            "hero_notes": [
                dict(
                    zip(
                        ("title", "text", "place", "turn"),
                        (r[0], r[1][:700], r[2], r[3]),
                        strict=True,
                    )
                )
                for r in diary
            ],
            "recent": [
                {"player": a[:250], "result": b[:450], "source": s} for a, b, s in reversed(recent)
            ],
        }
        for raw, place in cards:
            card = json.loads(raw)
            if not private and place not in {*session.visited_places, "hero"}:
                continue
            if not private and card["definition"]["kind"] == "actor":
                card["definition"]["properties"] = {
                    k: v
                    for k, v in card["definition"]["properties"].items()
                    if k in {"appearance", "public_description", "ancestry"}
                }
                card["definition"]["loot"] = []
                card["entity"]["state"] = {
                    k: v
                    for k, v in card["entity"]["state"].items()
                    if k in {"life", "disposition", "public_description"}
                }
            result["entity_states"].append(card)
        if private and session.generated_world:
            seed = session.chronicle.seed
            result["private_plot"] = seed.private_plot
            if seed.canon:
                background, _, factions, economy, _, region = seed.canon["stages"]
                result["world_canon"] = {
                    "laws": background["laws"],
                    "local_economy": next(
                        row for row in economy["economy"] if row["territory"] == region["territory"]
                    ),
                    "local_factions": [
                        row
                        for row in factions["factions"]
                        if row["territory"] == region["territory"]
                    ][:3],
                }
        for key in ("recent", "past_conversations", "entity_states", "facts", "hero_notes"):
            while len(dump(result)) > budget and result[key]:
                result[key].pop()
        if len(dump(result)) > budget:
            result["private_plot"] = result.get("private_plot", "")[: budget // 2]
        if len(dump(result)) > budget:
            result.pop("world_canon", None)
        return result

    def list_campaigns(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT id,hero,title,updated_at FROM campaigns ORDER BY updated_at DESC LIMIT 50"
            ).fetchall()

    @staticmethod
    def _index_campaign(db, session, campaign):
        generated = session.generated_world
        db.execute(
            """INSERT INTO campaign_browser(campaign,place,turns,world_minute,generated)
               VALUES(?,?,?,?,?)
               ON CONFLICT(campaign) DO UPDATE SET place=excluded.place,turns=excluded.turns,
                   world_minute=excluded.world_minute,generated=excluded.generated""",
            (
                campaign,
                session.current_place_name if generated else "",
                len(session.turns),
                session.world_minute if generated else None,
                int(generated),
            ),
        )

    def browse(self, query="", *, archived=False, generated_only=False, limit=50):
        query = " ".join(query.casefold().split())[:160]
        with closing(sqlite3.connect(self.path)) as db:
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            rows = db.execute(
                """WITH records AS (
                   SELECT c.id,c.hero,COALESCE(NULLIF(b.custom_title,''),c.title) AS title,
                          c.updated_at,COALESCE(NULLIF(b.place,''),(
                              SELECT json_extract(p.value,'$.name')
                              FROM json_each(g.payload,'$.places') p
                              WHERE json_extract(p.value,'$.id')=json_extract(g.payload,'$.current')
                              LIMIT 1
                          ), CASE WHEN b.generated IS NULL AND json_valid(c.payload) THEN (
                              SELECT json_extract(p.value,'$.name')
                              FROM json_each(COALESCE(
                                  json_extract(c.payload,'$.interactive_world.places'),
                                  json_extract(c.payload,'$.snapshot.interactive_world.places')
                              )) p
                              WHERE json_extract(p.value,'$.id')=COALESCE(
                                  json_extract(c.payload,'$.interactive_world.current'),
                                  json_extract(c.payload,'$.snapshot.interactive_world.current'))
                              LIMIT 1
                          ) END,'') AS place,
                          COALESCE(b.turns,CASE WHEN json_valid(c.payload)
                              THEN COALESCE(
                                  json_array_length(c.payload,'$.turns'),
                                  json_array_length(c.payload,'$.snapshot.turns')
                              ) END) AS turns,
                          CASE WHEN b.generated IS NOT NULL THEN b.world_minute
                              WHEN json_valid(c.payload)
                              THEN COALESCE(json_extract(c.payload,'$.gameplay.state.minute'),
                                            json_extract(c.payload,'$.snapshot.gameplay.state.minute'))
                              END AS minute,
                          COALESCE(b.generated,CASE WHEN json_valid(c.payload) THEN
                              json_type(c.payload,'$.chronicle.seed') IS 'object' OR
                              json_type(c.payload,'$.snapshot.chronicle.seed') IS 'object'
                              ELSE 0 END) AS generated
                   FROM campaigns c LEFT JOIN campaign_browser b ON b.campaign=c.id
                   LEFT JOIN geography g ON g.campaign=c.id
                   WHERE COALESCE(b.archived,0)=?
                )
                SELECT * FROM records WHERE (?=0 OR generated=1) AND (
                    ?='' OR instr(casefold(title),?) OR instr(casefold(hero),?)
                         OR instr(casefold(place),?)
                )
                ORDER BY updated_at DESC,id LIMIT ?""",
                (int(archived), int(generated_only), query, query, query, query, limit),
            ).fetchall()
        return [CampaignListing(*row[:-1], bool(row[-1])) for row in rows]

    def is_archived(self, campaign):
        with closing(sqlite3.connect(self.path)) as db:
            return (
                db.execute(
                    "SELECT 1 FROM campaign_browser WHERE campaign=? AND archived=1", (campaign,)
                ).fetchone()
                is not None
            )

    def rename_campaign(self, campaign, title):
        title = " ".join(title.split())
        if not 1 <= len(title) <= 100:
            raise ValueError("Название должно содержать от 1 до 100 символов.")
        self._update_browser(campaign, "custom_title", title)

    def archive_campaign(self, campaign, archived):
        self._update_browser(campaign, "archived", int(archived))

    def _update_browser(self, campaign, field, value):
        with closing(sqlite3.connect(self.path)) as db, db:
            result = db.execute(
                f"INSERT INTO campaign_browser(campaign,{field}) "
                "SELECT id,? FROM campaigns WHERE id=? "
                f"ON CONFLICT(campaign) DO UPDATE SET {field}=excluded.{field}",
                (value, campaign),
            )
            if not result.rowcount:
                raise ValueError("Кампания отсутствует.")

    def backup(self, path):
        target = Path(path)
        source = self.path.resolve().as_uri() + "?mode=ro"
        with target.open("xb"):
            pass
        deadline = time.monotonic() + 30

        def progress(*_):
            if time.monotonic() >= deadline:
                raise TimeoutError("Истекло время резервного копирования SQLite.")

        try:
            with (
                closing(sqlite3.connect(source, uri=True)) as live,
                closing(sqlite3.connect(target)) as copy,
            ):
                if live.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                    raise ValueError("Выбрана другая база.")
                live.backup(copy, pages=128, progress=progress)
                if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("Копия SQLite не прошла проверку.")
        except Exception:
            target.unlink(missing_ok=True)
            raise

    def geography(self, id):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT revision,payload FROM geography WHERE campaign=?", (id,)
            ).fetchone()
            if row is None:
                return None
            moves = [
                {
                    "turn": index,
                    "step": ordinal,
                    "route": route,
                    "origin": origin,
                    "destination": destination,
                }
                for index, ordinal, route, origin, destination in db.execute(
                    "SELECT turn,ordinal,route,origin,destination FROM travel_events "
                    "WHERE campaign=? ORDER BY turn,ordinal",
                    (id,),
                )
            ]
        return json.loads(row[1]) | {"revision": row[0], "travel": moves}

    def load(self, id, *, allow_archived=True):
        from rpg_vkr.application import Session

        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT c.payload,c.digest,c.schema_version,COALESCE(b.archived,0) "
                "FROM campaigns c LEFT JOIN campaign_browser b ON b.campaign=c.id WHERE c.id=?",
                (id,),
            ).fetchone()
        if row and row[3] and not allow_archived:
            raise ValueError("Восстановите кампанию из архива перед загрузкой.")
        if (
            not row
            or len(row[0].encode()) > 32 * 1024 * 1024
            or hashlib.sha256(row[0].encode()).hexdigest() != row[1]
        ):
            raise ValueError("Снимок кампании отсутствует или повреждён.")
        return Session.from_dict(json.loads(row[0]), version=row[2])
