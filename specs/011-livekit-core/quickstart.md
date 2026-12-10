# Quickstart: validating feature 011 (LiveKit core with pluggable jobs)

Run everything from `order-agent/` on Windows (Git Bash or PowerShell) with `PYTHONIOENCODING=utf-8`.
Secrets stay in `.env`; this guide names variables only.

## Prerequisites

- `uv sync` (Stage 1 adds `livekit-agents[google,silero]`, `livekit-api` to `pyproject.toml`).
- Offline media server: `livekit-server.exe --dev` from the v1.14.0 Windows zip (key `devkey`, secret `secret`,
  `ws://localhost:7880`). Hosted: LiveKit Cloud Build plan (free) project.
- `.env` additions: `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `ORDER_AGENT_INTERNAL_TOKEN`
  (any long random string). `GOOGLE_API_KEY` as today.
- Model files: the first agent start downloads the turn-detector (v1-mini) weights; Whisper and Kokoro are the ones
  the Pipecat head already uses.

## Stage 1 gate A: core split, zero behaviour change (before any LiveKit code)

1. `uv run pytest -q` → same pass count as `main`, no test assertions changed; diffs in tests
   are import paths only (each file listed in the PR with the reason "module moved").
2. `uv run python replay_calls.py --base main` → `0 act differently` and `0 on one side only` for every saved call
   (without `--base main` it compares the working tree with HEAD, which is vacuous once the split is committed).
3. `uv run python run_suite.py --attempts 1` → 15 scenarios, same results by hand as the last baseline
   (simulator/quota faults labelled as today).

## Stage 1 gate B: LiveKit head with the restaurant job

1. Unit: `uv run pytest -q tests/test_livekit_*.py tests/test_architecture.py` (no network: fake LLM, fake
   LiveKit API, in-memory callbacks).
2. Offline end-to-end: start `livekit-server --dev`, then `uv run python bot.py` and
   `uv run python -m order_agent.heads.livekit dev`. Open `http://localhost:7860/livekit`, pick Bundu Khan, press
   Call, play the restaurant. Expect: transcript bubbles for both sides, the agent asks for prices and fees, states
   its order once, confirms and hangs up; the result card shows the order and total; a report JSON in `reports/`.
3. Busy check: during that call open `/` (Pipecat page) and `/livekit` in a second tab and press Call on each →
   both show "Someone is on a call right now, try again in a minute".
4. Agent down: stop the agent process, press Call → within about 20 s "The agent did not join the call..." and the
   slot is free again (a new Call works once the agent is back).
5. SC-001 text mode: `uv run python run_suite.py --stack livekit --only happy_path --attempts 1` first (open item O2),
   then all 15 with `--attempts 1`. Expect `evals/results/<run>/summary.md` with the same columns as Pipecat runs.
6. Live (SC-002): Saif's four scripted calls on `/livekit` against LiveKit Cloud (`.env` switched to Cloud values,
   restart both processes = SC-005 for media).

## Stage 2 gate: help-line job

1. `git diff main --stat -- order_agent/controller order_agent/heads order_agent/heads/livekit/page` shows no
   changes from Stage 2 (SC-004); only `order_agent/jobs/help_line/`, `model/menu_lookup.py`, the registry entry
   and tests.
2. On `/livekit`, choose "Restaurant help line", Bundu Khan, press Call, and ask: "What BBQ do you have?",
   "How much is the malai boti?", "Do you have sushi?", then "Thanks, bye". Expect correct items, the file's price,
   "not on the menu" with no price, call ends; the report lists three lookups.

## Stage 3 gate: provider switching and comparison

1. `ORDER_AGENT_STT=groq` (needs `GROQ_API_KEY`; Groq is a testing-only provider here, never the deployed default) → restart agent → a call still works; set back to `local`.
   Then `ORDER_AGENT_TTS=<R18 provider>` → restart → the opening line is spoken by that provider; set back to `local`.
2. Reuse the logs of Saif's four scripted calls on both pages from Stage 1 (T066); repeat the calls only if the audio path changed since. Then `uv run python compare_stacks.py --pipecat <logs> --livekit <logs>`
   → markdown with median and worst wait per stage and each call's outcome; SC-003 passes if the LiveKit median
   caller-stop → agent-speech wait is at most 10% above Pipecat's.

## Deploy (SC-006, scripts stay in `oracle-tools/`, off GitHub)

Second systemd service `order-agent-livekit` (`python -m order_agent.heads.livekit start`), Cloud variables in the
server's `.env`; Caddy and login unchanged. Awais opens `https://<server>/livekit`, logs in, finishes a call alone.
