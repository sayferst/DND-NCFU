"""Authoritative V2 accounts and leases in a database independent of campaign saves."""

import hmac
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from server.accounts import password_hash
from server.gateway import Denied, digest

ROLES = frozenset({"ADMIN", "TESTER", "USER"})
HOUR_MS = 3_600_000
LEASE_MS = 45_000
AUTH_MS = 30 * 24 * HOUR_MS
APPLICATION_ID = 1145981505
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{8,80}")


def normalize(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_.-]{3,32}", name.strip().lower()):
        raise Denied(400, "invalid_login")
    return name.strip().lower()


def check_password(password, *, minimum=8):
    if not isinstance(password, str) or not minimum <= len(password) <= 128:
        raise Denied(400, "invalid_password")


def check_id(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise Denied(400, "invalid_identifier")


class CampaignAccounts:
    def __init__(self, path, *, clock=None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        epoch, started = time.time(), time.monotonic()
        self.clock = clock or (lambda: epoch + time.monotonic() - started)
        with self.transaction() as db:
            tag = db.execute("PRAGMA application_id").fetchone()[0]
            if tag != APPLICATION_ID and (
                tag != 0 or db.execute("SELECT 1 FROM sqlite_schema WHERE type='table'").fetchone()
            ):
                raise ValueError("A different database already exists at the account path")
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS installation(
                    id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS account(
                    name TEXT PRIMARY KEY,
                    role TEXT NOT NULL CHECK(role IN ('ADMIN','TESTER','USER')),
                    salt TEXT NOT NULL, verifier TEXT NOT NULL,
                    balance INTEGER NOT NULL DEFAULT 0 CHECK(balance >= 0),
                    blocked INTEGER NOT NULL DEFAULT 0 CHECK(blocked IN (0,1)),
                    failures INTEGER NOT NULL DEFAULT 0,
                    throttle INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS auth(
                    token TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES account(name),
                    expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS play(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES account(name),
                    auth TEXT NOT NULL, campaign TEXT NOT NULL, started INTEGER NOT NULL,
                    charged_until INTEGER NOT NULL, deadline INTEGER NOT NULL,
                    closed TEXT, waiting INTEGER NOT NULL DEFAULT 0
                );
                CREATE UNIQUE INDEX IF NOT EXISTS active_play
                    ON play(owner) WHERE closed IS NULL;
                CREATE TABLE IF NOT EXISTS ledger(
                    operation TEXT PRIMARY KEY, target TEXT NOT NULL REFERENCES account(name),
                    actor TEXT NOT NULL, amount INTEGER NOT NULL, at INTEGER NOT NULL,
                    reason TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ledger_target ON ledger(target,at);
                CREATE TABLE IF NOT EXISTS admin_event(
                    operation TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    actor TEXT NOT NULL REFERENCES account(name),
                    target TEXT NOT NULL REFERENCES account(name), at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS time_request(
                    id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES account(name),
                    hours INTEGER NOT NULL CHECK(hours IN (5,10,20)), at INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending','approved','cancelled','rejected'))
                );
                CREATE UNIQUE INDEX IF NOT EXISTS open_time_request
                    ON time_request(account) WHERE status='pending';
            """)
            db.execute("INSERT OR IGNORE INTO installation VALUES(1,?)", (secrets.token_hex(16),))
            self.installation = db.execute(
                "SELECT identity FROM installation WHERE id=1"
            ).fetchone()[0]

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def now(self):
        return int(self.clock() * 1000)

    def register(self, name, password, confirmation):
        check_password(password)
        if password != confirmation:
            raise Denied(400, "password_mismatch")
        return self._create(name, password, "USER")

    def provision_admin(self, name, password):
        check_password(password)
        return self._create(name, password, "ADMIN")

    def configure_account(self, name, password, role):
        """Local operator provisioning only; deliberately absent from HTTP routes.

        Supports an owner's explicit initial credential without weakening public
        registration. Reconfiguration preserves balances and revokes old sessions.
        No credential or verifier is returned to the caller.
        """
        name = normalize(name)
        check_password(password, minimum=4)
        if role not in ROLES:
            raise Denied(400, "invalid_role")
        with self.transaction() as db:
            prior = db.execute("SELECT * FROM account WHERE name=?", (name,)).fetchone()
            if (
                prior
                and prior["role"] == role
                and hmac.compare_digest(password_hash(password, prior["salt"]), prior["verifier"])
            ):
                return {"name": name, "role": role, "changed": False}
            salt = secrets.token_hex(24)
            verifier = password_hash(password, salt)
            if prior:
                self._settle(db, name, self.now(), close="operator_reconfigured")
                db.execute(
                    "UPDATE account SET role=?,salt=?,verifier=?,failures=0,throttle=0 "
                    "WHERE name=?",
                    (role, salt, verifier, name),
                )
                db.execute("DELETE FROM auth WHERE account=?", (name,))
            else:
                db.execute(
                    "INSERT INTO account(name,role,salt,verifier) VALUES(?,?,?,?)",
                    (name, role, salt, verifier),
                )
        return {"name": name, "role": role, "changed": True}

    def _create(self, name, password, role):
        name = normalize(name)
        salt = secrets.token_hex(24)
        verifier = password_hash(password, salt)
        with self.transaction() as db:
            if not db.execute(
                "INSERT OR IGNORE INTO account(name,role,salt,verifier) VALUES(?,?,?,?)",
                (name, role, salt, verifier),
            ).rowcount:
                raise Denied(409, "login_taken")
        return {"name": name, "role": role}

    def login(self, name, password):
        name = normalize(name)
        check_password(password, minimum=4)
        token = secrets.token_urlsafe(32)
        with self.transaction() as db:
            now = self.now()
            account = db.execute("SELECT * FROM account WHERE name=?", (name,)).fetchone()
            if account and account["throttle"] > now:
                raise Denied(429, "login_throttled")
            candidate = password_hash(password, account["salt"] if account else "00" * 24)
            valid = account and hmac.compare_digest(candidate, account["verifier"])
            if valid and not account["blocked"]:
                db.execute("UPDATE account SET failures=0,throttle=0 WHERE name=?", (name,))
                db.execute("DELETE FROM auth WHERE expires<=?", (now,))
                db.execute("INSERT INTO auth VALUES(?,?,?)", (digest(token), name, now + AUTH_MS))
                return {"token": token, **self._profile(db, name)}
            if account and not account["blocked"]:
                count = account["failures"] + 1
                db.execute(
                    "UPDATE account SET failures=?,throttle=? WHERE name=?",
                    (0 if count >= 5 else count, now + 60_000 if count >= 5 else 0, name),
                )
        raise Denied(401, "login_failed")

    def _identity(self, db, token, *, admin=False):
        check_id(token)
        row = db.execute(
            "SELECT a.*, s.token, s.expires FROM auth s JOIN account a ON a.name=s.account "
            "WHERE s.token=? AND s.expires>? AND a.blocked=0",
            (digest(token), self.now()),
        ).fetchone()
        if row is None:
            raise Denied(401, "session_invalid")
        if admin and row["role"] != "ADMIN":
            raise Denied(403, "admin_required")
        return row

    def _profile(self, db, name):
        row = db.execute("SELECT name,role,balance FROM account WHERE name=?", (name,)).fetchone()
        active = db.execute(
            "SELECT id,deadline FROM play WHERE owner=? AND closed IS NULL", (name,)
        ).fetchone()
        return {
            "name": name,
            "installation": self.installation,
            "role": row["role"],
            "remaining_ms": row["balance"] if row["role"] == "USER" else None,
            "active": dict(active) if active else None,
        }

    def profile(self, token, *, history=False):
        with self.transaction() as db:
            account = self._identity(db, token)
            name = account["name"]
            self._settle(db, name, self.now())
            result = self._profile(db, name)
            if history:
                result["ledger"] = [
                    dict(row)
                    for row in db.execute(
                        "SELECT actor,amount,at,reason,operation FROM ledger WHERE target=? "
                        "ORDER BY rowid DESC LIMIT 50",
                        (name,),
                    )
                ]
                result["requests"] = [
                    dict(row)
                    for row in db.execute(
                        "SELECT id,hours,at,status FROM time_request WHERE account=? "
                        "ORDER BY rowid DESC LIMIT 20",
                        (name,),
                    )
                ]
            return result

    def _settle(self, db, name, now, *, close=None, auth=None):
        play = db.execute("SELECT * FROM play WHERE owner=? AND closed IS NULL", (name,)).fetchone()
        if play is None or auth is not None and play["auth"] != auth:
            return
        end = max(play["charged_until"], min(now, play["deadline"]))
        spent = end - play["charged_until"]
        account = db.execute("SELECT role,balance FROM account WHERE name=?", (name,)).fetchone()
        if account["role"] == "USER" and not play["waiting"]:
            spent = min(spent, account["balance"])
            if spent:
                self._credit(
                    db, name, "server", -spent, f"play/{play['id']}/{end}", "campaign", end
                )
            if account["balance"] <= spent:
                close = "exhausted"
        if now >= play["deadline"] and not close:
            close = "expired"
        db.execute("UPDATE play SET charged_until=?,closed=? WHERE id=?", (end, close, play["id"]))

    def start(self, token, campaign, operation):
        check_id(campaign)
        check_id(operation)
        denied = None
        with self.transaction() as db:
            actor = self._identity(db, token)
            name, now = actor["name"], self.now()
            self._settle(db, name, now)
            profile = self._profile(db, name)
            existing = db.execute("SELECT * FROM play WHERE id=?", (operation,)).fetchone()
            if existing:
                if (
                    existing["owner"] == name
                    and existing["auth"] == actor["token"]
                    and existing["campaign"] == campaign
                    and not existing["closed"]
                ):
                    return profile
                denied = Denied(409, "operation_conflict")
            elif profile["active"]:
                denied = Denied(409, "campaign_already_open")
            elif profile["remaining_ms"] == 0:
                denied = Denied(403, "time_exhausted")
            else:
                db.execute(
                    "INSERT INTO play(id,owner,auth,campaign,started,charged_until,deadline)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (
                        operation,
                        name,
                        actor["token"],
                        campaign,
                        now,
                        now,
                        min(now + LEASE_MS, actor["expires"]),
                    ),
                )
                return self._profile(db, name)
        raise denied

    def heartbeat(self, token, lease, *, closing_play=False):
        check_id(lease)
        with self.transaction() as db:
            actor = self._identity(db, token)
            name, now = actor["name"], self.now()
            play = db.execute(
                "SELECT * FROM play WHERE id=? AND auth=?", (lease, actor["token"])
            ).fetchone()
            if play is None:
                raise Denied(403, "campaign_access_denied")
            if not play["closed"]:
                self._settle(db, name, now, close="left" if closing_play else None)
                if not closing_play:
                    db.execute(
                        "UPDATE play SET deadline=? WHERE id=? AND closed IS NULL",
                        (min(max(play["charged_until"], now) + LEASE_MS, actor["expires"]), lease),
                    )
            return self._profile(db, name)

    def confirmed_wait(self, lease, waiting):
        """For trusted scheduler code. Clients cannot pause their ledger."""
        check_id(lease)
        with self.transaction() as db:
            row = db.execute(
                "SELECT owner FROM play WHERE id=? AND closed IS NULL", (lease,)
            ).fetchone()
            if row is not None:
                self._settle(db, row["owner"], self.now())
                db.execute(
                    "UPDATE play SET waiting=? WHERE id=? AND closed IS NULL",
                    (bool(waiting), lease),
                )

    def require_play(self, token, lease):
        """Authorize a hosted operation without renewing a disconnected client's lease."""
        check_id(lease)
        valid = False
        with self.transaction() as db:
            actor = self._identity(db, token)
            self._settle(db, actor["name"], self.now())
            valid = db.execute(
                "SELECT 1 FROM play WHERE id=? AND auth=? AND closed IS NULL",
                (lease, actor["token"]),
            ).fetchone()
        if not valid:
            raise Denied(403, "campaign_access_denied")

    def logout(self, token):
        with self.transaction() as db:
            actor = self._identity(db, token)
            self._settle(db, actor["name"], self.now(), close="logout", auth=actor["token"])
            db.execute("DELETE FROM auth WHERE token=?", (actor["token"],))
        return {"revoked": True}

    def change_password(self, token, old, new, confirmation):
        check_password(old, minimum=4)
        check_password(new)
        if new != confirmation:
            raise Denied(400, "password_mismatch")
        salt = secrets.token_hex(24)
        with self.transaction() as db:
            actor = self._identity(db, token)
            if not hmac.compare_digest(password_hash(old, actor["salt"]), actor["verifier"]):
                raise Denied(403, "login_failed")
            self._settle(db, actor["name"], self.now(), close="password_changed")
            db.execute(
                "UPDATE account SET salt=?,verifier=?,failures=0,throttle=0 WHERE name=?",
                (salt, password_hash(new, salt), actor["name"]),
            )
            db.execute("DELETE FROM auth WHERE account=?", (actor["name"],))
        return {"revoked": True}

    def _credit(self, db, name, actor, amount, operation, reason, now):
        prior = db.execute("SELECT * FROM ledger WHERE operation=?", (operation,)).fetchone()
        if prior:
            if (prior["target"], prior["actor"], prior["amount"], prior["reason"]) != (
                name,
                actor,
                amount,
                reason,
            ):
                raise Denied(409, "operation_conflict")
            return
        if not db.execute(
            "UPDATE account SET balance=balance+? WHERE name=? AND balance+? >= 0",
            (amount, name, amount),
        ).rowcount:
            raise Denied(409, "invalid_balance_or_account")
        db.execute(
            "INSERT INTO ledger VALUES(?,?,?,?,?,?)", (operation, name, actor, amount, now, reason)
        )

    def grant(self, token, name, seconds, operation, reason):
        name = normalize(name)
        check_id(operation)
        if (
            type(seconds) is not int
            or not 0 < abs(seconds) <= 365 * 86_400
            or not isinstance(reason, str)
            or not 1 <= len(reason.strip()) <= 300
        ):
            raise Denied(400, "invalid_grant")
        with self.transaction() as db:
            actor, now = self._identity(db, token, admin=True), self.now()
            self._settle(db, name, now)
            self._credit(db, name, actor["name"], seconds * 1000, operation, reason.strip(), now)
            self._settle(db, name, now)
            return self._profile(db, name)

    def manage(self, token, name, role, blocked):
        name = normalize(name)
        if not isinstance(role, str) or role not in {"USER", "TESTER"} or type(blocked) is not bool:
            raise Denied(400, "invalid_role")
        with self.transaction() as db:
            self._identity(db, token, admin=True)
            row = db.execute("SELECT role,blocked FROM account WHERE name=?", (name,)).fetchone()
            if row is None or row["role"] == "ADMIN":
                raise Denied(403, "account_change_denied")
            if (row["role"], bool(row["blocked"])) != (role, blocked):
                self._settle(db, name, self.now(), close="account_changed")
                db.execute(
                    "UPDATE account SET role=?,blocked=? WHERE name=?", (role, blocked, name)
                )
                db.execute("DELETE FROM auth WHERE account=?", (name,))
            return self._profile(db, name)

    def revoke(self, token, name, operation):
        name = normalize(name)
        check_id(operation)
        with self.transaction() as db:
            actor = self._identity(db, token, admin=True)["name"]
            target = db.execute("SELECT role FROM account WHERE name=?", (name,)).fetchone()
            if target is None or target["role"] == "ADMIN":
                raise Denied(403, "account_change_denied")
            prior = db.execute(
                "SELECT kind,actor,target FROM admin_event WHERE operation=?", (operation,)
            ).fetchone()
            if prior:
                if tuple(prior) != ("revoke", actor, name):
                    raise Denied(409, "operation_conflict")
            else:
                now = self.now()
                self._settle(db, name, now, close="admin_revoked")
                db.execute("DELETE FROM auth WHERE account=?", (name,))
                db.execute(
                    "INSERT INTO admin_event VALUES(?,?,?,?,?)",
                    (operation, "revoke", actor, name, now),
                )
            return self._profile(db, name)

    def request_time(self, token, hours, operation):
        check_id(operation)
        if type(hours) is not int or hours not in (5, 10, 20):
            raise Denied(400, "invalid_hours")
        with self.transaction() as db:
            actor = self._identity(db, token)
            if actor["role"] != "USER":
                raise Denied(403, "unlimited_account")
            existing = db.execute("SELECT * FROM time_request WHERE id=?", (operation,)).fetchone()
            if existing:
                if (existing["account"], existing["hours"]) != (actor["name"], hours):
                    raise Denied(409, "operation_conflict")
                return {"id": operation, "status": existing["status"]}
            if not db.execute(
                "INSERT OR IGNORE INTO time_request(id,account,hours,at) VALUES(?,?,?,?)",
                (operation, actor["name"], hours, self.now()),
            ).rowcount:
                raise Denied(409, "request_pending")
        return {"id": operation, "status": "pending"}

    def resolve_request(self, token, operation, decision):
        check_id(operation)
        with self.transaction() as db:
            actor = self._identity(db, token, admin=decision != "cancelled")
            row = db.execute("SELECT * FROM time_request WHERE id=?", (operation,)).fetchone()
            if row is None or decision == "cancelled" and row["account"] != actor["name"]:
                raise Denied(404, "request_not_found")
            if decision not in ("approved", "rejected", "cancelled"):
                raise Denied(400, "invalid_decision")
            if row["status"] == decision:
                return {"id": operation, "status": decision}
            if row["status"] != "pending":
                raise Denied(409, "request_resolved")
            if decision == "approved":
                now = self.now()
                self._settle(db, row["account"], now)
                self._credit(
                    db,
                    row["account"],
                    actor["name"],
                    row["hours"] * HOUR_MS,
                    "request/" + operation,
                    "time_request",
                    now,
                )
            db.execute("UPDATE time_request SET status=? WHERE id=?", (decision, operation))
            return {"id": operation, "status": decision}

    def admin_overview(self, token):
        with self.transaction() as db:
            self._identity(db, token, admin=True)
            return {
                "accounts": [
                    dict(row)
                    for row in db.execute(
                        "SELECT a.name,a.role,a.balance,a.blocked, "
                        "p.campaign AS active_campaign,p.deadline AS lease_deadline "
                        "FROM account a LEFT JOIN play p ON p.owner=a.name AND p.closed IS NULL "
                        "AND p.deadline>? ORDER BY a.name LIMIT 200",
                        (self.now(),),
                    )
                ],
                "requests": [
                    dict(row)
                    for row in db.execute(
                        "SELECT id,account,hours,at FROM time_request WHERE status='pending' "
                        "ORDER BY at LIMIT 100"
                    )
                ],
                "events": [
                    dict(row)
                    for row in db.execute(
                        "SELECT operation,kind,actor,target,at FROM admin_event "
                        "ORDER BY rowid DESC LIMIT 30"
                    )
                ],
            }
