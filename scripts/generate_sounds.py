#!/usr/bin/env python3
"""Generate bundled license-free .wav notification chimes using only Python stdlib."""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

SAMPLE_RATE = 44100
OUT_DIR = Path(__file__).resolve().parent.parent / "src" / "wmu" / "sounds"


def _synth_note(
    freq: float,
    duration: float,
    volume: float = 0.45,
    attack: float = 0.012,
    release: float = 0.14,
) -> list[float]:
    """Generate a warm bell-like tone with gentle harmonics and an ADSR-style envelope."""
    total = int(SAMPLE_RATE * duration)
    attack_samples = max(1, int(SAMPLE_RATE * attack))
    release_samples = max(1, int(SAMPLE_RATE * release))
    samples: list[float] = []

    for i in range(total):
        t = i / SAMPLE_RATE
        # Fundamental + soft 2nd and 3rd harmonics for a chime-like timbre
        raw = (
            0.72 * math.sin(2.0 * math.pi * freq * t)
            + 0.20 * math.sin(2.0 * math.pi * freq * 2.0 * t)
            + 0.08 * math.sin(2.0 * math.pi * freq * 3.0 * t)
        )
        # Smooth natural exponential decay
        decay = math.exp(-3.2 * (t / max(duration, 0.001)))
        if i < attack_samples:
            env = i / attack_samples
        elif i >= total - release_samples:
            env = (total - i) / release_samples
        else:
            env = 1.0
        samples.append(raw * volume * env * (0.35 + 0.65 * decay))

    return samples


def _render_sequence(notes: list[tuple[float, float, float, float]]) -> list[float]:
    """Place (freq_hz, start_sec, duration_sec, volume) notes into one mono buffer."""
    total_len = max(int(SAMPLE_RATE * (start + dur)) for _, start, dur, _ in notes)
    buf = [0.0] * total_len

    for freq, start, dur, vol in notes:
        offset = int(SAMPLE_RATE * start)
        tone = _synth_note(freq, dur, volume=vol)
        for idx, val in enumerate(tone):
            buf[offset + idx] += val

    # Normalize gently if any overlap exceeds 0.92 peak
    peak = max((abs(s) for s in buf), default=0.0)
    if peak > 0.92:
        scale = 0.92 / peak
        buf = [s * scale for s in buf]

    return buf


def _write_wav(path: Path, samples: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        frames = bytearray()
        for s in samples:
            clamped = max(-1.0, min(1.0, s))
            frames.extend(struct.pack("<h", int(clamped * 32767)))
        wf.writeframes(bytes(frames))


def main() -> None:
    chimes: dict[str, list[tuple[float, float, float, float]]] = {
        # Warm ascending C major triad (C5 - E5 - G5)
        "agent_done.wav": [
            (523.25, 0.00, 0.34, 0.42),
            (659.25, 0.14, 0.34, 0.44),
            (783.99, 0.28, 0.56, 0.48),
        ],
        # Urgent crisp double-ping (A5 - A5)
        "agent_attention.wav": [
            (880.00, 0.00, 0.16, 0.52),
            (880.00, 0.22, 0.24, 0.55),
        ],
        # Clean rising two-note chime (G4 - D5)
        "cmd_done.wav": [
            (392.00, 0.00, 0.24, 0.45),
            (587.33, 0.16, 0.46, 0.48),
        ],
        # Distinct low descending tone (E4 - B3)
        "cmd_failed.wav": [
            (329.63, 0.00, 0.24, 0.50),
            (246.94, 0.20, 0.44, 0.52),
        ],
    }

    for filename, notes in chimes.items():
        target = OUT_DIR / filename
        _write_wav(target, _render_sequence(notes))
        print(f"generated {target}")


if __name__ == "__main__":
    main()
