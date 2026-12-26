# Research: Talk to Order

## R1. How the page answers the agent

**Decision**: LiveKit RPC. The agent calls `perform_rpc(destination_identity=<caller>, method="order-agent.add_to_cart",
payload=<order JSON>, response_timeout=10)`; the widget registers the method with `room.localParticipant.registerRpcMethod`
and returns `{"status": "added"}` or `{"status": "failed", "reason": ...}`.

**Why**: it is one request and one answer, with a timeout, in both installed libraries (`livekit.rtc` with
`livekit-agents` 1.9.1: `LocalParticipant.perform_rpc`; the vendored `livekit-client` 2.26.3: `registerRpcMethod`). An
error, a timeout or a page that has left raises `RpcError` on the agent's side, which is `unknown` (FR-015).

**Alternatives**: the page posts its answer to the web app, which passes it on to the agent (two processes and a new
internal route for one answer); a data message with our own request ids and timer (RPC already is that).

## R2. The page's permission to answer

The join pass gives callers `can_publish_data=False` today, and an RPC answer is a data packet. **Decision**: the
pass for `talk_to_order` allows data; every other job's pass stays as it is. The agent acts only on the answer to its
own pending request; other data from the page is ignored.

## R3. A clear yes

**Decision**: a caller line after the read-back is a yes when its first clause is a yes word or phrase ("yes", "yeah",
"yep", "sure", "okay", "go ahead", "please do", "that's right", "correct", "add it"), with no "no", "not", "wait",
"but", "change", "remove" or "add" (another item) in the line, and no question. Anything else is not a yes, and the
agent asks again. Rules in code, tested on the spec's examples; the LLM cannot send without one.

## R4. The call limit

There is no call-length timer today. **Decision**: an optional job member `max_call_secs`, read by the session, which
starts one timer when the channel opens (as the opening timer). At the limit the job's wrap-up line is said and the
call ends as `time_limit`; an order without a yes is not sent.

## Independent review (2026-12-25, on 414cf7f)

1 critical and 5 important findings, each fixed test-first (the test seen failing on the old code):

| Found | Now |
| --- | --- |
| The time-limit line said "…is in your cart…", which the job's own cart guard dropped, so the line never ended the call | a line with nothing the guard drops; a test runs both lines through the session's speech filter |
| The cart guard dropped true sentences ("Nothing was added to your cart", "I'll put it in your cart once you say yes"), and "free from nuts" counted as a discount | a negation or something still to happen is not a claim; discounts are offers ("a free cola", "on the house", "half price", "complimentary") |
| `is_clear_yes` took "yes, with a coke", "ok let me check", "please"; refused "yes go ahead and add it", "of course" | hold, question, number and addition words are not a yes; "go ahead and", "add the order" and "of course" are; a yes that names an item or size of the catalogue changes the order (`heard_as_yes`) |
| After `failed`, any later words re-marked the old read-back as heard: a yes resent it with no new read-back | `failed` clears the read-back: a new `read_back` and yes are needed (same id for the same order) |
| A hang-up or time limit while sending reported "not sent" | the report says `unknown`: the call ended before the website answered (FR-018) |
| Allowing the page to send data also let it type to the agent (`lk.chat`) | the session takes no typed input (`text_input=False`) |

Also: the call-limit timer is cancelled by `drop` and `_end_call` even when the report cannot be written; every package
is checked when the agent starts (a broken one stops it, FR-009, FR-013, FR-016), not only per call; the RPC's own
bound is 30 s, so the package's `cart_answer_seconds` decides.

Left as they are: the read-back counts as heard in full once its words have all been said since `read_back`, also
over two turns; the shop page's own cart rules (a repeated order id, its own prices) have no JavaScript test; the
call-limit tests use short real timers.

## T011: ten scripted text orders (2026-12-25, Gemini free tier, on 4ec124e)

`uv run python talk_to_order_eval.py`: the orders of `evals/talk_to_order/orders.yaml` through the job on LiveKit in
text mode, each scored by code from what reached the cart.

- **Run 1** sent the orders back to back. Gemini's free tier (15 requests a minute) refused orders 3 to 5, which
  the script counted as wrong carts; it was stopped after order 6 (orders 1, 2 and 6 right). Since then orders are
  60 s apart (`--pause`), and a call that ends on the job's unavailable line is reported as not measured.
- **Run 2: 9 of 10 right, none not measured** (SC-001 asks for at least 9). All nine had the right items, sizes and
  quantities, read back with the right total; the order without a yes sent nothing (SC-002), and nothing was sent
  twice.
- **The one miss (order 3, "size asked for")** was a safe miss. After "Medium. That's everything." the agent offered
  a drink or side, as the package's guidance allows once. The script's next line, "Yes.", meant for the read-back,
  answered that offer instead, so the read-back came after the script had run out of lines and nothing was sent:
  a yes counts only after the read-back. A fixed script cannot react to an offer; the order file is left as it is.
  **Question for Awais:** should the agent still offer a side or drink once the customer has said that is
  everything?

## T012 (first part): a spoken order on the deployed page (2026-12-25, on 775a97e)

Headless Chrome opened `/shop/demo_pizza` through an SSH tunnel to the server's web app (localhost may use the
microphone), with a recording of Windows' built-in voice as its microphone: "I would like one large margherita
pizza, please. That's everything." ... "Yes, please." ... "No, thank you. Bye."

- Deepgram heard every line; the agent read back "1 large Margherita: 1700 rupees, plus 150 rupees delivery",
  the yes was taken, the page's cart got 1 large Margherita (1,700 PKR), and the agent said it was added, then
  goodbye. Call outcome `ordered`.
- Reply times 3.40 s and 3.13 s (end of turn 0.58, recognition 0.3, LLM first token 0.8-0.9, voice first audio
  0.85-0.92): just over SC-003's 3 s.
- **Found:** after the goodbye the widget kept saying "Listening". The call-end freed the slot, but a browser
  call's room was never deleted, and LiveKit keeps a room while the caller is in it, so the page never heard that
  the call was over (the `/livekit` page waits for the same event). Fixed in 7fff6ab: a call-end deletes a browser
  call's room. After the call the panel's End call becomes Close, so the cart is not left covered.
- **After deploying 5a759c3 (with the fix):** a second recorded order, "Two medium chicken tikka pizzas and one
  cola, please. That's all." ... "Yes, that's right." ... "No thanks, goodbye.": read back as 3050 rupees plus
  delivery, the cart got 2 medium Chicken Tikka (2,900 PKR) and 1 Cola (150 PKR), and the widget showed "Added to
  the cart." when the call ended (68 s); Close hid the panel. Replies 4.97 s (the read-back, after the menu
  look-ups), 2.64 s and 1.81 s.
- Still to do: spoken orders by people (the stage 2 check counts 10, with typical replies of 3 s or less).

## T012: Saif's first spoken order, and Gemini's per-minute quota (2026-12-25)

- **Saif's order (call 9c36b5a4, on 5a759c3):** the read-back was right ("1 large Chicken Tikka, 1 Fries and 1
  Cola: 2500 rupees, plus 150 rupees delivery"), but at his "Yes. Thank you." both Gemini models answered 429,
  "You exceeded your current quota". It was the per-minute quota (about 15 requests a minute on the free tier),
  not the daily one: a request a few minutes later was answered. The hedged LLM asked both models again every
  second for 20 s, each refusal counted too, and the call ended on the unavailable line. Saif's turns were many and
  short, so replies started before he had finished (preemptive generation) and replies held for his next words
  were thrown away and asked again, and the read-back took several tool steps.
- **Fixed in 26ca774:** a refused model is asked again after 1, 2, 4, 8 s, for up to 30 s, and while every model
  refuses the caller hears "One moment, please." once; preemptive generation is off; each request is logged with
  the call's running count.
- **Measured on 26ca774** (the recorded orders, through the tunnel): the second recorded order again filled the
  cart right with 10 requests in 63 s; a new recording that changes its mind while the agent speaks ("Two large
  margherita pizzas." ... "Actually, make that one large margherita and one cola.") was heard as the change, read
  back as 1850 rupees plus delivery, and the cart got 1 large Margherita and 1 Cola: 12 requests in 58 s. Both fit
  one call in a minute's quota; two calls at once would not.
- **The cost:** replies are slower without preemptive generation: 5.98, 4.55, 5.00 s and 4.02, 4.17, 3.16, 1.98 s,
  against 3.40, 3.13, 4.97, 2.64, 1.81 s before (the model starts only once the turn is committed). SC-003 (3 s)
  is missed more often. A paid Gemini tier, or turning preemptive generation back on with more quota, would win
  it back. **Question for Awais:** for the demo, is a slower reply better than the risk of a pause?

## Saif's answers to the open questions (2026-12-25)

Recorded in the spec's "Decisions for Awais". Built: the demo shop is open all day (787478f), no side or drink is
offered after "that's everything" (787478f), and extra toppings (FR-019, fda9c28). A scripted text order on Gemini,
"One large margherita with extra cheese and olives, and one cola. That's everything." ... "Yes.": the agent went
straight to the read-back, "That's 1 large Margherita with Extra Cheese and Olives and 1 Cola: 2200 rupees, plus 150
rupees delivery", and the cart got the margherita with `["extra-cheese", "olives"]` and the cola.
- **On the server (5f478ac)**, a recorded spoken order through the page: "One medium chicken tikka pizza with extra
  cheese and mushrooms, please. That's everything." ... "Yes, that's right.": read back as "1 medium Chicken Tikka
  with Extra Cheese and Mushrooms: 1800 rupees, plus 150 rupees delivery", and the page's cart showed "1 × medium
  Chicken Tikka with Extra Cheese, Mushrooms, 1,800 PKR". A first try with shorter pauses was cut off: Gemini was
  slow (13 s, three hedges for the order's tool steps), the recording's fixed "yes" came during the read-back, and,
  as it should, nothing was sent for a read-back not heard in full.

## Saif's spoken order that got stuck (call 4fa58a7d, 2026-12-26, on 5f478ac)

Read back right; Saif said "No. You shouldn't.", then "Actually, yes. You should. Sorry." (not a clear yes: the agent
read it back again, as it should), then "Yes.": `submit_order` was refused, "not heard in full", twice, and the agent
kept reading back. Replayed by text on Gemini, the same. The cause: once a read-back was heard, the order was in
`read_back`; a new `read_back` cleared what had been heard but left that state, and what the customer hears is only
counted while the order is `open`, so after one "no" no later read-back could count. Fixed test-first: a new read-back
puts the order back to `open` until its words are heard. The text replay then filled the cart.

## Going over why an order may not reach the cart (2026-12-26)

Saif asked for everything to be checked properly after his stuck call. Now tested locally first: the web app and an
agent named `order-agent-local` (`ORDER_AGENT_LIVEKIT_NAME`), so the server's agent takes none of their calls, and a
headless Chrome with a recorded voice on http://localhost:7860.

Found and fixed (each test-first):
- f410adb: after a "no" to the read-back, no later read-back could count (his stuck call).
- e1f3db1: yeses the rules missed ("Uh, yes.", "That's correct.", "Haan.", "Sure, why not."); a line after a yes
  ("Cart." when the recogniser splits "Yes. Add it to the cart.") took the yes back; a read-back naming an item by its
  other words did not count. Both Gemini models ran out of their free **daily** quota (counted per model, back at
  about 13:00 Pakistan time), so neither the server nor the PC could take orders: `gemini-3.1-flash-lite` is a third
  model.
- a5a1832: a model that answered 429 is asked last for a minute (it had been asked first on every request).
- 89e6ecf: a "Yes." to "Is there anything else you would like to order?" counted as a yes to the cart. A yes now
  counts only as the answer to the cart question; the tools give it exactly, "Should I add it to your cart?".
- 837935d: asked for four toppings (the limit is three), the agent made nine `set_item` calls, picking toppings
  itself and "removing" lines that were not there. Now that removal is refused with the real lines, and the over-limit
  refusal says to set nothing and ask which.

Checked:
- Scripted text orders on Gemini: 15 of 15 measured right (run 3, all 16; one hit the daily quota), then the risky
  seven again after the fixes, 6 of 6 measured right (one hit the per-minute quota of the only model left), then that
  one alone: right.
- Browser on the PC (all on the last fixes or just before): a yes split in two lines, "Uh, yes.", talking over the
  read-back and asking the total, "no" then "actually yes", and four toppings: every cart right.

Still seen: the agent sometimes offers a side after "that's it" (guidance it follows loosely). With only one model
left, a reply can wait 15 s for its per-minute quota ("One moment, please.").

## More checks and reply time (2026-12-27)

- Scripted text orders, now 21 (five more edge cases): 18 of 21 right. The three misses were all the agent asking
  something extra before the read-back (a side offer after "that's all", "Just one cola, that's all?"), which the
  scripted yes answered. After "that's all" the instructions and `set_item`'s answer now say to read back next;
  re-run, "one item" and "below the minimum" read back at once. Still seen: after starting to give card details the
  customer is told to stop, and then offered a side (3 of 3); a real "no" then gets the read-back.
- The eight example orders as recordings in the browser (PC, `order-agent-local`): 8 of 8 right, but the typical
  reply took 3.8 s (2 of 24 at 3 s or less, SC-003). The parts came to 2-3 s; the rest was tool steps in silence.
  Now (c6c9d93): a short "Okay." when a customer turn starts by changing the order, fewer steps (`set_item` needs no
  lookup first; several items in one step), a later change after "that's all" still reads back next, and
  `First words after:` logs the wait until the caller hears anything.
- Run again: the wait until the first words was typically 2.7 s (13 of 25 at 3 s or less); 6 of 8 right, the two
  others ran into the daily quota ("One moment, please."): both main models were out again after about 600 requests
  in the day. The quota, not the code, limits how much can be tested in one day on one key.
- On the test key (a second free project, Saif, 2026-12-27; its gemini-3.5-flash-lite is slower, so its timings are
  worse than the demo key's): the eight browser orders 8 of 8 right, first words typically 2.7 s; 21 scripted orders
  19 of 21 right. One miss was a real wrong order: "no olives" left both pizzas in the cart, because the agent's
  removal without a size was refused and it added the new one. Fixed (4683d6e): quantity 0 removes the item's only
  line without size or toppings, and asks which when there are several; re-run 2 of 2 right. The other miss is the
  card-details side offer above.
