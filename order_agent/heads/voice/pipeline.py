"""The voice head's pipeline: Pipecat STT -> LLM -> TTS wired onto a CallController.

Whisper STT (Groq first, local hedge) -> Gemini LLM (with order tools) -> local Kokoro TTS.
"""

from loguru import logger

from order_agent.config import Settings, load_settings, pick_model
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard  # the restaurant job's goodbye lines over the generic filter
from order_agent.heads.voice.clause_tts import ClauseKokoroTTSService
from order_agent.heads.voice.acknowledge import attach_acknowledgement
from order_agent.heads.voice.bridge import register_events
from order_agent.heads.voice.call_request import brief_for_call, karachi_now, settings_brief
from order_agent.heads.voice.call_slot import CALL_SLOT, run_in_slot
from order_agent.heads.voice.failover import attach_failover
from order_agent.heads.voice.fast_stt import build_stt
from order_agent.heads.voice.hooks import CallResultSender, PipecatHooks
from order_agent.heads.voice.latency import latency_observer
from order_agent.heads.voice.listener import RestaurantTextObserver
from order_agent.heads.voice.llm_factory import build_bot_llm
from order_agent.heads.voice.probe import make_probe
from order_agent.heads.voice.tools import build_tools
from order_agent.model.brief import OrderBrief
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.evals.transport import EvalTransportParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_text_processor import LLMTextProcessor
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.kokoro.tts import KokoroTTSService
from pipecat.transports.base_transport import BaseTransport, TransportParams
from pipecat.workers.runner import WorkerRunner

transport_params = {
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    "eval": lambda: EvalTransportParams(audio_in_enabled=True, audio_out_enabled=True),
}


def load_call_inputs() -> tuple[Settings, OrderBrief]:
    """Settings from .env / the environment, and the brief with the ORDER_CALL_TIME override applied."""
    settings = load_settings()
    return settings, settings_brief(settings)


class DisconnectWatch:
    """Notes when the page leaves. Registered right after the transport is made, before the slow build (model
    probe, Whisper, Kokoro), so a page that leaves during the build is not missed: the call handlers that cancel
    the runner are only registered just before it runs (final review: the slot was held ~5 minutes)."""

    def __init__(self, transport: BaseTransport) -> None:
        self.gone = False

        @transport.event_handler("on_client_disconnected")
        async def on_client_disconnected(transport, client):
            self.gone = True


async def run_bot(transport: BaseTransport, runner_args: RunnerArguments, left: DisconnectWatch | None = None) -> bool:
    """One call. The slot is taken first (a second guard behind the busy /start answer) and freed however
    the call ends. False when another call holds the slot (this one is not run)."""
    return await run_in_slot(CALL_SLOT, lambda: run_call(transport, runner_args, left))


async def run_call(transport: BaseTransport, runner_args: RunnerArguments, left: DisconnectWatch | None = None):
    """The call itself (run_bot runs it holding the slot). If the page has already left (`left`), the call is
    not built or run, and returning frees the slot."""
    logger.info("Starting bot")
    settings = load_settings()
    try:
        # The page's /start body picks the restaurant and goal; no body (/client/) keeps today's brief file.
        brief, menu_names = brief_for_call(runner_args.body, settings, karachi_now())
    except ValueError as exc:
        logger.error(f"Call not started: {exc}")
        return
    if left is not None and left.gone:
        logger.info("The page left before the call was built; not starting it")
        return
    if settings.llm_provider == "groq":
        model = settings.groq_model  # no Gemini probe: Gemini is not used
    elif settings.llm_provider == "ollama":
        model = settings.ollama_model  # local server: no probe, no key
    else:
        model = await pick_model(settings, make_probe(settings))
    logger.info(f"Using {settings.llm_provider} model {model}")

    # Created first, without hooks: the tools need it, and the hooks need objects built below.
    controller = CallController(brief, reports_dir=settings.reports_dir)

    # 1. Ears: speech -> text. Local Whisper; ORDER_AGENT_STT=groq puts Groq's hosted Whisper first (fast_stt.py).
    stt = build_stt(settings, brief, menu_names)  # menu mode: the restaurant's dish names as Whisper hints

    # 2. Brain: text -> text (and tool calls), via a free tier (Gemini by default, Groq optional).
    llm = build_bot_llm(settings, controller.instructions, gemini_model=model)

    # 2b. Before speech: drop code-like text and repeats of the goodbye line (spec 003).
    llm_text = LLMTextProcessor(text_transforms=[("*", SpokenTextGuard(on_goodbye=controller.over_budget_goodbye_said, on_spoken=controller.agent_spoke, on_mismatch_goodbye=controller.mismatch_goodbye_said, on_order_goodbye=controller.order_goodbye_said, rewrite=controller.after_acknowledgement, on_no_prices_goodbye=controller.no_prices_goodbye_said, spoken_text=controller.job.spoken_text))])

    # 3. Mouth: text -> speech, locally (model files auto-download on first run).
    tts = ClauseKokoroTTSService(settings=KokoroTTSService.Settings(voice="af_heart"))  # speaks clause by clause (first audio sooner)

    # Handlers on the FunctionSchemas are registered automatically from the context's tools.
    context = LLMContext(tools=build_tools(controller))
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(vad_analyzer=SileroVADAnalyzer()),
    )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_aggregator,
            llm,
            llm_text,
            tts,
            transport.output(),
            assistant_aggregator,
        ]
    )

    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        idle_timeout_secs=runner_args.pipeline_idle_timeout_secs,
        processor_unusable_policy=ProcessorUnusablePolicy.END,
        observers=[RestaurantTextObserver(controller), latency_observer()],  # eval text turns reach the controller (spec 004 G1); per-turn latency
    )
    runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
    await runner.add_workers(worker)

    # Attached before the events are registered and before runner.run(), so before the transport
    # can connect: the opening timer, nudges and hangup are all live from the first event.
    # The page's result card: sent before the hang-up, or after any other ending while the page is connected.
    result = CallResultSender(lambda data: worker.rtvi.send_server_message(data), lambda: controller.report)
    result.watch(transport)
    controller.attach_hooks(PipecatHooks(context, worker, llm, before_hangup=result.send))

    @worker.event_handler("on_idle_timeout")
    async def on_idle_timeout(worker):
        await controller.drop()
        await result.send()

    attach_failover(llm, worker)  # with a backup LLM: after a switch, the backup answers the unanswered line
    if settings.acknowledge == "on":
        attach_acknowledgement(llm, tts, controller)  # "Okay." while a turn's tools run (second model request)
    register_events(transport, user_aggregator, assistant_aggregator, llm, controller, runner)

    if left is not None and left.gone:  # the page left while the call was being built
        logger.info("The page left while the call was being built; not starting it")
        return
    await runner.run()
    # Idle timeout or any other end without end_call: still write a report (no-op if one exists).
    await controller.drop()
    await result.send()


async def bot(runner_args: RunnerArguments):
    transport = await create_transport(runner_args, transport_params)
    left = DisconnectWatch(transport)  # before the slow build, so an early hang-up is seen
    if not await run_bot(transport, runner_args, left):
        # Lost the race for the slot: close the WebRTC connection so the losing page fails at once.
        connection = getattr(runner_args, "webrtc_connection", None)
        if connection is not None:
            await connection.disconnect()
