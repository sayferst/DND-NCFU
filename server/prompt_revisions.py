"""Administrator-owned prompt additions with immutable revisions and activation history."""

import hashlib
import re

from server.gateway import Denied

MAX_BYTES = 8192


def clean(body):
    if not isinstance(body, str):
        raise Denied(400, "invalid_prompt")
    value = body.replace("\r\n", "\n").strip()
    if (
        not value
        or len(value.encode("utf-8")) > MAX_BYTES
        or any(ord(c) < 32 and c not in "\t\n" for c in value)
    ):
        raise Denied(400, "invalid_prompt")
    return value


class PromptRevisions:
    def __init__(self, accounts):
        self.accounts = accounts
        with accounts.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS prompt_revisions(
                    revision TEXT PRIMARY KEY, body TEXT NOT NULL,
                    author TEXT NOT NULL REFERENCES account(name), created INTEGER NOT NULL)
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS prompt_activations(
                    sequence INTEGER PRIMARY KEY,
                    revision TEXT REFERENCES prompt_revisions(revision),
                    author TEXT NOT NULL REFERENCES account(name), created INTEGER NOT NULL)
                """)

    def authorize(self, token):
        with self.accounts.transaction() as db:
            return self.accounts._identity(db, token, admin=True)["name"]

    @staticmethod
    def active_row(db):
        return db.execute(
            "SELECT a.revision,r.body FROM prompt_activations a "
            "LEFT JOIN prompt_revisions r ON a.revision=r.revision "
            "ORDER BY a.sequence DESC LIMIT 1"
        ).fetchone()

    def active(self):
        with self.accounts.transaction() as db:
            row = self.active_row(db)
            return (row["revision"], row["body"]) if row and row["revision"] else ("", "")

    def history(self, token):
        with self.accounts.transaction() as db:
            self.accounts._identity(db, token, admin=True)
            active = self.active_row(db)
            return {
                "active": (active["revision"] or "") if active else "",
                "revisions": [
                    dict(row)
                    for row in db.execute(
                        "SELECT revision,author,created FROM prompt_revisions "
                        "ORDER BY created DESC,rowid DESC LIMIT 30"
                    )
                ],
                "activations": [
                    dict(row)
                    for row in db.execute(
                        "SELECT revision,author,created FROM prompt_activations "
                        "ORDER BY sequence DESC LIMIT 20"
                    )
                ],
            }

    @staticmethod
    def revision_row(db, revision):
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise Denied(400, "invalid_prompt_revision")
        row = db.execute(
            "SELECT revision,body,author,created FROM prompt_revisions WHERE revision=?",
            (revision,),
        ).fetchone()
        if row is None:
            raise Denied(404, "prompt_revision_not_found")
        return row

    def lookup(self, token, revision):
        with self.accounts.transaction() as db:
            self.accounts._identity(db, token, admin=True)
            return dict(self.revision_row(db, revision))

    def save(self, token, body):
        with self.accounts.transaction() as db:
            name = self.accounts._identity(db, token, admin=True)["name"]
            body = clean(body)
            revision = hashlib.sha256(body.encode("utf-8")).hexdigest()
            db.execute(
                "INSERT OR IGNORE INTO prompt_revisions VALUES(?,?,?,?)",
                (revision, body, name, self.accounts.now()),
            )
        return {"revision": revision}

    def activate(self, token, revision):
        with self.accounts.transaction() as db:
            name = self.accounts._identity(db, token, admin=True)["name"]
            if revision != "":
                self.revision_row(db, revision)
            active = self.active_row(db)
            if ((active["revision"] or "") if active else "") != revision:
                db.execute(
                    "INSERT INTO prompt_activations(revision,author,created) VALUES(?,?,?)",
                    (revision or None, name, self.accounts.now()),
                )
        return {"active": revision}
