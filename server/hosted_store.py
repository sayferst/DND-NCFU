"""Private canonical sessions and idempotent jobs. Public APIs never accept snapshots."""

import hashlib
import json
from uuid import uuid4

from server.campaign_accounts import check_id
from server.gateway import Denied

KINDS = frozenset({"create", "world", "action", "narrate", "restore"})


def encoded(value, limit):
    text = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    if len(text.encode("utf-8")) > limit:
        raise Denied(413, "request_size")
    return text


class HostedStore:
    def __init__(self, accounts):
        self.accounts = accounts
        with accounts.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS hosted_session(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES account(name),
                    version INTEGER NOT NULL DEFAULT 0, body TEXT, public_view TEXT,
                    hero TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '', world_id TEXT NOT NULL DEFAULT '',
                    generated INTEGER NOT NULL DEFAULT 0,
                    created INTEGER NOT NULL, updated INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS hosted_session_owner
                    ON hosted_session(owner,updated);
                CREATE TABLE IF NOT EXISTS hosted_job(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES account(name),
                    operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    session_id TEXT NOT NULL REFERENCES hosted_session(id),
                    kind TEXT NOT NULL, payload TEXT NOT NULL, base_version INTEGER NOT NULL,
                    lease TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'queued'
                        CHECK(status IN ('queued','running','done','failed')),
                    progress TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                    confirmation TEXT NOT NULL DEFAULT '{}',
                    committed_version INTEGER, created INTEGER NOT NULL, updated INTEGER NOT NULL,
                    UNIQUE(owner,operation)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS hosted_one_pending
                    ON hosted_job(owner) WHERE status IN ('queued','running');
                CREATE TABLE IF NOT EXISTS hosted_checkpoint(
                    session_id TEXT NOT NULL REFERENCES hosted_session(id),
                    slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 3),
                    body TEXT NOT NULL, created INTEGER NOT NULL,
                    PRIMARY KEY(session_id,slot)
                );
            """)
            if "confirmation" not in {
                row[1] for row in db.execute("PRAGMA table_info(hosted_job)")
            }:
                db.execute(
                    "ALTER TABLE hosted_job ADD COLUMN confirmation TEXT NOT NULL DEFAULT '{}'"
                )

    def recover_pending(self):
        """Only the sole active host calls this after binding its public listener."""
        with self.accounts.transaction() as db:
            db.execute(
                "UPDATE hosted_job SET status='failed',error='server_restarted',updated=? "
                "WHERE status IN ('queued','running')",
                (self.accounts.now(),),
            )

    def _session(self, db, owner, identity, *, public=False):
        check_id(identity)
        fields = "id,version,public_view,body IS NOT NULL AS ready" if public else "*"
        row = db.execute(
            f"SELECT {fields} FROM hosted_session WHERE id=? AND owner=?", (identity, owner)
        ).fetchone()
        if row is None:
            raise Denied(404, "session_not_found")
        return row

    @staticmethod
    def _metadata(row):
        return {
            key: row[key]
            for key in ("id", "version", "hero", "title", "location", "generated", "updated")
        }

    def list_sessions(self, token):
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            return {
                "sessions": [
                    self._metadata(row)
                    for row in db.execute(
                        "SELECT id,version,hero,title,location,generated,updated "
                        "FROM hosted_session WHERE owner=? AND body IS NOT NULL "
                        "ORDER BY updated DESC LIMIT 100",
                        (actor["name"],),
                    )
                ]
            }

    def view(self, token, identity):
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            row = self._session(db, actor["name"], identity, public=True)
            if not row["ready"]:
                raise Denied(409, "session_not_ready")
            return json.loads(row["public_view"]) | {
                "session_id": identity,
                "version": row["version"],
            }

    def private_session(self, token, identity):
        """Internal runtime helper, deliberately absent from public route maps."""
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            return dict(self._session(db, actor["name"], identity))

    def accept(self, token, operation, identity, kind, payload, version, *, lease=""):
        check_id(operation)
        if kind not in KINDS or not isinstance(payload, dict):
            raise Denied(400, "invalid_job")
        if type(version) is not int or version < 0:
            raise Denied(400, "invalid_version")
        if kind == "create" and (identity or version):
            raise Denied(400, "invalid_job")
        text = encoded(payload, 16 * 1024)
        fingerprint = hashlib.sha256(
            encoded([identity, kind, payload, version], 20 * 1024).encode("utf-8")
        ).hexdigest()
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            owner = actor["name"]
            prior = db.execute(
                "SELECT * FROM hosted_job WHERE owner=? AND operation=?", (owner, operation)
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise Denied(409, "operation_conflict")
                return {"job_id": prior["id"], "session_id": prior["session_id"], "new": False}
            self.accounts._settle(db, owner, self.accounts.now())
            if self.accounts._profile(db, owner)["remaining_ms"] == 0:
                raise Denied(403, "time_exhausted")
            if db.execute(
                "SELECT 1 FROM hosted_job WHERE owner=? AND status IN ('queued','running')",
                (owner,),
            ).fetchone():
                raise Denied(409, "action_pending")
            if (
                db.execute(
                    "SELECT count(*) FROM hosted_job WHERE status IN ('queued','running')"
                ).fetchone()[0]
                >= 8
            ):
                raise Denied(503, "host_queue_full")
            now = self.accounts.now()
            if kind == "create":
                identity = uuid4().hex
                db.execute(
                    "INSERT INTO hosted_session(id,owner,created,updated) VALUES(?,?,?,?)",
                    (identity, owner, now, now),
                )
            else:
                row = self._session(db, owner, identity)
                if row["body"] is None or row["version"] != version:
                    raise Denied(409, "stale_session")
            job = uuid4().hex
            db.execute(
                "INSERT INTO hosted_job(id,owner,operation,fingerprint,session_id,kind,payload,"
                "base_version,lease,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job,
                    owner,
                    operation,
                    fingerprint,
                    identity,
                    kind,
                    text,
                    version,
                    lease,
                    now,
                    now,
                ),
            )
            return {"job_id": job, "session_id": identity, "new": True}

    def _job(self, db, owner, identity):
        check_id(identity)
        row = db.execute(
            "SELECT * FROM hosted_job WHERE id=? AND owner=?", (identity, owner)
        ).fetchone()
        if row is None:
            raise Denied(404, "job_not_found")
        return row

    def status(self, token, identity):
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            row = self._job(db, actor["name"], identity)
            result = {
                "job_id": identity,
                "session_id": row["session_id"],
                "status": row["status"],
                "progress": row["progress"],
                "error": row["error"],
                "committed_version": row["committed_version"],
            }
            confirmation = json.loads(row["confirmation"])
            if row["status"] == "running" and confirmation.get("answer", False) is None:
                result["confirmation"] = confirmation
            if row["status"] == "done":
                session = self._session(db, actor["name"], row["session_id"], public=True)
                result["view"] = json.loads(session["public_view"]) | {
                    "session_id": session["id"],
                    "version": session["version"],
                }
            elif row["status"] == "failed" and row["kind"] == "action":
                result["original_text"] = json.loads(row["payload"]).get("text", "")
            return result

    def pending(self, token):
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            row = db.execute(
                "SELECT id,session_id,kind FROM hosted_job WHERE owner=? "
                "AND status IN ('queued','running') ORDER BY created DESC LIMIT 1",
                (actor["name"],),
            ).fetchone()
            return {"job": dict(row) if row else None}

    def cancel(self, token, identity):
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            job = self._job(db, actor["name"], identity)
            if job["status"] in {"queued", "running"}:
                db.execute(
                    "UPDATE hosted_job SET status='failed',error='action_cancelled',updated=? "
                    "WHERE id=?",
                    (self.accounts.now(), identity),
                )
            return {"job_id": identity, "committed": job["status"] == "done"}

    def start(self, token, identity):
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            job = self._job(db, actor["name"], identity)
            if job["status"] != "queued":
                raise Denied(409, "job_not_queued")
            session = self._session(db, actor["name"], job["session_id"])
            if session["version"] != job["base_version"]:
                raise Denied(409, "stale_session")
            db.execute(
                "UPDATE hosted_job SET status='running',updated=? WHERE id=?",
                (self.accounts.now(), identity),
            )
            return {"job": dict(job), "session": dict(session)}

    def progress(self, identity, message):
        with self.accounts.transaction() as db:
            db.execute(
                "UPDATE hosted_job SET progress=?,updated=? WHERE id=? AND status='running'",
                (message[:300], self.accounts.now(), identity),
            )

    def complete(self, token, identity, body, public_view, metadata):
        snapshot = encoded(body, 32 * 1024 * 1024)
        view = encoded(public_view, 1024 * 1024)
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            job = self._job(db, actor["name"], identity)
            if job["status"] == "done":
                return job["committed_version"]
            if job["status"] != "running":
                raise Denied(409, "job_not_running")
            version = job["base_version"] + 1
            if not db.execute(
                "UPDATE hosted_session SET body=?,public_view=?,version=?,hero=?,title=?,"
                "location=?,world_id=?,generated=?,updated=? WHERE id=? AND version=?",
                (
                    snapshot,
                    view,
                    version,
                    metadata["hero"],
                    metadata["title"],
                    metadata["location"],
                    metadata["world_id"],
                    int(metadata["generated"]),
                    self.accounts.now(),
                    job["session_id"],
                    job["base_version"],
                ),
            ).rowcount:
                raise Denied(409, "stale_session")
            db.execute(
                "UPDATE hosted_job SET status='done',committed_version=?,updated=? WHERE id=?",
                (version, self.accounts.now(), identity),
            )
            return version

    def fail(self, identity, code):
        with self.accounts.transaction() as db:
            now = self.accounts.now()
            job = db.execute(
                "SELECT owner,kind,lease FROM hosted_job "
                "WHERE id=? AND status IN ('queued','running')",
                (identity,),
            ).fetchone()
            if job is None:
                return
            db.execute(
                "UPDATE hosted_job SET status='failed',error=?,updated=? WHERE id=? "
                "AND status IN ('queued','running')",
                (code[:80], now, identity),
            )
            if job["kind"] == "world" and job["lease"]:
                active = db.execute(
                    "SELECT 1 FROM play "
                    "WHERE id=? AND owner=? AND closed IS NULL",
                    (job["lease"], job["owner"]),
                ).fetchone()
                if active:
                    self.accounts._settle(
                        db, job["owner"], now, close="world_failed"
                    )

    def ask_confirmation(self, identity, question):
        nonce = uuid4().hex
        with self.accounts.transaction() as db:
            if not db.execute(
                "UPDATE hosted_job SET confirmation=? WHERE id=? AND status='running'",
                (encoded({"nonce": nonce, "question": question, "answer": None}, 24_000), identity),
            ).rowcount:
                raise Denied(409, "job_not_running")
        return nonce

    def answer_confirmation(self, token, identity, nonce, answer):
        check_id(nonce)
        if type(answer) is not bool:
            raise Denied(400, "invalid_confirmation")
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            job = self._job(db, actor["name"], identity)
            confirmation = json.loads(job["confirmation"])
            if confirmation.get("nonce") != nonce:
                raise Denied(409, "confirmation_changed")
            if confirmation["answer"] is not None:
                if confirmation["answer"] != answer:
                    raise Denied(409, "confirmation_changed")
                return {"accepted": True}
            if job["status"] != "running":
                raise Denied(409, "job_not_running")
            confirmation["answer"] = answer
            db.execute(
                "UPDATE hosted_job SET confirmation=? WHERE id=?",
                (encoded(confirmation, 24_000), identity),
            )
        return {"accepted": True}

    def confirmation_answer(self, identity, nonce):
        with self.accounts.transaction() as db:
            row = db.execute(
                "SELECT confirmation FROM hosted_job WHERE id=?", (identity,)
            ).fetchone()
            confirmation = json.loads(row["confirmation"]) if row else {}
            return confirmation.get("answer") if confirmation.get("nonce") == nonce else False

    def attach_lease(self, token, identity, lease):
        self.accounts.require_play(token, lease)
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            job = self._job(db, actor["name"], identity)
            if job["status"] != "queued":
                raise Denied(409, "job_not_queued")
            db.execute("UPDATE hosted_job SET lease=? WHERE id=?", (lease, identity))

    def slots(self, token, identity):
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            self._session(db, actor["name"], identity)
            return {
                "slots": [
                    dict(row)
                    for row in db.execute(
                        "SELECT slot,created FROM hosted_checkpoint "
                        "WHERE session_id=? ORDER BY slot",
                        (identity,),
                    )
                ]
            }

    def save_checkpoint(self, token, identity, slot, version, overwrite):
        if type(slot) is not int or not 1 <= slot <= 3 or type(overwrite) is not bool:
            raise Denied(400, "invalid_slot")
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            row = self._session(db, actor["name"], identity)
            if row["body"] is None or type(version) is not int or row["version"] != version:
                raise Denied(409, "stale_session")
            if (
                not overwrite
                and db.execute(
                    "SELECT 1 FROM hosted_checkpoint WHERE session_id=? AND slot=?",
                    (identity, slot),
                ).fetchone()
            ):
                raise Denied(409, "slot_occupied")
            db.execute(
                "INSERT INTO hosted_checkpoint(session_id,slot,body,created) VALUES(?,?,?,?) "
                "ON CONFLICT(session_id,slot) DO UPDATE SET "
                "body=excluded.body,created=excluded.created",
                (identity, slot, row["body"], self.accounts.now()),
            )
            return {"slot": slot, "saved_version": version}

    def checkpoint(self, token, identity, slot):
        if type(slot) is not int or not 1 <= slot <= 3:
            raise Denied(400, "invalid_slot")
        with self.accounts.transaction() as db:
            actor = self.accounts._identity(db, token)
            self._session(db, actor["name"], identity)
            row = db.execute(
                "SELECT body FROM hosted_checkpoint WHERE session_id=? AND slot=?", (identity, slot)
            ).fetchone()
            if row is None:
                raise Denied(404, "slot_empty")
            return json.loads(row["body"])
