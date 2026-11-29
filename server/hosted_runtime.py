"""Qt-thread adapter around the existing master/engine pipeline; no client-side engine."""

import json
import secrets
import time
import traceback
from collections import deque
from pathlib import Path

from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QDialog

from rpg_vkr.account_client import AccountClient
from rpg_vkr.application import Session
from rpg_vkr.domain.character import ABILITY_NAMES, Character
from rpg_vkr.narrative.context import build_frame
from rpg_vkr.storage.slots import SaveSlots
from rpg_vkr.ui.main_window import MainWindow
from rpg_vkr.ui.role_journal import MessageRole
from rpg_vkr.ui.v2_accounts import CampaignAccess
from rpg_vkr.unified_session import UnifiedSession
from server.gateway import Denied
from server.hosted_store import encoded


def create_hero(payload):
    required = {"name", "scores", "class_id", "talent", "description", "world_brief"}
    if not isinstance(payload, dict) or payload.keys() != required:
        raise Denied(400, "invalid_hero")
    scores = payload["scores"]
    if not isinstance(scores, dict) or scores.keys() != set(ABILITY_NAMES):
        raise Denied(400, "invalid_hero")
    if any(type(value) is not int for value in scores.values()):
        raise Denied(400, "invalid_hero")
    if not isinstance(payload["name"], str) or not 1 <= len(payload["name"].strip()) <= 40:
        raise Denied(400, "invalid_hero")
    return UnifiedSession.create(
        Character(name=payload["name"].strip(), **scores),
        payload["class_id"],
        payload["talent"],
        seed=secrets.randbits(63),
        description=payload["description"],
        world_brief=payload["world_brief"],
        content_revision=2,
        catalog_revision=3,
        owner_rules_policy=1,
    )


def public_view(window):
    """Only information already presented by the game UI, never Session.to_dict()."""
    groups = []
    block = window.journal.document().firstBlock()
    while block.isValid():
        metadata = block.userData()
        role = metadata.role if isinstance(metadata, MessageRole) else "system"
        if role not in {"narrator", "player", "npc", "system", "important", "hostile", "success"}:
            role = "system"
        speech = bool(isinstance(metadata, MessageRole) and metadata.speech_only)
        actor = metadata.actor_id if isinstance(metadata, MessageRole) else None
        actor_style = (
            ("hostile" if actor in window.journal.highlighter.hostile_ids else "neutral")
            if actor
            else ""
        )
        key = (role, speech, actor_style)
        if groups and groups[-1][0] == key:
            groups[-1][1] += "\n" + block.text()
        else:
            groups.append([key, block.text()])
        block = block.next()
    selected, length = [], 0
    for key, text in reversed(groups):
        if selected and length + len(text) > 150_000:
            break
        selected.append({"role": key[0], "speech": key[1], "actor_style": key[2], "text": text})
        length += len(text)
    session = window._session
    frame = build_frame(session)
    generated = bool(session.generated_world)
    summary = window.resource_label.text()
    if not generated:
        summary = summary.removesuffix(" · " + frame.location)
    return {
        "hero": session.character.name,
        "location": frame.location if generated else "Мир ещё не создан",
        "hero_summary": summary,
        "progress": window.progress_label.text(),
        "description": window.hero_description_view.toPlainText(),
        "abilities": [label.text() for label in window.ability_labels.values()],
        "inventory": window.inventory_label.text(),
        "scene": "\n\n".join((frame.scene, "\n".join(frame.visible_actors))) if generated else "",
        "quest": window.quest_label.text(),
        "journal": list(reversed(selected)),
        "dice_summary": window.action_result.text(),
        "dice_detail": window.roll_breakdown.toPlainText(),
        "generated": generated,
        "can_act": bool(session.generated_world and session.world.hp > 0),
        "can_retry_narration": not window.retry_narration_button.isHidden(),
    }


class HostedAccess(CampaignAccess):
    """Internal engine checks cannot extend an absent client's heartbeat deadline."""

    def __init__(self, window, client, credential, profile, accounts, lease, world_id):
        super().__init__(window, client, credential, profile)
        self.accounts, self.lease, self.campaign = accounts, lease, world_id

    def check(self):
        try:
            self.accounts.require_play(self.client.token, self.lease)
        except Denied:
            return False
        return True

    def start(self, session):
        return session.campaign.world_id == self.campaign and self.check()

    def leave(self):
        # The public client owns the lease lifecycle; disposing a candidate is not logout.
        self.timer.stop()


class CandidateWindow(MainWindow):
    def _confirm(self, question):
        return self._host_confirmation(question)


class DialogGuard(QObject):
    """Unexpected UI error dialogs become a failed job instead of blocking the host."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.error = False

    def eventFilter(self, watched, event):
        if isinstance(watched, QDialog) and self.window.isAncestorOf(watched):
            if event.type() == QEvent.Type.Polish:
                watched.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            if event.type() == QEvent.Type.Show:
                self.error = True
                QTimer.singleShot(0, watched, lambda: watched.done(QDialog.DialogCode.Rejected))
        return False


class HostedRuntime(QObject):
    submitted = Signal(str, str)
    cancelled = Signal(str)

    def __init__(self, store, data, account_port, selected_model, parent=None):
        super().__init__(parent)
        self.store, self.accounts = store, store.accounts
        self.data, self.account_port, self.selected_model = Path(data), account_port, selected_model
        self.queue, self.active = deque(), None
        self.closing = self.confirming = False
        self.confirm_loop = None
        self.submitted.connect(self.enqueue)
        self.cancelled.connect(self.cancel)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def enqueue(self, identity, token):
        if self.closing:
            self.store.fail(identity, "host_stopped")
            return
        self.queue.append((identity, token))
        if self.active:
            # Queueing is established by the server, never accepted as a client billing flag.
            try:
                with self.accounts.transaction() as db:
                    actor = self.accounts._identity(db, token)
                    job = self.store._job(db, actor["name"], identity)
                    lease = job["lease"]
                if lease:
                    self.accounts.confirmed_wait(lease, True)
            except Denied:
                self.store.fail(identity, "session_invalid")

    def pump(self):
        if self.active or not self.queue or self.closing:
            return
        identity, token = self.queue.popleft()
        window = None
        try:
            record = self.store.start(token, identity)
            job, saved = record["job"], record["session"]
            if job["lease"]:
                self.accounts.confirmed_wait(job["lease"], False)
                self.accounts.require_play(token, job["lease"])
            payload = json.loads(job["payload"])
            if job["kind"] == "create":
                session = create_hero(payload)
            elif job["kind"] == "restore":
                session = Session.from_dict(
                    self.store.checkpoint(token, job["session_id"], payload["slot"])
                )
            else:
                session = Session.from_dict(json.loads(saved["body"]))
            # A failed candidate's SQL recall must never feed the next canonical turn.
            root = self.data / "hosted-work" / job["session_id"] / identity
            window = CandidateWindow(
                session=session, saves=SaveSlots(root / "saves"), multiline_chat=True
            )
            client = AccountClient(self.account_port)
            client.token = token
            profile = self.accounts.profile(token)
            access = HostedAccess(
                window,
                client,
                root / "unused.dpapi",
                profile,
                self.accounts,
                job["lease"],
                session.campaign.world_id,
            )
            window.account_access = access
            window._host_confirmation = self.confirm
            access.install()
            guard = DialogGuard(window)
            QApplication.instance().installEventFilter(guard)
            self.active = {
                "id": identity,
                "token": token,
                "job": job,
                "payload": payload,
                "window": window,
                "guard": guard,
                "started": time.monotonic(),
                "phase": "prepare",
                "quiet": None,
                "declined": False,
                "before": saved["body"],
                "rng": session.dice.checkpoint(),
            }
            if job["kind"] in {"create", "restore"}:
                self.finish()
        except Exception as error:
            if not isinstance(error, Denied):
                traceback.print_exc()
            self.store.fail(
                identity, error.code if isinstance(error, Denied) else "invalid_game_state"
            )
            if self.active:
                self.dispose()
            elif window:
                window._dirty = False
                window.close()
                window.deleteLater()

    def confirm(self, question):
        current = self.active
        if current is None or self.closing:
            return False
        nonce = self.store.ask_confirmation(current["id"], question)
        self.confirming = True
        loop = QEventLoop()
        self.confirm_loop = loop
        answer = False
        deadline = time.monotonic() + 120
        poll = QTimer()
        poll.setInterval(100)

        def check():
            nonlocal answer
            try:
                self.accounts.require_play(current["token"], current["job"]["lease"])
                choice = self.store.confirmation_answer(current["id"], nonce)
            except Denied:
                choice = False
            if choice is not None or self.closing or time.monotonic() >= deadline:
                answer = choice is True and not self.closing
                loop.quit()

        poll.timeout.connect(check)
        poll.start()
        loop.exec()
        poll.stop()
        self.confirming, self.confirm_loop = False, None
        if not answer:
            current["declined"] = True
        return answer


    def restore_world_checkpoint(self, window, job):
        import sqlite3
        from contextlib import closing

        from rpg_vkr.domain.genesis import assemble_seed

        repo = window._campaign_repository
        session = window._session

        if repo is None or session.generated_world:
            return

        with self.accounts.transaction() as db:
            previous = db.execute(
                "SELECT id FROM hosted_job "
                "WHERE owner=? AND session_id=? AND base_version=? "
                "AND kind='world' AND status='failed' "
                "AND error='game_action_failed' "
                "ORDER BY created DESC",
                (job["owner"], job["session_id"], job["base_version"]),
            ).fetchall()

        for row in previous:
            candidate = (
                self.data / "hosted-work"
                / job["session_id"] / row["id"]
                / "campaigns.sqlite3"
            )

            if not candidate.is_file():
                continue

            try:
                with closing(sqlite3.connect(
                    candidate.resolve().as_uri() + "?mode=ro",
                    uri=True,
                )) as db:
                    stages = repo._read_generation_stages(
                        db, session, repo._generation_key(session)
                    )

                print("[WORLD] Previous stages:", len(stages), flush=True)

                if len(stages) != 8:
                    continue

                if stages[-1]["model"] != self.selected_model():
                    continue

                seed = assemble_seed(session, stages[:-1], stages[-1])
                repo.checkpoint_seed(session, seed)

                print("[WORLD] CHECKPOINT_RECOVERED", flush=True)
                return

            except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
                print("[WORLD] Recovery rejected:", str(error)[:400], flush=True)

        print("[WORLD] No reusable checkpoint", flush=True)

    def tick(self):
        if self.closing or self.confirming:
            return
        if self.active is None:
            self.pump()
            return
        current = self.active
        window = current["window"]
        try:
            if current.get("cancelled"):
                raise Denied(409, "action_cancelled")
            if current["job"]["lease"]:
                self.accounts.require_play(current["token"], current["job"]["lease"])
            if time.monotonic() - current["started"] > 900:
                raise Denied(504, "generation_timeout")
            if current["guard"].error:
                raise Denied(409, "game_action_unavailable")
            if current["phase"] == "prepare":
                progress = "Подключаем мастера…"
            elif current["job"]["kind"] == "world":
                stages = getattr(window, "_world_stages", None)
                count = len(stages) if isinstance(stages, list) else 0
                progress = (
                    f"Создаём мир: этап {min(9, count + 1)} из 9…"
                    if count
                    else "Создаём основу нового мира…"
                )
            else:
                progress = "Мастер обрабатывает ваш ход…"
            if current.get("progress") != progress:
                self.store.progress(current["id"], progress)
                current["progress"] = progress
            if current["phase"] == "prepare":
                if window.ollama.busy or time.monotonic() - current["started"] < 0.25:
                    return
                model = self.selected_model()
                if model not in window.ollama.lmstudio_contexts:
                    raise Denied(503, "model_unavailable")
                window.local_model.setCurrentText(model)
                current["phase"] = "running"
                kind, payload = current["job"]["kind"], current["payload"]
                if kind == "world":
                    from rpg_vkr.ui.adventure_panel import begin_world

                    self.restore_world_checkpoint(window, current['job'])
                    begin_world(window)
                elif kind == "action":
                    if not window._session.generated_world:
                        raise Denied(409, "world_not_ready")
                    window.action_input.setText(payload["text"])
                    window.submit_action()
                elif kind == "narrate":
                    from rpg_vkr.ui.narrator_panel import retry_narration

                    retry_narration(window)
                return
            if window.ollama.busy:
                current["quiet"] = None
                return
            if current["quiet"] is None:
                current["quiet"] = time.monotonic()
            elif time.monotonic() - current["quiet"] > 0.25:
                self.finish()
        except Exception as error:
            if not isinstance(error, Denied):
                traceback.print_exc()
            self.store.fail(
                current["id"], error.code if isinstance(error, Denied) else "game_action_failed"
            )
            self.dispose()

    def finish(self):
        current = self.active
        window, job = current["window"], current["job"]
        session = window._session
        if current["declined"]:
            raise Denied(409, "action_cancelled")
        if job["kind"] == "world" and not session.generated_world:
            print("[WORLD] Status:", window.world_generation_status.text(), flush=True)
            print("[WORLD] Model failure:", window.ollama.last_failure, flush=True)
            print("[WORLD] Stages:", len(window._world_stages or []), flush=True)
            raise Denied(503, "world_generation_failed")
        body = session.to_dict()
        if (
            job["kind"] in {"action", "narrate"}
            and encoded(body, 32 * 1024 * 1024) == current["before"]
        ):
            raise Denied(409, "action_not_executed")
        if job["kind"] == "narrate" and session.dice.checkpoint() != current["rng"]:
            raise Denied(409, "narration_changed_engine")
        if job["lease"]:
            self.accounts.require_play(current["token"], job["lease"])
        frame = build_frame(session)
        self.store.complete(
            current["token"],
            current["id"],
            body,
            public_view(window),
            {
                "hero": session.character.name,
                "title": session.chronicle.seed.title if session.generated_world else "Новый мир",
                "location": frame.location,
                "world_id": session.campaign.world_id,
                "generated": bool(session.generated_world),
            },
        )
        self.dispose()

    def dispose(self):
        current, self.active = self.active, None
        if current:
            window = current["window"]
            QApplication.instance().removeEventFilter(current["guard"])
            window.ollama.cancel()
            window._dirty = False
            window.action_input.clear()
            window.close()
            window.deleteLater()

    def cancel(self, identity):
        with self.accounts.transaction() as db:
            job = db.execute("SELECT lease FROM hosted_job WHERE id=?", (identity,)).fetchone()
        if job and job["lease"]:
            self.accounts.confirmed_wait(job["lease"], False)
        self.queue = deque((job, token) for job, token in self.queue if job != identity)
        if self.active and self.active["id"] == identity:
            self.active["cancelled"] = True
            if self.confirm_loop:
                self.confirm_loop.quit()
            else:
                self.dispose()

    def shutdown(self):
        self.closing = True
        self.timer.stop()
        for identity, _ in self.queue:
            self.store.fail(identity, "host_stopped")
        self.queue.clear()
        if self.active:
            self.store.fail(self.active["id"], "host_stopped")
            if self.confirm_loop:
                self.confirm_loop.quit()
            else:
                self.dispose()
        with self.accounts.transaction() as db:
            names = [row[0] for row in db.execute("SELECT owner FROM play WHERE closed IS NULL")]
            for name in names:
                self.accounts._settle(db, name, self.accounts.now(), close="host_stopped")
