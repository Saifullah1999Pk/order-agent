# Menu ordering and a simple call page: design

Date: 2026-12-09. Status: draft for Saif's approval.

## Intent

Awais (mentor) tried the deployed bot and asked for three things (WhatsApp, 2026-12-08):
"call some restaurant, get the menu, and then place order", "make 2 restaurants ... show as Bundu Khan,
Crumble etc", and "a simple chatbot kind of thing only, it's dev specific interface". Saif clarified the
last one: not a text chatbot, but a page as simple as a chat app, instead of Pipecat's developer client
(`/client/`) that the deployment shows today.

So: a person still plays the restaurant on a voice call, as today. What changes is that (1) they pick a
named restaurant and see its menu on screen, (2) the agent arrives with a goal ("dinner for 2, something
spicy, under Rs 3000"), not a fixed item list, asks what the restaurant has, plans an order from what it
heard, and places it under the same strict checks as today, and (3) the page is clean: pick, call, watch
the conversation, see the result.

## Goals

- A simple call page: restaurant picker, that restaurant's sample menu (for the person playing staff),
  an editable goal, one Call button, a live chat-bubble transcript, a result card at the end.
- Restaurants are data: one file each. Bundu Khan and Crumble are the first two; adding a restaurant means
  adding a file, no code change.
- Menu-first behaviour: the agent asks what the restaurant has that fits its goal, makes a plan from what
  it heard, and then orders with today's rules (budget, avoid list, deadline, totals checked by code).
- The 11 existing scenarios (fixed item lists) keep working unchanged.

## Non-goals

- No text chat with the agent; this stays a voice call.
- No AI-played restaurant on the page (the eval simulator stays a testing tool only).
- No mid-call questions back to the user: the agent decides alone within the goal and explains in the
  result.
- No Urdu (Uplift AI voices are paid); no real restaurant calls; no adding restaurants from the page.
- No accounts or saved user data. Name, address and phone are fixed sample details.

## Anti-goals (a failure even if it "works")

- The agent reading the restaurant file's menu. It must learn the menu by asking on the call; the file is
  only for the human playing staff (and as Whisper spelling hints, see below).
- Breaking or weakening the checks that passed 11/11 scored scenarios and Saif's calls: no order over
  budget, with an avoided item, after the deadline, or at a total the code cannot reconcile.
- Presenting sample menus as real: the page says "Sample menu, not the restaurant's real menu or prices".
- Personal data in forms or files (synthetic data only, as in the rest of the project).

## Constraints

- Free services only; Gemini free tier is the only paid-style limit. This design adds no extra LLM call
  per turn (one LLM per call, as today).
- Deployed on the Oracle trial server behind Caddy basic-auth; the server pulls `main`, so this ships
  only after a PR is merged (needs Saif's OK) and `setup.sh` is re-run there.
- Keep the layering: model (rules) and controller stay free of Pipecat/web imports; the page and its
  routes belong to the voice head.

## Approaches considered

**A. Plan from the menu, then reuse today's rules (chosen by Saif, 2026-12-09).** After hearing what the
restaurant has, the agent calls a new tool, `plan_order`, with the items it wants. Code checks the plan
(items are on the menu as heard, nothing avoided, quantities within a sanity cap, and, when prices were
heard, required items alone within budget; details below). Once accepted, the plan becomes the brief's `wanted` list and
everything after runs on today's rules. Cost: if the restaurant mentions something new after planning, the
agent re-plans instead of just adding it.

**B. Rewrite the rules around the goal.** Drop the fixed list; any heard menu item may be added if totals
fit. More flexible, but rewrites the ~1,200-line, most-tested module and its tests. Rejected: high risk of
breaking what works, for flexibility the demo does not need.

**C. Pick items from the menu file before calling.** Simplest, but skips "get the menu" on the call, the
thing Awais asked for. Rejected.

## How it works (decided)

### Restaurant files

`restaurants/<id>.yaml`, one per restaurant: display name, a "sample" flag/label, cuisine line, menu
(sections of items with prices in Rs), delivery fee, tax, minimum order, usual delivery time, and the
ready-made goal (what to get, budget, avoid list, deliver-by). Bundu Khan (BBQ/karahi style) and Crumble
(desserts/cookies style) first, with invented items and prices. The page lists every file in the folder.

### The brief gains a goal

`OrderBrief` accepts either `wanted` (today's fixed list, unchanged) or a new `goal` text with `wanted`
empty ("menu mode"). The page builds a menu-mode brief from the restaurant's ready-made goal as edited by
the user: goal text, budget, avoid list (becomes `never`), deliver-by; fixed sample name, address and
phone; `call_time` = now in Asia/Karachi (the server runs on UTC).

### Menu-mode behaviour

- System prompt (menu mode): open the call, say you'd like a delivery order, ask what they have that fits
  the goal (for example "What do you have in BBQ, and the prices?"), not the whole menu read out.
- New tool `plan_order(items: [{name, quantity, unit_price_pkr?, optional?, substitutes?}])`. Checks:
  - every item and substitute is *on the menu as heard*: either a restaurant line named it (matched with
    the existing normaliser), or the agent asked about it by name and the restaurant's next line affirmed
    it (yes / a price), not "no" / "finished" (my call: "Do you have karahi?" / "Yes, 900" is a natural
    exchange; the prompt still says to open with what-do-you-have, not a list of guesses);
  - none hits the avoid list;
  - 1 <= quantity <= 10 per item (my call: a sanity cap only; fitting the goal, e.g. portions for 2, is
    the LLM's job and the eval judge's to score, with no party-size field);
  - `unit_price_pkr`, when given, must be an amount the restaurant said, checked the same way `add_item`
    checks prices today (my call: prices travel with the plan rather than being paired from the
    transcript); when every required item has a price, required items alone must not exceed the budget;
    otherwise the budget check is left to today's rules once prices are known.
  A refusal says why, so the agent can ask more or re-plan. Accepted: the
  brief's `wanted` is replaced by the plan (the rules read `brief.wanted` live), and the tool result tells
  the agent its order lines, which it then states to the restaurant.
- Before a plan exists, `add_item` (and the other cart tools) refuse with "make a plan first".
- Re-planning is allowed while nothing is confirmed (e.g. a planned item turns out sold out and no planned
  substitute fits); the cart is reconciled to the new plan.
- After the plan, today's prompt rules and tool checks apply as they are.
- Prices and fees are required before a plan (Saif, 2026-12-10, after live calls).

### One call at a time; other heads

- The server takes one call at a time (my call): Whisper and Kokoro run on the server's 4 vCPUs and every
  call shares the Gemini free tier. A second `/start` while a call runs is refused, and the page shows
  "Someone is on a call right now, try again in a minute".
- The HTTP API head rejects menu-mode briefs for now with a clear 422 (my call); it keeps accepting fixed
  `wanted` briefs as today.

### Whisper hints

The restaurant is known when the call starts, so its menu item names become the local Whisper prompt
(today they come from `brief.wanted`). This only helps hearing; the LLM never sees the file.

### The page

Served by the bot's own FastAPI app (Pipecat runner) at `/`, replacing the runner's redirect to
`/client/`; the developer client stays at `/client/`. If taking over `/` is awkward, `/call/` is
acceptable. Plain HTML/CSS/JS with Pipecat's JS client for SmallWebRTC loaded without a build step (my
call: no React/build tooling on the server). Layout: restaurant cards; the chosen restaurant's sample menu
labelled "For the person playing the restaurant"; goal fields (what to get, budget Rs, avoid, deliver by)
pre-filled and editable; a Call / Hang up button; chat bubbles (agent vs restaurant) from the live
transcript events; at the end a result card from the call report (ordered or not, items, total, delivery
time, reason). The goal and restaurant id travel in the `/start` request body (`runner_args.body`), so
each call gets its own brief. Works on a phone screen.

## Success looks like

- Awais opens the link, picks Bundu Khan, reads its menu when asked, and the agent orders items that fit
  the goal; the result card matches what was agreed. Same for Crumble with a different goal.
- Editing the goal (budget, avoid, what to get) changes what the agent plans, and the code still refuses
  anything over budget, avoided, or late.
- The 11 existing scenarios still pass (scored run), unit tests stay green, and new eval scenarios cover
  menu mode at both restaurants (the simulator's persona built from the restaurant file).

## Timing and quality bar

No deadline (Saif, 2026-12-09: "we can take our time, just be thorough and make the best product
possible"). Menu mode and the page are built together and shipped once, not in stages. Before shipping:
unit tests for every new check (plan_order acceptance and each refusal, the "yes" rule, re-planning, the
busy lock, the brief's two modes); the 11 existing scenarios plus the new menu-mode ones in a scored run;
live voice calls at both restaurants by Saif, including an edited goal; and the page tried on a phone.

## Left to the builder

- Exact YAML field names, menu contents and prices (invented, plausible, Rs).
- How `plan_order` matching tolerates small spelling differences, beyond reusing the existing normaliser.
- Page styling and the exact JS client version; how transcripts and the final report reach the page
  (RTVI transcript events and a server message are the expected route).
- How menu-mode eval scenarios are scored, following the existing suite.
