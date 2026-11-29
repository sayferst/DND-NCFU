"""Bundled original music; Windows playback controls only this game's audio alias."""

import ctypes
import json
import os
import uuid
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QGroupBox, QHBoxLayout, QLabel, QPushButton, QSlider

from rpg_vkr.resources import resource_path
from rpg_vkr.ui.workspace_tools import atomic_text

TRACKS = (
    ("Тихая гавань", "harbor.wav"),
    ("Лесные тропы", "forest.wav"),
    ("Огонь в очаге", "hearth.wav"),
)


class WindowsMusic:
    def __init__(self):
        self.alias = "ncfu" + uuid.uuid4().hex
        self.opened = False
        self.api = None
        if os.name == "nt":
            self.api = ctypes.WinDLL("winmm")
            self.api.mciSendStringW.argtypes = (
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                ctypes.c_uint,
                ctypes.c_void_p,
            )
            self.api.mciSendStringW.restype = ctypes.c_uint

    def command(self, text):
        if self.api is None:
            raise OSError("Воспроизведение музыки доступно в Windows.")
        error = self.api.mciSendStringW(text, None, 0, None)
        if error:
            raise OSError(f"Не удалось воспроизвести музыку (код {error}).")

    def play(self, path, volume):
        self.close()
        # Paths come exclusively from the bundled track list, never from model text.
        path = Path(path).resolve()
        if not path.is_file() or '"' in str(path):
            raise OSError("Музыкальный файл недоступен.")
        self.command(f'open "{path}" type mpegvideo alias {self.alias}')
        self.opened = True
        try:
            self.volume(volume)
            self.command(f"play {self.alias} repeat")
        except OSError:
            self.close()
            raise

    def pause(self):
        if self.opened:
            self.command(f"pause {self.alias}")

    def resume(self):
        if self.opened:
            self.command(f"play {self.alias} repeat")

    def volume(self, value):
        if self.opened:
            self.command(f"setaudio {self.alias} volume to {max(0, min(100, value)) * 10}")

    def close(self):
        if self.opened:
            try:
                self.command(f"close {self.alias}")
            finally:
                self.opened = False


class MusicControls(QGroupBox):
    def __init__(self, path, parent=None, *, backend=None):
        super().__init__("Музыка приключения", parent)
        self.path = Path(path)
        self.backend = WindowsMusic() if backend is None else backend
        self.playing = False
        self.loaded_track = None
        self.track = QComboBox()
        self.track.setAccessibleName("Музыкальная тема")
        self.track.addItems([name for name, _ in TRACKS])
        self.toggle = QPushButton("Включить")
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setAccessibleName("Громкость музыки")
        self.volume.setMinimumWidth(100)
        selected, volume = self.load()
        self.track.setCurrentIndex(selected)
        self.volume.setValue(volume)
        self.caption = QLabel()
        self.status = QLabel("Три темы · без интернета")
        self.status.setProperty("secondary", True)
        from PySide6.QtWidgets import QVBoxLayout

        layout = QVBoxLayout(self)
        layout.addWidget(self.track)
        row = QHBoxLayout()
        row.addWidget(self.toggle)
        row.addWidget(self.volume, 1)
        row.addWidget(self.caption)
        layout.addLayout(row)
        layout.addWidget(self.status)
        self.update_caption()
        self.toggle.clicked.connect(self.toggle_playback)
        self.track.currentIndexChanged.connect(self.change_track)
        self.volume.valueChanged.connect(self.change_volume)

    def load(self):
        try:
            if self.path.stat().st_size > 2048:
                return 0, 20
            data = json.loads(self.path.read_text(encoding="utf-8"))
            selected, volume = data["track"], data["volume"]
            if type(selected) is int and 0 <= selected < len(TRACKS):
                if type(volume) is int and 0 <= volume <= 100:
                    return selected, volume
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return 0, 20

    def save(self):
        try:
            atomic_text(
                self.path,
                json.dumps({"track": self.track.currentIndex(), "volume": self.volume.value()}),
            )
        except OSError:
            self.status.setText("Настройки музыки не удалось сохранить.")

    def update_caption(self):
        self.caption.setText(f"{self.volume.value()} %")

    def start(self):
        index = self.track.currentIndex()
        path = resource_path("rpg_vkr/ui/assets/music/" + TRACKS[index][1])
        if self.loaded_track == index:
            self.backend.resume()
        else:
            self.backend.play(path, self.volume.value())
            self.loaded_track = index
        self.playing = True
        self.toggle.setText("Пауза")
        self.status.setText("Играет: " + TRACKS[index][0])

    def failure(self, error):
        try:
            self.backend.close()
        except OSError:
            pass
        self.playing = False
        self.loaded_track = None
        self.toggle.setText("Включить")
        self.status.setText(str(error))

    def toggle_playback(self):
        try:
            if self.playing:
                self.backend.pause()
                self.playing = False
                self.toggle.setText("Продолжить")
                self.status.setText("На паузе")
            else:
                self.start()
        except OSError as error:
            self.failure(error)

    def change_track(self):
        try:
            self.backend.close()
            self.loaded_track = None
            if self.playing:
                self.start()
        except OSError as error:
            self.failure(error)
        self.save()

    def change_volume(self):
        self.update_caption()
        try:
            self.backend.volume(self.volume.value())
        except OSError as error:
            self.failure(error)
        self.save()

    def shutdown(self):
        try:
            self.backend.close()
        except OSError:
            pass
