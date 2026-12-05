"""Builds the bot's LLM service from settings (Gemini by default with a Groq backup, Groq optional)."""

from pipecat.pipeline.llm_switcher import LLMSwitcher
from pipecat.pipeline.service_switcher import ServiceSwitcherStrategyFailover
from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.groq.llm import GroqLLMService
from pipecat.services.llm_service import LLMService
from pipecat.services.ollama.llm import OLLamaLLMService

from order_agent.config import Settings, require_google_key
from order_agent.heads.voice.failover import GivesUpOnFailure


class FailoverGoogleLLMService(GivesUpOnFailure, GoogleLLMService):
    """Gemini that stops being used for the rest of the call once a request fails after its retries."""


class FailoverGroqLLMService(GivesUpOnFailure, GroqLLMService):
    """The backup: when it fails too, the switcher has nothing left and the call ends."""


# Groq's free tier caps output tokens per minute (qwen: 1000), counted from max_tokens; the default asked for 1651
# and the backup's first request was refused (live 2026-12-04). A phone turn is a sentence or a few tool calls.
BACKUP_MAX_TOKENS = 250


def _groq(settings: Settings, system_prompt: str, cls=GroqLLMService, max_tokens: int | None = None) -> GroqLLMService:
    llm = cls(
        api_key=settings.groq_api_key,
        settings=GroqLLMService.Settings(
            model=settings.groq_model,
            system_instruction=system_prompt,
            reasoning_effort=groq_reasoning_effort(settings.groq_model),
            **({"max_tokens": max_tokens} if max_tokens else {}),
        ),
    )
    # The opening and nudge messages use the "developer" role; send them as "user" messages.
    llm.supports_developer_role = False
    return llm


def llm_http_options() -> dict:
    """google-genai HTTP options: retry 429/503 with exponential backoff (2 s, 4 s)."""
    return {
        "retry_options": {
            "attempts": 3,
            "initial_delay": 2.0,
            "exp_base": 2.0,
            "http_status_codes": [429, 503],
        }
    }


def groq_reasoning_effort(model: str) -> str:
    """Qwen models stream reasoning inline in <think> tags unless it is switched off, and that
    text would be spoken. gpt-oss models cannot switch it off, so keep it short."""
    return "none" if model.startswith("qwen/") else "low"


def build_bot_llm(settings: Settings, system_prompt: str, gemini_model: str | None = None) -> LLMService:
    """The bot's LLM. `gemini_model` is the model chosen by the Gemini probe (ignored for Groq)."""
    if settings.llm_provider == "groq":
        if not settings.groq_api_key:
            raise RuntimeError(
                "ORDER_AGENT_LLM_PROVIDER=groq needs GROQ_API_KEY (put it in order-agent/.env)"
            )
        return _groq(settings, system_prompt)
    if settings.llm_provider == "ollama":
        # Local server, no key. qwen3 would otherwise stream a hidden <think> block that gets spoken
        # and costs seconds per turn; `reasoning_effort: none` is what Ollama's /v1 endpoint honours
        # (`think: false` is ignored there). The service already sends "developer" messages as "user".
        return OLLamaLLMService(
            base_url=settings.ollama_base_url,
            settings=OLLamaLLMService.Settings(
                model=settings.ollama_model,
                system_instruction=system_prompt,
                extra={"reasoning_effort": "none"},
            ),
        )
    backup = settings.backup_llm == "groq" and bool(settings.groq_api_key)
    gemini = (FailoverGoogleLLMService if backup else GoogleLLMService)(
        api_key=require_google_key(settings),
        settings=GoogleLLMService.Settings(
            model=gemini_model or settings.model,
            system_instruction=system_prompt,
        ),
        http_options=llm_http_options(),
    )
    if not backup:
        return gemini
    return LLMSwitcher(llms=[gemini, _groq(settings, system_prompt, FailoverGroqLLMService, BACKUP_MAX_TOKENS)], strategy_type=ServiceSwitcherStrategyFailover)
