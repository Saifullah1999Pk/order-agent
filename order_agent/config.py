"""Runtime settings loaded from .env and environment variables."""

import os
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


class Settings(BaseModel):
    google_api_key: str | None = None
    groq_api_key: str | None = None
    model: str = "gemini-3.5-flash-lite"
    fallback_model: str = "gemini-2.5-flash"
    # LiveKit head: more models, asked in turn when those before are slow or refuse (both ran out of their free daily
    # quota on 2026-12-26; it is counted per model). ORDER_AGENT_MORE_MODELS: names joined by commas, or "none".
    # Checked 2026-12-26: the preview models are not on API v1; gemini-3.8-flash took over 12 s with the tools.
    more_models: tuple[str, ...] = ("gemini-3.1-flash-lite",)
    llm_provider: Literal["gemini", "groq", "ollama"] = "gemini"
    groq_model: str = "qwen/qwen3.8-27b"
    # Groq is for testing (the judge), not part of the agent (Saif, 2026-12-06): both Groq uses are off unless asked.
    backup_llm: Literal["groq", "none"] = "none"  # "groq": Groq answers when Gemini fails mid-call (needs GROQ_API_KEY)
    # "local": Whisper on this machine. "deepgram": Deepgram through LiveKit's gateway, local Whisper second (LiveKit
    # head only, spec 013; the default since 2026-12-18: on the Pipecat head it means local). "groq": Groq's hosted
    # Whisper first, local as a hedge (Pipecat head only; needs GROQ_API_KEY).
    stt: Literal["groq", "local", "deepgram"] = "deepgram"
    deepgram_model: str = "deepgram/nova-3"  # the gateway's model name
    acknowledge: Literal["on", "off"] = "on"  # a short "Okay." while a turn's tools run (off in scored text runs)
    ollama_model: str = "qwen3:8b"
    ollama_base_url: str = "http://localhost:11434/v1"
    reports_dir: Path = Path("reports")
    brief_path: Path = Path("briefs/example.yaml")
    call_time: datetime | None = None
    # Local Whisper model: "small" heard Saif's real voice far better than "base" (2026-12-06), at about 2 s a line.
    whisper_model: str = "small"
    save_audio: Path | None = None  # a folder: save every segment the bot hears (WAV + text), to test recognisers
    # LiveKit head (spec 011). Hosted LiveKit Cloud or the local dev server differ only in these three (FR-007).
    livekit_url: str | None = None
    livekit_api_key: str | None = None
    livekit_api_secret: str | None = Field(default=None, repr=False)
    # The LiveKit agent's call-start/call-end callbacks to the web app (contracts/agent-callbacks.md).
    internal_token: str | None = Field(default=None, repr=False)
    web_url: str = "http://127.0.0.1:7860"
    # End-of-turn detection on LiveKit: the local v1-mini model, or Silero VAD alone (open item O3's fallback).
    turn: Literal["v1-mini", "vad"] = "v1-mini"

    # The agent's dispatch name on LiveKit; a test agent and its web app use another one (spec 012 FR-014).
    livekit_name: str = "order-agent"
    # Phone calls (spec 012). The saved phones; the trunk is only needed for real numbers (tel: addresses).
    phones_path: Path = Path("phones.yaml")
    sip_host: str | None = None
    sip_user: str | None = None
    sip_password: str | None = Field(default=None, repr=False)
    sip_from: str | None = None  # the caller's number or name the phone shows
    # Encrypted call audio (SRTP): "allow" offers it, so phone apps that insist on it (Linphone answered 488) take the call.
    sip_encryption: Literal["off", "allow", "require"] = "allow"
    phone_attempts: int = Field(default=3, ge=1, le=3)  # in total; never more than 3 (FR-005)
    phone_retry_secs: int = Field(default=30, ge=0, le=600)  # the wait between two attempts
    phone_ring_secs: int = Field(default=30, ge=1, le=80)  # how long one attempt rings

    # The help line customers phone (spec 012 US3), set up by `python -m order_agent.heads.livekit.phone setup-line`:
    # what they dial at LiveKit's SIP address, and the login their phone needs.
    line_name: str | None = None
    line_user: str | None = None
    line_password: str | None = Field(default=None, repr=False)

    @property
    def livekit_configured(self) -> bool:
        """True when the LiveKit URL, key and secret are all set (else the LiveKit head answers 503)."""
        return bool(self.livekit_url and self.livekit_api_key and self.livekit_api_secret)


def require_google_key(settings: Settings) -> str:
    """The Gemini key, or a clear error when a Gemini path needs it and it is not set."""
    if not settings.google_api_key:
        raise RuntimeError("GOOGLE_API_KEY is not set (put it in order-agent/.env); the Gemini path needs it")
    return settings.google_api_key


def _names(text: str | None) -> tuple[str, ...] | None:
    """Names joined by commas; "none" for none, nothing for the default."""
    if not text:
        return None
    if text.strip() == "none":
        return ()
    return tuple(name.strip() for name in text.split(",") if name.strip())


def load_settings() -> Settings:
    load_dotenv()
    values = {
        "google_api_key": os.getenv("GOOGLE_API_KEY"),
        "groq_api_key": os.getenv("GROQ_API_KEY"),
        "model": os.getenv("ORDER_AGENT_MODEL"),
        "fallback_model": os.getenv("ORDER_AGENT_FALLBACK_MODEL"),
        "more_models": _names(os.getenv("ORDER_AGENT_MORE_MODELS")),
        "llm_provider": os.getenv("ORDER_AGENT_LLM_PROVIDER"),
        "groq_model": os.getenv("ORDER_AGENT_GROQ_MODEL"),
        "backup_llm": os.getenv("ORDER_AGENT_BACKUP_LLM"),
        "stt": os.getenv("ORDER_AGENT_STT"),
        "deepgram_model": os.getenv("ORDER_AGENT_DEEPGRAM_MODEL"),
        "acknowledge": os.getenv("ORDER_AGENT_ACK"),
        "ollama_model": os.getenv("ORDER_AGENT_OLLAMA_MODEL"),
        "ollama_base_url": os.getenv("ORDER_AGENT_OLLAMA_URL"),
        "reports_dir": os.getenv("ORDER_REPORTS_DIR"),
        "brief_path": os.getenv("ORDER_BRIEF"),
        "call_time": os.getenv("ORDER_CALL_TIME"),
        "save_audio": os.getenv("ORDER_AGENT_SAVE_AUDIO"),
        "whisper_model": os.getenv("ORDER_AGENT_WHISPER_MODEL"),
        "livekit_url": os.getenv("LIVEKIT_URL"),
        "livekit_api_key": os.getenv("LIVEKIT_API_KEY"),
        "livekit_api_secret": os.getenv("LIVEKIT_API_SECRET"),
        "internal_token": os.getenv("ORDER_AGENT_INTERNAL_TOKEN"),
        "web_url": os.getenv("ORDER_AGENT_WEB_URL"),
        "turn": os.getenv("ORDER_AGENT_TURN"),
        "livekit_name": os.getenv("ORDER_AGENT_LIVEKIT_NAME"),
        "phones_path": os.getenv("ORDER_AGENT_PHONES"),
        "sip_host": os.getenv("ORDER_AGENT_SIP_HOST"),
        "sip_user": os.getenv("ORDER_AGENT_SIP_USER"),
        "sip_password": os.getenv("ORDER_AGENT_SIP_PASSWORD"),
        "sip_from": os.getenv("ORDER_AGENT_SIP_FROM"),
        "sip_encryption": os.getenv("ORDER_AGENT_SIP_ENCRYPTION"),
        "phone_attempts": os.getenv("ORDER_AGENT_PHONE_ATTEMPTS"),
        "phone_retry_secs": os.getenv("ORDER_AGENT_PHONE_RETRY_SECS"),
        "phone_ring_secs": os.getenv("ORDER_AGENT_PHONE_RING_SECS"),
        "line_name": os.getenv("ORDER_AGENT_LINE_NAME"),
        "line_user": os.getenv("ORDER_AGENT_LINE_USER"),
        "line_password": os.getenv("ORDER_AGENT_LINE_PASSWORD"),
    }
    return Settings(**{k: v for k, v in values.items() if v or (k == "more_models" and v == ())})


async def pick_model(settings: Settings, probe: Callable[[str], Awaitable[bool]]) -> str:
    """Return the primary model if the probe succeeds, else the fallback."""
    if await probe(settings.model):
        return settings.model
    return settings.fallback_model
