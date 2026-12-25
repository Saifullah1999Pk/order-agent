// The talk-to-order widget (spec 015, widget.md). A plain script, no build step; it holds no shop's text and no key.
//
//   <script src="https://OUR-SERVER/shop-files/widget.js"></script>
//   <script>TalkToOrder.start({ shop: "<shop id>", onOrder: async (order) => ({ status: "added" }) });</script>
//
// It adds a "Talk to order" button. Pressing it asks our server for a call (POST /api/livekit/join), joins the call's
// room with the LiveKit client our server serves, and shows what is said. When the customer has clearly agreed, the
// agent asks the page to add the order (LiveKit RPC "order-agent.add_to_cart"); the widget passes it to the site's
// onOrder and answers with what onOrder returned: {status: "added"} or {status: "failed", reason}. An onOrder that
// throws, or answers anything else, is a failure. The agent waits 10 seconds at most.
// Every piece of text from the server or the call goes onto the page with textContent, never as HTML.

(function () {
  "use strict";

  const SCRIPT = document.currentScript;
  const SERVER = SCRIPT ? new URL(SCRIPT.src).origin : location.origin;
  const CLIENT_PATH = "/livekit/vendor/livekit-client.esm.mjs";
  const JOB_ID = "talk_to_order";
  const ADD_TO_CART = "order-agent.add_to_cart";
  const RESULT_TOPIC = "order-agent.call_result";
  const AGENT_JOIN_MS = 20000;

  let options = null;
  let ui = null;
  let call = null; // { room, done, joined, timer }

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function status(text) {
    if (ui) ui.status.textContent = text;
  }

  function line(who, id, text) {
    if (!ui || !text) return;
    let row = ui.lines.querySelector('[data-id="' + CSS.escape(id) + '"]');
    if (!row) {
      row = make("p", "tto-line tto-" + who);
      row.dataset.id = id;
      row.append(make("b", null, who === "you" ? "You: " : "Assistant: "), make("span"));
      ui.lines.append(row);
    }
    row.querySelector("span").textContent = text;
    ui.lines.scrollTop = ui.lines.scrollHeight;
  }

  const STYLE = [
    ".tto{position:fixed;right:20px;bottom:20px;z-index:2147483000;font:15px/1.4 system-ui,sans-serif;color:#1d1d1f}",
    ".tto-button{display:block;margin-left:auto;padding:12px 20px;border:0;border-radius:999px;background:#1a7f37;",
    "color:#fff;font:600 15px system-ui,sans-serif;cursor:pointer;box-shadow:0 4px 14px rgba(0,0,0,.2)}",
    ".tto-button:disabled{opacity:.6;cursor:default}",
    ".tto-panel{width:min(340px,calc(100vw - 40px));margin-bottom:10px;background:#fff;border-radius:12px;",
    "box-shadow:0 8px 30px rgba(0,0,0,.25);overflow:hidden}",
    ".tto-head{display:flex;justify-content:space-between;align-items:center;padding:10px 14px;background:#f2f2f2}",
    ".tto-end{border:1px solid #c0392b;background:#fff;color:#c0392b;border-radius:6px;padding:4px 10px;cursor:pointer}",
    ".tto-status{margin:0;padding:8px 14px;color:#555;font-size:13px}",
    ".tto-lines{max-height:260px;overflow-y:auto;padding:0 14px 12px}",
    ".tto-line{margin:6px 0}.tto-you b{color:#1a5fb4}.tto-agent b{color:#1a7f37}",
  ].join("");

  function build() {
    const style = make("style");
    style.textContent = STYLE;
    document.head.append(style);
    const root = make("div", "tto");
    const button = make("button", "tto-button", "Talk to order");
    button.type = "button";
    const panel = make("div", "tto-panel");
    panel.hidden = true;
    const head = make("div", "tto-head");
    const title = make("strong", null, "Talk to order");
    const end = make("button", "tto-end", "End call");
    end.type = "button";
    head.append(title, end);
    const statusLine = make("p", "tto-status", "");
    statusLine.setAttribute("role", "status");
    const lines = make("div", "tto-lines");
    const audio = make("audio");
    audio.autoplay = true;
    panel.append(head, statusLine, lines, audio);
    root.append(panel, button);
    (options.mount || document.body).append(root);
    button.addEventListener("click", startCall);
    end.addEventListener("click", () => {
      if (call && !call.done) endCall("You ended the call.");
      else panel.hidden = true; // after the call: Close
    });
    return { root, button, panel, status: statusLine, lines, audio, end };
  }

  async function answerOrder(data) {
    let order;
    try {
      order = JSON.parse(data.payload);
    } catch {
      return JSON.stringify({ status: "failed", reason: "the order could not be read" });
    }
    try {
      const answer = await options.onOrder(order);
      if (answer && answer.status === "added") return JSON.stringify({ status: "added" });
      const reason = answer && typeof answer.reason === "string" && answer.reason ? answer.reason : "not added";
      return JSON.stringify({ status: "failed", reason: reason.slice(0, 200) });
    } catch {
      return JSON.stringify({ status: "failed", reason: "the website's cart did not take it" });
    }
  }

  async function requestPass() {
    let response;
    try {
      response = await fetch(SERVER + "/api/livekit/join", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ job_id: JOB_ID, choice_id: options.shop }),
      });
    } catch {
      throw new Error("The ordering assistant cannot be reached. Please try again.");
    }
    let body = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    if (!response.ok) {
      const message = body && typeof body.message === "string" ? body.message : "The call could not be started.";
      throw new Error(message);
    }
    return body;
  }

  function joined(current) {
    if (current.done || current.joined) return;
    current.joined = true;
    clearTimeout(current.timer);
    status("Listening. Say what you would like.");
  }

  async function startCall() {
    if (call && !call.done) return;
    const current = { room: null, done: false, joined: false, timer: null };
    call = current;
    ui.lines.textContent = "";
    ui.panel.hidden = false;
    ui.end.textContent = "End call";
    ui.button.disabled = true;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return endCall("The microphone needs a secure (https) page.", current);
    }
    status("Connecting…");
    let client;
    try {
      client = await import(SERVER + CLIENT_PATH);
    } catch {
      return endCall("The call software could not be loaded.", current);
    }
    let pass;
    try {
      pass = await requestPass();
    } catch (error) {
      return endCall(error.message, current);
    }
    if (current.done) return;
    const { Room, RoomEvent } = client;
    const room = new Room();
    current.room = room;
    room.registerRpcMethod(ADD_TO_CART, answerOrder);
    room.registerTextStreamHandler("lk.transcription", async (reader, participant) => {
      const attributes = (reader.info && reader.info.attributes) || {};
      const id = attributes["lk.segment_id"] || reader.info.id;
      const who = participant && participant.identity === room.localParticipant.identity ? "you" : "agent";
      if (who === "agent") joined(current);
      let text = "";
      try {
        for await (const chunk of reader) {
          text += chunk;
          line(who, id, text);
        }
      } catch {
        // a stream cut by the end of the call keeps what arrived
      }
    });
    room.registerTextStreamHandler(RESULT_TOPIC, async (reader) => {
      try {
        const card = JSON.parse(await reader.readAll());
        if (card && typeof card.title === "string") current.result = card.title;
      } catch {
        // no card: the call's end says enough
      }
    });
    room.on(RoomEvent.TrackSubscribed, (track, _publication, participant) => {
      if (!track || track.kind !== "audio" || (participant && participant.isLocal)) return;
      track.attach(ui.audio);
      ui.audio.play().catch(() => {});
      joined(current);
    });
    room.on(RoomEvent.Disconnected, () => endCall(current.result ? current.result + "." : "The call has ended.", current));
    try {
      await room.connect(pass.url, pass.token);
      if (current.done) return;
      status("Connected. Waiting for the assistant…");
      current.timer = setTimeout(() => {
        if (!current.joined) endCall("The assistant did not join. Please try again.", current);
      }, AGENT_JOIN_MS);
      await room.localParticipant.setMicrophoneEnabled(true, {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      });
    } catch {
      endCall("The call could not connect, or the microphone could not be used.", current);
    }
  }

  function endCall(message, which) {
    const current = which || call;
    if (!current || current.done) return;
    current.done = true;
    clearTimeout(current.timer);
    if (current.room) current.room.disconnect().catch(() => {});
    status(message);
    ui.button.disabled = false;
    ui.button.textContent = "Talk to order again";
    ui.end.textContent = "Close";
  }

  window.TalkToOrder = {
    start(given) {
      if (ui) return;
      if (!given || typeof given.shop !== "string" || typeof given.onOrder !== "function") {
        throw new Error("TalkToOrder.start needs {shop, onOrder}");
      }
      options = given;
      ui = build();
    },
  };
})();
