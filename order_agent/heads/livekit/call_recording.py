"""The caller's audio for a whole call, saved to test recognisers on real voices (spec 013 FR-006).

With ORDER_AGENT_SAVE_AUDIO=<folder> the agent's stt_node copies every audio frame it passes on into
``<folder>/<call start>.wav`` (16 kHz, mono, 16-bit, like what Whisper reads) and writes a line for each final
transcript to ``<folder>/<call start>.txt``: the seconds of audio heard so far, which recogniser (deepgram or whisper)
and its text. Nothing is created until the first frame arrives. The folder is git-ignored (``recordings/``); the Pipecat
head's own saving (heads/voice/fast_stt.py) saves per segment and is a separate thing.
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
from livekit import rtc

SAVED_RATE = 16000


class CallRecording:
    def __init__(self, folder: Path, stem: str) -> None:
        self._folder = Path(folder)
        self.stem = stem
        self._wav: wave.Wave_write | None = None
        self._resampler: rtc.AudioResampler | None = None
        self._resampler_rate = 0
        self._samples = 0
        self._noted = False
        self._closed = False

    @property
    def secs(self) -> float:
        """Seconds of audio saved so far."""
        return self._samples / SAVED_RATE

    def push(self, frame: rtc.AudioFrame) -> None:
        if self._closed:
            return
        mono = frame
        if frame.num_channels > 1:  # one channel is enough for a phone line: mix them
            mixed = np.frombuffer(frame.data, dtype=np.int16).reshape(-1, frame.num_channels).mean(axis=1)
            mono = rtc.AudioFrame(data=mixed.astype(np.int16).tobytes(), sample_rate=frame.sample_rate, num_channels=1,
                                  samples_per_channel=frame.samples_per_channel)
        frames = [mono]
        if frame.sample_rate != SAVED_RATE:
            if self._resampler is None or self._resampler_rate != frame.sample_rate:
                self._resampler = rtc.AudioResampler(frame.sample_rate, SAVED_RATE, num_channels=1)
                self._resampler_rate = frame.sample_rate
            frames = self._resampler.push(mono)
        for out in frames:
            self._write(out.data)

    def _write(self, data) -> None:
        if self._wav is None:
            self._folder.mkdir(parents=True, exist_ok=True)
            self._wav = wave.open(str(self._folder / f"{self.stem}.wav"), "wb")
            self._wav.setnchannels(1)
            self._wav.setsampwidth(2)
            self._wav.setframerate(SAVED_RATE)
        raw = bytes(data)
        self._wav.writeframes(raw)
        self._samples += len(raw) // 2

    def note(self, recogniser: str, text: str) -> None:
        """A final transcript: when (seconds of audio so far), which recogniser, what it heard."""
        if self._closed or not text:
            return
        self._folder.mkdir(parents=True, exist_ok=True)
        mode = "a" if self._noted else "w"  # a reused name starts a new file, like the WAV does
        self._noted = True
        with (self._folder / f"{self.stem}.txt").open(mode, encoding="utf-8") as f:
            f.write(f"{self.secs:6.1f} s\t{recogniser}\t{text}\n")

    def close(self) -> None:
        """Finishes the WAV (its header is written now); later frames are ignored."""
        self._closed = True
        if self._wav is None:
            return
        try:
            if self._resampler is not None:
                for out in self._resampler.flush():  # the last few milliseconds
                    self._write(out.data)
        finally:  # also when that last write fails: the header is finished and the file is released
            wav, self._wav = self._wav, None
            wav.close()
