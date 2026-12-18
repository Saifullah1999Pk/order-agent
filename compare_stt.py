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
import contextlib
import re
import wave
from collections.abc import AsyncIterator, Awaitable, Callable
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
BILLING_PAD_SECS = 1.0  # per clip, in the printed estimate only: a connection may be billed in whole seconds
SEEDED_NOTE = ("The browser and phone references were drafted from Whisper's own transcripts (recordings/reference/, "
               "see UNSURE.md) and are final only after the clips listed below have been checked by ear. "
               "The robot sets' references are the script text. Whisper's prompt and Deepgram's key terms come from "
               "one restaurant; Deepgram also gets the common dish words (COMMON_DISHES), as on a call, and Whisper "
               "does not. Dish names are scored from every restaurant's menu.")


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


def real_whisper(model_name: str, restaurant: str) -> Callable[[np.ndarray], str]:
    from order_agent.heads.livekit.local_stt import WhisperSTT, load_whisper_model

    hint, _ = _hint(restaurant)
    heard = WhisperSTT(model=load_whisper_model(model_name), hint=hint)
    return lambda samples: asyncio.run(heard._heard(samples))


GatewayOpener = Callable[[], contextlib.AbstractAsyncContextManager[Callable[[np.ndarray], Awaitable[str]]]]


def real_gateway(settings, hint: str) -> GatewayOpener:
    """Opens the gateway for a whole run: inside LiveKit's http context (the gateway STT takes its http session from it,
    and one context serves every clip, so they all run in one event loop), as ``async with opener() as hear``."""
    from livekit.agents import utils

    from order_agent.heads.livekit.session_factory import gateway_stt
    from order_agent.model.dishes import COMMON_DISHES

    @contextlib.asynccontextmanager
    async def open_gateway() -> AsyncIterator[Callable[[np.ndarray], Awaitable[str]]]:
        async with utils.http_context.open():
            gateway = gateway_stt(settings, hint, COMMON_DISHES)  # the same key terms as a restaurant call
            try:
                yield lambda samples: stream_through(gateway, samples)
            finally:
                await gateway.aclose()

    return open_gateway


# --- the report


def _rate(pair: tuple[int, int]) -> str:
    return f"{pair[0]}/{pair[1]}"


def _log_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for item in map(Path, paths):
        files += sorted(p for p in item.rglob("*") if p.suffix in (".log", ".txt")) if item.is_dir() else [item]
    return files


def _unsure_ids(root: Path) -> list[str]:
    """Clip numbers named in recordings/reference/UNSURE.md: references drafted by guesswork."""
    path = root / "recordings" / "reference" / "UNSURE.md"
    return re.findall(r"(?:\d{8}-)?\d{6}-\d{3}", path.read_text(encoding="utf-8")) if path.is_file() else []


def _to_check(set_name: str, by_name: dict[str, list[sc.ClipScore]], unsure: list[str]) -> list[tuple[int, str]]:
    """The clips Saif is asked to listen to, as (rank, line): numbers or dish names the two heard differently, then
    references that are guesses, then any other difference in words."""
    flagged = []
    names = list(by_name)
    for i, first in enumerate(by_name[names[0]]):
        scores = {n: by_name[n][i] for n in names}
        why = []
        if len(names) == 2 and sc.disagree(scores[names[0]], scores[names[1]]):
            why.append((0, "number or dish name differs"))
        if any(u in first.clip for u in unsure):
            why.append((1, "reference not confirmed"))
        if len(names) == 2 and not why and sc.normalise(scores[names[0]].hypothesis) != sc.normalise(scores[names[1]].hypothesis):
            why.append((2, "wording differs"))
        if why:
            texts = "; ".join(f"{n} {scores[n].hypothesis!r}" for n in names)
            flagged.append((min(r for r, _ in why),
                            f"- {set_name} {first.clip} ({', '.join(w for _, w in why)}): reference {first.reference!r}; {texts}"))
    return flagged


MAX_FAILURES_IN_A_ROW = 3  # then the gateway is left alone (credit refused, or it is down)


def _why(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


async def _hear_all(open_gateway: GatewayOpener, sets: dict[str, list[Clip]],
                    out: Callable[[str], None]) -> tuple[dict[str, list[str | None]], dict[tuple[str, int], str]]:
    """Every clip of every set through the gateway, in one event loop and one http context. A clip that fails is
    reported and skipped; after MAX_FAILURES_IN_A_ROW the rest are not tried. Returns the texts (None: failed) and
    the reasons by (set, clip number)."""
    heard: dict[str, list[str | None]] = {name: [None] * len(clips) for name, clips in sets.items()}
    errors: dict[tuple[str, int], str] = {}
    try:
        async with open_gateway() as hear:
            streak = 0
            for set_name, clips in sets.items():
                for i, clip in enumerate(clips):
                    if streak >= MAX_FAILURES_IN_A_ROW:
                        errors[(set_name, i)] = f"not tried: {MAX_FAILURES_IN_A_ROW} failures in a row before it"
                        continue
                    try:
                        heard[set_name][i] = heard_as_the_agent_reads(await hear(clip.samples))
                        streak = 0
                    except Exception as error:
                        streak += 1
                        errors[(set_name, i)] = _why(error)
                        out(f"Deepgram failed on {set_name} {clip.name}: {errors[(set_name, i)]}")
    except Exception as error:  # the gateway could not be opened at all
        out(f"The gateway could not be used: {_why(error)}")
        for set_name, clips in sets.items():
            for i in range(len(clips)):
                if heard[set_name][i] is None:
                    errors.setdefault((set_name, i), _why(error))
    return heard, errors


def main(argv: list[str] | None = None, *, whisper: Callable[[np.ndarray], str] | None = None,
         gateway: GatewayOpener | None = None, settings=None, out: Callable[[str], None] = print,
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

    # what the gateway may bill: the clip, the silence after it, and a margin per connection
    minutes = {name: sum(c.secs + TAIL_SECS + BILLING_PAD_SECS for c in clips) / 60 for name, clips in sets.items()}
    if "deepgram" in names and sets:
        out(f"This will send up to {sum(minutes.values()):.1f} minutes of audio to the LiveKit gateway (Deepgram): "
            + ", ".join(f"{n} {m:.2f}" for n, m in minutes.items()) + ".")
        if not args.yes:
            out("Nothing was sent. Run again with --yes to go ahead (it counts toward the free credit).")
            return 2

    hint, hint_names = _hint(args.restaurant) if sets else ("", [])
    phrases = sc.menu_phrases(hint_names)
    from order_agent.config import Settings

    whisper_model = Settings().whisper_model
    heard: dict[str, dict[str, list[str | None]]] = {name: {} for name in sets}
    failed: dict[tuple[str, int, str], str] = {}  # (set, clip number, recogniser) -> reason
    if sets and "whisper" in names:
        run_whisper = whisper or real_whisper(whisper_model, args.restaurant)
        for set_name, clips in sets.items():
            texts: list[str | None] = []
            for i, clip in enumerate(clips):
                try:
                    texts.append(heard_as_the_agent_reads(run_whisper(clip.samples)))
                except Exception as error:
                    texts.append(None)
                    failed[(set_name, i, "whisper")] = _why(error)
                    out(f"Whisper failed on {set_name} {clip.name}: {_why(error)}")
            heard[set_name]["whisper"] = texts
    if sets and "deepgram" in names:
        if gateway is None:
            from order_agent.config import load_settings

            gateway = real_gateway(settings or load_settings(), hint)
        texts_by_set, errors = asyncio.run(_hear_all(gateway, sets, out))
        for set_name, texts in texts_by_set.items():
            heard[set_name]["deepgram"] = texts
        failed.update({(set_name, i, "deepgram"): reason for (set_name, i), reason in errors.items()})

    # a clip a recogniser failed on is left out for both, so the two are scored on the same clips
    results: dict[str, dict[str, list[sc.ClipScore]]] = {}
    for set_name, by_name in heard.items():
        kept = [i for i in range(len(sets[set_name])) if all(texts[i] is not None for texts in by_name.values())]
        results[set_name] = {name: [sc.score_clip(sets[set_name][i].name, sets[set_name][i].reference, texts[i],
                                                  phrases, secs=sets[set_name][i].secs) for i in kept]
                             for name, texts in by_name.items()}

    when = today or date.today().isoformat()
    report = [f"# Speech recognition comparison {when}", "", f"Whisper model: {whisper_model}.", "", SEEDED_NOTE, ""]
    summary = []
    for set_name, by_name in results.items():
        report += [f"## {set_name}", "", "| recogniser | clips | numbers right | numbers right (strict) | dish names right | WER "
                   "| gateway minutes |", "|---|---|---|---|---|---|---|"]
        for name, scores in by_name.items():
            t = sc.total(scores)
            used = f"{minutes[set_name]:.2f}" if name == "deepgram" else "0"
            row = f"| {name} | {t.clips} | {_rate(t.numbers)} | {_rate(t.numbers_strict)} | {_rate(t.dishes)} | {t.wer_text()} | {used} |"
            report.append(row)
            summary.append(f"{set_name:12} {row}")
        report.append("")
    unsure = _unsure_ids(root)
    flagged = sorted(item for set_name, by_name in results.items() if by_name and any(by_name.values())
                     for item in _to_check(set_name, by_name, unsure))
    if results:
        report += ["## Clips to check by ear", "",
                   "References Saif is unsure of, and clips where the recognisers differ (numbers and dish names first). "
                   "Listen and say what was said.", ""]
        report += [line for _, line in flagged] or ["None."]
        report.append("")
        by_rank = [sum(1 for r, _ in flagged if r == rank) for rank in (0, 1, 2)]
        summary.append(f"{len(flagged)} clips to check by ear ({by_rank[0]} numbers or dish names, "
                       f"{by_rank[1]} unsure references, {by_rank[2]} wording)")
    if failed:
        names_of = {name: [c.name for c in clips] for name, clips in sets.items()}
        report += ["## Failed clips", "", "Left out of the scores of both recognisers.", ""]
        report += [f"- {set_name} {names_of[set_name][i]} ({who}): {reason}"
                   for (set_name, i, who), reason in sorted(failed.items())]
        report.append("")
        summary.append(f"{len(failed)} clip failures, listed in the report")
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
