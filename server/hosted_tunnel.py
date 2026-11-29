"""Free HTTPS transport and signed endpoint publication. No credentials enter Git."""

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from rpg_vkr.discovery import NoRedirect
from rpg_vkr.resources import resource_path
from rpg_vkr.ui.workspace_tools import atomic_text

BRANCH = "local-master-address"
DISCOVERY = "https://raw.githubusercontent.com/sayferst/DND-NCFU/" + BRANCH + "/endpoint.json"
REMOTE = "https://github.com/sayferst/DND-NCFU.git"
TOOL_SHA256 = "555b46c85582461d189cac30d14ad05480d612613801be9f110b8ce08c5b2113"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def tunnel_binary():
    path = resource_path("tools/cloudflared.exe")
    if not path.is_file() and not getattr(sys, "frozen", False):
        path = Path("D:/NCFU_Training/tools/cloudflared-2026.11.2/cloudflared.exe")
    if not path.is_file():
        raise ValueError("Проверенный файл сетевого транспорта не найден.")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != TOOL_SHA256:
            raise ValueError("Контрольная сумма сетевого транспорта не совпадает.")
    return path


def publish(manifest):
    git = shutil.which("git")
    if not git:
        candidate = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/cmd/git.exe"
        git = str(candidate) if candidate.is_file() else None
    if not git:
        raise ValueError("На сервере не найден Git для обновления адреса подключения.")
    environment = os.environ.copy()
    environment.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")

    def run(folder, *arguments):
        result = subprocess.run(
            [git, *arguments],
            cwd=folder,
            env=environment,
            text=True,
            encoding="utf-8",
            capture_output=True,
            creationflags=NO_WINDOW,
            timeout=90,
        )
        if result.returncode:
            raise ValueError("Не удалось обновить адрес в GitHub. Проверьте вход владельца в Git.")
        return result.stdout.strip()

    with tempfile.TemporaryDirectory(prefix="ncfu-public-address-") as temporary:
        run(temporary, "init", "--quiet")
        run(temporary, "remote", "add", "origin", REMOTE)
        existing = run(temporary, "ls-remote", "--heads", "origin", "refs/heads/" + BRANCH)
        if existing:
            run(temporary, "fetch", "--quiet", "--depth=1", "origin", BRANCH)
            run(temporary, "checkout", "--quiet", "-b", BRANCH, "FETCH_HEAD")
        else:
            run(temporary, "checkout", "--quiet", "--orphan", BRANCH)
        (Path(temporary) / "endpoint.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        run(temporary, "add", "--", "endpoint.json")
        run(
            temporary,
            "-c",
            "user.name=DND-NCFU host",
            "-c",
            "user.email=host@users.noreply.github.com",
            "commit",
            "--quiet",
            "-m",
            "Update signed local game server address",
        )
        run(temporary, "push", "--quiet", "origin", "HEAD:refs/heads/" + BRANCH)


class HostedTunnel(QObject):
    changed = Signal(str, str)

    def __init__(self, identity, directory, port, parent=None, *, publisher=publish):
        super().__init__(parent)
        self.identity, self.directory, self.port = identity, Path(directory), port
        self.process = self.worker = None
        self.stop_event = threading.Event()
        self.endpoint = ""
        self.publisher = publisher
        self.recent_messages = deque(maxlen=64)

    def report(self, text, endpoint=""):
        try:
            self.changed.emit(text, endpoint)
        except RuntimeError:
            pass

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        self.stop_event.clear()
        self.worker = threading.Thread(target=self.work, daemon=True)
        self.worker.start()

    def publish_address(self):
        path = self.directory / "address-sequence.json"
        sequence = 0
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            sequence = data["sequence"]
            if type(sequence) is not int or sequence < 0:
                raise ValueError("Счётчик адреса сервера повреждён.")
        sequence += 1
        atomic_text(path, json.dumps({"sequence": sequence}))
        self.publisher(self.identity.manifest(sequence))

    def work(self):
        try:
            binary = tunnel_binary()
            # A different transport is tried once, rather than retrying the same failure forever.
            for protocol in ("http2", "quic"):
                if self.stop_event.is_set():
                    return
                self.report("Открываем защищённое подключение…")
                process = subprocess.Popen(
                    [
                        str(binary),
                        "tunnel",
                        "--no-autoupdate",
                        "--protocol",
                        protocol,
                        "--edge-ip-version",
                        "4",
                        "--url",
                        f"http://127.0.0.1:{self.port}",
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=NO_WINDOW,
                )
                self.process = process
                lines = queue.Queue(maxsize=512)

                def read_lines(current=process, output=lines):
                    for line in current.stdout:
                        if not re.search(r"token|secret|password|authorization", line, re.I):
                            self.recent_messages.append(line[:4096].rstrip())
                        try:
                            output.put_nowait(line[:4096])
                        except queue.Full:
                            pass

                threading.Thread(target=read_lines, daemon=True).start()
                deadline = time.monotonic() + 60
                endpoint = ""
                while not self.stop_event.is_set() and time.monotonic() < deadline:
                    try:
                        line = lines.get(timeout=0.5)
                    except queue.Empty:
                        if process.poll() is not None:
                            break
                        continue
                    match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                    if match:
                        endpoint = match[0] + "/api/v1"
                        break
                if endpoint:
                    self.report("Адрес выделен. Проверяем доступность HTTPS…", endpoint)
                    self.identity.set_endpoint(endpoint)
                    for _ in range(20):
                        if self.stop_event.is_set():
                            return
                        try:
                            request = urllib.request.Request(
                                endpoint + "/health", headers={"Cache-Control": "no-cache"}
                            )
                            with urllib.request.build_opener(NoRedirect).open(
                                request, timeout=5
                            ) as response:
                                healthy = (
                                    json.loads(response.read(4096)).get("service")
                                    == "dnd-hosted-game"
                                )
                            if healthy:
                                break
                        except (OSError, ValueError):
                            healthy = False
                        self.stop_event.wait(1)
                    else:
                        healthy = False
                    if healthy:
                        self.endpoint = endpoint
                        self.report("Подключение готово. Обновляем адрес для тестеров…", endpoint)
                        self.publish_address()
                        self.report("Сервер доступен тестерам", endpoint)
                        refresh = time.monotonic() + 6 * 3600
                        while not self.stop_event.wait(1):
                            if process.poll() is not None:
                                raise ValueError(
                                    "Сетевое подключение закрылось. Нажмите «Подключить заново»."
                                )
                            if time.monotonic() >= refresh:
                                self.publish_address()
                                refresh = time.monotonic() + 6 * 3600
                        return
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
            raise ValueError(
                "Не удалось открыть внешний доступ. Локальный сервер продолжает работать."
            )
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.report(
                str(error) if isinstance(error, ValueError) else "Ошибка защищённого подключения."
            )
        finally:
            self.identity.endpoint = ""
            self.endpoint = ""
            if self.process and self.process.poll() is None:
                self.process.terminate()

    def stop(self):
        self.stop_event.set()
        self.identity.endpoint = ""
        if self.process and self.process.poll() is None:
            self.process.terminate()
