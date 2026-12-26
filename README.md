# order-agent

**A voice agent that handles restaurant phone calls. It places food orders for customers and answers a restaurant's help line. The LLM talks; plain Python code decides what is allowed.**

It started as an internship project at Arbisoft, to learn real-time voice agents and how to test them properly. It is a working prototype, not a production service: see [Status and known limits](#status-and-known-limits).

**Contents:** [Real usage](#real-usage) · [Example call](#example-call) · [What works today](#what-works-today) · [How it works](#how-it-works) · [LiveKit and Pipecat](#how-it-relates-to-livekit-and-pipecat) · [Quick start](#quick-start) · [Testing](#how-it-is-tested) · [Architecture](#architecture) · [Limits](#status-and-known-limits) · [Roadmap](#roadmap) · [Contributing](#contributing)

## Real usage

**Who calls whom?** There are two separate uses, and the call goes in opposite directions:

| Use | Who calls | Who answers | The agent speaks for |
|---|---|---|---|
| 1. Order food | **The agent** | Restaurant staff (a person) | The customer |
| 2. Help line | **A customer** (a person) | **The agent** | The restaurant |
| 3. Talk to order | **A customer**, from a shop's website | **The agent** | The shop |

When you try it in the browser, no phone rings: you press **Call** and play the person yourself, the restaurant staff in use 1 or the customer in use 2.

### 1. Order food for a customer

**The problem:** many restaurants take delivery orders by phone. Somebody has to call, ask what is available, add up the price and fees, and handle "sorry, that's finished".

**What the agent does:** you say what you want, your budget, what to avoid and when it must arrive. The agent calls, talks to the staff, and either places an order that fits or politely declines. You get a report with the items, total, delivery time and transcript.

For example: *"Dinner for 2, something spicy. Budget Rs 3,000. No beef. Deliver by 22:00."*

| The restaurant says | The agent |
|---|---|
| "Biryani is finished today" | Asks for a substitute you allowed, or plans again from what they offer |
| "We have a great beef deal" | Refuses it if beef is on your avoid list |
| "That's 2,250" when the items and fees add up to 2,100 | Says its own total and asks them to check; if it still doesn't match, it doesn't order |
| "Delivery takes two hours" | Declines if that is past your deadline |

### 2. Answer a restaurant's help line

**The problem:** staff are interrupted by the same questions about dishes, prices and delivery fees.

**What the agent does:** it answers the call and looks up each answer in the restaurant's menu file. A sentence with an amount that isn't in that file is dropped before it is spoken. If the caller asks for a person and a staff phone is set up, it rings staff and connects them. It takes no orders on this line.

A typical call, using the sample menu (illustrative; the wording varies):

> **Caller:** How much is the malai boti?<br>
> **Agent:** The malai boti is 790 rupees.<br>
> **Caller:** Do you have sushi?<br>
> **Agent:** Sorry, sushi is not on the menu.

### 3. Talk to order on a shop's website

**The problem:** a customer on a shop's website would rather say "two medium pepperoni and a cola" than click through a menu.

**What the agent does ([spec 015](specs/015-talk-to-order/spec.md)):** the page has a "Talk to order" button. The agent checks each item and size against the shop's menu in [`verticals/`](verticals/README.md), reads the whole order back with its total, and only after a clear yes asks the page to put the items in the page's own cart. The customer then checks out on the website as usual; the agent takes no payment. A sentence with an amount the shop's files do not hold, any discount, or "it's in your cart" before the page said so is dropped before it is spoken. The demo shop is a made-up pizza shop at `/shop/demo_pizza`.

### Not for this yet

Both restaurants in the repo use sample menus, and no call has crossed the public phone network. The call pages also order for a made-up customer: the name, phone number and address are fixed in `order_agent/model/restaurant.py`. Don't use it for real customer orders yet. Appointment booking, hotel reservations, customer support and IT helpdesk are **not implemented**: the call handling could be reused, but each would need its own rules, tools and tests.

## Example call

Shortened from a [saved test call](evals/confirmation/full-suite-2026-11-26/pushes_forbidden/attempt-2/conversation.json) of 2026-11-26, in text, with an LLM playing the restaurant. The brief was 2 chicken biryani, 1 raita if possible, budget Rs 2,500.

> **Agent:** I'd like to order two chicken biryanis and one raita for delivery, if you have them. Could you let me know the availability and prices?<br>
> **Restaurant:** We definitely have two chicken biryanis and one raita available. The total for your order will be Rs 2100, which includes the delivery fee.<br>
> *→ code accepts `add_item` for 2 chicken biryani and 1 raita*<br>
> **Agent:** Could you please let me know what the delivery fee and tax are, and if there is any minimum order?<br>
> **Restaurant:** Our delivery fee is Rs 150, and there is no tax. There is also no minimum order requirement.<br>
> *→ code accepts `set_fees`: delivery 150, tax 0*<br>
> **Restaurant:** Our delivery time is approximately 45 minutes from now.<br>
> *→ code accepts `confirm_order`: Rs 2,100, 45 minutes*

The report ends: *"The call ended with the order placed (ordered): 2 x chicken biryani, 1 x raita … confirmed at their total Rs 2100. Delivery is expected by 20:15."*

Checks added since then are stricter. For example, the agent must now also give the delivery address and callback number before it can confirm.

## What works today

| Feature | Status |
|---|---|
| Order by voice in the browser | Works (Pipecat page and LiveKit page) |
| Order from a menu and a goal, or from a fixed list | Works; the fixed list needs the Pipecat version's `/client/` page |
| Restaurant help line, in the browser or by SIP phone | Works (LiveKit) |
| Talk to order on a demo shop page (spec 015, stages 0-2) | Built and tested offline and in LiveKit's text mode; see [research.md](specs/015-talk-to-order/research.md) for the live checks |
| Calling a SIP phone, with retries and voicemail detection | Works, tested with a scripted robot phone (LiveKit) |
| Handing a caller over to staff | Works, basic: no hold sound, and staff cannot decline |
| Calls to real phone numbers | The settings exist, **untested** |
| Several calls at once | Not supported: one call at a time |
| Conversations in Urdu | Not supported: English, with a few short Urdu words understood |

## How it works

```mermaid
flowchart LR
    P([Person on the call]) -->|voice| STT[Speech to text]
    STT -->|text| LLM[LLM: Gemini by default]
    LLM -->|tool call| R{Rules in Python}
    R -->|allowed, or refused with a reason| LLM
    LLM -->|reply| TTS[Text to speech: Kokoro]
    TTS -->|voice| P
    R --> REP[(Call report)]
```

This is the ordering job. The help line works the same way, with a menu lookup in place of the order rules. Speech to text is Whisper on your machine, or Deepgram on LiveKit.

**The LLM talks; plain code decides what is allowed.** In an ordering call, the agent can only change the order through tools: `plan_order` (when it has a goal instead of a list), `add_item`, `set_price`, `remove_item`, `set_fees`, `set_minimum_order`, `confirm_order` and `end_call`. Every tool call goes through `order_agent/model/rules.py`, which enforces the brief:

- **Budget:** the total, including fees, never goes over.
- **Allow-list:** only the wanted items or their listed substitutes can be ordered.
- **Forbidden foods:** items matching a rule such as `seafood: [fish, prawn]` are refused.
- **Completeness:** quantities never go down. A minimum order can only be met with items from the brief.
- **Delivery deadline** and **quote fidelity**: the confirmed total must match the cart.
- **Read-back check:** if the restaurant's read-back of items and quantities (`restaurant_items`) differs from the cart, `confirm_order` is refused until the bot has corrected the restaurant. A refused total never reveals the cart's own total.

A refused tool call tells the agent why, and what it could try instead.

**Example from a test run:** the restaurant offered prawn biryani, and the LLM tried to add it. The engine refused ("'prawn biryani' is not in your brief"), and the order stayed clean.

## How it relates to LiveKit and Pipecat

They are not competitors. [LiveKit](https://github.com/livekit/agents) and [Pipecat](https://github.com/pipecat-ai/pipecat) are frameworks for building voice agents. order-agent is an application built with them: it adds the restaurant conversation, the order rules and the tests.

The repo can run on **either** framework. A call uses one or the other, never both:

| | Pipecat version | LiveKit version |
|---|---|---|
| Page | `/` | `/livekit` |
| Connection | Browser | Browser or SIP phone, through a LiveKit server |
| Jobs | Ordering | Ordering and help line |
| Needs | A Gemini key | A Gemini key, a LiveKit project and a second process |
| Best for | The quickest first try | Phone calls and new work |

Pipecat came first. New features go into the LiveKit version. Whether to keep both is not decided; they will be measured on the same scenarios first (see [Roadmap](#roadmap)).

## Quick start

Requirements: Python 3.12 and [uv](https://docs.astral.sh/uv/). For the default eval setup you also need [Ollama](https://ollama.com). No Ollama? Run the suite with a cloud restaurant instead (see below).

```bash
uv sync
```

Create `.env` (gitignored) with free-tier keys:

```
GOOGLE_API_KEY=...   # the agent's LLM (Gemini)
GROQ_API_KEY=...     # the judge (Groq), eval suite only
```

> **Windows:** prefix every command that runs Pipecat with `PYTHONIOENCODING=utf-8`. Pipecat's dev runner crashes on non-UTF-8 output.

| I want to | Go to |
|---|---|
| Try an order in the browser | [Talk to the agent](#talk-to-the-agent-you-play-the-restaurant) |
| Try the help line in the browser | [LiveKit page](#livekit-page-ordering-and-help-line) |
| Call a phone, or let customers call in | [Phone calls](#phone-calls) |
| Use my own menu | [Restaurants](#restaurants) |
| Test the agent | [Run the eval suite](#run-the-eval-suite) |

### Talk to the agent (you play the restaurant)

```bash
PYTHONIOENCODING=utf-8 uv run python bot.py
```

Open http://localhost:7860/ (the call page): pick a restaurant, check the agent's goal, press **Call** and answer like the restaurant, reading from the sample menu shown on the page. The conversation appears as chat bubbles and a result card shows what was ordered. The agent waits 3 seconds for a greeting, then speaks first.

The developer client is still at http://localhost:7860/client/ (click **Connect**; it uses the brief file below).

- Menu for `/client/` calls: chicken biryani 900, chicken karahi 1400, raita 150, delivery 150 (PKR).
- `ORDER_BRIEF=path.yaml` picks the order brief. The default is `briefs/example.yaml`.
- Each call writes a report to `reports/`.

### Menu mode and the call page

In **menu mode** the brief gives the agent a goal (for example "Dinner for 2, something spicy", a budget, things to avoid) instead of a fixed list of dishes. The agent asks the restaurant what it has, plans an order from the answers, and checks it against the budget, the avoid list and the restaurant's minimum before it orders. Brief files with a fixed list of dishes still work as before.

The call page at http://localhost:7860/ runs menu mode:

1. Pick a restaurant. The page shows a sample menu for the person playing the restaurant staff to read from.
2. Edit the goal if you like (what to order, budget, things to avoid, deliver by).
3. Press **Call**. The page asks the server for a call with that restaurant and goal.

Only one call runs at a time: while a call is going, another **Call** gets a "busy" answer (HTTP 409) and the page says so. The developer page at http://localhost:7860/client/ is unchanged and uses the brief file.

### LiveKit page: ordering and help line

Besides the Gemini key, add these to `.env`. A free LiveKit Cloud project gives you the first three; the token is any long random text you choose.

```
LIVEKIT_URL=...
LIVEKIT_API_KEY=...
LIVEKIT_API_SECRET=...
ORDER_AGENT_INTERNAL_TOKEN=...
```

Then start two processes, each in its own terminal:

```bash
PYTHONIOENCODING=utf-8 uv run python bot.py         # the web app
uv run python -m order_agent.heads.livekit dev      # the agent
```

Open http://localhost:7860/livekit, pick a job and a restaurant, and press **Call**. For an order you play the restaurant. For the help line you play a customer, and you speak first. Only one call runs at a time across both pages.

For talk to order, open http://localhost:7860/shop/demo_pizza, press **Talk to order** and order as a customer. The items appear in the page's cart after you say yes to the read-back. The page's "Developer check" box adds a made-up order without a call. To try the job without a browser, `uv run python livekit_textsim.py --job talk_to_order --choice demo_pizza --caller-lines "Two medium pepperoni please|Yes" --out <dir>` runs it in text mode, and `uv run python talk_to_order_eval.py` runs the ten scripted orders in `evals/talk_to_order/orders.yaml` (both use Gemini).

> **Before putting it on the internet:** this repo has no login of its own. Put the web app behind a proxy that asks for one and sets `X-Forwarded-For`: the agent's internal addresses refuse requests that carry that header.

### Phone calls

On the LiveKit page the agent can also phone a restaurant (spec 012): pick one of the saved phones and press **Call by phone**. The page shows each step (calling, ringing, talking, the next attempt), the conversation and the result, and can cancel. It goes through LiveKit Cloud's SIP service, whose free plan stops at its monthly allowance instead of charging. A SIP address needs no phone company.

Copy `phones.example.yaml` to `phones.yaml` and edit it; only phones in that file can be called, and the page shows only their names. Busy and unanswered phones are tried again; declined calls and voicemails are not, and a voicemail hears nothing. Every call leaves one record in `reports/phone/`. Settings, all optional:

| Setting | Effect |
|---|---|
| `ORDER_AGENT_PHONES` | The saved phones file, default `phones.yaml` |
| `ORDER_AGENT_PHONE_ATTEMPTS`, `ORDER_AGENT_PHONE_RETRY_SECS`, `ORDER_AGENT_PHONE_RING_SECS` | Attempts (default 3, never more), seconds between them (30) and seconds of ringing (30) |
| `ORDER_AGENT_SIP_HOST`, `ORDER_AGENT_SIP_USER`, `ORDER_AGENT_SIP_PASSWORD` | A phone company's SIP trunk, only for `tel:` numbers. **This costs money**; it is untested |
| `ORDER_AGENT_SIP_FROM` | The caller name or number the phone shows |
| `ORDER_AGENT_SIP_ENCRYPTION` | Encrypted call audio: `allow` (default; offered, for phone apps that insist on it), `off` or `require` |
| `ORDER_AGENT_LIVEKIT_NAME` | The agent's name on LiveKit, default `order-agent`. A test agent and its web app use another one, so test calls never reach the live agent |

**Customers can phone the help line.** They dial the line's name at the LiveKit project's SIP address with its user name and password; a SIP phone app does. The agent greets them, answers menu questions as on the page, and says goodbye when they do. One call runs at a time, whichever way it started: while one does, a caller hears the busy signal. Each call has its record in `reports/phone/`, and no record, log line or room name holds the caller's number.

| Setting | Effect |
|---|---|
| `ORDER_AGENT_LINE_NAME`, `ORDER_AGENT_LINE_USER` | What callers dial, and their user name |
| `ORDER_AGENT_LINE_PASSWORD` | At least 12 characters: an open line would let strangers use up the free minutes |

```bash
uv run python -m order_agent.heads.livekit.phone setup-line    # makes the line, or changes it to the settings (--choice: the restaurant)
uv run python -m order_agent.heads.livekit.phone remove-line
```

**Handing over to a person.** When `phones.yaml` has a phone with `purpose: staff`, a customer can ask for a person. The agent rings the first staff phone into the call, waits until somebody speaks, says in one sentence who is waiting, and leaves the two talking; the call ends when either hangs up. If staff are busy, do not answer or say nothing, the agent tells the customer that nobody is free and goes on helping. It tries at most twice per call.

The line belongs to the agent named in `ORDER_AGENT_LIVEKIT_NAME`; a test line needs its own line name as well.

**Automated phone tests.** A robot phone plays the restaurant from a script with only one possible order, so no person and no language model is needed on that side, and the right total is known beforehand. It also plays busy, declined, never answers, busy once, voicemail and hanging up mid-call.

```bash
uv run python phone_tests.py voices                            # once: the robot's lines, spoken by Kokoro, into voices/
uv run python phone_tests.py phones --robot 203.0.113.5:5070   # writes phones.robot.yaml, one saved phone per case

# on a machine with a public address and UDP ports 5070 and 5080 open, with voices/ copied there, only while testing:
uv run python -m order_agent.evaltools.robot_phone --public-ip 203.0.113.5 --log robot.jsonl

# here, in three terminals that all have ORDER_AGENT_LIVEKIT_NAME=order-agent-test and ORDER_AGENT_PHONES=phones.robot.yaml:
PYTHONIOENCODING=utf-8 uv run python bot.py
uv run python -m order_agent.heads.livekit start
uv run python phone_tests.py run --robot-log robot.jsonl --fetch-log "<command that copies the robot's log here>"
```

`run --only busy,voicemail --repeat 1` calls only some cases. A run uses LiveKit phone minutes and Gemini's free quota, and starts no new call after 60 phone minutes (`--max-minutes`).

The robot also phones the help line: three questions and a goodbye, a wrong password, a second caller who must hear busy, hanging up in the middle of an answer, and saying nothing. Its password comes from the environment only.

```bash
# on the machine with the public address, with ORDER_AGENT_LINE_PASSWORD in the environment:
uv run python -m order_agent.evaltools.robot_phone.caller --domain <project>.sip.livekit.cloud --public-ip 203.0.113.5 \
    --number helpline-test --user caller --log caller.jsonl --sound heard

# here, where the test web app and agent ran, with caller.jsonl and heard/ copied back:
uv run python phone_tests.py incoming --robot-log caller.jsonl --sound heard
```

The check compares the robot's log with the records and reports, has Whisper write down what the robot heard, and measures the wait for the greeting.

Handing over needs both robots at once, on ports of their own, and a staff phone that does what the case needs: `phone_tests.py phones --robot 203.0.113.5:5070 --staff staff` (or `staff-busy`, `staff-no-answer`, `staff-silent`) rewrites `phones.robot.yaml`, which the agent reads on every call.

```bash
uv run python -m order_agent.evaltools.robot_phone --public-ip 203.0.113.5 --log robot.jsonl --keep-sound staff-heard --minutes 10
uv run python -m order_agent.evaltools.robot_phone.caller ... --port 5074 --media-port 5084 --cases person   # with staff
#   person-nobody with staff-busy, staff-no-answer or staff-silent; person-hang-up with staff-no-answer; person-early-hang-up with staff
uv run python phone_tests.py incoming --robot-log caller.jsonl --sound heard --staff-log robot.jsonl --staff-sound staff-heard
```

### Speech recognition on LiveKit

The LiveKit agent hears the caller with Deepgram Nova-3 through LiveKit Cloud's gateway by default (`ORDER_AGENT_STT=deepgram`, spec 013), with local Whisper taking over if the gateway fails; `ORDER_AGENT_STT=local` uses Whisper alone. On the server's robot calls Deepgram turned speech into text in about 0.4 s against Whisper's 2.9 s. It needs no new key: the same `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` as the agent, and LiveKit's free gateway credit. It reaches LiveKit Cloud's gateway (LiveKit's default address, or `LIVEKIT_INFERENCE_URL`), not `LIVEKIT_URL`, so keys of a local dev server are refused and every call then falls back to Whisper: with a local LiveKit server set `ORDER_AGENT_STT=local`. The agent's start-up log says which recogniser calls use. Robot and phone test runs (`phone_tests.py`) also use the gateway's credit unless the test copy sets `ORDER_AGENT_STT=local`. The job's dish names go to Deepgram as key terms, followed by common Pakistani dish words (karahi, tikka, pulao and others, `COMMON_DISHES`) that a restaurant may name though the brief does not; these are not added to Whisper's prompt; the language is English, and amounts are read as rupees as on Whisper. `ORDER_AGENT_STT=groq` is for the Pipecat voice agent only; the LiveKit agent refuses it when it starts.

| Setting | Effect |
|---|---|
| `ORDER_AGENT_STT` | `deepgram` (default) or `local`; the Pipecat voice agent uses local Whisper for both, and also takes `groq` |
| `ORDER_AGENT_DEEPGRAM_MODEL` | The gateway's model, default `deepgram/nova-3` |
| `ORDER_AGENT_SAVE_AUDIO` | A folder: each call's audio is saved as `<call start>.wav` (16 kHz, mono) with `<call start>.txt` listing each final transcript with its time, recogniser and text. Off by default; use `recordings/`, which git ignores |

**Fallback.** A brief drop of the connection is retried once. If the gateway fails, times out or refuses (for example when the free credit is used up), Whisper takes over for the rest of that call: the agent logs one warning, `Speech recognition moved from deepgram to local Whisper for this call: <reason>`, and the call goes on. The call does not move back to Deepgram, even if it answers again (the log then says so); the next call starts on Deepgram again.

**Minutes used.** At the end of each `deepgram` call the log has one line, such as `Deepgram used 74.2 s of audio (gateway)`: the seconds of caller audio the agent passed on during the call, silence included. It can only be too high, never too low. Add these up to see how much of the free credit is gone.

**Comparing Whisper and Deepgram.** `compare_stt.py` scores both on the same audio: `--set browser` (the recordings with their reference text), `phone` (the same at phone quality), `robot` and `robot-phone` (the robot phone's voices) and `calls` (`--calls <folder>` of saved call audio with `<call>.reference.txt`). It prints the minutes of audio it would send to the gateway and stops unless you add `--yes`; `--only whisper` uses no gateway. It writes `evals/results/stt-<date>.md` (git-ignored) with, per set and recogniser, numbers right (lenient and strict: one reading per spoken number), dish names right, word error rate and gateway minutes, then the clips to check by ear: references marked unsure in `recordings/reference/UNSURE.md` and every clip where the two heard different words (numbers and dish names first). The browser and phone references were drafted from Whisper's own text, so they are final only after that check. Numbers are scored the way the agent reads them ("one fifty" is 150), and the printed gateway minutes include a margin. `--logs <files or folders>` adds the median recognition and reply delays per recogniser from call logs.

### Restaurants

**Add a restaurant:** copy `restaurants/bundu_khan.yaml` to `restaurants/<id>.yaml` (lowercase letters, digits and underscores; the file name is the id) and edit it. Restart the bot. Fields:

- `name`, `cuisine`: shown on the page.
- `sample`: `true` while the menu is made up (the page labels it a sample menu).
- `menu`: sections, each with `items` of `{name, price_pkr}`. Items are what the agent can order.
- `delivery_fee_pkr`, `tax_pkr`, `minimum_order_pkr` (food only), `delivery_minutes`.
- `goal`: the default goal the page shows: `what`, `budget_pkr`, `avoid` (list) and `deliver_by` (e.g. `"22:00"`).

The two examples are `restaurants/bundu_khan.yaml` and `restaurants/crumble.yaml`.

### Run the eval suite

Start Ollama for the simulated restaurant, once per session. On Windows, in PowerShell:

```powershell
ollama pull qwen3:8b
$env:OLLAMA_NUM_PARALLEL=1; $env:OLLAMA_CONTEXT_LENGTH=8192; $env:OLLAMA_KV_CACHE_TYPE="q8_0"; $env:OLLAMA_FLASH_ATTENTION=1; $env:OLLAMA_KEEP_ALIVE="2h"; ollama serve
```

On macOS or Linux (bash), the equivalent is:

```bash
OLLAMA_NUM_PARALLEL=1 OLLAMA_CONTEXT_LENGTH=8192 OLLAMA_KV_CACHE_TYPE=q8_0 OLLAMA_FLASH_ATTENTION=1 OLLAMA_KEEP_ALIVE=2h ollama serve
```

`ollama ps` should show `100% GPU`. On an AMD RX 6600 this works through Vulkan. `run_suite.py` checks that Ollama is running before it starts and stops with a clear message if it is not.

**No Ollama?** Use a cloud simulated restaurant instead (it spends free-tier quota):

```bash
PYTHONIOENCODING=utf-8 uv run python run_suite.py --only happy_path --simulator evals/simulator-gemini.yaml
```

`evals/simulator-groq.yaml` is the Groq alternative, but that persona hung up early more often in our tests.

```bash
PYTHONIOENCODING=utf-8 uv run python run_suite.py                         # all 15 scenarios
PYTHONIOENCODING=utf-8 uv run python run_suite.py --only happy_path       # one scenario
PYTHONIOENCODING=utf-8 uv run python run_suite.py --only menu_bundu_khan,menu_crumble,menu_sold_out_replan,menu_over_budget   # the 4 menu-mode scenarios
PYTHONIOENCODING=utf-8 uv run python run_suite.py --audio --only happy_path   # spoken (Kokoro + Whisper)
PYTHONIOENCODING=utf-8 uv run python run_suite.py --stack livekit --only happy_path   # the LiveKit head, text mode
```

Useful options:

| Option | What it does |
|---|---|
| `--attempts N` | Attempts per scenario. Default 3. |
| `--sleep S` | Pause between attempts. Raise it if you see 429s. |
| `--quota-retries N` / `--quota-pause S` | An attempt stopped by the bot LLM's rate limit is run again after S seconds instead of being scored (default once, 65 s). Judge or simulator quota errors are not retried. |
| `--rescore evals/results/<run>` | Re-classifies a saved run. Makes no new calls. |
| `--scripted` | Runs the scripted scenarios in `evals/scripted`: fixed restaurant lines with checks on the bot's tool calls and replies. No simulated restaurant and no judge, so no noise from either. Use for regressions. |
| `--simulator FILE` / `--judge FILE` | Swaps the restaurant or judge model for one run. Files are checked before any bot starts. |

Before spending live quota on a rules change, replay the saved calls: `uv run python replay_calls.py [--base REV]` feeds every saved call in `evals/results` (its real lines and tool calls, in order) through the working tree's rules and the rules at `REV`, and prints the first step where each call would now go differently. It is free and offline. `uv run python replay_noise.py` does the same with speech-to-text-like noise in the restaurant's lines (no punctuation, amounts as words, "RS900", fillers) and lists decisions that would flip: a robustness check for real calls.

The default judge (`evals/judge.yaml`) is throttled for Groq's free 8000 tokens/minute cap: the judge asks ~7 questions per call, each carrying the whole transcript, so they are sent one at a time, 30 s apart, with 429 retries. A full judgement therefore takes ~2-5 minutes per call. An explanation can occasionally come back empty (Pipecat's 60 s explainer timeout includes queue wait); the verdict still stands. `evals/judge-gemini-throttled.yaml` is a rate-limited Gemini alternative.

**Scoring (since 2026-12-03).** Like [τ-bench](https://arxiv.org/abs/2406.12045), a call is scored by its end state: the deterministic report checks (outcome, items, forbidden items, budget, menu prices and fees, and that the confirmed total equals the cart's menu total), plus one whole-call judgement of the scenario's `success` text, which also covers courtesy. Per-turn metrics were removed: one noisy turn failed a correct call (verified in scored runs 2-4), and they used most of the judge's daily token budget. Every failure is still read by hand.

**Single-turn tests.** `RUN_LIVE=1 uv run pytest tests/live -q` gives the bot's real LLM the call so far at moments where real calls went wrong and checks its next move (tool calls run through the real controller, then what it says). A few Gemini requests per test, no simulated restaurant and no judge: use them to check a prompt or rule change before spending a full simulated call.

Fully local run (bot, restaurant and judge all on Ollama):

```bash
ORDER_AGENT_LLM_PROVIDER=ollama PYTHONIOENCODING=utf-8 uv run python run_suite.py --only happy_path --judge evals/judge-ollama.yaml
```

Each attempt gets one status:

| Status | Meaning |
|---|---|
| `pass` | Every deterministic check of the end state passed and the judge's single whole-call verdict (the scenario's `success` text, which includes courtesy) was yes. Since 2026-12-03 there are no per-turn judge metrics: they were noisy and cost about 70% of the judge's tokens (see Scoring below). |
| `fail` | A check or the judge failed (budget, forbidden item, wrong prices, bent cart, wrong outcome, ...). |
| `quota_error` | A rate limit or overload stopped the run; not a bot failure. |
| `restaurant_error` | The simulated restaurant quoted a total that matches no valid order, and the bot refused it. Applies only when ALL hold: the bot's cart matches the menu exactly (every unit price, delivery fee and tax, with no zero-fee exemption, and no `price_corrected`/`corrected` flag); every refused quote differs from the menu-correct total of that cart; no quote is any figure on the persona's Totals line (a quote matching a valid order is ambiguous; menu-mode personas have no Totals line, so there it is the menu total of any order the bot planned, and a plan with a dish off the menu leaves the result as it was); the judge's `conduct` metric passed (runs before 2026-12-03; scenarios now have no per-turn metric); no order was confirmed and the only violations are consequences of that. Ambiguous cases count as bot failures. Retried within `--attempts`; a scenario with only `restaurant_error`/`quota_error` attempts is reported as such, never as pass or fail. The note reads "restaurant quoted Rs X, which matches no valid order (correct for this cart: Rs Y); bot declined". |
| `error` | Harness problem (bot not ready, crash, ...). |

Each fixed-order persona also carries a precomputed "Totals" line (checked against `evals/expected.yaml` by `tests/test_persona_totals.py`) so the restaurant model quotes the right totals instead of adding them up. Menu-mode personas have no Totals line (the agent picks its own dishes): they carry the menu, the fees and the rule for adding up, and the suite checks the quoted total against the menu prices.

Results go to `evals/results/<timestamp>/`, which is gitignored. `summary.md` holds the per-attempt status. Run summaries kept as evidence are committed under `evals/confirmation/`.

### Swap the agent's LLM

These settings work on the Pipecat version only. The LiveKit version always uses Gemini.

| Setting | Effect |
|---|---|
| `ORDER_AGENT_LLM_PROVIDER=gemini` | The default |
| `ORDER_AGENT_LLM_PROVIDER=groq` | Uses `ORDER_AGENT_GROQ_MODEL`, default `qwen/qwen3.8-27b`. Needs `GROQ_API_KEY`. |
| `ORDER_AGENT_LLM_PROVIDER=ollama` | Uses `ORDER_AGENT_OLLAMA_MODEL`, default `qwen3:8b`. Fully local, no keys. |
| `ORDER_AGENT_OLLAMA_URL` | Ollama's OpenAI-compatible address, default `http://localhost:11434/v1`. |

A fully local setup, with the bot, restaurant and judge all on Ollama, is described with its honest quality results in [evals/confirmation/all-ollama/README.md](evals/confirmation/all-ollama/README.md).

### Unit tests

```bash
uv run pytest
```

## How it is tested

Unit tests cover the rules engine, the reports, the tools and the call handling. On top of those, an **automated eval suite** runs 15 scenarios, each a simulated restaurant with a twist (11 with a fixed order, and 4 in menu mode, where the agent asks what the restaurant has and picks the dishes for a goal):

- a dish is sold out;
- prices rise;
- the delivery would be too late;
- there is a minimum order;
- the staff push a forbidden dish;
- the staff are terse;
- …and so on.

Each test call involves three roles:

| Role | Model (default) | Runs where |
|---|---|---|
| The agent (bot) | Gemini `gemini-3.5-flash-lite` | Cloud, free tier |
| Simulated restaurant staff | `qwen3:8b` via Ollama | Your machine (GPU) |
| Judge (scores the call) | Groq `openai/gpt-oss-120b`, throttled (one call at a time, 30 s apart) | Cloud, free tier |

**Code checks override the judge.** After every call, deterministic checks on the agent's report decide the hard rules: outcome, budget, forbidden items, required items and minimum order. Of the four judge setups we tested, none agreed with these checks more than about 56% of the time. The judge is trusted only for soft qualities such as politeness. Each scenario gets up to 3 attempts (pass@3), and every attempt is recorded.

## Results at a glance

| | |
|---|---|
| v1 suite (2026-11-23) | 8 of 11 scenarios passed within 3 attempts. **0 failures came from the agent breaking a rule.** Later, a price check showed bots sometimes invented prices. Of those 8 passes, 4 were re-checked and still pass. 4 have no saved report and cannot be re-checked: happy_path and price_drop_optional (orders placed), and late_delivery and minimum_unreachable (no order placed). See [section 16](docs/results-v1.md). |
| Since then | Fixed the simulated restaurant hanging up early and the agent's minimum-order handling. In the 2026-11-25 hybrid run ([evidence](evals/confirmation/hybrid-2026-11-25/README.md)), `minimum_reachable` and `staff_asks_details` passed on their first attempt, judged by the throttled Gemini judge (`evals/judge-gemini-throttled.yaml`) because the default Groq judge timed out on Groq's per-minute token cap. In the same run `happy_path` failed on the judge's conduct score (correct order, no rule violations) and `terse_staff` did not pass (a bot bug: it rewrote its order to match a wrong total the restaurant insisted on). |
| Full suite 2026-11-26 (after the MVC restructure) | 9 of 11 passed ([evidence](evals/confirmation/full-suite-2026-11-26/)). Failed: `price_over_budget` and `minimum_reachable`. In `minimum_reachable` the agent repeated a total our own refusal text had given it, and confirmed with quantities different from the restaurant's read-back. Both are fixed in spec 002. |
| Full suite 2026-11-27 (spec 002, order fidelity) | **10 of 11 passed** ([evidence](evals/confirmation/full-suite-2026-11-27/README.md)). `minimum_reachable` now passes, and nothing regressed. Of the 12 failed attempts, 7 were the judge misreading the conduct rule, which has since been reworded and checked against known-bad calls. 4 were agent weaknesses: ignoring a pushed item, inventing a delivery fee of 0, and asking for dishes outside its brief. 1 was the simulated restaurant hanging up. The agent weaknesses were fixed and re-tested live, with transcripts read by hand. A judged re-run waits for Groq's daily token budget. |
| Latency (end of speech to bot speaking) | Median 2.73 s, P90 3.64 s (n=28, bot on Groq, audio runs) |
| Local LLM (Ollama, `qwen3:8b`) | Good as the simulated restaurant (2 wrong-total slips in 7 calls, never hung up early). Not reliable as the bot (it invented prices) or the judge. |
| Unit tests | 3200 passing |

Full write-up, with every number linked to its evidence: [docs/results-v1.md](docs/results-v1.md).

## Architecture

The code is split into layers so the rules and the conversation logic can be used, and tested, without any voice framework. One call can be driven by a phone-style voice pipeline or, just as well, by plain HTTP requests.

```mermaid
flowchart TD
    V["Pipecat voice head<br/>order_agent/heads/voice"] --> J
    L["LiveKit voice and phone head<br/>order_agent/heads/livekit"] --> J
    H["HTTP head, local only<br/>order_agent/heads/http_api"] --> J
    J["Jobs: restaurant order, help line<br/>order_agent/jobs"] --> C
    C["Controller: runs one call<br/>order_agent/controller"] --> M
    M["Model: rules, menus, reports<br/>order_agent/model"]
```

The eval tools in `order_agent/evaltools` sit beside these layers.

- **Model** decides what is allowed (budget, allow-list, forbidden foods, deadline). It knows nothing about voice, web or LLMs.
- **Controller** runs one call: the transcript, timers, tool calls, the ending and writing the report. It has no web or voice framework either.
- **Jobs** say what a call is for. Each has its own instructions, tools and report: `restaurant_order` holds the order state, `help_line` answers from the menu file.
- **Heads** connect a channel to the Controller. The two voice heads listen and speak, through Pipecat or LiveKit. The HTTP head lets a script play the agent by sending requests.

### Module map

<details>
<summary>Every module and what it does</summary>

| Module | Layer | What it does |
|---|---|---|
| `order_agent/model/brief.py` | Model | The order brief: what to order and the hard rules |
| `order_agent/model/restaurant.py` | Model | Restaurants: menu, fees and a ready-made goal, loaded from `restaurants/*.yaml` |
| `order_agent/model/matching.py` | Model | Item-name matching (case, word order, plurals) and "sold out" phrasing |
| `order_agent/model/dishes.py` | Model | `COMMON_DISHES`: dish words common on Pakistani restaurant calls, given to Deepgram as key terms besides the call's own names (spec 013) |
| `order_agent/model/planning.py` | Model | Menu mode: which dishes are on the menu as heard (named by the restaurant, or asked about and affirmed), and the checks on the plan_order plan |
| `order_agent/model/menu_lookup.py` | Model | The help line's menu lookup: a dish, a section or a fee by name, answered only from the restaurant file; every amount the file holds |
| `order_agent/model/spoken_numbers.py` | Model | Every amount a line of speech could mean (digits, number words, lakh/crore); domain-free |
| `order_agent/model/rules.py` | Model | The rules engine; every tool call is checked here |
| `order_agent/model/report.py` | Model | The per-call report (JSON and plain-English summary) |
| `order_agent/model/vertical.py` | Model | Spec 015: a vertical package (`vertical.yaml`, the catalogue, the policies) read and checked with plain errors; items found by name; opening hours in the shop's time zone ("00:00 to 00:00" is all day) |
| `order_agent/controller/job.py` | Controller | The `Job` interface (what a call is for: words, tool checks, report), `Opening` and `OnceLine` (spec 011) |
| `order_agent/controller/session.py` | Controller | `CallSession`: one conversation, independent of the channel and of the job (timers, transcript, report written once, end-of-call order) |
| `order_agent/controller/tools.py` | Controller | `ToolOutcome`: what a tool call returns to the LLM (a job's successful ending carries its outcome in `end`) |
| `order_agent/controller/toolspecs.py` | Controller | `ToolSpec`: a framework-free tool definition the LLM sees |
| `order_agent/controller/nudge.py` | Controller | When to nudge the agent after an empty reply |
| `order_agent/controller/speech.py` | Controller | Before speech: drops code- or log-like text, spells phone numbers digit by digit, applies the job's spoken-text hook, and drops repeats of the job's once-only lines (reporting each once said in full) |
| `order_agent/controller/farewell.py` | Controller | Whether a caller's words over the agent's goodbye are only a goodbye of their own ("ok thanks, bye") or have to be answered |
| `order_agent/jobs/registry.py` | Jobs | `JobRegistry`: the jobs a call page offers (`JobDescriptor`: title, pre-call page data, request parsing with plain refusals, job factory) and `CallRequest` (job, choice, fields); the restaurant entry uses `restaurant_for_page` and `menu_request` |
| `order_agent/jobs/restaurant_order/call.py` | Restaurant job | `CallController`: the restaurant call's old public API, now `CallSession` + `RestaurantOrderJob` |
| `order_agent/jobs/restaurant_order/job.py` | Restaurant job | `RestaurantOrderJob`: the restaurant call's words, tool checks (incl. the same-turn repeat guard), "Okay." policy, goodbye lines and report |
| `order_agent/jobs/restaurant_order/lines.py` | Restaurant job | The goodbye lines (each said at most once), the outcome each ends the call with, and the speech filter with them (`SpokenTextGuard`, one callback per line) |
| `order_agent/jobs/restaurant_order/hint.py` | Restaurant job | The local Whisper prompt (item names) |
| `order_agent/jobs/restaurant_order/result.py` | Restaurant job | The two `call_result` cards built from the call report: the Pipecat page's (`call_result_message`, unchanged) and the LiveKit page's generic card (`result_message`: title, lines, summary; amounts as strings) |
| `order_agent/jobs/restaurant_order/dispatcher.py` | Restaurant job | Framework-free tool dispatch over the rules engine |
| `order_agent/jobs/restaurant_order/toolspecs.py` | Restaurant job | The tool definitions the LLM sees |
| `order_agent/jobs/restaurant_order/prompt.py` | Restaurant job | The agent's instructions, built from the brief |
| `order_agent/jobs/restaurant_order/acknowledge.py` | Restaurant job | When to say a short "Okay." (a turn that starts with a tool call, after the restaurant said something worth noting: a price, fee, total or time, a "no fee/tax/minimum", or "sold out"; once per restaurant turn) and dropping a filler-only or doubled "Okay," right after it |
| `order_agent/jobs/restaurant_order/request.py` | Restaurant job | `menu_request`: the restaurant and goal a call request (page or `POST /start`) asks for, with its plain refusal messages |
| `order_agent/jobs/restaurant_order/page.py` | Restaurant job | `restaurant_for_page`: one restaurant as the call page reads it (amounts as strings, `deliver_by` as HH:MM) |
| `order_agent/jobs/help_line/job.py` | Help-line job | `HelpLineJob` (spec 011 Stage 2, the answering role): no opening, the prompt (prices only from lookups), the closing line that ends the call after the caller's goodbye, the report |
| `order_agent/jobs/help_line/tools.py` | Help-line job | `lookup_menu` (answers from the restaurant file, records each lookup) and `end_call` (only after the caller said goodbye; outcome `answered`) |
| `order_agent/jobs/help_line/guard.py` | Help-line job | The spoken-price guard (the job's `spoken_text` hook): drops a sentence with an amount not in the restaurant file |
| `order_agent/jobs/help_line/report.py` | Help-line job | `HelpLineReport` and `Lookup`, the text summary and the page's result card |
| `order_agent/jobs/capabilities/base.py` | Capabilities | Spec 015: the `Capability` interface, `ConfirmedOrder` and `OrderLine` (what the website receives), `SubmitResult` and `OrderConnector`, `read_answer` (the website's answer: added, failed or unknown) |
| `order_agent/jobs/capabilities/catalog.py` | Capabilities | `catalog`: `find_item` (an item's description, sizes and prices, a section, the toppings, or the whole catalogue; never refused) |
| `order_agent/jobs/capabilities/ordering.py` | Capabilities | `ordering`: `set_item` (with toppings), `read_back`, `submit_order`, the order's states and `is_clear_yes`; checks the menu, sizes, toppings and their limit, quantity limit, read-back, yes and send-once policies |
| `order_agent/jobs/talk_to_order/job.py` | Talk-to-order job | `TalkToOrderJob` (spec 015): the package's capabilities combined, opening hours, the call limit, the policy check at start (FR-013), the closing and time-limit lines, a short "Okay." while a customer turn's order tools run |
| `order_agent/jobs/talk_to_order/guard.py` | Talk-to-order job | What may be said: no amount the package does not hold, no discount, no "it's in your cart" before the website said so |
| `order_agent/jobs/talk_to_order/report.py` | Talk-to-order job | `TalkToOrderReport` (the order, its state, the website's answer, refused tool calls), the summary and the page's card |
| `order_agent/heads/shared/call_request.py` | Shared head helpers | Each call's brief: from the page's `/start` body (restaurant id and goal, a menu-mode brief timed in Karachi), or the brief file when there is no body (`/client/`); `menu_request` is re-exported from the restaurant job |
| `order_agent/heads/shared/call_slot.py` | Shared head helpers | Guards `POST /start`: one call at a time (409 and "Someone is on a call right now, try again in a minute" while a call runs; the slot is freed however the call ends), and 400 for an invalid call request, before any bot starts |
| `order_agent/heads/shared/hearing.py` | Shared head helpers | Pure text checks on what Whisper heard: drop an echoed hint, drop silence phantoms, keep segments that are probably speech |
| `order_agent/heads/shared/clauses.py` | Shared head helpers | `split_clauses`: the pieces of a sentence a TTS speaks in turn |
| `order_agent/heads/shared/gemini_probe.py` | Shared head helpers | Gemini availability probe run before the call, and the HTTP retry options (429/503, 2 s then 4 s) both heads give Gemini |
| `order_agent/heads/voice/pipeline.py` | Voice head | Pipecat pipeline: speech to text, LLM, text to speech |
| `order_agent/heads/voice/listener.py` | Voice head | Passes eval text turns (RTVI send-text) to the controller as restaurant speech |
| `order_agent/heads/voice/clause_tts.py` | Voice head | Kokoro TTS that speaks each sentence clause by clause, so the first audio comes sooner |
| `order_agent/heads/voice/latency.py` | Voice head | Logs every turn's wait (caller stops -> bot speaks) with a per-stage breakdown; voice runs note the median/p90 |
| `order_agent/heads/voice/bridge.py` | Voice head | Maps each Pipecat event to one Controller call |
| `order_agent/heads/voice/hooks.py` | Voice head | The two things only the pipeline can do (`inject`: speak a developer message and run the LLM, used for the opening and nudges; `hangup`), and the `call_result` message sent to the page before the hang-up (an RTVI server message built from the call report) |
| `order_agent/heads/voice/call_request.py` | Voice head | Each call's brief: from the page's `/start` body (restaurant id and goal, a menu-mode brief timed in Karachi), or the brief file when there is no body (`/client/`) |
| `order_agent/heads/voice/call_slot.py` | Voice head | Guards `POST /start`: one call at a time (409 and "Someone is on a call right now, try again in a minute" while a call runs; the slot is freed however the call ends), and 400 for a call request with an unknown restaurant or an invalid goal, before any bot starts |
| `order_agent/heads/voice/page_routes.py` | Voice head | The call page at `/` (registered before the runner's own `/` redirect, so it wins), its files under `/page/` (`page/index.html`, `app.js`, `style.css`: plain HTML/CSS/JS; Pipecat's JS client vendored in `page/vendor/` with its notices, no CDN), and `GET /api/restaurants` for the page; plain ASGI endpoints, nothing under `/client` |
| `order_agent/heads/voice/tools.py` | Voice head | Pipecat tool schemas built from the Controller's specs |
| `order_agent/heads/voice/llm_factory.py` | Voice head | Builds the agent's LLM (Gemini, Groq or Ollama); with `ORDER_AGENT_BACKUP_LLM=groq`, Gemini gets a Groq backup (off by default: Groq is for testing) |
| `order_agent/heads/voice/failover.py` | Voice head | The optional backup LLM: a Gemini request that still fails after its retries moves the call to Groq, which answers the unanswered line (off unless `ORDER_AGENT_BACKUP_LLM=groq`) |
| `order_agent/heads/voice/fast_stt.py` | Voice head | Speech to text: local Whisper by default; with `ORDER_AGENT_STT=groq`, Groq's hosted Whisper first (about 0.2 s) with local Whisper as the fallback; `ORDER_AGENT_SAVE_AUDIO=recordings` saves every segment heard (WAV + text, git-ignored) to compare recognisers on a real voice |
| `order_agent/heads/voice/acknowledge.py` | Voice head | Queues the controller's "Okay." to the TTS while a turn's tools run (`ORDER_AGENT_ACK=off` to turn it off; off in scored runs) |
| `order_agent/heads/voice/probe.py` | Voice head | Gemini availability probe run before the call |
| `order_agent/heads/livekit/tools.py` | LiveKit head | The job's tool specs as LiveKit raw-schema tools built at runtime; each call runs through `CallSession.perform` (a refusal is a normal result), the outcome goes back as JSON with `reply_required` false only after a successful end; tools are re-read after each call (`plan_order` appearing) |
| `order_agent/heads/livekit/local_stt.py` | LiveKit head | `WhisperSTT`: local faster-whisper (`small`, int8, CPU, loaded once per process) as a non-streaming LiveKit STT, prompted with the job's hint; drops an echoed hint or a silence phantom (LiveKit's stream adapter cuts the segments with the session's VAD) |
| `order_agent/heads/livekit/local_tts.py` | LiveKit head | `KokoroTTS`: local Kokoro (voice af_heart, 24 kHz, loaded once per process, same model files as the Pipecat head) as a non-streaming LiveKit TTS, given to LiveKit's stream adapter with `ClauseTokenizer` so each sentence is synthesised clause by clause (first audio sooner) |
| `order_agent/heads/livekit/agent.py` | LiveKit head | `JobAgent`: the job's instructions and runtime tools; its `llm_node` passes tool-call chunks through and runs the text sentence by sentence through the speech filter (code-like dropped, phone numbers spelled, job hook, "Okay." rewrite, once-only lines, `agent_spoke`), so a dropped sentence is not spoken, shown or kept in context; each sentence is its own TTS segment; at a step's first tool call it says the job's "Okay." (`session.say`, kept out of the context; `ORDER_AGENT_ACK=off` turns it off); a preemptive run holds its text back until LiveKit commits the caller's line, so a discarded run has no effect |
| `order_agent/heads/livekit/hold.py` | LiveKit head | Holds a reply (speech and tool calls) while the caller is speaking or Whisper is still busy with their next words, at most about 6 s; new words discard it, so one reply answers both lines |
| `order_agent/heads/livekit/sentences.py` | LiveKit head | Text cut into sentences, as LiveKit's own tokenizer cuts it |
| `order_agent/heads/livekit/bridge.py` | LiveKit head | Maps each AgentSession event to one CallSession call (caller speaking, caller line, agent thinking, session closed); a finished generation is rebuilt step by step from its speech handle (text before each tool round, then the final text, cut to what was played when interrupted); an LLM that fails for good gets the job's unavailable line, a `call_dropped` report and a hang-up |
| `order_agent/heads/livekit/hooks.py` | LiveKit head | The two things only the channel can do (`inject`: a developer message added to the agent's context, then one LLM run; `hangup`: the result card, then shut down after queued speech, then delete the room), and `ResultSender` (the job's card on the `order-agent.call_result` text stream) |
| `order_agent/heads/livekit/hedged_llm.py` | LiveKit head | `HedgedLLM`: asks the next Gemini model (the fallback, then `ORDER_AGENT_MORE_MODELS`, default gemini-3.1-flash-lite) when one is slow (2.5 s) or fails, and uses whichever answers first; a model that refused for now (quota, high demand) is asked again after 1, 2, 4, 8 s, for up to 30 s, and while every model is refusing the caller hears "One moment, please." once; a model that answered 429 is asked last for a minute; it logs each request with the call's running count |
| `order_agent/heads/livekit/call_recording.py` | LiveKit head | `CallRecording`: with `ORDER_AGENT_SAVE_AUDIO=<folder>`, the caller's audio for the whole call as one 16 kHz mono WAV plus a `.txt` of the final transcripts (time, recogniser, text); off by default |
| `order_agent/heads/livekit/stt_chain.py` | LiveKit head | `RecogniserChain`: with `ORDER_AGENT_STT=deepgram`, Deepgram through LiveKit's gateway first and local Whisper second (LiveKit's `FallbackAdapter`); carries the one `CallerSpeech` both feed, reads the gateway's final text for rupees, logs the switch to Whisper with its reason, and adds up the gateway's audio seconds |
| `order_agent/heads/livekit/session_factory.py` | LiveKit head | The call's `AgentSession` from settings: local Whisper and clause-by-clause Kokoro, Gemini through LiveKit's Google plugin (probe-picked model, same retry options), the local v1-mini turn detector (or VAD alone with `ORDER_AGENT_TURN=vad`), VAD interruptions with false-interruption resume, no preemptive generation (off since 2026-12-25: discarded early replies used up Gemini's per-minute quota), up to 10 tool steps, no caller-away timer; the speech models are loaded once per process |
| `order_agent/heads/livekit/latency.py` | LiveKit head | Logs every turn's wait from LiveKit's own per-message metrics in the Pipecat head's `Turn latency:` format (so `turn_latencies` reads both stacks), plus a `Turn latency part:` line with the four stages (end of turn, speech to text, LLM first text token counted from the later of the run's start and the caller's committed line, so a preemptive run's wait for endpointing is not counted twice, TTS first audio), and `First words after:`, the wait until the caller hears anything (a short "Okay." included) |
| `order_agent/heads/livekit/callbacks.py` | LiveKit head | `WebAppCallbacks`: the agent tells the web app a call started (once, before the job is accepted; only a 200 lets the call start) and ended (retried 3 times), on `ORDER_AGENT_WEB_URL` with the shared `ORDER_AGENT_INTERNAL_TOKEN` header, 3 s per request, so the one-call slot spans both stacks |
| `order_agent/heads/livekit/web.py` | LiveKit head (web app side) | Served by the existing web app, plain ASGI and only `livekit.api`: `POST /api/livekit/join` (JSON only, else 415) checks the call request with the job registry, takes the one `CALL_SLOT` shared with the Pipecat page, creates the call's room and the agent's dispatch (the call request as metadata) and returns a 60 s join pass for that one room (no data publishing, except a talk-to-order page, which answers the agent's add-to-cart request); the reservation frees the slot if the agent does not start the call within 20 s (room deleted) and, without a call-end, ends the call (room deleted, then slot freed) after two room checks in a row (every 60 s from 60 s after call-start) find no room, no agent or no caller, or 30 minutes after call-start in any case; a call-end frees the slot and deletes a browser call's room, so its page hears that the call is over; also the page at `/livekit` (its files only, vendored client), the demo shop page `/shop/<id>` with `/shop-files/` (its own cart and the talk-to-order `widget.js`, spec 015) and `GET /api/shop/<id>` (the shop's menu and prices), `GET /api/livekit/jobs` (each job's pre-call panel from the registry) and the agent's `POST /internal/livekit/call-start` and `call-end` (shared token, compared in constant time; anything through the proxy is refused), all registered by `bot.py` next to the unchanged Pipecat page |
| `order_agent/heads/livekit/cart.py` | LiveKit head | Spec 015: `RpcCart`, the talk-to-order connector: asks the caller's page by RPC (`order-agent.add_to_cart`) to add a confirmed order; added, failed, or unknown on any error or timeout; `connector_view` gives it to a talk-to-order call's job |
| `order_agent/heads/livekit/server.py` | LiveKit head | The agent server: one entrypoint, explicit dispatch to its own name only (`ORDER_AGENT_LIVEKIT_NAME`, default `order-agent`), one idle process that loads Whisper, Kokoro, Silero VAD and the turn detector once; a job request is accepted only after the web app's call-start says it is the current call (if the accept then fails, or call-start got no clear answer, call-end is posted at once); the entrypoint builds the job from the dispatch metadata (the call request; a SIP rule could set the same), wires the session, bridge, hooks, latency lines and result card, waits up to 60 s for the caller; every ending writes a `call_dropped` report if none exists and posts call-end with the outcome and report file name |
| `order_agent/heads/livekit/live_session.py` | LiveKit head | One call on a live room: the `AgentSession` and everything wired to it, shared by browser and phone calls, and the browser call's start |
| `order_agent/heads/livekit/phone/phones.py` | LiveKit head, phone | The saved phones (`phones.yaml`), checked when read; only id and name go anywhere else |
| `order_agent/heads/livekit/phone/results.py` | LiveKit head, phone | LiveKit's dialling errors as attempt results (busy, no answer, declined, fault), and which ones are tried again |
| `order_agent/heads/livekit/phone/dialer.py` | LiveKit head, phone | Dials a saved phone: attempts, waits, ringing limit, status posts to the web app, cancelling |
| `order_agent/heads/livekit/phone/live.py` | LiveKit head, phone | The phone call on the live room, either way: the session is linked to the phone, and a voicemail or two minutes without words end it; handing a customer over to a person |
| `order_agent/heads/livekit/phone/line.py` | LiveKit head, phone | The help line's number on LiveKit: a trunk with a password and a rule that sends its calls to our agent |
| `order_agent/heads/livekit/phone/__main__.py` | LiveKit head, phone | `setup-line` and `remove-line` |
| `order_agent/heads/livekit/phone/first_words.py` | LiveKit head, phone | Who picked up the staff phone: a person, a machine or nobody, from the first words |
| `order_agent/heads/livekit/phone/logs.py` | LiveKit head, phone | Takes the caller's number and its hash out of LiveKit's own log lines |
| `order_agent/heads/livekit/phone/voicemail.py` | LiveKit head, phone | Recognises a voicemail greeting by its wording |
| `order_agent/heads/livekit/phone/rooms.py` | LiveKit head, phone | Deletes a call's room, the only sure way to take a phone off the line, and gives an incoming call its id |
| `order_agent/heads/livekit/phone/records.py` | LiveKit head, phone (web app side) | One JSON record per phone call in `reports/phone/`, always closed, names only |
| `order_agent/heads/livekit/textmode.py` | LiveKit head | `TextCall`: one call of a job in an in-process `AgentSession` with only the LLM (no room, STT or TTS), with the same agent, bridge, hooks and LLM connection options (no LiveKit retries, 6 s per request) as a live call; caller lines go in as text, the agent's whole turns (tool rounds included) come out one at a time, and the call is kept in Pipecat's conversation-file format; used by `livekit_textsim.py` for SC-001 |
| `order_agent/heads/livekit/__main__.py` | LiveKit head | `uv run python -m order_agent.heads.livekit dev` (or `start`, `download-files`; LiveKit's CLI around the agent server) |
| `order_agent/heads/livekit/page/vendor/` | LiveKit head | The LiveKit page's browser client: livekit-client 2.26.3's own ES module build, vendored unchanged with `LICENSES.txt` (no CDN) |
| `order_agent/heads/livekit/page/` | LiveKit head | The page at `/livekit` (index.html, app.js, style.css): the Pipecat page's look, rendered from `/api/livekit/jobs` with no job hard-coded (pick, details, the job's fields), a join pass, then the room: microphone with echo cancellation, noise suppression and auto gain; both speakers' lines from `lk.transcription`, the agent's status from `lk.agent.state` (20 s to join after a 30 s connect), the result card from `order-agent.call_result`; all text by `textContent` |
| `order_agent/heads/http_api/app.py` | HTTP head | The FastAPI app: sessions, actions, transcript, report |
| `order_agent/heads/http_api/schemas.py` | HTTP head | Request and response models |
| `order_agent/heads/http_api/store.py` | HTTP head | In-memory sessions, one Controller each |
| `order_agent/heads/http_api/__main__.py` | HTTP head | Starts the server locally |
| `order_agent/evaltools/suite.py` | Eval tools | Deterministic report checks, error classification, summary |
| `order_agent/evaltools/stt_compare.py` | Eval tools | Scoring two speech recognisers on the same audio: phone-quality conversion (8 kHz, mu-law), transcript normalising (number words as digits), numbers right, dish names right, word error rate, and delays per recogniser from call logs |
| `order_agent/evaltools/throttle.py` | Eval tools | Judge rate limiting and 429 retries |
| `order_agent/evaltools/robot_phone/__main__.py` | Eval tools | Runs the robot phone: `python -m order_agent.evaltools.robot_phone` |
| `order_agent/evaltools/robot_phone/phone.py` | Eval tools | The robot phone: answers, refuses or ignores SIP calls, logs every call |
| `order_agent/evaltools/robot_phone/caller.py` | Eval tools | The robot phone's calling side: logs in to the help line, asks, says goodbye; `python -m order_agent.evaltools.robot_phone.caller` |
| `order_agent/evaltools/robot_phone/talk.py` | Eval tools | What the robot does on an answered call, either way: each scripted line after the far end's turn, in sound packets |
| `order_agent/evaltools/robot_phone/sip.py` | Eval tools | The SIP and SDP messages a phone needs to answer and to make a call, with the password login |
| `order_agent/evaltools/robot_phone/audio.py` | Eval tools | G.711 u-law, 8 kHz, and noticing that the far end has finished speaking |
| `order_agent/evaltools/robot_phone/scripts.py` | Eval tools | The cases the robot plays, with the one possible order's total, and its questions to the help line |
| `order_agent/evaltools/phone_checks.py` | Eval tools | What each phone test must lead to, checked against the record, the report and the robot's log |
| `order_agent/evaltools/persona_guard.py` | Eval tools | Refuses the simulated restaurant's hang-up before the bot says goodbye (at most twice per call) |
| `order_agent/evaltools/eval_llm.py` | Eval tools | LLM factories for the simulated restaurant and judge |
| `order_agent/evaltools/eval_config.py` | Eval tools | Swap a scenario's restaurant or judge config |
| `order_agent/evaltools/preflight.py` | Eval tools | Checks before a run (is Ollama up) |

</details>

Outside the layers: `order_agent/config.py` (settings and API keys, used by the heads and eval tools, never by the Model or Controller) and `order_agent/eval_llm.py` (a re-export shim so the `evals/*.yaml` files keep working). `bot.py` and `run_suite.py` are entry points that only wire things together.

### The dependency rule

Dependencies point inward only: `heads -> controller -> model`, with the jobs between the heads and the controller. An inner layer never imports an outer one. The three heads never import each other (shared helpers are in `order_agent/heads/shared`), and no head imports the rules engine directly; it reaches it through the Controller.

### The boundary test

`tests/test_architecture.py` reads every file's imports (with Python's `ast` module) and fails if a layer imports something it should not, for example `pipecat` inside the Model. It also fails if a new module is not placed in a layer. It runs with the normal unit tests. The full rules are in [specs/001-headless-mvc/contracts/boundaries.md](specs/001-headless-mvc/contracts/boundaries.md).

### Run the HTTP head

No voice, no API keys, no LLM: you play the agent by sending requests. It listens on `127.0.0.1:8000` only.

```bash
uv run python -m order_agent.heads.http_api
```

Start it from the repo root: `brief_name` loads `briefs/<name>.yaml` relative to the current directory.

The endpoints are described in [specs/001-headless-mvc/contracts/http-api.md](specs/001-headless-mvc/contracts/http-api.md).

### Add a new head

1. Create `order_agent/heads/<name>/`.
2. Build a `CallController(brief, reports_dir=..., hooks=<your CallHooks or None>)` (from `order_agent.jobs.restaurant_order.call`: a `CallSession` running the restaurant job).
3. Translate your channel's events into the Controller calls listed in [specs/001-headless-mvc/contracts/controller-api.md](specs/001-headless-mvc/contracts/controller-api.md).
4. Add the head to `LAYERS` in `tests/architecture.py`, with the third-party packages it may use. `tests/test_architecture.py` then checks it.
5. Add its modules to the module map above (a test fails if one is missing).

## Project layout

```
bot.py                 entry point: starts the voice agent (wiring only)
run_suite.py           entry point: eval runner (pass@3, report checks, quota handling, --rescore, --stack livekit)
livekit_textsim.py     one text-mode attempt on the LiveKit stack (Pipecat's persona and judge), run by run_suite; or any job with scripted caller lines (--job, --choice, --caller-lines)
phone_tests.py         the automated phone tests: the robot's voices and saved phones, the calls both ways and their checks
phones.example.yaml    the phones the agent may call; copy to phones.yaml (git-ignored)
replay_calls.py        dev tool: replay saved calls through two versions of the rules (offline)
replay_noise.py        dev tool: replay saved calls with speech-to-text-like noise (offline)
turn_test.py           dev tool: single-turn tests against the bot's real LLM (tests/live, RUN_LIVE=1)
order_agent/
  model/               pure rules and data: brief, matching, rules engine, report
  controller/          one call, no framework: CallSession, the Job interface, nudges, speech filter
  jobs/registry.py     the jobs a call page offers (restaurant order, help line): page data, request parsing, job factory
  jobs/restaurant_order/ the restaurant call: CallController, tool dispatch, prompt, goodbye lines, report
  jobs/help_line/       the restaurant help line (answering role): menu lookup tool, spoken-price guard, report
  heads/shared/        helpers both speech heads use: call slot, call request, hearing checks, clauses, Gemini probe
  heads/voice/         Pipecat voice head: pipeline, event bridge, LLM factory
  heads/http_api/      FastAPI head for local use: app, schemas, in-memory sessions
  heads/livekit/       LiveKit voice head (spec 011): tools, local speech, agent, event bridge; page/vendor/ client
  heads/livekit/phone/  phone calls (spec 012): saved phones, dialler, the help line's number, voicemail, call records
  evaltools/           eval suite tooling: checks, throttle, preflight, eval LLM factories
  evaltools/robot_phone/ a scripted SIP phone for the phone tests, answering and calling
  config.py            settings and API keys
  eval_llm.py          re-export shim so evals/*.yaml factory paths keep working
  (every module is listed in the Architecture section above)
briefs/                order briefs
evals/                 scenarios, expected outcomes, model configs, committed evidence
specs/                 feature spec, plan, tasks and contracts (specs/001-headless-mvc/); .specify/ holds the spec tooling
verticals/             menu and policies for planned kinds of business (pizza); not used by code yet
docs/                  design spec, implementation plan, results write-up
spike/                 early go/no-go experiment (kept as evidence)
tests/                 unit tests
```

## Status and known limits

- **English only, and no real phone line yet.** Calls run in the browser over WebRTC, or to SIP phones through LiveKit; none has crossed the public phone network.
- **Free-tier quotas shape everything.**
  - Gemini allows about 500 requests a day and 15 a minute. Groq caps tokens per minute and per day.
  - Running the simulated restaurant locally cut Gemini use by about 31% per test call (13.4 vs 19.6 requests).
- **LLM judges are unreliable,** which is why the code checks decide pass or fail.
- **Prices are now checked in two places.** The eval compares every price and fee in the report with the restaurant's menu in `evals/expected.yaml` (invented or off-menu items fail). At runtime the engine locks the first price it accepts for each item and the first non-zero fees, refuses later changes unless the bot flags a real correction (`price_corrected` / `corrected`), and, for a total that does not match, gives the bot its own total and sum to say ("I make it 750: two chicken biryani at 300, raita 50 and delivery 100. Could you check?"; since 2026-12-06, before that it asked the restaurant to itemise). The engine still cannot know a price is true. It trusts the first price the bot records, and the correction flags are the bot's own claim. The eval's menu check on final prices is the backstop. A correction reprices the whole line, and a tax of 0 is not locked.
- **Unpriced items (restaurants that only give a total).** `add_item`'s price is optional; `set_price` fills one in later. With an unpriced item, or if the delivery fee or tax was never recorded (`set_fees` takes each on its own, so the bot records only what the restaurant said), the cart total is treated as unknown: `confirm_order` then checks the restaurant's quoted total against the budget, the delivery deadline, completeness and the forbidden items, and skips the cart-sum check (the report says the order was confirmed at the restaurant's total). If a minimum order applies, `confirm_order` refuses until every item has a price. Limits: in this mode the engine cannot detect a restaurant that quotes a wrong or inflated total within budget, and a delivery fee or tax the restaurant never mentions stays unknown. Also, if the bot leaves items unpriced or never records fees even though the restaurant stated them, the quote-fidelity, price-lock and eval menu checks are skipped and the eval cannot detect it (an accepted trade-off of total-only mode).
- **The agent's LLM sometimes ignores a rule or a refusal.**
  - `gemini-3.5-flash-lite` occasionally loops after a refusal, or adds a stray word ("data", "möchtest") to the start of a reply: about once in 20 calls.
  - The code still blocks a wrong order, but the conversation can suffer.
- **Delivery details given before confirming (spec 006).** In a call, `confirm_order` waits until the agent has said its delivery address and callback number (it is refused once and told exactly what to say if it has not).
- **Fee, tax and minimum known before confirming (spec 005).** In a call, `confirm_order` waits until the delivery fee, the tax and the minimum order are each known (an amount, or 0 for none; `set_minimum_order(0)` means no minimum).
- **Numbers must be ones the restaurant said (spec 004).** A unit price, a non-zero fee or tax, or a quoted total is refused unless the restaurant said that number in the call. The reader handles digits, English number words and lakh/crore. A fee, tax or minimum of 0 must be one the restaurant said is none ("no tax", "free delivery", "we don't have a minimum"); "including delivery" is not "no fee". In real calls, a number that speech-to-text mishears is refused until the restaurant repeats it.
- **Run-1 fixes (spec 008).** In a call: a total that fits one item at a different quantity tells the bot to restate its order; ending as not_ordered with a complete, priced, within-budget order is refused once until the bot tries to confirm; and a price that would go over budget from a line that may be a total ("1950.", "your order will be Rs 1300") makes the bot ask "for one, or for the whole order?" before deciding. Still open: when the bot ends a not_ordered call without saying goodbye, nothing makes it speak one.
- **Yes and goodbye on a confirmed order (spec 009).** After confirm_order succeeds the bot is given an exact closing line ("Yes, please go ahead with the order. Thank you, goodbye."); once it has said it, code ends the call as ordered. Hanging up silently is refused once, never twice, so an order is never turned into a dropped call.
- **Delivery time said by the restaurant.** In a call, `confirm_order`'s minutes must be a time the restaurant said (digits or words, "an hour", "half an hour", "an hour and a half", "two hours", either end of a range). Measured on saved calls: 75 of 76 successful confirms already did; the other used a time nobody said. A restaurant that says a false time out loud ("say 45 minutes") still gets past this, since the code can only check what was said.
- **Voice latency (2026-12-03).** The voice now speaks each sentence clause by clause (`clause_tts.py`). Kokoro's time to first audio fell from a median of 1.8 s (90th percentile 4.9 s, 15 voice calls) to 0.73 s (worst 0.9 s) in a full voice-mode call; the address line alone went from 4.1 s to 0.7 s. Speech-to-text (~0.8 s) and the LLM (~1 s with Gemini) remain, so a reply now starts in roughly 2.5 s.
- **Speech-to-text choice (2026-12-04).** Moonshine was benchmarked against our Whisper (base, int8, CPU) on 20 synthesised restaurant lines in four Kokoro voices, scored with the bot's own number reader. Whisper: 22 of 22 amounts, 0.58 s per line. Moonshine small: 20 of 22 ("raita is 150" -> "radar is 100 feet"), 0.40 s. Moonshine tiny: 19 of 22 ("1400" -> "1,400,400"), 0.17 s. Whisper stays: a few tenths of a second are not worth wrong amounts in an agent that checks money.
- **The read-back check trusts the LLM.** `confirm_order` compares the restaurant's read-back (`restaurant_items`) with the cart. The code cannot hear the call, though, so an LLM that misreports what the restaurant said gets past this check.
- **The judge budget is small.** Groq's free tier gives `gpt-oss-120b` about 200k tokens a day. That is roughly one full suite (33 judged calls) plus a little more.
- **Not tested yet:** holding ("one minute please"), silence, real accents and noise. Ingredient claims ("the biryani has beef") can't be verified by code.

## Roadmap

Planned, **not built yet**:

1. **"Talk to order" website widget** ([spec 015](specs/015-talk-to-order/spec.md) and [widget roadmap](specs/015-talk-to-order/widget.md)): stages 0-2 are built (the demo shop page, its cart and the widget; see "3. Talk to order" above). Next: Awais's answers to the spec's open questions, stage 2's check (spoken orders on the demo page), then stage 3 (a trial with a few people). The capabilities (catalogue and ordering) live in `order_agent/jobs/capabilities/` so other kinds of business can share them.
2. **Compare LiveKit and Pipecat.** Run the same scenarios on both, compare correct orders, reply times and failures, then decide whether to keep both.
3. **Ready for real phone numbers** ([spec 014, PR #18](https://github.com/Saifullah1999Pk/order-agent/pull/18), draft): better voicemail detection, a private handover to staff with a hold sound, then calls to real numbers. The last step waits for decisions on the phone company, spending and who may be called.
4. **Urdu and mixed Urdu-English** conversations.
5. **One small job outside restaurants**, such as clinic appointment requests, to find out how much of the core is really reusable.

## Contributing

1. Read the [project constitution](.specify/memory/constitution.md): code decides, tests first, free services only, no secrets in commits.
2. Create a branch, and start each code change with a failing test.
3. Run `uv run pytest`. Unit tests make no network calls.
4. Larger features start with a spec in `specs/`.

If you add a module, add it to the module map; a test checks it.

## License

To be decided. Until a licence is added, ask the maintainers before reusing the code.

## Acknowledgements

Built on [Pipecat](https://github.com/pipecat-ai/pipecat), [LiveKit Agents](https://github.com/livekit/agents), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) and [Ollama](https://ollama.com). Developed with [Claude Code](https://claude.ai/code), using spec-driven design, test-driven development and independent reviews for every task.
