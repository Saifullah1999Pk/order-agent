// The LiveKit call page (spec 011). A plain ES module, no build step.
// Every piece of text from the server or the call goes onto the page with textContent, never as HTML.
//
// The page knows no job: it renders whatever GET /api/livekit/jobs describes (choices, their details, the fields
// to fill in), so a new job needs no change here. A call: POST /api/livekit/join (the server's own message is
// shown on a 409/400/503), then the vendored LiveKit client joins the one room the pass allows.
// A phone call (spec 012): POST /api/livekit/phone-call with a saved phone's id; the agent phones it and this page
// only watches: it polls how the call is going and reads the transcript and the result card from the room.
// livekit-client 2.26.3 is served by this server from /livekit/vendor/ (no CDN); see vendor/LICENSES.txt.

const CONNECT_TIMEOUT_MS = 30000; // to get the connection up at all
const AGENT_JOIN_TIMEOUT_MS = 20000; // after it is up, for the agent to join
const CANCEL_GRACE_MS = 600; // a double click on Call must not cancel the call it just started

const PHONE_POLL_MS = 1000;
const PHONE_POLL_FAILURES = 10; // in a row, before the page gives up following a phone call
const PHONE_CALL_PATH = "/api/livekit/phone-call";
const PHONE_CALL_KEY = "order-agent.phone-call"; // this tab's phone call, so that a reloaded page finds it again
const PHONE_IDENTITY = "phone"; // the phone in the call's room

const AGENT_STATE = "lk.agent.state";

const AGENT_DID_NOT_JOIN = "The agent did not join the call. Try again in a minute.";
const ENDED_EARLY = "The call ended early";
const READY_TEXT = "Check the details, then press Call.";

const $ = (id) => document.getElementById(id);

const ui = {
  jobHelp: $("job-help"),
  jobs: $("jobs"),
  choices: $("choices"),
  jobsStatus: $("jobs-status"),
  menuSample: $("menu-sample"),
  menuHelp: $("menu-help"),
  menuName: $("menu-name"),
  menuSections: $("menu-sections"),
  menuFacts: $("menu-facts"),
  goalPanel: $("goal-panel"),
  form: $("fields-form"),
  fieldsError: $("fields-error"),
  button: $("call-button"),
  status: $("call-status"),
  phonePanel: $("phone-panel"),
  phoneChoice: $("phone-choice"),
  phoneButton: $("phone-button"),
  error: $("call-error"),
  transcript: $("transcript"),
  transcriptEmpty: $("transcript-empty"),
  result: $("result"),
  audio: $("agent-audio"),
};

let jobs = [];
let job = null; // the selected job
let choice = null; // the selected choice of that job
let inputs = []; // the form's fields: { field, input }
let state = "idle"; // idle | connecting | in-call | ended | error
// The call in progress: { room, timer, done, agentJoined, resultShown }, and for a phone call { phone, callId, cancelled }.
let current = null;
let otherParty = "You"; // who the agent talks to: the person at this page, or the phone's name
let clientModule = null;
let callPressedAt = 0;

// Conversation bubbles: the last one (consecutive lines from one speaker join it), and each segment's line (a
// segment's later streams and chunks update it in place).
let lastBubble = null;
let segments = new Map();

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

function str(value) {
  return typeof value === "string" ? value : "";
}

// ---------- page state ----------

const BUTTON_TEXT = { idle: "Call", ended: "Call", error: "Call", connecting: "Cancel", "in-call": "Hang up" };

function setState(next, statusText) {
  state = next;
  document.body.dataset.state = next;
  const busy = next === "connecting" || next === "in-call";
  ui.button.textContent = BUTTON_TEXT[next];
  ui.button.className = "btn " + (busy ? "btn-hangup" : "btn-call");
  ui.button.disabled = !busy && !choice;
  ui.phoneButton.disabled = busy || !choice;
  ui.phoneChoice.disabled = busy;
  for (const { input } of inputs) input.disabled = busy;
  for (const card of ui.choices.querySelectorAll(".card")) {
    card.querySelector("input").disabled = busy;
    card.classList.toggle("is-disabled", busy);
  }
  for (const input of ui.jobs.querySelectorAll("input")) input.disabled = busy;
  if (statusText !== undefined) ui.status.textContent = statusText;
}

// ---------- jobs, choices and details ----------

async function loadJobs() {
  try {
    const response = await fetch("/api/livekit/jobs", { headers: { Accept: "application/json" } });
    const data = await response.json().catch(() => null);
    if (!response.ok || !Array.isArray(data)) {
      throw new Error(data && typeof data.message === "string" ? data.message : "The page could not be loaded.");
    }
    jobs = data;
  } catch (error) {
    ui.jobsStatus.textContent = (error && error.message) || "The page could not be loaded.";
    setState("error", "Reload the page to try again.");
    return;
  }
  if (jobs.length === 0) {
    ui.jobsStatus.textContent = "Nothing is set up yet.";
    setState("idle", "");
    return;
  }
  renderJobs();
  selectJob(jobs[0]);
  resumePhoneCall();
}

function renderJobs() {
  const legend = ui.jobs.querySelector("legend");
  const options = jobs.map((item) => {
    const label = make("label", "job-option");
    const input = make("input");
    input.type = "radio";
    input.name = "job";
    input.value = str(item.job_id);
    input.addEventListener("change", () => {
      if (input.checked) selectJob(item);
    });
    label.append(input, make("span", null, str(item.title)));
    return label;
  });
  ui.jobs.replaceChildren(legend, ...options);
  ui.jobs.hidden = jobs.length < 2; // one job: nothing to pick
}

function selectJob(next) {
  job = next;
  for (const input of ui.jobs.querySelectorAll("input")) input.checked = input.value === job.job_id;
  ui.jobHelp.textContent = str(job.help) || str(job.title);
  const choices = Array.isArray(job.choices) ? job.choices : [];
  renderChoices(choices);
  renderPhones();
  if (choices.length === 0) {
    choice = null;
    ui.jobsStatus.textContent = "Nothing to pick yet.";
    ui.jobsStatus.hidden = false;
    setState("idle", "");
    return;
  }
  ui.jobsStatus.hidden = true;
  selectChoice(choices[0]);
  setState("idle", READY_TEXT);
}

// The saved phones this job may call, by name; without any, the page has no phone calls.
function renderPhones() {
  const phones = Array.isArray(job.phones) ? job.phones : [];
  ui.phoneChoice.replaceChildren(...phones.map((phone) => {
    const option = make("option", null, str(phone.name));
    option.value = str(phone.id);
    return option;
  }));
  ui.phonePanel.hidden = phones.length === 0;
}

function renderChoices(choices) {
  const legend = ui.choices.querySelector("legend");
  const cards = choices.map((item) => {
    const card = make("label", "card");
    const input = make("input");
    input.type = "radio";
    input.name = "choice";
    input.value = str(item.id);
    input.addEventListener("change", () => {
      if (input.checked) selectChoice(item);
    });
    card.append(input, make("span", "card-name", str(item.name)), make("span", "card-cuisine", str(item.subtitle)));
    if (str(item.label)) card.append(make("span", "badge", "Sample"));
    return card;
  });
  ui.choices.replaceChildren(legend, ...cards);
}

function selectChoice(next) {
  choice = next;
  for (const card of ui.choices.querySelectorAll(".card")) {
    const input = card.querySelector("input");
    input.checked = input.value === choice.id;
    card.classList.toggle("is-selected", input.checked);
  }
  renderDetails(choice);
  renderFields();
  clearFieldsError();
  if (state !== "connecting" && state !== "in-call") {
    ui.button.disabled = false;
    ui.phoneButton.disabled = false;
  }
}

function renderDetails(item) {
  if (str(item.label)) show(ui.menuSample, item.label);
  else hide(ui.menuSample);
  ui.menuHelp.textContent = "Read from this when the agent asks.";
  ui.menuName.textContent = [str(item.name), str(item.subtitle)].filter((s) => s).join(" · ");

  const sections = (Array.isArray(item.sections) ? item.sections : []).map((section) => {
    const block = make("div", "menu-section");
    const list = make("ul", "menu-items");
    for (const entry of Array.isArray(section.items) ? section.items : []) {
      const row = make("li");
      row.append(make("span", "item-name", str(entry.name)), make("span", "price", rupees(entry.price_pkr)));
      list.append(row);
    }
    block.append(make("h3", null, str(section.name)), list);
    return block;
  });
  ui.menuSections.replaceChildren(...sections);

  const facts = Array.isArray(item.facts) ? item.facts : [];
  ui.menuFacts.replaceChildren(...facts.flatMap((fact) => [make("dt", null, str(fact.label)), make("dd", null, str(fact.value))]));
}

// ---------- the job's fields ----------

// One input per field the job declares; the field's type picks the input ("text", "number", "list", "time";
// anything else is shown as text). Defaults come from the job's defaults for the selected choice.
function renderFields() {
  const fields = Array.isArray(job.fields) ? job.fields : [];
  const defaults = (job.defaults && choice && job.defaults[choice.id]) || {};
  inputs = fields.map((field, index) => {
    const id = "field-" + index;
    const wrap = make("div", "field");
    const label = make("label", null, str(field.label) || str(field.name));
    label.htmlFor = id;
    const type = field.type;
    let input;
    if (type === "text" && Number(field.max) > 120) {
      input = make("textarea");
      input.rows = 2;
    } else {
      input = make("input");
      input.type = type === "number" ? "number" : type === "time" ? "time" : "text";
      input.autocomplete = "off";
    }
    input.id = id;
    input.name = str(field.name);
    if (type === "number") {
      input.inputMode = "decimal";
      input.min = "1";
      input.step = "any";
      if (field.max) input.max = String(field.max);
    }
    if (type === "text" && field.max) input.maxLength = Number(field.max);
    if (type === "list") label.append(make("span", "hint-inline", " (optional, separate with commas)"));
    const value = defaults[field.name];
    input.value = Array.isArray(value) ? value.join(", ") : value === undefined || value === null ? "" : String(value);
    input.addEventListener("input", () => {
      if (input.getAttribute("aria-invalid") === "true") clearFieldsError();
    });
    wrap.append(label, input);
    return { field, input, wrap };
  });
  ui.form.replaceChildren(...inputs.map((entry) => entry.wrap));
  ui.goalPanel.hidden = inputs.length === 0;
}

function clearFieldsError() {
  hide(ui.fieldsError);
  for (const { input } of inputs) input.removeAttribute("aria-invalid");
}

// The fields as the server expects them, checked against the limits the server gave; { fields } or { error, input }.
function readFields() {
  const out = {};
  for (const { field, input } of inputs) {
    const name = str(field.name);
    const label = str(field.label) || name;
    const raw = input.value.trim();
    if (field.type === "list") {
      const items = raw.split(",").map((s) => s.trim()).filter((s) => s !== "");
      if (field.max_items && items.length > field.max_items) {
        return { error: label + ": at most " + field.max_items + " entries.", input };
      }
      if (field.max_length && items.some((s) => s.length > field.max_length)) {
        return { error: label + ": each entry can be at most " + field.max_length + " characters.", input };
      }
      out[name] = items;
    } else if (field.type === "number") {
      const value = Number(raw);
      if (!raw || !Number.isFinite(value) || value <= 0) return { error: label + " must be a number above 0.", input };
      if (field.max && value > field.max) return { error: label + " can be at most " + field.max + ".", input };
      out[name] = raw;
    } else if (field.type === "time") {
      const time = raw.slice(0, 5);
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) return { error: "Pick a time for " + label + ".", input };
      out[name] = time;
    } else {
      if (!raw) return { error: label + " is needed.", input };
      if (field.max && raw.length > field.max) return { error: label + ": at most " + field.max + " characters.", input };
      out[name] = raw;
    }
  }
  return { fields: out };
}

// ---------- conversation ----------

function resetConversation() {
  lastBubble = null;
  segments = new Map();
  ui.transcript.replaceChildren(ui.transcriptEmpty);
  ui.transcriptEmpty.hidden = false;
  ui.result.replaceChildren(); // stays in the tree (empty) so the live region announces the card
  ui.result.className = "result";
}

function newBubble(role) {
  const node = make("div", "bubble " + role);
  const text = make("span", "bubble-text");
  node.append(make("span", "bubble-who", role === "agent" ? "Agent" : otherParty), text);
  ui.transcriptEmpty.hidden = true;
  ui.transcript.append(node);
  lastBubble = { role, node, text, count: 0 };
  return lastBubble;
}

// One line per transcription segment; a segment's later text replaces its line (a caller's interim text, then
// the final one; the agent's text as it streams in).
function setLine(role, segmentId, text, final) {
  const line = typeof text === "string" ? text.trim() : "";
  const nearBottom = ui.transcript.scrollHeight - ui.transcript.scrollTop - ui.transcript.clientHeight < 60;
  let known = segmentId ? segments.get(segmentId) : undefined;
  if (!known) {
    if (!line) return;
    const bubble = lastBubble && lastBubble.role === role ? lastBubble : newBubble(role);
    const span = make("span", "bubble-part");
    bubble.text.append(span);
    known = { span, first: bubble.count === 0 };
    bubble.count += 1;
    if (segmentId) segments.set(segmentId, known);
  }
  const shown = (known.first ? "" : " ") + line;
  if (known.span.textContent !== shown) known.span.textContent = shown;
  known.span.classList.toggle("is-interim", !final);
  if (nearBottom) ui.transcript.scrollTop = ui.transcript.scrollHeight;
}

async function readTranscription(call, reader, participantInfo) {
  const attributes = (reader.info && reader.info.attributes) || {};
  const segmentId = attributes["lk.segment_id"] || reader.info.id;
  const final = attributes["lk.transcription_final"] === "true";
  const caller = call.phone ? PHONE_IDENTITY : call.room && call.room.localParticipant.identity;
  const local = Boolean(caller && participantInfo && participantInfo.identity === caller);
  const role = local ? "caller" : "agent";
  let text = "";
  try {
    for await (const chunk of reader) {
      if (!isLive(call)) return;
      text += chunk;
      setLine(role, segmentId, text, false);
    }
  } catch {
    // a stream cut by the end of the call keeps what arrived
  }
  if (isLive(call) || call.resultShown) setLine(role, segmentId, text, final || !local);
}

// ---------- result card ----------

function showResult(data) {
  const outcome = str(data.outcome);
  const parts = [make("h3", null, str(data.title) || (outcome === "call_dropped" ? ENDED_EARLY : "The call finished"))];
  if (str(data.reason).trim()) parts.push(make("p", "muted", data.reason));

  const lines = Array.isArray(data.lines) ? data.lines : [];
  if (lines.length > 0) {
    const list = make("ul", "result-items");
    for (const line of lines) {
      const row = make("li");
      row.append(make("span", null, str(line.text)), make("span", "price", rupees(line.amount_pkr)));
      list.append(row);
    }
    parts.push(list);
  }
  const summary = Array.isArray(data.summary) ? data.summary : [];
  if (summary.length > 0) {
    const list = make("dl", "result-summary");
    for (const entry of summary) list.append(make("dt", null, str(entry.label)), make("dd", null, str(entry.value)));
    parts.push(list);
  }
  ui.result.replaceChildren(...parts);
  ui.result.className = "result" + (outcome === "ordered" || outcome === "answered" ? " ordered" : "");
}

function showEndedEarly() {
  ui.result.replaceChildren(make("h3", null, ENDED_EARLY));
  ui.result.className = "result";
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
  if (!clientModule) clientModule = await import("/livekit/vendor/livekit-client.esm.mjs?v=2.26.3");
  return clientModule;
}

// The form's fields, or null with the problem shown; clears what the last call left on the page.
function fieldsForCall() {
  hide(ui.error);
  const read = readFields();
  if (read.error) {
    show(ui.fieldsError, read.error);
    read.input.setAttribute("aria-invalid", "true");
    read.input.focus();
    return null;
  }
  clearFieldsError();
  resetConversation();
  return read.fields;
}

// POST a call request; the pass { url, token, room, call_id } or an Error with the server's own message.
async function requestPass(path, fields, extra) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ job_id: job.job_id, choice_id: choice.id, fields, ...extra }),
    });
  } catch {
    throw new Error("The server could not be reached. Check your connection and try again.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const message = data && typeof data.message === "string" ? data.message : "";
    throw new Error(message || "The call could not start (error " + response.status + ").");
  }
  if (!data || !str(data.url) || !str(data.token)) throw new Error("The server did not start a call. Please try again.");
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
  if (call.room) call.room.disconnect().catch(() => {});
  ui.audio.srcObject = null;
}

function fail(call, text) {
  if (!isLive(call)) return;
  stopCall(call);
  setState("error", "The call did not go through.");
  show(ui.error, text);
}

function finish(call, statusText) {
  if (!isLive(call)) return;
  stopCall(call);
  setState("ended", statusText);
}

function hangUp() {
  const call = current;
  if (!call) {
    setState("idle", READY_TEXT);
    return;
  }
  if (call.phone) return cancelPhoneCall(call);
  const wasInCall = state === "in-call";
  stopCall(call);
  setState(wasInCall ? "ended" : "idle", wasInCall ? "You hung up. Press Call to try again." : "Call cancelled.");
}

function agentJoined(call, participant) {
  if (call.phone || !isLive(call) || call.agentJoined || !participant || participant.isLocal) return;
  const value = participant.attributes ? participant.attributes[AGENT_STATE] : undefined;
  if (!value || value === "initializing") return;
  call.agentJoined = true;
  clearTimeout(call.timer);
  setState("in-call", "On the call. Answer the agent.");
}

function makeRoom(client, call) {
  const { Room, RoomEvent } = client;
  const room = new Room();

  room.registerTextStreamHandler("lk.transcription", (reader, participantInfo) => {
    if (isLive(call)) readTranscription(call, reader, participantInfo);
  });

  // The result card; it may arrive just before the call closes.
  room.registerTextStreamHandler("order-agent.call_result", async (reader) => {
    let data = null;
    try {
      data = JSON.parse(await reader.readAll());
    } catch {
      return;
    }
    if (call.done || !data || data.type !== "call_result") return;
    call.resultShown = true;
    showResult(data);
  });

  room.on(RoomEvent.ParticipantAttributesChanged, (_changed, participant) => agentJoined(call, participant));

  if (call.phone) return room; // the server says how a phone call is going, and the page plays no audio

  room.on(RoomEvent.TrackSubscribed, (track, _publication, participant) => {
    if (!isLive(call) || !track || track.kind !== "audio" || (participant && participant.isLocal)) return;
    track.attach(ui.audio);
    ui.audio.play().catch(() => {});
  });

  room.on(RoomEvent.Disconnected, () => {
    if (!isLive(call)) return;
    if (state === "in-call") {
      if (!call.resultShown) showEndedEarly();
      finish(call, "The call has ended. Press Call to try again.");
    } else {
      fail(call, "The call could not connect. Please try again.");
    }
  });

  return room;
}

async function startCall() {
  if (!job || !choice || state === "connecting" || state === "in-call") return;
  const fields = fieldsForCall();
  if (!fields) return;
  otherParty = "You";
  ui.transcriptEmpty.textContent = "What you and the agent say will appear here.";

  const call = { room: null, timer: null, done: false, agentJoined: false, resultShown: false };
  current = call;
  setState("connecting", "Checking your microphone…");

  const micProblem = await checkMicrophone();
  if (!isLive(call)) return;
  if (micProblem) return fail(call, micProblem);

  ui.status.textContent = "Connecting…";
  let client;
  try {
    client = await loadClient();
  } catch {
    return fail(call, "The call software could not be loaded. Reload the page and try again.");
  }
  if (!isLive(call)) return;

  let pass;
  try {
    pass = await requestPass("/api/livekit/join", fields);
  } catch (error) {
    return fail(call, error.message);
  }
  if (!isLive(call)) return;

  try {
    call.room = makeRoom(client, call);
  } catch {
    return fail(call, "The call could not be set up in this browser.");
  }
  armTimer(call, CONNECT_TIMEOUT_MS, "The call could not connect. Please try again.");
  try {
    await call.room.connect(pass.url, pass.token);
  } catch {
    return fail(call, "The call could not connect. Please try again.");
  }
  if (!isLive(call)) return;

  ui.status.textContent = "Connected. Waiting for the agent to join…";
  armTimer(call, AGENT_JOIN_TIMEOUT_MS, AGENT_DID_NOT_JOIN);
  for (const participant of call.room.remoteParticipants.values()) agentJoined(call, participant);

  try {
    // Browser-side noise and echo handling (research R14): free, and works with any LiveKit server.
    await call.room.localParticipant.setMicrophoneEnabled(true, {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    });
  } catch {
    fail(call, "The microphone could not be used.");
  }
}

// ---------- a phone call ----------

const RESULT_TEXTS = {
  busy: (name) => name + " was busy",
  no_answer: (name) => name + " did not answer",
  declined: (name) => name + " declined the call",
  voicemail: () => "A voicemail answered. The agent left no message",
  fault: () => "The phone call failed. Phone calls may be unavailable right now; calls in the browser still work",
  cancelled: () => "You stopped the call",
};
const ENDING_TEXTS = {
  silence: "Nobody spoke on the line, so the agent hung up",
  time_limit: "The call reached its time limit",
  dropped: ENDED_EARLY,
};

function resultText(view) {
  const text = RESULT_TEXTS[view.result];
  return text ? text(str(view.phone)) : ENDING_TEXTS[view.how_ended] || "The call has ended";
}

function attemptText(attempt, view) {
  return " (attempt " + attempt + " of " + view.attempts + ")…";
}

function showPhoneStep(call, view) {
  const name = str(view.phone);
  if (view.step === "finished") {
    const text = resultText(view);
    forgetPhoneCall();
    if (!call.resultShown) {
      ui.result.replaceChildren(make("h3", null, text));
      ui.result.className = "result";
    }
    finish(call, text + ".");
  } else if (call.cancelled) {
    setState("connecting", "Stopping the call…");
  } else if (view.step === "ending") {
    setState("connecting", resultText(view) + ". Hanging up…"); // the next call can start once the line is down
  } else if (view.step === "answered") {
    setState("in-call", "On the phone with " + name + ".");
  } else if (view.step === "waiting_retry") {
    setState("connecting", resultText(view) + ". Calling again shortly" + attemptText(view.attempt + 1, view));
  } else if (view.step === "ringing") {
    setState("connecting", name + " is ringing" + attemptText(view.attempt, view));
  } else if (view.step === "dialling") {
    setState("connecting", "Calling " + name + attemptText(view.attempt, view));
  } else {
    setState("connecting", "Getting ready to call " + name + "…");
  }
}

function rememberPhoneCall(call) {
  try {
    sessionStorage.setItem(PHONE_CALL_KEY, JSON.stringify({ callId: call.callId, name: otherParty }));
  } catch {
    // no storage: a reloaded page cannot find the call, nothing else changes
  }
}

function forgetPhoneCall() {
  try {
    sessionStorage.removeItem(PHONE_CALL_KEY);
  } catch {
    // as above
  }
}

// After a reload: the phone call this tab started goes on, so show it again and let it be cancelled. What was said
// meanwhile is not shown: the pass for the room has run out.
async function resumePhoneCall() {
  let saved = null;
  try {
    saved = JSON.parse(sessionStorage.getItem(PHONE_CALL_KEY));
  } catch {
    return;
  }
  if (!saved || !str(saved.callId) || current) return;
  const call = newPhoneCall({ name: str(saved.name) }, saved.callId);
  let view;
  try {
    view = await phoneView(call);
  } catch (error) {
    if (!isLive(call)) return;
    if (error.message === "error 404") { // the server does not know it any more
      current = null;
      return forgetPhoneCall();
    }
    return followPhoneCall(call); // not reached this time: keep asking
  }
  if (!isLive(call)) return;
  if (view.step === "finished") {
    current = null;
    return forgetPhoneCall();
  }
  ui.transcriptEmpty.textContent = "The page was reloaded: the conversation can't be shown, but the call goes on.";
  showPhoneStep(call, view);
  followPhoneCall(call);
}

function newPhoneCall(phone, callId) {
  otherParty = str(phone.name);
  current = { room: null, timer: null, done: false, resultShown: false, phone, callId, cancelled: false };
  return current;
}

async function phoneView(call, options) {
  const response = await fetch(PHONE_CALL_PATH + "/" + call.callId, { headers: { Accept: "application/json" }, ...options });
  if (!response.ok) throw new Error("error " + response.status);
  return response.json();
}

// Asks the server how the call is going until it is over.
async function followPhoneCall(call) {
  let failures = 0;
  while (isLive(call)) {
    try {
      const view = await phoneView(call);
      if (!isLive(call)) return;
      failures = 0;
      showPhoneStep(call, view);
    } catch {
      failures += 1;
      if (failures >= PHONE_POLL_FAILURES) {
        return fail(call, "The page lost contact with the server. The phone call may still be going on.");
      }
    }
    await new Promise((done) => setTimeout(done, PHONE_POLL_MS));
  }
}

// Joins the call's room unseen and silent, for the transcript and the result card. The call goes on without it.
async function watchPhoneCall(call, pass) {
  try {
    const client = await loadClient();
    if (!isLive(call)) return;
    call.room = makeRoom(client, call);
    await call.room.connect(pass.url, pass.token, { autoSubscribe: false });
  } catch {
    if (isLive(call)) ui.transcriptEmpty.textContent = "The conversation can't be shown here, but the call goes on.";
  }
}

async function cancelPhoneCall(call) {
  if (call.cancelled && call.callId === null) return;
  call.cancelled = true;
  ui.status.textContent = "Stopping the call…";
  if (call.callId === null) return; // startPhoneCall cancels it as soon as it knows the call
  try {
    const view = await phoneView(call, { method: "DELETE" });
    if (isLive(call)) showPhoneStep(call, view);
  } catch {
    if (!isLive(call)) return;
    call.cancelled = false;
    show(ui.error, "The call could not be stopped. Try again.");
  }
}

async function startPhoneCall() {
  if (!job || !choice || state === "connecting" || state === "in-call") return;
  const phone = (job.phones || []).find((item) => item.id === ui.phoneChoice.value);
  if (!phone) return;
  const fields = fieldsForCall();
  if (!fields) return;
  const call = newPhoneCall(phone, null);
  ui.transcriptEmpty.textContent = "What " + otherParty + " and the agent say will appear here.";
  setState("connecting", "Getting ready to call " + otherParty + "…");
  let pass;
  try {
    pass = await requestPass("/api/livekit/phone-call", fields, { phone_id: phone.id });
  } catch (error) {
    return fail(call, error.message);
  }
  call.callId = str(pass.call_id);
  rememberPhoneCall(call);
  if (!isLive(call)) return;
  if (call.cancelled) cancelPhoneCall(call);
  else watchPhoneCall(call, pass);
  followPhoneCall(call);
}

// ---------- wiring ----------

ui.phoneButton.addEventListener("click", () => {
  callPressedAt = Date.now();
  startPhoneCall();
});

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

window.addEventListener("pagehide", () => {
  if (current) stopCall(current);
});

// Back/forward cache: a page restored after leaving mid-call would still look "in call"; its call was already
// stopped on pagehide, so start again from idle.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  if (current) stopCall(current);
  hide(ui.error);
  setState("idle", choice ? READY_TEXT : "");
  resumePhoneCall();
});

loadJobs();
