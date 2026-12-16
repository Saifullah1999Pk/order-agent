"""The robot phone's sound: G.711 u-law, 8 kHz mono, in 20 ms packets, and noticing when the far end has finished
speaking. numpy only: Python's audioop module is gone from 3.13."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

RATE = 8000
PACKET_SECS = 0.02
PACKET = int(RATE * PACKET_SECS)  # samples, and bytes of u-law
SILENCE = b"\xff"
LOUD = 250.0  # RMS of a packet with speech in it; a phone line's silence is far below
WORD_SECS = 0.1  # shorter than this it is a click, not a word
_BIAS, _CLIP = 132, 32635


def to_ulaw(samples: np.ndarray) -> bytes:
    """16-bit samples as u-law."""
    values = samples.astype(np.int32)
    size = np.minimum(np.abs(values), _CLIP) + _BIAS
    exponent = np.floor(np.log2(size)).astype(np.int32) - 7
    mantissa = (size >> (exponent + 3)) & 0x0F
    sign = np.where(values < 0, 0x80, 0)
    return (~(sign | (exponent << 4) | mantissa) & 0xFF).astype(np.uint8).tobytes()


def _table() -> np.ndarray:
    code = ~np.arange(256) & 0xFF
    size = ((((code & 0x0F) << 3) + _BIAS) << ((code >> 4) & 0x07)) - _BIAS
    return np.where(code & 0x80, -size, size).astype(np.int16)


_LINEAR = _table()


def from_ulaw(data: bytes) -> np.ndarray:
    return _LINEAR[np.frombuffer(data, np.uint8)]


def to_8k(samples: np.ndarray, rate: int) -> np.ndarray:
    """Resampled to 8 kHz, with everything above 4 kHz cut off (through the spectrum: these are short clips)."""
    if rate == RATE or not len(samples):
        return samples.astype(np.int16)
    length = round(len(samples) * RATE / rate)
    spectrum = np.fft.rfft(samples.astype(np.float64))[:length // 2 + 1]
    out = np.fft.irfft(spectrum, length) * (length / len(samples))
    return np.clip(np.round(out), -32768, 32767).astype(np.int16)


def read_wav(path: Path) -> np.ndarray:
    """A 16-bit mono WAV at 8 kHz."""
    with wave.open(str(path), "rb") as clip:
        if clip.getsampwidth() != 2 or clip.getnchannels() != 1:
            raise ValueError(f"{path.name} is not a 16-bit mono WAV")
        return to_8k(np.frombuffer(clip.readframes(clip.getnframes()), np.int16), clip.getframerate())


def write_wav(path: Path, samples: np.ndarray, rate: int = RATE) -> None:
    with wave.open(str(path), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(samples.astype(np.int16).tobytes())


def beep() -> np.ndarray:
    """An answering machine's tone, half a second."""
    return (8000 * np.sin(2 * np.pi * 1000 * np.arange(RATE // 2) / RATE)).astype(np.int16)


def loud(samples: np.ndarray) -> bool:
    return len(samples) > 0 and float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) >= LOUD


def first_word_secs(sound: np.ndarray) -> float | None:
    """When the first speech starts in a recording, a click aside; None: there is none."""
    run = 0
    for number in range(len(sound) // PACKET):
        run = run + 1 if loud(sound[number * PACKET:(number + 1) * PACKET]) else 0
        if run * PACKET_SECS >= WORD_SECS:
            return (number + 1 - run) * PACKET_SECS
    return None


class FarEnd:
    """Whether the far end has taken its turn: enough speech (more than the agent's short "Okay."), then a gap longer
    than its pauses between sentences. No packets at all count as silence."""

    def __init__(self, *, min_turn: float, turn_gap: float) -> None:
        self._min_turn, self._turn_gap = min_turn, turn_gap
        self._turn_secs = 0.0
        self._last_loud = float("-inf")
        self.voiced_secs = 0.0  # of the whole call

    def heard(self, samples: np.ndarray, now: float) -> None:
        if loud(samples):
            if now - self._last_loud > self._turn_gap:
                self._turn_secs = 0.0  # what came before the gap was too short to be a turn
            secs = len(samples) / RATE
            self._turn_secs += secs
            self.voiced_secs += secs
            self._last_loud = now

    def speaking(self) -> bool:
        """It is in the middle of a turn (perhaps in a pause)."""
        return self._turn_secs >= self._min_turn

    def finished(self, now: float) -> bool:
        return self.speaking() and now - self._last_loud > self._turn_gap

    def quiet_secs(self, now: float) -> float:
        return now - self._last_loud

    def reset(self) -> None:
        self._turn_secs = 0.0
