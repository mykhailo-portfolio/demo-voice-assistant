// The demo page: microphone to the server, the agent's voice back, the CRM screen,
// subtitles and the list of actions. The protocol is described in app/demo.py.

const $ = (id) => document.getElementById(id);
const OUT_RATE = 24000;      // the agent's voice

let session = null;          // everything that belongs to the running session
let seen = false;            // the CRM screen has been shown: keep it after the session
let ran = false;             // a session has been tried: offer to start again
let linkCode = "";           // the access code that came with the link

// A link may carry the access code after "#" (/#code=...): the part after "#" never
// leaves the browser, so the code is not in any server or proxy log. Take it, then
// clear the address bar. It is remembered for this tab only, so that a reload does
// not lose it.
function forgetCode() {
  linkCode = "";
  try {
    sessionStorage.removeItem("code");
  } catch {
    // storage switched off: nothing was kept
  }
}

function codeFromLink() {
  const code = new URLSearchParams(location.hash.slice(1)).get("code");
  if (code !== null) {
    history.replaceState(null, "", location.pathname + location.search);
  }
  try {
    if (code) sessionStorage.setItem("code", code);
    return code || sessionStorage.getItem("code") || "";
  } catch {                  // storage switched off
    return code || "";
  }
}

function setMessage(text, error = false) {
  $("message").textContent = text;
  $("message").className = error ? "error" : "";
}

function setStatus() {
  const s = session;
  let state = "idle", text = "Not started";
  if (s) {
    if (!s.ready) [state, text] = ["working", "Starting…"];
    else if (s.holding) [state, text] = ["working", "Saving…"];
    else if (s.tools > 0) [state, text] = ["working", "Working in the CRM"];
    else if (s.speaking) [state, text] = ["speaking", "Speaking"];
    else if (s.listening) [state, text] = ["listening", "Listening"];
    else [state, text] = ["idle", "Voice is off"];
  }
  $("status").dataset.state = state;
  $("status").textContent = text;
  $("screen").hidden = !seen;
  $("placeholder").hidden = seen;
  $("again").hidden = Boolean(s) || !ran || overlayOpen();
  $("voice").disabled = !(s && s.ready);
  $("end").disabled = !s;
  $("voice").textContent = s && s.ready && !s.listening ? "Start voice" : "Stop voice";
}

// The onboarding over the blurred screen: before the first session, on "?" and when
// something went wrong. Our own panels stay clear, each with a note of what it is.
const overlayOpen = () => !$("overlay").hidden;

function showOverlay(problem = "") {
  $("problem").textContent = problem;
  $("problem").hidden = !problem;
  $("code-field").hidden = Boolean(session) || Boolean(linkCode);
  $("go").textContent = session ? "Got it" : problem && ran ? "Start again" : "Got it — start talking";
  $("overlay").hidden = false;
  document.body.classList.add("onboarding");
  $("readback").hidden = false;                       // its place, even with nothing to check yet
  setStatus();
}

function hideOverlay() {
  $("overlay").hidden = true;
  document.body.classList.remove("onboarding");
  $("readback").hidden = !$("readback").querySelector("dl").children.length;
  setStatus();
}

function addLine(list, element) {
  const follow = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.appendChild(element);
  if (follow) list.scrollTop = list.scrollHeight;
}

function span(text, className) {
  const element = document.createElement("span");
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

// Subtitles arrive in pieces: they grow the last line while the speaker is the same.
function subtitle(who, key, text) {
  const list = $("talk");
  let line = list.lastElementChild;
  if (!line || line.dataset.key !== key) {
    line = document.createElement("li");
    line.className = who;
    line.dataset.key = key;
    const name = document.createElement("b");
    name.textContent = who === "user" ? "You" : "Agent";
    line.append(name, span(""));
    addLine(list, line);
  }
  line.lastElementChild.textContent += text;
  list.scrollTop = list.scrollHeight;
}

function action(record) {
  const line = document.createElement("li");
  const outcome = record.ok ? "ok" : record.refused ? "refused" : "failed";
  line.append(span(record.name, "name"), " ", span(outcome, outcome), " ",
              span(`${(record.ms / 1000).toFixed(1)} s`, "detail"));
  const args = record.args && Object.keys(record.args).length ? JSON.stringify(record.args) : "";
  for (const detail of [args, record.ok ? "" : record.error]) {
    if (!detail) continue;
    const block = document.createElement("div");
    block.className = "detail";
    block.textContent = detail;
    line.append(block);
  }
  addLine($("actions"), line);
}

const LABELS = { salutation: "Salutation", name: "Name", firstName: "First name", lastName: "Last name",
                 email: "Email", phone: "Phone", phoneType: "Phone type", account: "Account", street: "Street",
                 city: "City", state: "State", postalCode: "Postal code", country: "Country", birthday: "Birthday",
                 description: "Description", assignedUser: "Assigned user", teams: "Teams" };

// What the agent read back: the exact values, names letter by letter.
function readback(card) {
  $("readback").hidden = !card && !overlayOpen();
  const list = $("readback").querySelector("dl");
  list.replaceChildren();
  if (!card) return;
  for (const [field, value] of Object.entries(card.values)) {
    const term = document.createElement("dt");
    term.textContent = LABELS[field] ?? field;
    const description = document.createElement("dd");
    description.textContent = value || "(removed)";
    const names = field === "name" ? Object.values(card.spelled) : [card.spelled[field]];
    for (const spelled of names.filter(Boolean)) description.append(span(spelled, "spelled"));
    list.append(term, description);
  }
}

// Why voice cannot work on this page at all, or null.
function unsupported() {
  if (!window.isSecureContext) return "The microphone works only over HTTPS: open the https:// address.";
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
    return "This browser can't run the voice. Open the link in a current Chrome, Edge, Firefox or Safari.";
  }
  return null;
}

const MICROPHONE_PROBLEMS = {
  NotAllowedError: "The microphone is blocked. Allow it for this page (the icon in the address bar, or your " +
                   "system's privacy settings), then press Start again.",
  NotFoundError: "No microphone was found. Connect one, then press Start again.",
  NotReadableError: "The microphone did not start: another app may be using it. Close that app, then press Start again.",
};

async function openAudio(s) {
  // made at once, while the click still counts: some browsers start no sound otherwise
  s.input = new AudioContext();
  s.output = new AudioContext({ sampleRate: OUT_RATE });
  s.stream = await navigator.mediaDevices.getUserMedia(
    { audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
  s.stream.getAudioTracks()[0].onended = () => {
    if (session === s) setMessage("The microphone was disconnected. Reconnect it, press End and start again.", true);
  };
  await Promise.all([s.input, s.output].map(async (context) => {
    await context.audioWorklet.addModule("/static/audio-worklets.js");
    await context.resume();
  }));
  const capture = new AudioWorkletNode(s.input, "capture");
  capture.port.onmessage = ({ data }) => {
    if (s.listening && s.socket?.readyState === WebSocket.OPEN) s.socket.send(data);
  };
  const mute = new GainNode(s.input, { gain: 0 });          // keeps the node running, plays nothing
  s.input.createMediaStreamSource(s.stream).connect(capture).connect(mute).connect(s.input.destination);
  s.player = new AudioWorkletNode(s.output, "player", { numberOfInputs: 0, outputChannelCount: [1] });
  s.player.port.onmessage = ({ data }) => {
    if (data.type === "playing") {
      s.speaking = data.on;
      setStatus();
    } else {
      send(s, data);                                         // "played": how much was heard
    }
  };
  s.player.connect(s.output.destination);
}

function send(s, message) {
  if (s.socket?.readyState === WebSocket.OPEN) s.socket.send(JSON.stringify(message));
}

function onMessage(s, { data }) {
  if (typeof data !== "string") {                            // the agent's voice
    const pcm = new Int16Array(data);
    const samples = Float32Array.from(pcm, (v) => v / 32768);
    s.player.port.postMessage({ type: "audio", samples }, [samples.buffer]);
    return;
  }
  const m = JSON.parse(data);
  if (m.type === "frame") {
    $("screen").src = `data:image/jpeg;base64,${m.data}`;
    seen = true;
  }
  else if (m.type === "status") setMessage(m.text);
  else if (m.type === "ready") {
    s.ready = true;
    s.listening = true;
    s.since = Date.now();
    s.timer = setInterval(() => {
      const seconds = Math.floor((Date.now() - s.since) / 1000);
      $("timer").textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
    }, 500);
    setMessage("Say something, for example “What can I do here?” The screen is the agent's browser: watch it.");
  } else if (m.type === "response") {
    s.answer = m.id;
    s.player.port.postMessage({ type: "answer", id: m.id });
  } else if (m.type === "agent_text") subtitle("agent", `agent-${s.answer}`, m.text);
  else if (m.type === "user_text") subtitle("user", `user-${m.turn}`, m.text);
  else if (m.type === "flush") s.player.port.postMessage({ type: "flush" });
  else if (m.type === "tool_start") s.tools += 1;
  else if (m.type === "readback") readback(m.card);
  else if (m.type === "holding") s.holding = m.on;
  else if (m.type === "tool") {
    s.tools = Math.max(0, s.tools - 1);
    action(m.record);
  } else if (m.type === "note") setMessage(m.text);
  else if (m.type === "closed") return finish(s, m.reason, !m.by_user);
  setStatus();
}

// The session is over. A failure is explained in the overlay; after "End" the last
// screen stays, to look at what was saved.
function finish(s, reason, failed = false) {
  if (session !== s) return;
  session = null;
  clearInterval(s.timer);
  s.stream?.getTracks().forEach((track) => track.stop());
  s.input?.close();
  s.output?.close();
  s.socket?.close();
  if (failed) {
    setMessage("");
    showOverlay(reason);
  } else {
    setMessage(reason);
    setStatus();
  }
}

async function start() {
  if (session) return;
  const code = linkCode || $("code").value.trim();
  if (!code) return showOverlay("Enter the access code.");
  const problem = unsupported();
  if (problem) return showOverlay(problem);
  const s = session = { ready: false, listening: false, speaking: false, tools: 0, answer: 0 };
  ran = true;
  seen = false;
  readback(null);
  $("talk").replaceChildren();
  $("actions").replaceChildren();
  $("timer").textContent = "";
  setMessage("Allow the microphone…");
  hideOverlay();
  try {
    await openAudio(s);                    // before the code: a refused microphone costs no session
  } catch (e) {
    return finish(s, MICROPHONE_PROBLEMS[e.name] ??
                     `The microphone could not be started (${e.name}). Try another browser.`, true);
  }
  let reply;
  try {
    const response = await fetch("/session", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }) });
    reply = await response.json();
    if (!response.ok) {
      if (response.status === 401) forgetCode();       // ask for another one
      return finish(s, reply.error, true);
    }
  } catch {
    return finish(s, "The server did not answer. Check your connection and try again.", true);
  }
  if (session !== s) return;
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  s.socket = new WebSocket(`${scheme}://${location.host}/ws?token=${encodeURIComponent(reply.token)}`);
  s.socket.binaryType = "arraybuffer";
  s.socket.onmessage = (event) => onMessage(s, event);
  s.socket.onclose = () => finish(
    s, s.ready ? "The connection was lost." : "The session could not be opened. Try again.", true);
}

$("onboard").addEventListener("submit", (event) => {
  event.preventDefault();
  if (session) hideOverlay();
  else start();                            // this click is what lets the browser use sound
});

$("again").addEventListener("click", () => start());
$("help").addEventListener("click", () => (overlayOpen() && session ? hideOverlay() : showOverlay()));

$("voice").addEventListener("click", () => {
  const s = session;
  if (!s) return;
  s.listening = !s.listening;
  send(s, { type: "mic", on: s.listening });
  setStatus();
});

$("end").addEventListener("click", () => {
  const s = session;
  if (!s) return;
  if (s.socket?.readyState === WebSocket.OPEN) send(s, { type: "end" });   // the server answers "closed"
  else finish(s, "Cancelled.");
});

linkCode = codeFromLink();
showOverlay();
