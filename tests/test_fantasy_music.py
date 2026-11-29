"""Music controls persist UI settings and never need an audio device in the test suite."""

import json
import wave

from rpg_vkr.resources import resource_path
from rpg_vkr.ui.music import TRACKS, MusicControls


class Playback:
    def __init__(self):
        self.events = []

    def play(self, path, volume):
        self.events.append(("play", path.name, volume))

    def pause(self):
        self.events.append(("pause",))

    def resume(self):
        self.events.append(("resume",))

    def volume(self, value):
        self.events.append(("volume", value))

    def close(self):
        self.events.append(("close",))


def test_music_starts_silent_pauses_resumes_and_remembers_controls(qt_app, tmp_path):
    backend = Playback()
    path = tmp_path / "music.json"
    panel = MusicControls(path, backend=backend)
    assert not panel.playing and not backend.events
    panel.toggle.click()
    panel.toggle.click()
    panel.toggle.click()
    assert backend.events == [("play", "harbor.wav", 20), ("pause",), ("resume",)]
    panel.track.setCurrentIndex(1)
    assert backend.events[-2:] == [("close",), ("play", "forest.wav", 20)]
    panel.volume.setValue(7)
    assert backend.events[-1] == ("volume", 7)
    panel.shutdown()
    assert backend.events[-1] == ("close",)
    restored = MusicControls(path, backend=Playback())
    assert restored.track.currentIndex() == 1 and restored.volume.value() == 7
    assert not restored.playing and not restored.backend.events
    panel.deleteLater()
    restored.deleteLater()


def test_broken_device_stops_playback_and_invalid_preferences_use_defaults(qt_app, tmp_path):
    class Broken(Playback):
        def play(self, path, volume):
            raise OSError("Аудиоустройство недоступно")

    path = tmp_path / "music.json"
    path.write_text(json.dumps({"track": True, "volume": -1}))
    panel = MusicControls(path, backend=Broken())
    panel.toggle.click()
    assert panel.volume.value() == 20 and panel.track.currentIndex() == 0
    assert not panel.playing and panel.loaded_track is None
    assert "недоступно" in panel.status.text()
    assert panel.backend.events[-1] == ("close",)
    panel.deleteLater()


def test_bundled_music_is_pcm_stereo_with_headroom():
    import array

    for _, name in TRACKS:
        with wave.open(str(resource_path("rpg_vkr/ui/assets/music/" + name))) as track:
            assert (track.getnchannels(), track.getsampwidth(), track.getframerate()) == (
                2,
                2,
                22050,
            )
            assert track.getnframes() == 48 * 22050
            samples = array.array("h", track.readframes(track.getnframes()))
            assert 1000 < max(map(abs, samples)) < 30000
