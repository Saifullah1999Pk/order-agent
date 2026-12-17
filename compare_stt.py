"""Compare local Whisper and Deepgram (through LiveKit's gateway) on the same audio (spec 013 T009).

    uv run python compare_stt.py --set browser --only whisper          # local Whisper only: no gateway, no credit
    uv run python compare_stt.py --set browser,phone,robot,robot-phone  # prints the gateway minutes it would use, stops
    uv run python compare_stt.py --set browser,phone,robot,robot-phone --yes
    uv run python compare_stt.py --set calls --calls recordings/calls --yes   # saved call audio (ORDER_AGENT_SAVE_AUDIO)
    uv run python compare_stt.py --logs call1.log logs/                       # delays only: reads logs, uses nothing

Sets: ``browser`` (recordings/*.wav with recordings/reference/<name>.txt), ``phone`` (the same, converted to phone
quality: 8 kHz, mu-law), ``robot`` and ``robot-phone`` (voices/*.wav, the robot phone's lines, plain and converted) and
``calls`` (the folder of --calls: <call>.wav with <call>.reference.txt). Whisper is the agent's (same model and prompt);
Deepgram is the same gateway STT the agent builds, fed the file in 20 ms frames faster than real time.

Before any gateway use it prints how many minutes of audio it will send, and stops unless ``--yes``. It writes
evals/results/stt-<date>.md (git-ignored): per set and recogniser the clips, numbers right, dish names right, word error
rate and gateway minutes, then the clips where the two disagree on a number or a dish name (with both texts and the
reference), to check by ear, then delays from ``--logs``."""

from __future__ import annotations

import argparse
import asyncio
import wave
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np

from order_agent.evaltools import stt_compare as sc

ROOT = Path(__file__).parent.resolve()
RESTAURANT = "bundu_khan"
RATE = 16000
FRAME = 320  # 20 ms
TAIL_SECS = 0.5  # silence after a clip, so the gateway ends the sentence
SETS = ("browser", "phone", "robot", "robot-phone", "calls")
GATEWAY_TIMEOUT_SECS = 60.0
NAMES = ("whisper", "deepgram")


@dataclass
class Clip:
    name: str
    samples: np.ndarray  # float32, 16 kHz mono, [-1, 1]
    reference: str

    @property
    def secs(self) -> float:
        return len(self.samples) / RATE


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        channels, rate = w.getnchannels(), w.getframerate()
    x = raw.astype(np.float32) / 32768
    if channels > 1:
        x = x[: len(x) // channels * channels].reshape(-1, channels).mean(axis=1)
    return sc.resample(x, rate, RATE)


def _text(path: Path) -> str | None:
    return path.read_text(encoding="utf-8").strip() if path.is_file() else None


def browser_clips(root: Path) -> list[Clip]:
    folder = root / "recordings"
    clips = []
    for wav in sorted(folder.glob("*.wav")):
        reference = _text(folder / "reference" / f"{wav.stem}.txt")
        if reference is not None:  # an empty reference is a silent clip
            clips.append(Clip(wav.stem, read_wav(wav), reference))
    return clips


def robot_clips(root: Path) -> list[Clip]:
    from order_agent.evaltools.robot_phone.scripts import all_lines, voice_file

    clips = []
    for line in all_lines():
        wav = voice_file(root / "voices", line)
        if wav.is_file():
            clips.append(Clip(wav.stem, read_wav(wav), line))
    return clips


def call_clips(folder: Path | None) -> list[Clip]:
    clips = []
    for wav in sorted(folder.glob("*.wav")) if folder else []:
        reference = _text(wav.with_name(f"{wav.stem}.reference.txt"))
        if reference is not None:
            clips.append(Clip(wav.stem, read_wav(wav), reference))
    return clips


def converted(clips: list[Clip]) -> list[Clip]:
    return [Clip(c.name, sc.phone_quality(c.samples), c.reference) for c in clips]


def load_set(name: str, root: Path, calls: Path | None) -> list[Clip]:
    if name == "browser":
        return browser_clips(root)
    if name == "phone":
        return converted(browser_clips(root))
    if name == "robot":
        return robot_clips(root)
    if name == "robot-phone":
        return converted(robot_clips(root))
    return call_clips(calls)


# --- the recognisers


def heard_as_the_agent_reads(text: str) -> str:
    """The agent reads "$1.50" as 150 rupees, whichever recogniser it came from."""
    from order_agent.heads.shared.hearing import as_rupees

    return as_rupees(text)


async def stream_through(gateway, samples: np.ndarray, *, timeout: float = GATEWAY_TIMEOUT_SECS) -> str:
    """A clip streamed through a gateway STT in 20 ms frames (then half a second of silence): its final transcripts."""
    from livekit import rtc
    from livekit.agents import stt

    stream = gateway.stream()
    padded = np.concatenate([samples, np.zeros(int(TAIL_SECS * RATE), np.float32)])
    ints = np.clip(padded * 32768, -32768, 32767).astype(np.int16)
    for start in range(0, len(ints) - FRAME + 1, FRAME):
        chunk = ints[start:start + FRAME]
        stream.push_frame(rtc.AudioFrame(data=chunk.tobytes(), sample_rate=RATE, num_channels=1, samples_per_channel=FRAME))
        if start // FRAME % 50 == 0:
            await asyncio.sleep(0)
    stream.end_input()
    texts: list[str] = []

    async def read() -> None:
        async for event in stream:
            if event.type == stt.SpeechEventType.FINAL_TRANSCRIPT and event.alternatives and event.alternatives[0].text.strip():
                texts.append(event.alternatives[0].text.strip())

    try:
        await asyncio.wait_for(read(), timeout)
    finally:
        await stream.aclose()
    return " ".join(texts)


def _hint(restaurant: str) -> tuple[str, list[str]]:
    """The agent's Whisper prompt for this restaurant, and every dish name of every restaurant for scoring."""
    from order_agent.jobs.restaurant_order.hint import stt_hint
    from order_agent.model.brief import load_brief
    from order_agent.model.restaurant import load_restaurant

    names = {p.stem: load_restaurant(p).item_names() for p in sorted((ROOT / "restaurants").glob("*.yaml"))}
    brief = load_brief(ROOT / "briefs" / "example.yaml")
    every = [n for group in names.values() for n in group]
    return stt_hint(brief, names.get(restaurant, every)), every


def real_whisper(root: Path, restaurant: str) -> Callable[[np.ndarray], str]:
    from order_agent.config import Settings
    from order_agent.heads.livekit.local_stt import WhisperSTT, load_whisper_model

    hint, _ = _hint(restaurant)
    heard = WhisperSTT(model=load_whisper_model(Settings().whisper_model), hint=hint)
    return lambda samples: asyncio.run(heard._heard(samples))


def real_gateway(root: Path, restaurant: str) -> Callable[[np.ndarray], Awaitable[str]]:
    from order_agent.config import load_settings
    from order_agent.heads.livekit.session_factory import gateway_stt

    hint, _ = _hint(restaurant)
    gateway = gateway_stt(load_settings(), hint)
    return lambda samples: stream_through(gateway, samples)


# --- the report


def _rate(pair: tuple[int, int]) -> str:
    return f"{pair[0]}/{pair[1]}"


def _log_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for item in map(Path, paths):
        files += sorted(p for p in item.rglob("*") if p.suffix in (".log", ".txt")) if item.is_dir() else [item]
    return files


def main(argv: list[str] | None = None, *, whisper: Callable[[np.ndarray], str] | None = None,
         gateway: Callable[[np.ndarray], Awaitable[str]] | None = None, out: Callable[[str], None] = print,
         today: str | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare Whisper and Deepgram on the same audio.")
    parser.add_argument("--set", default=None, help=f"comma list of {', '.join(SETS)} (default: all but calls)")
    parser.add_argument("--only", choices=NAMES, help="run one recogniser only (whisper uses no gateway)")
    parser.add_argument("--calls", type=Path, help="a folder of saved call audio with <call>.reference.txt")
    parser.add_argument("--logs", nargs="*", help="call logs (files or folders): delays per recogniser")
    parser.add_argument("--restaurant", default=RESTAURANT)
    parser.add_argument("--limit", type=int, help="at most this many clips per set")
    parser.add_argument("--yes", action="store_true", help="agree to the gateway use that is printed")
    parser.add_argument("--root", type=Path, default=ROOT, help="where recordings/, voices/ and evals/results/ are")
    args = parser.parse_args(argv)
    root = args.root
    wanted = [s for s in (args.set or ("" if args.logs is not None else ",".join(s for s in SETS if s != "calls"))).split(",") if s]
    unknown = [s for s in wanted if s not in SETS]
    if unknown:
        parser.error(f"unknown set {unknown[0]!r}; the sets are {', '.join(SETS)}")
    names = [n for n in NAMES if args.only in (None, n)]

    sets = {name: load_set(name, root, args.calls)[: args.limit] for name in wanted}
    for name, clips in sets.items():
        if not clips:
            out(f"The {name} set has no clips (a clip needs its reference text).")
    sets = {name: clips for name, clips in sets.items() if clips}

    minutes = {name: sum(c.secs + TAIL_SECS for c in clips) / 60 for name, clips in sets.items()}
    if "deepgram" in names and sets:
        out(f"This will send {sum(minutes.values()):.1f} minutes of audio to the LiveKit gateway (Deepgram): "
            + ", ".join(f"{n} {m:.2f}" for n, m in minutes.items()) + ".")
        if not args.yes:
            out("Nothing was sent. Run again with --yes to go ahead (it counts toward the free credit).")
            return 2

    hint_names = _hint(args.restaurant)[1] if sets else []
    phrases = sc.menu_phrases(hint_names)
    recognisers: dict[str, Callable[[np.ndarray], str]] = {}
    if sets and "whisper" in names:
        run_whisper = whisper or real_whisper(root, args.restaurant)
        recognisers["whisper"] = lambda samples: heard_as_the_agent_reads(run_whisper(samples))
    if sets and "deepgram" in names:
        run_gateway = gateway or real_gateway(root, args.restaurant)
        recognisers["deepgram"] = lambda samples: heard_as_the_agent_reads(asyncio.run(run_gateway(samples)))

    results: dict[str, dict[str, list[sc.ClipScore]]] = {}
    for set_name, clips in sets.items():
        results[set_name] = {}
        for name, hear in recognisers.items():
            results[set_name][name] = [sc.score_clip(c.name, c.reference, hear(c.samples), phrases, secs=c.secs)
                                       for c in clips]

    when = today or date.today().isoformat()
    report = [f"# Speech recognition comparison {when}", ""]
    summary = []
    for set_name, by_name in results.items():
        report += [f"## {set_name}", "", "| recogniser | clips | numbers right | dish names right | WER | gateway minutes |",
                   "|---|---|---|---|---|---|"]
        for name, scores in by_name.items():
            t = sc.total(scores)
            used = f"{minutes[set_name]:.2f}" if name == "deepgram" else "0"
            row = f"| {name} | {t.clips} | {_rate(t.numbers)} | {_rate(t.dishes)} | {t.wer:.1%} | {used} |"
            report.append(row)
            summary.append(f"{set_name:12} {row}")
        report.append("")
    flagged = []
    for set_name, by_name in results.items():
        if len(by_name) == 2:
            for a, b in zip(by_name["whisper"], by_name["deepgram"], strict=True):
                if sc.disagree(a, b):
                    flagged.append(f"- {set_name} {a.clip}: reference {a.reference!r}; whisper {a.hypothesis!r}; "
                                   f"deepgram {b.hypothesis!r}")
    if len(recognisers) == 2:
        report += ["## Clips where the recognisers disagree", "",
                   "On a number or a dish name. Listen to these and say which is right.", ""]
        report += flagged or ["None."]
        report.append("")
    if args.logs is not None:
        turns = [t for f in _log_files(args.logs) for t in sc.parse_log(f.read_text(encoding="utf-8", errors="replace").splitlines())]
        report += ["## Delays", "", "| recogniser | turns | median STT | median reply |", "|---|---|---|---|"]
        for name, d in sorted(sc.median_delays(turns).items()):
            stt_text = f"{d.stt:.2f} s" if d.stt is not None else "n/a"
            row = f"{name} | {d.turns} | {stt_text} | {d.reply:.2f} s"
            report.append(f"| {row} |")
            summary.append(f"delays       {row}")
        report.append("")

    if results or args.logs is not None:
        folder = root / "evals" / "results"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"stt-{when}.md"
        path.write_text("\n".join(report), encoding="utf-8")
        out("\n".join(summary))
        out(f"Report: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
