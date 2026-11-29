"""Author three original instrumental loops. NumPy is an optional authoring tool only."""

import wave
from pathlib import Path

import numpy as np

RATE = 22050
DURATION = 48
DESTINATION = Path(__file__).resolve().parents[1] / "src/rpg_vkr/ui/assets/music"


def compose(name, chords, melody, tempo):
    total = int(RATE * DURATION)
    audio = np.zeros((total, 2), dtype=np.float64)

    def note(midi, start, length, strength, pan, *, soft=False):
        count = int(RATE * length)
        time = np.arange(count) / RATE
        frequency = 440 * 2 ** ((midi - 69) / 12)
        if soft:
            envelope = (1 - np.exp(-time * 4)) * np.exp(-time * 1.5 / length)
            sound = np.sin(2 * np.pi * frequency * time) * 0.7
            sound += np.sin(2 * np.pi * frequency * 2.001 * time) * 0.15
        else:
            envelope = (1 - np.exp(-time * 180)) * np.exp(-time * 3.5 / length)
            sound = sum(
                np.sin(2 * np.pi * frequency * harmonic * time)
                * np.exp(-time * harmonic * 0.9)
                / harmonic**1.65
                for harmonic in range(1, 7)
            )
        envelope *= np.minimum(1, (length - time) / 0.1)
        sound *= envelope * strength
        start_sample = int(start * RATE)
        left = np.sqrt((1 - pan) / 2)
        right = np.sqrt((1 + pan) / 2)
        # Wrap the release into the opening so the loop boundary remains musical.
        indices = (np.arange(count) + start_sample) % total
        np.add.at(audio[:, 0], indices, sound * left)
        np.add.at(audio[:, 1], indices, sound * right)

    beat = 60 / tempo
    for bar in range(int(DURATION / (4 * beat))):
        chord = chords[bar % len(chords)]
        start = bar * 4 * beat
        for index, pitch in enumerate(chord):
            note(pitch - 12, start, 4.5 * beat, 0.025, (index - 1) * 0.35, soft=True)
        for step in range(8):
            pitch = chord[(step + bar) % len(chord)] + 12
            note(pitch, start + step * beat / 2, 2.1, 0.075, (-1) ** step * 0.3)
        pitch = melody[bar % len(melody)]
        note(pitch, start + beat, 2.8 * beat, 0.045, 0.05, soft=True)
    # Quiet room reflections. A circular delay preserves continuity on repetition.
    dry = audio.copy()
    for delay, gain in ((0.23, 0.18), (0.47, 0.10), (0.73, 0.05)):
        audio += np.roll(dry[:, ::-1], int(RATE * delay), axis=0) * gain
    peak = np.max(np.abs(audio))
    audio *= 0.65 / max(peak, 0.01)
    pcm = (audio * 32767).astype("<i2")
    DESTINATION.mkdir(parents=True, exist_ok=True)
    with wave.open(str(DESTINATION / name), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(pcm.tobytes())


def main():
    compose(
        "harbor.wav",
        [(50, 53, 57), (46, 50, 53), (48, 52, 55), (45, 49, 52)],
        [74, 77, 76, 73, 74, 72, 69, 73],
        60,
    )
    compose(
        "forest.wav",
        [(52, 55, 59), (48, 52, 55), (55, 59, 62), (50, 54, 57)],
        [76, 79, 78, 74, 71, 76, 79, 78],
        60,
    )
    compose(
        "hearth.wav",
        [(48, 52, 55), (53, 57, 60), (45, 48, 52), (55, 59, 62)],
        [72, 76, 76, 74, 79, 77, 72, 74],
        80,
    )
    print(DESTINATION)


if __name__ == "__main__":
    main()
