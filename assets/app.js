// INTERCOM web UI: talks to python/main.py over REST + Socket.IO.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
// Slot names (Settings → Slots, python/slotnames.py): "icon" = where the module sits on
// the case (a 2x2 of small boards, its own filled) + the button's letter; "letters" = 1A … 4C;
// "numbers" = 1 … 12. Text that can't hold a drawing (menus) uses 1A … 4C.
const slotStyle = () => (state && state.slot_names) || "icon";
const slotName = (i) => slotStyle() === "numbers" ? String(i + 1) : `${Math.floor(i / 3) + 1}${"ABC"[i % 3]}`;
function modulePips(module) {
  const boards = [0, 1, 2, 3].map((k) => {
    const x = 1 + (k % 2) * 11, y = 2 + Math.floor(k / 2) * 7;
    return k === module
      ? `<rect x="${x}" y="${y}" width="9" height="5" rx="1.3" fill="currentColor"/>`
      : `<rect x="${x + 0.6}" y="${y + 0.6}" width="7.8" height="3.8" rx="1" fill="none" stroke="currentColor" stroke-width="1.2"/>`;
  }).join("");
  return `<svg class="pips" width="22" height="16" viewBox="0 0 22 16" aria-hidden="true">${boards}</svg>`;
}
// the slot's name as HTML: the module icon + letter where it can be drawn (4 modules), else text
const slotLabel = (i) => slotStyle() === "icon" && Math.floor(i / 3) < 4
  ? `<span class="slot-name" title="slot ${slotName(i)}">${modulePips(Math.floor(i / 3))}${"ABC"[i % 3]}</span>`
  : `<span class="slot-name">${slotName(i)}</span>`;
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let state = null;
let settings = null;
let open = null; // memo id in the detail panel
const LED = ["", "on", "rec", "proc", "play", "alarm", "print", "next", "on"];
const STATE_WORD = ["empty", "", "recording", "thinking", "playing", "reminder!", "printing", "next", ""];

async function api(method, path, body) {
  const r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
}

function banner(text, err = false) {
  const b = $("#banner");
  b.hidden = !text;
  b.textContent = text || "";
  b.classList.toggle("err", err);
}

// --- live -------------------------------------------------------------------
const socket = io({ transports: ["websocket", "polling"] });
socket.on("connect", () => { $("#conn").classList.remove("off"); syncTime(); });
socket.on("disconnect", () => $("#conn").classList.add("off"));
socket.on("state", (s) => { state = s; render(); });
socket.on("levels", renderLevels);

async function syncTime() {
  try {
    await api("POST", "/api/time", { epoch_ms: Date.now(), tz: Intl.DateTimeFormat().resolvedOptions().timeZone });
  } catch (e) { /* older app */ }
}

async function refresh() {
  try { state = await api("GET", "/api/state"); render(); } catch (e) { banner("Can't reach the device: " + e.message, true); }
}

function renderLevels(l) {
  const pct = Math.max(0, Math.min(1, l.proximity)) * 100;
  $("#meter-fill").style.width = pct + "%";
  $("#meter").classList.toggle("rec", l.state === "recording");
  const words = { idle: "listening", armed: "closer...", recording: `recording ${l.seconds.toFixed(0)} s`, muted: "speaker busy", off: "mic muted" };
  $("#meter-state").textContent = l.activity || words[l.state] || l.state;  // what the device is doing, as the Pixels show it
  $("#meter-db").textContent = l.state === "off" && state && !state.mic.listening ? "mic muted · nothing heard or kept"
    : `${l.db.toFixed(0)} dB · room ${l.floor.toFixed(0)} · trigger ${l.trigger.toFixed(0)}`;
  $("#onair").classList.toggle("on", l.state === "recording");
  renderPixels(l.pixels);
}

function renderPixels(hex) {
  const box = $("#pixels");
  box.hidden = !hex;
  if (!hex) return;
  if (box.children.length !== 8) box.innerHTML = "<i></i>".repeat(8);
  for (let i = 0; i < 8; i++) {
    const [r, g, b] = [0, 2, 4].map((k) => parseInt(hex.substr(i * 6 + k, 2), 16));
    const lit = Math.max(r, g, b);
    box.children[i].style.background = lit ? `rgb(${r},${g},${b})` : "";
    box.children[i].style.boxShadow = lit > 40 ? `0 0 8px rgb(${r},${g},${b})` : "";
  }
}

// --- slots ------------------------------------------------------------------
function memoText(m) {
  const n = m.note || {};
  if (n.items && n.items.length) return n.items.join(" · ");
  return n.body || m.transcript || (m.status !== "ready" ? m.status + "..." : "");
}

function render() {
  if (!state) return;
  const c = state.clock;
  $("#clock").textContent = c.now.slice(11, 16);
  const t = state.topology;
  $("#slots-sub").textContent = t.buttons ? `${t.buttons} Buttons · ${t.buttons * 3} slots` : "no Buttons yet: virtual slots";
  if (!c.trustworthy) banner("The device's clock may be behind (it lost power and has no internet). Opening this page from your phone sets it.");
  else if (t.enrol) banner(t.enrol);
  else if (state.stt.status !== "ready") banner(`Speech-to-text is ${state.stt.status}${state.stt.error ? ": " + state.stt.error : ""}. Memos are saved and transcribed once it's ready.`);
  else banner("");

  const box = $("#slots");
  box.innerHTML = "";
  box.classList.toggle("two-up", state.slots.length === 12); // 4 modules sit 2x2 on the case
  const perModule = 3;
  for (let i = 0; i < state.slots.length; i += perModule) {
    const mod = document.createElement("div");
    mod.className = "module";
    for (const s of state.slots.slice(i, i + perModule)) mod.appendChild(slotCard(s));
    box.appendChild(mod);
  }
  renderQueue();
  if (state.activity) $("#meter-state").textContent = state.activity;
  const vol = $("#volume");
  if (document.activeElement !== vol && Date.now() - volumeTouched > 1500) {  // not while you're dragging it
    vol.value = state.volume;
    $("#volume-out").textContent = state.volume + "%";
  }
  const lt = $("#listen-toggle");
  lt.textContent = state.mic.listening ? "listening" : "mic muted";
  lt.className = "chip " + (state.mic.listening ? "on" : "off");
  if (state.mic.status !== "open") $("#listen-help").textContent = `Microphone ${state.mic.status}${state.mic.error ? ": " + state.mic.error : ""}. Plug in a USB mic.`;

  renderSys();
  renderEvents();
  if (open) {
    const m = state.slots.map((s) => s.memo).concat(state.queue || []).find((m) => m && m.id === open);
    if (m) fillDetailStatus(m);
  }
}

function renderQueue() {
  const q = $("#queue");
  const items = state.queue || [];
  q.hidden = !items.length;
  if (!items.length) return;
  q.innerHTML = `<div class="q-head">Queue · ${items.length} waiting for a slot</div>
    <p class="help">Every slot is full. Listen to a slot and press it three times to delete it: the first memo here moves into it.</p>`;
  items.forEach((m, i) => {
    const row = document.createElement("div");
    row.className = "q-row";
    row.innerHTML = `<span class="meta">${i + 1}.</span><span>${esc((m.note || {}).title || memoText(m))}</span>`;
    row.onclick = () => openMemo(m.id);
    q.appendChild(row);
  });
}

function slotCard(s) {
  const el = document.createElement("button");
  const m = s.memo;
  el.className = `slot state-${s.state}` + (m ? "" : " empty");
  const tags = [];
  if (m && m.intent) {
    if (m.intent.urgent) tags.push(`<span class="tag urgent">urgent</span>`);
    else if (m.intent.category && m.intent.category !== "note") tags.push(`<span class="tag">${esc(m.intent.category)}</span>`);
  }
  el.innerHTML = `
    <div class="n">${slotLabel(s.slot)} <span class="led ${LED[s.state]}"></span></div>
    ${m ? `${tags.join("")}<div class="t">${esc((m.note || {}).title || "")}</div><div class="b">${esc(memoText(m))}</div>
      ${m.alarm_when ? `<div class="alarm">⏰ ${esc(m.alarm_when)} (${esc(m.alarm_in)})</div>` : ""}
      ${m.alarm && m.alarm.state === "ringing" ? `<div class="alarm">⏰ NOW</div>` : ""}`
      : `<div class="b">${s.state === 2 ? "recording..." : s.slot === state.next_slot ? "next memo goes here" : "empty"}<br><small>press to record</small></div>`}`;
  el.onclick = () => (m ? openMemo(m.id) : api("POST", "/api/slot", { slot: s.slot, gesture: "tap" }));
  return el;
}

// --- detail -----------------------------------------------------------------
async function openMemo(id) {
  open = id;
  const m = await api("GET", `/api/memo/${id}`);
  const d = $("#detail");
  d.hidden = false;
  $("#d-title").innerHTML = `Memo #${m.number}` + (m.slot != null ? ` · slot ${slotLabel(m.slot)}` : m.queue_pos ? ` · queued (${m.queue_pos} in line)` : " · archive");
  const n = m.note || {};
  $("#d-note-title").value = n.title || "";
  $("#d-note-body").value = n.body || "";
  $("#d-note-items").value = (n.items || []).join("\n");
  $("#d-note-summary").value = n.summary || "";
  $("#d-alarm").value = m.alarm && ["pending", "ringing"].includes(m.alarm.state) ? m.alarm.at.slice(0, 16) : "";
  $("#d-transcript").value = m.transcript || "";
  $("#d-clear").hidden = m.slot == null;
  updateAudio(m);
  fillDetailStatus(m);
  d.scrollIntoView({ behavior: "smooth", block: "start" });
}

function updateAudio(m) {
  const q = $("#d-fx").checked ? `?fx_preset=${encodeURIComponent(state ? state.fx : "intercom")}` : "";
  $("#d-audio").src = `/api/memo/${m.id}/audio${q}`;
  $("#d-download").href = `/api/memo/${m.id}/audio?original=1`;
}

let receiptKey = "";
function fillDetailStatus(m) {
  // re-render the receipt only when something on it changed
  const key = m.id + JSON.stringify([m.note, m.status, m.alarm && m.alarm.state, m.alarm && m.alarm.at]);
  if (key !== receiptKey) {
    receiptKey = key;
    $("#d-receipt").src = `/api/memo/${m.id}/receipt?t=${Date.now() % 100000}`;
  }
  const stt = m.stt ? ` · heard in ${m.stt.seconds} s (${m.stt.model})` : "";
  const src = m.note && m.note.source ? ` · note: ${m.note.source}` : "";
  const ta = m.tidy_audio ? ` · plays ${m.tidy_audio.after_s.toFixed(1)} s (cut ${m.tidy_audio.fillers} um, ${m.tidy_audio.pauses} pauses)` : "";
  $("#d-meta").textContent = `${m.created.replace("T", " ")} · ${m.duration.toFixed(1)} s · ${m.trigger}${stt}${src}${ta} · printed ${m.printed}× · played ${m.played}×`;
  $("#d-ack").hidden = !(m.alarm && m.alarm.state === "ringing");
}

$("#d-close").onclick = () => { open = null; $("#detail").hidden = true; };
$("#d-fx").onchange = () => open && api("GET", `/api/memo/${open}`).then(updateAudio);
$$("#detail [data-act]").forEach((b) => (b.onclick = async () => {
  const act = b.dataset.act;
  if (act === "delete" && !confirm("Delete this memo and its recording for good?")) return;
  if (act === "clear" && !confirm("Clear this slot? The recording stays in the archive.")) return;
  try {
    await api("POST", `/api/memo/${open}`, act === "play-clean" ? { action: "play", clean: true } : { action: act });
    if (act === "delete") { open = null; $("#detail").hidden = true; }
    loadArchive();
  } catch (e) { banner(e.message, true); }
}));
$("#d-save").onclick = async () => {
  const items = $("#d-note-items").value.split("\n").map((s) => s.trim()).filter(Boolean);
  await api("POST", `/api/memo/${open}`, {
    action: "edit", title: $("#d-note-title").value, body: $("#d-note-body").value, items,
    summary: $("#d-note-summary").value, alarm_at: $("#d-alarm").value ? $("#d-alarm").value + ":00" : "",
  });
  openMemo(open);
};
$("#d-ack").onclick = () => api("POST", `/api/memo/${open}`, { action: "ack" });
$("#d-transcript-save").onclick = async () => {
  await api("POST", `/api/memo/${open}`, { action: "transcript", transcript: $("#d-transcript").value });
  setTimeout(() => openMemo(open), 1500);
};

// --- try it -----------------------------------------------------------------
const EXAMPLES = [
  "Remind me in 20 minutes to take the bread out of the oven",
  "Make a shopping list: eggs, milk, a loaf of bread and some cheese",
  "Title: party plans. Book the hall, order the cake, then send the invites. Make it a to-do list",
  "Please summarise this. The meeting ran long, we went over next year's budget, then the new hires, and nobody agreed. Sarah will send notes on Friday.",
  "Remind me every weekday at 8am to take my pills",
  "Urgent: call Dave back on 07700 900123, don't print this",
  "Set a timer for five minutes",
];
for (const ex of EXAMPLES) {
  const b = document.createElement("button");
  b.className = "chip";
  b.textContent = ex.length > 34 ? ex.slice(0, 32) + "…" : ex;
  b.onclick = () => { $("#try-text").value = ex; tryIt(); };
  $("#try-examples").appendChild(b);
}
async function tryIt() {
  $("#try-go").disabled = true;
  try {
    const r = await api("POST", "/api/preview", { text: $("#try-text").value, llm: $("#try-llm").checked });
    $("#try-receipt").src = r.receipt;
    const i = r.intent;
    const lines = [];
    if (i.reminder) lines.push(`${i.reminder.kind}: ${i.reminder.at.replace("T", " ")}${i.reminder.vague ? " (a guess)" : ""}${i.reminder.repeat ? " · repeats " + i.reminder.repeat : ""}  ← "${i.reminder.phrase}"`);
    if (i.list_style) lines.push(`list: ${i.list_style}${i.list_kind ? " (" + i.list_kind + ")" : ""}`);
    if (i.title) lines.push(`title: ${i.title}`);
    if (i.summarise) lines.push("summary: yes");
    if (i.urgent) lines.push("urgent");
    if (i.no_print) lines.push("won't print");
    if (i.copies > 1) lines.push(`${i.copies} copies`);
    if (i.announce) lines.push("plays it back");
    if (i.contacts.length) lines.push("contacts: " + i.contacts.join(", "));
    lines.push(`category: ${i.category}`, `note by: ${r.note.source}`);
    $("#try-intent").textContent = lines.join("\n");
  } catch (e) { banner(e.message, true); }
  $("#try-go").disabled = false;
}
$("#try-go").onclick = tryIt;

// --- archive ----------------------------------------------------------------
const ARCHIVE_SHOWN = 8;
let archiveAll = false;
$("#arch-more").onclick = () => { archiveAll = !archiveAll; loadArchive(); };
async function loadArchive() {
  const { memos } = await api("GET", "/api/memos");
  const box = $("#archive");
  box.innerHTML = memos.length ? "" : `<p class="help">No memos yet.</p>`;
  const n = state ? state.slots.length : 6;
  const more = $("#arch-more");
  more.hidden = memos.length <= ARCHIVE_SHOWN;
  more.textContent = archiveAll ? "show fewer" : `show all ${memos.length}`;
  for (const m of memos.slice(0, archiveAll ? 500 : ARCHIVE_SHOWN)) {
    const row = document.createElement("div");
    row.className = "arch";
    const opts = Array.from({ length: n }, (_, i) => `<option value="${i}">slot ${slotName(i)}</option>`).join("");
    row.innerHTML = `<div class="meta">#${m.number}<br>${m.created.slice(5, 16).replace("T", " ")}</div>
      <div><div class="txt">${esc((m.note || {}).title || memoText(m))}</div>
      <div class="meta">${m.duration.toFixed(0)} s · ${m.slot != null ? "slot " + slotLabel(m.slot) : m.queue_pos ? "queued #" + m.queue_pos : "archive"}</div></div>
      <div class="acts"><button class="chip open">open</button><a class="chip" href="/api/memo/${m.id}/audio">wav</a>
      ${m.slot == null ? `<select class="assign"><option value="">put in…</option>${opts}</select>` : ""}</div>`;
    $(".open", row).onclick = () => openMemo(m.id);
    const sel = $(".assign", row);
    if (sel) sel.onchange = async () => { if (sel.value !== "") { await api("POST", `/api/memo/${m.id}`, { action: "assign", slot: +sel.value }); loadArchive(); } };
    box.appendChild(row);
  }
}

$("#upload").onchange = async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const note = $("#upload-note");
  note.textContent = `Sending ${file.name}…`;
  try {
    const r = await fetch("/api/upload", { method: "POST", body: file, headers: { "Content-Type": file.type || "application/octet-stream" } });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
    note.textContent = `Memo #${data.memo.number} is in slot ${slotName(data.memo.slot)}: transcribing…`;
    loadArchive();
  } catch (err) { note.textContent = "Couldn't add it: " + err.message; }
  e.target.value = "";
};

// --- settings ---------------------------------------------------------------
const ON_TOP = new Set(["volume", "auto_listen"]);  // on the Now panel instead
const GROUP_HELP = {
  Sound: "What plays, and how it sounds.",
  Listening: "When the mic starts and ends a memo.",
  Printing: "Receipts and the printer.",
  Reminders: "The bell when a reminder is due.",
  Slots: "The Buttons and Pixels.",
  Notes: "How a recording becomes a note.",
  Device: "",
};
const GROUP_TESTS = {
  Sound: [["chime", "Play the chime"], ["fx", "Hear the effect"]],
  Printing: [["print", "Print a test"], ["agenda", "Print the summary"], ["status", "Ask the printer"]],
  Reminders: [["bell", "Ring the bell"]],
};
async function loadSettings() {
  settings = await api("GET", "/api/settings");
  const box = $("#settings");
  const wasOpen = new Set($$("details.group[open]", box).map((d) => d.dataset.group));
  box.innerHTML = "";
  const groups = {};
  for (const s of settings.schema) if (!ON_TOP.has(s.key)) (groups[s.group] ||= []).push(s);
  for (const [g, list] of Object.entries(groups)) {
    const det = document.createElement("details");
    det.className = "group";
    det.dataset.group = g;
    det.open = wasOpen.has(g);
    det.innerHTML = `<summary>${esc(g)}</summary>${GROUP_HELP[g] ? `<p class="help">${esc(GROUP_HELP[g])}</p>` : ""}`;
    for (const s of list.filter((s) => !s.advanced)) det.appendChild(settingRow(s, settings.values[s.key]));
    const adv = list.filter((s) => s.advanced);
    if (adv.length) {
      const more = document.createElement("details");
      more.className = "more";
      more.innerHTML = `<summary>More ${esc(g.toLowerCase())} settings (${adv.length})</summary>`;
      for (const s of adv) more.appendChild(settingRow(s, settings.values[s.key]));
      det.appendChild(more);
    }
    if (GROUP_TESTS[g]) {
      const row = document.createElement("div");
      row.className = "row wrap tests";
      for (const [what, label] of GROUP_TESTS[g]) {
        const b = document.createElement("button");
        b.className = "btn ghost";
        b.textContent = label;
        b.onclick = () => api("POST", "/api/test", { what }).catch((e) => banner(e.message, true));
        row.appendChild(b);
      }
      det.appendChild(row);
    }
    box.appendChild(det);
  }
}

let saveTimer = null;
function save(key, value) {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    try {
      await api("POST", "/api/settings", { [key]: value });
      $("#saved-note").textContent = "saved";
      setTimeout(() => ($("#saved-note").textContent = ""), 1200);
    } catch (e) { banner(e.message, true); }
  }, 250);
}

function settingRow(s, value) {
  const row = document.createElement("div");
  row.className = "setting";
  let input;
  if (s.type === "bool") {
    input = `<input type="checkbox" ${value ? "checked" : ""}>`;
  } else if (s.choices) {
    input = `<select>${s.choices.map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(value) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  } else if (s.type === "int" || s.type === "float") {
    input = s.min !== undefined && s.max !== undefined
      ? `<span class="rng"><input type="range" min="${s.min}" max="${s.max}" step="${s.step || 1}" value="${value}"><output>${value}</output></span>`
      : `<input type="number" value="${value}">`;
  } else {
    input = `<input type="text" value="${esc(value)}">`;
  }
  row.innerHTML = `<div class="lbl">${esc(s.label)}</div><div>${input}</div>${s.help ? `<div class="hlp">${esc(s.help)}</div>` : ""}`;
  const el = $("input, select", row);
  const out = $("output", row);
  const read = () => (s.type === "bool" ? el.checked : (s.type === "int" || s.type === "float") && el.tagName !== "SELECT" ? Number(el.value) : el.value);
  el.addEventListener("input", () => { if (out) out.textContent = el.value; if (el.type !== "text") save(s.key, read()); });
  el.addEventListener("change", () => save(s.key, read()));
  return row;
}

// --- system -----------------------------------------------------------------
function card(k, v, bad) { return `<div class="card"><div class="k">${esc(k)}</div><div class="v ${bad ? "bad" : ""}">${esc(v)}</div></div>`; }
function renderSys() {
  const s = state;
  $("#sys").innerHTML = [
    card("Microphone", `${s.mic.status}${s.mic.name ? " · " + s.mic.name : ""}${s.mic.error ? " · " + s.mic.error : ""}`, s.mic.status !== "open"),
    card("Speaker", `${s.speaker.status}${s.speaker.name ? " · " + s.speaker.name : ""}${s.speaker.error ? " · " + s.speaker.error : ""}`, s.speaker.status === "error"),
    card("Printer", `${s.printer.status} · ${s.printer.device || "none"} · ${s.printer.printed} printed${s.printer.error ? " · " + s.printer.error : ""}`, !!s.printer.error),
    card("Speech-to-text", `${s.stt.status} · Whisper ${s.stt.model}${s.stt.last_s ? " · last " + s.stt.last_s + " s" : ""}`, s.stt.status !== "ready"),
    card("LLM", `${s.llm.status}${s.llm.seconds ? " · last " + s.llm.seconds + " s" : ""}`, String(s.llm.status).startsWith("failed")),
    card("Modules", `${s.topology.buttons} Buttons, ${s.topology.knobs} Knob, ${s.topology.pixels} Pixels${s.topology.sketch ? "" : " · sketch not answering"}`, !s.topology.sketch),
    card("Clock", `${s.clock.now.replace("T", " ")} ${s.clock.tz} · ${s.clock.source}`, !s.clock.trustworthy),
    card("Storage", `${s.disk.memos} memos · ${s.disk.audio_mb} MB of audio`),
  ].join("");
}
function renderEvents() {
  $("#events").innerHTML = state.events.map((e) => `<li class="${esc(e.kind)}">${esc(e.t)} ${esc(e.text)}</li>`).join("");
}
$$("[data-mod]").forEach((b) => (b.onclick = () => {
  if (b.dataset.mod === "reset_addresses" && !confirm("Send every module back to its factory address? You'll replug them one at a time, in slot order.")) return;
  api("POST", "/api/modules", { action: b.dataset.mod });
}));
let volumeTouched = 0;
$("#volume").addEventListener("input", (e) => {
  volumeTouched = Date.now();
  $("#volume-out").textContent = e.target.value + "%";
  save("volume", Number(e.target.value));
});
$("#listen-toggle").onclick = () => api("POST", "/api/settings", { auto_listen: !state.mic.listening });
$("#stop-btn").onclick = () => api("POST", "/api/stop");

async function loadWifi() {
  const box = $("#wifi");
  const h = await api("GET", "/api/host").catch(() => ({ installed: false }));
  if (!h.installed) {
    box.innerHTML = `<p class="help">The host helper isn't installed, so the clock is kept by the app and Wi-Fi can't be changed here. On the board, in the app folder: <code>${esc(h.install || "sudo ./host/setup.sh")}</code></p>`;
    return;
  }
  const both = h.concurrent;
  box.innerHTML = `<p class="help">Hotspot <b>${esc(h.ssid)}</b> is <b>${esc(h.hotspot)}</b>${both ? " (2.4 GHz, beside the Wi-Fi)" : ""}. ${h.wifi.ssid ? `On Wi-Fi <b>${esc(h.wifi.ssid)}</b>.` : "Not on a Wi-Fi network."} ${h.online ? "Internet: yes." : "Offline."}</p>
    ${both ? `<p class="help">The board can be on a Wi-Fi network and run its hotspot at the same time.</p>` : ""}
    <div class="row wrap"><button class="btn ghost" id="hs-on">Hotspot on</button><button class="btn ghost" id="hs-off">${both ? "Hotspot off" : "Hotspot off (use saved Wi-Fi)"}</button><button class="btn ghost" id="wifi-scan">Join a network…</button></div>
    <div class="wifi-list" id="wifi-list"></div>`;
  $("#hs-on").onclick = () => api("POST", "/api/host", { action: "hotspot", on: true }).then(loadWifi).catch((e) => banner(e.message, true));
  $("#hs-off").onclick = () => {
    const onHotspot = location.hostname === (h.portal || "").replace(/^http:\/\/|\/$/g, "");
    if (!both || onHotspot ? confirm("Turn the hotspot off? You're on it, so this page will disconnect.") : true)
      api("POST", "/api/host", { action: "hotspot", on: false }).then(loadWifi).catch((e) => banner(e.message, true));
  };
  $("#wifi-scan").onclick = async () => {
    const list = $("#wifi-list");
    list.textContent = "Scanning...";
    const r = await api("POST", "/api/host", { action: "scan" }).catch((e) => ({ networks: [], err: e.message }));
    list.innerHTML = "";
    for (const n of r.networks) {
      const b = document.createElement("button");
      b.className = "chip";
      b.textContent = `${n.ssid} · ${n.signal}%${n.secure ? " 🔒" : ""}`;
      b.onclick = () => {
        const pw = n.secure ? prompt(`Password for ${n.ssid}`) : "";
        if (pw === null) return;
        api("POST", "/api/host", { action: "connect", ssid: n.ssid, password: pw }).then((x) => banner(x.detail || "Joining..."));
      };
      list.appendChild(b);
    }
    if (r.err) list.textContent = r.err;
  };
}

refresh().then(() => { loadArchive(); loadSettings(); loadWifi(); });
setInterval(refresh, 15000);
setInterval(loadArchive, 30000);
