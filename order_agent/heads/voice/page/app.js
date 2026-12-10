// The call page. A plain ES module, no build step.
// Every piece of text from the server or the call goes onto the page with textContent, never as HTML.
//
// How a call starts: the page sends POST /start itself (fetch), so it can show the server's own message on a
// 409 (busy) or 400 (bad request); Pipecat's JS client would replace it with the HTTP status text. With the
// session id from the reply, the JS client connects SmallWebRTC to /sessions/<id>/api/offer, the same
// offer endpoint the client would derive itself from a /start reply.

// Pipecat's JS client is served by this server from /page/vendor/ (no CDN): client-js 1.16.0 and
// small-webrtc-transport 1.11.2, the versions the server's bundled developer client uses. The transport file
// imports ./client-js.mjs, so both share one client module. See vendor/LICENSES.txt.

const SAMPLE_LABEL = "Sample menu, not the restaurant's real menu or prices";
const BUSY_TEXT = "Someone is on a call right now, try again in a minute";

const CONNECT_TIMEOUT_MS = 30000; // to get the connection up at all
const BOT_READY_TIMEOUT_MS = 20000; // after it is up, for the agent to join (else another call won the slot)
const CANCEL_GRACE_MS = 600; // a double click on Call must not cancel the call it just started

// The same limits as the server's GoalInput.
const LIMITS = { whatMax: 300, budgetMax: 100000, avoidCount: 10, avoidLength: 40 };

// Bot text that is not words the agent said aloud.
const SKIPPED_OUTPUT_TYPES = new Set(["word", "token", "expression_sound", "expression_pause", "backchannel"]);

const OUTCOME_TITLES = {
  ordered: "Order placed",
  not_ordered: "No order placed",
  call_dropped: "The call ended early",
};

const $ = (id) => document.getElementById(id);

const ui = {
  restaurants: $("restaurants"),
  restaurantsStatus: $("restaurants-status"),
  menuSample: $("menu-sample"),
  menuHelp: $("menu-help"),
  menuName: $("menu-name"),
  menuSections: $("menu-sections"),
  menuFees: $("menu-fees"),
  form: $("goal-form"),
  what: $("goal-what"),
  budget: $("goal-budget"),
  deliver: $("goal-deliver"),
  avoid: $("goal-avoid"),
  goalError: $("goal-error"),
  button: $("call-button"),
  status: $("call-status"),
  error: $("call-error"),
  transcript: $("transcript"),
  transcriptEmpty: $("transcript-empty"),
  result: $("result"),
  audio: $("bot-audio"),
};

let restaurants = [];
let selected = null;
let state = "idle"; // idle | connecting | in-call | ended | error
let current = null; // the call in progress: { client, timer, done, sawUserInput }
let clientModules = null;
let callPressedAt = 0;

// Conversation bubbles: the last one (consecutive lines from one speaker join it) and the agent's
// bubble for each spoken segment (a segment's later messages update it in place).
let lastBubble = null;
let segmentBubbles = new Map();

// ---------- small helpers ----------

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function rupees(amount) {
  const value = Number(amount);
  if (amount === null || amount === undefined || amount === "" || !Number.isFinite(value)) return "";
  return "Rs " + value.toLocaleString("en-US", { maximumFractionDigits: 2 });
}

function show(node, text) {
  node.textContent = text;
  node.hidden = false;
}

function hide(node) {
  node.textContent = "";
  node.hidden = true;
}

// ---------- page state ----------

const BUTTON_TEXT = { idle: "Call", ended: "Call", error: "Call", connecting: "Cancel", "in-call": "Hang up" };

function setState(next, statusText) {
  state = next;
  document.body.dataset.state = next;
  const busy = next === "connecting" || next === "in-call";
  ui.button.textContent = BUTTON_TEXT[next];
  ui.button.className = "btn " + (busy ? "btn-hangup" : "btn-call");
  ui.button.disabled = !busy && !selected;
  for (const field of [ui.what, ui.budget, ui.deliver, ui.avoid]) field.disabled = busy;
  for (const card of ui.restaurants.querySelectorAll(".card")) {
    const input = card.querySelector("input");
    input.disabled = busy;
    card.classList.toggle("is-disabled", busy);
  }
  if (statusText !== undefined) ui.status.textContent = statusText;
}

function showCallError(text) {
  show(ui.error, text);
}

// ---------- restaurants and menu ----------

async function loadRestaurants() {
  try {
    const response = await fetch("/api/restaurants", { headers: { Accept: "application/json" } });
    const data = await response.json().catch(() => null);
    if (!response.ok || !Array.isArray(data)) {
      const message = data && typeof data.message === "string" ? data.message : "The restaurants could not be loaded";
      throw new Error(message);
    }
    restaurants = data;
  } catch (error) {
    ui.restaurantsStatus.textContent = (error && error.message) || "The restaurants could not be loaded";
    setState("error", "Reload the page to try again.");
    return;
  }
  renderRestaurants();
  if (restaurants.length === 0) {
    ui.restaurantsStatus.textContent = "No restaurants are set up yet.";
    setState("idle", "");
    return;
  }
  ui.restaurantsStatus.hidden = true;
  selectRestaurant(restaurants[0].id);
  setState("idle", "Pick a restaurant, check the goal, then press Call.");
}

function renderRestaurants() {
  const legend = ui.restaurants.querySelector("legend");
  const cards = restaurants.map((restaurant) => {
    const card = make("label", "card");
    const input = make("input");
    input.type = "radio";
    input.name = "restaurant";
    input.value = restaurant.id;
    input.addEventListener("change", () => {
      if (input.checked) selectRestaurant(restaurant.id);
    });
    card.append(input, make("span", "card-name", restaurant.name), make("span", "card-cuisine", restaurant.cuisine));
    if (restaurant.sample) card.append(make("span", "badge", "Sample menu"));
    return card;
  });
  ui.restaurants.replaceChildren(legend, ...cards);
}

function selectRestaurant(id) {
  const restaurant = restaurants.find((r) => r.id === id);
  if (!restaurant) return;
  selected = restaurant;
  for (const card of ui.restaurants.querySelectorAll(".card")) {
    const input = card.querySelector("input");
    input.checked = input.value === id;
    card.classList.toggle("is-selected", input.checked);
  }
  fillGoal(restaurant.goal);
  renderMenu(restaurant);
  clearGoalError();
  if (state !== "connecting" && state !== "in-call") ui.button.disabled = false;
}

function renderMenu(restaurant) {
  if (restaurant.sample) show(ui.menuSample, SAMPLE_LABEL);
  else hide(ui.menuSample);
  ui.menuHelp.textContent = "Read from this when the agent asks what you have and what it costs.";
  ui.menuName.textContent = restaurant.name + " · " + restaurant.cuisine;

  const sections = (restaurant.menu || []).map((section) => {
    const block = make("div", "menu-section");
    const list = make("ul", "menu-items");
    for (const item of section.items || []) {
      const row = make("li");
      row.append(make("span", "item-name", item.name), make("span", "price", rupees(item.price_pkr)));
      list.append(row);
    }
    block.append(make("h3", null, section.name), list);
    return block;
  });
  ui.menuSections.replaceChildren(...sections);

  const fees = [
    ["Delivery fee", rupees(restaurant.delivery_fee_pkr)],
    ["Tax", rupees(restaurant.tax_pkr)],
    ["Minimum order", rupees(restaurant.minimum_order_pkr)],
    ["Delivery time", "about " + restaurant.delivery_minutes + " minutes"],
  ];
  ui.menuFees.replaceChildren(...fees.flatMap(([name, value]) => [make("dt", null, name), make("dd", null, value)]));
}

// ---------- the goal ----------

// goal.deliver_by is the server's pre-fill (Karachi time): the file's default, or later when that is too soon for
// the restaurant. A time that has become too soon since is refused by /start with a 400 the page shows.
function fillGoal(goal) {
  ui.what.value = goal.what || "";
  ui.budget.value = goal.budget_pkr || "";
  ui.avoid.value = (goal.avoid || []).join(", ");
  ui.deliver.value = goal.deliver_by || "";
}

function clearGoalError() {
  hide(ui.goalError);
  for (const field of [ui.what, ui.budget, ui.deliver, ui.avoid]) field.removeAttribute("aria-invalid");
}

function goalProblem(text, field) {
  return { error: text, field };
}

// The goal as the server's GoalInput checks it; { goal } or { error, field }.
function readGoal() {
  const what = ui.what.value.trim();
  if (!what) return goalProblem("Say what the agent should get.", ui.what);
  if (what.length > LIMITS.whatMax) return goalProblem("What to get can be at most 300 characters.", ui.what);

  const budgetText = ui.budget.value.trim();
  const budget = Number(budgetText);
  if (!budgetText || !Number.isFinite(budget) || budget <= 0) {
    return goalProblem("The budget must be a number of rupees above 0.", ui.budget);
  }
  if (budget > LIMITS.budgetMax) return goalProblem("The budget can be at most Rs 100,000.", ui.budget);

  const deliver = ui.deliver.value.slice(0, 5);
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(deliver)) return goalProblem("Pick a deliver-by time.", ui.deliver);

  const avoid = ui.avoid.value.split(",").map((s) => s.trim()).filter((s) => s !== "");
  if (avoid.length > LIMITS.avoidCount) return goalProblem("List at most 10 things to avoid.", ui.avoid);
  if (avoid.some((s) => s.length > LIMITS.avoidLength)) {
    return goalProblem("Each thing to avoid can be at most 40 characters.", ui.avoid);
  }

  return { goal: { what, budget_pkr: budgetText, avoid, deliver_by: deliver } };
}

// ---------- conversation ----------

function resetConversation() {
  lastBubble = null;
  segmentBubbles = new Map();
  ui.transcript.replaceChildren(ui.transcriptEmpty);
  ui.transcriptEmpty.hidden = false;
  ui.result.replaceChildren(); // stays in the tree (empty) so the live region announces the card
  ui.result.className = "result";
}

function newBubble(role) {
  const node = make("div", "bubble " + role);
  const text = make("span", "bubble-text");
  node.append(make("span", "bubble-who", role === "agent" ? "Agent" : "You (restaurant)"), text);
  ui.transcriptEmpty.hidden = true;
  ui.transcript.append(node);
  const bubble = { role, node, text, parts: [] };
  lastBubble = bubble;
  return bubble;
}

// Each line is its own span in the bubble, appended once. The transcript is an aria-live log, so a screen
// reader hears only what is new: a span changes only when its text really changes (the spoken copy of a
// segment that matches its announcement changes nothing).
function addLine(role, text, segmentId) {
  const line = typeof text === "string" ? text.trim() : "";
  if (!line) return;
  const nearBottom = ui.transcript.scrollHeight - ui.transcript.scrollTop - ui.transcript.clientHeight < 60;

  const hasSegment = segmentId !== undefined && segmentId !== null;
  const known = hasSegment ? segmentBubbles.get(segmentId) : undefined;
  if (known) {
    const part = known.parts.find((p) => p.segmentId === segmentId);
    if (part.text === line) return;
    part.text = line; // the segment's spoken text differs from its announcement
    part.span.textContent = (part.first ? "" : " ") + line;
  } else {
    const bubble = lastBubble && lastBubble.role === role ? lastBubble : newBubble(role);
    const first = bubble.parts.length === 0;
    const span = make("span", "bubble-part", (first ? "" : " ") + line);
    bubble.text.append(span);
    bubble.parts.push({ segmentId: hasSegment ? segmentId : null, text: line, span, first });
    if (hasSegment) segmentBubbles.set(segmentId, bubble);
  }

  if (nearBottom) ui.transcript.scrollTop = ui.transcript.scrollHeight;
}

// What the agent says, from the client's bot-output events: a segment is announced just before it is spoken
// ("new", will_be_spoken) and reported again once spoken (spoken). Progress and word messages are skipped.
function addBotOutput(data) {
  if (!data || typeof data.text !== "string") return;
  const type = data.output_type || data.aggregated_by || data.text_type;
  if (type && SKIPPED_OUTPUT_TYPES.has(type)) return;
  const announced = data.spoken_status === "new" && data.will_be_spoken === true;
  if (data.spoken !== true && !announced) return;
  addLine("agent", data.text, data.segment_id);
}

// ---------- result card ----------

function showResult(data) {
  const outcome = typeof data.outcome === "string" ? data.outcome : "";
  const parts = [make("h3", null, OUTCOME_TITLES[outcome] || "The call finished")];

  if (typeof data.reason === "string" && data.reason.trim()) parts.push(make("p", "muted", data.reason));

  const items = Array.isArray(data.items) ? data.items : [];
  if (outcome === "ordered" && items.length > 0) {
    const list = make("ul", "result-items");
    for (const item of items) {
      const row = make("li");
      const price = rupees(item.unit_price_pkr);
      row.append(
        make("span", null, String(item.quantity) + " × " + String(item.name)),
        make("span", "price", price ? price + " each" : ""),
      );
      list.append(row);
    }
    parts.push(list);
  }
  if (outcome === "ordered" && rupees(data.total_pkr)) {
    const total = make("p", "result-total");
    total.append(make("span", null, "Total"), make("span", "price", rupees(data.total_pkr)));
    parts.push(total);
  }
  if (typeof data.delivery_eta === "string" && data.delivery_eta) {
    parts.push(make("p", null, "Expected delivery: " + data.delivery_eta));
  }

  ui.result.replaceChildren(...parts);
  ui.result.className = "result" + (outcome === "ordered" ? " ordered" : "");
}

// ---------- the call ----------

async function checkMicrophone() {
  if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return "The microphone only works on a secure page. Open this page with https (or on localhost).";
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    for (const track of stream.getTracks()) track.stop();
    return null;
  } catch (error) {
    const name = error && error.name;
    if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
      return "The microphone is blocked. Allow microphone access for this page in your browser, then press Call again.";
    }
    if (name === "NotFoundError" || name === "OverconstrainedError") {
      return "No microphone was found. Connect one, then press Call again.";
    }
    if (name === "NotReadableError" || name === "AbortError") {
      return "The microphone is busy in another app. Close that app, then press Call again.";
    }
    return "The microphone could not be used.";
  }
}

async function loadClient() {
  if (!clientModules) {
    const [clientJs, transport] = await Promise.all([
      import("/page/vendor/client-js.mjs?v=1.16.0"),
      import("/page/vendor/small-webrtc-transport.mjs?v=1.11.2"),
    ]);
    clientModules = { clientJs, transport };
  }
  return clientModules;
}

// POST /start with the call request; the session ({ sessionId, iceConfig? }) or an Error with text to show.
async function startSession(restaurantId, goal) {
  let response;
  try {
    response = await fetch("/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // The same fields the developer client sends, plus our call request in "body" (the bot's runner_args.body).
      body: JSON.stringify({
        createDailyRoom: false,
        enableDefaultIceServers: true,
        transport: "webrtc",
        body: { restaurant_id: restaurantId, goal },
      }),
    });
  } catch {
    throw new Error("The server could not be reached. Check your connection and try again.");
  }
  const data = await response.json().catch(() => null);
  const message = data && typeof data.message === "string" && data.message ? data.message : "";
  if (response.status === 409) throw new Error(message || BUSY_TEXT);
  if (!response.ok) {
    const detail = message || (data && typeof data.detail === "string" ? data.detail : "");
    throw new Error(detail ? "The call could not start: " + detail : "The call could not start (error " + response.status + ").");
  }
  if (!data || typeof data.sessionId !== "string" || !data.sessionId) {
    throw new Error("The server did not start a call session. Please try again.");
  }
  return data;
}

function isLive(call) {
  return call === current && !call.done;
}

function armTimer(call, ms, text) {
  clearTimeout(call.timer);
  call.timer = setTimeout(() => fail(call, text), ms);
}

function stopCall(call) {
  call.done = true;
  clearTimeout(call.timer);
  if (current === call) current = null;
  if (call.client) call.client.disconnect().catch(() => {});
  ui.audio.srcObject = null;
}

function fail(call, text) {
  if (!isLive(call)) return;
  stopCall(call);
  setState("error", "The call did not go through.");
  showCallError(text);
}

function finish(call, statusText) {
  if (!isLive(call)) return;
  stopCall(call);
  setState("ended", statusText);
}

function hangUp() {
  const call = current;
  if (!call) {
    setState("idle", "Pick a restaurant, check the goal, then press Call.");
    return;
  }
  const wasInCall = state === "in-call";
  stopCall(call);
  setState(wasInCall ? "ended" : "idle", wasInCall ? "You hung up. Press Call to try again." : "Call cancelled.");
}

function makeClient(modules, call) {
  const { PipecatClient, RTVIEvent } = modules.clientJs;
  const { SmallWebRTCTransport } = modules.transport;
  const client = new PipecatClient({
    transport: new SmallWebRTCTransport({ waitForICEGathering: true }),
    enableMic: true,
    enableCam: false,
  });

  client.on(RTVIEvent.Connected, () => {
    if (!isLive(call) || state !== "connecting") return;
    ui.status.textContent = "Connected. Waiting for the agent to join…";
    armTimer(call, BOT_READY_TIMEOUT_MS, "The agent did not join the call. Someone else may have just started a call; try again in a minute.");
  });

  client.on(RTVIEvent.BotReady, () => {
    if (!isLive(call)) return;
    clearTimeout(call.timer);
    setState("in-call", "On the call. You are the restaurant: answer the agent.");
  });

  client.on(RTVIEvent.TrackStarted, (track, participant) => {
    // SmallWebRTC reports the bot's track with no participant; only the local (mic) track is skipped.
    if (!isLive(call) || !track || track.kind !== "audio" || participant?.local) return;
    ui.audio.srcObject = new MediaStream([track]);
    ui.audio.play().catch(() => {});
  });

  // What the person playing the restaurant said. user-input comes first; older servers send only
  // user-transcription, so that is used only until a user-input arrives.
  client.on(RTVIEvent.UserInput, (data) => {
    if (!isLive(call) || !data) return;
    call.sawUserInput = true;
    if (data.final && (!data.input_type || data.input_type === "transcription")) addLine("restaurant", data.text);
  });
  client.on(RTVIEvent.UserTranscript, (data) => {
    if (!isLive(call) || call.sawUserInput || !data || !data.final) return;
    addLine("restaurant", data.text);
  });

  client.on(RTVIEvent.BotOutput, (data) => {
    if (isLive(call)) addBotOutput(data);
  });

  // The result card; it may arrive just before the call disconnects.
  client.on(RTVIEvent.ServerMessage, (data) => {
    if (isLive(call) && data && data.type === "call_result") showResult(data);
  });

  client.on(RTVIEvent.DeviceError, (error) => {
    if (!isLive(call) || !error || !Array.isArray(error.devices) || !error.devices.includes("mic")) return;
    fail(call, error.type === "permissions"
      ? "The microphone is blocked. Allow microphone access for this page in your browser, then press Call again."
      : "The microphone could not be used.");
  });

  client.on(RTVIEvent.Error, (message) => {
    const data = message && message.data;
    if (isLive(call) && data && data.fatal) {
      fail(call, "The call failed" + (typeof data.message === "string" && data.message ? ": " + data.message : "."));
    }
  });

  client.on(RTVIEvent.Disconnected, () => {
    if (!isLive(call)) return;
    if (state === "in-call") finish(call, "The call has ended. Press Call to try again.");
    else fail(call, "The call could not connect. Please try again.");
  });

  return client;
}

async function startCall() {
  if (!selected || state === "connecting" || state === "in-call") return;
  hide(ui.error);
  const read = readGoal();
  if (read.error) {
    show(ui.goalError, read.error);
    read.field.setAttribute("aria-invalid", "true");
    read.field.focus();
    return;
  }
  clearGoalError();
  resetConversation();

  const call = { client: null, timer: null, done: false, sawUserInput: false };
  current = call;
  setState("connecting", "Checking your microphone…");

  const micProblem = await checkMicrophone();
  if (!isLive(call)) return;
  if (micProblem) return fail(call, micProblem);

  ui.status.textContent = "Connecting…";
  let modules;
  try {
    modules = await loadClient();
  } catch {
    return fail(call, "The call software could not be loaded. Check your internet connection and try again.");
  }
  if (!isLive(call)) return;

  let session;
  try {
    session = await startSession(selected.id, read.goal);
  } catch (error) {
    return fail(call, error.message);
  }
  if (!isLive(call)) return;

  try {
    call.client = makeClient(modules, call);
  } catch {
    return fail(call, "The call could not be set up in this browser.");
  }
  armTimer(call, CONNECT_TIMEOUT_MS, "The call could not connect. Please try again.");
  const connectParams = {
    webrtcRequestParams: { endpoint: "/sessions/" + encodeURIComponent(session.sessionId) + "/api/offer" },
  };
  if (session.iceConfig) connectParams.iceConfig = session.iceConfig;
  try {
    await call.client.connect(connectParams);
  } catch {
    fail(call, "The call could not connect. Please try again.");
  }
}

// ---------- wiring ----------

ui.button.addEventListener("click", () => {
  if (state === "connecting" || state === "in-call") {
    if (Date.now() - callPressedAt < CANCEL_GRACE_MS) return; // the second click of a double click on Call
    hangUp();
  } else {
    callPressedAt = Date.now();
    startCall();
  }
});

ui.form.addEventListener("submit", (event) => event.preventDefault());

for (const field of [ui.what, ui.budget, ui.deliver, ui.avoid]) {
  field.addEventListener("input", () => {
    if (field.getAttribute("aria-invalid") === "true") clearGoalError();
  });
}

window.addEventListener("pagehide", () => {
  if (current) stopCall(current);
});

// Back/forward cache: a page restored after leaving mid-call would still look "in call"; its call was
// already stopped on pagehide, so start again from idle.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  if (current) stopCall(current);
  hide(ui.error);
  setState("idle", selected ? "Pick a restaurant, check the goal, then press Call." : "");
});

loadRestaurants();
